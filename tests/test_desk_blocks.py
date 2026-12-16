"""What the blocks of an app do for a person in a window of /desk/ (tmk/web/blocks.js, in headless chromium over tests/cdp_page.py): the tables and their clicks, the trees and
their keys, columns and spans, flat and last buttons, lists that scroll by themselves, a form and a chart that keep the focus over live frames, no connection to a host an HTML
card names, a steady DOM, and the calculator by real clicks. Ported from the old page's tests (git history before step 5a); `.win[data-win=X]` is `#win-tmk-X` here. A window that
tmk opens stays behind the Terminal, so each test brings it to the front first (`opened(front=True)`). Skipped without chromium or a build."""
import socket
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import web_fixtures as F
from test_desktop import panes_app, tables_app, trees_app
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import counter, opened, settle, still, ticks

from tmk import webui

world, browser, page, live = F.world, F.browser, F.page, F.live      # the fixtures
pytestmark = [*F.MARKS, pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


def win(wid):
    return f"#win-tmk-{wid}"


def until(fn, seconds=5):
    """Wait for something the app (not the page) does, on a condition."""
    end = time.monotonic() + seconds
    while not fn() and time.monotonic() < end:
        time.sleep(0.02)
    return fn()


def log_of(w, wid):
    return w.desk._wins[wid].inst.state["log"]


def click_label(page, label, wid):
    r = page.eval(f"(() => {{ const b = [...document.querySelectorAll('{win(wid)} button')].find((x) => x.textContent === {label!r}); "
                  "const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
    page.click(r["x"], r["y"])


def shows(page, text, wid):
    page.wait(f"document.querySelector('{win(wid)} .dv').textContent === {text!r}", what=f"the display to show {text}")


# ---- the calculator, by real clicks ---------------------------------------------------------------------------------------------------------
def test_the_calculator_by_real_clicks_keeps_the_focus_on_the_window_and_a_click_then_typing_goes_to_it(live, page):
    w, ui = live
    wid = opened(page, w, ui, "calc", front=True)
    still(page, win(wid))
    for label in ("7", "+", "5", "="):
        click_label(page, label, wid)
    shows(page, "12", wid)
    assert page.eval(f"document.querySelector('{win(wid)}').contains(document.activeElement)")      # (the clicked button keeps the browser's focus here, unlike the old page: what matters is the next lines)
    click_label(page, "AC", wid)
    click_label(page, "7", wid)
    page.type("+3\n")
    shows(page, "10", wid)                                                              # not 37: Enter does not press the clicked 7 again


# ---- tables: one click, two clicks, Enter and Space, the selected row --------------------------------------------------------------------
def test_the_tables_of_a_window_run_on_the_clicks_their_keys_and_their_highlight_tell(live, page):
    w, ui = live
    w.ui.put_app("tables", tables_app(), "user")
    wid = opened(page, w, ui, "tables", front=True)
    still(page, win(wid))

    def log():
        return log_of(w, wid)

    def row(t):
        return f"{win(wid)} .tablewrap:nth-of-type({t}) tbody tr"

    def click(t, i, n=1):
        return page.click_on(row(t), i, n)

    def got(n, what):
        until(lambda: len(log()) >= n)
        settle(page, 120)           # (a later event would show)
        assert len(log()) == n, (what, log())
    page.wait(f"document.querySelectorAll('{win(wid)} tbody tr').length === 8", what="the rows")
    assert page.eval(f"[...document.querySelectorAll('{win(wid)} tbody tr')].map((r) => r.classList.contains('sel') + ':' + (r.getAttribute('aria-current') || ''))") == \
        ["true:true", "false:", "false:", "false:", "false:", "false:", "false:", "false:"]           # the app's selected row, and only it
    click(1, 1)                                                           # one click: select y, and the rows turn: y is first, and selected
    got(1, "the select")
    assert log() == [["sel", "y", "Y"]]
    page.wait(f"document.querySelector({row(1)!r}).classList.contains('sel') && document.querySelector({row(1)!r}).textContent === 'Y'", what="the new highlight")
    assert page.eval(f"document.querySelectorAll('{win(wid)} tr.sel').length") == 1
    r = page.rect(row(1), 1)                                              # a double-click on x (second row): the first click selects x, which turns the rows ...
    page.click(r["cx"], r["cy"])
    got(2, "the first click")
    page.wait(f"document.querySelector({row(1)!r}).textContent === 'X'", what="the rows turned")
    for kind in ("mousePressed", "mouseReleased"):                        # ... the second opens the row first pointed at: x, not y, which is there now
        page.call("Input.dispatchMouseEvent", type=kind, x=r["cx"], y=r["cy"], button="left", clickCount=2)
    got(3, "the double-click")
    assert log()[1:] == [["sel", "x", "X"], ["open", "x", "X"]]
    click(1, 0, 3)                                                        # a third click of a chain does nothing more
    got(5, "the first two clicks of three")
    assert [e[0] for e in log()[3:]] == ["sel", "open"]
    page.eval(f"document.querySelector({row(1)!r}).focus()")
    page.key("Enter")
    got(6, "enter")
    page.key(" ")
    got(7, "space")
    assert [e[0] for e in log()[5:]] == ["open", "sel"] and log()[5][1] == log()[6][1]
    n = len(log())
    click(2, 1)                                                           # activate click: one click runs it, the second of two does not
    got(n + 1, "activate click")
    click(2, 1, 2)
    got(n + 2, "the second click of a click table")
    r = page.rect(row(2), 0)                                              # the second click of a pair whose first was on something else is nobody's
    for kind in ("mousePressed", "mouseReleased"):
        page.call("Input.dispatchMouseEvent", type=kind, x=r["cx"], y=r["cy"], button="left", clickCount=2)
    got(n + 2, "a second click with no first")
    click(3, 0)                                                           # activate double: one click does nothing, two run it
    settle(page, 200)
    assert len(log()) == n + 2
    click(3, 0, 2)
    got(n + 3, "activate double")
    assert log()[n:] == [["b", "y", "Y"], ["b", "y", "Y"], ["c", "x", "X"]]
    click(4, 1)                                                           # on_row alone is the same as activate double
    settle(page, 200)
    assert len(log()) == n + 3
    click(4, 1, 2)
    got(n + 4, "on_row alone")
    assert log()[-1] == ["d", "y", "Y"] and page.eval(f"document.querySelectorAll('{win(wid)} tr.sel').length") == 1
    assert page.eval(f"[1, 2, 3, 4].map((t) => document.querySelector('{win(wid)} .tablewrap:nth-of-type(' + t + ') tbody tr').title)") == \
        ["Click to select, double-click or press Enter to open", "Click or press Enter to run", "Double-click or press Enter to run", "Double-click or press Enter to run"]


def test_a_long_cell_wraps_in_the_window_and_says_all_of_itself_on_hover(live, page):
    """A review in a table: the sentences of its cells are read in full, not cut at the window's edge (the window had to be scrolled sideways) and the pointer says each one
    in full. A name, a number or a date (24 characters or fewer) stays on one line, with no title."""
    w, ui = live
    said = "Pause does not stop reads. Clicking pause only stops the writes to the log"
    path = "/very/long/path/with/no/space/in/it/at/all/but/a/great/many/slashes/x.py"
    rows = [["Pause", said], ["Short", "ok yes"], ["Path", path], ["Date", "2026-12-16 10:22:33"], ["Edge", "a" * 24], ["Over", "b" * 25]]
    w.ui.put_app("review", {"title": "Review", "view": [{"type": "table", "columns": ["Finding", "Detail"], "rows": rows}]}, "user")
    wid = opened(page, w, ui, "review", front=True)
    still(page, win(wid))
    got = page.eval("""(() => { const t = document.querySelector('WIN table.data'), wrap = t.closest('.tablewrap'), lines = (td) => Math.round(td.getBoundingClientRect().height / parseFloat(getComputedStyle(td).lineHeight));
      return {wide: wrap.scrollWidth - wrap.clientWidth, cells: [...t.querySelectorAll('tbody tr')].map((tr) => { const td = tr.children[1]; return [td.className, td.title, lines(td)]; })}; })()""".replace("WIN", win(wid)))
    assert got["wide"] <= 1, got                     # nothing is cut at the edge: no sideways scroll
    assert [c[0] for c in got["cells"]] == ["long", "", "long", "", "", "long"], got
    assert [c[1] for c in got["cells"]] == [said, "", path, "", "", "b" * 25]      # the full text on hover, only where it is long
    assert got["cells"][0][2] > 1 and got["cells"][2][2] > 1 and got["cells"][1][2] == 1 and got["cells"][3][2] == 1, got      # the sentence and the path wrap; a short one does not


# ---- trees, and the one tab stop of live table rows ---------------------------------------------------------------------------------------------
def tree_rows(page, wid):
    """[(label, level, expanded, selected, tabindex)] of the rows of the tree of a window."""
    return page.eval(f"[...document.querySelectorAll('{win(wid)} .tree .tn')].map((r) => [r.textContent, +r.getAttribute('aria-level'), r.getAttribute('aria-expanded'), "
                     "r.getAttribute('aria-selected'), r.tabIndex])")


def on_row(page):
    """The text of the row that has the focus, '' when it is not a row of a tree."""
    return page.eval("(() => { const a = document.activeElement; return a && a.classList.contains('tn') ? a.textContent : ''; })()")


def tree_site(live, page, size=(1100, 700), **kw):
    w, ui = live
    w.ui.put_app("trees", {**trees_app(), **kw}, "user")
    wid = opened(page, w, ui, "trees", size, front=True)
    page.wait(f"document.querySelectorAll('{win(wid)} .tree .tn').length > 3", what="the rows")
    still(page, win(wid))
    return w, wid, lambda: log_of(w, wid)


def test_a_tree_in_a_narrow_left_pane_is_a_tree_with_levels_open_state_selection_icons_and_one_tab_stop(live, page):
    _w, wid, _log = tree_site(live, page)
    rows = tree_rows(page, wid)
    assert rows[:6] == [["src", 1, "true", "false", -1], ["app", 2, "true", "false", -1], ["main", 3, None, "true", 0], ["util", 3, None, "false", -1], ["lib", 2, None, "false", -1],
                        ["f0", 2, None, "false", -1]], rows[:6]              # the selected row has the tab stop, and no leaf has aria-expanded
    assert sum(r[4] == 0 for r in rows) == 1 and rows[-1][0] == "docs" and rows[-1][2] == "false"      # (readme is under the shut docs: not in the page)
    assert page.eval(f"document.querySelector('{win(wid)} .tree').getAttribute('role')") == "tree"
    assert page.eval(f"[...document.querySelectorAll('{win(wid)} .tn')].slice(0, 5).map((r) => r.querySelectorAll('svg.ti').length)") == [1, 1, 1, 1, 0]      # lib has an unknown icon: none
    assert page.eval(f"document.querySelectorAll('{win(wid)} .tn.sel').length") == 1
    box = page.rect(f"{win(wid)} .tree")
    body = page.rect(f"{win(wid)} .wbody")
    assert box["w"] < body["w"] / 2 and box["x"] <= body["x"] + 20
    ind = page.eval(f"[...document.querySelectorAll('{win(wid)} .tn')].slice(0, 3).map((r) => r.getBoundingClientRect().x + parseFloat(getComputedStyle(r).paddingLeft))")
    assert ind[0] < ind[1] < ind[2]                                          # the indent grows with the depth
    label_x = page.eval(f"Object.fromEntries([...document.querySelectorAll('{win(wid)} .tn')].map((r) => [r.textContent, r.querySelector('.tl').getBoundingClientRect().x]))")
    assert label_x["app"] == label_x["lib"] == label_x["f0"] and label_x["src"] < label_x["app"] < label_x["main"]      # an item with no icon keeps the place of one, as another has an icon


def test_a_click_on_the_arrow_toggles_one_on_the_rest_of_the_row_acts_and_what_the_app_closes_leaves_the_page(live, page):
    _w, wid, log = tree_site(live, page)

    def row(label):
        return f"{win(wid)} .tn:nth-child({[r[0] for r in tree_rows(page, wid)].index(label) + 1})"
    r = page.rect(row("app") + " .tw")
    page.click(r["cx"], r["cy"])                                             # the arrow of app
    assert until(lambda: len(log()) >= 1)
    assert log() == [["flip", "app"]]
    page.wait(f"[...document.querySelectorAll('{win(wid)} .tn')].every((r) => r.textContent !== 'main')", what="main gone from the page")
    assert [r[0] for r in tree_rows(page, wid)][:4] == ["src", "app", "lib", "f0"] and tree_rows(page, wid)[1][2] == "false"
    r = page.rect(row("lib") + " .tl")
    page.click(r["cx"], r["cy"])                                             # the name of a leaf
    assert until(lambda: len(log()) >= 2)
    assert log()[1] == ["pick", "lib", "lib"]
    page.wait(f"document.querySelector('{win(wid)} .tn.sel')?.textContent === 'lib'", what="lib selected")
    r = page.rect(row("lib") + " .tw")
    page.click(r["cx"], r["cy"])                                             # the (empty) arrow place of a leaf: the row, so a pick
    assert until(lambda: len(log()) >= 3)
    assert [e[0] for e in log()] == ["flip", "pick", "pick"]
    assert page.eval(f"document.querySelector('{win(wid)} .tree').contains(document.activeElement)")       # a click focuses the row it is on: that is the tab stop now
    assert page.eval("document.activeElement.textContent") == "lib" and [r[4] for r in tree_rows(page, wid) if r[0] == "lib"] == [0]


def test_the_keys_of_a_tree_in_the_page_are_those_of_the_wai_aria_pattern_and_moving_asks_nothing(live, page):
    _w, wid, log = tree_site(live, page)
    page.eval(f"document.querySelector('{win(wid)} .tn.sel').focus()")      # (what Tab does: the one tab stop is on the selected row)
    assert on_row(page) == "main"
    for key, want in (("ArrowUp", "app"), ("ArrowDown", "main"), ("Home", "src"), ("End", "docs"), ("ArrowUp", "f11"), ("Home", "src")):
        page.key(key)
        assert on_row(page) == want, (key, on_row(page))
    assert log() == [] and [r[4] for r in tree_rows(page, wid)].count(0) == 1 and page.eval("document.activeElement.tabIndex") == 0      # the stop goes with the focus
    page.key("ArrowRight")                                                    # src is open: its first child
    assert on_row(page) == "app"
    page.key("ArrowRight")
    assert on_row(page) == "main"
    page.key("ArrowRight")                                                    # a leaf: nothing
    assert on_row(page) == "main" and log() == []
    page.key("ArrowLeft")                                                     # a leaf goes to its parent
    assert on_row(page) == "app"

    def wait_log(n):
        until(lambda: len(log()) >= n)
        settle(page, 100)
        assert len(log()) == n, log()
    page.key("ArrowLeft")                                                     # an open parent shuts: the app is asked
    wait_log(1)
    assert log() == [["flip", "app"]]
    page.key("ArrowLeft")                                                     # a shut parent goes to its parent
    assert on_row(page) == "src"
    page.key("ArrowLeft")
    wait_log(2)
    page.key("ArrowLeft")                                                     # a shut root: nothing
    settle(page, 100)
    assert on_row(page) == "src" and len(log()) == 2
    page.key("ArrowRight")                                                    # a shut parent opens, the cursor stays
    wait_log(3)
    assert [e[1] for e in log()] == ["app", "src", "src"] and on_row(page) == "src"
    page.key("ArrowDown")
    page.key("Enter")                                                         # an item with an on_click: Enter picks (not toggles)
    wait_log(4)
    page.key(" ")
    wait_log(5)
    assert log()[3:] == [["pick", "app", "app"]] * 2 and page.eval(f"document.querySelector('{win(wid)} .wbody').scrollTop") == 0           # (Space did not scroll the window)
    page.key("Tab")                                                           # one tab stop: Tab leaves the tree
    assert not page.eval(f"document.querySelector('{win(wid)} .tree').contains(document.activeElement)")


def test_enter_and_a_click_toggle_a_parent_in_a_tree_with_no_on_click(live, page):
    d = trees_app()
    del d["view"][1]["on_click"]
    _w, wid, log = tree_site(live, page, view=d["view"])
    assert [r[3] for r in tree_rows(page, wid)][:2] == [None, None]           # nothing to select: no aria-selected
    page.eval(f"document.querySelectorAll('{win(wid)} .tn')[2].focus()")
    page.key("Enter")
    page.key(" ")
    settle(page, 200)
    assert log() == []                                                        # a leaf with no on_click: nothing
    page.eval(f"document.querySelectorAll('{win(wid)} .tn')[1].focus()")
    page.key("Enter")
    assert until(lambda: len(log()) >= 1)
    assert log() == [["flip", "app"]]


def test_a_live_update_keeps_a_trees_focus_cursor_scroll_and_rows(live, page):
    w, wid, _log = tree_site(live, page, (1100, 420))
    tree = f"{win(wid)} .tree"
    page.eval(f"document.querySelector('{tree}').scrollTop = 80")
    page.eval(f"[...document.querySelectorAll('{tree} .tn')].find((r) => r.textContent === 'f3').focus()")

    def where():      # the place of the focused row in the box of the tree (the browser keeps what is in sight where it is when a row comes in above it)
        return page.eval(f"document.activeElement.getBoundingClientRect().top - document.querySelector('{tree}').getBoundingClientRect().top")
    top, at = page.eval(f"document.querySelector('{tree}').scrollTop"), where()
    assert top > 0 and on_row(page) == "f3" and 0 <= at < 300
    page.eval(f"window.__kept = [...document.querySelectorAll('{tree} .tn')].find((r) => r.textContent === 'f3')")

    def event(**kw):
        w.desk.event(wid, w.win(wid)["frame"]["rev"], **kw)
    event(key="u")                                                            # a new first item: every row moves down; focus, the stop and the scroll stay on f3
    page.wait(f"document.querySelector('{tree} .tn').textContent === 'new'", what="the new item")
    assert on_row(page) == "f3" and page.eval("document.activeElement === window.__kept") and abs(where() - at) < 1 and page.eval(f"document.querySelector('{tree}').scrollTop") >= top
    assert [r[4] for r in tree_rows(page, wid)].count(0) == 1 and page.eval("document.activeElement.tabIndex") == 0
    event(key="t")                                                            # a frame that changes something else
    page.wait(f"document.querySelector('{win(wid)} .textblock').textContent.startsWith('1 ')", what="the text")
    assert page.eval("document.activeElement === window.__kept") and abs(where() - at) < 1
    event(key="x")                                                            # src shut, docs open: f3 (under src) leaves the page. The focus goes to the nearest row above that stays: src
    page.wait(f"[...document.querySelectorAll('{tree} .tn')].every((r) => r.textContent !== 'f3')", what="f3 gone")
    assert on_row(page) == "src" and [r[4] for r in tree_rows(page, wid)].count(0) == 1 and page.eval("document.activeElement.tabIndex") == 0
    page.eval("document.activeElement.blur()")
    event(key="s")                                                            # the app selects another: the highlight moves, nobody's focus is taken
    page.wait(f"document.querySelector('{tree} .tn.sel') === null", what="util is out of sight: nothing is selected")
    assert page.eval("document.activeElement === document.body || !document.activeElement.classList.contains('tn')")


def test_a_tree_that_empties_while_it_has_the_focus_gets_it_back_when_it_fills_unless_the_focus_went_elsewhere(live, page):
    w, ui = live
    nodes = [{"id": n, "label": n.upper()} for n in ("a", "b", "c")]
    w.ui.put_app("fills", {"title": "Fills", "state": {"nodes": nodes, "fresh": nodes}, "on": {"empty": {"do": [{"set": {"nodes": []}}]}, "fill": {"do": [{"set": {"nodes": "=fresh"}}]}},
                           "keys": {"e": ["empty"], "f": ["fill"]}, "view": [{"type": "tree", "items": "=nodes", "on_click": {"on": "fill"}}, {"type": "text", "text": "x"}]}, "user")
    wid = opened(page, w, ui, "fills", (1100, 500), front=True)
    rows = f"document.querySelectorAll('{win(wid)} .tn')"
    page.wait(f"{rows}.length === 3", what="the rows")

    def event(**kw):
        w.desk.event(wid, w.win(wid)["frame"]["rev"], **kw)
    for elsewhere in (False, True):
        page.eval(f"{rows}[1].focus()")
        assert on_row(page) == "B"
        event(key="e")
        page.wait(f"{rows}.length === 0", what="an empty tree")
        if elsewhere:
            page.eval("document.body.appendChild(Object.assign(document.createElement('button'), {id: 'away'})); document.getElementById('away').focus()")
        event(key="f")
        page.wait(f"{rows}.length === 3", what="the rows are back")
        assert on_row(page) == ("" if elsewhere else "A"), elsewhere            # the focus is back on the first row, or stays where the person put it


def test_the_rows_of_a_table_that_runs_something_are_one_tab_stop_with_the_arrow_keys_between_them_and_a_live_update_keeps_it(live, page):
    w, ui = live
    w.ui.put_app("tables", tables_app(), "user")
    wid = opened(page, w, ui, "tables", front=True)
    page.wait(f"document.querySelectorAll('{win(wid)} tbody tr').length === 8", what="the rows")
    stops = f"[...document.querySelectorAll('{win(wid)} tbody tr')].map((r) => r.tabIndex)"
    assert page.eval(stops) == [0, -1] * 4                                    # one stop for each table: the selected row of the first, else the first row
    first = f"{win(wid)} .tablewrap:nth-of-type(1) tbody tr"
    page.eval(f"document.querySelectorAll({first!r})[0].focus()")
    page.key("ArrowDown")
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]") and page.eval(f"document.querySelectorAll({first!r})[1].tabIndex") == 0
    assert page.eval(f"document.querySelectorAll({first!r})[0].tabIndex") == -1
    page.key("ArrowDown")                                                     # the last row: nowhere to go
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]")
    page.key("Home")
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[0]")
    page.key("End")
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]")
    page.key("Tab")                                                           # one tab stop: Tab goes on to the next table, not to the next row
    assert page.eval(f"document.activeElement.closest('.tablewrap') === document.querySelectorAll('{win(wid)} .tablewrap')[1]")
    page.key("Enter")                                                         # (the row keys that were there stay: Enter runs)
    assert until(lambda: log_of(w, wid))
    assert log_of(w, wid)[0][0] == "b"
    page.eval(f"document.querySelectorAll({first!r})[1].focus()")            # a frame that turns the rows of the first table keeps the stop on its row
    w.desk.event(wid, w.win(wid)["frame"]["rev"], block=0, item=1)
    page.wait(f"document.querySelectorAll({first!r})[0].textContent === 'Y'", what="the turned rows")
    assert page.eval(f"document.querySelectorAll({first!r})[1].tabIndex") == 0 and page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]")


