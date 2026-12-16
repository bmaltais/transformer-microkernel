char line[131000];
int rev(int argc, char **argv) {
  int c = 0, n, fd = -1;
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) { puts("rev: no such file"); return 1; }
  }
  while (c != -1) {
    n = 0;
    while (1) {
      if (fd < 0) c = getchar(); else c = getc(fd);
      if (c == -1 || c == '\n') break;
      if (n >= 131000) { puts("rev: line too long"); return 1; }
      line[n++] = c;
    }
    while (n > 0) putc(line[--n]);
    if (c == '\n') putc('\n');
  }
  return 0;
}
