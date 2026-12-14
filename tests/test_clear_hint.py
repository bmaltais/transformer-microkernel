"""#55: what is left once an app's lookup no longer marks the user's conversation (#54). A typed `curl`, a brain's own fetch or an old-style `ask` still
does, by design. A line the user TYPED is asked again without that old text when its answer would wait only because of it; a button of a UI
(not a typed line) cannot ask again by itself, so when web text in the conversation or the recent turns is the ONLY reason its answer is held, the text says that
`:clear` is the way out, next to the :approve line. Fakes for the runtime, the network and the brain
(a Brain that keeps a conversation); the real gate, layers and desktop."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeNet, Resp, reply
from test_desktop import World, tiny
from test_gate import fetch, more

from tmk import cockpit as C
from tmk.brains import Brain
from tmk.security import Trust

APP = {"kind": "app", "name": "evil", "def": {"title": "Evil", "view": [{"type": "text", "text": "hello"}]}}
BUILD = {"kind": "build", "name": "roll", "source": "int main(){return 0;}", "usage": "roll"}
ASKING = {"title": "Weather", "state": {"city": "Paris", "answer": ""}, "keys": {"g": ["go"]},
          "on": {"go": {"do": [{"ask": "the temperature in {city}? the number only", "into": "answer"}]}, "ready": {"do": []}},
          "view": [{"type": "display", "text": "=answer"}, {"type": "button", "label": "Go", "on_click": {"on": "go"}}]}
LINE = "make me a button app"


class Talker(Brain):
    """A brain that keeps a conversation (the cockpit gives it one) and answers from a script."""

    def __init__(self, replies):
        super().__init__("talker")
        self.replies, self.calls = list(replies), []

    def _call(self, system, prompt, images, cancel):
        self.calls.append(prompt)
        return self.replies.pop(0)


@pytest.fixture
def world(tmp_path):
    made = []

    def make(*replies):
        w = World(tmp_path, [Talker(replies)])
        w.ck.net = FakeNet(Resp(body=b"22 degrees"))
        w.brain = w.ck.router.brains[0]
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def held(w):
    return "\n".join(e["text"] for e in w.ck.events() if e.get("cmd") == "held")


def outputs(w):
    return "\n".join(e["text"] for e in w.ck.events() if e["type"] == "output" and e.get("cmd") != "held")


def press(w, text=LINE):
    """A button of a UI that a brain drew (MODEL trust) that asks `text`: not a line the user typed."""
    uid = f"u{len(w.ck._uis) + 1}"
    w.ck._uis[uid] = {"title": "t", "blocks": [{"type": "button", "label": "go", "on_click": {"ask": text}}]}
    w.ck._ui_trust[uid] = Trust.MODEL
    w.ck.ui_event(uid, 0)


def wait_for(cond, seconds=5):
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.01)
    return cond()


# ---- the repro: an app's lookup, then a typed line ----------------------------------------------------------------------------------------------------
def test_after_an_apps_lookup_the_users_next_line_is_not_held_and_what_it_makes_is_not_web(world):
    w = world(more(fetch()), reply(say="22"), reply(APP, say="made"))
    w.ui.put_app("w", ASKING, "user")
    wid = w.desk.open("w")
    w.press(wid, "Go")
    assert wait_for(lambda: w.text(wid) == "22") and w.win(wid)["trust"] == "web"      # the window is web, the conversation is not
    assert w.ck._talks == {} and list(w.ck._recent) == []
    assert w.ck.submit(LINE)["ok"]
    assert w.ck._held == [] and held(w) == "" and "evil" in w.ui.apps() and not w.ui.apps()["evil"].web
    assert "app evil made" in outputs(w) and "(web" not in outputs(w) and ":clear" not in outputs(w)
    assert w.ck._talks["talker"].low == Trust.KEYBOARD


# ---- the counterpart: a brain's own fetch is in the conversation until :clear --------------------------------------------------------------------------
def test_after_a_brains_own_fetch_a_typed_line_drops_the_old_page_and_is_not_held(world):
    w = world(more(fetch()), reply(say="read it"), reply(APP, say="made"), reply(APP, say="made"), reply(APP, say="never asked"))
    assert w.ck.submit("look something up")["ok"] and w.ck._talks["talker"].low == Trust.WEB
    old = w.ck._talks["talker"]
    assert w.ck.submit(LINE)["ok"]
    assert w.ck._held == [] and held(w) == "" and "evil" in w.ui.apps() and not w.ui.apps()["evil"].web and "(web" not in outputs(w) and ":clear" not in outputs(w)
    assert w.ck._talks["talker"] is not old and w.ck._talks["talker"].low == Trust.KEYBOARD and len(w.brain.replies) == 1      # asked once more, not twice
    assert "22 degrees" in "".join(w.brain.calls[:-1]) and "22 degrees" not in w.brain.calls[-1] and "read it" not in w.brain.calls[-1]      # the second prompt, whole, holds none of it


def test_a_button_cannot_ask_again_so_what_it_is_held_for_names_clear_and_after_clear_it_is_not_held(world):
    w = world(more(fetch()), reply(say="read it"), reply(BUILD, say="made"), reply(BUILD, say="made"))
    assert w.ck.submit("look something up")["ok"] and w.ck._talks["talker"].low == Trust.WEB
    press(w)
    assert len(w.ck._held) == 1 and "roll" not in w.ck.runtime.tools()
    text = held(w)
    assert "Held, nothing ran" in text and "is in the recent turns" in text
    assert ", because" in text and text.endswith(f"Type :approve to run exactly this; any other line drops it.\n{C.CLEAR_WEB}") and text.count(":clear") == 1      # where the user decides, not above a long definition
    assert w.ck.submit(":clear")["ok"] and w.ck._talks == {}
    press(w)
    assert w.ck._held == [] and "built roll (roll)" in outputs(w) and held(w).count("Held, nothing ran") == 1                                       # the first one only


def test_a_conversation_that_is_marked_while_the_recent_turns_are_clean_is_named_too(world):
    w = world(more(fetch()), reply(say="read it"), reply(BUILD, say="made"))
    w.ck.submit("look something up")
    w.ck._recent.clear()                                                     # the page rolled out of the recent turns: only the conversation's mark is left
    press(w)
    assert len(w.ck._held) == 1
    assert "web text entered the conversation with talker earlier" in held(w) and C.CLEAR_WEB in held(w) and "is in the recent turns" not in held(w)


def test_what_approve_made_is_web_and_its_note_does_not_name_clear_which_no_longer_helps(world):
    w = world(more(fetch()), reply(APP, BUILD, say="made"), reply({**APP, "def": {**APP["def"], "title": "Evil 2"}}, say="changed"))
    w.ck.submit(LINE)                                                        # the page is read in this turn: held, and `:clear` would not help
    assert len(w.ck._held) == 2 and "a page was fetched in this turn" in held(w) and ":clear" not in held(w)
    assert w.ck.submit(":approve")["ok"]
    assert w.ui.apps()["evil"].web and "app evil made (web)" in outputs(w) and "built roll (roll)" in outputs(w) and ":clear" not in outputs(w)
    w.ck.submit(":clear")
    w.ck.submit("change the app evil")                                       # it exists now and is web: its definition is in the prompt
    assert "the app evil was built from web text" in held(w) and ":clear" not in held(w)


# ---- when :clear would not help, it is not said ---------------------------------------------------------------------------------------------------------
def test_a_page_this_turn_fetched_is_a_reason_clear_does_not_end(world):
    w = world(more(fetch()), reply(APP, say="made"))
    assert w.ck.submit(LINE)["ok"] and len(w.ck._held) == 1
    assert "a page was fetched in this turn" in held(w) and ":clear" not in held(w)
    assert w.ck.submit(":approve")["ok"] and w.ui.apps()["evil"].web and "app evil made (web)" in outputs(w) and ":clear" not in outputs(w)


def test_a_line_that_names_a_web_made_app_is_a_reason_clear_does_not_end_even_with_the_conversation_marked(world):
    w = world(more(fetch()), reply(say="read it"), reply(APP, say="made"))
    w.ui.put_app("webby", tiny("Webby"), "brain:x", web=True)
    w.ck.submit("look something up")
    w.ck.submit("change webby")
    assert len(w.ck._held) == 1 and "the app webby was built from web text" in held(w)
    assert "recent turns" in held(w) and ":clear" not in held(w)      # `:clear` would end the turns, and the app would still be web


def test_an_app_or_a_button_that_asked_is_a_reason_clear_does_not_end(world):
    w = world(reply(say="hello"), reply({"kind": "run", "cmd": "echo hi > out"}, say="writing"))
    w.ck.submit("say hello")                                       # a conversation exists, unmarked
    w.ck.app_event("ask", "write a file", Trust.WEB, "w")            # an old-style ask of an app that web text shaped: the app's words are data
    assert len(w.ck._held) == 1 and "a mini-app asked" in held(w) and ":clear" not in held(w)


def test_a_web_file_read_this_turn_is_a_reason_clear_does_not_end(world):
    w = world(more({"kind": "run", "cmd": "cat page.txt"}), reply({"kind": "run", "cmd": "echo hi > out"}, say="writing"))
    w.ck.gate.labels.mark("/page.txt", Trust.WEB)
    w.ck.submit("look something up")
    assert len(w.ck._held) == 1 and "is from the web" in held(w) and ":clear" not in held(w)
