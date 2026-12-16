"""`run.py --tui`: Textual's pilot drives the real app against a FakeCockpit. No kernel, no brain, no terminal."""
import asyncio
import contextlib
import os
import sys
import threading
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from textual.coordinate import Coordinate
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from tmk import theme, tui
from tmk.tui_ask import Ask


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """No Omarchy theme from the machine running the tests: the plain look unless a test writes one."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path / "home"


class FakeCockpit:
    """The Cockpit contract of docs/ARCHITECTURE.md, with a turn that can be made to block."""

    def __init__(self, history=(), block=False, obey_cancel=True):
        self.history, self.block, self.obey_cancel = list(history), block, obey_cancel
        self.subs, self.sent, self.ui_calls, self.answers, self.asked = [], [], [], [], []      # answers: (line, window) of a window's answer; asked: (line, ask) of every submit
        self.cancelled, self.release = threading.Event(), threading.Event()
        self.words = ["cat", "ls", "/home/", "/hub", "/home/a", "/home/b"]
        self.n = 1                                       # events() holds id 1
        self.router = types.SimpleNamespace(scores=self.scores)
        self.read_in = set()                             # the threads that read layers, pins and scores
        self.stall, self.in_submit = None, threading.Event()
        self.why, self.beside, self.refuse = "a turn is running", False, None   # what `beside_problem` says; the events of a line beside carry `beside`; Busy raised by `submit`

    def events(self, since=0):
        return [{"id": 1, "turn": 0, "type": "output", "text": "a note from startup", "cmd": "startup"}, *getattr(self, "before", [])]

    def subscribe(self, fn):
        self.subs.append(fn)
        return lambda: self.subs.remove(fn) if fn in self.subs else None

    def emit(self, type, **kw):
        self.n += 1
        for fn in list(self.subs):
            fn({"id": self.n, "turn": 1, "type": type, **kw})

    def _turn(self, line):
        if self.block:
            self.cancelled.wait(5) if self.obey_cancel else self.release.wait(5)
        if self.cancelled.is_set():
            return self.emit("done", ok=False, cancelled=True, seconds=0.1)
        self.emit("output", text=f"ran {line}\n", cmd=line, tokens=1, seconds=0.1)
        self.emit("done", ok=True, cancelled=False, seconds=0.1)

    def keep_line(self, line):
        self.history.append(line)

    def waiting(self):
        return False

    def beside_problem(self, line, atts=()):
        return self.why

    def beside_problem_ui(self, ui, block, event=None, values=None):
        return self.why

    stops = 0

    def submit(self, line, attachments=(), ask=None, window=None, since=None):
        self.asked.append((line, ask))
        if window is not None:
            self.answers.append((line, window))
        if self.refuse:
            self.in_submit.set()
            if self.stall is not None:
                assert self.stall.wait(5)      # the refusal comes when the test says: the user types meanwhile
            raise self.refuse
        self.sent.append((line, list(attachments)))
        self.history.append(line)
        tag = {"beside": True} if self.beside else {}
        self.emit("input", text=line, attachments=[a.name for a in attachments], **tag)
        if self.beside:
            self.emit("output", text=f"ran {line}\n", cmd=line, tokens=1, seconds=0.1, **tag)
            return self.emit("done", ok=True, cancelled=False, seconds=0.1, **tag)
        self._turn(line)

    def ui_event(self, ui, block, event=None, values=None):
        self.ui_calls.append((ui, block, event, values))
        self.emit("output", text="callback ok")

    def cancel(self):
        self.cancelled.set()
        return True

    def complete(self, text):
        w = text.split(" ")[-1]
        return [x for x in self.words if w and x.startswith(w)]

    def telemetry(self):
        return {"busy": False, "tok_s": 12.5, "context_tokens": 1234, "instructions": 99000, "tools": ["roll"], "weights_mb": 45.2,
                "brain": "claude", "post": "ok a1b2", "net": False, "engine_mb": 212.4, "refreshes": 0, "dma_reads": 41,
                "dma_read_bytes": 180234, "dma_writes": 9, "dma_write_bytes": 40211}

    def scores(self):
        self.read_in.add(threading.get_ident())
        return [{"task": "command", "brain": "claude", "tries": 12, "passes": 11, "seconds": 60.2, "avg_seconds": 5.017, "why": ""},
                {"task": "build", "brain": "gemma", "tries": 4, "passes": 2, "seconds": 80.0, "avg_seconds": 20.0, "why": "tc: bad type"}]

    def pins(self):
        self.read_in.add(threading.get_ident())
        return ["dice", "files"]

    def layers(self):
        self.read_in.add(threading.get_ident())
        return {"layers": [{"name": "base", "type": "BASE", "bytes": 179863987}, {"name": "user-fs.tmk", "type": "USER_FS", "bytes": 2310}],
                "tools": ["dice", "roll"]}


@contextlib.asynccontextmanager
async def session(cockpit, size=(120, 40), **kw):
    app = tui.Tui(cockpit, **kw)
    async with app.run_test(size=size) as pilot:
        yield app, pilot


def run(coro):
    asyncio.run(asyncio.wait_for(coro, 20))


async def typed(pilot, text):
    """Types into the focused input. Real key presses cost about 0.1 s each, so only two or three letters go through keys."""
    w = pilot.app.focused
    w.value += text
    w.cursor_position = len(w.value)
    await pilot.pause()


async def until(pilot, cond, what="condition"):
    end = time.monotonic() + 15                # a busy machine runs twelve of these at once; `run` ends a test at 20
    while time.monotonic() < end:
        if cond():
            return
        await pilot.pause(0.02)
    raise AssertionError("timed out waiting for " + what)


def shown(app):
    return "\n".join(str(w.content) for w in app.query("#transcript Static"))


def everything(app):
    return "\n".join(str(w.content) for w in app.query(Static))


def prompt(app):
    return app.query_one(tui.Prompt)


def test_submit_shows_input_and_output_and_clears_the_line():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            await pilot.press("l", "s", "space", "a")                    # real keys: Input's own editing is not re-tested
            await pilot.press("backspace", "enter")
            await until(pilot, lambda: "ran ls" in shown(app) and app.turn is None, "the output")
            assert fc.sent == [("ls", [])] and prompt(app).value == "" and "> ls" in shown(app)
            assert fc.asked == [("ls", 0)]      # a typed line says that no question window is on the screen
            assert "idle" in str(app.query_one("#status").content)
            await until(pilot, lambda: "claude" in str(app.query_one("#telemetry").content), "telemetry")
            tele = str(app.query_one("#telemetry").content)
            assert "12.5" in tele and "1,234" in tele and "roll" in tele and "45.2" in tele and "ok a1b2" in tele
    run(go())


def test_history_keeps_the_unsent_draft():
    async def go():
        async with session(FakeCockpit(["ls", "echo hi", "cat notes"])) as (app, pilot):
            await typed(pilot, "dra")
            seen = []
            for key in ("up", "up", "down", "down", "down"):
                await pilot.press(key)
                seen.append(prompt(app).value)
            assert seen == ["cat notes", "echo hi", "cat notes", "dra", "dra"]
    run(go())


def test_ctrl_r_searches_older_on_repeat_and_enter_accepts_without_sending():
    async def go():
        fc = FakeCockpit(["echo a", "ls", "echo b"])
        async with session(fc) as (app, pilot):
            await typed(pilot, "draft")
            await pilot.press("ctrl+r")
            await typed(pilot, "ECHO")
            assert "match: echo b" in str(app.query_one("#search").content)
            await pilot.press("ctrl+r")
            assert "match: echo a" in str(app.query_one("#search").content)
            await pilot.press("enter")
            assert prompt(app).value == "echo a" and not fc.sent and not app.query_one("#search").display
            await pilot.press("ctrl+r", "x", "escape")      # no match, Esc leaves with the line as it was
            assert prompt(app).value == "echo a"
            await pilot.press("ctrl+c")
            await pilot.press("ctrl+r")
            await typed(pilot, "nomatch")
            assert "(none)" in str(app.query_one("#search").content)
    run(go())


def test_tab_completes_one_candidate_and_fills_the_common_prefix_of_several():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            await typed(pilot, "ca")
            await pilot.press("tab")
            assert prompt(app).value == "cat "
            await pilot.press("ctrl+u")
            await typed(pilot, "cat /ho")
            await pilot.press("tab")
            assert prompt(app).value == "cat /home/"                     # /home/, /home/a, /home/b share "/home/"
            await pilot.press("tab")
            assert "options: /home/  /home/a  /home/b" in shown(app)
    run(go())


def test_ctrl_c_cancels_a_running_turn_and_keeps_the_prompt_editable():
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "slow")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            await typed(pilot, "next")                                   # editable while busy
            assert prompt(app).value == "next"
            await pilot.press("ctrl+c")
            await until(pilot, lambda: fc.cancelled.is_set() and app.turn is None, "the cancel")
            assert "cancelled after" in shown(app) and prompt(app).value == "next"
    run(go())


@pytest.mark.parametrize("end", ["done", "cancelled", "failed"])
def test_a_turn_a_window_started_makes_the_bar_busy_keeps_a_typed_line_and_ends_with_its_done(end):
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("input", text="[ui] why", attachments=[], app=True)           # an app's `ask`: the cockpit brackets it, the screen did not start it
            await until(pilot, lambda: app.turn is not None, "the turn")
            fc.emit("status", text="the brain is thinking")
            await until(pilot, lambda: "BUSY" in app.state() and "the brain is thinking" in app.state(), "the bar")
            assert "Ctrl+C cancels" in str(app.query_one("#status").render()) and str(app.summary([]).plain).startswith("BUSY")
            await typed(pilot, "next")
            await pilot.press("enter")
            assert fc.sent == [] and prompt(app).value == "next" and "busy: a turn is running" in shown(app)      # kept, not lost
            if end == "cancelled":
                await pilot.press("ctrl+c")                                      # cancels the turn instead of clearing the line or arming the exit
                await until(pilot, lambda: fc.cancelled.is_set(), "the cancel")
                assert prompt(app).value == "next"
            fc.emit("done", ok=end == "done", cancelled=end == "cancelled", seconds=0.1)
            await until(pilot, lambda: app.turn is None, "the end")
            assert app.state() == "idle"
            await pilot.press("enter")                                           # the line goes now
            await until(pilot, lambda: fc.sent, "the send")
    run(go())


def test_ctrl_c_idle_clears_the_line_then_a_second_one_leaves_unless_late(monkeypatch):
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            app.exit = lambda *a, **k: left.append(1)
            await typed(pilot, "abc")
            await pilot.press("ctrl+c")
            assert prompt(app).value == "" and not left
            app.cc_at -= tui.DOUBLE_TAP + 1                              # too late: it only re-arms
            await pilot.press("ctrl+c")
            assert not left
            await pilot.press("ctrl+c")
            await until(pilot, lambda: left, "the exit")
    left = []
    run(go())


def test_ctrl_d_leaves_only_on_an_empty_line():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            app.exit = lambda *a, **k: left.append(1)
            await typed(pilot, "ab")
            await pilot.press("home", "ctrl+d")
            assert prompt(app).value == "b" and not left                 # readline: delete the character under the cursor
            await pilot.press("ctrl+k", "ctrl+d")
            await until(pilot, lambda: left, "the exit")
    left = []
    run(go())


def test_the_notice_is_local_to_the_screen_and_never_a_cockpit_event():
    async def go():
        fc = FakeCockpit()
        async with session(fc, notice="web UI: http://127.0.0.1:1/#token=t") as (app, _):
            assert "web UI: http://127.0.0.1:1/#token=t" in shown(app)
            assert "token" not in str(fc.events())
    run(go())


def test_leaving_shows_saving_while_the_cockpit_closes():
    async def go():
        seen, gate = [], threading.Event()

        def close():
            seen.append(shown(app))
            gate.wait(5)
        async with session(FakeCockpit(), close=close) as (app, pilot):
            app.exit = lambda *a, **k: seen.append("exit")
            await typed(pilot, "")
            await pilot.press("ctrl+d")
            await until(pilot, lambda: len(seen) == 1, "the close")
            assert "saving..." in seen[0] and "saving..." in str(app.query_one("#status").content)
            gate.set()
            await until(pilot, lambda: seen[-1] == "exit", "the exit")
    run(go())


def test_enter_while_busy_says_so_and_keeps_the_text():
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "slow")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            await typed(pilot, "second")
            await pilot.press("enter")
            assert prompt(app).value == "second" and "busy: a turn is running" in shown(app) and len(fc.sent) == 1
            assert "BUSY" in str(app.query_one("#status").content)
            fc.cancelled.set()
    run(go())


@pytest.mark.parametrize("obeys", [True, False])
def test_exit_while_a_turn_runs_does_not_hang(monkeypatch, obeys):
    monkeypatch.setattr(tui, "LEAVE_WAIT", 0.3)

    async def go():
        fc = FakeCockpit(block=True, obey_cancel=obeys)
        async with session(fc) as (app, pilot):
            await typed(pilot, "slow")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            await typed(pilot, "exit")
            await pilot.press("ctrl+u")
            await typed(pilot, "quit")
            await pilot.press("enter")
            await until(pilot, lambda: app._exit, "the app to exit")
        fc.release.set()
        assert fc.cancelled.is_set()
    run(go())


def table_ui(fc):
    fc.emit("ui", ui="u1", pinned=None, payload={"title": "Files", "blocks": [
        {"type": "table", "columns": ["name", "size"], "rows": [["[b]a[/b]", 3], ["b", 5]], "on_row": {"run": "cat {name}"}}]})


def test_ui_table_shows_cells_literally_and_enter_fires_the_row_callback():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            table_ui(fc)
            await until(pilot, lambda: app.query(DataTable), "the table")
            t = app.query_one(DataTable)
            assert t.get_cell_at(Coordinate(0, 0)).plain == "[b]a[/b]"
            t.focus()
            await pilot.press("down", "enter")
            await until(pilot, lambda: fc.ui_calls, "the callback")
            assert fc.ui_calls == [("u1", 0, None, {"0": "b", "1": 5, "name": "b", "size": 5})]
    run(go())


def test_ui_form_values_flow_back_on_enter_and_on_the_button():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("ui", ui="u2", pinned="tool", payload={"title": "Roll", "blocks": [
                {"type": "form", "submit": {"run": "roll {n}"}, "submit_label": "Go", "fields": [
                    {"name": "n", "type": "number", "value": 3}, {"name": "who", "type": "text"},
                    {"name": "loud", "type": "checkbox", "value": True}, {"name": "kind", "type": "select", "options": ["a", "b"]}]},
                {"type": "button", "label": "Reset", "on_click": {"ask": "reset it"}}]})
            await until(pilot, lambda: app.query(Select), "the form")
            assert "pinned as tool" in app.query(".ui").first().border_title
            inputs = list(app.query(tui.Form).first().query(Input))
            inputs[1].focus()
            await pilot.pause()
            await typed(pilot, "bo")
            await pilot.press("enter")
            await until(pilot, lambda: fc.ui_calls and app.turn is None, "the submit")
            assert fc.ui_calls[0] == ("u2", 0, None, {"n": 3, "who": "bo", "loud": True, "kind": "a"})
            app.query_one(Checkbox).value = False
            app.query(Button).first().press()
            await until(pilot, lambda: len(fc.ui_calls) == 2 and app.turn is None, "the button")
            assert fc.ui_calls[1][3]["loud"] is False
            next(b for b in app.query(Button) if "Reset" in b.label.plain).press()
            await until(pilot, lambda: len(fc.ui_calls) == 3, "the second button")
            assert fc.ui_calls[2][:2] == ("u2", 1)
    run(go())


def test_charts_images_and_html_become_text():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("ui", ui="u3", pinned=None, payload={"title": "Mix", "blocks": [
                {"type": "chart", "kind": "bar", "labels": ["a", "bb"], "series": [{"name": "s", "values": [1, 4]}]},
                {"type": "chart", "kind": "line", "labels": ["x", "y", "z"], "series": [{"name": "t", "values": [1, 5, 2]}]},
                {"type": "image", "src": "data:image/png;base64,AA==", "alt": "cat"}, {"type": "html", "html": "<b>x</b>"}]})
            await until(pilot, lambda: "█" * 24 in everything(app) and "html mini-app" in everything(app), "ui blocks")
            text = everything(app)
            assert "█" * 24 in text and "■ t 2" in text and "x .. z" in text and any("⠀" < c <= "⣿" for c in text)      # bars, a braille line chart
            assert "[image: cat]" in text and any(b.label.plain == "Open" for b in app.query(Button))
    run(go())


def test_open_mini_app_button_uses_the_cockpit_state_profile_and_current_ui_block(tmp_path, monkeypatch):
    async def go():
        fc = FakeCockpit()
        fc.runtime = types.SimpleNamespace(state=types.SimpleNamespace(path=str(tmp_path)))

        class FakeWeb:
            def __init__(self):
                self.frames = []

            def add_tui_frame(self, html, uid, block):
                self.frames.append((html, uid, block))
                return "http://127.0.0.1:1234/tui/frame#token=t"

        web = FakeWeb()
        launched = []

        def launch(url, state):
            launched.append((url, state))
            return "app", ""

        monkeypatch.setattr(tui, "open_window", launch)
        async with session(fc, web=web) as (app, pilot):
            fc.emit("ui", ui="u4", pinned=None, payload={"title": "Mini", "blocks": [{"type": "html", "html": "<button>go</button>"}]})
            await until(pilot, lambda: any(b.label.plain == "Open" for b in app.query(Button)), "the open action")
            next(b for b in app.query(Button) if b.label.plain == "Open").press()
            await until(pilot, lambda: launched, "the browser window")
            assert web.frames == [("<button>go</button>", "u4", 0)]
            assert launched == [("http://127.0.0.1:1234/tui/frame#token=t", str(tmp_path))]
            assert "opened the mini-app in a Chromium app window" in shown(app)
    run(go())


def test_markup_and_escape_sequences_are_shown_literally_or_removed():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("output", text="[red]x[/red] \x1b[31mred\x1b[0m \x1b]0;title\x07ok\x07\r\x00")
            fc.emit("say", text="[bold]hi[/]", brain="[b]me[/b]")
            fc.emit("error", text="[/] bad \x1b[2J")
            await until(pilot, lambda: "bad" in shown(app), "the events")
            out = shown(app)
            assert "[red]x[/red] red ok" in out and "[b]me[/b]: [bold]hi[/]" in out and "error: [/] bad " in out
            assert "\x1b" not in out and "\x00" not in out
    run(go())


def test_attachment_found_is_sent_missing_stops_the_send_and_an_email_is_plain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notes.txt").write_text("hello")
    (tmp_path / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00\x80")

    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            await typed(pilot, "see @notes.txt and @pic.png")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent and app.turn is None, "the send")
            atts = {a.name: a for a in fc.sent[0][1]}
            assert atts["notes.txt"].data == b"hello" and atts["notes.txt"].mime == "text/plain" and atts["pic.png"].mime == "image/png"
            assert "attached: notes.txt, pic.png" in shown(app)
            for bad in ("@nope.png", "@dir/nope", "@blob.bin"):
                await typed(pilot, "x " + bad)
                await pilot.press("enter")
                assert len(fc.sent) == 1 and prompt(app).value == "x " + bad and "nothing was sent" in shown(app)
                await pilot.press("ctrl+u")
            await typed(pilot, "mail bob@x.com about @team")
            await pilot.press("enter")
            await until(pilot, lambda: len(fc.sent) == 2, "the plain send")
            assert fc.sent[1] == ("mail bob@x.com about @team", [])
    run(go())


def test_narrow_terminal_hides_the_pane_and_the_status_line_carries_the_essentials():
    async def go():
        async with session(FakeCockpit(), size=(70, 20)) as (app, pilot):
            await until(pilot, lambda: app.tele, "telemetry")
            await pilot.pause(0.1)
            assert not app.query_one("#telemetry").display
            status = str(app.query_one("#status").content)
            assert "brain claude" in status and "12.5 tok/s" in status and "net off" in status
    run(go())


def test_attach_size_cap(tmp_path, monkeypatch):
    big = tmp_path / "big.txt"
    big.write_text("x")
    monkeypatch.setattr(tui, "MAX_ATTACH", 0)
    found, errors = tui.attach(f"@{big}")
    assert not found and "over 0 MB" in errors[0]


def test_a_working_status_shows_a_moving_spinner_the_clock_and_what_the_brain_is_doing():
    """Issue #21: a multi-round brain turn must never look idle or finished while it still runs."""
    async def go():
        c = FakeCockpit(block=True)
        async with session(c) as (app, pilot):
            await typed(pilot, "?look")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "turn start")
            c.emit("status", text="claude is working… step 2: reading the results", working=True, brain="claude", step=2)
            await until(pilot, lambda: "step 2: reading the results" in str(app.query_one("#status").content), "working status")
            bar = str(app.query_one("#status").content)
            assert "BUSY" in bar and "claude is working" in bar and "Ctrl+C cancels" in bar
            frames = set()
            for _ in range(8):
                frames.add(app.state().split()[1])
                await pilot.pause(0.13)
            assert len(frames) > 1 and frames <= set(tui.SPIN)             # the spinner turns
            c.cancel()
            await until(pilot, lambda: app.turn is None, "turn end")
            assert app.state() == "idle"
    run(go())


