"""What the terminal cockpit's F-key panels show: pure functions (data + width + ink -> rich Text) and the few widgets that hold them.

`ink` is a dict of colour roles (bg surface raised line fg dim accent on_accent err ok warn, and "series": chart colours):
`tmk.theme.Theme.ink` on Omarchy, PLAIN_INK elsewhere, where a role is a terminal ANSI colour name or None (the terminal owns the
palette). Text from outside goes through clean(). A renderer never returns a line wider than `width`, and a missing or odd value shows
as "-", never as an exception."""

from __future__ import annotations

import math
import re
import textwrap
from typing import ClassVar

from rich.cells import cell_len
from rich.style import Style
from rich.text import Text
from textual.binding import Binding
from textual.containers import Vertical
from textual.content import Content
from textual.geometry import Region
from textual.message import Message
from textual.widgets import Button, Static

CANVAS_MAX = 8      # drawn UIs the canvas keeps
SPIN = "|/-\\"          # a spinner that draws in any terminal: the busy bar's and a running call's
PLAIN_INK = {"bg": None, "surface": None, "raised": None, "line": "bright_black", "fg": None, "dim": None, "accent": None,
             "on_accent": None, "err": "red", "ok": "green", "warn": "yellow",
             "series": ("cyan", "magenta", "yellow", "green", "blue", "red", "bright_cyan", "bright_magenta")}
_ESC = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[PX^_][^\x1b]*\x1b\\|\x1b.?")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


# ---- plain values -------------------------------------------------------------------------------------------------------------
def clean(v) -> str:
    """Text from the kernel, a brain or a payload, made safe for a terminal: escape sequences and control characters go,
    and it is only ever shown as a literal (Text/Content), never parsed as markup."""
    return _CTRL.sub("", _ESC.sub("", str(v)).replace("\t", "    ").replace("\r\n", "\n").replace("\r", "\n"))


def fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.1f}"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}"
    if isinstance(v, (list, tuple, set)):
        return clean(", ".join(map(str, v)) or "none")
    if isinstance(v, dict):
        if "ok" in v:   # a POST verdict: "ok (0.4 s)", or why it failed
            s = v.get("seconds")
            took = f" ({s:.1f} s)" if isinstance(s, (int, float)) and not isinstance(s, bool) else ""
            return "ok" + took if v["ok"] else "FAILED" + (f": {clean(v['why'])}" if v.get("why") else "")
        return clean(" ".join(f"{k}={x}" for k, x in v.items()) or "-")
    return clean(v)


