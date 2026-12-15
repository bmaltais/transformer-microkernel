/* tmk-builtin: json */
/* json FILE PATH...: FILE is a path, or - for standard input. PATH is "." (the whole value) or parts joined by ".": a part of digits indexes an array
 * (0-based), any part of an object is a key. One line out for each PATH, in order: a string decoded to UTF-8 (a control byte prints as a space), a number or
 * a word as written, an object or an array as compact JSON. Exit 0 when every PATH is found, 1 when one is missing (an empty line), 2 for bad JSON
 * ("json: bad JSON at byte N", N counted from 0), nesting over 64 (said as bad JSON at the 65th bracket), input of 131,072 bytes or more (the limit of `slurp`), more than 8 paths, a path over 200 bytes or 32
 * parts, or a usage error.
 * One pass, no tree: js_check reads the text once, from end to end, checks it, and on the way notes where the value of each PATH starts. A container
 * that no PATH enters costs only the check. For a container on the way of some PATHs (js_ls: which of them are alive in it, js_cur: where each is in
 * its parts) every key or index is matched against their next part, and a PATH that found its key leaves the list. What is printed comes after the check, so bad JSON prints nothing. js_ws,
 * js_string, js_emit and js_check are for the `app` builtin to reuse, only on text that js_check accepted (js_string steps past the NUL of a string that never closes, js_emit never stops on a container that does not). Scratch is the tc output buffer (TC_OB_AT, free
 * outside `tc`, which starts it afresh); the statics are small. */
#define JS_DEPTH 64
#define JS_PATHS 8
#define JS_PATHCAP 200
#define JS_PARTS 32
#define JS_KEYCAP 208
#define js_ob hi(TC_OB_AT)
#define js_cur ((const char **)hi(TC_OB_AT))      /* [JS_PARTS][JS_PATHS]: where a PATH is in its parts, in the container of that depth (the output's room, free until js_check is over) */
#define js_num ((int *)hi(TC_OB_AT + 1024))       /* [JS_PARTS][JS_PATHS]: that part as an array index (-1 when it is not one) */
static const char *js_base;       /* the start of the text js_check reads: an offset is p - js_base */
static int js_bad;                /* js_check: the offset of the first byte that does not belong */
static int js_n;                  /* js_string: the bytes the decoded text needs (it wrote at most cap of them) */
static char js_stk[JS_DEPTH];     /* js_check: the closing bracket each open container waits for */
static char js_kb[JS_KEYCAP];     /* js_member: a key with escapes, decoded */
static int js_np;                 /* the PATHs, and for each where its value starts (0: not found) */
static const char *js_pa[JS_PATHS];
static const char *js_hit[JS_PATHS];
static char js_pe[JS_PATHS];      /* PATHs whose value is the one that starts next */
static int js_pn;                 /* how many */
static int js_cn;                 /* PATHs that go on into the value that starts next */
static char js_ls[(JS_PARTS + 1) * JS_PATHS];   /* [depth]: the PATHs alive in the container of that depth (a PATH leaves when its key is found) */
static int js_na[JS_DEPTH + 1];   /* how many are alive in the container of that depth */
static int js_ix[JS_DEPTH + 1];   /* the element an array is at */
static const char *js_ks, *js_ke; /* js_chk_key: the key's bytes between the quotes, and whether it has an escape */
static int js_esc;

/* Blanks are a space, \n, \t, \r. Spaces first and alone: clang turns a test of several such bytes into a bit test with a shift by the byte (a loop here), so
 * each rarer one is tested behind a barrier. JS_WS steps over none in line. */
