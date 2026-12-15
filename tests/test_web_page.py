"""The real page (tmk/web/*) in headless chromium, driven over the DevTools protocol (tests/cdp_page.py): what the desktop's windows, the dock, the
launcher and the Look menu do for a person with a mouse and a keyboard. One browser for the file, a tab and a Cockpit with a real Desktop for each
test; every wait is on a condition. Skipped without chromium; slow only because a browser starts."""
import json
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from cdp_page import CHROMIUM, Browser
from test_desktop import World, panes_app, tables_app, trees_app, world  # noqa: F401 - the fixture
from test_webui import home, post, req, wait_for  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import policy as P
from tmk import webui
from tmk.security import Trust

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed")]


@pytest.fixture(scope="module")
def browser():
    cache = Path.home() / ".cache"
    root = Path(tempfile.mkdtemp(prefix="tmk-chromium-", dir=cache if cache.is_dir() else Path.home()))     # the home disk, not the tmpfs
    b = Browser(root / "profile")
    yield b
    b.close()
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def page(browser):
    p = browser.page()
    yield p
    p.pump()
    errors = [e for e in p.errors if e]
    browser.drop(p)
    assert errors == [], errors


@pytest.fixture
def site(world):  # noqa: F811
    w = world()
    ui = webui.WebUI(w.ck, port=0)
    ui.grace, ui.heartbeat, ui.popout_grace, ui.popout_wait = 0.05, 0.5, 0.3, 5.0
    ui.start()
    yield w, ui
    ui.stop()


@pytest.fixture
def waiting_site(world):  # noqa: F811
    """A page on a cockpit whose only brain waits for the Stop: a turn that asks it is parked (#34)."""
    from test_cockpit import FakeBrain
    brain = FakeBrain("b", ["BLOCK"])
    w = world(brain)
    ui = webui.WebUI(w.ck, port=0)
    ui.grace, ui.heartbeat, ui.popout_grace, ui.popout_wait = 0.05, 0.5, 0.3, 5.0
    ui.start()
    yield w, ui, brain
    w.ck.cancel()
    ui.stop()


def send_line(page, text):
    page.eval("document.getElementById('line').focus()")
    page.type(text + "\n")


def transcript(page):
    return page.eval("document.getElementById('transcript').innerText")


def load(page, ui, width=1100, height=700):
    page.goto(ui.url, width, height)
    page.wait("typeof desk !== 'undefined' && desk.on && document.querySelector('#st-conn').textContent === 'live'", what="the page to connect")
    page.wait("!document.querySelector('#apps-btn').hidden")


def opened(page, w, name):
    """Open an app and wait for its window in the page; its id."""
    wid = w.desk.open(name)
    page.wait(f"document.querySelector('.win[data-win={wid}]')", what=f"the window of {name}")
    return wid


def display(page, wid="w1"):
    return page.eval(f"document.querySelector('.win[data-win={wid}] .display .dv').textContent")


def shows(page, text, wid="w1"):
    page.wait(f"document.querySelector('.win[data-win={wid}] .dv').textContent === {text!r}", what=f"the display to show {text}")


