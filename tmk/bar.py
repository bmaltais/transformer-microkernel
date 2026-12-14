"""The input bar: a Tiny C tool (layers/input_bar/) chooses what the prompt offers while the user types: ghost text, one hint, the order of Tab's candidates. It never
writes a line, and a taken ghost becomes a typed line with full trust, so each answer is checked here with the parsers Enter uses (`facts`, `kind` and `offer` are pure).
The tool runs on a thread of its own in an engine of its own (a scratch folder, removed at close); what is typed reaches it as a file in that engine's memory, never on disk."""

from __future__ import annotations

import collections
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

from . import composer, dialect
from .kernel import shell_segments
from .runtime import Runtime
from .security import Trust
from .uifiles import _File

LAYER = Path(__file__).resolve().parent.parent / "layers" / "input_bar"
DEBOUNCE = 0.02             # seconds after the last change of the text before the tool is asked (the design said 30 ms; with a build running that left no room under 60 ms)
SWITCH = 0.0001             # seconds: Python's thread switch interval, 5 ms by default, which made a draw 127 ms while a build ran (a key to the ghost: 73 ms at 0.5 ms, 56 ms at this)
START_WAIT = 1.0            # seconds before the engine is built: the screen first
CLOSE_WAIT = 3.0            # seconds close() waits for the thread
LIMIT = 2_000_000           # kernel tokens of one draw (a draw takes about 0.7M); a tool that loops stops here, in about 30 ms
FACTS_MAX = 6000            # bytes of facts
PAST_MAX, CAND_MAX, LINE_MAX, OUT_MAX = 100, 40, 200, 2000
NEVER = frozenset({"rm", "tas", "persist", "write"})      # commands no offer may run, whoever's line it is
DANGER = re.compile(r"(?<![\w-])(?:rm|tas|persist)(?![\w-])|>")      # in any line, a plain English one too: Enter may send a line like `ls; rm -rf /notes` to a brain
FAILS = 3                   # failures in the last 20 draws that turn the bar off for the session


@dataclass(frozen=True)
class View:
    """What the bar may read of the cockpit for one text: the history, Tab's candidates, the kernel's commands, the `:` commands (all, and the harmless looks), `secret`, the usage."""
    history: list
    cands: list
    known: frozenset
    meta: frozenset
    looks: frozenset
    secret: object
    usage: str = ""


@dataclass(frozen=True)
class Offer:
    """What may be shown for `text`: the whole ghost line, one hint, Tab's candidates in the tool's order ('' and () for none)."""
    text: str
    ghost: str = ""
    hint: str = ""
    tab: tuple = ()


def clean(text: str) -> bool:
    """Text that is safe to show whole: no control, invisible or direction characters, no blank at an end or run of blanks (they hide a tail), not long."""
    return 0 < len(text) <= LINE_MAX and text == text.strip(" ") and "  " not in text and all(c == " " or unicodedata.category(c)[0] not in "CZ" for c in text)


def kind(line: str, view: View):
    """'command', 'english' or 'meta' for a line the bar may offer or name to the tool; None for one it never may: unclean, a paste or picture token, a secret,
    remember or forget, a `:` line that is not a harmless look, a command that removes, writes or builds (also after `!`)."""
    if not clean(line) or composer.has_token(line) or DANGER.search(line) or view.secret(line):
        return None
    if line.startswith(":"):
        return "meta" if (line[1:].split() or [""])[0] in view.looks else None
    intent = dialect.interpret(line, view.known)
    if intent.kind in ("remember", "forget") or (intent.text.split() or [""])[0].lower() in ("remember", "forget"):
        return None
    if intent.kind == "ask":
        return "english"
    for seg in shell_segments(intent.text) if intent.kind == "run" else ():
        parsed = dialect.kernel_parse(seg)      # the stages and redirects as Enter reads them; a line the kernel refuses is not offered either
        if parsed is None or any(stage[0] in NEVER for stage in parsed[0]):
            return None
    return "command"


