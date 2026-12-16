char b[60000];
int s[4000];
int t[4000];
int rev, num, uni;
int val(int x) {
  while (b[x] == ' ' || b[x] == '\t') x++;
  if (b[x] == '+') return 0;
  return atoi(&b[x]);
}
int cmp(int x, int y) {
  int r = 0, p, q;
  if (num) {
    p = val(x); q = val(y);
    if (p < q) r = -1;
    if (p > q) r = 1;
  }
  if (r == 0 && !(num && uni)) r = strcmp(&b[x], &b[y]);
  if (rev) return -r;
  return r;
}
int msort(int lo, int hi) {
  int m, i, j, k;
  if (hi - lo < 2) return 0;
  m = (lo + hi) / 2;
  msort(lo, m);
  msort(m, hi);
  i = lo; j = m;
  for (k = lo; k < hi; k++) {
    if (j >= hi || (i < m && cmp(s[i], s[j]) <= 0)) t[k] = s[i++];
    else t[k] = s[j++];
  }
  for (k = lo; k < hi; k++) s[k] = t[k];
  return 0;
}
int main(int argc, char **argv) {
  int fd = -1, c, i, j, n = 0, lines = 0, start = 0;
  char *a;
  for (i = 1; i < argc; i++) {
    a = argv[i];
    if (a[0] == '-' && a[1]) {
      for (j = 1; a[j]; j++) {
        if (a[j] == 'r') rev = 1;
        else if (a[j] == 'n') num = 1;
        else if (a[j] == 'u') uni = 1;
        else { puts("usage: sort [-r] [-n] [-u] [FILE]"); return 1; }
      }
    } else {
      if (fd >= 0) { puts("sort: one FILE only"); return 1; }
      fd = open(a);
      if (fd < 0) { puts("sort: no such file"); return 1; }
    }
  }
  while (1) {
    if (fd < 0) c = getchar(); else c = getc(fd);
    if (c == -1) break;
    if (n >= 59998) { puts("sort: input too big"); return 1; }
    b[n++] = c;
  }
  if (n > 0 && b[n - 1] != '\n') b[n++] = '\n';
  for (i = 0; i < n; i++) {
    if (b[i] == '\n') {
      if (lines >= 4000) { puts("sort: too many lines"); return 1; }
      b[i] = 0;
      s[lines++] = start;
      start = i + 1;
    }
  }
  msort(0, lines);
  for (i = 0; i < lines; i++) {
    if (uni && i > 0) {
      if (num && val(s[i]) == val(s[i - 1])) continue;
      if (!num && strcmp(&b[s[i]], &b[s[i - 1]]) == 0) continue;
    }
    for (j = s[i]; b[j]; j++) putc(b[j]);
    putc('\n');
  }
  return 0;
}