def click_label(page, label, wid="w1"):
    r = page.eval(f"(() => {{ const b = [...document.querySelectorAll('.win[data-win={wid}] button')].find((x) => x.textContent === {label!r}); "
                  "const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
    page.click(r["x"], r["y"])


def focused_in(page, selector):
    return page.eval(f"!!document.activeElement && !!document.activeElement.closest({selector!r})")


def rect(page, wid):
    r = page.rect(f".win[data-win={wid}]")
    return {k: round(r[k]) for k in ("x", "y", "w", "h")}


def counter(**kw):
    return {"title": "Counter", "state": {"n": 0, "hist": []}, "tick": 250,
            "on": {"tick": {"do": [{"set": {"n": "=n + 1", "hist": "=push(hist, n, 12)"}}]}}, "view": [{"type": "display", "text": "=str(n)"}], **kw}


def ticks(w, page, n=2):
    """Let the open apps tick n times and wait until the page shows what the last tick made."""
    for _ in range(n):
        w.tick()
    want = w.text("w1")
    page.wait(f"[...document.querySelectorAll('.win .dv')].some((d) => d.textContent === {want.split(' | ')[0]!r})", what="the page to show the new frame")


def settle(page, ms=150):
    """For the absence of something: give the page a moment and look (a wait on a condition cannot show that nothing happens)."""
    page.eval(f"new Promise((ok) => setTimeout(ok, {ms}))")


CARD = {"title": "Dice", "blocks": [{"type": "button", "label": "Roll", "on_click": {"run": "echo rolled"}}]}


# ---- a card on the canvas, and the page as it was ---------------------------------------------------------------------------------------
def test_a_card_that_is_on_the_canvas_when_the_page_loads_has_its_three_buttons_and_becomes_a_window(site, page):
    w, ui = site
    w.ck._emit_ui(CARD)
    load(page, ui)
    page.wait("document.querySelector('.card .ctl') && document.querySelector('.card .ctl').textContent === 'Pin Window Close'", what="the card's buttons, no 'null' in them")
    page.click_on(".card .ctl button", 1)
    page.wait("document.querySelector('.win .wname')")
    assert page.eval("document.querySelectorAll('.card').length") == 0
    assert page.eval("document.querySelector('.win .wname').textContent") == "Dice"
    page.call("Page.reload")
    page.wait("document.querySelector('.win .wname')")                  # the window comes back with the page (the server keeps it)
    assert page.eval("document.querySelectorAll('.card').length") == 0


LINE = {"type": "chart", "kind": "line", "labels": ["a", "b", "c"], "series": [{"name": "n", "values": [1, 3, 2]}]}


def test_a_page_without_layers_is_the_page_as_it_was_and_the_intended_differences(site, page):
    w, ui = site
    w.ck._emit_ui({**CARD, "blocks": [*CARD["blocks"], LINE]})
    load(page, ui)
    page.wait("document.querySelector('.card .chart path.line')", what="the card's chart")
    assert page.eval("document.querySelectorAll('.card .chart path.area').length") == 0, "a one-series line chart has no fill outside a window"
    page.wait("document.querySelector('.card .ctl').textContent === 'Pin Window Close'")
    # The intended differences: the Apps button on the canvas bar, the Window button on a card. Nothing else: no Look button there, no window, no dock,
    # no desktop, the two columns of today, the prompt where it was, no docked pane.
    assert page.eval("[...document.querySelectorAll('#canvas-bar button')].map((b) => b.textContent)") == ["Pins", "Brains", "Stats", "Apps"]
    assert page.eval("[...document.querySelectorAll('#row button')].map((b) => b.textContent)") == ["Attach", "Send", "Stop"]
    assert page.eval("[...document.querySelectorAll('.card .ctl button')].map((b) => b.textContent)") == ["Pin", "Window", "Close"]
    assert page.eval("document.querySelectorAll('.win').length") == 0 and page.eval("document.getElementById('dock').hidden")
    assert page.eval("document.body.classList.contains('desktop')") is False and page.eval("document.querySelector('#panes').offsetHeight") == 0
    cols = page.eval("getComputedStyle(document.getElementById('app')).gridTemplateColumns.split(' ').map(parseFloat)")
    assert len(cols) == 2 and abs(cols[0] - cols[1]) <= 1
    term, canvas, prompt = page.rect("#term"), page.rect("#canvas-wrap"), page.rect("#prompt")
    assert term["x"] == 0 and abs(canvas["x"] - term["w"]) <= 1 and abs(term["y"] - canvas["y"]) <= 1
    assert prompt["y"] + prompt["h"] == pytest.approx(term["y"] + term["h"], abs=1)
    assert page.eval("document.getElementById('empty').hidden") is True                  # a card is drawn: today's rule for the hint
    assert page.eval("getComputedStyle(document.getElementById('status')).display") != "none"


# ---- the calculator: clicks and keys ------------------------------------------------------------------------------------------------------
def test_the_calculator_by_real_clicks(site, page):
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    for label in ("7", "+", "5", "="):
        click_label(page, label, wid)
    shows(page, "12", wid)
    assert focused_in(page, ".win") and page.eval("document.activeElement.tagName") != "BUTTON", "the window keeps the focus, not the clicked button"


def test_a_click_then_typing_goes_to_the_calculator_and_enter_does_not_press_the_clicked_button_again(site, page):
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    click_label(page, "7", wid)
    page.type("+3\n")
    shows(page, "10", wid)                                                              # not 37


def test_keys_typed_fast_arrive_in_the_order_they_were_typed(site, page):
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    click_label(page, "AC", wid)
    for burst in ("1234567890", "9876543210", "5555566666"):
        page.type(burst)
        shows(page, burst, wid)
        page.type("c")
        shows(page, "0", wid)


def test_a_reload_keeps_where_the_window_was(site, page):
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    r = page.rect(f".win[data-win={wid}] .wtitle")
    page.drag(r["x"] + 60, r["y"] + 10, r["x"] - 100, r["y"] + 120)
    at = rect(page, wid)
    page.wait("(async () => { await new Promise((ok) => setTimeout(ok, 350)); return !!sessionStorage.getItem('tmk-geo'); })()")      # saved 300 ms after a move
    page.call("Page.reload")
    page.wait(f"document.querySelector('.win[data-win={wid}]')")
    assert rect(page, wid) == at


# ---- a new server in the same tab -----------------------------------------------------------------------------------------------------------
def test_a_new_server_in_the_same_tab_does_not_keep_the_old_ones_windows(site, page, world):  # noqa: F811
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    for label in ("1", "2", "3"):
        click_label(page, label, wid)
    shows(page, "123", wid)
    port = ui.port
    ui.stop()
    w2 = world(root=w.root / "second")
    w2.desk.open("sysmon")                                                              # w1 again, with a rev of 1: the old w1 had many more
    ui2 = webui.WebUI(w2.ck, port=port)
    ui2.start()
    try:
        page.call("Page.navigate", url=ui2.url)                                         # the person pastes the new address into the same tab
        page.wait("document.querySelector('.win[data-win=w1] .wname') && document.querySelector('#st-conn').textContent === 'live'", 8, "the new server's window")
        assert page.eval("document.querySelector('.win[data-win=w1] .wname').textContent") == "System monitor"
        assert page.eval("document.querySelectorAll('.win').length") == 1
    finally:
        ui2.stop()


# ---- hot reload ------------------------------------------------------------------------------------------------------------------------------
def test_a_table_that_gains_on_row_in_a_hot_reload_has_clickable_rows_and_loses_them_again(site, page):
    w, ui = site
    base = {"title": "Pick", "state": {"hit": 0}, "on": {"pick": {"args": ["r"], "do": [{"set": {"hit": "=hit + 1"}}]}},
            "view": [{"type": "text", "text": "=str(hit)"}, {"type": "table", "columns": ["a"], "rows": [["x"], ["y"]]}]}
    withrow = {**base, "view": [base["view"][0], {**base["view"][1], "on_row": {"on": "pick", "with": ["=row[0]"]}}]}
    w.ui.put_app("pick", base, "user")
    load(page, ui)
    opened(page, w, "pick")
    assert page.eval("document.querySelectorAll('.win tbody tr.click').length") == 0
    w.ui.put_app("pick", withrow, "user")
    w.desk.sync()
    page.wait("document.querySelectorAll('.win tbody tr.click').length === 2", what="rows that can be clicked")
    page.click_on(".win tbody tr.click", 1, 2)
    page.wait("document.querySelector('.win .textblock').textContent === '1'", what="the row's handler")
    w.ui.put_app("pick", base, "user")
    w.desk.sync()
    page.wait("document.querySelectorAll('.win tbody tr.click, .win tbody tr[tabindex]').length === 0")


def test_a_form_field_keeps_its_text_and_caret_over_live_frames(site, page):
    w, ui = site
    w.ui.put_app("memo", counter(view=[{"type": "display", "text": "=str(n)"}, {"type": "form", "fields": [{"name": "note", "type": "text"}], "submit": {"on": "tick"}}]), "user")
    load(page, ui)
    opened(page, w, "memo")
    page.click_on(".win input[type=text]")
    page.type("abcdef")
    page.eval("document.activeElement.setSelectionRange(2, 2)")
    ticks(w, page, 3)
    assert page.eval("[document.activeElement.tagName, document.activeElement.value, document.activeElement.selectionStart]") == ["INPUT", "abcdef", 2]


def test_a_form_the_app_took_empties_its_fields_without_a_value_and_one_it_refused_keeps_its_text(site, page):
    w, ui = site
    form = {"type": "form", "fields": [{"name": "t", "type": "text"}, {"name": "d", "type": "number"}, {"name": "k", "type": "text", "value": "=keep"}],
            "submit": {"on": "add", "with": ["=t", "=d"]}}
    w.ui.put_app("memo", {"title": "Memo", "state": {"items": [], "keep": "x", "n": 0},
                          "on": {"add": {"args": ["t", "d"], "do": [{"set": {"items": "=push(items, [t], 9)", "n": "=10 // d"}}]}},
                          "view": [{"type": "text", "text": "=str(len(items)) + ' items'"}, form]}, "user")
    load(page, ui)
    opened(page, w, "memo")
    values = "[...document.querySelectorAll('.win input')].map((i) => i.value)"
    page.click_on(".win input[type=text]")
    page.type("milk")
    page.eval("document.querySelectorAll('.win input')[1].value = '0'")
    page.type("\n")                                                       # the app refuses it (a division by zero): the error shows, the text stays
    page.wait("document.querySelector('.win .werr') && !document.querySelector('.win .werr').hidden && document.querySelector('.win .werr').textContent !== ''", what="the error")
    assert page.eval(values) == ["milk", "0", "x"]
    page.eval("document.querySelectorAll('.win input')[1].value = '2'")
    page.click_on(".win input[type=text]")
    page.type("\n")
    page.wait(f"{values}.join('|') === '||x' && document.querySelector('.win .textblock').textContent === '1 items'", what="the empty fields")
    assert page.eval("document.activeElement.type") == "text" and focused_in(page, ".win")      # the focus stays


def test_a_live_chart_keeps_the_focus_on_its_data_table_and_its_tooltip_element(site, page):
    w, ui = site
    chart = {"type": "chart", "kind": "line", "labels": {"each": "=hist", "item": "=str(it)"}, "series": [{"name": "n", "values": "=hist"}]}
    w.ui.put_app("live", counter(view=[{"type": "display", "text": "=str(n)"}, chart]), "user")
    load(page, ui)
    opened(page, w, "live")
    ticks(w, page, 3)
    assert page.eval("document.querySelectorAll('.win .chart path.area').length") == 1, "a window's one-series line chart has its fill"
    page.eval("window.__tip = document.querySelector('.win .tip'); document.querySelector('.win .chart summary').focus()")
    ticks(w, page, 3)
    assert page.eval("document.activeElement.tagName") == "SUMMARY"
    page.eval("document.querySelector('.win .chart svg').focus()")
    ticks(w, page, 2)
    assert page.eval("document.activeElement.tagName.toLowerCase()") == "svg" and page.eval("document.querySelector('.win .tip') === window.__tip")


# ---- windows with the pointer ------------------------------------------------------------------------------------------------------------
def test_drag_snap_and_resize_with_the_pointer_and_going_narrow_and_back_keeps_the_size(site, page):
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    a = page.rect("#desk")
    bar = page.rect(f".win[data-win={wid}] .wtitle")
    page.drag(bar["x"] + 50, bar["y"] + 10, 3, 300, release=False)                      # to the left edge: the glass preview shows
    page.wait("document.getElementById('snap').classList.contains('on')", what="the snap preview")
    page.call("Input.dispatchMouseEvent", type="mouseReleased", x=3, y=300, button="left", clickCount=1)
    page.wait(f"document.querySelector('.win[data-win={wid}]').offsetLeft < 20 && document.querySelector('.win[data-win={wid}]').offsetHeight > {a['h'] - 30}")
    left = rect(page, wid)
    assert left["w"] == pytest.approx((a["w"] - 3 * 8) / 2, abs=2) and left["x"] == 8
    bar = page.rect(f".win[data-win={wid}] .wtitle")
    page.drag(bar["x"] + 50, bar["y"] + 10, 500, 90)                                    # off the edge: its own size again, where the pointer let go
    page.wait(f"document.querySelector('.win[data-win={wid}]').offsetHeight < {left['h']}")
    free = rect(page, wid)
    se = page.rect(f".win[data-win={wid}] .rz.se")
    page.drag(se["cx"], se["cy"], se["cx"] + 80, se["cy"] + 60)
    page.wait(f"document.querySelector('.win[data-win={wid}]').offsetWidth > {free['w'] + 70}")
    big = rect(page, wid)
    assert big["w"] == pytest.approx(free["w"] + 80, abs=2) and big["h"] == pytest.approx(free["h"] + 60, abs=2)
    page.resize(600, 700)                                                               # a narrow page: the window fills it
    page.wait(f"document.querySelector('.win[data-win={wid}]').offsetWidth === document.getElementById('desk').clientWidth")
    page.resize(1100, 700)
    page.wait(f"document.querySelector('.win[data-win={wid}]').offsetWidth < 700")
    assert rect(page, wid) == big, "narrow and back: the window has the size it was given"


def test_tiled_windows_cast_a_small_shadow_and_the_focused_one_a_little_larger(site, page):
    w, ui = site
    load(page, ui)
    a, b = opened(page, w, "calc"), opened(page, w, "sysmon")
    page.key("t", code="KeyT", mods=("ctrl", "alt"))
    page.wait("document.querySelectorAll('.win.tiled').length === 2", what="both windows tiled")
    ra, rb = rect(page, a), rect(page, b)
    assert ra["x"] + ra["w"] <= rb["x"] or rb["x"] + rb["w"] <= ra["x"]
    shadows = page.eval("[...document.querySelectorAll('.win')].map((e) => [e.classList.contains('focused'), getComputedStyle(e).boxShadow])")
    on, off = [s for f, s in shadows if f], [s for f, s in shadows if not f]
    assert len(on) == 1 and len(off) == 1 and "0px 2px 8px" in off[0] and "0px 4px 14px" in on[0]


def test_a_calculator_tiled_into_one_of_three_windows_does_not_scroll(site, page):
    w, ui = site
    load(page, ui, 1100, 680)
    calc = opened(page, w, "calc")
    opened(page, w, "sysmon")
    opened(page, w, "telemetry")
    page.key("t", code="KeyT", mods=("ctrl", "alt"))
    page.wait("document.querySelectorAll('.win.tiled').length === 3")
    page.wait(f"(() => {{ const b = document.querySelector('.win[data-win={calc}] .wbody'); return b.scrollHeight <= b.clientHeight + 1; }})()", what="the buttons to shrink to fit")
    assert page.eval(f"document.querySelector('.win[data-win={calc}] .buttons').getBoundingClientRect().height") > 140


# ---- layouts --------------------------------------------------------------------------------------------------------------------------------
def test_switching_to_the_desktop_layout_keeps_the_prompt_text_and_focus_and_does_not_reload_an_html_app_on_the_canvas(site, page, monkeypatch):
    w, ui = site
    served = []                                                                         # what the server was asked for: a reloaded iframe asks again
    dispatch = webui._Handler._dispatch
    monkeypatch.setattr(webui._Handler, "_dispatch", lambda self, method: (served.append(self.path), dispatch(self, method))[1])
    def frames():
        return sum(1 for p in served if p.startswith("/frame/"))
    w.ck._emit_ui({"title": "Mini", "blocks": [{"type": "html", "html": "<p>hi</p>", "callbacks": {}}]})
    load(page, ui)
    page.wait("document.querySelector('.card iframe[src]')", what="the mini-app's frame")
    wid = opened(page, w, "calc")
    page.click_on("#line")
    page.type("echo half typed")
    settle(page, 300)
    before = frames()
    assert before >= 1
    post(ui, "desk_layout", {"web": "desktop"})
    page.wait("document.body.classList.contains('desktop')", what="the desktop layout")
    assert page.eval("[document.getElementById('line').value, document.activeElement.id]") == ["echo half typed", "line"]
    c = rect(page, wid)                                                                 # the console and the canvas lie under the open app, not over it
    assert page.eval(f"document.elementFromPoint({c['x'] + 50}, {c['y'] + 10}).closest('.win').dataset.win") == wid
    post(ui, "desk_layout", {"web": "split"})
    page.wait("!document.body.classList.contains('desktop')")
    settle(page, 300)
    assert page.eval("[document.getElementById('line').value, document.activeElement.id]") == ["echo half typed", "line"]
    assert frames() == before, "the iframe is moved, not reloaded"
    post(ui, "desk_layout", {"web": "desktop"})                                         # the desktop layout again, for its edge
    page.wait("document.body.classList.contains('desktop')")
    bar = page.rect(f".win[data-win={wid}] .wtitle")
    page.drag(bar["x"] + 50, bar["y"] + 10, 1096, 300, release=False)                  # to the right edge, where its resize handles stick out of the page
    page.wait("document.getElementById('snap').classList.contains('on')")
    assert page.eval("innerHeight === document.documentElement.clientHeight"), "no scrollbar for the handles"
    page.call("Input.dispatchMouseEvent", type="mouseReleased", x=1096, y=300, button="left", clickCount=1)


def test_layout_side_and_panes_set_the_canvas_share_and_dock_apps_over_the_cards(site, page):
    w, ui = site
    w.ck._emit_ui(CARD)
    load(page, ui)
    w.ui.configure({"layout": {"side": 40, "panes": ["calc"]}}, "user")
    wid = opened(page, w, "calc")
    w.desk.sync()
    page.wait(f"document.querySelector('#panes .win[data-win={wid}]')", what="the calculator docked in the canvas column")
    assert page.rect("#canvas-wrap")["w"] == pytest.approx(0.4 * 1100, abs=3)
    for side, share in ((30, 0.3), (None, 0.5)):      # 30 is a width like any other; taken out, the page is half and half
        w.ui.configure({"layout": {"side": side}}, "user")
        w.desk.sync()
        page.wait(f"Math.abs(document.getElementById('canvas-wrap').getBoundingClientRect().width - {share * 1100}) < 3", what=f"the canvas column for side {side}")
    assert page.rect("#panes .win")["y"] < page.rect(".card")["y"]
    assert page.eval("document.getElementById('empty').hidden")
    post(ui, "desk_layout", {"web": "desktop"})                                         # neither applies in the desktop layout: the window floats again
    page.wait(f"document.querySelector('#desk .win[data-win={wid}]') && !document.querySelector('#panes .win')")


def test_esc_on_a_narrow_page_gives_the_prompt_back_and_an_esc_inside_an_ime_composition_does_not(site, page):
    w, ui = site
    load(page, ui, 600, 700)
    wid = opened(page, w, "calc")
    page.eval(f"document.querySelector('.win[data-win={wid}]').focus()")
    page.eval("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', isComposing: true, bubbles: true }))")
    assert focused_in(page, ".win")
    page.key("Escape")
    page.wait("document.activeElement.id === 'line'")
    assert page.eval("getComputedStyle(document.querySelector('.win')).display") == "none", "the prompt is not under a window"


# ---- keys, focus, the launcher, the menu -------------------------------------------------------------------------------------------------------
def test_mapped_function_keys_are_taken_from_the_browser_and_f2_none_means_none(site, page):
    _, ui = site
    load(page, ui)
    page.eval("window.__dp = []; window.addEventListener('keydown', (e) => __dp.push([e.key, e.defaultPrevented]))")
    post(ui, "desk_key", {"key": "f7", "target": "app:calc"})
    page.wait("true")
    settle(page, 300)                                                                   # the page learns the key from the config message
    page.key("F7")                                                                      # from the prompt: opens it, as the terminal does
    page.wait("document.querySelector('.win') && document.activeElement.closest('.win')", what="the calculator, with the focus")
    page.click_on("#line")
    page.key("F7")                                                                      # from the prompt again: focuses it, does not close it
    page.wait("document.activeElement.closest('.win')", what="the focus in the window")
    assert page.eval("document.querySelectorAll('.win').length") == 1
    page.key("F7")                                                                      # from inside it: closes it
    page.wait("!document.querySelector('.win')", what="the window to close")
    page.key("F2")
    page.wait("!document.getElementById('panel').hidden", what="the stats panel")
    page.key("F2")
    page.wait("document.getElementById('panel').hidden")
    post(ui, "desk_key", {"key": "f2", "target": "none"})
    settle(page, 300)
    page.key("F2")
    settle(page, 100)
    assert page.eval("document.getElementById('panel').hidden"), "F2 mapped to none opens nothing"
    assert page.eval("__dp.filter(([k]) => k === 'F7').every(([, d]) => d) && __dp.filter(([k]) => k === 'F2').map(([, d]) => d).join()") == "true,true,false"
    page.key("F3")                                                                      # the browser's own keys (find, F6 for the address bar) are never taken
    page.key("F6")
    settle(page, 100)
    assert page.eval("__dp.filter(([k]) => k === 'F3' || k === 'F6').map(([, d]) => d).join()") == "false,false" and page.eval("document.getElementById('launcher').hidden")


def test_holding_a_mapped_function_key_does_not_open_and_close_in_turn(site, page):
    """e4 of the second front-end review: the key that opened a window closes it from inside it, but only a new press, not the repeat of a held one."""
    _, ui = site
    load(page, ui)
    post(ui, "desk_key", {"key": "f7", "target": "app:calc"})
    page.wait("true")
    settle(page, 300)
    page.eval("window.__rep = []; window.addEventListener('keydown', (e) => e.repeat && __rep.push(e.defaultPrevented))")
    page.key("F7")
    page.wait("document.querySelector('.win') && document.activeElement.closest('.win')", what="the calculator, with the focus")
    for _ in range(3):                                                                  # the key is held: the browser sends repeats of the keydown
        page.call("Input.dispatchKeyEvent", type="keyDown", key="F7", code="F7", windowsVirtualKeyCode=118, autoRepeat=True)
    page.wait("__rep.length === 3", what="the repeats to arrive")
    settle(page, 300)
    assert page.eval("document.querySelectorAll('.win').length") == 1 and focused_in(page, ".win")
    assert page.eval("__rep.every(Boolean)"), "the repeats are swallowed"


def test_a_reconnect_while_a_snapshot_is_pending_asks_again_and_a_snapshot_that_never_comes_times_out(site, page):
    """e5: the snapshot a reconnect asks for is not skipped because one is on its way (the answer it brings may be older than the reconnect), and a
    snapshot that is never answered ends by a timeout, so the next reconnect can ask."""
    _, ui = site
    load(page, ui)
    page.eval("""(() => {
      const real = window.fetch, short = AbortSignal.timeout.bind(AbortSignal);
      Object.assign(window, { __asked: 0, __hold: 0, __release: [], __short: false, __ms: 0 });
      AbortSignal.timeout = (ms) => { window.__ms = ms; return short(window.__short ? 80 : ms); };
      window.fetch = (u, o) => {
        if (u !== '/api/desk') return real(u, o);
        window.__asked += 1;
        if (!window.__hold) return real(u, o);
        window.__hold -= 1;
        return new Promise((ok, no) => {
          if (o.signal) o.signal.addEventListener('abort', () => no(new TypeError('aborted')));
          window.__release.push(() => real(u, o).then(ok, no));
        });
      };
    })()""")
    page.eval("window.__hold = 1; void desk.sync(); void desk.sync()")                  # the second is the reconnect's, while the first is pending
    page.wait("__release.length === 1", what="the first snapshot to be pending")
    page.eval("__release.shift()()")
    page.wait("__asked === 2", what="the snapshot to be asked for again")
    assert page.eval("__ms") > 0, "the snapshot has a time limit"
    page.eval("window.__short = true; window.__hold = 1; void desk.sync()")             # never answered: the limit ends it
    page.wait("__asked === 3 && __release.length === 1")
    page.wait("document.getElementById('st-note').textContent.includes('not reachable')", what="the timeout")
    page.eval("window.__hold = 0; void desk.sync()")
    page.wait("__asked === 4", what="a new snapshot to be asked for after the timeout")


def test_the_focus_goes_to_the_next_window_when_one_closes_and_app_keys_keep_working(site, page):
    w, ui = site
    load(page, ui)
    a = opened(page, w, "calc")
    opened(page, w, "sysmon")
    page.eval(f"document.querySelector('.win[data-win={a}]').focus()")
    page.key("w", code="KeyW", mods=("ctrl", "alt"))                                    # closes the focused one
    page.wait(f"!document.querySelector('.win[data-win={a}]')")
    page.wait("!!document.activeElement.closest('.win')", what="the focus in the window that is left")
    c = w.desk.open("calc")
    page.wait(f"document.querySelector('.win[data-win={c}]')")
    page.eval(f"document.querySelector('.win[data-win={c}]').focus()")
    page.type("42")
    shows(page, "42", c)


def test_a_window_the_person_clicks_or_focuses_is_the_one_used_last_and_a_resize_of_the_page_stamps_none(site, page):
    w, ui = site
    load(page, ui)
    a = opened(page, w, "calc")
    b = opened(page, w, "sysmon")
    assert w.desk.last_used() == "sysmon"
    r = rect(page, a)
    page.click(r["x"] + 6, r["y"] + 6)                                                  # the title bar of the first: no button, no event to the app
    wait_for(lambda: w.desk.last_used() == "calc", 5)           # the click on the window is told
    page.eval(f"document.querySelector('.win[data-win={b}]').focus()")                  # a focus alone, as the keys of the page give it
    wait_for(lambda: w.desk.last_used() == "sysmon", 5)         # and so is a focus
    page.eval("window.dispatchEvent(new Event('resize'))")                             # a resize of the page may reach every window: it stamps none
    settle(page)
    assert w.desk.last_used() == "sysmon"


PLACE = """(() => { const a = document.activeElement;
  if (!a || a === document.body) return false;
  if (a.id === 'line') return a.getClientRects().length > 0;
  const w = a.closest('.win'); return !!w && w.getClientRects().length > 0; })()"""


def in_place(page, step):
    """The focus is in a window that is on the page, or on the prompt: not on the body, a window that is hidden or gone, or something else."""
    assert page.eval(PLACE), f"{step}: the focus is on {page.eval('document.activeElement.outerHTML.slice(0, 90)')}"


@pytest.mark.parametrize("move", ["moveBefore", "append"])
def test_the_focus_is_in_a_window_or_on_the_prompt_after_every_way_a_window_loses_its_place(site, page, browser, move):
    """e1 of the second front-end review: minimize (button, chord, dock tile), pop out and in, dock and float, a switch of layout, a narrow page, the
    launcher and the menu closing over a window that went, and a window the server closes. `append`: a browser that cannot move a node keeps its focus."""
    w, ui = site
    w.ck.gate.policy = P.effective(P.replace(P.DEV, popouts=1))
    load(page, ui)
    if move == "append":
        page.eval("Element.prototype.moveBefore = undefined")
    def focus(wid):
        return page.eval(f"document.querySelector('.win[data-win={wid}]').focus()")
    def on_page(wid):
        return f"document.querySelector('.win[data-win={wid}]') && document.querySelector('.win[data-win={wid}]').getClientRects().length > 0"
    a, b = opened(page, w, "calc"), opened(page, w, "sysmon")
    focus(a)
    page.key("ArrowDown", mods=("ctrl", "alt"))                                         # Ctrl+Alt+Down minimizes it
    page.wait(f"!({on_page(a)})", what="the calculator to go")
    in_place(page, "minimize by the chord")
    page.click_on(f".win[data-win={b}] .wb.min")                                        # nothing left: the prompt
    page.wait(f"!({on_page(b)})")
    in_place(page, "minimize by the button, the last one")
    for wid in (a, b):                                                                  # the tiles bring them back
        page.click_on(f"#dock-tiles .tile[data-win={wid}]")
        page.wait(on_page(wid))
        in_place(page, "a window from its tile")
    page.click_on(f"#dock-tiles .tile[data-win={b}]")                                   # the tile of the window that has it: minimizes it
    page.wait(f"!({on_page(b)})")
    in_place(page, "minimize by the dock tile")
    page.click_on(f"#dock-tiles .tile[data-win={b}]")
    page.wait(on_page(b))
    page.eval("document.querySelector('#dock-tiles .tile').focus()")                    # the dock is drawn again with a tile in focus: it keeps it
    w.ui.put_app("c", counter(), "user")
    c = opened(page, w, "c")
    page.wait("document.querySelectorAll('#dock-tiles .tile').length === 3")
    assert page.eval("!!document.activeElement.closest('#dock-tiles')"), "a repaint of the dock keeps the focus on its tile"
    focus(c)
    before = browser.targets()
    page.click_on(f".win[data-win={c}] .wb.pop")
    pop = browser.attach(before)
    try:
        page.wait(f"!({on_page(c)})", what="the window to leave the page")
        in_place(page, "pop out")
    finally:
        browser.drop(pop)
    page.wait(on_page(c), what="the window to come back when its page closes")
    in_place(page, "pop in")
    focus(a)
    for panes, step in ((["calc"], "dock"), (None, "float")):
        w.ui.configure({"layout": {"panes": panes}}, "user")
        w.desk.sync()
        page.wait(f"!!document.querySelector('{'#panes' if panes else '#desk'} .win[data-win={a}]')", what=step)
        in_place(page, step)
    post(ui, "desk_layout", {"web": "desktop"})
    page.wait("document.body.classList.contains('desktop')", what="the desktop layout")
    in_place(page, "a switch to the desktop layout")
    focus("console")
    post(ui, "desk_layout", {"web": "split"})
    page.wait("!document.body.classList.contains('desktop')")
    in_place(page, "a switch to split with the Console focused")
    post(ui, "desk_layout", {"web": "desktop"})
    page.wait("document.body.classList.contains('desktop')")
    page.resize(600, 700)
    page.wait("document.getElementById('desk').classList.contains('narrow')", what="the narrow page")

    def bring(wid):                                                                     # only the window that has the focus is on a narrow page: its tile
        if not page.eval(f"document.querySelector('.win[data-win={wid}]').classList.contains('cur')"):
            page.click_on(f"#dock-tiles .tile[data-win={wid}]")
        page.wait(on_page(wid))
        focus(wid)
    bring("console")
    page.click_on(".win[data-win=console] .wb.min")                                     # the Console is minimized: Esc brings it back
    page.wait(f"!({on_page('console')})")
    in_place(page, "minimize on a narrow page")
    bring(a)
    page.key("Escape")
    in_place(page, "Esc on a narrow page, the Console minimized")
    assert page.eval("document.activeElement.id") == "line", "Esc gives the prompt back"
    bring(a)
    page.key("Escape")
    in_place(page, "Esc on a narrow page, the Console hidden behind a window")
    assert page.eval("document.activeElement.id") == "line", "Esc gives the prompt back"
    page.resize(1100, 700)
    page.wait("!document.getElementById('desk').classList.contains('narrow')")
    for target, step in ((a, "the launcher"), (b, "the menu")):                         # closing over a window that the server closes meanwhile
        focus(target)
        page.key(" ", code="Space", mods=("ctrl", "alt"))
        page.wait("!document.getElementById('launcher').hidden", what="the launcher")
        if step == "the menu":
            page.type("Look")
            page.key("Enter")
            page.wait("!document.getElementById('settings').hidden", what="the menu")
        w.desk.close(target)
        page.wait(f"!document.querySelector('.win[data-win={target}]')", what="the window to go")
        page.key("Escape")
        in_place(page, f"{step} closing")
    focus(c)
    w.desk.close(c)                                                                     # the server closes the window that has the focus
    page.wait(f"!document.querySelector('.win[data-win={c}]')")
    in_place(page, "a window the server closes")


def test_an_html_app_opens_no_connection_to_a_host_it_names(site, page):
    """The name of a host can carry data out, so a card reaches nobody: not by a preconnect, not by leaving for another address."""
    w, ui = site
    with socket.create_server(("127.0.0.1", 0)) as spy:
        load(page, ui)
        url = f"http://127.0.0.1:{spy.getsockname()[1]}"
        late = "<script>const l=document.createElement('link');l.rel='preconnect';l.href='URL';document.head.append(l)</script>"
        for leak in ("<link rel=preconnect href=URL>", late, "<script>location.href='URL/nav'</script>", "<a id=a href=URL/a>x</a><script>a.click()</script>"):
            w.ck._emit_ui({"title": "Mini", "blocks": [{"type": "html", "html": leak.replace("URL", url), "callbacks": {}}]})
        page.wait("document.querySelectorAll('.card iframe[src]').length === 4", what="the cards' frames")
        spy.settimeout(1.5)      # nothing says "it will not come": without the header the first one is there in 0.3 s
        with pytest.raises(TimeoutError):
            spy.accept()
    page.pump()
    assert len(page.errors) == 2 and all("frame-src 'self'" in e for e in page.errors)      # the two that tried to leave, as the console says it
    page.errors.clear()


def test_the_web_mark_of_a_window_follows_the_desktop_in_a_frame_an_open_and_a_snapshot(site, page):
    """e2: a window that is known already gets its trust from every message that carries one, and the mark goes both ways."""
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    marked = f"!document.querySelector('.win[data-win={wid}] .wtrust').hidden"
    inst = w.desk._wins[wid].inst
    page.wait(f"!({marked})")
    for trust in ("web", ""):                                                           # a frame (the same rev: only the mark is new)
        w.desk._send({"type": "frame", "win": wid, "frame": w.win(wid)["frame"], "title": "Calculator", "trust": trust})
        page.wait(marked if trust else f"!({marked})", what=f"the mark to be {trust or 'off'} after a frame")
    gen = req(ui, "GET", "/api/desk")[2]["gen"] + 100
    w.desk._send({"type": "open", "gen": gen, "win": {**w.win(wid), "trust": "web"}})
    page.wait(marked, what="the mark after an open")
    w.desk._send({"type": "open", "gen": gen + 1, "win": {**w.win(wid), "trust": ""}})
    page.wait(f"!({marked})")
    inst.retrust(Trust.WEB)                                                           # the page asks for a snapshot (a reconnect) and finds it so
    page.eval("void desk.sync()")
    page.wait(marked, what="the mark after a snapshot")


def test_the_title_bar_of_a_window_with_requests_out_says_so_to_the_eye_and_to_a_screen_reader(site, page):
    """#68: `busy` messages are applied by their `seq` (a late one says nothing), and a page that connects later is told by the snapshot."""
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    mark = f".win[data-win={wid}] .wbusy"
    shows = f"!document.querySelector('{mark}').hidden"
    page.wait(f"!({shows})")
    w.desk._send({"type": "busy", "seq": 50, "apps": {"calc": 2}})
    page.wait(shows, what="the mark")
    assert page.eval(f"document.querySelector('{mark}').getAttribute('role')") == "status"
    assert page.eval(f"document.querySelector('{mark} .wsr').textContent") == "Waiting for a brain: 2 requests out"
    w.desk._send({"type": "busy", "seq": 49, "apps": {}})      # older than what the page knows
    w.desk._send({"type": "busy", "seq": 51, "apps": {"calc": 1}})
    page.wait(f"document.querySelector('{mark} .wsr').textContent === 'Waiting for a brain: 1 request out'", what="the newer count")
    w.desk._send({"type": "busy", "seq": 52, "apps": {}})
    page.wait(f"!({shows})", what="the mark gone")
    w.ck.brain_service.active = lambda: {"calc": 3}      # a page that comes later is told by the snapshot, whatever it heard before
    w.desk._bseq = 60
    page.eval("void desk.sync()")
    page.wait(f"{shows} && document.querySelector('{mark} .wsr').textContent === 'Waiting for a brain: 3 requests out'", what="the snapshot's count")


def test_a_row_that_goes_while_it_has_the_focus_leaves_the_focus_in_its_window(site, page):
    w, ui = site
    rows = {"title": "Rows", "state": {"n": 3}, "on": {"pick": {"args": ["r"], "do": [{"set": {"n": "=n - 1"}}]}},
            "view": [{"type": "table", "columns": ["a"], "rows": "=slice([[1], [2], [3]], 0, n)", "on_row": {"on": "pick", "with": ["=row[0]"]}}]}
    w.ui.put_app("rows", rows, "user")
    load(page, ui)
    opened(page, w, "rows")
    page.click_on(".win tbody tr", 2, 2)                                                 # the last row has the focus when it is clicked away
    page.wait("document.querySelectorAll('.win tbody tr').length === 2")
    assert focused_in(page, ".win"), "the focus stays in the window"


def test_the_launcher_is_modal_and_a_repaint_does_not_drop_the_focus(site, page):
    w, ui = site
    load(page, ui)
    opened(page, w, "calc")
    w.desk.sync()                                                                       # the calculator was installed by opening it: the list shows its key
    page.wait("typeof desk !== 'undefined'")
    page.click_on("#apps-btn")
    page.wait("!document.getElementById('launcher').hidden")
    assert "Look" in page.eval("[...document.querySelectorAll('#llist .lt')].map((e) => e.textContent)")      # the settings are reached from here and from the dock
    for _ in range(9):                                                                  # more steps than the dialog has controls: Tab never leaves it
        page.key("Tab")
        assert focused_in(page, "#launcher")
    page.key("Tab", mods=("shift",))
    assert focused_in(page, "#launcher")
    page.eval("document.querySelector('#llist select').focus()")
    w.ui.configure({"keys": {"f8": "app:sysmon"}}, "user")                              # a config message repaints the list
    w.desk.sync()
    page.wait("document.querySelector('#llist select')")
    settle(page)
    assert focused_in(page, "#launcher") and page.eval("document.activeElement !== document.body")


def test_the_look_menu_keeps_its_selects_and_their_focus_over_polls_and_choices(site, page):
    w, ui = site
    load(page, ui)
    opened(page, w, "calc")
    page.click_on("#dock-look")
    page.wait("!document.getElementById('settings').hidden")
    page.eval("window.__sel = document.getElementById('set-1'); __sel.focus()")
    page.eval("refreshState()")
    page.key("ArrowDown")                                                               # density: a change event, a style on the server
    page.wait("document.body.dataset.density !== 'normal'", what="the new density")
    page.eval("refreshState()")
    settle(page)
    assert page.eval("document.activeElement === window.__sel && document.getElementById('set-1') === window.__sel")


# ---- messages and the order of things -------------------------------------------------------------------------------------------------------
def test_a_config_or_open_message_older_than_what_the_page_knows_is_ignored(site, page):
    w, ui = site
    load(page, ui)
    snap = req(ui, "GET", "/api/desk")[2]
    cfg = {"type": "config", "gen": int(snap.get("gen", 0)), "config": {**snap["config"], "layout": {**snap["config"]["layout"], "web": "desktop"}}, "apps": [], "pins": []}
    w.desk._send(cfg)                                                                   # not newer than the snapshot: ignored
    settle(page)
    assert page.eval("document.body.classList.contains('desktop')") is False
    post(ui, "desk_layout", {"web": "desktop"})
    page.wait("document.body.classList.contains('desktop')", what="the desktop layout")
    post(ui, "desk_layout", {"web": "split"})
    page.wait("!document.body.classList.contains('desktop')")
    old = next(m for m in w.got if m["type"] == "config" and m["config"]["layout"]["web"] == "desktop")
    w.desk._send(old)                                                                   # the same config again, late: older than the one applied
    settle(page)
    assert page.eval("document.body.classList.contains('desktop')") is False
    wid = opened(page, w, "calc")                                                       # a late `open` of a window that closed is a ghost, older or not
    opening = next(m for m in w.got if m["type"] == "open")
    w.desk.close(wid)
    page.wait(f"!document.querySelector('.win[data-win={wid}]')")
    w.desk._send(opening)
    w.desk._send({**opening, "gen": opening["gen"] + 100})
    settle(page)
    assert page.eval(f"!document.querySelector('.win[data-win={wid}]')")


def test_a_window_the_page_cannot_draw_is_reported_with_the_frame_it_failed_on(site, page):
    w, ui = site
    load(page, ui)
    wid = opened(page, w, "calc")
    seen, real = [], w.desk.fault
    w.desk.fault = lambda win, why, rev=None: (seen.append((win, rev)), real(win, why, rev))[1]
    bad = {"type": "chart", "id": 0, "kind": "line", "labels": ["a"], "series": [{"name": "s"}]}      # no values: the drawing throws
    w.desk._send({"type": "frame", "win": wid, "frame": {"title": "x", "blocks": [bad], "keys": [], "error": None, "rev": 999}})
    page.wait(f"!document.querySelector('.win[data-win={wid}]')", what="the window to be closed after the fault")
    assert seen == [(wid, 999)]
    page.pump(0.2)
    page.errors.clear()                                                                 # the chart without values is logged by the browser as it fails


# ---- pop-out ---------------------------------------------------------------------------------------------------------------------------------
def test_a_popout_page_shows_its_window_and_the_connection_and_goes_quietly_when_the_window_closes(site, page, browser):
    w, ui = site
    w.ck.gate.policy = P.effective(P.replace(P.DEV, popouts=1))
    load(page, ui)
    wid = opened(page, w, "calc")
    before = browser.targets()
    page.click_on(f".win[data-win={wid}] .wb.pop")
    pop = browser.attach(before)
    try:
        pop.wait("document.querySelector('.win') && document.querySelector('#st-conn').textContent === 'live'", what="the pop-out page")
        assert pop.eval("[...document.querySelectorAll('#status > *')].filter((e) => getComputedStyle(e).display !== 'none').map((e) => e.id)") == ["st-conn", "st-note"]
        pop.eval("window.close = () => { const g = document.getElementById('gone'); if (g) window.__said = g.textContent; }")     # it closes itself (and its opener closes it): look first
        w.desk.close(wid)
        pop.wait("document.body.classList.contains('gone') && window.__said === 'This window was closed.'")
        pop.pump(0.3)
        assert [e for e in pop.errors if e] == []
    finally:
        browser.drop(pop)


# ---- the page does not leak ----------------------------------------------------------------------------------------------------------------
def test_a_live_page_does_not_grow_its_dom_while_frames_come(site, page):
    """The page's nodes: what is in the document stays the same, and what frames made and dropped is garbage that a collection takes (not a leak)."""
    w, ui = site
    chart = {"type": "chart", "kind": "line", "labels": {"each": "=hist", "item": "=str(it)"}, "series": [{"name": "n", "values": "=hist"}]}
    w.ui.put_app("live", counter(view=[{"type": "display", "text": "=str(n)"}, {"type": "meters", "items": [{"label": "n", "value": 0.5}]}, chart,
                                      {"type": "table", "columns": ["n"], "rows": [["x"]]}]), "user")
    load(page, ui)
    opened(page, w, "live")
    ticks(w, page, 14)                                                                  # the chart has all its points: from here the shape is steady
    page.call("HeapProfiler.enable")

    def held():
        page.call("HeapProfiler.collectGarbage")
        return page.eval("document.getElementsByTagName('*').length"), page.call("Memory.getDOMCounters")["nodes"]
    elements, nodes = held()
    ticks(w, page, 60)
    again, nodes2 = held()
    assert again == elements and nodes2 <= nodes + 50, (elements, again, nodes, nodes2)


# ---- the prompt: a textarea (#41) ------------------------------------------------------------------------------------------------------------
@pytest.fixture
def sent(site, monkeypatch):
    """The lines the page submits. The cockpit is not asked, so a test sees only the page."""
    w, _ = site
    calls = []
    monkeypatch.setattr(w.ck, "submit", lambda line, attachments=(), ask=None: calls.append(line) or {"type": "done"})
    return calls


def prompt_js(expr):
    return "(() => { const l = document.getElementById('line'); return " + expr + "; })()"


def val(page):
    return page.eval(prompt_js("l.value"))


def caret(page):
    return page.eval(prompt_js("[l.selectionStart, l.selectionEnd]"))


def put(page, text, at=None, to=None):
    """Set the prompt's text and caret as if typed (an `input` event, so the page grows it), and focus it."""
    page.eval(f"(() => {{ const l = document.getElementById('line'); l.focus(); l.value = {json.dumps(text)}; "
              f"l.setSelectionRange({len(text) if at is None else at}, {len(text) if at is None else at if to is None else to}); l.dispatchEvent(new Event('input', {{bubbles: true}})); }})()")


def paste(page, text):
    page.eval(f"(() => {{ const l = document.getElementById('line'); l.focus(); const dt = new DataTransfer(); dt.setData('text/plain', {json.dumps(text)}); "
              "l.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); })()")


def newlines(page, n, mods=("shift",)):
    ids = [i for _ in range(n) for i in page.key("Enter", mods=mods, wait=False)]
    for i in ids:
        page.result(i)


def send_text(page, sent, text):
    """Type `text` as the page's user would and send it; returns when the page has taken it (its prompt is empty again)."""
    n = len(sent) + 1
    put(page, text)
    page.key("Enter")
    land(sent, n)
    page.wait(prompt_js("l.value === ''"), what="the prompt to empty after a send")


def land(sent, n=1):
    end = time.monotonic() + 5
    while len(sent) < n and time.monotonic() < end:
        time.sleep(0.01)
    assert len(sent) >= n, "nothing was submitted"


LOG = "\n".join(f"2024-01-01 worker-{i} request failed" for i in range(12))


def test_the_prompt_is_a_textarea_that_is_as_tall_as_an_input_was_grows_to_40_percent_of_the_window_and_shrinks_back(site, page):
    _, ui = site
    load(page, ui, height=700)
    assert page.eval(prompt_js("[l.tagName, l.rows, l.id]")) == ["TEXTAREA", 1, "line"]
    probe = page.eval("""(() => { const l = document.getElementById('line'), cs = getComputedStyle(l), p = document.createElement('input');
      for (const k of ['fontFamily', 'fontSize', 'lineHeight', 'paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth', 'boxSizing']) p.style[k] = cs[k];
      p.style.borderStyle = 'solid'; l.parentNode.append(p); const h = p.getBoundingClientRect().height; p.remove(); return h; })()""")
    one = page.rect("#line")["h"]
    assert one == pytest.approx(probe, abs=1.5), "as tall as the input it replaces"
    page.click_on("#line")
    page.type("a")
    newlines(page, 4)
    page.wait(prompt_js(f"l.getBoundingClientRect().height > {one + 40}"), what="the prompt to grow with its lines")
    newlines(page, 40)
    page.wait(prompt_js("l.scrollHeight > l.clientHeight + 5"), what="the prompt to stop at its cap and scroll")
    assert page.rect("#line")["h"] == pytest.approx(700 * 0.4, abs=2)
    assert page.eval("document.getElementById('prompt').getBoundingClientRect().bottom") <= 700
    for _ in range(44):
        page.key("Backspace", wait=False)
    page.wait(prompt_js("l.value === 'a'"), what="the lines to go")
    page.wait(prompt_js(f"Math.abs(l.getBoundingClientRect().height - {one}) < 1.5"), what="the prompt to shrink back to one row")


def test_enter_sends_and_shift_enter_alt_enter_and_ctrl_j_insert_a_newline_at_the_caret(site, page, sent):
    _, ui = site
    load(page, ui)
    page.click_on("#line")
    page.type("one")
    page.key("Enter", mods=("shift",))
    page.type("two")
    page.key("Enter", mods=("alt",))
    page.type("three")
    page.key("j", mods=("ctrl",))
    page.type("four")
    assert val(page) == "one\ntwo\nthree\nfour" and sent == []
    put(page, "ab", at=1)
    page.key("Enter", mods=("shift",))
    assert val(page) == "a\nb" and caret(page) == [2, 2]
    put(page, "abcd", at=1, to=3)
    page.key("j", mods=("ctrl",))
    assert val(page) == "a\nd", "a newline replaces the selection"
    send_text(page, sent, "one\ntwo")
    assert sent == ["one\ntwo"]
    put(page, "ls")
    page.key("Enter", mods=("ctrl",))
    land(sent, 2)
    assert sent[1] == "ls"


def test_enter_that_ends_an_ime_composition_does_not_send(site, page, sent):
    _, ui = site
    load(page, ui)
    put(page, "kanji")
    free = page.eval("""(() => { const l = document.getElementById('line'); return [
      l.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true})),
      l.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, bubbles: true, cancelable: true}))]; })()""")
    settle(page, 150)
    assert free == [True, True] and sent == [] and val(page) == "kanji"


def test_up_and_down_walk_the_history_from_the_first_and_last_row_and_move_the_caret_elsewhere(site, page, sent):
    _, ui = site
    load(page, ui)
    for text in ("ls", "first\nsecond\nthird", "echo last"):
        send_text(page, sent, text)
    page.key("ArrowUp")
    assert val(page) == "echo last" and caret(page) == [9, 9]
    page.key("ArrowUp")
    assert val(page) == "first\nsecond\nthird" and caret(page) == [5, 5], "reached with Up: the caret ends the first line"
    page.key("ArrowDown")
    assert val(page) == "first\nsecond\nthird" and caret(page)[0] > 5, "on a middle row Down moves the caret"
    page.key("ArrowUp")
    assert caret(page) == [5, 5]
    page.key("ArrowUp")
    assert val(page) == "ls" and caret(page) == [2, 2]
    page.key("ArrowDown")
    assert val(page) == "first\nsecond\nthird" and caret(page) == [18, 18], "reached with Down: the caret ends the text"
    page.key("ArrowUp")
    assert val(page) == "first\nsecond\nthird" and caret(page)[0] < 18, "on the last row Up moves the caret up"
    page.key("ArrowDown")
    page.key("ArrowDown")
    assert val(page) == "echo last"
    page.key("ArrowDown")
    assert val(page) == "", "back to the draft"


def test_a_selection_keeps_up_and_down_for_the_caret(site, page, sent):
    _, ui = site
    load(page, ui)
    send_text(page, sent, "older")
    put(page, "typing", at=0, to=3)
    page.key("ArrowUp")
    assert val(page) == "typing" and caret(page) == [0, 0]


def test_a_wrapped_line_is_walked_by_rows_so_holding_up_goes_on_through_the_history(site, page, sent):
    _, ui = site
    load(page, ui, width=700)
    long = "word " * 60
    for text in ("short", long.strip(), "last one"):
        send_text(page, sent, text)
    page.key("ArrowUp")
    page.key("ArrowUp")
    assert val(page) == long.strip() and 0 < caret(page)[0] < len(long) - 100, "the caret ends the first row of the recalled line"
    page.key("ArrowUp")
    assert val(page) == "short"
    page.key("ArrowDown")
    assert val(page) == long.strip() and caret(page) == [len(long.strip())] * 2
    page.key("ArrowUp")
    assert val(page) == long.strip() and caret(page)[0] < len(long.strip()), "inside a wrapped line Up is the caret's"


def test_a_big_paste_is_a_token_that_goes_out_in_full_and_a_small_one_keeps_its_lines(site, page, sent):
    _, ui = site
    load(page, ui)
    paste(page, "a\r\nb\rc")
    assert val(page) == "a\nb\nc" and "Pasted" not in val(page)
    page.eval(prompt_js("document.execCommand('undo')"))
    assert val(page) == "", "Ctrl+Z takes a paste back"
    paste(page, "a\r\nb\rc")
    put(page, "")
    put(page, "see ")
    paste(page, LOG)
    assert val(page) == "see [Pasted text #1 +11 lines]"
    page.type(" ok")
    page.key("Enter")
    land(sent)
    page.wait(prompt_js("l.value === ''"), what="the prompt to empty")
    assert sent[0] == f"see {LOG} ok"
    paste(page, "x" * 2500)
    assert val(page) == "[Pasted text #2 2500 characters]", "a long single line is a token too, numbers are not used twice"
    put(page, "")
    paste(page, "x\n" * 7 + "y")
    assert val(page) == "x\n" * 7 + "y", "8 lines is not big"
    paste(page, "z\n")
    assert val(page).endswith("yz\n")


def token_in(page, before, after):
    """The prompt holds `before`, a token for LOG and `after`; the token's text and where it starts."""
    put(page, "")
    put(page, before)
    paste(page, LOG)
    token = re.search(r"\[Pasted text #\d+ \+11 lines\]", val(page))[0]
    put(page, val(page) + after, at=len(before))
    return token, len(before)


@pytest.mark.parametrize(("key", "where"), [("Backspace", "end"), ("Backspace", "inside"), ("Delete", "start"), ("Delete", "inside")])
def test_a_token_is_removed_whole_by_backspace_or_delete_beside_it_or_in_it(site, page, key, where):
    _, ui = site
    load(page, ui)
    token, start = token_in(page, "a", "b")
    at = {"start": start, "inside": start + 5, "end": start + len(token)}[where]
    put(page, val(page), at=at)
    page.key(key)
    assert val(page) == "ab" and caret(page) == [1, 1]
    page.eval(prompt_js("document.execCommand('undo')"))
    assert token in val(page), "Ctrl+Z brings it back"


def test_a_selection_that_touches_a_token_takes_the_whole_token(site, page):
    _, ui = site
    load(page, ui)
    _, start = token_in(page, "a", "b")
    put(page, val(page), at=start - 1, to=start + 4)
    page.key("Backspace")
    assert val(page) == "b"


def test_a_paste_that_was_taken_out_is_not_sent_and_the_rest_is(site, page, sent):
    _, ui = site
    load(page, ui)
    paste(page, LOG)
    put(page, "hello " + val(page))
    paste(page, "remember that x")
    put(page, val(page) + " now")
    page.key("Enter")
    land(sent)
    assert sent[0] == f"hello {LOG}remember that x now"
    put(page, "")
    paste(page, LOG)
    page.key("Backspace")
    put(page, "hello")
    page.key("Enter")
    land(sent, 2)
    assert sent[1] == "hello"


def test_what_is_typed_while_a_send_is_on_its_way_stays_in_the_prompt(site, page, monkeypatch):
    w, ui = site
    calls, go = [], threading.Event()
    monkeypatch.setattr(w.ck, "submit", lambda line, attachments=(), ask=None: calls.append(line) or go.wait(5) and {"type": "done"})
    load(page, ui)
    for n, (then, left) in enumerate((("first and more", " and more"), ("other", "other"), ("first", "")), 1):      # typed on, typed anew, nothing
        go.clear()
        put(page, "first")
        page.key("Enter")
        land(calls, n)                                               # the server has it and has not answered
        put(page, then)
        go.set()
        settle(page, 200)
        assert val(page) == left, then
    assert calls == ["first"] * 3


def test_an_edited_paste_goes_out_as_edited_and_an_undo_brings_a_paste_back_with_its_text(site, page, sent):
    _, ui = site
    load(page, ui)
    paste(page, "remove htop\nremember x")
    page.key("Backspace")
    page.key("Enter")
    land(sent)
    assert sent[0] == "remove htop\nremember "
    page.wait(prompt_js("l.value === ''"), what="the prompt to empty after a send")
    paste(page, LOG)
    page.eval(prompt_js("(l.select(), document.execCommand('delete'), l.value)"))
    assert val(page) == ""
    page.eval("document.execCommand('undo')")
    assert val(page).startswith("[Pasted text #")
    page.key("Enter")
    land(sent, 2)
    assert sent[1] == LOG


def test_what_reads_like_a_token_is_never_taken_for_one_and_a_token_put_back_stands_for_its_text(site, page, sent):
    w, ui = site
    w.ck._history = ["x [Pasted text #9007199254740993 +1 line]", "y [Pasted text #999999999 +1 line]"]
    load(page, ui)
    page.wait("hist.length === 2", what="the history")
    paste(page, LOG)
    token = val(page)
    assert token == "[Pasted text #1 +11 lines]"
    put(page, "")
    paste(page, token)                                        # cut and put back: it stands for the log again
    page.key("Enter")
    land(sent)
    assert sent[0] == LOG
    page.wait(prompt_js("l.value === ''"), what="the prompt to empty after a send")
    words = f"a transcript said {token} there"
    paste(page, words)
    page.key("Enter")
    land(sent, 2)
    assert sent[1] == words
    page.wait(prompt_js("l.value === ''"), what="the prompt to empty after a send")
    page.key("ArrowUp")
    page.key("Enter")
    land(sent, 3)
    assert sent[2] == words
    page.wait(prompt_js("l.value === ''"), what="the prompt to empty after a send")
    paste(page, "a\u2028b")
    assert val(page) == "a\nb"


def test_a_text_with_a_token_cut_here_and_put_back_keeps_what_it_stands_for(site, page, sent):
    _, ui = site
    load(page, ui)
    paste(page, LOG)
    page.type(" why")
    text = val(page)
    page.eval(prompt_js("(l.select(), l.dispatchEvent(new ClipboardEvent('cut', {bubbles: true})), document.execCommand('delete'))"))
    assert val(page) == ""
    paste(page, text)
    assert val(page) == text
    page.key("Enter")
    land(sent)
    assert sent[0] == LOG + " why"


def test_a_token_inside_a_pasted_text_stays_what_it_is_when_the_line_goes_out(site, page, sent):
    _, ui = site
    load(page, ui)
    paste(page, LOG)                                                                    # token 1
    first = val(page)
    paste(page, "look at [Pasted text #1 +11 lines] there\n" + LOG)
    page.key("Enter")
    land(sent)
    assert sent[0] == LOG + "look at [Pasted text #1 +11 lines] there\n" + LOG, "one pass: nothing of a pasted text is read as a token"
    assert first == "[Pasted text #1 +11 lines]"


def test_ctrl_r_finds_a_multi_line_entry_and_shows_it_whole_and_esc_gives_the_draft_back(site, page, sent):
    _, ui = site
    load(page, ui)
    send_text(page, sent, "echo one")
    send_text(page, sent, "first\nneedle in line two\nthird")
    send_text(page, sent, "echo two")
    put(page, "draft")
    page.key("r", mods=("ctrl",))
    page.type("needle")
    assert val(page) == "first\nneedle in line two\nthird"
    assert "needle" in page.eval("document.getElementById('hints').textContent")
    page.key("Escape")
    assert val(page) == "draft" and page.eval("document.getElementById('hints').textContent") == ""
    page.key("r", mods=("ctrl",))
    page.type("needle")
    page.key("Enter")
    assert val(page) == "first\nneedle in line two\nthird" and len(sent) == 3, "Enter keeps the match on the line and does not send it"
    page.key("Enter")
    land(sent, 4)
    assert sent[3] == "first\nneedle in line two\nthird"


def test_tab_completes_the_word_before_the_caret_on_its_line_and_as_it_did_on_one_line(site, page):
    w, ui = site
    prefix = next(c[:3] for c in sorted(w.rt.commands()) if len(c) > 3 and len(w.ck.complete(c[:3])) == 1)
    full = w.ck.complete(prefix)[0] + " "
    load(page, ui)
    put(page, prefix)
    page.key("Tab")
    page.wait(prompt_js(f"l.value === {json.dumps(full)}"), what="the one-line prompt to complete as before")
    assert caret(page) == [len(full), len(full)]
    put(page, f"first line\n{prefix}\nlast line", at=len("first line\n") + 3)
    page.key("Tab")
    page.wait(prompt_js(f"l.value === {json.dumps('first line' + chr(10) + full + chr(10) + 'last line')}"), what="the word on the caret's line to complete")
    assert caret(page)[0] == len("first line\n") + len(full)


def test_ctrl_c_clears_a_multi_line_prompt_and_keeps_a_selection_for_copying(site, page):
    _, ui = site
    load(page, ui)
    put(page, "a\nb\nc")
    page.key("c", mods=("ctrl",))
    assert val(page) == "" and page.rect("#line")["h"] < 60
    put(page, "keep this", at=0, to=4)
    page.key("c", mods=("ctrl",))
    assert val(page) == "keep this", "a selection: Ctrl+C is the browser's copy"


def test_a_long_input_is_folded_in_the_transcript_and_a_short_multi_line_one_shows_its_lines(site, page):
    w, ui = site
    load(page, ui)
    w.ck._emit("input", Trust.KEYBOARD, text="two\nlines", attachments=[])
    w.ck._emit("input", Trust.KEYBOARD, text=LOG, attachments=[])
    page.wait("document.querySelectorAll('.item.in').length === 2")
    short, long = page.eval("[...document.querySelectorAll('.item.in')].map((e) => ({text: e.innerText, open: !!e.querySelector('details'), h: e.getBoundingClientRect().height}))")
    assert short["text"].replace("\n", "|") == "two|lines" and not short["open"]
    assert long["open"] and long["text"].startswith("2024-01-01 worker-0 request failed\n2024-01-01 worker-1") and "+9 lines" in long["text"]
    assert "worker-11" not in long["text"], "the rest is one click away"
    page.click_on(".item.in summary")
    page.wait("document.querySelector('.item.in details').open")
    assert "worker-11" in page.eval("document.querySelectorAll('.item.in')[1].innerText")
    w.ck._emit("input", Trust.KEYBOARD, text="x" * 5000, attachments=[])
    page.wait("document.querySelectorAll('.item.in').length === 3")
    assert "+4700 characters" in page.eval("document.querySelectorAll('.item.in')[2].innerText")


# ---- tables: one click, two clicks, Enter and Space, the selected row ------------------------------------------------------------------------
def test_the_tables_of_a_window_run_on_the_clicks_their_keys_and_their_highlight_tell(site, page):
    w, ui = site
    w.ui.put_app("tables", tables_app(), "user")
    load(page, ui)
    wid = opened(page, w, "tables")
    def log():
        return w.desk._wins[wid].inst.state["log"]
    def row(t, i):
        return f".win[data-win={wid}] .tablewrap:nth-of-type({t}) tbody tr"
    def click(t, i, n=1):
        return page.click_on(row(t, i), i, n)

    def got(n, what):
        end = time.monotonic() + 5
        while len(log()) < n and time.monotonic() < end:
            time.sleep(0.02)
        settle(page, 120)           # (a later event would show)
        assert len(log()) == n, (what, log())
    page.wait("document.querySelectorAll('.win tbody tr').length === 8", what="the rows")
    assert page.eval("[...document.querySelectorAll('.win tbody tr')].map((r) => r.classList.contains('sel') + ':' + (r.getAttribute('aria-current') || ''))") == \
        ["true:true", "false:", "false:", "false:", "false:", "false:", "false:", "false:"]           # the app's selected row, and only it
    click(1, 1)                                                           # one click: select y, and the rows turn: y is first, and selected
    got(1, "the select")
    assert log() == [["sel", "y", "Y"]]
    page.wait(f"document.querySelector({row(1, 0)!r}).classList.contains('sel') && document.querySelector({row(1, 0)!r}).textContent === 'Y'", what="the new highlight")
    assert page.eval("document.querySelectorAll('.win tr.sel').length") == 1
    r = page.rect(row(1, 1), 1)                                           # a double-click on x (second row): the first click selects x, which turns the rows ...
    page.click(r["cx"], r["cy"])
    got(2, "the first click")
    page.wait(f"document.querySelector({row(1, 0)!r}).textContent === 'X'", what="the rows turned")
    for kind in ("mousePressed", "mouseReleased"):                        # ... the second opens the row first pointed at: x, not y, which is there now
        page.call("Input.dispatchMouseEvent", type=kind, x=r["cx"], y=r["cy"], button="left", clickCount=2)
    got(3, "the double-click")
    assert log()[1:] == [["sel", "x", "X"], ["open", "x", "X"]]
    click(1, 0, 3)                                                        # a third click of a chain does nothing more
    got(5, "the first two clicks of three")
    assert [e[0] for e in log()[3:]] == ["sel", "open"]
    page.eval(f"document.querySelector({row(1, 0)!r}).focus()")
    page.key("Enter")
    got(6, "enter")
    page.key(" ")
    got(7, "space")
    assert [e[0] for e in log()[5:]] == ["open", "sel"] and log()[5][1] == log()[6][1]
    n = len(log())
    click(2, 1)                                                           # activate click: one click runs it, the second of two does not
    got(n + 1, "activate click")
    click(2, 1, 2)
    got(n + 2, "the second click of a click table")
    r = page.rect(row(2, 0), 0)                                           # the second click of a pair whose first was on something else is nobody's
    for kind in ("mousePressed", "mouseReleased"):
        page.call("Input.dispatchMouseEvent", type=kind, x=r["cx"], y=r["cy"], button="left", clickCount=2)
    got(n + 2, "a second click with no first")
    click(3, 0)                                                           # activate double: one click does nothing, two run it
    settle(page, 200)
    assert len(log()) == n + 2
    click(3, 0, 2)
    got(n + 3, "activate double")
    assert log()[n:] == [["b", "y", "Y"], ["b", "y", "Y"], ["c", "x", "X"]]
    click(4, 1)                                                           # on_row alone is the same as activate double
    settle(page, 200)
    assert len(log()) == n + 3
    click(4, 1, 2)
    got(n + 4, "on_row alone")
    assert log()[-1] == ["d", "y", "Y"] and page.eval("document.querySelectorAll('.win tr.sel').length") == 1
    assert page.eval(f"[document.querySelector({row(1, 0)!r}).title, document.querySelector({row(2, 0)!r}).title, document.querySelector({row(3, 0)!r}).title, "
                     f"document.querySelector({row(4, 0)!r}).title]") == ["Click to select, double-click or press Enter to open", "Click or press Enter to run",
                                                                           "Double-click or press Enter to run", "Double-click or press Enter to run"]


# ---- trees, and the one tab stop of live table rows ---------------------------------------------------------------------------------------------
def tree_rows(page, wid):
    """[(label, level, expanded, selected, tabindex)] of the rows of the tree of a window."""
    return page.eval(f"[...document.querySelectorAll('.win[data-win={wid}] .tree .tn')].map((r) => [r.textContent, +r.getAttribute('aria-level'), r.getAttribute('aria-expanded'), "
                     "r.getAttribute('aria-selected'), r.tabIndex])")


def on_row(page):
    """The text of the row that has the focus, '' when it is not a row of a tree."""
    return page.eval("(() => { const a = document.activeElement; return a && a.classList.contains('tn') ? a.textContent : ''; })()")


def tree_site(site, page, width=1100, height=700, **kw):
    w, ui = site
    w.ui.put_app("trees", {**trees_app(), **kw}, "user")
    load(page, ui, width, height)
    wid = opened(page, w, "trees")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .tree .tn').length > 3", what="the rows")
    return w, wid, lambda: w.desk._wins[wid].inst.state["log"]


def test_a_tree_in_a_narrow_left_pane_is_a_tree_with_levels_open_state_selection_icons_and_one_tab_stop(site, page):
    _w, wid, _log = tree_site(site, page)
    rows = tree_rows(page, wid)
    assert rows[:6] == [["src", 1, "true", "false", -1], ["app", 2, "true", "false", -1], ["main", 3, None, "true", 0], ["util", 3, None, "false", -1], ["lib", 2, None, "false", -1],
                        ["f0", 2, None, "false", -1]], rows[:6]              # the selected row has the tab stop, and no leaf has aria-expanded
    assert sum(r[4] == 0 for r in rows) == 1 and rows[-1][0] == "docs" and rows[-1][2] == "false"      # (readme is under the shut docs: not in the page)
    assert page.eval(f"document.querySelector('.win[data-win={wid}] .tree').getAttribute('role')") == "tree"
    assert page.eval(f"[...document.querySelectorAll('.win[data-win={wid}] .tn')].slice(0, 5).map((r) => r.querySelectorAll('svg.ti').length)") == [1, 1, 1, 1, 0]      # lib has an unknown icon: none
    assert page.eval(f"document.querySelectorAll('.win[data-win={wid}] .tn.sel').length") == 1
    box = page.rect(f".win[data-win={wid}] .tree")
    win = page.rect(f".win[data-win={wid}] .wbody")
    assert box["w"] < win["w"] / 2 and box["x"] <= win["x"] + 20
    ind = page.eval(f"[...document.querySelectorAll('.win[data-win={wid}] .tn')].slice(0, 3).map((r) => r.getBoundingClientRect().x + parseFloat(getComputedStyle(r).paddingLeft))")
    assert ind[0] < ind[1] < ind[2]                                          # the indent grows with the depth
    label_x = page.eval(f"Object.fromEntries([...document.querySelectorAll('.win[data-win={wid}] .tn')].map((r) => [r.textContent, r.querySelector('.tl').getBoundingClientRect().x]))")
    assert label_x["app"] == label_x["lib"] == label_x["f0"] and label_x["src"] < label_x["app"] < label_x["main"]      # an item with no icon keeps the place of one, as another has an icon


def test_a_click_on_the_arrow_toggles_one_on_the_rest_of_the_row_acts_and_what_the_app_closes_leaves_the_page(site, page):
    _w, wid, log = tree_site(site, page)
    def row(label):
        return f".win[data-win={wid}] .tn:nth-child({[r[0] for r in tree_rows(page, wid)].index(label) + 1})"
    r = page.rect(row("app") + " .tw")
    page.click(r["cx"], r["cy"])                                             # the arrow of app
    end = time.monotonic() + 5
    while len(log()) < 1 and time.monotonic() < end:
        time.sleep(0.02)
    assert log() == [["flip", "app"]]
    page.wait(f"[...document.querySelectorAll('.win[data-win={wid}] .tn')].every((r) => r.textContent !== 'main')", what="main gone from the page")
    assert [r[0] for r in tree_rows(page, wid)][:4] == ["src", "app", "lib", "f0"] and tree_rows(page, wid)[1][2] == "false"
    r = page.rect(row("lib") + " .tl")
    page.click(r["cx"], r["cy"])                                             # the name of a leaf
    end = time.monotonic() + 5
    while len(log()) < 2 and time.monotonic() < end:
        time.sleep(0.02)
    assert log()[1] == ["pick", "lib", "lib"]
    page.wait(f"document.querySelector('.win[data-win={wid}] .tn.sel')?.textContent === 'lib'", what="lib selected")
    r = page.rect(row("lib") + " .tw")
    page.click(r["cx"], r["cy"])                                             # the (empty) arrow place of a leaf: the row, so a pick
    end = time.monotonic() + 5
    while len(log()) < 3 and time.monotonic() < end:
        time.sleep(0.02)
    assert [e[0] for e in log()] == ["flip", "pick", "pick"]
    assert page.eval(f"document.querySelector('.win[data-win={wid}] .tree').contains(document.activeElement)")       # a click focuses the row it is on: that is the tab stop now
    assert page.eval("document.activeElement.textContent") == "lib" and [r[4] for r in tree_rows(page, wid) if r[0] == "lib"] == [0]


def test_the_keys_of_a_tree_in_the_page_are_those_of_the_wai_aria_pattern_and_moving_asks_nothing(site, page):
    _w, wid, log = tree_site(site, page)
    page.eval(f"document.querySelector('.win[data-win={wid}] .tn.sel').focus()")      # (what Tab does: the one tab stop is on the selected row)
    assert on_row(page) == "main"
    for key, want in (("ArrowUp", "app"), ("ArrowDown", "main"), ("Home", "src"), ("End", "docs"), ("ArrowUp", "f11"), ("Home", "src")):
        page.key(key)
        assert on_row(page) == want, (key, on_row(page))
    assert log() == [] and [r[4] for r in tree_rows(page, wid)].count(0) == 1 and page.eval("document.activeElement.tabIndex") == 0      # the stop goes with the focus
    page.key("ArrowRight")                                                    # src is open: its first child
    assert on_row(page) == "app"
    page.key("ArrowRight")
    assert on_row(page) == "main"
    page.key("ArrowRight")                                                    # a leaf: nothing
    assert on_row(page) == "main" and log() == []
    page.key("ArrowLeft")                                                     # a leaf goes to its parent
    assert on_row(page) == "app"
    def wait_log(n):
        end = time.monotonic() + 5
        while len(log()) < n and time.monotonic() < end:
            time.sleep(0.02)
        settle(page, 100)
        assert len(log()) == n, log()
    page.key("ArrowLeft")                                                     # an open parent shuts: the app is asked
    wait_log(1)
    assert log() == [["flip", "app"]]
    page.key("ArrowLeft")                                                     # a shut parent goes to its parent
    assert on_row(page) == "src"
    page.key("ArrowLeft")
    wait_log(2)
    page.key("ArrowLeft")                                                     # a shut root: nothing
    settle(page, 100)
    assert on_row(page) == "src" and len(log()) == 2
    page.key("ArrowRight")                                                    # a shut parent opens, the cursor stays
    wait_log(3)
    assert [e[1] for e in log()] == ["app", "src", "src"] and on_row(page) == "src"
    page.key("ArrowDown")
    page.key("Enter")                                                         # an item with an on_click: Enter picks (not toggles)
    wait_log(4)
    page.key(" ")
    wait_log(5)
    assert log()[3:] == [["pick", "app", "app"]] * 2 and page.eval("window.scrollY") == 0           # (Space did not scroll the page)
    page.key("Tab")                                                           # one tab stop: Tab leaves the tree
    assert not page.eval(f"document.querySelector('.win[data-win={wid}] .tree').contains(document.activeElement)")


def test_enter_and_a_click_toggle_a_parent_in_a_tree_with_no_on_click(site, page):
    d = trees_app()
    del d["view"][1]["on_click"]
    _w, wid, log = tree_site(site, page, view=d["view"])
    assert [r[3] for r in tree_rows(page, wid)][:2] == [None, None]           # nothing to select: no aria-selected
    page.eval(f"document.querySelectorAll('.win[data-win={wid}] .tn')[2].focus()")
    page.key("Enter")
    page.key(" ")
    settle(page, 200)
    assert log() == []                                                        # a leaf with no on_click: nothing
    page.eval(f"document.querySelectorAll('.win[data-win={wid}] .tn')[1].focus()")
    page.key("Enter")
    end = time.monotonic() + 5
    while len(log()) < 1 and time.monotonic() < end:
        time.sleep(0.02)
    assert log() == [["flip", "app"]]


def test_a_live_update_keeps_a_trees_focus_cursor_scroll_and_rows(site, page):
    w, wid, _log = tree_site(site, page, 1100, 420)
    tree = f".win[data-win={wid}] .tree"
    page.eval(f"document.querySelector('{tree}').scrollTop = 80")
    page.eval(f"[...document.querySelectorAll('{tree} .tn')].find((r) => r.textContent === 'f3').focus()")
    def where():      # the place of the focused row in the box of the tree (the browser keeps what is in sight where it is when a row comes in above it)
        return page.eval(f"document.activeElement.getBoundingClientRect().top - document.querySelector('{tree}').getBoundingClientRect().top")
    top, at = page.eval(f"document.querySelector('{tree}').scrollTop"), where()
    assert top > 0 and on_row(page) == "f3" and 0 <= at < 300
    page.eval(f"window.__kept = [...document.querySelectorAll('{tree} .tn')].find((r) => r.textContent === 'f3')")
    def event(**kw):
        w.desk.event(wid, w.win(wid)["frame"]["rev"], **kw)
    event(key="u")                                                            # a new first item: every row moves down; focus, the stop and the scroll stay on f3
    page.wait(f"document.querySelector('{tree} .tn').textContent === 'new'", what="the new item")
    assert on_row(page) == "f3" and page.eval("document.activeElement === window.__kept") and abs(where() - at) < 1 and page.eval(f"document.querySelector('{tree}').scrollTop") >= top
    assert [r[4] for r in tree_rows(page, wid)].count(0) == 1 and page.eval("document.activeElement.tabIndex") == 0
    event(key="t")                                                            # a frame that changes something else
    page.wait(f"document.querySelector('.win[data-win={wid}] .textblock').textContent.startsWith('1 ')", what="the text")
    assert page.eval("document.activeElement === window.__kept") and abs(where() - at) < 1
    event(key="x")                                                            # src shut, docs open: f3 (under src) leaves the page. The focus goes to the nearest row above that stays: src
    page.wait(f"[...document.querySelectorAll('{tree} .tn')].every((r) => r.textContent !== 'f3')", what="f3 gone")
    assert on_row(page) == "src" and [r[4] for r in tree_rows(page, wid)].count(0) == 1 and page.eval("document.activeElement.tabIndex") == 0
    page.eval("document.activeElement.blur()")
    event(key="s")                                                            # the app selects another: the highlight moves, nobody's focus is taken
    page.wait(f"document.querySelector('{tree} .tn.sel') === null", what="util is out of sight: nothing is selected")
    assert page.eval("document.activeElement === document.body || !document.activeElement.classList.contains('tn')")


def test_a_tree_that_empties_while_it_has_the_focus_gets_it_back_when_it_fills_unless_the_focus_went_elsewhere(site, page):
    w, ui = site
    nodes = [{"id": n, "label": n.upper()} for n in ("a", "b", "c")]
    w.ui.put_app("fills", {"title": "Fills", "state": {"nodes": nodes, "fresh": nodes}, "on": {"empty": {"do": [{"set": {"nodes": []}}]}, "fill": {"do": [{"set": {"nodes": "=fresh"}}]}},
                           "keys": {"e": ["empty"], "f": ["fill"]}, "view": [{"type": "tree", "items": "=nodes", "on_click": {"on": "fill"}}, {"type": "text", "text": "x"}]}, "user")
    load(page, ui, 1100, 500)
    wid = opened(page, w, "fills")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .tn').length === 3", what="the rows")
    def event(**kw):
        w.desk.event(wid, w.win(wid)["frame"]["rev"], **kw)
    rows = f"document.querySelectorAll('.win[data-win={wid}] .tn')"
    for elsewhere in (False, True):
        page.eval(f"{rows}[1].focus()")
        assert on_row(page) == "B"
        event(key="e")
        page.wait(f"{rows}.length === 0", what="an empty tree")
        if elsewhere:
            page.eval("document.body.appendChild(Object.assign(document.createElement('button'), {id: 'away'})); document.getElementById('away').focus()")
        event(key="f")
        page.wait(f"{rows}.length === 3", what="the rows are back")
        assert on_row(page) == ("" if elsewhere else "A"), elsewhere            # the focus is back on the first row, or stays where the person put it


def test_the_rows_of_a_table_that_runs_something_are_one_tab_stop_with_the_arrow_keys_between_them_and_a_live_update_keeps_it(site, page):
    w, ui = site
    w.ui.put_app("tables", tables_app(), "user")
    load(page, ui)
    wid = opened(page, w, "tables")
    page.wait("document.querySelectorAll('.win tbody tr').length === 8", what="the rows")
    stops = f"[...document.querySelectorAll('.win[data-win={wid}] tbody tr')].map((r) => r.tabIndex)"
    assert page.eval(stops) == [0, -1] * 4                                    # one stop for each table: the selected row of the first, else the first row
    first = f".win[data-win={wid}] .tablewrap:nth-of-type(1) tbody tr"
    page.eval(f"document.querySelectorAll({first!r})[0].focus()")
    page.key("ArrowDown")
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]") and page.eval(f"document.querySelectorAll({first!r})[1].tabIndex") == 0
    assert page.eval(f"document.querySelectorAll({first!r})[0].tabIndex") == -1
    page.key("ArrowDown")                                                     # the last row: nowhere to go
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]")
    page.key("Home")
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[0]")
    page.key("End")
    assert page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]")
    page.key("Tab")                                                           # one tab stop: Tab goes on to the next table, not to the next row
    assert page.eval(f"document.activeElement.closest('.tablewrap') === document.querySelectorAll('.win[data-win={wid}] .tablewrap')[1]")
    page.key("Enter")                                                         # (the row keys that were there stay: Enter runs)
    end = time.monotonic() + 5
    while not w.desk._wins[wid].inst.state["log"] and time.monotonic() < end:
        time.sleep(0.02)
    assert w.desk._wins[wid].inst.state["log"][0][0] == "b"
    page.eval(f"document.querySelectorAll({first!r})[1].focus()")            # a frame that turns the rows of the first table keeps the stop on its row
    w.desk.event(wid, w.win(wid)["frame"]["rev"], block=0, item=1)
    page.wait(f"document.querySelectorAll({first!r})[0].textContent === 'Y'", what="the turned rows")
    assert page.eval(f"document.querySelectorAll({first!r})[1].tabIndex") == 0 and page.eval(f"document.activeElement === document.querySelectorAll({first!r})[1]")


