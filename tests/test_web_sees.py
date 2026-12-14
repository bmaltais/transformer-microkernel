"""What the page says it drew (#80, slice C1): `drawn` in tmk/web/desktop.js, read back through `uifiles`, in the real page (headless chromium, tests/cdp_page.py) against what a
person sees there (a window that scrolls): one set of small apps, the rounding, the answer of `fits` after a click, a page in the background, the cost, a pop-out."""
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_desktop import counter, world  # noqa: F401 - the fixture
from test_web_page import browser, load, opened, page, pytestmark, site, ticks  # noqa: F401 - the fixtures and the marks
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import appspec, uifiles
from tmk import policy as P
from tmk.security import Trust

GO = {"on": "go"}
TABLE = {"type": "table", "columns": ["a", "b"], "rows": [{"id": str(i), "cells": [f"row {i}", "x" * 10]} for i in range(40)]}
# name -> (window in pixels, view, what a person sees there: the window scrolls)
APPS = {
    "fits": ((420, 300), [{"type": "text", "text": "hello"}, {"type": "buttons", "columns": 2, "items": [{"label": "A", "on_click": GO}, {"label": "B", "on_click": GO}]}], False),
    "tall": ((420, 300), [{"type": "text", "text": f"line {i}"} for i in range(30)], True),
    "label": ((420, 300), [{"type": "buttons", "columns": 3, "items": [{"label": "Reset the whole board now", "on_click": GO}, {"label": "Ok", "on_click": GO}]}], False),
    "wraps": ((420, 300), [{"type": "text", "text": "a long line of words that wraps in the window and does not run out of it " * 3}], False),
    "cells": ((420, 300), [{"type": "text", "text": "▀▄" * 40}], True),                                  # a picture row of 80 columns in a body of 47
    "scrolls": ((700, 300), [{"type": "pane", "span": 12}, TABLE], False),                             # a column's table scrolls by itself
    "column": ((700, 300), [TABLE], False),                                                            # in one column the window scrolls, but a table is never out itself
    "below": ((700, 300), [TABLE, {"type": "text", "text": "end"}], True),                              # what comes below a long table is out
    "buried": ((700, 300), [*[{"type": "text", "text": f"line {i}"} for i in range(14)], TABLE], True),      # a table with nothing of it in sight is out
    "peek": ((700, 300), [*[{"type": "text", "text": f"line {i}"} for i in range(10)], TABLE], True),        # one with its header and a row in sight scrolls: only the text below the room is out
    "panes": ((700, 300), [{"type": "pane", "span": 6}, {"type": "text", "text": "left"}, {"type": "pane", "span": 6}, {"type": "text", "text": "right"}], False),
}
GROW = {"title": "Grow", "window": {"w": 420, "h": 300}, "state": {"more": ""}, "on": {"grow": {"do": [{"set": {"more": "\n".join(["x"] * 40)}}]}},
        "view": [{"type": "button", "label": "Grow", "on_click": {"on": "grow"}}, {"type": "text", "text": "=more"}]}


def scrolls(page, wid):  # noqa: F811
    """What a person sees: the body of the window has a scroll bar."""
    return page.eval(f"(() => {{ const b = document.querySelector('.win[data-win={wid}] .wbody'); return b.scrollHeight > b.clientHeight || b.scrollWidth > b.clientWidth; }})()")


def newer(w, name, before, seconds=5):
    """The report of the window `name` once it is not the one `before`."""
    end = time.monotonic() + seconds
    while (r := w.desk.seen(name)[0]) is before and time.monotonic() < end:
        time.sleep(0.02)
    assert r is not before, f"no new report of {name}"
    return r


