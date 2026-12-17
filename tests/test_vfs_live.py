"""Issue #42 slice C: a live session with a state dir keeps its files in the host VFS (tmk/vfs.py), for real: the real engine, the typed
console, the Runtime. Hundreds of files, files over 128 KiB and long names survive a restart; a turn the engine takes back takes the files
back; a killed engine is recovered from the disk and the pending lines; the policy's scopes bind every turn; a hot swap hands the same files
to the new engine. The VFS itself is tests/test_vfs.py, the kernel's side of the calls tests/test_vfs_kernel.py."""
import dataclasses
import glob
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import blobs as B
from tmk import layers as L
from tmk import policy as P
from tmk import userfs as U
from tmk import vfs as V
from tmk.kernel import BUILD, KERNEL_BIN, KERNEL_TXT, ROOT
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.shadow import Shadow
from tmk.shell import LiveShell, strip_echo

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

LONG = "echo " + "x" * 60 + ">/f;cat" + " /f" * 8 + ">/g;cat /g /g>/f;" + ("cat" + " /f" * 11 + ";") * 9   # writes /f and /g, then runs for millions of tokens
ABI = L.compute_base_abi_hash(KERNEL_TXT)
N16, N100, N255 = "a" * 16, "b" * 100, "c" * 255
BIG = b"".join(b"line %06d of a file over 128 KiB\n" % i for i in range(9000))   # 306 KB: five chunks
assert len(BIG) > 128 * 1024


def out(sh, line):
    return strip_echo(sh.run(line)["stdout"])


def seed(path, files=(), folders=("/home",)):
    """A state dir (a StateDir) that already holds `files` ({path: bytes}) and `folders`."""
    st = U.StateDir(str(path))
    fs = U.UserFS()
    for d in folders:
        fs.set_dir(d)
    for p, data in dict(files).items():
        fs.set_file(p, data)
    U.save_userfs(st, fs, ABI)
    return st


def saved(st):
    """{path: bytes} of everything user-fs.tmk holds."""
    return {p: (d.bytes() if isinstance(d, U.BigFile) else d) for p, d in U.load_userfs(st)[0].files().items()}


def live(sh):
    """{path: bytes} of the files the session holds now."""
    return {p: (d.bytes() if isinstance(d, U.BigFile) else d) for p, d in sh.vfs.snapshot(sh.cwd_node()).files().items()}


def crash(rt):
    """What a kill -9 leaves: the engine gone, the lock dropped, nothing synced."""
    rt.shell.sh.kill()
    rt._release()


@pytest.fixture
def count_reads(monkeypatch):
    """The number of chunks read from any blob store."""
    seen = []
    real = B.BlobStore.get
    monkeypatch.setattr(B.BlobStore, "get", lambda self, h: (seen.append(h), real(self, h))[1])
    return seen


# ------------------------------------------------------------------ hundreds of files, big files, long names
@pytest.fixture(scope="module")
def fat(tmp_path_factory):
    """A state dir after one session: 300 files (names of 16, 100 and 255 bytes among them, some in folders), one of 306 KB, updates and deletes.
    -> (state dir path, {path: bytes} the session left)."""
    path = tmp_path_factory.mktemp("fat") / "s"
    names = [f"/home/f{i:03d}" for i in range(295)] + [f"/home/d1/{N16}", f"/home/d1/{N100}", f"/home/{N255}", "/home/big.txt", "/home/d2/deep"]
    want = {p: b"content of %s\n" % p[-12:].encode() for p in names if p != "/home/big.txt"}
    want["/home/big.txt"] = BIG
    with LiveShell(state_dir=str(path)) as sh:
        out(sh, "mkdir /home/d1")
        out(sh, "mkdir /home/d2")
        lines, cur = [], ""
        for p, data in want.items():
            if p == "/home/big.txt":
                continue
            cmd = f"echo {data.decode().strip()} > {p}"
            if cur and len(cur) + len(cmd) > 440:
                lines.append(cur)
                cur = ""
            cur += ("; " if cur else "") + cmd
        lines.append(cur)
        for ln in lines:
            assert out(sh, ln) == "", ln
        with sh.vfs.unscoped():
            sh.vfs.write_file("/home/big.txt", BIG)                      # 306 KB written by the host: a typed byte costs 1000 tokens
        assert out(sh, "echo tail >> /home/big.txt") == ""               # an append to a file that is chunks in the store
        want["/home/big.txt"] += b"tail\n"
        assert out(sh, "echo changed > /home/f001") == "" and out(sh, "echo more >> /home/f002") == ""
        want["/home/f001"], want["/home/f002"] = b"changed\n", want["/home/f002"] + b"more\n"
        assert out(sh, "rm /home/f003 /home/f004") == ""
        del want["/home/f003"], want["/home/f004"]
        assert live(sh) == {**want, **{p: d for p, d in live(sh).items() if p not in want}}
    return str(path), want


def own(files):
    """The files a test made: the ones under /home (the boot files of the weights are not its business)."""
    return {p: d for p, d in files.items() if p.startswith("/home/")}


