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
 *   <op> [operand]        one of the 32 author-usable ops; operand = decimal, -n, 0xhex, 'c', or a label/extern
 *   # or ; comment        (use # inside the live shell: ';' separates commands)
 * Up to 16384 instructions and 4096 labels per tool, source up to FCAP. Mnemonics are matched by a shift-add hash compare chain (no data tables -> no boot cost). */
#define tas_op ((unsigned char *)hi(TAS_OP_AT))
#define tas_imm ((int *)hi(TAS_IMM_AT))
#define tas_ref ((int *)hi(TAS_REF_AT))
#define tas_sym ((char (*)[16])hi(TAS_SYM_AT))
#define tas_val ((int *)hi(TAS_VAL_AT))
#define tas_hash ((int *)hi(TAS_HASH_AT))   /* open addressing: symbol index + 1, 0 = free */
#define tas_slot ((int *)hi(TAS_SLOT_AT))   /* the hash slot of each symbol, to free it at the next run */
static int tas_nsym;
static char tas_name[16];
static int tas_w;
static unsigned tas_h(const char *s, int n) { unsigned h = 0; int i; for (i = 0; i < n; i++) h = h + h + (unsigned char)s[i]; return h; }
static int tas_opc(unsigned h) {
    if (h == 6998u) return 1039; /* return */
    if (h == 1504u) return 784; /* call */
    if (h == 310u) return 524; /* br */
    if (h == 3172u) return 525; /* br_if */
    if (h == 1590u) return 26; /* drop */
    if (h == 6878u) return 27; /* select */
    if (h == 54122u) return 288; /* local.get */
    if (h == 54170u) return 289; /* local.set */
    if (h == 54159u) return 290; /* local.tee */
    if (h == 20642u) return 296; /* i32.load */
    if (h == 165665u) return 300; /* i32.load8_s */
    if (h == 165667u) return 301; /* i32.load8_u */
    if (h == 331185u) return 302; /* i32.load16_s */
    if (h == 331187u) return 303; /* i32.load16_u */
    if (h == 41621u) return 310; /* i32.store */
    if (h == 83298u) return 314; /* i32.store8 */
    if (h == 166636u) return 315; /* i32.store16 */
    if (h == 41338u) return 321; /* i32.const */
    if (h == 10272u) return 69; /* i32.eqz */
    if (h == 5075u) return 70; /* i32.eq */
    if (h == 5081u) return 71; /* i32.ne */
    if (h == 20673u) return 72; /* i32.lt_s */
    if (h == 20675u) return 73; /* i32.lt_u */
    if (h == 20633u) return 74; /* i32.gt_s */
    if (h == 20635u) return 75; /* i32.gt_u */
    if (h == 20613u) return 76; /* i32.le_s */
    if (h == 20615u) return 77; /* i32.le_u */
    if (h == 20573u) return 78; /* i32.ge_s */
    if (h == 20575u) return 79; /* i32.ge_u */
    if (h == 10208u) return 106; /* i32.add */
    if (h == 10312u) return 107; /* i32.sub */
    if (h == 7150u) return 255; /* output */
    return -1;
}
static int tas_symi(const char *s, int n) {
    int i, k;
    unsigned h = 0;
    if (n >= 16) return -1;
    for (k = 0; k < n; k++) { unsigned t = h + h; t = t + t; t = t + t; h = t + h + (unsigned char)s[k]; }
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
static int tas_isnum(const char *s) { if (*s == '-') return 1; if (*s == 39) return 1; if (*s >= '0') if (*s <= '9') return 1; return 0; }
static int tas_num(const char *s, int n) {
    int v = 0, i = 0, neg = 0;
    if (s[0] == 39) return (unsigned char)s[1];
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
static char tas_line[48];   /* one frame line: 2 + 1 + 8 hex digits, " R1:" + 15 name bytes, newline */
static int tas_hex(char *o, int m, int x) {
    unsigned h = (unsigned)x >> 4, l = x & 15;
    o[m] = h < 10 ? '0' + h : 'W' + h; o[m + 1] = l < 10 ? '0' + l : 'W' + l;
    return m + 2;
}
static int tas_dir(const char *s, int n, const char *k) {
    int i;
    for (i = 0; i < n; i++) if (s[i] != k[i]) return 0;
    return k[n] == 0;
}
static int tas_fail(int line, const char *msg) {
    puts_fd(2, "tas: line "); putn_fd(2, line); puts_fd(2, ": "); puts_fd(2, msg); putc_fd(2, '\n');
    return 1;
}
static int cmd_tas(void) {
    int n, p = 0, line = 0, ni = 0, k, fs = 0;
    char *b = iobuf;
    if (argc < 2) { err("tas", "usage: tas file.s", 0); return 1; }
    n = slurp(1);
    if (n < 0) return 1;
    for (k = 0; k < tas_nsym; k++) tas_hash[tas_slot[k]] = 0;
    tas_nsym = 0; tas_name[0] = 0;
    while (p < n) {
        int e = p, q, t1, l1, t2, l2, lt = -1, ll = 0;
        line++;
        while (e < n) { if (b[e] == '\n') break; e++; }
        q = p;
        while (q < e) { char c = b[q]; if (c == '#') break; if (c == ';') break; q++; }
        /* tokens */
        t1 = p; while (t1 < q) { if (b[t1] != ' ') if (b[t1] != '\t') break; t1++; }
        l1 = 0; while (t1 + l1 < q) { char c = b[t1 + l1]; if (c == ' ') break; if (c == '\t') break; l1++; }
        t2 = t1 + l1; while (t2 < q) { if (b[t2] != ' ') if (b[t2] != '\t') break; t2++; }
        l2 = 0; while (t2 + l2 < q) { char c = b[t2 + l2]; if (c == ' ') break; if (c == '\t') break; l2++; }
        p = e + 1;
        if (l1 == 0) continue;
        if (b[t1] == '.') {   /* .tool <name> | .func <label> */
            if (l2 == 0) return tas_fail(line, "syntax");
            if (l2 >= 16) return tas_fail(line, "syntax");
            if (tas_dir(b + t1, l1, ".tool")) {
                for (k = 0; k < l2; k++) tas_name[k] = b[t2 + k];
                tas_name[l2] = 0;
                continue;
            }
            if (!tas_dir(b + t1, l1, ".func")) return tas_fail(line, "bad op");
            fs = ni; lt = t2; ll = l2;
        } else if (b[t1 + l1 - 1] == ':') {
            if (l2) return tas_fail(line, "syntax");   /* one statement per line: "x: op" is rejected, not dropped */
            lt = t1; ll = l1 - 1;
        }
        if (lt >= 0) {
            int si = tas_symi(b + lt, ll);
            if (si < 0) return tas_fail(line, "overflow");
            if (tas_val[si] >= 0) return tas_fail(line, "duplicate label");
            tas_val[si] = ni;
            continue;
        }
        int oc = tas_opc(tas_h(b + t1, l1));
        if (oc < 0) return tas_fail(line, "bad op");
        if (ni >= TAS_MAXI) return tas_fail(line, "overflow");
        int cls = 0, o = oc;
        while (o >= 256) { o = o - 256; cls++; }
        tas_op[ni] = o; tas_imm[ni] = 0; tas_ref[ni] = -1;
        if (cls == 1) { if (l2) { if (!tas_isnum(b + t2)) return tas_fail(line, "bad arg"); tas_imm[ni] = tas_num(b + t2, l2); } }
        else if (cls == 2 || cls == 3) {
            if (l2 == 0) return tas_fail(line, "bad arg");
            int si = tas_symi(b + t2, l2);
            if (si < 0) return tas_fail(line, "overflow");
            tas_ref[ni] = si;
        } else if (cls == 4) tas_imm[ni] = fs - ni - 1;      /* return: ~(pc - start of its function) */
        else if (l2) return tas_fail(line, "bad arg");
        ni++;
    }
    if (tas_name[0] == 0) return tas_fail(line, "no .tool");
    if (ni == 0) return tas_fail(line, "empty");
    /* pass 2: labels -> relative offsets; unresolved call -> extern relocation */
    int nrel = 0, i, s1 = 0, s2 = 0;
    for (i = 0; i < ni; i++) {
        int si = tas_ref[i];
        if (si < 0) continue;
        if (tas_val[si] >= 0) { tas_imm[i] = tas_val[si] - i - 1; tas_ref[i] = -1; }
        else if (tas_op[i] == 0x10) nrel++;
        else return tas_fail(0, "undefined label");
    }
    unsigned char *wb = (unsigned char *)&tas_w;
    puts_fd(1, "TMKS1 "); puts_fd(1, tas_name); putc_fd(1, ' '); putn_fd(1, ni); putc_fd(1, ' '); putn_fd(1, nrel); putc_fd(1, '\n');
    for (i = 0; i < ni; i++) {
        int ob = tas_op[i], m = 0;
        tas_w = tas_imm[i];
        s1 = s1 + ob; s2 = s2 + s1;
        m = tas_hex(tas_line, m, ob); tas_line[m] = ' '; m++;
        for (k = 0; k < 4; k++) { int x = wb[k]; s1 = s1 + x; s2 = s2 + s1; m = tas_hex(tas_line, m, x); }
        if (tas_ref[i] >= 0) {
            const char *r = tas_sym[tas_ref[i]];
            tas_line[m] = ' '; tas_line[m + 1] = 'R'; tas_line[m + 2] = '1'; tas_line[m + 3] = ':'; m = m + 4;
            while (*r) { tas_line[m] = *r; m++; r++; }
        }
        tas_line[m] = '\n';
        write(1, tas_line, m + 1);
    }
    puts_fd(1, "END "); putn_fd(1, s1); putc_fd(1, ' '); putn_fd(1, s2); putc_fd(1, '\n');
    return 0;
}
