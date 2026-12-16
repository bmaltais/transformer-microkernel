"""The app windows of the desktop (tmk/desktop.py) in the terminal: bordered panes over the main area, or docked in the side column.

`Desk` is the window manager the Tui holds: it opens a Pane for a window, hands it the frames, keeps its geometry, and does what the window
keys ask. `Pane` is the window: a focusable bordered widget whose title sits in the border with a maximize and a close mark that take a click;
drag the title to move it, the bottom-right corner to resize it, a click focuses and raises it. Keys, while a window has the focus (and none of
its input fields): Ctrl+Left/Right snap to a half, Ctrl+Up maximizes, Ctrl+Down restores then minimizes, Ctrl+T tiles every window, Ctrl+N goes
to the next, Ctrl+W closes, Esc goes back to the prompt (the Tui does that); the keys the app declares (apps.py: enter backspace delete tab space
the arrows home end pageup pagedown, ctrl+x and printable characters) go to it. On a compact screen a window fills the main area.

A frame updates the widgets of the pane in place by block id when the type is unchanged (tmk/tui_blocks.py), so the focus, the caret, a
half typed field and the scroll position stay and nothing flickers. An app's `pane` markers make columns: a `Column` for each marker (and one for the blocks before the first), in a `Flow` that lays its children out
in rows of at most 12 spans. A widget stays in its column, and a column in the window, whatever the spans do or whichever columns are open (a span only restyles: `Pane.lay`),
because a widget that changes parent is unmounted and loses its focus, caret and half typed text. A frame the terminal cannot draw is `Desktop.fault`. Nothing here waits on
the kernel: `Outbox` runs the calls that can take time (events, open, close, fault) in order on one daemon thread. Geometry is the terminal's
own, in cells, in memory only; a default size is the definition's pixels over a cell of 8 x 17."""

from __future__ import annotations

import math
import queue
import threading
from dataclasses import dataclass, replace

from rich.cells import cell_len
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.layout import Layout
from textual.layouts.horizontal import HorizontalLayout
from textual.widget import Widget
from textual.widgets import DataTable, Input, Select, Static

from .panels import clean
from .tui_blocks import (
    BUILDERS,
    Activate,
    Drawn,
    Form,
    Listing,
    Meters,
    Tiles,
    Tree,
    stack_rows,
)

CELL_W, CELL_H = 8, 17          # pixels of a cell, to turn a definition's size into cells
MIN_W, MIN_H = 18, 6
NARROW = 28                     # inner columns under which blocks stop standing side by side
REST = 0.1                      # seconds a window is still before the desktop is told how it was drawn
ROOMY_W, ROOMY_H = 30, 22       # inner size from which a window shows large figures, tall buttons and tall charts
NAMED = ("enter", "backspace", "delete", "tab", "space", "up", "down", "left", "right", "home", "end", "pageup", "pagedown")
NAV = ("enter", "space", "up", "down", "left", "right", "home", "end", "pageup", "pagedown")      # the keys a table or a list uses itself
WINDOW_KEYS = {"ctrl+left": "left", "ctrl+right": "right", "ctrl+up": "max", "ctrl+down": "down", "ctrl+t": "tile", "ctrl+n": "next", "ctrl+w": "close"}
FIELD_KEYS = ("ctrl+left", "ctrl+right", "ctrl+w")    # what a text field keeps for itself
SCROLL = {"up": "scroll_up", "down": "scroll_down", "pageup": "scroll_page_up", "pagedown": "scroll_page_down", "home": "scroll_home", "end": "scroll_end"}
MARK = {"max": "□", "close": "×"}


def app_key(event) -> str | None:
    """The name apps.py gives a key (enter, up, ctrl+x, 7, +), from a Textual key event; None for a key an app cannot name."""
    k = event.key
    if k in NAMED:
        return k
    if len(k) == 6 and k.startswith("ctrl+") and k[5].isalpha():
        return k
    c = event.character
    return c if c and len(c) == 1 and c.isprintable() and c != " " else None


def inside(widget, kinds) -> bool:
    return widget is not None and any(isinstance(a, kinds) for a in widget.ancestors_with_self)


def free_spot(w: int, h: int, area: tuple, taken: list) -> tuple | None:
    """The first place for a w x h window in the area (top to bottom, left to right) where it touches none of the `taken` boxes (x, y, w, h): at the
    corner or beside the right and bottom edges of the others. None when there is no room."""
    xs, ys = sorted({0, *(x + tw for x, _, tw, _ in taken)}), sorted({0, *(y + th for _, y, _, th in taken)})
    for y in ys:
        for x in xs:
            if x + w <= area[0] and y + h <= area[1] and all(x + w <= tx or tx + tw <= x or y + h <= ty or ty + th <= y for tx, ty, tw, th in taken):
                return x, y
    return None


@dataclass
class Geo:
    """Where a floating window wants to be, in cells of the main area; `mode` is "" (free), "max", "left" or "right" (the box stays what it was, so
    restore is `mode = ""`). What is shown comes from it by `Desk.shown`: a small screen or a panel shrinks the window for a while, never the wish."""
    x: int = 0
    y: int = 0
    w: int = 40
    h: int = 20
    mode: str = ""
    hidden: bool = False

    def box(self):
        return self.x, self.y, self.w, self.h


