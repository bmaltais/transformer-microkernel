/* tmk-builtin: tail */
/* tail [-n LINES | -c BYTES | -LINES] [FILE]: the end of a stream. It keeps a window of the last 64 to 128 KiB it read (a longer stream is cut at the front: after a cut the first
 * line shown is the first whole one). */
static int cmd_tail(void) {
    int cnt = 10, first = 1, by = 0, cut = 0, fd, n, i, k = 0, s = 0, tot = 0;
    if (argc > 2) {
        if (seq(argv[1], "-n")) { cnt = atoi_s(argv[2]); first = 3; }
        else if (seq(argv[1], "-c")) { cnt = atoi_s(argv[2]); first = 3; by = 1; }
    }
    if (first == 1) { if (argc > 1) { i = dash_num(argv[1]); if (i >= 0) { cnt = i; first = 2; } } }
    fd = sopen(first);
    if (fd < 0) return 1;
    while ((n = sread(fd, iobuf + tot, PIPECAP - tot)) > 0) {
        tot = tot + n;
        if (tot == PIPECAP) { blk(iobuf, iobuf + PIPECAP / 2, PIPECAP / 2); tot = PIPECAP / 2; cut = 1; }
    }
    sclose(fd);
    if (n < 0) return rfail(first);
    if (by) { s = tot - cnt; if (s < 0) s = 0; }
    else if (cnt == 0) s = tot;
    else {
        i = tot - 1;   /* the last byte is not looked at: a line's newline ends it */
        while (i > 0) { i--; if (iobuf[i] == '\n') { k++; if (k == cnt) { s = i + 1; break; } } }
        if (cut) if (s == 0) { while (s < tot) { if (iobuf[s] == '\n') break; s++; } if (s < tot) s++; }
    }
    write(1, iobuf + s, tot - s);
    return 0;
}
