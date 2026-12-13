"""memory.tmk: short facts the user has told the assistant, kept in their own associative layer (Milestone 4, Issue #11).

Each fact is a slot of the shared layer in tmk/assoc.py: the key is the address of the fact's subject (and a content head for recall),
the value is {"text"}. The lookup runs on the host (tmk/assoc.py), not inside tmk_engine. A fact the user said is pinned and never decays; a
fact that was only observed (pinned=False) fades with use of the layer and is evicted first. The layer is not tied to the base ROM:
after a ROM change the file is simply stamped again.

"X is Y" (is, are or =) has the address X, anything else its whole text, so "my editor is emacs" replaces "my editor is vim", while
"I prefer tabs over spaces" and "I prefer spaces over tabs" stay two facts. A subject that starts with when, if, because, after, before,
while or unless is a condition, not a subject: the whole text is the address. Addresses and "the same fact" compare exact tokens
(assoc.tokens: `c` and `c++`, `5` and `-5` differ). A question is never a fact, a secret is refused (the error
never repeats it), and what is stored is plain UTF-8 text with no control characters. After each write the layer is encoded and
decoded again and the fact must answer its own query from those bytes alone (the "Learning by Distilling Context" check).
forget() erases a fact from the file, its rollback slots and its quarantined copies, by address too, so an older value of the same
subject goes with it. Who may call tell(): the user, and a brain only with text that is a verbatim part of the line the user typed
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

NAME = "memory.tmk"
CAPACITY = 512
MAX_TEXT = 400
_COPULA = re.compile(r"\s+(?:is|are)\s+|\s*=\s*", re.IGNORECASE)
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


class Forgotten(NamedTuple):
    forgotten: list   # texts that are gone
    ambiguous: list   # [(id, text)]: more than one fact matches, say which
    traces: list = ()   # every text erased in any copy (older values of the same subject included): the caller scrubs its own copies
    # nothing matched: forgotten and ambiguous are empty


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
        self._file = LayerFile(state, NAME, LayerType.MEMORY, base_abi, capacity, _valid, lambda v: [v["text"]])
        self._assoc, _, self.note = self._file.load()
        self._replaced = {}   # address -> the texts this session replaced: not in any file copy, but a history may still hold them

    def tell(self, text, pinned=True):
        """Remember a fact. Returns Told. ValueError (with the reason, never the secret) for a question, an empty or too long text, control
        characters or something that looks like a secret; LayerFull when every slot is pinned."""
        text = " ".join(text.split())
        if not text:
            raise ValueError("there is nothing to remember")
        if text.endswith("?"):
            raise ValueError("a question is not a fact, so it is not remembered")
        if len(text) > MAX_TEXT:
            raise ValueError(f"a fact is at most {MAX_TEXT} characters; this one has {len(text)}")
        if any(ord(c) < 32 or ord(c) == 127 for c in text):
            raise ValueError("a fact cannot hold control characters")
        if looks_like_secret(text):
            raise ValueError("this looks like a secret (a password, key or token): memory keeps no secrets, so it was not stored")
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
        if old is not None:
            self._replaced.setdefault(address, []).append(old)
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

    def forget(self, what):
        """Forget by id, by subject address, by exact text, else by content words when exactly one fact has all of them. More than one:
        Forgotten.ambiguous lists the candidates and nothing is erased. The text is erased from the file, its slots and its quarantined
        copies, by address too."""
        s, target = self._assoc.slots, []
        what = " ".join(what.split())
        if what.isdigit() and int(what) in s:
            target = [int(what)]
        elif (i := self._assoc.read(address_of(_subject(what)))) is not None and _subject(what):
            target = [i]
        else:
            target = [i for i in s if _norm(s[i].value["text"]) == _norm(what)] if _norm(what) else []
        if not target and (want := set(content_words(what))):
            target = [i for i in s if want <= {w for w in content_words(s[i].value["text"])}]
            if len(target) > 1:
                return Forgotten([], [(i, s[i].value["text"]) for i in sorted(target)])
        if not target:
            return Forgotten([], [])
        texts = [s[i].value["text"] for i in target]
        addresses = {s[i].address for i in target}
        traces = self._file.purge(self._assoc, lambda sl: sl.address in addresses or sl.value["text"] in texts)
        older = [t for a in addresses for t in self._replaced.pop(a, [])]
        return Forgotten(texts, [], list(dict.fromkeys([*traces, *older])))

    def save(self):
        """Write the layer if it changed. An OSError (disk full) leaves the previous file valid and this object usable."""
        return self._file.save(self._assoc)
