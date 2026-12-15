"""A brain uses the window (#80, slice B): the `use` action (`Cockpit._do_use`, `Desktop.using`, `appspec.play_lines`). Fakes for the runtime, the brains and the frontend;
the clock of the desktop is the fake one (`pause` moves it and ticks), except in the one test of the real wait. The words shared with tests.spec are tested in test_appspec.py."""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import tiny
from test_desktop_cockpit import texts, web_page
from test_see_window import world  # noqa: F401

from tmk import apps as A
from tmk import appspec, uifiles
from tmk.actions import validate
from tmk.brainservice import Reply
from tmk.cockpit import Quiet
from tmk.gate import Gate
from tmk.security import Trust

# A window with a clock (`tick`), a button that arms a question for the clock, buttons that run a line, open an app, close the window, read and then ask, and a size.
LIFE = {"title": "Life", "state": {"n": 0, "armed": False, "paused": False, "note": "", "cols": 0}, "tick": 250,
        "on": {"tick": {"do": [{"if": "=armed", "then": [{"ask": "late question", "into": "note"}]}, {"if": "=not paused", "then": [{"set": {"n": "=n + 1"}}]}]},
               "pause": {"do": []},      # the bug of the acceptance test: the Pause button does nothing
               "arm": {"do": [{"set": {"armed": True}}]},
               "save": {"do": [{"run": "echo {n}"}, {"open": "other"}]},
               "quit": {"do": [{"close": True}]},
               "look": {"do": [{"run": "cat /f", "into": "note"}]},
               "ready": {"args": ["v"], "do": [{"ask": "about {note}", "into": "note"}]},
               "resized": {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}]}},
        "view": [{"type": "display", "text": "=('paused ' if paused else 'running ') + str(n) + ' cols ' + str(cols)"},
                 {"type": "buttons", "columns": 5, "items": [{"label": "Pause", "on_click": {"on": "pause"}}, {"label": "Arm", "on_click": {"on": "arm"}}, {"label": "Save", "on_click": {"on": "save"}},
                                               {"label": "Quit", "on_click": {"on": "quit"}}, {"label": "Look", "on_click": {"on": "look"}}]}]}
FIXED = {"on.pause.do": [{"set": {"paused": True}}]}


def use(*do, name="life"):
    return {"kind": "use", "name": name, "do": list(do)}


def life_world(world, *brains, app=LIFE, web=False, **kw):  # noqa: F811
    w = world(*brains, **kw)
    w.ui.put_app("life", app, "user", web=web)
    w.ui.put_app("other", tiny("Other"), "user")
    w.wid = w.desk.open("life")
    w.ck._pause = lambda seconds: w.tick(seconds)      # the wait of the turn, on the fake clock: one tick for each second
    return w


def said(w):
    return [t for t in texts(w.ck) if t.startswith("use ")]


def inst(w):
    """The person's window of the app."""
    return next(x for x in w.desk._wins.values() if x.name == "life" and not x.test).inst


def the_copy(w):
    """The instance of the test window a `use` works, or None when none is open."""
    return next((x.inst for x in list(w.desk._wins.values()) if x.test), None)


def wait_for(cond, seconds=5):
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.01)
    return cond()


