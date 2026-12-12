#!/usr/bin/env python3
"""Run shell commands inside the baked transformer weights.

  uv run python run.py "uname; mkdir /tmp/x; echo hi > /tmp/x/a; cat /tmp/x/a | wc"
  uv run python run.py --file examples/parallel.sh --parallel --jobs 8 --verify
  uv run python run.py --demo --threads 4
"""
import argparse
import json
import sys

from tmk.runner import run_script, verify
from tmk.scripts import DEMO


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script", nargs="?", help="shell commands (';' or newline separated)")
    ap.add_argument("--file", help="read the script from a file")
    ap.add_argument("--demo", action="store_true", help="run the built-in demo session")
    ap.add_argument("--threads", type=int, default=1, help="threads per session (wide-FFN split)")
    ap.add_argument("--parallel", action="store_true", help="dispatch 'cmd &' jobs as parallel sessions")
    ap.add_argument("--jobs", type=int, default=8, help="worker threads for --parallel")
    ap.add_argument("--verify", action="store_true", help="bit-exact check vs reference interpreter + wasmtime")
    ap.add_argument("--stream", action="store_true", help="stream kernel stdout live (single session)")
    ap.add_argument("--json", action="store_true", help="print run stats as JSON")
    a = ap.parse_args()
    script = DEMO if a.demo else (open(a.file).read() if a.file else a.script)
    if not script:
        ap.error("give a script, --file or --demo")
    out, res, info, plan = run_script(script, threads=a.threads, jobs=a.jobs, parallel=a.parallel, stream=a.stream and not a.parallel)
    if not (a.stream and not a.parallel):
        sys.stdout.write(out)
    gen = sum(r["generated_tokens"] for r in res)
    stats = {
        "sessions": len(res), "prompt_tokens": sum(r["prompt_tokens"] for r in res),
        "generated_tokens": gen, "engine_wall_seconds": info["wall_seconds"],
        "aggregate_tok_per_s": round(gen / info["wall_seconds"], 1), "threads_per_session": a.threads,
        "workers": info["workers"],
    }
    if a.verify:
        scripts = plan.sessions if plan else [script]
        rep = verify(scripts, res)
        stats["verify"] = rep
        stats["all_bit_exact"] = all(r["trace_bit_exact"] and r["stdout_matches_reference"] and r["stdout_matches_wasmtime"] for r in rep)
    print(("\n" + json.dumps(stats, indent=2)) if a.json or a.verify else
          f"\n[{stats['sessions']} session(s), {gen} tokens generated in {stats['engine_wall_seconds']:.2f}s, {stats['aggregate_tok_per_s']:.0f} tok/s]", file=sys.stderr)
    if a.verify and not stats["all_bit_exact"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
