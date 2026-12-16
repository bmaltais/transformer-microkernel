"""The prompt's side of the input bar: ghost text, the hint in the status row, Tab's order and the switch. The bar itself is a scripted one here (the tool is
tested in test_bar.py); one test at the end runs the real thread and tool on the real prompt and times a key to the ghost."""
import os
import statistics
import sys
import threading
import time
from typing import ClassVar

import pytest
from textual import events

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from test_bar import view
from test_tui import FakeCockpit, home, prompt, run, session, shown, until  # noqa: F401

from tmk import bar, tui


class ScriptedBar:
    """What `tui.lease` is in these tests: it records what it is asked and does nothing else."""
    made: ClassVar[list] = []

    def __init__(self, cockpit, deliver):
        self.deliver, self.asked, self.closed, self.stopped = deliver, [], False, False
        ScriptedBar.made.append(self)

    def offer(self, text):
        self.asked.append(text)

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class BarCockpit(FakeCockpit):
    bar_on = True


@pytest.fixture(autouse=True)
def scripted(monkeypatch):
    ScriptedBar.made = []
    monkeypatch.setattr(tui, "lease", ScriptedBar)


def put(p, text, at=None):
    p.value = text
    p.cursor_position = len(text) if at is None else at


async def offer(pilot, app, text, ghost="", hint="", tab=()):
    app.post_message(tui.Incoming("bar", bar.Offer(text, ghost, hint, tab)))
    await pilot.pause()
    await pilot.pause()


async def typed(pilot, app, text, ghost="", **kw):
    put(prompt(app), text)
    await pilot.pause()
    await offer(pilot, app, text, ghost, **kw)


def test_the_ghost_follows_an_offer_and_enter_never_sends_it():
    async def go():
        fc = BarCockpit()
        async with session(fc) as (app, pilot):
            await typed(pilot, app, "ls /h", "ls /home")
            assert prompt(app).suggestion == "ome" and set(ScriptedBar.made[0].asked) == {"ls /h"} and prompt(app).value == "ls /h"
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("ls /h", [])] and prompt(app).suggestion == ""
    run(go())


def test_typing_along_the_ghost_keeps_it_and_any_other_change_clears_it():
    async def go():
        async with session(BarCockpit()) as (app, pilot):
            p = prompt(app)
            await typed(pilot, app, "ls /h", "ls /home")
            await pilot.press("o")
            assert p.suggestion == "me"                       # typing along: the rest stays
            await pilot.press("x")
            assert p.suggestion == ""                         # another letter
            await typed(pilot, app, "ls /h", "ls /home")
            await pilot.press("backspace")
            assert p.suggestion == ""                         # a deletion: Textual alone would keep it
            await typed(pilot, app, "ls /h", "ls /home")
            await pilot.press("left")
            assert p.suggestion == ""                         # the cursor moved off the end
            await typed(pilot, app, "ls /h", "ls /home")
            put(p, "other")
            assert p.suggestion == ""                         # the text was replaced
            await typed(pilot, app, "ls /h", "ls /home")
            await pilot.press("shift+left")
            assert p.suggestion == ""                         # a selection
    run(go())


def test_right_and_end_take_the_ghost_and_ctrl_right_one_word():
    async def go():
        fc = BarCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            await typed(pilot, app, "git c", "git commit -m fix")
            await pilot.press("ctrl+right")
            assert p.value == "git commit" and p.suggestion == " -m fix"
            await pilot.press("ctrl+right")
            assert p.value == "git commit -m" and p.suggestion == " fix"
            await pilot.press("right")
            assert p.value == "git commit -m fix" and p.suggestion == "" and not fc.sent
            await typed(pilot, app, "ls /h", "ls /home")
            await pilot.press("end")
            assert p.value == "ls /home" and p.suggestion == ""
            await pilot.press("right", "end")                 # no ghost: the keys do what they did
            assert p.value == "ls /home" and p.cursor_position == len("ls /home")
    run(go())


