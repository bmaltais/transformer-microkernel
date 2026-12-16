"""What a brain reads of a face (tmk/web/face/bridge.js measures the page, blocks.js `faceTell` says it, `Desktop.drew` keeps it, `uifiles` words it), in the real page (headless chromium,
tests/cdp_page.py): a face with a button that a narrow window cuts and one that a box covers there, read as `layout` and `screen`, judged by a brain's `use` with `{size}` and `fits`
at a small size and a large one, the user's size back after, and what a face says that is not a measure (a message of its own making) dropped with no error."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import test_desk_page as P
import web_fixtures as F
from test_desk_page import in_face, until
from test_desk_sees import box, newer, opened, wait_until
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page

from tmk import appspec, uifiles
from tmk.security import Trust

world, browser, page, live, face_page = F.world, F.browser, F.page, F.live, P.face_page      # the fixtures (`face_page`: a browser whose debugger reaches into a face)
pytestmark = F.MARKS

# a page with a button that is 400 px wide (a narrow window cuts it: the body hides what is past it) and one that a box covers when the window is narrow (a media query shows the box)
PAD = {"title": "Pad", "window": {"w": 520, "h": 300}, "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}},
       "face": "<style>body{margin:0;overflow:hidden}#wide{width:400px}#save{position:absolute;left:10px;top:80px;width:120px;height:30px}"
               "#box{display:none;position:absolute;left:0;top:70px;width:200px;height:60px;background:#444}@media (max-width:330px){#box{display:block}}</style>"
               "<h1>Pad</h1><button id=wide data-call=inc>Reset the whole board</button><button id=save data-call=inc>Save</button><div id=box></div>"}


def using(w, *lines, then=None):
    with w.desk.using("pad", Trust.MODEL, time.sleep) as use:
        got = appspec.play_lines(use, list(lines), use.wait)
        then and then(use)
    return got


def test_a_brain_reads_a_face_and_judges_it_at_a_small_size_and_a_large_one_and_the_users_size_comes_back(live, page):
    w, ui = live
    w.ui.put_app("pad", PAD, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "pad")
    first, mine = newer(w, "pad", None), box(page, wid)
    frame = w.desk.seen("pad")[1]
    here = uifiles.layout(first, frame)
    assert uifiles.problems(first) == [] and "face.1 heading \"Pad\"" in here and ": it fits" in here, here      # the window of the user: nothing is wrong
    assert 'face.2 button "Reset the whole board"' in here and 'face.3 button "Save"' in here
    assert "Reset the whole board" in uifiles.screen(frame, report=first) and uifiles.screen(frame, 0, first) is None
    seen = {}

    def small(use):
        report, frame, _ = w.desk.seen(use._w)      # (the test window's: a use never resizes the person's)
        seen.update(layout=uifiles.layout(report, frame), box=box(page, wid), cols=(report["cols"], report["rows"]))
    right, of, wrong = using(w, "{size 70x25} | fits", "{size 30x12} | fits", then=small)
    assert (right, of) == (1, 2), wrong      # it fits at 70x25 and not at 30x12
    assert wrong[0].startswith("line 2: ") and wrong[0].count("face.") >= 2, wrong
    assert 'face.2 button "Reset the whole board"' in wrong[0] and "cut by the window edge (" in wrong[0] and "px past the right" in wrong[0]
    assert 'face.3 button "Save"' in wrong[0] and "covered (by div#box)" in wrong[0]
    assert seen["cols"] == (30, 12) and seen["box"] == mine      # the test window was that size while the brain looked, the person's kept its own: `layout` names both
    assert 'face.2 button "Reset the whole board"' in seen["layout"] and "cut by the window edge" in seen["layout"] and "covered (by div#box)" in seen["layout"]
    back = w.desk.seen("pad")[0]
    assert box(page, wid) == mine and (back["cols"], back["rows"]) == (first["cols"], first["rows"]) and uifiles.problems(back) == []      # the person's own size never changed, and a face that fits there


def test_a_test_window_is_measured_before_the_brain_first_reads_it(live, page):
    w, ui = live
    w.ui.put_app("pad", PAD, "user")
    desk_page(page, ui, (1100, 900))
    with w.desk.using("pad", Trust.MODEL, time.sleep) as use:
        assert uifiles.NOT_DRAWN not in use.screen() and "Reset the whole board" in use.screen()      # (the first read of the use already has the page's text, so `now:` is not the whole face)


def test_a_face_that_is_not_drawn_has_no_layout_and_one_that_fits_says_so(live, page):
    w, ui = live
    w.ui.put_app("pad", {**PAD, "face": "<h1>Hello</h1><p>nothing wrong here</p>"}, "user")
    desk_page(page, ui, (1100, 900))
    w.desk.open("pad")
    report = newer(w, "pad", None)
    frame = w.desk.seen("pad")[1]
    assert uifiles.problems(report) == [] and uifiles.screen(frame, report=report).split() == ["Hello", "nothing", "wrong", "here"]
    assert uifiles.layout(None, frame) == "not drawn: no window of a frontend shows it\n" and uifiles.screen(frame) == uifiles.NOT_DRAWN
    with w.desk.using("pad", Trust.MODEL, time.sleep) as use:
        right, of, wrong = appspec.play_lines(use, ["{size 40x15} | fits"], use.wait)
    assert (right, of, wrong) == (1, 1, [])



def test_a_pill_face_keeps_its_report_and_its_look_says_the_capped_corners(live, page):
    w, ui = live      # (99999px and calc(infinity * 1px) are the pill idiom; a number past the look's cap must not cost the face its report)
    w.ui.put_app("pill", {**PAD, "face": "<style>:root{--r:99999px}</style><button style='border-radius:calc(infinity * 1px)'>Go</button>"}, "user")
    desk_page(page, ui, (1100, 900))
    w.desk.open("pill")
    report = newer(w, "pill", None)
    text = uifiles.layout(report, w.desk.seen("pill")[1])
    assert "Go" in text and "corners 10000px (controls 10000px)" in text, text

LOOK = {"r": 18, "ctl": None, "ff": "Geist", "fs": 14, "ac": "#9b8cff", "bg": "transparent", "fg": "#f6f6f9", "gap": 12}


def test_what_a_face_says_that_is_not_a_measure_is_dropped_and_no_brain_hears_of_it(face_page, live):
    page = face_page
    w, ui = live
    w.ui.put_app("pad", PAD, "user")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "pad")
    good = newer(w, "pad", None)
    page.eval("window.__posts = 0; const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('desk_seen')) window.__posts++; return f(u, o); };")
    until(page, "the face's script", lambda: in_face(page, "document.getElementById('save') !== null"))
    # each with this document's own id, the frame's rev and the face's true size: only the page's own check of the fields (`faceReport`) stands in the way
    forge = lambda msg: in_face(page, f"parent.postMessage({{...{json.dumps(msg)}, doc: location.pathname.split('/').pop(), rev: {good['rev']}, w: innerWidth, "
                                      "h: innerHeight}, '*') || 1")
    wide = ("x" * 7000, [{"k": "button", "l": "y", "x": 0, "y": 0, "w": 1, "h": 1, "p": []}] * 201)
    for msg in ({"tmk": "seen"}, {"tmk": "seen", "rev": 1, "w": 5, "h": 5, "sw": 5, "sh": 5, "text": "t", "controls": "not a list", "errors": []},
                {"tmk": "seen", "rev": 1, "w": 5, "h": 5, "sw": 5, "sh": 5, "text": wide[0], "controls": [], "errors": []},
                {"tmk": "seen", "rev": 1, "w": 5, "h": 5, "sw": 5, "sh": 5, "text": "t", "controls": wide[1], "errors": []},
                {"tmk": "seen", "rev": 1, "w": 5, "h": 5, "sw": 5, "sh": 5, "text": "t", "controls": [{"k": "button", "l": "y", "x": 0, "y": 0, "w": 1, "h": 1, "p": [["bogus", "z"]]}], "errors": []},
                {"tmk": "seen", "rev": 1, "w": 5, "h": 5, "sw": 5, "sh": 5, "text": "t", "controls": [], "errors": [], "extra": 1},
                # everything right but the look (what a face says of its own looks is data too, and not trusted to be small or well made)
                *({"tmk": "seen", "rev": 1, "w": 5, "h": 5, "sw": 5, "sh": 5, "text": "t", "controls": [], "errors": [], **({"look": {**LOOK, **bad}} if bad is not None else {})}
                  for bad in (None, {"extra": 1}, {"ff": "f" * 61}, {"ac": "red"}, {"bg": "url(x)"}, {"r": -1}, {"r": 1.5}, {"ctl": "11"}, {"gap": 10**5}))):
        assert forge(msg) == 1
    page.pump(0.5)
    assert page.eval("window.__posts") == 0 and w.desk.seen("pad")[0] is good      # none of them reached the server
    assert not any("seen" in str(e.get("text", "")) for e in w.ck.events())
    assert [e for e in page.errors if e] == []      # (the frame's CSP names no directive Chromium does not know)
    page.eval("document.querySelector('.tmk-app iframe.face').style.width = '300px'")      # a measure of its own still goes through
    assert wait_until(lambda: w.desk.seen("pad")[0] is not good and w.desk.seen("pad")[0]["face"]["w"] <= 300, 5)
