"""Circuit compiler (Issue #8): baked weights -> straight-line integer code for the CPU engine and the CUDA kernel.

The non-ROM part of a baked model is the same small interpreter circuit for every program. This module executes the weights
symbolically once, proves the structure it relies on, and writes it down as C (build-out/tmk_circuit.h):

  * residual slots become linear forms over named atoms (token features, position, lookups, gated products); erases cancel
  * relu(b+1)*a - relu(b)*a      -> (b >= 0) ? a : 0        (b is an integer)
    relu(d+1)*a - 2 relu(d)*a + relu(d-1)*a -> (d == 0) ? a : 0
  * a hard-attention head whose key is (2K, -K^2 - BIG*C + eps*recency) and whose query is (Q, 1) returns the value stored by
    the latest token with C == 0 and K == Q (nearest K when there is none): one direct-indexed table read
  * an averaging head over a constant key, multiplied by the position, is a running sum
  * the cursor ROM (the knot neurons, the only program-dependent weights) is a table indexed by the cursor

Anything that does not match raises Unsupported: the engine is then built without a circuit and runs the generic path. The
engine also compares a hash of the model's non-ROM weights with the one compiled in (CIRCUIT_HASH) before it uses the circuit.
"""

from __future__ import annotations

import struct
import sys

import numpy as np

from .splice import TMK1

BIG = 1e20


class Unsupported(Exception):
    pass


# ------------------------------------------------------------------ linear forms over atoms
class Lin:
    """Linear form: {atom id: coefficient}; atom 0 is the constant 1."""
    __slots__ = ("t",)

    def __init__(self, t=None):
        self.t = t or {}

    def add(self, o, c=1.0):
        t = dict(self.t)
        for k, v in o.t.items():
            n = t.get(k, 0.0) + c * v
            if n == 0.0:
                t.pop(k, None)
            else:
                t[k] = n
        return Lin(t)

    def key(self):
        return tuple(sorted(self.t.items()))

    def const(self):
        """The value when the form is constant, else None."""
        return self.t.get(0, 0.0) if not (self.t.keys() - {0}) else None

    def integral(self):
        return all(float(v).is_integer() for v in self.t.values())


def raw_knot(g, v, o):
    """(input column, constant column) of a neuron relu(x[in] - a*x[one]) * x[one] with integer outputs, else None: the same
    test as knot_of() in engine/tmk_engine.cpp."""
    one = np.nonzero(v)[0]
    if len(one) != 1 or v[one[0]] != 1.0:
        return None
    inp = [c for c in np.nonzero(g)[0] if c != one[0]]
    a = -g[one[0]]
    if len(inp) != 1 or g[inp[0]] != 1.0 or not 0 <= a <= 1e9 or a != np.floor(a) or np.any(o != np.floor(o)) or np.any(abs(o) > 1e12):
        return None
    return int(inp[0]), int(one[0])


