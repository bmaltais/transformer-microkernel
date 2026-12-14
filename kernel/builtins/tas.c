/* tmk-builtin: tas */
/* tas <src.s>: stage-0 in-weights assembler (docs/phase3-spec.md 3). Runs inside the transformer weights:
 * reads assembly from ramfs, resolves labels (2 passes), and emits one relocatable TMKS1 frame on stdout:
 *   "TMKS1 <tool> <n> <nrel>\n" + n x "<op 2hex> <imm 8hex LE>[ R1:<extern>]\n" + "END <s1> <s2>\n"
 * s1/s2 = Fletcher-style sums over the 5 raw bytes per instruction. The host verifier links R1 relocations
 * against ksyms.json, derives the knot rows and live-splices the tool (no C compiler). Source syntax:
 *   .tool <name>          (anywhere; tool takes no args, returns rc on the stack)
 *   .func <label>         defines <label> and starts a function: a `return` is relative to the function it is in, and the
 *                         host verifier lets internal calls target only function starts (the first one is the tool entry)
 *   <label>:              label definition
 *   <op> [operand]        one of the 35 author-usable ops; operand = decimal, -n, 0xhex, 'c', or a label/extern
 *   local.addi I,K        local[I] += K: I below 64, K in 24 signed bits (-8388608 to 8388607), one operand with a comma and no space
 *   tool.store8 0         pops value and address, writes the byte only inside tool RAM (0x20000..0x3ffff); tool.store 0 the 4 bytes of a word, each on its own
 *   # or ; comment        (use # inside the live shell: ';' separates commands)
 * Up to 16384 instructions and 4096 labels per tool, source up to FCAP. Mnemonics are matched by a shift-add hash compare chain (no data tables -> no boot cost).
 * Cost: every executed wasm instruction is about 5 tokens, so this file is written in adds, subs and compares (the lowering turns a shift by a
 * non-multiple of 8, a mask other than 255, a multiply or a divide into loops). The source is scanned in place, once per line (no copy, no
 * second pass over a token); the frame goes out in chunks, not one write per line. tests/test_tas.py pins the chain's hashes. */
#define tas_op ((unsigned char *)hi(TAS_OP_AT))
#define tas_imm ((int *)hi(TAS_IMM_AT))
#define tas_ref ((int *)hi(TAS_REF_AT))
#define tas_sym ((unsigned char (*)[16])hi(TAS_SYM_AT))
#define tas_val ((int *)hi(TAS_VAL_AT))
#define tas_hash ((int *)hi(TAS_HASH_AT))   /* open addressing: symbol index + 1, 0 = free */
#define tas_slot ((int *)hi(TAS_SLOT_AT))   /* the hash slot of each symbol, to free it at the next run */
#define TAS_OBSZ (4 * TAS_NSYM)
#define tas_ob ((char *)tas_val)            /* the frame's output chunk: tas_val is dead once the labels are resolved */
static int tas_nsym;
static char tas_name[16];
static int tas_w;
static int tas_cls;   /* what an operand is: 0 none, 1 number, 2 label (branch), 3 label or extern (call), 4 return, 5 INDEX,CONSTANT (local.addi) */
/* the mnemonic's op byte (-1: unknown) and, in tas_cls, its operand class. h = the mnemonic's characters as h = 2h + c.
 * The ops a compiler emits most come first. */
