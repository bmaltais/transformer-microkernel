"""#68: what the desktop does with an app's requests (tmk/desktop.py): the open triggers, the timers, replacing, the replies and failures that come back, `:requests stop`,
the marks of a window that has requests out. The brain service is a fake that records what it was given and delivers what the test says, also after a cancel (the worst
case a late worker can make); the real service with fake brains is in tests/test_app_ask_into.py, the service alone in tests/test_brainservice.py."""
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply, texts
from test_desktop import World
from test_net_question import app_world

from tmk import desktop as D
from tmk.brainservice import UNATTENDED_PER_CLIENT, Reply
from tmk.security import Trust

WEATHER = Path(__file__).resolve().parent.parent / "examples" / "apps" / "weather"
HOSTS = ("geocoding-api.open-meteo.com", "api.open-meteo.com")
GEO = '{"results":[{"latitude":48.85,"longitude":2.35}]}'
FORECAST = '{"current":{"temperature_2m":21,"relative_humidity_2m":40,"weather_code":0,"wind_speed_10m":5},"daily":{"time":["2026-12-15"],"weather_code":[0],"temperature_2m_max":[22],"temperature_2m_min":[9]}}'


class Sent:
    """One request the fake service was given."""

    def __init__(self, request, done, service):
        self.request, self.done, self.service, self.cancelled, self.finished = request, done, service, False, False

    def cancel(self):
        self.cancelled = True
        self.service.changed()

    def reply(self, text="ok", trust=Trust.MODEL):
        self.finished = True
        self.service.changed()
        self.done(Reply(text, "", trust))

    def fail(self, why="no brain", trust=Trust.MODEL):
        self.finished = True
        self.service.changed()
        self.done(Reply(None, why, trust))


class FakeService:
    def __init__(self):
        self.sent, self.on_change = [], None

    def submit(self, request, done):
        sent = Sent(request, done, self)
        self.sent.append(sent)
        self.changed()
        return sent

    def active(self):
        out = {}
        for s in self.sent:
            if not (s.cancelled or s.finished):
                out[s.request.client] = out.get(s.request.client, 0) + 1
        return out

    def changed(self):
        if self.on_change:
            self.on_change()

    def stop(self, client=None, why="stopped by the user"):
        hit = [s for s in self.sent if not (s.cancelled or s.finished) and client in (None, s.request.client)]
        for s in hit:
            s.cancel()
        return len(hit)

    def texts(self):
        return [s.request.text for s in self.sent]

    def forget(self):
        self.stop()

    def close(self, wait=0):
        pass


def app(on=None, **kw):
    """An app with a request in `go` (into `got`), two with replies in `both`, a reply handler that logs and a failure handler that notes."""
    base = {"go": {"do": [{"ask": "q {n}", "into": "got"}]},
            "both": {"do": [{"ask": "a", "reply": {"on": "back", "with": ["a"]}, "failed": {"on": "oops"}}, {"ask": "b", "reply": {"on": "back", "with": ["b"]}}]},
            "back": {"args": ["text", "tag"], "do": [{"set": {"log": "=push(log, [tag, text], 20)"}}]},
            "oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}}
    return {"title": "T", "state": {"n": 0, "got": "", "note": "", "log": []}, "on": {**base, **(on or {})},
            "view": [{"type": "display", "text": "=got"}, {"type": "text", "text": "=note"},
                     {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}, {"label": "Both", "on_click": {"on": "both"}}]}], **kw}


def opening(**kw):
    return app(triggers=[{"at": "open", "on": "go"}], **kw)


def every(text="5m", **kw):
    return app(triggers=[{"every": text, "on": "go"}], **kw)


@pytest.fixture
def world(tmp_path):
    made = []

    def make(**kw):
        w = World(kw.pop("root", tmp_path), (FakeBrain("b", []),), **kw)
        w.svc = w.ck.brain_service = FakeService()      # (the real one was made with the cockpit and stays unused)
        w.svc.on_change = w.desk._busy_changed
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def wait_for(cond, seconds=5):
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.01)
    return cond()


def state(w, wid, name):
    return w.desk._wins[wid].inst.state[name]


# ---- the open triggers ------------------------------------------------------------------------------------------------------------------
def test_the_open_trigger_makes_its_request_when_the_window_opens_and_nobody_clicked(world):
    w = world()
    w.ui.put_app("a", opening(), "user")
    w.desk.open("a")
    assert w.svc.texts() == ["q 0"] and not w.svc.sent[0].request.attended and w.svc.sent[0].request.client == "a"
    w.desk.open("a")      # asked for again: it is open already
    assert len(w.svc.sent) == 1


def test_a_reload_that_starts_the_state_anew_fires_the_open_triggers_and_one_that_keeps_it_does_not(world):
    w = world()
    w.ui.put_app("a", {"title": "T", "data": {"inf": "host.info"}, "view": [{"type": "text", "text": "x"}]}, "user")      # an app that binds host data cannot ask: no trigger yet
    wid = w.desk.open("a")
    assert w.svc.sent == []
    w.ui.put_app("a", opening(title="T2"), "user")      # the host binding goes: the state starts anew
    w.desk.sync()
    assert w.svc.texts() == ["q 0"]
    w.svc.sent.clear()
    w.ui.put_app("a", opening(title="T3"), "user")      # the state is kept
    w.desk.sync()
    assert w.svc.sent == [] and w.desk._wins[wid].inst.defn["title"] == "T3"


