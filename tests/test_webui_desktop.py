"""The windows of the web frontend (#27 D): the endpoints of tmk/webui.py that carry the Desktop (a real Desktop over a real Cockpit with fakes, as in
tests/test_desktop.py), what they refuse, the named SSE event, and the rules of the page's files (CSP, no inline code)."""
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_desktop import World, world  # noqa: F401 - the fixture
from test_webui import SSE, FakeCockpit, home, post, req  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import style as styles
from tmk import uifiles, webui

WEB = Path(webui.__file__).parent / "web"


@pytest.fixture
def site(world):  # noqa: F811
    """A WebUI over a real Cockpit with a real Desktop (no ticking thread: tests call tick_once)."""
    w = world()
    ui = webui.WebUI(w.ck, port=0)
    ui.grace, ui.heartbeat = 0.05, 0.2
    ui.start()
    yield w, ui
    ui.stop()


def get(ui, path, **kw):
    return req(ui, "GET", path, **kw)


def block_of(win, label):
    for b in win["frame"]["blocks"]:
        for n, it in enumerate(b.get("items", [])):
            if it.get("label") == label:
                return b["id"], n
    raise AssertionError(label)


def desk_events(sse, n, timeout=3, kind=None):
    """The next n `desk` messages of the stream (other events, and desk messages not of this `kind`, are skipped)."""
    out, end = [], time.time() + timeout
    while len(out) < n and time.time() < end:
        m = sse.next()
        if m is None:
            break
        if m[0] == "desk" and (kind is None or m[2]["type"] == kind):
            out.append(m)
    return out


# ---- a cockpit without a desktop keeps the page it had -------------------------------------------------------------------------------
def test_without_a_desktop_the_page_has_no_windows_and_the_desk_endpoints_say_so():
    fake = FakeCockpit()
    ui = webui.WebUI(fake, port=0).start()
    try:
        assert get(ui, "/api/desk")[2] == {"desktop": False}
        for name in ("desk_open", "desk_close", "desk_event", "desk_size", "desk_focus", "desk_drew", "desk_seen", "desk_scene", "desk_remove", "desk_undo"):
            assert post(ui, name, {"name": "calc", "win": "w1", "rev": 1, "block": 0})[0] == 404
        st = get(ui, "/api/state")[2]
        assert st["theme"] == "" and st["look"] == {"stamp": ""}
        assert get(ui, "/desk/theme.css", token=False)[2] == b""
        assert fake._subs and ui._desk_unsub is None
    finally:
        ui.stop()


# ---- the endpoints: open, event, close ----------------------------------------------------------------------------------------------
def test_open_event_and_close_go_through_the_desktop(site):
    w, ui = site
    st, _, d = post(ui, "desk_open", {"name": "calc"})
    assert st == 200 and re.fullmatch(r"w\d+", d["win"])
    snap = get(ui, "/api/desk")[2]
    assert snap["desktop"] is True and [x["win"] for x in snap["windows"]] == [d["win"]] and {a["name"] for a in snap["apps"]} >= {"calc", "sysmon"}
    win = snap["windows"][0]
    assert re.fullmatch(r"[0-9a-f]{10}", snap["look"]["stamp"]) and set(snap["look"]) <= {"stamp", "dark"} and "pins" not in snap and snap["config"]["layout"]["web"] == "split"
    block, item = block_of(win, "7")
    assert post(ui, "desk_event", {"win": d["win"], "rev": win["frame"]["rev"], "block": block, "item": item})[0] == 200
    assert w.text(d["win"]).startswith("7")
    key_ev = post(ui, "desk_event", {"win": d["win"], "rev": 1, "key": "8"})
    assert key_ev[0] == 200 and w.text(d["win"]).startswith("78")
    assert post(ui, "desk_close", {"win": d["win"]})[2] == {"closed": True}
    assert get(ui, "/api/desk")[2]["windows"] == []
    assert post(ui, "desk_open", {"name": "nothere"})[0] == 400


