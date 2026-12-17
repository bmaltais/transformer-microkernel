"""The top bar is the face of the shipped panel app `topbar` (packs/apps/src/topbar), held by the page's strip (desktop/overlay/topstrip.tsx): a frame across the top that takes the pointer only where the face says,
and the room the workspace leaves for it, so no window opens, moves or maximizes under it. Headless chromium on a real tmk with a scratch state. Skipped without chromium or a build."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from cdp_page import CHROMIUM
from dock_face import frames, in_dock, until
from test_desk_dock import load, site  # noqa: F401 - `site` is a fixture of that file: a name bound here is found by pytest
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import apps as A
from tmk import webui
from tmk.security import Trust

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]

ROOM = "parseFloat(getComputedStyle(document.getElementById('app')).getPropertyValue('--dock-t')) || 0"
WORK = "document.getElementById('workspace').getBoundingClientRect().top"


def strip(page, js):
    """What a script gives in the top bar's face (the document that has `#strip`), None while there is none."""
    return in_dock(page, js, "strip")


def test_the_top_strip_is_drawn_with_the_clock_and_keeps_its_room(site):  # noqa: F811
    _ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the top bar's face", lambda: strip(page, "document.getElementById('strip').getBoundingClientRect().height"))
    box = strip(page, "(() => { const r = document.getElementById('strip').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
    assert box == [0, 0, 1280, 28]      # across the whole top, 28 px
    until(page, "the clock", lambda: re.fullmatch(r"[A-Z][a-z]{2} \d{2} [A-Z][a-z]{2} \d{2}:\d{2}", strip(page, "document.getElementById('time').textContent") or ""))
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    assert page.eval(WORK) == 28 and page.eval("document.getElementById('top-glass').style.width") == "1280px" and page.eval("document.getElementById('top-glass').style.height") == "28px"
    assert page.eval("document.elementFromPoint(640, 10).closest('#top-face') !== null") and page.eval("document.elementFromPoint(640, 100).closest('#top-face') === null")      # (the frame takes the pointer on the strip only)
    assert page.eval("[...document.querySelectorAll('.wm-win')].map((e) => e.id)") == ["win-tmk-console"] and [e for e in page.errors if e] == []      # (the bar is no window of the page)


def test_windows_open_move_and_maximize_below_the_strip(site):  # noqa: F811
    ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    top = "document.querySelector('#win-tmk-console').getBoundingClientRect().top"
    assert page.eval(top) >= 28
    page.click_on("#win-tmk-console [aria-label=Maximize]")
    until(page, "the Terminal maximized", lambda: page.eval("document.querySelector('#win-tmk-console').hasAttribute('data-max')"))
    until(page, "it to settle", lambda: page.eval(top) == 28)      # (a maximized window starts where the room ends, not at 0)
    ck.desktop.open("calc")
    page.wait("document.querySelector('[id^=win-tmk-w]')", 10, "the calculator")
    assert page.eval("[...document.querySelectorAll('.wm-win')].every((e) => e.getBoundingClientRect().top >= 28)")


def test_the_face_is_told_the_windows_the_focus_the_minimized_ones_and_the_apps(site):  # noqa: F811
    ck, ui, browser = site
    page = load(ui, browser)
    ck.desktop.open("calc")
    until(page, "both windows in the face", lambda: sorted(strip(page, "(st.desk && st.desk.wins || []).map((w) => w.t)") or []) == ["Calculator", "Terminal"])
    assert strip(page, "(st.desk.wins.find((w) => w.f) || {}).t") in ("Calculator", "Terminal")
    assert "tmk-calc" in strip(page, "Object.keys(st.desk.apps)") and strip(page, "st.desk.wins.every((w) => w.m === false)")
    page.eval("document.querySelector('#win-tmk-console [aria-label=Minimize]').click()")
    until(page, "the Terminal as minimized", lambda: strip(page, "st.desk.wins.filter((w) => w.m).map((w) => w.t)") == ["Terminal"])


def test_the_state_files_are_the_settings_height_clockfmt_and_autohide(site):  # noqa: F811
    ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    ck.submit("echo 36 > /apps/topbar/state/height")
    until(page, "a taller strip", lambda: page.eval(ROOM) == 36 and strip(page, "document.getElementById('strip').getBoundingClientRect().height") == 36)
    assert page.eval(WORK) == 36
    ck.submit("echo '%H.%M' > /apps/topbar/state/clockfmt")
    until(page, "the new format", lambda: re.fullmatch(r"\d{2}\.\d{2}", strip(page, "document.getElementById('time').textContent") or ""))
    ck.submit("echo true > /apps/topbar/state/autohide")
    until(page, "the room to go", lambda: page.eval(ROOM) == 0 and page.eval(WORK) == 0)      # (hidden: it keeps no room, and takes the pointer on a 3 px edge only)
    assert page.eval("document.getElementById('top-glass').style.display") == "none" and page.eval("document.elementFromPoint(640, 10).closest('#top-face') === null")
    ck.submit("echo false > /apps/topbar/state/autohide")
    until(page, "the room to come back", lambda: page.eval(ROOM) == 36)
    assert [e for e in page.errors if e] == []


def test_a_click_in_the_strip_asks_the_page_what_the_dock_may_ask(site):  # noqa: F811
    """The same acts as the Dock's: the page does them, for a click that a person made."""
    _ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    strip(page, "(document.onpointerdown = () => parent.postMessage({tmk: 'act', op: 'launcher'}, '*'), true)")
    page.click(640, 10)
    page.wait("document.querySelector('#launcher')", 5, "the launcher")
    frames(page)
    assert [e for e in page.errors if e] == []


def test_a_menu_that_drops_below_the_strip_widens_the_hit_area_while_it_is_open(site):  # noqa: F811
    _ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    assert page.eval("document.elementFromPoint(640, 100).closest('#top-face') === null")
    strip(page, "(parent.postMessage({tmk: 'dock', room: {t: 28}, hit: [0, 0, 1280, 200]}, '*'), true)")      # (what a face with an open menu says)
    until(page, "the wider hit area", lambda: page.eval("document.elementFromPoint(640, 100).closest('#top-face') !== null"))
    assert page.eval(ROOM) == 28


def test_a_live_edit_of_the_top_bar_keeps_the_strip_and_its_room_and_draws_the_new_face(site):  # noqa: F811
    """A change of the definition of a panel app (a brain's `app` action) redraws it in the strip: the room stays, the new face is drawn, and `:undo` brings the shipped one back."""
    ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    ck.desktop.put_app("topbar", {**A.bundled()["topbar"], "face": A.bundled()["topbar"]["face"] + "<i id=edited></i><button style='position:absolute;left:4px;top:-2px;height:32px'>tmk</button>"}, "brain:x")
    until(page, "the edited face", lambda: strip(page, "!!document.getElementById('edited')"))
    assert "cut by the window edge" in ck._drawing("topbar")      # (a note on a control that sticks out of the strip: the bar is still drawn)
    assert page.eval(ROOM) == 28 and page.eval(WORK) == 28 and [e for e in page.errors if e] == []
    assert [w["name"] for w in ck.desktop.snapshot()["windows"] if w.get("panel") == "top"] == ["topbar"]
    ck.submit(":undo")
    until(page, "the shipped face", lambda: strip(page, "!document.getElementById('edited') && !!document.getElementById('strip')"))
    assert page.eval(ROOM) == 28 and page.eval(WORK) == 28


def test_a_use_of_the_top_bar_draws_its_test_window_as_a_window_and_leaves_the_strip_alone(site):  # noqa: F811
    """A brain's `use` makes a test window of the app (after an edit the app is an entry of ui.tmk): it is a window of the page, never the strip. Its end must not take the real bar's strip and room away."""
    ck, ui, browser = site
    page = load(ui, browser)
    until(page, "the room", lambda: page.eval(ROOM) == 28)
    ck.desktop.put_app("topbar", {**A.bundled()["topbar"], "face": A.bundled()["topbar"]["face"] + "<i id=edited></i>"}, "brain:x")
    until(page, "the edited face", lambda: strip(page, "!!document.getElementById('edited')"))
    with ck.desktop.using("topbar", Trust.KEYBOARD, lambda s: None):
        until(page, "its test window", lambda: page.eval("document.querySelectorAll('[id^=win-tmk-w]').length") == 1)
        assert [(w["name"], w.get("panel"), w.get("test")) for w in ck.desktop.snapshot()["windows"] if w["name"] == "topbar"] == [("topbar", "top", None), ("topbar", None, True)]
        assert page.eval(ROOM) == 28
    until(page, "the test window to close", lambda: page.eval("document.querySelectorAll('[id^=win-tmk-w]').length") == 0)
    assert page.eval(ROOM) == 28 and page.eval(WORK) == 28 and strip(page, "!!document.getElementById('edited')") and [e for e in page.errors if e] == []
