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


HELLO = "hello from spliced neurons\n"
FP_SCRIPT = "mkdir /tmp/x\necho alpha beta gamma > /tmp/x/f\ncat /tmp/x/f | wc\nls /tmp/x\npwd\nuname\n"


def phase3_metrics(sh, base_bake, tmp):
    """Phase 3A: zero-MILP synthesis vs MILP bake, shared-knot neuron counts, zero-replay live splice
    (in the running bench session: ramfs + cwd must survive), knot fast path vs dense FFN."""
    if not os.path.exists(sh.live.path("ksyms.json")):
        return None
    from tmk import splice as S
    from tmk.kernel import input_tokens
    from tmk.runner import ENGINE

    prog = S.read_program(sh.live.path("txt"))
    c = S.compare_synthesis(sh.live.path("bin"), os.path.join(BUILD, "allocation.yaml"), prog)
    ctx = sh.sh.steps[-1]["context_tokens"] if sh.sh.steps else None
    sp = sh.splice_tool("hello", HELLO)
    h = sh.run("hello")
    pw = sh.run("pwd")
    ct = sh.run("cat f")
    live = {k: sp.get(k) for k in ("pass", "live", "replay_tokens", "rows_s", "offline_s", "splice_s", "knots_set",
                                    "l2_neurons", "instructions", "total_s")}
    live.update(hello_ok=strip_echo(h["stdout"]) == HELLO, cwd_ok=strip_echo(pw["stdout"]) == "/tmp/b\n",
                ramfs_ok=strip_echo(ct["stdout"]).startswith("hello there\n"),
                context_before=ctx, context_after_hello=h["context_tokens"], hello_tokens=h["generated_tokens"])
    fp = {}
    tok = os.path.join(tmp, "fp.tok")
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens(FP_SCRIPT)))
    traces = {}
    for mode, extra in (("fastpath", []), ("dense", ["--no-fastpath"])):
        best = None
        for _ in range(3):
            p = subprocess.run([ENGINE, os.path.join(BUILD, "microkernel.bin"), *extra, tok, os.path.join(tmp, mode + ".trace")],
                               capture_output=True, text=True, check=True)
            j = [json.loads(x) for x in p.stdout.splitlines() if '"job"' in x][0]
            best = j if best is None or j["tok_per_s"] > best["tok_per_s"] else best
        traces[mode] = open(os.path.join(tmp, mode + ".trace")).read()
        fp[mode] = {"tokens": best["generated_tokens"], "tok_per_s": best["tok_per_s"], "seconds": best["seconds"]}
    fp["speedup"] = round(fp["fastpath"]["tok_per_s"] / fp["dense"]["tok_per_s"], 3)
    fp["traces_identical"] = traces["fastpath"] == traces["dense"]
    return {"l2_neurons_pairs": base_bake.get("l2_neurons_pairs"), "l2_neurons_merged": base_bake.get("l2_neurons"),
            "synthesis": {"knots_equal_milp": c["knots_equal"], "base_equal_milp": c["base_equal"], "knots": c["knots"],
                          "synth_seconds": round(c["synth_seconds"], 6), "milp_bake_seconds": base_bake.get("bake_seconds")},
            "live_splice": live, "fastpath": fp}


TAS_SRC = [".tool xs", "i32.const 3", "local.set 1", "top:", "local.get 1", "i32.eqz", "br_if done", "i32.const 120",
           "call tmk_putc", "local.get 1", "i32.const 1", "i32.sub", "local.set 1", "br top", "done:", "i32.const 10",
           "call tmk_putc", "i32.const 0", "return"]


