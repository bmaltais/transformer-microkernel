/* tmk-builtin: head */
static int cmd_head(void) {
    int lines = 10, first = 1;
    if (argc > 2) { if (seq(argv[1], "-n")) { lines = atoi_s(argv[2]); first = 3; } }
    int n = slurp(first), i, e = 0;
    if (n < 0) return 1;
    for (i = 0; i < n; i++) { if (e >= lines) break; if (iobuf[i] == '\n') e++; }
    write(1, iobuf, i);
    return 0;
}
