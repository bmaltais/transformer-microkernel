"""What a brain sees of the window of an app: read-only files under /sys/ui/NAME/ (a mount of the host's VFS, read by `cat` and `grep`).
  layout     the size, the rows the view needs and a line for each block: where it is, its size, rows out of sight, columns cut off; the error of an expression.
             Of a face (a page the desktop draws in a frame): the size of the page and a line for each control, with what is wrong with it there (`face.N`).
  screen     the text of the window, from the newest frame (runs shortened: `. x40`); `screen.N` is block N alone. Of a face: the text the page shows.
  definition the app as stored (compact JSON).
  shot.png   the newest picture a brain made of the window with `{shot}` (only once there is one), with the trust of what is in it; /sys/ui/shot.png is the newest of the desktop (`{shot desk}`).
/sys/ui/desktop is the desktop as a whole, as the page that spoke last said it (`desktop`): a line for each window from the top (its name, title, place, whether it is minimized, focused or covered, and by
which windows), then the page's size, the Dock and the page's errors. It is there on the user's own act (a typed line, or a click in a window of tmk), for no app can have its name.
A window is there only for the apps `Cockpit._seeing` allows; the cockpit and desktop come in through callbacks.
/sys/cmd/NAME is the Tiny C source of a grown command (`sources`).
/sys/NAME.json is an OS fact (`Facts`: telemetry, stats, brains, calls ...): read-only JSON, read by a line and bound by an app as `tmk.NAME`.
/etc/style, /etc/keys, /components, /skills and the `definition` of an app are writable (`Place`, `Tree`): a line writes into a box that the cockpit applies to the layer after the line (`osfiles.py`)."""

from __future__ import annotations

import copy
import itertools
import json
import re
import time

from .livelayer import edited
from .security import Trust
from .vfs import DIR, FILE, Node

SCREEN_MAX = 6000                # bytes of one file: the rest is cut, and says so
FILE_MAX = 64 * 1024             # bytes of a file a line may write into a folder of the OS (an app's definition is at most 64 KB)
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


NOT_DRAWN = "not drawn: no window of a frontend shows it\n"
FACE_CONTROLS, FACE_LABEL, FACE_DETAIL, FACE_ERRORS = 200, 80, 60, 5      # the most the page's measure of a face holds (tmk/webui.py `_seen` checks them again)
FACE_PROBLEMS = {"cut": "cut by the window edge", "clipped": "clipped by an ancestor", "covered": "covered", "text": "text cut off"}      # what is wrong with a control, by the code of the bridge
FACE_SAID = 12      # lines of what is wrong that an answer holds; the rest is counted


def screen(frame, only=None, report=None):
    """The text of a frame, or of block `only`; None when there is no such block. A face is read from `report` (its page's text), and with none, a face with no view has no text to give."""
    if (report or {}).get("face"):
        return None if only is not None else _cut(_runs(report["face"]["text"].strip()))
    if frame.get("face") and not frame["face"]["view"]:
        return NOT_DRAWN if only is None else None
    blocks = [b for b in frame["blocks"] if b["type"] != "pane" and (only is None or b["id"] == only)]
    if only is not None and not blocks:
        return None
    return _cut(_runs("\n".join(line for b in blocks for line in "\n".join(map(str, rows(b))).split("\n"))))


FACE_REACH = ("cut", "clipped", "covered")      # what keeps a hand from a control: a text cut off does not
FACE_LABELS = 8      # labels that a failed press names, to say what is there


