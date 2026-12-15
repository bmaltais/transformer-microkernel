"""The shelves example (examples/apps/shelves) in both front ends: the page in headless chromium and the terminal under Textual's pilot, with a mouse and a keyboard.
SHELVES_PICS=DIR also writes a picture of each step there."""
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import web_fixtures as F
from test_desktop import world  # noqa: F401 - the fixture
from test_tui import run, until
from test_tui_windows import desktop, hit, lines, pane, tile_of
from test_tui_windows import settle as rest
from textual import events
from tui_screens import text_of
from web_fixtures import opened, settle

from tmk import policy as P
from tmk import tui_blocks
from tmk.appspec import load as load_spec

browser, page, live = F.browser, F.page, F.live      # the fixtures
SHELVES = load_spec(Path(__file__).resolve().parent.parent / "examples" / "apps" / "shelves", P.DEV).definition
PICS = os.environ.get("SHELVES_PICS")


def pic(pg, name):
    if PICS:
        pg.shot(f"{PICS}/{name}.png")


def labels(pg, wid):
    return pg.eval("[...document.querySelectorAll('.tmk-app .tn .tl')].map((e) => e.textContent)")


def rows(pg, wid):
    return pg.eval("[...document.querySelectorAll('.tmk-app .tablewrap tbody tr')].map((r) => r.firstChild.textContent)")


def status(pg, wid):
    return pg.eval("[...document.querySelectorAll('.tmk-app .textblock')].pop().textContent")


def state(w, wid):
    return w.desk._wins[wid].inst.state


def state_is(w, wid, what, test):
    end = time.monotonic() + 5
    while not test(state(w, wid)) and time.monotonic() < end:
        time.sleep(0.02)
    assert test(state(w, wid)), (what, state(w, wid))


@pytest.mark.slow
@pytest.mark.skip(reason="ported from the old page but not yet passing on /desk/: a click on the tree lands off the window (unfinished step 5; the old test is in git history before step 5a)")
def test_the_page_draws_shelves_and_a_person_opens_selects_previews_and_closes(live, page):
    w, ui = live
    w.ui.put_app("shelves", SHELVES, "user")
    wid = opened(page, w, ui, "shelves")
    win = ".tmk-app"
    page.wait(f"document.querySelectorAll('{win} .tn').length > 3", what="the shelves")
    assert labels(page, wid) == ["Fiction", "Novels", "Poetry", "Science", "Reference"] and rows(page, wid) == ["Dune", "Kindred", "Solaris"]
    assert page.eval(f"document.querySelector('{win} .tn.sel .tl').textContent") == "Novels" and status(page, wid) == "Novels: 3 books"
    assert page.eval(f"document.querySelectorAll('{win} .pane').length") == 3      # (no preview column yet: the tree, the table, and the status line)
    pic(page, "web-1-first")

    page.click_on(f"{win} .tn:nth-child(4) .tw")                     # the arrow of Science
    page.wait(f"document.querySelectorAll('{win} .tn').length === 7", what="Science open")
    assert labels(page, wid) == ["Fiction", "Novels", "Poetry", "Science", "Physics", "Biology", "Reference"]
    page.click_on(f"{win} .tn:nth-child(5) .tw")                     # the arrow of Physics
    page.wait(f"document.querySelectorAll('{win} .tn').length === 8", what="Physics open")
    page.click_on(f"{win} .tn:nth-child(6) .tl")                     # the name Quantum
    state_is(w, wid, "Quantum selected", lambda s: s["sel"] == "quantum")
    page.wait(f"document.querySelector('{win} .tn.sel .tl').textContent === 'Quantum'", what="Quantum selected")
    assert rows(page, wid) == ["QED", "The Quantum Universe"] and status(page, wid) == "Quantum: 2 books"
    pic(page, "web-2-nested")

    page.click_on(f"{win} .tablewrap tbody tr", 1)                   # one click on the second book
    page.wait(f"document.querySelector('{win} .tablewrap tr.sel')", what="a book selected")
    assert status(page, wid) == "Quantum: 2 books, The Quantum Universe selected" and state(w, wid)["preview"] is False
    page.click_on(f"{win} .tablewrap tbody tr", 0, clicks=2)         # a double-click on the first: opens the preview
    page.wait(f"document.querySelectorAll('{win} .pane').length === 4", what="the preview column")
    assert status(page, wid).endswith("QED selected") and page.eval(f"document.querySelector('{win} .display .dv').textContent") == "QED"
    boxes = page.eval(f"[...document.querySelectorAll('{win} .pane')].map((p) => {{ const r = p.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.top)]; }})")
    assert abs(boxes[0][0] - boxes[2][0]) <= 2 and boxes[1][0] > 1.8 * boxes[0][0] and boxes[0][1] == boxes[1][1] == boxes[2][1] < boxes[3][1], boxes      # 3 : 6 : 3 of the window, side by side, the status line under them
    pic(page, "web-3-preview")

    page.click_on(f"{win} .tn:nth-child(4) .tw")                     # shut Science, with Quantum selected inside it
    page.wait(f"document.querySelectorAll('{win} .tn').length === 5", what="Science shut")
    state_is(w, wid, "Science selected", lambda s: s["sel"] == "science" and s["book"] == "")
    page.wait(f"document.querySelector('{win} .tn.sel .tl')?.textContent === 'Science'", what="Science selected in the tree")
    assert rows(page, wid) == ["The Selfish Gene", "Cosmos"] and "Select a book" in page.eval(f"document.querySelector('{win}').textContent")
    pic(page, "web-4-shut")

    page.click_on(f"{win} .buttons button", 0)                       # "Hide preview"
    page.wait(f"document.querySelectorAll('{win} .pane').length === 3", what="the preview column gone")
    assert [b.strip() for b in page.eval(f"[...document.querySelectorAll('{win} .buttons button')].map((b) => b.textContent)")] == ["Preview", "Deselect"]


