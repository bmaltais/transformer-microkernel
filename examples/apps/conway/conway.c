/* conway TAG W H N STATE...      conway TAG W H N soup SEED | gun | acorn | say TEXT...
   Conway's Life, every cell computed by the weights. Prints TAG, then one line "LLLL rows" for every generation (the live cells, then the
   board as letters a-p: one letter is a block of 2 x 2 cells, bit 0 left top, 1 right top, 2 left bottom, 3 right bottom; a row of letters
   for every 2 rows of cells, rows apart by "/"), then the state "WxH:letters" (one letter of a-z A-Z 0-9 _ - for a block of 3 x 2 cells, rows
   in a row, bit 0 to 2 the top row) to give back as STATE. A start (soup, gun, acorn, say) is generation 0. N: the most generations wanted. W is cut
   down to a multiple of 6, H of 4, and both until the board fits; the sizes come back in the state. When the state's board is not that
   size, the old one is centred in the new one, cropped or with dead cells around it. The edges wrap. A fault is one line "TAG ERR reason".
   How it is cheap (a kernel token costs about 30 per load or store, 650 per * / %): a cell is a nibble (0 or 1), 8 cells make a word, and the
   8 lanes are 8 bands of rows of the board (lane k of byte k%4, nibble k/4), so a neighbour is always the same lane of another word: the sums of
   9 cells are 3 loads and an add for 8 cells. A nibble of V = neighbours + 7 * cell is 3, 9 or 10 when the cell lives next. */
char cb[2300];
char sb[2300];
char tbl[256];
char zl[256];
char zh[256];
char pcn[256];
char swp[256];
char ob[1400];
char so[420];
char tx[64];
char vb[4];
char e0[113];
char e1[113];
char g1[113];
char g2[113];
int rbo[96];
char rvv[96];
char dens[64];
char ft[16];
char f16[16];
int tdst[4];
int tsrc[4];
int bdst[4];
int bsrc[4];
int opb[8];
int sob[8];
char lag[56];
int ia, ib;
int hb[4];
int ys[8];
int op[8];
int W, H, S, R, hmax, hmin, nbig, live, ow, oh, Wh, rl;
int *cw;
int *sw;
int *ivb;
char *lt = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-";
char *gl = "orrFrrrErrErrEpqqqqqpErrrrrEFqqEqqFFqqEqqqpqqtrrprrrFrrrFeeeeeFhccccsmrsuyusrqqqqqqFrBvvrrrrzvtrrrorrrrroErrEqqqorrrvsnErrEusrpqqobbEFeeeeeerrrrrrorrrrrkerrrvvBrrrkekrrrrkeeeeFbceiqFortvzroemeeeeoorbceiFEbbobbEcgksFccFqEbbrooqqErroFbceiiiorrorroorrpbboaaaaammaaaameieeeeeaeorbceaeaaaFaaaeeiaaaaammamma";
char *gn = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,!?-':";
char *gp = "yawbybmcncucvcIcJcldpdudvdIdJdaebekeqeueveafbfkfofqfrfwfyfkgqgyglhphminiDpEpDqFqFrFsGs";

int dec(int c) {
  if (c >= 97) return c - 97;
  if (c == 95) return 62;
  if (c >= 65) return c - 39;
  if (c >= 48) return c + 4;
  return 63;
}

/* a live cell (x, y) of the board */
void setc(int x, int y) {
  char *p;
  if (x < 0 || y < 0 || x >= W || y >= H) return;
  p = cb + rbo[y] + x + x + x + x;
  p[0] += rvv[y];
}

