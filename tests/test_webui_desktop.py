"""The windows of the web frontend (#27 D): the endpoints of tmk/webui.py that carry the Desktop (a real Desktop over a real Cockpit with fakes, as in
tests/test_desktop.py), what they refuse, the named SSE event, the pop-out slot, and the rules of the page's files (CSP, no inline code). The
geometry of tmk/web/geometry.js is run in node (skipped without it)."""
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_desktop import World, world  # noqa: F401 - the fixture
from test_webui import SSE, FakeCockpit, home, post, req  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests

from tmk import policy as P
from tmk import webui

WEB = Path(webui.__file__).parent / "web"
NODE = shutil.which("node")
REAL_HOME = os.environ.get("HOME", "")          # the tests' `home` fixture moves $HOME; a version-manager shim of node needs the real one


@pytest.fixture
def site(world):  # noqa: F811
    """A WebUI over a real Cockpit with a real Desktop (no ticking thread: tests call tick_once)."""
    w = world()
    ui = webui.WebUI(w.ck, port=0)
    ui.grace, ui.heartbeat, ui.popout_grace, ui.popout_wait = 0.05, 0.2, 0.2, 5.0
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
        for name in ("desk_open", "desk_close", "desk_event", "desk_size", "desk_focus", "desk_drew", "desk_layout", "desk_undo"):
            assert post(ui, name, {"name": "calc", "win": "w1", "rev": 1, "block": 0, "web": "split"})[0] == 404
        st = get(ui, "/api/state")[2]
        assert st["theme"] == "" and st["look"] == {"stamp": ""}
        assert get(ui, "/theme.css", token=False)[2] == b""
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
    assert snap["look"]["tokens"]["radius"] == 10 and snap["config"]["layout"]["web"] == "split"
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
    ("desk_popout", {}), ("desk_popout", {"win": 3}), ("desk_fault", {"win": "w1"}), ("desk_fault", {"win": "w1", "why": 5}), ("desk_fault", {"win": "w1", "why": "x", "rev": "1"}), ("desk_fault", {"win": "w1", "why": "x", "rev": True}),
    ("desk_fault", {"win": "w1", "why": "x", "rev": -1}), ("desk_fault", {"win": "w1", "why": "x", "rev": 1.5}), ("desk_fault", {"win": "w1", "why": "x", "rev": [1]}),
    ("desk_layout", {}), ("desk_layout", {"web": "tiled"}), ("desk_layout", {"web": ["desktop"]}),
    ("desk_style", {}), ("desk_style", {"key": "theme"}), ("desk_style", {"key": "theme", "value": True}), ("desk_style", {"key": "theme", "value": "x" * 101}),
    ("desk_style", {"key": "colour", "value": "red"}), ("desk_style", {"key": "radius", "value": "99"}), ("desk_style", {"key": "theme", "value": "nope"}),
    ("desk_key", {}), ("desk_key", {"key": "f1", "target": "none"}), ("desk_key", {"key": "f7", "target": "app:calc; x"}), ("desk_key", {"key": "f7", "target": "rm -rf"}),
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
    for name in ("desk_open", "desk_event", "desk_layout", "desk_style", "desk_key", "desk_remove", "desk_undo", "desk_popout", "desk_fault", "desk_close", "desk_size", "desk_drew"):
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
    """#68: the mark of a window is made from `busy` messages, which every page gets, a pop-out too, and from the snapshot of a page that comes later."""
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


def test_the_layer_endpoints_change_the_files_and_tell_every_page(site):
    w, ui = site
    s = SSE(ui)
    while s.next()[0] != "ready":
        pass
    stamp0 = get(ui, "/api/state")[2]["look"]["stamp"]
    assert post(ui, "desk_layout", {"web": "desktop"})[0] == 200
    assert w.ui.config["layout"]["web"] == "desktop"
    cfg = [m[2] for m in desk_events(s, 1, kind="config")]
    assert cfg and cfg[0]["config"]["layout"]["web"] == "desktop"
    assert post(ui, "desk_style", {"key": "theme", "value": "mocha"})[0] == 200
    assert post(ui, "desk_style", {"key": "wallpaper", "value": "dots"})[0] == 200
    assert post(ui, "desk_style", {"key": "radius", "value": 4})[0] == 200
    assert post(ui, "desk_style", {"key": "buttons", "value": "left"})[0] == 200
    looks = [m[2] for m in desk_events(s, 4, timeout=1, kind="look")]
    assert looks and looks[-1]["stamp"] != stamp0 and looks[-1]["tokens"]["wallpaper"] == "dots" and looks[-1]["tokens"]["radius"] == 4
    assert looks[-1]["theme"] == "mocha" and "nord" in looks[-1]["themes"] and looks[-1]["tokens"]["buttons"] == "left"
    css = get(ui, "/theme.css", token=False)[2].decode()
    assert "--win-radius: 4px" in css and "color-scheme: dark" in css                  # mocha is a dark palette, painted over whatever Omarchy had
    assert get(ui, "/api/desk")[2]["look"]["stamp"] == looks[-1]["stamp"]
    assert post(ui, "desk_style", {"key": "font-size", "value": "default"})[0] == 200
    s.close()


