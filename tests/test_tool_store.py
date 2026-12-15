"""tool.store8 / tool.store write each byte only when its address is in tool RAM (0x20000 to 0x3ffff): a security boundary, so every
edge is tested on the compiled circuit, on the dense path and against the reference interpreter, and an independent model of
the memory says what must be there. local.addi (local += signed 24-bit constant) is tested the same way."""
import os
import random
import sys
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from test_fused import INPUT_BASE, first_diff, run, write_model

from tmk import splice as S
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE

LO, HI = 0x20000, 0x40000   # tool RAM: [LO, HI)
SCRATCH = 4096
needs_build = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
LOADS = ["i32.load", "i32.load8_u", "i32.load8_s", "i32.load16_u"]


class Prog:
    """A program under construction, and what its memory must hold: every byte a store writes, by an independent model."""

    def __init__(self):
        self.code = [("input_base", INPUT_BASE)]   # the kernel's own: the base constants of its ROM stay in the model (write_model)
        self.mem = defaultdict(int)
        self.out = []
        self.touched = set()

    def write(self, address, value, size, only_tool_ram):
        for j in range(size):
            if not only_tool_ram or LO <= address + j < HI:
                self.mem[address + j] = value >> 8 * j & 255

    def store(self, op, address, value, imm=0):
        """`op` with the address and value on the stack, under a 0x77 that the output after it must find again: the stack delta."""
        self.code += [("i32.const", 0x77), ("i32.const", address), ("i32.const", value), (op, imm), ("output", 0)]
        self.out.append(0x77)
        size = {"store8": 1, "store16": 2, "store": 4}[op.split(".")[-1]]
        self.write(address + imm, value, size, op.startswith("tool."))
        self.touched.update(x for x in (address + imm + j for j in range(size)) if x < 2**32)   # a read past 2^32 wraps to the low end

    def read(self, address):
        self.code += [("i32.const", address), ("i32.load8_u", 0), ("output", 0)]
        self.out.append(self.mem[address])

    def done(self):
        return self.code + [("halt", 0)]


def edge_program(random_stores=400, seed=5):
    """Stores at and around both bounds, far addresses, immediates that cross a bound or 2^32, raw and tool stores, neighbours read back."""
    r, p = random.Random(seed), Prog()
    addresses = [0, 1, 4, 0x1FFFC, 0x1FFFD, 0x1FFFE, 0x1FFFF, 0x20000, 0x20001, 0x2FFFE, 0x30000, 0x3FFF0, 0x3FFFC, 0x3FFFD, 0x3FFFE, 0x3FFFF,
                 0x40000, 0x40001, 0x40003, 0x120000, 0x80020000, 0x8003FFFC, 0xFFFFFFFF, 0xFFFFFFFD, 0x01020000, 0x02000000, 0xFFFE0000]
    cases = [(a, 0, op) for a in addresses for op in ("tool.store8", "tool.store")]
    for a, imm in ((0x1FFF0, 0x10), (0x1FFF0, 0xD), (0x3FFF0, 0xC), (0x3FFF0, 0xE), (0x3FFF0, 0x10), (0xFFFFFFFF, 1), (0xFFFF0000, 0xFFFF), (0, 0xFFFF),
                   (0x20000, 0xFFFF), (0x10001, 0xFFFF), (0x30001, 0xFFFF), (0xFFFFFFF0, 0x2010)):
        cases += [(a, imm, op) for op in ("tool.store8", "tool.store")]
    for k, (a, imm, op) in enumerate(cases):
        end = a + imm
        near = [x for x in range(end - 2, end + 6) if 0 <= x < 0x400000]
        for x in near:
            p.store("i32.store8", x, (0xA0 + x + k) & 255)   # known bytes around the target
        p.store(op, a, (0x81C2E344 + k * 0x01010101) & 0xFFFFFFFF, imm)
        for x in near:
            p.read(x)
        if not near:   # far away: nothing near it may have changed, nor where it would land if the address wrapped or were masked
            for x in (end, end + 1, end + 3):
                if x < 2**32:
                    p.read(x)
            for x in (end & 0x3FFFF, end & 0xFFFFFF):
                p.read(x)
    for x in sorted(p.touched):
        p.read(x)
    for x in (0x1FFFD, 0x1FFFE, 0x1FFFF, 0x3FFFD, 0x3FFFE, 0x3FFFF):   # a write that was switched off must not show in a word load either
        p.code += [("i32.const", x), ("i32.load", 0), ("local.set", 0), ("i32.const", SCRATCH), ("local.get", 0), ("i32.store", 0)]
        value = sum(p.mem[x + j] << 8 * j for j in range(4))
        p.write(SCRATCH, value, 4, False)
        for j in range(4):
            p.read(SCRATCH + j)
    for _ in range(random_stores):   # raw and tool stores on both sides of the two bounds
        a = r.choice([LO, HI, 0x30000]) + r.randrange(-7, 8)
        op = r.choice(["tool.store8", "tool.store", "tool.store", "i32.store", "i32.store8", "i32.store16"])
        if r.random() < .1:
            a, op = r.randrange(2**32), r.choice(["tool.store8", "tool.store"])
        p.store(op, a, r.randrange(2**32), r.choice([0, 0, 0, 1, 3, 7]))
        b = r.choice([LO, HI, 0x30000]) + r.randrange(-8, 10)
        p.code += [("i32.const", b), (r.choice(LOADS), 0), ("local.set", 1)]
        low = p.mem[b]
        if r.random() < .3:   # a local.addi on the loaded value, its low byte seen
            c = r.randrange(1 << 24)
            p.code += [("local.addi", 1 << 24 | c)]
            low = (low + c) & 255
        p.code += [("local.get", 1), ("output", 0)]
        p.out.append(low)
    return p.done(), p.out


