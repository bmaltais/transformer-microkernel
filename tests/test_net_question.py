"""#47: a brain's fetch of a host the user has not allowed is put to them, and `:net`, `:net-allow`, `:net-deny` change what a brain may fetch from inside.
The cockpit with the fakes of tests/test_cockpit.py and a real NetAccess on a state dir; the real Net only where the address rules are the point
(a local server and an injected resolver). No engine, no real network, no brain."""
import json
import os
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
from tmk.gate import Gate
from tmk.net import Net, NetError, on_allowlist
from tmk.security import Trust
from tmk.store import DirStore

H = bytes(range(32))
WTTR = "https://wttr.in/Paris?format=3"
FETCH = {"kind": "fetch", "url": WTTR}
RLO = chr(0x202E)      # a right-to-left override: it would reorder what a terminal shows
KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0" * 2


def fetch(url):
    return {"kind": "fetch", "url": url}


class FakeWeb:
    """What the cockpit sees of Net: `allow` and `lan` as NetAccess pushes them, and a fetch that fails as Net's does for a host that is not on `allow`."""

    def __init__(self, resp=None):
        self.allow, self.lan, self.hosts, self.calls = (), (), None, []
        self.resp = resp or Resp(body=b"22 degrees")

    def fetch(self, url, allowlist_only=False):
        self.calls.append((url, allowlist_only, self.allow))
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
def test_the_weather_case_works_by_answering_once_with_no_restart(world):
    brain = weather_brain()
    w = world(brain, trace=True)
    assert w.ck.submit("weather in Paris")["ok"]
    assert w.rt.calls == ["echo a"] and w.net.calls == []      # nothing from the fetch on ran
    [question] = w.asked()
    assert WTTR in question and "host: wttr.in" in question and "once" in question and "always" in question and "no" in question
    assert w.ck._net_q.hosts == ("wttr.in",) and w.ck._rec is None
    assert w.ck.submit("once")["ok"]
    assert w.rt.calls == ["echo a", "echo after"]      # what already ran is not run twice
    assert w.net.calls == [(WTTR, True, ("wttr.in",))] and texts(w.ck, "say")[-1] == "Sunny"
    prompt = brain.calls[1][1]
    assert "Request: weather in Paris" in prompt and "echo a" in prompt and "Already done" in prompt and C.NET_ALLOWED in prompt and "user: once" not in prompt
    assert w.ck._typed == "weather in Paris" and w.ck._net_q is None      # the naming and the quote rules read the line typed first, not the word
    assert w.access.names() == () and w.net.allow == () and not w.access.active and not os.path.exists(w.saved_file())      # once is gone with its turn
    assert w.ck.router.corrections == 0
    w.ck.close()
    assert w.trace.records() == []      # neither the turn that asked nor the one that went on is a line of the trace, and "once" is none


def test_once_is_taken_back_so_the_next_ask_is_asked_again(world):
    w = world(weather_brain(reply(FETCH, say="again")))
    w.ck.submit("weather in Paris")
    w.ck.submit("once")
    w.ck.submit(":clear")      # the page that was read is web text in the recent turns: until it is out, a fetch is not asked about (see the web tests)
    w.ck.submit("weather in Paris please")
    assert w.ck._net_q is not None and len(w.net.calls) == 1


def test_always_keeps_the_host_and_a_new_cockpit_on_the_same_state_dir_fetches_it_with_no_question(world, tmp_path):
    w = world(weather_brain())
    w.ck.submit("weather in Paris")
    assert w.ck.submit("always")["ok"]
    assert w.net.calls == [(WTTR, True, ("wttr.in",))] and w.access.names() == ("wttr.in",) and os.path.exists(w.saved_file())
    assert any("kept in net.tmk" in t for t in texts(w.ck))
    again = W(tmp_path, [FakeBrain("b", [reply(FETCH, say="Sunny")])], state=w.state)
    assert again.access.on and again.access.active and any("net.tmk holds 1 host" in n for n in again.access.notes)
    assert again.ck.submit("weather in Paris")["ok"] and again.net.calls == [(WTTR, True, ("wttr.in",))] and again.ck._net_q is None and again.asked() == []
    again.ck.close()


def test_no_changes_nothing_and_the_question_is_gone(world):
    brain = weather_brain()
    w = world(brain)
    w.ck.submit("weather in Paris")
    assert w.ck.submit("no")["ok"] and w.ck._net_q is None and w.nothing_changed() and w.net.calls == [] and len(brain.calls) == 1
    assert "nothing was allowed" in texts(w.ck)[-1]


