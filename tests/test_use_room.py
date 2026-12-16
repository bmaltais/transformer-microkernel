"""A brain's `{size WxH}` in a `use` really makes the room (#80, slice C2): the desktop's `room` message, the report of that size and `fits` from it, all on the test window of the use
(the person's own window is never resized). The frontends are fakes (`Screen`); the terminal and the page are tested in test_tui_windows.py and test_web_sees.py."""
import math
import os
import queue
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import prompt_text as PT
from test_cockpit import FakeBrain, reply
from test_see_window import world  # noqa: F401
from test_use_window import LIFE, inst, life_world, said, use, wait_for

from tmk import appspec
from tmk.cockpit import _Cancelled
from tmk.security import Trust

RESIZED = {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}, {"if": "=c != 47", "then": [{"ask": "size {c}", "into": "note"}]}]}
TALL = {**LIFE, "on": {**LIFE["on"], "resized": RESIZED}, "view": [*LIFE["view"], *[{"type": "text", "text": f"row {i}"} for i in range(8)]]}      # 2 + 3 + 8 rows


class Screen:
    """A frontend that draws each window at a room of its own (`user`), and gives a `room` message the size it asks for as far as `cap` allows: it tells the desktop the size of a window when
    that changes and, a moment after, how it drew it (a text is a row, a button 3 rows). `rooms` are the sizes asked, by window."""

    def __init__(self, desk, user=(47, 12), cap=(200, 100), delay=0.05, floor=(1, 1)):
        self.desk, self.user, self.cap, self.delay, self.got, self.floor, self.mute = desk, user, cap, delay, [], floor, False
        self.wins, self.todo, self.told, self.rooms = {}, queue.Queue(), {}, {}
        threading.Thread(target=self.work, daemon=True).start()      # one thread: a screen tells its sizes in order
        desk.subscribe(self.on, draws=True)

    def work(self):
        while True:
            win = self.todo.get()
            if not self.mute:
                self.tell(win)

    def on(self, msg):
        if self.mute:      # a page in the background says nothing
            return
        if msg["type"] in ("open", "frame"):
            self.wins[msg["win"]["win"] if msg["type"] == "open" else msg["win"]] = msg["win"]["frame"] if msg["type"] == "open" else msg["frame"]
            win = msg["win"]["win"] if msg["type"] == "open" else msg["win"]
            self.todo.put(win)
        elif msg["type"] == "room":
            self.got.append(msg["size"])
            self.rooms[msg["win"]] = msg["size"]
            self.todo.put(msg["win"])

    def size(self, win):
        room = self.rooms.get(win)
        return tuple(max(f, min(a, b)) for a, b, f in zip(room, self.cap, self.floor, strict=True)) if room else self.user

    def tell(self, win):
        cols, rows = self.size(win)
        if self.told.get(win) != (cols, rows):
            self.told[win] = cols, rows
            self.desk.resize(win, cols, rows, bool(self.rooms.get(win)))
        time.sleep(self.delay)
        frame = self.wins[win]
        y, blocks = 0, []
        for b in frame["blocks"]:
            h = 1 if b["type"] == "text" else math.ceil(len(b["items"]) / (b.get("columns") or 1)) * 3 if b["type"] == "buttons" else 5
            blocks.append({"id": b["id"], "type": b["type"], "x": 0, "y": y, "w": cols, "h": h, "cut": 0, "out": max(0, min(h, y + h - rows))})
            y += h
        self.desk.drew(win, frame["rev"], {"cols": cols, "rows": rows, "need": y, "blocks": blocks})


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr("tmk.desktop.DRAW_WAIT", 0.3)      # (the wait for a report that does not come)


def room_world(world, *screens, app=TALL, **kw):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), app=app, frontend=False, **kw)
    w.desk.close("life")
    w.screens = [Screen(w.desk, **s) for s in screens or [{}]]
    w.wid = w.desk.open("life")
    assert wait_for(lambda: inst(w).size == w.screens[0].user and w.desk.seen("life")[0])
    w.ck._pause = time.sleep      # (real waits: the screens answer on threads)
    return w