class Outbox:
    """Calls that can take time, one after the other on a daemon thread of their own: the screen never waits for them and keys keep their order.
    A call that fails says so through `notify`."""

    def __init__(self, notify):
        self.q, self.notify, self.newest, self.lock = queue.Queue(), notify, {}, threading.Lock()
        threading.Thread(target=self.run, name="tmk-tui-outbox", daemon=True).start()

    def put(self, fn, *args, **kw):
        self.q.put((fn, args, kw))

    def latest(self, key, fn, *args):
        """Like `put`, but a call with the same `key` that still waits is replaced by this one: of a stream (the sizes of a window being dragged) only the newest is made."""
        with self.lock:
            waiting = key in self.newest
            self.newest[key] = (fn, args)
        if not waiting:
            self.put(self.newest_of, key)

    def newest_of(self, key):
        with self.lock:
            fn, args = self.newest.pop(key)
        fn(*args)

    def stop(self):
        self.q.put(None)

    def run(self):
        while (job := self.q.get()) is not None:
            try:
                job[0](*job[1], **job[2])
            except Exception as e:   # noqa: BLE001 - a thread must say what failed, not die silently
                self.notify(f"{type(e).__name__}: {e}")


# ---- the window -------------------------------------------------------------------------------------------------------------------------
class Body(VerticalScroll):
    can_focus = False

    def on_resize(self, event=None):
        self.parent.refit()
        self.parent.said_room()


def rows_of(spans) -> list:
    """The positions of `spans` in rows: consecutive ones that fit in 12 columns stand side by side, the one that does not starts a new row."""
    rows, used = [], 0
    for i, span in enumerate(spans):
        if not rows or used + span > 12:
            rows.append([])
            used = 0
        rows[-1].append(i)
        used += span
    return rows


class FlowLayout(Layout):
    """Children in rows of at most 12 columns, each `styles.column_span` wide (`rows_of`). A row shares its width out as a Horizontal does ({span}fr, the
    gaps are margins) and the rows stack. Rows are not containers: a span that changes moves a child to another row without it changing parent, so its
    focus, caret, half typed text and scroll stay (moving a widget to another parent unmounts it)."""
    name = "flow"

    def arrange(self, parent, children, size, greedy=True):
        parent.pre_layout(self)
        return stack_rows(HorizontalLayout().arrange(parent, [children[i] for i in row], size, greedy) for row in rows_of([c.styles.column_span for c in children]))


FLOW = FlowLayout()


class Flow(Widget):
    """A container that lays its children out in rows by their spans: a window's columns (`Blocks`), or the blocks of one column (`Column`)."""
    @property
    def layout(self) -> Layout:
        return FLOW


class Blocks(Flow):
    """The columns of a frame."""

    def on_resize(self, event=None):      # the frame, the look or the room changed what the window has to hold
        self.parent.parent.refit()


class Column(Flow):
    """The blocks of a pane marker, or those before the first one (key None): the widgets of a column stay in it for as long as the app draws it."""