def test_forget_starts_the_state_anew_and_fires_the_open_triggers_once(world):
    w = world()
    w.ui.put_app("a", opening(), "user")
    wid = w.desk.open("a")
    w.svc.sent[0].reply("secret plum")
    assert state(w, wid, "got") == "secret plum"
    w.desk.scrub(lambda v: "plum" in str(v))
    assert state(w, wid, "got") == "" and w.svc.texts() == ["q 0", "q 0"]
    w.desk.scrub(lambda v: False)      # nothing held it: the state is as it was and nothing starts again
    assert len(w.svc.sent) == 2


def test_a_retry_of_start_does_not_fire_the_open_triggers_again(world):
    w = world()
    w.ui.put_app("a", opening(on={"start": {"do": [{"run": "wc /f", "into": "note"}]}}), "user")
    w.rt.apart_hold = threading.Event()
    w.ck._turn_lock.acquire()      # a turn is on: the first quiet read is skipped
    try:
        wid = w.desk.open("a")
    finally:
        w.ck._turn_lock.release()
    assert len(w.svc.sent) == 1
    assert w.desk._wins[wid].redo is not None
    w.rt.apart_hold.set()
    w.tick(1.0)
    w.tick(5.0)
    assert len(w.svc.sent) == 1


def test_the_open_triggers_run_again_when_the_user_allows_the_hosts_the_app_asked_for(tmp_path):
    w = app_world(tmp_path)
    w.svc = w.ck.brain_service = FakeService()
    w.svc.on_change = w.desk._busy_changed
    assert w.ck.submit(f":app {WEATHER}")["ok"]
    assert len(w.svc.sent) == 1 and w.svc.sent[0].request.hosts == HOSTS and w.ck._net_q.app == "weather"      # the first run could not fetch
    w.svc.sent[0].fail("fetch refused: geocoding-api.open-meteo.com is not allowed")
    assert w.ck.submit("always")["ok"]
    assert wait_for(lambda: len(w.svc.sent) == 2) and w.svc.sent[1].request.text == w.svc.sent[0].request.text
    w.ck.submit(f":app {WEATHER}")
    assert w.ck._net_q is None and len(w.svc.sent) == 2      # all allowed: no question, and no run (the window is open and nothing changed)
    w.ck.close()


def test_a_no_to_the_hosts_runs_nothing_again(tmp_path):
    w = app_world(tmp_path)
    w.svc = w.ck.brain_service = FakeService()
    w.svc.on_change = w.desk._busy_changed
    w.ck.submit(f":app {WEATHER}")
    assert w.ck.submit("no")["ok"]
    time.sleep(0.05)
    assert len(w.svc.sent) == 1
    w.ck.close()


# ---- the timers ----------------------------------------------------------------------------------------------------------------------
def test_a_timer_fires_one_interval_after_the_window_opened_and_then_every_interval(world):
    w = world()
    w.ui.put_app("a", every("5m"), "user")
    w.desk.open("a")
    w.tick(299)
    assert w.svc.sent == []
    w.tick(2)
    assert len(w.svc.sent) == 1 and not w.svc.sent[0].request.attended
    w.svc.sent[0].reply("x")
    w.tick(298)      # (the next one is due an interval after the last was due, not after it was made)
    assert len(w.svc.sent) == 1
    w.tick(2)
    assert len(w.svc.sent) == 2
    assert w.tick(0.0) is not None and w.tick(0.0) <= 300


def test_a_late_timer_fires_once_and_the_ones_it_missed_are_skipped(world):
    w = world()
    w.ui.put_app("a", every("5m"), "user")
    wid = w.desk.open("a")
    w.tick(3000)      # ten intervals went by (nobody was looking)
    assert len(w.svc.sent) == 1
    w.svc.sent[0].reply("x")
    w.tick(100)
    assert len(w.svc.sent) == 1
    w.tick(250)
    assert len(w.svc.sent) == 2 and wid in w.desk._wins


def test_a_window_whose_only_clock_is_a_timer_is_not_ticked_and_still_wakes_the_thread(world):
    w = world()
    w.ui.put_app("a", every("5m", on={"tick": {"do": [{"set": {"n": "=n + 1"}}]}}), "user")      # no `tick` key: the handler runs at start only
    wid = w.desk.open("a")
    assert state(w, wid, "n") == 1
    wait = w.tick(0.5)
    assert 0 < wait <= D.POLL
    for _ in range(4):
        w.tick(100)
    assert state(w, wid, "n") == 1 and len(w.svc.sent) == 1


