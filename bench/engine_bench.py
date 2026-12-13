#!/usr/bin/env python3
"""Engine speed benchmark (Issue #8): boot, user-fs mount, watchdog overhead and tok/s per engine path. One JSONL record per run.

  uv run python bench/engine_bench.py --phase issue8_after [--mount 1024 16384] [--out bench/results.jsonl]

Everything runs in scratch state dirs; the repo's build-out/ is only read."""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tmk import userfs as U  # noqa: E402
from tmk.kernel import KERNEL_BIN, KERNEL_TXT, input_tokens  # noqa: E402
from tmk.layers import compute_base_abi_hash  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402

SCRIPT = "mkdir /tmp/x\necho alpha beta gamma > /tmp/x/f\ncat /tmp/x/f | wc\nls /tmp/x\npwd\nuname\npost 907\n"
LINES = ["mkdir /tmp/b", "echo hello there > /tmp/b/f", "cat /tmp/b/f | wc", "ls /tmp/b", "post 907"]


def git(*a):
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def fs_of(nbytes):
    """Text files of at most 1 KB (the ramfs block), nbytes in total, 32-byte lines."""
    fs, line, i = U.UserFS(), b"0123456789 abcdefghij klmnopqrs\n", 0
    while nbytes > 0:
        n = min(1024, nbytes)
        fs.set_file(f"/home/f{i:02d}", (line * 32)[:n])
        nbytes, i = nbytes - n, i + 1
    return fs


def mount(nbytes, tmp):
    """Cold start (no checkpoints), then two warm starts, on a state dir that holds nbytes of files."""
    st = U.StateDir(os.path.join(tmp, f"state{nbytes}"))
    fs = fs_of(nbytes)
    U.save_userfs(st, fs, compute_base_abi_hash(KERNEL_TXT))
    out = {"file_bytes": nbytes}
    for name in ("cold", "warm", "warm2"):
        t0 = time.time()
        sh = LiveShell(state_dir=st)
        wall = time.time() - t0
        last = sorted(fs.files())[-1]
        ok = not sh.mounted["errors"] and strip_echo(sh.run("cat " + last)["stdout"]).encode() == fs.files()[last]
        out[name] = {"start_wall_s": round(wall, 4), "mount_s": sh.mounted["seconds"], "mount_tokens": sh.mounted["tokens"],
                     "via": sh.mounted.get("via", "wait_input"), "ok": ok, "errors": sh.mounted["errors"][:1]}
        sh.kill()
        if sh.mounted["errors"] or name == "cold" and wall > 60:
            break
    return out


def batch(tmp, args, n=1, reps=3):
    """Best of reps: n copies of SCRIPT through the batch engine."""
    tok = os.path.join(tmp, "b.tok")
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens(SCRIPT)))
    pairs = [x for i in range(n) for x in (tok, os.path.join(tmp, f"b{i}.trace"))]
    best = None
    for _ in range(reps):
        p = subprocess.run([ENGINE, KERNEL_BIN, "--program", KERNEL_TXT, *args, *pairs], capture_output=True, text=True)
        if p.returncode:
            return {"error": (p.stderr or p.stdout)[-200:]}
        js = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
        wall = [j for j in js if "wall_seconds" in j][0]["wall_seconds"]
        tok_n = sum(j["generated_tokens"] for j in js if "job" in j)
        r = {"sessions": n, "tokens": tok_n, "seconds": round(wall, 4), "tok_per_s": round(tok_n / max(wall, 1e-9), 1)}
        best = r if best is None or r["tok_per_s"] > best["tok_per_s"] else best
    with open(os.path.join(tmp, "b0.trace")) as f:
        best["trace"] = hash(f.read())
    return best


def watchdog():
    """The same lines plain and armed: overhead of the per-turn snapshot, plus the cost of one restore."""
    def run(limit):
        with LiveShell() as sh:
            if limit:
                sh.set_limit(50_000_000, 0)
            s = [sh.run(ln) for ln in LINES]
            r = None
            if limit:
                t0 = time.time()
                sh.restore()
                r = round(time.time() - t0, 6)
            sh.kill()
        return sum(x["engine_seconds"] for x in s), sum(x["generated_tokens"] for x in s), r
    plain = min(run(False)[0] for _ in range(3))
    armed = min((run(True) for _ in range(3)), key=lambda x: x[0])
    return {"tokens": armed[1], "plain_s": round(plain, 4), "armed_s": round(armed[0], 4),
            "overhead_pct": round(100 * (armed[0] / plain - 1), 2), "restore_s": armed[2],
            "live_tok_per_s": round(armed[1] / plain, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True)
    ap.add_argument("--mount", type=int, nargs="*", default=[1024, 16384])
    ap.add_argument("--mode", action="append", default=[], help='extra batch run, "name:sessions:engine args"')
    ap.add_argument("--out", default=os.path.join(ROOT, "bench", "results.jsonl"))
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="tmk_engine_bench_")
    try:
        with LiveShell(checkpoint="") as sh:
            boot = {"tokens": sh.boot["segment_generated"], "engine_s": sh.boot["segment_seconds"], "wall_s": round(sh.boot["wall_seconds"], 4)}
            sh.kill()
        ck = os.path.join(tmp, "boot.ckpt")
        for k in ("checkpoint_save_wall_s", "checkpoint_load_wall_s"):
            with LiveShell(checkpoint=ck) as sh:
                boot[k] = round(sh.boot["wall_seconds"], 4)
                sh.kill()
        tok = {"default": batch(tmp, []), "no_fastpath": batch(tmp, ["--no-fastpath"], reps=1)}
        for m in a.mode:
            name, n, rest = m.split(":", 2)
            tok[name] = batch(tmp, rest.split(), int(n))
        ref = tok["no_fastpath"].pop("trace")
        for r in tok.values():
            if "trace" in r:
                r["token_exact"] = r.pop("trace") == ref
        rec = {"date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "phase": a.phase,
               "git_sha": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
               "host": {"cpus": os.cpu_count()}, "boot": boot, "watchdog": watchdog(), "tok_per_s": tok,
               "mount": {str(n): mount(n, tmp) for n in a.mount}}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    with open(a.out, "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec, indent=1))


if __name__ == "__main__":
    main()
