"""Run shell scripts through the baked transformer (C++ engine), with
optional parallel dispatch of background jobs and bit-exact verification."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

from .hardware import engine_args
from .hostos import engine_name
from .kernel import BUILD, KERNEL_BIN, input_tokens

ENGINE = os.path.join(BUILD, engine_name())
RS = "\x1e"
NAK = "\x15"  # kernel marker before "command not found"


def decode_stdout(tokens) -> str:
    out = []
    for t in tokens:
        if t.startswith("out(") and t.endswith(")"):
            body = t[4:-1]
            out.append(body if len(body) == 1 else chr(int(body, 16)))
    return "".join(out)


def run_engine(scripts, threads=1, jobs=1, stream=False, model=KERNEL_BIN, *, tokens=True, max_gen=None, timeout=None, device=None,
               on_start=None):
    """Run each script as an independent kernel session. Returns (results, info).
    tokens=False asks the engine for the out(..) tokens only: results have no "tokens", stdout is the same (and the files are small).
    device (cpu | cuda | auto) is a placement; `--cpu` (hardware.set_backend) wins over it. max_gen is the engine's --max-gen, timeout
    its per-session wall limit in seconds (a timeout keeps the batch off the GPU). on_start(process) lets a scheduler end the engine.
    info["model"]["device"] is where the sessions really ran. The temp dir is gone when this returns, however it ends."""
    tmp = tempfile.mkdtemp(prefix="tmk_run_")
    p = None
    try:
        args = [ENGINE, model, "--threads", str(threads), "--jobs", str(jobs), *engine_args(True, device)]
        if stream:
            args.append("--stream")
        if max_gen:
            args += ["--max-gen", str(int(max_gen))]
        if timeout:
            args += ["--timeout-ms", str(int(timeout * 1000))]
        if not tokens:
            args.append("--outputs-only")
        for i, s in enumerate(scripts):
            tok = os.path.join(tmp, f"s{i}.tok")
            with open(tok, "w") as f:
                f.write(" ".join(input_tokens(s)))
            args += [tok, os.path.join(tmp, f"s{i}.trace")]
        t0 = time.time()
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=None if stream else subprocess.PIPE, text=True)
        if on_start:
            on_start(p)
        try:
            out, err = p.communicate(timeout=timeout + 30 if timeout else None)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise TimeoutError(f"engine exceeded {timeout:.0f}s") from None
        info = {"jobs_meta": {}, "host_wall_seconds": time.time() - t0}
        for line in out.splitlines():
            d = json.loads(line)
            if "job" in d:
                info["jobs_meta"][d["job"]] = d
            else:
                info.update(d)
        if p.returncode not in (0, 2):
            raise RuntimeError(f"engine failed ({p.returncode}): {err}")
        results = []
        for i in range(len(scripts)):
            with open(os.path.join(tmp, f"s{i}.trace")) as f:
                toks = f.read().split()
            results.append({**({"tokens": toks} if tokens else {}), "stdout": decode_stdout(toks), **info["jobs_meta"][i]})
        return results, info
    finally:
        if p is not None and p.poll() is None:
            p.kill()
            p.wait()
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ job planner
@dataclass
class Plan:
    lines: list  # (text, kind) kind in {"fg", "bg"}
    sessions: list = field(default_factory=list)  # list of scripts; [0] = parent
    owner: list = field(default_factory=list)  # per line: (session index, record index)


def split_lines(script: str):
    from .kernel import shell_segments

    out = []
    for raw in shell_segments(script):
        t = raw.strip()
        if t and not t.startswith("#"):
            out.append(t)
    return out


def plan_script(script: str) -> Plan:
    """Fork-style plan: foreground lines run in the parent session; each
    'cmd &' line runs in its own session that replays the parent's history up
    to that point (a snapshot of the whole machine, ramfs included). Like a
    POSIX subshell/fork, a job's changes never flow back to the parent or its
    siblings. 'wait' is the join point (a no-op inside the kernel)."""
    lines = []
    for t in split_lines(script):
        if t.endswith("&") and not t.endswith("&&"):
            lines.append((t[:-1].strip(), "bg"))
        else:
            lines.append((t, "fg"))
    plan = Plan(lines=lines)
    parent_hist = []
    plan.sessions.append(None)
    for text, kind in lines:
        if kind == "fg":
            plan.owner.append((0, len(parent_hist)))
            parent_hist.append(text)
        else:
            sess = parent_hist + [text]
            plan.owner.append((len(plan.sessions), len(sess) - 1))
            plan.sessions.append("\n".join(sess))
    plan.sessions[0] = "\n".join(parent_hist)
    return plan


def assemble(plan: Plan, stdouts) -> str:
    recs = [s.split(RS) for s in stdouts]
    return "".join(recs[si][ri] for si, ri in plan.owner).replace(NAK, "")


def run_script(script, threads=1, jobs=1, parallel=False, stream=False, tokens=True, remote=None, send=False):
    """parallel=False: whole script in one kernel session ('&' ignored).
    parallel=True : fork-style job dispatch over 'jobs' worker threads, placed by the scheduler (CPU, GPU or `remote`: tmk/scheduler.py).
    send: the batch goes to `remote` whatever its size. tokens=False keeps the token traces out of the results (--verify needs them)."""
    if not parallel:
        res, info = run_engine([script], threads=threads, jobs=1, stream=stream, tokens=tokens)
        return res[0]["stdout"].replace(RS, "").replace(NAK, ""), res, info, None
    from .scheduler import Scheduler

    plan = plan_script(script)
    sched = Scheduler(remote=remote)
    try:
        res, info = sched.run(plan.sessions, threads=threads, jobs=jobs, tokens=tokens, device="remote" if send else None)
    finally:
        sched.close()
    return assemble(plan, [r["stdout"] for r in res]), res, info, plan


def verify(scripts, results):
    """Compare every session's full token trace with the reference interpreter
    and its stdout with wasmtime running the original .wasm."""
    from .kernel import load_program, reference_trace, wasmtime_stdout

    prog = load_program()
    report = []
    for s, r in zip(scripts, results):
        n_instr, ref, out = reference_trace(prog, s)
        report.append({
            "wasm_instructions": n_instr,
            "trace_tokens": len(ref),
            "trace_bit_exact": r["tokens"] == ref,
            "stdout_matches_reference": r["stdout"] == out,
            "stdout_matches_wasmtime": r["stdout"] == wasmtime_stdout(s),
        })
    return report
