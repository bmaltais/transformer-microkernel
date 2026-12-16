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
    choose,
    click_tile,
    in_dock,
    move_to,
    tiles,
    until,
    wait_dock,
    wait_tile,
)
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_url, dock_ticks, opened

from tmk import cockpit as C
from tmk import webui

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
    page.pump(2)      # the clock walks the lists a few times: an offered app does not come back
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
    page.pump(1)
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
    page.pump(0.5)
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
