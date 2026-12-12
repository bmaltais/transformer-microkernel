#!/usr/bin/env python3
"""Longitudinal benchmark: one fixed scenario, one JSONL record per run.

  uv run python bench/phase_bench.py --phase phase2 [--out bench/results.jsonl]

Scenario (isolated temp copy of kernel/ + build-out/, nothing in the repo changes):
  boot -> basic commands -> grow rev -> grow uniq -> optimize rev -> hot-swap replay
  -> session save -> restart + rehydrate on the evolved weights
Every number is measured during the run; the record carries the git SHA and a phase tag.
"""
import argparse
import datetime
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tmk.evolve import EvolvingShell, LiveKernel, make_proposer  # noqa: E402
from tmk.kernel import BUILD  # noqa: E402
from tmk.session import SessionStore  # noqa: E402
from tmk.shell import strip_echo  # noqa: E402

BASIC = ["uname", "mkdir /tmp/b", "cd /tmp/b", "echo hello there > f", "echo abc def >> f", "echo abc def >> f",
         "cat f", "cat f | wc", "ls", "pwd"]


def git(*a):
    try:
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return None


def step_stats(st):
    return {"tokens": st["generated_tokens"], "engine_s": round(st["engine_seconds"], 4), "wall_s": round(st["wall_seconds"], 4),
            "tok_per_s": round(st["generated_tokens"] / max(st["engine_seconds"], 1e-9), 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True)
    ap.add_argument("--out", default=os.path.join(ROOT, "bench", "results.jsonl"))
    a = ap.parse_args()
    t_all = time.time()
    tmp = tempfile.mkdtemp(prefix="tmk_bench_")
    try:
        shutil.copytree(os.path.join(ROOT, "kernel"), os.path.join(tmp, "kernel"))
        os.makedirs(os.path.join(tmp, "out"))
        os.makedirs(os.path.join(tmp, "milp"))
        for e in ("wasm", "txt", "bin"):
            shutil.copy(os.path.join(BUILD, "microkernel." + e), os.path.join(tmp, "out", "microkernel." + e))
        for f in glob.glob(os.path.join(BUILD, "milp_template-*.pkl")):
            shutil.copy(f, os.path.join(tmp, "milp"))
        os.environ["TMK_MILP_CACHE"] = os.path.join(tmp, "milp")
        with open(os.path.join(BUILD, "bake_stats.json")) as f:
            base_bake = json.load(f)
        live = LiveKernel(os.path.join(tmp, "kernel"), os.path.join(tmp, "out"))
        log = os.path.join(tmp, "evolution.jsonl")
        sdir = os.path.join(tmp, "session")
        t0 = time.time()
        sh = EvolvingShell(live, make_proposer("mock"), log, hot_threshold=10**9, cooldown=0, session=SessionStore(sdir))
        boot = {"wall_s": round(time.time() - t0, 3), "tokens": sh.sh.boot["segment_generated"]}
        basic = {ln: step_stats(sh.run(ln)) for ln in BASIC}
        grow = {}
        for cmd in ("rev f", "uniq f"):
            t0 = time.time()
            st = sh.run(cmd)
            grow[cmd.split()[0]] = {"rerun_ok": bool(st.get("rerun")), "e2e_s": round(time.time() - t0, 3),
                                    "tokens_after": st["generated_tokens"], "stdout": st["stdout"]}
        before = step_stats(sh.run("rev f"))
        t0 = time.time()
        opt = sh.optimize("rev")
        opt_e2e = round(time.time() - t0, 3)
        after = step_stats(sh.run("rev f"))
        t0 = time.time()
        sh.close()
        close_s = round(time.time() - t0, 3)
        t0 = time.time()
        sh2 = EvolvingShell(live, make_proposer("mock"), log, session=SessionStore(sdir))
        restore = {**sh2.restored, "wall_s": round(time.time() - t0, 3)}
        ok = strip_echo(sh2.run("pwd")["stdout"]) == "/tmp/b\n"
        sh2.close()
        evo = [json.loads(x) for x in open(log)]
        rec = {
            "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "phase": a.phase, "git_sha": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
            "host": {"cpus": os.cpu_count()},
            "baseline_weights": {k: base_bake.get(k) for k in ("instructions", "d_ffn", "nonzero", "sparsity_pct", "bake_seconds", "milp_seconds", "weights_bytes")},
            "boot": boot, "basic_commands": basic,
            "grow": grow, "optimize_rev": {"pass": opt["pass"], "e2e_s": opt_e2e, "tokens_before": before, "tokens_after": after,
                                           "bench_tokens_before": opt.get("bench_tokens_before"), "bench_tokens_after": opt.get("bench_tokens_after")},
            "evolution": [{k: r.get(k) for k in ("action", "tool_name", "pass", "reason", "compile_s", "bake_s", "verify_s", "hotswap_s", "total_s",
                                                  "instructions", "l2_neurons", "nonzero_weights", "sparsity_pct", "bench_tokens",
                                                  "bench_tokens_before", "bench_tokens_after", "tok_per_s", "tok_per_s_before", "generation")} for r in evo],
            "hot_swaps": sh.swaps,
            "session": {"close_save_s": close_s, "restore": restore, "restored_cwd_ok": ok},
            "total_bench_s": round(time.time() - t_all, 2),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec, indent=1))


if __name__ == "__main__":
    main()
