"""Post-link pass (docs/phase3-spec.md 2.3 / 2.5): relocate ext_dispatch to the program tail and
append the never-executed guard halt.

Resulting tail (F0 = entry of ext_dispatch):
    F0    local.set 0            ; param c (command name)
    F0+1  i32.const ffffffff     ; "not found"  <- the one instruction a splice mutates into "br <region>"
    F0+2  return ~2
    F0+3  halt                   ; guard: nothing branches to it, nothing falls into it

Every splice appends a region right after the current guard and keeps the same tail shape
(stub = len(prog) - 3, guard = len(prog) - 1), so executed cursors never reach the new knots.

Two things are added to the program the wasm lowers to:
  * DEAD_OPS, a block that never runs, in front of F0: the base ROM must hold every opcode of the machine, or tmk/fuse.py makes no fast
    case for it and a later splice that uses it would fall back to the generic path;
  * the peephole fuse_local_addi: `local[a] += constant` is one instruction instead of four.
"""

from __future__ import annotations

import json

MASK32 = 0xFFFFFFFF


def _imm(b):
    return b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24)


def _bytes(v):
    v &= MASK32
    return [(v >> (8 * i)) & 0xFF for i in range(4)]


def _signed(v):
    return v - (1 << 32) if v >= (1 << 31) else v


# Never executed: nothing jumps here, the function before it ends in `return`, and it ends in `halt`. It exists because the ROM of the base
# program must hold every opcode of the machine (but global.get and global.set, which the lowering removes): tmk/fuse.py makes a fast
# case for each opcode it finds there. These are the ones the kernel does not use: the tool stores, and i32.load16_s. local.addi is
# fused in from the kernel's own code, and listed too, so that it stays when the kernel has no such group.
DEAD_OPS = [("i32.const", 0), ("i32.const", 0), ("tool.store8", 0), ("i32.const", 0), ("i32.const", 0), ("tool.store", 0),
            ("i32.const", 0), ("i32.load16_s", 0), ("drop", 0), ("local.addi", 0), ("halt", 0)]
MAX_LOCALS = 64   # a frame holds 256 bytes of locals (LOCAL_STRIDE in the interpreter)
JUMPS = ("br", "br_if", "call")


def landing(i, op, imm):
    """The position a jump at i leads to, or None. A return has no target, but its immediate is ~(its distance from the first
    instruction of its function), so it names that first instruction: a function start is as fixed as a jump target."""
    if op in JUMPS:
        return i + 1 + _signed(imm & MASK32)
    if op == "return":
        return i - (~imm & MASK32)
    return None


def _addi_group(group):
    """(local, constant) when the four instructions add a constant to a local and store it back to the same local, else None."""
    (op0, a0), (op1, a1), (op2, _), (op3, a3) = group
    if op2 not in ("i32.add", "i32.sub") or op3 != "local.set":
        return None
    if (op0, op1) == ("local.get", "i32.const"):
        local, k = a0, a1
    elif (op0, op1) == ("i32.const", "local.get") and op2 == "i32.add":   # k - local is not an add
        local, k = a1, a0
    else:
        return None
    if op2 == "i32.sub":
        k = -k & MASK32
    k = _signed(k)
    return (local, k) if local == a3 and local < MAX_LOCALS and -(1 << 23) <= k < 1 << 23 else None


def fuse_local_addi(program, pinned=()):
    """program [(op, imm)] (immediates as unsigned ints; jumps relative, as in the program text) -> (program, where).

    Every `local.get a; i32.const k; i32.add; local.set a` (also with the const first, and with i32.sub) becomes `local.addi`, whose
    immediate is the constant in 24 signed bits (bytes 0 to 2) and the local in byte 3. A group is left alone when a jump or a position
    in `pinned` (an entry point: ext_dispatch, the stub, the guard, the functions in ksyms) leads to its second, third or fourth
    instruction; jumps, calls and the immediates of returns are rewritten for the new positions. where[i] is the new position of the
    instruction that held old position i (the fused one, for the inside of a group); where[len(program)] is the new length."""
    n = len(program)
    entries = set(pinned)
    for i, (op, imm) in enumerate(program):
        t = landing(i, op, imm)
        if t is not None:
            if not 0 <= t <= n:
                raise ValueError(f"pc {i}: {op} leads outside the program ({t})")
            entries.add(t)
    out, origin, where, i = [], [], [0] * (n + 1), 0
    while i < n:
        group = program[i:i + 4]
        found = _addi_group(group) if len(group) == 4 and not entries & {i + 1, i + 2, i + 3} else None
        step = 4 if found else 1
        where[i:i + step] = [len(out)] * step
        out.append(("local.addi", found[1] & 0xFFFFFF | found[0] << 24) if found else program[i])
        origin.append(i)
        i += step
    where[n] = len(out)
    for j, (op, imm) in enumerate(out):   # a fused instruction is never a jump: only the others are rewritten
        t = landing(origin[j], op, imm) if op != "local.addi" else None
        if t is not None:
            out[j] = (op, (where[t] - j - 1) & MASK32)
    return out, where


