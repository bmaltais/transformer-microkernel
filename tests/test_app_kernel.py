"""The kernel engine of an app (`KernelInstance`, tmk/apps.py; the lane, tmk/applane.py): what the parity test (tests/test_app_parity.py) does not say. A face calls a handler
a trigger names, on both engines; a trigger's requests are not the user's own; a click is drawn within the felt limit with the engine warm; the lane's engine starts in seconds."""
import os
import statistics
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import apps as A
from tmk.kernel import KERNEL_BIN

pytestmark = pytest.mark.skipif(not (Path(KERNEL_BIN).parent / "lane" / "microkernel.bin").exists(), reason="run ./build.sh first")

FACE = {"title": "T", "face": "<p>x</p>", "state": {"n": 0, "seen": ""},
        "on": {"hit": {"args": ["k"], "do": [{"set": {"n": "=n + k"}}, {"ask": "q {n}", "into": "seen"}]}},
        "triggers": [{"at": "open", "on": "hit", "with": [1]}]}


@pytest.mark.parametrize("engine", [A.Instance, A.KernelInstance])
def test_a_face_calls_the_handler_of_a_trigger_by_its_name_on_both_engines(engine):
    inst = engine("t", FACE, clock=lambda: 1_700_000_000.0)
    inst.start({})
    effects = inst.call("hit", {"k": 5}, inst.epoch)
    assert inst.state["n"] == 5 and [(e.kind, e.text, e.attended) for e in effects] == [("request", "q 5", True)]      # (the face's call is the user's own)
    assert [(e.kind, e.text, e.attended) for e in inst.opened()] == [("request", "q 6", False)]      # (a trigger's is not)


def test_a_request_of_a_trigger_inside_a_click_is_not_the_users_own():
    d = {"title": "T", "state": {"n": 0, "a": "", "b": ""}, "on": {"go": {"do": [{"set": {"n": 2}}, {"ask": "mine", "into": "a"}]}, "t": {"do": [{"ask": "theirs", "into": "b"}]}},
         "triggers": [{"when": "=n >= 2", "on": "t"}], "view": [{"type": "text", "text": "x"}]}
    for engine in (A.Instance, A.KernelInstance):
        inst = engine("t", d, clock=lambda: 1_700_000_000.0)
        assert [(e.text, e.attended) for e in inst._call("go", [], "event")] == [("mine", True), ("theirs", False)], engine


def test_a_click_is_drawn_within_the_felt_limit_with_the_engine_warm_and_the_lane_starts_in_seconds():
    from tmk import applane
    applane.stop()
    start = applane.ready()
    assert start < 15, start      # (a copy of a built engine: 2 s on this machine; the first start of all builds it, which takes longer)
    d = {"title": "T", "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}}, "view": [{"type": "display", "text": "=n"}, {"type": "buttons", "items": [{"label": "+", "on_click": {"on": "inc"}}]}]}
    inst = A.KernelInstance("t", d)
    inst.start({})
    inst.event(inst.frame()["rev"], block=1, item=0)      # (the first event reads the weights into the caches)
    times = []
    for _ in range(50):
        t = time.perf_counter()
        inst.event(inst.frame()["rev"], block=1, item=0)
        inst.frame()
        times.append(time.perf_counter() - t)
    times.sort()
    assert inst.state["n"] == 51
    print(f"engine start {start:.2f} s; click to frame: median {statistics.median(times) * 1000:.1f} ms, p95 {times[47] * 1000:.1f} ms")
    assert times[47] < 0.1, times[47]
