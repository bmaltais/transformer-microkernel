"""tmk/scheduler.py: placement as a table, lanes, priorities, cancel, close, the remote and its fallback, background priority;
then the real engine: cpu, cuda and auto give the same tokens, and a live shell keeps answering while a batch runs."""
import concurrent.futures
import os
import subprocess
import sys
import tempfile
import threading
import time

import pytest

import run as run_py
from tmk import runner
from tmk.hardware import Gpu, Hardware, probe, set_backend
from tmk.scheduler import (
    BACKGROUND,
    NORMAL,
    URGENT,
    Scheduler,
    background_cpus,
    lower_priority,
    place,
)

WAIT = 20   # seconds: a bound for a wait that normally ends at once


def make_hw(gpu=True, cores=6, smt=2):
    groups = tuple(tuple(c + k * cores for k in range(smt)) for c in range(cores))
    return Hardware("Linux", "x86_64", "avx2", "avx2", "Test CPU", cores * smt, cores, groups, 16 << 30,
                    Gpu("Fake", 1, 24 << 30, 20 << 30, 6144) if gpu else None, "" if gpu else "no CUDA device", (40, 20), "abc")


@pytest.fixture(autouse=True)
def reset():
    set_backend()
    yield
    set_backend()


@pytest.mark.parametrize("n,gpu,device,jobs,busy,remote,want", [
    (279, True, "auto", 12, False, None, "cpu"),         # 40 + 20 x 12 = 280: the engine's own threshold
    (280, True, "auto", 12, False, None, "cuda"),
    (60, True, "auto", 1, False, None, "cuda"),
    (59, True, "auto", 1, False, None, "cpu"),
    (1000, True, "auto", 12, True, None, "cpu"),         # a busy GPU and nowhere else to go
    (1000, True, "auto", 12, True, "r", "remote"),       # a busy GPU, a remote
    (1000, False, "auto", 12, False, "r", "remote"),     # no GPU here, a remote
    (1000, False, "auto", 12, False, None, "cpu"),
    (279, False, "auto", 12, False, "r", "cpu"),         # too small for any GPU, the remote's too
    (1000, True, "auto", 12, False, "r", "cuda"),        # the local GPU first
    (5, True, "cpu", 12, False, "r", "cpu"),             # an explicit device wins, whatever the size
    (5000, True, "cpu", 12, False, "r", "cpu"),
    (5, True, "cuda", 12, False, None, "cuda"),
    (5, False, "cuda", 12, True, None, "cuda"),
    (5, True, "remote", 12, False, "r", "remote"),
])
def test_place(n, gpu, device, jobs, busy, remote, want):
    assert place(n, make_hw(gpu), device, jobs, busy, remote) == want


def test_place_refuses_an_unknown_device():
    with pytest.raises(ValueError):
        place(5, make_hw(), "tpu")


class Fake:
    """A stand-in for run_engine: records the call, returns one result per script, and can wait for an Event."""

    def __init__(self, gate=None):
        self.calls, self.gate, self.lock = [], gate, threading.Lock()
        self.started = threading.Semaphore(0)

    def __call__(self, scripts, **kw):
        with self.lock:
            self.calls.append({"scripts": list(scripts), "thread": threading.current_thread(), **kw})
        self.started.release()
        if self.gate is not None:
            assert self.gate.wait(WAIT)
        return [{"stdout": s} for s in scripts], {"model": {"device": kw["device"]}, "nice": os.getpriority(os.PRIO_PROCESS, 0) if hasattr(os, "getpriority") else 0}


def sched(**kw):
    kw.setdefault("hw", make_hw())
    kw.setdefault("runner", Fake())
    return Scheduler(**kw)


def test_submit_returns_the_runner_shape_and_info_carries_the_lane():
    with sched() as s:
        res, info = s.submit(["a", "b"], device="cpu").result(WAIT)
        assert [r["stdout"] for r in res] == ["a", "b"] and info["lane"] == "cpu" and info["device"] == "cpu"
        c = s.runner.calls[0]
        assert c["tokens"] is False and c["device"] == "cpu" and c["jobs"] == 10   # one physical core left: 5 of 6 cores, 10 threads
        s.submit(["a"] * 280, tokens=True, max_gen=7).result(WAIT)
        c = s.runner.calls[1]
        assert (c["device"], c["tokens"], c["max_gen"], c["timeout"]) == ("cuda", True, 7, None)   # 280 from 10 jobs: 240 < 280