def signed24(c):
    return (c & 0xFFFFFF) - ((c & 0x800000) << 1)


def addi_program():
    """local.addi on every kind of value and constant, in three locals, one in the last slot of a frame; the neighbours must stay."""
    p = Prog()
    values = [0, 1, 0xFF, 0xFFFF, 0xFFFFFF, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFE, 0xFFFFFFFF, 0x12345678]
    constants = [0, 1, -1, 255, 256, -256, 0x7FFFFF, -0x800000, 0x123456, -0x123457, 0x65535]
    for local in (0, 5, 63):
        neighbours = [n for n in (local - 1, local + 1) if 0 <= n < 64]
        for n in neighbours:
            p.code += [("i32.const", 0xA5), ("local.set", n)]
        for v in values:
            p.code += [("i32.const", v), ("local.set", local)]
            for c in constants:
                p.code += [("local.addi", c & 0xFFFFFF | local << 24), ("i32.const", SCRATCH), ("local.get", local), ("i32.store", 0)]
                v = (v + c) & 0xFFFFFFFF
                p.write(SCRATCH, v, 4, False)
                for j in range(4):
                    p.read(SCRATCH + j)
                for n in neighbours:
                    p.code += [("local.get", n), ("output", 0)]
                    p.out.append(0xA5)
    return p.done(), p.out


def frames_program():
    """A local.addi in a called function changes that frame's local only; the caller's, with the same index, is as it was."""
    code, expected = [("input_base", INPUT_BASE)], []
    for local in (3, 63):
        body = [("i32.const", 1000), ("local.set", local), ("local.addi", local << 24 | 5), ("local.get", local), ("output", 0),
                ("local.addi", local << 24 | (-2000 & 0xFFFFFF)), ("local.get", local), ("output", 0)]
        body += [("return", ~len(body) & 0xFFFFFFFF)]   # a return's immediate is ~(its distance from the first instruction of its function)
        caller = [("i32.const", 7), ("local.set", local), ("call", 3), ("local.get", local), ("output", 0), ("br", len(body))]
        code += caller + body
        expected += [1005 & 255, (1005 - 2000) & 255, 7]
    return code + [("halt", 0)], expected


def as_dicts(code):
    return [{"opcode": op, "bytes": [(v >> 8 * j) & 255 for j in range(4)]} for op, v in code]


def reference_of(prog, monkeypatch):
    from transformer_vm.wasm import reference

    monkeypatch.setattr(reference, "bytearray", lambda n: defaultdict(int), raising=False)   # a 4 GB address space
    count, _, text, trace = reference.run(prog, "", max_tokens=2_000_000, trace=True)[:4]
    assert count < 2_000_000
    return text, ["start"] + trace


def check(tmp_path, monkeypatch, code, expected, modes=("", "--no-fused")):
    """The engine, in each mode, equals the reference token for token; the reference's output is what the model of the memory says."""
    from transformer_vm.wasm.interpreter import OPCODES

    # behind the halt, never run: a program that lacks a kind of instruction (no load, no store) has a ROM column without knots, and
    # the engine then takes no circuit for it
    dicts = as_dicts(code + [(op, 0x01020304) for op in OPCODES if not op.startswith("global.")])
    write_model(dicts, str(tmp_path / "m.bin"))
    text, ref = reference_of(S.to_ref(dicts), monkeypatch)
    assert [ord(c) & 255 for c in text] == expected
    for mode in modes:
        got, circuit = run(tmp_path, str(tmp_path / "m.bin"), "--max-gen", "2000000", *([mode] if mode else []))
        assert (circuit == "none") == (mode != ""), (mode, circuit)
        assert got == ref, (mode, first_diff(got, ref))
    return ref


