import pathlib
"""Milestone 2 (Issue #7): layer-typed TMK2 container, sparse user-fs.tmk overlay in a --state-dir outside the repo,
:sync / clean-exit write-back, --boot-checkpoint interaction, and base-ABI upgrade auto-rebuild of /src/*.c."""
import hashlib
import json
import os
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import layers as L  # noqa: E402
from tmk import userfs as U  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, KERNEL_TXT, ROOT  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402

HAVE_ENGINE = os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)
needs_engine = pytest.mark.skipif(not HAVE_ENGINE, reason="run ./build.sh first")
H = bytes(range(32))


# ------------------------------------------------------------------ 1. TMK2 container
def test_tmk2_roundtrip_all_layer_types(tmp_path):
    assert [t.name for t in L.LayerType] == ["BASE", "USER_FS", "USER_CODE", "REFLEX", "MEMORY", "EVO", "PACK",
                                             "SECURITY", "POLICY", "CONTEXT", "TRACE"]
    assert [int(t) for t in L.LayerType] == list(range(11)) and L.HEADER_SIZE == 64
    for t in L.LayerType:
        p = tmp_path / f"{t.name}.tmk"
        payload = os.urandom(100 + int(t))
        n = L.write_layer(p, t, payload, H)
        assert n == os.path.getsize(p) == 64 + len(payload)
        lay = L.read_layer(p, t)
        assert (lay.layer_type, lay.base_abi_hash, lay.payload) == (t, H, payload)
        assert lay.format_version == L.FORMAT_VERSION and lay.abi_version == L.ABI_VERSION
        assert L.validate_layer(p) == (True, "")
        raw = p.read_bytes()
        assert raw[:4] == b"TMK2" and struct.unpack_from("<H", raw, 8)[0] == int(t)
        assert struct.unpack_from("<Q", raw, 48)[0] == len(payload)
    assert not [f for f in os.listdir(tmp_path) if ".tmp." in f]          # atomic writes leave no temp files
    assert L.read_layer(tmp_path / "USER_FS.tmk", L.LayerType.USER_FS).payload
    with pytest.raises(L.LayerError, match="expected USER_CODE"):
        L.read_layer(tmp_path / "USER_FS.tmk", L.LayerType.USER_CODE)


def test_tmk2_corrupt_truncated_and_bounds(tmp_path):
    p = tmp_path / "l.tmk"
    L.write_layer(p, L.LayerType.USER_FS, b"x" * 300, H)
    good = p.read_bytes()

    def bad(data, why):
        p.write_bytes(data)
        ok, reason = L.validate_layer(p)
        assert not ok and why in reason, reason
        with pytest.raises(L.LayerError):
            L.read_layer(p)
    bad(good[:-1], "does not match file size")                            # truncated payload
    bad(good[:40], "truncated header")
    bad(good[:-5] + b"yyyyy", "checksum mismatch")                         # payload bit rot
    bad(good[:16] + b"\xff" + good[17:], "checksum mismatch")              # base_abi_hash flipped
    bad(b"TMK1" + good[4:], "bad magic")
    bad(good[:8] + struct.pack("<H", 99) + good[10:], "unknown layer_type")
    bad(good[:48] + struct.pack("<Q", 1 << 62) + good[56:], "does not match file size")   # huge size: no allocation
    bad(good[:4] + struct.pack("<H", 7) + good[6:], "unsupported format version")
    with pytest.raises(L.LayerError):
        L.write_layer(p, L.LayerType.USER_FS, b"", b"short")
    h = L.compute_base_abi_hash(KERNEL_TXT) if os.path.exists(KERNEL_TXT) else None
    if h:
        assert len(h) == 32 and h == L.compute_base_abi_hash(KERNEL_TXT)


# ------------------------------------------------------------------ 2. sparse in-place overwrite / delete
def test_base_abi_hash_covers_the_weights(tmp_path):
    txt, weights = tmp_path / "k.txt", tmp_path / "k.bin"
    txt.write_text("program"); weights.write_bytes(b"old")
    old = L.compute_base_abi_hash(str(txt))
    weights.write_bytes(b"new")
    assert L.compute_base_abi_hash(str(txt)) != old