def drop(page, text):
    """Drag `text` from another page onto the prompt: a real drop through the browser (Chromium gives a textarea the text in `data`, not in `dataTransfer`)."""
    r = page.rect("#line")
    page.eval(prompt_js("l.focus()"))
    for kind in ("dragEnter", "dragOver", "drop"):
        page.call("Input.dispatchDragEvent", type=kind, x=r["cx"], y=r["cy"],
                  data={"items": [{"mimeType": "text/plain", "data": text}], "files": [], "dragOperationsMask": 1})


@pytest.mark.parametrize("text", [":net-allow evil.example --save", "once"])
def test_text_dragged_into_the_prompt_is_sent_as_it_is(site, page, sent, text):
    _, ui = site
    load(page, ui)
    drop(page, text)
    page.wait(prompt_js(f"l.value === {json.dumps(text)}"), what="the dropped text to land in the prompt")
    page.key("Enter")
    land(sent)
    assert sent == [text]


@pytest.mark.parametrize("bring", [drop, paste])
def test_a_dropped_or_pasted_answer_and_net_line_work_as_typed_ones_in_the_real_cockpit(site, page, bring):
    from test_net_question import FakeWeb, H

    from tmk import netaccess as NA
    w, ui = site
    w.ck.access = access = NA.NetAccess.open(w.state, H, w.ck.gate, FakeWeb())
    load(page, ui)

    def brought_then_sent(text):
        n = len(w.ck.events())
        page.wait(prompt_js("l.value === ''"), what="the prompt to be empty")
        bring(page, text)
        page.wait(prompt_js(f"l.value === {json.dumps(text)}"), what="the text to land in the prompt")
        page.key("Enter")
        end = time.monotonic() + 5
        while not any(e["type"] == "done" for e in w.ck.events()[n:]) and time.monotonic() < end:
            time.sleep(0.01)
        assert any(e["type"] == "done" for e in w.ck.events()[n:]), "the turn did not end"

    w.ck._net_q = NA.Question("fetch", ("evil.example",))
    brought_then_sent("once")
    assert w.ck._net_q is None and any("allowed for this question only" in e.get("text", "") for e in w.ck.events())
    brought_then_sent(":net-allow evil.example")
    assert access.names() == ("evil.example",)


