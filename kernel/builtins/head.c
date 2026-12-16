/* tmk-builtin: head */
/* head [-n LINES | -c BYTES | -LINES] [FILE] */
static int cmd_head(void) {
    int lines = 10, first = 1, fd, n = 0, i, e = 0, by = 0;
    if (argc > 2) {
        if (seq(argv[1], "-n")) { lines = atoi_s(argv[2]); first = 3; }
        else if (seq(argv[1], "-c")) { lines = atoi_s(argv[2]); first = 3; by = 1; }
    }
    if (first == 1) { if (argc > 1) { i = dash_num(argv[1]); if (i >= 0) { lines = i; first = 2; } } }
    fd = sopen(first);
    if (fd < 0) return 1;
    while (e < lines) {   /* stops reading at the last line (or byte) wanted */
        n = sread(fd, iobuf, PIPECAP);
        if (n <= 0) break;
        if (by) { i = n; if (i > lines - e) i = lines - e; e = e + i; }
        else for (i = 0; i < n; i++) { if (e >= lines) break; if (iobuf[i] == '\n') e++; }
        write(1, iobuf, i);
    }
    sclose(fd);
    if (n < 0) return rfail(first);
    return 0;
}
