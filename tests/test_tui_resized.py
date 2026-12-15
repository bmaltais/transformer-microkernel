"""An app's `resized` in the terminal (tmk/tui_windows.py): the real Tui and Desktop, offscreen. The numbers an app is told are compared with the
window's own region on screen, not with the code that measures them."""
import os
import re
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
import test_tui_windows
from test_tui import run, until
from test_tui_windows import desktop, pane, settle

from tmk import appspec, tui_windows
from tmk.security import Trust

world = test_tui_windows.world      # the fixture of the terminal's window tests


def sized(**extra):
    """The size in state, in a text block; `n` counts the calls of `resized`."""
    return {"title": "Sized", "state": {"cols": 0, "rows": 0, "n": 0},
            "on": {"resized": {"args": ["w", "h"], "do": [{"set": {"cols": "=w", "rows": "=h", "n": "=n + 1"}}]}},
            "view": [{"type": "text", "text": "=str(cols) + 'x' + str(rows) + ' ' + str(n)"}], **extra}


def told(w):
    state = next(win for win in w.desk._wins.values()).inst.state
    return state["cols"], state["rows"], state["n"]


def inner(p):
    """What the window really has for blocks: its box less the border (one cell each side) and the body's padding (one cell each side)."""
    return p.region.width - 4, p.region.height - 2


@pytest.mark.parametrize("window", [{"w": 160, "h": 160}, None, {"w": 1400, "h": 300}, {"w": 240, "h": 900}], ids=["small", "default", "wide", "tall"])
def test_the_window_is_told_the_room_of_its_body_once_when_it_opens(world, window):
    w = world()
    w.desk.put_app("s", sized(**({"window": window} if window else {})), "user")
    w.desk.open("s")

    async def go():
        async with desktop(w, size=(150, 50)) as (app, pilot):
            p = pane(app, "s")
            await until(pilot, lambda: told(w)[2] >= 1, "the first size")
            await settle(pilot, 0.1)
            cols, rows, n = told(w)
            assert (cols, rows) == inner(p) and n == 1
            assert p.grid.size.width == cols and p.body.size.height == rows
            assert w.text(next(iter(w.desk._wins))) == f"{cols}x{rows} 1"
    run(go())


def test_resizing_the_window_while_it_is_open_tells_the_app_the_new_room_and_a_same_size_is_not_told_again(world):
    w = world()
    w.desk.put_app("s", sized(), "user")
    w.desk.open("s")

    async def go():
        async with desktop(w, size=(150, 50)) as (app, pilot):
            p = pane(app, "s")
            await until(pilot, lambda: told(w)[2] == 1, "the first size")
            first = told(w)[:2]
            p.focus()
            await pilot.press("ctrl+up")                                # maximized
            await until(pilot, lambda: told(w)[2] == 2, "the new size")
            await settle(pilot, 0.1)
            assert told(w)[:2] == inner(p) and told(w)[:2] != first
            await pilot.press("ctrl+down")                              # restored: the size it had
            await until(pilot, lambda: told(w)[2] == 3, "the old size")
            await settle(pilot, 0.1)
            assert told(w) == (*first, 3) and first == inner(p)
            await pilot.resize_terminal(150, 50)                        # no change of the body: nothing is told
            await settle(pilot, 0.2)
            assert told(w)[2] == 3
    run(go())


def test_the_outbox_makes_only_the_newest_of_the_calls_that_wait_under_one_key():
    box, gate, done, seen = tui_windows.Outbox(print), threading.Event(), threading.Event(), []
    box.put(gate.wait, 5)                                               # the thread is busy
    for size in (1, 2, 3):
        box.latest("size", seen.append, size)
    box.latest("other", seen.append, "o")
    box.put(done.set)
    gate.set()
    assert done.wait(5)
    box.stop()
    assert seen == [3, "o"]


def test_a_text_of_block_elements_keeps_its_rows_touching_and_is_cut_not_wrapped(world):
    picture = "\n".join(["█▀▄▌▐░▒▓ " * 3] * 3)
    w = world()
    w.desk.put_app("pic", {"title": "Pic", "window": {"w": 160, "h": 200}, "view": [{"type": "text", "text": picture}, {"type": "text", "text": "below"}]}, "user")
    w.desk.open("pic")

    async def go():
        async with desktop(w, size=(150, 50)) as (app, _pilot):
            p = pane(app, "pic")
            first, below = p.widgets[0], p.widgets[1]
            assert p.grid.size.width < 24 and first.region.height == 3        # three rows although each is wider than the window: cut, not wrapped
            assert below.region.y == first.region.y + 3                       # the next block follows at once
    run(go())


# ---- a brain's `{size}` in a `use` (Desk.room) --------------------------------------------------------------------------------------
class Using:
    """A `use` of the window on a thread of its own (the screen answers on the loop's): `play` the lines, then hold the window until `release`."""

    def __init__(self, w, *lines, name="s"):
        self.w, self.name, self.lines, self.mid, self.go, self.got = w, name, lines, threading.Event(), threading.Event(), None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        with self.w.desk.using(self.name, Trust.MODEL, lambda s: None) as win:
            self.got = appspec.play_lines(win, list(self.lines), win.wait)
            self.mid.set()
            self.go.wait(5)

    async def release(self, pilot):
        self.go.set()
        while self.thread.is_alive():
            await pilot.pause(0.05)