def test_a_status_outside_a_turn_is_a_line_of_the_transcript():
    """A sleep pass says what it learned while the user is away: the bar shows nothing when idle, so it must be a line."""
    async def go():
        c = FakeCockpit()
        async with session(c) as (app, pilot):
            c.emit("status", text="sleep: 1 reflex live (1 brain call)")
            await until(pilot, lambda: "sleep: 1 reflex live" in shown(app), "the line")
            assert app.status == "" and app.state() == "idle"
    run(go())


def test_a_brains_fetch_is_folded_to_a_few_lines_but_the_users_own_output_is_whole():
    async def go():
        c = FakeCockpit()
        async with session(c) as (app, pilot):
            page = "\n".join(f'{{"commit": {i}}}' for i in range(40))
            c.emit("output", text=page, cmd="curl https://api.github.com/x", tokens=0, seconds=0, fold=True, chars=len(page))
            c.emit("output", text=page, cmd="cat big", tokens=0, seconds=0)
            await pilot.pause(0.2)
            out = shown(app)
            assert out.count('{"commit": 39}') == 1 and out.count('{"commit": 5}') == 2     # whole once (cat), 6 lines of the fold
            assert '{"commit": 6}' in out and "40 lines" in out and "the brain has the whole text" in out
    run(go())



