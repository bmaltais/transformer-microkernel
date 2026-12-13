/* tmk-builtin: wc */
static int cmd_wc(void) {
    int n = slurp(1), i, l = 0, w = 0, inw = 0;
    const char *b = iobuf;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) {
        int c = b[i];
        if (c == '\n') { l++; inw = 0; }
        else if (c == ' ' || c == '\t') inw = 0;
        else if (!inw) { w++; inw = 1; }
    }
    putn_fd(1, l); putc_fd(1, ' '); putn_fd(1, w); putc_fd(1, ' '); putn_fd(1, n);
    if (argc > 1) { putc_fd(1, ' '); puts_fd(1, argv[1]); }
    putc_fd(1, '\n');
    return 0;
}
