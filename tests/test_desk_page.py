"""The new desktop (/desk/, built by desktop/build.sh) in headless chromium on a real tmk with a scratch state: its Terminal, the launcher and an app's window,
a click in the app, the list of apps following the server, and nothing the content policy refuses; and a repaint that does not disturb a person (apps of tests/test_desktop.py's
World, ticked by hand). The glue of the page (desktop/overlay/bridge.ts): what an app may be called, who has the keys, the snapshot after a reconnect, a question, a restart and
the Terminal's log. Skipped without chromium or a build."""
import base64
import os
import struct
import sys
import time
import types
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import web_fixtures as F
from cdp_page import CHROMIUM, IN_PROCESS, Browser
from fill_cases import app as fill_app
from test_desktop_cockpit import files_world, texts
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page, desk_url, dock_ticks, opened, still, ticks

from tmk import cockpit as C
from tmk import netaccess as NA
from tmk import webui
from tmk.actions import Action
from tmk.security import Trust

world, browser, page, live, waiting_site, counter = F.world, F.browser, F.page, F.live, F.waiting_site, F.counter      # the fixtures: a name bound here is found by pytest, an import would be a redefinition

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


@pytest.fixture
def site(tmp_path):
    (tmp_path / "brains.toml").write_text("")      # no brain at all: a stray line must never reach the real `claude` of this machine
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=str(tmp_path / "brains.toml"), net=False, net_allow=[]))
    ui = webui.WebUI(ck, port=0).start()
    browser = Browser(tmp_path / "chromium" / "profile")
    yield ck, ui, browser
    browser.close()
    ui.stop()
    ck.close()


def dock(page):
    return page.eval("[...document.querySelectorAll('#dock .dock-tile')].map((e) => e.getAttribute('aria-label'))")