def phase3b_metrics(sh):
    """Phase 3B: in-weights tas (assemble from ramfs inside the running weights + zero-replay splice) and the
    weight-native FS (persist ramfs file -> zero-replay splice -> cold boot of a new engine with no replay)."""
    from tmk.shell import LiveShell

    if "tas" not in open(os.path.join(sh.live.kernel_dir, "builtins", "builtins.txt")).read():
        return None
    sh.run('echo "%s" > /tmp/xs.s' % TAS_SRC[0])
    for ln in TAS_SRC[1:]:
        sh.run('echo "%s" >> /tmp/xs.s' % ln)
    t0 = time.time()
    st = sh.run("tas /tmp/xs.s")
    tas_e2e = round(time.time() - t0, 3)
    r = st.get("tas") or {}
    xs = sh.run("xs")
    tas = {"assemble_tokens": st["generated_tokens"], "assemble_engine_s": round(st["engine_seconds"], 4),
           "source_lines": len(TAS_SRC), "instructions": len(TAS_SRC) - 3,
           "splice": {k: r.get(k) for k in ("pass", "live", "replay_tokens", "rows_s", "gate_s", "offline_s", "splice_s",
                                             "knots_set", "l2_neurons", "instructions", "total_s")},
           "e2e_s": tas_e2e, "tool_ok": strip_echo(xs["stdout"]) == "xxx\n", "cwd_ok": strip_echo(sh.run("pwd")["stdout"]) == "/tmp/b\n"}
    t0 = time.time()
    st = sh.run("persist f")
    p = (st.get("persist") or [{}])[0]
    wfs = {"persist_tokens": st["generated_tokens"], "persist_engine_s": round(st["engine_seconds"], 4), "e2e_s": round(time.time() - t0, 3),
           "splice": {k: p.get(k) for k in ("pass", "live", "replay_tokens", "gate_s", "offline_s", "splice_s", "knots_set",
                                             "l2_neurons", "instructions", "total_s")}}
    file_now = strip_echo(sh.run("cat f")["stdout"])
    t0 = time.time()
    cold = LiveShell(sh.live.path("bin"), sh.live.path("txt"))
    boot_wall = round(time.time() - t0, 3)
    c = cold.run("cat /tmp/b/f")
    x2 = cold.run("xs")
    cold.close()
    wfs["cold_boot"] = {"boot_tokens": cold.boot["segment_generated"], "boot_engine_s": round(cold.boot["segment_seconds"], 4),
                        "boot_wall_s": boot_wall, "replay_tokens": 0, "file_ok": strip_echo(c["stdout"]) == file_now,
                        "tas_tool_ok": strip_echo(x2["stdout"]) == "xxx\n"}
    return {"tas": tas, "wfs": wfs}


def phase35_metrics(sh):
    """Phase 3.5: in-weights POST on the live engine, C++ watchdog abort (+ KV restore) latency, zero-oracle gate."""
    if "post" not in open(os.path.join(sh.live.kernel_dir, "builtins", "builtins.txt")).read():
        return None
    p = sh.run_post()
    ctx = sh.sh.run("pwd")["context_tokens"]   # the pre-abort context (run_post drops its own step)
    t0 = time.time()
    st = sh.sh.run("ls / ; ls /tmp ; ls /home ; cat f ; cat f ; cat f", max_tokens=2000)
    abort = {"aborted": st.get("aborted"), "abort_wall_s": round(time.time() - t0, 4), "context_restored": st["context_tokens"] == ctx}
    ok = strip_echo(sh.run("pwd")["stdout"]) == "/tmp/b\n"
    return {"post": p, "watchdog": {**abort, "shell_ok_after": ok}, "oracle": sh.ev.oracle}


TC_SRC = ["int sq() {", "  int i = 1, s = 0;", "  while (i <= 10) { s = s + i * i; i = i + 1; }", "  puti(s);", "  putc(10);", "  return 0;", "}"]