static int tas_opc(unsigned h) {
    if (h == 41338u) { tas_cls = 1; return 0x41; } /* i32.const */
    if (h == 54122u) { tas_cls = 1; return 0x20; } /* local.get */
    if (h == 1504u) { tas_cls = 3; return 0x10; } /* call */
    if (h == 54170u) { tas_cls = 1; return 0x21; } /* local.set */
    if (h == 3172u) { tas_cls = 2; return 0xd; } /* br_if */
    if (h == 10208u) { tas_cls = 0; return 0x6a; } /* i32.add */
    if (h == 10272u) { tas_cls = 0; return 0x45; } /* i32.eqz */
    if (h == 310u) { tas_cls = 2; return 0xc; } /* br */
    if (h == 10312u) { tas_cls = 0; return 0x6b; } /* i32.sub */
    if (h == 6998u) { tas_cls = 4; return 0xf; } /* return */
    if (h == 20642u) { tas_cls = 1; return 0x28; } /* i32.load */
    if (h == 41621u) { tas_cls = 1; return 0x36; } /* i32.store */
    if (h == 108265u) { tas_cls = 5; return 0xe0; } /* local.addi */
    if (h == 227938u) { tas_cls = 1; return 0xe1; } /* tool.store8 */
    if (h == 113941u) { tas_cls = 1; return 0xe2; } /* tool.store */
    if (h == 54159u) { tas_cls = 1; return 0x22; } /* local.tee */
    if (h == 5075u) { tas_cls = 0; return 0x46; } /* i32.eq */
    if (h == 5081u) { tas_cls = 0; return 0x47; } /* i32.ne */
    if (h == 20673u) { tas_cls = 0; return 0x48; } /* i32.lt_s */
    if (h == 20675u) { tas_cls = 0; return 0x49; } /* i32.lt_u */
    if (h == 20633u) { tas_cls = 0; return 0x4a; } /* i32.gt_s */
    if (h == 20635u) { tas_cls = 0; return 0x4b; } /* i32.gt_u */
    if (h == 20613u) { tas_cls = 0; return 0x4c; } /* i32.le_s */
    if (h == 20615u) { tas_cls = 0; return 0x4d; } /* i32.le_u */
    if (h == 20573u) { tas_cls = 0; return 0x4e; } /* i32.ge_s */
    if (h == 20575u) { tas_cls = 0; return 0x4f; } /* i32.ge_u */
    if (h == 165667u) { tas_cls = 1; return 0x2d; } /* i32.load8_u */
    if (h == 165665u) { tas_cls = 1; return 0x2c; } /* i32.load8_s */
    if (h == 83298u) { tas_cls = 1; return 0x3a; } /* i32.store8 */
    if (h == 1590u) { tas_cls = 0; return 0x1a; } /* drop */
    if (h == 6878u) { tas_cls = 0; return 0x1b; } /* select */
    if (h == 331187u) { tas_cls = 1; return 0x2f; } /* i32.load16_u */
    if (h == 331185u) { tas_cls = 1; return 0x2e; } /* i32.load16_s */
    if (h == 166636u) { tas_cls = 1; return 0x3b; } /* i32.store16 */
    if (h == 7150u) { tas_cls = 0; return 0xff; } /* output */
    return -1;
}
static int tas_symi(const unsigned char *s, int n) {
    int i, k;
    unsigned h = 0;
    if (n >= 16) return -1;
    for (k = 0; k < n; k++) { unsigned t = h + h; t = t + t; t = t + t; t = t + t; h = t + h + s[k]; }   /* h * 17 + c: with 9 the numeric labels pile up in one run of slots */
    h = h & (TAS_HSZ - 1);
    while ((i = tas_hash[h])) {
        i--;
        for (k = 0; k < n; k++) if (tas_sym[i][k] != s[k]) break;
        if (k == n) if (tas_sym[i][n] == 0) return i;
        h++; if (h == TAS_HSZ) h = 0;
    }
    if (tas_nsym >= TAS_NSYM) return -1;
    i = tas_nsym; tas_nsym++;
    tas_hash[h] = i + 1; tas_slot[i] = h;
    for (k = 0; k < n; k++) tas_sym[i][k] = s[k];
    tas_sym[i][n] = 0; tas_val[i] = -1;
    return i;
}
static int tas_isnum(const unsigned char *s) { if (*s == '-') return 1; if (*s == 39) return 1; if (*s >= '0') if (*s <= '9') return 1; return 0; }
static int tas_num(const unsigned char *s, int n) {
    int v = 0, i = 0, neg = 0;
    if (s[0] == 39) return s[1];
    if (s[0] == '-') { neg = 1; i = 1; }
    if (n > i + 1) if (s[i] == '0') if (s[i + 1] == 'x') {
        i = i + 2;
        while (i < n) { int c = s[i], d = 0; if (c >= 'a') d = c - 87; else if (c >= 'A') d = c - 55; else d = c - '0';
            v = v + v; v = v + v; v = v + v; v = v + v; v = v + d; i++; }
        return neg ? 0 - v : v;
    }
    while (i < n) { int t = v + v; int t8 = t + t; t8 = t8 + t8; v = t8 + t + (s[i] - '0'); i++; }
    return neg ? 0 - v : v;
}
/* The scan reads a byte through ld(): the empty asm makes it an opaque i32, so clang does not narrow the loop's byte to an i8 and
 * mask it (an and-255 costs 6 instructions) every time it is used. */
static inline __attribute__((always_inline)) unsigned ld(const unsigned char *p) { unsigned c = *p; __asm__("" : "+r"(c)); return c; }
/* Does c end a token? A letter (> 59), a digit or a dot (36..58) never does; ' ' and '\n' nearly always; the rest is rare, and kept out of
 * line so that clang's bit-mask test (a variable shift costs a loop) stays off the hot path. A token also ends at a tab, '#', ';'
 * and the NUL after the last source byte (see tas_nul); any other low byte is part of the token, as it always was. */
