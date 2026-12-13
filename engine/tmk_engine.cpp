/*
 * tmk_engine.cpp - sparse, multi-core inference engine for baked
 * transformer-vm weights (file format of transformer_vm.model.weights.save_weights).
 *
 * Derived from Percepta transformer-vm's transformer.cpp (Apache-2.0); uses its
 * hull2d_cht.h O(log n) hard-attention KV cache unchanged.
 *
 * Differences from upstream:
 *   - all projections are stored sparse (CSR); dead FFN neurons are dropped,
 *     so the ~11k-neuron Futamura "ROM" layer costs O(nnz) instead of O(F*D)
 *   - --threads N : split wide FFN layers across N threads (one session)
 *   - --jobs N    : run many independent sessions in parallel, sharing the
 *                   read-only weights in memory (one session per core)
 *
 *   - wait_input : with --program prog.txt the engine tracks the WASM cursor
 *                   from the generated tokens; after the kernel emits out(05)
 *                   ("wait for input"), the byte token of the next i32.store8
 *                   is replaced by the next host input byte. The byte goes into
 *                   the live KV/hull state; nothing is replayed.
 *   - --interactive: one live session; kernel output is streamed to stdout,
 *                   and when input is needed the engine writes 0x05 + a JSON
 *                   stats line, then blocks reading one line from stdin
 *                   (EOF = byte 0 = end of session). At halt: 0x04 + JSON.
 *   - --probe [--device cpu]: prints one JSON line about this machine (SIMD, CUDA device) and exits; cpu leaves the GPU alone.
 *   - --outputs-only : batch output files hold only the out(..) tokens, what decode_stdout needs (a full trace is megabytes).
 *   - --input FILE : non-interactive input bytes for wait_input (then 0).
 *   - fused circuit  (default when the engine was built with tmk_circuit.h and the model's non-ROM weights hash to
 *                   TMK_CIRCUIT_HASH; --no-fused disables): the same weights as straight-line integer code with
 *                   O(1) table lookups, see fused.h. '--circuit-hash' prints the model's hash and exits.
 *   - knot fast path (--no-fused; --no-fastpath = dense): cursor-ROM knot neurons
 *                   are evaluated with int64 prefix sums + a binary search.
 *   - DMA            : '\\x01peek <addr> <len>' reads kernel RAM (hex), '\\x01poke <file>' writes it, at a wait point and with
 *                   no token generated: the (address, byte) pairs go straight into the RAM attention head's table.
 *                   <file> = records of u32 addr, u32 len, bytes (little endian).
 *   - host call    : in --interactive, after the kernel emits out(06) at its own "i32.const 6; output" (vcall, kernel/microkernel.c) the engine
 *                   stops before the store8 that takes the answer, writes byte 0x06, and serves '\\x01peek' and '\\x01poke' (only these) until a line
 *                   that is not a meta command arrives (the host sends an empty one; EOF = no host): then the store8 gets byte 1 (0 at EOF).
 *                   It is not a turn boundary: no snapshot, no gen_mark, g_cancel, limits and waits untouched, the blocked time is not
 *                   counted, and a poke is logged in the armed turn, so a cancel or a limit undoes it with the turn. Batch sessions have no
 *                   host: the store gets 0 and no input byte is consumed. User output of 0x06 elsewhere goes to the host as SUB (0x1a).
 *   - mount checkpoint: '\\x01save <tag> <path>' stores the session at a wait point; --mount-checkpoint <tag> <path> resumes it.
 *   - watchdog     : --max-tokens/--timeout-ms (batch), --turn-max-tokens/--turn-timeout-ms or
 *                   '\\x01limit T MS' (interactive, per turn: abort = restore the turn's KV snapshot);
 *                   '\\x01restore' undoes the last armed turn. See "watchdog (Phase 3.5)" below.
 *   - live splice  : in --interactive, a stdin line '\\x01splice <record>' appends /
 *                   edits knot neurons in the running session (no replay);
 *                   '\\x01rollback' undoes the last splice. Reply: 0x01 + JSON.
 *
 * Usage: tmk_engine model.bin [--threads N] [--jobs N] [--max-gen N] [--stream]
 *                   [--program prog.txt [--interactive | --input FILE]]
 *                   in1.tok out1.trace [in2.tok out2.trace ...]
 * Each .tok file holds whitespace separated prompt tokens. Each output file
 * receives the full token sequence (prompt + generated). One JSON line per job
 * is printed to stdout.
 */
#include <algorithm>
#include <functional>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <csignal>
#include <cstring>
#include <fstream>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "platform.h"
#include "hull2d_cht.h"
#include "fast_head.h"
#ifdef TMK_FUSED
#include "fused.h"
#endif
#include "cuda_host.h"

using Clock = std::chrono::steady_clock;
static double secs(Clock::time_point a, Clock::time_point b) { return std::chrono::duration<double>(b - a).count(); }

struct CSR {
    std::vector<double> val; std::vector<int> col; std::vector<int> ptr; int rows = 0;
    void build(const double* d, int r, int c) {
        rows = r; ptr.assign(r + 1, 0); val.clear(); col.clear();
        for (int i = 0; i < r; i++) { ptr[i] = (int)val.size(); for (int j = 0; j < c; j++) { double v = d[(size_t)i * c + j]; if (v != 0.0) { val.push_back(v); col.push_back(j); } } }
        ptr[r] = (int)val.size();
    }
    inline double dot(int i, const double* x) const { double s = 0; for (int k = ptr[i]; k < ptr[i + 1]; k++) s += val[k] * x[col[k]]; return s; }
    inline void mv(const double* x, double* y) const { for (int i = 0; i < rows; i++) y[i] = dot(i, x); }
};

struct Neuron { int a0, a1, b0, b1, o0, o1; };  // ranges into nval/ncol arrays (gate a, value b, out column)

// Knot block (docs/phase3-spec.md 2.8): neurons relu(x[in] - a*x[one]) * x[one] with integer
// output weights S. Evaluated exactly with int64 prefix sums + one binary search per token.
struct KnotBlock {
    bool on = false; int in = -1, one = -1, K = 0;
    std::vector<long long> a;            // sorted knots
    std::vector<int> cols;               // output columns
    std::vector<long long> S, P1, P2;    // S[c*K+i], P1/P2[c*(K+1)+m]
};

struct SLayer {
    CSR qkv, out;
    std::vector<Neuron> nr;
    std::vector<double> nval; std::vector<int> ncol;
    KnotBlock kb;
    std::vector<Neuron> rest;            // nr minus the knot-block neurons (fast path)
};

static bool g_fastpath = true;
static std::string g_device = "auto";   // batch sessions on: cpu | cuda (libtmk_cuda.so) | auto (cuda only where it is faster)
static bool g_fused = true;   // compiled circuit (fused.h) when it was built from this model's non-ROM weights; --no-fused disables
// --snap (default on with the fast path; --no-snap disables): the cursor is an integer by construction (the hull
// average sum/count * count); its float residue d (|d| ~ 1e-12, growing with the PC) only feeds the d*slope term,
// which puts ~d*|dImm| (~1e-8) of noise on the immediate column -> memory/local addresses -> the LATEST tie-break
// of equal-address writes. Snapping d to 0 when |d| < 1e-6 makes every knot-block lookup an exact integer (== the
// reference interpreter). docs/phase3-spec.md 2.8.
static bool g_snap = true;

// returns (in_col, a) if neuron n is a knot relu(x[in] - a*x[one]) * x[one] with integer outputs
static bool knot_of(const SLayer& s, const Neuron& n, int one, int* in, long long* a) {
    if (n.b1 - n.b0 != 1 || s.ncol[n.b0] != one || s.nval[n.b0] != 1.0) return false;
    int g = -1; double off = 0;
    for (int k = n.a0; k < n.a1; k++) {
        if (s.ncol[k] == one) off = s.nval[k];
        else { if (g >= 0 || s.nval[k] != 1.0) return false; g = s.ncol[k]; }
    }
    if (g < 0 || off > 0 || off != std::floor(off) || -off > 1e9) return false;
    for (int k = n.o0; k < n.o1; k++) { double v = s.nval[k]; if (v != std::floor(v) || std::fabs(v) > 1e12) return false; }
    *in = g; *a = (long long)(-off);
    return true;
}

static void build_knots(SLayer& s) {
    s.kb = KnotBlock{}; s.rest = s.nr;
    if (!g_fastpath || s.nr.size() < 64) return;
    std::unordered_map<int, int> vc;  // value column histogram
    for (auto& n : s.nr) if (n.b1 - n.b0 == 1) vc[s.ncol[n.b0]]++;
    int one = -1, best = 0; for (auto& kv : vc) if (kv.second > best) { best = kv.second; one = kv.first; }
    if (one < 0) return;
    std::unordered_map<int, int> inc;
    for (auto& n : s.nr) { int in; long long a; if (knot_of(s, n, one, &in, &a)) inc[in]++; }
    int in_col = -1; best = 0; for (auto& kv : inc) if (kv.second > best) { best = kv.second; in_col = kv.first; }
    if (best < 64) return;
    std::vector<std::pair<long long, int>> ks; std::vector<Neuron> rest;
    std::vector<int> colmap(64, -1); std::vector<int> cols;
    for (size_t j = 0; j < s.nr.size(); j++) {
        const Neuron& n = s.nr[j]; int in; long long a;
        if (knot_of(s, n, one, &in, &a) && in == in_col) {
            ks.push_back({a, (int)j});
            for (int k = n.o0; k < n.o1; k++) { int c = s.ncol[k]; if (c >= (int)colmap.size()) colmap.resize(c + 1, -1); if (colmap[c] < 0) { colmap[c] = (int)cols.size(); cols.push_back(c); } }
        } else rest.push_back(n);
    }
    std::sort(ks.begin(), ks.end());
    KnotBlock& kb = s.kb; kb.in = in_col; kb.one = one; kb.cols = cols;
    for (auto& p : ks) if (kb.a.empty() || kb.a.back() != p.first) kb.a.push_back(p.first);
    int K = kb.K = (int)kb.a.size(), C = (int)cols.size();
    kb.S.assign((size_t)C * K, 0);
    for (auto& p : ks) {
        int i = (int)(std::lower_bound(kb.a.begin(), kb.a.end(), p.first) - kb.a.begin());
        const Neuron& n = s.nr[p.second];
        for (int k = n.o0; k < n.o1; k++) kb.S[(size_t)colmap[s.ncol[k]] * K + i] += (long long)s.nval[k];
    }
    kb.P1.assign((size_t)C * (K + 1), 0); kb.P2.assign((size_t)C * (K + 1), 0);
    for (int c = 0; c < C; c++) for (int i = 0; i < K; i++) {
        long long v = kb.S[(size_t)c * K + i];
        kb.P1[(size_t)c * (K + 1) + i + 1] = kb.P1[(size_t)c * (K + 1) + i] + v;
        kb.P2[(size_t)c * (K + 1) + i + 1] = kb.P2[(size_t)c * (K + 1) + i] + v * kb.a[i];
    }
    s.rest = rest; kb.on = true;
}