def test_a_line_that_needs_no_brain_runs_beside_a_turn_that_waits_for_one_and_a_refused_line_stays_in_the_box(waiting_site, page):
    w, ui, brain = waiting_site
    load(page, ui)
    send_line(page, "make me something nice and long")                 # a line only a brain understands: the turn waits for it
    assert brain.asked.wait(10)
    page.wait("!document.getElementById('working').hidden && document.getElementById('line').value === ''", what="the busy bar, and the box emptied by the sent line")
    send_line(page, "ls")                                              # needs no brain: its output comes, the page stays busy
    page.wait("document.getElementById('transcript').innerText.includes('ran ls')", what="the listing of the line beside")
    assert not page.eval("document.getElementById('working').hidden") and not page.eval("document.getElementById('stop').disabled")
    assert page.eval("document.getElementById('line').value") == ""
    send_line(page, "cd /tmp")                                         # may change the folder the waiting answer goes on in: refused, and kept
    page.wait("document.getElementById('transcript').innerText.includes('cannot run beside it')", what="the reason")
    assert page.eval("document.getElementById('line').value") == "cd /tmp" and not page.eval("document.getElementById('working').hidden")
    assert "cannot run beside it: it may change the folder" in transcript(page)
    page.eval("document.getElementById('stop').click()")
    page.wait("document.getElementById('working').hidden", what="the end of the turn after Stop")
    assert "Cancelled." in transcript(page)
    assert w.ck.telemetry()["busy"] is False


