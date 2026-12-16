"""`run.py --tui`: the terminal frontend of the cockpit (docs/ARCHITECTURE.md). It only renders Cockpit events.

The prompt (tui_prompt.py) is a multi-line composer: Enter sends, Shift+Enter, Alt+Enter and Ctrl+J add a line, a bracketed paste keeps every
line (a big one is one token, `[Pasted text #1 +40 lines]`, and goes out in full) and Ctrl+V pastes a picture from the system clipboard (`[Image #1]`,
attached like `@path`; tmk/clipboard.py). It keeps the editing keys of a one-line prompt (Left/Right, Home/End, Ctrl+A/E/W/U/K), history (Up/Down
in the text first, Ctrl+P/N always), Ctrl+R search, Tab completion and shell-style Ctrl+C / Ctrl+D. Ctrl+C copies first when text is selected
(drag with the mouse; Shift+drag uses the terminal's own selection). A turn runs in a daemon thread and its events reach the UI as messages, so
the UI loop never waits on the kernel and a stuck turn cannot keep the process alive. Shift+Tab walks from the prompt to the UI widgets, Esc returns.

Function keys (one table, KEYS, makes the bindings and the htop-style bar at the bottom, whose entries also take a click): F1 help,
F2 stats, F3 canvas (the UIs drawn this session and the pinned ones), F4 brains, F5 layers and tools, F10 leaves. A key opens its
panel on the right (over the whole area on a narrow screen), the same key or Esc closes it, another key switches; the prompt keeps the
focus. The panels are in panels.py. Data that may wait on the runtime (layers, pins, scores) is read on the telemetry thread.

Look: the Screen has a width class (-compact < 100 columns, -wide, -roomy from 150) and a height class (-short under 20 rows), and the
CSS does the layout. Colours are our own `$tmk-*` variables: off Omarchy the terminal's own colours (as always), on Omarchy the active
theme (tmk/theme.py), followed live when `omarchy theme set` changes it."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import os
import re
import threading
import time
from collections import OrderedDict
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content, Span
from textual.css.query import NoMatches
from textual.message import Message
from textual.theme import Theme as TextualTheme
from textual.widgets import Button, Label, Static
from textual.widgets.text_area import Selection

from . import composer, panels, tui_blocks, tui_prompt, tui_windows
from .bar import Bar
from .cockpit import Busy, Cockpit
from .metrics import Metrics
from .panels import CANVAS_MAX, AppsPanel, Canvas, TextPanel, clean, fmt
from .security import DEFAULT as DEFAULT_LEVEL
from .style import Look
from .theme import mix
from .tui_ask import Ask
from .tui_blocks import MAX_CHARS, Activate, Drawn, Form, OpenMiniApp, clip, make_card  # noqa: F401 - Form and make_card are part of this module's surface
from .tui_prompt import Prompt
from .tui_windows import Desk, Main, Outbox
from .window import open_window

WIDE = 100            # columns from which the telemetry pane shows; below it one status line carries the essentials
ROOMY = 150           # columns from which there is more padding and a panel may grow
DOUBLE_TAP = 2.0      # seconds: a second Ctrl+C on an empty line leaves
LEAVE_WAIT = 2.0      # seconds to wait for a cancelled turn before leaving anyway
MAX_ATTACH = composer.MAX_ATTACH
MAX_ROWS = 1000       # transcript widgets kept
FOLD_LINES = 6        # lines of a page a brain fetched that the transcript keeps; the rest is one summary line
OTHER_TURN = object()   # `Tui.turn` while a turn runs that a window started (see `Tui.follow`)
SPIN = panels.SPIN      # the busy bar's spinner: plain ASCII, it must draw in any terminal
HELP = "Enter sends, Shift+Enter newline, Tab completes, Ctrl+R searches, Ctrl+C cancels, F1 help"
HELP_SHORT = "Enter sends, Shift+Enter newline, F1 help"
_ATTACH = re.compile(r"(?<!\S)@(\S+)")
# the function keys: key -> what it does, and the label of each built-in (with the part a narrow screen drops). With a desktop the keys come
# from ui.tmk over uilayer.DEFAULT_KEYS; without one this table is the bar.
LABELS = {"help": ("Help", ""), "stats": ("Stats", ""), "trace": ("Trace", ""), "canvas": ("Canvas", ""), "brains": ("Brains", ""), "layers": ("Layers", "/Tools"),
          "apps": ("Apps", ""), "quit": ("Quit", "")}
FKEYS = tuple(f"f{i}" for i in range(1, 11))
PLAIN_KEYS = {"f1": "help", "f2": "stats", "f3": "canvas", "f4": "brains", "f5": "layers", "f10": "quit"}
KEYS = tuple((k, n, *LABELS[n]) for k, n in PLAIN_KEYS.items())
READ = {"layers": lambda c: c.layers(), "pins": lambda c: sorted(c.pins()), "scores": lambda c: list(c.router.scores()),
        "apps": lambda c: c.desktop.apps()}
WANT = {"stats": ("layers",), "canvas": ("pins",), "brains": ("scores",), "layers": ("layers",), "apps": ("apps", "pins")}   # what a panel reads while it is open
TRACE_LINE = re.compile(r"\s*:\s*trace\s*")     # the one line the screen takes itself, so that it opens while a turn runs
BAR_GAP = 2           # cells between two entries of the key bar
GROUPS = {"grown tools", "reflexes"}   # a summary row that starts a new group


def seconds(t: float) -> str:
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def attach(line: str):
    """(attachments, errors) for the `@path` words of a line. A word only counts when the file exists, or when it looks like
    a path (a `/` or an extension), so `mail bob@x.com` and `@someone` are plain text. The first error stops the send."""
    from .brains import (
        attachment,  # lazy: the brains module is optional until a turn needs it
    )

    found, errors, seen = [], [], set()
    for word in _ATTACH.findall(line):
        cands = [word, word.rstrip(",.;:!?)]\"'")]
        path = next((os.path.expanduser(c) for c in cands if os.path.exists(os.path.expanduser(c))), None)
        if path is None:
            if "/" in word or os.path.splitext(word)[1]:
                errors.append(f"@{word}: no such file")
            continue
        path = os.path.abspath(path)
        if path in seen:
            continue
        seen.add(path)
        if not os.path.isfile(path):
            errors.append(f"@{word}: not a file")
        elif os.path.getsize(path) > MAX_ATTACH:
            errors.append(f"@{word}: over {MAX_ATTACH >> 20} MB")
        else:
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                errors.append(f"@{word}: {e.strerror}")
                continue
            try:
                found.append(attachment(os.path.basename(path), data))
            except ValueError as e:
                errors.append(f"@{word}: {e}")
    return found, errors


# ---- widgets and messages -------------------------------------------------------------------------------------------------

class Incoming(Message):
    """Something from another thread: a cockpit event, a telemetry dict, a message of the desktop, or the end of a turn (kind, value)."""

    def __init__(self, kind: str, value=None):
        super().__init__()
        self.kind, self.value = kind, value


class Key(Horizontal):
    """One entry of the function-key bar: the key as a chip, then its name. A click does what the key does. CSS shortens it when narrow."""

    def __init__(self, key, name, label, more):
        super().__init__(name=name, classes="key")
        self.key, self.label, self.more = key, label, more

    def compose(self) -> ComposeResult:
        yield Static(self.key.upper(), classes="knum", markup=False)
        yield Static(self.label, classes="klab -split" if self.more else "klab", markup=False)
        if self.more:
            yield Static(self.more, classes="klab kmore", markup=False)

    async def on_click(self, event):
        event.stop()
        await self.app.run_action(f"fkey('{self.key}')")


# ---- the app ----------------------------------------------------------------------------------------------------------------

class Tui(App):
    TITLE = "tmk-os"
    ENABLE_COMMAND_PALETTE = False   # Ctrl+P is "previous line" for a shell user
    HORIZONTAL_BREAKPOINTS: ClassVar[list] = [(0, "-compact"), (WIDE, "-wide"), (ROOMY, "-roomy")]
    VERTICAL_BREAKPOINTS: ClassVar[list] = [(0, "-short"), (20, "-tall")]
    BINDINGS: ClassVar[list] = [Binding("ctrl+c", "interrupt", show=False, priority=True), Binding("ctrl+q", "noop", show=False),
                Binding("escape", "back", show=False), *[Binding(k, f"fkey('{k}')", show=False) for k in FKEYS]]
    CSS = """
    Screen { background: $tmk-bg; color: $tmk-fg; }
    * { scrollbar-size-vertical: 1; scrollbar-background: $tmk-bg; scrollbar-background-hover: $tmk-bg;
        scrollbar-background-active: $tmk-bg; scrollbar-color: $tmk-line; scrollbar-color-hover: $tmk-dim;
        scrollbar-color-active: $tmk-accent; }
    #main { height: 1fr; }

    /* the transcript: a turn is a blank line apart from the one before */
    #transcript { width: 1fr; padding: 0 1; background: $tmk-bg; }
    #transcript > Static { width: 100%; }
    .me { color: $tmk-accent; text-style: bold; margin-top: 1; }
    #transcript > .me:first-child { margin-top: 0; }
    .dim { color: $tmk-dim; text-style: $tmk-dim-style; }
    .err { color: $tmk-err; text-style: bold; }
    .warn { color: $tmk-warn; text-style: bold; }
    .ui { height: auto; border: round $tmk-line; border-title-color: $tmk-dim; padding: 0 1; margin: 1 0; }
    .ui > * { margin: 0 0 1 0; }
    .form { height: auto; }
    .form Input { text-style: underline; }
    DataTable, Select, Button, Checkbox { background: $tmk-bg; color: $tmk-fg; }
    SelectOverlay { background: $tmk-bg; color: $tmk-fg; border: round $tmk-line; }
    Button { min-width: 10; text-style: bold; }
    Button:focus { background: $tmk-chip-bg; color: $tmk-chip-fg; text-style: $tmk-chip-style; }
    DataTable > .datatable--header { background: $tmk-bg; color: $tmk-fg; text-style: bold underline; }
    DataTable > .datatable--cursor { background: $tmk-chip-bg; color: $tmk-chip-fg; text-style: $tmk-chip-style; }
    Input { background: $tmk-bg; color: $tmk-fg; border: none; }
    TextArea { background: $tmk-bg; color: $tmk-fg; border: none; }
    TextArea:focus { border: none; }
    TextArea > .text-area--placeholder { color: $tmk-dim; }

    /* the right side: the summary, or the open panel */
    #side { display: none; height: 100%; width: 30%; min-width: 34; max-width: 44; border-left: tall $tmk-line; background: $tmk-bg; }
    #telemetry { height: 1fr; padding: 1 2; }
    #panel { display: none; height: 1fr; padding: 1 2; }
    #panel .body, #panel .canvas { width: 100%; height: auto; }
    #cards, #pinbtns { height: auto; }
    #cards { margin-top: 1; }
    #pinbtns { margin: 0 0 1 0; }
    #cpins, #cempty, #ctitle { margin: 0 0 1 0; }
    .pinbtn { min-width: 0; }
    Screen.-wide #side, Screen.-roomy #side { display: block; }
    Screen.-wide #transcript { padding: 1 2; }
    Screen.-roomy #transcript { padding: 1 4; }
    Screen.-roomy #telemetry, Screen.-roomy #panel { padding: 1 3; }
    Screen.-open #telemetry { display: none; }
    Screen.-open #panel { display: block; }
    Screen.-wide.-open #side, Screen.-roomy.-open #side { width: 45%; min-width: 48; max-width: 90; }
    Screen.-compact #telemetry { display: none; }
    Screen.-compact.-open #side { display: block; width: 1fr; min-width: 0; max-width: 100%; border-left: none; }
    Screen.-compact.-open #transcript { display: none; }
    Screen.-compact #panel { padding: 1 1; }
    Screen.-short #transcript, Screen.-short #telemetry, Screen.-short #panel { padding-top: 0; padding-bottom: 0; }

    /* the bottom: search line, prompt apart from the transcript by a rule, status, function keys */
    #search { height: 1; padding: 0 1; text-style: bold; color: $tmk-accent; }
    #promptrow { height: auto; border-top: solid $tmk-line; }
    Screen.-short #promptrow { border-top: none; }
    #ptag { width: auto; padding: 0 0 0 1; text-style: bold; color: $tmk-accent; }
    #prompt { width: 1fr; height: 1; background: $tmk-bg; border: none; padding: 0; }
    #status { height: 1; padding: 0; background: $tmk-bar-bg; color: $tmk-fg; text-style: $tmk-bar-style; }
    #keys { height: 1; padding: 0 1; background: $tmk-bg; }
    .key { width: auto; height: 1; margin: 0 2 0 0; }
    .knum { width: auto; padding: 0 1; background: $tmk-chip-bg; color: $tmk-chip-fg; text-style: $tmk-chip-style; }
    .klab { width: auto; padding: 0 1; background: $tmk-bg; color: $tmk-fg; }
    .klab.-split { padding: 0 0 0 1; }
    .kmore { padding: 0 1 0 0; }
    .key.-on .klab { color: $tmk-accent; text-style: bold underline; }       /* the gap to the chip stays: an open key is marked by its label, not by one colour with the chip */
    Screen.-wide #keys.-tight .key, Screen.-roomy #keys.-tight .key { margin: 0; }
    Screen.-compact .key { margin: 0 1 0 0; }
    Screen.-compact .knum { padding: 0; }
    Screen.-compact .klab { padding: 0 0 0 1; }
    Screen.-compact .kmore { display: none; }
    Screen.-compact .klab.-split { padding: 0 0 0 1; }

    /* the density of style.tmk, and a side column of the width ui.tmk asks for */
    Screen.-d-compact #transcript, Screen.-d-compact #telemetry, Screen.-d-compact #panel { padding: 0 1; }
    Screen.-d-roomy #transcript { padding: 1 4; }
    Screen.-d-roomy #telemetry, Screen.-d-roomy #panel { padding: 1 3; }
    #side.-custom, Screen.-wide.-open #side.-custom, Screen.-roomy.-open #side.-custom { min-width: 30; max-width: 100%; }
    Screen.-compact.-open #side.-custom { width: 1fr; }
    """ + tui_blocks.CSS + tui_windows.CSS

    def __init__(self, cockpit, notice="", close=None, web=None):
        self.desktop = getattr(cockpit, "desktop", None)      # the windows; a cockpit without one keeps the plain screen
        self.look = Look(self.desktop.style if self.desktop else None)      # fonts are the terminal's business, not ours
        super().__init__(ansi_color=self.look.theme is None)
        self.cockpit, self.notice, self.closer, self.saving = cockpit, notice, close, False
        self.webui, self._owns_webui = web, False
        self.open = False                # the cockpit has a turn open (its `input` came, its `done` did not), whoever started it
        self.turn = None                 # the running turn's thread
        self.pics = []                   # the attachments of the line this screen sent last: its `input` event draws the pictures among them
        self.since, self.status, self.tele = 0.0, "", {}
        self.cc_at = 0.0                 # when the last idle Ctrl+C came
        self.leaving = False
        self.inbar, self.hint = None, ""   # the input bar (tmk/bar.py: None not started or turned off by the user, False gone for this session) and the hint it gave for the text
        self.asking, self.asked = None, 0     # the `ask` event of the question that waits (None: none), and the newest number a window was opened for
        self.stop = threading.Event()    # ends the telemetry poller
        self.poke = threading.Event()    # poll now (a turn just ended, a panel opened)
        self.panel = None                # the open F-key panel's name
        self.trace_seen = -1             # the version of the brain trace as last drawn
        self.data = {}                   # what the poller read for panels: kind -> None | ("ok", value) | ("err", why)
        self.canvas = OrderedDict()      # the last CANVAS_MAX drawn UIs (events), one per view; newest last
        self.metrics = None
        self.ink, self.skin_name, self.skins = panels.PLAIN_INK, None, itertools.count()   # each theme gets a name: same name, no repaint
        self.skin(self.look.theme)
        self.desk, self.outbox, self.unsub_desk = None, None, None      # the window manager, its thread, and the desktop's subscription
        self.keymap, self.lay, self.apps_info, self.gen = dict(PLAIN_KEYS), {}, {}, 0      # gen: the newest message of the desktop applied
        if self.desktop:
            with contextlib.suppress(Exception):      # a layer that cannot be read leaves the plain bar, the desktop's own note says why
                self.keymap, self.lay = self.desktop.ui.keys(), self.desktop.ui.config["layout"]

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return panels.palette(None)      # the terminal's own colours; a registered Omarchy theme overrides every one of them

    def skin(self, th):
        """The look for `th` (a tmk.theme.Theme, or None for the terminal's own colours), at start and when the theme changes."""
        old, self.skin_name = self.skin_name, None
        if th is None:
            self.ink, name = panels.PLAIN_INK, "textual-dark"
        else:
            ink, name = th.ink, f"tmk-omarchy-{next(self.skins)}"
            sel = mix(ink["bg"], ink["accent"], 0.4)
            self.register_theme(TextualTheme(
                name=name, primary=ink["accent"], secondary=ink["accent"], accent=ink["accent"], warning=ink["warn"], error=ink["err"],
                success=ink["ok"], foreground=ink["fg"], background=ink["bg"], surface=ink["surface"], panel=ink["raised"], dark=th.dark,
                text_alpha=1.0, variables={**panels.palette(ink), "input-cursor-background": ink["accent"],
                                           "input-cursor-foreground": ink["on_accent"], "input-selection-background": sel,
                                           "block-cursor-background": ink["accent"], "block-cursor-foreground": ink["on_accent"]}))
            self.ink, self.skin_name = ink, name
        self.ansi_color = th is None
        self.theme = name
        if old and old != name:
            self.unregister_theme(old)

    async def poll_theme(self):
        if self.look.poll():
            self.skin(self.look.theme)
            self.apply_look()
            self.refresh_status()
            if self.panel:
                await self.show_panel(self.panel)

    def apply_look(self):
        """What style.tmk says besides colours: the density (padding), the marks of a window, and the widgets that draw themselves again."""
        self.screen.set_class(self.look.theme is None, "-plain")      # the terminal's own colours: some things need other shapes than on a palette
        dense = self.look.tokens.get("density")
        for name in ("compact", "roomy"):
            self.screen.set_class(dense == name, f"-d-{name}")
        for w in self.query(Drawn):
            w.redraw()
        if self.desk:
            self.desk.redraw()

    def compose(self) -> ComposeResult:
        with Main(id="main"):
            yield VerticalScroll(id="transcript")
            with Vertical(id="side"):
                if self.desktop:
                    yield Vertical(id="dock")
                yield Static(id="telemetry", markup=False)
                yield VerticalScroll(id="panel")
        yield Static(id="search", markup=False)
        with Horizontal(id="promptrow"):
            yield Label(Content("> "), id="ptag")
            yield Prompt(HELP)
        yield Static(id="status", markup=False)
        with Horizontal(id="keys"):
            for key in self.bar(self.size.width):
                yield Key(*key)

    # -- the function-key bar and the desktop

    def label(self, target: str, level: int = 0) -> tuple[str, str]:
        """(label, the part a narrow screen drops) of what a key does; a higher level is a shorter label: 0 full, 1 apps by name, 2 and the
        built-ins lose their tail, 3 four letters."""
        if target in LABELS:
            lab, more = LABELS[target]
            return (lab[:4], "") if level > 2 else (lab, "" if level > 1 else more)
        name = target.split(":", 1)[1]
        title = str((self.apps_info.get(name) or {}).get("title") or name) if target.startswith("app:") else name
        lab = title if len(title) <= 10 and level == 0 else name.capitalize()
        return (lab[:5] if level == 2 else lab[:4] if level > 2 else lab), ""

    def bar(self, width: int) -> list[tuple]:
        """The entries of the bar, (key, target, label, more), for the keys that do something; labels shorten until they fit."""
        for level in range(4):
            rows = [(k, t, *self.label(t, level)) for k in FKEYS if (t := self.keymap.get(k, "none")) != "none"]
            extra = 2 if width < WIDE else 4 if len(rows) > 7 else 6      # what the CSS adds to an entry: padding and the gap to the next
            if sum(len(k) + len(lab) + extra + (0 if width < WIDE else len(more)) for k, _, lab, more in rows) <= max(width, 1):
                break
        return rows

    @staticmethod
    async def empty(box) -> bool:
        """Take the children out of `box` and wait until they are gone; False when the app is leaving and takes no widget any more. The wait is
        shielded: Textual passes a cancel of it (a newer rebuild took over, the app leaves) on to the message loops of the widgets themselves. One
        that ends that way never leaves the screen properly: it stays there dead, no later rebuild gets past it, and leaving raises CancelledError."""
        await asyncio.shield(box.remove_children())
        return box.is_attached

    async def rebuild_bar(self):
        bar = self.query_one("#keys")
        if not await self.empty(bar):
            return
        await bar.mount(*[Key(*k) for k in self.bar(self.size.width)])
        self.mark_bar()

    def mark_bar(self):
        self.query_one("#keys").set_class(len(self.bar(self.size.width)) > 7, "-tight")
        opened = self.desk.names() if self.desk else set()
        for k in self.query(Key):
            on = k.name == self.panel or (k.name.startswith("app:") and k.name[4:] in opened) or k.name in opened
            k.set_class(on, "-on")

    def configure(self, config: dict, apps=None):
        """ui.tmk changed (or was read first): the keys of the bar, the side column's width and what is docked."""
        self.keymap, self.lay = config["keys"], config["layout"]
        if apps is not None:
            self.apps_info = {a["name"]: a for a in apps}
        side, box = self.lay.get("side"), self.query_one("#side")
        box.set_class(side is not None, "-custom")
        if side is not None:
            box.styles.width = f"{side}%"
        else:
            box.styles.clear_rule("width")
        self.run_worker(self.rebuild_bar, exclusive=True, group="bar")
        if self.desk:
            self.desk.fit()
            self.call_after_refresh(self.desk.fit)      # once the side column has its new width
        self.poke.set()

    def newest(self, msg: dict) -> bool:
        """False for a message of the desktop that is older than one already applied (`gen` counts them: `open`, `config`, `look`)."""
        gen = msg.get("gen")
        if gen is None:
            return True
        if gen < self.gen:
            return False
        self.gen = gen
        return True

    def on_desk(self, msg: dict):
        """A message of the desktop (it arrives through post_message, from any thread)."""
        kind = msg.get("type")
        if kind == "note":
            self.note(msg.get("text", ""))
        elif kind in ("look", "config", "open", "snapshot") and not self.newest(msg):
            if kind == "snapshot" and self.desk:      # its windows count, whatever it knew of the layers
                self.desk.handle(msg)
        elif kind == "look":
            self.run_worker(self.poll_theme())
        elif kind == "config":
            self.configure(msg["config"], msg.get("apps"))
        elif self.desk:
            if kind == "snapshot":
                self.configure(msg["config"], msg.get("apps"))
            self.desk.handle(msg)
            self.mark_bar()
            self.poke.set()

    def start_desktop(self):
        self.outbox = Outbox(lambda text: self.post_message(Incoming("desk", {"type": "note", "text": text})))
        self.desk = Desk(self)
        self.unsub_desk = self.desktop.subscribe(lambda msg: self.post_message(Incoming("desk", msg)), draws=True)
        threading.Thread(target=self.load_desktop, daemon=True).start()

    def load_desktop(self):
        """The windows that are open already, read off the UI thread (a snapshot reads the files of the layers)."""
        try:
            self.post_message(Incoming("desk", {"type": "snapshot", **self.desktop.snapshot()}))
        except Exception as e:   # noqa: BLE001 - the cockpit stays usable without its windows
            self.post_message(Incoming("desk", {"type": "note", "text": f"windows: {type(e).__name__}: {e}"}))

    def refocus(self):
        self.query_one(Prompt).focus()

    def refit(self):
        """The prompt changed its height: the windows leave its room, or take it back."""
        if self.desk:
            self.call_after_refresh(self.desk.fit)

    async def act(self, target: str):
        """What a function key (or its entry in the bar) does."""
        if target == "quit":
            self.action_leave()
        elif target.startswith("app:") and self.desk:
            self.desk.toggle(target[4:])
        elif target.startswith("pin:") and self.desk:
            self.desk.toggle(target)
        elif target in LABELS:
            await self.action_panel(target)

    async def action_fkey(self, key: str):
        await self.act(self.keymap.get(key, "none"))

    def on_mount(self):
        self.query_one("#transcript").anchor()
        self.query_one("#search").display = False
        self.query_one(Prompt).focus()
        self.metrics = Metrics(self.cockpit)
        for ev in self.cockpit.events():    # what was said before the screen existed (startup notes, a turn from --ui)
            self.show(ev)
        self.sync_ask()                     # a question that still waits gets its window
        if self.notice:                     # local to this screen, never a cockpit event: brains see events, and a URL holds a token
            self.note(self.notice)
        self.unsubscribe = self.cockpit.subscribe(lambda ev: self.post_message(Incoming("event", ev)))
        threading.Thread(target=self.poll, daemon=True).start()
        self.set_interval(0.25, self.refresh_status)
        self.set_interval(0.25, self.refresh_trace)
        self.bar_ask(None)
        self.set_interval(2, self.poll_theme)
        self.apply_look()
        if self.desktop:
            self.start_desktop()
        self.on_resize()

    def on_unmount(self):
        self.stop.set()
        self.poke.set()
        if self.inbar:
            self.inbar.close()
        for close in (getattr(self, "unsubscribe", None), self.unsub_desk, self.outbox and self.outbox.stop, self.metrics and self.metrics.close):
            with contextlib.suppress(Exception):      # leaving: nothing here may stop the rest
                close()

    def poll(self):
        """Telemetry, and what the open panel reads from the runtime, on their own thread: if the runtime is slow to answer, only
        this thread waits."""
        while not self.stop.is_set():
            with contextlib.suppress(Exception):
                self.post_message(Incoming("tele", dict(self.cockpit.telemetry())))
            for kind in WANT.get(self.panel, ()):
                self.post_message(Incoming("data", (kind, self.read(kind))))
            self.poke.wait(0.5)
            self.poke.clear()

    def read(self, kind):
        try:
            return ("ok", READ[kind](self.cockpit))
        except AttributeError:
            return ("err", "not available in this cockpit")
        except Exception as e:   # noqa: BLE001 - a panel shows one dim line, never an exception
            return ("err", f"unavailable ({type(e).__name__})")

    # -- transcript

    def add(self, *widgets):
        try:
            t = self.query_one("#transcript")
        except NoMatches:   # a late event of a turn that outlived the screen
            return
        t.mount(*widgets)
        for old in list(t.children)[:-MAX_ROWS]:
            old.remove()

    def note(self, text, kind="dim"):
        """A line of the transcript; `kind` is its CSS class (me, dim, err, warn; "" for plain output)."""
        self.add(Static(Content(clip(clean(text))), markup=False, classes=kind))

    def show(self, ev: dict):
        ev = Cockpit.for_terminal(ev)      # a turn of an app's bar speaks in that window (`follow` still sees its brackets)
        if ev is None or ev["type"] == "input" and ev.get("via"):
            return
        kind, text = ev.get("type"), ev.get("text", "")
        if kind == "input":
            names = ev.get("attachments") or []
            self.note("> " + tui_prompt.fold_input(text) + (f"   (attached: {', '.join(map(str, names))})" if names else ""), "me")
            pics, self.pics = self.pics, []
            if names and pics and self.turn is not OTHER_TURN:      # the turn this screen started: it shows the pictures it sent
                self.show_pictures(pics)
        elif kind == "ask":                 # the window (`sync_ask`) holds the question; the transcript keeps one line of it, and not the long text it came with
            self.asking = ev if ev["q"] else None
            if self.asking:
                self.note("waiting for your answer: " + (ev["brief"] or [ev["why"]])[0] + (f" (and {len(ev['brief']) - 1} more)" if len(ev["brief"]) > 1 else ""), "warn")
        elif kind == "output":
            if text.strip() and not ev.get("q"):                # `echo x > f` prints nothing: no blank line for it
                self.note(self.folded(text.rstrip("\n"), ev) if ev.get("fold") else text.rstrip("\n"), "")
        elif kind == "say":
            who = clean(ev.get("brain") or "brain") + ":"
            self.add(Static(Content(clip(f"{who} {clean(text)}"), spans=[Span(0, len(who) + 1, "bold $tmk-brain")]), markup=False))
        elif kind == "error":
            self.note(f"error: {text}", "err")
        elif kind == "status":
            if self.turn and not ev.get("beside"):
                self.status = clean(text)
            else:      # outside a turn (a sleep pass says what it learned), or of a line beside the turn that waits (the bar is the turn's): a line
                self.note(text)
        elif kind == "done":
            if ev.get("cancelled"):
                self.note(f"cancelled after {ev.get('seconds') or 0:.1f} s", "warn")
            elif ev.get("ok") is False:
                self.note("turn failed", "err")
        elif kind == "ui":
            self.remember(ev)
            if not ev.get("view"):   # a view repeats what was just printed: the text is enough here
                self.show_ui(ev)

    def sync_ask(self):
        """The window of the question that waits is open, and only that one, once; the cockpit closes it when the question ends (any other line, an answer
        from another frontend). What it answers goes out as a typed line with the question's number."""
        top = self.screen_stack[-1] if self.screen_stack else None      # none while the app ends
        shown = isinstance(top, Ask)
        if shown and (self.asking is None or top.ev["q"] != self.asking["q"]):
            self.pop_screen()
        elif self.asking and not shown and self.asking["q"] != self.asked:
            self.asked = self.asking["q"]
            if p := self.base_prompt():
                p.entering.clear()      # an Enter on its way goes to the window now: its line stays in the prompt, and is not sent by a later Enter
            self.push_screen(Ask(self.asking, self.look.theme is None), lambda r: r and self.start(self.cockpit.submit, r[1], [], None, r[0], status="answering"))

    def shown_question(self):
        """The number of the question whose window is on screen, 0 if none (a typed line goes with it: the cockpit refuses `:approve` and the like for another)."""
        top = self.screen_stack[-1] if self.screen_stack else None
        return top.ev["q"] if isinstance(top, Ask) else 0

    def remember(self, ev: dict):
        """The canvas keeps the last CANVAS_MAX drawn UIs, a view replacing the older one of its name, and shows a new one at once."""
        key = ev.get("view") or ev.get("ui")
        self.canvas.pop(key, None)
        self.canvas[key] = ev
        while len(self.canvas) > CANVAS_MAX:
            self.canvas.popitem(last=False)
        for c in self.open_canvas():
            c.add(ev)

    @staticmethod
    def folded(text: str, ev: dict) -> str:
        """A page a brain fetched is raw material for its next step: its first lines and a summary, not a screenful of JSON that
        looks like an answer. The brain has all of it; `curl -o FILE URL` keeps a copy."""
        rows = text.split("\n")
        if len(rows) <= FOLD_LINES and len(text) <= 600:
            return text
        head = "\n".join(r if len(r) <= 160 else r[:160] + "..." for r in rows[:FOLD_LINES])
        what = f"{ev.get('cmd') or 'fetch'}: {len(rows)} lines, {ev.get('chars') or len(text)} characters"
        return f"{head}\n[... {what}; the brain has the whole text]"

    def show_ui(self, ev: dict):
        try:
            card = make_card(ev)
        except Exception as e:   # noqa: BLE001
            return self.note(f"error: cannot show this ui: {type(e).__name__}", "err")
        self.add(card)

    def show_pictures(self, found):
        """The pictures of a line this screen sent, under its text; the terminal draws them when it can (tmk/tui_images.py), else nothing."""
        with contextlib.suppress(Exception):      # a picture that cannot be shown shows nothing
            from . import (
                tui_images,  # lazy: the drawing module is optional, and a terminal that cannot show pictures keeps the names
            )
            for att in found:
                if att.mime.startswith("image/"):
                    self.add(tui_images.attachment_widget(att.data, att.name))

    def follow(self, ev: dict):
        """A turn this screen did not start (a window's `ask` or visible `run`) is bracketed by the cockpit's own `input` and `done` events: the
        bar is busy between them, and Ctrl+C, a typed line and leaving treat it as a typed turn. A turn the screen started has `self.turn` already
        and ends with `ended`."""
        kind = ev.get("type")
        if ev.get("beside") is None and kind in ("input", "done"):      # the turns of the cockpit, whoever started them: `ended` ends the bar's only when none is open
            self.open = kind == "input"
        if ev.get("beside"):      # a line beside the turn that waits for a brain is no turn of the bar: the cockpit's answer to `beside_problem` let it through
            return
        if kind == "input" and not self.turn:
            self.turn, self.since, self.status = OTHER_TURN, time.monotonic(), "asking" if ev.get("app") else "running"
        elif kind == "done" and self.turn is OTHER_TURN:
            self.turn, self.status = None, ""
            self.poke.set()
            self.refresh_panel()

    def on_incoming(self, m: Incoming):
        if m.kind == "event":
            self.follow(m.value)
            self.show(m.value)
            self.sync_ask()
            if p := self.base_prompt():
                p.guard()      # a question may have come: no ghost over the answer
        elif m.kind == "tele":
            self.tele = m.value
            if self.panel == "stats":
                self.refresh_panel()
        elif m.kind == "data":
            self.data[m.value[0]] = m.value[1]
            self.refresh_panel()
        elif m.kind == "desk":
            self.on_desk(m.value)
        elif m.kind == "bar":
            if isinstance(m.value, str):      # the bar turned itself off: for this session
                self.inbar = False
                self.note(m.value)
            else:
                if p := self.base_prompt():
                    p.offer(m.value)
        elif m.kind == "refused":
            self.on_refused(*m.value)
        elif m.kind == "ended":
            self.turn, self.status = (OTHER_TURN, "running") if self.open else (None, "")      # a turn began that the cockpit's events show (the one that ended was not the last)
            if m.value:
                self.note(f"error: {clean(m.value)}", "err")
            self.poke.set()
            self.refresh_panel()
        self.refresh_status()

    # -- telemetry

    def state(self) -> str:
        if self.saving:
            return "saving..."
        if not self.turn:
            return "idle"
        spin = SPIN[int(time.monotonic() * 4) % len(SPIN)]    # turns while the turn runs: a still bar means a stuck screen, not a done turn
        return f"BUSY {spin} {seconds(time.monotonic() - self.since)} {self.status}".rstrip()

    def refresh_status(self):
        try:
            self.draw_status()
        except NoMatches:   # a tick or a late message after the screen went away
            pass

    def draw_status(self):
        t = self.tele
        net = "on" if t.get("net") else "off"
        wide = self.size.width >= WIDE
        info = "" if wide else f" | brain {fmt(t.get('brain'))} | {panels.short(t.get('tok_s'))} tok/s | net {net}"
        hint = "Ctrl+C cancels" if self.turn else "Ctrl+D leaves" if wide else ""   # F10 says it on a narrow bar, where the room is short
        bar = " | ".join(x for x in (self.state(), hint) if x) + info
        if (level := t.get("level")) and level != DEFAULT_LEVEL:      # (the security level, when it is not the default)
            bar = f"[{level}] {bar}"
        if self.hint and cell_len(self.hint) < self.size.width - len(bar) - 4:      # the bar's hint, when it fits whole
            bar += " | " + self.hint
        self.query_one("#status").update(Text(f" {bar}".ljust(self.size.width)))
        rows = [("tok/s", fmt(t.get("tok_s"))), ("context tokens", fmt(t.get("context_tokens"))),
                ("instructions", fmt(t.get("instructions"))), ("weights MB", fmt(t.get("weights_mb"))),
                ("grown tools", fmt(t.get("tools"))), ("brain", fmt(t.get("brain"))), ("last POST", fmt(t.get("post"))), ("net", net),
                ("reflexes", fmt(t.get("reflexes"))), ("reflex hits", fmt(t.get("reflex_hits"))), ("brain calls", fmt(t.get("brain_calls"))),
                ("memories", fmt(t.get("memories")))]
        self.query_one("#telemetry").update(self.summary(rows))

    def summary(self, rows) -> Text:
        """The side summary: the state, then the rows in groups."""
        p, width = panels.Paint(self.ink), self.query_one("#telemetry").content_size.width or 999
        lines = [p(self.state(), "accent" if self.turn or self.saving else "fg", True), Text("")]
        for k, v in rows:
            if k in GROUPS:
                lines.append(Text(""))
            lines.append(Text.assemble(p(f"{k:<15}", "dim"), p(v)))
        return panels.finish(lines, width)

    def on_resize(self, event=None):
        p = self.query_one(Prompt)
        p.placeholder = HELP if self.size.width >= WIDE else HELP_SHORT
        p.fit()
        self.refresh_status()
        if [(k.key, k.label, k.more) for k in self.query(Key)] != [(k, lab, more) for k, _, lab, more in self.bar(self.size.width)]:
            self.run_worker(self.rebuild_bar, exclusive=True, group="bar")      # the labels that fit changed
        if self.desk:
            self.call_after_refresh(self.desk.fit)      # the breakpoint classes come with this resize

    def bar_ask(self, text):
        """The prompt changed: the input bar is asked about `text` (None: nothing to offer), started when it is on, closed when the user turned it off."""
        if self.leaving:      # `leave` stopped it, and `on_unmount` closes it
            return
        on = getattr(self.cockpit, "bar_on", False)
        if self.inbar and not on:
            self.inbar.stop()      # it ends and cleans up on its own thread
            self.inbar = None
        elif on and self.inbar is None:
            self.inbar = Bar(self.cockpit, lambda o: self.post_message(Incoming("bar", o)))
        if self.hint:
            self.hint = ""
            self.refresh_status()
        if self.inbar and text is not None:
            self.inbar.offer(text)

    def base_prompt(self):
        """The prompt, also under the window of a question; None while the app ends."""
        with contextlib.suppress(NoMatches):
            return self.screen_stack[0].query_one(Prompt) if self.screen_stack else None

    def searching(self, p: Prompt):
        on, h = p.query_draft is not None, self.cockpit.history
        self.query_one("#ptag").update(Content("search: " if on else "> "))
        bar = self.query_one("#search")
        bar.display = on
        if on:
            bar.update(Text("match: " + (clean(h[p.hit]).replace("\n", " ") if p.hit is not None else "(none)" if p.value else "(type to search)")))

    # -- panels

    def body(self, name):
        """The widget of panel `name`: text drawn for its width from the data at hand, or the canvas."""
        d = self.data
        if name == "help":
            return TextPanel(lambda w: panels.help_text(w, self.ink, self.cockpit_help()))
        if name == "stats":
            return TextPanel(lambda w: panels.stats_text(self.metrics.snapshot() if self.metrics else {}, self.tele,
                                                         d.get("layers"), w, self.ink))
        if name == "brains":
            return TextPanel(lambda w: panels.brains_text(d.get("scores"), self.tele.get("brain"), w, self.ink))
        if name == "layers":
            return TextPanel(lambda w: panels.layers_text(d.get("layers"), w, self.ink))
        if name == "trace":
            return TextPanel(lambda w: panels.trace_text(self.brainlog.snapshot() if self.brainlog else [], w, self.ink, time.time()))
        if name == "apps":
            return AppsPanel(self.app_rows, self.ink)
        return Canvas(make_card, self.canvas.values(), d.get("pins"), self.ink)

    @property
    def brainlog(self):
        """The cockpit's brain trace (tmk/brainlog.py), or None when it keeps none."""
        return getattr(self.cockpit, "brainlog", None)

    def refresh_trace(self):
        """On the tick, never on each piece of a stream: the open trace panel is drawn again when a call changed or one is running (its clock)."""
        log = self.brainlog
        if self.panel == "trace" and log is not None and (log.version != self.trace_seen or log.live):
            self.trace_seen = log.version      # before the draw: a change that comes meanwhile draws on the next tick
            self.refresh_panel()

    def app_rows(self) -> list[dict]:
        def ok(res):
            return res[1] if isinstance(res, tuple) and res[0] == "ok" and isinstance(res[1], list) else []

        return panels.app_rows(ok(self.data.get("apps")), ok(self.data.get("pins")), self.desk.names() if self.desk else (),
                               self.desk.hidden() if self.desk else ())

    def on_apps_panel_open(self, m: AppsPanel.Open):
        """Enter or a click on an app of the Apps panel: it opens (a shipped app is installed first: the chrome does that), the panel closes."""
        m.stop()
        if self.desk:
            self.desk.show(m.name)
        self.run_worker(self.close_panel())

    @staticmethod
    def cockpit_help() -> str:
        try:
            from .skills import (
                shipped,  # lazy: the panel is rarely opened. The typed commands are the shipped skill `help` (a person's own copy is for the brain, not this panel)
            )
            return shipped()["help"].text
        except Exception:   # noqa: BLE001
            return ""

    async def show_panel(self, name):
        box = self.query_one("#panel")
        if not await self.empty(box):
            return
        self.panel = name
        self.screen.add_class("-open")
        self.poke.set()
        await box.mount(self.body(name))
        box.anchor(name == "trace")      # the trace follows its newest line until the user scrolls up (as the transcript does)
        (box.scroll_end if name == "trace" else box.scroll_home)(animate=False)
        self.mark_bar()
        if self.desk:
            self.call_after_refresh(self.desk.fit)      # the windows leave the panel's room
        if name == "apps":                       # a list that takes the arrows and Enter
            self.query_one(AppsPanel).focus()
        elif self.focused is None or self.size.width < WIDE:   # the prompt keeps the focus; a hidden transcript cannot hold it
            self.query_one(Prompt).focus()

    async def close_panel(self):
        if self.panel is None:
            return
        self.panel = None
        self.screen.remove_class("-open")
        self.query_one("#panel").anchor(False)
        await self.empty(self.query_one("#panel"))
        self.mark_bar()
        if self.desk:
            self.call_after_refresh(self.desk.fit)      # the windows have the panel's room again
        self.query_one("#transcript").anchor()
        self.query_one(Prompt).focus()

    def open_canvas(self):
        """The canvas in the F3 panel, when that is what is open."""
        return self.query("#panel > Canvas").results(Canvas)

    def refresh_panel(self):
        for body in self.query("#panel > .body"):
            body.refresh_text()
        for c in self.open_canvas():
            c.set_pins(self.data.get("pins"))

    async def action_panel(self, name):
        await (self.close_panel() if self.panel == name else self.show_panel(name))

    def action_page(self, step: int):
        target = self.query_one("#panel" if self.panel else "#transcript")
        page = target.scroll_page_down if step > 0 else target.scroll_page_up
        if step > 0 and self.panel == "trace":
            def follow():      # a page down that reaches the end, or is pressed at it, follows the newest line again
                if target.scroll_y >= target.max_scroll_y:
                    target.anchor()
            page(animate=False, on_complete=follow)
        else:
            page(animate=False)

    def action_leave(self):
        self.run_worker(self.leave(), exclusive=True)

    # -- turns

    def start(self, fn, *args, status="", line=None):
        """A turn on a thread of its own; while one is on (`self.turn`) the cockpit has said that this one may run beside it or wait its turn on this thread (`refused`): it takes none of the bar.
        `line`: what to put back in the prompt if the cockpit refuses it after all (the turn went on meanwhile)."""
        beside = bool(self.turn)
        t = threading.Thread(target=self.work, args=(fn, args, line, beside), daemon=True)
        if beside:
            return t.start()
        self.turn, self.since, self.status = t, time.monotonic(), status
        t.start()
        self.refresh_status()

    def work(self, fn, args, line=None, beside=False):
        """The thread of a call of the cockpit. Busy (the turn that ran when the line was typed ended, or one began that the screen did not know of) gives the
        line back (`refused`); a turn of the bar ends with `ended`, a line beside one is no turn of it."""
        err = None
        try:
            fn(*args)
        except Busy as e:
            self.post_message(Incoming("refused", (str(e), line)))
        except Exception as e:   # noqa: BLE001 - a turn that fails says why on the screen, it never ends the program
            err = str(e) or type(e).__name__
        if not beside:
            self.post_message(Incoming("ended", err))
        elif err:
            self.post_message(Incoming("refused", (None, err)))

    def on_refused(self, why, line):
        """The cockpit said Busy after the line was taken from the prompt (or a line beside a turn failed: `why` is None and `line` the error). The line is
        never lost: it goes back to the prompt when that is empty, else into the history, where Up recalls it, and the note says which."""
        self.asked = 0      # an answer to the question that waits may be what was refused: the question is still there, so its window comes back
        self.sync_ask()
        if why is None:
            return self.note(f"error: {clean(line)}", "err")
        p = self.query_one(Prompt)
        if line and not p.value:
            p.set(line)
            return self.note(f"busy: {why}. The line is back in the prompt.", "warn")
        if line:
            self.cockpit.keep_line(line)
        self.note(f"busy: {why}." + (" The line is kept: Up recalls it." if line else ""), "warn")

    def refused(self, why: str) -> bool:
        """While a turn runs, `why` is the cockpit's answer to "may this line go on?" ("" = yes: it runs beside the turn or waits its turn): a line it refuses (an undo line) stays where it is, with the reason."""
        if why:
            self.note(f"busy: {why}. The line is kept; Ctrl+C cancels the turn.", "warn")
        return bool(why)

    def on_prompt_submitted(self, event: Prompt.Submitted):
        event.stop()
        p = event.prompt
        if p.query_draft is not None:
            return p.accept()
        full = p.pastes.expand(event.value)         # a big paste goes out in full
        line = tui_prompt.tidy(full)
        if not line:
            return
        if line in ("exit", "quit"):
            return self.run_worker(self.leave(), exclusive=True)
        if TRACE_LINE.fullmatch(line):       # before `busy`: the moment to watch a brain is while it works
            p.set("")
            p.pos = None
            return self.run_worker(self.action_panel("trace"))      # no row in the transcript, no history, no brain
        if len(full) > composer.MAX_TEXT:
            return self.note(f"error: {len(full):,} characters is over the limit of {composer.MAX_TEXT:,}; nothing was sent, the text is kept", "err")
        look = tui_prompt.visible(event.value, event.spans)      # a word that a multi-line paste brought is never looked up as a file
        found, errors = attach(look) if _ATTACH.search(look) else ([], [])
        pics, bad = tui_prompt.pictures(p.pastes, event.value)
        found, errors = found + pics, errors + bad
        if errors:
            for e in errors:
                self.note("error: " + e, "err")
            return self.note("nothing was sent; the line is kept", "dim")
        if self.turn and self.refused(self.cockpit.beside_problem(line, found)):
            return
        if left := tui_prompt.unseen(event.value, event.spans):
            self.note("not attached, it came in with pasted or recalled text: " + ", ".join("@" + w for w in left) + " (type it to attach it)")
        if any(composer.reads_like_token(p.pastes.texts[n]) for n in p.pastes.used(event.value, "text")):
            p.token_like.add(line)
        p.set("")
        p.pos = None
        self.pics = found
        if self.panel and self.panel != "trace" and self.size.width < WIDE:   # the panel covers the transcript: make room for the answer; the trace stays: it is what the user came to watch
            self.run_worker(self.close_panel())
        self.start(functools.partial(self.cockpit.submit, since=self.cockpit.stops), line, found, self.shown_question(), status="thinking", line=line)      # (a Stop that comes before the thread appends the line drops it)

    # -- ui callbacks of the transcript and the canvas: each fires on a turn thread like a typed line (a window's go through its Pane)

    def fire(self, ref, event=None, values=None):
        if not (self.turn and self.refused(self.cockpit.beside_problem_ui(ref[0], ref[1], event, values or {}))):
            self.start(self.cockpit.ui_event, ref[0], ref[1], event, values or {}, status="ui callback")

    def on_activate(self, m: Activate):
        m.stop()
        self.fire(m.ref, m.item, m.values)

    def on_open_mini_app(self, m: OpenMiniApp):
        m.stop()
        uid, index = m.ref
        ev = next((item for item in self.canvas.values() if item.get("ui") == uid), None)
        blocks = (ev.get("payload") or {}).get("blocks", []) if ev else []
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(blocks) or blocks[index].get("type") != "html":
            return self.note("this mini-app is no longer available", "warn")
        if self.webui is None:
            from .webui import WebUI

            try:
                self.webui = WebUI(self.cockpit, port=0).start()
            except OSError as e:
                return self.note(f"cannot start the mini-app server: {e.strerror or e}", "err")
            self._owns_webui = True
        try:
            url = self.webui.add_tui_frame(blocks[index]["html"], uid, index)
        except ValueError as e:
            return self.note(f"cannot open the mini-app: {e}", "err")
        mode, reason = open_window(url, self.cockpit.runtime.state.path)
        if mode == "app":
            self.note("opened the mini-app in a Chromium app window")
        elif mode == "tab":
            self.note(f"opened the mini-app in a browser tab ({reason})")
        else:
            self.note(f"cannot open the mini-app: {reason}", "err")

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        b = event.button
        if hasattr(b, "pin") and not (self.turn and self.refused(self.cockpit.beside_problem(f":open {b.pin}"))):      # a pinned UI of the canvas: the same as typing :open NAME
            self.start(self.cockpit.submit, f":open {b.pin}", [], status="opening")

    # -- keys

    def action_noop(self):
        pass

    async def action_back(self):
        """Esc: end a history search first, else from a window back to the prompt, else close the open panel, else go back to the prompt."""
        p = self.query_one(Prompt)
        if p.query_draft is None and self.desk and self.desk.current() is not None:
            return p.focus()
        if p.query_draft is None and self.panel:
            return await self.close_panel()
        p.accept(restore=True)
        p.focus()

    def action_interrupt(self):
        """Ctrl+C like a shell: copy a selection, else cancel the turn, else clear the line, else (twice) leave."""
        p = self.query_one(Prompt)
        if p.has_focus and p.selected_text:
            self.copy_to_clipboard(p.selected_text)
            p.mine = p.selected_text
            p.selection = Selection.cursor(p.cursor_location)
            return None
        sel = self.screen.get_selected_text()
        if sel:
            self.copy_to_clipboard(sel)
            return self.screen.clear_selection()
        if self.turn:
            return self.cancel()
        if p.query_draft is not None:
            return p.accept(restore=True)
        if p.value or time.monotonic() - self.cc_at > DOUBLE_TAP:
            p.set("")
            p.pos = None
            self.cc_at = time.monotonic()
            return None if p.has_focus else p.focus()
        self.run_worker(self.leave(), exclusive=True)

    def cancel(self):
        threading.Thread(target=self.cockpit.cancel, daemon=True).start()   # never block the UI on the runtime

    async def leave(self):
        if self.leaving:
            return
        self.leaving = True
        if self.inbar:
            self.inbar.stop()      # it ends while the session is saved
        if self.turn:
            self.note("leaving: cancelling the running turn", "warn")
            self.cancel()
            end = time.monotonic() + LEAVE_WAIT
            while self.turn and time.monotonic() < end:
                await asyncio.sleep(0.05)
        if self.closer:                     # closing saves the files and can take seconds: say so, and keep the screen alive meanwhile
            self.saving = True
            self.note("saving...", "warn")
            self.refresh_status()
            await asyncio.to_thread(self.closer)
        self.exit()


def run_tui(cockpit, notice="", close=None, web=None) -> None:
    """Runs until the user leaves. The caller owns the cockpit and closes it afterwards; `close`, when given, is called on leaving
    while the screen shows "saving...", and must be safe to call again. `notice` is a line for this screen only."""
    from .tui_images import detect
    detect()      # asks the terminal once for pictures, before the screen takes the tty; any failure means notices only
    app = Tui(cockpit, notice, close, web)
    try:
        app.run()
    finally:
        if app._owns_webui and app.webui:
            app.webui.stop()
