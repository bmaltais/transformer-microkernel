#pragma once
/*
 * cuda_host.h - the C ABI of build-out/libtmk_cuda.so (engine/tmk_cuda.cu) and the engine's loader for it.
 * The engine never links CUDA: it dlopens the library, and only when the library carries the engine's TMK_CIRCUIT_HASH.
 * One run = many independent batch sessions, one GPU thread each; the library hands every finished session's tokens
 * to `emit`, from several threads. A session it cannot run exactly gets status TMK_CUDA_RERUN and is left to the CPU.
 */
#include <stddef.h>

extern "C" {
struct TmkCudaResult { int status; int generated; int tokens; double seconds; };
enum { TMK_CUDA_HALTED = 0, TMK_CUDA_MAX_TOKENS = 1, TMK_CUDA_RERUN = 2 };

struct TmkCudaRun {
    int nrom; const int* rom; long rom_rows;            // cursor ROM: rows of 1 + nrom ints (op, v[nrom])
    int vocab; const short* tok_info;                    // vocab x 4: adv, jump, byte, out; null = no program (no wait_input)
    long npc; const unsigned char* pc_flags;             // per program counter: 1 = store8, 2 = wait_input
    const int* byte_id;                                  // 256: byte value -> token id, -1 = none
    const unsigned char* input; long input_n;            // bytes wait_input reads; 0 after the end
    int start, stop; long max_gen;                       // token ids; `start` must come first and only first
    int n; const int* prompt; const long* prompt_off;    // n sessions, prompt token ids, n + 1 offsets
    int threads;                                         // host threads that call emit
    void (*emit)(void* ctx, int session, const TmkCudaResult* res, const unsigned short* toks);
    void* ctx;
};

const char* tmk_cuda_circuit_hash(void);
int tmk_cuda_usable(void);                               // 1 when a CUDA device can be opened
struct TmkCudaInfo { int count; char name[256]; long long vram, vram_free; int l2_kb; };
int tmk_cuda_info(TmkCudaInfo* out);                     // device 0, the one a run uses; 0 = ok
int tmk_cuda_run(const TmkCudaRun* run, TmkCudaResult* results, char* err, size_t err_n);   // 0 = ok
}

#ifndef __CUDACC__
#include <dlfcn.h>
#include <cstdio>
#include <cstdlib>
#include <algorithm>
#include <cstring>
#include <string>
#include <vector>
#include <unistd.h>

// `auto` uses the GPU from this many sessions. Measured with 345k-token sessions (bench/engine_bench.py's SCRIPT), the GPU
// finishes a batch in about 0.45 s whatever its size up to 1000 sessions, and the CPU with `jobs` workers overtakes that at
// about 50, 130 and 230 sessions for 1, 4 and 12 jobs. Shorter sessions cross over later; what a wrong guess costs is that 0.45 s.
constexpr long CUDA_AUTO_BASE = 40, CUDA_AUTO_PER_JOB = 20;
inline long cuda_auto_min_sessions(int jobs) { return CUDA_AUTO_BASE + CUDA_AUTO_PER_JOB * std::max(1, jobs); }

struct CudaLib {
    void* h = nullptr;
    int (*run)(const TmkCudaRun*, TmkCudaResult*, char*, size_t) = nullptr;
    int (*info)(TmkCudaInfo*) = nullptr;

    // Loads libtmk_cuda.so from the engine's own directory; empty `why` on success, else the reason.
    bool open(const char* circuit_hash, std::string& why) {
        char exe[4096]; ssize_t k = readlink("/proc/self/exe", exe, sizeof exe - 1);
        std::string dir = k > 0 ? std::string(exe, (size_t)k) : std::string(".");
        dir = dir.substr(0, dir.find_last_of('/') + 1);
        h = dlopen((dir + "libtmk_cuda.so").c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!h) { why = "libtmk_cuda.so is not built or does not load"; return false; }
        auto hash = (const char* (*)())dlsym(h, "tmk_cuda_circuit_hash");
        auto usable = (int (*)())dlsym(h, "tmk_cuda_usable");
        run = (int (*)(const TmkCudaRun*, TmkCudaResult*, char*, size_t))dlsym(h, "tmk_cuda_run");
        info = (int (*)(TmkCudaInfo*))dlsym(h, "tmk_cuda_info");
        if (!hash || !usable || !run || !info) { why = "libtmk_cuda.so lacks the expected entry points"; return false; }
        if (strcmp(hash(), circuit_hash) != 0) { why = "libtmk_cuda.so was built for another circuit"; return false; }
        if (!usable()) { why = "no usable CUDA device"; return false; }
        return true;
    }
    ~CudaLib() { if (h) dlclose(h); }
};

// Token names in fixed 32-byte slots, so a trace is written with one branch-free copy per token.
struct TraceNames {
    static constexpr size_t SLOT = 32;
    std::vector<char> slot; std::vector<unsigned char> len; size_t longest = 0;
    explicit TraceNames(const std::vector<std::string>& names) : slot(names.size() * SLOT, 0), len(names.size()) {
        for (size_t i = 0; i < names.size(); i++) {
            longest = std::max(longest, names[i].size());
            len[i] = (unsigned char)std::min<size_t>(names[i].size(), SLOT - 1);
            memcpy(&slot[i * SLOT], names[i].data(), len[i]);
        }
    }
};

// Writes one trace file: the token names, space separated, newline at the end.
inline void write_trace(const char* path, const TraceNames& nm, const std::vector<std::string>& names, const unsigned short* toks, int n) {
    static thread_local std::vector<char> buf;
    buf.resize((size_t)n * (std::max<size_t>(nm.longest, 1) + 1) + TraceNames::SLOT);
    char* o = buf.data();
    if (nm.longest < TraceNames::SLOT) for (int i = 0; i < n; i++) { memcpy(o, &nm.slot[(size_t)toks[i] * TraceNames::SLOT], TraceNames::SLOT); o += nm.len[toks[i]]; *o++ = ' '; }
    else for (int i = 0; i < n; i++) { const std::string& s = names[toks[i]]; memcpy(o, s.data(), s.size()); o += s.size(); *o++ = ' '; }
    if (n) o[-1] = '\n';
    FILE* f = fopen(path, "w");
    if (!f) { perror(path); exit(1); }
    fwrite(buf.data(), 1, (size_t)(o - buf.data()), f);
    fclose(f);
}
#endif