/* the tables of bytes of two nibbles */
void tables() {
  int i, j, z, i16, pz;
  char *p4 = "0112122312232334";
  for (i = 0; i < 16; i++) { ft[i] = i == 3 || i == 9 || i == 10; f16[i] = ft[i] ? 16 : 0; }
  z = 0;
  for (j = 0; j < 16; j++) {
    i16 = 0;
    for (i = 0; i < 16; i++) {
      tbl[z] = ft[i] + f16[j];
      zl[z] = 97 + i;
      zh[z] = 97 + j;
      pcn[z] = p4[i] + p4[j] - 96;
      swp[z] = i16 + j;
      i16 += 16;
      z++;
    }
  }
  /* soup letters: a uniform letter keeps its bits when it has at most 2, or 3 with the top bit: about 17% of the cells live */
  z = 0;
  for (j = 0; j < 4; j++) {
    for (i = 0; i < 16; i++) {
      pz = p4[i] - 48;
      if (j == 1 || j == 2) pz++;
      if (j == 3) pz += 2;
      dens[z] = pz <= 2 || (pz == 3 && j >= 2) ? z : 0;
      z++;
    }
  }
}

/* the bands of a board of W x H (H a multiple of 4, at least 16): sizes, and where each row of the board lives */
int layout() {
  int q, e, rem, b, k, r, y, base, h, v, s4;
  q = H / 4;
  e = q / 4;
  rem = q % 4;
  if (q < 4 || W < 6) return 0;
  for (b = 0; b < 4; b++) hb[b] = e + e + (b < rem ? 2 : 0);
  hmax = hb[0];
  hmin = hb[3];
  nbig = rem ? rem : 4;
  S = W + 2;
  R = hmax + 2;
  if (W * H > 2400 || R * S > 560) return 0;
  Wh = W / 2;
  rl = Wh + 1;
  y = 0;
  s4 = S + S + S + S;
  for (k = 0; k < 8; k++) {
    b = k < 4 ? k : k - 4;
    v = k < 4 ? 1 : 16;
    h = hb[b];
    base = (S + 1) * 4 + b;
    opb[k] = 5 + (y / 2) * rl;
    sob[k] = (y / 2) * (W / 3);
    for (r = 0; r < h; r++) {
      rbo[y] = base;
      rvv[y] = v;
      base += s4;
      y++;
    }
  }
  for (b = 0; b < 4; b++) {
    tdst[b] = 4 + b;
    tsrc[b] = b ? 4 * (hb[b - 1] * S + 1) + b - 1 : 4 * (hb[3] * S + 1) + 3;
    bdst[b] = 4 * ((hb[b] + 1) * S + 1) + b;
    bsrc[b] = b < 3 ? 4 * (S + 1) + b + 1 : 4 * (S + 1);
  }
  return 1;
}

/* the border words: what the other side of the board owes */
void wrap() {
  int x, r;
  int *p;
  char *a0, *a1, *a2, *a3, *b0, *b1, *b2, *b3, *s0, *s1, *s2, *s3, *e0, *e1, *e2, *e3;
  a0 = cb + tdst[0]; a1 = cb + tdst[1]; a2 = cb + tdst[2]; a3 = cb + tdst[3];
  b0 = cb + bdst[0]; b1 = cb + bdst[1]; b2 = cb + bdst[2]; b3 = cb + bdst[3];
  s0 = cb + tsrc[0]; s1 = cb + tsrc[1]; s2 = cb + tsrc[2]; s3 = cb + tsrc[3];
  e0 = cb + bsrc[0]; e1 = cb + bsrc[1]; e2 = cb + bsrc[2]; e3 = cb + bsrc[3];
  for (x = W + W + W + W - 4; x >= 0; x -= 4) {
    a0[x] = swp[s0[x]];
    a1[x] = s1[x];
    a2[x] = s2[x];
    a3[x] = s3[x];
    b0[x] = e0[x];
    b1[x] = e1[x];
    b2[x] = e2[x];
    b3[x] = swp[e3[x]];
  }
  p = cw;
  for (r = R; r; r--) {
    p[0] = p[W];
    p[W + 1] = p[1];
    p += S;
  }
}

