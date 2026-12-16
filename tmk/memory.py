"""memory.tmk: short facts the user has told the assistant, kept in their own associative layer (Milestone 4, Issue #11).

Each fact is a slot of the shared layer in tmk/assoc.py: the key is the address of the fact's subject (and a content head for recall),
the value is {"text"}. The lookup runs on the host (tmk/assoc.py), not inside tmk_engine. A fact the user said is pinned and never decays; a
fact that was only observed (pinned=False) fades with use of the layer and is evicted first. The layer is not tied to the base ROM:
after a ROM change the file is simply stamped again.

"X is Y" (is, are, or = with a space on both sides) has the address X, anything else its whole text, so "my editor is emacs" replaces "my editor is vim", while
"I prefer tabs over spaces" and "I prefer spaces over tabs" stay two facts. A subject that starts with when, if, because, after, before,
while or unless is a condition, not a subject: the whole text is the address. Addresses and "the same fact" compare exact tokens
(assoc.tokens: `c` and `c++`, `5` and `-5` differ). A question is never a fact; a secret is refused unless the user's own `:remember` or
"remember that" asks (`tell(secret_ok=True)`: it is theirs to keep, in plain text in this private file; the turn's brain may keep one only as the user typed it in that turn; the sleep pass never), and what is stored is plain UTF-8 text with no control characters. After each write the layer is encoded and
decoded again and the fact must answer its own query from those bytes alone (the "Learning by Distilling Context" check).
forget() erases a fact only on an exact hit: its id (by_id, the user's `:forget ID`), its subject address ("my editor") or its whole
text. It erases from the file, the rollback slots and the quarantined copies, by address too, so an older value of the same subject goes
with it; a fact that only a copy still holds (a replaced value) is found there by the same exact address or text. The files are written
first and the layer changes last, so a failed write (OSError) leaves the fact found and a retry works. Every undecodable slot and
quarantined copy of the layer goes with a successful forget: nobody can prove what is in them. Words only list candidates (find),
they never erase. Who may call tell(): the user, and a brain only with text that is a verbatim part of the line the user typed
(the cockpit checks that, tmk/actions.py)."""

from __future__ import annotations

import re
from typing import NamedTuple

from .assoc import (
    ARTICLES,
    Assoc,
    LayerFile,
    address_of,
    content_of,
    content_words,
    looks_like_secret,
    tokens,
)
from .layers import LayerError, LayerType
from .manifest import Capability

NAME = "memory.tmk"
CAPACITY = 2048      # slots; a layer saved with fewer grows to this when it loads (assoc.LayerFile.load)
MAX_TEXT = 2000
SUMMARY = "The short facts you told the assistant (your editor, your shell ...), kept on this machine for later turns. Private: never exported."
# The ways to use the layer, as the manifest says them. The `:` examples are lines of the cockpit's _META and "what is my ..." is read by
# dialect.memory_subject; tests/test_memory.py checks each one against that code, so the text cannot drift from it.
CAPABILITIES = (
    Capability("command", ":remember", ":remember TEXT", "keeps a fact; a new fact about the same subject replaces the old one"),
    Capability("command", ":recall", ":recall WORDS", "lists the facts that share these words, best first"),
    Capability("command", ":forget", ":forget WHAT", "erases a fact, by its id, its subject or its whole text, from the layer and from every copy of it"),
    Capability("command", ":memory", ":memory", "lists every fact with its id"),
    Capability("command", "what is my X", "what is my editor?", "answers from the fact whose subject is exactly that; no such fact: a brain is asked"),
)
SECRET = "this looks like a secret (a password, key or token): only a fact the user asked to remember keeps one (the sleep pass never does), so it was not stored"
PLAIN = ("this looks like a secret: it is kept as plain text in memory.tmk on this machine (the file is private to you, not encrypted). A brain sees it as it is, "
         "like any text you type, as Claude Code's model does; traces, logs and pack exports keep what looks like a secret behind a placeholder")
_COPULA = re.compile(r"\s+(?:is|are)\s+|\s+=\s+", re.IGNORECASE)
_CONDITIONS = frozenset(["when", "if", "because", "after", "before", "while", "unless"])
_NOT_SUBJECTS = frozenset(["this", "that", "it", "there", "here", "these", "those", "they", "he", "she", "we", "you", "what", "who", "which", "how", "why"])


