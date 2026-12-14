int collatz(int argc, char **argv) {
  int n; int c = 0;
  if (argc < 2) { puts("error"); return 1; }
  n = atoi(argv[1]);
  if (n < 1) { puts("error"); return 1; }
  while (n > 1) {
    if (n % 2) { n += n / 2 + 1; c += 2; }
    else { n /= 2; c++; }
  }
  puti(c); putc(10);
  return 0;
}