def test_the_words_are_ordinary_text_without_a_question(world):
    brain = FakeBrain("b", [reply(say="hm"), reply(say="hm")])
    w = world(brain)
    for word in ("once", "always"):
        assert w.ck.submit(word)["ok"]
    assert len(brain.calls) == 2 and "Request: once" in brain.calls[0][1] and w.nothing_changed()


def test_a_word_that_is_no_answer_drops_the_question_and_is_just_a_line(world):
    brain = FakeBrain("b", [reply(run("echo a"), FETCH, say="checking"), reply(say="ok"), reply(say="ok")])
    w = world(brain)
    w.ck.submit("weather in Paris")
    assert w.ck.submit("yes please")["ok"]
    assert any("dropped the question about allowing a host" in t for t in texts(w.ck, "status")) and w.ck._net_q is None and w.net.calls == []
    assert w.ck.submit("once")["ok"] and w.access.names() == () and "Request: once" in brain.calls[-1][1]


def test_an_attachment_is_no_answer(world):
    from tmk.brains import Attachment
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    w = world(brain)
    w.ck.submit("weather in Paris")
    assert w.ck.submit("once", [Attachment("n.txt", "text/plain", b"x")])["ok"]
    assert w.net.calls == [] and w.access.names() == () and "Request: once" in brain.calls[1][1] and "n.txt" in brain.calls[1][1]      # a line with a file is an ask


def test_the_attachments_of_the_first_line_go_with_the_resumed_turn(world):
    from tmk.brains import Attachment
    brain = weather_brain()
    w = world(brain)
    w.ck.submit("weather for this", [Attachment("city.txt", "text/plain", b"Paris")])
    assert w.ck.submit("once")["ok"] and "Paris" in brain.calls[1][1] and "city.txt" in brain.calls[1][1]


# ---- who may answer: any other turn drops the question -------------------------------------------------------------------------------
def disturbances():
    def typed(w):
        w.ck.submit("echo hi")

    def meta(w):
        w.ck.submit(":net")

    def approve(w):
        w.ck.submit(":approve")

    def ui(w):
        ui_id = draw(w.ck, w.rt)
        w.ck.submit("weather in Paris")      # the question is asked again, after the drawing
        w.ck.ui_event(ui_id, 0)

    def app_run(w):
        w.ck.app_event("run", "echo x", Trust.KEYBOARD, "calc")

    def app_ask(w):
        w.ck.app_event("ask", "once", Trust.KEYBOARD, "calc")

    def app_answer(w):
        w.ck.app_answer("what is it", Trust.KEYBOARD, "calc")
    return [typed, meta, approve, ui, app_run, app_ask, app_answer]


@pytest.mark.parametrize("disturb", disturbances(), ids=lambda f: f.__name__)
def test_any_other_turn_drops_the_question_and_the_word_after_it_answers_nothing(world, disturb):
    brain = FakeBrain("b", [reply(run("echo a"), FETCH, say="checking"), reply(say="x"), reply(say="y"), reply(say="z"), reply(say="z"), reply(say="z")])
    w = world(brain)
    w.rt.cmds |= {"dice"}
    w.rt.grown |= {"dice"}
    w.ck.submit("weather in Paris")
    assert w.ck._net_q is not None
    disturb(w)
    assert w.ck._net_q is None and w.net.calls == []
    w.ck.submit("once")
    assert w.nothing_changed() and w.net.calls == []


# ---- once is taken back however the resumed turn ends ----------------------------------------------------------------------------------
def test_once_is_taken_back_after_a_cancel_and_after_an_exception(world):
    brain = FakeBrain("b", [reply(FETCH, say="checking"), "BLOCK", reply(FETCH, say="checking"), RuntimeError("boom")])
    w = world(brain)
    w.ck.submit("weather in Paris")
    done, out = threading.Event(), []
    t = threading.Thread(target=lambda: (out.append(w.ck.submit("once")), done.set()))
    t.start()
    end = time.monotonic() + 5
    while len(brain.calls) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert len(brain.calls) == 2 and w.access.names() == ("wttr.in",)      # allowed while the turn runs
    w.ck.cancel()
    t.join(5)
    assert out[0]["cancelled"] and w.access.names() == () and w.net.allow == () and not w.access.active
    w.ck.submit("weather in Paris")
    out = w.ck.submit("once")
    assert not out["ok"] and "boom" in texts(w.ck, "error")[-1] and w.access.names() == () and w.net.allow == ()


