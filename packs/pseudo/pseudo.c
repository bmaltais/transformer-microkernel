/* pseudo: compiles indentation-based pseudocode into Tiny C on standard output.   Usage: pseudo FILE    or    ... | pseudo
 * It is written in Tiny C, so `tc` inside the weights compiles it: a person's own shorthand becomes a tool with no model at all
 * (`pseudo prog.txt > prog.c`, then build prog.c like any tool). Exit 0, or on any mistake exit 1 and print exactly one line,
 * `pseudo: line N: reason`, and nothing else (the output is kept back until the whole program is understood).
 *
 * THE LANGUAGE. One statement per line. Blocks are indented with spaces (any width, the same within a block; no tabs). `#` starts a
 * comment, blank lines are ignored, keywords are in any case (names are not). A block header may end with ':' or `then` / `do`.
 *   to NAME a b          a function (at the left margin; `to f(a, b)` is the same). Every other top-level line is the program
 *   give EXPR            return a value (bare `give` returns 0; a function that runs off its end gives 0)
 *   set x to EXPR        `x = EXPR`, `set a[i] to EXPR` and `a[i] = EXPR` too. Variables are whole numbers (32 bit) and need no declaration: the first `set`,
 *                        `for` or `read` of a name in a function, or in the program, creates it, 0 at the start
 *   add E to x           subtract E from x        (x may be a[i])
 *   list a 100           100 numbers, index 0 to 99, 0 at the start (an index outside is not checked). At the top level the list
 *                        is global: the functions below it see it. Inside a function it is that function's own, and it keeps its
 *                        content between calls, recursive calls included
 *   if C / else if C / else (`otherwise` too)        while C        repeat N [times]
 *   for i from A to B    for i from A down to B      both ends included, B worked out once (i is A by then); `skip` still steps
 *   stop / skip          leave the loop / start its next round
 *   say ITEM ITEM ...    prints the items with one space between them, then a newline; `show` is the same with no newline.
 *                        An item is "some text" (escapes \n \t \\ \") or an expression (printed as a number). Items are
 *                        separated by spaces or commas. An expression goes as far as it can: `say a -1` prints a minus 1,
 *                        write `say a, -1` for two items
 *   read x               x = the next character of standard input, -1 at its end
 *   arg N                the N-th command line argument as a number, 0 when missing (arg 0 is 0);  args  is how many there are
 *   f(1, 2)              a call; as a line of its own its value is thrown away
 * EXPRESSIONS. Numbers (up to 9 digits), 'c' (a character: 'a' '\n' '\t' '\\' '\''), names, a[i], calls, ( ), unary -,
 * + - * / % and the words plus minus times mod; comparisons < <= > >= = == != and the words is / is not; and, or, not.
 * Binding, tightest first: * / mod, + -, comparisons, not, and, or. A comparison takes two things, so `a < b < c` is an error:
 * write `a < b and b < c`. `/` cuts toward zero, x/0 is 0 and x mod 0 is x (Tiny C's rule).
 * SCOPES. The program's own variables (set at the top level) are visible to the program only. A function sees its parameters, its
 * own variables and the global lists, not the program's variables: pass them in as arguments, or keep them in a list. A name
 * must be set on a line above the line that reads it; a function may be defined above or below the lines that call it.
 * NAMES. Letters, digits and _, up to 19, not starting with a digit, not a word of the language (the words above and `from`,
 * `down`, `then`, `do`, `times`). The output adds a '_' to every user name, so a variable called `int`, `puts` or `getc` is
 * int_, puts_, getc_ and clashes with nothing; the generated helpers (main, ac, av, pA, k0..k7) never end in '_'.
 * ERRORS are found here and never reach tc: unknown, never-set or misused names, a wrong number of arguments, a list used as a
 * number, stop outside a loop, else without an if, a block with nothing in it, bad indentation, limits. A block that has nothing
 * under it is reported at its header's line.
 * LIMITS. 12288 bytes of program, 24000 bytes of generated C, 30 nested blocks, 8 nested loops, 50 nested brackets, 48 variables
 * per function, 60 functions, 16000 numbers in all lists (8000 in one), 500 pieces of text.
 * COST. About 2M tokens to start and 0.1M a line (a 30-line program: 5M tokens, 0.1 s). The shell cuts a command at 35M tokens,
 * so about 250 lines is the most it compiles in one command. */
