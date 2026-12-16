int main(int argc, char **argv) {
  char *f, *a;
  int i, j, c, k = 2, used, bad = 0;
  if (argc < 2) { puts("usage: printf FORMAT [ARG]..."); return 1; }
  f = argv[1];
  while (1) {
    used = 0; i = 0;
    while (f[i]) {
      c = f[i++];
      if (c == '\\' && f[i]) {
        c = f[i++];
        if (c == 'n') putc('\n');
        else if (c == 't') putc('\t');
        else if (c == '\\') putc('\\');
        else { putc('\\'); putc(c); }
      } else if (c == '%' && f[i] == '%') { putc('%'); i++; }
      else if (c == '%' && (f[i] == 's' || f[i] == 'd')) {
        if (k < argc) {
          a = argv[k++]; used = 1;
          if (f[i] == 'd') {
            j = 0;
            if (a[0] == '-' || a[0] == '+') j = 1;
            if (j && !a[j]) bad = 1;
            while (a[j] >= '0' && a[j] <= '9') j++;
            if (a[j]) bad = 1;
            if (a[0] == '+') puti(atoi(&a[1]));
            else puti(atoi(a));
          } else for (j = 0; a[j]; j++) putc(a[j]);
        } else if (f[i] == 'd') putc('0');
        i++;
      } else putc(c);
    }
    if (!used || k >= argc) break;
  }
  if (bad) { puts("printf: invalid number"); return 1; }
  return 0;
}