def face_control(face, what, label, reach=True):
    """((n, control), "") of the control of a face's last measure (`report["face"]`) that a brain's word names, else (None, why): `what` "button" is `[Label]` (a button, link or tmk
    element; `[Label #2]` is the second of that name, as for the buttons of a view), "field" is the name of `(Label=value)` (a field or select, its label in any case; `(Label #2=value)` is the second of that name, as for buttons). `n` is the
    number of the control in the measure (`face.N+1` in `layout`, the bridge's `lastEls[n]`). One that is cut, clipped, covered or has no size is not pressed: the words say why (`reach` off: only one with no size is refused, for a picture shows what is cut or covered)."""
    controls, kinds = face["controls"], ("button", "link") if what == "button" else ("field", "select")
    pressable = [(n, c) for n, c in enumerate(controls) if c["k"] in kinds or what == "button" and c["k"].startswith("tmk-")]

    def named(text):
        return [(n, c) for n, c in pressable if (c["l"] == text if what == "button" else c["l"].casefold() == text.casefold())]
    word = "button" if what == "button" else "field"
    write = (lambda t: f"[{t}]") if what == "button" else (lambda t: f"({t}=...)")      # (how a brain writes it)
    found = named(label)
    if not found and (m := re.fullmatch(r"(.+) #([0-9]{1,3})", label)):      # (`Done today #2`: the second of that name, in the order of the face)
        label, at, found = m[1], int(m[2]), named(m[1])
        if found and not 1 <= at <= len(found):
            return None, f"there is only 1 {word} named {label!r} in the face: write {write(label)}" if len(found) == 1 else f"there are only {len(found)} {word}s named {label!r} in the face: {write(label + ' #1')} to {write(f'{label} #{len(found)}')}"
        found = found[at - 1:at] if found else found
    if not found:
        have = ", ".join(json.dumps(c["l"], ensure_ascii=False) for _, c in pressable if c["l"])
        return None, f"the last look at the face (cat layout) has no {word} {label!r}" + (f"; it has {have[:200]}" if have else f"; it has no {word} to press")
    if len(found) > 1:
        return None, f"there are {len(found)} {word}s with the name {label!r}: write {write(label + ' #1')} to {write(f'{label} #{len(found)}')} for the one you mean, in the order of the face"
    n, c = found[0]
    wrong = [f"{FACE_PROBLEMS[a]} ({b})" for a, b in c["p"] if a in FACE_REACH and reach]
    if wrong or not (c["w"] and c["h"]):
        return None, f"{word} {c['l']!r} (face.{n + 1}) cannot be pressed: " + ("; ".join(wrong) or "it has no size")
    return (n, c), ""


LOOK_FONT = 60      # the longest font family a look says (tmk/webui.py `_win_look`, `_face_look`; settings.ts SCENE_MAX.font and the bridge's `look` are the page's side)
DESK_WINDOWS, DESK_DOCK, DESK_ERRORS, DESK_TEXT, DESK_TITLE, DESK_TILE = 40, 40, 5, 200, 120, 80      # the most that a page's account of its desktop holds (tmk/webui.py `_scene` checks them again; settings.ts SCENE_MAX is the page's side)
DESKTOP = "desktop"      # /sys/ui/desktop: no app has this name in /sys/ui
SHOT = "shot.png"      # the newest picture of a window (/sys/ui/NAME/shot.png) and of the desktop (/sys/ui/shot.png): an app's name has no dot
WEB_LABEL = "[web]"      # said first in the title of what web text shaped (desktop/overlay/settings.ts WEB_LABEL: the page shows it so)
_OWN = re.compile(r"tmk-(w\d{1,9})")      # the id that the page gives a window of tmk (`wid` in bridge.ts); the Terminal and the page's own windows have others


def _inter(a, b):
    """The rectangle (x, y, w, h) that two have in common, or None."""
    x, y = max(a[0], b[0]), max(a[1], b[1])
    w, h = min(a[0] + a[2], b[0] + b[2]) - x, min(a[1] + a[3], b[1] + b[3]) - y
    return (x, y, w, h) if w > 0 and h > 0 else None


def _share(rect, over):
    """The part (0 to 1) of `rect` that the rectangles `over` hide together (each cut to `rect` first): the cells that their edges make, so an overlap is counted once."""
    area = rect[2] * rect[3]
    cuts = [c for o in over if (c := _inter(rect, o))]
    if not area or not cuts:
        return 0.0
    xs, ys = sorted({v for c in cuts for v in (c[0], c[0] + c[2])}), sorted({v for c in cuts for v in (c[1], c[1] + c[3])})
    hidden = sum((x2 - x1) * (y2 - y1) for x1, x2 in itertools.pairwise(xs) for y1, y2 in itertools.pairwise(ys) if any(c[0] <= x1 and x2 <= c[0] + c[2] and c[1] <= y1 and y2 <= c[1] + c[3] for c in cuts))
    return hidden / area


