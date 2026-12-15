"""Done-when 3 of 7a: click to frame stays under the felt limit (p95 under 100 ms over 50 clicks) for a stopwatch and a todo app on the kernel engine while a `build` of a 20 KB tool holds
the live engine (a real Runtime, builds back to back for the whole run). The apps run in the lane, an engine of their own: the live engine's lock and turns are never theirs."""
import os
import statistics
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain
from test_desktop import World

from tmk import applane
from tmk import apps as A
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE) and os.path.exists(os.path.join(os.path.dirname(KERNEL_BIN), "lane", "microkernel.bin"))),
                                 reason="run ./build.sh first"), pytest.mark.xdist_group("runtime")]
CLICKS = 50

STOPWATCH = {
    "title": "Stopwatch", "state": {"t": 0, "running": False, "laps": []},
    "on": {"toggle": {"do": [{"set": {"running": "=not running"}}]},
           "lap": {"do": [{"set": {"t": "=t + 1", "laps": "=slice([fmt(t, 0)] + laps, 0, 8)"}}]},
           "reset": {"do": [{"set": {"t": 0, "running": False, "laps": []}}]}},
    "view": [{"type": "display", "text": '=str(t) + " s"', "sub": '="running" if running else "stopped"'},
             {"type": "buttons", "items": [{"label": "Start", "on_click": {"on": "toggle"}}, {"label": "Lap", "on_click": {"on": "lap"}}, {"label": "Reset", "on_click": {"on": "reset"}}]},
             {"type": "table", "columns": ["Lap"], "rows": {"each": "=laps", "item": {"id": "=i", "cells": ["=it"]}}}]}

TODO = {
    "title": "Todo", "state": {"items": [], "n": 0},
    "on": {"add": {"args": ["text"], "do": [{"if": '=strip(text) != ""', "then": [{"set": {"items": '=slice([strip(text) + " #" + str(n)] + items, 0, 20)', "n": "=n + 1"}}]}]},
           "clear": {"do": [{"set": {"items": []}}]}},
    "view": [{"type": "display", "text": '=str(len(items)) + " items"'},
             {"type": "table", "columns": ["Item"], "rows": {"each": "=items", "item": {"id": "=i", "cells": ["=it"]}}},
             {"type": "form", "fields": [{"name": "text", "label": "New", "type": "text", "value": ""}], "submit_label": "Add", "submit": {"on": "add", "with": ["=text"]}},
             {"type": "buttons", "items": [{"label": "Clear", "on_click": {"on": "clear"}}]}]}


def big_tool(name, lines=450):
    """About 20 KB of Tiny C: a function of many statements (the build takes a few seconds)."""
    body = "\n".join(f"    a = a + {i % 7}; if (a > 100000) a = a - 99999;" for i in range(lines))
    return f"int {name}(int argc, char **argv) {{\n    int a = 1;\n{body}\n    puti(a); puts(\"\"); return 0;\n}}\n"


class Builds(threading.Thread):
    """Builds of the 20 KB tool, one after another, until stopped; the span of each is kept."""

    def __init__(self, rt):
        super().__init__(daemon=True)
        self.rt, self.stop_now, self.spans, self.failed, self.began = rt, threading.Event(), [], [], threading.Event()

    def run(self):
        k = 0
        while not self.stop_now.is_set():
            src = big_tool(f"big{k}")
            t = time.perf_counter()
            self.began.set()
            r = self.rt.build(f"big{k}", src)
            self.spans.append((t, time.perf_counter()))
            if not r.get("ok"):
                self.failed.append(r)
            k += 1


def timed(w, wid, click):
    t = time.perf_counter()
    click()
    w.win(wid)["frame"]
    return time.perf_counter() - t


def p95(times):
    return sorted(times)[int(len(times) * 0.95) - 1]


def test_click_to_frame_stays_under_100_ms_while_a_build_of_a_20_kb_tool_holds_the_live_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("TMK_APP_ENGINE", "kernel")
    assert len(big_tool("x")) > 20_000
    rt = Runtime(str(tmp_path / "state"))
    w = World(tmp_path, (FakeBrain("b", []),), runtime=rt)
    try:
        w.ui.put_app("stopwatch", STOPWATCH, "user")
        w.ui.put_app("todo", TODO, "user")
        applane.ready()
        sw, td = w.desk.open("stopwatch"), w.desk.open("todo")
        assert isinstance(w.desk._wins[sw].inst, A.KernelInstance) and isinstance(w.desk._wins[td].inst, A.KernelInstance)
        form = next(b["id"] for b in w.win(td)["frame"]["blocks"] if b["type"] == "form")
        labels = ["Start", "Lap", "Lap", "Reset"]
        for _ in range(3):      # (warm: the first events read the weights into the caches)
            w.press(sw, "Lap")
            w.desk.event(td, w.win(td)["frame"]["rev"], block=form, values={"text": "warm"})
        builds = Builds(rt)
        builds.start()
        assert builds.began.wait(10)
        time.sleep(0.2)      # (the build is in the engine)
        start = time.perf_counter()
        times = {"stopwatch": [], "todo": []}
        for k in range(CLICKS):
            times["stopwatch"].append(timed(w, sw, lambda k=k: w.press(sw, labels[k % 4])))
            times["todo"].append(timed(w, td, lambda k=k: w.desk.event(td, w.win(td)["frame"]["rev"], block=form, values={"text": f"item {k}"})))
        end = time.perf_counter()
        builds.stop_now.set()
        builds.join(60)
        assert not builds.is_alive() and not builds.failed, builds.failed
        inside = sum(max(0.0, min(e, end) - max(s, start)) for s, e in builds.spans)
        print(f"{len(builds.spans)} builds of a {len(big_tool('x')) // 1000} KB tool, {sum(e - s for s, e in builds.spans) / len(builds.spans):.1f} s each; clicks ran {end - start:.1f} s, {inside / (end - start):.0%} of it in a build")
        for name, t in times.items():
            print(f"{name}: click to frame median {statistics.median(t) * 1000:.1f} ms, p95 {p95(t) * 1000:.1f} ms, max {max(t) * 1000:.1f} ms")
            assert len(t) == CLICKS and p95(t) < 0.1, (name, sorted(t)[-5:])
        assert inside / (end - start) > 0.9      # a build was running during the clicks (builds go back to back)
        assert w.win(td)["frame"]["blocks"][0]["text"] == "20 items"
    finally:
        w.ck.close()
