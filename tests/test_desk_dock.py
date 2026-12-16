"""The Dock as an OS app (9d): its tiles are the state of the shipped panel app `dock` (/apps/dock/state/tiles), read by the page from that app's frame and changed through its handlers.
Headless chromium on a real tmk with a scratch state. Skipped without chromium or a build."""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from cdp_page import CHROMIUM, Browser
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_url

from tmk import cockpit as C
from tmk import webui

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


@pytest.fixture
def site(tmp_path):
    (tmp_path / "brains.toml").write_text("")
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=str(tmp_path / "brains.toml"), net=False, net_allow=[]))
    ui = webui.WebUI(ck, port=0).start()
    browser = Browser(tmp_path / "chromium" / "profile")
    yield ck, ui, browser
    browser.close()
    ui.stop()
    ck.close()


def tiles(page):
    return page.eval("[...document.querySelectorAll('#dock .dock-tile')].map((e) => e.getAttribute('aria-label'))")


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
    page.wait("document.querySelector('#dock [aria-label=Terminal]')", 10, "the Terminal's tile")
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
    page.wait("document.querySelector('#dock [aria-label=Calculator]')", 10, "a new app's tile")
    waits(ck, "tiles", ["tmk-os-terminal", "tmk-calc"], page)
    waits(ck, "offered", ["tmk-os-terminal", "tmk-calc"], page)
    assert tiles(page) == ["Apps", "Terminal", "Calculator"]
    item(page, "#dock [aria-label=Calculator]", "Move Left")      # a tile's menu changes the file
    waits(ck, "tiles", ["tmk-calc", "tmk-os-terminal"], page)
    assert tiles(page) == ["Apps", "Calculator", "Terminal"]
    page.goto(desk_url(ui), 1280, 800)      # a reload keeps the order: it is the OS's, not the page's
    page.wait("document.querySelector('#dock [aria-label=Calculator]')", 10, "the Dock after a reload")
    assert tiles(page) == ["Apps", "Calculator", "Terminal"]
    item(page, "#dock [aria-label=Calculator]", "Remove from Dock")
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    ck.desktop.close("calc")      # (an app that is open keeps a tile of its own: the Dock shows what is not kept only while it runs)
    page.wait("!document.querySelector('#dock [aria-label=Calculator]')", 5, "the tile to go")
    page.pump(2)      # the clock walks the lists a few times: an offered app does not come back
    assert read(ck, "tiles") == ["tmk-os-terminal"] and read(ck, "offered") == ["tmk-os-terminal", "tmk-calc"]
    assert [e for e in page.errors if e] == []


def test_keep_in_dock_from_the_launcher_and_a_line_that_reorders(site):
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    waits(ck, "tiles", ["tmk-os-terminal", "tmk-calc"], page)
    ck.submit('echo ["tmk-calc","tmk-os-terminal"] > /apps/dock/state/tiles')      # a line reorders the Dock (this shell keeps the quotes of a quoted word: the list is written bare)
    page.wait("JSON.stringify([...document.querySelectorAll('#dock .dock-tile')].map((e) => e.getAttribute('aria-label'))) === '[\"Apps\",\"Calculator\",\"Terminal\"]'", 5, "the new order")
    item(page, "#dock [aria-label=Calculator]", "Remove from Dock")
    waits(ck, "tiles", ["tmk-os-terminal"], page)
    page.click_on("#dock-launcher")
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
    assert page.eval("[...document.querySelectorAll('.wm-win')].map((e) => e.id)") == ["win-tmk-console"] and tiles(page) == ["Apps", "Terminal"]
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
    page.wait("document.querySelector('#dock [aria-label=Calculator]')", 5, "the one tile of the list that is an app")
    page.pump(1)
    assert tiles(page) == ["Apps", "Calculator", "Terminal"]      # once each, in the file's order; the other ids are no tile
    assert page.eval("document.querySelectorAll('#dock img').length") == 0 and [e for e in page.errors if e] == []
