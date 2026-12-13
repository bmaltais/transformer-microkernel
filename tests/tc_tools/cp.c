/* cp SRC DST: copy a file; into DST when it is a folder. A name or path of any length (up to 255 bytes a name, 4 KiB a path), a file of any
 * size, text only (tmk_write refuses a control byte). The copy is written beside DST, as .cp~, and renamed over it, so DST is never left empty or half
 * written, and `cp a ./a` keeps a. A path that does not fit the buffers is refused, never cut. Exit 0, 1 for a file that cannot be read or
 * written, 2 for usage. */
char buf[4096];
char to[4100];
char tmp[4110];

/* where the last name of p starts */
int base(char *p) {
  int i = 0, b = 0;
  while (p[i]) { if (p[i] == '/') b = i + 1; i++; }
  return b;
}

/* to = dst, or dst/name of src when dst is a folder; its length, -1 when it is over 4090 bytes (room is left for the name of the copy) */
int target(char *src, char *dst) {
  int n = 0, i, d;
  if (strlen(dst) > 4090) return -1;
  d = opendir(dst);
  for (i = 0; dst[i]; i++) { to[n] = dst[i]; n++; }
  if (d >= 0) {
    close(d);
    if (n && to[n - 1] != '/') { to[n] = '/'; n++; }
    for (i = base(src); src[i]; i++) { if (n >= 4090) return -1; to[n] = src[i]; n++; }
  }
  to[n] = 0;
  return n;
}

int cp(int argc, char **argv) {
  int in, out, n, i, k;
  if (argc != 3) { puts("usage: cp SRC DST"); return 2; }
  in = open(argv[1]);
  if (in < 0) { print("cp: no such file: "); puts(argv[1]); return 1; }
  n = target(argv[1], argv[2]);
  if (n < 0) { puts("cp: path too long"); close(in); return 1; }
  if (strcmp(to, argv[1]) == 0) { puts("cp: the same file"); close(in); return 1; }
  n = base(to);
  for (i = 0; i < n; i++) tmp[i] = to[i];
  tmp[n] = '.'; tmp[n + 1] = 'c'; tmp[n + 2] = 'p'; tmp[n + 3] = '~'; tmp[n + 4] = 0;
  k = open(tmp);
  if (k >= 0) { close(k); print("cp: temporary name in use: "); puts(tmp); close(in); return 1; }
  out = fopen(tmp, 1);
  if (out < 0) { print("cp: cannot write: "); puts(to); close(in); return 1; }
  while ((n = read(in, buf, 4096)) > 0) {
    if (write(out, buf, n) != n) { print("cp: write failed: "); puts(to); close(in); close(out); unlink(tmp); return 1; }
  }
  close(in);
  if (close(out) < 0) { print("cp: write failed: "); puts(to); unlink(tmp); return 1; }
  if (rename(tmp, to) < 0) { print("cp: cannot write: "); puts(to); unlink(tmp); return 1; }
  return 0;
}