def test_the_page_tells_the_size_of_a_window_body_and_the_app_hears_it(site):
    w, ui = site
    w.desk.put_app("sized", {"title": "Sized", "state": {"c": 0, "r": 0}, "on": {"resized": {"args": ["w", "h"], "do": [{"set": {"c": "=w", "r": "=h"}}]}},
                             "view": [{"type": "text", "text": "=str(c) + 'x' + str(r)"}]}, "user")
    wid = post(ui, "desk_open", {"name": "sized"})[2]["win"]
    assert post(ui, "desk_size", {"win": wid, "cols": 70, "rows": 21})[0] == 200 and w.text(wid) == "70x21"
    assert post(ui, "desk_size", {"win": "w99", "cols": 70, "rows": 21})[0] == 200          # a window that is gone: ignored, like an event for one


def test_a_card_opens_by_its_ui_and_its_click_goes_through_ui_event(site):
    w, ui = site
    ev = w.ck._emit_ui({"title": "Dice", "blocks": [{"type": "button", "label": "Roll", "on_click": {"run": "echo rolled"}}]})
    wid = post(ui, "desk_open", {"name": f"ui:{ev['ui']}"})[2]["win"]
    win = get(ui, "/api/desk")[2]["windows"][0]
    assert win["kind"] == "card" and win["frame"]["ui"] == ev["ui"]
    assert post(ui, "desk_event", {"win": wid, "rev": 1, "block": 0})[0] == 200
    end = time.time() + 5
    while "echo rolled" not in w.rt.calls and time.time() < end:
        time.sleep(0.01)
    assert w.rt.calls == ["echo rolled"]
    assert post(ui, "desk_open", {"name": "ui:u999"})[0] == 400


def test_the_act_of_an_event_is_click_open_or_toggle_or_absent_reaches_the_app_and_the_old_open_flag_is_read_by_nobody(site):
    w, ui = site
    defn = {"title": "Rows", "state": {"log": []}, "on": {"pick": {"args": ["id"], "do": [{"set": {"log": "=push(log, ['pick', id], 9)"}}]},
                                                          "open": {"args": ["id"], "do": [{"set": {"log": "=push(log, ['open', id], 9)"}}]},
                                                          "flip": {"args": ["id"], "do": [{"set": {"log": "=push(log, ['flip', id], 9)"}}]}},
            "view": [{"type": "table", "columns": ["a"], "rows": [{"id": "x", "cells": ["X"]}], "on_select": {"on": "pick", "with": ["=id"]}, "on_open": {"on": "open", "with": ["=id"]}},
                     {"type": "tree", "items": [{"id": "t", "label": "T", "expanded": True}], "on_click": {"on": "pick", "with": ["=id"]}, "on_toggle": {"on": "flip", "with": ["=id"]}}]}
    w.ui.put_app("rows", defn, "user")
    wid = post(ui, "desk_open", {"name": "rows"})[2]["win"]
    body = {"win": wid, "rev": w.win(wid)["frame"]["rev"], "block": 0, "item": 0}
    for bad in ("yes", 1, None, [True], True, "OPEN", "double"):
        assert post(ui, "desk_event", {**body, "act": bad})[0] == 400
    def log():
        return w.desk._wins[wid].inst.state["log"]
    assert [post(ui, "desk_event", {**body, **extra})[0] for extra in ({}, {"act": "click"}, {"act": "open"}, {"open": True}, {"open": "junk"}, {"act": "toggle"})] == [200] * 6
    assert log() == [["pick", "x"], ["pick", "x"], ["open", "x"], ["pick", "x"], ["pick", "x"]]      # the old flag reads as nothing; a toggle of a table row has no meaning
    tree = {**body, "block": 1}
    assert [post(ui, "desk_event", {**tree, "act": a})[0] for a in ("toggle", "click", "open")] == [200] * 3
    assert log()[5:] == [["flip", "t"], ["pick", "t"]]                                                  # (a tree is not opened)


