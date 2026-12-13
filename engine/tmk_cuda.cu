/*
 * tmk_cuda.cu - the compiled circuit (build-out/tmk_circuit.h) on the GPU, many batch sessions at once.
 * One GPU thread = one session. A kernel launch advances every running session by a token budget and ends within
 * about 20 ms (the desktop shares this GPU); session state stays in VRAM between launches.
 *
 * The result is token-exact with engine/fused.h. A session the device cannot run exactly (a key outside its window, a
 * full token buffer, an out-of-range value) is marked TMK_CUDA_RERUN and the engine runs it again on the CPU.
 *
 * Per session: tokens (uint16; the position feature is derived from the token), and per map a dense key window of
 * 32-bit cells {write position + 1, value}, interleaved over the 32 sessions of a warp so lock-step sessions read one
 * line, plus an occupancy bitmap for "nearest written key" reads of keys never written (same rule as Fused::nearest).
 */
#include <cuda_runtime.h>
#include <algorithm>
#include <chrono>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <vector>
#include "cuda_host.h"

typedef long long i64;
#define TMK_CONST static constexpr
#define TMK_LET [[maybe_unused]] const i64
#include "tmk_circuit.h"

// The position feature of a token is derived from the token (hist[pos] = e[0] - 1), so the circuit must say exactly that.
#define TMK_STR2(x) #x
#define TMK_STR(x) TMK_STR2(x)
static_assert(TMK_NHIST == 1 && TMK_NREG >= 1, "tmk_cuda.cu: the history layout of this circuit is not supported");
constexpr bool same(const char* a, const char* b) { return *a == *b && (!*a || same(a + 1, b + 1)); }
static_assert(same(TMK_STR(TMK_CIRCUIT_HIST), "TMK_HIST_PUT(0, (i64)e[0] - 1);"), "tmk_cuda.cu: the history feature changed");

namespace {

// ---- layout. Windows are the key ranges of the current circuit (largest keys seen: 6, 4628, 50583, 71 over boot, tas, tc; the window of the memory map covers its small buffers and the first files);
// a key outside its window sends the session back to the CPU.
static_assert(TMK_NMAP == 4 && TMK_MEM == 2 && TMK_MAP_VALS[0] == 2 && TMK_MAP_VALS[1] == 1, "tmk_cuda.cu: window sizes are measured for this circuit");
constexpr int WIN[TMK_NMAP] = {256, 16384, 1 << 21, 256};
// The bake's solver may shift every key of a map by a small constant (a build with START keys at -3 sent every session back to
// the CPU). Lookups depend only on key differences, so a window starts at -ORIGIN and cells are indexed by key + ORIGIN.
constexpr int ORIGIN = 64;
constexpr int ROMW = ((1 + TMK_NROM) + 3) & ~3;       // ints per ROM row
constexpr int MAX_CAP = 1 << 22;                      // tokens per session: the 23-bit write position of a cell

struct C2 { i64 v0; int v1; int at; };                // two-valued cell
constexpr size_t cell_bytes(int g) { return TMK_MAP_VALS[g] == 1 ? 4 : sizeof(C2); }
constexpr size_t bm_words(int g) { return (size_t)WIN[g] / 64; }
template <int g> constexpr int W = WIN[g];
template <int g> constexpr size_t BMW = (size_t)WIN[g] / 64;
struct Rom { int op; int v[TMK_NROM]; };

enum { RUN = 0, HALT = 1, MAXGEN = 2, RERUN = 3 };
struct Sess {
    i64 reg[TMK_NREG], sum[TMK_NSUM], cursor;
    int lo[TMK_NMAP], hi[TMK_NMAP];
    int pos, ntok, generated, status, in_pos;
    uint32_t last4; int at_start, awaiting;
};

struct Params {
    char* map[TMK_NMAP]; uint64_t* bm[TMK_NMAP]; uint16_t* tok; Sess* st;
    int n, cap, use_io, start, stop, input_n; long npc; i64 max_gen;
    const int* rom; long rom_rows;
    const short* tok_info; const unsigned char* pc_flags; const int* byte_id; const unsigned char* input;
    const int* prompt; const long* prompt_off;
    int* running;
};
__constant__ Params P;
__device__ short d_hist[TMK_VOCAB];
__device__ short d_emb[TMK_VOCAB][TMK_NEMB];
__device__ short d_byte_ids[2][256];
__device__ short d_out_ids[256];

struct Ent { int at; i64 v[2]; };

// cell of session (grp, lane) for a key inside the window
template <int g> __device__ __forceinline__ size_t ix(int grp, int lane, i64 k) {
    return (((size_t)grp * W<g> + (size_t)k) << 5) + lane;
}
template <int g> __device__ __forceinline__ Ent ld(int grp, int lane, i64 k) {
    Ent e;
    if constexpr (TMK_MAP_VALS[g] == 1) {
        const uint32_t w = ((const uint32_t*)P.map[g])[ix<g>(grp, lane, k)];
        e.at = (int)(w >> 9); e.v[0] = (int)(w << 23) >> 23; e.v[1] = 0;
    } else {
        const C2 c = ((const C2*)P.map[g])[ix<g>(grp, lane, k)];
        e.at = c.at; e.v[0] = c.v0; e.v[1] = c.v1;
    }
    return e;
}
// latest of the two nearest written keys on a tie; takes plain values so the caller's state stays in registers
template <int g> __device__ __noinline__ Ent nearest(const uint64_t* bm, int grp, int lane, int lo, int hi, i64 q) {
    Ent a{0, {0, 0}}, b{0, {0, 0}}; i64 ka = 0, kb = 0;
    if (hi >= 0) {
        i64 k = q < hi ? q : hi;
        if (k >= lo) {
            for (i64 w = k >> 6; w >= (lo >> 6); w--) {
                uint64_t m = bm[w];
                if (w == (k >> 6)) m &= (2ull << (k & 63)) - 1;
                if (m) { ka = w * 64 + 63 - __clzll(m); a = ld<g>(grp, lane, ka); break; }
            }
        }
        k = q > lo ? q : lo;
        if (k <= hi) {
            for (i64 w = k >> 6; w <= (hi >> 6); w++) {
                uint64_t m = bm[w];
                if (w == (k >> 6)) m &= ~0ull << (k & 63);
                if (m) { kb = w * 64 + __ffsll((long long)m) - 1; b = ld<g>(grp, lane, kb); break; }
            }
        }
    }
    if (!a.at) return b;
    if (!b.at) return a;
    const i64 da = q - ka, db = kb - q;
    return da < db ? a : db < da ? b : a.at >= b.at ? a : b;
}

struct Ctx {
    i64 reg[TMK_NREG], sum[TMK_NSUM];
    int lo[TMK_NMAP], hi[TMK_NMAP];
    const uint16_t* tok;
    i64 hc, h[4];                       // position features of this token and of the 4 before it, in registers
    int s, grp, lane, fault;