static const char *js_ws(const char *p) {
    int c = byte_at(p);
    while (1) {
        while (c == ' ') { p++; c = byte_at(p); }
        if (c > ' ') return p;
        if (c != '\n') { __asm__("" : "+r"(c)); if (c != '\t') { __asm__("" : "+r"(c)); if (c != '\r') return p; } }
        p++; c = byte_at(p);
    }
}
#define JS_WS(p) if (byte_at(p) <= ' ') p = js_ws(p)
/* the end of the string whose opening quote is at p (the NUL when it never closes). A byte above a backslash (most of a string) is only stepped over. */
static const char *js_strend(const char *p) {
    int c;
    p++;
    while (1) {
        c = byte_at(p);
        if (c > '\\') { p++; continue; }
        if (c == '"') return p + 1;
        if (c == 0) return p;
        if (c == '\\') { p++; if (byte_at(p) == 0) return p; }
        p++;
    }
}
/* b f n r t: the escapes of a control byte. Each test behind a barrier: clang folds the chain into a bit test with a shift by the byte (a loop here). */
static int js_ctlesc(int c) {
    if (c == 'n') return 1;
    __asm__("" : "+r"(c));
    if (c == 't') return 1;
    __asm__("" : "+r"(c));
    if (c == 'r') return 1;
    __asm__("" : "+r"(c));
    if (c == 'b') return 1;
    __asm__("" : "+r"(c));
    return c == 'f';
}
static int js_hv(int c) {
    if (c > 'f') return -1;
    if (c >= 'a') return c - 87;
    if (c > 'F') return -1;
    if (c >= 'A') return c - 55;
    if (c > '9') return -1;
    if (c >= '0') return c - '0';
    return -1;
}
/* the four hex digits at p as a number, -1 when one is not */
static int js_u4(const char *p) {
    int i, v = 0, h;
    for (i = 0; i < 4; i++) { h = js_hv(byte_at(p + i)); if (h < 0) return -1; v = (v << 4) + h; }
    return v;
}
#ifdef TMK_LANE
/* the lane kernel (build-out/lane) keeps a newline, a tab and a carriage return in a text, for the app engine: the output of a command is in its state (a CRLF too, as python's json keeps it). The base prints them as spaces. */
static int js_keep(int c) { if (c == 10) return 1; __asm__("" : "+r"(c)); if (c == 9) return 1; __asm__("" : "+r"(c)); return c == 13; }
static int js_ctlkeep(int e) { if (e == 'n') return 10; __asm__("" : "+r"(e)); if (e == 't') return 9; __asm__("" : "+r"(e)); return e == 'r' ? 13 : ' '; }
#else
#define js_keep(c) 0
#define js_ctlkeep(e) ' '
#endif
static void js_put(char *dst, int cap, int c) { if (js_n < cap) dst[js_n] = c; js_n++; }
/* The string whose opening quote is at p, escapes decoded to UTF-8 (a lone surrogate is U+FFFD), a control byte as a space, into dst (at most cap
 * bytes). js_n is the decoded size; returns the end of the string. */
static const char *js_string(const char *p, char *dst, int cap) {
    int c, e, cp, lo;
    js_n = 0;
    p++;
    while (1) {
        c = byte_at(p);
        if (c == '"') return p + 1;
        if (c == 0) return p;
        p++;
        if (c == '\\') {
            e = byte_at(p); p++;
            c = e;
            if (js_ctlesc(e)) c = js_ctlkeep(e);
            if (e == 'u') {
                cp = js_u4(p); p = p + 4;
                if (cp >= 0xD800 && cp < 0xE000) {
                    lo = -1;
                    if (cp < 0xDC00 && byte_at(p) == '\\' && byte_at(p + 1) == 'u') lo = js_u4(p + 2);
                    if (lo >= 0xDC00 && lo < 0xE000) { cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00); p = p + 6; }
                    else cp = 0xFFFD;
                }
                if ((cp < 32 || cp == 127) && !js_keep(cp)) cp = ' ';
                if (cp < 0x80) js_put(dst, cap, cp);
                else if (cp < 0x800) { js_put(dst, cap, 0xC0 | (cp >> 6)); js_put(dst, cap, 0x80 | (cp & 63)); }
                else if (cp < 0x10000) { js_put(dst, cap, 0xE0 | (cp >> 12)); js_put(dst, cap, 0x80 | ((cp >> 6) & 63)); js_put(dst, cap, 0x80 | (cp & 63)); }
                else { js_put(dst, cap, 0xF0 | (cp >> 18)); js_put(dst, cap, 0x80 | ((cp >> 12) & 63)); js_put(dst, cap, 0x80 | ((cp >> 6) & 63)); js_put(dst, cap, 0x80 | (cp & 63)); }
                continue;
            }
        }
        if ((c < 32 || c == 127) && !js_keep(c)) c = ' ';
        js_put(dst, cap, c);
    }
}
/* ---- the check: the whole text is one JSON value and nothing else, nesting at most JS_DEPTH. A control byte inside a string is allowed (it prints as a
 * space); NUL never is. */