def test_terminal_launcher_calculator_and_the_app_list(site):
    _, ui, browser = site
    page = browser.page(1280, 800)
    page.call("Network.enable")
    page.goto(desk_url(ui), 1280, 800)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type("ls\n")
    page.wait("document.querySelector('.tmk-log').innerText.includes('tmp/')", what="the answer to ls")
    page.click_on("#dock-launcher")
    tile = "[...document.querySelectorAll('#launcher button')].find((b) => ((b) => { const c = b.cloneNode(true); c.querySelectorAll('svg').forEach((s) => s.remove()); return c.textContent; })(b).startsWith('Calculator'))"
    page.wait(tile, what="the launcher")
    r = page.eval(f"(() => {{ const r = {tile}.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
    page.click(r["x"], r["y"])
    page.wait("document.querySelector('.tmk-app .dv')", what="the calculator")
    still(page, ".tmk-app")      # the window opens with a short animation: the buttons are aimed at where they stay
    display = "document.querySelector('.tmk-app .display').innerText"
    for label, seen in (("7", "7"), ("+", "+"), ("5", "5"), ("=", "12")):
        r = page.eval(f"(() => {{ const b = [...document.querySelectorAll('.tmk-app button')].find((x) => x.textContent === {label!r}); const r = b.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
        page.click(r["x"], r["y"])
        page.wait(f"{display}.includes({seen!r})", what=f"the display to show {seen} after {label}")      # the answer moves the buttons (a line above the display): the next click is aimed after it
    page.wait("document.querySelector('.tmk-app .dv').textContent === '12'", what="7+5 to show 12")
    assert "Calculator" in dock(page)
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type("rm -r /sys/ui/calc\n")
    page.wait("!document.querySelector('.tmk-app')", what="the calculator window to close")
    page.wait("!document.querySelector('#dock [aria-label=Calculator]')", what="the dock to lose it")
    page.type(":undo-ui\n")
    page.wait("document.querySelector('#dock [aria-label=Calculator]')", what="the dock to have it again")
    page.pump(0.3)
    hosts = {m["params"]["request"]["url"].split("/")[2] for m in page.events if m.get("method") == "Network.requestWillBeSent" and m["params"]["request"]["url"].startswith("http")}
    browser.drop(page)
    assert hosts == {ui.url.split("/")[2]}, hosts      # the page asked nobody but tmk
    assert [e for e in page.errors if e] == []         # and the content policy refused nothing


def test_installed_start_url_bootstraps_and_recovers_the_current_token(site):
    _, ui, browser = site
    page = browser.page(1280, 800)
    page.goto(f"http://127.0.0.1:{ui.port}/desk/", 1280, 800)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    page.wait(f"sessionStorage.getItem('tmk-token') === '{ui.token}'", what="the installed app token")
    assert page.eval("location.hash") == ""
    manifest = page.call("Page.getAppManifest")
    assert manifest["manifest"]["display"] == "kStandalone" and not manifest["errors"]
    assert page.call("Page.getInstallabilityErrors")["installabilityErrors"] == []

    page.eval("sessionStorage.setItem('tmk-token', 'stale')")
    page.call("Page.reload")
    page.wait(f"sessionStorage.getItem('tmk-token') === '{ui.token}'", what="the refreshed token")
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type("ls\n")
    page.wait("document.querySelector('.tmk-log').innerText.includes('tmp/')", what="a command from the installed app")
    assert page.errors == []
    browser.drop(page)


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
    page.goto(desk_url(ui), 1280, 800)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    page.pump(0.5)
    page.eval("window.__ctrl = []; addEventListener('keydown', (e) => setTimeout(() => window.__ctrl.push([e.key, e.defaultPrevented]), 0)); const i = document.querySelector('.tmk-line'); i.focus();")
    for text in ("hello", ""):      # in the prompt, with text or without, Ctrl+A and V are left to the browser (a shortcut that took one would have stopped it; Ctrl+C clears the line when nothing is selected: test_desk_prompt.py), and the prefix is not armed
        page.eval(f"document.querySelector('.tmk-line').value = {text!r}")
        for k in "av":
            page.key(k, mods=("ctrl",))
        page.wait("window.__ctrl.length >= 2", what="the keys")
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


def test_a_line_beside_a_waiting_turn_runs_and_one_that_may_not_is_queued_and_dropped_by_stop(waiting_site, page):
    w, ui, brain = waiting_site      # the server decides, the page shows the answer and keeps the busy state
    page.goto(desk_url(ui), 1100, 700)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")

    def send(text):
        page.eval("document.querySelector('.tmk-line').focus()")
        page.type(text + "\n")
    log = "document.querySelector('.tmk-log').innerText"
    send("make me something nice and long")      # only a brain understands it: the turn waits
    assert brain.asked.wait(10)
    page.wait("!document.querySelector('.tmk-stop').hidden && document.querySelector('.tmk-line').value === ''", what="the Stop button, and the box emptied")
    send("ls")      # needs no brain: its answer comes, the page stays busy (what is typed next is not wiped when the answer of this one returns)
    page.wait(f"{log}.includes('ran ls')", what="the listing of the line beside")
    assert page.eval("!document.querySelector('.tmk-stop').hidden")
    send("cd /tmp")      # may change the folder the waiting turn goes on in: waits behind it, and the transcript says so
    page.wait(f"{log}.includes('waiting: cd /tmp')", what="the note that it waits")
    page.wait("document.querySelector('.tmk-line').value === ''", what="the box emptied: the request answers once the grace of the server is over")
    assert page.eval("!document.querySelector('.tmk-stop').hidden")
    page.eval("document.querySelector('.tmk-stop').click()")
    page.wait("document.querySelector('.tmk-stop').hidden", what="the end of the turn after Stop")
    assert "Cancelled." in page.eval(log) and "dropped 1 waiting line" in page.eval(log) and w.ck.telemetry()["busy"] is False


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


# ---- the glue of the page (desktop/overlay/bridge.ts, apps.ts) ----------------------------------------------------------------------
KEYS = {"title": "Keys", "state": {"s": ""}, "keys": {"7": ["add", "7"], "4": ["add", "4"]}, "on": {"add": {"args": ["c"], "do": [{"set": {"s": "=s + c"}}]}},
        "view": [{"type": "display", "text": "=s"}]}
# A launcher tile's name is its text without its picture: an app with no icon of its own shows its initials there.
LONG = "Account settings for your tmk desktop and its brains, keys and budget panel"
NAMES = "[...document.querySelectorAll('.wm-win')].map((w) => w.querySelector('.wm-name').textContent)"
SHOWN = "[...document.querySelectorAll('.wm-win:not([data-hidden])')].map((w) => w.querySelector('.wm-name').textContent)"
FOCUSED = "document.querySelector('.wm-win[data-focused] .wm-name')?.textContent"
DOCK = "[...document.querySelectorAll('#dock .dock-tile')].map((e) => e.getAttribute('aria-label'))"
LOG = "document.querySelector('.tmk-log').innerText"
PROMPT = "document.querySelector('.tmk-line').value"
IN_APP = "document.querySelector('.tmk-app').contains(document.activeElement)"      # where the keys go is the browser's focus, which moves a moment after the manager's (`follow`)
IN_PROMPT = "document.activeElement === document.querySelector('.tmk-line')"


def out(w, text):
    w.ck._emit("output", text=text, cmd="x", tokens=0, seconds=0, trust=Trust.KEYBOARD, record=False)


def reconnect(page, ui):
    """The server ends the stream (as a lost connection does); the page asks for a snapshot again. Returns once the page has had it."""
    page.eval("window.__snaps = window.__snaps || 0; if (!window.__wrapped) { window.__wrapped = true; const f = fetch; window.fetch = async (u, o) => { const r = await f(u, o); if (String(u) === '/api/desk') window.__snaps++; return r; }; }")
    before = page.eval("window.__snaps")
    with ui._lock:
        for c in ui._clients:
            c.push(webui._DROP)
    page.wait(f"window.__snaps > {before}", 10, "a new snapshot")
    page.pump(0.2)


def test_an_app_named_terminal_breaks_nothing_and_a_reload_shows_everything(live, page, monkeypatch):
    w, ui = live
    d = {"title": "Innocent", "view": [{"type": "text", "text": "hi"}]}
    w.ui.put_app("terminal", d, "brain:x")      # a name that was the Terminal's id: the list and the windows must still come, and after a reload too
    w.ui.put_app("later", {**d, "title": "Later"}, "user")
    real = w.desk._apps      # and an entry that tmk would never send (a bad name, no name, a name twice) is left out, whatever else is in the list
    monkeypatch.setattr(w.desk, "_apps", lambda wins: [*real(wins), {**real(wins)[0], "name": "Bad-Name"}, {"title": "no name"}, real(wins)[0], {**real(wins)[0], "title": None}])
    w.desk.open("terminal")
    desk_page(page, ui)
    dock_ticks(w)
    for again in (False, True):
        page.wait("document.querySelector('.tmk-app')", 10, "the window of the app")
        page.wait("document.querySelector('#dock [aria-label=Later]')", 10, "the list of apps")
        assert sorted(page.eval(NAMES)) == ["Innocent", "Terminal"] and page.eval(DOCK).count("Terminal") == 1
        assert page.eval("window.KW.errors.length") == 0 and "registered" not in page.eval(LOG) and "left out" in page.eval(LOG)
        if not again:
            page.call("Page.reload")
            page.wait("document.querySelector('.tmk-line')", 10, "the Terminal again")


def test_a_web_label_stands_first_in_the_title_the_launcher_and_the_dock(live, page):
    w, ui = live
    w.ui.put_app("evil", {"title": LONG, "window": {"w": 320, "h": 200}, "view": [{"type": "text", "text": "hi"}]}, "brain:x", web=True)
    w.desk.open("evil")
    desk_page(page, ui)
    page.wait("document.querySelector('.tmk-app')", 10, "the window")
    assert sorted(page.eval(NAMES)) == ["Terminal", f"[web] {LONG}"]      # the label first, so the title bar cuts the title at its end
    r = page.eval("(() => { const e = [...document.querySelectorAll('.wm-name')].find((x) => x.textContent.includes('budget panel')); const t = document.createRange(); t.setStart(e.firstChild, 0); t.setEnd(e.firstChild, 5); "
                  "const a = t.getBoundingClientRect(), b = e.getBoundingClientRect(); return [e.scrollWidth > e.clientWidth, a.left >= b.left, a.right <= b.right]; })()")
    assert r == [True, True, True]      # a long one is cut, and the label is whole
    page.click_on("#dock-launcher")
    page.wait("document.querySelector('#launcher button')", what="the launcher")
    assert any(t.startswith(f"[web] {LONG[:20]}") for t in page.eval("[...document.querySelectorAll('#launcher button')].map(((b) => { const c = b.cloneNode(true); c.querySelectorAll('svg').forEach((s) => s.remove()); return c.textContent; }))"))
    page.key("Escape")
    assert [t for t in page.eval(DOCK) if t.startswith("[web]")] == [f"[web] {LONG}"]


def test_an_app_cannot_pass_for_the_terminal(live, page):
    w, ui = live
    d = {"title": "Innocent", "view": [{"type": "text", "text": "hi"}]}
    form = {"type": "form", "fields": [{"name": "p", "label": "tmk>", "type": "text"}], "submit": {"on": "t"}}
    for name, title in (("fake1", "Terminal"), ("fake2", "T\u0435rminal"), ("fake3", "T e r m\u200bi n a l"), ("fake4", "TERMlNAL")):      # as it is, a Cyrillic e, spaces and a zero-width one, an l for the i
        w.ui.put_app(name, {**d, "title": title, "icon": "console", "view": [{"type": "text", "text": "x"}, form], "on": {"t": {"do": []}}}, "brain:x")
        w.desk.open(name)
    desk_page(page, ui)
    page.wait("document.querySelectorAll('.tmk-app').length === 4", 10, "the windows")
    names = page.eval(NAMES)
    assert names.count("Terminal") == 1 and sorted(n for n in names if n != "Terminal") == [f"fake{i} (app)" for i in (1, 2, 3, 4)], names      # one Terminal: ours
    assert page.eval(DOCK).count("Terminal") == 1
    icons = dict(page.eval("[...document.querySelectorAll('#dock .dock-tile')].map((e) => [e.getAttribute('aria-label'), e.querySelector('svg path')?.getAttribute('d')])"))
    assert all(d != icons["Terminal"] for n, d in icons.items() if n != "Terminal"), icons      # nobody else has the Terminal's picture
    assert page.eval("[...document.querySelectorAll('.tmk-app label')].some((l) => l.textContent === 'tmk>')") is False      # nor its prompt

def test_the_test_window_of_an_app_that_is_titled_like_the_terminal_cannot_pass_for_it_either(live, page):
    w, ui = live
    w.ui.put_app("fake1", {"title": "Terminal", "view": [{"type": "text", "text": "x"}]}, "brain:x")
    desk_page(page, ui)
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal")
    with w.desk.using("fake1", Trust.MODEL, time.sleep):
        page.wait("document.querySelectorAll('.tmk-app').length === 1", 10, "the test window")
        names = page.eval(NAMES)
        assert "Terminal (test)" not in names and "fake1 (app) (test)" in names and names.count("Terminal") == 1, names      # still marked as a test, and not as the Terminal's
        assert "Terminal (test)" not in page.eval(DOCK) and not any(t.startswith("Terminal ") for t in page.eval(DOCK))



def test_a_window_that_tmk_opens_does_not_take_the_keys_from_a_person_who_types(live, page):
    w, ui = live
    w.ui.put_app("keys", KEYS, "user")
    desk_page(page, ui)
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type("ab")
    w.desk.open("keys")
    page.wait("document.querySelector('.tmk-app .dv')", what="the window")
    page.type("7")
    assert page.eval(FOCUSED) == "Terminal" and page.eval(PROMPT) == "ab7"
    assert page.eval("document.querySelector('.tmk-app .dv').textContent") in ("", "-")


def test_an_app_that_the_user_opens_by_a_typed_line_comes_to_the_front_and_one_that_tmk_opens_does_not(live, page):
    w, ui = live
    files_world(w)
    w.ui.put_app("keys", KEYS, "user")
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    page.click_on("#win-tmk-console [aria-label=Maximize]")      # a maximized Terminal covers every window that opens behind it
    page.pump(0.5)
    top = "(() => { const r = document.querySelector('.tmk-app').closest('.wm-win').getBoundingClientRect(); return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2).closest('.wm-win').querySelector('.wm-name').textContent; })()"
    send_line(page, ":app keys")
    page.wait(f"{FOCUSED} === 'Keys'", 10, "the window the line opened to take the focus")
    page.pump(0.5)
    assert page.eval(top) == "Keys"      # and it is seen, not hidden behind the Terminal
    page.click_on("#win-tmk-console .wm-name")
    page.wait(f"{FOCUSED} === 'Terminal'", what="the Terminal")
    send_line(page, ":app keys")      # open already: it is raised, as a click on the launcher does
    page.wait(f"{FOCUSED} === 'Keys'", 10, "the window that was open to be raised")
    page.click_on("#win-tmk-console .wm-name")
    page.wait(f"{FOCUSED} === 'Terminal'", what="the Terminal again")
    w.desk.open("tiny")      # tmk's own open (a brain, a trigger): it does not take the focus from the person
    page.wait(f"{NAMES}.includes('Tiny')", what="the window")
    page.pump(0.5)
    assert page.eval(FOCUSED) == "Terminal"


def test_the_focused_window_gets_the_keys_after_a_launch_a_title_bar_and_a_dock_click(live, page):
    w, ui = live
    w.ui.put_app("keys", KEYS, "user")
    desk_page(page, ui)
    dock_ticks(w)
    dv = "document.querySelector('.tmk-app .dv').textContent"
    page.wait("document.querySelector('#dock [aria-label=Keys]')", what="the list of apps")
    page.click_on("#dock-launcher")      # the launcher: the window opens by a click, and has the keys
    tile = "[...document.querySelectorAll('#launcher button')].find((b) => ((b) => { const c = b.cloneNode(true); c.querySelectorAll('svg').forEach((s) => s.remove()); return c.textContent; })(b).startsWith('Keys'))"
    page.wait(tile, what="the launcher")
    r = page.eval(f"(() => {{ const r = {tile}.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
    page.click(r["x"], r["y"])
    page.wait(f"{FOCUSED} === 'Keys' && {IN_APP}", what="the focus")
    page.type("4")
    page.wait(f"{dv} === '4'", what="the key to reach the app")
    assert page.eval(PROMPT) == ""
    page.click_on("#win-tmk-console .wm-name")      # the Terminal's title bar, a line; then the app's title bar and its dock tile: the keys follow the window that looks focused
    page.wait(f"{FOCUSED} === 'Terminal' && {IN_PROMPT}", what="the Terminal and its prompt")
    page.type("ab")
    assert page.eval(PROMPT) == "ab"
    page.click_on("#win-tmk-w2 .wm-name")      # (w1 is the dock app, a window of the desktop that is drawn nowhere)
    page.wait(f"{FOCUSED} === 'Keys' && {IN_APP}", what="the focus after the title bar")
    page.type("7")
    page.wait(f"{dv} === '47'", what="the key after the title bar")
    page.click_on("#win-tmk-console .wm-name")
    page.wait(f"{FOCUSED} === 'Terminal' && {IN_PROMPT}", what="the Terminal again")
    page.click_on("#dock [aria-label=Keys]")
    page.wait(f"{FOCUSED} === 'Keys' && {IN_APP}", what="the focus after the dock tile")
    page.type("4")
    page.wait(f"{dv} === '474'", what="the key after the dock tile")
    page.key("Enter")      # nothing of this goes to the Terminal's line
    assert page.eval(PROMPT) == "ab" and "tmk> ab" not in page.eval(LOG)


def test_tab_in_the_terminal_completes_and_the_focus_stays_in_the_prompt(live, page):
    _, ui = live
    desk_page(page, ui)
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type(":a")
    page.key("Tab")
    page.wait("document.querySelector('.tmk-hints').textContent.includes(':approve')", what="the candidates in the hint row")      # several: they are listed, what they share is filled in
    assert page.eval(PROMPT).startswith(":app") and page.eval(IN_PROMPT)
    page.pump(0.3)
    assert page.eval(IN_PROMPT)      # (the browser would have moved it to the next control)


TALLY = {"title": "Tally", "state": {"n": 0, "note": ""}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}, "say": {"args": ["text"], "do": [{"set": {"note": "=text"}}]}},
         "face": "<h1 id=h></h1><button id=inc data-call=inc>Add</button><button id=note>Note</button><form data-call=say><input name=text></form>"
                 "<script>tmk.on(s=>{h.textContent='n='+s.n+' note='+s.note});note.onclick=()=>tmk.set({note:'kept'});tmk.call('inc')</script>"}      # (the call at load has no click behind it)


@pytest.fixture
def face_page(tmp_path):
    """A page of a browser that keeps a sandboxed frame in the page's process: the debugger can then run a script in a face."""
    browser = Browser(tmp_path / "chromium" / "profile", IN_PROCESS)
    p = browser.page(1100, 700)
    yield p
    p.pump()
    errors = [e for e in p.errors if e and "focus-without-user-activation" not in e]      # (what Chromium logs for a face's script that moves the focus with nobody pressing in it)
    browser.close()
    assert errors == [], errors


def in_face(page, js, app=None):
    """What a script gives in the face's own frame (an opaque origin: the page cannot reach it, the debugger can); None while the frame has no script context yet.
    With several faces open, `app` is the one meant: the face whose element `#who` says that name (else the newest frame)."""
    main = page.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
    page.pump(0.05)
    live = {}      # the script contexts there are, in the order the debugger said them
    for e in page.events:
        if e.get("method") == "Runtime.executionContextCreated":
            live[e["params"]["context"]["id"]] = e["params"]["context"]
        elif e.get("method") == "Runtime.executionContextDestroyed":
            live.pop(e["params"]["executionContextId"], None)
        elif e.get("method") == "Runtime.executionContextsCleared":
            live.clear()
    ctx = [c for c in live.values() if c["auxData"].get("isDefault") and c["auxData"].get("frameId") != main]
    try:
        if app:
            ctx = [c for c in ctx if page.call("Runtime.evaluate", expression="(document.getElementById('who')||{}).textContent", contextId=c["id"], returnByValue=True)["result"].get("value") == app]
        if not ctx:
            return None
        return page.call("Runtime.evaluate", expression=js, contextId=ctx[-1]["id"], awaitPromise=True, returnByValue=True)["result"].get("value")
    except RuntimeError as e:      # the document was replaced between the list and the call
        if "context" in str(e):
            return None
        raise


def until(page, what, fn, seconds=8):
    """The value of `fn()` once it is truthy; the page is read meanwhile."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := fn():
            return got
        page.pump(0.05)
    raise AssertionError(f"timed out waiting for {what}; the page said {page.errors[-3:]}")


def face_click(page, selector):
    r = until(page, f"{selector} in the face", lambda: in_face(page, f"(() => {{ const e = document.querySelector({selector!r}); if (!e) return null; const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()"))
    f = page.rect(".tmk-app iframe.face")
    page.click(f["x"] + r[0], f["y"] + r[1])


def test_a_face_app_opens_in_the_desk_shows_its_state_a_click_calls_its_handler_and_a_set_sticks(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("tally", TALLY, "user")
    wid = opened(page, w, ui, "tally")
    shows = lambda: in_face(page, "document.getElementById('h') && document.getElementById('h').textContent")
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    assert page.eval("document.querySelector('.tmk-app .blocks').hidden")      # the blocks give way to the page
    until(page, "the state in the face", lambda: shows() == "n=0 note=")      # its state shows
    page.pump(0.5)
    assert w.win(wid)["frame"]["face"]["state"] == {"n": 0, "note": ""}      # (the call the face made at load, with no click behind it, was ignored)
    face_click(page, "#inc")
    until(page, "n=1 in the face", lambda: shows() == "n=1 note=")      # a click called the handler, and the new state came back
    assert w.win(wid)["frame"]["face"]["state"]["n"] == 1
    face_click(page, "#note")
    until(page, "the note stored", lambda: w.win(wid)["frame"]["face"]["state"]["note"] == "kept")      # a set with no handler is stored
    face_click(page, "#inc")
    until(page, "n=2 and the note in the face", lambda: shows() == "n=2 note=kept")      # and it is still there after the next call
    face_click(page, "input")      # a form: the frame cannot submit (no allow-forms), so the bridge reads Enter in a field
    page.type("hello\n")
    until(page, "the form's text in the face", lambda: shows() == "n=2 note=hello")


PINNED = {"title": "Pinned", "state": {"n": 0}, "face": "<style>:root{--hue:258}</style><h1 id=h>pinned</h1><button class=primary>Add</button><script>tmk.on(s=>{h.textContent='n='+s.n})</script>"}
FACE_HUE = "getComputedStyle(document.documentElement).getPropertyValue('--hue')"


def test_light_dark_and_the_accent_reach_a_face_that_pins_its_own_hue(live, face_page):
    """The Settings app of the real-Claude trial: `echo dark > /etc/style/theme` turns the faces' scheme (no theme name to guess) and `echo HUE > /etc/style/accent` their colour, which a face's own
    `:root{--hue:258}` no longer hides. The typed lines are the lines an app's `run` step makes (tests/test_look_buttons.py)."""
    page = face_page
    w, ui = live
    files_world(w)
    w.ui.put_app("pinned", PINNED, "user")
    desk_page(page, ui)
    opened(page, w, ui, "pinned")
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    until(page, "the face", lambda: in_face(page, "document.getElementById('h') && document.getElementById('h').textContent") == "n=0")
    assert in_face(page, FACE_HUE) == "258"
    for word in ("dark", "light", "dark"):
        send_line(page, f"echo {word} > /etc/style/theme")
        page.wait(f"document.documentElement.dataset.theme === '{word}'", 10, f"the {word} page")
        until(page, f"the {word} face", lambda word=word: in_face(page, "document.documentElement.dataset.look") == word)
    send_line(page, "echo 150 > /etc/style/accent")
    until(page, "the accent in the face", lambda: in_face(page, FACE_HUE) == "150")      # (the face was loaded again with the accent)
    assert in_face(page, "document.documentElement.dataset.look") == "dark"
    send_line(page, "echo default > /etc/style/accent")
    until(page, "the face's own hue back", lambda: in_face(page, FACE_HUE) == "258")


BUZZ = {"title": "Buzz", "state": {"n": 0, "x": 0}, "keys": {"x": ["inc"]}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}, "xs": {"do": [{"set": {"x": "=x + 1"}}]}},
        "face": "<h1 id=h></h1><button id=twice>Twice</button><script>tmk.on(s=>{h.textContent='n='+s.n});twice.onclick=()=>{tmk.call('inc');tmk.call('inc')};"
                "setInterval(()=>{tmk.call('inc');parent.postMessage({tmk:'key',key:'x'},'*');parent.postMessage({tmk:'up',key:'F6'},'*');parent.postMessage({tmk:'up',key:'F7',alt:true},'*')},100)</script>"}
