#!/usr/bin/env python3
"""Benchmark single-session --threads and multi-session --jobs; verify all runs bit-exact."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.kernel import load_program, reference_trace  # noqa: E402
from tmk.runner import plan_script, run_engine  # noqa: E402
from tmk.scripts import DEMO  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
prog = load_program()
out = {"cpu_count": os.cpu_count(), "threads": [], "jobs": []}

ref = reference_trace(prog, DEMO)[1]
for t in (1, 2, 4, 8):
    res, info = run_engine([DEMO], threads=t)
    r = res[0]
    row = {"threads": t, "generated_tokens": r["generated_tokens"], "seconds": r["seconds"],
           "tok_per_s": r["tok_per_s"], "bit_exact": r["tokens"] == ref}
    print(row, flush=True)
    out["threads"].append(row)

script = open(os.path.join(ROOT, "examples", "parallel.sh")).read()
plan = plan_script(script)
refs = [reference_trace(prog, s)[1] for s in plan.sessions]
# baseline: the whole script as ONE sequential kernel session ('&' ignored) on 1 vCPU
res, info = run_engine([script])
out["single_session_script"] = {"generated_tokens": res[0]["generated_tokens"], "seconds": info["wall_seconds"],
                                "bit_exact": res[0]["tokens"] == reference_trace(prog, script)[1]}
print(out["single_session_script"], flush=True)
for j in (1, 2, 4, 8):
    res, info = run_engine(plan.sessions, jobs=j)
    gen = sum(r["generated_tokens"] for r in res)
    row = {"jobs": j, "sessions": len(res), "generated_tokens": gen, "wall_seconds": info["wall_seconds"],
           "aggregate_tok_per_s": round(gen / info["wall_seconds"], 1),
           "bit_exact": all(r["tokens"] == rf for r, rf in zip(res, refs))}
    print(row, flush=True)
    out["jobs"].append(row)
base = out["jobs"][0]["wall_seconds"]
for row in out["jobs"]:
    row["speedup_vs_1"] = round(base / row["wall_seconds"], 2)
with open(os.path.join(ROOT, "bench_results.json"), "w") as f:
    json.dump(out, f, indent=2)
print(json.dumps(out, indent=2))
