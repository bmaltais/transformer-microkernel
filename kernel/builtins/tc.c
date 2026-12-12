/* tmk-builtin: tc */
/* tc <in.c> [-n name] -o <out.tas> | tc <in.c> <out.tas>: Phase 3.6 single-pass Tiny C compiler that runs INSIDE the
 * weights. Reads C from ramfs, emits 'tas' assembly (stack code, recursive descent, no AST) into ramfs. Subset:
 *   int <name>() { ... }          one tool; <name> becomes ".tool <name>" (-n overrides, e.g. for main); "post" reserved
 *   int a; int a = e, b = e;      int locals (function scope, <= 16, zero-initialised), a = e;
 *   + - * / %  == != < <= > >=  unary - !  ( )   decimal ints and chars ('A' '\n' '\t' '\\' '\'' '\0')
 *   if (e) s [else s]   while (e) s   { ... }   return [e];   ;   // and block comments
 *   putc(e); puti(e); puts("..."); (adds \n, like C) print("..."); (no \n); string escapes \n \t \\ \" \0
 * * / % and puti call the kernel exports tmk_mul/tmk_div/tmk_mod/tmk_puti (C semantics, truncating division, x/0 = 0,
 * x%0 = x); all output goes through tmk_putc / putc_fd so control-byte filtering stays intact.
 * Errors: "tc: line N: <reason>" on stderr, exit 1, and the output file is not written.
 * Size notes (every byte of a string literal costs ~3 baked instructions, every hard op a lowered loop): operator
 * tokens are numbered so one precedence level is one range (128 + 8*level), mnemonics share prefixes, no / % / << here. */
