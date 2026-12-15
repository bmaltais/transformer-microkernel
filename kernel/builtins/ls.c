/* tmk-builtin: ls */
static char ls_name[256];   /* a host name is up to 255 bytes */
/* one argument: a file prints its name, a folder its entries; `head` (several arguments) puts "NAME:" before a folder, and a blank line before every one but the first (head 2) */
static int ls_one(const char *path, int head) {
    int fd = open(path, M_READ);
    if (fd < 0) { err("ls", "no such file or directory", path); return 1; }
    int t;
    if (is_file(ftab[cur->fd[fd]].kind)) { puts_fd(1, path); putc_fd(1, '\n'); close(fd); return 0; }
    if (head == 2) putc_fd(1, '\n');
    if (head) { puts_fd(1, path); puts_fd(1, ":\n"); }
    while ((t = syscall(SYS_READDIR, fd, (int)ls_name, 256)) > 0) {
        puts_fd(1, ls_name);
        if (t == T_DIR) putc_fd(1, '/');
        putc_fd(1, '\n');
    }
    close(fd);
    return 0;
}
static int cmd_ls(void) {
    int i, rc = 0;
    if (argc < 2) return ls_one(".", 0);
    for (i = 1; i < argc; i++) rc |= ls_one(argv[i], argc > 2 ? (i > 1) + 1 : 0);
    return rc;
}
