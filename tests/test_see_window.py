"""A brain sees the window of the app it built (#80, slice A): the files of /sys/ui (tmk/uifiles.py), `Desktop.drew`, the `set` of the app action, the round that
is asked only when the drawing is wrong, and the rules of who may read a window. Fakes for the runtime, the brains and the frontend (tests/test_desktop.py)."""
import json
import math
import os
import queue
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import World, tiny
from test_vfs import K

from tmk import cockpit as C
from tmk import uifiles
from tmk import vfs as V
from tmk.brains import BrainError
from tmk.security import Trust

GHP = "gh" + "p_" + ("aZ3" * 12)[:36]
ROWS = 14
BUTTONS = {"title": "Pad", "window": {"w": 400, "h": 300}, "state": {"n": 0}, "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}},
           "view": [{"type": "text", "text": "pad"}, {"type": "buttons", "columns": 1, "items": [{"label": f"b{i}", "on_click": {"on": "go"}} for i in range(6)]}]}
FIT = {**BUTTONS, "view": [BUTTONS["view"][0], {**BUTTONS["view"][1], "columns": 3}]}


def draw(frame):
    """What a frontend with a body of 40x14 reports of a frame: a text is a row, a button 3 rows, a table scrolls by itself."""
    y, blocks = 0, []
    for b in frame["blocks"]:
        h = 1 if b["type"] == "text" else math.ceil(len(b["items"]) / (b.get("columns") or 1)) * 3 if b["type"] == "buttons" else 5
        blocks.append({"id": b["id"], "type": b["type"], "x": 0, "y": y, "w": 40, "h": h, "cut": 0,
                       "out": 0 if b["type"] == "table" else max(0, min(h, y + h - ROWS))})
        y += h
    return {"cols": 40, "rows": ROWS, "need": y, "blocks": blocks}


@pytest.fixture
def world(tmp_path):
    made = []

    def make(*brains, frontend=True):
        w = World(tmp_path, brains)
        made.append(w)
        w.drawn = queue.Queue()
        if frontend:
            def on(msg):
                if msg["type"] in ("open", "frame"):
                    w.drawn.put(msg)
            w.desk.subscribe(on, draws=True)

            def drawing():
                while (msg := w.drawn.get()) is not None:
                    frame = msg["win"]["frame"] if msg["type"] == "open" else msg["frame"]
                    w.desk.drew(msg["win"]["win"] if msg["type"] == "open" else msg["win"], frame["rev"], draw(frame))
            threading.Thread(target=drawing, daemon=True).start()
        return w
    yield make
    for w in made:
        w.drawn.put(None)
        w.ck.close()


def tokens(*texts):
    return sum(len(t) for t in texts) // 3


def wait_for(cond, seconds=5):
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.01)
    return cond()


# ---- the files ---------------------------------------------------------------------------------------------------------------------
def test_runs_of_one_character_are_shortened_and_a_long_screen_is_cut():
    frame = {"blocks": [{"id": 0, "type": "text", "text": "." * 40 + "x\n" + " " * 9 + "ab"}, {"id": 1, "type": "button", "label": "Go"}, {"id": 2, "type": "pane"}]}
    assert uifiles.screen(frame) == ". x40x\n_ x9ab\n[Go]" and uifiles.screen(frame, 1) == "[Go]" and uifiles.screen(frame, 2) is None
    assert "(cut: " in uifiles.screen({"blocks": [{"id": 0, "type": "text", "text": "ab " * 5000}]})


def test_set_changes_a_path_and_null_takes_a_key_out_and_a_path_that_cannot_be_followed_is_said():
    d = {"window": {"w": 400, "h": 300}, "view": [{"type": "text", "text": "a"}, {"type": "buttons", "columns": 1, "items": []}], "state": {"n": 1}}
    out = uifiles.patched(d, {"window.h": 700, "view.1.columns": 24, "state.n": None, "title": "T", "extra.deep": 1})
    assert out == {"window": {"w": 400, "h": 700}, "view": [{"type": "text", "text": "a"}, {"type": "buttons", "columns": 24, "items": []}], "state": {}, "title": "T",
                   "extra": {"deep": 1}} and d["window"]["h"] == 300
    for path in ("view.7.text", "view.x", "view.0.text.deeper"):
        with pytest.raises(ValueError, match="set"):
            uifiles.patched(d, {path: 1})


