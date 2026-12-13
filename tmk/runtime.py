"""The live weights behind the cockpit: one engine, one kernel session, files and grown tools that survive a restart.

The only module Milestone 2 (layer-typed TMK2 + sparse user-fs overlay) has to replace: it owns where the kernel copy lives
(`_seed_kernel`), how the filesystem survives a restart (the replay log in `<state>/session`) and the context refresh.

State dir layout (never `build-out/` or `kernel/`, which stay read-only inputs):
  kernel/src/       private copy of kernel/ (LiveKernel.kernel_dir)
  kernel/out/       private copy of build-out/ + ext_tools.json, the journal of grown tools; splices rewrite txt/bin here
  kernel/base.json  which base build the copy came from
  session/          SessionStore: the replay log (files, cwd), re-run at every start
  runtime.lock      flock: one process per state dir
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import threading
import time

from .console import instruction_count
from .evolve import EvolvingShell, LiveKernel, resplice_live
from .kernel import BASE_HELP, BUILD, ROOT, builtin_names
from .session import SessionStore, changes_state
from .shell import missing_commands, sanitize, split_records, strip_echo
from .tas import find_frame

# kernel limits (kernel/microkernel.c): NINODE 32, NAMELEN 16, FCAP 1024, ARGCAP 512 (one input line, 511 bytes usable)
LINE_MAX, FILE_MAX, NAME_MAX = 511, 1024, 15
# Reads go wrong past about 3.7M context tokens (ROADMAP 3.6). Past REFRESH_TOKENS the session is rebooted from the
# checkpoint and the replay log (hot_swap: scratch turns, undone reads and aborted lines are not in it, so the context
# shrinks). Only when that gains REFRESH_MARGIN tokens, or a session of mostly state-changing lines would reboot every line.
REFRESH_TOKENS, REFRESH_MARGIN, HARD_TOKENS = 2_500_000, 500_000, 3_400_000
BUILD_FIXED_TOKENS, BUILD_LINE_TOKENS = 600_000, 90_000   # measured: tc ~150k, tas ~280k, one echo line ~25k + ~1k per char
SCRATCH_C, SCRATCH_S = "/tmp/_b.c", "/tmp/_b.s"
_PATH = re.compile(r"[A-Za-z0-9_./-]{1,200}")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_STAT = re.compile(r"(?P<p>.+): (?P<t>dir|file) inode=\d+ size=(?P<n>\d+)")


class StateLocked(RuntimeError):
    """Another process holds this state dir."""


class Aborted(RuntimeError):
    """A kernel turn was aborted (reason: "cancelled", "max_tokens" or "timeout"); the engine rolled its state back."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class NoProposer:
    """Proposes nothing: an unknown command is reported, never grown with clang here."""
    name = "none"

    def propose(self, action, name, current_source=None):
        return None


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def _base_id():
    """Identity of the base build the private copy is seeded from."""
    return {n: _sha(os.path.join(BUILD, n)) for n in ("microkernel.txt", "microkernel.bin", "microkernel.ksyms.json", "allocation.yaml")}


def _copy_base(src, out):
    os.makedirs(out)
    for n in ("microkernel.txt", "microkernel.bin", "microkernel.ksyms.json", "microkernel.wasm", "allocation.yaml"):
        shutil.copy(os.path.join(BUILD, n), out)
    shutil.copytree(os.path.join(ROOT, "kernel"), src)


def check_path(path):
    if not _PATH.fullmatch(path):
        raise ValueError(f"path {path!r}: use letters, digits and _ . / - only, at most 200 characters")