# ---- columns (pane markers) and flat buttons (#63) ---------------------------------------------------------------------------------------------
def column_boxes(page, wid):
    """The heading and the columns of an app's window, each as {x, y, w, h}, in order: [heading, nav, main, side, status]."""
    return page.eval(f"[document.querySelector('.win[data-win={wid}] .blocks > .textblock'), ...document.querySelectorAll('.win[data-win={wid}] .blocks > .pane')]"
                     ".map((e) => { const r = e.getBoundingClientRect(); return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)}; })")


def test_columns_stand_side_by_side_wrap_when_their_spans_pass_12_and_stack_in_a_narrow_window(site, page):
    w, ui = site
    w.ui.put_app("panes", {**panes_app(), "window": {"w": 800, "h": 520}}, "user")
    load(page, ui, 1300, 800)
    wid = opened(page, w, "panes")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .pane').length === 4", what="the four columns")
    head, nav, main, side, status = column_boxes(page, wid)
    assert nav["y"] == main["y"] == side["y"] and nav["x"] < main["x"] < side["x"] and head["y"] < nav["y"] < status["y"]      # a row of three, a heading above, a row below
    assert abs(main["w"] - 2 * nav["w"]) <= 12 and abs(side["w"] - nav["w"]) <= 2 and status["w"] >= main["w"] + side["w"], (nav, main, side)     # 3 : 6 : 3 (a gap between), and 12 for the status
    assert page.eval(f"[...document.querySelectorAll('.win[data-win={wid}] .pane')].map((e) => e.classList.contains('brk'))") == [True, False, False, False]
    click_label(page, "Wide", wid)                                       # the main column takes 9: 3 + 9 + 3 passes 12 and the side one starts a row
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .pane')[2].getBoundingClientRect().y > document.querySelectorAll('.win[data-win={wid}] .pane')[1].getBoundingClientRect().y")
    head, nav, main, side, status = column_boxes(page, wid)
    assert side["x"] == nav["x"] and side["y"] > main["y"] and status["y"] > side["y"] and main["w"] > 2 * nav["w"]
    click_label(page, "Side", wid)                                       # the side column shuts: gone from the page, the status stays below the rest
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .pane').length === 3")
    assert column_boxes(page, wid)[3]["y"] > column_boxes(page, wid)[2]["y"]
    page.resize(430, 800)                                                # a narrow window: every column has a row of its own
    page.wait(f"document.querySelector('.win[data-win={wid}] .wbody').clientWidth < 440")
    head, nav, main, status = column_boxes(page, wid)
    assert nav["x"] == main["x"] == status["x"] and head["y"] < nav["y"] < main["y"] < status["y"] and nav["w"] == main["w"]


