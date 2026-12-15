/* tmk-builtin: ls */
static char ls_name[256];   /* a host name is up to 255 bytes */
/* GNU's order: the files named print first (pass 0, which also reports what is missing), then each folder (pass 1) under "NAME:" when several arguments were given, a blank line before every part but the first */
static int ls_one(const char *path, int pass, int *shown) {
    int fd = open(path, M_READ);
    int t;
    if (fd < 0) { if (pass == 0) { err("ls", "no such file or directory", path); return 1; } return 0; }
    if (is_file(ftab[cur->fd[fd]].kind)) {
        if (pass == 0) { puts_fd(1, path); putc_fd(1, '\n'); *shown = 1; }
        close(fd);
        return 0;
    }
    if (pass == 0) { close(fd); return 0; }
    if (*shown) putc_fd(1, '\n');
    *shown = 1;
    if (argc > 2) { puts_fd(1, path); puts_fd(1, ":\n"); }
    while ((t = syscall(SYS_READDIR, fd, (int)ls_name, 256)) > 0) {
        puts_fd(1, ls_name);
        if (t == T_DIR) putc_fd(1, '/');
        putc_fd(1, '\n');
    }
    close(fd);
    return 0;
}
static int cmd_ls(void) {
    int i, pass, rc = 0, shown = 0, end = argc < 2 ? 2 : argc;
    for (pass = 0; pass < 2; pass++)
        for (i = 1; i < end; i++) rc |= ls_one(argc < 2 ? "." : argv[i], pass, &shown);
    return rc;
}
