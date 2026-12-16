/* mv OLD NEW: rename or move; never overwrites; says why it failed */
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
int fail(char *m) { print("mv: "); puts(m); return 1; }
int mv(int argc, char **argv) {
  int f, n;
  if (argc < 3) { puts("usage: mv OLD NEW"); return 1; }
  if (!isdir(argv[1])) {
    f = open(argv[1]);
    if (f < 0) return fail("no such file");
    close(f);
  }
  norm(argv[1], x);
  n = norm(argv[2], y);
  if (strcmp(x, y) == 0) return fail("same file");
  if (isdir(argv[2])) return fail("target is a folder");
  f = open(argv[2]);
  if (f >= 0) { close(f); return fail("target exists"); }
  while (n > 0 && y[n-1] != '/') n--;
  if (n > 1) {
    y[n-1] = 0;
    if (!isdir(y)) return fail("no such folder for the target");
  }
  if (rename(argv[1], argv[2]) != 0) return fail("cannot rename");
  return 0;
}
