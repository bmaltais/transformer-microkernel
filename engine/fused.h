#pragma once
/*
 * fused.h - CPU runtime of the compiled circuit (Issue #8, tmk/fuse.py writes tmk_circuit.h from the baked weights).
 *
 * One token = TMK_CIRCUIT_STEP: straight-line integer code, specialised per opcode, with every hard-attention lookup as one
 * direct-indexed table access:
 *   hist[pos]   position-keyed heads (a token feature per position)
 *   reg         constant-key heads (latest live value)
 *   map[g][K]   address-keyed heads (stack, locals, call stack, RAM): value and position of the latest write to key K; a read
 *               of a key that was never written returns the nearest key (latest of two equally near), like the attention does.
 *               Keys outside the direct window go to an ordered map, so every integer key is exact.
 *   sum         averaging heads times position (running sums)
 *   rom[pc]     the cursor knots, the only program-dependent weights: rebuilt from the KnotBlock, also after a live splice
 * Turn snapshots are an undo log of overwritten map entries plus the few scalars.
 */
#include <climits>
#include <cstdint>
#include <cstring>
#include <map>
#include <new>
#include <vector>
#include "platform.h"

typedef long long i64;
#define TMK_CONST static constexpr
#define TMK_LET [[maybe_unused]] const i64
#include "tmk_circuit.h"

#define TMK_RELU(g, v) ((g) > 0 ? (g) * (v) : 0)
#define TMK_SUM(i) sum[i]
#define TMK_HIST(g, q) hist[g].p[(q) < 0 ? 0 : (q) > pos ? pos : (q)]
#define TMK_HIST_PUT(g, v) hist[g].p[pos] = (short)(v)
#define TMK_REG(g) reg[g]
#define TMK_REG_PUT(g, v) reg[g] = (v)
#define TMK_READ(g, n, q) read<g, n>(q)
#define TMK_HIT(g, n, q) hit<g, n>(q)
#define TMK_PUT1(g, k, v) put1<g>(k, v, (int)pos + 1)
#define TMK_PUT2(g, k, v, w) put2<g>(k, v, w, (int)pos + 1)
#define TMK_BYTE_ID(z, n) TMK_BYTE_IDS[z][n]
#define TMK_OUT_ID(n) TMK_OUT_IDS[n]
#define TMK_FETCH(c) const i64 cur = (c); const Rom* r = &rom[cur < 0 ? 0 : cur >= (i64)rom.size() ? rom.size() - 1 : (size_t)cur]

template <class T> struct Lazy {   // zero-filled array whose pages cost memory only once written
    T* p = nullptr; size_t n = 0;
    void init(size_t count) {
        n = count; void* q = plat::reserve(n * sizeof(T));
        if (!q) throw std::bad_alloc();
        p = (T*)q;
    }
    Lazy() = default;
    Lazy(const Lazy&) = delete;
    Lazy& operator=(const Lazy&) = delete;
    ~Lazy() { if (p) plat::release(p, n * sizeof(T)); }
};

struct Fused {
    struct Rom { i64 v[TMK_NROM]; int op; };
    struct E1 { int at; int v; };                 // at = position + 1 of the latest write, 0 = never written
    struct E2 { int at; i64 v[2]; };
    static constexpr size_t WINDOW[2] = {1u << 24, 1u << 20};          // RAM, everything else

    std::vector<Rom> rom;
    Lazy<short> hist[TMK_NHIST];
    i64 reg[TMK_NREG] = {}, sum[TMK_NSUM] = {};
    Lazy<E1> m1[TMK_NMAP]; Lazy<E2> m2[TMK_NMAP];
    std::map<i64, E2> outside[TMK_NMAP];
    i64 lo[TMK_NMAP], hi[TMK_NMAP];               // bounds of the keys ever written inside the window
    struct Rec { int g; i64 k; E2 old; };
    std::vector<Rec> log; bool armed = false; int arm_at = 0;   // only the first overwrite of an entry older than arm_at is logged
    struct { i64 reg[TMK_NREG], sum[TMK_NSUM]; } snap;