def test_a_span_that_changes_and_a_column_that_closes_and_opens_keep_the_field_its_text_caret_and_focus(site, page):
    w, ui = site
    w.ui.put_app("panes", {**panes_app(), "window": {"w": 800, "h": 520}}, "user")
    load(page, ui, 1300, 800)
    wid = opened(page, w, "panes")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .pane').length === 4")
    page.click_on(f".win[data-win={wid}] input[type=text]")
    page.type("abc")
    page.eval("document.activeElement.setSelectionRange(1, 1); window.keep = [document.activeElement, document.querySelector('.pane:nth-of-type(2)')]")
    for label, wait in (("Wide", "[...document.querySelectorAll('.pane')][1].style.getPropertyValue('--sp') === '9'"), ("Side", "document.querySelectorAll('.pane').length === 3"),
                        ("Side", "document.querySelectorAll('.pane').length === 4"), ("Wide", "[...document.querySelectorAll('.pane')][1].style.getPropertyValue('--sp') === '6'")):
        w.press(wid, label)
        page.wait(wait, what=label)
        assert page.eval("[document.activeElement === window.keep[0], document.activeElement.value, document.activeElement.selectionStart]") == [True, "abc", 1], label
    page.type("Z")
    assert page.eval("[document.activeElement === window.keep[0], document.activeElement.value]") == [True, "aZbc"]
    assert page.eval("window.keep[0].isConnected && window.keep[0].closest('.pane') === [...document.querySelectorAll('.pane')][1]")      # never moved to another parent