def test_the_page_says_what_a_person_sees_there_in_the_words_of_the_terminal(site, page):  # noqa: F811
    w, ui = site
    for name, (size, view, _) in APPS.items():
        w.ui.put_app(name, {"title": name, "window": {"w": size[0], "h": size[1]}, "on": {"go": {"do": []}}, "view": view}, "user")
    load(page, ui)
    wins = {name: opened(page, w, name) for name in APPS}
    for name, (_, _, sees) in APPS.items():
        report = newer(w, name, None)
        said = uifiles.problems(report)
        assert bool(said) == sees == (scrolls(page, wins[name]) != (name == "column")), (name, said)
    got = {name: w.desk.seen(name)[0] for name in APPS}
    assert [x.split(": ", 1)[1] for x in uifiles.problems(got["cells"])] == ["33 columns cut off"]      # 80 columns in 47
    assert uifiles.problems(got["column"]) == [] and got["column"]["need"] == got["column"]["rows"]      # (the terminal says the same of a table: it scrolls itself)
    assert got["tall"]["need"] > got["tall"]["rows"] and "rows out of sight" in uifiles.problems(got["tall"])[0]
    assert got["column"]["blocks"][0]["out"] == got["scrolls"]["blocks"][0]["out"] == 0
    assert uifiles.problems(got["below"]) == ["view.1: 1 of 1 rows out of sight"]
    assert any(x.startswith("view.14: ") and "rows out of sight" in x for x in uifiles.problems(got["buried"]))      # (a table wholly out, in the words of any block)
    assert got["peek"]["blocks"][10]["out"] == 0 or any(x.startswith("view.10: ") for x in uifiles.problems(got["peek"]))
    assert [(b["type"], b["x"]) for b in got["panes"]["blocks"]] == [("text", 0), ("text", 40)] and got["panes"]["cols"] == 80      # two columns, the types the frame's own
    lines = page.eval(f"(() => {{ const r = document.createRange(); r.selectNodeContents(document.querySelector('.win[data-win={wins['label']}] .buttons button')); return r.getClientRects().length; }})()")
    assert lines > 1      # the label wraps in its tile: none of it is cut
    assert got["label"]["blocks"][0]["cut"] == 0


