/*
 * microkernel.c - tmk-os: a tiny Unix-like microkernel for transformer-vm.
 *
 * Freestanding C (no libc). Compiled to wasm32, lowered, and baked into the
 * FFN weights of an analytical transformer (First Futamura Projection).
 *
 *   - ramfs: directories + files (inode table, per-inode data blocks)
 *   - syscall layer with switch dispatch: read write open close mkdir
 *     unlink stat readdir pipe chdir getpid uname
 *   - per-process fd tables, process table (ps), pipes, > >> < redirection
 *   - shell: help uname ls mkdir cd pwd echo cat wc rm grep head tr touch
 *     stat ps wait, separators ';' and newline, '|' pipelines, '&' jobs
 *
 * Rules for transformer-friendly code: no function pointers, no jump
 * tables, no MUL/DIV/bitwise ops in hot paths, small string literals
 * (each data byte becomes baked instructions), state lives in globals.
 *
 * Output protocol: after every top-level command line the kernel emits
 * byte 0x1e (record separator) so the host can split output per line.
 */

#define NINODE 32
#define NAMELEN 16
#define FCAP 131072
#define NFILE 16
#define NFD 8
#define NPROC 8
#define PIPECAP 131072
#define MAXARGS 12
#define ARGCAP 512
#define TAS_MAXI 16384
#define TAS_NSYM 4096
#define TAS_HSZ 8192                      /* symbol hash slots, a power of two */

/* ---------------------------------------------------------- memory map
 * The big buffers live at fixed addresses above the C statics, so input_base (= __heap_base) and every load/store
 * immediate stay below 2^16 (precision rule P1, docs/phase3-spec.md 2.6). tmk/kernel.py reads these #defines (plain
 * integer expressions only) for the ksyms data table. The batch script is written from input_base up and must stay
 * below TMK_RAM (tmk.kernel.input_tokens refuses a longer one). The whole map ends below 8 MiB (the 10 MiB wasm memory, and P5: addresses < 2^24). */
#define TMK_RAM 0x20000                           /* tool RAM: the only memory a compiled tool may store to (ABI address) */
#define TMK_RAMSZ 0x20000
#define IOBUF_AT (TMK_RAM + TMK_RAMSZ)            /* iobuf[FCAP + 4] */
#define PBUF_AT (IOBUF_AT + FCAP + 16)            /* pbuf[2][PIPECAP] */
#define TC_OB_AT (PBUF_AT + 2 * PIPECAP)          /* tc output buffer, FCAP + 16 */
#define TC_TAB_AT (TC_OB_AT + FCAP + 16)          /* tc symbol tables, hash, character classes, string slots (kernel/builtins/tc.c) */
#define TC_TAB_SZ 0x10000
#define TAS_OP_AT (TC_TAB_AT + TC_TAB_SZ)         /* tas: op bytes, immediates, symbol refs, names, values, hash slots */
#define TAS_IMM_AT (TAS_OP_AT + TAS_MAXI)
#define TAS_REF_AT (TAS_IMM_AT + 4 * TAS_MAXI)
#define TAS_SYM_AT (TAS_REF_AT + 4 * TAS_MAXI)
#define TAS_VAL_AT (TAS_SYM_AT + 16 * TAS_NSYM)
#define TAS_HASH_AT (TAS_VAL_AT + 4 * TAS_NSYM)
#define TAS_SLOT_AT (TAS_HASH_AT + 4 * TAS_HSZ)
#define FDATA_AT (TAS_SLOT_AT + 4 * TAS_NSYM)      /* fdata[NINODE][FCAP]: last, low inodes first, so scripts touch the low part */
#define MAP_END (FDATA_AT + NINODE * FCAP)
_Static_assert(MAP_END <= 0x800000, "memory map ends above 8 MiB");
/* The empty asm hides the constant from clang, so an access stays "i32.const addr; load offset=0" and never becomes a
 * load with a large immediate. */
static inline __attribute__((always_inline)) char *hi(unsigned a) { __asm__("" : "+r"(a)); return (char *)a; }
#define fdata_of(i) hi(FDATA_AT + (unsigned)(i) * FCAP)
#define pbuf_of(p) hi(PBUF_AT + (unsigned)(p) * PIPECAP)
#define iobuf hi(IOBUF_AT)

/* ---------------------------------------------------------- ramfs */
struct inode { int type; int parent; int size; int pad; char name[NAMELEN]; int pad2[2]; }; /* 32 bytes */
#define T_FREE 0
#define T_FILE 1
#define T_DIR  2
static struct inode itab[NINODE];

/* ---------------------------------------------------------- files */
struct file { int kind; int ino; int off; int mode; int refs; int pad[3]; }; /* 32 bytes */
#define F_NONE 0
#define F_CONS 1
#define F_FILE 2
#define F_PIPER 3
#define F_PIPEW 4
#define F_DIR 5
#define M_READ 0
#define M_TRUNC 1
#define M_APPEND 2
static struct file ftab[NFILE];