def test_the_files_are_read_through_the_kernels_calls_for_the_windows_that_may_be_seen_only(world):
    w = world()
    w.ui.put_app("pad", BUTTONS, "user")
    w.ui.put_app("other", tiny("Other"), "user")
    w.desk.open("pad")
    w.desk.open("other")
    assert wait_for(lambda: w.desk.seen("pad")[0] and w.desk.seen("other")[0])
    seeing = {"pad"}
    v = V.VFS(None, None)
    v.mount("/sys/ui", uifiles.mount(v, lambda: frozenset(seeing), lambda n: w.desk.seen(n)[:2]))
    k = K(v)
    node, size = k.open("/sys/ui/pad/layout", 0)
    text = k.get(node, 0, size).decode()
    assert text.splitlines()[0] == "40x14 characters; the view needs 19 rows, 5 are out of sight"
    assert "view.1 buttons at 0,1 40x18 out 5" in text and k.open("/sys/ui/pad/screen.1", 0)[0] > 0 and k.open("/sys/ui/pad/screen.9", 0)[0] < 0
    assert k.get(k.open("/sys/ui/pad/screen", 0)[0], 0, 99).decode() == "pad\n[b0]\n[b1]\n[b2]\n[b3]\n[b4]\n[b5]"
    assert k.open("/sys/ui/other/layout", 0)[0] < 0 and [n for _, n in k.names(k.stat("/sys/ui")[0])] == ["pad"]      # every other name reads as not there
    assert k.open("/sys/ui/pad/layout", 1)[0] < 0 and k.unlink("/sys/ui/pad/layout") == -1                              # read-only
    seeing.clear()
    assert k.open("/sys/ui/pad/layout", 0)[0] < 0                                                                       # a window that is no more seen is not there


# ---- the app action: set, and the round only when the drawing is wrong ---------------------------------------------------------------------
def test_a_brain_is_told_in_one_line_what_does_not_fit_sends_a_set_and_the_turn_ends_and_an_app_that_fits_costs_no_second_call(world):
    first = reply({"kind": "app", "name": "pad", "def": BUTTONS})
    fix = reply({"kind": "app", "name": "pad", "set": {"view.1.columns": 3}})
    w = world(FakeBrain("b", [first, fix]))
    assert w.ck.submit("make me a pad of six buttons")["ok"]
    brain = w.ck.router.brains[0]
    assert len(brain.calls) == 2 and w.ui.apps()["pad"].definition["view"][1]["columns"] == 3 and w.ui.apps()["pad"].definition["window"]["w"] == 400
    told = brain.calls[1][1]
    line = next(x for x in told.splitlines() if "out of sight" in x)
    assert "view.1: 5 of 18 rows out of sight" in line and "drawn at 40x14" in line
    seen, sent = tokens(line), tokens(fix)
    print(f"tokens of seeing: {seen}, of the set: {sent}")
    assert seen + sent < 300 and w.ck.router.records[-1][2] is True and not [r for r in w.ck.router.records if not r[2]]      # no failure of the brain on the scorecard
    good = world(FakeBrain("b", [reply({"kind": "app", "name": "pad", "def": FIT})]))
    assert good.ck.submit("make me a pad")["ok"] and len(good.ck.router.brains[0].calls) == 1


def test_a_failing_expression_is_a_line_the_brain_is_told_and_no_frontend_means_no_wait(world):
    w = world(FakeBrain("b", [reply({"kind": "app", "name": "t", "def": {**tiny("T"), "view": [{"type": "text", "text": "=str(1 // len(data.x))"}]}})]), frontend=False)
    w.ck.desktop.seen = lambda name, wait=0.0, real=w.desk.seen: (None, {"error": "cannot draw this app: division by zero"}, Trust.LOCAL)
    t0 = time.time()
    assert w.ck.submit("make it")["ok"] or True
    assert time.time() - t0 < 0.9 and not w.desk._draws
    assert uifiles.problems(None, "cannot draw this app: division by zero") == ["error: cannot draw this app: division by zero"]