def phase36_metrics(sh):
    """Phase 3.6: in-weights Tiny C compiler: write .c into ramfs -> tc (inside the weights) -> tas (inside the
    weights) -> zero-replay live splice (self-validating gate) -> run the compiled tool -> cold boot (0 replay)."""
    from tmk.shell import LiveShell

    if "tc" not in open(os.path.join(sh.live.kernel_dir, "builtins", "builtins.txt")).read().split():
        return None
    sh.run('echo "%s" > /tmp/sq.c' % TC_SRC[0])
    for ln in TC_SRC[1:]:
        sh.run('echo "%s" >> /tmp/sq.c' % ln)
    t0 = time.time()
    c = sh.run("tc /tmp/sq.c -o /tmp/sq.tas")
    tc_wall = round(time.time() - t0, 3)
    tas_text = strip_echo(sh.run("cat /tmp/sq.tas")["stdout"])
    t0 = time.time()
    a = sh.run("tas /tmp/sq.tas")
    tas_wall = round(time.time() - t0, 3)
    r = a.get("tas") or {}
    x = sh.run("sq")
    t0 = time.time()
    cold = LiveShell(sh.live.path("bin"), sh.live.path("txt"))
    boot_wall = round(time.time() - t0, 3)
    x2 = cold.run("sq")
    cold.close()
    return {"source_lines": len(TC_SRC), "tas_bytes": len(tas_text),
            "tas_instructions": sum(1 for ln in tas_text.splitlines() if ln and not ln.endswith(":") and not ln.startswith(".")),
            "tc": {"tokens": c["generated_tokens"], "engine_s": round(c["engine_seconds"], 4), "wall_s": tc_wall, "ok": strip_echo(c["stdout"]) == ""},
            "tas": {"tokens": a["generated_tokens"], "engine_s": round(a["engine_seconds"], 4), "wall_s": tas_wall},
            "splice": {k: r.get(k) for k in ("pass", "live", "replay_tokens", "gate_s", "offline_s", "splice_s", "knots_set",
                                             "l2_neurons", "instructions", "total_s")},
            "run": {**step_stats(x), "ok": strip_echo(x["stdout"]) == "385\n"},
            "cold_boot": {"boot_tokens": cold.boot["segment_generated"], "boot_wall_s": boot_wall, "replay_tokens": 0,
                          "tool_ok": strip_echo(x2["stdout"]) == "385\n"}}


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
        for e in ("wasm", "txt", "bin", "ksyms.json"):
            if os.path.exists(os.path.join(BUILD, "microkernel." + e)):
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
        phase3 = phase3_metrics(sh, base_bake, tmp)
        phase3b = phase3b_metrics(sh)
        phase35 = phase35_metrics(sh)
        phase36 = phase36_metrics(sh)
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
        sh2 = EvolvingShell(live, make_proposer("mock"), log, hot_threshold=10**9, session=SessionStore(sdir))
        restore = {**sh2.restored, "wall_s": round(time.time() - t0, 3)}
        ok = strip_echo(sh2.run("pwd")["stdout"]) == "/tmp/b\n"
        sh2.close()
        evo = [json.loads(x) for x in open(log)]
        rec = {
            "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "phase": a.phase, "git_sha": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
            "host": {"cpus": os.cpu_count()},
            "baseline_weights": {k: base_bake.get(k) for k in ("instructions", "d_ffn", "nonzero", "sparsity_pct", "bake_seconds", "milp_seconds", "weights_bytes", "l2_neurons_pairs", "l2_neurons")},
            "boot": boot, "basic_commands": basic, "phase3": phase3, "phase3b": phase3b, "phase3_5": phase35, "phase3_6": phase36,
            "grow": grow, "optimize_rev": {"pass": opt["pass"], "e2e_s": opt_e2e, "tokens_before": before, "tokens_after": after,
                                           "bench_tokens_before": opt.get("bench_tokens_before"), "bench_tokens_after": opt.get("bench_tokens_after")},
            "evolution": [{k: r.get(k) for k in ("action", "tool_name", "pass", "reason", "compile_s", "bake_s", "verify_s", "hotswap_s", "total_s",
                                                  "instructions", "l2_neurons", "nonzero_weights", "sparsity_pct", "bench_tokens", "resplice",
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