#define TC_NV 16
#define TC_OB 1024
static char tc_ob[TC_OB + 16];
static int tc_vs[TC_NV], tc_vl[TC_NV];
static int tc_on, tc_p, tc_n, tc_line, tc_bad, tc_lab, tc_nv, tc_dep, tc_tk, tc_val, tc_ts, tc_tl;
static void tc_put(int c) { if (tc_on < TC_OB) tc_ob[tc_on] = c; tc_on++; }
static void tc_e(const char *s) { while (*s) { tc_put(*s); s++; } }
static void tc_fail(const char *m, int c) {
    if (!tc_bad) { puts_fd(2, "tc: line "); putn_fd(2, tc_line); puts_fd(2, ": "); puts_fd(2, m); if (c) { putc_fd(2, c); putc_fd(2, 39); } putc_fd(2, '\n'); }
    tc_bad = 1; tc_tk = 0;
}
/* m: 0 bare, 1 " <num>", 2 " L<num>", 3 "L<num>:" (label definition) */
static void tc_op(const char *s, int m, int v) {
    if (m == 3) tc_put('L'); else tc_e(s);
    if (m == 1 || m == 2) tc_put(' ');
    if (m == 2) tc_put('L');
    if (m) { if (tc_on < TC_OB) tc_on = tc_on + fmt_int(tc_ob + tc_on, v); else tc_on = TC_OB; }
    if (m == 3) tc_put(':');
    tc_put('\n');
}
static int tc_new(void) { if (tc_lab >= 56) tc_fail("too complex", 0); tc_lab++; return tc_lab - 1; }
static int tc_same(const char *a, const char *b, int n) { while (n) { if (*a != *b) return 0; a++; b++; n--; } return 1; }
static int tc_idc(int c) {   /* ordered range checks: clang's (c | 32) - 'a' trick lowers to a long or-expansion */
    if (c > 'z') return 0;
    if (c >= 'a') return 1;
    if (c == '_') return 1;
    if (c > 'Z') return 0;
    if (c >= 'A') return 1;
    if (c > '9') return 0;
    return c >= '0';
}
static int tc_esc(void) {
    int c = iobuf[tc_p]; tc_p++;
    if (c != '\\') return c;
    c = iobuf[tc_p];
    if (c) tc_p++;
    if (c == 'n') return 10;
    if (c == 't') return 9;
    if (c == '0') return 0;
    return c;
}
static void tc_next(void) {
    int c, d;
    tc_tk = 0;
    if (tc_bad) return;
    while (1) {
        c = iobuf[tc_p]; d = iobuf[tc_p + 1];
        if (c == '\n') tc_line++;
        if (c == '\n' || c == ' ' || c == '\t' || c == '\r') { tc_p++; continue; }
        if (c == '/' && d == '/') { while (iobuf[tc_p] && iobuf[tc_p] != '\n') tc_p++; continue; }
        if (c == '/' && d == '*') {
            tc_p = tc_p + 2;
            while (iobuf[tc_p] && !(iobuf[tc_p] == '*' && iobuf[tc_p + 1] == '/')) { if (iobuf[tc_p] == '\n') tc_line++; tc_p++; }
            if (!iobuf[tc_p]) { tc_fail("unclosed", 0); return; }
            tc_p = tc_p + 2; continue;
        }
        break;
    }
    if (!c) return;
    tc_ts = tc_p;
    if (tc_idc(c)) {
        while (tc_idc(iobuf[tc_p])) tc_p++;
        tc_tl = tc_p - tc_ts; tc_tk = 2;
        if (c > '9') return;
        tc_val = 0; tc_tk = 1;          /* decimal literal: digits only, then no identifier character */
        for (d = tc_ts; d < tc_p; d++) {
            c = iobuf[d] - '0';
            if (c < 0 || c > 9) { tc_fail("bad literal", 0); return; }
            if (tc_val > 214748364 || (tc_val == 214748364 && c > 7)) { tc_fail("overflow", 0); return; }
            int t = tc_val + tc_val, t8 = t + t; t8 = t8 + t8; tc_val = t8 + t + c;
        }
        return;
    }
    tc_p++;
    if (c == 39) {
        if (d == 39 || d == '\n' || !d) { tc_fail("bad literal", 0); return; }
        tc_val = tc_esc();
        if (iobuf[tc_p] != 39) { tc_fail("bad literal", 0); return; }
        tc_p++; tc_tk = 1; return;
    }
    if (c == '"') {
        tc_ts = tc_p;
        while (1) { c = iobuf[tc_p]; if (c == '"' || c == '\n' || !c) break; if (c == '\\' && iobuf[tc_p + 1]) tc_p++; tc_p++; }
        if (c != '"') { tc_fail("unclosed", 0); return; }
        tc_tl = tc_p - tc_ts; tc_p++; tc_tk = 3; return;
    }
    /* binary operators: * / % = 128..130, + - = 136..137, < > <= >= = 144..147, == != = 152..153 */
    tc_tk = c;
    if (c == '*') tc_tk = 128; if (c == '/') tc_tk = 129; if (c == '%') tc_tk = 130;
    if (c == '+') tc_tk = 136; if (c == '-') tc_tk = 137;
    if (c == '<') tc_tk = 144; if (c == '>') tc_tk = 145;
    if (d == '=') {
        if (c == '<' || c == '>') tc_tk = tc_tk + 2;
        if (c == '=') tc_tk = 152; if (c == '!') tc_tk = 153;
        if (tc_tk > 143) tc_p++;
    }
}
static int tc_is(const char *k) { return tc_tk == 2 && tc_same(iobuf + tc_ts, k, tc_tl) && k[tc_tl] == 0; }
static void tc_want(int c) { if (tc_tk == c) tc_next(); else tc_fail("expected '", c); }
static int tc_var(int def) {
    int i;
    if (tc_tl > 15) { tc_fail("bad name", 0); return 1; }
    for (i = 0; i < tc_nv; i++) if (tc_vl[i] == tc_tl && tc_same(iobuf + tc_vs[i], iobuf + tc_ts, tc_tl)) {
        if (def) tc_fail("duplicate variable", 0);
        return i + 1;
    }
    if (!def) { tc_fail("undefined variable", 0); return 1; }
    if (tc_nv >= TC_NV) { tc_fail("too many locals", 0); return 1; }
    tc_vs[tc_nv] = tc_ts; tc_vl[tc_nv] = tc_tl; tc_nv++;
    return tc_nv;
}
static void tc_bin(int lo);
static void tc_prim(void) {
    tc_dep++;
    if (tc_dep > 40) tc_fail("too complex", 0);
    if (tc_tk == 1) { tc_op("i32.const", 1, tc_val); tc_next(); }
    else if (tc_tk == 2) { tc_op("local.get", 1, tc_var(0)); tc_next(); }
    else if (tc_tk == '(') { tc_next(); tc_bin(152); tc_want(')'); }
    else if (tc_tk == 137) { tc_next(); tc_op("i32.const", 1, 0); tc_prim(); tc_op("i32.sub", 0, 0); }
    else if (tc_tk == '!') { tc_next(); tc_prim(); tc_op("i32.eqz", 0, 0); }
    else tc_fail("syntax", 0);
    tc_dep--;
}
/* precedence climbing: level lo accepts operator tokens lo..lo+3, operands are level lo-8 (below 128: primary) */
static void tc_bin(int lo) {
    if (lo < 128) { tc_prim(); return; }
    tc_bin(lo - 8);
    while (tc_tk >= lo && tc_tk < lo + 4) {
        int o = tc_tk;
        tc_next(); tc_bin(lo - 8);
        if (o < 136) { tc_e("call tmk_"); tc_e(o == 128 ? "mul" : o == 129 ? "div" : "mod"); }
        else {
            tc_e("i32.");
            if (o < 144) tc_e(o == 136 ? "add" : "sub");
            else if (o < 152) { tc_put(o == 144 || o == 146 ? 'l' : 'g'); tc_put(o < 146 ? 't' : 'e'); tc_e("_s"); }
            else tc_e(o == 152 ? "eq" : "ne");
        }
        tc_put('\n');
    }
}
static void tc_str(int nl) {
    tc_next(); tc_want('(');
    if (tc_tk != 3) { tc_fail("expected string", 0); return; }
    int save = tc_p, end = tc_ts + tc_tl;
    tc_p = tc_ts;
    while (tc_p < end) { tc_op("i32.const", 1, tc_esc()); tc_op("call tmk_putc", 0, 0); }
    tc_p = save;
    if (nl) { tc_op("i32.const", 1, 10); tc_op("call tmk_putc", 0, 0); }
    tc_next(); tc_want(')'); tc_want(';');
}
static void tc_cond(int l) { tc_next(); tc_want('('); tc_bin(152); tc_want(')'); tc_op("i32.eqz", 0, 0); tc_op("br_if", 2, l); }
static void tc_stmt(void) {
    if (tc_bad) return;
    tc_dep++;
    if (tc_dep > 40) tc_fail("too complex", 0);
    if (tc_tk == '{') {
        tc_next();
        while (tc_tk && tc_tk != '}') tc_stmt();
        tc_want('}');
    } else if (tc_is("int")) {
        do {
            tc_next();
            if (tc_tk != 2) { tc_fail("expected name", 0); break; }
            int v = tc_var(1);
            tc_next();
            if (tc_tk == '=') { tc_next(); tc_bin(152); } else tc_op("i32.const", 1, 0);
            tc_op("local.set", 1, v);
        } while (tc_tk == ',');
        tc_want(';');
    } else if (tc_is("if")) {
        int a = tc_new();
        tc_cond(a);
        tc_stmt();
        if (tc_is("else")) { int b = tc_new(); tc_op("br", 2, b); tc_op(0, 3, a); tc_next(); tc_stmt(); a = b; }
        tc_op(0, 3, a);
    } else if (tc_is("while")) {
        int top = tc_new(), end = tc_new();
        tc_op(0, 3, top);
        tc_cond(end);
        tc_stmt();
        tc_op("br", 2, top); tc_op(0, 3, end);
    } else if (tc_is("return")) {
        tc_next();
        if (tc_tk == ';') tc_op("i32.const", 1, 0); else tc_bin(152);
        tc_op("return", 0, 0); tc_want(';');
    } else if (tc_is("putc") || tc_is("puti")) {
        int i = tc_is("puti");
        tc_next(); tc_want('('); tc_bin(152); tc_want(')'); tc_want(';');
        tc_op(i ? "call tmk_puti" : "call tmk_putc", 0, 0);
    } else if (tc_is("puts")) tc_str(1);
    else if (tc_is("print")) tc_str(0);
    else if (tc_tk == 2) {
        int v = tc_var(0);
        tc_next(); tc_want('='); tc_bin(152); tc_op("local.set", 1, v); tc_want(';');
    } else tc_want(';');
    tc_dep--;
}
static int cmd_tc(void) {
    char *out = 0, *nm = 0;
    int i, nl;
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
    tc_on = 0; tc_p = 0; tc_line = 1; tc_bad = 0; tc_lab = 0; tc_nv = 0; tc_dep = 0;
    tc_next();
    if (!tc_is("int")) tc_fail("syntax", 0);
    tc_next();
    if (tc_tk != 2) tc_fail("expected name", 0);
    if (!nm) nm = iobuf + tc_ts;
    nl = nm == iobuf + tc_ts ? tc_tl : slen(nm);
    tc_next(); tc_want('(');
    if (tc_is("void")) tc_next();
    tc_want(')');
    if (!tc_bad) {
        if (nl < 1 || nl > 15) tc_fail("bad name", 0);
        for (i = 0; i < nl; i++) if (!tc_idc(nm[i])) tc_fail("bad name", 0);
        if (nl == 4 && tc_same(nm, "post", 4)) tc_fail("reserved name 'post'", 0);
        tc_e(".tool ");
        for (i = 0; i < nl; i++) tc_put(nm[i]);
        tc_put('\n');
    }
    if (tc_tk != '{') tc_want('{');
    tc_stmt();
    if (tc_tk) tc_fail("trailing junk", 0);
    tc_op("i32.const", 1, 0); tc_op("return", 0, 0);
    if (tc_on >= TC_OB) tc_fail("too complex", 0);
    if (tc_bad) return 1;
    int fd = open(out, M_TRUNC);
    if (fd < 0) { err("tc", "cannot write", out); return 1; }
    write(fd, tc_ob, tc_on);
    close(fd);
    return 0;
}
