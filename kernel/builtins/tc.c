/* tmk-builtin: tc */
/* tc <in.c> [-n name] -o <out.tas> | tc <in.c> <out.tas>: Phase 3.6 single-pass Tiny C compiler that runs INSIDE the
 * weights. Reads C from ramfs, emits 'tas' assembly (stack code, recursive descent, no AST) into ramfs. Subset:
 *   int <name>() { ... }          one tool; <name> becomes ".tool <name>" (-n overrides, e.g. for main); "post" reserved
 *   int a; int a = e, b = e;      int locals (function scope, <= 16, zero-initialised), a = e;
 *   + - * / %  == != < <= > >=  unary - !  ( )   ints (decimal, 0x hex) and chars ('A' '\n' '\t' '\\' '\'' '\0')
 *   if (e) s [else s]   while (e) s   { ... }   return [e];   ;   // and block comments
 *   putc(e); puti(e); puts("..."); (adds \n, like C) print("..."); (no \n); string escapes \n \t \\ \" \0
 * * / % and puti call the kernel exports tmk_mul/tmk_div/tmk_mod/tmk_puti (C semantics, truncating division, x/0 = 0,
 * x%0 = x); all output goes through tmk_putc / putc_fd so control-byte filtering stays intact.
 * Errors: "tc: line N: <reason>" on stderr, exit 1, and the output file is not written. */