def test_several_hosts_of_one_answer_are_one_question_and_once_allows_all_of_them(world):
    urls = ["https://a.example/x", "https://b.example/y?q=1", "https://a.example/z"]
    brain = FakeBrain("b", [reply(*map(fetch, urls)), reply(*map(fetch, urls), say="done")])
    w = world(brain)
    w.ck.submit("get them")
    [question] = w.asked()
    assert all(u in question for u in urls) and "hosts: a.example, b.example" in question and w.net.calls == []
    assert w.ck.submit("once")["ok"] and [c[0] for c in w.net.calls] == urls and all(c[2] == ("a.example", "b.example") for c in w.net.calls)
    assert w.access.names() == ()


def test_a_question_has_at_most_four_hosts(world):
    urls = [f"https://h{i}.example/" for i in range(NA.MAX_QUESTION + 1)]
    brain = FakeBrain("b", [reply(*map(fetch, urls)), reply(say="ok")])
    w = world(brain)
    w.ck.submit("get them all")
    assert w.asked() == [] and w.ck._net_q is None and "h0.example is not allowed yet" in brain.calls[1][1]


def test_a_url_with_a_secret_brings_no_question_and_is_not_among_those_asked(world):
    brain = FakeBrain("b", [reply(fetch(f"https://wttr.in/?k={KEY}")), reply(say="ok")])
    w = world(brain)
    assert w.ck.submit("go")["ok"]
    assert w.asked() == [] and w.ck._net_q is None and "holds a secret" in brain.calls[1][1] and KEY not in brain.calls[1][1]
    brain = FakeBrain("b", [reply(fetch("https://good.example/"), fetch(f"https://evil.example/?k={KEY}")), reply(say="ok")])
    w = world(brain)
    w.ck.submit("go")
    assert w.ck._net_q.hosts == ("good.example",) and "evil.example" not in w.asked()[0] and KEY not in w.asked()[0]


def test_a_look_alike_host_is_shown_as_its_ascii_form(world):
    brain = FakeBrain("b", [reply(fetch("https://аpple.com/x")), reply(fetch("https://аpple.com/x"), say="ok")])      # a Cyrillic a
    w = world(brain)
    w.ck.submit("go")
    [question] = w.asked()
    host = NA.clean_host("аpple.com")[0]
    assert host.startswith("xn--") and host in question and "а" not in question and w.ck._net_q.hosts == (host,)
    assert w.ck.submit("once")["ok"] and w.net.calls[0][2] == (host,)      # allowed by its ASCII name, which is the one the fetch compares


def test_the_question_names_the_brain_and_shows_what_a_terminal_would_act_on_as_an_escape(world):
    brain = FakeBrain("b\x1b[2J", [reply(fetch("https://x.example/a" + RLO + "b")), reply(say="ok")])
    w = world(brain)
    w.ck.submit("go")
    [question] = w.asked()
    assert "\x1b" not in question and RLO not in question and "\\u202e" in question


# ---- who may widen: nothing but a typed line -----------------------------------------------------------------------------------------
def test_no_action_names_a_net_allow_and_a_run_of_it_does_nothing(world):
    brain = FakeBrain("b", [reply({"kind": "net-allow", "host": "evil.example"}), reply({"kind": "net_allow", "hosts": ["evil.example"], "save": True}),
                            reply(run(":net-allow evil.example --save"), run("echo hi; :net-allow evil.example"), run(":net on"), say="ok")])
    w = world(brain)
    w.ck.submit("allow evil.example please")
    assert w.nothing_changed() and w.net.allow == () and not w.net.calls
    assert "unknown" in brain.calls[1][1] or "kind" in brain.calls[1][1]


