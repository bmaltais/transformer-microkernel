"""Issue #8: the ramfs is mounted and read back by writing/reading the kernel's tables in RAM (tmk/dma.py), not by
typing commands, and the mounted state is checkpointed."""
import os
import pathlib
import struct
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import dma
from tmk import userfs as U
from tmk.kernel import FCAP, KERNEL_BIN, KERNEL_TXT
from tmk.layers import compute_base_abi_hash
from tmk.runner import ENGINE
from tmk.selfcheck import nonce, post_ok
from tmk.shell import LiveShell, strip_echo

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

TREE = {
    "/home/u/notes": "héllo wörld ✓\nsecond line\n".encode(),
    "/home/u/q": b'say "hi" \\ back\\slash; semi\ttab\n',
    "/home/u/empty": b"",
    "/home/u/no-newline": b"tail without newline",
    "/home/u/deep/er/file": b"nested\n",
    "/src/full": (b"x" * 63 + b"\n") * 16,   # 1 KiB: still typed in full by the typed mount of the comparison test
    "/src/bin": b"\xff\xfe raw \xc3(\n",
    "/etc/memory": b"user likes tabs\n",
}
CMDS = ["ls /", "ls /home/u", "ls /home/u/deep/er", "cat /home/u/notes", "cat /home/u/q", "cat /home/u/no-newline",
        "cat /src/full", "stat /home/u/empty", "stat /src/full", "pwd", "wc /home/u/notes", "wc /src/full"]


def make_fs(files, cwd="/home/u"):
    fs = U.UserFS(cwd=cwd)
    for path in files:
        for i in range(1, path.count("/")):
            fs.set_dir(path.rsplit("/", path.count("/") - i)[0])
        fs.set_file(path, files[path])
    for d in ("/tmp", "/home"):
        fs.set_dir(d)
    return fs


def ram(sh):
    """itab, each file's fdata within its size, and cwd, as raw bytes."""
    itab, fdata, cwd, fcap = dma._tables(sh)
    raw = bytes.fromhex(sh._meta(f"peek {itab} 1280")["hex"])
    out = [raw, bytes.fromhex(sh._meta(f"peek {cwd} 4")["hex"])]
    for i in range(32):
        t, _, size = struct.unpack_from("<iii", raw, i * 40)
        if t == 1:
            out.append(bytes.fromhex(sh._meta(f"peek {fdata + i * fcap} {size}")["hex"]))
    return out


