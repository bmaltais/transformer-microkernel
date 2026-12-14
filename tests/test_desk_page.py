"""The new desktop (/desk/, built by desktop/build.sh) in headless chromium on a real tmk with a scratch state: its Terminal, the launcher and an app's window,
a click in the app, the list of apps following the server, and nothing the content policy refuses; and a repaint that does not disturb a person (apps of tests/test_desktop.py's
World, ticked by hand). Skipped without chromium or a build."""
import base64
import shutil
import struct
import sys
import tempfile
import types
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import test_desktop
import test_web_page
from cdp_page import CHROMIUM, Browser
from fill_cases import app as fill_app
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import cockpit as C
from tmk import webui

world, browser, page, waiting_site, counter = test_desktop.world, test_web_page.browser, test_web_page.page, test_web_page.waiting_site, test_web_page.counter      # the fixtures of the old page's tests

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
    _, ui, browser = site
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
    page.pump(0.5)      # the window opens with a short animation: the buttons are aimed at where they stay
    for label in "7+5=":
        r = page.eval(f"(() => {{ const b = [...document.querySelectorAll('.tmk-app button')].find((x) => x.textContent === {label!r}); const r = b.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
        page.click(r["x"], r["y"])
        page.pump(0.2)      # the answer moves the buttons (the line above the display): the next click is aimed after it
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


@pytest.fixture
def live(world):
    w = world()
    ui = webui.WebUI(w.ck, port=0)
    ui.heartbeat = 0.5
    ui.start()
    yield w, ui
    ui.stop()


def opened(page, w, ui, name, size=(1100, 700)):
    page.goto(ui.url.replace("/#", "/desk/#"), *size)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    wid = w.desk.open(name)
    page.wait("document.querySelector('.tmk-app .wbody')", what=f"the window of {name}")
    page.pump(0.5)      # the window opens with a short animation
    return wid


def ticks(w, page, n=3):
    """Let the open apps tick n times and wait until the page shows what the last tick made."""
    for _ in range(n):
        w.tick()
    want = w.text("w1").split(" | ")[0]
    page.wait(f"[...document.querySelectorAll('.tmk-app .dv')].some((d) => d.textContent === {want!r})", what="the page to show the new frame")


def test_a_repaint_keeps_the_text_the_caret_and_the_scroll_of_a_window(live, page):
    w, ui = live
    rows = [{"id": str(i), "cells": [f"row {i}"]} for i in range(60)]
    form = {"type": "form", "fields": [{"name": "step", "label": "Step", "type": "text"}], "submit": {"on": "tick"}}
    w.ui.put_app("counter", counter(view=[{"type": "display", "text": "=str(n)"}, form, {"type": "table", "columns": ["n"], "rows": rows}]), "user")
    opened(page, w, ui, "counter")
    page.click_on(".tmk-app input[type=text]")
    page.type("abcdef")
    page.eval("document.activeElement.setSelectionRange(2, 2); document.querySelector('.tmk-app .wbody').scrollTop = 120")
    top = page.eval("document.querySelector('.tmk-app .wbody').scrollTop")
    assert top > 0
    ticks(w, page)
    assert page.eval("[document.activeElement.tagName, document.activeElement.value, document.activeElement.selectionStart]") == ["INPUT", "abcdef", 2]
    assert page.eval("document.querySelector('.tmk-app .wbody').scrollTop") == top


def test_a_list_that_fills_keeps_its_place_when_a_frame_comes(live, page):
    w, ui = live
    w.ui.put_app("fill", fill_app("below"), "user")
    wid = opened(page, w, ui, "fill", (1000, 800))
    lists = "[...document.querySelectorAll('.tmk-app .fill:is(.tablewrap, .tree)')]"
    page.wait(f"{lists}.length === 1 && {lists}[0].style.getPropertyValue('--fh')", what="the list to be given its height")
    page.eval(f"{lists}.forEach((e) => {{ e.scrollTop = 500; }})")
    top = page.eval(f"{lists}[0].scrollTop")
    assert top > 0
    w.desk.event(wid, w.desk.seen("fill")[1]["rev"], key="n")      # a frame: the app grows its list
    page.wait(f"{lists}[0].querySelectorAll('tbody tr').length === 301", what="the new frame")
    assert page.eval(f"{lists}[0].scrollTop") == top


def test_the_shortcuts_and_menus_hold_only_what_works_and_a_field_keeps_its_keys(site):
    _, ui, browser = site
    page = browser.page(1280, 800)
    page.goto(ui.url.replace("/#", "/desk/#"), 1280, 800)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    page.pump(0.5)
    page.eval("window.__ctrl = []; addEventListener('keydown', (e) => setTimeout(() => window.__ctrl.push([e.key, e.defaultPrevented]), 0)); const i = document.querySelector('.tmk-line'); i.focus();")
    for text in ("hello", ""):      # in the prompt, with text or without, Ctrl+A, C and V are left to the browser (a shortcut that took one would have stopped it), and the prefix is not armed
        page.eval(f"document.querySelector('.tmk-line').value = {text!r}")
        for k in "acv":
            page.key(k, mods=("ctrl",))
        page.wait("window.__ctrl.length >= 3", what="the keys")
        assert page.eval("window.__ctrl.every(([, prevented]) => !prevented) && !document.body.innerText.includes('then')")
        page.eval("window.__ctrl = []")
    page.eval("document.activeElement.blur()")      # off the field, the prefix is armed: the help lists the Terminal, the launcher and the window snaps
    page.key("a", mods=("ctrl",))
    page.wait("document.body.innerText.includes('then')", what="the prefix's help")
    words = page.eval("document.body.innerText")
    assert {"console", "apps", "snap"} <= set(words.split()) and not {"settings", "reboot", "suspend", "wayland", "browser", "disk", "memory", "errors"} & set(words.split()), words
    page.key("Escape")
    page.mouse("mousePressed", 800, 500, button="right", clicks=1)
    page.mouse("mouseReleased", 800, 500, button="right")
    page.wait("document.querySelector('#desktop-menu')", what="the desktop's menu")
    assert page.eval("[...document.querySelectorAll('#desktop-menu [role=menuitem]')].map((e) => e.textContent.split('^')[0].trim())") == ["Terminal", "Apps…"]
    browser.drop(page)
    assert [e for e in page.errors if e] == []


def test_a_line_beside_a_waiting_turn_runs_and_one_that_may_not_is_refused_and_kept(waiting_site, page):
    w, ui, brain = waiting_site      # as the old page (tests/test_web_page.py): the server decides, the page shows the answer and keeps the busy state
    page.goto(ui.url.replace("/#", "/desk/#"), 1100, 700)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")

    def send(text):
        page.eval("document.querySelector('.tmk-line').focus()")
        page.type(text + "\n")
    log = "document.querySelector('.tmk-log').innerText"
    send("make me something nice and long")      # only a brain understands it: the turn waits
    assert brain.asked.wait(10)
    page.wait("!document.querySelector('.tmk-stop').hidden && document.querySelector('.tmk-line').value === ''", what="the Stop button, and the box emptied")
    send("ls")      # needs no brain: its answer comes, the page stays busy
    page.wait(f"{log}.includes('ran ls')", what="the listing of the line beside")
    assert page.eval("!document.querySelector('.tmk-stop').hidden")
    send("cd /tmp")      # may change the folder the waiting turn goes on in: refused, with the reason, and kept
    page.wait(f"{log}.includes('cannot run beside it')", what="the reason")
    assert page.eval("document.querySelector('.tmk-line').value") == "cd /tmp" and page.eval("!document.querySelector('.tmk-stop').hidden")
    page.eval("document.querySelector('.tmk-stop').click()")
    page.wait("document.querySelector('.tmk-stop').hidden", what="the end of the turn after Stop")
    assert "Cancelled." in page.eval(log) and w.ck.telemetry()["busy"] is False


def _picture():
    """A small PNG (a gradient) as a data URL, made here so that the test needs no file."""
    rows = b"".join(b"\0" + bytes(c for x in range(48) for c in (x * 5, y * 8, 160)) for y in range(32))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 48, 32, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode()


# Every block type an app can show (an html frame is a card's: a card has no window on this page yet).
ALL = {"title": "All blocks", "window": {"w": 760, "h": 620}, "state": {"n": 1},
       "view": [{"type": "pane", "span": 6}, {"type": "text", "text": "A text of the app", "tone": "accent"}, {"type": "text", "text": "dim", "tone": "dim"},
                {"type": "display", "text": "42", "sub": "a display", "tone": "ok"},
                {"type": "meters", "items": [{"label": "cpu", "value": 0.7, "text": "70 %", "tone": "warn"}, {"label": "idle", "value": 0.2}]},
                {"type": "buttons", "columns": 3, "items": [{"label": "One", "on_click": {"on": "x"}}, {"label": "Two", "tone": "accent", "on_click": {"on": "x"}}, {"label": "Del", "tone": "err", "on_click": {"on": "x"}}]},
                {"type": "form", "fields": [{"name": "name", "label": "Name", "type": "text"}, {"name": "n", "label": "Count", "type": "number"},
                                            {"name": "kind", "label": "Kind", "type": "select", "options": ["a", "b"]}, {"name": "on", "label": "On", "type": "checkbox"}], "submit": {"on": "x"}},
                {"type": "pane", "span": 6},
                {"type": "table", "columns": ["name", "n"], "rows": [{"id": str(i), "cells": [f"row {i}", i * 7]} for i in range(5)], "selected": "1", "on_select": {"on": "p", "with": ["=id"]}},
                {"type": "tree", "items": [{"id": "a", "label": "src", "icon": "folder", "depth": 0, "expanded": True}, {"id": "b", "label": "main.c", "icon": "code", "depth": 1},
                                           {"id": "c", "label": "docs", "icon": "folder", "depth": 0, "expanded": False}], "selected": 1, "on_click": {"on": "p", "with": ["=id"]}},
                {"type": "image", "src": _picture(), "alt": "a gradient"},
                {"type": "pane", "span": 12},
                {"type": "chart", "kind": "bar", "labels": ["a", "b", "c"], "series": [{"name": "s", "values": [3, 1, 2]}, {"name": "t", "values": [1, 2, 3]}], "height": "s"},
                {"type": "chart", "kind": "line", "labels": ["a", "b", "c", "d"], "series": [{"name": "s", "values": [1, 3, 2, 4]}], "height": "s"}],
       "on": {"x": {"do": []}, "p": {"args": ["id"], "do": []}}}


def test_every_block_type_of_an_app_is_drawn(live, page):
    w, ui = live
    w.ui.put_app("all", ALL, "user")
    opened(page, w, ui, "all", (1280, 800))
    for sel in (".textblock", ".display .dv", ".meters", ".buttons button", "form input[type=number]", "form select", "form input[type=checkbox]", "table.data", ".tree .tn", "img", ".chart path.line", ".chart rect"):
        assert page.eval(f"document.querySelectorAll('.tmk-app {sel}').length") > 0, sel