char src[12300];
int sn, rp, ln, p, le, ind, tabbed;              /* source, its end, next line start, line number, scan position, line end, indent */
char ob[24100];                                  /* the output: global lists, functions, then main */
int on;
char mb[20100];                                   /* body of the program (main), and of the function being compiled */
int mn;
char fb[20100];
int fn, cur;                                     /* cur: 1 while writing a function body */
char vn[2500];                                   /* names of lists and variables, 20 bytes each */
int vk[120];                                     /* 1 variable, 2 list */
int vs[120];                                     /* scope: 0 global list, 1 the program, 2 the function being compiled */
int vz[120];                                     /* size of a list */
int vh[120];                                     /* hashes of the names: a lookup compares them before the bytes */
int fh[64];
int nv, scope, fstart, curf;
char fnm[1300];                                  /* the functions: name, arity, line of its header */
int fa[64];
int fl[64];
int nf;
int bk[32];                                      /* open blocks: kind (1 if, 2 else, 3 loop, 4 function), header indent, body indent, header line */
int bh[32];
int bi[32];
int bl[32];
int nb, lastk, ld;
int bad, eln, ens, enl, named, nstr, lsum, usedarg, dep, pass, ws, wl;
int tmx[3];                                      /* temporaries k0.. used by loops, per scope */
int cnt[3];                                      /* variables per scope */
char *msg;
char *KW = " to give set add subtract from list if else otherwise while repeat for down stop skip say show read then do times plus minus mod is not and or arg args";

int isal(int c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_'; }
int isdg(int c) { return c >= '0' && c <= '9'; }
int lw(int c) { if (c >= 'A' && c <= 'Z') return c + 32; return c; }

void fail(char *m) { if (!bad) { bad = 1; msg = m; eln = ln; named = 0; } }
void failn(char *m) { if (!bad) { fail(m); named = 1; ens = ws; enl = wl; } }
void failat(int l, char *m) { if (!bad) { fail(m); eln = l; } }
void toolong() { fail("this program is too long, or one function is: split it up"); }

void em(int c) {
  if (cur) { if (fn < 20000) { fb[fn] = c; fn++; } else toolong(); }
  else if (mn < 20000) { mb[mn] = c; mn++; }
  else toolong();
}
void ems(char *s) { while (*s) { em(*s); s++; } }
void emsrc(int s, int n) { int i; for (i = 0; i < n; i++) em(src[s + i]); }
void emn(int s, int n) { emsrc(s, n); em('_'); }
void oc(int c) { if (on < 24000) { ob[on] = c; on++; } else toolong(); }
void os(char *s) { while (*s) { oc(*s); s++; } }
void osn(char *t, int i) { t = t + i * 20; while (*t) { oc(*t); t++; } oc('_'); }
void onum(int v) { if (v >= 10) onum(v / 10); oc('0' + v % 10); }

void sp() { while (p < le && (src[p] == ' ' || src[p] == 9)) p++; }
int idn(int s) {
  int n = 0, c;
  while (s + n < le) {
    c = src[s + n];
    if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) break;
    n++;
  }
  return n;
}
int eqw(int s, int n, char *w) {                 /* the n bytes at s are the word w, in any case */
  int i;
  for (i = 0; i < n; i++) if (lw(src[s + i]) != w[i]) return 0;
  return w[n] == 0;
}
int pk(int c) { sp(); return p < le && lw(src[p]) == c; }   /* cheap look at the first letter before a word is tried */
int wd(char *w) {                                /* the word w comes next: take it */
  int n;
  sp();
  n = idn(p);
  if (n && isal(src[p]) && eqw(p, n, w)) { p = p + n; return 1; }
  return 0;
}
int resv(int s, int n) {                         /* a word of the language? */
  int i = 0, k, j;
  while (KW[i]) {
    i++;
    k = 0;
    while (KW[i + k] && KW[i + k] != ' ') k++;
    if (k == n) {
      j = 0;
      while (j < n && KW[i + j] == lw(src[s + j])) j++;
      if (j == n) return 1;
    }
    i = i + k;
  }
  return 0;
}
void junk() {
  sp();
  if (p >= le) { fail("the line ends too soon"); return; }
  ws = p; wl = idn(p);
  if (!wl) wl = 1;
  failn("is not understood here");
}
void need(int c) {
  sp();
  if (p < le && src[p] == c) p++;
  else if (c == ')') fail("a ) is missing");
  else fail("a ] is missing");
}
void deeper() { dep++; if (dep > 50) fail("this is nested too deeply"); }
int gname() {                                    /* a name for a variable, list or function (sets ws, wl) */
  int n;
  sp();
  n = idn(p);
  ws = p; wl = n;
  if (p >= le) { fail("the line ends too soon: a name is missing"); return 0; }
  if (!n || !isal(src[p])) { ws = p; wl = 1; failn("is not a name"); return 0; }
  if (n > 19) { failn("is too long for a name (19 characters at most)"); return 0; }
  if (resv(p, n)) { failn("is a word of the language and cannot be a name"); return 0; }
  p = p + n;
  return 1;
}

