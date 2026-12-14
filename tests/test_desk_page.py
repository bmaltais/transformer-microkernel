"""The new desktop (/desk/, built by desktop/build.sh) in headless chromium on a real tmk with a scratch state: its Terminal, the launcher and an app's window,
a click in the app, the list of apps following the server, and nothing the content policy refuses. Skipped without chromium or a build."""
import shutil
import sys
import tempfile
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from cdp_page import CHROMIUM, Browser

from tmk import cockpit as C
from tmk import webui

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


@pytest.fixture
def site(tmp_path):
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=None, net=False, net_allow=[]))
    ui = webui.WebUI(ck, port=0).start()
    cache = Path.home() / ".cache"
    root = Path(tempfile.mkdtemp(prefix="tmk-chromium-", dir=cache if cache.is_dir() else Path.home()))
    browser = Browser(root / "profile")
    yield ck, ui, browser
    browser.close()
    shutil.rmtree(root, ignore_errors=True)
    ui.stop()
    ck.close()


def dock(page):
    return page.eval("[...document.querySelectorAll('#dock .dock-tile')].map((e) => e.getAttribute('aria-label'))")


def test_terminal_launcher_calculator_and_the_app_list(site):
    ck, ui, browser = site
    page = browser.page(1280, 800)
    page.call("Network.enable")
    page.goto(ui.url.replace("/#", "/desk/#"), 1280, 800)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type("ls\n")
    page.wait("document.querySelector('.tmk-log').innerText.includes('tmp/')", what="the answer to ls")
    page.click_on("#dock-launcher")
    tile = "[...document.querySelectorAll('#launcher button')].find((b) => b.textContent.startsWith('Calculator'))"
    page.wait(tile, what="the launcher")
    r = page.eval(f"(() => {{ const r = {tile}.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
    page.click(r["x"], r["y"])
    page.wait("document.querySelector('.tmk-app .dv')", what="the calculator")
    for label in "7+5=":
        r = page.eval(f"(() => {{ const b = [...document.querySelectorAll('.tmk-app button')].find((x) => x.textContent === {label!r}); const r = b.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
        page.click(r["x"], r["y"])
    page.wait("document.querySelector('.tmk-app .dv').textContent === '12'", what="7+5 to show 12")
    assert "Calculator" in dock(page)
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type(":rm-app calc\n")
    page.wait("!document.querySelector('.tmk-app')", what="the calculator window to close")
    page.wait("!document.querySelector('#dock [aria-label=Calculator]')", what="the dock to lose it")
    page.type(":undo-ui\n")
    page.wait("document.querySelector('#dock [aria-label=Calculator]')", what="the dock to have it again")
    page.pump(0.3)
    hosts = {m["params"]["request"]["url"].split("/")[2] for m in page.events if m.get("method") == "Network.requestWillBeSent" and m["params"]["request"]["url"].startswith("http")}
    browser.drop(page)
    assert hosts == {ui.url.split("/")[2]}, hosts      # the page asked nobody but tmk
    assert [e for e in page.errors if e] == []         # and the content policy refused nothing