class Circuit:
    def __init__(self, path):
        self.m = m = TMK1(path)
        self.names = []
        off, b = 0, m.names_blob
        for _ in range(m.V):
            n = struct.unpack_from("<I", b, off)[0]
            self.names.append(b[off + 4:off + 4 + n].decode())
            off += 4 + n
        self.emb = m.emb.reshape(m.V, m.D)
        self.head = m.head.reshape(m.V, m.D)
        has_erase, o = struct.unpack_from("<i", m.tail, 0)[0], 4
        if has_erase:
            for _ in range(2 * m.L):
                o += 4 + 4 * struct.unpack_from("<i", m.tail, o)[0]
        if struct.unpack_from("<i", m.tail, o)[0] == 0:
            raise Unsupported("no tie-break table")
        self.tb = np.frombuffer(m.tail, "<i4", m.L * m.H, o + 4).reshape(m.L, m.H)
        self.atoms = [("one",)]           # id -> definition
        self.ids = {("one",): 0}
        self.tables = {}                  # (K key, C key, V key) -> table index
        self.table_defs = []
        self.table_src = []               # (layer, head, value index) a table was read from
        self.run()

    def atom(self, *d):
        if d not in self.ids:
            self.ids[d] = len(self.atoms)
            self.atoms.append(d)
        return self.ids[d]

    def A(self, *d):
        return Lin({self.atom(*d): 1.0})

    def lin(self, row, x):
        r = Lin()
        for c in np.nonzero(row)[0]:
            r = r.add(x[c], float(row[c]))
        return self.steps(r)

    # -------------------------------------------------------------- symbolic forward pass
    def run(self):
        m, D = self.m, self.m.D
        self.start = self.names.index("start")
        others = np.any(self.emb != 0, axis=1)                   # halt has no embedding: it is never fed back
        others[self.start] = False
        if {i for i in range(m.V) if not np.any(self.emb[i])} != {m.stop}:
            raise Unsupported("a token other than halt has no embedding")
        ones = [c for c in range(D) if np.all(self.emb[others, c] == 1.0) and self.emb[self.start, c] == 0.0]
        x = []
        for c in range(D):
            f = Lin()
            if c in ones:
                f = Lin({0: 1.0})
            elif np.any(self.emb[:, c]):
                if not np.all(self.emb[:, c] == np.floor(self.emb[:, c])):
                    raise Unsupported("non-integer embedding")
                f = self.A("emb", c)
            x.append(f)
        x[0] = x[0].add(self.A("pos"))
        x[1] = x[1].add(self.A("ilp"))
        x[2] = x[2].add(self.A("possq"))
        self.rom = None
        for l in range(m.L):
            qkv = m.attn[l][:3 * D * D].reshape(3 * D, D)
            out = m.attn[l][3 * D * D:].reshape(D, D)
            ho = [Lin()] * D
            for h in range(m.H):
                i = 2 * h
                if not np.any(qkv[2 * D + i:2 * D + i + 2]) or not np.any(out[:, i:i + 2]):
                    continue
                ho[i], ho[i + 1] = self.attend(l, h, *[self.lin(qkv[r], x) for r in (i, i + 1, D + i, D + i + 1, 2 * D + i, 2 * D + i + 1)])
            x = [x[c].add(self.lin(out[c], ho)) for c in range(D)]
            x = self.ffn(l, x)
        self.scores = [self.lin(self.head[v], x) for v in range(m.V)]

    def attend(self, l, h, qx, qy, kx, ky, v0, v1):
        where = f"layer {l} head {h}"
        pos, ilp, possq = self.atom("pos"), self.atom("ilp"), self.atom("possq")
        scale = qy.const()                                       # queries are (Q, 1) times a large constant
        if not scale or scale <= 0:
            raise Unsupported(f"{where}: query is not (Q, const)")
        qx = Lin({a: float(round(c / scale)) if abs(c / scale - round(c / scale)) < 1e-9 else c / scale for a, c in qx.t.items()})
        if kx.t == {pos: 2.0} and ky.const() == 1.0 and qx.t == {pos: 1.0}:
            return v0, v1                                        # pass-through / erase head: the token reads itself
        if self.tb[l, h] != 1:                                   # running average over one constant key
            if kx.t or qx.t or ky.const() != 1.0:
                raise Unsupported(f"{where}: averaging head with a varying key")
            return tuple(self.A("avg", v.key()) if v.t else Lin() for v in (v0, v1))
        K = Lin({a: c / 2 for a, c in kx.t.items()})
        clear = Lin({a: -c / 1e30 for a, c in ky.t.items() if abs(c) > BIG})
        sq = Lin({a: -c for a, c in ky.t.items() if abs(c) <= BIG and a != ilp})
        if not 0 < ky.t.get(ilp, 0.0) < 0.6:
            raise Unsupported(f"{where}: no recency term")
        if not (K.integral() and clear.integral() and qx.integral()):
            raise Unsupported(f"{where}: non-integer key")
        # the key's second coordinate must be K^2
        if K.const() is not None:
            ok = sq.const() == K.const() ** 2
        elif set(K.t) == {pos}:
            ok = sq.t == {possq: K.t[pos] ** 2}
        else:
            neg = Lin({a: -c for a, c in K.t.items()})
            ok = sq.key() == self.relu(K, K).add(self.relu(neg, K), -1.0).key()
        if not ok:
            raise Unsupported(f"{where}: ky is not -K^2")
        res = []
        for v in (v0, v1):
            if not v.t:
                res.append(Lin())
                continue
            if not v.integral():
                raise Unsupported(f"{where}: non-integer value")
            tk = (K.key(), clear.key(), v.key())
            if tk not in self.tables:
                self.tables[tk] = len(self.table_defs)
                self.table_defs.append((K, clear, v))
                self.table_src.append((l, h, len(res)))
            res.append(self.A("read", self.tables[tk], qx.key()))
        return tuple(res)

    def relu(self, gate, val):
        """relu(gate) * val"""
        g = gate.const()
        if g is not None:
            return Lin() if g <= 0 else Lin({a: c * g for a, c in val.t.items()})
        if set(gate.t) == {self.atom("pos")} and gate.t[self.atom("pos")] == 1.0 and len(val.t) == 1:   # avg * position = sum
            (a, c), = val.t.items()
            if self.atoms[a][0] == "avg":
                return Lin({self.atom("sum", self.atoms[a][1]): c})
        if not val.t:
            return Lin()
        return self.A("relu", gate.key(), val.key())

    def ffn(self, l, x):
        ns = self.m.neurons(l)
        hist = {}
        sym = []
        for g, v, o in ns:
            gl, vl = self.lin(g, x), self.lin(v, x)
            sym.append((gl, vl, o, g, v))
            if vl.const() == 1.0 and gl.t:
                b = gl.add(Lin({0: gl.t.get(0, 0.0)}), -1.0).key()
                hist[b] = hist.get(b, 0) + 1
        rom_in = max(hist, key=hist.get, default=None)
        rom_in = rom_in if rom_in is not None and hist[rom_in] >= 64 else None
        add, rom_cols, raw = {}, {}, None
        for gl, vl, o, g, v in sym:
            if rom_in is not None and vl.const() == 1.0 and gl.t and gl.t.get(0, 0.0) <= 0 \
                    and gl.add(Lin({0: gl.t.get(0, 0.0)}), -1.0).key() == rom_in:
                k = raw_knot(g, v, o)                      # the engine takes the ROM from the raw weights: both must agree
                if k is None or raw not in (None, k):
                    raise Unsupported("a ROM neuron is not a plain integer knot")
                raw = k
                for c in np.nonzero(o)[0]:
                    rom_cols[int(c)] = True
                continue
            r = self.relu(gl, vl)
            for c in np.nonzero(o)[0]:
                add[int(c)] = add.get(int(c), Lin()).add(r, float(o[c]))
        if rom_cols:
            if self.rom is not None:
                raise Unsupported("two ROM layers")
            self.rom = (l, Lin(dict(rom_in)), sorted(rom_cols))
            for c in rom_cols:
                add[c] = add.get(c, Lin()).add(self.A("rom", c))
        out = []
        for c in range(self.m.D):
            out.append(self.steps(x[c].add(add[c])) if c in add else x[c])
        return out

    def steps(self, f):
        """Rewrite first / second differences of relu in one integer gate as comparisons."""
        by = {}
        for a, c in f.t.items():
            d = self.atoms[a]
            if d[0] == "relu":
                g = dict(d[1])
                k = g.pop(0, 0.0)
                by.setdefault((tuple(sorted(g.items())), d[2]), {})[k] = c
        t = dict(f.t)
        out = Lin(t)
        for (g, v), ks in by.items():
            gate = Lin(dict(g))
            if not (gate.integral() and all(float(k).is_integer() for k in ks)):
                continue
            def drop(k, c, out, gate=gate, v=v):
                return out.add(Lin({self.atom("relu", gate.add(Lin({0: k} if k else {})).key(), v): 1.0}), -c)
            for k in sorted(ks):
                if all(q in ks for q in (k, k + 1, k + 2)) and ks[k] != 0 and ks[k + 1] == -2 * ks[k] and ks[k + 2] == ks[k]:
                    c = ks[k]
                    for q, w in ((k, c), (k + 1, -2 * c), (k + 2, c)):
                        out = drop(q, w, out)
                        ks[q] = 0
                    out = out.add(self.A("eq", gate.add(Lin({0: k + 1} if k + 1 else {})).key(), v), c)
            for k in sorted(ks):
                if ks.get(k) and ks.get(k + 1) == -ks[k]:
                    c = ks[k + 1]
                    out = drop(k + 1, c, drop(k, -c, out))
                    ks[k] = ks[k + 1] = 0
                    out = out.add(self.A("step", gate.add(Lin({0: k} if k else {})).key(), v), c)
        return out