def _pct(share):
    """A part (0 to 1) as whole percent, half up."""
    return int(share * 100 + 0.5)


def _quoted(text):
    return json.dumps(text, ensure_ascii=False)


def _person(w, known, quiet=False):
    """(its name, its title, what is said after it, its trust, the app whose window it is) for the window `w` of a scene, as the server knows it (`known`: window id -> name, kind, title, trust; `quiet`: the level shows no trust text, so no `[web]` in the title, the trust itself stays)."""
    if not (m := _OWN.fullmatch(w["id"])):      # (the Terminal, a window of the page's own: its title is the page's)
        return w["id"].removeprefix("tmk-"), w["t"], "", Trust.KEYBOARD, ""
    if (k := known.get(m[1])) is None:
        return m[1], w["t"], " (not open any more)", Trust.WEB, ""
    return k["name"], (WEB_LABEL + " " if k["trust"] < Trust.MODEL and not quiet else "") + k["title"], "", k["trust"], k["name"] if k["kind"] == "app" else ""


def _lowest(view, people):
    """(the lowest trust of the windows `people` (`_person`) and of the Dock's tiles, the app whose window has it): the one rule of what reading the file does to a turn, for the text and for
    the cockpit's check before a line runs (`desktop_trust`)."""
    low, app = min(((p[3], p[4]) for p in people), default=(Trust.KEYBOARD, ""))
    return (Trust.WEB, "") if any(t.startswith(WEB_LABEL) for t in view["dock"]) else (low, app)


def desktop_trust(view):
    """(the lowest trust of what `desktop(view)` shows, the app whose window has it) without making the text: it takes the windows and the Dock only, so a check before every read of `/`, `/sys` or
    `/sys/ui` costs no more than a pass over the windows."""
    return (Trust.KEYBOARD, "") if view is None else _lowest(view, (_person(w, view["known"], view.get("quiet", False)) for w in view["wins"]))