def test_key_remove_and_undo_are_the_chromes_own_controls(site):
    w, ui = site
    w.desk.open("calc")
    assert post(ui, "desk_key", {"key": "f7", "target": "app:calc"})[0] == 200
    assert w.ui.keys()["f7"] == "app:calc" and get(ui, "/api/desk")[2]["config"]["keys"]["f7"] == "app:calc"
    assert post(ui, "desk_key", {"key": "f7", "target": "default"})[0] == 200 and w.ui.keys()["f7"] == "none"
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


# ---- pop-outs: the slot is the event stream's ------------------------------------------------------------------------------------------------
def test_a_popout_holds_its_slot_for_the_life_of_its_stream_and_frees_it_after_a_grace(site):
    w, ui = site
    a, b = w.desk.open("calc"), w.desk.open("sysmon")
    assert post(ui, "desk_popout", {"win": a})[2] == {"ok": False}                      # opt-in: the policy's popouts is 0
    w.ck.gate.policy = P.effective(P.replace(P.DEV, popouts=1))
    assert post(ui, "desk_popout", {"win": a})[2] == {"ok": True} and post(ui, "desk_popout", {"win": b})[2] == {"ok": False}
    s = SSE(ui)                                                                          # a plain page's stream is not a pop-out's
    c = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=3)
    c.request("GET", f"/api/events?since=0&popout={a}", headers={"X-TMK-Token": ui.token})
    r = c.getresponse()
    assert r.status == 200
    assert r.readline().startswith(b"event: ready")                                      # no cockpit events are replayed to a pop-out
    r.readline()
    r.readline()
    w.ck._emit_ui({"title": "x", "blocks": [{"type": "text", "text": "x"}]})
    w.desk.event(b, w.win(b)["frame"]["rev"], key="p")
    w.desk.event(a, w.win(a)["frame"]["rev"], key="5")
    seen = []
    while len(seen) < 8:                                                                 # only desk messages, and only about its own window or the whole page
        assert r.readline() == b"event: desk\n"                                          # never a cockpit event
        seen.append(json.loads(r.readline()[6:]))
        r.readline()
        if seen[-1].get("win") == a and seen[-1]["type"] == "frame":
            break
    assert seen[-1]["win"] == a and all(m.get("win") in (None, a) for m in seen)
    assert not post(ui, "desk_popout", {"win": b})[2]["ok"]
    s.close()
    r.close()
    c.close()                                                                              # the pop-out's page went away
    deadline = time.time() + 3
    while not post(ui, "desk_popout", {"win": b})[2]["ok"] and time.time() < deadline:
        time.sleep(0.05)
    assert post(ui, "desk_popout", {"win": b})[2]["ok"], "the slot was never freed"


def test_a_popout_stream_needs_a_slot_and_a_valid_window(site):
    w, ui = site
    wid = w.desk.open("calc")
    for q, code in ((f"popout={wid}", 409), ("popout=calc", 400), ("popout=w1;x", 400), ("popout=w999", 409)):
        c = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=3)
        c.request("GET", f"/api/events?{q}", headers={"X-TMK-Token": ui.token})
        assert c.getresponse().status == code, q
        c.close()


def test_a_slot_asked_for_but_never_used_is_freed(site):
    w, ui = site
    ui.popout_wait = 0.2
    a, b = w.desk.open("calc"), w.desk.open("sysmon")
    w.ck.gate.policy = P.effective(P.replace(P.DEV, popouts=1))
    assert post(ui, "desk_popout", {"win": a})[2]["ok"]
    time.sleep(0.5)
    assert post(ui, "desk_popout", {"win": b})[2]["ok"]


