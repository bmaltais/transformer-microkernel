/* every way a Tiny C tool stores to memory or changes a local: the output is what any C compiler gives */
int g;
int ga[6];
char gb[8];
int bump(int x) { g += x; return g; }
int main(int argc, char **argv) {
  int i = 0, j, k;
  char *p = gb;
  int *q = ga;
  i++; ++i; i--; --i; i += 5; i -= 2; i = i + 7; i = i - 3; i += 0 - 4; i = 1 + i;
  j = i++; k = ++i; puti(i); putc(' '); puti(j); putc(' '); puti(k); putc(10);
  j = (i += 2); k = (i -= 1); puti(i); putc(' '); puti(j * 10 + k); putc(' '); j = (i = i + 1); puti(i); puti(j); putc(' '); j = i--; k = --i; puti(j); puti(k); putc(10);
  for (i = 0; i < 6; i++) ga[i] = i * i;
  ga[1] = 5; ga[2] = ga[1] = 7; j = (ga[3] = 9) + 1; k = ga[4] = ga[5] = ga[0] = 2;
  for (i = 0; i < 6; i++) { puti(ga[i]); putc(' '); } puti(j); puti(k); putc(10);
  gb[0] = 'a'; gb[1] = gb[2] = 'b'; j = (gb[3] = 100); gb[4] = 0;
  puts(gb); puti(j); putc(10);
  ga[1]++; ++ga[2]; ga[3]--; --ga[4]; j = ga[0]++; k = ++ga[5]; puti(j); putc(' '); puti(k); putc(' ');
  j = ga[1]--; k = --ga[2]; puti(j); putc(' '); puti(k); putc(10);
  ga[1] += 3; ga[2] -= 2; j = (ga[3] += 10); k = (ga[4] -= 1); i = ga[5] += ga[1] -= 1;
  for (i = 0; i < 6; i++) { puti(ga[i]); putc(' '); } puti(j); puti(k); putc(10);
  gb[0]++; gb[1]--; ++gb[2]; j = gb[3]++; k = ++gb[3]; gb[0] += 2; gb[1] -= 1; puts(gb); puti(j); putc(' '); puti(k); putc(10);
  *p = 'z'; p++; *p = 'y'; p[1] = 'x'; (*p)++; *q = 4; q++; *q = 6; (*q)++; q[1] += 5; *q++ = 8; *q-- = 9; g = 1; g++; ++g; g += 3; g = g + 1;
  puts(gb); for (i = 0; i < 4; i++) { puti(ga[i]); putc(' '); } puti(g); putc(10);
  g = 0; i = 1;
  if (i > 0 && (ga[0] = 3)) puti(ga[0]); if (i < 0 && (ga[1] = 3)) puti(ga[1]); if (i > 5 || (ga[2] = 33)) puti(ga[2]); if (bump(1) > 0 && (g += 2) > 0) puti(g);
  puts("");
  i = (ga[0] = 11) > 5 ? (ga[1] = 12) : (ga[2] = 13); puti(i); puti(ga[1]); puti(ga[2]); j = 3; while (j--) gb[j] = 'm' + j; puts(gb);
  j = 0; for (i = 10; i > 0; i -= 3) j += i; for (i = 0; i < 20; i += 7) j++; puti(j); puti(i); putc(10);
  return ga[0] + g;
}