int hs(int s, int n) { int h = n, k; for (k = 0; k < n; k++) h = h + h + src[s + k]; return h; }
int nmeq(char *t, int i, int s, int n) {
  int k;
  t = t + i * 20;
  for (k = 0; k < n; k++) if (t[k] != src[s + k]) return 0;
  return t[n] == 0;
}
void nmset(char *t, int i, int s, int n) { int k; t = t + i * 20; for (k = 0; k < n; k++) t[k] = src[s + k]; t[n] = 0; }
int fv(int s, int n) {                           /* a variable or list that is visible here */
  int i, h = hs(s, n);
  for (i = nv - 1; i >= 0; i--) if (vh[i] == h && (vs[i] == 0 || vs[i] == scope) && nmeq(vn, i, s, n)) return i;
  return -1;
}
int ff(int s, int n) { int i, h = hs(s, n); for (i = 0; i < nf; i++) if (fh[i] == h && nmeq(fnm, i, s, n)) return i; return -1; }
void addv(int s, int n, int kind, int sc, int sz) {
  if (nv >= 118 || (kind == 1 && cnt[sc] >= 48)) { failn("has too many variables (48 at most in one function)"); return; }
  nmset(vn, nv, s, n); vh[nv] = hs(s, n); vk[nv] = kind; vs[nv] = sc; vz[nv] = sz; nv++;
  if (kind == 1) cnt[sc]++;
}
void decl(int s, int n) {                        /* a new variable of the current scope */
  ws = s; wl = n;
  if (ff(s, n) >= 0 || fv(s, n) >= 0) { failn("is already in use"); return; }
  addv(s, n, 1, scope, 0);
}