def test_a_window_that_fits_in_pixels_never_reads_as_wrong_and_one_that_does_not_never_reads_as_right(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("rows", {"title": "Rows", "window": {"w": 420, "h": 300}, "view": [{"type": "text", "text": f"row {i}"} for i in range(5)]}, "user")
    load(page, ui)
    wid = opened(page, w, "rows")
    body = f"document.querySelector('.win[data-win={wid}] .wbody')"
    page.eval(f"{body}.style.flex = 'none'; {body}.style.height = '50px'")
    need = page.eval(f"{body}.scrollHeight")      # the pixels of the content with the body's padding
    for d in (-3, -1, 0, 1, 3, 0, -1):      # the body a few pixels short, exact and roomy, in both directions
        page.eval(f"{body}.style.height = '{need + d}px'")
        time.sleep(0.3)      # (a report of the new size: a size that rounds to the same rows is not told, so the body's own is looked at)
        report = w.desk.seen("rows")[0]
        assert bool(uifiles.problems(report)) == (d < 0) == scrolls(page, wid), (d, report)


def test_fits_after_a_click_is_of_the_window_after_it_and_a_page_in_the_background_costs_the_wait_not_a_hang(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("grow", GROW, "user")
    load(page, ui)
    wid = opened(page, w, "grow")
    first = newer(w, "grow", None)
    assert uifiles.problems(first) == []
    with w.desk.using("grow", Trust.MODEL, lambda s: None) as win:
        right, of, wrong = appspec.play_lines(win, ["[Grow] | fits"], win.wait)
    assert (right, of) == (0, 1) and "out of sight" in wrong[0], wrong      # the report is of the frame the click made, not of the one before it
    page.eval("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true }); document.dispatchEvent(new Event('visibilitychange'))")
    w.desk.close(wid)
    wid = opened(page, w, "grow")      # a window the background page does not draw
    start = time.monotonic()
    with w.desk.using("grow", Trust.MODEL, lambda s: None) as win:
        wrong = appspec.play_lines(win, ["fits"], win.wait)[2]
    assert "cannot be known here" in wrong[0] and 0.9 < time.monotonic() - start < 3, (wrong, time.monotonic() - start)      # at most the wait, and no hang
    page.eval("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")      # the page is seen again: it draws, and says so
    assert newer(w, "grow", None)["rev"] == w.desk.seen("grow")[1]["rev"]


def test_measuring_waits_for_the_window_to_be_still_and_costs_one_read_of_the_layout(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("fast", counter(window={"w": 420, "h": 300}), "user")
    load(page, ui)
    opened(page, w, "fast")
    newer(w, "fast", None)
    page.eval("window.__reads = 0; window.__posts = 0; const rect = Element.prototype.getBoundingClientRect; Element.prototype.getBoundingClientRect = function () { window.__reads++; return rect.call(this); };"
              "const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('desk_drew')) window.__posts++; return f(u, o); };")
    for _ in range(40):      # a frame every 30 ms for 1.2 s
        w.tick()
        time.sleep(0.03)
    assert page.eval("window.__posts") == 0 and page.eval("window.__reads") < 10      # nothing measured while it changes (what is read is the page's own)
    ticks(w, page, 1)
    page.wait("window.__posts === 1", what="one report after it was still")
    page.pump(0.4)
    assert page.eval("window.__posts") == 1


def test_a_popped_out_window_is_reported_by_its_own_page_and_not_by_the_one_it_left(site, page, browser):  # noqa: F811
    w, ui = site
    w.ck.gate.policy = P.effective(P.replace(P.DEV, popouts=1))
    w.ui.put_app("fits", {"title": "Fits", "window": {"w": 420, "h": 300}, "view": APPS["fits"][1], "on": {"go": {"do": []}}}, "user")
    load(page, ui)
    wid = opened(page, w, "fits")
    before_report = newer(w, "fits", None)
    page.eval("window.__posts = 0; const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('desk_drew')) window.__posts++; return f(u, o); };")
    targets = browser.targets()
    page.click_on(f".win[data-win={wid}] .wb.pop")
    pop = browser.attach(targets)
    try:
        pop.wait("document.querySelector('.win') && document.querySelector('#st-conn').textContent === 'live'", what="the pop-out page")
        pop.resize(900, 500)
        report = newer(w, "fits", before_report)
        assert report["cols"] > before_report["cols"]      # the pop-out's own size
        assert page.eval("window.__posts") == 0      # the page it left said nothing
    finally:
        browser.drop(pop)


# ---- a brain's {size} in a use: the page makes the room (slice C2) -----------------------------------------------------------------------
TALL = {"title": "Tall", "window": {"w": 420, "h": 300}, "state": {"cols": 0}, "on": {"resized": {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}]}},
        "view": [{"type": "text", "text": f"row {i}"} for i in range(14)]}


def box(page, wid):  # noqa: F811
    return page.eval(f"(() => {{ const s = document.querySelector('.win[data-win={wid}]').style; return [s.left, s.top, s.width, s.height]; }})()")


def using(w, *lines, then=None):
    """The lines worked on the open window of `tall` (the turn's pause is a real one); `then` looks at the window before the use ends."""
    with w.desk.using("tall", Trust.MODEL, time.sleep) as win:
        got = appspec.play_lines(win, list(lines), win.wait)
        then and then(win)
    return got


def test_a_size_in_a_use_really_resizes_the_window_in_the_page_fits_is_judged_there_and_the_users_size_comes_back_unsaved(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("tall", TALL, "user")
    load(page, ui, 1100, 900)
    wid = opened(page, w, "tall")
    first, mine = newer(w, "tall", None), box(page, wid)
    page.eval("sessionStorage.removeItem('tmk-geo')")
    seen = {}

    def mid(win):
        seen.update(report=w.desk.seen("tall")[0], box=box(page, wid), scrolls=scrolls(page, wid), cols=win.state["cols"])
    right, of, wrong = using(w, "{size 60x30} | fits", "{size 60x15} | fits", then=mid)
    assert (right, of) == (1, 2) and "rows out of sight" in wrong[0] and wrong[0].startswith("line 2: ")      # 14 lines need 21 rows: they fit in 30, not in 15
    assert (seen["report"]["cols"], seen["report"]["rows"], seen["cols"]) == (60, 15, 60) and seen["box"] != mine and seen["scrolls"]      # the window was that size: the app heard it, a person sees a scroll bar
    back = newer(w, "tall", seen["report"])
    assert (back["cols"], back["rows"]) == (first["cols"], first["rows"]) and box(page, wid) == mine and w.desk.seen("tall")[2] is not None      # the user's own, the same pixels
    page.pump(0.5)
    kept = page.eval("JSON.parse(sessionStorage.getItem('tmk-geo') || '{}')").get("tall", {}).get("rect")
    assert kept is None or f"{kept['w']}px" == mine[2]      # nothing of it kept for a reload


def test_a_room_the_page_cannot_give_fails_the_line_and_a_drag_by_the_user_ends_it(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("tall", TALL, "user")
    load(page, ui, 1100, 900)
    wid = opened(page, w, "tall")
    newer(w, "tall", None)
    mine, held = box(page, wid), {}

    def drag(win):
        was, se = box(page, wid), page.rect(f".win[data-win={wid}] .rz.se")
        page.drag(se["cx"], se["cy"], se["cx"] - 80, se["cy"] - 40)      # the user pulls the corner while the room is on: this is the size they chose
        page.wait(f"document.querySelector('.win[data-win={wid}]').offsetWidth < {int(was[2][:-2]) - 70}", what="the user's resize")
        page.resize(1100, 880)      # the page fits every window again: the user's size is still what shows
        page.pump(0.3)
        held["box"] = box(page, wid)
    right, of, wrong = using(w, "{size 300x30} | fits", "{size 60x24} | fits", then=drag)
    assert (right, of) == (1, 2) and re.fullmatch(r"line 1: \{size 300x30\}: cannot be 300x30 here: the window gets \d+x\d+", wrong[0])      # (a window as big as the page: the room it has)
    page.pump(0.4)
    assert box(page, wid) == held["box"] != mine      # the end of the use did not take it back


def test_a_snapshot_leaves_no_temporary_room_in_the_page(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("tall", TALL, "user")
    load(page, ui, 1100, 900)
    wid = opened(page, w, "tall")
    newer(w, "tall", None)
    mine = box(page, wid)

    def reconnect(win):
        assert box(page, wid) != mine
        page.eval("void desk.sync()")      # the page connects again: the snapshot says nothing of a room
        page.wait(f"(() => {{ const s = document.querySelector('.win[data-win={wid}]').style; return [s.left, s.top, s.width, s.height].join() === {','.join(mine)!r}; }})()", what="the user's size")
    using(w, "{size 60x20}", then=reconnect)


def test_a_move_by_the_users_hand_in_a_use_keeps_their_size_and_a_label_cut_by_an_ellipsis_is_cut(site, page):  # noqa: F811
    w, ui = site
    w.ui.put_app("tall", TALL, "user")
    w.ui.put_app("gauge", {"title": "Gauge", "window": {"w": 260, "h": 300}, "view": [{"type": "meters", "items": [{"label": "A meter label that is far too long to show " * 3, "value": 0.5, "text": "50%"}]}]}, "user")
    load(page, ui, 1100, 900)
    wid = opened(page, w, "tall")
    newer(w, "tall", None)
    mine = box(page, wid)

    def move(win):
        r = page.rect(f".win[data-win={wid}] .wname")
        page.drag(r["cx"], r["cy"], r["cx"] - 60, r["cy"] + 30)      # the user moves the window by its title bar
        page.pump(0.4)
    using(w, "{size 30x10}", then=move)
    page.pump(0.6)
    after = box(page, wid)
    assert (after[2], after[3]) == (mine[2], mine[3]) and (after[0], after[1]) != (mine[0], mine[1])      # the place is theirs now, the size is what it was
    assert page.eval("JSON.parse(sessionStorage.getItem('tmk-geo')).tall.rect.w") == int(mine[2][:-2])
    seen = []

    def grow_then_move(win):
        r = page.rect(f".win[data-win={wid}] .rz.se")
        page.drag(r["cx"], r["cy"], r["cx"] + 50 + 40 * len(seen), r["cy"] + 40)      # a size of their own, then a move: that size stays
        page.pump(0.2)
        seen.append(box(page, wid))
        move(win)
    for others in (0, 1):      # alone, and with a second frontend open
        w.desk.drawers(others)
        using(w, "{size 30x10}", then=grow_then_move)
        page.pump(0.6)
        assert box(page, wid)[2:] == seen[-1][2:] and seen[-1][2] != mine[2]
        drawn = newer(w, "tall", None)
        assert w.desk._wins[wid].inst.size == (drawn["cols"], drawn["rows"])      # the app has the size of its window
    w.desk.drawers(-1)
    opened(page, w, "gauge")
    assert any("columns cut off" in x for x in uifiles.problems(newer(w, "gauge", None)))
