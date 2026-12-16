"""What the bridge says of faces that are not made to be wrong (headless chromium, tests/cdp_page.py): the reference face of the gui-app skill at a normal size and a narrow one
with its list scrolled, a wrapped link, a drawer put off the page, an ellipsis, a slider, a page wider than its window under the base CSS; a long id; and a document that was replaced
(the old one is still running until the new one loads: what it says of itself and its page is not taken)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import test_desk_page as P
import web_fixtures as F
from test_desk_page import in_face, until
from test_desk_sees import newer, opened, wait_until
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page

from tmk import uifiles

world, browser, page, live, face_page = F.world, F.browser, F.page, F.live, P.face_page      # the fixtures
pytestmark = F.MARKS

REF = Path(__file__).parent.parent / "packs" / "skills" / "gui-app" / "ref" / "reminders"
FRAME = ".tmk-app iframe.face"


def put(w, name, face, replace=False):
    """An app with this face; `replace`: over one that is open (the desktop changes its window)."""
    defn = {"title": name.title(), "window": {"w": 520, "h": 300}, "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}}, "face": face}
    (w.desk if replace else w.ui).put_app(name, defn, "user")


def width(page, px, w, name, before):
    """The frame as wide as `px` (the window of the user is wider): the report of that width."""
    page.eval(f"document.querySelector('{FRAME}').style.width = '{px}px'")
    newer(w, name, before)
    assert wait_until(lambda: (r := w.desk.seen(name)[0]) is not None and abs(r["face"]["w"] - px) <= 1, 5), w.desk.seen(name)[0]["face"]["w"]
    return w.desk.seen(name)[0]


def test_the_reference_face_of_the_gui_app_skill_has_no_false_problem_wide_scrolled_or_narrow(face_page, live):
    page = face_page
    w, ui = live
    defn = json.loads((REF / "app.json").read_text())
    defn["state"]["items"] = [[str(i), f"Reminder number {i} with a few words", "Today", 0] for i in range(40)]
    w.ui.put_app("reminders", {**defn, "face": (REF / "face.html").read_text()}, "user")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "reminders")
    first = newer(w, "reminders", None)
    assert uifiles.problems(first) == [], uifiles.layout(first, w.desk.seen("reminders")[1])
    until(page, "the list", lambda: in_face(page, "document.getElementById('list').scrollHeight > document.getElementById('list').clientHeight + 100"))
    assert in_face(page, "document.getElementById('list').scrollTop = 600, document.getElementById('list').scrollTop") > 100      # scrolled: the rows above are out of sight
    wide = width(page, 600, w, "reminders", first)
    assert uifiles.problems(wide) == [], uifiles.layout(wide, w.desk.seen("reminders")[1])
    narrow = width(page, 300, w, "reminders", wide)
    assert uifiles.problems(narrow) == [], uifiles.layout(narrow, w.desk.seen("reminders")[1])


def report_of(w, name, before=None):
    r = newer(w, name, before)
    return r, uifiles.problems(r), uifiles.layout(r, w.desk.seen(name)[1])


def test_an_inline_link_that_wraps_over_two_lines_is_not_covered_by_the_paragraph_around_it(live, page):
    w, ui = live
    # the link starts at the end of the first line and ends at the start of the second: the middle of the box around both is in the gap, where the paragraph is
    put(w, "wrap", '<p style="width:150px;margin:0;font-size:14px">xxxxxxxxxx <a href="#more" id=l>aa bbbbbbbbbbbbbbbbbbbbbbbb</a></p>')
    desk_page(page, ui, (1100, 900))
    opened(page, w, "wrap")
    r, bad, here = report_of(w, "wrap")
    link = next(c for c in r["face"]["controls"] if c["k"] == "link")
    assert link["h"] > 20 and bad == [], here      # two lines tall, and nothing wrong with it


def test_a_long_id_in_a_problem_still_gives_a_report(live, page):
    w, ui = live
    long = "an-id-of-more-than-sixty-characters-that-names-the-box-over-the-button-" + "x" * 40
    put(w, "ids", f'<style>body{{margin:0}}#over{{position:absolute;left:0;top:0;width:200px;height:60px;background:#444}}#go{{width:100px;height:30px}}</style><button id=go data-call=inc>Go</button><div id="{long}"></div>'.replace("#over", f"#{long}"))
    desk_page(page, ui, (1100, 900))
    opened(page, w, "ids")
    r, bad, here = report_of(w, "ids")
    assert any("covered (by div#an-id-of-more" in x for x in bad), here      # the report is there, its detail cut to what a report holds
    assert max(len(d) for c in r["face"]["controls"] for _, d in c["p"]) <= uifiles.FACE_DETAIL


def test_what_a_page_puts_off_the_page_on_purpose_or_cuts_with_dots_is_no_problem_and_a_page_wider_than_its_window_is(live, page):
    w, ui = live
    put(w, "calm", '<nav style="position:fixed;left:0;top:0;width:200px;transform:translateX(-100%)"><button data-call=inc>Menu item</button></nav>'
                   '<a href="#main" style="position:absolute;left:-9999px">Skip to content</a>'
                   '<div class=cut style="width:60px" id=dots>a text that is too long for its box</div>'
                   '<h1 class=cut style="width:60px">a heading that is too long for its box</h1>'
                   '<div style="display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;width:80px;height:2.9em">a clamp of words that goes over two lines for sure and more</div>'
                   '<tmk-slider bind=n min=0 max=100 readout></tmk-slider><button id=go data-call=inc>Go</button>')
    put(w, "wide", '<div style="width:900px;height:20px;background:#444"></div><button data-call=inc>Go</button>')      # the base CSS: the body scrolls, the page is wider than the window
    desk_page(page, ui, (1100, 900))
    opened(page, w, "calm")
    r, bad, here = report_of(w, "calm")
    kinds = [c["k"] for c in r["face"]["controls"]]
    assert bad == [] and "tmk-slider" in kinds and "link" in kinds and kinds.count("button") == 2, here
    opened(page, w, "wide")
    r, bad, here = report_of(w, "wide")
    assert bad and "px wider than the window" in bad[0], here      # nothing is cut in a body that scrolls, and a brain still hears that the page runs out of its window


def test_the_old_document_of_a_replaced_face_is_not_believed_while_the_new_one_loads(face_page, live):
    page = face_page
    w, ui = live
    put(w, "pad", "<h1 id=v1>one</h1><button id=go data-call=inc>Go</button>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "pad")
    good = newer(w, "pad", None)
    log = []
    drew = w.desk.drew
    w.desk.drew = lambda win, rev, report: (log.append((rev, report)), drew(win, rev, report))[1]
    until(page, "the face's script", lambda: in_face(page, "document.getElementById('v1') !== null"))
    # the old document forges, as fast as it can, a measure for each frame that the new one may be (what a guess of the revision and a copy of its own id can make), and a `ready`
    forge = ("(() => { const id = location.pathname.split('/').pop(); window.__states = 0; window.__rounds = 0; addEventListener('message', (e) => { if (e.data && e.data.tmk === 'state') window.__states++; });"
             f"setInterval(() => {{ window.__rounds++; for (let r = {good['rev']}; r < {good['rev'] + 40}; r++) for (const doc of [undefined, id, '', null]) {{ const m = {{ tmk: 'seen', rev: r, w: innerWidth, h: innerHeight, sw: innerWidth, sh: innerHeight, text: 'FORGED', controls: [], errors: [] }};"
             "if (doc !== undefined) m.doc = doc; parent.postMessage(m, '*'); } parent.postMessage({ tmk: 'ready' }, '*'); parent.postMessage({ tmk: 'ready', doc: id }, '*'); }, 1); return 1; })()")
    assert in_face(page, forge) == 1
    until(page, "the old document to be forging", lambda: in_face(page, "window.__rounds") > 20)
    put(w, "pad", "<h1 id=v2>two</h1><button id=go data-call=inc>Go</button>", replace=True)      # replaced: the page loads a new document, and the old one runs on until it has
    until(page, "the new document", lambda: in_face(page, "document.getElementById('v2') !== null"))
    until(page, "the new document's own measure", lambda: any(rev > good["rev"] and "two" in json.dumps(r) for rev, r in log))
    mine = newer(w, "pad", good)
    forged = [(rev, r) for rev, r in log if rev > good["rev"] and "FORGED" in json.dumps(r)]      # (the old document may say what it likes of the frame that it is a document of: that one is `good["rev"]`)
    assert forged == [] and "FORGED" not in json.dumps(mine), forged[:1]      # none for the frame of the new document reached the server, none is stored
    assert "two" in mine["face"]["text"]      # and the new document's own measure did


def test_a_ready_that_is_not_of_the_current_document_is_ignored(face_page, live):
    page = face_page
    w, ui = live
    put(w, "pad", "<h1 id=v1>one</h1>")
    desk_page(page, ui, (1100, 900))
    opened(page, w, "pad")
    newer(w, "pad", None)
    until(page, "the face's script", lambda: in_face(page, "document.getElementById('v1') !== null"))
    in_face(page, "(() => { window.__states = 0; addEventListener('message', (e) => { if (e.data && e.data.tmk === 'state') window.__states++; }); return 1; })()")
    for doc in ("undefined", '""', "null", "'x'", "1"):
        in_face(page, f"parent.postMessage({{ tmk: 'ready', doc: {doc} }}, '*') || 1")
    in_face(page, "parent.postMessage({ tmk: 'ready' }, '*') || 1")
    own = "parent.postMessage({ tmk: 'ready', doc: location.pathname.split('/').pop() }, '*') || 1"
    in_face(page, own)      # (messages are handled in the order they were sent: when the state of this one is in, the six before it have been handled)
    until(page, "the state of a ready of its own", lambda: in_face(page, "window.__states") >= 1)
    in_face(page, own)
    until(page, "the state of a second ready of its own", lambda: in_face(page, "window.__states") >= 2)
    assert in_face(page, "window.__states") == 2      # none of the six, that the page does not believe, was answered with the state
