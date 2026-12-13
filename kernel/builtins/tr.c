/* tmk-builtin: tr */
static int cmd_tr(void) {
    if (argc < 3) { err("tr", "usage: tr SET1 SET2", 0); return 1; }
    const char *a = argv[1], *b = argv[2];
    int bl = slen(b), fd = sopen(3), n, i;
    if (fd < 0) return 1;
    while ((n = sread(fd, iobuf, PIPECAP)) > 0) {
        for (i = 0; i < n; i++) {
            int k = 0;
            while (a[k]) {
                if (a[k] == iobuf[i]) { int j = k; if (j >= bl) j = bl - 1; iobuf[i] = b[j]; break; }
                k++;
            }
        }
        write(1, iobuf, n);
    }
    sclose(fd);
    if (n < 0) return rfail(3);
    return 0;
}
