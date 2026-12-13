"""`run.py --tui`: Textual's pilot drives the real app against a FakeCockpit. No kernel, no brain, no terminal."""
import asyncio
import contextlib
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from textual.coordinate import Coordinate  # noqa: E402
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static  # noqa: E402

from tmk import tui  # noqa: E402


class FakeCockpit:
    """The Cockpit contract of docs/ARCHITECTURE.md, with a turn that can be made to block."""

    def __init__(self, history=(), block=False, obey_cancel=True):
        self.history, self.block, self.obey_cancel = list(history), block, obey_cancel
        self.subs, self.sent, self.ui_calls = [], [], []
        self.cancelled, self.release = threading.Event(), threading.Event()
        self.words = ["cat", "ls", "/home/", "/hub", "/home/a", "/home/b"]
        self.n = 0

    def events(self, since=0):
        return [{"id": 1, "turn": 0, "type": "output", "text": "a note from startup", "cmd": "startup"}]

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

    def submit(self, line, attachments=()):
        self.sent.append((line, list(attachments)))
        self.history.append(line)
        self.emit("input", text=line, attachments=[a.name for a in attachments])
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
                "brain": "claude", "post": "ok a1b2", "net": False}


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
    for _ in range(300):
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
        async with session(fc, notice="web UI: http://127.0.0.1:1/#token=t") as (app, pilot):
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
            [b for b in app.query(Button) if "Reset" in b.label.plain][0].press()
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
            await until(pilot, lambda: "html mini-app" in everything(app), "ui")
            text = everything(app)
            assert "█" * 24 in text and "min 1 max 5" in text and "x .. z" in text
            assert "[image: cat] open it with --ui" in text and "open it with --ui" in text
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

