/* suite: a workout of Tiny C. Functions, recursion, arrays, strings, pointers, a small virtual machine.
 * Every line it prints is computed again in tests/test_tc_tools.py, in Python. */
int a[40];
int b[40];
int c[40];
char sieve[512];
char dead[64];
char text[64];
char coded[32];
char rle_out[64];
int mat[16];
int mat2[16];
int mat3[16];
int stack[16];
int seed = 7;
int vm_sp;
int vm_steps;
int prog1[16] = {1, 5, 5, 1, -1, 2, 5, 6, 2, 7};
int prog2[16] = {1, 2, 1, 3, 2, 1, 4, 3, 5, 3, 1, 7, 4, 7};
char *names[6] = {"level", "tiny", "noon", "compiler", "radar", "weights"};

int rnd(int m) {
  seed = (seed * 37 + 11) % 1009;
  return seed % m;
}

void nl() {
  putc('\n');
}

/* ---- numbers */
int gcd(int x, int y) {
  if (y == 0) return x;
  return gcd(y, x % y);
}

void t_gcd() {
  int i, s = 0, l = 1;
  for (i = 1; i <= 60; i++) s += gcd(i, 36);
  for (i = 1; i <= 12; i++) l = l / gcd(l, i) * i;
  print("gcd ");
  puti(s);
  putc(' ');
  puti(l);
  nl();
}

void t_sieve() {
  int i, j, n = 0, last = 0;
  for (i = 2; i < 500; i++) sieve[i] = 1;
  for (i = 2; i * i < 500; i++) {
    if (sieve[i]) {
      for (j = i * i; j < 500; j += i) sieve[j] = 0;
    }
  }
  for (i = 2; i < 500; i++) {
    if (sieve[i]) {
      n++;
      last = i;
    }
  }
  print("primes ");
  puti(n);
  putc(' ');
  puti(last);
  nl();
}