static int plen[2];
static int prd[2];
static int pused[2];

/* ---------------------------------------------------------- procs */
struct proc { int pid; int state; int ppid; int pad; char name[NAMELEN]; int fd[NFD]; }; /* 64 bytes */
static struct proc ptab[NPROC];
static struct proc *cur;
static int next_pid;
static int cwd;

/* ---------------------------------------------------------- helpers */
static int slen(const char *s) { int n = 0; while (s[n]) n++; return n; }
static int seq(const char *a, const char *b) {
    while (*a) { if (*a != *b) return 0; a++; b++; }
    return *b == 0;
}
static void scpy(char *d, const char *s, int cap) {
    int i = 0;
    while (s[i]) { if (i + 1 >= cap) break; d[i] = s[i]; i++; }
    d[i] = 0;
}

/* ---------------------------------------------------------- syscalls */
#define SYS_READ 0
#define SYS_WRITE 1
#define SYS_OPEN 2
#define SYS_CLOSE 3
#define SYS_MKDIR 4
#define SYS_UNLINK 5
#define SYS_STAT 6
#define SYS_READDIR 7
#define SYS_PIPE 8
#define SYS_CHDIR 9
#define SYS_GETPID 10
#define SYS_UNAME 11

static int lookup_child(int dir, const char *name, int n) {
    int i;
    for (i = 1; i < NINODE; i++) {
        struct inode *ip = &itab[i];
        if (ip->type == T_FREE) continue;
        if (ip->parent != dir) continue;
        int k = 0;
        while (k < n) { if (ip->name[k] != name[k]) break; k++; }
        if (k == n) { if (ip->name[n] == 0) return i; }
    }
    return -1;
}

/* resolve path; if want_parent, returns parent dir and stores leaf name start/len */
static const char *leaf_name;
static int leaf_len;
static int namei(const char *p, int want_parent) {
    int ino = cwd;
    if (*p == '/') { ino = 0; while (*p == '/') p++; }
    leaf_name = p; leaf_len = 0;
    while (*p) {
        const char *s = p;
        int n = 0;
        while (p[0]) { if (p[0] == '/') break; p++; n++; }
        while (*p == '/') p++;
        if (*p == 0) { if (want_parent) { leaf_name = s; leaf_len = n; return ino; } }
        if (n == 1) { if (s[0] == '.') continue; }
        if (n == 2) { if (s[0] == '.') { if (s[1] == '.') { ino = itab[ino].parent; continue; } } }
        if (itab[ino].type != T_DIR) return -1;
        ino = lookup_child(ino, s, n);
        if (ino < 0) return -1;
    }
    return ino;
}

static int ialloc(int parent, const char *name, int n, int type) {
    int i;
    if (n <= 0) return -1;
    if (n >= NAMELEN) return -1;
    for (i = 1; i < NINODE; i++) {
        struct inode *ip = &itab[i];
        if (ip->type != T_FREE) continue;
        ip->type = type; ip->parent = parent; ip->size = 0;
        int k;
        for (k = 0; k < n; k++) ip->name[k] = name[k];
        ip->name[n] = 0;
        return i;
    }
    return -1;
}

static int falloc(void) {
    int i;
    for (i = 0; i < NFILE; i++) if (ftab[i].refs == 0) { ftab[i].refs = 1; ftab[i].off = 0; return i; }
    return -1;
}
static int fdalloc(int f) {
    int i;
    for (i = 0; i < NFD; i++) if (cur->fd[i] < 0) { cur->fd[i] = f; return i; }
    return -1;
}
static void fput(int f) {
    struct file *fp = &ftab[f];
    fp->refs = fp->refs - 1;
    if (fp->refs > 0) return;
    if (fp->kind == F_PIPEW) pused[fp->ino] = pused[fp->ino] - 1;
    if (fp->kind == F_PIPER) pused[fp->ino] = pused[fp->ino] - 1;
    fp->kind = F_NONE;
}

/* copy n bytes, a word at a time (about 4 times cheaper than a byte loop; unaligned words are fine) */
static void blk(char *d, const char *s, int n) {
    while (n >= 4) { *(int *)d = *(const int *)s; d = d + 4; s = s + 4; n = n - 4; }
    while (n > 0) { *d = *s; d++; s++; n--; }
}
static int k_read(int fd, char *buf, int n) {
    if (fd < 0) return -1;
    if (fd >= NFD) return -1;
    int f = cur->fd[fd];
    if (f < 0) return -1;
    struct file *fp = &ftab[f];
    int got = 0, m;
    const char *d;
    if (fp->kind == F_FILE) {
        m = itab[fp->ino].size - fp->off;
        d = fdata_of(fp->ino) + fp->off;
        if (m > n) m = n;
        if (m > 0) { blk(buf, d, m); got = m; }   /* one block copy per call, not a full round per byte */
        fp->off = fp->off + got;
        return got;
    }
    if (fp->kind == F_PIPER) {
        int p = fp->ino;
        m = plen[p] - prd[p];
        d = pbuf_of(p) + prd[p];
        if (m > n) m = n;
        if (m > 0) { blk(buf, d, m); got = m; }
        prd[p] = prd[p] + got;
        return got;
    }
    return 0; /* console stdin: EOF */
}