def play(w, *lines, waited=None):
    """`waited`, a list, gets the seconds of each wait the run asked for (so a test counts the waits, not the clock under a loaded machine)."""
    def pause(seconds):
        if waited is not None:
            waited.append(seconds)
        return w.ck._pause(seconds)
    with w.desk.using("life", Trust.MODEL, pause) as win:
        got = appspec.play_lines(win, list(lines), win.wait)
        return got, list(win.named)


def test_a_size_really_makes_the_room_fits_is_judged_from_what_was_drawn_there_and_the_persons_window_is_never_resized(world):  # noqa: F811
    w = room_world(world)
    s = w.screens[0]
    got, _ = play(w, "{size 40x20} | fits", "{size 40x10} | ~ cols 40", "{size 40x10} | fits")
    assert s.got == [[40, 20], [40, 10], [40, 10]]                                       # the room, another, the same again: all for the test window
    assert got[:2] == (2, 3) and "rows out of sight" in got[2][0] and len(got[2]) == 1      # 13 rows fit in 20, not in 10
    assert inst(w).size == (47, 12) and "cols 47" in w.text(w.wid) and w.wid not in s.rooms and len(w.desk._wins) == 1      # theirs got no room, and the test window is gone


def test_a_size_that_the_window_cannot_have_fails_with_what_there_is_and_the_rest_goes_on(world):  # noqa: F811
    w = room_world(world, {"cap": (60, 25)})
    t0 = time.monotonic()
    (right, of, wrong), _ = play(w, "{size 100x30} | ~ cols", "[Arm] | ~ running", "{size 50x20} | fits")
    assert (right, of) == (2, 3) and wrong == ["line 1: {size 100x30}: cannot be 100x30 here: the window gets 60x25, at most 60 columns and 25 rows"] and time.monotonic() - t0 < 1.5
    assert inst(w).size == (47, 12) and w.screens[0].got == [[100, 30], [50, 20]]


def test_a_size_with_no_report_in_time_does_not_make_every_later_size_fail(world):  # noqa: F811
    w = room_world(world)
    s = w.screens[0]
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        assert wait_for(lambda: win._inst.size and win._w.report)      # (it is drawn and has told how)
        s.mute = True      # a page that is busy or in the background says nothing about this size
        first = appspec.play_lines(win, ["{size 40x20} | fits"], win.wait)
        s.mute = False
        again = appspec.play_lines(win, ["{size 40x20} | fits"], win.wait)
    assert first[2] and "cannot be known here" in first[2][0]      # (this one is lost)
    assert again == (1, 1, [])      # but the next one asks the page again, as a size that nobody refused


def test_a_report_that_comes_after_one_wait_but_inside_two_still_counts(world):  # noqa: F811
    w = room_world(world, {"delay": 0})
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        assert wait_for(lambda: win._inst.size and w.desk.seen(win._w, 0, win.frame()["rev"])[0] and w.screens[0].todo.empty())      # (the test window has told its size and drawn its newest frame: only the report of the new size is slow)
        w.screens[0].delay = 0.45      # (DRAW_WAIT is 0.3 here: after one wait, inside two)
        got = appspec.play_lines(win, ["{size 40x20} | fits"], win.wait)
    assert got == (1, 1, [])


def test_what_the_app_asks_when_told_a_size_is_named_not_made_and_a_size_by_hand_is_made(world):  # noqa: F811
    w = room_world(world)
    made = []
    w.desk._request = lambda win, fx: made.append(fx.text)
    (right, of, wrong), named = play(w, "{size 40x20} | ! ask size 40")
    assert (right, of, wrong) == (1, 1, []) and [e.text for e in named] == ["size 40"] and made == []
    w.desk.resize(w.wid, 30, 8)      # the user drags the window
    assert made == ["size 30"]


def test_the_user_resizing_their_window_in_the_middle_is_theirs_and_does_not_end_the_test(world):  # noqa: F811
    w = room_world(world)
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        appspec.play_lines(win, ["{size 40x20}"], win.wait)
        w.desk.resize(w.wid, 33, 9)      # the user drags their corner
        assert appspec.play_lines(win, ["{size 40x20} | fits"], win.wait) == (1, 1, [])      # the test goes on at its own sizes
    assert inst(w).size == (33, 9)


