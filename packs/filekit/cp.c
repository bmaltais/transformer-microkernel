/* cp SRC DST: copy a file; refuses to overwrite an existing one */
char buf[4096];
int cp(int argc, char **argv) {
  int i, o, c, n = 0;
  if (argc < 3) { puts("usage: cp SRC DST"); return 1; }
  i = open(argv[1]);
  if (i < 0) { puts("cp: no such file"); return 1; }
  o = open(argv[2]);
  if (o >= 0) { close(o); close(i); puts("cp: target exists"); return 1; }
  o = fopen(argv[2], 1);
  if (o < 0) { close(i); puts("cp: cannot write"); return 1; }
  while ((c = getc(i)) != -1) {
    buf[n] = c; n++;
    if (n == 4096) {
      if (write(o, buf, n) != n) { close(i); close(o); puts("cp: write failed"); return 1; }
      n = 0;
    }
  }
  if (n > 0 && write(o, buf, n) != n) { close(i); close(o); puts("cp: write failed"); return 1; }
  close(i);
  close(o);
  return 0;
}
