char line[500];
int rev(int argc, char **argv) {
  int c, n = 0, fd = -1;
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) { puts("rev: no such file"); putchar('\n'); return 1; }
  }
  while (1) {
    if (argc > 1) c = getc(fd); else c = getchar();
    if (c == -1 || c == '\n' || n == 500) {
      while (n > 0) { n--; putchar(line[n]); }
      if (c == '\n') putchar('\n');
    }
    if (c == -1) break;
    if (c != '\n') { line[n] = c; n++; }
  }
  if (argc > 1) close(fd);
  return 0;
}