def test_userfs_sparse_overwrite_delete_no_bloat(tmp_path):
    st = U.StateDir(tmp_path / "state")
    fs = U.UserFS()
    fs.set_dir("/etc")
    fs.set_file("/etc/memory", b"m" * 50)
    fs.set_file("/home/notes", b"n" * 50)
    U.save_userfs(st, fs, H)

    def body_size():   # the manifest of the layer grows by a digit now and then; the body is what must not grow
        return len(L.read_layer(st.fs_path).payload)
    size0 = body_size()
    for i in range(20):                                                    # overwrite the same file 20 times
        fs.set_file("/home/notes", bytes([65 + i]) * 50)
        assert U.save_userfs(st, fs, H)
        assert body_size() == size0 and len(fs.entries) == 3
    assert not U.save_userfs(st, fs, H)                                    # unchanged -> not rewritten
    assert len(os.listdir(st.slots)) == U.SLOTS                            # bounded rollback slots, no history log
    fs.set_file("/tmp/big", b"b" * 500)
    U.save_userfs(st, fs, H)
    fs.delete("/tmp/big")
    U.save_userfs(st, fs, H)
    assert body_size() == size0                                            # delete removes the entry (no tombstone)
    back, warn = U.load_userfs(st)
    assert warn is None and back == fs and back.files()["/home/notes"] == b"T" * 50
    fs.delete("/etc")
    assert set(fs.entries) == {"/home/notes"}


def test_corrupt_userfs_falls_back_to_rollback_slot(tmp_path):
    st = U.StateDir(tmp_path / "s")
    a, b = U.UserFS(), U.UserFS()
    a.set_file("/etc/memory", b"gen1\n")
    b.set_file("/etc/memory", b"gen2\n")
    U.save_userfs(st, a, H)
    U.save_userfs(st, b, H)
    with open(st.fs_path, "r+b") as f:                                     # truncated by a crash / disk error
        f.truncate(70)
    fs, warn = U.load_userfs(st)
    assert fs.files() == {"/etc/memory": b"gen1\n"} and "rollback slot" in warn
    assert any(".corrupt-" in f for f in os.listdir(st.path))              # the bad file is kept for inspection
    for s in st.slot_files(U.FS_NAME):
        open(s, "wb").write(b"garbage")
    open(st.fs_path, "wb").write(b"TMK2junk")
    fs, warn = U.load_userfs(st)
    assert fs.entries == {} and "empty" in warn
    with pytest.raises(L.LayerError):
        U.UserFS.decode(b"UFS1" + struct.pack("<IH", 5, 0))               # entry count beyond the payload


def test_file_cmds_cover_text_tail_and_binary():
    assert U.file_cmds("/a", b"hi\n") == ['echo "hi" > "/a"']
    c = U.file_cmds("/a b", b'x "q" \\ ;\n\tno-newline')
    assert c[0] == 'echo "x \\"q\\" \\\\ ;" > "/a b"' and c[1].startswith('write -a "/a b" 096e6f')
    assert U.file_cmds("/z", b"") == ['write "/z" ""']
    assert all(len(x) < 450 for x in U.file_cmds("/bin", bytes(range(256)) * 4))


# ------------------------------------------------------------------ 3/4/6. live persistence, isolation, checkpoint
def _repo_fingerprint():
    files = {f: hashlib.sha256(open(os.path.join(BUILD, f), "rb").read()).hexdigest()
             for f in sorted(os.listdir(BUILD)) if f.startswith("microkernel.")}
    st = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT, capture_output=True, text=True).stdout
    return files, st


def _sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


