/* tmk-builtin: wc */
/* wc [-l | -w | -c] [FILE]: a stream, a piece at a time: any size of file or pipe. A flag prints that one count. */
static int cmd_wc(void) {
    int first = 1, mode = 0, fd, n, i, l = 0, w = 0, inw = 0, tot = 0;
    const char *b = iobuf;
    if (argc > 1) {
        if (seq(argv[1], "-l")) mode = 1;
        else if (seq(argv[1], "-w")) mode = 2;
        else if (seq(argv[1], "-c")) mode = 3;
        if (mode) first = 2;
    }
    fd = sopen(first);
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
    if (n < 0) return rfail(first);
    if (mode == 0) { putn_fd(1, l); putc_fd(1, ' '); putn_fd(1, w); putc_fd(1, ' '); putn_fd(1, tot); }
    else if (mode == 1) putn_fd(1, l);
    else if (mode == 2) putn_fd(1, w);
    else putn_fd(1, tot);
    if (argc > first) { putc_fd(1, ' '); puts_fd(1, argv[first]); }
    putc_fd(1, '\n');
    return 0;
}