def test_the_ghost_is_shown_only_for_one_typed_line_with_the_cursor_at_its_end():
    async def go():
        async with session(BarCockpit(["ls /home", "ls /hub"])) as (app, pilot):
            p = prompt(app)
            await typed(pilot, app, "ls /h", "ls /home")
            await offer(pilot, app, "ls /", "ls /home")                  # an answer for an older text
            assert p.suggestion == "ome"
            p.value = "a\nb"
            p.cursor_position = 3
            await offer(pilot, app, "a\nb", "a\nbc")
            assert p.suggestion == ""                                    # several lines
            put(p, "ls /h", 2)
            await offer(pilot, app, "ls /h", "ls /home")
            assert p.suggestion == ""                                    # the cursor is not at the end
            put(p, "ls /h", 0)
            await pilot.press("shift+end")
            assert p.selected_text == "ls /h" and p.cursor_position == 5
            await offer(pilot, app, "ls /h", "ls /home")
            assert p.suggestion == ""                                    # the whole text is selected, the cursor at its end
            await pilot.press("ctrl+r")
            await offer(pilot, app, "", "x")
            put(p, "ls")
            await offer(pilot, app, "ls", "ls /home")
            assert p.suggestion == "" and p.query_draft is not None      # a search
            await pilot.press("escape")
            put(p, "ls /h")
            await pilot.press("up")                                      # history browsing
            await offer(pilot, app, p.value, p.value + " x")
            assert p.suggestion == ""
    run(go())


def test_the_bar_is_not_asked_while_a_question_waits_or_the_text_is_not_a_line():
    async def go():
        fc = BarCockpit()
        async with session(fc) as (app, pilot):
            asked = ScriptedBar.made[0].asked
            put(prompt(app), "ls")
            await pilot.pause()
            assert set(asked) == {"ls"}
            fc.waiting = lambda: True      # the cockpit says that a question waits (a window that asks is one of them)
            put(prompt(app), "ls /")
            await pilot.pause()
            put(prompt(app), "a\nb")
            await pilot.pause()
            assert set(asked) == {"ls"}
    run(go())


@pytest.mark.parametrize("size", [(120, 40), (30, 8), (50, 12)])
def test_a_ghost_that_does_not_fit_the_row_is_dropped_whole(size):
    async def go():
        async with session(BarCockpit(), size=size) as (app, pilot):
            p = prompt(app)
            room = p.content_size.width
            text = "ls /h"
            fits = text + "x" * (room - len(text) - 2)
            await typed(pilot, app, text, fits)
            assert p.suggestion == fits[len(text):]
            await typed(pilot, app, text, fits + "; rm -rf /notes")         # the tail would be cut off the screen
            assert p.suggestion == ""
            assert p.region.height == 1
    run(go())


def test_the_hint_stands_in_the_status_row_and_goes_with_the_text():
    async def go():
        async with session(BarCockpit(), size=(120, 40)) as (app, pilot):
            before = (prompt(app).region, app.query_one("#status").region)
            await typed(pilot, app, "grep", hint="grep hello FILE")
            assert "grep hello FILE" in str(app.query_one("#status").content) and (prompt(app).region, app.query_one("#status").region) == before
            await pilot.press("x")
            await pilot.pause()
            assert "grep hello FILE" not in str(app.query_one("#status").content)
    run(go())
    async def narrow():
        async with session(BarCockpit(), size=(40, 10)) as (app, pilot):
            await typed(pilot, app, "grep", hint="grep hello FILE and a long text that has no room in a row of forty columns")
            assert "grep hello" not in str(app.query_one("#status").content) and app.query_one("#status").region.height == 1
    run(narrow())


def test_tab_lists_the_options_in_the_order_the_bar_chose_and_the_rest_after_them():
    async def go():
        async with session(BarCockpit()) as (app, pilot):
            await typed(pilot, app, "/h")
            await pilot.press("tab")
            plain = shown(app)
            assert "options: /home/  /home/a  /home/b  /hub" in plain
            await typed(pilot, app, "/h", tab=("/hub", "/home/b", "/nope"))
            await pilot.press("tab")
            assert "options: /hub  /home/b  /home/  /home/a" in shown(app)
            await typed(pilot, app, "/h", tab=("/hub",))
            await pilot.press("left")                                         # the answer was for "/h": Tab looks at "/" now
            await pilot.press("tab")
            assert shown(app).count("options: /home/  /home/a  /home/b  /hub") == 2
    run(go())