# ---- how the page drew a window (#80, slice C1): whole numbers and the ids of the frame's blocks ---------------------------------------------
def drew_body(w, wid, **kw):
    frame = w.win(wid)["frame"]
    blocks = [{"id": b["id"], "x": 0, "y": n, "w": 10, "h": 1, "out": 0, "cut": 0} for n, b in enumerate(b for b in frame["blocks"] if b["type"] != "pane")]
    return {"win": wid, "rev": frame["rev"], "cols": 40, "rows": 12, "need": len(blocks), "blocks": blocks, **kw}


def test_a_report_of_the_page_is_numbers_and_the_ids_of_the_frame_and_its_types_are_the_frames_own(site):
    w, ui = site
    wid = w.desk.open("calc")
    body = drew_body(w, wid)
    first = body["blocks"][0]
    assert post(ui, "desk_drew", body)[0] == 200
    report = w.desk.seen("calc")[0]
    assert report["cols"] == 40 and [b["type"] for b in report["blocks"]] == [b["type"] for b in w.win(wid)["frame"]["blocks"]]
    bad = [{**body, "x": 1}, {k: v for k, v in body.items() if k != "need"}, {**body, "rev": True}, {**body, "cols": 0}, {**body, "rows": 1001}, {**body, "need": -1}, {**body, "need": "5"},
           {**body, "win": "w1;"}, {**body, "blocks": "x"}, {**body, "blocks": [5]}, {**body, "blocks": body["blocks"][:-1]}, {**body, "blocks": [*body["blocks"], {**first, "id": 99}]},
           {**body, "blocks": [{**first, "type": "text"}, *body["blocks"][1:]]}, {**body, "blocks": [{**first, "cut": 1.5}, *body["blocks"][1:]]},
           {**body, "blocks": [{**first, "out": "1"}, *body["blocks"][1:]]}, {**body, "blocks": [{**first, "h": None}, *body["blocks"][1:]]}, {**body, "blocks": [{**first, "y": 10**7}, *body["blocks"][1:]]}]
    for one in bad:
        assert post(ui, "desk_drew", one)[0] == 400, one
    assert w.desk.seen("calc")[0] is report                                              # none of them was taken
    assert post(ui, "desk_drew", {**body, "rev": body["rev"] + 1, "cols": 41})[0] == 200 and w.desk.seen("calc")[0] is report     # not the newest frame: nothing to say
    assert post(ui, "desk_drew", {**body, "win": "w99"})[0] == 200                       # a window that is gone: ignored, like an event for one
    w.desk.drew(wid, body["rev"], {**report, "cols": 99})                                # the terminal says it too: the newest report counts
    assert w.desk.seen("calc")[0]["cols"] == 99
    assert post(ui, "desk_drew", {**body, "cols": 42})[0] == 200 and w.desk.seen("calc")[0]["cols"] == 42
    assert post(ui, "desk_drew", {**body, "rev": 10**9})[0] == 200 and post(ui, "desk_drew", {**body, "rev": 10**9 + 1})[0] == 400      # a rev up to 10**9, as the other endpoints take it


