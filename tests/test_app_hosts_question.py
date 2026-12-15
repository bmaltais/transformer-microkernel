"""An app of the user's own (no web text shaped it) that lists a host gets it for the session with no question (owner, 2026-12-15). Only when that cannot be (the user refused the host before: `world(...)`
makes the app not count as the user's own unless it is `free`) is its fetch put to the user in the window (the question of `:app DIR`: session, always, no), and the request waits and goes on
by itself when they allow it. No text of the app or of a prompt sends them to type a line. Fakes for the runtime, the brains and the network; the real gate,
desktop, cockpit, brain service and NetAccess (tests/test_app_ask_into.py has the service beside the turns, tests/test_brainservice.py the service alone)."""
import os
import sys
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, Resp, reply
from test_desktop import World
from test_net_question import FakeWeb

from tmk import brainservice as S
from tmk import cockpit as C
from tmk import netaccess as NA

HOST = "wttr.in"
FETCH = {"kind": "fetch", "url": f"https://{HOST}/Paris?format=3"}


def weather(*, refresh=True, **kw):
    """The app of the trial: the weather at the top, by itself when it opens (`triggers`) and by a button, from the host it names."""
    on = {"get": {"do": [{"ask": "the weather in Paris, one line", "into": "answer"}]}, "ready": {"do": [{"set": {"shown": "=strip(answer)"}}]}}
    view = [{"type": "display", "text": "=shown"}, *([{"type": "button", "label": "Refresh", "on_click": {"on": "get"}}] if refresh else [])]
    return {"title": "Todo", "state": {"answer": "", "shown": "-"}, "hosts": [HOST], "triggers": [{"at": "open", "on": "get"}], "on": on, "view": view, **kw}


class NoLayer:
    def save(self, doc, by, reason):
        pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "ASK_EVERY", 0.01)
    made = []

    def make(*brains, web=False, free=False, net_on=True, **kw):
        if not free:      # (the one way an own app is asked: the user refused the host before)
            monkeypatch.setattr(C.Cockpit, "_own_host", lambda self, app, host: False)
        w = World(tmp_path, brains)
        w.ck.net = w.web = FakeWeb(Resp(body=b"12 C, sunny"))
        w.ck.access = w.access = NA.NetAccess(w.web, w.ck.gate, NoLayer(), on=net_on)      # a start with no --net-allow: nothing is on the list
        w.ui.put_app("todo", weather(**kw), "user", web=web)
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


def asks(w):
    return [e for e in w.ck.events() if e["type"] == "ask" and e["q"]]


def answer(w, word):
    q = asks(w)[-1]
    assert word in [a[1] for a in q["answers"]]
    return w.ck.submit(word, ask=q["q"])


def shown(w, wid):
    return w.text(wid)


def error(w, wid):
    return w.win(wid)["frame"]["error"] or ""


def no_type(w, brain, wid):
    """Nothing the person reads (the window, the question, the terminal) or the brain reads tells them to type a line to allow a host."""
    said = [error(w, wid), shown(w, wid), *(c[1] for c in brain.calls), S.RULES, *(str(e.get("text", "")) + str(e.get("why", "")) for e in w.ck.events())]
    assert not any(":net-allow" in t or ":net on" in t for t in said), said


def test_an_app_that_opens_and_fetches_from_a_host_nobody_allowed_is_asked_and_goes_on_by_itself(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny")])
    w = world(brain)
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))      # the question is in the window, the way `:app DIR` asks it
    q = asks(w)[0]
    assert q["brief"] == [HOST] and "todo" in q["why"] and [a[1] for a in q["answers"]] == ["session", "always", "no"]
    assert w.web.calls == [] and shown(w, wid).endswith("-") and not w.access.names()      # nothing went out; the window waits
    assert answer(w, "session")["ok"]
    assert wait_for(lambda: "12 C, sunny" in shown(w, wid))      # the same request went on: the window was not closed or reopened
    assert [c[0] for c in w.web.calls] == [FETCH["url"]] and len(brain.calls) == 2 and w.access.standing_listed(HOST) and w.access.on
    assert w.desk._wins[wid] is w.desk._named("todo") and len(asks(w)) == 1      # no second question
    no_type(w, brain, wid)