# ---------------------------------------------------------------- the guards that need no engine
def test_the_tool_stores_are_in_no_list_of_writes_that_skip_the_check():
    """An opcode in fetched_is_write is exempt from the range check of the memory write: the tool stores there would store anywhere."""
    from transformer_vm.wasm import interpreter

    assert interpreter.WRITE_OPS == S.WRITE_OPS
    for ops in (interpreter.WRITE_OPS, S.WRITE_OPS):
        assert not ops & {"tool.store8", "tool.store"}
        assert {"i32.store", "i32.store8", "i32.store16", "input_base"} <= ops   # these are the unchecked ones
    for op in ("tool.store8", "tool.store"):
        assert S.col_values({"opcode": op, "bytes": [0, 0, 0, 0]}, 0)[0][4] == 0   # the ROM column fetched_is_write
        assert S.col_values({"opcode": "i32.store", "bytes": [0, 0, 0, 0]}, 0)[0][4] == 1
    assert interpreter.TOOL_RAM == (LO, HI)


def test_the_generic_embedding_refuses_the_new_opcodes_and_marks_the_same_writes():
    """The model without a program (program=None) has no sign extension for local.addi and no range check: it does not know the three
    operations. Its token embedding marks the writes by the same list as the specialised machine (input_base included)."""
    import inspect

    from transformer_vm.wasm import interpreter

    tokens, _ = interpreter.build()
    assert not {"local.addi", "tool.store8", "tool.store"} & set(tokens) and {"local.set", "i32.store", "input_base"} <= set(tokens)
    assert "if op in WRITE_OPS else 0" in inspect.getsource(interpreter.build)


def test_the_range_the_machine_checks_is_the_range_the_kernel_gives_tools():
    """TOOL_RAM of the interpreter (and of this test) is the kernel's tool RAM: an address the kernel hands out must be one the stores accept."""
    import json

    from transformer_vm.wasm import interpreter

    from tmk.kernel import ksyms_path

    lo, size = json.loads(Path(ksyms_path()).read_text())["tool_ram"]
    assert interpreter.TOOL_RAM == (lo, lo + size) == (LO, HI)


def test_the_new_opcodes_are_known_to_the_splice_checks():
    from transformer_vm.wasm.interpreter import OPCODES, STACK_DELTA

    assert {"tool.store8", "tool.store", "local.addi"} <= set(OPCODES)
    assert STACK_DELTA["tool.store8"] == STACK_DELTA["tool.store"] == STACK_DELTA["i32.store"] == -2
    assert S.col_values({"opcode": "tool.store", "bytes": [9, 0, 0, 0]}, 0)[1] == 9   # an immediate like i32.store's


# ---------------------------------------------------------------- the compiled circuit and the dense path
@needs_build
def test_tool_stores_write_only_inside_tool_ram(tmp_path, monkeypatch):
    code, expected = edge_program()
    ref = check(tmp_path, monkeypatch, code, expected)
    assert len(ref) > 20_000


@needs_build
def test_local_addi_wraps_and_leaves_its_neighbours(tmp_path, monkeypatch):
    code, expected = addi_program()
    check(tmp_path, monkeypatch, code, expected)


@needs_build
def test_local_addi_changes_its_own_frame_only(tmp_path, monkeypatch):
    code, expected = frames_program()
    check(tmp_path, monkeypatch, code, expected, modes=("", "--no-fused", "--no-fastpath"))


@needs_build
def test_dense_path_drops_a_write_outside(tmp_path, monkeypatch):
    """--no-fastpath, the dense engine, as far as it can be an oracle: stores around both bounds at addresses it computes exactly. Its
float64 runs out at far addresses and in the random mix, which is so on the machine without the new opcodes too (ROADMAP)."""
    p = Prog()
    for k, (a, imm) in enumerate([(0, 0), (1, 0), (0x1FFF0, 3), (0x1000, 4), (0x1FFF0, 0), (0x8000, 1), (0x1FFFE, 0), (0x20000, 0), (0x3FFFE, 0)]):
        near = range(max(0, a + imm - 2), a + imm + 6)
        for x in near:
            p.store("i32.store8", x, (0xA0 + x + k) & 255)
        for op in ("tool.store8", "tool.store"):
            p.store(op, a, 0x81C2E344 + k, imm)
        for x in near:
            p.read(x)
    code = p.done()
    ref = check(tmp_path, monkeypatch, code, p.out, modes=("", "--no-fused", "--no-fastpath"))
    assert len(ref) > 1000