def test_hundreds_of_files_big_ones_and_long_names_survive_a_restart(fat, tmp_path, count_reads):
    path, want = fat
    assert len(want) >= 298 and any(len(p.rsplit("/", 1)[1]) == 255 for p in want)
    assert own(saved(U.StateDir(path))) == want
    count_reads.clear()
    state = tmp_path / "s"
    shutil.copytree(path, state)
    t0 = time.time()
    plain = LiveShell()
    plain_boot = time.time() - t0
    plain.close()
    t0 = time.time()
    sh = LiveShell(state_dir=str(state))
    opened = time.time() - t0
    try:
        print(f"\nopen of a state dir with {len(want)} files and a 306 KB one: {opened:.3f} s (a boot with no state dir: {plain_boot:.3f} s, "
              f"the files take {sh.mounted['seconds']:.3f} s of it)")
        assert count_reads == [] and sh.mounted["errors"] == [] and sh.mounted["missing"] == [] and sh.mounted["via"] == "vfs"
        assert sh.mounted["seconds"] < 5          # loose on purpose: a busy machine must not fail this
        listing = out(sh, "ls /home").split("\n")
        assert len([n for n in listing if n]) == len([p for p in want if p.count("/") == 2]) + 2     # the files of /home and its two folders
        assert N255 in listing and "d1/" in listing and "d2/" in listing
        assert out(sh, f"cat /home/{N255}") == want[f"/home/{N255}"].decode()
        assert out(sh, f"cat /home/d1/{N100}") == want[f"/home/d1/{N100}"].decode()
        assert out(sh, "head -n 2 /home/big.txt") == "line 000000 of a file over 128 KiB\nline 000001 of a file over 128 KiB\n"
        assert f"size={len(want['/home/big.txt'])}" in out(sh, "stat /home/big.txt")
        assert out(sh, "cat /home/f003") == "cat: /home/f003: no such file\n" and out(sh, "cat /home/f001") == "changed\n"
        assert own(live(sh)) == want                # now the chunks are read
        assert len(count_reads) > 0
        # create, update, delete, then a restart: all intact
        assert out(sh, f"echo second > /home/d1/{N100}") == "" and out(sh, "echo end >> /home/big.txt") == ""
        assert out(sh, f"rm /home/{N255}") == "" and out(sh, "mkdir /home/d3") == "" and out(sh, "touch /home/d3/new") == ""
        assert out(sh, f"echo {N16} > /home/new16") == ""
        want = {**want, f"/home/d1/{N100}": b"second\n", "/home/big.txt": want["/home/big.txt"] + b"end\n", "/home/d3/new": b"", "/home/new16": b"%s\n" % N16.encode()}
        del want[f"/home/{N255}"]
        assert own(live(sh)) == want
    finally:
        sh.close()
    assert own(saved(U.StateDir(str(state)))) == want
    assert sorted(f for f in os.listdir(state) if f.startswith("user-fs.tmk.")) == []
    with LiveShell(state_dir=str(state)) as again:
        assert out(again, f"cat /home/d1/{N100}") == "second\n" and out(again, "ls /home/d3") == "new\n" and own(live(again)) == want


def test_the_shell_works_on_host_files(tmp_path):
    st = seed(tmp_path / "s", {"/home/note": b"one\ntwo\nthree\n", f"/home/{N100}": b"long\n"})
    with LiveShell(state_dir=st) as sh:
        assert out(sh, "cat /home/note") == "one\ntwo\nthree\n" and out(sh, f"cat /home/{N100}") == "long\n"
        assert out(sh, "cd /home; echo fresh > a; echo more >> a; cat a") == "fresh\nmore\n"
        assert out(sh, "cat < a") == "fresh\nmore\n" and out(sh, "cat < note | wc") == "3 3 14\n"
        assert out(sh, "touch t; mkdir sub; echo in > sub/f; ls sub") == "f\n"
        assert sorted(out(sh, "ls /home").split()) == sorted([N100, "a", "note", "sub/", "t"])
        assert out(sh, "grep t note") == "two\nthree\n" and out(sh, "head -n 1 note") == "one\n"
        assert sorted(out(sh, "rm a; ls /home").split()) == sorted([N100, "note", "sub/", "t"])
        assert "rm: sub" in out(sh, "rm sub") and "sub/" in out(sh, "ls /home").split()
        assert out(sh, "rm sub/f; rm sub") == "" and "sub" not in out(sh, "ls /home")
        assert out(sh, "echo x > /home/" + "d" * 256) == "sh: /home/" + "d" * 256 + ": cannot write\n"       # 255 bytes is the longest name
        assert out(sh, "echo x > /home/" + "d" * 255) == ""
        assert out(sh, "echo hi > /nodir/f") == "sh: /nodir/f: cannot write\n" and out(sh, "echo hi > /home") == "sh: /home: cannot write\n"
        assert out(sh, "mkdir /home") == "mkdir: /home: cannot create\n"
        # cp and mv are not kernel builtins: no tool of that name is grown here either, so they are absent
        assert "command not found" in out(sh, "cp note note2") and "command not found" in out(sh, "mv note note2")
        assert "cp" not in out(sh, "help").split("cmds:")[1].split("\n")[0].split()
        assert live(sh)["/home/note"] == b"one\ntwo\nthree\n"


def test_a_removed_working_folder_spoils_relative_paths_only_and_the_state_reopens_at_the_root(tmp_path):
    st = seed(tmp_path / "s")
    with LiveShell(state_dir=st) as sh:
        assert out(sh, "mkdir /w") == "" and out(sh, "cd /w") == "" and out(sh, "rm /w") == ""
        assert out(sh, "pwd") == "pwd: no such directory\n" and out(sh, "ls") == "ls: .: no such file or directory\n"
        assert out(sh, "ls /") != "ls: /: no such file or directory\n" and out(sh, "echo y > /g") == "" and out(sh, "cat /g") == "y\n"
        assert sh.cwd_path() == "/" and sh.sync()["changed"]
        assert out(sh, "cd /") == "" and out(sh, "pwd") == "/\n"
    with LiveShell(state_dir=st) as again:
        assert out(again, "pwd") == "/\n" and out(again, "cat /g") == "y\n"


