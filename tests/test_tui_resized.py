"""An app's `resized` in the terminal (tmk/tui_windows.py): the real Tui and Desktop, offscreen. The numbers an app is told are compared with the
window's own region on screen, not with the code that measures them."""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
import test_tui_windows
from test_tui import run, until
from test_tui_windows import desktop, pane, settle

from tmk import tui_windows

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
