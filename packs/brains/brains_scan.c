char bb[4096]; char st[16384]; char rc[16384]; char rm[8192]; char acc[8192];
char name[256]; char fname[256]; char path[512]; char model[256]; char url[512]; char bkind[64]; char prof[64];
char recipe[256]; char host[128]; char rkind[64]; char efforts[256]; char ctx[32]; char load[32]; char tmp[512]; char pat[512]; char dns[512]; char thr[32]; char num[32]; char lab[128];
int vis;

void out(char *s) { int i = 0; while (s[i]) { putc(s[i]); i++; } }
void copy(char *d, char *s, int max) { int i = 0; while (s[i] && i < max - 1) { d[i] = s[i]; i++; } d[i] = 0; }
void cat2(char *d, char *a, char *b, char *c) { int n = 0, i; for (i = 0; a[i] && n < 500; i++) d[n++] = a[i]; for (i = 0; b[i] && n < 500; i++) d[n++] = b[i]; for (i = 0; c[i] && n < 500; i++) d[n++] = c[i]; d[n] = 0; }
int slurp(char *p, char *buf, int max) { int fd, c, n = 0; buf[0] = 0; fd = open(p); if (fd < 0) return -1; while (n < max - 1 && (c = getc(fd)) != -1) buf[n++] = c; buf[n] = 0; close(fd); return n; }
int starts(char *s, char *p) { int i = 0; while (p[i]) { if (s[i] != p[i]) return 0; i++; } return 1; }
int find(char *s, int from, int to, char *p) { int i; for (i = from; i < to && s[i]; i++) { if (starts(s + i, p)) return i; } return -1; }

int jval(char *s, int from, int to, char *key) {
  int i;
  cat2(pat, "\"", key, "\"");
  i = find(s, from, to, pat);
  if (i < 0) return -1;
  i += strlen(pat);
  while (s[i] == ' ' || s[i] == ':' || s[i] == '\n') i++;
  return i;
}
int quoted(char *s, int i, char *d, int max) {
  int n = 0;
  d[0] = 0;
  if (i < 0 || s[i] != '"') return -1;
  i++;
  while (s[i] && s[i] != '"') { if (n < max - 1) d[n++] = s[i]; i++; }
  d[n] = 0;
  return s[i] ? i + 1 : i;
}
void number(char *s, int i, char *d) {
  int n = 0;
  if (i >= 0) { while (n < 31 && ((s[i] >= '0' && s[i] <= '9') || s[i] == '.')) d[n++] = s[i++]; }
  d[n] = 0;
}
int closing(char *s, int i) {
  int depth = 0, inq = 0;
  while (s[i]) {
    if (inq) { if (s[i] == '\\' && s[i + 1]) i++; else if (s[i] == '"') inq = 0; }
    else if (s[i] == '"') inq = 1;
    else if (s[i] == '{' || s[i] == '[') depth++;
    else if (s[i] == '}' || s[i] == ']') { depth--; if (depth == 0) return i; }
    i++;
  }
  return i;
}

int tkey(char *s, int i, char *key) {
  int n = strlen(key);
  if (!starts(s + i, key)) return -1;
  i += n;
  while (s[i] == ' ') i++;
  if (s[i] != '=') return -1;
  i++;
  while (s[i] == ' ') i++;
  return i;
}
void tval(char *s, char *key, char *d, int max) {
  int i = 0, v, n;
  d[0] = 0;
  while (s[i]) {
    v = tkey(s, i, key);
    if (v >= 0) {
      if (s[v] == '"' || s[v] == '\'') v++;
      n = 0;
      while (s[v] && s[v] != '\n' && s[v] != '"' && s[v] != '\'' && n < max - 1) d[n++] = s[v++];
      d[n] = 0;
      return;
    }
    while (s[i] && s[i] != '\n') i++;
    if (s[i]) i++;
  }
}

void readrecipe() {
  int i = 0, e, v, j, n, table = 0;
  if (!recipe[0] || find(recipe, 0, 255, "/") >= 0) return;
  cat2(path, "/host/omarchy/recipes/", recipe, ".toml");
  if (slurp(path, rc, 16384) < 0) return;
  if (!rkind[0]) copy(rkind, "text", 64);
  while (rc[i]) {
    while (rc[i] == ' ') i++;
    e = i;
    while (rc[e] && rc[e] != '\n') e++;
    if (rc[i] != '#') {
      if (rc[i] == '[') table = 1;
      v = tkey(rc, i, "kind");
      if (v >= 0 && !table) quoted(rc, v, rkind, 64);
      v = tkey(rc, i, "ctx");
      if (v >= 0 && !ctx[0]) number(rc, v, ctx);
      if (find(rc, i, e, "--mmproj") >= 0 || find(rc, i, e, "\"--vision\"") >= 0) vis = 1;
      if (tkey(rc, i, "input") >= 0 && find(rc, i, e, "\"image\"") >= 0) vis = 1;
      v = tkey(rc, i, "reasoning_efforts");
      if (v >= 0) {
        n = 0;
        j = v;
        while (rc[j] && rc[j] != ']') {
          if (rc[j] == '"') {
            j++;
            if (n && n < 250) efforts[n++] = ',';
            while (rc[j] && rc[j] != '"') { if (n < 250) efforts[n++] = rc[j]; j++; }
          }
          if (rc[j]) j++;
        }
        efforts[n] = 0;
      }
    }
    i = rc[e] ? e + 1 : e;
  }
}