    explicit Fused(size_t max_tokens) {
        for (auto& h : hist) h.init(max_tokens);
        for (int g = 0; g < TMK_NMAP; g++) {
            size_t n = WINDOW[g != TMK_MEM];
            if (TMK_MAP_VALS[g] == 1) m1[g].init(n); else m2[g].init(n);
            lo[g] = LLONG_MAX; hi[g] = -1;
        }
    }

    // ---- ROM: piecewise-constant columns of the cursor from the knots (rows past the last knot stay constant)
    template <class KB> static bool make_rom(const KB& kb, std::vector<Rom>& out) {
        if (!kb.on || (int)kb.cols.size() != TMK_NROM || kb.a.empty()) return false;
        long long N = kb.a.back() + 2;
        if (N > (1 << 20) + 2) return false;                        // the engine's limit on program length
        int at[TMK_NROM];
        for (int i = 0; i < TMK_NROM; i++) {
            at[i] = -1;
            for (size_t c = 0; c < kb.cols.size(); c++) if (kb.cols[c] == TMK_ROM_COLS[i]) at[i] = (int)c;
            if (at[i] < 0 || kb.P1[(size_t)at[i] * (kb.K + 1) + kb.K] != 0) return false;
        }
        out.assign((size_t)N, Rom{});
        int m = 0;
        for (long long n = 0; n < N; n++) {
            while (m < kb.K && kb.a[m] <= n) m++;
            Rom& r = out[(size_t)n];
            for (int i = 0; i < TMK_NROM; i++) {
                size_t c = (size_t)at[i] * (kb.K + 1) + m;
                r.v[i] = n * kb.P1[c] - kb.P2[c];
            }
            r.op = -1;
            for (int o = 0; o < TMK_NOPS && r.op < 0; o++) {
                bool eq = true;
                for (int j = 0; j < TMK_NOPCOLS; j++) eq = eq && TMK_OPS[o][j] == r.v[TMK_OP_COLS[j]];
                if (eq) r.op = o;
            }
        }
        return true;
    }