def num(v):
    """v as a finite float, else None (a bool is not a number here)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def short(v) -> str:
    """1234 -> 1.2k, 48_200_000 -> 48.2M; "-" for None and anything that is not a number."""
    n = num(v)
    if n is None:
        return "-"
    x, i = abs(n), 0
    while x >= 999.95 and i < 4:
        x, i = x / 1000, i + 1
    sign = "-" if n < 0 else ""
    if i == 0:
        return f"{sign}{x:.0f}" if x >= 99.95 or x == int(x) else f"{sign}{x:.1f}"
    return f"{sign}{x:.1f}".replace(".0", "") + "kMGT"[i - 1]


# ---- colour roles -------------------------------------------------------------------------------------------------------------
def palette(ink=None) -> dict[str, str]:
    """The `$tmk-*` CSS variables of the app: the themed ink, or (None) the terminal's own colours with today's reverse bars."""
    if ink is None:
        return {"tmk-bg": "ansi_default", "tmk-fg": "ansi_default", "tmk-dim": "ansi_default", "tmk-dim-style": "dim",
                "tmk-line": "ansi_bright_black",
                "tmk-accent": "ansi_default", "tmk-on-accent": "ansi_default", "tmk-err": "ansi_red", "tmk-ok": "ansi_green",
                "tmk-warn": "ansi_yellow", "tmk-brain": "ansi_default", "tmk-bar-bg": "ansi_default", "tmk-bar-style": "reverse",
                "tmk-chip-bg": "ansi_default", "tmk-chip-fg": "ansi_default", "tmk-chip-style": "bold reverse",
                "tmk-raised": "ansi_default", "tmk-surface": "ansi_default", "tmk-tile-style": "bold", "tmk-tile-focus": "bold reverse"}
    return {"tmk-bg": ink["bg"], "tmk-fg": ink["fg"], "tmk-dim": ink["dim"], "tmk-dim-style": "none",
            "tmk-line": ink["line"], "tmk-accent": ink["accent"],
            "tmk-on-accent": ink["on_accent"], "tmk-err": ink["err"], "tmk-ok": ink["ok"], "tmk-warn": ink["warn"],
            "tmk-brain": ink["series"][1] if len(ink["series"]) > 1 else ink["accent"], "tmk-bar-bg": ink["raised"],
            "tmk-bar-style": "none", "tmk-chip-bg": ink["accent"], "tmk-chip-fg": ink["on_accent"], "tmk-chip-style": "bold",
            "tmk-raised": ink["raised"], "tmk-surface": ink["surface"], "tmk-tile-style": "bold", "tmk-tile-focus": "bold underline"}


class Paint:
    """Text in the colour of a role: paint("label", "dim"). In the terminal's own colours "dim" is the dim attribute: bright black, the
    usual grey, is close to the background in some palettes (Solarized)."""

    def __init__(self, ink):
        self.ink = ink or PLAIN_INK

    def __call__(self, text, role=None, bold=False) -> Text:
        color = self.ink.get(role) if role else None
        return Text(text, style=Style(color=color, bold=bold or None, dim=(role == "dim" and color is None) or None), no_wrap=True)

    def series(self, i):
        s = self.ink.get("series") or PLAIN_INK["series"]
        return s[i % len(s)]


def finish(lines, width) -> Text:
    out = []
    for ln in lines:
        ln.no_wrap = True
        ln.truncate(max(width, 1), overflow="ellipsis")
        out.append(ln)
    return Text("\n").join(out)


def _title(p, title, hint, width) -> list[Text]:
    gap = max(width - cell_len(title) - cell_len(hint), 2)
    return [Text.assemble(p(title, "accent", True), p(" " * gap + hint if hint else "", "dim")), Text("")]


def _heading(p, title, right="", width=0) -> Text:
    gap = max(width - cell_len(title) - cell_len(right), 2)
    return Text.assemble(p(title, "fg", True), p(" " * gap + right if right else "", "dim"))


def _wrap(p, text, width, role="dim", indent="") -> list[Text]:
    return [p(ln, role) for ln in textwrap.wrap(clean(text), max(width, 8), initial_indent=indent, subsequent_indent=indent) or [""]]


def _pairs(p, rows, width, keyw=None, key_role="accent") -> list[Text]:
    """`key  description` rows; a long description wraps under itself."""
    keyw = min(max((cell_len(k) for k, _ in rows), default=0), keyw or 20, max(width // 2 - 1, 4))
    room, out = max(width - keyw - 2, 8), []
    for k, d in rows:
        k = k if cell_len(k) <= keyw else k[:keyw]
        parts = textwrap.wrap(d, room) or [""]
        for n, part in enumerate(parts):
            out.append(Text.assemble(p(f"{k:<{keyw}}" if n == 0 else " " * keyw, key_role, True), "  ", p(part)))
    return out


# ---- F1 help ------------------------------------------------------------------------------------------------------------------
HELP_ROWS = (
    ("Function keys", (("F1", "this help"), ("F2", "the telemetry app: tokens, speed, brains, latency"),
                       ("F3", "canvas: the UIs drawn this session, and the pinned ones"), ("F4", "the brains app: their scorecard"),
                       ("F5", "the layers app: each layer and what it offers"), ("F6", "apps: open one (with a desktop); F7-F9 can open an app or a pin"),
                       (":app calls", "watch a brain work: prompt, thinking, answer, checks (also while it works); a key in /etc/keys gives it one"),
                       ("F10", "leave, even with text on the line"),
                       ("Esc", "close the open panel (it ends a history search first)"),
                       ("PgUp PgDn", "scroll the open panel, else the transcript"))),
    ("Windows", (("mouse", "click focuses and raises; drag the title to move, the corner to resize; the marks in the border maximize and close"),
                 ("Ctrl+Left Right", "snap to the left / right half"), ("Ctrl+Up", "maximize, again to restore"),
                 ("Ctrl+Down", "restore, then minimize"), ("Ctrl+T", "tile all windows"), ("Ctrl+N", "next window"),
                 ("Ctrl+W", "close the window"), ("Esc", "back to the prompt"),
                 ("keys of an app", "go to the app while its window has the focus"))),
    ("Editing", (("Enter", "send the text"), ("Shift+Enter  Alt+Enter  Ctrl+J", "add a line; the prompt grows with its text, then scrolls"),
                 ("Left Right Home End", "move on the line"), ("Ctrl+A  Ctrl+E", "start / end of the line"),
                 ("Ctrl+W", "delete the word before the cursor"), ("Ctrl+U  Ctrl+K", "delete to the start / to the end of the line"),
                 ("Tab", "complete a command, a path or a pin name"),
                 ("paste", "keeps every line; a big one shows as [Pasted text #1 +40 lines] and is sent in full; Backspace removes it whole"))),
    ("History", (("Up Down", "move in the text while there is a line above / below, else older / newer entry; the unsent text is kept"),
                 ("Ctrl+P  Ctrl+N", "always older / newer entry"),
                 ("Ctrl+R", "search: type, Ctrl+R again for an older match, Enter takes it, Esc cancels"))),
    ("Attachments", (("@path", "attach an image or a text file (up to 10 MB) to a line for a brain; `@someone` stays plain text"),
                     ("Ctrl+V", "paste the clipboard's picture as [Image #1], attached like @path (wl-paste, xclip, pngpaste or osascript); text is pasted as text"))),
    ("Ctrl+C", (("selection", "copies it (Shift+drag uses the terminal's own selection)"), ("a turn runs", "cancels it"),
                ("otherwise", "clears the line; twice on an empty line leaves, like Ctrl+D"))),
)


def _cockpit_rows(text):
    """The cockpit's own HELP as prose lines and (key, description) pairs: its columns are two or more spaces apart."""
    rows = []
    for ln in str(text).splitlines():
        parts = re.split(r"\s{2,}", ln.strip())
        if ln[:1] in (":", "C") and len(parts) % 2 == 0:
            rows += [("pair", parts[i], parts[i + 1]) for i in range(0, len(parts), 2)]
        elif ln.strip():
            rows.append(("prose", clean(ln.strip()), ""))
    return rows