/* ---- expressions: written as C straight away; the C precedence is the same as the language's, only `not` needs brackets */
void eor();
void epri();
void ecall(int f, int s, int n) {
  int k = 0;
  sp();
  if (p >= le || src[p] != '(') { ws = s; wl = n; failn("needs its arguments in ( ), like f(1, 2)"); return; }
  p++;
  emn(s, n); em('(');
  sp();
  if (p < le && src[p] != ')') {
    while (!bad) {
      if (k) ems(", ");
      deeper(); eor(); dep--;
      k++;
      sp();
      if (p < le && src[p] == ',') p++; else break;
    }
  }
  need(')');
  em(')');
  if (!bad && k != fa[f]) { ws = s; wl = n; failn("is called with the wrong number of arguments"); }
}
void ename(int s, int n) {                       /* a name was read: a call, a variable or a list element */
  int f, i;
  f = ff(s, n);
  if (f >= 0) { ecall(f, s, n); return; }
  ws = s; wl = n;
  if (p < le && src[p] == '(') { failn("is not a function (no line says `to` and its name)"); return; }
  i = fv(s, n);
  if (i < 0) { failn("was never set: set a variable before you use it"); return; }
  if (vk[i] == 2) {
    if (p >= le || src[p] != '[') { failn("is a list: write it like NAME[3]"); return; }
    p++;
    emn(s, n); em('[');
    deeper(); eor(); dep--;
    need(']');
    em(']');
  } else if (p < le && src[p] == '[') failn("is not a list");
  else emn(s, n);
}
void echar() {                                   /* 'a' or '\n' */
  int k = p + 1, d = src[p + 1];
  if (d == '\\') { k = k + 2; d = src[p + 2]; if (d != 'n' && d != 't' && d != '\\' && d != '\'') d = 0; }
  else { k++; if (d < 32 || d > 126 || d == '\'') d = 0; }
  if (!d || k >= le || src[k] != '\'') { ws = p; wl = 1; fail("a character in single quotes is one letter, like 'a' or '\\n'"); return; }
  emsrc(p, k + 1 - p);
  p = k + 1;
}
void epri() {
  int c, n, k;
  sp();
  if (p >= le) { fail("the line ends too soon: a value is missing"); return; }
  c = src[p];
  if (isdg(c)) {
    n = idn(p);
    for (k = 0; k < n; k++) if (!isdg(src[p + k])) { ws = p; wl = n; failn("is not a number"); return; }
    if (n > 9) { ws = p; wl = n; failn("is too big (9 digits at most)"); return; }
    emsrc(p, n);
    p = p + n;
  } else if (c == '\'') echar();
  else if (c == '(') {
    p++;
    deeper(); em('('); eor(); dep--;
    need(')');
    em(')');
  } else if (isal(c)) {
    n = idn(p);
    ws = p; wl = n;
    if (eqw(p, n, "args")) { p = p + n; usedarg = 1; ems("(ac - 1)"); }
    else if (eqw(p, n, "arg")) { p = p + n; usedarg = 1; ems("pA("); deeper(); epri(); dep--; em(')'); }
    else if (resv(p, n)) failn("is a word of the language, not a value");
    else { k = p; p = p + n; ename(k, n); }
  } else { ws = p; wl = 1; failn("is not understood here"); }
}
void eun() {
  sp();
  if (p < le && src[p] == '-') { p++; deeper(); ems("(-"); eun(); em(')'); dep--; }
  else epri();
}
void emul() {
  int c;
  eun();
  while (!bad) {
    sp();
    if (p >= le) return;
    c = src[p];
    if (c == '*') { p++; ems(" * "); }
    else if (c == '/') { p++; ems(" / "); }
    else if (c == '%' || (lw(c) == 'm' && wd("mod"))) { if (c == '%') p++; ems(" % "); }
    else if (lw(c) == 't' && wd("times")) ems(" * ");
    else return;
    eun();
  }
}
void eadd() {
  int c;
  emul();
  while (!bad) {
    sp();
    if (p >= le) return;
    c = src[p];
    if (c == '+') { p++; ems(" + "); }
    else if (c == '-') { p++; ems(" - "); }
    else if (lw(c) == 'p' && wd("plus")) ems(" + ");
    else if (lw(c) == 'm' && wd("minus")) ems(" - ");
    else return;
    emul();
  }
}
void ecmp() {
  int c, d;
  eadd();
  sp();
  if (bad || p >= le) return;
  c = src[p]; d = src[p + 1];
  if (c == '<') { p++; if (d == '=') { p++; ems(" <= "); } else ems(" < "); }
  else if (c == '>') { p++; if (d == '=') { p++; ems(" >= "); } else ems(" > "); }
  else if (c == '=') { p++; if (d == '=') p++; ems(" == "); }
  else if (c == '!' && d == '=') { p = p + 2; ems(" != "); }
  else if (lw(c) == 'i' && wd("is")) { if (wd("not")) ems(" != "); else ems(" == "); }
  else return;
  eadd();
}
void enot() {
  if (pk('n') && wd("not")) { deeper(); ems("!("); enot(); em(')'); dep--; }
  else ecmp();
}
void eand() { enot(); while (!bad && pk('a') && wd("and")) { ems(" && "); enot(); } }
void eor() { eand(); while (!bad && pk('o') && wd("or")) { ems(" || "); eand(); } }

