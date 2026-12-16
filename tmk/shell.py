"""Live persistent shell: one engine process, one kernel session, KV/hull state
kept alive between commands (wait_input injection, no history replay)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import weakref

from . import dma
from .hardware import engine_args
from .hostos import cancel, engine_kwargs
from .kernel import KERNEL_BIN, KERNEL_TXT, input_tokens, ksyms_path
from .runner import ENGINE, RS

# The setting of the claude brains (tmk/brains.py): an OS file the person sees in `ls /etc` and changes with `echo`. Here, not in brains.py, because the
# engine makes the boot file and must not import the brains (they pull in numpy, which an engine-only check such as scripts/portable_check.py does not have).
DEFAULT_MODEL = "sonnet"            # what a claude brain with no `model` of its own runs, when /etc/model says nothing usable
MODEL_FILE = "/etc/model"           # one line: the model name, then an optional effort word; the person, a brain or an app changes it like any file

DESYNCED = "the engine was interrupted in the middle of a line: close it and start a new one"
NAK = "\x15"  # kernel prefix of a "command not found" error (structured detection)
UNSAFE = "\x00\x01\x04\x05\r"  # protocol bytes (0x01 = engine meta command); the kernel also drops every control byte but \t
_NOT_FOUND = re.compile(NAK + r"([^\s\x15]+): command not found\n")


def sanitize(line: str) -> str:
    """Strip bytes that could end the session (NUL), fake protocol events or desync the host."""
    return "".join(ch for ch in line if ch not in UNSAFE)


def missing_commands(stdout: str):
    """Names the kernel reported as not found (NAK-prefixed, so file contents that merely
    contain the words 'command not found' never match)."""
    return _NOT_FOUND.findall(stdout)


def clean(text: str) -> str:
    """Remove host-only control bytes (record separators, NAK marker, SUB)."""
    return text.replace(RS, "").replace(NAK, "").replace("\x1a", "")


def split_records(text: str):
    """Kernel records ("$ cmd\\n<output>") of one interactive step."""
    return [r for r in text.split(RS) if r]


def strip_echo(text: str) -> str:
    """Drop the kernel's "$ cmd" echo lines (for a human at a TTY)."""
    out = []
    for rec in split_records(text):
        out.append(rec.split("\n", 1)[1] if rec.startswith("$ ") and "\n" in rec else ("" if rec.startswith("$ ") else rec))
    return clean("".join(out))


def _chunks(fs):
    """The chunk hashes the index of `fs` names."""
    from .userfs import BigFile

    return {h for _, d in fs.files().items() if isinstance(d, BigFile) for h in d.chunks}


def merge_boot(boot, user):
    """The files of the session: the boot ramfs (the weight-native files) with the user's index over it. A boot entry under a path where
    the user's index has a FILE is dropped: the user's name wins (a file cannot hold the boot files that were a folder's)."""
    from .userfs import K_FILE, UserFS

    files = {p for p, (k, _) in user.entries.items() if k == K_FILE}

    def under_file(p):
        p = p.rpartition("/")[0]
        while p:
            if p in files:
                return True
            p = p.rpartition("/")[0]
        return False

    # the user's entries in their saved order, then the boot's own that they lack (a file the user removed, or one a newer kernel adds, comes
    # last, so its folder keeps its place); a path in both is the user's
    return UserFS({**user.entries, **{p: e for p, e in boot.entries.items() if p not in user.entries and not under_file(p)}}, user.cwd)


def boot_checkpoint_path(model, program, ckpt_dir=None):
    """Post-boot engine checkpoint file for this model/program (Issue #8). The engine only loads it when its embedded key
    (model + program size/mtime, program sha256, boot prompt, engine format) matches, so rebuilt, grown or hot-swapped
    weights never resume from a stale state; it rewrites the file after a normal boot. TMK_BOOT_CHECKPOINT=0 disables."""
    if os.environ.get("TMK_BOOT_CHECKPOINT", "1") == "0":
        return ""
    model, program = os.path.abspath(model), os.path.abspath(program)
    tag = hashlib.sha256((model + "\0" + program).encode()).hexdigest()[:16]
    d = ckpt_dir or os.path.join(os.path.dirname(model), "ckpt")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        return ""
    return os.path.join(d, f"boot-{tag}.ckpt")


