"""One factory for the live console used by run.py --interactive and the SSH bridge.

Console wraps LiveShell (plain) or EvolvingShell (--evolve), optionally with a
SessionStore (--session), behind one interface: run(line) -> step, close(),
banner() and render(step) (human-facing text of a step, reruns included)."""

from __future__ import annotations

import os
import sys
import threading

from .shell import LiveShell, missing_commands, sanitize, strip_echo

VERSION = "0.1.0"


def instruction_count(program_txt):
    """Instructions of a compiled kernel (.txt: 2 header words + 5 words per instruction)."""
    try:
        with open(program_txt) as f:
            return (len(f.read().split()) - 2) // 5
    except OSError:
        return None


class Console:
    """opts: argparse-like namespace with threads, evolve, session, proposer options, ...
    Thread-safe: run() / close() are serialized by a lock (shared SSH console)."""

    def __init__(self, opts, log=None):
        from .kernel import BUILD, KERNEL_BIN, KERNEL_TXT, ROOT

        self.opts = opts
        self.log = log or (lambda m: print(m, file=sys.stderr))
        self.lock = threading.RLock()
        self.closed = False
        self.evolve = bool(getattr(opts, "evolve", False))
        self.session_path = getattr(opts, "session", None)
        self.restored = None
        self.store = None
        threads = getattr(opts, "threads", 1)
        if self.evolve:
            from .evolve import EvolvingShell, LiveKernel, make_proposer

            self.live = LiveKernel(os.path.join(ROOT, "kernel"), BUILD)
            if self.session_path:
                from .session import SessionStore

                self.store = SessionStore(self.session_path)
            prop = make_proposer(opts.proposer, getattr(opts, "proposer_cmd", None), url=getattr(opts, "proposer_url", None),
                                 model=getattr(opts, "proposer_model", None), api_key_env=getattr(opts, "proposer_api_key_env", None),
                                 timeout=getattr(opts, "proposer_timeout", None), queue_dir=getattr(opts, "proposer_dir", None),
                                 webhook=getattr(opts, "proposer_webhook", None))
            self.sh = EvolvingShell(self.live, prop, opts.evolve_log, workers=opts.evolve_workers, threads=threads,
                                    hot_threshold=opts.hot_threshold, min_gain=opts.min_gain, cooldown=opts.cooldown,
                                    session=self.store, oracle=getattr(opts, "oracle", "self") or "self",
                                    turn_max_tokens=getattr(opts, "turn_max_tokens", 0) or None,
                                    turn_timeout_ms=getattr(opts, "turn_timeout_ms", 0) or None)
            self.restored = self.sh.restored
            self._program = lambda: self.live.path("txt")
        else:
            self.live = None
            self.sh = LiveShell(threads=threads)
            self._program = lambda: KERNEL_TXT
            self._bin = KERNEL_BIN
            if self.session_path:
                from .session import SessionStore, rehydrate

                self.store = SessionStore(self.session_path)
                try:
                    self.restored = rehydrate(self.sh, self.store)
                except BaseException:
                    self.sh.kill()
                    raise
        if self.restored is not None:
            self.log(f"[session restored from {self.session_path}: {self.restored}]")

    # ------------------------------------------------------------------ info
    @property
    def live_shell(self):
        return self.sh.sh if self.evolve else self.sh

    @property
    def boot(self):
        return self.live_shell.boot

    @property
    def generation(self):
        if self.evolve:
            return self.live.generation
        return (self.store.data.get("generation", 0) if self.store else 0)

    def banner(self):
        ins = instruction_count(self._program())
        evo = "off"
        if self.evolve:
            evo = f"on (proposer={self.opts.proposer}, workers={self.opts.evolve_workers})"
        ses = self.session_path or "off"
        if self.restored is not None:
            ses += f" (restored {self.restored['lines']} lines)"
        return (f"tmk-os {VERSION} | generation {self.generation} | {ins} instructions baked into transformer weights\r\n"
                f"evolve: {evo} | session: {ses}\r\n"
                "Every command runs inside the weights. Try: help, uname, ls /, mkdir, echo hi > f, cat f. "
                "'exit' or Ctrl-D to leave.\r\n")

    # ------------------------------------------------------------------ run
    def run(self, line):
        line = sanitize(line)
        with self.lock:
            if self.closed:
                raise RuntimeError("console is closed")
            if self.evolve:
                st = self.sh.run(line)
            else:   # C++ watchdog per line (0 = off): an aborted line leaves no trace in the engine state
                st = self.sh.run(line, max_tokens=getattr(self.opts, "turn_max_tokens", 0) or None,
                                 timeout_ms=getattr(self.opts, "turn_timeout_ms", 0) or None)
            if st.get("aborted"):
                return st
            if self.store is not None and not self.evolve:
                if self.store.record(line, missing=tuple(missing_commands(st["stdout"]))):
                    st["session_save_seconds"] = round(self.store.save(), 4)
            return st

    @staticmethod
    def render(st, notes=True):
        """Human text of a step: evolution notes, re-run output, then the command output."""
        out = []
        for n in st.get("notes", []) if notes else []:
            if "evolve" in n:
                e = n["evolve"]
                out.append(f"[evolve {e['action']} {e['tool_name']}: {'PROMOTED' if e['pass'] else 'rejected: ' + str(e.get('reason', ''))}]\n")
            if "hot_swap" in n:
                h = n["hot_swap"]
                out.append(f"[hot-swap -> generation {h['generation']}, replayed {h['replayed_lines']} lines in {h['seconds']}s]\n")
            if "rerun" in n:
                out.append(strip_echo(n["rerun"]["stdout"]))
        if st.get("aborted"):
            out.append(f"[watchdog: command aborted ({st['aborted']}); state rolled back]\n")
            return "".join(out)
        out.append(strip_echo(st["stdout"]))
        return "".join(out)

    def close(self):
        """Persist (--session) and stop the engine + workers. Idempotent."""
        with self.lock:
            if self.closed:
                return {}
            self.closed = True
            if self.evolve:
                return self.sh.close()
            try:
                if self.store is not None:
                    self.store.save(self._bin, ramfs=True, program=self._program())
            finally:
                fin = self.sh.close()
            return fin

    def kill(self):
        """Hard stop WITHOUT taking self.lock: a hung command may hold it (SIGTERM must not deadlock).
        Killing the engine makes a blocked run() fail fast, which then releases the lock."""
        self.closed = True
        try:
            if self.evolve and self.sh.pool:
                self.sh.pool.stop_ev.set()
        finally:
            try:
                self.live_shell.kill()
            except Exception:  # noqa: BLE001
                pass
