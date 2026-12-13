/* tmk-builtin: tc */
/* tc <in.c> [-n name] -o <out.tas> | tc <in.c> <out.tas>: the Tiny C compiler that runs INSIDE the weights. Reads C from
 * ramfs, emits 'tas' assembly (stack code, recursive descent, no AST) into ramfs. Two passes over the source: pass 1
 * declares the globals, registers the functions and compiles the global initialisers; pass 2 compiles the bodies.
 * Subset (C semantics unless said):
 *   types     int, char (a char scalar is an int; char in memory is an unsigned byte), void (as a return type), char *, int *,
 *             char ** (no other pointer type, no struct, enum, typedef, sizeof, cast, function pointer)
 *   items     int|char|void [*] name(params) { body }   functions: any number, any order, recursion allowed, up to 8 params
 *             (a call needs no prototype; a prototype is accepted); the tool is the function named like the tool (-n), else
 *             main, else the last one; it may take (int argc, char **argv); its return value is the exit code (the end gives 0)
 *             int g; int g = e; char *s = "..."; globals (the initialiser runs at tool start, in file order)
 *   arrays    char b[N]; int a[N]; char *p[N]; N a decimal number, at file or function scope, optional = {e, e, ...}.
 *             Storage is static (tool RAM, 128 KiB for all arrays, strings and globals, zero at every tool start), so a
 *             local array is shared by recursive calls. A local variable is a wasm local: at most 62 per function.
 *   statements  { } with block scope, declarations (several declarators), e; if/else, while, for, break, continue, return [e];
 *   expressions  decimal numbers, 'c' chars, "strings" (values: char *, filled once at tool start), names, a[i], *p, &a[i],
 *             calls, ++ -- (both forms) on locals, globals, elements and pointers, unary - ! , * / % + - < <= > >= == !=
 *             && || (short circuit, 0 or 1), ?:, = += -= *= /= %= (also as an expression). Pointer + int and pointer - int
 *             scale by the element size; char * minus char * is an int. No bit operators, shifts or comma operator.
 *   runtime   putc putchar puti puts("lit") print("lit") getchar open read getc close strlen strcmp atoi (a function of the
 *             same name in the file wins); puts adds \n. puts/print of a literal print it a word at a time; of a char *
 *             variable use puts(s). / % and puti call the kernel exports tmk_div tmk_mod tmk_puti (C semantics, truncating
 *             division, x/0 = 0, x%0 = x). Tool memory is written only through tmk_sb/tmk_sw (tool RAM only): a wild store
 *             changes nothing outside it. All output goes through tmk_putc (control bytes are dropped).
 *   limits    source up to 128 KiB, 1000 functions and globals, 3500 labels, expression nesting 40, output up to 128 KiB.
 * Errors: "tc: line N: <reason>" on stderr, exit 1, and the output file is not written.
 * Output: tas text, one function per .func F<n>; the init code (F0: zero the used RAM, fill string literals) runs first.
 * Cost notes: every byte of a kernel string costs ~3 baked instructions, every hard op a lowered loop, every executed
 * instruction ~5 tokens. So: mnemonics are copied a word at a time, numbers below 10000 are written without division and
 * larger ones in hex, characters are classified through a table, names are looked up through a hash, and the generated
 * code is kept short (lvalues are loaded late, the last compare is inverted for a jump, a discarded value is not stored). */
