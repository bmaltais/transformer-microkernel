"""The live weights behind the cockpit: one engine, one kernel session, files and grown tools that survive a restart.

The session lives in the state dir of Milestone 2 (tmk/userfs.py), nothing else:
  user-fs.tmk    files, dirs, cwd (the host's file system is built from it at every open: tmk/vfs.py) and the cockpit's documents (never mounted)
  blobs/         the chunks of the big files
  user-code.tmk  stamp of the Base ROM the grown tools were built against; its manifest lists the grown tools with their usage
  code/, kernel/ the working kernel: Base ROM + grown tools, and its journal ext_tools.json
  slots/         rollback slots
  pending.json   write-ahead: the state-changing lines run since the last sync (replayed at open when the saved state is the
                 one they ran on)
  runtime.lock   flock: one process per state dir

Opening (also used for a context refresh and for a dead engine) = boot, build the files from user-fs.tmk, re-run the pending lines.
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
import weakref
from dataclasses import replace

from . import dma, grown, userfs
from . import layers as L
from . import policy as P
from .console import instruction_count
from .evolve import EvolvingShell, LiveKernel, dry_run_ok, resplice_live
from .history import NAME as HISTORY_NAME
from .history import History, attached, bare, digest, register
from .kernel import BASE_HELP, BUILD, FCAP, KERNEL_TXT, ROOT, builtin_names, ksyms_path
from .manifest import TEXT_MAX
from .runner import ENGINE
from .selfcheck import RESERVED
from .session import changes_state
from .shell import missing_commands, sanitize, strip_echo
from .splice import read_program, verify_append
from .tas import (
    find_frame,
    frame_program,
    parse_frame,
    rename_frame,
    typed,
    writes_files,
)
from .userfs import (
    CODE_NAME,
    FS_NAME,
    TOOL_KINDS,
    Pending,
    StateDir,
    check_tool,
    lock_state,
    refresh_code_dir,
)
from .vfs import DIR, E_DAMAGED, E_FULL, E_POLICY, VFSError

# kernel limits (kernel/microkernel.c): FCAP 131072 (what tc and tas read), ARGCAP 512 (one input line, 511 bytes usable), NAMELEN 16 (a tool name)
LINE_MAX, FILE_MAX, NAME_MAX = 511, FCAP, 15
# The Runtime's engine ends a session at ENGINE_MAX_GEN generated tokens (--max-gen; other users of LiveShell keep the engine's 50M).
# Why 200M: the largest program tc can compile needs about 100M tokens for tc and tas, in one session. The compiled circuit
# keeps its state in int64 arithmetic and the token positions are ints, and the memory is lazy at about 6 MB per million tokens
# (1.2 GB when all of it is used); a session reopens at REFRESH_TOKENS, so only a build ever goes far. All counts below are
# context tokens since boot and keep SESSION_TOKENS under that limit:
#   REFRESH_TOKENS  past this much growth since the open the session is synced and reopened from the state dir (250 to 265 ms, measured 2026-12-15)
#   HARD_TOKENS     one user command may use this much (a loop that never ends is cut here, rolled back)
#   BUILD_TURN_TOKENS  the tc turn and the tas turn of a build may use this much each (measured below)
# Memory is about 6 MB per million tokens on the compiled circuit (550 MB on the generic engine, --no-fused, which is never used here).
# Pending lines that cost more than PENDING_SYNC_TOKENS are synced (a put_files counts a token a byte).
ENGINE_MAX_GEN = 200_000_000
SESSION_TOKENS = ENGINE_MAX_GEN - 1_000_000
REFRESH_TOKENS, HARD_TOKENS, PENDING_SYNC_TOKENS = 15_000_000, 35_000_000, 3_000_000
BUILD_TURN_TOKENS = 150_000_000
# Measured 2026-12-13 (a source written by the host): tc 1250 to 1900 tokens per source byte, tas about 4700 per instruction. The two together
# take 4050 per byte for a dense program (24 KB: 98M), 2700 for an ordinary one (34 KB: 92M), 1200 for one that is half comments.
# What stops a bigger program is tc's output (128 KiB of assembly, "program too big"), at about 100M; the rest of a longer source can only be
# comments and blanks, so an estimate stops growing at BUILD_MAX_TOKENS. Each step may use up to BUILD_TURN_TOKENS. The dry run of the new
# tool has its own 30M.
BUILD_FIXED_TOKENS, BUILD_BYTE_TOKENS, BUILD_MAX_TOKENS = 1_000_000, 4_200, 150_000_000
assert REFRESH_TOKENS + HARD_TOKENS < SESSION_TOKENS and max(BUILD_TURN_TOKENS, BUILD_MAX_TOKENS) < SESSION_TOKENS
MAX_SCAN_DIRS = 64                                        # the completion cache lists at most this many folders
SCRATCH_C, SCRATCH_S = "/tmp/_b.c", "/tmp/_b.s"
_PATH = re.compile(r"[A-Za-z0-9_./-]{1,200}")
_ANY_PATH = re.compile(r"[^\x00-\x1f\x7f]{1,200}")   # a path for details(): spaces and the like are fine
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
TOOL_FILES = ("microkernel.bin", "microkernel.txt", "ext_tools.json")   # what a swap replaces in code/, in this order
ENTRY_KEYS = frozenset({"kind", "name", "frame", "source", "asm", "generation", "usage"})   # a build tag may not use these


def _tag_problem(tag):
    """Why `tag` cannot go into a journal entry (a dict with text keys that is JSON and does not use a key of the entry itself), or ''."""
    try:
        json.dumps(tag)
    except (TypeError, ValueError) as e:
        return f"the tag cannot be stored as JSON ({e})"
    if not isinstance(tag, dict) or not all(isinstance(k, str) for k in tag) or ENTRY_KEYS & tag.keys():
        return f"the tag is a dict with text keys, none of {sorted(ENTRY_KEYS)}"
    return ""


class Aborted(RuntimeError):
    """A kernel turn was aborted (reason: "cancelled", "max_tokens" or "timeout"); the engine rolled its state back."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Held(Exception):
    """Another operation has the runtime (a run, a build) and the caller asked not to wait (`wait=False`)."""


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


def line_abort(reason):
    """(the exit status, one short reason line) of a user line the engine aborted and rolled back: it never happened, so its status is not 0.
    130 (128 + SIGINT) for a cancel, 124 (`timeout`'s) for the token or time limit."""
    why = {"max_tokens": "it used more than the turn's token limit", "timeout": "it ran past the turn's time limit"}.get(reason, reason)
    return (130 if reason == "cancelled" else 124), f"sh: line aborted: {why}; nothing was changed\n"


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


def _key(entry):
    """What a journal entry is about: the kernel runs the first splice of a name, and the last persist of a path overrides the others."""
    return ("path", entry.get("path")) if entry.get("kind") == "wfs" else ("name", entry.get("name"))


