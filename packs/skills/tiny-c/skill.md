---
name: tiny-c
when: make or modify a command, tool, script, program, utility or filter in Tiny C for the shell: count, sort, convert, search files or text lines (not for removing or renaming one)
---
A new command is built from Tiny C by tc -> tas -> POST and stays after restarts. The tool is the function named like it (else main); it may take (int argc, char **argv) and its return value is the exit status. Any number of functions, in any order, recursion allowed.
Types: int, char, char *, int *, char **; arrays `int a[100]`, `char b[256]` (a decimal size; all arrays are static, zero at the start, 128 KiB in all) with an optional `= {1, 2}`; "strings" are char *.
Statements: blocks with declarations, if/else, while, for, break, continue, return. Expressions: + - * / % == != < <= > >= && || ! ?: = += -= *= /= %= ++ -- unary -, a[i], *p, &a[i], p + n, calls.
Runtime: putc(c), puti(n), puts("text") (adds a newline), print("text") (does not; both take a literal, or puts(s) for a char *); getchar() reads standard input and getc(fd) a file, both give -1 at the end; open(path) gives a file number, -1 if there is no such file; read(fd, buf, n) fills a tool array and gives the count; close(fd); strlen(s), strcmp(a, b), atoi(s).
Files: fopen(path, mode) opens for writing (mode 1 empties or creates, 2 appends; -1 when refused) and write(fd, buf, n) writes n bytes of a tool array (copy a string or an argument into an array first) and gives the count (below n when the disk or the quota is full, -1 for a byte below 32 but tab and newline); unlink(path), mkdir(path), rename(old, new) give 0 or -1; opendir(path) gives a handle (or -1) and readdir(h, buf, n) puts the next name in buf and gives 1 for a file, 2 for a folder, 0 at the end; close(h) ends either. A tool that calls fopen, unlink, mkdir or rename may change any file, so a line that runs it is judged like a `>` to anywhere: what the policy or an approval holds back for `>` is held for it, it is never kept as a reflex, and `:evolve` never changes it. Write a new file and rename it over the old one, not over the old one in place.
No bit operators or shifts, struct, switch, do, goto, sizeof, casts, floats, printf, malloc, #include or #define.
Before a tool is accepted it runs once with no arguments and no input, and it must end then: check argc, stop at the end of the input. A wrong store cannot reach the kernel. Source: ASCII, at most 131071 bytes, of which about 24000 to 34000 of code (comments are free).
A build with the name of a grown command replaces it: do that only when the user asks to change that command, otherwise pick a new name. A command of the kernel itself can never be built again, removed or renamed.
Any .tas file, from any tool (tc, an optimizer or generator you built, assembly you wrote), installs with {"kind": "build", "name": N, "from": "/b.tas", "usage": U} instead of "source": it is assembled and checked like Tiny C (no raw stores), the name rules and :undo are the same, and `run tas` stays the person's typed line.
The source of a grown command you must change is in the request when it names it; else read it first, with "more": `cat /sys/cmd/NAME`. Change that one, do not write it from memory.
Example, build name "lines":
int lines(int argc, char **argv) {
  int fd, c, n = 0;
  if (argc < 2) { puts("usage: lines FILE"); return 1; }
  fd = open(argv[1]);
  if (fd < 0) { puts("lines: no such file"); return 1; }
  while ((c = getc(fd)) != -1) { if (c == '\n') n++; }
  close(fd);
  puti(n);
  puts(" lines");
  return 0;
}
A tool that makes a file (name "note"):
char buf[100];
int note(int argc, char **argv) {
  int fd, n = 0;
  if (argc < 3) { puts("usage: note FILE TEXT"); return 1; }
  while (argv[2][n] && n < 99) { buf[n] = argv[2][n]; n++; }
  fd = fopen(argv[1], 2);
  if (fd < 0 || write(fd, buf, n) != n) { puts("note: cannot write"); return 1; }
  close(fd);
  return 0;
}
