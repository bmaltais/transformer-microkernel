"""history.tmk (HISTORY=11): the changes the OS made to its own tools, and what `:undo` needs to take them back.

A change holds the digests, in order, of the journal of grown tools (code/ext_tools.json) before it; what came after it is the `before` of the next change
not taken back, or `head`. Whatever changes the journal is recorded (a swap, a build, a typed `tas` or `persist`, tools moved at a start), so the chain has
no hole. `entries` keeps the text of the journal lines that a change not taken back needs and the journal has not now, so a tool comes back with the same
bytes. An undo puts back the whole list of change N in one swap and marks N and the newer changes. A swap is written first (`pending`) and settled at the
next start: the journal is the list it leads to (done) or it is not (it never happened). A source may hold a value the user typed: the file is private."""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter

from .jsonlayer import JsonLayer
from .layers import LayerType
from .manifest import Capability

NAME = "history.tmk"
MAX_CHANGES, MAX_ENTRY_BYTES = 200, 3 << 20    # changes kept; bytes of journal text kept for undo (the oldest change goes first)
SUMMARY = ("The changes made to your grown tools, with who made each one and why, and what puts each back. A tool's source may hold a value "
           "you typed. Private: never exported.")
CAPABILITIES = (Capability("command", "undo", ":undo", "takes back the last change to a tool"),
                Capability("command", "history", ":history", "lists the changes made to the tools"))
_TYPES = {"n": int, "time": int, "who": str, "why": str, "web": bool, "undone": bool, "tools": list, "renamed": list, "before": list}


def bare(e):
    """A journal entry without its generation, which is only its position."""
    return {k: v for k, v in e.items() if k != "generation"}


def digest(e):
    """Of the text of the line, key order included: the same tool with its keys in another order is another line, and comes back as it was."""
    return hashlib.sha256(json.dumps(bare(e)).encode()).hexdigest()[:16]