def _held(entries):
    """How many entries of the journal are about each key. More than one is legal (persisting a file again, typing `tas` again)."""
    return collections.Counter(_key(e) for e in entries)


def _with_files(new, journal):
    """`new` and, after it, the files saved with persist that `journal` has more of, by count: of a file saved three times, the copies `new` has stay
    and the rest, the newest, are kept."""
    room, files = collections.Counter(map(digest, new)), []
    for e in journal:
        room[digest(e)] -= 1
        if room[digest(e)] < 0 and e.get("kind") == "wfs":
            files.append(e)
    return [*new, *files]


class Rate:
    """Tokens a second and the share of the time busy over the last `WINDOW` seconds, from readings of two running totals: no timer, a reading is the sample (the first one after a quiet gap averages the gap, and says how long it was)."""
    WINDOW = 5.0

    def __init__(self):
        self._s, self._lock = collections.deque(), threading.Lock()

    def add(self, tokens, busy, now=None):
        """(tokens a second, busy share 0 to 1, seconds measured) as of the totals `tokens` and `busy` (seconds); 0, 0, 0 for the first reading."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._s.append((now, tokens, busy))
            while len(self._s) > 2 and now - self._s[1][0] >= self.WINDOW:
                self._s.popleft()
            t0, k0, b0 = self._s[0]
        dt = now - t0
        return (round((tokens - k0) / dt), round(min(1.0, (busy - b0) / dt), 3), round(dt, 3)) if dt > 0 else (0, 0.0, 0.0)


ENGINES = weakref.WeakSet()      # the engines of this process that have a role (`Runtime(role=)`): what `engines()` lists


def engines():
    """One row of each open engine of the process (live, lane, bar, shadow), the live one first: role, pid, device, threads, tokens run, busy seconds, tokens a second and busy share over the last seconds."""
    return [r.engine() for r in sorted((r for r in ENGINES if not r._closed), key=lambda r: (r.role != "live", r.role, id(r)))]


def link_or_copy(src, dst):
    """A hard link when the filesystem has them (the weights are 180 MB, and files of code/ are only ever replaced, never
    written in place), else a copy."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


