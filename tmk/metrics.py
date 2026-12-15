"""What a stats panel shows, built from the cockpit's events: one Metrics per frontend, no UI and no engine of its own.

A turn is `input` ... `done`; a line beside a turn that waits for a brain (`beside: true`, #34) is a short turn of its own in between, tracked apart: its `done`
does not end the waiting turn. Metrics replays cockpit.events() (so a frontend that opens late sees the session so far), then follows
the live events; an event seen twice (by id) counts once. It reads telemetry() at the edges of a live turn for the context growth
(a build reports 0 tokens in its event but grows the context) and the speed; replayed turns have no such readings, only their events.
snapshot() is a JSON-able copy any thread may take. A broken event or a telemetry() that raises never reaches the cockpit.

Text of a turn is the turn's trust (the cockpit puts `low` on its input and output events). `neutral=True` is for what an app can read (tmk.stats):
the label of a turn, and the command names of a run, whose `low` is below LOCAL (web text shaped it, or chose it) are the word WEB, so a page's
words cannot pass through a figure panel into a prompt; the numbers stay. What is shown of the user's own lines has its secrets behind their
placeholders, as a brain gets them: an app could send a key out in pieces that no check knows. The label of a turn is made when the turn ends, not when it
begins: a line that tells the vault a secret (`:remember my bank pin is 4821`) is hidden in its own label."""

from __future__ import annotations

import contextlib
import re
import threading
import time
from collections import deque

from .security import Trust, VaultFull

SERIES_MAX = 120     # finished turns and speed readings kept
TIMES_MAX = 50       # run times kept per command
COMMANDS_MAX = 200   # commands kept (the least recently run is dropped)
LATENCY_ROWS = 20    # commands in a snapshot
NAME_MAX = 40
LABEL_MAX = 60
NOT_BRAINS = ("memory", "reflex")   # `say`/`status` of the reflex and memory layers: the turn is still local
NEUTRAL = "web"                     # what a text of low trust is called for an app


def command_names(cmd):
    """First word of each stage of a line, with the separators kept: "ls -l | wc;cat f" -> "ls|wc;cat". A plain split on ; and |,
    so a separator inside quotes is cut too: good enough for a panel."""
    parts = re.split(r"([;|])", cmd)
    return "".join(p if p in ";|" else (p.split() or [""])[0] for p in parts)[:NAME_MAX]