class EngineMem:
    """The engine's memory as VFS.call wants it, during a host call (the engine is stopped at byte 0x06 and serves peek and poke only).
    Reads are peeks. Writes wait for `flush`, which sends them, with the answer, in ONE poke."""

    def __init__(self, sh):
        self.sh, self.writes = sh, []

    def read(self, addr, n):
        if n <= 0:
            return b""
        r = self.sh._meta(f"peek {addr} {n}")
        if not r.get("ok"):
            raise OSError("peek refused")
        data = bytes.fromhex(r["hex"])
        dma.COUNTS["reads"] += 1
        dma.COUNTS["read_bytes"] += len(data)
        return data

    def cstr(self, addr, limit):
        """The bytes before the NUL, None when there is none within `limit` bytes."""
        out = b""
        while len(out) < limit:
            piece = self.read(addr + len(out), min(256, limit - len(out)))
            head, nul, _ = piece.partition(b"\0")
            out += head
            if nul:
                return out
        return None

    def write(self, addr, data):
        if len(data):
            self.writes.append((addr, bytes(data)))

    def flush(self):
        """Poke every write, in order, and forget them."""
        writes, self.writes = self.writes, []
        if not writes:
            return
        body = b"".join(struct.pack("<II", a, len(d)) + d for a, d in writes)
        path = os.path.join(self.sh.tmp, "host.poke")
        with open(path, "wb") as f:
            f.write(body)
        if not self.sh._meta("poke " + path).get("ok"):
            raise OSError("poke refused")
        dma.COUNTS["writes"] += 1
        dma.COUNTS["write_bytes"] += sum(len(d) for _, d in writes)