def test_a_persisted_file_under_a_path_the_user_made_a_file_does_not_stop_the_state_from_opening(tmp_path):
    state = str(tmp_path / "s")
    with Runtime(state) as rt:
        assert rt.run("mkdir /d; echo hi > /d/f; mkdir /d/e; echo e > /d/e/f")["text"] == ""
        assert rt.run("persist /d/f")["text"].startswith("TMKW1 /d/f") and rt.run("persist /d/e/f")["text"].startswith("TMKW1 /d/e/f")
        assert rt.run("rm /d/f /d/e/f; rm /d/e; rm /d; echo mine > /d")["text"] == ""
    for text in ("mine\n", "mine\nmore\n"):                                    # the user's /d wins at every open, and write-back stays on
        with Runtime(state) as rt:
            assert rt.run("cat /d")["text"] == text and not rt.shell.sh._mount_had_errors
            assert rt.run("echo more >> /d")["text"] == ""
    assert saved(U.StateDir(state))["/d"] == b"mine\nmore\nmore\n"


def test_a_file_in_the_place_of_a_folder_of_the_boot_is_loaded_and_saving_stays_on(tmp_path):
    state = str(tmp_path / "s")
    with Runtime(state) as rt:
        assert rt.run("rm /tmp; echo mine > /tmp; rm /home; echo too > /home")["text"] == ""
    for k in (1, 2):
        with Runtime(state) as rt:
            assert rt.run("cat /tmp /home")["text"] == "mine\ntoo\n" and not rt.shell.sh._mount_had_errors
            assert rt.run(f"echo w > /work{k}")["text"] == ""
    assert {"/tmp", "/home", "/work1", "/work2"} <= set(saved(U.StateDir(state)))


def test_the_typed_console_saves_a_line_at_once_and_says_what_it_cannot_load(tmp_path):
    from types import SimpleNamespace

    from tmk.console import Console

    con = Console(SimpleNamespace(state_dir=str(tmp_path / "s"), evolve=False, session=None, threads=1), lambda m: None)
    try:
        con.run(f"echo kept > /tmp/{N255}")
        assert U.read_saved(con.state).files()[f"/tmp/{N255}"] == b"kept\n"
        con.run("cat /tmp/" + N255)
        assert not con.sync()["changed"]
    finally:
        con.close()


# ------------------------------------------------------------------ the engine takes a turn back: the files go too
def test_a_limit_a_cancel_and_a_restore_leave_the_files_the_engine_and_the_disk_in_one_state(tmp_path):
    st = U.StateDir(str(tmp_path / "s"))
    fs = U.UserFS()
    for d in ("/tmp", "/home"):
        fs.set_dir(d)
    fs.set_file("/home/keep", b"keep\n")
    fs.set_dir("/etc")
    fs.set_file("/etc/model", b"sonnet\n")
    U.save_userfs(st, fs, ABI)      # in the order a save writes them (a folder, then its files; the boot's /etc/model after the user's): a file in another order is rewritten once
    with LiveShell(state_dir=st) as sh:
        before, ls_before, ino = live(sh), out(sh, "ls /"), out(sh, "stat /home/keep")
        assert sh.sync()["changed"] is False

        def same():
            assert live(sh) == before and out(sh, "ls /") == ls_before and out(sh, "stat /home/keep") == ino
            assert sorted(n for n, _, _ in sh.vfs.listing("/")) == sorted(ls_before.replace("/", "").split())
        r = sh.run(LONG, max_tokens=2_000_000)                                # writes /f and /g, then runs out of tokens
        assert r["aborted"] == "max_tokens"
        same()

        def canceller():
            while not sh.cancel():
                time.sleep(0.01)
        th = threading.Thread(target=canceller, daemon=True)
        th.start()
        r = sh.run(LONG, timeout_ms=600_000)                                  # a limit arms the turn, so it can be cancelled
        th.join(30)
        assert r["aborted"] == "cancelled"
        same()
        assert sh.set_limit(5_000_000, 0)["ok"]
        assert out(sh, "echo new > /home/new; mkdir /home/d; echo more >> /home/keep") == ""
        assert live(sh) != before
        assert sh.restore()["ok"] and sh.history.pop() and sh.steps.pop()     # the turn went well, and is taken back all the same
        same()
        assert sh.set_limit(0, 0)["ok"]
        r = sh.sync()                                                         # the disk was never different: nothing to write
        assert r["changed"] is False and saved(sh.state) == {p: d for p, d in before.items() if p in saved(sh.state)}
        assert out(sh, "echo again > /home/after; cat /home/after") == "again\n"
        assert sh.sync()["changed"] and saved(sh.state)["/home/after"] == b"again\n"


def test_a_cancelled_turn_leaves_the_same_token_trace_as_one_that_never_happened(tmp_path):
    lines = ["mkdir /home/u", "cd /home/u", "echo hi > f", "cat f"]
    a = LiveShell(state_dir=str(tmp_path / "a"), checkpoint="")
    a.run(lines[0])
    a.run(lines[1])
    assert a.run(LONG, max_tokens=1_500_000)["aborted"] == "max_tokens"
    assert a.run(lines[2])["generated_tokens"] > 0 and out(a, lines[3]) == "hi\n"
    b = LiveShell(state_dir=str(tmp_path / "b"), checkpoint="")
    for ln in lines:
        b.run(ln)
    assert a.close()["tokens"] == b.close()["tokens"]                          # the node ids of the undone turn are given again


