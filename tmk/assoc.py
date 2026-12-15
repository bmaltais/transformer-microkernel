"""The associative layer that reflex.tmk and memory.tmk share (Milestone 4, Issue #11).

A layer is a sparse key matrix plus a value table, read by hard attention, the base kernel's own mechanism: a query is a sparse 0/1
vector of hashed features, the score of a slot is its dot product with the query, and a slot fires when its score reaches the
slot's threshold. Two heads: the address (position-tagged words plus a length feature) and the content (a set of content words).
A read fires only when the dot product equals both the query's and the slot's norm, that is when every position matches. For 0/1
vectors that is exactly set equality, so the read is a dict lookup on the sorted address, and the result is identical to the dot
product. The content head ranks by IDF-weighted overlap and is used for recall.

The forward pass of these layers runs on the host (this file), not inside tmk_engine; the command a reflex fires still runs in the
weights as always. Why the layers are not spliced into the engine: a splice is replaced or removed only by a swap of the whole tool set (the first splice of a name wins), so
there would be no overwrite and no forgetting; the compiled circuit is valid only for the exact hash of the non-ROM weights; and a
fact that passed through the engine stays in its KV history and checkpoints. The layer has its own key space, a direct sum with the
base's residual space, so a write never touches a base slot: isolation from base.tmk is exact, not approximate (the files and the
`post` token count stay bit identical).

MIRAS: architecture = fixed-capacity slot matrix; attentional bias = hard dot-product attention; retention = half-life decay plus
eviction; learning rule = surprise-gated delta overwrite. write() is the delta rule with a one-hot address: the slot is overwritten in
place, surprise is the prediction error (0 when the slot already held this value, which only reinforces it; 1 otherwise). The clock is
logical (one tick per write or reinforcement), so being away for a month forgets nothing.

LayerFile is the layer's file: a TMK2 container (tmk/layers.py), mode 0600, a rollback slot once per session, and a load that
quarantines a bad file and restores the newest valid slot (tmk/userfs.py load_or_recover). Every write, a save and each copy a
purge rewrites, goes through manifest.commit (Issue #15), the one writer of a layer, so the file says what the layer is and offers
(summary and capabilities, constant texts of the layer's owner) and how often it changed. A manifest never holds a fact, a line, a
command or a count: the summary and the capabilities are constants, the changelog says "saved" or "forgot something" and never
what, and the only thing derived from the data is the digest of the body. A file written before manifests (no manifest, or a
damaged one) loads with its data and gets a manifest at its next write. purge() erases from the file, the slots
and the quarantined copies (files first, the in-memory layer last), deletes the undecodable copies and the layer's leftover temp
files, so a forgotten text leaves no trace in the family. Payload (little endian): "ASC1", capacity u32, clock
u64, count u32; per slot: id u32, tick u64, strength f64, pinned u8, n_address u16, n_content u16, value_len u32, the address and the
content as sorted u64 features, the value as UTF-8 JSON (ensure_ascii=False, so a raw scan of the file finds a text in any script).
decode() checks every bound against the bytes left before it reads, and refuses everything odd with LayerError."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from .layers import Layer, LayerError, _norm_hash, decode_layer
from .manifest import Capability, Change, commit
from .userfs import StateDir, load_or_recover

MAGIC = b"ASC1"
HEAD = struct.Struct("<4sIQI")
ROW = struct.Struct("<IQdBHHI")
MAX_CAPACITY = 4096
MAX_FEATURES = 256        # per head and slot
MAX_VALUE = 4096          # bytes of JSON per slot
MAX_STRENGTH = 8.0
HALF_LIFE = 200.0         # ticks (writes and reinforcements) after which a slot has half its strength
FLOOR = 0.05              # an unpinned slot below this effective strength is dropped
MODE = 0o600              # private layers: the file, its slots and its quarantined copies
SAVED, FORGOT = "saved a change", "forgot something"   # the only reasons a manifest of these layers gives: what changed is never said

# ------------------------------------------------------------------ words and features
_WORD = re.compile(r"[^\W_]+(?:['’.\-][^\W_]+)*")
ARTICLES = frozenset({"a", "an", "the"})
COPULAS = frozenset({"is", "are", "am", "was", "were", "be", "been", "being"})
STOP = frozenset(["my", "our", "your", "the", "and", "for", "with", "show", "list", "file", "files", "that", "this", "you", "what", "who",
                  "not", "but", "can", "has", "have", "from", "into", "out", "all", "any", "its", "his", "her", "they", "them", "one"])
_TERMS = r"\b(?:pass(?:words?|wd|phrases?|codes?)|pins?|api[ _-]?keys?|secret[ _-]?keys?|private[ _-]?keys?|secrets?|tokens?)\b"
_TERM = re.compile(_TERMS, re.IGNORECASE)
_REVERSED = re.compile(r"(?P<v>\S+)\s+(?:is|are|was|were)\s+(?:my|our|your|the)\s+(?:[\w'’.-]+\s+){0,3}?" + _TERMS + r"[\s.!]*$", re.IGNORECASE)   # "4821 is my bank pin"
_NOT_VALUE = frozenset(["what", "who", "which", "that", "this", "it", "there", "here", "where", "why", "how", "and", "or"])   # "what is my pin" holds none
_TAIL = re.compile(r"(?:\s+[\w'’.-]+){0,6}?\s*(?:[:=]|\s(?:is|are|was|were)\b)", re.IGNORECASE)   # up to 6 words, then is/are/was/were or : =
_NOT_ONE = frozenset(["manager", "budget", "policy", "length", "limit", "count", "usage", "prompt", "store"])   # "password manager is x": another thing
_KEYS = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bghp_[A-Za-z0-9]{16,}|\bgithub_pat_\w{16,}|\bAKIA[0-9A-Z]{16}|\bxox[a-z]-[A-Za-z0-9-]{10,}|-----BEGIN")
_NEXT = re.compile(r"\s+(\w+)")
_EDGE = " \"'`“”‘’.,;:!?()[]{}"      # what a value may be wrapped in or followed by in a sentence


_OPEN = "\"'`“‘([{"
_CLOSE = "\"'`”’)]}"
_END = ".,;!?:"


def tokens(text):
    """The exact tokens of a text, for addresses and for "is this the same fact": split on whitespace, surrounding quotes and brackets
    and sentence punctuation (. , ; ! ? and a trailing :) stripped, casefolded. Everything else stays, so `c` and `c++`, `5` and
    `-5`, `/src` and `src` are different tokens. Use words() only for the content head, where a looser match is wanted."""
    out = []
    for raw in text.split():
        t = raw.lstrip(_OPEN)
        t = (t.rstrip(_CLOSE + _END) or t.rstrip(_CLOSE)).casefold()   # ".." stays a token, a lone quote is none
        if t:
            out.append(t)
    return out


def mentions(haystack, text):
    """True when the tokens of text are a contiguous run in the tokens of haystack, articles ignored on both sides (empty text: False). It
    is what "this line talks about that text" means when a text is checked or scrubbed from a history, instead of a substring test
    ("a" is not in "a.txt")."""
    want, have = [t for t in tokens(text) if t not in ARTICLES], [t for t in tokens(haystack) if t not in ARTICLES]
    n = len(want)
    return n > 0 and any(have[i:i + n] == want for i in range(len(have) - n + 1))


def words(text):
    """Lower-case words of a text: letters and digits, with ' . - kept inside a word ("a.txt", "don't")."""
    return _WORD.findall(text.lower())


