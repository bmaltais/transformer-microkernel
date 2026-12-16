"""reflex.tmk: lines a brain has answered the same way before, kept in its own associative layer (Milestone 4, Issue #11).

A reflex maps a typed line to the commands a brain gave for it. After REPEATS identical answers the reflex is live: the next time the
same line is typed in the same folder, the cockpit runs the commands itself and the brain is not called. The layer is the shared
associative layer of tmk/assoc.py: the key is the words of the line (position tagged, the address head), the value is
{"line", "cmds", "cwd", "seen"}. The lookup runs on the host (tmk/assoc.py), not inside tmk_engine; the commands a reflex fires
run in the weights as always, through the same gates as any line. The layer has its own key space, so it never writes the base ROM.

What may be learned (learnable): nothing that points at the conversation (it, that, again, undo, ...) and no reply word (yes, ok,
go on, "the second one"), no correction, nothing that looks like a secret, only commands the kernel knows now, none of the tools that
change the weights (tc tas persist write post), and nothing destructive: no `rm` stage and no output redirect (> or >>; < only reads).
A line a brain answers in a way that cannot be learned drops the reflex the line had (observe). A reflex that stops working is the
cockpit's to drop(); the brain then gets the line again.

When the base ROM changes (the stored base_abi_hash differs), or the remembered facts change (the cockpit calls probation()), every
reflex goes on probation: one brain answer that agrees makes it live again, because the brain saw the facts when it chose the
commands. Forgetting a fact erases every reflex that shares a distinctive word with it (forget_words). A hit reinforces its slot in memory only; the next save() writes it. Nothing is written until something is learned."""

from __future__ import annotations

from typing import NamedTuple

from .assoc import LayerFile, address_of, distinctive, looks_like_secret, tokens, words
from .dialect import calls, kernel_parse
from .kernel import shell_segments
from .layers import LayerType
from .manifest import Capability

NAME = "reflex.tmk"
REPEATS = 3
CAPACITY = 256
FORBIDDEN = frozenset(["tc", "tas", "persist", "write", "post"])
POINTERS = frozenset(["it", "it's", "that", "that's", "this", "them", "those", "these", "again", "same", "previous", "above", "undo", "other", "instead",
                      "one"])   # "the second one", "that one"
REPLIES = frozenset(["yes", "yep", "yeah", "y", "ok", "okay", "sure", "go", "go on", "go ahead", "continue", "next", "more", "proceed", "do so",
                     "please"])   # an answer to a brain's question, whatever the folder: the same words mean something else each time
CORRECTIONS = frozenset(["no", "nope", "wrong", "actually", "oops", "sorry", "stop", "cancel"])
MAX_LINE, MAX_CMDS, MAX_CMD_BYTES = 1000, 32, 8000
SUMMARY = ("Lines a brain answered the same way again and again, run without a brain from now on. "
           "Private: it holds your lines and commands, and is never exported.")
# How the layer is used, as the manifest says it. `:reflexes` is a line of the cockpit's _META, "?line" is read by dialect.interpret, and the
# example line of the last entry really becomes a reflex after REPEATS equal answers; tests/test_reflex.py checks all three.
EXAMPLE_LINE = "show the files"
CAPABILITIES = (
    Capability("command", ":reflexes", ":reflexes", "lists the learned lines, what each runs, where, and how often a brain answered it the same way"),
    Capability("command", "?line", "?" + EXAMPLE_LINE, "a line that starts with ? asks a brain anyway: no reflex, no memory answer"),
    Capability("rule", "learning", EXAMPLE_LINE,
               f"a line a brain answers with the same commands {REPEATS} times, in the same folder, then runs by itself; never rm, > or >>"),
)


class Gone(NamedTuple):
    lines: list     # the lines of the reflexes erased
    damaged: int    # undecodable copies deleted with it


class Row(NamedTuple):
    line: str
    cmds: list
    cwd: str | None
    seen: int
    live: bool


def key(line):
    """The words of the line, whitespace collapsed, trailing ? and ! dropped, and one final full stop when it ends a word ("show the
    files." but not "files in .", "..", "sub/.."), case kept except a leading Capitalised word."""
    s = " ".join(line.split()).rstrip("?! ")
    if s.endswith(".") and len(s) > 1 and s[-2].isalnum():
        s = s[:-1]
    ws = s.split(" ")
    if ws[0][:1].isupper() and not any(c.isupper() for c in ws[0][1:]):
        ws[0] = ws[0].lower()
    return " ".join(ws).strip()


def _valid(v):
    return (isinstance(v, dict) and set(v) == {"line", "cmds", "cwd", "seen"} and isinstance(v["line"], str)
            and isinstance(v["cmds"], list) and all(isinstance(c, str) for c in v["cmds"])
            and (v["cwd"] is None or isinstance(v["cwd"], str)) and type(v["seen"]) is int and 0 <= v["seen"] < 1 << 31)


def _segments(cmds, known):
    """[(stages, targets, writes)] for every segment of the command lines, or None when one of them is not something the kernel runs as written
    or names a command that is unknown or forbidden."""
    known, out = set(known), []
    for c in cmds:
        for seg in shell_segments(c):
            parsed = kernel_parse(seg)
            if parsed is None:
                return None
            if any(st[0] not in known or st[0] in FORBIDDEN for st in parsed[0]):
                return None
            if parsed[0] or parsed[1]:   # a segment that only redirects ("> notes.txt") counts
                out.append(parsed)
    return out


