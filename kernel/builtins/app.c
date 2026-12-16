/* tmk-builtin: app */
/* app [EVFILE]: one event of one window of an app (tmk/apps.py's Instance, in the kernel). The files, all read-only, are the host's `/app` tree:
 *   /app/ev          four lines: `app NAME`; `call H [ARGS]` (ARGS: one JSON list), `cb view.N.KEY ENV` (the callback KEY of block N of the view, its `with` computed over ENV, a JSON object: row, i, id, item, the fields of a form), `resume H PLACE~STEPS [ARGS]`,
 *                    `fire K K...` (triggers by their place, an open or every one), `title`, `check` or `frame`; `now SECONDS.FRACTION TZ_OFFSET`; `when BITS`
 *   /app/def/on/H    the JSON of handler H: {"args"?: [names], "do": [steps]}
 *   /app/def/view    the blocks of the view (a template: `=expr` in any value, each/item, show, span, pane markers, the `with` of on_click), /app/def/title: the title
 *   /app/state/VAR, /app/data/NAME   one JSON value per file
 * Output, one JSON object with the keys that have something to say: {"soft": [WHY, ...] (a trigger failed, the event stands), "sets": {VAR: JSON, ...} (the variables the event set), "when": BITS};
 * {"title": JSON} for `title`; {"error": WHY} when the event failed (nothing else is printed, exit 1); nothing when nothing changed, for a `resume` with nothing behind its line, and for a `check` that finds nothing wrong. All of it is built
 * first, in one buffer; the request lines are written to /sys/req after that, and the output last, so an event that fails anywhere before the requests are written has made none.
 * Exit 2: no /app (the live shell), or a bad line.
 * Values: null, bool, number (decimal text: 18 integer and 9 fraction digits, in 27 digit bytes), text (UTF-8), list, object, all in one bump arena (the pipe buffers: a
 * `app` never runs in a pipe) and never freed: an event is short. A value is an offset into the arena; 0 is null, 1 and 2 are false and true. A list or an object keeps
 * how many values it holds counted as a tree (a part used twice counts twice), so no walk of a value is longer than MAX_VALUE.
 * Expressions are read and computed in one pass (the grammar of the apps' expressions): where a value is not needed (the branch of an `if` not taken, the rest of `and`, `or` and a
 * compare that ended) the pass only reads, ap_ev is 0. A failure sets ap_bad once and turns the pass into one that only reads. */
#define AP_SZ (2 * PIPECAP)
#define AP_SINK (AP_SZ - 20480)           /* where a value goes when the arena is full (the event fails; its writes need a place) */
#define ap_ar hi(PBUF_AT)
#define AP_B(c) __asm__("" : "+r"(c))        /* between tests of one byte: clang turns a chain of them into a br_table, which the lowering lacks */
#define AP_W(v, k) (((int *)(ap_ar + (v)))[k])
#define AP_DG(v) (ap_ar + (v) + 12)
#define AP_ISC(v) ((v) > 2 && AP_W(v, 2) == 1)    /* a number (never another value) held compact: three limbs of nine digits */
#define AP_ND 27
#define AP_IP 18                          /* the digits before the point */
#define AP_TXT 8192
#define AP_LST 1000
#define AP_VAL 20000
#define AP_NUM 1
#define AP_STR 2
#define AP_LIST 3
#define AP_OBJ 4
#define AP_BOOL 5
#define AP_RAW 6                            /* a list kept as the text it was read from (ap_rawset): the dump writes it back as it is, a read of its name parses it */
#define ap_hs ((int *)hi(TC_OB_AT + 4096))          /* the handles of a list or an object being read (a stack) */
#define AP_HS 18000
#define ap_out hi(TAS_VAL_AT)                         /* the output of the event, built whole before anything is written (the lane never runs tas: its tables are free) */
#define AP_OUT 140000
#define AP_STATE 65536                                /* the bytes of `=VAR JSON` lines at most: the python engine's 64 KB of state (the arena holds no more than a value of about that size) */
static int ap_top, ap_hp;
static const char *ap_bad;        /* the first failure */
static int ap_ev;                 /* 1: values are computed, 0: only read */
static const char *ap_p;          /* the expression, or the JSON, being read */
static int ap_dp;
#define ap_msg ((char *)hi(TC_OB_AT + 128000))          /* the last 3 KB of the tc output buffer: the words of a failure, where it is, the text of a literal */
#define ap_fin ((char *)hi(TC_OB_AT + 128300))
#define ap_wh ((char *)hi(TC_OB_AT + 128700))
#define ap_t ((char *)hi(TC_OB_AT + 128900))
static int ap_ml;
static int ap_tz;                 /* the offset of local time, seconds */
static int ap_now;                /* the number `now` */
static char ap_id[32];

static void ap_fail(const char *m) { if (!ap_bad) ap_bad = m; ap_ev = 0; }
static void ap_ms(const char *s) { while (*s && ap_ml < 200) { ap_msg[ap_ml] = *s; ap_ml++; s++; } ap_msg[ap_ml] = 0; }
static void ap_mb(const char *s) { ap_ml = 0; ap_ms(s); }
static int ap_failm(void) { ap_fail(ap_msg); return 0; }
static int ap_big(void) { ap_fail("number too large"); return 0; }
static int ap_psyn;               /* the failure is one of the text (python parses all of it first): it wins over one of a value computed before it */
static int ap_pfail(const char *m) { if (!ap_psyn) { ap_bad = m; ap_psyn = 1; } ap_ev = 0; return 0; }
static int ap_syn(void) { return ap_pfail("this is not a valid expression"); }
static void ap_ph(int v) {         /* a handle on the stack of the values being read: at the end of it the event fails (every push goes through here) */
    if (ap_hp >= AP_HS) { ap_fail("a value is too big"); return; }
    ap_hs[ap_hp] = v; ap_hp++;
}

/* ---- the arena */
static int ap_new(int type, int n, int bytes) {
    int v = ap_top, sz = bytes + 12;
    if (bytes > 16000 || v + sz > AP_SINK) { ap_fail("this takes too much memory"); v = AP_SINK; }
    else ap_top = v + sz;
    AP_W(v, 0) = type; AP_W(v, 1) = n; AP_W(v, 2) = 0;
    return v;
}
static int ap_ty(int v) { return v == 0 ? 0 : v < 3 ? AP_BOOL : AP_W(v, 0); }
static const char *ap_kind(int v) {
    int t = ap_ty(v);
    if (t == 0) return "none";
    __asm__("" : "+r"(t));                      /* (barriers: clang turns the chain into a br_table, which the lowering lacks) */
    if (t == AP_STR) return "text";
    __asm__("" : "+r"(t));
    if (t == AP_LIST) return "list";
    __asm__("" : "+r"(t));
    return t == AP_OBJ ? "object" : "number";
}
static int ap_str(const char *s, int n) {
    int v = ap_new(AP_STR, n, n + 1), i;
    char *d = ap_ar + v + 12;
    for (i = 0; i < n; i++) d[i] = s[i];
    d[n] = 0;
    return v;
}
static int ap_cstr(const char *s) { return ap_str(s, slen(s)); }
#define AP_S(v) ((const char *)(ap_ar + (v) + 12))
#define AP_N(v) AP_W(v, 1)
/* the values a value holds, counted as a tree */
static int ap_sz(int v) {
    int t = ap_ty(v);
    if (t == AP_STR) return 1 + (AP_N(v) >> 6);
    return t == AP_LIST || t == AP_OBJ ? AP_W(v, 2) : 1;
}
static int ap_seal(int v, int n) {          /* the list or object v holds n handles (an object: 2n): its tree size */
    int i, s = 1;
    for (i = 0; i < n; i++) { s = s + ap_sz(((int *)(ap_ar + v + 12))[i]); if (s > AP_VAL) { ap_mb("a value holds at most 20000 values, counting a part once for each time it is used"); return ap_failm(); } }
    AP_W(v, 2) = s;
    return v;
}
static int ap_list(int n) { if (n > AP_LST) { ap_mb("a list is at most 1000 items"); ap_failm(); n = 0; } return ap_new(AP_LIST, n, 4 * n); }
#define AP_L(v) ((int *)(ap_ar + (v) + 12))

/* ---- decimals: sign in w1, 27 digits (0-9) most significant first, the point after the 18th */
static int ap_nnew(int neg) {
    int v = ap_new(AP_NUM, neg, AP_ND), i;
    for (i = 0; i < AP_ND; i++) ap_ar[v + 12 + i] = 0;
    return v;
}
static int ap_nzero(const char *d, int n) { int i; for (i = 0; i < n; i++) if (d[i]) return 0; return 1; }
static int ap_ucmp(const char *a, const char *b, int n) {
    int i;
    for (i = 0; i < n; i++) if (a[i] != b[i]) return a[i] > b[i] ? 1 : -1;
    return 0;
}
static int ap_uadd(char *r, const char *a, const char *b, int n) {     /* r = a + b, the carry out */
    int i, s, c = 0;
    for (i = n - 1; i >= 0; i--) { s = a[i] + b[i] + c; c = 0; if (s >= 10) { s = s - 10; c = 1; } r[i] = s; }
    return c;
}
static void ap_usub(char *r, const char *a, const char *b, int n) {    /* r = a - b, a >= b */
    int i, s, c = 0;
    for (i = n - 1; i >= 0; i--) { s = a[i] - b[i] - c; c = 0; if (s < 0) { s = s + 10; c = 1; } r[i] = s; }
}
static int ap_bnum(int v) { return v == 1 || v == 2 || ap_ty(v) == AP_NUM; }
/* A number read from JSON, written in an expression, or made by ap_nint is compact: `ap_new(AP_NUM, sign, 12)` with w2 = 1 and three limbs of nine digits, `hi`, `lo` (the 18 integer digits) and `fr`
 * (the nine fraction digits), the range of the 27 digits. Compare, truth, `ap_int`, `ap_dstr` and a fixed text that needs no rounding read the limbs; every other reader of the digits takes `ap_tonum(x)`, which
 * gives the 27 digit form (the form of the results of arithmetic; w2 = 0). The sign of a zero is never set. */
static int ap_cnew(int neg, int h, int l, int f) {
    int v = ap_new(AP_NUM, neg && (h | l | f), 12);
    AP_W(v, 2) = 1;
    AP_L(v)[0] = h; AP_L(v)[1] = l; AP_L(v)[2] = f;
    return v;
}
static int ap_pack(int neg, const char *d) {                          /* the 27 digits d as a compact number */
    int h = 0, l = 0, f = 0, i;
    for (i = 0; i < 9; i++) { h = (h << 3) + (h << 1) + d[i]; l = (l << 3) + (l << 1) + d[i + 9]; f = (f << 3) + (f << 1) + d[i + 18]; }
    return ap_cnew(neg, h, l, f);
}
static int ap_tonum(int v) {
    int r, k, n, i;
    char b[12], *d;
    if (v > 2 && !AP_ISC(v)) return v;
    r = ap_nnew(0);
    if (v == 2) ap_ar[r + 12 + AP_IP - 1] = 1;
    if (v < 3) return r;
    AP_N(r) = AP_N(v);
    d = ap_ar + r + 12;
    for (k = 0; k < 3; k++) {
        n = fmt_int(b, AP_L(v)[k]);
        for (i = 0; i < n; i++) d[9 - n + i] = b[i] - '0';
        d = d + 9;
    }
    return r;
}
static int ap_nneg(int v) { return ap_nzero(AP_DG(v), AP_ND) ? 0 : AP_N(v); }
static int ap_ccmp(int x, int y) {          /* two compact numbers: -1, 0, 1 */
    int *a = AP_L(x), *b = AP_L(y), c = 0;
    if (AP_N(x) != AP_N(y)) return AP_N(x) ? -1 : 1;
    if (a[0] != b[0]) c = a[0] > b[0] ? 1 : -1;
    else if (a[1] != b[1]) c = a[1] > b[1] ? 1 : -1;
    else if (a[2] != b[2]) c = a[2] > b[2] ? 1 : -1;
    return AP_N(x) ? -c : c;
}
static int ap_cmpn(int x, int y) {          /* -1, 0, 1 */
    int xn, yn, c;
    if (AP_ISC(x) && AP_ISC(y)) return ap_ccmp(x, y);
    x = ap_tonum(x); y = ap_tonum(y);
    xn = ap_nneg(x); yn = ap_nneg(y);
    if (xn != yn) return xn ? -1 : 1;
    c = ap_ucmp(AP_DG(x), AP_DG(y), AP_ND);
    return xn ? -c : c;
}
static int ap_addsub(int x, int y, int sub) {
    int xn, yn, r;
    x = ap_tonum(x); y = ap_tonum(y);
    xn = AP_N(x); yn = AP_N(y); r = ap_nnew(0);
    if (sub) yn = !yn;
    if (xn == yn) { if (ap_uadd(AP_DG(r), AP_DG(x), AP_DG(y), AP_ND)) return ap_big(); AP_N(r) = xn; }
    else if (ap_ucmp(AP_DG(x), AP_DG(y), AP_ND) >= 0) { ap_usub(AP_DG(r), AP_DG(x), AP_DG(y), AP_ND); AP_N(r) = xn; }
    else { ap_usub(AP_DG(r), AP_DG(y), AP_DG(x), AP_ND); AP_N(r) = yn; }
    AP_N(r) = ap_nneg(r);
    return r;
}
static int ap_neg(int x) { int r, i; x = ap_tonum(x); r = ap_nnew(0); for (i = 0; i < AP_ND; i++) ap_ar[r + 12 + i] = ap_ar[x + 12 + i]; AP_N(r) = AP_N(x) ? 0 : 1; AP_N(r) = ap_nneg(r); return r; }
static char ap_acc[56];
static int ap_incp(char *d) {                        /* one more in the last fraction place of the 27 digits d; 0 (and ap_bad) when it does not fit */
    int i, k;
    for (i = AP_ND - 1; i >= 0; i--) { k = d[i] + 1; d[i] = k >= 10 ? 0 : k; if (k < 10) return 1; }
    return ap_big();
}
static int ap_incf(int r) { return ap_incp(AP_DG(r)); }
static int ap_mul(int x, int y) {
    int i, j, t, k, r;
    const char *a, *b;
    x = ap_tonum(x); y = ap_tonum(y);
    a = AP_DG(x); b = AP_DG(y);
    for (i = 0; i < 54; i++) ap_acc[i] = 0;
    for (j = AP_ND - 1; j >= 0; j--)
        for (t = b[j]; t > 0; t--) {            /* acc += x, ten to the power of its place */
            k = ap_uadd(ap_acc + 1 + j, ap_acc + 1 + j, a, AP_ND);
            for (i = j; k; i--) { k = ap_acc[i] + 1; ap_acc[i] = k >= 10 ? 0 : k; k = k >= 10; }
        }
    if (!ap_nzero(ap_acc, 18)) return ap_big();
    r = ap_nnew(AP_N(x) != AP_N(y));
    for (i = 0; i < AP_ND; i++) ap_ar[r + 12 + i] = ap_acc[18 + i];
    if (ap_acc[45] >= 5 && !ap_incf(r)) return 0;       /* the digits past the ninth fraction digit are rounded half up, as python's float shows them */
    AP_N(r) = ap_nneg(r);
    return r;
}
/* the digits of floor(|x| / |y|) and the rest, by long division: mode 0 divides x with nine zeros after it (a / b), 1 and 2 divide as they are ( // and %) */
static char ap_q[40], ap_rm[32], ap_bb[32], ap_r2[32];
static int ap_divnum(int x, int y, int mode) {
    int i, k, n = mode ? AP_ND : AP_ND + 9, r, c, neg, up, rnd = 0;
    const char *a;
    x = ap_tonum(x); y = ap_tonum(y);
    neg = AP_N(x) != AP_N(y); a = AP_DG(x);
    ap_bb[0] = 0;
    for (i = 0; i < AP_ND; i++) { ap_bb[i + 1] = ap_ar[y + 12 + i]; ap_rm[i] = 0; }
    ap_rm[AP_ND] = 0;
    if (ap_nzero(AP_DG(y), 10) && ap_nzero(AP_DG(y) + AP_IP, 9)) {      /* a whole divisor under 10^8 (/ 100, // 86400): the rest is an int, one step for each digit (the long division below is 40 times dearer) */
        int dv = 0, rem = 0, steps = mode ? AP_IP : AP_ND;
        char b[12];
        for (i = 10; i < AP_IP; i++) dv = (dv << 3) + (dv << 1) + ap_ar[y + 12 + i];
        if (dv > 0) {
            for (i = 0; i < 9; i++) ap_q[i] = 0;
            for (i = 0; i < steps; i++) {
                rem = (rem << 3) + (rem << 1) + a[i];
                for (c = 0; rem >= dv; c++) rem -= dv;
                ap_q[9 + i] = c;
            }
            rnd = (rem << 1) >= dv;                                      /* (`/`: the rest is half the divisor or more: the ninth digit goes up) */
            for (i = steps; i < AP_ND; i++) ap_rm[i + 1] = a[i];             /* (// and %: the fraction of x is part of the rest; the rest is the digits of rem, then the fraction) */
            c = fmt_int(b, rem);
            for (i = 0; i < c; i++) ap_rm[steps + 1 - c + i] = b[i] - '0';
            n = 0;                                                      /* (the loop below has nothing left to do) */
        }
    }
    for (i = 0; i < n; i++) {
        for (k = 0; k < AP_ND; k++) ap_rm[k] = ap_rm[k + 1];
        ap_rm[AP_ND] = i < AP_ND ? a[i] : 0;
        c = 0;
        while (ap_ucmp(ap_rm, ap_bb, AP_ND + 1) >= 0) { ap_usub(ap_rm, ap_rm, ap_bb, AP_ND + 1); c++; }
        ap_q[i] = c;
    }
    if (n && !mode) rnd = ap_uadd(ap_r2, ap_rm, ap_rm, AP_ND + 1) || ap_ucmp(ap_r2, ap_bb, AP_ND + 1) >= 0;      /* (the long division left the rest in ap_rm: twice it against the divisor) */
    up = mode ? neg && !ap_nzero(ap_rm, AP_ND + 1) : rnd;   /* // and %: the signs differ and something is left, the floor is one below. `/` is rounded half up at the ninth digit, by magnitude: a negative like a positive */
    if (mode == 2) {
        r = ap_nnew(AP_N(y));
        if (up) ap_usub(AP_DG(r), AP_DG(y), ap_rm + 1, AP_ND);
        else for (i = 0; i < AP_ND; i++) ap_ar[r + 12 + i] = ap_rm[i + 1];
        AP_N(r) = ap_nneg(r);
        return r;
    }
    r = ap_nnew(neg);
                                                    /* mode 0: the quotient is scaled by 1e9 already; mode 1: it is whole, put in the integer part */
    if (mode == 0) { if (!ap_nzero(ap_q, 9)) return ap_big(); for (i = 0; i < AP_ND; i++) ap_ar[r + 12 + i] = ap_q[9 + i]; }
    else { if (!ap_nzero(ap_q, 9)) return ap_big(); for (i = 9; i < AP_ND; i++) ap_ar[r + 12 + i - 9] = ap_q[i]; }
    if (up) {                                       /* one more in the last place of the result */
        for (i = mode == 0 ? AP_ND - 1 : AP_IP - 1; i >= 0; i--) { k = ap_ar[r + 12 + i] + 1; ap_ar[r + 12 + i] = k >= 10 ? 0 : k; if (k < 10) break; }
        if (i < 0) return ap_big();
    }
    AP_N(r) = ap_nneg(r);
    return r;
}
/* a copy of the magnitude of x with the digits after index `last` rounded half up and cleared; neg kept */
static int ap_rnd(int x, int last) {
    int r, i, k;
    x = ap_tonum(x); r = ap_nnew(AP_N(x));
    for (i = 0; i < AP_ND; i++) ap_ar[r + 12 + i] = ap_ar[x + 12 + i];
    if (last < AP_ND - 1) {
        i = ap_ar[r + 12 + last + 1] >= 5;
        for (k = last + 1; k < AP_ND; k++) ap_ar[r + 12 + k] = 0;
        for (k = last; i && k >= 0; k--) { i = ap_ar[r + 12 + k] + 1; ap_ar[r + 12 + k] = i >= 10 ? 0 : i; i = i >= 10; }
        if (i) return ap_big();
    }
    AP_N(r) = ap_nneg(r);
    return r;
}
static int ap_lead(int x) { int i; for (i = 0; i < AP_ND - 1; i++) if (ap_ar[x + 12 + i]) break; return i; }
/* the digits as text into o: sign, whole part (at least one digit), then the fraction without its trailing zeros; returns the length */
static int ap_l9(char *o, int q) {                     /* q as exactly nine digits: 9 */
    char b[12];
    int k = fmt_int(b, q), i;
    for (i = 0; i < 9 - k; i++) o[i] = '0';
    for (i = 0; i < k; i++) o[9 - k + i] = b[i];
    return 9;
}
static int ap_dstr(int x, char *o) {
    int n = 0, i, e = AP_ND;
    if (AP_ISC(x)) {
        int *l = AP_L(x);
        if (AP_N(x)) { o[0] = '-'; n = 1; }
        if (l[0]) { n = n + fmt_int(o + n, l[0]); n = n + ap_l9(o + n, l[1]); } else n = n + fmt_int(o + n, l[1]);
        if (l[2]) { o[n] = '.'; n++; ap_l9(o + n, l[2]); n = n + 9; while (o[n - 1] == '0') n--; }
        return n;
    }
    if (ap_nneg(x)) { o[n] = '-'; n++; }
    i = ap_lead(x);
    if (i >= AP_IP) { o[n] = '0'; n++; i = AP_IP; }
    for (; i < AP_IP; i++) { o[n] = '0' + ap_ar[x + 12 + i]; n++; }
    while (e > AP_IP && !ap_ar[x + 12 + e - 1]) e--;
    if (e > AP_IP) { o[n] = '.'; n++; for (i = AP_IP; i < e; i++) { o[n] = '0' + ap_ar[x + 12 + i]; n++; } }
    return n;
}
/* the number in text at p (n bytes): [sign] digits [. digits] [e [sign] digits] and nothing else. 0 when it is not one. A number past the 18 integer digits is 0 (null) too, except
 * a literal written in an expression (`lit`): that saturates to the largest magnitude (sign kept), so a guard such as `abs(x) > 1e99` compares as python's does for every number the
 * kernel can hold, while a number read from a page, a state file or `num()` is never silently changed into another; arithmetic that overflows still fails */
