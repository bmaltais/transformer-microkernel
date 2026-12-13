/* tmk-builtin: grep */
/* Lines of iobuf[0, lim) that hold the pattern, each printed with a newline (an empty line never matches). The last piece without a newline counts as a line. */
static const char *grep_pat;
static int grep_found;
static void grep_seg(int lim) {
    int s = 0, i, pl = slen(grep_pat);
    for (i = 0; i <= lim; i++) {
        if (i < lim) { if (iobuf[i] != '\n') continue; }
        if (i > s) {
            int j, hit = 0;
            for (j = s; j + pl <= i; j++) {
                int k = 0;
                while (k < pl) { if (iobuf[j + k] != grep_pat[k]) break; k++; }
                if (k == pl) { hit = 1; break; }
            }
            if (hit) { write(1, iobuf + s, i - s); putc_fd(1, '\n'); grep_found = 0; }
        }
        s = i + 1;
    }
}
/* a stream: whole lines of a piece at a time, the rest of the last line moves to the front. A line of 128 KiB or more is refused, not cut. */
static int cmd_grep(void) {
    int fd, have = 0, n, last, rc = 0;
    if (argc < 2) { err("grep", "usage: grep PAT [FILE]", 0); return 2; }
    fd = sopen(2);
    if (fd < 0) return 2;
    grep_pat = argv[1]; grep_found = 1;
    while (1) {
        n = sread(fd, iobuf + have, PIPECAP - have);
        if (n < 0) { rfail(2); rc = 2; break; }
        if (n == 0) { grep_seg(have); break; }
        have = have + n;
        last = have;
        while (last > 0) { if (iobuf[last - 1] == '\n') break; last--; }
        if (last == 0) { if (have >= PIPECAP) { err("grep", "line too long", 0); rc = 2; break; } continue; }
        grep_seg(last);
        blk(iobuf, iobuf + last, have - last);
        have = have - last;
    }
    sclose(fd);
    return rc ? rc : grep_found;
}
