"""What a brain sees of the window of an app: read-only files under /sys/ui/NAME/ (a mount of the host's VFS, read by `cat` and `grep`).
  layout     the size, the rows the view needs and a line for each block: where it is, its size, rows out of sight, columns cut off; the error of an expression.
  screen     the text of the window, from the newest frame (runs shortened: `. x40`); `screen.N` is block N alone.
  definition the app as stored (compact JSON).
A window is there only for the apps `Cockpit._seeing` allows; the cockpit and desktop come in through callbacks.
/sys/cmd/NAME is the Tiny C source of a grown command (`sources`).
/skills/NAME/skill.md and /skills/NAME/ref/... are the skills that are on (`skills`)."""

from __future__ import annotations

import copy
import re

from .vfs import DIR, Node

SCREEN_MAX = 6000                # bytes of one file: the rest is cut, and says so
RUN = re.compile(r"(.)\1{5,}")


def _runs(text):
    return RUN.sub(lambda m: f"{m[1] if m[1] != ' ' else '_'} x{len(m[0])}", text)


def rows(b):
    """The lines of one frame block, as the terminal writes them."""
    t = b.get("type")
    if t in ("text", "display"):
        return [b.get("text", ""), *([b["sub"]] if b.get("sub") else [])]
    if t == "button":
        return [f"[{b.get('label', '')}]"]
    if t == "buttons":
        n = max(int(b.get("columns") or 1), 1)
        cells = [f"[{i.get('label', '')}]" for i in b.get("items", [])]
        return [" ".join(cells[k:k + n]) for k in range(0, len(cells), n)]
    if t == "table":
        return [" | ".join(map(str, c)) for c in [b.get("columns", []), *(r.get("cells", r) if isinstance(r, dict) else r for r in b.get("rows", []))]]
    if t == "tree":
        return ["  " * (i.get("depth") or 0) + str(i.get("label", i.get("id"))) for i in b.get("items", [])]
    if t == "form":
        return [*(f"{f.get('name')}: {f.get('value', '')}" for f in b.get("fields", [])), f"[{b.get('submit_label') or 'Submit'}]"]
    if t == "meters":
        return [f"{i.get('label')}: {i.get('value')}" for i in b.get("items", [])]
    return [f"({t})"]


FACE_ONLY = "this app is a face: a web page drawn in the desktop at /desk/, and it has no text. Seeing and pressing a face comes later.\n"


def screen(frame, only=None):
    """The text of a frame, or of block `only`; None when there is no such block. A face with no view has no text to give."""
    if frame.get("face") and not frame["face"]["view"]:
        return FACE_ONLY if only is None else None
    blocks = [b for b in frame["blocks"] if b["type"] != "pane" and (only is None or b["id"] == only)]
    if only is not None and not blocks:
        return None
    text = _runs("\n".join(line for b in blocks for line in "\n".join(map(str, rows(b))).split("\n")))
    return text if len(text) <= SCREEN_MAX else text[:SCREEN_MAX] + f"\n(cut: {len(text)} characters)"


def _said(report, error):
    """The one place that words what is wrong with a drawing, for `problems` and `layout`: (the error line, {block id: [what is wrong with it]}); a table or tree that
    scrolls by itself, with its header and a row in sight, reports no `out`."""
    wrong = {b["id"]: [*([f"{b['out']} of {b['h']} rows out of sight"] if b["out"] else []), *([f"{b['cut']} columns cut off"] if b["cut"] else [])]
             for b in (report or {}).get("blocks", ())}
    return ([f"error: {error}"] if error else []), wrong


def problems(report, error=""):
    """One line for each thing wrong in how a window was drawn, naming the path in the definition."""
    errors, wrong = _said(report, error)
    return errors + [f"view.{i}: {w}" for i, ws in wrong.items() for w in ws]


def layout(report, frame):
    """The text of the layout file."""
    if frame.get("face") and not frame["face"]["view"]:
        return FACE_ONLY
    errors, wrong = _said(report, frame.get("error"))
    if report is None:
        return "\n".join(["not drawn: no window of a frontend shows it", *errors]) + "\n"
    seen = max(report["need"] - report["rows"], 0)
    head = f"{report['cols']}x{report['rows']} characters; the view needs {report['need']} rows" + (f", {seen} are out of sight" if seen else ": it fits")
    lines = [f"view.{b['id']} {b['type']} at {b['x']},{b['y']} {b['w']}x{b['h']}" + "".join(f"; {w}" for w in wrong[b["id"]]) for b in report["blocks"]]
    return "\n".join([head, *lines, *errors]) + "\n"


def patched(defn, sets):
    """A copy of `defn` with each path of `sets` ("view.1.columns": a key, or a list index) given its new value; a missing key on the way becomes a table. A null
    takes the key or list item out, after every other change and from the highest index down, so the paths all mean the list as it was; one that is not there
    changes nothing. ValueError names another path that cannot be followed. The caller checks the result as it checks a whole definition."""
    out = copy.deepcopy(defn)

    def walk(path, make):
        *head, last = path.split(".")
        node = out
        for key in head:
            k = _key(node, key, path)
            node = node.setdefault(k, {}) if isinstance(node, dict) and make else node[k]
        return node, _key(node, last, path)

    for path, value in sets.items():
        if path == "face" and isinstance(value, list):      # small edits of the page: [[old, new], ...], each old text found once
            value = _edited(out.get("face"), value)
        if value is not None:
            node, k = walk(path, True)
            node[k] = value
    for path in sorted((p for p, v in sets.items() if v is None), key=lambda p: [(k.isdigit(), int(k) if k.isdigit() else 0, k) for k in p.split(".")], reverse=True):
        try:
            node, k = walk(path, False)
            node.pop(k)
        except (ValueError, KeyError):
            pass
    return out


