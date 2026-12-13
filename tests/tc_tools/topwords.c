char buf[8192];
char words[1024];
int count[64];
int nw;

int is_letter(int c) {
  return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

int lower(int c) {
  if (c >= 'A' && c <= 'Z') return c + 32;
  return c;
}

int add(char *w) {
  int i, k;
  char *d;
  for (i = 0; i < nw; i++) {
    if (strcmp(words + i * 16, w) == 0) { count[i]++; return i; }
  }
  if (nw >= 64) return -1;
  d = words + nw * 16;
  for (k = 0; k < 15 && w[k]; k++) d[k] = w[k];
  d[k] = 0;
  count[nw] = 1;
  nw++;
  return nw - 1;
}

void scan(char *s, int n) {
  char w[16];
  int i, k = 0, c;
  for (i = 0; i <= n; i++) {
    c = i < n ? s[i] : 0;
    if (is_letter(c)) {
      if (k < 15) { w[k] = lower(c); k++; }
    } else if (k) {
      w[k] = 0;
      add(w);
      k = 0;
    }
  }
}

int top() {
  int shown, i, best;
  for (shown = 0; shown < 3; shown++) {
    best = -1;
    for (i = 0; i < nw; i++) {
      if (count[i] > 0 && (best < 0 || count[i] > count[best])) best = i;
    }
    if (best < 0) break;
    puti(count[best]);
    putc(' ');
    puts(words + best * 16);
    count[best] = 0 - 1;
  }
  return 0;
}

int topwords(int argc, char **argv) {
  int fd, n = 0, c;
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) { puts("topwords: no such file"); return 1; }
    n = read(fd, buf, 8192);
    close(fd);
  } else {
    while ((c = getchar()) >= 0 && n < 8192) { buf[n] = c; n++; }
  }
  scan(buf, n);
  return top();
}