static const char *js_no(const char *p) { js_bad = p - js_base; return 0; }
static const char *js_chk_str(const char *p) {
    int c, i;
    p++;
    js_esc = 0;
    while (1) {
        c = byte_at(p);
        if (c > '\\') { p++; continue; }
        if (c == 0) return js_no(p);
        if (c == '"') return p + 1;
        p++;
        if (c != '\\') { if (c < ' ') js_esc = 1; continue; }     /* a raw control byte in a key is compared as a space, like an escaped one (DEL is not) */
        js_esc = 1;
        c = byte_at(p);
        if (c == 'u') { for (i = 1; i < 5; i++) if (js_hv(byte_at(p + i)) < 0) return js_no(p + i); p = p + 5; continue; }
        if (c == '"' || c == '\\' || c == '/' || js_ctlesc(c)) { p++; continue; }
        return js_no(p);
    }
}
/* a number: -? (0 | 1-9 digits) (. digits)? ((e|E) (+|-)? digits)?. The byte after the digits is in c. */
static const char *js_digits(const char *p) {
    int c = byte_at(p);
    if (c < '0' || c > '9') return js_no(p);
    while (c >= '0' && c <= '9') { p++; c = byte_at(p); }
    return p;
}
static const char *js_chk_num(const char *p) {
    int c = byte_at(p);
    if (c == '-') { p++; c = byte_at(p); }
    if (c < '0' || c > '9') return js_no(p);
    p++;
    c = byte_at(p);
    if (byte_at(p - 1) != '0') { while (c >= '0' && c <= '9') { p++; c = byte_at(p); } }
    if (c == '.') { p = js_digits(p + 1); if (!p) return 0; c = byte_at(p); }
    if (c > '9') {                   /* e and E apart: clang folds the pair into one masked compare (and -33: 245 tokens) */
        if (c != 'e') { __asm__("" : "+r"(c)); if (c != 'E') return p; }
        p++; c = byte_at(p);
        if (c == '+' || c == '-') p++;
        p = js_digits(p);
    }
    return p;
}
static const char *js_chk_lit(const char *p, const char *w) {
    while (*w) { if (byte_at(p) != byte_at(w)) return js_no(p); p++; w++; }
    return p;
}
/* an object's key and its colon: the start of the value, or 0 */
static const char *js_chk_key(const char *p) {
    JS_WS(p);
    if (byte_at(p) != '"') return js_no(p);
    js_ks = p + 1;
    p = js_chk_str(p);
    if (!p) return 0;
    js_ke = p - 1;
    JS_WS(p);
    if (byte_at(p) != ':') return js_no(p);
    return p + 1;
}

/* ---- the PATHs on the way. A part (at a, ending at a '.' or the NUL) equals the n bytes at k. */
static int js_peq(const char *a, const char *k, int n) {
    int i = 0, c;
    while (1) {
        c = byte_at(a + i);
        if (i == n) return c == 0 || c == '.';
        if (c != byte_at(k + i)) return 0;
        if (c == '.') return 0;
        i++;
    }
}
/* A member of the container of depth k begins: the key js_ks..js_ke, or element ix of an array. Each PATH alive there that it names leaves the list (the
 * first of equal keys wins; an index passes once) and either ends here (js_pe, taken at the value's start) or goes on into the value (the list of depth
 * k + 1, js_cn of them). */
