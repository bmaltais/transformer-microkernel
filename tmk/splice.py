"""Phase 3A: zero-MILP layer-2 FFN synthesis, shared-knot merge and splicing.

Layer 2 of a specialized (program-baked) model holds the cursor "ROM": knot
neurons relu(cursor - a) (gate x_cursor - a*x_one, value x_one) whose output
weights are integer differences of 10 instruction lookup tables. Everything
else in the model is program independent, so the ROM can be written down in
closed form straight from the lowered instruction table (no MILP, no graph):

  L_c(x) = v_c[0] + sum_a s_c[a] * relu(x - a),  s_c[a] = D_c[a+1] - D_c[a],
  D_c[i] = v_c[i] - v_c[i-1]  (D_c[0] = D_c[N] = 0)

* synthesize(program)  -> merged knot table (O(1) per instruction)
* merge_bin(in, out)   -> pure weight transform: pairs r_neg[i] / r_pos[i+1]
                          share gate and value rows -> one knot (~N-1 neurons)
* splice_rows(...)     -> knot edits for appended / mutated instructions
* apply_offline(...)   -> write a TMK1 file with the edits applied
* write_record(...)    -> live splice record for tmk_engine --interactive

See docs/phase3-spec.md sections 2.1-2.8.
"""

from __future__ import annotations

import json
import os
import struct
import time
from pathlib import Path

import numpy as np

COLS = ["fetched_opcode_x", "fetched_opcode_y", "fetched_stack_delta", "fetched_store_to_stack", "fetched_is_write",
        "immediate", "const_byte_0", "const_byte_1", "const_byte_2", "const_byte_3"]
WRITE_OPS = {"local.addi", "local.set", "local.tee", "i32.store8", "i32.store16", "i32.store", "input_base"}
IMM_OPS = {"local.get", "local.set", "local.tee", "i32.load", "i32.load8_s", "i32.load8_u", "i32.load16_s",
           "i32.load16_u", "i32.store", "i32.store8", "i32.store16", "input_base", "tool.store8", "tool.store"}
SETS_IMM = IMM_OPS | {"local.addi"}   # the ops that leave a value in the `immediate` column for the instructions after them (col_values)


def _tables():
    from transformer_vm.wasm.interpreter import OPCODE_POINT, STACK_DELTA, STS_OPS

    return OPCODE_POINT, STACK_DELTA, STS_OPS


def col_values(ins, prev_imm):
    """The 10 lookup values of one instruction (mirrors interpreter.build exactly)."""
    OPCODE_POINT, STACK_DELTA, STS_OPS = _tables()
    from transformer_vm.wasm.interpreter import const_bytes
    op, b = ins["opcode"], ins["bytes"]
    if op == "local.addi":
        imm, b = b[3], const_bytes(ins)
        return [OPCODE_POINT[op][0], OPCODE_POINT[op][1], 0, 0, 1, imm, b[0], b[1], b[2], b[3]], imm
    imm = sum(b[j] << (8 * j) for j in range(4)) if op in IMM_OPS else prev_imm
    return [OPCODE_POINT[op][0], OPCODE_POINT[op][1], STACK_DELTA[op], int(op in STS_OPS), int(op in WRITE_OPS),
            imm, b[0], b[1], b[2], b[3]], imm


def value_table(program):
    """int64 array [N, 10] of lookup values."""
    out, prev = [], 0
    for ins in program:
        v, prev = col_values(ins, prev)
        out.append(v)
    return np.array(out, dtype=np.int64)


def _s_from_values(v):
    n = len(v)
    d = np.zeros((n + 1, 10), dtype=np.int64)
    d[1:n] = v[1:] - v[:-1]                     # D[i], i = 1..N-1 ; D[0] = D[N] = 0
    return d[1:n + 1] - d[0:n]                   # s[a] = D[a+1] - D[a], a = 0..N-1


