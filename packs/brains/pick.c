char nm[2048], ln[256];
int n, out[32], tr[64], ps[64], tm[64], co[64], f[12], any;
char *name(int i) { return &nm[i * 64]; }
int find(char *s) {
  int i;
  for (i = 0; i < n; i++) if (!strcmp(name(i), s)) return i;
  return -1;
}
int line(int fd) {
  int c, k = 0;
  while ((c = getc(fd)) != -1 && c != '\n') if (k < 255) ln[k++] = c;
  ln[k] = 0;
  return c != -1 || k > 0;
}
void brains() {
  int d, t, i, fd;
  d = opendir("/etc/brains");
  if (d < 0) return;
  while (n < 32 && (t = readdir(d, name(n), 64)) > 0)
    if (t == 1 && strcmp(name(n), "off") && strcmp(name(n), "roles") && strcmp(name(n), "refresh")) n++;
  close(d);
  fd = open("/etc/brains/off");
  if (fd < 0) return;
  while (line(fd)) {
    for (i = 0; ln[i] && ln[i] != ' '; i++) {}
    ln[i] = 0;
    i = find(ln);
    if (i >= 0) out[i] = 1;
  }
  close(fd);
}
void add(int k, char *o) {
  char *s;
  int j;
  if (!strcmp(o, "corrected")) { ps[k]--; return; }
  tr[k]++;
  if (!strcmp(o, "ok")) ps[k]++;
  s = &ln[f[7]];
  for (j = 0; s[j] && s[j] != '.'; j++) {}
  tm[k] += atoi(s) * 10;
  if (s[j]) tm[k] += atoi(&s[j + 1]);
  co[k] += atoi(&ln[f[10]]);
}
int listed(char *list, char *s) {
  int i = 0, j;
  while (list[i]) {
    for (j = 0; s[j] && list[i + j] == s[j]; j++) {}
    if (!s[j] && (!list[i + j] || list[i + j] == ',')) return 1;
    while (list[i] && list[i] != ',') i++;
    if (list[i]) i++;
  }
  return 0;
}
int score(int k) {
  int p = ps[k], t;
  if (!tr[k]) return 0;
  if (p < 0) p = 0;
  t = tm[k] / tr[k];
  if (t > 300) t = 300;
  return 100000 * p / (tr[k] + 2) - co[k] / tr[k] - t * 1000 / 36;
}
int pick(int argc, char **argv) {
  int fd, i, k, m, b, now, explore, best = -1, v, top = 0;
  char *o, *path = "/var/brains/log";
  if (argc < 6) { puts("usage: pick ROLE TASK NEED NOW RAND [AFTER [LOG]]"); return 1; }
  now = atoi(argv[4]);
  explore = atoi(argv[5]) % 10 == 0;
  if (argc > 7) path = argv[7];
  brains();
  fd = open(path);
  if (fd >= 0) {
    while (line(fd)) {
      i = 0;
      for (k = 0; k < 11; k++) {
        while (ln[i] == ' ') i++;
        if (!ln[i]) break;
        f[k] = i;
        while (ln[i] && ln[i] != ' ') i++;
        if (ln[i]) ln[i++] = 0;
      }
      if (k < 11) continue;
      b = find(&ln[f[3]]);
      if (b < 0) continue;
      o = &ln[f[6]];
      if (!strcmp(o, "down")) {
        if (now - atoi(&ln[f[0]]) <= 60) out[b] = 1;
        continue;
      }
      if (strcmp(o, "ok") && strcmp(o, "fail") && strcmp(o, "corrected")) continue;
      add(b, o);
      if (!strcmp(&ln[f[1]], argv[1]) && !strcmp(&ln[f[2]], argv[2])) { any = 1; add(32 + b, o); }
    }
    close(fd);
  }
  m = any ? 32 : 0;
  for (i = 0; i < n; i++) {
    if (out[i] || (argc > 6 && listed(argv[6], name(i)))) continue;
    v = explore ? -tr[m + i] : score(m + i);
    if (best < 0 || v > top) { best = i; top = v; }
  }
  if (best < 0) return 1;
  print(name(best));
  puts(" - -");
  return 0;
}