class Told(NamedTuple):
    """status: "new", "replaced" (old holds the text it replaced), "already" (the fact was known; old is that text) or "kept" (an
    observed fact does not replace one the user said; old is the user's text)."""
    status: str
    id: int
    text: str
    old: str | None = None


class Row(NamedTuple):
    id: int
    text: str
    pinned: bool


class Found(NamedTuple):
    """What forget(what) would do. traces: the texts it erases in the layer and every copy, and "<subject> is" for older values (what
    the caller scrubs from its own copies); empty when nothing matches exactly. candidates: [(id or "-", text)] of the facts that hold
    all the words, and only then (a "-" is a copy: type its whole text); nothing is erased for them."""
    traces: list
    candidates: list


class Forgotten(NamedTuple):
    count: int         # facts erased: those of the layer, else those only a copy held
    traces: list       # as Found.traces
    damaged: int = 0   # undecodable copies deleted with it


def _valid(v):
    return isinstance(v, dict) and set(v) == {"text"} and isinstance(v["text"], str) and 0 < len(v["text"]) <= MAX_TEXT


def _subject(text):
    return [t for t in tokens(text) if t not in ARTICLES]


def _split(text):
    """(subject words, value) of "X is Y"; the whole text is the subject when there is no usable X."""
    m = _COPULA.search(text)
    if m:
        left, right = text[:m.start()].strip(), text[m.end():].strip()
        subject = _subject(left)
        if right and subject and " ".join(subject) not in _NOT_SUBJECTS and subject[0] not in _CONDITIONS:
            return subject
    return _subject(text)


def _norm(text):
    return " ".join(tokens(text))


