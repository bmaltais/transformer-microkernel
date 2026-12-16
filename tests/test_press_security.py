# ruff: noqa: F811 - a fixture imported from another test file is named again as the argument that asks for it
"""A brain presses a face: what the server lets through (roadmap 3b, AGENTS.md rule 16). A call or set that a face makes while a brain's `use` presses it is tagged with the press's token and
runs at that turn's trust; the token is good for the one open press of that window, that face and that epoch, for a few calls, and not after the answer. The page is played by a thread here
(it reports what it drew, answers a `press` message as the bridge does), so no browser is needed: the browser's side is in tests/test_desk_press.py. A use presses the test window it
opens beside the person's own (`Desktop.using`): the page draws that one, and answers about it."""
import contextlib
import secrets
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_desktop import world  # noqa: F401 - the fixture
from test_webui import home, post  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from test_webui_desktop import site  # noqa: F401 - the fixture

from tmk import appspec, desktop
from tmk.security import Trust

SHOP = {"title": "Shop", "state": {"n": 0, "draft": ""}, "on": {"add": {"do": [{"set": {"n": "=n + 1"}}]}, "ship": {"do": [{"run": "echo shipped"}]}},
        "face": "<button data-call=add>Add</button><button data-call=ship>Ship</button>"}
BUTTONS = [{"k": "button", "l": "Add", "x": 0, "y": 0, "w": 50, "h": 20, "p": []}, {"k": "button", "l": "Ship", "x": 60, "y": 0, "w": 50, "h": 20, "p": []},
           {"k": "field", "l": "name", "x": 0, "y": 30, "w": 100, "h": 20, "p": []}]


class Page:
    """A page that draws one face and answers a brain's press: `acts(token)` is what the face does during it (a list of (route, body without win, epoch)), then it says `pressed`.
    Several pages may draw the same window (`pid` names each one, as the page's own random name does): a press is for the page whose report it was found in, the others ignore it."""

    def __init__(self, w, ui, name="shop", controls=BUTTONS, acts=None, ok=True, why="", pid=None, forge=None, gate=None, stale=0.0, answers=True):
        self.w, self.ui, self.name, self.controls, self.acts, self.ok, self.why = w, ui, name, controls, acts or [], ok, why
        self.answers = answers      # whether it answers a press
        self.forge, self.gate, self.stale, self.good_at = forge, gate, stale, 0.0      # a press for another page that this one tries to use; what this one waits for before it answers; a report that was in flight (made before the press) and lands first
        self.pid = pid or "page-" + secrets.token_hex(6)
        self.win = w.desk.open(name)
        self.sent, self.status, self.threads = [], [], []
        self.stop = w.desk.subscribe(self.hear, draws=True)
        self.report()

    def epoch(self, win=None):
        return self.w.win(win or self.win)["frame"]["face"]["epoch"]

    def report(self, win=None, after=""):
        win = win or self.win
        body = {"win": win, "rev": self.w.win(win)["frame"]["rev"], "page": self.pid, "after": after, "cols": 40, "rows": 12, "w": 320, "h": 200, "sw": 320, "sh": 200, "text": "Shop", "controls": self.controls, "errors": [],
                "look": {"r": 18, "ctl": 11, "ff": "Geist", "fs": 14, "ac": "#9b8cff", "bg": "transparent", "fg": "#f6f6f9", "gap": 12}}
        assert post(self.ui, "desk_seen", body)[0] == 200

    def hear(self, msg):
        if msg["type"] == "open" and msg["win"].get("test"):      # a test window opens: the page draws it and reports it
            t = threading.Thread(target=self.report, args=(msg["win"]["win"],), daemon=True)
            self.threads.append(t)
            t.start()
        if msg["type"] == "press":
            if msg["page"] == self.pid:
                self.sent.append(msg)
            if not self.answers:
                return
            if msg["page"] != self.pid and not self.forge:      # (a page that is not the one told to press does nothing: blocks.js `facePress`)
                return
            t = threading.Thread(target=self.answer if msg["page"] == self.pid else self.forge, args=(msg,) if msg["page"] == self.pid else (self, msg), daemon=True)
            self.threads.append(t)
            t.start()

    def answer(self, msg):
        win = msg["win"]      # (the test window, not the person's)
        epoch = self.epoch(win)
        if self.gate:
            assert self.gate.wait(5)
        for route, body in self.acts:
            self.status.append(post(self.ui, route, {"win": win, "epoch": epoch, "page": self.pid, **(body(msg["token"]) if callable(body) else {"press": msg["token"], **body})})[0])
        assert post(self.ui, "desk_pressed", {"win": win, "page": self.pid, "token": msg["token"], "ok": self.ok, "why": self.why})[0] == 200
        if self.stale:      # a report that was measured before the press and is still on its way: it does not say it follows the press
            self.report(win)
            time.sleep(self.stale)
        self.good_at = time.monotonic()
        with contextlib.suppress(StopIteration):      # (a page that answers after the use is over has no window to report)
            self.report(win, after=msg["token"])

    def done(self):
        for t in self.threads:
            t.join(5)
        self.stop()