# ------------------------------------------------------------------ specialisation and C output
INF = float("inf")


class Gen:
    """Writes the circuit as C. Everything is integer arithmetic on i64; the runtime (engine/fused.h, engine/tmk_cuda.cu)
    supplies the storage through the macros named in the generated header."""

    def __init__(self, c: Circuit, ops):
        self.c = c
        self.ops = ops                                   # [{rom atom: value}] one per known opcode
        self._rng = {}
        self.emb_cols = sorted(d[1] for d in c.atoms if d[0] == "emb")
        self.rom_cols = c.rom[2]
        self.split_tables()
        self.groups_of_scores()

    # ---- storage classes
    def split_tables(self):
        c, pos = self.c, self.c.atom("pos")
        self.hist, self.regs, self.maps, self.where = [], [], [], {}
        keys = {}
        self.own_key = set()
        for t, (K, C, V) in enumerate(c.table_defs):
            if K.key() == V.key():
                self.own_key.add(t)
        for t, (K, C, V) in enumerate(c.table_defs):
            if t in self.own_key:
                continue
            if K.t == {pos: 1.0} and not C.t:
                if any(c.atoms[a][0] != "emb" for a in V.t if a):
                    raise Unsupported("position-keyed value is not a token feature")
                self.where[t] = ("hist", len(self.hist), 0)
                self.hist.append(V)
            elif K.const() is not None:
                self.where[t] = ("reg", len(self.regs), 0)
                self.regs.append((C, V))
            else:
                g = keys.setdefault((K.key(), C.key()), len(self.maps))
                if g == len(self.maps):
                    self.maps.append((K, C, []))
                self.where[t] = ("map", g, len(self.maps[g][2]))
                self.maps[g][2].append(V)
        for V in self.hist:
            self.fits(V, 2**15)
        for _, _, Vs in self.maps:
            if len(Vs) == 1:
                self.fits(Vs[0], 2**31)
        # the memory table is the one whose reads are checked against their own address: eq(read(own key) - Q, read(value))
        self.mem = None
        for t in self.own_key:
            K, C, _ = c.table_defs[t]
            g = keys.get((K.key(), C.key()))
            if g is None or len(self.maps[g][2]) != 1 or self.mem is not None:
                raise Unsupported("self-keyed table without a single value")
            self.mem = g
        if self.mem is None:
            raise Unsupported("no memory table")

    def fits(self, f, bound):
        lo, hi = self.rng(f)
        if lo < -bound or hi >= bound:
            raise Unsupported(f"stored value outside +-{bound}")

    def start_writes(self):
        """State written by the first token. Its constant feature is 0, unlike every later token's, so it is not read off the
        symbolic forms but run through the weights: with one key per head, every lookup returns the token's own value."""
        m, D = self.c.m, self.c.m.D
        x, seen = self.c.emb[self.c.start].copy(), {}        # position, its square and the recency term are 0 at position 0
        for l in range(m.L):
            a = m.attn[l].reshape(4 * D, D)
            qkv = a[:3 * D] @ x
            for t, (tl, h, i) in enumerate(self.c.table_src):
                if tl == l:
                    seen[t] = (qkv[D + 2 * h] / 2, qkv[D + 2 * h + 1], qkv[2 * D + 2 * h + i])
            x = x + a[3 * D:] @ qkv[2 * D:]
            F = m.fi[l].shape[0] // 2
            x = x + m.fo[l] @ (np.maximum(m.fi[l][:F] @ x, 0) * (m.fi[l][F:] @ x))
        o, vals = [], {}
        for t, (kind, g, n) in sorted(self.where.items()):
            k, ky, v = seen[t]
            if abs(ky) < BIG:                                # live
                vals.setdefault((kind, g), {})[n] = (k, v)
        for (kind, g), ns in sorted(vals.items()):
            k, vs = self.num(ns[0][0]), ", ".join(self.num(ns[n][1]) for n in sorted(ns))
            o.append({"hist": f"TMK_HIST_PUT({g}, {vs});", "reg": f"TMK_REG_PUT({g}, {vs});", "map": f"TMK_PUT{len(ns)}({g}, {k}, {vs});"}[kind])
        return o

    # ---- constructors with folding under a substitution
    def rng(self, f):
        lo = hi = f.t.get(0, 0.0)
        for a, k in f.t.items():
            if a:
                l, h = self.arng(a)
                lo, hi = lo + min(k * l, k * h), hi + max(k * l, k * h)
        return lo, hi

    def arng(self, a):
        if a in self._rng:
            return self._rng[a]
        d = self.c.atoms[a]
        r = (-INF, INF)
        if d[0] == "emb":
            col = self.c.emb[:, d[1]]
            r = (float(col.min()), float(col.max()))
        elif d[0] == "pos":
            r = (0.0, INF)
        elif d[0] in ("step", "eq"):
            l, h = self.rng(Lin(dict(d[2])))
            r = (min(0.0, l), max(0.0, h))
        elif d[0] in ("read", "hit"):
            V = self.c.table_defs[d[1]][2]
            if all(x == 0 or self.c.atoms[x][0] == "emb" for x in V.t):
                l, h = self.rng(V)
                r = (min(0.0, l), max(0.0, h))
        self._rng[a] = r
        return r

    def sub(self, f, env):
        r = Lin()
        for a, k in f.t.items():
            r = r.add(self.ev(a, env), k)
        return self.c.steps(r)

    def ev(self, a, env):
        if a in env:
            return env[a]
        d = self.c.atoms[a]
        kind = d[0]
        if kind in ("relu", "step", "eq"):
            g, v = self.sub(Lin(dict(d[1])), env), self.sub(Lin(dict(d[2])), env)
            lo, hi = self.rng(g)
            hit = self.hit(g, v) if kind == "eq" else None
            if not v.t:
                r = Lin()
            elif hit is not None:
                r = hit
            elif kind == "relu":
                r = Lin() if hi <= 0 else Lin({x: k * lo for x, k in v.t.items()}) if lo == hi else self.c.A("relu", g.key(), v.key())
            elif kind == "step":
                r = Lin() if hi < 0 else v if lo >= 0 else self.c.A("step", g.key(), v.key())
            else:
                r = Lin() if hi < 0 or lo > 0 else v if lo == hi == 0 else self.c.A("eq", g.key(), v.key())
        elif kind == "read":
            r = self.c.A("read", d[1], self.sub(Lin(dict(d[2])), env).key())
        else:
            r = Lin({a: 1.0})
        env[a] = r
        return r

    def hit(self, g, v):
        """eq(read(own-key table, Q) - Q, read(value table, Q)) = value stored at exactly Q, else 0."""
        if len(v.t) != 1 or 1.0 not in v.t.values():
            return None
        d = self.c.atoms[next(iter(v.t))]
        if d[0] != "read":
            return None
        for s in (1.0, -1.0):
            for a, k in g.t.items():
                o = self.c.atoms[a]
                if k == s and o[0] == "read" and o[1] in self.own_key and o[2] == d[2] \
                        and g.add(Lin({a: 1.0}), -s).key() == Lin({x: -s * w for x, w in d[2]}).key():
                    K, C, _ = self.c.table_defs[o[1]]
                    K2, C2, _ = self.c.table_defs[d[1]]
                    if K.key() == K2.key() and C.key() == C2.key():
                        return self.c.A("hit", d[1], d[2])
        return None

    # ---- vocabulary scores: families k*n*Y - n^2 are solved in closed form
    def groups_of_scores(self):
        S, names, idx = self.c.scores, self.c.names, {n: i for i, n in enumerate(self.c.names)}
        sq = lambda n: Lin({0: -float(n * n)} if n else {})
        byte = [[idx[f"{b:02x}{q}"] for b in range(256)] for q in ("", "'")]
        out = [idx[f"out({chr(b)})" if 0x20 < b < 0x7F else f"out({b:02x})"] for b in range(256)]

        def slope(a, b):                                  # row(1) = row(0) + 2Y - 1
            f = S[b].add(S[a], -1.0).add(Lin({0: 1.0}))
            return Lin({x: k / 2 for x, k in f.t.items()})

        Y, Z, W = slope(byte[0][0], byte[0][1]), slope(byte[0][0], byte[1][0]), slope(out[0], out[1])
        for c in range(2):
            for b in range(256):
                if S[byte[c][b]].key() != S[byte[0][0]].add(Y, 2.0 * b).add(sq(b)).add(Z, 2.0 * c).add(sq(c)).key():
                    raise Unsupported("byte scores are not a quadratic family")
        for b in range(256):
            if S[out[b]].key() != S[out[0]].add(W, 2.0 * b).add(sq(b)).key():
                raise Unsupported("output scores are not a quadratic family")
        if not all(f.integral() for f in (Y, Z, W)):
            raise Unsupported("non-integer score slope")
        self.byte_ids, self.out_ids = byte, out
        self.byte, self.out = (S[byte[0][0]], Y, Z), (S[out[0]], W)
        fam = set(out) | set(byte[0]) | set(byte[1])
        self.single = [(i, S[i]) for i in range(len(names)) if i not in fam]

    # ---- C text
    @staticmethod
    def num(v):
        if not float(v).is_integer() or abs(v) >= 2**62:
            raise Unsupported(f"coefficient {v}")
        return f"{int(v)}LL" if abs(v) >= 2**31 else str(int(v))

    def expr(self, f):
        s = ""
        for a, k in sorted(f.t.items(), key=lambda x: (x[0] == 0, x[0])):
            sign = " - " if k < 0 else " + "
            k = abs(k)
            t = self.num(k) if a == 0 else self.ref(a) if k == 1 else f"{self.num(k)} * {self.ref(a)}"
            s += (sign if s else sign.strip() if sign == " - " else "") + t
        return s or "0"

    def ref(self, a):
        d = self.c.atoms[a]
        if d[0] == "pos":
            return "pos"
        if d[0] == "emb":
            return f"(i64)e[{self.emb_cols.index(d[1])}]"
        if d[0] == "rom":
            return f"(i64)r->v[{self.rom_cols.index(d[1])}]"
        return f"a{a}"

    def emit(self, f, st):
        """Make every atom of form f available."""
        for a in sorted(f.t):
            self.emit_atom(a, st)

    def emit_atom(self, a, st):
        if a == 0 or a in st["done"]:
            return
        d = self.c.atoms[a]
        if d[0] in ("pos", "emb"):
            return
        if d[0] == "rom":
            if not st["rom"]:
                raise Unsupported("cursor depends on the ROM")
            return
        if a in st["open"]:
            raise Unsupported("circuit is not acyclic")
        st["open"].add(a)
        o = st["out"]
        if d[0] in ("relu", "step", "eq"):
            g, v = Lin(dict(d[1])), Lin(dict(d[2]))
            self.emit(g, st)
            self.emit(v, st)
            t = {"relu": "TMK_RELU({g}, {v})", "step": "(({g}) >= 0 ? ({v}) : 0)", "eq": "(({g}) == 0 ? ({v}) : 0)"}[d[0]]
            o.append(f"TMK_LET a{a} = {t.format(g=self.expr(g), v=self.expr(v))};")
        elif d[0] == "sum":
            v = self.sub(Lin(dict(d[1])), st["env"])
            self.emit(v, st)
            i = self.sum_index(a)
            o.append(f"TMK_LET a{a} = (TMK_SUM({i}) += {self.expr(v)});")
        elif d[0] in ("read", "hit"):
            kind, g, n = self.where[d[1]]
            q = Lin(dict(d[2]))
            self.emit(q, st)
            self.emit_write((kind, g), st)
            q = self.expr(q)
            o.append(f"TMK_LET a{a} = " + {"hist": f"TMK_HIST({g}, {q})", "reg": f"TMK_REG({g})",
                                           "map": f"TMK_{d[0].upper()}({g}, {n}, {q})"}[kind] + ";")
        else:
            raise Unsupported(f"atom {d[0]} is live")
        st["done"].add(a)

    def emit_write(self, w, st):
        if w in st["writes"]:
            return
        if w in st["open"]:
            raise Unsupported("circuit is not acyclic")
        st["open"].add(w)
        kind, g = w
        o = st["out"]
        if kind == "hist":
            o.append(f"TMK_HIST_PUT({g}, {self.expr(self.sub(self.hist[g], st['env']))});")
        elif kind == "reg":
            C, V = (self.sub(f, st["env"]) for f in self.regs[g])
            self.emit(C, st)
            self.emit(V, st)
            o.append(f"if (({self.expr(C)}) == 0) TMK_REG_PUT({g}, {self.expr(V)});")
        else:
            K, C, Vs = self.maps[g]
            C = self.sub(C, st["env"])
            lo, hi = self.rng(C)
            if lo < 0 and st["known"]:                      # a known opcode: C must be a plain "not live" count
                raise Unsupported("clear term can be negative")
            if lo <= 0 <= hi:
                K, Vs = self.sub(K, st["env"]), [self.sub(V, st["env"]) for V in Vs]
                for f in (C, K, *Vs):
                    self.emit(f, st)
                o.append(f"if (({self.expr(C)}) == 0) TMK_PUT{len(Vs)}({g}, {self.expr(K)}, {', '.join(self.expr(V) for V in Vs)});")
        st["writes"].add(w)

    def sum_index(self, a):
        if a not in self.sums:
            self.sums.append(a)
        return self.sums.index(a)

    def body(self, env, pre, known=True):
        st = {"done": set(pre["done"]), "open": set(), "writes": set(pre["writes"]), "rom": True, "known": known, "env": env, "out": []}
        o = st["out"]
        for w in [("hist", i) for i in range(len(self.hist))] + [("reg", i) for i in range(len(self.regs))] + [("map", i) for i in range(len(self.maps))]:
            self.emit_write(w, st)
        for a in list(self.sums):
            self.emit_atom(a, st)
        best = {}
        for i, f in self.single:
            f = self.sub(f, env)
            k = Lin({a: c for a, c in f.t.items() if a}).key()
            cst = f.t.get(0, 0.0)
            if k not in best or cst > best[k][0]:
                best[k] = (cst, i, f)                      # same variable part: only the best constant (lowest id) can win
        cands = sorted(best.values(), key=lambda x: x[1])
        fs = [self.sub(f, env) for f in (*self.byte, *self.out)]
        los = [self.rng(f)[0] for _, _, f in cands]
        floor = max(los + [self.rng(fs[0])[0], self.rng(fs[3])[0]])     # base rows (n = 0) bound their family from below
        cands = [c for c in cands if self.rng(c[2])[1] >= floor]
        if any(i == self.c.start for _, i, _ in cands):
            raise Unsupported("start can be generated")
        o.append("i64 bs = -(1LL << 62), sc; int best = 0;")
        for _, i, f in cands:
            self.emit(f, st)
            o.append(f"sc = {self.expr(f)}; if (sc > bs) {{ bs = sc; best = {i}; }}")
        for f in fs:
            self.emit(f, st)
        o.append(f"{{ const i64 y = {self.expr(fs[1])}, n = y < 0 ? 0 : y > 255 ? 255 : y; const int z = ({self.expr(fs[2])}) >= 1; "
                 f"sc = {self.expr(fs[0])} + 2 * n * y - n * n + (z ? 2 * ({self.expr(fs[2])}) - 1 : 0); "
                 f"const int id = TMK_BYTE_ID(z, n); if (sc > bs || (sc == bs && id < best)) {{ bs = sc; best = id; }} }}")
        o.append(f"{{ const i64 y = {self.expr(fs[4])}, n = y < 0 ? 0 : y > 255 ? 255 : y; sc = {self.expr(fs[3])} + 2 * n * y - n * n; "
                 f"const int id = TMK_OUT_ID(n); if (sc > bs || (sc == bs && id < best)) {{ bs = sc; best = id; }} }}")
        o.append("return best;")
        return o

    def render(self, circuit_hash):
        c = self.c
        self.sums = []
        base = {}
        cursor = self.sub(c.rom[1], base)
        pre = {"done": set(), "open": set(), "writes": set(), "rom": False, "known": False, "env": base, "out": []}
        self.emit(cursor, pre)
        for a in range(len(c.atoms)):                        # every live running sum gets its slot before any variant is written
            if c.atoms[a][0] == "sum":
                self.sum_index(a)
        variants = [self.body(dict(env), pre) for env in self.ops] + [self.body({}, pre, known=False)]
        emb = [[int(x) for x in c.emb[i, self.emb_cols]] for i in range(c.m.V)]
        L = ["/* generated by tmk/fuse.py from the baked weights - do not edit */", "#pragma once",
             f'#define TMK_CIRCUIT_HASH "{circuit_hash}"', f"#define TMK_VOCAB {c.m.V}", f"#define TMK_NEMB {len(self.emb_cols)}",
             f"#define TMK_NROM {len(self.rom_cols)}", f"#define TMK_NSUM {len(self.sums)}", f"#define TMK_NHIST {len(self.hist)}",
             f"#define TMK_NREG {len(self.regs)}", f"#define TMK_NMAP {len(self.maps)}", f"#define TMK_MEM {self.mem}",
             f"#define TMK_START {c.start}", f"#define TMK_NOPS {len(self.ops)}", f"#define TMK_NOPCOLS {len(self.op_cols)}",
             f"TMK_CONST int TMK_MAP_VALS[TMK_NMAP] = {{{', '.join(str(len(m[2])) for m in self.maps)}}};",
             f"TMK_CONST int TMK_ROM_COLS[TMK_NROM] = {{{', '.join(map(str, self.rom_cols))}}};",
             f"TMK_CONST int TMK_OP_COLS[TMK_NOPCOLS] = {{{', '.join(str(self.rom_cols.index(x)) for x in self.op_cols)}}};",
             "TMK_CONST int TMK_OPS[TMK_NOPS][TMK_NOPCOLS] = {" + ", ".join(
                 "{" + ", ".join(self.num(env[c.atom("rom", x)].const()) for x in self.op_cols) + "}" for env in self.ops) + "};",
             "TMK_CONST short TMK_EMB[TMK_VOCAB][TMK_NEMB] = {" + ",".join("{" + ",".join(map(str, r)) + "}" for r in emb) + "};",
             "TMK_CONST short TMK_BYTE_IDS[2][256] = {" + ", ".join("{" + ",".join(map(str, r)) + "}" for r in self.byte_ids) + "};",
             "TMK_CONST short TMK_OUT_IDS[256] = {" + ",".join(map(str, self.out_ids)) + "};", "",
             "/* the position-keyed tables alone (rebuilding them from stored tokens) */",
             "#define TMK_CIRCUIT_HIST " + " ".join(f"TMK_HIST_PUT({i}, {self.expr(v)});" for i, v in enumerate(self.hist)), "",
             "/* first token of a session (only its state writes matter) */",
             "#define TMK_CIRCUIT_START " + " ".join(self.start_writes()), "",
             "/* one token: e = features of the token, pos = its position; evaluates to the next token id */",
             "#define TMK_CIRCUIT_STEP \\", *["    " + x + " \\" for x in pre["out"]],
             f"    TMK_FETCH({self.expr(cursor)}); \\", "    switch (r->op) { \\"]
        for i, b in enumerate(variants):
            L.append(f"    {'default' if i == len(self.ops) else f'case {i}'}: {{ \\")
            L += ["        " + x + " \\" for x in b]
            L.append("    } \\")
        L += ["    }", ""]
        return "\n".join(L)


