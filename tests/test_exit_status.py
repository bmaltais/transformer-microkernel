"""The kernel shell keeps the exit status of a line, `&&` and `||` chain on it, and a turn of the cockpit says it in `done` (one engine, a few seconds)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakeRouter

from tmk import cockpit as C
from tmk import dma
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.shell import LiveShell, strip_echo
from tmk.store import DirStore

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"), pytest.mark.xdist_group("runtime")]

# (line, the lines it prints without the `$ ` echo, its exit status)
LINES = [
    ("echo hi", ["hi"], 0),
    ("rm /missing", ["rm: /missing: no such file"], 1),
    ("nosuchcmd", ["nosuchcmd: command not found"], 127),
    ("ls |", ["sh: empty pipe stage"], 2),
    ("cat /nope | cat", ["cat: /nope: no such file"], 0),         # the last stage's, as in a POSIX shell
    ("rm /missing; echo z", ["rm: /missing: no such file", "z"], 0),
    ("echo a && rm /missing || echo b", ["a", "rm: /missing: no such file", "b"], 0),
    ("rm /missing && echo no", ["rm: /missing: no such file"], 1),
    ("echo a || echo b && echo c", ["a", "c"], 0),                 # a skipped part keeps the status
    ("rm /missing || rm /gone", ["rm: /missing: no such file", "rm: /gone: no such file"], 1),
    ("echo a&&echo b", ["a", "b"], 0),
    ('echo "a && b || c"', ["a && b || c"], 0),                    # in a quoted word they are text
    ("echo a # && rm /missing", ["a"], 0),                         # and after a comment
    ("cat < /nope && echo no", ["sh: /nope: no such file"], 1),
]


def test_the_kernel_shell_chains_on_the_status_and_keeps_the_status_of_the_line():
    with LiveShell() as sh:
        for line, printed, status in LINES:
            out = strip_echo(sh.run(line)["stdout"]).replace("\x15", "")
            assert out.splitlines() == printed and dma.status(sh) == status, (line, out, dma.status(sh))


def test_a_turn_says_the_exit_status_of_its_line_in_done(tmp_path):
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([FakeBrain("b", [])]), DirStore(tmp_path / "docs"))
    try:
        assert ck.submit("echo hi")["exit"] == 0 and ck.submit("rm /missing")["exit"] == 1 and ck.submit("echo a && rm /missing || echo b")["exit"] == 0
        assert ck.submit("echo ok")["exit"] == 0      # the turn before it does not leak
    finally:
        ck.close()