def link_program(wasm_path):
    """wasm -> lowered program with the never-run block, the guard and the relocated ext_dispatch, before the peephole.
    Returns (program [(op, 4 bytes)], input_base, ksyms)."""
    from transformer_vm.compilation.compile_wasm import (
        _func_global_temp,
        build_program,
        compile_function,
    )
    from transformer_vm.compilation.decoder import decode
    from transformer_vm.compilation.lower import lower_hard_ops

    with open(wasm_path, "rb") as f:
        mod = decode(f.read())
    for fi, func in enumerate(mod.functions):
        mod.functions[fi] = lower_hard_ops(func, len(mod.types[mod.func_type_indices[fi]].params))
    program, input_base = build_program(mod)
    nimp = sum(1 for imp in mod.imports if imp.kind == 0)
    exports = {e.name: e.index - nimp for e in mod.exports if e.kind == 0}
    main = exports["compute"]
    # function extents, recomputed from the end (Part 4 of build_program lays them out in index order)
    ext = {}
    end = len(program)
    for fi in reversed(range(len(mod.functions))):
        if fi == main:
            continue
        npar = len(mod.types[mod.func_type_indices[fi]].params)
        body = compile_function(mod.functions[fi], mod, local_func_idx=fi, is_main=False,
                                global_temp_local=_func_global_temp(mod.functions[fi], mod, fi))
        start = end - npar - len(body)
        ext[fi] = (start, end, npar)
        end = start
    s, e, npar = ext[exports["ext_dispatch"]]
    assert npar == 1, "ext_dispatch must take one parameter"
    prog = [(op, list(b)) for op, b in program]
    # absolute targets
    absprog = []
    for i, (op, b) in enumerate(prog):
        if op in ("br", "br_if", "call"):
            absprog.append((op, i + 1 + _signed(_imm(b))))
        else:
            absprog.append((op, b))
    n_cut = e - s
    keep = absprog[:s] + absprog[e:]
    F0 = len(keep) + len(DEAD_OPS)

    def remap(t):
        if t == s:
            return F0
        if s < t < e:
            raise RuntimeError("branch into ext_dispatch body")
        return t - n_cut if t >= e else t

    out = []
    for i, (op, v) in enumerate(keep):
        if op in ("br", "br_if", "call"):
            out.append((op, remap(v)))
        else:
            out.append((op, v))
    tail = [("local.set", _bytes(0)), ("i32.const", _bytes(MASK32)), ("return", _bytes(~2)), ("halt", _bytes(0))]
    final = []
    for i, (op, v) in enumerate(out):
        final.append((op, _bytes(v - i - 1)) if op in ("br", "br_if", "call") else (op, v))
    final += [(op, _bytes(v)) for op, v in DEAD_OPS] + tail
    check_guard(final)

    def pc_of(fi):
        st, en, _ = ext[fi]
        if st == s:
            return F0
        return st - n_cut if st >= e else st

    ksyms = {"ext_dispatch": F0, "stub": F0 + 1, "guard": F0 + 3,
             "funcs": {n: {"pc": pc_of(fi), "nparams": ext[fi][2], "nresults": len(mod.types[mod.func_type_indices[fi]].results)}
                       for n, fi in exports.items() if fi != main}}
    return final, input_base, ksyms


def compile_linked(wasm_path):
    """wasm -> program of the base ROM: link_program, then the peephole, with ksyms moved to the new positions.
    Returns (prefix text, input_base, ksyms)."""
    from transformer_vm.compilation.compile_wasm import format_prefix

    final, input_base, ksyms = link_program(wasm_path)
    fused, where = fuse_local_addi([(op, _imm(b)) for op, b in final], pinned=entry_points(ksyms))
    final = [(op, _bytes(v)) for op, v in fused]
    check_guard(final)
    ksyms = {"ext_dispatch": where[ksyms["ext_dispatch"]], "stub": where[ksyms["stub"]], "guard": where[ksyms["guard"]],
             "funcs": {n: {**f, "pc": where[f["pc"]]} for n, f in ksyms["funcs"].items()}}
    return format_prefix(final), input_base, ksyms


def entry_points(ksyms):
    """The positions the host or a splice reaches without a jump: they are never inside a fused group."""
    return {ksyms["ext_dispatch"], ksyms["stub"], ksyms["guard"], *(f["pc"] for f in ksyms["funcs"].values())}


def check_guard(prog):
    """Invariant G: prog[-1] is halt; no branch/call targets it; the instruction before it never falls through."""
    if prog[-1][0] != "halt":
        raise RuntimeError("guard: last instruction is not halt")
    g = len(prog) - 1
    if prog[-2][0] not in ("return", "br", "halt"):
        raise RuntimeError("guard: instruction before the guard falls through")
    for i, (op, b) in enumerate(prog):
        if op in ("br", "br_if", "call") and i + 1 + _signed(_imm(b)) == g:
            raise RuntimeError(f"guard: pc {i} targets the guard")


def write_ksyms(ksyms, path):
    with open(path, "w") as f:
        json.dump(ksyms, f, indent=1)