#define TC_NV 16
#define TC_OB 1024
static char tc_ob[TC_OB];
static char tc_v[TC_NV][16];
static int tc_on, tc_p, tc_n, tc_line, tc_bad, tc_lab, tc_nv, tc_dep, tc_tk, tc_val, tc_ts, tc_tl;
static void tc_e(const char *s) { while (*s) { if (tc_on < TC_OB) tc_ob[tc_on] = *s; tc_on++; s++; } }
static void tc_num(int v) {
    char b[12]; int i = 0; unsigned u = v;
    if (v < 0) { tc_e("-"); u = 0u - u; }
    do { u = tmk_udiv(u, 10); b[i] = '0' + dm_r; i++; } while (u);
    while (i) { i--; if (tc_on < TC_OB) tc_ob[tc_on] = b[i]; tc_on++; }
}
static void tc_fail(const char *m) {
    if (!tc_bad) { puts_fd(2, "tc: line "); putn_fd(2, tc_line); puts_fd(2, ": "); puts_fd(2, m); putc_fd(2, '\n'); }
    tc_bad = 1; tc_tk = 0;
}
static void tc_op(const char *s) { tc_e(s); tc_e("\n"); }
static void tc_opn(const char *s, int v) { tc_e(s); tc_e(" "); tc_num(v); tc_e("\n"); }
static void tc_opl(const char *s, int l) { tc_e(s); tc_e(" L"); tc_num(l); tc_e("\n"); }
static void tc_def(int l) { tc_e("L"); tc_num(l); tc_e(":\n"); }
static int tc_new(void) { if (tc_lab >= 48) tc_fail("too many labels"); tc_lab++; return tc_lab - 1; }
static int tc_c(int k) { return tc_p + k < tc_n ? iobuf[tc_p + k] : 0; }
static int tc_esc(void) {
    int c = tc_c(0); tc_p++;
    if (c != '\\') return c;
    c = tc_c(0); tc_p++;
    if (c == 'n') return 10;
    if (c == 't') return 9;
    if (c == '0') return 0;
    return c;
}
static void tc_next(void) {
    int c;
    tc_tk = 0;
    if (tc_bad) return;
    while (tc_p < tc_n) {
        c = iobuf[tc_p];
        if (c == '\n') { tc_line++; tc_p++; continue; }
        if (c == ' ' || c == '\t' || c == '\r') { tc_p++; continue; }
        if (c == '/' && tc_c(1) == '/') { while (tc_p < tc_n && iobuf[tc_p] != '\n') tc_p++; continue; }
        if (c == '/' && tc_c(1) == '*') {
            tc_p = tc_p + 2;
            while (tc_p < tc_n) { if (iobuf[tc_p] == '*' && tc_c(1) == '/') break; if (iobuf[tc_p] == '\n') tc_line++; tc_p++; }
            if (tc_p >= tc_n) { tc_fail("unclosed comment"); return; }
            tc_p = tc_p + 2; continue;
        }
        break;
    }
    if (tc_p >= tc_n) return;
    c = iobuf[tc_p]; tc_ts = tc_p;
    if (c >= '0' && c <= '9') {
        int v = 0, d;
        tc_tk = 1;
        if (c == '0' && (tc_c(1) == 'x' || tc_c(1) == 'X')) {
            tc_p = tc_p + 2;
            while (1) {
                c = tc_c(0);
                if (c >= '0' && c <= '9') d = c - '0'; else if (c >= 'a' && c <= 'f') d = c - 87; else if (c >= 'A' && c <= 'F') d = c - 55; else break;
                if (v >= 0x8000000) { tc_fail("overflow"); return; }
                v = v + v; v = v + v; v = v + v; v = v + v; v = v + d; tc_p++;
            }
        } else {
            while (1) {
                c = tc_c(0);
                if (c < '0' || c > '9') break;
                d = c - '0';
                if (v > 214748364 || (v == 214748364 && d > 7)) { tc_fail("overflow"); return; }
                int t = v + v, t8 = t + t; t8 = t8 + t8; v = t8 + t + d; tc_p++;
            }
        }
        c = tc_c(0);
        if (c == '_' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) { tc_fail("bad number"); return; }
        tc_val = v; return;
    }
    if (c == '_' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) {
        while (1) { c = tc_c(0); if (c == '_' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) tc_p++; else break; }
        tc_tl = tc_p - tc_ts; tc_tk = 2; return;
    }
    if (c == 39) {
        tc_p++;
        if (tc_c(0) == 39 || tc_c(0) == '\n' || tc_p >= tc_n) { tc_fail("bad char literal"); return; }
        tc_val = tc_esc();
        if (tc_c(0) != 39) { tc_fail("bad char literal"); return; }
        tc_p++; tc_tk = 1; return;
    }
    if (c == '"') {
        tc_p++; tc_ts = tc_p;
        while (tc_p < tc_n) { c = iobuf[tc_p]; if (c == '"' || c == '\n') break; if (c == '\\') tc_p++; tc_p++; }
        if (tc_c(0) != '"') { tc_fail("unclosed string"); return; }
        tc_tl = tc_p - tc_ts; tc_p++; tc_tk = 3; return;
    }
    tc_p++; tc_tk = c;
    if (tc_c(0) == '=') {
        if (c == '=') tc_tk = 'E'; else if (c == '!') tc_tk = 'N'; else if (c == '<') tc_tk = 'L'; else if (c == '>') tc_tk = 'G';
        if (tc_tk != c) tc_p++;
    }
}
static int tc_is(const char *k) {
    int i = 0;
    if (tc_tk != 2) return 0;
    while (i < tc_tl) { if (iobuf[tc_ts + i] != k[i]) return 0; i++; }
    return k[i] == 0;
}
static void tc_want(int c) {
    if (tc_tk == c) { tc_next(); return; }
    if (c == ';') tc_fail("expected ';'"); else if (c == ')') tc_fail("expected ')'"); else if (c == '(') tc_fail("expected '('");
    else if (c == '}') tc_fail("expected '}'"); else tc_fail("syntax");
}
static int tc_var(int def) {
    int i, k;
    if (tc_tl >= 16) { tc_fail("name too long"); return 1; }
    for (i = 0; i < tc_nv; i++) {
        for (k = 0; k < tc_tl; k++) if (tc_v[i][k] != iobuf[tc_ts + k]) break;
        if (k == tc_tl && tc_v[i][k] == 0) { if (def) tc_fail("duplicate variable"); return i + 1; }
    }
    if (!def) { tc_fail("undefined variable"); return 1; }
    if (tc_nv >= TC_NV) { tc_fail("too many locals"); return 1; }
    for (k = 0; k < tc_tl; k++) tc_v[tc_nv][k] = iobuf[tc_ts + k];
    tc_v[tc_nv][tc_tl] = 0; tc_nv++;
    return tc_nv;
}
static void tc_expr(void);
static void tc_prim(void) {
    tc_dep++;
    if (tc_dep > 40) tc_fail("too deep");
    if (tc_tk == 1) { tc_opn("i32.const", tc_val); tc_next(); }
    else if (tc_tk == 2) { int v = tc_var(0); tc_opn("local.get", v); tc_next(); }
    else if (tc_tk == '(') { tc_next(); tc_expr(); tc_want(')'); }
    else if (tc_tk == '-') { tc_next(); tc_op("i32.const 0"); tc_prim(); tc_op("i32.sub"); }
    else if (tc_tk == '!') { tc_next(); tc_prim(); tc_op("i32.eqz"); }
    else tc_fail("syntax");
    tc_dep--;
}
static void tc_mul(void) {
    tc_prim();
    while (tc_tk == '*' || tc_tk == '/' || tc_tk == '%') {
        int o = tc_tk; tc_next(); tc_prim();
        tc_op(o == '*' ? "call tmk_mul" : o == '/' ? "call tmk_div" : "call tmk_mod");
    }
}
static void tc_add(void) {
    tc_mul();
    while (tc_tk == '+' || tc_tk == '-') { int o = tc_tk; tc_next(); tc_mul(); tc_op(o == '+' ? "i32.add" : "i32.sub"); }
}
static void tc_rel(void) {
    tc_add();
    while (tc_tk == '<' || tc_tk == '>' || tc_tk == 'L' || tc_tk == 'G') {
        int o = tc_tk; tc_next(); tc_add();
        tc_op(o == '<' ? "i32.lt_s" : o == '>' ? "i32.gt_s" : o == 'L' ? "i32.le_s" : "i32.ge_s");
    }
}
static void tc_expr(void) {
    tc_rel();
    while (tc_tk == 'E' || tc_tk == 'N') { int o = tc_tk; tc_next(); tc_rel(); tc_op(o == 'E' ? "i32.eq" : "i32.ne"); }
}
static void tc_str(int nl) {
    tc_next(); tc_want('(');
    if (tc_tk != 3) { tc_fail("expected string"); return; }
    int save = tc_p, end = tc_ts + tc_tl;
    tc_p = tc_ts;
    while (tc_p < end) { tc_opn("i32.const", tc_esc()); tc_op("call tmk_putc"); }
    tc_p = save;
    if (nl) { tc_op("i32.const 10"); tc_op("call tmk_putc"); }
    tc_next(); tc_want(')'); tc_want(';');
}
static void tc_stmt(void) {
    if (tc_bad) return;
    tc_dep++;
    if (tc_dep > 40) tc_fail("too deep");
    if (tc_tk == '{') {
        tc_next();
        while (tc_tk && tc_tk != '}') tc_stmt();
        if (tc_tk != '}') tc_fail("expected '}'"); else tc_next();
    } else if (tc_is("int")) {
        tc_next();
        while (!tc_bad) {
            if (tc_tk != 2) { tc_fail("expected name"); break; }
            int v = tc_var(1);
            tc_next();
            if (tc_tk == '=') { tc_next(); tc_expr(); } else tc_op("i32.const 0");
            tc_opn("local.set", v);
            if (tc_tk != ',') break;
            tc_next();
        }
        tc_want(';');
    } else if (tc_is("if")) {
        int a = tc_new();
        tc_next(); tc_want('('); tc_expr(); tc_want(')');
        tc_op("i32.eqz"); tc_opl("br_if", a);
        tc_stmt();
        if (tc_is("else")) { int b = tc_new(); tc_opl("br", b); tc_def(a); tc_next(); tc_stmt(); tc_def(b); }
        else tc_def(a);
    } else if (tc_is("while")) {
        int top = tc_new(), end = tc_new();
        tc_def(top);
        tc_next(); tc_want('('); tc_expr(); tc_want(')');
        tc_op("i32.eqz"); tc_opl("br_if", end);
        tc_stmt();
        tc_opl("br", top); tc_def(end);
    } else if (tc_is("return")) {
        tc_next();
        if (tc_tk == ';') tc_op("i32.const 0"); else tc_expr();
        tc_op("return"); tc_want(';');
    } else if (tc_is("putc") || tc_is("puti")) {
        int i = tc_is("puti");
        tc_next(); tc_want('('); tc_expr(); tc_want(')'); tc_want(';');
        tc_op(i ? "call tmk_puti" : "call tmk_putc");
    } else if (tc_is("puts")) tc_str(1);
    else if (tc_is("print")) tc_str(0);
    else if (tc_tk == 2) {
        int v = tc_var(0);
        tc_next();
        if (tc_tk != '=') tc_fail("expected '='"); else { tc_next(); tc_expr(); tc_opn("local.set", v); tc_want(';'); }
    } else if (tc_tk == ';') tc_next();
    else tc_fail("syntax");
    tc_dep--;
}
static int cmd_tc(void) {
    char *in = 0, *out = 0, *name = 0;
    int i, k, nl;
    for (i = 1; i < argc; i++) {
        if (seq(argv[i], "-o") && i + 1 < argc) { i++; out = argv[i]; }
        else if (seq(argv[i], "-n") && i + 1 < argc) { i++; name = argv[i]; }
        else if (!in) in = argv[i];
        else if (!out) out = argv[i];
        else in = 0;
    }
    if (!in || !out) { err("tc", "usage: tc in.c [-n name] -o out.tas", 0); return 1; }
    argv[1] = in;
    tc_n = slurp(1);
    if (tc_n < 0) return 1;
    tc_on = 0; tc_p = 0; tc_line = 1; tc_bad = 0; tc_lab = 0; tc_nv = 0; tc_dep = 0;
    tc_next();
    if (!tc_is("int")) tc_fail("expected 'int name()'");
    tc_next();
    if (tc_tk != 2) tc_fail("expected 'int name()'");
    int ns = tc_ts; nl = tc_tl;
    tc_next(); tc_want('(');
    if (tc_is("void")) tc_next();
    tc_want(')');
    if (name) { nl = slen(name); }
    if (!tc_bad) {
        const char *nm = name ? name : iobuf + ns;
        if (nl < 1 || nl > 15) tc_fail("bad tool name");
        for (k = 0; k < nl; k++) { int c = nm[k]; if (!(c == '_' || c == '-' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'))) tc_fail("bad tool name"); }
        if (nl == 4 && nm[0] == 'p' && nm[1] == 'o' && nm[2] == 's' && nm[3] == 't') tc_fail("reserved name 'post'");
        tc_e(".tool ");
        for (k = 0; k < nl; k++) if (tc_on < TC_OB) { tc_ob[tc_on] = nm[k]; tc_on++; }
        tc_e("\n");
    }
    if (tc_tk != '{' && !tc_bad) tc_fail("expected '{'");
    tc_stmt();
    if (tc_tk && !tc_bad) tc_fail("trailing junk");
    tc_op("i32.const 0"); tc_op("return");
    if (tc_on > TC_OB && !tc_bad) tc_fail("output too large");
    if (tc_bad) return 1;
    int fd = open(out, M_TRUNC);
    if (fd < 0) { err("tc", "cannot write", out); return 1; }
    write(fd, tc_ob, tc_on);
    close(fd);
    return 0;
}