@needs_engine
@pytest.mark.slow
def test_live_sync_restart_isolation_and_boot_checkpoint(tmp_path, monkeypatch):
    from tmk.shell import LiveShell, strip_echo

    monkeypatch.setenv("TMK_BOOT_CHECKPOINT", "1")
    sd = str(tmp_path / "state")
    before = _repo_fingerprint()
    out = lambda sh, ln: strip_echo(sh.run(ln)["stdout"])  # noqa: E731
    with LiveShell(state_dir=sd) as sh:
        assert sh.boot["checkpoint"] == "saved" and sh.mounted["entries"] == 0
        for ln in ("mkdir /src; mkdir /src/builtins; mkdir /etc; mkdir /home/u",
                   'echo "int hi() { puts(\\"hi\\"); return 0; }" > /src/hi.c',
                   'echo "int wc2() { return 0; }" > /src/builtins/wc2.c',
                   'echo "user likes tabs" > /etc/memory; echo "line 2" >> /etc/memory',
                   "write /home/u/bin.dat 09ff0a41c3a9", "echo gone > /tmp/gone", "echo v0 > /home/u/n"):
            sh.run(ln)
        assert out(sh, "write /tmp/ctl 410541") == "write: control byte\n"   # no protocol bytes in files
        r = sh.sync()                                                        # :sync
        assert r["changed"] and os.path.exists(os.path.join(sd, "user-fs.tmk"))
        size1 = os.path.getsize(os.path.join(sd, "user-fs.tmk"))
        for i in range(1, 3):                                                # in-place overwrite: no growth
            sh.run(f"echo v{i} > /home/u/n")
            sh.sync()
            assert os.path.getsize(os.path.join(sd, "user-fs.tmk")) == size1
        sh.run("rm /tmp/gone; cd /home/u")
    # clean exit wrote the rm + cwd back
    ck = [os.path.join(sd, "cache", f) for f in os.listdir(os.path.join(sd, "cache"))]
    assert len(ck) == 1
    ck_sha = _sha(ck[0])
    fs, _ = U.load_userfs(U.StateDir(sd))
    assert "/tmp/gone" not in fs.entries and fs.cwd == "/home/u"
    assert fs.files()["/home/u/bin.dat"] == bytes.fromhex("09ff0a41c3a9")
    assert os.path.getsize(os.path.join(sd, "user-fs.tmk")) < size1          # the delete shrank the layer
    with LiveShell(state_dir=sd) as sh:
        assert sh.boot["checkpoint"] == "loaded"                             # checkpoint accelerates the base boot ...
        assert sh.mounted["errors"] == [] and sh.mounted["entries"] == len(fs.entries)
        assert out(sh, "pwd") == "/home/u\n"                                 # ... and user-fs mounts on top
        assert out(sh, "cat /etc/memory") == "user likes tabs\nline 2\n"
        assert out(sh, "cat /src/hi.c") == 'int hi() { puts("hi"); return 0; }\n'
        assert out(sh, "ls /src/builtins") == "wc2.c\n" and out(sh, "cat n") == "v2\n"
        assert "gone" not in out(sh, "ls /tmp")
        assert "TMKW1 /home/u/bin.dat 6 " in out(sh, "persist bin.dat") and "09ff0a41c3a9" in out(sh, "persist bin.dat")
        assert sh.history == ["pwd", "cat /etc/memory", "cat /src/hi.c", "ls /src/builtins", "cat n", "ls /tmp",
                              "persist bin.dat", "persist bin.dat"]          # the mount is not history / replay
        assert not sh.sync()["changed"]                                      # dump(mount(x)) == x
    assert _sha(ck[0]) == ck_sha                                             # base checkpoint never rewritten by user state
    with LiveShell() as plain:                                               # no state dir: a pristine base ROM session
        assert "src" not in strip_echo(plain.run("ls /")["stdout"])
    assert _repo_fingerprint() == before                                    # nothing written into the repo / Base ROM