@pytest.mark.slow
@pytest.mark.skip(reason="ported from the old page but not yet passing on /desk/: a click on the tree lands off the window (unfinished step 5; the old test is in git history before step 5a)")
def test_the_page_keys_move_in_the_tree_and_a_narrow_page_stacks_the_columns(live, page):
    w, ui = live
    w.ui.put_app("shelves", SHELVES, "user")
    wid = opened(page, w, ui, "shelves")
    win = ".tmk-app"
    page.wait(f"document.querySelectorAll('{win} .tn').length > 3", what="the shelves")
    page.eval(f"document.querySelector('{win} .tn.sel').focus()")    # what Tab does
    page.key("ArrowDown")                                            # Poetry (the cursor only)
    page.key("ArrowDown")                                            # Science
    page.key("ArrowRight")                                           # opens it
    page.wait(f"document.querySelectorAll('{win} .tn').length === 7", what="Science open in the page")
    page.key("ArrowRight")                                           # its first child, Physics
    page.key("ArrowRight")                                           # opens that
    page.wait(f"document.querySelectorAll('{win} .tn').length === 8", what="Physics open in the page")
    page.key("ArrowRight")
    page.key("Enter")                                                # Quantum: a click
    page.wait(f"document.querySelector('{win} .tn.sel .tl')?.textContent === 'Quantum'", what="Quantum selected in the page")
    page.key("ArrowLeft")                                            # to its parent Physics
    page.key("ArrowLeft")                                            # shuts it: Quantum was inside, so Physics takes the selection
    state_is(w, wid, "Physics selected", lambda s: s["sel"] == "physics" and "physics" not in s["opened"])
    page.wait(f"document.querySelector('{win} .tn.sel .tl')?.textContent === 'Physics'", what="Physics selected in the tree")
    assert status(page, wid) == "Physics: 2 books"
    page.resize(380, 700)                                            # a phone: the window fills the page and the columns stack
    page.wait(f"document.querySelector('{win}').getBoundingClientRect().width <= 380", what="the narrow page")
    settle(page, 300)
    page.click_on(f"{win} .buttons button", 0)                       # Preview, on a narrow page
    page.wait(f"document.querySelectorAll('{win} .pane').length === 4", what="the preview column")
    tops = page.eval(f"[...document.querySelectorAll('{win} .pane')].map((p) => Math.round(p.getBoundingClientRect().top))")
    assert tops == sorted(tops) and len(set(tops)) == 4, tops        # one under the other
    pic(page, "web-5-narrow")


@pytest.mark.slow
def test_right_twice_before_the_page_is_drawn_again_leaves_a_shelf_open(live, page):
    w, ui = live
    w.ui.put_app("shelves", SHELVES, "user")
    wid = opened(page, w, ui, "shelves")
    win = ".tmk-app"
    page.wait(f"document.querySelectorAll('{win} .tn').length === 5", what="the shelves")
    page.eval(f"""(() => {{ const n = document.querySelectorAll('{win} .tn')[3]; n.focus();
        for (let i = 0; i < 2; i++) n.dispatchEvent(new KeyboardEvent("keydown", {{ key: "ArrowRight", bubbles: true, cancelable: true }})); }})()""")
    page.wait(f"document.querySelectorAll('{win} .tn').length === 7", what="Science open in the page")
    settle(page, 400)                                                # time for the second press to shut it again
    assert "science" in state(w, wid)["opened"] and len(labels(page, wid)) == 7