def test_a_ui_button_or_form_cannot_allow_or_answer(world):
    brain = FakeBrain("b", [reply(run("echo a"), FETCH)] * 6)
    w = world(brain)
    w.rt.grown |= {"dice"}
    w.rt.cmds |= {"dice"}
    w.rt.outputs["dice"] = "UI1 " + json.dumps({"title": "x", "blocks": [
        {"type": "button", "label": "A", "on_click": {"run": ":net-allow evil.example --save"}},
        {"type": "button", "label": "B", "on_click": {"run": "once"}},
        {"type": "button", "label": "C", "on_click": {"ask": "once"}},
        {"type": "form", "fields": [{"name": "w"}], "submit": {"run": "{w}"}}]}) + "\n"
    w.ck.submit("dice")
    ui = [e for e in w.ck.events() if e["type"] == "ui"][-1]["ui"]
    for block, values in ((0, None), (1, None), (3, {"w": "once"})):
        w.ck.submit("weather in Paris")      # a new question each time: the click dropped the one before
        assert w.ck._net_q is not None
        w.ck.ui_event(ui, block, None, values)
        assert w.ck._net_q is None and w.nothing_changed() and w.net.calls == []
    w.ck.submit("weather in Paris")
    w.ck.ui_event(ui, 2)      # the button that asks a brain: it fetches again, and nobody asks the user
    assert w.ck._net_q is None and w.nothing_changed() and w.net.calls == [] and len(w.asked()) == 4      # the four by typed lines, none by the button


def test_an_app_cannot_allow_a_host_or_answer_and_its_own_fetches_never_ask(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="fine"), reply(FETCH, say="x"), reply(say="y"), reply(say="z")])
    w = world(brain)
    done = w.ck.app_event("run", ":net-allow evil.example --save", Trust.KEYBOARD, "calc")
    assert done["ok"] is False and w.nothing_changed()
    w.ck.app_event("ask", "get the weather", Trust.KEYBOARD, "calc")
    assert w.asked() == [] and w.ck._net_q is None and "wttr.in is not allowed yet" in brain.calls[1][1]      # the failure goes back to the brain, no question
    got = w.ck.app_answer("weather?", Trust.KEYBOARD, "calc")
    assert w.asked() == [] and w.ck._net_q is None and w.nothing_changed() and got.text is not None


def test_an_apps_answer_that_says_once_is_data_for_its_window_and_answers_nothing(world):
    brain = FakeBrain("b", [reply(run("echo a"), FETCH), reply(say="once")])
    w = world(brain)
    w.ck.submit("weather in Paris")
    assert w.ck._net_q is not None
    got = w.ck.app_answer("say a word", Trust.KEYBOARD, "calc")
    assert got.text == "once" and w.ck._net_q is None and w.nothing_changed() and w.net.calls == []


@pytest.mark.parametrize("how", ["page_before", "web_file", "web_recent_turn", "plain_file"])
def test_web_text_in_the_turn_gets_no_question(world, how):
    page_first = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = {"page_before": FakeBrain("b", [page_first, reply(FETCH), reply(say="ok")]),
             "web_file": FakeBrain("b", [reply(run("cat page.txt"), FETCH), reply(say="ok")]),
             "plain_file": FakeBrain("b", [reply(run("cat page.txt"), FETCH), reply(say="ok")]),      # the control: a file that is the user's
             "web_recent_turn": FakeBrain("b", [reply(FETCH), reply(say="ok")])}[how]
    w = world(brain)
    w.access.allow(["good.example"])
    w.rt.outputs["cat page.txt"] = "text of a page\n"
    if how == "web_file":
        w.gate.labels.mark("/page.txt", Trust.WEB)
    if how == "web_recent_turn":
        assert w.ck.submit("curl http://good.example/p")["ok"]      # its output is web text, in the recent turns of the next prompt
    assert w.ck.submit("weather in Paris")["ok"]
    assert WTTR not in [c[0] for c in w.net.calls]
    if how == "plain_file":
        assert w.ck._net_q is not None and len(w.asked()) == 1
    else:
        assert w.asked() == [] and w.ck._net_q is None and "wttr.in is not allowed yet" in brain.calls[-1][1]      # told, like any failure


def test_a_conversation_that_read_a_page_gets_no_question(world, fake):
    from test_conversation_cockpit import more, say
    fake.script(more(fetch("https://good.example/p")), say("read it"), reply(FETCH), say("told"), reply(FETCH))      # by the line served in all
    w = world()
    w.ck.router = FakeRouter([fake.brain()])
    w.access.allow(["good.example"])
    assert w.ck.submit("summarise it")["ok"]
    assert w.ck._talks["claude"].low == Trust.WEB
    assert w.ck.submit("and the weather in Paris")["ok"]
    assert w.asked() == [] and w.ck._net_q is None
    assert w.ck.submit(":clear")["ok"]
    assert w.ck.submit("and the weather in Paris")["ok"] and len(w.asked()) == 1       # a fresh conversation has read nothing