# ---- the gate: a button is never a way round it ------------------------------------------------------------------------------------------
def test_what_the_app_would_do_beyond_a_quiet_read_is_named_and_never_made_also_when_it_comes_late_and_the_users_own_hand_still_does_it(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", [reply(use("[Save] | ! run echo 1", "[Quit] | ! close", "[Arm] wait 1 | ~ running", "[Look] | ~ cols"))]))
    w.rt.apart_text["cat /f"] = "file text"
    res = w.ck.submit("test the life window")
    assert res["ok"]
    text = said(w)[0]
    assert text.startswith("use life: 4 of 4 as expected; would: run echo 1, open other, close, ask late question, ask about file text"), text
    assert w.rt.calls == [] and w.desk.names() == {"life"} and w.ck.brain_service.active() == {} and "[ui]" not in " ".join(texts(w.ck, "input"))      # nothing visible, no app, no window closed, no request
    assert w.rt.apart_calls == [("cat /f", 4_000_000)]                                  # the quiet read was made, and its answer went to the app (the question it led to was named)
    assert inst(w).state["note"] == "" and inst(w).state["armed"] is False and the_copy(w) is None      # the test window worked a copy and is gone: the person's state is as it was
    w.press(w.wid, "Save")                                                              # the user's own hand outside the action: made
    assert wait_for(lambda: w.rt.calls == ["echo 2"] and "other" in w.desk.names())      # (their window kept its clock during the use: n is 2, the copy's was 1)


def test_the_trust_goes_both_ways_the_turn_lowers_the_window_before_the_event_and_the_window_the_turn(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []))
    seen = []
    assert inst(w).trust == Trust.LOCAL
    with w.desk.using("life", Trust.WEB, lambda s: None) as win:      # a turn that web text shaped
        event = the_copy(w).event
        the_copy(w).event = lambda *a, **k: seen.append(the_copy(w).trust) or event(*a, **k)
        appspec.play_lines(win, ["[Pause]"], win.wait)
        assert seen == [Trust.WEB] and the_copy(w).trust == Trust.WEB                  # lowered before the event
    assert inst(w).trust == Trust.LOCAL                                             # the person's window never is: the test window was a copy
    for web, line, lowered in ((True, "[Pause]", True), (False, "[Pause]", False), (True, "[Pause] | ~ running", False)):      # only an answer that shows the window text lowers the turn
        v = life_world(world, FakeBrain("b", [reply(use(line)), reply(say="ok")]))
        inst(v).lower(Trust.WEB if web else Trust.KEYBOARD)                              # the window has read web text (as a quiet read of a web file would have it)
        before = inst(v).trust
        assert v.ck.submit("test the life window")["ok"] and said(v)
        assert (v.ck._ran_low == Trust.WEB and "window of the app life" in " ".join(v.ck._causes)) == lowered, (web, line)
        assert inst(v).trust == before                                               # the person's window is not lowered by a test


def test_a_refused_use_does_nothing_at_all(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Pause]", "[Arm]", "{size 40x20}", name="nope")), reply(say="ok"), reply(use("[Arm]", "{size 40x20}")), reply(say="ok")])
    w = life_world(world, brain)
    before = (inst(w).state, inst(w).size, inst(w).frame()["rev"])
    assert w.ck.submit("do something else")["ok"]                                    # there is no such app: nothing is opened or done
    assert "no installed app called nope" in brain.calls[1][1] and w.desk.names() == {"life"} and (inst(w).state, inst(w).size, inst(w).frame()["rev"]) == before
    w.ck.app_event("ask", "do it", Trust.LOCAL, "life")                              # a request of an app is no line of the user's
    assert "nothing was changed" in brain.calls[3][1] and (inst(w).state, inst(w).size, inst(w).frame()["rev"]) == before
    held = life_world(world, FakeBrain("b", [reply(use("[Arm]"))]))
    web_page(held)
    assert held.ck.submit("test the life window")["ok"] and held.ck._held and not said(held)      # web text shaped it: held, not done
    held.ck.submit(":approve")
    assert said(held) and inst(held).state["armed"] is False      # approved: the `:approve` line names no app, the held `use` is done on a test window, and the person's is as it was


