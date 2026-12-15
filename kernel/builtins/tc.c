/* tmk-builtin: tc */
/* tc <in.c> [-n name] -o <out.tas> | tc <in.c> <out.tas>: the Tiny C compiler that runs INSIDE the weights. Reads C from
 * ramfs, emits 'tas' assembly (stack code, recursive descent, no AST) into ramfs. Two passes over the source: pass 1
 * declares the globals, registers the functions and compiles the global initialisers; pass 2 compiles the bodies.
 * Subset (C semantics unless said):
 *   types     int, char (a char scalar is an int; char in memory is an unsigned byte), void (as a return type), char *, int *,
 *             char ** (no other pointer type, no struct, enum, typedef, sizeof, cast, function pointer); const is skipped wherever a
 *             type may start, static at file scope (static in a function is an error)
 *   items     int|char|void [*] name(params) { body }   functions: any order, recursion allowed, params and locals share the 62 slots
 *             of a function (a call needs no prototype; a prototype is accepted; a second body or global of a name is an error);
 *             a parameter may be written T name[], T name[N], char *argv[] (a pointer); the tool is the function named like the tool (-n), else
 *             main, else the last one; it may take (int argc, char **argv); its return value is the exit code (the end gives 0, a negative one 1)
 *             int g; int g = e; char *s = "..."; globals (the initialiser runs at tool start, in file order)
 *   arrays    char b[N]; int a[N]; char *p[N]; N a decimal number, at file or function scope, optional = {e, e, ...}.
 *             Storage is static (tool RAM, 128 KiB for all arrays, strings and globals, zero at every tool start; the first tool of a kernel's memory finds it zero from boot, tmk_ram stores nothing), so a
 *             local array is shared by recursive calls. A local variable is a wasm local: at most 62 per function.
 *   statements  { } with block scope, declarations (several declarators), e; if/else, while, for, break, continue, return [e];
 *   expressions  decimal numbers, 'c' chars, "strings" (values: char *, filled once at tool start), names, a[i], *p, &a[i],
 *             calls, ++ -- (both forms) on locals, globals, elements and pointers, unary - ! , * / % + - < <= > >= == !=
 *             && || (short circuit, 0 or 1), ?:, = += -= *= /= %= (also as an expression). Pointer + int and pointer - int
 *             scale by the element size; char * minus char * is an int. No bit operators, shifts or comma operator.
 *   runtime   putc putchar puti puts("lit") print("lit") getchar open read getc close strlen strcmp atoi, and for files fopen(path, mode)
 *             (mode 0 read, 1 truncate and create, 2 append and create; -1 for a folder or when it cannot) write(fd, buf, n) unlink(path)
 *             mkdir(path) rename(old, new) opendir(path) readdir(fd, buf, n) (0 at the end, 1 a file, 2 a folder; the name in buf), and
 *             hash(s, n): the n bytes at s as a number 0 to 255, for a table of 256 buckets
 *             (a function of the same name in the file wins); puts adds \n. puts/print of a literal print it a word at a time; of a char *
 *             variable use puts(s). / % and puti call the kernel exports tmk_div tmk_mod tmk_puti (C semantics, truncating
 *             division, x/0 = 0, x%0 = x). Tool memory is written only by tool.store8 / tool.store (tool RAM only): a wild store
 *             changes nothing outside it, a word across the end of tool RAM writes the bytes inside. All output goes through tmk_putc (control bytes are dropped).
 *   limits    source up to 128 KiB, 999 functions and globals, 3000 labels (labels and functions stay within tas's 4096 symbols),
 *             600 string literals, 62 local slots per function, nesting 400 (each level of block, bracket or prefix operator is a
 *             few calls, not C stack: no tc function has a stack frame), output under 128 KiB ("program too big"). A
 *             static assert below keeps the tables within TC_TAB_SZ.
 * Errors: "tc: line N: <reason>" on stderr, exit 1, and the output file is not written.
 * Output: tas text, one function per .func F<n>; the init code (F0: zero the used RAM, fill string literals) runs first.
 * Line numbers are counted only for a message, from the position of the fault (tc_ts, or tc_eat when the lexer has read on).
 * Cost notes: every byte of a kernel string costs ~3 baked instructions, every hard op a lowered loop, every executed
 * instruction ~5 tokens. So: mnemonics are copied as 4 words, labels and function numbers are counted as text and never
 * converted, characters are classified through a table, names are looked up through a bucket hash, and the generated
 * code is kept short (lvalues are loaded late, the last compare is inverted for a jump, a discarded value is not stored). */
#define TC_NSTR 600
#define TC_NG 1024                       /* global symbols: keywords, builtins, functions, globals; the locals follow */
#define TC_NL 64
#define TC_NS (TC_NG + TC_NL)
#define TC_LAB 3000                      /* labels; with the functions they stay within tas's TAS_NSYM symbols */
#define TC_HB 4096                       /* hash buckets: 16 name lengths x 256 */
#define TC_DEP 400                       /* nesting of statements and expressions: every level is a few calls, never C stack (see the header) */
#define TC_OB FCAP
/* The tables, one after the other from TC_TAB_AT. Per symbol: name, value (address, function or local number, id), next symbol
 * in its bucket + 1, name length, kind, type, arity (bytes: no shifts). Kinds: 1 global variable, 2 array (the value is its
 * address), 3 function, 4 builtin, 5 local, 6 keyword, 8 function declared without a body. Types: 0 int, 1 char *, 2 int *, 3 char ** */
enum {
    O_SN = 0, O_SV = O_SN + 4 * TC_NS, O_NX = O_SV + 4 * TC_NS, O_SL = O_NX + 4 * TC_NS, O_SK = O_SL + TC_NS, O_SY = O_SK + TC_NS,
    O_SA = O_SY + TC_NS, O_CLS = O_SA + TC_NS, O_STB = O_CLS + 256, O_STQ = O_STB + 256, O_SH = O_STQ + 256,
    O_HG = O_SH + 4 * TC_NL, O_HI = O_HG + 4 * TC_HB, O_ST = O_HI + 4 * TC_HB, O_END = O_ST + 12 * TC_NSTR
};
_Static_assert(O_END <= TC_TAB_SZ, "the tc tables do not fit TC_TAB_SZ");
_Static_assert(TC_LAB + TC_NG <= TAS_NSYM, "labels and functions exceed the tas symbol table");
_Static_assert(TC_OB + 16 <= FCAP + 16 && TC_TAB_AT >= TC_OB_AT + TC_OB + 16, "the tc output buffer overlaps the tables");
#define TC_AT(o, T) ((T *)hi(TC_TAB_AT + (o)))
#define tc_sn TC_AT(O_SN, char *)
#define tc_sv TC_AT(O_SV, int)
#define tc_nx TC_AT(O_NX, int)
#define tc_sl TC_AT(O_SL, unsigned char)
#define tc_sk TC_AT(O_SK, unsigned char)
#define tc_sy TC_AT(O_SY, unsigned char)
#define tc_sa TC_AT(O_SA, unsigned char)
#define tc_cls TC_AT(O_CLS, unsigned char)       /* 1 a one-character token, 2 white space, 4 letter, 5 digit */
#define tc_stb TC_AT(O_STB, unsigned char)       /* 1 stops tc_skip over a function body */
#define tc_stq TC_AT(O_STQ, unsigned char)       /* 1 stops tc_skip over an expression */
#define tc_sh TC_AT(O_SH, int)                   /* hash of each local's name */
#define tc_hg TC_AT(O_HG, int)                   /* bucket heads: generation, symbol + 1 */
#define tc_hi TC_AT(O_HI, int)
#define tc_st TC_AT(O_ST, int)                   /* string slots: address, source start, length */
#define tc_ob hi(TC_OB_AT)
static int tc_hv, tc_gen, tc_on, tc_p, tc_n, tc_bad, tc_ng, tc_nl, tc_sb, tc_nv, tc_dep, tc_tk, tc_val, tc_ts, tc_tl;
static int tc_eat, tc_fi, tc_fts, tc_lab, tc_nlab, tc_ram, tc_nstr, tc_nf, tc_pass, tc_ty, tc_lv, tc_la, tc_ls, tc_lt, tc_cv, tc_pq, tc_ak, tc_ap, tc_aa, tc_brk, tc_cnt, tc_sor, tc_lastf, tc_w;
/* tc_eat: where the fault is, when the lexer has already read past it (-1: at the current token) */
static void tc_fail(const char *m, int c) {
    int i, l = 1;
    if (!tc_bad) {
        for (i = 0; i < (tc_eat >= 0 ? tc_eat : tc_ts); i++) if (iobuf[i] == '\n') l++;
        puts_fd(2, "tc: line "); putn_fd(2, l); puts_fd(2, ": "); puts_fd(2, m);
        if (c) { putc_fd(2, c); putc_fd(2, 39); }
        putc_fd(2, '\n');
    }
    tc_bad = 1; tc_tk = 0;
}
static void tc_failat(int at, const char *m, int c) { tc_eat = at; tc_fail(m, c); tc_eat = -1; }
/* ---- output. A line is a mnemonic literal of at most 16 bytes (copied as 4 words: the copy may read and write past it),
 * an operand, a newline. tc_ls is where the last line starts, tc_lt what it is: 1 constant, 2 compare, 3 eqz, 4 local.tee,
 * 5 post-increment (the old value, then local.addi), 6 return, 9 the add or sub of a constant to an int local (see tc_addk), 0 anything else */