def test_lanes_run_at_the_same_time():
    """Three batches on three lanes: each waits until the other two have started, so they only finish if they overlap."""
    gate = threading.Barrier(3, timeout=WAIT)

    class Remote:
        name = "box"

        def run_engine(self, scripts, **kw):
            gate.wait()
            return [{"stdout": "r"}], {}

    def runner_(scripts, **kw):
        gate.wait()
        return [{"stdout": kw["device"]}], {}

    with Scheduler(remote=Remote(), hw=make_hw(), runner=runner_) as s:
        futs = [s.submit(["x"], device="cpu"), s.submit(["x"], device="cuda"), s.submit(["x"], device="remote")]
        assert [f.result(WAIT)[1]["lane"] for f in futs] == ["cpu", "cuda", "remote"]


def test_priority_order_within_a_lane():
    gate = threading.Event()
    f = Fake(gate)
    s = sched(runner=f)
    first = s.submit(["first"], device="cpu")
    assert f.started.acquire(timeout=WAIT)   # the lane is busy with it
    futs = [s.submit([p], device="cpu", priority=pr) for p, pr in (("late", BACKGROUND), ("urgent", URGENT), ("normal", NORMAL), ("late2", BACKGROUND))]
    gate.set()
    for fut in [first, *futs]:
        fut.result(WAIT)
    order = [c["scripts"][0] for c in f.calls]
    assert order == ["first", "urgent", "normal", "late", "late2"]   # by priority, then first come first served
    s.close()


def test_a_queued_batch_can_be_cancelled_and_never_runs():
    gate = threading.Event()
    f = Fake(gate)
    s = sched(runner=f)
    running = s.submit(["running"], device="cpu")
    assert f.started.acquire(timeout=WAIT)
    queued = s.submit(["queued"], device="cpu")
    assert queued.cancel() and queued.cancelled()
    assert not running.cancel()             # it has started
    gate.set()
    running.result(WAIT)
    s.close()
    assert [c["scripts"] for c in f.calls] == [["running"]] and not s.lanes["cpu"].busy


def test_a_closed_scheduler_takes_nothing():
    s = sched()
    s.close()
    with pytest.raises(RuntimeError):
        s.submit(["a"])


def test_close_waits_for_the_queue_unless_it_cancels():
    s = sched()
    futs = [s.submit([str(i)], device="cpu") for i in range(5)]
    s.close()
    assert all(f.done() and not f.cancelled() for f in futs)


def _fake_engine(tmp_path, body):
    p = tmp_path / "engine"
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return str(p)


def test_close_cancel_ends_the_engines_and_leaves_nothing(tmp_path, monkeypatch):
    """The real run_engine around an engine that never ends: close(cancel=True) kills it, fails its future, cancels the queued
    batch, and the temp dir is gone."""
    work = tmp_path / "tmp"
    work.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(work))
    pidfile = tmp_path / "pid"
    monkeypatch.setattr(runner, "ENGINE", _fake_engine(tmp_path, f"echo $$ > {pidfile}\nexec sleep 120\n"))
    s = Scheduler(hw=make_hw())
    running = s.submit(["ls"], device="cpu")
    queued = s.submit(["ls"], device="cpu")
    deadline = time.time() + WAIT
    while not pidfile.exists() and time.time() < deadline:
        time.sleep(0.01)
    assert pidfile.exists()
    pid = int(pidfile.read_text())
    t0 = time.time()
    s.close(cancel=True)
    assert time.time() - t0 < WAIT and queued.cancelled()
    with pytest.raises(RuntimeError, match="engine failed"):
        running.result(1)
    assert list(work.iterdir()) == []
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_run_engine_leaves_no_temp_dir_when_the_engine_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(runner, "ENGINE", _fake_engine(tmp_path, "echo boom >&2\nexit 1\n"))
    with pytest.raises(RuntimeError, match="boom"):
        runner.run_engine(["ls"])
    assert [p.name for p in tmp_path.iterdir()] == ["engine"]


