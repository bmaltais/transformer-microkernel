"""Phase 3A: zero-MILP splicing, shared-knot merge, guard halt + zero-replay live splice, knot fast path."""
import json
import os
import subprocess
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import splice as S  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, KERNEL_TXT, input_tokens, ksyms_path, load_program, reference_trace, reference_trace_swaps  # noqa: E402
from tmk.runner import ENGINE, decode_stdout  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
ALLOC = os.path.join(BUILD, "allocation.yaml")
HELLO = "hello from spliced neurons\n"
SESSION = "mkdir /tmp/lab\necho hello from weights > /tmp/lab/hi\ncat /tmp/lab/hi | wc\nls /tmp/lab\npwd\n"


def engine(model, script, extra=(), program=None):
    tmp = tempfile.mkdtemp(prefix="tmk_t3a_")
    tok, tr = os.path.join(tmp, "a.tok"), os.path.join(tmp, "a.trace")
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens(script)))
    args = [ENGINE, model, *extra] + (["--program", program] if program else []) + [tok, tr]
    p = subprocess.run(args, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    js = [json.loads(ln) for ln in p.stdout.splitlines()]
    toks = open(tr).read().split()
    return toks, js[0]["model"], [j for j in js if "job" in j][0]


@pytest.fixture(scope="module")
def spliced():
    prog = S.read_program(KERNEL_TXT)
    with open(ksyms_path()) as f:
        ks = json.load(f)
    new = S.ext_tool_program(prog, ks, "hello", HELLO)
    S.verify_append(prog, new)
    return prog, new


def test_guard_and_ext_dispatch_layout():
    prog = S.read_program(KERNEL_TXT)
    with open(ksyms_path()) as f:
        ks = json.load(f)
    S.check_guard(prog)                                   # prog[-1] == halt, unreachable, no fallthrough
    assert ks["guard"] == len(prog) - 1 and ks["stub"] == len(prog) - 3 and ks["ext_dispatch"] == len(prog) - 4
    assert [i["opcode"] for i in prog[-4:]] == ["local.set", "i32.const", "return", "halt"]
    # unknown commands still fall through the stub to "command not found"
    _, _, out = reference_trace(load_program(), "foo\n")
    assert "foo: command not found" in out


def test_zero_milp_synthesis_bit_exact_vs_milp_bake(spliced):
    """(1) synthesis == MILP-baked layer 2 for the base kernel; (2) offline splice == a fresh MILP bake of the
    spliced program, knot for knot; (3) the spliced weights run bit-exact vs the reference interpreter."""
    prog, new = spliced
    c = S.compare_synthesis(KERNEL_BIN, ALLOC, prog)
    assert c["knots_equal"] and c["base_equal"]
    tmp = tempfile.mkdtemp(prefix="tmk_t3a_")
    t0 = time.perf_counter()
    edits = S.splice_rows(prog, new)
    t_rows = time.perf_counter() - t0
    assert t_rows < 0.1
    S.apply_offline(KERNEL_BIN, os.path.join(tmp, "spliced.bin"), ALLOC, edits)
    S.write_program(new, os.path.join(tmp, "spliced.txt"))
    # fresh MILP bake of the spliced program (unmerged pairs) in its own dir
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "tmk.bake", "spliced.txt", "--out", "milp.bin", "--no-merge", "--stats", "st.json"],
                       cwd=tmp, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": os.path.dirname(BUILD)})
    t_bake = time.time() - t0
    assert p.returncode == 0, p.stderr[-500:]
    a = S.TMK1(os.path.join(tmp, "spliced.bin"))
    b = S.TMK1(os.path.join(tmp, "milp.bin"))
    la, lb = S.discover(a, ALLOC), S.discover(b, os.path.join(tmp, "allocation.yaml"))
    ka, _ = S.knots_of(a, la)
    kb, _ = S.knots_of(b, lb)
    assert sorted(ka) == sorted(kb) and all((ka[k] == kb[k]).all() for k in ka)
    assert S.compare_synthesis(os.path.join(tmp, "milp.bin"), os.path.join(tmp, "allocation.yaml"), new)["knots_equal"]
    assert t_rows * 100 < t_bake
    script = "hello\nhello > /tmp/h\ncat /tmp/h\nfoo\n"
    _, ref, ref_out = reference_trace(S.to_ref(new), script)
    for model in ("spliced.bin", "milp.bin"):
        toks, _, job = engine(os.path.join(tmp, model), script)
        assert toks == ref and job["halted"]
    assert decode_stdout(ref).count(HELLO) == 2 and "foo: command not found" in ref_out


