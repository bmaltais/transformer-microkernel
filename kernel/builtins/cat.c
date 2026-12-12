/* tmk-builtin: cat */
static int cmd_cat(void) {
    int i, n;
    if (argc < 2) { while ((n = read(0, iobuf, PIPECAP)) > 0) write(1, iobuf, n); return 0; }
    for (i = 1; i < argc; i++) {
        int fd = open(argv[i], M_READ);
        if (fd < 0) { err("cat", "no such file", argv[i]); continue; }
        while ((n = read(fd, iobuf, PIPECAP)) > 0) write(1, iobuf, n);
        close(fd);
    }
    return 0;
}
