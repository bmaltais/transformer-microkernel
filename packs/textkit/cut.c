char l[65536];
int main(int argc, char **argv) {
  int fd = -1, c, i, j, n, d = '\t', lo = 0, hi = 0, f, found, bad = 0;
  char *a, *v;
  for (i = 1; i < argc; i++) {
    a = argv[i];
    if (a[0] == '-' && (a[1] == 'd' || a[1] == 'f')) {
      if (a[2]) v = &a[2];
      else if (i + 1 < argc) v = argv[++i];
      else { bad = 1; break; }
      if (a[1] == 'd') {
        d = v[0];
        if (strlen(v) != 1) bad = 1;
      } else {
        j = 0; lo = 0;
        while (v[j] >= '0' && v[j] <= '9') lo = lo * 10 + v[j++] - '0';
        hi = lo;
        if (v[j] == '-') {
          if (j == 0 && v[1]) lo = 1;
          j++; hi = 0;
          while (v[j] >= '0' && v[j] <= '9') hi = hi * 10 + v[j++] - '0';
          if (hi == 0) hi = 65536;
        }
        if (v[j]) bad = 1;
      }
    } else {
      if (fd >= 0) { puts("cut: one FILE only"); return 1; }
      fd = open(a);
      if (fd < 0) { puts("cut: no such file"); return 1; }
    }
  }
  if (bad || lo < 1 || hi < lo) { puts("usage: cut [-d C] -f N|N-|N-M|-M [FILE]"); return 1; }
  c = 0;
  while (c != -1) {
    n = 0; found = 0;
    while (1) {
      if (fd < 0) c = getchar(); else c = getc(fd);
      if (c == -1 || c == '\n') break;
      if (n >= 65536) { puts("cut: line too long"); return 1; }
      if (c == d) found = 1;
      l[n++] = c;
    }
    if (c == -1 && n == 0) break;
    f = 1;
    for (i = 0; i < n; i++) {
      if (!found) putc(l[i]);
      else if (l[i] == d) {
        f++;
        if (f > lo && f <= hi) putc(d);
      } else if (f >= lo && f <= hi) putc(l[i]);
    }
    putc('\n');
  }
  return 0;
}
