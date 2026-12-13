"""tmk.runtime.Runtime: the live weights of the cockpit, in the state dir of Milestone 2 (cancel, files, grown tools, the
write-ahead lines, the refresh). Real engines (about 2 GB each); the unmarked tests share one Runtime."""
import os
import signal
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import layers as L  # noqa: E402
from tmk import runtime as RT  # noqa: E402
from tmk import userfs as U  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, ROOT  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.runtime import Runtime, StateLocked, write_cmds  # noqa: E402
from tmk.shell import LiveShell  # noqa: E402
from tmk.userfs import Pending  # noqa: E402
from tmk.store import open_store  # noqa: E402

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"),
              pytest.mark.xdist_group("runtime")]   # the tests share one live session, in order: one worker

LONG = "ls /;" * 40   # about a million tokens: seconds of engine time, so a cancel always lands inside it


def _inputs():
    """What a Runtime must never write to: the base build and the kernel sources."""
    names = ("microkernel.txt", "microkernel.bin", "microkernel.ksyms.json", "microkernel.wasm", "allocation.yaml")
    files = [os.path.join(BUILD, n) for n in names]
    for d, _, names in os.walk(os.path.join(ROOT, "kernel")):
        files += [os.path.join(d, n) for n in names]
    return {f: (os.stat(f).st_size, os.stat(f).st_mtime_ns) for f in sorted(files)}


@pytest.fixture(scope="module", autouse=True)
def inputs_untouched():
    before = _inputs()
    yield
    assert _inputs() == before, "a Runtime wrote to build-out/ or kernel/"


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    return str(tmp_path_factory.mktemp("tmk_state"))


@pytest.fixture(scope="module")
def rt(state):
    r = Runtime(state)
    yield r
    r.close()


def _pending(r):
    """The lines the write-ahead file would re-run on the state the Runtime was opened or last synced on."""
    return Pending(r.state.pending_path).lines(r._tag)[0]


def _crash(r):
    """What a kill -9 leaves: the engine gone, the lock dropped, nothing saved."""
    r._closed = True
    r.shell.sh.kill()
    r._release()


def _running(r, cmd):
    """Start r.run(cmd) on a thread; returns (thread, result dict) once the Runtime reports it busy."""
    out = {}
    t = threading.Thread(target=lambda: out.update(r.run(cmd)))
    t.start()
    for _ in range(500):
        if r.stats()["busy"]:
            return t, out
        time.sleep(0.002)
    raise AssertionError("run never started")


def test_write_cmds_quote_pack_and_refuse():
    cmds = write_cmds("/tmp/x", 'a "q" \\ b\n\nlast')
    assert cmds == ['echo "a \\"q\\" \\\\ b" > /tmp/x;echo "" >> /tmp/x;echo "last" >> /tmp/x']
    many = write_cmds("/tmp/x", "\n".join("line %02d of the file" % i for i in range(30)))
    assert len(many) > 1 and all(len(c) <= 511 for c in many) and many[0].startswith("echo") and ">>" not in many[0].split(";")[0]
    for text, why in (("é", "printable ASCII"), ("x" * 600, "cannot be split"), ("\n".join(["a" * 100] * 11), "do not fit"),
                      ("", "nothing")):
        with pytest.raises(ValueError, match=why):
            write_cmds("/tmp/x", text)
    with pytest.raises(ValueError, match="path"):
        write_cmds("/tmp/a b", "x")