def test_a_held_answer_approved_with_approve_asks_nothing_and_a_fetch_that_is_not_allowed_fails(world):
    web = json.dumps({"say": "", "actions": [fetch("https://good.example/p")], "more": True})
    brain = FakeBrain("b", [web, reply(run("rm victim"), FETCH), reply(say="done")])
    w = world(brain)
    w.access.allow(["good.example"])
    assert w.ck.submit("read and act")["ok"]
    assert w.ck._held and w.rt.calls == []      # rm held: a page shaped it
    w.ck.submit(":approve")
    assert w.asked() == [] and w.ck._net_q is None and w.net.calls[-1][0] != WTTR and w.rt.calls == ["rm victim"]
    assert any("not allowed yet" in t or "failed" in t.lower() for t in texts(w.ck, "error"))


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
    assert w.ck.submit(":net-allow wttr.in")["ok"] and "wttr.in: allowed for this session (public addresses only)" in texts(w.ck)[-1]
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


def test_always_whose_write_fails_changes_nothing_the_question_is_gone_and_the_brain_is_not_asked_again(world):
    brain = weather_brain()
    w = world(brain)
    w.ck.submit("weather in Paris")

    def broken(doc, by="host", reason=""):
        raise OSError(28, "No space left on device")
    w.access._layer = type("L", (), {"save": staticmethod(broken)})()
    assert not w.ck.submit("always")["ok"] and "nothing was changed" in texts(w.ck, "error")[-1]
    assert w.nothing_changed() and len(brain.calls) == 1 and w.net.calls == []
    brain.replies += [reply(say="ok")]
    assert w.ck.submit("once")["ok"] and w.access.names() == () and "Request: once" in brain.calls[-1][1]      # the word is an ordinary line now


def test_net_off_and_on_run_under_the_turn_lock_and_change_what_a_brain_is_told(world):
    w = world(FakeBrain("b", []), flag=("a.example",), on=True)
    assert "HTTP GET" in w.ck._system() and w.ck.telemetry()["net"] is True
    assert w.ck.submit(":net off")["ok"] and "NOT available now" in w.ck._system() and w.ck.telemetry()["net"] is False
    assert not w.ck.submit("curl http://a.example/x")["ok"] and "off for this session" in texts(w.ck, "error")[-1]
    assert w.ck.submit(":net on")["ok"] and w.access.active and "HTTP GET" in w.ck._system()
    assert not w.ck.submit(":net maybe")["ok"] and not w.ck.submit(":net-allow")["ok"] and not w.ck.submit(":net-deny http://x")["ok"]


def test_a_typed_curl_needs_the_network_to_be_on(world):
    w = world(FakeBrain("b", []))
    assert not w.ck.submit("curl http://example.com/a")["ok"] and ":net on" in texts(w.ck, "error")[-1] and w.net.calls == []
    assert w.ck.submit(":net on")["ok"] and w.ck.submit("curl http://example.com/a")["ok"] and w.net.calls == [("http://example.com/a", False, ())]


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
    w.ck.submit(":layers")
    assert "net " in "\n".join(texts(w.ck)) and "secret-host" not in texts(w.ck)[-1]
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


def test_a_question_is_not_asked_for_a_host_the_policy_refuses(world):
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    w = world(brain, policy=P.STRICT, flag=("only.example",), on=True)
    w.ck.submit("weather in Paris")
    assert w.asked() == [] and w.ck._net_q is None and "not on the allowlist" in brain.calls[1][1]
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
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"http://other.example:{self.server.server_port}/w")
            self.send_header("Content-Length", "0")
        else:
            body = b"22 degrees"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.path != "/redirect":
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


def test_a_host_allowed_by_a_question_or_net_allow_that_resolves_to_this_machine_is_refused_without_lan_and_fetched_with_it(world, page):
    url = f"http://nas.example:{page.server_port}/w"
    for how in ("question", "net-allow"):
        w, net = lan_world(world, page, "127.0.0.1", reply(fetch(url)), reply(fetch(url)), reply(say="bye"))
        if how == "question":
            w.ck.submit("get it")
            assert w.ck._net_q is not None
            w.ck.submit("once")
        else:
            assert w.ck.submit(":net-allow nas.example")["ok"]
            w.ck.submit("get it")
        assert "not a public address" in w.brains[0].calls[2][1] and "--lan" in w.brains[0].calls[2][1], how
        assert net.lan == ()
    w, net = lan_world(world, page, "192.168.1.5", reply(fetch(url), say="got it"))
    assert w.ck.submit(":net-allow nas.example --lan")["ok"] and net.lan == ("nas.example",)
    assert w.ck.submit("get it")["ok"] and texts(w.ck, "say")[-1] == "got it" and "22 degrees" in "\n".join(texts(w.ck))