def learnable(line, cmds, known):
    if not cmds or len(cmds) > MAX_CMDS or sum(map(len, cmds)) > MAX_CMD_BYTES or len(line) > MAX_LINE or not key(line):
        return False
    ws = words(line)
    if not ws or ws[0] in CORRECTIONS or ws[:2] in (["i", "meant"], ["i", "said"]) or POINTERS & set(ws) or " ".join(ws) in REPLIES:
        return False
    if looks_like_secret(line) or any(looks_like_secret(c) for c in cmds):
        return False
    segs = _segments(cmds, known)
    if not segs or any(writes or any(st[0] == "rm" for st in stages) for stages, _, writes in segs):
        return False   # a destructive command is never learned: the brain decides each time
    first = (tokens(line) or [""])[0]
    # key() lowers a leading capital, so "Makefile lines" and "makefile lines" would be one reflex for two files
    return not any(first in tokens(a) for stages, targets, _ in segs for a in [*(a for st in stages for a in st[1:]), *targets])


class Reflexes:
    """The reflex layer of one state dir. note: what the user should know after a recovery or a ROM change, else ""."""

    def __init__(self, state, base_abi, capacity=CAPACITY):
        self._file = LayerFile(state, NAME, LayerType.REFLEX, base_abi, capacity, _valid, lambda v: [v["line"], *v["cmds"]],
                               SUMMARY, CAPABILITIES)
        self._assoc, stored, self.note = self._file.load()
        if stored is not None and stored != self._file.abi and self._assoc.slots:
            self.probation()
            probation = (f"the base ROM changed: {len(self._assoc.slots)} reflexes are on probation, "
                         "one brain answer that agrees makes each live again")
            self.note = "; ".join(filter(None, [self.note, probation]))

    def _slot(self, line):
        k = key(line)
        i = self._assoc.read(address_of(k.split(" "))) if k else None
        return i, (self._assoc.slots[i] if i is not None else None), k

    def observe(self, line, cmds, cwd, known):
        """The brain answered `line` with `cmds` in `cwd`. Learns it when learnable, else drops the line's reflex. True when it is live now."""
        cmds = list(cmds)
        if not learnable(line, cmds, known):
            self.drop(line)   # the brain answered it in a way no reflex may repeat: the old reflex of this line is stale
            return False
        slot, k = self._slot(line)[1:]
        value, strength = {"line": k, "cmds": cmds, "cwd": cwd, "seen": 1}, 1.0
        if slot is not None and slot.value["cmds"] == cmds:
            old = slot.value
            value["seen"] = min(old["seen"] + 1, 1 << 30)
            value["cwd"] = old["cwd"] if old["cwd"] == cwd else None   # the same answer from a second folder: anywhere
            strength = self._assoc.effective(slot) + 1.0
        self._assoc.write(address_of(k.split(" ")), (), value, strength)
        return value["seen"] >= REPEATS

    def serves(self, line, cwd, known):
        """True when lookup() would answer: live, same folder (or anywhere), every command still known."""
        slot = self._slot(line)[1]
        v = slot and slot.value
        return bool(v) and v["seen"] >= REPEATS and v["cwd"] in (None, cwd) and bool(_segments(v["cmds"], known))

    def lookup(self, line, cwd, known, reinforce=True):
        """The commands to run for this line, or None. A hit reinforces (`reinforce=False`: a look that changes nothing, for a question
        whether a line would be served)."""
        if not self.serves(line, cwd, known):
            return None
        i, slot, _ = self._slot(line)
        if reinforce:
            self._assoc.reinforce(i)
        return list(slot.value["cmds"])

    def drop(self, line):
        i, _, _ = self._slot(line)
        return i is not None and self._assoc.erase(i)

    def live(self):
        """How many reflexes are live. Telemetry asks from its own thread while a turn may learn, so it counts over a copy."""
        return sum(1 for s in list(self._assoc.slots.values()) if s.value["seen"] >= REPEATS)

    def list(self, live_only=False):
        """Rows for display, by line."""
        rows = [Row(v["line"], list(v["cmds"]), v["cwd"], v["seen"], v["seen"] >= REPEATS) for v in (s.value for s in self._assoc.slots.values())]
        return sorted((r for r in rows if r.live or not live_only), key=lambda r: r.line)

    def probation(self):
        """Every reflex needs one more agreeing brain answer to be live. The ROM changed, or the facts did: the brain chose the commands
        knowing other things. Saved with the next save()."""
        for s in self._assoc.slots.values():
            s.value["seen"] = min(s.value["seen"], REPEATS - 1)

    def drop_calls(self, names):
        """Erase every reflex whose commands run one of these tools: the name now means another program, or none. Saved with the next save().
        How many were erased."""
        gone = [i for i, s in list(self._assoc.slots.items()) if any(calls(s.value["cmds"], n) for n in names)]
        return sum(self._assoc.erase(i) for i in gone)

    def forget_line(self, line):
        """Erase the reflex of this line (the same key) from the file, its slots and quarantined copies."""
        k = key(line)
        return self._forget(lambda s: bool(k) and s.value["line"] == k)

    def forget_words(self, texts):
        """Erase every reflex whose line or commands share a distinctive word (assoc.distinctive) with one of these texts, from the file,
        its slots and quarantined copies. More than the reflexes that name the text, on purpose: over-erasing is harmless."""
        wanted = set().union(*map(distinctive, texts))
        return self._forget(lambda s: bool(wanted & distinctive(" ".join([s.value["line"], *s.value["cmds"]]))))

    def _forget(self, match):
        lines = [s.value["line"] for s in self._assoc.slots.values() if match(s)]
        purged = self._file.purge(self._assoc, match)
        return Gone(lines or purged.found[:1], purged.damaged)     # found only in an old copy: its line comes first

    def save(self):
        """Write the layer if it changed. An OSError (disk full) leaves the previous file valid and this object usable."""
        return self._file.save(self._assoc)