static int ap_pnumx(const char *p, int n, int lit) {
    char t[72], dg[AP_ND];
    int i = 0, neg = 0, c, nt = 0, pt = 0, fr = 0, ex = 0, es = 0, ed = 0, w, any = 0, up = 0, sat = 0;
    if (i < n && (p[i] == '-' || p[i] == '+')) { neg = p[i] == '-'; i++; }
    for (; i < n; i++) {
        c = byte_at(p + i);
        if (c < '0' || c > '9') { if (c == '.' && !fr) { fr = 1; continue; } break; }
        any = 1;
        if (nt == 0 && c == '0') { if (fr) pt--; continue; }
        if (nt >= 70) { if (!fr) { if (c != '0') sat = 1; pt++; } continue; }      /* (past 70 digits a fraction is below the ninth place) */
        t[nt] = c - '0'; nt++;
        if (!fr) pt++;
    }
    if (!any) return 0;
    if (i < n && (p[i] == 'e' || p[i] == 'E')) {
        i++;
        if (i < n && (p[i] == '-' || p[i] == '+')) { es = p[i] == '-'; i++; }
        for (; i < n && p[i] >= '0' && p[i] <= '9'; i++) { ed++; ex = ex + ex + ex + ex + ex; ex = ex + ex + (p[i] - '0'); if (ex > 100000) ex = 100000; }
        if (!ed) return 0;
        pt = es ? pt - ex : pt + ex;
    }
    if (i != n) return 0;
    for (i = 0; i < AP_ND; i++) dg[i] = 0;
    for (i = 0; i < nt; i++) {
        w = pt - 1 - i;                                 /* the weight of the digit, a power of ten */
        if (w < -10) break;
        if (w == -10) up = t[i] >= 5;                   /* more than nine fraction digits: rounded half up (python writes 0.30000000000000004, open-meteo 0.0209808349609375) */
        else if (w > AP_IP - 1) { if (t[i]) sat = 1; }
        else dg[AP_IP - 1 - w] = t[i];
    }
    if (sat && !lit) return 0;
    if (sat) { for (i = 0; i < AP_ND; i++) dg[i] = 9; up = 0; }
    if (up && !ap_incp(dg)) return 0;
    return ap_pack(neg, dg);
}
/* the common case, [sign] digits [. digits] with at most 18 whole digits, read straight into the three limbs: the number, with *e where it ends; -1 when it is not that (no digit, an exponent, a long whole part:
 * ap_pnumx reads those). A failure (the rounding overflows) is 0 with ap_bad set. */
static const int ap_fd[9][10] = {      /* digit d of the fraction, k places after the point, as a count of 10^-9: ap_fd[k][d] = d * 10^(8-k) */
    {0,100000000,200000000,300000000,400000000,500000000,600000000,700000000,800000000,900000000},
    {0,10000000,20000000,30000000,40000000,50000000,60000000,70000000,80000000,90000000},
    {0,1000000,2000000,3000000,4000000,5000000,6000000,7000000,8000000,9000000},
    {0,100000,200000,300000,400000,500000,600000,700000,800000,900000},
    {0,10000,20000,30000,40000,50000,60000,70000,80000,90000},
    {0,1000,2000,3000,4000,5000,6000,7000,8000,9000},
    {0,100,200,300,400,500,600,700,800,900},
    {0,10,20,30,40,50,60,70,80,90},
    {0,1,2,3,4,5,6,7,8,9}
};
#define AP_T8(M, K) if (l >= (M)) { l = l - (M); t = t + (K); __asm__ volatile("" : "+r"(l), "+r"(t)); }
static int ap_pnumf(const char *p, const char **e) {
    int c = byte_at(p), neg = 0, nf = 0, h = 0, l = 0, f = 0, t;
    const char *st, *s, *fs, *lim;
    const int *row = ap_fd[0];
    if (c == '-') { neg = 1; p++; }
    else { AP_B(c); if (c == '+') p++; }
    st = p; lim = p + 9;
    while (p < lim && (unsigned)((c = byte_at(p)) - '0') < 10) { l = (l << 3) + (l << 1) + c - '0'; p++; }      /* the first nine digits are `l`; a tenth moves the first of them over into `h` */
    c = byte_at(p);
    while ((unsigned)(c - '0') < 10) {
        if (h >= 100000000) { *e = p; return -1; }
        t = 0;
        AP_T8(800000000, 8) AP_T8(400000000, 4) AP_T8(200000000, 2) AP_T8(100000000, 1)
        h = (h << 3) + (h << 1) + t;
        l = (l << 3) + (l << 1) + c - '0';
        p++; c = byte_at(p);
    }
    s = p; fs = p;
    if (c == '.') {
        p++; fs = p; lim = p + 9;
        while (p < lim && (unsigned)((c = byte_at(p)) - '0') < 10) { f = f + row[c - '0']; row = row + 10; p++; }      /* (the table gives each digit its place, so no padding) */
        while ((unsigned)((c = byte_at(p)) - '0') < 10) p++;
        nf = p - fs;
    }
    *e = p;
    if (s == st && !nf) return -1;
    c = byte_at(p);
    AP_B(c);
    if (c == 'e' || c == 'E') return -1;
    if (nf > 9 && byte_at(fs + 9) >= '5') {                  /* more than nine fraction digits: rounded half up (python writes 0.30000000000000004, open-meteo 0.0209808349609375) */
        f++;
        if (f == 1000000000) { f = 0; l++; if (l == 1000000000) { l = 0; h++; if (h == 1000000000) { ap_big(); return 0; } } }
    }
    return ap_cnew(neg, h, l, f);
}
static int ap_pnum(const char *p, int n, int lit) {
    const char *e;
    int v = ap_pnumf(p, &e);
    return v < 0 || e != p + n ? ap_pnumx(p, n, lit) : v;
}

/* ---- JSON into values (the text was checked by js_check; ap_jp steps over what it reads) */
static const char *ap_jp;                          /* the JSON being read (ap_p is the expression's) */
#define AP_HT ((int *)hi(TAS_VAL_AT + AP_OUT))             /* 4096 slots for the keys of a big object: tag (which object) * 4096 + place + 1 (the lane never runs tas: its tables are free) */
_Static_assert(AP_OUT + 4 * 4096 <= 4 * TAS_NSYM + 2 * TAS_HSZ + 4 * TAS_NSYM, "the key table runs past the tables behind tas's symbols");
static int ap_dgen, ap_dclr;                       /* the tag of the object being read; whether the table was cleared in this event */
static void ap_dedupe(int base, int *n) {             /* an object read from JSON: a key given twice keeps its first place and its last value (python's dict). Linear: a hash of the key finds the earlier one */
    int i, j, o = 0, m = *n >> 1, h, t, big = m > 16;
    const char *c;
    if (big) {
        if (!ap_dclr) { for (i = 0; i < 4096; i++) AP_HT[i] = 0; ap_dclr = 1; ap_dgen = 0; }
        ap_dgen++;
    }
    for (i = 0; i < m; i++) {
        int k = ap_hs[base + 2 * i];
        j = o;
        if (big) {
            h = 0;
            for (c = AP_S(k); *c; c++) h = (h << 4) + h + *c;
            h = h & 4095;
            while ((t = AP_HT[h]) >> 12 == ap_dgen) {
                int q = ap_hs[base + 2 * ((t & 4095) - 1)];
                if (AP_N(q) == AP_N(k) && seq(AP_S(q), AP_S(k))) break;
                h = (h + 1) & 4095;
            }
            if (t >> 12 == ap_dgen) j = (t & 4095) - 1;
            else AP_HT[h] = (ap_dgen << 12) + o + 1;
        } else for (j = 0; j < o; j++) { int q = ap_hs[base + 2 * j]; if (AP_N(q) == AP_N(k) && seq(AP_S(q), AP_S(k))) break; }
        if (j < o) { ap_hs[base + 2 * j + 1] = ap_hs[base + 2 * i + 1]; continue; }
        ap_hs[base + 2 * o] = k; ap_hs[base + 2 * o + 1] = ap_hs[base + 2 * i + 1]; o++;
    }
    *n = o + o;
}
static int ap_close(int c) { if (c == ']') return 1; AP_B(c); return c == '}'; }
static int ap_jnum(void) {                           /* the number at ap_jp: read in one pass when it is a plain one that ends where a value does, else its extent is found first */
    const char *e, *q = ap_jp;
    int v = ap_pnumf(q, &e), c = byte_at(e);
    if (v >= 0 && (c <= ' ' || c == ',' || ap_close(c))) { ap_jp = e; return v; }
    while (byte_at(ap_jp) > ' ' && byte_at(ap_jp) != ',' && !ap_close(byte_at(ap_jp))) ap_jp++;
    return ap_pnum(q, ap_jp - q, 0);
}
#define AP_SP(c) do { c = byte_at(ap_jp); if (c == ' ') { ap_jp++; c = byte_at(ap_jp); } if (c <= ' ') { ap_jp = js_ws(ap_jp); c = byte_at(ap_jp); } } while (0)      /* blanks (the host writes one after a comma and a colon) */
static int ap_load(int depth) {
    int c, v, base, n, i, isarr, isobj;
    const char *q;
    char *d, *d0, *dend;
    AP_SP(c);
    if (c == '"') {                                     /* a text is made where the arena stands, then given its place: one pass (a text that is not plain is decoded by js_string, into the same room) */
        if (ap_top + 16100 > AP_SINK) { ap_fail("this takes too much memory"); return 0; }
        d0 = d = ap_ar + ap_top + 12; dend = d0 + 16001; q = ap_jp + 1;
        while (1) {
            c = byte_at(q);
            if (c > '\\' && c != 127) { if (d >= dend) { ap_fail("a text is too long"); return 0; } *d = c; d++; q++; continue; }
            if (c == '"' || c < ' ' || c == '\\' || c == 127) break;
            if (d >= dend) { ap_fail("a text is too long"); return 0; }
            *d = c; d++; q++;
        }
        if (c == '"') { n = d - d0; ap_jp = q + 1; }
        else {
            ap_jp = js_string(ap_jp, d0, 16001);
            n = js_n;
            if (n > 16000) { ap_fail("a text is too long"); return 0; }
        }
        v = ap_new(AP_STR, n, n + 1);
        ap_ar[v + 12 + n] = 0;
        return v;
    }
    AP_B(c);
    if (c >= '-' && c <= '9') return ap_jnum();
    AP_B(c);
    if (c == 't') { ap_jp = ap_jp + 4; return 2; }
    AP_B(c);
    if (c == 'f') { ap_jp = ap_jp + 5; return 1; }
    AP_B(c);
    if (c == 'n') { ap_jp = ap_jp + 4; return 0; }
    AP_B(c);
    isarr = 0; isobj = 0;
    if (c == '[') isarr = 1;
    else { AP_B(c); if (c == '{') isobj = 1; }
    if (isarr || isobj) {
        if (depth >= 64) { ap_fail("a value is nested too deeply"); return 0; }
        base = ap_hp;
        ap_jp++;
        AP_SP(c);
        if (ap_close(c)) ap_jp++;
        else while (1) {
            if (ap_hp + 2 > AP_HS || ap_bad) { ap_fail("a value is too big"); return 0; }
            if (isobj) { ap_hs[ap_hp] = ap_load(depth + 1); ap_hp++; AP_SP(c); ap_jp++; }     /* the key, then the colon */
            ap_hs[ap_hp] = ap_load(depth + 1); ap_hp++;
            AP_SP(c);
            ap_jp++;
            if (c != ',') break;                       /* the closing bracket (a text that ends early ends here too) */
        }
        n = ap_hp - base;
        if (n > 3900) { ap_fail("a value is too big"); return 0; }
        i = n;
        if (isobj) { ap_dedupe(base, &n); i = tmk_div(n, 2); }                  /* (clang writes `n >> isobj` for a shift here: a loop in the lowering) */
        v = ap_new(isarr ? AP_LIST : AP_OBJ, i, 4 * n);
        for (i = 0; i < n; i++) AP_L(v)[i] = ap_hs[base + i];
        ap_hp = base;
        return ap_seal(v, n);
    }
    return ap_jnum();
}
/* a JSON text of the host's `/app` tree, read as it is: the host wrote it (json.dumps), so it is not checked first (the text of a `json()` is: ap_json_fn). A text that ends early or is not JSON reads as something, or as a failure
 * (a value too big, nested too deeply), never as a loop. */
static int ap_json(const char *s) {
    ap_jp = s;
    return ap_load(0);
}

/* ---- values to JSON text (into the output buffer, or the request lines) */
static char *ap_o, *ap_oe;
static const char *ap_ofm = "a value is too big";                /* what fails when the output reaches ap_oe */
static void ap_oc(int c) { if (ap_o < ap_oe) { *ap_o = c; ap_o++; } else ap_fail(ap_ofm); }
static void ap_os(const char *s, int n) {             /* n bytes at s out; four at a time while there are four */
    char *d = ap_o;
    const char *e = s + n;
    if (d + n > ap_oe) { ap_fail(ap_ofm); return; }
    while (e - s >= 4) { *(int *)d = *(const int *)s; d = d + 4; s = s + 4; }
    while (s < e) { *d = byte_at(s); d++; s++; }
    ap_o = d;
}
static int ap_ec(int c) {                                     /* the letter of the short escape of a control byte (n, t, r), 0 when it has none */
    if (c == 10) return 'n';
    AP_B(c);
    if (c == 9) return 't';
    AP_B(c);
    return c == 13 ? 'r' : 0;
}
static void ap_hex2(int c) { ap_oc('0' + (c >> 4)); c = c & 15; ap_oc(c < 10 ? '0' + c : 87 + c); }
static void ap_ojs(const char *s, int n, int q) {             /* a text, escaped when q (\n, \t, \r, else \u00XX), and quoted when q is 1 */
    int i = 0, j, c, e;
    if (q == 1) ap_oc('"');
    if (!q) { ap_os(s, n); return; }
    while (i < n) {
        for (j = i; j < n && (c = byte_at(s + j)) >= ' ' && c != '"' && c != '\\'; j++) ;      /* a run that needs no escape goes out whole */
        ap_os(s + i, j - i);
        if (j == n) break;
        c = byte_at(s + j);
        ap_oc('\\');
        if (c == '"' || c == '\\') ap_oc(c);
        else { e = ap_ec(c); if (e) ap_oc(e); else { ap_os("u00", 3); ap_hex2(c); } }
        i = j + 1;
    }
    if (q == 1) ap_oc('"');
}
static void ap_onum(int v) { char b[40]; ap_os(b, ap_dstr(v, b)); }
static void ap_dump(int v) {
    int t = ap_ty(v), i, n;
    if (t == 0) ap_os("null", 4);
    else if (t == AP_BOOL) { if (v == 2) ap_os("true", 4); else ap_os("false", 5); }
    else if (t == AP_NUM) ap_onum(v);
    else if (t == AP_STR) ap_ojs(AP_S(v), AP_N(v), 1);
    else if (t == AP_RAW) ap_os(AP_S(v), AP_N(v));
    else {
        n = AP_N(v);
        ap_oc(t == AP_LIST ? '[' : '{');
        for (i = 0; i < n; i++) {
            if (i) ap_oc(',');
            if (t == AP_LIST) ap_dump(AP_L(v)[i]);
            else { ap_dump(AP_L(v)[2 * i]); ap_oc(':'); ap_dump(AP_L(v)[2 * i + 1]); }
        }
        ap_oc(t == AP_LIST ? ']' : '}');
    }
}
/* one number or text as the language shows it (None is empty, 15 significant digits), into a new text */
static int ap_txt(int v, const char *what) {
    char b[48];
    int n, x;
    if (v == 0) return ap_str("", 0);
    if (v == 1 || v == 2) return v == 2 ? ap_cstr("true") : ap_cstr("false");
    if (ap_ty(v) == AP_STR) return v;
    if (ap_ty(v) == AP_NUM) {
        if (AP_ISC(v) && !AP_L(v)[0] && !AP_L(v)[2]) return ap_str(b, ap_dstr(v, b));      /* (a whole number of nine digits at most: nothing to round) */
        v = ap_tonum(v);
        x = ap_lead(v) + 14;
        n = ap_dstr(ap_rnd(v, x), b);
        return ap_str(b, n);
    }
    ap_mb(what); ap_ms(" needs text or a number, not "); ap_ms(ap_kind(v));
    return ap_failm();
}

