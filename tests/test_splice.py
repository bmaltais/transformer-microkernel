"""Phase 3A: zero-MILP splicing, shared-knot merge, guard halt + zero-replay live splice, knot fast path."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import splice as S
from tmk.kernel import (
    BUILD,
    KERNEL_BIN,
    KERNEL_TXT,
    input_tokens,
    ksyms_path,
    load_program,
    reference_trace,
    reference_trace_swaps,
)
from tmk.runner import ENGINE, decode_stdout
from tmk.shell import LiveShell, strip_echo

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
ALLOC = os.path.join(BUILD, "allocation.yaml")
HELLO = "hello from spliced neurons\n"
SESSION = "mkdir /tmp/lab\necho hello from weights > /tmp/lab/hi\ncat /tmp/lab/hi | wc\nls /tmp/lab\npwd\n"


def engine(model, script, extra=(), program=None):
    with tempfile.TemporaryDirectory(prefix="tmk_t3a_") as tmp:
        tok, tr = os.path.join(tmp, "a.tok"), os.path.join(tmp, "a.trace")
        with open(tok, "w") as f:
            f.write(" ".join(input_tokens(script)))
        args = [ENGINE, model, *extra] + (["--program", program] if program else []) + [tok, tr]
        p = subprocess.run(args, capture_output=True, text=True, check=False)
        assert p.returncode == 0, p.stderr
        js = [json.loads(ln) for ln in p.stdout.splitlines()]
        toks = Path(tr).read_text().split()
        return toks, js[0]["model"], next(j for j in js if "job" in j)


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


def knots_equal_a_fresh_bake(prog, new, tmp):
    """The offline splice of `new` over the kernel, and a fresh MILP bake of it (--no-merge), have the same knots. Writes spliced.bin and milp.bin in the folder `tmp`. Returns (seconds of the rows, of the bake)."""
    tmp = str(tmp)
    t0 = time.perf_counter()
    edits = S.splice_rows(prog, new)
    t_rows = time.perf_counter() - t0
    assert t_rows < 0.1
    S.apply_offline(KERNEL_BIN, os.path.join(tmp, "spliced.bin"), ALLOC, edits)
    S.write_program(new, os.path.join(tmp, "spliced.txt"))
    # fresh MILP bake of the spliced program (unmerged pairs) in its own dir
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "tmk.bake", "spliced.txt", "--out", "milp.bin", "--no-merge", "--stats", "st.json"],
                       cwd=tmp, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": os.path.dirname(BUILD)}, check=False)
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
    return t_rows, t_bake


@pytest.mark.slow
def test_zero_milp_synthesis_bit_exact_vs_milp_bake(spliced, tmp_path):
    """(1) synthesis == MILP-baked layer 2 for the base kernel; (2) offline splice == a fresh MILP bake of the
    spliced program, knot for knot; (3) the spliced weights run bit-exact vs the reference interpreter."""
    prog, new = spliced
    c = S.compare_synthesis(KERNEL_BIN, ALLOC, prog)
    assert c["knots_equal"] and c["base_equal"]
    knots_equal_a_fresh_bake(prog, new, tmp_path)
    tmp = str(tmp_path)
    script = "hello\nhello > /tmp/h\ncat /tmp/h\nfoo\n"
    _, ref, ref_out = reference_trace(S.to_ref(new), script)
    for model in ("spliced.bin", "milp.bin"):
        toks, _, job = engine(os.path.join(tmp, model), script)
        assert toks == ref and job["halted"]
    assert decode_stdout(ref).count(HELLO) == 2 and "foo: command not found" in ref_out


def test_shared_knot_merge_halves_layer2():
    prog = S.read_program(KERNEL_TXT)
    st = json.loads(Path(os.path.join(BUILD, "bake_stats.json")).read_text())
    _, knots, _ = S.synthesize(prog)
    pairs = S.pair_count(prog)
    aux = st["l2_neurons"] - len(knots)                   # merged: 1 knot per non-zero second difference + a few others
    assert 0 < aux <= 16                                  # (which ones share the layer is up to the MILP schedule)
    assert st["l2_neurons_pairs"] == pairs + aux          # MILP layout: 2 per live instruction + the same others
    engine(KERNEL_BIN, "pwd\n", ["--no-fastpath"])
    assert len(knots) <= len(prog) - 1 and (len(knots) + aux) / (pairs + aux) < 0.52


def test_live_splice_zero_replay(spliced, tmp_path):
    """ramfs + cwd survive a live splice into the running engine with 0 replay tokens; the spliced builtin
    runs in the same session; the whole session trace is bit-exact vs the reference with a program swap."""
    prog, new = spliced
    tmp = str(tmp_path)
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


def test_live_splice_rollback_and_stale(spliced, tmp_path):
    prog, new = spliced
    tmp = str(tmp_path)
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    rec = S.write_record(os.path.join(tmp, "r.splice"), lay, S.splice_rows(prog, new), prog, new)
    sh = LiveShell()
    assert sh.splice(rec)["ok"]
    assert not sh.splice(rec)["ok"]                      # stale base is rejected
    assert strip_echo(sh.run("hello")["stdout"]) == HELLO
    assert sh.rollback()["ok"]
    assert "command not found" in strip_echo(sh.run("hello")["stdout"])
    sh.close()


@pytest.mark.slow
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


# ------------------------------------------------------------------ Phase 3B hardening (M1-M4, persistence, cleanups)
def _meta(sh, cmd):
    return sh._meta(cmd)


def test_consecutive_live_splices(spliced, tmp_path):
    prog, new = spliced
    ks = json.loads(Path(ksyms_path()).read_text())
    new2 = S.ext_tool_program(new, ks, "bye", "bye\n")
    S.verify_append(new, new2)
    tmp = str(tmp_path)
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    r1 = S.write_record(os.path.join(tmp, "1.splice"), lay, S.splice_rows(prog, new), prog, new, gen=1)
    r2 = S.write_record(os.path.join(tmp, "2.splice"), lay, S.splice_rows(new, new2), new, new2, gen=2)
    sh = LiveShell()
    sh.run("cd /tmp")
    assert sh.splice(r1)["ok"] and sh.splice(r2)["ok"]
    out = [strip_echo(sh.run(x)["stdout"]) for x in ("hello", "bye", "pwd")]
    fin = sh.close()
    assert out == [HELLO, "bye\n", "/tmp\n"]
    _, ref, _ = reference_trace_swaps(S.to_ref(prog), ["cd /tmp"], [(S.to_ref(new2), ["hello", "bye", "pwd"])])
    assert fin["tokens"] == ref


def test_malformed_records_rejected_without_mutation(spliced, tmp_path):
    prog, new = spliced
    tmp = str(tmp_path)
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    good = Path(S.write_record(os.path.join(tmp, "g.splice"), lay, S.splice_rows(prog, new), prog, new)).read_text()
    lines = good.splitlines()
    knot_i = next(i for i, ln in enumerate(lines) if ln.startswith("knot "))
    bad = {
        "trunc": "\n".join(lines[:-1]) + "\n",                                          # no END trailer
        "count": "\n".join(lines[:knot_i] + lines[knot_i + 1:]) + "\n",                 # n_knot mismatch
        "oob": good.replace(lines[knot_i], " ".join(lines[knot_i].split()[:6] + ["999", "1"] + lines[knot_i].split()[8:])),
        "sha": good.replace(S.program_sha256(prog), "0" * 64),
        "v1": good.replace("TMKSPLICE 2", "TMKSPLICE 1"),
    }
    sh = LiveShell()
    for k, txt in bad.items():
        p = os.path.join(tmp, k + ".splice")
        Path(p).write_text(txt)
        r = sh.splice(p)
        assert not r["ok"], (k, r)
    assert "sha256" in sh.splice(os.path.join(tmp, "sha.splice"))["error"]
    assert "command not found" in strip_echo(sh.run("hello")["stdout"])       # nothing was applied
    assert sh.splice(os.path.join(tmp, "g.splice"))["ok"]
    assert strip_echo(sh.run("hello")["stdout"]) == HELLO
    q = os.path.join(tmp, 'q".splice')                                          # error text is JSON-escaped
    r = sh.splice(q)
    assert not r["ok"] and "cannot open" in r["error"]
    sh.close()


def test_m4_immediate_mutation_outside_stub_rejected():
    prog = S.read_program(KERNEL_TXT)
    k = next(i for i in range(len(prog) - 10, 0, -1) if prog[i]["opcode"] == "local.get")
    mut = [dict(i, bytes=list(i["bytes"])) for i in prog]
    mut[k] = dict(mut[k], bytes=[(mut[k]["bytes"][0] + 1) & 255] + mut[k]["bytes"][1:])
    with pytest.raises(ValueError, match="immediate"):
        S.splice_rows(prog, mut)


@pytest.mark.slow
def test_unmerged_bin_splice_leaves_no_stale_duplicates(spliced, tmp_path):
    prog, new = spliced
    tmp = str(tmp_path)
    p = subprocess.run([sys.executable, "-m", "tmk.bake", KERNEL_TXT, "--out", "pairs.bin", "--no-merge"],
                       cwd=tmp, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": os.path.dirname(BUILD)}, check=False)
    assert p.returncode == 0, p.stderr[-500:]
    alloc = os.path.join(tmp, "allocation.yaml")
    edits = S.splice_rows(prog, new)
    S.apply_offline(os.path.join(tmp, "pairs.bin"), os.path.join(tmp, "sp.bin"), alloc, edits)
    m = S.TMK1(os.path.join(tmp, "sp.bin"))
    lay = S.discover(m, alloc)
    cnt = {}
    for g, v, o in m.neurons(lay.layer):
        kk = S.is_knot(g, v, lay.one)
        if kk:
            cnt[kk[1]] = cnt.get(kk[1], 0) + 1
    assert all(cnt.get(a, 0) <= 1 for a in edits)
    S.write_program(new, os.path.join(tmp, "sp.txt"))
    script = "hello\npwd\n"
    _, ref, _ = reference_trace(S.to_ref(new), script)
    toks, _, job = engine(os.path.join(tmp, "sp.bin"), script)
    assert toks == ref and job["halted"]
    # live: the engine applies the same record onto the UNMERGED weights (duplicates collapsed in apply_splice)
    lay0 = S.discover(S.TMK1(os.path.join(tmp, "pairs.bin")), alloc)
    rec = S.write_record(os.path.join(tmp, "r.splice"), lay0, edits, prog, new)
    sh = LiveShell(os.path.join(tmp, "pairs.bin"), KERNEL_TXT)
    assert sh.splice(rec)["ok"]
    assert strip_echo(sh.run("hello")["stdout"]) == HELLO
    fin = sh.close()
    _, ref2, _ = reference_trace_swaps(S.to_ref(prog), [], [(S.to_ref(new), ["hello"])])
    assert fin["tokens"] == ref2


def test_bake_stats_post_merge():
    from tmk.bake import file_stats

    st = json.loads(Path(os.path.join(BUILD, "bake_stats.json")).read_text())
    fs = file_stats(KERNEL_BIN)
    assert (st["nonzero"], st["params"], st["sparsity_pct"], st["d_ffn"]) == (fs["nonzero"], fs["params"], fs["sparsity_pct"], fs["d_ffn"])


def test_rebuild_resplices_text_tools_and_sanitizes(tmp_path):
    from tmk.evolve import sanitize_text

    assert sanitize_text("a\x01b\x04c\x05d\x1e\n") == "abcd\n"
    j = tmp_path / "ext_tools.json"
    j.write_text(json.dumps([{"kind": "text", "name": "hello", "text": HELLO}, {"kind": "text", "name": "bye", "text": "bye\n"}]))
    import shutil

    for e in ("txt", "bin"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), tmp_path)
    txt, binp = str(tmp_path / "microkernel.txt"), str(tmp_path / "microkernel.bin")
    assert S.resplice_journal(txt, binp, ALLOC, json.loads(Path(ksyms_path()).read_text()), str(j)) == 2
    toks, _, _ = engine(binp, "hello\nbye\n", program=txt)
    _, ref, out = reference_trace(S.to_ref(S.read_program(txt)), "hello\nbye\n")
    assert toks == ref and HELLO in out and "bye\n" in out


# ------------------------------------------------------------------ a tool that uses the new operations
def ops_program():
    """The kernel with a tool `ops` that stores a byte and a word around the top of tool RAM, reads them back, and adds to a local:
    prints A (0x20000), then A B (0x3fffe, 0x3ffff), then 0 and 0 (0x40000, 0x40001 were not written: +'0'), then i (100 + 5): AAB00i."""
    prog = S.read_program(KERNEL_TXT)
    with open(ksyms_path()) as f:
        ks = json.load(f)
    putc = ks["funcs"]["tmk_putc"]["pc"]

    def body(tool0):
        out = []

        def put(*ins):
            out.extend(ins)
            out.append(S._ins("call", putc - (tool0 + len(out)) - 1))

        def at(address):
            return [S._ins("i32.const", address), S._ins("i32.load8_u", 0)]

        out += [S._ins("i32.const", 0x20000), S._ins("i32.const", ord("A")), S._ins("tool.store8", 0)]
        put(*at(0x20000))
        out += [S._ins("i32.const", 0x3FFFE), S._ins("i32.const", 0x44434241), S._ins("tool.store", 0)]   # A B inside, C D past the end
        put(*at(0x3FFFE))
        put(*at(0x3FFFF))
        out += [S._ins("i32.const", 0x40000), S._ins("i32.const", 0x5A), S._ins("tool.store8", 0)]       # outside: dropped
        put(*at(0x40000), S._ins("i32.const", 48), S._ins("i32.add"))
        put(*at(0x40001), S._ins("i32.const", 48), S._ins("i32.add"))
        out += [S._ins("i32.const", 100), S._ins("local.set", 1), S._ins("local.addi", 1 << 24 | 5)]
        put(S._ins("local.get", 1))
        out += [S._ins("i32.const", 0), S._ins("return", ~(len(out) + 1) & 0xFFFFFFFF)]
        return out

    return prog, S._region(prog, ks, b"ops", body)


def test_a_tool_that_uses_the_new_operations_splices_live_and_equals_the_reference(tmp_path):
    prog, new = ops_program()
    S.verify_append(prog, new)
    edits = S.splice_rows(prog, new)
    S.apply_offline(KERNEL_BIN, str(tmp_path / "s.bin"), ALLOC, edits)
    assert S.compare_synthesis(str(tmp_path / "s.bin"), ALLOC, new)["knots_equal"]          # the synthesis knows the new opcodes' columns
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    rec = S.write_record(str(tmp_path / "r.splice"), lay, edits, prog, new)
    with LiveShell(checkpoint="") as sh:
        sh.run("echo kept > /f")
        assert sh.splice(rec)["ok"]
        out = strip_echo(sh.run("ops")["stdout"])
        assert out == "AAB00i", repr(out)
        assert sh.run("cat /f")["stdout"].endswith("kept\n\x1e")
        got = sh.close()["tokens"]
    _, ref, _ = reference_trace_swaps(S.to_ref(prog), ["echo kept > /f"], [(S.to_ref(new), ["ops", "cat /f"])])
    assert got == ref


@pytest.mark.slow
def test_the_new_operations_give_the_knots_of_a_full_bake(tmp_path):
    """A program with local.addi and the tool stores in its appended region: the zero-MILP synthesis equals a fresh MILP bake, knot for knot."""
    prog, new = ops_program()
    knots_equal_a_fresh_bake(prog, new, tmp_path)


def test_splice_rows_equal_the_synthesis_for_random_regions_one_on_another():
    """Whatever follows a local.addi (it leaves the local's index in the immediate column): the edits of splice_rows give the knots of the new program."""
    import random

    prog, ks = ops_program()[0], json.loads(Path(ksyms_path(KERNEL_TXT)).read_text())

    def knots(p):
        _, a, s = S.synthesize(p)
        return {int(x): tuple(map(int, row)) for x, row in zip(a, s)}

    r = random.Random(1)
    imm = {"local.addi": lambda: r.randrange(64) << 24 | r.randrange(1 << 24), "i32.const": lambda: r.randrange(1 << 32), "local.get": lambda: r.randrange(64),
           "local.set": lambda: r.randrange(64), "tool.store": lambda: r.randrange(1 << 16), "i32.load": lambda: r.randrange(1 << 16)}
    for _ in range(4):
        old = prog
        for name in (b"aa", b"bb", b"cc"):
            code = [S._ins(op, imm.get(op, int)()) for op in r.choices([*imm, "i32.add", "drop", "tool.store8"], k=40)]
            new = S._region(old, ks, name, lambda t0, code=code: code + [S._ins("i32.const", 0), S._ins("return", ~(len(code) + 1) & 0xFFFFFFFF)])
            got = {**knots(old), **{a: tuple(map(int, row)) for a, row in S.splice_rows(old, new).items()}}
            assert {a: row for a, row in got.items() if any(row)} == knots(new)
            old = new


def test_a_callee_cannot_reach_its_callers_locals(tmp_path):
    """The caller's local 1 holds 'A'; the callee runs a local.addi and then writes its own local 1. The splice must keep the frames apart."""
    prog = S.read_program(KERNEL_TXT)
    ks = json.loads(Path(ksyms_path(KERNEL_TXT)).read_text())
    putc = ks["funcs"]["tmk_putc"]["pc"]
    callee = [S._ins("i32.const", 0x20000), S._ins("i32.load8_u", 67), S._ins("drop"), S._ins("local.addi", 3 << 24), S._ins("i32.const", 0),
              S._ins("i32.const", ord("Z")), S._ins("local.set", 1), S._ins("drop"), S._ins("return", ~8 & 0xFFFFFFFF)]

    def body(t0):
        return [S._ins("i32.const", ord("A")), S._ins("local.set", 1), S._ins("call", 4), S._ins("local.get", 1),
                S._ins("call", putc - (t0 + 4) - 1), S._ins("i32.const", 0), S._ins("return", ~6 & 0xFFFFFFFF), *callee]

    new = S._region(prog, ks, b"aa", body)
    S.verify_append(prog, new)
    rec = S.write_record(str(tmp_path / "r.splice"), S.discover(S.TMK1(KERNEL_BIN), ALLOC), S.splice_rows(prog, new), prog, new)
    with LiveShell(checkpoint="") as sh:
        assert sh.splice(rec)["ok"]
        out = sh.run("aa")["stdout"]
    assert out.endswith("\nA\x1e"), repr(out)
