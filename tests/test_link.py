"""tmk/link.py: the peephole that fuses `local.addi`, the block that keeps every opcode in the base ROM, and the layout map of
bench/wasmmap.py. No engine."""
import itertools
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bench"))
from tmk import splice
from tmk.kernel import KERNEL_TXT, KERNEL_WASM, ksyms_path
from tmk.link import DEAD_OPS, MASK32, fuse_local_addi, landing

built = pytest.mark.skipif(not os.path.exists(KERNEL_TXT), reason="run ./build.sh first")


def addi(local, k):
    return ("local.addi", k & 0xFFFFFF | local << 24)


def rel(target, at):
    """The immediate of a jump at `at` that leads to `target`."""
    return (target - at - 1) & MASK32


def group(local=2, k=7, op="i32.add"):
    return [("local.get", local), ("i32.const", k & MASK32), (op, 0), ("local.set", local)]


def test_each_form_of_the_group_fuses():
    assert fuse_local_addi(group())[0] == [addi(2, 7)]
    assert fuse_local_addi([("i32.const", 7), ("local.get", 2), ("i32.add", 0), ("local.set", 2)])[0] == [addi(2, 7)]
    assert fuse_local_addi(group(k=7, op="i32.sub"))[0] == [addi(2, -7)]
    assert fuse_local_addi(group(k=-5))[0] == [addi(2, -5)]


def test_what_is_not_an_addition_to_the_same_local_stays():
    for prog in (
        [("i32.const", 7), ("local.get", 2), ("i32.sub", 0), ("local.set", 2)],      # 7 - local
        [("local.get", 2), ("i32.const", 7), ("i32.add", 0), ("local.set", 3)],      # another target
        [("local.get", 2), ("i32.const", 7), ("i32.mul", 0), ("local.set", 2)],
        [("local.get", 2), ("local.get", 3), ("i32.add", 0), ("local.set", 2)],
        [("local.get", 2), ("i32.const", 7), ("i32.add", 0), ("local.tee", 2)],
        group(local=64),                                                             # a frame holds 64 locals
    ):
        assert fuse_local_addi(prog)[0] == prog


def test_the_constant_must_fit_24_signed_bits():
    for k, fits in ((0x7FFFFF, True), (0x800000, False), (-0x800000, True), (-0x800001, False), (0xFFFFFFFF, True), (0x80000000, False)):
        assert (fuse_local_addi(group(k=k))[0] == [addi(2, k)]) is fits, hex(k)
    assert fuse_local_addi(group(k=0x80000000, op="i32.sub"))[0] != [addi(2, 0)]   # -INT_MIN does not fit either
    assert fuse_local_addi(group(k=0x800000, op="i32.sub"))[0] == [addi(2, -0x800000)]


def test_a_jump_into_a_group_keeps_it_whole():
    for inside in (2, 3, 4):
        prog = [("br_if", rel(inside, 0))] + group()
        assert fuse_local_addi(prog)[0] == prog
    assert fuse_local_addi([("br_if", rel(1, 0))] + group())[0] == [("br_if", rel(1, 0)), addi(2, 7)]   # to its first instruction: fine


def test_pinned_entry_points_keep_a_group_whole():
    prog = group()
    for pin in (1, 2, 3):
        assert fuse_local_addi(prog, pinned={pin})[0] == prog
    assert fuse_local_addi(prog, pinned={0, 4})[0] == [addi(2, 7)]


def test_jumps_calls_and_returns_follow_the_new_positions():
    # 0 call f | 1 br_if end | 2..5 group | 6 br 1 | 7 (end) halt | f: 8 local.set 0 | 9..12 group | 13 return (d = 5) | 14 halt
    prog = [("call", rel(8, 0)), ("br_if", rel(7, 1)), *group(), ("br", rel(1, 6)), ("halt", 0),
            ("local.set", 0), *group(), ("return", ~5 & MASK32), ("halt", 0)]
    new, where = fuse_local_addi(prog)
    assert new == [("call", rel(5, 0)), ("br_if", rel(4, 1)), addi(2, 7), ("br", rel(1, 3)), ("halt", 0),
                   ("local.set", 0), addi(2, 7), ("return", ~2 & MASK32), ("halt", 0)]
    assert where == [0, 1, 2, 2, 2, 2, 3, 4, 5, 6, 6, 6, 6, 7, 8, 9]


def test_a_jump_out_of_the_program_is_refused():
    with pytest.raises(ValueError, match="outside"):
        fuse_local_addi([("br", rel(40, 0)), ("halt", 0)])