def desktop(view):
    """(the text of `/sys/ui/desktop`, the lowest trust of what it shows, the name of the app whose window has it ('' when it is not one)) from `Desktop.scene_view()`, or the text that says no
    page has told. One line for each window, from the top: its name (an app's), its title in quotes (`[web]` first when web text shaped the window, as the page shows it), where it is and how big
    (x,y WxH in the page's pixels), and `minimized`, `maximized`, `focused`, `hidden` (a narrow page shows one window), `covered by NAME (N %)` for each window above it that hides a part of it
    (and the share of all of them, with more than one), `N % off the page`. Then the page's size, the Dock's tiles and the page's errors. A window that is minimized or hidden covers nothing.
    The title of a window of tmk is the server's, the page's own windows (the Terminal) are said by the page: both quoted, so no text can make a line of its own. The lowest trust is that of the
    windows it names, and WEB for a window that is no longer open (it cannot be known) and for a Dock tile that has the web label (`_lowest`). The page's errors are data, defanged and capped, and they
    lower nothing: `KW.errors` holds only the desk page's own errors (the window `error` and `unhandledrejection` handlers of early.js; faces and html blocks run in sandboxed frames and cannot add
    one), so an exception message must never carry frame or state data (a face's text, a window's state): nothing here would label it."""
    if view is None:
        return "not reported: no page of the desktop has said how it looks\n", Trust.KEYBOARD, ""
    order, known = list(reversed(view["wins"])), view["known"]      # (top first)
    who = {w["id"]: _person(w, known, view.get("quiet", False)) for w in order}
    low, app = _lowest(view, who.values())
    page, drawn, lines = (view["area"]["w"], view["area"]["h"]), [w for w in order if w["shown"] and not w["min"]], []
    for n, w in enumerate(order):
        name, title, after, _, _ = who[w["id"]]
        rect = (w["x"], w["y"], w["w"], w["h"])
        notes = [*["minimized"] * w["min"], *["maximized"] * w["max"], *["focused"] * (w["id"] == view["focused"]), *["hidden: the page is narrow and shows one window"] * (not w["min"] and not w["shown"])]
        if w in drawn:
            above = [(who[x["id"]][0], (x["x"], x["y"], x["w"], x["h"])) for x in order[:n] if x in drawn]
            by = _covering(rect, above)
            if not (w["w"] and w["h"]):
                notes.append("no size")
            if by:
                notes.append("covered by " + ", ".join(f"{a} ({_pct(p)} %)" for a, p in by) + (f"; {_pct(_share(rect, [r for _, r in above]))} % hidden in all" if len(by) > 1 else ""))
            if page[0] and page[1] and rect[2] * rect[3] and (out := 1 - _share_in(rect, page)) >= 0.005:
                notes.append(f"{_pct(out)} % off the page")
        lines.append(f"{name} {_quoted(title)}{after} at {w['x']},{w['y']} {w['w']}x{w['h']}" + "".join(f"; {x}" for x in notes) + (f"\n  {_win_look(w['look'])}" if w.get("look") else ""))
    head = f"windows, top first (the desktop as page {view['page']} said it {int(view['age'])} s ago" + (f", the newest of {view['pages']} pages" if view["pages"] > 1 else "") + "):"
    # (the page's errors lower no trust: KW.errors holds only the desk page's own errors, from early.js's `error` and `unhandledrejection`; faces and html blocks are sandboxed. An exception message of the
    # page must never carry frame or state data, for nothing here labels it.)
    tail = [*["focus: no window"] * (not view["focused"]), f"page {page[0]}x{page[1]} px" + ("; narrow: one window shows at a time" if view["compact"] else ""),
            *([f"look: wallpaper {k['wall']}, accent {k['accent']}, theme {k['scheme']}"] if (k := view.get("look")) else []),
            "dock: " + (", ".join(_quoted(t) for t in view["dock"]) or "empty"), *([f"page error: {_quoted(e)}" for e in view["errors"]] or ["page errors: none"])]
    body, foot = "\n".join(lines or ["(no window)"]), "\n".join(tail)
    if len(body) > (room := SCREEN_MAX - len(head) - len(foot) - 100):      # (the page, the Dock and the errors are the part that a long list of windows must not cut)
        body = body[:max(room, 0)] + f"\n(cut: the list of {len(lines)} windows is longer than a file holds)"
    return _cut(f"{head}\n{body}\n{foot}") + "\n", low, app


def _win_look(k):
    """How the page drew a window's frame, as it measured it (`desktop/overlay/scene.ts` `frameLook`): one short line, in the words of /etc/style (radius, title, shadow, opacity, buttons)."""
    return f"look: corners {k['r']}px, title bar {k['tb']}px, shadow {k['sh']}, glass {k['glass']} %, font {_quoted(k['ff'])} {k['fs']}px, buttons {k['btn']}"


def _face_look(k):
    """How a face's page looks to itself, as its bridge measured it: the corners the face's `--r` gives and a control's, the text, the colours and the gap. Data at the app's trust (a face may say what it likes)."""
    return (f"look: corners {k['r']}px" + (f" (controls {k['ctl']}px)" if k["ctl"] is not None else "") + f", font {_quoted(k['ff'])} {k['fs']}px, text {k['fg']} on {k['bg']}, accent {k['ac']}, gap {k['gap']}px")


def _covering(rect, above):
    """[(name, share 0 to 1)] of the windows `above` (name, rect) that hide at least half a percent of `rect`, the one that hides most first."""
    return sorted(((a, p) for a, r in above if (p := _share(rect, [r])) >= 0.005), key=lambda t: -t[1])


