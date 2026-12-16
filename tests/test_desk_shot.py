"""A brain looks at the desk (`use NAME {shot}`): tmk photographs its own desktop in a headless chromium copy (tmk/shot.py) that is a reader, never a second user. The guard that makes it one
(tmk/webui.py: a request with a viewer's token may read, and ask for a face's document, and nothing else) is tested on a real WebUI; the picture in the real page, further down."""
import socket
import stat
import struct
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import test_see_window
import test_webui_desktop
import web_fixtures as F
from test_cockpit import FakeBrain, reply
from test_desk_scene import reading
from test_desk_sees import box, newer, opened, wait_until
from test_desk_sees_face import PAD
from test_desktop import tiny
from test_see_window import K, V, trust_of, with_files
from test_webui import SSE, home, post, req  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import desk_page

from tmk import cdp, shot, uifiles, webui
from tmk.security import Trust

world, browser, page = F.world, F.browser, F.page      # the fixtures (`world` is the one that `site` is built on)
site = test_webui_desktop.site
cockpit_world = test_see_window.world      # a cockpit with a desktop and a frontend that draws, and no page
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


# ---- the copy is a reader: no transcript of the cockpit (the Terminal of a copy is empty) ----------------------------------------------------------------------------------
def test_a_viewers_stream_has_no_cockpit_events_not_the_old_ones_and_not_the_new_and_has_the_desks(site):
    w, ui = site
    w.ck._emit("output", text="from the web, long ago")
    with ui.viewing() as v:
        s = SSE(ui, headers=viewer(ui, v))
        try:
            assert s.next()[0] == "ready"      # (the replay of the log would come first)
            w.ck._emit("output", text="from the web, now")
            ui._desk_out({"type": "look"})
            seen = []
            while (m := s.next()) and m[0] in ("comment", "message", "desk"):
                seen.append(m[0])
                if m[0] == "desk":
                    break
            assert "message" not in seen and seen[-1] == "desk", seen
        finally:
            s.close()
    mine = SSE(ui)      # the person's own stream has the log
    try:
        assert mine.next()[0] == "message"
    finally:
        mine.close()


def asked_of():
    """The text of the page a copy draws, kept for the test to look at (`shot._clip` runs when the page is as it will be photographed)."""
    seen = []
    real = shot._clip

    def clip(page, want):
        seen.append(page.eval("document.body.innerText"))
        return real(page, want)
    return seen, clip


@marked
def test_what_the_terminal_logged_is_not_in_a_picture_of_the_desk_and_the_trust_is_the_brains(eyes, page, monkeypatch):
    w, ui, brain = eyes
    w.ck._emit("output", text="INJECTED-FROM-THE-WEB")
    seen, clip = asked_of()
    monkeypatch.setattr(shot, "_clip", clip)
    _, got, trust, _ = looked(w, brain, page, ui, "{shot desk}")
    page.wait("document.body.innerText.includes('INJECTED-FROM-THE-WEB')", what="the person's own Terminal to show its log")
    assert len([a for a in got if a.mime == "image/png"]) == 1 and len(seen) == 1
    assert "INJECTED-FROM-THE-WEB" not in seen[0]      # the copy's Terminal draws none of it
    assert trust == Trust.MODEL      # (no window of web text: what is in the frame is the person's and the model's)


# ---- a window above the target is not in its picture; a minimized one is not in the copy at all ---------------------------------------------------------------------------------
@marked
def test_a_window_that_covers_the_target_in_the_copy_is_not_in_its_picture(eyes, page, monkeypatch):
    w, ui, brain = eyes
    real_place, real_clip, seen = shot._place, shot._clip, []

    def place(p, scene):
        real_place(p, scene)
        p.eval("(() => { const all = [...document.querySelectorAll('[id^=win-]')], t = all[0].getBoundingClientRect();      /* every window comes over the others at one place, as a copy may order them */"
               "for (const e of all) Object.assign(e.style, {left: t.x + 'px', top: t.y + 'px', width: t.width + 'px', height: t.height + 'px', zIndex: 5000}); })()")

    def clip(p, want):
        box = p.rect(f"#win-{want['of']}")
        seen.append((want["of"], p.eval(f"document.elementFromPoint({box['cx']}, {box['cy']}).closest('[id^=win-]').id")))
        return real_clip(p, want)
    monkeypatch.setattr(shot, "_place", place)
    monkeypatch.setattr(shot, "_clip", clip)
    _, got, _, _ = looked(w, brain, page, ui, "{shot}", web=True)
    assert [size_of(a.data) for a in got if a.mime == "image/png"] and [f"win-{of}" for of, _ in seen] == [top for _, top in seen] != []      # the target is what is at its middle