class LiveShell:
    """Drive tmk_engine --interactive. Each run(line) injects the line's bytes into
    the running session and returns when the kernel blocks for the next line."""

    def __init__(self, model=KERNEL_BIN, program=KERNEL_TXT, threads=1, engine=ENGINE, extra_args=(), checkpoint=None,
                 state_dir=None, base_abi=None, max_gen=None):
        """max_gen: the engine's session limit in generated tokens (--max-gen); None keeps the engine's own (50M).
        state_dir (Milestone 2): the files of the session are the host's (tmk/vfs.py), built after boot from the boot ramfs and
        <state_dir>/user-fs.tmk, and written back on sync() / clean close(); the boot checkpoint then lives in <state_dir>/cache
        (nothing written next to the Base ROM). Without a state dir the files are the kernel's ramfs and `vfs` is None."""
        self.model, self.program = model, program
        self.state = None
        if state_dir is not None:
            from .userfs import StateDir

            self.state = state_dir if hasattr(state_dir, "fs_path") else StateDir(state_dir)
        ckpt = (boot_checkpoint_path(model, program, self.state.cache if self.state else None)
                if checkpoint is None else checkpoint)
        if ckpt:
            extra_args = (*extra_args, "--boot-checkpoint", ckpt)
        if self.state is not None:
            from .layers import compute_base_abi_hash

            self.base_abi = base_abi or compute_base_abi_hash(KERNEL_TXT)
        self.max_gen = max_gen
        gen_args = ("--max-gen", str(int(max_gen))) if max_gen else ()
        self.tmp = tempfile.mkdtemp(prefix="tmk_live_")
        weakref.finalize(self, shutil.rmtree, self.tmp, ignore_errors=True)   # a shell nobody closed (a failed test, a crash at boot) leaves no folder
        self.tok = os.path.join(self.tmp, "boot.tok")
        self.trace_path = os.path.join(self.tmp, "live.trace")
        with open(self.tok, "w") as f:
            f.write(" ".join(input_tokens("")))  # empty prompt = boot the live shell
        t0 = time.time()
        flags = engine_args(batch=False)
        self.device = flags[flags.index("--device") + 1] if "--device" in flags else "auto"      # what the engine was told (a live shell is always "cpu")
        self.p = subprocess.Popen(
            [engine, model, "--threads", str(threads), *flags, *extra_args, *gen_args, "--program", program, "--interactive", self.tok, self.trace_path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **engine_kwargs(),
        )
        self.history: list[str] = []
        self.steps: list[dict] = []
        self.halted = None
        self._tl = threading.Lock()   # guards the turn state below (cancel() runs on another thread)
        self._turn: threading.Event | None = None   # set while a line is in flight; the Event is set when it ends
        self._turn_armed = False
        self._limits = (0, 0)
        self._desync = False   # an interrupted read: the engine is mid-line, so nothing it prints can be trusted
        self.vfs = None        # the host file system, with a state dir
        self.mounted = None
        self._mount_had_errors = False
        self._cancel_turn = None
        try:
            out, st = self._read_until_wait()
        except BaseException:   # Ctrl+C while booting: never leave the engine behind
            self.kill()
            raise
        self.boot = {"stdout": out, **st, "wall_seconds": time.time() - t0}
        if self.state is not None:
            try:
                self._open_vfs()
            except BaseException:
                self.kill()
                raise

    # ------------------------------------------------------------------ the host file system
    def _addresses(self):
        """(vfs, cwd): where the kernel keeps the host-call words and the working folder."""
        with open(ksyms_path(self.program)) as f:
            data = json.load(f)["data"]
        return data["vfs"][0], data["cwd"][0]

    def _turn_on(self, cwd):
        """Tell the kernel to use the host for its files (vfs[0] = 1) and which folder it is in (a node id): ONE poke."""
        self._vfs_at, self._cwd_at = self._addresses()
        mem = EngineMem(self)
        mem.write(self._vfs_at, struct.pack("<i", 1))
        mem.write(self._cwd_at, struct.pack("<i", cwd))
        mem.flush()

    def _open_vfs(self):
        """The files of the session: the boot ramfs (the weight-native files) with user-fs.tmk over it, as the host's VFS, turned on with
        one poke. No chunk is read (a big file stays in the store until it is read). A user-fs.tmk that cannot be read, or an entry that
        cannot be mounted, leaves everything where it is and disables write-back: the session is for looking, and says so."""
        from . import policy
        from .userfs import FS_NAME, UserFS, load_userfs, log, missing_files
        from .vfs import VFS

        t0 = time.time()
        errors, self.userfs_warning = [], None
        try:
            with open(self.state.fs_path, "rb") as f:   # a file that is there and cannot be read is not a damaged one: it is left alone
                f.read(1)
            self.userfs, self.userfs_warning = load_userfs(self.state, 0)
        except FileNotFoundError:
            self.userfs = UserFS()
        except OSError as e:
            self.userfs = UserFS()
            errors.append(f"{FS_NAME} cannot be read ({e.strerror or e})")
        boot = dma.dump(self)
        if boot is None:
            raise RuntimeError("the kernel's boot files cannot be read")
        boot.set_dir(MODEL_FILE.rpartition("/")[0])
        boot.set_file(MODEL_FILE, DEFAULT_MODEL.encode() + b"\n")
        merged = merge_boot(boot, self.userfs)
        pol = policy.effective(policy.load(self.state)[0])
        self.vfs = VFS(merged, self.state.blobs, max_bytes=pol.fs_bytes, max_files=pol.fs_files, read=pol.read, write=pol.write)
        errors += [f"{p} cannot be mounted" for p in self.vfs.rejected]
        self._turn_on(self.vfs.cwd)
        self._saved_rev, self._saved_cwd, self._gc_due = self.vfs.rev, self.vfs.cwd, False
        self.mounted = {"entries": len(self.userfs.entries), "lines": 0, "tokens": 0, "seconds": round(time.time() - t0, 3), "errors": errors,
                        "via": "vfs", "warning": self.userfs_warning, "missing": missing_files(self.state)}
        self._mount_had_errors = bool(errors)
        if errors:
            log(f"{FS_NAME} mounted with errors {errors[:3]}; automatic write-back disabled")

    def files_off(self):
        """Give the kernel its own ramfs back (vfs[0] = 0, standing in its root): the splice gate looks at it after a tool ran on throwaway files,
        where a change that no file call made would show."""
        mem = EngineMem(self)
        mem.write(self._vfs_at, struct.pack("<i", 0))
        mem.write(self._cwd_at, struct.pack("<i", 0))
        mem.flush()

    def adopt(self, old):
        """Take the files of another shell of this state dir (a hot swap): the same VFS, its cwd and what it still has to save. The old
        engine is not asked anything after this."""
        self.state, self.base_abi, self.userfs, self.mounted = old.state, old.base_abi, old.userfs, old.mounted
        self.userfs_warning, self._mount_had_errors = old.userfs_warning, old._mount_had_errors
        self.vfs, self._saved_rev, self._saved_cwd, self._gc_due = old.vfs, old._saved_rev, old._saved_cwd, old._gc_due
        self._turn_on(old.cwd_node())

    def cwd_node(self):
        """The node id of the kernel's working folder."""
        return struct.unpack("<i", EngineMem(self).read(self._cwd_at, 4))[0]

    def cwd_path(self):
        """The kernel's working folder as a path ("/" when it was removed)."""
        return self.vfs.path_of(self.cwd_node()) or "/"

    def scopes(self):
        """The (read, write) scopes the next turn runs under."""
        return self.vfs.read, self.vfs.write

    def _serve_host(self):
        """The engine stopped at byte 0x06: a file call is waiting. Read it, answer it, send the empty line that lets the kernel go on."""
        if self.vfs is None:
            raise RuntimeError("the kernel asked for a host file, and this shell has none")
        mem = EngineMem(self)
        op, a, b, c, d = struct.unpack("<5i", mem.read(self._vfs_at + 4, 20))
        r, r2 = self.vfs.call(op, a, b, c, d, mem)
        mem.write(self._vfs_at + 24, struct.pack("<ii", r, r2))
        mem.flush()
        self.p.stdin.write(b"\n")
        self.p.stdin.flush()

    def sync(self, rotate=True) -> dict:
        """Atomic write-back of the host files into <state_dir>/user-fs.tmk, only when something changed since the last save (the chunks
        of big files first, then the index). Refused when the mount had errors: the files then lack what the saved state holds. Chunks that
        the new index no longer names are removed (gc_blobs: under the state lock), once the index is written, except the ones the undo log
        of the last turn still needs, which go at a later sync."""
        from .userfs import save_userfs

        if self.state is None:
            raise RuntimeError("no state dir")
        if self._mount_had_errors:
            raise RuntimeError("not saved: the saved files did not load completely, so they are kept as they are")
        t0 = time.time()
        cwd, rev = self.cwd_node(), self.vfs.rev
        if self.vfs.spilled:   # a spill (of an aborted turn, a file made and removed in one turn, a big pipe) wrote chunks that no index ever named
            self.vfs.spilled, self._gc_due = False, True
        if rev == self._saved_rev and cwd == self._saved_cwd and os.path.exists(self.state.fs_path):
            if self._gc_due:
                self._collect(self.userfs)
            return {"entries": len(self.userfs.entries), "changed": False, "seconds": 0.0}
        fs = self.vfs.snapshot(cwd)
        changed = save_userfs(self.state, fs, self.base_abi, rotate=rotate)
        old, self.userfs = self.userfs, fs
        self._saved_rev, self._saved_cwd = rev, cwd
        self.vfs.spilled = False       # the snapshot's own spills are named by the index just written
        if self._gc_due or (changed and _chunks(old) - _chunks(fs)):   # the index let go of chunks: nothing names them but the undo log
            self._collect(fs)
        return {"entries": len(fs.entries), "changed": changed, "seconds": round(time.time() - t0, 3)}

    def _collect(self, fs):
        """Remove the chunks nothing names (under the state lock) but the ones a running session holds, the undo log of the last turn among them:
        what the undo log still holds is garbage once the turn is over, so look again at the next sync."""
        from .userfs import gc_blobs

        held = self.vfs.chunk_hashes()
        gc_blobs(self.state, keep=held)
        self._gc_due = bool(held - _chunks(fs))

    def _read_until_wait(self):
        buf = bytearray()
        while True:
            b = self.p.stdout.read(1)
            if not b:
                raise RuntimeError(f"engine exited: {self.p.stderr.read().decode(errors='replace')}")
            if b == b"\x06":   # a host call is not a turn boundary: serve it and go on reading the turn's output
                self._serve_host()
                continue
            if b in (b"\x05", b"\x04"):
                st = json.loads(self.p.stdout.readline())
                if b == b"\x04":
                    self.halted = st
                return bytes(buf).decode("utf-8", errors="replace"), st
            buf += b

    @property
    def dead(self) -> bool:
        """The engine process has ended, or an interrupted read left it out of step: it cannot be asked anything any more."""
        return self._desync or self.p.poll() is not None

    def set_limit(self, max_tokens=0, timeout_ms=0) -> dict:
        """C++ watchdog: per-turn token / wall-time budget (0 = off). When armed the engine snapshots the KV/hull
        state at each line; an over-budget turn is aborted by restoring it (the line never happened)."""
        r = self._meta(f"limit {int(max_tokens or 0)} {int(timeout_ms or 0)}")
        if r.get("ok"):
            self._limits = (int(max_tokens or 0), int(timeout_ms or 0))
        return r

    def cancel(self) -> bool:
        """Abort the line in flight, from any thread: the engine restores the pre-line state and run() returns
        step["aborted"] == "cancelled", exactly like a watchdog abort. Returns True when a cancel was sent.
        Harmless when idle or when the engine has exited (False). A turn that is not armed (no limit set) has no snapshot
        to go back to, so it cannot be cancelled and runs to its end (False).
        The signal can land before the engine has read and armed the line, where it is dropped on purpose (a cancel that
        arrived while idle must never hit the next line); so it is re-sent every 50 ms until this line ends, and never
        after: the end is set under the same lock the sends take, and the next line is only written after it.
        Asking again for a line that is already being cancelled sends nothing more and returns True."""
        with self._tl:
            turn = self._turn
            if turn is None or not self._turn_armed:
                return False
            if turn is self._cancel_turn:
                return True
            self._cancel_turn = turn
            self._signal()
        threading.Thread(target=self._resend, args=(turn,), daemon=True).start()
        return True

    def _signal(self):
        try:
            cancel(self.p)
        except OSError:
            pass

    def _resend(self, turn):
        while not turn.wait(0.05):
            with self._tl:
                if turn.is_set():
                    return
                self._signal()

    def restore(self) -> dict:
        """Undo the last watchdog-armed turn (KV/hull state back to before that line, and the files with it)."""
        r = self._meta("restore")   # callers drop the undone line from history/steps themselves
        if r.get("ok") and self.vfs is not None:
            self.vfs.rollback()
        return r

    def run(self, line: str, max_tokens=None, timeout_ms=None) -> dict:
        """Run one command line in the live session. Returns stdout (raw records,
        with the kernel's "$ cmd" echo) plus the tokens generated for this line only.
        max_tokens / timeout_ms arm the engine watchdog for this line only; an aborted line returns
        step["aborted"] and is not added to the history (the engine restored the pre-line state)."""
        if "\n" in line:
            raise ValueError("one line at a time")
        if self._desync:
            raise RuntimeError(DESYNCED)
        line = sanitize(line)
        if max_tokens or timeout_ms:
            self.set_limit(max_tokens, timeout_ms)
            try:
                return self.run(line)
            finally:
                if self.halted is None and not self.dead:   # an interrupted line leaves the engine mid-line: ask it nothing
                    try:
                        self.set_limit(0, 0)
                    except (BrokenPipeError, OSError, RuntimeError, ValueError):
                        pass   # never mask the real exception of the line itself
        t0 = time.time()
        turn = threading.Event()
        with self._tl:
            self._turn, self._turn_armed = turn, self._limits != (0, 0)
        if self.vfs is not None:
            self.vfs.begin()
        try:
            self.p.stdin.write(line.encode("utf-8") + b"\n")
            self.p.stdin.flush()
            out, st = self._read_until_wait()
        except BaseException:   # KeyboardInterrupt too: the engine still works on this line, so nothing it prints next can be trusted
            self._desync = True
            raise
        finally:
            with self._tl:
                self._turn = None
                turn.set()
        step = {"line": line, "stdout": out, "generated_tokens": st["segment_generated"],
                "engine_seconds": st["segment_seconds"], "context_tokens": st["context"],
                "wall_seconds": time.time() - t0}
        if self.vfs is not None and (st.get("aborted") or self.halted is not None):   # the engine took the turn back, or never finished it
            self.vfs.rollback()
        if st.get("aborted"):
            step["aborted"] = st["aborted"]
            step["generated_tokens"] = 0
            return step
        self.history.append(line)
        self.steps.append(step)
        return step

    def _meta(self, cmd: str) -> dict:
        """Engine meta command while blocked in wait_input (never injected into the kernel)."""
        if self._desync:
            raise RuntimeError(DESYNCED)
        if self.halted is not None:
            raise RuntimeError("session already halted")
        try:
            self.p.stdin.write(b"\x01" + cmd.encode() + b"\n")
            self.p.stdin.flush()
            b = self.p.stdout.read(1)
            if b != b"\x01":
                raise RuntimeError(f"engine meta reply missing (got {b!r}): {self.p.stderr.read().decode(errors='replace')}")
            return json.loads(self.p.stdout.readline())
        except BaseException:   # Ctrl+C in the middle of the reply: the rest of it would be read as the next answer
            self._desync = True
            raise

    def splice(self, record_path: str, program: str | None = None) -> dict:
        """Zero-replay live splice: new knot neurons go into the running engine, KV/hull state is kept."""
        t0 = time.time()
        r = self._meta("splice " + os.path.abspath(record_path))
        r["wall_seconds"] = time.time() - t0
        if r.get("ok") and program:
            self.program = program
        return r

    def rollback(self) -> dict:
        return self._meta("rollback")

    def close(self, sync=True) -> dict:
        """EOF -> kernel reads byte 0 and halts. Returns final stats + full token trace.
        With a state dir the files are synced to user-fs.tmk first (clean exit = write-back). After an interrupted line the
        engine is only killed: its working folder cannot be read, and what the line did is not known."""
        if self.dead and self.halted is None:   # interrupted or gone: nothing can be asked of it, so only end it
            self.kill()
            return {}
        try:
            if sync and self.halted is None and self.state is not None and not self.dead:
                if self._mount_had_errors:   # B1: never overwrite user-fs.tmk with files that did not all load
                    from .userfs import FS_NAME, log

                    log(f"WARNING: not writing back {FS_NAME}: boot mount had errors (stored state kept)")
                else:
                    self.sync()
        except BaseException:
            self.kill()
            raise
        if self.halted is None:
            self.p.stdin.close()
            self._read_until_wait()
        self.p.wait()
        err = self.p.stderr.read().decode(errors="replace")
        try:
            with open(self.trace_path) as f:
                tokens = f.read().split()
        finally:
            self._cleanup()
        return {**(self.halted or {}), "tokens": tokens, "engine_stderr": err}

    def _cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def kill(self):
        """Hard-stop the engine (error paths)."""
        if self.p.poll() is None:
            self.p.kill()
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        for f in (self.p.stdin, self.p.stdout, self.p.stderr):
            with contextlib.suppress(Exception):
                f.close()
        self._cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if self.p.poll() is None:
            try:
                self.close()
            except Exception:  # noqa: BLE001  (a close that fails is a kill)
                self.kill()
