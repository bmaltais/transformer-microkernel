"""Live persistent shell: one engine process, one kernel session, KV/hull state
kept alive between commands (wait_input injection, no history replay)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time

from .hardware import engine_args
from .kernel import KERNEL_BIN, KERNEL_TXT, input_tokens
from .runner import ENGINE, RS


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


class LiveShell:
    """Drive tmk_engine --interactive. Each run(line) injects the line's bytes into
    the running session and returns when the kernel blocks for the next line."""

    def __init__(self, model=KERNEL_BIN, program=KERNEL_TXT, threads=1, engine=ENGINE, extra_args=(), checkpoint=None,
                 state_dir=None, base_abi=None, max_gen=None):
        """max_gen: the engine's session limit in generated tokens (--max-gen); None keeps the engine's own (50M).
        state_dir (Milestone 2): mount <state_dir>/user-fs.tmk on top of the post-boot base state and write it back
        on sync() / clean close(); the boot checkpoint then lives in <state_dir>/cache (nothing written next to the
        Base ROM)."""
        self.model, self.program = model, program
        self.state = None
        if state_dir is not None:
            from .userfs import StateDir

            self.state = state_dir if hasattr(state_dir, "fs_path") else StateDir(state_dir)
        ckpt = (boot_checkpoint_path(model, program, self.state.cache if self.state else None)
                if checkpoint is None else checkpoint)
        if ckpt:
            extra_args = (*extra_args, "--boot-checkpoint", ckpt)
        mount_args = ()
        self._mount_ckpt = None
        if self.state is not None:   # the engine names its mount checkpoint by the user fs, so load it before the engine starts
            from .dma import mount_checkpoint
            from .layers import compute_base_abi_hash
            from .userfs import load_userfs

            self.base_abi = base_abi or compute_base_abi_hash(KERNEL_TXT)
            self.userfs, self.userfs_warning = load_userfs(self.state)
            self._mount_ckpt = mount_checkpoint(self.state, self.base_abi, self.userfs) if ckpt else None
            mount_args = ("--mount-checkpoint", *self._mount_ckpt) if self._mount_ckpt else ()
        self.max_gen = max_gen
        gen_args = ("--max-gen", str(int(max_gen))) if max_gen else ()
        self.tmp = tempfile.mkdtemp(prefix="tmk_live_")
        self.tok = os.path.join(self.tmp, "boot.tok")
        self.trace_path = os.path.join(self.tmp, "live.trace")
        with open(self.tok, "w") as f:
            f.write(" ".join(input_tokens("")))  # empty prompt = boot the live shell
        t0 = time.time()
        self.p = subprocess.Popen(
            [engine, model, "--threads", str(threads), *engine_args(batch=False), *extra_args, *gen_args, *mount_args, "--program", program, "--interactive", self.tok, self.trace_path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.history: list[str] = []
        self.steps: list[dict] = []
        self.halted = None
        self._tl = threading.Lock()   # guards the turn state below (cancel() runs on another thread)
        self._turn: threading.Event | None = None   # set while a line is in flight; the Event is set when it ends
        self._turn_armed = False
        self._limits = (0, 0)
        self._desync = False   # an interrupted read: the engine is mid-line, so nothing it prints can be trusted
        try:
            out, st = self._read_until_wait()
        except BaseException:   # Ctrl+C while booting: never leave the engine behind
            self.kill()
            raise
        self.boot = {"stdout": out, **st, "wall_seconds": time.time() - t0}
        self.mounted = None
        self._mount_had_errors = False
        self._cancel_turn = None
        if self.state is not None:
            try:
                self._mount_state(base_abi)
            except (RuntimeError, EOFError, BrokenPipeError, OSError, ValueError) as e:
                # B3: engine died while mounting: quarantine user-fs.tmk (unique name) and reboot on the newest valid
                # rollback slot (else an empty fs) instead of bricking the state dir.
                self.kill()
                if LiveShell._fallback_depth > 2 or not os.path.exists(self.state.fs_path):
                    raise
                self._fallback(model, program, threads, engine, extra_args, checkpoint, base_abi, str(e), max_gen)
            except BaseException:
                self.kill()
                raise

    _fallback_depth = 0

    def _fallback(self, model, program, threads, engine, extra_args, checkpoint, base_abi, why, max_gen=None):
        from .layers import compute_base_abi_hash
        from .userfs import FS_NAME, load_slot_userfs, log, quarantine, save_userfs

        bad, moved = quarantine(self.state, "crash")
        fs, slot = load_slot_userfs(self.state)
        if slot:
            os.unlink(slot)   # a slot that crashes too is not retried: the next fallback takes the next slot
        atomic = base_abi or compute_base_abi_hash(KERNEL_TXT)
        save_userfs(self.state, fs, atomic)
        warn = (f"{FS_NAME} crashed the engine during mount ({why[:160]}); {moved}; mounted "
                + (f"rollback slot {os.path.basename(slot)}" if slot else "an empty user fs"))
        log(warn)
        extra = tuple(extra_args)
        if "--boot-checkpoint" in extra:
            i = extra.index("--boot-checkpoint")
            extra = extra[:i] + extra[i + 2:]
        LiveShell._fallback_depth += 1
        try:
            self.__init__(model, program, threads, engine, extra, checkpoint, self.state, base_abi, max_gen)
        finally:
            LiveShell._fallback_depth -= 1
        if self.mounted is not None:
            self.mounted["warning"], self.mounted["quarantined"] = warn, bad

    # ------------------------------------------------------------------ Milestone 2: user-fs.tmk overlay
    def _mount_state(self, base_abi=None):
        from .dma import save_mount_checkpoint
        from .userfs import mount_live

        fs = self.userfs
        if self.boot.get("checkpoint") == "mounted":   # the engine resumed the state this fs mounts to
            self.mounted = {"entries": len(fs.entries), "lines": 0, "tokens": 0, "seconds": 0.0, "errors": [], "via": "checkpoint"}
        else:
            self.mounted = mount_live(self, fs)
            save_mount_checkpoint(self)
        self.mounted["warning"] = self.userfs_warning
        self._mount_had_errors = bool(self.mounted["errors"])
        if self._mount_had_errors:
            from .userfs import FS_NAME, log

            log(f"{FS_NAME} mounted with errors {self.mounted['errors'][:3]}; automatic write-back disabled")

    def sync(self, rotate=True) -> dict:
        """Atomic write-back of the live ramfs into <state_dir>/user-fs.tmk (only rewritten when it changed). Refused when the
        boot mount had errors: the ramfs then lacks files the saved state holds."""
        from .userfs import dump_live, save_userfs

        if self.state is None:
            raise RuntimeError("no state dir")
        if self._mount_had_errors:
            raise RuntimeError("not saved: the saved files did not load completely, so they are kept as they are")
        t0 = time.time()
        fs = dump_live(self)
        changed = save_userfs(self.state, fs, self.base_abi, rotate=rotate)
        self.userfs = fs
        return {"entries": len(fs.entries), "changed": changed, "seconds": round(time.time() - t0, 3)}

    def _read_until_wait(self):
        buf = bytearray()
        while True:
            b = self.p.stdout.read(1)
            if not b:
                raise RuntimeError(f"engine exited: {self.p.stderr.read().decode(errors='replace')}")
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
            self.p.send_signal(signal.SIGUSR1)   # a no-op once the engine is reaped (Popen checks)
        except OSError:
            pass

    def _resend(self, turn):
        while not turn.wait(0.05):
            with self._tl:
                if turn.is_set():
                    return
                self._signal()

    def restore(self) -> dict:
        """Undo the last watchdog-armed turn (KV/hull state back to before that line)."""
        return self._meta("restore")   # callers drop the undone line from history/steps themselves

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
        With a state dir the ramfs is synced to user-fs.tmk first (clean exit = write-back). After an interrupted line the
        engine is only killed: a dump would read that line's output as file contents."""
        if self.dead and self.halted is None:   # interrupted or gone: nothing can be asked of it, so only end it
            self.kill()
            return {}
        try:
            if sync and self.halted is None and self.state is not None and not self.dead:
                if self._mount_had_errors:   # B1: never overwrite user-fs.tmk with a truncated ramfs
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
        import shutil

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
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass
        self._cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if self.p.poll() is None:
            try:
                self.close()
            except Exception:
                self.kill()