def test_default_state_dir_is_outside_repo(monkeypatch, tmp_path):
    monkeypatch.delenv("TMK_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert U.default_state_dir() == str(tmp_path / "xdg" / "tmk-os" / "default")
    monkeypatch.delenv("XDG_DATA_HOME")
    d = U.default_state_dir()
    assert d.endswith(os.path.join(".local", "share", "tmk-os", "default")) and not d.startswith(ROOT + os.sep)
    monkeypatch.setenv("TMK_STATE_DIR", str(tmp_path / "env"))
    assert U.default_state_dir() == str(tmp_path / "env")


# ------------------------------------------------------------------ 5. base-ABI upgrade auto-rebuild
GOOD = ['int hello() {', '  puts("hi from src");', '  return 0;', '}']
BAD = ['int broken() {', '  return 1 +;', '}']


@needs_engine
@pytest.mark.slow
def test_base_abi_upgrade_rebuilds_src_and_keeps_data(tmp_path):
    from test_self_validate import live_copy
    from tmk.evolve import EvolvingShell, make_proposer
    from tmk.shell import strip_echo

    sd = U.StateDir(tmp_path / "state")
    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9, state_dir=sd)
    assert sh.upgrade["tools"] == [] and sh.upgrade["failed"] == []          # first start: stamped, nothing to build
    sh.run("mkdir /src; mkdir /src/builtins; mkdir /etc")
    sh.run('echo "remember me" > /etc/memory')
    for path, src in (("/src/hello.c", GOOD), ("/src/builtins/broken.c", BAD)):
        sh.run(f'echo "{U.quote(src[0])[1:-1]}" > {path}')
        for ln in src[1:]:
            sh.run(f'echo "{U.quote(ln)[1:-1]}" >> {path}')
    sh.close()
    fs_before = U.load_userfs(sd)[0]
    cur = L.compute_base_abi_hash(KERNEL_TXT)
    assert U.load_usercode(sd)[0] == cur
    # simulate a Base ROM update: user-code.tmk was built against another ROM
    old = b"\x11" * 32
    L.write_layer(sd.code_path, L.LayerType.USER_CODE, b'{"tools": [{"name": "hello", "src": "/src/hello.c"}]}', old)
    live2, tmp2 = live_copy()
    sh = EvolvingShell(live2, make_proposer("mock"), os.path.join(tmp2, "evo.jsonl"), hot_threshold=10**9, state_dir=sd,
                       turn_max_tokens=30_000_000)
    up = sh.upgrade
    assert [t["name"] for t in up["tools"]] == ["hello"], up
    assert [t["name"] for t in up["failed"]] == ["broken"] and "tc: line 2" in up["failed"][0]["reason"]
    assert up["prev_base_abi_hash"] == old.hex()
    assert strip_echo(sh.run("hello")["stdout"]) == "hi from src\n"         # rebuilt against the new ABI, runs natively
    assert strip_echo(sh.run("cat /etc/memory")["stdout"]) == "remember me\n"
    assert "command not found" in sh.run("broken")["stdout"]                 # the failed tool never landed ...
    assert strip_echo(sh.run("echo still alive")["stdout"]) == "still alive\n"   # ... and the shell is not wedged
    sh.close()
    h, meta = U.load_usercode(sd)
    assert h == cur and [t["name"] for t in meta["tools"]] == ["hello"]
    assert L.read_layer(sd.slot_files(U.CODE_NAME)[0]).base_abi_hash == old  # previous user-code kept for rollback
    assert U.load_userfs(sd)[0] == fs_before                                 # user data mounted unchanged


def test_base_upgrade_keeps_spliced_tools_without_a_source(tmp_path):
    """A tool spliced by `tas` (no /src file) survives a Base ROM change, also when an earlier refresh was killed half-way."""
    import shutil

    from tmk.evolve import LiveKernel, refresh_code
    from tmk.kernel import BUILD, ROOT
    from tmk.splice import read_program

    sd = U.StateDir(tmp_path / "state")
    U.refresh_code_dir(sd, BUILD, os.path.join(ROOT, "kernel"))
    journal = pathlib.Path(sd.code_dir) / "ext_tools.json"
    tools = [{"name": "hi", "kind": "text", "text": "hi\n"}, {"name": "mine", "kind": "text", "text": "old\n"}]
    journal.write_text(json.dumps(tools))
    fs = U.UserFS(); fs.set_file("/src/mine.c", b"x")
    U.save_userfs(sd, fs, b"\x11" * 32)
    live = LiveKernel(sd.kernel_dir, sd.code_dir)
    base_n = len(read_program(os.path.join(BUILD, "microkernel.txt")))
    assert refresh_code(sd, BUILD, live) == [] and live.generation == 1
    assert [t["name"] for t in json.loads(journal.read_text())] == ["hi"]     # `mine` is rebuilt from its source instead
    grown = len(read_program(live.path("txt")))
    assert grown > base_n
    shutil.rmtree(sd.code_dir)                                                # killed between the reset and the re-splice
    assert refresh_code(sd, BUILD, live) == [] and len(read_program(live.path("txt"))) == grown
    journal.write_text(json.dumps([{"name": "odd", "kind": "unknown"}]))      # cannot be re-spliced: reported, base kept
    assert [f["name"] for f in refresh_code(sd, BUILD, live)] == ["odd"]
    assert len(read_program(live.path("txt"))) == base_n and not journal.exists()


# ---- Reviewer B1/B2/B3 fast regressions (no engine)
def test_b1_mount_errors_detects_kernel_write_failure():
    from tmk.userfs import mount_errors
    ok = "$ mkdir /home/x\n\x1e$ write /home/x/a 6869\n\x1e"
    assert mount_errors(ok, 2) == []
    bad = "$ write /home/zz 6869\nsh: /home/zz: cannot write\n\x1e"
    assert any(": cannot write" in e for e in mount_errors(bad, 1))
    assert mount_errors(ok, 3)   # dropped command