# ---- how the page measured a face (roadmap 3a): strict keys, limits, only for the frame that is shown ------------------------------------------
FACED = {"title": "Faced", "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}}, "face": "<button data-call=inc>Add</button>"}
CONTROL = {"k": "button", "l": "Add", "x": 10, "y": 20, "w": 80, "h": 30, "p": [["cut", "5 px past the right"]]}
FACE_LOOK = {"r": 18, "ctl": 11, "ff": "Geist Variable", "fs": 14, "ac": "#9b8cff", "bg": "transparent", "fg": "#f6f6f9", "gap": 12}      # how the face's root looks to itself (the bridge's `look`)


def seen_body(w, wid, **kw):
    return {"win": wid, "rev": w.win(wid)["frame"]["rev"], "page": "page-of-a-tab", "after": "", "cols": 40, "rows": 12, "w": 320, "h": 200, "sw": 320, "sh": 200, "text": "Add", "controls": [CONTROL], "errors": ["boom"], "look": FACE_LOOK, **kw}


def test_a_measure_of_a_face_is_kept_as_the_layout_and_one_that_is_not_as_it_should_be_is_refused_and_leaves_the_last_as_it_was(site):
    w, ui = site
    w.ui.put_app("faced", FACED, "user")
    wid = w.desk.open("faced")
    body = seen_body(w, wid)
    assert post(ui, "desk_seen", body)[0] == 200
    report, frame, _ = w.desk.seen("faced")
    assert (report["cols"], report["rows"], report["face"]["controls"]) == (40, 12, [CONTROL]) and "face.1 button \"Add\" at 10,20 80x30; cut by the window edge (5 px past the right)" in uifiles.layout(report, frame)
    assert 'look: corners 18px (controls 11px), font "Geist Variable" 14px, text #f6f6f9 on transparent, accent #9b8cff, gap 12px' in uifiles.layout(report, frame).splitlines()[1:2]      # (one line, under the head)
    long = {**CONTROL, "l": "x" * 81}
    bad = [{**body, "x": 1}, {k: v for k, v in body.items() if k != "text"}, {**body, "rev": True}, {**body, "cols": 0}, {**body, "rows": 1001}, {**body, "w": 0}, {**body, "sw": -1}, {**body, "sh": 1.5},
           {**body, "text": "x" * 6001}, {**body, "text": 5}, {**body, "errors": ["e"] * 6}, {**body, "errors": ["e" * 201]}, {**body, "errors": "boom"}, {**body, "win": "w1;"},
           {**body, "controls": "x"}, {**body, "controls": [CONTROL] * 201}, {**body, "controls": [5]}, {**body, "controls": [{**CONTROL, "extra": 1}]}, {**body, "controls": [long]},
           {**body, "controls": [{**CONTROL, "k": "script"}]}, {**body, "controls": [{**CONTROL, "k": "tmk-" + "a" * 31}]}, {**body, "controls": [{**CONTROL, "x": 10**7}]},
           {**body, "controls": [{**CONTROL, "w": -1}]}, {**body, "controls": [{**CONTROL, "p": [["bogus", "z"]]}]}, {**body, "controls": [{**CONTROL, "p": [["cut", "z" * 61]]}]},
           {**body, "controls": [{**CONTROL, "p": [["cut", "a"]] * 5}]}, {**body, "controls": [{**CONTROL, "p": [["cut"]]}]}, {**body, "controls": [{**CONTROL, "x": True}]},
           {**body, "page": "short"}, {**body, "page": "p" * 65}, {**body, "page": "a page; of a tab"}, {**body, "page": "p\u00e4ge-of-a-tab"}, {**body, "after": "a token; of a press"}, {**body, "after": "t" * 65}, {k: v for k, v in body.items() if k != "after"},
           {k: v for k, v in body.items() if k != "look"}, {**body, "look": None}, {**body, "look": "round"}, {**body, "look": {**FACE_LOOK, "extra": 1}}, {**body, "look": {k: v for k, v in FACE_LOOK.items() if k != "gap"}},
           {**body, "look": {**FACE_LOOK, "r": -1}}, {**body, "look": {**FACE_LOOK, "r": 1.5}}, {**body, "look": {**FACE_LOOK, "r": True}}, {**body, "look": {**FACE_LOOK, "fs": 10**5}}, {**body, "look": {**FACE_LOOK, "ctl": "11"}},
           {**body, "look": {**FACE_LOOK, "ff": "f" * 61}}, {**body, "look": {**FACE_LOOK, "ff": 5}}, {**body, "look": {**FACE_LOOK, "ac": "red"}}, {**body, "look": {**FACE_LOOK, "bg": "#12345"}}, {**body, "look": {**FACE_LOOK, "fg": "#FFFFFF"}},
           {**body, "look": {**FACE_LOOK, "fg": "url(x)"}}]
    for one in bad:
        assert post(ui, "desk_seen", one)[0] == 400, one
    assert w.desk.seen("faced")[0] is report                                              # none of them was taken
    assert post(ui, "desk_seen", {**body, "controls": [{**CONTROL, "k": "tmk-switch"}] * 200, "text": "x" * 6000, "look": {**FACE_LOOK, "ctl": None, "ff": "f" * 60, "bg": "#11223344"}})[0] == 200      # the most it may hold
    assert post(ui, "desk_seen", {**body, "rev": body["rev"] + 1, "cols": 41})[0] == 200 and w.desk.seen("faced")[0]["cols"] == 40     # not the newest frame: nothing to say
    assert post(ui, "desk_seen", {**body, "win": "w99"})[0] == 200                       # a window that is gone: ignored


def test_a_measure_is_for_a_window_with_a_face_and_what_it_quotes_is_defanged(site):
    w, ui = site
    wid = w.desk.open("calc")      # an app of blocks has no face to measure
    assert post(ui, "desk_seen", seen_body(w, wid))[0] == 200 and w.desk.seen("calc")[0] is None
    w.ui.put_app("faced", FACED, "user")
    wid = w.desk.open("faced")
    ok = post(ui, "desk_seen", seen_body(w, wid, controls=[{**CONTROL, "l": "a\x1b[31mred"}]))
    assert ok[0] == 200 and "\x1b" not in w.desk.seen("faced")[0]["face"]["controls"][0]["l"]


def test_a_brain_waits_for_a_drawing_only_while_a_page_with_an_open_stream_is_there(site):
    w, ui = site
    w.desk.open("calc")

    def wait():
        start = time.monotonic()
        assert w.desk.seen("calc", 1)[0] is None
        return time.monotonic() - start
    assert wait() < 0.3                                                                  # no page: no wait
    s = SSE(ui)
    try:
        assert 0.9 < wait() < 2                                                          # a page that may draw: the wait
    finally:
        s.close()
    end = time.monotonic() + 3
    while wait() > 0.3 and time.monotonic() < end:                                       # the stream is gone: no wait again
        pass
    assert wait() < 0.3


# ---- what a page may send: only ids, indexes, keys and plain values -----------------------------------------------------------------------
BAD = [
    ("desk_open", {}), ("desk_open", {"name": 5}), ("desk_open", {"name": "calc; rm x"}), ("desk_open", {"name": "Calc"}), ("desk_open", {"name": "pin:"}),
    ("desk_open", {"name": "ui:../x"}), ("desk_open", {"name": "a" * 40}),
    ("desk_close", {}), ("desk_close", {"win": "all"}), ("desk_close", {"win": "calc"}), ("desk_close", {"win": ["w1"]}),
    ("desk_event", {"win": "w1", "rev": 1}), ("desk_event", {"win": "w1", "block": 0}), ("desk_event", {"win": "w1", "rev": "1", "block": 0}),
    ("desk_event", {"win": "w1", "rev": True, "block": 0}), ("desk_event", {"win": "w1", "rev": 1, "block": -1}), ("desk_event", {"win": "w1", "rev": 1, "block": 1.5}),
    ("desk_event", {"win": "w1", "rev": 1, "block": 0, "item": [1]}), ("desk_event", {"win": "w1", "rev": 1, "block": 0, "item": {"run": "x"}}),
    ("desk_event", {"win": "w1", "rev": 1, "block": 0, "item": "x\ny"}), ("desk_event", {"win": "w1", "rev": 1, "block": 0, "item": "x" * 81}),
    ("desk_event", {"win": "w1", "rev": 1, "key": "x" * 17}), ("desk_event", {"win": "w1", "rev": 1, "key": 5}), ("desk_event", {"win": "w1", "rev": 1, "key": "a b"}),
    ("desk_event", {"win": "w1", "rev": 1, "block": 0, "values": []}), ("desk_event", {"win": "w1", "rev": 1, "block": 0, "values": {"a": {"b": 1}}}),
    ("desk_event", {"win": "w1", "rev": 1, "block": 0, "values": {"a": [1]}}), ("desk_event", {"win": "w1", "rev": 1, "block": 0, "values": {"a": "x" * 8193}}),
    ("desk_event", {"win": "w1", "rev": 1, "block": 0, "values": {f"k{i}": 1 for i in range(65)}}),
    ("desk_event", {"win": "w1", "rev": 1, "block": 0, "values": {"": 1}}), ("desk_event", {"win": "w1;", "rev": 1, "block": 0}),
    ("desk_size", {"win": "w1"}), ("desk_size", {"win": "w1", "cols": 0, "rows": 5}), ("desk_size", {"win": "w1", "cols": 5, "rows": 1001}), ("desk_size", {"win": "w1", "cols": "5", "rows": 5}),
    ("desk_size", {"win": "w1", "cols": 5.5, "rows": 5}), ("desk_size", {"win": "w1", "cols": True, "rows": 5}), ("desk_size", {"cols": 5, "rows": 5}),
    ("desk_focus", {}), ("desk_focus", {"win": "calc"}), ("desk_focus", {"win": 3}),
    ("desk_fault", {"win": "w1"}), ("desk_fault", {"win": "w1", "why": 5}), ("desk_fault", {"win": "w1", "why": "x", "rev": "1"}), ("desk_fault", {"win": "w1", "why": "x", "rev": True}),
    ("desk_fault", {"win": "w1", "why": "x", "rev": -1}), ("desk_fault", {"win": "w1", "why": "x", "rev": 1.5}), ("desk_fault", {"win": "w1", "why": "x", "rev": [1]}),
    ("desk_remove", {}), ("desk_remove", {"name": "../calc"}), ("desk_remove", {"name": "Calc"}),
]


@pytest.mark.parametrize(("name", "body"), BAD, ids=[f"{n}-{i}" for i, (n, _) in enumerate(BAD)])
def test_a_malformed_request_is_a_400_and_changes_nothing(site, name, body):
    w, ui = site
    wid = w.desk.open("calc")
    before = (w.ui.doc, w.style.doc, w.win(wid)["frame"]["blocks"][0])
    st, _, d = post(ui, name, body)
    assert st == 400 and d["error"], (st, d)
    assert (w.ui.doc, w.style.doc, w.win(wid)["frame"]["blocks"][0]) == before


def test_the_desk_endpoints_need_the_token_and_the_origin(site):
    _, ui = site
    for name in ("desk_open", "desk_event", "desk_remove", "desk_undo", "desk_fault", "desk_close", "desk_size", "desk_drew", "desk_seen", "desk_scene"):
        assert post(ui, name, {}, token=False)[0] == 401
        assert post(ui, name, {}, token="wrong")[0] == 401
        assert post(ui, name, {}, headers={"Origin": "http://evil.example"})[0] == 403
        assert post(ui, name, {}, headers={"Host": "evil.example"})[0] == 403
    assert get(ui, "/api/desk", token=False)[0] == 401 and req(ui, "PUT", "/api/desk_open", {"name": "calc"})[0] in (404, 405, 501)
    assert get(ui, "/api/desk_open")[0] == 405


def test_an_event_names_no_command_a_stale_rev_is_ignored(site):
    w, ui = site
    wid = w.desk.open("calc")
    assert post(ui, "desk_event", {"win": wid, "rev": 999, "block": 1, "item": 4})[0] == 200          # not a frame it saw: ignored by the desktop
    assert w.text(wid).startswith("0")
    assert post(ui, "desk_event", {"win": "w404", "rev": 1, "block": 0})[0] == 200                    # a window that is gone: ignored
    assert post(ui, "desk_event", {"win": wid, "rev": 1, "block": 1, "item": 999})[0] == 200
    assert w.rt.calls == []


# ---- the event stream: named, no id, replay of the cockpit untouched -----------------------------------------------------------------------
def test_desktop_messages_are_a_named_event_without_an_id_and_replay_is_the_cockpits(site):
    w, ui = site
    w.ck._emit_ui({"title": "old", "blocks": [{"type": "text", "text": "x"}]})        # a cockpit event to replay
    s = SSE(ui)
    assert s.next()[0] == "message" and s.next()[0] == "ready"
    wid = w.desk.open("calc")
    (ev, id_, data), = desk_events(s, 1, kind="open")
    assert ev == "desk" and id_ is None and data["type"] == "open" and data["win"]["win"] == wid and data["win"]["frame"]["blocks"][0]["type"] == "display"
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="9")
    (_, id_, data), = desk_events(s, 1, kind="frame")
    assert id_ is None and data["type"] == "frame" and data["win"] == wid and data["frame"]["blocks"][0]["text"] == "9"
    w.desk.close(wid)
    assert desk_events(s, 1, kind="close")[0][2] == {"type": "close", "win": wid}
    s.close()
    again = SSE(ui, since=1)                                    # Last-Event-ID / since replays the cockpit's events and nothing of the desktop's
    kinds = []
    while (m := again.next()) and m[0] != "ready":
        kinds.append(m[0])
    assert kinds == []
    again.close()
    s2 = SSE(ui, since=0)
    got = []
    while (m := s2.next()) and m[0] != "ready":
        got.append(m)
    assert [m[0] for m in got] == ["message"] and got[0][1] == 1
    s2.close()


