"""What the desk says it drew (`desktop/overlay/reports.ts`: `desk_drew`, `desk_size` and the room of a brain's `use`), read back through `uifiles`, in the real page (headless chromium,
tests/cdp_page.py) against what a person sees there (a window that scrolls): one set of small apps, the rounding, the answer of `fits` after a click, a page in the background, the cost,
a brain's {size} in a use, and the window the user is in (`desk_focus`)."""
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import web_fixtures as F
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import counter, desk_page, settle, ticks

from tmk import appspec, uifiles, webui
from tmk.security import Trust

world, browser, page, live = F.world, F.browser, F.page, F.live      # the fixtures
pytestmark = F.MARKS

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


def wait_until(fn, seconds=5):
    end = time.monotonic() + seconds
    while not fn() and time.monotonic() < end:
        time.sleep(0.02)
    return fn()


def win(wid):
    return f"#win-tmk-{wid}"


def opened(page, w, name):
    """Open an app on a page that is loaded; its window id once the window is drawn."""
    wid = w.desk.open(name)
    page.wait(f"document.querySelector('{win(wid)} .wbody')", what=f"the window of {name}")
    return wid


def scrolls(page, wid):
    """What a person sees: the body of the window has a scroll bar."""
    return page.eval(f"(() => {{ const b = document.querySelector('{win(wid)} .wbody'); return b.scrollHeight > b.clientHeight || b.scrollWidth > b.clientWidth; }})()")


def newer(w, name, before, seconds=5):
    """The report of the window `name` once it is not the one `before`."""
    end = time.monotonic() + seconds
    while (r := w.desk.seen(name)[0]) is before and time.monotonic() < end:
        time.sleep(0.02)
    assert r is not before, f"no new report of {name}"
    return r


def test_the_page_says_what_a_person_sees_there_in_the_words_of_the_terminal(live, page):
    w, ui = live
    for name, (size, view, _) in APPS.items():
        w.ui.put_app(name, {"title": name, "window": {"w": size[0], "h": size[1]}, "on": {"go": {"do": []}}, "view": view}, "user")
    desk_page(page, ui, (1400, 900))
    wins = {name: opened(page, w, name) for name in APPS}
    for name, (_, _, sees) in APPS.items():
        report = newer(w, name, None)
        said = uifiles.problems(report)
        assert bool(said) == sees == (scrolls(page, wins[name]) != (name == "column")), (name, said)
    got = {name: w.desk.seen(name)[0] for name in APPS}
    cut = [int(x.split(": ", 1)[1].split()[0]) for x in uifiles.problems(got["cells"])]
    assert len(cut) == 1 and 80 - got["cells"]["cols"] - 1 <= cut[0] <= 80 - got["cells"]["cols"]      # 80 columns in the room of the window (the part of a column past its edge counts)
    assert uifiles.problems(got["column"]) == [] and got["column"]["need"] == got["column"]["rows"]      # (the terminal says the same of a table: it scrolls itself)
    assert got["tall"]["need"] > got["tall"]["rows"] and "rows out of sight" in uifiles.problems(got["tall"])[0]
    assert got["column"]["blocks"][0]["out"] == got["scrolls"]["blocks"][0]["out"] == 0
    assert uifiles.problems(got["below"]) == ["view.1: 1 of 1 rows out of sight"]
    assert any(x.startswith("view.14: ") and "rows out of sight" in x for x in uifiles.problems(got["buried"]))      # (a table wholly out, in the words of any block)
    assert got["peek"]["blocks"][10]["out"] == 0 or any(x.startswith("view.10: ") for x in uifiles.problems(got["peek"]))
    assert [b["type"] for b in got["panes"]["blocks"]] == ["text", "text"] and got["panes"]["blocks"][1]["x"] > 0      # two columns, the types the frame's own
    lines = page.eval(f"(() => {{ const r = document.createRange(); r.selectNodeContents(document.querySelector('{win(wins['label'])} .buttons button')); return r.getClientRects().length; }})()")
    assert lines > 1      # the label wraps in its tile: none of it is cut
    assert got["label"]["blocks"][0]["cut"] == 0


def test_a_window_that_fits_in_pixels_never_reads_as_wrong_and_one_that_does_not_never_reads_as_right(live, page):
    w, ui = live
    w.ui.put_app("rows", {"title": "Rows", "window": {"w": 420, "h": 300}, "view": [{"type": "text", "text": f"row {i}"} for i in range(5)]}, "user")
    desk_page(page, ui)
    wid = opened(page, w, "rows")
    body = f"document.querySelector('{win(wid)} .wbody')"
    page.eval(f"{body}.style.flex = 'none'; {body}.style.height = '50px'")
    need = page.eval(f"{body}.scrollHeight")      # the pixels of the content with the body's padding
    for d in (-3, -1, 0, 1, 3, 0, -1):      # the body a few pixels short, exact and roomy, in both directions
        page.eval(f"{body}.style.height = '{need + d}px'")
        time.sleep(0.3)      # (a report of the new size: a size that rounds to the same rows is not told, so the body's own is looked at)
        report = w.desk.seen("rows")[0]
        assert bool(uifiles.problems(report)) == (d < 0) == scrolls(page, wid), (d, report)


