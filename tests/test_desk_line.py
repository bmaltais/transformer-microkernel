"""The input bar of an app's window on the real page (/desk/, headless chromium): a definition's `line` gives its window a bar of the page's own, below the face's frame, that
runs what a person types as a line of the main prompt; the output is in the app, and neither it nor the line is in the Terminal's log; and nothing a face sends can make a line. Server side:
tests/test_app_line.py. Skipped without chromium or a build."""
# ruff: noqa: F811 - a fixture imported from another test file is named again as the argument that asks for it
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import web_fixtures as F
from cdp_page import CHROMIUM
from test_desk_page import face_page, in_face, until  # noqa: F401 - the fixture, and what runs in a face
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import opened

from tmk import webui

world, live, waiting_site = F.world, F.live, F.waiting_site      # the fixtures: a name bound here is found by pytest, an import would be a redefinition

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]

TERM = {"title": "Term", "state": {"out": ""}, "line": {"into": "out", "hint": "a line to run"},
        "face": "<pre id=o></pre><script>tmk.on(s=>{o.textContent=s.out})</script>"}
# A face that tries every message it has to make a line (and to answer for the person): none of them is one, because the page makes a line only from its own bar.
FORGER = {"title": "Forger", "state": {"out": ""}, "line": {"into": "out"},
          "face": "<pre id=o></pre><script>tmk.on(s=>{o.textContent=s.out});window.n=0;setInterval(()=>{window.n++;for(const m of [{tmk:'line',line:'ls'},{tmk:'submit',line:'ls'},{tmk:'desk_line',line:'ls'},"
                  "{tmk:'call',name:'line',values:{line:'ls'}},{tmk:'gesture'},{tmk:'key',key:'enter',line:'ls'},{tmk:'up',key:'F2',line:'ls'},{tmk:'seen',line:'ls'},{tmk:'seen',rev:1,w:5,h:5,sw:5,sh:5,text:'t',controls:[],errors:[],line:'ls'},{line:'ls'},'ls'])parent.postMessage(m,'*')},50)</script>"}


def bar(wid):
    return f"#win-tmk-{wid} .tmk-bar .tmk-line"


def focus_bar(page, wid):
    """A click on the bar, then the focus on it: the frame above it may still be loading and shift the layout, and a key typed before the bar has the focus goes nowhere."""
    page.click_on(bar(wid))
    page.eval(f"document.querySelector({bar(wid)!r}).focus()")


def forged_rounds(page, rounds=10):
    """Wait until the forger has sent all of its messages `rounds` more times (every 50 ms): what it sent before this has been handled, whatever it did to the page."""
    sent = in_face(page, "window.n")
    until(page, f"{rounds} more rounds of the forger's messages", lambda: in_face(page, "window.n") >= sent + rounds)


def out_of(w, wid):
    return w.win(wid)["frame"]["face"]["state"]["out"]


