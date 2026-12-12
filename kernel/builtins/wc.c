/* tmk-builtin: wc */
static int cmd_wc(void) {
    int n = slurp(1), i, l = 0, w = 0, inw = 0;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) {
        char c = iobuf[i];
        if (c == '\n') l++;
        int sp = 0;
        if (c == ' ') sp = 1;
        if (c == '\n') sp = 1;
        if (c == '\t') sp = 1;
        if (sp) { inw = 0; } else { w = w + 1 - inw; inw = 1; }
    }
    putn_fd(1, l); putc_fd(1, ' '); putn_fd(1, w); putc_fd(1, ' '); putn_fd(1, n);
    if (argc > 1) { putc_fd(1, ' '); puts_fd(1, argv[1]); }
    putc_fd(1, '\n');
    return 0;
}
