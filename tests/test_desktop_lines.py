"""The steps of a handler behind a visible `run` (tmk/desktop.py `_line`, tmk/apps.py `Instance.resume`): who takes them (once), what the `failed` handler of the line hears and when,
what a line leaves of the errors a window shows, a line that is held and then approved, an app that is changed while a line runs, the reads of one click, and whose act the lines behind
are. The cockpit's turn is a fake (`Turns` of test_desktop.py); the real engine's side is in test_desktop_engine.py."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_desktop import _until, click, forget, world  # noqa: F401 - `world` is a fixture

from tmk import appspec
from tmk import desktop as D
from tmk.cockpit import Busy, _Origin
from tmk.security import Trust

BAD = {"args": ["why"], "do": [{"set": {"note": "=why"}}]}


def app(*steps, state=None, **more):
    """A window with a Go button whose handler is `steps`, a text of its note, and the handler `bad` that keeps what a failed line says."""
    return {"title": "Lines", "state": {"note": "", "n": 0, **(state or {})}, "view": [{"type": "button", "label": "Go", "on_click": {"on": "go"}}, {"type": "text", "text": "=note"}],
            "on": {"go": {"do": list(steps)}, "bad": BAD}, **more}


RM_THEN = [{"run": "rm x", "failed": {"on": "bad"}}, {"set": {"n": "=n + 1", "note": "done"}}]


def line_of(w, ok=True, held=False, said=(), each=None, exit=0):
    """The cockpit's turn for a visible line: what the turn says goes out as the cockpit's events, and `done` is what the cockpit's `done` event holds. Returns what it was asked."""
    asked = []

    def app_event(kind, text, trust, name, current=None, own=False):
        if current is not None and not current():
            return None
        asked.append((kind, text, own))
        for type_, said_text in said:
            w.ck._emit(type_, text=said_text)
        if each:
            each(len(asked))
        return {"type": "done", "ok": ok, "cancelled": False, "held": held, "exit": exit, "low": int(Trust.KEYBOARD)}
    w.ck.app_event = app_event
    return asked


def open_app(w, defn, name="a"):
    w.ui.put_app(name, defn, "user")
    wid = w.desk.open(name)
    return wid, w.desk._wins[wid].inst


# ---- a brain's `use`: the steps behind a line are taken once ---------------------------------------------------------------------------------------------------------------
def test_a_use_takes_the_steps_behind_a_visible_line_once_when_a_button_is_clicked(world):  # noqa: F811
    w = world()
    _, inst = open_app(w, app(*RM_THEN))
    with w.desk.using("a", Trust.MODEL, time.sleep) as win:
        got = appspec.play_lines(win, ["[Go] | ~ done", "[Go] | ! run rm x", "[Go]"], win.wait)
        assert win.state["n"] == 3      # one click, one `+ 1` (on the test window's copy)
    assert got == (2, 2, []) and inst.state["n"] == 0


def test_a_use_takes_the_steps_behind_a_line_once_when_a_face_press_calls_the_handler(world):  # noqa: F811
    w = world()
    _, inst = open_app(w, {"title": "F", "state": {"n": 0}, "face": "<p>x", "on": {"del": {"args": ["f"], "do": [{"run": "rm {f}"}, {"set": {"n": "=n + 1"}}]}}})
    with w.desk.using("a", Trust.MODEL, time.sleep) as win:
        test = next(x.id for x in w.desk._wins.values() if x.test)
        epoch = win.frame()["face"]["epoch"]
        win._press = p = {"token": "tok", "page": "pg", "epoch": epoch, "left": 5, "answer": None, "effects": [], "named": win.named, "until": time.monotonic() + 30, "seen": None}
        w.desk.call(test, "del", {"f": "x"}, epoch, press="tok", page="pg")
        taken = appspec.ran(win, p["effects"])      # what `_play` does with the effects of a press
        assert win.state["n"] == 1
    assert inst.state["n"] == 0 and [e.text for e in taken] == ["rm x"]