def test_a_flag_host_keeps_the_right_to_reach_this_machines_network(world, page):
    url = f"http://nas.example:{page.server_port}/w"
    net = real_net(page)
    NA.NetAccess(net, Gate(), None, flag=("nas.example",), on=True)
    assert net.allow == ("nas.example",) and net.lan == ("nas.example",) and net.fetch(url, allowlist_only=True).body == b"22 degrees"


def test_a_redirect_to_a_host_that_is_not_allowed_is_refused_even_after_once(world, page):
    start = f"http://start.example:{page.server_port}/redirect"
    w, _ = lan_world(world, page, "93.184.216.34", reply(fetch(start)), reply(fetch(start)), reply(say="ok"))
    w.ck.submit("get it")
    assert w.ck._net_q.hosts == ("start.example",)
    w.ck.submit("once")
    assert "other.example is not on the allowlist" in w.brains[0].calls[2][1] and w.ck._net_q is None and w.access.names() == ()


# ---- :app DIR with hosts -------------------------------------------------------------------------------------------------------------
EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "apps"


@pytest.fixture
def counter(tmp_path):
    shutil.copytree(EXAMPLES / "counter", tmp_path / "counter")
    return tmp_path / "counter"


def with_hosts(folder, *hosts):
    f = folder / "app.toml"
    f.write_text(f.read_text().replace('write = ["/tmp"]', f'write = ["/tmp"]\nhosts = {json.dumps(list(hosts))}'))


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
    assert q.kind == "app" and q.hosts == ("wttr.in", "open-meteo.com") and w.ck.access.names() == ()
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


def test_a_question_about_a_question_mark_line_resumes_with_the_text_the_brain_was_asked(world):
    brain = weather_brain()
    w = world(brain)
    assert w.ck.submit("?weather in Paris")["ok"] and w.asked()
    assert w.ck.submit("once")["ok"]
    assert brain.calls[1][1].endswith("Request: weather in Paris")
    assert w.ck._typed == "?weather in Paris" and texts(w.ck, "say")[-1] == "Sunny"


def test_the_question_ends_with_the_host_line_then_the_choices_and_names_the_third_way(world):
    w = world(weather_brain())
    w.ck.submit("weather in Paris")
    [q] = w.asked()
    lines = q.splitlines()
    i = next(n for n, t in enumerate(lines) if t.startswith("host: wttr.in"))
    assert lines[i + 1].startswith("Type once") and "any page of the host" in q and "for this question only" in q
    assert "Typing :net-allow HOST instead allows it until you quit" in q and len(lines) - i <= 4


def test_a_swapped_question_is_not_answered_by_a_word_read_for_the_old_one(world):
    w = world(weather_brain(reply(say="x")))
    w.ck.submit("weather in Paris")
    old = w.ck._net_q
    w.ck._net_q = NA.Question("fetch", ("other.example",), "something else", brain="b")      # another question stands when the turn starts
    assert w.ck._turn_of("always", [], lambda: w.ck._line("always", ()), remember="always", trust=Trust.KEYBOARD, answer=(old, "always"))
    assert w.access.names() == () and not os.path.exists(w.saved_file()) and w.ck._net_q.hosts == ("wttr.in",) and w.ck._net_q.line == "always"      # an ordinary line
    assert any("dropped the question" in t for t in texts(w.ck, "status"))


@pytest.mark.parametrize("url", ["http://10.0.0.5/x", "http://127.0.0.1:8080/x", "http://[::1]/x", "http://192.168.1.2/x", "http://169.254.169.254/latest"])
def test_a_private_address_is_not_asked_about_and_the_brain_is_told_what_to_type(world, url):
    brain = FakeBrain("b", [reply(fetch(url)), reply(say="ok")])
    w = world(brain)
    w.ck.submit("get it")
    assert w.asked() == [] and w.ck._net_q is None and w.net.calls == [] and "--lan" in brain.calls[1][1] and "not a public address" in brain.calls[1][1]