# ------------------------------------------------------------------ remote
class FakeRemote:
    name = "gx10"

    def __init__(self, fail=None):
        self.fail, self.calls = fail, []

    def run_engine(self, scripts, *, model, tokens, max_gen, timeout, device, fastpath):
        self.calls.append({"scripts": list(scripts), "model": model, "tokens": tokens, "max_gen": max_gen, "timeout": timeout, "device": device, "fastpath": fastpath})
        if self.fail:
            raise self.fail
        return [{"stdout": "remote"}], {"wall_seconds": 1.0}


def test_a_big_batch_without_a_local_gpu_goes_to_the_remote():
    r = FakeRemote()
    with sched(remote=r, hw=make_hw(gpu=False)) as s:
        res, info = s.submit(["a"] * 300, tokens=True).result(WAIT)
        assert res == [{"stdout": "remote"}] and info["lane"] == "remote" and "fallback" not in info
        assert r.calls[0]["tokens"] is True and r.calls[0]["device"] == "auto" and len(r.calls[0]["scripts"]) == 300
        assert s.submit(["a"] * 3).result(WAIT)[1]["lane"] == "cpu" and len(r.calls) == 1   # a small one stays here


def test_a_failing_remote_runs_the_batch_here_and_says_why(caplog):
    r = FakeRemote(fail=RuntimeError("ssh: connection refused"))
    with sched(remote=r, hw=make_hw(gpu=False)) as s:
        res, info = s.submit(["a"] * 300).result(WAIT)
        assert [x["stdout"] for x in res][:2] == ["a", "a"] and len(res) == 300
        assert info["lane"] == "cpu" and "gx10" in info["fallback"] and "connection refused" in info["fallback"]
    assert "offload failed" in caplog.text


def test_a_failing_remote_with_a_local_gpu_falls_back_to_it():
    with sched(remote=FakeRemote(fail=OSError("down")), hw=make_hw()) as s:
        _, info = s.submit(["a"], device="remote").result(WAIT)   # asked for the remote by name, so it is tried first
        assert info["lane"] == "cpu" and "down" in info["fallback"]
        _, info = s.submit(["a"] * 600, device="remote").result(WAIT)
        assert info["lane"] == "cuda" and "down" in info["fallback"]


def test_cpu_flag_wins_over_everything():
    set_backend("cpu")
    with sched(remote=FakeRemote(), hw=make_hw()) as s:
        for dev in (None, "cuda", "auto"):
            assert s.submit(["a"] * 5000, device=dev).result(WAIT)[1]["lane"] != "cuda"


def test_cpu_flag_keeps_this_gpu_free_and_still_offloads():
    set_backend("cpu")
    r = FakeRemote()
    with sched(remote=r, hw=make_hw()) as s:
        lanes = [s.submit(["a"] * n, device=d).result(WAIT)[1]["lane"] for n, d in ((5000, None), (5, None), (5, "remote"), (5000, "cpu"))]
    assert lanes == ["remote", "cpu", "remote", "cpu"] and [c["device"] for c in r.calls] == ["auto", "auto"]


def test_a_remote_gets_the_backend_flags_that_concern_it():
    r = FakeRemote()
    set_backend("cuda", fastpath=False)
    with sched(remote=r, hw=make_hw()) as s:
        s.run(["a"], device="remote")
    assert (r.calls[0]["device"], r.calls[0]["fastpath"]) == ("cuda", False)


def test_a_cancelled_close_resolves_every_future():
    """wait() and as_completed() count a future only once its cancellation is notified."""
    gate = threading.Event()
    f = Fake(gate)
    s = sched(runner=f)
    futs = [s.submit([str(i)], device="cpu") for i in range(3)]
    assert f.started.acquire(timeout=WAIT)
    threading.Timer(0.1, gate.set).start()
    s.close(cancel=True)
    done, waiting = concurrent.futures.wait(futs, timeout=WAIT)
    assert len(done) == 3 and not waiting and futs[1].cancelled() and futs[2].cancelled()