static void tc_m(const char *s, int n) {
    char *o = tc_ob + tc_on;
    tc_ls = tc_on; tc_lt = 0;
    if (tc_on > TC_OB - 80) { tc_fail("program too big", 0); tc_on = 0; return; }
    *(int *)o = *(const int *)s; *(int *)(o + 4) = *(const int *)(s + 4);
    if (n > 8) { *(int *)(o + 8) = *(const int *)(s + 8); *(int *)(o + 12) = *(const int *)(s + 12); }
    tc_on = tc_on + n;
}
#define TI(s) ({ _Static_assert(sizeof(s) <= 17, "mnemonic over 16 bytes"); tc_m(s, sizeof(s) - 1); })
/* '0' + d: clang knows d < 10 there and writes d | 48, and the lowering expands the or (300 tokens); the empty asm hides the range */
static inline __attribute__((always_inline)) char digit(int d) { __asm__("" : "+r"(d)); return '0' + d; }
/* a number: below 100 by four steps, below 10000 by decimal digits, else hex (a shift by 4 is a division loop);
 * the empty asm keeps clang from turning the loops into divisions or an add into an or, which the lowering gets wrong */
static void tc_num(int v) {
    char *o = tc_ob + tc_on;
    int k = 0, d, p = 1000, s = 0;
    if (v >= 0 && v < 10) { o[0] = digit(v); tc_on++; return; }
    if (v >= 0 && v < 100) {
        d = 0;
        if (v >= 80) { v = v - 80; d = 8; }
        __asm__("" : "+r"(v), "+r"(d));
        if (v >= 40) { v = v - 40; d = d + 4; }
        __asm__("" : "+r"(v), "+r"(d));
        if (v >= 20) { v = v - 20; d = d + 2; }
        __asm__("" : "+r"(v), "+r"(d));
        if (v >= 10) { v = v - 10; d = d + 1; }
        o[0] = digit(d); o[1] = digit(v); tc_on = tc_on + 2; return;
    }
    if (v < 0 && v > -10000) { o[0] = '-'; k = 1; v = 0 - v; }
    if (v >= 0 && v < 10000) {
        while (p) {
            d = 0;
            while (v >= p) { v = v - p; d++; __asm__("" : "+r"(v)); }
            s = s + d;
            if (p == 1) s = s + 1;
            if (s) { o[k] = digit(d); k++; }
            p = p == 1000 ? 100 : p == 100 ? 10 : p == 10 ? 1 : 0;
        }
    } else {
        unsigned char *wb = (unsigned char *)&tc_w;
        int i = 3, h;
        tc_w = v; o[0] = '0'; o[1] = 'x'; k = 2;
        while (i >= 0) {
            d = wb[i]; h = 0;
            if (d >= 128) { d = d - 128; h = 8; }
            __asm__("" : "+r"(h));
            if (d >= 64) { d = d - 64; h = h + 4; }
            __asm__("" : "+r"(h));
            if (d >= 32) { d = d - 32; h = h + 2; }
            __asm__("" : "+r"(h));
            if (d >= 16) { d = d - 16; h = h + 1; }
            s = s + h;
            if (s) { o[k] = h < 10 ? digit(h) : 'W' + h; k++; }
            s = s + d;
            if (!i) s = s + 1;
            if (s) { o[k] = d < 10 ? digit(d) : 'W' + d; k++; }
            i--;
        }
    }
    tc_on = tc_on + k;
}
static void tc_eol(void) { tc_ob[tc_on] = '\n'; tc_on++; }
static void tc_iv(const char *s, int n, int v) { tc_m(s, n); tc_num(v); tc_eol(); }
#define TV(s, v) ({ _Static_assert(sizeof(s) <= 17, "mnemonic over 16 bytes"); tc_iv(s, sizeof(s) - 1, v); })
/* An id (a label or function number) is its decimal text in the bytes of a word, the first digit lowest: 12 is 0x3231.
 * tc_inc counts in that form and tc_id writes it, so no number is ever converted. 0 is no id yet; the first is 1. */
static int tc_inc(int w) {
    unsigned char *b = (unsigned char *)&tc_w;
    int k = 0;
    tc_w = w;
    if (!w) { b[0] = '1'; return tc_w; }
    while (k < 3 && b[k + 1]) k++;
    while (k >= 0 && b[k] == '9') { b[k] = '0'; k--; }
    if (k >= 0) b[k]++; else { tc_w = tc_w * 256; b[0] = '1'; }
    return tc_w;
}
static void tc_id(int w) {
    int n = 1;
    *(int *)(tc_ob + tc_on) = w;
    if (w >= 256) n++;
    if (w >= 65536) n++;
    if (w >= 16777216) n++;
    tc_on = tc_on + n;
}
static void tc_idl(const char *s, int n, int id) { tc_m(s, n); tc_id(id); tc_eol(); }
#define TD(s, id) ({ _Static_assert(sizeof(s) <= 17, "mnemonic over 16 bytes"); tc_idl(s, sizeof(s) - 1, id); })
static void tc_const(int v) { TV("i32.const ", v); tc_lt = 1; tc_cv = v; }
static void tc_lb(int l) { tc_m("L", 1); tc_id(l); tc_ob[tc_on] = ':'; tc_ob[tc_on + 1] = '\n'; tc_on = tc_on + 2; }
static int tc_new(void) { if (tc_nlab >= TC_LAB) tc_fail("too complex", 0); tc_nlab++; tc_lab = tc_inc(tc_lab); return tc_lab; }
__attribute__((noinline)) static int tc_same(const char *a, const char *b, int n) { while (n) { if (*a != *b) return 0; a++; b++; n--; } return 1; }
/* ---- symbols: one hash table of buckets for all names; a bucket is a list, the newest first, so a local hides a global
 * and leaving a scope just pops its locals. The hash is the name's bytes folded into 8 bits, plus its length (at most 15) x 256 */
