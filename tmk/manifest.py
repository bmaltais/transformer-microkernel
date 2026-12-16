"""The manifest every TMK2 layer carries (Issue #15): what the layer does, what it offers and what changed, next to the data it
describes. The fact /sys/layers.json (the app `layers`) and `explain <layer>` (tmk/introspect.py) read it without a brain.

A manifest is JSON in the layer file (tmk/layers.py, FLAG_MANIFEST):
  summary       one or two plain sentences
  capabilities  [{"kind", "name", "example", "about"}]: the commands, rules, limits ... the layer offers, each with a usage example
  generation    1, then +1 for every write that changes the layer
  changelog     the last CHANGELOG_MAX changes, newest first: {"generation", "updated_at", "proposed_by", "reason"}
  body          digest of the body it describes

commit() is the one way to write a layer of a state dir, and the gate against drift. The caller hands over the new body and a Change
(who, why, and the new capabilities when they change); commit() makes the next manifest and check() refuses the write when the
manifest does not describe exactly that body, skips a generation, rewrites older history, has no reason or author, or does not
list exactly the `names` the layer really holds. A refused write changes nothing on disk."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import time
from dataclasses import asdict, dataclass

from .layers import (
    FLAG_READ_ONLY,
    MAX_MANIFEST,
    LayerError,
    _norm_hash,
    atomic_write,
    decode_layer,
    encode_layer,
    read_layer,
)

KINDS = ("command", "hotkey", "reflex", "panel", "rule", "limit", "peer", "store")
CHANGELOG_MAX, CAPABILITIES_MAX = 12, 512
SUMMARY_MAX, TEXT_MAX, NAME_MAX = 240, 200, 64


class ManifestError(LayerError):
    """The manifest is malformed, or does not describe the layer it would be written with."""


def _text(what, value, limit, empty=False):
    """One line of printable text (control bytes are protocol between engine and host, and a manifest is printed)."""
    if not isinstance(value, str) or len(value) > limit or not value.isprintable() or not (empty or value.strip()):
        raise ManifestError(f"manifest: {what} must be one printable line of {'0' if empty else '1'} to {limit} characters")
    return value


def _number(what, value):
    if type(value) is not int or not 1 <= value < 1 << 53:
        raise ManifestError(f"manifest: {what} must be a positive whole number")
    return value


@dataclass(frozen=True)
class Capability:
    kind: str       # one of KINDS
    name: str
    example: str    # how to use it, as the user would type it
    about: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ManifestError(f"manifest: capability kind must be one of {', '.join(KINDS)}")
        _text("a capability's name", self.name, NAME_MAX)
        _text(f"the usage example of {self.name}", self.example, TEXT_MAX)
        _text(f"the description of {self.name}", self.about, TEXT_MAX, empty=True)


@dataclass(frozen=True)
class Entry:
    generation: int
    updated_at: str
    proposed_by: str
    reason: str

    def __post_init__(self):
        _number("a changelog generation", self.generation)
        for what in ("updated_at", "proposed_by"):
            _text(what, getattr(self, what), NAME_MAX)
        _text("reason", self.reason, TEXT_MAX)


@dataclass(frozen=True)
class Manifest:
    summary: str
    capabilities: tuple[Capability, ...]
    generation: int
    changelog: tuple[Entry, ...]
    body: str       # body_digest() of the body

    def __post_init__(self):
        _text("summary", self.summary, SUMMARY_MAX)
        _number("generation", self.generation)
        _text("body", self.body, 32)
        keys = [(c.kind, c.name) for c in self.capabilities]
        if len(keys) > CAPABILITIES_MAX or len(set(keys)) != len(keys):
            raise ManifestError(f"manifest: at most {CAPABILITIES_MAX} capabilities, each named once")
        gens = [e.generation for e in self.changelog]
        if not 1 <= len(gens) <= CHANGELOG_MAX or gens[0] != self.generation or any(a <= b for a, b in itertools.pairwise(gens)):
            raise ManifestError("manifest: the changelog must start at this generation and go back in time")

    def encode(self) -> bytes:
        out = json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
        if len(out) > MAX_MANIFEST:
            raise ManifestError(f"manifest: {len(out)} bytes; at most {MAX_MANIFEST}")
        return out

    @classmethod
    def decode(cls, data: bytes) -> Manifest:
        """Strict: a missing, extra or odd field is a ManifestError (a LayerError), never another exception."""
        try:
            d = json.loads(bytes(data).decode())
            d["capabilities"] = tuple(Capability(**c) for c in d["capabilities"])
            d["changelog"] = tuple(Entry(**e) for e in d["changelog"])
            return cls(**d)
        except ManifestError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
            raise ManifestError(f"manifest: {e}") from None


@dataclass(frozen=True)
class Change:
    """Who changes a layer and why. summary and capabilities None keep what the layer says now."""
    by: str                 # "user", "host", "brain:<name>"
    reason: str
    summary: str | None = None
    capabilities: tuple[Capability, ...] | None = None
    merge: bool = True      # a same author and reason as the newest entry takes its place; False for a layer that undoes one change at a time


def body_digest(body: bytes) -> str:
    return hashlib.blake2b(body, digest_size=16).hexdigest()


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def advance(old: Manifest | None, body: bytes, change: Change) -> Manifest:
    """The next manifest. A change by the same author for the same reason as the last one takes its place in the changelog (a save
    after every line must not push the other entries out), unless `change.merge` is False."""
    gen = old.generation + 1 if old else 1
    log = old.changelog if old else ()
    if change.merge and log and (log[0].proposed_by, log[0].reason) == (change.by, change.reason):
        log = log[1:]
    summary = change.summary if change.summary is not None else old.summary if old else ""
    caps = change.capabilities if change.capabilities is not None else old.capabilities if old else ()
    return Manifest(summary, tuple(caps), gen, (Entry(gen, now(), change.by, change.reason), *log)[:CHANGELOG_MAX], body_digest(body))


def check(old: Manifest | None, new: Manifest, body: bytes, names=None):
    """The gate: raises ManifestError when `new` is not the honest successor of `old` for this body. names: what the layer really
    holds (its tools, its rules); the capabilities must name exactly these."""
    if new.body != body_digest(body):
        raise ManifestError("the manifest does not describe this layer's content: update it with the change")
    if new.generation != (old.generation + 1 if old else 1):
        raise ManifestError(f"the manifest's generation is {new.generation}; the next one is {old.generation + 1 if old else 1}")
    kept, before = new.changelog[1:], old.changelog if old else ()
    if kept != before[:len(kept)] or len(new.changelog) < min(len(before) + 1, CHANGELOG_MAX):
        head = new.changelog[0]
        same = before and (before[0].proposed_by, before[0].reason) == (head.proposed_by, head.reason)
        if not same or kept != before[1:]:
            raise ManifestError("the manifest rewrites the layer's change history")
    if names is not None:
        told, real = {c.name for c in new.capabilities}, set(names)
        if told != real:
            raise ManifestError("the manifest is out of date: " + "; ".join(
                f"{what} {', '.join(sorted(some))}" for what, some in (("it does not describe", real - told), ("it describes the missing", told - real))
                if some))


def commit(path, layer_type, body: bytes, base_abi_hash, change: Change, names=None, before_write=None, mode=None, before_replace=None) -> Manifest | None:
    """Write a layer of a state dir with its next manifest, atomically. None when nothing changed (no write). before_write() runs
    after the checks and before the file is replaced (the rollback slot). before_replace() runs later: when the new bytes are safe in a temp file (a
    full disk fails before it), just before the rename. LayerError: refused, the file is as it was."""
    old = None
    if os.path.exists(path):
        try:
            old = read_layer(path, layer_type)
        except LayerError:
            old = None      # damaged: the owner of the layer has reported and set it aside already
    prev = None
    if old and old.manifest:
        try:
            prev = Manifest.decode(old.manifest)
        except ManifestError:
            prev = None
    if old and old.flags & FLAG_READ_ONLY:
        raise LayerError(f"{os.path.basename(path)} is read-only")
    base_abi_hash = _norm_hash(base_abi_hash)   # a hex text is as good as the bytes, as for encode_layer (bytes(str) raised TypeError)
    new = advance(prev, body, change)
    same = prev and old.payload == body and (new.summary, new.capabilities) == (prev.summary, prev.capabilities)
    check(prev, new, body, names)
    if same and old.base_abi_hash == base_abi_hash:
        return None
    data = encode_layer(layer_type, body, base_abi_hash, manifest=new.encode())
    back = decode_layer(data, layer_type)
    if back.payload != body or Manifest.decode(back.manifest) != new:
        raise LayerError(f"{os.path.basename(path)} would not read back as written")
    if before_write:
        before_write()
    atomic_write(path, data, mode, before_replace)
    return new


def describe(layer) -> Manifest | None:
    """The manifest of a decoded layer or head, None when it has none or a damaged one."""
    try:
        return Manifest.decode(layer.manifest) if layer.manifest else None
    except ManifestError:
        return None
