/* tmk-builtin: head */
static int cmd_head(void) {
    int lines = 10, first = 1, fd, n = 0, i, e = 0;
    if (argc > 2) { if (seq(argv[1], "-n")) { lines = atoi_s(argv[2]); first = 3; } }
    fd = sopen(first);
    if (fd < 0) return 1;
    while (e < lines) {   /* stops reading at the last line wanted */
        n = sread(fd, iobuf, PIPECAP);
        if (n <= 0) break;
        for (i = 0; i < n; i++) { if (e >= lines) break; if (iobuf[i] == '\n') e++; }
        write(1, iobuf, i);
    }
    sclose(fd);
    if (n < 0) return rfail(first);
    return 0;
}