def content_words(text):
    """The words that carry meaning: articles and copulas are dropped, negations (not, never, no) stay."""
    return [w for w in words(text) if w not in ARTICLES and w not in COPULAS]


def distinctive(text):
    """The words of a text that tell it from others: 3 letters or more, not an article, a copula or a word of the small STOP list. What
    a forget compares to erase the reflexes and in-process copies that "talk about" a forgotten text (over-erasing is harmless)."""
    return {w for w in words(text) if len(w) >= 3 and w not in ARTICLES and w not in COPULAS and w not in STOP}


def _labels(text):
    """The end of each label that shows a secret in `text` ("my bank pin is" in "my bank pin is 4821"; `looks_like_secret`'s terms)."""
    for m in _TERM.finditer(text):
        rest = text[m.end():]
        nxt = _NEXT.match(rest)
        if not (nxt and nxt.group(1).lower() in _NOT_ONE) and (tail := _TAIL.match(rest)):
            yield m.end() + tail.end()


def _reversed(text):
    """The value of "4821 is my bank pin" (a value, then is/are, then my/our/the and a label at the end), or None."""
    m = _REVERSED.search(text)
    return m["v"] if m and m["v"].strip(_EDGE).lower() not in _NOT_VALUE else None


def looks_like_secret(text):
    """What looks like a secret, not a guarantee: password, passphrase, passcode, pin, api/secret/private key, secret or token (singular or
    plural) followed within about 6 words by is/are/was/were or : or =, unless the next word makes it another thing ("password manager",
    "token budget"); the same said the other way round at the end of a text ("4821 is my bank pin"); and well-known key prefixes. "my token
    budget is 35M" and "my pinned ui is dice" pass."""
    return next(_labels(text), None) is not None or _reversed(text) is not None or _KEYS.search(text) is not None