def synthesize(program):
    """Merged knot table straight from the instruction list: (base v[0] [10], knots a [K], S [K, 10]).
    Knots with an all-zero row are dropped (the engine drops them too)."""
    v = value_table(program)
    s = _s_from_values(v)
    keep = np.any(s != 0, axis=1)
    return v[0].copy(), np.nonzero(keep)[0].astype(np.int64), s[keep]


def pair_count(program):
    """Live neurons of the unmerged (MILP bake) layout: 2 per instruction with any non-zero delta."""
    v = value_table(program)
    return int(2 * np.count_nonzero(np.any(v[1:] != v[:-1], axis=1)))


# ------------------------------------------------------------------ TMK1 file
class TMK1:
    """Dense TMK1 (transformer_vm save_weights) as numpy arrays."""

    def __init__(self, path):
        b = Path(path).read_bytes()
        self.V, self.D, self.L, self.H, self.F, self.stop = struct.unpack("<6i", b[:24])
        off = 24
        for _ in range(self.V):
            n = struct.unpack("<I", b[off:off + 4])[0]
            off += 4 + n
        self.names_blob = b[24:off]
        V, D, F = self.V, self.D, self.F
        self.emb = np.frombuffer(b, "<f8", V * D, off).copy()
        off += V * D * 8
        per = 4 * D * D + 3 * F * D
        self.attn, self.fi, self.fo = [], [], []
        for _ in range(self.L):
            a = np.frombuffer(b, "<f8", per, off)
            self.attn.append(a[:4 * D * D].copy())
            self.fi.append(a[4 * D * D:4 * D * D + 2 * F * D].reshape(2 * F, D).copy())
            self.fo.append(a[4 * D * D + 2 * F * D:].reshape(D, F).copy())
            off += per * 8
        self.head = np.frombuffer(b, "<f8", V * D, off).copy()
        off += V * D * 8
        self.tail = b[off:]

    def neurons(self, layer):
        """Live neurons of a layer as (gate row, value row, out column), file order (engine order)."""
        F = self.fi[layer].shape[0] // 2
        fi, fo = self.fi[layer], self.fo[layer]
        live = np.nonzero(np.any(fi[:F] != 0, 1) & np.any(fi[F:] != 0, 1) & np.any(fo != 0, 0))[0]
        return [(fi[j].copy(), fi[F + j].copy(), fo[:, j].copy()) for j in live]

    def set_layers(self, per_layer):
        """per_layer[l] = list of (gate, value, out) -> rebuild every layer with a shared F."""
        F = max(1, max(len(n) for n in per_layer))
        D = self.D
        for l, ns in enumerate(per_layer):
            fi = np.zeros((2 * F, D)); fo = np.zeros((D, F))
            for j, (g, v, o) in enumerate(ns):
                fi[j], fi[F + j], fo[:, j] = g, v, o
            self.fi[l], self.fo[l] = fi, fo
        self.F = F

    def save(self, path):
        tmp = path + f".{os.getpid()}.tmp"
        with open(tmp, "wb") as f:
            f.write(struct.pack("<6i", self.V, self.D, self.L, self.H, self.F, self.stop))
            f.write(self.names_blob)
            f.write(self.emb.astype("<f8").tobytes())
            for l in range(self.L):
                f.write(self.attn[l].astype("<f8").tobytes())
                f.write(self.fi[l].astype("<f8").tobytes())
                f.write(self.fo[l].astype("<f8").tobytes())
            f.write(self.head.astype("<f8").tobytes())
            f.write(self.tail)
        os.replace(tmp, path)


# ------------------------------------------------------------------ structure discovery
def _slot_of(names, alloc_path):
    import yaml

    with open(alloc_path) as f:
        sm = yaml.load(f, getattr(yaml, "CSafeLoader", yaml.SafeLoader))["slot_map"]   # libyaml reads its 780 KB ten times faster
    out = {}
    for slot, ns in sm.items():
        for n in ns:
            out[n] = int(slot)
    return [out[n] for n in names]


