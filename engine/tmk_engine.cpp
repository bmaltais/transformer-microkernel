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
 *   - --input FILE : non-interactive input bytes for wait_input (then 0).
 *
 * Usage: tmk_engine model.bin [--threads N] [--jobs N] [--max-gen N] [--stream]
 *                   [--program prog.txt [--interactive | --input FILE]]
 *                   in1.tok out1.trace [in2.tok out2.trace ...]
 * Each .tok file holds whitespace separated prompt tokens. Each output file
 * receives the full token sequence (prompt + generated). One JSON line per job
 * is printed to stdout.
 */
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "hull2d_cht.h"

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

struct SLayer {
    CSR qkv, out;
    std::vector<Neuron> nr;
    std::vector<double> nval; std::vector<int> ncol;
};

struct Model {
    int V, D, L, H, F, stop;
    std::vector<std::string> name;
    std::unordered_map<std::string, int> id;
    std::vector<double> emb;
    std::vector<SLayer> ly;
    CSR head;
    std::vector<std::vector<TieBreak>> head_tb;
    long nnz = 0;
};

static void load(Model& m, const char* path) {
    FILE* f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(1); }
    int32_t h[6];
    if (fread(h, 4, 6, f) != 6) { fprintf(stderr, "bad header\n"); exit(1); }
    m.V = h[0]; m.D = h[1]; m.L = h[2]; m.H = h[3]; m.F = h[4]; m.stop = h[5];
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
    const SLayer* layer = nullptr; const double* x = nullptr; int D = 0;
    std::vector<std::vector<double>> part;
    std::vector<int> cut;  // neuron ranges per worker

    void work(int w) {
        const SLayer& s = *layer;
        double* o = part[w].data();
        std::fill(o, o + D, 0.0);
        const double* nv = s.nval.data(); const int* nc = s.ncol.data();
        for (int j = cut[w]; j < cut[w + 1]; j++) {
            const Neuron& n = s.nr[j];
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
                seen = g;
                work(w);
                done.fetch_add(1, std::memory_order_acq_rel);
            }
        });
    }
    void run(const SLayer* l, const double* xx) {
        layer = l; x = xx;
        int N = (int)l->nr.size();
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
    std::vector<char> wait_pc;  // per program counter: the "i32.const 5; output" of getc_in (only these signal wait_input)
    std::vector<Tok> tk;        // per vocab id
    std::vector<int> byte_id;   // byte value -> token id ("xx")
    bool interactive = false;
    std::string input;          // pending input bytes (non-interactive: whole stream)
    size_t in_pos = 0;
    long waits = 0, injected = 0;
};

static void load_program_ops(LiveIO& io, const char* path) {
    std::ifstream f(path); std::string t; bool in = false; int k = 0;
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
        io.wait_pc.push_back(pc > 0 && ops[pc] == "output" && ops[pc - 1] == "i32.const" && imms[pc - 1] == 5);
    }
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
struct Result { int prompt = 0, generated = 0; double seconds = 0; bool halted = false; };