// fast path: adds the knot block's output to fo; false -> caller must use the dense path for this token
static inline bool eval_knots(const KnotBlock& kb, const double* x, double* fo) {
    if (x[kb.one] != 1.0) return false;
    double xv = x[kb.in];
    if (!(std::fabs(xv) < 1e15)) return false;
    long long n = std::llround(xv); double d = xv - (double)n;
    if (g_snap && std::fabs(d) < 1e-6) d = 0.0;
    int K = kb.K;
    int m = (int)(std::upper_bound(kb.a.begin(), kb.a.end(), n) - kb.a.begin());
    bool sub = d < 0 && m > 0 && kb.a[m - 1] == n;      // knot at n: relu(d) = 0 for d < 0
    for (size_t c = 0; c < kb.cols.size(); c++) {
        long long p1 = kb.P1[c * (K + 1) + m], p2 = kb.P2[c * (K + 1) + m];
        double v = (double)(n * p1 - p2) + d * (double)p1;
        if (sub) v -= d * (double)kb.S[c * K + m - 1];
        fo[kb.cols[c]] += v;
    }
    return true;
}

struct Model {
    int V, D, L, H, F, stop;
    std::vector<std::string> name;
    std::unordered_map<std::string, int> id;
    std::vector<double> emb;
    std::vector<SLayer> ly;
    CSR head;
    // head transposed (CSC): per column (ascending) the (row, val) entries; scores accumulate per row in ascending
    // column order from 0.0, i.e. the same additions in the same order as CSR::dot (bit-identical scores). Columns
    // with x == 0 are skipped: that only drops +-0 terms, which cannot change a '>' comparison.
    std::vector<int> hc_ptr, hc_row; std::vector<double> hc_val;
    std::vector<std::vector<TieBreak>> head_tb;
    long nnz = 0;
};

static void load(Model& m, const char* path) {
    FILE* f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(1); }
    int32_t h[6];
    if (fread(h, 4, 6, f) != 6) { fprintf(stderr, "bad header\n"); exit(1); }
    m.V = h[0]; m.D = h[1]; m.L = h[2]; m.H = h[3]; m.F = h[4]; m.stop = h[5];
    if (m.V < 1 || m.V > 65536) { fprintf(stderr, "%s: a vocabulary of %d tokens is not supported\n", path, m.V); exit(1); }
    m.name.resize(m.V);
    for (int i = 0; i < m.V; i++) { uint32_t n; if (fread(&n, 4, 1, f) != 1) exit(1); m.name[i].resize(n); if (fread(&m.name[i][0], 1, n, f) != n) exit(1); m.id[m.name[i]] = i; }
    int D = m.D, L = m.L, F = m.F, V = m.V;
    size_t per = (size_t)3 * D * D + (size_t)D * D + (size_t)2 * F * D + (size_t)D * F;
    std::vector<double> buf(per);
    m.emb.resize((size_t)V * D);
    if (fread(m.emb.data(), 8, m.emb.size(), f) != m.emb.size()) { fprintf(stderr, "truncated\n"); exit(1); }
    for (int i = 0; i < V * D; i++) if (m.emb[i] != 0) m.nnz++;
    m.ly.resize(L);
    for (int l = 0; l < L; l++) {
        if (fread(buf.data(), 8, per, f) != per) { fprintf(stderr, "truncated\n"); exit(1); }
        const double* p = buf.data();
        auto& s = m.ly[l];
        s.qkv.build(p, 3 * D, D); p += 3 * D * D;
        s.out.build(p, D, D); p += D * D;
        const double* fi = p; p += (size_t)2 * F * D;
        const double* fo = p;
        m.nnz += s.qkv.val.size() + s.out.val.size();
        for (int j = 0; j < F; j++) {
            Neuron n{};
            n.a0 = (int)s.nval.size();
            for (int c = 0; c < D; c++) { double v = fi[(size_t)j * D + c]; if (v != 0) { s.nval.push_back(v); s.ncol.push_back(c); } }
            n.a1 = n.b0 = (int)s.nval.size();
            for (int c = 0; c < D; c++) { double v = fi[(size_t)(F + j) * D + c]; if (v != 0) { s.nval.push_back(v); s.ncol.push_back(c); } }
            n.b1 = n.o0 = (int)s.nval.size();
            for (int r = 0; r < D; r++) { double v = fo[(size_t)r * F + j]; if (v != 0) { s.nval.push_back(v); s.ncol.push_back(r); } }
            n.o1 = (int)s.nval.size();
            if (n.a1 == n.a0 || n.b1 == n.b0 || n.o1 == n.o0) { s.nval.resize(n.a0); s.ncol.resize(n.a0); continue; }
            s.nr.push_back(n);
        }
        m.nnz += s.nval.size();
    }
    std::vector<double> hd((size_t)V * D);
    if (fread(hd.data(), 8, hd.size(), f) != hd.size()) { fprintf(stderr, "truncated\n"); exit(1); }
    m.head.build(hd.data(), V, D);
    m.hc_ptr.assign(D + 1, 0);
    for (int c = 0; c < D; c++) { m.hc_ptr[c] = (int)m.hc_row.size(); for (int r = 0; r < V; r++) { double v = hd[(size_t)r * D + c]; if (v != 0.0) { m.hc_row.push_back(r); m.hc_val.push_back(v); } } }
    m.hc_ptr[D] = (int)m.hc_row.size();
    m.nnz += m.head.val.size();
    int32_t has_erase = 0;
    if (fread(&has_erase, 4, 1, f) == 1 && has_erase) {   // erase lists: not needed at inference (baked into weights)
        for (int l = 0; l < L; l++) for (int t = 0; t < 2; t++) { int32_t n; if (fread(&n, 4, 1, f) != 1) exit(1); std::vector<int32_t> tmp(n); if (n && fread(tmp.data(), 4, n, f) != (size_t)n) exit(1); }
    }
    int32_t has_tb = 0;
    if (fread(&has_tb, 4, 1, f) == 1 && has_tb) {
        m.head_tb.assign(L, std::vector<TieBreak>(m.H, TieBreak::AVERAGE));
        for (int l = 0; l < L; l++) for (int hh = 0; hh < m.H; hh++) { int32_t v; if (fread(&v, 4, 1, f) != 1) exit(1); m.head_tb[l][hh] = v == 1 ? TieBreak::LATEST : TieBreak::AVERAGE; }
    }
    fclose(f);
}

// ---------------------------------------------------------------- intra-session thread pool
struct Pool {
    int n = 1;
    std::vector<std::thread> th;
    std::atomic<int> gen{0}, done{0};
    std::atomic<bool> quit{false};
    const SLayer* layer = nullptr; const std::vector<Neuron>* list = nullptr; const double* x = nullptr; int D = 0;
    std::vector<std::vector<double>> part;
    std::vector<int> cut;  // neuron ranges per worker

    void work(int w) {
        const SLayer& s = *layer;
        double* o = part[w].data();
        std::fill(o, o + D, 0.0);
        const double* nv = s.nval.data(); const int* nc = s.ncol.data();
        for (int j = cut[w]; j < cut[w + 1]; j++) {
            const Neuron& n = (*list)[j];
            double a = 0; for (int k = n.a0; k < n.a1; k++) a += nv[k] * x[nc[k]];
            if (a <= 0) continue;
            double b = 0; for (int k = n.b0; k < n.b1; k++) b += nv[k] * x[nc[k]];
            double g = a * b;
            if (g == 0) continue;
            for (int k = n.o0; k < n.o1; k++) o[nc[k]] += g * nv[k];
        }
    }
    void start(int nthreads, int d) {
        n = nthreads; D = d; part.assign(n, std::vector<double>(d));
        for (int w = 1; w < n; w++) th.emplace_back([this, w] {
            int seen = 0;
            while (true) {
                int g;
                while ((g = gen.load(std::memory_order_acquire)) == seen) { if (quit.load()) return; }
                if (quit.load()) return;      // stop() also bumps gen: that wake-up carries no work
                seen = g;
                work(w);
                done.fetch_add(1, std::memory_order_acq_rel);
            }
        });
    }
    void run(const SLayer* l, const std::vector<Neuron>* lst, const double* xx) {
        layer = l; list = lst; x = xx;
        int N = (int)lst->size();
        cut.resize(n + 1);
        for (int w = 0; w <= n; w++) cut[w] = (int)((long)N * w / n);
        done.store(0);
        gen.fetch_add(1, std::memory_order_acq_rel);
        work(0);
        while (done.load(std::memory_order_acquire) != n - 1) {}
    }
    void stop() { quit = true; gen.fetch_add(1); for (auto& t : th) t.join(); }
};

// ---------------------------------------------------------------- wait_input / cursor tracking
struct Tok { int adv = 0; bool jump = false; int byte = -1; int out = -1; };
struct LiveIO {
    std::vector<char> store8;   // per program counter: opcode is i32.store8
    std::vector<char> wait_pc;  // per program counter: 1 = the "i32.const 5; output" of getc_in (wait_input), 2 = the "i32.const 6; output" of vcall (a host call); only these signal
    std::vector<Tok> tk;        // per vocab id
    std::vector<int> byte_id;   // byte value -> token id ("xx")
    bool interactive = false;
    std::string input;          // pending input bytes (non-interactive: whole stream)
    std::vector<std::string> ops; std::vector<uint32_t> imms;  // the lowered program (for live splices)
    size_t in_pos = 0;
    long waits = 0, injected = 0;
};

static char wait_kind(const std::vector<std::string>& ops, const std::vector<uint32_t>& imms, size_t pc) {
    if (pc == 0 || ops[pc] != "output" || ops[pc - 1] != "i32.const") return 0;
    return imms[pc - 1] == 5 ? 1 : imms[pc - 1] == 6 ? 2 : 0;
}

static void load_program_ops(LiveIO& io, const char* path) {
    std::ifstream f(path, std::ios::binary); std::string t; bool in = false; int k = 0;
    std::vector<std::string> ops; std::vector<uint32_t> imms; uint32_t imm = 0;
    while (f >> t) {
        if (!in) { if (t == "{") in = true; continue; }
        if (t == "}") break;
        if (k % 5 == 0) { ops.push_back(t); imm = 0; }
        else { imm |= (uint32_t)strtoul(t.c_str(), nullptr, 16) << (8 * (k % 5 - 1)); if (k % 5 == 4) imms.push_back(imm); }
        k++;
    }
    for (size_t pc = 0; pc < ops.size(); pc++) {
        io.store8.push_back(ops[pc] == "i32.store8");
        io.wait_pc.push_back(wait_kind(ops, imms, pc));
    }
    io.ops = ops; io.imms = imms;
}

// ---------------------------------------------------------------- live splice (docs/phase3-spec.md 2.10)
// Record (text, written by tmk/splice.py write_record):
//   TMKSPLICE 1 gen G base_n N_old new_n N_new
//   ins <pc> <op> <b0> <b1> <b2> <b3>          appended or mutated instruction
//   knot <layer> <in> <one> <a> <n> (<col> <w>)*n   set the output row of knot relu(x[in] - a*x[one])
// Only applied while the session is blocked in wait_input, so no instruction is in flight.
struct Undo { int gen = 0; std::vector<std::pair<int, SLayer>> layers; std::vector<char> store8, wait_pc; std::vector<std::string> ops; std::vector<uint32_t> imms; };