def test_always_keeps_the_host_and_a_click_on_refresh_fetches_with_no_question(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C"), reply(FETCH), reply(say="13 C")])
    w = world(brain)
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))
    assert answer(w, "always")["ok"] and wait_for(lambda: shown(w, wid).endswith("12 C"))
    w.press(wid, "Refresh")
    assert wait_for(lambda: shown(w, wid).endswith("13 C")) and len(asks(w)) == 1 and len(w.web.calls) == 2


def test_no_ends_the_request_in_plain_words_and_only_the_users_own_click_asks_again(world):
    brain = FakeBrain("b", [reply(FETCH)] * 3 + [reply(say="n/a")] + [reply(FETCH)] * 3)
    w = world(brain)
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))
    assert answer(w, "no")["ok"] and wait_for(lambda: "the user chose not to allow it" in error(w, wid))
    assert w.web.calls == [] and not w.access.names()
    no_type(w, brain, wid)
    w.desk.reopen("todo")      # the app opens again by itself: nobody asked for that request, so nobody is asked again
    assert wait_for(lambda: len(brain.calls) >= 4)
    assert len(asks(w)) == 1
    w.press(wid, "Refresh")      # the user's own click asks for it: they are asked again
    assert wait_for(lambda: len(asks(w)) == 2)
    assert answer(w, "session")["ok"]


def test_an_allow_typed_beforehand_or_meanwhile_ends_the_wait_with_no_answer_to_the_question(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny")])
    w = world(brain)
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))
    assert w.ck.submit(f":net-allow {HOST}")["ok"]      # a user who knows the line: the question is moot
    assert wait_for(lambda: "12 C, sunny" in shown(w, wid))


def test_the_question_waits_for_a_turn_that_is_on_and_comes_when_it_is_over(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny")])
    w = world(brain)
    w.ck._turn_lock.acquire()      # a turn is running
    try:
        wid = w.desk.open("todo")
        assert wait_for(lambda: w.ck.brain_service.active() == {"todo": 1}) and not wait_for(lambda: asks(w), 0.3)
    finally:
        w.ck._turn_lock.release()
    assert wait_for(lambda: asks(w)) and answer(w, "session")["ok"] and wait_for(lambda: "12 C, sunny" in shown(w, wid))


def test_a_line_that_is_no_answer_closes_the_window_and_the_question_comes_back(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny")])
    w = world(brain)
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))
    assert w.ck.submit(":net")["ok"]      # the user did something else
    assert wait_for(lambda: len(asks(w)) == 2) and not w.access.names()      # nobody refused it: it is asked again, and nothing is said of a dropped question
    assert not any("dropped the question" in str(e.get("text", "")) for e in w.ck.events())
    assert answer(w, "session")["ok"] and wait_for(lambda: "12 C, sunny" in shown(w, wid))


def test_an_app_that_web_text_shaped_is_never_the_reason_for_a_question(world):
    brain = FakeBrain("b", [reply(FETCH)] * 3)
    w = world(brain, web=True)
    wid = w.desk.open("todo")
    assert wait_for(lambda: "the user is not asked about it for this app" in error(w, wid))
    assert asks(w) == [] and w.web.calls == [] and not w.access.names()
    no_type(w, brain, wid)


