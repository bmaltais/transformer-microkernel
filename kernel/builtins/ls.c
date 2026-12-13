/* tmk-builtin: ls */
static char ls_name[256];   /* a host name is up to 255 bytes */
static int cmd_ls(void) {
    const char *path = argc > 1 ? argv[1] : ".";
    int fd = open(path, M_READ);
    if (fd < 0) { err("ls", "no such file or directory", path); return 1; }
    int t;
    if (is_file(ftab[cur->fd[fd]].kind)) { puts_fd(1, path); putc_fd(1, '\n'); close(fd); return 0; }
    while ((t = syscall(SYS_READDIR, fd, (int)ls_name, 256)) > 0) {
        puts_fd(1, ls_name);
        if (t == T_DIR) putc_fd(1, '/');
        putc_fd(1, '\n');
    }
    close(fd);
    return 0;
}
