"""The outcome log (P6, docs/ARCHITECTURE.md "Which brain, and what came of it"): one line a brain call, no text. The host keeps two files in its state dir (`brains/log`, the last KEEP
calls, and `brains/days/DATE`, one UTC day, the last DAY_KEEP, the last DAYS days) and shows them to the OS as the read-only folder /var/brains (`uifiles.brain_log`): `pick`, the apps and
`cat` read them, no line writes, removes or clears them. A line: `time role task brain model effort outcome secs tokens_in tokens_out cost`, with `-` for a model or effort that is the
brain's own and cost in thousandths of its cost unit. `outcome` is ok, fail, down (not reached) or corrected: a line of its own for an `ok` that was wrong, which readers count as one
pass less, not a new try. `found` (`/var/brains/found`) is the text that the refresh hook printed last (docs/ARCHITECTURE.md "Found brains"): capability data of the brains, capped and kept across restarts. Every word is the host's (a name from the registry, a task type), never a brain's, a page's or a server's. Nothing here takes a lock of the Runtime: a line that
reads /sys/scores.json while a turn records is never in each other's way."""

from __future__ import annotations

import contextlib
import os
import re
import threading
import time

FOUND_MAX = 64 * 1024      # bytes of /var/brains/found
KEEP, DAY_KEEP, DAYS, DOWN_FOR = 300, 1000, 14, 60      # DOWN_FOR: seconds a brain that could not be reached is passed over when no `pick` chooses
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class _Tail:
    """The last `keep` lines of a file of the host's (`path` None: kept in memory only): a line is appended to the file, which is rewritten in one move only when it holds twice `keep`."""

    def __init__(self, path, keep):
        self.path, self.keep, self.lines = path, keep, []
        with contextlib.suppress(OSError):      # a file that cannot be read is an empty one (its first write says)
            if path and os.path.isfile(path):
                with open(path, encoding="ascii", errors="replace") as f:
                    self.lines = f.read().splitlines()
        self.stored = len(self.lines)
        self.lines = self.lines[-keep:]

    def add(self, line):
        self.lines.append(line)
        del self.lines[:-self.keep]      # (before the write: a file that cannot be written must not let the memory grow)
        if self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "a", encoding="ascii") as f:
                f.write(line + "\n")
            self.stored += 1
            if self.stored > 2 * self.keep:
                tmp = self.path + ".new"
                with open(tmp, "w", encoding="ascii") as f:
                    f.write("".join(f"{ln}\n" for ln in self.lines[-self.keep:]))
                os.replace(tmp, self.path)
                self.stored = len(self.lines[-self.keep:])

    def text(self):
        return "".join(f"{ln}\n" for ln in self.lines)