# ---- columns (pane markers) and flat buttons (#63) ---------------------------------------------------------------------------------------------
def column_boxes(page, wid):
    """The heading and the columns of an app's window, each as {x, y, w, h}, in order: [heading, nav, main, side, status]."""
    return page.eval(f"[document.querySelector('{win(wid)} .blocks > .textblock'), ...document.querySelectorAll('{win(wid)} .blocks > .pane')]"
                     ".map((e) => { const r = e.getBoundingClientRect(); return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)}; })")


def test_columns_stand_side_by_side_wrap_when_their_spans_pass_12_and_stack_in_a_narrow_window(live, page):
    w, ui = live
    w.ui.put_app("panes", {**panes_app(), "window": {"w": 800, "h": 520}}, "user")
    wid = opened(page, w, ui, "panes", (1300, 800), front=True)
    page.wait(f"document.querySelectorAll('{win(wid)} .pane').length === 4", what="the four columns")
    still(page, win(wid))
    head, nav, main, side, status = column_boxes(page, wid)
    assert nav["y"] == main["y"] == side["y"] and nav["x"] < main["x"] < side["x"] and head["y"] < nav["y"] < status["y"]      # a row of three, a heading above, a row below
    assert abs(main["w"] - 2 * nav["w"]) <= 12 and abs(side["w"] - nav["w"]) <= 2 and status["w"] >= main["w"] + side["w"], (nav, main, side)     # 3 : 6 : 3 (a gap between), and 12 for the status
    assert page.eval(f"[...document.querySelectorAll('{win(wid)} .pane')].map((e) => e.classList.contains('brk'))") == [True, False, False, False]
    click_label(page, "Wide", wid)                                       # the main column takes 9: 3 + 9 + 3 passes 12 and the side one starts a row
    page.wait(f"document.querySelectorAll('{win(wid)} .pane')[2].getBoundingClientRect().y > document.querySelectorAll('{win(wid)} .pane')[1].getBoundingClientRect().y")
    head, nav, main, side, status = column_boxes(page, wid)
    assert side["x"] == nav["x"] and side["y"] > main["y"] and status["y"] > side["y"] and main["w"] > 2 * nav["w"]
    click_label(page, "Side", wid)                                       # the side column shuts: gone from the page, the status stays below the rest
    page.wait(f"document.querySelectorAll('{win(wid)} .pane').length === 3")
    assert column_boxes(page, wid)[3]["y"] > column_boxes(page, wid)[2]["y"]
    page.resize(430, 800)                                                # a narrow page: the window is kept in it, and every column has a row of its own
    page.wait(f"document.querySelector('{win(wid)} .wbody').clientWidth < 440")
    head, nav, main, status = column_boxes(page, wid)
    assert nav["x"] == main["x"] == status["x"] and head["y"] < nav["y"] < main["y"] < status["y"] and nav["w"] == main["w"]


