"""Compiled circuit (tmk/fuse.py, engine/fused.h): token-exact against the dense engine and the reference interpreter on random
programs, on live sessions (splice, watchdog, restore, checkpoint) and in what it refuses to run."""
import json
import os
import random
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tmk import fuse
from tmk import splice as S
from tmk.kernel import BUILD, KERNEL_BIN, KERNEL_TXT
from tmk.runner import ENGINE
from tmk.shell import LiveShell

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
ALLOC = os.path.join(BUILD, "allocation.yaml")
INPUT_BASE = int.from_bytes(bytes.fromhex("".join(Path(KERNEL_TXT).read_text().split("\n")[1].split()[1:5])), "little") if os.path.exists(KERNEL_TXT) else 0
BINARY = ["add", "sub", "eq", "ne", "lt_s", "lt_u", "gt_s", "gt_u", "le_s", "le_u", "ge_s", "ge_u"]
LOADS, STORES = ["load", "load8_s", "load8_u", "load16_s", "load16_u"], ["store", "store8", "store16"]


def random_program(seed, far=False, n=700, calls=True):
    """Structured random code: every opcode, balanced branches, nested calls that read locals never written in their frame.
    far: RAM addresses anywhere in 32 bits. calls=False: for the reference interpreter (one flat set of locals) and the GPU
    (what a call leaves on the stack becomes a wild address, which it hands to the CPU)."""
    r = random.Random(seed)
    code = [("input_base", INPUT_BASE)]   # the kernel's own: the base constants of its ROM stay in the model (write_model)
    nloc = 6

    def const():
        return ("i32.const", r.choice([0, 1, 5, 127, 128, 255, 256, 32768, 65535, 2**31 - 1, 2**31, 2**32 - 1, r.randrange(2**32), r.randrange(300)]))

    def addr():
        return ("i32.const", r.choice([0xFFFFFFF0, 0x02000000, 0x7FFFFFFC]) + r.randrange(8) if far and r.random() < .5 else 4096 + r.randrange(40))

    def expr(d):
        k = r.random()
        if d == 0 or k < .25:
            return [const()]
        if k < .45:
            return [("local.get", r.randrange(nloc))]
        if k < .6:
            return [addr(), ("i32." + r.choice(LOADS), r.randrange(6))]
        if k < .67:
            return expr(d - 1) + [("i32.eqz", 0)]
        if k < .75:
            return expr(d - 1) + expr(d - 1) + expr(d - 1) + [("select", 0)]
        if k < .8:
            return expr(d - 1) + [("local.tee", r.randrange(nloc))]
        return expr(d - 1) + expr(d - 1) + [("i32." + r.choice(BINARY), 0)]

    def block(size, calls):
        out = []
        while len(out) < size:
            k = r.random()
            if k < .3:
                out += expr(3) + [("local.set", r.randrange(nloc))]
            elif k < .55:
                out += [addr()] + expr(2) + [("i32." + r.choice(STORES), r.randrange(6))]
            elif k < .7:
                out += expr(2) + [("output", 0)]
            elif k < .8:
                out += expr(1) + [("drop", 0)]
            elif k < .93:
                body = block(6, calls)
                out += expr(2) + [("br_if", len(body))] + body
            elif calls:
                out += [("call", r.choice(calls))]
        return out

    if not calls:
        for i in range(nloc):
            code += [const(), ("local.set", i)]
    code += block(n, ["f", "g"] if calls else []) + [("halt", 0)]
    at = {"f": len(code)}
    code += block(40, ["g"]) + [("return", 0)]
    at["g"] = len(code)
    code += block(30, []) + [("br", 1), ("halt", 0), ("return", 0), ("halt", 0)]
    prog = []
    for i, (op, v) in enumerate(code):
        v = at[v] - i - 1 if isinstance(v, str) else 2**32 - 2 if op == "return" else v
        prog.append({"opcode": op, "bytes": [(v >> (8 * j)) & 255 for j in range(4)]})
    return prog


_KERNEL = []