def test_fits_after_a_click_is_of_the_window_after_it_and_a_page_in_the_background_costs_the_wait_not_a_hang(live, page):
    w, ui = live
    w.ui.put_app("grow", GROW, "user")
    desk_page(page, ui)
    wid = opened(page, w, "grow")
    first = newer(w, "grow", None)
    assert uifiles.problems(first) == []
    with w.desk.using("grow", Trust.MODEL, lambda s: None) as use:
        right, of, wrong = appspec.play_lines(use, ["[Grow] | fits"], use.wait)
    assert (right, of) == (0, 1) and "out of sight" in wrong[0], wrong      # the report is of the frame the click made, not of the one before it
    page.eval("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true }); document.dispatchEvent(new Event('visibilitychange'))")
    w.desk.close(wid)
    wid = opened(page, w, "grow")      # a window the background page does not draw
    start = time.monotonic()
    with w.desk.using("grow", Trust.MODEL, lambda s: None) as use:
        wrong = appspec.play_lines(use, ["fits"], use.wait)[2]
    assert "cannot be known here" in wrong[0] and 0.9 < time.monotonic() - start < 3, (wrong, time.monotonic() - start)      # at most the wait, and no hang
    page.eval("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")      # the page is seen again: it draws, and says so
    assert newer(w, "grow", None)["rev"] == w.desk.seen("grow")[1]["rev"]


def test_measuring_waits_for_the_window_to_be_still_and_costs_one_read_of_the_layout(live, page):
    w, ui = live
    w.ui.put_app("fast", counter(window={"w": 420, "h": 300}), "user")
    desk_page(page, ui)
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


# ---- a brain's {size} in a use: the page makes the room ------------------------------------------------------------------------------------
TALL = {"title": "Tall", "window": {"w": 420, "h": 300}, "state": {"cols": 0}, "on": {"resized": {"args": ["c", "r"], "do": [{"set": {"cols": "=c"}}]}},
        "view": [{"type": "text", "text": f"row {i}"} for i in range(14)]}


def box(page, wid):
    return page.eval(f"(() => {{ const s = document.querySelector('{win(wid)}').style; return [s.left, s.top, s.width, s.height]; }})()")


def reconnect(page, ui):
    """The server ends the stream (as a lost connection does); the page asks for a snapshot again."""
    with ui._lock:
        for c in ui._clients:
            c.push(webui._DROP)


def using(w, *lines, then=None):
    """The lines worked on the open window of `tall` (the turn's pause is a real one); `then` looks at the window before the use ends."""
    with w.desk.using("tall", Trust.MODEL, time.sleep) as use:
        got = appspec.play_lines(use, list(lines), use.wait)
        then and then(use)
    return got


def test_a_size_in_a_use_really_resizes_the_window_in_the_page_fits_is_judged_there_and_the_users_size_comes_back(live, page):
    w, ui = live
    w.ui.put_app("tall", TALL, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "tall")
    first, mine = newer(w, "tall", None), box(page, wid)
    seen = {}

    def mid(use):
        tid = use._w.id      # (a use works its own test window: the size goes there, and the person's window is never resized)
        seen.update(report=w.desk.seen(use._w)[0], box=box(page, tid), scrolls=scrolls(page, tid), cols=use.state["cols"], mine=box(page, wid))
    right, of, wrong = using(w, "{size 60x30} | fits", "{size 60x15} | fits", then=mid)
    assert (right, of) == (1, 2) and "rows out of sight" in wrong[0] and wrong[0].startswith("line 2: "), wrong      # 14 lines need 21 rows: they fit in 30, not in 15
    assert (seen["report"]["cols"], seen["report"]["rows"], seen["cols"]) == (60, 15, 60) and seen["box"] != mine and seen["scrolls"]      # the test window was that size: the app heard it, a person sees a scroll bar
    assert seen["mine"] == mine      # the person's own window kept its pixels while it was
    back = w.desk.seen("tall")[0]
    assert (back["cols"], back["rows"]) == (first["cols"], first["rows"]) and box(page, wid) == mine and w.desk.seen("tall")[2] is not None      # the user's own, the same pixels, the same size for the app