def help_text(width, ink, cockpit_help="") -> Text:
    p = Paint(ink)
    lines = _title(p, "Help", "Esc closes", width)
    for title, rows in HELP_ROWS:
        lines += [_heading(p, title), *_pairs(p, rows, width), Text("")]
    if cockpit_help:
        lines.append(_heading(p, "Typed commands"))
        rows = _cockpit_rows(cockpit_help)
        prose = [r[1] for r in rows if r[0] == "prose"]
        lines += [t for s in prose for t in _wrap(p, s, width, "fg")]
        lines += _pairs(p, [(r[1], r[2]) for r in rows if r[0] == "pair"], width, key_role="accent")
    return finish(lines, width)


def _state(p, res, what):
    """The one dim line of a panel whose data is still loading or could not be read, else None."""
    if res is None:
        return p(f"reading {what}...", "dim")
    if res[0] != "ok":
        return p(f"{what}: {clean(res[1])}", "dim")
    return None


# ---- widgets ------------------------------------------------------------------------------------------------------------------
class TextPanel(Static):
    """A panel that is one rich Text drawn for its own width: `draw(width)` is called again on every resize and refresh_text()."""

    def __init__(self, draw):
        super().__init__(markup=False, classes="body")
        self.draw = draw

    def refresh_text(self):
        if self.content_size.width > 0:
            self.update(self.draw(self.content_size.width))

    def on_resize(self, event=None):
        self.refresh_text()


def caption(label) -> Content:
    return Content(f"< {clean(label)} >")   # plain text, so a button is a button without borders or colour


class Canvas(Vertical):
    """The drawn UIs of this session as live cards (newest first, the last CANVAS_MAX), and the pinned ones as buttons that open them.
    `build(ev)` makes a card with the builders of the transcript; one card per `view`, else per ui."""

    def __init__(self, build, events, pins, ink):
        super().__init__(classes="canvas")
        self.build, self.events, self.pins, self.ink, self.cards, self.ready = build, list(events), pins, ink, {}, False

    def compose(self):
        yield Static(id="ctitle", markup=False)
        yield Static(id="cempty", markup=False)
        yield Static(id="cpins", markup=False)
        yield Vertical(id="pinbtns")
        yield Vertical(id="cards")

    def on_mount(self):
        p = Paint(self.ink)
        self.query_one("#ctitle", Static).update(p("Canvas", "accent", True))
        self.query_one("#cempty", Static).update(p("Nothing drawn yet. Ask a brain for a chart, a table or a form: it shows here.", "dim"))
        self.ready = True
        for ev in self.events:
            self.add(ev)
        self.set_pins(self.pins)

    def add(self, ev):
        """A ui event: its card goes on top, replacing an older one of the same view; only the newest CANVAS_MAX stay."""
        if not self.ready:   # an event between creating the panel and mounting it
            return self.events.append(ev)
        key = ev.get("view") or ev.get("ui")
        if (old := self.cards.pop(key, None)) is not None:
            old.remove()
        try:
            card = self.build(ev)
        except Exception:   # noqa: BLE001 - one odd payload must not empty the canvas
            return
        cards = self.query_one("#cards", Vertical)
        cards.mount(card, before=0 if cards.children else None)
        self.cards[key] = card
        for k in list(self.cards)[:-CANVAS_MAX]:
            self.cards.pop(k).remove()
        self.query_one("#cempty", Static).display = False

    def set_pins(self, res):
        """res: None (reading), ("ok", names) or ("err", why): a button per pinned name."""
        self.pins = res
        p, box = Paint(self.ink), self.query_one("#pinbtns", Vertical)
        wanted = [clean(n) for n in res[1]] if res is not None and res[0] == "ok" else []
        label = self.query_one("#cpins", Static)
        label.display = res is None or res[0] != "ok" or bool(wanted)
        label.update(_state(p, res, "pinned UIs") or p("Pinned UIs, press one to open it", "dim"))
        if [getattr(b, "pin", None) for b in box.children] != wanted:
            box.remove_children()
            for name in wanted:
                b = Button(caption(name), compact=True, classes="pinbtn")
                b.pin = name
                box.mount(b)