#define TC_NSTR 600
#define TC_NG 1024                       /* global symbols; locals follow at TC_NG */
#define TC_NS (TC_NG + 64)
#define TC_LAB 3500
#define tc_sn ((char **)hi(TC_TAB_AT))                 /* name, value (address, label number, id, local index) */
#define tc_sv ((int *)hi(TC_TAB_AT + 4 * TC_NS))
#define TC_B (TC_TAB_AT + 8 * TC_NS)
#define tc_sl ((unsigned char *)hi(TC_B))              /* per symbol: name length, kind, type, arity (bytes: no shifts) */
#define tc_sk ((unsigned char *)hi(TC_B + TC_NS))
#define tc_sy ((unsigned char *)hi(TC_B + 2 * TC_NS))
#define tc_sa ((unsigned char *)hi(TC_B + 3 * TC_NS))
#define tc_cls ((unsigned char *)hi(TC_B + 4 * TC_NS))                   /* 256: 1 letter, 2 digit, 3 a one-character token */
#define tc_stp ((unsigned char *)hi(TC_B + 4 * TC_NS + 256))             /* 256: 1 stops tc_skip */
#define tc_sh ((int *)hi(TC_B + 4 * TC_NS + 512))                        /* hash of each local's name */
#define tc_hg ((int *)hi(TC_B + 8 * TC_NS + 512))                        /* hash slots: generation, symbol + 1 */
#define tc_hi ((int *)hi(TC_B + 8 * TC_NS + 512 + 16384))
#define ISID(c) ((unsigned)(tc_cls[c] - 1) < 2)
#define tc_st ((int *)hi(TC_B + 8 * TC_NS + 512 + 32768))                        /* string slots: address, source start, length */
#define tc_ob hi(TC_OB_AT)
#define TC_OB FCAP
/* kinds: 1 global variable, 2 array (the value is its address), 3 function, 4 builtin, 5 local, 6 keyword. types: 0 int, 1 char *, 2 int *, 3 char ** */
static int tc_hv, tc_gen, tc_on, tc_p, tc_n, tc_line, tc_bad, tc_lab, tc_ng, tc_nl, tc_sb, tc_nv, tc_dep, tc_tk, tc_val, tc_ts, tc_tl;
static int tc_ram, tc_nstr, tc_nf, tc_pass, tc_ty, tc_lv, tc_la, tc_ls, tc_lt, tc_cv, tc_pq, tc_brk, tc_cnt, tc_sor, tc_sn_;
static void tc_fail(const char *m, int c) {
    if (!tc_bad) { puts_fd(2, "tc: line "); putn_fd(2, tc_line); puts_fd(2, ": "); puts_fd(2, m); if (c) { putc_fd(2, c); putc_fd(2, 39); } putc_fd(2, '\n'); }
    tc_bad = 1; tc_tk = 0;
}
/* ---- output: a line is a mnemonic literal (copied 4 bytes at a time, the last word may overrun by 3 bytes), an operand, a newline */
static void tc_m(const char *s, int n) {
    char *o = tc_ob + tc_on;
    int i;
    tc_ls = tc_on; tc_lt = 0;
    if (tc_on > TC_OB - 80) { tc_fail("too complex", 0); tc_on = 0; return; }
    for (i = 0; i < n; i = i + 4) *(int *)(o + i) = *(const int *)(s + i);
    tc_on = tc_on + n;
}
#define TI(s) tc_m(s, sizeof(s) - 1)
static int tc_w;
static void tc_num(int v) {
    char *o = tc_ob + tc_on;
    int k = 0, d, p = 1000, s = 0;
    if (v >= 0 && v < 10) { o[0] = '0' + v; tc_on++; return; }
    if (v >= 0 && v < 100) {
        d = 0;
        while (v >= 10) { v = v - 10; d++; __asm__("" : "+r"(v)); }
        o[0] = '0' + d; o[1] = '0' + v; tc_on = tc_on + 2; return;
    }
    if (v < 0 && v > -10000) { o[0] = '-'; k = 1; v = 0 - v; }
    if (v >= 0 && v < 10000) {      /* repeated subtraction: the empty asm keeps clang from turning it into a division */
        while (p) {
            d = 0;
            while (v >= p) { v = v - p; d++; __asm__("" : "+r"(v)); }
            s = s + d;
            if (p == 1) s = s + 1;
            if (s) { o[k] = '0' + d; k++; }
            p = p == 1000 ? 100 : p == 100 ? 10 : p == 10 ? 1 : 0;
        }
    } else {                        /* hex, minimal digits; a byte at a time (a shift by 4 is a division loop) */
        unsigned char *wb = (unsigned char *)&tc_w;
        int i = 3, h;
        tc_w = v; o[0] = '0'; o[1] = 'x'; k = 2;
        while (i >= 0) {
            d = wb[i]; h = 0;               /* the empty asm: clang would turn h + 4 into an or, which the lowering gets wrong */
            if (d >= 128) { d = d - 128; h = 8; }
            __asm__("" : "+r"(h));
            if (d >= 64) { d = d - 64; h = h + 4; }
            __asm__("" : "+r"(h));
            if (d >= 32) { d = d - 32; h = h + 2; }
            __asm__("" : "+r"(h));
            if (d >= 16) { d = d - 16; h = h + 1; }
            s = s + h;
            if (s) { o[k] = h < 10 ? '0' + h : 'W' + h; k++; }
            s = s + d;
            if (!i) s = s + 1;
            if (s) { o[k] = d < 10 ? '0' + d : 'W' + d; k++; }
            i--;
        }
    }
    tc_on = tc_on + k;
}
static void tc_iv(const char *s, int n, int v) { tc_m(s, n); tc_num(v); tc_ob[tc_on] = '\n'; tc_on++; }
#define TV(s, v) tc_iv(s, sizeof(s) - 1, v)
static void tc_const(int v) { TV("i32.const ", v); tc_lt = 1; tc_cv = v; }
static void tc_lb(int l) { tc_m("L", 1); tc_num(l); tc_ob[tc_on] = ':'; tc_ob[tc_on + 1] = '\n'; tc_on = tc_on + 2; }
static int tc_new(void) { if (tc_lab >= TC_LAB) tc_fail("too complex", 0); tc_lab++; return tc_lab - 1; }
static int tc_same(const char *a, const char *b, int n) { while (n) { if (*a != *b) return 0; a++; b++; n--; } return 1; }
/* ---- symbols */
#define HMIX(h, c) { h = h + h + c; if (h >= 4096) h = h - 4096; if (h >= 4096) h = h - 4096; }       /* the hash is kept below 4096: no mask */
static int tc_hash(const char *s, int n) { int h = 0, c; while (n) { c = (unsigned char)*s; HMIX(h, c); s++; n--; } return h; }
/* the symbol named s (n bytes, hash h): a local first (innermost), then a global; else -1 - the free hash slot */
static int tc_find(const char *s, int n, int h) {
    int i, k;
    for (i = tc_nl - 1; i >= 0; i--) { k = TC_NG + i; if (tc_sh[i] == h && tc_sl[k] == n && tc_same(tc_sn[k], s, n)) return k; }
    while (tc_hg[h] == tc_gen) {
        i = tc_hi[h] - 1;
        if (tc_sl[i] == n && tc_same(tc_sn[i], s, n)) return i;
        h++; if (h == 4096) h = 0;
    }
    return -1 - h;
}
static int tc_set(int i, int n, int kind, int ty, int val, int ar) { tc_sl[i] = n; tc_sk[i] = kind; tc_sy[i] = ty; tc_sa[i] = ar; tc_sv[i] = val; return i; }
static int tc_addg(const char *s, int n, int kind, int ty, int val, int ar) {
    int i = tc_find(s, n, tc_hash(s, n));
    if (i >= 0) { if (tc_sk[i] == 6) { tc_fail("bad name", 0); return 0; } tc_sn[i] = (char *)s; return tc_set(i, n, kind, ty, val, ar); }
    if (tc_ng >= TC_NG) { tc_fail("too complex", 0); return 0; }
    tc_hg[-1 - i] = tc_gen; tc_hi[-1 - i] = tc_ng + 1;
    tc_sn[tc_ng] = (char *)s; tc_ng++;
    return tc_set(tc_ng - 1, n, kind, ty, val, ar);
}
static void tc_reg(const char *l, int kind) {      /* "<arity digit><name> " items */
    int id = 1;
    while (*l) { int ar = *l - '0', n = 0; l++; while (l[n] != ' ') n++; tc_addg(l, n, kind, 0, id, ar); id++; l = l + n + 1; }
}
static void tc_local(int ts, int tl, int kind, int ty, int val) {
    int i, k;
    for (i = tc_sb; i < tc_nl; i++) { k = TC_NG + i; if (tc_sl[k] == tl && tc_same(tc_sn[k], (char *)iobuf + ts, tl)) { tc_fail("duplicate variable", 0); return; } }
    if (tc_nl >= 62 || (kind == 5 && tc_nv >= 64)) { tc_fail("too many locals", 0); return; }
    i = tc_find((char *)iobuf + ts, tl, tc_hash((char *)iobuf + ts, tl));
    if (i >= 0 && tc_sk[i] == 6) { tc_fail("bad name", 0); return; }
    k = TC_NG + tc_nl; tc_sn[k] = (char *)iobuf + ts; tc_sh[tc_nl] = tc_hash((char *)iobuf + ts, tl); tc_set(k, tl, kind, ty, val, 0); tc_nl++;
}
/* ---- lexer */
static int tc_esc(void) {
    int c = (unsigned char)iobuf[tc_p]; tc_p++;
    if (c != '\\') return c;
    c = iobuf[tc_p];
    if (c) tc_p++;
    if (c == 'n') return 10;
    if (c == 't') return 9;
    if (c == '0') return 0;
    return c;
}
/* tokens: 1 number (tc_val), 2 name (tc_ts, tc_tl), 3 string, 128 + 8 * level + i binary operators (level 0: * / %, 1: + -,
 * 2: < > <= >=, 3: == !=, 4: &&, 5: ||), 176 ++, 177 --, 192.. compound assignment (operator + 64), else the character */