class Runtime:
    def __init__(self, state_dir, threads=1, turn_max_tokens=HARD_TOKENS, turn_timeout_ms=0, fall_back=True, base=BUILD, role=""):
        self.role = role                    # what this engine is for (live, lane, bar, shadow): the ones with a role are listed by `engines()`
        self._spent, self._rate = [0, 0.0], Rate()      # kernel tokens the engine generated and seconds it was busy, since it opened (`_spend`; a reopen for a refresh counts on)
        if role:
            ENGINES.add(self)
        self.base = base                    # the folder of the Base ROM this engine runs (the lane's is build-out/lane: the base plus the app builtin)
        self.state = StateDir(state_dir)
        self.notes: list[str] = []          # things the user should know (a damaged file, a failed upgrade)
        self.threads = threads
        # turn limits are always armed: only an armed turn has a snapshot to roll back, so only it can be cancelled
        self.turn_max, self.turn_ms = (turn_max_tokens, turn_timeout_ms) if (turn_max_tokens or turn_timeout_ms) else (HARD_TOKENS, 0)
        self._lock = threading.Lock()       # one run / build / details / put_files at a time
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
        self._writers: frozenset[str] = frozenset()
        self._stats = {"tok_s": 0.0, "instructions": 0, "tools": 0, "weights_mb": 0.0, "post": None, "refreshes": 0}
        self._ctx = self._base_ctx = 0
        self.pending = Pending(self.state.pending_path)
        self._tag = ""                      # UserFS.tag of the saved state the pending lines ran on
        self._npend = self._pend_tokens = 0
        self.mounts, self.unmounted = {}, set()      # path -> (`make(vfs)`, displace): the nodes this session's VFS has grafted on (`mount`; a new engine gets them again); the paths a folder of the user's kept
        self.shell, self._repair = None, None     # _repair: (by, reason) of the next open's description of the tools (swap_tools)
        self._lockfd = lock_state(self.state)
        try:
            from .shadow import sweep  # shadow.py imports this module
            sweep(self.state.cache)     # we hold the lock: what a killed trial left there belongs to nobody
            fell = self._open_or_fall_back() if fall_back else self._open()      # fall_back=False: a cache (the bar) is dropped, not walked back (#85)
            self.history = History(self.state, self.shell.base_abi)
            register(self.history)      # the one History of this state dir in this process: the live layers record into it too
            for note in (self.history.note, self.history.start(self._journal(), *fell) if fell else self.history.start(self._journal())):
                if note:
                    self._note(note)
        except BaseException:
            self._release()
            if self.shell is not None:
                self.shell.sh.kill()
            raise

    def mount(self, path, make, displace=False):
        """Graft the node `make(vfs)` makes at `path` in the session's files (see `VFS.mount`), now and in every engine that is opened after this one.
        `displace`: the host's own folder, always mounted: what a state from before it held there is moved aside (`VFS.mount`), not left to hide the mount."""
        self.mounts[path] = (make, displace)
        self._graft(path, make, displace)

    def _graft(self, path, make, displace=False):
        """A file of the user's where the mount goes is a note, and the session goes on without it: nothing of theirs is moved or deleted
        (a `displace` mount moves it beside the mount and says where: the files are kept, and the folder is the host's)."""
        sh = self.shell.sh
        try:
            if moved := sh.vfs.mount(path, make(sh.vfs), displace):
                self._note(f"{path} is now a folder of the host's, read-only: what you had there is in {moved}")
            self.unmounted.discard(path)
        except ValueError as e:
            self.unmounted.add(path)
            self._note(f"{path} is not shown to a brain: {e}. Your files there are left as they are, and a write there is a plain file")
        if sh.vfs.path_of(sh.cwd_node()) is None:      # the working folder was an empty folder the mount replaced
            sh._turn_on(0)
            self._scan(sh)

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
            refresh_code_dir(st, self.base, os.path.join(ROOT, "kernel"))
        elif not os.path.exists(st.kernel_dir):
            shutil.copytree(os.path.join(ROOT, "kernel"), st.kernel_dir)
        journal = os.path.join(st.code_dir, "ext_tools.json")
        live = LiveKernel(st.kernel_dir, st.code_dir, generation=len(self._read_journal(journal)))
        self.live = live
        self.shell = EvolvingShell(live, NoProposer(), os.path.join(st.path, "evolution.jsonl"), workers=0, threads=self.threads,
                                   auto_optimize=False, state_dir=st, base_dir=self.base, **self._rom(),
                                   turn_max_tokens=self.turn_max or None, turn_timeout_ms=self.turn_ms or None,
                                   max_gen=ENGINE_MAX_GEN, repair=self._repair)
        self.shell.ledger.max_failures = 0   # nothing is ever "ready" to grow or optimize
        sh = self.shell.sh
        for path, (make, displace) in self.mounts.items():      # a new engine has a new VFS
            self._graft(path, make, displace)
        self._announce(sh.mounted, self.shell)
        self._ctx = self._base_ctx = sh.steps[-1]["context_tokens"] if sh.steps else (sh.mounted.get("context") or sh.boot["context"])
        self._publish_kernel()
        self._tag = sh.userfs.tag()   # the saved state the pending lines ran on
        lines, dropped = self.pending.lines(self._tag)
        self._npend = self._pend_tokens = 0
        if lines and self.pending.kernel() != self.shell.base_abi.hex():   # the lines ran on another kernel (or an older file): a command may mean something else now
            kept = self.pending.set_aside()
            self._note(f"{len(lines)} unsaved command(s) of the last session ran on another kernel, so they were not run again: they are in {kept}")
            lines = []
        if not lines and not sh._mount_had_errors:   # a state that did not load tells nothing about the lines: they stay as they are
            self.pending.clear()   # nothing to run again, and a stale header must not tag the next lines
        if dropped:
            self._note(f"{dropped} command(s) of the last session were not run again: the saved files changed after them")
        lost, self.replaying = 0, True      # (a mount that a line writes to takes no write meanwhile: `uifiles.Place`)
        try:
            with self._armed():
                for ln in lines:
                    try:
                        with sh.vfs.scoped(*(ln.scopes or sh.scopes())):   # under the scopes it first ran under
                            if ln.data is None:
                                self._pend_tokens += self._raw(sh, ln)["generated_tokens"]
                            else:
                                sh.vfs.write_file(str(ln), ln.data)     # a put_files row: no kernel line, no tokens
                    except Aborted:
                        lost += 1
                    except (RuntimeError, OSError, EOFError, VFSError):   # the engine died on it, or a file would not be written again: it would at every start
                        sh.kill()
                        kept = self.pending.set_aside()
                        self._note(f"re-running the unsaved commands of the last session failed or stopped the engine: they are in "
                                   f"{kept}, and the session starts from the saved files")
                        return self._open()
        finally:
            self.replaying = False
        self._npend = len(lines) - lost
        if lines:
            self._note(f"{len(lines) - lost} unsaved command(s) of the last session were run again")
        if lost:
            self._note(f"{lost} unsaved command(s) of the last session ran too long and were dropped")
            self._sync()
        self._base_ctx = self._ctx
        self._scan(sh)

    def _rom(self):
        """What a Base ROM other than the repo's (the lane's) tells the shell: its engine and the fingerprint of its program."""
        if self.base == BUILD:
            return {}
        return {"engine": os.path.join(self.base, os.path.basename(ENGINE)), "base_abi": L.compute_base_abi_hash(os.path.join(self.base, "microkernel.txt"))}

    def _open_or_fall_back(self):
        """_open, and when the newest state does not open (#85): the last good one, the tool journal of before the newest tool change that history.tmk
        keeps, then the original system, the Base ROM with only the files saved with persist. code/ is rebuilt from the Base ROM and that journal by the
        recovery of a killed swap (the splicing marker). None, or (the reason the history records for the tools it went back to, the newest journal):
        the change is recorded with the text of the newest tools, so :undo brings them back. When nothing opens, the newest journal is put back (and
        the marker left: the next start rebuilds it) and the first error is raised."""
        try:
            self._open()
            return None
        except (OSError, MemoryError):      # transient (a full disk, no memory): the state is not to blame, nothing is walked back
            raise
        except Exception as e:  # noqa: BLE001 - whatever stops the newest state from opening: the start goes on with an older one
            first = e
        st, path = self.state, os.path.join(self.state.code_dir, "ext_tools.json")
        self._kill_partial()
        newest = self._read_journal(path)
        if os.path.exists(path):
            shutil.copyfile(path, path + ".failed")      # the newest journal as it was, whatever happens to the history
        h = History(st, L.compute_base_abi_hash(KERNEL_TXT))
        tries = []
        c = next((c for c in reversed(h.changes()) if not c["undone"] and not c["layer"]), None)
        if c is not None and (old := h.entries(c["before"], newest)) is not None:
            tries.append((f"the tools of before change {c['n']}", _with_files(old, newest)))
        tries.append(("the original system (the Base ROM and the files saved with persist)", [e for e in newest if e.get("kind") == "wfs"]))
        for what, entries in tries:
            if entries == newest:      # the same state again: it would fail the same way (a damaged engine, a start limit)
                continue
            self._reset_tools(entries)
            try:
                self._open()
            except Exception:  # noqa: BLE001
                self._kill_partial()
                continue
            self._note(f"the newest tools did not start ({type(first).__name__}: {str(first)[:200]}); started with {what} instead. "
                       ":undo brings the newer tools back")
            return f"the newest tools did not start: went back to {what}", newest
        self._reset_tools(newest)
        raise first

    def _reset_tools(self, entries):
        """code/ is to be rebuilt from the Base ROM and these journal entries at the next open: the journal written, the splicing marker set."""
        st = self.state
        with open(st.marker, "w") as f:      # the marker first: a kill after it rebuilds code/ from whichever journal is there
            f.write("splicing\n")
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(os.path.dirname(st.marker) or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        L.atomic_write(os.path.join(st.code_dir, "ext_tools.json"), json.dumps(entries).encode())

    def _read_journal(self, path):
        """The tool journal at path ([] when there is none). A damaged one is set aside (.corrupt) and rebuilt from the head history.tmk keeps,
        when it has the text of every entry, else []; code/ is rebuilt from it at the next open (the splicing marker)."""
        if not os.path.exists(path):
            return []
        try:
            got = _read_json(path)
            if isinstance(got, list):
                return got
        except ValueError:      # (json and utf-8 errors)
            pass
        h = History(self.state, L.compute_base_abi_hash(KERNEL_TXT))
        head = h._doc["head"]
        entries = (h.entries(head, []) if head else None) or []
        shutil.copyfile(path, path + ".corrupt")
        if path == os.path.join(self.state.code_dir, "ext_tools.json"):
            self._reset_tools(entries)
        else:
            L.atomic_write(path, json.dumps(entries).encode())
        self._note(f"the tool journal was damaged (kept as {os.path.basename(path)}.corrupt): rebuilt with {len(entries)} entries from history.tmk")
        return entries

    def _kill_partial(self):
        if self.shell is not None:
            with contextlib.suppress(Exception):
                self.shell.sh.kill()
            self.shell = None

    def _announce(self, mounted, shell):
        """Notes in plain words for what the open found."""
        if mounted.get("warning"):
            self._note(mounted["warning"])
        if mounted["errors"]:
            self._note(f"some saved files could not be loaded ({mounted['errors'][0]}); {FS_NAME} is left as it is and is not "
                       "written back")
        if mounted.get("missing"):
            self._note(f"{len(mounted['missing'])} saved file(s) lost data in the store and cannot be read: "
                       f"{', '.join(mounted['missing'][:3])}{' ...' if len(mounted['missing']) > 3 else ''}")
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
        """user-fs.tmk <- the live files, then clear the pending lines. A kill between the two is safe: the file then no longer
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
        self.pending.add(self._tag, line, self.shell.sh.scopes(), self.shell.base_abi.hex())
        self._npend += 1
        self._pend_tokens += tokens

    def _journal(self):
        p = os.path.join(self.live.out_dir, "ext_tools.json")
        return self._read_journal(p)

    def _publish_kernel(self):
        """What stats(), commands() and tools() report about the weights now (after open and after a splice)."""
        entries = [t for t in self._journal() if t.get("kind", "text") in TOOL_KINDS]
        tools = [t["name"] for t in entries]
        with self._st:
            self._tools = frozenset(tools)
            self._writers = frozenset(t["name"] for t in entries if writes_files(t))
            self._cmds = frozenset(BASE_HELP) | frozenset(builtin_names(self.live.builtins)) | self._tools
            self._stats.update(instructions=instruction_count(self.live.path("txt")) or 0, tools=len(tools),
                               weights_mb=round(os.path.getsize(self.live.path("bin")) / 1e6, 1))

    # ------------------------------------------------------------------ operations
    @contextlib.contextmanager
    def _op(self, name, wait=True):
        """One operation at a time. `wait=False`: Held when another one has the runtime (a thread that must answer within a moment tries and goes on)."""
        if not self._lock.acquire(blocking=wait):
            raise Held(name)
        try:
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
        finally:
            self._lock.release()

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
        self._spend(st)
        if st.get("aborted"):
            raise Aborted(st["aborted"])
        if sh.halted is not None:   # the engine ended the session (its --max-gen): what the turn printed is cut short
            raise Aborted("session_end")
        sh.history.pop()
        sh.steps.pop()
        self._ctx = st["context_tokens"]
        return st

    def _spend(self, step):
        """What one line cost the engine, as the session measured it (an aborted line says 0 tokens: it was taken back; its time still counts)."""
        with self._st:
            self._spent[0] += step["generated_tokens"]
            self._spent[1] += step["wall_seconds"]

    def engine(self):
        """This engine as a row of `engines()`: all of it measured (the pid and device the process was started with, the counters of `_spend`), none estimated."""
        with self._st:
            tokens, busy = self._spent
        p = getattr(self.shell.sh, "p", None)
        tok_s, share, seconds = self._rate.add(tokens, busy)
        return {"role": self.role, "pid": p.pid if p is not None and p.poll() is None else None, "device": getattr(self.shell.sh, "device", ""), "threads": self.threads,
                "tokens": tokens, "busy_s": round(busy, 3), "tok_s": tok_s, "busy": share, "window_s": seconds, "rss_mb": self._engine_mb()}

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
        self.peeked = st["generated_tokens"]
        return st["stdout"]

    def _budget_cap(self):
        """The most one user command may add to the context, whatever is left of the session."""
        return min(self.turn_max, HARD_TOKENS) if self.turn_max else HARD_TOKENS

    def _retry_room(self, cmd):
        """True when a line cut off at the 35M-token limit may run once more with a build step's budget: it runs tc or a grown tool (never a name: any
        tool), nobody (the person, the policy) set a limit of their own, and the session has the room. The cut line left nothing behind, so the second run is exact."""
        return (self.turn_max == HARD_TOKENS and self._budget(BUILD_TURN_TOKENS) > self._budget()
                and bool(P.refused_word(cmd, ("tc", *self.tools()))))

    def _budget(self, cap=None):
        """Tokens one turn may use. A user command: the user's limit, never past HARD_TOKENS. A build step passes its own `cap`
        (BUILD_TURN_TOKENS) and is not held to the user's limit. Never past the end of the session: a tool that loops for ever
        must not end the engine at its --max-gen, because that ends the session without a rollback."""
        room = max(SESSION_TOKENS - self._ctx, 100_000)
        if cap is not None:
            return min(cap, room)
        return min(self._budget_cap(), room)

    def _refresh(self, extra=0, wait=True):
        """Sync and open a fresh engine on the state dir when the context has grown past REFRESH_TOKENS, when the coming
        operation (`extra` tokens) would not fit in what is left of the session, or when the engine died (then the pending lines
        bring the session back). `wait=False`: Held when one is due (a thread that must answer within a moment never runs a sync and a replay)."""
        sh = self.shell.sh
        grown = self._ctx - self._base_ctx
        dead = sh.dead or sh.halted is not None   # a halted engine (its --max-gen ended the session) answers nothing: the pending lines bring the session back
        if not dead and (grown <= 0 or (grown <= REFRESH_TOKENS and self._ctx + extra <= SESSION_TOKENS)):
            return   # nothing grown (a fresh session cannot do better), or there is room for what is coming
        if not wait:
            raise Held("refresh")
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
        """ValueError for a line `run` refuses: more than one line, or one the kernel would refuse (over LINE_MAX bytes). The cockpit asks first,
        so the user gets this error and not a message about a label that a line which never runs would have needed."""
        if "\n" in cmd:
            raise ValueError("one line at a time")
        if (n := len(sanitize(cmd).encode())) > LINE_MAX:
            raise ValueError(f"the kernel reads {LINE_MAX} bytes per line and refuses a longer one: shorten the line ({n} bytes)")

    def run(self, cmd, tag=None, watch=None, before_retry=None):
        """One kernel line. {"text", "tokens", "seconds", "missing": [names not found], "aborted": None | "cancelled" | ..., "exit": the line's exit status}.
        An aborted line was rolled back: it never happened, and says so: its exit status is 124 (token or time limit) or 130 (cancelled), `text` one reason line. ValueError for a line the kernel would refuse (over LINE_MAX bytes).
        `tag`: keys for the journal entry of a tool that the line splices (a typed `tas` of a file from the web: {"web": True}).
        `watch` (gate.Watch): its write(path) and move(old, new) are called by the VFS before a file changes; an exception refuses the change.
        `before_retry`: a line cut off at the usual limit that runs tc or a grown tool runs once more with a build step's budget, but only for a caller that gives this: it
        is called before the second run and must put back whatever the line changed outside the VFS (which the abort rolled back itself), so the line happens once. A caller
        with no such state to reset, or one that must not pay twice (an :evolve case), runs the line once."""
        self.check_line(cmd)
        cmd = sanitize(cmd)
        with self._op("run"):
            self._refresh(self._budget_cap())
            self.shell.turn_max_tokens = self._budget()
            retried = 0
            with (watch.hooked(self.shell.sh.vfs) if watch is not None else contextlib.nullcontext()), self._cancellable_turns():
                step = self.shell.run(cmd, tag)
                self._spend(step)
                if step.get("aborted") == "max_tokens" and before_retry is not None and self._retry_room(cmd):
                    before_retry()
                    retried = self._budget(BUILD_TURN_TOKENS)      # the line was rolled back: it runs again from the same state, with what a build step may use
                    self.shell.turn_max_tokens = retried
                    step = self.shell.run(cmd, tag)
                    self._spend(step)
            miss = missing_commands(step["stdout"])
            self._ctx = step["context_tokens"]
            if not step.get("aborted"):
                with self._st:
                    self._stats["tok_s"] = round(step["generated_tokens"] / step["engine_seconds"]) if step["engine_seconds"] else 0
                if step.get("tas") or step.get("persist"):
                    self._publish_kernel()    # the line was `tas` / `persist`, which splice
                    word = "tas" if step.get("tas") else "persist"
                    if self.history.record(self._journal(), "user", f"ran {word}"):
                        self._note(f"{HISTORY_NAME} could not be written, so :undo cannot take back what {word} added")
                if changes_state(cmd, miss) or self.shell.sh.vfs.changed:   # a tool may write files too
                    self._remember(cmd, step["generated_tokens"])
                    self._rescan()
                    self._sync_if_costly()
            # a frame the splicer refused (the program is full, a bad frame): the kernel printed it and cannot know
            refused = [f"{r.get('tool_name')}: not added to the weights: {_plain_reason(r.get('reason', 'rejected'))}\n"
                       for r in (*(step.get("persist") or ()), *([step["tas"]] if step.get("tas") else ())) if not r.get("pass")]
            status, said = line_abort(step["aborted"]) if step.get("aborted") else (None, "")
            return {"text": strip_echo(step["stdout"]) + "".join(refused) + said, "tokens": step["generated_tokens"], "seconds": round(step["wall_seconds"], 3),
                    **({"retried": retried} if retried else {}), "missing": miss, "aborted": step.get("aborted"), "exit": status if status else 0 if self.shell.sh.halted is not None else dma.status(self.shell.sh)}   # a halted engine answers no peek

    def _rescan(self):
        """The completion cache after a line that ran and was recorded."""
        self._scan(self.shell.sh)

    def _sync_if_costly(self):
        if self._pend_tokens > PENDING_SYNC_TOKENS and self.shell.sh.halted is None and not self.shell.sh.dead:   # a halted engine answers no peek: the pending lines stay
            self._sync()

    def put_files(self, files: dict, parents=False, watch=None):
        """Write each `files` entry (path -> bytes) into the files straight away (the host's files service: no kernel line, so no tokens, and any size up to
        FILE_MAX each), all or none. It passes what a line's writes pass: the session's scopes and `watch` (see `run`), whose refusal leaves nothing changed.
        The bytes are write-ahead like a line (`put` rows of the pending file, one write and one fsync for the batch, run again by the next open in their order),
        so a kill loses nothing. A file may hold any bytes but the control ones the kernel drops (all but tab and newline below 32). parents=True first makes
        the folders that are missing. ValueError when a file cannot be written."""
        for path, data in files.items():
            check_path(path)
            if len(data) > FILE_MAX:
                raise ValueError(f"{path}: {len(data)} bytes do not fit: {FILE_MAX} bytes at most")
        with self._op("put_files"):
            self._refresh()
            sh = self.shell.sh
            vfs = sh.vfs
            files = {P.norm(path, self.cwd()): data for path, data in files.items()}     # the host's calls start at the root; a line's names start at the working folder
            new = [path for path in files if not vfs.exists(path)]
            for path in new:
                if not parents and not vfs.exists(path.rpartition("/")[0] or "/"):
                    raise ValueError(f"cannot write {path}: the folder does not exist")
            vfs.begin()     # a new turn: `watch` hears of each path again, and a refusal below takes back what was made
            try:
                with watch.hooked(vfs) if watch else contextlib.nullcontext():
                    for path, data in files.items():
                        vfs.write_file(path, data)
                if files:
                    self.pending.put(self._tag, files, sh.scopes(), self.shell.base_abi.hex())
            except (VFSError, OSError) as e:
                vfs.rollback()
                if not isinstance(e, VFSError):
                    raise     # the pending file could not be written: nothing was kept
                why = {E_POLICY: "denied by policy", E_FULL: "no room left", E_DAMAGED: "the file is damaged"}.get(e.code, "it is a folder, its folder is a file, or the name or bytes are not allowed (control characters other than tab and newline)")
                raise ValueError(f"cannot write {next(iter(files)) if len(files) == 1 else 'the files'}: {why}") from None
            self._npend += len(files)
            self._pend_tokens += sum(map(len, files.values()))     # a pending byte weighs a token against PENDING_SYNC_TOKENS: the pending file stays small
            if new:
                self._rescan()     # a file that was there changes no name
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
        return self._build(name, usage, by, tag, {"source": source})

    def build_asm(self, name, asm, usage="", by="user", tag=None):
        """Install a tool from assembly text (the content of any .tas file: tc's output, a tool's, a brain's own; the caller read it and judged the
        read): `tas` assembles it, the frame is renamed `name`, and then everything `build` does follows (the name, the usage, the author, the
        tag, the verifier, the dry run, POST, the live splice, the journal and the history, so `:undo` takes it back). The journal entry keeps `asm`
        where `build` keeps `source`, and `tas.typed` reads that as a tool without raw stores: the verifier holds it to what a tc tool may do, now
        and at every later re-splice. Same result as `build`."""
        return self._build(name, usage, by, tag, {"asm": asm})

    def _build(self, name, usage, by, tag, text):
        """`build` and `build_asm`: `text` is {"source": Tiny C} or {"asm": assembly}."""
        if not _NAME.fullmatch(name) or len(name) > NAME_MAX:
            return _fail("name", f"{name!r}: a tool name is a letter or _ then letters, digits, _ or -, at most {NAME_MAX} characters")
        if bad := _tag_problem(tag := tag or {}):
            return _fail("tag", bad)
        try:
            usage = check_tool(os.path.join(self.live.out_dir, "ext_tools.json"), name, usage or "", by)
        except ValueError as e:
            return _fail("name", str(e))
        with self._op("build"):
            if name in self.commands():
                return _fail("name", f"{name!r} is already a command (the first splice of a name wins, so build it under another name; "
                                     "a grown command is replaced, renamed or removed as a whole: edit_tools)")
            def splice(frame):   # still inside the armed, cancellable turns of the compile, as before edit_tools existed
                self._stop_if_cancelled()
                entry = {**text, **tag, **({"usage": usage} if usage else {})}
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
                if self.history.record(self._journal(), by, f"built the tool {name}"):
                    self._note(f"{name} is built but {HISTORY_NAME} could not be written, so :undo cannot take it back (:rm-cmd {name} does)")
                return {"ok": True, "stage": "done", "error": "", "post": post, "aborted": None}
            res, bad = self._compile(name, text.get("source"), splice, text.get("asm"))
            return bad or res

    def _compile(self, name, source, then=None, asm=None):
        """(the TMKS1 frame of the tool `name` that `source` makes, None) or (None, the failure of build()'s shape). Under the caller's
        _op: the source goes to a scratch file, tc and tas run on it, the scratch files are removed. Nothing of the session changes.
        `asm` instead of `source`: assembly text, so only tas runs (on a scratch file too) and the frame is named `name`.
        `then(frame)`, when given, runs before that, inside the armed and cancellable turns: the pair is then (its result, None)."""
        text = source if asm is None else asm
        try:
            check_text(SCRATCH_S if asm is not None else SCRATCH_C, text)   # what a kernel file can hold: the same refusal for build() and edit_tools()
        except ValueError as e:
            return None, _fail("write", str(e))
        need = min(BUILD_FIXED_TOKENS + len(text) * BUILD_BYTE_TOKENS, BUILD_MAX_TOKENS)
        self._refresh(need)   # a build never starts in a session it could not finish in
        if self._ctx + need > SESSION_TOKENS:
            return None, _fail("write", f"the source is {len(text)} bytes: building it takes about {need // 10**6}M tokens and a session "
                                        f"holds {(SESSION_TOKENS - self._ctx) // 10**6}M. Split the program into two tools, or shorten it")
        stage, limit = "write", 0
        vfs = self.shell.sh.vfs
        try:
            # the source goes into the host's files directly (no tokens, no line limit); host work is not bound by the policy's scopes
            with vfs.unscoped(), self._armed(BUILD_TURN_TOKENS) as sh, self._cancellable_turns():
                where = SCRATCH_S if asm is not None else SCRATCH_C
                try:
                    vfs.write_file(where, text.encode())
                except VFSError as e:
                    return None, _fail("write", f"the source could not be written to {where} ({e})")
                if asm is None:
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
                frame = rename_frame(frame, name)
                return (then(frame) if then else frame), None
        except Aborted as a:
            return None, _fail(stage, _abort_text(a.reason, stage, limit), aborted=a.reason)
        finally:
            self._cleanup()

    def refresh(self, extra=0):
        """A fresh engine now when the next operation (`extra` tokens) would need one (`_refresh`): a caller that watches what that operation alone reads asks first,
        so the replay and the scan of a new engine are not counted as its own."""
        with self._op("refresh"):
            self._refresh(extra)

    peeked = 0      # the tokens the last quiet line generated (`run_apart` says them: an app's trial counts its budget in them)

    def run_apart(self, line, limit=None, stage="tc"):
        """The standard output of one kernel line that only reads (a compiler run on a file), as {"ok", "text", "error", "tokens"}. The turn is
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
            return {"ok": True, "text": text, "error": "", "tokens": self.peeked}

    def _step_limit(self, sh, cap=None):
        """Arm the watchdog for the next build step: `cap`, or what is left of the session. Returns the limit."""
        limit = self._budget(cap or BUILD_TURN_TOKENS)
        sh.set_limit(limit, self.turn_ms)
        return limit

    def _cleanup(self):
        """Remove the scratch files, whatever happened: host work, no kernel line (the .s is missing after a tc error)."""
        vfs = self.shell.sh.vfs
        with vfs.unscoped():
            for path in (SCRATCH_C, SCRATCH_S):
                with contextlib.suppress(VFSError):
                    vfs.remove(path)

    # ------------------------------------------------------------------ replace and remove grown tools, copies of the state
    def tool_entries(self):
        """The journal of grown tools (code/ext_tools.json) as a new list of dicts, in splice order: [] when there is none. Reads
        the file only; the engine is not asked."""
        return self._journal()

    def _check_entries(self, entries, current, known=None):
        """(the entries as new dicts numbered by position, "") or (None, what is wrong). The kernel dispatches the first splice of
        a name, so a name twice, a reserved or a base name would be dead or dangerous code. Only a frame builds a tool here: a
        text or wfs entry can only be kept as it is in the journal. `known`, for an undo, is the list that is put back: it was in force once,
        so what it holds twice or in another kind stays (its names are still checked)."""
        keep, base, seen, out = [bare(e) for e in current], self.commands() - self.tools(), collections.Counter(), []
        known = known or current
        held, was = _held(known), [bare(e) for e in known]
        for i, e in enumerate(entries):
            if not isinstance(e, dict):
                return None, f"entry {i} is not a dict"
            e = bare(copy.deepcopy(e))
            kind, name = e.get("kind"), e.get("name")
            if kind not in ("tas", "text", "wfs"):
                return None, f"entry {i}: unknown kind {kind!r}"
            if kind != "tas" and e not in was:
                return None, f"entry {i}: a {kind} entry can only stay as it is in the journal"
            if kind != "wfs" and e not in keep:   # an entry the journal holds as it is passed these checks when it came in: it may stay
                if not isinstance(name, str) or not _NAME.fullmatch(name) or len(name) > NAME_MAX:
                    return None, f"entry {i}: {name!r} is not a tool name"
                if name in RESERVED or name in base:
                    return None, f"entry {i}: {name!r} is a reserved or base command name"
            key = _key(e)
            seen[key] += 1
            if seen[key] > 1 and (seen[key] > held[key] or e not in was):   # a repeat the journal holds already stays; a new one is refused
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
        old = [bare(e) for e in current]
        fresh = [e for e in entries if e["kind"] == "tas" and bare(e) not in old]   # the others were checked when they were spliced
        try:
            base, ks = read_program(KERNEL_TXT), _read_json(ksyms_path(KERNEL_TXT))
            for e in fresh:   # alone on the Base ROM: the verifier's rules on what a frame appends do not depend on its place
                verify_append(base, frame_program(base, ks, parse_frame(e["frame"]), typed(e)))
            userfs.refresh_code_dir(types.SimpleNamespace(code_dir=stage), BUILD)   # it only needs the folder it fills
            L.atomic_write(os.path.join(stage, "ext_tools.json"), json.dumps(entries).encode())
            resplice_live(LiveKernel(self.live.kernel_dir, stage))
        except Exception as e:  # noqa: BLE001  (a frame that does not verify or fit: the entries are refused)
            return f"{e}"[:400]
        script = "".join(e["name"] + "\n" for e in fresh)   # the dry run of what is new
        why = self.shell._engine_gate(os.path.join(stage, "microkernel.bin"), os.path.join(stage, "microkernel.txt"), script, dry_run_ok,
                                      files=any(writes_files(e) for e in fresh))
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
        The usage of an entry is its own: it stays in the journal. The change is in history.tmk before any file changes (`change` of the result is
        its number, None when nothing changed): a kill leaves it pending, and the next start settles it against the journal."""
        with self._op("swap_tools"):
            return self._swap(entries, by, reason)

    def _swap(self, entries, by="host", reason=None, undo=None, renamed=()):
        """swap_tools under the caller's _op. `undo`: the number of the change this swap takes back; `renamed`: (old, new) of each rename."""
        t0, change = time.time(), None

        def result(ok, error="", post=None):
            return {"ok": ok, "error": error, "post": post, "seconds": round(time.time() - t0, 3), "change": change}
        current = self._journal()
        new, error = self._check_entries(entries, current, entries if undo else None)
        if error:
            return result(False, error)
        if undo is None and [bare(e) for e in new] == [bare(e) for e in current]:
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
            if (change := self.history.begin(by, reason or "replaced the tools", current, new, undo, renamed)) is None:
                return result(False, f"the record of this change could not be written to {HISTORY_NAME}, so nothing was changed")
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
                self.history.finish(False)
                change = None
                return result(False, f"{e}; the old tools are back"[:400])
            if err := self.history.finish(True):   # the file is settled at the next start
                self._note(f"{HISTORY_NAME} could not be written ({err}): change {change} is settled at the next start")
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

    def edit_tools(self, edits, by="user", reason=None, unrecorded=False):
        """Remove, rename and replace grown tools by name, in one request: `edits` are ("remove", name), ("rename", old, new) and
        ("build", name, source, usage, tag[, asm: assembly text, then `source` is None]), applied in order (tmk/grown.py plan(): the names, the frames, the sources and the usage lines;
        `usage` and `tag` as build() takes them, both may be left out). What has no frame yet is compiled once under its final name (a build
        that a later edit renames is compiled as the new name, one that is removed not at all), a cancel is looked for, then ONE swap_tools
        puts everything in, checks it cold and rolls it all back on any failure. {"ok", "stage": "plan"|"write"|"tc"|"tas"|"swap"|"done",
        "error", "post", "aborted"} like build(): on a failure nothing is changed (the tools, the weights, the files, the folder and the
        description in user-code.tmk are as before). `by` and `reason` go to that description's changelog; the reason says each edit. `unrecorded`: the change is
        left out of the history `:undo` reads (the host's own edit at a start: the shipped packs)."""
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
                    frame, bad = self._compile(e["name"], e.get("source"), asm=e.get("asm"))
                    if bad:
                        return {**bad, "error": f"{e['name']}: {bad['error']}"}
                    new[i] = {**e, "frame": frame}
            try:
                self._stop_if_cancelled()
            except Aborted as a:
                return _fail("swap", _abort_text(a.reason, "swap", 0), aborted=a.reason)
            swap = self._swap(new, by, reason or grown.reason(journal, edits), renamed=[e[1:] for e in edits if e[0] == "rename"])
            if unrecorded and swap["ok"] and swap["change"]:
                self.history.forget(swap["change"])
            return {"ok": swap["ok"], "stage": "done" if swap["ok"] else "swap", "error": swap["error"], "post": swap["post"], "aborted": None}

    def undo(self, n=None, by="user", layers=None):
        """Take back change `n` of history.tmk and every change after it that is not taken back, or the newest one, whatever it changed (#85): the
        grown tools or a live layer (ui.tmk, style.tmk, components.tmk, skills.tmk). `layers`: only the newest change of these (names, "" for the
        tools). Newest first, in steps: a run of tool changes is one swap, checked cold like any other; a layer change is one write through the layer.
        Each step is recorded on its own, so a failure (or a kill) between two steps leaves a real earlier point of the history.
        {"ok", "error", "text", "edits", "layers"}: `edits` are what the cockpit follows (a rename back, a tool gone, a tool changed), `layers` the
        layers that were taken back. On a failure, `text` says what was taken back before it."""
        with self._op("undo"):
            self.history.record(self._journal(), "host", "the tools changed outside the history")      # a change nobody recorded is the newest: it is never swept away
            steps, why = self.history.plan(n, layers)      # planned under the same op: no change slips in between
        out = {"ok": True, "error": why, "text": "", "edits": [], "layers": []}
        if steps is None:
            return {**out, "ok": False}
        texts = []
        for c in steps:
            if c["layer"]:
                layer = attached(self.state, c["layer"])
                try:
                    if layer is None:
                        raise ValueError(f"{c['layer']} is not open in this session")
                    layer.take_back(c, by if by in ("user", "host") or by.startswith("brain:") else "host")
                except ValueError as e:      # (a LiveError is a ValueError)
                    return {**out, "ok": False, "error": f"change {c['n']} could not be taken back ({e}); {c['layer']} is as it was", "text": "\n".join(texts)}
                texts.append(f"took back change {c['n']}: {c['why']} ({c['layer']})")
                out["layers"].append(c["layer"])
            else:
                r = self._undo_tools(c["n"], by)
                if not r["ok"]:
                    return {**out, "ok": False, "error": r["error"], "text": "\n".join(texts)}
                texts.append(r["text"])
                out["edits"] += r["edits"]
        return {**out, "error": "", "text": "\n".join(texts)}

    def _undo_tools(self, n, by):
        """Take back tool change `n` and every later tool change not taken back, in one swap."""
        with self._op("undo"):
            journal = self._journal()
            c, new, why = self.history.restore(journal, n)
            if c is None:
                return {"ok": False, "error": why, "text": "", "edits": []}
            gone = [x for x in reversed(self.history.changes()) if x["n"] >= c["n"] and not x["undone"] and not x["layer"]]
            files = _with_files(new, journal)[len(new):]
            new += files      # a file saved with persist stays: dropping it from the weights would lose it (the cold check refuses that too)
            swap = self._swap(new, by, f"took back change {c['n']}: {c['why']}"[:TEXT_MAX], undo=c["n"])
            if not swap["ok"]:
                return {"ok": False, "error": f"change {c['n']} could not be taken back ({swap['error']}); the tools are as they were", "text": "", "edits": []}
            was, now = ({e["name"]: digest(e) for e in reversed(j) if "name" in e} for j in (journal, new))
            back, names = [("rename", b, a) for x in gone for a, b in reversed(x["renamed"])], list(was)
            for _, b, a in back:
                names = [a if n == b else n for n in names]      # a tool built and renamed since is gone under its first name: the pins that ran it are told
            edits = back + [("remove", k) for k in names if k not in now]
            return {"ok": True, "error": "", "text": "\n".join(f"took back change {x['n']}: {x['why']}" for x in gone) + (" (a file saved with persist stays)" if files else ""),
                    "edits": edits + [("build", k) for k in was if k in now and was[k] != now[k]]}

    def _checked_build(self, edit, by):
        """The build edit with its usage and tag as build() checks them (ValueError says what to fix): ("build", name, source, usage, tag, asm)."""
        _, name, source, usage, tag, asm = (*edit, *(None,) * 6)[:6]     # a shorter tuple has no usage, no tag, no assembly
        if bad := _tag_problem(tag := tag or {}):
            raise ValueError(f"{name}: {bad}")
        return ("build", name, source, check_tool(os.path.join(self.live.out_dir, "ext_tools.json"), name, usage or "", by), tag, *([asm] if asm is not None else []))

    def snapshot(self, dest):
        """A copy of the state that a new Runtime(dest) opens with the same files, cwd and tools: the saved files (after a sync) and their
        chunks, the stamp of the Base ROM and code/ (weights and journal, linked where the filesystem can), and a policy.tmk of its own that
        holds the copy's files to the live scopes and quotas. Nothing else: no reflexes, memory, slots or pending lines. RuntimeError when the live session cannot be synced (its files loaded with errors): the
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
            vfs = self.shell.sh.vfs      # the copy's lines are held to what the live ones are: its own policy.tmk, never a copy of the live file
            P.mount(dest, replace(P.DEV, name="trial copy", summary="the scopes and quotas of the session this is a copy of", read=vfs.read,
                                  write=vfs.write, fs_bytes=vfs.max_bytes, fs_files=vfs.max_files), self.shell.base_abi)
            shutil.copytree(st.code_dir, os.path.join(dest, "code"), ignore=shutil.ignore_patterns("ckpt"), copy_function=link_or_copy)
            if os.path.isdir(st.blobs.path):   # chunks never change, so a link is a copy; the files of the copy name them
                shutil.copytree(st.blobs.path, os.path.join(dest, "blobs"), ignore=shutil.ignore_patterns("*.tmp.*"), copy_function=link_or_copy)

    def details(self, path=".", wait=True):
        """[{"name", "type": "dir"|"file", "size"}] of a folder, or one entry for a file, from the host's files (no kernel line, no
        tokens), under the scopes the session's lines run under: the refusal is the kernel's (PermissionError "denied by policy").
        FileNotFoundError for a missing path. `wait=False`: Held when another operation has the runtime, or when the session is due a refresh (a sync and a reopen)."""
        if not _ANY_PATH.fullmatch(path):
            raise ValueError(f"path {path!r}: at most 200 characters, no control characters")
        with self._op("details", wait):
            self._refresh(wait=wait)
            sh = self.shell.sh
            full = path if path.startswith("/") else sh.cwd_path().rstrip("/") + "/" + path
            try:
                found = sh.vfs.stat(full)
                if found is None:
                    raise FileNotFoundError(path)
                if found[0] != DIR:
                    return [{"name": path.rstrip("/").rsplit("/", 1)[-1], "type": "file", "size": found[1]}]
                return [{"name": n, "type": "dir" if t == DIR else "file", "size": max(size, 0)} for n, t, size in sh.vfs.listing(full)]
            except VFSError as e:
                if e.code == E_POLICY:
                    raise PermissionError("denied by policy") from None
                raise

    def read_file(self, path, limit, wait=True):
        """The bytes of a file of the kernel's own files, from the host's side (no kernel line, no tokens), under the scopes the session's lines run
        under. The caller judged the read (`Gate.judge` of a `cat`); this is what it needs to do it. FileNotFoundError for a missing path,
        IsADirectoryError for a folder, PermissionError ("denied by policy"), ValueError when the file is over `limit` bytes (it is not read).
        `wait=False`: Held when another operation has the runtime, or when the session is due a refresh (a sync and a reopen)."""
        if not _ANY_PATH.fullmatch(path):
            raise ValueError(f"path {path!r}: at most 200 characters, no control characters")
        with self._op("read_file", wait):
            self._refresh(wait=wait)
            vfs = self.shell.sh.vfs
            try:
                found = vfs.stat(path)
                if found is None:
                    raise FileNotFoundError(path)
                if found[0] == DIR:
                    raise IsADirectoryError(path)
                if found[1] > limit:
                    raise ValueError(f"the file is over {limit >> 20} MB")
                return vfs.read_file(path)
            except VFSError as e:
                if e.code == E_POLICY:
                    raise PermissionError("denied by policy") from None
                raise

    def _scan(self, sh):
        """Re-list every folder into the cache from the host's files, breadth first, at most MAX_SCAN_DIRS of them. The cache is the host's
        own (the folders the files hold, the user's completion); what a brain is shown comes through `names`, which keeps to the read scope."""
        dirs, level, seen = {}, ["/"], {"/"}
        with sh.vfs.unscoped():
            while level and len(dirs) < MAX_SCAN_DIRS:
                for d in level[:MAX_SCAN_DIRS - len(dirs)]:
                    dirs[d] = [n + ("/" if t == DIR else "") for n, t, _ in sh.vfs.listing(d, False) or ()]
                level = [c for d in level for n in dirs.get(d, []) if n.endswith("/") and (c := d.rstrip("/") + "/" + n[:-1]) not in seen]
                seen.update(level)
            cwd = self._cwd if sh.halted is not None else sh.cwd_path()   # a halted engine answers no peek: the next line reopens it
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

    def writers(self):
        """The grown tools that may create, change, move or remove a file (`tas.writes_files`, from the spliced frame)."""
        with self._st:
            return set(self._writers)

    def reflex_commands(self):
        """The commands a reflex may run: every command but the writers (a reflex is never destructive, and a tool that writes can be)."""
        with self._st:
            return set(self._cmds - self._writers)

    def cwd(self):
        """The kernel's working directory as of the last listing (refreshed after every state-changing line)."""
        with self._st:
            return self._cwd

    def folders(self):
        """The folders the files hold (absolute paths, "/" among them), from the cached listing that every state-changing line refreshes."""
        with self._st:
            return frozenset(self._dirs) | {"/"}

    def absent(self, paths):
        """The absolute paths the files no longer hold, from the host's files (no tokens, no turn); None when they cannot be asked (the runtime
        is closed). The gate drops the label of a path that is gone, so a wrong answer must never say gone for a file that is there: when in
        doubt, None."""
        try:
            with self._op("absent"):
                vfs = self.shell.sh.vfs
                with vfs.unscoped():
                    return vfs.absent(paths)
        except (OSError, RuntimeError, ValueError, EOFError):
            return None

    def names(self, folder):
        """The entries of a folder (a folder with a closing /) as a brain may be shown them, from the cached listing: [] when the policy
        does not let the session's lines read the folder, None when there is no such folder. `paths` is the user's own completion and
        stays whole."""
        with self._st:
            found = self._dirs.get(folder)
        if found is None:
            return None
        read = self.shell.sh.vfs.read
        return list(found) if read is None or P.in_scope(folder, read) else []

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