def standing(view, win):
    """Where the window of the server's id `win` ("w3") is in the page's account `view` (`Desktop.scene_view()`), in words that go after its name: "in front", "minimized",
    "hidden: the page is narrow and shows one window", "covered by NAME (N %)", or None when the page does not list it. What a brain that raised a window reads of the result."""
    order = list(reversed(view["wins"]))      # (top first)
    n = next((i for i, w in enumerate(order) if w["id"] == f"tmk-{win}"), None)
    if n is None:
        return None
    w = order[n]
    if w["min"]:
        return "minimized"
    if not w["shown"]:
        return "hidden: the page is narrow and shows one window"
    above = [(_person(x, view["known"])[0], (x["x"], x["y"], x["w"], x["h"])) for x in order[:n] if x["shown"] and not x["min"]]
    by = _covering((w["x"], w["y"], w["w"], w["h"]), above)
    return "covered by " + ", ".join(f"{a} ({_pct(p)} %)" for a, p in by) if by else "in front"


def _share_in(rect, page):
    """The part (0 to 1) of `rect` that is inside the page's room (0,0 to its width and height)."""
    seen = _inter(rect, (0, 0, *page))
    return seen[2] * seen[3] / (rect[2] * rect[3]) if seen else 0.0


def _cut(text):
    return text if len(text) <= SCREEN_MAX else text[:SCREEN_MAX] + f"\n(cut: {len(text)} characters)"


def _said(report, error):
    """The one place that words what is wrong with a drawing, for `problems` and `layout`: (the error line, {block id: [what is wrong with it]}); a table or tree that
    scrolls by itself, with its header and a row in sight, reports no `out`."""
    wrong = {b["id"]: [*([f"{b['out']} of {b['h']} rows out of sight"] if b["out"] else []), *([f"{b['cut']} columns cut off"] if b["cut"] else [])]
             for b in (report or {}).get("blocks", ())}
    return ([f"error: {error}"] if error else []), wrong


def _face(report):
    """(the head line, [(the line of control N, [what is wrong with it])], the page's script errors) of the measure that a page made of a face."""
    f = report["face"]
    wide, low = f["sw"] - f["w"], f["sh"] - f["h"]
    notes = [*([f"{wide} px wider than the window"] if wide > 1 else []), *([f"{low} px below it, it scrolls"] if low > 1 else [])]
    head = f"face {f['w']}x{f['h']} px ({report['cols']}x{report['rows']} characters); the page is {f['sw']}x{f['sh']} px: " + ("; ".join(notes) or "it fits")
    lines = [(f"face.{n} {c['k']}{' ' + json.dumps(c['l'], ensure_ascii=False) if c['l'] else ''} at {c['x']},{c['y']} {c['w']}x{c['h']}", [f"{FACE_PROBLEMS[a]} ({b})" for a, b in c["p"]])
             for n, c in enumerate(f["controls"], 1)]
    return head, lines, [f"script error: {e}" for e in f["errors"]]


def problems(report, error=""):
    """One line for each thing wrong in how a window was drawn, naming the path in the definition (`view.N`). Of a face: nothing when it fits, else its head line (the size
    of its page and of the window) and a line for each control that is wrong (`face.N`), the page's script errors and, past `FACE_SAID`, how many more there are."""
    if (report or {}).get("face"):
        head, lines, errors = _face(report)
        said = [*(f"{line}: {w}" for line, ws in lines for w in ws), *errors]
        wide = report["face"]["sw"] - report["face"]["w"] > 1
        return [*([f"error: {error}"] if error else []), *([head, *said[:FACE_SAID], *[f"and {len(said) - FACE_SAID} more"] * (len(said) > FACE_SAID)] if said or wide else [])]
    errors, wrong = _said(report, error)
    return errors + [f"view.{i}: {w}" for i, ws in wrong.items() for w in ws]


def layout(report, frame):
    """The text of the layout file."""
    if (report or {}).get("face"):
        head, lines, errors = _face(report)
        return _cut("\n".join([head, *([_face_look(k)] if (k := report["face"].get("look")) else []), *(line + "".join(f"; {w}" for w in ws) for line, ws in lines), *([f"error: {frame['error']}"] if frame.get("error") else []), *errors])) + "\n"      # (200 controls are more than a file holds: cut as `screen` is)
    errors, wrong = _said(report, frame.get("error"))
    if report is None or frame.get("face") and not frame["face"]["view"]:      # (a face and no view: the one line that the terminal draws is no drawing of it)
        return "\n".join([NOT_DRAWN.strip(), *errors]) + "\n"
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
            if not isinstance(out.get("face"), str):
                raise ValueError("set face: the app has no face to edit; give the whole face as text")
            value = edited(out["face"], value, "face")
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
        self.data = text if isinstance(text, bytes) else text.encode("utf-8", "replace")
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