def test_a_batch_that_meets_a_closing_lane_is_refused_not_lost():
    s = sched()
    place_it = s._lane_for

    def close_in_between(*a):   # close() lands after submit() has chosen a lane
        lane = place_it(*a)
        s.close()
        return lane

    s._lane_for = close_in_between
    with pytest.raises(RuntimeError, match="closed"):
        s.submit(["a"], device="cpu")


def test_timeout_is_for_the_whole_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with pytest.raises(TimeoutError, match="longer than 0.2 s"):
        runner.run_engine(["post 907\n" * 40] * 60, jobs=1, tokens=False, timeout=0.2, device="cpu")
    assert os.listdir(tmp_path) == []


def test_cuda_flag_places_every_batch_on_the_gpu():
    set_backend("cuda")
    with sched() as s:
        assert s.submit(["a"]).result(WAIT)[1]["lane"] == "cuda"


# ------------------------------------------------------------------ priority and cores
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="per-thread nice is Linux")
def test_background_lanes_lower_only_their_own_thread():
    me = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
    with sched() as s:
        bg = s.submit(["a"], device="cpu").result(WAIT)[1]["nice"]
        fg = s.run(["a"], device="cpu")[1]["nice"]
    assert bg == min(19, me + 10) and fg == me
    assert os.getpriority(os.PRIO_PROCESS, threading.get_native_id()) == me


@pytest.mark.skipif(not hasattr(os, "sched_setaffinity"), reason="Linux")
def test_a_lowered_thread_can_be_pinned_and_its_children_inherit_it():
    allowed = sorted(os.sched_getaffinity(0))
    seen = {}

    def work():
        seen["ok"] = lower_priority(cpus=allowed[:1])
        seen["thread"] = os.sched_getaffinity(threading.get_native_id())
        out = subprocess.run(["sh", "-c", "grep Cpus_allowed_list /proc/self/status; cat /proc/self/stat | cut -d' ' -f19"],
                             capture_output=True, text=True, check=False).stdout.split()
        seen["child"], seen["child_nice"] = out[1], int(out[2])

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert seen["ok"] and seen["thread"] == {allowed[0]} and seen["child"] == str(allowed[0]) and seen["child_nice"] >= 10
    assert os.sched_getaffinity(0) == set(allowed)   # this thread is untouched


def test_background_cpus_keeps_one_physical_core_free():
    assert background_cpus(make_hw(cores=6)) == (0, 1, 2, 3, 4, 6, 7, 8, 9, 10)   # core 5 = cpus 5 and 11 stays free
    assert background_cpus(make_hw(cores=4, smt=1)) == (0, 1, 2)
    assert background_cpus(make_hw(cores=2)) is None   # too few to give one away


def test_run_is_foreground_on_the_callers_thread_with_every_core():
    f = Fake()
    with sched(runner=f) as s:
        s.submit(["bg"], device="cpu").result(WAIT)
        res, info = s.run(["fg"], tokens=True)
    bg, fg = f.calls
    assert bg["thread"] is not threading.current_thread() and bg["jobs"] == 10
    assert fg["thread"] is threading.current_thread() and fg["jobs"] == 12 and fg["tokens"] is True
    assert info["lane"] == "cpu" and res[0]["stdout"] == "fg"


def test_foreground_is_not_queued_behind_background_work():
    gate, started = threading.Event(), threading.Event()

    def runner_(scripts, **kw):
        if scripts == ["bg"]:
            started.set()
            assert gate.wait(WAIT)
        return [{"stdout": s_} for s_ in scripts], {}

    s = Scheduler(hw=make_hw(), runner=runner_)
    bg = s.submit(["bg"], device="cpu")
    assert started.wait(WAIT)
    res, _ = s.run(["fg"], device="cpu")      # the cpu lane is busy; this does not wait for it
    assert res[0]["stdout"] == "fg" and not bg.done()
    gate.set()
    bg.result(WAIT)
    s.close()


# ------------------------------------------------------------------ the real engine
SCRIPTS = ["ls /tmp", "echo hello | wc", "mkdir /tmp/a; echo x > /tmp/a/f; cat /tmp/a/f", "ls /nonexistent"]