static int k_write(int fd, const char *buf, int n) {
    if (fd < 0) return -1;
    if (fd >= NFD) return -1;
    int f = cur->fd[fd];
    if (f < 0) return -1;
    struct file *fp = &ftab[f];
    int i = 0, m;
    char *d;
    if (fp->kind == F_CONS) { while (i < n) { putchar(buf[i]); i++; } return n; }
    if (fp->kind == F_FILE) {
        if (fp->mode == M_READ) return -1;
        struct inode *ip = &itab[fp->ino];
        m = FCAP - fp->off;
        d = fdata_of(fp->ino) + fp->off;
        if (m > n) m = n;
        if (m > 0) { blk(d, buf, m); i = m; }
        fp->off = fp->off + i;
        if (fp->off > ip->size) ip->size = fp->off;
        return i;
    }
    if (fp->kind == F_PIPEW) {
        int p = fp->ino;
        m = PIPECAP - plen[p];
        d = pbuf_of(p) + plen[p];
        if (m > n) m = n;
        if (m > 0) { blk(d, buf, m); i = m; }
        plen[p] = plen[p] + i;
        return i;
    }
    return -1;
}

static int k_open(const char *path, int mode) {
    int ino = namei(path, 0);
    if (ino < 0) {
        if (mode == M_READ) return -1;
        int dir = namei(path, 1);
        if (dir < 0) return -1;
        if (itab[dir].type != T_DIR) return -1;
        ino = ialloc(dir, leaf_name, leaf_len, T_FILE);
        if (ino < 0) return -1;
    }
    int f = falloc();
    if (f < 0) return -1;
    struct file *fp = &ftab[f];
    fp->ino = ino; fp->mode = mode;
    if (itab[ino].type == T_DIR) { if (mode != M_READ) { fp->refs = 0; return -1; } fp->kind = F_DIR; }
    else fp->kind = F_FILE;
    if (mode == M_TRUNC) itab[ino].size = 0;
    if (mode == M_APPEND) fp->off = itab[ino].size;
    int fd = fdalloc(f);
    if (fd < 0) { fp->refs = 0; return -1; }
    return fd;
}

static int k_close(int fd) {
    if (fd < 0) return -1;
    if (fd >= NFD) return -1;
    int f = cur->fd[fd];
    if (f < 0) return -1;
    cur->fd[fd] = -1;
    fput(f);
    return 0;
}

static int k_mkdir(const char *path) {
    if (namei(path, 0) >= 0) return -1;
    int dir = namei(path, 1);
    if (dir < 0) return -1;
    if (itab[dir].type != T_DIR) return -1;
    return ialloc(dir, leaf_name, leaf_len, T_DIR) < 0 ? -1 : 0;
}

static int k_unlink(const char *path) {
    int ino = namei(path, 0);
    if (ino <= 0) return -1;
    int i;
    for (i = 1; i < NINODE; i++) if (itab[i].type != T_FREE) if (itab[i].parent == ino) return -2; /* not empty */
    itab[ino].type = T_FREE;
    return 0;
}

/* stat: st[0]=type st[1]=size st[2]=ino */
static int k_stat(const char *path, int *st) {
    int ino = namei(path, 0);
    if (ino < 0) return -1;
    st[0] = itab[ino].type; st[1] = itab[ino].size; st[2] = ino;
    return 0;
}

/* readdir(fd, name_out): next entry of a directory fd; returns type or 0 at end */
static int k_readdir(int fd, char *name) {
    int f = cur->fd[fd];
    struct file *fp = &ftab[f];
    if (fp->kind != F_DIR) return -1;
    while (fp->off < NINODE) {
        int i = fp->off;
        fp->off++;
        if (i == 0) continue;
        if (itab[i].type == T_FREE) continue;
        if (itab[i].parent != fp->ino) continue;
        scpy(name, itab[i].name, NAMELEN);
        return itab[i].type;
    }
    return 0;
}

static int k_pipe(int *fds) {
    int p = 0;
    if (pused[0]) p = 1;
    if (pused[p]) return -1;
    int r = falloc(); if (r < 0) return -1;
    int w = falloc(); if (w < 0) { ftab[r].refs = 0; return -1; }
    plen[p] = 0; prd[p] = 0; pused[p] = 2;
    ftab[r].kind = F_PIPER; ftab[r].ino = p;
    ftab[w].kind = F_PIPEW; ftab[w].ino = p;
    fds[0] = fdalloc(r); fds[1] = fdalloc(w);
    return 0;
}

