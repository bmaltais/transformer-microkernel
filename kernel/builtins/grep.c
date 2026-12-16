/* tmk-builtin: grep */
/* grep [-v] [-i] [-c] PAT [FILE]: a flag word is a dash and then only v (the lines that lack the text), i (letters of either case, ASCII) and c (print how many lines
 * match, not the lines); a word that is not one is the pattern. */
static const char *grep_pat;
static int grep_found, grep_inv, grep_icase, grep_count, grep_hits;
/* 1, 2, 3 for the flag letters v, i, c, else 0. The barriers keep clang from folding the compares into a bit test (1 << c & mask: a shift by a variable, a loop in the lowering) */
static int grep_flag(int c) {
    if (c == 'v') return 1;
    __asm__("" : "+r"(c));
    if (c == 'i') return 2;
    __asm__("" : "+r"(c));
    if (c == 'c') return 3;
    return 0;
}
static int grep_lc(int c) { if (c >= 'A') if (c <= 'Z') return c + 32; return c; }
/* Lines of iobuf[0, lim) that hold the pattern, each printed with a newline (without -v an empty line never matches). The last piece without a newline counts as a line. */
static void grep_seg(int lim) {
    int s = 0, i, pl = slen(grep_pat);
    for (i = 0; i <= lim; i++) {
        if (i < lim) { if (iobuf[i] != '\n') continue; }
        if (i > s || (grep_inv && i < lim)) {
            int j, hit = 0;
            for (j = s; j + pl <= i; j++) {
                int k = 0;
                if (grep_icase) { while (k < pl) { if (grep_lc(iobuf[j + k]) != grep_lc(grep_pat[k])) break; k++; } }
                else { while (k < pl) { if (iobuf[j + k] != grep_pat[k]) break; k++; } }
                if (k == pl) { hit = 1; break; }
            }
            if (hit != grep_inv) {
                grep_hits++; grep_found = 0;
                if (!grep_count) { write(1, iobuf + s, i - s); putc_fd(1, '\n'); }
            }
        }
        s = i + 1;
    }
}
/* a stream: whole lines of a piece at a time, the rest of the last line moves to the front. A line of 128 KiB or more is refused, not cut. */
static int cmd_grep(void) {
    int fd, have = 0, n, last, rc = 0, k = 1, j;
    grep_inv = 0; grep_icase = 0; grep_count = 0; grep_hits = 0;   /* statics outlive a call */
    while (k < argc) {   /* flag words first */
        const char *w = argv[k];
        if (w[0] != '-' || w[1] == 0) break;
        for (j = 1; w[j]; j++) if (grep_flag(w[j]) == 0) break;
        if (w[j]) break;
        for (j = 1; w[j]; j++) { int f = grep_flag(w[j]); if (f == 1) grep_inv = 1; if (f == 2) grep_icase = 1; if (f == 3) grep_count = 1; }
        k++;
    }
    if (k >= argc) { err("grep", "usage: grep [-v] [-i] [-c] PAT [FILE]", 0); return 2; }
    fd = sopen(k + 1);
    if (fd < 0) return 2;
    grep_pat = argv[k]; grep_found = 1;
    while (1) {
        n = sread(fd, iobuf + have, PIPECAP - have);
        if (n < 0) { rfail(k + 1); rc = 2; break; }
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
    if (grep_count) { if (!rc) { putn_fd(1, grep_hits); putc_fd(1, '\n'); } }
    return rc ? rc : grep_found;
}
