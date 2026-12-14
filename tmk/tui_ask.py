"""The terminal's secure prompt: the window for a question only the user may answer (the `ask` event of `Cockpit._ask_user`). Plainly unlike every other window:
a filled orange bar and a thick orange border in one fixed orange (literals no theme, `style.tmk`, app or tool can change; an app window is a `Pane`, never this
screen), over a dimmed screen that takes no key or click, always on top; what does not fit scrolls above the buttons, which stay in sight. Its answer goes back as the user's own typed line with the question's number
(`Cockpit.submit`). The focus starts on the refusing button, nothing answers for the first half second, and Esc refuses."""

from __future__ import annotations

from typing import ClassVar

from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Static

ARM = 0.5      # seconds before a key or a click may answer
TITLE = "!  Security: tmk-os asks"


# Colours are set on the widgets (`paint`): the app's rules (`Screen`, `Button:focus`, the theme's colours) outrank a screen's CSS, an inline style outranks them all.
LOOK = {"bar": "#ff9900", "ink": "#000000", "paper": "#1e1e1e", "text": "#eeeeee", "back": "#000000 65%", "key": "#333333", "keytext": "#ffffff"}
PLAIN = {"bar": "ansi_white", "ink": "ansi_black", "paper": "ansi_default", "text": "ansi_default", "back": "#000000 65%", "key": "ansi_default", "keytext": "ansi_default"}


class Ask(ModalScreen):
    DEFAULT_CSS = """
    Ask { align: center middle; }
    Ask > Vertical { width: 80%; max-width: 100; height: auto; max-height: 90%; border: thick red; }
    Ask #bar { width: 100%; text-style: bold; padding: 0 2; }
    Ask #body { height: auto; max-height: 60vh; padding: 1 2; }
    Ask #why { text-style: bold; margin-bottom: 1; }
    Ask #brief { margin-bottom: 1; }
    Ask Collapsible { border-top: none; padding: 0; }
    Ask Horizontal { height: auto; margin: 1 2 0 2; }
    Ask Button { margin-right: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "refuse", priority=True)]

    def __init__(self, ev, plain=False):
        super().__init__()
        self.ev, self.armed, self.look = ev, False, PLAIN if plain else LOOK

    def compose(self):
        e = self.ev
        with Vertical(id="box"):
            yield Static(TITLE, id="bar", markup=False)
            with VerticalScroll(id="body"):      # all there is to read in one scroll: the buttons stay under it, in sight
                yield Static(Content(e["why"]), markup=False, id="why")
                yield Static(Content("\n".join(f"- {b}" for b in e["brief"])), markup=False, id="brief")
                with Collapsible(title="Details"):
                    yield Static(Content(e["details"]), markup=False)
            with Horizontal():
                for label, line in e["answers"]:
                    yield Button(label, name=line)

    def paint(self):
        k, box = self.look, self.query_one("#box")
        self.styles.background = k["back"]
        box.styles.border = ("thick", k["bar"])
        box.styles.border_top = ("none", k["bar"])      # the title bar is the top edge of the window
        box.styles.background, box.styles.color = k["paper"], k["text"]
        bar = self.query_one("#bar")
        bar.styles.background, bar.styles.color = k["bar"], k["ink"]
        for w in self.query("Collapsible, Collapsible *"):
            w.styles.background, w.styles.color = k["paper"], k["text"]
        for b in self.query(Button):
            focus = b is self.focused
            b.styles.background, b.styles.color = (k["bar"], k["ink"]) if focus else (k["key"], k["keytext"])
            b.styles.text_style = "bold" if focus else "none"

    def on_descendant_focus(self, event):
        self.paint()

    def on_mount(self):
        self.query(Button).last().focus()      # the one that refuses
        self.paint()
        self.set_timer(ARM, lambda: setattr(self, "armed", True))

    def on_key(self, event):
        if not self.armed:
            event.stop()
            event.prevent_default()

    def on_button_pressed(self, event):
        event.stop()
        if self.armed:
            self.dismiss((self.ev["q"], event.button.name))

    def action_refuse(self):
        if self.armed:
            self.dismiss((self.ev["q"], self.ev["answers"][-1][1]))
