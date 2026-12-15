"""The terminal's prompt: a Textual TextArea that acts as the one-line Input did for one line (the same editing keys, history, Ctrl+R, Tab,
`.value`, `.cursor_position`) and grows with its text. Enter sends; Shift+Enter, Alt+Enter and Ctrl+J add a line. A bracketed paste keeps
every line, and a big one stands in the text as a token (tmk/composer.py); Ctrl+V reads the system clipboard (tmk/clipboard.py).

`spans` (where a multi-line paste, or a recalled multi-line entry, sits in the text) keep the `@path` words of a pasted log from being looked up."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from typing import ClassVar

from rich.cells import cell_len
from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.widgets import TextArea

from . import clipboard, composer
from .composer import Pastes
from .panels import clean

PROMPT_ROWS = 12                 # the prompt grows to this many rows, a third of the screen at most, then scrolls
NEWLINE_KEYS = {"shift+enter", "alt+enter", "ctrl+j", "shift+\r", "\r"}      # \r: xterm's modifyOtherKeys form of Alt+Enter
FOLD_INPUT = 8                # an input of more lines than this is folded in the transcript, to the first SHOW_INPUT
SHOW_INPUT = 6
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def strip_controls(text: str) -> str:
    """Pasted text without the control bytes a terminal would act on (escape sequences): only the line end and the tab stay."""
    return _CONTROL.sub("", text)


def tidy(text: str) -> str:
    """The text to send: one line is stripped as always, several keep their inner layout and lose only the blank lines around them."""
    rows = text.split("\n")
    while rows and not rows[0].strip():
        rows.pop(0)
    while rows and not rows[-1].strip():
        rows.pop()
    return rows[0].strip() if len(rows) == 1 else "\n".join(rows)


def fold_input(text: str) -> str:
    """What the transcript shows of an input: a long one as its first lines and a count."""
    rows = text.split("\n")
    return text if len(rows) <= FOLD_INPUT else "\n".join(rows[:SHOW_INPUT]) + f"\n[... +{len(rows) - SHOW_INPUT} lines]"


def shift_spans(spans: list, start: int, end: int, n: int) -> list:
    """`spans` ([a, b] index ranges) after the text between `start` and `end` was replaced by `n` characters. Text inserted inside a span
    belongs to it, text that replaces the edge of one does not, and a span that is wholly replaced is gone."""
    cut, out = end - start, []
    for a, b in spans:
        if b <= start:
            out.append([a, b])
        elif a >= end:
            out.append([a + n - cut, b + n - cut])
        else:
            lo, hi = (a if a < start else start + n), (b + n - cut if b > end else start)
            if hi > lo:
                out.append([lo, hi])
    return out


def visible(text: str, spans: list) -> str:
    """`text` with the multi-line pasted ranges blanked out, so that no `@path` word in them is looked up."""
    for a, b in spans:
        text = text[:a] + re.sub(r"\S", " ", text[a:b]) + text[b:]
    return text


def unseen(text: str, spans: list) -> list[str]:
    """The `@path` words of `text` that name a file but came in by a multi-line paste: they are not attached, and the user is told."""
    words = dict.fromkeys(w for a, b in spans for w in re.findall(r"(?<!\S)@(\S+)", text[a:b]))
    return [w for w in words if os.path.isfile(os.path.expanduser(w))][:8]


def pictures(pastes: Pastes, text: str):
    """(attachments, errors) of the `[Image #N]` tokens of `text`, in the order of the tokens."""
    from .brains import (
        Attachment,  # lazy: the brains module is optional until a turn needs it
    )
    found, errors = [], []
    for n in pastes.used(text, "image"):
        path, name = pastes.images[n], f"image-{n}"
        try:
            if os.path.getsize(path) > clipboard.MAX_IMAGE:
                errors.append(f"[Image #{n}]: over {clipboard.MAX_IMAGE >> 20} MB")
                continue
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            errors.append(f"[Image #{n}]: the picture is gone ({os.path.basename(path)})")
            continue
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        mime = next((m for m, e in clipboard.EXT.items() if e == ext), "image/png")
        if not clipboard.magic(mime, data):
            errors.append(f"[Image #{n}]: not a valid {ext.upper()} picture")
            continue
        found.append(Attachment(f"{name}.{ext}", mime, data))
    return found, errors


class Prompt(TextArea):
    """The prompt: history with the unsent draft, Ctrl+R search, Tab completion, newlines, pastes and pictures."""

    BINDINGS: ClassVar[list] = [
        Binding("up", "up", show=False), Binding("down", "down", show=False),
        Binding("ctrl+p", "history(-1)", show=False), Binding("ctrl+n", "history(1)", show=False),
        Binding("ctrl+r", "search", show=False), Binding("tab", "complete", show=False), Binding("ctrl+d", "eof", show=False),
        Binding("pageup", "app.page(-1)", show=False), Binding("pagedown", "app.page(1)", show=False),
        Binding("ctrl+v", "clip", show=False), Binding("enter", "submit", show=False),
        Binding("home,ctrl+a", "line_start", show=False), Binding("end,ctrl+e", "line_end", show=False),
        Binding("shift+home", "line_start(True)", show=False), Binding("shift+end", "line_end(True)", show=False),
        Binding("ctrl+u,super+backspace", "kill_left", show=False), Binding("ctrl+k", "kill_right", show=False),
        Binding("ctrl+z,super+z", "noop", show=False), Binding("ctrl+y,super+y", "noop", show=False),      # the one-line prompt had no undo
        Binding("f6", "app.fkey('f6')", show=False), Binding("f7", "app.fkey('f7')", show=False),      # TextArea takes these two for "select line / all"
    ]

    class Submitted(Message):
        """Enter was pressed: `value` and `spans` are the line at that moment, whatever keys of the same burst do after it."""

        def __init__(self, prompt: Prompt):
            super().__init__()
            self.prompt, self.value, self.spans = prompt, prompt.value, list(prompt.spans)

    class Clipped(Message):
        """What Ctrl+V found, from its thread; `gen` says which prompt state asked."""

        def __init__(self, gen: int, clip: clipboard.Clip):
            super().__init__()
            self.gen, self.clip = gen, clip

    def __init__(self, placeholder: str = ""):
        super().__init__(soft_wrap=True, show_line_numbers=False, compact=True, highlight_cursor_line=False, placeholder=placeholder, id="prompt")
        self.pos, self.draft = None, ""          # history browsing: index (None = the draft) and the unsent line
        self.query_draft, self.hit = None, None  # Ctrl+R: the line to restore (None = not searching) and the match index
        self.pastes = Pastes()                   # the tokens of this session; numbered above the history at mount
        self.mine = None                         # what was last cut or copied from the prompt: its tokens are ours when it is pasted back
        self.spans: list[list[int]] = []         # where multi-line pastes sit in the text: [start, end] indexes
        self.saved = self.query_saved = []       # the spans of the draft that history browsing, and a search, put aside
        self.token_like: set[str] = set()        # the texts this session sent with a paste whose words read like a token: recalled, they are folded again
        self.rest = None                         # (step, text, cursor) as the history left them: the same key goes on from there
        self.gen = 0                             # counts the times the text was replaced: a Ctrl+V answer for an older one is dropped
        self.rows = 1
        self.offered = None                      # the input bar's newest offer (tmk/bar.py), for Tab's order
        self.entering = []                       # the lines of Enters whose binding has not run yet
        self.scratch = None                      # a folder for pictures when the cockpit has no state dir

    def on_mount(self):
        self.pastes = Pastes(seen=self.app.cockpit.history)

    def on_unmount(self):
        if self.scratch:
            shutil.rmtree(self.scratch, ignore_errors=True)

    # -- the text

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, text: str):
        self.load_text(text)

    @property
    def cursor_position(self) -> int:
        return self.document.get_index_from_location(self.cursor_location)

    @cursor_position.setter
    def cursor_position(self, index: int):
        self.move_cursor(self.document.get_location_from_index(max(0, min(index, len(self.text)))))

    def load_text(self, text: str):
        self.spans = []
        self.suggestion = ""
        super().load_text(text)

    def set(self, text: str, spans=(), cursor: int | None = None):
        """Replace the whole text; the spans that belong to it come along (none for a typed line)."""
        self.gen += 1
        self.load_text(text)
        self.spans = [list(s) for s in spans]
        self.cursor_position = len(text) if cursor is None else cursor

    def edit(self, edit):
        if not edit.text:      # Textual keeps the ghost when text is deleted
            self.suggestion = ""
        a, b = (self.document.get_index_from_location(x) for x in sorted((edit.from_location, edit.to_location)))
        result = super().edit(edit)
        self.spans = shift_spans(self.spans, a, b, len(edit.text))
        return result

    def put(self, text: str):
        """Type `text` at the cursor, over the selection."""
        self.replace(text, *self.selection, maintain_selection_offset=False)

    def on_text_area_changed(self, event):
        event.stop()
        if not self.text:
            self.spans = []
        self.fit()
        if self.query_draft is not None:
            self.find(len(self.app.cockpit.history))
        self.ask_bar()

    def on_text_area_selection_changed(self, event):
        self.guard()

    # -- the input bar: grey text after the cursor, only for one typed line with the cursor at its end (typing along it keeps it)

    def ready(self) -> bool:
        """The ghost may be shown, and taken, only now: one typed line, the cursor at its end, nothing selected, no search, and nothing waits for the user's word."""
        return bool(self.text) and self.query_draft is None and self.pos is None and "\n" not in self.text and not self.spans and self.selection.is_empty \
            and self.cursor_position == len(self.text) and not self.app.cockpit.waiting()

    def guard(self):
        """A ghost (and the hint) that may not be shown now goes: called when the cursor moved, and when the cockpit says something."""
        if not self.ready():
            self.suggestion = ""
            if self.app.hint:
                self.app.hint = ""
                self.app.refresh_status()

    def ask_bar(self):
        self.offered = None
        self.app.bar_ask(self.text if self.ready() else None)

    def offer(self, o):
        """The bar's answer for the text `o.text`, if the prompt still holds it. A ghost that does not fit whole on the row is dropped: its tail would hide."""
        if o.text != self.text or not self.ready():
            return
        self.offered = o
        self.suggestion = o.ghost[len(o.text):] if cell_len(o.ghost) < self.content_size.width else ""
        self.app.hint = o.hint
        self.app.refresh_status()

    def take(self, word: bool = False) -> bool:
        """Put the ghost (or its first word) into the text, if it may be shown at this moment; False when it is not taken. Keys queued together (Left, Right) find
        the text as the last one left it, and the ghost is dropped when it no longer holds."""
        self.guard()
        if not self.suggestion:
            return False
        text = (re.match(r"\s*\S+", self.suggestion) or self.suggestion)[0] if word else self.suggestion
        self.insert(text)
        for m in self.entering:      # an Enter that came after this key in the same burst sends what was taken; one that came before sends the line as it was
            m.value += text
        return True

    def action_cursor_right(self, select: bool = False):
        if select:      # a selection never takes it (Textual would)
            self.suggestion = ""
        elif self.take():
            return
        super().action_cursor_right(select)

    def action_cursor_word_right(self, select: bool = False):
        if select:
            self.suggestion = ""
        elif self.take(True):
            return
        super().action_cursor_word_right(select)

    # -- height

    def fit(self):
        """One row for one line, then as many as the wrapped text needs, to a third of the screen; the windows follow."""
        high = self.app.size.height
        want = max(1, min(self.wrapped_document.height, PROMPT_ROWS, high // 3, high - 8))
        if want != self.rows:
            self.rows = want
            self.styles.height = want
            self.app.refit()

    def on_resize(self, event):
        self.suggestion = ""
        self.call_after_refresh(self.fit)
        self.call_after_refresh(self.ask_bar)

    # -- keys

    async def _on_key(self, event: events.Key):
        if event.key == "enter":
            event.prevent_default()
            if self.screen.is_current:      # (else the window of a question gets the key)
                self.entering.append(self.Submitted(self))      # the line as it is now; the binding below sends it, in order with the keys that bind (Right before Enter has taken the ghost by then)
        elif event.key in NEWLINE_KEYS:
            event.stop()
            event.prevent_default()
            if self.query_draft is None:
                self.put("\n")

    def action_noop(self):
        pass

    def action_submit(self):
        if self.entering:
            self.post_message(self.entering.pop(0))

    def action_line_start(self, select: bool = False):
        self.move_cursor((self.cursor_location[0], 0), select=select)

    def action_line_end(self, select: bool = False):
        if not select and self.take():
            return
        row = self.cursor_location[0]
        self.move_cursor((row, len(self.document[row])), select=select)

    def action_kill_left(self):
        row, col = self.cursor_location
        if col and self.selection.is_empty:
            self.delete((row, 0), (row, col), maintain_selection_offset=False)
        else:
            self.action_delete_left()

    def action_kill_right(self):
        row, col = self.cursor_location
        if col < len(self.document[row]) and self.selection.is_empty:
            self.delete((row, col), (row, len(self.document[row])), maintain_selection_offset=False)
        else:
            self.action_delete_right()

    def token_at(self, backwards: bool):
        """(start, end) of the token that Backspace (`backwards`) or Delete would touch: one the cursor is beside or inside."""
        i = self.cursor_position
        return next(((a, b) for a, b, _, _ in self.pastes.tokens(self.text) if (a < i <= b if backwards else a <= i < b)), None)

    def drop(self, token):
        loc = self.document.get_location_from_index
        self.delete(loc(token[0]), loc(token[1]), maintain_selection_offset=False)

    def action_delete_left(self):
        if token := self.selection.is_empty and self.token_at(True):
            return self.drop(token)
        super().action_delete_left()

    def action_delete_right(self):
        if token := self.selection.is_empty and self.token_at(False):
            return self.drop(token)
        super().action_delete_right()

    def row(self) -> int:
        """The cursor's row on the screen: wrapped rows count."""
        return self.wrapped_document.location_to_offset(self.cursor_location).y

    def resting(self, step: int) -> bool:
        """Nothing was touched since the history put this text here: the key that brought it goes on (either key, for a line that only wraps)."""
        return self.rest is not None and self.rest[1:] == (self.text, self.cursor_position) and (self.rest[0] == step or "\n" not in self.text)

    def action_up(self):
        if self.query_draft is None and self.row() > 0 and not self.resting(-1):
            return self.action_cursor_up()
        self.action_history(-1)

    def action_down(self):
        if self.query_draft is None and self.row() < self.wrapped_document.height - 1 and not self.resting(1):
            return self.action_cursor_down()
        self.action_history(1)

    # -- paste and Ctrl+V

    def _on_paste(self, event: events.Paste):
        event.stop()
        event.prevent_default()
        self.paste(event.text)

    def paste(self, text: str):
        """Insert pasted text: every line is kept, a big paste becomes a token, and a multi-line one leaves a span."""
        text = strip_controls(composer.newlines(text))
        if not text:
            return
        if self.query_draft is not None:      # the query of a search is one line
            return self.put(text.replace("\n", " "))
        back = text == self.mine and next(self.pastes.tokens(text), None) is not None      # cut here and put back: its tokens go on standing for their texts
        if composer.needs_token(text) and not back:
            return self.put(self.pastes.add_text(text))
        start = self.document.get_index_from_location(min(*self.selection))
        self.put(text)
        if "\n" in text:
            self.spans.append([start, start + len(text)])

    def action_cut(self):
        super().action_cut()
        self.mine = composer.newlines(self.app.clipboard)

    def action_copy(self):
        super().action_copy()
        self.mine = composer.newlines(self.app.clipboard)

    def action_clip(self):
        if self.query_draft is not None:
            return
        state = getattr(getattr(getattr(self.app.cockpit, "runtime", None), "state", None), "path", None)
        if not state:
            self.scratch = self.scratch or tempfile.mkdtemp(prefix="tmk-paste-")
        threading.Thread(target=self.fetch, args=(self.gen, state or self.scratch), daemon=True).start()

    def fetch(self, gen: int, folder: str):
        try:
            clip = clipboard.read(folder, lambda: list(self.pastes.images.values()))
        except Exception as e:   # noqa: BLE001 - the thread must always answer
            clip = clipboard.Clip("note", f"Ctrl+V failed: {type(e).__name__}")
        self.post_message(self.Clipped(gen, clip))

    def on_prompt_clipped(self, m: Clipped):
        m.stop()
        if m.clip.kind == "note":
            return self.app.note(m.clip.value)
        if self.app.leaving:
            return None
        if m.gen != self.gen:      # the line was sent or replaced meanwhile: there is nothing to put it in
            return self.app.note("the clipboard was read after that text was sent or replaced: nothing was pasted, press Ctrl+V again", "warn")
        return self.paste(m.clip.value) if m.clip.kind == "text" else self.put(self.pastes.add_image(m.clip.value))

    # -- history

    def recall(self, text: str, up: bool = False):
        """An entry of the history in the prompt. One of several lines is a span, as a multi-line paste is: its `@path` words are not looked up."""
        was, text = text, strip_controls(composer.newlines(text))      # the browser's lines are in the history too, as they came
        if composer.holds_text_token(text) or was in self.token_like:
            return self.set(self.pastes.add_text(text))      # words that read like a token, never one of ours: those went out in full
        if "\n" not in text:
            self.set(text)
        else:
            self.set(text, [[0, len(text)]], text.index("\n") if up else None)

    def action_history(self, step: int):
        self.accept()
        h = self.app.cockpit.history
        if self.pos is None:
            if step > 0:
                return
            self.draft, self.pos, self.saved = self.value, len(h), self.spans
        i = self.pos + step
        if i < 0:
            return
        if i >= len(h):
            self.pos = None
            return self.set(self.draft, self.saved)
        self.pos = i
        self.recall(h[i], up=step < 0)
        self.rest = (step, self.text, self.cursor_position)

    # Ctrl+R: the typed text is the query, the match shows above the prompt; Enter puts it on the line, Esc restores the draft.
    def action_search(self):
        if self.query_draft is None:
            self.query_draft, self.hit, self.query_saved = self.value, None, self.spans
            self.set("")
            return self.app.searching(self)
        self.find(len(self.app.cockpit.history) if self.hit is None else self.hit, keep=True)

    def find(self, before: int, keep: bool = False):
        """The newest entry below index `before` that holds the query (another one than the current match)."""
        h, q = self.app.cockpit.history, self.value.lower()
        cur = h[self.hit] if keep and self.hit is not None else None
        self.hit = next((i for i in range(before - 1, -1, -1) if q and q in h[i].lower() and h[i] != cur), self.hit if keep else None)
        self.app.searching(self)

    def accept(self, restore: bool = False):
        if self.query_draft is None:
            return
        h, draft = self.app.cockpit.history, self.query_draft
        take = not (restore or self.hit is None)
        self.query_draft, hit = None, self.hit
        self.hit = None
        if take:
            self.recall(h[hit])
        else:
            self.set(draft, self.query_saved)
        self.app.searching(self)

    def action_complete(self):
        self.accept()
        row, col = self.cursor_location
        line = self.document[row]
        left, right = line[:col], line[col:]
        word = re.search(r"\S*$", left)
        head, word = left[:word.start()], word.group()
        try:
            cands = sorted(set(self.app.cockpit.complete(left)))
        except Exception:   # noqa: BLE001 - completion is a convenience: no candidates is the answer
            cands = []
        if (o := self.offered) and o.text == left and o.tab:      # the input bar's order; what it left out follows
            cands = [*(c for c in o.tab if c in cands), *(c for c in cands if c not in o.tab)]
        if not cands:
            return self.app.bell()
        if len(cands) == 1:
            new = cands[0] + ("" if cands[0].endswith("/") or right.startswith(" ") else " ")
        else:
            new = max(os.path.commonprefix(cands), word, key=len)
            self.app.note("options: " + "  ".join(map(clean, cands[:40])) + (f"  ... +{len(cands) - 40}" if len(cands) > 40 else ""))
        self.replace(new, (row, len(head)), (row, col), maintain_selection_offset=False)

    def action_eof(self):
        if self.value:
            return self.action_delete_right()
        self.app.run_worker(self.app.leave(), exclusive=True)
