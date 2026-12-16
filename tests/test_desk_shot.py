"""A brain looks at the desk (`use NAME {shot}`): tmk photographs its own desktop in a headless chromium copy (tmk/shot.py) that is a reader, never a second user. The guard that makes it one
(tmk/webui.py: a request with a viewer's token may read, and ask for a face's document, and nothing else) is tested on a real WebUI; the picture in the real page, further down."""
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import test_webui_desktop
import web_fixtures as F
from test_cockpit import FakeBrain, reply
from test_desk_sees import box, newer, opened, wait_until
from test_desk_sees_face import PAD
from test_webui import home, post, req  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page

from tmk import shot, webui
from tmk.security import Trust

world, browser, page = F.world, F.browser, F.page      # the fixtures (`world` is the one that `site` is built on)
site = test_webui_desktop.site
web = F.MARKS      # a test of the real page


def viewer(ui, token):
    return {"X-TMK-Viewer": token}


def test_a_viewer_reads_and_asks_for_a_faces_document_and_every_other_post_is_not_carried_out(site):
    w, ui = site
    with ui.viewing() as v:
        assert req(ui, "GET", "/api/desk", headers=viewer(ui, v))[0] == 200
        for path, body in (("desk_scene", {}), ("desk_focus", {"win": "w1"}), ("desk_open", {"name": "x"}), ("desk_size", {"win": "w1", "cols": 9, "rows": 9}),
                           ("desk_close", {"win": "w1"}), ("submit", {"line": "echo hi"}), ("desk_drew", {}), ("desk_seen", {})):
            status, _, body = post(ui, path, body, headers=viewer(ui, v))
            assert status == 200 and body == {"ok": True, "viewer": "only reads"}, (path, status, body)      # (said as done: the copy's page shows no error)
        assert w.desk.scene_view() is None and w.desk.last_used() == ""      # none of it reached the desktop
        assert post(ui, "desk_face", {"win": "w404"}, headers=viewer(ui, v))[0] == 404      # (allowed: the window is not there, which is its own answer)
    assert post(ui, "desk_face", {"win": "w404"}, headers=viewer(ui, v))[0] == 403      # the viewer's time is over: its token is no more
    assert req(ui, "GET", "/api/desk", headers=viewer(ui, "made-up"))[0] == 403
    assert post(ui, "desk_focus", {"win": "w404"})[0] != 403      # the person's own request is as before (no header)


def test_a_viewer_is_no_page_that_draws(site):
    w, ui = site
    before = w.desk._draws
    with ui.viewing():
        client = ui._add_client(viewer=True)
        assert w.desk._draws == before
        ui._drop_client(client)
    assert w.desk._draws == before


# ---- the picture, in the real page (headless chromium) -----------------------------------------------------------------------------------------------------------------
def marked(fn):
    for mark in web:
        fn = mark(fn)
    return fn