def test_the_requests_an_app_has_out_reach_the_page_as_busy_messages_and_in_the_snapshot(site):
    """#68: the mark of a window is made from `busy` messages, which every page gets, and from the snapshot of a page that comes later."""
    w, ui = site
    assert get(ui, "/api/desk")[2]["busy"] == {"seq": 0, "apps": {}}
    s = SSE(ui)
    while s.next()[0] != "ready":
        pass
    w.ck.brain_service.active = lambda: {"calc": 2}
    w.desk._busy_changed()
    (_, id_, data), = desk_events(s, 1, kind="busy")
    assert id_ is None and data == {"type": "busy", "seq": 1, "apps": {"calc": 2}}
    assert get(ui, "/api/desk")[2]["busy"] == {"seq": 1, "apps": {"calc": 2}}
    s.close()


def test_a_slow_ticking_app_reaches_the_page_as_frames(site):
    w, ui = site
    wid = w.desk.open("sysmon")
    s = SSE(ui)
    while s.next()[0] != "ready":
        pass
    w.tick(1.0)
    msgs = desk_events(s, 1, kind="frame")
    assert msgs and msgs[0][2]["type"] == "frame" and msgs[0][2]["win"] == wid
    s.close()


def test_a_change_of_the_layers_tells_every_page(site):
    w, ui = site
    s = SSE(ui)
    while s.next()[0] != "ready":
        pass
    stamp0 = get(ui, "/api/state")[2]["look"]["stamp"]
    w.desk.ui.configure({"layout": {"web": "desktop"}}, "user"); w.desk.sync()
    cfg = [m[2] for m in desk_events(s, 1, kind="config")]
    assert cfg and cfg[0]["config"]["layout"]["web"] == "desktop"
    for key, value in (("theme", "mocha"), ("wallpaper", "dots"), ("radius", 4), ("buttons", "left")):      # what `:style` does
        w.restyle(styles.parse_setting(key, value))
    looks = [m[2] for m in desk_events(s, 4, timeout=1, kind="look")]
    assert looks and looks[-1]["stamp"] != stamp0 and looks[-1]["dark"] is True and set(looks[-1]) <= {"type", "gen", "stamp", "dark"}      # (the stamp follows the tokens: wallpaper, radius, buttons; the page reads nothing else)
    css = get(ui, "/desk/theme.css", token=False)[2].decode()
    assert "color-scheme: dark" in css                                                  # mocha is a dark palette, painted over whatever Omarchy had
    assert get(ui, "/api/desk")[2]["look"]["stamp"] == looks[-1]["stamp"]
    s.close()