def test_outputs_only_keeps_stdout_and_drops_tokens():
    full, _ = runner.run_engine(SCRIPTS, device="cpu")
    lean, info = runner.run_engine(SCRIPTS, device="cpu", tokens=False)
    assert all("tokens" in r for r in full) and not any("tokens" in r for r in lean)
    assert [r["stdout"] for r in lean] == [r["stdout"] for r in full] and info["model"]["device"] == "cpu"


def test_cpu_cuda_and_auto_are_token_identical():
    cpu, i_cpu = runner.run_engine(SCRIPTS, device="cpu")
    auto, i_auto = runner.run_engine(SCRIPTS, device="auto")
    assert [r["tokens"] for r in auto] == [r["tokens"] for r in cpu] and i_cpu["model"]["device"] == i_auto["model"]["device"] == "cpu"
    if not probe().gpu:
        pytest.skip("no usable GPU")
    gpu, i_gpu = runner.run_engine(SCRIPTS, device="cuda")
    assert i_gpu["model"]["device"] == "cuda" and i_gpu["cpu_reruns"] == 0   # a silent rerun on the CPU would pass as a GPU run
    assert [r["tokens"] for r in gpu] == [r["tokens"] for r in cpu] and [r["stdout"] for r in gpu] == [r["stdout"] for r in cpu]
    # auto from the engine's threshold takes the GPU, and the scheduler's placement agrees with it
    big = SCRIPTS * 20
    hw = probe()
    assert len(big) >= hw.cuda_min(1)
    with Scheduler() as s:
        res, info = s.submit(big, jobs=1, tokens=True).result(120)
    assert info["lane"] == "cuda" and info["device"] == "cuda" and info["cpu_reruns"] == 0
    assert [r["tokens"] for r in res][:4] == [r["tokens"] for r in cpu]


def test_a_live_shell_keeps_answering_while_a_background_batch_runs():
    from tmk.shell import LiveShell

    sh = LiveShell()
    try:
        with Scheduler() as s:
            fut = s.submit(["ls /tmp; echo hi | wc"] * 150, device="cpu")
            during = 0
            for i in range(3000):
                st = sh.run(f"echo turn{i}")
                assert f"turn{i}" in st["stdout"]
                if fut.done():
                    break
                during += 1
            res, info = fut.result(WAIT * 3)
        assert during >= 1 and len(res) == 150 and info["lane"] == "cpu"   # at least one turn finished while the batch ran
        assert len({r["stdout"] for r in res}) == 1
    finally:
        sh.kill()


# ------------------------------------------------------------------ run.py
def test_connect_offload(monkeypatch):
    from tmk import offload

    def connect(spec):
        if spec != "good":
            raise offload.OffloadError(f"cannot reach {spec}")
        return FakeRemote()

    monkeypatch.setattr(offload, "connect", connect)
    monkeypatch.delenv("TMK_OFFLOAD", raising=False)
    assert run_py.connect_offload(None) is None                      # off by default
    assert run_py.connect_offload("good").name == "gx10"
    with pytest.raises(SystemExit, match="cannot reach box"):        # an explicit host that fails ends the run, in one line
        run_py.connect_offload("box")
    assert run_py.connect_offload("auto") is None                    # auto carries on here
    monkeypatch.setenv("TMK_OFFLOAD", "box")                         # the environment only offers: nobody is contacted yet,
    with sched(remote=run_py.connect_offload(None), hw=make_hw(gpu=False)) as s:
        assert "fallback" not in s.run(["a"])[1]
        assert "cannot reach box" in s.run(["a"] * 300)[1]["fallback"]   # and a dead host never ends a run


def _run_py(*args):
    return subprocess.run([sys.executable, "run.py", *args], capture_output=True, text=True, timeout=60, check=False)


def test_run_py_flags():
    p = _run_py("--hardware", "--cpu", "--no-fastpath")
    assert p.returncode == 0 and p.stdout.startswith("system") and "the CPU only" in p.stdout and "gpu     none" in p.stdout and "no-fastpath" in p.stdout
    assert _run_py("--cpu", "--cuda", "ls").returncode == 2
    p = _run_py("--offload", "x", "-i")
    assert p.returncode == 2 and "batch runs only" in p.stderr
    p = _run_py("--cpu", "--no-fastpath", "echo hi")
    assert p.returncode == 0 and "hi" in p.stdout