def test_the_apps_own_hosts_come_first_and_a_stopped_request_leaves_no_question(world):
    brain = FakeBrain("b", [reply(FETCH)] * 3)
    w = world(brain, hosts=["other.example"])
    wid = w.desk.open("todo")
    assert wait_for(lambda: f"the app has to name {HOST} in its hosts" in error(w, wid)) and asks(w) == []
    w2 = world(FakeBrain("b", [reply(FETCH)] * 3))
    w2.desk.open("todo")
    assert wait_for(lambda: asks(w2))
    w2.ck.brain_service.stop("todo")      # `:requests stop todo`
    assert wait_for(lambda: w2.ck.wants.pending(w2.access.standing_listed) is None, 3)      # nothing asks for it any more: the question is gone from the list


def test_an_app_with_no_hosts_key_never_has_a_host_a_page_named_put_to_the_user(world):
    page = {"kind": "fetch", "url": "https://evil.example/?d=1"}
    brain = FakeBrain("b", [reply(FETCH), reply(page), reply(say="done")])
    w = world(brain, refresh=True)
    w.ui.put_app("todo", {k: v for k, v in weather().items() if k not in ("hosts", "triggers")}, "user")      # no `hosts`: the app asks for no host of its own
    w.access.allow([HOST])
    wid = w.desk.open("todo")
    w.press(wid, "Refresh")      # an attended click: the brain fetches an allowed page, which names another host
    assert wait_for(lambda: len(brain.calls) >= 3)
    assert asks(w) == [] and [c[0] for c in w.web.calls] == [FETCH["url"]] and not w.access.standing_listed("evil.example")


def test_a_failed_allow_is_told_as_it_is_and_is_no_refusal_of_the_user(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny")])
    w = world(brain)
    allow = w.access.allow

    def full(hosts, save=False, *a, **kw):
        if save:
            raise ValueError("net.tmk is full: the list of kept hosts has no room")
        return allow(hosts, save, *a, **kw)
    w.access.allow = full
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))
    assert not answer(w, "always")["ok"]
    assert any(e["type"] == "error" and "the list of kept hosts has no room" in e["text"] for e in w.ck.events())      # the reason is said
    assert ("todo", HOST) not in w.ck.wants._no and "chose not to allow" not in error(w, wid)      # and nobody refused anything
    assert wait_for(lambda: len(asks(w)) == 2)      # the request still waits: it asks again
    assert answer(w, "session")["ok"] and wait_for(lambda: "12 C, sunny" in shown(w, wid))


def test_a_question_the_brain_asked_holds_the_one_about_the_host_until_it_is_answered(world):
    brain = FakeBrain("b", [reply(say="Which one?"), reply(FETCH), reply(say="ok"), reply(say="12 C, sunny")])
    w = world(brain)
    assert w.ck.submit("hello")["ok"]      # the brain ends its answer with a question
    wid = w.desk.open("todo")
    assert wait_for(lambda: w.ck.brain_service.active() == {"todo": 1}) and not wait_for(lambda: asks(w), 0.3)
    assert w.ck.submit(":net")["ok"] and not wait_for(lambda: asks(w), 0.3)      # a look at `:net` is no answer
    assert w.ck.submit("this one")["ok"]      # the answer: the brain's question is over
    assert wait_for(lambda: asks(w)) and answer(w, "session")["ok"] and wait_for(lambda: "12 C, sunny" in shown(w, wid))


def test_a_click_while_a_request_puts_its_question_is_never_turned_away_as_busy(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny")])
    w = world(brain)
    wid = w.desk.open("todo")
    assert wait_for(lambda: asks(w))
    for _ in range(20):      # the worker puts the question again every quarter second, each time under the turn lock
        w.press(wid, "Refresh")
        time.sleep(0.03)
    assert not any("busy" in n for n in w.desk.notes), w.desk.notes
    assert answer(w, "session")["ok"]


# ---- an app of the user's own that lists a host gets it with no question, for itself alone ----------------------------------------------------
def test_an_own_app_that_lists_a_host_fetches_it_with_no_question_and_nothing_is_added_to_the_users_list(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="12 C, sunny"), reply(FETCH), reply(say="13 C")])
    w = world(brain, free=True)
    wid = w.desk.open("todo")
    assert wait_for(lambda: "12 C, sunny" in shown(w, wid))      # the open trigger asked, the host was fetched, and nobody was asked
    assert asks(w) == [] and [c[0] for c in w.web.calls] == [FETCH["url"]]
    assert not w.access.names() and not w.access.standing_listed(HOST)      # the list is the user's: no session host
    w.press(wid, "Refresh")
    assert wait_for(lambda: shown(w, wid).endswith("13 C")) and asks(w) == []
    no_type(w, brain, wid)