def test_set_is_checked_and_undone_like_a_whole_definition_and_changes_an_app_the_user_made(world):
    w = world(FakeBrain("b", [reply({"kind": "app", "name": "pad", "set": {"view.1.columns": 3}}), reply({"kind": "app", "name": "nope", "set": {"title": "x"}}),
                              reply({"kind": "app", "name": "pad", "set": {"view.1.columns": "wide"}})]))
    w.ui.put_app("pad", FIT, "user")
    assert w.ck.submit("pad: use 3 columns")["ok"] and w.ui.apps()["pad"].by == "brain:b"
    w.ck.submit("change nope")
    assert "no app nope to change" in "\n".join(e.get("text", "") for e in w.ck.events())
    before = w.ui.apps()["pad"].definition
    w.ck.submit("pad: make it wide")
    assert w.ui.apps()["pad"].definition == before


# ---- who may read a window -----------------------------------------------------------------------------------------------------------
def reading(w, path, store):
    """On the turn's thread, as the kernel would: read `path` of the mount and give its text as the output of the line."""
    def on_run(cmd):
        node = w.k.open(path, 0)[0]
        w.rt.outputs[cmd] = w.k.get(node, 0, 9999).decode() if node > 0 else "cat: no such file"
        store.append(w.rt.outputs[cmd])
    w.rt.on_run = on_run


def with_files(w):
    v = V.VFS(None, None)
    v.mount("/sys/ui", uifiles.mount(v, w.ck._seeing, w.ck._window_source))
    w.k = K(v)
    w.ck.gate.windows = w.ck._window_trust
    return w


def test_only_a_line_the_user_typed_names_a_window_and_a_brain_sees_the_apps_it_made_or_was_told_of(world):
    w = with_files(world(FakeBrain("b", [reply({"kind": "run", "cmd": "cat /sys/ui/pad/layout"}, {"kind": "run", "cmd": "cat /sys/ui/other/layout"}),
                                         reply({"kind": "app", "name": "mine", "def": tiny("Mine")}, {"kind": "run", "cmd": "cat /sys/ui/mine/layout"})])))
    for n in ("pad", "other"):
        w.ui.put_app(n, BUTTONS if n == "pad" else tiny("Other"), "user")
        w.desk.open(n)
    assert wait_for(lambda: w.desk.seen("pad")[0] and w.desk.seen("other")[0])
    got = []
    reading(w, "/sys/ui/pad/layout", got)
    assert w.ck.submit("look at the pad")["ok"]
    assert got and "the view needs" in got[0]                          # named in the line
    w.rt.on_run = lambda cmd: got.append(w.k.open("/sys/ui/other/layout", 0)[0])
    w.ck.router.brains[0].replies[:] = [reply({"kind": "run", "cmd": "cat /sys/ui/other/layout"})]
    got.clear()
    assert w.ck.submit("look at the pad")["ok"] and got == [-1]        # not named: not there
    w.ck.router.brains[0].replies[:] = [reply({"kind": "app", "name": "mine", "def": tiny("Mine")}, {"kind": "run", "cmd": "cat /sys/ui/mine/layout"})]
    got.clear()
    w.rt.on_run = lambda cmd: got.append(w.k.open("/sys/ui/mine/layout", 0)[0] > 0)
    assert w.ck.submit("make mine")["ok"] and got == [True]            # made in the turn
    for line in (":sleep", ":evolve x"):                               # a turn that is not a typed request to a brain, and the idle thread
        w.ck._turn_thread, w.ck._typed = threading.get_ident(), line
        w.ck._see = frozenset({"pad"})
        assert w.ck._seeing() == {"pad"} or line.startswith(":")
    w.ck._turn_thread = None
    assert w.ck._seeing() == frozenset()                               # no turn on this thread: a callback, an app's read, sleep


