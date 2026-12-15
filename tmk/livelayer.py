"""What ui.tmk (tmk/uilayer.py) and style.tmk (tmk/style.py) share: one JSON document in a TMK2 PACK layer that the user or a brain changes while
the system runs, and that a bad change can never leave unusable.

A change is one call, `change(edit, by, reason)`, under one lock: pick up an outside edit of the file first, edit a copy of the document,
validate the whole copy (and, for a layer that needs it, what changed: `_check_change`), write it through JsonLayer (a rollback slot per
change, written by manifest.commit(), read back from disk). Any failure leaves the previous file byte for byte and gives the caller one plain
sentence (`Error`). `undo()` takes the newest valid slot back as a change of its own, so two undos go back two changes (the first change of a new file goes back to the empty document). A damaged file is
quarantined and the newest valid slot, else the defaults, take its place, with a `note` that says so. `poll()` (a stat) reloads a file that
another process changed. `generation` counts the documents this process has served: a consumer that remembers it knows when to look again.

A document is `{"subtype": ..., "version": 1, ...}`; the layer itself holds no weights, so a different base_abi_hash does not matter and the
state dir can be copied to another path."""

from __future__ import annotations

import copy
import math
import os
import re
import threading

from .jsonlayer import MAX_DEPTH, JsonLayer, _depth, same_json
from .layers import LayerError, LayerType, read_head
from .manifest import TEXT_MAX, describe

VERSION = 1
BY = re.compile(r"user|host|brain:[A-Za-z0-9_.-]{1,40}")


class LiveError(ValueError):
    """A change that was refused or could not be saved: one plain sentence, and the layer is as it was."""


def one_line(text, limit=TEXT_MAX):
    """Printable text on one line of at most `limit` characters (what a changelog or a capability may hold)."""
    out = "".join(c if c.isprintable() else " " for c in " ".join(str(text).split()))
    return out[:limit].rstrip()


def merge(base, patch):
    """`base` with `patch` laid over it: sections merge key by key, None removes a key, anything else replaces; a section left empty goes."""
    if not isinstance(patch, dict):
        raise ValueError("a change must be an object of settings")  # noqa: TRY004 - a ValueError is the sentence for the user
    if _depth(patch) > MAX_DEPTH:
        raise ValueError("the change nests too deeply")
    out = dict(base)
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict):
            sub = merge(out[k] if isinstance(out.get(k), dict) else {}, v)
            if sub:
                out[k] = sub
            else:
                out.pop(k, None)
        else:
            out[k] = v
    return out


def _undone(changelog):
    """The reason of the change an undo takes back: the newest entry that no later undo has taken back already (each "undid: ..." entry cancels the
    change before it). The changelog is cut short (CHANGELOG_MAX), so when every change in it has been cancelled, the last one seen is it; None
    when there is no change in the changelog."""
    skip, last = 0, None
    for e in changelog:
        if e.reason.startswith("undid: "):
            skip += 1
        elif skip:
            skip, last = skip - 1, e.reason
        else:
            return e.reason
    return last


# ---- the checks the documents use: each raises ValueError with one sentence ---------------------------------------------------
def plain(what, v, limit, multi=True):
    """`v` is non-blank printable text of at most `limit` characters (new lines and tabs only when `multi`)."""
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"{what} must be text")
    if len(v) > limit:
        raise ValueError(f"{what} must be at most {limit} characters, not {len(v)}: shorten it, it is not cut")
    if any(c not in ("\n\t" if multi else "") and not c.isprintable() for c in v):
        raise ValueError(f"{what} must be plain text{'' if multi else ' on one line'}")
    return v


def front(text, what="skill.md"):
    """(the front matter's keys, the rest) of a file that begins with `---`, lines of `key: value`, `---`; ValueError when it has no front matter."""
    head, sep, rest = text.partition("\n---\n") if text.startswith("---\n") else ("", "", "")
    if not sep:
        raise ValueError(f"{what} must begin with a front matter between --- lines")
    keys = {}
    for line in head[4:].split("\n"):
        k, colon, v = line.partition(":")
        if not colon or k.strip() in keys:
            raise ValueError("the front matter is lines of key: value")
        keys[k.strip()] = v.strip()
    return keys, rest.strip("\n")


def edited(old, edits, what):
    """The text `old` with each [old, new] of `edits` applied in order, the old text found exactly once at that point; ValueError names the edit that was not."""
    for n, edit in enumerate(edits, 1):
        if not (isinstance(edit, list) and len(edit) == 2 and all(isinstance(t, str) for t in edit) and edit[0]):
            raise ValueError(f'set {what}: edit {n} is ["old text", "new text"]')
        found = old.count(edit[0])
        if found != 1:
            raise ValueError(f"set {what}: edit {n} ({edit[0][:40]!r}) was {'not found' if not found else f'found {found} times'}; the old text must be in the {what} exactly once")
        old = old.replace(edit[0], edit[1], 1)
    return old


def keys_in(what, value, allowed):
    """`value` is an object whose keys are all in `allowed`."""
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")  # noqa: TRY004 - a ValueError is the sentence for the user
    if extra := sorted(map(str, set(value) - set(allowed))):
        raise ValueError(f"{what} has no setting called {extra[0]}; it has {', '.join(sorted(allowed))}")
    return value