/* ---- lines */
void trim() { while (le > p && (src[le - 1] == ' ' || src[le - 1] == 9)) le--; }
int trailw(char *w) {                            /* the line ends in the word w: cut it */
  int n = strlen(w), s = le - n;
  if (s <= p || isal(src[s - 1]) || isdg(src[s - 1]) || !eqw(s, n, w)) return 0;
  le = s;
  trim();
  return 1;
}
void hdr(int times) {                            /* cut the optional ending of a block header */
  int again = 1;
  trim();
  while (again) {
    again = 0;
    if (le > p && src[le - 1] == ':') { le--; trim(); again = 1; }
    else if (trailw("then") || trailw("do") || (times && trailw("times"))) again = 1;
  }
}
void fin() { sp(); if (p < le) junk(); em('\n'); }
void hd() { sp(); if (p < le) junk(); }
void push(int kind) {
  if (nb >= 30) { fail("is nested too deeply (30 blocks at most)"); return; }
  bk[nb] = kind; bh[nb] = ind; bi[nb] = -1; bl[nb] = ln; nb++;
  if (kind == 3) ld++;
}
void emloc(int sc, int from) {                   /* the declarations of a function or of the program */
  int i;
  for (i = from; i < nv; i++) if (vs[i] == sc) {
    os("int "); osn(vn, i);
    if (vk[i] == 1) os(" = 0;\n");
    else { oc('['); onum(vz[i]); os("];\n"); }
  }
  for (i = 0; i < tmx[sc]; i++) { os("int k"); oc('0' + i); os(" = 0;\n"); }
}
void endfn() {
  int i;
  os("int "); osn(fnm, curf); oc('(');
  for (i = 0; i < fa[curf]; i++) { if (i) os(", "); os("int "); osn(vn, fstart + i); }
  os(") {\n");
  emloc(2, fstart + fa[curf]);
  for (i = 0; i < fn; i++) oc(fb[i]);
  os("return 0;\n}\n");
  nv = fstart; scope = 1; cur = 0;
}
void pop() {
  nb--;
  lastk = bk[nb];
  if (lastk == 4) endfn();
  else { ems("}\n"); if (lastk == 3) ld--; }
}
void fnhead() {                                  /* after `to`: pass 1 only enters the function, pass 2 declares its parameters */
  int s, n, k = 0, i;
  hdr(0);
  if (!gname()) return;
  s = ws; n = wl;
  i = ff(s, n);
  if (i >= 0 && fl[i] != ln) { failn("is defined twice"); return; }
  if (pass == 2 && fv(s, n) >= 0) { failn("is already in use"); return; }
  if (i < 0) {
    if (nf >= 60) { fail("too many functions (60 at most)"); return; }
    nmset(fnm, nf, s, n); fh[nf] = hs(s, n); fa[nf] = 0; fl[nf] = ln; i = nf; nf++;
  }
  curf = i;
  while (!bad) {
    sp();
    while (p < le && (src[p] == ',' || src[p] == '(' || src[p] == ')' || src[p] == ' ')) p++;
    if (p >= le) break;
    if (!gname()) return;
    if (pass == 2) decl(ws, wl);
    k++;
    if (pass == 1) fa[i] = k;
  }
}
/* an assignable thing, written as C: a variable or a list element. Returns 1 for a name that is new (in ws, wl); the caller
 * declares it after the rest of the line is understood, so that `set x to x + 1` fails when x was never set. */
