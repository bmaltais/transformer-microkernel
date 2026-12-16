"""packs/filekit: `cp` and `mv`, grown inside tmk for the Files app. They compile with `tc` in the real kernel, the pack is one that every world is given, and on the real
engine they copy and move what a file manager asks: a missing source, an existing target, and a move across folders. The sources are exactly as tmk's brain grew them;
what they do wrong is kept as xfail tests (reason on each), so the day the brain fixes one inside, the run shows it."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import packs
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.security import Vault

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "packs" / "filekit"
REAL = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def test_the_pack_is_one_that_every_world_is_given():
    pack = packs.pack_from_dir(str(KIT), Vault(env={}))
    assert pack.name == "filekit" and [t.name for t in pack.tools] == ["cp", "mv"] and [f.path for f in pack.files] == ["README.md"]
    assert packs.shipped(str(ROOT))["cp"] == "filekit" == packs.shipped(str(ROOT))["mv"]


@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    with Runtime(str(tmp_path_factory.mktemp("s"))) as runtime:
        pack = packs.pack_from_dir(str(KIT), Vault(env={}))
        for t in pack.tools:
            assert runtime.build(t.name, t.source, t.usage)["ok"], t.name
        yield runtime


def say(rt, line):
    r = rt.run(line)
    assert r["aborted"] is None, (line, r)
    return r["text"], r["exit"]


@REAL
def test_cp_copies_files_byte_for_byte(rt):
    text = "line one\ncaf\u00e9 \u4e2d\u6587\ttab\n" * 3
    mid = "".join(f"{n:06d} " + "x" * 71 + "\n" for n in range(300))      # 23700 bytes
    rt.put_files({"/a.txt": text.encode(), "/mid.txt": mid.encode(), "/empty.txt": b""})
    for src in ("a", "mid", "empty"):
        assert say(rt, f"cp /{src}.txt /{src}.copy") == ("", 0), src
    assert [rt.run(f"cat /{n}.copy")["text"] for n in ("a", "mid", "empty")] == [text, mid, ""]


@REAL
def test_cp_refuses_a_missing_source_and_an_existing_target_and_changes_nothing(rt):
    rt.put_files({"/s.txt": b"source\n", "/t.txt": b"target\n"})
    assert say(rt, "mkdir /dir")[1] == 0
    for line, said in (("cp /s.txt /t.txt", "cp: target exists"), ("cp /s.txt /s.txt", "cp: target exists"), ("cp /none /x.txt", "cp: no such file"),
                       ("cp /s.txt /nodir/x.txt", "cp: cannot write"), ("cp /s.txt", "usage: cp SRC DST")):
        assert say(rt, line) == (said + "\n", 1), line
    assert [rt.run(f"cat /{n}")["text"] for n in ("s.txt", "t.txt")] == ["source\n", "target\n"] and "x.txt" not in rt.run("ls /")["text"]
    assert say(rt, "cp /s.txt /dir/s.txt") == ("", 0) and rt.run("cat /dir/s.txt")["text"] == "source\n"      # (into a folder: the full path)


@REAL
@pytest.mark.xfail(reason="cp reads a byte at a time (getc): a file of about 50 KB or more goes over the turn's token budget, the line is rolled back and aborted max_tokens, "
                          "and the person sees exit 0, no text and no copy. It should copy up to the file limit (128 KB): read(fd, buf, 4096) per block", strict=False)
def test_cp_copies_a_big_file(rt):
    big = "".join(f"{n:06d} " + "x" * 71 + "\n" for n in range(1600))      # 126400 bytes: the file limit is 131072
    rt.put_files({"/big.txt": big.encode()})
    r = rt.run("cp /big.txt /big.copy")
    assert (r["aborted"], r["exit"]) == (None, 0) and rt.run("cat /big.copy")["text"] == big


@REAL
@pytest.mark.xfail(reason="cp that fails on a full disk (write returns short) closes both files and leaves the half copy behind, so a later cp says `target exists` for a file that is not "
                          "the source. It should unlink the target it made", strict=False)
def test_cp_leaves_no_half_copy_when_the_disk_is_full(rt):
    rt.put_files({"/f.txt": b"x" * 30_000})
    vfs = rt.shell.sh.vfs
    before, vfs.max_bytes = vfs.max_bytes, vfs.total + 15_000      # room for half a copy
    try:
        assert say(rt, "cp /f.txt /full")[1] == 1
    finally:
        rt.shell.sh.vfs.max_bytes = before
    assert "full" not in rt.run("ls /")["text"]


@REAL
@pytest.mark.xfail(reason="cp names the wrong cause for a folder (`no such file` for a folder as source, `cannot write` for a folder as target) and `target exists` for the file onto itself; "
                          "opendir tells a folder from a missing name", strict=False)
def test_cp_says_what_is_wrong_for_a_folder_and_the_same_file(rt):
    rt.put_files({"/same.txt": b"s\n"})
    say(rt, "mkdir /fold")
    assert say(rt, "cp /fold /y.txt")[0] == "cp: source is a folder\n"
    assert say(rt, "cp /same.txt /fold")[0] == "cp: target is a folder\n"
    assert say(rt, "cp /same.txt /same.txt")[0] == "cp: same file\n"


@REAL
def test_mv_moves_across_folders_and_refuses_to_overwrite(rt):
    rt.put_files({"/m1.txt": b"one\n", "/m2.txt": b"two\n"})
    for line in ("mkdir /top", "mkdir /top/sub"):
        assert say(rt, line)[1] == 0
    assert say(rt, "mv /m1.txt /top/sub/m1.txt") == ("", 0) and rt.run("cat /top/sub/m1.txt")["text"] == "one\n" and "m1.txt" not in rt.run("ls /")["text"]
    assert say(rt, "mv /top/sub/m1.txt /m3.txt") == ("", 0) and rt.run("cat /m3.txt")["text"] == "one\n"
    assert say(rt, "mv /top /top2") == ("", 0) and "top2/" in rt.run("ls /")["text"] and "sub/" in rt.run("ls /top2")["text"]
    for line, said in (("mv /m2.txt /m3.txt", "mv: target exists"), ("mv /m2.txt", "usage: mv OLD NEW")):
        assert say(rt, line) == (said + "\n", 1), line
    assert say(rt, "mv /none /x") == ("mv: cannot rename\n", 1) and say(rt, "mv /m2.txt /nodir/x")[1] == 1
    assert say(rt, "mv /m2.txt /top2")[1] == 1 and rt.run("cat /m2.txt")["text"] == "two\n" and rt.run("cat /m3.txt")["text"] == "one\n"


@REAL
@pytest.mark.xfail(reason="mv gives one message, `cannot rename`, for a missing source, a missing target folder, a folder as target and the same path twice; "
                          "a person (and the Files app) cannot tell which. It should say which, and `same file` for the same path", strict=False)
def test_mv_says_what_is_wrong(rt):
    rt.put_files({"/q1.txt": b"1\n"})
    say(rt, "mkdir /qd")
    assert say(rt, "mv /nonesuch /x")[0] == "mv: no such file\n"
    assert say(rt, "mv /q1.txt /nodir/x")[0] == "mv: no such folder\n"
    assert say(rt, "mv /q1.txt /qd")[0] == "mv: target is a folder\n"
    assert say(rt, "mv /q1.txt /q1.txt")[0] == "mv: same file\n"
