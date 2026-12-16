char name[64];
char path[96];
int brainset(int argc, char **argv) {
  char *dir = "/etc/brains/";
  int h, fd, c, i, j, t, last;
  h = opendir("/etc/brains");
  if (h < 0) { puts("brainset: cannot read /etc/brains"); return 1; }
  while ((t = readdir(h, name, 64)) > 0) {
    if (t != 1 || strcmp(name, "off") == 0) continue;
    i = 0;
    while (dir[i]) { path[i] = dir[i]; i++; }
    j = 0;
    while (name[j] && i < 95) { path[i] = name[j]; i++; j++; }
    path[i] = 0;
    fd = open(path);
    if (fd < 0) continue;
    print("@@");
    puts(name);
    last = '\n';
    while ((c = getc(fd)) != -1) { putc(c); last = c; }
    if (last != '\n') putc('\n');
    close(fd);
  }
  close(h);
  return 0;
}