/* one generation, in place: sums of 3 rows, then V = the 9 sums + 6 * the cell, a nibble of V is 3, 9 or 10 when the cell lives next */
void gen() {
  int n, v, x, t;
  int *a;
  int *b;
  int *c;
  int *d;
  char *m;
  a = cw;
  b = cw + S;
  c = b + S;
  d = sw + S;
  for (n = (R - 2) * S; n; n--) {
    *d = *a + *b + *c;
    a++; b++; c++; d++;
  }
  b = cw + S;
  d = sw + S;
  m = cb + S * 4;
  for (n = (R - 2) * S; n; n--) {
    v = d[-1] + d[0] + d[1];
    x = *b;
    if (x) { t = x + x; t += x; t += t; v += t; }
    if (v) {
      *ivb = v;
      x = vb[0]; if (x) m[0] = tbl[x];
      x = vb[1]; if (x) m[1] = tbl[x];
      x = vb[2]; if (x) m[2] = tbl[x];
      x = vb[3]; if (x) m[3] = tbl[x];
    }
    b++; d++; m += 4;
  }
  wrap();
}

/* the letters of the board in ob: "LLLL rows" */
void frame() {
  int rp, x, nv, t, rr, hh, n;
  int *a;
  int *b;
  char *p0;
  char *p1;
  char *p2;
  char *p3;
  char *p4;
  char *p5;
  char *p6;
  char *p7;
  live = 0;
  rr = 0;
  a = cw + S + 1;
  hh = hmax / 2;
  for (rp = 0; rp < hh; rp++) {
    nv = rp + rp < hmin ? 4 : nbig;
    b = a + S;
    p0 = ob + opb[0] + rr; p1 = ob + opb[1] + rr; p2 = ob + opb[2] + rr; p3 = ob + opb[3] + rr;
    p4 = ob + opb[4] + rr; p5 = ob + opb[5] + rr; p6 = ob + opb[6] + rr; p7 = ob + opb[7] + rr;
    for (x = Wh; x; x--) {
      t = b[0] + b[1] + b[1];
      t += t; t += t;
      *ivb = a[0] + a[1] + a[1] + t;
      t = vb[0]; *p0 = zl[t]; *p4 = zh[t]; live += pcn[t]; p0++; p4++;
      if (nv > 1) { t = vb[1]; *p1 = zl[t]; *p5 = zh[t]; live += pcn[t]; p1++; p5++; }
      if (nv > 2) { t = vb[2]; *p2 = zl[t]; *p6 = zh[t]; live += pcn[t]; p2++; p6++; }
      if (nv > 3) { t = vb[3]; *p3 = zl[t]; *p7 = zh[t]; live += pcn[t]; p3++; p7++; }
      a += 2; b += 2;
    }
    a += S + S - W;
    rr += rl;
  }
  n = live;
  for (x = 0; x < 4; x++) ob[x] = 48;
  while (n >= 1000) { n -= 1000; ob[0]++; }
  while (n >= 100) { n -= 100; ob[1]++; }
  while (n >= 10) { n -= 10; ob[2]++; }
  ob[3] += n;
}

/* "WxH:" at t; its length */
int dims(char *t) {
  int k, i, n;
  k = 0;
  for (i = 0; i < 2; i++) {
    n = i ? H : W;
    if (n >= 100) { t[k] = 48 + n / 100; k++; n %= 100; t[k] = 48 + n / 10; k++; } else if (n >= 10) { t[k] = 48 + n / 10; k++; }
    t[k] = 48 + n % 10; k++;
    t[k] = i ? ':' : 'x'; k++;
  }
  return k;
}

/* the state "WxH:letters" in so, from the letters of the last frame in ob (3 letters of 2 x 2 cells are 2 of 3 x 2); returns its length */
int state() {
  int r, g, k, w3, o, q, n3, d0, d1, d2, d3;
  char *f;
  char *p;
  char c0, c1, c2;
  for (k = 0; k < 16; k++) {
    o = 97 + k;
    q = k;
    d0 = 0; d1 = 0; d2 = 0; d3 = 0;
    if (q >= 8) { q -= 8; d3 = 1; }
    if (q >= 4) { q -= 4; d2 = 1; }
    if (q >= 2) { q -= 2; d1 = 1; }
    d0 = q;
    e0[o] = d0 + d1 + d1 + (d2 ? 8 : 0) + (d3 ? 16 : 0);
    e1[o] = (d0 ? 4 : 0) + (d2 ? 32 : 0);
    g1[o] = d1 + (d3 ? 8 : 0);
    g2[o] = d0 + d0 + (d1 ? 4 : 0) + (d2 ? 16 : 0) + (d3 ? 32 : 0);
  }
  k = dims(so);
  w3 = W / 3;
  n3 = W / 6;
  p = so + k;
  f = ob + 5;
  for (r = H / 2; r; r--) {
    for (g = n3; g; g--) {
      c0 = f[0]; c1 = f[1]; c2 = f[2];
      p[0] = lt[e0[c0] + e1[c1]];
      p[1] = lt[g1[c1] + g2[c2]];
      f += 3; p += 2;
    }
    f++;
  }
  *p = 10;
  return k + w3 * (H / 2) + 1;
}

