#!/usr/bin/env python3
"""Does a live shell keep its latency while a batch runs in the background? (#17: "foreground latency unaffected".)

Times `ls /tmp` round trips (host write -> engine -> host read) of one live shell, alone and while batches of short sessions run
back to back: unmanaged on every thread, through the Scheduler's CPU lane (lowered priority, one physical core left free), and
through its GPU lane. Rounds are interleaved so a drifting machine hits every condition alike. Prints one table.

  uv run python bench/latency_bench.py [--turns 400] [--sessions 400] [--rounds 3]
"""
import argparse
import os
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tmk.hardware import probe  # noqa: E402
from tmk.runner import run_engine  # noqa: E402
from tmk.scheduler import Scheduler  # noqa: E402
from tmk.shell import LiveShell  # noqa: E402

LINE = "ls /tmp"


def churn(stop, one, stats):
    """Run batches back to back until `stop`; stats counts them and the batches that did not run on the lane asked for."""
    while not stop.is_set():
        info = one()
        stats["batches"] += 1
        stats["wrong"] += int(info.get("cpu_reruns", 0) > 0 or info.get("device", info.get("model", {}).get("device")) != stats["want"])


def measure(sh, turns):
    for _ in range(20):
        sh.run(LINE)
    ts = []
    for _ in range(turns):
        t0 = time.perf_counter()
        sh.run(LINE)
        ts.append((time.perf_counter() - t0) * 1000)
    return ts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--turns", type=int, default=400, help="live round trips per condition and round")
    ap.add_argument("--sessions", type=int, default=400, help="sessions per background batch")
    ap.add_argument("--rounds", type=int, default=3)
    a = ap.parse_args()
    hw = probe()
    scripts = [LINE] * a.sessions
    sched = Scheduler()

    def unmanaged():   # every thread, normal priority: what a plain run_engine does
        return run_engine(scripts, jobs=hw.logical_cores, tokens=False, device="cpu")[1]

    conditions = [("idle", None, None),
                  (f"CPU batch, unmanaged ({hw.logical_cores} jobs, normal priority)", unmanaged, "cpu"),
                  ("CPU batch, scheduler lane (lowered, one core free)", lambda: sched.submit(scripts, device="cpu").result()[1], "cpu")]
    if hw.gpu:
        conditions.append(("GPU batch, scheduler lane", lambda: sched.submit(scripts, device="cuda").result()[1], "cuda"))
    samples = {c[0]: [] for c in conditions}
    runs = {c[0]: {"batches": 0, "wrong": 0, "want": c[2]} for c in conditions}
    try:
        for _ in range(a.rounds):
            for name, one, want in conditions:
                stop, th = threading.Event(), None
                sh = LiveShell()   # a fresh engine each time: a session ends at 50M tokens, and the OS places it anew
                try:
                    if one:
                        th = threading.Thread(target=churn, args=(stop, one, runs[name]), daemon=True)
                        th.start()
                        time.sleep(0.5)   # the first batch is running: its engine is loaded
                    samples[name] += measure(sh, a.turns)
                finally:
                    stop.set()
                    if th:
                        th.join()
                    sh.kill()
    finally:
        sched.close()
    print(f"{hw.cpu_model}, {hw.logical_cores} threads; GPU {hw.gpu.name if hw.gpu else 'none'}; {a.sessions} sessions per batch, "
          f"{a.rounds} rounds x {a.turns} round trips of `{LINE}`")
    print(f"{'condition':62s} {'median ms':>9s} {'p95 ms':>7s} {'p99 ms':>7s} {'batches':>8s}")
    for name, _, _ in conditions:
        ts = sorted(samples[name])
        r = runs[name]
        note = f"  ({r['wrong']} NOT on the wanted device)" if r["wrong"] else ""
        print(f"{name:62s} {statistics.median(ts):9.3f} {ts[int(len(ts) * .95)]:7.3f} {ts[int(len(ts) * .99)]:7.3f} "
              f"{r['batches'] if r['want'] else '-':>8}{note}")


if __name__ == "__main__":
    main()
