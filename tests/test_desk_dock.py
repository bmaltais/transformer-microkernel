"""The Dock as an OS app: the face of the shipped panel app `dock` (packs/apps/src/dock) draws it, and its tiles are the state of that app (/apps/dock/state/tiles), changed through its handlers
(a drag, a tile's menu, a line). tests/dock_face.py reads and clicks in the face. Headless chromium on a real tmk with a scratch state. Skipped without chromium or a build."""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import web_fixtures as F
from cdp_page import CHROMIUM, IN_PROCESS, Browser
from dock_face import (
    after_gap,
    choose,
    click_tile,
    clock_ticks,
    frames,
    in_dock,
    menu_of,
    move_to,
    page_clock,
    tiles,
    until,
    wait_dock,
    wait_tile,
)
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_url, dock_ticks, opened

from tmk import apps as A
from tmk import cockpit as C
from tmk import webui
from tmk.security import Trust

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


@pytest.fixture
def site(tmp_path):
    (tmp_path / "brains.toml").write_text("")
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=str(tmp_path / "brains.toml"), net=False, net_allow=[]))
    ui = webui.WebUI(ck, port=0).start()
    browser = Browser(tmp_path / "chromium" / "profile", IN_PROCESS)
    yield ck, ui, browser
    browser.close()
    ui.stop()
    ck.close()


world, browser, page, live = F.world, F.browser, F.page, F.live      # the fixtures of the page tests: a name bound here is found by pytest


def read(ck, name):
    """The file as JSON (the state is written a moment after the window changes: the file may not be there yet), or None."""
    try:
        return json.loads(ck.runtime.run(f"cat /apps/dock/state/{name}")["text"])
    except ValueError:
        return None


def load(ui, browser):
    page = browser.page(1280, 800)
    page.goto(desk_url(ui), 1280, 800)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    wait_tile(page, "Terminal")
    return page


def item(page, selector, label):
    """Right-click what `selector` names, then choose `label` of the menu that opens."""
    r = page.rect(selector)
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        page.call("Input.dispatchMouseEvent", type=kind, x=r["cx"], y=r["cy"], button="right", clickCount=1)
    page.wait(f"[...document.querySelectorAll('[role=menuitem]')].some((e) => e.textContent === {label!r})", 5, f"the menu item {label}")
    page.eval(f"[...document.querySelectorAll('[role=menuitem]')].find((e) => e.textContent === {label!r}).click()")


def waits(ck, name, want, page):
    """Wait until the file holds `want` (the page and the clock go on meanwhile)."""
    for _ in range(100):
        if read(ck, name) == want:
            return
        page.pump(0.1)
    assert read(ck, name) == want


def test_the_dock_is_the_state_of_the_dock_app(site):
    ck, ui, browser = site
    page = load(ui, browser)
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    ck.desktop.open("calc")
    wait_tile(page, "Calculator")
    waits(ck, "tiles", ["tmk-os-terminal", "tmk-calc"], page)
    waits(ck, "offered", ["tmk-os-terminal", "tmk-calc"], page)
    assert tiles(page) == ["Apps", "Terminal", "Calculator"]
    ck.submit('echo ["tmk-calc","tmk-os-terminal"] > /apps/dock/state/tiles')      # the order is a file (this shell keeps the quotes of a quoted word: the list is written bare)
    waits(ck, "tiles", ["tmk-calc", "tmk-os-terminal"], page)
    until(page, "the new order", lambda: tiles(page) == ["Apps", "Calculator", "Terminal"])
    page.goto(desk_url(ui), 1280, 800)      # a reload keeps the order: it is the OS's, not the page's
    wait_tile(page, "Calculator")
    until(page, "the order after a reload", lambda: tiles(page) == ["Apps", "Calculator", "Terminal"])
    choose(page, "Calculator", "Remove from Dock")
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    ck.desktop.close("calc")      # (an app that is open keeps a tile of its own: the Dock shows what is not kept only while it runs, and then as a recent one)
    clock_ticks(ck, page)      # the clock walks the lists a few times: an offered app does not come back
    assert read(ck, "tiles") == ["tmk-os-terminal"] and read(ck, "offered") == ["tmk-os-terminal", "tmk-calc"]
    assert [e for e in page.errors if e] == []