int isqrt(int n) {
  int lo = 0, hi = 46340, mid;
  while (lo < hi) {
    mid = (lo + hi + 1) / 2;
    if (mid * mid <= n) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

int powmod(int base, int e, int m) {
  int r = 1;
  base = base % m;
  while (e > 0) {
    if (e % 2) r = r * base % m;
    base = base * base % m;
    e = e / 2;
  }
  return r;
}

int divisor_sum(int n) {
  int i, s = 0;
  for (i = 1; i < n; i++) {
    if (n % i == 0) s += i;
  }
  return s;
}

void t_numbers() {
  int i, perfect = 0;
  print("sqrt ");
  puti(isqrt(1000000));
  putc(' ');
  puti(isqrt(99999));
  putc(' ');
  puti(powmod(7, 100, 1009));
  nl();
  print("perfect");
  for (i = 2; i < 50; i++) {
    if (divisor_sum(i) == i) {
      putc(' ');
      puti(i);
      perfect++;
    }
  }
  nl();
}

int fibr(int n) {
  if (n < 2) return n;
  return fibr(n - 1) + fibr(n - 2);
}

void t_fib() {
  int i, x = 0, y = 1, t;
  for (i = 0; i < 20; i++) {
    t = x + y;
    x = y;
    y = t;
  }
  print("fib ");
  puti(x);
  putc(' ');
  puti(fibr(15));
  nl();
}

int collatz(int n) {
  int s = 0;
  while (n != 1) {
    if (n % 2) n = 3 * n + 1;
    else n = n / 2;
    s++;
  }
  return s;
}

void t_collatz() {
  int i, best = 0, at = 1, s;
  for (i = 1; i < 60; i++) {
    s = collatz(i);
    if (s > best) {
      best = s;
      at = i;
    }
  }
  print("collatz ");
  puti(at);
  putc(' ');
  puti(best);
  nl();
}

/* ---- sorting, with pointer parameters */
void fill(int *x, int n) {
  int i;
  for (i = 0; i < n; i++) x[i] = rnd(1000);
}

void copy(int *dst, int *src, int n) {
  int i;
  for (i = 0; i < n; i++) dst[i] = src[i];
}

void bubble(int *x, int n) {
  int i, j, t;
  for (i = 0; i < n - 1; i++) {
    for (j = 0; j < n - 1 - i; j++) {
      if (x[j] > x[j + 1]) {
        t = x[j];
        x[j] = x[j + 1];
        x[j + 1] = t;
      }
    }
  }
}

void insertion(int *x, int n) {
  int i, j, v;
  for (i = 1; i < n; i++) {
    v = x[i];
    j = i - 1;
    while (j >= 0 && x[j] > v) {
      x[j + 1] = x[j];
      j--;
    }
    x[j + 1] = v;
  }
}

void selection(int *x, int n) {
  int i, j, m, t;
  for (i = 0; i < n - 1; i++) {
    m = i;
    for (j = i + 1; j < n; j++) {
      if (x[j] < x[m]) m = j;
    }
    t = x[i];
    x[i] = x[m];
    x[m] = t;
  }
}

int same(int *x, int *y, int n) {
  int i;
  for (i = 0; i < n; i++) {
    if (x[i] != y[i]) return 0;
  }
  return 1;
}

int checksum(int *x, int n) {
  int i, s = 0;
  for (i = 0; i < n; i++) s = (s + (i + 1) * x[i]) % 100003;
  return s;
}

void t_sort() {
  fill(a, 40);
  copy(b, a, 40);
  bubble(b, 40);
  copy(c, a, 40);
  insertion(c, 40);
  print("sorted ");
  puti(same(b, c, 40));
  selection(a, 40);
  putc(' ');
  puti(same(a, b, 40));
  putc(' ');
  puti(checksum(b, 40));
  putc(' ');
  puti(b[0]);
  putc(' ');
  puti(b[39]);
  nl();
}

/* ---- strings */
int slen(char *s) {
  int n = 0;
  while (s[n]) n++;
  return n;
}

void rev(char *s, char *d) {
  int n = slen(s), i;
  for (i = 0; i < n; i++) d[i] = s[n - 1 - i];
  d[n] = 0;
}

int pal(char *s) {
  int i, n = slen(s);
  for (i = 0; i < n / 2; i++) {
    if (s[i] != s[n - 1 - i]) return 0;
  }
  return 1;
}

int vowels(char *s) {
  int n = 0;
  char ch;
  while ((ch = *s) != 0) {
    if (ch == 'a' || ch == 'e' || ch == 'i' || ch == 'o' || ch == 'u') n++;
    s++;
  }
  return n;
}

int words(char *s) {
  int n = 0, inw = 0;
  while (*s) {
    if (*s == ' ') inw = 0;
    else {
      if (!inw) n++;
      inw = 1;
    }
    s++;
  }
  return n;
}

void caesar(char *s, char *d, int k) {
  int i = 0, ch;
  while (s[i]) {
    ch = s[i];
    if (ch >= 'a' && ch <= 'z') ch = 'a' + (ch - 'a' + k + 26) % 26;
    d[i] = ch;
    i++;
  }
  d[i] = 0;
}

/* run-length encoding: "aaabccddddd" -> "a3b1c2d5" */
void rle(char *s, char *d) {
  int i = 0, o = 0, run;
  while (s[i]) {
    run = 1;
    while (s[i + run] == s[i]) run++;
    d[o] = s[i];
    d[o + 1] = '0' + run;
    o += 2;
    i += run;
  }
  d[o] = 0;
}

void t_str() {
  int i, p = 0, v = 0;
  rev("tiny c compiler", text);
  puts(text);
  for (i = 0; i < 6; i++) {
    p += pal(names[i]);
    v += vowels(names[i]);
  }
  print("pal ");
  puti(p);
  putc(' ');
  puti(v);
  putc(' ');
  puti(words("the quick brown fox jumps over the lazy dog"));
  nl();
  caesar("hello tiny world", coded, 3);
  puts(coded);
  caesar(coded, text, -3);
  puts(text);
  rle("aaabccddddd", rle_out);
  puts(rle_out);
}

/* ---- a matrix, a ring and a stack machine */
void matmul(int *x, int *y, int *z) {
  int i, j, k, s;
  for (i = 0; i < 4; i++) {
    for (j = 0; j < 4; j++) {
      s = 0;
      for (k = 0; k < 4; k++) s += x[i * 4 + k] * y[k * 4 + j];
      z[i * 4 + j] = s;
    }
  }
}

void t_mat() {
  int i, tr = 0, sum = 0;
  for (i = 0; i < 16; i++) {
    mat[i] = i % 5 + 1;
    mat2[i] = (i * 3) % 7;
  }
  matmul(mat, mat2, mat3);
  matmul(mat3, mat3, mat);
  for (i = 0; i < 4; i++) tr += mat[i * 5];
  for (i = 0; i < 16; i++) sum += mat[i];
  print("mat ");
  puti(tr);
  putc(' ');
  puti(sum);
  nl();
}

int josephus(int n, int k) {
  int pos = n - 1, left = n, cnt, last = 0, i;
  for (i = 0; i < n; i++) dead[i] = 0;
  while (left > 0) {
    cnt = 0;
    while (cnt < k) {
      pos = (pos + 1) % n;
      if (!dead[pos]) cnt++;
    }
    dead[pos] = 1;
    left--;
    last = pos + 1;
  }
  return last;
}

/* ops: 1 push n, 2 add, 3 mul, 4 sub, 5 dup, 6 jnz target, 7 halt */
int vm(int *code) {
  int pc = 0, sp = 0, op;
  vm_steps = 0;
  while (vm_steps < 1000) {
    op = code[pc];
    pc++;
    vm_steps++;
    if (op == 1) {
      stack[sp] = code[pc];
      sp++;
      pc++;
    } else if (op == 2) {
      sp--;
      stack[sp - 1] = stack[sp - 1] + stack[sp];
    } else if (op == 3) {
      sp--;
      stack[sp - 1] = stack[sp - 1] * stack[sp];
    } else if (op == 4) {
      sp--;
      stack[sp - 1] = stack[sp - 1] - stack[sp];
    } else if (op == 5) {
      stack[sp] = stack[sp - 1];
      sp++;
    } else if (op == 6) {
      sp--;
      if (stack[sp]) pc = code[pc];
      else pc++;
    } else if (op == 7) break;
    else return -1;
  }
  vm_sp = sp;
  return stack[sp - 1];
}

void t_vm() {
  int r;
  r = vm(prog2);
  print("vm ");
  puti(r);
  putc(' ');
  puti(vm_steps);
  r = vm(prog1);
  putc(' ');
  puti(r);
  putc(' ');
  puti(vm_sp);
  putc(' ');
  puti(vm_steps);
  putc(' ');
  puti(josephus(41, 3));
  nl();
}

void put_base(int n, int base) {
  char d[20];
  int i = 0;
  if (n == 0) {
    putc('0');
    return;
  }
  while (n > 0) {
    d[i] = n % base;
    i++;
    n = n / base;
  }
  while (i > 0) {
    i--;
    putc(d[i] < 10 ? '0' + d[i] : 'a' + d[i] - 10);
  }
}

int popc(int n) {
  int c = 0;
  while (n) {
    c += n % 2;
    n = n / 2;
  }
  return c;
}

void t_base() {
  int i, s = 0;
  print("base ");
  put_base(2024, 2);
  putc(' ');
  put_base(2024, 8);
  putc(' ');
  put_base(2024, 16);
  putc(' ');
  for (i = 0; i < 256; i++) s += popc(i);
  puti(s);
  nl();
}

int suite() {
  t_gcd();
  t_sieve();
  t_numbers();
  t_fib();
  t_collatz();
  t_sort();
  t_str();
  t_mat();
  t_vm();
  t_base();
  return 0;
}
