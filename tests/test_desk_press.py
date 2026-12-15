"""A brain presses a face (roadmap 3b): `use` words `[Label]` and `(field=v)` reach the controls of a face's page in the real desk (headless chromium, tests/cdp_page.py): the bridge clicks or
fills the real element, the face's own handlers run, and what they call or set comes back tagged with the press's token and runs at the `use`'s trust. Also what a face can and cannot do with
the token, and the leftovers of the 3a review (what the bridge measures of a control half or wholly past the left or the top, clipped by a box, or under a sticky header). The server's side of
the token (windows, epochs, counts) is in tests/test_press_security.py."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import test_desk_page as P
import web_fixtures as F
from test_desk_page import face_click, in_face, until
from test_desk_sees import box, newer, opened, wait_until
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page

from tmk import appspec, uifiles
from tmk.security import Trust

world, browser, page, live, face_page = F.world, F.browser, F.page, F.live, P.face_page      # the fixtures
pytestmark = F.MARKS

FRAME = ".tmk-app iframe.face"
# a small shop: a field (`input` sets `draft`), a select, Add (counts) and Save (keeps the draft); fluid, so it fits a window of 30x12 characters too. The face keeps the press message it was sent.
SHOP = {"title": "Shop", "window": {"w": 520, "h": 300}, "state": {"n": 0, "draft": "", "saved": "", "color": ""},
        "on": {"add": {"do": [{"set": {"n": "=n + 1"}}]}, "save": {"do": [{"set": {"saved": "=draft"}}]}, "pick": {"args": ["value"], "do": [{"set": {"color": "=value"}}]}, "ship": {"do": [{"run": "echo shipped"}]}},
        "face": "<style>body{margin:0;font:13px sans-serif}input,select{width:100%;box-sizing:border-box}button{margin:2px}h1{font-size:14px;margin:2px}p{margin:0}</style>"
                "<h1>Shop</h1><input id=who aria-label=name><select id=color aria-label=color data-call=pick><option value=''>-<option>red<option>blue</select>"
                "<button id=add data-call=add>Add</button><button id=save data-call=save>Save</button><button id=off disabled>Off</button><button id=ship data-call=ship>Ship</button><p id=count></p><p id=saved></p>"
                "<script>const $=id=>document.getElementById(id);tmk.on(s=>{$('count').textContent=s.n+(s.n===1?' item':' items');$('saved').textContent=(s.saved?'saved '+s.saved:'')+(s.color?' in '+s.color:'')});"
                "$('who').addEventListener('input',e=>tmk.set({draft:e.target.value}));"
                "addEventListener('message',e=>{if(e.data&&e.data.tmk==='press')window.__press=e.data});</script>"}


def state(w, name="shop"):
    return w.desk._named(name).inst.state


def using(w, *lines, name="shop", trust=Trust.MODEL):
    with w.desk.using(name, trust, time.sleep) as use:
        got = appspec.play_lines(use, list(lines), use.wait)
    return got, use      # (`use.state` is what the test window held: a use works a copy, and the person's own window is never touched)


def shop(w, ui, page, app=SHOP, name="shop", size=(1100, 900)):
    w.ui.put_app(name, app, "user")
    desk_page(page, ui, size)
    wid = opened(page, w, name)
    return wid, newer(w, name, None)


TICKS = {"title": "Ticks", "window": {"w": 420, "h": 260}, "state": {"a": "", "b": ""},
         "face": "<style>body{margin:0;font:13px sans-serif}input{display:block;width:100%;box-sizing:border-box}</style>"
                 "<input id=a aria-label='Done today'><input id=b aria-label='Done today'><input id=c aria-label='New habit'>"
                 "<script>for (const k of 'ab') document.getElementById(k).addEventListener('input', e => tmk.set({[k]: e.target.value}));</script>"}


def test_fields_with_the_same_label_are_told_apart_by_their_number_as_buttons_are(live, page):
    w, ui = live
    shop(w, ui, page, app=TICKS, name="ticks")
    got, use = using(w, "(Done today #2=on)", "(done today #1=yes) | ~ Done today", name="ticks")
    assert got[2] == [], got
    assert use.state["a"] == "yes" and use.state["b"] == "on" and state(w, "ticks") == {"a": "", "b": ""}      # the first and the second, in the order of the face
    (_, _, wrong), _ = using(w, "(Done today=1)", "(Done today #3=1)", "(New habit #2=1)", "(Nothing #1=1)", name="ticks")
    assert "there are 2 fields with the name 'Done today': write (Done today #1=...) to (Done today #2=...)" in wrong[0]
    assert "there are only 2 fields named 'Done today' in the face: (Done today #1=...) to (Done today #2=...)" in wrong[1]
    assert "there is only 1 field named 'New habit' in the face: write (New habit=...)" in wrong[2] and "has no field 'Nothing'" in wrong[3]


def test_a_size_asked_just_after_the_size_the_window_has_is_the_size_it_gets(live, page):
    """3e: `{size CxR}` of the window's own size, then a taller one at once: the room of the second was worked out from the state of the window that the first had set and from
    the page as it still was, so it was a part of a row short (`{size 40x20}` got 40x19, then 40x19 got 40x18). Both measures come from the page now."""
    w, ui = live
    _, first = shop(w, ui, page, size=(1280, 800))
    own = f"{{size {first['cols']}x{first['rows']}}}"
    for ask in ("{size 40x20}", "{size 40x19}", "{size 40x18}", "{size 70x25}"):
        (right, of, wrong), _ = using(w, own, ask + " | fits")
        assert (right, of, wrong) == (1, 1, []), (ask, wrong)


def test_a_brain_presses_buttons_and_fills_a_field_of_a_face_at_two_sizes_and_the_users_size_comes_back(live, page):
    w, ui = live
    wid, first = shop(w, ui, page)
    mine = box(page, wid)
    (right, of, wrong), use = using(w, "{size 70x25} | fits", "[Add] | ~ 1 item", "(name=milk) | [Save] | ~ milk", "{size 30x12} | fits")
    assert (right, of, wrong) == (4, 4, []), wrong
    assert use.state["n"] == 1 and use.state["saved"] == "milk" and use.state["draft"] == "milk" and state(w)["n"] == 0      # the face's own handlers ran, and the field has what it was given
    assert wait_until(lambda: box(page, wid) == mine, 5)      # the user's size, in pixels
    assert wait_until(lambda: (r := w.desk.seen("shop")[0]) is not None and (r["cols"], r["rows"]) == (first["cols"], first["rows"]), 5)
    assert not [e for e in page.errors if e]


def test_a_select_is_picked_by_its_text_or_value_and_what_a_press_changed_is_read_by_the_next_word(live, page):
    w, ui = live
    shop(w, ui, page)
    (right, of, wrong), use = using(w, "(color=blue) | ~ in blue", "[Add] [Add] | ~ 2 items")
    assert (right, of, wrong) == (2, 2, []) and use.state["color"] == "blue" and use.state["n"] == 2
    (_, _, wrong), use = using(w, "(color=green)")      # (each use starts from the person's state, which none of them changed)
    assert "has no option" in wrong[0] and '"red"' in wrong[0] and use.state["color"] == "", wrong
    (_, _, wrong), use = using(w, "[Add]")      # it says what changed when no line has an expected side
    assert wrong == [] and use.state["n"] == 1 and state(w)["n"] == 0


def test_a_press_that_cannot_be_made_fails_with_its_reason_and_changes_nothing(live, page):
    w, ui = live
    shop(w, ui, page)
    (_, _, wrong), _ = using(w, "[Nowhere]", "[Off]", "(nothing=1)", "[Add #2]", "(name)")
    reasons = [x.split(": ", 1)[1] for x in wrong]
    assert "no button 'Nowhere'" in reasons[0] and '"Add"' in reasons[0], reasons      # what there is to press
    assert "was not pressed: it is disabled" in reasons[1], reasons      # the page's own check, at the moment of the press
    assert "no field 'nothing'" in reasons[2] and "only 1 button named 'Add'" in reasons[3] and "is not field=value" in reasons[4], reasons
    assert state(w)["n"] == 0


def test_a_control_a_window_cuts_or_a_box_covers_is_not_pressed_and_says_why(live, page):
    w, ui = live
    pad = {"title": "Pad", "window": {"w": 520, "h": 300}, "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}},
           "face": "<style>body{margin:0;overflow:hidden}#wide{width:400px}#save{position:absolute;left:10px;top:80px;width:120px;height:30px}"
                   "#box{display:none;position:absolute;left:0;top:70px;width:200px;height:60px;background:#444}@media (max-width:330px){#box{display:block}}</style>"
                   "<h1>Pad</h1><button id=wide data-call=inc>Reset the whole board</button><button id=save data-call=inc>Save</button><div id=box></div>"}
    shop(w, ui, page, pad, "pad")
    (right, of, wrong), use = using(w, "[Save] | ~ Pad", "{size 30x12}", "[Reset the whole board]", "[Save]", name="pad")
    assert (right, of) == (1, 1) and len(wrong) == 2, wrong
    assert "cut by the window edge" in wrong[0] and "px past the right" in wrong[0] and "face.2" in wrong[0], wrong
    assert "covered (by div#box)" in wrong[1] and "face.3" in wrong[1], wrong
    assert use.state["n"] == 1      # only the first, at the full size, did anything


def test_a_call_a_handler_makes_later_than_the_press_is_no_press_and_needs_a_real_click(live, page):
    w, ui = live
    app = {**SHOP, "face": SHOP["face"].replace("</script>", "$('add').addEventListener('click',()=>setTimeout(()=>tmk.call('add'),0));</script>")}
    shop(w, ui, page, app)
    (_, _, wrong), use = using(w, "[Add]", "[Add]")      # each click calls once at once (data-call) and once from a timer
    assert wrong == []
    page.pump(0.6)
    assert use.state["n"] == 2 and state(w)["n"] == 0      # the timers' calls came after the dispatch: no token, no gesture


def test_a_press_runs_at_the_trust_of_the_use_and_what_the_app_asks_for_is_named_never_made_at_the_keyboard(live, page):
    w, ui = live
    shop(w, ui, page)
    inst = w.desk._named("shop").inst
    assert inst.trust == Trust.LOCAL      # the user's own app: a click of the user's would ask at this trust
    (_, _, wrong), use = using(w, "[Ship]")
    assert wrong == [] and appspec.did(use.named) == ["run echo shipped"] and [e.trust for e in use.named] == [Trust.MODEL]      # the turn's, never the user's own
    assert use.trust == Trust.MODEL and inst.trust == Trust.LOCAL      # the test window was lowered with it; the person's was not
    (_, _, wrong), use = using(w, "[Ship]", "(name=text from the web)", trust=Trust.WEB)
    assert wrong == [] and [e.trust for e in use.named] == [Trust.WEB] and use.trust == Trust.WEB and inst.trust == Trust.LOCAL      # a turn at web trust stays there, field and all      # a turn at web trust stays there, field and all


def test_a_face_cannot_make_a_call_of_its_own_with_a_made_up_old_or_borrowed_token_and_a_real_click_still_calls(face_page, live):
    page = face_page
    w, ui = live
    shop(w, ui, page)
    until(page, "the face's script", lambda: in_face(page, "document.getElementById('add') !== null"))
    page.eval("window.__calls = 0; window.__sets = 0; const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('desk_call')) window.__calls++; if (String(u).includes('desk_set')) window.__sets++; return f(u, o); };")
    forge = lambda token: in_face(page, "parent.postMessage({tmk: 'call', name: 'add', values: {}, press: " + token + ", doc: location.pathname.split('/').pop()}, '*') || 1")      
    in_face(page, "tmk.call('add'), 1")      # a call with no press and no real click
    assert forge("'made-up-token'") == 1 and forge("undefined") == 1 and forge("null") == 1
    page.pump(0.5)
    assert page.eval("window.__calls") == 0 and state(w)["n"] == 0      # none of them was sent: the first has no gesture, the others a tag that is not a press of this page
    with w.desk.using("shop", Trust.MODEL, time.sleep) as use:
        wrong = appspec.play_lines(use, ["[Add]"], use.wait)[2]
        old = in_face(page, "window.__press.token")      # (the page of the test window got the press; its frame goes with the window)
    assert wrong == [] and use.state["n"] == 1 and isinstance(old, str) and len(old) > 10
    until(page, "the test window's frame gone", lambda: page.eval("document.querySelectorAll('iframe.face').length") == 1)
    calls = page.eval("window.__calls")
    assert forge(repr(old)) == 1 and in_face(page, "parent.postMessage({tmk: 'set', values: {draft: 'late'}, n: 99, press: " + repr(old) + ", doc: location.pathname.split('/').pop()}, '*') || 1") == 1
    page.pump(0.5)
    assert page.eval("window.__calls") == calls and use.state["n"] == 1 and state(w)["n"] == 0      # the press is over: its token is no more to the page than a made-up one (a late set is only an ordinary set, with no lowered trust)
    face_click(page, "#add")      # a real click is still the user's own hand
    until(page, "the click's call", lambda: state(w)["n"] == 1)
    assert page.eval("window.__calls") == calls + 1


def test_a_token_of_an_earlier_document_is_no_press_of_the_one_that_replaced_it(face_page, live):
    page = face_page
    w, ui = live
    shop(w, ui, page)
    until(page, "the face's script", lambda: in_face(page, "document.getElementById('add') !== null"))
    using(w, "[Add]")
    old = in_face(page, "window.__press.token")
    w.desk.put_app("shop", {**SHOP, "face": SHOP["face"] + "<i id=v2></i>"}, "user")      # the face changes: a new document
    until(page, "the new document", lambda: in_face(page, "document.getElementById('v2') !== null"))
    page.eval("window.__calls = 0; const f = window.fetch; window.fetch = (u, o) => { if (String(u).includes('desk_call')) window.__calls++; return f(u, o); };")
    in_face(page, "parent.postMessage({tmk: 'call', name: 'add', values: {}, press: " + repr(old) + ", doc: location.pathname.split('/').pop()}, '*') || 1")
    page.pump(0.5)
    assert page.eval("window.__calls") == 0, "the new document sent a call tagged with the old press's token"


def test_with_two_desk_pages_open_a_press_is_carried_out_by_one_of_them_once(live, browser, page):
    """Two tabs show the same desk: the press goes to the page whose report it was found in, and the other tab neither clicks nor answers (it had no face loaded, or another width)."""
    w, ui = live
    pages, drew = set(), w.desk.drew
    w.desk.drew = lambda win, rev, report: (pages.add(report.get("page")), drew(win, rev, report))[1]
    wid, _ = shop(w, ui, page)
    other = browser.page()
    try:
        desk_page(other, ui, (700, 600))      # (a narrower window: its measure is not the first one's)
        other.wait(f"document.querySelector('#win-tmk-{wid} iframe.face')", what="the window in the other page")
        assert wait_until(lambda: len(pages - {None}) == 2, 5), pages      # both pages draw the face and report it
        counts = []
        for _ in range(3):
            (_, _, wrong), use = using(w, "[Add] | ~ item")
            assert wrong == [], wrong
            counts.append(use.state["n"])
        page.pump(0.6)
        other.pump(0.6)
        assert counts == [1, 1, 1] and state(w)["n"] == 0, counts      # once for each press, not once for each page
        assert not [e for e in other.errors if e]
    finally:
        browser.drop(other)


def test_a_control_in_a_disabled_fieldset_or_a_read_only_field_is_not_pressed_and_a_skip_link_put_off_the_page_is_not_reported_cut(live, page):
    w, ui = live
    app = {**SHOP, "face": SHOP["face"].replace("<button id=off", "<fieldset disabled><button id=nest data-call=add>Nested</button></fieldset><input id=ro readonly aria-label=locked value=fixed><a href='#x' style='margin-left:-9999px'>Skip to content</a><button id=off")}
    shop(w, ui, page, app)
    (_, _, wrong), use = using(w, "[Nested]", "(locked=free)", "[Add]")
    reasons = [x.split(": ", 1)[1] for x in wrong]
    assert len(reasons) == 2 and "it is disabled" in reasons[0] and "it is read-only" in reasons[1], reasons
    assert use.state["n"] == 1      # the nested one did not count; the plain one did
    got = {c["l"]: c["p"] for c in w.desk.seen("shop")[0]["face"]["controls"]}
    assert got["Skip to content"] == [], got


# ---- what the bridge measures (the 3a review's leftovers) ------------------------------------------------------------------------------------
def put(w, name, face, replace=False):
    defn = {"title": name.title(), "window": {"w": 520, "h": 300}, "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}}, "face": face}
    (w.desk if replace else w.ui).put_app(name, defn, "user")


def problems_of(w, name, before=None):
    r = newer(w, name, before)
    return r, {c["l"]: c["p"] for c in r["face"]["controls"]}, uifiles.layout(r, w.desk.seen(name)[1])


def test_a_button_half_past_the_left_or_the_top_and_one_a_box_clips_are_reported(live, page):
    w, ui = live
    put(w, "edges", "<style>body{margin:0}button{display:block;width:100px;height:30px}</style><div style='height:40px'>top</div>"
                    "<button style='margin-left:-40px'>Left</button><button>Up</button>"
                    "<div style='width:60px;overflow:hidden'><button style='width:120px'>Boxed</button></div><button>Fine</button>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "edges")
    _, got, here = problems_of(w, "edges")
    assert got["Left"] == [["cut", "22 px past the left"]], here      # (the page's own 18 px edge, and 40 more to the left)
    assert got["Up"] == [] and got["Fine"] == [], here      # (the top one is its own test, below)
    assert ["clipped", "div, overflow hidden"] in got["Boxed"], here
    assert "22 px past the left" in here and "clipped by an ancestor (div, overflow hidden)" in here


def test_a_button_half_past_the_top_is_cut(live, page):
    w, ui = live
    put(w, "top", "<style>body{margin:0}button{width:100px;height:30px;position:relative;top:-25px}</style><button>Half</button><button style='top:0'>Fine</button>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "top")
    _, got, here = problems_of(w, "top")
    assert got["Half"] and got["Half"][0][0] == "cut" and "px past the top" in got["Half"][0][1] and got["Fine"] == [], here


def test_a_row_wider_than_its_window_that_overflows_to_the_left_has_its_controls_there_reported_and_what_is_put_off_the_page_on_purpose_is_not(live, page):
    w, ui = live
    put(w, "flip", "<style>body{margin:0}.row{display:flex;justify-content:flex-end}.row button{flex:none;width:300px;height:30px}#drawer{position:fixed;top:60px;left:0;width:200px;height:30px;transform:translateX(-100%)}"
                   "#skip{position:absolute;left:-9999px;top:100px}</style><div class=row><button>First</button><button>Second</button><button>Third</button></div>"
                   "<button id=drawer>Drawer</button><a id=skip href='#x'>Skip to content</a>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "flip")
    first = newer(w, "flip", None)
    page.eval(f"document.querySelector('{FRAME}').style.width = '400px'")      # 900 px of buttons in 400
    newer(w, "flip", first)
    assert wait_until(lambda: abs(w.desk.seen("flip")[0]["face"]["w"] - 400) <= 1, 5)
    _, got, here = problems_of(w, "flip", first)
    assert got["First"] and got["First"][0][0] == "cut" and "px past the left" in got["First"][0][1], here      # wholly out, and no scroll reaches it
    assert got["Second"] and "px past the left" in got["Second"][0][1] and got["Third"] == [], here      # half of this one is out; the one in sight is not
    assert got["Drawer"] == [] and got["Skip to content"] == [], here      # a drawer put off on purpose, a skip link too


def test_a_control_in_a_scroller_that_itself_sits_past_the_edge_is_cut_and_one_a_list_has_scrolled_away_is_not(live, page):
    w, ui = live
    put(w, "scroller", "<style>body{margin:0}#list{width:200px;height:60px;overflow-x:auto;white-space:nowrap}#list button{width:80px}#list button+button{margin-left:200px}#at{position:relative;margin-left:-100px;width:300px;overflow-x:auto}"
                       "#at button{width:80px}</style><div id=list><button>A</button><button>B</button></div><div id=at><button>Inside</button><span style='display:inline-block;width:400px'></span></div>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "scroller")
    _, got, here = problems_of(w, "scroller")
    assert got["B"] == [] and got["A"] == [], here      # B is past the scroller's room: out of sight, but a scroll away
    assert got["Inside"] and got["Inside"][0][0] == "cut" and "px past the left" in got["Inside"][0][1], here      # the scroller is past the edge: so is what it shows


def test_text_that_an_ellipsis_or_a_clamp_cuts_on_purpose_is_excused_only_in_its_own_way(live, page):
    w, ui = live
    put(w, "dots", "<style>body{margin:0}button{display:block;width:90px;white-space:normal}.e{display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;width:60px}"
                   ".ev{display:block;overflow:hidden;text-overflow:ellipsis;width:60px;height:12px;line-height:12px}"
                   ".c{overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:1;width:60px}.cx{overflow:hidden;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;width:60px;height:24px;line-height:12px}</style>"
                   "<button><span class=e>An ellipsis cuts this on purpose</span></button>"
                   "<button><span class=ev>It wraps in three lines, and an ellipsis does not help</span></button>"
                   "<button><span class=c>A clamp cuts the lines of this on purpose, and the page knows it</span></button>"
                   "<button><span class=cx>Supercalifragilisticexpialidocious word</span></button>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "dots")
    r, _, here = problems_of(w, "dots")
    ps = [c["p"] for c in r["face"]["controls"] if c["k"] == "button"]
    assert ps[0] == [] and ps[2] == [], here      # on purpose, each its own way
    assert ps[1] and ps[1][0][0] == "text" and "has 12" in ps[1][0][1], here      # an ellipsis says nothing of the height of its box
    assert ps[3] and ps[3][0][0] == "text" and "has 60" in ps[3][0][1], here      # nor a clamp of the width of its box


def test_a_scroll_in_the_face_is_measured_again_so_what_a_sticky_header_covers_is_said(face_page, live):
    page = face_page
    w, ui = live
    put(w, "sticky", "<style>body{margin:0}#h{position:sticky;top:0;height:40px;background:#444;z-index:2}.pad{height:60px}button{width:100px;height:30px}.tail{height:1500px}</style>"
                     "<div id=h>header</div><div class=pad></div><button>Under</button><div class=tail></div>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "sticky")
    first, got, here = problems_of(w, "sticky")
    assert got["Under"] == [], here
    assert in_face(page, "scrollTo(0, 130), scrollY") == 130      # the page scrolls: the header stays, the button goes under it
    _, got, here = problems_of(w, "sticky", first)
    assert got["Under"] and got["Under"][0][0] == "covered" and "div#h" in got["Under"][0][1], here
