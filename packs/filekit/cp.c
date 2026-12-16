/* cp SRC DST: copy a file in blocks; never overwrites; removes a half copy */
char buf[4096];
char x[1024];
char y[1024];
int norm(char *s, char *d) {
  int i = 0, n = 0;
  while (s[i] && n < 1023) {
    if ((i == 0 || s[i-1] == '/') && s[i] == '.' && s[i+1] == '/') i += 2;
    else if (s[i] == '/' && n > 0 && d[n-1] == '/') i++;
    else { d[n] = s[i]; n++; i++; }
  }
  d[n] = 0;
  return n;
}
int isdir(char *p) {
  int h = opendir(p);
  if (h < 0) return 0;
  close(h);
  return 1;
}
int fail(char *m) { print("cp: "); puts(m); return 1; }
int cp(int argc, char **argv) {
  int i, o, r, w;
  if (argc < 3) { puts("usage: cp SRC DST"); return 1; }
  if (isdir(argv[1])) return fail("source is a folder");
  i = open(argv[1]);
  if (i < 0) return fail("no such file");
  norm(argv[1], x);
  norm(argv[2], y);
  if (strcmp(x, y) == 0) { close(i); return fail("same file"); }
  if (isdir(argv[2])) { close(i); return fail("target is a folder"); }
  o = open(argv[2]);
  if (o >= 0) { close(o); close(i); return fail("target exists"); }
  o = fopen(argv[2], 1);
  if (o < 0) { close(i); return fail("cannot write"); }
  while ((r = read(i, buf, 4096)) > 0) {
    w = write(o, buf, r);
    if (w != r) {
      close(i); close(o); unlink(argv[2]);
      if (w < 0) return fail("write refused (control byte?), copy removed");
      return fail("disk or quota full, copy removed");
    }
  }
  close(i);
  close(o);
  if (r < 0) { unlink(argv[2]); return fail("read failed, copy removed"); }
  return 0;
}
