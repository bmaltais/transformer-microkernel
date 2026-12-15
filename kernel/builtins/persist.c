/* tmk-builtin: persist */
/* persist <file>...: emit a TMKW1 frame per file (absolute path, size, checksums, hex bytes). The host turns the
 * frame into a word-store materializer spliced into the running weights (0 replay); on every cold boot the file
 * is recreated from the weights. Frame: "TMKW1 <path> <size> <s1> <s2>\n<hex>\n".
 * The hex goes out in chunks of iobuf (nothing else is running), two digits a byte from a table: about 50 instructions a byte,
 * where a write per digit and a subtraction loop cost 400. A 128 KiB file must fit in one turn. This file also holds what tas
 * shares with it (the hex table, the console flush): persist comes before tas in builtins.txt. */
/* The text of every byte value, two hex digits each: a table costs 3 boot instructions a byte, and saves about 50 instructions
 * a byte over splitting it (a shift is a loop, a select costs 25). */
static const char tmk_hx[513] =
    "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
    "202122232425262728292a2b2c2d2e2f303132333435363738393a3b3c3d3e3f"
    "404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f"
    "606162636465666768696a6b6c6d6e6f707172737475767778797a7b7c7d7e7f"
    "808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f"
    "a0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebf"
    "c0c1c2c3c4c5c6c7c8c9cacbcccdcecfd0d1d2d3d4d5d6d7d8d9dadbdcdddedf"
    "e0e1e2e3e4e5e6e7e8e9eaebecedeeeff0f1f2f3f4f5f6f7f8f9fafbfcfdfeff";
static inline __attribute__((always_inline)) void tmk_hex2(char *o, unsigned x) { *(short *)o = *(const short *)(tmk_hx + x + x); }
/* A frame goes to stdout in chunks (persist; tas writes byte by byte to the console and in 16 KB chunks only to a pipe or a file). The console takes a
 * byte per output op; the kernel's write loop spends 12 instructions on each, eight bytes per round take 4.5. */
/* one byte out and the pointer on: a step is 1 instruction, where b[k] is 3 (an offset becomes a constant and an add) */
#define OUT1 do { putchar(*b); b++; __asm__("" : "+r"(b)); } while (0)
static void out_flush(const char *b, int n) {
    int f = cur->fd[1];
    if (f >= 0 && ftab[f].kind == F_CONS) {
        const char *e = b + n;
        while (b + 8 <= e) { OUT1; OUT1; OUT1; OUT1; OUT1; OUT1; OUT1; OUT1; }
        while (b < e) { putchar(*b); b++; }
    } else write(1, b, n);
}
#define PERSIST_CHUNK 16384
/* A host file is read whole into pbuf (unused while the host serves the pipes), where the ramfs file lies in place. At most FCAP bytes; the path is the
 * one boot recreates it at: 60 bytes and 15 per name, which the ramfs holds (tmk_wfs_open), else it is refused here, not lost at the next boot. */
static char pers_path[64];
static int persist_load(const char *path, const unsigned char **d) {
    int st[3], fd, n, tot = 0, k, run = 0, pl;
    if (syscall(SYS_STAT, (int)path, (int)st, 0) < 0) { err("persist", "no such file", path); return -1; }
    if (st[0] != T_FILE) { err("persist", "not a file", path); return -1; }
    if (st[1] > FCAP) { err("persist", "too big (limit 131072 bytes)", path); return -1; }
    pl = hc(V_PATH, st[2], 0, 63, (int)pers_path);
    if (pl < 1) { err("persist", "no such file", path); return -1; }
    if (pl > 60) { err("persist", "path too long for the boot filesystem (limit 60 bytes)", path); return -1; }
    pers_path[pl] = 0;
    for (k = 0; k <= pl; k++) {
        if (pers_path[k] == '/' || k == pl) { if (run >= NAMELEN) { err("persist", "name too long for the boot filesystem (limit 15 bytes)", path); return -1; } run = 0; }
        else run++;
    }
    fd = open(path, M_READ);
    if (fd < 0) { err("persist", "no such file", path); return -1; }
    while ((n = read(fd, pbuf_of(0) + tot, st[1] - tot)) > 0) tot = tot + n;
    close(fd);
    if (tot != st[1]) { err("persist", "read failed", path); return -1; }
    *d = (const unsigned char *)pbuf_of(0);
    return tot;
}
static int cmd_persist(void) {
    int i, rc = 0;
    if (argc < 2) { err("persist", "usage: persist file...", 0); return 1; }
    for (i = 1; i < argc; i++) {
        int ino = 0, n, s1 = 0, s2 = 0;
        const unsigned char *d, *e;
        if (vfs[0]) { n = persist_load(argv[i], &d); if (n < 0) { rc = 1; continue; } }
        else {
            ino = namei(argv[i], 0);
            if (ino <= 0) { err("persist", "no such file", argv[i]); rc = 1; continue; }
            if (itab[ino].type != T_FILE) { err("persist", "not a file", argv[i]); rc = 1; continue; }
            n = itab[ino].size; d = (const unsigned char *)fdata_of(ino);
        }
        e = d + n;
        char *ob = iobuf, *o = ob;
        const unsigned char *p;
        for (p = d; p + 4 <= e; p = p + 4) {   /* four bytes a round: the offsets are free, the pointer step and the test are paid once */
            s1 = s1 + p[0]; s2 = s2 + s1; s1 = s1 + p[1]; s2 = s2 + s1; s1 = s1 + p[2]; s2 = s2 + s1; s1 = s1 + p[3]; s2 = s2 + s1;
        }
        for (; p < e; p++) { s1 = s1 + *p; s2 = s2 + s1; }
        puts_fd(1, "TMKW1 "); if (vfs[0]) puts_fd(1, pers_path); else pwd_rec(ino); putc_fd(1, ' ');
        putn_fd(1, n); putc_fd(1, ' '); putn_fd(1, s1); putc_fd(1, ' '); putn_fd(1, s2); putc_fd(1, '\n');
        for (p = d; p + 4 <= e; p = p + 4) {
            tmk_hex2(o, p[0]); tmk_hex2(o + 2, p[1]); tmk_hex2(o + 4, p[2]); tmk_hex2(o + 6, p[3]); o = o + 8;
            if (o >= ob + PERSIST_CHUNK - 16) { out_flush(ob, o - ob); o = ob; }
        }
        for (; p < e; p++) { tmk_hex2(o, *p); o = o + 2; }
        *o = '\n'; o++;
        out_flush(ob, o - ob);
    }
    return rc;
}
