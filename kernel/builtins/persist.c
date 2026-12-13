/* tmk-builtin: persist */
/* persist <file>...: emit a TMKW1 frame per file (absolute path, size, checksums, hex bytes). The host turns the
 * frame into a word-store materializer spliced into the running weights (0 replay); on every cold boot the file
 * is recreated from the weights. Frame: "TMKW1 <path> <size> <s1> <s2>\n<hex>\n". */
static void hex2(int b) {
    int h = 0;
    while (b >= 16) { b = b - 16; h++; }
    putc_fd(1, h < 10 ? '0' + h : 'W' + h);
    putc_fd(1, b < 10 ? '0' + b : 'W' + b);
}
static int cmd_persist(void) {
    int i, rc = 0;
    if (argc < 2) { err("persist", "usage: persist file...", 0); return 1; }
    for (i = 1; i < argc; i++) {
        int ino = namei(argv[i], 0);
        if (ino <= 0) { err("persist", "no such file", argv[i]); rc = 1; continue; }
        if (itab[ino].type != T_FILE) { err("persist", "not a file", argv[i]); rc = 1; continue; }
        int n = itab[ino].size, k, s1 = 0, s2 = 0;
        char *d = fdata_of(ino);
        for (k = 0; k < n; k++) { s1 = s1 + (unsigned char)d[k]; s2 = s2 + s1; }
        puts_fd(1, "TMKW1 "); pwd_rec(ino); putc_fd(1, ' ');
        putn_fd(1, n); putc_fd(1, ' '); putn_fd(1, s1); putc_fd(1, ' '); putn_fd(1, s2); putc_fd(1, '\n');
        for (k = 0; k < n; k++) hex2((unsigned char)d[k]);
        putc_fd(1, '\n');
    }
    return rc;
}
