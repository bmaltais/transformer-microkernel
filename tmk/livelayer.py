"""What ui.tmk (tmk/uilayer.py) and style.tmk (tmk/style.py) share: one JSON document in a TMK2 PACK layer that the user or a brain changes while
the system runs, and that a bad change can never leave unusable.

A change is one call, `change(edit, by, reason)`, under one lock: pick up an outside edit of the file first, edit a copy of the document,
validate the whole copy (and, for a layer that needs it, what changed: `_check_change`), record it ahead in history.tmk (tmk/history.py, #85), write
it through JsonLayer (written by manifest.commit(), read back from disk), then settle the record. Any failure leaves the previous file byte for byte
and gives the caller one plain sentence (`Error`); a kill leaves the old or the new document, and the next load of the history settles which.
`undo()` takes back the newest change of this layer that is not taken back, through the same history as `:undo` (`take_back`), as a change of
the layer's own, so two undos go back two changes. A damaged file is quarantined and the newest valid slot, else the defaults, take its place, with a `note` that says so. `poll()` (a stat) reloads a file that
another process changed. `generation` counts the documents this process has served: a consumer that remembers it knows when to look again.

A document is `{"subtype": ..., "version": 1, ...}`; the layer itself holds no weights, so a different base_abi_hash does not matter and the
state dir can be copied to another path."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import os
import re
import threading

from . import history as H
from .jsonlayer import MAX_DEPTH, JsonLayer, _depth, _dump, same_json
from .layers import LayerError, LayerType, atomic_write
from .manifest import TEXT_MAX
from .requests import BRAIN

VERSION = 1
SEEN, SEEN_KEEP = "shipped-seen", 8      # in the state dir: {layer: {name: [digest, ...]}}, the shipped versions this world was offered (at most SEEN_KEEP each), so a copy of one is known for a copy
BY = re.compile(rf"user|host|brain:{BRAIN.pattern}")


class LiveError(ValueError):
    """A change that was refused or could not be saved: one plain sentence, and the layer is as it was."""


def one_line(text, limit=TEXT_MAX):
    """Printable text on one line of at most `limit` characters (what a changelog or a capability may hold)."""
    out = "".join(c if c.isprintable() else " " for c in " ".join(str(text).split()))
    return out[:limit].rstrip()


def digest(value):
    """A short digest of the content of a shipped item or of the person's copy of it."""
    return hashlib.sha256(_dump(value)).hexdigest()[:16]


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


def front(text, what="skill.md", keys="name and when"):
    """(the front matter's keys, the rest) of a file that begins with `---`, lines of `key: value`, `---`; ValueError when it has no front matter (the sentence says what it is: a write is
    checked as a whole file, so a first line `---` alone is refused with it)."""
    head, sep, rest = text.partition("\n---\n") if text.startswith("---\n") else ("", "", "")
    if not sep:
        raise ValueError(f"{what} must begin with a front matter: a --- line, the {keys} lines (key: value), a --- line, then the text; write the whole file in one line or one persist action")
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