def rom_table(c):
    """{rom column: int values per program counter}, from the knots of the model."""
    l, _, cols = c.rom
    m, lay = c.m, {}
    for g, v, o in m.neurons(l):
        one = [k for k in np.nonzero(v)[0]]
        if len(one) != 1 or v[one[0]] != 1.0:
            continue
        rest = [k for k in np.nonzero(g)[0] if k != one[0]]
        if len(rest) == 1 and g[rest[0]] == 1.0 and g[one[0]] <= 0:
            lay.setdefault(int(rest[0]), []).append((int(-g[one[0]]), o))
    knots = max(lay.values(), key=len)
    n = max(a for a, _ in knots) + 2
    d = np.zeros((n + 1, m.D))
    for a, o in knots:
        d[a + 1] += o                                        # slope change after a
    return {col: np.cumsum(np.cumsum(d[:, col]))[:n].astype(np.int64) for col in cols}


def opcode_variants(c):
    """The ROM columns that are a function of the opcode, and one environment {rom atom: value} per opcode in the program. Found
    from the weights: the two columns that occur together in the opcode gates, plus every column they determine."""
    rom = {c.atom("rom", col): v for col, v in rom_table(c).items()}
    pairs = {}
    for d in c.atoms:
        if d[0] in ("relu", "step"):
            k = tuple(a for a, _ in d[1] if a in rom)
            if len(k) == 2:
                pairs[k] = pairs.get(k, 0) + 1
    if not pairs:
        raise Unsupported("no opcode gates")
    xy = max(pairs, key=pairs.get)
    rows = list(zip(*(rom[a].tolist() for a in xy)))
    points = sorted(set(rows), key=rows.count, reverse=True)
    cols = list(xy)
    for a, v in rom.items():
        if a not in xy and len(set(zip(rows, v.tolist()))) == len(points):
            cols.append(a)
    first = {p: rows.index(p) for p in points}
    envs = [{a: (Lin({0: float(rom[a][i])}) if rom[a][i] else Lin()) for a in cols} for i in (first[p] for p in points)]
    return [c.atoms[a][1] for a in cols], envs


