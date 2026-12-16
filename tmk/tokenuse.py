"""What the brains used, as numbers: the read-only data of the app source `tmk.brains` (#102).

`Gate.ask` is the one place every brain call passes (turns, sleep, evolution, the apps' requests of the brain service), so it counts here, once per
call, the figures the transport reported (`brains._tell_figures`: input tokens, output tokens, cost when the brain says it). Nothing is parsed from
text: the brain trace (`brainlog`) holds only a display phrase and never feeds this (rule 18), and this holds no text of a call, only a brain's name
(the one `tmk.telemetry` already shows), the time and numbers.

Memory only, for the session: a restart starts at zero, and so does an app's state (`ui.tmk` keeps its definition, not its state). One lock; `snapshot()` is a
copy, so a reader never sees a call half counted. The totals are exact since the start; `recent` is the last KEEP calls."""

from __future__ import annotations

import threading
import time
from collections import deque

KEEP = 300       # recent calls an app can read; the totals are not limited
TURNS = 16       # turns whose own figures are kept (`of_turn`)


class TokenUse:
    def __init__(self, clock=time.time, keep=KEEP):
        self._lock, self._clock = threading.Lock(), clock
        self._recent = deque(maxlen=keep)
        self._brains = {}      # name -> [calls, input, output, cost]
        self._total = [0, 0, 0, 0.0]
        self._turns = {}      # turn number -> [calls, input, output, cost]: the calls a turn made itself (the last TURNS turns), not those of an app's request or the idle pass beside it

    def add(self, brain, tokens_in, tokens_out, cost=None, turn=0):
        """One call that reported its figures (None: the brain did not say; counted as 0, and the cost of a brain that gives none stays None). `turn`: the turn that made it (0: none)."""
        tokens_in, tokens_out = int(tokens_in or 0), int(tokens_out or 0)
        with self._lock:
            self._recent.append({"t": self._clock(), "brain": brain, "input": tokens_in, "output": tokens_out, "cost": cost})
            for row in (self._total, self._brains.setdefault(brain, [0, 0, 0, 0.0])):
                row[0] += 1
                row[1] += tokens_in
                row[2] += tokens_out
                row[3] += cost or 0.0
            if turn:
                row = self._turns.setdefault(turn, [0, 0, 0, 0.0])
                row[:] = [row[0] + 1, row[1] + tokens_in, row[2] + tokens_out, row[3] + (cost or 0.0)]
                while len(self._turns) > TURNS:
                    del self._turns[next(iter(self._turns))]

    def of_turn(self, turn) -> tuple:
        """(calls, input, output, cost) of the calls that turn `turn` made itself."""
        with self._lock:
            return tuple(self._turns.get(turn, (0, 0, 0, 0.0)))

    def snapshot(self) -> dict:
        """The shape of `apps.SOURCES["tmk.brains"]`."""
        with self._lock:
            calls, tokens_in, tokens_out, cost = self._total
            return {"calls": calls, "input": tokens_in, "output": tokens_out, "cost": cost,
                    "brains": [{"brain": b, "calls": r[0], "input": r[1], "output": r[2], "cost": r[3]} for b, r in self._brains.items()],
                    "recent": [dict(c) for c in self._recent]}
