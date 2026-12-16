"""The brain trace: what the last few brain calls were asked, thought and answered, kept in memory for the fact /sys/calls.json and the app `calls` (#33).

It is read-only for the user and for everything else: no prompt, no cockpit event, no history, no layer file and no app source ever holds text from
here, and `:forget` and `:clear` empty it. (The cockpit's events are replayed, quoted in prompts and read by apps; the trace is none of those.)
What goes in is what crossed the border and nothing more, with every secret behind a placeholder: the log takes the gate's `scrub` and hides each short text
as it comes in (the prompt's first line, an error, the answer's parts, the steps the cockpit reports). What a brain streams is kept raw in memory while the call runs, so a
secret that the stream splits between pieces is found whole; `snapshot()` shows it scrubbed, minus its last unfinished word (a key still arriving is not a key yet),
and `finish()` scrubs it for good. It is one ring of the last KEEP_CALLS calls: each call keeps capped tails of the thinking and of the text, so a huge or fast
stream costs a bounded amount of memory and time (the scrub of a stream runs when it is shown and when its front is cut, never on each piece).

Writers are the turn, sleep, evolution and transport threads; the reader is the UI thread. One lock covers every change, and `snapshot()` hands
out copies, so a draw never sees a call half changed. `version` goes up with every change: the screen redraws only when it moved."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace

KEEP_CALLS = 20                 # calls the ring keeps
THINK_CHARS, TEXT_CHARS = 1500, 3000    # characters kept of a call's thinking and of its streamed text (the tail)
KEEP_STEPS, KEEP_ACTIONS = 40, 12       # steps and parsed actions kept per call
PREVIEW = 200                   # characters of the request, of a step and of an error kept
REQUEST = "Request: "           # the cockpit's prompt ends with a blank line, this and the user's words; a recap quotes what follows it
RUNNING, OK, FAILED, CANCELLED, REFUSED = "running", "ok", "failed", "cancelled", "refused"


@dataclass
class Call:
    id: int
    turn: int               # the cockpit's turn that asked (0: sleep, an evolution outside a turn, a request of an app); #34 reads it
    label: str              # what asked: turn, app, sleep, evolve
    brain: str
    started: float
    asked: str = ""         # the request, one line (the prompt itself is not kept)
    sent: int = 0           # characters of the prompt of this call (the system text and the conversation's record are not in it)
    status: str = RUNNING
    seconds: float = 0.0
    thinking: str = ""
    thinking_cut: int = 0   # characters that fell off the front of `thinking`
    text: str = ""
    text_cut: int = 0
    usage: str = ""
    error: str = ""
    say: str = ""           # first line of the parsed answer's say
    actions: tuple = ()     # (kind, summary) of each action of the parsed answer, the first KEEP_ACTIONS
    actions_more: int = 0   # the actions after those
    parsed: bool = False
    steps: list = field(default_factory=list)   # (kind "ok" | "err" | "note", label, detail): what the cockpit reports for this call's turn
    steps_cut: int = 0


def request_of(prompt) -> str:
    """What the user asked, from a prompt of the cockpit: the text after its last blank line and "Request: " (a typed line holds no blank
    line, so a "Request: " inside it does not cut it), else the prompt."""
    _, found, tail = ("\n\n" + str(prompt)).rpartition("\n\n" + REQUEST)
    return tail if found else str(prompt)


def request_line(prompt) -> str:
    """The user's request in a cockpit prompt, as one line."""
    return one_line(request_of(prompt), PREVIEW)


def one_line(text, limit=PREVIEW) -> str:
    """The first non-blank line of `text`, cut at `limit` characters."""
    line = next((ln.strip() for ln in str(text).splitlines() if ln.strip()), "")
    return line if len(line) <= limit else line[:limit - 1] + "…"


def shown(text, scrub) -> str:
    """The line of `text` a step shows. All of `text` is scrubbed and only then cut: a cut before would show a part of a secret, and teach the vault
    that part as a secret of its own, so that later prompts hide it alone."""
    return one_line(scrub(str(text)))


def action_line(action) -> tuple:
    """(kind, summary) of an action of a parsed answer, for the panel: the name, the command, the url or the path it works on."""
    args = getattr(action, "args", None) or {}
    pick = next((args[k] for k in ("cmd", "name", "url", "path", "text") if isinstance(args.get(k), str)),
                next((v for v in args.values() if isinstance(v, str)), ""))
    return str(getattr(action, "kind", "?")), one_line(pick, 80)


