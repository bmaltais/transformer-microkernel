/* args A B ...: print the argument count, then each argument between '<' and '>' on a line of its own. What the shell passed, to the byte. */
int args(int argc, char **argv) {
  int i;
  puti(argc - 1); putc(10);
  for (i = 1; i < argc; i++) { putc(60); print(argv[i]); putc(62); putc(10); }
  return 0;
}
