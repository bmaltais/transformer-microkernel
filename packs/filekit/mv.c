/* mv OLD NEW: rename or move; refuses to overwrite an existing file */
int mv(int argc, char **argv) {
  int o;
  if (argc < 3) { puts("usage: mv OLD NEW"); return 1; }
  o = open(argv[2]);
  if (o >= 0) { close(o); puts("mv: target exists"); return 1; }
  if (rename(argv[1], argv[2]) != 0) { puts("mv: cannot rename"); return 1; }
  return 0;
}