class BrainLog:
    def __init__(self, scrub=str, keep=KEEP_CALLS, clock=time.time):
        """`scrub(text)`: what hides the secrets of a text (the gate's)."""
        self._scrub, self._lock, self._calls, self._clock = scrub, threading.Lock(), deque(maxlen=keep), clock
        self._next, self.version = 0, 0

    # ---- writers ----------------------------------------------------------------------------------------------------------------
    def open(self, brain, label, turn, prompt) -> int:
        """A call starts: its id. `prompt` is the text that goes out; the log keeps its first line, scrubbed."""
        return self._add(Call(0, turn, label, brain, self._clock(), asked=request_line(self._scrub(prompt)), sent=len(prompt)))

    def refused(self, brain, label, turn, why):
        """A call the policy refused: it shows, with no prompt."""
        self._add(Call(0, turn, label, brain, self._clock(), status=REFUSED, error=one_line(self._scrub(why))))

    def _add(self, call) -> int:
        with self._lock:
            self._next += 1
            call.id = self._next
            self._calls.append(call)
            self.version += 1
        return call.id

    def _find(self, id_):
        return next((c for c in reversed(self._calls) if c.id == id_), None)

    def event(self, id_, kind, text):
        """What a transport reports as the call goes: kind "thinking" or "text" (a piece), "usage" (a phrase). A call that ended, or is gone, ignores it."""
        with self._lock:
            call = self._find(id_)
            if call is None or call.status != RUNNING or not isinstance(text, str):
                return
            if kind == "thinking":
                call.thinking, call.thinking_cut = _tail(call.thinking, call.thinking_cut, text, THINK_CHARS, self._scrub)      # raw until the call ends
            elif kind == "text":
                call.text, call.text_cut = _tail(call.text, call.text_cut, text, TEXT_CHARS, self._scrub)
            elif kind == "usage":
                call.usage = one_line(text, 80)
            else:
                return
            self.version += 1

    def _of_turn(self, turn):
        return next((c for c in reversed(self._calls) if c.turn == turn and c.status != REFUSED), None) if turn else None

    def watches(self, turn) -> bool:
        """`turn` has a call here: a step of it will be kept (so its text is worth scrubbing)."""
        with self._lock:
            return self._of_turn(turn) is not None

    def step(self, turn, kind, label, detail=""):
        """The cockpit reports a step of `turn` (an action ran, a check passed or failed): it goes to that turn's newest call. Already scrubbed."""
        with self._lock:
            call = self._of_turn(turn)
            if call is None:
                return
            call.steps.append((kind, one_line(label), one_line(detail)))
            if len(call.steps) > KEEP_STEPS:
                del call.steps[0]
                call.steps_cut += 1
            self.version += 1

    def finish(self, id_, status, text="", error="", say=None, actions=()):
        """The call ended: `status` ok, failed or cancelled. `text` is the whole answer, used when no transport streamed it. `say` and `actions` are
        the parsed answer (say None: it did not parse). All of it is scrubbed here."""
        with self._lock:
            call = self._find(id_)
            if call is None or call.status != RUNNING:
                return
            call.status, call.seconds, call.error = status, max(self._clock() - call.started, 0.0), one_line(self._scrub(error))
            if text and not call.text and not call.text_cut:
                call.text, call.text_cut = _cut(self._scrub(text), 0, TEXT_CHARS)
            else:
                call.text = self._scrub(call.text)
            call.thinking = self._scrub(call.thinking)
            if say is not None:
                call.parsed, call.say, call.actions, call.actions_more = True, one_line(self._scrub(say)), tuple((k, one_line(self._scrub(v))) for k, v in actions[:KEEP_ACTIONS]), max(len(actions) - KEEP_ACTIONS, 0)
            self.version += 1

    def clear(self):
        """`:forget` and `:clear`: nothing of the calls stays."""
        with self._lock:
            self._calls.clear()
            self.version += 1

    # ---- readers ----------------------------------------------------------------------------------------------------------------
    @property
    def live(self) -> bool:
        """A call is running: its clock moves although nothing was added."""
        with self._lock:
            return any(c.status == RUNNING for c in self._calls)

    def snapshot(self) -> list:
        """Copies of the calls, oldest first: the reader may take its time. A running call's stream is scrubbed here, without its last unfinished word."""
        with self._lock:
            calls = [replace(c, steps=list(c.steps)) for c in self._calls]
        for c in calls:
            if c.status == RUNNING:
                c.thinking, c.text = (self._scrub(_settled(t)) for t in (c.thinking, c.text))
        return calls


def _cut(text, cut, limit):
    """`text` without its front when it is over `limit`; `cut` counts what fell off."""
    return (text, cut) if len(text) <= limit else (text[-limit:], cut + len(text) - limit)


def _settled(text):
    """`text` without its last word when the text does not end in a space: that word may be the start of a key that is still arriving."""
    end = len(text)
    while end and not text[end - 1].isspace():
        end -= 1
    return text[:end]


def _tail(text, cut, piece, limit, scrub):
    """`text` and `piece` as one, kept raw (see the header), keeping the last `limit` characters or a little more: the front is cut in steps of `limit`, so a
    stream of small pieces costs a bounded amount each, and `cut` counts what fell off. A cut scrubs the whole first, so a secret the cut goes through is
    already a placeholder; it waits while a private-key block is still open (its body would stay in the clear), up to 8 times the limit."""
    text += piece
    if len(text) > 2 * limit and (len(text) > 8 * limit or not _open_pem(text)):
        text, cut = _cut(scrub(text), cut, limit)
    return text, cut


def _open_pem(text):
    """A private-key block began in `text` and has not ended."""
    start = text.rfind("-----BEGIN")
    return start >= 0 and "-----END" not in text[start:]