def test_a_span_that_changes_and_a_column_that_closes_and_opens_keep_the_field_its_text_caret_and_focus(live, page):
    w, ui = live
    w.ui.put_app("panes", {**panes_app(), "window": {"w": 800, "h": 520}}, "user")
    wid = opened(page, w, ui, "panes", (1300, 800), front=True)
    page.wait(f"document.querySelectorAll('{win(wid)} .pane').length === 4")
    page.click_on(f"{win(wid)} input[type=text]")
    page.type("abc")
    panes = f"[...document.querySelectorAll('{win(wid)} .pane')]"
    page.eval(f"document.activeElement.setSelectionRange(1, 1); window.keep = [document.activeElement, document.querySelector('{win(wid)} .pane:nth-of-type(2)')]")
    for label, wait in (("Wide", f"{panes}[1].style.getPropertyValue('--sp') === '9'"), ("Side", f"{panes}.length === 3"),
                        ("Side", f"{panes}.length === 4"), ("Wide", f"{panes}[1].style.getPropertyValue('--sp') === '6'")):
        w.press(wid, label)
        page.wait(wait, what=label)
        assert page.eval("[document.activeElement === window.keep[0], document.activeElement.value, document.activeElement.selectionStart]") == [True, "abc", 1], label
    page.type("Z")
    assert page.eval("[document.activeElement === window.keep[0], document.activeElement.value]") == [True, "aZbc"]
    assert page.eval(f"window.keep[0].isConnected && window.keep[0].closest('.pane') === {panes}[1]")      # never moved to another parent


