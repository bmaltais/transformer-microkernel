"""The blocks of tmk/ui_schema.py as terminal widgets, for the transcript, the canvas and the app windows of tmk/tui_windows.py alike.

A builder takes (block, ref) and makes one widget; `ref` says whose block it is ((uid, index) in a card, (window, block id) in a window). A
widget that is used posts `Activate`; whoever owns the card or window turns it into a callback (the cockpit's `ui_event`, or `Desktop.event`).
A window keeps its widgets between frames: `accepts(block)` says whether a new block of the same id can go into the widget it has, and
`set_block(block)` puts it in place without touching the focus, the caret, a half typed field or the scroll position. Everything the widgets
draw by themselves (display, meters, chart) is one rich Text for the width it has: a block that did not change draws nothing.

Large figures are a 3 row font of box lines (BIG), shown when the window says there is room (`roomy`) and the figure fits with a column to spare, else bold text.
Meters are bars of eighth blocks that flow into columns when there are many; charts are braille area/line plots with a scale on the left (btop's
look), or horizontal bars. A tree is a one column table with an arrow, an icon glyph and a label per item (`Tree`), the same keys and clicks as the page's: it keeps its cursor, scroll and focus when the app sends a new frame. Text from outside passes `clean` before it is drawn."""

from __future__ import annotations

import re
import textwrap
import time
from typing import ClassVar

from rich.cells import cell_len, set_cell_size
from rich.style import Style
from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.coordinate import Coordinate
from textual.geometry import Offset
from textual.layout import Layout, WidgetPlacement
from textual.layouts.horizontal import HorizontalLayout
from textual.message import Message
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Select, Static

from .panels import Paint, caption, clean, num, short

MAX_CHARS = 20000     # per text block: a runaway output must not freeze the screen
WRAP_MIN = 20     # the least width a table column is narrowed to: its cells wrap there
CAP = {"card": 12, "window": 16}   # rows a table shows before it scrolls
EIGHTHS = " ▏▎▍▌▋▊▉"
MIN_BAR = 3                             # the narrowest bar of a meter
HEIGHTS = {"s": 3, "m": 5, "l": 8}      # chart rows when there is room
SMALL = {"s": 2, "m": 3, "l": 5}        # and when there is not
TONES = ("accent", "ok", "warn", "err", "dim")
_DOT = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))   # braille dot bits by [row][column] of a cell

BIG = {   # the large figures: 3 rows, 3 cells wide (a separator is narrower)
    "0": ("┏━┓", "┃ ┃", "┗━┛"), "1": ("╺┓ ", " ┃ ", "╺┻╸"), "2": ("╺━┓", "┏━┛", "┗━╸"), "3": ("╺━┓", " ━┫", "╺━┛"),
    "4": ("╻ ╻", "┗━┫", "  ╹"), "5": ("┏━╸", "┗━┓", "╺━┛"), "6": ("┏━╸", "┣━┓", "┗━┛"), "7": ("╺━┓", "  ┃", "  ╹"),
    "8": ("┏━┓", "┣━┫", "┗━┛"), "9": ("┏━┓", "┗━┫", "╺━┛"), ".": (" ", " ", "▪"), ",": (" ", " ", "▝"), ":": (" ", "▪", "▪"),
    "-": ("   ", "╺━╸", "   "), "+": ("   ", "╺╋╸", "   "), "%": ("o ╱", " ╱ ", "╱ o"), "/": ("  ╱", " ╱ ", "╱  "), " ": ("  ", "  ", "  "),
}
BIG["−"] = BIG["-"]


def clip(s: str) -> str:
    return s if len(s) <= MAX_CHARS else s[:MAX_CHARS] + f"\n[... {len(s) - MAX_CHARS} more characters]"


class Activate(Message):
    """A block was used: its `ref`, the `item` of a buttons block or a tree, the `row` of a table, the `values` of a form (or a table row's cells). A table row or a
    tree item also says what was done (`act`: "click", "open" for a table row double-clicked or entered, "toggle" for a tree item's arrow) and the `rev` of the frame
    it was on (None: the one the window shows now)."""

    def __init__(self, ref, item=None, values=None, row=None, act="click", rev=None):
        super().__init__()
        self.ref, self.item, self.values, self.row, self.act, self.rev = ref, item, values, row, act, rev


class OpenMiniApp(Message):
    """The user asked to open an HTML block in a browser window."""

    def __init__(self, ref):
        super().__init__()
        self.ref = ref


# ---- text drawn for its width ------------------------------------------------------------------------------------------------------
class Drawn(Static):
    """A block that is one rich Text for the width it has: `draw(width, paint)`. `set_block` redraws only when the block changed, and the
    owner calls `redraw()` when the theme does. `roomy` is the window's word that large things fit."""
    btype = ""

    def __init__(self, b, ref=None):
        super().__init__(markup=False, classes="blk")
        self.b, self.ref, self.roomy = b, ref, False

    def accepts(self, b) -> bool:
        return True

    def set_block(self, b):
        if b != self.b:
            self.b = b
            self.redraw()

    def set_roomy(self, roomy: bool):
        if roomy != self.roomy:
            self.roomy = roomy
            self.redraw()

    def redraw(self):
        if self.content_size.width > 0 and self.is_attached:
            self.update(self.draw(self.content_size.width, Paint(getattr(self.app, "ink", None))))

    def on_resize(self, event=None):
        self.redraw()

    def on_mount(self):
        self.redraw()

    def draw(self, width: int, p: Paint) -> Text:
        raise NotImplementedError


def _tone(b, default=None):
    t = b.get("tone")
    return t if t in TONES else default


CELLS = re.compile("[\u2580-\u259f \n]*[\u2580-\u259f][\u2580-\u259f \n]*")      # a picture of block elements: tmk/web/blocks.js has the same rule