class KnotLayout:
    """Where the cursor ROM lives: layer, cursor/one columns, out slot per lookup column."""

    def __init__(self, layer, cur, one, slots):
        self.layer, self.cur, self.one, self.slots = layer, cur, one, slots


def is_knot(g, v, one):
    nz_v = np.nonzero(v)[0]
    if len(nz_v) != 1 or nz_v[0] != one or v[one] != 1.0:
        return None
    nz = [c for c in np.nonzero(g)[0] if c != one]
    if len(nz) != 1 or g[nz[0]] != 1.0:
        return None
    a = -g[one]
    if a != round(a) or a < 0:
        return None
    return int(nz[0]), int(a)


def discover(m: TMK1, alloc_path):
    """Find the knot layer structurally (gate x_c - a*x_one, value x_one) and assert it agrees with allocation.yaml."""
    best = None
    for l in range(m.L):
        ns = m.neurons(l)
        if len(ns) < 16:
            continue
        vals = [int(np.nonzero(v)[0][0]) for _, v, _ in ns if np.count_nonzero(v) == 1]
        one = max(set(vals), key=vals.count)
        k = [is_knot(g, v, one) for g, v, _ in ns]
        cur = {x[0] for x in k if x}
        if len(cur) == 1 and sum(1 for x in k if x) > len(ns) // 2:
            best = (l, cur.pop(), one)
    if best is None:
        raise RuntimeError("no cursor knot layer found")
    slots = _slot_of(COLS + ["one"], alloc_path)
    if slots[-1] != best[2]:
        raise RuntimeError(f"allocation.yaml 'one' slot {slots[-1]} != structural {best[2]}")
    return KnotLayout(best[0], best[1], best[2], slots[:-1])


def knots_of(m: TMK1, lay: KnotLayout):
    """(merged knot dict a -> int64 row [10], aux neurons). Pairs with equal gates are summed (exact: integers)."""
    S, aux = {}, []
    for g, v, o in m.neurons(lay.layer):
        k = is_knot(g, v, lay.one)
        if k is None:
            aux.append((g, v, o))
            continue
        extra = [c for c in np.nonzero(o)[0] if c not in lay.slots]
        if extra:
            raise RuntimeError(f"knot a={k[1]} writes a non-lookup slot {extra}")
        row = np.zeros(10)
        for c, s in enumerate(lay.slots):     # const_byte_2/3 may share nothing; slots are distinct per column
            row[c] = o[s]
        if np.any(row != np.round(row)):
            raise RuntimeError("non-integer knot output")
        S[k[1]] = S.get(k[1], np.zeros(10, np.int64)) + row.astype(np.int64)
    return {a: r for a, r in S.items() if np.any(r != 0)}, aux


def _knot_neuron(lay, D, a, row):
    g = np.zeros(D); v = np.zeros(D); o = np.zeros(D)
    g[lay.cur] = 1.0
    g[lay.one] = -float(a)
    v[lay.one] = 1.0
    for c, s in enumerate(lay.slots):
        o[s] += float(row[c])
    return g, v, o


def merge_bin(src, dst, alloc_path):
    """Shared-knot merge (pure weight transform). Returns stats."""
    m = TMK1(src)
    lay = discover(m, alloc_path)
    before = len(m.neurons(lay.layer))
    S, aux = knots_of(m, lay)
    per = []
    for l in range(m.L):
        if l == lay.layer:
            per.append([_knot_neuron(lay, m.D, a, S[a]) for a in sorted(S)] + aux)
        else:
            per.append(m.neurons(l))
    m.set_layers(per)
    m.save(dst)
    return {"l2_neurons_before": before, "l2_neurons_after": len(per[lay.layer]), "knots": len(S), "aux": len(aux),
            "d_ffn": m.F, "weights_bytes": os.path.getsize(dst)}