    __device__ Ctx(int session, const Sess& st) : tok(P.tok + (size_t)session * P.cap), s(session), grp(session >> 5), lane(session & 31), fault(0) {
        hc = 0;
        for (int k = 1; k <= 4; k++) h[k - 1] = st.pos - k <= 0 ? 0 : d_hist[tok[st.pos - k]];
        for (int i = 0; i < TMK_NREG; i++) reg[i] = st.reg[i];
        for (int i = 0; i < TMK_NSUM; i++) sum[i] = st.sum[i];
        for (int g = 0; g < TMK_NMAP; g++) { lo[g] = st.lo[g]; hi[g] = st.hi[g]; }
    }
    __device__ void save(Sess& st) const {
        for (int i = 0; i < TMK_NREG; i++) st.reg[i] = reg[i];
        for (int i = 0; i < TMK_NSUM; i++) st.sum[i] = sum[i];
        for (int g = 0; g < TMK_NMAP; g++) { st.lo[g] = lo[g]; st.hi[g] = hi[g]; }
    }

    // ---- maps
    template <int g> __device__ __forceinline__ uint64_t* bits() const { return P.bm[g] + (size_t)s * BMW<g>; }
    template <int g> __device__ __forceinline__ Ent load(i64 k) const { return ld<g>(grp, lane, k); }
    template <int g> __device__ __forceinline__ void put(i64 k, i64 v0, i64 v1, int at) {
        k += ORIGIN;
        if ((uint64_t)k >= (uint64_t)W<g>) { fault = 1; return; }
        if constexpr (TMK_MAP_VALS[g] == 1) {
            if (v0 < -256 || v0 > 255) { fault = 1; return; }
            ((uint32_t*)P.map[g])[ix<g>(grp, lane, k)] = ((uint32_t)at << 9) | ((uint32_t)v0 & 511u);
        } else {
            if (v1 != (int)v1) { fault = 1; return; }
            ((C2*)P.map[g])[ix<g>(grp, lane, k)] = C2{v0, (int)v1, at};
        }
        bits<g>()[k >> 6] |= 1ull << (k & 63);
        if (k < lo[g]) lo[g] = (int)k;
        if (k > hi[g]) hi[g] = (int)k;
    }
    template <int g, int n> __device__ __forceinline__ i64 read(i64 q) const {
        q += ORIGIN;
        if ((uint64_t)q < (uint64_t)W<g>) { const Ent e = load<g>(q); if (e.at) return e.v[n]; }
        return nearest<g>(bits<g>(), grp, lane, lo[g], hi[g], q).v[n];
    }
    template <int g, int n> __device__ __forceinline__ i64 hit(i64 q) const {
        q += ORIGIN;
        if ((uint64_t)q >= (uint64_t)W<g>) return 0;
        const Ent e = load<g>(q);
        return e.at ? e.v[n] : 0;
    }
    __device__ __forceinline__ i64 hist_at(i64 q, i64 pos) const {      // hist[clamp(q, 0, pos)]
        const i64 d = pos - q;
        if (d <= 0) return hc;
        if (d <= 4) return d == 1 ? h[0] : d == 2 ? h[1] : d == 3 ? h[2] : h[3];
        return q <= 0 ? 0 : d_hist[tok[q]];
    }
    __device__ __forceinline__ void advance() { h[3] = h[2]; h[2] = h[1]; h[1] = h[0]; h[0] = hc; }
    __device__ __forceinline__ Rom rom_row(i64 cur) const {
        const i64 c = cur < 0 ? 0 : cur >= P.rom_rows ? P.rom_rows - 1 : cur;
        const int4* p = (const int4*)(P.rom + (size_t)c * ROMW);
        int w[ROMW];
        for (int i = 0; i < ROMW / 4; i++) { const int4 t = p[i]; w[4 * i] = t.x; w[4 * i + 1] = t.y; w[4 * i + 2] = t.z; w[4 * i + 3] = t.w; }
        Rom r;
        r.op = w[0];
        for (int i = 0; i < TMK_NROM; i++) r.v[i] = w[1 + i];
        return r;
    }

#define TMK_RELU(g, v) ((g) > 0 ? (g) * (v) : 0)
#define TMK_SUM(i) sum[i]
#define TMK_HIST(g, q) hist_at(q, pos)
#define TMK_HIST_PUT(g, v) hc = (v)
#define TMK_REG(g) reg[g]
#define TMK_REG_PUT(g, v) reg[g] = (v)
#define TMK_READ(g, n, q) read<g, n>(q)
#define TMK_HIT(g, n, q) hit<g, n>(q)
#define TMK_PUT1(g, k, v) put<g>(k, v, 0, (int)pos + 1)
#define TMK_PUT2(g, k, v, w) put<g>(k, v, w, (int)pos + 1)
#define TMK_BYTE_ID(z, n) d_byte_ids[z][n]
#define TMK_OUT_ID(n) d_out_ids[n]
#define TMK_FETCH(c) [[maybe_unused]] const i64 cur = (c); const Rom rr = rom_row(cur); const Rom* r = &rr