static Result run_session(const Model& m, std::vector<int>& ids, long max_gen, int threads, int par_min, bool stream, LiveIO* io = nullptr) {
    int D = m.D, L = m.L, H = m.H;
    std::vector<HardAttentionHead> hulls(L * H);
    std::vector<double> x(D), qkv(3 * D), ho(D), ao(D), fo(D);
    Pool pool;
    if (threads > 1) pool.start(threads, D);
    Result r; r.prompt = (int)ids.size();
    ids.reserve(ids.size() + std::min<long>(max_gen, 50000000));
    auto t0 = Clock::now();
    int seq = 0;
    // cursor tracking (only with --program): mirrors fetch_sum(delta_cursor) in the graph
    long cursor = 0; bool at_start = false, awaiting = false; uint32_t last4[4] = {0, 0, 0, 0};
    double blocked = 0; long gen_mark = 0; auto seg0 = Clock::now();
    for (size_t pos = 0; pos < ids.size(); pos++) {
        if (io) {
            const Tok& t = io->tk[ids[pos]];
            if (t.byte >= 0) { last4[0] = last4[1]; last4[1] = last4[2]; last4[2] = last4[3]; last4[3] = (uint32_t)t.byte; }
            if (t.adv) {
                long off = 0;
                if (t.jump) off = (long)(int32_t)(last4[0] | (last4[1] << 8) | (last4[2] << 16) | (last4[3] << 24));
                // out(05) signals wait_input only when emitted by getc_in's output instruction
                if (t.out == 5 && cursor >= 0 && cursor < (long)io->wait_pc.size() && io->wait_pc[cursor]) awaiting = true;
                cursor += 1 + off;
                at_start = true;
            } else at_start = false;
            if (t.out >= 0 && t.out != 5 && io->interactive) { fputc(t.out, stdout); }
            if (t.out == 5 && !awaiting && io->interactive) { fputc(0x1a, stdout); }  // user data 0x05 -> SUB, never a wait signal
        }
        const double* e = m.emb.data() + (size_t)ids[pos] * D;
        std::copy(e, e + D, x.data());
        x[0] += pos; x[1] += 1.0 / std::log(2.0) - 1.0 / std::log((double)(pos + 2)); x[2] += (double)pos * pos;
        for (int l = 0; l < L; l++) {
            const SLayer& s = m.ly[l];
            s.qkv.mv(x.data(), qkv.data());
            double *q = qkv.data(), *k = q + D, *v = k + D;
            for (int hh = 0; hh < H; hh++) {
                TieBreak tb = m.head_tb.empty() ? TieBreak::AVERAGE : m.head_tb[l][hh];
                hulls[l * H + hh].insert(&k[hh * 2], &v[hh * 2], seq);
                hulls[l * H + hh].query(&q[hh * 2], tb, &ho[hh * 2]);
            }
            seq++;
            s.out.mv(ho.data(), ao.data());
            for (int i = 0; i < D; i++) x[i] += ao[i];
            if (threads > 1 && (int)s.nr.size() >= par_min) {
                pool.run(&s, x.data());
                std::fill(fo.begin(), fo.end(), 0.0);
                for (int w = 0; w < threads; w++) for (int i = 0; i < D; i++) fo[i] += pool.part[w][i];
            } else {
                std::fill(fo.begin(), fo.end(), 0.0);
                const double* nv = s.nval.data(); const int* nc = s.ncol.data();
                for (const Neuron& n : s.nr) {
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
        if (pos + 1 == ids.size()) {
            if (r.generated >= max_gen) break;
            int best = 0; double bs = -1e300;
            for (int i = 0; i < m.head.rows; i++) { double sc = m.head.dot(i, x.data()); if (sc > bs) { bs = sc; best = i; } }
            if (io && awaiting && at_start && cursor >= 0 && cursor < (long)io->store8.size() && io->store8[cursor]) {
                // wait_input: inject the next host byte as this store8's value token
                if (io->in_pos >= io->input.size() && io->interactive) {
                    auto b0 = Clock::now();
                    fputc(5, stdout);
                    printf("{\"wait\": %ld, \"generated\": %d, \"segment_generated\": %ld, \"segment_seconds\": %.4f, \"context\": %zu}\n",
                           io->waits, r.generated, r.generated - gen_mark, secs(seg0, b0) , ids.size());
                    fflush(stdout);
                    io->waits++;
                    io->input.clear(); io->in_pos = 0;
                    std::string line; int ch; bool eof = true;
                    while ((ch = fgetc(stdin)) != EOF) { eof = false; if (ch == '\n') break; line.push_back((char)ch); }
                    if (!eof) { io->input = line; io->input.push_back('\n'); }
                    auto b1 = Clock::now(); blocked += secs(b0, b1); seg0 = b1; gen_mark = r.generated;
                }
                int v = io->in_pos < io->input.size() ? (unsigned char)io->input[io->in_pos++] : 0;
                if (io->byte_id[v] < 0) { fprintf(stderr, "no byte token for 0x%02x\n", v); exit(3); }
                best = io->byte_id[v];
                awaiting = false;
                io->injected++;
            }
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

int main(int argc, char** argv) {
    if (argc < 4) { fprintf(stderr, "usage: %s model.bin [--threads N] [--jobs N] [--max-gen N] [--par-min N] [--stream] in.tok out.trace ...\n", argv[0]); return 1; }
    int threads = 1, jobs = 1, par_min = 1024; long max_gen = 50000000; bool stream = false, interactive = false;
    std::string program, input_file;
    std::vector<std::pair<std::string, std::string>> io;
    std::vector<std::string> pos;
    for (int i = 2; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--threads") threads = atoi(argv[++i]);
        else if (a == "--jobs") jobs = atoi(argv[++i]);
        else if (a == "--max-gen") max_gen = atol(argv[++i]);
        else if (a == "--par-min") par_min = atoi(argv[++i]);
        else if (a == "--stream") stream = true;
        else if (a == "--program") program = argv[++i];
        else if (a == "--interactive") interactive = true;
        else if (a == "--input") input_file = argv[++i];
        else pos.push_back(a);
    }
    if (pos.size() % 2) { fprintf(stderr, "inputs must be in.tok out.trace pairs\n"); return 1; }
    for (size_t i = 0; i < pos.size(); i += 2) io.push_back({pos[i], pos[i + 1]});

    auto tl = Clock::now();
    Model m; load(m, argv[1]);
    double tload = secs(tl, Clock::now());
    long neurons = 0; for (auto& s : m.ly) neurons += s.nr.size();
    if (interactive && (program.empty() || io.size() != 1)) { fprintf(stderr, "--interactive needs --program and exactly one in.tok out.trace pair\n"); return 1; }
    if (interactive) {   // one live session; no banner on stdout (stdout carries kernel output)
        LiveIO lio; lio.interactive = true; load_program_ops(lio, program.c_str()); classify(lio, m);
        std::ifstream fin(io[0].first); std::vector<int> ids; std::string tok;
        while (fin >> tok) { auto it = m.id.find(tok); if (it == m.id.end()) { fprintf(stderr, "unknown token '%s'\n", tok.c_str()); return 1; } ids.push_back(it->second); }
        Result r = run_session(m, ids, max_gen, threads, par_min, false, &lio);
        FILE* fo = fopen(io[0].second.c_str(), "w");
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
    printf("{\"model\": {\"vocab\": %d, \"d_model\": %d, \"layers\": %d, \"heads\": %d, \"d_ffn\": %d, \"live_neurons\": %ld, \"sparse_nnz\": %ld, \"load_seconds\": %.3f}}\n",
           m.V, m.D, m.L, m.H, m.F, neurons, m.nnz, tload);
    fflush(stdout);

    std::atomic<int> next{0};
    std::mutex mu;
    int failed = 0;
    auto T0 = Clock::now();
    auto worker = [&]() {
        while (true) {
            int j = next.fetch_add(1);
            if (j >= (int)io.size()) return;
            std::ifstream fin(io[j].first);
            std::vector<int> ids; std::string tok;
            while (fin >> tok) { auto it = m.id.find(tok); if (it == m.id.end()) { fprintf(stderr, "unknown token '%s'\n", tok.c_str()); exit(1); } ids.push_back(it->second); }
            LiveIO lio = batch_io;
            Result r = run_session(m, ids, max_gen, threads, par_min, stream && io.size() == 1, use_io ? &lio : nullptr);
            FILE* fo = fopen(io[j].second.c_str(), "w");
            for (size_t i = 0; i < ids.size(); i++) { fputs(m.name[ids[i]].c_str(), fo); fputc(i + 1 == ids.size() ? '\n' : ' ', fo); }
            fclose(fo);
            std::lock_guard<std::mutex> g(mu);
            if (!r.halted) failed++;
            printf("{\"job\": %d, \"prompt_tokens\": %d, \"generated_tokens\": %d, \"seconds\": %.4f, \"tok_per_s\": %.1f, \"halted\": %s}\n",
                   j, r.prompt, r.generated, r.seconds, r.generated / std::max(r.seconds, 1e-9), r.halted ? "true" : "false");
            fflush(stdout);
        }
    };
    std::vector<std::thread> ws;
    int nw = std::max(1, std::min(jobs, (int)io.size()));
    for (int w = 0; w < nw; w++) ws.emplace_back(worker);
    for (auto& t : ws) t.join();
    printf("{\"wall_seconds\": %.4f, \"jobs\": %d, \"workers\": %d, \"threads_per_job\": %d}\n", secs(T0, Clock::now()), (int)io.size(), nw, threads);
    return failed ? 2 : 0;
}