def compare_synthesis(bin_path, alloc_path, program):
    """Zero-MILP synthesis vs the MILP-baked weights: every knot row and the base constants must match exactly."""
    m = TMK1(bin_path)
    lay = discover(m, alloc_path)
    t0 = time.perf_counter()
    base, a, s = synthesize(program)
    t_syn = time.perf_counter() - t0
    S, aux = knots_of(m, lay)
    baked_a = np.array(sorted(S), dtype=np.int64)
    ok = len(baked_a) == len(a) and np.array_equal(baked_a, a) and np.array_equal(np.stack([S[x] for x in baked_a]), s)
    bconst = [o for g, v, o in aux if np.count_nonzero(g) == 1 and g[lay.one] == 1 and np.count_nonzero(v) == 1 and v[lay.one] == 1]
    base_ok = len(bconst) == 1 and all(bconst[0][sl] == base[c] for c, sl in enumerate(lay.slots))
    return {"knots_equal": bool(ok), "base_equal": bool(base_ok), "knots": len(a), "synth_seconds": t_syn,
            "pair_neurons": pair_count(program)}


# ------------------------------------------------------------------ splicing
def splice_rows(prog_old, prog_new):
    """Knot edits turning the ROM of prog_old into that of prog_new: {a: new int64 row} (all-zero row = remove).
    Only knots next to changed / appended PCs are recomputed (O(changed) instructions)."""
    n_old, n_new = len(prog_old), len(prog_new)
    if n_new < n_old:
        raise ValueError("splice is append/mutate only")
    mutated = [i for i in range(n_old) if prog_old[i] != prog_new[i]]
    for i in mutated:   # M4: a mutated SETS_IMM instruction changes v^imm up to the next one, not just PC i
        if i != n_old - 3 and (prog_old[i]["opcode"] in SETS_IMM or prog_new[i]["opcode"] in SETS_IMM):
            raise ValueError(f"splice_rows: mutation at pc {i} carries/changes an immediate outside the tail stub "
                             f"({prog_old[i]['opcode']} -> {prog_new[i]['opcode']}); use a full rebuild")
    changed = mutated + list(range(n_old, n_new))
    if not changed:
        return {}
    touched = {n_old - 1}
    for i in changed:
        touched.update(x for x in (i - 1, i, i + 1) if 0 <= x < n_new)

    def s_at(prog, a):
        n = len(prog)
        if a >= n:
            return np.zeros(10, np.int64)
        lo = max(0, a - 1)
        prev = 0
        for i in range(lo - 1, -1, -1):
            if prog[i]["opcode"] in SETS_IMM:
                prev = col_values(prog[i], 0)[1]; break
        vs = {}
        for i in range(lo, min(n, a + 2)):
            vs[i], prev = col_values(prog[i], prev)
            vs[i] = np.array(vs[i], dtype=np.int64)
        def D(i):
            return vs[i] - vs[i - 1] if 1 <= i < n else np.zeros(10, np.int64)
        return D(a + 1) - D(a)

    edits = {}
    for a in sorted(touched):
        new, old = s_at(prog_new, a), s_at(prog_old, a)
        if not np.array_equal(new, old):
            edits[a] = new
    return edits


def apply_offline(bin_in, bin_out, alloc_path, edits):
    """Write a TMK1 with knot edits applied: existing knots edited in place, new knots appended after the aux neurons."""
    m = TMK1(bin_in)
    lay = discover(m, alloc_path)
    ns = m.neurons(lay.layer)
    index = {}
    for j, (g, v, o) in enumerate(ns):
        k = is_knot(g, v, lay.one)
        if k:
            index.setdefault(k[1], []).append(j)
    drop = set()
    for a, row in sorted(edits.items()):
        nn = _knot_neuron(lay, m.D, a, row)
        if a in index:
            # M1: unmerged (--no-merge) files hold two neurons per knot a (r_neg[a-1] and r_pos[a]); the edit is the
            # full merged row, so it replaces the first and the duplicates are removed (never left stale)
            js = index[a]
            ns[js[0]] = nn
            drop.update(js[1:])
        else:
            ns.append(nn)
            index[a] = [len(ns) - 1]
    ns = [n for j, n in enumerate(ns) if j not in drop and np.any(n[2] != 0)]
    per = [ns if l == lay.layer else m.neurons(l) for l in range(m.L)]
    m.set_layers(per)
    m.save(bin_out)
    return lay