# ------------------------------------------------------------------ a killed engine, a damaged chunk, a file that cannot be read
def test_a_killed_engine_is_rebuilt_from_the_disk_and_the_pending_lines(tmp_path):
    rt = Runtime(str(tmp_path / "s"))
    try:
        assert rt.run("echo kept > /tmp/k")["text"] == ""                      # a pending line: not synced
        old = rt.shell.sh.vfs
        real, pid = old.call, rt.shell.sh.p.pid

        def call(op, *args):                                                     # the engine dies right after the host wrote the first bytes of /f
            r = real(op, *args)
            if op == V.WRITE:
                os.kill(pid, signal.SIGKILL)
            return r
        old.call = call
        with pytest.raises((RuntimeError, OSError)):
            rt.run(LONG)
        assert "f" in {n for n, _, _ in old.listing("/")}                        # the dead session had it ...
        assert rt.run("cat /tmp/k")["text"] == "kept\n"                         # the session came back from the disk and the pending line
        assert rt.shell.sh.vfs is not old and "f" not in {n for n, _, _ in rt.shell.sh.vfs.listing("/")}      # ... the new one comes from the disk
        assert any("had stopped" in n for n in rt.notes)
        assert rt.run("ls /")["text"].split() == [n + ("/" if t == 2 else "") for n, t, _ in rt.shell.sh.vfs.listing("/")]
    finally:
        rt.close()
    assert saved(U.StateDir(str(tmp_path / "s")))["/tmp/k"] == b"kept\n"


def test_a_damaged_chunk_fails_its_own_file_only_and_a_lost_one_is_said_at_open(tmp_path, count_reads):
    other = b"".join(b"another line %06d\n" % i for i in range(6000))
    st = seed(tmp_path / "s", {"/home/big": BIG, "/home/other": other, "/home/small": b"small\n"})
    chunks = sorted(glob.glob(os.path.join(st.path, "blobs", "*", "*")))
    assert len(chunks) == 5 + 2
    big_chunks = [U.load_userfs(st, 0)[0].entries["/home/big"][1].chunks]
    victim = st.blobs.file(big_chunks[0][2])
    with open(victim, "r+b") as f:
        f.write(b"JUNK")                                                        # same length, other bytes: damaged
    os.unlink(st.blobs.file(big_chunks[0][4]))                                  # and another one is gone
    count_reads.clear()
    with Runtime(st.path) as rt:
        assert count_reads == []
        assert any("1 saved file(s) lost data" in n and "/home/big" in n for n in rt.notes), rt.notes
        assert rt.run("cat /home/small")["text"] == "small\n"
        assert rt.run("wc /home/other")["text"].split()[:2] == ["6000", "18000"]
        assert rt.run("head -n 1 /home/big")["text"] == "line 000000 of a file over 128 KiB\n"       # the first chunk is whole
        assert "damaged" in rt.run("wc /home/big")["text"] or "read failed" in rt.run("wc /home/big")["text"]
        assert rt.run("echo x > /home/other2")["text"] == ""
        assert not rt.shell.sh.mounted["errors"]
    got = U.load_userfs(st, 0)[0]
    assert got.entries["/home/big"][1].chunks == big_chunks[0] and got.files()["/home/other2"] == b"x\n"      # the index still names the lost chunks


