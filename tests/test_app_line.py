"""An app with a `line` (tmk/apps.py): the window's page-owned input bar runs what a person types as a line of the main prompt (`POST /api/desk_line`, `Desktop.line`) and the
output is appended to the app's own text state. The definition, the refusals of the route, what the line is (the same typed line: history once, the `via` of its event, the Terminal
log, the busy rules, brain questions and writes allowed), and where the output goes (the cap, the trust it earned, the epoch). The page is in tests/test_desk_line.py."""
# ruff: noqa: F811 - a fixture imported from another test file is named again as the argument that asks for it
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_cockpit import BUILD, FakeBrain, reply, run
from test_desktop import World, tiny, world  # noqa: F401 - the fixture
from test_webui import SSE, home, post  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import apps as A
from tmk import webui
from tmk.brains import BrainError
from tmk.cockpit import Cockpit, _Origin
from tmk.security import Trust
from tmk.uilayer import UILayerError

TERM = {"title": "Term", "state": {"out": "", "n": 0}, "line": {"into": "out", "hint": "type a line"},
        "face": "<pre id=o></pre><script>tmk.on(s=>{o.textContent=s.out})</script>"}


@pytest.fixture
def desk(world):
    """(make, stop): a WebUI over a real Cockpit and Desktop (no ticking thread) with the app `term` installed; `make(*brains)` builds it."""
    started = []

    def make(*brains, app=TERM):
        w = world(*brains)
        w.ui.put_app("term", app, "user")
        ui = webui.WebUI(w.ck, port=0)
        ui.grace, ui.heartbeat = 0.05, 0.2
        ui.start()
        started.append((w, ui))
        win = w.desk.open("term")
        return w, ui, win
    yield make
    for w, ui in started:
        w.ck.cancel()
        ui.stop()


def epoch(w, win):
    return w.win(win)["frame"]["face"]["epoch"]


def state(w, win):
    return w.win(win)["frame"]["face"]["state"]


def typed(w, ui, win, line, **kw):
    return post(ui, "desk_line", {"win": win, "epoch": epoch(w, win), "line": line, **kw})


