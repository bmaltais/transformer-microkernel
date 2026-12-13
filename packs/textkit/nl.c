int nl(int argc, char **argv) {
  int c, n = 0, start = 1, fd = -1;
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) { puts("nl: no such file"); putchar('\n'); return 1; }
  }
  while (1) {
    if (argc > 1) c = getc(fd); else c = getchar();
    if (c == -1) break;
    if (start) { n++; puti(n); putchar(' '); }
    putchar(c);
    start = c == '\n';
  }
  if (argc > 1) close(fd);
  return 0;
}
