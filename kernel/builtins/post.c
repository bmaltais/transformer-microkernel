/* tmk-builtin: post */
/* post: in-weights Power-On Self-Test. Exercises branches (if/else, loops), arithmetic (add, sub, mul, div, rem,
 * shifts, and), memory (store/load roundtrip through a global array), the call stack (recursion) and prints one
 * deterministic line "POST OK <checksum>" (or "POST FAIL <checksum>"). Values stay < 2^16 so the lowered
 * shift/div loops stay short. The seed is volatile so clang cannot fold the test away; tmk/selfcheck.py holds the
 * same algorithm in Python (POST_EXPECT) and the host gate checks the line. */
#define POST_EXPECT 0xa7bu
static volatile int post_seed = 7;
static int post_mem[8];
static int post_fib(int n) { if (n < 2) return n; return post_fib(n - 1) + post_fib(n - 2); }
static int cmd_post(void) {
    unsigned h = post_seed, k;
    int i;
    for (i = 0; i < 8; i++) {
        unsigned v = (h * 5 + i) & 1023;
        if (v & 1) v = v + (v >> 2); else v = v - (v >> 1) + (h << 1);
        post_mem[i] = v & 255;
        h = (h + v) & 4095;
    }
    for (i = 0; i < 8; i++) h = (h + post_mem[7 - i] / 7 + post_mem[i] % 10) & 4095;
    h = (h * 3 + post_fib(10)) & 65535;
    puts_fd(1, h == POST_EXPECT ? "POST OK " : "POST FAIL ");
    for (k = 4096; k > 0; k = k / 16) { int d = h / k; h = h - d * k; putc_fd(1, d < 10 ? '0' + d : 'W' + d); }
    putc_fd(1, '\n');
    return 0;
}