def _strs(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _change(c):
    return (isinstance(c, dict) and c.keys() == _TYPES.keys() and all(type(c[k]) is t for k, t in _TYPES.items()) and _strs(c["tools"] + c["before"])
            and all(_strs(p) and len(p) == 2 for p in c["renamed"]))


def _valid(doc):
    p = doc.get("pending") if isinstance(doc, dict) else 0
    return (isinstance(doc, dict) and doc.keys() == {"head", "changes", "entries", "pending"} and (doc["head"] is None or _strs(doc["head"]))
            and isinstance(doc["changes"], list) and len(doc["changes"]) <= MAX_CHANGES and all(_change(c) for c in doc["changes"])
            and isinstance(doc["entries"], dict) and all(isinstance(v, str) for v in doc["entries"].values())
            and (p is None or isinstance(p, dict) and _strs(p.get("after")) and (p.keys() == {"after", "change"} and _change(p["change"])
                                                                               or p.keys() == {"after", "undo"} and type(p["undo"]) is int)))


class History:
    """The history of one state dir. `note` says what happened to a damaged file. Call `start` once, with the journal, before anything else."""

    def __init__(self, state, base_abi):
        self._file = JsonLayer(state, NAME, LayerType.HISTORY, base_abi, _valid, lambda: {"head": None, "changes": [], "entries": {}, "pending": None},
                               SUMMARY, CAPABILITIES)
        self._doc, self.note = self._file.load()

    def changes(self):
        return list(self._doc["changes"])      # oldest first, read only

    def after(self, c):
        """The digests of the journal right after change `c`."""
        return next((x["before"] for x in self._doc["changes"] if x["n"] > c["n"] and not x["undone"]), self._doc["head"])

    def _pool(self, journal):
        return {**self._doc["entries"], **{digest(e): json.dumps(bare(e)) for e in journal}}

    def entries(self, digests, journal):
        """The journal entries with these digests, from the journal or the kept text; None when one is not there."""
        pool = self._pool(journal)
        return [json.loads(pool[d]) for d in digests] if all(d in pool for d in digests) else None

    def restore(self, journal, n=None):
        """(the change to take back: number `n` or the newest not taken back, the journal as it was before it, "") or (None, None, why not)."""
        c = next((c for c in reversed(self._doc["changes"]) if not c["undone"] and n in (None, c["n"])), None)
        if c is None:
            seen = any(x["n"] == n for x in self._doc["changes"])
            return None, None, "no change to take back" if n is None else f"change {n} was taken back already" if seen else f"there is no change {n}"
        old = self.entries(c["before"], journal)
        return (c, old, "") if old is not None else (None, None, f"change {c['n']} cannot be taken back: its tools are not kept any more")

    # ------------------------------------------------------------ writing
    def start(self, journal):
        """At the start: settle what a kill left, and record tools that changed while the program was off. What to tell the user, or ""."""
        d, p, say = self._doc, self._doc["pending"], ""
        if p:
            done = p["after"] == [digest(e) for e in journal]
            if done and (c := p.get("change")):
                say = f"{', '.join(c['tools'])}: change {c['n']} was installed but the program stopped before it was finished; :undo takes it back"
            self._settle(done)
        changed = bool(p)
        if d["head"] is None:
            d["head"] = [digest(e) for e in journal]      # a new history starts from the tools there are
        else:
            changed = self._record(journal, "host", "the tools changed while the program was not running") or changed
        if changed:
            self._save()      # once, after the record: no text is trimmed before the change that needs it is in the list
        return say

    def _record(self, journal, who, why):
        """Add the change from `head` to the journal, in memory. True when there was one."""
        d, now = self._doc, [digest(e) for e in journal]
        if now == d["head"]:
            return False
        d["changes"].append(self._change(who, why, d["head"], journal, self._pool(journal)))
        d["head"] = now
        return True

    def record(self, journal, who, why):
        """The journal changed by itself (a build, a typed `tas` or `persist`): add the change from `head` to it. An error text, or None."""
        return self._save() if self._record(journal, who, why) else None

    def begin(self, who, why, current, new, undo=None, renamed=()):
        """Write ahead a swap from journal `current` to journal `new` (an undo of change `undo`: `new` is its list). The number of the change,
        or None when the file cannot be written: nothing is kept then."""
        if self.record(current, "host", "the tools changed outside the history"):
            return None
        d, after = self._doc, [digest(e) for e in new]
        if undo is None:
            d["entries"].update({digest(e): json.dumps(bare(e)) for e in current if digest(e) not in after})      # what leaves
            d["pending"] = {"after": after, "change": self._change(who, why, d["head"], new, self._pool(current), renamed)}
        else:
            d["pending"] = {"after": after, "undo": undo}
        if self._save(keep=True):
            d["pending"] = None
            return None
        return undo or d["pending"]["change"]["n"]

    def _settle(self, done):
        d = self._doc
        p, d["pending"] = d["pending"], None
        if done:
            d["head"] = p["after"]
            if "undo" in p:
                for c in d["changes"]:
                    c["undone"] = c["undone"] or c["n"] >= p["undo"]
            else:
                d["changes"].append(p["change"])

    def finish(self, done):
        """The pending swap is in force (`done`) or it never happened. An error text when the file cannot be written (the next start settles it)."""
        self._settle(done)
        return self._save()

    def _change(self, who, why, before, after, pool, renamed=()):
        """The change from the digests `before` to the journal `after`; `pool` has the text of the entries that left."""
        ad = [digest(e) for e in after]
        gone, came = Counter(before) - Counter(ad), Counter(ad) - Counter(before)
        new = [e for e, x in zip(after, ad) if came[x]]
        left = [json.loads(pool[x]) for x in dict.fromkeys(before) if gone[x] and x in pool]
        tools = dict.fromkeys(e.get("name") or e.get("path") or "" for e in (*left, *new))
        n = max((c["n"] for c in self._doc["changes"]), default=0) + 1
        return {"n": n, "time": int(time.time()), "who": who, "why": why[:200], "tools": [t for t in tools if t], "web": any(e.get("web") for e in new),
                "undone": False, "renamed": [list(p) for p in renamed], "before": before}

    def _save(self, keep=False):
        """None, or what went wrong writing the file. Trims first: the oldest change goes while the kept text, as the file holds it, is too big,
        and the text that no change needs goes with it. `keep`: a swap is under way and may still fail, so only the copy that is written is trimmed."""
        d = self._doc
        if keep:
            d = {**d, "changes": list(d["changes"]), "entries": dict(d["entries"])}
        del d["changes"][:-MAX_CHANGES]
        while True:
            p, head = d["pending"], set(d["head"] or ())
            need = {x for c in (*d["changes"], *([p["change"]] if p and "change" in p else [])) if not c["undone"] for x in c["before"]}
            d["entries"] = {k: v for k, v in d["entries"].items() if k in need and k not in head & set(p["after"] if p else head)}
            if sum(len(json.dumps(v, ensure_ascii=False).encode()) for v in d["entries"].values()) <= MAX_ENTRY_BYTES or len(d["changes"]) < 2:
                break
            del d["changes"][0]
        try:
            self._file.save(d)
        except (OSError, ValueError) as e:
            return type(e).__name__
        return None