static int k_chdir(const char *path) {
    int ino = namei(path, 0);
    if (ino < 0) return -1;
    if (itab[ino].type != T_DIR) return -1;
    cwd = ino;
    return 0;
}

static int syscall(int nr, int a, int b, int c) {
    switch (nr) {
    case SYS_READ:    return k_read(a, (char *)b, c);
    case SYS_WRITE:   return k_write(a, (const char *)b, c);
    case SYS_OPEN:    return k_open((const char *)a, b);
    case SYS_CLOSE:   return k_close(a);
    case SYS_MKDIR:   return k_mkdir((const char *)a);
    case SYS_UNLINK:  return k_unlink((const char *)a);
    case SYS_STAT:    return k_stat((const char *)a, (int *)b);
    case SYS_READDIR: return k_readdir(a, (char *)b);
    case SYS_PIPE:    return k_pipe((int *)a);
    case SYS_CHDIR:   return k_chdir((const char *)a);
    case SYS_GETPID:  return cur->pid;
    case SYS_UNAME:   scpy((char *)a, "tmk-os 0.1 wasm32-transformer", 40); return 0;
    }
    return -1;
}

/* ---------------------------------------------------------- user lib */
#define read(fd, b, n)   syscall(SYS_READ, fd, (int)(b), n)
#define write(fd, b, n)  syscall(SYS_WRITE, fd, (int)(b), n)
#define open(p, m)       syscall(SYS_OPEN, (int)(p), m, 0)
#define close(fd)        syscall(SYS_CLOSE, fd, 0, 0)

static void puts_fd(int fd, const char *s) { write(fd, s, slen(s)); }
static void putc_fd(int fd, char c) { write(fd, &c, 1); }
/* ---------------------------------------------------------- integer runtime (Phase 3.6)
 * Division in O(32) doubling steps with add/sub/compare only (the lowered i32.mul/div/rem are O(value) loops).
 * Signs use explicit branches (dm_abs, noinline): the vendor lowering maps i32.shr_s by a non-multiple of 8 to a
 * logical shift and a non-constant i32.xor to i32.ne (exact only for 0/1), so clang's branch-free abs idiom
 * (x ^ x>>31) - x>>31 computes garbage in the weights. tests/test_tc.py scans the wasm so it never comes back. */
static unsigned dm_d[32], dm_p[32];
static unsigned dm_r;
static int dm_s;
static unsigned tmk_udiv(unsigned a, unsigned b) {
    int k = 0; unsigned q = 0;
    if (b == 0) { dm_r = a; return 0; }
    dm_d[0] = b; dm_p[0] = 1;
    while (k < 31) { unsigned d = dm_d[k]; if (d > a) break; if (d > a - d) break; dm_d[k + 1] = d + d; dm_p[k + 1] = dm_p[k] + dm_p[k]; k++; }
    while (k >= 0) { if (a >= dm_d[k]) { a = a - dm_d[k]; q = q + dm_p[k]; } k--; }
    dm_r = a;
    return q;
}
__attribute__((noinline)) static unsigned dm_abs(int a) { if (a < 0) { dm_s = dm_s + 1; return 0u - (unsigned)a; } return a; }
/* decimal text of n into o (>= 11 bytes), returns the length */
static int fmt_int(char *o, int n) {
    char b[12]; int i = 0, k = 0; unsigned u;
    dm_s = 0; u = dm_abs(n);
    if (dm_s) { o[0] = '-'; k = 1; }
    do { u = tmk_udiv(u, 10); b[i] = '0' + dm_r; i++; } while (u);
    while (i) { i--; o[k] = b[i]; k++; }
    return k;
}
static void putn_fd(int fd, int n) { char b[12]; write(fd, b, fmt_int(b, n)); }
/* Tiny C runtime: exported for tc-compiled tools (tas extern calls); C semantics, x/0 = 0, x%0 = x */
__attribute__((noinline, used, export_name("tmk_mul"))) int tmk_mul(int a, int b) {
    unsigned ub = b, r = 0; int k = 0;
    dm_p[0] = 1; dm_d[0] = a;
    while (k < 31) { unsigned p = dm_p[k]; if (p > ub) break; if (p > ub - p) break; dm_p[k + 1] = p + p; dm_d[k + 1] = dm_d[k] + dm_d[k]; k++; }
    while (k >= 0) { if (ub >= dm_p[k]) { ub = ub - dm_p[k]; r = r + dm_d[k]; } k--; }
    return r;
}
static int dm_divmod(int a, int b, int mod) {
    unsigned ua, q; int sa;
    if (b == 0) return mod ? a : 0;
    dm_s = 0; ua = dm_abs(a); sa = dm_s;
    q = tmk_udiv(ua, dm_abs(b));
    if (mod) { q = dm_r; dm_s = sa; }   /* remainder takes the dividend's sign */
    if (dm_s == 1) q = 0u - q;
    return q;
}
__attribute__((noinline, used, export_name("tmk_div"))) int tmk_div(int a, int b) { return dm_divmod(a, b, 0); }
__attribute__((noinline, used, export_name("tmk_mod"))) int tmk_mod(int a, int b) { return dm_divmod(a, b, 1); }
__attribute__((noinline, used, export_name("tmk_puti"))) void tmk_puti(int n) { putn_fd(1, n); }
static void err(const char *cmd, const char *msg, const char *arg) {
    puts_fd(2, cmd); puts_fd(2, ": "); if (arg) { puts_fd(2, arg); puts_fd(2, ": "); } puts_fd(2, msg); putc_fd(2, '\n');
}