class Pane(Vertical):
    """One window. Everything it draws is the frame the desktop last sent."""
    can_focus = True

    def __init__(self, desk, win: dict, docked: bool = False):
        super().__init__(classes="pane" + (" -docked" if docked else ""))
        self.desk, self.win, self.docked = desk, win, docked
        self.wid, self.wname, self.rev, self.frame, self.widgets, self.narrow, self.roomy = win["win"], win["name"], 0, win["frame"], {}, False, False
        self.hits = []
        self.sent = None            # (block id, rev of the frame it was sent from) of the form sent last, until a newer frame answers it
        self.grab = None            # a drag in progress: (kind, screen x, screen y, geo at the start)
        self.cols = {}              # the Column of each pane marker (its block id), and of the blocks before the first one (None)
        self.err = Static(classes="perr", markup=False)
        self.err.display = False
        self.grid = Blocks()
        self.body = Body(classes="pbody")
        self.told = self.own = None      # the (columns, rows) of the body the desktop was told last, and the one from before a brain's `use` asked for a room
        self.rest = None            # the timer that tells the desktop how the window was drawn, once it has been still for a moment

    def compose(self):
        yield self.err
        with self.body:
            yield self.grid

    def room(self) -> tuple:
        """(columns, text rows) of what is left of the body for blocks, as an app's `resized` takes them: the scroll bars are not taken off, the app is to fit without one."""
        room = self.body.outer_size - self.body.styles.gutter.totals      # (not `size` or `gutter`: while the window is resized they still count a bar that goes)
        return room.width, room.height

    def said_room(self):
        """Tell the desktop the room of the body when it is not the one it was told (an app's `resized`; it keeps the newest of the sizes of a drag)."""
        cols, rows = self.room()
        self.at_rest()
        if cols > 0 and rows > 0 and (cols, rows) != self.told:
            self.told = cols, rows
            self.app.outbox.latest(("size", self.wid), self.app.desktop.resize, self.wid, cols, rows, self.desk.lent(self.wid) is not None)

    def on_mount(self):
        self.show(self.frame)
        self.retitle()

    # -- frames
    def show(self, frame: dict):
        """Put a frame in place: widgets of the same block id and type take the new block, others are made, the rest go."""
        self.frame, self.rev = frame, frame.get("rev", 0)
        if not self.grid.is_mounted or self._pruning:      # a frame that comes before the window is on screen waits: on_mount draws the newest one; one that comes as the window is taken off (the app leaves) is dropped, no fault of the frame
            return None
        try:
            self.reconcile(frame["blocks"])
        except Exception as e:   # noqa: BLE001 - one frame the terminal cannot draw must not take the cockpit with it
            self.widgets.clear()
            self.cols.clear()
            self.grid.remove_children()
            self.err.update(f"this window could not be drawn: {type(e).__name__}")
            self.err.display = True
            return self.desk.fault(self, f"{type(e).__name__}: {e}", frame.get("rev"))
        self.call_after_refresh(self.refit)      # (a list that fills takes what the new blocks leave: the size of the grid may not change)
        error = frame.get("error") or ""
        if self.sent and self.rev > self.sent[1]:      # the answer to a form: the app took it (no error), so its empty fields are empty again; with an error the text stays to be corrected
            block, self.sent = self.sent[0], None
            form = self.widgets.get(block)
            if not error and isinstance(form, Form):
                form.clear_unset(next(b for b in frame["blocks"] if b["id"] == block))
        self.err.display = bool(error) and not error.startswith("cannot draw")      # that one is already the text block
        self.err.update(clean(error))
        self.retitle()
        self.at_rest()
        return None

    def at_rest(self):
        """The frame or the room changed: a moment after the last change the desktop is told how the window was drawn."""
        if self.rest is not None:
            self.rest.stop()
        if self.is_running:
            self.rest = self.set_timer(REST, self.say_drawn)

    def say_drawn(self):
        if self.refit():      # (a block came or went after the last one: its new heights are told when they are drawn)
            return
        if (facts := self.facts()) is not None:
            self.app.outbox.latest(("drew", self.wid), self.app.desktop.drew, self.wid, self.rev, facts)
        elif self.region.width > 0:      # (in sight, and a new block is not laid out yet: a busy machine)
            self.at_rest()

    @staticmethod
    def cut(w, edge):
        """The columns of a block cut off: past `edge`, a button's label wider than its tile, a picture's row wider than the picture, a meter's or a tree's label that the room cut short."""
        wide = [cell_len(t.content.plain) - t.content_size.width for t in w.tiles] if isinstance(w, Tiles) else \
            [cell_len(x) - w.content_size.width for x in str(w.b.get("text", "")).split("\n")] if isinstance(w, Drawn) and w.has_class("-cells") else \
            [cell_len(clean(m["label"])) - w.shape(w.content_size.width)[2] for m in w.b.get("items", []) if isinstance(m, dict)] if isinstance(w, Meters) else \
            [cell_len(w.line(it, 9999).plain.rstrip()) - w.width for it in w.b["items"]] if isinstance(w, Tree) else []
        return max(0, w.region.right - edge, *wide)

    def facts(self):
        """How the window was drawn (`uifiles.layout`): the room, the rows the view needs, and each block's place, size, rows out of sight (none for a table or a
        tree with its header and a row in sight: it scrolls by itself) and columns cut off."""
        cols, rows = self.room()
        if cols <= 0 or rows <= 0 or not self.grid.is_mounted:
            return None
        top, out = self.grid.region, []
        for b in self.frame["blocks"]:
            if b["type"] == "pane":      # a marker has no widget
                continue
            w = self.widgets.get(b["id"])
            if w is None or w.region.width <= 0:      # hidden, or not laid out yet: no report, never "it fits"
                return None
            r = w.region
            gone = max(min(r.height, r.bottom - top.y - rows), 0)      # (a table or tree scrolls by itself: it is out of sight only when less than its header and a row is in sight)
            out.append({"id": b["id"], "type": b["type"], "x": r.x - top.x, "y": r.y - top.y, "w": r.width, "h": r.height, "cut": self.cut(w, top.x + cols),
                        "out": gone if not isinstance(w, Listing) or r.height - gone < min(r.height, 2) else 0})
        return {"cols": cols, "rows": rows, "need": max((b["y"] + b["h"] for b in out), default=0), "blocks": out}

    @staticmethod
    def columns(blocks):
        """[(key, marker block, blocks)]: the blocks before the first pane marker (key None; none when the frame starts with a marker), then each marker (key
        its block id) with the blocks up to the next one. A frame without markers is one column of all its blocks."""
        out = []
        for b in blocks:
            if b["type"] == "pane":
                out.append((b["id"], b, []))
            else:
                if not out:
                    out.append((None, None, []))
                out[-1][2].append(b)
        return out

    def reconcile(self, blocks):
        """A column for each pane marker, a widget for each block in its column. A block of the same id and type keeps its widget, which takes the new block (or is
        replaced when it cannot); a new block gets one, a block that is gone loses it, a pane that is gone loses its column. Spans only restyle (`lay`): no widget
        changes parent, so a frame that moves the columns or the rows keeps the focus, caret, half typed text and scroll of what stays on screen."""
        have, widgets, cols = self.widgets, {}, {}
        shown = {b["id"] for b in blocks if b["type"] != "pane"}      # (a marker has no widget: an id that is a marker now has to lose the one it had)
        gone = [w for i, w in have.items() if i not in shown]      # the widgets of blocks that are no longer in the frame (before `place`, so they leave no hole to fill)
        for key, marker, items in self.columns(blocks):
            col, kids = self.cols.get(key), []
            for b in items:
                w = have.get(b["id"])
                if w is not None and col is not None and w.parent is col and w.btype == b["type"] and w.accepts(b):      # (an id may now be another type of block: a block before it went)
                    w.set_block(b)
                else:
                    gone += [w] if w is not None else []
                    w = self.make(b)
                kids.append((w, b))
                widgets[b["id"]] = w
            if col is None:
                col = Column(*[w for w, _ in kids])
            else:
                self.place(col, [w for w, _ in kids], gone)
            self.lay(col, [(w, b.get("span"), b["type"] != "button") for w, b in kids])
            cols[key] = (col, marker)
        for key in [k for k in self.cols if k not in cols]:
            self.cols.pop(key).remove()
        for w in gone:
            w.remove()
        self.place(self.grid, [c for c, _ in cols.values()], gone)
        self.lay(self.grid, [(c, m and m.get("span"), True) for c, m in cols.values()])
        self.cols = {k: c for k, (c, _) in cols.items()}
        self.widgets = widgets

    @staticmethod
    def place(parent, wanted, gone=()):
        """`wanted` are the children of `parent`, in this order: a new one is mounted in its place, one that stands in the wrong place moves there (within its
        parent, which Textual does without unmounting it)."""
        have = [c for c in parent.children if c not in gone and not c._pruning]
        for i, node in enumerate(wanted):
            if node.parent is None:
                parent.mount(node, before=have[i] if i < len(have) else None)
                have.insert(i, node)
            elif have[i] is not node:
                parent.move_child(node, before=have[i])
                have.remove(node)
                have.insert(i, node)

    def lay(self, parent, kids):
        """The span (None: the whole row) of each of `kids` = (widget, span, shares), a child of `parent`: its place in the rows (the layout reads `column_span`), its
        share of its row's width (a lone button that does not `share` keeps its own width), and a gap at its right unless it ends its row. Every span is 12 in a
        narrow window."""
        spans = [12 if self.narrow else max(1, min(int(span or 12), 12)) for _, span, _ in kids]
        for row in rows_of(spans):
            for n, i in enumerate(row):
                w, _, share = kids[i]
                w.styles.column_span = spans[i]
                w.styles.width = f"{spans[i]}fr" if share or spans[i] < 12 else "auto"      # (a lone button keeps the `auto` that `Btn` gave it: None would clear it)
                w.set_class(n < len(row) - 1, "-gap")

    def make(self, b):
        w = BUILDERS[b["type"]](b, (self.wid, b["id"]))
        if b["type"] in ("table", "tree"):
            w.windowed(lambda: self.rev)
        w.set_roomy(self.roomy)
        return w

    def on_resize(self, event=None):
        inner = self.grid.size.width
        narrow, roomy = 0 < inner < NARROW, inner >= ROOMY_W and self.size.height - 2 >= ROOMY_H
        if narrow != self.narrow:
            self.narrow = narrow
            self.show(self.frame)      # the rows stand side by side or not
        if roomy != self.roomy:
            self.roomy = roomy
            self.set_class(roomy, "-roomy")
            for w in self.widgets.values():
                w.set_roomy(roomy)
            self.call_after_refresh(self.refit)      # (the blocks have a margin or lose it)
        self.retitle()

    def refit(self):
        """The tallest buttons (`Tiles.tight`) with which the window does not scroll, a list that fills at its `floor`. One that scrolls with any, for a long table, keeps the look's own.
        Then the lists that fill share what their column has left. True when that gave one another height. False at once for a pane that is gone (a refit queued
        by `call_after_refresh` runs after the pane was removed)."""
        if not self.is_attached or self.grid.parent is None:
            return False
        tiles, room = [w for w in self.widgets.values() if isinstance(w, Tiles) and w.is_mounted], self.grid.parent.size.height

        def rows(w):
            kids = list(w.children)
            return [[kids[i] for i in row] for row in rows_of([c.styles.column_span for c in kids])]

        def height(w, tight=0):
            if isinstance(w, Flow):
                return sum(max(height(k, tight) for k in row) for row in rows(w))
            return (w.lines(tight) if isinstance(w, Tiles) else w.floor() if isinstance(w, Listing) and w.fills else w.outer_size.height) + w.styles.margin.bottom
        tight = 0
        if tiles and room:
            tight = next((n for n in (0, 1, 2) if height(self.grid, n) <= room), 0)
            for w in tiles:
                w.set_tight(tight)
        filling = [r for r in rows(self.grid) if any(isinstance(w, Listing) and w.fills for c in r for w in c.children)]
        share = max(room - height(self.grid, tight), 0) // max(len(filling), 1)      # (each row of columns with lists that fill takes an equal part of what is left)
        moved = False
        for r in filling if room else ():
            tall = min(max(height(c, tight) for c in r), room)      # (a column taller than the window scrolls: a list beside it stays in sight)
            for col in r:
                lists = [(k, row) for k in rows(col) if (row := [w for w in k if isinstance(w, Listing) and w.fills])]
                left = max(tall - height(col, tight), 0) + share      # (and what a taller column beside leaves: a column shares it between its rows of lists)
                for n, (k, row) in enumerate(lists):
                    base = min(max(height(w, tight) for w in k), room)      # (the floor, or a taller block beside it)
                    for w in row:
                        h = base - w.styles.margin.bottom + left // len(lists) + (left % len(lists) if n == len(lists) - 1 else 0)
                        if w.styles.height is None or w.styles.height.value != h:
                            w.styles.height, moved = h, True
        if moved:
            self.at_rest()      # (the lists' new heights are how the window is drawn)
        return moved

    # -- the border: title, trust, marks
    def marks(self):
        return ("close",) if self.docked else ("max", "close")

    def retitle(self):
        """The label of the top border (Textual draws `─ ` before it and ` ─` after): `title ───── □  ×`, or `□  ×  title ─────` when the look
        puts the marks on the left. The marks are 3 cells each and take a click (`hits`)."""
        if self.size.width < 8:
            return
        room, marks = self.size.width - 6, self.marks()
        left, on = self.app.look.tokens.get("buttons") == "left", self.desk.has_focus(self)
        line, glyphs = "$tmk-accent" if on else "$tmk-line", "".join(f" {MARK[m]} " for m in marks)
        title = clean(self.frame.get("title") or self.wname)
        space = max(room - len(glyphs) - 2, 1)
        title = title if cell_len(title) <= space else title[:space - 1] + "…"
        fill = " " + "─" * max(room - len(glyphs) - cell_len(title) - 2, 0) + " "
        x0 = 3 if left else 3 + room - len(glyphs)
        self.hits = [(x0 + 3 * i, x0 + 3 * i + 3, m) for i, m in enumerate(marks)]
        self.border_title = Content.assemble((glyphs, "$tmk-dim"), (title, "bold"), (fill, line)) if left else \
            Content.assemble((title, "bold"), (fill, line), (glyphs, "$tmk-dim"))
        out = self.desk.out(self.wname) if self.win.get("kind") == "app" else 0
        self.border_subtitle = Content.assemble(*([(" from the web ", "$tmk-warn")] if self.win.get("trust") == "web" else []),
                                                *([(f" waiting for a brain ({out}) ", "$tmk-accent")] if out else []))

    def mark(self, trust: str):
        """The trust the desktop says the window has now."""
        if self.win.get("trust", "") != trust:
            self.win = {**self.win, "trust": trust}
            self.retitle()

    def on_focus(self, event=None):
        self.retitle()

    on_blur = on_descendant_focus = on_descendant_blur = on_focus

    # -- mouse
    def local(self, event):
        r = self.region
        return event.screen_x - r.x, event.screen_y - r.y

    def on_mouse_down(self, event):
        x, y = self.local(event)
        self.desk.raise_(self)
        target = self.screen.get_widget_at(event.screen_x, event.screen_y)[0]
        if not inside(target, (Input, Select, DataTable)):
            self.focus()
        if y == 0:
            hit = next((m for a, b, m in self.hits if a <= x < b), None)
            if hit:
                event.stop()
                return self.desk.act(self, hit)
            if not self.docked and not self.desk.compact():
                self.grab = ("move", event.screen_x, event.screen_y, self.desk.shown(self.wid, own=True))      # (a move takes the place only: the size of a brain's `use` is not the user's)
        elif not self.docked and not self.desk.compact() and x >= self.size.width - 2 and y >= self.size.height - 1:
            self.grab = ("size", event.screen_x, event.screen_y, self.desk.shown(self.wid))
        if self.grab:
            self.capture_mouse()
            event.stop()
        return None

    def on_mouse_move(self, event):
        if self.grab:
            kind, sx, sy, (x, y, w, h) = self.grab
            dx, dy = event.screen_x - sx, event.screen_y - sy
            self.desk.place(self, (x + dx, y + dy, w, h) if kind == "move" else (x, y, w + dx, h + dy))

    def let_go(self):
        """End a drag: the mouse goes back to the screen. A window that goes (closed, docked, minimized) during one must call it first, or the
        captured mouse stays with a widget that is gone and no click works any more."""
        if self.grab:
            self.grab = None
            self.release_mouse()

    def on_mouse_up(self, event):
        self.let_go()

    def on_click(self, event):
        if event.chain == 2 and self.local(event)[1] == 0 and not self.docked:
            self.desk.act(self, "max")

    # -- keys
    def on_key(self, event):
        focus = self.app.focused
        typing = inside(focus, (Input, Select))
        act = WINDOW_KEYS.get(event.key)
        if act and not (typing and event.key in FIELD_KEYS):
            event.stop()
            return self.desk.act(self, act)
        name = app_key(event)
        if name and name in self.frame.get("keys", ()) and not typing and not (inside(focus, DataTable) and name in NAV):
            event.stop()
            return self.desk.key(self, name)
        if focus is self and event.key in SCROLL:
            event.stop()
            return getattr(self.query_one(Body), SCROLL[event.key])(animate=False)
        return None

    def on_activate(self, m: Activate):
        m.stop()
        if isinstance(self.widgets.get(m.ref[1]), Form):
            self.sent = (m.ref[1], self.rev)
        self.desk.use(self, m.ref[1], m.item if m.item is not None else m.row, m.values, m.act, m.rev)