/* ---- equality, order, truth */
static int ap_same(int a, int b) {
    int ta = ap_ty(a), tb = ap_ty(b), i, n;
    if (a == b) return 1;
    if (ap_bnum(a) && ap_bnum(b)) return ap_cmpn(a, b) == 0;
    if (ta != tb || ta == 0) return 0;
    if (ta == AP_STR) return AP_N(a) == AP_N(b) && seq(AP_S(a), AP_S(b));
    n = AP_N(a);
    if (n != AP_N(b)) return 0;
    if (ta == AP_LIST) { for (i = 0; i < n; i++) if (!ap_same(AP_L(a)[i], AP_L(b)[i])) return 0; return 1; }
    for (i = 0; i < n; i++) {                       /* an object: the same keys (in any order) with the same values */
        int j, k = AP_L(a)[2 * i];
        for (j = 0; j < n; j++) if (ap_same(k, AP_L(b)[2 * j])) break;
        if (j == n || !ap_same(AP_L(a)[2 * i + 1], AP_L(b)[2 * j + 1])) return 0;
    }
    return 1;
}
static int ap_truth(int v) {
    int t = ap_ty(v);
    if (t == 0) return 0;
    if (t == AP_BOOL) return v == 2;
    if (t == AP_NUM) return AP_ISC(v) ? (AP_L(v)[0] | AP_L(v)[1] | AP_L(v)[2]) != 0 : !ap_nzero(AP_DG(v), AP_ND);
    if (t == AP_STR) return AP_N(v) > 0;
    return AP_N(v) > 0;
}
/* the member of an object by key (text of n bytes), or 0 when there is none: *f says whether */
static int ap_has;
static int ap_member(int o, const char *k, int n) {
    int i;
    ap_has = 0;
    if (ap_ty(o) != AP_OBJ) return 0;
    for (i = 0; i < AP_N(o); i++) {
        int kk = AP_L(o)[2 * i];
        if (AP_N(kk) == n && seq(AP_S(kk), k)) { ap_has = 1; return AP_L(o)[2 * i + 1]; }
    }
    return 0;
}

/* ---- reading values the expression needs */
static int ap_int(int v, const char *what) {      /* a whole number, as an int clamped to a billion */
    int i, r = 0;
    if (!ap_bnum(v)) { ap_mb(what); ap_ms(" needs a number, not "); ap_ms(ap_kind(v)); return ap_failm(); }
    if (AP_ISC(v)) {
        if (AP_L(v)[2]) { ap_mb(what); ap_ms(" needs a whole number"); return ap_failm(); }
        r = AP_L(v)[0] ? 999999999 : AP_L(v)[1];
        return AP_N(v) ? -r : r;
    }
    v = ap_tonum(v);
    if (!ap_nzero(AP_DG(v) + AP_IP, 9)) { ap_mb(what); ap_ms(" needs a whole number"); return ap_failm(); }
    if (!ap_nzero(AP_DG(v), 9)) r = 999999999;
    else for (i = 9; i < AP_IP; i++) r = (r << 3) + (r << 1) + ap_ar[v + 12 + i];
    return AP_N(v) ? -r : r;
}
static int ap_nint(int n) {                       /* the number of a small whole int */
    unsigned a = dm_abs(n);                       /* (not `if (n < 0) n = -n`: that lowers through a shift by a variable, which the vendor lowering gets wrong) */
    int h = 0;
    while (a >= 1000000000u) { a = a - 1000000000u; h++; }
    return ap_cnew(n < 0, h, a, 0);
}

/* ---- the names of an event: now, the values of the handler, then the data and the state of the window (files read when first named) */
static int ap_env, ap_envt;
static int ap_val, ap_found;
static int ap_rd(const char *path) {                  /* a file into iobuf (NUL after it): its size, -1 when it cannot be read whole */
    int fd = open(path, M_READ), n, tot = 0;
    if (fd < 0) return -1;
    while ((n = read(fd, iobuf + tot, PIPECAP - 1 - tot)) > 0) tot = tot + n;
    close(fd);
    iobuf[tot] = 0;
    return n < 0 || tot >= PIPECAP - 1 ? -1 : tot;
}
static int ap_envnode(const char *name) {
    int n;
    for (n = ap_env; n; n = AP_W(n, 0)) if (seq(AP_S(AP_W(n, 1)), name)) return n;
    return 0;
}
/* a node: [next, name, value, flags]; flag 1: the event set it, 4: the node is stale (a rolled back variable the files hold again, or none) */
static int ap_envset(const char *name, int v) {
    int n = ap_envnode(name);
    if (!n) {
        n = ap_new(0, 0, 4);
        AP_W(n, 0) = 0; AP_W(n, 1) = ap_cstr(name); AP_W(n, 3) = 0;
        if (ap_env) AP_W(ap_envt, 0) = n; else ap_env = n;
        ap_envt = n;
    }
    AP_W(n, 2) = v;
    if (AP_W(n, 3) & 4) AP_W(n, 3) = 0;
    return n;
}
static int ap_ov;                                      /* the values of the handler's own arguments: they hide the window's for its steps */
static int ap_jr;                                      /* the journal of assignments, newest first: [older, node, old value (-1: none), old flags] */
static int ap_node(const char *name) {                 /* the node a name reads */
    int n;
    for (n = ap_ov; n; n = AP_W(n, 0)) if (seq(AP_S(AP_W(n, 1)), name)) return n;
    n = ap_envnode(name);
    return n && !(AP_W(n, 3) & 4) ? n : 0;
}
static void ap_arg(const char *name, int v) {
    int n = ap_new(0, 0, 4);
    AP_W(n, 0) = ap_ov; AP_W(n, 1) = ap_cstr(name); AP_W(n, 2) = v; AP_W(n, 3) = 0;
    ap_ov = n;
}
static int ap_assign(const char *name, int v) {
    int n = ap_envnode(name), j, o;
    j = ap_new(0, 0, 12);
    AP_W(j, 0) = ap_jr;
    if (n && !(AP_W(n, 3) & 4)) { AP_L(j)[0] = n; AP_L(j)[1] = AP_W(n, 2); AP_L(j)[2] = AP_W(n, 3); }
    else { n = ap_envset(name, 0); AP_L(j)[0] = n; AP_L(j)[1] = -1; AP_L(j)[2] = 0; }
    ap_jr = j;
    AP_W(n, 2) = v; AP_W(n, 3) = 1;
    for (o = ap_ov; o; o = AP_W(o, 0)) if (seq(AP_S(AP_W(o, 1)), name)) AP_W(o, 2) = v;
    return n;
}
static void ap_undo(int mark) {                        /* the assignments after the journal's `mark` are taken back */
    while (ap_jr != mark) {
        int j = ap_jr, n = AP_L(j)[0];
        if (AP_L(j)[1] == -1) AP_W(n, 3) = 4;
        else { AP_W(n, 2) = AP_L(j)[1]; AP_W(n, 3) = AP_L(j)[2]; }
        ap_jr = AP_W(j, 0);
    }
}
static int ap_file(const char *dir, const char *name) {      /* the value in a file of the window, ap_found says whether there is one */
    char path[48];
    int n = 0, k;
    ap_found = 0;
    for (k = 0; dir[k]; k++) { path[n] = dir[k]; n++; }
    for (k = 0; name[k]; k++) { path[n] = name[k]; n++; }
    path[n] = 0;
    n = ap_rd(path);
    if (n < 0) return 0;
    ap_found = 1;
    return ap_json(iobuf);
}
static int ap_okname(const char *s) {
    int i, c;
    for (i = 0; (c = byte_at(s + i)); i++) if (!(c == '_' || (c >= 'a' && c <= 'z') || (i && c >= '0' && c <= '9'))) return 0;
    return i > 0 && i < 25;
}
static int ap_unraw(int n) {                          /* the value of node n, read from its text when it was kept as one (ap_rawset) */
    int v = AP_W(n, 2);
    if (v > 2 && AP_W(v, 0) == AP_RAW) { ap_jp = AP_S(v); v = ap_load(0); AP_W(n, 2) = v; }
    return v;
}
static int ap_name(const char *name) {                /* the value of a name; ap_found says whether it exists */
    int n = ap_node(name), v;
    ap_found = 1;
    if (n) return ap_unraw(n);
    if (!ap_okname(name)) { ap_found = 0; return 0; }
    v = ap_file("/app/data/", name);
    if (!ap_found) v = ap_file("/app/state/", name);
    if (ap_found && !ap_bad) ap_envset(name, v);
    return v;
}

