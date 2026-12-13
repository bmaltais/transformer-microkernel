/* tmk-builtin: write */
/* write [-a] <file> <hex>: store the bytes of <hex> (lowercase, 2 digits per byte) into <file> (truncate, or append
 * with -a). Binary-exact counterpart of 'persist': the host mounts the user-fs.tmk overlay through it (Milestone 2),
 * so any text byte (no trailing newline, tabs, bytes >= 0x80) round-trips. A bad digit or a control byte other than
 * \n and \t writes nothing: like typed input and tmk_putc output, files never carry protocol bytes (0x00 0x04 0x05
 * 0x1e ...) that 'cat' would forward to the host. */
static int wr_hv(int c) {
    if (c > 'f') return -1;
    if (c >= 'a') return c - 87;
    if (c > '9') return -1;
    if (c >= '0') return c - '0';
    return -1;
}
static int cmd_write(void) {
    int first = 1, mode = M_TRUNC, n = 0, fd;
    if (argc > 1) { if (seq(argv[1], "-a")) { mode = M_APPEND; first = 2; } }
    if (argc != first + 2) { err("write", "usage: write [-a] file hex", 0); return 1; }
    const char *h = argv[first + 1];
    while (h[0]) {
        int a = wr_hv(h[0]), b = wr_hv(h[1]);
        if (a < 0) { err("write", "bad hex", 0); return 1; }
        if (b < 0) { err("write", "bad hex", 0); return 1; }
        a = a + a; a = a + a; a = a + a; a = a + a; a = a + b;
        if (a < 32) { if (a != 10) { if (a != 9) { err("write", "control byte", 0); return 1; } } }
        iobuf[n] = a; n++; h = h + 2;
    }
    fd = open(argv[first], mode);
    if (fd < 0) { err("write", "cannot write", argv[first]); return 1; }
    if (write(fd, iobuf, n) != n) { close(fd); err("write", "write failed", argv[first]); return 1; }
    if (close(fd) < 0) { err("write", "write failed", argv[first]); return 1; }
    return 0;
}