def test_words_that_invent_what_the_app_got_wait_beyond_ten_seconds_and_an_app_that_is_being_tested_is_refused(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []))
    with w.desk.using("life", Trust.MODEL, lambda s: None) as win:
        right, of, wrong = appspec.play_lines(win, ["tick | ~ x", "<ok> | ~ x", "fail | ~ x", "wait 0 | ~ x", "wait 6 wait 6 | ~ running", "[Pause]"], win.wait)
        assert (right, of) == (1, 5) and win.cut and win.left == 0
        assert [x.split(": ", 1)[1].split(" ")[0] for x in wrong[:3]] == ["tick:", "<ok>:", "fail:"] and "tests.spec only" in wrong[0]
        assert "wait SECONDS" in wrong[3] and len(wrong) == 4
        with pytest.raises(ValueError, match="being tested already"):
            w.desk.using("life", Trust.MODEL, lambda s: None).__enter__()
    with pytest.raises(ValueError, match="no installed app"):
        w.desk.using("nope", Trust.MODEL, lambda s: None).__enter__()


# ---- a window that goes away or starts anew, a cancel, a size, a request that was only named ------------------------------------------------------
def test_a_test_window_that_closes_during_a_wait_fails_the_action_and_quotes_nothing_and_the_persons_window_closing_does_not(world):  # noqa: F811
    for theirs in (False, True):
        brain = FakeBrain("b", [reply(use("[Pause] wait 1 | ~ running")), reply(say="ok")])
        w = life_world(world, brain)
        inst(w).lower(Trust.WEB)

        def pause(seconds, w=w, theirs=theirs):
            if seconds:
                w.desk.close("life" if theirs else next(x.id for x in w.desk._wins.values() if x.test))
        w.ck._pause = pause
        assert w.ck.submit("test the life window")["ok"]
        if theirs:      # their window closed: the test goes on with its copy
            assert said(w) == ["use life: 1 of 1 as expected"], said(w)
        else:      # the test window closed: no "as expected" of a dead window
            assert said(w) == [] and "the window closed" in brain.calls[1][1] and "window of the app life" not in " ".join(w.ck._causes)


def test_a_state_that_starts_anew_in_the_middle_is_lowered_again_before_the_next_event(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []))
    with w.desk.using("life", Trust.WEB, lambda s: s and the_copy(w).reset()) as win:
        appspec.play_lines(win, ["[Arm] wait 1 [Arm]"], win.wait)
        assert win.trust == Trust.WEB and the_copy(w).trust == Trust.WEB      # what was typed after the reset sits at the trust of the brain's turn
    assert inst(w).trust == Trust.LOCAL


def test_a_cancel_is_looked_for_between_words(world, monkeypatch):  # noqa: F811
    w = life_world(world, FakeBrain("b", [reply(use("[Arm] [Pause] [Pause] [Pause]"))]))
    del w.ck._pause      # the real one looks for a cancel
    n, event = [], A.Instance.event
    monkeypatch.setattr(A.Instance, "event", lambda self, *a, **k: n.append(w.ck.cancel()) or event(self, *a, **k))
    assert w.ck.submit("test the life window")["cancelled"] and len(n) == 1 and the_copy(w) is None


def test_a_size_with_no_frontend_that_told_one_goes_to_the_app_as_data_the_other_lines_go_on_and_the_answer_says_nothing_drew_it(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Arm]", "{size 40x20} | ~ cols 40", "{size 60x20} | fits", "[Save]")), reply(say="ok")])
    v = life_world(world, brain)      # (a page is open, and has told no size: the new desktop does not report one yet)
    assert v.ck.submit("test the life window")["ok"] and inst(v).state["armed"] is False and "cols 0" in v.text(v.wid) and inst(v).size is None      # (the person's window is not the one that was sized)
    assert "1 of 2 as expected; line 3: cannot be known here: {size} told the app a size, and no terminal or page drew the window at it" in brain.calls[1][1]      # the others went on


def test_a_use_that_fails_closes_its_test_window_and_the_app_can_be_tested_again(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), frontend=False)
    with pytest.raises(RuntimeError), w.desk.using("life", Trust.MODEL, lambda s: None):
        assert the_copy(w) is not None
        raise RuntimeError("boom")
    assert the_copy(w) is None and next(x for x in w.desk._wins.values()).using is None
    with w.desk.using("life", Trust.MODEL, lambda s: None):
        pass