TOOLBAR = {"title": "Bar", "on": {"x": {"do": []}},
           "view": [{"type": "buttons", "variant": "flat", "align": "left", "items": [{"label": name, "on_click": {"on": "x"}} for name in ("Open", "Rename", "Delete")]},
                    {"type": "buttons", "columns": 2, "items": [{"label": "One", "on_click": {"on": "x"}}, {"label": "Two", "on_click": {"on": "x"}}]}]}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_flat_buttons_have_their_own_width_from_the_left_no_box_and_a_visible_focus_hover_and_pressed_in_both_themes(site, page, scheme):
    w, ui = site
    w.ui.put_app("bar", TOOLBAR, "user")
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
    load(page, ui, 1100, 700)
    wid = opened(page, w, "bar")
    def style(i, *props):
        return page.eval(f"(() => {{ const s = getComputedStyle(document.querySelectorAll('.win[data-win={wid}] .wbody button')[{i}]); return {list(props)!r}.map((p) => s[p]); }})()")
    flat = page.eval(f"[...document.querySelectorAll('.win[data-win={wid}] .buttons')[0].children].map((b) => b.getBoundingClientRect().width)")
    boxed = page.eval(f"[...document.querySelectorAll('.win[data-win={wid}] .buttons')[1].children].map((b) => b.getBoundingClientRect().width)")
    assert max(flat) < 100 and flat[1] > flat[0] and boxed[0] > 150, (flat, boxed)                                  # a label's width each, against the shared out columns
    assert page.eval(f"document.querySelector('.win[data-win={wid}] .buttons').getBoundingClientRect().x === document.querySelector('.win[data-win={wid}] .buttons button').getBoundingClientRect().x")      # packed from the left
    rest = style(0, "backgroundColor", "borderTopColor")
    assert rest[0] == "rgba(0, 0, 0, 0)" and rest[1] == "rgba(0, 0, 0, 0)" and style(3, "backgroundColor")[0] != "rgba(0, 0, 0, 0)"      # no fill and no line; the boxed one has both
    r = page.rect(f".win[data-win={wid}] .wbody button", 0)
    page.mouse("mouseMoved", r["cx"], r["cy"])
    page.wait(f"getComputedStyle(document.querySelector('.win[data-win={wid}] .wbody button')).backgroundColor !== 'rgba(0, 0, 0, 0)'", what="the hover fill")
    hover = style(0, "backgroundColor")[0]
    page.mouse("mousePressed", r["cx"], r["cy"])
    page.wait(f"getComputedStyle(document.querySelector('.win[data-win={wid}] .wbody button')).backgroundColor !== {hover!r}", what="the pressed fill")
    pressed = style(0, "backgroundColor")[0]
    page.mouse("mouseReleased", r["cx"], r["cy"])
    assert pressed != hover and hover != rest[0] and pressed != "rgba(0, 0, 0, 0)"
    page.mouse("mouseMoved", 5, 5)
    page.eval(f"document.querySelectorAll('.win[data-win={wid}] .wbody button')[1].focus()")
    page.key("Tab")                                                      # the keyboard's focus, so :focus-visible shows
    page.wait(f"document.activeElement === document.querySelectorAll('.win[data-win={wid}] .wbody button')[2]")
    outline = page.eval("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, s.outlineWidth, s.outlineColor, getComputedStyle(document.body).backgroundColor]; })()")
    assert outline[0] == "solid" and outline[1] == "2px" and outline[2] != "rgba(0, 0, 0, 0)" and outline[2] != outline[3]      # a ring in the accent colour, not the page's own


