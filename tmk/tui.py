"""`run.py --tui`: the terminal frontend of the cockpit (docs/ARCHITECTURE.md). It only renders Cockpit events.

Keys: Input already gives Left/Right, Home/End, Ctrl+A/E/W/U/K; this file adds history (Up/Down, Ctrl+P/N), Ctrl+R search, Tab
completion and shell-style Ctrl+C / Ctrl+D. Ctrl+C copies first when text is selected (drag with the mouse; Shift+drag uses the
terminal's own selection). A turn runs in a daemon thread and its events reach the UI as messages, so the UI loop never waits
on the kernel and a stuck turn cannot keep the process alive. Shift+Tab walks from the prompt to the UI widgets, Esc returns."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import threading
import time

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.message import Message
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Select, Static

WIDE = 100            # columns from which the telemetry pane shows; below it one status line carries the essentials
DOUBLE_TAP = 2.0      # seconds: a second Ctrl+C on an empty line leaves
LEAVE_WAIT = 2.0      # seconds to wait for a cancelled turn before leaving anyway
MAX_ATTACH = 10 * 1024 * 1024
MAX_CHARS = 20000     # per event: a runaway output must not freeze the transcript
MAX_ROWS = 1000       # transcript widgets kept
FOLD_LINES = 6        # lines of a page a brain fetched that the transcript keeps; the rest is one summary line
SPIN = "|/-\\"          # the busy bar's spinner: plain ASCII, it must draw in any terminal
HELP = "Enter sends, Tab completes, Ctrl+R searches history, Ctrl+C cancels, Ctrl+D leaves"
_ESC = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[PX^_][^\x1b]*\x1b\\|\x1b.?")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_ATTACH = re.compile(r"(?<!\S)@(\S+)")
BLOCKS = "▁▂▃▄▅▆▇█"


def clean(v) -> str:
    """Text from the kernel, a brain or a payload, made safe for a terminal: escape sequences and control characters go,
    and it is only ever shown as a literal (Text/Content), never parsed as markup."""
    return _CTRL.sub("", _ESC.sub("", str(v)).replace("\t", "    ").replace("\r\n", "\n").replace("\r", "\n"))


def clip(s: str) -> str:
    return s if len(s) <= MAX_CHARS else s[:MAX_CHARS] + f"\n[... {len(s) - MAX_CHARS} more characters]"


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
        return clean(" ".join(f"{k}={x}" for k, x in v.items()) or "-")
    return clean(v)


def seconds(t: float) -> str:
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def attach(line: str):
    """(attachments, errors) for the `@path` words of a line. A word only counts when the file exists, or when it looks like
    a path (a `/` or an extension), so `mail bob@x.com` and `@someone` are plain text. The first error stops the send."""
    from .brains import Attachment   # lazy: the brains module is optional until a turn needs it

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
            mime = mimetypes.guess_type(path)[0] or ""
            if not mime.startswith("image/"):
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    errors.append(f"@{word}: neither an image nor text")
                    continue
                mime = mime if mime.startswith("text/") else "text/plain"
            found.append(Attachment(os.path.basename(path), mime, data))
    return found, errors


# ---- UI blocks: one small builder per block type (tmk/ui_schema.py) -------------------------------------------------

def _plain(s) -> Static:
    return Static(Text(clip(clean(s))), markup=False)


def _bars(b) -> str:
    out, w = [], max([len(clean(x)) for x in b["labels"]] or [0])
    for s in b["series"]:
        vals = s["values"]
        out.append(clean(s["name"]))
        if b["kind"] == "bar":
            top = max((abs(v) for v in vals), default=0) or 1
            out += [f"  {clean(l):<{w}} {'█' * round(abs(v) / top * 24):<24} {v:g}" for l, v in zip(b["labels"], vals)]
        else:
            step = max(1, -(-len(vals) // 60))
            pts = vals[::step]
            lo, hi = min(pts, default=0), max(pts, default=0)
            line = "".join(BLOCKS[round((v - lo) / ((hi - lo) or 1) * 7)] for v in pts)
            span = f"{clean(b['labels'][0])} .. {clean(b['labels'][-1])}" if b["labels"] else ""
            out.append(f"  {line}  min {lo:g} max {hi:g}  {span}")
    return "\n".join(out)


def caption(label) -> Content:
    return Content(f"< {clean(label)} >")   # plain text, so a button is a button without borders or colour


def _table(b, ref) -> DataTable:
    t = DataTable(cursor_type="row")
    t.add_columns(*[Text(clean(c)) for c in b["columns"]])
    for i, row in enumerate(b["rows"]):
        t.add_row(*[Text(clean(c)) for c in row], key=str(i))
    t.styles.height = min(len(b["rows"]) + 1, 12)
    t.ref, t.block = ref, b
    return t


def _button(b, ref) -> Button:
    w = Button(caption(b["label"]), compact=True)
    w.ref = ref
    return w


class Form(Vertical):
    """Fields and one submit button; `values()` is what the callback template is filled from."""

    def __init__(self, b, ref):
        super().__init__(classes="form")
        self.ref, self.fields, self.b = ref, {}, b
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

    def compose(self) -> ComposeResult:
        for f in self.b["fields"]:
            kind, w = self.fields[f["name"]]
            if kind != "checkbox":
                yield Label(Content(clean(f.get("label") or f["name"])))
            yield w
        yield Button(caption(self.b.get("submit_label") or "Submit"), compact=True)

    def values(self) -> dict:
        out = {}
        for name, (kind, w) in self.fields.items():
            v = w.value
            if kind == "number":
                v = int(v) if re.fullmatch(r"-?\d+", v or "") else float(v) if re.fullmatch(r"-?\d*\.\d+", v or "") else ""
            out[name] = "" if kind == "select" and not isinstance(v, str) else v
        return out


BUILDERS = {
    "text": lambda b, ref: _plain(b["text"]),
    "table": _table,
    "chart": lambda b, ref: _plain(_bars(b)),
    "form": Form,
    "button": _button,
    "image": lambda b, ref: _plain(f"[image: {b.get('alt') or 'no description'}] open it with --ui"),
    "html": lambda b, ref: _plain("[html mini-app] open it with --ui"),
}


# ---- widgets and messages -------------------------------------------------------------------------------------------------

class Incoming(Message):
    """Something from another thread: a cockpit event, a telemetry dict, or the end of a turn (kind, value)."""

    def __init__(self, kind: str, value=None):
        super().__init__()
        self.kind, self.value = kind, value


class Prompt(Input):
    """The one-line prompt: history with the unsent draft, Ctrl+R search, Tab completion."""

    BINDINGS = [
        Binding("up,ctrl+p", "history(-1)", show=False), Binding("down,ctrl+n", "history(1)", show=False),
        Binding("ctrl+r", "search", show=False), Binding("tab", "complete", show=False), Binding("ctrl+d", "eof", show=False),
    ]

    def __init__(self):
        super().__init__(placeholder=HELP, compact=True, id="prompt")
        self.pos, self.draft = None, ""          # history browsing: index (None = the draft) and the unsent line
        self.query_draft, self.hit = None, None  # Ctrl+R: the line to restore (None = not searching) and the match index

    def set(self, text: str):
        self.value = text
        self.cursor_position = len(text)

    def action_history(self, step: int):
        self.accept()
        h = self.app.cockpit.history
        if self.pos is None:
            if step > 0:
                return
            self.draft, self.pos = self.value, len(h)
        i = self.pos + step
        if i < 0:
            return
        if i >= len(h):
            self.pos = None
            return self.set(self.draft)
        self.pos = i
        self.set(h[i])

    # Ctrl+R: the typed text is the query, the match shows above the prompt; Enter puts it on the line, Esc restores the draft.
    def action_search(self):
        if self.query_draft is None:
            self.query_draft, self.hit = self.value, None
            self.set("")
            return self.app.searching(self)
        self.find(len(self.app.cockpit.history) if self.hit is None else self.hit, keep=True)

    def find(self, before: int, keep: bool = False):
        """The newest entry below index `before` that holds the query (another one than the current match)."""
        h, q = self.app.cockpit.history, self.value.lower()
        cur = h[self.hit] if keep and self.hit is not None else None
        self.hit = next((i for i in range(before - 1, -1, -1) if q and q in h[i].lower() and h[i] != cur), self.hit if keep else None)
        self.app.searching(self)

    def on_input_changed(self, event: Input.Changed):
        if self.query_draft is not None:
            self.find(len(self.app.cockpit.history))

    def accept(self, restore: bool = False):
        if self.query_draft is None:
            return
        h, draft = self.app.cockpit.history, self.query_draft
        line = draft if restore or self.hit is None else h[self.hit]
        self.query_draft = self.hit = None
        self.set(line)
        self.app.searching(self)

    def action_complete(self):
        self.accept()
        left, right = self.value[:self.cursor_position], self.value[self.cursor_position:]
        word = re.search(r"\S*$", left)
        head, word = left[:word.start()], word.group()
        try:
            cands = sorted(set(self.app.cockpit.complete(left)))
        except Exception:
            cands = []
        if not cands:
            return self.app.bell()
        if len(cands) == 1:
            new = cands[0] + ("" if cands[0].endswith("/") or right.startswith(" ") else " ")
        else:
            new = max(os.path.commonprefix(cands), word, key=len)
            self.app.note("options: " + "  ".join(map(clean, cands[:40])) + (f"  ... +{len(cands) - 40}" if len(cands) > 40 else ""))
        self.value = head + new + right
        self.cursor_position = len(head + new)

    def action_eof(self):
        if self.value:
            return self.action_delete_right()
        self.app.run_worker(self.app.leave(), exclusive=True)


# ---- the app ----------------------------------------------------------------------------------------------------------------

class Tui(App):
    TITLE = "tmk-os"
    ENABLE_COMMAND_PALETTE = False   # Ctrl+P is "previous line" for a shell user
    BINDINGS = [Binding("ctrl+c", "interrupt", show=False, priority=True), Binding("ctrl+q", "noop", show=False),
                Binding("escape", "back", show=False)]
    CSS = """
    Screen { background: ansi_default; color: ansi_default; }
    #main { height: 1fr; }
    #transcript { width: 1fr; padding: 0 1; background: ansi_default; }
    #transcript > Static { width: 100%; }
    #telemetry { width: 36; padding: 0 1; border-left: tall ansi_bright_black; background: ansi_default; }
    #search { height: 1; padding: 0 1; text-style: bold; }
    #promptrow { height: 1; }
    #ptag { width: auto; padding: 0 0 0 1; text-style: bold; }
    #prompt { width: 1fr; background: ansi_default; border: none; padding: 0; }
    #transcript { scrollbar-size-vertical: 1; scrollbar-background: ansi_default; scrollbar-color: ansi_bright_black; }
    .form Input { text-style: underline; }
    #status { height: 1; padding: 0 1; text-style: reverse; }
    .ui { height: auto; border: round ansi_bright_black; padding: 0 1; margin: 1 0; }
    .ui > * { margin: 0 0 1 0; }
    .form { height: auto; }
    DataTable, Select, Button { background: ansi_default; color: ansi_default; }
    Button { min-width: 10; text-style: bold; }
    Button:focus { text-style: bold reverse; }
    DataTable > .datatable--header { background: ansi_default; text-style: bold underline; }
    DataTable > .datatable--cursor { background: ansi_default; color: ansi_default; text-style: bold reverse; }
    Input { background: ansi_default; color: ansi_default; border: none; }
    """

    def __init__(self, cockpit, notice="", close=None):
        super().__init__(ansi_color=True)
        self.cockpit, self.notice, self.closer, self.saving = cockpit, notice, close, False
        self.turn = None                 # the running turn's thread
        self.since, self.status, self.tele = 0.0, "", {}
        self.cc_at = 0.0                 # when the last idle Ctrl+C came
        self.leaving = False
        self.stop = threading.Event()    # ends the telemetry poller
        self.poke = threading.Event()    # poll now (a turn just ended)

    def compose(self) -> ComposeResult:
        with Horizontal(id="main"):
            yield VerticalScroll(id="transcript")
            yield Static(id="telemetry", markup=False)
        yield Static(id="search", markup=False)
        with Horizontal(id="promptrow"):
            yield Label(Content("> "), id="ptag")
            yield Prompt()
        yield Static(id="status", markup=False)

    def on_mount(self):
        self.query_one("#transcript").anchor()
        self.query_one("#search").display = False
        self.query_one(Prompt).focus()
        for ev in self.cockpit.events():    # what was said before the screen existed (startup notes, a turn from --ui)
            self.show(ev)
        if self.notice:                     # local to this screen, never a cockpit event: brains see events, and a URL holds a token
            self.note(self.notice)
        self.unsubscribe = self.cockpit.subscribe(lambda ev: self.post_message(Incoming("event", ev)))
        threading.Thread(target=self.poll, daemon=True).start()
        self.set_interval(0.25, self.refresh_status)
        self.on_resize()

    def on_unmount(self):
        self.stop.set()
        self.poke.set()
        try:
            self.unsubscribe()
        except Exception:
            pass

    def poll(self):
        """Telemetry on its own thread: if the runtime is slow to answer, only this thread waits."""
        while not self.stop.is_set():
            try:
                self.post_message(Incoming("tele", dict(self.cockpit.telemetry())))
            except Exception:
                pass
            self.poke.wait(0.5)
            self.poke.clear()

    # -- transcript

    def add(self, *widgets):
        try:
            t = self.query_one("#transcript")
        except NoMatches:   # a late event of a turn that outlived the screen
            return
        t.mount(*widgets)
        for old in list(t.children)[:-MAX_ROWS]:
            old.remove()

    def note(self, text, style="dim"):
        self.add(Static(Text(clip(clean(text)), style=style), markup=False))

    def show(self, ev: dict):
        kind, text = ev.get("type"), ev.get("text", "")
        if kind == "input":
            names = ev.get("attachments") or []
            self.note("> " + text + (f"   (attached: {', '.join(map(str, names))})" if names else ""), "bold")
        elif kind == "output":
            self.note(self.folded(text.rstrip("\n"), ev) if ev.get("fold") else text.rstrip("\n"), "")
        elif kind == "say":
            self.note(f"{ev.get('brain') or 'brain'}: {text}", "")
        elif kind == "error":
            self.note(f"error: {text}", "bold red")
        elif kind == "status":
            self.status = clean(text)
        elif kind == "done":
            if ev.get("cancelled"):
                self.note(f"cancelled after {ev.get('seconds') or 0:.1f} s", "bold yellow")
            elif ev.get("ok") is False:
                self.note("turn failed", "bold red")
        elif kind == "ui" and not ev.get("view"):   # a view repeats what was just printed: the text is enough here
            self.show_ui(ev)

    @staticmethod
    def folded(text: str, ev: dict) -> str:
        """A page a brain fetched is raw material for its next step: its first lines and a summary, not a screenful of JSON that
        looks like an answer. The brain has all of it; `curl -o FILE URL` keeps a copy."""
        rows = text.split("\n")
        if len(rows) <= FOLD_LINES and len(text) <= 600:
            return text
        head = "\n".join(r if len(r) <= 160 else r[:160] + "..." for r in rows[:FOLD_LINES])
        return f"{head}\n[... {ev.get('cmd') or 'fetch'}: {len(rows)} lines, {ev.get('chars') or len(text)} characters; the brain has the whole text]"

    def show_ui(self, ev: dict):
        p, uid = ev.get("payload") or {}, ev.get("ui")
        card = Vertical(classes="ui")
        card.border_title = clean(p.get("title", "ui")) + (f"  (pinned as {clean(ev['pinned'])})" if ev.get("pinned") else "")
        try:
            widgets = [BUILDERS[b["type"]](b, (uid, i)) for i, b in enumerate(p.get("blocks", []))]
        except Exception as e:
            return self.note(f"error: cannot show this ui: {type(e).__name__}", "bold red")
        self.add(card)
        card.mount(*widgets)

    def on_incoming(self, m: Incoming):
        if m.kind == "event":
            self.show(m.value)
        elif m.kind == "tele":
            self.tele = m.value
        elif m.kind == "ended":
            self.turn, self.status = None, ""
            if m.value:
                self.note(f"error: {clean(m.value)}", "bold red")
            self.poke.set()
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
        info = "" if self.size.width >= WIDE else f" | brain {fmt(t.get('brain'))} | {fmt(t.get('tok_s'))} tok/s | net {net}"
        bar = f"{self.state()} | " + ("Ctrl+C cancels" if self.turn else "Ctrl+D leaves") + info
        self.query_one("#status").update(Text(bar.ljust(max(self.size.width - 2, 0))))
        rows = [("tok/s", fmt(t.get("tok_s"))), ("context tokens", fmt(t.get("context_tokens"))),
                ("instructions", fmt(t.get("instructions"))), ("weights MB", fmt(t.get("weights_mb"))),
                ("grown tools", fmt(t.get("tools"))), ("brain", fmt(t.get("brain"))), ("last POST", fmt(t.get("post"))), ("net", net),
                ("reflexes", fmt(t.get("reflexes"))), ("reflex hits", fmt(t.get("reflex_hits"))), ("brain calls", fmt(t.get("brain_calls"))),
                ("memories", fmt(t.get("memories")))]
        self.query_one("#telemetry").update(Text(f"{self.state()}\n\n" + "\n".join(f"{k:<15}{v}" for k, v in rows)))

    def on_resize(self, event=None):
        self.query_one("#telemetry").display = self.size.width >= WIDE
        self.refresh_status()

    def searching(self, p: Prompt):
        on, h = p.query_draft is not None, self.cockpit.history
        self.query_one("#ptag").update(Content("search: " if on else "> "))
        bar = self.query_one("#search")
        bar.display = on
        if on:
            bar.update(Text("match: " + (clean(h[p.hit]) if p.hit is not None else "(none)" if p.value else "(type to search)")))

    # -- turns

    def start(self, fn, *args, status=""):
        self.turn, self.since, self.status = threading.Thread(target=self.work, args=(fn, args), daemon=True), time.monotonic(), status
        self.turn.start()
        self.refresh_status()

    def work(self, fn, args):
        err = None
        try:
            fn(*args)
        except Exception as e:
            err = str(e) or type(e).__name__
        self.post_message(Incoming("ended", err))

    def busy(self) -> bool:
        if self.turn:
            self.note("busy: a turn is running. The line is kept; Ctrl+C cancels the turn.", "bold yellow")
        return bool(self.turn)

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        p = event.input
        if not isinstance(p, Prompt):
            return self.fire_form(p)
        if p.query_draft is not None:
            return p.accept()
        line = p.value.strip()
        if not line:
            return
        if line in ("exit", "quit"):
            return self.run_worker(self.leave(), exclusive=True)
        if self.busy():
            return
        found, errors = attach(line) if _ATTACH.search(line) else ([], [])
        if errors:
            for e in errors:
                self.note("error: " + e, "bold red")
            return self.note("nothing was sent; the line is kept", "dim")
        p.set("")
        p.pos = None
        self.start(self.cockpit.submit, line, found, status="thinking")

    # -- ui callbacks: each fires on a turn thread like a typed line

    def fire(self, ref, event=None, values=None):
        if not self.busy():
            self.start(self.cockpit.ui_event, ref[0], ref[1], event, values or {}, status="ui callback")

    def fire_form(self, w):
        form = next((a for a in w.ancestors_with_self if isinstance(a, Form)), None)
        if form:
            self.fire(form.ref, values=form.values())

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        b = event.button
        if hasattr(b, "ref"):
            self.fire(b.ref)
        else:
            self.fire_form(b)

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        t = event.data_table
        if hasattr(t, "block") and "on_row" in t.block:
            row = t.block["rows"][int(event.row_key.value)]
            self.fire(t.ref, values={**{str(i): v for i, v in enumerate(row)}, **dict(zip(t.block["columns"], row))})

    # -- keys

    def action_noop(self):
        pass

    def action_back(self):
        p = self.query_one(Prompt)
        p.accept(restore=True)
        p.focus()

    def action_interrupt(self):
        """Ctrl+C like a shell: copy a selection, else cancel the turn, else clear the line, else (twice) leave."""
        sel = self.screen.get_selected_text()
        if sel:
            self.copy_to_clipboard(sel)
            return self.screen.clear_selection()
        p = self.query_one(Prompt)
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
        if self.turn:
            self.note("leaving: cancelling the running turn", "bold yellow")
            self.cancel()
            end = time.monotonic() + LEAVE_WAIT
            while self.turn and time.monotonic() < end:
                await asyncio.sleep(0.05)
        if self.closer:                     # closing saves the files and can take seconds: say so, and keep the screen alive meanwhile
            self.saving = True
            self.note("saving...", "bold yellow")
            self.refresh_status()
            await asyncio.to_thread(self.closer)
        self.exit()


def run_tui(cockpit, notice="", close=None) -> None:
    """Runs until the user leaves. The caller owns the cockpit and closes it afterwards; `close`, when given, is called on leaving
    while the screen shows "saving...", and must be safe to call again. `notice` is a line for this screen only."""
    Tui(cockpit, notice, close).run()