# ---- the files the page is made of ---------------------------------------------------------------------------------------------------------
def test_the_new_files_are_served_with_the_pages_headers(site):
    _, ui = site
    for path, ctype in (("/desktop.js", "text/javascript"), ("/geometry.js", "text/javascript"), ("/desktop.css", "text/css")):
        st, r, body = get(ui, path, token=False)
        assert st == 200 and r.getheader("Content-Type").startswith(ctype) and body
        assert r.getheader("Content-Security-Policy") == webui.PAGE_CSP and r.getheader("X-Frame-Options") == "DENY"
    html = get(ui, "/", token=False)[2].decode()
    assert html.index('href="/style.css"') < html.index('href="/desktop.css"') < html.index('href="/theme.css"')
    assert html.index('src="/geometry.js"') < html.index('src="/desktop.js"') < html.index('src="/app.js"')
    for path in ("/desktop.js/../app.js", "/%2e%2e/desktop.js", "/web/desktop.js"):
        assert get(ui, path, token=False)[0] == 404


def test_no_script_builds_markup_runs_strings_or_sets_a_style_attribute():
    for name in ("app.js", "desktop.js", "geometry.js", "blocks.js"):
        js = (WEB / name).read_text()
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\"", "setAttribute(\"style\"", "cssText", "srcdoc"):
            assert bad not in js, (name, bad)
        assert not re.search(r"setAttribute\(\s*['\"]on", js) and not re.search(r"\.on[a-z]+\s*=\s*['\"]", js), name
    html = (WEB / "index.html").read_text()
    assert "style=" not in html and not re.search(r"\son[a-z]+\s*=", html) and not re.search(r"<script(?![^>]*\bsrc=)", html)
    for name in ("style.css", "desktop.css"):
        css = (WEB / name).read_text()
        assert "@import" not in css and "url(" not in css and "expression(" not in css, name


def test_the_page_names_windows_and_never_a_command():
    js = (WEB / "desktop.js").read_text() + (WEB / "blocks.js").read_text()      # a window's event and fault are sent by blocks.js, for both pages
    for needle in ("/api/desk_open", "/api/desk_event", "/api/desk_close", "/api/desk_fault", "/api/desk_popout", "/api/desk_layout", "/api/desk_style", "/api/desk_key",
                   "/api/desk_remove", "/api/desk_undo", "/api/desk"):
        assert needle in js
    assert "/api/submit" not in js and "/api/ui_event" not in js                           # a window sends ids, never a line or a command


def test_the_theme_stamp_follows_the_tokens_not_only_the_colours(site):
    _, ui = site
    first = get(ui, "/api/state")[2]["theme"]
    assert first != ""                                                                      # a desktop always has tokens
    ui.theme_poll = 0
    post(ui, "desk_style", {"key": "wallpaper", "value": "plain"})
    assert get(ui, "/api/state")[2]["theme"] != first


