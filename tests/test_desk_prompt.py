"""The prompt of the Terminal on /desk/ (desktop/overlay/prompt.ts): a textarea that grows with its text, Enter and the keys that make a line, history by rows, Ctrl+R, Ctrl+C, a big paste as a token that goes out
in full, pictures and files as chips, the ghost text and the hint of the input bar, and what the page does with a line beside a waiting turn. Headless chromium (tests/cdp_page.py)."""
import base64
import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import web_fixtures as F
from cdp_page import CHROMIUM
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page, settle

from tmk import webui
from tmk.security import Trust

world, browser, page, live, waiting_site = F.world, F.browser, F.page, F.live, F.waiting_site      # the fixtures
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]


def load(page, ui, width=1100, height=700):
    desk_page(page, ui, (width, height))


def transcript(page):
    return page.eval("document.querySelector('.tmk-log').innerText")


@pytest.fixture
def sent(live, monkeypatch):
    """The lines the page submits. The cockpit is not asked, so a test sees only the page."""
    w, _ = live
    calls = []
    monkeypatch.setattr(w.ck, "submit", lambda line, attachments=(), ask=None, *a, **kw: calls.append(line) or {"type": "done"})
    return calls


def prompt_js(expr):
    return "(() => { const l = document.querySelector('.tmk-line'); return " + expr + "; })()"


def val(page):
    return page.eval(prompt_js("l.value"))


def caret(page):
    return page.eval(prompt_js("[l.selectionStart, l.selectionEnd]"))


def put(page, text, at=None, to=None):
    """Set the prompt's text and caret as if typed (an `input` event, so the page grows it), and focus it."""
    page.eval(f"(() => {{ const l = document.querySelector('.tmk-line'); l.focus(); l.value = {json.dumps(text)}; "
              f"l.setSelectionRange({len(text) if at is None else at}, {len(text) if at is None else at if to is None else to}); l.dispatchEvent(new Event('input', {{bubbles: true}})); }})()")


def drop(page, text):
    """Drag `text` from another page onto the prompt: a real drop through the browser (Chromium gives a textarea the text in `data`, not in `dataTransfer`)."""
    r = page.rect(".tmk-line")
    page.eval(prompt_js("l.focus()"))
    for kind in ("dragEnter", "dragOver", "drop"):
        page.call("Input.dispatchDragEvent", type=kind, x=r["cx"], y=r["cy"],
                  data={"items": [{"mimeType": "text/plain", "data": text}], "files": [], "dragOperationsMask": 1})