def test_a_use_waits_for_the_files_outside_the_sync_lock_so_a_load_that_holds_them_can_go_on(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), frontend=False)
    w.desk.close("life")      # (closed: the use reads the saved files, and the state writer has them for a moment)
    left, owned = [2], []
    real = w.desk._saved
    w.desk._saved = lambda name: None if (left.__setitem__(0, left[0] - 1) or left[0] >= 0) else real(name)

    def pause(seconds):
        owned.append(w.desk._sync_lock._is_owned())      # (the load of the person's window needs this lock to finish)
    with w.desk.using("life", Trust.MODEL, pause) as use:
        assert use is not None and the_copy(w) is not None
    assert owned == [False, False]


BUSY = {"title": "Busy", "state": {"busy": False, "out": "", "two": ""},
        "on": {"go": {"do": [{"if": "=not busy", "then": [{"set": {"busy": True}}, {"ask": "q", "into": "out", "failed": {"on": "oops"}}]}]},
               "nop": {"do": []}, "oops": {"args": ["why"], "do": [{"set": {"busy": False, "out": "=why"}}]},
               "chain": {"do": [{"set": {"busy": True}}, {"ask": "q1", "into": "out", "reply": {"on": "next"}}]},
               "next": {"args": ["t"], "do": [{"ask": "q2", "into": "two"}]}},
        "view": [{"type": "text", "text": "=('waiting ' if busy else 'idle ') + out + two"},
                 {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}, {"label": "Nop", "on_click": {"on": "nop"}}, {"label": "Chain", "on_click": {"on": "chain"}}]}]}


def test_a_request_that_was_only_named_is_never_made_and_the_persons_window_does_not_wait_for_it(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", [reply(use("[Go] | ~ waiting"))]), app=BUSY)
    assert w.ck.submit("test the life window")["ok"] and said(w) == ["use life: 1 of 1 as expected; would: ask q"]
    assert inst(w).state["busy"] is False and inst(w).state["out"] == "" and w.ck.brain_service.active() == {}


def test_a_tagged_call_that_lands_after_its_use_ended_finds_no_window_and_asks_nothing(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), app={**BUSY, "face": "<p>a face</p>"})
    with w.desk.using("life", Trust.MODEL, lambda s: None) as use:
        win = next(x for x in w.desk._wins.values() if x.test)
        epoch = w.desk.face_of(win.id)["epoch"]
    with pytest.raises(ValueError, match="not open"):
        w.desk.call(win.id, "go", {}, epoch, press="tok", page="p1")
    assert inst(w).state["busy"] is False and use.named == [] and not w.ck.brain_service.active()


def test_a_test_window_takes_no_input_but_the_brains_own_presses_and_the_persons_window_takes_theirs_during_the_use(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), app={**BUSY, "face": "<p>a face</p>"})
    with w.desk.using("life", Trust.MODEL, lambda s: None):
        win = next(x for x in w.desk._wins.values() if x.test)
        epoch = w.desk.face_of(win.id)["epoch"]
        with pytest.raises(ValueError, match="takes no input"):
            w.desk.call(win.id, "go", {}, epoch)
        assert the_copy(w).state["busy"] is False
        w.desk.call(w.wid, "chain", {}, w.desk.face_of(w.wid)["epoch"])      # the person's own window works as ever
        assert inst(w).state["busy"] is True and the_copy(w).state["busy"] is False
    assert the_copy(w) is None