# ---- F6 apps ------------------------------------------------------------------------------------------------------------------
def app_rows(apps, pins, opened=(), minimized=()) -> list[dict]:
    """The rows of the Apps panel from `Desktop.apps()` and the pinned names: {"name" (what `Desktop.open` takes), "title", "key", "about", "state"}."""
    rows = []
    for a in apps or []:
        if isinstance(a, dict) and a.get("name"):
            state = "minimized" if a["name"] in minimized else "open" if a.get("open") else "installed" if a.get("installed") else "not installed"
            rows.append({"name": a["name"], "title": a.get("title") or a["name"], "key": (a.get("key") or "").upper(), "about": a.get("about") or "",
                         "state": state})
    for n in pins or []:
        ref = f"pin:{n}"
        rows.append({"name": ref, "title": str(n), "key": "", "about": "a pinned UI", "state": "minimized" if ref in minimized else "open" if ref in opened else ""})
    return rows


def apps_text(rows, cursor, width, ink) -> tuple[Text, list[int]]:
    """The Apps panel: a title and two lines an app (its name, key and state, then what it is for); the cursor row is a chip. Also the
    line each row starts at, for clicks and scrolling."""
    p, starts = Paint(ink), []
    lines = _title(p, "Apps", "Enter opens, Esc closes", width)
    if not rows:
        return finish(lines + [p("no apps yet", "dim")], width), starts
    for n, r in enumerate(rows):
        starts.append(len(lines))
        on = n == cursor
        head = f"{'>' if on else ' '} {clean(r['title'])}"
        tail = "  ".join(x for x in (clean(r["key"]), clean(r["state"])) if x)
        gap = max(width - cell_len(head) - cell_len(tail), 2)
        lines.append(Text.assemble(p(head, "accent" if on else None, True), p(" " * gap), p(tail, "ok" if r["state"] in ("open", "minimized") else "dim")))
        lines += _wrap(p, r["about"], width - 4, indent="    ")[:2] if r["about"] else []
        lines.append(Text(""))
    return finish(lines, width), starts


class AppsPanel(TextPanel):
    """The F6 panel: apps and pins as a list that takes the arrows, Enter and a click (it asks to open one with `Open`)."""
    can_focus = True
    BINDINGS: ClassVar[list] = [Binding("up", "move(-1)", show=False), Binding("down", "move(1)", show=False), Binding("enter", "open", show=False),
                Binding("home", "move(-999)", show=False), Binding("end", "move(999)", show=False)]

    class Open(Message):
        def __init__(self, name):
            super().__init__()
            self.name = name

    def __init__(self, source, ink):
        super().__init__(self.paint)
        self.source, self.ink, self.cursor, self.rows, self.starts = source, ink, 0, [], []

    def paint(self, width):
        self.rows = self.source()
        self.cursor = max(0, min(self.cursor, len(self.rows) - 1))
        text, self.starts = apps_text(self.rows, self.cursor, width, self.ink)
        return text

    def action_move(self, step: int):
        self.cursor = max(0, min(self.cursor + step, len(self.rows) - 1))
        self.refresh_text()
        if self.starts and self.parent is not None:
            top = self.starts[self.cursor]
            self.parent.scroll_to_region(Region(0, max(top - 1, 0), 1, 4), animate=False)

    def action_open(self):
        if self.rows:
            self.post_message(self.Open(self.rows[self.cursor]["name"]))

    def on_click(self, event):
        below = [n for n, s in enumerate(self.starts) if s <= event.y]
        if below:
            self.cursor = below[-1]
            self.refresh_text()
            self.action_open()