@marked
def test_a_minimized_window_is_hidden_in_the_copy_and_a_maximized_one_is_where_the_scene_says(page):
    page.goto("about:blank")
    page.eval("document.body.innerHTML = '<div id=win-a></div><div id=win-b></div><div id=win-c></div>'")
    one = {"shown": True, "x": 10, "y": 20, "w": 300, "h": 200, "max": False}
    shot._place(page, {"wins": [{**one, "id": "a", "min": True}, {**one, "id": "b", "min": False, "max": True, "x": 0, "y": 0, "w": 800, "h": 600}, {**one, "id": "c", "min": False, "shown": False}]})
    assert page.eval("getComputedStyle(document.getElementById('win-a')).display") == "none"
    assert page.eval("document.getElementById('win-b').style.width") == "800px" and page.eval("document.getElementById('win-b').style.left") == "0px"
    assert page.eval("getComputedStyle(document.getElementById('win-c')).display") == "none"


# ---- a chromium that does not come up, or does not answer, leaves nothing running and is one sentence ----------------------------------------------------------------------------
FAKE = """#!/bin/sh
for a in "$@"; do case $a in --user-data-dir=*) d=${a#--user-data-dir=};; esac; done
mkdir -p "$d"
echo $$ > "$FAKE_PID"
[ -n "$FAKE_PORT" ] && printf '%s\\n/devtools/browser/x\\n' "$FAKE_PORT" > "$d/DevToolsActivePort"
exec sleep 60
"""


def fake_chromium(tmp_path, monkeypatch, port=None):
    script = tmp_path / "chromium"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(cdp, "CHROMIUM", str(script))
    monkeypatch.setattr(shot, "CHROMIUM", str(script))
    monkeypatch.setattr(cdp, "START", 0.6)
    monkeypatch.setenv("FAKE_PID", str(tmp_path / "pid"))
    if port:
        monkeypatch.setenv("FAKE_PORT", str(port))
    return tmp_path / "pid"


def gone(pid_file):
    pid = int(pid_file.read_text())
    return not Path(f"/proc/{pid}").exists()


def test_a_chromium_that_opens_no_port_is_stopped_and_the_picture_is_one_sentence(tmp_path, monkeypatch):
    pid = fake_chromium(tmp_path, monkeypatch)
    png, why = shot.take("http://127.0.0.1:1/", "v", {"wins": [], "of": None})
    assert png is None and why.startswith("no picture could be made: ") and "\n" not in why and gone(pid)