/* ---------------------------------------------------------- commands */
static char *argv[MAXARGS + 1];   /* argv[argc] == 0 */
static int argc;

/* read whole input (stdin or argv[first]) into iobuf, returns length or -1 */
static int slurp(int first) {
    int fd = 0, n, tot = 0;
    if (argc > first) { fd = open(argv[first], M_READ); if (fd < 0) { err(argv[0], "no such file", argv[first]); return -1; } }
    while ((n = read(fd, iobuf + tot, PIPECAP - tot)) > 0) tot = tot + n;
    iobuf[tot] = 0;
    if (fd > 0) close(fd);
    return tot;
}

static int atoi_s(const char *p) {
    int n = 0;
    while (*p >= '0') { if (*p > '9') break; int t = n + n; int t8 = t + t; t8 = t8 + t8; n = t8 + t + (*p - '0'); p++; }
    return n;
}

static void pwd_rec(int ino) {
    if (ino == 0) return;
    pwd_rec(itab[ino].parent);
    putc_fd(1, '/'); puts_fd(1, itab[ino].name);
}

#include "tmk_builtins.inc"

/* ---------------------------------------------------------- splice hook (Phase 3A)
 * tmk/link.py moves ext_dispatch to the program tail as "local.set 0; i32.const -1; return"
 * followed by a never-executed guard halt. A live splice appends a name-matching chain + tool
 * after the guard and mutates the "i32.const -1" into a branch to it (docs/phase3-spec.md 2.5).
 * volatile keeps clang from folding the -1 into run_cmd. tmk_putc is the ABI spliced tools call. */
static volatile int ext_gen;
static const char *volatile ext_arg;  /* keeps the argument live at every call site (clang passes undef for an unused param) */
__attribute__((noinline, used, export_name("ext_dispatch"))) int ext_dispatch(const char *c) { ext_arg = c; return ext_gen - 1; }
/* tmk_putc: the only output ABI for spliced / tas tools; drops control bytes (protocol bytes 0x04/0x05/0x1e/0x15...)
 * except \n and \t, and DEL. tas tools are trusted-author code, not a memory sandbox. */
__attribute__((noinline, used, export_name("tmk_putc"))) void tmk_putc(int ch) {
    ch = ch & 255;
    if (ch < 32) { if (ch != 10) { if (ch != 9) return; } }
    if (ch == 127) return;
    putc_fd(1, (char)ch);
}

/* ---------------------------------------------------------- runtime ABI of compiled tools (tc)
 * A tool stores only through tmk_sb / tmk_sw, which write inside tool RAM and nowhere else, so it cannot damage the kernel
 * or the files. Functions that return a value leave it on the stack; the others (ram, p4, seek, lit, puts) leave nothing.
 * Output goes through tmk_putc (control-byte filter). tests/test_tc.py scans these for the two ops the lowering gets wrong. */