/* ---- the expression: one pass, with ap_ev saying whether to compute */
static void ap_sk(void) { ap_p = js_ws(ap_p); }
static int ap_isid(int c) {      /* a letter, a digit or _ (lower case first: most names) */
    if (c > 'z') return 0;
    if (c >= 'a') return 1;
    if (c > 'Z') return c == '_';
    if (c >= 'A') return 1;
    return c >= '0' && c <= '9';
}
static int ap_kw(const char *w) {
    int n = 0;
    while (w[n]) { if (byte_at(ap_p + n) != byte_at(w + n)) return 0; n++; }
    if (ap_isid(byte_at(ap_p + n))) return 0;
    ap_p = ap_p + n;
    ap_sk();
    return 1;
}
static int ap_tok(int c) { if (byte_at(ap_p) != c) return 0; ap_p++; ap_sk(); return 1; }
static int ap_expr(void);
static int ap_unary(void);
static void ap_skip(void) { int sv = ap_ev; ap_ev = 0; ap_expr(); ap_ev = sv && !ap_bad; }   /* read an expression, compute nothing */
static int ap_deep(void) {                            /* one level deeper: 1 (and the failure) past 40, where the caller stops reading further down */
    ap_dp++;
    if (ap_dp <= 40) return 0;
    ap_pfail("this expression is too long or too deeply nested");
    return 1;
}
static int ap_sub(int v, int i) {                    /* v[i] */
    int t = ap_ty(v), n, k;
    if (!ap_ev || v == 0 || i == 0) return 0;
    if (t == AP_STR || t == AP_LIST) {
        k = ap_int(i, "an index");
        if (ap_bad) return 0;
        n = AP_N(v);
        if (t == AP_STR) {                           /* code points: the bytes that are not 10xxxxxx */
            int cp = 0, b = 0, c, len;
            n = 0;
            for (b = 0; AP_S(v)[b]; b++) { c = byte_at(AP_S(v) + b); if (c < 128 || c >= 192) n++; }
            if (k < 0) k = k + n;
            if (k < 0 || k >= n) return 0;
            for (b = 0; ; b++) { c = byte_at(AP_S(v) + b); if (c < 128 || c >= 192) { if (cp == k) break; cp++; } }
            for (len = 1; (c = byte_at(AP_S(v) + b + len)) >= 128 && c < 192; len++) ;
            return ap_str(AP_S(v) + b, len);
        }
        if (k < 0) k = k + n;
        return k < 0 || k >= n ? 0 : AP_L(v)[k];
    }
    if (t == AP_OBJ) return ap_ty(i) == AP_STR ? ap_member(v, AP_S(i), AP_N(i)) : 0;
    ap_mb("cannot take an item of "); ap_ms(ap_kind(v));
    return ap_failm();
}
static int ap_attr(int v, const char *a) {
    if (!ap_ev || v == 0) return 0;
    if (ap_ty(v) == AP_OBJ) return ap_member(v, a, 0 + slen(a));
    ap_mb("cannot read ."); ap_ms(a); ap_ms(" of "); ap_ms(ap_kind(v));
    return ap_failm();
}
static int ap_lo, ap_hi;                              /* the arguments the function being read takes, at least and at most */
static int ap_fn(const char *name);               /* the function of that name: its number, -1 when there is none (and ap_lo, ap_hi) */
static const char *ap_fname(int id);
static int ap_fcall(int id, int n, int *a);
static int ap_ident(void) {                           /* a name at ap_p into ap_id; 0 when there is none */
    int n = 0, c = byte_at(ap_p);
    if (!(c == '_' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'))) return 0;
    while (ap_isid(byte_at(ap_p))) { if (n < 31) { ap_id[n] = byte_at(ap_p); n++; } ap_p++; }
    ap_id[n] = 0;
    if (ap_id[0] == '_') ap_pfail("a name starting with _ cannot be used");
    ap_sk();
    return 1;
}
static int ap_lit(int q) {                            /* a text literal after its opening quote q */
    char *t = ap_t;
    int n = 0, c;
    while ((c = byte_at(ap_p)) != q) {
        if (c == 0 || c == '\n') return ap_syn();
        ap_p++;
        if (c == '\\') {
            c = byte_at(ap_p); ap_p++;
            if (js_ctlesc(c) && c != 'b' && c != 'f') c = c == 'n' ? '\n' : c == 't' ? '\t' : '\r';
            else if (c != '\\' && c != '\'' && c != '"') { t[n] = '\\'; n++; }
        }
        if (n < 510) { t[n] = c; n++; }
    }
    ap_p++;
    ap_sk();
    return ap_ev ? ap_str(t, n) : 0;
}
/* the end of the number that starts at p: digits, a point and digits, an exponent */
__attribute__((noinline)) static const char *ap_numend(const char *p) {
    int c;
    while (byte_at(p) >= '0' && byte_at(p) <= '9') p++;
    if (byte_at(p) == '.') { p++; while (byte_at(p) >= '0' && byte_at(p) <= '9') p++; }
    c = byte_at(p);
    if (c > '9') {
        if (c != 'e') { AP_B(c); if (c != 'E') return p; }
        c = byte_at(p + 1);
        if (c == '+' || c == '-') c = byte_at(p + 2);
        if (c < '0' || c > '9') return p;
        p++;
        if (byte_at(p) == '+' || byte_at(p) == '-') p++;
        while (byte_at(p) >= '0' && byte_at(p) <= '9') p++;
    }
    return p;
}
static int ap_chk, ap_names;           /* the `check` event: 1 while an expression is only checked, and the list of names it may use */
static int ap_known(const char *name) {
    int i;
    if (seq(name, "now")) return 1;
    for (i = 0; i < AP_N(ap_names); i++) if (seq(AP_S(AP_L(ap_names)[i]), name)) return 1;
    return 0;
}
static int ap_atom(void) {
    int c = byte_at(ap_p), n, v;
    const char *q = ap_p;
    if ((c >= '0' && c <= '9') || (c == '.' && byte_at(ap_p + 1) >= '0' && byte_at(ap_p + 1) <= '9')) {
        ap_p = ap_numend(ap_p);
        n = ap_p - q;
        if (ap_isid(byte_at(ap_p))) return ap_syn();
        ap_sk();
        if (!ap_ev) return 0;
        v = ap_pnum(q, n, 1);
        if (!v && !ap_bad) return ap_syn();
        return v;
    }
    AP_B(c);
    if (c == '"') { ap_p++; return ap_lit(c); }
    AP_B(c);
    if (c == '\'') { ap_p++; return ap_lit(c); }
    AP_B(c);
    if (c == '(') { ap_p++; ap_sk(); v = ap_expr(); if (!ap_tok(')')) return ap_syn(); return v; }
    AP_B(c);
    if (c == '[') {
        int base = ap_hp, k;
        ap_p++; ap_sk();
        while (byte_at(ap_p) != ']') {
            v = ap_expr();
            ap_ph(v);
            if (!ap_tok(',')) break;
        }
        if (!ap_tok(']')) { ap_hp = base; return ap_syn(); }
        n = ap_hp - base;
        v = 0;
        if (ap_ev) {
            v = ap_list(n);
            if (!ap_bad) { for (k = 0; k < n; k++) AP_L(v)[k] = ap_hs[base + k]; ap_seal(v, n); }
        }
        ap_hp = base;
        return v;
    }
    if (!ap_ident()) return ap_syn();
    if (seq(ap_id, "True")) return 2;
    if (seq(ap_id, "False")) return 1;
    if (seq(ap_id, "None")) return 0;
    if (byte_at(ap_p) == '(') {                        /* a call: the arguments, all read, then the function */
        int na = 0, lo, hi_, id = ap_fn(ap_id), base = ap_hp;     /* the arguments wait on the handle stack: no array in a frame that recurses */
        lo = ap_lo; hi_ = ap_hi;
        if (id < 0) { ap_mb("unknown function '"); ap_ms(ap_id); ap_ms("'"); return ap_pfail(ap_msg); }
        ap_p++; ap_sk();
        while (byte_at(ap_p) != ')') { v = ap_expr(); ap_ph(v); na++; if (!ap_tok(',')) break; }
        if (!ap_tok(')')) return ap_syn();
        if (na < lo || na > hi_) {
            ap_mb(ap_fname(id)); ap_ms(" takes "); ap_ms(lo == 1 ? "1" : lo == 2 ? "2" : "3");
            if (lo != hi_) { ap_ms(" to "); ap_ms(hi_ == 2 ? "2" : hi_ == 3 ? "3" : "8"); }
            ap_ms(" positional arguments");
            ap_hp = base;
            return ap_pfail(ap_msg);
        }
        v = ap_ev ? ap_fcall(id, na, ap_hs + base) : 0;
        ap_hp = base;
        return v;
    }
    if (!ap_ev) { if (ap_chk && !ap_known(ap_id)) { ap_mb("unknown name '"); ap_ms(ap_id); ap_ms("'"); ap_failm(); } return 0; }
    v = ap_name(ap_id);
    if (!ap_found) { ap_mb("unknown name '"); ap_ms(ap_id); ap_ms("'"); return ap_failm(); }
    return v;
}
static int ap_post(void) {
    int v = ap_atom(), i, d0 = ap_dp, c;
    while (1) {
        c = byte_at(ap_p);
        if (c == '[') { ap_p++; ap_sk(); i = ap_expr(); if (!ap_tok(']')) return ap_syn(); v = ap_sub(v, i); }
        else {
            AP_B(c);
            if (c == '.') { ap_p++; ap_sk(); if (!ap_ident()) return ap_syn(); v = ap_attr(v, ap_id); }
            else { AP_B(c); if (c == '(') return ap_pfail("only a function name can be called"); else break; }
        }
        ap_deep();
    }
    ap_dp = d0;
    return v;
}
static int ap_unary(void) {
    int c = byte_at(ap_p), neg = 0, sign = 0, v;
    if (c == '-') { neg = 1; sign = 1; }
    else { __asm__("" : "+r"(c)); if (c == '+') sign = 1; }       /* (apart: clang makes a pair of such tests a br_table, which the lowering lacks) */
    if (sign) {
        ap_p++; ap_sk();
        if (ap_deep()) { ap_dp--; return 0; }
        v = ap_unary();
        ap_dp--;
        if (!ap_ev || v == 0) return 0;
        if (!ap_bnum(v)) { ap_mb("a sign needs a number, not "); ap_ms(ap_kind(v)); return ap_failm(); }
        return neg ? ap_neg(ap_tonum(v)) : ap_tonum(v);
    }
    return ap_post();
}
static int ap_cat(int a, int b) {                  /* the text a then the text b */
    int n = AP_N(a) + AP_N(b), r = ap_new(AP_STR, n, n + 1), i;
    char *d = ap_ar + r + 12;
    for (i = 0; i < AP_N(a); i++) d[i] = AP_S(a)[i];
    for (i = 0; i < AP_N(b); i++) d[AP_N(a) + i] = AP_S(b)[i];
    d[n] = 0;
    return r;
}
/* a op b on numbers, or two texts or two lists for + */
static int ap_arith(int op, int a, int b) {
    int ta, tb, n;
    char s[4];
    if (!ap_ev || a == 0 || b == 0) return 0;
    ta = ap_ty(a); tb = ap_ty(b);
    if (op == '+' && ta == AP_STR && tb == AP_STR) {
        n = AP_N(a) + AP_N(b);
        if (n > AP_TXT) { ap_mb("a text is at most 8192 characters"); return ap_failm(); }
        return ap_cat(a, b);
    }
    if (op == '+' && ta == AP_LIST && tb == AP_LIST) {
        int r, i, na = AP_N(a);
        n = na + AP_N(b);
        r = ap_list(n);
        if (ap_bad) return 0;
        for (i = 0; i < na; i++) AP_L(r)[i] = AP_L(a)[i];
        for (i = na; i < n; i++) AP_L(r)[i] = AP_L(b)[i - na];
        return ap_seal(r, n);
    }
    if (!ap_bnum(a) || !ap_bnum(b)) {
        s[0] = op == 'f' ? '/' : op; s[1] = op == 'f' ? '/' : 0; s[2] = 0; s[3] = 0;
        ap_mb("cannot use "); ap_ms(s); ap_ms(" on "); ap_ms(ap_kind(a)); ap_ms(" and "); ap_ms(ap_kind(b));
        return ap_failm();
    }
    a = ap_tonum(a); b = ap_tonum(b);
    if (op == '+') return ap_addsub(a, b, 0);
    if (op == '-') return ap_addsub(a, b, 1);
    if (op == '*') return ap_mul(a, b);
    if (ap_nzero(AP_DG(b), AP_ND)) { ap_fail("division by zero"); return 0; }
    return ap_divnum(a, b, op == '/' ? 0 : op == 'f' ? 1 : 2);
}
static int ap_term(void) {
    int a = ap_unary(), b, op, d0 = ap_dp;
    while (1) {
        op = byte_at(ap_p);
        if (op == '/') { if (byte_at(ap_p + 1) == '/') { op = 'f'; ap_p++; } }
        else { AP_B(op); if (op != '*') { AP_B(op); if (op != '%') break; } }
        ap_p++;
        if (byte_at(ap_p) == '*') return ap_pfail("** cannot be used in an expression");
        ap_sk(); ap_deep();
        b = ap_unary();
        a = ap_arith(op, a, b);
    }
    ap_dp = d0;
    return a;
}
static int ap_sum(void) {
    int a = ap_term(), b, op, d0 = ap_dp;
    while (byte_at(ap_p) == '+' || byte_at(ap_p) == '-') {
        op = byte_at(ap_p); ap_p++; ap_sk(); ap_deep();
        b = ap_term();
        a = ap_arith(op, a, b);
    }
    ap_dp = d0;
    return a;
}
static int ap_lt(int a, int b) {                   /* a < b on two numbers or two texts: -1, 0, 1 */
    int ta = ap_ty(a), tb = ap_ty(b), i;
    if (ap_bnum(a) && ap_bnum(b)) return ap_cmpn(a, b);
    if (ta == AP_STR && tb == AP_STR) {
        for (i = 0; ; i++) { int x = byte_at(AP_S(a) + i), y = byte_at(AP_S(b) + i); if (x != y) return x < y ? -1 : 1; if (!x) return 0; }
    }
    ap_mb("cannot compare "); ap_ms(ap_kind(a)); ap_ms(" with "); ap_ms(ap_kind(b));
    ap_failm();
    return 0;
}
static int ap_has_text(int h, int n) {              /* the text n is in the text h */
    int i, j, hn = AP_N(h), nn = AP_N(n);
    for (i = 0; i + nn <= hn; i++) {
        for (j = 0; j < nn && AP_S(h)[i + j] == AP_S(n)[j]; j++) ;
        if (j == nn) return 1;
    }
    return 0;
}
static int ap_in(int a, int b) {
    int t = ap_ty(b), i;
    if (a == 0 || b == 0) return 0;
    if (t == AP_STR) { if (ap_ty(a) != AP_STR) { ap_fail("'in' on text needs a text"); return 0; } return ap_has_text(b, a); }
    if (t == AP_OBJ) { if (ap_ty(a) != AP_STR) return 0; ap_member(b, AP_S(a), AP_N(a)); return ap_has; }
    if (t == AP_LIST) { for (i = 0; i < AP_N(b); i++) if (ap_same(a, AP_L(b)[i])) return 1; return 0; }
    ap_mb("cannot use 'in' on "); ap_ms(ap_kind(b));
    ap_failm();
    return 0;
}
/* a comparison, chained: the rest is only read once one has failed */
static int ap_cmp(void) {
    int a = ap_sum(), b, op, ok, res = 2, d0 = ap_dp;
    while (1) {
        const char *q = ap_p;
        int c = byte_at(ap_p), d = byte_at(ap_p + 1);
        op = 0;
        if (c == '=' && d == '=') { op = 'e'; ap_p = ap_p + 2; }
        else if (c == '!' && d == '=') { op = 'n'; ap_p = ap_p + 2; }
        else if (c == '<' || c == '>') { op = c == '<' ? 'l' : 'g'; ap_p++; if (d == '=') { op = op - 'a' + 'A'; ap_p++; } }
        else if (ap_kw("in")) op = 'i';
        else if (ap_kw("not")) { if (!ap_kw("in")) { ap_p = q; break; } op = 'o'; }
        if (!op) break;
        ap_sk(); ap_deep();
        if (res == 0) { int sv = ap_ev; ap_ev = 0; b = ap_sum(); ap_ev = sv && !ap_bad; continue; }
        b = ap_sum();
        if (!ap_ev) { res = 1; continue; }
        if (op == 'e') ok = ap_same(a, b);
        else if (op == 'n') ok = !ap_same(a, b);
        else if (op == 'i') ok = ap_in(a, b);
        else if (op == 'o') ok = !ap_in(a, b);
        else if (a == 0 || b == 0) ok = 0;
        else { c = ap_lt(a, b); ok = op == 'l' ? c < 0 : op == 'L' ? c <= 0 : op == 'g' ? c > 0 : c >= 0; }
        res = ok ? 1 : 0;
        a = b;
    }
    ap_dp = d0;
    return res == 2 ? a : res ? 2 : 1;
}
static int ap_not(void) {
    int v;
    if (ap_kw("not")) {
        if (ap_deep()) { ap_dp--; return 0; }
        v = ap_not();
        ap_dp--;
        return ap_ev ? (ap_truth(v) ? 1 : 2) : 0;
    }
    return ap_cmp();
}
static int ap_and(void) {
    int a = ap_not();
    while (ap_kw("and")) {
        if (!ap_ev || !ap_truth(a)) { int sv = ap_ev; ap_ev = 0; ap_not(); ap_ev = sv && !ap_bad; }
        else a = ap_not();
    }
    return a;
}
static int ap_or(void) {
    int a = ap_and();
    while (ap_kw("or")) {
        if (!ap_ev || ap_truth(a)) { int sv = ap_ev; ap_ev = 0; ap_and(); ap_ev = sv && !ap_bad; }
        else a = ap_and();
    }
    return a;
}
static int ap_expr(void) {
    int ev0 = ap_ev, a, c;
    const char *e0 = ap_bad, *eb;
    if (ap_deep()) { ap_dp--; return 0; }
    a = ap_or();
    if (ap_kw("if")) {
        eb = ap_bad;
        if (eb != e0 && !ap_psyn) { ap_bad = e0; ap_ev = ev0; }       /* an error of the body waits for the test: Python never computes it when the test is false */
        c = ap_or();
        if (!ap_kw("else")) return ap_syn();
        if (ap_bad != e0 || !ev0 || ap_truth(c)) {
            ap_skip();
            if (eb != e0 && !ap_bad) { ap_bad = eb; ap_ev = 0; }
            ap_dp--;
            return ap_bad ? 0 : a;
        }
        a = ap_expr();
    }
    ap_dp--;
    return a;
}
/* the value of the expression text s (without its "="), or 0 with ap_bad */
static int ap_run(const char *s) {
    int v;
    ap_psyn = 0;
    if (slen(s) > 500) { ap_pfail("an expression is at most 500 characters"); return 0; }
    ap_p = s; ap_ev = 1; ap_dp = 0; ap_sk();
    v = ap_expr();
    if (byte_at(ap_p)) ap_syn();
    ap_ev = 1;
    return ap_bad ? 0 : v;
}

/* ---- the functions of the language: name, fewest and most arguments, in the order of ap_fcall's numbers */
static const char ap_ft[] = "abs11 floor11 ceil11 round12 clamp33 int11 num11 min18 max18 sum11 len11 str11 fmt12 bytes11 pct12 dur11 clock12 upper11 lower11 strip11 "
    "replace33 split22 join12 contains22 startswith22 slice23 pad22 push33 col22 sort23 filter33 toggle22 find33 get23 keys11 if_none22 json12";
static int ap_fo[40], ap_nfn;                               /* where each name starts in ap_ft (made on the first lookup, so a lookup does not walk the 400 bytes) */
static void ap_fomk(void) {
    int p = 0;
    ap_nfn = 0;
    while (ap_ft[p]) { ap_fo[ap_nfn] = p; ap_nfn++; while (ap_ft[p] && ap_ft[p] != ' ') p++; if (ap_ft[p]) p++; }
}
static const char *ap_fname(int id) {
    static char nm[16];
    int p, n;
    if (!ap_nfn) ap_fomk();
    p = ap_fo[id];
    for (n = 0; ap_ft[p] > '9'; n++) { nm[n] = ap_ft[p]; p++; }
    nm[n] = 0;
    return nm;
}
static int ap_fn(const char *name) {
    int k, n, p, c0 = byte_at(name);
    if (!ap_nfn) ap_fomk();
    for (k = 0; k < ap_nfn; k++) {
        p = ap_fo[k];
        if (ap_ft[p] != c0) continue;                         /* (the first letter tells most names apart) */
        for (n = 0; name[n] && ap_ft[p + n] == name[n]; n++) ;
        if (!name[n] && ap_ft[p + n] >= '0' && ap_ft[p + n] <= '9') { ap_lo = ap_ft[p + n] - '0'; ap_hi = ap_ft[p + n + 1] - '0'; return k; }
    }
    ap_lo = ap_hi = 0;
    return -1;
}
static int ap_need(const char *fn, const char *what, int v) { ap_mb(fn); ap_ms(" needs "); ap_ms(what); ap_ms(", not "); ap_ms(ap_kind(v)); return ap_failm(); }
static int ap_num(int v, const char *what) { if (ap_bnum(v)) return ap_tonum(v); ap_need(what, "a number", v); return ap_nnew(0); }
static int ap_numc(int v, const char *what) { return v > 2 && ap_ty(v) == AP_NUM ? v : ap_num(v, what); }      /* (a number as it is held, compact or not) */
static int ap_cpy(int x) { int r, i; x = ap_tonum(x); r = ap_nnew(AP_N(x)); for (i = 0; i < AP_ND; i++) ap_ar[r + 12 + i] = ap_ar[x + 12 + i]; return r; }
static int ap_inc(int r) {                                   /* one more in the units place of the magnitude */
    int i, k;
    for (i = AP_IP - 1; i >= 0; i--) { k = ap_ar[r + 12 + i] + 1; ap_ar[r + 12 + i] = k >= 10 ? 0 : k; if (k < 10) return r; }
    return ap_big();
}
static int ap_trunc(int x, int up) {                         /* the whole part; up: one further from zero when something was cut (floor of a negative, ceil of a positive) */
    int r, i, cut;
    x = ap_tonum(x); r = ap_cpy(x); cut = !ap_nzero(AP_DG(x) + AP_IP, 9);
    for (i = AP_IP; i < AP_ND; i++) ap_ar[r + 12 + i] = 0;
    if (cut && up) ap_inc(r);
    AP_N(r) = ap_nneg(r);
    return r;
}
static int ap_cps(int s) { int n = 0, b, c; for (b = 0; (c = byte_at(AP_S(s) + b)); b++) if (c < 128 || c >= 192) n++; return n; }
static int ap_off(int s, int k) {                            /* the byte where code point k starts (the end for k at or past the count) */
    int b = 0, c;
    while (k > 0 && AP_S(s)[b]) { b++; while ((c = byte_at(AP_S(s) + b)) >= 128 && c < 192) b++; k--; }
    return b;
}
static int ap_substr(int s, int from, int to) { return ap_str(AP_S(s) + from, to - from); }
static int ap_list_of(int v, const char *fn) { if (v == 0) return ap_list(0); if (ap_ty(v) == AP_LIST) return v; ap_need(fn, "a list", v); return ap_list(0); }
static int ap_cellx(int row, int i, int ci) {                /* column i of a row: a list takes a whole number (ci, which the caller read once), an object a key */
    int t = ap_ty(row), n;
    if (t == AP_OBJ) return ap_ty(i) == AP_STR ? ap_member(row, AP_S(i), AP_N(i)) : 0;
    if (t != AP_LIST || ap_ty(i) == AP_STR) return 0;
    n = AP_N(row);
    if (ci < 0) ci = ci + n;
    return ci < 0 || ci >= n ? 0 : AP_L(row)[ci];
}
static int ap_cell(int row, int i) { return ap_cellx(row, i, ap_ty(row) == AP_LIST && ap_ty(i) != AP_STR ? ap_int(i, "a column") : 0); }
static int ap_col(int i, const char *fn) { if (ap_ty(i) == AP_STR) return i; ap_int(i, fn); return i; }   /* a key, or a whole number (checked) */
static int ap_mklist(int base, int n) {                      /* the n handles on the handle stack from base, as a list */
    int r = ap_list(n), i;
    if (ap_bad) return 0;
    for (i = 0; i < n; i++) AP_L(r)[i] = ap_hs[base + i];
    ap_hp = base;
    return ap_seal(r, n);
}
/* ---- a stable merge sort of the n handles at ap_hs[base]: ap_sm 0 sorts rows, given as their places in the list of keys ap_kp (the sort key of each row, read once: 0 for a row that has none), ascending or descending when ap_sd; 1 sorts texts */
static int ap_sm, ap_sci, ap_sd;                    /* ap_sci: the column as a whole number, read once when it is not a key */
static int *ap_kp;
static int ap_kc(int x, int y) {                              /* the order of two sort keys: numbers first, then texts (anything else is the empty text) */
    int nx, ny, i, a, b;
    if (x > 2 && y > 2 && AP_W(x, 0) == AP_NUM && AP_W(y, 0) == AP_NUM && AP_W(x, 2) == 1 && AP_W(y, 2) == 1) return ap_ccmp(x, y);       /* (two compact numbers: most keys) */
    nx = ap_bnum(x); ny = ap_bnum(y);
    if (nx != ny) return nx ? -1 : 1;
    if (nx) return ap_cmpn(x, y);
    for (i = 0; ; i++) {
        a = ap_ty(x) == AP_STR ? byte_at(AP_S(x) + i) : 0; b = ap_ty(y) == AP_STR ? byte_at(AP_S(y) + i) : 0;
        if (a != b) return a < b ? -1 : 1;
        if (!a) return 0;
    }
}
static int ap_before(int y, int x) {                          /* y goes strictly before x */
    int c = ap_sm ? ap_kc(y, x) : ap_kc(ap_kp[y], ap_kp[x]);
    return ap_sd ? c > 0 : c < 0;
}
static void ap_msort(int base, int n) {
    int w, lo, mid, hi_, i, j, k;
    int *a = ap_hs + base, *t = ap_hs + base + n;
    if (base + 2 * n > AP_HS) { ap_fail("a value is too big"); return; }
    for (i = 1; i < n && !ap_before(a[i], a[i - 1]); i++) ;      /* (already in order, which a stable sort leaves as it is: the host sends the processes sorted by cpu) */
    if (i >= n) return;
    for (w = 1; w < n; w = w + w) {
        for (lo = 0; lo < n; lo = lo + w + w) {
            mid = lo + w < n ? lo + w : n; hi_ = mid + w < n ? mid + w : n;
            i = lo; j = mid;
            for (k = lo; k < hi_; k++) {
                if (i < mid && (j >= hi_ || !ap_before(a[j], a[i]))) { t[k] = a[i]; i++; } else { t[k] = a[j]; j++; }
            }
        }
        for (k = 0; k < n; k++) a[k] = t[k];
    }
}
static int ap_inset(int c) {                                  /* a letter clock knows after a % */
    if (c == '%') return 1;
    AP_B(c); if (c == 'H') return 1;
    AP_B(c); if (c == 'M') return 1;
    AP_B(c); if (c == 'S') return 1;
    AP_B(c); if (c == 'd') return 1;
    AP_B(c); if (c == 'm') return 1;
    AP_B(c); if (c == 'Y') return 1;
    AP_B(c); if (c == 'a') return 1;
    AP_B(c); return c == 'b';
}
static void ap_o2(char *o, int *n, int v) { o[*n] = '0' + tmk_div(v, 10); o[*n + 1] = '0' + tmk_mod(v, 10); *n = *n + 2; }
static int ap_clock(int tv, int f) {                         /* time tv (seconds since 1970) in format f, local time by the offset `now` came with */
    static const char dn[] = "SunMonTueWedThuFriSat", mn[] = "JanFebMarAprMayJunJulAugSepOctNovDec";
    char o[96];
    const char *fm = f ? AP_S(f) : "%H:%M:%S";
    int n = 0, i, c, days, rem, z, era, yoe, y, doy, mp, d, m, wd;
    if (f && (ap_ty(f) != AP_STR || AP_N(f) > 64)) { ap_mb("clock takes a format of %H %M %S %d %m %Y %a %b %%"); return ap_failm(); }
    for (i = 0; fm[i]; i++) if (fm[i] == '%') { i++; if (!ap_inset(byte_at(fm + i))) { ap_mb("clock takes a format of %H %M %S %d %m %Y %a %b %%"); return ap_failm(); } }
    tv = ap_num(tv, "clock");
    if (!ap_nzero(AP_DG(tv), 8)) { ap_fail("clock takes seconds since 1970"); return 0; }     /* under 4e10, as the python engine */
    tv = ap_trunc(tv, AP_N(tv));                                  /* whole seconds, the floor */
    tv = ap_addsub(tv, ap_nint(ap_tz), 0);
    days = ap_int(ap_arith('f', tv, ap_nint(86400)), "clock");
    rem = ap_int(ap_arith('%', tv, ap_nint(86400)), "clock");
    wd = tmk_mod(tmk_mod(days, 7) + 11, 7);
    z = days + 719468; era = tmk_div(z, 146097); z = z - tmk_mul(era, 146097);
    yoe = tmk_div(z - tmk_div(z, 1460) + tmk_div(z, 36524) - tmk_div(z, 146096), 365);
    y = yoe + tmk_mul(era, 400);
    doy = z - (tmk_mul(365, yoe) + tmk_div(yoe, 4) - tmk_div(yoe, 100));
    mp = tmk_div(tmk_mul(5, doy) + 2, 153);
    d = doy - tmk_div(tmk_mul(153, mp) + 2, 5) + 1;
    m = mp < 10 ? mp + 3 : mp - 9;
    if (m <= 2) y++;
    for (i = 0; fm[i] && n < 80; i++) {
        c = byte_at(fm + i);
        if (c != '%') { o[n] = c; n++; continue; }
        i++; c = byte_at(fm + i);
        if (c == 'H') ap_o2(o, &n, tmk_div(rem, 3600));
        else if (c == 'M') ap_o2(o, &n, tmk_div(tmk_mod(rem, 3600), 60));
        else if (c == 'S') ap_o2(o, &n, tmk_mod(rem, 60));
        else if (c == 'd') ap_o2(o, &n, d);
        else if (c == 'm') ap_o2(o, &n, m);
        else if (c == 'Y') { ap_o2(o, &n, tmk_div(y, 100)); ap_o2(o, &n, tmk_mod(y, 100)); }
        else if (c == 'a') { for (z = 0; z < 3; z++) { o[n] = dn[tmk_mul(wd, 3) + z]; n++; } }
        else if (c == 'b') { for (z = 0; z < 3; z++) { o[n] = mn[tmk_mul(m - 1, 3) + z]; n++; } }
        else { o[n] = '%'; n++; }
    }
    return ap_str(o, n);
}
/* ---- compact numbers shown and rounded on their limbs (fmt, pct, round, bytes): no 27 digit form is made */
static int ap_cp(int v) { return AP_ISC(v) ? v : ap_pack(AP_N(v), AP_DG(v)); }      /* a number as a compact one */
static int ap_rl9(char *d, int dg, int *h, int *l) {      /* the nine fraction digits d (as text) rounded half up at dg < 9 places and cleared past them; the carry goes into the whole part l, h. 0 (and ap_bad) when it does not fit */
    int i, k = d[dg] >= '5';
    for (i = dg; i < 9; i++) d[i] = '0';
    for (i = dg - 1; k && i >= 0; i--) { if (d[i] == '9') d[i] = '0'; else { d[i]++; k = 0; } }
    if (k) { *l = *l + 1; if (*l == 1000000000) { *l = 0; *h = *h + 1; if (*h == 1000000000) return ap_big(); } }
    return 1;
}
/* the limbs h, l, f of a magnitude (neg: a minus before it) with exactly dg fraction digits (rounded half up), into o: its length. A negative that rounds to zero keeps its sign, as python's format does ("-0", "-0.00") */
static int ap_flimbs(int neg, int h, int l, int f, int dg, char *o) {
    char d[9];
    int n = 0, i;
    ap_l9(d, f);
    if (dg < 9 && !ap_rl9(d, dg, &h, &l)) return 0;
    if (neg) { o[0] = '-'; n = 1; }
    if (h) { n = n + fmt_int(o + n, h); n = n + ap_l9(o + n, l); } else n = n + fmt_int(o + n, l);
    if (dg) { o[n] = '.'; n++; for (i = 0; i < dg; i++) { o[n] = i < 9 ? d[i] : '0'; n++; } }
    return n;
}
/* the digits of x with exactly dg fraction digits (rounded half up), into o: its length */
static int ap_fixed(int x, int dg, char *o) { x = ap_cp(x); return ap_flimbs(AP_N(x), AP_L(x)[0], AP_L(x)[1], AP_L(x)[2], dg, o); }
static int ap_cround(int x, int dg) {                 /* x rounded half up (away from zero) at dg < 9 fraction digits: a compact number */
    char d[9];
    int h, l, f, i;
    x = ap_cp(x);
    h = AP_L(x)[0]; l = AP_L(x)[1]; f = AP_L(x)[2];
    if (!f) return x;
    ap_l9(d, f);
    if (!ap_rl9(d, dg, &h, &l)) return 0;
    for (f = 0, i = 0; i < 9; i++) f = (f << 3) + (f << 1) + d[i] - '0';
    return ap_cnew(AP_N(x), h, l, f);
}
/* floor(X / 1024) for X = p[0] 10^18 + p[1] 10^9 + p[2] (limbs below 10^9), in place: the rest of a limb goes into the next, rem 10^9 + v = 1024 (976562 rem) + (v + 512 rem) */
#define AP_D1(S, K) if (w >= (S)) { w = w - (S); q = q + (K); __asm__ volatile("" : "+r"(w), "+r"(q)); }
static void ap_d1024(int *p) {
    int rem = 0, k, q, w;
    for (k = 0; k < 3; k++) {
        w = p[k]; q = 0;
        if (rem) { w = w + (rem << 9); q = rem * 976562; }
        AP_D1(536870912, 524288) AP_D1(268435456, 262144) AP_D1(134217728, 131072) AP_D1(67108864, 65536) AP_D1(33554432, 32768)
        AP_D1(16777216, 16384) AP_D1(8388608, 8192) AP_D1(4194304, 4096) AP_D1(2097152, 2048) AP_D1(1048576, 1024)
        AP_D1(524288, 512) AP_D1(262144, 256) AP_D1(131072, 128) AP_D1(65536, 64) AP_D1(32768, 32)
        AP_D1(16384, 16) AP_D1(8192, 8) AP_D1(4096, 4) AP_D1(2048, 2) AP_D1(1024, 1)
        p[k] = q; rem = w;
    }
}
static int ap_ws_byte(int c) { if (c == ' ') return 1; AP_B(c); return c >= 9 && c <= 13; }      /* (apart: the pair is a bit test, a shift by the byte) */
static int ap_to_num(int x) {                                /* a text that holds a number is that number, any other text is None */
    const char *t;
    int n, k = 0;
    if (ap_ty(x) != AP_STR) return x;
    t = AP_S(x); n = AP_N(x);
    while (k < n && ap_ws_byte(byte_at(t + k))) k++;
    while (n > k && ap_ws_byte(byte_at(t + n - 1))) n--;
    return AP_N(x) > 64 || n == k ? 0 : ap_pnum(t + k, n - k, 0);
}
static int ap_digits(int d, const char *what) { d = ap_int(d, what); if (d < 0 || d > 12) { ap_mb(what); ap_ms(" is 0 to 12"); ap_failm(); return 0; } return d; }
static int ap_sjoin(int *parts, int n, int sep) {   /* the texts parts[0..n) with sep between: one text, at most 8192 bytes (counted before it is made) */
    int tot = 0, i, k, r, w = 0;
    char *o;
    for (i = 0; i < n; i++) tot = tot + AP_N(parts[i]);
    if (sep) tot = tot + tmk_mul(n > 0 ? n - 1 : 0, AP_N(sep));
    if (tot > AP_TXT) { ap_mb("a text is at most 8192 characters"); return ap_failm(); }
    r = ap_new(AP_STR, tot, tot + 1);
    o = ap_ar + r + 12;
    for (i = 0; i < n; i++) {
        if (i && sep) for (k = 0; k < AP_N(sep); k++) { o[w] = AP_S(sep)[k]; w++; }
        for (k = 0; k < AP_N(parts[i]); k++) { o[w] = AP_S(parts[i])[k]; w++; }
    }
    o[w] = 0;
    return r;
}
static int ap_find(int h, int n, int from) {                  /* where the text n is in the text h at or after byte `from`, -1 when it is not */
    int i, j, hn = AP_N(h), nn = AP_N(n);
    for (i = from; i + nn <= hn; i++) {
        for (j = 0; j < nn && AP_S(h)[i + j] == AP_S(n)[j]; j++) ;
        if (j == nn) return i;
    }
    return -1;
}
static int ap_json_fn(int x, int path) {
    static const char dot[] = ".";
    int n;
    if (x == 0) return 0;
    if (ap_ty(x) != AP_STR) return ap_need("json", "text", x);
    if (path && ap_ty(path) != AP_STR) return ap_need("json", "a path of text", path);
    if (path && !js_path_ok(AP_S(path))) { ap_fail("json: a path is . or parts joined by a dot"); return 0; }
    js_np = 1; js_pa[0] = path ? AP_S(path) : dot;
    n = js_check(AP_S(x), AP_N(x));
    js_np = 0;
    if (n >= 0) { ap_mb("json: bad JSON at byte "); { char b[12]; b[fmt_int(b, n)] = 0; ap_ms(b); } return ap_failm(); }
    if (!js_hit[0]) return 0;
    ap_jp = js_hit[0];
    return ap_load(0);
}
#define FN(k) AP_B(id); if (id == (k))
__attribute__((noinline)) static int ap_fcall(int id, int na, int *a) {
    int x = a[0], y = na > 1 ? a[1] : 0, z = na > 2 ? a[2] : 0, r, i, n, k, base = ap_hp, c;
    char b[48];
    FN(0) { if (!x) return 0; r = ap_cpy(ap_num(x, "abs")); AP_N(r) = 0; return r; }
    FN(1) { if (!x) return 0; x = ap_num(x, "floor"); return ap_trunc(x, AP_N(x)); }
    FN(2) { if (!x) return 0; x = ap_num(x, "ceil"); return ap_trunc(x, !AP_N(x)); }
    FN(3) {
        if (!x) return 0;
        n = na > 1 ? ap_int(y, "round's digits") : 0;
        if (n < 0 || n > 15) { ap_fail("round keeps 0 to 15 digits"); return 0; }
        x = ap_numc(x, "round");
        return n >= 9 ? x : ap_cround(x, n);
    }
    FN(4) {
        if (!x) return 0;
        x = ap_numc(x, "clamp"); y = ap_numc(y, "clamp"); z = ap_numc(z, "clamp");
        if (ap_cmpn(z, x) < 0) x = z;
        return ap_cmpn(y, x) > 0 ? y : x;
    }
    FN(5) { x = ap_to_num(x); if (!x) return 0; return ap_trunc(ap_num(x, "int"), 0); }
    FN(6) { x = ap_to_num(x); if (!x) return 0; return ap_num(x, "num"); }
    FN(7) goto minmax;
    FN(8) goto minmax;
    FN(9) {
        x = ap_list_of(x, "sum"); r = ap_nnew(0);
        for (i = 0; i < AP_N(x); i++) if (AP_L(x)[i]) r = ap_addsub(r, ap_num(AP_L(x)[i], "sum"), 0);
        return r;
    }
    FN(10) {
        if (!x) return ap_nnew(0);
        if (ap_ty(x) == AP_STR) return ap_nint(ap_cps(x));
        if (ap_ty(x) == AP_LIST || ap_ty(x) == AP_OBJ) return ap_nint(AP_N(x));
        return ap_need("len", "text or a list", x);
    }
    FN(11) return ap_txt(x, "str");
    FN(12) {
        if (!x) return ap_cstr("-");
        if (ap_ty(x) == AP_STR) return x;
        x = ap_numc(x, "fmt");
        return ap_str(b, ap_fixed(x, na > 1 ? ap_digits(y, "fmt digits") : 0, b));
    }
    FN(13) {
        static const char un[] = "B KBMBGBTB";
        int l3[3];
        if (!x) return ap_cstr("-");
        x = ap_cp(ap_numc(x, "bytes"));
        for (i = 0; i < 3; i++) l3[i] = AP_L(x)[i];
        for (i = 0; i < 4 && (l3[0] || l3[1] >= 1024); i++) ap_d1024(l3);
        n = 0;
        if (AP_N(x)) { b[0] = '-'; n = 1; }
        n = n + ap_flimbs(0, l3[0], l3[1], l3[2], i && !l3[0] && l3[1] < 10 ? 1 : 0, b + n);
        b[n] = ' '; b[n + 1] = un[i << 1]; n = n + 2;
        if (i) { b[n] = un[(i << 1) + 1]; n++; }
        return ap_str(b, n);
    }
    FN(14) {
        if (!x) return ap_cstr("-");
        x = ap_numc(x, "pct");
        n = ap_fixed(x, na > 1 ? ap_digits(y, "pct digits") : 0, b);
        b[n] = '%';
        return ap_str(b, n + 1);
    }
    FN(15) {
        if (!x) return ap_cstr("-");
        x = ap_num(x, "dur");
        n = AP_N(x) ? 0 : ap_int(ap_trunc(x, 0), "dur");
        i = tmk_div(n, 86400); n = n - tmk_mul(i, 86400);          /* days, then the hours, minutes, seconds that are left */
        k = tmk_div(n, 3600); n = n - tmk_mul(k, 3600);
        c = tmk_div(n, 60); n = n - tmk_mul(c, 60);
        r = 0;
        if (i) { r = fmt_int(b, i); b[r] = 'd'; b[r + 1] = ' '; r = r + 2 + fmt_int(b + r + 2, k); b[r] = 'h'; r++; }
        else if (k) { r = fmt_int(b, k); b[r] = 'h'; b[r + 1] = ' '; r = r + 2; b[r] = '0' + tmk_div(c, 10); b[r + 1] = '0' + tmk_mod(c, 10); b[r + 2] = 'm'; r = r + 3; }
        else if (c) { r = fmt_int(b, c); b[r] = 'm'; b[r + 1] = ' '; r = r + 2; b[r] = '0' + tmk_div(n, 10); b[r + 1] = '0' + tmk_mod(n, 10); b[r + 2] = 's'; r = r + 3; }
        else { r = fmt_int(b, n); b[r] = 's'; r++; }
        return ap_str(b, r);
    }
    FN(16) { if (!x) return ap_cstr("-"); return ap_clock(x, na > 1 ? y : 0); }
    FN(17) goto casefn;
    FN(18) goto casefn;
    FN(19) goto casefn;
    FN(20) {
        x = ap_txt(x, "replace"); y = ap_txt(y, "replace"); z = ap_txt(z, "replace");
        if (!AP_N(y)) { ap_fail("replace needs something to look for"); return 0; }
        for (n = 0, i = 0; (k = ap_find(x, y, i)) >= 0; i = k + AP_N(y)) n++;
        if (AP_N(x) + tmk_mul(n, AP_N(z) - AP_N(y)) > AP_TXT) { ap_mb("a text is at most 8192 characters"); return ap_failm(); }
        k = AP_N(x) + tmk_mul(n, AP_N(z) - AP_N(y));              /* the text is built in place: no handle for a piece, however many matches there are */
        r = ap_new(AP_STR, k, k + 1);
        for (c = 0, i = 0; ; i = k + AP_N(y)) {
            k = ap_find(x, y, i);
            n = k < 0 ? AP_N(x) : k;
            for (; i < n; i++) { ap_ar[r + 12 + c] = AP_S(x)[i]; c++; }
            if (k < 0) break;
            for (n = 0; n < AP_N(z); n++) { ap_ar[r + 12 + c] = AP_S(z)[n]; c++; }
        }
        ap_ar[r + 12 + c] = 0;
        return r;
    }
    FN(21) {
        x = ap_txt(x, "split"); y = ap_txt(y, "split");
        if (!AP_N(y)) { ap_fail("split needs a separator"); return 0; }
        for (i = 0; (k = ap_find(x, y, i)) >= 0; i = k + AP_N(y)) { ap_ph(ap_substr(x, i, k)); if (ap_hp - base >= AP_LST) break; }
        ap_ph(ap_substr(x, i, AP_N(x)));
        return ap_mklist(base, ap_hp - base);
    }
    FN(22) {
        x = ap_list_of(x, "join"); y = na > 1 ? ap_txt(y, "join") : 0;
        for (i = 0; i < AP_N(x); i++) { ap_ph(ap_txt(AP_L(x)[i], "join")); }
        r = ap_sjoin(ap_hs + base, ap_hp - base, y);
        ap_hp = base;
        return r;
    }
    FN(23) { x = a[1]; y = a[0]; return ap_in(x, y) ? 2 : 1; }
    FN(24) { x = ap_txt(x, "startswith"); y = ap_txt(y, "startswith"); return AP_N(y) <= AP_N(x) && ap_find(x, y, 0) == 0 ? 2 : 1; }
    FN(25) {
        if (!x) return 0;
        if (ap_ty(x) != AP_STR && ap_ty(x) != AP_LIST) return ap_need("slice", "text or a list", x);
        n = ap_ty(x) == AP_STR ? ap_cps(x) : AP_N(x);
        i = y ? ap_int(y, "slice") : 0; k = z ? ap_int(z, "slice") : n;
        if (i < 0) { i = i + n; if (i < 0) i = 0; } else if (i > n) i = n;
        if (k < 0) { k = k + n; if (k < 0) k = 0; } else if (k > n) k = n;
        if (k < i) k = i;
        if (ap_ty(x) == AP_STR) return ap_substr(x, ap_off(x, i), ap_off(x, k));
        for (c = i; c < k; c++) { ap_ph(AP_L(x)[c]); }
        return ap_mklist(base, k - i);
    }
    FN(26) {
        x = ap_txt(x, "pad"); n = ap_int(y, "pad");
        if (n > AP_TXT || n < -AP_TXT) { ap_mb("a text is at most 8192 characters"); return ap_failm(); }
        k = ap_cps(x); i = n < 0 ? -n : n;
        if (k >= i) return x;
        r = ap_new(AP_STR, AP_N(x) + i - k, AP_N(x) + i - k + 1);
        for (c = 0; c < i - k; c++) ap_ar[r + 12 + (n < 0 ? c : AP_N(x) + c)] = ' ';
        for (c = 0; c < AP_N(x); c++) ap_ar[r + 12 + (n < 0 ? i - k + c : c)] = AP_S(x)[c];
        ap_ar[r + 12 + AP_N(r)] = 0;
        return r;
    }
    FN(27) {
        x = ap_list_of(x, "push"); n = ap_int(z, "push's max");
        if (n < 1 || n > AP_LST) { ap_fail("push keeps 1 to 1000 items"); return 0; }
        for (i = 0; i < AP_N(x); i++) { ap_ph(AP_L(x)[i]); }
        ap_ph(y);
        k = ap_hp - base > n ? ap_hp - base - n : 0;
        for (i = 0; i < ap_hp - base - k; i++) ap_hs[base + i] = ap_hs[base + k + i];
        return ap_mklist(base, ap_hp - base - k);
    }
    FN(28) {
        x = ap_list_of(x, "col"); y = ap_col(y, "col");
        for (i = 0; i < AP_N(x); i++) { ap_ph(ap_cell(AP_L(x)[i], y)); }
        return ap_mklist(base, AP_N(x));
    }
    FN(29) {
        x = ap_list_of(x, "sort"); y = ap_col(y, "sort");
        ap_sci = ap_ty(y) == AP_STR ? 0 : ap_int(y, "a column");
        n = AP_N(x);
        c = ap_new(AP_LIST, n, 4 * n);                 /* the key of each row, read once (0: the row has none) */
        ap_kp = AP_L(c);
        for (i = 0, k = 0; i < n; i++) {
            ap_kp[i] = ap_cellx(AP_L(x)[i], y, ap_sci);
            if (ap_kp[i]) { if (base + k >= AP_HS) { ap_fail("a value is too big"); return 0; } ap_hs[base + k] = i; k++; }
        }
        ap_sm = 0; ap_sd = na > 2 && ap_truth(z);
        ap_msort(base, k);
        for (i = 0; i < k; i++) ap_hs[base + i] = AP_L(x)[ap_hs[base + i]];
        ap_hp = base + k;
        for (i = 0; i < n; i++) if (!ap_kp[i]) { ap_ph(AP_L(x)[i]); }
        return ap_mklist(base, n);
    }
    FN(30) {
        x = ap_list_of(x, "filter"); y = ap_col(y, "filter"); z = ap_txt(z, "filter");
        if (!AP_N(z)) return x;
        r = ap_new(AP_STR, AP_N(z), AP_N(z) + 1);
        for (i = 0; i <= AP_N(z); i++) { c = byte_at(AP_S(z) + i); ap_ar[r + 12 + i] = c >= 'A' && c <= 'Z' ? c + 32 : c; }
        for (i = 0; i < AP_N(x); i++) {
            k = ap_cell(AP_L(x)[i], y);
            if (!k || (ap_ty(k) != AP_STR && !ap_bnum(k))) continue;
            k = ap_txt(k, "filter");
            c = ap_new(AP_STR, AP_N(k), AP_N(k) + 1);
            for (n = 0; n <= AP_N(k); n++) { int ch = byte_at(AP_S(k) + n); ap_ar[c + 12 + n] = ch >= 'A' && ch <= 'Z' ? ch + 32 : ch; }
            if (ap_find(c, r, 0) >= 0) { ap_ph(AP_L(x)[i]); }
        }
        return ap_mklist(base, ap_hp - base);
    }
    FN(31) {
        x = ap_list_of(x, "toggle");
        for (i = 0; i < AP_N(x); i++) if (!y || !ap_same(y, AP_L(x)[i])) { ap_ph(AP_L(x)[i]); }
        if (y && ap_hp - base == AP_N(x)) {
            if (AP_N(x) >= AP_LST) { ap_mb("a list is at most 1000 items"); ap_hp = base; return ap_failm(); }
            ap_ph(y);
        }
        return ap_mklist(base, ap_hp - base);
    }
    FN(32) {
        x = ap_list_of(x, "find");
        if (!y || !z) return 0;
        y = ap_col(y, "find");
        for (i = 0; i < AP_N(x); i++) if (ap_same(ap_cell(AP_L(x)[i], y), z)) return AP_L(x)[i];
        return 0;
    }
    FN(33) {
        r = 0;
        if (ap_ty(x) == AP_OBJ) { if (ap_ty(y) == AP_STR) r = ap_member(x, AP_S(y), AP_N(y)); }
        else if (ap_ty(x) == AP_LIST && y) { n = ap_int(y, "get"); if (n < 0) n = n + AP_N(x); r = n < 0 || n >= AP_N(x) ? 0 : AP_L(x)[n]; }
        return r ? r : (na > 2 ? z : 0);
    }
    FN(34) {
        if (!x) return ap_list(0);
        if (ap_ty(x) != AP_OBJ) return ap_need("keys", "an object", x);
        for (i = 0; i < AP_N(x); i++) { ap_ph(AP_L(x)[2 * i]); }
        n = ap_hp - base; ap_sm = 1; ap_sd = 0;
        ap_msort(base, n);
        ap_hp = base + n;
        return ap_mklist(base, n > AP_LST ? AP_LST : n);
    }
    FN(35) return x ? x : y;
    return ap_json_fn(x, na > 1 ? y : 0);
minmax:
    if (na == 1 && ap_ty(x) == AP_LIST) { n = AP_N(x); base = 0; r = x; } else { n = na; r = 0; }
    c = 0; k = 0;
    for (i = 0; i < n; i++) {
        y = r ? AP_L(r)[i] : a[i];
        if (!y) continue;
        y = ap_num(y, id == 7 ? "min" : "max");
        if (!c || (id == 7 ? ap_cmpn(y, k) < 0 : ap_cmpn(y, k) > 0)) k = y;
        c = 1;
    }
    return c ? k : 0;
casefn:
    x = ap_txt(x, id == 17 ? "upper" : id == 18 ? "lower" : "strip");
    n = AP_N(x); i = 0;
    if (id == 19) { while (n > 0 && ap_ws_byte(AP_S(x)[n - 1])) n--; while (i < n && ap_ws_byte(AP_S(x)[i])) i++; }
    r = ap_new(AP_STR, n - i, n - i + 1);
    for (k = i; k < n; k++) {
        c = byte_at(AP_S(x) + k);
        if (id == 17 && c >= 'a' && c <= 'z') c = c - 32;
        if (id == 18 && c >= 'A' && c <= 'Z') c = c + 32;
        ap_ar[r + 12 + k - i] = c;
    }
    ap_ar[r + 12 + n - i] = 0;
    return r;
}

static int ap_isx(int v) { return ap_ty(v) == AP_STR && AP_N(v) > 1 && AP_S(v)[0] == '='; }
static int ap_evalv(int v) {                          /* an expression ("=...") is computed, anything else is itself */
    if (!ap_isx(v)) return v;
    ap_bad = 0;
    return ap_run(AP_S(v) + 1);
}
/* ---- a list that is only passed on (`set X = NAME`, `set X = if_none(NAME, LITERAL)`, NAME a file of the window that the event has not read) is kept as its text: the dump copies it, a read of its name parses it.
 * The text is scanned once, as it is copied: only a list that the dump would write back as it reads it is kept (items that are lists, texts with no escape, numbers of at most 18 whole and 9 fraction digits
 * written in the shortest form, true, false, null; blanks are dropped, as is a fraction of zeros: the text of a canonical form), at most 12000 bytes and 1000 items to a list. Any other text is read as usual. */
static const char *ap_sr;                          /* the text being scanned */
static char *ap_sw;                                /* where its canonical form goes */
static int ap_scl(int depth) {                     /* the items of a list, ap_sr just after its `[`, up to and with its `]`: 0 when the text is not one of those */
    const char *s = ap_sr, *st;
    char *w = ap_sw;
    int c, items = 0, nd, nf, neg;
    if (depth >= 8) return 0;
    for (;;) {
        while (byte_at(s) == ' ') s++;
        c = byte_at(s);
        if (c == ']' && !items) break;
        items++;
        if (items > 1000) return 0;
        if (c == '"') {
            *w = c; w++; s++;
            for (;;) {
                c = byte_at(s);
                if (c > '\\') { if (c == 127) return 0; }
                else if (c == '"') break;
                else if (c < ' ' || c == '\\') return 0;
                *w = c; w++; s++;
            }
            *w = c; w++; s++;
        } else {
            AP_B(c);
            if (c == '[') {
                *w = c; w++; s++;
                ap_sr = s; ap_sw = w;
                if (!ap_scl(depth + 1)) return 0;
                s = ap_sr; w = ap_sw;
            } else {
                AP_B(c);
                if (c == 't' || c == 'f' || c == 'n') {
                    const char *lit = c == 't' ? "true" : c == 'f' ? "false" : "null";
                    for (nd = 0; lit[nd]; nd++) { if (byte_at(s + nd) != byte_at(lit + nd)) return 0; *w = lit[nd]; w++; }
                    s = s + nd;
                } else {
                    neg = 0;
                    if (c == '-') { neg = 1; *w = c; w++; s++; c = byte_at(s); }
                    st = s;
                    if (c == '0') { *w = c; w++; s++; nd = 1; }
                    else {
                        while ((unsigned)(c - '0') < 10) { *w = c; w++; s++; c = byte_at(s); }
                        nd = s - st;
                        if (nd < 1 || nd > 18) return 0;
                    }
                    nf = 0;
                    if (c == '.' || byte_at(s) == '.') {
                        *w = '.'; w++; s++;
                        st = s;
                        while ((unsigned)((c = byte_at(s)) - '0') < 10) { *w = c; w++; s++; }
                        nf = s - st;
                        if (nf < 1 || nf > 9) return 0;
                        while (w[-1] == '0') w--;
                        if (w[-1] == '.') { w--; nf = 0; }
                    }
                    if (neg && nd == 1 && w[-1] == '0' && !nf) return 0;
                }
            }
        }
        while (byte_at(s) == ' ') s++;
        c = byte_at(s);
        if (c != ',') { if (c != ']') return 0; break; }
        *w = c; w++; s++;
    }
    *w = ']'; w++; s++;
    ap_sr = s; ap_sw = w;
    return 1;
}
static int ap_wid(const char **pp, char *o) {          /* a name of a file (ap_okname's) at *pp into o, its length (0: there is none) */
    const char *p = *pp;
    int n = 0;
    while (ap_isid(byte_at(p)) && n < 26) { o[n] = byte_at(p); n++; p++; }
    o[n] = 0;
    *pp = p;
    return n && ap_okname(o) ? n : 0;
}
static int ap_litq(const char **pp) {                  /* a literal that cannot fail and costs no value: [], None, True, False, a whole number of nine digits at most, a text of 60 bytes at most with no escape. 0: it is not one */
    const char *p = *pp;
    int c = byte_at(p), n = 0, q;
    if (c == '[') { if (byte_at(p + 1) != ']') return 0; p = p + 2; }
    else if (c == '"' || c == '\'') {
        q = c;
        for (p++; byte_at(p) != q; p++) { n++; if (n > 60 || byte_at(p) < ' ' || byte_at(p) == '\\') return 0; }
        p++;
    } else if (c >= '0' && c <= '9') {
        if (c == '0') p++;
        else for (; byte_at(p) >= '0' && byte_at(p) <= '9'; p++) { n++; if (n > 9) return 0; }
        if (ap_isid(byte_at(p)) || byte_at(p) == '.') return 0;
    } else {
        for (q = 0; q < 3; q++) {
            const char *w = q == 0 ? "None" : q == 1 ? "True" : "False";
            for (n = 0; w[n] && byte_at(p + n) == byte_at(w + n); n++) ;
            if (!w[n]) break;
        }
        if (q == 3 || ap_isid(byte_at(p + n))) return 0;
        p = p + n;
    }
    *pp = p;
    return 1;
}
static int ap_rawset(int src) {                        /* the raw value for the expression src (`=NAME` or `=if_none(NAME, LITERAL)`), 0 when the expression is another one or the file is not such a list */
    const char *p = AP_S(src) + 1;
    char nm[28], path[48];
    int n, v, k, sz;
    if (AP_N(src) > 90) return 0;
    p = js_ws(p);
    n = ap_wid(&p, nm);
    if (!n) return 0;
    p = js_ws(p);
    if (n == 7 && seq(nm, "if_none") && byte_at(p) == '(') {
        p = js_ws(p + 1);
        if (!ap_wid(&p, nm)) return 0;
        p = js_ws(p);
        if (byte_at(p) != ',') return 0;
        p = js_ws(p + 1);
        if (!ap_litq(&p)) return 0;
        p = js_ws(p);
        if (byte_at(p) != ')') return 0;
        p = js_ws(p + 1);
    }
    if (byte_at(p)) return 0;
    n = ap_node(nm);
    if (n) { v = AP_W(n, 2); return v > 2 && AP_W(v, 0) == AP_RAW ? v : 0; }
    for (k = 0; k < 2; k++) {
        const char *dir = k ? "/app/state/" : "/app/data/";
        int j = 0, i;
        for (i = 0; dir[i]; i++) { path[j] = dir[i]; j++; }
        for (i = 0; nm[i]; i++) { path[j] = nm[i]; j++; }
        path[j] = 0;
        sz = ap_rd(path);
        if (sz >= 0) break;
    }
    if (sz < 0) return 0;                              /* (no such name: the expression says so) */
    ap_sr = iobuf;
    v = ap_top + 12;
    ap_sw = ap_ar + v;
    while (byte_at(ap_sr) == ' ') ap_sr++;
    if (sz <= 12000 && ap_top + sz + 13 <= AP_SINK && byte_at(ap_sr) == '[' && (ap_sr++, *ap_sw = '[', ap_sw++, ap_scl(0))) {
        while (byte_at(ap_sr) == ' ') ap_sr++;
        if (!byte_at(ap_sr)) {
            *ap_sw = 0;
            sz = ap_sw - (ap_ar + v);
            v = ap_new(AP_RAW, sz, sz + 1);            /* (the text is where the value will be: nothing moves) */
            ap_envset(nm, v);
            return v;
        }
    }
    v = ap_json(iobuf);                                /* the file is read as a name reads it (the expression finds the node) */
    if (!ap_bad) ap_envset(nm, v);
    return 0;
}
/* ---- the request lines: `@verb {JSON}`, built in a region of tas (the lane never runs it), written to /sys/req after the event has succeeded */
#define AP_RQ 190000
#define AP_LINE 65536                              /* tmk/requests.py's MAX_LINE: a request line is at most that many bytes (without its end of line) */
_Static_assert(AP_RQ <= 8 * TAS_MAXI + 16 * TAS_NSYM, "the request lines run into the tables behind tas's immediates");
_Static_assert(AP_OUT <= 4 * TAS_NSYM + 2 * TAS_HSZ + 4 * TAS_NSYM, "the output runs past the tables behind tas's symbols");
#define ap_rq hi(TAS_IMM_AT)
static int ap_rl, ap_ne, ap_nf, ap_intr;           /* the bytes of request lines, the effects of the event, whether the object has a key, whether a trigger is running */
static void ap_rkey(const char *k);
static void ap_rbeg(const char *verb) { ap_o = ap_rq + ap_rl; ap_oe = ap_rq + AP_RQ; ap_oc('@'); ap_os(verb, slen(verb)); ap_os(" {", 2); ap_nf = 0; if (ap_intr) { ap_rkey("trigger"); ap_os("true", 4); } }      /* (a trigger's request is not the user's own: the host reads the key) */
static void ap_rkey(const char *k) { if (ap_nf) ap_oc(','); ap_nf = 1; ap_oc('"'); ap_os(k, slen(k)); ap_os("\":", 2); }
static void ap_rend(void) {
    ap_os("}\n", 2);
    if (ap_o - (ap_rq + ap_rl) > AP_LINE + 1) ap_fail("a request line is at most 64 KiB");
    ap_rl = ap_o - ap_rq; ap_ne++;
}
static int ap_args;                                /* the values the handler was called with, a list (0: none) */
static char ap_hn[32], ap_path[48];
static int ap_pl, ap_stop, ap_depth;
static const char *ap_rs;                          /* the resume path not yet reached */
static void ap_rcall(const char *k, int cb) {      /* a handler and the values it is called with, computed now: [H, [values]] */
    int w = ap_member(cb, "on", 2), i, v;
    ap_rkey(k); ap_oc('['); ap_dump(w); ap_os(",[", 2);
    w = ap_member(cb, "with", 4);
    if (ap_has && ap_ty(w) == AP_LIST)
        for (i = 0; i < AP_N(w) && !ap_bad; i++) {
            v = ap_evalv(AP_L(w)[i]);
            if (ap_bad) return;
            if (i) ap_oc(',');
            ap_dump(v);
        }
    ap_os("]]", 2);
}
static int ap_slotc(int c) { return c == '_' || c == ' ' || c == '-' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'); }
static int ap_slot(const char *p, char *b) {       /* the name of the {slot} at p into b, and its length (0: none there) */
    int k = 0;
    if (byte_at(p) != '{') return 0;
    while (k < 41 && ap_slotc(byte_at(p + 1 + k))) k++;
    if (k < 1 || k > 40 || byte_at(p + 1 + k) != '}') return 0;
    for (b[k] = 0; k; k--) b[k - 1] = byte_at(p + k);
    return slen(b);
}
static void ap_slots(const char *t) {              /* "slots": {name: value} for each {name} of the template: the values of the line's words, which the host puts in */
    const char *p, *r;
    char b[44];
    int k, v, first = 1;
    ap_oc('{');
    for (p = t; *p; p++) {
        k = ap_slot(p, b);
        if (!k) continue;
        for (r = t; r < p; r++) if (ap_slot(r, ap_t) == k && seq(ap_t, b)) break;
        if (r < p) { p = p + k + 1; continue; }
        v = ap_name(b);
        if (!ap_found || ap_ty(v) == AP_LIST || ap_ty(v) == AP_OBJ) { ap_mb("missing value for {"); ap_ms(b); ap_ms("}"); ap_failm(); return; }
        if (!first) ap_oc(',');
        first = 0;
        ap_ojs(b, k, 1); ap_oc(':'); ap_dump(v);
        p = p + k + 1;
    }
    ap_oc('}');
}
static int ap_cpb(const char *s, int k) {          /* the bytes of the first k code points of s */
    int n = 0, c;
    while ((c = byte_at(s + n))) { if (c < 128 || c >= 192) { if (!k) break; k--; } n++; }
    return n;
}
static void ap_message(const char *t) {            /* the text of a request: {name} are the values as text, each at most 8192 characters and 32000 in all */
    const char *p;
    char b[44];
    int k, v, left = 32000, cp, m;
    for (p = t; *p; p++) {
        k = ap_slot(p, b);
        if (!k) { ap_ojs(p, 1, 2); continue; }
        v = ap_name(b);
        if (!ap_found) { ap_mb("missing value for {"); ap_ms(b); ap_ms("}"); ap_failm(); return; }
        ap_t[0] = '{'; { int j; for (j = 0; j < k; j++) ap_t[j + 1] = b[j]; ap_t[k + 1] = '}'; ap_t[k + 2] = 0; }
        v = ap_txt(v, ap_t);
        if (ap_bad) return;
        cp = left < 8192 ? left : 8192;
        m = ap_cps(v);
        if (m > cp) m = cp;
        left = left - m;
        ap_ojs(AP_S(v), ap_cpb(AP_S(v), cp), 2);
        p = p + k + 1;
    }
}
/* ---- the steps of a handler */
static int ap_wl, ap_nstep, ap_loc, ap_n0;           /* ap_n0: the steps a resumed event had used already */
static void ap_wc(const char *s) { while (*s && ap_wl < 100) { ap_wh[ap_wl] = *s; ap_wl++; s++; } ap_wh[ap_wl] = 0; }
static void ap_at(const char *step, const char *what, const char *k) {      /* "handler H step N (what 'k')" */
    ap_wl = 0; ap_wc("handler "); ap_wc(ap_hn); ap_wc(" step "); ap_wc(step); ap_wc(" ("); ap_wc(what);
    if (k) { ap_wc(" '"); ap_wc(k); ap_wc("'"); }
    ap_wc(")");
}
/* the failure of the step ap_at named: where, why, and the expression when it is short */
static void ap_locate(int src) {
    int n = 0, i;
    const char *w = ap_wh, *e = ap_bad;
    if (ap_loc) return;
    ap_loc = 1;
    for (i = 0; w[i]; i++) { ap_fin[n] = w[i]; n++; }
    ap_fin[n] = ':'; ap_fin[n + 1] = ' '; n = n + 2;
    for (i = 0; e[i] && n < 240; i++) { ap_fin[n] = e[i]; n++; }
    if (src && ap_ty(src) == AP_STR && AP_N(src) > 1 && AP_N(src) < 83) {
        const char *x = AP_S(src) + 1;
        for (e = "; the expression is "; *e; e++) { ap_fin[n] = *e; n++; }
        for (i = 0; x[i]; i++) { ap_fin[n] = x[i]; n++; }
    }
    ap_fin[n] = 0;
    ap_bad = ap_fin;
}
static int ap_text(int v, const char *what) {         /* a request's text: an expression is computed, a number is its text */
    v = ap_evalv(v);
    return ap_bad ? 0 : ap_txt(v, what);
}
static void ap_then(int idx) {                        /* the place behind a visible run: [handler, path, values] (the path ends with the step's number) */
    char b[12];
    ap_rkey("then"); ap_oc('['); ap_ojs(ap_hn, slen(ap_hn), 1); ap_os(",\"", 2); ap_ojs(ap_path, ap_pl, 2);
    ap_os(b, fmt_int(b, idx));
    ap_oc('~'); ap_os(b, fmt_int(b, ap_nstep));             /* the steps the event has used: the resume goes on with what is left of the 50 */
    ap_os("\",", 2);
    if (ap_args) ap_dump(ap_args); else ap_os("[]", 2);
    ap_oc(']');
}
/* a step that asks the host for something. 0: not one; 1: its request is made; 2: a visible run (the handler stops here) */
__attribute__((noinline)) static int ap_effect(int s, const char *num, int idx) {
    int w, into, ih, rep, rh, fl, fh, at, ah, ro, roh, r = 1, k;
    static const char *kinds[5] = { "run", "ask", "fetch", "open", "close" };
    for (k = 0; k < 5; k++) { w = ap_member(s, kinds[k], slen(kinds[k])); if (ap_has) break; }
    if (k == 5) return 0;
    ap_at(num, kinds[k], 0);
    if (ap_ne >= 8) { ap_fail("an event has at most 8 effects"); return 1; }
    into = ap_member(s, "into", 4); ih = ap_has;
    rep = ap_member(s, "reply", 5); rh = ap_has;
    fl = ap_member(s, "failed", 6); fh = ap_has;
    at = ap_member(s, "attach", 6); ah = ap_has;
    ro = ap_member(s, "role", 4); roh = ap_has;
    if (k == 0 || (k == 1 && !ih && !rh)) {      /* a command line, or a visible ask: the template, and the values of its slots for the host to put in */
        int vis = k == 0 && !ih;
        if (ap_ty(w) != AP_STR) { ap_fail("this needs one line of text"); return 1; }
        ap_rbeg(k ? "ask" : "run");
        ap_rkey("tpl"); ap_ojs(AP_S(w), AP_N(w), 1);
        ap_rkey("slots"); ap_slots(AP_S(w));
        if (k == 0 && ih) { ap_rkey("into"); ap_dump(into); }
        if (vis && fh) ap_rcall("failed", fl);
        if (vis) { ap_then(idx); r = 2; }
    } else if (k == 1 || k == 2) {                    /* a request to a brain, or a fetch */
        ap_rbeg(k == 1 ? "ask" : "fetch");
        if (k == 1 && ap_ty(w) == AP_STR && !ap_isx(w)) { ap_rkey("text"); ap_oc('"'); ap_message(AP_S(w)); ap_oc('"'); }
        else { w = ap_text(w, k == 1 ? "the message" : "the url"); if (ap_bad) return 1; ap_rkey(k == 1 ? "text" : "url"); ap_ojs(AP_S(w), AP_N(w), 1); }
        if (ih) { ap_rkey("into"); ap_dump(into); }
        if (rh) ap_rcall("reply", rep);
        if (fh) ap_rcall("failed", fl);
        if (k == 1 && roh && ap_ty(ro) == AP_STR) { ap_rkey("role"); ap_dump(ro); }
        if (k == 1 && ah && ap_ty(at) == AP_LIST) {
            ap_rkey("attach"); ap_oc('[');
            for (k = 0; k < AP_N(at) && !ap_bad; k++) {
                w = ap_evalv(AP_L(at)[k]);
                if (ap_bad) return 1;
                if (ap_ty(w) != AP_STR || AP_S(w)[0] != '/' || AP_N(w) > 200) { ap_fail("attach needs full paths of tmk's file system (they start with /)"); return 1; }
                if (k) ap_oc(',');
                ap_dump(w);
            }
            ap_oc(']');
        }
    } else if (k == 3) {                              /* open an app, and with: the text values (an expression is computed) for the named variables of its state; the host checks them against that app */
        int wi = ap_member(s, "with", 4), wh = ap_has;
        ap_rbeg("open"); ap_rkey("app"); ap_dump(w);
        if (wh && ap_ty(wi) == AP_OBJ) {
            ap_rkey("with"); ap_oc('{');
            for (k = 0; k < AP_N(wi); k++) {
                int v = ap_text(AP_L(wi)[2 * k + 1], "a value of with");
                if (ap_bad) return 1;
                if (k) ap_oc(',');
                ap_dump(AP_L(wi)[2 * k]); ap_oc(':'); ap_dump(v);
            }
            ap_oc('}');
        }
    } else ap_rbeg("close");
    if (ap_bad) return 1;
    ap_rend();
    return r;
}
static int ap_push(int i, int letter) {              /* the path of the branch taken: step i, then (t) or else (e) */
    int was = ap_pl;
    char b[12];
    int n = fmt_int(b, i), j;
    if (ap_pl + n + 1 < 46) { for (j = 0; j < n; j++) { ap_path[ap_pl] = b[j]; ap_pl++; } ap_path[ap_pl] = letter; ap_pl++; }
    return was;
}
static int ap_rnum(void) { int n = 0; while (*ap_rs >= '0' && *ap_rs <= '9') { n = (n << 3) + (n << 1) + *ap_rs - '0'; ap_rs++; } return n; }
/* the steps of a list, from the one a resume path names (the path says which branch was taken, so no `if` is computed again). 1: the handler is over (a failure, or a visible run) */
static int ap_steps(int list, const char *at) {
    int i, n = AP_N(list), s, set, k, base, first = 1, was;
    char num[24];
    if (ap_rs) first = ap_rnum();
    for (i = first; i <= n; i++) {
        int j = 0;
        char b[12];
        s = AP_L(list)[i - 1];
        if (ap_rs && i == first) {
            if (!*ap_rs) { ap_rs = 0; continue; }                     /* the visible run itself: what is behind it comes next */
            set = *ap_rs; ap_rs++;
            k = ap_ty(s) == AP_OBJ ? ap_member(s, set == 't' ? "then" : "else", 4) : 0;
            if (!ap_has || ap_ty(k) != AP_LIST) { ap_fail("this place is not in the handler"); return 1; }
            set = ap_push(i, set);
            while (at[j]) { num[j] = at[j]; j++; }
            j = j + fmt_int(num + j, i); num[j] = '.'; num[j + 1] = 0;
            ap_depth++;
            if (ap_steps(k, num)) return 1;
            ap_depth--; ap_pl = set;
            if (ap_rs) { ap_fail("this place is not in the handler"); return 1; }
            continue;
        }
        ap_nstep++;
        while (at[j]) { num[j] = at[j]; j++; }
        b[fmt_int(b, i)] = 0;
        for (k = 0; b[k]; k++) { num[j] = b[k]; j++; }
        num[j] = 0;
        ap_at(num, "?", 0);
        if (ap_nstep > 50) { ap_fail("an event runs at most 50 steps"); ap_locate(0); return 1; }
        if (ap_ty(s) != AP_OBJ) { ap_fail("a step is an object"); ap_locate(0); return 1; }
        set = ap_member(s, "set", 3);
        if (ap_has && ap_ty(set) == AP_OBJ) {
            base = ap_hp;
            for (k = 0; k < AP_N(set); k++) {
                int key = AP_L(set)[2 * k], v;
                ap_at(num, "set", AP_S(key));
                v = ap_isx(AP_L(set)[2 * k + 1]) ? ap_rawset(AP_L(set)[2 * k + 1]) : 0;
                if (!v) v = ap_evalv(AP_L(set)[2 * k + 1]);
                if (ap_bad) { ap_locate(AP_L(set)[2 * k + 1]); return 1; }
                ap_ph(v);
            }
            for (k = 0; k < AP_N(set); k++) ap_assign(AP_S(AP_L(set)[2 * k]), ap_hs[base + k]);
            ap_hp = base;
            continue;
        }
        set = ap_member(s, "if", 2);
        if (ap_has) {
            int then;
            ap_at(num, "if", 0);
            then = ap_evalv(set);
            if (ap_bad) { ap_locate(set); return 1; }
            { int tk = ap_truth(then); char sub[24]; int m = 0; while (num[m]) { sub[m] = num[m]; m++; } sub[m] = '.'; sub[m + 1] = 0;
              k = tk ? ap_member(s, "then", 4) : ap_member(s, "else", 4);
              if (ap_has && ap_ty(k) == AP_LIST) {
                  if (ap_depth >= 5) { ap_fail("an if is nested at most 5 deep"); ap_locate(0); return 1; }
                  was = ap_push(i, tk ? 't' : 'e');
                  ap_depth++;
                  if (ap_steps(k, sub)) return 1;
                  ap_depth--; ap_pl = was;
              } }
            continue;
        }
        k = ap_effect(s, num, i);
        if (k) {
            if (ap_bad) { ap_locate(0); return 1; }
            if (k == 2) { ap_stop = 1; return 1; }
            continue;
        }
        ap_fail("this step is not a kind the app engine knows"); ap_locate(0);
        return 1;
    }
    return 0;
}

/* ---- the event */
static char ap_was[16], ap_now_b[16], ap_due[8];                 /* `when BITS` as the host holds it, and as it is after this event: a char of 0 or 1 for each trigger */
static int ap_line(const char **p, char *dst, int cap) {         /* the next word of a line into dst, 0 when there is none */
    int n = 0;
    while (**p == ' ') (*p)++;
    if (!**p || **p == '\n') return 0;
    while (**p && **p != ' ' && **p != '\n') { if (n < cap - 1) { dst[n] = **p; n++; } (*p)++; }
    dst[n] = 0;
    return 1;
}
static void ap_bind(const char *name, int args, int names) {      /* the handler's values, by the names it declares */
    int nl = names ? AP_N(names) : 0, i;
    if ((args ? AP_N(args) : 0) != nl) { ap_mb(name); ap_ms(" takes "); { char b[12]; b[fmt_int(b, nl)] = 0; ap_ms(b); } ap_ms(" values"); ap_failm(); return; }
    for (i = 0; i < nl; i++) ap_arg(AP_S(AP_L(names)[i]), AP_L(args)[i]);
}
/* handler `name` with `args` (a list or 0), from the place `path` when it is a resume. 0: no such handler; 1: it ran; 2: it failed (ap_bad says why, with the place) */
static int ap_handler(const char *name, int args, const char *path) {
    int def, names, v, i;
    for (i = 0; name[i] && i < 31; i++) ap_hn[i] = name[i];
    ap_hn[i] = 0;
    ap_rs = path && path[0] ? path : 0;
    ap_nstep = ap_rs ? ap_n0 : 0; ap_loc = 0; ap_pl = 0; ap_stop = 0; ap_depth = 0; ap_ov = 0; ap_args = args;
    ap_bad = 0; ap_ev = 1;
    def = ap_file("/app/def/on/", ap_hn);
    if (!ap_found) return 0;
    if (!ap_bad) {
        names = ap_member(def, "args", 4);
        ap_bind(ap_hn, args, ap_has && ap_ty(names) == AP_LIST ? names : 0);
    }
    if (!ap_bad) {
        v = ap_member(def, "do", 2);
        if (ap_has && ap_ty(v) == AP_LIST) ap_steps(v, "");
        if (!ap_bad && ap_rs) ap_fail("this place is not in the handler");
    }
    ap_ov = 0;
    return ap_bad ? 2 : 1;
}
static int ap_ol;                                      /* the bytes of the output built so far (in ap_out) */
static void ap_obeg(int room) { ap_o = ap_out + ap_ol; ap_oe = ap_o + room; }
static void ap_oend(void) { ap_ol = ap_o - ap_out; }
static int ap_ns;                                      /* the soft failures so far: the first opens the object, and `ap_print` closes their list */
static void ap_soft(const char *text) {                /* why a trigger failed, the next text of "soft" */
    ap_obeg(AP_OUT - ap_ol);
    ap_ofm = "a value is too big";
    if (ap_ns) ap_oc(','); else ap_os("{\"soft\":[", 9);
    ap_ns++;
    ap_ojs(text, slen(text), 1);
    ap_oend();
}
static void ap_runtrig(int t) {                       /* one trigger: its `with` computed now, then its handler, in this event. A failure is its own: it takes back its work and prints `? WHY`, the event stands */
    int mark = ap_jr, rl = ap_rl, ne = ap_ne, base = ap_hp, i, w, v = 0;
    ap_bad = 0; ap_loc = 0;
    w = ap_member(t, "with", 4);
    if (ap_has && ap_ty(w) == AP_LIST) {
        for (i = 0; i < AP_N(w) && !ap_bad; i++) { int x = ap_evalv(AP_L(w)[i]); if (!ap_bad) ap_ph(x); }
        if (!ap_bad) v = ap_mklist(base, ap_hp - base);
    }
    ap_hp = base;
    w = ap_member(t, "on", 2);
    ap_intr = 1;
    if (ap_ty(w) != AP_STR) {
        ap_bad = 0; ap_wl = 0; ap_wc("a trigger"); ap_mb("names no handler to run"); ap_failm(); ap_locate(0);
    } else if (ap_bad) {
        ap_wl = 0; ap_wc("the `with` of the trigger for "); ap_wc(AP_S(w)); ap_locate(0);
    } else if (ap_handler(AP_S(w), v, 0) == 2) {
        ap_undo(mark); ap_rl = rl; ap_ne = ne;
    } else { ap_bad = 0; ap_intr = 0; return; }
    ap_intr = 0;
    ap_soft(ap_bad);
    ap_bad = 0;
}
static void ap_whens(void) {                          /* the `when` triggers that went from false to true: all looked at once, then run in order, each in the same event */
    int tr, n, k, t, w, v, hw = 0, jr;
    tr = ap_file("/app/def/", "triggers");
    if (!ap_found || ap_ty(tr) != AP_LIST) return;
    n = AP_N(tr) < 8 ? AP_N(tr) : 8;
    for (k = 0; k < n; k++) {
        ap_now_b[k] = '0'; ap_due[k] = 0;
        t = AP_L(tr)[k];
        w = ap_member(t, "when", 4);
        if (!ap_has) continue;
        hw = 1;
        ap_bad = 0; ap_loc = 0;
        v = ap_evalv(w);                              /* an expression that cannot be computed counts as false, and shows nothing */
        if (!ap_bad && ap_truth(v)) { ap_now_b[k] = '1'; if (ap_was[k] != '1') ap_due[k] = 1; }
        ap_bad = 0;
    }
    ap_now_b[hw ? n : 0] = 0;
    jr = ap_jr;
    for (k = 0; k < n; k++) if (ap_due[k]) ap_runtrig(AP_L(tr)[k]);
    if (ap_jr != jr) {                                /* a trigger assigned (and kept) something: a `when` it put out is false now, so its bit goes off, else it would not rise again. A bit is never turned on here: a condition a trigger made true is a rise the next event sees */
        int base = ap_hp;
        for (k = 0; k < n; k++) {
            if (ap_now_b[k] != '1') continue;
            ap_bad = 0; ap_loc = 0;
            v = ap_evalv(ap_member(AP_L(tr)[k], "when", 4));
            if (ap_bad || !ap_truth(v)) ap_now_b[k] = '0';
        }
        ap_hp = base;
    }
    ap_bad = 0;
}
static void ap_print(void) {                          /* what the event set: every variable it assigned (the host stores the whole state on each event, so one that did not change is no cost to it), as lines of the output */
    int n, first = 1;
    ap_obeg(AP_STATE);
    ap_ofm = "the state of an app is at most 64 KB";
    if (ap_ns) ap_oc(']');
    for (n = ap_env; n; n = AP_W(n, 0)) {
        const char *nn = AP_S(AP_W(n, 1));
        if (!(AP_W(n, 3) & 1) || (AP_W(n, 3) & 4) || !nn[0]) continue;
        if (first) { ap_oc(ap_o > ap_out ? ',' : '{'); ap_os("\"sets\":{", 8); } else ap_oc(',');
        first = 0;
        ap_ojs(nn, slen(nn), 1); ap_oc(':'); ap_dump(AP_W(n, 2));
        if (ap_bad) break;
    }
    if (!first) ap_oc('}');
    ap_oend();
}
static int ap_fails(const char *prefix) {             /* the event failed: only the `!` line is printed */
    ap_ol = 0; ap_bad = ap_bad ? ap_bad : "the event failed";
    ap_obeg(AP_OUT);
    ap_ofm = "a value is too big";
    ap_os("{\"error\":\"", 10); ap_ojs(prefix, slen(prefix), 2); ap_ojs(ap_bad, slen(ap_bad), 2); ap_os("\"}", 2);
    ap_oend();
    write(1, ap_out, ap_ol);
    return 1;
}
static int ap_title(void) {                           /* the title of the window: a text, or an expression computed from the state */
    int v = ap_file("/app/def/", "title");
    if (!ap_found || ap_bad) { ap_mb("this app has no title"); ap_failm(); return ap_fails(""); }
    v = ap_text(v, "the title");
    if (ap_bad) return ap_fails("title: ");
    ap_obeg(AP_OUT);
    ap_ofm = "the title is too long";
    ap_os("{\"title\":", 9); ap_dump(v); ap_oc('}');
    if (ap_bad) return ap_fails("title: ");
    ap_oend();
    write(1, ap_out, ap_ol);
    return 0;
}
/* ---- the frame: the view as one JSON object, {"blocks": [...], "title": T}, written while it is rendered (the host adds what drawing needs: tmk/apps.py _tidy) */
static int ap_pk[80], ap_pv[80], ap_pd;                 /* the keys below the block being rendered, for the place of a failure: kind (0 key, 1 index, 2 item[n], 3 a word) and value */
static void ap_kadd(int kind, int v) { if (ap_pd >= 78) { ap_fail("the view is nested too deeply"); return; } ap_pk[ap_pd] = kind; ap_pv[ap_pd] = v; ap_pd++; }
static void ap_vloc(int src, const char *more) {        /* the failure of an expression of the view: `view.2 (chart) "rows.item[0].1": why; the expression is ...` (python's `_at`) */
    int i, k, n;
    char b[12];
    if (ap_pd || more) {
        ap_wc(" \"");
        for (i = 0; i < ap_pd; i++) {
            k = ap_pk[i];
            if (i) ap_wc(".");
            if (k == 0) ap_wc(AP_S(ap_pv[i])); else if (k == 3) ap_wc((const char *)ap_pv[i]);
            else { if (k == 2) ap_wc("item["); n = fmt_int(b, ap_pv[i]); b[n] = 0; ap_wc(b); if (k == 2) ap_wc("]"); }
        }
        if (more) { if (ap_pd) ap_wc("."); ap_wc(more); }
        ap_wc("\"");
    }
    ap_locate(src);
}
static int ap_fx(int v, const char *more) {             /* the expression v of the view computed (its failure says where) */
    int x;
    ap_bad = 0;
    x = ap_run(AP_S(v) + (byte_at(AP_S(v)) == '='));
    if (ap_bad) ap_vloc(v, more);
    return x;
}
static void ap_rv(int v);
static void ap_each(int v, int limit) {                 /* {each: =list, item: T}: T once for each of the first `limit` items of the list, which T sees as `it` and `i` */
    int tpl = ap_member(v, "item", 4), src = ap_member(v, "each", 4), m, k, itn, in, sv = ap_ov, top, et;
    if (ap_ty(src) == AP_STR) { ap_kadd(3, (int)"each"); src = ap_fx(src, 0); ap_pd--; }
    ap_oc('[');
    if (ap_ty(src) == AP_LIST && !ap_bad) {
        m = AP_N(src) < limit ? AP_N(src) : limit;
        ap_arg("it", 0); itn = ap_ov; ap_arg("i", 0); in = ap_ov;
        for (k = 0; k < m && !ap_bad; k++) {
            top = ap_top; et = ap_envt;
            AP_W(itn, 2) = AP_L(src)[k]; AP_W(in, 2) = ap_nint(k);
            if (k) ap_oc(',');
            ap_kadd(2, k); ap_rv(tpl); ap_pd--;
            if (ap_envt == et) ap_top = top;                      /* (what the item made is forgotten, unless it read a name first: the file's value is kept in the names) */
        }
        ap_ov = sv;
    }
    ap_oc(']');
}
static void ap_robj(int v, int top) {                   /* a template object: its keys in order (a block of the view: top is its place + 1, `show` is left out and `id` is last) */
    int n = AP_N(v), i, j, key, val, tree = 0, x;
    const char *k;
    ap_member(v, "each", 4);
    if (ap_has && !top) { ap_each(v, 200); return; }
    x = ap_member(v, "type", 4);
    if (ap_has && ap_ty(x) == AP_STR && seq(AP_S(x), "tree")) tree = 1;
    ap_oc('{');
    for (i = 0, j = 0; i < n && !ap_bad; i++) {
        key = AP_L(v)[2 * i]; val = AP_L(v)[2 * i + 1]; k = AP_S(key);
        if (top && seq(k, "show")) continue;
        if (j) ap_oc(',');
        j++;
        ap_dump(key); ap_oc(':');
        ap_kadd(0, key);
        if (seq(k, "on_row") || seq(k, "on_select") || seq(k, "on_open") || seq(k, "submit") || (tree && (seq(k, "on_click") || seq(k, "on_toggle")))) {      /* (a callback that sees a row, an item or the fields: the host keeps its handler, the values are computed when it is acted on) */
            x = ap_member(val, "on", 2); ap_os("{\"on\":", 6); ap_dump(x); ap_oc('}');
        } else if (seq(k, "on_click")) {
            int on = ap_member(val, "on", 2), w = ap_member(val, "with", 4), q;
            ap_os("{\"on\":", 6); ap_dump(on); ap_os(",\"with\":[", 9);
            if (ap_has && ap_ty(w) == AP_LIST) {
                ap_kadd(3, (int)"with");
                for (q = 0; q < AP_N(w) && !ap_bad; q++) { if (q) ap_oc(','); ap_rv(AP_L(w)[q]); }
                ap_pd--;
            }
            ap_os("]}", 2);
        } else if (tree && seq(k, "items") && ap_ty(val) == AP_OBJ && (ap_member(val, "each", 4), ap_has)) ap_each(val, 1000);
        else ap_rv(val);
        ap_pd--;
    }
    if (top) { char b[12]; ap_os(j ? ",\"id\":" : "\"id\":", j ? 6 : 5); ap_os(b, fmt_int(b, top - 1)); }
    ap_oc('}');
}
static void ap_rv(int v) {                              /* a value of the template, as it is shown: an expression computed, a list and an object rendered in place */
    int t = ap_ty(v), i, x;
    if (ap_bad) return;
    if (t == AP_STR && ap_isx(v)) { x = ap_fx(v, 0); if (!ap_bad) ap_dump(x); }
    else if (t == AP_LIST) {
        ap_oc('[');
        for (i = 0; i < AP_N(v) && !ap_bad; i++) { if (i) ap_oc(','); ap_kadd(1, i); ap_rv(AP_L(v)[i]); ap_pd--; }
        ap_oc(']');
    } else if (t == AP_OBJ) ap_robj(v, 0);
    else ap_dump(v);
}
static void ap_fbody(void) {                            /* the frame of the window, `"blocks":[...],"title":T`: every block that is in sight, then the title */
    int view = ap_file("/app/def/", "view"), tpl, ty, i, n = ap_found && ap_ty(view) == AP_LIST ? AP_N(view) : 0, closed = 0, off, sh, first = 1;
    char b[12];
    ap_ofm = "this frame is too big";
    ap_os("\"blocks\":[", 10);
    for (i = 0; i < n && !ap_bad; i++) {
        tpl = AP_L(view)[i];
        ap_pd = 0; ap_loc = 0;
        ty = ap_member(tpl, "type", 4);
        ap_wl = 0; ap_wc("view."); b[fmt_int(b, i)] = 0; ap_wc(b); ap_wc(" ("); if (ap_ty(ty) == AP_STR) ap_wc(AP_S(ty)); ap_wc(")");
        sh = ap_member(tpl, "show", 4);
        sh = ap_has ? sh : -1;
        if (ap_ty(ty) == AP_STR && seq(AP_S(ty), "pane")) {            /* a marker: a shut one hides the blocks behind it, up to the next marker (they are not computed) */
            off = 0;
            if (sh >= 0) { off = ap_fx(sh, "show"); off = !ap_bad && !ap_truth(off); }
            closed = off;
        } else {
            off = closed;
            if (!off && sh >= 0) { off = ap_fx(sh, "show"); off = !ap_bad && !ap_truth(off); }
        }
        if (ap_bad || off) continue;
        if (!first) ap_oc(',');
        first = 0;
        ap_robj(tpl, i + 1);
    }
    ap_pd = 0; ap_loc = 0; ap_wl = 0; ap_wc("the title");
    ap_os("],\"title\":", 10);
    view = ap_file("/app/def/", "title");
    if (!ap_found && !ap_bad) { ap_mb("this app has no title"); ap_failm(); }
    ap_rv(view);
}
static int ap_frame(void) {                             /* the event `frame`: the frame as one JSON object */
    ap_obeg(AP_OUT);
    ap_oc('{');
    ap_fbody();
    ap_oc('}');
    if (ap_bad) return ap_fails("");
    ap_oend();
    write(1, ap_out, ap_ol);
    return 0;
}
static int ap_cb(const char *path, int env) {           /* a callback of the view (a table's row, a tree's item, a form's submit) by its place, view.N.KEY: the values of its `with` over the names of env, then its handler */
    int view = ap_file("/app/def/", "view"), n = 0, cb, on, w, i, base = ap_hp, v = 0;
    const char *k = path + 5;
    ap_wl = 0; ap_wc("the callback "); ap_wc(path);
    if (!ap_found || ap_ty(view) != AP_LIST || ap_ty(env) != AP_OBJ || path[0] != 'v') { ap_mb("this callback is not in the view"); ap_failm(); return 2; }
    while (*k >= '0' && *k <= '9' && n < 1000) { n = (n << 3) + (n << 1) + *k - '0'; k++; }
    cb = n < AP_N(view) && *k == '.' ? ap_member(AP_L(view)[n], k + 1, slen(k + 1)) : 0;
    if (!ap_has || ap_ty(cb) != AP_OBJ) { ap_mb("this callback is not in the view"); ap_failm(); return 2; }
    on = ap_member(cb, "on", 2);
    if (ap_ty(on) != AP_STR) { ap_mb("this callback names no handler to run"); ap_failm(); return 2; }
    for (i = 0; i < AP_N(env); i++) ap_arg(AP_S(AP_L(env)[2 * i]), AP_L(env)[2 * i + 1]);
    w = ap_member(cb, "with", 4);
    if (ap_has && ap_ty(w) == AP_LIST) {
        for (i = 0; i < AP_N(w) && !ap_bad; i++) {
            int x = ap_evalv(AP_L(w)[i]);
            if (ap_bad) { ap_wl = 0; ap_wc("the `with` of "); ap_wc(path); ap_locate(AP_L(w)[i]); return 2; }
            ap_ph(x);
        }
        v = ap_mklist(base, ap_hp - base);
    }
    ap_hp = base;
    return ap_handler(AP_S(on), v, 0);
}
static int ap_checks(void) {                          /* /app/check: [[[names], [expression, ...]], ...]: each expression is only read, nothing is computed (the names are told once for a run of them). `! N: why` for the first that is not one, N counted from 0 over all the groups */
    int v = ap_file("/app/", "check"), g, j, x, e, n = 0;
    if (!ap_found || ap_bad || ap_ty(v) != AP_LIST) { ap_mb("a list of [names, expressions] is needed"); ap_failm(); return ap_fails(""); }
    for (g = 0; g < AP_N(v) && !ap_bad; g++) {
        x = AP_L(v)[g];
        if (ap_ty(x) != AP_LIST || AP_N(x) != 2 || ap_ty(AP_L(x)[0]) != AP_LIST || ap_ty(AP_L(x)[1]) != AP_LIST) { ap_mb("each is [names, expressions]"); ap_failm(); break; }
        ap_names = AP_L(x)[0];
        for (j = 0; j < AP_N(AP_L(x)[1]); j++, n++) {
            e = AP_L(AP_L(x)[1])[j];
            if (ap_ty(e) != AP_STR) { ap_mb("an expression is text"); ap_failm(); break; }
            ap_bad = 0; ap_psyn = 0; ap_chk = 1; ap_ev = 0; ap_dp = 0; ap_p = AP_S(e);
            if (byte_at(ap_p) == '=') ap_p++;                  /* (with the leading = or without) */
            if (AP_N(e) > 500) ap_pfail("an expression is at most 500 characters");
            else { ap_sk(); ap_expr(); if (byte_at(ap_p)) ap_syn(); }
            ap_chk = 0; ap_ev = 1;
            if (ap_bad) break;
        }
    }
    if (ap_bad) { char b[16]; int k = fmt_int(b, n); b[k] = ':'; b[k + 1] = ' '; b[k + 2] = 0; return ap_fails(b); }
    return 0;
}
static int ap_fi[8];
static int ap_wantf;                                   /* the event asks for the frame that follows it in its own output (a fifth line of /app/ev: `frame`) */
static void ap_embed(void) {                           /* the frame, as it is after the event (the names the event set are read as it set them), `"blocks":[...],"title":T`, in the output. One that cannot be drawn is left out: the host asks for it by itself and says why */
    char *o0 = ap_o;
    int hp = ap_hp;
    ap_oc(ap_o > ap_out ? ',' : '{');
    ap_fbody();
    if (ap_bad) { ap_bad = 0; ap_psyn = 0; ap_ev = 1; ap_hp = hp; ap_o = o0; }
}
static int cmd_app(void) {
    const char *l, *e;
    char w[32], nm[32], path[32];
    int n, v, ok, fd, fire, nfire, cbk;
    n = ap_rd(argc > 1 ? argv[1] : "/app/ev");
    if (n < 0) { puts_fd(2, "app: runs in the app engine only\n"); return 2; }
    ap_top = 16; ap_hp = 0; ap_bad = 0; ap_env = 0; ap_loc = 0; ap_nstep = 0; ap_ev = 1; ap_tz = 0; ap_jr = 0; ap_ov = 0; ap_rl = 0; ap_ne = 0; ap_args = 0; ap_chk = 0; ap_ol = 0; ap_ns = 0; ap_n0 = 0; ap_intr = 0; ap_dclr = 0; ap_ofm = "a value is too big";
    l = iobuf;
    ap_line(&l, w, 32);                                  /* app NAME */
    while (*l && *l != '\n') l++;
    if (*l) l++;
    ap_line(&l, w, 32);                                  /* the event */
    ok = seq(w, "call") || seq(w, "resume");
    fire = seq(w, "fire");
    cbk = seq(w, "cb");
    if (!ok && !fire && !cbk && !seq(w, "title") && !seq(w, "check") && !seq(w, "frame")) { err("app", "bad event line", 0); return 2; }
    ap_hn[0] = 0; path[0] = 0;
    for (n = 0; fire && n < 8 && ap_line(&l, nm, 32); n++) ap_fi[n] = nm[0] - '0';      /* `fire K K...`: triggers by their place in /app/def/triggers (an open or every), in order */
    nfire = n;
    if (ok) ap_line(&l, ap_hn, 32);
    if (cbk) ap_line(&l, path, 32);                      /* cb view.N.KEY ENV */
    if (ok && w[0] == 'r') {                             /* a resume: where it goes on, and the steps the event had used (PLACE~USED) */
        ap_line(&l, path, 32);
        for (n = 0; path[n] && path[n] != '~'; n++) ;
        if (!path[n]) { err("app", "a resume names PLACE~STEPS", 0); return 2; }
        path[n] = 0;
        for (n++; path[n] >= '0' && path[n] <= '9' && ap_n0 < 100; n++) ap_n0 = (ap_n0 << 3) + (ap_n0 << 1) + path[n] - '0';
    }
    while (*l == ' ') l++;
    if (*l == '[' || (cbk && *l == '{')) {
        e = l;
        while (*e && *e != '\n') e++;
        { char sv = *e; *(char *)e = 0; ap_args = ap_json(l); *(char *)e = sv; }      /* (the scan ends at the NUL, not at the length) */
        l = e;
    }
    if (*l) l++;
    ap_line(&l, nm, 32);                                 /* now SECONDS TZ */
    if (ap_line(&l, nm, 32)) { ap_now = ap_pnum(nm, slen(nm), 0); if (ap_line(&l, nm, 32)) { v = ap_pnum(nm, slen(nm), 0); ap_tz = ap_int(v, "tz"); } }
    while (*l && *l != '\n') l++;
    if (*l) l++;
    ap_line(&l, ap_was, 16);                             /* when BITS: the word after `when` is the bits */
    if (seq(ap_was, "when")) { ap_was[0] = 0; ap_line(&l, ap_was, 16); } else ap_was[0] = 0;
    while (*l && *l != '\n') l++;
    if (*l) l++;
    ap_wantf = ap_line(&l, nm, 32) && seq(nm, "frame");  /* frame */
    if (ap_bad) { err("app", ap_bad, 0); return 2; }
    ap_envset("now", ap_now ? ap_now : ap_nnew(0));
    if (seq(w, "title")) return ap_title();
    if (seq(w, "check")) return ap_checks();
    if (seq(w, "frame")) return ap_frame();
    if (fire) {
        v = ap_file("/app/def/", "triggers");
        for (n = 0; n < nfire; n++) if (ap_found && ap_ty(v) == AP_LIST && ap_fi[n] >= 0 && ap_fi[n] < AP_N(v)) ap_runtrig(AP_L(v)[ap_fi[n]]);
        ok = 1;
    } else if (cbk) ok = ap_cb(path, ap_args);
    else ok = ap_handler(ap_hn, ap_args, path);
    if (ok == 2) return ap_fails("");
    if (ok == 1 && !cbk && path[0] && ap_nstep == ap_n0) return 0;   /* nothing came behind the line that ran: nothing happens */
    ap_now_b[0] = 0;
    ap_whens();
    ap_print();                                          /* the whole output is built before anything is written: a failure here has made no request */
    if (!ap_bad) {
        ap_obeg(AP_OUT - ap_ol);
        if (ap_now_b[0]) { ap_oc(ap_o > ap_out ? ',' : '{'); ap_os("\"when\":\"", 8); ap_os(ap_now_b, slen(ap_now_b)); ap_oc('"'); }
        if (ap_wantf) ap_embed();
        if (ap_o > ap_out) ap_oc('}');
        ap_oend();
    }
    if (ap_bad) return ap_fails("");
    if (ap_rl) {                                         /* the requests, now that the event has succeeded and its output is ready */
        fd = open("/sys/req", M_APPEND);
        v = fd < 0 ? -1 : write(fd, ap_rq, ap_rl);
        if (fd >= 0) close(fd);
        if (v != ap_rl) { ap_mb("the requests cannot be written to /sys/req"); ap_failm(); return ap_fails(""); }
    }
    write(1, ap_out, ap_ol);
    return 0;
}