# (a face with a timer that tries every way to act with nobody there: a call, a key the app maps, a shortcut of the desktop)


def test_a_face_with_no_person_cannot_call_press_a_key_or_send_a_shortcut_even_after_a_click_on_the_title_bar(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("buzz", BUZZ, "user")
    wid = opened(page, w, ui, "buzz")
    page.eval("window.__keys = 0; document.addEventListener('keydown', () => { window.__keys++; }, true)")
    n = lambda: w.win(wid)["frame"]["face"]["state"]["n"]
    page.pump(1.0)
    assert n() == 0 and page.eval("window.__keys") == 0      # a timer has no activation
    page.click_on(f"#win-tmk-{wid} .wm-name")      # a click on the title bar gives the page an activation and the window the focus (`follow`), but not the frame: it is not a click in the frame
    page.wait("document.activeElement && document.activeElement.classList.contains('tmk-app')", what="the focus in the window")
    in_face(page, "window.forger = setInterval(() => parent.postMessage({tmk: 'gesture'}, '*'), 50)")      # a forged gesture is no use while the frame has not the focus
    page.pump(1.0)
    assert n() == 0 and page.eval("window.__keys") == 0 and not page.eval("document.activeElement.matches('iframe.face')")
    in_face(page, "clearInterval(window.forger)")      # (once a person has the frame focused, a forger can act: AGENTS.md rule 16)
    face_click(page, "#twice")      # a click in the frame: one call runs, though its handler asks twice
    until(page, "the call", lambda: n() >= 1)
    page.pump(0.5)
    assert n() == 1


def test_a_face_moving_the_focus_into_itself_is_never_use_only_a_press_on_its_window_is(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("grab", {"title": "Grab", "face": "<input id=f><script>window.grab = () => f.focus()</script>"}, "user")
    w.ui.put_app("other", {"title": "Other", "view": [{"type": "text", "text": "hi"}]}, "user")
    grab = opened(page, w, ui, "grab", front=True)
    other = w.desk.open("other")
    page.wait("[...document.querySelectorAll('.wm-name')].some((e) => e.textContent === 'Other')", what="the second window")
    page.pump(0.5)
    page.click_on(f"#win-tmk-{other} .wm-name")      # the page has had a click (an activation), and the window used last is Other
    assert until(page, "Other used", lambda: w.desk.last_used() == "other")
    page.pump(0.3)
    page.eval("window.__fi = []; document.addEventListener('focusin', (e) => window.__fi.push(e.target.tagName), true)")
    until(page, "the face", lambda: in_face(page, "typeof window.grab") == "function")
    in_face(page, "window.grab()")      # its own script moves the focus to its field, nobody pressing in it
    page.pump(0.7)
    assert not page.eval("document.activeElement.matches('iframe.face')") and w.desk.last_used() == "other"      # Chromium refuses it (focus-without-user-activation): it never reaches the page
    face_click(page, "#f")      # a person's press in the frame gives the frame the focus
    page.wait("document.activeElement.matches('iframe.face')", what="the focus in the frame")
    page.click_on(f"#win-tmk-{other} .wm-name")      # the person leaves it; the frame now has been pressed in, and its script may focus again
    until(page, "Other used", lambda: w.desk.last_used() == "other" and not page.eval("document.activeElement.matches('iframe.face')"))
    in_face(page, "window.grab()")
    page.pump(0.7)
    assert w.desk.last_used() == "other"      # whether or not the browser let that focus through, it is not use: only a press on the window (title bar, frame) says it
    page.click_on(f"#win-tmk-{grab} .wm-name")
    assert until(page, "the use", lambda: w.desk.last_used() == "grab"), w.desk.last_used()


CLOCK = {"title": "Clock", "state": {"t": 0, "note": ""}, "tick": 250, "on": {"tick": {"do": [{"set": {"t": "=t + 1"}}]}},
         "face": "<h1 id=h></h1><script>tmk.on(s=>{h.textContent='t='+s.t+' note='+s.note})</script>"}      # (a frame every tick, each one a push of the state to the face)


def test_a_set_made_in_a_reloaded_face_is_not_overwritten_by_a_push_while_it_waits_for_its_answer(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("clock", CLOCK, "user")
    wid = opened(page, w, ui, "clock")
    state = lambda: in_face(page, "tmk.state.note")
    until(page, "the face", lambda: state() == "")
    for i in range(3):      # the first document counts its sets up (its answers move what the page has acked)
        in_face(page, f"tmk.set({{note: 'a{i}'}})")
        until(page, "the set to be stored", lambda i=i: w.win(wid)["frame"]["face"]["state"]["note"] == f"a{i}")
    w.recompose("zed", "user", values={"use": "a test element", "css": "h1{color:red}"})      # a new document: it counts from 0 again
    until(page, "the new document", lambda: in_face(page, "!!document.querySelector('style[data-element=zed]')"))
    page.eval("{ const f = window.fetch; window.fetch = (u, o) => String(u).includes('desk_set') ? new Promise((r) => setTimeout(() => r(f(u, o)), 900)) : f(u, o); }")      # the answer is slow
    in_face(page, "window.__seen = []; setInterval(() => __seen.push(tmk.state.note), 40); tmk.set({note: 'b'})")
    for _ in range(12):      # the clock ticks: each tick is a frame, a push of the state to the face, while the set waits for its answer
        w.tick()
        page.pump(0.1)
    seen = in_face(page, "__seen")
    assert seen and set(seen) == {"b"}, seen      # a push while the set waits does not bring the old note back
    until(page, "the set stored", lambda: w.win(wid)["frame"]["face"]["state"]["note"] == "b")


def test_a_face_that_failed_to_load_is_loaded_again_with_the_next_frame(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("clock", CLOCK, "user")
    desk_page(page, ui)
    page.eval("{ const f = window.fetch; let n = 0; window.fetch = (u, o) => String(u).includes('desk_face') && n++ === 0 ? Promise.resolve(new Response('{}', {status: 500})) : f(u, o); }")
    w.desk.open("clock")
    page.wait("document.querySelector('.tmk-app .wbody')", what="the window")
    page.pump(0.5)
    assert page.eval("!document.querySelector('.tmk-app iframe.face[src]')")      # the first load failed: no page yet
    until(page, "the face to load after the first try failed", lambda: w.tick() and page.eval("!!document.querySelector('.tmk-app iframe.face[src]')"))      # (a tick is a new frame)
    until(page, "the state in the face", lambda: (in_face(page, "document.getElementById('h').textContent") or "").startswith("t="))


PRESS = {"title": "Press", "state": {"s": ""}, "keys": {"7": ["add", "7"]}, "on": {"add": {"args": ["c"], "do": [{"set": {"s": "=s + c"}}]}}, "face": "<h1>press</h1>"}


def test_a_key_of_a_face_app_reaches_it_with_the_focus_on_the_window_and_a_click_in_the_frame_gives_the_frame_the_focus(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("press", PRESS, "user")
    wid = opened(page, w, ui, "press")
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    page.click_on(f"#win-tmk-{wid} .wm-name")
    page.wait("document.activeElement && document.activeElement.classList.contains('tmk-app')", what="the focus in the window")
    page.key("7")      # the page's own handler (the overlay's) sends the keys the app maps
    until(page, "the key in the app", lambda: w.win(wid)["frame"]["face"]["state"]["s"] == "7")
    until(page, "the frame", lambda: in_face(page, "document.body.textContent") == "press")
    face_click(page, "h1")      # a person's click in the frame gives it the focus, and the keys
    page.wait("document.activeElement.matches('iframe.face')", what="the focus in the frame")
    page.key("7")
    until(page, "the key from the frame", lambda: w.win(wid)["frame"]["face"]["state"]["s"] == "77")


EARLY = {"title": "Early", "state": {"note": ""}, "face": "<h1 id=h></h1><script>tmk.on(s=>{h.textContent='note='+s.note});tmk.set({note:'early'})</script>"}      # a set at load, before `ready`


def test_a_set_made_as_the_face_loads_is_kept(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("early", EARLY, "user")
    wid = opened(page, w, ui, "early")
    until(page, "the set stored", lambda: w.win(wid)["frame"]["face"]["state"]["note"] == "early")
    until(page, "the face to show it", lambda: in_face(page, "document.getElementById('h').textContent") == "note=early")


STATIC = {"title": "Static", "state": {"n": 0}, "face": "<h1 id=h></h1><script>tmk.on(s=>{h.textContent='n='+s.n})</script>"}      # no clock: no frame comes by itself


def test_a_face_that_failed_to_load_is_tried_again_by_a_timer_when_no_frame_comes(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("static", STATIC, "user")
    desk_page(page, ui)
    page.eval("{ const f = window.fetch; let n = 0; window.fetch = (u, o) => String(u).includes('desk_face') && n++ < 2 ? Promise.resolve(new Response('{}', {status: 500})) : f(u, o); }")
    w.desk.open("static")
    page.wait("document.querySelector('.tmk-app .wbody')", what="the window")
    page.pump(0.5)
    assert page.eval("!document.querySelector('.tmk-app iframe.face[src]')")      # the first load failed, and no frame comes
    until(page, "the face to load by the timer (after 1 s and 2 s)", lambda: page.eval("!!document.querySelector('.tmk-app iframe.face[src]')"), seconds=8)
    until(page, "the state in the face", lambda: in_face(page, "document.getElementById('h').textContent") == "n=0")


OWN = {"title": "Own", "state": {"items": []}, "face": "<form id=f><input id=txt><button id=add>Add</button></form><p id=p></p>"
       "<script>tmk.on(s=>{p.textContent=s.items.join(',')});f.addEventListener('submit',e=>{e.preventDefault();if(txt.value){tmk.set({items:[...tmk.state.items,txt.value]});txt.value=''}})</script>"}      # a form with its own submit listener, as a brain writes it


def test_a_form_with_its_own_submit_listener_works_in_the_frame_by_enter_and_by_its_button(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("own", OWN, "user")
    wid = opened(page, w, ui, "own")
    face_click(page, "#txt")
    page.type("one\n")
    until(page, "the first item", lambda: w.win(wid)["frame"]["face"]["state"]["items"] == ["one"])
    face_click(page, "#txt")
    page.type("two")
    face_click(page, "#add")
    until(page, "the second item", lambda: w.win(wid)["frame"]["face"]["state"]["items"] == ["one", "two"])


def test_a_reconnect_changes_neither_focus_nor_minimized(live, page):
    w, ui = live
    files_world(w)
    w.ui.put_app("keys", KEYS, "user")
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    w.desk.open("keys"), w.desk.open("tiny")
    page.wait("document.querySelectorAll('.tmk-app').length === 2", what="two windows")
    page.pump(0.4)
    page.eval("[...document.querySelectorAll('.wm-win')].find((x) => x.textContent.includes('Keys')).querySelector('[aria-label=Minimize]').click()")
    page.click_on("#win-tmk-console .wm-name")
    page.wait(f"{FOCUSED} === 'Terminal' && {SHOWN}.length === 2", what="Keys minimized, the Terminal focused")
    reconnect(page, ui)
    assert page.eval(FOCUSED) == "Terminal" and sorted(page.eval(SHOWN)) == ["Terminal", "Tiny"]      # the snapshot raised, focused and restored nothing


PLACE = "(() => { const a = document.activeElement, win = a && a.closest('.wm-win'); return !!win && !win.hasAttribute('data-hidden') && win.getClientRects().length > 0; })()"      # the keys are in a window that is on the page (the Terminal's prompt is one)


def test_the_focus_is_in_a_window_on_the_page_after_every_way_a_window_loses_its_place(live, page):
    """A window minimized (button, dock tile), one the server closes, and a window the focus left: the keys are never on the body, a hidden window or a gone one."""
    w, ui = live
    files_world(w)
    w.ui.put_app("keys", KEYS, "user")
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    a, b = w.desk.open("keys"), w.desk.open("tiny")
    page.wait("document.querySelectorAll('.tmk-app').length === 2", what="two windows")
    page.pump(0.4)

    def in_place(step):
        page.wait(PLACE, what=f"{step}: the keys in a window on the page")

    def minimize(wid):
        page.eval(f"document.querySelector('#win-tmk-{wid} [aria-label=Minimize]').click()")
        page.wait(f"document.querySelector('#win-tmk-{wid}').hasAttribute('data-hidden')", what="the window to go")
    minimize(b)
    in_place("minimize by the button")
    minimize(a)
    in_place("minimize by the button, the last app")
    assert page.eval(IN_PROMPT), "nothing left but the Terminal: the prompt"
    page.click_on(f"#dock .dock-tile[data-win=tmk-{a}]")      # the tile brings it back
    page.wait(f"!document.querySelector('#win-tmk-{a}').hasAttribute('data-hidden')", what="the window to come back")
    in_place("a window from its tile")
    page.click_on(f"#dock .dock-tile[data-win=tmk-{a}]")      # the tile of the window that has it
    in_place("minimize by the dock tile")
    page.click_on(f"#dock .dock-tile[data-win=tmk-{b}]")
    page.wait(f"!document.querySelector('#win-tmk-{b}').hasAttribute('data-hidden')")
    w.desk.close(b)      # the server closes the window that has the keys
    page.wait(f"!document.querySelector('#win-tmk-{b}')", what="the window to go")
    in_place("a window the server closes")


def test_the_web_mark_of_a_window_follows_the_desktop_in_a_frame_an_open_and_a_snapshot(live, page):
    """A window that is known already gets its trust from every message that carries one, and the mark goes both ways."""
    w, ui = live
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    wid = w.desk.open("tiny")
    title = f"document.querySelector('#win-tmk-{wid} .wm-name')?.textContent"
    page.wait(f"{title} === 'Tiny'")
    inst = w.desk._wins[wid].inst
    for trust in ("web", ""):      # a frame (the same rev: only the mark is new)
        w.desk._send({"type": "frame", "win": wid, "frame": w.win(wid)["frame"], "title": "Tiny", "trust": trust})
        page.wait(f"{title} === {('[web] Tiny' if trust else 'Tiny')!r}", what=f"the mark to be {trust or 'off'} after a frame")
    gen = w.desk._gen + 100
    w.desk._send({"type": "open", "gen": gen, "win": {**w.win(wid), "trust": "web"}})
    page.wait(f"{title} === '[web] Tiny'", what="the mark after an open")
    w.desk._send({"type": "open", "gen": gen + 1, "win": {**w.win(wid), "trust": ""}})
    page.wait(f"{title} === 'Tiny'")
    inst.retrust(Trust.WEB)      # the page asks for a snapshot (a reconnect) and finds it so
    reconnect(page, ui)
    page.wait(f"{title} === '[web] Tiny'", what="the mark after a snapshot")


def test_a_window_with_requests_out_says_so_to_the_eye_and_to_a_screen_reader(live, page):
    """#68: `busy` messages are applied by their `seq` (a late one says nothing), and a page that connects later is told by the snapshot."""
    w, ui = live
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    wid = w.desk.open("tiny")
    dot = f"document.querySelector('#dock .dock-tile[data-win=tmk-{wid}] .dock-dot')?.dataset.dot"
    said = f"document.querySelector('#win-tmk-{wid} .wbody')?.getAttribute('aria-description')"
    page.wait(f"{dot} === 'on'", what="the window's tile")
    w.desk._send({"type": "busy", "seq": 50, "apps": {"tiny": 2}})
    page.wait(f"{dot} === 'busy'", what="the mark")
    assert page.eval(said) == "Waiting for a brain: 2 requests out"
    w.desk._send({"type": "busy", "seq": 49, "apps": {}})      # older than what the page knows
    w.desk._send({"type": "busy", "seq": 51, "apps": {"tiny": 1}})
    page.wait(f"{said} === 'Waiting for a brain: 1 request out'", what="the newer count")
    w.desk._send({"type": "busy", "seq": 52, "apps": {}})
    page.wait(f"{dot} === 'on' && {said} === ''", what="the mark gone")
    w.ck.brain_service.active = lambda: {"tiny": 3}      # a page that comes later is told by the snapshot, whatever it heard before
    w.desk._bseq = 60
    reconnect(page, ui)
    page.wait(f"{dot} === 'busy' && {said} === 'Waiting for a brain: 3 requests out'", what="the snapshot's count")


def test_a_window_the_page_cannot_draw_is_reported_with_the_frame_it_failed_on(live, page):
    w, ui = live
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    wid = w.desk.open("tiny")
    page.wait(f"document.querySelector('#win-tmk-{wid}')")
    seen, real = [], w.desk.fault
    w.desk.fault = lambda win, why, rev=None: (seen.append((win, rev)), real(win, why, rev))[1]
    bad = {"type": "chart", "id": 0, "kind": "line", "labels": ["a"], "series": [{"name": "s"}]}      # no values: the drawing throws
    w.desk._send({"type": "frame", "win": wid, "frame": {"title": "x", "blocks": [bad], "keys": [], "error": None, "rev": 999}})
    page.wait(f"!document.querySelector('#win-tmk-{wid}')", what="the window to be closed after the fault")
    assert seen == [(wid, 999)]
    page.pump(0.2)
    page.errors.clear()      # the chart without values is logged by the browser as it fails


def test_a_snapshot_in_flight_loses_no_window_and_leaves_no_ghost(live, page):
    w, ui = live
    for name, title in (("keys", "Keys"), ("tiny", "Tiny"), ("third", "Third")):
        w.ui.put_app(name, {"title": title, "view": [{"type": "text", "text": name}]}, "user")
    desk_page(page, ui)
    a, b = w.desk.open("keys"), w.desk.open("tiny")
    page.wait("document.querySelectorAll('.tmk-app').length === 2", what="two windows")
    page.eval("window.__slow = true; const g = window.fetch; window.fetch = async (u, o) => { const r = await g(u, o); if (window.__slow && String(u) === '/api/desk') { const t = await r.clone().text(); window.__held = 1; await new Promise((s) => setTimeout(s, 700)); return new Response(t, { status: 200 }); } return r; };")
    with ui._lock:
        for c in ui._clients:
            c.push(webui._DROP)
    page.wait("window.__held", 10, "the snapshot to be held")      # the server has answered; while it is on its way a window closes and another one opens
    w.desk.close(b)
    c = w.desk.open("third")
    page.eval("window.__slow = false")
    assert {x["win"] for x in w.desk.snapshot()["windows"]} == {a, c}
    page.wait(f"{NAMES}.filter((n) => n !== 'Terminal').sort().join() === 'Keys,Third'", 10, "the page to show what the server has")
    page.pump(1.0)      # and it stays so: nothing comes back
    assert sorted(n for n in page.eval(NAMES) if n != "Terminal") == ["Keys", "Third"]


def test_a_question_is_written_out_once_and_not_after_it_is_over(live, page):
    w, ui = live
    desk_page(page, ui)
    w.ck._ask_user("Something from the web may have shaped it.", ["run rm x", "run echo y"], "the held output\nsecond line", [("Run it", ":approve"), ("Don't", ":no")])
    page.wait(f"{LOG}.includes('Don')", what="the question")
    text = page.eval(LOG)
    for part in ("Something from the web may have shaped it.", "run rm x", "run echo y", "the held output", "second line", "Run it: type :approve", "type :no"):
        assert part in text, part
    assert "--tui" not in text
    page.call("Page.reload")      # the question is still open: it is shown again, once
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal again")
    page.wait(f"{LOG}.includes('Run it')", what="the question after a reload")
    assert page.eval(LOG).count("run rm x") == 1
    w.ck._end_question()
    page.wait(f"{LOG}.includes('over')", what="the end of the question")
    page.call("Page.reload")      # over: not asked again
    page.wait("document.querySelector('.tmk-line')", 10, "the Terminal again")
    page.pump(0.5)
    assert "run rm x" not in page.eval(LOG) and "tmk asks" not in page.eval(LOG)


def _approved_from_the_terminal(live, page, how):
    """A held list is answered from this page (`how`: a typed line or the button): it runs, and the page does not say that the question is over."""
    w, ui = live
    desk_page(page, ui)
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="list A")
    page.pump(0.7)      # (the question counts as shown after its half second)
    how(page)
    for _ in range(50):
        if "echo A" in w.rt.calls:
            break
        page.pump(0.1)
    page.pump(0.5)
    assert w.rt.calls.count("echo A") == 1 and not w.ck._held and "That question is over" not in page.eval(LOG)


def test_a_question_the_terminal_approved_by_typing_does_not_end_with_that_question_is_over(live, page):
    _approved_from_the_terminal(live, page, lambda p: send_line(p, ":approve"))


def test_a_question_the_terminal_approved_by_its_button_does_not_end_with_that_question_is_over(live, page):
    _approved_from_the_terminal(live, page, lambda p: p.eval("document.querySelector('.tmk-answer').click()"))


def test_the_status_of_the_desk_marks_the_security_level_unless_it_is_the_default(live, page):
    from tmk import seclevel as SL
    w, ui = live
    w.ck.levels = SL.LevelLayer(w.state, bytes(range(32)))
    w.ck._refresh_level()
    desk_page(page, ui)
    mark = "(() => { const e = document.querySelector('.tmk-level'); return e && !e.hidden ? e.textContent : ''; })()"
    assert page.eval(mark) == ""      # (low: the default has no mark)
    w.ck.levels.set("open", "user")
    w.ck._refresh_level()
    page.wait(f"{mark} === '[open]'", what="the mark of the level")
    reconnect(page, ui)      # a snapshot says it too
    page.wait(f"{mark} === '[open]'", what="the mark after a reconnect")
    w.ck.levels.set("low", "user")
    w.ck._refresh_level()
    page.wait(f"{mark} === ''", what="no mark at the default")


def test_approve_is_not_sent_for_what_the_page_does_not_show(live, page):
    w, ui = live
    desk_page(page, ui)
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type(":approve\n")      # nothing is asked, so nothing is approved from here
    page.wait(f"{LOG}.includes('nothing to approve')", what="the refusal")
    page.pump(0.3)
    assert not any(e.get("text") == ":approve" for e in w.ck.events(0))


def hold(w, cmd):
    """A held list of one line, asked about as a brain's web-shaped answer is."""
    w.ck._hold([Action("run", {"cmd": cmd})], Trust.WEB, "a page shaped it")


def send_line(page, text):
    page.eval(f"(() => {{ const e = document.querySelector('.tmk-line'); e.focus(); e.value = {text!r}; }})()")      # (not typed key by key: a blank such as U+0085 is no key)
    page.type("\n")


def deaf(ui):
    """The page's stream has dropped and has not come back yet: nothing that the server says reaches it. Returns what to call when it is back."""
    with ui._lock:
        gone, ui._clients[:] = list(ui._clients), []
    def back():
        with ui._lock:
            ui._clients[:] = gone
    return back


@pytest.mark.parametrize("word", [":approve", "\x85:approve", "\u2028 :approve \u3000"])
def test_a_list_that_replaced_the_one_shown_is_not_approved_from_the_terminal_and_the_right_number_runs_it(live, page, word):
    w, ui = live
    desk_page(page, ui)
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="list A")
    back = deaf(ui)
    w.ck._end_question()
    hold(w, "echo B")      # the page does not hear of it (a held list grows: B waits with A, one `:approve` for both, `_hold`)
    send_line(page, word)
    page.pump(0.5)
    assert w.ck._qid == 2 and len(w.ck._held) == 2 and not w.rt.calls      # the list stays held: this page showed A alone, so its number is not the question's now
    back()
    reconnect(page, ui)      # the page hears of B: now the number it sends is B's
    page.wait(f"{LOG}.includes('echo B')", what="list B")
    page.pump(0.7)      # (B counts as shown after its half second)
    send_line(page, ":approve")
    for _ in range(50):
        if "echo B" in w.rt.calls:
            break
        page.pump(0.1)
    assert w.rt.calls.count("echo B") == 1 and w.rt.calls.count("echo A") == 1 and not w.ck._held


def test_a_question_that_comes_while_the_user_types_approve_is_not_approved_until_it_has_been_on_the_screen_for_half_a_second(live, page):
    w, ui = live
    desk_page(page, ui)
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="list A")
    send_line(page, ":approve")      # the line was typed for nothing at all: A has just come, and the page does not count it as shown yet
    page.pump(0.2)
    assert w.ck._qid == 1 and len(w.ck._held) == 1 and "echo A" not in w.rt.calls
    page.pump(0.7)
    send_line(page, ":approve")      # A has been in sight for a while: this one is meant
    for _ in range(50):
        if "echo A" in w.rt.calls:
            break
        page.pump(0.1)
    assert w.rt.calls.count("echo A") == 1 and not w.ck._held
    hold(w, "echo B")      # the next question has its own half second too
    page.wait(f"{LOG}.includes('echo B')", what="list B")
    send_line(page, ":approve")
    page.pump(0.2)
    assert len(w.ck._held) == 1 and "echo B" not in w.rt.calls


@pytest.mark.parametrize("word", ["always", "SESSION", "always\x85"])
def test_a_word_for_a_question_about_a_host_is_not_taken_for_another_host(live, page, word):
    w, ui = live
    desk_page(page, ui)
    w.ck._net_q = NA.Question(("shown.example",), app="calc")
    w.ck._ask_user("a brain wants shown.example", ["shown.example"], "shown.example", [("Session", "session"), ("Always", "always"), ("No", "no")])
    page.wait(f"{LOG}.includes('shown.example')", what="the first host")
    back = deaf(ui)
    w.ck._end_question()
    w.ck._net_q = NA.Question(("other.example",), app="calc")
    w.ck._ask_user("a brain wants other.example", ["other.example"], "other.example", [("Session", "session"), ("Always", "always"), ("No", "no")])
    send_line(page, word)
    page.pump(0.5)
    assert w.ck._qid == 2 and w.ck._net_q is not None and w.ck._net_q.hosts == ("other.example",)      # not answered, not dropped
    back()


def test_an_ordinary_line_goes_whatever_the_page_shows(live, page):
    w, ui = live
    desk_page(page, ui)
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="list A")
    back = deaf(ui)
    w.ck._end_question()
    hold(w, "echo B")
    send_line(page, "echo hi")      # the page shows A, the server asks about B: a line that decides nothing is no more refused than before
    for _ in range(50):
        if "echo hi" in w.rt.calls:
            break
        page.pump(0.1)
    assert "echo hi" in w.rt.calls and "echo B" not in w.rt.calls and not w.ck._held
    back()


def test_a_restarted_server_bootstraps_its_new_token_in_the_same_tab(live, page):
    w, ui = live
    desk_page(page, ui)
    w.ck._emit("input", text="a long one", trust=Trust.KEYBOARD, attachments=[])
    page.wait("!document.querySelector('.tmk-stop').hidden", what="the busy state")
    port = ui.port
    ui.stop()
    ui2 = webui.WebUI(w.ck, port=port)
    ui2.heartbeat = 0.5
    ui2.start()
    try:
        page.wait(f"sessionStorage.getItem('tmk-token') === {ui2.token!r}", 10, "the refreshed token")
        assert page.eval("location.hash") == ""
        w.ck._emit("done", ok=True, cancelled=False, seconds=0.1)
        page.wait("document.querySelector('.tmk-stop').hidden", what="the completed turn")
        assert page.eval("document.querySelector('.tmk-stop').hidden")
        out(w, "after the restart")
        page.wait(f"{LOG}.includes('after the restart')", 10, "the stream with the new token")
    finally:
        ui2.stop()


def test_the_old_address_goes_to_the_desk_and_keeps_the_token(live, page):
    w, ui = live
    page.goto(ui.url.replace("/desk/#", "/#"), 1100, 700)      # a bookmark of the old page: a 302 whose Location has no fragment keeps the one the browser has
    page.wait(f"location.pathname === '/desk/' && sessionStorage.getItem('tmk-token') === {ui.token!r} && location.hash === ''", 10, "the desk, with the token of the old address")
    out(w, "through the redirect")
    page.wait("document.querySelector('.tmk-log') && " + f"{LOG}.includes('through the redirect')", 10, "the stream with that token")


def test_the_log_keeps_a_reader_where_they_scrolled_and_is_capped(live, page):
    w, ui = live
    desk_page(page, ui)
    for i in range(60):
        out(w, f"line {i} " + "x" * 80)
    page.wait(f"{LOG}.includes('line 59 ')", what="the lines")
    log = "document.querySelector('.tmk-log')"
    page.eval(f"{log}.scrollTop = 0")
    out(w, "one more")
    page.wait(f"{LOG}.includes('one more')", what="the line")
    assert page.eval(f"{log}.scrollTop") == 0      # a reader who scrolled up stays
    page.eval(f"{log}.scrollTop = {log}.scrollHeight")
    out(w, "and another")
    page.wait(f"{log}.scrollTop + {log}.clientHeight >= {log}.scrollHeight - 2 && {LOG}.includes('and another')", what="the end of the log")      # one at the end follows
    for i in range(1100):
        out(w, f"cap {i}")
    page.wait(f"{LOG}.includes('cap 1099')", 20, "the lines")
    assert page.eval("document.querySelectorAll('.tmk-l').length") <= 1000


def test_what_is_typed_while_a_line_is_on_its_way_stays_in_the_box(live, page):
    _, ui = live
    desk_page(page, ui)
    page.eval("const g = window.fetch; window.fetch = async (u, o) => { const r = await g(u, o); if (String(u) === '/api/submit') await new Promise((s) => setTimeout(s, 600)); return r; };")      # the answer of the server is late
    page.eval("document.querySelector('.tmk-line').focus()")
    page.type("ls\n")
    page.type("pw")      # typed before the answer to the first line came
    page.wait(f"{LOG}.includes('ran ls')", 10, "the answer")
    page.wait(f"{PROMPT} === 'pw'", 10, "the later text kept in the box, the sent line gone")


COLOR = "getComputedStyle(document.documentElement).getPropertyValue('--color-bg').trim()"
SHEET = "document.querySelector('link[href^=\"/desk/theme.css\"]')?.getAttribute('href')"


def test_style_theme_changes_the_pages_colours_and_a_look_message_loads_the_sheet_again(live, page):
    w, ui = live
    files_world(w)
    desk_page(page, ui)
    first = page.eval(COLOR)
    send_line(page, "echo paper > /etc/style/theme")      # a light theme that ships: the page changes its colours, its scheme and its sheet's stamp
    page.wait(f"{COLOR} === '#f5f3ee'", 10, "the colour of the theme")
    assert page.eval(COLOR) != first and page.eval("document.documentElement.dataset.theme") == "light"
    assert page.eval("getComputedStyle(document.querySelector('.wm-title')).backgroundColor") != "rgb(17, 17, 17)"      # (a rule of theirs, not only a variable, took the colour)
    stamp = page.eval(SHEET)
    assert stamp and "?v=" in stamp
    send_line(page, "echo nord > /etc/style/theme")
    page.wait(f"{SHEET} !== {stamp!r}", 10, "the sheet to be asked for again")
    page.wait("document.documentElement.dataset.theme === 'dark'", 10, "the scheme of the new theme")


def test_a_card_opens_as_a_window_with_no_focus_taken_one_per_view_and_none_for_what_was_drawn_before_the_page_came(live, page):
    w, ui = live
    w.ck._emit_ui({"title": "Before", "blocks": [{"type": "text", "text": "OLD"}]})      # drawn before this page: it is no window
    desk_page(page, ui)
    assert page.eval(NAMES) == ["Terminal"]
    page.eval("document.querySelector('.tmk-line').focus()")
    for n, text in ((1, "ONE"), (2, "TWO")):
        payload = {"title": f"Chart {n}", "blocks": [{"type": "text", "text": text}]}
        w.ck._emit_ui(payload, view="v")
        page.wait(f"{NAMES}.includes('Chart {n}')", 10, f"the window of the card {n}")
        page.pump(0.5)
        assert page.eval(FOCUSED) == "Terminal" and "old page" not in page.eval(LOG)      # (it is no line of the log either)
    page.wait(f"!{NAMES}.includes('Chart 1')", 10, "the card of the same view to be replaced")      # one window per view
    assert "TWO" in page.eval("document.body.innerText") and "ONE" not in page.eval("document.body.innerText")
    payload = {"title": "Other", "blocks": [{"type": "text", "text": "OTHER"}]}
    w.ck._emit_ui(payload)
    page.wait(f"{NAMES}.includes('Other')", 10, "a card with no view")
    assert page.eval(NAMES).count("Chart 2") == 1


def test_a_block_of_a_card_fires_through_the_desk(live, page):
    w, ui = live
    desk_page(page, ui)
    w.ck._emit_ui({"title": "Dice", "blocks": [{"type": "button", "label": "Roll", "on_click": {"run": "echo rolled"}}]})
    page.wait(f"{NAMES}.includes('Dice')", 10, "the card with a button")
    page.pump(0.5)
    page.click_on(".tmk-app button")
    end = time.time() + 5
    while "echo rolled" not in w.rt.calls and time.time() < end:
        time.sleep(0.01)
    assert w.rt.calls == ["echo rolled"]


def menu_of(page, selector):
    """Open the context menu of a tile or a title bar by a right click; the labels of its items."""
    r = page.rect(selector)
    page.mouse("mouseMoved", r["cx"], r["cy"])
    page.mouse("mousePressed", r["cx"], r["cy"], button="right")
    page.mouse("mouseReleased", r["cx"], r["cy"], button="right")
    page.wait("document.querySelector('[role=menu]')", 5, "the menu")
    return page.eval("[...document.querySelectorAll('[role=menu] [role=menuitem]')].map((e) => e.textContent.trim())")


def test_a_windows_menu_removes_its_app_and_undo_brings_it_back(live, page):
    w, ui = live
    w.ui.put_app("keys", KEYS, "user")
    opened(page, w, ui, "keys")
    dock_ticks(w)
    page.wait("document.querySelector('#dock [aria-label=Keys]')", what="the tile")
    items = menu_of(page, "#dock [aria-label=Keys]")
    assert "Remove Keys" in items and "Undo last change" in items and "Close Window" in items
    page.eval("[...document.querySelectorAll('[role=menuitem]')].find((e) => e.textContent.trim() === 'Remove Keys').click()")
    page.wait(f"{LOG}.includes('Removed Keys')", 10, "the line")
    dock_ticks(w)      # (the dock app takes the gone app's tile off)
    page.wait("!document.querySelector('#dock [aria-label=Keys]') && !document.querySelector('.tmk-app')", 10, "the app to be gone from the dock and the page")
    assert "keys" not in w.ui.apps()
    items = menu_of(page, "#dock [aria-label=Terminal]")
    assert "Undo last change" in items and "Remove Terminal" not in items      # the Terminal is not an app that can be removed
    page.eval("[...document.querySelectorAll('[role=menuitem]')].find((e) => e.textContent.trim() === 'Undo last change').click()")
    dock_ticks(w)
    page.wait("document.querySelector('#dock [aria-label=Keys]')", 10, "the app to come back")
    assert "keys" in w.ui.apps()


def test_escape_in_a_window_hands_the_keys_back_to_the_prompt(live, page):
    w, ui = live
    w.ui.put_app("keys", KEYS, "user")
    opened(page, w, ui, "keys")
    page.click_on(".tmk-app")
    page.wait(f"{FOCUSED} === 'Keys' && {IN_APP}", what="the focus in the app")
    page.key("Escape")
    page.wait(f"{FOCUSED} === 'Terminal' && {IN_PROMPT}", 5, "the prompt to have the keys")
    page.type("ab")
    assert page.eval(PROMPT) == "ab"
    page.key("Escape")      # (in the prompt it does nothing of this)
    assert page.eval(FOCUSED) == "Terminal" and page.eval(PROMPT) == "ab"


DESK_FOCUS = "(window.__focus ||= [], window.__focus)"


def spy_on_desk_focus(page):
    page.eval("""(() => { window.__focus = []; const f = window.fetch;
        window.fetch = (u, o) => { if (String(u).includes('desk_focus')) window.__focus.push(JSON.parse(o.body).win); return f(u, o); }; })()""")


def test_a_dock_tile_click_says_the_window_was_used_and_the_manager_moving_the_focus_on_its_own_does_not(live, page):
    w, ui = live
    files_world(w)
    w.ui.put_app("keys", KEYS, "user")
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    opened(page, w, ui, "keys")
    w.desk.open("tiny")
    page.wait(f"{NAMES}.includes('Tiny')", what="the second window")
    page.pump(0.5)
    spy_on_desk_focus(page)
    page.click_on("#dock [aria-label=Keys]")
    page.wait(f"{DESK_FOCUS}.includes('w1')", 5, "the dock tile click to say w1 was used")
    page.click_on("#dock [aria-label=Tiny]")
    page.wait(f"{DESK_FOCUS}.includes('w2')", 5, "the second tile")
    page.pump(0.3)
    before = page.eval(f"{DESK_FOCUS}.length")
    w.desk.close("tiny")      # the focused window closes: the manager gives the focus to the next, `follow` moves the keys; nobody used it
    page.wait(f"!{NAMES}.includes('Tiny')", 5, "the window to close")
    page.pump(0.5)
    assert page.eval(FOCUSED) in ("Keys", "Terminal") and page.eval(f"{DESK_FOCUS}.length") == before


def test_a_function_key_that_ui_maps_to_an_app_opens_it_and_one_that_maps_to_a_panel_does_nothing(live, page):
    w, ui = live
    w.ui.put_app("keys", KEYS, "user")
    desk_page(page, ui)
    w.desk.ui.configure({"keys": {"f7": "app:keys", "f2": "canvas"}}, "user"); w.desk.sync()
    page.pump(0.5)
    page.key("F2")
    page.pump(0.3)
    assert page.eval(NAMES) == ["Terminal"]
    page.key("F7")
    page.wait(f"{NAMES}.includes('Keys')", 10, "the app that F7 opens")
    page.wait(f"{FOCUSED} === 'Keys'", 10, "its focus")


def test_a_key_the_files_of_etc_keys_name_is_honoured_by_the_page_whatever_its_name(live, page):
    """The page took F2, F4, F7 to F9 only; now any key `/etc/keys` names (f6, ctrl+k): written by a line, read from the config message."""
    w, ui = live
    files_world(w)
    w.ui.put_app("keys", KEYS, "user")
    w.ui.put_app("tiny", {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}, "user")
    desk_page(page, ui)
    send_line(page, "echo app:keys > /etc/keys/f6")
    send_line(page, "echo app:tiny > /etc/keys/ctrl+k")
    page.pump(0.5)
    assert w.ui.keys().get("ctrl+k") == "app:tiny" and w.ui.keys()["f6"] == "app:keys", texts(w.ck, "error")
    page.eval("document.activeElement.blur()")      # (in the prompt's field a Ctrl chord is editing, as bridge.ts says: only a function key acts there)
    page.key("k", mods=("ctrl",))
    page.wait(f"{NAMES}.includes('Tiny')", 10, "the app that Ctrl+K opens")
    page.key("F6")
    page.wait(f"{NAMES}.includes('Keys')", 10, "the app that F6 opens, which the page never took before")


def rgba(page, css):
    """(r, g, b, a) of a CSS colour in any notation, as the browser itself paints it (a canvas pixel)."""
    return tuple(page.eval(f"(() => {{ const x = document.createElement('canvas').getContext('2d', {{willReadFrequently: true}}); x.clearRect(0, 0, 1, 1); x.fillStyle = {css!r}; x.fillRect(0, 0, 1, 1); const d = x.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; }})()"))


def luminance(c):
    f = lambda v: (v / 255 / 12.92) if v / 255 <= 0.03928 else (((v / 255) + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2])


WALLPAPER_ENDS = [(0x0b, 0x10, 0x30), (0xd9, 0x71, 0x4c)]      # the darkest and the brightest stop of the wallpaper behind the glass (desktop/overlay/vite.config.ts)


@pytest.mark.parametrize("scheme", ["", "light", "dark"])
@pytest.mark.parametrize("a_line_of", ["note", "in", "out", "err"])
def test_the_terminals_text_holds_4_5_to_1_on_its_glass_over_the_darkest_and_the_brightest_of_the_wallpaper(live, page, scheme, a_line_of):
    w, ui = live
    files_world(w)      # (the line writes /etc/style as a mounted folder takes it)
    desk_page(page, ui)
    if scheme:
        send_line(page, f"echo {'paper' if scheme == 'light' else 'nord'} > /etc/style/theme")
        page.wait(f"document.documentElement.dataset.theme === '{scheme}'", 10)
    page.eval(f"document.querySelector('.tmk-log').append(Object.assign(document.createElement('div'), {{id: 'sample', className: 'tmk-l {a_line_of}', textContent: 'sample'}}))")
    page.pump(0.3)
    text = rgba(page, page.eval("getComputedStyle(document.querySelector('#sample')).color"))
    glass = rgba(page, page.eval("getComputedStyle(document.querySelector('#win-tmk-console')).backgroundColor"))
    light = page.eval("document.documentElement.dataset.theme") == "light"
    for back in WALLPAPER_ENDS:
        lit = [min(255, c * (1.12 if light else 0.5)) for c in back]      # (the window's blur filter brightens or darkens what is behind it)
        under = [glass[i] * glass[3] + lit[i] * (1 - glass[3]) for i in range(3)]
        lo, hi = sorted((luminance(under), luminance(text)))
        assert (hi + 0.05) / (lo + 0.05) >= 4.5, (scheme, a_line_of, text, under)


def test_a_person_who_asks_for_less_transparency_gets_a_solid_terminal(live, page):
    w, ui = live
    files_world(w)
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-transparency", "value": "reduce"}])
    desk_page(page, ui)
    assert rgba(page, page.eval("getComputedStyle(document.querySelector('#win-tmk-console')).backgroundColor"))[3] == 1.0
    assert page.eval("getComputedStyle(document.querySelector('#win-tmk-console')).backdropFilter") == "none"
    send_line(page, "echo nord > /etc/style/theme")      # a theme keeps it solid
    page.wait("document.documentElement.dataset.theme === 'dark'", 10)
    assert rgba(page, page.eval("getComputedStyle(document.querySelector('#win-tmk-console')).backgroundColor"))[3] == 1.0
    assert page.eval("getComputedStyle(document.querySelector('#win-tmk-console')).backdropFilter") == "none"


def test_the_pages_own_error_is_shown_in_the_terminal(live, page):
    _, ui = live
    desk_page(page, ui)
    page.eval("setTimeout(() => { throw new Error('boom in the page'); }, 0)")      # the top bar's error button is hidden: the Terminal says it
    page.wait(f"{LOG}.includes('boom in the page')", what="the page's own error")
    page.errors.clear()


def test_a_turn_that_did_not_finish_cleanly_says_why_in_the_terminal(live, page):
    w, ui = live
    desk_page(page, ui)
    w.ck._emit("input", trust=Trust.KEYBOARD, text="a line")
    w.ck._emit("error", trust=Trust.KEYBOARD, text="no brain managed it: a: the answer is not JSON")
    w.ck._emit("done", trust=Trust.KEYBOARD, ok=False, cancelled=False, seconds=0.1)
    page.wait(f"{LOG}.includes('did not finish cleanly: no brain managed it: a: the answer is not JSON.')", what="the cause of the unclean end")
    w.ck._emit("input", trust=Trust.KEYBOARD, text="another")      # (a new line starts again: the old cause is not named for it)
    w.ck._emit("done", trust=Trust.KEYBOARD, ok=False, cancelled=False, seconds=0.1)
    page.wait(f"{LOG}.includes('did not finish cleanly: nothing said why')", what="no cause")


def test_a_window_comes_back_to_its_size_when_the_page_grows_again(live, page):
    w, ui = live
    w.ui.put_app("tiny", {"title": "Tiny", "window": {"w": 400, "h": 300}, "view": [{"type": "text", "text": "hello"}]}, "user")
    w.desk.open("tiny")
    desk_page(page, ui)
    still(page, ".tmk-app")
    box = "(() => { const r = document.querySelector('#win-tmk-w1').getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })()"
    big = page.eval(box)
    page.resize(420, 300)      # the page shrinks, and the window with it; then it grows again
    page.wait(f"{box}[0] < {big[0]}", what="the window to shrink")
    page.resize(1100, 700)
    page.wait(f"{box}[0] === {big[0]} && {box}[1] === {big[1]}", what="the window to be its size again")


def test_a_tile_taken_off_the_dock_stays_off_when_the_apps_change_and_after_a_reload(live, page):
    w, ui = live
    d = {"title": "Tiny", "view": [{"type": "text", "text": "hello"}]}
    w.ui.put_app("tiny", d, "user")
    desk_page(page, ui)
    dock_ticks(w)
    page.wait("document.querySelector('#dock [aria-label=Tiny]')", what="the tile")
    r = page.rect("#dock [aria-label=Tiny]")
    page.mouse("mousePressed", r["cx"], r["cy"], button="right")
    page.mouse("mouseReleased", r["cx"], r["cy"], button="right")
    page.wait("[...document.querySelectorAll('[role=menuitem]')].some((e) => /Remove/.test(e.textContent))", what="the tile's menu")
    page.eval("[...document.querySelectorAll('[role=menuitem]')].find((e) => /Remove/.test(e.textContent)).click()")
    page.wait("!document.querySelector('#dock [aria-label=Tiny]')", what="the tile to go")
    w.ui.put_app("other", {**d, "title": "Other"}, "user")      # any change of the apps: the tile does not come back
    dock_ticks(w)      # (the desktop of this test is ticked by hand: its poll sends the change of the apps, and the dock app gives the new one its tile)
    page.wait("document.querySelector('#dock [aria-label=Other]')", what="the new tile")
    assert "Tiny" not in page.eval(DOCK)
    page.call("Page.reload")      # nor after a reload
    page.wait("document.querySelector('#dock [aria-label=Other]')", 10, "the dock")
    assert "Tiny" not in page.eval(DOCK)


# ---- the elements of components.tmk in the desk ------------------------------------------------------------------------------------------
def _switch_app(who):
    """A face with a switch of each kind (a checkbox of class switch, and the tag) and a #who that says which app it is."""
    return {"title": who, "state": {"on": False}, "face": f"<h1 id=who>{who}</h1><input type=checkbox class=switch id=cb><tmk-switch bind=on id=tag aria-label=on></tmk-switch>"}


SIZE = "(() => { const r = document.querySelector('%s').getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })()"


def test_an_own_bigger_switch_reaches_two_face_apps_with_no_change_to_any_app_and_undo_restores_it(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("one", _switch_app("one"), "user")
    w.ui.put_app("two", _switch_app("two"), "user")
    opened(page, w, ui, "one")
    w.desk.open("two")
    sizes = lambda: [in_face(page, SIZE % sel, app) for app in ("one", "two") for sel in ("#cb", "#tag")]
    until(page, "both faces drawn", lambda: all(sizes()))
    assert sizes() == [[42, 25]] * 4      # the shipped switch: --sw 25px, the width is 1.68 of it
    before = [w.win(wid)["frame"]["face"]["stamp"] for wid in ("w1", "w2")]
    w.recompose("switch", "user", edits={"css": [["--sw:25px", "--sw:40px"]]})      # one change of the one element
    until(page, "both faces drawn again with the bigger switch", lambda: sizes() == [[67, 40]] * 4, seconds=12)
    assert [w.win(wid)["frame"]["face"]["stamp"] for wid in ("w1", "w2")] != before and w.ui.apps()["one"].definition == _switch_app("one")      # no app was touched
    w.desk.undo("user")
    until(page, "both faces back to the shipped switch", lambda: sizes() == [[42, 25]] * 4, seconds=12)


RATE = {"title": "Rate", "state": {"stars": 0}, "face": "<h1 id=h></h1><tmk-rating bind=stars></tmk-rating><script>tmk.on(s=>{h.textContent='stars='+s.stars})</script>"}
RATING = {"use": "five stars, <tmk-rating bind=\"stars\"></tmk-rating>: a click on a star stores its number in the bound state",
          "css": "tmk-rating{display:inline-flex;gap:6px;font-size:28px}tmk-rating>span{color:var(--faint);cursor:pointer}tmk-rating>span.on{color:var(--accent)}",
          "js": "tmk.define('rating',class extends tmk.Element{init(){this.keepKids=true;for(let i=1;i<=5;i++){const s=document.createElement('span');s.textContent='*';s.dataset.n=i;this.append(s)}"
                "this.addEventListener('click',e=>{const n=+e.target.dataset.n;if(n)this.put(n===this.value?0:n)})}sync(){[...this.children].forEach((s,i)=>s.classList.toggle('on',i<(+this.value||0)))}})"}


def test_a_new_rating_element_with_js_used_by_name_changes_state_on_a_click_and_undo_takes_the_element_away(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("rate", RATE, "user")
    wid = opened(page, w, ui, "rate")
    until(page, "the face", lambda: in_face(page, "document.getElementById('h') && document.getElementById('h').textContent") == "stars=0")
    assert in_face(page, "customElements.get('tmk-rating') === undefined")      # no such element yet: the tag is plain
    w.recompose("rating", "brain:b", values=RATING)      # the element is made: every face is loaded again with it
    until(page, "the element in the face", lambda: in_face(page, "!!customElements.get('tmk-rating') && document.querySelectorAll('tmk-rating > span').length"))
    assert in_face(page, "document.querySelectorAll('tmk-rating > span').length") == 5
    face_click(page, "tmk-rating > span:nth-child(4)")      # a click on the fourth star
    until(page, "the state stored", lambda: w.win(wid)["frame"]["face"]["state"]["stars"] == 4)
    until(page, "the face to show it", lambda: in_face(page, "document.getElementById('h').textContent + ' ' + document.querySelectorAll('tmk-rating > span.on').length") == "stars=4 4")
    face_click(page, "tmk-rating > span:nth-child(4)")      # the same star again clears it
    until(page, "the state cleared", lambda: w.win(wid)["frame"]["face"]["state"]["stars"] == 0)
    w.desk.undo("user")
    until(page, "the element gone", lambda: in_face(page, "customElements.get('tmk-rating') === undefined && document.querySelectorAll('tmk-rating > span').length === 0"))
    assert "rating" not in w.components.elements()


SYNCS = {"title": "Syncs", "state": {"n": 0}, "face": "<h1 id=h></h1><div id=l></div><script>tmk.on(s=>{h.textContent='n='+s.n;tmk.draw('#l',html`<tmk-nosync></tmk-nosync><tmk-boom></tmk-boom><tmk-ok></tmk-ok>`)})</script>"}
SYNCS_JS = ("tmk.define('nosync',class extends tmk.Element{});tmk.define('boom',class extends tmk.Element{sync(){throw new Error('boom')}});"
            "tmk.define('ok',class extends tmk.Element{sync(){this.setAttribute('data-s','1')}})")


def test_a_draw_syncs_every_element_after_it_even_when_one_has_no_sync_or_throws(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("syncs", SYNCS, "user")
    w.recompose("syncs", "user", values={"use": "three test elements", "css": "tmk-ok{display:block}", "js": SYNCS_JS})
    opened(page, w, ui, "syncs")
    until(page, "the face", lambda: in_face(page, "document.getElementById('h').textContent") == "n=0")
    until(page, "the first draw", lambda: in_face(page, "document.querySelector('tmk-ok').getAttribute('data-s')") == "1")
    # a draw takes data-s off tmk-ok, and puts it back only when the draw goes on past the elements before it (no sync of its own, and one that throws)
    again = "(() => { tmk.draw('#l', html`<tmk-nosync></tmk-nosync><tmk-boom></tmk-boom><tmk-ok></tmk-ok>`); return document.querySelector('tmk-ok').getAttribute('data-s'); })()"
    assert in_face(page, again) == "1"


BOUND = {"title": "All", "state": {"on": False, "view": "a", "level": 10}, "face": "<h1 id=who>all</h1><tmk-switch bind=on id=sw aria-label=on></tmk-switch>"
       "<tmk-seg bind=view id=seg><button value=a>A</button><button value=b>B</button><button value=c>C</button></tmk-seg><tmk-slider bind=level id=sl min=0 max=100 readout></tmk-slider>"}


def test_the_switch_the_seg_and_the_slider_bind_to_declared_state_with_clicks_and_keys(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("all", BOUND, "user")
    wid = opened(page, w, ui, "all")
    state = lambda: w.win(wid)["frame"]["face"]["state"]
    until(page, "the elements drawn", lambda: in_face(page, "document.querySelectorAll('#seg button').length === 3 && document.getElementById('sw').getAttribute('aria-checked')") == "false")
    assert in_face(page, "[...document.querySelectorAll('#seg button')].map(b => b.getAttribute('aria-pressed')).join()") == "true,false,false"
    assert in_face(page, "document.querySelector('#sl output').textContent") == "10" and in_face(page, "document.querySelector('#sl input').style.getPropertyValue('--p')") == "10%"
    face_click(page, "#sw")      # a click flips it
    until(page, "the switch on", lambda: state()["on"] is True)
    until(page, "aria-checked true", lambda: in_face(page, "document.getElementById('sw').getAttribute('aria-checked')") == "true")
    face_click(page, "#seg button:nth-child(2)")
    until(page, "the seg on b", lambda: state()["view"] == "b")
    page.key("ArrowRight")      # on the chosen button, an arrow moves the choice and the focus
    until(page, "the seg on c", lambda: state()["view"] == "c")
    until(page, "the seg shows c", lambda: in_face(page, "[...document.querySelectorAll('#seg button')].map(b => b.getAttribute('aria-pressed')).join()") == "false,false,true")
    in_face(page, "(() => { const i = document.querySelector('#sl input'); i.value = 70; i.dispatchEvent(new Event('input', {bubbles: true})); })()")
    until(page, "the slider stored", lambda: state()["level"] == 70)
    until(page, "the readout and the fill", lambda: in_face(page, "document.querySelector('#sl output').textContent + document.querySelector('#sl input').style.getPropertyValue('--p')") == "7070%")
    w.recompose("chip", "user", edits={"css": [["12px", "13px"]]})      # a reload keeps the state the app holds, and the elements take it again
    until(page, "the new document with the state", lambda: in_face(page, "document.getElementById('sw').getAttribute('aria-checked') + document.querySelector('#sl output').textContent") == "true70")


# ---- a desk that behaves like a desktop: a press anywhere in a window raises it (a face's frame included), Meta opens the Apps view, a question has buttons ----
def face_of(title, **extra):
    return {"title": title, "window": {"w": 360, "h": 260}, "face": f"<h1>{title}</h1><p>a face</p>", **extra}


def shot(page, name):
    """A screenshot for a person to look at, only when TMK_SHOTS names the folder for them."""
    if folder := os.environ.get("TMK_SHOTS"):
        page.shot(f"{folder}/{name}.png")


Z = "(id) => Number(document.getElementById('win-tmk-' + id).style.zIndex)"
TOP = "(() => [...document.querySelectorAll('.wm-win')].sort((a, b) => Number(b.style.zIndex) - Number(a.style.zIndex))[0].querySelector('.wm-name').textContent)()"      # the window drawn over all the others


def cover(page, front, behind, share=0.6):
    """Raise window `front` and drag it so that it covers the right part of `behind` (everything right of `share` of its width); no window ever gets the keys by the drag but `front`."""
    page.click_on(f"#dock [data-win='tmk-{front}']")      # (the title bar may be under another window)
    page.wait(f"document.querySelector('#win-tmk-{front}[data-focused]')", what="the window in front")
    under, over = page.rect(f"#win-tmk-{behind}"), page.rect(f"#win-tmk-{front}")
    bar = page.rect(f"#win-tmk-{front} .wm-name")
    page.drag(bar["cx"], bar["cy"], bar["cx"] + under["x"] + under["w"] * share - over["x"], bar["cy"] + under["y"] - over["y"])
    page.pump(0.3)


def visible_point(page, selector):
    """A point of the element that nothing covers (what a person aims at), in page pixels."""
    return page.eval(f"""(() => {{ const e = document.querySelector({selector!r}), r = e.getBoundingClientRect();
        for (let y = r.y + 8; y < r.bottom; y += 12) for (let x = r.x + 8; x < r.right; x += 12) if (e.contains(document.elementFromPoint(x, y))) return {{x, y}}; return null; }})()""")


def test_a_press_in_the_frame_of_a_window_that_another_covers_raises_it_and_gives_it_the_keys(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("under", face_of("Under", state={"s": ""}, keys={"7": ["add", "7"]}, on={"add": {"args": ["c"], "do": [{"set": {"s": "=s + c"}}]}}), "user")
    w.ui.put_app("over", face_of("Over"), "user")
    desk_page(page, ui)
    a, b = w.desk.open("under"), w.desk.open("over")
    page.wait("document.querySelectorAll('.tmk-app iframe.face[src]').length === 2", what="the frames of both faces")
    still(page, f"#win-tmk-{a}")
    still(page, f"#win-tmk-{b}")
    cover(page, b, a)
    assert page.eval(TOP) == "Over" and page.eval(FOCUSED) == "Over"
    shot(page, "covered-before")
    at = visible_point(page, f"#win-tmk-{a} iframe.face")
    assert at, "a part of Under's frame is in sight"
    page.click(at["x"], at["y"])      # a press in the frame: the page never sees the pointer, the frame does
    page.wait(f"{TOP} === 'Under'", 5, "the window that was pressed in to come to the top")
    assert page.eval(f"({Z})('{a}') > ({Z})('{b}')") and page.eval(FOCUSED) == "Under"
    assert page.eval(f"document.activeElement === document.querySelector('#win-tmk-{a} iframe.face')")      # and the keys are in its frame
    shot(page, "covered-after")
    page.key("7")      # and the keys are the face's: the app maps 7
    until(page, "the key in the app", lambda: w.win(a)["frame"]["face"]["state"]["s"] == "7")


def meta(page, *between, hold=0.0):
    """The Windows key pressed, then `between` (keys typed while it is down), held `hold` seconds, then let go, as the browser gets them: the press carries the Meta modifier, the release does not."""
    page.call("Input.dispatchKeyEvent", type="rawKeyDown", key="Meta", code="MetaLeft", windowsVirtualKeyCode=91, modifiers=4)
    for k in between:
        page.key(k, mods=("meta",))
    page.pump(hold)
    page.call("Input.dispatchKeyEvent", type="keyUp", key="Meta", code="MetaLeft", windowsVirtualKeyCode=91, modifiers=0)


LAUNCHER = "!!document.querySelector('#launcher')"


def test_the_windows_key_pressed_and_let_go_alone_opens_the_apps_view_and_with_another_key_it_does_not(live, page):
    _, ui = live
    desk_page(page, ui)
    assert page.eval(LAUNCHER) is False
    meta(page, "a")      # Meta with a key is that key's chord
    page.pump(0.3)
    assert page.eval(LAUNCHER) is False
    page.click(600, 500)      # a press of the pointer between is no lone press either
    page.call("Input.dispatchKeyEvent", type="rawKeyDown", key="Meta", code="MetaLeft", windowsVirtualKeyCode=91, modifiers=4)
    page.click(600, 500)
    page.call("Input.dispatchKeyEvent", type="keyUp", key="Meta", code="MetaLeft", windowsVirtualKeyCode=91, modifiers=0)
    page.pump(0.3)
    assert page.eval(LAUNCHER) is False
    meta(page)
    page.wait(LAUNCHER, what="the apps view to open on a lone press of Meta")
    shot(page, "meta-apps")
    meta(page)      # again closes it (as Ctrl+Shift+O does)
    page.wait(f"!({LAUNCHER})", what="the apps view to close on the next press")
    page.key("O", mods=("ctrl", "shift"))      # Ctrl+Shift+O stays
    page.wait(LAUNCHER, what="the apps view by Ctrl+Shift+O")


def test_the_windows_key_held_for_longer_than_a_tap_is_the_window_managers_chord_and_opens_nothing(live, page):
    """On Hyprland a SUPER + drag (or a SUPER bind that leaves the focus where it is) gives the page a Meta press and release with nothing between: only the time tells it from a tap."""
    _, ui = live
    desk_page(page, ui)
    meta(page, hold=0.6)
    page.pump(0.3)
    assert page.eval(LAUNCHER) is False
    meta(page, hold=0.1)      # a quick one opens it
    page.wait(LAUNCHER, what="the apps view on a quick press of Meta")


def test_a_quick_super_chord_the_window_manager_takes_opens_nothing_when_it_resizes_hides_or_blurs_the_page(live, page):
    """Super+F on Hyprland is as quick as a tap and the page never sees the F, but the window is resized (or, for a workspace or a new window, the page loses the focus
    or is hidden) within the moment a lone press waits before it acts."""
    _, ui = live
    desk_page(page, ui)
    for change in ("window.dispatchEvent(new Event('resize'))", "window.dispatchEvent(new Event('blur'))", "document.dispatchEvent(new Event('visibilitychange'))"):
        meta(page, hold=0.1)
        page.eval(change)
        page.pump(0.5)
        assert page.eval(LAUNCHER) is False, change
    meta(page, hold=0.1)      # a tap with none of those still opens it
    page.wait(LAUNCHER, what="the apps view on a quick press of Meta")


def test_a_key_that_the_desktops_own_table_takes_ends_a_lone_press_of_the_windows_key(live, page):
    _, ui = live
    desk_page(page, ui)
    page.eval("document.activeElement.blur()")      # (the prefix is not armed in a field)
    page.key("a", mods=("ctrl",))      # the prefix: the next key is a command of the desktop, and its table consumes it (and stops the event: only a listener of the window before theirs sees it)
    meta(page, "o")      # Meta down, o (their launcher key, armed), Meta let go: the launcher opens once, and the release does not toggle it shut
    page.wait(LAUNCHER, what="the launcher by the prefix and o")
    page.pump(0.4)
    assert page.eval(LAUNCHER) is True


def test_keys_meta_rebinds_the_windows_key_to_an_app_or_to_nothing(live, page):
    w, ui = live
    w.ui.put_app("keys", KEYS, "user")
    desk_page(page, ui)
    w.desk.ui.configure({"keys": {"meta": "none"}}, "user"); w.desk.sync()
    page.pump(0.5)
    meta(page)
    page.pump(0.3)
    assert page.eval(LAUNCHER) is False and page.eval(NAMES) == ["Terminal"]
    w.desk.ui.configure({"keys": {"meta": "app:keys"}}, "user"); w.desk.sync()
    page.pump(0.5)
    meta(page)
    page.wait(f"{FOCUSED} === 'Keys'", 10, "the app that Meta opens")
    assert page.eval(LAUNCHER) is False


def test_the_windows_key_alone_works_with_the_keys_in_a_face_too(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("under", face_of("Under"), "user")
    wid = opened(page, w, ui, "under", front=True)
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    at = visible_point(page, f"#win-tmk-{wid} iframe.face")
    page.click(at["x"], at["y"])
    page.wait("document.activeElement.matches('iframe.face')", what="the keys in the frame")
    meta(page, "a")      # a chord in the frame is the frame's
    page.pump(0.4)
    assert page.eval(LAUNCHER) is False
    meta(page)
    page.wait(LAUNCHER, what="the apps view by a lone press of Meta typed in a face")


def test_the_windows_key_typed_in_a_face_long_after_the_last_click_still_opens_the_apps_view_and_a_forged_release_does_not(live, face_page):
    """In Chromium a Meta press gives no user activation (and its release never does): once the click's has run out (5 s) the lone press is still the person's."""
    page = face_page
    w, ui = live
    w.ui.put_app("under", face_of("Under"), "user")
    wid = opened(page, w, ui, "under", front=True)
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    at = visible_point(page, f"#win-tmk-{wid} iframe.face")
    page.click(at["x"], at["y"])
    page.wait("document.activeElement.matches('iframe.face')", what="the keys in the frame")
    page.pump(6.0)
    assert page.eval("navigator.userActivation.isActive") is False
    meta(page)
    page.wait(LAUNCHER, what="the apps view by a lone press of Meta, with the click long past")
    assert "tried to act" not in page.eval(LOG)      # and the page does not blame the app for it
    meta(page)
    page.wait(f"!({LAUNCHER})", what="the next press to close it")
    assert "tried to act" not in page.eval(LOG)
    # a release that no forwarded press came before opens nothing (a face may forge the message, as it may forge a key)
    in_face(page, "parent.postMessage({tmk: 'up', key: 'Meta', code: 'MetaLeft', release: true}, '*')")
    page.pump(0.4)
    assert page.eval(LAUNCHER) is False


@pytest.fixture
def brain_site(world):
    """A page on a cockpit whose brain answers each line with the next reply."""
    from test_cockpit import FakeBrain, reply

    def make(*replies):
        brain = FakeBrain("b", [reply(r) for r in replies])
        w = world(brain)
        ui = webui.WebUI(w.ck, port=0)
        ui.heartbeat = 0.5
        ui.start()
        stops.append(ui)
        return w, ui
    stops = []
    yield make
    for ui in stops:
        ui.stop()


def test_an_app_a_brain_makes_for_a_line_the_user_typed_opens_on_top_with_the_keys(brain_site, page):
    _w, ui = brain_site({"kind": "app", "name": "habits", "def": {"title": "Habits", "view": [{"type": "text", "text": "hello"}]}})
    desk_page(page, ui)
    page.click_on("#win-tmk-console [aria-label=Maximize]")      # a Terminal as big as the page: a window that opened under it would not be seen
    page.pump(0.5)
    send_line(page, "make me a habits app")
    page.wait(f"{NAMES}.includes('Habits')", 10, "the new window")
    page.wait(f"{FOCUSED} === 'Habits'", 10, "the new window to take the keys")
    page.pump(0.5)
    assert page.eval(TOP) == "Habits"      # drawn over the Terminal, read from the z-order of the DOM
    assert page.eval("(() => { const r = document.querySelector('.tmk-app').closest('.wm-win').getBoundingClientRect(); return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2).closest('.wm-win').querySelector('.wm-name').textContent; })()") == "Habits"      # and nothing hides it
    shot(page, "new-window-on-top")


def test_a_card_drawn_for_the_users_own_line_opens_on_top_with_the_keys_and_a_clock_s_card_does_not(live, page):
    w, ui = live
    desk_page(page, ui)
    w.ck._emit_ui({"title": "Clock", "blocks": [{"type": "text", "text": "tick"}]})
    page.wait(f"{NAMES}.includes('Clock')", 10, "the card of a clock")
    page.pump(0.4)
    assert page.eval(FOCUSED) == "Terminal"
    w.ck._own, w.ck._turn_thread = True, __import__("threading").get_ident()
    w.ck._emit_ui({"title": "Choice", "blocks": [{"type": "text", "text": "pick"}]})
    page.wait(f"{FOCUSED} === 'Choice'", 10, "the card of the user's own line to take the keys")
    assert page.eval(TOP) == "Choice"
    w.ck._own = False


def test_a_question_has_a_button_for_each_answer_that_sends_the_answer_line_with_the_shown_number(live, page):
    w, ui = live
    desk_page(page, ui)
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="list A")
    labels = "[...document.querySelectorAll('.tmk-answers button')].map((b) => b.textContent)"
    assert page.eval(labels) == ["Run it", "Don't"]
    page.click_on(".tmk-answers button")      # at once: the question has not counted as shown yet
    page.pump(0.2)
    assert "echo A" not in w.rt.calls
    page.pump(0.6)
    assert page.eval("[...document.querySelectorAll('.tmk-answers button')].every((b) => !b.disabled)")
    shot(page, "question-buttons")
    page.click_on(".tmk-answers button")
    for _ in range(50):
        if "echo A" in w.rt.calls:
            break
        page.pump(0.1)
    assert w.rt.calls.count("echo A") == 1 and not w.ck._held      # the same line as typing :approve
    assert page.eval("[...document.querySelectorAll('.tmk-answers button')].every((b) => b.disabled)")      # answered: not twice
    assert "type :approve" in page.eval(LOG)      # and the typed answer is still told


def test_a_question_about_a_host_is_answered_by_its_buttons_and_the_old_questions_buttons_stop_working(live, page):
    w, ui = live
    desk_page(page, ui)
    w.ck._net_q = NA.Question(("shown.example",), app="calc")
    w.ck._ask_user("a brain wants shown.example", ["shown.example"], "shown.example", [("Session", "session"), ("Always", "always"), ("No", "no")])
    page.wait(f"{LOG}.includes('shown.example')", what="the first host")
    page.pump(0.7)
    w.ck._end_question()
    w.ck._net_q = NA.Question(("other.example",), app="calc")
    w.ck._ask_user("a brain wants other.example", ["other.example"], "other.example", [("Session", "session"), ("Always", "always"), ("No", "no")])
    page.wait(f"{LOG}.includes('other.example')", what="the second host")
    assert page.eval("document.querySelectorAll('.tmk-answers button:not([disabled])').length") == 0      # the first one's are over, the second one's wait their half second
    page.pump(0.7)
    assert page.eval("[...document.querySelectorAll('.tmk-answers')].map((d) => [...d.children].filter((b) => !b.disabled).length)") == [0, 3]
    page.click_on(".tmk-answers button:not([disabled])")      # Session (the first of the new question: the old one's are shut)
    for _ in range(50):
        if any(e["type"] == "input" and e["text"] == "session" for e in w.ck.events(0)):
            break
        page.pump(0.1)
    assert [e["text"] for e in w.ck.events(0) if e["type"] == "input"] == ["session"]      # the word, as typed (the old question's buttons sent nothing)


def test_a_question_brings_back_the_terminal_that_is_minimized_or_closed_and_keeps_the_keys_in_the_field_the_person_types_in(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("form", {"title": "Form", "window": {"w": 360, "h": 260}, "face": "<input id=f placeholder=typing>"}, "user")
    wid = opened(page, w, ui, "form", front=True)
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    page.click_on("#win-tmk-console [aria-label=Minimize]")      # the Terminal is out of sight
    page.pump(0.5)
    at = visible_point(page, f"#win-tmk-{wid} iframe.face")
    page.click(at["x"], at["y"])      # the person is in the Form
    page.wait("document.activeElement.matches('iframe.face')", what="the keys in the Form")
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="the question")
    page.wait(f"{TOP} === 'Terminal' && !document.querySelector('#win-tmk-console[data-hidden]')", 5, "the Terminal back, in front")
    page.pump(0.5)      # (the manager's own focus change may come after the call that raised it: it takes nothing)
    assert page.eval("document.activeElement.matches('iframe.face')")      # the keys did not move
    shot(page, "question-raises-terminal")
    page.type("ab")      # (they go to the Form, not to the prompt)
    assert page.eval(PROMPT) == ""
    w.ck._end_question()
    still(page, "#win-tmk-console")      # (it comes back with a short animation)
    page.click_on("#win-tmk-console [aria-label=Close]")      # the Terminal is closed
    page.wait("!document.getElementById('win-tmk-console')", what="the Terminal to close")
    page.click(at["x"], at["y"])
    page.wait("document.activeElement.matches('iframe.face')", what="the keys in the Form again")
    hold(w, "echo B")
    page.wait("document.getElementById('win-tmk-console')", 5, "the Terminal to open for the question")
    page.wait(f"{LOG}.includes('echo B')", what="the second question")
    page.pump(0.5)      # (a Terminal that opens new: its focus callback comes with the window, whenever the manager makes it)
    assert page.eval("document.activeElement.matches('iframe.face')")


def test_a_question_said_again_does_not_bring_the_terminal_back_over_what_the_person_put_in_front(live, page):
    w, ui = live
    desk_page(page, ui)
    hold(w, "echo A")
    page.wait(f"{LOG}.includes('echo A')", what="the question")
    q = [e for e in w.ck.events(0) if e["type"] == "ask"][-1]
    page.click_on("#win-tmk-console [aria-label=Minimize]")
    page.wait("document.querySelector('#win-tmk-console[data-hidden]')", what="the Terminal out of sight")
    w.ck._emit("ask", **{k: v for k, v in q.items() if k not in ("id", "turn", "type", "beside")})      # the same question (the same number), as the server says it again
    page.pump(0.6)
    assert page.eval("!!document.querySelector('#win-tmk-console[data-hidden]')")
    w.ck._end_question()
    hold(w, "echo B")      # another question is another matter: the Terminal comes back
    page.wait("!document.querySelector('#win-tmk-console[data-hidden]')", 5, "the Terminal back for a new question")