# ---- `failed` hears why ------------------------------------------------------------------------------------------------------------------------------------------------
def test_a_failed_line_gives_the_reason_of_its_own_turn_not_a_status_the_turn_said_before_it(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, ok=False, said=[("status", "dropped 1 held action: they were not approved"), ("error", "rm: no such file: x")])
    click(w, wid)
    assert _until(lambda: inst.state["note"] == "rm: no such file: x") and inst.state["n"] == 0


def test_a_held_line_says_it_needs_approval_and_not_what_the_turn_said_before_it(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, held=True, said=[("status", "dropped 1 held action: they were not approved")])
    click(w, wid)
    assert _until(lambda: inst.state["note"] == "held: it needs :approve") and inst.state["n"] == 0


def test_a_visible_ask_before_the_line_that_finds_the_cockpit_busy_tells_the_line_failed_handler(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app({"set": {"note": "deleting"}}, {"ask": "hello"}, *RM_THEN))
    asked = line_of(w)
    real = w.ck.app_event

    def busy_for_the_ask(kind, *a, **k):
        if kind == "ask":
            raise Busy("a turn is on")
        return real(kind, *a, **k)
    w.ck.app_event = busy_for_the_ask
    click(w, wid)
    assert _until(lambda: inst.state["note"].startswith("busy")), inst.state      # not stuck on "deleting"
    assert asked == [] and inst.state["n"] == 0


def test_a_line_that_raises_tells_its_failed_handler_what_it_raised(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))

    def broken(*a, **k):
        raise ValueError("no such place")
    w.ck.app_event = broken
    click(w, wid)
    assert _until(lambda: "no such place" in inst.state["note"]) and inst.state["n"] == 0


# ---- the errors a window shows ---------------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("behind", [False, True])
def test_a_line_that_ran_leaves_the_error_that_came_while_it_ran(world, behind):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app({"run": "rm x"}, *([{"set": {"n": "=n + 1"}}] if behind else [])))
    line_of(w, each=lambda n: inst.refuse("request failed: no brain"))      # a request's failure or a read's refusal, while the line runs
    click(w, wid)
    assert _until(lambda: not w.ck.telemetry()["busy"]) and _until(lambda: inst.state["n"] == behind)
    time.sleep(0.1)
    assert inst.frame()["error"] == "request failed: no brain"


# ---- a held line that is approved ------------------------------------------------------------------------------------------------------------------------------------
def test_the_steps_behind_a_held_line_run_when_the_line_is_approved_and_ran_once(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, held=True)
    click(w, wid)
    assert _until(lambda: inst.state["note"] == "held: it needs :approve")
    held = w.ck._held      # the list the cockpit holds the line in
    sent = len(w.frames(wid))
    w.desk.approved([], ["rm x"])      # another list was approved (a line of the same text, held after this one was dropped): not this one
    time.sleep(0.2)
    assert inst.state["n"] == 0
    w.desk.approved(held, ["rm x"])
    assert _until(lambda: inst.state["note"] == "done") and inst.state["n"] == 1
    assert _until(lambda: w.frames(wid)[-1]["frame"]["blocks"][1]["text"] == "done") and len(w.frames(wid)) > sent      # the page is sent the frame after them (a moment after the state changes)
    w.desk.approved(held, ["rm x"])
    time.sleep(0.2)
    assert inst.state["n"] == 1


def test_a_line_held_earlier_in_a_turn_still_resumes_when_a_second_hold_joins_its_list_and_all_are_approved(world):  # noqa: F811
    from tmk.actions import Action
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, held=True)
    w.ck._held.append((Action("run", {"cmd": "rm x"}), Trust.WEB, None, _Origin(None, None, False, False, False)))      # (what the line's own hold leaves: the fake turn does not)
    click(w, wid)
    assert _until(lambda: inst.state["note"] == "held: it needs :approve")
    held = w.ck._held
    w.ck._hold([Action("run", {"cmd": "echo two > /home/two"})], Trust.WEB, "web")      # another hold of the same turn: it joins, it does not replace
    assert w.ck._held is held and len(held) == 2
    w.desk.approved(held, ["rm x", "echo two > /home/two"])
    assert _until(lambda: inst.state["note"] == "done") and inst.state["n"] == 1