static int in_ram(unsigned a, unsigned n) { return a >= TMK_RAM && a - TMK_RAM <= TMK_RAMSZ && n <= TMK_RAMSZ - (a - TMK_RAM); }
static int lit_at;
#define ABI __attribute__((noinline, used))
ABI __attribute__((export_name("tmk_ram"))) void tmk_ram(int n) {
    char *p = hi(TMK_RAM);
    int i = 0;
    if (n > TMK_RAMSZ) n = TMK_RAMSZ;
    for (; i + 4 <= n; i = i + 4) *(int *)(p + i) = 0;   /* words: a byte loop costs 4 times the tokens */
    for (; i < n; i++) p[i] = 0;
}
ABI __attribute__((export_name("tmk_sb"))) int tmk_sb(int a, int v) { if (in_ram(a, 1)) *hi(a) = v; return v; }
ABI __attribute__((export_name("tmk_sw"))) int tmk_sw(int a, int v) { if (in_ram(a, 4)) *(int *)hi(a) = v; return v; }
ABI __attribute__((export_name("tmk_ix"))) int tmk_ix(int base, int i) { return base + i + i + i + i; }
ABI __attribute__((export_name("tmk_p4"))) void tmk_p4(unsigned w) {
    int k;
    for (k = 0; k < 4; k++) { if ((w & 255) == 0) return; tmk_putc(w); w = w >> 8; }
}
ABI __attribute__((export_name("tmk_seek"))) void tmk_seek(int a) { lit_at = a; }
ABI __attribute__((export_name("tmk_lit"))) void tmk_lit(int w) { tmk_sw(lit_at, w); lit_at = lit_at + 4; }
ABI __attribute__((export_name("tmk_puts"))) void tmk_puts(const char *s) { while (*s) { tmk_putc(*s); s++; } }
ABI __attribute__((export_name("tmk_argc"))) int tmk_argc(void) { return argc; }
ABI __attribute__((export_name("tmk_argv"))) char **tmk_argv(void) { return argv; }
/* read only; a missing path, a null path and a directory give -1 */
ABI __attribute__((export_name("tmk_open"))) int tmk_open(const char *path) {
    int fd;
    if (!path) return -1;
    fd = open(path, M_READ);
    if (fd < 0) return -1;
    if (ftab[cur->fd[fd]].kind == F_DIR) { k_close(fd); return -1; }
    return fd;
}
/* buf must lie inside tool RAM, else -1 */
ABI __attribute__((export_name("tmk_read"))) int tmk_read(int fd, char *buf, int n) {
    if (n < 0) return -1;
    if (!in_ram((unsigned)buf, n)) return -1;
    return k_read(fd, buf, n);
}
ABI __attribute__((export_name("tmk_getc"))) int tmk_getc(int fd) {
    unsigned char c;
    if (k_read(fd, (char *)&c, 1) != 1) return -1;
    return c;
}
/* 0 to 2 stay open: the next open would take the number, and output would go to that file */
ABI __attribute__((export_name("tmk_close"))) int tmk_close(int fd) { return fd < 3 ? -1 : k_close(fd); }
ABI __attribute__((export_name("tmk_strlen"))) int tmk_strlen(const char *s) { return slen(s); }
ABI __attribute__((export_name("tmk_strcmp"))) int tmk_strcmp(const unsigned char *a, const unsigned char *b) {
    while (*a) { if (*a != *b) break; a++; b++; }
    return *a - *b;
}
ABI __attribute__((export_name("tmk_atoi"))) int tmk_atoi(const char *s) { if (*s == '-') return 0 - atoi_s(s + 1); return atoi_s(s); }

/* ---------------------------------------------------------- weight-native FS (Phase 3B, M7 Tier A)
 * A persisted file is a spliced word-store materializer in the ext chain under the boot-only name "\x02wfs"
 * (users cannot type 0x02: the live shell drops control bytes). boot() calls ext_dispatch("\x02wfs"), which
 * runs every materializer in chain order: each stores its path into wfs_buf, calls tmk_wfs_open (creates parent
 * dirs + the file, sets its size) and stores the data words straight into fdata. No shell history is replayed. */
static char wfs_buf[64];
__attribute__((noinline, used, export_name("tmk_wbuf"))) char *tmk_wbuf(void) { return wfs_buf; }
__attribute__((noinline, used, export_name("tmk_wfs_open"))) char *tmk_wfs_open(int nlen, int dlen) {
    int i;
    if (nlen <= 0) return 0;
    if (nlen > 60) return 0;
    if (dlen > FCAP) return 0;
    wfs_buf[nlen] = 0;
    for (i = 1; i < nlen; i++) if (wfs_buf[i] == '/') { wfs_buf[i] = 0; k_mkdir(wfs_buf); wfs_buf[i] = '/'; }
    int ino = namei(wfs_buf, 0);
    if (ino < 0) {
        int dir = namei(wfs_buf, 1);
        if (dir < 0) return 0;
        if (itab[dir].type != T_DIR) return 0;
        ino = ialloc(dir, leaf_name, leaf_len, T_FILE);
        if (ino < 0) return 0;
    }
    if (itab[ino].type != T_FILE) return 0;
    itab[ino].size = dlen;
    return fdata_of(ino);
}

static int run_cmd(void) {
    const char *c = argv[0];
    int i, rc = 0;
    if (seq(c, "echo")) {
        for (i = 1; i < argc; i++) { if (i > 1) putc_fd(1, ' '); puts_fd(1, argv[i]); }
        putc_fd(1, '\n'); return 0;
    }
#include "tmk_dispatch.inc"
    if (seq(c, "mkdir")) {
        for (i = 1; i < argc; i++) if (syscall(SYS_MKDIR, (int)argv[i], 0, 0) < 0) { err("mkdir", "cannot create", argv[i]); rc = 1; }
        return rc;
    }
    if (seq(c, "rm")) {
        for (i = 1; i < argc; i++) { int r = syscall(SYS_UNLINK, (int)argv[i], 0, 0); if (r < 0) { err("rm", r == -2 ? "directory not empty" : "no such file", argv[i]); rc = 1; } }
        return rc;
    }
    if (seq(c, "touch")) {
        for (i = 1; i < argc; i++) { int fd = open(argv[i], M_APPEND); if (fd < 0) { err("touch", "cannot touch", argv[i]); rc = 1; } else close(fd); }
        return rc;
    }
    if (seq(c, "cd")) { if (syscall(SYS_CHDIR, (int)(argc > 1 ? argv[1] : "/"), 0, 0) < 0) { err("cd", "no such directory", argv[1]); return 1; } return 0; }
    if (seq(c, "pwd")) { if (cwd == 0) putc_fd(1, '/'); else pwd_rec(cwd); putc_fd(1, '\n'); return 0; }
    if (seq(c, "uname")) { char b[40]; syscall(SYS_UNAME, (int)b, 0, 0); puts_fd(1, b); putc_fd(1, '\n'); return 0; }
    if (seq(c, "help")) { puts_fd(1, TMK_HELP); return 0; }
    if (seq(c, "wait")) return 0;
    { int r = ext_dispatch(c); if (r >= 0) return r; }
    putc_fd(2, 21);  /* NAK: structured "command not found" marker for the host (input can't contain it) */
    err(c, "command not found", 0);
    return 127;
}