# ---- layout, function keys and panels --------------------------------------------------------------------------------------------
SIZES = [(60, 15), (80, 24), (100, 30), (120, 36), (200, 50)]


def words(w):
    return "".join(str(s.content) for s in w.query(Static) if s.display).replace(" ", "")


def panel_text(app):
    return "\n".join(str(w.content) for w in app.query("#panel Static"))


def write_theme(home, bg="#101820", fg="#e0e0e0", accent="#ff8800"):
    cur = home / ".local" / "state" / "omarchy" / "current"
    (cur / "theme").mkdir(parents=True, exist_ok=True)
    (cur / "theme.name").write_text("test\n")
    (cur / "theme" / "colors.toml").write_text(f'background = "{bg}"\nforeground = "{fg}"\naccent = "{accent}"\n')


def unthemed(home):
    cur = home / ".local" / "state" / "omarchy" / "current"
    (cur / "theme.name").unlink()
    (cur / "theme" / "colors.toml").unlink()


@pytest.mark.parametrize("width", [60, 120])
def test_the_key_bar_lists_all_six_keys_and_fits(width):
    async def go():
        async with session(FakeCockpit(), size=(width, 20)) as (app, pilot):
            await pilot.pause(0.1)                                   # the breakpoint classes come with the first resize
            keys = list(app.query(tui.Key))
            labels = [words(k) for k in keys]
            assert [k.key for k in keys] == ["f1", "f2", "f3", "f4", "f5", "f10"]
            assert labels == ["F1Help", "F2Stats", "F3Canvas", "F4Brains", "F5Layers/Tools" if width >= tui.WIDE else "F5Layers", "F10Quit"]
            assert max(k.region.right for k in keys) <= width and all(k.region.height == 1 for k in keys)
    run(go())