static void js_member(int k, int arr, int ix) {
    int j = 0, i, kn = 0, nn = 0;
    const char *kp = js_ks, *a, *e;
    char *ls = js_ls + k * JS_PATHS, *nx = ls + JS_PATHS;
    js_cn = 0;
    if (!arr) {
        kn = js_ke - js_ks;
        if (js_esc) { js_string(js_ks - 1, js_kb, JS_KEYCAP); kn = js_n; kp = js_kb; }
        if (kn > JS_PATHCAP) return;
    }
    while (j < js_na[k]) {
        i = ls[j];
        a = js_cur[k * JS_PATHS + i];
        if (arr) { if (js_num[k * JS_PATHS + i] != ix) { j++; continue; } }
        else { if (!js_peq(a, kp, kn)) { j++; continue; } }
        js_na[k]--;
        ls[j] = ls[js_na[k]];
        e = a;
        while (*e) { if (*e == '.') break; e++; }
        if (*e == 0) { js_pe[i] = 1; js_pn++; }
        else { nx[nn] = i; nn++; js_cur[(k + 1) * JS_PATHS + i] = e + 1; }
    }
    js_cn = nn;
}
/* an array of depth k that PATHs are alive in: their parts as indexes, and the count starts */
static void js_arr(int k) {
    int j, i, n, c;
    const char *a;
    js_ix[k] = 0;
    for (j = 0; j < js_na[k]; j++) {
        i = js_ls[k * JS_PATHS + j];
        a = js_cur[k * JS_PATHS + i];
        n = 0;
        c = byte_at(a);
        if (c == '0') { c = byte_at(a + 1); if (c != 0 && c != '.') n = -1; }   /* 0, and no other leading zero */
        else while (c != 0 && c != '.') {
            if (c < '0' || c > '9' || n > 99999) { n = -1; break; }
            n = (n << 3) + (n << 1) + (c - '0');
            a++; c = byte_at(a);
        }
        js_num[k * JS_PATHS + i] = n;
    }
}
/* the value that starts at p is the one the PATHs of js_pe name */
static void js_take(const char *p) {
    int i;
    for (i = 0; i < js_np; i++) if (js_pe[i]) { js_hit[i] = p; js_pe[i] = 0; }
    js_pn = 0;
}
/* Returns -1, or the offset of the byte that does not belong (a bracket deeper than JS_DEPTH included). Fills js_hit for the js_np PATHs of js_pa. */
__attribute__((noinline)) static int js_check(const char *s, int len) {
    const char *p = s;
    int d = 0, c, i, k, open, cn;
    js_base = s; js_pn = 0; js_cn = 0;
    for (i = 0; i < js_np; i++) {
        js_hit[i] = 0; js_pe[i] = 0;
        if (js_pa[i][0] == '.' && js_pa[i][1] == 0) { js_pe[i] = 1; js_pn++; }
        else { js_ls[js_cn] = i; js_cn++; js_cur[i] = js_pa[i]; }
    }
    while (1) {
        JS_WS(p);                                   /* a value starts at p */
        c = byte_at(p);
        if (js_pn) js_take(p);
        cn = js_cn; js_cn = 0;                      /* the PATHs that go on into this value, if the member before it said so */
        open = 0;
        if (c == '"') p = js_chk_str(p);
        else if (c > '9') {
            if (c == '[') open = 2;
            else if (c == '{') open = 1;
            else if (c == 't') p = js_chk_lit(p, "true");
            else if (c == 'f') p = js_chk_lit(p, "false");
            else if (c == 'n') p = js_chk_lit(p, "null");
            else return p - s;
        }
        else if (c >= '0') p = js_chk_num(p);
        else if (c == '-') p = js_chk_num(p);
        else return p - s;
        if (!p) return js_bad;
        if (open) {
            if (d >= JS_DEPTH) return p - s;
            k = d;
            js_stk[k] = '}';
            if (open == 2) js_stk[k] = ']';
            js_na[k] = cn;
            if (open == 2) { if (js_na[k]) js_arr(k); }
            d++; p++;
            JS_WS(p);
            if (byte_at(p) == js_stk[k]) { d--; p++; }      /* empty: the value is over */
            else {
                if (open == 1) {
                    p = js_chk_key(p);
                    if (!p) return js_bad;
                    if (js_na[k]) js_member(k, 0, 0);
                }
                else if (js_na[k]) js_member(k, 1, 0);
                continue;
            }
        }
        while (1) {                                  /* a value just ended: a comma goes on, a closing bracket ends the container */
            JS_WS(p);
            c = byte_at(p);
            if (d == 0) { if (p - s == len) return -1; return p - s; }
            k = d - 1;
            if (c == ',') {
                p++;
                if (js_stk[k] == '}') { p = js_chk_key(p); if (!p) return js_bad; if (js_na[k]) js_member(k, 0, 0); }
                else if (js_na[k]) { js_ix[k]++; js_member(k, 1, js_ix[k]); }
                break;
            }
            if (c != js_stk[k]) return p - s;
            d--; p++;
        }
    }
}

