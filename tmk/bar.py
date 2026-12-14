"""The input bar: a Tiny C tool (layers/input_bar/) chooses what the prompt offers while the user types: ghost text, one hint, the order of Tab's candidates. It never
writes a line, and a taken ghost becomes a typed line with full trust, so each answer is checked here with the parsers Enter uses (`facts`, `kind` and `offer` are pure).
The tool runs on a thread of its own in an engine of its own (a copy of a built folder kept in the cache, the copy removed at close); what is typed reaches it as a file in that engine's memory, never on disk."""

from __future__ import annotations

import collections
import contextlib
import hashlib
import itertools
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import psutil
from rich.cells import cell_len

from . import composer, dialect
from .kernel import BUILD, shell_segments
from .runtime import Runtime, link_or_copy
from .security import Trust
from .uifiles import _File

LAYER = Path(__file__).resolve().parent.parent / "layers" / "input_bar"
DEBOUNCE = 0.02             # seconds after the last change of the text before the tool is asked (the design said 30 ms; with a build running that left no room under 60 ms)
SWITCH = 0.0001             # seconds: Python's thread switch interval, 5 ms by default, which made a draw 127 ms while a build ran (a key to the ghost: 73 ms at 0.5 ms, 56 ms at this)
OPEN_LIMIT = 30.0           # seconds the engine may take to start (it takes 0.3 s; a kept folder with damaged weights can hang it at full CPU)
START_WAIT = 1.0            # seconds before the engine is built: the screen first
CLOSE_WAIT = 0.3            # seconds close() waits for the thread: one that is still starting ends alone, and a folder it leaves is swept at the next start
LIMIT = 2_000_000           # kernel tokens of one draw (a draw takes about 0.7M); a tool that loops stops here, in about 30 ms
FACTS_MAX = 6000            # bytes of facts
PAST_MAX, CAND_MAX, LINE_MAX, OUT_MAX = 100, 40, 200, 2000
READS = frozenset({"ls", "cat", "wc", "grep", "head", "tr", "stat", "ps", "cd", "pwd", "echo", "help", "uname"})      # the kernel's commands that only read: a line offered runs these and grown tools that do not write, nothing else
DANGER = re.compile(r"(?<![\w-])(?:rm|tas|persist)(?![\w-])|>")      # in a command: it deletes, overwrites or changes the OS; the words in plain English are only words, that Enter sends to a brain
BLANK = frozenset([0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x3164, 0xFFA0, *range(0x180B, 0x1810), *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)])      # letters and marks that draw nothing (the others that draw nothing are Cf or Zs: refused by their category)
SAFE_NAME = re.compile(r":?[A-Za-z0-9_./-]+")      # what a name may be to complete a line: only letters, digits and `_ . / -` (a `:` first for a `:` command): no mark that a shell or a reader could take for more than a name
FAILS = 3                   # failures in the last 20 draws that turn the bar off for the session


@dataclass(frozen=True)
class View:
    """What the bar may read of the cockpit for one text: the history, Tab's candidates, the kernel's commands, the `:` commands (all, and the harmless looks), `secret`,
    the usage, and the commands that a name the user never sent may be put in (`safe`: the reads and the tools that do not write)."""
    history: list
    cands: list
    known: frozenset
    meta: frozenset
    looks: frozenset
    secret: object
    usage: str = ""
    safe: frozenset = READS


@dataclass(frozen=True)
class Offer:
    """What may be shown for `text`: the whole ghost line, one hint, Tab's candidates in the tool's order ('' and () for none)."""
    text: str
    ghost: str = ""
    hint: str = ""
    tab: tuple = ()


def shown(c: str) -> bool:
    """A character that the prompt draws as what it is: ASCII, a letter or mark of any language, punctuation, a digit, a currency sign, a wide emoji. Not a control, a
    direction mark, a joiner, a blank or a look-alike of one."""
    if " " <= c <= "~":
        return True
    cat = unicodedata.category(c)
    return ord(c) not in BLANK and (cat[0] in "LMP" or cat in ("Nd", "Sc") or cat in ("So", "Sk") and cell_len(c) == 2)