TOOLBAR = {"title": "Bar", "on": {"x": {"do": []}},
           "view": [{"type": "buttons", "variant": "flat", "align": "left", "items": [{"label": name, "on_click": {"on": "x"}} for name in ("Open", "Rename", "Delete")]},
                    {"type": "buttons", "columns": 2, "items": [{"label": "One", "on_click": {"on": "x"}}, {"label": "Two", "on_click": {"on": "x"}}]}]}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_flat_buttons_have_their_own_width_from_the_left_no_box_and_a_visible_focus_hover_and_pressed_in_both_themes(live, page, scheme):
    w, ui = live
    w.ui.put_app("bar", TOOLBAR, "user")
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
    wid = opened(page, w, ui, "bar", front=True)
    still(page, win(wid))

    def style(i, *props):
        return page.eval(f"(() => {{ const s = getComputedStyle(document.querySelectorAll('{win(wid)} .wbody button')[{i}]); return {list(props)!r}.map((p) => s[p]); }})()")
    flat = page.eval(f"[...document.querySelectorAll('{win(wid)} .buttons')[0].children].map((b) => b.getBoundingClientRect().width)")
    boxed = page.eval(f"[...document.querySelectorAll('{win(wid)} .buttons')[1].children].map((b) => b.getBoundingClientRect().width)")
    assert max(flat) < 100 and flat[1] > flat[0] and boxed[0] > 150, (flat, boxed)                                  # a label's width each, against the shared out columns
    assert page.eval(f"document.querySelector('{win(wid)} .buttons').getBoundingClientRect().x === document.querySelector('{win(wid)} .buttons button').getBoundingClientRect().x")      # packed from the left
    rest = style(0, "backgroundColor", "borderTopColor")
    assert rest[0] == "rgba(0, 0, 0, 0)" and rest[1] == "rgba(0, 0, 0, 0)" and style(3, "backgroundColor")[0] != "rgba(0, 0, 0, 0)"      # no fill and no line; the boxed one has both
    r = page.rect(f"{win(wid)} .wbody button", 0)
    page.mouse("mouseMoved", r["cx"], r["cy"])
    page.wait(f"getComputedStyle(document.querySelector('{win(wid)} .wbody button')).backgroundColor !== 'rgba(0, 0, 0, 0)'", what="the hover fill")
    hover = style(0, "backgroundColor")[0]
    page.mouse("mousePressed", r["cx"], r["cy"])
    page.wait(f"getComputedStyle(document.querySelector('{win(wid)} .wbody button')).backgroundColor !== {hover!r}", what="the pressed fill")
    pressed = style(0, "backgroundColor")[0]
    page.mouse("mouseReleased", r["cx"], r["cy"])
    assert pressed != hover and hover != rest[0] and pressed != "rgba(0, 0, 0, 0)"
    page.mouse("mouseMoved", 5, 5)
    page.eval(f"document.querySelectorAll('{win(wid)} .wbody button')[1].focus()")
    page.key("Tab")                                                      # the keyboard's focus, so :focus-visible shows
    page.wait(f"document.activeElement === document.querySelectorAll('{win(wid)} .wbody button')[2]")
    outline = page.eval("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, s.outlineWidth, s.outlineColor, getComputedStyle(document.body).backgroundColor]; })()")
    assert outline[0] == "solid" and outline[1] == "2px" and outline[2] != "rgba(0, 0, 0, 0)" and outline[2] != outline[3]      # a ring in the accent colour, not the page's own