def _edited(face, edits):
    """The face text with each [old, new] of `edits` applied in order, the old text found exactly once at that point; ValueError names the edit that was not."""
    if not isinstance(face, str):
        raise ValueError("set face: the app has no face to edit; give the whole face as text")  # noqa: TRY004 - a ValueError is the sentence a brain is told
    for n, edit in enumerate(edits, 1):
        if not (isinstance(edit, list) and len(edit) == 2 and all(isinstance(t, str) for t in edit) and edit[0]):
            raise ValueError(f'set face: edit {n} is ["old text", "new text"]')
        found = face.count(edit[0])
        if found != 1:
            raise ValueError(f"set face: edit {n} ({edit[0][:40]!r}) was {'not found' if not found else f'found {found} times'}; the old text must be in the face exactly once")
        face = face.replace(edit[0], edit[1], 1)
    return face


def _key(node, key, path):
    if isinstance(node, dict):
        return key
    if isinstance(node, list) and key.isdigit() and int(key) < len(node):
        return int(key)
    raise ValueError(f"set {path}: {key} is not a key, or an index inside the list")


# ---- the files ----------------------------------------------------------------------------------------------------------------------
class _File(Node):
    """A read-only file, made once for each open (`size`: every open, a stat); the reads that follow are cut from it. Only the first read says
    the window was read (`note`), at the trust it had when made: a listing or a stat reads nothing."""

    def __init__(self, vfs, make, note):
        super().__init__(vfs)
        self.make, self.note, self.data, self.low = make, note, b"", None

    @property
    def size(self):
        text, self.low = self.make()
        self.data = text.encode("utf-8", "replace")
        return len(self.data)

    def read(self, off, n):
        if self.low is not None:
            self.note(self.low)
            self.low = None
        return self.data[off:off + n]


class _Dir(Node):
    size = -1

    def __init__(self, vfs, names, make):
        super().__init__(vfs)
        self.kids, self.list, self.make = {}, names, make      # the nodes made so far; the names there are now; what makes one

    @property
    def kind(self):
        """DIR. A listing is of the ids below the one `open` finds (`VFS._open` reads this first), so the files there are now are made here, not at the first read."""
        for n in self.list():
            self.lookup(n)
        return DIR

    def lookup(self, name):
        if name not in self.list():
            return None
        if name not in self.kids:
            self.kids[name] = node = self.make(name)
            node.parent, node.name = self, name

            def undo():      # a rollback gives the id away again
                del self.kids[name]
                self.vfs._forget(node)
            self.vfs._log(undo, persists=False)
        return self.kids[name]

    def names(self, after=0):
        return sorted(((n, k) for n in self.list() if (k := self.lookup(n)) and k.id > after), key=lambda p: p[1].id)


def mount(vfs, see, source, note, known=frozenset, definition=None):
    """The folder /sys/ui for `vfs`: `see()` the names of the windows that may be read, `source(name)` the (report, frame, trust) of an open window, `note(trust, name)`
    called when a file gives its text to a reader, `known()` the installed apps (one that is not open has the files too, saying how to open it), `definition(name)`
    the (text, trust) of its `definition`."""
    def block_ids(name):
        frame = source(name)[1]
        return [str(b["id"]) for b in frame["blocks"] if b["type"] != "pane"] if frame and not (frame.get("face") and not frame["face"]["view"]) else []

    def app(name):
        def kid(file):
            def make():
                if file == "definition":
                    return definition(name)
                report, frame, trust = source(name) if name in see() else (None, None, None)
                if frame is None:
                    return f"{name} is not open: open_app it first (a `use` of it opens it)\n", None
                return (layout(report, frame) if file == "layout" else screen(frame, int(file[7:]) if file != "screen" else None) or ""), trust
            return _File(vfs, make, lambda low: note(low, name))
        base = ["layout", "screen", *["definition"] * bool(definition)]
        return _Dir(vfs, lambda: [*base, *(f"screen.{i}" for i in block_ids(name))] if name in see() else base if name in known() else [], kid)
    return _Dir(vfs, lambda: sorted(see() | known()), app)


def sources(vfs, get):
    """The folder /sys/cmd for `vfs`: a file for each name of `get()`, {grown command: its text}, as it is when the file is opened."""
    return _Dir(vfs, lambda: sorted(get()), lambda name: _File(vfs, lambda: (get().get(name, ""), None), lambda low: None))


def skills(vfs, get, note=lambda low, name: None):
    """The folder /skills for `vfs`: a folder for each skill of `get()`, {name: (files, trust)} with `files` {"skill.md": text, "ref/dir/file": text} (read-only, as
    they are when the file is opened); `note(trust, name)` is called when a file made at a trust (not None) gives its text to a reader."""
    def made(name):
        return get().get(name, ({}, None))

    def folder(name, prefix=""):
        def child(kid):
            path = prefix + kid
            if path in made(name)[0]:
                return _File(vfs, lambda: (made(name)[0].get(path, ""), made(name)[1]), lambda low: note(low, name))
            return folder(name, path + "/")
        return _Dir(vfs, lambda: sorted({p[len(prefix):].split("/")[0] for p in made(name)[0] if p.startswith(prefix)}), child)
    return _Dir(vfs, lambda: sorted(get()), folder)