def write_record(path, lay, edits, prog_old, prog_new, gen=1):
    """Live splice record for tmk_engine (send '\\x01splice <path>' in --interactive)."""
    ins_l = []
    for i in range(len(prog_new)):
        if i >= len(prog_old) or prog_old[i] != prog_new[i]:
            ins = prog_new[i]
            ins_l.append(f"ins {i} {ins['opcode']} " + " ".join(str(b) for b in ins["bytes"]))
    knot_l = []
    for a, row in sorted(edits.items()):
        outs = [(lay.slots[c], int(row[c])) for c in range(10) if row[c] != 0]
        knot_l.append(f"knot {lay.layer} {lay.cur} {lay.one} {a} {len(outs)} " + " ".join(f"{s} {w}" for s, w in outs))
    # M2/M3: header carries the base program sha256 and the declared line counts; END trailer = complete record
    lines = [(f"TMKSPLICE 2 gen {gen} base_n {len(prog_old)} new_n {len(prog_new)} base_sha {program_sha256(prog_old)} "
              f"n_ins {len(ins_l)} n_knot {len(knot_l)}")] + ins_l + knot_l + ["END"]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return path


def program_sha256(prog):
    """SHA-256 of the canonical program text ("<op> <imm as 8 hex digits>\n" per instruction);
    tmk_engine computes the same digest over its live program and rejects a record for another base."""
    import hashlib

    h = hashlib.sha256()
    for i in prog:
        imm = sum(b << (8 * j) for j, b in enumerate(i["bytes"]))
        h.update(f"{i['opcode']} {imm:08x}\n".encode())
    return h.hexdigest()


# ------------------------------------------------------------------ extension tools (ext_dispatch chain)
def _ins(op, v=0):
    v &= 0xFFFFFFFF
    return {"opcode": op, "bytes": [(v >> (8 * j)) & 0xFF for j in range(4)]}


MAX_PROGRAM = 1 << 17   # P2: N <= 2^17 on the dense path (docs/phase3-spec.md 2.6)


def _check_size(new):
    if len(new) > MAX_PROGRAM:
        raise ValueError(f"splice refused: the program would hold {len(new)} instructions and the limit is {MAX_PROGRAM}")


def check_guard(prog):
    from .link import check_guard as cg

    cg([(i["opcode"], i["bytes"]) for i in prog])