def test_remove_and_undo_are_the_chromes_own_controls(site):
    w, ui = site
    w.desk.open("calc")
    assert post(ui, "desk_remove", {"name": "calc"})[0] == 200
    snap = get(ui, "/api/desk")[2]
    assert snap["windows"] == [] and next(a for a in snap["apps"] if a["name"] == "calc")["installed"] is False
    assert post(ui, "desk_remove", {"name": "calc"})[0] == 400                # nothing to remove: the layer's own sentence
    said = post(ui, "desk_undo", {})[2]["said"]
    assert "undid" in said and next(a for a in get(ui, "/api/desk")[2]["apps"] if a["name"] == "calc")["installed"] is True
    for _ in range(4):
        st, _, d = post(ui, "desk_undo", {})
        if st == 400:
            assert "nothing to undo" in d["error"]
            break
    else:
        raise AssertionError("undo never ran out")


def test_a_window_the_page_cannot_draw_goes_back_or_closes(site):
    w, ui = site
    ev = w.ck._emit_ui({"title": "T", "blocks": [{"type": "text", "text": "x"}]})
    wid = w.desk.open(f"ui:{ev['ui']}")
    assert post(ui, "desk_fault", {"win": wid, "why": "boom"})[0] == 200
    assert get(ui, "/api/desk")[2]["windows"] == []
    assert any("could not be drawn (boom)" in n for n in w.desk.notes)