def _q(s):
    """Quote like the kernel shell: inside double quotes a backslash only escapes " and \\."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def write_cmds(path, text):
    """Kernel lines that write `text` into `path`: echo per text line (`>` first, `>>` after), packed with `;` into as few
    input lines as fit. The kernel's echo always adds a newline and cannot be given less, so a long text line cannot be split:
    ValueError says what does not fit."""
    check_path(path)
    bad = sorted({c for c in text if not (" " <= c <= "~" or c in "\n\t")})
    if bad:
        raise ValueError(f"only printable ASCII, tab and newline can be written (found {bad[0]!r})")
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    if not lines or text == "":
        raise ValueError("nothing to write (an empty file: run 'touch <path>')")
    size = sum(len(ln) + 1 for ln in lines)
    if size > FILE_MAX:
        raise ValueError(f"{size} bytes do not fit: a kernel file holds {FILE_MAX} bytes")
    segs = [f'echo "{_q(ln)}" {">" if i == 0 else ">>"} {path}' for i, ln in enumerate(lines)]
    out = []
    for i, s in enumerate(segs):
        if len(s) > LINE_MAX:
            raise ValueError(f"line {i + 1} is {len(lines[i])} bytes: the kernel reads {LINE_MAX} bytes per input line and "
                             "echo always adds a newline, so a longer line cannot be split; shorten it")
        if out and len(out[-1]) + 1 + len(s) <= LINE_MAX:
            out[-1] += ";" + s
        else:
            out.append(s)
    return out


def _groups(parts, sep, room=LINE_MAX):
    """Consecutive groups of `parts` whose `sep`-joined text fits `room` bytes (one kernel input line)."""
    out = []
    for p in parts:
        if len(p) > room:
            raise ValueError(f"{p!r} is too long for one kernel line")
        if out and len(sep.join([*out[-1], p])) <= room:
            out[-1].append(p)
        else:
            out.append([p])
    return out


class Runtime:
    def __init__(self, state_dir, threads=1, turn_max_tokens=30_000_000, turn_timeout_ms=0):
        self.state_dir = os.path.abspath(state_dir)
        os.makedirs(self.state_dir, exist_ok=True)
        self.notes: list[str] = []          # things the user should know (a failed reseed, a corrupt session file)
        # turn limits are always armed: only an armed turn has a snapshot to roll back, so only it can be cancelled
        self.turn_max, self.turn_ms = (turn_max_tokens, turn_timeout_ms) if (turn_max_tokens or turn_timeout_ms) else (30_000_000, 0)
        self._lock = threading.Lock()       # one run / build / details / write_file at a time
        self._st = threading.Lock()         # tiny: what paths() / stats() / cancel() read, never held across the engine
        self._busy = None                   # name of the running operation
        self._op_id = 0
        self._cancellable = False           # True while a user-visible kernel turn may be aborted by cancel()
        self._closed = False
        self._dirs: dict[str, list[str]] = {}
        self._cwd = "/"
        self._cmds: frozenset[str] = frozenset()
        self._stats = {"tok_s": 0.0, "instructions": 0, "tools": 0, "weights_mb": 0.0, "post": None, "refreshes": 0}
        self._ctx = self._base_ctx = 0
        self._lockfd = self._acquire()
        try:
            self.live = self._seed_kernel()
            self.store = SessionStore(os.path.join(self.state_dir, "session"))
            if self.store.warning:
                self.notes.append(self.store.warning)
            self.shell = EvolvingShell(self.live, NoProposer(), os.path.join(self.state_dir, "kernel", "evolve.jsonl"), workers=0,
                                       threads=threads, auto_optimize=False, session=self.store,
                                       turn_max_tokens=self.turn_max or None, turn_timeout_ms=self.turn_ms or None)
            self.shell.ledger.max_failures = 0   # nothing is ever "ready" to grow or optimize
            r = self.shell.restored
            self._ctx = self._base_ctx = self.shell.sh.boot["context"] + r["tokens"] + r.get("wfs_clear_tokens", 0)
            self._publish_kernel()
            with self._armed() as sh:
                self._scan(sh)
        except BaseException:
            self._release()
            if getattr(self, "shell", None) is not None:
                self.shell.sh.kill()
            raise

    # ------------------------------------------------------------------ state dir
    def _acquire(self):
        fd = os.open(os.path.join(self.state_dir, "runtime.lock"), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise StateLocked(f"{self.state_dir} is in use by another tmk-os process") from None
        return fd

    def _release(self):
        if self._lockfd is not None:
            os.close(self._lockfd)   # closing the descriptor drops the flock
            self._lockfd = None

    def _seed_kernel(self):
        """The private LiveKernel. First use copies the base build; when the base build changed since, the copy is reseeded
        and the ext_tools.json journal re-spliced onto it (grown tools survive a rebuild). If that fails the old copy is kept
        and a note says so: losing the user's tools is worse than running an older kernel."""
        kdir = os.path.join(self.state_dir, "kernel")
        src, out, info_p = os.path.join(kdir, "src"), os.path.join(kdir, "out"), os.path.join(kdir, "base.json")
        os.makedirs(kdir, exist_ok=True)
        if not os.path.exists(out) and os.path.exists(out + ".old"):   # a reseed that died between its two renames
            os.replace(out + ".old", out)
            if os.path.exists(src + ".old"):
                shutil.rmtree(src, ignore_errors=True)
                os.replace(src + ".old", src)
        base = _base_id()
        info = {}
        if os.path.exists(info_p):
            with open(info_p) as f:
                info = json.load(f)
        if not os.path.exists(os.path.join(out, "microkernel.bin")):
            shutil.rmtree(out, ignore_errors=True)
            shutil.rmtree(src, ignore_errors=True)
            _copy_base(src, out)
            self._write_info(info_p, base)
        elif info.get("base") != base:
            if info.get("failed") == base:
                self.notes.append("the base build changed and its tools could not be re-spliced earlier; running the old kernel copy")
            else:
                self._reseed(kdir, src, out, info_p, base)
        journal = os.path.join(out, "ext_tools.json")
        n = len(json.load(open(journal))) if os.path.exists(journal) else 0
        return LiveKernel(src, out, generation=n)

    @staticmethod
    def _write_info(path, base, **extra):
        with open(path + ".tmp", "w") as f:
            json.dump({"base": base, "seeded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}, f, indent=1)
        os.replace(path + ".tmp", path)

    def _reseed(self, kdir, src, out, info_p, base):
        new_src, new_out = src + ".new", out + ".new"
        for d in (new_src, new_out):
            shutil.rmtree(d, ignore_errors=True)
        _copy_base(new_src, new_out)
        journal = os.path.join(out, "ext_tools.json")
        try:
            if os.path.exists(journal):
                shutil.copy(journal, new_out)
                resplice_live(LiveKernel(new_src, new_out))
        except Exception as e:  # noqa: BLE001  (any failure keeps the old copy)
            for d in (new_src, new_out):
                shutil.rmtree(d, ignore_errors=True)
            self.notes.append(f"the base build changed but re-splicing the grown tools onto it failed ({e}); "
                              "keeping the kernel copy from the earlier build")
            self._write_info(info_p, json.load(open(info_p)).get("base"), failed=base)
            return
        for d in (src, out):
            os.replace(d, d + ".old")
        for d in (src, out):
            os.replace(d + ".new", d)
        self._write_info(info_p, base)
        for d in (src, out):
            shutil.rmtree(d + ".old", ignore_errors=True)
        self.notes.append("the base build changed: kernel copy reseeded and the grown tools re-spliced onto it")

    def _journal(self):
        p = os.path.join(self.live.out_dir, "ext_tools.json")
        return json.load(open(p)) if os.path.exists(p) else []

    def _publish_kernel(self):
        """What stats() and commands() report about the weights now (after open and after a splice)."""
        tools = [t["name"] for t in self._journal() if t.get("kind", "text") in ("text", "tas")]
        with self._st:
            self._cmds = frozenset(BASE_HELP) | frozenset(builtin_names(self.live.builtins)) | frozenset(tools)
            self._stats.update(instructions=instruction_count(self.live.path("txt")) or 0, tools=len(tools),
                               weights_mb=round(os.path.getsize(self.live.path("bin")) / 1e6, 1))

    # ------------------------------------------------------------------ operations
    @contextlib.contextmanager
    def _op(self, name):
        with self._lock:
            if self._closed:
                raise RuntimeError("runtime is closed")
            with self._st:
                self._op_id += 1
                self._busy = name
            try:
                yield
            finally:
                with self._st:
                    self._busy, self._cancellable = None, False

    @contextlib.contextmanager
    def _armed(self):
        """Per-turn limits on for raw turns (`sh.run(line)` with no arguments); off again after."""
        sh = self.shell.sh
        sh.set_limit(self._budget(), self.turn_ms)
        try:
            yield sh
        finally:
            if sh.halted is None and sh.p.poll() is None:
                with contextlib.suppress(OSError, RuntimeError, ValueError):
                    sh.set_limit(0, 0)

    @contextlib.contextmanager
    def _cancellable_turns(self):
        with self._st:
            self._cancellable = True
        try:
            yield
        finally:
            with self._st:
                self._cancellable = False

    def _raw(self, sh, line):
        """One kernel line outside the session: not in the replay log, the history or the ledger."""
        st = sh.run(line)
        if st.get("aborted"):
            raise Aborted(st["aborted"])
        sh.history.pop()
        sh.steps.pop()
        self._ctx = st["context_tokens"]
        return st

    def _peek(self, sh, line):
        """A read-only line whose turn is undone afterwards (restore): no tokens stay in the context, no pid is used."""
        ctx = self._ctx
        try:
            st = self._raw(sh, line)
            r = sh.restore()
        finally:
            self._ctx = ctx
        if not r.get("ok"):
            raise RuntimeError(f"could not undo {line!r}: {r.get('error')}")
        return st["stdout"]

    def _budget(self):
        """Tokens one turn may use: the user's limit, but never past HARD_TOKENS. A tool that loops for ever would otherwise reach
        the point where the kernel misreads, and take the session down, long before a larger limit stops it."""
        room = max(HARD_TOKENS - self._ctx, 100_000)
        return min(self.turn_max, room) if self.turn_max else room

    def _refresh(self, extra=0):
        """Reboot onto a fresh context (hot_swap) when it has grown near the point where the kernel misreads, or when the engine
        died. `extra` is what the coming operation will add."""
        ctx = self._ctx
        dead = self.shell.sh.p.poll() is not None
        if not dead and (ctx <= self._base_ctx + REFRESH_MARGIN or (ctx <= REFRESH_TOKENS and ctx + extra <= HARD_TOKENS)):
            return
        if dead:
            self.notes.append("the engine had stopped; the session was restored from its log")
        sw = self.shell.hot_swap()
        self._ctx = self._base_ctx = self.shell.sh.boot["context"] + sw["replay_tokens"]
        with self._st:
            self._stats["refreshes"] += 1

    def run(self, cmd):
        """One kernel line. {"text", "tokens", "seconds", "missing": [names not found], "aborted": None | "cancelled" | ...}.
        An aborted line was rolled back: it never happened (not in the replay log either)."""
        if "\n" in cmd:
            raise ValueError("one line at a time")
        cmd = sanitize(cmd)
        with self._op("run"):
            self._refresh()
            self.shell.turn_max_tokens = self._budget()
            with self._cancellable_turns():
                step = self.shell.run(cmd)
            miss = missing_commands(step["stdout"])
            self._ctx = step["context_tokens"]
            if not step.get("aborted"):
                with self._st:
                    self._stats["tok_s"] = round(step["generated_tokens"] / step["engine_seconds"]) if step["engine_seconds"] else 0
                if step.get("tas") or step.get("persist"):
                    self._publish_kernel()    # the line was `tas` / `persist`, which splice
                if changes_state(cmd, miss):
                    with self._armed() as sh:
                        self._scan(sh)
            return {"text": strip_echo(step["stdout"]), "tokens": step["generated_tokens"], "seconds": round(step["wall_seconds"], 3),
                    "missing": miss, "aborted": step.get("aborted")}

    def write_file(self, path, text):
        """Write text into a ramfs file (through echo lines, so it is part of the session and survives a restart).
        ValueError when the kernel cannot hold it or refuses it."""
        cmds = write_cmds(path, text)
        with self._op("write_file"):
            self._refresh(len(cmds) * BUILD_LINE_TOKENS)
            with self._cancellable_turns():
                for c in cmds:
                    self.shell.turn_max_tokens = self._budget()
                    step = self.shell.run(c)
                    if step.get("aborted"):
                        raise Aborted(step["aborted"])
                    err = strip_echo(step["stdout"]).strip()
                    if err:
                        raise ValueError(err)
            self._ctx = step["context_tokens"]
            with self._armed() as sh:
                self._scan(sh)

    def build(self, name, source):
        """Grow a tool: write `source` (Tiny C, function `name`) to a scratch file, tc, tas (verifier, dry-run gate, POST,
        live splice), remove the scratch files. {"ok", "stage": "name"|"write"|"tc"|"tas"|"post"|"done", "error", "post",
        "aborted"}. The scratch lines never reach the session's replay log and the user's cwd is untouched. A grown tool
        cannot be replaced: the kernel's dispatch chain runs the first splice of a name, so a second one would be dead code."""
        def fail(stage, error, **kw):
            return {"ok": False, "stage": stage, "error": error, "post": None, "aborted": None, **kw}
        if not _NAME.fullmatch(name) or len(name) > NAME_MAX:
            return fail("name", f"{name!r}: a tool name is a letter or _ then letters, digits, _ or -, at most {NAME_MAX} characters")
        try:
            cmds = write_cmds(SCRATCH_C, source)
        except ValueError as e:
            return fail("write", str(e))
        with self._op("build"):
            if name in self.commands():
                return fail("name", f"{name!r} is already a command; a grown tool cannot be replaced (the first splice of a name "
                                    "wins), so build it under another name")
            self._refresh(BUILD_FIXED_TOKENS + len(cmds) * BUILD_LINE_TOKENS)
            stage, res = "write", None
            try:
                with self._armed() as sh, self._cancellable_turns():
                    for c in cmds:
                        err = strip_echo(self._raw(sh, c)["stdout"]).strip()
                        if err:
                            return fail("write", err)
                    stage = "tc"
                    err = strip_echo(self._raw(sh, f"tc {SCRATCH_C} -n {name} -o {SCRATCH_S}")["stdout"]).strip()
                    if err:
                        return fail("tc", err)
                    stage = "tas"
                    out = self._raw(sh, f"tas {SCRATCH_S}")["stdout"]
                    frame = find_frame(out)
                    if frame is None:
                        return fail("tas", strip_echo(out).strip() or "tas produced no frame")
                    rec = self.shell.splice_frame(frame)   # verifier + dry-run gate + POST + live splice, journaled
                    post = rec.get("post")
                    if post is not None:
                        with self._st:
                            self._stats["post"] = {k: post.get(k) for k in ("ok", "why", "seed", "seconds")}
                    if not rec.get("pass"):
                        reason = rec.get("reason", "rejected")
                        return fail("post" if "POST" in reason else "tas", reason, post=post,
                                    aborted="cancelled" if "cancelled" in reason else None)
                    self._publish_kernel()
                    res = {"ok": True, "stage": "done", "error": "", "post": post, "aborted": None}
            except Aborted as a:
                return fail(stage, f"aborted ({a.reason}); nothing was changed", aborted=a.reason)
            finally:
                self._cleanup()
            return res

    def _cleanup(self):
        """Remove the scratch files, whatever happened (unarmed: not cancellable). The kernel lines are not session lines."""
        sh = self.shell.sh
        if sh.halted is None and sh.p.poll() is None:
            st = sh.run(f"rm {SCRATCH_C} {SCRATCH_S}")   # the .s is missing after a tc error: rm says so, nothing to do
            if not st.get("aborted"):
                sh.history.pop()
                sh.steps.pop()
                self._ctx = st["context_tokens"]

    def details(self, path="."):
        """[{"name", "type": "dir"|"file", "size"}] from the kernel's own ls and stat (one stat for all entries). A file path
        gives one entry. FileNotFoundError for a missing path. Read-only: the turns are undone."""
        check_path(path)
        with self._op("details"):
            self._refresh()
            with self._armed() as sh, self._cancellable_turns():
                try:
                    out = split_records(self._peek(sh, f"ls {path};stat {path}"))
                    last = out[-1].split("\n", 1)[1].strip().rsplit("\n", 1)[-1] if out else ""
                    m = _STAT.fullmatch(last)
                    if m is None:
                        raise FileNotFoundError(path)
                    if m["t"] == "file":
                        return [{"name": path.rstrip("/").rsplit("/", 1)[-1], "type": "file", "size": int(m["n"])}]
                    names = [n for n in out[0].split("\n", 1)[1].split("\n") if n]
                    base = "" if path in (".", "") else path if path.endswith("/") else path + "/"
                    sizes = self._stat_sizes(sh, [base + n.rstrip("/") for n in names])
                except Aborted as a:
                    raise RuntimeError(f"details aborted ({a.reason})") from None
            return [{"name": n.rstrip("/"), "type": "dir" if n.endswith("/") else "file", "size": sizes.get(base + n.rstrip("/"), 0)}
                    for n in names]

    def _stat_sizes(self, sh, paths):
        """{path: size} through `stat` calls packed under the kernel's input line limit."""
        sizes = {}
        for group in _groups(paths, " ", LINE_MAX - len("stat ")):
            for ln in strip_echo(self._peek(sh, "stat " + " ".join(group))).splitlines():
                m = _STAT.fullmatch(ln)
                if m:
                    sizes[m["p"]] = int(m["n"])
        return sizes

    def _scan(self, sh):
        """Re-list every directory into the completion cache (read-only turns, undone), breadth first."""
        dirs, level, cwd = {}, ["/"], "/"
        while level:
            parts = [f"ls {d}" for d in level]
            for group in _groups((["pwd"] if not dirs else []) + parts, ";"):
                for rec in split_records(self._peek(sh, ";".join(group))):
                    head, _, body = rec.partition("\n")
                    if head == "$ pwd":
                        cwd = body.strip() or "/"
                    elif head.startswith("$ ls "):
                        dirs[head[5:]] = [n for n in body.split("\n") if n]
            level = [d.rstrip("/") + "/" + n[:-1] for d in level for n in dirs.get(d, []) if n.endswith("/")]
        with self._st:
            self._dirs, self._cwd = dirs, cwd

    # ------------------------------------------------------------------ instant answers (never touch the engine)
    def commands(self):
        """Everything the kernel dispatches now, grown tools included."""
        with self._st:
            return set(self._cmds)

    def paths(self, prefix):
        """Completions of a path prefix from the cached listing (refreshed after every state-changing line)."""
        with self._st:
            dirs, cwd = self._dirs, self._cwd
        head, sep, tail = prefix.rpartition("/")
        head += sep
        stack = []
        for p in (head if head.startswith("/") else cwd + "/" + head).split("/"):
            if p == "..":
                stack and stack.pop()
            elif p not in ("", "."):
                stack.append(p)
        return [head + n for n in dirs.get("/" + "/".join(stack), []) if n.startswith(tail)]

    def stats(self):
        with self._st:
            return {**self._stats, "context_tokens": self._ctx, "busy": self._busy, "notes": list(self.notes)}

    # ------------------------------------------------------------------ cancel / close
    def cancel(self):
        """Abort the running kernel turn from any thread; its state is rolled back and run() reports aborted == "cancelled".
        False when nothing is running. A cancel never hits a later operation, and a cancel that arrives between two turns of
        a build (or during its splice gate) hits the next turn of that same build, which then stops."""
        with self._st:
            if self._busy is None:
                return False
            op = self._op_id
        threading.Thread(target=self._cancel_until_taken, args=(op,), daemon=True).start()
        return True

    def _cancel_until_taken(self, op):
        while True:
            with self._st:
                if self._op_id != op or self._busy is None:
                    return
                if self._cancellable and self.shell.sh.cancel():
                    return
            time.sleep(0.01)

    def close(self):
        """Cancel what runs, save the session, stop the engine. Idempotent."""
        with self._st:
            if self._closed:
                return {}
            self._closed = True
        with self._st:
            busy = self._busy is not None
        if busy:
            self.cancel()
        with self._lock:
            try:
                # no ramfs diagnostic here (EvolvingShell.close would replay the log on the slow reference interpreter)
                self.store.save(self.live.path("bin"), self.shell.ledger.snapshot(), self.live.generation)
            finally:
                try:
                    return self.shell.sh.close()
                except (RuntimeError, OSError):   # the engine is gone already (a terminal's Ctrl+C reaches it too): all is saved
                    self.shell.sh.kill()
                    return {}
                finally:
                    self._release()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
