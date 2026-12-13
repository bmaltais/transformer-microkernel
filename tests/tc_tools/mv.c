/* mv SRC DST: move or rename a file or a folder; into DST when it is a folder. A path that does not fit the buffer (4090 bytes) is refused, never
 * cut. Exit 0, 1 when it cannot, 2 for usage. */
char to[4100];

int base(char *p) {
  int i = 0, b = 0;
  while (p[i]) { if (p[i] == '/') b = i + 1; i++; }
  return b;
}

int mv(int argc, char **argv) {
  int n = 0, i, d;
  if (argc != 3) { puts("usage: mv SRC DST"); return 2; }
  if (strlen(argv[2]) > 4090) { puts("mv: path too long"); return 1; }
  d = opendir(argv[2]);
  for (i = 0; argv[2][i]; i++) { to[n] = argv[2][i]; n++; }
  if (d >= 0) {
    close(d);
    if (n && to[n - 1] != '/') { to[n] = '/'; n++; }
    for (i = base(argv[1]); argv[1][i]; i++) { if (n >= 4090) { puts("mv: path too long"); return 1; } to[n] = argv[1][i]; n++; }
  }
  to[n] = 0;
  if (rename(argv[1], to) < 0) { print("mv: cannot move "); puts(argv[1]); return 1; }
  return 0;
}