def test_a_window_with_columns_or_a_flat_toolbar_at_its_end_does_not_stretch_its_last_buttons_and_one_with_a_plain_row_still_does(live, page):
    w, ui = live
    one = {"type": "buttons", "items": [{"label": "a", "on_click": {"on": "x"}}]}
    cases = (("plain", [{"type": "text", "text": "x"}, one], True),
             ("flat", [{"type": "text", "text": "x"}, {**one, "variant": "flat"}], False),
             ("left", [{"type": "text", "text": "x"}, {**one, "align": "left"}], False),
             ("panes", [{"type": "pane", "span": 12}, {"type": "text", "text": "x"}, one], False))
    for name, view, _ in cases:
        w.ui.put_app(name, {"title": name, "on": {"x": {"do": []}}, "view": view}, "user")
    F.desk_page(page, ui)
    for name, _, fill in cases:
        wid = w.desk.open(name)
        page.wait(f"document.querySelector('{win(wid)} button')", what=f"the window of {name}")
        assert page.eval(f"document.querySelector('{win(wid)} .wbody').classList.contains('fill')") is fill, name


# ---- narrow columns, and tables and trees that scroll by themselves in a column (#63) ----------------------------------------------------------
ITEMS = [{"id": f"i{n}", "label": f"item {n}", "depth": n % 2, "expanded": None if n % 2 else n % 4 == 0} for n in range(60)]
INSIDE = ".tree, .tablewrap, form.ui, .buttons, .textblock, input, button"


