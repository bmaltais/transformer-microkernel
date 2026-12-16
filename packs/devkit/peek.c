char b[100000];
int hex(int c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}
// print one byte; a control byte other than newline and tab is shown as \u00XX
int show(int x) {
  int d;
  if (x == 127 || (x >= 0 && x < 32 && x != '\n' && x != '\t')) {
    print("\\u00");
    putc('0' + x / 16);
    d = x % 16;
    putc(d < 10 ? '0' + d : 'a' + d - 10);
  } else putc(x);
  return 0;
}
int peek(int argc, char **argv) {
  int fd, c, d, n = 0, r = 0, w = 0, i, k, m, j, end, h, l, v;
  char *t;
  if (argc < 3) { puts("usage: peek FILE TEXT"); return 1; }
  t = argv[2];
  m = strlen(t);
  if (m == 0) { puts("usage: peek FILE TEXT"); return 1; }
  fd = open(argv[1]);
  if (fd < 0) { puts("peek: no such file"); return 1; }
  while ((c = getc(fd)) != -1) {
    if (n >= 100000) { close(fd); puts("peek: file too big"); return 1; }
    b[n++] = c;
  }
  close(fd);
  // undo the JSON escapes in place; control escapes stay as written
  while (r < n) {
    c = b[r++];
    if (c == '\\' && r < n) {
      d = b[r];
      if (d == 'n') { c = '\n'; r++; }
      else if (d == 't') { c = '\t'; r++; }
      else if (d == '"' || d == '\\' || d == '/') { c = d; r++; }
      else if (d == 'r' || d == 'b' || d == 'f') { b[w++] = c; c = d; r++; }
      else if (d == 'u' && r + 4 < n && b[r + 1] == '0' && b[r + 2] == '0') {
        h = hex(b[r + 3]);
        l = hex(b[r + 4]);
        if (h >= 0 && l >= 0) {
          v = h * 16 + l;
          if (v >= 32 && v < 127) { c = v; r += 5; }
        }
      }
    }
    b[w++] = c;
  }
  for (i = 0; i + m <= w; i++) {
    k = 0;
    while (k < m && b[i + k] == t[k]) k++;
    if (k == m) {
      j = i - 300;
      if (j < 0) j = 0;
      end = i + m + 500;
      if (end > w) end = w;
      while (j < end) { show(b[j]); j++; }
      putc('\n');
      return 0;
    }
  }
  puts("peek: no match");
  return 1;
}