def test_an_index_that_cannot_be_read_is_never_overwritten(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads everything")
    st = seed(tmp_path / "s", {"/home/a": b"precious\n"})
    before = Path(st.fs_path).read_bytes()
    os.chmod(st.fs_path, 0)
    try:
        with LiveShell(state_dir=st) as sh:
            assert sh.mounted["errors"] and "cannot be read" in sh.mounted["errors"][0] and sh._mount_had_errors
            assert out(sh, "echo new > /home/b") == ""
            with pytest.raises(RuntimeError, match="not saved"):
                sh.sync()
    finally:
        os.chmod(st.fs_path, 0o600)
    assert Path(st.fs_path).read_bytes() == before
    with Runtime(st.path) as rt:
        assert rt.run("cat /home/a")["text"] == "precious\n"


def test_an_entry_that_cannot_be_mounted_disables_write_back_and_is_said(tmp_path):
    st = seed(tmp_path / "s", {"/home/a": b"a\n", "/home/bad\x01name": b"x\n"})
    before = Path(st.fs_path).read_bytes()
    with Runtime(st.path) as rt:
        assert any("could not be loaded" in n and "bad" in n for n in rt.notes), rt.notes
        assert rt.run("echo b > /home/b")["text"] == ""
        assert rt.run("cat /home/a")["text"] == "a\n"
    assert Path(st.fs_path).read_bytes() == before


# ------------------------------------------------------------------ the policy's scopes bind every turn
def narrow(st, **kw):
    P.mount(st, dataclasses.replace(P.DEV, name="mine", **kw), bytes(32))


def test_read_and_write_scopes_refuse_a_typed_line_and_a_grown_tool(tmp_path):
    st = seed(tmp_path / "s", {"/etc/x": b"secret\n", "/home/f": b"ok\n", "/home/g": b"g\n"}, ("/etc", "/home", "/tmp"))
    narrow(st, read=("/home", "/tmp"), write=("/tmp",))
    with LiveShell(state_dir=st) as sh:
        for line, what in (("cat /etc/x", "cat: /etc/x"), ("ls /etc", "ls: /etc"), ("echo hi > /home/n", "sh: /home/n"), ("cat < /etc/x", "sh: /etc/x"),
                           ("rm /home/f", "rm: /home/f"), ("mkdir /home/d", "mkdir: /home/d"), ("echo x >> /home/g", "sh: /home/g"),
                           ("touch /home/t", "touch: /home/t")):
            assert out(sh, line) == f"{what}: denied by policy\n", line
        assert out(sh, "cat /home/f") == "ok\n" and out(sh, "echo ok > /tmp/ok; cat /tmp/ok") == "ok\n" and out(sh, "cat < /home/g") == "g\n"
        assert live(sh)["/home/f"] == b"ok\n" and "/home/n" not in live(sh)
    narrow(st, read=("/home",), write=("/home",))     # a build is host work: the scratch files in /tmp are not the user's
    with Runtime(st.path) as rt:
        src = "int rd(int argc, char **argv) {\n  if (argc < 2) return 0;\n  puti(open(argv[1]));\n  putc(10);\n  return 0;\n}"
        assert rt.build("rd", src)["ok"]
        assert rt.run("rd /etc/x")["text"] == "-1\n" and rt.run("rd /home/f")["text"] not in ("-1\n", "")      # a tool's tmk_open is bound too
        assert "denied by policy" in rt.run("cat /etc/x")["text"] and rt.run("cat /home/f")["text"] == "ok\n"
        assert rt.run("ls /tmp")["text"] == "ls: /tmp: denied by policy\n" and rt.shell.sh.vfs.exists("/tmp") and not rt.shell.sh.vfs.exists("/tmp/_b.c")


def test_pending_lines_keep_the_scopes_they_ran_under_and_an_old_file_without_scopes_is_still_read(tmp_path):
    st = seed(tmp_path / "s", {"/home/base": b"base\n"}, ("/home", "/tmp"))
    rt = Runtime(st.path)
    assert rt.run("echo a > /home/p")["text"] == ""
    assert U.Pending(st.pending_path).lines(rt._tag)[0][0].scopes == (("/",), ("/",))
    crash(rt)
    narrow(st, write=("/tmp",))                                                  # a narrower policy at the next start
    U.Pending(st.pending_path).add(U.read_saved(st).tag(), "echo b > /home/q")   # a line an older build wrote: no scopes
    got = U.Pending(st.pending_path).lines(U.read_saved(st).tag())[0]
    assert [str(x) for x in got] == ["echo a > /home/p", "echo b > /home/q"] and got[1].scopes is None
    with Runtime(st.path) as rt2:
        assert any("run again" in n for n in rt2.notes)
        assert rt2.run("cat /home/p")["text"] == "a\n"                          # ran under the scopes it had
        assert "no such file" in rt2.run("cat /home/q")["text"]                 # no scopes kept: the session's, which forbid it
        assert rt2.run("echo c > /home/r")["text"].endswith("denied by policy\n")
        assert rt2.shell.sh.scopes() == (("/",), ("/tmp",))


def test_a_line_that_changed_files_is_kept_for_a_replay_even_when_its_words_look_harmless(tmp_path, monkeypatch):
    import tmk.runtime as RT

    monkeypatch.setattr(RT, "changes_state", lambda cmd, miss: False)
    rt = Runtime(str(tmp_path / "s"))
    try:
        rt.run("echo kept > /tmp/k")
        rt.run("cat /tmp/k")
        assert [str(x) for x in rt.pending.lines(rt._tag)[0]] == ["echo kept > /tmp/k"]
    finally:
        crash(rt)
    monkeypatch.undo()
    with Runtime(str(tmp_path / "s")) as rt2:
        assert rt2.run("cat /tmp/k")["text"] == "kept\n"


# ------------------------------------------------------------------ the runtime's host work, copies of the state, blobs
def test_the_runtime_opens_a_fat_state_without_reading_a_chunk_and_answers_from_the_host(fat, tmp_path, count_reads):
    path, want = fat
    state = tmp_path / "s"
    shutil.copytree(path, state)
    with Runtime(str(state)) as rt:
        assert count_reads == [] and not any("lost data" in n for n in rt.notes)
        rows = {r["name"]: r for r in rt.details("/home")}
        assert len(rows) == len([p for p in want if p.count("/") == 2]) + 2
        assert rows[N255]["size"] == len(want[f"/home/{N255}"]) and rows["big.txt"]["size"] == len(want["/home/big.txt"]) and rows["d1"]["type"] == "dir"
        assert rt.details("/home/big.txt") == [{"name": "big.txt", "type": "file", "size": len(want["/home/big.txt"])}]
        assert rt.paths("/home/d1/") == [f"/home/d1/{N16}", f"/home/d1/{N100}"] and [p for p in ("/home/f003", "/home/f005", "/nope") if not rt.shell.sh.vfs.exists(p)] == ["/home/f003", "/nope"]
        assert rt.run("cd /home/d1")["text"] == "" and rt.cwd() == "/home/d1"
        assert count_reads == []                                                  # nothing above read a chunk
        # a copy of the state brings the chunks: links where the file system has them
        with Shadow(rt) as shadow:
            copy = shadow.open()
            blob = next(iter(copy.state.blobs.hashes()))
            assert os.path.exists(copy.state.blobs.file(blob)) and os.stat(copy.state.blobs.file(blob)).st_nlink >= 2
            assert copy.run("pwd")["text"] == "/home/d1\n" and copy.run("head -n 1 /home/big.txt")["text"].startswith("line 000000")
            assert copy.details("/home/big.txt")[0]["size"] == len(want["/home/big.txt"])
        assert rt.run("rm /home/big.txt")["text"] == ""
        rt._sync()                                                                # the chunks of the big file are garbage now, but the slots name them
    chunks = {h for h in B.BlobStore(os.path.join(state, "blobs")).hashes()}
    assert chunks and U.gc_blobs(U.StateDir(str(state))) is not None


def test_chunks_nothing_names_any_more_are_removed_at_the_sync_that_made_them_garbage_and_never_one_a_rollback_needs(tmp_path):
    st = seed(tmp_path / "s", {})
    with LiveShell(state_dir=st) as sh:
        with sh.vfs.unscoped():
            sh.vfs.write_file("/home/big", BIG)
        assert sh.sync(rotate=False)["changed"] and len(list(st.blobs.hashes())) == 5
        assert sh.set_limit(5_000_000, 0)["ok"]
        assert out(sh, "echo x > /home/big") == ""                                # the turn cut the file: its old chunks are in the undo log
        assert sh.sync(rotate=False)["changed"] and len(list(st.blobs.hashes())) == 5
        assert sh.restore()["ok"] and sh.history.pop() and sh.steps.pop()        # ... and the rollback still finds them
        assert sh.vfs.read_file("/home/big") == BIG and sh.set_limit(0, 0)["ok"]
        assert out(sh, "echo x > /home/big") == "" and not sh.sync(rotate=False)["changed"]     # the saved index is what it was
        assert len(list(st.blobs.hashes())) == 5                                  # the last turn's undo log still holds them ...
        assert out(sh, "echo y > /home/z") == "" and sh.sync(rotate=False)["changed"]
        assert list(st.blobs.hashes()) == []                                      # ... and with the next line no turn holds them: gone


def test_a_saved_file_that_went_missing_is_written_again_at_the_next_sync(tmp_path):
    st = seed(tmp_path / "s", {"/home/a": b"a\n"})
    with LiveShell(state_dir=st) as sh:
        assert out(sh, "echo y > /home/z") == "" and sh.sync(rotate=False)["changed"]
        os.unlink(st.fs_path)                                                    # set aside by someone: the revision has not moved, the file is not there
        assert sh.sync(rotate=False)["entries"] and os.path.exists(st.fs_path) and saved(st)["/home/z"] == b"y\n"


def test_chunks_no_index_ever_named_are_collected(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "SPILL_AT", 100_000)                                 # the 306 KB file below spills while it is written
    st = seed(tmp_path / "s", {}, ("/home", "/tmp"))
    with LiveShell(state_dir=st) as sh:
        with sh.vfs.unscoped():
            sh.vfs.write_file("/home/big", BIG)
            sh.vfs.write_file("/home/more", b"m" * 5000)                         # room is needed: the first file goes to the store
        assert len(list(st.blobs.hashes())) > 0 and out(sh, "rm /home/big") == ""     # made and removed before any save: no index names its chunks
        assert sh.sync(rotate=False)["changed"] and out(sh, "echo y > /home/z") == "" and sh.sync(rotate=False)["changed"]
        assert len(list(st.blobs.hashes())) == 1                                 # the 5000 byte file's chunk is the only one an index names


# ------------------------------------------------------------------ an older state dir, and a new engine on the same files
def test_a_ufs1_state_dir_opens_and_upgrades_with_its_pending_lines(tmp_path):
    st = U.StateDir(str(tmp_path / "s"))
    fs = U.UserFS(cwd="/home")
    fs.set_dir("/home")
    fs.set_file("/home/small", b"small\n")
    fs.set_file("/home/mid", b"M" * 50_000)                                       # whole in the index of UFS1
    payload = fs.encode(legacy=True)
    assert payload[:4] == b"UFS1"
    L.write_layer(st.fs_path, L.LayerType.USER_FS, payload, ABI)                   # what an older build wrote
    U.Pending(st.pending_path).add(fs.legacy_tag(), "echo y > /home/y", kernel=ABI.hex())
    with Runtime(st.path) as rt:
        assert any("1 unsaved command(s) of the last session were run again" in n for n in rt.notes), rt.notes
        assert rt.run("cat /home/y")["text"] == "y\n" and rt.run("pwd")["text"] == "/home\n"
        assert rt.details("/home/mid")[0]["size"] == 50_000
    assert L.read_layer(st.fs_path).payload[:4] == b"UFS2" and saved(st)["/home/mid"] == b"M" * 50_000 and saved(st)["/home/y"] == b"y\n"
    assert not os.path.exists(st.pending_path)


def test_a_hot_swap_hands_the_same_files_and_the_working_folder_to_the_new_engine(tmp_path, monkeypatch):
    from tmk.evolve import EvolvingShell, LiveKernel
    from tmk.runtime import NoProposer

    st = seed(tmp_path / "s", {"/home/a": b"a\n", "/home/big": BIG})
    U.refresh_code_dir(st, BUILD, os.path.join(ROOT, "kernel"))
    es = EvolvingShell(LiveKernel(st.kernel_dir, st.code_dir), NoProposer(), str(tmp_path / "log"), workers=0, state_dir=st, base_dir=BUILD)
    try:
        es.run("cd /home")
        es.run(f"echo n > /home/{N255}")
        old = es.sh

        def dead(new):   # the new engine ends before its first turn
            new.kill()
            raise RuntimeError("engine exited")
        with monkeypatch.context() as m:
            m.setattr(es, "run_post", dead)
            with pytest.raises(RuntimeError, match="engine exited"):
                es.hot_swap(check_post=True)
        assert es.sh is old and old.vfs.exists(f"/home/{N255}")   # the last line of the user stays done
        es.hot_swap(check_post=True)
        assert es.sh is not old and es.sh.vfs is old.vfs and old.p.poll() is not None
        assert strip_echo(es.run("pwd")["stdout"]) == "/home\n" and strip_echo(es.run(f"cat {N255}")["stdout"]) == "n\n"
        assert strip_echo(es.run("head -n 1 big")["stdout"]) == "line 000000 of a file over 128 KiB\n"
        es.run("echo b >> a")
    finally:
        es.close()
    assert saved(st)["/home/a"] == b"a\nb\n" and saved(st)[f"/home/{N255}"] == b"n\n" and saved(st)["/home/big"] == BIG
    assert U.load_userfs(st)[0].cwd == "/home"


# ------------------------------------------------------------------ #42 slice D: tools that write
TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tc_tools")
ONLY_PRINTS = ("int pr(int argc, char **argv) {\n  char b[4];\n  int fd = open(argc > 1 ? argv[1] : \"/home/f\");\n  b[0] = 'x'; b[1] = 10;\n"
               "  puti(write(0, b, 2)); puti(write(2, b, 2)); puti(write(fd, b, 2)); puti(write(fd + 5, b, 2)); puti(write(3, b, 0 - 1));\n"
               "  fd = opendir(\"/home\"); puti(write(fd, b, 2)); putc(10);\n  return 0;\n}")
UNLINKS = "int rmf(int c, char **v) {\n  if (c < 2) return 2;\n  if (unlink(v[1]) < 0) puts(\"no\");\n  return 0;\n}"
MKDIRS = "int mkd(int c, char **v) {\n  if (c < 2) return 2;\n  if (mkdir(v[1]) < 0) puts(\"no\");\n  return 0;\n}"
RENAMES = "int rnm(int c, char **v) {\n  if (c < 3) return 2;\n  if (rename(v[1], v[2]) < 0) puts(\"no\");\n  return 0;\n}"
LISTS = ("char nm[300];\nint lsd(int c, char **v) {\n  int d, k;\n  if (c < 2) return 2;\n  d = opendir(v[1]);\n  if (d < 0) { puts(\"no\"); return 1; }\n"
         "  while ((k = readdir(d, nm, 300)) > 0) { puti(k); putc(' '); puts(nm); }\n  close(d);\n  return 0;\n}")
STAMPS = ("char b[2];\nint stamp(int c, char **v) {\n  int fd;\n  fd = fopen(\"/tmp/stamp\", 1);\n  if (fd < 0) return 1;\n  b[0] = 'x';\n  write(fd, b, 1);\n"
          "  close(fd);\n  mkdir(\"/tmp/stamped\");\n  return 0;\n}")
FLOOD = ("char b[40];\nint flood(int c, char **v) {\n  int i = 0, fd, n;\n  if (c < 2) return 2;\n  b[0] = '/'; b[1] = 't'; b[2] = 'm'; b[3] = 'p'; b[4] = '/';\n"
         "  while (i < 10000) {\n    n = i; b[5] = 'a' + n % 26; n = n / 26; b[6] = 'a' + n % 26; n = n / 26; b[7] = 'a' + n % 26; n = n / 26; b[8] = 'a' + n % 26; b[9] = 0;\n"
         "    fd = fopen(b, 1);\n    if (fd < 0) { puts(\"full\"); break; }\n    close(fd);\n    i++;\n  }\n  puti(i); putc(10);\n  return 0;\n}")


def src_of(name):
    with open(os.path.join(TOOLS, name + ".c")) as f:
        return f.read()


def snapshot(rt):
    sh = rt.shell.sh
    return {p: (d.bytes() if isinstance(d, U.BigFile) else d) for p, d in sh.vfs.snapshot(sh.cwd_node()).files().items()}


def test_a_tool_is_a_writer_by_what_its_frame_calls_and_tmk_write_alone_reaches_no_file(tmp_path):
    st = seed(tmp_path / "s", {"/home/f": b"keep\n"}, ("/home", "/tmp"))
    with Runtime(st.path) as rt:
        for name, source in (("pr", ONLY_PRINTS), ("rmf", UNLINKS), ("mkd", MKDIRS), ("rnm", RENAMES), ("lsd", LISTS), ("stamp", STAMPS),
                             ("cp", src_of("cp")), ("mv", src_of("mv"))):
            assert rt.build(name, source)["ok"], name
        assert rt.writers() == {"rmf", "mkd", "rnm", "stamp", "cp", "mv"} and rt.tools() >= rt.writers() | {"pr", "lsd"}   # opendir and readdir only look
        assert "cp" not in rt.reflex_commands() and "pr" in rt.reflex_commands() and "ls" in rt.reflex_commands()
        before = snapshot(rt)
        # tmk_write on a descriptor the tool did not open for writing: a read-only file (`<`, open), a folder, one that is not open and a bad length
        # reach nothing (-1); standard input and error are the console, and standard output is the console, a pipe or the target of a `>` the line shows
        assert rt.run("pr /home/f < /home/f")["text"] == "-1x\n2-1-1-1-1\n" and snapshot(rt) == before
        assert rt.run("pr /home/f")["text"] == "x\n2x\n2-1-1-1-1\n" and snapshot(rt) == before
        assert "x" in rt.run("pr /home/f | wc")["text"] and snapshot(rt) == before
        assert rt.run("pr /home/f > /home/o")["text"] == "x\nx\n" and snapshot(rt)["/home/o"] == b"22-1-1-1-1\n"      # the `>` is what writes it
        rt.shell.sh.vfs.remove("/home/o")
        assert rt.run("lsd /home")["text"] == "1 f\n" and snapshot(rt) == before
        assert rt.run("stamp")["text"] == "" and snapshot(rt)["/tmp/stamp"] == b"x" and rt.shell.sh.vfs.exists("/tmp/stamped")        # a writer writes
    with Runtime(st.path) as rt:                                  # a new session reads the same answer from the journal's frames
        assert rt.writers() == {"rmf", "mkd", "rnm", "stamp", "cp", "mv"}


def test_the_gate_session_needs_no_symlink(monkeypatch):
    from tmk.evolve import run_with_files
    from tmk.kernel import ksyms_path

    def refuse(*a, **k):
        raise OSError("a privilege is needed")      # Windows
    monkeypatch.setattr(os, "symlink", refuse)
    res = run_with_files(KERNEL_BIN, KERNEL_TXT, ksyms_path(KERNEL_TXT), ["echo hi"], ["echo again"], 5_000_000, 60)
    assert res["halted"] and "hi\n" in res["stdout"] and "again\n" in res["stdout"], res


def test_building_a_tool_that_writes_touches_none_of_the_users_files_the_gate_ran_it_on_a_throwaway(tmp_path, monkeypatch):
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))                 # this test's own temporary folder: other tests run beside it
    st = seed(tmp_path / "s", {"/home/f": b"keep\n"}, ("/home", "/tmp"))
    with Runtime(st.path) as rt:
        before, folders = snapshot(rt), rt.shell.sh.vfs.listing("/tmp")
        gates = {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("tmk_gate_")}
        assert rt.build("stamp", STAMPS)["ok"]                    # its dry run, with no arguments, made /tmp/stamp and /tmp/stamped
        assert snapshot(rt) == before and rt.shell.sh.vfs.listing("/tmp") == folders and not rt.shell.sh.vfs.exists("/tmp/stamped")
        assert {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("tmk_gate_")} == gates       # the throwaway state dir is gone
    with Runtime(st.path) as rt:                                  # and the same through a swap (a rename or a replace builds in a copy and gates again)
        res = rt.edit_tools([("build", "stamp2", STAMPS.replace("stamp", "stamp2"), "stamp2", None)])
        assert res["ok"], res
        assert not rt.shell.sh.vfs.exists("/tmp/stamp")