def column_app(span, rows=60, **kw):
    """A left column of `span` (a tree, a table, a form, buttons, a text) beside the rest of the window."""
    return {"title": "Cols", "window": {"w": 700, "h": 520}, "on": {"x": {"args": ["t"], "do": []}, "y": {"do": []}},
            "view": [{"type": "pane", "span": span},
                     {"type": "tree", "items": [{**it, "id": it["id"]} for it in ITEMS[:rows]], "on_click": {"on": "y"}} if rows else {"type": "text", "text": "no tree"},
                     {"type": "table", "columns": ["Name", "Size"], "rows": [[f"file {n}", str(n)] for n in range(rows)]},
                     {"type": "form", "fields": [{"name": "t", "type": "text", "label": "A rather long label"}], "submit": {"on": "x", "with": ["=t"]}},
                     {"type": "buttons", "columns": 2, "items": [{"label": "One", "on_click": {"on": "y"}}, {"label": "Two", "on_click": {"on": "y"}}]},
                     {"type": "text", "text": "a text that is long enough to wrap in a narrow column"},
                     {"type": "pane", "span": 12 - span}, {"type": "text", "text": "main"}], **kw}


def boxes(page, wid, selector, within=".blocks"):
    """{x, y, r, b, w, h} of every element that `selector` matches in the window (in its first column when `within` is a column)."""
    return page.eval(f"[...document.querySelector('{win(wid)} {within}').querySelectorAll({selector!r})].map((e) => {{ const r = e.getBoundingClientRect(); "
                     "return {x: r.x, y: r.y, r: r.right, b: r.bottom, w: r.width, h: r.height}; })")