def facts(text: str, view: View, kinds: dict):
    """The facts for `text` as one string of at most FACTS_MAX bytes (what matters most first, whole lines only), or None for a text the tool must not see."""
    if kinds.get(None) != view.known:      # a new command can change what a line is
        kinds.clear()
        kinds[None] = view.known
    if view.secret(text) or not clean(text.strip(" ")):
        return None
    h = view.history
    prev = h[-1] if h else ""

    def cache(line):
        return kinds[line] if line in kinds else kinds.setdefault(line, kind(line, view))

    out = [f"typed {text}", *([f"prev {prev}"] if cache(prev) else []), *([f"usage {view.usage}"] if clean(view.usage) else []),
           *(f"cand {c}" for c in view.cands[:CAND_MAX] if clean(c))]
    count, after, seen = collections.Counter(h), {b for a, b in itertools.pairwise(h) if a == prev}, set()
    size = sum(len(x.encode()) + 1 for x in out)
    for i in range(len(h) - 1, -1, -1):
        line = h[i]
        if len(seen) >= PAST_MAX:
            break
        if line in seen or not (k := cache(line)):
            continue
        seen.add(line)
        row = f"past {k} {count[line]} {len(h) - 1 - i} {int(line in after)} {line}"
        size += len(row.encode()) + 1
        if size > FACTS_MAX:
            break
        out.append(row)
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
    # an offer is never an order: only a line of the user's own history, or one more word that the host's candidates have, that the rules of `kind` let through
    if not (ghost.startswith(text) and len(ghost) > len(text) and (ghost in set(view.history) or ghost in {head + c for c in view.cands})
            and kind(ghost, view)):
        ghost = ""
    typed = (text[1:].split() or [""])[0] if text.startswith(":") else ""
    if not clean(hint) or any(m[1] in view.meta - view.looks and m[1] != typed for m in re.finditer(r":\s*([\w-]+)", hint)):      # a hint that names a deciding command
        hint = ""
    return Offer(text, ghost, hint, tuple(dict.fromkeys(c for c in got["tab"] if c in view.cands)))


class Bar:
    """The thread and the engine. `ask(text)` says what is typed (the newest text waits, an older answer is thrown away); `deliver(Offer)` is called on this
    thread for each answer that still stands, and `deliver(str)` for a line to tell the user. `close()` ends it and removes its folder."""

    def __init__(self, cockpit, deliver, layer=LAYER):
        sys.setswitchinterval(SWITCH)
        self.cockpit, self.deliver, self.layer, self.rt, self.now, self.kinds = cockpit, deliver, layer, None, "", {}
        self.q, self.stopped, self.fails = queue.SimpleQueue(), threading.Event(), collections.deque(maxlen=20)
        self.thread = threading.Thread(target=self.run, name="input-bar", daemon=True)
        self.thread.start()

    def ask(self, text: str):
        self.q.put(text)

    def stop(self):
        """Begin to end it without waiting (the screen does this first, then saves the session, then `close`)."""
        self.stopped.set()
        self.q.put(None)
        if self.rt is not None:
            self.rt.cancel()

    def close(self):
        self.stop()
        self.thread.join(CLOSE_WAIT)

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
        root = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "tmk-os"      # not /tmp: the weights are hard-linked, which needs their disk
        root.mkdir(parents=True, exist_ok=True)
        for old in root.glob("bar-*"):      # what a killed process left behind: a link that keeps old weights alive
            if not psutil.pid_exists(int(old.name.split("-")[1])):
                shutil.rmtree(old, ignore_errors=True)
        folder = tempfile.mkdtemp(prefix=f"bar-{os.getpid()}-", dir=root)
        try:
            if not self.stopped.wait(START_WAIT):      # the screen first
                self.open(folder)
                while (text := self.newest()) is not None:
                    self.draw(text)
        except Exception as e:   # noqa: BLE001 - the bar is a convenience: broken, it is off, and the prompt is as it was
            if not self.stopped.is_set():
                self.deliver(f"input bar off: {type(e).__name__}: {e}")
        finally:
            self.stopped.set()
            if self.rt is not None:
                self.rt.close()
            shutil.rmtree(folder, ignore_errors=True)

    def open(self, folder):
        layer = tomllib.loads((self.layer / "layer.toml").read_text())
        rt = self.rt = Runtime(folder)
        built = {} if self.stopped.is_set() else rt.build(layer["name"], (self.layer / layer["source"]).read_text(), layer["usage"], by="host")
        if built and (not built["ok"] or any(e.get("web") for e in rt.tool_entries())):      # a tool that web text shaped never runs as the bar
            raise RuntimeError(f"the tool does not build: {built.get('error')}")
        rt.mount("/sys/bar", lambda vfs: _File(vfs, lambda: (self.now, Trust.KEYBOARD), lambda *_: None))
        self.name = layer["name"]

    def draw(self, text):
        try:
            view = self.cockpit.bar_view(text)      # None: a question, a held list or the brain's own question waits, or the bar is off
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