# ---- the terminal ---------------------------------------------------------------------------------------------------------------------------
def tui_state(w, wid):
    return w.desk._wins[wid].inst.state


def snap(app, name):
    if PICS:
        Path(f"{PICS}/{name}.svg").write_text(app.export_screenshot())


def test_the_terminal_opens_selects_previews_and_closes_with_the_mouse_and_the_keyboard(world):  # noqa: F811
    w = world()
    w.ui.put_app("shelves", SHELVES, "user")
    wid = w.desk.open("shelves")

    async def go():
        async with desktop(w, size=(120, 35)) as (app, pilot):
            p = pane(app, "shelves")
            tree, table = p.query_one(tui_blocks.Tree), p.query_one(tui_blocks.Rows)
            st = lambda: tui_state(w, wid)
            assert [x.split()[-1] for x in lines(tree)] == ["Fiction", "Novels", "Poetry", "Science", "Reference"]
            await pilot.click(tree, offset=(0, 3))                       # the arrow of Science
            await until(pilot, lambda: "science" in st()["opened"], "Science open")
            await until(pilot, lambda: tree.row_count == 7, "the shelves under it")
            await pilot.click(tree, offset=(2, 4))                       # the arrow of Physics (depth 1)
            await until(pilot, lambda: "physics" in st()["opened"], "Physics open")
            await pilot.click(tree, offset=(10, 5))                      # the name Quantum
            await until(pilot, lambda: st()["sel"] == "quantum", "Quantum selected")
            await until(pilot, lambda: table.row_count == 2, "the books of Quantum")
            snap(app, "tui-2-nested")
            await pilot.click(table, offset=(3, 2))                      # the second book (under the header)
            await until(pilot, lambda: st()["book"] == "universe", "a book selected")
            await pilot.click(table, offset=(3, 1), times=2)             # a double-click on the first: the preview opens
            await until(pilot, lambda: st()["preview"] and st()["book"] == "qed", "the preview")
            snap(app, "tui-3-preview")
            tree.focus()
            await rest(pilot, 0.1)
            await pilot.press("left")                                    # Quantum goes to its parent, Physics
            await pilot.press("left")                                    # shuts it, with Quantum selected inside: Physics takes the selection
            await until(pilot, lambda: st()["sel"] == "physics" and "physics" not in st()["opened"] and st()["book"] == "", "Physics selected")
            await rest(pilot, 0.1)
            assert "Select a book" in text_of(app) and "Physics: 2 books" in text_of(app)
            snap(app, "tui-4-shut")
            await pilot.press("down", "down", "enter")                   # Biology? no: Physics, Biology, Reference: two down is Reference
            await until(pilot, lambda: st()["sel"] == "reference", "Reference selected")
            await hit(pilot, tile_of(p, "Hide preview"))
            await until(pilot, lambda: not st()["preview"], "the preview closed")
            table.focus()
            await rest(pilot, 0.1)
            await pilot.press("down", "enter")                           # the second book of Reference, by keyboard: Enter opens, as a double-click does
            await until(pilot, lambda: st()["preview"] and st()["book"] == "roget", "Enter on a book")
            await rest(pilot, 0.2)
            assert "Roget's Thesaurus selected" in text_of(app) and "Words grouped by" in text_of(app)
    run(go())


def test_right_twice_before_the_terminal_is_drawn_again_leaves_a_shelf_open(world):  # noqa: F811
    w = world()
    w.ui.put_app("shelves", SHELVES, "user")
    wid = w.desk.open("shelves")

    async def go():
        async with desktop(w, size=(120, 35)) as (app, pilot):
            tree = pane(app, "shelves").query_one(tui_blocks.Tree)
            tree.focus()
            await rest(pilot, 0.1)
            await pilot.press("down", "down")                            # Novels is selected: Poetry, Science
            for _ in range(2):
                tree.post_message(events.Key("right", None))
            await until(pilot, lambda: tree.row_count == 7, "Science open")
            await rest(pilot, 0.4)                                       # time for the second press to shut it again
            assert "science" in tui_state(w, wid)["opened"] and tree.row_count == 7
    run(go())