class _Folder(_Dir):
    """A folder of /sys/ui that `rm -r` can take away: `drop(name, whole)` is told of each entry that goes, `whole` when the removal is of the folder with all it holds (it may refuse with OSError), and a rollback puts the node back."""

    def __init__(self, vfs, names, make, drop):
        super().__init__(vfs, names, make)
        self.drop = drop

    def remove(self, name):
        self.drop(name, self.vfs.removing)
        return self.kids.pop(name, None)

    def create(self, name, kind, node=None):
        if node is None:
            raise OSError("a window has no files of a line's making")
        node.parent, node.name = self, name
        self.kids[name] = node
        return node


def mount(vfs, see, source, note, known, definition, desk, box, live, shots=lambda name: None):
    """The folder /sys/ui for `vfs`: `see()` the names of the windows that may be read, `source(name)` the (report, frame, trust) of an open window, `note(trust, name)`
    called when a file gives its text to a reader, `known()` the installed apps (one that is not open has the files too, saying how to open it), `definition(name)`
    the (text, trust) of its `definition`. `desk()` is None while no line may read the file `desktop`: then there is no such file, and an app of that name is not shown (`DESKTOP` is the file's);
    else a function that gives its (text, trust, app) as `desktop(...)` has them, called when the file is read. `box` takes what a line writes to a `definition` (`Place`), and `live` says it may.
    `shots(name)` is the (PNG, trust) of the newest picture a brain made of the window `name` ('' the desktop's), or None: the file `shot.png`, there as the window's other files are."""
    place = Place("/sys/ui", lambda: [f"{n}/definition" for n in known()], lambda rel: definition(rel.partition("/")[0]), note, box, live)

    def block_ids(name):
        frame = source(name)[1]
        return [str(b["id"]) for b in frame["blocks"] if b["type"] != "pane"] if frame and not (frame.get("face") and not frame["face"]["view"]) else []

    def app(name):
        def kid(file):
            def make():
                report, frame, trust = source(name) if name in see() else (None, None, None)
                if frame is None:
                    return f"{name} is not open: open_app it first (a `use` of it opens it)\n", None
                return (layout(report, frame) if file == "layout" else screen(frame, int(file[7:]) if file != "screen" else None, report) or ""), trust
            return _Leaf(vfs, place, f"{name}/definition") if file == "definition" else _File(vfs, picture(name, lambda: shots(name)) if file == SHOT else make, lambda low: note(low, name))

        base = ["layout", "screen", "definition"]
        return _Folder(vfs, lambda: [*base, *(f"screen.{i}" for i in block_ids(name)), *[SHOT] * (shots(name) is not None)] if name in see() else base if name in known() else [], kid,
                       lambda file, whole: place.put(f"{name}/definition", None) if file == "definition" else None if whole else refuse("read-only"))      # (`rm -r` of the app: its definition goes, the window's files with it)

    def desktop_file():
        who = [""]

        def make():
            got = desk and desk()
            if not got:
                return "the desktop is not open to this line\n", None
            got = got()
            who[0] = got[2]
            return got[0], got[1]
        return _File(vfs, make, lambda low: note(low, who[0]))

    def desk_shot():
        return _File(vfs, picture("the desktop", lambda: shots("")), lambda low: note(low, ""))

    def top():
        there = desk and desk() is not None
        return sorted((see() | known()) - {DESKTOP, SHOT} | ({DESKTOP} if there else set()) | ({SHOT} if there and shots("") is not None else set()))

    def refuse(why):
        raise OSError(why)

    def drop(name, whole):
        if name == DESKTOP:
            refuse("the desktop is the page's")
        if name == SHOT:
            refuse("a picture of the desktop is the page's")

    return _Folder(vfs, top, lambda name: desktop_file() if name == DESKTOP else desk_shot() if name == SHOT else app(name), drop)