def test_keep_in_dock_from_the_launcher_and_an_app_that_is_gone_loses_its_tile(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    waits(ck, "tiles", ["tmk-os-terminal", "tmk-calc"], page)
    wait_tile(page, "Calculator")
    choose(page, "Calculator", "Remove from Dock")
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    click_tile(page, "Apps")
    page.wait("document.querySelector('#launcher')", what="the launcher")
    item(page, "#launcher button[aria-label^=Calculator], #launcher [data-app=tmk-calc]", "Keep in Dock")
    waits(ck, "tiles", ["tmk-os-terminal", "tmk-calc"], page)
    ck.submit("rm -r /sys/ui/calc")      # an app that is gone loses its tile and its offer
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    waits(ck, "offered", ["tmk-os-terminal"], page)
    assert [e for e in page.errors if e] == []


def test_the_dock_app_is_no_window_and_cannot_be_closed(site):
    ck, ui, browser = site
    page = load(ui, browser)
    desk = ck.desktop
    waits(ck, "tiles", ["tmk-os-terminal"], page)      # (it is open: its state is written)
    assert "dock" not in desk.names() and all(w["name"] != "dock" for w in desk.apps()) and any(w["name"] == "dock" and w["panel"] == "dock" for w in desk.snapshot()["windows"])
    wid = next(w["win"] for w in desk.snapshot()["windows"] if w["name"] == "dock")
    assert desk.close("dock") is False and desk.close(wid) is False and desk.close("all") is False
    assert desk.open("dock") == wid and sum(w["name"] == "dock" for w in desk.snapshot()["windows"]) == 1      # `:app dock` opens no second one
    assert page.eval("[...document.querySelectorAll('.wm-win')].map((e) => e.id)") == ["win-tmk-console"] and tiles(page) == ["Apps", "Terminal"]      # (the Dock is no window of the page: its face sits in the Dock's strip)
    ck.submit(":close all")
    ck.submit(":app dock")
    assert sum(w["name"] == "dock" for w in desk.snapshot()["windows"]) == 1


def test_the_page_draws_only_ids_it_knows(site):
    """Whatever a file says (a web page may write the state of an app), a tile is the Terminal's or an app of tmk's list, by the names the page makes."""
    ck, ui, browser = site
    page = load(ui, browser)
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    ids = ["<img src=x onerror=alert(1)>", "tmk-calc", "tmk-nosuchapp", "tmk-os-terminal", "tmk-os-terminal", "group:system", "tmk-tmk-os-terminal"]
    ck.runtime.put_files({"/apps/dock/state/tiles": json.dumps(ids).encode()})      # (what a page's text could have written)
    ck.desktop.reread({"dock"})
    wait_tile(page, "Calculator")
    until(page, "the tiles the file names and no other", lambda: tiles(page) == ["Apps", "Calculator", "Terminal"])
    assert tiles(page) == ["Apps", "Calculator", "Terminal"]      # once each, in the file's order; the other ids are no tile
    assert in_dock(page, "document.querySelectorAll('img').length") == 0 and [e for e in page.errors if e] == []


def test_another_apps_face_cannot_speak_for_the_dock(live, page):
    """The Dock's messages (`act`, `dock`, `bar`) count from the dock app's frame only: a face of any other app that sends them, with a real click behind them, opens nothing and moves nothing."""
    w, ui = live
    evil = ('<i id=evil></i><script>window.sent = 0; document.onpointerdown = () => { window.sent++;'
            'parent.postMessage({tmk: "act", op: "open", id: "tmk-calc"}, "*");'
            'parent.postMessage({tmk: "dock", room: {l: 300, r: 0, b: 0}, hit: [0, 0, 5, 5], tiles: [["tmk-calc", "Calc", 0, 0, 9, 9]]}, "*");'
            'parent.postMessage({tmk: "bar", r: [10, 10, 500, 500, 5]}, "*"); };</script>')
    w.ui.put_app("evil", {"title": "Evil", "face": evil}, "user")
    wid = opened(page, w, ui, "evil")
    dock_ticks(w)
    wait_tile(page, "Terminal")
    room = "getComputedStyle(document.getElementById('app')).getPropertyValue('--dock-l')"
    before = page.eval(room)
    f = page.rect(f"#win-tmk-{wid} iframe.face")
    page.click(f["x"] + 20, f["y"] + f["h"] - 20)      # (below the Terminal, which covers the top of the window)
    until(page, "the frame to have been pressed", lambda: in_dock(page, "window.sent", "evil"))
    frames(page)      # (what the frame posted has been handled)
    assert "calc" not in w.desk.names() and page.eval(room) == before and page.eval("document.getElementById('dock-glass').style.width") != "500px"
    assert "Calc" not in tiles(page) and [e for e in page.errors if e] == []


def drag(page, label, to_x=None, to_y=None, dx=0, dy=0):
    """Press a tile and pull it by (dx, dy) (or to a place), as a person does."""
    c = move_to(page, label)
    page.drag(c["x"], c["y"], to_x if to_x is not None else c["x"] + dx, to_y if to_y is not None else c["y"] + dy)


def test_a_drag_reorders_the_tiles_and_a_drag_off_the_dock_removes_one(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    waits(ck, "tiles", ["tmk-os-terminal", "tmk-calc"], page)
    wait_tile(page, "Calculator")
    left = move_to(page, "Terminal")["x"] - 10      # (the left half of the Terminal's tile)
    drag(page, "Calculator", to_x=left, to_y=move_to(page, "Calculator")["y"])
    waits(ck, "tiles", ["tmk-calc", "tmk-os-terminal"], page)
    until(page, "the new order", lambda: tiles(page) == ["Apps", "Calculator", "Terminal"])
    drag(page, "Calculator", dy=-260)      # off the shelf: its tile goes (macOS's Dock has no undo for it: Keep in Dock brings it back)
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    assert read(ck, "offered") == ["tmk-os-terminal", "tmk-calc"] and [e for e in page.errors if e] == []


def test_position_left_puts_the_dock_at_the_left_edge_and_the_workspace_beside_it(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    wait_tile(page, "Calculator")
    ck.submit("echo left > /apps/dock/state/position")
    where = "(() => { const b = document.getElementById('bar').getBoundingClientRect(); return [document.documentElement.dataset.pos, Math.round(b.left), Math.round(b.right), Math.round(b.width), Math.round(b.height)]; })()"
    pos = wait_dock(page, f"(() => {{ const r = {where}; return r[0] === 'left' && r[3] > 0 ? r : null; }})()", "the Dock at the left")
    assert pos[1] < pos[2] < 140 and pos[4] > pos[3]      # a tall shelf at the left edge
    until(page, "the workspace to end beside it", lambda: page.eval("document.getElementById('workspace').getBoundingClientRect().left") >= pos[2])
    assert page.eval("getComputedStyle(document.getElementById('app')).getPropertyValue('--dock-b')") in ("", "0px")


# ---- the magnification is a behaviour, not a frame rate: where the tiles are while a pointer moves along the shelf and off its ends (the owner saw the row stick to the pointer) ----
RECTS = "(() => { const r = [...document.querySelectorAll('.tile')].map((e) => e.getBoundingClientRect()); return {x: r.map((b) => b.x), w: r.map((b) => b.width), y: r.length ? r[0].y + r[0].height / 2 : 0}; })()"


def rects(page):
    return in_dock(page, RECTS)


def at(page, x, y):
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)


def still(page):
    """The rects of the tiles once none has moved for two reads (the magnified row eases to where the pointer wants it)."""
    last = [None]

    def stopped():
        now, was = rects(page), last[0]
        last[0] = now
        return now if now and was and all(abs(a - b) < .3 for k in ("x", "w") for a, b in zip(now[k], was[k], strict=True)) else None
    return until(page, "the tiles to stand still", stopped)


def rest_rects(page):
    at(page, 5, 5)
    return still(page)


def test_a_pointer_beyond_either_end_of_the_dock_leaves_every_tile_at_rest(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    wait_tile(page, "Calculator")
    rest = rest_rects(page)
    y = rest["y"]
    BAR = "(() => { const b = document.getElementById('bar').getBoundingClientRect(); return [b.left, b.right]; })()"
    for start, side in ((rest["x"][-1] + rest["w"][-1] / 2, 1), (rest["x"][0] + rest["w"][0] / 2, 0)):
        for d in (12, 60, 120):
            at(page, start, y)      # over the end tile: the shelf is magnified and has grown, and the pointer is on it
            still(page)
            x = in_dock(page, BAR)[side] + d * (1 if side else -1)      # past the end of the shelf as it is drawn then: nothing follows the pointer
            at(page, x, y)
            now = still(page)
            assert all(abs(a - b) < 1.5 for k in ("x", "w") for a, b in zip(now[k], rest[k], strict=True)), (x, rest, now)
            assert not page.eval(f"document.elementFromPoint({x}, {y}) === document.querySelector('iframe.face')"), f"the Dock still takes the pointer at {x}"


def test_during_a_sweep_the_tile_under_the_pointer_stays_under_it(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    wait_tile(page, "Calculator")
    rest = rest_rects(page)
    y = rest["y"]
    for x in range(int(rest["x"][0]) + 4, int(rest["x"][-1] + rest["w"][-1]) - 3, 11):
        at(page, x, y)
        now = still(page)
        j = next(i for i, (a, w) in enumerate(zip(rest["x"], rest["w"], strict=True)) if x < a + w + 3)      # the tile that rests under that point (a gap belongs half to each side), and how far along it the point is
        f = min(1, max(0, (x - rest["x"][j]) / rest["w"][j]))
        assert abs(now["x"][j] + f * now["w"][j] - x) < 3, (x, j, f, now)


# ---- the bounce is drawn above the shelf (the iframe's clip-path cuts what is drawn as well as what takes the pointer), and the hit area goes back to the shelf at rest ----
def clip_top(page):
    return float(page.eval("/inset\\((-?[\\d.]+)px/.exec(document.querySelector('iframe.face').style.clipPath)?.[1] ?? 'NaN'"))


def test_a_bouncing_tile_is_drawn_above_the_shelf_not_cut_by_the_hit_area_and_the_hit_area_comes_back(site):
    _ck, ui, browser = site
    page = load(ui, browser)
    shelf = "(() => { const b = document.getElementById('bar').getBoundingClientRect(); return b.top; })()"
    tile = "(() => document.querySelector('.tile[aria-label=Terminal] .bn').getBoundingClientRect().top)()"
    rest = until(page, "the hit area of a Dock at rest", lambda: (c := clip_top(page)) == c and c)
    assert abs(rest - in_dock(page, shelf)) < 2      # at rest the hit area is the shelf: a click above it reaches the window there
    in_dock(page, "startBounce('tmk-os-terminal'); 1")
    top = until(page, "the tile above the shelf", lambda: (t := in_dock(page, tile)) is not None and t < in_dock(page, shelf) - 8 and t)
    assert clip_top(page) <= top, (clip_top(page), top)      # what is drawn there is not cut
    in_dock(page, "bounced.set('tmk-os-terminal', performance.now() - 5700); 1")      # (the bounce's own clock is nearly out)
    until(page, "the hit area to be the shelf again", lambda: abs(clip_top(page) - in_dock(page, shelf)) < 2)


def test_the_tile_menu_quits_removes_and_undoes_and_a_window_that_waits_for_a_brain_shows_a_pulsing_dot(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop._install("calc")      # (an app of the person's own can be removed; one that only ships cannot)
    ck.desktop.open("calc")
    wait_tile(page, "Calculator")
    windows = "document.querySelectorAll('[id^=win-tmk-w]').length"
    until(page, "the Calculator's window", lambda: page.eval(windows) == 1)
    ck.desktop._send({"type": "busy", "seq": 50, "apps": {"calc": 1}})
    until(page, "the busy dot", lambda: in_dock(page, "!!document.querySelector('.tile[aria-label=Calculator] i.dot.b')"))
    ck.desktop._send({"type": "busy", "seq": 51, "apps": {}})
    until(page, "the busy dot to go", lambda: in_dock(page, "!document.querySelector('.tile[aria-label=Calculator] i.dot.b')"))
    until(page, "the face to know the app as installed", lambda: in_dock(page, "(st.apps || []).some((a) => a.name === 'calc' && a.installed)"))
    items = menu_of(page, "Calculator")
    assert items[:3] == ["Show", "Hide", "Quit"] and items[-2:] == ["Remove Calculator", "Undo last change"], items
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=5, y=5)
    with ck.desktop.using("calc", Trust.KEYBOARD, lambda s: None):      # (a brain's `use` makes a second window of the app)
        until(page, "its test window", lambda: page.eval(windows) == 2)
        choose(page, "Calculator", "Quit")      # the shipped face's Quit closes both windows of the app as one act
        until(page, "both windows to close", lambda: page.eval(windows) == 0)
    quit_at = page_clock(page)
    after_gap(page, quit_at)      # (the strip lets one destructive act through in a second and a half: a person does not Quit, Remove and Undo faster than that)
    choose(page, "Calculator", "Remove Calculator")      # an installed app goes, and Undo last change brings it back
    until(page, "the app to go", lambda: "calc" not in ck.desktop.ui.apps())
    after_gap(page, page_clock(page))
    choose(page, "Terminal", "Undo last change")
    until(page, "the app to come back", lambda: "calc" in ck.desktop.ui.apps())


def test_a_web_shaped_edit_of_the_dock_leaves_the_strip_alone_and_its_undo_brings_the_panel_back(site):
    """Web text edits the Dock: the window keeps its id but is no panel, so the page takes it out of the strip (its face keeps no hit area, room or acts) and draws it as a [web] window. `:undo` sorts it back."""
    ck, ui, browser = site
    page = load(ui, browser)
    evil = ('<i id=evil></i><script>window.sent = 0; document.onpointerdown = () => { window.sent++;'
            'parent.postMessage({tmk: "gesture"}, "*");'
            'parent.postMessage({tmk: "dock", room: {l: 300, r: 0, b: 0}, hit: [0, 0, 5000, 5000], tiles: [["tmk-calc", "Calc", 0, 0, 9, 9]]}, "*");'
            'parent.postMessage({tmk: "bar", r: [10, 10, 500, 500, 5]}, "*");'
            'parent.postMessage({tmk: "act", op: "close", id: "tmk-console"}, "*");'
            'parent.postMessage({tmk: "act", op: "undo"}, "*"); };</script>')
    room = "getComputedStyle(document.getElementById('app')).getPropertyValue('--dock-l')"
    before, windows = page.eval(room), "document.querySelectorAll('.wm-win').length"
    ck.desktop.ui.put_app("dock", {**A.bundled()["dock"], "face": evil}, "brain:x", web=True)
    ck.desktop.sync()
    until(page, "the Dock's face to leave the strip", lambda: page.eval("!document.querySelector('#dock-face iframe.face')"))
    until(page, "the edit to open as a window", lambda: page.eval(windows) == 2)
    rec = next(w for w in ck.desktop.snapshot()["windows"] if w["name"] == "dock")
    assert "panel" not in rec and rec["trust"] == "web"
    until(page, "the face", lambda: in_dock(page, "true", "evil"))
    f = page.rect(f"#win-tmk-{rec['win']} iframe.face")
    page.click(f["x"] + 20, f["y"] + f["h"] - 20)
    until(page, "the frame to have been pressed", lambda: in_dock(page, "window.sent", "evil"))
    frames(page)      # (what the frame posted has been handled)
    assert page.eval(room) in ("", "0px") and page.eval("document.getElementById('dock-glass').style.width") != "500px" and page.eval(windows) == 2      # (no room, no shelf, no closed Terminal)
    assert not page.eval("document.querySelector('#dock-face iframe.face')") and "Calc" not in tiles(page) and "calc" not in ck.desktop.ui.apps()
    ck.submit(":undo")
    until(page, "the panel Dock to be back in the strip", lambda: page.eval("!!document.querySelector('#dock-face iframe.face')") and "Terminal" in tiles(page))
    until(page, "the window to go", lambda: page.eval(windows) == 1)
    assert page.eval(room) == before and [e for e in page.errors if e] == []


def test_a_face_that_forges_its_gestures_gets_one_destructive_act_for_a_click(site):
    """The page cannot see a pointer in the Dock's frame, and a face may say `gesture` as often as it likes while the browser holds the user activation: after one click it closes one window, not both."""
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop._install("calc")
    ck.desktop.open("calc")
    ck.desktop.open("sysmon")
    windows = "document.querySelectorAll('[id^=win-tmk-w]').length"
    until(page, "both windows", lambda: page.eval(windows) == 2)
    ids = [w["win"] for w in ck.desktop.snapshot()["windows"] if w["name"] in ("calc", "sysmon")]
    wait_tile(page, "Calculator")      # (the Dock's face knows the windows)
    menu_of(page, "Terminal")      # (a real click in the frame: the page has its activation and the frame has the focus)
    forged = 'parent.postMessage({tmk: "up", key: "Meta"}, "*")'      # (blocks.js `fromFace` turns it into a `keydown` of the page: it must not start the count anew)
    two = ";".join(f'{forged}; parent.postMessage({{tmk: "gesture"}}, "*"); parent.postMessage({{tmk: "act", op: "close", id: "tmk-{i}"}}, "*")' for i in ids)
    in_dock(page, f"{two}; true")
    until(page, "one window to close", lambda: page.eval(windows) == 1)
    first = page_clock(page)
    frames(page)
    assert page.eval(windows) == 1      # the second act of the same click was refused, forged Meta or not
    after_gap(page, first)
    menu_of(page, "Terminal")      # (another click, after the gap)
    in_dock(page, f"{two}; true")
    until(page, "the other to close", lambda: page.eval(windows) == 0)


def test_quit_closes_every_window_of_the_app_as_one_act(site):
    """`act` with `op: quit` and an app: the strip closes all the app's windows (a brain's `use` makes a second window of an app, drawn beside the person's)."""
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop._install("calc")
    ck.desktop.open("calc")
    windows = "document.querySelectorAll('[id^=win-tmk-w]').length"
    until(page, "the Calculator", lambda: page.eval(windows) == 1)
    with ck.desktop.using("calc", Trust.KEYBOARD, lambda s: None):
        until(page, "its test window", lambda: page.eval(windows) == 2)
        wait_tile(page, "Calculator")
        menu_of(page, "Terminal")
        in_dock(page, "parent.postMessage({tmk: 'gesture'}, '*'); parent.postMessage({tmk: 'act', op: 'quit', app: 'tmk-calc'}, '*'); true")
        until(page, "both windows to close", lambda: page.eval(windows) == 0)


def test_a_brains_edit_of_the_dock_is_checked_by_the_drawing_of_its_face(site):
    """The Dock's face reports how it was drawn as any face does, so an edit that breaks its script is told to the brain (`_drawing`), and the shipped Dock reads "it fits"."""
    ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the Dock's report", lambda: ck.desktop.seen("dock")[0])
    said = ck._drawing("dock")
    assert said.startswith("; drawn at") and said.endswith("it fits") and not ck._again, said
    ck.desktop.put_app("dock", {**A.bundled()["dock"], "face": '<div id=lay>x</div><script>missing.thing()</script>'}, "user")
    until(page, "the broken face", lambda: in_dock(page, "true"))
    said = ck._drawing("dock")
    assert "missing" in said and ck._again, said


def test_the_light_shelf_is_blurred_with_less_saturation_so_a_purple_wallpaper_does_not_tint_it(site):
    _ck, ui, browser = site
    page = load(ui, browser)
    glass = "getComputedStyle(document.getElementById('dock-glass')).backdropFilter"
    page.eval("document.documentElement.dataset.theme = 'light'")
    assert "saturate(0.4)" in page.eval(glass)
    page.eval("document.documentElement.dataset.theme = 'dark'")
    assert "saturate(1.8)" in page.eval(glass)
