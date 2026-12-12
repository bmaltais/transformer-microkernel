/* tmk-builtin: tr */
static int cmd_tr(void) {
    if (argc < 3) { err("tr", "usage: tr SET1 SET2", 0); return 1; }
    const char *a = argv[1], *b = argv[2];
    int bl = slen(b), n = slurp(3), i;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) {
        int k = 0;
        while (a[k]) {
            if (a[k] == iobuf[i]) { int j = k; if (j >= bl) j = bl - 1; iobuf[i] = b[j]; break; }
            k++;
        }
    }
    write(1, iobuf, n);
    return 0;
}