class TextBlock(Drawn):
    btype = "text"

    def draw(self, width, p):
        t = p(clip(clean(self.b.get("text", ""))), _tone(self.b))
        t.no_wrap = False      # a text block wraps, but a picture of cells is cut at the edge: its rows must not reflow
        self.set_class(bool(CELLS.fullmatch(t.plain)), "-cells")
        return t


class Notice(Drawn):
    """An image or HTML mini-app that the terminal cannot draw."""

    btype = "image"

    def draw(self, width, p):
        what = f"[image: {clean(self.b.get('alt') or 'no description')}]" if self.b.get("type") == "image" else "[html mini-app]"
        return p(f"{what} open it with --ui")


class HtmlNotice(Horizontal):
    """An HTML mini-app that can be opened in a browser window."""

    btype = "html"

    def __init__(self, b, ref=None):
        super().__init__(classes="blk notice -openable")
        self.b, self.ref = b, ref

    def compose(self):
        yield Static("[html mini-app]", markup=False)
        yield Button("Open", disabled=self.ref is None)

    def accepts(self, b) -> bool:
        return b.get("type") == self.btype

    def set_block(self, b):
        if b != self.b and self.is_attached:
            self.query_one(Static).update("[html mini-app]")
        self.b = b

    def set_roomy(self, roomy: bool):
        pass

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if self.ref is not None:
            self.post_message(OpenMiniApp(self.ref))


def _figure(text: str):
    """(label, figure) when the text ends in something the large font can draw ("CPU 37%" -> "CPU", "37%"), else ("", "")."""
    head, _, last = text.rpartition(" ")
    for label, fig in ((head, last), ("", text)):
        if fig and any(c.isdigit() for c in fig) and all(c in BIG for c in fig):
            return label.strip(), fig
    return "", ""


def big(fig: str) -> list[str]:
    """The three rows of a figure in the large font."""
    return ["".join(BIG[c][r] + " " for c in fig).rstrip() for r in range(3)]


class Display(Drawn):
    btype = "display"

    def draw(self, width, p):
        b = self.b
        text, sub, role = clean(b.get("text", "")), clean(b.get("sub", "")), _tone(b)
        label, fig = _figure(text)
        rows = big(fig) if fig and self.roomy else []
        if rows and max(map(cell_len, rows)) < width:        # one column stays free, so the figure of the next block in a row is not read as its next digit
            lines = ([p(label, "dim")] if label else []) + [p(r, role, True) for r in rows]
        else:
            lines = [p(ln, role, True) for ln in textwrap.wrap(text, max(width, 4)) or [""]]
        lines += [p(ln, "dim") for ln in textwrap.wrap(sub, max(width, 4))]
        for ln in lines:
            ln.align(b.get("align", "left"), width)
        out = Text("\n").join(lines)
        out.no_wrap = True
        return out


