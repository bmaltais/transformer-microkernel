int nl(int argc, char **argv) {
  int c, n = 0, start = 1, fd = -1, x;
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) { puts("nl: no such file"); return 1; }
  }
  while (1) {
    if (fd < 0) c = getchar(); else c = getc(fd);
    if (c == -1) break;
    if (start) {
      if (c == '\n') print("       ");
      else {
        n++;
        for (x = 100000; x > n; x /= 10) putc(' ');
        puti(n);
        putc('\t');
      }
    }
    putc(c);
    start = c == '\n';
  }
  if (!start) putc('\n');
  return 0;
}