def test_run_files_details_paths(rt, state):
    assert rt.run("mkdir /home/u")["text"] == "" and rt.run("cd /home/u")["text"] == ""
    rt.write_file("a.txt", "hello\n\tworld\n")
    r = rt.run("cat a.txt")
    assert r["text"] == "hello\n\tworld\n" and r["missing"] == [] and r["aborted"] is None and r["tokens"] > 0
    rt.run("mkdir sub")
    rt.write_file("sub/b.c", "int b() { return 0; }")
    assert rt.details(".") == [{"name": "a.txt", "type": "file", "size": 13}, {"name": "sub", "type": "dir", "size": 0}]
    assert rt.details("/home/u/sub") == [{"name": "b.c", "type": "file", "size": 22}]
    assert rt.details("sub/b.c") == [{"name": "b.c", "type": "file", "size": 22}]
    assert rt.details("/home") == [{"name": "u", "type": "dir", "size": 0}]
    with pytest.raises(FileNotFoundError):
        rt.details("/nope")
    assert rt.paths("") == ["a.txt", "sub/"] and rt.paths("s") == ["sub/"] and rt.paths("sub/") == ["sub/b.c"]
    assert rt.paths("/h") == ["/home/"] and rt.paths("../u") == ["../u/"] and rt.paths("/home/u/zz") == []
    # an unknown command is reported, never grown (that would need clang), and the line is not kept for a replay
    miss = rt.run("frobnicate now")
    assert miss["missing"] == ["frobnicate"] and "not found" in miss["text"] and "frobnicate now" not in _pending(rt)
    assert _pending(rt)[:2] == ["mkdir /home/u", "cd /home/u"] and "cat a.txt" not in _pending(rt)
    assert {"ls", "tc", "tas", "persist"} <= rt.commands() and rt.tools() == set()
    with pytest.raises(ValueError, match="cuts the rest"):   # the kernel would silently truncate it
        rt.run("echo " + "x" * 520)
    with pytest.raises(ValueError, match="do not fit"):
        rt.write_file("big", "x" * 1100)
    with pytest.raises(ValueError, match="cannot write"):
        rt.write_file("/nodir/f", "x")
    assert rt.run("pwd")["text"] == "/home/u\n"
    s = rt.stats()
    assert s["context_tokens"] > 0 and s["instructions"] > 10_000 and s["tools"] == 0 and s["tok_s"] > 0 and s["weights_mb"] > 50


def test_odd_names_are_listed_and_a_scan_stays_bounded(rt):
    """A name with a space used to send the directory scan round in circles (`ls / x` lists `/` again)."""
    assert rt.run('mkdir " x";mkdir "q\\"uote";echo hi > "a b"')["text"] == ""
    got = {d["name"]: d for d in rt.details(".")}
    assert {" x", 'q"uote', "a b"} <= set(got) and got["a b"]["size"] == 3 and got[" x"]["type"] == "dir"
    assert " x/" in rt.paths("") and rt.details("/home/u/ x") == [] and rt.details("a b")[0]["size"] == 3
    assert rt.run('rm " x";rm "q\\"uote";rm "a b"')["text"] == ""


def test_state_dir_is_locked(rt, state):
    with pytest.raises(StateLocked):
        Runtime(state)


def test_cancel_rolls_back_and_the_next_command_works(rt):
    assert rt.cancel() is False                       # idle: harmless
    before = rt.stats()["context_tokens"]
    t, out = _running(rt, "mkdir /tmp/c1;" + LONG)
    time.sleep(0.4)
    assert rt.cancel() is True
    t.join(30)
    assert out["aborted"] == "cancelled" and out["tokens"] == 0
    assert rt.stats()["context_tokens"] == before     # the turn is gone from the context ...
    assert rt.run("ls /tmp")["text"] == ""            # ... and so is its mkdir
    assert not any("c1" in ln for ln in _pending(rt))
    # the cancel lands before the engine has armed the line: it must still abort that line, and only that one
    t, out = _running(rt, "mkdir /tmp/c2;" + LONG)
    assert rt.cancel() is True
    t.join(30)
    assert out["aborted"] == "cancelled"
    after = rt.run("mkdir /tmp/c3;ls /tmp")
    assert after["aborted"] is None and after["text"] == "c3/\n"     # a stale cancel does not hit the next line
    rt.run("rm /tmp/c3")


def test_a_cancel_keeps_going_until_the_operation_ends():
    """A cancel that lands as one turn of a build ends must still stop the next turn: it is sent until the operation is over."""
    class Sh:
        calls = 0

        def cancel(self):
            Sh.calls += 1
            return True

    r = Runtime.__new__(Runtime)
    r._st, r._op_id, r._busy, r._cancellable = threading.Lock(), 7, "build", True
    r.shell = type("S", (), {"sh": Sh()})()
    t = threading.Thread(target=r._cancel_until_taken, args=(7,))
    t.start()
    time.sleep(0.2)
    assert t.is_alive() and Sh.calls >= 5                     # the first send did not end it
    with r._st:
        r._cancellable = False                                 # between two turns: nothing to cancel, still waiting
    calls = Sh.calls
    time.sleep(0.1)
    assert t.is_alive() and Sh.calls == calls
    with r._st:
        r._cancellable = True
    time.sleep(0.1)
    assert Sh.calls > calls                                    # the next turn is cancelled
    with r._st:
        r._busy = None
    t.join(2)
    assert not t.is_alive()