def ext_tool_program(prog, ksyms, name, text):
    """Append an extension builtin 'name' that prints 'text' (via the kernel's tmk_putc ABI) to the
    ext_dispatch chain. Returns the new program: prog + region; one mutation (old stub -> br region).

    region:  link   (name match against local 0, ~5 instructions per char; mismatch -> stub)
             call tool ; return ~(pc-F0)
             tool   (i32.const ch ; call tmk_putc)* ; i32.const 0 ; return ~(pc-tool)
             stub   i32.const -1 ; return ~(pc-F0)
             guard  halt
    """
    check_guard(prog)
    if not name or len(name) > 15 or not all(c.isalnum() or c in "_-" for c in name):
        raise ValueError(f"bad tool name {name!r}")
    F0 = ksyms["ext_dispatch"]
    putc = ksyms["funcs"]["tmk_putc"]["pc"]
    n_old = len(prog)
    stub_old = n_old - 3
    if not (prog[stub_old]["opcode"] == "i32.const" and prog[stub_old]["bytes"] == [255, 255, 255, 255]):
        raise RuntimeError("tail stub not found (guard layout)")
    R0 = n_old
    data = text.encode("latin-1")
    link_len = 5 * len(name) + 3 + 2
    tool0 = R0 + link_len
    tool_len = 2 * len(data) + 2
    stub = tool0 + tool_len
    reg = []
    def pc():
        return R0 + len(reg)
    for j, ch in enumerate(name.encode()):
        reg += [_ins("local.get", 0), _ins("i32.load8_u", j), _ins("i32.const", ch), _ins("i32.ne")]
        reg.append(_ins("br_if", stub - pc() - 1))
    reg += [_ins("local.get", 0), _ins("i32.load8_u", len(name))]
    reg.append(_ins("br_if", stub - pc() - 1))
    reg.append(_ins("call", tool0 - pc() - 1))
    reg.append(_ins("return", ~(pc() - F0)))
    assert pc() == tool0
    for ch in data:
        reg.append(_ins("i32.const", ch))
        reg.append(_ins("call", putc - pc() - 1))
    reg.append(_ins("i32.const", 0))
    reg.append(_ins("return", ~(pc() - tool0)))
    assert pc() == stub
    reg.append(_ins("i32.const", 0xFFFFFFFF))
    reg.append(_ins("return", ~(pc() - F0)))
    reg.append(_ins("halt"))
    new = [dict(i, bytes=list(i["bytes"])) for i in prog] + reg
    new[stub_old] = _ins("br", R0 - stub_old - 1)
    check_guard(new)
    _check_size(new)
    return new


def _region(prog, ksyms, name_bytes, body_fn, cont=False):
    """Generic ext-chain region: link matching name_bytes against local 0 (the command name) + tool body.
    body_fn(tool0, putpc) -> list of instructions with absolute-correct immediates (it is told its start PC).
    cont=False: a match calls the tool and returns its rc from ext_dispatch.
    cont=True : a match calls the tool, drops its rc and continues down the chain (every such link runs:
                used by the boot-time weight-native FS hook so later persists override earlier ones)."""
    check_guard(prog)
    F0 = ksyms["ext_dispatch"]
    n_old = len(prog)
    stub_old = n_old - 3
    if not (prog[stub_old]["opcode"] == "i32.const" and prog[stub_old]["bytes"] == [255, 255, 255, 255]):
        raise RuntimeError("tail stub not found (guard layout)")
    R0 = n_old
    link_len = 5 * len(name_bytes) + 3 + 2 + (1 if cont else 0)
    tool0 = R0 + link_len
    body = body_fn(tool0)
    stub = tool0 + len(body)
    reg = []

    def pc():
        return R0 + len(reg)
    for j, ch in enumerate(name_bytes):
        reg += [_ins("local.get", 0), _ins("i32.load8_u", j), _ins("i32.const", ch), _ins("i32.ne")]
        reg.append(_ins("br_if", stub - pc() - 1))
    reg += [_ins("local.get", 0), _ins("i32.load8_u", len(name_bytes))]
    reg.append(_ins("br_if", stub - pc() - 1))
    reg.append(_ins("call", tool0 - pc() - 1))     # tools take no arguments (same ABI as ext_tool_program)
    if cont:
        reg.append(_ins("drop"))
        reg.append(_ins("br", stub - pc() - 1))
    else:
        reg.append(_ins("return", ~(pc() - F0)))
    assert pc() == tool0, (pc(), tool0)
    reg += body
    assert pc() == stub
    reg.append(_ins("i32.const", 0xFFFFFFFF))
    reg.append(_ins("return", ~(pc() - F0)))
    reg.append(_ins("halt"))
    new = [dict(i, bytes=list(i["bytes"])) for i in prog] + reg
    new[stub_old] = _ins("br", R0 - stub_old - 1)
    check_guard(new)
    _check_size(new)
    return new


WFS_BOOT_NAME = b"\x02wfs"   # the kernel's boot() calls ext_dispatch("\x02wfs"); users cannot type 0x02
WFS_CHUNK = 8192              # words per store base (offsets up to 32 KiB)
WFS_PATH_MAX = 60             # tmk_wbuf() is 64 bytes (path + NUL)


