#!/usr/bin/env python3
"""Run shell commands inside the baked transformer weights.

  uv run python run.py "uname; mkdir /tmp/x; echo hi > /tmp/x/a; cat /tmp/x/a | wc"
  uv run python run.py --file examples/parallel.sh --parallel --jobs 8 --verify
  uv run python run.py --demo --threads 4
  uv run python run.py --interactive                       # live persistent shell
  uv run python run.py --interactive --evolve              # + self-growing/optimizing (mock proposer)
  uv run python run.py --interactive --evolve --proposer cmd --proposer-cmd "claude -p" --evolve-workers 2
"""
import argparse
import json
import sys

from tmk.runner import run_script, verify
from tmk.scripts import DEMO


def interactive(a):
    """Live persistent shell. Reads lines from a TTY or a pipe; meta commands:
    :stats  :ledger  :optimize NAME  :wait (block until background workers are idle)  :quit"""
    import os
    import time

    from tmk.shell import LiveShell, clean, missing_commands, sanitize, strip_echo

    tty = sys.stdin.isatty()
    if a.evolve:
        from tmk.evolve import EvolvingShell, LiveKernel, make_proposer
        from tmk.kernel import BUILD, ROOT

        live = LiveKernel(os.path.join(ROOT, "kernel"), BUILD)
        store = None
        if a.session:
            from tmk.session import SessionStore

            store = SessionStore(a.session)
        sh = EvolvingShell(live, make_proposer(a.proposer, a.proposer_cmd), a.evolve_log, workers=a.evolve_workers,
                           threads=a.threads, hot_threshold=a.hot_threshold, min_gain=a.min_gain, cooldown=a.cooldown, session=store)
        if sh.restored:
            print(f"[session restored from {a.session}: {sh.restored}]", file=sys.stderr)
        live_sh = lambda: sh.sh  # noqa: E731
    else:
        sh = LiveShell(threads=a.threads)
        if a.session:
            from tmk.kernel import KERNEL_BIN, KERNEL_TXT
            from tmk.session import SessionStore, rehydrate

            store = SessionStore(a.session)
            print(f"[session restored from {a.session}: {rehydrate(sh, store)}]", file=sys.stderr)
            _run, _close = sh.run, sh.close

            def run_p(line):
                st = _run(line)
                if store.record(line, missing=tuple(missing_commands(st["stdout"]))):
                    store.save()
                return st

            def close_p():
                try:
                    store.save(KERNEL_BIN, ramfs=True, program=KERNEL_TXT)
                finally:
                    fin = _close()
                return fin

            sh.run, sh.close = run_p, close_p
        live_sh = lambda: sh  # noqa: E731
    boot = live_sh().boot
    print(f"[tmk live shell: booted in {boot['wall_seconds']:.2f}s, {boot['segment_generated']} tokens; state persists across commands]", file=sys.stderr)
    while True:
        if tty:
            sys.stderr.write("tmk$ ")
            sys.stderr.flush()
        line = sys.stdin.readline()
        if not line:
            break
        line = sanitize(line.rstrip("\n"))  # no NUL / 0x04 / 0x05 / CR reaches the kernel
        if line.strip() in (":quit", ":q", "exit"):
            break
        if line.startswith(":"):
            cmd = line[1:].split()
            if a.evolve and cmd[:1] == ["optimize"] and len(cmd) > 1:
                print(json.dumps(sh.optimize(cmd[1])), file=sys.stderr)
            elif a.evolve and cmd[:1] == ["ledger"]:
                print(json.dumps(sh.ledger.snapshot(), indent=1), file=sys.stderr)
            elif a.evolve and cmd[:1] == ["wait"] and sh.pool:
                sh.pool.wait_idle()
                for n in sh.poll():
                    print(json.dumps({k: (v if k != "rerun" else v["stdout"]) for k, v in n.items()}), file=sys.stderr)
            else:
                st = live_sh().steps[-1] if live_sh().steps else {}
                print(json.dumps({k: v for k, v in st.items() if k != "stdout"}), file=sys.stderr)
            continue
        t0 = time.time()
        st = sh.run(line)
        for n in st.get("notes", []):
            if "evolve" in n:
                e = n["evolve"]
                print(f"[evolve {e['action']} {e['tool_name']}: {'PROMOTED' if e['pass'] else 'rejected: ' + e.get('reason', '')}]", file=sys.stderr)
            if "hot_swap" in n:
                print(f"[hot-swap -> generation {n['hot_swap']['generation']}, replayed {n['hot_swap']['replayed_lines']} lines in {n['hot_swap']['seconds']}s]", file=sys.stderr)
            if "rerun" in n:
                sys.stdout.write(clean(n["rerun"]["stdout"]) if not tty else strip_echo(n["rerun"]["stdout"]))
        sys.stdout.write(strip_echo(st["stdout"]) if tty else clean(st["stdout"]))
        sys.stdout.flush()
        if a.verbose or tty:
            print(f"[{st['generated_tokens']} tokens, {st['engine_seconds']:.2f}s engine, {time.time() - t0:.2f}s wall{', re-run on grown weights' if st.get('rerun') else ''}]", file=sys.stderr)
    fin = sh.close()
    print(f"[session closed: {fin.get('generated')} tokens generated in total]", file=sys.stderr)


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
    ap.add_argument("--interactive", "-i", action="store_true", help="live persistent shell (wait_input, no replay)")
    ap.add_argument("--verbose", action="store_true", help="per-command token/latency stats on stderr")
    ap.add_argument("--evolve", action="store_true", help="with --interactive: grow missing commands, optimize hot ones")
    ap.add_argument("--proposer", default="mock", choices=["mock", "deterministic", "broken", "loop", "cmd"], help="candidate source")
    ap.add_argument("--proposer-cmd", default=None, help="LLM command for --proposer cmd (default $TMK_PROPOSER_CMD or 'claude -p')")
    ap.add_argument("--evolve-workers", type=int, default=0, help="background evolution workers (0 = foreground)")
    ap.add_argument("--evolve-log", default="build-out/evolution.jsonl")
    ap.add_argument("--hot-threshold", type=int, default=3, help="uses before a command counts as hot")
    ap.add_argument("--min-gain", type=float, default=0.05, help="required token reduction for optimize")
    ap.add_argument("--session", nargs="?", const=".tmk_session", default=None,
                    help="persist ramfs/cwd/history/ledger across restarts + weight upgrades (default dir .tmk_session)")
    ap.add_argument("--cooldown", type=float, default=60.0, help="seconds before a command is retried after an attempt")
    a = ap.parse_args()
    if not (0.0 < a.min_gain < 1.0):
        ap.error("--min-gain must be strictly between 0 and 1")
    if a.interactive:
        return interactive(a)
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