def test_a_tool_is_held_to_the_scopes_for_every_file_call_it_makes(tmp_path):
    st = seed(tmp_path / "s", {"/home/a": b"aaa\n", "/etc/x": b"secret\n"}, ("/home", "/tmp", "/etc"))
    narrow(st, read=("/home", "/tmp"), write=("/tmp",))
    with Runtime(st.path) as rt:
        for name, source in (("cp", src_of("cp")), ("mv", src_of("mv")), ("rmf", UNLINKS), ("mkd", MKDIRS), ("lsd", LISTS)):
            assert rt.build(name, source)["ok"], name              # a build is host work: no scope applies to its scratch
        before = snapshot(rt)
        assert rt.run("cp /home/a /home/b")["text"] == "cp: cannot write: /home/b\n"            # write scope
        assert rt.run("cp /etc/x /tmp/x")["text"] == "cp: no such file: /etc/x\n"                # read scope
        assert rt.run("mv /home/a /tmp/a")["text"] == "mv: cannot move /home/a\n"                # a rename needs the write scope on the old path too
        assert rt.run("rmf /home/a")["text"] == "no\n" and rt.run("mkd /home/d")["text"] == "no\n" and rt.run("lsd /etc")["text"] == "no\n"
        assert snapshot(rt) == before
        assert rt.run("cp /home/a /tmp/a")["text"] == "" and snapshot(rt)["/tmp/a"] == b"aaa\n"
        assert rt.run("mv /tmp/a /tmp/b")["text"] == "" and rt.run("mkd /tmp/d")["text"] == "" and rt.run("rmf /tmp/b")["text"] == ""
        assert snapshot(rt) == before and rt.shell.sh.vfs.exists("/tmp/d")