def test_the_answer_to_a_request_made_before_the_use_is_the_users_own_chain_and_is_made(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", [reply(use("[Nop] wait 1 | ~ waiting"))]), app=BUSY)
    asked = []
    w.ck.brain_service.submit = lambda req, done: asked.append((req, done)) or type("T", (), {"cancel": lambda s: None})()
    w.press(w.wid, "Chain")
    w.ck._pause = lambda s: s and asked[0][1](Reply("a1", "", Trust.LOCAL))
    assert w.ck.submit("test the life window")["ok"] and [a[0].text for a in asked] == ["q1", "q2"]      # `next` asked q2 for real
    assert inst(w).state["busy"] is True      # the answer landed on the person's window, which the test never touched


def test_fits_comes_from_the_report_of_the_terminal_in_the_words_of_the_app_action(world):  # noqa: F811
    tall = {**LIFE, "view": [*LIFE["view"], *[{"type": "text", "text": f"row {i}"} for i in range(14)]]}
    w = life_world(world, FakeBrain("b", []), app=tall)
    with w.desk.using("life", Trust.MODEL, lambda s: None) as win:
        right, of, wrong = appspec.play_lines(win, ["[Pause] | fits"], win.wait)
    said_so = "; ".join(uifiles.problems(w.desk.seen("life", 1)[0]))
    assert said_so and (right, of, wrong) == (0, 1, [f"line 1: {said_so}"])
    v = life_world(world, FakeBrain("b", []))
    v.desk.resize(v.wid, 66, 35)
    with v.desk.using("life", Trust.MODEL, lambda s: None) as win:
        assert appspec.play_lines(win, ["[Pause] | fits", "fits"], win.wait) == (2, 2, [])
    u = life_world(world, FakeBrain("b", []), frontend=False)
    u.desk.resize(u.wid, 66, 35)
    with u.desk.using("life", Trust.MODEL, lambda s: None) as win:
        assert "cannot be known here" in appspec.play_lines(win, ["[Pause] | fits"], win.wait)[2][0]       # no report: the browser
        assert "cannot be known here: {size} told the app a size" in appspec.play_lines(win, ["{size 40x20} | fits"], win.wait)[2][0]      # and none draws it at that size


def test_twenty_lines_are_allowed_and_lines_with_no_expected_side_are_setup_when_another_has_one(world):  # noqa: F811
    assert validate(use(*["[Pause]"] * 20)).args["do"] == ["[Pause]"] * 20
    brain = FakeBrain("b", [reply(use("wait 1", "[Arm] wait 1", "[Pause] wait 1 | ~ running"))])
    w = life_world(world, brain)
    assert w.ck.submit("test the life window")["ok"] and len(brain.calls) == 1 and said(w) == ["use life: 1 of 1 as expected; would: ask late question"]      # nothing quoted, no round


def test_a_label_with_a_bar_is_a_button_and_two_buttons_of_a_name_are_told(world):  # noqa: F811
    bar = {**LIFE, "view": [LIFE["view"][0], {"type": "buttons", "items": [{"label": "A|B", "on_click": {"on": "arm"}}, {"label": "Two", "on_click": {"on": "arm"}}, {"label": "Two", "on_click": {"on": "pause"}}]}]}
    brain = FakeBrain("b", [reply(use("[A|B] wait 1 | ~ running", "[Two] | ~ running")), reply(say="ok")])
    w = life_world(world, brain, app=bar)
    assert w.ck.submit("test the life window")["ok"] and inst(w).state["armed"] is False
    assert "line 2: [Two]: there are 2 buttons with that name" in brain.calls[1][1] and "1 of 2 as expected" in brain.calls[1][1]


def test_what_was_read_before_the_state_started_anew_keeps_its_label_and_a_setup_line_tells_an_error(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Look] | ~ nothing", "wait 1")), reply(say="ok")])
    w = life_world(world, brain)
    w.ck.peek = lambda cmd, trust, current=None: Quiet("text of a web page", Trust.WEB)
    w.ck._pause = lambda s: inst(w).reset() if s else None
    assert w.ck.submit("test the life window")["ok"] and "0 of 1 as expected" in brain.calls[1][1]
    assert w.ck._ran_low == Trust.WEB and w.ck._causes      # the first line's answer quotes the page
    bad = {**LIFE, "on": {**LIFE["on"], "pause": {"do": [{"set": {"armed": True}}]}, "arm": {"do": [{"set": {"n": "=1 // (0 if armed else 1)"}}]}}}
    told = FakeBrain("b", [reply(use("[Pause] | ~ running", "[Arm]")), reply(say="ok")])
    v = life_world(world, told, app=bad)
    assert v.ck.submit("test the life window")["ok"] and len(told.calls) == 2
    assert "1 of 1 as expected; line 2: the window shows the error" in told.calls[1][1]


# ---- the answer, and the acceptance test --------------------------------------------------------------------------------------------------
def test_a_fake_brain_finds_the_pause_that_does_nothing_in_the_same_answer_and_fixes_it_with_a_set_and_the_extra_round_is_short(world):  # noqa: F811
    bug = reply({"kind": "app", "name": "life", "def": {**LIFE, "window": {"w": 400, "h": 300}}}, use("[Pause] wait 1 | ~ paused"))
    fix = reply({"kind": "app", "name": "life", "set": FIXED}, use("[Pause] wait 1 | ~ paused"))
    brain = FakeBrain("b", [bug, fix])
    w = world(brain)
    w.ck._pause = lambda seconds: w.tick(seconds)
    w.ui.put_app("other", tiny("Other"), "user")
    assert w.ck.submit("make a life game with a pause button")["ok"] and len(brain.calls) == 2
    told = next(x for x in brain.calls[1][1].splitlines() if "use life" in x)      # what the brain is told of its first use
    assert "0 of 1 as expected; line 1: expected a text with 'paused'" in told
    assert said(w)[-1] == "use life: 1 of 1 as expected" and len(brain.calls) == 2         # the fix is right: no third round
    extra = len(told) + len(fix)
    print(f"characters of the extra round: {extra} (about {extra // 3} tokens)")
    assert extra // 3 < 300 and w.ck.router.records[-1][2] is True


def test_a_line_with_no_expected_side_tells_what_changed_and_asks_for_a_round_and_all_right_does_not(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("[Arm]", "[Pause] wait 1")), reply(use("[Pause] wait 1 | ~ cols"))])
    w = life_world(world, brain)
    assert w.ck.submit("test the life window")["ok"] and len(brain.calls) == 2           # the first answer asked to see: a round; the second was right: none
    assert said(w) == ["use life: now: running 2 cols 0; would: ask late question", "use life: 1 of 1 as expected"]      # only the text that changed; the second test started from the person's state, which the first left alone


