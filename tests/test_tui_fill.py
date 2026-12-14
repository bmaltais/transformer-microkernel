"""`"height": "fill"` in the terminal (tmk/tui_windows.py `Pane.refit`, `Listing.floor`): the real Textual window, offscreen, the apps of tests/fill_cases.py at three sizes."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from fill_cases import CASES, LISTS, SIZES, app, checks, holds
from test_tui import home, run, until  # noqa: F401
from test_tui_windows import desktop, pane, settle, world  # noqa: F401


def heights(report):
    return [(b["id"], b["y"], b["h"]) for b in report["blocks"]]


@pytest.mark.parametrize("cases", [list(CASES)[:4], list(CASES)[4:7], list(CASES)[7:]], ids=" ".join)      # (a busy machine: each well inside the 20 s of `run`)
def test_a_list_that_fills_takes_the_height_that_is_left_at_three_sizes_and_a_block_that_comes_and_goes_changes_it(world, cases):  # noqa: F811
    w = world()
    for case in cases:
        w.ui.put_app(case, app(case), "user")
        w.desk.open(case)

    async def drawn(pilot, case, p, rev=0, ok=lambda r: True):
        """The report of the window once it says what is on screen now."""
        await until(pilot, lambda: (r := w.desk.seen(case)[0]) is not None and r["rev"] >= rev and (r["cols"], r["rows"]) == p.room() and heights(r) == heights(p.facts()) and ok(r), f"{case} drawn")
        return w.desk.seen(case)[0]

    async def go():
        async with desktop(w, size=(150, 60)) as (tui, pilot):
            for case in cases:
                p = pane(tui, case)
                for wide, high in SIZES.values():
                    box = wide // 8 + 4, high // 17 + 2
                    tui.desk.place(p, (2, 1, *box))
                    await until(pilot, lambda p=p, box=box: tuple(p.outer_size) == box, f"{case} placed")
                    checks(holds(await drawn(pilot, case, p), LISTS[case], case), case)
            if "show" not in cases:
                return
            tall = holds(report := w.desk.seen("show")[0], 1)[0]["h"]      # (the last window is the small one)
            for _ in "ff":      # the buttons go, then come back
                tui.desk.key(pane(tui, "show"), "f")
                now = await drawn(pilot, "show", pane(tui, "show"), report["rev"] + 1, lambda r: (r["blocks"][0]["h"] > tall) == (len(r["blocks"]) == 1))
                holds(now, 1)
                report = now
    run(go())