def test_a_jump_to_the_end_is_kept():
    prog = [("br", rel(5, 0)), *group()]
    assert fuse_local_addi(prog)[0] == [("br", rel(2, 0)), addi(2, 7)]


def test_the_fusion_does_not_change_what_runs():
    """A small interpreter for the ops involved: the same stores and outputs before and after, for values around every byte and the sign."""
    def run(prog, a):
        loc, stack, out, pc = {2: a}, [], [], 0
        while pc < len(prog):
            op, imm = prog[pc]
            pc += 1
            if op == "local.get":
                stack.append(loc[imm])
            elif op == "i32.const":
                stack.append(imm)
            elif op in ("i32.add", "i32.sub"):
                y, x = stack.pop(), stack.pop()
                stack.append((x + y if op == "i32.add" else x - y) & MASK32)
            elif op == "local.set":
                loc[imm] = stack.pop()
            elif op == "local.addi":
                loc[imm >> 24] = (loc[imm >> 24] + (imm & 0xFFFFFF) - ((imm & 0x800000) << 1)) & MASK32
            elif op == "br_if":
                if loc[2] & 1:
                    pc += _signed(imm)
            elif op == "output":
                out.append(loc[2])
        return out

    prog = [*group(k=-1), ("br_if", rel(9, 4)), *group(k=0x7FFFFF, op="i32.sub"), ("i32.const", 9), ("output", 0), ("local.get", 2), ("output", 0)]
    new, _ = fuse_local_addi(prog)
    assert len(new) < len(prog)
    for a in (0, 1, 0xFF, 0xFFFF, 0xFFFFFF, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0x00FFFFFF, 0x7FFFFE):
        assert run(new, a) == run(prog, a)


def _signed(v):
    return v - (1 << 32) if v >> 31 else v


# ---------------------------------------------------------------- the built kernel
@built
def test_the_base_rom_holds_every_opcode_of_the_machine():
    """tmk/fuse.py makes a fast case for each opcode it finds in the base ROM: one that is missing runs slow, in a splice or a tool."""
    from transformer_vm.wasm.interpreter import OPCODES

    ops = {i["opcode"] for i in splice.read_program(KERNEL_TXT)}
    assert set(OPCODES) - ops == {"global.get", "global.set"}   # the lowering removes the globals
    assert {op for op, _ in DEAD_OPS} >= {"tool.store8", "tool.store", "local.addi", "i32.load16_s"}


@built
def test_the_block_that_never_runs_is_unreachable():
    prog = splice.read_program(KERNEL_TXT)
    with open(ksyms_path()) as f:
        k = json.load(f)
    dead = k["ext_dispatch"] - len(DEAD_OPS)
    assert [(i["opcode"]) for i in prog[dead:dead + len(DEAD_OPS)]] == [op for op, _ in DEAD_OPS]
    assert prog[dead - 1]["opcode"] == "return" and prog[dead + len(DEAD_OPS) - 1]["opcode"] == "halt"
    targets = {landing(i, x["opcode"], int.from_bytes(bytes(x["bytes"]), "little")) for i, x in enumerate(prog)}
    assert not targets & set(range(dead, k["ext_dispatch"]))


@built
def test_the_kernel_fuses_and_the_tail_keeps_its_shape():
    prog = splice.read_program(KERNEL_TXT)
    with open(ksyms_path()) as f:
        k = json.load(f)
    n = len(prog)
    assert (k["ext_dispatch"], k["stub"], k["guard"]) == (n - 4, n - 3, n - 1)
    assert prog[k["stub"]] == {"opcode": "i32.const", "bytes": [255, 255, 255, 255]}
    assert sum(i["opcode"] == "local.addi" for i in prog) > 400
    assert all(i["bytes"][3] < 64 for i in prog if i["opcode"] == "local.addi")
    for name, f in k["funcs"].items():   # every function starts where ksyms says: its first instruction is a pop of a parameter or its body
        assert 0 <= f["pc"] < n, name


@built
def test_the_map_of_the_layout_agrees_with_ksyms():
    """bench/wasmmap.py lays the lowered program out from the wasm, moves it with the peephole's map, and raises when ksyms disagrees."""
    if not os.path.exists(KERNEL_WASM):
        pytest.skip("no wasm")
    import wasmmap

    functions = wasmmap.kernel_functions()
    assert functions[0].start == 0 and functions[-1].end == json.loads(Path(ksyms_path()).read_text())["ext_dispatch"] - len(DEAD_OPS)
    assert all(a.end == b.start for a, b in itertools.pairwise(functions))