def size_of(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", png[16:24])


def use(*lines):
    return {"kind": "use", "name": "pad", "do": list(lines)}


@pytest.fixture
def eyes(world):
    """A desktop on a real WebUI whose one brain can look at images (`vision`) and answers what it is told to."""
    brain = FakeBrain("eyes", [], vision=True)
    w = world(brain)
    ui = webui.WebUI(w.ck, port=0)
    ui.heartbeat = 0.5
    ui.start()
    yield w, ui, brain
    ui.stop()


def trust_of_picture(w):
    """The trust the prompts count the answer of the use as."""
    return next(t for _, text, t in reversed(w.ck._recent) if text.startswith("use pad:"))


def looked(w, brain, page, ui, *lines, web=False, vision=True):
    """The person's page has the face open; the brain `use`s it with `lines` and then says it is done: (the pictures the second question carried, the output of the use)."""
    w.ui.put_app("pad", PAD, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "pad")
    if web:      # another window is made of web text: the desktop in the picture holds it (an app web text shaped has no face, and a `use` of it is held)
        w.ui.put_app("webby", {"title": "Webby", "view": [{"type": "text", "text": "from the web"}]}, "user", web=True)
        w.desk.open("webby")
        page.wait("document.querySelectorAll('.tmk-app').length >= 2", what="the second window")
    wait_until(lambda: w.desk.scene_view(), 5)
    brain.vision = vision
    brain.replies = [reply(use(*lines)), reply(say="done")]
    w.ck.submit("look at the pad")
    return wid, list(brain.calls[-1][2]), trust_of_picture(w), brain.calls[-1][1]


@marked
def test_a_brain_that_sees_gets_the_window_and_a_control_as_pictures_of_their_size_and_the_persons_page_is_as_it_was(eyes, page):
    w, ui, brain = eyes
    w.ui.put_app("pad", PAD, "user")
    desk_page(page, ui, (1100, 900))
    wid = opened(page, w, "pad")
    mine = box(page, wid)
    focus = page.eval("document.activeElement.className")
    assert wait_until(lambda: w.desk.scene_view(), 5)
    scene = w.desk.scene_view()
    save = next(c for c in newer(w, "pad", None)["face"]["controls"] if c["l"] == "Save")
    lines = ["{shot}", "{shot [Save]}"]
    brain.replies = [reply(use(*lines)), reply(say="done")]
    w.ck.submit("look at the pad")
    pics = [a for a in brain.calls[1][2] if a.mime == "image/png"]
    assert [a.name.startswith("shot-") for a in pics] == [True, True], brain.calls[1][2]
    assert size_of(pics[0].data) == (int(mine[2][:-2]), int(mine[3][:-2]))      # the test window is as big as the person's: the app's own size
    assert size_of(pics[1].data) == (round(save["w"]), round(save["h"]))      # the button's box, from the layout
    assert trust_of_picture(w) == Trust.MODEL      # (the brain's own level: the window is the person's, so it lowers nothing)
    # the copy only read: one page has a scene still (the person's), the focus and the windows are theirs, and the window stayed as the person had it
    after = w.desk.scene_view()
    assert after["pages"] == scene["pages"] == 1 and after["page"] == scene["page"] and after["focused"] == scene["focused"]
    assert page.eval("document.activeElement.className") == focus and box(page, wid) == mine
    assert wait_until(lambda: [x["id"] for x in w.desk.scene_view()["wins"]] == [x["id"] for x in scene["wins"]], 5)      # (the test window came and went; the person's windows are the same)


@marked
def test_a_picture_of_the_whole_desk_is_the_size_of_the_persons_page_and_a_window_of_web_text_in_it_says_so(eyes, page):
    w, ui, brain = eyes
    _, got, trust, _ = looked(w, brain, page, ui, "{shot desk}", web=True)
    assert [size_of(a.data) for a in got if a.mime == "image/png"] == [(1100, 900)]      # the page the person has (the viewport of desk_page), as the scene said its area
    assert trust == Trust.WEB      # what is in the picture is web text: the answer says so as the text of the window does


@marked
def test_a_brain_that_cannot_see_is_told_so_and_gets_no_picture_and_no_chromium_is_one_sentence(eyes, page, monkeypatch):
    w, ui, brain = eyes
    _, got, _, prompt = looked(w, brain, page, ui, "{shot}", vision=False)
    assert not [a for a in got if a.mime.startswith("image/")] and "this brain cannot look at images" in prompt
    monkeypatch.setattr(shot, "CHROMIUM", None)
    brain.calls.clear()
    brain.vision = True
    brain.replies = [reply(use("{shot}")), reply(say="done")]
    w.ck.submit("again")
    assert shot.NO_CHROMIUM in brain.calls[-1][1] and not [a for a in brain.calls[-1][2] if a.mime.startswith("image/")]


@marked
def test_a_control_that_is_not_in_the_last_look_is_a_sentence_and_the_word_is_checked(eyes, page):
    w, ui, brain = eyes
    _, got, _, prompt = looked(w, brain, page, ui, "{shot [Nothing here]}", "{shot window}")
    assert "has no button 'Nothing here'" in prompt and "is {shot} (this window)" in prompt and not got
