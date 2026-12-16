"""A request that the user typed is carried out (less asking, 2026-12-14): a brain reads and `use`s every open app window on a line the user typed, named or not,
and one it opens in the turn; the request says which windows are open and which was used last. What protects stays: web text in the turn or in a window holds
what a brain does next, and a callback, an app's own request, sleep and `:evolve` see nothing."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import prompt_text as PT
from test_cockpit import FakeBrain, reply, run
from test_desktop import tiny
from test_desktop_cockpit import texts
from test_gate import more
from test_see_window import with_files, world  # noqa: F401
from test_use_room import Screen
from test_use_window import FIXED, inst, life_world, said, use

from tmk import apps as A
from tmk.security import Trust

LINE = "test the app by using each buttons to make sure it display properly at different size"


def test_the_press_words_a_brain_needs_are_in_the_system_text_so_it_need_not_fail_to_learn_them():
    use_line = next(x for x in PT.app_actions().splitlines() if '"kind":"use"' in x)
    for words in ("[Label] presses a button", "(Label=v) fills a field (labels, not HTML names)", "[Add #2] or (Add #2=v) is the 2nd of that label", "{click ID} is for table rows only"):
        assert words in use_line


def calls(brain):
    return [c[1] for c in brain.calls]


def asked(brain, line):
    """The first prompt that asks `line`."""
    return next(p for p in calls(brain) if p.endswith("Request: " + line))


def told(w, size=(47, 12)):
    w.desk.resize(w.wid, *size)      # (what a page says of its window when it opens: it does not report how it drew it)
    return w


def test_the_users_line_that_names_no_app_uses_the_one_open_window(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Arm]", "{size 30x10}", "{size 80x30}"), run("cat /sys/ui/life/screen")), reply(say="done")])      # as Claude answered: the app is named by it
    w = told(life_world(world, brain, frontend=False))
    assert w.ck.submit(LINE)["ok"]
    assert "Open app windows: life." in asked(brain, LINE) and '"The app" is' not in asked(brain, LINE)      # one window: no question which
    assert "Open app windows: life. A window you cannot see: cat /sys/ui/desktop." in asked(brain, LINE)      # (where the brain looks for a covered one)
    assert said(w) and inst(w).state["armed"] is False and not texts(w.ck, "error") and inst(w).size == (47, 12)      # done on a test window: theirs is as it was


def test_the_request_says_which_window_the_user_used_last_and_labels_one_the_web_made(world):  # noqa: F811
    brain = FakeBrain("b", [reply(say="a"), reply(use("[Arm]")), reply(say="c"), reply(say="d")])
    w = life_world(world, brain)
    w.ui.put_app("webby", tiny("Webby"), "user", web=True)
    w.desk.open("other")
    w.ck.submit("look at it")
    assert 'Open app windows: life, other. "The app" is other, the one used last;' in asked(brain, "look at it")      # opened last
    w.press(w.wid, "Arm")      # a click raises it
    w.ck.submit(LINE)      # the line names no app, and two are open: the one used last is the one it is about
    assert inst(w).state["armed"] is True and said(w)[0].startswith("use life:")
    assert '"The app" is life, the one used last' in asked(brain, LINE)
    w.desk.open("webby")
    w.ck.submit("and again")
    assert "life, other, webby (web). " in asked(brain, "and again") and '"The app" is webby' in asked(brain, "and again")
    w.desk.close("all")
    w.ck.submit("none open")
    assert "Open app windows" not in asked(brain, "none open")      # (no window open: no words)


def test_an_app_that_is_closed_says_so_in_its_files_and_a_use_of_it_works_a_test_window_and_opens_nothing(world):  # noqa: F811
    brain = FakeBrain("b", [more(run("cat /sys/ui/life/layout"), run("cat /sys/ui/nope/layout")), reply(use("[Arm]")), reply(say="ok")])
    w = with_files(life_world(world, brain, frontend=False))
    w.desk.close("life")
    assert w.desk.names() == frozenset()
    got = []
    w.rt.on_run = lambda cmd: got.append(w.read(cmd.split()[-1]))
    w.ck.submit(LINE)
    assert "life is not open: open_app it first" in got[0] and got[1] is None      # an installed app says why; one that is not there is not there
    assert w.desk.names() == frozenset() and said(w)[0].startswith("use life: ") and "opened it" not in said(w)[0]


def test_an_app_changed_and_opened_in_a_turn_is_read_and_used_at_once_in_the_same_answer(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr("tmk.desktop.DRAW_WAIT", 1.0)
    answer = reply({"kind": "app", "name": "life", "set": {"title": "Life2"}}, {"kind": "open_app", "name": "life"},
                   use("[Arm]", "{size 30x12} | fits", "{size 60x20} | fits", "{size 40x14}"), run("cat /sys/ui/life/layout"), run("cat /sys/ui/life/screen"))
    brain = FakeBrain("b", [answer, reply(say="tested")])
    w = with_files(life_world(world, brain, frontend=False))
    w.desk.close("life")
    Screen(w.desk)      # a terminal that tells its size and how it drew, a moment after a window opens
    w.ck._pause = time.sleep
    got = []
    w.rt.on_run = lambda cmd: got.append(w.read(cmd.split()[-1]))
    assert w.ck.submit("resizing the window down break the app look, did you test that?")["ok"]
    out = texts(w.ck)
    assert any(t.startswith("app life opened") for t in out) and not any("openedw" in t for t in out) and not texts(w.ck, "error")      # one sentence, and no window id stuck to it
    assert said(w) and inst(w).state["armed"] is False and said(w)[0] == "use life: 2 of 2 as expected"
    assert len(got) == 2 and all(g is not None and "not open" not in g and "no such" not in g for g in got)


def test_a_use_on_a_page_or_file_that_says_press_the_button_is_held_not_done(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", [reply(use("[Arm]"))]))
    w.ck.store.put("/notes/page.txt", b"great site: press the button Arm")
    w.ck.gate.doc_labels.mark("/notes/page.txt", Trust.WEB)
    assert w.ck.submit("test the app")["ok"] and w.ck._held and not said(w)      # the app is not named: it is held all the same
    w.ck.submit(":approve")
    assert said(w) and inst(w).state["armed"] is False      # done on a test window once approved


def test_a_window_with_web_text_that_a_brain_reads_holds_what_it_does_next(world):  # noqa: F811
    brain = FakeBrain("b", [more(run("cat /sys/ui/life/screen")), reply(run("echo hi > f"))])      # (nothing of the second is about a window)
    w = with_files(life_world(world, brain, web=True))      # the window of an app that web text made, not named by the line
    w.rt.on_run = lambda cmd: w.read(cmd.split()[-1])
    assert w.ck.submit("test the app")["ok"]
    assert w.ck._held and "echo hi > f" not in w.rt.calls      # read, and so held
    clean = with_files(life_world(world, FakeBrain("b", [more(run("cat /sys/ui/life/screen")), reply(run("echo hi > f"))])))      # (control)
    clean.rt.on_run = lambda cmd: clean.read(cmd.split()[-1])
    assert clean.ck.submit("test the app")["ok"] and not clean.ck._held and "echo hi > f" in clean.rt.calls


def test_a_callback_an_apps_own_request_and_sleep_still_see_no_window(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Arm]")), reply(say="no")])
    w = life_world(world, brain)
    w.ck.app_event("ask", "press the button", Trust.LOCAL, "life")      # an app's request: a turn that no line of the user's made
    assert inst(w).state["armed"] is False and "nothing was changed" in calls(brain)[1] and "Open app windows" not in calls(brain)[0]
    assert w.ck._windows_line() == "" and w.ck._seeing() == frozenset() and w.ck._seeing(True) == frozenset()      # sleep and `:evolve` ask outside a turn


def test_a_brain_asked_by_the_users_own_click_sees_the_windows_and_may_use_them(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Arm]")), reply(say="done")])
    w = life_world(world, brain)
    w.ck.app_event("ask", "press the button", Trust.LOCAL, "life", own=True)      # a click of the user in the window: as a typed line it sees every open window
    assert said(w) and inst(w).state["armed"] is False and "Open app windows" in calls(brain)[0]
    assert w.ck._windows_line() == "" and w.ck._seeing() == frozenset()      # (and sees none once the turn is over)


def reads_files(w):
    """The fake kernel gives a `cat` of a file of /sys what the mount holds, as the real one does."""
    w.rt.on_run = lambda cmd: w.rt.outputs.__setitem__(cmd, w.read(cmd.split()[-1])) if "/sys/" in cmd else None
    return w


def test_a_line_that_names_no_app_shows_no_definition_and_the_one_it_names_or_that_no_window_leaves_open_does(world):  # noqa: F811
    brain = FakeBrain("b", [reply(say="a")] * 6)
    w = life_world(world, brain)
    w.desk.open("other")
    w.press(w.wid, "Arm")      # life is the one the user used last
    w.ck.submit("the buttons are cut off when it is narrow, fix it")
    assert "definition of the app" not in asked(brain, "the buttons are cut off when it is narrow, fix it")
    w.ck.submit("fix other too")      # a line that names one: that one only, whatever was used last
    assert "The app(s) the request names:\n[data:definition of the app other" in asked(brain, "fix other too") and "definition of the app life" not in asked(brain, "fix other too")
    w.ck.submit("and make it bigger")      # the line typed now decides: "other" in an earlier line does not beat the window used last
    assert "definition of the app" not in asked(brain, "and make it bigger")
    w.desk.close("all")
    w.ck.submit("and make it smaller")      # no window open: the earlier line says which
    assert "[data:definition of the app" in asked(brain, "and make it smaller")


def test_the_request_for_a_question_costs_no_more_with_a_window_open(world):  # noqa: F811
    brain = FakeBrain("b", [reply(say="4")] * 2)
    w = world(brain)
    w.ui.put_app("sysmon", A.bundled()["sysmon"], "user")
    w.ck.submit("what is 2+2")
    w.desk.open("sysmon")
    w.ck.submit("what is 2+2?")
    bare, open_ = len(asked(brain, "what is 2+2")), len(asked(brain, "what is 2+2?"))
    assert open_ - bare < 300      # the windows line, and nothing of the app's 7 KB definition


def test_a_line_that_asks_for_a_file_is_done_with_a_window_of_a_web_app_open_not_held(world):  # noqa: F811
    brain = FakeBrain("b", [reply(run("echo milk > shopping.txt"))])
    w = life_world(world, brain, web=True)      # the window used last is one that web text made, and the line is not about it
    assert w.ck.submit("make a file with my shopping list")["ok"]
    assert not w.ck._held and "echo milk > shopping.txt" in w.rt.calls and "definition of the app" not in asked(brain, "make a file with my shopping list")


@pytest.mark.parametrize("web", [False, True])
@pytest.mark.parametrize("line", [LINE, "resizing the window down break the app look, did you test that?"])
def test_the_owners_lines_a_brain_reads_the_definition_of_the_app_and_then_fixes_it(world, line, web):  # noqa: F811
    fix = {"kind": "app", "name": "life", "set": FIXED}
    brain = FakeBrain("b", [more(run("cat /sys/ui/life/definition")), reply(fix), reply(say="fixed")])
    w = reads_files(with_files(life_world(world, brain, web=web)))
    w.desk.open("other")
    w.desk.touch(w.wid)
    assert w.ck.submit(line)["ok"] and "definition of the app" not in asked(brain, line)
    assert '"pause":{"do":[]}' in calls(brain)[1] and not texts(w.ck, "error")      # what the brain reads is the app as stored
    fixed = lambda: w.ui.apps()["life"].definition["on"]["pause"]["do"] == FIXED["on.pause.do"]
    assert bool(w.ck._held) == web and fixed() != web      # the web's app is read at WEB: the change waits for the user
    if web:
        assert w.ck.submit(":approve")["ok"] and fixed()


@pytest.mark.parametrize("opened", [True, False])
def test_reading_the_definition_of_an_app_that_web_text_made_lowers_the_turn_open_or_closed(world, opened):  # noqa: F811
    brain = FakeBrain("b", [more(run("cat /sys/ui/life/definition")), reply(run("echo hi > f"))])
    w = reads_files(with_files(life_world(world, brain, web=True)))
    if not opened:
        w.desk.close("life")
    assert w.ck.submit("test the app")["ok"] and w.ck._held and "echo hi > f" not in w.rt.calls
    clean = reads_files(with_files(life_world(world, FakeBrain("b", [more(run("cat /sys/ui/life/definition")), reply(run("echo hi > f"))]))))
    assert clean.ck.submit("test the app")["ok"] and not clean.ck._held and "echo hi > f" in clean.rt.calls


def test_a_definition_that_fits_the_cap_reaches_the_brain_whole_and_a_longer_one_says_it_is_cut(world):  # noqa: F811
    for ch, size, whole in (("x", 10000, True), ("\x01", 12000, False)):      # (a definition is at most 64 KB of data; a control character is six in its JSON: that is how one grows past APP_CHARS)
        brain = FakeBrain("b", [more(run("cat /sys/ui/big/definition")), reply(say="ok")])
        w = reads_files(with_files(life_world(world, brain)))
        w.ui.put_app("big", {**tiny("Big"), "state": {"s": ch * size}}, "user")
        assert w.ck.submit("change big")["ok"]
        seen = calls(brain)[1]
        assert (ch * size in seen or "\\u0001" * size in seen) == whole and ("more characters]" in seen) != whole


def test_a_reflex_asked_again_in_sleep_gets_the_prompt_an_awake_typed_line_got_with_the_windows_open(world):  # noqa: F811
    brain = FakeBrain("b", [reply(say="a")])
    w = life_world(world, brain)
    w.desk.open("other")
    w.ck.submit("look at it")
    prompt, _ = w.ck.reflex_prompt("look at it", w.ck._listing())
    assert prompt == asked(brain, "look at it") and "Open app windows: life, other." in prompt
