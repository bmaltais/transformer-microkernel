"""`rm -r` the OS way: the kernel reads the flag and tells the host's UNLINK (b = 1), the host removes the folder and all it holds, all or none, with the
scope, the watch (labels) and the policy's static port applied to every path. The real engine; the VFS itself is in tests/test_vfs.py."""
import dataclasses
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakeRouter

from tmk import cockpit as C
from tmk import dma
from tmk import policy as P
from tmk import userfs as U
from tmk.actions import Action
from tmk.gate import Gate
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.security import Trust
from tmk.shell import LiveShell, strip_echo
from tmk.store import DirStore

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"), pytest.mark.xdist_group("runtime")]

TREE = "mkdir /home/d /home/d/a /home/d/a/b /home/d/e; echo f > /home/d/f; echo g > /home/d/a/g; echo h > /home/d/a/b/h"
FILES = {"/home/d/f", "/home/d/a/g", "/home/d/a/b/h"}


def run(sh, line):
    """(what it printed, its exit status)"""
    out = strip_echo(sh.run(line)["stdout"]).replace("\x15", "")
    return out, dma.status(sh)


def files(sh):
    return set(sh.vfs.snapshot().entries)


def shell(tmp_path, **scopes):
    st = U.StateDir(str(tmp_path / "s"))
    if scopes:
        P.mount(st, dataclasses.replace(P.DEV, name="mine", **scopes), bytes(32))
    return LiveShell(state_dir=st)


def test_rm_r_removes_a_nested_folder_and_rm_alone_still_refuses_it(tmp_path):
    with LiveShell(state_dir=U.StateDir(str(tmp_path / "s"))) as sh:
        assert run(sh, TREE)[1] == 0 and FILES <= files(sh)
        assert run(sh, "rm /home/d") == ("rm: /home/d: directory not empty\n", 1) and run(sh, "rm /home/d/a/b") == ("rm: /home/d/a/b: directory not empty\n", 1)
        assert FILES <= files(sh)
        assert run(sh, "rm -r /home/d") == ("", 0) and not {p for p in files(sh) if p.startswith("/home/d")}
        assert run(sh, "rm -r /home/d") == ("rm: /home/d: no such file\n", 1)                           # gone: the second one fails
        assert run(sh, "mkdir /home/x /home/y; touch /home/x/p /home/y/q; cd /home; rm -r x y keep || echo failed") == ("rm: keep: no such file\nfailed\n", 0)
        assert files(sh) >= {"/home"} and not {p for p in files(sh) if p.startswith(("/home/x", "/home/y"))}   # the others went in the same call
        assert run(sh, "rm -r") == ("", 0) and run(sh, "rm -r /nope && echo no") == ("rm: /nope: no such file\n", 1)      # no operand is nothing; a missing one is a failure
        assert run(sh, "mkdir /home/z; touch /home/z/f; rm -rf /home/z") == ("rm: -rf: no such file\nrm: /home/z: directory not empty\n", 1)      # only a first `-r` is the flag
        assert run(sh, "rm /home/z /home/z/f -r")[1] == 1 and "/home/z" in files(sh)                        # a later one is a name too


def test_rm_r_cannot_take_the_root_or_a_folder_the_working_folder_is_in_and_leaves_the_rest(tmp_path):
    with LiveShell(state_dir=U.StateDir(str(tmp_path / "s"))) as sh:
        run(sh, TREE)
        before = files(sh)
        assert run(sh, "rm -r /") == ("rm: /: no such file\n", 1) and files(sh) == before
        assert run(sh, "cd /home/d/a; rm -r /home/d")[1] == 0 and not {p for p in files(sh) if p.startswith("/home/d")}


def test_rm_r_in_a_session_with_no_state_folder_takes_the_ramfs_tree_too():
    with LiveShell() as sh:
        assert run(sh, "mkdir /d /d/a /e; echo x > /d/a/f; echo y > /e/g; echo z > /d/h")[1] == 0
        assert run(sh, "rm /d")[1] == 1 and run(sh, "rm -r /d") == ("", 0)
        assert run(sh, "ls /d")[1] == 1 and run(sh, "cat /e/g")[0] == "y\n"                                   # the neighbour is untouched
        assert run(sh, "mkdir /d /d/a; echo q > /d/a/f; cat /d/a/f")[0] == "q\n"                              # the freed inodes are free


