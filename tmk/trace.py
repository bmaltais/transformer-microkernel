"""trace.tmk: what the OS did for the lines the user typed, kept for the idle passes of tmk/sleep.py and for tmk/evo.py (Milestone 5, Issue #12).

One record per typed turn: the line, the folder, the commands that ran, the brain that answered ("" when a reflex or memory did), whether
the turn worked, whether the user then corrected it, the trust of the line, and whether a sleep pass has been through it. No outputs. A turn
that asked more than one brain also has `tried`, their names in order (`brain` stays the last one: a sleep pass asks a line again of that
brain only); why each failed is never stored here (an error can quote an outsider; the outcome log holds no text either). `tokens` (also
optional) is what each command cost, the kernel tokens `Runtime.run` returned, one number for each of `cmds`: a figure, never its output.
At most MAX_RECORDS: the oldest slept one goes first, else the oldest. A line or command that looks like a secret, a line over MAX_LINE
characters and a turn of more than MAX_CMDS commands are never stored (a cut line would be another line).

The file has NO rollback slot and a damaged file is deleted (tmk/jsonlayer.py), so a forget has one file to clean: forget() drops every record
that shares a distinctive word with the text, or mentions it, and has written the file (even when memory held no such record) before it
returns (an OSError drops nothing). Records are copies in and out; one lock covers the turn thread that adds and the thread that reads.
A record is dropped once a pass has slept on it unless it ran a grown tool (prune): evolution needs those commands, nothing else needs
to keep what the user typed."""

from __future__ import annotations

import threading

from .assoc import distinctive, looks_like_secret, mentions
from .dialect import calls
from .jsonlayer import JsonLayer
from .layers import LayerType
from .manifest import Capability
from .reflex import MAX_CMD_BYTES, MAX_CMDS, MAX_LINE, key

NAME = "trace.tmk"
MAX_RECORDS = 500
MAX_BRAIN = 100
MAX_VIA = 16      # the longest name of an app (tmk/apps.py NAME)
MAX_TRIED = 20          # brains asked in one turn, when more than one
MAX_CWD = 1000
WEB, MODEL, LOCAL, KEYBOARD = 0, 1, 2, 3   # trust of the line: the values of security.Trust (a test holds them together)
SUMMARY = ("The lines you typed that ran or were answered, with the folder, the commands and the brain, kept for a while so sleep can turn them "
           "into reflexes and facts. No outputs. Private: never exported.")
CAPABILITIES = (Capability("command", "sleep", ":sleep", "learns from the recent lines now (reflexes and facts); --sleep MINUTES does it when you are away"),)
_FIELDS = {"id", "line", "cwd", "cmds", "brain", "ok", "corrected", "trust", "slept"}
_OPTIONAL = {"tried", "tokens", "via"}        # a file of before has neither
MAX_TOKENS = 10**12                    # far above a session (199M): a bound for the check of a file, not a limit of the kernel


def _encodes(*texts):
    """False when a text cannot be written as UTF-8 (a lone surrogate, a cut emoji of a web page): every save of the file would fail."""
    try:
        for t in texts:
            t.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _tried_ok(t):
    return isinstance(t, list) and 2 <= len(t) <= MAX_TRIED and all(isinstance(n, str) and len(n) <= MAX_BRAIN for n in t)


def _tokens_ok(t, cmds):
    return isinstance(t, list) and len(t) == len(cmds) and all(type(n) is int and 0 <= n <= MAX_TOKENS for n in t)


def _record_ok(r):
    return (isinstance(r, dict) and _FIELDS <= set(r) <= _FIELDS | _OPTIONAL and ("tried" not in r or _tried_ok(r["tried"]))
            and ("tokens" not in r or _tokens_ok(r["tokens"], r["cmds"])) and ("via" not in r or isinstance(r["via"], str) and 0 < len(r["via"]) <= MAX_VIA) and type(r["id"]) is int and r["id"] >= 0
            and isinstance(r["line"], str) and 0 < len(r["line"]) <= MAX_LINE and isinstance(r["cwd"], str) and len(r["cwd"]) <= MAX_CWD
            and isinstance(r["cmds"], list) and len(r["cmds"]) <= MAX_CMDS and all(isinstance(c, str) for c in r["cmds"])
            and sum(map(len, r["cmds"])) <= MAX_CMD_BYTES and isinstance(r["brain"], str) and len(r["brain"]) <= MAX_BRAIN
            and type(r["ok"]) is bool and type(r["corrected"]) is bool and type(r["slept"]) is bool
            and type(r["trust"]) is int and WEB <= r["trust"] <= KEYBOARD)


def _valid(doc):
    if not (isinstance(doc, dict) and set(doc) == {"next", "records"} and type(doc["next"]) is int and isinstance(doc["records"], list)
            and len(doc["records"]) <= MAX_RECORDS and all(_record_ok(r) for r in doc["records"])):
        return False
    ids = [r["id"] for r in doc["records"]]
    return len(set(ids)) == len(ids) and all(i < doc["next"] for i in ids)


def _empty():
    return {"next": 0, "records": []}


def _copy(r):
    return {**r, "cmds": list(r["cmds"]), **{k: list(r[k]) for k in ("tried", "tokens") if k in r}}