/* ---------------------------------------------------------- shell */
static char abuf[ARGCAP];
static int apos;

static struct proc *spawn(const char *name) {
    int i;
    for (i = 0; i < NPROC; i++) if (ptab[i].state == 0) {
        struct proc *p = &ptab[i];
        p->state = 1; p->pid = next_pid; next_pid++; p->ppid = 2;
        scpy(p->name, name, NAMELEN);
        int k; for (k = 0; k < NFD; k++) p->fd[k] = -1;
        return p;
    }
    return 0;
}

static void reap(struct proc *p) {
    int k;
    struct proc *save = cur;
    cur = p;
    for (k = 0; k < NFD; k++) if (p->fd[k] >= 0) k_close(k);
    cur = save;
    p->state = 0;
}

/* parse one command line [s, e) into stages and run it */
#define MAXSTAGE 4
static int st_first[MAXSTAGE], st_argc[MAXSTAGE];
static char *redir_out, *redir_in;
static int redir_mode;
static char *sargv[MAXARGS * MAXSTAGE];

static void run_line(const char *s, const char *e) {
    int nst = 1, na = 0;
    apos = 0; redir_out = 0; redir_in = 0; redir_mode = M_TRUNC;
    st_first[0] = 0;
    int pending = 0; /* 1: next word is > target, 2: >>, 3: < */
    while (s < e) {
        char ch = *s;
        if (ch == ' ') { s++; continue; }
        if (ch == '\t') { s++; continue; }
        if (ch == '#') break;
        if (ch == '|') { st_argc[nst - 1] = na - st_first[nst - 1]; if (nst < MAXSTAGE) { st_first[nst] = na; nst++; } s++; continue; }
        if (ch == '&') { s++; continue; }
        if (ch == '>') { s++; pending = 1; if (s < e) { if (*s == '>') { s++; pending = 2; } } continue; }
        if (ch == '<') { s++; pending = 3; continue; }
        char *w = abuf + apos;
        int quoted = 0;
        if (ch == '"') { quoted = 1; s++; }
        while (s < e) {
            char d = *s;
            if (quoted) { if (d == '"') { s++; break; } if (d == '\\') { if (s + 1 < e) { if (s[1] == '"' || s[1] == '\\') { s++; d = *s; } } } }
            else { if (d == ' ') break; if (d == '|') break; if (d == '>') break; if (d == '<') break; if (d == '&') break; if (d == '\t') break; }
            if (apos < ARGCAP - 2) { abuf[apos] = d; apos++; }
            s++;
        }
        abuf[apos] = 0; apos++;
        if (pending == 1) { redir_out = w; redir_mode = M_TRUNC; }
        else if (pending == 2) { redir_out = w; redir_mode = M_APPEND; }
        else if (pending == 3) { redir_in = w; }
        else if (na < MAXARGS * MAXSTAGE) { sargv[na] = w; na++; }
        pending = 0;
    }
    st_argc[nst - 1] = na - st_first[nst - 1];
    if (na == 0) return;

    /* stages run one after another; pipes buffer the whole stream */
    int prev_rd = -1; /* global file index of previous pipe read end */
    int st;
    struct proc *sh = cur;
    for (st = 0; st < nst; st++) {
        if (st_argc[st] == 0) { err("sh", "syntax error near |", 0); break; }
        int i;
        argc = st_argc[st];
        if (argc > MAXARGS) argc = MAXARGS;
        for (i = 0; i < argc; i++) argv[i] = sargv[st_first[st] + i];
        argv[argc] = 0;
        struct proc *p = spawn(argv[0]);
        if (!p) { err("sh", "out of processes", 0); break; }
        int rd_end = -1;
        /* stdin */
        cur = sh;
        if (prev_rd >= 0) { p->fd[0] = prev_rd; prev_rd = -1; }   /* the process owns it now: reap puts it, also after an error below */
        else if (st == 0) { if (redir_in) { int fd = open(redir_in, M_READ); if (fd < 0) { err("sh", "no such file", redir_in); cur = sh; reap(p); break; } p->fd[0] = sh->fd[fd]; sh->fd[fd] = -1; } else { p->fd[0] = 0; ftab[0].refs++; } }
        else { p->fd[0] = 0; ftab[0].refs++; }
        /* stdout */
        if (st + 1 < nst) {
            int pf[2];
            if (syscall(SYS_PIPE, (int)pf, 0, 0) < 0) { err("sh", "pipe failed", 0); reap(p); break; }
            rd_end = sh->fd[pf[0]]; sh->fd[pf[0]] = -1;
            p->fd[1] = sh->fd[pf[1]]; sh->fd[pf[1]] = -1;
        } else if (redir_out) {
            int fd = open(redir_out, redir_mode);
            if (fd < 0) { err("sh", "cannot write", redir_out); reap(p); break; }
            p->fd[1] = sh->fd[fd]; sh->fd[fd] = -1;
        } else { p->fd[1] = 0; ftab[0].refs++; }
        p->fd[2] = 0; ftab[0].refs++;
        cur = p;
        run_cmd();
        cur = sh;
        reap(p);
        prev_rd = rd_end;
    }
    if (prev_rd >= 0) fput(prev_rd);
    cur = sh;
}

