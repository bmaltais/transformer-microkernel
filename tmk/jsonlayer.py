"""One JSON document in a TMK2 file (trace.tmk, evo.tmk): the container of tmk/layers.py with a canonical JSON payload.

Mode 0600, written atomically (temp + fsync + rename), bounds-checked on load, strict decode: invalid UTF-8, NaN or Infinity, a duplicate key,
nesting that is too deep, a document `valid(doc)` refuses, or a payload that is not the canonical encoding of its document, are all a
damaged file. save() writes nothing when the bytes on disk are already the document.

slots=True (evo.tmk): a rollback slot once per session, and a damaged file is quarantined and the newest valid slot comes back
(userfs.load_or_recover). slots=False (trace.tmk): no copy of the file exists anywhere, ever, so one forget has one file to clean:
a damaged file is deleted, and so is any rollback slot or quarantined copy of the name left by something else.

The file is written by manifest.commit() only (Issue #15): it says what it is and offers (a summary and one capability per thing it offers,
constant texts of its owner, never a line, a fact or a path of the user) and how often it changed. A file written before manifests loads
as it is and gets its manifest at its next save."""

from __future__ import annotations

import json
import os
from contextlib import suppress

from .layers import LayerError, _norm_hash, read_layer
from .manifest import Change, commit
from .userfs import StateDir, load_or_recover

MODE = 0o600
MAX_BYTES = 4 << 20
MAX_DEPTH = 32


def _dump(doc):
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def _no_constant(name):
    raise ValueError(f"{name} in a document")


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def _depth(doc):
    """How deeply the lists and objects nest (a scalar is 0). Walks with a stack: a hostile file must not cost the recursion limit."""
    deepest, stack = 0, [(doc, 0)]
    while stack:
        v, d = stack.pop()
        if isinstance(v, (dict, list)):
            deepest = max(deepest, d + 1)
            if deepest > MAX_DEPTH:
                break
            stack.extend((x, d + 1) for x in (v.values() if isinstance(v, dict) else v))
    return deepest


SAVED = "saved a change"      # the one reason of its manifest: what changed is never said


class JsonLayer:
    """`summary` and `capabilities` are what the manifest says: capabilities is a tuple, or a function of the document for a layer whose
    offer follows its content (evo.tmk: one command per installed evolution)."""

    def __init__(self, state: StateDir, name, layer_type, base_abi, valid, empty, summary, capabilities, slots=True):
        self.state, self.name, self.type, self.abi = state, name, layer_type, _norm_hash(base_abi)
        self.valid, self.empty, self.slots = valid, empty, slots
        self.summary, self.capabilities = summary, capabilities
        self.path = os.path.join(state.path, name)
        self._rotated = False   # one rollback slot per session: a save after every line would fill the slots with the last few lines

    def _decode(self, payload):
        """The document a payload holds; LayerError for anything else."""
        try:
            if len(payload) > MAX_BYTES:
                raise ValueError("document too big")
            doc = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
            if _depth(doc) > MAX_DEPTH or not self.valid(doc):
                raise ValueError("a value has the wrong shape")
            if _dump(doc) != payload:
                raise ValueError("not the canonical encoding")
        except (ValueError, RecursionError, TypeError, KeyError, AttributeError) as e:   # UnicodeDecodeError is a ValueError
            raise LayerError(f"{self.name}: {e}") from None
        return doc

    def load(self):
        """(doc, note): the document, or empty() when there is no usable file. note says what happened to a damaged one, else ""."""
        with self.state.lock:
            self._clear_tmp()
            if self.slots:
                doc, note = load_or_recover(self.state, self.path, self.type, lambda layer: self._decode(layer.payload), self.empty,
                                            mode=MODE, restored="restored rollback slot", fresh="starting empty")
                return doc, note or ""
            note = self._clear_copies()
            if not os.path.exists(self.path):
                return self.empty(), note
            try:
                return self._decode(read_layer(self.path, self.type).payload), note
            except LayerError as e:
                with suppress(FileNotFoundError):
                    os.unlink(self.path)
                return self.empty(), "; ".join(filter(None, [note, f"{self.name} rejected ({e}); deleted, starting empty"]))

    def save(self, doc):
        """Write the document if the file differs (True). The bytes are decoded again first and must give the same document. An
        OSError (disk full) leaves the previous file valid. With slots, the previous generation becomes rollback slot 1, once per session."""
        try:
            payload = _dump(doc)
        except (TypeError, ValueError) as e:
            raise LayerError(f"{self.name}: {e}") from None
        if self._decode(payload) != doc:
            raise LayerError(f"{self.name} would not read back as written")
        caps = self.capabilities(doc) if callable(self.capabilities) else self.capabilities
        with self.state.lock:
            if not os.path.exists(self.path) and doc == self.empty():
                return False
            written = commit(self.path, self.type, payload, self.abi, Change("host", SAVED, self.summary, caps), names=[c.name for c in caps],
                             before_write=self._rotate, mode=MODE) is not None
            self._rotated = self._rotated or written
        return written

    def _rotate(self):
        """The file as it is becomes rollback slot 1: once per session (a save after every line would fill the slots with the last few lines)."""
        if self.slots and not self._rotated and os.path.exists(self.path):
            self.state.rotate(self.path)

    def _quarantined(self):
        return [os.path.join(self.state.path, f) for f in sorted(os.listdir(self.state.path)) if f.startswith(self.name + ".corrupt-")]

    def _clear_copies(self):
        """slots=False: delete every rollback slot and quarantined copy of the name. A note when there was one."""
        found = [*self.state.slot_files(self.name), *self._quarantined()]
        for path in found:
            with suppress(FileNotFoundError):
                os.unlink(path)
        return f"{self.name}: deleted {len(found)} stray cop{'y' if len(found) == 1 else 'ies'}" if found else ""

    def _clear_tmp(self):
        """Delete the leftover temp files (`<file>.tmp.*`, in the state dir and in slots/) of a write that was killed."""
        for d in (self.state.path, self.state.slots):
            for f in os.listdir(d):
                if f.startswith(self.name + ".") and ".tmp." in f:
                    with suppress(FileNotFoundError):
                        os.unlink(os.path.join(d, f))