class Memory:
    """The memory layer of one state dir. note: what the user should know after a recovery, else ""."""

    def __init__(self, state, base_abi, capacity=CAPACITY):
        self._file = LayerFile(state, NAME, LayerType.MEMORY, base_abi, capacity, _valid, lambda v: [v["text"]], SUMMARY, CAPABILITIES)
        self._assoc, _, self.note = self._file.load()

    def full(self):
        """True when every slot holds a fact: the next new fact would evict one."""
        return self.count() >= self._assoc.capacity

    def would_replace(self, text):
        """True when a fact with the subject of `text` exists and says something else: tell() would overwrite it."""
        text = " ".join(text.split())
        i = self._assoc.read(address_of(_split(text)))
        return i is not None and _norm(self._assoc.slots[i].value["text"]) != _norm(text)

    def erase(self, i):
        """Take the fact with this id out of memory only (the layer file is not touched): for a fact whose write to the file failed."""
        self._assoc.erase(i)

    def tell(self, text, pinned=True, secret_ok=False):
        """Remember a fact. Returns Told. ValueError (with the reason, never the secret) for a question, an empty or too long text, control
        characters, or something that looks like a secret unless `secret_ok` (the user's own act); LayerFull when every slot is pinned."""
        text = " ".join(text.split())
        if not text:
            raise ValueError("there is nothing to remember")
        if text.endswith("?"):
            raise ValueError("a question is not a fact, so it is not remembered")
        if len(text) > MAX_TEXT:
            raise ValueError(f"a fact is at most {MAX_TEXT} characters; this one has {len(text)}")
        if any(ord(c) < 32 or ord(c) == 127 for c in text):
            raise ValueError("a fact cannot hold control characters")
        if looks_like_secret(text) and not secret_ok:
            raise ValueError(SECRET)
        address = address_of(_split(text))
        a = self._assoc
        i = a.read(address)
        old = a.slots[i].value["text"] if i is not None else None
        if old is not None and _norm(old) == _norm(text):
            a.write(address, content_of(content_words(old)), {"text": old}, pinned=pinned)
            return Told("already", i, old, old)
        if old is not None and a.slots[i].pinned and not pinned:
            return Told("kept", i, old, old)
        i, _ = a.write(address, content_of(content_words(text)), {"text": text}, pinned=pinned)
        self._check(i, address, text)
        return Told("new" if old is None else "replaced", i, text, old)

    def _check(self, i, address, text):
        """The fact must answer its own query from the encoded bytes alone."""
        try:
            back = Assoc.decode(self._assoc.encode(), _valid)
            ok = back.read(address) is not None and back.slots[back.read(address)].value["text"] == text
        except LayerError:
            ok = False
        if not ok:
            self._assoc.erase(i)
            raise LayerError("the fact did not read back from the layer, so it was not stored")

    def answer(self, subject):
        """The text of the fact whose address is exactly this subject ("my editor"), else None."""
        ws = _subject(subject)
        i = self._assoc.read(address_of(ws)) if ws else None
        return self._assoc.slots[i].value["text"] if i is not None else None

    def recall(self, query, limit=5):
        """[(id, text)], most relevant first (IDF-weighted overlap of content words)."""
        ranked = self._assoc.rank(content_of(content_words(query)))
        return [(i, self._assoc.slots[i].value["text"]) for _, i in ranked[:limit]]

    def context(self, query, budget):
        """[(id, text)] for a prompt: the facts that match the query first (best first), then the rest newest first, whole facts only,
        as many as fit in `budget` characters (a fact costs its length and a newline; the first that does not fit ends the list)."""
        ranked = [i for _, i in self._assoc.rank(content_of(content_words(query)))]
        seen = set(ranked)
        rest = [r.id for r in self.all() if r.id not in seen]
        out, used = [], 0
        for i in ranked + rest:
            text = self._assoc.slots[i].value["text"]
            if used + len(text) + 1 > budget:
                break
            out.append((i, text))
            used += len(text) + 1
        return out

    def count(self):
        return len(self._assoc.slots)

    def all(self):
        """Every fact as Row(id, text, pinned), newest first."""
        s = self._assoc.slots
        return [Row(i, s[i].value["text"], s[i].pinned) for i in sorted(s, key=lambda i: (-s[i].tick, i))]

    def _exact(self, what, by_id):
        """(ids of the layer, match) for an exact hit, else ([], None). match(slot) says which slots of the layer and of its copies go: by
        id, address or text the layer holds, everything at that address and every slot with that text; when only a copy holds it, its
        whole text erases only that text and its subject everything of that subject."""
        s, what = self._assoc.slots, " ".join(what.split())
        subject, norm = _subject(what), _norm(what)
        address = address_of(subject) if subject else None
        ids = []
        if by_id and what.isdigit() and int(what) in s:
            ids = [int(what)]
        elif address is not None and (i := self._assoc.read(address)) is not None:
            ids = [i]
        elif norm:
            ids = [i for i in s if _norm(s[i].value["text"]) == norm]
        if ids:
            addresses, texts = {s[i].address for i in ids}, {_norm(s[i].value["text"]) for i in ids}
            return ids, lambda sl: sl.address in addresses or _norm(sl.value["text"]) in texts
        tries = ([lambda sl: sl.address == address] if address else []) + ([lambda sl: _norm(sl.value["text"]) == norm] if norm else [])
        for match in tries:
            if self._file.find(match):
                return [], match
        return [], None

    def _traces(self, texts):
        """The texts and, for a fact that was "X is Y", "X is": a history can still hold an older value that no copy has."""
        older = [f"{' '.join(subject)} {verb}" for t in texts if (subject := _split(t)) != _subject(t) for verb in ("is", "are", "=")]
        return list(dict.fromkeys([*texts, *older]))

    def unreadable(self):
        """The names of the copies a forget cannot search. A successful forget deletes them."""
        return self._file.unreadable()

    def find(self, what, by_id=False):
        """Found(traces, candidates) for forget(what, by_id): erases nothing."""
        _, match = self._exact(what, by_id)
        if match is not None:
            return Found(self._traces(self._file.find(match, self._assoc)), [])
        want = set(content_words(what))
        if not want:
            return Found([], [])
        def has(sl):
            return want <= set(content_words(sl.value["text"]))
        s = self._assoc.slots
        rows = [(i, s[i].value["text"]) for i in sorted(s) if has(s[i])]
        return Found([], rows + [("-", t) for t in self._file.find(has) if t not in {t for _, t in rows}])

    def forget(self, what, by_id=False):
        """Erase a fact on an exact hit (see the module doc). Forgotten(0, [], 0) when nothing matches exactly."""
        ids, match = self._exact(what, by_id)
        if match is None:
            return Forgotten(0, [], 0)
        purged = self._file.purge(self._assoc, match)
        return Forgotten(len(ids) or len(purged.found), self._traces(purged.found), purged.damaged)

    def save(self):
        """Write the layer if it changed. An OSError (disk full) leaves the previous file valid and this object usable."""
        return self._file.save(self._assoc)
