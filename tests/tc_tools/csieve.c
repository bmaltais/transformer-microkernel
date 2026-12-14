char c[2048];
int csieve() {
  int i; int j; int n = 0;
  for (i = 2; i < 2000; i++) {
    if (!c[i]) {
      n++;
      for (j = i + i; j < 2000; j += i) c[j] = 1;
    }
  }
  puti(n); putc(10);
  return 0;
}
