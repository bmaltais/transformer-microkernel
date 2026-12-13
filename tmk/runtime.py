"""The live weights behind the cockpit: one engine, one kernel session, files and grown tools that survive a restart.

The session lives in the state dir of Milestone 2 (tmk/userfs.py), nothing else:
  user-fs.tmk    files, dirs, cwd (mounted at every open) and the cockpit's documents (never mounted)
  user-code.tmk  stamp of the Base ROM the grown tools were built against; its manifest lists the grown tools with their usage
  code/, kernel/ the working kernel: Base ROM + grown tools, and its journal ext_tools.json
  slots/         rollback slots
  pending.json   write-ahead: the state-changing lines run since the last sync (replayed at open when the saved state is the
                 one they ran on)
  runtime.lock   flock: one process per state dir

Opening (also used for a context refresh and for a dead engine) = boot, mount user-fs.tmk, re-run the pending lines.
Syncing = write user-fs.tmk, then clear pending.json.
"""

from __future__ import annotations

import collections
import contextlib
import copy
import json
import os
import re
import shutil
import threading
import time
import types

from . import dma, grown, introspect, userfs
from . import layers as L
from .console import instruction_count
from .evolve import EvolvingShell, LiveKernel, dry_run_ok, resplice_live
from .kernel import BASE_HELP, BUILD, FCAP, KERNEL_TXT, ROOT, builtin_names, ksyms_path
from .selfcheck import RESERVED
from .session import changes_state
from .shell import missing_commands, sanitize, split_records, strip_echo
from .splice import read_program, verify_append
from .tas import find_frame, frame_program, parse_frame
from .userfs import (
    CODE_NAME,
    FS_NAME,
    TOOL_KINDS,
    Pending,
    StateDir,
    UserFS,
    check_tool,
    lock_state,
    quote,
    read_saved,
    refresh_code_dir,
)

# kernel limits (kernel/microkernel.c): NINODE 32, NAMELEN 16, FCAP 131072, ARGCAP 512 (one input line, 511 bytes usable)
LINE_MAX, FILE_MAX, NAME_MAX = 511, FCAP, 15
TYPED_MAX = 1024   # text typed as echo lines costs about 1000 tokens a byte; a bigger file goes in through dma (Runtime.build)
# The Runtime's engine ends a session at ENGINE_MAX_GEN generated tokens (--max-gen; other users of LiveShell keep the engine's 50M).
# Why 200M: the largest program tc can compile needs about 100M tokens for tc and tas, in one session. The compiled circuit
# keeps its state in int64 arithmetic and the token positions are ints, and the memory is lazy at about 6 MB per million tokens
# (1.2 GB when all of it is used); a session reopens at REFRESH_TOKENS, so only a build ever goes far. All counts below are
# context tokens since boot and keep SESSION_TOKENS under that limit:
#   REFRESH_TOKENS  past this much growth since the open the session is synced and reopened from the state dir (0.1 s)
#   HARD_TOKENS     one user command may use this much (a loop that never ends is cut here, rolled back)
#   BUILD_TURN_TOKENS  the tc turn and the tas turn of a build may use this much each (measured below)
# Memory is about 6 MB per million tokens on the compiled circuit (550 MB on the generic engine, --no-fused, which is never used here).
# Pending lines that cost more than PENDING_SYNC_TOKENS are synced.
ENGINE_MAX_GEN = 200_000_000
SESSION_TOKENS = ENGINE_MAX_GEN - 1_000_000
REFRESH_TOKENS, HARD_TOKENS, PENDING_SYNC_TOKENS = 15_000_000, 35_000_000, 3_000_000
BUILD_TURN_TOKENS = 150_000_000
# Measured 2026-12-13 (a source written by dma): tc 1250 to 1900 tokens per source byte, tas about 4700 per instruction. The two together
# take 4050 per byte for a dense program (24 KB: 98M), 2700 for an ordinary one (34 KB: 92M), 1200 for one that is half comments.
# What stops a bigger program is tc's output (128 KiB of assembly, "program too big"), at about 100M; the rest of a longer source can only be
# comments and blanks, so an estimate stops growing at BUILD_MAX_TOKENS. Each step may use up to BUILD_TURN_TOKENS. The dry run of the new
# tool has its own 30M.
# One echo line (the typed fallback) costs ~25k + ~1k per char.
BUILD_FIXED_TOKENS, BUILD_LINE_TOKENS, BUILD_BYTE_TOKENS, BUILD_MAX_TOKENS = 1_000_000, 90_000, 4_200, 150_000_000
assert REFRESH_TOKENS + HARD_TOKENS < SESSION_TOKENS and max(BUILD_TURN_TOKENS, BUILD_MAX_TOKENS) < SESSION_TOKENS
MAX_SCAN_DIRS = 64                                        # the kernel has 32 inodes; a scan never lists more than this
SCRATCH_C, SCRATCH_S = "/tmp/_b.c", "/tmp/_b.s"
_PATH = re.compile(r"[A-Za-z0-9_./-]{1,200}")
_ANY_PATH = re.compile(r"[^\x00-\x1f\x7f]{1,200}")   # details() quotes its path, so spaces and the like are fine
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_STAT = re.compile(r"(?P<p>.+): (?P<t>dir|file) inode=\d+ size=(?P<n>\d+)")
TOOL_FILES = ("microkernel.bin", "microkernel.txt", "ext_tools.json")   # what a swap replaces in code/, in this order
ENTRY_KEYS = frozenset({"kind", "name", "frame", "source", "generation", "usage"})   # a build tag may not use these


def _tag_problem(tag):
    """Why `tag` cannot go into a journal entry (a dict with text keys that is JSON and does not use a key of the entry itself), or ''."""
    try:
        json.dumps(tag)
    except (TypeError, ValueError) as e:
        return f"the tag cannot be stored as JSON ({e})"
    if not isinstance(tag, dict) or not all(isinstance(k, str) for k in tag) or ENTRY_KEYS & tag.keys():
        return f"the tag is a dict with text keys, none of {sorted(ENTRY_KEYS)}"
    return ""