def picture(what, get):
    """What makes the text of a file `shot.png`: (the PNG, the trust of what is in it) of the newest picture `get()`, or a sentence when none was made."""
    def make():
        got = get()
        return (got[0], got[1]) if got else (f"no picture of {what} was made: a use of it with {{shot}} makes one\n", None)
    return make


FACT_FRESH = 0.25      # seconds a reading of a fact is shared (as `sources.FRESH`): lines and apps that ask together cost one producer run


class Facts:
    """The OS facts, each a read-only file /sys/NAME.json: `producers` is {name: function}, a function gives (the object, its trust), where the trust is None unless the object quotes outside
    text (a brain's words, a failure, a title): that text has its secrets behind placeholders (`scrub`) and a reader that takes it is lowered to that trust. No producer takes a lock of the
    Runtime, so a line reads one while it runs and a tick reads one while a turn holds the runtime. A reading younger than FACT_FRESH is reused."""

    def __init__(self, producers, scrub=str, clock=time.monotonic):
        self.producers, self._scrub, self._clock, self._seen = producers, scrub, clock, {}

    @property
    def names(self):
        return sorted(self.producers)

    def read(self, name, shared=True):
        """(the object, its trust) of the fact `name`; a producer that fails gives (None, None). `shared` False: an asker that keeps its own readings (`Sources`) is always given a new one."""
        now, seen = self._clock(), self._seen.get(name)
        if shared and seen and now - seen[0] < FACT_FRESH:
            return seen[1]
        try:
            obj, low = self.producers[name]()
            if low is not None:
                obj = json.loads(self._scrub(json.dumps(obj, default=str)))
        except (ValueError, TypeError, OSError, RuntimeError):      # (a scrub that withholds the text is no JSON: the fact is empty for now)
            obj, low = None, None
        self._seen[name] = now, (obj, low)
        return obj, low

    def forget(self):
        """The readings kept go (`:forget`)."""
        self._seen.clear()

    def text(self, name):
        """(the text of the file /sys/NAME.json, its trust)."""
        obj, low = self.read(name)
        return json.dumps(obj, ensure_ascii=False, default=str) + "\n", low


def fact(vfs, facts, name, note, allowed=None):
    """The file /sys/NAME.json for `vfs`: made when it is opened, as `facts` has it then; `note(trust)` is called when its text goes to a reader of a lowered trust. `allowed()` False (a fact that
    is private: `apps.PRIVATE_FACTS`): the file is empty for this reader. A listing or a stat of it asks nothing (`VFS.listing(sizes=False)`)."""
    return _File(vfs, lambda: facts.text(name) if allowed is None or allowed() else ("", None), note)


def sources(vfs, get):
    """The folder /sys/cmd for `vfs`: a file for each name of `get()`, {grown command: its text}, as it is when the file is opened."""
    return _Dir(vfs, lambda: sorted(get()), lambda name: _File(vfs, lambda: (get().get(name, ""), None), lambda low: None))


def tree(vfs, paths, read, top=()):
    """A read-only folder for `vfs`, the host's own (no line writes, removes or renames in it): the files `paths()` names (`a/b` is the file b of the folder a), each with the text `read(path)` gives
    when it is opened, and the folders `top` even when they are empty."""
    def folder(prefix):
        def names():
            return sorted({p[len(prefix):].split("/")[0] for p in paths() if p.startswith(prefix)} | (set(top) if not prefix else set()))
        return _Dir(vfs, names, lambda name: _File(vfs, lambda: (read(prefix + name), None), lambda low: None) if prefix + name in set(paths()) else folder(f"{prefix}{name}/"))
    return folder("")


def brain_log(vfs, files):
    """The folder /var/brains for `vfs`: `log`, `days/DATE` and `found`, as `files()` has them when one is opened."""
    return tree(vfs, lambda: files().keys(), lambda path: files().get(path, ""), ("days",))