class Outcomes:
    """The log of the calls of a session. `folder`: the state dir's `brains` folder (None: the log is kept in memory only). Read at the start, so a restart goes on from the files."""

    def __init__(self, folder, say, clock=time.time):
        self.folder, self.say, self.clock = folder, say, clock
        self._lock, self._told, self._down, self._days = threading.Lock(), False, {}, {}
        self._log = _Tail(self._path("log"), KEEP)
        self._found = ""
        with contextlib.suppress(OSError), open(self._path("found") or os.devnull, encoding="utf-8", errors="replace") as f:      # (kept across restarts, like the log)
            self._found = f.read(FOUND_MAX)
        for day in sorted(os.listdir(os.path.join(folder, "days"))) if folder and os.path.isdir(os.path.join(folder, "days")) else ():
            if _DAY.fullmatch(day):
                self._days[day] = _Tail(self._path("days", day), DAY_KEEP)
        for words in map(str.split, self._log.lines):
            if len(words) == 11 and words[6] == "down":
                self._down[words[3]] = int(words[0])

    def _path(self, *names):
        return os.path.join(self.folder, *names) if self.folder else None

    def record(self, brain, role, task, outcome, seconds=0.0, tokens_in=0, tokens_out=0, cost=0, model="", effort=""):
        """Appends the line of a call; returns the call (a list, to hand back to `correct`)."""
        call = [int(self.clock()), role, task, getattr(brain, "name", brain), model or "-", effort or "-", outcome, f"{seconds:.1f}", tokens_in, tokens_out, cost]
        with self._lock:
            self._add(call)
        return call

    def correct(self, call) -> bool:
        """The call (what `record` gave) was `ok` and was wrong: `corrected` for it, once. False when it was not an `ok` (or is None)."""
        with self._lock:
            if call is None or call[6] != "ok":
                return False
            call[6] = "corrected"
            self._add([int(self.clock()), *call[1:6], "corrected", "0.0", 0, 0, 0])
            return True

    def _add(self, call):
        line, day = " ".join(map(str, call)), time.strftime("%Y-%m-%d", time.gmtime(call[0]))
        if call[6] == "down":
            self._down[call[3]] = call[0]
        try:
            new = day not in self._days
            if new:
                self._days[day] = _Tail(self._path("days", day), DAY_KEEP)
            try:
                self._log.add(line)
                self._days[day].add(line)
            finally:
                if new:      # after the add: a clock that went back more than DAYS days would prune the day just made
                    self._prune()
        except OSError as e:      # a folder that cannot be written (a full disk, the rights): said once, and the turn goes on with the log it has in memory
            if not self._told:
                self._told = True
                self.say(f"the brains' outcome log cannot be kept ({type(e).__name__}): pick learns nothing from new calls until it can")

    def set_found(self, text):
        """The output of the refresh hook (at most FOUND_MAX bytes, written as it came) is `/var/brains/found` from now on, and in the state dir for the next start."""
        with self._lock:
            self._found = text
            try:
                if self.folder:
                    os.makedirs(self.folder, exist_ok=True)
                    with open(tmp := self._path("found.new"), "w", encoding="utf-8") as f:
                        f.write(text)
                    os.replace(tmp, self._path("found"))
            except OSError as e:
                self.say(f"the brains found cannot be kept ({type(e).__name__}): they are shown until tmk stops")

    def _prune(self):
        """Only the last DAYS days are kept (their files too)."""
        for day in sorted(self._days)[:-DAYS]:
            del self._days[day]
            if self.folder and os.path.isfile(old := self._path("days", day)):
                os.remove(old)

    def recently_down(self, brain) -> bool:
        """The brain could not be reached in the last DOWN_FOR seconds."""
        return self.clock() - self._down.get(brain, -DOWN_FOR) < DOWN_FOR

    def files(self) -> dict:
        """{name in /var/brains: text}: `log`, `days/DATE` for each day kept, and `found` when the refresh hook has printed something."""
        with self._lock:
            return {"log": self._log.text(), **{f"days/{d}": t.text() for d, t in self._days.items()}, **({"found": self._found} if self._found else {})}

    def tallies(self) -> list[dict]:
        """A row for each (task, brain) of the log: tries and passes (`ok` and `fail` lines; a `corrected` takes one pass back), the average seconds, and how often it was corrected and down."""
        with self._lock:
            lines = [w for w in (line.split() for line in self._log.lines) if len(w) == 11]
        rows = {}
        for _, _, task, brain, _, _, outcome, secs, *_ in lines:
            r = rows.setdefault((task, brain), {"task": task, "brain": brain, "tries": 0, "passes": 0, "corrected": 0, "down": 0, "seconds": 0.0})
            if outcome in ("ok", "fail"):
                r["tries"], r["passes"], r["seconds"] = r["tries"] + 1, r["passes"] + (outcome == "ok"), r["seconds"] + float(secs)
            elif outcome in ("corrected", "down"):
                r[outcome] += 1
                r["passes"] = max(r["passes"] - (outcome == "corrected"), 0)
        return [{**{k: v for k, v in r.items() if k != "seconds"}, "avg_seconds": round(r["seconds"] / r["tries"], 1) if r["tries"] else 0.0} for _, r in sorted(rows.items())]