@pytest.mark.parametrize("span", [1, 2])
@pytest.mark.parametrize("width", [480, 700, 900])
def test_a_narrow_column_keeps_its_blocks_inside_it_and_does_not_touch_its_neighbour(live, page, span, width):
    w, ui = live
    w.ui.put_app("cols", column_app(span, window={"w": width, "h": 520}), "user")
    wid = opened(page, w, ui, "cols", (1300, 800))
    page.wait(f"document.querySelectorAll('{win(wid)} .pane').length === 2 && document.querySelectorAll('{win(wid)} .tn').length > 3")
    still(page, win(wid))
    left, right = boxes(page, wid, ".blocks > .pane")
    assert left["r"] <= right["x"] + 0.5 and left["y"] == right["y"], (left, right)      # side by side, no overlap
    inner = boxes(page, wid, INSIDE, ".blocks > .pane")
    assert len(inner) >= 8
    for e in inner:
        assert e["x"] >= left["x"] - 0.5 and e["r"] <= left["r"] + 0.5, (e, left)


def scroll_app(columns=True, **kw):
    """A tree (40 items) in a left column beside a table (80 rows), or the two under one another when `columns` is off; the key `t` changes a cell."""
    tree = {"type": "tree", "items": [{"id": f"i{n}", "label": f"item {n}"} for n in range(40)], "on_click": {"on": "y"}}
    table = {"type": "table", "columns": ["Name", "Size"], "rows": [[f"file {n}", str(n)] for n in range(80)]}
    table["rows"][0][1] = "=str(n + 1)"
    return {"title": "Scroll", "window": {"w": 700, "h": 400}, "state": {"n": 0}, "on": {"y": {"do": []}, "t": {"do": [{"set": {"n": "=n + 1"}}]}}, "keys": {"t": ["t"]},
            "view": [{"type": "pane", "span": 4}, tree, {"type": "pane", "span": 8}, table] if columns else [tree, table], **kw}


def heights(page, wid):
    """The body's visible height and the height its content has, and the same for the table's box and the tree's."""
    return page.eval(f"(() => {{ const q = (s) => document.querySelector('{win(wid)} ' + s), b = q('.wbody'), t = q('.tablewrap'), r = q('.tree'); "
                     "return {body: b.clientHeight, content: b.scrollHeight, table: [t.clientHeight, t.scrollHeight], tree: [r.clientHeight, r.scrollHeight]}; })()")


def test_in_a_wide_window_the_table_and_the_tree_of_columns_scroll_by_themselves_in_the_height_of_the_window_body_and_follow_it(live, page):
    w, ui = live
    w.ui.put_app("scroll", scroll_app(), "user")
    wid = opened(page, w, ui, "scroll", (1300, 800), front=True)
    page.wait(f"document.querySelectorAll('{win(wid)} .tablewrap tbody tr').length === 80 && document.querySelectorAll('{win(wid)} .tn').length === 40")
    still(page, win(wid))
    h = heights(page, wid)
    assert h["content"] <= h["body"] + 1 and h["table"][0] <= h["body"] and h["tree"][0] <= h["body"], h      # the window does not scroll: the navigation stays
    assert h["table"][1] > 3 * h["table"][0] and h["tree"][1] > 2 * h["tree"][0], h                          # the table and the tree do
    table = f"{win(wid)} .tablewrap"
    page.eval(f"document.querySelector('{table}').scrollTop = 300")
    top = page.eval(f"document.querySelector('{table}').scrollTop")
    assert top > 200 and abs(page.eval(f"document.querySelector('{table} th').getBoundingClientRect().top - document.querySelector('{table}').getBoundingClientRect().top")) < 2      # the header stays
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="t")                    # a live update: a cell changes, the scroll stays
    page.wait(f"document.querySelector('{table} tbody tr td:nth-child(2)').textContent === '2'", what="the new cell")
    assert page.eval(f"document.querySelector('{table}').scrollTop") == top
    page.click_on(f"{win(wid)} [aria-label=Maximize]")                        # maximized: the body is taller, so are they
    page.wait(f"document.querySelector('{win(wid)} .wbody').clientHeight > {h['body'] + 100}", what="the maximized window")
    big = heights(page, wid)
    assert big["table"][0] > h["table"][0] + 100 and big["table"][0] <= big["body"] and big["content"] <= big["body"] + 1, big


@pytest.mark.parametrize("how", ["stacked", "no columns"])
def test_stacked_columns_and_a_window_without_columns_keep_the_table_and_the_tree_as_long_as_they_are_and_the_window_scrolls(live, page, how):
    w, ui = live
    w.ui.put_app("scroll", scroll_app(columns=how == "stacked", window={"w": 400 if how == "stacked" else 700, "h": 400}), "user")
    wid = opened(page, w, ui, "scroll", (1300, 800))
    page.wait(f"document.querySelectorAll('{win(wid)} .tablewrap tbody tr').length === 80 && document.querySelectorAll('{win(wid)} .tn').length === 40")
    still(page, win(wid))
    h = heights(page, wid)
    assert h["content"] > 2 * h["body"] and h["table"][0] == h["table"][1] and h["tree"][0] == h["tree"][1], h      # one scrollbar: the window's


# ---- a repaint keeps what a person is doing in a form and a chart -------------------------------------------------------------------------------
def test_a_form_field_keeps_its_text_and_caret_over_live_frames(live, page):
    w, ui = live
    w.ui.put_app("memo", counter(view=[{"type": "display", "text": "=str(n)"}, {"type": "form", "fields": [{"name": "note", "type": "text"}], "submit": {"on": "tick"}}]), "user")
    opened(page, w, ui, "memo", front=True)
    page.click_on(".tmk-app input[type=text]")
    page.type("abcdef")
    page.eval("document.activeElement.setSelectionRange(2, 2)")
    ticks(w, page, 3)
    assert page.eval("[document.activeElement.tagName, document.activeElement.value, document.activeElement.selectionStart]") == ["INPUT", "abcdef", 2]


