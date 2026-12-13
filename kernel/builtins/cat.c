/* tmk-builtin: cat */
static int cmd_cat(void) {
    int i, n, o = cur->fd[1];
    if (argc < 2) { while ((n = read(0, iobuf, PIPECAP)) > 0) write(1, iobuf, n); return 0; }
    for (i = 1; i < argc; i++) {
        int fd = open(argv[i], M_READ);
        if (fd < 0) { err("cat", "no such file", argv[i]); continue; }
        if (o >= 0 && ftab[o].kind == F_FILE && ftab[cur->fd[fd]].kind == F_FILE && ftab[o].ino == ftab[cur->fd[fd]].ino) {
            err("cat", "input is the output file", argv[i]); close(fd); continue;   /* cat f >> f would grow f to its limit, a piece at a time */
        }
        while ((n = read(fd, iobuf, PIPECAP)) > 0) write(1, iobuf, n);
        close(fd);
    }
    return 0;
}
