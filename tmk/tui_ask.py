"""The terminal's window for a question that only the user may answer (the `ask` event of `Cockpit._ask_user`: held actions, or a host that is not allowed).
Drawn by the screen itself: no app, card or brain can draw, press or imitate it, and what it answers goes back as the user's own typed line, with the
number of the question (`Cockpit.submit`), so that an answer to an older question does nothing. The focus starts on the button that refuses, and for the first
half second nothing answers, so a key typed for the prompt is not an answer; Esc refuses."""

from __future__ import annotations

from typing import ClassVar

from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Static

ARM = 0.5      # seconds before a key or a click may answer


class Ask(ModalScreen):
    DEFAULT_CSS = """
    Ask { align: center middle; }
    Ask > Vertical { width: 80%; max-width: 100; height: auto; max-height: 90%; border: thick $tmk-warn; background: $tmk-bg; padding: 1 2; }
    Ask VerticalScroll { height: auto; max-height: 12; }
    Ask Horizontal { height: auto; margin-top: 1; }
    Ask Button { margin-right: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "refuse", priority=True)]

    def __init__(self, ev):
        super().__init__()
        self.ev, self.armed = ev, False

    def compose(self):
        e = self.ev
        with Vertical():
            yield Static(Content(e["why"]), markup=False)
            yield Static(Content("\n".join(f"- {b}" for b in e["brief"])), markup=False)
            with Collapsible(title="Details"), VerticalScroll():
                yield Static(Content(e["details"]), markup=False)
            with Horizontal():
                for label, line in e["answers"]:
                    yield Button(label, name=line)

    def on_mount(self):
        self.query(Button).last().focus()      # the one that refuses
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