static void boot(void) {
    /* inode 0 = root */
    itab[0].type = T_DIR; itab[0].parent = 0; itab[0].name[0] = '/';
    int i;
    for (i = 0; i < NFILE; i++) ftab[i].refs = 0;
    ftab[0].kind = F_CONS; ftab[0].refs = 1;  /* console */
    ptab[0].pid = 1; ptab[0].state = 1; ptab[0].ppid = 0; scpy(ptab[0].name, "init", NAMELEN);
    ptab[1].pid = 2; ptab[1].state = 1; ptab[1].ppid = 1; scpy(ptab[1].name, "sh", NAMELEN);
    for (i = 0; i < NFD; i++) { ptab[0].fd[i] = -1; ptab[1].fd[i] = -1; }
    ptab[1].fd[0] = 0; ptab[1].fd[1] = 0; ptab[1].fd[2] = 0; ftab[0].refs = 4;
    next_pid = 3;
    cur = &ptab[1];
    cwd = 0;
    syscall(SYS_MKDIR, (int)"/tmp", 0, 0);
    syscall(SYS_MKDIR, (int)"/home", 0, 0);
    ext_dispatch("\x02wfs");   /* weight-native files (no-op until a persist splice adds materializers) */
}

/* ---------------------------------------------------------- live shell (wait_input) */
/* getc_in: emit the wait_input marker 0x05, then store8 the host byte into INBOX.
 * transformer engine: the byte token of the first i32.store8 after out(05) is
 *   injected by the host into the live KV/hull state (no replay).
 * reference interpreter: same rule (input_stream=...).
 * wasmtime: the output_byte(5) callback writes the byte to INPORT, which the
 *   store8 copies. All three agree bit for bit. 0 = end of input. */
#define INPORT ((volatile unsigned char *)0x200)
#define INBOX ((volatile unsigned char *)0x204)
__attribute__((noinline)) static int getc_in(void) {
    putchar(5);
    *INBOX = *INPORT;
    return *INBOX;
}

static void run_script(const char *input) {
    const char *s = input;
    while (*s) {
        const char *e = s;
        int q = 0, ws = 1;   /* ';' inside a "quoted word" does not split; \" and \\ escape inside quotes (run_line) */
        while (*e) {
            char c = *e;
            if (*e == '\n') break;
            if (q) { if (c == '\\') { if (e[1] == '"' || e[1] == '\\') e++; } else if (c == '"') { q = 0; ws = 2; } }
            else { if (c == ';') break; if (c == '"') { if (ws) q = 1; } }
            if (!q) { if (ws == 2) ws = 1; else ws = c == ' ' || c == '\t' || c == '|' || c == '>' || c == '<' || c == '&'; }
            e++;
        }
        const char *t = s;
        while (t < e) { if (*t != ' ') break; t++; }
        if (t < e) {
            putchar('$'); putchar(' ');
            const char *q = t; while (q < e) { putchar(*q); q++; }
            putchar('\n');
            run_line(t, e);
        }
        putchar(30);
        if (*e == 0) break;
        s = e + 1;
    }
}

static char lbuf[ARGCAP];

void compute(const char *input) {
    boot();
    if (*input) { run_script(input); return; }
    /* interactive: an empty prompt boots a live shell that reads lines via wait_input */
    while (1) {
        int n = 0, c;
        while (1) {
            c = getc_in();
            if (c == 0) break;
            if (c == '\n') break;
            if (c < 32) { if (c != '\t') continue; }  /* drop control bytes (\r, 0x04, 0x05, 0x15, ...) */
            if (n < ARGCAP - 1) { lbuf[n] = c; n++; }
        }
        lbuf[n] = 0;
        if (n > 0) run_script(lbuf);
        else if (c != 0) putchar(30);
        if (c == 0) break;
    }
}
