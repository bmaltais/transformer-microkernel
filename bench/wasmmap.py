"""Where each function of the kernel sits in the lowered program, by its name in the wasm, and which stretches of it the lowering made
out of one source operation (a divide by a constant, a mask, a shift). Developer tooling for scripts/hotspots.py and the tests.

The kernel's wasm names its functions (the name section), but the program the engine runs has only positions: ksyms lists the exported
ones. The positions of the rest are worked out the way tmk/link.py lays the program out (the peephole that fuses `local.addi` included: the
positions are first those of the lowered program, then moved with the same `where` map), and checked against ksyms."""
import json
import os
import sys
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vendor", "transformer-vm"))

from transformer_vm.compilation import decoder as D
from transformer_vm.compilation.compile_wasm import _func_global_temp, compile_function
from transformer_vm.compilation.decoder import decode
from transformer_vm.compilation.lower import lower_hard_ops

from tmk.kernel import KERNEL_WASM, ksyms_path
from tmk.link import DEAD_OPS, entry_points, fuse_local_addi, link_program


def wasm_names(raw):
    """{function index (imports first): name} from the name section of a wasm file."""
    def leb(b, i):
        result = shift = 0
        while True:
            x = b[i]
            i += 1
            result |= (x & 0x7F) << shift
            shift += 7
            if x < 0x80:
                return result, i

    out, i = {}, 8
    while i < len(raw):
        section = raw[i]
        size, i = leb(raw, i + 1)
        end = i + size
        if section == 0:
            name_len, j = leb(raw, i)
            if raw[j:j + name_len] == b"name":
                j += name_len
                while j < end:
                    sub = raw[j]
                    sub_size, j = leb(raw, j + 1)
                    if sub == 1:   # the function names
                        count, k = leb(raw, j)
                        for _ in range(count):
                            index, k = leb(raw, k)
                            length, k = leb(raw, k)
                            out[index] = raw[k:k + length].decode()
                            k += length
                    j += sub_size
        i = end
    return out


@dataclass
class Expansion:
    """One source operation that the lowering replaced: what it was, and the pcs of what it became."""
    what: str
    first: int
    last: int


@dataclass
class Function:
    name: str
    start: int   # first pc, the pops of the parameters included
    end: int     # one past the last
    expansions: list = field(default_factory=list)


def entries(instr, depth):
    """How many program entries one wasm instruction becomes (tmk compile_function), and the new nesting depth."""
    op = instr.opcode
    if op in (D.OP_BLOCK, D.OP_LOOP):
        return 0, depth + 1
    if op == D.OP_IF:
        return 2, depth + 1
    if op == D.OP_END:
        return (1, depth) if depth == 0 else (0, depth - 1)
    if op == D.OP_NOP:
        return 0, depth
    if op == D.OP_ELSE:
        return 1, depth
    return {D.OP_GLOBAL_GET: 2, D.OP_GLOBAL_SET: 4}.get(op, 1), depth


def body_entries(instructions):
    total = depth = 0
    for instr in instructions:
        n, depth = entries(instr, depth)
        total += n
    return total


def describe(instr, before):
    """'i32.rem_u 10': a lowered operation with the constant that came before it."""
    name = D.WASM_OP_NAMES.get(instr.opcode, hex(instr.opcode))
    if before is not None and before.opcode == D.OP_I32_CONST:
        value = before.immediates[0] & 0xFFFFFFFF
        return f"{name} {value - (1 << 32) if value >= 1 << 31 else value}"
    return name


def expansions_of(original, lowered, first_pc):
    """The stretches of `lowered` that are not instructions of `original` (lower_hard_ops keeps the others as the very same objects), as
    Expansions, given the pc of the first entry of the lowered body."""
    index = {id(x): i for i, x in enumerate(original)}
    out, pc, depth, i, j = [], first_pc, 0, 0, 0
    while j < len(lowered):
        if id(lowered[j]) in index:
            i = index[id(lowered[j])] + 1
            n, depth = entries(lowered[j], depth)
            pc, j = pc + n, j + 1
            continue
        run_pc = pc
        while j < len(lowered) and id(lowered[j]) not in index:
            n, depth = entries(lowered[j], depth)
            pc, j = pc + n, j + 1
        following = index[id(lowered[j])] if j < len(lowered) else len(original)
        gone = original[i:following]   # the const and the operation, or the operation alone
        if gone and pc > run_pc:
            out.append(Expansion(describe(gone[-1], gone[-2] if len(gone) > 1 else None), run_pc, pc - 1))
        i = following
    return out


def kernel_functions(wasm_path=KERNEL_WASM):
    """[Function] of the kernel program, in pc order, each with its Expansions. Raises if the layout disagrees with ksyms."""
    with open(wasm_path, "rb") as f:
        raw = f.read()
    with open(ksyms_path()) as f:
        ksyms = json.load(f)
    linked, _, plain = link_program(wasm_path)   # the layout before the peephole; `where` moves a position to the program that runs
    _, where = fuse_local_addi([(op, int.from_bytes(bytes(b), "little")) for op, b in linked], pinned=entry_points(plain))
    mod, names = decode(raw), wasm_names(raw)
    nimp = sum(1 for imp in mod.imports if imp.kind == 0)
    exports = {e.name: e.index - nimp for e in mod.exports if e.kind == 0}
    main, ext = exports["compute"], exports["ext_dispatch"]
    n_params = [len(mod.types[mod.func_type_indices[fi]].params) for fi in range(len(mod.functions))]
    lowered = [lower_hard_ops(func, n_params[fi]) for fi, func in enumerate(mod.functions)]
    body_len = [len(compile_function(low, mod, local_func_idx=fi, is_main=fi == main,
                                     global_temp_local=_func_global_temp(low, mod, fi))) for fi, low in enumerate(lowered)]

    # lay out like build_program (main first, then the rest in index order), from the end: ext_dispatch is cut out and goes to the tail,
    # behind the block that never runs
    cut = n_params[ext] + body_len[ext]
    end = plain["ext_dispatch"] - len(DEAD_OPS) + cut
    spans = {}
    for fi in reversed(range(len(mod.functions))):
        if fi != main:
            spans[fi] = (end - n_params[fi] - body_len[fi], end)
            end = spans[fi][0]
    spans[main] = (0, end)
    functions = []
    for fi, low in enumerate(lowered):
        start, stop = spans[fi]
        if fi == ext:
            continue
        shift = cut if start >= spans[ext][1] else 0
        start, stop = start - shift, stop - shift
        if body_entries(low.instructions) != body_len[fi]:
            raise RuntimeError(f"{names.get(fi + nimp, fi)}: {body_entries(low.instructions)} entries counted, compile_function made {body_len[fi]}")
        fn = Function(names.get(fi + nimp, f"function {fi}"), where[start], where[stop])
        if low is not mod.functions[fi]:
            fn.expansions = [Expansion(x.what, where[x.first], where[x.last])
                             for x in expansions_of(mod.functions[fi].instructions, low.instructions, stop - body_len[fi])]
        functions.append(fn)
    for name, info in ksyms["funcs"].items():
        mine = next((f for f in functions if f.name == name), None)
        if name != "ext_dispatch" and (mine is None or mine.start != info["pc"]):
            raise RuntimeError(f"the layout of {name} is at {mine and mine.start}, ksyms says {info['pc']}: tmk/link.py changed?")
    return sorted(functions, key=lambda f: f.start)