def test_a_chromium_whose_websocket_fails_is_stopped_and_the_picture_is_one_sentence(tmp_path, monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    threading.Thread(target=lambda: listener.accept()[0].close(), daemon=True).start()      # it takes the connection and hangs up
    pid = fake_chromium(tmp_path, monkeypatch, listener.getsockname()[1])
    try:
        png, why = shot.take("http://127.0.0.1:1/", "v", {"wins": [], "of": None})
    finally:
        listener.close()
    assert png is None and why.startswith("no picture could be made: ") and "\n" not in why and gone(pid)


@marked
def test_a_scene_that_is_wrong_is_one_sentence_and_no_chromium_is_left(monkeypatch):
    started = []

    class Mine(shot.Browser):
        def __init__(self, *a):
            super().__init__(*a)
            started.append(self)
    monkeypatch.setattr(shot, "Browser", Mine)
    png, why = shot.take("http://127.0.0.1:1/", "v", {"wins": [], "of": None}, {"area": 7})      # (a TypeError of the page's account, not one of the kinds the picture was waiting for)
    assert png is None and why.startswith("no picture could be made: ") and started and started[0].proc.poll() is not None


def test_a_shot_job_that_fails_is_one_sentence_for_the_brain(eyes):
    w, _, brain = eyes
    w.ui.put_app("tiny", tiny("Tiny"), "user")

    def boom(want, scene, stop):
        raise ZeroDivisionError("boom")
    w.desk.shooter = boom
    brain.replies = [reply(use_of("tiny", "{shot}")), reply(say="done")]
    w.ck.submit("look")
    assert "cannot be made" in brain.calls[1][1] and not [a for a in brain.calls[1][2] if a.mime == "image/png"]


# ---- one at a time, at most four a turn, and a cancelled turn's job stops -----------------------------------------------------------------------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 3, 2) + bytes(5)


def use_of(name, *lines):
    return {"kind": "use", "name": name, "do": list(lines)}


def test_shots_are_taken_one_at_a_time_and_one_that_waits_gives_up_when_its_turn_is_cancelled(monkeypatch):
    started, stop = [], threading.Event()

    class Never:
        def __init__(self, *a):
            started.append(a)
            raise RuntimeError("chromium did not start")
    monkeypatch.setattr(shot, "Browser", Never)
    done = []
    with shot._LOCK:      # another turn's picture is being taken
        job = threading.Thread(target=lambda: done.append(shot.take("http://127.0.0.1:1/", "v", {"wins": [], "of": None}, stop=stop)))
        job.start()
        job.join(0.4)
        assert job.is_alive() and not started      # it waits its turn: no second chromium
        stop.set()
        job.join(3)
    assert not job.is_alive() and done[0][0] is None and "not wanted" in done[0][1] and not started
    assert shot.take("http://127.0.0.1:1/", "v", {"wins": [], "of": None})[1].startswith("no picture could be made")      # the lock was let go: the next one tries


def test_at_most_four_pictures_go_with_a_turn_and_the_fifth_is_a_sentence(eyes):
    w, _, brain = eyes
    w.ui.put_app("tiny", tiny("Tiny"), "user")
    w.desk.shooter = lambda want, scene, stop: (PNG, "")
    brain.replies = [reply(use_of("tiny", "{shot}", "{shot}", "{shot}")), reply(use_of("tiny", "{shot}", "{shot}", "{shot}")), reply(say="done")]
    w.ck.submit("look")
    assert [len([a for a in c[2] if a.mime == "image/png"]) for c in brain.calls] == [0, 3, 1]
    assert "at most 4 pictures" in brain.calls[2][1]


def test_a_cancelled_turn_tells_its_shot_job_to_stop(eyes):
    w, _, brain = eyes
    w.ui.put_app("tiny", tiny("Tiny"), "user")
    started, stopped = threading.Event(), threading.Event()

    def shooter(want, scene, stop):
        started.set()
        if stop.wait(5):
            stopped.set()
        return None, "not wanted any more"
    w.desk.shooter = shooter
    brain.replies = [reply(use_of("tiny", "{shot}")), reply(say="done")]
    turn = threading.Thread(target=lambda: w.ck.submit("look"))
    turn.start()
    assert started.wait(5)
    w.ck.cancel()
    turn.join(5)
    assert stopped.wait(2) and not turn.is_alive()


def test_a_shot_of_the_desk_waits_for_no_panel_app_it_has_no_window_in_the_page(eyes):
    """The Dock (a panel app) is a window of the desktop that the page draws nowhere: the copy of the page is asked for the windows of the person's only."""
    w, _, _ = eyes
    w.ui.put_app("tiny", tiny("Tiny"), "user")
    w.desk.panels()
    w.desk.open("tiny")
    seen = []
    w.desk.shooter = lambda want, scene, stop: (seen.append(want) or PNG, "")
    w.desk.shoot(w.desk._named("tiny"), True, None, None, 3)
    assert seen and len(seen[0]["wins"]) == 1 and any(x.panel for x in w.desk._wins.values())


# ---- the newest picture is a file: /sys/ui/NAME/shot.png (a window) and /sys/ui/shot.png (the desk) ------------------------------------------------------------------------------
def with_pictures(world, *replies):
    """`with_files`, with the folder that has the files of the pictures (`Desktop.picture`)."""
    w = with_files(world(FakeBrain("b", list(replies))))
    v = V.VFS(None, None)
    v.mount("/sys/ui", uifiles.mount(v, w.ck._seeing, lambda name: w.desk.seen(name), w.ck._window_note, frozenset, w.ck._definition, w.ck._desk_file, {}, lambda: True, shots=w.desk.picture))
    k = K(v)
    w.ui.put_app("pad", tiny("Pad"), "user")
    w.desk.open("pad")
    w.desk.scene({"page": "p", "area": {"w": 1200, "h": 800}, "compact": False, "focused": "", "wins": [], "dock": [], "errors": [], "look": {"wall": "gradient", "accent": "#9b8cff", "scheme": "dark"}})

    def read(path):
        node = k.open(path, 0)[0]
        return k.get(node, 0, 99999) if node > 0 else None
    w.bytes = read
    return w


def test_the_newest_picture_of_a_window_and_of_the_desk_are_read_only_files_with_the_trust_of_what_is_in_them(cockpit_world):
    w = with_pictures(cockpit_world, reply({"kind": "run", "cmd": "cat /sys/ui/shot.png"}))
    w.desk.shooter = lambda want, scene, stop: (PNG, "")
    win = next(iter(w.desk._wins.values()))
    assert reading(w, lambda: w.bytes("/sys/ui/pad/shot.png")) is None and reading(w, lambda: w.bytes("/sys/ui/shot.png")) is None      # none taken yet
    assert w.desk.shoot(win, False, None, None, Trust.MODEL)[0] == PNG
    assert reading(w, lambda: w.bytes("/sys/ui/pad/shot.png")) == PNG and reading(w, lambda: w.bytes("/sys/ui/shot.png")) is None      # a window's, not the desk's
    assert w.bytes("/sys/ui/pad/shot.png") is None      # (only for a line of the person's own act, as every file of a window)
    assert w.desk.shoot(win, True, None, None, Trust.WEB)[0] == PNG
    assert reading(w, lambda: w.bytes("/sys/ui/shot.png")) == PNG
    assert reading(w, lambda: trust_of(w, "cat /sys/ui/shot.png"))[0] == Trust.WEB      # what is in the desk's picture says so when it is read
    assert reading(w, lambda: trust_of(w, "cat /sys/ui/pad/shot.png"))[0] >= Trust.MODEL
    w.rt.on_run = lambda cmd: w.bytes("/sys/ui/shot.png")
    assert w.ck.submit("what did the desk look like")["ok"] and w.ck._ran_low == Trust.WEB      # reading the file lowers the turn