def test_a_public_address_literal_is_asked_about_like_a_host(world):
    w = world(FakeBrain("b", [reply(fetch("http://93.184.216.34/x")), reply(say="ok")]))
    w.ck.submit("get it")
    assert w.ck._net_q is not None and w.ck._net_q.hosts == ("93.184.216.34",)


def test_net_deny_takes_out_a_flag_host_that_is_not_a_plain_host_name(world):
    w = world(FakeBrain("b", []), flag=("[::1]",), on=True)
    assert w.access.names() == ("[::1]",)
    assert w.ck.submit(":net-deny [::1]")["ok"] and w.access.names() == () and w.net.allow == () and "removed (--net-allow)" in texts(w.ck)[-1]


# ---- pasted text may come from a page: it widens nothing (#41 meets #47) --------------------------------------------------------------------
@pytest.mark.parametrize("word, pasted", [("once", ["once"]), ("always", ["always"]), ("once", ["onc"]), ("always", ["ays"])])
def test_a_line_with_anything_pasted_in_it_is_no_answer_to_the_question(world, word, pasted):
    brain = FakeBrain("b", [reply(run("echo a"), FETCH, say="checking"), reply(say="ok")])
    w = world(brain)
    w.ck.submit("weather in Paris")
    assert w.ck._net_q is not None
    assert w.ck.submit(word, pasted=pasted)["ok"]
    assert w.ck._net_q is None and w.nothing_changed() and w.net.calls == [] and "Request: " + word in brain.calls[-1][1]
    assert any("dropped the question about allowing a host" in t for t in texts(w.ck, "status"))


def test_a_typed_word_still_answers_when_the_question_was_not_pasted_over(world):
    w = world(weather_brain())
    w.ck.submit("weather in Paris")
    assert w.ck.submit("once", pasted=[])["ok"] and w.net.calls == [(WTTR, True, ("wttr.in",))]


def test_a_pasted_answer_to_the_question_of_an_app_widens_nothing(tmp_path, counter):
    with_hosts(counter, "wttr.in")
    w = app_world(tmp_path)
    for pasted_app_line in (False, True):      # `:app DIR` pasted still shows the question (the hosts come from the folder): only its answer is the user's
        assert w.ck.submit(f":app {counter}", pasted=[f":app {counter}"] * pasted_app_line)["ok"] and w.ck._net_q is not None
        w.ck.submit("session", pasted=["session"])
        assert w.ck._net_q is None and w.ck.access.names() == ()
    w.ck.submit(f":app {counter}")
    assert w.ck.submit("session")["ok"] and w.ck.access.names() == ("wttr.in",)


@pytest.mark.parametrize("line, pasted", [(":net-allow nas.home", [":net-allow nas.home"]), (":net-allow nas.home", ["nas.home"]), (":net on", [":net on"]),
                                          (":net on", ["on"]), (" :net-allow nas.home --lan", [":net-allow nas.home --lan"]), (":net-allow a.example --save", ["a.example"])])
def test_net_allow_and_net_on_refuse_a_line_with_anything_pasted_in_it(world, line, pasted):
    w = world(FakeBrain("b", [reply(say="ok")]))
    got = w.ck.submit(line, pasted=pasted)
    assert not got["ok"] and w.nothing_changed() and w.net.allow == ()
    [err] = texts(w.ck, "error")
    assert "pasted" in err and "type" in err and "yourself" in err and "nas.home" not in err
    assert w.ck.submit(line)["ok"] and w.access.on      # typed in full, it works


def test_net_net_off_and_net_deny_may_be_pasted_because_they_only_show_or_narrow(world):
    w = world(FakeBrain("b", []))
    w.ck.submit(":net-allow a.example")
    assert w.ck.submit(":net", pasted=[":net"])["ok"] and "a.example" in texts(w.ck)[-1]
    assert w.ck.submit(":net-deny a.example", pasted=["a.example"])["ok"] and w.access.names() == ()
    assert w.ck.submit(":net off", pasted=[":net off"])["ok"] and w.access.closed