def until(fn, what, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := fn():
            return got
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def turn_done(w, n=1):
    return lambda: len([e for e in w.ck.events() if e["type"] == "done"]) >= n


# ---- the definition ---------------------------------------------------------------------------------------------------------------------
def test_a_line_names_a_text_state_for_a_face_and_nothing_else():
    assert A.validate_app(TERM) and A.trial(TERM) == []
    assert A.validate_app({**TERM, "line": {"into": "out"}})      # the hint is optional
    bad = {"no face": ({"title": "T", "state": {"out": ""}, "view": [{"type": "text", "text": "x"}], "line": {"into": "out"}}, "needs a 'face'"),
           "no into": ({**TERM, "line": {"hint": "x"}}, "needs 'into'"),
           "not declared": ({**TERM, "line": {"into": "nope"}}, "state variable that holds text"),
           "not text": ({**TERM, "line": {"into": "n"}}, "state variable that holds text"),
           "extra key": ({**TERM, "line": {"into": "out", "run": "ls"}}, "unknown key 'run'"),
           "long hint": ({**TERM, "line": {"into": "out", "hint": "x" * 81}}, "'hint' must be one line"),
           "hint lines": ({**TERM, "line": {"into": "out", "hint": "a\nb"}}, "'hint' must be one line"),
           "not an object": ({**TERM, "line": "out"}, "must be an object")}
    for why, (defn, match) in bad.items():
        with pytest.raises(A.AppError, match=match):
            A.validate_app(defn)
        assert why


def test_an_app_with_a_line_is_a_host_data_app_it_cannot_ask_request_or_run_a_visible_line_of_its_own_accord():
    """What a typed line read lands in the state: it must never reach a brain, a fetch or a visible line by itself (rule 16, Host data)."""
    on = {"go": {"do": [{"ask": "summarize {out}", "into": "sent"}]}}
    cases = {"trigger and ask": {**TERM, "state": {"out": "", "sent": ""}, "on": on, "triggers": [{"when": "=out != sent", "on": "go"}]},
             "ask handler": {**TERM, "state": {"out": "", "sent": ""}, "on": on},
             "ask with reply": {**TERM, "state": {"out": "", "r": ""}, "hosts": ["example.com"], "on": {"go": {"do": [{"ask": "x {out}", "reply": "got"}]}, "got": {"args": ["t"], "do": []}}},
             "visible run": {**TERM, "on": {"go": {"do": [{"run": "echo {n}"}]}}}}
    for why, defn in cases.items():
        with pytest.raises(A.AppError, match="has a line cannot"):
            A.validate_app(defn)
        assert why
    assert A.validate_app({**TERM, "state": {"out": "", "got": ""}, "on": {"go": {"do": [{"run": "ls", "into": "got"}]}}})      # a quiet read is as for host data


def test_a_reload_from_a_line_app_to_one_that_can_request_starts_with_fresh_state():
    inst = A.Instance("t", TERM)
    inst.start({})
    inst.line_out("secret the person read\n", inst.epoch, Trust.KEYBOARD)
    asking = {"title": "T", "state": {"out": "", "n": 0}, "view": [{"type": "text", "text": "x"}], "on": {"go": {"do": [{"ask": "x", "into": "out"}]}}}
    assert inst.replace(asking) is True and inst.state["out"] == ""      # the readings did not move into an app that can ask
    inst = A.Instance("t", TERM)
    inst.start({})
    inst.line_out("kept\n", inst.epoch, Trust.KEYBOARD)
    assert inst.replace({**TERM, "title": "T2"}) is False and inst.state["out"] == "kept\n"      # line to line keeps it
    assert inst.replace({**TERM, "title": "T3", "state": {"out": "", "n": 0}, "line": {"into": "out"}}, keep=True) is False


def test_an_app_that_web_text_shaped_gets_no_line_it_would_need_a_face(world):
    w = world()
    w.ui.put_app("term", TERM, "user")
    with pytest.raises(UILayerError, match="web text shaped cannot have a face"):
        w.ui.put_app("webby", TERM, "brain:x", web=True)
    web = A.Instance("webby", TERM, trust=Trust.WEB)      # and an instance of an entry that web text shaped refuses one anyway (a second lock on the same door)
    with pytest.raises(A.AppError, match="web text shaped cannot run a line"):
        web.line(web.epoch)


def test_the_frame_tells_the_page_the_hint_and_a_terminal_gets_the_needs_the_desktop_line(world):
    w = world()
    w.ui.put_app("term", TERM, "user")
    frame = w.win(w.desk.open("term"))["frame"]
    assert frame["line"] == {"hint": "type a line"} and [b["text"] for b in frame["blocks"]] == [A.NEEDS_DESKTOP]      # (the variable it goes into is not the page's business)
    w.ui.put_app("plain", {"title": "Plain", "face": "<p>x"}, "user")
    assert "line" not in w.win(w.desk.open("plain"))["frame"]


# ---- the route's refusals -----------------------------------------------------------------------------------------------------------
def test_the_route_refuses_a_wrong_window_an_app_without_a_line_an_old_epoch_and_a_bad_body(desk):
    w, ui, win = desk()
    w.ui.put_app("plain", {"title": "Plain", "state": {"out": ""}, "face": "<p>x"}, "user")
    plain = w.desk.open("plain")
    w.ui.put_app("blocks", tiny("Blocks"), "user")
    blocks = w.desk.open("blocks")
    e = epoch(w, win)
    for body, why in (({"win": "w99", "epoch": 1, "line": "ls"}, "not open"), ({"win": plain, "epoch": epoch(w, plain), "line": "ls"}, "no input line"),
                      ({"win": blocks, "epoch": 1, "line": "ls"}, "not an app with a face"), ({"win": win, "epoch": e - 1, "line": "ls"}, "out of date"),
                      ({"win": win, "epoch": e + 1, "line": "ls"}, "out of date"), ({"win": win, "line": "ls"}, "epoch must be"), ({"win": win, "epoch": True, "line": "ls"}, "epoch must be"),
                      ({"win": "x", "epoch": e, "line": "ls"}, "window id"), ({"win": win, "epoch": e}, "Type something"), ({"win": win, "epoch": e, "line": "  "}, "Type something"),
                      ({"win": win, "epoch": e, "line": 5}, "Type something"), ({"win": win, "epoch": e, "line": "x" * 200_001}, "at most")):
        st, _, d = post(ui, "desk_line", body)
        assert st == 400 and why in d["error"], (body, st, d)
    assert post(ui, "desk_line", {"win": win, "epoch": e, "line": "ls"}, token=False)[0] == 401
    assert post(ui, "desk_line", {"win": win, "epoch": e, "line": "ls"}, token="wrong")[0] == 401
    assert w.rt.calls == [] and state(w, win)["out"] == "" and w.ck.history == []      # none of them ran, wrote or left a trace


def test_a_cockpit_without_a_desktop_has_no_line_route():
    from test_webui import FakeCockpit
    ui = webui.WebUI(FakeCockpit(), port=0).start()
    try:
        assert post(ui, "desk_line", {"win": "w1", "epoch": 1, "line": "ls"})[0] == 404
    finally:
        ui.stop()


# ---- a typed line --------------------------------------------------------------------------------------------------------------------
def test_a_line_runs_as_a_typed_line_and_its_output_is_in_the_app_and_in_the_terminal_log_and_recorded_once(desk):
    w, ui, win = desk()
    st, _, d = typed(w, ui, win, "ls")
    assert st == 202 and d == {"started": True}
    until(lambda: "ran ls" in state(w, win)["out"], "the output in the app")
    assert state(w, win)["out"] == "$ ls\nran ls\n\n"      # the line, then what the Terminal shows of it
    assert w.rt.calls == ["ls"] and w.ck.history == ["ls"]      # one run, one entry of history
    events = w.ck.events()
    inputs = [e for e in events if e["type"] == "input"]
    assert [(e["text"], e.get("via"), e["low"]) for e in inputs] == [("ls", "term", int(Trust.KEYBOARD))]      # the log's line says which window it came from; the trust is a typed line's
    assert [e["text"] for e in events if e["type"] == "output"] == ["ran ls\n"] and "app" not in inputs[0]      # (and it is no mini-app's words)
    assert [r for r in w.ck._recent if r[0] == "user"] == [("user", "ls", Trust.KEYBOARD)]
    typed(w, ui, win, "pwd")
    until(lambda: "ran pwd" in state(w, win)["out"], "the second line")
    assert state(w, win)["out"] == "$ ls\nran ls\n\n$ pwd\nran pwd\n\n" and w.ck.history == ["ls", "pwd"]


def test_the_main_prompt_and_the_bar_run_the_same_line_the_same_way(desk):
    w, ui, win = desk()
    assert w.ck.submit("pwd")["ok"]
    mine = [e for e in w.ck.events() if e["type"] == "input"]
    typed(w, ui, win, "ls")
    until(turn_done(w, 2), "the second turn")
    inputs = [e for e in w.ck.events() if e["type"] == "input"]
    assert [e["low"] for e in inputs] == [e["low"] for e in mine] * 2 and inputs[0].get("via") is None and inputs[1]["via"] == "term"
    assert [e["type"] for e in w.ck.events() if e["turn"] == inputs[1]["turn"]] == [e["type"] for e in w.ck.events() if e["turn"] == inputs[0]["turn"]]
    assert state(w, win)["out"] == "$ ls\nran ls\n\n"      # (what the main prompt ran is not the app's)


def test_a_line_that_writes_a_meta_line_and_an_unknown_command_all_run_as_a_typed_line_does(desk):
    w, ui, win = desk()
    assert "an app's line only reads" in w.ck.peek("echo hi > out.txt", Trust.LOCAL).problem      # what an app's own quiet read may not do ...
    typed(w, ui, win, "echo hi > out.txt")
    until(lambda: w.rt.calls == ["echo hi > out.txt"], "the writing line ran")      # (the line reaches out before it runs)
    assert "$ echo hi > out.txt" in state(w, win)["out"]      # ... a person's line may
    typed(w, ui, win, "nosuchcmd")
    until(lambda: "no brain is configured" in state(w, win)["out"], "the unknown command's answer: no brain here")
    typed(w, ui, win, ":pins")
    until(lambda: state(w, win)["out"].count("$ ") == 3, "the meta line")
    assert w.ck.history[:3] == ["echo hi > out.txt", "nosuchcmd", ":pins"] and len(w.ck.history) == 3


def test_a_line_that_is_not_a_command_asks_a_brain_and_its_words_are_the_models_trust_at_most(desk):
    brain = FakeBrain("b", [reply(say="two files")])
    w, ui, win = desk(brain)
    typed(w, ui, win, "?tell me about it")
    until(lambda: "b: two files" in state(w, win)["out"], "the brain's words in the app")
    out = state(w, win)["out"]
    assert out == "$ ?tell me about it\nb: two files\n" and len(brain.calls) == 1
    assert w.ck.history == ["?tell me about it"] and w.desk.apps()      # one entry
    assert next(x for x in w.desk._wins.values() if x.name == "term").inst.trust <= Trust.MODEL      # a brain's words are no more than its own


class Slow(FakeBrain):
    """A brain that answers once `go` is set (and each answer after it at once): a turn that asks it waits, and ends without a Stop."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.go = threading.Event()

    def ask(self, system, prompt, attachments=(), cancel=None):
        self.asked.set()
        assert self.go.wait(5), "the test never let the brain answer"
        return super().ask(system, prompt, attachments, cancel)


def test_busy_rules_are_the_main_prompts_a_line_beside_a_waiting_turn_only_when_it_may_and_one_that_may_not_waits(desk):
    brain = FakeBrain("b", ["BLOCK", reply(say="late")])
    w, ui, win = desk(brain)
    t = threading.Thread(target=w.ck.submit, args=("think about it",), daemon=True)
    t.start()
    assert brain.asked.wait(5)
    until(lambda: w.ck._parked is not None, "the turn to wait for the brain")
    assert typed(w, ui, win, "pwd")[0] == 202      # a look beside it goes
    until(lambda: "ran pwd" in state(w, win)["out"], "the line beside")
    st = typed(w, ui, win, "hello again")[0]      # needs the brain too: it waits behind the waiting turn on its own request thread, as in the main prompt
    assert st == 202
    until(lambda: len(w.ck._lines) == 1, "the line to wait")
    assert w.ck.history == ["think about it", "pwd"] and "hello again" not in state(w, win)["out"]      # nothing of it yet: the app hears of a line when it ran
    w.ck.cancel()      # Stop drops it, and the app is told what the line was
    t.join(5)
    until(lambda: "$ hello again" in state(w, win)["out"] and not w.ck._lines, "the dropped line to end")
    assert w.ck.history == ["think about it", "pwd"]


def test_a_line_typed_in_the_bar_while_a_turn_waits_shows_its_output_in_the_app_when_it_runs(desk):
    """It runs on its own request thread, which holds its subscription: the words of the turn it was is in the app's variable, not lost."""
    brain = Slow("b", [reply(say="first"), reply(say="second")])
    w, ui, win = desk(brain)
    t = threading.Thread(target=w.ck.submit, args=("think about it",), daemon=True)
    t.start()
    assert brain.asked.wait(5)
    until(lambda: w.ck._parked is not None, "the turn to wait for the brain")
    assert typed(w, ui, win, "hello again")[0] == 202
    until(lambda: len(w.ck._lines) == 1, "the line to wait")
    assert state(w, win)["out"] == "" and w.ck.history == ["think about it"]
    brain.go.set()
    t.join(5)
    until(lambda: "b: second" in state(w, win)["out"], "the output of the line that waited")
    out = state(w, win)["out"]
    assert "$ hello again\n" in out and out.endswith("b: second\n") and "first" not in out and w.ck.history == ["think about it", "hello again"]
    assert not w.ck._lines and not w.ck._running


def test_events_of_other_threads_while_the_turn_waits_for_a_brain_do_not_land_in_the_app(desk):
    brain = FakeBrain("b", ["BLOCK"])
    w, ui, win = desk(brain)
    typed(w, ui, win, "?tell me")
    assert brain.asked.wait(5)
    until(lambda: w.ck._parked is not None, "the turn to wait for the brain")
    stray = threading.Thread(target=lambda: w.ck._emit("output", text="stray from elsewhere\n"))
    stray.start()
    stray.join(5)
    assert any(e.get("text") == "stray from elsewhere\n" and e["turn"] == w.ck._parked["_turn"] for e in w.ck.events())      # it did get the waiting turn's number
    w.ck.cancel()
    until(turn_done(w), "the turn to end")
    until(lambda: state(w, win)["out"].startswith("$ ?tell me"), "the line in the app")
    assert "stray" not in state(w, win)["out"]


def test_the_line_decides_no_question_it_says_it_shows_none(desk):
    w, ui, win = desk()
    w.ck._qid = 7      # a question that waits in the Terminal
    typed(w, ui, win, ":no")
    until(lambda: "that answer was not sent" in state(w, win)["out"], "the refusal in the app")
    assert w.ck._qid == 7


# ---- where the output goes --------------------------------------------------------------------------------------------------------
def watch_trust(w, inst):
    """The window's trust when the turn's `done` is told: its subscribers run in the turn's own thread, after the window's, and before the turn returns (no race with the turn's end)."""
    seen = []
    w.ck.subscribe(lambda ev: seen.append(inst.trust) if ev["type"] == "done" else None)
    return seen


def test_the_output_lowers_the_window_by_what_the_line_read_and_carries_it(desk):
    w, ui, win = desk()
    inst = next(x for x in w.desk._wins.values() if x.name == "term").inst
    typed(w, ui, win, "ls")
    until(turn_done(w), "a plain line")
    until(lambda: not w.ck._running, "the end of the turn")
    assert "ran ls" in state(w, win)["out"] and inst.trust == Trust.LOCAL and w.win(win)["trust"] == ""      # nothing it read was lowered
    w.ck.gate.labels.mark("/page.txt", Trust.WEB)
    seen = watch_trust(w, inst)
    typed(w, ui, win, "wc /page.txt")
    until(turn_done(w, 2), "a line that read a page")
    until(lambda: not w.ck._running, "the end of the turn")
    assert seen == [Trust.WEB] and [e["turn_low"] for e in w.ck.events() if e["type"] == "output"][-1] == Trust.WEB      # lowered with its output, before the turn ended
    assert inst.trust == Trust.WEB and w.win(win)["trust"] == "web"      # the window is as little trusted as what it was filled with
    typed(w, ui, win, "ls")
    until(lambda: state(w, win)["out"].count("$ ls") == 2 and state(w, win)["out"].endswith("ran ls\n\n"), "a plain line after it")
    assert inst.trust == Trust.WEB      # and it stays so while the state is the same


def test_a_brains_turn_that_read_a_page_lowers_the_window_while_it_waits_for_the_next_answer(desk):
    brain = FakeBrain("b", [more(run("cat /page.txt")), "BLOCK"])
    w, ui, win = desk(brain)
    inst = next(x for x in w.desk._wins.values() if x.name == "term").inst
    w.ck.gate.labels.mark("/page.txt", Trust.WEB)
    typed(w, ui, win, "?read the page")
    until(lambda: len(brain.calls) == 2 and w.ck._parked is not None, "the turn to wait for the brain with the page read")
    assert "ran cat /page.txt" in state(w, win)["out"] and inst.trust == Trust.WEB and w.win(win)["trust"] == "web"      # the turn is not over, the window is lowered
    w.ck.cancel()
    until(turn_done(w), "the turn to end")


def test_a_brains_words_after_a_page_were_read_are_the_pages_trust_when_they_come(desk):
    brain = FakeBrain("b", [more(run("cat /page.txt")), reply(say="it is a page")])
    w, ui, win = desk(brain)
    inst = next(x for x in w.desk._wins.values() if x.name == "term").inst
    w.ck.gate.labels.mark("/page.txt", Trust.WEB)
    seen = watch_trust(w, inst)
    typed(w, ui, win, "?read the page")
    until(turn_done(w), "the turn to end")
    assert seen == [Trust.WEB] and "b: it is a page" in state(w, win)["out"]
    assert [e["turn_low"] for e in w.ck.events() if e["type"] == "say"] == [Trust.WEB]      # the say itself says so, as the Terminal counts it


# ---- what belongs to the terminal and what to the window ------------------------------------------------------------------------------
def test_notes_the_terminal_makes_while_a_bar_turn_waits_for_a_brain_are_the_terminals_not_the_windows(desk):
    brain = FakeBrain("b", ["BLOCK"])
    w, ui, win = desk(brain)
    typed(w, ui, win, "?think")
    assert brain.asked.wait(5)
    until(lambda: w.ck._parked is not None, "the turn to wait for the brain")
    t = threading.Thread(target=w.ck.submit, args=("?from main",), daemon=True)
    t.start()
    until(lambda: len(w.ck._lines) == 1, "the line of the main terminal to wait")
    w.ck.cancel()      # Stop drops it: another note
    t.join(5)
    until(turn_done(w), "the turn to end")
    until(lambda: not w.ck._running, "the end of the turn")
    notes = [e for e in w.ck.events() if e["type"] == "status" and not e.get("working") and ("waiting: ?from main" in e["text"] or "dropped 1 waiting line" in e["text"])]
    assert len(notes) == 2 and all(not e.get("via") and not Cockpit.in_window(e) for e in notes)      # the terminal shows both
    assert "waiting:" not in state(w, win)["out"] and "dropped" not in state(w, win)["out"]


def test_the_list_a_terminal_turn_held_is_dropped_there_when_a_bar_line_comes(desk):
    w, ui, win = desk()
    w.ck._held = [({"kind": "run", "cmd": "rm x"}, Trust.KEYBOARD, None, _Origin(None, None, False, False, False))]
    typed(w, ui, win, "ls")
    until(turn_done(w), "the turn")
    until(lambda: "ran ls" in state(w, win)["out"] and not w.ck._running, "the line in the app")
    dropped = [e for e in w.ck.events() if e["type"] == "status" and "dropped 1 held action" in e["text"]]
    assert len(dropped) == 1 and not dropped[0].get("via") and not w.ck._held
    assert "dropped" not in state(w, win)["out"]      # the window knows nothing of that list


def test_a_bar_turn_that_did_not_finish_cleanly_says_so_in_the_window_and_not_in_the_terminal(desk):
    brain = FakeBrain("b", [BrainError("the answer is not JSON")])
    w, ui, win = desk(brain)
    typed(w, ui, win, "?break")
    until(turn_done(w), "the turn to end")
    until(lambda: "did not finish cleanly" in state(w, win)["out"], "the window to say it")
    done = next(e for e in w.ck.events() if e["type"] == "done")
    assert done["ok"] is False and done["via"] == "term" and Cockpit.for_terminal(done)["ok"] is None      # the terminal's frontends do not report it as a failure
    assert Cockpit.for_terminal({**done, "via": None})["ok"] is False and Cockpit.for_terminal({**done, "cancelled": True})["ok"] is None
    out = state(w, win)["out"]
    assert out.rstrip("\n").endswith(".") and "the turn did not finish cleanly: " in out


def test_the_oldest_text_goes_past_the_cap_and_a_state_that_would_not_fit_loses_its_oldest_half():
    inst = A.Instance("term", TERM)
    assert inst.line_out("a" * 10_000, inst.epoch, Trust.KEYBOARD) and inst.line_out("b" * 10_000, inst.epoch, Trust.KEYBOARD)
    out = inst.state["out"]
    assert len(out) == A.LINE_MAX and out == "a" * 6000 + "b" * 10_000      # the oldest were dropped
    wide = A.Instance("term", TERM)
    for _ in range(4):
        assert wide.line_out("€" * 5000 + "\n", wide.epoch, Trust.KEYBOARD)      # six bytes a character as JSON: the state's 64 KB cut it down
    assert 0 < len(wide.state["out"]) < A.LINE_MAX and len(__import__("json").dumps(wide.state)) <= A.STATE_MAX
    assert A.Instance("term", TERM).line_out("a\x00b\x1b[31m", 1, Trust.KEYBOARD) is False      # not this instance's epoch
    clean = A.Instance("term", TERM)
    clean.line_out("a\x00b\x1b[31mc\n\td", clean.epoch, Trust.KEYBOARD)
    assert clean.state["out"] == "ab[31mc\n\td"      # control characters out, line ends and tabs kept


def test_an_app_that_was_reset_while_its_line_ran_gets_nothing_the_log_still_has_it(desk):
    w, ui, win = desk()
    inst = next(x for x in w.desk._wins.values() if x.name == "term").inst
    w.rt.on_run = lambda cmd: inst.reset()      # the app is started anew (as `:forget` would) while the line runs
    typed(w, ui, win, "ls")
    until(turn_done(w), "the turn")
    until(lambda: not w.ck._running, "the end of the turn")
    time.sleep(0.1)
    assert [e["text"] for e in w.ck.events() if e["type"] == "output"] == ["ran ls\n"] and inst.state["out"] == ""
    assert inst.trust == Trust.LOCAL      # (it took nothing, and was not lowered by it: the entry's own)


def test_the_page_can_ask_the_hint_and_never_the_variable_and_a_change_of_the_definition_changes_the_route(desk):
    w, ui, win = desk()
    assert "into" not in str(w.win(win)["frame"]["line"])
    w.ui.put_app("term", {k: v for k, v in TERM.items() if k != "line"}, "user")      # the app lost its line: the window the page drew refuses the old one
    until(lambda: "line" not in w.win(win)["frame"], "the new definition")
    assert post(ui, "desk_line", {"win": win, "epoch": epoch(w, win), "line": "ls"})[0] == 400 and w.rt.calls == []


# ---- a turn of the bar belongs to the window (roadmap 3g, part 1) -------------------------------------------------------------------------
MADE = {"title": "Mk", "state": {"x": 0}, "view": [{"type": "text", "text": "hi"}]}


def more(*actions, say=""):
    return json.dumps({"say": say, "actions": list(actions), "more": True})


def terminal(ui):
    """What the main terminal's page is told: the event stream from the start, up to its `ready` (every shown event goes through `_sse`, the replay and the live ones)."""
    sse, got = SSE(ui), []
    try:
        while (m := sse.next()) and m[0] != "ready":
            if m[0] == "message":
                got.append(m[2])
    finally:
        sse.close()
    return got


def test_every_round_result_and_error_of_a_turn_from_the_bar_lands_in_the_window_and_none_prints_in_the_terminal(desk):
    brain = FakeBrain("b", [more({"kind": "app", "name": "mk", "def": MADE}, say="first"), more(BUILD, say="second"),
                            more({"kind": "use", "name": "mk", "do": ["[Look] | ~ /f"]}, say="third"),
                            more({"kind": "run", "cmd": "cat /nonexist"}, say="fourth"), BrainError("boom")])
    w, ui, win = desk(brain)
    typed(w, ui, win, "?make things")
    until(turn_done(w), "the turn")
    until(lambda: "boom" in state(w, win)["out"], "the last round's error in the app")
    out = state(w, win)["out"]
    for part in ("$ ?make things", "b: first", "app mk made", "b: second", "built roll", "b: third", "use mk:", "b: fourth", "ran cat /nonexist", "boom"):
        assert part in out, part
    mine = [e for e in terminal(ui) if e.get("via")]
    assert mine and all(e["type"] in ("input", "done") or e.get("working") for e in mine)      # the brackets of the turn and its "working" notes: no word of it
    assert not [e for e in terminal(ui) if e["type"] in ("say", "output", "error")]
    assert len(brain.calls) == 5 and w.ck.history == ["?make things"]


def test_a_turn_typed_in_the_main_terminal_prints_there_and_not_in_the_window(desk):
    w, ui, win = desk(FakeBrain("b", [more({"kind": "run", "cmd": "ls"}, say="one"), reply(say="two")]))
    assert w.ck.submit("?from the terminal")["ok"]
    shown = terminal(ui)
    assert [e["text"] for e in shown if e["type"] == "say"] == ["one", "two"] and [e for e in shown if e["type"] == "output"]
    assert state(w, win)["out"] == "" and not [e for e in w.ck.events() if e.get("via")]


def test_a_line_typed_in_the_terminal_beside_the_turn_of_the_bar_neither_steals_nor_mixes_its_output(desk):
    brain = Slow("b", [more({"kind": "run", "cmd": "ls"}, say="first"), reply(say="second")])
    w, ui, win = desk(brain)
    typed(w, ui, win, "?think")
    assert brain.asked.wait(5)
    until(lambda: w.ck._parked is not None, "the turn to wait for the brain")
    assert w.ck.submit("pwd")["ok"]      # a look beside it, typed in the main terminal
    brain.go.set()
    until(turn_done(w, 2), "both turns")
    until(lambda: "b: second" in state(w, win)["out"], "the bar's turn in the window")
    out = state(w, win)["out"]
    assert "ran pwd" not in out and out.count("b: first") == 1 and "ran ls" in out and "b: second" in out
    shown = terminal(ui)
    assert [e["text"] for e in shown if e["type"] == "output"] == ["ran pwd\n"] and not [e for e in shown if e["type"] == "say"]


def test_what_the_terminal_must_show_stays_there_a_question_a_held_list_and_the_brackets_of_the_turn():
    shown = lambda **ev: not Cockpit.in_window(ev)
    assert shown(type="ask", q=3, via="term") and shown(type="output", q=3, text="held", via="term") and shown(type="input", via="term") and shown(type="done", via="term")
    assert shown(type="status", working=True, via="term") and shown(type="ui", via="term")
    assert not shown(type="say", via="term") and not shown(type="error", via="term") and not shown(type="output", via="term") and not shown(type="status", via="term")
    assert shown(type="say") and shown(type="error") and shown(type="output") and shown(type="status")      # a turn of the terminal