class MountTooBig(RuntimeError):
    """user-fs.tmk holds more files than a session can load at once (MOUNT_BYTE_BUDGET). Nothing was changed."""

    def __init__(self, state, need):
        super().__init__(f"{os.path.join(state.path, FS_NAME)} is too big to load: its files need {need} bytes and the limit is "
                         f"{userfs.MOUNT_BYTE_BUDGET}. The saved files are untouched.")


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


def check_path(path):
    if not _PATH.fullmatch(path):
        raise ValueError(f"path {path!r}: use letters, digits and _ . / - only, at most 200 characters")


def check_text(path, text, cap=FILE_MAX):
    """The lines of `text` as a kernel file would hold them. ValueError when the kernel cannot hold or refuses it."""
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
    if size > cap:
        raise ValueError(f"{size} bytes do not fit: {cap} bytes at most")
    return lines


def write_cmds(path, text):
    """Kernel lines that write `text` into `path`: echo per text line (`>` first, `>>` after), packed with `;` into as few
    input lines as fit. The kernel's echo always adds a newline and cannot be given less, so a long text line cannot be split:
    ValueError says what does not fit."""
    lines = check_text(path, text, TYPED_MAX)
    segs = [f'echo {quote(ln)} {">" if i == 0 else ">>"} {path}' for i, ln in enumerate(lines)]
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


def _abort_text(reason, stage, limit):
    """A stopped build step in plain words."""
    if reason == "max_tokens":
        return (f"the {stage} step needed more than {limit // 10**6}M tokens, the most one build step may use, so it was stopped; "
                "nothing was changed and the session is as it was. Shorten the program or split it into two tools")
    if reason == "session_end":
        return "the engine's session reached its token limit while the build ran; nothing was changed. Try again"
    return f"aborted ({reason}); nothing was changed"


def _plain_reason(reason):
    """The reason a splice gave, in plain words where it is the dry run that stopped the tool."""
    if reason.startswith("engine gate failed: watchdog"):
        return ("the dry run stopped the tool: started with no arguments and no input, it did not end within "
                f"{EvolvingShell.SPLICE_GATE_TOKENS // 10**6}M tokens. A tool must end on empty input: "
                f"check argc before it reads a file, and stop at the end of the input ({reason})")
    if reason.endswith("output check failed"):
        return ("the dry run refused the tool: it printed a control byte, or it returned a negative number (the kernel reads a negative "
                f"exit status as 'command not found'; return 0 or a positive number) ({reason})")
    return reason


def _fail(stage, error, **kw):
    """The failure of build() and edit_tools(): nothing was changed."""
    return {"ok": False, "stage": stage, "error": error, "post": None, "aborted": None, **kw}


def _read_json(path):
    with open(path) as f:
        return json.load(f)


def _bare(entry):
    """A journal entry without its generation, which is only its position."""
    return {k: v for k, v in entry.items() if k != "generation"}


def _key(entry):
    """What a journal entry is about: the kernel runs the first splice of a name, and the last persist of a path overrides the others."""
    return ("path", entry.get("path")) if entry.get("kind") == "wfs" else ("name", entry.get("name"))


def _held(entries):
    """How many entries of the journal are about each key. More than one is legal (persisting a file again, typing `tas` again)."""
    return collections.Counter(_key(e) for e in entries)


