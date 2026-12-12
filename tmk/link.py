"""Post-link pass (docs/phase3-spec.md 2.3 / 2.5): relocate ext_dispatch to the program tail and
append the never-executed guard halt.

Resulting tail (F0 = entry of ext_dispatch):
    F0    local.set 0            ; param c (command name)
    F0+1  i32.const ffffffff     ; "not found"  <- the one instruction a splice mutates into "br <region>"
    F0+2  return ~2
    F0+3  halt                   ; guard: nothing branches to it, nothing falls into it

Every splice appends a region right after the current guard and keeps the same tail shape
(stub = len(prog) - 3, guard = len(prog) - 1), so executed cursors never reach the new knots.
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


def compile_linked(wasm_path):
    """wasm -> lowered program with guard + relocated ext_dispatch. Returns (prefix text, input_base, ksyms)."""
    from transformer_vm.compilation.compile_wasm import build_program, compile_function, _func_global_temp, format_prefix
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
    F0 = len(keep)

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
    final += tail
    check_guard(final)

    def pc_of(fi):
        st, en, _ = ext[fi]
        if st == s:
            return F0
        return st - n_cut if st >= e else st

    ksyms = {"ext_dispatch": F0, "stub": F0 + 1, "guard": F0 + 3,
             "funcs": {n: {"pc": pc_of(fi), "nparams": ext[fi][2]} for n, fi in exports.items() if fi != main}}
    return format_prefix(final), input_base, ksyms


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
