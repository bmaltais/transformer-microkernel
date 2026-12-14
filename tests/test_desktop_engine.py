"""A quiet line of an app against the real engine: the text of `wc` reaches the app's state, and the session is as it was (one engine, a few seconds)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeRouter
from test_desktop import Clock, Sources

from tmk import cockpit as C
from tmk import desktop as D
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.security import Trust
from tmk.store import DirStore
from tmk.style import StyleLayer
from tmk.uilayer import UILayer

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"), pytest.mark.xdist_group("runtime")]
H = bytes(range(32))


def test_a_quiet_wc_result_reaches_the_state_of_an_app_and_leaves_the_session_alone(tmp_path):
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([]), DirStore(tmp_path / "docs"))
    try:
        rt.write_file("/f", "one two three\nfour\n")
        clock = Clock()
        desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), Sources(), monotonic=clock, thread=False)
        ck.desktop = desk
        desk.ui.put_app("w", {"title": "W", "state": {"out": "", "seen": ""}, "tick": 500,
                              "on": {"start": {"do": [{"run": "wc /f", "into": "out"}]}, "tick": {"do": []}, "ready": {"args": ["v"], "do": [{"set": {"seen": "=v"}}]}},
                              "view": [{"type": "text", "text": "=out"}, {"type": "text", "text": "=seen"}]}, "user")
        before = (rt.stats()["context_tokens"], list(ck.events()), rt.cwd())
        wid = desk.open("w")
        frame = next(w for w in desk.snapshot()["windows"] if w["win"] == wid)["frame"]
        assert frame["blocks"][0]["text"].split()[:3] == ["2", "4", "19"] and "/f" in frame["blocks"][0]["text"] and frame["blocks"][1]["text"] == "out"
        assert (rt.stats()["context_tokens"], list(ck.events()), rt.cwd()) == before            # undone: no token stays, no line in the history
        q = ck.peek("cat /f > /g", Trust.LOCAL)
        assert q.text is None and "a quiet line only reads" in q.problem and "/g" not in rt.paths("/")
        too_big = ck.peek("wc /f", Trust.LOCAL)
        assert too_big.text is not None and too_big.trust == Trust.LOCAL
    finally:
        ck.close()


def test_a_use_reads_quietly_in_the_real_engine_and_names_the_line_that_would_remove_the_file(tmp_path):
    from tmk import appspec
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([]), DirStore(tmp_path / "docs"))
    try:
        rt.write_file("/f", "one two\n")
        desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        ck.desktop = desk
        desk.ui.put_app("w", {"title": "W", "state": {"out": ""}, "on": {"look": {"do": [{"run": "wc /f", "into": "out"}]}, "wipe": {"do": [{"run": "rm /f"}]}},
                              "view": [{"type": "text", "text": "=out"}, {"type": "buttons", "items": [{"label": "Look", "on_click": {"on": "look"}}, {"label": "Wipe", "on_click": {"on": "wipe"}}]}]}, "user")
        desk.open("w")
        with desk.using("w", Trust.MODEL, lambda s: None) as win:
            right, of, wrong, free = appspec.play_lines(win, ["[Look] | ~ /f", "[Wipe] | ! run rm /f"], win.wait)
        assert (right, of, wrong, free) == (2, 2, [], False) and [str(e.text) for e in win.named] == ["rm /f"]      # read for real, the removal only named
        assert rt.read_file("/f", 100) == b"one two\n"
    finally:
        ck.close()