#define HM(h, c) h = h + h + (c)
static int tc_hx(int h, int n) {         /* h is folded to 8 bits; the empty asm stops clang turning the add into an or (the lowering gets it wrong) */
    n = (n < 15 ? n : 15) * 256;
    h = (unsigned char)h;
    __asm__("" : "+r"(h), "+r"(n));
    return h + n;
}
static int tc_hash(const char *s, int n) { int h = 0, k = n; while (k) { HM(h, (unsigned char)*s); s++; k--; } return tc_hx(h, n); }
/* the symbol named s (n bytes, hash h), the innermost first; -1 if there is none */
static int tc_find(const char *s, int n, int h) {
    int i;
    if (tc_hg[h] != tc_gen) return -1;
    for (i = tc_hi[h] - 1; i >= 0; i = tc_nx[i] - 1) if (tc_sl[i] == n && tc_same(tc_sn[i], s, n)) return i;
    return -1;
}
static void tc_ins(int i, int h) { tc_fts = -1; tc_nx[i] = tc_hg[h] == tc_gen ? tc_hi[h] : 0; tc_hg[h] = tc_gen; tc_hi[h] = i + 1; }
static int tc_set(int i, int n, int kind, int ty, int val, int ar) { if (n > 255) tc_fail("bad name", 0); tc_sl[i] = n; tc_sk[i] = kind; tc_sy[i] = ty; tc_sa[i] = ar; tc_sv[i] = val; return i; }
static int tc_addg(const char *s, int n, int kind, int ty, int val, int ar) {      /* a global; an old one of that name is replaced */
    int h = tc_hash(s, n), i = tc_find(s, n, h);
    if (i >= 0) { tc_sn[i] = (char *)s; return tc_set(i, n, kind, ty, val, ar); }
    if (tc_ng >= TC_NG) { tc_fail("too complex", 0); return 0; }
    i = tc_ng; tc_ng++;
    tc_sn[i] = (char *)s; tc_ins(i, h);
    return tc_set(i, n, kind, ty, val, ar);
}
static void tc_reg(const char *l, int kind) {      /* "<arity digit><name> " items: distinct names of a fresh table, so no find; the hash is taken while the name is measured */
    int id = 1;
    while (*l) {
        int ar = *l - '0', n = 0, h = 0, i = tc_ng;
        l++;
        while (l[n] != ' ') { HM(h, (unsigned char)l[n]); n++; }
        tc_ng++; tc_sn[i] = (char *)l; tc_ins(i, tc_hx(h, n)); tc_set(i, n, kind, 0, id, ar);
        id++; l = l + n + 1;
    }
}
static void tc_local(int ts, int tl, int hv, int kind, int ty, int val) {
    int i = tc_find((char *)iobuf + ts, tl, hv), k;
    if (i >= 0 && tc_sk[i] == 6) { tc_failat(ts, "bad name", 0); return; }
    if (i >= TC_NG + tc_sb) { tc_failat(ts, "duplicate variable", 0); return; }
    if (tc_nl >= 62 || (kind == 5 && tc_nv >= 64)) { tc_failat(ts, "too many locals", 0); return; }
    k = TC_NG + tc_nl; tc_sn[k] = (char *)iobuf + ts; tc_sh[tc_nl] = hv; tc_set(k, tl, kind, ty, val, 0); tc_ins(k, hv); tc_nl++;
}
static void tc_pop(int to) { tc_fts = -1; while (tc_nl > to) { tc_nl--; tc_hi[tc_sh[tc_nl]] = tc_nx[TC_NG + tc_nl]; } }
/* ---- lexer */
static int tc_esc(void) {
    int c = (unsigned char)iobuf[tc_p]; tc_p++;
    if (c != '\\') return c;
    c = iobuf[tc_p];
    if (c) tc_p++;
    if (c == 'n') return 10;
    if (c == 't') return 9;
    if (c == '0') return 0;
    if (c == 'r') return 13;
    if (tc_cls[(unsigned char)c] >= 4) tc_failat(tc_p, "bad literal", 0);     /* \x41, \a: not this subset, and never a silent letter */
    return c;
}
/* tokens: 1 number (tc_val), 2 name (tc_ts, tc_tl, tc_hv), 3 string, 128 + 8 * level + i binary operators (level 0: * / %,
 * 1: + -, 2: < > <= >=, 3: == !=, 4: &&, 5: ||), 176 ++, 177 --, 192.. compound assignment (operator + 64), else the character.
 * A line number is counted only for a message (tc_fail), from tc_ts. */
static void tc_next(void) {
    int c, d, k, j, p = tc_p;
    unsigned char *s = (unsigned char *)iobuf;
    tc_tk = 0;
    if (tc_bad) return;
    for (;;) {
        while (s[p] == ' ') p++;
        c = s[p];
        if (tc_cls[c] == 2) { p++; continue; }
        if (c != '/') break;
        d = s[p + 1];
        if (d == '/') { p = p + 2; while (s[p] && s[p] != '\n') p++; continue; }
        if (d != '*') break;
        p = p + 2;
        while (s[p] && !(s[p] == '*' && s[p + 1] == '/')) p++;
        if (!s[p]) { tc_ts = p; tc_p = p; tc_fail("unclosed", 0); return; }
        p = p + 2;
    }
    tc_ts = p;
    k = tc_cls[c];
    if (k >= 4) {
        d = 0;
        while (k >= 4) { HM(d, c); p++; c = s[p]; k = tc_cls[c]; }
        tc_p = p; tc_tl = p - tc_ts; tc_hv = tc_hx(d, tc_tl); tc_tk = 2;
        if (tc_cls[s[tc_ts]] != 5) return;
        tc_val = 0; tc_tk = 1;          /* a decimal literal: digits only, then no identifier character */
        for (j = tc_ts; j < p; j++) {
            c = s[j] - '0';
            if (c < 0 || c > 9) { tc_fail("bad literal", 0); return; }
            if (tc_val > 214748364 || (tc_val == 214748364 && c > 7)) { tc_fail("overflow", 0); return; }
            k = tc_val + tc_val; d = k + k; d = d + d; tc_val = d + k + c;      /* 10 v + c without a multiplication */
        }
        return;
    }
    if (k == 1) { tc_tk = c; tc_p = p + 1; return; }
    if (!c) { tc_p = p; return; }
    d = s[p + 1];
    p++; tc_p = p;
    if (c == 39) {
        if (d == 39 || d == '\n' || !d) { tc_fail("bad literal", 0); return; }
        tc_val = tc_esc();
        if (iobuf[tc_p] != 39) { tc_fail("bad literal", 0); return; }
        tc_p++; tc_tk = 1; return;
    }
    if (c == '"') {
        tc_ts = p;
        while (1) { c = s[p]; if (c == '"' || c == '\n' || !c) break; if (c == '\\' && s[p + 1]) p++; p++; }
        if (c != '"') { tc_p = p; tc_fail("unclosed", 0); return; }
        tc_tl = p - tc_ts; tc_p = p + 1; tc_tk = 3; return;
    }
    tc_tk = c;
    if (c == '*') tc_tk = 128; else if (c == '/') tc_tk = 129; else if (c == '%') tc_tk = 130;
    else if (c == '+') tc_tk = 136; else if (c == '-') tc_tk = 137;
    else if (c == '<') tc_tk = 144; else if (c == '>') tc_tk = 145;
    else if ((c == '&' || c == '|') && d == c) { tc_tk = c == '&' ? 160 : 168; tc_p++; return; }
    if (d == '=') {
        if (tc_tk == 144 || tc_tk == 145) tc_tk = tc_tk + 2;
        else if (c == '=') tc_tk = 152;
        else if (c == '!') tc_tk = 153;
        else if (tc_tk >= 128 && tc_tk < 144) tc_tk = tc_tk + 64;
        else return;
        tc_p++;
    } else if (d == c && (c == '+' || c == '-')) { tc_tk = 176 + (c == '-'); tc_p++; }
}
static int tc_at(void) { return tc_tk == 3 ? tc_ts - 1 : tc_ts; }      /* where the current token starts, the quote included */
static void tc_want(int c) { if (tc_tk == c) tc_next(); else tc_fail("expected '", c); }
/* the end of what starts at p: the first ) ] } at depth 0 (or ; when semi); stop is the table of the bytes worth a look;
 * sets tc_sor when || or ? is met */