    // ---- maps
    E2 load(int g, i64 k) const {
        E2 e{0, {0, 0}};
        if ((uint64_t)k < WINDOW[g != TMK_MEM]) {
            if (TMK_MAP_VALS[g] == 1) { e.at = m1[g].p[k].at; e.v[0] = m1[g].p[k].v; } else e = m2[g].p[k];
        } else { auto it = outside[g].find(k); if (it != outside[g].end()) e = it->second; }
        return e;
    }
    void store(int g, i64 k, const E2& e) {
        if ((uint64_t)k < WINDOW[g != TMK_MEM]) {
            if (TMK_MAP_VALS[g] == 1) { m1[g].p[k].at = e.at; m1[g].p[k].v = (int)e.v[0]; } else m2[g].p[k] = e;
            if (k < lo[g]) lo[g] = k;
            if (k > hi[g]) hi[g] = k;
        } else if (e.at) outside[g][k] = e;
        else outside[g].erase(k);
    }
    void keep(int g, i64 k) { E2 e = load(g, k); if (e.at <= arm_at) log.push_back({g, k, e}); }
    template <int g> inline void put1(i64 k, i64 v, int at) {
        if (__builtin_expect(armed, 0)) keep(g, k);
        if (__builtin_expect((uint64_t)k < WINDOW[g != TMK_MEM], 1)) {
            m1[g].p[k] = {at, (int)v};
            if (k < lo[g]) lo[g] = k;
            if (k > hi[g]) hi[g] = k;
        } else outside[g][k] = E2{at, {v, 0}};
    }
    template <int g> inline void put2(i64 k, i64 v0, i64 v1, int at) {
        if (__builtin_expect(armed, 0)) keep(g, k);
        if (__builtin_expect((uint64_t)k < WINDOW[g != TMK_MEM], 1)) {
            m2[g].p[k] = {at, {v0, v1}};
            if (k < lo[g]) lo[g] = k;
            if (k > hi[g]) hi[g] = k;
        } else outside[g][k] = E2{at, {v0, v1}};
    }
    template <int g, int n> inline i64 read(i64 q) const {
        if (__builtin_expect((uint64_t)q < WINDOW[g != TMK_MEM], 1)) {
            if constexpr (TMK_MAP_VALS[g] == 1) { const E1& e = m1[g].p[q]; if (__builtin_expect(e.at != 0, 1)) return e.v; }
            else { const E2& e = m2[g].p[q]; if (__builtin_expect(e.at != 0, 1)) return e.v[n]; }
        }
        return nearest(g, q).v[n];
    }
    template <int g, int n> inline i64 hit(i64 q) const {
        if (__builtin_expect((uint64_t)q < WINDOW[g != TMK_MEM], 1)) { const E1& e = m1[g].p[q]; return e.at ? e.v : 0; }
        E2 e = load(g, q);
        return e.at ? e.v[n] : 0;
    }
    __attribute__((noinline)) E2 nearest(int g, i64 q) const {
        E2 a{0, {0, 0}}, b{0, {0, 0}}; i64 ka = 0, kb = 0;        // nearest written key <= q and >= q
        auto below = [&](i64 k) { for (k = std::min(k, hi[g]); k >= lo[g]; k--) { E2 e = load(g, k); if (e.at) { a = e; ka = k; return; } } };
        auto above = [&](i64 k) { for (k = std::max(k, lo[g]); k <= hi[g]; k++) { E2 e = load(g, k); if (e.at) { b = e; kb = k; return; } } };
        if (hi[g] >= 0) { below(q); above(q); }
        auto it = outside[g].lower_bound(q);
        if (it != outside[g].end() && (!b.at || it->first < kb)) { b = it->second; kb = it->first; }
        it = outside[g].upper_bound(q);
        if (it != outside[g].begin()) { --it; if (!a.at || it->first > ka) { a = it->second; ka = it->first; } }
        if (!a.at) return b;
        if (!b.at) return a;
        i64 da = q - ka, db = kb - q;
        return da < db ? a : db < da ? b : a.at >= b.at ? a : b;
    }

    // ---- one token
    inline void start();
    inline int step(int token, i64 pos);

    void put_hist(int token, i64 pos) { const short* e = TMK_EMB[token]; (void)e; TMK_CIRCUIT_HIST }

    // ---- turn snapshots
    void arm(i64 pos) { log.clear(); armed = true; arm_at = (int)pos + 1; memcpy(snap.reg, reg, sizeof reg); memcpy(snap.sum, sum, sizeof sum); }
    void disarm() { armed = false; log.clear(); }
    void restore() {
        if (!armed) return;
        armed = false;
        for (size_t i = log.size(); i-- > 0;) store(log[i].g, log[i].k, log[i].old);
        armed = true; log.clear();
        memcpy(reg, snap.reg, sizeof reg); memcpy(sum, snap.sum, sizeof sum);
    }

    // ---- RAM (DMA)
    int peek(i64 addr) const { E2 e = load(TMK_MEM, addr); return e.at ? (int)(e.v[0] & 255) : 0; }
    // a poke in an armed turn (a host call) is undone with the turn: keep() logs what it overwrites, as a put does
    void poke(i64 addr, int byte, i64 pos) { if (armed) keep(TMK_MEM, addr); store(TMK_MEM, addr, E2{(int)pos + 1, {byte, 0}}); }
};

inline int Fused::step(int token, i64 pos) {
    const short* e = TMK_EMB[token];
    TMK_CIRCUIT_STEP
}
inline void Fused::start() {
    const i64 pos = 0;
    TMK_CIRCUIT_START
}