def secret_values(text):
    """The values that a fact which looks like a secret says, for the vault to learn: all that follows each label (and its first word: "4821 and my cat
    is grey" holds the pin 4821) and the value of a reversed one ("4821 is my bank pin"), each as written and trimmed of quotes and end marks (a
    password may end in "!"). [] when none."""
    text = " ".join(text.split())
    found = []
    for end in _labels(text):
        after = text[end:].strip()
        found += [after, after.split(" ")[0]]
    if (v := _reversed(text)) is not None:
        found.append(v)
    return list(dict.fromkeys(x for v in found for x in (v, v.strip(_EDGE)) if x))


def feature(name):
    return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "little")


def address_of(tokens):
    """The address head of a list of words: position-tagged words plus the length. Sorted, so equal addresses are equal tuples."""
    return tuple(sorted({feature(f"a:{i}:{w}") for i, w in enumerate(tokens)} | {feature(f"a:len:{len(tokens)}")}))


def content_of(tokens):
    return tuple(sorted({feature(f"c:{w}") for w in tokens}))


class LayerFull(ValueError):
    """Every slot is pinned: nothing can be evicted, and nothing is lost silently."""


@dataclass
class Slot:
    address: tuple
    content: tuple
    value: dict
    strength: float = 1.0
    tick: int = 0
    pinned: bool = False