def test_stats_and_paths_answer_while_a_turn_runs(rt):
    t, out = _running(rt, LONG)
    t0 = time.time()
    s, p, c = rt.stats(), rt.paths(""), rt.commands()
    assert time.time() - t0 < 0.1 and s["busy"] == "run" and p == ["a.txt", "sub/"] and "ls" in c
    rt.cancel()
    t.join(30)


def test_build_failures_leave_nothing_behind(rt):
    replay = _pending(rt)
    r = rt.build("bad", 'int bad() {\n  puts(\n}\n')
    assert (r["ok"], r["stage"]) == (False, "tc") and r["error"].startswith("tc: line")
    for name, why in (("ls", "already a command"), ("has space", "tool name"), ("x" * 16, "tool name")):
        r = rt.build(name, "int f() { return 0; }")
        assert r["stage"] == "name" and why in r["error"]
    assert rt.build("wide", "int wide() {\n" + "  " + "x" * 520 + "\n}")["stage"] == "write"
    # a cancel in the middle of a build: aborted, nothing changed
    src = "int ar() {\n  int a = 7, b = 3;\n  puti(a + b * 2 - (a - b) / 2); putc(' ');\n  puti(-a % b); print(\" \");\n  return 0;\n}"
    out = {}
    th = threading.Thread(target=lambda: out.update(rt.build("ar", src)))
    th.start()
    while not rt.stats()["busy"]:
        time.sleep(0.002)
    time.sleep(0.3)
    rt.cancel()
    th.join(60)
    assert out["ok"] is False and out["aborted"] == "cancelled", out
    assert rt.run("ls /tmp")["text"] == "" and _pending(rt) == replay
    assert rt.run("pwd")["text"] == "/home/u\n"       # the user's cwd never moved
    assert "ar" not in rt.commands() and rt.stats()["tools"] == 0


def test_a_long_context_refreshes_the_session(rt, monkeypatch):
    before = rt.stats()["context_tokens"]
    assert _pending(rt) and not os.path.exists(rt.state.fs_path)
    monkeypatch.setattr(RT, "REFRESH_TOKENS", 0)
    t0 = time.time()
    assert rt.run("cat a.txt;pwd")["text"] == "hello\n\tworld\n/home/u\n"      # the line runs on the reopened session
    swap = time.time() - t0
    s = rt.stats()
    assert s["refreshes"] == 1 and s["context_tokens"] < before
    fs = U.load_userfs(rt.state)[0]                                # the refresh synced: the files are saved, nothing is pending
    assert fs.files()["/home/u/a.txt"] == b"hello\n\tworld\n" and fs.cwd == "/home/u" and not _pending(rt)
    assert sorted(rt.paths("")) == ["a.txt", "sub/"]
    monkeypatch.undo()                                             # the limits count from the open: a big mount is not "grown"
    rt.run("pwd")
    assert rt.stats()["refreshes"] == 1
    print(f"refresh: {swap:.1f}s, context {before} -> {s['context_tokens']}")


def test_a_runaway_turn_stops_before_it_fills_the_memory(rt, monkeypatch):
    monkeypatch.setattr(RT, "HARD_TOKENS", rt._ctx - rt._base_ctx + 200_000)
    monkeypatch.setattr(RT, "REFRESH_TOKENS", 10**9)
    assert rt.run(LONG)["aborted"] == "max_tokens"
    assert rt.run("pwd")["text"].strip() == rt._cwd and rt.stats()["refreshes"] == 1


def test_a_dead_engine_is_replaced_and_the_session_comes_back(rt):
    rt.run("echo kept > /tmp/kept")                       # synced by the refresh above? no: this line is pending
    rt.shell.sh.p.kill()
    rt.shell.sh.p.wait(10)
    assert rt.run("cat /tmp/kept")["text"] == "kept\n"   # the new engine mounted user-fs.tmk and re-ran the pending lines
    assert rt.run("pwd")["text"] == "/home/u\n" and any("restored" in n for n in rt.notes)
    rt.run("rm /tmp/kept")


def test_ctrl_c_reaches_the_engine_but_the_session_is_still_saved(tmp_path):
    r = Runtime(str(tmp_path))
    r.run("echo kept > /tmp/k")
    r.shell.sh.p.send_signal(signal.SIGINT)
    r.close()
    assert U.load_userfs(r.state)[0].files()["/tmp/k"] == b"kept\n" and not _pending(r)