@pytest.mark.parametrize("size", SIZES)
def test_nothing_leaves_the_screen_and_the_prompt_and_key_bar_stay_visible(size):
    async def go():
        async with session(FakeCockpit(), size=size) as (app, pilot):
            w, h = size
            for key in (None, "f1", "f2"):
                if key:
                    await pilot.press(key)
                    await until(pilot, lambda: app.query("#panel > .body"), "the panel")
                await pilot.pause(0.05)
                for sel in ("#main", "#transcript", "#side", "#promptrow", "#status", "#keys", "#panel", "#prompt"):
                    wd = app.query_one(sel)
                    if wd.display and (sel != "#transcript" or not app.screen.has_class("-open") or w >= tui.WIDE):
                        r = wd.region
                        assert r.x >= 0 and r.y >= 0 and r.right <= w and r.bottom <= h and r.height > 0, (sel, r, size)
                assert app.query_one("#keys").region.bottom == h and app.query_one("#prompt").region.height == 1
                assert app.query_one("#telemetry").display == (w >= tui.WIDE and not app.panel)
                assert app.screen.has_class("-compact" if w < 100 else "-roomy" if w >= 150 else "-wide")
                assert app.screen.has_class("-short" if h < 20 else "-tall")
    run(go())


def test_f_keys_toggle_switch_and_esc_closes_with_the_focus_back_on_the_prompt():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            for key, name in (("f1", "help"), ("f2", "stats"), ("f3", "canvas"), ("f4", "brains"), ("f5", "layers")):
                await pilot.press(key)
                assert app.panel == name and app.screen.has_class("-open") and app.query_one("#panel").display
                assert app.focused is prompt(app)
                assert [k.name for k in app.query(".key.-on")] == [name]
                await pilot.press(key)
                assert app.panel is None and not app.query_one("#panel").display and not app.query(".key.-on")
                assert app.focused is prompt(app)
            await pilot.press("f1", "f2")
            assert app.panel == "stats"
            await pilot.press("escape")
            assert app.panel is None and app.focused is prompt(app)
            await pilot.press("f1", "ctrl+r")                  # Esc ends the search first, and only then closes the panel
            await pilot.press("escape")
            assert app.panel == "help" and not app.query_one("#search").display
            await pilot.press("escape")
            assert app.panel is None
    run(go())


def test_f_keys_work_while_a_turn_runs_and_with_the_focus_in_a_form():
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            table_ui(fc)
            await until(pilot, lambda: app.query(DataTable), "the table")
            app.query_one(DataTable).focus()
            await pilot.press("f4")
            assert app.panel == "brains" and isinstance(app.focused, DataTable)
            await pilot.press("f4")
            await typed(pilot, "slow")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            await pilot.press("f2")
            assert app.panel == "stats"
            await pilot.press("f5")
            assert app.panel == "layers"
            fc.cancelled.set()
            await until(pilot, lambda: app.turn is None, "the end")
    run(go())


def test_f_keys_work_in_a_form_field():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("ui", ui="u2", pinned=None, payload={"title": "T", "blocks": [
                {"type": "form", "submit": {"run": "x"}, "fields": [
                    {"name": "who", "type": "text"}, {"name": "kind", "type": "select", "options": ["a", "b"]}]}]})
            await until(pilot, lambda: app.query(Select), "the form")
            for w in (app.query(Input).last(), app.query(Select).first()):
                w.focus()
                await pilot.pause()
                await pilot.press("f2")
                assert app.panel == "stats"
                await pilot.press("f2")
                assert app.panel is None
    run(go())


def test_clicking_a_key_does_what_the_key_does():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            r = app.query(tui.Key)[3].region
            await pilot.click(offset=(r.x + 1, r.y))
            assert app.panel == "brains" and app.focused is prompt(app)
            await pilot.click(offset=(r.x + 1, r.y))
            assert app.panel is None
            app.exit = lambda *a, **k: left.append(1)
            r = app.query(tui.Key)[5].region
            await pilot.click(offset=(r.x + 1, r.y))
            await until(pilot, lambda: left, "the exit")
    left = []
    run(go())


def test_f10_leaves_even_with_text_on_the_line():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            app.exit = lambda *a, **k: left.append(1)
            await typed(pilot, "half a line")
            await pilot.press("f10")
            await until(pilot, lambda: left, "the exit")
    left = []
    run(go())


def test_a_compact_screen_gives_an_open_panel_the_whole_area_and_the_prompt_keeps_working():
    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(70, 20)) as (app, pilot):
            await pilot.press("f2")
            assert not app.query_one("#transcript").display and app.query_one("#side").region.width == 70 and app.focused is prompt(app)
            await typed(pilot, "ls")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent and app.turn is None and app.panel is None, "the turn")
            assert app.query_one("#transcript").display and "ran ls" in shown(app)       # the answer shows: the panel made room
            await pilot.press("f2")
            await until(pilot, lambda: "local 100%" in panel_text(app), "the stats")
            await pilot.press("escape")
            assert app.query_one("#transcript").display
    run(go())


def test_a_line_typed_over_a_compact_panel_closes_it_so_the_answer_shows_but_a_wide_panel_stays():
    async def go():
        for size, stays in (((80, 24), False), ((120, 36), True)):
            async with session(FakeCockpit(), size=size) as (app, pilot):
                await pilot.pause(0.1)
                await pilot.press("f2")
                await typed(pilot, "ls")
                await pilot.press("enter")
                await until(pilot, lambda: "ran ls" in shown(app) and app.turn is None, "the output")
                await until(pilot, lambda stays=stays: (app.panel == "stats") is stays, "the panel")
                assert app.query_one("#transcript").display and app.focused is prompt(app)
    run(go())


def test_page_keys_scroll_the_open_panel_else_the_transcript():
    async def go():
        async with session(FakeCockpit(), size=(60, 15)) as (app, pilot):
            await pilot.press("f1")
            await until(pilot, lambda: app.query("#panel > .body") and app.query_one("#panel").max_scroll_y > 0, "a long panel")
            await pilot.press("pagedown")
            await until(pilot, lambda: app.query_one("#panel").scroll_y > 0, "the scroll")
            await pilot.press("pagedown", "pageup", "pageup", "pageup")
            assert app.query_one("#panel").scroll_y == 0
    run(go())