@dataclass(eq=False)
class Assoc:
    capacity: int = 512
    clock: int = 0
    slots: dict = field(default_factory=dict)
    _index: dict = field(default_factory=dict, repr=False, compare=False)

    def effective(self, slot):
        return slot.strength * 0.5 ** ((self.clock - slot.tick) / HALF_LIFE)

    def read(self, address):
        """The id of the slot whose address equals this one, else None."""
        return self._index.get(tuple(address))

    def write(self, address, content, value, strength=1.0, pinned=False):
        """(id, surprise). An existing address is overwritten in place; a new one takes the lowest free slot; a full layer evicts the
        weakest unpinned slot, and with all pinned raises LayerFull."""
        address, content = tuple(sorted(set(address))), tuple(sorted(set(content)))
        if not address or len(address) > MAX_FEATURES or len(content) > MAX_FEATURES:
            raise ValueError("a layer key must have 1 to 256 features")
        if len(_dump(value)) > MAX_VALUE:
            raise ValueError("the value is too big for a slot")
        strength = min(max(float(strength), 0.0), MAX_STRENGTH)
        i = self._index.get(address)
        self.clock += 1
        if i is not None:
            s = self.slots[i]
            if s.value == value:
                s.strength, s.tick, s.pinned = min(self.effective(s) + 1.0, MAX_STRENGTH), self.clock, s.pinned or pinned
                self.decay(keep=i)
                return i, 0
            s.content, s.value, s.strength, s.tick, s.pinned = content, value, strength, self.clock, pinned
            self.decay(keep=i)
            return i, 1
        if len(self.slots) >= self.capacity:
            victims = [(self.effective(s), s.tick, j) for j, s in self.slots.items() if not s.pinned]
            if not victims:
                self.clock -= 1
                raise LayerFull(f"the layer is full: all {self.capacity} slots are pinned; forget one first")
            self.erase(min(victims)[2])
        i = next(j for j in range(self.capacity) if j not in self.slots)
        self.slots[i] = Slot(address, content, value, strength, self.clock, pinned)
        self._index[address] = i
        self.decay(keep=i)
        return i, 1

    def reinforce(self, i):
        self.clock += 1
        s = self.slots[i]
        s.strength, s.tick = min(self.effective(s) + 1.0, MAX_STRENGTH), self.clock

    def erase(self, i):
        s = self.slots.pop(i, None)
        if s is not None:
            self._index.pop(s.address, None)
        return s is not None

    def decay(self, keep=None):
        """Drop the unpinned slots that have faded under FLOOR (never the slot just written)."""
        for i in [i for i, s in self.slots.items() if i != keep and not s.pinned and self.effective(s) < FLOOR]:
            self.erase(i)

    def rank(self, content):
        """[(score, id)], best first: IDF-weighted overlap of the query's content features with each slot's. Ties go to the stronger,
        then the newer slot, then the lower id. Slots that share nothing with the query are not listed."""
        query = set(content)
        df = {}
        for s in self.slots.values():
            for f in s.content:
                df[f] = df.get(f, 0) + 1
        n = len(self.slots)
        rows = []
        for i, s in self.slots.items():
            score = sum(math.log(1 + n / df[f]) for f in s.content if f in query)
            if score > 0:
                rows.append((-round(score, 9), -self.effective(s), -s.tick, i))
        return [(-a, i) for a, _, _, i in sorted(rows)]

    # -------------------------------------------------------------- bytes
    def encode(self):
        out = [HEAD.pack(MAGIC, self.capacity, self.clock, len(self.slots))]
        for i, s in sorted(self.slots.items()):
            v = _dump(s.value)
            out.append(ROW.pack(i, s.tick, s.strength, int(s.pinned), len(s.address), len(s.content), len(v)))
            out.append(struct.pack(f"<{len(s.address) + len(s.content)}Q", *s.address, *s.content))
            out.append(v)
        return b"".join(out)

    @classmethod
    def decode(cls, b, valid=None):
        """The layer a payload holds. valid(value) -> bool says whether a slot's value has the shape the owner expects. Every
        malformed input (a count past the bytes, a NaN, a tick after the clock, a duplicate, invalid UTF-8, ...) is a LayerError."""
        try:
            return cls._decode(bytes(b), valid or (lambda v: True))
        except (struct.error, ValueError, RecursionError, OverflowError) as e:   # LayerError is a ValueError
            if isinstance(e, LayerError):
                raise
            raise LayerError(f"layer payload: {e}") from None

    @classmethod
    def _decode(cls, b, valid):
        if len(b) < HEAD.size or b[:4] != MAGIC:
            raise LayerError("layer payload: bad magic")
        _, capacity, clock, count = HEAD.unpack_from(b, 0)
        if not 1 <= capacity <= MAX_CAPACITY or count > capacity:
            raise LayerError("layer payload: bad capacity or count")
        if clock >= 1 << 53:
            raise LayerError("layer payload: clock out of range")
        a, o, last = cls(capacity, clock), HEAD.size, -1
        for _ in range(count):
            if o + ROW.size > len(b):
                raise LayerError("layer payload: slot out of bounds")
            i, tick, strength, pinned, na, nc, vl = ROW.unpack_from(b, o)
            o += ROW.size
            end = o + 8 * (na + nc) + vl
            if end > len(b) or not 1 <= na <= MAX_FEATURES or nc > MAX_FEATURES or vl > MAX_VALUE:
                raise LayerError("layer payload: slot out of bounds")
            if i <= last or i >= capacity or tick > clock or pinned > 1 or not (math.isfinite(strength) and 0 <= strength <= MAX_STRENGTH):
                raise LayerError("layer payload: bad slot header")
            feats = struct.unpack_from(f"<{na + nc}Q", b, o)
            o += 8 * (na + nc)
            address, content = feats[:na], feats[na:]
            if list(address) != sorted(set(address)) or list(content) != sorted(set(content)) or address in a._index:
                raise LayerError("layer payload: features not canonical, or a duplicate address")
            value = json.loads(b[o:o + vl].decode("utf-8"), parse_constant=_no_constant)
            o += vl
            if not valid(value):
                raise LayerError("layer payload: a value has the wrong shape")
            a.slots[i] = Slot(address, content, value, strength, tick, bool(pinned))
            a._index[address] = i
            last = i
        if o != len(b):
            raise LayerError("layer payload: trailing bytes")
        return a

    def __eq__(self, other):
        return isinstance(other, Assoc) and (self.capacity, self.clock, self.slots) == (other.capacity, other.clock, other.slots)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def _no_constant(name):
    raise ValueError(f"{name} in a value")