def test_b3_mount_refuses_over_budget_without_running(tmp_path):
    fs = U.UserFS()
    fs.set_file("/home/big", b"\x01" * U.MOUNT_BYTE_BUDGET)

    class NoShell:
        def run(self, *a, **k):
            raise AssertionError("must not inject")
    m = U.mount_live(NoShell(), fs)
    assert m["errors"] and m["lines"] == 0 and m["bytes"] > U.MOUNT_BYTE_BUDGET


def test_a_typed_mount_reports_the_context_it_ended_with(monkeypatch):
    fs = U.UserFS()
    fs.set_file("/home/a", b"a\n")
    monkeypatch.setattr(U, "_raw", lambda sh, line, undo=False: {"generated_tokens": 5, "context_tokens": 9, "stdout": ""})
    monkeypatch.setattr(U, "mount_errors", lambda out, n: [])
    m = U.mount_live(None, fs)
    assert m["context"] == 9 and m["tokens"] == 5 and m["errors"] == [] and "bytes" not in m


def test_a_slot_that_replaces_a_damaged_file_is_saved_as_the_file_again(tmp_path):
    st = U.StateDir(str(tmp_path / "s"))
    fs = U.UserFS(cwd="/home")
    fs.set_dir("/home")
    fs.set_file("/home/a", b"keep\n")
    U.save_userfs(st, fs, H)
    U.save_userfs(st, U.UserFS(cwd="/home", entries={**fs.entries, "/home/b": (U.K_FILE, b"2")}), H)   # slot 1 holds `fs`
    pathlib.Path(st.fs_path).write_bytes(b"damaged")
    got, warn = U.load_userfs(st)
    assert got == fs and "rollback slot" in warn
    assert U.read_saved(st) == fs and L.read_layer(st.fs_path, L.LayerType.USER_FS).base_abi_hash == H   # not empty, not gone
    assert U.load_userfs(st) == (fs, None)                                                                 # a later open is quiet


def test_b3_quarantine_names_unique(tmp_path):
    from tmk.userfs import StateDir, quarantine
    st = StateDir(str(tmp_path / "s"))
    names = set()
    for _ in range(3):
        pathlib.Path(st.fs_path).write_bytes(b"x")
        names.add(quarantine(st, "crash")[0])
    assert len(names) == 3


def test_b2_refresh_kernel_dir_upgrades_rom_keeps_user_builtins(tmp_path):
    from tmk.userfs import StateDir, refresh_kernel_dir
    rom = tmp_path / "rom"; (rom / "builtins").mkdir(parents=True)
    (rom / "microkernel.c").write_text("NEW")
    (rom / "builtins" / "ls.c").write_text("NEWLS")
    (rom / "builtins" / "builtins.txt").write_text("ls\n")
    st = StateDir(str(tmp_path / "s"))
    kb = pathlib.Path(st.kernel_dir) / "builtins"; kb.mkdir(parents=True)
    (pathlib.Path(st.kernel_dir) / "microkernel.c").write_text("OLD")
    (kb / "ls.c").write_text("OLDLS")
    (kb / "mine.c").write_text("USER")
    (kb / "builtins.txt").write_text("ls\nmine\n")
    assert refresh_kernel_dir(st, str(rom)) == ["mine"]
    assert (pathlib.Path(st.kernel_dir) / "microkernel.c").read_text() == "NEW"
    assert (kb / "ls.c").read_text() == "NEWLS" and (kb / "mine.c").read_text() == "USER"
    assert (kb / "builtins.txt").read_text().split() == ["ls", "mine"]


def test_pending_set_aside_never_overwrites_an_earlier_failed_file(tmp_path):
    p = U.Pending(str(tmp_path / "pending.json"))
    kept = []
    for line in ("echo one", "echo two"):
        p.add("t", line)
        kept.append(p.set_aside())
    assert p.set_aside() is None and kept[0] == p.path + ".failed" and kept[1] != kept[0]
    assert "one" in open(kept[0]).read() and "two" in open(kept[1]).read()