def shipped_in(root, parse):
    """{name: parse(name, files)} for each folder under `root` (`files`: {path under the folder: text}). One that does not check is not offered: a shipped entry that is damaged is a bug a test finds."""
    out = {}
    for name in sorted(os.listdir(root)) if os.path.isdir(root) else ():
        files, top = {}, os.path.join(root, name)
        try:
            for here, _, names in sorted(os.walk(top)):
                for f in sorted(names):
                    with open(os.path.join(here, f), encoding="utf-8") as fh:
                        files[os.path.relpath(os.path.join(here, f), top).replace(os.sep, "/")] = fh.read(1 << 20)
            out[name] = parse(name, files)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return out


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
        self._file = JsonLayer(state, name, LayerType.PACK, base_abi, self._valid, self._empty, summary, capabilities, checked=True)
        self._lock = threading.RLock()
        self.generation = 0
        self._load_note = self._problems = ""
        self._doc = self._stamp = None
        self._open()
        H.attach(state, name, self)

    def journal(self):
        """The history of this state dir (tmk/history.py): every change of this layer is in it."""
        return H.of(self._file.state, self._file.abi)

    def _payload(self):
        """The payload of the file now: None when there is none (or it cannot be read: the change then starts from no file)."""
        p = H.read_payload(self._file.state, self.name)
        return p or None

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
        if "rejected" in self._load_note:
            self._last_good()
        if os.path.exists(os.path.join(self._file.state.path, H.NAME)):
            h = H.of(self._file.state, self._file.abi)
            with h.lock:
                if h._doc["pending"]:
                    h.settle_layer()      # a layer change left pending while its file could not be read is settled now
        self._stamp = self._stat()
        self.generation += 1
        self._reindex()

    def _last_good(self):
        """The file was damaged: the layer as history.tmk keeps it after its newest change comes back (#85), when that is valid and not what came back
        from a rollback slot already. Callers hold the lock."""
        h = H.of(self._file.state, self._file.abi)
        text = h.last_good(self.name)
        try:
            doc = json.loads(text) if text is not None else None
            if doc is None or same_json(doc, self._doc):
                return
            self._valid(doc)
            self._file.save(doc, "host", "came back from history.tmk after the file was damaged")
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, LayerError, OSError):
            return
        self._doc = doc
        self._load_note += f"; the last good version came back from {H.NAME}"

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
    def change(self, edit, by, reason, proven=False, dry=False, unrecorded=False):
        """edit(doc) changes a copy of the document. True when something changed. Error (and nothing written) when the result is not valid,
        its trial fails or the file cannot be written. `proven`: what the edit puts in was kept by this layer before (a rollback slot), so it is
        validated again but not tried again. `dry`: only the checks, nothing is written (a line that changes several layers checks them all first). `unrecorded`: the change is not
        in the list that `:undo` goes back through (the host's own housekeeping at a start: `follow_shipped`)."""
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
            if dry or same_json(new, old):
                return False
            self._write(new, by, reason, unrecorded)
            self._after(new)
            return True

    def _write(self, doc, by, reason, unrecorded=False):
        """Record the change ahead in the history, write the file, settle the record. Error and nothing changed when one of them cannot be written."""
        before, after = self._payload(), _dump(doc)
        if H.layer_digest(before) == H.layer_digest(after) or before is None and same_json(doc, self._empty()):
            return
        h = self.journal()
        n, why = h.begin_layer(self.name, by, reason, before, after)
        if n is None:
            raise self.Error(f"{self.name} was not changed: the record of the change could not be written to {H.NAME} ({why})")
        self._commit(h, doc, by, reason)
        if unrecorded:
            h.forget(n)

    def _commit(self, h, doc, by, reason):
        try:
            self._file.save(doc, by, reason)
        except (LayerError, OSError) as e:
            h.finish(False)
            raise self.Error(f"{self.name} was not changed: it could not be written ({getattr(e, 'strerror', None) or e})") from None
        except BaseException:
            h.finish(False)
            raise
        h.finish(True)      # (an error writing it: the next load of the history settles the change against the file)

    # ---- following what ships ----------------------------------------------------------------------------------------------------
    def _forms(self):
        """(the digest of each shipped item by name, the digest of each of the person's own entries by name; web text's are left out: they are not copies). A layer with shipped items overrides it."""
        return {}, {}

    def _follow(self, doc, names):
        """Edit `doc` so that the own entries `names` (copies of a shipped version) no longer mask the shipped item; the names that changed."""
        return []

    def _book(self):
        """(the file of the shipped versions this world was offered, as a dict, and this layer's part of it: {name: [digest, ...]}); a file that is not that is as none."""
        try:
            with open(os.path.join(self._file.state.path, SEEN), encoding="utf-8") as f:
                book = json.load(f)
        except (OSError, ValueError):
            book = {}
        book = book if isinstance(book, dict) else {}
        mine = book.get(self._subtype)
        mine = book[self._subtype] = {n: v for n, v in mine.items() if isinstance(v, list)} if isinstance(mine, dict) else {}
        return book, mine

    def _drop_copies(self, shipped, own, mine):
        """(the own entries that are copies of a shipped version, those of them that changed). Error when the change is refused. Nothing is said or recorded."""
        copies = sorted(n for n, d in own.items() if n in shipped and (d == shipped[n] or d in mine.get(n, ())))
        done = []
        if copies:
            self.change(lambda doc: done.extend(self._follow(doc, copies)), "host", f"follows the shipped {', '.join(copies)}", proven=True, unrecorded=True)
        return copies, done

    def follow_shipped(self):
        """At a start: an own entry that is a copy of the shipped item, of the version now or of one this world was offered (`SEEN`), carries no one's intent, so it stops masking the
        shipped item and the world follows its upgrades (by host, not in `:undo`'s list; an undo that brings a copy back drops it again). An own entry that differs from every such version
        is the person's: it stays, and one line says the shipped one differs (it may be newer), once for each shipped version. The sentences to say."""
        book, mine = self._book()
        shipped, own = self._forms()
        try:
            copies, done = self._drop_copies(shipped, own, mine)
        except self.Error as e:
            return [f"{self._subtype}: could not follow the shipped version: {e}"]
        notes = [f"{self._subtype}: {', '.join(done)} was a copy of a shipped one and follows the shipped version now"] * bool(done)
        if differ := sorted(n for n in own if n in shipped and n not in copies and shipped[n] not in mine.get(n, ())):
            notes.append(f"{self._subtype}: {', '.join(differ)} of your own differs from the shipped one, which may be newer; yours stays (rm -r {self._home}/NAME takes the shipped one)")
        mine.update({n: [*(x for x in mine.get(n, ()) if x != d), d][-SEEN_KEEP:] for n, d in shipped.items()})
        with contextlib.suppress(OSError):      # (the next start tries again)
            atomic_write(os.path.join(self._file.state.path, SEEN), json.dumps(book, sort_keys=True).encode(), 0o600)
        return notes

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
        """The layer goes back one change: the newest change of it in the history that is not taken back. The sentence that says what was undone.
        Error when there is nothing to go back to."""
        self._by(by)
        with self._lock:
            self.poll()
            steps, _ = self.journal().plan(layers={self.name})
            if not steps:
                raise self.Error(f"there is nothing to undo in {self.name}")
            return self.take_back(steps[0], by)

    def take_back(self, c, by):
        """Take back change `c` of the history (a change of this layer, and every later one of it that is not taken back): the document of before it
        comes back, as a change of its own. The sentence that says what. Error (and nothing changed) when it cannot be."""
        self._by(by)
        with self._lock:
            self.poll()
            h = self.journal()
            ok, payload = h.kept(c)
            if not ok:
                raise self.Error(f"change {c['n']} of {self.name} cannot be taken back: the layer as it was is not kept any more")
            try:
                doc = self._empty() if payload is None else json.loads(payload.decode("utf-8"))
                self._valid(doc)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
                raise self.Error(f"change {c['n']} of {self.name} cannot be taken back: the layer as it was is not valid now ({e})") from None
            said = one_line("undid: " + c["why"])
            if err := h.begin_undo(c, None if self._payload() is None and same_json(doc, self._empty()) else _dump(doc)):
                raise self.Error(f"{self.name} was not changed: the record of the undo could not be written to {H.NAME} ({err})")
            self._commit(h, doc, by, said)
            self._after(doc)
            with contextlib.suppress(self.Error):      # a copy of a shipped item that the undo brought back is dropped again
                self._drop_copies(*self._forms(), self._book()[1])
            return said
