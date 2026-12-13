"""tmk.sources: the data an app may bind. The real psutil for the shapes, a fake for rates and failures, fakes for the clock and nvidia-smi."""
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import apps as A
from tmk import sources as S


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def shape(v):
    """The skeleton of a value: dict keys, list element shapes, the kind of a leaf (a number may be a number or None)."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [shape(v[0])] if v else []
    return "n" if isinstance(v, (int, float)) and not isinstance(v, bool) else type(v).__name__


def test_every_host_source_has_the_shape_of_apps_sources_and_is_plain_json():
    s = S.Sources(gpu=lambda: None)
    names = [n for n in A.SOURCES if n.startswith("host.") and n != "host.gpu"]
    s.read(names)
    time.sleep(0.3)
    s._seen.clear()
    got = s.read(names)
    for n in names:
        sample, now = A.SOURCES[n], got[n]
        assert now is not None, n
        json.dumps(now, allow_nan=False)
        if isinstance(sample, dict):
            assert set(now) == set(sample), n
        else:
            assert isinstance(now, list) and all(len(r) == 4 for r in now)
    assert len(got["host.procs"]) <= S.PROCS_MAX and all(isinstance(r[1], str) and r[1].isprintable() and len(r[1]) <= S.NAME_MAX for r in got["host.procs"])
    s.close()


def test_nothing_is_read_for_a_source_nobody_asks_for(monkeypatch):
    calls = []
    fake = NS(**{f: (lambda *a, f=f, **k: calls.append(f)) for f in ("cpu_percent", "cpu_freq", "virtual_memory", "swap_memory", "disk_usage", "disk_io_counters",
                                                                       "net_io_counters", "process_iter", "boot_time")})
    monkeypatch.setattr(S, "psutil", fake)
    s = S.Sources(gpu=lambda: calls.append("gpu"))
    assert s.read([]) == {} and s.read(["host.nothing", "tmk.nothing"]) == {"host.nothing": None, "tmk.nothing": None} and calls == []
    s.close()


def test_rates_come_from_the_previous_reading_and_anything_missing_is_none(monkeypatch):
    clock, io = Clock(), {"net": NS(bytes_sent=1000, bytes_recv=5000), "disk": NS(read_bytes=0, write_bytes=0)}
    fake = NS(net_io_counters=lambda: io["net"], disk_io_counters=lambda: io["disk"], disk_usage=lambda p: NS(total=10, used=4, percent=40.0),
              cpu_percent=lambda interval=None, percpu=False: [10.0, 30.0], cpu_freq=lambda: None, boot_time=lambda: 0.0)
    monkeypatch.setattr(S, "psutil", fake)
    s = S.Sources(clock=clock, gpu=lambda: None)
    first = s.read(["host.net", "host.disk", "host.cpu"])
    assert first["host.net"]["up"] is None and first["host.net"]["down"] is None and first["host.net"]["sent"] == 1000
    assert first["host.disk"]["read"] is None and first["host.cpu"]["total"] is None and first["host.cpu"]["cores"] is None and first["host.cpu"]["freq"] is None
    clock.now += 2.0
    io["net"], io["disk"] = NS(bytes_sent=3000, bytes_recv=9000), NS(read_bytes=4096, write_bytes=2048)
    second = s.read(["host.net", "host.disk", "host.cpu"])
    assert (second["host.net"]["up"], second["host.net"]["down"]) == (1000, 2000) and (second["host.disk"]["read"], second["host.disk"]["write"]) == (2048, 1024)
    assert second["host.cpu"]["total"] == 20.0 and second["host.cpu"]["cores"] == [10.0, 30.0]
    clock.now += 2.0
    io["net"] = NS(bytes_sent=10, bytes_recv=10)                      # a counter that went back (an interface that came back) is no rate
    assert s.read(["host.net"])["host.net"]["up"] is None
    io["net"], io["disk"] = None, None                                 # a machine with no counters
    clock.now += 2.0
    gone = s.read(["host.net", "host.disk"])
    assert gone["host.net"] == {"up": None, "down": None, "sent": None, "received": None} and gone["host.disk"]["read"] is None
    s.close()


def test_a_reader_that_fails_is_none_and_the_others_still_answer(monkeypatch):
    def boom(*a, **k):
        raise OSError("sensor gone")
    monkeypatch.setattr(S, "psutil", NS(virtual_memory=boom, swap_memory=boom, net_io_counters=lambda: NS(bytes_sent=1, bytes_recv=2)))
    s = S.Sources(gpu=lambda: None)
    got = s.read(["host.mem", "host.net"])
    assert got["host.mem"] is None and got["host.net"]["sent"] == 1
    s.close()


def test_apps_that_tick_together_share_one_reading_and_procs_is_read_at_most_twenty_times_its_cost(monkeypatch):
    clock, n, cost = Clock(), {"mem": 0, "procs": 0}, {"t": 0.0}
    spent = Clock()      # the cost of a reading is what we say it is: on a busy machine the real one would be shared longer

    def mem():
        n["mem"] += 1
        return NS(total=1, used=1, available=1, percent=1.0)

    def procs(attrs):
        n["procs"] += 1
        spent.now += cost["t"]
        return [NS(info={"pid": i, "name": f"p{i}\x1b[0m" + "x" * 100, "cpu_percent": float(i), "memory_info": NS(rss=i)}) for i in range(500)]
    monkeypatch.setattr(S, "psutil", NS(virtual_memory=mem, swap_memory=lambda: NS(total=1, used=1, percent=1.0), process_iter=procs))
    monkeypatch.setattr(S, "time", NS(perf_counter=spent))
    s = S.Sources(clock=clock, gpu=lambda: None)
    s.read(["host.mem"])
    s.read(["host.mem", "host.mem"])
    clock.now += 0.1
    s.read(["host.mem"])
    assert n["mem"] == 1                                              # three apps, one reading
    clock.now += 0.3
    s.read(["host.mem"])
    assert n["mem"] == 2
    first = s.read(["host.procs"])["host.procs"]
    assert len(first) == S.PROCS_MAX and first[0][0] == 499 and first[0][2] is None and all(len(r[1]) <= 64 and "\x1b" not in r[1] for r in first)     # busiest first
    clock.now += 0.3
    assert s.read(["host.procs"])["host.procs"][0][2] == 499.0 and n["procs"] == 2
    cost["t"] = 0.05                                                   # a slow machine: 50 ms a reading -> at most every second
    clock.now += 0.3
    s.read(["host.procs"])
    clock.now += 0.5
    s.read(["host.procs"])
    assert n["procs"] == 3
    clock.now += 1.0
    s.read(["host.procs"])
    assert n["procs"] == 4
    s.close()


def test_the_gpu_is_read_on_a_thread_so_a_tick_never_waits_and_none_without_one():
    release, reads = threading.Event(), []

    def slow():
        reads.append(1)
        release.wait(5)
        return {"name": "G", "percent": 5.0, "mem_used": 1, "mem_total": 2, "temp": 40.0, "power": 10.0}
    s = S.Sources(gpu=slow)
    t0 = time.monotonic()
    assert s.read(["host.gpu"]) == {"host.gpu": None} and time.monotonic() - t0 < 1         # the reading is still running
    release.set()
    deadline = time.time() + 5
    while s._gpu.value() is None and time.time() < deadline:
        time.sleep(0.01)
    s._seen.clear()
    assert s.read(["host.gpu"])["host.gpu"]["percent"] == 5.0 and len(reads) == 1
    s.close()
    none = S.Sources(gpu=lambda: None)
    assert none.read(["host.gpu"]) == {"host.gpu": None}
    none.close()


def test_nvidia_smi_is_parsed_and_every_failure_is_none():
    out = "NVIDIA GeForce RTX 3090, 29, 4697, 24576, 47, 36.76\n"
    run = lambda argv, **kw: NS(stdout=out)
    got = S._gpu_reading(run, lambda n: "/usr/bin/nvidia-smi")
    assert got == {"name": "NVIDIA GeForce RTX 3090", "percent": 29.0, "mem_used": 4697 * 2 ** 20, "mem_total": 24576 * 2 ** 20, "temp": 47.0, "power": 36.76}
    assert set(got) == set(A.SOURCES["host.gpu"])
    na = S._gpu_reading(lambda argv, **kw: NS(stdout="Name\x1b[2J, [N/A], [N/A], 100, [Not Supported], [N/A]\n"), lambda n: "x")
    assert na["name"] == "Name[2J" and na["percent"] is None and na["mem_used"] is None and na["mem_total"] == 100 * 2 ** 20 and na["temp"] is None
    assert S._gpu_reading(run, lambda n: None) is None

    def fail(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 5)
    assert S._gpu_reading(fail, lambda n: "x") is None
    assert S._gpu_reading(lambda argv, **kw: NS(stdout="only, three, cells\n"), lambda n: "x") is None
    assert S._gpu_reading(lambda argv, **kw: NS(stdout=""), lambda n: "x") is None


def test_the_cockpits_sources_are_cut_to_the_shape_and_a_broken_one_is_none():
    tele = {**{k: 1 for k in A.SOURCES["tmk.telemetry"]}, "dma_hits": 9, "secret_extra": "x"}
    s = S.Sources({"tmk.telemetry": lambda: tele, "tmk.stats": lambda: 1 / 0}, gpu=lambda: None)
    got = s.read(["tmk.telemetry", "tmk.stats"])
    assert set(got["tmk.telemetry"]) == set(A.SOURCES["tmk.telemetry"]) and got["tmk.stats"] is None
    s.close()