def test_the_bar_sits_below_the_frame_outside_it_and_a_typed_line_runs_into_the_app_and_not_the_terminal(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("term", TERM, "user")
    wid = opened(page, w, ui, "term", front=True)
    page.wait(f"document.querySelector({bar(wid)!r})", what="the window's bar")
    f, b = page.rect(f"#win-tmk-{wid} iframe.face"), page.rect(f"#win-tmk-{wid} .tmk-bar")
    assert b["y"] >= f["y"] + f["h"] - 1 and page.eval(f"document.querySelector({bar(wid)!r}).placeholder") == "a line to run"      # below the page, outside it, with the hint
    assert page.eval(f"!document.querySelector('#win-tmk-{wid} iframe.face').contains(document.querySelector({bar(wid)!r}))") and page.eval(f"!!document.querySelector('#win-tmk-{wid} .tmk-bar .tmk-ps')")
    assert page.eval(f"document.querySelectorAll('#win-tmk-{wid} .tmk-attach, #win-tmk-{wid} .tmk-chips').length") == 0      # no files here
    focus_bar(page, wid)
    page.type("ls\n")
    until(page, "the output in the app's state", lambda: "ran ls" in out_of(w, wid))
    assert out_of(w, wid) == "$ ls\nran ls\n\n" and w.rt.calls == ["ls"] and w.ck.history == ["ls"]
    until(page, "the output in the face", lambda: in_face(page, "document.getElementById('o').textContent") == "$ ls\nran ls\n\n")      # the face redrew with it
    until(page, "the turn's end", lambda: "ran ls" in out_of(w, wid) and "⏳" not in page.eval("document.title"))
    log = page.eval("[...document.querySelectorAll('.tmk-log .tmk-l')].map((e) => e.textContent)")
    assert not any("ran ls" in t or "tmk> ls" in t for t in log), log      # the turn belongs to the window: neither its output nor the line it came from is printed in the main terminal (the TUI prints neither)
    assert page.eval(f"document.querySelector({bar(wid)!r}).value") == ""      # what was sent is gone from the bar


def test_a_line_that_writes_goes_through_the_bar_as_through_the_prompt(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("term", TERM, "user")
    wid = opened(page, w, ui, "term", front=True)
    page.wait(f"document.querySelector({bar(wid)!r})", what="the window's bar")
    focus_bar(page, wid)
    page.type("echo hi > out.txt\n")
    until(page, "the writing line to run", lambda: w.rt.calls == ["echo hi > out.txt"])
    until(page, "its echo in the app", lambda: "$ echo hi > out.txt" in out_of(w, wid))


def test_a_line_typed_in_the_bar_while_a_turn_waits_for_a_brain_waits_for_it_and_stop_drops_it(waiting_site, face_page):
    page = face_page
    w, ui, brain = waiting_site
    w.ui.put_app("term", TERM, "user")
    wid = opened(page, w, ui, "term", front=True)
    page.wait(f"document.querySelector({bar(wid)!r})", what="the window's bar")
    t = threading.Thread(target=w.ck.submit, args=("think about it",), daemon=True)
    t.start()
    assert brain.asked.wait(5)
    focus_bar(page, wid)
    page.type("hello there\n")
    until(page, "the line to wait for the turn", lambda: len(w.ck._lines) == 1)
    page.wait(f"document.querySelector({bar(wid)!r}).value === ''", what="the bar emptied: the request answers once the grace of the server is over")
    assert w.ck.history == ["think about it"]      # taken, not run yet
    w.ck.cancel()      # the turn ends and the line that waited is dropped: the app shows what it was
    t.join(5)
    until(page, "the dropped line in the app", lambda: "$ hello there" in out_of(w, wid) and not w.ck._lines)
    assert w.ck.history == ["think about it"]


def test_no_message_of_a_face_makes_a_line_and_the_bar_still_does_once_a_person_types(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("forger", FORGER, "user")
    wid = opened(page, w, ui, "forger", front=True)
    page.wait("document.querySelector('.tmk-app iframe.face[src]')", what="the face's frame")
    page.eval("window.__posts = []; const f = window.fetch; window.fetch = (u, ...a) => { window.__posts.push(String(u)); return f(u, ...a); }")
    until(page, "the face's messages, about thirty times each", lambda: in_face(page, "window.n") >= 30)
    page.click_on(f"#win-tmk-{wid} .wm-name")      # a person's click on the window gives the page an activation too
    forged_rounds(page)
    assert not any("desk_line" in p for p in page.eval("window.__posts")) and w.rt.calls == [] and w.ck.history == [] and out_of(w, wid) == ""
    assert not [e for e in w.ck.events() if e["type"] == "input"]      # nothing was typed, so nothing reached the cockpit
    focus_bar(page, wid)
    page.type("ls\n")      # what a person types in the bar does
    until(page, "the typed line", lambda: "ran ls" in out_of(w, wid))
    forged_rounds(page, 5)
    assert w.rt.calls == ["ls"] and w.ck.history == ["ls"] and len([e for e in w.ck.events() if e["type"] == "input"]) == 1
    assert next(e for e in w.ck.events() if e["type"] == "input")["via"] == "forger"


def test_a_line_typed_in_the_bar_is_in_the_terminals_up_arrow_and_the_other_way_round(live, face_page):
    page = face_page
    w, ui = live
    w.ui.put_app("term", TERM, "user")
    wid = opened(page, w, ui, "term", front=True)
    page.wait(f"document.querySelector({bar(wid)!r})", what="the window's bar")
    focus_bar(page, wid)
    page.type("ls\n")
    until(page, "the line to run", lambda: "ran ls" in out_of(w, wid))
    page.eval("document.querySelector('.tmk-console .tmk-line').focus()")
    until(page, "the Terminal's Up to give the bar's line", lambda: (page.key("ArrowUp"), page.eval("document.querySelector('.tmk-console .tmk-line').value"))[1] == "ls")      # the Terminal's own Up gives the bar's line, with no reload (the window's output comes as it runs, so the page may hear the line just after it)
    page.key("ArrowDown")      # back to the empty draft
    page.type("pwd\n")
    until(page, "the Terminal's line to run", lambda: w.ck.history == ["ls", "pwd"])
    focus_bar(page, wid)
    page.key("ArrowUp")
    assert page.eval(f"document.querySelector({bar(wid)!r}).value") == "pwd"      # and the bar's Up gives the Terminal's