def test_with_no_frontend_that_draws_a_size_tells_the_app_only(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), frontend=False)
    w.desk.resize(w.wid, 66, 35)
    (right, of, wrong), _ = play(w, "{size 40x20} | ~ cols 40", "{size 40x20} | fits")
    assert (right, of) == (1, 2) and "cannot be known here" in wrong[0] and inst(w).size == (66, 35)


def test_the_terminal_and_the_page_both_make_the_room_and_one_that_is_smaller_does_not_fail_it(world):  # noqa: F811
    w = room_world(world, {}, {"cap": (30, 8)})
    (right, of, wrong), _ = play(w, "{size 40x20} | fits")
    assert (right, of, wrong) == (1, 1, []) and [s.got for s in w.screens] == [[[40, 20]]] * 2
    assert inst(w).size == (47, 12)      # (theirs is not asked)


def test_the_prompt_line_has_the_size_and_stays_short():
    line = next(x for x in PT.app_actions().splitlines() if '"kind":"use"' in x)
    assert '"{size 40x20} | fits"' in line and len(line) <= 450


# ---- a size that is refused, a cancel, the quiet read at the end, the user's own drag (the review of C2) ----------------------------------------------------------
ASK = {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}, {"ask": "size {c}", "into": "note"}]}      # asks at every size, the user's own too
READ = {**TALL, "on": {**{k: v for k, v in TALL["on"].items() if k != "ready"}, "resized": {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}, {"run": "cat /f{c}", "into": "note"}]}},
        "view": [*TALL["view"], {"type": "text", "text": "=note"}]}


@pytest.fixture
def made(monkeypatch):
    """What the desktop really asked a brain for (a request of the app that was made, not named)."""
    from tmk.desktop import Desktop
    out = []
    monkeypatch.setattr(Desktop, "_request", lambda self, win, fx: out.append(fx.text))
    return out


def test_a_size_that_was_refused_or_cut_by_a_cancel_asks_nothing_for_real_when_the_late_report_comes_and_the_persons_window_is_untouched(world, made):  # noqa: F811
    w = room_world(world, {"cap": (60, 25)}, app={**TALL, "on": {**TALL["on"], "resized": ASK}})
    made.clear()
    time.sleep(0.2)
    play(w, "{size 100x30}")      # refused: the window got 60x25, which the app heard
    time.sleep(0.3)
    assert made == [] and inst(w).size == (47, 12)
    w.screens[0].delay = 0.4      # the report of the room comes late: the action is cancelled first
    n = []

    def pause(seconds):
        n.append(seconds)
        if len(n) > 2:
            raise _Cancelled
    with pytest.raises(_Cancelled), w.desk.using("life", Trust.MODEL, pause) as win:
        appspec.play_lines(win, ["{size 40x20}"], win.wait)
    time.sleep(0.8)
    assert made == [] and inst(w).size == (47, 12) and len(w.desk._wins) == 1      # (the test window is closed: a late report finds none)


def test_what_the_app_reads_at_a_size_in_a_test_is_read_for_real_and_theirs_reads_nothing_more(world):  # noqa: F811
    brain = FakeBrain("b", [reply(use("{size 40x20} | ~ cols 40"))])
    w = world(brain)
    w.ui.put_app("life", READ, "user")
    for c in (47, 40):
        w.rt.apart_text[f"cat /f{c}"] = f"text for {c}"
    w.screens = [Screen(w.desk)]
    w.wid = w.desk.open("life")
    assert wait_for(lambda: inst(w).size == (47, 12) and w.desk.seen("life")[0])
    assert w.ck.submit("test the life window")["ok"] and said(w) == ["use life: 1 of 1 as expected"]
    assert wait_for(lambda: inst(w).state["note"] == "text for 47"), w.rt.apart_calls
    assert [c for c, _ in w.rt.apart_calls] == ["cat /f47", "cat /f47", "cat /f40"], w.rt.apart_calls      # theirs, the test's at their size, the test's at its own