def test_a_room_the_page_cannot_give_fails_the_line_and_a_drag_by_the_user_ends_it(live, page):
    w, ui = live
    w.ui.put_app("tall", TALL, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "tall")
    newer(w, "tall", None)
    mine, held = box(page, wid), {}

    def drag(use):
        was, se = box(page, wid), page.rect(f"{win(wid)} .wm-edge-se")
        page.drag(se["cx"], se["cy"], se["cx"] - 80, se["cy"] - 40)      # the user pulls the corner while the room is on: this is the size they chose
        page.wait(f"document.querySelector('{win(wid)}').offsetWidth < {int(was[2][:-2]) - 70}", what="the user's resize")
        page.resize(1100, 880)      # the page fits every window again: the user's size is still what shows
        page.pump(0.3)
        held["box"] = box(page, wid)
    right, of, wrong = using(w, "{size 300x30} | fits", "{size 60x24} | fits", then=drag)
    assert (right, of) == (1, 2) and re.fullmatch(r"line 1: \{size 300x30\}: cannot be 300x30 here: the window gets \d+x\d+(, at most [\d a-z]+)?", wrong[0])      # (a window as big as the page: the room it has)
    page.pump(0.4)
    assert box(page, wid) == held["box"] != mine      # the end of the use did not take it back


def test_a_snapshot_leaves_no_temporary_room_in_the_page(live, page):
    w, ui = live
    w.ui.put_app("tall", TALL, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "tall")
    newer(w, "tall", None)
    mine = box(page, wid)

    def after(use):
        tid = use._w.id      # (the room is the test window's: the person's own is never resized)
        assert box(page, tid)[2:] != mine[2:] and box(page, wid) == mine
        reconnect(page, ui)      # the page connects again: the snapshot says nothing of a room
        page.wait(f"(() => {{ const s = document.querySelector('{win(tid)}').style; return [s.width, s.height].join() === {','.join(mine[2:])!r}; }})()", what="the test window at the size of the app, with no room")      # (its place is its own: it cascades)
        assert box(page, wid) == mine
    using(w, "{size 60x20}", then=after)


def test_a_move_by_the_users_hand_in_a_use_keeps_their_size_and_a_label_cut_by_an_ellipsis_is_cut(live, page):
    w, ui = live
    w.ui.put_app("tall", TALL, "user")
    w.ui.put_app("gauge", {"title": "Gauge", "window": {"w": 260, "h": 300}, "view": [{"type": "meters", "items": [{"label": "A meter label that is far too long to show " * 3, "value": 0.5, "text": "50%"}]}]}, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "tall")
    newer(w, "tall", None)
    mine = box(page, wid)

    def move(use):
        r = page.rect(f"{win(wid)} .wm-name")
        page.drag(r["cx"], r["cy"], r["cx"] - 60, r["cy"] + 30)      # the user moves the window by its title bar
        page.pump(0.4)
    using(w, "{size 30x10}", then=move)
    page.pump(0.6)
    after = box(page, wid)
    assert (after[2], after[3]) == (mine[2], mine[3]) and (after[0], after[1]) != (mine[0], mine[1])      # the place is theirs now, the size is what it was
    seen = []

    def grow_then_move(use):
        r = page.rect(f"{win(wid)} .wm-edge-se")
        page.drag(r["cx"], r["cy"], r["cx"] + 50 + 40 * len(seen), r["cy"] + 40)      # a size of their own, then a move: that size stays
        page.pump(0.2)
        seen.append(box(page, wid))
        move(use)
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


def test_a_window_the_person_clicks_or_focuses_is_the_one_used_last_and_a_resize_of_the_page_stamps_none(live, page):
    w, ui = live
    w.ui.put_app("first", counter(title="First"), "user")
    w.ui.put_app("second", counter(title="Second"), "user")
    desk_page(page, ui)
    a = opened(page, w, "first")
    b = opened(page, w, "second")
    assert w.desk.last_used() == "second"
    r = page.rect(f"{win(a)} .wm-name")
    page.click(r["cx"], r["cy"])      # the title bar of the first: no button, no event to the app
    assert wait_until(lambda: w.desk.last_used() == "first"), w.desk.last_used()
    page.wait(f"document.querySelector('{win(a)}').contains(document.activeElement)", what="the page to give the first window its keys")
    settle(page)      # (the click's own pointerup gives the manager's window the keys once more: a focus given before it is taken back)
    page.eval(f"document.querySelector('{win(b)} .tmk-app').focus()")      # a focus alone, as the keys of the page give it
    assert wait_until(lambda: w.desk.last_used() == "second"), w.desk.last_used()
    page.eval("window.dispatchEvent(new Event('resize'))")      # a resize of the page may reach every window: it stamps none
    settle(page)
    assert w.desk.last_used() == "second"
