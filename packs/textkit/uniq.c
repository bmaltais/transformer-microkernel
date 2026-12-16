char cur[32768];
char prev[32768];
int emit(int count, int show) {
  int i, w = 1, x;
  if (show) {
    x = count;
    while (x >= 10) { x = x / 10; w++; }
    while (w < 7) { putc(' '); w++; }
    puti(count);
    putc(' ');
  }
  for (i = 0; prev[i]; i++) putc(prev[i]);
  putc('\n');
  return 0;
}
int main(int argc, char **argv) {
  int fd = -1, c = 0, i, n, count = 0, show = 0;
  for (i = 1; i < argc; i++) {
    if (strcmp(argv[i], "-c") == 0) show = 1;
    else {
      if (fd >= 0) { puts("uniq: one FILE only"); return 1; }
      fd = open(argv[i]);
      if (fd < 0) { puts("uniq: no such file"); return 1; }
    }
  }
  while (c != -1) {
    n = 0;
    while (1) {
      if (fd < 0) c = getchar(); else c = getc(fd);
      if (c == -1 || c == '\n') break;
      if (n >= 32767) { puts("uniq: line too long"); return 1; }
      cur[n++] = c;
    }
    if (c == -1 && n == 0) break;
    cur[n] = 0;
    if (count && strcmp(cur, prev) == 0) count++;
    else {
      if (count) emit(count, show);
      for (i = 0; i <= n; i++) prev[i] = cur[i];
      count = 1;
    }
  }
  if (count) emit(count, show);
  return 0;
}