def play(w, *lines, name="shop", trust=Trust.MODEL):
    with w.desk.using(name, trust, time.sleep) as use:
        got = appspec.play_lines(use, list(lines), use.wait)
    return got, use      # (`use.state` is what the test window held: the person's is never touched)


def state(w, name="shop"):
    """The person's window's state."""
    return w.desk._named(name).inst.state


def test_a_press_runs_the_faces_calls_and_sets_at_the_turns_trust_and_names_what_the_app_asks_for(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    page = Page(w, ui, acts=[("desk_set", {"values": {"draft": "milk"}}), ("desk_call", {"name": "add", "values": {}}), ("desk_call", {"name": "ship", "values": {}})])
    (right, of, wrong), use = play(w, "[Add] | ~ Shop", trust=Trust.WEB)
    page.done()
    assert (right, of, wrong) == (1, 1, []) and page.status == [200, 200, 200], (wrong, page.status)
    assert page.sent[0]["id"] == 0 and page.sent[0]["k"] == "button" and page.sent[0]["l"] == "Add" and "value" not in page.sent[0]
    assert use.state["n"] == 1 and use.state["draft"] == "milk" and state(w) == {"n": 0, "draft": ""}      # the test window's, not the person's
    assert appspec.did(use.named) == ["run echo shipped"] and [e.trust for e in use.named] == [Trust.WEB]      # named, not made, and at the turn's trust
    assert use.trust == Trust.WEB and w.desk._named("shop").inst.trust == Trust.LOCAL      # the test window was lowered with it: what the turn typed is no more than that; theirs was not
    page2 = Page(w, ui, acts=[("desk_call", {"name": "ship", "values": {}})])
    (_, _, wrong), use = play(w, "[Ship]")
    page2.done()
    assert wrong == [] and [e.trust for e in use.named][-1] == Trust.MODEL      # a test starts from their state, which the first one did not lower: at the turn's trust (rule 16, Trust), never the keyboard
    assert all(e.trust < Trust.KEYBOARD for e in use.named)


def test_a_field_is_given_its_value_and_a_label_in_any_case_finds_it(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    page = Page(w, ui, acts=[("desk_set", {"values": {"draft": "milk"}})])
    (_, _, wrong), use = play(w, "(NAME = milk)")
    page.done()
    assert wrong == [] and page.sent[0]["k"] == "field" and page.sent[0]["l"] == "name" and page.sent[0]["value"] == "milk" and use.state["draft"] == "milk" and state(w)["draft"] == ""


def test_a_token_that_is_made_up_reused_late_of_another_window_or_epoch_or_over_its_count_is_refused(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    w.ui.put_app("other", SHOP, "user")
    other = w.desk.open("other")
    page = Page(w, ui)
    add = lambda **more: lambda t: {"name": "add", "values": {}, "press": t, **more}      # a call of the face, tagged with the token it was given (or with `more`)
    page.acts = [("desk_call", add(press="forged-token-forged-token")),      # made up
                 ("desk_call", add(press="x" * 65)),      # not a token at all
                 ("desk_call", add(win=other, epoch=page.epoch(other))),      # the token of this window used for another: that one has no press open
                 ("desk_call", add(epoch=page.epoch() + 7)),      # of an epoch that is not the face's
                 ("desk_call", add()),      # the right one
                 ("desk_set", lambda t: {"values": {"draft": "x"}, "press": t}),      # a set is a call of the press too
                 *[("desk_call", add())] * desktop.PRESS_CALLS]      # past the count
    token = []
    answer = page.answer
    page.answer = lambda msg: (token.append(msg["token"]), answer(msg))
    (_, _, _), use = play(w, "[Add]")
    page.done()
    left = desktop.PRESS_CALLS - 2      # (the call and the set that were right have used two)
    assert page.status == [400] * 4 + [200] * 2 + [200] * left + [400] * 2, page.status      # PRESS_CALLS get through, the next ones do not
    assert use.state["n"] == 1 + left and use.state["draft"] == "x" and state(w, "other")["n"] == 0 and state(w)["n"] == 0
    for win in (page.win, other):      # the press is over: its token is of no use, to this window or any
        assert post(ui, "desk_call", {"win": win, "epoch": page.epoch(win), "name": "add", "values": {}, "press": token[0], "page": page.pid})[0] == 400
    assert post(ui, "desk_set", {"win": page.win, "epoch": page.epoch(), "values": {"draft": "late"}, "press": token[0], "page": page.pid})[0] == 400
    assert use.state["n"] == 1 + left and use.state["draft"] == "x"


def test_a_second_press_has_its_own_token_and_the_first_ones_is_refused_in_it(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    page = Page(w, ui)
    tokens = []
    page.acts = [("desk_call", lambda t: {"name": "add", "values": {}, "press": (tokens.append(t), tokens[0])[1]})]
    (_, _, wrong), use = play(w, "[Add]", "[Add]")
    page.done()
    assert wrong == [] and tokens[0] != tokens[1] and page.status == [200, 400] and use.state["n"] == 1


def test_a_tagged_call_with_no_use_open_or_after_the_wait_ran_out_is_refused_and_an_unanswered_press_says_so(site, monkeypatch):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    page = Page(w, ui)
    epoch = page.epoch()
    assert post(ui, "desk_call", {"win": page.win, "epoch": epoch, "name": "add", "values": {}, "press": "no-press-is-open-at-all", "page": page.pid})[0] == 400      # no `use` at all
    assert post(ui, "desk_pressed", {"win": page.win, "page": page.pid, "token": "no-press-is-open-at-all", "ok": True, "why": ""})[0] == 200      # (nothing waits for it)
    monkeypatch.setattr(desktop, "PRESS_WAIT", 0.3)
    page.answers = False      # a page that never answers
    (_, _, wrong), use = play(w, "[Add]")
    assert "was not pressed: no page answered" in wrong[0] and use.state["n"] == 0, wrong
    assert post(ui, "desk_call", {"win": page.win, "epoch": epoch, "name": "add", "values": {}, "press": page.sent[0]["token"], "page": page.pid})[0] == 400      # late
    page.done()


def test_the_page_can_say_the_press_failed_and_what_it_says_is_short_and_defanged(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    page = Page(w, ui, ok=False, why="it is covered \x1b[31m")
    (_, _, wrong), use = play(w, "[Add]")
    page.done()
    assert "was not pressed: it is covered \\x1b[31m" in wrong[0] and use.state["n"] == 0, wrong
    for body in ({"token": "t" * 20, "ok": "yes", "why": ""}, {"token": "t" * 20, "ok": True, "why": "x" * 101}, {"ok": True, "why": ""}, {"token": "t" * 65, "ok": True, "why": ""}, {"token": "t", "ok": True, "why": 3}):
        assert post(ui, "desk_pressed", {"win": page.win, "page": page.pid, **body})[0] == 400, body


def test_the_words_find_a_control_by_its_label_and_say_what_is_there_when_none_is_or_it_is_out_of_reach(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    controls = [*BUTTONS, {"k": "button", "l": "Add", "x": 0, "y": 40, "w": 50, "h": 20, "p": []}, {"k": "button", "l": "Cut", "x": 0, "y": 60, "w": 50, "h": 20, "p": [["cut", "5 px past the right"]]},
                {"k": "button", "l": "Under", "x": 0, "y": 80, "w": 50, "h": 20, "p": [["covered", "by div#x"], ["text", "needs 9 px, has 5"]]}, {"k": "button", "l": "Flat", "x": 0, "y": 90, "w": 50, "h": 0, "p": []},
                {"k": "text", "l": "Plain text", "x": 0, "y": 100, "w": 50, "h": 20, "p": []}, {"k": "tmk-switch", "l": "Dark", "x": 0, "y": 120, "w": 50, "h": 20, "p": [["text", "needs 9 px, has 5"]]}]
    page = Page(w, ui, controls=controls)
    (_, _, wrong), use = play(w, "[Add]", "[Add #2]", "[Add #3]", "[Nothing]", "[Plain text]", "[Cut]", "[Under]", "[Flat]", "[Dark]", "(Add=1)")
    page.done()
    got = [x.split(": ", 1)[1] for x in wrong]
    assert len(got) == 8 and "2 buttons with the name 'Add'" in got[0] and "[Add #1] to [Add #2]" in got[0]      # [Add #2] was pressed: the second of the two
    assert "only 2 buttons named 'Add'" in got[1]
    assert "no button 'Nothing'" in got[2] and '"Add"' in got[2] and '"Plain text"' not in got[2]      # what is there, to press
    assert "no button 'Plain text'" in got[3]      # a text is no control
    assert "'Cut' (face.5) cannot be pressed: cut by the window edge (5 px past the right)" in got[4]
    assert "'Under' (face.6) cannot be pressed: covered (by div#x)" in got[5] and "text cut" not in got[5]
    assert "'Flat' (face.7) cannot be pressed: it has no size" in got[6]
    assert "no field 'Add'" in got[7]
    assert [(s["id"], s["l"]) for s in page.sent] == [(3, "Add"), (8, "Dark")], page.sent      # (a text cut off does not keep a hand from it)
    assert use.state["n"] == 0


@pytest.mark.parametrize("trust", [Trust.MODEL, Trust.WEB])
def test_a_use_with_no_page_that_draws_the_face_says_so_and_does_not_click_the_terminals_blocks(site, trust):
    w, _ = site
    w.ui.put_app("shop", {**SHOP, "view": [{"type": "button", "label": "Add", "on_click": {"on": "add"}}]}, "user")
    w.desk.open("shop")
    (_, _, wrong), _ = play(w, "[Add]", trust=trust)
    assert "no page reports how the face is drawn" in wrong[0] and state(w)["n"] == 0


def test_a_tagged_call_that_lands_after_its_use_ended_finds_no_window_and_is_never_made(site, monkeypatch):
    """The page answers when the use is over (its test window is closed): its call is refused, and the `run` of the app is made by nobody."""
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    made = []
    monkeypatch.setattr(w.desk, "_visible", lambda *a, **k: made.append(a))      # a `run` of the app that is made for real goes here
    monkeypatch.setattr(desktop, "PRESS_WAIT", 0.3)
    gate = threading.Event()
    page = Page(w, ui, acts=[("desk_call", {"name": "ship", "values": {}})], gate=gate)
    (_, _, wrong), use = play(w, "[Add]")
    gate.set()
    page.done()
    assert "was not pressed: no page answered" in wrong[0] and page.status == [400], (wrong, page.status)
    assert use.named == [] and made == [] and state(w)["n"] == 0


def test_a_press_is_for_one_page_and_what_another_page_open_says_of_it_counts_for_nothing(site):
    """Two desk pages are open on the same app (two tabs): only the page whose report the press was found in clicks, and the server takes the token's calls and the answer from that page alone."""
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    forged, tab = threading.Event(), {}

    def forge(page, msg):      # the other tab has not loaded the face, or has another width: it says so, and tries the token too
        tab["call"] = post(ui, "desk_call", {"win": msg["win"], "epoch": page.epoch(msg["win"]), "page": page.pid, "press": msg["token"], "name": "add", "values": {}})[0]
        tab["set"] = post(ui, "desk_set", {"win": msg["win"], "epoch": page.epoch(msg["win"]), "page": page.pid, "press": msg["token"], "values": {"draft": "other"}})[0]
        tab["said"] = post(ui, "desk_pressed", {"win": msg["win"], "page": page.pid, "token": msg["token"], "ok": False, "why": "page changed"})[0]
        forged.set()
    one = Page(w, ui, forge=forge)
    two = Page(w, ui, acts=[("desk_call", {"name": "add", "values": {}})], gate=forged)      # (its report of the test window is the newest: it hears the window open after the other)
    (right, of, wrong), use = play(w, "[Add] | ~ Shop")
    one.done()
    two.done()
    assert (right, of, wrong) == (1, 1, []), wrong      # the other tab's "page changed" did not fail the press
    assert tab == {"call": 400, "set": 400, "said": 200} and one.status == [], tab
    assert use.state["n"] == 1 and use.state["draft"] == "" and two.status == [200] and len(two.sent) == 1 and one.sent == []      # run once, by the one page


def test_a_press_waits_for_the_measure_that_follows_it_and_not_for_one_that_was_in_flight(site):
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    page = Page(w, ui, acts=[("desk_call", {"name": "add", "values": {}})], stale=0.4)
    play(w, "[Add]")
    back = time.monotonic()
    page.done()
    assert page.good_at and back >= page.good_at, "the press came back on a measure that was made before it"


def test_a_token_that_is_not_ascii_is_a_bad_request_not_an_error(site):
    """While a press is open (`hmac.compare_digest` raises on a str that is not ASCII), a call, a set and an answer tagged with one are 400, and the press goes on."""
    w, ui = site
    w.ui.put_app("shop", SHOP, "user")
    odd = "tök\u00e9n-of-a-press"
    page = Page(w, ui, acts=[("desk_call", {"name": "add", "values": {}, "press": odd}), ("desk_set", {"values": {"draft": "x"}, "press": odd}), ("desk_pressed", {"token": odd, "ok": False, "why": ""}),
                             ("desk_call", {"name": "add", "values": {}, "page": "p\u00e4ge-of-a-page"}), ("desk_call", {"name": "add", "values": {}})])
    (_, _, wrong), use = play(w, "[Add]")
    page.done()
    assert wrong == [] and page.status == [400, 400, 400, 400, 200] and use.state["n"] == 1, (wrong, page.status)