# ---- the geometry, run in node ---------------------------------------------------------------------------------------------------------------
GEOMETRY_CHECKS = r"""
const g = require(process.argv[1]);
const out = {};
const A = { w: 1000, h: 600 };
out.clamp_in = g.clampRect({ x: 10, y: 10, w: 300, h: 200 }, A);
out.clamp_out = g.clampRect({ x: 900, y: 590, w: 300, h: 200 }, A);
out.clamp_neg = g.clampRect({ x: -50, y: -9, w: 300, h: 200 }, A);
out.clamp_big = g.clampRect({ x: 0, y: 0, w: 4000, h: 4000 }, A);
out.clamp_small = g.clampRect({ x: 0, y: 0, w: 10, h: 10 }, A);
out.clamp_tiny_area = g.clampRect({ x: 5, y: 5, w: 400, h: 300 }, { w: 200, h: 100 });
out.zones = Object.fromEntries([[500, 3], [3, 300], [997, 300], [3, 3], [500, 0], [997, 3], [3, 597], [997, 597], [500, 300], [500, 597], [30, 3]].map(([x, y]) => [`${x},${y}`, g.snapZone({ x, y }, A)]));
out.rects = Object.fromEntries(["left", "right", "tl", "tr", "bl", "br", "max", "nope"].map((z) => [z, g.zoneRect(z, A, 10)]));
out.rect_nogap = g.zoneRect("left", A);
out.resize_se = g.resizeRect({ x: 100, y: 100, w: 300, h: 200 }, "se", 50, 40, A);
out.resize_nw = g.resizeRect({ x: 100, y: 100, w: 300, h: 200 }, "nw", -30, -20, A);
out.resize_min = g.resizeRect({ x: 100, y: 100, w: 300, h: 200 }, "e", -500, 0, A);
out.resize_minw = g.resizeRect({ x: 100, y: 100, w: 300, h: 200 }, "w", 500, 0, A);
out.resize_wall = g.resizeRect({ x: 100, y: 100, w: 300, h: 200 }, "se", 5000, 5000, A);
out.resize_wallnw = g.resizeRect({ x: 100, y: 100, w: 300, h: 200 }, "nw", -5000, -5000, A);
out.tile = Object.fromEntries([1, 2, 3, 4, 5, 7].map((n) => [n, g.tileRects(n, A, 8)]));
out.tile0 = g.tileRects(0, A, 8);
out.cascade = [0, 1, 2, 50].map((n) => g.cascade(n, { w: 400, h: 300 }, A));
const half = { x: 500, y: 0, w: 500, h: 600 }, one = { x: 508, y: 8, w: 300, h: 400 };
out.free_first = g.freeSpot({ w: 300, h: 400 }, half, []);
out.free_beside = g.freeSpot({ w: 170, h: 400 }, half, [one]);
out.free_below = g.freeSpot({ w: 300, h: 150 }, half, [one]);
out.free_none = g.freeSpot({ w: 300, h: 400 }, half, [one]);
out.place_canvas = g.placeNew(0, { w: 300, h: 400 }, A, [], half);
out.place_beside_in_area = g.placeNew(1, { w: 400, h: 300 }, A, [one], half);
out.place_clear_of_prompt = g.placeNew(1, { w: 400, h: 300 }, A, [one, { x: 0, y: 450, w: 500, h: 150 }], half);
out.place_cascade = g.placeNew(2, { w: 400, h: 580 }, A, [{ x: 0, y: 0, w: 1000, h: 600 }], half);
out.place_shrunk = g.placeNew(1, { w: 300, h: 580 }, A, [{ x: 500, y: 0, w: 500, h: 600 }, { x: 0, y: 470, w: 500, h: 130 }], half);
out.grabbed = g.grabbed({ x: 0, y: 0, w: 300, h: 200 }, { x: 800, y: 3 }, { x: 0, y: 0, w: 1000, h: 600 });
out.narrow = g.NARROW;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def geo():
    if NODE is None:
        pytest.skip("node is not installed")
    r = subprocess.run([NODE, "-e", GEOMETRY_CHECKS, str(WEB / "geometry.js")], capture_output=True, text=True, timeout=30, check=False, env={**os.environ, "HOME": REAL_HOME})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def inside(r, area=(1000, 600)):
    return r["x"] >= 0 and r["y"] >= 0 and r["x"] + r["w"] <= area[0] and r["y"] + r["h"] <= area[1]


def test_clamping_keeps_a_window_inside_and_at_least_the_minimum(geo):
    assert geo["clamp_in"] == {"x": 10, "y": 10, "w": 300, "h": 200}
    assert geo["clamp_out"] == {"x": 700, "y": 400, "w": 300, "h": 200}
    assert geo["clamp_neg"]["x"] == 0 and geo["clamp_neg"]["y"] == 0
    assert geo["clamp_big"] == {"x": 0, "y": 0, "w": 1000, "h": 600}
    assert (geo["clamp_small"]["w"], geo["clamp_small"]["h"]) == (240, 150)
    t = geo["clamp_tiny_area"]
    assert (t["w"], t["h"]) == (200, 100) and inside(t, (200, 100))                      # an area under the minimum: the area wins


def test_the_snap_zones_are_edges_and_corners(geo):
    z = geo["zones"]
    assert z["500,3"] == "max" and z["3,300"] == "left" and z["997,300"] == "right" and z["500,300"] == "" and z["500,597"] == ""
    assert z["3,3"] == "tl" and z["997,3"] == "tr" and z["3,597"] == "bl" and z["997,597"] == "br" and z["30,3"] == "tl" and z["500,0"] == "max"
    r = geo["rects"]
    assert r["max"] == {"x": 0, "y": 0, "w": 1000, "h": 600} and r["nope"] is None
    assert r["left"] == {"x": 10, "y": 10, "w": 485, "h": 580} and r["right"]["x"] == 505 and r["right"]["w"] == 485
    assert r["tl"] == {"x": 10, "y": 10, "w": 485, "h": 285} and r["br"] == {"x": 505, "y": 305, "w": 485, "h": 285}
    assert r["left"]["x"] + r["left"]["w"] + 10 == r["right"]["x"]                       # one gap between the halves, one at each edge
    assert all(inside(v) for k, v in r.items() if v)
    assert geo["rect_nogap"] == {"x": 0, "y": 0, "w": 500, "h": 600}


def test_resizing_moves_the_dragged_side_only_and_stops_at_the_minimum_and_the_walls(geo):
    assert geo["resize_se"] == {"x": 100, "y": 100, "w": 350, "h": 240}
    assert geo["resize_nw"] == {"x": 70, "y": 80, "w": 330, "h": 220}
    assert geo["resize_min"] == {"x": 100, "y": 100, "w": 240, "h": 200}
    assert geo["resize_minw"] == {"x": 160, "y": 100, "w": 240, "h": 200}                 # the right side stays at 400
    assert geo["resize_wall"] == {"x": 100, "y": 100, "w": 900, "h": 500}
    assert geo["resize_wallnw"] == {"x": 0, "y": 0, "w": 400, "h": 300}


def test_tiling_fills_the_area_without_overlap_or_leaving_it(geo):
    for n, rects in geo["tile"].items():
        assert len(rects) == int(n) and all(inside(r) for r in rects)
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                assert a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"] or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]
    assert geo["tile"]["1"] == [{"x": 8, "y": 8, "w": 984, "h": 584}] and geo["tile0"] == []
    assert len({r["y"] for r in geo["tile"]["4"]}) == 2 and len({r["x"] for r in geo["tile"]["4"]}) == 2


def test_new_windows_cascade_inside_the_area_and_a_grabbed_window_follows_the_pointer(geo):
    assert all(inside(r) for r in geo["cascade"])
    assert geo["cascade"][0] != geo["cascade"][1] and geo["cascade"][1]["x"] > geo["cascade"][0]["x"]
    g = geo["grabbed"]
    assert g["w"] == 300 and g["x"] == 800 - 240 and g["y"] == 3 - 14                      # the pointer keeps its relative place on the title bar (0.8 of the width)
    assert geo["narrow"] == 700


def test_a_new_window_takes_free_room_over_the_canvas_half_beside_the_open_ones_before_it_cascades(geo):
    def inside_half(r):
        return r["x"] >= 500 and inside(r)
    assert geo["free_first"] == {"x": 508, "y": 8, "w": 300, "h": 400}
    assert geo["place_canvas"] == geo["free_first"]                                    # the first one goes over the canvas half, not the console
    assert geo["free_beside"]["x"] == 8 + 300 + 8 + 500 and geo["free_beside"]["y"] == 8      # beside the open one, top aligned
    assert geo["free_below"] == {"x": 508, "y": 416, "w": 300, "h": 150}
    assert geo["free_none"] is None
    r = geo["place_beside_in_area"]                                                    # no room in the canvas half: free room elsewhere, never on the open window
    assert not (r["x"] < 808 and r["x"] + r["w"] > 508 and r["y"] < 408 and r["y"] + r["h"] > 8) and inside(r)
    r = geo["place_clear_of_prompt"]                                                   # the prompt (a taken box in the split layout) is not covered
    assert not (r["x"] < 500 and r["y"] + r["h"] > 450) and inside(r)
    r = geo["place_shrunk"]                                                            # a big window takes the free room a little smaller rather than cascade over the rest
    assert 240 <= r["w"] < 300 and r["h"] < 580 and r["y"] + r["h"] <= 470 and r["x"] + r["w"] <= 500
    assert inside_half(geo["place_cascade"])                                           # nothing is free: a cascade, still over the canvas half


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("name", ["app.js", "desktop.js", "geometry.js"])
def test_the_scripts_parse(name):
    r = subprocess.run([NODE, "--check", str(WEB / name)], capture_output=True, text=True, timeout=30, check=False, env={**os.environ, "HOME": REAL_HOME})
    assert r.returncode == 0, r.stderr


def test_desk_focus_stamps_the_window_as_the_one_used_last(site):
    w, ui = site
    first = w.desk.open("calc")
    w.desk.open("telemetry")
    assert w.desk.last_used() == "telemetry"
    assert post(ui, "desk_focus", {"win": first})[0] == 200 and w.desk.last_used() == "calc"
    assert post(ui, "desk_focus", {"win": "w99"})[0] == 200 and w.desk.last_used() == "calc"      # a window that is gone: ignored
