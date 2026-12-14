"""history.tmk (HISTORY=11): one list of the changes the OS made to its own tools, and what `:undo` needs to take each back.

A change is the difference between two journals of grown tools (code/ext_tools.json): the entries that left (`removed`, kept whole while they
fit) and the entries that came (`added`, by digest only, they are in the journal). `p` of a removed entry is the digest of the entry before it,
so putting it back needs no order of the whole journal. An entry is kept as the text of the journal line, so its keys come back in the order they had
and the journal file is the same bytes. Undoing a change drops what it added and puts back what it removed: tools changed
since by something else stay as they are, and a change whose own entries were touched since is refused, not guessed.

A change is written before the files change (`pending`) and settled at the next start by looking at the journal: its entries are there
(done) or they are not (it never happened). An undo is a change of its own that marks the one it took back. A build adds its record after
the splice: a kill in between loses only an undo that `:rm-cmd` gives.

The source of a tool may hold a value the user typed, so the file is private. A record keeps the `web` mark of what it installed, and an
entry put back is the entry as it was, tag and all: an undo never makes anything more trusted. `layer` is "tools" for now: a later layer
keeps its own slots and a record only names it."""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter

from .jsonlayer import JsonLayer
from .layers import LayerType
from .manifest import Capability

NAME = "history.tmk"
MAX_CHANGES, KEEP_ENTRIES, MAX_ENTRY_BYTES = 200, 20, 3 << 20    # records; the newest ones that keep their entries, and the bytes those may take
SUMMARY = ("The changes made to your grown tools, with who made each one and why, and what puts each back. A tool's source may hold a value "
           "you typed. Private: never exported.")
CAPABILITIES = (Capability("command", "undo", ":undo", "takes back the last change to a tool"),
                Capability("command", "history", ":history", "lists the changes made to the tools"))
_KEYS = {"n", "time", "who", "why", "layer", "tools", "web", "undone", "pending", "undo_of", "removed", "added"}


def _bare(e):
    return {k: v for k, v in e.items() if k != "generation"}      # the generation is only a position


