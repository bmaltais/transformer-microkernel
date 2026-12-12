/* tmk-builtin: stat */
static int cmd_stat(void) {
    int st[3], i, rc = 0;
    for (i = 1; i < argc; i++) {
        if (syscall(SYS_STAT, (int)argv[i], (int)st, 0) < 0) { err("stat", "no such file", argv[i]); rc = 1; continue; }
        puts_fd(1, argv[i]); puts_fd(1, st[0] == T_DIR ? ": dir inode=" : ": file inode=");
        putn_fd(1, st[2]); puts_fd(1, " size="); putn_fd(1, st[1]); putc_fd(1, '\n');
    }
    return rc;
}
