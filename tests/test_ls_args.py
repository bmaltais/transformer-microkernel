"""`ls` lists every argument in turn (kernel/builtins/ls.c): it used to read argv[1] only and drop the rest without a word (found in the 3e2 trial: `ls /apps/todo /apps/habits`)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_json_builtin import pytestmark, run  # noqa: F401 - the skip when the kernel is not built

SETUP = ["mkdir /d1", "touch /d1/a", "mkdir /d1/sub", "mkdir /d2", "touch /d2/b"]


def ls(*args):
    return run([*SETUP, "ls " + " ".join(args)])[-1]


def test_one_argument_prints_no_header_as_before():
    assert ls("/d1") == ("a\nsub/\n", 0) and ls("/d1/a") == ("/d1/a\n", 0) and ls() == ("d1/\nd2/\n", 0)


def test_several_folders_each_get_a_name_header_and_a_blank_line_between():
    assert ls("/d1", "/d2") == ("/d1:\na\nsub/\n\n/d2:\nb\n", 0)


def test_the_files_come_first_then_each_folder_under_its_name_as_gnu_does_and_a_missing_one_fails_the_line():
    assert ls("/d2", "/d1/a") == ("/d1/a\n\n/d2:\nb\n", 0)      # (the file is not printed under the folder)
    assert ls("/d1/a", "/d2/b") == ("/d1/a\n/d2/b\n", 0)      # only files: no header, no blank line
    out, status = ls("/d2", "/d1/a", "/nope", "/d1")
    assert out.startswith("/d1/a\n") and "no such file or directory" in out and out.endswith("\n\n/d2:\nb\n\n/d1:\na\nsub/\n") and status == 1      # (what is missing is told with the files)