def test_after_one_refused_size_a_bigger_one_fails_at_once_a_smaller_one_still_goes_and_a_size_below_the_least_says_so(world):  # noqa: F811
    w = room_world(world, {"cap": (60, 25), "floor": (20, 6)})
    waited = []
    (right, of, wrong), _ = play(w, *["{size 100x30}"] * 20, "{size 50x20} | fits", "{size 60x40}", "{size 5x2}", "{size 40x20} | fits", waited=waited)
    assert sum(waited) < 1.5 and len(wrong) == 22 and (right, of) == (2, 2)
    assert set(wrong[:20]) == {*wrong[:20]} and wrong[0] == "line 1: {size 100x30}: cannot be 100x30 here: the window gets 60x25, at most 60 columns and 25 rows"
    assert wrong[20] == "line 22: {size 60x40}: cannot be 60x40 here: the window gets 60x25, at most 25 rows" and "cannot be 5x2 here: the window gets 20x6" in wrong[21]


def test_a_page_that_says_nothing_is_not_known_and_an_old_report_is_not_what_it_got(world):  # noqa: F811
    w = room_world(world)
    w.screens[0].mute = True      # it had reported before (47x12): that is not what it gets now
    time.sleep(0.3)
    t0 = time.monotonic()
    (_, _, wrong), _ = play(w, "{size 40x20}", "{size 30x10} | fits")
    assert [x.partition(": ")[2] for x in wrong] == ["cannot be known here: {size} told the app a size, and no terminal or page drew the window at it"]      # (the test window was never drawn: the app was told the sizes as data)
    assert time.monotonic() - t0 < 1


def test_the_wait_of_fits_ends_at_a_cancel(world):  # noqa: F811
    w = room_world(world)
    w.screens[0].mute = True
    time.sleep(0.3)
    w.desk._wins[w.wid].report = None
    w.desk.drawers(1)      # a page that is open and never answers
    n = []

    def pause(seconds):
        n.append(seconds)
        if len(n) > 2:
            raise _Cancelled
    t0 = time.monotonic()
    with pytest.raises(_Cancelled), w.desk.using("life", Trust.MODEL, pause) as win:
        appspec.play_lines(win, ["[Arm] | fits"], win.wait)
    w.desk.drawers(-1)
    assert time.monotonic() - t0 < 0.8


def test_a_size_the_user_gives_their_window_in_the_middle_is_theirs_and_what_the_app_asks_at_it_is_made(world, made):  # noqa: F811
    w = room_world(world, app=TALL)
    made.clear()
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        appspec.play_lines(win, ["{size 40x20}"], win.wait)
        assert made == []      # the test's own is named
        w.desk.resize(w.wid, 33, 9)      # the user drags a corner
    assert made == ["size 33"] and inst(w).size == (33, 9)      # their act, for real


@pytest.mark.parametrize("delays", [(0.01, 0.12), (0.12, 0.01)])
def test_two_frontends_of_which_one_is_too_small_for_the_size_make_nothing_the_app_asks(world, made, delays):  # noqa: F811
    w = room_world(world, {"delay": delays[0]}, {"cap": (60, 17), "delay": delays[1]}, app=TALL)
    before = inst(w).size
    made.clear()
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        appspec.play_lines(win, ["{size 60x30}"], win.wait)
    time.sleep(0.3)
    assert made == [] and inst(w).size == before


COUNT = {"title": "Count", "state": {"n": 0}, "on": {"count": {"do": [{"set": {"n": "=n + 1"}}]}},
         "view": [{"type": "display", "text": "=str(n) + ' counted'"}, {"type": "buttons", "items": [{"label": "Count", "on_click": {"on": "count"}}]}]}


def test_after_a_refused_size_three_presses_and_fits_read_the_page_as_it_is_drawn_not_a_stale_report_of_the_room_asked(world):  # noqa: F811
    """3e2: after a refused {size} `Desktop.seen` kept waiting for a report of the size asked (`_Using.hit`), so the next press said "no page reports how the face is drawn"."""
    w = room_world(world, {"cap": (60, 25)}, app=COUNT)
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        (right, of, wrong) = appspec.play_lines(win, ["{size 100x30} | ~ counted"], win.wait)
        assert (right, of) == (0, 1) and "the window gets 60x25, at most 60 columns and 25 rows" in wrong[0]
        report = w.desk.seen(win._w, 0, win.frame()["rev"])[0]
        assert report and (report["cols"], report["rows"]) == (60, 25)      # what a press asks for: the page's report of the frame shown
        for n in (1, 2, 3):
            assert appspec.play_lines(win, [f"[Count] | ~ {n} counted", "fits"], win.wait) == (2, 2, [])