def typed_mount(sh, fs, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(dma, "mount", lambda *a: None)
        return U.mount_live(sh, fs)


@pytest.fixture
def shell():
    with LiveShell(checkpoint="") as sh:
        yield sh


def test_dma_mount_equals_typed_mount(monkeypatch):
    fs = make_fs(TREE)
    with LiveShell(checkpoint="") as a, LiveShell(checkpoint="") as b:
        c0 = dict(dma.COUNTS)
        ma, mb = U.mount_live(a, fs), typed_mount(b, fs, monkeypatch)
        assert dma.COUNTS["reads"] > c0["reads"] and dma.COUNTS["read_bytes"] > c0["read_bytes"]   # the mount peeked, then poked once
        assert dma.COUNTS["writes"] == c0["writes"] + 1 and dma.COUNTS["write_bytes"] > c0["write_bytes"] + 1000
        assert (ma["via"], ma["lines"], ma["tokens"], ma["errors"], ma["entries"]) == ("dma", 0, 0, [], len(fs.entries))
        assert mb["tokens"] > 0 and "via" not in mb and mb["errors"] == []
        assert ram(a) == ram(b)
        ra, rb = [a.run(c) for c in CMDS], [b.run(c) for c in CMDS]
        assert [(r["stdout"], r["generated_tokens"]) for r in ra] == [(r["stdout"], r["generated_tokens"]) for r in rb]
        assert dma.dump(a) == fs == dma.dump(b)
        with monkeypatch.context() as m:
            m.setattr(dma, "dump", lambda sh: None)
            assert U.dump_live(a) == fs == U.dump_live(b)
        assert U.dump_live(a) == fs and a.history == b.history == CMDS


def test_existing_paths_are_reused_and_content_replaced(shell, monkeypatch):
    fs = make_fs({"/home/u/a": b"one\ntwo\n", "/tmp/keep": b"x\n"})
    U.mount_live(shell, fs)
    shell.run("echo extra > /home/u/other; mkdir /home/u/d")
    fs.set_file("/home/u/a", b"short\n")
    fs.set_file("/tmp/keep", b"")
    again = U.mount_live(shell, fs)
    assert again["via"] == "dma"
    assert strip_echo(shell.run("cat /home/u/a")["stdout"]) == "short\n"
    assert strip_echo(shell.run("ls /home/u")["stdout"]) == "a\nother\nd/\n"
    assert strip_echo(shell.run("stat /tmp/keep")["stdout"]).endswith("size=0\n")
    typed = LiveShell(checkpoint="")
    try:
        U.mount_live(typed, make_fs({"/home/u/a": b"one\ntwo\n", "/tmp/keep": b"x\n"}))
        typed.run("echo extra > /home/u/other; mkdir /home/u/d")
        typed_mount(typed, fs, monkeypatch)
        assert ram(typed)[0] == ram(shell)[0]
    finally:
        typed.kill()


def _big_fs():
    text = b"".join(b"line %05d of a file that is far over the old 1 KiB cap\n" % i for i in range(1800))
    assert 100_000 < len(text) < FCAP
    return text, make_fs({"/home/big": text, "/home/full": b"y" * FCAP}, cwd="/home")


def test_file_of_a_hundred_kib_survives_mount_pipe_and_dump(shell):
    text, fs = _big_fs()
    assert U.mount_live(shell, fs)["via"] == "dma"
    assert strip_echo(shell.run("cat /home/big | cat")["stdout"]) == text.decode()   # a session is 50M tokens: one big read per test
    assert f"size={FCAP}" in strip_echo(shell.run("stat /home/full")["stdout"])
    assert dma.dump(shell) == fs


def test_wc_counts_a_hundred_kib_file(shell):
    text, fs = _big_fs()
    U.mount_live(shell, fs)
    assert strip_echo(shell.run("wc /home/big")["stdout"]).split() == ["1800", "25200", str(len(text)), "/home/big"]


def test_full_ramfs_over_the_old_cap_round_trips(shell):
    files = {f"/home/f{i:02d}": bytes([65 + i]) * 1023 + b"\n" for i in range(29)}   # 29 KB, every inode used
    fs = make_fs(files, cwd="/home")
    assert sum(map(len, files.values())) > U.MOUNT_BYTE_BUDGET
    m = U.mount_live(shell, fs)
    assert m["via"] == "dma" and m["errors"] == []
    assert strip_echo(shell.run("cat /home/f28")["stdout"]) == files["/home/f28"].decode()
    assert dma.dump(shell) == fs == U.dump_live(shell)
    assert dma.mount(shell, make_fs({**files, "/home/one-too-many": b"x"}, cwd="/home")) is None


def _fallback_cases():
    big = {f"/home/f{i}": b"x" for i in range(30)}
    return {
        "long name": make_fs({"/home/" + "n" * 16: b"x"}),
        "multibyte name": make_fs({"/home/" + "é" * 8: b"x"}),
        "big file": make_fs({"/home/f": b"x" * (FCAP + 1)}),
        "too many inodes": make_fs(big),
        "missing parent": U.UserFS({"/home/u/f": (U.K_FILE, b"x")}),
        "control byte": make_fs({"/home/f": b"a\x01b"}),
        "nul byte": make_fs({"/home/f": b"a\x00b"}),
        "escape byte": make_fs({"/home/f": b"a\x1bb"}),
        "dot dot": make_fs({"/home/u/../f": b"x"}),
        "relative path": make_fs({"home/f": b"x"}),
        "missing cwd": make_fs({"/home/f": b"x"}, cwd="/nope"),
        "control in name": make_fs({"/home/a\tb": b"x"}),
    }


@pytest.mark.parametrize("name", list(_fallback_cases()))
def test_unrepresentable_fs_falls_back_and_leaves_ram_alone(shell, name):
    fs = _fallback_cases()[name]
    before = ram(shell)
    assert dma.mount(shell, fs) is None
    assert ram(shell) == before


def test_kind_clash_and_engine_refusals(shell):
    shell.run("echo x > /home/f")
    before = ram(shell)
    clash = make_fs({"/home/f/g": b"x"})
    clash.set_dir("/home/f")
    assert dma.mount(shell, clash) is None and ram(shell) == before
    clash = U.UserFS(cwd="/home/f")
    clash.set_dir("/home/f")
    assert dma.mount(shell, clash) is None and ram(shell) == before

    class Refuses:   # an engine that has no peek/poke, or a program without data symbols
        program = KERNEL_TXT

        def _meta(self, cmd):
            return {"ok": False}
    assert dma.mount(Refuses(), make_fs(TREE)) is None and dma.dump(Refuses()) is None

    class NoData:
        program = os.devnull

        def _meta(self, cmd):
            raise AssertionError("must not be called")
    assert dma.mount(NoData(), make_fs(TREE)) is None and dma.dump(NoData()) is None


def test_poke_refusal_leaves_ram_alone(shell, monkeypatch):
    real = shell._meta
    monkeypatch.setattr(shell, "_meta", lambda cmd: {"ok": False} if cmd.startswith("poke") else real(cmd))
    before, c0 = ram(shell), dict(dma.COUNTS)
    assert dma.mount(shell, make_fs(TREE)) is None and ram(shell) == before
    assert (dma.COUNTS["writes"], dma.COUNTS["write_bytes"]) == (c0["writes"], c0["write_bytes"])   # a refused poke is not counted


def test_dump_refuses_a_ramfs_it_cannot_describe(shell):
    shell.run("echo x > /home/ok")
    itab = dma._tables(shell)[0]

    def poke(addr, data):
        path = os.path.join(shell.tmp, "p")
        with open(path, "wb") as f:
            f.write(struct.pack("<II", addr, len(data)) + data)
        assert shell._meta("poke " + path)["ok"]
    node = bytes.fromhex(shell._meta(f"peek {itab + 40 * 3} 40")["hex"])
    poke(itab + 40 * 3, struct.pack("<i", 7) + node[4:])             # an inode type the kernel never writes
    assert dma.dump(shell) is None
    poke(itab + 40 * 3, node)
    assert dma.dump(shell) is not None
    poke(itab + 40 * 3 + 16, b"\xff\xfe")                              # a name that is not text
    assert dma.dump(shell) is None


@pytest.mark.parametrize("args", [(), ("--no-fused",), ("--no-fastpath",)])
def test_engines_agree_after_a_dma_mount(args, monkeypatch):
    """After a DMA mount every engine gives the stdout, tokens and POST of a typed mount (typed on the fast engine only)."""
    seed, fs = nonce(), make_fs({"/home/u/q": TREE["/home/u/q"], "/home/u/empty": b"", "/home/u/deep/f": "é\n".encode()})
    cmds = [f"post {seed}", "cat /home/u/deep/f"][args == ("--no-fastpath",):]   # post takes 15 s on the dense engine; bench/engine_bench.py runs it there
    with LiveShell(checkpoint="", extra_args=args) as a, LiveShell(checkpoint="") as b:
        assert dma.mount(a, fs)["via"] == "dma"
        typed_mount(b, fs, monkeypatch)
        ra, rb = [a.run(c) for c in cmds], [b.run(c) for c in cmds]
        assert [(r["stdout"], r["generated_tokens"]) for r in ra] == [(r["stdout"], r["generated_tokens"]) for r in rb]
        assert len(cmds) == 1 or post_ok(ra[0]["stdout"], seed)
        assert ram(a) == ram(b)


def test_overwrite_and_delete_a_dma_mounted_file(shell):
    U.mount_live(shell, make_fs(TREE))
    out = lambda c: strip_echo(shell.run(c)["stdout"])
    assert out("echo changed > /home/u/notes; cat /home/u/notes") == "changed\n"
    assert out("echo more >> /home/u/q; wc /home/u/q").endswith("q\n")
    assert out("rm /home/u/empty; ls /home/u").count("empty") == 0
    assert out("echo again > /home/u/empty; cat /home/u/empty") == "again\n"
    fs = dma.dump(shell)
    assert fs.files()["/home/u/notes"] == b"changed\n" and fs.files()["/home/u/q"].endswith(b"\nmore\n")


# ------------------------------------------------------------------ mount checkpoint
def state_with(tmp_path, files):
    st = U.StateDir(str(tmp_path / "state"))
    U.save_userfs(st, make_fs(files), compute_base_abi_hash(KERNEL_TXT))
    return st


def mount_files(st):
    return [f for f in os.listdir(st.cache) if f.startswith("mount-")]


def test_mount_checkpoint_resumes_only_the_same_fs(tmp_path):
    st = state_with(tmp_path, TREE)
    with LiveShell(state_dir=st) as sh:
        assert sh.mounted["via"] == "dma" and sh.boot["checkpoint"] != "mounted"
        first = ram(sh)
        assert len(mount_files(st)) == 1
    with LiveShell(state_dir=st) as sh:   # second start resumes the saved state
        assert sh.boot["checkpoint"] == "mounted" and sh.mounted["via"] == "checkpoint" and sh.mounted["errors"] == []
        assert ram(sh) == first and sh.history == []
        assert strip_echo(sh.run("cat /home/u/notes")["stdout"]) == TREE["/home/u/notes"].decode()
        assert not sh.sync()["changed"]
        sh.run("echo changed > /home/u/notes")
    with LiveShell(state_dir=st) as sh:   # the file changed by the last session: another state, saved on the side
        assert sh.boot["checkpoint"] != "mounted" and sh.mounted["via"] == "dma"
        assert strip_echo(sh.run("cat /home/u/notes")["stdout"]) == "changed\n"
        assert len(mount_files(st)) == 2
    with LiveShell(state_dir=st) as sh:
        assert sh.boot["checkpoint"] == "mounted"
        assert strip_echo(sh.run("cat /home/u/notes")["stdout"]) == "changed\n"


def test_mount_checkpoint_keeps_the_newest_two_and_survives_corruption(tmp_path):
    st = state_with(tmp_path, TREE)
    for i in range(3):
        fs = make_fs({**TREE, "/home/u/n": b"v%d\n" % i})
        U.save_userfs(st, fs, compute_base_abi_hash(KERNEL_TXT))
        with LiveShell(state_dir=st, checkpoint=None) as sh:
            assert sh.mounted["via"] == "dma"
    assert len(mount_files(st)) == 2
    newest = max(mount_files(st), key=lambda f: os.path.getmtime(os.path.join(st.cache, f)))
    whole = pathlib.Path(st.cache, newest).read_bytes()
    for damage in (b"", b"junk", whole[:-9]):
        with open(os.path.join(st.cache, newest), "wb") as f:
            f.write(damage)
        with LiveShell(state_dir=st) as sh:
            assert sh.boot["checkpoint"] != "mounted" and sh.mounted["via"] == "dma"
            assert strip_echo(sh.run("cat /home/u/n")["stdout"]) == "v2\n"
        with LiveShell(state_dir=st) as sh:   # the failed load was repaired by the new save
            assert sh.boot["checkpoint"] == "mounted"
            assert strip_echo(sh.run("cat /home/u/n")["stdout"]) == "v2\n"


def test_no_mount_checkpoint_when_boot_checkpoints_are_off_or_the_save_fails(tmp_path, monkeypatch):
    st = state_with(tmp_path, TREE)
    monkeypatch.setenv("TMK_BOOT_CHECKPOINT", "0")
    with LiveShell(state_dir=st) as sh:
        assert sh.mounted["via"] == "dma" and sh._mount_ckpt is None
    assert mount_files(st) == []
    monkeypatch.delenv("TMK_BOOT_CHECKPOINT")
    monkeypatch.setattr(LiveShell, "_meta", lambda self, cmd, real=LiveShell._meta: {"ok": False} if cmd.startswith("save") else real(self, cmd))
    with LiveShell(state_dir=st) as sh:
        assert sh.mounted["via"] == "dma" and strip_echo(sh.run("cat /home/u/q")["stdout"]) == TREE["/home/u/q"].decode()
    assert mount_files(st) == []


def test_typed_fallback_still_mounts_and_is_not_checkpointed(tmp_path):
    st = state_with(tmp_path, {**TREE, "/home/u/" + "n" * 16: b"too long a name\n"})
    with LiveShell(state_dir=st) as sh:
        assert "via" not in sh.mounted and sh.mounted["errors"]   # typed mount, which reports what it cannot write
    assert mount_files(st) == []


def test_an_engine_dying_during_the_dma_mount_takes_the_crash_fallback(tmp_path, monkeypatch):
    st = state_with(tmp_path, TREE)
    real, calls = LiveShell._meta, []

    def meta(self, cmd):
        if cmd.startswith("poke") and not calls:
            calls.append(cmd)
            raise RuntimeError("engine exited")
        return real(self, cmd)
    monkeypatch.setattr(LiveShell, "_meta", meta)
    with LiveShell(state_dir=st) as sh:
        assert "crashed the engine during mount" in sh.mounted["warning"] and sh.mounted["entries"] == 0
        assert os.path.exists(sh.mounted["quarantined"])
