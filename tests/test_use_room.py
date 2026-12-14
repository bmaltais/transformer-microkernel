"""A brain's `{size WxH}` in a `use` really makes the room (#80, slice C2): the desktop's `room` message, the report of that size, `fits` from it, and the user's size back at the end.
The frontends are fakes (`Screen`); the terminal and the page are tested in test_tui_windows.py and test_web_sees.py."""
import math
import os
import queue
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain
from test_see_window import world  # noqa: F401
from test_use_window import LIFE, inst, life_world, wait_for

from tmk import appspec
from tmk.security import Trust

RESIZED = {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}, {"if": "=c != 47", "then": [{"ask": "size {c}", "into": "note"}]}]}
TALL = {**LIFE, "on": {**LIFE["on"], "resized": RESIZED}, "view": [*LIFE["view"], *[{"type": "text", "text": f"row {i}"} for i in range(8)]]}      # 2 + 3 + 8 rows


class Screen:
    """A frontend that draws windows of a room of its own (`user`), and gives a `room` message the size it asks for as far as `cap` allows: it tells the desktop the size and, a
    moment after, how it drew (a text is a row, a button 3 rows). `size` is what it shows now."""

    def __init__(self, desk, user=(47, 12), cap=(200, 100), delay=0.05):
        self.desk, self.user, self.cap, self.delay, self.size, self.temp, self.got = desk, user, cap, delay, user, None, []
        self.wins, self.todo = {}, queue.Queue()
        threading.Thread(target=self.work, daemon=True).start()      # one thread: a screen tells its sizes in order
        desk.subscribe(self.on, draws=True)

    def work(self):
        while True:
            self.tell(self.todo.get())

    def on(self, msg):
        if msg["type"] in ("open", "frame"):
            self.wins[msg["win"]["win"] if msg["type"] == "open" else msg["win"]] = msg["win"]["frame"] if msg["type"] == "open" else msg["frame"]
            win = msg["win"]["win"] if msg["type"] == "open" else msg["win"]
            self.todo.put(win)
        elif msg["type"] == "room":
            self.got.append(msg["size"])
            self.temp = msg["size"]
            self.size = tuple(min(a, b) for a, b in zip(msg["size"], self.cap, strict=True)) if msg["size"] else self.user
            self.todo.put(msg["win"])

    def tell(self, win):
        cols, rows = self.size
        self.desk.resize(win, cols, rows)
        time.sleep(self.delay)
        frame = self.wins[win]
        y, blocks = 0, []
        for b in frame["blocks"]:
            h = 1 if b["type"] == "text" else math.ceil(len(b["items"]) / (b.get("columns") or 1)) * 3 if b["type"] == "buttons" else 5
            blocks.append({"id": b["id"], "type": b["type"], "x": 0, "y": y, "w": cols, "h": h, "cut": 0, "out": max(0, min(h, y + h - rows))})
            y += h
        self.desk.drew(win, frame["rev"], {"cols": cols, "rows": rows, "need": y, "blocks": blocks})


def room_world(world, *screens, app=TALL, **kw):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), app=app, frontend=False, **kw)
    w.desk.close("life")
    w.screens = [Screen(w.desk, **s) for s in screens or [{}]]
    w.wid = w.desk.open("life")
    assert wait_for(lambda: inst(w).size == w.screens[0].user and w.desk.seen("life")[0])
    w.ck._pause = time.sleep      # (real waits: the screens answer on threads)
    return w


def play(w, *lines):
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        got = appspec.play_lines(win, list(lines), win.wait)
        return got, list(win.named)


def test_a_size_really_makes_the_room_fits_is_judged_from_what_was_drawn_there_and_the_users_size_comes_back(world):  # noqa: F811
    w = room_world(world)
    s = w.screens[0]
    got, _ = play(w, "{size 40x20} | fits", "{size 40x10} | ~ cols 40", "{size 40x10} | fits")
    assert s.got == [[40, 20], [40, 10], [40, 10], None]                                 # the room, another, the same again, and the user's own back
    assert got[:2] == (2, 3) and "rows out of sight" in got[2][0] and len(got[2]) == 1      # 13 rows fit in 20, not in 10
    assert inst(w).size == (47, 12) and "cols 47" in w.text(w.wid) and s.size == (47, 12)  # what the user had, told to the app from the frontend's report


def test_a_size_that_the_window_cannot_have_fails_with_what_there_is_and_the_rest_goes_on(world):  # noqa: F811
    w = room_world(world, {"cap": (60, 25)})
    t0 = time.monotonic()
    (right, of, wrong), _ = play(w, "{size 100x30} | ~ cols", "[Arm] | ~ running", "{size 50x20} | fits")
    assert (right, of) == (2, 3) and wrong == ["line 1: {size 100x30}: the window can be 60x25 at most here"] and time.monotonic() - t0 < 3
    assert inst(w).size == (47, 12) and w.screens[0].got[-1] is None


def test_what_the_app_asks_when_told_a_size_is_named_not_made_and_a_size_by_hand_is_made(world):  # noqa: F811
    w = room_world(world)
    made = []
    w.desk._request = lambda win, fx: made.append(fx.text)
    (right, of, wrong), named = play(w, "{size 40x20} | ! ask size 40")
    assert (right, of, wrong) == (1, 1, []) and [e.text for e in named] == ["size 40"] and made == []
    w.desk.resize(w.wid, 30, 8)      # the user drags the window
    assert made == ["size 30"]


def test_the_user_resizing_in_the_middle_ends_it_and_the_users_size_stays(world):  # noqa: F811
    w = room_world(world)
    s = w.screens[0]
    with w.desk.using("life", Trust.MODEL, w.ck._pause) as win:
        appspec.play_lines(win, ["{size 40x20}"], win.wait)
        s.user = s.size = (33, 9)      # the user drags: the temporary room is gone, the user's own size is what is shown
        w.desk.resize(w.wid, 33, 9)
    assert inst(w).size == (33, 9)


def test_with_no_frontend_that_draws_a_size_tells_the_app_only(world):  # noqa: F811
    w = life_world(world, FakeBrain("b", []), frontend=False)
    w.desk.resize(w.wid, 66, 35)
    (right, of, wrong), _ = play(w, "{size 40x20} | ~ cols 40", "{size 40x20} | fits")
    assert (right, of) == (1, 2) and "cannot be known here" in wrong[0] and inst(w).size == (66, 35)


def test_the_terminal_and_the_page_both_make_the_room_and_one_that_is_smaller_does_not_fail_it(world):  # noqa: F811
    w = room_world(world, {}, {"cap": (30, 8)})
    (right, of, wrong), _ = play(w, "{size 40x20} | fits")
    assert (right, of, wrong) == (1, 1, []) and [s.got for s in w.screens] == [[[40, 20], None]] * 2
    assert inst(w).size in {(47, 12), (30, 8)}      # (the newest report counts: the screens tell their own sizes back)


def test_the_prompt_line_has_the_size_and_stays_short():
    from tmk import cockpit as C
    line = next(x for x in C.APP_ACTIONS.splitlines() if '"kind":"use"' in x)
    assert '"{size 40x20} | fits"' in line and len(line) <= 330