def write_model(prog, path):
    """The kernel's model with its ROM replaced by prog (same circuit)."""
    if not _KERNEL:
        m = S.TMK1(KERNEL_BIN)
        lay = S.discover(m, ALLOC)
        _KERNEL.append((lay, S.knots_of(m, lay)[1], [None if x == lay.layer else m.neurons(x) for x in range(m.L)]))
    lay, aux, layers = _KERNEL[0]
    m = S.TMK1(KERNEL_BIN)
    _, a, s = S.synthesize(prog)
    rom = [S._knot_neuron(lay, m.D, int(x), y) for x, y in zip(a, s)] + aux
    m.set_layers([rom if x is None else x for x in layers])
    m.save(path)


def run(tmp, model, *args, prompt="start 00 commit(+0,sts=0,bt=0)"):
    tok, out = os.path.join(tmp, "in.tok"), os.path.join(tmp, "out.trace")
    with open(tok, "w") as f:
        f.write(prompt)
    p = subprocess.run([ENGINE, model, "--max-gen", "60000", *args, tok, out], capture_output=True, text=True, timeout=60, check=False)
    assert p.returncode in (0, 2), p.stderr
    with open(out) as f:
        return f.read().split(), json.loads(p.stdout.splitlines()[0])["model"]["circuit"]


def first_diff(a, b):
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return i, a[max(0, i - 6):i + 3], b[max(0, i - 6):i + 3]


@pytest.mark.parametrize("seed", range(6))
def test_random_programs_match_dense(tmp_path, seed):
    prog = random_program(seed)
    write_model(prog, str(tmp_path / "m.bin"))
    got, circuit = run(tmp_path, str(tmp_path / "m.bin"))
    assert circuit != "none" and len(got) > 1000
    for mode in ("--no-fused", "--no-fastpath"):
        ref, c = run(tmp_path, str(tmp_path / "m.bin"), mode)
        assert c == "none"
        assert got == ref, (mode, first_diff(got, ref))


@pytest.mark.parametrize("seed", range(100, 106))
def test_far_addresses_match_reference(tmp_path, monkeypatch, seed):
    """Keys far outside the direct tables, where K*K no longer fits a double: the circuit still equals the interpreter."""
    from transformer_vm.wasm import reference

    monkeypatch.setattr(reference, "bytearray", lambda n: defaultdict(int), raising=False)   # a 4 GB address space
    prog = random_program(seed, far=True, calls=False)
    write_model(prog, str(tmp_path / "m.bin"))
    got, _ = run(tmp_path, str(tmp_path / "m.bin"))
    ref = ["start"] + reference.run(S.to_ref(prog), "", max_tokens=60000, trace=True)[3]
    n = min(len(got), len(ref))
    assert got[:n] == ref[:n], first_diff(got, ref)


def test_other_weights_run_on_the_generic_engine(tmp_path):
    """A model whose non-ROM weights differ from the compiled ones never runs on the circuit."""
    prog = random_program(1)
    write_model(prog, str(tmp_path / "a.bin"))
    ref, circuit = run(tmp_path, str(tmp_path / "a.bin"))
    m = S.TMK1(str(tmp_path / "a.bin"))
    m.head[m.head != 0] *= 2.0                             # same argmax, other weights
    m.save(str(tmp_path / "b.bin"))
    got, other = run(tmp_path, str(tmp_path / "b.bin"))
    assert (circuit, other) == (fuse_hash(), "none") and got == ref


def fuse_hash():
    with open(os.path.join(BUILD, "tmk_circuit.h")) as f:
        return f.read().split('TMK_CIRCUIT_HASH "')[1].split('"')[0]


def test_unsupported_weights_are_refused(tmp_path):
    """The compiler proves the structure it uses: a key that is not (2K, -K^2 + recency) must not compile."""
    m = S.TMK1(KERNEL_BIN)
    lay = S.discover(m, ALLOC)
    for layer in range(lay.layer + 1, m.L):
        ky = m.attn[layer][: 3 * m.D * m.D].reshape(3 * m.D, m.D)[m.D + 1: 2 * m.D: 2]   # the second key row of each head
        if (abs(ky) > 1e20).any():
            ky[abs(ky) == 1.0] *= 0.5
            break
    m.save(str(tmp_path / "m.bin"))
    with pytest.raises(fuse.Unsupported):
        fuse.generate(str(tmp_path / "m.bin"), "x")