def whole(what, v, lo, hi):
    if type(v) is not int or not lo <= v <= hi:
        raise ValueError(f"{what} must be a whole number from {lo} to {hi}")
    return v


def real(what, v, lo, hi):
    if type(v) not in (int, float) or (type(v) is float and not math.isfinite(v)) or not lo <= v <= hi:
        raise ValueError(f"{what} must be a number from {lo:g} to {hi:g}")
    return v


def word(what, v, words):
    if not isinstance(v, str) or v not in words:
        raise ValueError(f"{what} must be one of {', '.join(words)}")
    return v


class LiveLayer:
    """`body` is what an empty document holds besides subtype and version; `check(doc)` raises ValueError for a document that is not valid
    (the whole document, as read from disk or about to be written); `capabilities(doc)` is what the manifest offers."""
    Error = LiveError

    def __init__(self, state, base_abi, name, subtype, body, check, summary, capabilities):
        self.name, self._subtype, self._check_doc = name, subtype, check
        self._empty = lambda: {"subtype": subtype, "version": VERSION, **copy.deepcopy(body)}
        self._file = JsonLayer(state, name, LayerType.PACK, base_abi, self._valid, self._empty, summary, capabilities, per_change=True)
        self._lock = threading.RLock()
        self.generation = 0
        self._load_note = self._problems = ""
        self._doc = self._stamp = None
        self._open()

    def _valid(self, doc):
        if not isinstance(doc, dict) or doc.get("subtype") != self._subtype or doc.get("version") != VERSION:
            raise ValueError(f"not a {self._subtype} document of version {VERSION}")
        self._check_doc(doc)
        return True

    # ---- reading ---------------------------------------------------------------------------------------------------------------
    @property
    def doc(self):
        with self._lock:
            return copy.deepcopy(self._doc)

    @property
    def note(self):
        """What the user should know after a damaged file was set aside or an entry was not offered, else ""."""
        with self._lock:
            return "; ".join(filter(None, (self._load_note, self._problems)))

    def _stat(self):
        try:
            st = os.stat(self._file.path)
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size, st.st_ino

    def _open(self):
        """Read the file (a damaged one is set aside and the newest valid slot comes back). Callers hold the lock."""
        self._doc, self._load_note = self._file.load()
        self._stamp = self._stat()
        self.generation += 1
        self._reindex()

    def _reindex(self):
        """Rebuild what is derived from the document (and `_problems`): after every load and every change."""

    def poll(self):
        """True when the file was changed by someone else and has been read again."""
        with self._lock:
            if self._stat() == self._stamp:
                return False
            before, note = self._doc, self.note
            self._open()
            return not same_json(self._doc, before) or self.note != note

    # ---- changing --------------------------------------------------------------------------------------------------------------
    def change(self, edit, by, reason, proven=False):
        """edit(doc) changes a copy of the document. True when something changed. Error (and nothing written) when the result is not valid,
        its trial fails or the file cannot be written. `proven`: what the edit puts in was kept by this layer before (a rollback slot), so it is
        validated again but not tried again."""
        self._by(by)
        reason = one_line(reason) or "changed"
        with self._lock:
            self.poll()
            old, new = self._doc, copy.deepcopy(self._doc)
            try:
                edit(new)
                self._check_doc(new)
                self._check_change(old, new, proven)
            except self.Error:
                raise
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, ArithmeticError) as e:
                raise self.Error(str(e) if isinstance(e, ValueError) else f"the change is not valid ({type(e).__name__})") from None
            if same_json(new, old):
                return False
            try:
                self._file.save(new, by, reason)
            except (LayerError, OSError) as e:
                raise self.Error(f"{self.name} was not changed: it could not be written ({getattr(e, 'strerror', None) or e})") from None
            self._after(new)
            return True

    def _by(self, by):
        if not isinstance(by, str) or not BY.fullmatch(by):
            raise self.Error("a change is made by user, host or brain:NAME")

    def _check_change(self, old, new, proven=False):
        """What a change must also pass besides a valid document (the trial of a changed app, unless `proven`). ValueError or Error refuses it."""

    def _after(self, doc):
        self._doc, self._stamp, self._load_note = doc, self._stat(), ""
        self.generation += 1
        self._reindex()

    def undo(self, by):
        """The layer goes back one change. The sentence that says what was undone. Error when there is nothing to go back to."""
        self._by(by)
        with self._lock:
            self.poll()
            head = self._head()
            m = describe(head) if head is not None else None
            said = one_line("undid: " + reason) if m and (reason := _undone(m.changelog)) else "undid the last change"
            try:
                doc = self._file.undo(by, said)
            except (LayerError, OSError) as e:      # the stamp stays: a file that was put back differently is read again by the next poll, not taken for ours
                raise self.Error(f"{self.name} was not changed: it could not be written ({getattr(e, 'strerror', None) or e})") from None
            if doc is None:
                raise self.Error(f"there is nothing to undo in {self.name}")
            self._after(doc)
            return said

    def _head(self):
        try:
            return read_head(self._file.path)
        except (LayerError, OSError):
            return None