def test_an_interrupted_line_is_never_saved_as_file_contents(tmp_path, monkeypatch):
    sh = LiveShell(state_dir=str(tmp_path))
    real = sh._read_until_wait
    monkeypatch.setattr(sh, "_read_until_wait", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        sh.run("ls /")
    monkeypatch.setattr(sh, "_read_until_wait", real)
    assert sh.close() == {} and sh.p.poll() is not None and not os.path.exists(sh.state.fs_path)


def test_a_line_that_kills_the_engine_does_not_block_every_start(tmp_path, monkeypatch):
    st = U.StateDir(str(tmp_path))
    U.Pending(st.pending_path).add(U.UserFS().tag(), "echo poison")
    real = Runtime._raw

    def raw(self, sh, line):
        if line == "echo poison":
            raise RuntimeError("engine exited")
        return real(self, sh, line)
    monkeypatch.setattr(Runtime, "_raw", raw)
    with Runtime(str(tmp_path)) as r:
        assert r.run("echo ok")["text"] == "ok\n" and any("stopped the engine" in n for n in r.notes)
    assert "poison" in open(st.pending_path + ".failed").read() and not os.path.exists(st.pending_path)


def test_cancel_is_bit_exact(tmp_path):
    """A cancelled line leaves the session exactly where it was: same token trace as a session that never saw it."""
    lines = ["mkdir /home/u", "cd /home/u", "echo hi > f", "cat f"]
    r = Runtime(str(tmp_path))
    r.run(lines[0])
    r.run(lines[1])
    t, out = _running(r, LONG)
    time.sleep(0.3)
    r.cancel()
    t.join(30)
    assert out["aborted"] == "cancelled"
    r.run(lines[2])
    assert r.run(lines[3])["text"] == "hi\n"
    got = r.close()["tokens"]
    ref = LiveShell(checkpoint="")
    for ln in lines:
        ref.run(ln)
    assert got == ref.close()["tokens"]


def test_close_after_the_engine_was_killed(tmp_path):
    """Ctrl+C in a terminal reaches the engine too: closing must still save, release the lock and not raise."""
    r = Runtime(str(tmp_path / "s"))
    r.shell.sh.p.kill()
    r.shell.sh.p.wait(10)
    assert r.close() == {} and r.close() == {}
    os.close(r._acquire())


def test_pending_lines_are_replayed_once_only_on_the_state_they_ran_on(tmp_path):
    p = Pending(str(tmp_path / "pending.json"))
    assert p.lines("t1") == ([], 0)
    p.add("t1", "mkdir /a")
    p.add("t1", 'echo "x y" >> /a/f')
    with open(p.path, "a") as f:
        f.write('\n"torn')                                   # a kill in the middle of an append
    p.add("t1", "rm /a/f")                                    # ... costs only that line
    assert p.lines("t1") == (["mkdir /a", 'echo "x y" >> /a/f', "rm /a/f"], 0)
    assert p.lines("t2") == ([], 3)                           # user-fs.tmk was written by a sync that died before the clear
    p.clear()
    p.clear()
    assert p.lines("t1") == ([], 0)


@pytest.mark.slow
def test_parked_files_documents_and_a_crash_between_write_and_clear(tmp_path, monkeypatch):
    """Over the mount budget the small files mount and the rest is parked, not refused; sync keeps parked files and the
    cockpit's documents; a crash after the write of user-fs.tmk never replays a line twice."""
    monkeypatch.setattr(U, "MOUNT_BYTE_BUDGET", 330)
    st = U.StateDir(str(tmp_path / "s"))
    fs = U.UserFS(cwd="/home/u")
    for d in ("/home", "/home/u"):
        fs.set_dir(d)
    big = ("big line of text " * 3 + "\n").encode() * 4
    fs.set_file("/home/u/log", b"0\n")
    fs.set_file("/home/u/big1", big)
    fs.set_file("/home/u/big2", big + b"x\n")
    U.save_userfs(st, fs, L.compute_base_abi_hash(os.path.join(BUILD, "microkernel.txt")))
    docs = open_store(st)
    docs.put("/ui/pin.json", b"{}")
    docs.put("/sys/history.json", b"[]")
    assert U.load_userfs(st)[0].files() == fs.files()         # a document write leaves the files alone

    r = Runtime(st.path)
    t0 = time.time()
    assert r.shell.sh.mounted["parked"] == ["/home/u/big1", "/home/u/big2"] and not r.shell.sh.mounted["errors"]
    assert any("too big" in n and "/home/u/big1" in n for n in r.notes)
    assert r.run("cat log")["text"] == "0\n" and r.run("cat big1")["missing"] == [] and "big1" in r.run("cat big1")["text"]
    r.run("echo 1 >> log")
    r.run("mkdir /home/u/d")
    boot = time.time() - t0
    _crash(r)

    r = Runtime(st.path)                                      # the pending lines run again on the saved files
    assert r.run("cat log")["text"] == "0\n1\n" and any("run again" in n for n in r.notes)
    r.shell.sh.sync()                                         # user-fs.tmk written ... and the process dies before the clear
    assert os.path.exists(st.pending_path)
    saved = U.load_userfs(st)[0]
    assert saved.files()["/home/u/big2"] == big + b"x\n" and "/home/u/d" in saved.entries and saved.docs["/ui/pin.json"] == b"{}"
    _crash(r)

    r = Runtime(st.path)
    assert r.run("cat log")["text"] == "0\n1\n" and any("not run again" in n for n in r.notes)   # not "0\n1\n1\n"
    assert not os.path.exists(st.pending_path)
    r.run("echo 2 >> log")
    r.run("echo live > big1")                                 # a live file of a parked path wins over the parked one
    t0 = time.time()
    r.close()                                                 # pending lines: synced on close
    close = time.time() - t0
    saved = U.load_userfs(st)[0]
    assert saved.files()["/home/u/log"] == b"0\n1\n2\n" and saved.files()["/home/u/big1"] == b"live\n"
    assert saved.files()["/home/u/big2"] == big + b"x\n" and not os.path.exists(st.pending_path)
    assert docs.get("/ui/pin.json") == b"{}" and docs.list("/") == ["/sys/history.json", "/ui/pin.json"]
    print(f"open+2 lines (parked mount): {boot:.1f}s, close with pending lines: {close:.1f}s")


@pytest.mark.slow
def test_grown_tool_survives_restart_a_rebuilt_base_and_an_interrupted_splice(rt, state, monkeypatch):
    r = rt.build("hi", 'int hi() {\n  puts("hi");\n  return 0;\n}')
    assert r["ok"] and r["stage"] == "done" and r["post"]["ok"], r
    assert rt.run("hi")["text"] == "hi\n" and "hi" in rt.commands() and rt.tools() == {"hi"} and rt.stats()["tools"] == 1
    assert rt.run("pwd")["text"] == "/home/u\n" and rt.run("ls /tmp")["text"] == ""      # cwd kept, scratch files gone
    assert not any("_b" in ln for ln in _pending(rt)) and not os.path.exists(rt.state.marker)
    again = rt.build("hi", 'int hi() {\n  puts("v2");\n  return 0;\n}')
    assert again["stage"] == "name" and "another name" in again["error"]
    rt.close()
    rt.close()                                          # idempotent
    with pytest.raises(RuntimeError, match="closed"):
        rt.run("pwd")

    t0 = time.time()
    r2 = Runtime(state)                                 # same weights: files, cwd and the tool come back
    boot = time.time() - t0
    assert r2.run("hi")["text"] == "hi\n" and r2.run("cat a.txt")["text"] == "hello\n\tworld\n" and r2.run("pwd")["text"] == "/home/u\n"
    assert r2.tools() == {"hi"} and not r2.notes
    r2.close()

    sd = r2.state                                       # pretend build-out/ was rebuilt: user-code.tmk was built against another ROM
    L.write_layer(sd.code_path, L.LayerType.USER_CODE, b'{"tools": []}', b"\x11" * 32)
    r3 = Runtime(state)
    assert any("base kernel changed" in n for n in r3.notes) and r3.run("hi")["text"] == "hi\n"
    r3.close()

    open(sd.marker, "w").close()                        # a kill between the replaced files of code/
    r4 = Runtime(state)
    assert any("cut off" in n for n in r4.notes) and r4.run("hi")["text"] == "hi\n" and not os.path.exists(sd.marker)
    r4.close()

    L.write_layer(sd.code_path, L.LayerType.USER_CODE, b'{"tools": []}', b"\x11" * 32)
    monkeypatch.setattr("tmk.evolve.resplice_live", lambda live: (_ for _ in ()).throw(RuntimeError("boom")))
    r5 = Runtime(state)                                 # re-splicing fails: reported, the journal stays in slots/, the engine starts
    assert any("hi could not be moved" in n and "boom" in n for n in r5.notes) and "hi" not in r5.tools()
    assert sd.slot_files("ext_tools.json") and r5.run("cat a.txt")["text"] == "hello\n\tworld\n"
    r5.close()
    print(f"reopen with a grown tool: {boot:.1f}s")
