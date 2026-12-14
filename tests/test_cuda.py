"""Issue #8 CUDA backend: batch sessions on the GPU (build-out/libtmk_cuda.so, engine --device cuda) must give exactly the
CPU engine's traces and job lines. Skipped without the library or a usable GPU."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tmk.kernel import KERNEL_BIN, KERNEL_TXT, input_tokens
from tmk.runner import ENGINE

from test_fused import random_program, write_model
from test_tool_store import addi_program, as_dicts, edge_program, frames_program

LIB = os.path.join(os.path.dirname(ENGINE), "libtmk_cuda.so")
pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE) and os.path.exists(LIB)), reason="run ./build.sh first (needs nvcc)")

BENCH = "mkdir /tmp/x\necho alpha beta gamma > /tmp/x/f\ncat /tmp/x/f | wc\nls /tmp/x\npwd\nuname\npost 907\n"
TAS = "\n".join(["mkdir /src", "cd /src", 'echo ".tool xs" > xs.s'] + [f'echo "{ln}" >> xs.s' for ln in
                 ["i32.const 120", "call tmk_putc", "i32.const 10", "call tmk_putc", "i32.const 0", "return"]] + ["tas xs.s", "xs", "ls"]) + "\n"
TC = "\n".join(["mkdir /src", "cd /src", 'echo "int ar() {" > ar.c', 'echo "  puti(7 + 3 * 2); putc(10);" >> ar.c', 'echo "  return 0;" >> ar.c',
                'echo "}" >> ar.c', "tc ar.c -o ar.tas", "ls"]) + "\n"
MIXED = [BENCH, "post 1\n", "post 907\n", "post 4660\n", "echo a b c > /f\ncat /f /f | wc\nls /\n", "mkdir /d\ncd /d\necho x > y\npwd\nls\ncat y\n", TAS, TC, "nosuchcmd\n", "uname\n"]


def run(tmp, scripts, device, *args, env=None, jobs=4, raw=()):
    """One batch run; returns (model line, job lines by job, last line, stderr, traces)."""
    pairs, traces = [], []
    prompts = [" ".join(input_tokens(s)) for s in scripts] + list(raw)
    for i, s in enumerate(prompts):
        tok, tr = os.path.join(tmp, f"{device}{i}.tok"), os.path.join(tmp, f"{device}{i}.trace")
        with open(tok, "w") as f:
            f.write(s)
        pairs += [tok, tr]
        traces.append(tr)
    e = {**os.environ, **(env or {})}
    p = subprocess.run([ENGINE, KERNEL_BIN, "--program", KERNEL_TXT, "--jobs", str(jobs), "--device", device, *args, *pairs],
                       capture_output=True, text=True, env=e, timeout=120, check=False)
    assert p.returncode in (0, 2), p.stderr
    lines = [json.loads(x) for x in p.stdout.splitlines()]
    jobs_by = {j["job"]: {k: j[k] for k in ("prompt_tokens", "generated_tokens", "halted", "aborted")} for j in lines if "job" in j}
    out = []
    for tr in traces:
        with open(tr) as f:
            out.append(f.read())
    return lines[0]["model"], jobs_by, lines[-1], p.stderr, out


def same_as_cpu(tmp, scripts, *args, env=None, reruns=0, raw=()):
    m, jobs, last, err, traces = run(tmp, scripts, "cuda", *args, env=env, raw=raw)
    assert m["device"] == "cuda" and last["cpu_reruns"] == reruns, (m, last, err)
    cm, cjobs, _, _, ctraces = run(tmp, scripts, "cpu", *args, raw=raw)
    assert cm["device"] == "cpu"
    assert jobs == cjobs
    assert all(a == b for a, b in zip(traces, ctraces))
    return jobs


@pytest.fixture(scope="module", autouse=True)
def gpu(tmp_path_factory):
    m, *_ = run(str(tmp_path_factory.mktemp("probe")), ["echo\n"], "cuda")
    if m["device"] != "cuda":
        pytest.skip("no usable GPU")


def test_mixed_batch_is_token_exact(tmp_path):
    jobs = same_as_cpu(str(tmp_path), MIXED)
    assert all(j["halted"] for j in jobs.values()) and len(jobs) == len(MIXED)


def test_wait_input_sessions(tmp_path):
    """An empty prompt boots the live shell, which reads its lines through wait_input from --input (0 after the end)."""
    inp = tmp_path / "in.txt"
    inp.write_text("echo from input\nls /\npost 5")
    jobs = same_as_cpu(str(tmp_path), ["", "echo a\n", "", "post 1\n"], "--input", str(inp))
    bare = run(str(tmp_path), [""], "cpu")[1][0]
    assert jobs[0]["halted"] and jobs[0]["generated_tokens"] > 2 * bare["generated_tokens"]


def test_max_gen_aborts(tmp_path):
    jobs = same_as_cpu(str(tmp_path), MIXED[:5], "--max-gen", "30000")
    assert all(j["aborted"] == "max_tokens" and j["generated_tokens"] == 30000 for j in jobs.values())


def test_one_session_and_hundreds(tmp_path):
    same_as_cpu(str(tmp_path), [BENCH])
    same_as_cpu(str(tmp_path), ["echo a\n", "post 3\n", "mkdir /a\nls /\n", "echo b | wc\n"] * 100)


def test_sessions_the_device_cannot_hold_run_again_on_the_cpu(tmp_path):
    short = run(str(tmp_path), ["echo a\n"], "cpu")[1][0]["generated_tokens"]
    cap = str(short + 2000)                               # fits the echo sessions, not BENCH, TAS or post
    jobs = same_as_cpu(str(tmp_path), ["echo a\n", BENCH, "echo b\n", TAS, "post 2\n", BENCH], env={"TMK_CUDA_CAP": cap}, reruns=4)
    assert jobs[1]["generated_tokens"] > int(cap) and jobs[0]["generated_tokens"] < int(cap)


def test_prompts_the_circuit_does_not_take_go_to_the_cpu(tmp_path):
    raw = ["00 commit(+0,sts=0,bt=0)", "start 00 start commit(+0,sts=0,bt=0)", "start 00 halt commit(+0,sts=0,bt=0)"]
    same_as_cpu(str(tmp_path), ["echo a\n"], "--max-gen", "3000", reruns=3, raw=raw)


def test_auto_and_cuda_fall_back_without_a_gpu(tmp_path):
    env = {"CUDA_VISIBLE_DEVICES": ""}
    scripts = ["echo\n"] * 80
    m, jobs, _, err, traces = run(str(tmp_path), scripts, "auto", env=env, jobs=1)
    assert m["device"] == "cpu" and err == ""
    m, jobs2, _, err, traces2 = run(str(tmp_path), scripts[:2], "cuda", env=env)
    assert m["device"] == "cpu" and len(err.strip().splitlines()) == 1 and "--device cuda" in err
    assert jobs2[0] == jobs[0] and traces2[0] == traces[0]


def test_random_programs_match_the_cpu_circuit(tmp_path):
    """Every opcode, not only what the kernel happens to run."""
    model, tok = str(tmp_path / "m.bin"), tmp_path / "in.tok"
    tok.write_text("start 00 commit(+0,sts=0,bt=0)")
    for seed in range(8):
        write_model(random_program(3000 + seed, calls=False), model)
        out = {}
        for device in ("cpu", "cuda"):
            p = subprocess.run([ENGINE, model, "--device", device, str(tok), str(tmp_path / device)], capture_output=True, text=True, timeout=60, check=False)
            last = json.loads(p.stdout.splitlines()[-1])
            assert p.returncode == 0 and last.get("cpu_reruns", 0) == 0, (seed, p.stdout, p.stderr)
            out[device] = (tmp_path / device).read_text()
        assert out["cpu"] == out["cuda"] and len(out["cpu"]) > 5000, seed


def test_tool_stores_and_local_addi_match_the_cpu_circuit(tmp_path):
    """The edge cases of tool RAM and every value of local.addi: the GPU drops the same bytes and adds the same sums."""
    from transformer_vm.wasm.interpreter import OPCODES

    model, tok = str(tmp_path / "m.bin"), tmp_path / "in.tok"
    tok.write_text("start 00 commit(+0,sts=0,bt=0)")
    for code, _ in (edge_program(random_stores=150), addi_program(), frames_program()):
        write_model(as_dicts(code + [(op, 1) for op in OPCODES if not op.startswith("global.")]), model)
        out = {}
        for device in ("cpu", "cuda"):
            p = subprocess.run([ENGINE, model, "--device", device, "--max-gen", "400000", str(tok), str(tmp_path / device)], capture_output=True, text=True, timeout=100, check=False)
            assert p.returncode == 0 and json.loads(p.stdout.splitlines()[0])["model"]["device"] == device, (p.stdout, p.stderr)
            out[device] = (tmp_path / device).read_text()
        assert out["cpu"] == out["cuda"] and len(out["cpu"]) > 500