def link_or_copy(src, dst):
    """A hard link when the filesystem has them (the weights are 180 MB, and files of code/ are only ever replaced, never
    written in place), else a copy."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


class Runtime:
    def __init__(self, state_dir, threads=1, turn_max_tokens=HARD_TOKENS, turn_timeout_ms=0):
        self.state = StateDir(state_dir)
        self.notes: list[str] = []          # things the user should know (a damaged file, a failed upgrade)
        self.threads = threads
        # turn limits are always armed: only an armed turn has a snapshot to roll back, so only it can be cancelled
        self.turn_max, self.turn_ms = (turn_max_tokens, turn_timeout_ms) if (turn_max_tokens or turn_timeout_ms) else (HARD_TOKENS, 0)
        self._lock = threading.Lock()       # one run / build / details / write_file at a time
        self._st = threading.Lock()         # tiny: what paths() / stats() / cancel() read, never held across the engine
        self._busy = None                   # name of the running operation
        self._op_id = 0
        self._cancelled = 0                 # id of the last operation a cancel was asked for
        self._cancellable = False           # True while a user-visible kernel turn may be aborted by cancel()
        self._closed = False
        self._dirs: dict[str, list[str]] = {}
        self._cwd = "/"
        self._cmds: frozenset[str] = frozenset()
        self._tools: frozenset[str] = frozenset()
        self._stats = {"tok_s": 0.0, "instructions": 0, "tools": 0, "weights_mb": 0.0, "post": None, "refreshes": 0}
        self._ctx = self._base_ctx = 0
        self.pending = Pending(self.state.pending_path)
        self._tag = ""                      # UserFS.tag of the saved state the pending lines ran on
        self._npend = self._pend_tokens = 0
        self.shell, self._repair = None, None     # _repair: (by, reason) of the next open's description of the tools (swap_tools)
        self._lockfd = lock_state(self.state)
        try:
            from .shadow import sweep  # shadow.py imports this module
            sweep(self.state.cache)     # we hold the lock: what a killed trial left there belongs to nobody
            self._open()
        except BaseException:
            self._release()
            if self.shell is not None:
                self.shell.sh.kill()
            raise

    # ------------------------------------------------------------------ state dir
    def _release(self):
        if self._lockfd is not None:
            os.close(self._lockfd)   # closing the descriptor drops the flock
            self._lockfd = None

    def _note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def _open(self):
        """A new engine from the state dir: working kernel (seeded like tmk/console.py does; EvolvingShell moves it onto a new
        Base ROM and rebuilds the tools), user-fs.tmk mounted, then the pending lines re-run when the saved state is the one
        they ran on. Used at start, for a context refresh and for a dead engine."""
        st = self.state
        if not os.path.exists(os.path.join(st.code_dir, "microkernel.bin")):
            refresh_code_dir(st, BUILD, os.path.join(ROOT, "kernel"))
        elif not os.path.exists(st.kernel_dir):
            shutil.copytree(os.path.join(ROOT, "kernel"), st.kernel_dir)
        journal = os.path.join(st.code_dir, "ext_tools.json")
        live = LiveKernel(st.kernel_dir, st.code_dir, generation=len(_read_json(journal)) if os.path.exists(journal) else 0)
        self.live = live
        self.shell = EvolvingShell(live, NoProposer(), os.path.join(st.path, "evolution.jsonl"), workers=0, threads=self.threads,
                                   auto_optimize=False, state_dir=st, base_dir=BUILD,
                                   turn_max_tokens=self.turn_max or None, turn_timeout_ms=self.turn_ms or None,
                                   max_gen=ENGINE_MAX_GEN, repair=self._repair)
        self.shell.ledger.max_failures = 0   # nothing is ever "ready" to grow or optimize
        sh = self.shell.sh
        if "bytes" in sh.mounted:   # the mount was refused: nothing is loaded, nothing may be written back
            sh.kill()
            raise MountTooBig(st, sh.mounted["bytes"])
        self._announce(sh.mounted, self.shell)
        self._ctx = self._base_ctx = sh.steps[-1]["context_tokens"] if sh.steps else (sh.mounted.get("context") or sh.boot["context"])
        self._publish_kernel()
        self._tag = read_saved(st).tag()   # the saved file, not sh.userfs: a hot swap during the open leaves a dump there
        lines, dropped = self.pending.lines(self._tag)
        self._npend = self._pend_tokens = 0
        if not lines:
            self.pending.clear()   # nothing to run again, and a stale header must not tag the next lines
        if dropped:
            self._note(f"{dropped} command(s) of the last session were not run again: the saved files changed after them")
        lost = 0
        with self._armed():
            for ln in lines:
                try:
                    self._pend_tokens += self._raw(sh, ln)["generated_tokens"]
                except Aborted:
                    lost += 1
                except (RuntimeError, OSError, EOFError):   # the engine died on it: it would at every start
                    sh.kill()
                    kept = self.pending.set_aside()
                    self._note(f"re-running the unsaved commands of the last session stopped the engine: they are in "
                               f"{kept}, and the session starts from the saved files")
                    return self._open()
        self._npend = len(lines) - lost
        if lines:
            self._note(f"{len(lines) - lost} unsaved command(s) of the last session were run again")
        if lost:
            self._note(f"{lost} unsaved command(s) of the last session ran too long and were dropped")
            self._sync()
        self._base_ctx = self._ctx
        with self._armed():
            self._scan(sh)

    def _announce(self, mounted, shell):
        """Notes in plain words for what the open found."""
        if mounted.get("warning"):
            self._note(mounted["warning"])
        if mounted["errors"]:
            self._note(f"some saved files could not be loaded ({mounted['errors'][0]}); {FS_NAME} is left as it is and is not "
                       "written back")
        if shell.interrupted:
            self._note("the last session was cut off while it installed a tool: the kernel was rebuilt from the base build and "
                       "the tools it had saved")
        up = shell.upgrade
        if up and up.get("prev_base_abi_hash"):
            self._note("the base kernel changed: the grown tools were moved onto it")
        for f in (up or {}).get("failed", []):
            self._note(f"the tool {f.get('name')} could not be moved onto the new base kernel: {f.get('reason', '')}")
        if shell.manifest_note:
            self._note(shell.manifest_note)

    def _sync(self):
        """user-fs.tmk <- the live ramfs, then clear the pending lines. A kill between the two is safe: the file then no longer
        has the tag the pending lines carry, so they are dropped at the next open. A file that was mounted with errors is never
        overwritten."""
        sh = self.shell.sh
        if sh.mounted["errors"]:
            return
        sh.sync()
        self._tag = sh.userfs.tag()
        self.pending.clear()
        self._npend = self._pend_tokens = 0

    def _remember(self, line, tokens):
        """Write-ahead: a state-changing line that ran is on disk before its answer is given."""
        self.pending.add(self._tag, line)
        self._npend += 1
        self._pend_tokens += tokens

    def _journal(self):
        p = os.path.join(self.live.out_dir, "ext_tools.json")
        return _read_json(p) if os.path.exists(p) else []

    def _publish_kernel(self):
        """What stats(), commands() and tools() report about the weights now (after open and after a splice)."""
        tools = [t["name"] for t in self._journal() if t.get("kind", "text") in TOOL_KINDS]
        with self._st:
            self._tools = frozenset(tools)
            self._cmds = frozenset(BASE_HELP) | frozenset(builtin_names(self.live.builtins)) | self._tools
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
    def _armed(self, cap=None):
        """Per-turn limits on for raw turns (`sh.run(line)` with no arguments); off again after. `cap`: see _budget."""
        sh = self.shell.sh
        sh.set_limit(self._budget(cap), self.turn_ms)
        try:
            yield sh
        finally:
            if sh.halted is None and not sh.dead:   # an interrupted line leaves the engine mid-line: ask it nothing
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
        """One kernel line outside the session: not in the history or the ledger."""
        st = sh.run(line)
        if st.get("aborted"):
            raise Aborted(st["aborted"])
        if sh.halted is not None:   # the engine ended the session (its --max-gen): what the turn printed is cut short
            raise Aborted("session_end")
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

    def _budget_cap(self):
        """The most one user command may add to the context, whatever is left of the session."""
        return min(self.turn_max, HARD_TOKENS) if self.turn_max else HARD_TOKENS

    def _budget(self, cap=None):
        """Tokens one turn may use. A user command: the user's limit, never past HARD_TOKENS. A build step passes its own `cap`
        (BUILD_TURN_TOKENS) and is not held to the user's limit. Never past the end of the session: a tool that loops for ever
        must not end the engine at its --max-gen, because that ends the session without a rollback."""
        room = max(SESSION_TOKENS - self._ctx, 100_000)
        if cap is not None:
            return min(cap, room)
        return min(self._budget_cap(), room)

    def _refresh(self, extra=0):
        """Sync and open a fresh engine on the state dir when the context has grown past REFRESH_TOKENS, when the coming
        operation (`extra` tokens) would not fit in what is left of the session, or when the engine died (then the pending lines
        bring the session back)."""
        sh = self.shell.sh
        grown = self._ctx - self._base_ctx
        dead = sh.dead
        if not dead and (grown <= 0 or (grown <= REFRESH_TOKENS and self._ctx + extra <= SESSION_TOKENS)):
            return   # nothing grown (a fresh session cannot do better), or there is room for what is coming
        if dead:
            self._note("the engine had stopped; the session was restored from the saved files and the commands run since")
        else:
            with contextlib.suppress(RuntimeError, OSError, ValueError, EOFError):
                self._sync()   # a failed sync leaves the pending lines, which the new engine runs again
        sh.kill()   # an interrupted engine is still running
        self._open()
        with self._st:
            self._stats["refreshes"] += 1

    @staticmethod
    def check_line(cmd):
        """ValueError for a line `run` refuses: more than one line, or one the kernel would cut (over LINE_MAX bytes). The cockpit asks first,
        so the user gets this error and not a message about a label that a line which never runs would have needed."""
        if "\n" in cmd:
            raise ValueError("one line at a time")
        if (n := len(sanitize(cmd).encode())) > LINE_MAX:
            raise ValueError(f"the kernel reads {LINE_MAX} bytes per line and cuts the rest: shorten the line ({n} bytes)")

    def run(self, cmd, tag=None):
        """One kernel line. {"text", "tokens", "seconds", "missing": [names not found], "aborted": None | "cancelled" | ...}.
        An aborted line was rolled back: it never happened. ValueError for a line the kernel would cut (over LINE_MAX bytes).
        `tag`: keys for the journal entry of a tool that the line splices (a typed `tas` of a file from the web: {"web": True})."""
        self.check_line(cmd)
        cmd = sanitize(cmd)
        with self._op("run"):
            self._refresh(self._budget_cap())
            self.shell.turn_max_tokens = self._budget()
            with self._cancellable_turns():
                step = self.shell.run(cmd, tag)
            miss = missing_commands(step["stdout"])
            self._ctx = step["context_tokens"]
            if not step.get("aborted"):
                with self._st:
                    self._stats["tok_s"] = round(step["generated_tokens"] / step["engine_seconds"]) if step["engine_seconds"] else 0
                if step.get("tas") or step.get("persist"):
                    self._publish_kernel()    # the line was `tas` / `persist`, which splice
                if changes_state(cmd, miss):
                    self._remember(cmd, step["generated_tokens"])
                    self._rescan()
                    self._sync_if_costly()
            # a frame the splicer refused (the program is full, a bad frame): the kernel printed it and cannot know
            refused = [f"{r.get('tool_name')}: not added to the weights: {_plain_reason(r.get('reason', 'rejected'))}\n"
                       for r in (*(step.get("persist") or ()), *([step["tas"]] if step.get("tas") else ())) if not r.get("pass")]
            return {"text": strip_echo(step["stdout"]) + "".join(refused), "tokens": step["generated_tokens"], "seconds": round(step["wall_seconds"], 3),
                    "missing": miss, "aborted": step.get("aborted")}

    def _rescan(self):
        """The completion cache after a line that ran and was recorded. The line happened, so a scan the watchdog or a late
        cancel aborts is no news of it: the old cache stays."""
        with contextlib.suppress(Aborted), self._armed() as sh:
            self._scan(sh)

    def _sync_if_costly(self):
        if self._pend_tokens > PENDING_SYNC_TOKENS:
            self._sync()

    def write_file(self, path, text, parents=False):
        """Write text into a ramfs file (through echo lines, so the pending lines and the saved files have it).
        parents=True first makes the folders of an absolute path that are missing (the kernel's mkdir takes one level at a time).
        ValueError when the kernel cannot hold it or refuses it."""
        cmds = write_cmds(path, text)
        folders = [path.rsplit("/", i)[0] for i in range(path.count("/") - 1, 0, -1)] if parents and path.startswith("/") else []
        with self._op("write_file"):
            self._refresh((len(cmds) + len(folders)) * BUILD_LINE_TOKENS)
            with self._st:
                known = set(self._dirs)
            for d in folders:
                if d in known:
                    continue
                self.shell.turn_max_tokens = self._budget()
                step = self.shell.run(f"mkdir {quote(d)}")
                if step.get("aborted"):
                    raise Aborted(step["aborted"])
                if strip_echo(step["stdout"]).strip():   # it exists already (the cached listing can be short) or cannot be made
                    continue
                self._remember(f"mkdir {quote(d)}", step["generated_tokens"])
            for c in cmds:   # not cancellable: a cancel between the lines would leave half a file
                self.shell.turn_max_tokens = self._budget()
                step = self.shell.run(c)
                if step.get("aborted"):
                    raise Aborted(step["aborted"])
                self._remember(c, step["generated_tokens"])
                err = strip_echo(step["stdout"]).strip()
                if err:
                    raise ValueError(err)
            self._ctx = step["context_tokens"]
            self._rescan()
            self._sync_if_costly()

    def build(self, name, source, usage="", by="user", tag=None):
        """Grow a tool: write `source` (Tiny C, function `name`) to a scratch file, tc, tas (verifier, dry-run gate, POST,
        live splice), remove the scratch files. {"ok", "stage": "name"|"tag"|"write"|"tc"|"tas"|"post"|"done", "error", "post",
        "aborted"}. The scratch lines never reach the session's replay log and the user's cwd is untouched. The journal entry
        keeps `source` (evolution needs it) and the keys of `tag` (a dict, for example {"pack": "name"}); both survive a new Base
        ROM and swap_tools. A name that is a command already is refused: the kernel's dispatch chain runs the first splice of a
        name, so a second one would be dead code (edit_tools replaces, renames and removes a grown tool, with one swap).
        `usage` is one line that starts with the tool's name ("wc2 FILE"): it goes into the manifest of user-code.tmk with the
        tool. `by` is "user" or "brain:<name>"; a brain must give a usage, the user may leave it out. A usage or an author that is
        refused (stage "name") stops the build before anything is written or spliced."""
        if not _NAME.fullmatch(name) or len(name) > NAME_MAX:
            return _fail("name", f"{name!r}: a tool name is a letter or _ then letters, digits, _ or -, at most {NAME_MAX} characters")
        if bad := _tag_problem(tag := tag or {}):
            return _fail("tag", bad)
        try:
            usage = check_tool(os.path.join(self.live.out_dir, "ext_tools.json"), name, usage, by)
        except ValueError as e:
            return _fail("name", str(e))
        with self._op("build"):
            if name in self.commands():
                return _fail("name", f"{name!r} is already a command (the first splice of a name wins, so build it under another name; "
                                     "a grown command is replaced, renamed or removed as a whole: edit_tools)")
            def splice(frame):   # still inside the armed, cancellable turns of the compile, as before edit_tools existed
                self._stop_if_cancelled()
                entry = {"source": source, **tag, **({"usage": usage} if usage else {})}
                rec = self.shell.splice_frame(frame, entry, by)   # verifier + dry-run gate + POST + live splice, journaled, described
                post = rec.get("post")
                if post is not None:
                    with self._st:
                        self._stats["post"] = {k: post.get(k) for k in ("ok", "why", "seed", "seconds")}
                if not rec.get("pass"):
                    reason = rec.get("reason", "rejected")
                    return _fail("post" if "POST" in reason else "tas", _plain_reason(reason), post=post,
                                 aborted="cancelled" if "cancelled" in reason else None)
                self._publish_kernel()
                if self.shell.manifest_note:   # the tool is live; its description could not be written (repaired at the next open)
                    self._note(self.shell.manifest_note)
                return {"ok": True, "stage": "done", "error": "", "post": post, "aborted": None}
            res, bad = self._compile(name, source, splice)
            return bad or res

    def _compile(self, name, source, then=None):
        """(the TMKS1 frame of the tool `name` that `source` makes, None) or (None, the failure of build()'s shape). Under the caller's
        _op: the source goes to a scratch file, tc and tas run on it, the scratch files are removed. Nothing of the session changes.
        `then(frame)`, when given, runs before that, inside the armed and cancellable turns: the pair is then (its result, None)."""
        try:
            check_text(SCRATCH_C, source)   # what a kernel file can hold: the same refusal for build() and edit_tools()
        except ValueError as e:
            return None, _fail("write", str(e))
        need = min(BUILD_FIXED_TOKENS + len(source) * BUILD_BYTE_TOKENS, BUILD_MAX_TOKENS)
        self._refresh(need)   # a build never starts in a session it could not finish in
        if self._ctx + need > SESSION_TOKENS:
            return None, _fail("write", f"the source is {len(source)} bytes: building it takes about {need // 10**6}M tokens and a session "
                                        f"holds {(SESSION_TOKENS - self._ctx) // 10**6}M. Split the program into two tools, or shorten it")
        stage, limit = "write", 0
        try:
            # the source goes into the ramfs tables directly (no tokens, no line limit); echo lines only when the tables cannot
            # be written (an older kernel, a removed /tmp)
            scratch = UserFS()
            scratch.set_file(SCRATCH_C, source.encode())
            if dma.mount(self.shell.sh, scratch) is None:
                try:
                    cmds = write_cmds(SCRATCH_C, source)
                except ValueError as e:   # a text line over LINE_MAX
                    return None, _fail("write", str(e))
            else:
                cmds = []
            with self._armed(BUILD_TURN_TOKENS) as sh, self._cancellable_turns():
                for c in cmds:
                    self._stop_if_cancelled()
                    err = strip_echo(self._raw(sh, c)["stdout"]).strip()
                    if err:
                        return None, _fail("write", err)
                stage = "tc"
                self._stop_if_cancelled()
                limit = self._step_limit(sh)
                err = strip_echo(self._raw(sh, f"tc {SCRATCH_C} -n {name} -o {SCRATCH_S}")["stdout"]).strip()
                if err:
                    return None, _fail("tc", err)
                stage = "tas"
                self._stop_if_cancelled()
                limit = self._step_limit(sh)
                out = self._raw(sh, f"tas {SCRATCH_S}")["stdout"]
                frame = find_frame(out)
                if frame is None:
                    return None, _fail("tas", strip_echo(out).strip() or "tas produced no frame")
                return (then(frame) if then else frame), None
        except Aborted as a:
            return None, _fail(stage, _abort_text(a.reason, stage, limit), aborted=a.reason)
        finally:
            self._cleanup()

    def run_apart(self, line, limit=None, stage="tc"):
        """The standard output of one kernel line that only reads (a compiler run on a file), as {"ok", "text", "error"}. The turn is
        undone afterwards, like the scans of the completion cache: no scratch file, no pending line, no history, the cwd and the
        files as they were. It may use `limit` tokens (a build step's, BUILD_TURN_TOKENS, by default: the quiet lines of an app on the
        desktop pass their own, much smaller one), and a cancel stops it."""
        if "\n" in line or len(line.encode()) > LINE_MAX:
            return {"ok": False, "text": "", "error": f"one line of at most {LINE_MAX} bytes"}
        with self._op("run_apart"):
            limit = limit or BUILD_TURN_TOKENS
            self._refresh(limit)
            try:
                with self._armed(limit) as sh, self._cancellable_turns():
                    self._stop_if_cancelled()
                    self._step_limit(sh, limit)
                    text = strip_echo(self._peek(sh, sanitize(line)))
            except Aborted as a:
                return {"ok": False, "text": "", "error": _abort_text(a.reason, stage, limit)}
            return {"ok": True, "text": text, "error": ""}

    def _step_limit(self, sh, cap=None):
        """Arm the watchdog for the next build step: `cap`, or what is left of the session. Returns the limit."""
        limit = self._budget(cap or BUILD_TURN_TOKENS)
        sh.set_limit(limit, self.turn_ms)
        return limit

    def _cleanup(self):
        """Remove the scratch files, whatever happened (unarmed: not cancellable). The kernel lines are not session lines."""
        sh = self.shell.sh
        if sh.halted is None and not sh.dead:
            st = sh.run(f"rm {SCRATCH_C} {SCRATCH_S}")   # the .s is missing after a tc error: rm says so, nothing to do
            if not st.get("aborted"):
                sh.history.pop()
                sh.steps.pop()
                self._ctx = st["context_tokens"]

    # ------------------------------------------------------------------ replace and remove grown tools, copies of the state
    def tool_entries(self):
        """The journal of grown tools (code/ext_tools.json) as a new list of dicts, in splice order: [] when there is none. Reads
        the file only; the engine is not asked."""
        return self._journal()

    def _check_entries(self, entries, current):
        """(the entries as new dicts numbered by position, "") or (None, what is wrong). The kernel dispatches the first splice of
        a name, so a name twice, a reserved or a base name would be dead or dangerous code. Only a frame builds a tool here: a
        text or wfs entry can only be kept as it is in the journal."""
        keep, base, held, seen, out = [_bare(e) for e in current], self.commands() - self.tools(), _held(current), collections.Counter(), []
        for i, e in enumerate(entries):
            if not isinstance(e, dict):
                return None, f"entry {i} is not a dict"
            e = _bare(copy.deepcopy(e))
            kind, name = e.get("kind"), e.get("name")
            if kind not in ("tas", "text", "wfs"):
                return None, f"entry {i}: unknown kind {kind!r}"
            if kind != "tas" and e not in keep:
                return None, f"entry {i}: a {kind} entry can only stay as it is in the journal"
            if kind != "wfs" and e not in keep:   # an entry the journal holds as it is passed these checks when it came in: it may stay
                if not isinstance(name, str) or not _NAME.fullmatch(name) or len(name) > NAME_MAX:
                    return None, f"entry {i}: {name!r} is not a tool name"
                if name in RESERVED or name in base:
                    return None, f"entry {i}: {name!r} is a reserved or base command name"
            key = _key(e)
            seen[key] += 1
            if seen[key] > 1 and (seen[key] > held[key] or e not in keep):   # a repeat the journal holds already stays; a new one is refused
                what = f"the file {e.get('path')!r}" if kind == "wfs" else f"the tool {name!r}"
                return None, f"{what} is in the entries twice"
            if kind == "tas":
                try:
                    framed = parse_frame(e.get("frame"))["name"]
                except (ValueError, TypeError) as ex:
                    return None, f"entry {i} ({name}): the frame is broken ({ex})"
                if framed != name:
                    return None, f"entry {i}: the frame is for {framed!r}, not {name!r}"
                if not isinstance(e.get("source", ""), str):
                    return None, f"entry {i} ({name}): the source is not text"
            try:
                json.dumps(e)
            except (TypeError, ValueError) as ex:
                return None, f"entry {i}: cannot be stored as JSON ({ex})"
            out.append({**e, "generation": i + 1})
        return out, ""

    def _stage_tools(self, stage, entries, current):
        """Base ROM + `entries`, re-spliced into `stage`, and checked cold. None, or what is wrong."""
        old = [_bare(e) for e in current]
        fresh = [e for e in entries if e["kind"] == "tas" and _bare(e) not in old]   # the others were checked when they were spliced
        try:
            base, ks = read_program(KERNEL_TXT), _read_json(ksyms_path(KERNEL_TXT))
            for e in fresh:   # alone on the Base ROM: the verifier's rules on what a frame appends do not depend on its place
                verify_append(base, frame_program(base, ks, parse_frame(e["frame"])))
            userfs.refresh_code_dir(types.SimpleNamespace(code_dir=stage), BUILD)   # it only needs the folder it fills
            L.atomic_write(os.path.join(stage, "ext_tools.json"), json.dumps(entries).encode())
            resplice_live(LiveKernel(self.live.kernel_dir, stage))
        except Exception as e:  # noqa: BLE001  (a frame that does not verify or fit: the entries are refused)
            return f"{e}"[:400]
        script = "".join(e["name"] + "\n" for e in fresh)   # the dry run of what is new
        why = self.shell._engine_gate(os.path.join(stage, "microkernel.bin"), os.path.join(stage, "microkernel.txt"), script, dry_run_ok)
        return _plain_reason("engine gate failed: " + why) if why else None

    def _put_back(self, prev):
        """The files `prev` holds back in code/ (a journal there was none before is removed), under the marker; then the marker
        goes, because the files are whole again. The description of the tools (user-code.tmk) the failed open renewed goes back too."""
        with contextlib.suppress(FileNotFoundError):
            os.replace(os.path.join(prev, CODE_NAME), self.state.code_path)
        with self.shell._splicing():
            for f in TOOL_FILES:
                if os.path.exists(os.path.join(prev, f)):
                    os.replace(os.path.join(prev, f), os.path.join(self.state.code_dir, f))
                else:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(os.path.join(self.state.code_dir, f))
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.state.marker)

    def swap_tools(self, entries, by="host", reason=None):
        """code/ becomes the Base ROM plus exactly these journal entries (tool_entries() shape; edit_tools makes them from edits): a tool
        replaced, removed or added in one step, and the way back. {"ok", "error", "post", "seconds"}. The entries are refused
        before anything is touched when a name is twice, reserved or a base command, a kind is unknown, or a frame is broken.
        They are re-spliced in a folder beside code/, checked cold (the dry run of what is new, the ramfs probe against the
        live weights, POST) and put in place under the `splicing` marker, then the engine is reopened from the state dir and
        POST runs live. Any failure puts the old files back and reopens: the files, the cwd and the tools are as before. A kill
        at any point leaves a state dir that opens with the old or the new set (the next open rebuilds code/ from the journal).
        The same entries as now do nothing. The weights are the same bytes for the same entries. The description of the tools in
        user-code.tmk is renewed by the open that follows (so a kill between the two writes is repaired at the next open); `by` and
        `reason` are what its changelog says, and a swap that fails and puts the old tools back is described as a repair of the host's.
        The usage of an entry is its own: it stays in the journal."""
        with self._op("swap_tools"):
            return self._swap(entries, by, reason)

    def _swap(self, entries, by="host", reason=None):
        """swap_tools under the caller's _op."""
        t0 = time.time()

        def result(ok, error="", post=None):
            return {"ok": ok, "error": error, "post": post, "seconds": round(time.time() - t0, 3)}
        current = self._journal()
        new, error = self._check_entries(entries, current)
        if error:
            return result(False, error)
        if [_bare(e) for e in new] == [_bare(e) for e in current]:
            return result(True)
        self._refresh()
        if self.shell.sh.mounted["errors"]:
            return result(False, "the saved files did not load completely, and a swap reopens the session from them: nothing was changed")
        self._sync()   # the files on disk are the session: the reopen below loses nothing
        st = self.state
        stage, prev = os.path.join(st.cache, "swap-stage"), os.path.join(st.cache, "swap-prev")   # leftovers of a kill are emptied here
        shutil.rmtree(prev, ignore_errors=True)
        os.makedirs(prev)
        try:
            if error := self._stage_tools(stage, new, current):
                return result(False, error)
            for f in TOOL_FILES:
                if os.path.exists(os.path.join(st.code_dir, f)):
                    link_or_copy(os.path.join(st.code_dir, f), os.path.join(prev, f))   # the old inode stays when the name is replaced
            if os.path.exists(st.code_path):
                link_or_copy(st.code_path, os.path.join(prev, CODE_NAME))
            try:
                with self.shell._splicing():
                    for f in TOOL_FILES:
                        os.replace(os.path.join(stage, f), os.path.join(st.code_dir, f))
                self.shell.sh.kill()
                self._repair = (by, reason or "replaced the tools")
                self._open()
                post = self.shell.run_post()
                if not post["ok"]:
                    raise RuntimeError("POST failed on the new weights: " + post["why"])
            except Exception as e:  # noqa: BLE001  (anything: the old files and a session on them)
                self.shell.sh.kill()
                self._put_back(prev)
                self._repair = None
                self._open()
                return result(False, f"{e}; the old tools are back"[:400])
            with self._st:
                self._stats["post"] = {k: post.get(k) for k in ("ok", "why", "seed", "seconds")}
            if os.path.exists(os.path.join(prev, "ext_tools.json")):
                with contextlib.suppress(OSError):   # the swap is done: a full disk costs the rollback slot, not an error
                    st.rotate(os.path.join(prev, "ext_tools.json"))
            return result(True, post=post)
        finally:
            self._repair = None
            shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(prev, ignore_errors=True)

    def base_names(self):
        """The names no grown tool can have or touch: the kernel's own commands and the reserved ones. Computed from the kernel, not as
        commands() minus tools(), which would hide a base command that a grown tool shares its name with."""
        return frozenset(BASE_HELP) | frozenset(builtin_names(self.live.builtins)) | RESERVED

    def edit_tools(self, edits, by="user", reason=None):
        """Remove, rename and replace grown tools by name, in one request: `edits` are ("remove", name), ("rename", old, new) and
        ("build", name, source, usage, tag), applied in order (tmk/grown.py plan(): the names, the frames, the sources and the usage lines;
        `usage` and `tag` as build() takes them, both may be left out). What has no frame yet is compiled once under its final name (a build
        that a later edit renames is compiled as the new name, one that is removed not at all), a cancel is looked for, then ONE swap_tools
        puts everything in, checks it cold and rolls it all back on any failure. {"ok", "stage": "plan"|"write"|"tc"|"tas"|"swap"|"done",
        "error", "post", "aborted"} like build(): on a failure nothing is changed (the tools, the weights, the files, the folder and the
        description in user-code.tmk are as before). `by` and `reason` go to that description's changelog; the reason says each edit."""
        with self._op("edit_tools"):
            try:
                edits = [self._checked_build(e, by) if e[0] == "build" else e for e in edits]
            except ValueError as e:
                return _fail("plan", str(e))
            journal = self._journal()
            new, why = grown.plan(journal, edits, self.base_names())
            if new is None:
                return _fail("plan", why)
            for i, e in enumerate(new):
                if "frame" not in e:
                    frame, bad = self._compile(e["name"], e["source"])
                    if bad:
                        return {**bad, "error": f"{e['name']}: {bad['error']}"}
                    new[i] = {**e, "frame": frame}
            try:
                self._stop_if_cancelled()
            except Aborted as a:
                return _fail("swap", _abort_text(a.reason, "swap", 0), aborted=a.reason)
            swap = self._swap(new, by, reason or grown.reason(journal, edits))
            return {"ok": swap["ok"], "stage": "done" if swap["ok"] else "swap", "error": swap["error"], "post": swap["post"], "aborted": None}

    def _checked_build(self, edit, by):
        """The build edit with its usage and tag as build() checks them (ValueError says what to fix): ("build", name, source, usage, tag)."""
        _, name, source, usage, tag = (*edit, "", None)[:5]     # a shorter tuple has no usage or no tag
        if bad := _tag_problem(tag := tag or {}):
            raise ValueError(f"{name}: {bad}")
        return ("build", name, source, check_tool(os.path.join(self.live.out_dir, "ext_tools.json"), name, usage, by), tag)

    def snapshot(self, dest):
        """A copy of the state that a new Runtime(dest) opens with the same files, cwd and tools: the saved files (after a sync),
        the stamp of the Base ROM and code/ (weights and journal, linked where the filesystem can). Nothing else: no reflexes,
        memory, slots or pending lines. RuntimeError when the live session cannot be synced (its files loaded with errors): the
        saved files are not the session then, so no copy is made. An error while copying leaves `dest` part filled: remove it."""
        with self._op("snapshot"):
            self._refresh()
            if self.shell.sh.mounted["errors"]:
                raise RuntimeError("the saved files did not load completely, so the session cannot be copied")
            self._sync()
            st = self.state
            os.makedirs(dest, exist_ok=True)
            for src in (st.fs_path, st.code_path):
                if os.path.exists(src):
                    shutil.copy2(src, dest)
            shutil.copytree(st.code_dir, os.path.join(dest, "code"), ignore=shutil.ignore_patterns("ckpt"), copy_function=link_or_copy)

    def details(self, path="."):
        """[{"name", "type": "dir"|"file", "size"}] from the kernel's own ls and stat (one stat for all entries). A file path
        gives one entry. FileNotFoundError for a missing path. Read-only: the turns are undone."""
        line = f"ls {quote(path)};stat {quote(path)}"
        if not _ANY_PATH.fullmatch(path) or len(line) > LINE_MAX:
            raise ValueError(f"path {path!r}: at most 200 characters, no control characters")
        with self._op("details"):
            self._refresh()
            with self._armed() as sh, self._cancellable_turns():
                try:
                    out = split_records(self._peek(sh, line))
                    last = out[-1].split("\n", 1)[1].strip().rsplit("\n", 1)[-1] if out else ""
                    m = _STAT.fullmatch(last)
                    if m is None:
                        raise FileNotFoundError(path)
                    if m["t"] == "file":
                        return [{"name": path.rstrip("/").rsplit("/", 1)[-1], "type": "file", "size": int(m["n"])}]
                    names = [n for n in out[0].partition("\n")[2].split("\n") if n]
                    base = "" if path in (".", "") else path if path.endswith("/") else path + "/"
                    sizes = self._stat_sizes(sh, [base + n.rstrip("/") for n in names])
                except Aborted as a:
                    raise RuntimeError(f"details aborted ({a.reason})") from None
            return [{"name": n.rstrip("/"), "type": "dir" if n.endswith("/") else "file", "size": sizes.get(base + n.rstrip("/"), 0)}
                    for n in names]

    def _stat_sizes(self, sh, paths):
        """{path: size}: one `stat` over quoted paths packed under the line limit. It prints one line per path, in order, so the
        sizes are paired by position. A path that does not fit a line has no size (0)."""
        sizes, by_arg = {}, {quote(p): p for p in paths if len(quote(p)) + len("stat ") <= LINE_MAX}
        for group in _groups(list(by_arg), " ", LINE_MAX - len("stat ")):
            lines = strip_echo(self._peek(sh, "stat " + " ".join(group))).splitlines()
            if len(lines) == len(group):
                for arg, ln in zip(group, lines):
                    if m := _STAT.fullmatch(ln):
                        sizes[by_arg[arg]] = int(m["n"])
        return sizes

    def _scan(self, sh):
        """Re-list every directory into the completion cache (read-only turns, undone), breadth first. Paths are quoted, the
        records are paired with the requests by position, a directory whose `ls` does not fit a line is skipped, and no more
        than MAX_SCAN_DIRS are listed, so odd names cannot make it loop."""
        dirs, level, seen, cwd = {}, ["/"], {"/"}, "/"
        while level and len(dirs) < MAX_SCAN_DIRS:
            asks = ([("pwd", None)] if not dirs else []) + [(f"ls {quote(d)}", d) for d in level if len(quote(d)) + 3 <= LINE_MAX]
            who = dict(asks)
            for group in _groups([c for c, _ in asks], ";"):
                for cmd, rec in zip(group, split_records(self._peek(sh, ";".join(group)))):
                    body = rec.partition("\n")[2]
                    if cmd == "pwd":
                        cwd = body.strip() or "/"
                    else:
                        dirs[who[cmd]] = [n for n in body.split("\n") if n]
            level = [c for d in level for n in dirs.get(d, []) if n.endswith("/") and (c := d.rstrip("/") + "/" + n[:-1]) not in seen]
            seen.update(level)
        with self._st:
            self._dirs, self._cwd = dirs, cwd

    # ------------------------------------------------------------------ instant answers (never touch the engine)
    def commands(self):
        """Everything the kernel dispatches now, grown tools included."""
        with self._st:
            return set(self._cmds)

    def tools(self):
        """The grown tools only (not the kernel's own commands)."""
        with self._st:
            return set(self._tools)

    def cwd(self):
        """The kernel's working directory as of the last listing (refreshed after every state-changing line)."""
        with self._st:
            return self._cwd

    def folders(self):
        """The folders the ramfs holds (absolute paths, "/" among them), from the cached listing that every state-changing line refreshes."""
        with self._st:
            return frozenset(self._dirs) | {"/"}

    def absent(self, paths):
        """The absolute paths the ramfs no longer holds, from its inode table (no tokens, no turn); None when it cannot be read. The gate drops
        the label of a path that is gone, so a wrong answer must never say gone for a file that is there: when in doubt, None."""
        try:
            with self._op("absent"):
                return dma.absent(self.shell.sh, paths)
        except (OSError, RuntimeError, ValueError, EOFError):
            return None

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
            st = {**self._stats, "context_tokens": self._ctx, "busy": self._busy, "notes": list(self.notes)}
        return {**st, "engine_mb": self._engine_mb(), **{f"dma_{k}": v for k, v in dma.COUNTS.items()}}

    def _engine_mb(self):
        """Resident memory of the engine process (VmRSS), or None: no engine, being replaced, or not Linux."""
        try:
            with open(f"/proc/{self.shell.sh.p.pid}/status") as f:
                return next(round(int(line.split()[1]) / 1024, 1) for line in f if line.startswith("VmRSS:"))
        except (AttributeError, OSError, StopIteration, ValueError, IndexError):
            return None

    def layers(self):
        """The Base ROM and every layer file of the state dir, as the panels show them: name, type, bytes, and the manifest's summary and
        generation when the layer has one. The listing itself is tmk/introspect.py's (headers and manifests only, no body is read)."""
        out = []
        for info in introspect.layers(self.state):
            try:
                size = os.path.getsize(self.live.path("bin") if info.name == "base" else info.file)
            except (AttributeError, OSError):
                size = 0   # no live kernel yet, or the file went away meanwhile
            out.append({"name": info.name, "type": info.type.name, "bytes": size,
                        **({"summary": info.manifest.summary, "generation": info.manifest.generation} if info.manifest else {})})
        return out

    # ------------------------------------------------------------------ cancel / close
    def cancel(self):
        """Abort the running kernel turn from any thread; its state is rolled back and run() reports aborted == "cancelled".
        False when nothing is running. A cancel never hits a later operation, but it does not end with one turn: it keeps
        going until the operation does, so a cancel that arrives between two turns of a build, or just as one ends, stops the
        next turn of that same build. A turn can be over before the signal reaches it, so build() also asks between its steps."""
        with self._st:
            if self._busy is None:
                return False
            op = self._cancelled = self._op_id
        threading.Thread(target=self._cancel_until_taken, args=(op,), daemon=True).start()
        return True

    def _stop_if_cancelled(self):
        with self._st:
            if self._cancelled == self._op_id:
                raise Aborted("cancelled")

    def _cancel_until_taken(self, op):
        while True:
            with self._st:
                if self._op_id != op or self._busy is None:
                    return
                if self._cancellable:
                    self.shell.sh.cancel()   # sends nothing more for a turn it is cancelling already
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
            result = {}
            with contextlib.suppress(Exception):   # closing never raises: a failed sync leaves the pending lines, which the next open runs again
                if self._npend and not self.shell.sh.dead:
                    self._sync()   # a dead engine cannot: the pending lines bring the session back at the next open
            try:
                result = self.shell.sh.close(sync=False)
            except (RuntimeError, OSError):   # the engine is gone already (a terminal's Ctrl+C reaches it too): all is saved
                self.shell.sh.kill()
            finally:
                self._release()
            return result

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