def test_stats_show_the_turns_of_the_session_including_a_brain_turn():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            await pilot.press("f2")
            await until(pilot, lambda: "no turns yet" in panel_text(app), "the empty state")
            await typed(pilot, "ls")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is None and fc.sent, "the local turn")
            fc.emit("input", text="?what")
            fc.emit("status", text="claude is working", working=True, brain="claude")
            fc.emit("output", text="x", cmd="cat f", tokens=4000, seconds=0.2)
            fc.emit("done", ok=True, cancelled=False, seconds=5.0)
            await until(pilot, lambda: "brain 50%  (1)" in panel_text(app), "the brain turn")
            text = panel_text(app)
            for part in ("Tokens per turn", "local 50%  (1)", "5.00 s on average", "Latency per command", "cat",
                         "engine RSS", "212 MB", "41 (180 KB)", "9 (40.2 KB)", "context tokens  1,234", "dice, roll", "tok/s"):
                assert part in text, part
    run(go())


def test_the_canvas_keeps_eight_cards_newest_first_updates_while_open_and_fires_callbacks():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            def card(i, view=None):
                fc.emit("ui", ui=f"u{i}", pinned=None, view=view, payload={"title": f"card {i}", "blocks": [
                    {"type": "button", "label": f"go {i}", "on_click": {"ask": "x"}}]})
            await pilot.press("f3")
            await until(pilot, lambda: "Nothing drawn yet" in panel_text(app), "the empty hint")
            for i in range(10):
                card(i)
            card(20, view="brains")
            card(21, view="brains")                              # the same view: the older card goes
            await pilot.pause(0.2)
            assert len(app.query("#transcript .ui")) == 10                       # the two views are not in the transcript
            def titles():
                return [c.border_title for c in app.query("#cards > .ui")]
            await until(pilot, lambda: titles()[:1] == ["card 21"], "the newest card on top")
            assert titles() == ["card 21", "card 9", "card 8", "card 7", "card 6", "card 5", "card 4", "card 3"]
            await pilot.press("escape", "f3")                    # reopened: the same eight, built again from the events
            await until(pilot, lambda: len(titles()) == 8, "the cards")
            assert titles()[:2] == ["card 21", "card 9"]
            card(30)
            await until(pilot, lambda: titles()[:1] == ["card 30"], "a card that came while open")
            assert len(titles()) == 8
            next(b for b in app.query("#cards Button")).press()
            await until(pilot, lambda: fc.ui_calls, "the callback")
            assert fc.ui_calls[0][:2] == ("u30", 0)
            await until(pilot, lambda: [b.pin for b in app.query(".pinbtn")] == ["dice", "files"] and app.turn is None, "the pins")
            next(iter(app.query(".pinbtn"))).press()
            await until(pilot, lambda: (":open dice", []) in fc.sent, "the pin opening")
            await until(pilot, lambda: app.turn is None, "the end of the opening")
            await pilot.press("shift+tab")                       # the panel's widgets are in the tab walk, before the prompt
            assert app.focused is not prompt(app) and any(a.id == "panel" for a in app.focused.ancestors)
    run(go())


def test_brains_and_layers_panels_read_on_the_poller_thread():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            await pilot.press("f4")
            await until(pilot, lambda: "92%" in panel_text(app), "the scorecard")
            text = panel_text(app)
            assert "active brain" in text and "command / claude" in text and "50%" in text and "last failure: tc: bad type" in text
            await pilot.press("f5")
            await until(pilot, lambda: "user-fs.tmk" in panel_text(app), "the layers")
            text = panel_text(app)
            assert "USER_FS" in text and "2.3 KB" in text and "180 MB" in text and "dice, roll" in text
            assert fc.read_in and threading.get_ident() not in fc.read_in
    run(go())


class Bare(FakeCockpit):
    """A cockpit that lacks a method (router, layers), or whose method fails."""
    layers = None

    def __init__(self):
        super().__init__()
        self.router = None

    def pins(self):
        raise RuntimeError("boom")


def test_a_cockpit_without_layers_router_or_pins_shows_one_dim_line_and_no_exception():
    async def go():
        async with session(Bare()) as (app, pilot):
            for key, part in (("f4", "scorecard: not available"), ("f5", "layers: unavailable"), ("f3", "pinned UIs: unavailable"),
                              ("f2", "tools")):
                await pilot.press(key)
                await until(pilot, lambda part=part: part in panel_text(app), part)
                await pilot.press(key)
            assert app.is_running
    run(go())


def test_help_lists_the_keys_and_the_typed_commands():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            await pilot.press("f1")
            await until(pilot, lambda: "Typed commands" in panel_text(app), "the help")
            text = panel_text(app)
            for part in ("F10", "Ctrl+R", "Ctrl+C", "@path", ":pins", "list pinned UIs", ":open NAME"):
                assert part in text, part
    run(go())


def test_the_summary_pane_groups_its_rows_and_last_post_reads_as_a_verdict():
    assert tui.fmt({"ok": True, "why": "", "seed": "a1b2", "seconds": 0.4}) == "ok (0.4 s)"
    assert tui.fmt({"ok": False, "why": "tc: x"}) == "FAILED: tc: x" and tui.fmt({"ok": False}) == "FAILED"
    assert tui.fmt({"ok": True}) == "ok"
    assert tui.fmt("ok a1b2") == "ok a1b2" and tui.fmt({"a": 1}) == "a=1" and tui.fmt(None) == "-"

    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            await until(pilot, lambda: app.tele, "telemetry")
            await pilot.pause(0.1)
            rows = str(app.query_one("#telemetry").content).split("\n")
            assert rows[0] == "idle" and rows[1] == "" and "" in rows[2:]
            assert rows.index("") < rows.index(next(r for r in rows if r.startswith("grown tools")))
    run(go())


def test_the_transcript_lines_carry_classes_and_turns_are_apart():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("input", text="hi")
            fc.emit("say", text="[b]yo[/b]", brain="claude")
            fc.emit("error", text="bad")
            fc.emit("done", ok=False, cancelled=False, seconds=1)
            fc.emit("done", ok=True, cancelled=True, seconds=1)
            await until(pilot, lambda: "cancelled after" in shown(app), "the events")
            def cls(text):
                return next(w for w in app.query("#transcript Static") if text in str(w.content)).classes
            assert "me" in cls("> hi") and "err" in cls("error: bad") and "err" in cls("turn failed") and "warn" in cls("cancelled after")
            say = next(w for w in app.query("#transcript Static") if "claude:" in str(w.content))
            assert say.content.spans and str(say.content) == "claude: [b]yo[/b]"
            assert app.query(".me").first().styles.margin.top == 1
    run(go())


def test_off_omarchy_the_terminal_owns_the_palette_and_on_omarchy_the_theme_does_live_both_ways(home):
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            assert app.ansi_color is True and app.theme == "textual-dark"
            assert app.screen.styles.background.ansi == -1 and "reverse" in str(app.query_one("#status").styles.text_style)
            fc_say = app.cockpit
            fc_say.emit("input", text="hi")
            write_theme(home)
            await app.poll_theme()
            await pilot.pause(0.1)
            th = theme.load()
            assert app.query(".me").first().styles.color.hex == th.ink["accent"].upper()
            assert app.ansi_color is False and app.theme != "textual-dark" and app.ink == th.ink
            assert app.screen.styles.background.hex == th.ink["bg"].upper()
            assert app.query_one("#status").styles.background.hex == th.ink["raised"].upper()
            assert "reverse" not in str(app.query_one("#status").styles.text_style)
            write_theme(home, bg="#fdf6e3", fg="#222222", accent="#aa3300")      # a theme change recolours the running screen
            await app.poll_theme()
            await pilot.pause(0.1)
            assert app.screen.styles.background.hex == theme.load().ink["bg"].upper() != th.ink["bg"].upper()
            await pilot.press("f2")
            await app.poll_theme()
            unthemed(home)
            await app.poll_theme()
            await pilot.pause(0.1)
            assert app.ansi_color is True and app.theme == "textual-dark" and app.screen.styles.background.ansi == -1
            assert app.panel == "stats" and "Tokens per turn" in panel_text(app)
    run(go())


