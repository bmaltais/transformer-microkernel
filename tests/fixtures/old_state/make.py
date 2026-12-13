"""Makes the fixture of tests/test_tc_tools.py::test_a_state_dir_of_the_old_kernel_upgrades. Run it from a checkout of the build
before #23 (13284 instructions, 1 KiB files, one-function Tiny C), with that checkout's own interpreter and a scratch directory:

    cd <old checkout> && .venv/bin/python <this file> <scratch state dir>

then copy user-fs.tmk, user-code.tmk and code/ext_tools.json from the scratch dir to this folder. The big files of code/ (the old
weights) are not kept: the test puts a placeholder where the upgrade looks for them."""
import sys

from tmk.runtime import Runtime

SQUARES = "int squares() {\n  int i = 1;\n  while (i <= 6) { puti(i * i); putc(' '); i = i + 1; }\n  putc('\\n');\n  return 0;\n}\n"
CUBES = "int cubes() {\n  int i = 1;\n  while (i <= 4) { puti(i * i * i); putc(',');  i = i + 1; }\n  puts(\"end\");\n  return 0;\n}\n"

r = Runtime(sys.argv[1])
for d in ("/home", "/src", "/home/docs"):
    r.run(f"mkdir {d}")
r.run("cd /home")
r.write_file("/home/data.txt", "old data\nsecond line\n")
r.write_file("/home/docs/note.txt", "kept across the upgrade\n")
r.write_file("/src/cubes.c", CUBES)
for name, src in (("squares", SQUARES), ("cubes", CUBES)):
    res = r.build(name, src)
    assert res["ok"], res
assert r.run("squares")["text"] == "1 4 9 16 25 36 \n" and r.run("cubes")["text"] == "1,8,27,64,end\n"
r.close()