def order_by_relevance(query, texts):
    """The indexes of texts, those that share words with the query first (best first, the same IDF-weighted overlap as Assoc.rank), then
    the others in the order given. Used to clip a prompt block so that what is cut is the least relevant."""
    a = Assoc(max(len(texts), 1))
    for i, t in enumerate(texts):
        a.slots[i] = Slot((i,), content_of(content_words(t)), {})
    ranked = [i for _, i in a.rank(content_of(content_words(query)))]
    seen = set(ranked)
    return ranked + [i for i in range(len(texts)) if i not in seen]


class Purged(NamedTuple):
    found: list    # every text erased, in the layer and in any copy, once each, in the order found
    damaged: int   # undecodable slots and quarantined copies deleted


class LayerFile:
    """One layer file in a state dir. load() -> (Assoc, stored base_abi_hash | None, note), save(assoc), find(match, assoc),
    purge(assoc, match). Nothing is written until save() has something to write: an unused state dir gets no file."""

    def __init__(self, state: StateDir, name, layer_type, base_abi, capacity, valid=None, strings=lambda value: (),
                 summary="An associative layer.", capabilities: tuple[Capability, ...] = ()):
        self.state, self.name, self.type, self.abi, self.capacity, self.valid = state, name, layer_type, _norm_hash(base_abi), capacity, valid
        self.strings = strings   # value -> the strings in it that a forget reports as erased
        self.summary, self.capabilities = summary, capabilities   # the manifest's texts: constants of the layer's owner, never data
        self.path = os.path.join(state.path, name)
        self._rotated = False   # one rollback slot per session: a save after every line would fill the slots with the last few lines

    def load(self):
        def decode(layer: Layer):
            return Assoc.decode(layer.payload, self.valid), layer.base_abi_hash

        with self.state.lock:
            self._clear_tmp()
            (assoc, abi), note = load_or_recover(self.state, self.path, self.type, decode, lambda: (Assoc(self.capacity), None),
                                                 mode=MODE, restored="restored rollback slot", fresh="starting empty")
        return assoc, abi, note or ""

    def _body(self, assoc):
        payload = assoc.encode()
        if Assoc.decode(payload, self.valid) != assoc:   # what is written must read back as what we hold
            raise LayerError(f"{self.name} would not read back as written")
        return payload

    def _write(self, path, assoc, abi, reason, before_write=None):
        """manifest.commit() of this layer to `path`: the next manifest, the read-back check, an atomic write, mode 0600. None when
        nothing changed. The change is by the host, with a constant reason: a manifest is shown to anyone who lists the layers."""
        return commit(path, self.type, self._body(assoc), abi, Change("host", reason, self.summary, self.capabilities), mode=MODE,
                      before_write=before_write)

    def save(self, assoc):
        """Write the layer if it changed (True), after checking that the bytes decode to the same layer. The previous generation
        becomes rollback slot 1, once per session. An OSError (disk full) leaves the previous file valid and assoc untouched."""
        if not assoc.slots and not os.path.exists(self.path):
            return False
        with self.state.lock:
            done = self._write(self.path, assoc, self.abi, SAVED, None if self._rotated else lambda: self.state.rotate(self.path))
            self._rotated = self._rotated or done is not None
        return done is not None

    def _copies(self, match):
        """[(path, layer, Assoc, ids with match)] of every rollback slot and quarantined copy; (path, None, None, []) when undecodable."""
        out = []
        for path in self.state.slot_files(self.name) + self._quarantined():
            try:
                layer = decode_layer(Path(path).read_bytes(), self.type)
                old = Assoc.decode(layer.payload, self.valid)
            except (OSError, LayerError):
                out.append((path, None, None, []))
                continue
            out.append((path, layer, old, [i for i, s in old.slots.items() if match(s)]))
        return out

    def unreadable(self):
        """The names of the undecodable rollback slots and quarantined copies."""
        with self.state.lock:
            return [os.path.basename(path) for path, layer, _, _ in self._copies(lambda s: False) if layer is None]

    def find(self, match, assoc=None):
        """The strings of the slots with match(slot), in assoc (when given) and in every decodable copy, once each. Erases nothing."""
        with self.state.lock:
            hits = [s for s in (assoc.slots.values() if assoc else ()) if match(s)]
            hits += [old.slots[i] for _, _, old, ids in self._copies(match) for i in ids]
        return list(dict.fromkeys(t for s in hits for t in self.strings(s.value)))

    def purge(self, assoc, match):
        """Erase every slot with match(slot) from the file, the rollback slots and the quarantined copies (without a new rollback slot,
        which would copy the old text; each rewritten file gets the next manifest, "forgot something"), then from assoc. The files are written first and assoc changes last, so an OSError leaves
        assoc as it was (the fact is still found and a retry works). When something was found, every undecodable slot and quarantined
        copy is deleted too, and so are the layer's leftover temp files: nobody can prove what is in them. Found nothing: touches nothing."""
        with self.state.lock:
            gone = [i for i, s in assoc.slots.items() if match(s)]
            copies = self._copies(match)
            found = self.find(match, assoc)
            if not (gone or any(ids for _, _, _, ids in copies)):
                return Purged([], 0)
            if os.path.exists(self.path):
                rest = Assoc(assoc.capacity, assoc.clock, {i: s for i, s in assoc.slots.items() if i not in gone})
                self._write(self.path, rest, self.abi, FORGOT)
            for path, layer, old, ids in copies:
                if ids:   # a copy with no or a damaged manifest is still a copy: it is purged and gets a manifest
                    for i in ids:
                        old.erase(i)
                    self._write(path, old, layer.base_abi_hash, FORGOT)
            damaged = [path for path, layer, _, _ in copies if layer is None]
            for path in damaged:
                with suppress(FileNotFoundError):
                    os.unlink(path)
            self._clear_tmp()
            for i in gone:
                assoc.erase(i)
        return Purged(found, len(damaged))

    def _quarantined(self):
        d = self.state.path
        return [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.startswith(self.name + ".corrupt-")]

    def _clear_tmp(self):
        """Delete the layer's leftover temp files (atomic_write's `<file>.tmp.*`, in the state dir and in slots/) of a write that was killed."""
        for d in (self.state.path, self.state.slots):
            for f in os.listdir(d):
                if f.startswith(self.name + ".") and ".tmp." in f:
                    with suppress(FileNotFoundError):
                        os.unlink(os.path.join(d, f))