class Place:
    """What a writable folder of the OS shows and takes. `names()` the files of the layer (paths under `root`), `text(path)` the (text, trust) of one (None: it holds none; the trust is None
    unless a brain wrote it), `note(trust, name)` called when a file made at a trust gives its text to a reader. A line writes into `box` ({full path: bytes, None for a removal, and
    `path/` for a folder it made}), which the cockpit applies to the layer after the line (`Cockpit._apply_files`): the layer stays the only copy, so `:undo` needs nothing, and a read in
    the same line sees the box first. `live()` is false while the unsaved lines of an earlier session run again: they write nothing."""

    def __init__(self, root, names, text, note, box, live):
        self.root, self.names, self.text, self.note, self.box, self.live = root, names, text, note, box, live

    def paths(self):
        """The files (and the folders a line made, ending in /) as the line sees them: the layer's, and what the line wrote over them."""
        wrote = {p[len(self.root) + 1:]: b for p, b in self.box.items() if p.startswith(self.root + "/")}
        return {*(p for p in self.names() if wrote.get(p, b"") is not None), *(p for p, b in wrote.items() if b is not None)}

    def read(self, rel):
        """(bytes, trust) of the file `rel`."""
        if (wrote := self.box.get(f"{self.root}/{rel}")) is not None:
            return wrote, None
        text, low = self.text(rel) if rel in self.names() else ("", None)
        return text.encode("utf-8", "replace"), low

    def put(self, rel, data):
        if self.live():
            self.box[f"{self.root}/{rel}"] = data


class _Leaf(Node):
    """A file of a `Place`: it reads as the line sees it, and a write goes into the box, never to the file."""
    def __init__(self, vfs, place, rel):
        super().__init__(vfs)
        self.place, self.rel = place, rel

    @property
    def size(self):
        return len(self.place.read(self.rel)[0])

    def read(self, off, n):
        data, low = self.place.read(self.rel)
        if low is not None:
            self.place.note(low, self.rel.partition("/")[0])
        return data[off:off + n]

    def write(self, off, data):
        now = self.place.read(self.rel)[0]
        if off > len(now) or off + len(data) > FILE_MAX:
            raise OSError("a file here is at most 64 KB")
        self.place.put(self.rel, now[:off] + data + now[off + len(data):])

    def truncate(self, n):
        self.place.put(self.rel, self.place.read(self.rel)[0][:n])


class Tree(_Dir):
    """The folder of a `Place` under `prefix` for `vfs` (/etc/style, /etc/keys, /components, /skills): a file or a folder for each path, and a line may make, change and remove them."""

    def __init__(self, vfs, place, prefix=""):
        self.place, self.prefix = place, prefix
        super().__init__(vfs, lambda: sorted({rest.partition("/")[0] for p in place.paths() if p.startswith(prefix) and (rest := p[len(prefix):])}),
                         lambda name: _Leaf(vfs, place, prefix + name) if prefix + name in place.paths() else Tree(vfs, place, f"{prefix}{name}/"))

    def create(self, name, kind, node=None):
        rel = self.prefix + name
        if node is None:      # (a rollback puts a node back as it was: only a new one is a write)
            self.place.put(rel if kind == FILE else rel + "/", b"")
            node = _Leaf(self.vfs, self.place, rel) if kind == FILE else Tree(self.vfs, self.place, rel + "/")
        node.parent, node.name = self, name
        self.kids[name] = node
        return node

    def remove(self, name):
        kid, rel = self.kids.pop(name, None), self.prefix + name
        self.place.put(rel, None) if isinstance(kid, _Leaf) else self.place.box.pop(f"{self.place.root}/{rel}/", None)
        return kid


REQ = "/sys/req"


class Requests(Node):
    """/sys/req: a file that can only be written. What a line writes to it, `>` or `>>`, is added to the outbox under REQ, to be served after the line (`Cockpit._serve_requests`); it reads as empty."""

    def __init__(self, vfs, box, live):
        super().__init__(vfs)
        self.box, self.live = box, live

    def read(self, off, n):
        return b""

    def write(self, off, data):
        if self.live():
            if len(now := self.box.get(REQ, b"")) + len(data) > FILE_MAX:
                raise OSError("a line writes at most 64 KB of requests")
            self.box[REQ] = now + data

    def truncate(self, n):
        pass
