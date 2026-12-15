"""The app lane: the kernel engine that runs the events of the apps' handlers (the `app` builtin, kernel/builtins/app.c). It is an engine of its own on the lane kernel (build-out/lane: the
base plus builtins-lane.txt, with its own weights and circuit), so the live engine, its lock and its turns are never used by an app. One thread, `app-lane`, owns it; a caller posts an
event and waits for its answer (2 s at most): clicks go before ticks, and a tick for a window that has one queued is dropped. Each event is `rt.run_apart("app", LIMIT)`: nothing stays in the engine.
The engine's files are private. `/app` is a snapshot the caller takes when it posts (the state, the data and the definition, dumped to JSON when the kernel reads a file), so no lock of the
caller is held across the run and the files call nothing back. The builtin writes requests to `/sys/req`, which here is a box that the lane reads after the event."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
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
LIMIT = 12_000_000         # kernel tokens of one event (about 250 ms; sysmon's tick with sample data takes 5M): an event that runs past it changes nothing
WAIT = 2.0                 # seconds a caller waits for its event
START_WAIT = 60.0          # seconds the first event waits for the engine to open (a first start builds the folder that later starts copy)
CLICK, TICK = 0, 1         # priorities: a lower number runs first


class LaneError(Exception):
    """The event could not run (the engine is not there, was too slow, or stopped): one plain sentence."""


@dataclass
class Out:
    """What one event did: the variables it set (`sets`), the `when` bits after it, the title, the failures of triggers (`soft`), the error that stopped it (`error`, nothing else counts), and the request lines."""
    sets: dict = field(default_factory=dict)
    when: str | None = None
    title: object = None
    soft: list = field(default_factory=list)
    error: str = ""
    reqs: list = field(default_factory=list)


@dataclass
class Snapshot:
    """The files of the `/app` tree for one event: a path -> text, made when the kernel reads it."""
    files: dict


def snapshot(name, event, state, data, defn, now, tz, when="") -> Snapshot:
    """`event`: `call H [ARGS]`, `resume H PLACE~STEPS [ARGS]`, `fire K...`, `title` or `check`. `state` and `data` are read, never changed, by whoever holds them (a value is never changed in place)."""
    files = {"ev": lambda: f"app {name}\n{event}\nnow {now:.6f} {tz}\nwhen {when}\n"}
    for h, d in (defn.get("on") or {}).items():
        files[f"def/on/{h}"] = lambda d=d: json.dumps(d)
    files["def/triggers"] = lambda: json.dumps(defn.get("triggers", []))
    if "title" in defn:
        files["def/title"] = lambda: json.dumps(defn["title"])
    for k, v in state.items():
        files[f"state/{k}"] = lambda v=v: json.dumps(v)
    for k, v in data.items():
        files[f"data/{k}"] = lambda v=v: json.dumps(v)
    return Snapshot(files)


def parse(text, reqs) -> Out:
    """The lines the builtin printed, and the request lines it wrote."""
    out = Out()
    for ln in text.split("\n"):
        word, _, rest = ln.partition(" ")
        if word.startswith("=") and len(word) > 1:
            out.sets[word[1:]] = json.loads(rest)
        elif word == "when":
            out.when = rest
        elif word == "title":
            out.title = json.loads(rest)
        elif word == "?":
            out.soft.append(rest)
        elif word == "!":
            out.error = rest
        elif ln.strip():
            out.error = out.error or ln.strip()      # (`app: why`, an error of the builtin's own)
    if not out.error and reqs:
        out.reqs = requests.parse(reqs, app=True)
    return out


class _Job:
    def __init__(self, snap, key):
        self.snap, self.key, self.future, self.live = snap, key, Future(), True


class Lane:
    """The engine and its thread, started by the first event."""

    def __init__(self, base=LANE):
        self.base, self.rt, self.folder, self.box, self.snap = base, None, None, {}, None
        self.q, self.seq, self.ticks, self.lock = queue.PriorityQueue(), itertools.count(), {}, threading.Lock()
        self.stopped, self.up = threading.Event(), threading.Event()      # up: the engine is open
        self.thread = threading.Thread(target=self._run, name="app-lane", daemon=True)
        self.thread.start()

    # -- the callers
    def run(self, snap, tick=False, key=None, wait=WAIT) -> Out | None:
        """The answer of one event of the snapshot `snap`. A tick whose window (`key`) has one queued already is dropped: None. LaneError says why not."""
        job = _Job(snap, key)
        if not self.up.wait(START_WAIT) or self.stopped.is_set():
            raise LaneError("the app engine is not running")
        with self.lock:
            if self.stopped.is_set():
                raise LaneError("the app engine is not running")
            if tick:
                if key in self.ticks:
                    return None
                self.ticks[key] = job
            self.q.put((TICK if tick else CLICK, next(self.seq), job))
        try:
            return job.future.result(wait)
        except TimeoutError:
            job.live = False      # (a job that has not begun is skipped)
            raise LaneError("the app took too long") from None

    def stop(self):
        with self.lock:
            self.stopped.set()
        self.q.put((-1, -1, None))
        if self.rt is not None:
            self.rt.cancel()
        self.thread.join(1.0)

    # -- the thread
    def _run(self):
        try:
            self._open()
            self.up.set()
            while (item := self.q.get())[2] is not None:
                job = item[2]
                with self.lock:
                    if self.ticks.get(job.key) is job:
                        del self.ticks[job.key]
                if job.live:
                    self._event(job)
        except Exception as e:   # noqa: BLE001 - the engine is gone: every wait ends with a sentence
            self.stopped.set()
            self._fail_all(f"the app engine stopped ({type(e).__name__}: {e})")
        finally:
            self.stopped.set()
            self._fail_all("the app engine is not running")
            if self.rt is not None:
                self.rt.close()
            if self.folder is not None:
                shutil.rmtree(self.folder, ignore_errors=True)

    def _fail_all(self, why):
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                return
            if item[2] is not None and not item[2].future.done():
                item[2].future.set_exception(LaneError(why))

    def _event(self, job):
        self.snap, self.box[REQ] = job.snap, b""
        try:
            got = self.rt.run_apart("app", LIMIT, "app")
            if not got["ok"]:
                job.future.set_exception(LaneError("the app took too long" if "limit" in got["error"] or "token" in got["error"] else got["error"] or "the event did not run"))
                return
            job.future.set_result(parse(got["text"], self.box.pop(REQ, b"").decode("utf-8", "replace")))
        except (ValueError, KeyError) as e:      # (a line of the builtin that is not one)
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
        for old in root.iterdir():      # a killed process's folder, and what older weights made
            m = re.fullmatch(r"lane-(\d+)-.*", old.name)
            if old != built and (old.name.startswith("lane-built-") or m and not psutil.pid_exists(int(m[1]))):
                shutil.rmtree(old, ignore_errors=True)
        if not built.exists():
            tmp = Path(tempfile.mkdtemp(prefix=f"lane-{os.getpid()}-build-", dir=root))
            try:
                Runtime(tmp, fall_back=False, base=self.base).close()
                (tmp / "runtime.lock").unlink(missing_ok=True)
                with contextlib.suppress(OSError):      # (another start made it first)
                    tmp.rename(built)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        self.folder = folder = str(tempfile.mkdtemp(prefix=f"lane-{os.getpid()}-", dir=root))
        copy_state(built, folder)
        rt = self.rt = Runtime(folder, fall_back=False, base=self.base)
        rt.mount("/app", lambda vfs: self._dir(vfs, ""))
        rt.mount(REQ, lambda vfs: Requests(vfs, self.box, lambda: True))

    def _dir(self, vfs, prefix):
        def names():
            files = self.snap.files if self.snap else {}
            return sorted({rest.partition("/")[0] for p in files if p.startswith(prefix) and (rest := p[len(prefix):])})

        def make(name):
            full = prefix + name
            if self.snap and full in self.snap.files:
                return _File(vfs, lambda: (self.snap.files[full](), None), lambda *_: None)
            return self._dir(vfs, full + "/")
        return _Dir(vfs, names, make)


_lane: Lane | None = None
_guard = threading.Lock()


def lane() -> Lane:
    """The process's lane (started by the first event; a stopped one is made anew)."""
    global _lane
    with _guard:
        if _lane is None or _lane.stopped.is_set():
            _lane = Lane()
        return _lane


def stop():
    global _lane
    with _guard:
        old, _lane = _lane, None
    if old is not None:
        old.stop()


def ready(wait=START_WAIT) -> float:
    """Seconds the engine took to open (a measurement, and a way to start it before the first click)."""
    t = time.perf_counter()
    if not lane().up.wait(wait):
        raise LaneError("the app engine did not start")
    return time.perf_counter() - t