def test_a_tool_that_writes_ten_thousand_files_stops_at_the_quota_and_the_session_goes_on(tmp_path):
    st = seed(tmp_path / "s", {"/home/a": b"aaa\n"}, ("/home", "/tmp"))
    narrow(st, fs_files=100)
    with Runtime(st.path) as rt:
        assert rt.build("flood", FLOOD)["ok"]
        used = rt.shell.sh.vfs.count
        res = rt.run("flood go")
        made = len([p for p in snapshot(rt) if p.startswith("/tmp/")])
        assert res["text"].startswith("full\n") and made == 100 - used and rt.shell.sh.vfs.count == 100          # it stopped at the quota, not at 10000
        assert rt.run("cat /home/a")["text"] == "aaa\n" and rt.run("rm /tmp/aaaa")["text"] == "" and rt.run("echo ok > /tmp/ok")["text"] == ""
        assert "no space" in rt.run("echo no > /tmp/no")["text"] or rt.shell.sh.vfs.count <= 100          # the freed name was taken: the next one is refused


def test_a_quota_hit_in_the_middle_of_a_copy_leaves_the_target_whole_and_no_half_written_file(tmp_path):
    big = b"".join(b"line %05d of a file over 16 KiB\n" % i for i in range(1500))
    st = seed(tmp_path / "s", {"/home/big": big, "/home/old": b"the old content\n"}, ("/home", "/tmp"))
    narrow(st, fs_bytes=len(big) + 20_000)                       # room for one more copy of the half, not of the whole
    with Runtime(st.path) as rt:
        assert rt.build("cp", src_of("cp"))["ok"] and rt.build("mv", src_of("mv"))["ok"]
        assert rt.run("cp /home/big /home/new")["text"] == "cp: write failed: /home/new\n"      # the copy is written beside and removed: nothing is left
        assert not [p for p in snapshot(rt) if p.startswith("/home/new") or p.endswith(".cp~")]
        assert rt.run("cp /home/big /home/old")["text"] == "cp: write failed: /home/old\n"      # over a file: the old one is whole, as is the source
        assert snapshot(rt)["/home/old"] == b"the old content\n" and snapshot(rt)["/home/big"] == big