def generate(model, circuit_hash):
    c = Circuit(model)
    cols, envs = opcode_variants(c)
    g = Gen(c, envs)
    g.op_cols = cols
    return g.render(circuit_hash)


def describe(c):
    """Readable dump of the live circuit (debugging)."""
    live, order = set(), []

    def walk(t):
        for a, _ in t:
            if a and a not in live:
                live.add(a)
                d = c.atoms[a]
                for p in d[1:]:
                    if isinstance(p, tuple):
                        walk(p)
                if d[0] == "read":
                    for f in c.table_defs[d[1]]:
                        walk(f.key())
                order.append(a)

    for s in c.scores:
        walk(s.key())

    def s(t):
        return " ".join(f"{v:+g}*a{a}" if a else f"{v:+g}" for a, v in t) or "0"

    for a in order:
        d = c.atoms[a]
        print(f"a{a} =", d[0], *[f"[{s(p)}]" if isinstance(p, tuple) else p for p in d[1:]])
    for i, (K, C, V) in enumerate(c.table_defs):
        print(f"T{i}: K={s(K.key())} C={s(C.key())} V={s(V.key())}")
    kinds = {}
    for a in order:
        kinds[c.atoms[a][0]] = kinds.get(c.atoms[a][0], 0) + 1
    print(kinds, "rom", c.rom and (c.rom[0], s(c.rom[1].key()), c.rom[2]))


def main():
    import argparse

    ap = argparse.ArgumentParser(description="Compile the non-ROM weights of a baked model into tmk_circuit.h")
    ap.add_argument("model")
    ap.add_argument("--out")
    ap.add_argument("--hash", default="", help="output of tmk_engine MODEL --circuit-hash")
    ap.add_argument("--describe", action="store_true")
    a = ap.parse_args()
    if a.describe:
        return describe(Circuit(a.model))
    try:
        text = generate(a.model, a.hash)
    except Unsupported as e:
        sys.exit(f"tmk.fuse: {e}")
    with open(a.out, "w") as f:
        f.write(text)


if __name__ == "__main__":
    main()