def test_far_store_is_undone_with_its_turn(tmp_path):
    """Watchdog restore covers RAM writes outside the direct table too."""
    exe = tmp_path / "t"
    src = tmp_path / "t.cpp"
    src.write_text("""#include <algorithm>
#include <cstdio>
#include "fused.h"
int main() {
    Fused f(64); const i64 A[] = {100, 1LL << 33, -5};
    for (i64 a : A) f.put1<TMK_MEM>(a, 7, 3);
    f.arm(3);
    for (i64 a : A) { f.put1<TMK_MEM>(a, 9, 4); f.put1<TMK_MEM>(a + 1, 9, 5); f.put1<TMK_MEM>(a, 8, 6); }
    f.sum[0] = 5; f.restore();
    int bad = f.sum[0] != 0;
    for (i64 a : A) bad += f.hit<TMK_MEM, 0>(a) != 7 || f.load(TMK_MEM, a).at != 3 || f.load(TMK_MEM, a + 1).at != 0;
    // nearest key, latest of two equally near, across the direct table and the far map
    f.put1<TMK_MEM>(104, 1, 10); bad += f.nearest(TMK_MEM, 102).at != 10 || f.nearest(TMK_MEM, 101).at != 3 || f.nearest(TMK_MEM, -100).at != 3;
    bad += f.nearest(TMK_MEM, 1LL << 40).at != 3 || f.nearest(TMK_MEM, 100).v[0] != 7;
    printf("%d\\n", bad); return bad;
}
""")
    subprocess.run(["g++", "-O1", "-std=c++17", "-fsanitize=address,undefined", "-I" + os.path.join(ROOT, "engine"), "-I" + BUILD, "-o", str(exe), str(src)], check=True)
    p = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
    assert p.returncode == 0, p.stdout + p.stderr


def test_live_splice_rollback_and_restore_on_the_circuit(tmp_path):
    """A live splice rebuilds the ROM table in place; rollback and watchdog restore bring the old behaviour back; the whole
    session equals the reference interpreter."""
    from tmk.kernel import reference_trace_swaps

    old = S.read_program(KERNEL_TXT)
    with open(os.path.join(BUILD, "microkernel.ksyms.json")) as f:
        new = S.ext_tool_program(old, json.load(f), "hello", "hi from a splice\n")
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    rec = S.write_record(str(tmp_path / "r.splice"), lay, S.splice_rows(old, new), old, new)
    with LiveShell(checkpoint="") as sh:
        sh.run("echo a > /tmp/a")
        assert sh.splice(rec)["ok"]
        assert "hi from a splice" in sh.run("hello")["stdout"]
        sh.set_limit(10_000_000, 0)
        sh.run("rm /tmp/a")
        assert sh.restore()["ok"]
        sh.set_limit(0, 0)
        assert sh.run("cat /tmp/a")["stdout"].endswith("\na\n\x1e")
        assert sh.rollback()["ok"]
        assert "command not found" in sh.run("hello")["stdout"]
        got = sh.close()["tokens"]
    _, ref, _ = reference_trace_swaps(S.to_ref(old), ["echo a > /tmp/a"],
                                      [(S.to_ref(new), ["hello", "cat /tmp/a"]), (S.to_ref(old), ["hello"])])
    assert got == ref


@pytest.mark.parametrize("prompt", ["00 commit(+0,sts=0,bt=0)", "start 00 start commit(+0,sts=0,bt=0)", "start 00 halt commit(+0,sts=0,bt=0)"])
def test_odd_prompts_run_on_the_generic_engine(tmp_path, prompt):
    """The circuit is specialised for `start` first and only first; anything else must not reach it."""
    model = str(tmp_path / "m.bin")
    write_model(random_program(2), model)
    assert run(tmp_path, model, "--max-gen", "3000", prompt=prompt)[0] == run(tmp_path, model, "--max-gen", "3000", "--no-fastpath", prompt=prompt)[0]