def test_a_themed_start_uses_the_theme_from_the_first_frame(home):
    write_theme(home)

    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            ink = theme.load().ink
            fc.emit("input", text="hi")
            fc.emit("error", text="bad")
            await until(pilot, lambda: "error: bad" in shown(app), "the lines")
            assert app.ansi_color is False and app.screen.styles.background.hex == ink["bg"].upper()
            assert app.query(".me").first().styles.color.hex == ink["accent"].upper()
            assert app.query(".err").first().styles.color.hex == ink["err"].upper()
    run(go())


# ---- the brain trace panel (#33) ---------------------------------------------------------------------------------------------------------------
def traced(fc=None, **kw):
    """A FakeCockpit that keeps a brain trace, as the real one does."""
    from tmk.brainlog import BrainLog
    fc = fc or FakeCockpit(**kw)
    fc.brainlog = BrainLog()
    return fc


def a_call(fc, n=1, text="an answer", **kw):
    cid = fc.brainlog.open("claude", "turn", n, f"Request: question {n}")
    fc.brainlog.event(cid, "text", text)
    return cid


def test_trace_typed_opens_and_closes_the_panel_with_no_transcript_row_no_history_and_no_brain():
    async def go():
        fc = traced()
        async with session(fc) as (app, pilot):
            before = shown(app)
            for want in ("trace", None, "trace"):
                await typed(pilot, ":trace")
                await pilot.press("enter")
                await until(pilot, lambda want=want: app.panel == want, f"panel {want}")
                assert prompt(app).value == "" and app.focused is prompt(app) and app.turn is None
            assert fc.sent == [] and fc.history == [] and shown(app) == before
            assert "Brain trace" in panel_text(app)
    run(go())


def test_trace_opens_while_a_turn_runs_and_other_lines_are_still_refused():
    async def go():
        fc = traced(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "slow")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            a_call(fc, text="an answer ")      # (a running call's last unfinished word is not shown yet: it may be the start of a key)
            await typed(pilot, "another line")
            await pilot.press("enter")
            assert "busy: a turn is running" in shown(app) and prompt(app).value == "another line"       # refused, kept
            prompt(app).set("")
            await typed(pilot, ":trace")
            await pilot.press("enter")
            await until(pilot, lambda: app.panel == "trace", "the panel while the turn runs")
            await until(pilot, lambda: "question 1" in panel_text(app) and "an answer" in panel_text(app), "the call")
            assert app.turn is not None and [line for line, _ in fc.sent] == ["slow"]
            fc.cancelled.set()
            await until(pilot, lambda: app.turn is None, "the end")
    run(go())


def test_trace_with_an_argument_goes_the_normal_way_to_the_cockpit():
    async def go():
        fc = traced()
        async with session(fc) as (app, pilot):
            await typed(pilot, ":trace now")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the line")
            assert fc.sent[0][0] == ":trace now" and app.panel is None
    run(go())


def test_a_key_mapped_to_trace_opens_it_and_the_bar_names_it():
    async def go():
        fc = traced()
        async with session(fc) as (app, pilot):
            app.keymap = {**app.keymap, "f7": "trace"}
            await app.rebuild_bar()
            assert ("F7", "Trace") in [(k.key.upper(), k.label) for k in app.query(tui.Key)]
            await pilot.press("f7")
            assert app.panel == "trace" and [k.name for k in app.query(".key.-on")] == ["trace"]
            await pilot.press("f7")
            assert app.panel is None
    run(go())


def test_the_panel_follows_a_call_as_it_streams_and_draws_on_the_tick_not_on_each_piece(monkeypatch):
    async def go():
        fc = traced()
        async with session(fc) as (app, pilot):
            draws = []
            real = tui.panels.trace_text
            monkeypatch.setattr(tui.panels, "trace_text", lambda *a, **k: draws.append(1) or real(*a, **k))
            await pilot.press("f2")                         # the stats are drawn meanwhile: not counted
            app.keymap = {**app.keymap, "f7": "trace"}
            await pilot.press("f7")
            await until(pilot, lambda: draws, "the first draw")
            await pilot.pause(0.6)
            idle = len(draws)
            await pilot.pause(0.8)
            assert len(draws) == idle                       # nothing changed and nothing runs: no draw
            cid = fc.brainlog.open("claude", "turn", 1, "Request: stream me")
            for n in range(2000):                           # a fast stream: far more pieces than ticks
                fc.brainlog.event(cid, "text", f"piece {n} ")
            await until(pilot, lambda: "1999" in panel_text(app), "the stream")
            assert len(draws) - idle < 10                   # 2000 pieces, a few ticks
            await pilot.pause(0.8)
            assert len(draws) - idle < 20                   # a running call redraws for its clock, about 4 times a second
            fc.brainlog.finish(cid, "ok", "")
            await pilot.pause(0.5)
            settled = len(draws)
            await pilot.pause(0.8)
            assert len(draws) == settled
    run(go())


def test_the_panel_stays_at_the_end_while_the_user_does_not_scroll_and_lets_go_when_they_scroll_up():
    async def go():
        fc = traced()
        async with session(fc, size=(100, 20)) as (app, pilot):
            for n in range(1, 8):
                a_call(fc, n, text="line\n" * 6)
            app.keymap = {**app.keymap, "f7": "trace"}
            await pilot.press("f7")
            box = app.query_one("#panel")
            await until(pilot, lambda: box.max_scroll_y > 5 and box.scroll_y == box.max_scroll_y, "a long panel at its end")
            for n in range(8, 12):
                a_call(fc, n, text="more\n" * 6)
            await until(pilot, lambda: "question 11" in panel_text(app), "new calls")
            await until(pilot, lambda: box.scroll_y == box.max_scroll_y, "still at the end")       # pinned
            await pilot.press("pageup", "pageup")
            held = box.scroll_y
            assert held < box.max_scroll_y
            for n in range(12, 16):
                a_call(fc, n, text="again\n" * 6)
            await until(pilot, lambda: "question 15" in panel_text(app), "later calls")
            await pilot.pause(0.5)
            assert box.scroll_y == held                      # released: the view did not move
            await pilot.press("pagedown", "pagedown", "pagedown", "pagedown", "pagedown", "pagedown", "pagedown", "pagedown")
            a_call(fc, 16)
            await until(pilot, lambda: "question 16" in panel_text(app), "the call after")
            await until(pilot, lambda: box.scroll_y == box.max_scroll_y, "pinned again at the bottom")
    run(go())


def test_the_trace_panel_is_read_only_nothing_in_it_takes_focus_or_input():
    async def go():
        fc = traced()
        async with session(fc) as (app, pilot):
            fc.brainlog.finish(a_call(fc), "ok", "")      # a call that is done: nothing moves on the screen
            app.keymap = {**app.keymap, "f7": "trace"}
            await pilot.press("f7")
            await until(pilot, lambda: "question 1" in panel_text(app), "the call")
            assert not [w for w in app.query("#panel *") if w.can_focus] and not app.query("#panel Input, #panel TextArea, #panel Button")
            assert app.focused is prompt(app)
            before = panel_text(app)
            await pilot.press("a", "b", "up", "down")
            await pilot.pause(0.5)
            assert panel_text(app) == before and app.focused is prompt(app) and prompt(app).value == "ab" and fc.sent == []      # typing goes to the prompt
    run(go())


