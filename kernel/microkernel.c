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
#define FCAP 512
#define NFILE 16
#define NFD 8
#define NPROC 8
#define PIPECAP 1024
#define MAXARGS 12
#define ARGCAP 512

/* ---------------------------------------------------------- ramfs */
struct inode { int type; int parent; int size; int pad; char name[NAMELEN]; int pad2[2]; }; /* 32 bytes */
#define T_FREE 0
#define T_FILE 1
#define T_DIR  2
static struct inode itab[NINODE];
static char fdata[NINODE][FCAP];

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

static char pbuf[2][PIPECAP];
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

static int k_read(int fd, char *buf, int n) {
    if (fd < 0) return -1;
    if (fd >= NFD) return -1;
    int f = cur->fd[fd];
    if (f < 0) return -1;
    struct file *fp = &ftab[f];
    int got = 0;
    if (fp->kind == F_FILE) {
        struct inode *ip = &itab[fp->ino];
        char *d = fdata[fp->ino];
        while (got < n) { if (fp->off >= ip->size) break; buf[got] = d[fp->off]; fp->off++; got++; }
        return got;
    }
    if (fp->kind == F_PIPER) {
        int p = fp->ino;
        while (got < n) { if (prd[p] >= plen[p]) break; buf[got] = pbuf[p][prd[p]]; prd[p]++; got++; }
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
    int i = 0;
    if (fp->kind == F_CONS) { while (i < n) { putchar(buf[i]); i++; } return n; }
    if (fp->kind == F_FILE) {
        struct inode *ip = &itab[fp->ino];
        char *d = fdata[fp->ino];
        while (i < n) { if (fp->off >= FCAP) break; d[fp->off] = buf[i]; fp->off++; i++; }
        if (fp->off > ip->size) ip->size = fp->off;
        return i;
    }
    if (fp->kind == F_PIPEW) {
        int p = fp->ino;
        while (i < n) { if (plen[p] >= PIPECAP) break; pbuf[p][plen[p]] = buf[i]; plen[p]++; i++; }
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
static void putn_fd(int fd, int n) {
    char b[12];
    int i = 0;
    if (n < 0) { putc_fd(fd, '-'); n = 0 - n; }
    if (n == 0) { putc_fd(fd, '0'); return; }
    int p = 1, t = n;
    while (t >= 10) { int q = 0; while (t >= 10) { t = t - 10; q++; } t = q; int p2 = p + p; int p8 = p2 + p2; p8 = p8 + p8; p = p8 + p2; }
    while (p > 0) {
        int d = 0;
        while (n >= p) { n = n - p; d++; }
        b[i] = '0' + d; i++;
        int q = 0, r = p;
        while (r >= 10) { r = r - 10; q++; }
        p = q;
    }
    write(fd, b, i);
}
static void err(const char *cmd, const char *msg, const char *arg) {
    puts_fd(2, cmd); puts_fd(2, ": "); if (arg) { puts_fd(2, arg); puts_fd(2, ": "); } puts_fd(2, msg); putc_fd(2, '\n');
}

/* ---------------------------------------------------------- commands */
static char *argv[MAXARGS];
static int argc;
static char iobuf[PIPECAP];

static int cmd_cat(void) {
    int i, n;
    if (argc < 2) { while ((n = read(0, iobuf, PIPECAP)) > 0) write(1, iobuf, n); return 0; }
    for (i = 1; i < argc; i++) {
        int fd = open(argv[i], M_READ);
        if (fd < 0) { err("cat", "no such file", argv[i]); continue; }
        while ((n = read(fd, iobuf, PIPECAP)) > 0) write(1, iobuf, n);
        close(fd);
    }
    return 0;
}

/* read whole input (stdin or argv[first]) into iobuf, returns length or -1 */
static int slurp(int first) {
    int fd = 0, n, tot = 0;
    if (argc > first) { fd = open(argv[first], M_READ); if (fd < 0) { err(argv[0], "no such file", argv[first]); return -1; } }
    while ((n = read(fd, iobuf + tot, PIPECAP - tot)) > 0) tot = tot + n;
    if (fd > 0) close(fd);
    return tot;
}

static int cmd_wc(void) {
    int n = slurp(1), i, l = 0, w = 0, inw = 0;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) {
        char c = iobuf[i];
        if (c == '\n') l++;
        int sp = 0;
        if (c == ' ') sp = 1;
        if (c == '\n') sp = 1;
        if (c == '\t') sp = 1;
        if (sp) { inw = 0; } else { w = w + 1 - inw; inw = 1; }
    }
    putn_fd(1, l); putc_fd(1, ' '); putn_fd(1, w); putc_fd(1, ' '); putn_fd(1, n);
    if (argc > 1) { putc_fd(1, ' '); puts_fd(1, argv[1]); }
    putc_fd(1, '\n');
    return 0;
}

static int cmd_grep(void) {
    if (argc < 2) { err("grep", "usage: grep PAT [FILE]", 0); return 2; }
    int n = slurp(2);
    if (n < 0) return 2;
    const char *pat = argv[1];
    int pl = slen(pat), s = 0, i, found = 1;
    for (i = 0; i <= n; i++) {
        if (i < n) { if (iobuf[i] != '\n') continue; }
        if (i > s) {
            int j, hit = 0;
            for (j = s; j + pl <= i; j++) {
                int k = 0;
                while (k < pl) { if (iobuf[j + k] != pat[k]) break; k++; }
                if (k == pl) { hit = 1; break; }
            }
            if (hit) { write(1, iobuf + s, i - s); putc_fd(1, '\n'); found = 0; }
        }
        s = i + 1;
    }
    return found;
}

static int atoi_s(const char *p) {
    int n = 0;
    while (*p >= '0') { if (*p > '9') break; int t = n + n; int t8 = t + t; t8 = t8 + t8; n = t8 + t + (*p - '0'); p++; }
    return n;
}

static int cmd_head(void) {
    int lines = 10, first = 1;
    if (argc > 2) { if (seq(argv[1], "-n")) { lines = atoi_s(argv[2]); first = 3; } }
    int n = slurp(first), i, e = 0;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) { if (e >= lines) break; if (iobuf[i] == '\n') e++; }
    write(1, iobuf, i);
    return 0;
}

static int cmd_tr(void) {
    if (argc < 3) { err("tr", "usage: tr SET1 SET2", 0); return 1; }
    const char *a = argv[1], *b = argv[2];
    int bl = slen(b), n = slurp(3), i;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) {
        int k = 0;
        while (a[k]) {
            if (a[k] == iobuf[i]) { int j = k; if (j >= bl) j = bl - 1; iobuf[i] = b[j]; break; }
            k++;
        }
    }
    write(1, iobuf, n);
    return 0;
}

