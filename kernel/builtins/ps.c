/* tmk-builtin: ps */
static int cmd_ps(void) {
    int i;
    puts_fd(1, "PID PPID CMD\n");
    for (i = 0; i < NPROC; i++) {
        if (ptab[i].state == 0) continue;
        putn_fd(1, ptab[i].pid); putc_fd(1, ' '); putn_fd(1, ptab[i].ppid); putc_fd(1, ' ');
        puts_fd(1, ptab[i].name); putc_fd(1, '\n');
    }
    return 0;
}
