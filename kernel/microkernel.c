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
 *   - shell: help uname ls mkdir cd pwd echo cat wc rm grep head tail tr touch
 *     stat ps wait (builtins/*.c: head -n -c, tail -n -c, wc -l -w -c, grep -v -i -c), separators ';' and newline, '|' pipelines, '&' jobs
 *   - host-backed files (vfs[0] on): the same syscalls answered by the host through vcall(), see "host-backed files"
 *
 * Rules for transformer-friendly code: no function pointers, no jump
 * tables, no MUL/DIV/bitwise ops in hot paths, small string literals
 * (each data byte becomes baked instructions), state lives in globals.
 *
 * Output protocol: after every top-level command line the kernel emits
 * byte 0x1e (record separator) so the host can split output per line.
 * Other protocol bytes: 0x05 asks the host for the next input byte (getc_in), 0x06 asks it to serve a file call (vcall); the program has one
 * "i32.const 5; output" and one "i32.const 6; output" and tas refuses a raw output op, so a tool cannot add one.
 */

#define NINODE 32
#define NAMELEN 16
#define FCAP 131072
#define NFILE 16
#define NFD 8
#define NPROC 8
#define PIPECAP 131072
#define ARGCAP 512                        /* the shell reads lines of at most ARGCAP - 1 = 511 bytes; see run_line for what that bounds */
#define TAS_MAXI 16384
#define TAS_NSYM 4096
#define TAS_HSZ 65536                     /* symbol hash slots, a power of two: 16 bits of the hash, which the lowering takes in about 60 tokens (a mask of 13 bits costs 268) */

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
#define TAS_SLOT_AT (TAS_HASH_AT + 2 * TAS_HSZ)
#define FDATA_AT (TAS_SLOT_AT + 4 * TAS_NSYM)      /* fdata[NINODE][FCAP]: last, low inodes first, so scripts touch the low part */
#define MAP_END (FDATA_AT + NINODE * FCAP)
_Static_assert(MAP_END <= 0x800000, "memory map ends above 8 MiB");
/* The empty asm hides the constant from clang, so an access stays "i32.const addr; load offset=0" and never becomes a
 * load with a large immediate. */
static inline __attribute__((always_inline)) char *hi(unsigned a) { __asm__("" : "+r"(a)); return (char *)a; }
#define fdata_of(i) hi(FDATA_AT + (unsigned)(i) * FCAP)
#define pbuf_of(p) hi(PBUF_AT + (unsigned)(p) * PIPECAP)
#define iobuf hi(IOBUF_AT)

/* wait_input (getc_in, the live shell) and the host call (vcall) share one pair of addresses: the host byte reaches the program as the value of a store8 */
#define INPORT ((volatile unsigned char *)0x200)
#define INBOX ((volatile unsigned char *)0x204)

/* ---------------------------------------------------------- ramfs */
struct inode { int type; int parent; int size; int pad; char name[NAMELEN]; int pad2[2]; }; /* 32 bytes */
#define T_FREE 0
#define T_FILE 1
#define T_DIR  2
static struct inode itab[NINODE];

/* ---------------------------------------------------------- files */
struct file { int kind; int ino; int off; int mode; int refs; int b0; int bn; int err; }; /* 32 bytes; b0, bn, err: F_HOST buffer (see host-backed files) */
#define F_NONE 0
#define F_CONS 1
#define F_FILE 2
#define F_PIPER 3
#define F_PIPEW 4
#define F_DIR 5
#define F_HOST 6   /* a file or pipe on the host: ino is the node id */
#define F_HDIR 7   /* a folder on the host */
#define is_file(k) ((k) == F_FILE || (k) == F_HOST)
#define is_dir(k) ((k) == F_DIR || (k) == F_HDIR)
#define M_READ 0
#define M_TRUNC 1
#define M_APPEND 2
static struct file ftab[NFILE];
static int fsize[NFILE];   /* the size of a host file when it was opened, -1 for a pipe (a separate table: a bigger struct file makes every file call dearer) */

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
/* A byte as an int. Clang carries a loaded char round a loop as an i8 and masks it (an and 255, 27 tokens) at every use; the empty asm hides that
 * the value came from a load, so it is a plain int. */
static inline __attribute__((always_inline)) int byte_at(const char *p) { int c = (unsigned char)*p; __asm__("" : "+r"(c)); return c; }
static int slen(const char *s) { int n = 0; while (s[n]) n++; return n; }
static int seq(const char *a, const char *b) {
    while (*a) { if (byte_at(a) != byte_at(b)) return 0; a++; b++; }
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
#define SYS_RENAME 12

static int lookup_child(int dir, const char *name, int n) {
    int i;
    struct inode *ip = &itab[1];   /* stepped: clang indexes itab[i] with a multiply by 40, and the lowering makes that 28 instructions a turn */
    for (i = 1; i < NINODE; i++, ip++) {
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

/* a new inode of the type, its number, or 0 (the root is never one) when the name is empty or over 15 bytes or the table is full */
static int ialloc(int parent, const char *name, int n, int type) {
    int i;
    if (n <= 0) return 0;
    if (n >= NAMELEN) return 0;
    for (i = 1; i < NINODE; i++) {
        struct inode *ip = &itab[i];
        if (ip->type != T_FREE) continue;
        ip->type = type; ip->parent = parent; ip->size = 0;
        int k;
        for (k = 0; k < n; k++) ip->name[k] = name[k];
        ip->name[n] = 0;
        return i;
    }
    return 0;
}

/* ---------------------------------------------------------- host-backed files
 * A live session with a state dir keeps its files on the host (docs: workbench transformer-microkernel/42-design.md). vfs[0] on: every path
 * goes to the host and the ramfs is not touched. The kernel keeps what an open file needs: the ftab entry, and a 16 KiB buffer of its own at
 * fdata_of space (unused then). vcall() stores the request in vfs[], emits 0x06 like getc_in emits 0x05 and takes the host's byte as the value of
 * a store8: the engine stops there, the host peeks vfs[] (and paths, data), pokes the answer (no tokens) and says go. 1 = served; 0 = nobody
 * answers, so every call is -1. Ops: 1 open 2 read 3 write 4 mkdir 5 unlink (b = 1: the folder with all it holds) 6 stat 7 readdir 8 path 9 rename 10 pipe (a b c d in, r r2 out).
 * Small reads fill the buffer, small writes collect in it, a transfer of 4 KiB or more goes straight between the host and the caller's buffer.
 * Dirty buffers are flushed at close, when full, and before any other host call, so the host sees every write in order; the first write into an
 * empty buffer and a flush drop the read buffers of the node (a loop of getc and putc on two files costs one call per 16 KiB, not per byte). A failed write sticks in file.err: the next write, the close and the shell's message report it. */
#define V_OPEN 1
#define V_READ 2
#define V_WRITE 3
#define V_MKDIR 4
#define V_UNLINK 5
#define V_STAT 6
#define V_READDIR 7
#define V_PATH 8
#define V_RENAME 9
#define V_PIPE 10
#define HBUF 16384
#define HBIG 4096
#define hbuf(f) hi(FDATA_AT + (unsigned)(f) * HBUF)
static volatile int vfs[8];   /* [0] on, [1] op, [2..5] a b c d, [6] r, [7] r2 */
static int vd;                /* host files with unflushed writes */
static int verr;              /* -3 policy, -4 no space, -5 damaged data: why the last host call failed, else 0 (err() says it in words) */
static int wfail;             /* a close lost data (the code), until the shell has said so */
static int vcall(int op, int a, int b, int c, int d);
static int hcall(int op, int a, int b, int c, int d) {
    int r = vcall(op, a, b, c, d);
    verr = r < -2 ? r : 0;
    return r;
}
static void drop_reads(int node) {
    int i;
    for (i = 0; i < NFILE; i++) if (ftab[i].kind == F_HOST) if (ftab[i].ino == node) if (ftab[i].mode == M_READ) ftab[i].bn = 0;
}
static void fl(int f) {
    struct file *fp = &ftab[f];
    int n = fp->bn, r;
    if (fp->mode == M_READ) return;
    if (n <= 0) return;
    fp->bn = 0; vd--;
    r = hcall(V_WRITE, fp->ino, fp->b0, n, (int)hbuf(f));
    drop_reads(fp->ino);
    if (r != n) fp->err = r < 0 ? r : -4;
}
/* the other descriptors of a node that hold unflushed writes: they go first, so the host sees the writes of two descriptors in the order they were made */
static void fl_node(int node, int except) {
    int i;
    for (i = 0; i < NFILE; i++) if (i != except) if (ftab[i].refs > 0) if (ftab[i].kind == F_HOST) if (ftab[i].ino == node) fl(i);
}
/* a file cut to nothing: the other writers of it go on from the start, not from an offset it no longer has (no hole, and no stale bytes in the ramfs) */
static void rewind_writers(int kind, int node, int except) {
    int i;
    for (i = 0; i < NFILE; i++) if (i != except) if (ftab[i].refs > 0) if (ftab[i].kind == kind) if (ftab[i].ino == node) if (ftab[i].mode != M_READ) ftab[i].off = 0;
}
static void fl_all(void) {
    int i;
    for (i = 0; i < NFILE; i++) if (ftab[i].refs > 0) if (ftab[i].kind == F_HOST) fl(i);
}
static int hc(int op, int a, int b, int c, int d) { if (vd) fl_all(); return hcall(op, a, b, c, d); }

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
/* the last reference flushes a host file: 0, or the code of a write that was lost */
static int fput(int f) {
    struct file *fp = &ftab[f];
    int e = 0;
    fp->refs = fp->refs - 1;
    if (fp->refs > 0) return 0;
    if (fp->kind == F_PIPEW) pused[fp->ino] = pused[fp->ino] - 1;
    if (fp->kind == F_PIPER) pused[fp->ino] = pused[fp->ino] - 1;
    if (fp->kind == F_HOST) { fl(f); e = fp->err; }
    fp->kind = F_NONE;
    return e;
}

/* copy n bytes, a word at a time (about 4 times cheaper than a byte loop; unaligned words are fine) */
static void blk(char *d, const char *s, int n) {
    while (n >= 4) { *(int *)d = *(const int *)s; d = d + 4; s = s + 4; n = n - 4; }
    while (n > 0) { *d = *s; d++; s++; n--; }
}
static int h_open(const char *path, int mode) {
    int f = falloc(), fd, node, size;
    struct file *fp;
    if (f < 0) return -1;
    fd = fdalloc(f);
    if (fd < 0) { ftab[f].refs = 0; return -1; }
    node = hc(V_OPEN, (int)path, mode, 0, cwd);   /* the descriptor is taken first: a refusal frees it, and nothing is left behind */
    size = vfs[7];
    fp = &ftab[f];
    if (node >= 0) {
        fp->ino = node; fp->mode = mode; fp->b0 = 0; fp->bn = 0; fp->err = 0;
        if (size < 0) { if (mode == M_READ) { fp->kind = F_HDIR; fp->off = 0; fp->err = -1 - size; return fd; } }
        else {
            fp->kind = F_HOST; fsize[f] = size;
            fp->off = mode == M_APPEND ? size : 0;
            if (mode == M_TRUNC) { drop_reads(node); rewind_writers(F_HOST, node, f); }
            return fd;
        }
    }
    cur->fd[fd] = -1; fp->refs = 0;
    return -1;
}

/* n bytes, or what is left of the file, as the ramfs gives: a tool that stops at a short read must not stop in the middle of a file. The buffer
 * answers only a request it holds whole; any other is fetched from where it starts. */
static int h_read(int f, char *buf, int n) {
    struct file *fp = &ftab[f];
    int m, r, o = fp->off;
    if (n <= 0) return 0;
    if (fp->mode == M_READ) {
        m = fp->b0 + fp->bn - o;
        if (o >= fp->b0) if (m >= n) { blk(buf, hbuf(f) + (o - fp->b0), n); fp->off = o + n; return n; }
        if (n < HBIG) {   /* a small read fetches a whole buffer: the host is asked once per 16 KiB, not per byte */
            r = hc(V_READ, fp->ino, o, HBUF, (int)hbuf(f));
            if (r <= 0) { fp->bn = 0; return r; }
            fp->b0 = o; fp->bn = r;
            m = r < n ? r : n;
            blk(buf, hbuf(f), m); fp->off = o + m;
            return m;
        }
    }
    r = hc(V_READ, fp->ino, o, n, (int)buf);
    if (r > 0) fp->off = o + r;
    return r;
}

static int h_write(int f, const char *buf, int n) {
    struct file *fp = &ftab[f];
    int r;
    if (fp->mode == M_READ) return -1;
    if (fp->err) return -1;
    if (n <= 0) return 0;
    if (n >= HBIG) {   /* straight from the caller's buffer (hc flushes this file's own buffer first, so the order holds) */
        r = hc(V_WRITE, fp->ino, fp->off, n, (int)buf);
        drop_reads(fp->ino);
        if (fp->err) return -1;
        if (r > 0) fp->off = fp->off + r;
        if (r != n) { fp->err = r < 0 ? r : -4; return r; }
        return n;
    }
    if (fp->bn > 0) {
        if (fp->b0 + fp->bn != fp->off || fp->bn + n > HBUF) { fl(f); if (fp->err) return -1; }
    }
    if (fp->bn == 0) { fl_node(fp->ino, f); fp->b0 = fp->off; vd++; drop_reads(fp->ino); }   /* a node with unflushed writes has no read buffer, so a read never has to look */
    blk(hbuf(f) + fp->bn, buf, n);
    fp->bn = fp->bn + n; fp->off = fp->off + n;
    if (fp->bn >= HBUF) fl(f);
    return n;
}

/* the next entry of a folder: its type (1 file, 2 folder) with the name in name[cap], 0 at the end. The host gives entries "type name NUL" a buffer at a time. */
static int h_readdir(int f, char *name, int cap) {
    struct file *fp = &ftab[f];
    const char *e;
    int n = 0, t, r;
    if (fp->b0 >= fp->bn) {
        fp->b0 = 0; fp->bn = 0;
        r = hc(V_READDIR, fp->ino, fp->off, fp->err, (int)hbuf(f));   /* err of a folder: the first node id made after this open, where its listing ends (at most HBUF bytes come) */
        if (r <= 0) return 0;
        fp->bn = r; fp->off = vfs[7];
    }
    e = hbuf(f) + fp->b0;
    t = e[0]; e++;
    while (e[n]) { if (n + 1 < cap) name[n] = e[n]; n++; }
    name[n < cap ? n : cap - 1] = 0;
    fp->b0 = fp->b0 + n + 2;
    return t;
}

/* a pipe on the host is a nameless node: a stream is not cut at 128 KiB, and there is no limit of two */
static int h_pipe(int *fds) {
    int r = falloc(), w, node;
    if (r < 0) return -1;
    w = falloc();
    if (w < 0) { ftab[r].refs = 0; return -1; }
    node = hc(V_PIPE, 0, 0, 0, 0);
    if (node >= 0) {
        fds[0] = fdalloc(r);
        if (fds[0] >= 0) {
            fds[1] = fdalloc(w);
            if (fds[1] >= 0) {
                ftab[r].kind = F_HOST; ftab[r].ino = node; ftab[r].mode = M_READ; ftab[r].b0 = 0; ftab[r].bn = 0; ftab[r].err = 0; fsize[r] = -1;
                ftab[w].kind = F_HOST; ftab[w].ino = node; ftab[w].mode = M_TRUNC; ftab[w].b0 = 0; ftab[w].bn = 0; ftab[w].err = 0; fsize[w] = -1;
                return 0;
            }
            cur->fd[fds[0]] = -1;
        }
    }
    ftab[r].refs = 0; ftab[w].refs = 0;
    return -1;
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
    if (fp->kind == F_HOST) return h_read(f, buf, n);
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
    if (fp->kind == F_HOST) return h_write(f, buf, n);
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
    if (vfs[0]) return h_open(path, mode);
    int ino = namei(path, 0);
    if (ino < 0) {
        if (mode == M_READ) return -1;
        int dir = namei(path, 1);
        if (dir < 0) return -1;
        if (itab[dir].type != T_DIR) return -1;
        ino = ialloc(dir, leaf_name, leaf_len, T_FILE);
        if (ino == 0) return -1;
    }
    int f = falloc();
    if (f < 0) return -1;
    struct file *fp = &ftab[f];
    fp->ino = ino; fp->mode = mode;
    if (itab[ino].type == T_DIR) { if (mode != M_READ) { fp->refs = 0; return -1; } fp->kind = F_DIR; }
    else fp->kind = F_FILE;
    if (mode == M_TRUNC) { itab[ino].size = 0; rewind_writers(F_FILE, ino, f); }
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
    return fput(f);
}

static int k_mkdir(const char *path) {
    if (vfs[0]) return hc(V_MKDIR, (int)path, 0, 0, cwd);   /* 0, or why not */
    if (namei(path, 0) >= 0) return -1;
    int dir = namei(path, 1);
    if (dir < 0) return -1;
    if (itab[dir].type != T_DIR) return -1;
    if (ialloc(dir, leaf_name, leaf_len, T_DIR) == 0) return -1;   /* ialloc gives 0 for "none" */
    return 0;
}

/* The ramfs side of rm: a folder, or with rec (rm -r) a folder and every inode below it, found by the parent chain. Out of line: the frame of syscall stays as it was. */
__attribute__((noinline)) static int ram_unlink(int ino, int rec) {
    int i, j;
    for (i = 1; i < NINODE; i++) {
        if (itab[i].type == T_FREE) continue;
        if (!rec) { if (itab[i].parent == ino) return -2; continue; }   /* not empty */
        for (j = i; j > 0 && j != ino; j = itab[j].parent) ;
        if (j == ino) itab[i].type = T_FREE;
    }
    itab[ino].type = T_FREE;
    return 0;
}

/* rec: a folder goes with all it holds (rm -r), all or none: the host checks every path before it removes the first */
static int k_unlink(const char *path, int rec) {
    if (vfs[0]) { int r = hc(V_UNLINK, (int)path, rec, 0, cwd); return r < -2 ? -1 : r; }   /* -2 not empty; the other reasons are in verr */
    int ino = namei(path, 0);
    if (ino <= 0) return -1;
    return ram_unlink(ino, rec);
}

/* stat: st[0]=type st[1]=size st[2]=ino */
static int k_stat(const char *path, int *st) {
    if (vfs[0]) {
        int r = hc(V_STAT, (int)path, 0, 0, cwd), size = vfs[7];
        if (r < 0) return -1;
        st[0] = size < 0 ? T_DIR : T_FILE; st[1] = size < 0 ? 0 : size; st[2] = r;
        return 0;
    }
    int ino = namei(path, 0);
    if (ino < 0) return -1;
    st[0] = itab[ino].type; st[1] = itab[ino].size; st[2] = ino;
    return 0;
}

/* readdir(fd, name_out, cap): next entry of a directory fd; returns type or 0 at end. A ramfs name is at most 15 bytes; a host name up to cap - 1 */
static int k_readdir(int fd, char *name, int cap) {
    if (fd < 0) return -1;
    if (fd >= NFD) return -1;
    int f = cur->fd[fd];
    if (f < 0) return -1;
    struct file *fp = &ftab[f];
    if (fp->kind == F_HDIR) return h_readdir(f, name, cap);
    if (fp->kind != F_DIR) return -1;
    while (fp->off < NINODE) {
        int i = fp->off;
        fp->off++;
        if (i == 0) continue;
        if (itab[i].type == T_FREE) continue;
        if (itab[i].parent != fp->ino) continue;
        scpy(name, itab[i].name, cap < NAMELEN ? cap : NAMELEN);
        return itab[i].type;
    }
    return 0;
}

static int k_pipe(int *fds) {
    if (vfs[0]) return h_pipe(fds);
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

/* rename: a file replaces a file (a tool writes a new version beside the old one and renames it), nothing else is replaced; a folder never goes into
 * itself; in the ramfs the new name is at most 15 bytes */
static int k_rename(const char *old, const char *nw) {
    if (vfs[0]) return hc(V_RENAME, (int)old, (int)nw, 0, cwd);
    int ino = namei(old, 0), was = namei(nw, 0), dir, i;
    if (ino <= 0) return -1;
    if (was == ino) return 0;
    if (was >= 0) { if (itab[was].type != T_FILE) return -1; if (itab[ino].type != T_FILE) return -1; }
    dir = namei(nw, 1);
    if (dir < 0) return -1;
    if (itab[dir].type != T_DIR) return -1;
    if (leaf_len <= 0) return -1;
    if (leaf_len >= NAMELEN) return -1;
    for (i = dir; i != 0; i = itab[i].parent) if (i == ino) return -1;
    if (dir == ino) return -1;
    if (was > 0) itab[was].type = T_FREE;
    itab[ino].parent = dir;
    for (i = 0; i < leaf_len; i++) itab[ino].name[i] = leaf_name[i];
    itab[ino].name[leaf_len] = 0;
    return 0;
}

static int k_chdir(const char *path) {
    if (vfs[0]) {
        int r = hc(V_STAT, (int)path, 0, 0, cwd);
        if (r < 0) return -1;
        if (vfs[7] >= 0) return -1;
        cwd = r;
        return 0;
    }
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
    case SYS_UNLINK:  return k_unlink((const char *)a, b);
    case SYS_STAT:    return k_stat((const char *)a, (int *)b);
    case SYS_READDIR: return k_readdir(a, (char *)b, c);
    case SYS_PIPE:    return k_pipe((int *)a);
    case SYS_CHDIR:   return k_chdir((const char *)a);
    case SYS_RENAME:  return k_rename((const char *)a, (const char *)b);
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
 * Division in O(32) doubling steps with add/sub/compare only (the lowered i32.mul/div/rem are O(value) loops): b is doubled while it fits
 * in a (the smaller ones kept in dm_u), then the table is walked down, one bit of the quotient a step.
 * Signs use explicit branches (dm_abs, noinline): the vendor lowering maps i32.shr_s by a non-multiple of 8 to a
 * logical shift and a non-constant i32.xor to i32.ne (exact only for 0/1), so clang's branch-free abs idiom
 * (x ^ x>>31) - x>>31 computes garbage in the weights. tests/test_tc.py scans the wasm so it never comes back. */
static unsigned dm_d[32], dm_p[32];
static unsigned dm_r;
static int dm_s;
static unsigned dm_u[33];   /* dm_u[0] stays 0: the end mark of the walk down */
static unsigned tmk_udiv(unsigned a, unsigned b) {
    unsigned q = 1, d = b, *p = dm_u + 1;
    __asm__("" : "+r"(p));   /* keeps p a pointer that steps: clang would turn it into an index and a base added each time */
    dm_r = a;
    if (b == 0) return 0;
    if (b > a) return 0;
    while (d <= a - d) { *p = d; p++; __asm__("" : "+r"(p)); d = d + d; }   /* d: b doubled while it fits; the ones below it are kept */
    a = a - d;                                       /* the top bit of the quotient is 1 */
    for (;;) {
        p--; d = *p;
        if (d == 0) break;
        q = q + q; __asm__("" : "+r"(q));   /* clang would make q + q + 1 an or, which the lowering expands to 250 tokens */
        if (a >= d) { a = a - d; q = q + 1; __asm__ volatile("" : "+r"(a)); }   /* volatile: a real branch, not a select that always pays for the subtraction */
    }
    dm_r = a;
    return q;
}
__attribute__((noinline)) static unsigned dm_abs(int a) { if (a < 0) { dm_s = dm_s + 1; return 0u - (unsigned)a; } return a; }
/* One decimal digit of u, whose power of ten is P (P2, P4, P8: twice, four, eight times it): u is compared with 8P, 4P, 2P and P, and what fits is
 * taken off. Four compares a digit, where a divide by ten walks about 14 doublings of 170 tokens: 2,000 tokens a digit. The volatile barriers keep
 * each step a branch: clang would write selects, which always pay for the subtraction. */
#define FMT_STEP(M, K) if (u >= (M)) { u = u - (M); d = d + (K); __asm__ volatile("" : "+r"(u), "+r"(d)); }
#define FMT_DIGIT(P, P2, P4, P8) d = 0; FMT_STEP(P8, 8) FMT_STEP(P4, 4) FMT_STEP(P2, 2) FMT_STEP(P, 1) *o = '0' + d; o++;
/* decimal text of n into o (>= 11 bytes), returns the length. The digits go from the top: the length is found by comparing, then the cases fall through. */
static int fmt_int(char *o, int n) {
    char *o0 = o;
    unsigned u, d;
    dm_s = 0; u = dm_abs(n);
    if (dm_s) { *o = '-'; o++; }
    if (u < 10) goto d1;
    if (u < 100) goto d2;
    if (u < 1000) goto d3;
    if (u < 10000) goto d4;
    if (u < 100000) goto d5;
    if (u < 1000000) goto d6;
    if (u < 10000000) goto d7;
    if (u < 100000000) goto d8;
    if (u < 1000000000) goto d9;
    d = 0; FMT_STEP(4000000000u, 4) FMT_STEP(2000000000u, 2) FMT_STEP(1000000000u, 1) *o = '0' + d; o++;
d9: FMT_DIGIT(100000000u, 200000000u, 400000000u, 800000000u)
d8: FMT_DIGIT(10000000u, 20000000u, 40000000u, 80000000u)
d7: FMT_DIGIT(1000000u, 2000000u, 4000000u, 8000000u)
d6: FMT_DIGIT(100000u, 200000u, 400000u, 800000u)
d5: FMT_DIGIT(10000u, 20000u, 40000u, 80000u)
d4: FMT_DIGIT(1000u, 2000u, 4000u, 8000u)
d3: FMT_DIGIT(100u, 200u, 400u, 800u)
d2: FMT_DIGIT(10u, 20u, 40u, 80u)
d1: *o = '0' + u; o++;
    return o - o0;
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
/* the reason a host call gave (verr) is said in words: "cannot write (no space)"; a refusal by the policy stands in place of the message, which may say "no such file" */
static void err(const char *cmd, const char *msg, const char *arg) {
    puts_fd(2, cmd); puts_fd(2, ": "); if (arg) { puts_fd(2, arg); puts_fd(2, ": "); } puts_fd(2, verr == -3 ? "denied by policy" : msg);
    if (verr == -4) puts_fd(2, " (no space)");
    if (verr == -5) puts_fd(2, " (stored data damaged)");
    putc_fd(2, '\n');
}

/* ---------------------------------------------------------- commands */
static char **argv;               /* the words of the running stage, inside sargv: argv[argc] == 0 */
static int argc;

/* the input of a command: stdin or argv[first], opened. -1 when it cannot be (said). sclose ends it. A file is read only up to the size it
 * had here (sleft), so a command that streams (head f >> f) never reads back what it wrote itself; a pipe or the console has no bound (-1). */
static int sleft;
static int sopen(int first) {
    int fd = 0, f;
    struct file *fp;
    if (argc > first) { fd = open(argv[first], M_READ); if (fd < 0) { err(argv[0], "no such file", argv[first]); return -1; } }
    f = cur->fd[fd]; sleft = -1;
    if (f >= 0) {
        fp = &ftab[f];
        if (fp->kind == F_FILE) { sleft = itab[fp->ino].size - fp->off; if (sleft < 0) sleft = 0; }
        if (fp->kind == F_HOST) if (fsize[f] >= 0) { sleft = fsize[f] - fp->off; if (sleft < 0) sleft = 0; }
    }
    return fd;
}
static int sread(int fd, char *buf, int n) {
    if (sleft >= 0) { if (n > sleft) n = sleft; if (n <= 0) return 0; }
    n = read(fd, buf, n);
    if (sleft >= 0) if (n > 0) sleft = sleft - n;
    return n;
}
static void sclose(int fd) { if (fd > 0) close(fd); }
/* a read that failed in the middle (damaged host data): said once, the command ends with 1 */
static int rfail(int first) { err(argv[0], "read failed", argc > first ? argv[first] : 0); return 1; }

/* read whole input (stdin or argv[first]) into iobuf, returns length or -1; an input of PIPECAP bytes or more is refused, never cut */
static int slurp(int first) {
    int fd = sopen(first), n, tot = 0;
    if (fd < 0) return -1;
    while ((n = read(fd, iobuf + tot, PIPECAP - tot)) > 0) tot = tot + n;
    iobuf[tot] = 0;
    sclose(fd);
    if (n < 0) { rfail(first); return -1; }
    if (tot >= PIPECAP) { err(argv[0], "too big (limit 131071 bytes)", argc > first ? argv[first] : 0); return -1; }
    return tot;
}

static int atoi_s(const char *p) {
    int n = 0;
    while (*p >= '0') { if (*p > '9') break; int t = n + n; int t8 = t + t; t8 = t8 + t8; n = t8 + t + (*p - '0'); p++; }
    return n;
}

/* "-NUM", the obsolete form of "-n NUM" (head -3): NUM (at most 0x7fffffff), or -1 for any other word. */
static int dash_num(const char *p) {
    const char *q = p + 1;
    int n = 0;
    if (*p != '-') return -1;
    if (*q == 0) return -1;
    while (*q >= '0') {
        if (*q > '9') break;
        if (n > 200000000) n = 0x7fffffff;   /* any run of digits is a count, a huge one the most: atoi_s would wrap it to a negative or a small number */
        else { int t = n + n; int t8 = t + t; t8 = t8 + t8; n = t8 + t + (*q - '0'); }
        q++;
    }
    if (*q) return -1;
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
 * A tool built by tc stores with tool.store8 / tool.store (machine operations: tool RAM only); tmk_sb / tmk_sw do the same by call, and stay for the tools saved before; so it cannot damage the kernel
 * or the files. Functions that return a value leave it on the stack; the others (ram, p4, seek, lit, puts) leave nothing.
 * Output goes through tmk_putc (control-byte filter). tests/test_tc.py scans these for the two ops the lowering gets wrong. */
static int in_ram(unsigned a, unsigned n) { return a >= TMK_RAM && a - TMK_RAM <= TMK_RAMSZ && n <= TMK_RAMSZ - (a - TMK_RAM); }
static int lit_at;
#define ABI __attribute__((noinline, used))
/* Zeroes the first n bytes of tool RAM, a pointer stepping 4 bytes a store. clang folds a run of stores into one base and offsets, and the lowering
 * turns each offset into an add (25 tokens a word instead of 20), so the barrier in Z keeps the pointer's step between stores. 8 words a round pay the
 * round's own compare and jump once for 32 bytes. Measured: 19 tokens a byte as a word loop, 7.9 as folded stores, 5.7 now.
 * Tool RAM is zero from boot, and only a tool writes it (by any means: a store, a read into a buffer, a wild index). tools_ran says one was dispatched
 * before this one, so the first tool of a kernel's memory finds its RAM zero and its first tmk_ram skips the stores (a 64 KB array cost 7 ms a run).
 * The flags are kernel memory, so a peek takes them back with the writes. A tool's tmk_ram call must come before any write of its own: the first
 * call is the one that is skipped. */
static int tools_ran, ram_fresh;
#define Z { *(int *)q = 0; q = q + 4; __asm__("" : "+r"(q)); }
ABI __attribute__((export_name("tmk_ram"))) void tmk_ram(int n) {
    char *q = hi(TMK_RAM), *e;
    if (ram_fresh) { ram_fresh = 0; return; }
    if (n > TMK_RAMSZ) n = TMK_RAMSZ;
    if (n < 0) n = 0;   /* a negative n would wrap e below q, and the unsigned compare of the byte loop would run to the token cap */
    e = q + n;
    while (e - q >= 32) { Z Z Z Z Z Z Z Z }
    while (e - q >= 4) Z
    while (q < e) { *q = 0; q = q + 1; }
}
/* in_ram(a, 1), written out: clang tests that one as an AND with a mask, which the lowering expands into about 100 instructions of bit tests.
 * The barrier keeps it a subtraction and an unsigned compare (an address below tool RAM wraps to a large offset). */
ABI __attribute__((export_name("tmk_sb"))) int tmk_sb(int a, int v) {
    unsigned d = (unsigned)a - TMK_RAM;
    __asm__("" : "+r"(d));
    if (d < TMK_RAMSZ) *hi(a) = v;
    return v;
}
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
    if (is_dir(ftab[cur->fd[fd]].kind)) { k_close(fd); return -1; }
    return fd;
}
/* mode 0 read, 1 truncate (creates), 2 append (creates); a folder gives -1 */
ABI __attribute__((export_name("tmk_fopen"))) int tmk_fopen(const char *path, int mode) {
    int fd;
    if (!path) return -1;
    if (mode < 0) return -1;
    if (mode > M_APPEND) return -1;
    fd = open(path, mode);
    if (fd < 0) return -1;
    if (is_dir(ftab[cur->fd[fd]].kind)) { k_close(fd); return -1; }
    return fd;
}
/* a folder to list with tmk_readdir, or -1 */
ABI __attribute__((export_name("tmk_opendir"))) int tmk_opendir(const char *path) {
    int fd;
    if (!path) return -1;
    fd = open(path, M_READ);
    if (fd < 0) return -1;
    if (!is_dir(ftab[cur->fd[fd]].kind)) { k_close(fd); return -1; }
    return fd;
}
/* the next entry's name in buf (n bytes, in tool RAM, cut to fit): 1 file, 2 folder, 0 at the end, -1 for anything else */
ABI __attribute__((export_name("tmk_readdir"))) int tmk_readdir(int fd, char *buf, int n) {
    if (n < 1) return -1;
    if (!in_ram((unsigned)buf, n)) return -1;
    return k_readdir(fd, buf, n);
}
ABI __attribute__((export_name("tmk_unlink"))) int tmk_unlink(const char *path) { if (!path) return -1; return k_unlink(path, 0); }
ABI __attribute__((export_name("tmk_mkdir"))) int tmk_mkdir(const char *path) { if (!path) return -1; return k_mkdir(path); }
ABI __attribute__((export_name("tmk_rename"))) int tmk_rename(const char *old, const char *nw) { if (!old) return -1; if (!nw) return -1; return k_rename(old, nw); }
static int to_console(int fd) {
    int f;
    if (fd < 0) return 0;
    if (fd >= NFD) return 0;
    f = cur->fd[fd];
    return f >= 0 && ftab[f].kind == F_CONS;
}
/* the bytes n of buf (tool RAM) to fd: -1 and nothing written for a control byte but tab and newline (files and the console never carry protocol bytes).
 * DEL is a file byte, as for a typed line and `write`; the console does not get it (tmk_putc drops it too). */
ABI __attribute__((export_name("tmk_write"))) int tmk_write(int fd, const char *buf, int n) {
    int i;
    if (n < 0) return -1;
    if (!in_ram((unsigned)buf, n)) return -1;
    for (i = 0; i < n; i++) { unsigned char c = buf[i]; if (c < 32) { if (c != 10) { if (c != 9) return -1; } } if (c == 127) { if (to_console(fd)) return -1; } }
    return k_write(fd, buf, n);
}
/* buf must lie inside tool RAM, else -1 */
ABI __attribute__((export_name("tmk_read"))) int tmk_read(int fd, char *buf, int n) {
    if (n < 0) return -1;
    if (!in_ram((unsigned)buf, n)) return -1;
    int r = k_read(fd, buf, n);   /* the host's answer for a host file is not clamped by h_read: the result is in [-1, n] whatever it says */
    if (r > n) return n;
    if (r < 0) { r = -1; __asm__("" : "+r"(r)); }   /* the barrier keeps clang from a sign-mask select, which the lowering gets wrong */
    return r;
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
/* hash(s, n): the n bytes at s as a number below 256, to index a table of 256 buckets (a tool has no bit operators, and a name looked up by a scan of
 * the others costs a compare of each: 100 names, about 2,000 tokens a lookup). h * 5 + byte, in adds (a shift or a multiply is dear), the low byte kept. */
ABI __attribute__((export_name("tmk_hash"))) int tmk_hash(const char *s, int n) {
    int h = 0, t;
    while (n > 0) { t = h + h; t = t + t; __asm__("" : "+r"(t)); h = t + h + byte_at(s); s++; n--; }
    return h & 255;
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
        if (ino == 0) return 0;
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
        int rec = argc > 1 && seq(argv[1], "-r");   /* rm -r: a folder goes with all it holds */
        for (i = 1 + rec; i < argc; i++) { int r = syscall(SYS_UNLINK, (int)argv[i], rec, 0); if (r < 0) { err("rm", r == -2 ? "directory not empty" : "no such file", argv[i]); rc = 1; } }
        return rc;
    }
    if (seq(c, "touch")) {
        for (i = 1; i < argc; i++) { int fd = open(argv[i], M_APPEND); if (fd < 0) { err("touch", "cannot touch", argv[i]); rc = 1; } else if (close(fd) < 0) { err("touch", "write failed", argv[i]); rc = 1; } }
        return rc;
    }
    if (seq(c, "cd")) { if (syscall(SYS_CHDIR, (int)(argc > 1 ? argv[1] : "/"), 0, 0) < 0) { err("cd", "no such directory", argv[1]); return 1; } return 0; }
    if (seq(c, "pwd")) {
        if (vfs[0]) {   /* the host knows the path, and may have removed the folder */
            int n = hc(V_PATH, cwd, 0, PIPECAP, (int)iobuf);
            if (n < 0) { err("pwd", "no such directory", 0); return 1; }
            if (n > PIPECAP) n = PIPECAP;
            write(1, iobuf, n);
        } else if (cwd == 0) putc_fd(1, '/'); else pwd_rec(cwd);
        putc_fd(1, '\n'); return 0;
    }
    if (seq(c, "uname")) { char b[40]; syscall(SYS_UNAME, (int)b, 0, 0); puts_fd(1, b); putc_fd(1, '\n'); return 0; }
    if (seq(c, "help")) { puts_fd(1, TMK_HELP); return 0; }
    if (seq(c, "wait")) return 0;
    {   /* a tool may write tool RAM: the next one must not trust it zero. */
        int r;
        ram_fresh = !tools_ran; tools_ran = 1;
        r = ext_dispatch(c);
        if (r >= 0) return r;
        ram_fresh = 0;   /* a tool that returned a negative code looks the same as no tool: tools_ran stays 1 */
    }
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
    for (k = 0; k < NFD; k++) if (p->fd[k] >= 0) { int e = k_close(k); if (e < 0) wfail = e; }
    cur = save;
    p->state = 0;
}

/* parse one command line [s, e) into stages and run it. A line that does not fit, or that the shell cannot carry out as written, is
 * refused with one `sh:` error (status 2) before any of its stages runs or is opened: a word is never cut, a `>` target never emptied by a
 * line that then fails, no stage runs of a part with an empty stage, a redirect with no file name or a second `>` (or `<`). A segment is
 * parts joined by `&&` and `||`, and each part is read and refused when its turn comes, so the parts before it have run; a part that
 * its operator skips is still read, and prints its refusal, but does not run. The shell has one input
 * and one output: `<` is the first stage's stdin and `>` the last stage's stdout, wherever the line writes them. `tmk/policy.py` `_parse`
 * is the host's copy of every rule here, in the same order: the first problem a line has, reading from the left, is the one named.
 * Room is for the longest line (ARGCAP - 1 bytes):
 * every word and its NUL take at least one more byte than their text (a separator or two quotes), so abuf holds all of them, and a
 * word that is not the last starts at least 2 bytes after the previous one, so at most ARGCAP / 2 words, plus one 0 after each stage. */
#define MAXSTAGE 256   /* a stage takes at least 2 bytes of the line ("a|"), so ARGCAP / 2 stages is what a line can hold: no stage limit beyond the line's. The cost is 12 bytes of zeroed statics a stage (3 KiB), no tokens (a stage is run one after another, with 2 pipe buffers in all) */
_Static_assert(MAXSTAGE >= ARGCAP / 2, "a line can hold more stages than the shell has room for");
static volatile int exit_status;   /* volatile: only the host reads it. The status of the last command of a line (a POSIX shell's `$?`), peeked when the line is done (tmk/dma.py `status`) */
static const char *chain_at;   /* run_line stops at a `&&` or `||` and leaves here the text after it (the second operator byte is at chain_at[-1]); 0 when the segment has no more */
static int st_first[MAXSTAGE], st_argc[MAXSTAGE];
static char *redir_out, *redir_in;
static int redir_mode;
static char *sargv[ARGCAP / 2 + MAXSTAGE];

#define TOO_LONG "line too long (511 bytes at most)"
static int sh_err(const char *msg) { verr = 0; err("sh", msg, 0); return 2; }   /* the status of a segment the shell refuses */
#define NO_FILE "redirect with no file name"
#define EMPTY_STAGE "empty pipe stage"
#define UNCLOSED "unclosed quote"

/* A blank or an operator: a word of a command line ends here. Letters and digits leave after two or three compares. The barriers keep the
 * compares apart: clang folds them into one bit test (1 << c & mask), and the lowering does a shift by a variable in a loop: 1100 tokens for
 * one character, a fifth of a shell session. */
static int ends_word(int c) {
    if (c > '>') return c == '|';
    __asm__("" : "+r"(c));
    if (c > '&') { if (c == '<') return 1; __asm__("" : "+r"(c)); return c == '>'; }
    if (c == ' ') return 1;
    __asm__("" : "+r"(c));
    if (c == '&') return 1;
    __asm__("" : "+r"(c));
    return c == '\t';
}

/* run_line runs the part of a segment up to its first `&&` or `||` (the rest is for run_chain) and returns its status: the last stage's, 1 for a stage that did not get to run (no process, a
 * file that does not open, a pipe), 2 for a part the shell refuses, and `prev` (the status before it) for one with no word at all, which runs nothing, and for `go` 0: the part is read all
 * the same (it is where the next operator is) but not run. */
static int run_line(const char *s, const char *e, int prev, int go) {
    int nst = 1, na = 0, rc = prev;
    if (e - s > ARGCAP - 1) return sh_err(TOO_LONG);
    apos = 0; redir_out = 0; redir_in = 0; redir_mode = M_TRUNC; wfail = 0;
    st_first[0] = 0;
    int pending = 0; /* 1: next word is > target, 2: >>, 3: < */
    while (s < e) {
        int ch = byte_at(s);
        if (ch == ' ') { s++; continue; }
        if (ch == '\t') { s++; continue; }
        if (ch == '#') break;
        if (ch == '|') {
            if (s + 1 < e) { if (s[1] == '|') { chain_at = s + 2; e = s; continue; } }   /* `||`: this part ends here, run_chain takes the rest */
            if (pending) return sh_err(NO_FILE);
            if (na == st_first[nst - 1]) return sh_err(EMPTY_STAGE);
            if (nst == MAXSTAGE) return sh_err("too many pipes");
            st_argc[nst - 1] = na - st_first[nst - 1]; sargv[na] = 0; na++; st_first[nst] = na; nst++; s++; continue;
        }
        if (ch == '&') {
            if (s + 1 < e) { if (s[1] == '&') { chain_at = s + 2; e = s; continue; } }
            s++; continue;
        }
        if (ch == '>') {   /* not '>' || '<': clang folds them into (ch | 2) == '>', and the lowering expands the or (400 tokens) */
            if (pending) return sh_err(NO_FILE);
            if (redir_out != 0) return sh_err("more than one > in a line");
            s++; pending = 1; if (s < e) { if (*s == '>') { s++; pending = 2; } } continue;
        }
        if (ch == '<') {
            if (pending) return sh_err(NO_FILE);
            if (redir_in != 0) return sh_err("more than one < in a line");
            s++; pending = 3; continue;
        }
        char *w = abuf + apos;
        int quoted = 0;   /* the quote that is open: '"' (with \" and \\ escapes) or '\'' (every byte literal, as in sh); a word goes on across a closing quote and opens another anywhere: 'my file'.txt is one word */
        while (s < e) {
            int d = byte_at(s);
            if (quoted) {
                if (d == quoted) { quoted = 0; s++; continue; }
                if (d == '\\') { if (quoted == '"') { if (s + 1 < e) { if (s[1] == '"' || s[1] == '\\') { s++; d = *s; } } } }
            } else {
                if (d == '"') { quoted = d; s++; continue; }
                if (d == '\'') { quoted = d; s++; continue; }
                if (ends_word(d)) break;
            }
            abuf[apos] = d; apos++;
            s++;
        }
        abuf[apos] = 0; apos++;
        if (pending == 1) { redir_out = w; redir_mode = M_TRUNC; }
        else if (pending == 2) { redir_out = w; redir_mode = M_APPEND; }
        else if (pending == 3) { redir_in = w; }
        else { sargv[na] = w; na++; }
        pending = 0;
    }
    if (pending) return sh_err(NO_FILE);
    sargv[na] = 0;
    st_argc[nst - 1] = na - st_first[nst - 1];
    if (st_argc[nst - 1] == 0) { if (nst > 1) return sh_err(EMPTY_STAGE); return prev; }   /* no word at all (only separators, or a lone "> f"): nothing runs */

    if (go == 0) return prev;
    /* stages run one after another; pipes buffer the whole stream */
    int prev_rd = -1; /* global file index of previous pipe read end */
    int st;
    struct proc *sh = cur;
    for (st = 0; st < nst; st++) {
        argc = st_argc[st];
        argv = sargv + st_first[st];
        struct proc *p = spawn(argv[0]);
        rc = 1;
        if (!p) { err("sh", "out of processes", 0); break; }
        int rd_end = -1;
        verr = 0;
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
        verr = 0;
        rc = run_cmd();
        cur = sh;
        reap(p);
        if (wfail) { rc = 1; verr = wfail; err("sh", "write failed", st + 1 < nst ? "pipe" : redir_out ? redir_out : "output"); wfail = 0; }   /* a flush that lost data is never silent */
        prev_rd = rd_end;
    }
    if (prev_rd >= 0) fput(prev_rd);
    cur = sh;
    return rc;
}

/* A segment is parts joined by `&&` and `||`, left to right like a POSIX shell: `a && b` runs b only when a gave 0, `a || b` only when it did not, and a part that is skipped keeps the status
 * (so `false && x || y` runs y). Returns the status of the last part that ran, `prev` when none did. */
static int run_chain(const char *s, const char *e, int status) {
    int op = 0;
    for (;;) {
        int go = 1;
        if (op == '&') { if (status) go = 0; }
        if (op == '|') { if (!status) go = 0; }
        chain_at = 0;
        status = run_line(s, e, status, go);
        if (chain_at == 0) return status;
        s = chain_at; op = chain_at[-1];
    }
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
/* vcall: the host call, see "host-backed files". Same shape as getc_in with 6: the engine stops at this pc (the "i32.const 6; output" pair
 * is in the program once, and tas refuses a raw output op, so no tool can make another), serves the host and injects 1 as the store8's value;
 * with no host the byte is 0. volatile: the host writes vfs[6] and [7] behind the compiler's back. */
__attribute__((noinline)) static int vcall(int op, int a, int b, int c, int d) {
    vfs[1] = op; vfs[2] = a; vfs[3] = b; vfs[4] = c; vfs[5] = d; vfs[6] = -1; vfs[7] = 0;
    putchar(6);
    *INBOX = *INPORT;
    if (*INBOX == 0) return -1;
    return vfs[6];
}

/* getc_in: emit the wait_input marker 0x05, then store8 the host byte into INBOX.
 * transformer engine: the byte token of the first i32.store8 after out(05) is
 *   injected by the host into the live KV/hull state (no replay).
 * reference interpreter: same rule (input_stream=...).
 * wasmtime: the output_byte(5) callback writes the byte to INPORT, which the
 *   store8 copies. All three agree bit for bit. 0 = end of input. */
__attribute__((noinline)) static int getc_in(void) {
    putchar(5);
    *INBOX = *INPORT;
    return *INBOX;
}

static void run_script(const char *input) {
    const char *s = input;
    int status = 0;
    while (*s) {
        const char *e = s;
        int bad = 0;   /* a quote that never closes before the end of the line: the segment is refused, as sh does */
        for (;;) {
            int c = byte_at(e);
            if (c == 0) break;
            if (c == '\n') break;
            if (c == ';') break;
            if (c == '"') {   /* a quote opens anywhere in a word, and ';' does not split inside it: \" and \\ escape in "...", nothing in '...' (run_line). A loop of its own for each quote: a loop that compares with a variable costs 50% more tokens a byte than one that compares with a constant */
                e++;
                while (*e) {
                    if (*e == '\n') break;
                    if (*e == '"') break;
                    if (*e == '\\') { if (e[1] == '"' || e[1] == '\\') e++; }
                    e++;
                }
                if (*e != '"') { bad = 1; break; }
            }
            if (c == '\'') {
                e++;
                while (*e) {
                    if (*e == '\n') break;
                    if (*e == '\'') break;
                    e++;
                }
                if (*e != '\'') { bad = 1; break; }
            }
            e++;
        }
        const char *t = s;
        while (t < e) { if (*t != ' ') break; t++; }
        if (t < e) {
            putchar('$'); putchar(' ');
            const char *q = t; while (q < e) { putchar(*q); q++; }
            putchar('\n');
            if (bad) status = sh_err(UNCLOSED);
            else status = run_chain(t, e, status);
        }
        putchar(30);
        if (*e == 0) break;
        s = e + 1;
    }
    exit_status = status;
}

static char lbuf[ARGCAP];

void compute(const char *input) {
    boot();
    if (*input) { run_script(input); return; }
    /* interactive: an empty prompt boots a live shell that reads lines via wait_input */
    while (1) {
        int n = 0, c, big = 0;   /* big: the line has more than ARGCAP - 1 bytes: it is refused whole, never cut */
        while (1) {
            c = getc_in();
            if (c == 0) break;
            if (c == '\n') break;
            if (c < 32) { if (c != '\t') continue; }  /* drop control bytes (\r, 0x04, 0x05, 0x15, ...) */
            if (n < ARGCAP - 1) { lbuf[n] = c; n++; } else big = 1;
        }
        lbuf[n] = 0;
        if (big) { exit_status = sh_err(TOO_LONG); putchar(30); }
        else if (n > 0) run_script(lbuf);
        else if (c != 0) putchar(30);
        if (c == 0) break;
    }
}
