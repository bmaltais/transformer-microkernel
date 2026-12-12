/* tmk-builtin: grep */
static int cmd_grep(void) {
    if (argc < 2) { err("grep", "usage: grep PAT [FILE]", 0); return 2; }
    int n = slurp(2);
    if (n < 0) return 2;
    const char *pat = argv[1];
    int pl = slen(pat), s = 0, i, found = 1;
    for (i = 0; i <= n; i++) {
        if (i < n) { if (iobuf[i] != '\n') continue; }
        if (i > s) {
            int j, hit = 0;
            for (j = s; j + pl <= i; j++) {
                int k = 0;
                while (k < pl) { if (iobuf[j + k] != pat[k]) break; k++; }
                if (k == pl) { hit = 1; break; }
            }
            if (hit) { write(1, iobuf + s, i - s); putc_fd(1, '\n'); found = 0; }
        }
        s = i + 1;
    }
    return found;
}
