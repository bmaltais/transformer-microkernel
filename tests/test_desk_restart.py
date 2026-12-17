"""A tmk that restarts under a page that stays open (the trial's `restart.sh`, a laptop that slept): the page takes a new token, and with it the new server. What it knew of the old one
(the Dock's frame number, which a new server counts again from 1) must go, or the new Dock's frames look old and an edit of the Dock never reaches the screen."""
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from cdp_page import CHROMIUM, IN_PROCESS, Browser
from dock_face import tiles, until, wait_tile
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_url

from tmk import cockpit as C
from tmk import webui

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


def start(tmp_path, port=0):
    (tmp_path / "brains.toml").write_text("")
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=str(tmp_path / "brains.toml"), net=False, net_allow=[]))
    return ck, webui.WebUI(ck, port=port).start()


def dock_rev(ck):
    """The frame number of the Dock now (the panel apps open on a thread of their own at start: wait for it)."""
    for _ in range(100):
        for w in ck.desktop.snapshot()["windows"]:
            if w.get("panel") == "dock":
                return w["frame"]["rev"]
        time.sleep(0.1)
    raise AssertionError("the Dock did not open")


def test_the_dock_of_a_restarted_tmk_is_drawn_by_a_page_that_stayed_open(tmp_path):
    ck, ui = start(tmp_path)
    browser = Browser(tmp_path / "chromium" / "profile", IN_PROCESS)
    try:
        page = browser.page(1280, 800)
        page.goto(desk_url(ui), 1280, 800)
        page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
        wait_tile(page, "Terminal")
        ck.desktop.open("calc")
        wait_tile(page, "Calculator")
        for order in ('["tmk-calc","tmk-os-terminal"]', '["tmk-os-terminal","tmk-calc"]', '["tmk-calc","tmk-os-terminal"]'):      # the Dock's frame number climbs with every change of it
            ck.submit(f"echo '{order}' > /apps/dock/state/tiles")
            page.pump(0.8)
        assert dock_rev(ck) >= 3
        port = ui.port
        ui.stop()
        ck.close()
        ck, ui = start(tmp_path, port)      # the same address, a new token, a Dock that counts from 1
        assert dock_rev(ck) < 3
        ck.desktop.open("calc")
        wait_tile(page, "Calculator", 20)      # (the page finds the new server by itself: its old token is refused, it asks for the new one)
        ck.submit("""echo '["tmk-os-terminal","tmk-calc"]' > /apps/dock/state/tiles""")
        until(page, "the new order in the page's Dock", lambda: tiles(page) == ["Apps", "Terminal", "Calculator"], 15)
    finally:
        browser.close()
        ui.stop()
        ck.close()


def test_the_terminal_keeps_the_place_and_size_a_person_gave_it_across_a_reload(tmp_path):
    ck, ui = start(tmp_path)
    browser = Browser(tmp_path / "chromium" / "profile", IN_PROCESS)
    try:
        page = browser.page(1280, 800)
        page.goto(desk_url(ui), 1280, 800)
        page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
        box = "(() => { const r = document.getElementById('win-tmk-console').getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(Math.round); })()"
        x, y, w, h = page.eval(box)
        page.drag(x + w - 2, y + h - 2, x + w + 118, y + h + 78)      # the corner
        page.pump(0.3)
        page.drag(x + 200, y + 18, x + 260, y + 58)      # the title bar
        page.pump(0.3)
        given = page.eval(box)
        assert given[2] > w + 80 and given[3] > h + 40 and given[0] > x and given[1] > y, (given, [x, y, w, h])
        page.goto(desk_url(ui), 1280, 800)
        page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
        page.pump(0.5)
        assert page.eval(box) == given
    finally:
        browser.close()
        ui.stop()
        ck.close()