static void tc_next(void) {
    int c, d, p = tc_p;
    unsigned char *s = (unsigned char *)iobuf;
    tc_tk = 0;
    if (tc_bad) return;
    while (1) {
        c = s[p];
        if (c == ' ') { p++; continue; }
        if (c == '\n') { tc_line++; p++; continue; }
        if (c == '\t' || c == '\r') { p++; continue; }
        if (c != '/') break;
        d = s[p + 1];
        if (d == '/') { p = p + 2; while (s[p] && s[p] != '\n') p++; continue; }
        if (d != '*') break;
        p = p + 2;
        while (s[p] && !(s[p] == '*' && s[p + 1] == '/')) { if (s[p] == '\n') tc_line++; p++; }
        if (!s[p]) { tc_p = p; tc_fail("unclosed", 0); return; }
        p = p + 2;
    }
    tc_ts = p;
    if (!c) { tc_p = p; return; }
    if (tc_cls[c] == 3) { tc_tk = c; tc_p = p + 1; return; }
    if (ISID(c)) {
        d = 0;
        while (ISID(c)) { HMIX(d, c); p++; c = s[p]; }
        c = s[tc_ts]; tc_hv = d;
        tc_p = p; tc_tl = p - tc_ts; tc_tk = 2;
        if (tc_cls[c] != 2) return;
        tc_val = 0; tc_tk = 1;          /* decimal literal: digits only, then no identifier character */
        for (d = tc_ts; d < p; d++) {
            c = s[d] - '0';
            if (c < 0 || c > 9) { tc_fail("bad literal", 0); return; }
            if (tc_val > 214748364 || (tc_val == 214748364 && c > 7)) { tc_fail("overflow", 0); return; }
            int t = tc_val + tc_val, t8 = t + t; t8 = t8 + t8; tc_val = t8 + t + c;
        }
        return;
    }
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
static void tc_want(int c) { if (tc_tk == c) tc_next(); else tc_fail("expected '", c); }
/* the end of what starts at p: the first ) ] } at depth 0 (or ; when semi); sets tc_sor when || is met, tc_sn_ counts newlines */
static int tc_skip(int p, int semi) {
    int c, d = 0;
    unsigned char *s = (unsigned char *)iobuf;
    tc_sor = 0; tc_sn_ = 0;
    for (;;) {
        while (!tc_stp[s[p]]) p++;
        c = s[p];
        if (!c) return p;
        if (c == '\n') tc_sn_++;
        else if (c == '"' || c == 39) { p++; while (s[p] != c && s[p] != '\n' && s[p]) { if (s[p] == '\\' && s[p + 1]) p++; p++; } if (s[p] != c) { tc_line = tc_line + tc_sn_; tc_fail("unclosed", 0); tc_line = tc_line - tc_sn_; return p; } }
        else if (c == '/') {
            if (s[p + 1] == '/') { while (s[p + 1] && s[p + 1] != '\n') p++; }
            else if (s[p + 1] == '*') { p = p + 2; while (s[p] && !(s[p] == '*' && s[p + 1] == '/')) { if (s[p] == '\n') tc_sn_++; p++; } p++; if (!s[p]) return p; }
        }
        else if (c == '(' || c == '[' || c == '{') d++;
        else if (c == ';') { if (semi && !d) return p; }
        else if (c == '|') { if (s[p + 1] == '|') tc_sor = 1; }
        else { if (!d) return p; d--; }
        p++;
    }
}
/* ---- expressions. The value of the last primary stays "lazy": tc_lv 0 on the stack, 1 local tc_la, 2 byte address and
 * 3 word address on the stack, 4 void call (nothing on the stack). tc_ty: 0 int, 1 char *, 2 int *, 3 char ** */
static void tc_rv(void) {
    if (tc_lv == 1) TV("local.get ", tc_la);
    else if (tc_lv == 2) TI("i32.load8_u\n");
    else if (tc_lv == 3) TI("i32.load\n");
    else if (tc_lv == 4) tc_const(0);
    tc_lv = 0;
}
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
    TV("br_if L", l);
}
static void tc_bool(void) { if (tc_lt != 2 && tc_lt != 3) { TI("i32.eqz\n"); TI("i32.eqz\n"); } }
static void tc_expr(void);
static void tc_words(int ts, int tl, int nl, const char *fn, int n) {      /* the literal, 4 bytes per word: i32.const w; call fn */
    int save = tc_p, end = ts + tl, k = 0;
    unsigned char *wb = (unsigned char *)&tc_w;
    tc_p = ts; tc_w = 0;
    while (tc_p < end || nl) {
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
static int tc_kw(void) {                  /* keyword id of the current token, else 0 */
    int i;
    if (tc_tk != 2) return 0;
    i = tc_find(iobuf + tc_ts, tc_tl, tc_hv);
    return i >= 0 && tc_sk[i] == 6 ? tc_sv[i] : 0;
}
/* arguments of a call, each an rvalue; returns their number */
static int tc_args(void) {
    int n = 0;
    tc_want('(');
    while (tc_tk != ')' && tc_tk && !tc_bad) { tc_expr(); tc_rv(); n++; if (tc_tk == ',') tc_next(); else break; }
    tc_want(')');
    return n;
}
/* builtin ids: 1 putc 2 putchar 3 puti (void) 4 puts 5 print 6 getchar 7 open 8 read 9 getc 10 close 11 strlen 12 strcmp 13 atoi */
static void tc_call(int i) {
    int kind = tc_sk[i], id = tc_sv[i], n;
    tc_ty = 0;
    if (tc_tk != '(') { tc_fail("expected '", '('); return; }
    if (kind == 4 && (id == 4 || id == 5)) {
        tc_next();
        if (tc_tk == 3) { tc_words(tc_ts, tc_tl, id == 4, "call tmk_p4\n", 12); tc_next(); }
        else { tc_expr(); tc_rv(); TI("call tmk_puts\n"); if (id == 4) { tc_const(10); TI("call tmk_putc\n"); } }
        tc_want(')'); tc_lv = 4;
        return;
    }
    n = tc_args();
    if (n != tc_sa[i]) { tc_fail("bad call", 0); return; }
    if (kind == 3) { TV("call F", tc_sv[i]); tc_ty = tc_sy[i]; tc_lv = 0; return; }
    tc_lv = id <= 3 ? 4 : 0;
    if (id == 6) { tc_const(0); TI("call tmk_getc\n"); }
    else if (id == 2) TI("call tmk_putc\n");
    else { tc_m("call tmk_", 9); tc_on = tc_on + 0; { int l = tc_sl[i]; char *o = tc_ob + tc_on; int k; for (k = 0; k < l; k++) o[k] = tc_sn[i][k]; tc_on = tc_on + l; } tc_ob[tc_on] = '\n'; tc_on++; tc_lt = 0; }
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
    if (lv == 1) {
        if (post) TV("local.get ", la);
        TV("local.get ", la); tc_const(st); tc_m(d > 0 ? "i32.add\n" : "i32.sub\n", 8);
        tc_m(post ? "local.set " : "local.tee ", 10); tc_num(la); tc_ob[tc_on] = '\n'; tc_on++;
        tc_ls = q; tc_lt = post ? 5 : 4; tc_pq = q;
        if (!post) tc_ls = tc_on - (la < 10 ? 12 : 13);
    } else {
        TI("local.tee 0\n"); TI("local.get 0\n"); if (lv == 2) TI("i32.load8_u\n"); else TI("i32.load\n");
        if (post) TI("local.tee 1\n");
        tc_const(st); tc_m(d > 0 ? "i32.add\n" : "i32.sub\n", 8);
        tc_m(lv == 2 ? "call tmk_sb\n" : "call tmk_sw\n", 12);
        if (post) { TI("drop\n"); TI("local.get 1\n"); }
    }
    tc_lv = 0;
}
static void tc_prim(void) {
    int ts, tl, i, k, a, hv;
    tc_lv = 0; tc_ty = 0;
    if (tc_tk == 1) { tc_const(tc_val); tc_next(); }
    else if (tc_tk == 3) {
        if (tc_nstr >= TC_NSTR) { tc_fail("too complex", 0); return; }
        a = tc_alloc(tc_tl + 1);
        tc_st[3 * tc_nstr] = a; tc_st[3 * tc_nstr + 1] = tc_ts; tc_st[3 * tc_nstr + 2] = tc_tl; tc_nstr++;
        tc_const(a); tc_ty = 1; tc_next();
    } else if (tc_tk == '(') { tc_next(); tc_expr(); tc_want(')'); }
    else if (tc_tk == 2) {
        ts = tc_ts; tl = tc_tl; hv = tc_hv; tc_next();
        i = tc_find(iobuf + ts, tl, hv);
        if (i < 0) { tc_fail("undefined variable", 0); return; }
        k = tc_sk[i];
        if (k == 3 || k == 4) tc_call(i);
        else if (k == 5) { tc_lv = 1; tc_la = tc_sv[i]; tc_ty = tc_sy[i]; }
        else if (k == 1 || k == 2) { tc_const(tc_sv[i]); tc_ty = tc_sy[i]; if (k == 1) tc_lv = 3; }
        else tc_fail("syntax", 0);
    } else tc_fail("syntax", 0);
}
static void tc_post(void) {
    int ty, bc, bv, bl, k;
    tc_prim();
    while (tc_tk == '[' || tc_tk == 176 || tc_tk == 177) {
        if (tc_tk != '[') { tc_incdec(tc_tk == 176 ? 1 : -1, 1); tc_next(); continue; }
        tc_rv(); ty = tc_ty;
        if (!ty) { tc_fail("bad type", 0); return; }
        bc = tc_lt == 1; bv = tc_cv; bl = tc_ls;
        tc_next(); tc_expr(); tc_rv(); tc_want(']');
        if (tc_lt == 1) {         /* constant index: fold into the base */
            k = tc_cv; if (ty >= 2) { k = k + k; k = k + k; }
            tc_on = tc_ls;
            if (bc) { tc_on = bl; tc_const(bv + k); }
            else if (k) { tc_const(k); TI("i32.add\n"); }
        } else if (ty >= 2) TI("call tmk_ix\n"); else TI("i32.add\n");
        tc_lv = ty == 1 ? 2 : 3; tc_ty = ty == 3 ? 1 : 0;
    }
}
static void tc_unary(void) {
    int t = tc_tk, ty;
    tc_dep++;
    if (tc_dep > 40) tc_fail("too complex", 0);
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
    int o, l, lt, a, b;
    tc_unary();
    while (tc_tk >= 128 && tc_tk < 176) {
        o = tc_tk; l = (unsigned)(o - 128) >> 3;
        if (l > lvl) break;
        tc_rv(); lt = tc_ty;
        tc_next();
        if (l >= 4) {
            a = tc_new(); b = tc_new();
            if (o == 160) tc_jf(a); else TV("br_if L", a);
            tc_bin(l - 1); tc_rv(); tc_bool(); TV("br L", b);
            tc_lb(a); tc_const(o == 160 ? 0 : 1); tc_lb(b);
            tc_ty = 0;
        } else { tc_pre(o, lt); tc_bin(l - 1); tc_rv(); tc_arith(o, lt); }
    }
}
/* ?: and assignment, after the operand */
static void tc_tail(void) {
    int t = tc_tk, lv = tc_lv, ty = tc_ty, la = tc_la, a, b;
    if (t == '?') {
        tc_rv(); a = tc_new(); b = tc_new(); tc_next(); tc_jf(a);
        tc_expr(); tc_rv(); ty = tc_ty; TV("br L", b); tc_lb(a); tc_want(':'); tc_expr(); tc_rv(); tc_lb(b); tc_ty = ty;
    } else if (t == '=' || (t >= 192 && t < 202)) {
        if (lv < 1 || lv > 3) { tc_fail("not assignable", 0); return; }
        tc_next();
        if (t == '=') { tc_expr(); tc_rv(); }
        else {
            if (lv == 1) TV("local.get ", la);
            else { TI("local.tee 0\n"); TI("local.get 0\n"); if (lv == 2) TI("i32.load8_u\n"); else TI("i32.load\n"); }
            tc_pre(t - 64, ty); tc_expr(); tc_rv(); tc_arith(t - 64, ty);
        }
        if (lv == 1) { TV("local.tee ", la); tc_lt = 4; } else tc_m(lv == 2 ? "call tmk_sb\n" : "call tmk_sw\n", 12);
        tc_lv = 0; tc_ty = ty;
    }
}
static void tc_expr(void) { tc_bin(5); tc_tail(); }
/* the value of an expression statement is not wanted */
static void tc_disc(void) {
    if (tc_lv == 4 || tc_lv == 1) { tc_lv = 0; return; }
    if (tc_lv == 0 && tc_lt == 4) { tc_ob[tc_ls + 6] = 's'; tc_ob[tc_ls + 8] = 't'; }
    else if (tc_lv == 0 && tc_lt == 5) {       /* i++: drop the copy of the old value */
        int n = 1, i;
        while (tc_ob[tc_pq + n - 1] != '\n') n++;
        for (i = tc_pq; i + n < tc_on; i++) tc_ob[i] = tc_ob[i + n];
        tc_on = tc_on - n;
    } else { tc_rv(); TI("drop\n"); }
    tc_lv = 0; tc_lt = 0;
}
/* a condition: jump to l when false (&& chains jump directly; with || the value is computed) */
static void tc_cond(int l, int semi) {
    int n = 0;
    tc_skip(tc_ts, semi);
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
static void tc_dclr(int base, int stars, int ts, int tl, int glob) {     /* one declarator, its name already read */
    int ty = tc_scal(base, stars), n, a, k = 0, w, i;
    if (ty < 0) { tc_fail("bad type", 0); return; }
    if (tc_tk == '[') {
        if (stars > 1 || (stars && base == 1)) { tc_fail("bad type", 0); return; }
        ty = stars ? 3 : base == 1 ? 2 : 1;
        w = ty == 1 ? 1 : 4;
        tc_next();
        if (tc_tk != 1 || !tc_val) { tc_fail("size expected", 0); return; }
        n = tc_val; tc_next(); tc_want(']');
        a = tc_alloc(w == 1 ? n : n + n + n + n);
        if (glob) tc_addg(iobuf + ts, tl, 2, ty, a, 0); else tc_local(ts, tl, 2, ty, a);
        if (tc_tk == '=') {
            tc_next(); tc_want('{');
            while (tc_tk != '}' && tc_tk && !tc_bad) {
                if (k >= n) { tc_fail("too many initialisers", 0); return; }
                i = k; if (w == 4) { i = i + i; i = i + i; }
                tc_const(a + i); tc_expr(); tc_rv(); tc_m(w == 1 ? "call tmk_sb\n" : "call tmk_sw\n", 12); TI("drop\n");
                k++;
                if (tc_tk == ',') tc_next(); else break;
            }
            tc_want('}');
        }
        return;
    }
    if (glob) {
        a = tc_alloc(4); tc_addg(iobuf + ts, tl, 1, ty, a, 0);
        if (tc_tk == '=') { tc_next(); tc_const(a); tc_expr(); tc_rv(); TI("call tmk_sw\n"); TI("drop\n"); }
        return;
    }
    n = tc_nv; tc_local(ts, tl, 5, ty, n); tc_nv++;
    if (tc_tk == '=') { tc_next(); tc_expr(); tc_rv(); } else tc_const(0);
    TV("local.set ", n);
}
static void tc_decl(int base, int glob) {     /* declarators up to the ; */
    int stars, ts, tl;
    for (;;) {
        stars = 0; while (tc_tk == 128) { stars++; tc_next(); }
        if (tc_tk != 2) { tc_fail("expected name", 0); return; }
        ts = tc_ts; tl = tc_tl; tc_next();
        tc_dclr(base, stars, ts, tl, glob);
        if (tc_tk != ',' || tc_bad) break;
        tc_next();
    }
    tc_want(';');
}
/* ---- statements */
static void tc_stmt(void) {
    int k = 0, a, b, c, sb, nl, nv, ob, oc, sp = -1, sl = 0, sv[7];
    if (tc_bad) return;
    tc_dep++;
    if (tc_dep > 40) tc_fail("too complex", 0);
    if (tc_tk == '{') {
        sb = tc_sb; nl = tc_nl; nv = tc_nv; tc_sb = tc_nl;
        tc_next();
        while (tc_tk && tc_tk != '}' && !tc_bad) tc_stmt();
        tc_want('}');
        tc_sb = sb; tc_nl = nl; tc_nv = nv;
    } else if (tc_tk == ';') tc_next();
    else {
        k = tc_kw();
        if (k == 1 || k == 2) { tc_next(); tc_decl(k, 0); }
        else if (k == 4) {                      /* if */
            a = tc_new();
            tc_next(); tc_want('('); tc_cond(a, 0); tc_want(')'); tc_stmt();
            if (tc_kw() == 5) { b = tc_new(); TV("br L", b); tc_lb(a); tc_next(); tc_stmt(); a = b; }
            tc_lb(a);
        } else if (k == 6) {                    /* while */
            a = tc_new(); b = tc_new(); ob = tc_brk; oc = tc_cnt; tc_brk = b; tc_cnt = a;
            tc_lb(a); tc_next(); tc_want('('); tc_cond(b, 0); tc_want(')'); tc_stmt();
            TV("br L", a); tc_lb(b); tc_brk = ob; tc_cnt = oc;
        } else if (k == 7) {                    /* for */
            sb = tc_sb; nl = tc_nl; nv = tc_nv; tc_sb = tc_nl;
            a = tc_new(); b = tc_new(); c = tc_new(); ob = tc_brk; oc = tc_cnt; tc_brk = b; tc_cnt = c;
            tc_next(); tc_want('(');
            k = tc_kw();
            if (k == 1 || k == 2) { tc_next(); tc_decl(k, 0); }
            else { if (tc_tk != ';') { tc_expr(); tc_disc(); } tc_want(';'); }
            tc_lb(a);
            if (tc_tk != ';') tc_cond(b, 1);
            tc_want(';');
            if (tc_tk != ')') {                 /* the step is compiled after the body: skip it now, come back later */
                sp = tc_ts; sl = tc_line;
                tc_p = tc_skip(sp, 0); tc_line = tc_line + tc_sn_; tc_next();
            }
            tc_want(')');
            tc_stmt();
            tc_lb(c);
            if (sp >= 0 && !tc_bad) {
                sv[0] = tc_p; sv[1] = tc_line; sv[2] = tc_tk; sv[3] = tc_val; sv[4] = tc_ts; sv[5] = tc_tl; sv[6] = tc_hv;
                tc_p = sp; tc_line = sl; tc_next(); tc_expr(); tc_disc();
                tc_p = sv[0]; tc_line = sv[1]; tc_tk = sv[2]; tc_val = sv[3]; tc_ts = sv[4]; tc_tl = sv[5]; tc_hv = sv[6];
            }
            TV("br L", a); tc_lb(b);
            tc_brk = ob; tc_cnt = oc; tc_sb = sb; tc_nl = nl; tc_nv = nv;
        } else if (k == 8) {                    /* return */
            tc_next();
            if (tc_tk == ';') tc_const(0); else { tc_expr(); tc_rv(); }
            TI("return\n"); tc_lt = 6; tc_want(';');
        } else if (k == 9 || k == 10) {         /* break, continue */
            if (tc_brk < 0) tc_fail("not in a loop", 0);
            TV("br L", k == 9 ? tc_brk : tc_cnt); tc_next(); tc_want(';');
        } else { tc_expr(); tc_disc(); tc_want(';'); }
    }
    tc_dep--;
}
static int tc_params(void) {                  /* (type name, ...): locals 2.. in order; returns their number */
    int n = 0, k, stars;
    tc_want('(');
    while (tc_tk != ')' && !tc_bad) {
        k = tc_kw();
        if (k < 1 || k > 3) { tc_fail("expected type", 0); return 0; }
        tc_next(); stars = 0; while (tc_tk == 128) { stars++; tc_next(); }
        if (k == 3 && !stars && tc_tk == ')') break;
        if (tc_tk != 2 || tc_scal(k, stars) < 0) { tc_fail("expected name", 0); return 0; }
        tc_local(tc_ts, tc_tl, 5, tc_scal(k, stars), tc_nv); tc_nv++; n++; tc_next();
        if (tc_tk == ',') tc_next(); else break;
    }
    tc_want(')');
    return n;
}
static int tc_lastf;
static void tc_item(void) {
    int k = tc_kw(), stars = 0, ts, tl, i, ty, n, f, hv;
    if (k < 1 || k > 3) { tc_fail("trailing junk", 0); return; }
    tc_next();
    while (tc_tk == 128) { stars++; tc_next(); }
    if (tc_tk != 2) { tc_fail("expected name", 0); return; }
    ts = tc_ts; tl = tc_tl; hv = tc_hv; tc_next();
    if (tc_tk != '(') {                       /* a global */
        if (tc_pass == 2) { tc_p = tc_skip(tc_ts, 1); tc_line = tc_line + tc_sn_; tc_next(); tc_want(';'); return; }
        tc_dclr(k, stars, ts, tl, 1);
        if (tc_tk == ',') { tc_next(); tc_decl(k, 1); } else tc_want(';');
        return;
    }
    ty = tc_scal(k, stars);
    if (ty < 0) { tc_fail("bad type", 0); return; }
    tc_nl = 0; tc_nv = 2; tc_sb = 0;
    n = tc_params();
    if (tc_pass == 1) {
        i = tc_find(iobuf + ts, tl, hv);
        f = i >= 0 && tc_sk[i] == 3 ? tc_sv[i] : ++tc_nf;
        tc_lastf = tc_addg(iobuf + ts, tl, 3, ty, f, n);
        if (tc_tk == ';') tc_next();
        else if (tc_tk == '{') { tc_p = tc_skip(tc_p, 0); tc_line = tc_line + tc_sn_; tc_next(); tc_want('}'); }
        else tc_fail("expected '", '{');
    } else {
        if (tc_tk == ';') { tc_next(); return; }
        i = tc_find(iobuf + ts, tl, hv);
        TV(".func F", tc_sv[i]);
        for (f = n - 1; f >= 0; f--) TV("local.set ", f + 2);
        if (tc_tk != '{') { tc_fail("expected '", '{'); return; }
        tc_stmt();
        if (tc_lt != 6) { tc_const(0); TI("return\n"); }
    }
    tc_nl = 0;
}
static int cmd_tc(void) {
    char *out = 0, *nm = 0;
    int i, nl, e = -1, fd;
    for (i = 2; i < argc; i++) {
        if (i + 1 < argc && seq(argv[i], "-o")) { i++; out = argv[i]; }
        else if (i + 1 < argc && seq(argv[i], "-n")) { i++; nm = argv[i]; }
        else out = argv[i];
    }
    if (!out) { err("tc", "usage: tc in.c [-n name] -o out.tas", 0); return 1; }
    tc_n = slurp(1);
    if (tc_n < 0) return 1;
    if (tc_n >= PIPECAP) tc_n = PIPECAP - 1;
    iobuf[tc_n] = 0;
    tc_gen++;
    if (!tc_cls['a']) {
        for (i = 'a'; i <= 'z'; i++) tc_cls[i] = 1;
        for (i = 'A'; i <= 'Z'; i++) tc_cls[i] = 1;
        for (i = '0'; i <= '9'; i++) tc_cls[i] = 2;
        tc_cls['_'] = 1;
        for (i = 0; i < 12; i++) tc_stp[(unsigned char)"\n\"'/([{)]};|"[i]] = 1;   /* ends a fast skip (tc_skip) */
        tc_stp[0] = 1;
        for (i = 0; i < 10; i++) tc_cls[(unsigned char)"(){}[];,?:"[i]] = 3;       /* a token by itself */
    }
    tc_on = 0; tc_p = 0; tc_line = 1; tc_bad = 0; tc_lab = 1; tc_ng = 0; tc_nl = 0; tc_nv = 2; tc_sb = 0; tc_dep = 0;
    tc_ram = TMK_RAM; tc_nstr = 0; tc_nf = 0; tc_pass = 1; tc_brk = -1; tc_lastf = -1;
    tc_reg("0int 0char 0void 0if 0else 0while 0for 0return 0break 0continue ", 6);
    tc_reg("1putc 1putchar 1puti 1puts 1print 0getchar 1open 3read 1getc 1close 1strlen 2strcmp 1atoi ", 4);
    TI("call F0\n"); TI("drop\n");
    tc_next();
    if (!tc_tk) tc_fail("syntax", 0);
    while (tc_tk && !tc_bad) tc_item();
    if (!tc_bad) {
        if (nm) { e = tc_find(nm, slen(nm), tc_hash(nm, slen(nm))); if (e >= 0 && tc_sk[e] != 3) e = -1; }
        if (e < 0) { e = tc_find("main", 4, tc_hash("main", 4)); if (e >= 0 && tc_sk[e] != 3) e = -1; }
        if (e < 0) e = tc_lastf;
        if (e < 0) tc_fail("syntax", 0);
        else {
            i = tc_sa[e];
            if (i > 2) tc_fail("bad main", 0);
            if (i) TI("call tmk_argc\n");
            if (i == 2) TI("call tmk_argv\n");
            TV("call F", tc_sv[e]); TI("return\n");
            if (!nm) nm = tc_sn[e];
            nl = nm == tc_sn[e] ? tc_sl[e] : slen(nm);
        }
    }
    if (!tc_bad) {
        tc_pass = 2; tc_p = 0; tc_line = 1; tc_next();
        while (tc_tk && !tc_bad) tc_item();
    }
    if (!tc_bad) {
        TV(".func F", 0); tc_const(tc_ram - TMK_RAM); TI("call tmk_ram\n");
        for (i = 0; i < tc_nstr; i++) { tc_const(tc_st[3 * i]); TI("call tmk_seek\n"); tc_words(tc_st[3 * i + 1], tc_st[3 * i + 2], 0, "call tmk_lit\n", 13); }
        tc_const(0); TI("return\n");
        if (nl < 1 || nl > 15) tc_fail("bad name", 0);
        for (i = 0; i < nl; i++) if (!ISID((unsigned char)nm[i])) tc_fail("bad name", 0);
        if (nl == 4 && tc_same(nm, "post", 4)) tc_fail("reserved name 'post'", 0);
        if (!tc_bad) { TI(".tool "); for (i = 0; i < nl; i++) { tc_ob[tc_on] = nm[i]; tc_on++; } tc_ob[tc_on] = '\n'; tc_on++; }
    }
    if (tc_bad) return 1;
    fd = open(out, M_TRUNC);
    if (fd < 0) { err("tc", "cannot write", out); return 1; }
    write(fd, tc_ob, tc_on);
    close(fd);
    return 0;
}