/* ---- the output of one value: a string decoded, anything else as written without blanks outside strings. Returns the bytes in js_ob (a newline after). */
static int js_emit(const char *p) {
    char *ob = js_ob;
    int n = 0, d = 0, c;
    if (byte_at(p) == '"') { js_string(p, ob, FCAP); n = js_n; }
    else {
        while (1) {
            c = byte_at(p);
            if (d == 0 && n > 0) if (c <= ' ' || c == ',' || c == ']' || c == '}') break;
            if (c <= ' ') { p++; continue; }
            if (c == '"') {
                const char *q = js_strend(p);
                while (p < q) { c = byte_at(p); if (c < ' ' || c == 127) c = ' '; ob[n] = c; n++; p++; }
                continue;
            }
            if (c == '{' || c == '[') d++;
            if (c == '}' || c == ']') d--;
            ob[n] = c; n++; p++;
            if (d == 0) if (c == '}' || c == ']') break;
        }
    }
    ob[n] = '\n';
    return n + 1;
}

/* a PATH checked before anything is read: "." alone, or 1..JS_PARTS parts, none empty, at most JS_PATHCAP bytes */
static int js_path_ok(const char *a) {
    int n = 0, parts = 1, prev = '.';
    if (a[0] == '.') if (a[1] == 0) return 1;
    while (a[n]) {
        if (a[n] == '.') { if (prev == '.') return 0; parts++; }
        prev = a[n]; n++;
        if (n > JS_PATHCAP) return 0;
    }
    return n && prev != '.' && parts <= JS_PARTS;
}
static int cmd_json(void) {
    int tot, n, i, rc = 0;
    const char *bad = 0;
    verr = 0;
    n = argc < 3 || argc > 2 + JS_PATHS;
    for (i = 2; i < argc && !n; i++) if (!js_path_ok(argv[i])) { n = 1; bad = argv[i]; }
    if (n) { err("json", "usage: FILE PATH...", bad); return 2; }
    tot = slurp(argv[1][0] == '-' && argv[1][1] == 0 ? argc : 1);
    if (tot < 0) return 2;
    js_np = argc - 2;
    for (i = 0; i < js_np; i++) js_pa[i] = argv[i + 2];
    i = js_check(iobuf, tot);
    if (i >= 0) {
        puts_fd(2, argv[0]); puts_fd(2, ": bad JSON at byte "); putn_fd(2, i); putc_fd(2, '\n');
        return 2;
    }
    for (i = 0; i < js_np; i++) {
        if (!js_hit[i]) { rc = 1; putc_fd(1, '\n'); continue; }
        n = js_emit(js_hit[i]);
        write(1, js_ob, n);
    }
    return rc;
}