def test_with_the_bar_off_or_gone_the_prompt_is_as_it_was():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):           # a cockpit with no bar
            put(prompt(app), "ls /h")
            await pilot.pause()
            assert not ScriptedBar.made and app.inbar is None
        fc = BarCockpit()
        async with session(fc) as (app, pilot):
            b = ScriptedBar.made[0]
            await typed(pilot, app, "ls /h", "ls /home")
            fc.bar_on = False                                         # `:bar off`
            put(prompt(app), "ls /ho")
            await pilot.pause()
            await until(pilot, lambda: b.stopped, "the bar to be stopped")
            assert app.inbar is None and set(b.asked) == {"ls /h"}
            put(prompt(app), "ls /h")
            await offer(pilot, app, "ls /h", "ls /home")
            fc.bar_on = True                                          # `:bar on`: a new one
            put(prompt(app), "ls /hu")
            await pilot.pause()
            assert len(ScriptedBar.made) == 2 and set(ScriptedBar.made[1].asked) == {"ls /hu"}
            app.post_message(tui.Incoming("bar", "input bar off for this session: it failed"))      # it broke
            await pilot.pause()
            await pilot.pause()
            assert app.inbar is False and "input bar off for this session" in shown(app)
            put(prompt(app), "ls /hub")
            await pilot.pause()
            assert len(ScriptedBar.made) == 2 and set(ScriptedBar.made[1].asked) == {"ls /hu"}
    run(go())


def test_quitting_closes_the_bar():
    async def go():
        async with session(BarCockpit()) as (_, pilot):
            await pilot.press("ctrl+d")
            await until(pilot, lambda: ScriptedBar.made[0].stopped, "the bar to be stopped")      # before the session is saved
        assert ScriptedBar.made[0].closed
        async with session(BarCockpit()):                      # any other end of the screen
            pass
        assert ScriptedBar.made[1].closed
    run(go())


# ---- the real thread and tool on the real prompt ----------------------------------------------------------------------------------

class Real(FakeCockpit):
    bar_on = True

    def bar_view(self, text):
        return view([f"ls /home/dir{i % 20}" for i in range(300)] + ["cat /home/a"], self.complete(text))


def test_a_key_to_the_ghost_through_the_real_thread_and_tool(monkeypatch, tmp_path):
    """The numbers of the design (median under 60 ms) are measured by hand with a build running; this checks they are not off by orders of magnitude."""
    monkeypatch.undo()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(bar, "START_WAIT", 0)

    async def go():
        async with session(Real()) as (app, pilot):
            p = prompt(app)
            await until(pilot, lambda: app.inbar and hasattr(app.inbar.bar, "name"), "the engine")
            ts = []
            for i in range(8):
                put(p, "")
                await pilot.pause(0.1)
                t0 = time.perf_counter()
                put(p, "ls /home/d")
                await until(pilot, lambda: p.suggestion, "the ghost")
                ts.append(time.perf_counter() - t0)
            assert p.suggestion.startswith("ir") and statistics.median(ts) < 0.15, ts
            threads = [t for t in threading.enumerate() if t.name == "input-bar"]
        assert threads
        threads[0].join(5)
        assert not threads[0].is_alive() and not list((tmp_path / "tmk-os").glob("bar-*"))
    run(go())


@pytest.mark.parametrize("keys", [["left", "right"], ["home", "right"], ["left", "end"], ["left", "ctrl+right"], ["shift+left", "right"], ["shift+right"], ["ctrl+left", "right"],
                                  ["backspace", "right"]])
def test_keys_that_come_together_take_the_ghost_only_where_it_may_be_shown(keys):
    """Left and Right queued together find the cursor in the middle: taking needs the same conditions as showing, at the moment of taking."""
    async def go():
        async with session(BarCockpit(["ls /home", "ls /hub"])) as (app, pilot):
            p = prompt(app)
            await typed(pilot, app, "ls /h", "ls /home")
            for k in keys:
                app.post_message(events.Key(k, None))
            await pilot.pause(0.3)
            assert p.value in ("ls /h", "ls /", "ls /") and p.suggestion == "" and "home" not in p.value, (keys, p.value)
            await typed(pilot, app, "ls /h", "ls /home")
            app.post_message(events.Key("right", None))
            await pilot.pause(0.2)
            assert p.value == "ls /home"      # a key by itself still takes it
    run(go())


