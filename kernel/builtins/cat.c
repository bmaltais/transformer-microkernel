/* tmk-builtin: cat */
static int cmd_cat(void) {
    int i, n, o = cur->fd[1], rc = 0;
    if (argc < 2) { sopen(1); while ((n = sread(0, iobuf, PIPECAP)) > 0) if (write(1, iobuf, n) != n) break; return 0; }
    for (i = 1; i < argc; i++) {
        int fd = open(argv[i], M_READ);
        if (fd < 0) { err("cat", "no such file", argv[i]); continue; }
        int ki = ftab[cur->fd[fd]].kind;
        if (o >= 0 && is_file(ki) && ftab[o].kind == ki && ftab[o].ino == ftab[cur->fd[fd]].ino) {
            err("cat", "input is the output file", argv[i]); close(fd); continue;   /* cat f >> f would grow f to its limit, a piece at a time */
        }
        while ((n = read(fd, iobuf, PIPECAP)) > 0) if (write(1, iobuf, n) != n) break;   /* a write that falls short (a full file, a lost write) ends the copy */
        if (n < 0) { err("cat", "read failed", argv[i]); rc = 1; }
        close(fd);
    }
    return rc;
}