def paste(page, text):
    page.eval(f"(() => {{ const l = document.querySelector('.tmk-line'); l.focus(); const dt = new DataTransfer(); dt.setData('text/plain', {json.dumps(text)}); "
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


def test_the_prompt_is_a_textarea_that_is_as_tall_as_an_input_was_grows_to_40_percent_of_the_window_and_shrinks_back(live, page):
    _, ui = live
    load(page, ui, height=700)
    assert page.eval(prompt_js("[l.tagName, l.rows, l.className]")) == ["TEXTAREA", 1, "tmk-line"]
    probe = page.eval("""(() => { const l = document.querySelector('.tmk-line'), cs = getComputedStyle(l), p = document.createElement('input');
      for (const k of ['fontFamily', 'fontSize', 'lineHeight', 'paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth', 'boxSizing']) p.style[k] = cs[k];
      p.style.borderStyle = 'solid'; l.parentNode.append(p); const h = p.getBoundingClientRect().height; p.remove(); return h; })()""")
    one = page.rect(".tmk-line")["h"]
    assert one == pytest.approx(probe, abs=1.5), "as tall as the input it replaces"
    page.click_on(".tmk-line")
    page.type("a")
    newlines(page, 4)
    page.wait(prompt_js(f"l.getBoundingClientRect().height > {one + 40}"), what="the prompt to grow with its lines")
    newlines(page, 40)
    page.wait(prompt_js("l.scrollHeight > l.clientHeight + 5"), what="the prompt to stop at its cap and scroll")
    assert page.rect(".tmk-line")["h"] == pytest.approx(page.rect(".tmk-console")["h"] * 0.4, abs=2)      # (40% of the Terminal's window)
    assert page.eval("document.querySelector('.tmk-prompt').getBoundingClientRect().bottom") <= 700
    for _ in range(44):
        page.key("Backspace", wait=False)
    page.wait(prompt_js("l.value === 'a'"), what="the lines to go")
    page.wait(prompt_js(f"Math.abs(l.getBoundingClientRect().height - {one}) < 1.5"), what="the prompt to shrink back to one row")


def test_enter_sends_and_shift_enter_alt_enter_and_ctrl_j_insert_a_newline_at_the_caret(live, page, sent):
    _, ui = live
    load(page, ui)
    page.click_on(".tmk-line")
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


def test_enter_that_ends_an_ime_composition_does_not_send(live, page, sent):
    _, ui = live
    load(page, ui)
    put(page, "kanji")
    free = page.eval("""(() => { const l = document.querySelector('.tmk-line'); return [
      l.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true})),
      l.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, bubbles: true, cancelable: true}))]; })()""")
    settle(page, 150)
    assert free == [True, True] and sent == [] and val(page) == "kanji"


def test_up_and_down_walk_the_history_from_the_first_and_last_row_and_move_the_caret_elsewhere(live, page, sent):
    _, ui = live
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


def test_a_selection_keeps_up_and_down_for_the_caret(live, page, sent):
    _, ui = live
    load(page, ui)
    send_text(page, sent, "older")
    put(page, "typing", at=0, to=3)
    page.key("ArrowUp")
    assert val(page) == "typing" and caret(page) == [0, 0]


def test_a_wrapped_line_is_walked_by_rows_so_holding_up_goes_on_through_the_history(live, page, sent):
    _, ui = live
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


def test_a_big_paste_is_a_token_that_goes_out_in_full_and_a_small_one_keeps_its_lines(live, page, sent):
    _, ui = live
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
def test_a_token_is_removed_whole_by_backspace_or_delete_beside_it_or_in_it(live, page, key, where):
    _, ui = live
    load(page, ui)
    token, start = token_in(page, "a", "b")
    at = {"start": start, "inside": start + 5, "end": start + len(token)}[where]
    put(page, val(page), at=at)
    page.key(key)
    assert val(page) == "ab" and caret(page) == [1, 1]
    page.eval(prompt_js("document.execCommand('undo')"))
    assert token in val(page), "Ctrl+Z brings it back"


def test_a_selection_that_touches_a_token_takes_the_whole_token(live, page):
    _, ui = live
    load(page, ui)
    _, start = token_in(page, "a", "b")
    put(page, val(page), at=start - 1, to=start + 4)
    page.key("Backspace")
    assert val(page) == "b"


def test_a_paste_that_was_taken_out_is_not_sent_and_the_rest_is(live, page, sent):
    _, ui = live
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


def test_what_is_typed_while_a_send_is_on_its_way_stays_in_the_prompt(live, page, monkeypatch):
    w, ui = live
    calls, go = [], threading.Event()
    monkeypatch.setattr(w.ck, "submit", lambda line, attachments=(), ask=None, *a, **kw: calls.append(line) or go.wait(5) and {"type": "done"})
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


def test_an_edited_paste_goes_out_as_edited_and_an_undo_brings_a_paste_back_with_its_text(live, page, sent):
    _, ui = live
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


def test_what_reads_like_a_token_is_never_taken_for_one_and_a_token_put_back_stands_for_its_text(live, page, sent):
    w, ui = live
    w.ck._history = ["x [Pasted text #9007199254740993 +1 line]", "y [Pasted text #999999999 +1 line]"]
    load(page, ui)
    page.wait("performance.getEntriesByType('resource').some((e) => e.name.includes('/api/state'))", what="the history")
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


def test_a_text_with_a_token_cut_here_and_put_back_keeps_what_it_stands_for(live, page, sent):
    _, ui = live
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


def test_a_token_inside_a_pasted_text_stays_what_it_is_when_the_line_goes_out(live, page, sent):
    _, ui = live
    load(page, ui)
    paste(page, LOG)                                                                    # token 1
    first = val(page)
    paste(page, "look at [Pasted text #1 +11 lines] there\n" + LOG)
    page.key("Enter")
    land(sent)
    assert sent[0] == LOG + "look at [Pasted text #1 +11 lines] there\n" + LOG, "one pass: nothing of a pasted text is read as a token"
    assert first == "[Pasted text #1 +11 lines]"


def test_ctrl_r_finds_a_multi_line_entry_and_shows_it_whole_and_esc_gives_the_draft_back(live, page, sent):
    _, ui = live
    load(page, ui)
    send_text(page, sent, "echo one")
    send_text(page, sent, "first\nneedle in line two\nthird")
    send_text(page, sent, "echo two")
    put(page, "draft")
    page.key("r", mods=("ctrl",))
    page.type("needle")
    assert val(page) == "first\nneedle in line two\nthird"
    assert "needle" in page.eval("document.querySelector('.tmk-hints').textContent")
    page.key("Escape")
    assert val(page) == "draft" and page.eval("document.querySelector('.tmk-hints').textContent") == ""
    page.key("r", mods=("ctrl",))
    page.type("needle")
    page.key("Enter")
    assert val(page) == "first\nneedle in line two\nthird" and len(sent) == 3, "Enter keeps the match on the line and does not send it"
    page.key("Enter")
    land(sent, 4)
    assert sent[3] == "first\nneedle in line two\nthird"


def test_tab_completes_the_word_before_the_caret_on_its_line_and_as_it_did_on_one_line(live, page):
    w, ui = live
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


def test_ctrl_c_clears_a_multi_line_prompt_and_keeps_a_selection_for_copying(live, page):
    _, ui = live
    load(page, ui)
    put(page, "a\nb\nc")
    page.key("c", mods=("ctrl",))
    assert val(page) == "" and page.rect(".tmk-line")["h"] < 60
    put(page, "keep this", at=0, to=4)
    page.key("c", mods=("ctrl",))
    assert val(page) == "keep this", "a selection: Ctrl+C is the browser's copy"


def test_a_long_input_is_folded_in_the_transcript_and_a_short_multi_line_one_shows_its_lines(live, page):
    w, ui = live
    load(page, ui)
    w.ck._emit("input", Trust.KEYBOARD, text="two\nlines", attachments=[])
    w.ck._emit("input", Trust.KEYBOARD, text=LOG, attachments=[])
    page.wait("document.querySelectorAll('.tmk-l.in').length === 2")
    short, long = page.eval("[...document.querySelectorAll('.tmk-l.in')].map((e) => ({text: e.innerText, open: !!e.querySelector('details'), h: e.getBoundingClientRect().height}))")
    assert short["text"].replace("\n", "|") == "tmk> two|lines" and not short["open"]
    assert long["open"] and long["text"].startswith("tmk> 2024-01-01 worker-0 request failed\n2024-01-01 worker-1") and "+9 lines" in long["text"]
    assert "worker-11" not in long["text"], "the rest is one click away"
    page.click_on(".tmk-l.in summary")
    page.wait("document.querySelector('.tmk-l.in details').open")
    assert "worker-11" in page.eval("document.querySelectorAll('.tmk-l.in')[1].innerText")
    w.ck._emit("input", Trust.KEYBOARD, text="x" * 5000, attachments=[])
    page.wait("document.querySelectorAll('.tmk-l.in').length === 3")
    assert "+4700 characters" in page.eval("document.querySelectorAll('.tmk-l.in')[2].innerText")


def test_an_output_has_its_meta_line_a_fetched_page_is_folded_and_the_names_of_attachments_are_said(live, page):
    w, ui = live
    load(page, ui)
    w.ck._emit("output", text="hello", cmd="echo hello", tokens=3, seconds=0.5, record=False)
    w.ck._emit("output", text="\n".join(["line"] * 400), cmd="curl https://example.org", tokens=0, seconds=1.25, fold=True, chars=2000, record=False)
    w.ck._emit("output", text="x" * 2000, cmd="curl https://example.org/b", tokens=1, seconds=0.1, record=False)      # a long curl is folded without `fold` too
    w.ck._emit("input", Trust.KEYBOARD, text="look", attachments=["a.png", "b.txt"])
    page.wait("document.querySelectorAll('.tmk-l.out').length === 3 && document.querySelector('.tmk-l.in .tmk-att')")
    plain, folded_, long = page.eval("[...document.querySelectorAll('.tmk-l.out')].map((e) => ({text: e.innerText, fold: !!e.querySelector('details.fold:not([open])'), meta: e.querySelector('.tmk-meta')?.textContent}))")
    assert plain["text"].startswith("hello") and plain["meta"] == "echo hello \u00b7 3 tokens \u00b7 0.50 s" and not plain["fold"]
    assert folded_["fold"] and folded_["meta"] == "curl https://example.org \u00b7 0 tokens \u00b7 1.25 s" and long["fold"]
    assert "curl https://example.org \u00b7 400 lines \u00b7 2000 characters (click to show)" in folded_["text"] and "line\nline" not in folded_["text"]      # the text is one click away
    page.click_on(".tmk-l.out summary")
    page.wait("document.querySelector('.tmk-l.out details').open")
    assert "line\nline" in page.eval("document.querySelector('.tmk-l.out details pre').innerText")
    assert page.eval("document.querySelector('.tmk-l.in .tmk-att').textContent") == "  [a.png, b.txt]"


@pytest.mark.parametrize("text", [":net-allow evil.example --save", "once"])
def test_text_dragged_into_the_prompt_is_sent_as_it_is(live, page, sent, text):
    _, ui = live
    load(page, ui)
    drop(page, text)
    page.wait(prompt_js(f"l.value === {json.dumps(text)}"), what="the dropped text to land in the prompt")
    page.key("Enter")
    land(sent)
    assert sent == [text]


@pytest.mark.parametrize("bring", [drop, paste])
def test_a_dropped_or_pasted_answer_and_net_line_work_as_typed_ones_in_the_real_cockpit(live, page, bring):
    from test_net_question import FakeWeb, H

    from tmk import netaccess as NA
    w, ui = live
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

    w.ck._net_q = NA.Question(("evil.example",), app="calc")
    brought_then_sent("session")
    assert w.ck._net_q is None and any("evil.example: allowed for this session" in e.get("text", "") for e in w.ck.events())
    brought_then_sent(":net-allow evil.example")
    assert access.names() == ("evil.example",)


# ---- pictures and files, the input bar, the working clock ----------------------------------------------------------------------------------
def test_a_pasted_picture_is_a_chip_that_goes_with_the_line_and_the_limits_are_the_old_pages(live, page, monkeypatch):
    w, ui = live
    calls = []
    monkeypatch.setattr(w.ck, "submit", lambda line, attachments=(), ask=None, *a, **kw: calls.append((line, list(attachments))) or {"type": "done"})
    load(page, ui)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()
    page.eval(f"""(() => {{ const b = Uint8Array.from(atob({png!r}), (c) => c.charCodeAt(0)), dt = new DataTransfer(); dt.items.add(new File([b], '', {{type: 'image/png'}}));
      document.querySelector('.tmk-line').focus(); document.dispatchEvent(new ClipboardEvent('paste', {{clipboardData: dt, bubbles: true, cancelable: true}})); }})()""")
    page.wait("document.querySelector('.tmk-chips .chip')", what="the chip")
    assert re.fullmatch(r"pasted-\d+\.png \(1 KB\)×", page.eval("document.querySelector('.tmk-chips .chip').textContent"))
    put(page, "look at this")
    page.key("Enter")
    end = time.monotonic() + 5
    while not calls and time.monotonic() < end:
        time.sleep(0.02)
    assert calls and calls[0][0] == "look at this" and len(calls[0][1]) == 1
    page.wait("!document.querySelector('.tmk-chips .chip')", what="the chip to go with the line")
    many = "(() => { const dt = new DataTransfer(); for (let i = 0; i < 9; i++) dt.items.add(new File(['x'], `f${i}.txt`, {type: 'text/plain'})); document.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); })()"
    page.eval(many)
    page.wait("document.querySelectorAll('.tmk-chips .chip').length === 8 && document.querySelector('.tmk-log').innerText.includes('At most 8 attachments.')", what="eight chips and the word for the ninth")


def test_a_file_pasted_or_dropped_into_an_apps_window_or_field_is_not_a_prompt_attachment_but_the_prompt_and_the_desktop_take_it(live, page):
    w, ui = live
    w.ui.put_app("memo", F.counter(view=[{"type": "display", "text": "=str(n)"}, {"type": "form", "fields": [{"name": "note", "type": "text"}], "submit": {"on": "tick"}}]), "user")
    desk_page(page, ui)
    w.desk.open("memo")
    page.wait("document.querySelector('.tmk-app input[type=text]')", what="the app's field")
    chips = lambda: page.eval("document.querySelectorAll('.tmk-chips .chip').length")
    paste = "(sel) => { const dt = new DataTransfer(); dt.items.add(new File(['x'], 'a.txt', {type: 'text/plain'})); const t = sel ? document.querySelector(sel) : document.body; t.focus && t.focus(); t.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }"
    drop = "(sel) => { const dt = new DataTransfer(); dt.items.add(new File(['x'], 'd.txt', {type: 'text/plain'})); const t = sel ? document.querySelector(sel) : document.body; const e = new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true}); t.dispatchEvent(e); return e.defaultPrevented; }"
    for sel in (".tmk-app input[type=text]", ".tmk-app .blocks", ".tmk-app"):      # the app's own field, its blocks, its window
        page.eval(f"({paste})({sel!r})")
        page.eval(f"({drop})({sel!r})")
    settle(page)
    assert chips() == 0
    page.eval(f"({paste})('.tmk-line')")      # the prompt
    page.wait("document.querySelectorAll('.tmk-chips .chip').length === 1", what="the prompt's chip")
    page.eval(f"({drop})(null)")      # the empty desktop (the page's body)
    page.wait("document.querySelectorAll('.tmk-chips .chip').length === 2", what="the dropped chip")
    page.eval(f"({paste})('.tmk-console')")      # the Terminal's window
    page.wait("document.querySelectorAll('.tmk-chips .chip').length === 3", what="the Terminal's chip")
    assert page.eval(f"({drop})('.tmk-app .blocks')") is True      # a drop nobody takes is still not left to open the file in the page


def test_the_input_bar_shows_a_ghost_and_a_hint_and_right_takes_it(live, page, monkeypatch):
    _, ui = live
    monkeypatch.setattr(webui._BarAnswers, "ask", lambda self, text: {"ghost": ":apps", "hint": "the list of apps"} if text == ":ap" else {})
    load(page, ui)
    put(page, ":ap")
    page.wait("document.querySelector('.tmk-ghost').textContent === ':apps' && document.querySelector('.tmk-hints').textContent === 'the list of apps'", what="the ghost and the hint")
    page.key("a")
    settle(page)
    assert page.eval("document.querySelector('.tmk-ghost').textContent") == ""      # a letter that is not the ghost's drops it
    put(page, ":ap")
    page.wait("document.querySelector('.tmk-ghost').textContent === ':apps'")
    page.key("ArrowRight")
    assert val(page) == ":apps" and page.eval("document.querySelector('.tmk-ghost').textContent") == ""


def test_a_newer_text_cancels_the_bar_request_of_the_older_one_so_it_holds_no_connection(live, page, monkeypatch):
    _, ui = live
    release = threading.Event()
    monkeypatch.setattr(webui._BarAnswers, "ask", lambda self, text: release.wait(10) and {})      # the server holds every ask
    load(page, ui)
    page.eval("window.__bar = []; const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('/api/bar')) window.__bar.push(o.signal); return f(u, o); }")
    try:
        put(page, ":ap")
        page.wait("window.__bar.length === 1", what="the first ask")
        put(page, ":app")
        page.wait("window.__bar.length === 2", what="the second ask")
        assert page.eval("[window.__bar[0].aborted, window.__bar[1].aborted]") == [True, False]
    finally:
        release.set()


def test_the_working_clock_and_the_placeholder_stand_while_a_turn_runs_and_go_with_its_end(live, page):
    w, ui = live
    load(page, ui)
    w.ck._emit("input", Trust.KEYBOARD, text="hello", attachments=[])
    page.wait("!document.querySelector('.tmk-working').hidden && /^\\d+:\\d\\d$/.test(document.querySelector('.tmk-working-time').textContent)", what="the clock")
    assert page.eval(prompt_js("l.placeholder")).startswith("working") and page.eval("document.title").startswith("⏳")
    w.ck._emit("done", ok=True)
    page.wait("document.querySelector('.tmk-working').hidden && document.querySelector('.tmk-line').placeholder === ''", what="the clock to go")
