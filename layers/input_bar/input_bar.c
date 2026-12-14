/* input_bar FILE: what the prompt offers for the text typed so far. Facts in, one per line, answers out: `ghost LINE`, `hint TEXT`, `tab WORD`.
 *   typed TEXT | prev LINE | usage TEXT | cand WORD | past KIND COUNT AGE PREVSAME LINE   (past: newest first; KIND command, english or meta)
 * The rule: from 2 characters, the newest past line that starts with the text and followed the same previous line; else the newest one;
 * an english line only when it was sent twice or more; else the one candidate there is. No ghost: the usage of the typed command is the hint.
 * The tab words are the candidates that past lines used, the most used first. It only chooses: the host checks every answer. */
char b[8192];
char *pl[100]; int pk[100]; int pc[100]; int pp[100];
char *cand[40]; int score[40];
int starts(char *s, char *t) { while (*t) { if (*s != *t) return 0; s++; t++; } return 1; }
int same(char *s, char *t, int n) { int i = 0; while (i < n) { if (s[i] != t[i]) return 0; i++; } return 1; }
char *word(char *s) { while (*s && *s != ' ') s++; if (*s) { *s = 0; s++; } return s; }
int input_bar(int argc, char **argv) {
  int fd, k, n = 0, p = 0, np = 0, nc = 0, i, j, tl, hl, best, hit;
  char *typed = ""; char *usage = 0; char *s; char *t;
  if (argc < 2) { puts("input_bar FILE"); return 1; }
  fd = open(argv[1]);
  if (fd < 0) { puts("input_bar: no such file"); return 1; }
  while (n < 8191 && (k = read(fd, &b[n], 8191 - n)) > 0) n += k;
  close(fd);
  if (n >= 8191) { puts("input_bar: too many facts"); return 1; }
  while (b[p]) {
    s = &b[p];
    while (b[p] && b[p] != '\n') p++;
    if (b[p]) { b[p] = 0; p++; }
    if (starts(s, "typed ")) typed = s + 6;
    else if (starts(s, "usage ")) usage = s + 6;
    else if (starts(s, "cand ") && nc < 40) cand[nc++] = s + 5;
    else if (starts(s, "past ") && np < 100) {
      s = s + 5; pk[np] = s[0];
      s = word(s); pc[np] = atoi(s);
      s = word(s); s = word(s); pp[np] = atoi(s);
      pl[np++] = word(s);
    }
  }
  tl = strlen(typed);
  hl = tl;
  while (hl && typed[hl - 1] != ' ') hl--;
  hit = -1;
  if (tl >= 2) {
    for (i = 0; i < np; i++)
      if (starts(pl[i], typed) && pl[i][tl] && (pk[i] != 'e' || pc[i] > 1)) {
        if (pp[i]) { hit = i; break; }
        if (hit < 0) hit = i;
      }
    if (hit >= 0) { print("ghost "); puts(pl[hit]); }
    else if (nc == 1 && strcmp(cand[0], typed + hl)) { print("ghost "); for (i = 0; i < hl; i++) putchar(typed[i]); puts(cand[0]); }
  }
  if (hit < 0 && usage) { print("hint "); puts(usage); }
  if (nc > 1) {
    for (i = 0; i < nc; i++) {
      score[i] = 0;
      for (j = 0; j < np; j++) if (same(pl[j], typed, hl) && starts(pl[j] + hl, cand[i])) score[i] += pc[j];
    }
    for (k = 0; k < nc; k++) {
      best = -1;
      for (i = 0; i < nc; i++) if (score[i] > 0 && (best < 0 || score[i] > score[best])) best = i;
      if (best < 0) break;
      print("tab "); puts(cand[best]); score[best] = 0;
    }
  }
  return 0;
}