def test_a_closed_window_has_no_timer_and_a_changed_definition_starts_its_timers_again(world):
    w = world()
    w.ui.put_app("a", every("5m"), "user")
    wid = w.desk.open("a")
    w.tick(200)
    w.ui.put_app("a", every("10m", title="T2"), "user")      # changed: the first firing is one interval after the change
    w.desk.sync()
    w.tick(350)      # the old timer would have fired
    assert w.svc.sent == []
    w.tick(300)
    assert len(w.svc.sent) == 1
    w.desk.close(wid)
    w.tick(5000)
    assert len(w.svc.sent) == 1


def test_nothing_runs_while_no_frontend_is_subscribed_and_a_late_timer_fires_once_when_one_comes_back(world):
    w = world()
    w.ui.put_app("a", every("5m"), "user")
    w.desk.open("a")
    w.desk._subs.clear()
    assert w.tick(1000) is None and w.svc.sent == []
    w.desk.subscribe(w.got.append)
    w.tick(1)
    assert len(w.svc.sent) == 1


# ---- requests of several apps at once ---------------------------------------------------------------------------------------------------
def test_requests_of_two_apps_are_made_at_once_while_the_users_turn_runs_and_each_answer_reaches_its_own_window(world):
    brain = FakeBrain("b", ["BLOCK"])
    w = world()
    w.ck.router.brains = [brain]
    w.ui.put_app("a", app(), "user")
    w.ui.put_app("b", app(), "user")
    wa, wb = w.desk.open("a"), w.desk.open("b")
    typed = threading.Thread(target=lambda: w.ck.submit("a long question"))
    typed.start()
    assert brain.asked.wait(5)
    w.press(wa, "Both")
    w.press(wb, "Both")
    w.press(wa, "Go")
    assert wait_for(lambda: len(w.svc.sent) == 5)      # none of them waited for the turn, nor for another
    assert w.svc.active() == {"a": 3, "b": 2} and w.ck._running
    by = {(s.request.client, s.request.text): s for s in w.svc.sent}
    by["b", "b"].reply("B-b")
    by["a", "a"].reply("A-a")
    by["a", "q 0"].reply("Q")
    by["b", "a"].reply("B-a")
    by["a", "b"].reply("A-b")
    assert wait_for(lambda: state(w, wa, "got") == "Q" and len(state(w, wb, "log")) == 2 and len(state(w, wa, "log")) == 2)
    assert sorted(state(w, wa, "log")) == [["a", "A-a"], ["b", "A-b"]] and sorted(state(w, wb, "log")) == [["a", "B-a"], ["b", "B-b"]]
    assert w.ck.cancel()
    typed.join(10)


def test_the_request_of_a_click_does_not_wait_for_the_visible_turn_of_the_same_click(world):
    w = world()
    w.ui.put_app("a", app(on={"go": {"do": [{"ask": "q {n}", "into": "got"}, {"run": "echo hi"}, {"ask": "visible"}]}}), "user")
    wid = w.desk.open("a")
    w.ck._turn_lock.acquire()      # the turn of the run is busy: it is refused, nothing is queued
    try:
        w.press(wid, "Go")
        assert w.svc.texts() == ["q 0"]
    finally:
        w.ck._turn_lock.release()


