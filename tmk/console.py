"""One factory for the live console used by run.py --interactive and the SSH bridge.

Console wraps LiveShell (plain) or EvolvingShell (--evolve), optionally with a
SessionStore (--session), behind one interface: run(line) -> step, close(),
banner() and render(step) (human-facing text of a step, reruns included)."""

from __future__ import annotations

import contextlib
import os
import sys
import threading

from . import policy as P
from .security import Trust
from .shell import LiveShell, missing_commands, sanitize, strip_echo
from .tas import writes_files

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
        self.opts = opts
        self.log = log or (lambda m: print(m, file=sys.stderr))
        self.lock = threading.RLock()
        self.closed = False
        self.evolve = bool(getattr(opts, "evolve", False))
        self.session_path = getattr(opts, "session", None)
        self.restored = None
        self.store = None
        threads = getattr(opts, "threads", 1)
        self.state = None
        self.policy = P.effective(P.DEV)    # a state dir may have another (tmk/policy.py); the typed lines here are bound by its caps only
        self.gate = None                    # with a state dir: the labels of its files, kept by the same code as the cockpit's (tmk/gate.py)
        self._saved = False   # the first save of this console keeps the state before it as a rollback slot
        self._lockfd = None
        if getattr(opts, "state_dir", None):
            from .userfs import Pending, PendingLines, StateDir, lock_state, read_saved

            if self.session_path:
                raise ValueError("--state-dir and --session are mutually exclusive")
            self.state = StateDir(opts.state_dir)
            self._lockfd = lock_state(self.state)   # the same lock as the cockpit: one process per state dir
            if n := len(Pending(self.state.pending_path).lines(read_saved(self.state).tag())[0]):
                self._unlock()
                raise PendingLines(f"{n} unsaved command(s) of the cockpit are waiting in {self.state.pending_path}: open the "
                                   "cockpit once (--tui or --ui) to recover them, then start the console again")
        try:
            if self.state is not None:
                self._govern(opts)
            self._start(opts, threads)
        except BaseException:
            self._unlock()
            raise

    def _govern(self, opts):
        """The policy and security.tmk of the state dir: their notes go where the other startup notes go; --evolve may not start under a
        policy that forbids building or remote brains (policy.Denied, one line); the caps of the policy hold for typed lines too."""
        from . import security
        from .gate import Gate, evolve_refusal
        from .kernel import KERNEL_TXT
        from .layers import compute_base_abi_hash
        from .store import open_store

        policy, note = P.load(self.state)
        self.policy = P.effective(policy)
        self.gate = Gate.for_store(open_store(self.state), policy)
        self.gate.web_tools = lambda: frozenset(t["name"] for t in self._tools() if t.get("web"))
        for n in (security.install(self.state, compute_base_abi_hash(KERNEL_TXT)), note, *self.gate.notes()):
            if n:
                self.log(f"[{n}]")
        if self.evolve and (why := evolve_refusal(policy, opts.proposer, getattr(opts, "proposer_url", None))):
            raise P.Denied(why)

    def _turn_cap(self):
        """Tokens one line may use: the option, or the policy's, whichever is smaller (None = the engine's own limit)."""
        caps = [n for n in (getattr(self.opts, "turn_max_tokens", 0), self.policy.turn_tokens) if n]
        return min(caps) if caps else None

    def _unlock(self):
        if self._lockfd is not None:
            os.close(self._lockfd)   # closing the descriptor drops the flock
            self._lockfd = None

    def _start(self, opts, threads):
        from .kernel import BUILD, KERNEL_BIN, KERNEL_TXT, ROOT

        if self.evolve:
            from .evolve import EvolvingShell, LiveKernel, make_proposer

            if self.state is not None:   # Milestone 2: working kernel + kernel sources live in the state dir
                from .userfs import refresh_code_dir

                if not os.path.exists(os.path.join(self.state.code_dir, "microkernel.bin")):
                    refresh_code_dir(self.state, BUILD, os.path.join(ROOT, "kernel"))
                elif not os.path.exists(self.state.kernel_dir):
                    import shutil

                    shutil.copytree(os.path.join(ROOT, "kernel"), self.state.kernel_dir)
                self.live = LiveKernel(self.state.kernel_dir, self.state.code_dir)
                evo_log = opts.evolve_log
                if os.path.abspath(evo_log) == os.path.abspath(os.path.join(BUILD, "evolution.jsonl")):
                    evo_log = os.path.join(self.state.path, "evolution.jsonl")
            else:
                self.live = LiveKernel(os.path.join(ROOT, "kernel"), BUILD)
                evo_log = opts.evolve_log
            if self.session_path:
                from .session import SessionStore

                self.store = SessionStore(self.session_path)
            prop = make_proposer(opts.proposer, getattr(opts, "proposer_cmd", None), url=getattr(opts, "proposer_url", None),
                                 model=getattr(opts, "proposer_model", None), api_key_env=getattr(opts, "proposer_api_key_env", None),
                                 timeout=getattr(opts, "proposer_timeout", None), queue_dir=getattr(opts, "proposer_dir", None),
                                 webhook=getattr(opts, "proposer_webhook", None))
            st_kw = {"state_dir": self.state, "base_dir": BUILD} if self.state is not None else {}
            self.sh = EvolvingShell(self.live, prop, evo_log, workers=opts.evolve_workers, threads=threads, **st_kw,
                                    hot_threshold=opts.hot_threshold, min_gain=opts.min_gain, cooldown=opts.cooldown,
                                    session=self.store, oracle=getattr(opts, "oracle", "self") or "self",
                                    turn_max_tokens=self._turn_cap(),
                                    turn_timeout_ms=getattr(opts, "turn_timeout_ms", 0) or None)
            self.restored = self.sh.restored
            self._program = lambda: self.live.path("txt")
        else:
            self.live = None
            model, program = KERNEL_BIN, KERNEL_TXT
            if self.state is not None:
                from .layers import compute_base_abi_hash
                from .userfs import code_artifacts_valid

                abi = compute_base_abi_hash(KERNEL_TXT)
                if os.path.exists(self.state.marker):   # killed while code/ was being replaced: its files may not match
                    self.log("[a tool was being installed when the last session ended: your tools are not loaded; start once with "
                             "--evolve or --tui to repair them]")
                elif code_artifacts_valid(self.state, abi):   # user tools spliced against this ROM (evolve mode built them)
                    model, program = (os.path.join(self.state.code_dir, "microkernel." + e) for e in ("bin", "txt"))
                elif os.path.exists(self.state.code_path):
                    self.log("[the base kernel changed: your tools are not loaded; start once with --evolve to move them onto it]")
                self.sh = LiveShell(model, program, threads=threads, state_dir=self.state, base_abi=abi)
                self.restored = {"mount": self.sh.mounted}
            else:
                self.sh = LiveShell(threads=threads)
            self._program = lambda: program
            self._bin = model
            if self.session_path:
                from .session import SessionStore, rehydrate

                self.store = SessionStore(self.session_path)
                try:
                    self.restored = rehydrate(self.sh, self.store)
                except BaseException:
                    self.sh.kill()
                    raise
        if self.restored is not None:
            self.log(f"[session restored from {self.session_path or self.state.path}: {self.restored}]")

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
        if self.state is not None:
            ses = self.state.path
        elif self.restored is not None:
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
            if self.state is not None and self.live_shell.halted is not None:
                self.log("[the engine reached its token limit: restarted from the saved files]")
                if self.evolve and self.sh.pool:
                    self.sh.pool.stop()
                self.live_shell.kill()   # everything is saved; close() would read the whole trace back
                self._start(self.opts, getattr(self.opts, "threads", 1))
            if not self.policy.build and P.line_effects(line).splice:   # tas and persist splice code, a grown tool or a typo does not; the build switch binds typed lines too
                return {"stdout": f"tmk-os: {self.policy.name}: this profile may not build code (tas, persist)\n", "generated_tokens": 0,
                        "engine_seconds": 0.0, "wall_seconds": 0.0}
            try:
                began = self._begin(line)
            except (P.Denied, ValueError, OSError) as e:    # a label that cannot be stored, a journal that cannot be read: nothing runs
                return {"stdout": f"tmk-os: {e}\n", "generated_tokens": 0, "engine_seconds": 0.0, "wall_seconds": 0.0}
            try:
                with began.watch.hooked(self.live_shell.vfs) if began and began.watch else contextlib.nullcontext():
                    if self.evolve:
                        st = self.sh.run(line, {"web": True} if began and began.web else None)     # a tool it splices is as web as the line
                    else:   # C++ watchdog per line (0 = off): an aborted line leaves no trace in the engine state
                        st = self.sh.run(line, max_tokens=self._turn_cap(),
                                         timeout_ms=getattr(self.opts, "turn_timeout_ms", 0) or None)
            finally:        # as the cockpit does after a line: what is gone loses its label
                if began:
                    vfs = self.live_shell.vfs
                    for note in self.gate.end(began, vfs.absent, lambda: frozenset(vfs.folders()) | {"/"}):
                        self.log(f"[{note}]")
            if st.get("aborted"):
                return st
            if self.store is not None and not self.evolve:
                if self.store.record(line, missing=tuple(missing_commands(st["stdout"]))):
                    st["session_save_seconds"] = round(self.store.save(), 4)
            self._save(line, st)
            return st

    def _tools(self):
        """The journal of the grown tools."""
        from .userfs import journal_tools

        return journal_tools(os.path.join(self.state.code_dir, "ext_tools.json"))

    def _begin(self, line):
        """The gate's reading of a typed line before it runs (None without a state dir): the same `Gate.begin` the cockpit calls, so a tool's
        rename or a write from a labelled file keeps its label here too."""
        if self.gate is None:
            return None
        tools = self._tools()
        fx = P.line_effects(line, self.live_shell.cwd_path(), tuple(t["name"] for t in tools), writers=tuple(t["name"] for t in tools if writes_files(t)))
        return self.gate.begin(line, fx, Trust.KEYBOARD, frozenset(self.live_shell.vfs.folders()) | {"/"})

    def _save(self, line, st):
        """With a state dir every line that changes the files is saved at once (about 1 ms), so a kill, a dropped connection or
        the engine's token limit costs nothing."""
        from .session import changes_state

        sh = self.live_shell
        if self.state is None or sh.halted is not None or sh._mount_had_errors or not (changes_state(line, missing_commands(st["stdout"])) or sh.vfs.changed):
            return
        self._saved |= sh.sync(rotate=not self._saved)["changed"]

    @staticmethod
    def render(st, notes=True):
        """Human text of a step: evolution notes, re-run output, then the command output. DEL is a byte a file may hold (the kernel prints it);
        a terminal does not get it."""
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
        else:
            out.append(strip_echo(st["stdout"]))
        return "".join(out).replace("\x7f", "")

    def sync(self):
        """:sync (Milestone 2): write the live files back to <state-dir>/user-fs.tmk."""
        with self.lock:
            if self.state is None:
                return {"error": "no --state-dir"}
            if self.live_shell._mount_had_errors:
                return {"error": "not saved: the saved files did not load completely, so they are kept as they are"}
            return self.sh.sync()

    def close(self):
        """Persist (--session / --state-dir) and stop the engine + workers. Idempotent."""
        with self.lock:
            if self.closed:
                return {}
            self.closed = True
            try:
                if self.evolve:
                    return self.sh.close()
                try:
                    if self.store is not None:
                        self.store.save(self._bin, ramfs=True, program=self._program())
                finally:
                    fin = self.sh.close()
                return fin
            finally:
                self._unlock()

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
            self._unlock()