def _num(v, default=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _kernel_output(cmd):
    return isinstance(cmd, str) and bool(cmd) and not cmd.startswith((":", "curl")) and cmd != "startup"


class Metrics:
    def __init__(self, cockpit, clock=time.time, neutral=False):
        self._ck, self._clock, self._lock, self._neutral = cockpit, clock, threading.Lock(), neutral
        self._last_id, self._pending, self._replaying = 0, [], True
        self._turns = {"local": 0, "brain": 0, "other": 0}
        self._tokens, self._brain_n, self._brain_s = 0, 0, 0.0
        self._series, self._speed = deque(maxlen=SERIES_MAX), deque(maxlen=SERIES_MAX)
        self._cmds, self._seq = {}, 0      # name -> {"runs", "times", "tokens", "seq"}
        self._open = {False: None, True: None}      # the turn between its input and its done, and the line beside it (`beside`) in the same way
        self._unsub = cockpit.subscribe(self._on_live)   # first, so nothing falls between the replay and the subscription
        for ev in cockpit.events():
            self._process(ev, live=False)
        while True:                        # what arrived meanwhile (ids already seen are dropped)
            with self._lock:
                batch, self._pending = self._pending, []
                if not batch:
                    self._replaying = False
                    break
            for ev in batch:
                self._process(ev, live=True)

    def close(self):
        self._unsub()

    def snapshot(self):
        with self._lock:
            t, rows = self._turns, sorted(self._cmds.items(), key=lambda kv: (-kv[1]["runs"], -kv[1]["seq"]))[:LATENCY_ROWS]
            both = t["local"] + t["brain"]
            return {
                "turns": {**t, "local_pct": round(100 * t["local"] / both) if both else None},
                "series": list(self._series), "tokens": self._tokens, "speed": list(self._speed),
                "latency": [{"cmd": c, "runs": d["runs"], "last": round(d["times"][-1], 3), "p50": round(_median(d["times"]), 3),
                             "max": round(max(d["times"]), 3), "tokens": d["tokens"]} for c, d in rows],
                "brain_seconds": round(self._brain_s / self._brain_n, 3) if self._brain_n else None,
            }

    # ---- events ---------------------------------------------------------------------------------------------------------
    def _on_live(self, ev):
        with self._lock:
            if self._replaying:
                self._pending.append(ev)
                return
        self._process(ev, live=True)

    def _telemetry(self):
        """telemetry() as a dict, or {}: never called under our lock, and a fake without it or with odd values is fine."""
        try:
            t = self._ck.telemetry()
            return t if isinstance(t, dict) else {}
        except Exception:   # noqa: BLE001 - a stats panel must not break the turn
            return {}

    def _process(self, ev, live):
        with contextlib.suppress(Exception):   # one odd event must not stop the others, nor reach the cockpit
            kind = ev.get("type")
            tel = self._telemetry() if live and kind in ("input", "done") else {}
            with self._lock:
                i = ev.get("id")
                if isinstance(i, int):
                    if i <= self._last_id:
                        return
                    self._last_id = i
                handler = {"input": self._ev_input, "output": self._ev_output, "status": self._ev_status, "done": self._ev_done}.get(kind)
                if handler:
                    handler(ev, tel)

    def _hidden(self, ev):
        """True when an app must not read the text of this event: it is below LOCAL (an event with no `low` is the user's, as a fake's is)."""
        low = ev.get("low", Trust.KEYBOARD)
        return self._neutral and not (isinstance(low, int) and not isinstance(low, bool) and low >= Trust.LOCAL)

    def _text(self, ev, text):
        """`text` of an event as this panel may show it; whole, so that a cut cannot hide a secret from the check."""
        if self._hidden(ev):
            return NEUTRAL
        if not self._neutral:
            return text
        try:
            return self._ck.gate.vault.scrub(text)      # the vault's own scrub, no `keep`: an app is no brain the user chose, so it never gets their e-mail or phone
        except VaultFull:
            return NEUTRAL      # fails closed, as the gate's scrub does

    def _ev_input(self, ev, tel):
        ctx = tel.get("context_tokens")
        self._open[bool(ev.get("beside"))] = {"line": ev, "ctx": ctx if isinstance(ctx, int) else None, "tokens": 0, "outputs": [], "brain": False}

    def _ev_output(self, ev, tel):
        t = self._open[bool(ev.get("beside"))]
        if t is None:
            return
        tokens, seconds, cmd = int(_num(ev.get("tokens"))), _num(ev.get("seconds")), ev.get("cmd")
        t["tokens"] += tokens
        if isinstance(cmd, str):
            cmd = self._text(ev, cmd)
        if _kernel_output(cmd):
            t["outputs"].append((cmd, tokens, seconds))
        if seconds > 0 and isinstance(cmd, str):
            self._record(cmd, seconds, tokens)

    def _ev_status(self, ev, tel):
        b, t = ev.get("brain"), self._open[bool(ev.get("beside"))]
        if t is not None and ev.get("working") is True and b and b not in NOT_BRAINS and not ev.get("reflex"):
            t["brain"] = True

    def _ev_done(self, ev, tel):
        side = bool(ev.get("beside"))
        t, self._open[side] = self._open[side], None
        if t is None:
            return
        seconds = float(_num(ev.get("seconds"), 0.0))
        kind = "brain" if t["brain"] else "local" if t["outputs"] else "other"
        if kind == "local" and len(t["outputs"]) == 1 and t["outputs"][0][2] == 0 and seconds > 0:
            self._record(t["outputs"][0][0], seconds, t["outputs"][0][1])   # host-composed (`ls -al`): the turn's time is the run's
        ctx = tel.get("context_tokens")
        grown = ctx - t["ctx"] if isinstance(ctx, int) and t["ctx"] is not None else 0   # a refreshed (smaller) context grows by 0
        tokens = max(t["tokens"], grown)
        now = self._clock()
        self._turns[kind] += 1
        self._tokens += tokens
        if kind == "brain":
            self._brain_n, self._brain_s = self._brain_n + 1, self._brain_s + seconds
        if t["tokens"] > 0 and isinstance(tel.get("tok_s"), (int, float)):
            self._speed.append({"t": now, "tok_s": tel["tok_s"]})
        self._series.append({"t": now, "turn": ev.get("turn") if isinstance(ev.get("turn"), int) else 0, "label": self._text(t["line"], str(t["line"].get("text") or ""))[:LABEL_MAX],
                             "tokens": tokens, "seconds": seconds, "kind": kind, "ok": bool(ev.get("ok")),
                             "cancelled": bool(ev.get("cancelled"))})

    def _record(self, cmd, seconds, tokens):
        name = command_names(cmd)
        if not name:
            return
        self._seq += 1
        d = self._cmds.get(name)
        if d is None:
            if len(self._cmds) >= COMMANDS_MAX:
                del self._cmds[min(self._cmds, key=lambda k: self._cmds[k]["seq"])]
            d = self._cmds[name] = {"runs": 0, "times": deque(maxlen=TIMES_MAX), "tokens": 0, "seq": 0}
        d["runs"] += 1
        d["times"].append(float(seconds))
        d["tokens"] += tokens
        d["seq"] = self._seq


def _median(xs):
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