def _words(data):
    data = bytes(data) + b"\x00" * (-len(data) % 4)
    return [int.from_bytes(data[k:k + 4], "little") for k in range(0, len(data), 4)]


def wfs_program(prog, ksyms, path, data):
    """M7 Tier A weight-native file: append a word-store materializer for (path, data) to the ext chain under the
    boot-only name \x02wfs. On every cold boot the kernel runs all materializers in chain order, so the file is in
    ramfs with zero shell-history replay; a later persist of the same path overrides earlier ones."""
    funcs = ksyms["funcs"]
    for fn in ("tmk_wbuf", "tmk_wfs_open"):
        if fn not in funcs:
            raise RuntimeError(f"kernel ABI {fn} missing (rebuild the kernel)")
    pb = path.encode("latin-1")
    if not pb.startswith(b"/") or len(pb) > WFS_PATH_MAX or any(c < 33 or c > 126 for c in pb):
        raise ValueError(f"bad wfs path {path!r}")
    data = bytes(data)
    if len(data) > ksyms.get("fcap", 512):
        raise ValueError("file larger than FCAP")
    wbuf, wopen = funcs["tmk_wbuf"]["pc"], funcs["tmk_wfs_open"]["pc"]

    def body(t0):
        b = []
        def pc():
            return t0 + len(b)
        b.append(_ins("call", wbuf - pc() - 1))
        b.append(_ins("local.set", 1))
        for k, w in enumerate(_words(pb + b"\x00")):
            b += [_ins("local.get", 1), _ins("i32.const", w), _ins("i32.store", 4 * k)]
        b += [_ins("i32.const", len(pb)), _ins("i32.const", len(data))]
        b.append(_ins("call", wopen - pc() - 1))
        b.append(_ins("local.tee", 1))
        b.append(_ins("i32.eqz"))
        skip = len(b)
        b.append(None)                              # br_if: open failed -> skip the data stores
        for k, w in enumerate(_words(data)):
            if k and k % WFS_CHUNK == 0:            # a store offset stays below 2^16 (P1): move the base on instead
                b += [_ins("local.get", 1), _ins("i32.const", 4 * WFS_CHUNK), _ins("i32.add"), _ins("local.set", 1)]
            b += [_ins("local.get", 1), _ins("i32.const", w), _ins("i32.store", 4 * (k % WFS_CHUNK))]
        b[skip] = _ins("br_if", len(b) - skip - 1)
        b.append(_ins("i32.const", 0))
        b.append(_ins("return", ~(pc() - t0)))
        return b
    return _region(prog, ksyms, WFS_BOOT_NAME, body, cont=True)


def parse_wfs_frames(stdout):
    """TMKW1 frames emitted by the in-weights 'persist' builtin:
       TMKW1 <abs path> <size> <s1> <s2>\n<2*size hex>\n   (s1 = sum of bytes, s2 = sum of running s1, both printed as signed
       32-bit integers: s2 passes 2^31 at about 6 KB of text, so a larger file prints it negative)."""
    import re

    out = []
    for m in re.finditer(r"TMKW1 (\S+) (\d{1,7}) (-?\d{1,10}) (-?\d{1,10})\n([0-9a-f]*)\n", stdout):
        path, n, s1, s2, hx = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(5)
        if len(hx) != 2 * n:
            raise ValueError(f"TMKW1 {path}: {len(hx)} hex digits for {n} bytes")
        data = bytes.fromhex(hx)
        a = b2 = 0
        for x in data:
            a += x; b2 += a
        if (a & 0xFFFFFFFF, b2 & 0xFFFFFFFF) != (s1 & 0xFFFFFFFF, s2 & 0xFFFFFFFF):
            raise ValueError(f"TMKW1 {path}: checksum mismatch")
        out.append((path, data))
    return out