/* a letter v of 6 cells at x, y */
void letter(int v, int x, int y) {
  if (v >= 32) { v -= 32; setc(x + 2, y + 1); }
  if (v >= 16) { v -= 16; setc(x + 1, y + 1); }
  if (v >= 8) { v -= 8; setc(x, y + 1); }
  if (v >= 4) { v -= 4; setc(x + 2, y); }
  if (v >= 2) { v -= 2; setc(x + 1, y); }
  if (v) setc(x, y);
}

/* the letters of UTF-8 text: a-z and the accented letters of Latin-1 (195, then 128 to 191) as their capital without the accent, a curly
   apostrophe as ', OE for its ligature; any other character that is not ASCII is left out */
char *la = "AAAAAAACEEEEIIIIDNOOOOOXOUUUUYTSAAAAAAACEEEEIIIIDNOOOOOXOUUUUYTY";
int tl = 0;
void text(char *p) {
  int c, d;
  if (tl && tl < 60) { tx[tl] = ' '; tl++; }
  while (*p && tl < 59) {
    c = *p;
    p++;
    if (c >= 97 && c <= 122) c -= 32;
    if (c >= 128) {
      d = *p;
      if (c == 195 && d >= 128) c = la[d - 128];
      else if (c == 197 && (d == 146 || d == 147)) { tx[tl] = 'O'; tl++; c = 'E'; }
      else if (c == 226 && d == 128 && p[1] == 153) c = 39;
      else c = 0;
      while (*p >= 128 && *p < 192) p++;
    }
    if (c) { tx[tl] = c; tl++; }
  }
}

/* say TEXT: the n characters of tx (upper case) in lines of the board's width, each centred, in the 5 x 7 font */
void say(int n) {
  int i, j, k, l, cpl, nl, x0, y0, g, v, c, e;
  char ls[8];
  char ll[8];
  cpl = (W - 1) / 6;
  nl = 0;
  i = 0;
  while (i < n && nl < 8 && (nl + 1) * 9 - 2 <= H) {
    while (i < n && tx[i] == ' ') i++;
    if (i >= n) break;
    j = i + cpl;
    if (j >= n) j = n;
    else if (tx[j] != ' ') {
      k = j;
      while (k > i && tx[k] != ' ') k--;
      if (k > i) j = k;
    }
    e = j;
    while (e > i && tx[e - 1] == ' ') e--;
    ls[nl] = i;
    ll[nl] = e - i;
    nl++;
    i = j;
  }
  y0 = (H - nl * 9 + 2) / 2;
  for (l = 0; l < nl; l++) {
    x0 = (W - ll[l] * 6 + 1) / 2;
    for (i = 0; i < ll[l]; i++) {
      c = tx[ls[l] + i];
      for (g = 0; gn[g] && gn[g] != c; g++) { }
      if (gn[g]) {
        for (j = 0; j < 7; j++) {
          v = dec(gl[g * 7 + j]);
          for (k = 0; k < 5; k++) {
            if (v >= 16) { setc(x0 + i * 6 + k, y0 + l * 9 + j); v -= 16; }
            v += v;
          }
        }
      }
    }
  }
}