def test_the_console_takes_the_cockpits_lock_and_leaves_its_unsaved_lines_alone(tmp_path):
    from types import SimpleNamespace

    from tmk.console import Console
    opts = SimpleNamespace(state_dir=str(tmp_path / "s"), evolve=False, session=None, threads=1)
    st = U.StateDir(opts.state_dir)
    held = U.lock_state(st)                                                    # the cockpit is running
    with pytest.raises(U.StateLocked):
        Console(opts)
    os.close(held)
    fs = U.UserFS()
    fs.set_file("/tmp/a", b"a\n")
    U.save_userfs(st, fs, H)
    U.Pending(st.pending_path).add(fs.tag(), "echo x > /tmp/a")                # lines that still match the saved files
    with pytest.raises(U.PendingLines, match="open the cockpit once"):
        Console(opts)
    assert open(st.pending_path).read().count("echo x") == 1                   # not replayed, not touched
    os.close(U.lock_state(st))                                                 # and the lock was given back


def test_a_damaged_file_takes_the_cockpits_unsaved_lines_out_of_the_way(tmp_path):
    """Whoever opens first after the damage (the plain console too) must not let a later open delete them."""
    st = U.StateDir(str(tmp_path / "s"))
    fs = U.UserFS()
    fs.set_file("/tmp/a", b"a\n")
    U.save_userfs(st, fs, H)
    U.Pending(st.pending_path).add(fs.tag(), "echo x > /tmp/a")
    pathlib.Path(st.fs_path).write_bytes(b"damaged")
    warn = U.load_userfs(st)[1]
    assert st.pending_path + ".failed" in warn and "echo x" in open(st.pending_path + ".failed").read()
    assert not os.path.exists(st.pending_path)


def _opts(path, **kw):
    from types import SimpleNamespace

    return SimpleNamespace(**{"state_dir": str(path), "evolve": False, "session": None, "threads": 1, **kw})


@needs_engine
def test_an_incomplete_mount_is_never_written_back(tmp_path):
    """Not by :sync, not by a hot swap followed by a close."""
    from tmk.evolve import EvolvingShell, LiveKernel
    from tmk.runtime import NoProposer

    st = U.StateDir(str(tmp_path / "s"))
    fs = U.UserFS()
    fs.set_file("/tmp/a", b"a\n")
    for i in range(40):                                                         # more than the 32 inodes hold
        fs.set_file(f"/tmp/f{i}", b"x\n")
    U.save_userfs(st, fs, L.compute_base_abi_hash(KERNEL_TXT))
    before = pathlib.Path(st.fs_path).read_bytes()
    U.refresh_code_dir(st, BUILD, os.path.join(ROOT, "kernel"))
    es = EvolvingShell(LiveKernel(st.kernel_dir, st.code_dir), NoProposer(), str(tmp_path / "log"), workers=0, state_dir=st, base_dir=BUILD)
    assert es.sh.mounted["errors"]
    with pytest.raises(RuntimeError, match="not saved"):
        es.sync()
    old = es.sh
    es.hot_swap()
    assert es.sh is not old and es.sh.mounted["errors"]
    with pytest.raises(RuntimeError, match="not saved"):
        es.sync()
    es.close()
    assert pathlib.Path(st.fs_path).read_bytes() == before


@needs_engine
def test_the_console_saves_every_line_and_outlives_the_token_limit(tmp_path):
    from tmk.console import Console

    logs = []
    con = Console(_opts(tmp_path / "s"), logs.append)
    assert str(tmp_path / "s") in con.banner()
    con.run("echo one > /tmp/a")
    con.run("echo two > /tmp/b")
    assert U.read_saved(con.state).files() == {"/tmp/a": b"one\n", "/tmp/b": b"two\n"}
    assert len(con.state.slot_files(U.FS_NAME)) <= 1                            # one slot per session, not one per line
    long = "echo " + "x" * 60 + ">/f;cat" + " /f" * 8 + ">/g;cat /g /g>/f;" + ("cat" + " /f" * 11 + ";") * 9
    for _ in range(8):                                                          # about 11M tokens each; the engine ends at 50M
        if con.live_shell.halted is None:
            con.run(long)
    assert con.live_shell.halted is not None
    assert "one" in con.run("cat /tmp/a")["stdout"] and any("token limit" in m for m in logs)
    con.close()
    assert U.read_saved(con.state).files()["/tmp/b"] == b"two\n"