int local(char *state) {
  int len, i, end, ob, oe, v;
  len = slurp("/host/omarchy/status.json", st, 16384);
  if (len < 0) return 0;
  i = jval(st, 0, len, "models");
  if (i < 0) return 0;
  end = closing(st, i);
  i++;
  while (i < end) {
    if (st[i] != '"') { i++; continue; }
    i = quoted(st, i, tmp, 512);
    ob = i;
    while (st[ob] && st[ob] != '{') ob++;
    oe = closing(st, ob);
    v = jval(st, ob, oe, "endpoint");
    quoted(st, v, dns, 512);
    if (strcmp(dns, url) == 0 || (strcmp(tmp, model) == 0 && (find(url, 0, 511, "127.0.0.1") >= 0 || find(url, 0, 511, "localhost") >= 0))) {
      quoted(st, jval(st, ob, oe, "recipe"), recipe, 256);
      quoted(st, jval(st, ob, oe, "kind"), rkind, 64);
      number(st, jval(st, ob, oe, "ctx"), ctx);
      if (strcmp(ctx, "0") == 0) ctx[0] = 0;
      number(st, jval(st, ob, oe, "expected_load_seconds"), load);
      quoted(st, jval(st, ob, oe, "unit"), tmp, 512);
      if (strcmp(tmp, "active") == 0) copy(state, "running", 16);
      else if (strcmp(tmp, "inactive") == 0) copy(state, "stopped", 16);
      return 1;
    }
    i = oe + 1;
  }
  return 0;
}

void remote(char *state) {
  int h, t, len, v, end, n;
  h = opendir("/host/omarchy/remotes");
  if (h < 0) return;
  while ((t = readdir(h, fname, 256)) > 0) {
    n = strlen(fname);
    if (t != 1 || n < 6 || strcmp(fname + n - 5, ".json") != 0) continue;
    cat2(path, "/host/omarchy/remotes/", fname, "");
    len = slurp(path, rm, 8192);
    if (len < 0) continue;
    quoted(rm, jval(rm, 0, len, "dns"), dns, 512);
    if (!dns[0]) continue;
    cat2(tmp, "//", dns, "/");
    if (find(url, 0, 511, tmp) < 0) continue;
    quoted(rm, jval(rm, 0, len, "host"), host, 128);
    v = jval(rm, 0, len, "models");
    if (v >= 0) {
      end = closing(rm, v);
      cat2(tmp, "\"", model, "\"");
      if (find(rm, v, end + 1, tmp) < 0) copy(state, "absent", 16);
      else copy(recipe, model, 256);
    }
  }
  close(h);
}

void used(char *prov) {
  int len, i, oe, v, any = 0, k;
  len = slurp("/host/omarchy/accounts.json", acc, 8192);
  i = 0;
  while (len > 0 && prov[0] && (i = find(acc, i, len, "{")) >= 0) {
    oe = closing(acc, i);
    quoted(acc, jval(acc, i, oe, "provider"), tmp, 512);
    if (strcmp(tmp, prov) == 0) {
      number(acc, jval(acc, i, oe, "threshold"), thr);
      v = i;
      while ((v = jval(acc, v, oe, "label")) >= 0) {
        v = quoted(acc, v, lab, 128);
        if (v < 0) break;
        number(acc, jval(acc, v, oe, "percent"), num);
        for (k = 0; lab[k]; k++) { if (lab[k] == ' ') lab[k] = '_'; }
        if (any) putc(',');
        out(lab); putc(':'); if (num[0]) out(num); else putc('-');
        any = 1;
      }
      if (any && thr[0]) { print("/threshold:"); out(thr); }
      break;
    }
    i = oe + 1;
  }
  if (!any) putc('-');
}

void dash(char *s) { if (s[0]) out(s); else putc('-'); }

char state[16];
void brain() {
  char *prov;
  cat2(path, "/etc/brains/", name, "");
  if (slurp(path, bb, 4096) < 0) return;
  tval(bb, "kind", bkind, 64);
  tval(bb, "model", model, 256);
  tval(bb, "url", url, 512);
  tval(bb, "profile", prof, 64);
  recipe[0] = 0; host[0] = 0; rkind[0] = 0; efforts[0] = 0; ctx[0] = 0; load[0] = 0; state[0] = 0; vis = 0;
  prov = "";
  if (strcmp(bkind, "claude") == 0) {
    copy(rkind, "text", 64); copy(efforts, "low,medium,high,xhigh,max", 256); copy(ctx, "200000", 32); vis = 1;
    prov = "claude";
  } else if (strcmp(bkind, "agent-cli") == 0) {
    copy(rkind, "text", 64);
    prov = prof;
  } else if (url[0]) {
    if (!local(state)) {
      if (find(url, 0, 511, "127.0.0.1") >= 0 || find(url, 0, 511, "localhost") >= 0) copy(state, "absent", 16);
      else remote(state);
    }
    readrecipe();
  }
  if (find(bb, 0, 4095, "\nvision = true") >= 0) { vis = 1; if (!rkind[0]) copy(rkind, "text", 64); }
  out(name);
  print(" does="); dash(rkind); if (vis) print(",vision");
  print(" efforts="); dash(efforts);
  print(" ctx="); dash(ctx);
  print(" state="); dash(state);
  print(" load_s="); dash(load);
  print(" used="); used(prov);
  print(" src=");
  if (starts(bb, "# brains.toml")) print("brains.toml");
  else if (starts(bb, "# found, Omarchy")) { print("omarchy"); if (host[0]) { putc(':'); out(host); } }
  else print("/etc/brains");
  putc('\n');
}

int main(int argc, char **argv) {
  int h, t;
  h = opendir("/etc/brains");
  if (h < 0) { puts("brains_scan: cannot read /etc/brains"); return 1; }
  while ((t = readdir(h, name, 256)) > 0) {
    if (t != 1 || strcmp(name, "off") == 0 || strcmp(name, "roles") == 0 || strcmp(name, "refresh") == 0) continue;
    brain();
  }
  close(h);
  return 0;
}