def test_a_fault_carries_the_frame_it_failed_on_to_the_desktop(site):
    w, ui = site
    wid = w.desk.open("calc")
    seen = []
    w.desk.fault = lambda win, why, rev=None: seen.append((win, why, rev))
    assert post(ui, "desk_fault", {"win": wid, "why": "boom", "rev": 7})[0] == 200
    assert post(ui, "desk_fault", {"win": wid, "why": "boom"})[0] == 200
    assert seen == [(wid, "boom", 7), (wid, "boom", None)]


# ---- the files the page is made of ---------------------------------------------------------------------------------------------------------
def test_no_script_builds_markup_runs_strings_or_sets_a_style_attribute():
    for name in ("blocks.js", "../../desktop/overlay/bridge.ts", "../../desktop/overlay/prompt.ts", "../../desktop/overlay/reports.ts"):
        js = (WEB / name).read_text()
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\"", "setAttribute(\"style\"", "cssText", "srcdoc"):
            assert bad not in js, (name, bad)
        assert not re.search(r"setAttribute\(\s*['\"]on", js) and not re.search(r"\.on[a-z]+\s*=\s*['\"]", js), name
    for html in (webui.DESK / "index.html", Path(webui.__file__).parents[1] / "desktop" / "overlay" / "index.html"):
        if html.is_file():
            text = html.read_text()
            assert "style=" not in text and not re.search(r"\son[a-z]+\s*=", text) and not re.search(r"<script(?![^>]*\bsrc=)", text), html
    css = (WEB / "style.css").read_text()
    assert "@import" not in css and "url(" not in css and "expression(" not in css