static int cmd_ls(void) {
    const char *path = argc > 1 ? argv[1] : ".";
    int fd = open(path, M_READ);
    if (fd < 0) { err("ls", "no such file or directory", path); return 1; }
    char name[NAMELEN];
    int t;
    if (ftab[cur->fd[fd]].kind == F_FILE) { puts_fd(1, path); putc_fd(1, '\n'); close(fd); return 0; }
    while ((t = syscall(SYS_READDIR, fd, (int)name, 0)) > 0) {
        puts_fd(1, name);
        if (t == T_DIR) putc_fd(1, '/');
        putc_fd(1, '\n');
    }
    close(fd);
    return 0;
}

static int cmd_stat(void) {
    int st[3], i, rc = 0;
    for (i = 1; i < argc; i++) {
        if (syscall(SYS_STAT, (int)argv[i], (int)st, 0) < 0) { err("stat", "no such file", argv[i]); rc = 1; continue; }
        puts_fd(1, argv[i]); puts_fd(1, st[0] == T_DIR ? ": dir inode=" : ": file inode=");
        putn_fd(1, st[2]); puts_fd(1, " size="); putn_fd(1, st[1]); putc_fd(1, '\n');
    }
    return rc;
}

static void pwd_rec(int ino) {
    if (ino == 0) return;
    pwd_rec(itab[ino].parent);
    putc_fd(1, '/'); puts_fd(1, itab[ino].name);
}

static int cmd_ps(void) {
    int i;
    puts_fd(1, "PID PPID CMD\n");
    for (i = 0; i < NPROC; i++) {
        if (ptab[i].state == 0) continue;
        putn_fd(1, ptab[i].pid); putc_fd(1, ' '); putn_fd(1, ptab[i].ppid); putc_fd(1, ' ');
        puts_fd(1, ptab[i].name); putc_fd(1, '\n');
    }
    return 0;
}

static int run_cmd(void) {
    const char *c = argv[0];
    int i, rc = 0;
    if (seq(c, "echo")) {
        for (i = 1; i < argc; i++) { if (i > 1) putc_fd(1, ' '); puts_fd(1, argv[i]); }
        putc_fd(1, '\n'); return 0;
    }
    if (seq(c, "cat")) return cmd_cat();
    if (seq(c, "ls")) return cmd_ls();
    if (seq(c, "wc")) return cmd_wc();
    if (seq(c, "grep")) return cmd_grep();
    if (seq(c, "head")) return cmd_head();
    if (seq(c, "tr")) return cmd_tr();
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
    if (seq(c, "stat")) return cmd_stat();
    if (seq(c, "ps")) return cmd_ps();
    if (seq(c, "uname")) { char b[40]; syscall(SYS_UNAME, (int)b, 0, 0); puts_fd(1, b); putc_fd(1, '\n'); return 0; }
    if (seq(c, "help")) { puts_fd(1, "cmds: help uname ls mkdir cd pwd echo cat wc rm grep head tr touch stat ps wait\nops: ; | > >> < &\n"); return 0; }
    if (seq(c, "wait")) return 0;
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
            if (quoted) { if (d == '"') { s++; break; } }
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
        struct proc *p = spawn(argv[0]);
        if (!p) { err("sh", "out of processes", 0); break; }
        int rd_end = -1;
        /* stdin */
        cur = sh;
        if (prev_rd >= 0) { p->fd[0] = prev_rd; }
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
}

void compute(const char *input) {
    boot();
    const char *s = input;
    while (*s) {
        const char *e = s;
        while (*e) { if (*e == '\n') break; if (*e == ';') break; e++; }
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