def clean(text: str) -> bool:
    """Text that is safe to show whole, by what it may hold (`shown`); no blank at an end or run of blanks (they hide a tail), not long."""
    return 0 < len(text) <= LINE_MAX and text == text.strip(" ") and "  " not in text and all(map(shown, text))


def names(view: View) -> list:
    """The candidates that may complete a line or be told to the tool."""
    return [c for c in view.cands if SAFE_NAME.fullmatch(c)]


def kind(line: str, view: View, new: bool = False):
    """'command', 'english' or 'meta' for a line the bar may offer or name to the tool; None for one it never may: unclean, a paste or picture token, a secret, remember
    or forget, a `:` line that is not a harmless look, a command that deletes, overwrites (`rm`, `>`) or changes the OS (`tas`, `persist`), also after `!`. A line the
    user sent comes back whatever else it does; `new` is a line made of a name the user never sent: only reads and tools that do not write, no fetch. A line in plain
    English (no command first) is words that Enter sends to a brain: it has no danger words."""
    if not clean(line) or composer.has_token(line) or view.secret(line):
        return None
    if line.startswith(":"):
        return "meta" if (line[1:].split() or [""])[0] in view.looks else None
    intent = dialect.interpret(line, view.known)
    if intent.kind not in ("run", "ask", "details", "recall", "fetch") or (intent.text.split() or [""])[0].lower() in ("remember", "forget") or new and intent.kind == "fetch":
        return None
    words = intent.text.split()
    if intent.kind == "ask" and not (words and words[0] in view.known):
        return "english"      # plain English is words, not commands: it is only sent to a brain
    if DANGER.search(line) or DANGER.search(intent.text) or new and intent.kind == "ask":
        return None
    for seg in shell_segments(intent.text) if new and intent.kind == "run" else ():
        parsed = dialect.kernel_parse(seg)      # the stages and redirects as Enter reads them; a line the kernel refuses is not offered either
        if parsed is None or any(stage[0] not in view.safe for stage in parsed[0]):
            return None
    return "english" if intent.kind == "ask" else "command"


def facts(text: str, view: View, kinds: dict | None = None):
    """The facts for `text` as one string of at most FACTS_MAX bytes (what matters most first, whole lines only), or None for a text the tool must not see.
    `kinds` keeps the kind of each history line between draws (the 60 ms of a key to the ghost have no room for 100 parses each time); it starts again when a command
    appears."""
    if view.secret(text) or not clean(text.strip(" ")):
        return None
    kinds = {} if kinds is None else kinds
    if kinds.get(None) != view.known:
        kinds.clear()
        kinds[None] = view.known
    h = view.history
    prev = h[-1] if h else ""

    def cached(line):
        return kinds[line] if line in kinds else kinds.setdefault(line, kind(line, view))

    out = [f"typed {text}", *([f"prev {prev}"] if cached(prev) else []), *([f"usage {view.usage}"] if clean(view.usage) else []),
           *(f"cand {c}" for c in names(view)[:CAND_MAX])]
    count, after, seen = collections.Counter(h), {b for a, b in itertools.pairwise(h) if a == prev}, set()
    size, rows = sum(len(x.encode()) + 1 for x in out), 0
    for i in range(len(h) - 1, -1, -1):
        line = h[i]
        if rows >= PAST_MAX:
            break
        if line in seen:
            continue
        seen.add(line)
        if not (k := cached(line)):
            continue
        row = f"past {k} {count[line]} {len(h) - 1 - i} {int(line in after)} {line}"
        size += len(row.encode()) + 1
        if size > FACTS_MAX:
            break
        out.append(row)
        rows += 1
    return "\n".join(out) + "\n"