def test_a_question_that_comes_takes_the_ghost_back_and_a_late_offer_is_dropped():
    async def go():
        fc = BarCockpit(["ls /home"])
        async with session(fc) as (app, pilot):
            p = prompt(app)
            await typed(pilot, app, "ls /h", "ls /home", hint="ls PATH")
            assert p.suggestion == "ome" and app.hint
            fc.waiting = lambda: True                           # the cockpit now waits for the user's word
            fc.emit("say", brain="b", text="Shall I?")
            await pilot.pause(0.2)
            assert p.suggestion == "" and app.hint == ""
            await offer(pilot, app, "ls /h", "ls /home", hint="ls PATH")
            assert p.suggestion == "" and app.hint == ""
            await pilot.press("right")
            assert p.value == "ls /h"
    run(go())


@pytest.mark.parametrize("keys, sent", [(["enter", "right"], "ls /h"), (["enter", "end"], "ls /h"), (["enter", "ctrl+e"], "ls /h"), (["enter", "ctrl+right"], "ls /h"),
                                        (["enter", "x"], "ls /h"), (["enter", "backspace"], "ls /h"), (["enter", "ctrl+u"], "ls /h"), (["enter", events.Paste("zz")], "ls /h"),
                                        (["right", "enter"], "ls /home")])
def test_the_line_sent_is_the_line_at_the_moment_of_enter(keys, sent):
    """Keys that come in the same burst as Enter (a ghost taken, a letter, a delete, a paste) change the prompt, never the line that Enter sends."""
    async def go():
        fc = BarCockpit(["ls /home"])
        async with session(fc) as (app, pilot):
            await typed(pilot, app, "ls /h", "ls /home")
            for k in keys:
                app.post_message(k if isinstance(k, events.Event) else events.Key(k, k if len(k) == 1 else None))
            await until(pilot, lambda: fc.sent, "the send")
            await pilot.pause(0.2)
            assert fc.sent == [(sent, [])], fc.sent
    run(go())


def test_an_enter_that_met_the_window_of_a_question_is_not_sent_later():
    """The window opens between the prompt's Enter and its binding (which then goes to the window): the next Enter sends its own line, not that one."""
    async def go():
        fc = BarCockpit([])
        async with session(fc) as (app, pilot):
            p = prompt(app)
            put(p, "old line")
            app.asking, real, met = {"q": 1, "why": "Allow it?", "brief": [], "details": "", "answers": [["Yes", "yes"], ["No", "no"]]}, app._check_bindings, []

            async def late(key, priority=False):      # the window opens before the key has come up from the prompt to the app
                if key == "enter" and not priority and not met:
                    met.append(key)
                    app.sync_ask()
                return await real(key, priority)
            app._check_bindings = late
            app.post_message(events.Key("enter", None))
            await until(pilot, lambda: met, "the key")
            await pilot.pause(0.2)
            assert not fc.sent
            app.asking = None
            app.sync_ask()
            await pilot.pause(0.3)
            assert app.focused is p
            put(p, "new line")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("new line", [])], fc.sent
    run(go())


def test_the_screen_and_the_page_ask_one_bar_not_two(monkeypatch):
    """`--tui --ui` made a bar engine for the screen and another for the page: one cockpit has one."""
    from tmk import webui
    made = []

    class Counting(ScriptedBar):
        def __init__(self, cockpit, deliver):
            super().__init__(cockpit, deliver)
            made.append(self)
    monkeypatch.setattr(bar, "Bar", Counting)
    monkeypatch.setattr(tui, "lease", bar.lease)

    async def go():
        fc = BarCockpit()
        async with session(fc) as (app, pilot):
            await typed(pilot, app, "ls /h", "ls /home")
            page = webui._BarAnswers(fc)
            page.WAIT = 0.05
            page.ask("ls /h")
            assert len(made) == 1 and made[0].asked.count("ls /h") >= 2
            page.close()
            assert not made[0].stopped      # the screen still holds it
    run(go())
    assert made[0].stopped or made[0].closed
