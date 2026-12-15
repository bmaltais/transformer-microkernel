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
from tmk.gate import Gate, Watch
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.security import PROVENANCE, Labels, Trust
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


def test_rm_r_cannot_take_the_root_but_takes_a_folder_the_working_folder_is_in(tmp_path):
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
        sh.vfs.on_remove = watch
        assert run(sh, "rm -r /home/d") == ("rm: /home/d: denied by policy\n", 1) and files(sh) == before
        assert "/home/d/a/b/h" in seen
        sh.vfs.on_remove = None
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


# ---- a removal writes no content, so a tainted line labels nothing for it

def tainted_cockpit(tmp_path, monkeypatch, files=60, limit=25):
    """A cockpit whose line `cat /w.txt; ...` is web-shaped, a folder /d of `files` files in 5 folders, and a spy on every write of the label document."""
    monkeypatch.setattr("tmk.security.MAX_LABELS", limit)
    ck = web_cockpit(tmp_path)
    vfs = ck.runtime.shell.sh.vfs
    with vfs.unscoped():
        vfs.write_file("/w.txt", b"a page")
        for i in range(files):
            vfs.write_file(f"/d/s{i % 5}/f{i}", b"x")
    ck.gate.labels.mark("/w.txt", Trust.WEB)
    puts, put = [], ck.gate.labels._store.put
    ck.gate.labels._store.put = lambda path, data, *a, **k: (puts.append(path) if path == PROVENANCE else None, put(path, data, *a, **k))[1]
    return ck, puts


def test_a_big_rm_r_on_a_web_line_marks_no_path_and_does_not_close_the_labels(tmp_path, monkeypatch):
    ck, puts = tainted_cockpit(tmp_path, monkeypatch)
    try:
        assert ck.submit("cat /w.txt; rm -r /d")["ok"] and ck.submit("ls /d")["exit"] == 1                   # 60 files, more than the 25 labels the document holds
        assert not puts and ck.gate.labels._labels == {"/w.txt": Trust.WEB} and ck.gate.labels.of("/") == Trust.LOCAL     # no write of the document at all, and "/" is not web
        assert ck.submit("echo ok > /e.txt")["ok"] and ck.gate.labels.of("/e.txt") == Trust.LOCAL
    finally:
        ck.close()


def test_a_refused_rm_r_on_a_web_line_leaves_no_new_label(tmp_path, monkeypatch):
    ck, puts = tainted_cockpit(tmp_path, monkeypatch)
    try:
        ck.runtime.shell.sh.vfs.write = ("/d/s1", "/d/s2", "/d/s3", "/d/s4", "/d/s0/f0")                           # /d itself is outside the write scope
        before = ck.runtime.shell.sh.vfs.snapshot().entries
        r = ck.submit("cat /w.txt; rm -r /d")
        assert r["exit"] == 1 and ck.runtime.shell.sh.vfs.snapshot().entries == before
        assert not puts and ck.gate.labels._labels == {"/w.txt": Trust.WEB}
    finally:
        ck.close()


def test_a_web_labelled_file_in_the_tree_loses_its_label_on_a_web_line_too(tmp_path, monkeypatch):
    ck, puts = tainted_cockpit(tmp_path, monkeypatch, files=10)
    try:
        ck.gate.labels.mark("/d/s3/f3", Trust.WEB)
        puts.clear()
        assert ck.submit("cat /w.txt; rm -r /d")["ok"] and ck.submit("ls /d")["exit"] == 1
        assert ck.gate.labels._labels == {"/w.txt": Trust.WEB} and len(puts) == 1                           # only the sweep wrote the document: one write, the label of the removed file gone
    finally:
        ck.close()


def test_plain_rm_on_a_web_line_marks_nothing_and_a_path_it_also_writes_still_is(tmp_path, monkeypatch):
    ck, puts = tainted_cockpit(tmp_path, monkeypatch, files=3)
    try:
        assert ck.submit("cat /w.txt; rm /d/s0/f0")["ok"] and not puts and ck.gate.labels._labels == {"/w.txt": Trust.WEB}
        assert ck.submit("cat /w.txt; rm /d/s1/f1; echo page > /d/s1/f1")["ok"] and ck.gate.labels.of("/d/s1/f1") == Trust.WEB      # the line writes it too: that is a write
    finally:
        ck.close()


def test_the_watch_checks_a_removal_but_labels_nothing_for_it_not_even_when_the_line_turns_web_later(tmp_path):
    labels = Labels(DirStore(tmp_path / "docs"))
    watch = Watch(labels, False)
    watch.remove("/a/b")
    watch.write("/a/c")
    watch.taint()                                                               # what the line touched is web now, what it removed is not
    assert labels._labels == {"/a/c": Trust.WEB} and watch.removed == ["/a/b"] and watch.touched == ["/a/c"]
    with pytest.raises(ValueError):
        watch.remove("no/../..\x00")                                           # a path that cannot be labelled is refused as a write is