__attribute__((noinline)) static int tas_stop_low(unsigned c) { return c == 9 || c == 35 || c == 0; }
static inline __attribute__((always_inline)) int tas_stop(unsigned c) {
    if (c > 59) return 0;
    if (c > 35) return c == 59;
    if (c == 32) return 1;
    if (c == 10) return 1;
    return tas_stop_low(c);
}
/* a NUL inside the source is an ordinary byte; the one after the last byte ends the scan */
static inline __attribute__((always_inline)) int tas_nul(unsigned c, const unsigned char *s, const unsigned char *end) { return c == 0 && s < end; }
static int tas_dir(const unsigned char *s, int n, const char *k) {
    int i;
    for (i = 0; i < n; i++) if (s[i] != k[i]) return 0;
    return k[n] == 0;
}
static int tas_fail(int line, const char *msg) {
    puts_fd(2, "tas: line "); putn_fd(2, line); puts_fd(2, ": "); puts_fd(2, msg); putc_fd(2, '\n');
    return 1;
}
static inline __attribute__((always_inline)) int tas_blank(unsigned c) { return c == 32 || c == 9; }
/* pass 1 + labels + frame. b[n] is 0 during the scan and gets `save` back before any output: it can be the first byte of the
 * file the output goes to. */
static int tas_asm(unsigned char *b, int n, unsigned char save) {
    const unsigned char *end = b + n;
    unsigned char *s = b;
    int line = 0, ni = 0, k, fs = 0;
    unsigned char *po = tas_op;   /* where instruction ni goes: an array index costs 7 instructions more than a running pointer */
    int *pi = tas_imm, *pr = tas_ref;
    tas_name[0] = 0;
    while (s < end) {
        unsigned c = ld(s), h = 0;
        unsigned char *t1, *t2, *lt = 0;
        int l1, l2, ll = 0;
        line++;
        while (tas_blank(c)) c = ld(++s);
        t1 = s;
        for (;;) {   /* the mnemonic, and its hash */
            while (!tas_stop(c)) { h = h + h + c; c = ld(++s); }
            if (!tas_nul(c, s, end)) break;
            h = h + h; c = ld(++s);
        }
        l1 = s - t1;
        while (tas_blank(c)) c = ld(++s);
        t2 = s;
        for (;;) {   /* the operand */
            while (!tas_stop(c)) c = ld(++s);
            if (!tas_nul(c, s, end)) break;
            c = ld(++s);
        }
        l2 = s - t2;
        while (c != 10) { if (s >= end) break; c = ld(++s); }   /* whatever follows the second token, and a comment */
        s++;
        if (l1 == 0) continue;
        if (*t1 == '.') {   /* .tool <name> | .func <label> */
            if (l2 == 0) return tas_fail(line, "syntax");
            if (l2 >= 16) return tas_fail(line, "syntax");
            if (tas_dir(t1, l1, ".tool")) {
                for (k = 0; k < l2; k++) tas_name[k] = t2[k];
                tas_name[l2] = 0;
                continue;
            }
            if (!tas_dir(t1, l1, ".func")) return tas_fail(line, "bad op");
            fs = ni; lt = t2; ll = l2;
        } else if (t1[l1 - 1] == ':') {
            if (l2) return tas_fail(line, "syntax");   /* one statement per line: "x: op" is rejected, not dropped */
            lt = t1; ll = l1 - 1;
        }
        if (lt) {
            int si = tas_symi(lt, ll);
            if (si < 0) return tas_fail(line, "overflow");
            if (tas_val[si] >= 0) return tas_fail(line, "duplicate label");
            tas_val[si] = ni;
            continue;
        }
        int o = tas_opc(h);
        if (o < 0) return tas_fail(line, "bad op");
        if (ni >= TAS_MAXI) return tas_fail(line, "overflow");
        *po = o; *pi = 0; *pr = -1;
        if (tas_cls == 1) { if (l2) { if (!tas_isnum(t2)) return tas_fail(line, "bad arg"); *pi = tas_num(t2, l2); } }
        else if (tas_cls == 2 || tas_cls == 3) {
            if (l2 == 0) return tas_fail(line, "bad arg");
            int si = tas_symi(t2, l2);
            if (si < 0) return tas_fail(line, "overflow");
            *pr = si;
        } else if (tas_cls == 5) {   /* local.addi INDEX,CONSTANT: the local below 64 in byte 3, the constant in 24 signed bits below it */
            int a, b;
            for (k = 0; k < l2; k++) if (t2[k] == ',') break;
            if (k == 0) return tas_fail(line, "bad arg");
            if (k >= l2 - 1) return tas_fail(line, "bad arg");
            if (!tas_isnum(t2)) return tas_fail(line, "bad arg");
            if (!tas_isnum(t2 + k + 1)) return tas_fail(line, "bad arg");
            a = tas_num(t2, k); b = tas_num(t2 + k + 1, l2 - k - 1);
            if (a < 0) return tas_fail(line, "bad arg");
            if (a > 63) return tas_fail(line, "bad arg");
            if (b < -8388608) return tas_fail(line, "bad arg");
            if (b > 8388607) return tas_fail(line, "bad arg");
            if (b < 0) { __asm__("" : "+r"(b)); b = b + 16777216; }   /* the barrier: else clang writes b + ((b >> 7) & 2^24), a shift by 7 and a mask */
            __asm__("" : "+r"(a), "+r"(b));   /* the two ranges are disjoint bit fields, and clang would write an or, which the lowering gets wrong */
            *pi = b + a * 16777216;
        } else if (tas_cls == 4) *pi = fs - ni - 1;      /* return: ~(pc - start of its function) */
        else if (l2) return tas_fail(line, "bad arg");
        ni++; po++; pi++; pr++;
    }
    b[n] = save;
    if (tas_name[0] == 0) return tas_fail(line, "no .tool");
    if (ni == 0) return tas_fail(line, "empty");
    /* pass 2: labels -> relative offsets; unresolved call -> extern relocation */
    int nrel = 0, i, s1 = 0, s2 = 0;
    po = tas_op; pi = tas_imm; pr = tas_ref;
    for (i = 0; i < ni; i++, po++, pi++, pr++) {
        int si = *pr;
        if (si < 0) continue;
        if (tas_val[si] >= 0) { *pi = tas_val[si] - i - 1; *pr = -1; }
        else if (*po == 0x10) nrel++;
        else return tas_fail(0, "undefined label");
    }
    puts_fd(1, "TMKS1 "); puts_fd(1, tas_name); putc_fd(1, ' '); putn_fd(1, ni); putc_fd(1, ' '); putn_fd(1, nrel); putc_fd(1, '\n');
    char *ob = tas_ob, *o = ob, *lim = ob + TAS_OBSZ - 64;   /* a line is at most 31 bytes */
    unsigned char *wb = (unsigned char *)&tas_w;
    po = tas_op; pi = tas_imm; pr = tas_ref;
    for (i = 0; i < ni; i++, po++, pi++, pr++) {
        unsigned x = *po, v = *pi;
        int r = *pr;
        s1 = s1 + x; s2 = s2 + s1;
        tmk_hex2(o, x); o[2] = ' '; o = o + 3;
        if (v < 256) {   /* bytes v 0 0 0: the zero bytes only add s1 to s2 */
            s1 = s1 + v; s2 = s2 + s1; s2 = s2 + s1; s2 = s2 + s1; s2 = s2 + s1;
            tmk_hex2(o, v);
            *(int *)(o + 2) = 0x30303030; *(short *)(o + 6) = 0x3030; o = o + 8;
        } else {
            tas_w = v;
            for (k = 0; k < 4; k++) { x = wb[k]; s1 = s1 + x; s2 = s2 + s1; tmk_hex2(o, x); o = o + 2; }
        }
        if (r >= 0) {
            const unsigned char *nm = tas_sym[r];
            *(int *)o = 0x3a315220; o = o + 4;   /* " R1:" */
            while (*nm) { *o = *nm; o++; nm++; }
        }
        *o = '\n'; o++;
        if (o >= lim) { out_flush(ob, o - ob); o = ob; }
    }
    out_flush(ob, o - ob);
    puts_fd(1, "END "); putn_fd(1, s1); putc_fd(1, ' '); putn_fd(1, s2); putc_fd(1, '\n');
    return 0;
}
static int cmd_tas(void) {
    int n = 0, k, rc, fd;
    unsigned char *b = (unsigned char *)iobuf, save;
    if (argc < 2) { err("tas", "usage: tas file.s", 0); return 1; }
    fd = open(argv[1], M_READ);
    if (fd < 0) { err(argv[0], "no such file", argv[1]); return 1; }
    if (ftab[cur->fd[fd]].kind == F_FILE) {   /* the source is read where it lies: a copy would cost 17 instructions a byte */
        int ino = ftab[cur->fd[fd]].ino;
        n = itab[ino].size; b = (unsigned char *)fdata_of(ino);
    } else if (ftab[cur->fd[fd]].kind == F_HOST) {   /* a host file is read into pbuf (unused while the host serves the pipes): up to FCAP bytes, else refused, not cut */
        int m;
        b = (unsigned char *)pbuf_of(0);
        while ((m = read(fd, b + n, FCAP + 1 - n)) > 0) n = n + m;
        if (m < 0) { close(fd); err(argv[0], "read failed", argv[1]); return 1; }
        if (n > FCAP) { close(fd); err(argv[0], "too big (limit 131072 bytes)", argv[1]); return 1; }
    }
    close(fd);
    for (k = 0; k < tas_nsym; k++) tas_hash[tas_slot[k]] = 0;
    tas_nsym = 0;
    save = b[n]; b[n] = 0;   /* the byte after the source is the scan's end mark */
    rc = tas_asm(b, n, save);
    if (rc) b[n] = save;     /* an error in the scan: only stderr was written */
    return rc;
}