def test_a_size_in_a_use_makes_the_room_in_the_test_pane_and_the_users_own_pane_is_never_touched(world):
    w = world()
    w.desk.put_app("s", sized(), "user")
    w.desk.open("s")

    async def go():
        async with desktop(w, size=(150, 50)) as (app, pilot):
            p = pane(app, "s")
            await until(pilot, lambda: told(w)[2] == 1, "the first size")
            first, geo = told(w)[:2], tui_windows.replace(app.desk.geo[p.wid])
            use = Using(w, "{size 30x8} | ~ 30x8", "{size 30x8} | fits")
            await until(pilot, use.mid.is_set, "the use")
            assert use.got == (2, 2, []) and len(app.desk.panes) == 2      # the test has a pane of its own, and the app heard its size from the screen
            assert inner(p) == first and told(w) == (*first, 1) and app.desk.geo[p.wid] == geo      # the user's own place, size and app are not touched
            await use.release(pilot)
            await until(pilot, lambda: len(app.desk.panes) == 1, "the test pane gone")
            await settle(pilot, 0.1)
            assert inner(p) == first and told(w) == (*first, 1) and app.desk.geo[p.wid] == geo and not app.desk.temp
    run(go())


@pytest.mark.parametrize("others", [0, 1])      # alone, and with a page open beside the terminal
def test_a_room_the_screen_cannot_give_fails_the_line_and_the_users_own_drag_is_theirs(world, others):
    w = world()
    w.desk.put_app("s", sized(), "user")
    w.desk.open("s")

    async def go():
        async with desktop(w, size=(150, 50)) as (app, pilot):
            p = pane(app, "s")
            await until(pilot, lambda: told(w)[2] == 1, "the first size")
            w.desk.drawers(others)
            big = told(w)[0] + 4, told(w)[1] + 2
            use = Using(w, "{size 300x80} | fits", "{size 30x8} | ~ 30x8")
            await until(pilot, use.mid.is_set, "the use")
            assert use.got[:2] == (1, 2) and re.fullmatch(r"line 1: \{size 300x80\}: cannot be 300x80 here: the window gets \d+x\d+(, at most [\d a-z]+)?", use.got[2][0])
            x, y, bw, bh = app.desk.shown(p.wid)
            app.desk.place(p, (x + 1, y + 1, bw + 4, bh + 2))      # the user drags a corner: this is their size now
            await settle(pilot, 0.3)
            assert inner(p) == big and told(w)[:2] == big      # while the use still works: their window takes the drag as ever
            await use.release(pilot)
            await settle(pilot, 0.2)
            assert inner(p) == big and told(w)[:2] == big and not app.desk.temp
    run(go())


def test_a_move_by_the_users_hand_in_a_use_keeps_their_size_and_a_table_with_less_than_a_header_and_a_row_in_sight_is_out(world):
    shelf = {"title": "Shelf", "window": {"w": 400, "h": 300}, "view": [*[{"type": "text", "text": f"line {i}"} for i in range(3)],
                                                                            {"type": "table", "columns": ["a"], "rows": [{"id": str(i), "cells": [f"row {i}"]} for i in range(9)]}]}
    gauge = {"title": "Gauge", "window": {"w": 160, "h": 160}, "view": [{"type": "meters", "items": [{"label": "A meter label that is far too long to show", "value": 0.5, "text": "50%"}]}]}
    w = world()
    for name, app in (("s", sized()), ("shelf", shelf), ("gauge", gauge)):
        w.desk.put_app(name, app, "user")
        w.desk.open(name)

    async def go():
        async with desktop(w, size=(150, 50)) as (app, pilot):
            p = pane(app, "s")
            await until(pilot, lambda: told(w)[2] == 1, "the first size")
            geo = tui_windows.replace(app.desk.geo[p.wid])
            use = Using(w, "{size 30x8}")
            await until(pilot, use.mid.is_set, "the use")
            r = p.region
            await pilot.mouse_down(offset=(r.x + 3, r.y))      # the user moves the window by its title bar
            await pilot.hover(offset=(r.x + 8, r.y + 2))
            await pilot.mouse_up(offset=(r.x + 8, r.y + 2))
            await settle(pilot, 0.2)
            await use.release(pilot)
            await settle(pilot, 0.3)
            now = app.desk.geo[p.wid]
            assert (now.w, now.h) == (geo.w, geo.h) and (now.x, now.y) != (geo.x, geo.y)      # the place is theirs, the size is not the brain's
            for name, line, says in (("shelf", "{size 30x4} | fits", ["rows out of sight"]), ("shelf", "{size 30x5} | fits", []), ("gauge", "{size 20x4} | fits", ["columns cut off"])):
                use = Using(w, line, name=name)
                await until(pilot, use.mid.is_set, line)
                got = use.got[2]
                assert all(any(t in x for x in got) for t in says) and bool(got) == bool(says), (name, line, got)
                await use.release(pilot)
    run(go())
