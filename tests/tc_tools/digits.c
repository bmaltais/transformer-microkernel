char b[4097];
int c[10];
int digits(int argc, char **argv) {
  int f; int n; int i; int x;
  if (argc < 2) { puts("error"); return 1; }
  f = open(argv[1]);
  if (f < 0) { puts("error"); return 1; }
  while ((n = read(f, b, 4096)) > 0)
    for (i = 0; i < n; i++) {
      x = b[i];
      if (x <= 57) if (x >= 48) c[x - 48]++;
    }
  close(f);
  for (i = 0; i < 10; i++) {
    putc(48 + i); print(": "); puti(c[i]); putc(10);
  }
  return 0;
}
