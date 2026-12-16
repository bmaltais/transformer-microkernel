"""The app lane: the kernel engine that runs the events of the apps' handlers (the `app` builtin, kernel/builtins/app.c). It is an engine of its own on the lane kernel (build-out/lane: the
base plus builtins-lane.txt, with its own weights and circuit), so the live engine, its lock and its turns are never used by an app. One thread, `app-lane`, owns it; a caller posts an
event and waits for its answer (2 s at most; one that was given up is skipped when its turn comes). Each event is `rt.run_apart("app", LIMIT)`: nothing stays in the engine.
The engine's files are private. `/app` is a snapshot the caller takes when it posts (the state, the data and the definition, dumped to JSON when the kernel reads a file), so no lock of the
caller is held across the run and the files call nothing back. The builtin writes requests to `/sys/req`, which here is a box that the lane reads after the event."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from . import requests
from .bar import copy_state
from .kernel import BUILD
from .runtime import Runtime
from .uifiles import REQ, Requests, _Dir, _File

LANE = os.path.join(BUILD, "lane")
LIMIT = 24_000_000         # kernel tokens of one event (about 500 ms; sysmon's frame takes 12M, its tick 4.6M, with sample data): an event that runs past it changes nothing
WAIT = 2.0                 # seconds a caller waits for its event
KEEP = 86400.0             # seconds a built folder that nobody opened is kept (another checkout's weights make another one)
START_WAIT = 60.0          # seconds the first event waits for the engine to open (a first start builds the folder that later starts copy)


class LaneError(Exception):
    """The event could not run (the engine is not there, was too slow, or stopped): one plain sentence."""


@dataclass
class Out:
    """What one event did, as the builtin prints it (one JSON object whose keys are these): the variables it set (`sets`), the `when` bits after it, the title and the blocks of a frame, the failures of triggers (`soft`), the error that
    stopped it (`error`, nothing else counts); `reqs` are the request lines it wrote; `tokens` what the event cost the engine (not the builtin's: the lane adds it)."""
    sets: dict = field(default_factory=dict)
    when: str | None = None
    title: object = None
    blocks: list | None = None
    soft: list = field(default_factory=list)
    error: str = ""
    reqs: list = field(default_factory=list)
    tokens: int = 0


def snapshot(name, event, state, data, defn, now, tz, when="", frame=False, check=None) -> dict:
    """The files of the `/app` tree for one event: a path -> a function that makes its text when the kernel reads it. `event`: `call H [ARGS]`, `resume H PLACE~STEPS [ARGS]`, `fire K...`, `cb view.N.KEY ENV`, `title`, `check` (with `check`: the list to check) or `frame`. `state` and `data` are read, never changed, by whoever holds them (a value is never changed in place)."""
    files = {"ev": lambda: f"app {name}\n{event}\nnow {now:.6f} {tz}\nwhen {when}\n" + ("frame\n" if frame else "")}
    if check is not None:      # the expressions of a definition to check: [[names, [expression, ...]], ...] (apps._check_events)
        files["check"] = lambda: json.dumps(check)
    for h, d in (defn.get("on") or {}).items():
        files[f"def/on/{h}"] = lambda d=d: json.dumps(d)
    files["def/triggers"] = lambda: json.dumps(defn.get("triggers", []))
    if "title" in defn:
        files["def/title"] = lambda: json.dumps(defn["title"])
    if "view" in defn:
        files["def/view"] = lambda: json.dumps(defn["view"])
    for k, v in state.items():
        files[f"state/{k}"] = lambda v=v: json.dumps(v)
    for k, v in data.items():
        files[f"data/{k}"] = lambda v=v: json.dumps(v)
    return files


def parse(text, reqs) -> Out:
    """The object the builtin printed (nothing: nothing changed), and the request lines it wrote."""
    out = Out(**json.loads(text or "{}"))
    if not out.error and reqs:
        out.reqs = requests.parse(reqs, app=True)
    return out


class _Job:
    def __init__(self, snap):
        self.snap, self.future, self.live = snap, Future(), True


class Lane:
    """The engine and its thread, started by making it: the first event, or the desktop's start, waits for the engine to open and no later one does."""

    def __init__(self, base=LANE):
        self.base, self.rt, self.folder, self.box, self.snap, self.why = base, None, None, {}, None, ""
        self.q, self.lock = queue.Queue(), threading.Lock()
        self.stopped, self.up = threading.Event(), threading.Event()      # up: the engine is open, or could not open (`why`)
        self.thread = threading.Thread(target=self._run, name="app-lane", daemon=True)
        self.thread.start()

    # -- the callers
    def run(self, snap, wait=WAIT) -> Out:
        """The answer of one event of the snapshot `snap`. LaneError says why not."""
        job = _Job(snap)
        if not self.up.wait(START_WAIT) or self.stopped.is_set():
            raise LaneError(f"the app engine could not start: {self.why}" if self.why else "the app engine is not running")
        with self.lock:
            if self.stopped.is_set():
                raise LaneError("the app engine is not running")
            self.q.put(job)
        try:
            return job.future.result(wait)
        except TimeoutError:
            job.live = False      # (a job that has not begun is skipped)
            raise LaneError("the app took too long") from None

    def stop(self):
        with self.lock:
            self.stopped.set()
        self.q.put(None)
        if self.rt is not None:
            self.rt.cancel()
        self.thread.join(1.0)

    # -- the thread
    def _run(self):
        try:
            self._open()
            self.up.set()
            while (job := self.q.get()) is not None:
                if job.live:
                    self._event(job)
        except Exception as e:   # noqa: BLE001 - the engine is gone: every wait ends with a sentence
            if not self.up.is_set():
                self.why, self.failed = f"{type(e).__name__}: {e}", time.monotonic()      # (an engine that cannot open is tried again only after 30 s: `lane`)
            self._fail_all(f"the app engine stopped ({type(e).__name__}: {e})")
        finally:
            with self.lock:
                self.stopped.set()
            self.up.set()      # (an event that waits for the engine to open hears at once that it did not)
            self._fail_all("the app engine is not running")
            if self.rt is not None:
                self.rt.close()
            if self.folder is not None:
                shutil.rmtree(self.folder, ignore_errors=True)

    def _fail_all(self, why):
        while True:
            try:
                job = self.q.get_nowait()
            except queue.Empty:
                return
            if job is not None and not job.future.done():
                job.future.set_exception(LaneError(why))

    def _event(self, job):
        self.snap, self.box[REQ] = job.snap, b""
        try:
            got = self.rt.run_apart("app", LIMIT, "app")
            if not got["ok"]:
                job.future.set_exception(LaneError("the app took too long" if "limit" in got["error"] or "token" in got["error"] else got["error"] or "the event did not run"))
                return
            out = parse(got["text"], self.box.pop(REQ, b"").decode("utf-8", "replace"))
            out.tokens = got.get("tokens", 0)
            job.future.set_result(out)
        except (ValueError, KeyError, TypeError) as e:      # (an answer of the builtin that is not an event)
            job.future.set_exception(LaneError(f"the app engine answered something that is not an event: {e}"))
        finally:
            self.snap = None

    # -- the engine
    def _open(self):
        """The engine in a folder of its own (a copy of a built one kept in the cache, hard links for the weights), the `/app` tree and `/sys/req` mounted. A dead process's folder is swept."""
        root = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "tmk-os"
        root.mkdir(parents=True, exist_ok=True)
        st = os.stat(os.path.join(self.base, "microkernel.bin"))
        key = hashlib.sha256(b"".join(Path(self.base, f).read_bytes() for f in ("bake.key", "engine.key")) + f"{st.st_size} {st.st_mtime_ns}".encode()).hexdigest()[:16]
        built = root / f"lane-built-{key}"
        _sweep(root, built)
        if not built.exists():
            tmp = Path(tempfile.mkdtemp(prefix=f"lane-{os.getpid()}-build-", dir=root))
            try:
                Runtime(tmp, fall_back=False, base=self.base).close()
                (tmp / "runtime.lock").unlink(missing_ok=True)
                with contextlib.suppress(OSError):      # (another start made it first)
                    tmp.rename(built)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        os.utime(built)      # (opened now: the sweep of another start keeps it)
        self.folder = folder = str(tempfile.mkdtemp(prefix=f"lane-{os.getpid()}-", dir=root))
        copy_state(built, folder)
        rt = self.rt = Runtime(folder, fall_back=False, base=self.base, role="lane")
        rt.mount("/app", lambda vfs: self._dir(vfs, ""))
        rt.mount(REQ, lambda vfs: Requests(vfs, self.box, lambda: True))

    def _dir(self, vfs, prefix):
        def names():
            files = self.snap or {}
            return sorted({rest.partition("/")[0] for p in files if p.startswith(prefix) and (rest := p[len(prefix):])})

        def make(name):
            full = prefix + name
            if self.snap and full in self.snap:
                return _File(vfs, lambda: (self.snap[full](), None), lambda *_: None)
            return self._dir(vfs, full + "/")
        return _Dir(vfs, names, make)


def _sweep(root, built):
    """What is left in the cache: a dead process's folder, and a built one that nobody has opened for a day (a live process of another checkout may be copying one: its weights make another key)."""
    for old in root.iterdir():
        m = re.fullmatch(r"lane-(\d+)-.*", old.name)
        with contextlib.suppress(OSError):      # (another start swept it first)
            if old != built and (m and not psutil.pid_exists(int(m[1])) or old.name.startswith("lane-built-") and time.time() - old.stat().st_mtime > KEEP):
                shutil.rmtree(old, ignore_errors=True)


_lane: Lane | None = None
_guard = threading.Lock()


def lane() -> Lane:
    """The process's lane (made by the first event or the desktop's start: that is its warm-up). One that stopped is made anew; one that could not open, after 30 s (a full disk, a build rewriting the lane kernel)."""
    global _lane
    with _guard:
        if _lane is None or _lane.stopped.is_set() and (not _lane.why or time.monotonic() - _lane.failed > 30):      # (30 s)
            _lane = Lane()
        return _lane


def stop():
    global _lane
    with _guard:
        old, _lane = _lane, None
    if old is not None:
        old.stop()
