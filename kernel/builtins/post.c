/* tmk-builtin: post */
/* post [seed]: in-weights Power-On Self-Test. Exercises branches (if/else, loops), arithmetic (add, sub, mul, div, rem,
 * shifts, and), memory (store/load roundtrip through a global array), the call stack (recursion) and prints one line
 * "POST <checksum>". The host passes a fresh nonce seed (0..4095, default 0) and checks the line against
 * tmk/selfcheck.py post_expected(seed), so a hard-coded answer cannot pass. Values stay < 2^16 so the lowered
 * shift/div loops stay short; the volatile base keeps clang from folding the test away. */
static volatile int post_seed = 7;
static int post_mem[4];
static int post_fib(int n) { if (n < 2) return n; return post_fib(n - 1) + post_fib(n - 2); }
static void post_hex(unsigned b) { unsigned d = b >> 4; putc_fd(1, d < 10 ? '0' + d : 'W' + d); d = b & 15; putc_fd(1, d < 10 ? '0' + d : 'W' + d); }
static int cmd_post(void) {
    unsigned h = post_seed + (argc > 1 ? (atoi_s(argv[1]) & 4095) : 0);
    int i;
    for (i = 0; i < 4; i++) {
        unsigned v = (h * 5 + i) & 1023;
        if (v & 1) v = v + (v >> 2); else v = v - (v >> 1) + (h << 1);
        post_mem[i] = v & 255;
        h = (h + v) & 4095;
    }
    for (i = 0; i < 4; i++) h = (h + post_mem[3 - i] / 7 + post_mem[i] % 10) & 4095;
    h = (h * 3 + post_fib(5)) & 65535;
    puts_fd(1, "POST ");
    post_hex(h >> 8);
    post_hex(h & 255);
    putc_fd(1, '\n');
    return 0;
}
