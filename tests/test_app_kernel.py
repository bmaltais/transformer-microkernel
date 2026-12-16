"""The app engine (`Instance`, tmk/apps.py; the lane, tmk/applane.py). A face calls a handler
a trigger names; a trigger's requests are not the user's own; a click is drawn within the felt limit with the engine warm; the lane's engine starts in seconds."""
import os
import statistics
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import applane
from tmk import apps as A
from tmk.kernel import KERNEL_BIN

pytestmark = pytest.mark.skipif(not (Path(KERNEL_BIN).parent / "lane" / "microkernel.bin").exists(), reason="run ./build.sh first")

FACE = {"title": "T", "face": "<p>x</p>", "state": {"n": 0, "seen": ""},
        "on": {"hit": {"args": ["k"], "do": [{"set": {"n": "=n + k"}}, {"ask": "q {n}", "into": "seen"}]}},
        "triggers": [{"at": "open", "on": "hit", "with": [1]}]}


def test_a_face_calls_the_handler_of_a_trigger_by_its_name():
    inst = A.Instance("t", FACE, clock=lambda: 1_700_000_000.0)
    inst.start({})
    effects = inst.call("hit", {"k": 5}, inst.epoch)
    assert inst.state["n"] == 5 and [(e.kind, e.text, e.attended) for e in effects] == [("request", "q 5", True)]      # (the face's call is the user's own)
    assert [(e.kind, e.text, e.attended) for e in inst.opened()] == [("request", "q 6", False)]      # (a trigger's is not)


def test_a_request_of_a_trigger_inside_a_click_is_not_the_users_own():
    d = {"title": "T", "state": {"n": 0, "a": "", "b": ""}, "on": {"go": {"do": [{"set": {"n": 2}}, {"ask": "mine", "into": "a"}]}, "t": {"do": [{"ask": "theirs", "into": "b"}]}},
         "triggers": [{"when": "=n >= 2", "on": "t"}], "view": [{"type": "text", "text": "x"}]}
    inst = A.Instance("t", d, clock=lambda: 1_700_000_000.0)
    assert [(e.text, e.attended) for e in inst._call("go", [], "event")] == [("mine", True), ("theirs", False)]


def test_a_click_is_drawn_within_the_felt_limit_with_the_engine_warm_and_the_lane_starts_in_seconds():
    from tmk import applane
    applane.stop()
    t0 = time.perf_counter()
    assert applane.lane().up.wait(applane.START_WAIT)
    start = time.perf_counter() - t0
    assert start < 15, start      # (a copy of a built engine: 2 s on this machine; the first start of all builds it, which takes longer)
    d = {"title": "T", "state": {"n": 0}, "on": {"inc": {"do": [{"set": {"n": "=n + 1"}}]}}, "view": [{"type": "display", "text": "=n"}, {"type": "buttons", "items": [{"label": "+", "on_click": {"on": "inc"}}]}]}
    inst = A.Instance("t", d)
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


def test_a_lane_that_cannot_open_answers_every_event_at_once_with_one_sentence(tmp_path):
    from tmk import applane
    lane = applane.Lane(base=str(tmp_path / "nothing"))
    t = time.perf_counter()
    for _ in range(3):
        with pytest.raises(applane.LaneError, match="the app engine could not start: .*nothing"):
            lane.run(applane.snapshot("t", "call h", {}, {}, {}, 0, 0))
    assert time.perf_counter() - t < 5      # (not START_WAIT for each)
    assert applane.lane() is not lane      # and the process's lane does not stand in for it


def test_a_lane_that_could_not_open_is_tried_again_after_30_s_not_before(tmp_path, monkeypatch):
    from tmk import applane
    failed = applane.Lane(base=str(tmp_path / "nothing"))
    with pytest.raises(applane.LaneError):
        failed.run(applane.snapshot("t", "call h", {}, {}, {}, 0, 0))
    made = []
    monkeypatch.setattr(applane, "Lane", lambda: made.append(1) or failed)      # (no real engine: only whether lane() makes one)
    monkeypatch.setattr(applane, "_lane", failed)
    assert applane.lane() is failed and made == []      # within 30 s: the same sentence at once
    failed.failed -= 31
    applane.lane()
    assert made == [1]      # after it: made anew (a full disk freed, a build done)
    monkeypatch.setattr(applane, "_lane", None)


def test_the_sweep_keeps_a_built_folder_another_checkout_opened_lately_and_a_live_process_folder(tmp_path):
    from tmk import applane
    old, fresh, mine, dead, live = (tmp_path / n for n in ("lane-built-old", "lane-built-fresh", "lane-built-mine", "lane-99999999-x", f"lane-{os.getpid()}-x"))
    for d in (old, fresh, mine, dead, live):
        d.mkdir()
    long_ago = time.time() - applane.KEEP - 60
    os.utime(old, (long_ago, long_ago))
    os.utime(mine, (long_ago, long_ago))
    applane._sweep(tmp_path, mine)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([fresh.name, mine.name, live.name])      # a built folder is swept by its age alone, a process folder by its pid alone, the one in use never

def test_an_event_that_runs_past_the_lanes_limit_costs_the_whole_limit_and_the_last_good_frame_stays(monkeypatch):
    class Over:      # (an event that aborts at the limit or times out, as a handler that runs past 24M tokens does)
        def run(self, *a, **k):
            raise applane.LaneError("the app took too long")
    d = {"title": "T", "state": {"n": 0}, "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}}, "view": [{"type": "text", "text": "=n"}]}
    inst = A.Instance("t", d)
    good = inst.frame()
    assert good["blocks"][0]["text"] == "0" and not good["error"]
    inst._tokens[0] = 0
    monkeypatch.setattr(applane, "lane", lambda: Over())
    inst._event("go", "event", True)
    inst._dirty = True
    late = inst.frame()      # (the engine's time is no fault of the definition: the last good blocks stay, the error beside them, and the next look draws again)
    assert late["blocks"] == good["blocks"] and "too long" in late["error"] and inst._dirty
    assert inst._tokens[0] == 2 * applane.LIMIT      # (each abort counts the whole limit)


def test_the_function_names_a_variable_may_not_take_are_the_kernels_table():
    import re
    table = re.search(r'ap_ft\[\] = "(.*?)";', (Path(__file__).parent.parent / "kernel" / "builtins" / "app.c").read_text().replace('"\n    "', ""), re.DOTALL)[1]
    assert A.FUNCTION_NAMES == {re.sub(r"\d+$", "", word) for word in table.split()}


def test_every_expression_of_a_definition_is_checked_by_the_lane_and_an_install_needs_it_up(monkeypatch):
    d = {"title": "T", "state": {"n": 0}, "view": [{"type": "text", "text": "=n + zz"}]}
    with pytest.raises(A.AppError, match=r"view\[0\].text: unknown name 'zz'"):
        A.validate_app(d)
    assert A.validate_app(d, expressions=False) is d      # (the structure only: the layer's re-read of a document that was checked at install)
    d["view"][0]["text"] = "=n + 1"
    assert A.validate_app(d) is d

    class Down:
        def run(self, *a, **k):
            raise applane.LaneError("the app engine is not running")
    monkeypatch.setattr(applane, "lane", lambda: Down())
    with pytest.raises(A.AppError, match="the app engine is not running"):
        A.validate_app(d)
    assert A.validate_app({"title": "T", "view": [{"type": "text", "text": "plain"}]})      # (nothing to check: the lane is not asked)