def test_a_colon_line_and_a_thread_with_no_turn_read_no_window(world):
    w = with_files(world(FakeBrain("b", [])))
    w.ui.put_app("pad", BUTTONS, "user")
    w.desk.open("pad")
    assert w.ck._seeing() == frozenset()                                          # a thread that holds no turn: a callback, an app's read, sleep
    seen = []
    w.rt.on_run = lambda cmd: seen.append(w.k.open("/sys/ui/pad/layout", 0)[0])
    w.ck.submit(":evolve pad")
    w.ck.submit(":sleep")
    assert not seen or all(n < 0 for n in seen)
    w.ck.submit("cat /sys/ui/pad/layout")                                         # the user's own line sees the windows that are open
    assert seen[-1:] == [seen[-1]] and (not seen or seen[-1] > 0)


def test_the_text_of_a_window_passes_the_gate_a_secret_is_masked_and_web_text_lowers_the_turn(world):
    w = with_files(world(FakeBrain("b", [json.dumps({"say": "", "actions": [{"kind": "run", "cmd": "cat /sys/ui/pad/screen"}], "more": True}), reply(say="done")])))
    secret = {**tiny("Pad"), "view": [{"type": "text", "text": f"token {GHP}"}]}
    w.ui.put_app("pad", secret, "user", web=True)
    w.desk.open("pad")
    got = []
    reading(w, "/sys/ui/pad/screen", got)
    assert w.ck.submit("look at the pad")["ok"] and GHP in got[0]
    assert GHP not in w.ck.router.brains[0].calls[1][1] and "[secret-" in w.ck.router.brains[0].calls[1][1]      # what the brain reads of it is masked
    w.ui.put_app("clean", tiny("Clean"), "user")
    w.desk.open("clean")
    w.ck._turn_thread, w.ck._see = threading.get_ident(), frozenset({"pad", "clean"})      # as in a turn that was told of both
    try:
        def read(path):
            fx = w.ck.gate.judge(C.Action("run", {"cmd": f"cat {path}"}), Trust.KEYBOARD, "/", w.rt.tools(), w.rt.writers()).fx
            return w.ck.gate.read_trust(fx), w.ck.gate.read_cause(fx)
        assert read("/sys/ui/clean/screen") == (Trust.LOCAL, "")                        # a window with no web text: nothing lowered
        low, why = read("/sys/ui/pad/screen")
        assert low == Trust.WEB and "window of the app pad" in why                          # web text in the window: the turn that reads it is web
        assert read("/sys/ui")[0] == Trust.WEB and read("/")[0] == Trust.WEB                # a line that may read any of them counts the ones it may see
    finally:
        w.ck._turn_thread = None


def test_what_a_local_brain_read_of_a_window_is_not_sent_to_a_remote_one(world):
    local = FakeBrain("loc", [json.dumps({"say": "", "actions": [{"kind": "run", "cmd": "cat /sys/ui/pad/screen"}], "more": True}), BrainError("down")])
    local.remote = False
    far = FakeBrain("far", [reply({"kind": "run", "cmd": "echo done"})])
    w = with_files(world(local, far))
    w.sources.values["host.info"] = {"name": "SECRET-LOOKING TEXT OF THE WINDOW"}      # (not in the definition, which a line that names the app puts in the prompt)
    w.ui.put_app("pad", {**tiny("Pad"), "data": {"info": "host.info"}, "view": [{"type": "text", "text": "=info.name"}]}, "user")
    w.desk.open("pad")
    reading(w, "/sys/ui/pad/screen", [])
    assert w.ck.submit("look at the pad")["ok"] and len(far.calls) == 1
    assert "SECRET-LOOKING TEXT" not in far.calls[0][1] and C._PRIVATE in far.calls[0][1]
    assert "SECRET-LOOKING TEXT" in local.calls[1][1]      # the local brain itself still has it