def test_a_held_line_whose_list_the_cockpit_dropped_is_not_run_by_a_later_approval_of_the_same_text(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, held=True)
    click(w, wid)
    assert _until(lambda: inst.state["note"] == "held: it needs :approve")
    w.ck._held = []      # another line dropped what was held; a brain's `rm x` is held later, in a new list, and approved
    w.ck._held = later = [object()]
    w.desk.approved(later, ["rm x"])
    time.sleep(0.2)
    assert inst.state["n"] == 0


def test_a_line_that_ran_and_only_its_request_lines_are_held_fails_its_steps_with_a_clear_sentence_and_no_approval_runs_them(world):  # noqa: F811
    from tmk.actions import Action
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, held=True)
    w.ck._held = held = [(Action("run", {"cmd": "echo one > /home/one"}), Trust.WEB, None)]      # what `cat page > /sys/req` held: the line itself ran
    click(w, wid)
    assert _until(lambda: inst.state["note"].startswith("its requests wait for :approve"))
    w.desk.approved(held, ["echo one > /home/one", "rm x"])
    time.sleep(0.2)
    assert inst.state["n"] == 0


# ---- an app that changes while a line runs -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["reload", "forget nothing"])
def test_an_app_that_lives_on_through_a_change_hears_in_its_failed_handler_that_the_line_was_ended(world, how):  # noqa: F811
    w = world()
    defn = app(*RM_THEN)
    wid, inst = open_app(w, defn)
    hooks = {"reload": lambda n: (w.ui.put_app("a", {**defn, "title": "Lines 2"}, "user"), w.desk.sync()), "forget nothing": lambda n: forget(w, "no such text")}
    line_of(w, each=hooks[how])
    click(w, wid)
    assert _until(lambda: inst.state["note"].startswith("ended")), inst.state
    assert inst.state["n"] == 0


def test_an_app_whose_state_started_anew_hears_nothing_of_the_line_that_was_running(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    line_of(w, each=lambda n: forget(w, "note"))      # a `:forget` that finds its text in the state: it starts again from its definition
    click(w, wid)
    time.sleep(0.3)
    assert inst.state["note"] == "" and inst.state["n"] == 0


# ---- the reads of one click ---------------------------------------------------------------------------------------------------------------------------------------
def test_the_quiet_reads_behind_the_lines_of_one_click_share_one_budget(world):  # noqa: F811
    w = world()
    steps = [s for i in range(12) for s in ({"run": f"rm f{i}"}, {"run": "ls", "into": "x"}, {"run": "ls", "into": "y"}, {"run": "ls", "into": "z"})]      # 36 reads in 48 steps
    wid, _inst = open_app(w, app(*steps, state={"x": "", "y": "", "z": ""}))
    line_of(w)
    click(w, wid)
    assert _until(lambda: len(w.rt.apart_calls) >= D.READS_MAX)
    time.sleep(0.3)
    assert len(w.rt.apart_calls) == D.READS_MAX


# ---- whose act the lines are ---------------------------------------------------------------------------------------------------------------------------------------
def test_the_first_line_of_a_click_is_the_users_own_and_the_lines_behind_it_are_not(world):  # noqa: F811
    w = world()
    wid, _inst = open_app(w, app({"run": "rm a"}, {"set": {"note": "=str(n)"}}, {"ask": "why"}, {"run": "rm b"}))
    asked = line_of(w)
    click(w, wid)
    assert _until(lambda: [a[:2] for a in asked] == [("run", "rm a"), ("ask", "why"), ("run", "rm b")])
    assert [a[2] for a in asked] == [True, False, False]      # what a reply, a tick or a quiet read stored meanwhile is in the text of the later lines


def test_a_cancelled_line_tells_its_failed_handler_and_runs_nothing_behind_it(world):  # noqa: F811
    w = world()
    wid, inst = open_app(w, app(*RM_THEN))
    asked = line_of(w)
    real = w.ck.app_event

    def cancelled(*a, **k):
        return {**real(*a, **k), "cancelled": True}
    w.ck.app_event = cancelled
    click(w, wid)
    assert _until(lambda: asked) and _until(lambda: inst.state["note"] == "cancelled")
    assert inst.state["n"] == 0