// ---- SHA-256 (M2: the record names the base program by digest, not just its length)
static std::string sha256_hex(const std::string& msg) {
    static const uint32_t K[64] = {0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
    uint32_t h[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    std::string m = msg; uint64_t bits = (uint64_t)msg.size() * 8;
    m.push_back((char)0x80); while (m.size() % 64 != 56) m.push_back(0);
    for (int i = 7; i >= 0; i--) m.push_back((char)((bits >> (8 * i)) & 0xff));
    auto rr = [](uint32_t x, int n) { return (x >> n) | (x << (32 - n)); };
    for (size_t off = 0; off < m.size(); off += 64) {
        uint32_t w[64];
        for (int i = 0; i < 16; i++) w[i] = ((uint32_t)(unsigned char)m[off + 4 * i] << 24) | ((uint32_t)(unsigned char)m[off + 4 * i + 1] << 16) | ((uint32_t)(unsigned char)m[off + 4 * i + 2] << 8) | (uint32_t)(unsigned char)m[off + 4 * i + 3];
        for (int i = 16; i < 64; i++) { uint32_t s0 = rr(w[i-15],7) ^ rr(w[i-15],18) ^ (w[i-15] >> 3), s1 = rr(w[i-2],17) ^ rr(w[i-2],19) ^ (w[i-2] >> 10); w[i] = w[i-16] + s0 + w[i-7] + s1; }
        uint32_t a=h[0],b=h[1],c=h[2],d=h[3],e=h[4],f=h[5],g=h[6],hh=h[7];
        for (int i = 0; i < 64; i++) { uint32_t S1 = rr(e,6)^rr(e,11)^rr(e,25), ch = (e&f)^((~e)&g), t1 = hh+S1+ch+K[i]+w[i], S0 = rr(a,2)^rr(a,13)^rr(a,22), mj = (a&b)^(a&c)^(b&c), t2 = S0+mj; hh=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2; }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=hh;
    }
    char out[65]; for (int i = 0; i < 8; i++) snprintf(out + 8 * i, 9, "%08x", h[i]);
    return std::string(out, 64);
}
static std::string program_sha(const LiveIO& io) {
    std::string s; char b[16];
    for (size_t i = 0; i < io.ops.size(); i++) { s += io.ops[i]; snprintf(b, sizeof b, " %08x\n", io.imms[i]); s += b; }
    return sha256_hex(s);
}
static std::string json_escape(const std::string& in) {
    std::string o;
    for (unsigned char c : in) {
        if (c == '"' || c == '\\') { o.push_back('\\'); o.push_back((char)c); }
        else if (c < 0x20 || c >= 0x7f) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o.push_back((char)c);
    }
    return o;
}

// Parsed record (M3: the whole record is parsed + validated before any state is mutated)
struct RecIns { int pc; std::string op; uint32_t imm; };
struct RecKnot { int l, in, one; long long a; std::vector<std::pair<int, double>> outs; };

static bool apply_splice(Model& m, LiveIO& io, const std::string& path, Undo& u, std::string& why, int* gen_out, long* knots_out) {
    std::ifstream f(path, std::ios::binary); std::string tag;
    if (!f) { why = "cannot open record"; return false; }
    if (!(f >> tag) || tag != "TMKSPLICE") { why = "bad record"; return false; }
    int ver = 0, gen = 0, base_n = 0, new_n = 0; long n_ins = -1, n_knot = -1; std::string k1, k2, k3, k4, k5, k6, sha;
    f >> ver >> k1 >> gen >> k2 >> base_n >> k3 >> new_n >> k4 >> sha >> k5 >> n_ins >> k6 >> n_knot;
    if (!f || ver != 2 || k1 != "gen" || k2 != "base_n" || k3 != "new_n" || k4 != "base_sha" || k5 != "n_ins" || k6 != "n_knot") { why = "bad header (need TMKSPLICE 2)"; return false; }
    if (base_n != (int)io.ops.size()) { why = "stale base: engine has " + std::to_string(io.ops.size()) + " instructions"; return false; }
    if (new_n < base_n || new_n > (1 << 20)) { why = "bad new_n"; return false; }
    if (n_ins < 0 || n_knot < 0 || n_ins > (1 << 20) || n_knot > (1 << 20)) { why = "bad counts"; return false; }
    std::string have = program_sha(io);
    if (sha != have) { why = "base program sha256 mismatch (engine " + have.substr(0, 12) + ", record " + sha.substr(0, 12) + ")"; return false; }
    std::vector<RecIns> ins; std::vector<RecKnot> knots;
    std::vector<char> seen(new_n, 0);
    std::string t; bool end = false;
    while (f >> t) {
        if (t == "END") { end = true; break; }
        if (t == "ins") {
            RecIns r; long pc; long b[4];
            f >> pc >> r.op >> b[0] >> b[1] >> b[2] >> b[3];
            if (!f || pc < 0 || pc >= new_n) { why = "bad ins"; return false; }
            for (int j = 0; j < 4; j++) if (b[j] < 0 || b[j] > 255) { why = "bad ins byte"; return false; }
            r.pc = (int)pc; r.imm = (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
            if (pc >= base_n) seen[pc] = 1;
            ins.push_back(r);
        } else if (t == "knot") {
            RecKnot r; long n;
            f >> r.l >> r.in >> r.one >> r.a >> n;
            if (!f || r.l < 0 || r.l >= m.L || n < 0 || n > m.D) { why = "bad knot"; return false; }
            if (r.in < 0 || r.in >= m.D || r.one < 0 || r.one >= m.D || r.in == r.one) { why = "knot column out of range"; return false; }
            if (r.a < 0 || r.a > (1LL << 30)) { why = "bad knot offset"; return false; }
            r.outs.resize(n);
            for (auto& o : r.outs) f >> o.first >> o.second;
            if (!f) { why = "bad knot outs"; return false; }
            for (auto& o : r.outs) {
                if (o.first < 0 || o.first >= m.D) { why = "knot output column out of range"; return false; }
                if (!std::isfinite(o.second) || o.second != std::floor(o.second)) { why = "non-integer knot output"; return false; }
            }
            knots.push_back(std::move(r));
        } else { why = "unknown record line " + t; return false; }
    }
    if (!end) { why = "truncated record (no END trailer)"; return false; }
    if ((long)ins.size() != n_ins || (long)knots.size() != n_knot) { why = "record counts do not match header"; return false; }
    for (int pc = base_n; pc < new_n; pc++) if (!seen[pc]) { why = "appended pc " + std::to_string(pc) + " missing"; return false; }
    // ---- mutate (only now); bad_alloc is caught by the caller, which restores the Undo
    u.gen = gen; u.store8 = io.store8; u.wait_pc = io.wait_pc; u.ops = io.ops; u.imms = io.imms;
    std::vector<int> saved(m.L, 0);
    io.ops.resize(new_n); io.imms.resize(new_n);
    for (auto& r : ins) { io.ops[r.pc] = r.op; io.imms[r.pc] = r.imm; }
    long nk = 0;
    for (auto& r : knots) {
        SLayer& s = m.ly[r.l];
        if (!saved[r.l]) { u.layers.push_back({r.l, s}); saved[r.l] = 1; }
        // M1: every neuron of this knot (unmerged files hold two per a) -> first gets the row, the rest are emptied
        std::vector<int> idx;
        for (size_t j = 0; j < s.nr.size(); j++) { int ii; long long aa; if (knot_of(s, s.nr[j], r.one, &ii, &aa) && ii == r.in && aa == r.a) idx.push_back((int)j); }
        if (idx.empty()) {   // dead / new knot (also into an empty layer): append gate (column ascending) + value
            Neuron nn{};
            nn.a0 = (int)s.nval.size();
            std::vector<std::pair<int, double>> g = {{r.in, 1.0}};
            if (r.a != 0) g.push_back({r.one, -(double)r.a});
            std::sort(g.begin(), g.end());
            for (auto& e : g) { s.ncol.push_back(e.first); s.nval.push_back(e.second); }
            nn.a1 = nn.b0 = (int)s.nval.size();
            s.ncol.push_back(r.one); s.nval.push_back(1.0);
            nn.b1 = nn.o0 = nn.o1 = (int)s.nval.size();
            s.nr.push_back(nn); idx.push_back((int)s.nr.size() - 1);
        }
        auto outs = r.outs;
        std::sort(outs.begin(), outs.end());
        Neuron& nn = s.nr[idx[0]];
        nn.o0 = (int)s.nval.size();
        for (auto& o : outs) if (o.second != 0) { s.ncol.push_back(o.first); s.nval.push_back(o.second); }
        nn.o1 = (int)s.nval.size();
        for (size_t q = 1; q < idx.size(); q++) s.nr[idx[q]].o1 = s.nr[idx[q]].o0;
        // drop neurons whose output became empty (removed knots / emptied duplicates)
        nk++;
    }
    for (int l = 0; l < m.L; l++) if (saved[l]) {
        SLayer& s = m.ly[l];
        std::vector<Neuron> keep; keep.reserve(s.nr.size());
        for (auto& n : s.nr) if (n.o1 > n.o0) keep.push_back(n);
        s.nr.swap(keep);
    }
    io.store8.assign(new_n, 0); io.wait_pc.assign(new_n, 0);
    for (int pc = 0; pc < new_n; pc++) {
        io.store8[pc] = io.ops[pc] == "i32.store8";
        io.wait_pc[pc] = wait_kind(io.ops, io.imms, (size_t)pc);
    }
    for (int l = 0; l < m.L; l++) if (saved[l]) build_knots(m.ly[l]);
    *gen_out = gen; *knots_out = nk;
    return true;
}

static void undo_splice(Model& m, LiveIO& io, Undo& u) {
    for (auto& p : u.layers) m.ly[p.first] = p.second;
    io.store8 = u.store8; io.wait_pc = u.wait_pc; io.ops = u.ops; io.imms = u.imms;
}

static void classify(LiveIO& io, const Model& m) {
    io.tk.assign(m.V, Tok{}); io.byte_id.assign(256, -1);
    for (int i = 0; i < m.V; i++) {
        const std::string& n = m.name[i]; Tok& t = io.tk[i];
        if (n.compare(0, 7, "commit(") == 0) { t.adv = 1; t.jump = n.find("bt=1") != std::string::npos; }
        else if (n.compare(0, 4, "out(") == 0) { t.adv = 1; t.out = n.size() == 6 ? (unsigned char)n[4] : (int)strtol(n.substr(4, 2).c_str(), nullptr, 16); }
        else if (n == "call_commit" || n == "return_commit") { t.adv = 1; t.jump = true; }
        else if (n.size() == 1) t.byte = (unsigned char)n[0];
        else if ((n.size() == 2 || (n.size() == 3 && n[2] == '\'')) && isxdigit((unsigned char)n[0]) && isxdigit((unsigned char)n[1])) {
            t.byte = (int)strtol(n.substr(0, 2).c_str(), nullptr, 16);
            if (n.size() == 2) io.byte_id[t.byte] = i;
        }
    }
}

// ---------------------------------------------------------------- one session
struct Result { int prompt = 0, generated = 0; double seconds = 0; bool halted = false; const char* aborted = nullptr; };

static std::vector<Undo> g_undo;

// ---------------------------------------------------------------- watchdog (Phase 3.5)
// Batch: --max-tokens (alias of --max-gen) and --timeout-ms abort the session (halted=false, "aborted" in the job JSON,
// exit 2). Interactive: a per-turn budget (--turn-max-tokens / --turn-timeout-ms, or the meta command
// '\x01limit <tokens> <ms>', 0 = off). When armed, the live KV/hull state is snapshotted when a line is read; a turn
// that exceeds its budget is aborted by restoring that snapshot (the line never happened), and the engine blocks for
// input again with 0x05 + JSON {"aborted": "max_tokens"|"timeout", ...}. '\x01restore' rolls the last armed turn
// back the same way on request (atomic undo of a validation turn, e.g. a failed POST after a live splice).
static long g_timeout_ms = 0, g_turn_max_tokens = 0, g_turn_timeout_ms = 0;
// Cancel (--interactive only): SIGUSR1 (CTRL_BREAK_EVENT on Windows, see platform.h) sets g_cancel; an armed turn that sees it aborts with reason "cancelled", exactly like a
// budget abort (snapshot restored). The flag is cleared whenever a line is read, so a signal that arrives while blocked on stdin
// (SA_RESTART: the read is not disturbed) or after the previous turn ended never hits the next line. An unarmed turn has no
// snapshot to go back to, so it ignores the signal. A cancel that lands before the line is armed is lost here; the host re-sends
// while its turn is running (LiveShell.cancel).
static volatile sig_atomic_t g_cancel = 0;
struct TurnSnap {
    bool valid = false; size_t pos = 0, ids_n = 0; int seq = 0, generated = 0; long cursor = 0; bool at_start = false; int awaiting = 0;
    uint32_t last4[4] = {0, 0, 0, 0};
};

// ---------------------------------------------------------------- RAM head (DMA)
// The RAM lookup is the one LATEST head that also stores its own key (value column j = the write address K, key x = 2K), so a
// read can tell a hit from the nearest address. v[1 - j] is the byte.
struct RamHead { int l = -1, h = -1, j = 0; };
static RamHead find_ram(const Model& m) {
    RamHead r; int found = 0, D = m.D;
    auto row = [&](const CSR& c, int i, double k) { std::vector<std::pair<int, double>> v; for (int q = c.ptr[i]; q < c.ptr[i + 1]; q++) v.push_back({c.col[q], c.val[q] * k}); return v; };
    for (int l = 0; l < m.L; l++) for (int h = 0; h < m.H; h++) {
        if (m.head_tb.empty() || m.head_tb[l][h] != TieBreak::LATEST) continue;
        const CSR& c = m.ly[l].qkv; int kx = D + 2 * h, v = 2 * D + 2 * h;
        if (c.ptr[v] == c.ptr[v + 1] || c.ptr[v + 1] == c.ptr[v + 2]) continue;
        for (int j = 0; j < 2; j++) if (row(c, kx, 1.0) == row(c, v + j, 2.0)) { r.l = l; r.h = h; r.j = j; found++; }
    }
    return found == 1 ? r : RamHead{};
}
static int ram_peek(const FastHead& hd, const RamHead& r, long long addr) {
    double q[2] = {(double)addr, 1.0}, o[2] = {0, 0};
    if (!hd.query(q, TieBreak::LATEST, o) || std::fabs(o[r.j] - (double)addr) > 0.25) return 0;   // never written
    return (int)std::lround(o[1 - r.j]) & 255;
}
static void ram_poke(FastHead& hd, const RamHead& r, long long addr, int byte, int seq) {
    double v[2]; v[r.j] = (double)addr; v[1 - r.j] = byte;
    HullMeta meta; meta.add(v, seq);
    if (!hd.upper.set_meta(2.0 * (double)addr, meta)) {   // new address: the oldest possible recency, so any later store wins
        double k[2] = {2.0 * (double)addr, -(double)addr * (double)addr};
        hd.insert(k, v, seq);
    }
}

// ---------------------------------------------------------------- post-boot checkpoint (Issue #8)
// --boot-checkpoint PATH (interactive): if PATH holds a checkpoint whose key matches (model + program size/mtime,
// boot prompt, engine format), the session resumes at the first wait_input point without running boot(); otherwise the
// session boots normally and writes PATH (tmp + rename) when it first blocks for input. The checkpoint is the exact
// in-memory state (token ids, attention envelopes with their breakpoints, cursor tracking), so the resumed session is
// bit-identical to a booted one. Live splices happen after the first wait point and never reach a checkpoint;
// rebuilt/grown/hot-swapped weights or programs change the key.
// Serialisation goes through an in-memory buffer so the whole body is covered by a trailing 64-bit checksum (word-wise
// multiply/rotate mix: ~GB/s, so it does not eat the boot-time win) and every length is bounds-checked against the bytes
// that are actually left before anything is allocated. Any problem -> ckpt_load returns false and the engine boots normally.
// --mount-checkpoint TAG PATH: the same file format with TAG in the key, written on request ('\x01save TAG PATH', after a DMA
// mount). It is tried before --boot-checkpoint; the host names it by (base ABI hash, user-fs hash).
static std::string g_ckpt_path, g_ckpt_key, g_mount_tag, g_mount_path;
static uint64_t ckpt_hash(const char* p, size_t n) {
    const uint64_t C1 = 0x9E3779B185EBCA87ull, C2 = 0xC2B2AE3D27D4EB4Full;
    uint64_t h = 0x2545F4914F6CDD1Dull ^ (uint64_t)n; size_t i = 0;
    for (; i + 8 <= n; i += 8) { uint64_t w; memcpy(&w, p + i, 8); h = (h ^ (w * C1)); h = ((h << 31) | (h >> 33)) * C2; }
    if (i < n) { uint64_t w = 0; memcpy(&w, p + i, n - i); h = (h ^ (w * C1)); h = ((h << 31) | (h >> 33)) * C2; }
    h ^= h >> 29; h *= C1; h ^= h >> 32;
    return h;
}
struct CkptBuf { std::string b; };
struct CkptRd { const char* p; const char* end; size_t rem() const { return (size_t)(end - p); } };
template <class T> static void wp(CkptBuf& o, const T& x) { o.b.append(reinterpret_cast<const char*>(&x), sizeof(T)); }
template <class T> static void wv(CkptBuf& o, const std::vector<T>& v) { uint64_t n = v.size(); wp(o, n); if (n) o.b.append(reinterpret_cast<const char*>(v.data()), sizeof(T) * n); }
template <class T> static bool rp(CkptRd& r, T& x) { if (r.rem() < sizeof(T)) return false; memcpy(&x, r.p, sizeof(T)); r.p += sizeof(T); return true; }
template <class T> static bool rv(CkptRd& r, std::vector<T>& v) {
    uint64_t n; if (!rp(r, n)) return false;
    if (n > r.rem() / sizeof(T)) return false;            // checked against the bytes left BEFORE any allocation
    v.resize((size_t)n); if (n) memcpy(v.data(), r.p, sizeof(T) * (size_t)n);
    r.p += sizeof(T) * (size_t)n; return true;
}
static void w_half(CkptBuf& o, const FastHalf& h) {
    std::vector<FastHalf::L> v;
    if (h.vec) v = h.v; else for (auto& l : h.ms.lines) { FastHalf::L x; x.m = l.m; x.b = l.b; x.p = l.p; x.meta = l.meta; v.push_back(x); }
    char vec = h.vec; wp(o, vec); wv(o, v);
}
static bool r_half(CkptRd& r, FastHalf& h) {
    char vec; std::vector<FastHalf::L> v;
    if (!rp(r, vec) || (vec != 0 && vec != 1) || !rv(r, v)) return false;
    h.vec = vec; h.v.clear(); h.ms.clear();
    if (vec) h.v = std::move(v);
    else for (auto& x : v) { _HullCHT::Line nl; nl.m = x.m; nl.b = x.b; nl.p = x.p; nl.meta = x.meta; h.ms.lines.insert(h.ms.lines.end(), nl); }
    return true;
}
struct CkptState { size_t pos; int seq, generated; long long cursor; char at_start, awaiting; uint32_t last4[4]; };
static std::string circuit_hash(const Model& m) {   // everything the circuit was compiled from: all weights but the ROM knots
    std::string b; auto put = [&](const void* p, size_t n) { b.append((const char*)p, n); };
    auto vec = [&](const auto& v) { uint64_t n = v.size(); put(&n, 8); put(v.data(), n * sizeof(v[0])); };
    int dims[6] = {m.V, m.D, m.L, m.H, m.stop, 1}; put(dims, sizeof dims);
    for (auto& n : m.name) { b += n; b.push_back('\n'); }
    vec(m.emb);
    for (int l = 0; l < m.L; l++) {
        const SLayer& s = m.ly[l];
        for (const CSR* c : {&s.qkv, &s.out}) { vec(c->val); vec(c->col); vec(c->ptr); }
        for (auto& n : s.rest) { int k[3] = {n.a1 - n.a0, n.b1 - n.b0, n.o1 - n.o0}; put(k, sizeof k);
            for (auto r : {std::make_pair(n.a0, n.b1), std::make_pair(n.o0, n.o1)}) { put(&s.nval[r.first], 8 * (size_t)(r.second - r.first)); put(&s.ncol[r.first], 4 * (size_t)(r.second - r.first)); } }
        auto cols = s.kb.cols; std::sort(cols.begin(), cols.end()); int kb[3] = {s.kb.on, s.kb.in, s.kb.one}; put(kb, sizeof kb); vec(cols);
    }
    vec(m.head.val); vec(m.head.col); vec(m.head.ptr);
    for (auto& t : m.head_tb) for (auto x : t) b.push_back(x == TieBreak::LATEST);
    char o[17]; snprintf(o, sizeof o, "%016llx", (unsigned long long)ckpt_hash(b.data(), b.size()));
    return o;
}
#ifdef TMK_FUSED
static const KnotBlock* rom_of(const Model& m) { const KnotBlock* k = nullptr; for (auto& s : m.ly) if (s.kb.on) { if (k) return nullptr; k = &s.kb; } return k; }
static bool fused_rom(const Model& m, std::vector<Fused::Rom>& rom) { const KnotBlock* k = rom_of(m); return k && circuit_hash(m) == TMK_CIRCUIT_HASH && Fused::make_rom(*k, rom); }
static void w_fused(CkptBuf& o, const Fused& f) {
    for (auto x : f.reg) wp(o, x);
    for (auto x : f.sum) wp(o, x);
    for (int g = 0; g < TMK_NMAP; g++) {
        std::vector<i64> k; std::vector<Fused::E2> e;
        for (i64 q = f.lo[g]; q <= f.hi[g]; q++) { auto x = f.load(g, q); if (x.at) { k.push_back(q); e.push_back(x); } }
        for (auto& p : f.outside[g]) { k.push_back(p.first); e.push_back(p.second); }
        wv(o, k); wv(o, e);
    }
}
static bool r_fused(CkptRd& r, Fused& f, const std::vector<int>& ids) {   // the position tables are token features: rebuilt from ids
    if (ids.size() > f.hist[0].n) return false;
    f.start();
    for (auto& x : f.reg) if (!rp(r, x)) return false;
    for (auto& x : f.sum) if (!rp(r, x)) return false;
    for (int g = 0; g < TMK_NMAP; g++) {
        std::vector<i64> k; std::vector<Fused::E2> e;
        if (!rv(r, k) || !rv(r, e) || k.size() != e.size()) return false;
        for (size_t i = 0; i < k.size(); i++) { if (e[i].at < 1 || (size_t)e[i].at > ids.size()) return false; f.store(g, k[i], e[i]); }
    }
    for (size_t pos = 1; pos + 1 < ids.size(); pos++) f.put_hist(ids[pos], (i64)pos);
    return true;
}
#else
struct Fused { void arm(long long) {} void disarm() {} void restore() {} int peek(long long) { return 0; } void poke(long long, int, long long) {} };
static void w_fused(CkptBuf&, const Fused&) {}
static bool r_fused(CkptRd&, Fused&, const std::vector<int>&) { return false; }
#endif

static bool ckpt_save(const std::string& path, const std::string& ckey, const std::vector<int>& ids, const std::vector<FastHead>& hulls, const Fused* fx, const CkptState& st) {
    std::string tmp = path + ".tmp." + std::to_string(plat::process_id());
    CkptBuf o;
    try {
        wv(o, std::vector<char>(ckey.begin(), ckey.end())); wp(o, st); wv(o, ids);
        if (fx) w_fused(o, *fx);
        uint64_t nh = hulls.size(); wp(o, nh);
        for (auto& h : hulls) { wp(o, h.global); wp(o, h.left_meta); wp(o, h.right_meta); wp(o, h.min_kx); wp(o, h.max_kx); wp(o, h.n); w_half(o, h.upper); w_half(o, h.lower); }
        const char end[8] = {'T', 'M', 'K', 'C', 'K', 'E', 'N', 'D'}; o.b.append(end, 8);
        uint64_t hsh = ckpt_hash(o.b.data(), o.b.size()); wp(o, hsh);
    } catch (...) { return false; }
    FILE* f = fopen(tmp.c_str(), "wb"); if (!f) return false;
    bool ok = fwrite(o.b.data(), 1, o.b.size(), f) == o.b.size();
    ok = (fflush(f) == 0) && ok; ok = !ferror(f) && ok; ok = (fclose(f) == 0) && ok;
    if (ok && plat::replace_file(tmp.c_str(), path.c_str())) return true;
    std::remove(tmp.c_str());
    return false;
}
// V = vocabulary size (every stored token id must be < V). The caller's ids/hulls are only touched on full success; after a
// failed load with a circuit (fx) the caller starts from a fresh Fused.
static bool ckpt_load(const std::string& path, const std::string& ckey, std::vector<int>& ids, std::vector<FastHead>& hulls, Fused* fx, CkptState& st, int V) {
    try {
        const plat::FileInfo fi = plat::file_info(path);
        FILE* f = fopen(path.c_str(), "rb"); if (!f) return false;
        std::string buf; bool ok = false;
        if (fi.regular && fi.size > 8 && fi.size < (1ull << 40)) {
            buf.resize((size_t)fi.size);
            ok = fread(&buf[0], 1, buf.size(), f) == buf.size();
        }
        fclose(f);
        if (!ok) return false;
        uint64_t want; memcpy(&want, buf.data() + buf.size() - 8, 8);
        if (ckpt_hash(buf.data(), buf.size() - 8) != want) return false;          // bit-flip / truncation / garbage
        CkptRd r{buf.data(), buf.data() + buf.size() - 8};
        std::vector<char> key; std::vector<int> nids; CkptState nst; uint64_t nh = 0;
        if (!(rv(r, key) && std::string(key.begin(), key.end()) == ckey && rp(r, nst) && rv(r, nids))) return false;
        if (nst.pos + 1 != nids.size() || nst.at_start < 0 || nst.at_start > 1 || nst.awaiting < 0 || nst.awaiting > 2) return false;
        for (int id : nids) if (id < 0 || id >= V) return false;
        if (fx && !r_fused(r, *fx, nids)) return false;
        if (!rp(r, nh) || nh != hulls.size()) return false;
        std::vector<FastHead> nhulls((size_t)nh);
        for (auto& h : nhulls) {
            if (!(rp(r, h.global) && rp(r, h.left_meta) && rp(r, h.right_meta) && rp(r, h.min_kx) && rp(r, h.max_kx) && rp(r, h.n) && r_half(r, h.upper) && r_half(r, h.lower))) return false;
            if (h.n < 0 || (size_t)h.upper.size() > (size_t)h.n || (size_t)h.lower.size() > (size_t)h.n) return false;
        }
        char end[8]; if (!rp(r, end) || memcmp(end, "TMKCKEND", 8) != 0 || r.rem() != 0) return false;
        st = nst; ids = std::move(nids); hulls = std::move(nhulls);
        return true;
    } catch (...) { return false; }
}

#ifdef TMK_FUSED
static std::vector<Fused::Rom> g_rom;   // non-empty: sessions run the compiled circuit
#endif

static Result run_session(const Model& m, std::vector<int>& ids, long max_gen, int threads, int par_min, bool stream, LiveIO* io = nullptr) {
    int D = m.D, L = m.L, H = m.H;
    std::unique_ptr<Fused> fx;                       // the compiled circuit; null = generic sparse engine
    const size_t boot_n = ids.size(); (void)boot_n;
    auto make_fused = [&]() {
#ifdef TMK_FUSED
        // the circuit handles `start` at position 0 only, and a token without the constant feature never
        if (g_rom.empty() || ids.empty() || ids[0] != TMK_START) return;
        for (size_t i = 1; i < boot_n; i++) if (ids[i] == TMK_START || ids[i] == m.stop) return;
        fx.reset(new Fused(boot_n + (size_t)max_gen + 8)); fx->rom = g_rom;
#endif
    };
    make_fused();
    std::vector<FastHead> hulls(fx ? 0 : L * H);
    const RamHead ram = io && io->interactive && !fx ? find_ram(m) : RamHead{};
    // dead heads: no value rows -> every value is +0.0 -> the head's output is +0.0 at every position (exact)
    std::vector<char> dead(L * H, 0);
    for (int l = 0; l < L; l++) for (int hh = 0; hh < H; hh++) {
        const CSR& c = m.ly[l].qkv; int r0 = 2 * D + hh * 2;
        dead[l * H + hh] = (c.ptr[r0] == c.ptr[r0 + 2]);
    }
    std::vector<double> x(D), qkv(3 * D), ho(D), ao(D), fo(D), hsc(m.V);
    Pool pool;
    if (fx) threads = 1;
    if (threads > 1) pool.start(threads, D);
    Result r; r.prompt = (int)ids.size();
    ids.reserve(ids.size() + std::min<long>(max_gen, 50000000));
    auto t0 = Clock::now();
    int seq = 0;
    // cursor tracking (only with --program): mirrors fetch_sum(delta_cursor) in the graph
    long cursor = 0; bool at_start = false; int awaiting = 0; uint32_t last4[4] = {0, 0, 0, 0};   // awaiting: 0 no, 1 wait_input (5), 2 a host call (6)
    double blocked = 0; long gen_mark = 0; auto seg0 = Clock::now();
    TurnSnap snap; bool turn_armed = false; long turn_gen0 = 0; Clock::time_point turn_t0 = t0; const char* abort_why = nullptr;
    long aborts = 0; double snap_seconds = 0;
    auto restore = [&](size_t& pos) {
        for (auto& hd : hulls) hd.restore();
        if (fx) fx->restore();
        ids.resize(snap.ids_n); seq = snap.seq; r.generated = snap.generated; cursor = snap.cursor;
        at_start = snap.at_start; awaiting = snap.awaiting; for (int i = 0; i < 4; i++) last4[i] = snap.last4[i]; pos = snap.pos;
        io->input.clear(); io->in_pos = 0; gen_mark = r.generated;
    };
    auto drop_snap = [&]() { if (snap.valid) { for (auto& hd : hulls) hd.disarm(); if (fx) fx->disarm(); } snap.valid = false; };
    bool resume = false; long emitted = 0; size_t pos0 = 0; double ckpt_seconds = 0; const char* ckpt_state = "off";
    const bool ckpt = io && io->interactive && !g_ckpt_path.empty();
    if (ckpt || (io && io->interactive && !g_mount_path.empty())) {
        auto c0 = Clock::now(); CkptState st;
        bool mounted = !g_mount_path.empty() && ckpt_load(g_mount_path, g_ckpt_key + " mount " + g_mount_tag, ids, hulls, fx.get(), st, m.V);
        if (!mounted && fx && !g_mount_path.empty()) make_fused();
        if (mounted || (ckpt && ckpt_load(g_ckpt_path, g_ckpt_key, ids, hulls, fx.get(), st, m.V))) {
            resume = true; pos0 = st.pos; seq = st.seq; r.generated = st.generated; cursor = st.cursor;
            at_start = st.at_start; awaiting = st.awaiting; for (int i = 0; i < 4; i++) last4[i] = st.last4[i];
            ckpt_state = mounted ? "mounted" : "loaded";
        } else { ckpt_state = "miss"; if (fx) make_fused(); }
        ckpt_seconds = secs(c0, Clock::now());
    }
    auto state = [&](size_t pos) { return CkptState{pos, seq, r.generated, cursor, (char)at_start, (char)awaiting, {last4[0], last4[1], last4[2], last4[3]}}; };
    // DMA meta commands, at a wait point (the last turn can no longer be undone: the snapshot goes) and in a host call (mid_turn: the turn's snapshot stays,
    // and the pokes are logged in it, so a cancel or a limit after the call undoes them with everything else)
    auto meta_peek = [&](const std::string& line) {
        long long a = 0, n = 0;
        if (sscanf(line.c_str() + 6, "%lld %lld", &a, &n) != 2 || a < 0 || a > (1LL << 40) || n < 0 || n > (1 << 24) || (!fx && ram.l < 0)) printf("{\"ok\": false, \"error\": \"peek: bad range or no RAM head\"}\n");
        else {
            std::string hex; hex.reserve((size_t)n * 2); const char* dig = "0123456789abcdef";
            for (long long i = 0; i < n; i++) { int b = fx ? fx->peek(a + i) : ram_peek(hulls[ram.l * H + ram.h], ram, a + i); hex.push_back(dig[b >> 4]); hex.push_back(dig[b & 15]); }
            printf("{\"ok\": true, \"hex\": \"%s\"}\n", hex.c_str());
        }
    };
    auto meta_poke = [&](const std::string& line, size_t pos, Clock::time_point s0, bool mid_turn) {
        std::string b; const std::string path = line.substr(6); bool ok = fx || ram.l >= 0;
        const plat::FileInfo fi = plat::file_info(path);
        if (!fi.ok || !fi.regular || fi.size > (1u << 25)) ok = false;
        else { std::ifstream f(path, std::ios::binary); b.resize((size_t)fi.size); ok = ok && f.read(&b[0], (std::streamsize)b.size()); }
        std::vector<std::pair<uint32_t, std::pair<size_t, uint32_t>>> recs; size_t o = 0, total = 0;   // parsed whole before anything is written
        while (ok && o < b.size()) {
            uint32_t h[2]; if (b.size() - o < 8) { ok = false; break; }
            memcpy(h, b.data() + o, 8); o += 8;
            if (h[1] > b.size() - o || (uint64_t)h[0] + h[1] > (1u << 24)) { ok = false; break; }
            recs.push_back({h[0], {o, h[1]}}); o += h[1]; total += h[1];
        }
        if (!ok) printf("{\"ok\": false, \"error\": \"poke: bad file or no RAM head\"}\n");
        else {
            if (!mid_turn) drop_snap();                        // the last turn can no longer be undone
            for (auto& q : recs) for (uint32_t i = 0; i < q.second.second; i++) {
                int v = (unsigned char)b[q.second.first + i];
                if (fx) fx->poke(q.first + i, v, (long long)pos); else ram_poke(hulls[ram.l * H + ram.h], ram, q.first + i, v, seq - 1);
            }
            printf("{\"ok\": true, \"bytes\": %zu, \"seconds\": %.6f}\n", total, secs(s0, Clock::now()));
        }
    };
    for (size_t pos = pos0; pos < ids.size(); pos++) {
      int next = 0;
      if (!resume) {
        if (io) {
            const Tok& t = io->tk[ids[pos]];
            if (t.byte >= 0) { last4[0] = last4[1]; last4[1] = last4[2]; last4[2] = last4[3]; last4[3] = (uint32_t)t.byte; }
            if (t.adv) {
                long off = 0;
                if (t.jump) off = (long)(int32_t)(last4[0] | (last4[1] << 8) | (last4[2] << 16) | (last4[3] << 24));
                // out(05) signals wait_input, out(06) a host call, only when emitted by getc_in's or vcall's own output instruction (a host call only in --interactive: a batch session has no host, the store gets 0)
                if ((t.out == 5 || t.out == 6) && cursor >= 0 && cursor < (long)io->wait_pc.size() && io->wait_pc[cursor] == t.out - 4 && (t.out == 5 || io->interactive)) awaiting = t.out - 4;
                cursor += 1 + off;
                at_start = true;
            } else at_start = false;
            if (t.out >= 0 && t.out != 5 && t.out != 6 && io->interactive) { fputc(t.out, stdout); emitted++; }
            if ((t.out == 5 || t.out == 6) && awaiting != t.out - 4 && io->interactive) { fputc(0x1a, stdout); emitted++; }  // user data 0x05 / 0x06 -> SUB, never a signal
        }
#ifdef TMK_FUSED
        if (fx) { if (pos) next = fx->step(ids[pos], (i64)pos); else fx->start(); }
        else {
#endif
        const double* e = m.emb.data() + (size_t)ids[pos] * D;
        std::copy(e, e + D, x.data());
        x[0] += pos; x[1] += 1.0 / std::log(2.0) - 1.0 / std::log((double)(pos + 2)); x[2] += (double)pos * pos;
        for (int l = 0; l < L; l++) {
            const SLayer& s = m.ly[l];
            s.qkv.mv(x.data(), qkv.data());
            double *q = qkv.data(), *k = q + D, *v = k + D;
            for (int hh = 0; hh < H; hh++) {
                if (dead[l * H + hh]) { ho[hh * 2] = 0.0; ho[hh * 2 + 1] = 0.0; continue; }
                TieBreak tb = m.head_tb.empty() ? TieBreak::AVERAGE : m.head_tb[l][hh];
                hulls[l * H + hh].insert(&k[hh * 2], &v[hh * 2], seq);
                hulls[l * H + hh].query(&q[hh * 2], tb, &ho[hh * 2]);
            }
            seq++;
            s.out.mv(ho.data(), ao.data());
            for (int i = 0; i < D; i++) x[i] += ao[i];
            std::fill(fo.begin(), fo.end(), 0.0);
            const std::vector<Neuron>* list = &s.nr;
            if (s.kb.on && eval_knots(s.kb, x.data(), fo.data())) list = &s.rest;
            if (threads > 1 && (int)list->size() >= par_min) {
                pool.run(&s, list, x.data());
                for (int w = 0; w < threads; w++) for (int i = 0; i < D; i++) fo[i] += pool.part[w][i];
            } else {
                const double* nv = s.nval.data(); const int* nc = s.ncol.data();
                for (const Neuron& n : *list) {
                    double a = 0; for (int kk = n.a0; kk < n.a1; kk++) a += nv[kk] * x[nc[kk]];
                    if (a <= 0) continue;
                    double b = 0; for (int kk = n.b0; kk < n.b1; kk++) b += nv[kk] * x[nc[kk]];
                    double g = a * b;
                    if (g == 0) continue;
                    for (int kk = n.o0; kk < n.o1; kk++) fo[nc[kk]] += g * nv[kk];
                }
            }
            for (int i = 0; i < D; i++) x[i] += fo[i];
        }
#ifdef TMK_FUSED
        }
#endif
      }
        if (pos + 1 == ids.size()) {
            int best = next;
          if (!resume) {
            if (r.generated >= max_gen) { r.aborted = "max_tokens"; break; }
            if (g_timeout_ms > 0 && (pos & 63) == 0 && !(io && io->interactive) && secs(t0, Clock::now()) * 1000.0 > (double)g_timeout_ms) { r.aborted = "timeout"; break; }
            if (turn_armed && snap.valid) {
                const char* why = nullptr;
                if (g_cancel) why = "cancelled";
                else if (g_turn_max_tokens > 0 && r.generated - turn_gen0 >= g_turn_max_tokens) why = "max_tokens";
                else if (g_turn_timeout_ms > 0 && (pos & 63) == 0 && secs(turn_t0, Clock::now()) * 1000.0 > (double)g_turn_timeout_ms) why = "timeout";
                if (why) { abort_why = why; aborts++; turn_armed = false; restore(pos); }
            }
            if (!fx) {
            double bs = -1e300;
            std::fill(hsc.begin(), hsc.end(), 0.0);
            for (int c = 0; c < D; c++) {
                double xc = x[c]; if (xc == 0.0) continue;
                for (int kk = m.hc_ptr[c]; kk < m.hc_ptr[c + 1]; kk++) hsc[m.hc_row[kk]] += m.hc_val[kk] * xc;
            }
            for (int i = 0; i < m.head.rows; i++) { double sc = hsc[i]; if (sc > bs) { bs = sc; best = i; } }
            }
          }
            if (io && awaiting == 2 && at_start && cursor >= 0 && cursor < (long)io->store8.size() && io->store8[cursor]) {
                // a host call (vcall): print 0x06 and serve peek / poke until a line that is not a meta command comes (the host sends an empty one), then inject 1
                // as this store8's value (0 at the end of input). Not a turn boundary: no snapshot, no gen_mark, g_cancel, limits and waits untouched, and the time
                // blocked is not the turn's (turn_t0 and seg0 move by it, compute_seconds leaves it out). splice, restore and the rest wait for a wait point.
                auto b0 = Clock::now();
                fputc(6, stdout); fflush(stdout);
                std::string line; int ch; bool eof;
                while (true) {
                    line.clear(); eof = true;
                    while ((ch = fgetc(stdin)) != EOF) { eof = false; if (ch == '\n') break; line.push_back((char)ch); }
                    if (eof || line.empty() || line[0] != '\x01') break;
                    auto s0 = Clock::now();
                    fputc(1, stdout);
                    if (line.compare(1, 5, "peek ") == 0) meta_peek(line);
                    else if (line.compare(1, 5, "poke ") == 0) meta_poke(line, pos, s0, true);
                    else printf("{\"ok\": false, \"error\": \"only peek and poke during a host call\"}\n");
                    fflush(stdout);
                }
                auto b1 = Clock::now(); blocked += secs(b0, b1); seg0 += b1 - b0; turn_t0 += b1 - b0;
                best = io->byte_id[eof ? 0 : 1];
                awaiting = 0;
            } else
            if (io && awaiting == 1 && at_start && cursor >= 0 && cursor < (long)io->store8.size() && io->store8[cursor]) {
                // wait_input: inject the next host byte as this store8's value token
                if (io->in_pos >= io->input.size() && io->interactive) {
                    if (io->waits == 0 && !resume && emitted == 0 && !g_ckpt_path.empty()) {
                        auto c0 = Clock::now();
                        ckpt_save(g_ckpt_path, g_ckpt_key, ids, hulls, fx.get(), state(pos)); ckpt_state = "saved"; ckpt_seconds += secs(c0, Clock::now());
                    }
                    auto b0 = Clock::now();
                    fputc(5, stdout);
                    if (abort_why)
                        printf("{\"wait\": %ld, \"generated\": %d, \"segment_generated\": 0, \"segment_seconds\": %.4f, \"context\": %zu, \"aborted\": \"%s\", \"turn_max_tokens\": %ld, \"turn_timeout_ms\": %ld, \"aborts\": %ld}\n",
                               io->waits, r.generated, secs(seg0, b0), ids.size(), abort_why, g_turn_max_tokens, g_turn_timeout_ms, aborts);
                    else
                    printf("{\"wait\": %ld, \"generated\": %d, \"segment_generated\": %ld, \"segment_seconds\": %.4f, \"context\": %zu, \"snapshot_seconds\": %.6f, \"checkpoint\": \"%s\", \"checkpoint_seconds\": %.4f}\n",
                           io->waits, r.generated, r.generated - gen_mark, secs(seg0, b0) , ids.size(), snap_seconds, io->waits == 0 ? ckpt_state : "off", io->waits == 0 ? ckpt_seconds : 0.0);
                    abort_why = nullptr;
                    fflush(stdout);
                    io->waits++;
                    io->input.clear(); io->in_pos = 0;
                    std::string line; int ch; bool eof;
                    while (true) {
                        line.clear(); eof = true;
                        while ((ch = fgetc(stdin)) != EOF) { eof = false; if (ch == '\n') break; line.push_back((char)ch); }
                        if (eof || line.empty() || line[0] != '\x01') break;
                        // meta command (never injected): splice / rollback while blocked in wait_input
                        Model& mm = const_cast<Model&>(m);
                        auto s0 = Clock::now();
                        fputc(1, stdout);
                        if (line.compare(1, 7, "splice ") == 0) {
                            Undo u; std::string why; int g = 0; long nk = 0; bool ok = false;
                            try {
                                ok = apply_splice(mm, *io, line.substr(8), u, why, &g, &nk);
#ifdef TMK_FUSED
                                if (ok && fx && !fused_rom(mm, fx->rom)) { why = "the spliced weights do not fit the compiled circuit"; ok = false; }
#endif
                            }
                            catch (const std::bad_alloc&) { why = "out of memory (bad_alloc); splice rolled back"; ok = false; }
                            catch (const std::exception& ex) { why = std::string("exception: ") + ex.what(); ok = false; }
                            if (ok) {
                                g_undo.push_back(std::move(u));
                                long l2 = 0; for (auto& sl : mm.ly) l2 = std::max<long>(l2, (long)sl.nr.size());
                                printf("{\"ok\": true, \"gen\": %d, \"program_n\": %zu, \"knots_set\": %ld, \"l2_neurons\": %ld, \"replay_tokens\": 0, \"context\": %zu, \"seconds\": %.6f}\n",
                                       g, io->ops.size(), nk, l2, ids.size(), secs(s0, Clock::now()));
                            } else {
                                if (!u.ops.empty()) undo_splice(mm, *io, u);  // only if the record got past its header checks
#ifdef TMK_FUSED
                                if (fx) fused_rom(mm, fx->rom);
#endif
                                printf("{\"ok\": false, \"error\": \"%s\"}\n", json_escape(why).c_str());
                            }
                        } else if (line == "\x01rollback") {
                            if (g_undo.empty()) printf("{\"ok\": false, \"error\": \"nothing to roll back\"}\n");
                            else { int g = g_undo.back().gen; undo_splice(mm, *io, g_undo.back()); g_undo.pop_back();
#ifdef TMK_FUSED
                                   if (fx) fused_rom(mm, fx->rom);
#endif
                                   printf("{\"ok\": true, \"rolled_back\": %d, \"program_n\": %zu}\n", g, io->ops.size()); }
                        } else if (line.compare(1, 6, "limit ") == 0) {
                            long a = 0, b = 0;
                            if (sscanf(line.c_str() + 7, "%ld %ld", &a, &b) == 2 && a >= 0 && b >= 0) {
                                g_turn_max_tokens = a; g_turn_timeout_ms = b;
                                printf("{\"ok\": true, \"turn_max_tokens\": %ld, \"turn_timeout_ms\": %ld}\n", a, b);
                            } else printf("{\"ok\": false, \"error\": \"usage: limit <tokens> <ms>\"}\n");
                        } else if (line == "\x01restore") {
                            if (!snap.valid) printf("{\"ok\": false, \"error\": \"no turn snapshot (watchdog not armed)\"}\n");
                            else { long drop = (long)ids.size() - (long)snap.ids_n; restore(pos); drop_snap();
                                   printf("{\"ok\": true, \"restored_context\": %zu, \"dropped_tokens\": %ld}\n", ids.size(), drop); }
                        } else if (line.compare(1, 5, "peek ") == 0) meta_peek(line);
                        else if (line.compare(1, 5, "poke ") == 0) meta_poke(line, pos, s0, false);
                        else if (line.compare(1, 5, "save ") == 0) {       // save <tag> <path>: a checkpoint --mount-checkpoint <tag> <path> resumes
                            size_t sp = line.find(' ', 6);
                            bool ok = sp != std::string::npos && !g_ckpt_key.empty() && g_undo.empty()
                                      && ckpt_save(line.substr(sp + 1), g_ckpt_key + " mount " + line.substr(6, sp - 6), ids, hulls, fx.get(), state(pos));
                            printf("{\"ok\": %s, \"seconds\": %.6f}\n", ok ? "true" : "false", secs(s0, Clock::now()));
                        } else printf("{\"ok\": false, \"error\": \"unknown meta command\"}\n");
                        fflush(stdout);
                    }
                    if (!eof) { io->input = line; io->input.push_back('\n'); }
                    turn_armed = false; g_cancel = 0;
                    if (!eof && (g_turn_max_tokens > 0 || g_turn_timeout_ms > 0)) {   // arm: snapshot the state at this wait point
                        auto c0 = Clock::now();
                        for (auto& hd : hulls) { hd.disarm(); hd.arm(); }
                        if (fx) fx->arm((long long)pos);
                        snap.pos = pos; snap.ids_n = ids.size(); snap.seq = seq; snap.generated = r.generated;
                        snap.cursor = cursor; snap.at_start = at_start; snap.awaiting = awaiting;
                        for (int i = 0; i < 4; i++) snap.last4[i] = last4[i];
                        snap.valid = true; turn_armed = true; turn_gen0 = r.generated; turn_t0 = Clock::now();
                        snap_seconds = secs(c0, turn_t0);
                    } else drop_snap();
                    auto b1 = Clock::now(); blocked += secs(b0, b1); seg0 = b1; gen_mark = r.generated;
                }
                int v = io->in_pos < io->input.size() ? (unsigned char)io->input[io->in_pos++] : 0;
                if (io->byte_id[v] < 0) { fprintf(stderr, "no byte token for 0x%02x\n", v); exit(3); }
                best = io->byte_id[v];
                awaiting = 0;
                io->injected++;
            }
            resume = false;
            ids.push_back(best);
            r.generated++;
            if (stream) {
                const std::string& t = m.name[best];
                if (t.size() > 4 && t.compare(0, 4, "out(") == 0) {
                    unsigned b = t.size() == 6 ? (unsigned char)t[4] : (unsigned)strtol(t.substr(4, 2).c_str(), nullptr, 16);
                    if (b != 30) { fputc((int)b, stderr); if (b == '\n') fflush(stderr); }
                }
            }
            if (best == m.stop) { r.halted = true; break; }
        }
    }
    r.seconds = secs(t0, Clock::now()) - blocked;
    if (io && io->interactive) {
        fputc(4, stdout);
        printf("{\"halted\": %s, \"generated\": %d, \"segment_generated\": %ld, \"segment_seconds\": %.4f, \"context\": %zu, \"compute_seconds\": %.4f}\n",
               r.halted ? "true" : "false", r.generated, r.generated - gen_mark, secs(seg0, Clock::now()), ids.size(), r.seconds);
        fflush(stdout);
    }
    if (threads > 1) pool.stop();
    return r;
}

static std::string json_str(const std::string& s) {
    std::string o = "\"";
    for (char c : s) { if (c == '"' || c == '\\') o += '\\'; if ((unsigned char)c >= 0x20) o += c; }
    return o + "\"";
}

// --probe: what tmk/hardware.py knows about the machine. "simd" is what this binary was compiled for, "cpu_simd" what the CPU has.
static int probe(bool gpu) {
#if defined(__x86_64__)
    const char* arch = "x86_64";
    const char* cpu = __builtin_cpu_supports("avx512f") ? "avx512" : __builtin_cpu_supports("avx2") ? "avx2" : "sse2";
#elif defined(__aarch64__)
    const char *arch = "aarch64", *cpu = "neon";
#else
    const char *arch = "other", *cpu = "none";
#endif
#if defined(__AVX512F__)
    const char* built = "avx512";
#elif defined(__AVX2__)
    const char* built = "avx2";
#elif defined(__x86_64__)
    const char* built = "sse2";
#else
    const char* built = cpu;
#endif
    std::string hash = "none", why = "the engine has no compiled circuit"; TmkCudaInfo d{}; bool usable = false;
#ifdef TMK_FUSED
    hash = TMK_CIRCUIT_HASH; CudaLib lib;
    if (!gpu) why = "not asked (--device cpu)";
    else if (lib.open(TMK_CIRCUIT_HASH, why)) { usable = lib.info(&d) == 0; why = usable ? "" : "the CUDA device does not answer"; }
#else
    (void)gpu;
#endif
    printf("{\"arch\": \"%s\", \"simd\": \"%s\", \"cpu_simd\": \"%s\", \"circuit\": \"%s\", \"cuda\": {\"usable\": %s, \"why\": %s, \"count\": %d, "
           "\"name\": %s, \"vram\": %lld, \"vram_free\": %lld, \"l2_kb\": %d}, \"cuda_auto_min\": {\"base\": %ld, \"per_job\": %ld}}\n",
           arch, built, cpu, hash.c_str(), usable ? "true" : "false", json_str(why).c_str(), d.count, json_str(d.name).c_str(), d.vram, d.vram_free, d.l2_kb,
           CUDA_AUTO_BASE, CUDA_AUTO_PER_JOB);
    return 0;
}

// long is 32 bits on Windows: a count above 2^31 (a budget of "forever") must clamp, not wrap
static long arg_long(const char* s) { return (long)std::max(-2000000000LL, std::min(atoll(s), 2000000000LL)); }

int main(int argc, char** argv) {
    plat::binary_stdio();
    if (argc > 1 && std::string(argv[1]) == "--probe") return probe(!(argc > 3 && std::string(argv[2]) == "--device" && std::string(argv[3]) == "cpu"));
    if (argc < 3) { fprintf(stderr, "usage: %s model.bin [--threads N] [--jobs N] [--max-gen N] [--par-min N] [--stream] in.tok out.trace ...\n", argv[0]); return 1; }
    int threads = 1, jobs = 1, par_min = 1024; long max_gen = 50000000; bool stream = false, interactive = false, print_hash = false, outputs_only = false;
    std::string program, input_file;
    std::vector<std::pair<std::string, std::string>> io;
    std::vector<std::string> pos;
    for (int i = 2; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--threads") threads = atoi(argv[++i]);
        else if (a == "--jobs") jobs = atoi(argv[++i]);
        else if (a == "--max-gen" || a == "--max-tokens") max_gen = arg_long(argv[++i]);
        else if (a == "--timeout-ms") g_timeout_ms = arg_long(argv[++i]);
        else if (a == "--turn-max-tokens") g_turn_max_tokens = arg_long(argv[++i]);
        else if (a == "--turn-timeout-ms") g_turn_timeout_ms = arg_long(argv[++i]);
        else if (a == "--par-min") par_min = atoi(argv[++i]);
        else if (a == "--stream") stream = true;
        else if (a == "--program") program = argv[++i];
        else if (a == "--interactive") interactive = true;
        else if (a == "--input") input_file = argv[++i];
        else if (a == "--no-fastpath") g_fastpath = false;
        else if (a == "--no-snap") g_snap = false;
        else if (a == "--no-fused") g_fused = false;
        else if (a == "--device" && i + 1 < argc) g_device = argv[++i];
        else if (a == "--circuit-hash") print_hash = true;
        else if (a == "--outputs-only") outputs_only = true;
        else if (a == "--mount-checkpoint" && i + 2 < argc) { g_mount_tag = argv[++i]; g_mount_path = argv[++i]; }
        else if (a == "--boot-checkpoint") g_ckpt_path = argv[++i];
        else pos.push_back(a);
    }
    max_gen = std::max(0L, std::min(max_gen, 2000000000L));   // token positions are ints
    if (pos.size() % 2) { fprintf(stderr, "inputs must be in.tok out.trace pairs\n"); return 1; }
    for (size_t i = 0; i < pos.size(); i += 2) io.push_back({pos[i], pos[i + 1]});

    auto tl = Clock::now();
    Model m; load(m, argv[1]);
    long knot_blocks = 0;
    for (auto& s : m.ly) { build_knots(s); knot_blocks += s.kb.on; }
    if (print_hash) { printf("%s\n", circuit_hash(m).c_str()); return 0; }
    std::string circuit = "none";
#ifdef TMK_FUSED
    if (g_fused && g_fastpath && g_snap && fused_rom(m, g_rom)) circuit = TMK_CIRCUIT_HASH; else g_rom.clear();
#endif
    double tload = secs(tl, Clock::now());
    long neurons = 0; for (auto& s : m.ly) neurons += s.nr.size();
    if (interactive) plat::cancel_setup(&g_cancel);   // a terminal's Ctrl+C reaches the whole process group: the host decides, and may still want to save
    if (interactive && (program.empty() || io.size() != 1)) { fprintf(stderr, "--interactive needs --program and exactly one in.tok out.trace pair\n"); return 1; }
    if (interactive) {   // checkpoint key: format, model + program identity, boot prompt
        auto ident = [](const std::string& p) { plat::FileInfo i = plat::file_info(p); return i.ok ? std::to_string(i.size) + ":" + std::to_string(i.mtime_ns) : std::string("missing"); };
        std::ifstream tf(io[0].first, std::ios::binary); std::string tokf((std::istreambuf_iterator<char>(tf)), std::istreambuf_iterator<char>());
        std::ifstream pf(program, std::ios::binary); std::string progf((std::istreambuf_iterator<char>(pf)), std::istreambuf_iterator<char>());
        g_ckpt_key = "TMKCKPT3 engine " + ident(plat::exe_path()) + " model " + ident(argv[1]) + " program " + ident(program) + " " + sha256_hex(progf) + " boot " + sha256_hex(tokf)
                   + " snap " + std::to_string(g_snap) + " fast " + std::to_string(g_fastpath) + " circuit " + circuit + " dims " + std::to_string(m.V) + "x" + std::to_string(m.D) + "x" + std::to_string(m.L) + "x" + std::to_string(m.H);
    }
    if (interactive) {   // one live session; no banner on stdout (stdout carries kernel output)
        LiveIO lio; lio.interactive = true; load_program_ops(lio, program.c_str()); classify(lio, m);
        std::ifstream fin(io[0].first, std::ios::binary); std::vector<int> ids; std::string tok;
        while (fin >> tok) { auto it = m.id.find(tok); if (it == m.id.end()) { fprintf(stderr, "unknown token '%s'\n", tok.c_str()); return 1; } ids.push_back(it->second); }
        Result r = run_session(m, ids, max_gen, threads, par_min, false, &lio);
        FILE* fo = fopen(io[0].second.c_str(), "wb");
        for (size_t i = 0; i < ids.size(); i++) { fputs(m.name[ids[i]].c_str(), fo); fputc(i + 1 == ids.size() ? '\n' : ' ', fo); }
        fclose(fo);
        fprintf(stderr, "{\"load_seconds\": %.3f, \"waits\": %ld, \"injected\": %ld}\n", tload, lio.waits, lio.injected);
        return r.halted ? 0 : 2;
    }
    LiveIO batch_io; bool use_io = !program.empty();
    if (use_io) {
        load_program_ops(batch_io, program.c_str()); classify(batch_io, m);
        if (!input_file.empty()) { std::ifstream fi(input_file, std::ios::binary); batch_io.input.assign(std::istreambuf_iterator<char>(fi), std::istreambuf_iterator<char>()); }
    }
    if (g_device != "cpu" && g_device != "cuda" && g_device != "auto") { fprintf(stderr, "--device is cpu, cuda or auto\n"); return 1; }
    CudaLib clib; std::string device = "cpu";
    if (g_device != "cpu") {   // the GPU runs batch sessions of the compiled circuit that have no wall-clock timeout
        std::string why;
        const bool fit = circuit != "none" && g_timeout_ms == 0 && !(stream && io.size() == 1);
        if (!fit) why = "needs the compiled circuit, and no --timeout-ms or --stream";
        else if (g_device == "cuda" || (long)io.size() >= cuda_auto_min_sessions(jobs)) {
#ifdef TMK_FUSED
            if (clib.open(TMK_CIRCUIT_HASH, why)) device = "cuda";
#else
            why = "this engine was built without the circuit";
#endif
        }
        if (device == "cpu" && g_device == "cuda" && !why.empty()) fprintf(stderr, "tmk_engine: --device cuda: %s; using the CPU\n", why.c_str());
    }
    printf("{\"model\": {\"vocab\": %d, \"d_model\": %d, \"layers\": %d, \"heads\": %d, \"d_ffn\": %d, \"live_neurons\": %ld, \"sparse_nnz\": %ld, \"load_seconds\": %.3f, \"circuit\": \"%s\", \"device\": \"%s\", \"fastpath\": %s, \"snap\": %s, \"knot_blocks\": %ld}}\n",
           m.V, m.D, m.L, m.H, m.F, neurons, m.nnz, tload, circuit.c_str(), device.c_str(), g_fastpath ? "true" : "false", g_snap && g_fastpath ? "true" : "false", knot_blocks);
    fflush(stdout);

    std::atomic<int> next{0};
    std::mutex mu;
    int failed = 0;
    auto T0 = Clock::now();
    auto read_ids = [&](int j) {
        std::ifstream fin(io[j].first, std::ios::binary);
        std::vector<int> ids; std::string tok;
        while (fin >> tok) { auto it = m.id.find(tok); if (it == m.id.end()) { fprintf(stderr, "unknown token '%s'\n", tok.c_str()); exit(1); } ids.push_back(it->second); }
        return ids;
    };
    auto report = [&](int j, const Result& r) {
        std::lock_guard<std::mutex> g(mu);
        if (!r.halted) failed++;
        printf("{\"job\": %d, \"prompt_tokens\": %d, \"generated_tokens\": %d, \"seconds\": %.4f, \"tok_per_s\": %.1f, \"halted\": %s, \"aborted\": %s%s%s}\n",
               j, r.prompt, r.generated, r.seconds, r.generated / std::max(r.seconds, 1e-9), r.halted ? "true" : "false",
               r.aborted ? "\"" : "", r.aborted ? r.aborted : "null", r.aborted ? "\"" : "");
        fflush(stdout);
    };
    std::vector<char> is_out(m.name.size(), 1);
    if (outputs_only) for (size_t i = 0; i < m.name.size(); i++) is_out[i] = m.name[i].compare(0, 4, "out(") == 0;
    const TraceNames tnames(m.name);
    auto write_tokens = [&](int j, std::vector<unsigned short>& toks) {   // drops what --outputs-only leaves out
        if (outputs_only) toks.erase(std::remove_if(toks.begin(), toks.end(), [&](unsigned short t) { return !is_out[t]; }), toks.end());
        write_trace(io[j].second.c_str(), tnames, m.name, toks.data(), (int)toks.size());
    };
    std::vector<char> done(io.size(), 0);   // sessions the GPU finished
    long reruns = 0;
#ifdef TMK_FUSED
    if (device == "cuda") {
        std::vector<int> prompt; std::vector<long> off(1, 0);
        for (size_t j = 0; j < io.size(); j++) { std::vector<int> ids = read_ids((int)j); prompt.insert(prompt.end(), ids.begin(), ids.end()); off.push_back((long)prompt.size()); }
        std::vector<short> info; std::vector<unsigned char> pcf;
        if (use_io) {
            for (const Tok& t : batch_io.tk) { info.push_back((short)t.adv); info.push_back((short)t.jump); info.push_back((short)t.byte); info.push_back((short)t.out); }
            for (size_t pc = 0; pc < batch_io.store8.size(); pc++) pcf.push_back((unsigned char)(batch_io.store8[pc] | ((batch_io.wait_pc[pc] == 1) << 1)));
        }
        std::function<void(int, const TmkCudaResult*, const unsigned short*)> emit = [&](int j, const TmkCudaResult* cr, const unsigned short* toks) {
            if (outputs_only) { std::vector<unsigned short> v(toks, toks + cr->tokens); write_tokens(j, v); }
            else write_trace(io[j].second.c_str(), tnames, m.name, toks, cr->tokens);
            Result r; r.prompt = (int)(off[j + 1] - off[j]); r.generated = cr->generated; r.seconds = cr->seconds;
            r.halted = cr->status == TMK_CUDA_HALTED; r.aborted = cr->status == TMK_CUDA_MAX_TOKENS ? "max_tokens" : nullptr;
            done[j] = 1;
            report(j, r);
        };
        std::vector<int> rom; bool rom_fits = true;   // the device ROM holds 32-bit values
        for (const Fused::Rom& r : g_rom) { rom.push_back(r.op); for (long long v : r.v) { rom.push_back((int)v); rom_fits = rom_fits && v == (int)v; } }
        TmkCudaRun cr{};
        cr.nrom = TMK_NROM; cr.rom = rom.data(); cr.rom_rows = (long)g_rom.size(); cr.vocab = m.V;
        cr.tok_info = use_io ? info.data() : nullptr; cr.npc = (long)pcf.size(); cr.pc_flags = pcf.data();
        cr.byte_id = batch_io.byte_id.data(); cr.input = (const unsigned char*)batch_io.input.data(); cr.input_n = (long)batch_io.input.size();
        cr.start = TMK_START; cr.stop = m.stop; cr.max_gen = max_gen;
        cr.n = (int)io.size(); cr.prompt = prompt.data(); cr.prompt_off = off.data(); cr.threads = std::max(1, jobs);
        cr.emit = [](void* c, int j, const TmkCudaResult* r, const unsigned short* t) { (*(decltype(emit)*)c)(j, r, t); }; cr.ctx = &emit;
        std::vector<TmkCudaResult> cres(io.size()); char err[256] = "a ROM value needs more than 32 bits";
        if (!rom_fits || clib.run(&cr, cres.data(), err, sizeof err) != 0) fprintf(stderr, "tmk_engine: cuda run failed (%s); the other sessions run on the CPU\n", err);
        reruns = (long)std::count(done.begin(), done.end(), 0);
    }
#endif
    auto worker = [&]() {
        while (true) {
            int j = next.fetch_add(1);
            if (j >= (int)io.size()) return;
            if (done[j]) continue;
            std::vector<int> ids = read_ids(j);
            LiveIO lio = batch_io;
            Result r = run_session(m, ids, max_gen, threads, par_min, stream && io.size() == 1, use_io ? &lio : nullptr);
            std::vector<unsigned short> toks(ids.begin(), ids.end());   // a vocabulary is under 2^16 tokens (checked at load)
            write_tokens(j, toks);
            report(j, r);
        }
    };
    std::vector<std::thread> ws;
    int nw = std::max(1, std::min(jobs, (int)io.size()));
    for (int w = 0; w < nw; w++) ws.emplace_back(worker);
    for (auto& t : ws) t.join();
    printf("{\"wall_seconds\": %.4f, \"jobs\": %d, \"workers\": %d, \"threads_per_job\": %d%s}\n", secs(T0, Clock::now()), (int)io.size(), nw, threads,
           device == "cuda" ? (", \"cpu_reruns\": " + std::to_string(reruns)).c_str() : "");
    return failed ? 2 : 0;
}