def offer(text: str, out: str, view: View):
    """What the tool's output `out` lets the prompt show for `text`, as an Offer; None when it is not an answer at all (a word that is none of ghost, hint, tab,
    too much, two ghosts), which counts as a failure. Each part stands alone: one that fails a check is left out."""
    got = {"ghost": [], "hint": [], "tab": []}
    if len(out) > OUT_MAX:
        return None
    for row in out.split("\n"):
        word, _, rest = row.partition(" ")
        if not row:
            continue
        if word not in got:
            return None
        got[word].append(rest)
    if len(got["ghost"]) > 1 or len(got["hint"]) > 1:
        return None
    ghost, hint = (got["ghost"] or [""])[0], (got["hint"] or [""])[0]
    head = text[:len(text) - len(text.rsplit(" ", 1)[-1])]
    # an offer is never an order: a line the user sent, or one more word that the host's candidates have, that the rules of `kind` let through
    sent = ghost in set(view.history)
    if not (ghost.startswith(text) and len(ghost) > len(text) and (sent or ghost in {head + c for c in names(view)}) and kind(ghost, view, not sent)):
        ghost = ""
    if not (clean(hint) and hint == view.usage):      # a hint is only the usage that the host sent
        hint = ""
    return Offer(text, ghost, hint, tuple(dict.fromkeys(got["tab"])))


def weights() -> bytes:
    """What the built weights are: the bake and the engine's keys, and the size and time of the file (a new `./build.sh` changes them)."""
    st = os.stat(os.path.join(BUILD, "microkernel.bin"))
    return b"".join(Path(BUILD, f).read_bytes() for f in ("bake.key", "engine.key")) + f"{st.st_size} {st.st_mtime_ns}".encode()


def copy_state(src, dst):
    """`src`'s files into the folder `dst`: the big ones (the weights, which are only ever replaced, never written in place) as hard links, the rest copied."""
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("runtime.lock"),
                    copy_function=lambda a, b: link_or_copy(a, b) if os.path.getsize(a) > 1_000_000 else shutil.copy2(a, b))