def test_on_a_narrow_screen_a_submitted_line_leaves_the_trace_open_where_other_panels_close():
    async def go():
        for name, stays in (("trace", True), ("stats", False)):
            fc = traced()
            async with session(fc, size=(70, 20)) as (app, pilot):
                app.keymap = {**app.keymap, "f7": "trace"}
                await pilot.press("f7" if name == "trace" else "f2")
                assert app.panel == name and not app.query_one("#transcript").display
                await typed(pilot, "ls")
                await pilot.press("enter")
                await until(pilot, lambda fc=fc: fc.sent and app.turn is None, "the turn")
                await pilot.pause(0.2)
                assert (app.panel == "trace") is stays
    run(go())


@pytest.mark.parametrize("width", [40, 80, 160])
@pytest.mark.parametrize("themed", [False, True])
def test_the_panel_lines_fit_the_screen_in_both_themes(home, width, themed):
    if themed:
        write_theme(home)

    async def go():
        fc = traced()
        async with session(fc, size=(width, 30)) as (app, pilot):
            assert (app.ansi_color is False) is themed
            cid = a_call(fc, 1, text="word " * 400)
            fc.brainlog.event(cid, "thinking", "thought " * 100)
            fc.brainlog.step(1, "ok", "run something long " * 10, "0.4 s")
            app.keymap = {**app.keymap, "f7": "trace"}
            await pilot.press("f7")
            await until(pilot, lambda: "question 1" in panel_text(app), "the call")
            body = app.query_one("#panel > .body")
            room = body.content_size.width
            assert room > 0 and all(cell_len(ln) <= room for w in app.query("#panel Static") for ln in str(w.content).split("\n"))
            r = app.query_one("#panel").region
            assert r.right <= width and r.bottom <= 30
    from rich.cells import cell_len
    run(go())


# ---- lines beside a turn that waits for a brain (#34) ------------------------------------------------------------------------------------
def test_a_line_the_cockpit_lets_run_beside_a_waiting_turn_goes_at_once_and_the_bar_stays_the_turns():
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "ask the brain")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            fc.why, fc.beside = "", True
            await typed(pilot, "ls")
            await pilot.press("enter")
            await until(pilot, lambda: len(fc.sent) == 2 and "ran ls" in shown(app), "the line beside")
            assert prompt(app).value == "" and "> ls" in shown(app) and "busy" not in shown(app)
            assert app.turn is not None and "BUSY" in str(app.query_one("#status").content)       # its input and done did not touch the bar
            fc.emit("status", text="a note of the line beside", beside=True)
            await until(pilot, lambda: "a note of the line beside" in shown(app), "the note")
            assert "a note of the line beside" not in app.state()
            fc.cancelled.set()
            await until(pilot, lambda: app.turn is None, "the end")
    run(go())


def test_a_line_the_cockpit_refuses_beside_a_waiting_turn_stays_in_the_prompt_with_the_reason():
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "ask the brain")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            fc.why = "a turn is waiting for a brain, and this line cannot run beside it: it needs a brain"
            await typed(pilot, "ask more")
            await pilot.press("enter")
            assert prompt(app).value == "ask more" and "cannot run beside it: it needs a brain" in shown(app) and len(fc.sent) == 1
            fc.refuse, fc.why = tui.Busy("a turn is already running"), ""      # the turn went on between the question and the line: Busy comes back, and the text with it
            await pilot.press("enter")
            await until(pilot, lambda: "busy: a turn is already running" in shown(app), "the late refusal")
            assert prompt(app).value == "ask more" and app.turn is not None
            fc.cancelled.set()
    run(go())


def test_a_click_is_asked_the_same_question_as_a_typed_line():
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "ask the brain")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            fc.why = "it asks a brain"
            app.fire(("u1", 0), None, {})
            assert fc.ui_calls == [] and "busy: it asks a brain" in shown(app)
            fc.why = ""
            app.fire(("u1", 0), None, {})
            await until(pilot, lambda: fc.ui_calls, "the click beside")
            assert app.turn is not None
            fc.cancelled.set()
    run(go())


def test_the_done_of_a_line_beside_does_not_end_a_turn_a_window_started():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("input", text="[ui] why", attachments=[], app=True)
            await until(pilot, lambda: app.turn is not None, "the turn")
            fc.emit("input", text="ls", attachments=[], beside=True)
            fc.emit("done", ok=True, cancelled=False, seconds=0.1, beside=True)
            await until(pilot, lambda: "> ls" in shown(app), "the line beside")
            assert app.turn is not None and "BUSY" in app.state()
            fc.emit("done", ok=True, cancelled=False, seconds=0.1)
            await until(pilot, lambda: app.turn is None, "the end of the turn itself")
    run(go())


def test_a_line_refused_after_it_left_the_prompt_is_never_lost_whether_the_prompt_is_empty_or_the_user_typed_on(tmp_path):
    async def go():
        fc = FakeCockpit(block=True)
        async with session(fc) as (app, pilot):
            await typed(pilot, "ask the brain")
            await pilot.press("enter")
            await until(pilot, lambda: app.turn is not None, "the turn")
            fc.why, fc.refuse, fc.stall = "", tui.Busy("a turn is already running"), threading.Event()
            await typed(pilot, "first")
            await pilot.press("enter")
            await until(pilot, lambda: fc.in_submit.is_set(), "the line at the cockpit")
            await typed(pilot, "typed meanwhile")
            fc.stall.set()
            await until(pilot, lambda: "Up recalls it" in shown(app), "the late refusal")
            assert prompt(app).value == "typed meanwhile" and fc.history[-1] == "first"      # the new text stays, the refused line is where Up finds it
            fc.stall, fc.in_submit = threading.Event(), threading.Event()
            prompt(app).set("")
            await typed(pilot, "second")
            await pilot.press("enter")
            await until(pilot, lambda: fc.in_submit.is_set(), "the line at the cockpit")
            fc.stall.set()
            await until(pilot, lambda: prompt(app).value == "second", "the line back")
            assert "back in the prompt" in shown(app)
            fc.cancelled.set()
    run(go())


def test_a_turn_of_an_apps_bar_is_busy_here_but_prints_nothing_the_window_has_it():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("input", text="?mine", attachments=[], via="term")
            await until(pilot, lambda: app.turn is tui.OTHER_TURN, "the bar busy for the window's turn")
            for kind, kw in (("say", {"text": "first round", "brain": "b"}), ("output", {"text": "app mk made"}), ("error", {"text": "it failed"}), ("status", {"text": "waiting: x"})):
                fc.emit(kind, via="term", **kw)
            fc.emit("status", text="b is working", working=True, via="term")      # (a "working" note is the bar's status, as in any turn)
            fc.emit("output", text="what a plain turn of the terminal prints", cmd="ls")
            fc.emit("done", ok=True, cancelled=False, seconds=0.1, via="term")
            await until(pilot, lambda: app.turn is None and "a plain turn" in shown(app), "the end of the turn")
            text = shown(app)
            assert "first round" not in text and "app mk made" not in text and "it failed" not in text and "waiting: x" not in text and "?mine" not in text
    run(go())