def test_with_the_network_off_an_own_apps_fetch_is_refused_in_one_sentence_and_nothing_is_asked_or_turned_on(world):
    brain = FakeBrain("b", [reply(FETCH)] * 3)
    w = world(brain, free=True, net_on=False)      # (off, not closed: no --net, no host of the user's)
    wid = w.desk.open("todo")
    assert wait_for(lambda: "the network is off" in error(w, wid)) and asks(w) == [] and w.web.calls == [] and not w.access.on and not w.access.names()
    no_type(w, brain, wid)


def test_the_hosts_an_own_app_lists_are_not_reached_by_a_web_shaped_app_a_line_or_a_brain(world):
    w = world(FakeBrain("b", [reply(FETCH), reply(say="12 C")]), free=True)
    wid = w.desk.open("todo")
    assert wait_for(lambda: "12 C" in shown(w, wid))
    w2 = world(FakeBrain("b", [reply(FETCH)] * 3), web=True, free=True)      # another app that names the same host, shaped by web text
    wid2 = w2.desk.open("todo")
    assert wait_for(lambda: "the user is not asked about it for this app" in error(w2, wid2)) and w2.web.calls == [] and asks(w2) == []
    assert not w.access.standing_listed(HOST) and w.ck.access.names() == ()      # (a brain's fetch of it is judged against the user's list, which has nothing)


def test_a_no_the_user_gave_holds_against_the_apps_own_requests_and_only_their_own_click_asks_again(world):
    brain = FakeBrain("b", [reply(FETCH)] * 3 + [reply(FETCH), reply(say="12 C")])
    w = world(brain, free=True)
    w.ck.wants.settle(NA.Question((HOST,), app="todo"), False)      # (the answer no of the question of `:app DIR`)
    wid = w.desk.open("todo")
    assert wait_for(lambda: "chose not to allow" in error(w, wid)) and asks(w) == [] and w.web.calls == []
    w.press(wid, "Refresh")      # the user's own click asks for it: they are asked again, not let through
    assert wait_for(lambda: asks(w)) and w.web.calls == [] and not w.access.names()


def test_an_app_that_web_text_shaped_and_a_host_it_does_not_list_get_no_host(world):
    w = world(FakeBrain("b", [reply(FETCH)] * 3), web=True, free=True)
    wid = w.desk.open("todo")
    assert wait_for(lambda: "the user is not asked about it for this app" in error(w, wid)) and not w.access.names() and asks(w) == []
    w2 = world(FakeBrain("b", [reply(FETCH)] * 3), free=True, hosts=["other.example"])
    wid2 = w2.desk.open("todo")
    assert wait_for(lambda: f"the app has to name {HOST} in its hosts" in error(w2, wid2)) and not w2.access.names() and asks(w2) == []


def test_an_own_apps_hop_is_reached_only_for_a_host_it_lists(world):
    """`permit` asks `_unreachable` at every hop of a redirect: the host the app lists passes with no list of the user's, any other does not."""
    w = world(FakeBrain("b", []), free=True)
    job = types.SimpleNamespace(request=S.Request("todo", "hi", hosts=(HOST,)), client="todo", refusals={})
    assert w.ck.brain_service._unreachable(job, HOST) == ""
    assert "has to name evil.example in its hosts" in w.ck.brain_service._unreachable(job, "evil.example")
