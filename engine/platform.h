#pragma once
/*
 * platform.h - the only place the engine meets the operating system (Linux, macOS, Windows with MinGW-w64).
 * Everything else is standard C++17. What lives here: where the executable is, dynamic libraries, lazily committed memory,
 * the cancel signal, file identity, replacing a file atomically, binary stdio.
 * The CUDA backend (libtmk_cuda.so) is not built on Windows: the loader compiles there and reports "not built".
 * Windows paths are the ANSI code page (the A functions), the same as the argv and fopen the engine gets from MinGW.
 */
#include <algorithm>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#ifndef NOMINMAX
#define NOMINMAX   // g++ on MinGW already defines it
#endif
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <process.h>
#else
#include <dlfcn.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#ifndef MAP_NORESERVE
#define MAP_NORESERVE 0   // macOS overcommits anyway
#endif
#endif

namespace plat {

// ---- the executable and the CUDA library next to it
#ifdef _WIN32
constexpr const char* CUDA_LIB = "tmk_cuda.dll";
#else
constexpr const char* CUDA_LIB = "libtmk_cuda.so";
#endif

inline std::string exe_path() {   // "" when the system does not say
#if defined(_WIN32)
    char b[MAX_PATH]; DWORD n = GetModuleFileNameA(nullptr, b, sizeof b);
    return n > 0 && n < sizeof b ? std::string(b, n) : std::string();
#elif defined(__APPLE__)
    char b[4096]; uint32_t n = sizeof b;
    return _NSGetExecutablePath(b, &n) == 0 ? std::string(b) : std::string();
#else
    char b[4096]; ssize_t n = readlink("/proc/self/exe", b, sizeof b - 1);
    return n > 0 ? std::string(b, (size_t)n) : std::string();
#endif
}

// ---- dynamic libraries
inline void* dl_open(const char* path) {
#ifdef _WIN32
    return (void*)LoadLibraryA(path);
#else
    return dlopen(path, RTLD_NOW | RTLD_LOCAL);
#endif
}
inline void* dl_sym(void* h, const char* name) {
#ifdef _WIN32
    return (void*)(uintptr_t)GetProcAddress((HMODULE)h, name);
#else
    return dlsym(h, name);
#endif
}
inline void dl_close(void* h) {
#ifdef _WIN32
    FreeLibrary((HMODULE)h);
#else
    dlclose(h);
#endif
}

// ---- reserved memory: zero-filled, and it costs nothing until it is touched.
// Linux and macOS overcommit, so a plain anonymous mapping is enough. Windows does not: the range is only reserved, and a
// vectored exception handler commits the 64 KiB chunk around the first touch (read or write) inside a reserved range.
#ifdef _WIN32
constexpr size_t COMMIT_CHUNK = 64 << 10;
struct Ranges { std::mutex mu; std::map<uintptr_t, size_t> r; };   // base -> size; sessions on several threads create and drop ranges
inline Ranges& ranges() { static Ranges s; return s; }
inline LONG WINAPI commit_on_touch(EXCEPTION_POINTERS* ep) {
    const EXCEPTION_RECORD* e = ep->ExceptionRecord;
    if (e->ExceptionCode != EXCEPTION_ACCESS_VIOLATION || e->NumberParameters < 2) return EXCEPTION_CONTINUE_SEARCH;
    uintptr_t a = (uintptr_t)e->ExceptionInformation[1], lo, hi;
    {
        Ranges& s = ranges(); std::lock_guard<std::mutex> g(s.mu);
        auto it = s.r.upper_bound(a);
        if (it == s.r.begin()) return EXCEPTION_CONTINUE_SEARCH;
        --it;
        if (a >= it->first + it->second) return EXCEPTION_CONTINUE_SEARCH;
        lo = std::max<uintptr_t>(a & ~(uintptr_t)(COMMIT_CHUNK - 1), it->first); hi = std::min<uintptr_t>(lo + COMMIT_CHUNK, it->first + it->second);
    }
    return VirtualAlloc((void*)lo, hi - lo, MEM_COMMIT, PAGE_READWRITE) ? EXCEPTION_CONTINUE_EXECUTION : EXCEPTION_CONTINUE_SEARCH;
}
#endif

inline void* reserve(size_t bytes) {   // nullptr on failure
#ifdef _WIN32
    static const bool handler = AddVectoredExceptionHandler(1, commit_on_touch) != nullptr;
    void* p = handler ? VirtualAlloc(nullptr, bytes, MEM_RESERVE, PAGE_NOACCESS) : nullptr;
    if (p) { Ranges& s = ranges(); std::lock_guard<std::mutex> g(s.mu); s.r[(uintptr_t)p] = bytes; }
    return p;
#else
    void* p = mmap(nullptr, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    return p == MAP_FAILED ? nullptr : p;
#endif
}
inline void release(void* p, size_t bytes) {
#ifdef _WIN32
    (void)bytes;
    { Ranges& s = ranges(); std::lock_guard<std::mutex> g(s.mu); s.r.erase((uintptr_t)p); }
    VirtualFree(p, 0, MEM_RELEASE);
#else
    munmap(p, bytes);
#endif
}

// ---- cancel (interactive mode): *flag becomes 1 when the host asks for it; a terminal's Ctrl+C is ignored, the host decides.
// POSIX: SIGUSR1 (SA_RESTART, so a read blocked on stdin is not disturbed). Windows: the host sends CTRL_BREAK_EVENT to the engine's
// process group (CREATE_NEW_PROCESS_GROUP, which turns Ctrl+C off for the group anyway).
inline volatile std::sig_atomic_t*& cancel_flag() { static volatile std::sig_atomic_t* f = nullptr; return f; }
#ifdef _WIN32
inline BOOL WINAPI on_ctrl(DWORD t) {
    if (t == CTRL_BREAK_EVENT) { if (cancel_flag()) *cancel_flag() = 1; return TRUE; }
    return t == CTRL_C_EVENT;
}
#else
inline void on_cancel(int) { if (cancel_flag()) *cancel_flag() = 1; }
#endif
inline void cancel_setup(volatile std::sig_atomic_t* flag) {
    cancel_flag() = flag;
#ifdef _WIN32
    SetConsoleCtrlHandler(on_ctrl, TRUE);
#else
    struct sigaction sa; memset(&sa, 0, sizeof sa); sa.sa_handler = on_cancel; sigemptyset(&sa.sa_mask); sa.sa_flags = SA_RESTART;
    sigaction(SIGUSR1, &sa, nullptr);
    signal(SIGINT, SIG_IGN);
#endif
}

// ---- file identity: what the checkpoint key needs (does it exist, is it a plain file, how big, last change). Sizes are 64 bits.
struct FileInfo { bool ok = false, regular = false; uint64_t size = 0; int64_t mtime_ns = 0; };
inline FileInfo file_info(const std::string& path) {
    FileInfo i;
#ifdef _WIN32
    WIN32_FILE_ATTRIBUTE_DATA d;
    if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &d)) return i;
    i.ok = true; i.regular = !(d.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY);
    i.size = ((uint64_t)d.nFileSizeHigh << 32) | d.nFileSizeLow;
    uint64_t t = ((uint64_t)d.ftLastWriteTime.dwHighDateTime << 32) | d.ftLastWriteTime.dwLowDateTime;   // 100 ns since 1601
    i.mtime_ns = ((int64_t)t - 116444736000000000LL) * 100;
#else
    struct stat sb;
    if (stat(path.c_str(), &sb) != 0) return i;
    i.ok = true; i.regular = S_ISREG(sb.st_mode); i.size = (uint64_t)sb.st_size;
#ifdef __APPLE__
    i.mtime_ns = (int64_t)sb.st_mtimespec.tv_sec * 1000000000LL + sb.st_mtimespec.tv_nsec;
#else
    i.mtime_ns = (int64_t)sb.st_mtim.tv_sec * 1000000000LL + sb.st_mtim.tv_nsec;
#endif
#endif
    return i;
}

// ---- replace `to` with `from` in one step (rename does not replace an existing file on Windows)
inline bool replace_file(const char* from, const char* to) {
#ifdef _WIN32
    return MoveFileExA(from, to, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) != 0;
#else
    return rename(from, to) == 0;
#endif
}

inline long process_id() {
#ifdef _WIN32
    return (long)_getpid();
#else
    return (long)getpid();
#endif
}

// ---- stdin and stdout carry protocol bytes (0x1a, 0x0a): Windows must not translate them
inline void binary_stdio() {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY); _setmode(_fileno(stdout), _O_BINARY); _setmode(_fileno(stderr), _O_BINARY);
#endif
}

}  // namespace plat