def test_a_turn_of_an_apps_bar_that_failed_is_not_reported_as_a_failure_of_the_terminal_while_a_plain_turn_is():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("input", text="?mine", attachments=[], via="term")
            await until(pilot, lambda: app.turn is tui.OTHER_TURN, "the bar busy for the window's turn")
            fc.emit("done", ok=False, cancelled=False, seconds=0.1, via="term")
            await until(pilot, lambda: app.turn is None, "the end of the turn")
            fc.emit("input", text="?plain", attachments=[])
            fc.emit("done", ok=False, cancelled=False, seconds=0.1)
            await until(pilot, lambda: shown(app).count("turn failed") >= 1, "the failure of the plain turn")
            assert shown(app).count("turn failed") == 1
    run(go())


def test_a_line_refused_because_an_app_turn_began_unseen_gives_the_line_back_and_the_bar_follows_that_turn():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.refuse, fc.stall = tui.Busy("a turn is already running"), threading.Event()
            await typed(pilot, "mine")
            await pilot.press("enter")
            await until(pilot, lambda: fc.in_submit.is_set() and app.turn is not None, "the line at the cockpit")
            fc.emit("input", text="[ui] why", attachments=[], app=True)      # the turn of an app, which the screen has not seen yet
            fc.stall.set()
            await until(pilot, lambda: prompt(app).value == "mine" and app.turn is tui.OTHER_TURN, "the line back, the bar on the app's turn")
            assert "BUSY" in app.state()
            fc.emit("done", ok=True, cancelled=False, seconds=0.1)
            await until(pilot, lambda: app.turn is None, "the end")
    run(go())


def test_the_bar_follows_a_turn_that_began_before_the_end_of_the_previous_one_was_processed():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("input", text="one", attachments=[])
            await until(pilot, lambda: app.turn is not None, "the turn")
            old = app.turn
            app.turn = threading.Thread(target=lambda: None)            # a turn of this screen, whose `ended` is still on its way
            fc.emit("done", ok=True, cancelled=False, seconds=0.1)
            fc.emit("input", text="two", attachments=[])                # a line the screen sent as "beside" went on as a turn of its own
            await until(pilot, lambda: app.open, "the second turn")
            app.post_message(tui.Incoming("ended", None))
            await until(pilot, lambda: app.turn is tui.OTHER_TURN and "BUSY" in app.state(), "the bar still busy")
            fc.emit("done", ok=True, cancelled=False, seconds=0.1)
            await until(pilot, lambda: app.turn is None and app.state() == "idle", "the end")
            assert old is tui.OTHER_TURN
    run(go())


# ---- the window of a question only the user may answer (tmk/tui_ask.py) ---------------------------------------------------------------------------------
ASK = {"q": 3, "kind": "hold", "why": "A web page read in this request may have shaped it.", "brief": ["run: rm victim", "build roll (roll)"], "details": "run: rm victim\nbuild roll",
       "answers": [["Run it", ":approve"], ["Don't", ":no"]]}


def test_a_question_opens_a_window_that_answers_nothing_in_the_first_half_second_starts_on_the_refusal_and_sends_the_question_s_number(monkeypatch):
    monkeypatch.setattr("tmk.tui_ask.ARM", 600)      # the window stays unarmed until the test arms it: no test waits on a clock

    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("output", text="Held, nothing ran: the long text of the actions", cmd="held", q=3)
            fc.emit("ask", **ASK)
            await until(pilot, lambda: isinstance(app.screen, Ask), "the window")
            buttons = list(app.screen.query(Button))
            assert [str(b.label) for b in buttons] == ["Run it", "Don't"] and app.focused is buttons[1]      # the focus starts on the one that refuses
            for key in ("enter", "space", "escape", "tab", "shift+tab", "y"):
                await pilot.press(key)
            await pilot.click(Button)
            assert isinstance(app.screen, Ask) and fc.answers == [] and fc.sent == []      # nothing answered: the keys were not for the window
            text = shown(app)
            assert "waiting for your answer: run: rm victim (and 1 more)" in text and "the long text" not in text
            await until(pilot, lambda: not buttons[0].has_class("-active"), "the button to rest")      # a button ignores a click while it flashes
            app.screen.armed = True
            await pilot.click(Button)
            await until(pilot, lambda: fc.answers, "the answer")
            assert fc.answers == [(":approve", 3)] and fc.asked == [(":approve", None)] and not isinstance(app.screen, Ask)      # a window's answer is the window's, not a typed line's
    run(go())


def test_esc_refuses_and_an_ask_that_ends_closes_the_window_and_one_that_waits_when_the_screen_opens_gets_its_window():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("ask", **ASK)
            await until(pilot, lambda: isinstance(app.screen, Ask), "the window")
            await until(pilot, lambda: app.screen.armed, "the window to arm")
            await pilot.press("escape")
            await until(pilot, lambda: fc.answers, "the answer")
            assert fc.answers == [(":no", 3)]
            fc.emit("ask", **{**ASK, "q": 4})
            await until(pilot, lambda: isinstance(app.screen, Ask) and app.screen.ev["q"] == 4, "the second window")
            fc.emit("ask", q=0)      # any other line, or an answer in another frontend
            await until(pilot, lambda: not isinstance(app.screen, Ask), "the window to close")
        fc = FakeCockpit()
        fc.before = [{"id": 5, "turn": 1, "type": "ask", **ASK}]
        async with session(fc) as (app, pilot):
            await until(pilot, lambda: isinstance(app.screen, Ask), "the window of a question that waited")
    run(go())


def test_an_answer_that_gets_busy_brings_the_window_back_because_the_question_still_waits():
    async def go():
        fc = FakeCockpit()
        async with session(fc) as (app, pilot):
            fc.emit("ask", **ASK)
            await until(pilot, lambda: isinstance(app.screen, Ask) and app.screen.armed, "the armed window")
            fc.refuse = tui.Busy("a turn is already running")
            await pilot.press("escape")
            await until(pilot, lambda: fc.answers, "the answer")
            await until(pilot, lambda: "busy: a turn is already running" in shown(app), "the refusal")
            await until(pilot, lambda: isinstance(app.screen, Ask), "the window to come back")
            fc.emit("ask", q=0)
            await until(pilot, lambda: not isinstance(app.screen, Ask), "the window to close with its question")
    run(go())


def window_text(app):
    return "\n".join("".join(seg.text for seg in strip) for strip in app.screen._compositor.render_strips())


@pytest.mark.parametrize(("size", "many", "details"), [((120, 40), 31, False), ((80, 24), 13, False), ((80, 24), 31, False), ((80, 24), 1, True)])
def test_the_window_scrolls_what_does_not_fit_and_its_buttons_are_always_in_sight(size, many, details):
    from textual.widgets import Collapsible
    brief = [f"run: echo {i}" for i in range(many - 1)] + ["run: LASTACTION"]
    source = "\n".join(f"source line {i}" for i in range(40))

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=size) as (app, pilot):
            fc.emit("ask", **{**ASK, "brief": ["build roll (roll), 400 characters of source"] if details else brief, "details": source if details else "\n".join(brief)})
            await until(pilot, lambda: isinstance(app.screen, Ask) and app.screen.armed, "the armed window")
            if details:
                app.screen.query_one(Collapsible).collapsed = False
            await pilot.pause(0.3)
            body, box = app.screen.query_one("#body"), app.screen.query_one("#box")
            text = window_text(app)
            assert "Run it" in text and "Don't" in text and box.region.bottom <= size[1]      # the answers are under the text, never pushed out of the window
            if many > 12 or details:
                assert body.max_scroll_y > 0 and body.show_vertical_scrollbar      # there is more: the scroll bar says so
                body.scroll_end(animate=False)
                await pilot.pause(0.2)
                assert ("source line 39" if details else "LASTACTION") in window_text(app) and "Run it" in window_text(app)      # and it can be reached
            else:
                assert "LASTACTION" in text and not body.show_vertical_scrollbar
    run(go())