class Bar:
    """The thread and the engine. `ask(text)` says what is typed (the newest text waits, an older answer is thrown away); `deliver(Offer)` is called on this
    thread for each answer that still stands, and `deliver(str)` for a line to tell the user. `stop()` ends it without waiting, `close()` waits a moment too."""

    def __init__(self, cockpit, deliver, layer=LAYER):
        sys.setswitchinterval(SWITCH)
        self.cockpit, self.deliver, self.layer, self.rt, self.folder, self.now, self.kinds = cockpit, deliver, layer, None, None, "", {}
        self.late = False
        self.opening = threading.Event()      # the engine of the folder is being started: `stop` and the limit kill it
        self.q, self.stopped, self.fails = queue.SimpleQueue(), threading.Event(), collections.deque(maxlen=20)
        self.thread = threading.Thread(target=self.run, name="input-bar", daemon=True)
        self.thread.start()

    def ask(self, text: str):
        if not self.stopped.is_set():      # a bar that is off keeps no queue
            self.q.put(text)

    def stop(self):
        """Begin to end it without waiting (the screen does this first, then saves the session, then `close`)."""
        self.stopped.set()
        self.q.put(None)
        if self.rt is not None:
            self.rt.cancel()
        else:
            self.kill_engine()

    def close(self):
        self.stop()
        self.thread.join(CLOSE_WAIT)

    def kill_engine(self):
        """The engine that is starting in this bar's folder, if any: it is a child of this process whose command line holds the folder."""
        for child in psutil.Process().children(recursive=True) if self.folder is not None and self.opening.is_set() else ():
            with contextlib.suppress(psutil.Error):
                if str(self.folder) in " ".join(child.cmdline()):
                    child.kill()

    def too_late(self):
        self.late = True
        self.kill_engine()

    def newest(self):
        """The text that was typed last, once DEBOUNCE seconds passed with no change; None when the bar is closed."""
        text = self.q.get()
        while text is not None:
            try:
                text = self.q.get(timeout=DEBOUNCE)
            except queue.Empty:
                break
        return text

    def run(self):
        try:
            if not self.stopped.wait(START_WAIT):      # the screen first
                self.open()
                while (text := self.newest()) is not None:
                    self.draw(text)
        except Exception as e:   # noqa: BLE001 - the bar is a convenience: broken, it is off, and the prompt is as it was
            if not self.stopped.is_set():
                self.deliver(f"input bar off for this session: it could not start ({type(e).__name__}: {e}); the prompt is as it was")
        finally:
            self.stopped.set()
            if self.rt is not None:
                self.rt.close()
            if self.folder is not None:
                shutil.rmtree(self.folder, ignore_errors=True)

    def open(self):
        """The engine, in a folder of its own that is a copy of the built one (made once for these weights and this tool, kept in the cache): the tool is built
        at the first start only, and a second tmk at once builds its own."""
        layer = tomllib.loads((self.layer / "layer.toml").read_text())
        source = (self.layer / layer["source"]).read_text()
        root = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "tmk-os"      # not /tmp: the copies are hard links, which need one disk
        root.mkdir(parents=True, exist_ok=True)
        built = root / ("built-" + hashlib.sha256(source.encode() + (self.layer / "layer.toml").read_bytes() + weights()).hexdigest()[:16])
        for old in root.iterdir():      # a killed process's folder, and what older weights or a tool built
            m = re.fullmatch(r"bar-(\d+)-.*", old.name)
            if old != built and (m is None and old.name.startswith("built-") or m and not psutil.pid_exists(int(m[1]))):
                shutil.rmtree(old, ignore_errors=True)
        folder = self.folder = Path(tempfile.mkdtemp(prefix=f"bar-{os.getpid()}-", dir=root))
        try:
            copy_state(built, folder)
        except OSError:      # none yet, or another start just swept it
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
        name, late = layer["name"], threading.Timer(OPEN_LIMIT, self.too_late)
        self.opening.set()
        late.start()
        try:
            rt = self.rt = Runtime(folder)
            if name not in rt.tools() and not (got := rt.build(name, source, layer["usage"], by="host"))["ok"]:
                raise RuntimeError(f"the tool does not build: {got.get('error')}")
        except Exception as e:
            shutil.rmtree(built, ignore_errors=True)      # a built folder that does not open is not kept: the next start builds again
            if self.late:
                raise TimeoutError(f"the engine did not start in {OPEN_LIMIT:g} s") from e
            raise
        finally:
            late.cancel()
            self.opening.clear()
        rt.mount("/sys/bar", lambda vfs: _File(vfs, lambda: (self.now, Trust.KEYBOARD), lambda *_: None))
        self.name = name      # from now on a draw may run
        if not built.exists():
            tmp = Path(tempfile.mkdtemp(prefix=f"bar-{os.getpid()}-pub-", dir=root))
            copy_state(folder, tmp)
            try:
                tmp.rename(built)      # two at once: the first one's stays
            except OSError:
                shutil.rmtree(tmp, ignore_errors=True)

    def draw(self, text):
        try:
            view = self.cockpit.bar_view(text)      # None: something waits for the user's word, or the bar is off
            self.now = facts(text, view, self.kinds) if view else None
            if self.now is None:
                return
            got = self.rt.run_apart(f"{self.name} /sys/bar", LIMIT, "read")
            result = offer(text, got["text"], view) if got["ok"] else None
        except Exception:   # noqa: BLE001 - one bad draw is a failure, not the end
            result = None
        if self.stopped.is_set():
            return
        self.fails.append(result is None)
        if sum(self.fails) >= FAILS:
            self.stop()
            self.deliver("input bar off for this session: it failed too often; the prompt is as it was")
        elif result and self.q.empty():
            self.deliver(result)
