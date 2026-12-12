/* tmk-builtin: ls */
static int cmd_ls(void) {
    const char *path = argc > 1 ? argv[1] : ".";
    int fd = open(path, M_READ);
    if (fd < 0) { err("ls", "no such file or directory", path); return 1; }
    char name[NAMELEN];
    int t;
    if (ftab[cur->fd[fd]].kind == F_FILE) { puts_fd(1, path); putc_fd(1, '\n'); close(fd); return 0; }
    while ((t = syscall(SYS_READDIR, fd, (int)name, 0)) > 0) {
        puts_fd(1, name);
        if (t == T_DIR) putc_fd(1, '/');
        putc_fd(1, '\n');
    }
    close(fd);
    return 0;
}
