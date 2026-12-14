"""What a brain sees of the window of an app: three kinds of files under /sys/ui/NAME/ (read-only, a mount of the host's VFS: `cat` and `grep` read them).
  layout     the size, the rows the view needs and the rows there are; a line for each block (its path in the definition, type, place, size, rows out of sight,
             columns cut off); the error of an expression. The facts come from the frontend (`Desktop.drew`); the same lines are what the app action answers with.
  screen     the text of the window, one block after the other; `screen.N` the text of block N alone. It is the host's own reading of the frame, so it is
             always the newest. A run of the same character is shortened (`. x40`).
A window is there only for the turns that `Cockpit` says may see it (`see`). Pure but for the nodes: no cockpit, no desktop."""

from __future__ import annotations

import copy
import re

from .vfs import DIR, Node

SCREEN_MAX = 6000                # bytes of one file: the rest is cut, and says so
RUN = re.compile(r"(.)\1{5,}")


def _runs(text):
    return RUN.sub(lambda m: f"{m[1] if m[1] != ' ' else '_'} x{len(m[0])}", text)


def _rows(b):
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


def screen(frame, only=None):
    """The text of a frame (of block `only`, an id of its view), runs shortened; None when there is no such block."""
    blocks = [b for b in frame["blocks"] if b["type"] != "pane" and (only is None or b["id"] == only)]
    if only is not None and not blocks:
        return None
    text = _runs("\n".join(line for b in blocks for line in "\n".join(map(str, _rows(b))).split("\n")))
    return text if len(text) <= SCREEN_MAX else text[:SCREEN_MAX] + f"\n(cut: {len(text)} characters)"


def problems(report, error=""):
    """One line for each thing that is wrong in how a window was drawn, naming the path in the definition. Rows of a table or a tree that scrolls by itself are no fault
    (the frontend reports no `out` for them)."""
    out = [f"error: {error}"] if error else []
    for b in (report or {}).get("blocks", ()):
        if b["out"]:
            out.append(f"view.{b['id']}: {b['out']} of {b['h']} rows out of sight")
        if b["cut"]:
            out.append(f"view.{b['id']}: {b['cut']} columns cut off")
    return out


def layout(report, frame):
    """The text of the layout file: the facts of the drawing, then the errors."""
    if report is None:
        return "not drawn: no window of a frontend shows it\n" + (f"error: {frame['error']}\n" if frame.get("error") else "")
    seen = max(report["need"] - report["rows"], 0)
    head = f"{report['cols']}x{report['rows']} characters; the view needs {report['need']} rows" + (f", {seen} are out of sight" if seen else ": it fits")
    lines = [f"view.{b['id']} {b['type']} at {b['x']},{b['y']} {b['w']}x{b['h']}" + (f" out {b['out']}" if b["out"] else "") + (f" cut {b['cut']}" if b["cut"] else "")
             for b in report["blocks"]]
    return "\n".join([head, *lines, *(f"error: {e}" for e in [frame.get("error")] if e)]) + "\n"


def patched(defn, sets):
    """A copy of `defn` with each path of `sets` ("view.1.columns": a key, or the index of a list) given its new value; None takes the key (or list item) out. A missing
    key on the way is made a table. ValueError says which path cannot be followed. The caller checks the result as it checks a whole definition."""
    out = copy.deepcopy(defn)
    for path, value in sets.items():
        *head, last = path.split(".")
        node = out
        for key in head:
            k = _key(node, key, path)
            if isinstance(node, dict) and k not in node:
                node[k] = {}
            node = node[k]
        k = _key(node, last, path)
        if value is None:
            node.pop(k, None) if isinstance(node, dict) else node.pop(k)
        else:
            node[k] = value
    return out


def _key(node, key, path):
    if isinstance(node, dict):
        return key
    if isinstance(node, list) and key.isdigit() and int(key) < len(node):
        return int(key)
    raise ValueError(f"set {path}: {key} is not a key, or an index inside the list")


# ---- the files ----------------------------------------------------------------------------------------------------------------------
class _File(Node):
    """One read-only file whose bytes are made when read: `make()` gives the text, or None when the window is not there for this turn."""

    def __init__(self, vfs, make):
        super().__init__(vfs)
        self.make = make

    @property
    def size(self):
        return len(self.make().encode("utf-8", "replace"))

    def read(self, off, n):
        return self.make().encode("utf-8", "replace")[off:off + n]


class _Dir(Node):
    kind, size = DIR, -1

    def __init__(self, vfs, names, make):
        super().__init__(vfs)
        self.kids, self.list, self.make = {}, names, make      # the nodes made so far; the names there are now; what makes one

    def lookup(self, name):
        if name not in self.list():
            return None
        if name not in self.kids:
            self.kids[name] = node = self.make(name)
            node.parent, node.name = self, name
        return self.kids[name]

    def names(self, after=0):
        return sorted(((n, k) for n in self.list() if (k := self.lookup(n)) and k.id > after), key=lambda p: p[1].id)


def mount(vfs, see, source):
    """The folder /sys/ui for `vfs`. `see()` the names of the windows this turn may read; `source(name)` -> (report, frame) of an open window, (None, None) of one that is not."""
    def block_ids(name):
        frame = source(name)[1]
        return [str(b["id"]) for b in frame["blocks"] if b["type"] != "pane"] if frame else []

    def app(name):
        def kid(file):
            def make():
                report, frame = source(name)
                if name not in see() or frame is None:
                    return ""
                return layout(report, frame) if file == "layout" else screen(frame, int(file[7:]) if file != "screen" else None) or ""
            return _File(vfs, make)
        return _Dir(vfs, lambda: ["layout", "screen", *(f"screen.{i}" for i in block_ids(name))] if name in see() else [], kid)
    return _Dir(vfs, lambda: sorted(see()), app)