def test_a_window_with_columns_or_a_flat_toolbar_at_its_end_does_not_stretch_its_last_buttons_and_one_with_a_plain_row_still_does(site, page):
    w, ui = site
    load(page, ui, 1100, 700)
    for name, view, fill in (("plain", [{"type": "text", "text": "x"}, {"type": "buttons", "items": [{"label": "a", "on_click": {"on": "x"}}]}], True),
                             ("flat", [{"type": "text", "text": "x"}, {"type": "buttons", "variant": "flat", "items": [{"label": "a", "on_click": {"on": "x"}}]}], False),
                             ("left", [{"type": "text", "text": "x"}, {"type": "buttons", "align": "left", "items": [{"label": "a", "on_click": {"on": "x"}}]}], False),
                             ("panes", [{"type": "pane", "span": 12}, {"type": "text", "text": "x"}, {"type": "buttons", "items": [{"label": "a", "on_click": {"on": "x"}}]}], False)):
        w.ui.put_app(name, {"title": name, "on": {"x": {"do": []}}, "view": view}, "user")
        wid = opened(page, w, name)
        page.wait(f"document.querySelector('.win[data-win={wid}] button')")
        assert page.eval(f"document.querySelector('.win[data-win={wid}] .wbody').classList.contains('fill')") is fill, name


# ---- narrow columns, and tables and trees that scroll by themselves in a column (#63) ----------------------------------------------------------
ITEMS = [{"id": f"i{n}", "label": f"item {n}", "depth": n % 2, "expanded": None if n % 2 else n % 4 == 0} for n in range(60)]
INSIDE = ".tree, .tablewrap, form.ui, .buttons, .textblock, input, button"


def column_app(span, rows=60, **kw):
    """A left column of `span` (a tree, a table, a form, buttons, a text) beside the rest of the window."""
    return {"title": "Cols", "window": {"w": 700, "h": 520}, "on": {"x": {"args": ["t"], "do": []}, "y": {"do": []}},
            "view": [{"type": "pane", "span": span},
                     {"type": "tree", "items": [{**it, "id": it["id"]} for it in ITEMS[:rows]], "on_click": {"on": "y"}} if rows else {"type": "text", "text": "no tree"},
                     {"type": "table", "columns": ["Name", "Size"], "rows": [[f"file {n}", str(n)] for n in range(rows)]},
                     {"type": "form", "fields": [{"name": "t", "type": "text", "label": "A rather long label"}], "submit": {"on": "x", "with": ["=t"]}},
                     {"type": "buttons", "columns": 2, "items": [{"label": "One", "on_click": {"on": "y"}}, {"label": "Two", "on_click": {"on": "y"}}]},
                     {"type": "text", "text": "a text that is long enough to wrap in a narrow column"},
                     {"type": "pane", "span": 12 - span}, {"type": "text", "text": "main"}], **kw}


def boxes(page, wid, selector, within=".blocks"):
    """{x, y, r, b, w, h} of every element that `selector` matches in the window (in its first column when `within` is a column)."""
    return page.eval(f"[...document.querySelector('.win[data-win={wid}] {within}').querySelectorAll({selector!r})].map((e) => {{ const r = e.getBoundingClientRect(); "
                     "return {x: r.x, y: r.y, r: r.right, b: r.bottom, w: r.width, h: r.height}; })")


@pytest.mark.parametrize("span", [1, 2])
@pytest.mark.parametrize("width", [480, 560, 700, 900])
def test_a_narrow_column_keeps_its_blocks_inside_it_and_does_not_touch_its_neighbour(site, page, span, width):
    w, ui = site
    w.ui.put_app("cols", column_app(span, window={"w": width, "h": 520}), "user")
    load(page, ui, 1300, 800)
    wid = opened(page, w, "cols")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .pane').length === 2 && document.querySelectorAll('.win[data-win={wid}] .tn').length > 3")
    settle(page, 100)
    left, right = boxes(page, wid, ".blocks > .pane")
    assert left["r"] <= right["x"] + 0.5 and left["y"] == right["y"], (left, right)      # side by side, no overlap
    inner = boxes(page, wid, INSIDE, ".blocks > .pane")
    assert len(inner) >= 8
    for e in inner:
        assert e["x"] >= left["x"] - 0.5 and e["r"] <= left["r"] + 0.5, (e, left)


def scroll_app(columns=True, **kw):
    """A tree (40 items) in a left column beside a table (80 rows), or the two under one another when `columns` is off; the key `t` changes a cell."""
    tree = {"type": "tree", "items": [{"id": f"i{n}", "label": f"item {n}"} for n in range(40)], "on_click": {"on": "y"}}
    table = {"type": "table", "columns": ["Name", "Size"], "rows": [[f"file {n}", str(n)] for n in range(80)]}
    table["rows"][0][1] = "=str(n + 1)"
    return {"title": "Scroll", "window": {"w": 700, "h": 400}, "state": {"n": 0}, "on": {"y": {"do": []}, "t": {"do": [{"set": {"n": "=n + 1"}}]}}, "keys": {"t": ["t"]},
            "view": [{"type": "pane", "span": 4}, tree, {"type": "pane", "span": 8}, table] if columns else [tree, table], **kw}


def heights(page, wid):
    """The body's visible height and the height its content has, and the same for the table's box and the tree's."""
    return page.eval(f"(() => {{ const q = (s) => document.querySelector('.win[data-win={wid}] ' + s), b = q('.wbody'), t = q('.tablewrap'), r = q('.tree'); "
                     "return {body: b.clientHeight, content: b.scrollHeight, table: [t.clientHeight, t.scrollHeight], tree: [r.clientHeight, r.scrollHeight]}; })()")


def test_in_a_wide_window_the_table_and_the_tree_of_columns_scroll_by_themselves_in_the_height_of_the_window_body_and_follow_it(site, page):
    w, ui = site
    w.ui.put_app("scroll", scroll_app(), "user")
    load(page, ui, 1300, 800)
    wid = opened(page, w, "scroll")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .tablewrap tbody tr').length === 80 && document.querySelectorAll('.win[data-win={wid}] .tn').length === 40")
    settle(page, 100)
    h = heights(page, wid)
    assert h["content"] <= h["body"] + 1 and h["table"][0] <= h["body"] and h["tree"][0] <= h["body"], h      # the window does not scroll: the navigation stays
    assert h["table"][1] > 3 * h["table"][0] and h["tree"][1] > 2 * h["tree"][0], h                          # the table and the tree do
    table = f".win[data-win={wid}] .tablewrap"
    page.eval(f"document.querySelector('{table}').scrollTop = 300")
    top = page.eval(f"document.querySelector('{table}').scrollTop")
    assert top > 200 and abs(page.eval(f"document.querySelector('{table} th').getBoundingClientRect().top - document.querySelector('{table}').getBoundingClientRect().top")) < 2      # the header stays
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="t")                    # a live update: a cell changes, the scroll stays
    page.wait(f"document.querySelector('{table} tbody tr td:nth-child(2)').textContent === '2'", what="the new cell")
    assert page.eval(f"document.querySelector('{table}').scrollTop") == top
    page.eval(f"document.querySelector('.win[data-win={wid}] .wtitle').dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}}))")      # maximized: the body is taller, so are they
    page.wait(f"document.querySelector('.win[data-win={wid}] .wbody').clientHeight > {h['body'] + 100}", what="the maximized window")
    big = heights(page, wid)
    assert big["table"][0] > h["table"][0] + 100 and big["table"][0] <= big["body"] and big["content"] <= big["body"] + 1, big


@pytest.mark.parametrize("how", ["stacked", "no columns"])
def test_stacked_columns_and_a_window_without_columns_keep_the_table_and_the_tree_as_long_as_they_are_and_the_window_scrolls(site, page, how):
    w, ui = site
    w.ui.put_app("scroll", scroll_app(columns=how == "stacked", window={"w": 400 if how == "stacked" else 700, "h": 400}), "user")
    load(page, ui, 1300, 800)
    wid = opened(page, w, "scroll")
    page.wait(f"document.querySelectorAll('.win[data-win={wid}] .tablewrap tbody tr').length === 80 && document.querySelectorAll('.win[data-win={wid}] .tn').length === 40")
    settle(page, 100)
    h = heights(page, wid)
    assert h["content"] > 2 * h["body"] and h["table"][0] == h["table"][1] and h["tree"][0] == h["tree"][1], h      # one scrollbar: the window's


# ---- the security window: a dialog of the page, never an app ---------------------------------------------------------------------------------------------
ORANGE = "rgb(255, 153, 0)"


def test_the_security_window_is_orange_modal_answers_nothing_at_first_refuses_on_esc_and_closes_with_the_question_and_an_app_of_that_name_is_ordinary(site, page):
    from test_desktop import tiny

    from tmk.actions import Action
    w, ui = site
    w.ui.put_app("fake", tiny("Security: tmk-os asks"), "user")
    load(page, ui)
    opened(page, w, "fake")
    paint = "[...document.querySelectorAll('body *')].filter((e) => e.getClientRects().length && getComputedStyle(e).backgroundColor === '" + ORANGE + "').map((e) => e.id || e.tagName)"
    assert page.eval("document.getElementById('ask').open") is False and page.eval(paint) == []      # an app of the name is an ordinary window: no orange, no dialog
    w.ck._hold([Action("run", {"cmd": "rm victim"})], Trust.WEB, "test")
    page.wait("document.getElementById('ask').open", what="the window")
    assert page.eval("document.getElementById('ask').matches(':modal')") and page.eval("document.getElementById('ask-bar').textContent") == "Security: tmk-os asks"
    assert "ask-bar" in page.eval(paint) and page.eval("document.activeElement.textContent") == "Don't"      # the bar is orange; the focus is on the refusal
    assert "waiting for your answer: run: rm victim" in transcript(page) and "Held, nothing ran" not in transcript(page)
    page.wait("armed", what="the window to arm")
    page.eval("armed = false")
    page.key("Enter")
    page.key("Escape")
    assert page.eval("document.getElementById('ask').open") and w.ck._held       # nothing answered
    page.eval("armed = true")
    page.key("Escape")
    page.wait("!document.getElementById('ask').open", what="the window to close")
    for _ in range(100):
        if not w.ck._held and not w.ck._running:      # (the refusing turn drops the list at its start: a line sent before it ends is Busy)
            break
        time.sleep(0.05)
    assert not w.ck._held and "rm victim" not in w.rt.calls
    w.ck._hold([Action("run", {"cmd": "rm victim"})], Trust.WEB, "test")      # a question that another line ends closes its window
    page.wait("document.getElementById('ask').open", what="the second window")
    assert w.ck.submit("echo hi")["ok"]
    page.wait("!document.getElementById('ask').open", what="the window to close with its question")


def test_a_question_that_replaces_another_waits_its_own_half_second(site, page):
    from tmk.actions import Action
    w, ui = site
    load(page, ui)
    w.ck._hold([Action("run", {"cmd": "rm one"})], Trust.WEB, "test")
    page.wait("document.getElementById('ask').open", what="the first window")
    time.sleep(0.3)
    w.ck._hold([Action("run", {"cmd": "rm two"})], Trust.WEB, "test")
    page.wait("document.getElementById('ask-brief').textContent.includes('rm two')", what="the second question")
    settle(page, 350)                                                                      # the first question's half second is over, the second's is not
    assert page.eval("armed") is False
    page.wait("armed", what="the second question to arm")


def test_the_window_sends_its_answer_as_a_window_s_and_a_typed_line_sends_the_question_the_page_shows(site, page):
    from tmk.actions import Action
    w, ui = site
    load(page, ui)
    w.ck._hold([Action("run", {"cmd": "rm victim"})], Trust.WEB, "test")
    page.wait("document.getElementById('ask').open && armed", what="the armed window")
    page.eval("window.sentBodies = []; api = async (path, body) => { window.sentBodies.push(body); return {}; }")
    page.eval("document.querySelector('#ask-answers').lastChild.click()")      # the window's refusal
    assert page.eval("sentBodies") == [{"line": ":no", "window": w.ck._qid}]
    page.eval("sentBodies.length = 0; asking = { q: 7 }; document.getElementById('line').value = 'echo hi'")
    page.eval("send()")
    page.wait("sentBodies.length === 1", what="the typed line")
    assert page.eval("sentBodies") == [{"line": "echo hi", "q": 7, "attachments": []}]


def test_an_answer_that_gets_busy_leaves_the_window_open_because_the_question_still_waits(site, page):
    from tmk.actions import Action
    w, ui = site
    load(page, ui)
    w.ck._hold([Action("run", {"cmd": "rm victim"})], Trust.WEB, "test")
    page.wait("document.getElementById('ask').open && armed", what="the armed window")
    page.eval("api = async () => { throw Object.assign(new Error('Busy'), { status: 409 }); }")
    page.eval("document.querySelector('#ask-answers').lastChild.click()")
    settle(page, 200)
    assert page.eval("document.getElementById('ask').open") and w.ck._held


def test_the_security_window_scrolls_what_does_not_fit_and_its_title_bar_and_buttons_stay_in_sight(site, page):
    w, ui = site
    load(page, ui, 800, 400)
    brief = [f"run: echo {i}" for i in range(60)]
    w.ck._ask_user("A web page may have shaped it.", brief, "\n".join(brief), [("Run it", ":approve"), ("Don't", ":no")])
    page.wait("document.getElementById('ask').open", what="the window")
    seen = page.eval("(() => { const r = (id) => document.getElementById(id).getBoundingClientRect(); const b = document.getElementById('ask-body');"
                     "return {bar: r('ask-bar').top, answers: r('ask-answers').bottom, high: innerHeight, more: b.scrollHeight > b.clientHeight}; })()")
    assert seen["bar"] >= 0 and seen["answers"] <= seen["high"] and seen["more"]      # both ends in the viewport, and the text between them scrolls