/* about 17% of the cells, from a lagged Fibonacci sequence seeded by SEED */
void soup(int seed) {
  int i, g, x, y, xt, yt, v, w3, n;
  w3 = W / 3;
  n = w3 * (H / 2);
  x = seed % 64;
  if (x < 0) x = -x;
  y = seed % 61;
  if (y < 0) y = -y;
  y++;
  for (i = 0; i < 55; i++) { g = x + y; if (g >= 64) g -= 64; lag[i] = g; x = y; y = g; }
  ia = 31;
  ib = 0;
  for (i = 110 + n; i; i--) {
    g = lag[ib] + lag[ia];
    if (g >= 64) g -= 64;
    lag[ib] = g;
    ia++; if (ia == 55) ia = 0;
    ib++; if (ib == 55) ib = 0;
    if (i <= n) {
      v = dens[g];
      if (v) {
        xt = n - i;
        yt = 0;
        while (xt >= w3) { xt -= w3; yt++; }
        letter(v, xt * 3, yt * 2);
      }
    }
  }
}

int conway(int argc, char **argv) {
  int i, j, n, g, dx, dy, k, m, x, y, olen;
  char *p;
  char st[420];
  if (argc < 6) { puts("usage: conway TAG W H N STATE | soup SEED | gun | acorn | say TEXT"); return 1; }
  puts(argv[1]);
  W = atoi(argv[2]);
  H = atoi(argv[3]);
  n = atoi(argv[4]);
  W -= W % 6;
  H -= H % 4;
  while (!layout()) {
    if (W < 6 || H < 16) { puts("ERR size"); return 1; }
    if (W > H) W -= 6; else H -= 4;
  }
  tables();
  cw = cb;
  sw = sb;
  ivb = vb;
  p = argv[5];
  m = 0;
  ow = W; oh = H;
  if (p[0] == 's' && p[1] == 'o') {
    m = 1;
    soup(argc > 6 ? atoi(argv[6]) : 1);
  } else if (p[0] == 'g') {
    m = 1;
    if (W < 42 || H < 24) { puts("ERR small"); return 1; }
    dx = (W - 36) / 2;
    dy = (H - 19) / 2;
    for (p = gp; *p; p += 2) setc(dx + dec(p[0]), dy + dec(p[1]));
  } else if (p[0] == 'a') {
    m = 1;
    dx = (W - 7) / 2;
    dy = (H - 3) / 2;
    setc(dx + 1, dy); setc(dx + 3, dy + 1);
    setc(dx, dy + 2); setc(dx + 1, dy + 2); setc(dx + 4, dy + 2); setc(dx + 5, dy + 2); setc(dx + 6, dy + 2);
  } else if (p[0] == 's' && p[1] == 'a') {
    m = 1;
    for (k = 6; k < argc; k++) text(argv[k]);
    j = 0;
    for (k = 0; k < tl; k++) for (i = 0; gn[i]; i++) if (gn[i] == tx[k]) j = 1;
    if (!j) { puts("ERR letters"); return 1; }
    say(tl);
  } else {
    /* the state: WxH: and the letters, in this argument and the ones after it */
    ow = atoi(p);
    while (*p && *p != 'x') p++;
    p++;
    oh = atoi(p);
    while (*p && *p != ':') p++;
    p++;
    i = 0;
    for (k = 5; k < argc; k++) {
      while (*p && i < 400) { st[i] = dec(*p); i++; p++; }
      if (k + 1 < argc) p = argv[k + 1];
    }
    if (ow % 3 || oh % 2 || i != ow / 3 * (oh / 2)) { puts("ERR state"); return 1; }
    dx = (W - ow) / 2;
    dy = (H - oh) / 2;
    i = 0;
    for (y = 0; y < oh; y += 2) {
      for (x = 0; x < ow; x += 3) {
        if (st[i]) letter(st[i], x + dx, y + dy);
        i++;
      }
    }
  }
  for (y = 0; y < H / 2; y++) ob[5 + y * rl + Wh] = '/';
  ob[4] = 32;
  olen = 5 + (H / 2) * rl;
  ob[olen - 1] = 10;
  wrap();
  if (m) { frame(); write(1, ob, olen); }
  for (g = 0; g < n; g++) {
    gen();
    frame();
    write(1, ob, olen);
  }
  if (!m && !n) frame();
  write(1, so, state());
  return 0;
}