# ---- the window manager --------------------------------------------------------------------------------------------------------------------
class Main(Horizontal):
    """The main area: the transcript and the side column, with the floating windows on a layer over them."""

    def on_resize(self, event=None):
        desk = getattr(self.app, "desk", None)
        if desk is not None:
            desk.fit()


class Desk:
    """The panes of the desktop, their geometry and the keys that act on them. `app` is the Tui."""

    def __init__(self, app):
        self.app, self.panes, self.geo, self.want, self.kept = app, {}, {}, set(), {}      # kept: the wish of a window that is docked now
        self.temp = {}      # window -> (width, height, the Geo it was asked over): the room a brain's `use` asked for, only while the user has not touched the geometry (`shown`)
        self.busy = {"seq": 0, "apps": {}}      # app -> requests it has out to a brain, as of the newest `seq` heard

    # -- what is there
    def area(self):
        """(width, height) of the floating windows' room: the main area, less the side column while an F-key panel covers it."""
        s = self.app.query_one("#main").size
        side = self.app.query_one("#side").region.width if self.app.panel and not self.compact() else 0
        return s.width - side, s.height

    def compact(self) -> bool:
        return self.app.screen.has_class("-compact")

    def has_focus(self, pane) -> bool:
        f = self.app.focused
        return f is not None and pane in f.ancestors_with_self

    def current(self):
        return next((p for p in self.panes.values() if self.has_focus(p)), None)

    def names(self):
        return {p.wname for p in self.panes.values() if not p.win.get("test")}

    def hidden(self):
        return {p.wname for p in self.panes.values() if not p.docked and not p.win.get("test") and self.geo[p.wid].hidden}

    def docks(self, win) -> bool:
        return not self.compact() and win.get("kind") == "app" and not win.get("test") and win["name"] in self.app.lay.get("panes", ())

    # -- messages of the desktop
    def out(self, name: str) -> int:
        return self.busy["apps"].get(name, 0)

    def busy_in(self, b, snapshot=False):
        """A `busy` message (or a snapshot's): only a newer `seq` counts, so one that arrives late says nothing."""
        if isinstance(b, dict) and b["seq"] >= self.busy["seq"] + (not snapshot):
            self.busy = {"seq": b["seq"], "apps": b.get("apps", {})}
            for pane in self.panes.values():
                pane.retitle()

    def handle(self, msg: dict):
        kind = msg.get("type")
        if kind == "busy":
            self.busy_in(msg)
        elif kind == "snapshot":
            self.busy_in(msg.get("busy"), True)
            for win in msg["windows"]:
                self.open(win)
        elif kind == "open":
            self.open(msg["win"])
        elif kind == "frame":
            pane = self.panes.get(msg["win"])
            if pane is not None:
                pane.mark(msg.get("trust", ""))
                if msg["frame"].get("rev", 0) > pane.rev:
                    pane.show(msg["frame"])
        elif kind == "room" and (pane := self.panes.get(msg["win"])) is not None:
            self.room(pane, msg["size"])
        elif kind == "close":
            self.drop(msg["win"])

    def open(self, win: dict, again=False):
        """`again`: a window docked or floated anew, which has the focus only when it had it."""
        if win.get("panel"):      # a panel app is no window (tmk/apps.py)
            return
        pane = self.panes.get(win["win"])
        if pane is not None:
            pane.mark(win.get("trust", ""))
            if win["frame"].get("rev", 0) > pane.rev:
                pane.show(win["frame"])
            self.room(pane, None)      # (a snapshot has no temporary room left)
            return self.raise_(pane, focus=self.wants(win), user=False)
        docked = self.docks(win)
        pane = Pane(self, win, docked)
        self.panes[win["win"]] = pane
        if docked:
            pane.styles.height = max(MIN_H, min(round(win.get("h", 480) / CELL_H), 20))
            self.app.query_one("#dock").mount(pane)
        else:
            self.geo[pane.wid] = self.kept.pop(pane.wid, None) or self.first_geo(win)
            self.apply(pane)
            self.app.query_one("#main").mount(pane)
        if self.wants(win, again):
            pane.call_after_refresh(pane.focus)
        return None

    def wants(self, win, again=False) -> bool:
        """True when this window should take the focus: the user asked for it, or the focus is in a window already (not on the prompt), unless it is
        only docked or floated anew."""
        if win["name"] in self.want:
            self.want.discard(win["name"])
            return True
        return not again and self.current() is not None

    def drop(self, wid: str):
        pane = self.panes.pop(wid, None)
        if pane is None:
            return
        self.geo.pop(wid, None)
        self.kept.pop(wid, None)
        self.temp.pop(wid, None)
        had = self.has_focus(pane)
        pane.let_go()
        pane.remove()
        if had:
            self.app.refocus()

    def first_geo(self, win) -> Geo:
        """Where a new window opens: the middle for the first one; then the first free place beside the open windows (a wide screen has room for
        several side by side); with none left, a step down and right from the middle, wrapping, so that every title stays in view."""
        w, h = self.area()
        n = sum(1 for p in self.panes.values() if not p.docked)
        gw, gh = round(win.get("w", 420) / CELL_W), round(win.get("h", 480) / CELL_H)
        g = Geo(w=max(MIN_W, gw), h=max(MIN_H, gh))
        cw, ch = min(g.w, w or g.w), min(g.h, h or g.h)       # the size it gets now; the wish stays
        taken = self.taken()
        spot = free_spot(cw, ch, (w, h), taken) if taken and not self.compact() else None
        g.x, g.y = spot or ((w - cw) // 2 + (n % 5) * 3 - 6, (h - ch) // 2 + n % 5 - 2)
        return g

    def taken(self):
        """The boxes of the floating windows that are on screen."""
        return [self.shown(wid) for wid, g in self.geo.items() if not g.hidden]

    # -- geometry
    def clamp(self, box):
        W, H = self.area()
        if W <= 0 or H <= 0:
            return box
        x, y, w, h = box
        w, h = max(min(MIN_W, W), min(w, W)), max(min(MIN_H, H), min(h, H))
        return max(0, min(x, W - w)), max(0, min(y, H - h)), w, h

    def lent(self, wid: str):
        """The temporary room of a window (`room`) while it holds: the user has not changed the geometry since."""
        g, t = self.geo.get(wid), self.temp.get(wid)
        return t if t and t[2] == g and not g.mode else None

    def shown(self, wid: str, own=False):
        """The box a floating window has on screen now: its snapped place or its wish (or the temporary room, while the user has not changed the geometry; not with `own`), kept inside the area."""
        g, t = self.geo[wid], None if own else self.lent(wid)
        W, H = self.area()
        box = {"max": (0, 0, W, H), "left": (0, 0, W // 2, H), "right": (W // 2, 0, W - W // 2, H)}.get(g.mode) or g.box()
        return self.clamp((*box[:2], *t[:2]) if t else box)

    def room(self, pane, size):
        """The body of a floating window gets the room `size` (columns, rows) that a brain's `use` asked for, or None: the room goes back. The window's own frame and padding
        come on top. It is a temporary size beside the wish: nothing is kept, and a move, resize, snap or tile by the user (the Geo is not the one it was asked over) ends it."""
        if (g := self.geo.get(pane.wid)) is None:      # (docked: the dock sets its height)
            return
        cols, rows = pane.room()
        if size is None:      # (the desktop is told a size then only when it is not the one from before: the user changed it meanwhile)
            self.temp.pop(pane.wid, None)
            pane.told, pane.own = pane.own or pane.told, None
            pane.call_after_refresh(pane.said_room)
        else:
            pane.own = pane.own or pane.told
            self.temp[pane.wid] = (size[0] + pane.outer_size.width - cols, size[1] + pane.outer_size.height - rows, replace(g))
        self.apply(pane)

    def place(self, pane, box):
        """Put a floating window at `box` (kept inside the area): a move or a resize by hand, which leaves the snapped state."""
        g = self.geo[pane.wid]
        g.mode = ""
        g.x, g.y, g.w, g.h = self.clamp(box)
        self.apply(pane)

    def apply(self, pane):
        g = self.geo.get(pane.wid)
        if g is None:
            return
        x, y, w, h = (0, 0, *self.area()) if self.compact() else self.shown(pane.wid)
        w, h = max(w, 1), max(h, 1)
        pane.styles.offset = (x, y)
        pane.styles.width, pane.styles.height = w, h
        pane.display = not g.hidden

    def fit(self):
        """The area or the breakpoint changed: show every window inside it, and dock or float the ones whose place changed."""
        for p in list(self.panes.values()):
            if p.docked != self.docks(p.win):
                self.reopen(p)
        for p in self.panes.values():
            if not p.docked:
                self.apply(p)

    def reopen(self, pane):
        """Dock or float a window again: it keeps its wish, and the focus when it had it."""
        win, geo, had = {**pane.win, "frame": pane.frame}, self.geo.get(pane.wid) or self.kept.get(pane.wid), self.has_focus(pane)
        self.drop(pane.wid)
        if had:
            self.want.add(win["name"])
        if geo:
            self.kept[pane.wid] = geo
        self.open(win, again=True)

    # -- doing things to a window
    def raise_(self, pane, focus=False, user=True):
        """`user`: the person raised it (a click, the next-window key, a key for the app): the desktop notes it as the window used last."""
        if user:
            self.app.outbox.put(self.app.desktop.touch, pane.wid)
        g = self.geo.get(pane.wid)
        if g is not None and g.hidden:
            g.hidden = False
            self.apply(pane)
        main = self.app.query_one("#main")
        if pane.parent is main and main.children[-1] is not pane:
            main.move_child(pane, after=main.children[-1])
        if focus and not self.has_focus(pane):      # a field that has the focus keeps it
            pane.call_after_refresh(pane.focus)

    def act(self, pane, what: str):
        g = self.geo.get(pane.wid)
        if what == "close":
            return self.close(pane)
        if what == "next":
            return self.next(pane)
        if what == "tile":
            return self.tile()
        if g is None:      # a docked window only closes
            return None
        if what == "max":
            self.snap(pane, "" if g.mode == "max" else "max")
        elif what in ("left", "right"):
            self.snap(pane, what)
        elif what == "down":
            if g.mode:
                self.snap(pane, "")
            else:
                g.hidden = True
                pane.let_go()
                self.apply(pane)
                self.app.refocus()
        return None

    def snap(self, pane, mode: str):
        self.geo[pane.wid].mode = mode
        self.apply(pane)

    def tile(self):
        """Every floating window in a grid over the area, minimized ones included; the shape that gives the least stretched cells."""
        floating = [p for p in self.panes.values() if not p.docked]
        n = len(floating)
        if not n:
            return
        W, H = self.area()
        cols = min(range(1, n + 1), key=lambda c: (abs(math.log((W / c) / (2.2 * H / math.ceil(n / c)))), c))
        rows = math.ceil(n / cols)
        for i, p in enumerate(floating):
            r, c = divmod(i, cols)
            x0, x1, y0, y1 = c * W // cols, (c + 1) * W // cols, r * H // rows, (r + 1) * H // rows
            g = self.geo[p.wid]
            g.mode, g.hidden = "", False
            g.x, g.y, g.w, g.h = self.clamp((x0, y0, x1 - x0, y1 - y0))
            self.apply(p)

    def next(self, pane):
        panes = list(self.panes.values())
        if panes:
            to = panes[(panes.index(pane) + 1) % len(panes)] if pane in panes else panes[0]
            self.raise_(to, focus=True)

    def close(self, pane):
        self.app.outbox.put(self.app.desktop.close, pane.wid)
        self.drop(pane.wid)

    def show(self, name: str):
        """Open the window of `name` (an app, `pin:NAME`), or raise and focus it when it is open (a test window of a brain is not it)."""
        pane = next((p for p in self.panes.values() if p.wname == name and not p.win.get("test")), None)
        if pane is not None:
            return self.raise_(pane, focus=True)
        self.want.add(name)
        return self.app.outbox.put(self.app.desktop.open, name, own=True)      # (a key or a click: the user's own act)

    def toggle(self, name: str):
        """A key mapped to an app: open it, focus it when it is open, close it when it has the focus."""
        pane = next((p for p in self.panes.values() if p.wname == name and not p.win.get("test")), None)
        return self.close(pane) if pane is not None and self.has_focus(pane) else self.show(name)

    # -- to the desktop
    def use(self, pane, block, item, values, act="click", rev=None):
        """`rev`: the frame the person acted on (None: the one the pane shows)."""
        self.app.outbox.put(self.app.desktop.event, pane.wid, pane.rev if rev is None else rev, block=block, item=item, values=values, act=act)

    def key(self, pane, name):
        self.app.outbox.put(self.app.desktop.event, pane.wid, pane.rev, key=name)

    def fault(self, pane, why, rev=None):
        """The frame `rev` of this window could not be drawn: the desktop ignores it when the window shows a newer definition now."""
        self.app.outbox.put(self.app.desktop.fault, pane.wid, why, rev)

    def redraw(self):
        """The theme or the tokens changed: every window draws again."""
        for p in self.panes.values():
            p.retitle()
            for w in p.widgets.values():
                if hasattr(w, "redraw"):
                    w.redraw()


CSS = """
#main { layers: base float; }
#transcript, #side { layer: base; }
Pane { layer: float; position: absolute; border: round $tmk-line; border-title-align: left; border-subtitle-align: left; border-subtitle-color: $tmk-warn; border-title-color: $tmk-fg;
       background: $tmk-bg; color: $tmk-fg; padding: 0; }
Pane.-docked { layer: base; position: relative; width: 100%; }
Pane:focus-within { border: heavy $tmk-accent; border-title-color: $tmk-accent; }
Pane .pbody { height: 1fr; padding: 0 1; background: $tmk-bg; }
Pane .perr { height: auto; padding: 0 1; color: $tmk-err; text-style: bold; }
Flow { width: 1fr; height: auto; overflow: hidden hidden; }
Flow > .-gap { margin: 0 1 0 0; }
Pane.-roomy Column > * { margin-bottom: 1; }
Pane.-roomy Column > .-gap { margin: 0 1 1 0; }
Screen.-d-compact Pane .pbody { padding: 0; }
Screen.-d-roomy Pane .pbody { padding: 1 2; }
#dock { height: auto; max-height: 70%; }
"""