def spent(records, tools):
    """{tool: [uses, tokens]} for each of `tools` (the grown tools' names): over the records the sleep and evolution rules take as evidence
    (trust at least MODEL, so a turn that web text shaped counts for nothing) and only over the commands that have a figure, so tokens / uses is
    what one use costs. A line that runs two tools counts its whole cost for each. Pure; the layer that picks the tool to improve (a later slice
    of #82) will call it with `Trace.records()`."""
    out = {t: [0, 0] for t in tools}
    for r in records:
        if r["trust"] >= MODEL and "tokens" in r:
            for cmd, n in zip(r["cmds"], r["tokens"], strict=True):
                for t, row in out.items():
                    if calls([cmd], t):
                        row[0], row[1] = row[0] + 1, row[1] + n
    return out


class Trace:
    """The trace of one state dir. note: what the user should know after a damaged file was deleted, else ""."""

    def __init__(self, state, base_abi):
        self._file = JsonLayer(state, NAME, LayerType.TRACE, base_abi, _valid, _empty, SUMMARY, CAPABILITIES, slots=False)
        self._lock = threading.RLock()
        self._doc, self.note = self._file.load()

    def add(self, line, cwd, cmds, brain, ok, trust, tried=(), tokens=(), via=""):
        """Record a turn. The id of the record, or None when it may not be stored (see the module doc). `tried`: the brains asked, kept
        when there were two or more. `tokens`: what each command cost, kept when there is one number for each command. `via`: the app whose input bar the line was typed in."""
        line, cmds = " ".join(str(line).split()), [str(c) for c in cmds]
        tried, tokens = [str(n)[:MAX_BRAIN] for n in tried][:MAX_TRIED], list(tokens)
        if not _encodes(line, str(cwd), *cmds, str(brain or ""), *tried):
            return None
        if (not line or len(line) > MAX_LINE or len(cwd) > MAX_CWD or len(cmds) > MAX_CMDS or sum(map(len, cmds)) > MAX_CMD_BYTES
                or not WEB <= trust <= KEYBOARD or looks_like_secret(line) or any(looks_like_secret(c) for c in cmds)):
            return None
        with self._lock:
            recs, i = self._doc["records"], self._doc["next"]
            if len(recs) >= MAX_RECORDS:
                recs.pop(next((n for n, r in enumerate(recs) if r["slept"]), 0))
            recs.append({"id": i, "line": line, "cwd": str(cwd), "cmds": cmds, "brain": str(brain or "")[:MAX_BRAIN], "ok": bool(ok),
                         "corrected": False, "trust": int(trust), "slept": False, **({"tried": tried} if len(tried) > 1 else {}),
                         **({"tokens": tokens} if tokens and _tokens_ok(tokens, cmds) else {}), **({"via": str(via)[:MAX_VIA]} if via else {})})
            self._doc["next"] = i + 1
            return i

    def correct_last(self):
        """The user said the last brain answer was wrong: mark the newest record a brain answered. False when there is none."""
        with self._lock:
            for r in reversed(self._doc["records"]):
                if r["brain"]:
                    r["corrected"] = True
                    return True
        return False

    def records(self):
        """Copies of every record, oldest first."""
        with self._lock:
            return [_copy(r) for r in self._doc["records"]]

    def using(self, tool):
        """Copies of the records whose commands call `tool`."""
        return [r for r in self.records() if calls(r["cmds"], tool)]

    def counts(self):
        """{reflex.key(line): how many records}."""
        out = {}
        for r in self.records():
            k = key(r["line"])
            out[k] = out.get(k, 0) + 1
        return out

    def forget(self, texts, exact=()):
        """Drop every record that shares a distinctive word with one of the texts or mentions one of texts or exact (in its line or
        commands: `exact` is what the user typed to forget, whose words alone prove nothing), and write the file before returning, even when
        nothing is dropped in memory (a pass may have pruned a record whose save failed). The number dropped. An OSError drops nothing:
        the caller says "not forgotten, try again"."""
        texts, exact = [t for t in texts if t and t.strip()], [t for t in exact if t and t.strip()]
        wanted = set().union(*map(distinctive, texts)) if texts else set()

        def hit(r):
            return bool(wanted & distinctive(" ".join([r["line"], *r["cmds"]]))) or any(mentions(s, t) for t in texts + exact for s in [r["line"], *r["cmds"]])
        with self._lock:
            kept = [r for r in self._doc["records"] if not hit(r)]
            dropped = len(self._doc["records"]) - len(kept)
            self._file.save({**self._doc, "records": kept})
            self._doc["records"] = kept
            return dropped

    def slept(self, ids):
        """Mark the records with these ids as slept on (written by the next save())."""
        ids = set(ids)
        with self._lock:
            for r in self._doc["records"]:
                if r["id"] in ids:
                    r["slept"] = True

    def prune(self, tools):
        """Drop the slept records that call none of `tools` (the grown tools). The number dropped; written by the next save()."""
        tools = list(tools)
        with self._lock:
            kept = [r for r in self._doc["records"] if not r["slept"] or any(calls(r["cmds"], t) for t in tools)]
            dropped = len(self._doc["records"]) - len(kept)
            self._doc["records"] = kept
            return dropped

    def save(self):
        """Write the file if it changed. An OSError (disk full) leaves the previous file valid and this object usable."""
        with self._lock:
            return self._file.save(self._doc)