static int tc_skip(int p, const unsigned char *stop, int semi) {
    int c, d = 0;
    unsigned char *s = (unsigned char *)iobuf;
    tc_sor = 0;
    for (;;) {
        while (!stop[s[p]] && !stop[s[p + 1]] && !stop[s[p + 2]] && !stop[s[p + 3]]) p = p + 4;
        while (!stop[s[p]]) p++;
        c = s[p];
        if (!c) return p;
        if (c == '"' || c == 39) {
            p++;
            while (s[p] != c && s[p] != '\n' && s[p]) { if (s[p] == '\\' && s[p + 1]) p++; p++; }
            if (s[p] != c) { tc_ts = p; tc_fail("unclosed", 0); return p; }
        } else if (c == '/') {
            if (s[p + 1] == '/') { while (s[p + 1] && s[p + 1] != '\n') p++; }
            else if (s[p + 1] == '*') { p = p + 2; while (s[p] && !(s[p] == '*' && s[p + 1] == '/')) p++; p++; if (!s[p]) return p; }
        } else if (c == '(' || c == '[' || c == '{') d++;
        else if (c == ';') { if (semi && !d) return p; }
        else if (c == '|') { if (s[p + 1] == '|') tc_sor = 1; }
        else if (c == '?') tc_sor = 1;
        else { if (!d) return p; d--; }
        p++;
    }
}
/* ---- expressions. The value of the last primary stays "lazy": tc_lv 0 on the stack, 1 local tc_la, 2 byte address and
 * 3 word address on the stack, 4 void call (nothing on the stack), 5 a tool.store just written (the stored value is wanted: tc_rv
 * writes it again between local.tee 1 and local.get 1), 6 local tc_la that a local.addi has just changed (an rvalue only), 7 a
 * post-increment of memory (the old value is in local 1). tc_ty: 0 int, 1 char *, 2 int *, 3 char ** */
static void tc_rv(void) {
    int lv = tc_lv, w;
    if (!lv) return;
    tc_lv = 0;
    if (lv == 1 || lv == 6) TV("local.get ", tc_la);
    else if (lv == 2) TI("i32.load8_u\n");
    else if (lv == 3) TI("i32.load\n");
    else if (lv == 4) tc_const(0);
    else if (lv == 7) TI("local.get 1\n");
    else if (lv == 5) {
        w = tc_ob[tc_ls + 10];                  /* "tool.store8 0" or "tool.store 0" */
        tc_on = tc_ls; TI("local.tee 1\n"); tc_m(w == '8' ? "tool.store8 0\n" : "tool.store 0\n", w == '8' ? 14 : 13); TI("local.get 1\n");
    }
}
/* a store of the value on the stack to the address under it (the word or the byte of a char lvalue): nothing is left */
static void tc_store(int lv) {
    tc_m(lv == 2 ? "tool.store8 0\n" : "tool.store 0\n", lv == 2 ? 14 : 13);
    tc_lv = 5;
}
static void tc_addi(int la, int k) { TI("local.addi "); tc_num(la); tc_ob[tc_on] = ','; tc_on++; tc_num(k); tc_eol(); }
/* the line that starts at q is not wanted */
static void tc_cut(int q) {
    int n = 1, i;
    while (tc_ob[q + n - 1] != '\n') n++;
    for (i = q; i + n < tc_on; i++) tc_ob[i] = tc_ob[i + n];
    tc_on = tc_on - n;
}
/* o is + or -, the left operand an int local (lq, its line ended at le) and the right one the constant on the last line: then tc_ak is
 * the number to add, and local.addi can do the whole job when the result is stored back to that local */
static int tc_addk(int o, int lt, int lq, int le) {
    int k = tc_cv;
    if (lq < 0 || lt || tc_lt != 1 || tc_ty || tc_ls != le || o < 136 || o > 137) return 0;
    if (k < -8388607 || k > 8388607) return 0;
    tc_ak = o == 136 ? k : 0 - k;
    return 1;
}
/* the text from q is local.get, constant, add or sub, or a compound assignment of a constant: it becomes one local.addi */
static void tc_inplace(int q, int la, int ty) { tc_on = q; tc_addi(la, tc_ak); tc_lv = 6; tc_la = la; tc_ty = ty; }
/* jump to l when the value is false: the last compare is inverted, a last eqz is removed */
static void tc_jf(int l) {
    unsigned char *o = (unsigned char *)tc_ob + tc_ls + 4;
    int a = o[0], b = o[1];
    if (tc_lt == 2) {
        if (a == 'l' && b == 't') { o[0] = 'g'; o[1] = 'e'; }
        else if (a == 'g' && b == 'e') { o[0] = 'l'; o[1] = 't'; }
        else if (a == 'g' && b == 't') { o[0] = 'l'; o[1] = 'e'; }
        else if (a == 'l' && b == 'e') { o[0] = 'g'; o[1] = 't'; }
        else if (a == 'e') { o[0] = 'n'; o[1] = 'e'; }
        else { o[0] = 'e'; o[1] = 'q'; }
    } else if (tc_lt == 3) tc_on = tc_ls;
    else TI("i32.eqz\n");
    TD("br_if L", l);
}
static void tc_bool(void) { if (tc_lt != 2 && tc_lt != 3) { TI("i32.eqz\n"); TI("i32.eqz\n"); } }
static void tc_dive(void) { tc_dep++; if (tc_dep > TC_DEP) tc_fail("too complex", 0); }
static void tc_expr(void);
static void tc_words(int ts, int tl, int nl, const char *fn, int n) {      /* the literal, 4 bytes per word: i32.const w; call fn */
    int save = tc_p, end = ts + tl, k = 0;
    unsigned char *wb = (unsigned char *)&tc_w;
    tc_p = ts; tc_w = 0;
    while ((tc_p < end || nl) && !tc_bad) {
        if (tc_p < end) wb[k] = tc_esc(); else { wb[k] = 10; nl = 0; }
        k++;
        if (k == 4) { tc_const(tc_w); tc_m(fn, n); tc_w = 0; k = 0; }
    }
    if (k) { tc_const(tc_w); tc_m(fn, n); }
    tc_p = save;
}
static int tc_alloc(int bytes) {          /* static tool RAM, word aligned */
    int a = tc_ram;
    if (bytes > TMK_RAMSZ) bytes = TMK_RAMSZ;
    tc_ram = a + ((bytes + 3) & 262140);
    if (tc_ram > TMK_RAM + TMK_RAMSZ) { tc_fail("too big", 0); tc_ram = a; }
    return a;
}
/* keyword id of the current token, else 0: 1 int 2 char 3 void 4 if 5 else 6 while 7 for 8 return 9 break 10 continue 11 const
 * 12 static. const is skipped everywhere, static at file scope (glob) */