def test_resume_equals_boot(tmp_path):
    """A session resumed from its boot checkpoint: same tokens even for a stack underflow (reads the first token's state), and a
    clean stop, not a heap overrun, when the stored context is longer than --max-gen allows."""
    code = [("input_base", INPUT_BASE)]   # the kernel's own: the base constants of its ROM stay in the model (write_model) + [("i32.const", i) for i in range(80)] + [("drop", 0)] * 80
    code += [("i32.const", 4096), ("i32.const", 0), ("i32.const", 5), ("output", 0), ("i32.store8", 0)]
    code += [("i32.const", 5), ("i32.add", 0), ("output", 0), ("halt", 0)]
    prog = [{"opcode": op, "bytes": [(v >> (8 * j)) & 255 for j in range(4)]} for op, v in code]
    model, txt, tok = str(tmp_path / "m.bin"), str(tmp_path / "p.txt"), str(tmp_path / "in.tok")
    write_model(prog, model)
    S.write_program(prog, txt)
    with open(tok, "w") as f:
        f.write("start 00 commit(+0,sts=0,bt=0)")

    def live(*args):
        out = str(tmp_path / "t.trace")
        p = subprocess.run([ENGINE, model, *args, "--program", txt, "--interactive", tok, out], input=b"a\n", capture_output=True, timeout=60, check=False)
        assert p.returncode >= 0, p.stderr
        with open(out) as f:
            return f.read().split()

    ck = ("--boot-checkpoint", str(tmp_path / "ck"))
    booted = live(*ck)
    assert os.path.exists(tmp_path / "ck") and booted[-1] == "halt"
    assert live(*ck) == booted == live("--no-fused", *ck) == live("--no-fastpath")
    live("--max-gen", "10", *ck)


def test_bad_records_and_pokes_do_not_kill_the_session(tmp_path):
    old = S.read_program(KERNEL_TXT)
    with open(os.path.join(BUILD, "microkernel.ksyms.json")) as f:
        new = S.ext_tool_program(old, json.load(f), "hello", "hi\n")
    lay = S.discover(S.TMK1(KERNEL_BIN), ALLOC)
    edits = S.splice_rows(old, new)
    row = next(iter(edits.values())) * 0
    row[0] = 1
    far = S.write_record(str(tmp_path / "far.splice"), lay, {**edits, 999999998: row, 999999999: -row}, old, new)
    with LiveShell(checkpoint="") as sh:
        r = sh.splice(far)                                              # would need a ROM table of 10^9 rows
        assert not r["ok"] and "compiled circuit" in str(r)
        for path in (str(tmp_path), "/dev/zero", str(tmp_path / "missing")):
            assert not sh._meta("poke " + path)["ok"]
        assert not sh._meta("peek 9223372036854775807 4")["ok"]
        assert "command not found" in sh.run("hello")["stdout"]


def test_rom_neurons_the_engine_would_ignore_are_refused(tmp_path):
    """Split one ROM knot in two half-integer neurons: same function, but knot_of() in the engine takes neither of them."""
    m = S.TMK1(KERNEL_BIN)
    lay = S.discover(m, ALLOC)
    ns = m.neurons(lay.layer)
    j = next(i for i, (g, v, o) in enumerate(ns) if S.is_knot(g, v, lay.one) and (o % 2 == 1).any())
    g, v, o = ns[j]
    m.set_layers([ns[:j] + [(g, v, o / 2), (g, v, o / 2)] + ns[j + 1:] if x == lay.layer else m.neurons(x) for x in range(m.L)])
    m.save(str(tmp_path / "m.bin"))
    with pytest.raises(fuse.Unsupported, match="integer knot"):
        fuse.generate(str(tmp_path / "m.bin"), "x")