def resplice_journal(txt, binp, alloc, ksyms, journal):
    """Clang-rebuild persistence: re-append every ext_tools.json entry (spliced text tools, weight-native files,
    tas tools) onto a freshly rebuilt base program, offline (txt + bin rewritten atomically). Returns count."""
    if not os.path.exists(journal):
        return 0
    with open(journal) as f:
        tools = json.load(f)
    if not tools:
        return 0
    prog = read_program(txt)
    new = prog
    for t in tools:
        kind = t.get("kind", "text")
        if kind == "text":
            new = ext_tool_program(new, ksyms, t["name"], t["text"])
        elif kind == "wfs":
            new = wfs_program(new, ksyms, t["path"], bytes.fromhex(t["data"]))
        elif kind == "tas":
            from .tas import frame_program, parse_frame, typed

            new = frame_program(new, ksyms, parse_frame(t["frame"]), typed(t))
        else:
            raise RuntimeError(f"unknown ext_tools entry kind {kind}")
    edits = _rows_multi(prog, new)   # append + one base-stub mutation, all regions in one shot
    stage = binp + ".resplice.tmp"
    apply_offline(binp, stage, alloc, edits)
    write_program(new, txt + ".resplice.tmp")
    os.replace(stage, binp)
    os.replace(txt + ".resplice.tmp", txt)
    return len(tools)


def _rows_multi(prog, new):
    """Knot edits base -> new where new = base + several chained regions (only the base tail stub mutates;
    later stubs are inside the appended part)."""
    return splice_rows(prog, new)


def verify_append(prog_old, prog_new):
    """Host verifier subset (spec 3.6): append-only except the old tail stub, guard intact, ops valid."""
    from transformer_vm.wasm.interpreter import OPCODES

    check_guard(prog_new)
    n = len(prog_old)
    diff = [i for i in range(n) if prog_old[i] != prog_new[i]]
    if diff != [n - 3]:
        raise RuntimeError(f"splice mutates base PCs {diff[:5]} (only the tail stub {n - 3} may change)")
    for i in range(n, len(prog_new)):
        op = prog_new[i]["opcode"]
        if op not in OPCODES or op in ("global.get", "global.set", "input_base") or (op == "halt" and i != len(prog_new) - 1):
            raise RuntimeError(f"invalid op {op} at {i}")
        if op in IMM_OPS and sum(b << (8 * j) for j, b in enumerate(prog_new[i]["bytes"])) >= 1 << 16:
            raise RuntimeError(f"P1: immediate >= 2^16 at {i}")
        if op == "local.addi" and prog_new[i]["bytes"][3] >= 64:
            raise RuntimeError(f"local {prog_new[i]['bytes'][3]} >= 64 at {i}")
    return True


# ------------------------------------------------------------------ program text
def read_program(txt):
    from transformer_vm.wasm.reference import load_program

    prog, _ = load_program(txt)
    return [{"opcode": op, "bytes": [(imm >> (8 * j)) & 0xFF for j in range(4)]} for op, imm in prog]


def write_program(prog, txt):
    lines = ["{"] + [f"{i['opcode']} " + " ".join(f"{b:02x}" for b in i["bytes"]) for i in prog] + ["}"]
    tmp = txt + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, txt)


def to_ref(prog):
    """dict program -> reference interpreter (op, imm) list."""
    return [(i["opcode"], sum(b << (8 * j) for j, b in enumerate(i["bytes"]))) for i in prog]


def main():
    import argparse

    ap = argparse.ArgumentParser(description="layer-2 knot tools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("merge"); m.add_argument("src"); m.add_argument("dst"); m.add_argument("--alloc", required=True)
    c = sub.add_parser("check"); c.add_argument("bin"); c.add_argument("program"); c.add_argument("--alloc", required=True)
    a = ap.parse_args()
    if a.cmd == "merge":
        print(json.dumps(merge_bin(a.src, a.dst, a.alloc)))
    else:
        print(json.dumps(compare_synthesis(a.bin, a.alloc, read_program(a.program))))


if __name__ == "__main__":
    main()
