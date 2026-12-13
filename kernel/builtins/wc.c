/* tmk-builtin: wc */
/* a stream, a piece at a time: any size of file or pipe */
static int cmd_wc(void) {
    int fd = sopen(1), n, i, l = 0, w = 0, inw = 0, tot = 0;
    const char *b = iobuf;
    if (fd < 0) return 1;
    while ((n = read(fd, iobuf, PIPECAP)) > 0) {
        for (i = 0; i < n; i++) {
            int c = b[i];
            if (c == '\n') { l++; inw = 0; }
            else if (c == ' ' || c == '\t') inw = 0;
            else if (!inw) { w++; inw = 1; }
        }
        tot = tot + n;
    }
    sclose(fd);
    if (n < 0) return rfail(1);
    putn_fd(1, l); putc_fd(1, ' '); putn_fd(1, w); putc_fd(1, ' '); putn_fd(1, tot);
    if (argc > 1) { putc_fd(1, ' '); puts_fd(1, argv[1]); }
    putc_fd(1, '\n');
    return 0;
}