static int tc_kw(int glob) {
    int i, k;
    for (;;) {
        k = 0;
        if (tc_tk == 2) { i = tc_find(iobuf + tc_ts, tc_tl, tc_hv); tc_fi = i; tc_fts = tc_ts; if (i >= 0 && tc_sk[i] == 6) k = tc_sv[i]; }
        if (k != 11 && !(k == 12 && glob)) return k;
        tc_next();
    }
}
static int tc_stars(void) {               /* the * of a declarator (a const after one is skipped) */
    int n = 0;
    while (tc_tk == 128) { n++; tc_next(); tc_kw(0); }
    return n;
}
/* arguments of a call, each an rvalue; returns their number */
static int tc_args(void) {
    int n = 0;
    tc_want('(');
    while (tc_tk != ')' && tc_tk && !tc_bad) { tc_expr(); tc_rv(); n++; if (tc_tk == ',') tc_next(); else break; }
    tc_want(')');
    return n;
}
/* builtin ids: 1 putc 2 putchar 3 puti (void) 4 puts 5 print 6 getchar 7 open 8 read 9 getc 10 close 11 strlen 12 strcmp 13 atoi
 * 14 fopen 15 write 16 unlink 17 mkdir 18 rename 19 opendir 20 readdir 21 hash */
static void tc_call(int i, int at) {
    int kind = tc_sk[i], id = tc_sv[i], n, l = tc_sl[i];
    char *o;
    tc_ty = 0;
    if (tc_tk != '(') { tc_failat(at, "expected '", '('); return; }
    if (kind == 8) { tc_failat(at, "undefined function", 0); return; }
    if (kind == 4 && (id == 4 || id == 5)) {
        tc_next();
        if (tc_tk == 3) { tc_words(tc_ts, tc_tl, id == 4, "call tmk_p4\n", 12); tc_next(); }
        else { tc_expr(); tc_rv(); TI("call tmk_puts\n"); if (id == 4) { tc_const(10); TI("call tmk_putc\n"); } }
        tc_want(')'); tc_lv = 4;
        return;
    }
    n = tc_args();
    if (n != tc_sa[i]) { tc_failat(at, "bad call", 0); return; }
    if (kind == 3) { TD("call F", tc_sv[i]); tc_ty = tc_sy[i]; tc_lv = 0; return; }
    tc_lv = id <= 3 ? 4 : 0;
    if (id == 6) { tc_const(0); TI("call tmk_getc\n"); }
    else if (id == 2) TI("call tmk_putc\n");
    else {                                  /* call tmk_<name>: a builtin's name is at most 8 bytes (opendir and readdir are 7), copied as 2 words */
        tc_m("call tmk_", 9);
        o = tc_ob + tc_on;
        *(int *)o = *(int *)tc_sn[i]; *(int *)(o + 4) = *(int *)(tc_sn[i] + 4);
        o[l] = '\n'; tc_on = tc_on + l + 1;
    }
}
/* the left value (type lt) is on the stack: for p - n the n is negated, so the scaled add can follow */
static void tc_pre(int o, int lt) { if (o == 137 && lt >= 2) tc_const(0); }
/* the right value is on the stack too: emit o */
static void tc_arith(int o, int lt) {
    int rt = tc_ty, k;
    tc_ty = 0;
    if (o < 131) { if (o == 128) TI("call tmk_mul\n"); else if (o == 129) TI("call tmk_div\n"); else TI("call tmk_mod\n"); }
    else if (o == 136) {
        if (lt == 0 && rt >= 2) { tc_fail("bad type", 0); return; }
        if (lt >= 2) {
            if (tc_lt == 1) { k = tc_cv; k = k + k; k = k + k; tc_on = tc_ls; if (k) { tc_const(k); TI("i32.add\n"); } }
            else TI("call tmk_ix\n");
        } else TI("i32.add\n");
        tc_ty = lt ? lt : rt;
    } else if (o == 137) {
        if (lt >= 2) { if (rt) { tc_fail("bad type", 0); return; } TI("i32.sub\n"); TI("call tmk_ix\n"); tc_ty = lt; }
        else { TI("i32.sub\n"); tc_ty = lt && !rt ? lt : 0; }
    } else {
        if (o == 144) TI("i32.lt_s\n"); else if (o == 145) TI("i32.gt_s\n"); else if (o == 146) TI("i32.le_s\n"); else if (o == 147) TI("i32.ge_s\n");
        else if (o == 152) TI("i32.eq\n"); else TI("i32.ne\n");
        tc_lt = 2;
    }
}
static void tc_incdec(int d, int post) {
    int lv = tc_lv, la = tc_la, ty = tc_ty, st = ty >= 2 ? 4 : 1, q = tc_on;
    if (lv < 1 || lv > 3) { tc_fail("not assignable", 0); return; }
    if (d < 0) st = 0 - st;
    if (lv == 1) {
        if (post) TV("local.get ", la);
        tc_addi(la, st);
        if (post) { tc_lt = 5; tc_pq = q; tc_lv = 0; } else tc_lv = 6;
        return;
    }
    TI("local.tee 0\n"); TI("local.get 0\n"); if (lv == 2) TI("i32.load8_u\n"); else TI("i32.load\n");
    if (post) { tc_pq = tc_on; TI("local.tee 1\n"); }
    tc_const(st); TI("i32.add\n");
    tc_store(lv);
    if (post) tc_lv = 7;
}
static void tc_prim(void) {
    int ts, tl, i, k, a, hv;
    tc_lv = 0; tc_ty = 0;
    if (tc_tk == 1) { tc_const(tc_val); tc_next(); }
    else if (tc_tk == 2) {
        ts = tc_ts; tl = tc_tl; hv = tc_hv; tc_next();
        i = tc_fts == ts ? tc_fi : tc_find(iobuf + ts, tl, hv);      /* tc_kw may have looked it up */
        if (i < 0) { tc_failat(ts, "undefined variable", 0); return; }
        k = tc_sk[i];
        if (k == 3 || k == 4 || k == 8) tc_call(i, ts);
        else if (k == 5) { tc_lv = 1; tc_la = tc_sv[i]; tc_ty = tc_sy[i]; }
        else if (k == 1 || k == 2) { tc_const(tc_sv[i]); tc_ty = tc_sy[i]; if (k == 1) tc_lv = 3; }
        else tc_failat(ts, "syntax", 0);
    } else if (tc_tk == '(') { tc_next(); tc_expr(); tc_want(')'); }
    else if (tc_tk == 3) {
        if (tc_nstr >= TC_NSTR) { tc_fail("too complex", 0); return; }
        a = tc_alloc(tc_tl + 1);
        tc_st[3 * tc_nstr] = a; tc_st[3 * tc_nstr + 1] = tc_ts; tc_st[3 * tc_nstr + 2] = tc_tl; tc_nstr++;
        tc_const(a); tc_ty = 1; tc_next();
    } else tc_fail("syntax", 0);
}
static void tc_post(void) {
    int ty, bc, bv, bl, be, k;
    tc_prim();
    while (tc_tk == '[' || tc_tk == 176 || tc_tk == 177) {
        if (tc_tk != '[') { tc_incdec(tc_tk == 176 ? 1 : -1, 1); tc_next(); continue; }
        tc_rv(); ty = tc_ty;
        if (!ty) { tc_fail("bad type", 0); return; }
        bc = tc_lt == 1; bv = tc_cv; bl = tc_ls; be = tc_on;
        tc_next(); tc_expr(); tc_rv(); tc_want(']');
        if (tc_lt == 1) {         /* a constant index is folded into the base */
            k = tc_cv; if (ty >= 2) { k = k + k; k = k + k; }
            tc_on = tc_ls;
            if (bc && tc_on == be) { tc_on = bl; tc_const(bv + k); }
            else if (k) { tc_const(k); TI("i32.add\n"); }
        } else if (ty >= 2) TI("call tmk_ix\n"); else TI("i32.add\n");
        tc_lv = ty == 1 ? 2 : 3; tc_ty = ty == 3 ? 1 : 0;
    }
}
static void tc_unary(void) {
    int t = tc_tk, ty;
    if (t < 4) { tc_post(); return; }
    tc_dive();
    if (t == 137) {
        tc_next();
        if (tc_tk == 1) { tc_const(0 - tc_val); tc_next(); }
        else { tc_const(0); tc_unary(); tc_rv(); TI("i32.sub\n"); }
        tc_ty = 0; tc_lv = 0;
    } else if (t == '!') { tc_next(); tc_unary(); tc_rv(); TI("i32.eqz\n"); tc_lt = 3; tc_ty = 0; }
    else if (t == 128) {
        tc_next(); tc_unary(); tc_rv(); ty = tc_ty;
        if (!ty) tc_fail("bad type", 0);
        tc_lv = ty == 1 ? 2 : 3; tc_ty = ty == 3 ? 1 : 0;
    } else if (t == '&') {
        tc_next(); tc_unary();
        if (tc_lv < 2 || tc_lv > 3 || tc_ty > 1) tc_fail("bad address", 0);
        tc_ty = tc_lv == 2 ? 1 : tc_ty ? 3 : 2; tc_lv = 0;
    } else if (t == 176 || t == 177) { tc_next(); tc_unary(); tc_incdec(t == 176 ? 1 : -1, 0); }
    else tc_post();
    tc_dep--;
}
/* precedence climbing: level 0 binds tightest (see tc_next) */
static void tc_bin(int lvl) {
    int o, l, lt, a, b, lq, lp, le;
    tc_unary();
    while (tc_tk >= 128 && tc_tk < 176) {
        o = tc_tk; l = (unsigned)(o - 128) >> 3;
        if (l > lvl) break;
        lq = tc_lv == 1 ? tc_la : -1; lp = tc_on;
        tc_rv(); lt = tc_ty; le = tc_on;
        tc_next();
        if (l >= 4) {
            a = tc_new(); b = tc_new();
            if (o == 160) tc_jf(a); else TD("br_if L", a);
            tc_bin(l - 1); tc_rv(); tc_bool(); TD("br L", b);
            tc_lb(a); tc_const(o == 160 ? 0 : 1); tc_lb(b);
            tc_ty = 0;
        } else {
            tc_pre(o, lt); tc_bin(l - 1); tc_rv();
            b = tc_addk(o, lt, lq, le);
            tc_arith(o, lt);
            if (b) { tc_ap = lp; tc_aa = lq; tc_lt = 9; }
        }
    }
}
/* ?: and assignment, after the operand */
static void tc_tail(void) {
    int t = tc_tk, lv = tc_lv, ty = tc_ty, la = tc_la, a, b, q, q2 = 0;
    if (t == '?') {
        tc_rv(); a = tc_new(); b = tc_new(); tc_next(); tc_jf(a);
        tc_expr(); tc_rv(); ty = tc_ty; TD("br L", b); tc_lb(a); tc_want(':'); tc_expr(); tc_rv(); tc_lb(b); if (ty) tc_ty = ty;
    } else if (t == '=' || (t >= 192 && t < 202)) {
        if (lv < 1 || lv > 3) { tc_fail("not assignable", 0); return; }
        tc_next();
        q = tc_on;
        if (t == '=') {
            tc_expr(); tc_rv();
            if (lv == 1 && tc_lt == 9 && tc_ap == q && tc_aa == la) { tc_inplace(q, la, ty); return; }      /* i = i + K */
        } else {
            if (lv == 1) { TV("local.get ", la); q2 = tc_on; }
            else { TI("local.tee 0\n"); TI("local.get 0\n"); if (lv == 2) TI("i32.load8_u\n"); else TI("i32.load\n"); }
            tc_pre(t - 64, ty); tc_expr(); tc_rv();
            if (lv == 1 && tc_addk(t - 64, ty, la, q2)) { tc_inplace(q, la, ty); return; }      /* i += K, i -= K */
            tc_arith(t - 64, ty);
        }
        if (lv == 1) { TV("local.tee ", la); tc_lt = 4; tc_lv = 0; } else tc_store(lv);
        tc_ty = ty;
    }
}
static void tc_expr(void) { tc_dive(); tc_bin(5); tc_tail(); tc_dep--; }
/* the value of an expression statement is not wanted */
static void tc_disc(void) {
    int lv = tc_lv;
    if (lv == 7 || (lv == 0 && tc_lt == 5)) tc_cut(tc_pq);      /* i++: not the copy of the old value */
    else if (lv == 1 || lv >= 4) { tc_lv = 0; return; }      /* no value, a bare local, a store, a local.addi */
    else if (tc_lv == 0 && tc_lt == 4) { tc_ob[tc_ls + 6] = 's'; tc_ob[tc_ls + 8] = 't'; }      /* local.tee -> local.set */
    else { tc_rv(); TI("drop\n"); }
    tc_lv = 0; tc_lt = 0;
}
/* a condition: jump to l when false (&& chains jump directly; with || or ?: the value is computed) */
static void tc_cond(int l, int semi) {
    int n = 0;
    tc_skip(tc_at(), tc_stq, semi);
    if (tc_sor) { tc_expr(); tc_rv(); tc_jf(l); return; }
    tc_bin(3);
    while (tc_tk == 160) { tc_rv(); tc_jf(l); tc_next(); tc_bin(3); n++; }
    if (!n) tc_tail(); else if (tc_tk != ')' && tc_tk != ';') tc_fail("syntax", 0);
    tc_rv(); tc_jf(l);
}
/* ---- declarations */
static int tc_scal(int base, int stars) {       /* type of a declared scalar, -1 if not allowed */
    if (!stars) return 0;
    if (stars == 1) return base == 1 ? 2 : 1;
    return stars == 2 && base != 1 ? 3 : -1;
}
/* the stores of an array initialiser: = { e, e, ... } */
static void tc_ainit(int a, int w, int n) {
    int k = 0, i;
    tc_next(); tc_want('{');
    while (tc_tk != '}' && tc_tk && !tc_bad) {
        if (k >= n) { tc_fail("too many initialisers", 0); return; }
        i = k; if (w == 4) { i = i + i; i = i + i; }
        tc_const(a + i); tc_expr(); tc_rv(); tc_m(w == 1 ? "tool.store8 0\n" : "tool.store 0\n", w == 1 ? 14 : 13);
        k++;
        if (tc_tk == ',') tc_next(); else break;
    }
    tc_want('}');
}
static void tc_dclr(int base, int stars, int ts, int tl, int hv, int glob) {     /* one declarator, its name already read */
    int ty = tc_scal(base, stars), n, a, w, i;
    if (ty < 0) { tc_fail("bad type", 0); return; }
    if (glob) {
        i = tc_find((char *)iobuf + ts, tl, hv);
        if (i >= 0 && tc_sk[i] != 4) { tc_failat(ts, tc_sk[i] == 6 ? "bad name" : "duplicate name", 0); return; }
    }
    if (tc_tk == '[') {
        if (stars > 1 || (stars && base == 1)) { tc_fail("bad type", 0); return; }
        w = 4;
        if (stars) ty = 3;
        else if (base == 1) ty = 2;
        else { ty = 1; w = 1; }
        __asm__("" : "+r"(w));
        tc_next();
        if (tc_tk != 1 || !tc_val) { tc_fail("size expected", 0); return; }
        if (tc_val > TMK_RAMSZ) { tc_fail("too big", 0); return; }      /* before 4 n can wrap */
        n = tc_val; tc_next(); tc_want(']');
        a = tc_alloc(w == 1 ? n : n + n + n + n);
        if (glob) tc_addg(iobuf + ts, tl, 2, ty, a, 0); else tc_local(ts, tl, hv, 2, ty, a);
        if (tc_tk == '=') tc_ainit(a, w, n);
        return;
    }
    if (glob) {
        a = tc_alloc(4); tc_addg(iobuf + ts, tl, 1, ty, a, 0);
        if (tc_tk == '=') { tc_next(); tc_const(a); tc_expr(); tc_rv(); TI("tool.store 0\n"); }
        return;
    }
    n = tc_nv; tc_local(ts, tl, hv, 5, ty, n); tc_nv++;
    if (tc_tk == '=') { tc_next(); tc_expr(); tc_rv(); } else tc_const(0);
    TV("local.set ", n);
}
static void tc_decl(int base, int glob) {     /* declarators up to the ; */
    int ts, tl, hv;
    for (;;) {
        int stars = tc_stars();
        if (tc_tk != 2) { tc_fail("expected name", 0); return; }
        ts = tc_ts; tl = tc_tl; hv = tc_hv; tc_next();
        tc_dclr(base, stars, ts, tl, hv, glob);
        if (tc_tk != ',' || tc_bad) break;
        tc_next();
    }
    tc_want(';');
}
/* ---- statements */
static void tc_stmt(void) {
    int k, a, b, c, e, sb, nl, nv, ob, oc, sp = -1, sv[6];
    if (tc_bad) return;
    tc_dive();
    if (tc_tk == '{') {
        sb = tc_sb; nl = tc_nl; nv = tc_nv; tc_sb = tc_nl;
        tc_next();
        while (tc_tk && tc_tk != '}' && !tc_bad) tc_stmt();
        tc_pop(nl); tc_sb = sb; tc_nv = nv;
        tc_want('}');
    } else if (tc_tk == ';') tc_next();
    else {
        k = tc_kw(0);
        if (k == 1 || k == 2) { tc_next(); tc_decl(k, 0); }
        else if (k == 4) {                      /* if: an else-if chain is a loop, one exit label for all its branches */
            e = -1;
            for (;;) {
                a = tc_new();
                tc_next(); tc_want('('); tc_cond(a, 0); tc_want(')'); tc_stmt();
                if (tc_kw(0) != 5) { tc_lb(a); break; }
                if (e < 0) e = tc_new();
                TD("br L", e); tc_lb(a); tc_next();
                if (tc_kw(0) != 4) { tc_stmt(); break; }
            }
            if (e >= 0) tc_lb(e);
        } else if (k == 6) {                    /* while */
            a = tc_new(); b = tc_new(); ob = tc_brk; oc = tc_cnt; tc_brk = b; tc_cnt = a;
            tc_lb(a); tc_next(); tc_want('('); tc_cond(b, 0); tc_want(')'); tc_stmt();
            TD("br L", a); tc_lb(b); tc_brk = ob; tc_cnt = oc;
        } else if (k == 7) {                    /* for */
            sb = tc_sb; nl = tc_nl; nv = tc_nv; tc_sb = tc_nl;
            a = tc_new(); b = tc_new(); c = tc_new(); ob = tc_brk; oc = tc_cnt; tc_brk = b; tc_cnt = c;
            tc_next(); tc_want('(');
            k = tc_kw(0);
            if (k == 1 || k == 2) { tc_next(); tc_decl(k, 0); }
            else { if (tc_tk != ';') { tc_expr(); tc_disc(); } tc_want(';'); }
            tc_lb(a);
            if (tc_tk != ';') tc_cond(b, 1);
            tc_want(';');
            if (tc_tk != ')') {                 /* the step is compiled after the body: skip it now, come back later */
                sp = tc_at();
                tc_p = tc_skip(sp, tc_stq, 0); tc_next();
            }
            tc_want(')');
            tc_stmt();
            tc_lb(c);
            if (sp >= 0 && !tc_bad) {
                sv[0] = tc_p; sv[1] = tc_tk; sv[2] = tc_val; sv[3] = tc_ts; sv[4] = tc_tl; sv[5] = tc_hv;
                tc_p = sp; tc_next(); tc_expr(); tc_disc();
                tc_p = sv[0]; tc_tk = sv[1]; tc_val = sv[2]; tc_ts = sv[3]; tc_tl = sv[4]; tc_hv = sv[5];
            }
            TD("br L", a); tc_lb(b);
            tc_brk = ob; tc_cnt = oc; tc_pop(nl); tc_sb = sb; tc_nv = nv;
        } else if (k == 8) {                    /* return */
            tc_next();
            if (tc_tk == ';') tc_const(0); else { tc_expr(); tc_rv(); }
            TI("return\n"); tc_lt = 6; tc_want(';');
        } else if (k == 9 || k == 10) {         /* break, continue */
            if (tc_brk < 0) tc_fail("not in a loop", 0);
            TD("br L", k == 9 ? tc_brk : tc_cnt); tc_next(); tc_want(';');
        } else if (k == 12) tc_fail("no local static", 0);
        else { tc_expr(); tc_disc(); tc_want(';'); }
    }
    tc_dep--;
}
static int tc_params(void) {                  /* (type name, ...): locals 2.. in order; returns their number */
    int n = 0, k, stars, ty, named;
    tc_want('(');
    while (tc_tk != ')' && !tc_bad) {
        k = tc_kw(0);
        if (k < 1 || k > 3) { tc_fail("expected type", 0); return 0; }
        tc_next(); stars = tc_stars();
        if (k == 3 && !stars && tc_tk == ')') break;
        if (tc_tk == 2) { tc_local(tc_ts, tc_tl, tc_hv, 5, 0, tc_nv); tc_next(); named = 1; } else named = 0;      /* a prototype may leave the name out */
        tc_nv++; n++;
        if (tc_tk == '[') { tc_next(); if (tc_tk == 1) tc_next(); tc_want(']'); stars++; }      /* T name[], T name[N]: a pointer */
        ty = tc_scal(k, stars);
        if (ty < 0) { tc_fail("bad type", 0); return 0; }
        if (named) tc_sy[TC_NG + tc_nl - 1] = ty;
        if (tc_tk == ',') tc_next(); else break;
    }
    tc_want(')');
    return n;
}
/* a function seen in pass 1: its number and arity are known before any body is compiled */
static void tc_func(int ts, int tl, int hv, int ty, int n) {
    tc_eat = ts;
    int i = tc_find(iobuf + ts, tl, hv), k = i < 0 ? 0 : tc_sk[i], def = tc_tk == '{';
    if (k == 6) { tc_fail("bad name", 0); tc_eat = -1; return; }
    if (k == 1 || k == 2 || ((k == 3 || k == 8) && tc_sa[i] != n) || (k == 3 && def)) { tc_fail("duplicate name", 0); tc_eat = -1; return; }
    tc_eat = -1;
    if (k != 3) {
        i = tc_addg(iobuf + ts, tl, def ? 3 : 8, ty, k == 8 ? tc_sv[i] : (tc_nf = tc_inc(tc_nf)), n);
        if (def) tc_lastf = i;
    }
    if (tc_tk == ';') tc_next();
    else if (def) { tc_p = tc_skip(tc_p, tc_stb, 0); tc_next(); tc_want('}'); }
    else tc_fail("expected '", '{');
}
static void tc_item(void) {
    int k = tc_kw(1), stars, ts, tl, i, ty, n, f, hv;
    if (k < 1 || k > 3) { tc_fail("trailing junk", 0); return; }
    tc_next();
    stars = tc_stars();
    if (tc_tk != 2) { tc_fail("expected name", 0); return; }
    ts = tc_ts; tl = tc_tl; hv = tc_hv; tc_next();
    if (tc_tk != '(') {                       /* a global */
        if (tc_pass == 2) { tc_p = tc_skip(tc_ts, tc_stq, 1); tc_next(); tc_want(';'); return; }
        tc_dclr(k, stars, ts, tl, hv, 1);
        if (tc_tk == ',') { tc_next(); tc_decl(k, 1); } else tc_want(';');
        return;
    }
    ty = tc_scal(k, stars);
    if (ty < 0) { tc_fail("bad type", 0); return; }
    tc_nl = 0; tc_nv = 2; tc_sb = 0;
    n = tc_params();
    if (tc_pass == 1) tc_func(ts, tl, hv, ty, n);
    else if (tc_tk == ';') tc_next();
    else {
        i = tc_find(iobuf + ts, tl, hv);
        TD(".func F", tc_sv[i]);
        for (f = n - 1; f >= 0; f--) TV("local.set ", f + 2);
        if (tc_tk != '{') { tc_fail("expected '", '{'); return; }
        tc_stmt();
        if (tc_lt != 6) { tc_const(0); TI("return\n"); }
    }
    tc_pop(0);
}
static int tc_entry(const char *nm, int n) {  /* the function of that name, else -1 */
    int e = tc_find(nm, n, tc_hash(nm, n));
    return e >= 0 && tc_sk[e] == 3 ? e : -1;
}
static int cmd_tc(void) {
    char *out = 0, *nm = 0;
    int i, nl = 0, e = -1, fd, a;
    for (i = 2; i < argc; i++) {
        if (i + 1 < argc && seq(argv[i], "-o")) { i++; out = argv[i]; }
        else if (i + 1 < argc && seq(argv[i], "-n")) { i++; nm = argv[i]; }
        else out = argv[i];
    }
    if (!out) { err("tc", "usage: tc in.c [-n name] -o out.tas", 0); return 1; }
    tc_n = slurp(1);   /* a source of 128 KiB or more is refused there ("too big"), never cut */
    if (tc_n < 0) return 1;
    tc_gen++; tc_eat = -1;
    if (!tc_cls['a']) {                        /* the byte tables are built once */
        for (i = 'a'; i <= 'z'; i++) tc_cls[i] = 4;
        for (i = 'A'; i <= 'Z'; i++) tc_cls[i] = 4;
        for (i = '0'; i <= '9'; i++) tc_cls[i] = 5;
        tc_cls['_'] = 4;
        for (i = 0; i < 10; i++) tc_cls[(unsigned char)"(){}[];,?:"[i]] = 1;
        for (i = 0; i < 4; i++) tc_cls[(unsigned char)" \t\r\n"[i]] = 2;
        for (i = 0; i < 6; i++) tc_stb[(unsigned char)"\"'/{}"[i]] = 1;     /* the NUL too */
        for (i = 0; i < 12; i++) tc_stq[(unsigned char)"\"'/([{)]};|?"[i]] = 1;
        tc_stb[0] = 1; tc_stq[0] = 1;
    }
    tc_on = 0; tc_p = 0; tc_bad = 0; tc_lab = 0; tc_nlab = 0; tc_ng = 0; tc_nl = 0; tc_nv = 2; tc_sb = 0; tc_dep = 0; tc_ts = 0;
    tc_ram = TMK_RAM; tc_nstr = 0; tc_nf = 0; tc_pass = 1; tc_brk = -1; tc_lastf = -1;
    tc_reg("0int 0char 0void 0if 0else 0while 0for 0return 0break 0continue 0const 0static ", 6);
    tc_reg("1putc 1putchar 1puti 1puts 1print 0getchar 1open 3read 1getc 1close 1strlen 2strcmp 1atoi 2fopen 3write 1unlink 1mkdir 2rename 1opendir 3readdir 2hash ", 4);
    TI("call F0\n"); TI("drop\n");
    tc_next();
    if (!tc_tk) tc_fail("syntax", 0);
    while (tc_tk && !tc_bad) tc_item();
    if (!tc_bad) {
        if (nm) e = tc_entry(nm, slen(nm));
        if (e < 0) e = tc_entry("main", 4);
        if (e < 0) e = tc_lastf;
        if (e < 0) tc_fail("syntax", 0);
        else {
            i = tc_sa[e];
            if (i > 2) tc_fail("bad main", 0);
            if (i) TI("call tmk_argc\n");
            if (i == 2) TI("call tmk_argv\n");
            TD("call F", tc_sv[e]); TI("local.tee 0\n"); TI("i32.const 0\n"); TI("i32.lt_s\n"); a = tc_new(); TD("br_if L", a);
            TI("local.get 0\n"); TI("return\n"); tc_lb(a); TI("i32.const 1\n"); TI("return\n");   /* a negative exit code is 1: the shell reads it as no such tool */
            if (!nm) nm = tc_sn[e];
            nl = nm == tc_sn[e] ? tc_sl[e] : slen(nm);
        }
    }
    if (!tc_bad) {
        tc_pass = 2; tc_p = 0; tc_next();
        while (tc_tk && !tc_bad) tc_item();
    }
    if (!tc_bad) {
        TI(".func F0\n"); tc_const(tc_ram - TMK_RAM); TI("call tmk_ram\n");
        for (i = 0; i < tc_nstr; i++) { tc_const(tc_st[3 * i]); TI("call tmk_seek\n"); tc_words(tc_st[3 * i + 1], tc_st[3 * i + 2], 0, "call tmk_lit\n", 13); }
        tc_const(0); TI("return\n");
        if (nl < 1 || nl > 15) tc_fail("bad name", 0);
        for (i = 0; i < nl; i++) if (tc_cls[(unsigned char)nm[i]] < 4) tc_fail("bad name", 0);
        if (nl == 4 && tc_same(nm, "post", 4)) tc_fail("reserved name 'post'", 0);
        if (!tc_bad) { TI(".tool "); for (i = 0; i < nl; i++) { tc_ob[tc_on] = nm[i]; tc_on++; } tc_eol(); }
    }
    if (tc_bad) return 1;
    fd = open(out, M_TRUNC);
    if (fd < 0) { err("tc", "cannot write", out); return 1; }
    i = write(fd, tc_ob, tc_on);
    if (close(fd) < 0 || i != tc_on) { err("tc", "write failed", out); return 1; }
    return 0;
}