# ---- meters ------------------------------------------------------------------------------------------------------------------------
def eighths(value, n: int) -> str:
    """A bar of `n` cells filled to `value` (0..1) in eighth blocks: a value above zero shows at least a sliver."""
    k = round(max(0.0, min(1.0, value)) * n * 8)
    k = max(k, 1) if value and value > 0 else k
    return "█" * (k // 8) + EIGHTHS[k % 8] * (k % 8 > 0)


def _cell(p, m, lw, tw, bw) -> Text:
    """label, a bar of eighth blocks on a track, the text: `C0 ████▌    60%`. On the Omarchy palette the empty part is a darker track; in the
    terminal's own colours (no track colour to pick) it is a thin dim line, so it never looks as bright as the bar."""
    v, role = num(m.get("value")), _tone(m, "accent")
    track = p.ink.get("raised")
    k = round(max(0.0, min(1.0, v)) * bw * 8) if v is not None else 0
    k = max(k, 1) if v else k
    color = p.ink.get(role) if role != "dim" else p.ink.get("dim") or p.ink.get("line")
    bar = Text(no_wrap=True)
    bar.append("█" * (k // 8), Style(color=color, bgcolor=track))
    if k % 8:
        bar.append(EIGHTHS[k % 8], Style(color=p.ink.get(role), bgcolor=track))
    rest = bw - cell_len(bar.plain)
    bar.append(" " * rest if track else "─" * rest, Style(bgcolor=track) if track else Style(dim=True))
    text = clean(m.get("text") or (f"{round(v * 100)}%" if v is not None else "-"))
    text = " " * (tw - cell_len(text)) + text if cell_len(text) <= tw else set_cell_size(text, tw)
    return Text.assemble(p(set_cell_size(clean(m["label"]), lw), "dim"), " ", bar, " ", p(text))


class Meters(Drawn):
    btype = "meters"

    def shape(self, width):
        """The meters, their columns, and the width of a label, a text and a bar."""
        items = [m for m in self.b.get("items", []) if isinstance(m, dict)]
        need_l = min(max((cell_len(clean(m["label"])) for m in items), default=1), 14)
        need_t = max(max((cell_len(clean(m.get("text") or "-")) for m in items), default=3), 4)
        cols = 1
        while -(-len(items) // cols) > 6 and width // (cols + 1) >= max(21, need_l + need_t + 2 + MIN_BAR):   # many meters flow into columns, like btop's cores
            cols += 1
        cw = (width - 2 * (cols - 1)) // cols
        tw = max(min(need_t, cw - 2 - MIN_BAR - min(need_l, 3)), 3)         # the text takes what it needs, then the label, and the bar gets the rest
        lw = max(min(need_l, cw - 2 - MIN_BAR - tw), 0)
        bw = max(cw - lw - tw - 2, MIN_BAR)
        return items, cols, lw, tw, bw

    def draw(self, width, p):
        items, cols, lw, tw, bw = self.shape(width)
        per = -(-len(items) // cols) or 1
        lines = []
        for r in range(per):
            cells = [_cell(p, items[c * per + r], lw, tw, bw) for c in range(cols) if c * per + r < len(items)]
            lines.append(Text("  ").join(cells))
        out = Text("\n").join(lines)
        out.no_wrap = True
        return out


# ---- charts ------------------------------------------------------------------------------------------------------------------------
def _resample(vals, n: int):
    """`vals` stretched or thinned to n points by linear interpolation (None stays a gap)."""
    if not vals:
        return [None] * n
    if len(vals) == 1 or n == 1:
        return [vals[-1]] * n
    out = []
    for k in range(n):
        t = k * (len(vals) - 1) / (n - 1)
        i = min(int(t), len(vals) - 2)
        a, b = vals[i], vals[i + 1]
        out.append(None if a is None or b is None else a + (b - a) * (t - i))
    return out


def plot(series, cols: int, rows: int, lo: float, top: float, fill: bool):
    """Braille cells for the series (lists of numbers or None): 2 x 4 dots a cell, newest right. Returns rows x cols of (bits, series index)."""
    px, ph = 2 * cols, 4 * rows
    cells = [[[0, 0] for _ in range(cols)] for _ in range(rows)]
    span = (top - lo) or 1.0
    for s, vals in enumerate(series):
        prev = None
        for x, v in enumerate(_resample(vals, px)):
            if v is None:
                prev = None
                continue
            h = max(0, min(ph, round((v - lo) / span * ph)))
            ys = range(max(h, 1)) if fill else range(max(min(prev, h) if prev is not None else h, 0), max(prev or 0, h) + 1) if prev is not None else [max(h - 1, 0)]
            prev = h
            for y in ys:
                ty = ph - 1 - min(y, ph - 1)
                cell = cells[ty // 4][x // 2]
                cell[0] |= _DOT[ty % 4][x % 2]
                cell[1] = s
    return cells


def _legend(p, series, width) -> Text:
    out = Text(no_wrap=True)
    for s, ser in enumerate(series):
        vals = [num(v) for v in ser["values"]]
        last = next((v for v in reversed(vals) if v is not None), None)
        out.append("■ ", Style(color=p.series(s)))
        out.append(f"{clean(ser['name'])} {short(last)}   ", Style(dim=True) if not p.ink.get("dim") else Style(color=p.ink["dim"]))
    out.truncate(width, overflow="ellipsis")
    return out


class Chart(Drawn):
    btype = "chart"

    def draw(self, width, p):
        b = self.b
        series = [{"name": s["name"], "values": s["values"]} for s in b.get("series", [])]
        if not series:
            return p("no data", "dim")
        if b.get("kind") == "bar":
            return self.bars(b, series, width, p)
        vals = [[num(v) for v in s["values"]] for s in series]
        flat = [v for ser in vals for v in ser if v is not None]
        lo = min(0.0, min(flat, default=0.0))
        top = num(b.get("max")) or max(flat, default=0.0) or 1.0
        rows = (HEIGHTS if self.roomy else SMALL)[b.get("height", "m")]
        gutter = max(len(short(top)), len(short(lo))) + 1 if width >= 24 else 0
        cells = plot(vals, max(width - gutter, 4), rows, lo, top, fill=len(series) == 1)
        lines = []
        for r, row in enumerate(cells):
            ln = Text(no_wrap=True)
            if gutter:
                ln.append((short(top) if r == 0 else short(lo) if r == rows - 1 else "").rjust(gutter - 1) + " ", Style(color=p.ink.get("dim"), dim=not p.ink.get("dim")))
            for bits, s in row:
                ln.append(chr(0x2800 + bits) if bits else " ", Style(color=p.series(s)) if bits else None)
            lines.append(ln)
        lines.append(_legend(p, series, width))
        labels = [clean(x) for x in b.get("labels", [])]
        span = f"{labels[0]} .. {labels[-1]}" if labels else ""
        if span and lines[-1].cell_len + 1 + cell_len(span) <= width:      # at the right of the legend, when both fit
            lines[-1].append(p(span.rjust(width - lines[-1].cell_len), "dim"))
        out = Text("\n").join(lines)
        out.no_wrap = True
        return out

    @staticmethod
    def bars(b, series, width, p):
        labels = [clean(x) for x in b.get("labels", [])]
        out = []
        for s, ser in enumerate(series):
            vals = [num(v) or 0.0 for v in ser["values"]]
            top = num(b.get("max")) or max((abs(v) for v in vals), default=0) or 1.0
            out.append(p(clean(ser["name"]), "dim"))
            vw = max(len(f"{v:g}") for v in vals) if vals else 0
            lw = max(min(max(map(cell_len, labels), default=0), 16, width - vw - 4 - MIN_BAR), 0)      # `  name bar value`: 4 cells of margin and gaps
            bw = max(width - lw - vw - 4, MIN_BAR)
            for name, v in zip(labels, vals, strict=False):
                out.append(Text.assemble(f"  {set_cell_size(name, lw)} ", Text(eighths(abs(v) / top, bw), Style(color=p.series(s))), f" {v:g}"))
        out = Text("\n").join(out)
        out.no_wrap = True
        return out


# ---- buttons -----------------------------------------------------------------------------------------------------------------------
class Tile(Static):
    """One button of a buttons block: a click, Enter or Space on it uses it, the arrows move to its neighbours. A click does not take the
    focus (the window keeps it, so the keys an app declares go on working)."""
    can_focus = True
    BINDINGS: ClassVar[list] = [Binding("enter,space", "press", show=False), Binding("left", "move(-1, 0)", show=False), Binding("right", "move(1, 0)", show=False),
                Binding("up", "move(0, -1)", show=False), Binding("down", "move(0, 1)", show=False)]

    def __init__(self, item, index):
        super().__init__(Content(clean(item["label"])), markup=False, classes="tile")
        self.index, self.tiles = index, None
        self.set_item(item)

    def set_item(self, item):
        self.update(Content(clean(item["label"])))
        for t in TONES:
            self.set_class(item.get("tone") == t, f"-{t}")

    def focus_on_click(self) -> bool:
        return False

    def on_mouse_down(self, event):      # the pressed look (`.tile.-down`), until the button comes up or the pointer leaves
        self.add_class("-down")

    def on_mouse_up(self, event):
        self.remove_class("-down")

    def on_leave(self, event):
        self.remove_class("-down")

    def on_click(self, event):
        event.stop()
        self.action_press()

    def action_press(self):
        self.tiles.use(self.index)

    def action_move(self, dx: int, dy: int):
        to = self.index + dx + dy * self.tiles.cols
        if 0 <= to < len(self.tiles.tiles):
            self.tiles.tiles[to].focus()


def stack_rows(rows):
    """The placements of `rows` (each the placements of a Horizontal layout of one row), one under another."""
    placements, y = [], 0
    for row in rows:
        placements += WidgetPlacement.translate(row, Offset(0, y))
        y += WidgetPlacement.get_bounds(row).height
    return placements


class WrapLayout(Layout):
    """Children at their own width, from the left, to a new row when the next does not fit. One Horizontal layout puts them all in a line (each is as wide as itself:
    `width: auto`), and the line is cut into rows, each moved back to the left."""
    name = "wrap"

    def arrange(self, parent, children, size, greedy=True):
        parent.pre_layout(self)
        rows, shifts = [], []
        for put in HorizontalLayout().arrange(parent, children, size, False):
            if not rows or put.region.right + put.margin.right - shifts[-1] > size.width:      # (the next one does not fit)
                rows.append([])
                shifts.append(put.region.x - put.margin.left)
            rows[-1].append(put)
        return stack_rows([WidgetPlacement.translate(row, Offset(-shift, 0)) for row, shift in zip(rows, shifts, strict=True)])


class Tiles(Vertical):
    """The buttons block: rows of Tiles, `columns` to a row, an item's `span` of them wide. `align: "left"` gives each its own width, packed from the left and
    wrapping (the columns and spans do not count; up and down do not move between rows), and `variant: "flat"` draws no box until hover or focus. `tight` is the
    window's word on what fits: 0 the look's own height, 1 buttons of one line with a line between the rows, 2 without it."""
    btype = "buttons"

    def __init__(self, b, ref=None):
        self.left = b.get("align") == "left"
        cols, tiles, rows, used = (len(b["items"]) if self.left else min(max(int(b.get("columns") or 1), 1), 12)), [], [], []
        for n, it in enumerate(b["items"]):
            span = min(max(int(it.get("span") or 1), 1), cols)
            if not rows or used[-1] + span > cols:
                rows.append([])
                used.append(0)
            t = Tile(it, n)
            if not self.left:
                t.styles.width = f"{span}fr"
            rows[-1].append(t)
            tiles.append(t)
            used[-1] += span
        for r, u in zip(rows, used, strict=True):
            if u < cols and not self.left:      # a short row keeps the columns of the others
                gap = Static(classes="tgap")
                gap.styles.width = f"{cols - u}fr"
                r.append(gap)
        super().__init__(*(tiles if self.left else [Horizontal(*r, classes="trow") for r in rows]), classes="blk tiles")
        self.b, self.ref, self.roomy, self.tight, self.cols, self.tiles = b, ref, False, 0, cols, tiles
        self.set_class(self.left, "-left")
        self.set_class(b.get("variant") == "flat", "-flat")
        for t in tiles:
            t.tiles = self

    @property
    def layout(self) -> Layout:
        return WrapLayout() if self.left else super().layout

    def accepts(self, b) -> bool:
        return len(b["items"]) == len(self.b["items"]) and b.get("columns") == self.b.get("columns") and (b.get("align") == "left") == self.left \
            and [i.get("span") for i in b["items"]] == [i.get("span") for i in self.b["items"]]

    def set_block(self, b):
        if b != self.b:
            self.b = b
            self.set_class(b.get("variant") == "flat", "-flat")
            for t, it in zip(self.tiles, b["items"], strict=False):
                t.set_item(it)

    def set_roomy(self, roomy: bool):
        self.roomy = roomy
        self.set_class(roomy and not self.tight, "-tall")

    def set_tight(self, tight: int):
        if tight != self.tight:
            self.tight = tight
            self.set_class(tight > 0, "-tight")
            self.set_class(tight == 1, "-apart")
            self.set_roomy(self.roomy)

    def lines(self, tight: int) -> int:
        """The height of the block at each `tight`, whichever it has now (the heights and margins of CSS below)."""
        rows = len({t.region.y for t in self.tiles}) if self.left else len(self.children)
        if tight:
            return rows * (3 - tight)
        flat, plain = self.b.get("variant") == "flat", self.screen.has_class("-plain")
        if plain:
            return rows * (3 if not flat else 2 if self.left and self.roomy else 1)
        return rows * (1 if not self.roomy else 2 if flat or self.left else 4)

    def use(self, index: int):
        self.post_message(Activate(self.ref, item=index))

    def redraw(self):
        pass


# ---- tables, forms, one button -----------------------------------------------------------------------------------------------------
def edge_key(table, event, count: int) -> bool:
    """Home and End of a table with `count` rows: the cursor goes to the first and last one (DataTable's own are a scroll sideways). True when the key was taken."""
    if event.key not in ("home", "end") or not count:
        return False
    event.stop()
    table.move_cursor(row=0 if event.key == "home" else count - 1)
    return True


class Listing(DataTable):
    """What a table block and a tree block share: a list of rows with a cursor, drawn in a window or in a card. In a card the cursor is always drawn, as it always was. In a
    window (`windowed`) it is drawn only while the list has the focus: a list that has none shows just the row `selected` (and a cursor on the first row of a list with no
    selection would look like one), and keeps the room for a horizontal scrollbar, which would otherwise cover its last row."""

    def __init__(self, **kw):
        super().__init__(cursor_type="row", **kw)
        self.cap, self.lines, self.in_window, self.rev_of = CAP["card"], 0, False, lambda: None

    def windowed(self, rev_of):
        """The list of a window: `rev_of()` is the rev of the frame it shows, and the cursor shows only with the focus."""
        self.cap, self.rev_of, self.in_window = CAP["window"], rev_of, True
        self.show_cursor = self.has_focus
        self.fit(self.lines)

    def focus_on_click(self) -> bool:
        return not self.in_window      # (a click gives the focus itself, after it moved the cursor: showing the cursor scrolls to it, and the row under the pointer would go)

    def on_focus(self, event=None):
        if self.in_window:
            self.show_cursor = True

    def on_blur(self, event=None):
        if self.in_window:
            self.show_cursor = False

    @property
    def fills(self) -> bool:
        """`"height": "fill"` in a window: the window gives the list the height its column has left (`Pane.refit`), at least `floor`."""
        return self.in_window and self.b.get("height") == "fill"

    def floor(self) -> int:
        """The least height of a list that fills: its header and two rows (a tree: three), and the scrollbar along the bottom."""
        return min(self.lines, 3) + (1 if self.show_horizontal_scrollbar else 0)

    def fit(self, lines: int):
        """Height for `lines` rows (the header counts), at most `cap`, and one more when the list is wider than its place and has a scrollbar along the bottom. A list that fills
        keeps the height the window gave it."""
        self.lines = lines
        if self.fills:
            self.styles.height = self.styles.height or self.floor()
        else:
            self.styles.height = min(lines, self.cap) + (1 if self.show_horizontal_scrollbar else 0)

    def watch_show_horizontal_scrollbar(self, shown: bool):
        if self.lines:
            self.fit(self.lines)

    def set_block(self, b):
        if b != self.b:
            self.reload(b)

    def set_roomy(self, roomy: bool):
        self.roomy = roomy


class Rows(Listing):
    """A table block: cells are literal text. The first click of a chain runs the one-click callback
    (on_select, or on_row when activate is "click"), the second the double-click one (on_open, or on_row otherwise) for the row the first
    click was on, with the rev the first click saw, as in the browser; Enter runs on_open if there is one, else the one-click callback, and Space the other way round.
    The row `selected` is drawn in bold accent ink (underlined too when the look has no accent), and the cursor goes to it when another row is selected. Home and End go to the first and last row. A new block
    of the same columns refills the table and keeps the cursor row and the scroll position. `rev_of()` is the rev of the frame shown (set by a window)."""
    btype = "table"

    def __init__(self, b, ref=None):
        super().__init__(classes="blk")
        self.ref, self.b, self.roomy, self.seen, self.room = ref, b, False, None, 0
        self.fill(b)
        if b.get("selected") is not None:
            self.cursor_coordinate = Coordinate(b["selected"], 0)

    def fill(self, b):
        """The columns are made again from the cells, each as wide as its widest cell, the widest narrowed (to WRAP_MIN at least) when together they are wider than the pane: a long
        cell wraps, and its row is as tall as it needs, instead of being cut at the edge."""
        p = Paint(getattr(self.app, "ink", None) if self.is_attached else None)
        heads = [Text(clean(c)) for c in b["columns"]]
        rows = [[self.cell(c, p) if i == b.get("selected") else Text(clean(c)) for c in row] for i, row in enumerate(b["rows"])]
        self.natural = [max([h.cell_len, 1, *(r[k].cell_len for r in rows if k < len(r))]) for k, h in enumerate(heads)]
        widths = self.squeeze(self.natural, self.room)
        self.clear(columns=True)
        for h, w in zip(heads, widths, strict=True):
            self.add_column(h, width=w)
        for i, row in enumerate(rows):
            self.add_row(*row, height=None, key=str(i))
        self.fit(len(rows) + 1)
        self.call_after_refresh(self.fit_wrapped)

    def squeeze(self, natural, room):
        """Column widths for `room` cells: the natural ones, and when they do not fit the widest column gives up what is over (never below WRAP_MIN)."""
        widths, over = list(natural), sum(natural) + 2 * self.cell_padding * len(natural) - room
        while room > 0 and over > 0:
            i = max(range(len(widths)), key=widths.__getitem__)
            cut = min(over, widths[i] - WRAP_MIN)
            if cut <= 0:
                break
            widths[i] -= cut
            over -= cut
        return widths

    def fit_wrapped(self):
        """The height of the rows after they wrapped (the header counts): known only once the table has laid them out."""
        if self.is_attached and self.virtual_size.height != self.lines:
            self.fit(self.virtual_size.height)

    def on_resize(self, event=None):
        """The pane has another width: the columns are made again for it when they would come out otherwise."""
        self.room = self.scrollable_content_region.width
        if self.squeeze(self.natural, self.room) != [c.width for c in self.columns.values()]:
            self.reload(self.b)

    @staticmethod
    def cell(c, p):
        t = p(clean(c), "accent", True)
        if p.ink.get("accent") is None:      # no colour to tell it by: underline
            t.style += Style(underline=True)
        return t

    def on_mount(self):
        self.redraw()

    def redraw(self):
        """The theme changed: the selected row is drawn in the new ink."""
        if self.b.get("selected") is not None:
            self.reload(self.b)

    def accepts(self, b) -> bool:
        return b["columns"] == self.b["columns"]

    @staticmethod
    def chosen(b):
        """What is selected, wherever its row is now: the id, or the index when the rows have no ids."""
        at = b.get("selected")
        return b["ids"][at] if at is not None and b.get("ids") else at

    def reload(self, b):
        row, top, was, at = self.cursor_row, self.scroll_y, self.b.get("selected"), b.get("selected")
        other = self.chosen(b) != self.chosen(self.b)
        self.b = b
        self.clear()
        self.fill(b)
        if b["rows"]:
            self.move_cursor(row=min(row, len(b["rows"]) - 1), animate=False)
        self.scroll_to(y=top, animate=False)
        if at is not None and (other or row == was):      # another row is selected, or the cursor was on it and it moved: the cursor goes there. A cursor
            # that the person took elsewhere stays when the rows only turn round
            self.move_cursor(row=at, scroll=False)      # (its own scroll goes to the old row first; the cursor scrolls to the new one if it is out of sight)
        if at is None or not other:      # the cursor brings its row into sight after the next refresh: not when the person scrolled away from it
            self.call_after_refresh(self.scroll_to, y=top, animate=False)

    def live(self) -> bool:
        return any(self.b.get(k) for k in ("on_row", "on_select", "on_open"))

    def activate(self, i, open, rev=None, row=None):
        row = self.b["rows"][i] if row is None else row
        self.post_message(Activate(self.ref, values={**{str(k): v for k, v in enumerate(row)}, **dict(zip(self.b["columns"], row, strict=False))},
                                   row=i, act="open" if open else "click", rev=self.rev_of() if rev is None else rev))

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        event.stop()      # Enter (on_click takes the clicks)
        i = int(event.row_key.value)
        if i < len(self.b["rows"]) and self.live():      # a frame may have taken the row away since the key
            self.activate(i, "on_open" in self.b)

    def on_key(self, event):
        if edge_key(self, event, len(self.b["rows"])):
            return
        if event.key == "space" and self.live() and self.b["rows"]:
            event.stop()
            self.activate(self.cursor_row, "on_select" not in self.b)

    def on_click(self, event):
        meta = event.style.meta
        i = meta.get("row", -1) if meta else -1
        if not self.live() or not 0 <= i < len(self.b["rows"]):
            self.focus()
            return      # the header, and a table that calls nothing: the base class
        event.prevent_default()
        event.stop()
        self.move_cursor(row=i, scroll=False)      # the row is in sight: the list stays where it is under the pointer
        self.focus()
        one, two = "on_select" in self.b or self.b.get("activate") == "click", "on_open" in self.b or bool(self.b.get("on_row")) and self.b.get("activate") != "click"
        seen, self.seen = self.seen, None
        if event.chain == 2:      # the row the person first pointed at, on the frame they saw; nothing when the first click was not on this table
            if two and seen and time.monotonic() - seen[3] < 1:
                self.activate(seen[0], True, seen[2], seen[1])
        elif event.chain < 2:
            self.seen = (i, self.b["rows"][i], self.rev_of(), time.monotonic())
            if one:
                self.activate(i, False)


# the icon of a tree item as one plain cell wide glyph, by the names of ui_schema.TREE_ICONS (the page draws each as an SVG: tmk/web/blocks.js)
GLYPHS = {"folder": "■", "folder-open": "□", "file": "▪", "text": "≡", "image": "▣", "audio": "♪", "video": "▶", "code": "{", "archive": "▤", "app": "◆", "home": "⌂",
          "star": "★", "search": "◎", "settings": "☼", "trash": "×", "warning": "!"}


class Tree(Listing):
    """A tree block: one column of rows (indent, an arrow for a parent, the item's icon glyph, its label) in a table that has no header. The app keeps what is open
    (the frame holds only the items in sight), so a click on the arrow only asks. The row `selected` is drawn in bold accent ink as a table's, and the cursor goes
    to it when another item is selected. The keys are those of the WAI-ARIA tree pattern: Up, Down, Home, End move the cursor only; Enter and Space act on the item
    (`act`: "click", or "toggle" when there is no on_click and the item is a parent); Right opens a shut parent, else goes to the first child; Left shuts an open parent,
    else goes to the parent. A click on the arrow toggles, one on the rest of the row acts as Enter does. A new block keeps the cursor on the same id (else on the
    nearest item above it) and the scroll position. `rev_of()` is the rev of the frame shown (set by a window)."""
    btype = "tree"

    def __init__(self, b, ref=None):
        super().__init__(show_header=False, cell_padding=0, classes="blk")
        self.ref, self.b, self.roomy, self.width, self.placed = ref, b, False, 0, False
        self.fill(b)

    def line(self, it, width, p=None, icons=False):
        """The text of an item: indent, arrow, icon, label, cut to `width` and padded to it, so that the cursor's bar covers the row."""
        parent, glyph = "expanded" in it, GLYPHS.get(it.get("icon"), "")
        t = f"{'▾' if it.get('expanded') else '▸'} " if parent else ""
        t += f"{glyph + ' ' if glyph else '  ' if icons else ''}{clean(it['label'])}"      # (when another item has an icon, one with none leaves its place, so the labels line up)
        text = Text.assemble("  " * it.get("depth", 0) + ("" if parent else "  "), Rows.cell(t, p) if p is not None else t)      # (a leaf has no arrow, and the indent and the arrow's place have no style: an underline would run in from the edge)
        text.truncate(max(width, 1), overflow="ellipsis")
        return Text.assemble(text, " " * (width - text.cell_len))

    def fill(self, b):
        self.width = self.scrollable_content_region.width if self.is_attached else 0
        self.clear(columns=True)
        self.add_column("", width=max(self.width, 1))
        p = Paint(getattr(self.app, "ink", None) if self.is_attached else None)
        icons = any(it.get("icon") in GLYPHS for it in b["items"])
        for i, it in enumerate(b["items"]):
            self.add_row(self.line(it, self.width, p if i == b.get("selected") else None, icons), key=str(i))
        self.fit(len(b["items"]) or 1)

    def on_mount(self):
        self.redraw()

    def on_resize(self, event=None):
        if self.scrollable_content_region.width != self.width:
            self.reload(self.b)

    def redraw(self):
        self.reload(self.b)

    def accepts(self, b) -> bool:
        return True

    @staticmethod
    def chosen(b):
        """The id of the selected item, wherever it is now (None: none is)."""
        at = b.get("selected")
        return b["items"][at]["id"] if at is not None else None

    def reload(self, b):
        """The items of `b`, the cursor on the item it was on (else on the nearest one above it that is still there, else the first), the scroll where it was; the cursor goes to the
        selected item when another one is selected now."""
        old, row, top, seen = self.b["items"], self.cursor_row, self.scroll_y, self.size.height > 0      # (before it has a size, a cursor would scroll a view of no height)
        other = self.chosen(b) != self.chosen(self.b) or seen and not self.placed      # (the first time it has a size, the cursor goes to the selected item)
        self.placed = self.placed or seen
        self.b = b
        self.fill(b)
        now = {it["id"]: n for n, it in enumerate(b["items"])}
        at = b.get("selected")
        if b["items"]:
            keep = next((now[old[n]["id"]] for n in range(min(row, len(old) - 1), -1, -1) if old[n]["id"] in now), 0) if old else 0
            self.move_cursor(row=keep, animate=False, scroll=seen)
            if not seen:
                return
            self.scroll_to(y=top, animate=False)
            if at is not None and other:      # another item is selected: the cursor goes there (and scrolls to it if it is out of sight)
                self.move_cursor(row=at)
        if not other:      # the cursor brings its row into sight after the next refresh: not when the person scrolled away from it
            self.call_after_refresh(self.scroll_to, y=top, animate=False)

    def act(self, i, act):
        """What the item's own callback is: `act`, or the one Enter and a click do: "click" with an on_click, else "toggle" of a parent that has an on_toggle. Posts it."""
        it = self.b["items"][i]
        if act is None:
            act = "click" if self.b.get("on_click") else "toggle" if self.b.get("on_toggle") and "expanded" in it else None
        if act and self.b.get("on_" + act) and (act == "click" or "expanded" in it):
            self.post_message(Activate(self.ref, item=i, act=act, rev=self.rev_of()))

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        event.stop()      # Enter
        if int(event.row_key.value) < len(self.b["items"]):
            self.act(int(event.row_key.value), None)

    def on_key(self, event):
        items, i = self.b["items"], self.cursor_row
        if not items or i >= len(items):
            return
        it, depth = items[i], items[i].get("depth", 0)
        if event.key == "space":
            event.stop()
            self.act(i, None)
        elif edge_key(self, event, len(items)):      # the first and last item
            pass
        elif event.key in ("right", "left"):
            event.stop()
            if event.key == "right":
                if it.get("expanded") is False:
                    self.act(i, "toggle")
                elif it.get("expanded") and i + 1 < len(items) and items[i + 1].get("depth", 0) > depth:
                    self.move_cursor(row=i + 1)
            elif it.get("expanded"):
                self.act(i, "toggle")
            else:
                parent = next((n for n in range(i - 1, -1, -1) if items[n].get("depth", 0) < depth), None)
                if parent is not None:
                    self.move_cursor(row=parent)

    def on_click(self, event):
        meta = event.style.meta
        i = meta.get("row", -1) if meta else -1
        if not 0 <= i < len(self.b["items"]):
            self.focus()
            return
        event.prevent_default()
        event.stop()
        self.move_cursor(row=i, scroll=False)      # the row is in sight: the list stays where it is under the pointer
        self.focus()
        depth = self.b["items"][i].get("depth", 0)
        self.act(i, "toggle" if 2 * depth <= event.x < 2 * depth + 2 and "expanded" in self.b["items"][i] and self.b.get("on_toggle") else None)


class Btn(Button):
    """A button block."""
    btype = "button"

    def __init__(self, b, ref=None):
        super().__init__(caption(b["label"]), compact=True, classes="blk")
        self.b, self.ref, self.roomy = b, ref, False
        self.styles.width = "auto"      # one button is as wide as its label and stands at the left, as it always did

    def accepts(self, b) -> bool:
        return True

    def set_block(self, b):
        if b != self.b:
            self.b = b
            self.label = caption(b["label"])

    def set_roomy(self, roomy: bool):
        self.roomy = roomy

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        self.post_message(Activate(self.ref))


class Form(Vertical):
    """Fields and one submit button; `values()` is what the callback template is filled from."""
    btype = "form"

    def __init__(self, b, ref):
        super().__init__(classes="form blk")
        self.ref, self.fields, self.b, self.roomy = ref, {}, b, False
        for f in b["fields"]:
            kind, val = f.get("type", "text"), f.get("value")
            if kind == "checkbox":
                w = Checkbox(Content(clean(f.get("label") or f["name"])), bool(val), compact=True)
            elif kind == "select":
                opts = [clean(o) for o in f["options"]]
                w = Select([(Text(o), o) for o in opts], allow_blank=False, compact=True,
                           value=clean(val) if clean(val) in opts else opts[0])
            else:
                w = Input("" if val is None else clean(val), type="number" if kind == "number" else "text", compact=True)
            self.fields[f["name"]] = (kind, w)

    def compose(self):
        for f in self.b["fields"]:
            kind, w = self.fields[f["name"]]
            if kind != "checkbox":
                yield Label(Content(clean(f.get("label") or f["name"])))
            yield w
        yield Button(caption(self.b.get("submit_label") or "Submit"), compact=True)

    @staticmethod
    def shape(b):
        return [(f["name"], f.get("type", "text"), tuple(f.get("options") or ()), f.get("label")) for f in b["fields"]]

    def accepts(self, b) -> bool:
        return self.shape(b) == self.shape(self.b)

    def set_block(self, b):
        """A field takes the value the app now says only when that changed since the last frame and the user is not typing in it."""
        old = {f["name"]: f.get("value") for f in self.b["fields"]}
        for f in b["fields"]:
            kind, w = self.fields[f["name"]]
            if f.get("value") != old[f["name"]] and not w.has_focus and kind in ("text", "number"):
                w.value = "" if f.get("value") is None else clean(f["value"])
        self.b = b

    def clear_unset(self, b):
        """The form was sent and the app took it: a text or number field whose block (the frame's) says no value is empty again. The focus stays."""
        for f in b["fields"]:
            kind, w = self.fields[f["name"]]
            if f.get("value") is None and kind in ("text", "number"):
                w.value = ""

    def set_roomy(self, roomy: bool):
        self.roomy = roomy

    def values(self) -> dict:
        out = {}
        for name, (kind, w) in self.fields.items():
            v = w.value
            if kind == "number":
                v = int(v) if re.fullmatch(r"-?\d+", v or "") else float(v) if re.fullmatch(r"-?\d*\.\d+", v or "") else ""
            out[name] = "" if kind == "select" and not isinstance(v, str) else v
        return out

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        self.post_message(Activate(self.ref, values=self.values()))

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self.post_message(Activate(self.ref, values=self.values()))


def image_block(b, ref=None):
    """An image block: a picture where the terminal draws them, else the notice."""
    from . import tui_images  # late: it builds on this module
    return tui_images.image_block(b, ref)


def make_card(ev) -> Vertical:
    """The widgets of a `ui` event as one bordered card, for the transcript and the canvas alike. Raises on a payload it cannot show."""
    p, uid = ev.get("payload") or {}, ev.get("ui")
    card = Vertical(*[BUILDERS[b["type"]](b, (uid, i)) for i, b in enumerate(p.get("blocks", []))], classes="ui")
    card.border_title = clean(p.get("title", "ui")) + (f"  (pinned as {clean(ev['pinned'])})" if ev.get("pinned") else "")
    return card


BUILDERS = {"text": TextBlock, "display": Display, "meters": Meters, "chart": Chart, "buttons": Tiles, "table": Rows, "form": Form, "button": Btn,
            "image": image_block, "html": HtmlNotice, "tree": Tree}

CSS = """
.blk { width: 1fr; height: auto; }
.blk.-cells { text-wrap: nowrap; text-overflow: clip; }
Tree { scrollbar-gutter: stable; }
.trow { height: auto; }
.tile { height: 1; margin: 0 1 0 0; content-align: center middle; text-align: center; background: $tmk-raised; color: $tmk-fg; text-style: $tmk-tile-style; }
.tgap { height: 1; }
.tile:hover { background: $tmk-line; text-style: $tmk-tile-style; }
.tile:focus { background: $tmk-chip-bg; color: $tmk-chip-fg; text-style: $tmk-tile-focus; }
.tile.-accent { color: $tmk-accent; }
.tile.-ok { color: $tmk-ok; }
.tile.-warn { color: $tmk-warn; }
.notice.-openable { height: 1; }
.notice.-openable > Static { width: auto; content-align: left middle; }
.notice.-openable > Button { height: 1; min-height: 1; max-height: 1; min-width: 0; padding: 0; border: none; margin: 0 0 0 1; }
.tile.-err { color: $tmk-err; }
.tile.-dim { color: $tmk-dim; text-style: $tmk-dim-style; }
.tiles.-tall .tile { height: 3; }
.tiles.-tall .trow { margin-bottom: 1; }
.tiles.-left .tile { width: auto; padding: 0 1; }
.tiles.-left.-tall .tile { margin: 0 1 1 0; height: 1; }
.tiles.-apart .trow { margin-bottom: 1; }
.tiles.-apart.-left .tile { margin: 0 1 1 0; }
/* flat: the label alone on the column's own background; hover is a faint fill, pressed a stronger one, focus the same bar as a boxed tile has */
.tiles.-flat .tile { background: transparent; }
.tiles.-flat .tile:hover { background: $tmk-raised; }
.tiles.-flat .tile.-down { background: $tmk-line; }
.tiles.-flat .tile:focus { background: $tmk-chip-bg; }
.tiles.-flat.-tall .tile { height: 1; }
.tile.-down { background: $tmk-line; }
/* the terminal's own colours have no raised shade to fill a tile with, and a reverse bar is no tile: a bordered box, whose label is the default colour on
   the default background and the border the one grey the lines have, shows on a dark and on a light terminal alike */
Screen.-plain .tile { height: 3; border: round $tmk-line; padding: 0; }
Screen.-plain .tile:hover { background: $tmk-raised; border: round $tmk-fg; }
Screen.-plain .tile:focus { border: heavy $tmk-fg; }
Screen.-plain .tgap { height: 3; }
Screen.-plain .tiles.-tall .trow { margin-bottom: 0; }
Screen.-plain .tiles.-left.-tall .tile { height: 3; margin: 0 1 0 0; }
Screen.-plain .tiles.-flat .tile { height: 1; border: none; }
Screen.-plain .tiles.-flat.-left.-tall .tile { height: 1; margin: 0 1 1 0; }
Screen.-plain .tiles.-flat .tile:hover { background: ansi_default; text-style: underline; }
Screen.-plain .tiles.-flat .tile.-down { text-style: underline reverse; }
Screen.-plain .tiles.-flat .tile:focus { text-style: $tmk-tile-focus; }
Screen.-plain .tiles.-flat .tgap { height: 1; }
Screen.-plain .tiles.-tight .tile { height: 1; border: none; }
Screen.-plain .tiles.-tight.-left .tile { padding: 0 2; }
Screen.-plain .tiles.-tight.-left.-flat .tile { padding: 0 1; }
Screen.-plain .tiles.-tight .tgap { height: 1; }
"""