int lv(int create) {
  int s, n, i;
  if (!gname()) return 0;
  s = ws; n = wl;
  i = fv(s, n);
  if (p < le && src[p] == '[') {
    if (i < 0 || vk[i] != 2) { ws = s; wl = n; failn("is not a list"); return 0; }
    p++;
    emn(s, n); em('[');
    deeper(); eor(); dep--;
    need(']');
    em(']');
    return 0;
  }
  if (i >= 0 && vk[i] == 2) { failn("is a list: write it like NAME[3]"); return 0; }
  if (i < 0 && !create) { failn("was never set: set a variable before you use it"); return 0; }
  emn(s, n);
  return i < 0;
}
void stset() {
  int nw, s, n;
  nw = lv(1); s = ws; n = wl;
  if (bad) return;
  if (!wd("to")) {
    sp();
    if (p < le && src[p] == '=') p++;
    else { fail("set needs `to`, as in: set x to 5"); return; }
  }
  ems(" = ");
  eor();
  if (nw) decl(s, n);
  em(';');
  fin();
}
int fw(char *w) {                                /* where the word w stands on the rest of the line, or -1 */
  int i = p, n;
  while (i < le) {
    if (isal(src[i]) || isdg(src[i])) {
      n = idn(i);
      if (isal(src[i]) && eqw(i, n, w)) return i;
      i = i + n;
    } else i++;
  }
  return -1;
}
void stadd(int sub) {                            /* add E to x, subtract E from x: written as x += E; */
  int e0 = p, q, z;
  if (sub) q = fw("from"); else q = fw("to");
  if (q < 0) {
    if (sub) fail("subtract needs `from`, as in: subtract 1 from x"); else fail("add needs `to`, as in: add 1 to x");
    return;
  }
  p = q + (sub ? 4 : 2);
  lv(0);
  if (bad) return;
  if (sub) ems(" -= "); else ems(" += ");
  z = p;
  p = e0;
  eor();
  sp();
  if (!bad && p != q) junk();
  p = z;
  em(';');
  fin();
}
void stlist() {
  int s, n, v = 0, k, j;
  if (!gname()) return;
  s = ws; n = wl;
  sp();
  k = idn(p);
  for (j = 0; j < k; j++) if (!isdg(src[p + j])) k = 0;
  if (!k) { fail("list needs a size, as in: list a 100"); return; }
  if (k > 4) { fail("a list holds 1 to 8000 numbers"); return; }
  for (j = 0; j < k; j++) v = v * 10 + src[p + j] - '0';
  p = p + k;
  if (v < 1 || v > 8000) { fail("a list holds 1 to 8000 numbers"); return; }
  lsum = lsum + v;
  if (lsum > 16000) { fail("lists hold 16000 numbers at most in all"); return; }
  ws = s; wl = n;
  if (ff(s, n) >= 0 || fv(s, n) >= 0) { failn("is already in use"); return; }
  hd();
  if (scope == 2) addv(s, n, 2, 2, v);
  else {
    addv(s, n, 2, 0, v);
    os("int "); osn(vn, nv - 1); oc('['); onum(v); os("];\n");
  }
}
void str() {                                     /* "some text": print("some text"); */
  int c;
  p++;
  ems("print(\"");
  while (!bad && p < le && src[p] != '"') {
    c = src[p];
    if (c == '\\') {
      if (p + 1 >= le || (src[p + 1] != 'n' && src[p + 1] != 't' && src[p + 1] != '\\' && src[p + 1] != '"')) {
        fail("text may only use the escapes \\n \\t \\\\ \\\""); return;
      }
      em('\\'); em(src[p + 1]); p = p + 2;
    } else if (c < 32 || c > 126) { fail("text may only hold plain letters, digits and signs"); return; }
    else { em(c); p++; }
  }
  if (p >= le) { fail("the closing \" of a text is missing"); return; }
  p++;
  ems("\");");
  nstr++;
  if (nstr > 500) fail("too many pieces of text (500 at most)");
}
void stsay(int nl) {
  int first = 1;
  sp();
  while (!bad && p < le) {
    if (!first) ems("putc(32);");
    first = 0;
    if (src[p] == '"') str();
    else { ems("puti("); eor(); ems(");"); }
    sp();
    if (p < le && src[p] == ',') {
      p++;
      sp();
      if (p >= le) fail("the line ends too soon: an item is missing after the comma");
    }
  }
  if (nl) ems("putc(10);");
  em('\n');
}
void emk() { em('k'); em('0' + ld); }
void loopopen(int needk) {                       /* a loop needs its own k0.. when it counts */
  if (ld >= 8) { fail("loops are nested too deeply (8 at most)"); return; }
  if (needk && ld + 1 > tmx[scope]) tmx[scope] = ld + 1;
}
void stfor() {
  int s, n, i, down;
  if (!gname()) return;
  s = ws; n = wl;
  i = fv(s, n);
  if (i >= 0 && vk[i] == 2) { failn("is a list, not a number"); return; }
  if (!wd("from")) { fail("for needs `from`, as in: for i from 1 to 10"); return; }
  loopopen(1);
  emn(s, n); ems(" = ");
  eor();
  ems(";\n");
  down = wd("down");
  if (!wd("to")) { fail("for needs `to`, as in: for i from 1 to 10"); return; }
  emk(); ems(" = ");
  eor();
  hd();
  ems(";\nfor (; ");
  emn(s, n);
  if (down) ems(" >= "); else ems(" <= ");
  emk(); ems("; ");
  emn(s, n);
  if (down) ems("--"); else ems("++");
  ems(") {\n");
  if (i < 0) decl(s, n);
  push(3);
}
int kw(int n, char *w) { if (eqw(p, n, w)) { p = p + n; return 1; } return 0; }
void stline() {                                  /* one statement; the indentation is settled */
  int n, k;
  sp();
  n = idn(p);
  if (kw(n, "to")) {
    if (nb > 0) { fail("a function (`to`) must start at the left margin"); return; }
    scope = 2; fstart = nv; cnt[2] = 0; tmx[2] = 0; fn = 0; cur = 1;
    fnhead();
    push(4);
  }
  else if (kw(n, "give")) { ems("return "); sp(); if (p < le) eor(); else em('0'); em(';'); fin(); }
  else if (kw(n, "set")) stset();
  else if (kw(n, "add")) stadd(0);
  else if (kw(n, "subtract")) stadd(1);
  else if (kw(n, "list")) stlist();
  else if (kw(n, "if")) { hdr(0); ems("if ("); eor(); hd(); ems(") {\n"); push(1); }
  else if (kw(n, "else") || kw(n, "otherwise")) {
    if (lastk != 1) { fail("else needs an if just above it, at the same indent"); return; }
    hdr(0);
    if (wd("if")) { ems("else if ("); eor(); hd(); ems(") {\n"); push(1); }
    else { hd(); ems("else {\n"); push(2); }
  }
  else if (kw(n, "while")) { hdr(0); loopopen(0); ems("while ("); eor(); hd(); ems(") {\n"); push(3); }
  else if (kw(n, "repeat")) {
    hdr(1);
    loopopen(1);
    ems("for ("); emk(); ems(" = ");
    eor();
    hd();
    ems("; "); emk(); ems(" > 0; "); emk(); ems("--) {\n");
    push(3);
  }
  else if (kw(n, "for")) { hdr(0); stfor(); }
  else if (kw(n, "stop")) { if (ld < 1) fail("stop only works inside a loop"); else ems("break;"); fin(); }
  else if (kw(n, "skip")) { if (ld < 1) fail("skip only works inside a loop"); else ems("continue;"); fin(); }
  else if (kw(n, "say")) stsay(1);
  else if (kw(n, "show")) stsay(0);
  else if (kw(n, "read")) {
    n = lv(1);
    if (bad) return;
    ems(" = getchar();");
    if (n) decl(ws, wl);
    fin();
  }
  else {
    n = idn(p);
    k = p + n;
    while (k < le && src[k] == ' ') k++;
    if (n && isal(src[p]) && src[p + n] == '(') { epri(); em(';'); fin(); }
    else if (n && isal(src[p]) && k < le && (src[k] == '[' || (src[k] == '=' && src[k + 1] != '='))) stset();
    else { ws = p; wl = n; if (!wl) wl = 1; failn("does not start a line I know"); }
  }
}
int nxt() {                                      /* the next line that is not blank: p, le, ind, tabbed */
  int s, e, i, q, c;
  while (rp < sn) {
    s = rp;
    e = s;
    while (e < sn && src[e] != '\n') e++;
    rp = e + 1;
    ln++;
    i = s; q = 0;
    while (i < e) {                              /* a # inside a text or a character is not a comment */
      c = src[i];
      if (q) { if (c == '\\') i++; else if (c == q) q = 0; }
      else if (c == '"' || c == '\'') q = c;
      else if (c == '#') break;
      i++;
    }
    le = i < e ? i : e;
    while (le > s && (src[le - 1] == ' ' || src[le - 1] == 9 || src[le - 1] == 13)) le--;
    i = s; tabbed = 0;
    while (i < le && (src[i] == ' ' || src[i] == 9)) { if (src[i] == 9) tabbed = 1; i++; }
    if (i < le) { p = i; ind = i - s; return 1; }
  }
  return 0;
}
void doline() {
  int ex;
  lastk = 0;
  if (tabbed) { fail("indent with spaces, not tabs"); return; }
  if (nb > 0 && bi[nb - 1] < 0) {
    if (ind <= bh[nb - 1]) { failat(bl[nb - 1], "nothing is indented under this line"); return; }
    bi[nb - 1] = ind;
  }
  while (nb > 0 && bi[nb - 1] > ind) pop();
  ex = nb > 0 ? bi[nb - 1] : 0;
  if (ind != ex) { fail("this line is indented differently from the lines above it"); return; }
  dep = 0;
  stline();
}
void prc(int c) { if (c < 32 || c > 126) c = '?'; putc(c); }
void prs(char *s) { while (*s) { putc(*s); s++; } }
int pseudo(int argc, char **argv) {
  int fd, r, c, i;
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) { print("pseudo: line 0: cannot open the file "); for (i = 0; argv[1][i]; i++) prc(argv[1][i]); putc(10); return 1; }
    while (sn < 12289 && (r = read(fd, src + sn, 12289 - sn)) > 0) sn = sn + r;
    close(fd);
  } else {
    while (sn < 12289 && (c = getchar()) >= 0) { src[sn] = c; sn++; }
  }
  if (sn > 12288) { print("pseudo: line 1: the program is longer than 12288 bytes\n"); return 1; }
  pass = 1; scope = 1;
  while (nxt()) if (ind == 0 && wd("to")) { fnhead(); bad = 0; }
  rp = 0; ln = 0; nb = 0; nv = 0; pass = 2; scope = 1; cur = 0; cnt[2] = 0;
  while (!bad && nxt()) doline();
  if (!bad && nb > 0 && bi[nb - 1] < 0) failat(bl[nb - 1], "nothing is indented under this line");
  if (!bad) {
    while (nb > 0) pop();
    os("int main(int argc, char **argv) {\n");
    emloc(1, 0);
    if (usedarg) os("ac = argc;\nav = argv;\n");
    if (on + mn > 24000) toolong();
  }
  if (bad) {
    print("pseudo: line "); puti(eln); print(": ");
    if (named) { putc(39); for (i = 0; i < enl; i++) prc(src[ens + i]); print("' "); }
    prs(msg); putc(10);
    return 1;
  }
  if (usedarg) prs("int ac;\nchar **av;\nint pA(int n) {\nif (n < 0 || n >= ac) return 0;\nreturn atoi(av[n]);\n}\n");
  for (i = 0; i < on; i++) putc(ob[i]);
  for (i = 0; i < mn; i++) putc(mb[i]);
  prs("return 0;\n}\n");
  return 0;
}