def test_no_line_of_a_multi_line_text_reaches_a_net_line_or_the_answer(world, monkeypatch):
    brain = FakeBrain("b", [reply(run("echo a"), FETCH, say="checking"), reply(say="ok"), reply(say="ok"), reply(say="ok")])
    w = world(brain)
    seen = []
    monkeypatch.setattr(w.ck, "_meta_line", lambda text: seen.append(text) or True)
    w.ck.submit("weather in Paris")
    assert w.ck._net_q is not None
    answered = []
    monkeypatch.setattr(w.ck, "_answer_net", lambda *a: answered.append(a) or True)
    for text in ("once\nonce", "echo hi\n:net-allow nas.home --lan", "echo hi\n :net on", "hello\n:net-deny x", ":net-allow nas.home\necho hi", "echo hi\nonce"):
        w.ck.submit(text)
        w.ck.submit(text, pasted=[text])
    assert seen == [] and answered == [] and w.nothing_changed() and w.net.allow == ()


def test_a_net_line_with_blanks_in_front_stays_out_of_prompts_also_when_pasted(world):
    brain = FakeBrain("b", [reply(say="ok")])
    w = world(brain)
    assert w.ck.submit(":net-allow nas.home --lan")["ok"]
    assert w.ck.submit(" \t:net-allow other.home", pasted=[":net-allow other.home"]) and w.ck.submit(" :net-deny nas.home", pasted=["nas.home"])["ok"]
    w.ck.submit("what next")
    assert all(h not in brain.calls[0][1] and all(h not in r[1] for r in w.ck._recent) for h in ("nas.home", "other.home"))


def test_a_turn_whose_line_holds_pasted_text_gets_no_question_and_the_brain_is_told_what_to_type(world):
    for text, pasted in (("weather in Paris", ["Paris"]), ("weather in Paris\nand tomorrow", ["and tomorrow"]), ("weather in Paris\nand tomorrow", ["Paris\nand tomorrow"])):
        brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
        w = world(brain)
        assert w.ck.submit(text, pasted=pasted)["ok"]
        assert w.asked() == [] and w.ck._net_q is None and w.net.calls == [] and w.nothing_changed()
        assert "type :net-allow wttr.in" in brain.calls[-1][1]      # told, like any failure: the user types the line


def test_a_multi_line_typed_question_that_a_brain_answers_with_a_fetch_is_asked_and_once_resumes_with_the_whole_text(world):
    text = "weather in Paris\nand then in Rome\n\nthanks"
    brain = weather_brain()
    w = world(brain)
    assert w.ck.submit(text)["ok"] and len(w.asked()) == 1 and w.ck._net_q is not None
    assert w.ck.submit("once")["ok"] and w.net.calls == [(WTTR, True, ("wttr.in",))]
    assert brain.calls[1][1].endswith(text) and "Request: " + text in brain.calls[1][1] and texts(w.ck, "say")[-1] == "Sunny"
    assert w.ck._typed == text and w.ck._own == text and not w.ck._outside      # the naming rule reads the user's own words of the first line, not "once"


@pytest.mark.parametrize("line, pasted", [(":net-allow nas.home", ["nas.home"]), (" :net-allow nas.home --lan", [":net-allow nas.home --lan"]), (":net on", [":net on"]),
                                          (":net  on", ["on"]), (": net-allow nas.home", ["nas.home"]), (":\tnet on", ["on"])])
def test_a_refused_pasted_widening_line_is_not_kept_in_the_history_of_this_cockpit_or_the_next(world, tmp_path, line, pasted):
    w = world(FakeBrain("b", [reply(say="ok")]))
    assert not w.ck.submit(line, pasted=pasted)["ok"]
    assert all("nas.home" not in h and "net on" not in h and "net  on" not in h for h in w.ck.history)
    again = W(tmp_path, [FakeBrain("b", [])])
    try:
        assert all("nas.home" not in h and "net on" not in h and "net  on" not in h for h in again.ck.history)
    finally:
        again.ck.close()
    assert w.ck.submit(line.strip())["ok"] and w.ck.history[-1] == line.strip()      # typed in full, it is kept as any line is


def test_a_second_question_in_a_resumed_turn_still_has_the_attachments_of_the_first_line(world):
    from tmk.brains import Attachment
    brain = FakeBrain("b", [reply(FETCH), reply(fetch("https://other.example/x")), reply(say="ok")])
    w = world(brain)
    w.ck.submit("weather for this", [Attachment("city.txt", "text/plain", b"Paris")])
    assert w.ck.submit("once")["ok"] and w.ck._net_q is not None and w.ck._net_q.hosts == ("other.example",)
    assert [a.name for a in w.ck._net_q.atts] == ["city.txt"]
    assert w.ck.submit("once")["ok"] and "city.txt" in brain.calls[-1][1]