    __device__ __forceinline__ int step(int token, i64 pos) {
        short e[TMK_NEMB];
        for (int i = 0; i < TMK_NEMB; i++) e[i] = d_emb[token][i];
        TMK_CIRCUIT_STEP
        __builtin_unreachable();
    }
    __device__ __forceinline__ void start() {
        const i64 pos = 0;
        TMK_CIRCUIT_START
    }
};

// ---- one launch: every running session advances by up to `budget` positions
__global__ void __launch_bounds__(64) k_init() {
    const int s = blockIdx.x * blockDim.x + threadIdx.x;
    if (s >= P.n) return;
    Sess st;
    memset(&st, 0, sizeof st);
    for (int g = 0; g < TMK_NMAP; g++) { st.lo[g] = INT_MAX; st.hi[g] = -1; }
    const long a = P.prompt_off[s], len = P.prompt_off[s + 1] - a;
    st.ntok = (int)len;
    st.status = len >= 1 && len < P.cap ? RUN : RERUN;
    uint16_t* tok = P.tok + (size_t)s * P.cap;
    for (long i = 0; i < len && i < P.cap; i++) {
        const int t = P.prompt[a + i];
        tok[i] = (uint16_t)t;
        if ((t == P.start) != (i == 0) || t == P.stop) st.status = RERUN;   // the engine's rule for the circuit (make_fused)
    }
    P.st[s] = st;
}

__global__ void __launch_bounds__(64) k_run(int budget) {
    const int s = blockIdx.x * blockDim.x + threadIdx.x;
    if (s >= P.n) return;
    Sess st = P.st[s];
    if (st.status != RUN) return;
    Ctx c(s, st);
    uint16_t* tok = P.tok + (size_t)s * P.cap;
    int t = tok[st.pos];
    for (; budget > 0 && st.status == RUN; budget--) {
        const int pos = st.pos;
        if (P.use_io) {                                   // cursor tracking, as run_session's
            const short4 ti = ((const short4*)P.tok_info)[t];
            if (ti.z >= 0) st.last4 = (st.last4 >> 8) | ((uint32_t)ti.z << 24);
            if (ti.x) {
                const i64 off = ti.y ? (i64)(int32_t)st.last4 : 0;
                if (ti.w == 5 && st.cursor >= 0 && st.cursor < P.npc && (P.pc_flags[st.cursor] & 2)) st.awaiting = 1;
                st.cursor += 1 + off;
                st.at_start = 1;
            } else st.at_start = 0;
        }
        int next = 0;
        if (pos) next = c.step(t, pos); else c.start();
        c.advance();
        if (c.fault) { st.status = RERUN; break; }
        if (pos + 1 == st.ntok) {
            int best = next;
            if (st.generated >= P.max_gen) { st.status = MAXGEN; break; }
            if (P.use_io && st.awaiting && st.at_start && st.cursor >= 0 && st.cursor < P.npc && (P.pc_flags[st.cursor] & 1)) {
                const int v = st.in_pos < P.input_n ? P.input[st.in_pos++] : 0;
                best = P.byte_id[v];
                if (best < 0) { st.status = RERUN; break; }
                st.awaiting = 0;
            }
            if (st.ntok >= P.cap) { st.status = RERUN; break; }
            tok[st.ntok++] = (uint16_t)best;
            st.generated++;
            if (best == P.stop) { st.status = HALT; break; }
            t = best;
        } else t = tok[pos + 1];
        st.pos = pos + 1;
    }
    c.save(st);
    P.st[s] = st;
    if (st.status == RUN) atomicAdd(P.running, 1);
}

// ---- host
#define CK(x) do { cudaError_t e_ = (x); if (e_ != cudaSuccess) { snprintf(err, err_n, "%s: %s", #x, cudaGetErrorString(e_)); return 1; } } while (0)

template <class T> struct Dev {
    T* p = nullptr;
    Dev() = default;
    Dev(const Dev&) = delete;
    cudaError_t alloc(size_t n) { return cudaMalloc((void**)&p, std::max<size_t>(n * sizeof(T), 1)); }
    cudaError_t upload(const T* h, size_t n) { cudaError_t e = alloc(n); return e != cudaSuccess || n == 0 ? e : cudaMemcpy(p, h, n * sizeof(T), cudaMemcpyHostToDevice); }
    ~Dev() { if (p) cudaFree(p); }
};

struct Pinned { uint16_t* p = nullptr; ~Pinned() { if (p) cudaFreeHost(p); } };

double now() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

}  // namespace