def test_the_test_window_is_told_the_size_and_the_persons_keeps_theirs_a_real_wait_ends_at_ctrl_c_and_the_users_hand_works_during_it(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", [reply(use("{size 40x20} wait 10"))]), frontend=False)
    del w.ck._pause                                                                      # the real wait of the turn
    w.desk.resize(w.wid, 66, 35)
    assert inst(w).size == (66, 35) and "cols 66" in w.text(w.wid)
    done = threading.Thread(target=lambda: w.ck.submit("test the life window"))
    t0 = time.time()
    done.start()
    assert wait_for(lambda: w.ck._parked is not None and the_copy(w) is not None and the_copy(w).size == (40, 20))      # the copy is small while it waits, and the turn lets go of the lock
    assert inst(w).size == (66, 35) and "cols 66" in w.text(w.wid)                       # theirs is not
    w.press(w.wid, "Save")                                                              # the user's hand: made, with no deadlock
    assert wait_for(lambda: w.rt.calls) and w.rt.calls[0].startswith("echo ")
    w.ck.cancel()
    done.join(5)
    assert not done.is_alive() and time.time() - t0 < 4                                  # Ctrl+C ended the wait
    assert inst(w).size == (66, 35) and "cols 66" in w.text(w.wid) and the_copy(w) is None and next(x for x in w.desk._wins.values()).using is None


def test_the_words_added_to_the_prompt_are_few():
    from tmk import cockpit as C
    line = next(x for x in C.APP_ACTIONS.splitlines() if '"kind":"use"' in x)
    # 1210: the app action names the small edits of a face (`set` face: [[old, new]]), 56 characters; 1500: the component action line, about 270 characters
    # 450 and 1670: the press words a brain would otherwise learn by failing (3e, +130 characters); 1690: the hosts an app asks the user about (#141, +16)
    assert len(line) <= 450 and len(C.APP_ACTIONS) <= 1690 and '"more"' in line      # about 106 tokens added to the system prompt


ROWS = "\n".join(f"row {n}" for n in range(60))


def test_in_the_real_terminal_the_test_gets_a_pane_of_its_own_that_goes_and_the_persons_pane_is_never_touched():
    pytest.importorskip("textual")
    import asyncio
    import tempfile
    from pathlib import Path

    from test_desktop import World
    from test_tui import run, until
    from test_tui_windows import desktop, pane, settle
    app = {"title": "Go", "state": {"n": 0, "cols": 0, "more": ""}, "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}, "grow": {"do": [{"set": {"more": ROWS}}]}, "resized": {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}]}},
           "view": [{"type": "text", "text": "=str(n) + ' ' + str(cols)"}, {"type": "button", "label": "Go", "on_click": {"on": "go"}},
                    {"type": "button", "label": "Grow", "on_click": {"on": "grow"}}, {"type": "text", "text": "=more"}]}
    with tempfile.TemporaryDirectory() as root:
        w = World(Path(root), ())
        try:
            w.ui.put_app("go", app, "user")
            w.desk.open("go")

            async def go():
                async with desktop(w) as (tui, pilot):
                    p = pane(tui, "go")
                    cols, rows = p.room()
                    await until(pilot, lambda: p.told == (cols, rows) and f" {cols}" in p.frame["blocks"][0]["text"], "the size told")
                    def play(*lines):      # (on a thread of its own: the pane answers a size on the loop's)
                        with w.desk.using("go", Trust.MODEL, lambda s: None) as win:
                            return appspec.play_lines(win, list(lines), win.wait)
                    assert await asyncio.to_thread(play, "{size 30x8} | ~ 0 30", "[Go] | ~ 1 30") == (2, 2, [])
                    await settle(pilot, 0.2)
                    assert p.room() == (cols, rows) and p.frame["blocks"][0]["text"] == f"0 {cols}" and len(tui.desk.panes) == 1      # the test pane went, theirs was never touched
                    assert tui.desk.names() == {"go"}
                    right, of, wrong = await asyncio.to_thread(play, "[Go] | fits", "[Grow] | fits")      # `fits` is of the window after the click, not of the one before it
                    assert (right, of) == (1, 2) and "line 2:" in wrong[0] and "out of sight" in wrong[0], wrong
            run(go())
        finally:
            w.ck.close()


@pytest.mark.parametrize("do", [["[Pause]"] * 21, ["x" * 501], [5], "", {"a": 1}, None, [[1, 2]], []])
def test_a_use_that_is_badly_formed_fails_alone_and_the_app_made_beside_it_stays(world, do):  # noqa: F811
    made = {"kind": "app", "name": "dice", "def": {"title": "D", "view": [{"type": "text", "text": "hi"}]}}
    brain = FakeBrain("b", [reply(made, {"kind": "use", "name": "dice", "do": do}), reply(say="ok")])
    w = life_world(world, brain)
    action = validate({"kind": "use", "name": "dice", "do": do})      # (a bad `do` is no bad answer)
    assert "app dice" in Gate.describe(action)
    assert w.ck.submit("make dice and test it")["ok"]
    assert "dice" in w.desk.ui.apps() and "use: 'do' is a line or a list of 1 to 20 lines, each of at most 500 characters" in brain.calls[1][1]