def test_a_path_the_write_scope_refuses_deletes_nothing(tmp_path):
    with shell(tmp_path, write=("/home/d/a",)) as sh:                                                       # the folder is not in the scope, though part of it is
        with sh.vfs.unscoped():
            run(sh, TREE)
        before = files(sh)
        out, status = run(sh, "rm -r /home/d")
        assert out == "rm: /home/d: denied by policy\n" and status == 1 and files(sh) == before
        assert run(sh, "rm -r /home")[1] == 1 and run(sh, "rm -r /")[1] == 1 and files(sh) == before
        assert run(sh, "rm -r /home/d/a") == ("", 0) and files(sh) == before - {"/home/d/a", "/home/d/a/g", "/home/d/a/b", "/home/d/a/b/h"}   # inside the scope, all of it goes


def test_a_refusal_of_the_watch_in_the_middle_of_the_tree_deletes_nothing(tmp_path):
    with LiveShell(state_dir=U.StateDir(str(tmp_path / "s"))) as sh:
        run(sh, TREE)
        before, seen = files(sh), []

        def watch(path):
            seen.append(path)
            if path == "/home/d/a/b/h":
                raise RuntimeError("a label that cannot be stored")
        sh.vfs.on_write = watch
        assert run(sh, "rm -r /home/d") == ("rm: /home/d: denied by policy\n", 1) and files(sh) == before
        assert "/home/d/a/b/h" in seen
        sh.vfs.on_write = None
        assert run(sh, "rm -r /home/d") == ("", 0)


def web_cockpit(tmp_path, policy=P.DEV):
    store = DirStore(tmp_path / "docs")
    return C.Cockpit(Runtime(str(tmp_path / "state")), FakeRouter([FakeBrain("b", [])]), store, None, None, None, gate=Gate.for_store(store, policy=policy, env={}))


def test_a_web_labelled_file_in_the_tree_loses_its_label_with_the_folder(tmp_path):
    ck = web_cockpit(tmp_path)
    try:
        assert ck.submit("mkdir /d /d/sub")["ok"] and ck.submit("echo page > /d/sub/p.txt")["ok"] and ck.submit("echo mine > /d/m.txt")["ok"]
        ck.gate.labels.mark("/d/sub/p.txt", Trust.WEB)                                                       # as a page saved with curl -o would be
        assert ck.gate.labels.of("/d/sub/p.txt") == Trust.WEB and ck.gate.labels.lowest("/d") == Trust.WEB
        assert ck.submit("rm -r /d")["ok"] and ck.submit("ls /d")["exit"] == 1
        assert ck.gate.labels.of("/d/sub/p.txt") == Trust.LOCAL and ck.gate.labels.lowest("/d") == Trust.LOCAL and not ck.gate.labels._labels       # the entry went with the file
    finally:
        ck.close()


def test_a_label_stays_while_its_file_does(tmp_path):
    ck = web_cockpit(tmp_path)
    try:
        assert ck.submit("mkdir /home/d")["ok"] and ck.submit("echo page > /home/d/p.txt")["ok"]
        ck.gate.labels.mark("/home/d/p.txt", Trust.WEB)
        assert ck.submit("rm /home/d")["exit"] == 1 and ck.gate.labels.of("/home/d/p.txt") == Trust.WEB        # a failed plain rm: the file is there, so is its label
        assert ck.submit("rm -r /home/d")["exit"] == 0 and ck.gate.labels.of("/home/d/p.txt") == Trust.LOCAL
    finally:
        ck.close()


def test_the_gate_refuses_a_brains_recursive_rm_outside_the_write_scope_before_the_kernel_runs_it():
    """The static port: `rm -r X` is a write of X, and a scope that does not hold X does not hold what is under it (a typed line is bound by the VFS instead)."""
    pol = P.replace(P.DEV, name="home-only", write=("/home",))
    gate = Gate(pol)
    for line in ("rm -r /", "rm -r /etc", "rm -r /home/d /etc", "rm -r /home/../etc", "cd /home; rm -r .."):
        assert P.line_effects(line).writes and gate.judge(Action("run", {"cmd": line}), Trust.MODEL).kind == "deny", line
        with pytest.raises(P.Denied, match="outside /home"):
            P.check_line(P.effective(pol), line)
    ok = gate.judge(Action("run", {"cmd": "rm -r /home/d"}), Trust.MODEL)
    assert ok.kind == "ok" and ok.fx.writes == ("/home/d",)
    assert gate.judge(Action("run", {"cmd": "rm -r /home/d"}), Trust.KEYBOARD).kind == "ok" and gate.judge(Action("run", {"cmd": "rm -r /etc"}), Trust.KEYBOARD).kind == "ok"
