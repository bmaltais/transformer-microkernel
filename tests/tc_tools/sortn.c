int a[32];
int sortn(int argc, char **argv) {
  int i; int j; int x;
  if (argc < 2) { puts("error"); return 1; }
  for (i = 1; i < argc; i++) {
    x = atoi(argv[i]);
    j = i - 1;
    while (j > 0 && a[j - 1] > x) { a[j] = a[j - 1]; j--; }
    a[j] = x;
  }
  j = argc - 1;
  puti(a[0]);
  for (i = 1; i < j; i++) { putc(32); puti(a[i]); }
  putc(10);
  return 0;
}
