"""The outcome log (P6, docs/ARCHITECTURE.md "The brains' outcome log"): one line a brain call, no text, in two files of the OS that `pick` and the apps read:
/var/brains/log (the last KEEP calls) and /var/brains/days/DATE (one UTC day, the last DAY_KEEP calls). A line: `time role task brain model effort outcome secs tokens_in tokens_out cost`,
with `-` for a model or effort that is the brain's own and cost in thousandths of its cost unit. `outcome` is ok, fail, down (not reached) or corrected: a line of its own for an
`ok` that was wrong, which readers count as one pass less, not a new try. Every word is the host's (a name from the registry, a task type), never a brain's, a page's or a server's."""

from __future__ import annotations

import threading
import time

LOG, DAYS = "/var/brains/log", "/var/brains/days"
KEEP, DAY_KEEP = 300, 1000


class Outcomes:
    """The log of a session's files (`runtime`: `read_file`, `put_files`); the lines are read at the first call, so a restart goes on from the file."""

    def __init__(self, runtime, say, clock=time.time):
        self.runtime, self.say, self.clock = runtime, say, clock
        self._lock, self._log, self._day, self._last, self._told = threading.Lock(), None, ("", []), None, False

    def _read(self, path, wait=True):      # the lines of a file, [] when there is none; `wait` False (inside a line, which holds the runtime): another failure is raised
        try:
            return self.runtime.read_file(path, 1 << 20, wait).decode("ascii", "replace").splitlines()
        except FileNotFoundError:
            return []

    def record(self, brain, role, task, outcome, seconds=0.0, tokens_in=0, tokens_out=0, cost=0, model="", effort=""):
        with self._lock:
            self._add((int(self.clock()), role, task, getattr(brain, "name", brain), model or "-", effort or "-", outcome, f"{seconds:.1f}", tokens_in, tokens_out, cost))

    def correct_last(self) -> bool:
        """The last call was `ok` and was wrong: `corrected` for it, once. False when there is none, or it was not an `ok`."""
        with self._lock:
            if self._last is None or self._last[6] != "ok":
                return False
            self._add((int(self.clock()), *self._last[1:6], "corrected", "0.0", 0, 0, 0))
            return True

    def _add(self, fields):
        line, today, self._last = " ".join(map(str, fields)), time.strftime("%Y-%m-%d", time.gmtime(self.clock())), fields
        try:
            self._log = self._read(LOG) if self._log is None else self._log
            self._day = self._day if self._day[0] == today else (today, self._read(f"{DAYS}/{today}"))
            self._log.append(line)
            del self._log[:-KEEP]
            self._day[1].append(line)
            del self._day[1][:-DAY_KEEP]
            self.runtime.put_files({LOG: "\n".join(self._log).encode() + b"\n", f"{DAYS}/{today}": "\n".join(self._day[1]).encode() + b"\n"}, parents=True)
        except Exception as e:  # noqa: BLE001 - a log that cannot be read or written (a folder, the policy, a full disk): said once, and the turn goes on
            if not self._told:
                self._told = True
                self.say(f"the brains' outcome log cannot be kept ({type(e).__name__}): pick learns nothing from new calls until it can")

    def tallies(self) -> list[dict]:
        """A row for each (task, brain) of the log: tries and passes (`ok` and `fail` lines; a `corrected` takes one pass back), the average seconds, and how often it was corrected and down."""
        with self._lock:
            if self._log is None:
                try:
                    self._log = self._read(LOG, wait=False)
                except Exception:  # noqa: BLE001 - the runtime is busy (this runs inside a line) or the file is unreadable: nothing yet, asked again next time
                    return []
            lines = [w for w in (line.split() for line in self._log) if len(w) == 11]
        rows = {}
        for _, _, task, brain, _, _, outcome, secs, *_ in lines:
            r = rows.setdefault((task, brain), {"task": task, "brain": brain, "tries": 0, "passes": 0, "corrected": 0, "down": 0, "seconds": 0.0})
            if outcome in ("ok", "fail"):
                r["tries"], r["passes"], r["seconds"] = r["tries"] + 1, r["passes"] + (outcome == "ok"), r["seconds"] + float(secs)
            elif outcome in ("corrected", "down"):
                r[outcome] += 1
                r["passes"] = max(r["passes"] - (outcome == "corrected"), 0)
        return [{**{k: v for k, v in r.items() if k != "seconds"}, "avg_seconds": round(r["seconds"] / r["tries"], 1) if r["tries"] else 0.0} for _, r in sorted(rows.items())]