def test_the_page_names_windows_and_never_a_command():
    blocks = (WEB / "blocks.js").read_text()      # a window's event and fault are sent by blocks.js
    own = "".join((Path(webui.__file__).parents[1] / "desktop" / "overlay" / n).read_text() for n in ("bridge.ts", "reports.ts"))
    for needle in ("/api/desk_open", "/api/desk_close", "/api/desk_remove", "/api/desk_undo", "/api/desk_focus", "/api/desk_size", "/api/desk_drew", "/api/desk"):
        assert needle in own, needle
    for needle in ("/api/desk_event", "/api/desk_fault", "/api/desk_seen"):
        assert needle in blocks, needle
    assert "/api/submit" not in blocks and "/api/ui_event" not in blocks                   # a window sends ids, never a line or a command


def test_the_theme_stamp_follows_the_tokens_not_only_the_colours(site):
    w, ui = site
    first = get(ui, "/api/state")[2]["theme"]
    assert first != ""                                                                      # a desktop always has tokens
    ui.theme_poll = 0
    w.restyle(styles.parse_setting("wallpaper", "plain"))
    assert get(ui, "/api/state")[2]["theme"] != first


def test_desk_focus_stamps_the_window_as_the_one_used_last(site):
    w, ui = site
    first = w.desk.open("calc")
    w.desk.open("telemetry")
    assert w.desk.last_used() == "telemetry"
    assert post(ui, "desk_focus", {"win": first})[0] == 200 and w.desk.last_used() == "calc"
    assert post(ui, "desk_focus", {"win": "w99"})[0] == 200 and w.desk.last_used() == "calc"      # a window that is gone: ignored
