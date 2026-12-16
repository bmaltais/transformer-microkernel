char b[100000];
int peek(int argc, char **argv) {
  int fd, c, d, n = 0, r = 0, w = 0, i, k, m, j, end;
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
  // undo the JSON escapes in place
  while (r < n) {
    c = b[r++];
    if (c == '\\' && r < n) {
      d = b[r];
      if (d == 'n') { c = '\n'; r++; }
      else if (d == 't') { c = '\t'; r++; }
      else if (d == '"' || d == '\\' || d == '/') { c = d; r++; }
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
      while (j < end) { putc(b[j]); j++; }
      putc('\n');
      return 0;
    }
  }
  puts("peek: no match");
  return 1;
}