def test_a_form_the_app_took_empties_its_fields_without_a_value_and_one_it_refused_keeps_its_text(live, page):
    w, ui = live
    form = {"type": "form", "fields": [{"name": "t", "type": "text"}, {"name": "d", "type": "number"}, {"name": "k", "type": "text", "value": "=keep"}],
            "submit": {"on": "add", "with": ["=t", "=d"]}}
    w.ui.put_app("memo", {"title": "Memo", "state": {"items": [], "keep": "x", "n": 0},
                          "on": {"add": {"args": ["t", "d"], "do": [{"set": {"items": "=push(items, [t], 9)", "n": "=10 // d"}}]}},
                          "view": [{"type": "text", "text": "=str(len(items)) + ' items'"}, form]}, "user")
    opened(page, w, ui, "memo", front=True)
    values = "[...document.querySelectorAll('.tmk-app input')].map((i) => i.value)"
    page.click_on(".tmk-app input[type=text]")
    page.type("milk")
    page.eval("document.querySelectorAll('.tmk-app input')[1].value = '0'")
    page.type("\n")                                                       # the app refuses it (a division by zero): the error shows, the text stays
    page.wait("document.querySelector('.tmk-app .werr') && !document.querySelector('.tmk-app .werr').hidden && document.querySelector('.tmk-app .werr').textContent !== ''", what="the error")
    assert page.eval(values) == ["milk", "0", "x"]
    page.eval("document.querySelectorAll('.tmk-app input')[1].value = '2'")
    page.click_on(".tmk-app input[type=text]")
    page.type("\n")
    page.wait(f"{values}.join('|') === '||x' && document.querySelector('.tmk-app .textblock').textContent === '1 items'", what="the empty fields")
    assert page.eval("document.activeElement.type") == "text" and page.eval("document.querySelector('.tmk-app').contains(document.activeElement)")      # the focus stays


def test_a_live_chart_keeps_the_focus_on_its_data_table_and_its_tooltip_element(live, page):
    w, ui = live
    chart = {"type": "chart", "kind": "line", "labels": {"each": "=hist", "item": "=str(it)"}, "series": [{"name": "n", "values": "=hist"}]}
    w.ui.put_app("live", counter(view=[{"type": "display", "text": "=str(n)"}, chart]), "user")
    opened(page, w, ui, "live")
    ticks(w, page, 3)
    assert page.eval("document.querySelectorAll('.tmk-app .chart path.area').length") == 1, "a window's one-series line chart has its fill"
    page.eval("window.__tip = document.querySelector('.tmk-app .tip'); document.querySelector('.tmk-app .chart summary').focus()")
    ticks(w, page, 3)
    assert page.eval("document.activeElement.tagName") == "SUMMARY"
    page.eval("document.querySelector('.tmk-app .chart svg').focus()")
    ticks(w, page, 2)
    assert page.eval("document.activeElement.tagName.toLowerCase()") == "svg" and page.eval("document.querySelector('.tmk-app .tip') === window.__tip")


# ---- the page does not leak, and an HTML card reaches nobody -----------------------------------------------------------------------------------
def test_a_live_page_does_not_grow_its_dom_while_frames_come(live, page):
    """The page's nodes: what is in the document stays the same, and what frames made and dropped is garbage that a collection takes (not a leak)."""
    w, ui = live
    chart = {"type": "chart", "kind": "line", "labels": {"each": "=hist", "item": "=str(it)"}, "series": [{"name": "n", "values": "=hist"}]}
    w.ui.put_app("live", counter(view=[{"type": "display", "text": "=str(n)"}, {"type": "meters", "items": [{"label": "n", "value": 0.5}]}, chart,
                                      {"type": "table", "columns": ["n"], "rows": [["x"]]}]), "user")
    opened(page, w, ui, "live")
    ticks(w, page, 14)                                                                  # the chart has all its points: from here the shape is steady
    page.call("HeapProfiler.enable")

    def held():
        page.call("HeapProfiler.collectGarbage")
        return page.eval("document.getElementsByTagName('*').length"), page.call("Memory.getDOMCounters")["nodes"]
    elements, nodes = held()
    ticks(w, page, 60)
    again, nodes2 = held()
    assert again == elements and nodes2 <= nodes + 50, (elements, again, nodes, nodes2)


def test_an_html_app_opens_no_connection_to_a_host_it_names(live, page):
    """The name of a host can carry data out, so a card reaches nobody: not by a preconnect, not by leaving for another address."""
    w, ui = live
    with socket.create_server(("127.0.0.1", 0)) as spy:
        F.desk_page(page, ui)
        url = f"http://127.0.0.1:{spy.getsockname()[1]}"
        late = "<script>const l=document.createElement('link');l.rel='preconnect';l.href='URL';document.head.append(l)</script>"
        for leak in ("<link rel=preconnect href=URL>", late, "<script>location.href='URL/nav'</script>", "<a id=a href=URL/a>x</a><script>a.click()</script>"):
            w.ck._emit_ui({"title": "Mini", "blocks": [{"type": "html", "html": leak.replace("URL", url), "callbacks": {}}]})
        page.wait("document.querySelectorAll('iframe[src]').length === 4", what="the cards' frames")
        spy.settimeout(1.5)      # nothing says "it will not come": without the header the first one is there in 0.3 s
        with pytest.raises(TimeoutError):
            spy.accept()
    page.pump()
    assert len(page.errors) == 2 and all("frame-src 'self'" in e for e in page.errors)      # the two that tried to leave, as the console says it
    page.errors.clear()