def test_a_close_in_the_same_handler_closes_the_window_and_its_requests_end_with_it(world):
    w = world()
    w.ui.put_app("a", app(on={"go": {"do": [{"ask": "q {n}", "into": "got"}, {"close": True}, {"ask": "never", "into": "got"}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    assert wid not in w.desk._wins and w.svc.texts() == ["q 0"] and w.svc.sent[0].cancelled
    w.svc.sent[0].reply("late")      # even a worker that delivers after the cancel changes nothing
    assert w.ck.events() is not None


# ---- replacing, equal requests -----------------------------------------------------------------------------------------------------------
def test_a_newer_request_with_the_same_into_cancels_the_one_out_and_the_old_reply_is_never_stored(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    w.press(wid, "Go")
    old, new = w.svc.sent
    assert old.cancelled and not new.cancelled
    old.reply("Paris")      # a late worker: the request was replaced
    assert state(w, wid, "got") == ""
    new.reply("Rome")
    assert state(w, wid, "got") == "Rome"


def test_the_reply_that_was_claimed_before_its_replacement_came_is_stored_and_the_replacement_covers_it(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    first = w.svc.sent[0]
    first.reply("Paris")
    w.press(wid, "Go")
    assert state(w, wid, "got") == "Paris" and not w.svc.sent[1].cancelled
    w.svc.sent[1].reply("Rome")
    assert state(w, wid, "got") == "Rome"


def test_a_replaced_reply_racing_its_replacement_never_covers_the_newer_answer(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    for n in range(40):
        w.press(wid, "Go")
        old = w.svc.sent[-1]
        racer = threading.Thread(target=old.reply, args=(f"old{n}",))
        racer.start()
        w.press(wid, "Go")
        racer.join(5)
        w.svc.sent[-1].reply(f"new{n}")
        assert state(w, wid, "got") == f"new{n}"


def test_requests_with_reply_alone_never_replace_each_other(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    w.press(wid, "Both")
    assert len(w.svc.sent) == 4 and not any(s.cancelled for s in w.svc.sent)


def test_an_unattended_request_equal_to_one_out_is_not_made_again_but_a_click_always_is(world):
    w = world()
    w.ui.put_app("a", every("5m", on={"go": {"do": [{"ask": "tick", "reply": {"on": "back", "with": ["t"]}}]}}), "user")
    wid = w.desk.open("a")
    w.tick(301)
    w.tick(300)
    w.tick(300)
    assert w.svc.texts() == ["tick"]      # still out: the next two are the same request
    w.svc.sent[0].reply("x")
    w.tick(300)
    assert w.svc.texts() == ["tick", "tick"]
    w.ui.put_app("c", app(on={"go": {"do": [{"ask": "same", "reply": {"on": "back", "with": ["t"]}}]}}), "user")
    wc = w.desk.open("c")
    w.press(wc, "Go")
    w.press(wc, "Go")
    assert w.svc.texts().count("same") == 2 and wid in w.desk._wins


def test_what_is_out_for_a_state_that_is_gone_does_not_block_an_equal_request(world):
    w = world()
    w.ui.put_app("a", every("5m"), "user")
    wid = w.desk.open("a")
    w.tick(301)
    w.desk.scrub(lambda v: False)      # the epoch grows: the request out is not wanted, and the same one may be made again
    w.tick(300)
    assert len(w.svc.sent) == 2 and w.svc.sent[0].cancelled and wid in w.desk._wins


# ---- what a request carries ----------------------------------------------------------------------------------------------------------------
def test_the_service_gets_the_trust_the_attended_flag_the_files_and_the_hosts_of_the_window(world):
    w = world()
    w.ui.put_app("a", app(on={"go": {"do": [{"ask": "q", "into": "got", "attach": ["/n.txt"]}]}}, hosts=["wttr.in", "x.example"]), "user")
    w.ui.put_app("b", app(), "brain:x", web=True)
    wa, wb = w.desk.open("a"), w.desk.open("b")
    w.press(wa, "Go")
    w.press(wb, "Go")
    a, b = (s.request for s in w.svc.sent)
    assert (a.client, a.text, a.attach, a.hosts, a.attended, a.trust) == ("a", "q", ("/n.txt",), ("wttr.in", "x.example"), True, Trust.LOCAL)
    assert b.hosts is None and b.trust == Trust.WEB and b.attended and b.live()
    w.desk.close(wb)
    assert not b.live()


def test_a_reply_chain_is_unattended_and_a_reply_of_web_text_marks_the_window(world):
    w = world()
    w.ui.put_app("a", app(on={"back": {"args": ["text", "tag"], "do": [{"ask": "again", "into": "got"}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    assert [s.request.attended for s in w.svc.sent] == [True, True]
    w.svc.sent[0].reply("x", Trust.WEB)
    assert w.svc.sent[2].request.text == "again" and not w.svc.sent[2].request.attended
    assert w.win(wid)["trust"] == "web" and w.win(wid)["frame"]["error"] is None


def test_a_reply_chain_stays_within_the_unattended_budget_of_the_real_service(tmp_path):
    brain = FakeBrain("b", [reply(say="x")] * (UNATTENDED_PER_CLIENT + 5))
    w = World(tmp_path, (brain,))
    w.ui.put_app("a", app(on={"go": {"do": [{"ask": "q", "reply": {"on": "again"}}]}, "again": {"args": ["text"], "do": [{"ask": "q {n}", "reply": {"on": "again"}}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    assert wait_for(lambda: "in an hour" in (w.win(wid)["frame"]["error"] or ""), 20)
    assert len(brain.calls) == 1 + UNATTENDED_PER_CLIENT      # the click, then the budget: the next one is refused and the chain ends
    w.ck.close()


def test_failures_that_are_answered_by_asking_again_stop_after_a_few_and_a_click_starts_the_count_again(world):
    w = world()
    w.ui.put_app("a", app(on={"oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}, {"ask": "again", "reply": {"on": "back", "with": ["t"]}, "failed": {"on": "oops"}}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    w.svc.sent[0].fail("one")
    for n in range(D.FAILS_MAX - 1):
        assert w.svc.sent[-1].request.text == "again"
        w.svc.sent[-1].fail(f"fail {n}")
    asked = len(w.svc.sent)
    w.svc.sent[-1].fail("the last")
    assert len(w.svc.sent) == asked and w.win(wid)["frame"]["error"] == "the last"      # the handler did not run again: the window says it
    w.press(wid, "Both")
    w.svc.sent[-2].fail("again after a click")
    assert state(w, wid, "note") == "again after a click"


def test_a_failure_goes_to_the_failed_handler_or_shows_in_the_window(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    w.svc.sent[0].fail("the network is off")      # `a` has a failed handler
    w.svc.sent[1].fail("no brain")      # `b` has none
    assert state(w, wid, "note") == "the network is off" and w.win(wid)["frame"]["error"] == "no brain"


# ---- :requests stop ---------------------------------------------------------------------------------------------------------------------
def test_requests_stop_tells_the_app_it_was_stopped_by_the_user(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    w.ui.put_app("b", app(), "user")
    wa, wb = w.desk.open("a"), w.desk.open("b")
    w.press(wa, "Both")
    w.press(wb, "Both")
    assert w.ck.submit(":requests stop a")["ok"]
    assert wait_for(lambda: state(w, wa, "note") == "stopped by the user")
    assert w.win(wa)["frame"]["error"] == "stopped by the user" and "stopped 2 requests" in texts(w.ck, "output")[-1]      # the one without a failed handler shows it
    assert state(w, wb, "note") == "" and not w.svc.sent[2].cancelled
    w.svc.sent[0].reply("late")      # a worker that delivers after the stop
    assert state(w, wa, "log") == []
    assert w.ck.submit(":requests stop")["ok"] and wait_for(lambda: state(w, wb, "note") == "stopped by the user")


def test_a_stop_tells_nothing_to_a_closed_window_one_whose_requests_ended_already_or_a_replaced_request(world):
    w = world()
    for name in "abc":
        w.ui.put_app(name, app(), "user")
    wa, wb, wc = w.desk.open("a"), w.desk.open("b"), w.desk.open("c")
    for wid in (wa, wb):
        w.press(wid, "Both")
    w.desk.close(wa)
    w.desk.scrub(lambda v: False)      # nothing held the text: the state stays, and b hears that its requests ended (not that the user stopped them)
    w.press(wc, "Go")
    w.press(wc, "Go")      # the first of these is replaced
    assert w.ck.submit(":requests stop")["ok"]
    assert wait_for(lambda: w.win(wc)["frame"]["error"] == "stopped by the user")
    time.sleep(0.05)
    assert state(w, wb, "note") == "ended by :forget" and w.win(wb)["frame"]["error"] == "ended by :forget" and wa not in w.desk._wins      # only the live request of c heard the stop
    assert state(w, wc, "note") == "" and state(w, wc, "got") == ""


# ---- the mark of a window that has requests out -------------------------------------------------------------------------------------------
def test_busy_messages_say_how_many_requests_each_app_has_out_and_the_snapshot_agrees(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    assert w.desk.snapshot()["busy"] == {"seq": 0, "apps": {}}
    w.press(wid, "Both")
    busy = [m for m in w.got if m["type"] == "busy"]
    assert [(m["seq"], m["apps"]) for m in busy] == [(1, {"a": 1}), (2, {"a": 2})]
    assert w.desk.snapshot()["busy"] == {"seq": 2, "apps": {"a": 2}}      # a page that connects now knows
    w.svc.sent[0].reply("x")
    w.svc.sent[1].reply("y")
    assert w.got[-1] == {"type": "busy", "seq": 4, "apps": {}} and w.desk.snapshot()["busy"] == {"seq": 4, "apps": {}}


# ---- fixes of the review (#68) ----------------------------------------------------------------------------------------------------------
class Settled:
    """The submits a real service is given, counted. After `limit` of them nothing more is delivered, so a loop that spins ends the test instead of the machine."""

    def __init__(self, service, limit=400):
        self.made, self.limit, self.real = [], limit, service.submit
        service.submit = self.submit

    def submit(self, request, done):
        self.made.append(request.text)
        if len(self.made) > self.limit:
            return type("Dead", (), {"cancel": lambda self: None})()
        return self.real(request, done)

    def settle(self):
        last = -1
        while last != len(self.made):
            last = len(self.made)
            time.sleep(0.3)
        return last


def test_two_requests_whose_failures_ask_again_do_not_loop_when_the_service_refuses_at_once(tmp_path):
    w = World(tmp_path, ())      # the real service, and no brain: every request fails at once
    seen = Settled(w.ck.brain_service)
    ask_a = {"ask": "a {n}", "reply": {"on": "back", "with": ["a"]}, "failed": {"on": "fa"}}
    ask_b = {"ask": "b {n}", "reply": {"on": "back", "with": ["b"]}, "failed": {"on": "fb"}}
    w.ui.put_app("a", app(triggers=[{"at": "open", "on": "both2"}], on={"both2": {"do": [ask_a, ask_b]}, "fa": {"args": ["why"], "do": [{"set": {"n": "=n+1"}}, ask_b, ask_a]},
                                                                        "fb": {"args": ["why"], "do": []}}), "user")
    w.desk.open("a")
    assert seen.settle() < 100      # the failure of `b`, which asks for nothing, does not start the count again
    w.ck.close()


def test_only_an_answer_or_the_users_hand_starts_the_count_of_failures_again(world):
    w = world()
    ask = {"ask": "again", "reply": {"on": "back", "with": ["t"]}, "failed": {"on": "oops"}}
    w.ui.put_app("a", app(on={"oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}, ask]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    w.svc.sent[0].fail("one")
    w.svc.sent[1].fail("b asks for nothing, and forgives nothing")
    for n in range(D.FAILS_MAX - 1):
        w.svc.sent[-1].fail(f"fail {n}")
    asked = len(w.svc.sent)
    w.svc.sent[-1].fail("the last")
    assert len(w.svc.sent) == asked and w.win(wid)["frame"]["error"] == "the last"      # the handler did not run again: the window says it
    w.press(wid, "Both")      # the user's hand
    w.svc.sent[-2].fail("again")
    assert state(w, wid, "note") == "again"
    w.svc.sent[-1].reply("an answer")
    w.svc.sent[-2].fail("and again")      # after an answer the handler asks again for a whole count
    assert len(w.svc.sent) == asked + 3


def test_the_open_triggers_after_the_hosts_were_allowed_replace_the_request_that_is_still_out(tmp_path):
    w = app_world(tmp_path)
    w.svc = w.ck.brain_service = FakeService()
    w.svc.on_change = w.desk._busy_changed
    assert w.ck.submit(f":app {WEATHER}")["ok"]
    first = w.svc.sent[0]      # not failed yet: it is out while the user answers
    assert w.ck.submit("always")["ok"]
    assert wait_for(lambda: len(w.svc.sent) == 2) and first.cancelled and not w.svc.sent[1].cancelled
    wid = next(iter(w.desk._wins))
    first.reply(GEO)      # a worker that was late
    assert state(w, wid, "temp") == "-" and len(w.svc.sent) == 2
    w.svc.sent[1].reply(GEO)
    assert wait_for(lambda: len(w.svc.sent) == 3)
    w.svc.sent[2].reply(FORECAST)
    assert state(w, wid, "temp") == "21 °C"
    w.ck.close()


def test_a_failed_handler_that_asks_again_is_not_asked_after_the_user_stopped_the_requests(world):
    w = world()
    w.ui.put_app("a", app(on={"oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}, {"ask": "again", "reply": {"on": "back", "with": ["t"]}, "failed": {"on": "oops"}}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    for _ in range(3):
        assert w.ck.submit(":requests stop")["ok"]
        assert wait_for(lambda: state(w, wid, "note") == "stopped by the user")
        time.sleep(0.05)
    assert len(w.svc.sent) == 2 and w.svc.sent[0].cancelled      # the two of the click, and nothing after the stop


def loading(**kw):
    """An app that shows "loading" until its request answers or fails (the failure handler gets what it was asked about)."""
    return {"title": "T", "state": {"x": "", "t": "", "u": ""},
            "on": {"go": {"do": [{"set": {"x": "loading"}}, {"ask": "q", "into": "u", "failed": {"on": "f", "with": ["=t"]}}]}, "f": {"args": ["why", "v"], "do": [{"set": {"x": "=why"}}]}},
            "view": [{"type": "display", "text": "=x"}, {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}]}], **kw}


def test_a_forget_of_other_text_tells_the_app_that_what_was_out_ended_and_a_late_answer_is_dropped(world):
    w = world()
    w.ui.put_app("a", loading(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    assert state(w, wid, "x") == "loading"
    w.desk.scrub(lambda v: False)
    assert state(w, wid, "x") == "ended by :forget"
    w.svc.sent[0].reply("late")
    assert state(w, wid, "x") == "ended by :forget" and state(w, wid, "u") == ""


def test_a_forget_does_not_hand_a_forgotten_text_back_in_the_values_of_the_failed_handler(world):
    w = world()
    w.ui.put_app("a", loading(on={**loading()["on"], "go": {"do": [{"set": {"t": "secret plum"}}, {"ask": "q", "into": "u", "failed": {"on": "f", "with": ["=t"]}}, {"set": {"t": ""}}]},
                                  "f": {"args": ["why", "v"], "do": [{"set": {"x": "=why + v"}}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    assert state(w, wid, "t") == ""      # the state does not hold it any more, the request's values do
    w.desk.scrub(lambda v: "plum" in str(v))
    assert state(w, wid, "x") == "" and w.win(wid)["frame"]["error"] == "ended by :forget" and "plum" not in str(w.desk._wins[wid].inst.state)


def test_a_reload_that_keeps_the_state_tells_the_app_that_what_was_out_ended_by_the_failed_handler_it_still_has_else_in_the_window(world):
    w = world()
    w.ui.put_app("a", loading(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    w.ui.put_app("a", loading(title="T2"), "user")
    w.desk.sync()
    assert w.desk._wins[wid].inst.defn["title"] == "T2" and state(w, wid, "x") == "ended: the app was changed"
    w.press(wid, "Go")
    other = {"go": {"do": [{"set": {"x": "loading"}}, {"ask": "q", "into": "u", "failed": {"on": "f", "with": ["=t", "=t"]}}]}, "f": {"args": ["why", "v", "more"], "do": [{"set": {"x": "=why"}}]}}
    w.ui.put_app("a", loading(title="T3", on=other), "user")      # the handler takes other values now: the old request's would not fit it
    w.desk.sync()
    assert state(w, wid, "x") == "loading" and w.win(wid)["frame"]["error"] == "ended: the app was changed"
    w.press(wid, "Go")
    renamed = {"go": {"do": [{"set": {"x": "loading"}}, {"ask": "q", "into": "u", "failed": {"on": "g"}}]}, "g": {"args": ["why"], "do": [{"set": {"x": "=why"}}]}}
    w.ui.put_app("a", loading(title="T4", on=renamed), "user")      # and now it has no handler of that name
    w.desk.sync()
    assert state(w, wid, "x") == "loading" and w.win(wid)["frame"]["error"] == "ended: the app was changed"


def test_an_effect_of_an_epoch_that_is_gone_makes_no_request_and_replaces_none(world):
    w = world()
    w.ui.put_app("a", app(), "user")
    wid = w.desk.open("a")
    win = w.desk._wins[wid]
    block, item = w.find(wid, "Go")
    stale = win.inst.event(w.win(wid)["frame"]["rev"], block=block, item=item)[0]
    w.desk.scrub(lambda v: False)
    w.press(wid, "Go")
    newer = w.svc.sent[-1]
    asked = len(w.svc.sent)
    w.desk._request(win, stale)
    assert len(w.svc.sent) == asked and not newer.cancelled
    newer.reply("Rome")
    assert state(w, wid, "got") == "Rome"


@pytest.mark.parametrize("width", [1, 4])
def test_quiet_reads_that_ask_for_more_stop_after_a_few_and_the_window_says_so(world, width):
    """A chain (one read an answer) and a tree (four): what one event leads to is a number, not a depth."""
    w = world()
    reading = {"title": "T", "state": {"n": 0, "x": ""}, "view": [{"type": "text", "text": "=str(n)"}],
               "on": {"go": {"do": [{"run": "cat /home/a.txt", "into": "x"}] * width}, "ready": {"do": [{"set": {"n": "=n+1"}}]}},
               "triggers": [{"at": "open", "on": "go"}, {"when": "=n % 2 == 1", "on": "go"}, {"when": "=n > 0 and n % 2 == 0", "on": "go"}]}
    reads, real = [], w.ck.peek
    w.ck.peek = lambda *a, **k: (reads.append(a[0]), real(*a, **k))[1]
    w.ui.put_app("a", reading, "user")
    wid = w.desk.open("a")
    assert len(reads) == D.READS_MAX and f"{D.READS_MAX} quiet reads" in w.win(wid)["frame"]["error"]


def test_a_failure_that_asks_again_by_way_of_a_quiet_read_is_counted_too(world):
    w = world()
    w.ui.put_app("a", app(on={"oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}, {"run": "cat /home/a.txt", "into": "got"}]},
                              "ready": {"do": [{"ask": "again", "reply": {"on": "back", "with": ["t"]}, "failed": {"on": "oops"}}]}}), "user")
    wid = w.desk.open("a")
    w.press(wid, "Both")
    w.svc.sent[0].fail("one")
    for n in range(D.FAILS_MAX - 1):
        assert w.svc.sent[-1].request.text == "again"
        w.svc.sent[-1].fail(f"fail {n}")
    asked = len(w.svc.sent)
    w.svc.sent[-1].fail("the last")
    assert len(w.svc.sent) == asked and w.win(wid)["frame"]["error"] == "the last"


def test_a_reload_never_runs_a_buttons_handler_that_has_the_name_of_the_old_failed_one(world):
    w = world()
    w.ui.put_app("a", loading(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    turns = []
    w.ck.app_event = lambda *a, **k: turns.append(a)
    new = loading(title="T2", on={"go": {"do": [{"ask": "q", "into": "u"}]}, "f": {"args": ["why", "v"], "do": [{"run": "echo {why} > /home/note"}, {"close": True}]}})
    new["view"][1]["items"].append({"label": "Save", "on_click": {"on": "f", "with": ["a", "b"]}})      # `f` is a button's now: it may do anything
    w.ui.put_app("a", new, "user")
    w.desk.sync()
    assert not turns and w.win(wid)["frame"]["error"] == "ended: the app was changed" and state(w, wid, "x") == "loading"


def test_a_request_the_user_made_before_allowing_the_hosts_is_told_that_it_ended(world):
    w = world()
    w.ui.put_app("a", loading(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    w.desk._reopened(w.desk._wins[wid])
    assert w.svc.sent[0].cancelled and state(w, wid, "x").startswith("ended: the hosts")


def test_the_weather_app_replaces_the_request_of_the_old_city_when_the_city_changes(tmp_path):
    w = app_world(tmp_path)
    w.svc = w.ck.brain_service = FakeService()
    w.svc.on_change = w.desk._busy_changed
    assert w.ck.submit(f":app {WEATHER}")["ok"] and w.ck.submit("always")["ok"]
    assert wait_for(lambda: len(w.svc.sent) == 2)
    wid = next(iter(w.desk._wins))
    form = next(b["id"] for b in w.win(wid)["frame"]["blocks"] if b["type"] == "form")
    w.desk.event(wid, w.win(wid)["frame"]["rev"], block=form, values={"place": "Rome"})
    paris, rome = w.svc.sent[1], w.svc.sent[2]
    assert "name=Rome" in rome.request.text and paris.cancelled and not rome.cancelled      # the open request for Paris was out: Rome replaced it
    paris.reply(GEO)      # a late worker
    assert state(w, wid, "temp") == "-" and len(w.svc.sent) == 3
    rome.reply(GEO)
    assert wait_for(lambda: len(w.svc.sent) == 4) and "latitude=48.85" in w.svc.sent[3].request.text
    w.svc.sent[3].reply(FORECAST)
    assert state(w, wid, "temp") == "21 °C" and state(w, wid, "city") == "Rome"
    w.ck.close()


def fetching(n, **kw):
    """An app whose click `go` makes `n` fetches in a row (each with an `into` of its own, so none replaces another); a refused one calls `oops` with the reason."""
    steps = [{"fetch": f"https://a.example/{i}", "into": f"p{i}", "reply": {"on": "got", "with": [i]}, "failed": {"on": "oops"}} for i in range(n)]
    return {"title": "T", "hosts": ["a.example"], "state": {"note": "", "got": [], **{f"p{i}": "" for i in range(n)}},
            "on": {"go": {"do": steps}, "got": {"args": ["text", "k"], "do": [{"set": {"got": "=push(got, k, 20)"}}]}, "oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}},
            "view": [{"type": "text", "text": "=note"}, {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}]}], **kw}


def test_at_most_4_fetches_of_a_window_are_out_at_once_and_a_fifth_is_refused_in_plain_words(world):
    w = world()
    w.ui.put_app("a", fetching(5), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    assert [s.request.text for s in w.svc.sent] == [f"https://a.example/{i}" for i in range(4)]      # the fifth was not made
    assert all(s.request.fetch for s in w.svc.sent) and w.win(wid)["frame"]["error"] == f"at most {D.FETCHES_MAX} fetches of a window are out at once"      # (shown in the window: its `failed` handler is not run, it could fetch again)
    w.svc.sent[0].reply("one")      # one is answered: a new click may fetch again
    assert state(w, wid, "got") == [0]
    w.ui.put_app("b", fetching(1), "user")
    w.desk.open("b")
    w.press(w.desk._named("b").id, "Go")
    assert len(w.svc.sent) == 5 and w.svc.sent[4].request.client == "b"      # the cap is the window's own: another window fetches
    w.svc.sent[1].reply("two")
    w.press(wid, "Go")
    assert [s.request.text for s in w.svc.sent[5:]] == [f"https://a.example/{i}" for i in range(4)]      # two were out, two slots free; a fetch with an `into` that is out replaces it, so it is no more
    assert w.svc.sent[2].cancelled and w.svc.sent[3].cancelled


def refetching(**kw):
    """An app whose click `go` fetches once and whose `oops` (the failure of every fetch) fetches again."""
    again = {"fetch": "https://a.example/again", "into": "p", "reply": {"on": "got", "with": [0]}, "failed": {"on": "oops"}}
    return {"title": "T", "hosts": ["a.example"], "state": {"note": "", "got": [], "p": ""},
            "on": {"go": {"do": [{**again, "fetch": "https://a.example/first"}]}, "got": {"args": ["text", "k"], "do": [{"set": {"got": "=push(got, k, 20)"}}]},
                   "oops": {"args": ["why"], "do": [{"set": {"note": "=why"}}, again]}},
            "view": [{"type": "text", "text": "=note"}, {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}]}], **kw}


def test_failed_fetches_that_fetch_again_stop_after_a_few_and_the_window_says_why(world):
    w = world()
    w.ui.put_app("a", refetching(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    for n in range(D.FAILS_MAX + 4):
        if wait_for(lambda: not w.svc.sent[-1].finished):
            w.svc.sent[-1].fail(f"fail {n}")
    assert len(w.svc.sent) == 1 + D.FAILS_MAX and w.win(wid)["frame"]["error"].startswith("fail")      # the cap, not the loop


def test_requests_stop_ends_a_fetch_that_asked_again_too(world):
    w = world()
    w.ui.put_app("a", refetching(), "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")
    w.svc.sent[0].fail("one")
    assert len(w.svc.sent) == 2
    w.desk._stopped("a")
    assert len(w.svc.sent) == 2 and w.svc.sent[1].cancelled      # what was stopped is not asked again


def test_a_fetch_refused_over_the_cap_does_not_run_a_failed_handler_that_fetches_again(world):
    w = world()
    w.ui.put_app("a", {**refetching(), "on": {**refetching()["on"], "go": {"do": [{"fetch": f"https://a.example/{i}", "into": f"p{i}", "failed": {"on": "oops"}} for i in range(5)]}},
                       "state": {"note": "", "got": [], "p": "", **{f"p{i}": "" for i in range(5)}}}, "user")
    wid = w.desk.open("a")
    w.press(wid, "Go")      # the fifth is refused: its `oops` would fetch again, and be refused again, in the same stack
    assert len(w.svc.sent) == D.FETCHES_MAX and w.win(wid)["frame"]["error"] == f"at most {D.FETCHES_MAX} fetches of a window are out at once"