def digest(e):
    return hashlib.sha256(json.dumps(_bare(e), sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]


def _valid(doc):
    def entry(r):
        return isinstance(r, dict) and set(r) == {"d", "p", "e"} and isinstance(r["d"], str) and isinstance(r["p"], str) \
            and (r["e"] is None or isinstance(r["e"], str))

    def change(c):
        return isinstance(c, dict) and set(c) == _KEYS and type(c["n"]) is int and type(c["time"]) is int and c["layer"] == "tools" \
            and all(isinstance(c[k], str) for k in ("who", "why")) and all(type(c[k]) is bool for k in ("web", "undone", "pending")) \
            and (c["undo_of"] is None or type(c["undo_of"]) is int) and isinstance(c["tools"], list) and all(isinstance(t, str) for t in c["tools"]) \
            and isinstance(c["removed"], list) and all(entry(r) for r in c["removed"]) \
            and isinstance(c["added"], list) and all(isinstance(d, str) for d in c["added"])
    return isinstance(doc, dict) and set(doc) == {"changes"} and isinstance(doc["changes"], list) and len(doc["changes"]) <= MAX_CHANGES \
        and all(change(c) for c in doc["changes"])


def diff(before, after):
    """(removed, added) of two journals: the entries only `before` has, each with the digest of the one that came before it, and the
    digests of the entries only `after` has."""
    bd, ad = [digest(e) for e in before], [digest(e) for e in after]
    gone, new = Counter(bd) - Counter(ad), Counter(ad) - Counter(bd)
    removed, added = [], []
    for i, (d, e) in enumerate(zip(bd, before)):
        if gone[d] > 0:
            gone[d] -= 1
            removed.append({"d": d, "p": bd[i - 1] if i else "", "e": json.dumps(_bare(e))})
    for d in ad:
        if new[d] > 0:
            new[d] -= 1
            added.append(d)
    return removed, added


class History:
    """The history of one state dir. `note` says what happened to a damaged file."""

    def __init__(self, state, base_abi):
        self._file = JsonLayer(state, NAME, LayerType.HISTORY, base_abi, _valid, lambda: {"changes": []}, SUMMARY, CAPABILITIES)
        self._doc, self.note = self._file.load()
        self._marks = {}      # number of a pending change -> the files as they were before it, to put back when it does not happen

    # ------------------------------------------------------------ reading
    def changes(self):
        """Every record, oldest first (the records themselves, not copies: read only)."""
        return list(self._doc["changes"])

    def get(self, n):
        return next((c for c in self._doc["changes"] if c["n"] == n), None)

    def newest(self):
        """The number of the newest change that can be taken back (not pending, not undone, not an undo itself), or 0."""
        return next((c["n"] for c in reversed(self._doc["changes"]) if self._undoable(c)), 0)

    @staticmethod
    def _undoable(c):
        return not (c["pending"] or c["undone"] or c["undo_of"])

    def target(self, n=None):
        """(the change to take back: number `n`, or the newest that can be, "") or (None, why not)."""
        c = self.get(n) if n else self.get(self.newest())
        if c is None:
            return None, f"there is no change {n}" if n else "no change to take back"
        if not self._undoable(c):
            return None, f"change {c['n']} cannot be taken back: " + ("it is an undo" if c["undo_of"] else "it was taken back already")
        return c, ""

    @staticmethod
    def undo_journal(journal, c):
        """(the journal with change `c` taken back, "") or (None, why it is not touched)."""
        out = [_bare(e) for e in journal]
        for d in c["added"]:
            i = next((i for i, e in enumerate(out) if digest(e) == d), None)
            if i is None:
                return None, f"{', '.join(c['tools'])} is not as change {c['n']} left it (it was changed since), so it was not touched"
            del out[i]
        for r in c["removed"]:
            if r["e"] is None:
                return None, f"change {c['n']} is too old to put back (only the last {KEEP_ENTRIES} keep their tools)"
            at = next((i + 1 for i, e in enumerate(out) if digest(e) == r["p"]), len(out)) if r["p"] else 0
            out.insert(at, json.loads(r["e"]))
        return out, ""

    # ------------------------------------------------------------ writing
    def add(self, who, why, before, after, undo_of=None, pending=False, when=None):
        """Write the change from journal `before` to journal `after`; its number, or None when the file cannot be written (nothing is kept)."""
        removed, added = diff(before, after)
        touched = {r["d"] for r in removed} | set(added)
        names = list(dict.fromkeys(e.get("name", "") for e in (*before, *after) if digest(e) in touched))
        n = max((c["n"] for c in self._doc["changes"]), default=0) + 1
        web = any(e.get("web") for e in after if digest(e) in added)
        c = {"n": n, "time": int(when or time.time()), "who": who, "why": why[:200], "layer": "tools", "tools": names, "web": web, "undone": False,
             "pending": pending, "undo_of": undo_of, "removed": removed, "added": added}
        mark = self._file.snapshot() if pending else None
        self._doc["changes"].append(c)
        if self._save():
            self._doc["changes"].remove(c)
            return None
        if pending:
            self._marks[n] = mark
        return n

    def commit(self, n):
        """The change is in force; the one it took back (an undo) is marked. An error text when the file cannot be written: settled at the next start."""
        c = self.get(n)
        c["pending"] = False
        self._marks.pop(n, None)
        if c["undo_of"] and (old := self.get(c["undo_of"])):
            old["undone"] = True
        return self._save()

    def drop(self, n):
        """The change did not happen: the file is as it was before it was written. An error text when that cannot be done."""
        self._doc["changes"][:] = [c for c in self._doc["changes"] if c["n"] != n]
        if (mark := self._marks.pop(n, None)) is None:
            return self._save()
        self._file.restore(mark)
        return None

    def settle(self, journal):
        """At the start: a pending change whose entries are in the journal is done (and, for an undo, marks its target), else it never happened.
        What to tell the user, or ""."""
        have = {digest(e) for e in journal}
        notes = []
        for c in [c for c in self._doc["changes"] if c["pending"]]:
            if all(d in have for d in c["added"]) and not any(r["d"] in have for r in c["removed"]):
                self.commit(c["n"])
                if not c["undo_of"]:
                    notes.append(f"{', '.join(c['tools'])}: change {c['n']} was installed but the program stopped before it was finished; :undo takes it back")
            else:
                self.drop(c["n"])
        return " ".join(notes)

    def _save(self):
        """None, or what went wrong writing the file. Trims first: what cannot be put back any more loses its entries."""
        kept = size = 0
        for c in reversed(self._doc["changes"][-MAX_CHANGES:]):
            if c["pending"]:
                continue
            if self._undoable(c):
                size += len(repr(c["removed"]))
                if kept < KEEP_ENTRIES and size <= MAX_ENTRY_BYTES:
                    kept += 1
                    continue
                c["removed"] = [{**r, "e": None} for r in c["removed"]]
            else:
                c["removed"], c["added"] = [], []
        del self._doc["changes"][:-MAX_CHANGES]
        try:
            self._file.save(self._doc)
        except (OSError, ValueError) as e:
            return type(e).__name__
        return None