extern "C" const char* tmk_cuda_circuit_hash(void) { return TMK_CIRCUIT_HASH; }

extern "C" int tmk_cuda_usable(void) {
    int n = 0;
    return cudaGetDeviceCount(&n) == cudaSuccess && n > 0 && cudaSetDevice(0) == cudaSuccess && cudaFree(nullptr) == cudaSuccess;
}

extern "C" int tmk_cuda_info(TmkCudaInfo* out) {
    cudaDeviceProp d; size_t free_b = 0, total_b = 0;
    if (cudaGetDeviceCount(&out->count) != cudaSuccess || cudaSetDevice(0) != cudaSuccess || cudaGetDeviceProperties(&d, 0) != cudaSuccess
        || cudaMemGetInfo(&free_b, &total_b) != cudaSuccess) return 1;
    snprintf(out->name, sizeof out->name, "%s", d.name);
    out->vram = (long long)total_b; out->vram_free = (long long)free_b; out->l2_kb = d.l2CacheSize >> 10;
    return 0;
}

extern "C" int tmk_cuda_run(const TmkCudaRun* run, TmkCudaResult* res, char* err, size_t err_n) {
    constexpr double TARGET_MS = 15;
    constexpr size_t RESERVE = (size_t)2 << 30;           // VRAM left to the desktop
    if (run->nrom != TMK_NROM || run->vocab != TMK_VOCAB) { snprintf(err, err_n, "model does not match the circuit"); return 1; }
    CK(cudaSetDevice(0));
    size_t free_b = 0, total_b = 0;
    CK(cudaMemGetInfo(&free_b, &total_b));

    // tables
    std::vector<short> hist(TMK_VOCAB);
    for (int t = 0; t < TMK_VOCAB; t++) hist[t] = (short)(TMK_EMB[t][0] - 1);
    CK(cudaMemcpyToSymbol(d_hist, hist.data(), sizeof(short) * TMK_VOCAB));
    CK(cudaMemcpyToSymbol(d_emb, TMK_EMB, sizeof TMK_EMB));
    CK(cudaMemcpyToSymbol(d_byte_ids, TMK_BYTE_IDS, sizeof TMK_BYTE_IDS));
    CK(cudaMemcpyToSymbol(d_out_ids, TMK_OUT_IDS, sizeof TMK_OUT_IDS));
    std::vector<int> rom((size_t)run->rom_rows * ROMW, 0);
    for (long i = 0; i < run->rom_rows; i++) memcpy(&rom[(size_t)i * ROMW], run->rom + (size_t)i * (1 + TMK_NROM), sizeof(int) * (1 + TMK_NROM));
    Dev<int> d_rom; CK(d_rom.upload(rom.data(), rom.size()));
    Dev<short> d_ti; Dev<unsigned char> d_pcf, d_input; Dev<int> d_byte_id, d_running;
    if (run->tok_info) {
        CK(d_ti.upload(run->tok_info, (size_t)run->vocab * 4));
        CK(d_pcf.upload(run->pc_flags, (size_t)run->npc));
        CK(d_input.upload(run->input, (size_t)run->input_n));
        CK(d_byte_id.upload(run->byte_id, 256));
    }
    CK(d_running.alloc(1));

    // sizes: one wave holds as many sessions as the VRAM budget allows
    size_t per = sizeof(Sess);
    for (int g = 0; g < TMK_NMAP; g++) per += cell_bytes(g) * WIN[g] + bm_words(g) * 8;
    const size_t fixed = rom.size() * 4 + (size_t)run->npc + (size_t)run->input_n + (size_t)(run->prompt_off[run->n]) * 6 + (64u << 20);
    if (free_b < RESERVE + fixed) { snprintf(err, err_n, "not enough free VRAM"); return 1; }
    const size_t budget = free_b - RESERVE - fixed;
    int cap = MAX_CAP >> 2;                                // 1M tokens when everything fits in one wave, else 512K
    if ((size_t)run->n * (per + (size_t)cap * 2) > budget) cap >>= 1;
    if (const char* c = getenv("TMK_CUDA_CAP")) cap = (int)std::min<long>(MAX_CAP, std::max(64L, atol(c)));   // tokens per session; tests force the CPU rerun with it
    per += (size_t)cap * 2;
    int wave = (int)std::min<size_t>((size_t)run->n, budget / per);
    if (wave < std::min(run->n, 32)) { snprintf(err, err_n, "not enough free VRAM for 32 sessions"); return 1; }
    if (wave < run->n) wave &= ~31;
    const int wave_pad = (wave + 31) & ~31;

    Params p;
    memset(&p, 0, sizeof p);
    std::vector<Dev<char>> maps(TMK_NMAP); std::vector<Dev<uint64_t>> bms(TMK_NMAP);
    for (int g = 0; g < TMK_NMAP; g++) {
        CK(maps[g].alloc(cell_bytes(g) * WIN[g] * (size_t)wave_pad)); p.map[g] = maps[g].p;
        CK(bms[g].alloc(bm_words(g) * (size_t)wave_pad)); p.bm[g] = bms[g].p;
    }
    Dev<uint16_t> d_tok; CK(d_tok.alloc((size_t)cap * wave_pad)); p.tok = d_tok.p;
    Dev<Sess> d_st; CK(d_st.alloc((size_t)wave_pad)); p.st = d_st.p;
    p.cap = cap; p.use_io = run->tok_info != nullptr; p.start = run->start; p.stop = run->stop; p.max_gen = run->max_gen;
    p.input_n = (int)run->input_n; p.npc = run->npc; p.rom = d_rom.p; p.rom_rows = run->rom_rows;
    p.tok_info = d_ti.p; p.pc_flags = d_pcf.p; p.byte_id = d_byte_id.p; p.input = d_input.p; p.running = d_running.p;

    std::vector<Sess> hst((size_t)wave_pad);
    int budget_pos = 256;
    for (int first = 0; first < run->n; first += wave) {
        const int S = std::min(wave, run->n - first);
        const long p0 = run->prompt_off[first], p1 = run->prompt_off[first + S];
        std::vector<int> pr(run->prompt + p0, run->prompt + p1);
        std::vector<long> po((size_t)S + 1);
        for (int i = 0; i <= S; i++) po[(size_t)i] = run->prompt_off[first + i] - p0;
        Dev<int> d_pr; Dev<long> d_po; CK(d_pr.upload(pr.data(), pr.size())); CK(d_po.upload(po.data(), po.size()));
        p.n = S; p.prompt = d_pr.p; p.prompt_off = d_po.p;
        CK(cudaMemcpyToSymbol(P, &p, sizeof p));
        for (int g = 0; g < TMK_NMAP; g++) { CK(cudaMemset(maps[g].p, 0, cell_bytes(g) * WIN[g] * (size_t)wave_pad)); CK(cudaMemset(bms[g].p, 0, bm_words(g) * 8 * (size_t)wave_pad)); }
        k_init<<<(S + 63) / 64, 64>>>();
        CK(cudaGetLastError());

        const double t0 = now();
        for (;;) {
            CK(cudaMemset(d_running.p, 0, sizeof(int)));
            const double l0 = now();
            k_run<<<(S + 63) / 64, 64>>>(budget_pos);
            CK(cudaGetLastError());
            CK(cudaDeviceSynchronize());
            const double ms = (now() - l0) * 1e3;
            int running = 0;
            CK(cudaMemcpy(&running, d_running.p, sizeof running, cudaMemcpyDeviceToHost));
            if (!running) break;
            const double f = std::min(4.0, std::max(0.25, TARGET_MS / std::max(ms, 0.05)));
            budget_pos = (int)std::min(1.0e8, std::max(16.0, budget_pos * f));
        }
        const double secs = now() - t0;

        CK(cudaMemcpy(hst.data(), d_st.p, sizeof(Sess) * (size_t)S, cudaMemcpyDeviceToHost));
        // results, then the tokens of the finished sessions in chunks that two host buffers can hold
        for (int i = 0; i < S; i++) {
            TmkCudaResult& r = res[first + i];
            const Sess& st = hst[(size_t)i];
            r.status = st.status == HALT ? TMK_CUDA_HALTED : st.status == MAXGEN ? TMK_CUDA_MAX_TOKENS : TMK_CUDA_RERUN;
            r.generated = st.generated; r.tokens = st.ntok; r.seconds = secs;
        }
        const size_t chunk_bytes = (size_t)96 << 20;
        Pinned pin[2];
        for (Pinned& x : pin) CK(cudaMallocHost((void**)&x.p, chunk_bytes));
        struct Joined { std::thread t; void join() { if (t.joinable()) t.join(); } ~Joined() { join(); } } emitter;   // joined on every return
        int b = 0;
        for (int i = 0; i < S;) {
            // a chunk: consecutive sessions whose padded rows fit the buffer
            int maxn = 0, j = i;
            while (j < S) { const int nj = std::max(maxn, hst[(size_t)j].ntok); if (j > i && (size_t)(j - i + 1) * nj * 2 > chunk_bytes) break; maxn = nj; j++; }
            const size_t row = (size_t)std::min(maxn, cap);
            if (row * 2 * (size_t)(j - i) > chunk_bytes) { snprintf(err, err_n, "token row too large"); return 1; }
            CK(cudaMemcpy2D(pin[b].p, row * 2, d_tok.p + (size_t)i * cap, (size_t)cap * 2, row * 2, (size_t)(j - i), cudaMemcpyDeviceToHost));
            emitter.join();
            const int lo = i, hi = j; uint16_t* buf = pin[b].p;
            emitter.t = std::thread([&, lo, hi, buf, row]() {
                std::vector<std::thread> ws;
                const int nt = std::max(1, run->threads);
                for (int w = 0; w < nt; w++) ws.emplace_back([&, w]() {
                    for (int k = lo + w; k < hi; k += nt)
                        if (res[first + k].status != TMK_CUDA_RERUN) run->emit(run->ctx, first + k, &res[first + k], buf + (size_t)(k - lo) * row);
                });
                for (auto& t : ws) t.join();
            });
            b ^= 1; i = j;
        }
        emitter.join();
    }
    return 0;
}