def test_shared_knot_merge_halves_layer2():
    prog = S.read_program(KERNEL_TXT)
    st = json.load(open(os.path.join(BUILD, "bake_stats.json")))
    base, knots, rows = S.synthesize(prog)
    pairs = S.pair_count(prog)
    assert st["l2_neurons_pairs"] == pairs + 4            # MILP layout: 2 per live instruction + 4 aux
    assert st["l2_neurons"] == len(knots) + 4             # merged: 1 knot per non-zero second difference + 4 aux
    _, model, _ = engine(KERNEL_BIN, "pwd\n", ["--no-fastpath"])
    assert len(knots) <= len(prog) - 1 and (len(knots) + 4) / (pairs + 4) < 0.52


def test_live_splice_zero_replay(spliced):
    """ramfs + cwd survive a live splice into the running engine with 0 replay tokens; the spliced builtin
    runs in the same session; the whole session trace is bit-exact vs the reference with a program swap."""
    prog, new = spliced
    tmp = tempfile.mkdtemp(prefix="tmk_t3a_")
    edits = S.splice_rows(prog, new)
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    rec = S.write_record(os.path.join(tmp, "r.splice"), lay, edits, prog, new)
    before = ["mkdir /home/u", "cd /home/u", "echo kept > f", "hello"]
    after = ["hello", "pwd", "cat f", "hello > g", "cat g", "nope"]
    sh = LiveShell()
    a = [sh.run(ln) for ln in before]
    assert "hello: command not found" in strip_echo(a[-1]["stdout"])
    ctx = a[-1]["context_tokens"]
    r = sh.splice(rec)
    assert r["ok"] and r["replay_tokens"] == 0 and r["context"] == ctx and r["program_n"] == len(new)
    b = [sh.run(ln) for ln in after]
    assert b[0]["context_tokens"] == ctx + b[0]["generated_tokens"]   # nothing replayed
    fin = sh.close()
    out = [strip_echo(x["stdout"]) for x in b]
    assert out[0] == HELLO and out[1] == "/home/u\n" and out[2] == "kept\n" and out[4] == HELLO
    assert "nope: command not found" in out[5]
    _, ref, _ = reference_trace_swaps(S.to_ref(prog), before, [(S.to_ref(new), after)])
    assert fin["tokens"] == ref


def test_live_splice_rollback_and_stale(spliced):
    prog, new = spliced
    tmp = tempfile.mkdtemp(prefix="tmk_t3a_")
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    rec = S.write_record(os.path.join(tmp, "r.splice"), lay, S.splice_rows(prog, new), prog, new)
    sh = LiveShell()
    assert sh.splice(rec)["ok"]
    assert not sh.splice(rec)["ok"]                      # stale base is rejected
    assert strip_echo(sh.run("hello")["stdout"]) == HELLO
    assert sh.rollback()["ok"]
    assert "command not found" in strip_echo(sh.run("hello")["stdout"])
    sh.close()


def test_fastpath_bit_exact_and_speedup():
    _, ref, _ = reference_trace(load_program(), SESSION)
    fast, mf, jf = engine(KERNEL_BIN, SESSION)
    dense, md, jd = engine(KERNEL_BIN, SESSION, ["--no-fastpath"])
    t4, _, _ = engine(KERNEL_BIN, SESSION, ["--threads", "4"])
    assert mf["fastpath"] and mf["knot_blocks"] == 1 and not md["fastpath"]
    assert fast == dense == t4 == ref
    speed = jf["tok_per_s"] / jd["tok_per_s"]
    print(f"fast {jf['tok_per_s']} tok/s vs dense {jd['tok_per_s']} tok/s = {speed:.2f}x")
    assert speed >= 2.0
