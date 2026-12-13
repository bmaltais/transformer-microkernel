"""tmk.runtime.Runtime: the live weights of the cockpit (cancel, files, grown tools that survive a restart).
Real engines (about 2 GB each); the unmarked tests share one Runtime."""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import runtime as RT  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, ROOT  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.runtime import Runtime, StateLocked, write_cmds  # noqa: E402
from tmk.shell import LiveShell  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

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


def _edit(path, old, new):
    text = open(path).read()
    assert old in text
    with open(path, "w") as f:
        f.write(text.replace(old, new))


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
    # an unknown command is reported, never grown (that would need clang), and the line is not replayed
    miss = rt.run("frobnicate now")
    assert miss["missing"] == ["frobnicate"] and "not found" in miss["text"] and "frobnicate now" not in rt.store.replay
    assert {"ls", "tc", "tas", "persist"} <= rt.commands()
    with pytest.raises(ValueError, match="do not fit"):
        rt.write_file("big", "x" * 1100)
    with pytest.raises(ValueError, match="cannot write"):
        rt.write_file("/nodir/f", "x")
    assert rt.run("pwd")["text"] == "/home/u\n"
    s = rt.stats()
    assert s["context_tokens"] > 0 and s["instructions"] > 10_000 and s["tools"] == 0 and s["tok_s"] > 0 and s["weights_mb"] > 50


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
    assert not any("c1" in ln for ln in rt.store.replay)
    # the cancel lands before the engine has armed the line: it must still abort that line, and only that one
    t, out = _running(rt, "mkdir /tmp/c2;" + LONG)
    assert rt.cancel() is True
    t.join(30)
    assert out["aborted"] == "cancelled"
    after = rt.run("mkdir /tmp/c3;ls /tmp")
    assert after["aborted"] is None and after["text"] == "c3/\n"     # a stale cancel does not hit the next line
    rt.run("rm /tmp/c3")


def test_stats_and_paths_answer_while_a_turn_runs(rt):
    t, out = _running(rt, LONG)
    t0 = time.time()
    s, p, c = rt.stats(), rt.paths(""), rt.commands()
    assert time.time() - t0 < 0.1 and s["busy"] == "run" and p == ["a.txt", "sub/"] and "ls" in c
    rt.cancel()
    t.join(30)


def test_build_failures_leave_nothing_behind(rt):
    replay = rt.store.replay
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
    assert rt.run("ls /tmp")["text"] == "" and rt.store.replay == replay
    assert rt.run("pwd")["text"] == "/home/u\n"       # the user's cwd never moved
    assert "ar" not in rt.commands() and rt.stats()["tools"] == 0


def test_a_long_context_refreshes_the_session(rt, monkeypatch):
    before = rt.stats()["context_tokens"]
    monkeypatch.setattr(RT, "REFRESH_TOKENS", 0)
    monkeypatch.setattr(RT, "REFRESH_MARGIN", 0)
    t0 = time.time()
    assert rt.run("cat a.txt;pwd")["text"] == "hello\n\tworld\n/home/u\n"      # the line runs on the rebooted session, state replayed
    swap = time.time() - t0
    s = rt.stats()
    assert s["refreshes"] == 1 and s["context_tokens"] < before
    print(f"refresh: {swap:.1f}s, context {before} -> {s['context_tokens']}")


def test_a_runaway_turn_stops_before_the_kernel_misreads(rt, monkeypatch):
    monkeypatch.setattr(RT, "HARD_TOKENS", rt._ctx + 200_000)
    monkeypatch.setattr(RT, "REFRESH_TOKENS", 10**9)
    assert rt.run(LONG)["aborted"] == "max_tokens"
    assert rt.run("pwd")["text"].strip() == rt._cwd


def test_a_dead_engine_is_replaced_and_the_session_comes_back(rt):
    rt.run("echo kept > /tmp/kept")
    rt.shell.sh.p.kill()
    rt.shell.sh.p.wait(10)
    assert rt.run("cat /tmp/kept")["text"] == "kept\n"
    assert any("restored" in n for n in rt.notes)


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


@pytest.mark.slow
def test_grown_tool_survives_restart_and_a_rebuilt_base(rt, state, monkeypatch):
    replay = rt.store.replay
    r = rt.build("hi", 'int hi() {\n  puts("hi");\n  return 0;\n}')
    assert r["ok"] and r["stage"] == "done" and r["post"]["ok"], r
    assert rt.run("hi")["text"] == "hi\n" and "hi" in rt.commands() and rt.stats()["tools"] == 1
    assert rt.run("pwd")["text"] == "/home/u\n" and rt.run("ls /tmp")["text"] == ""      # cwd kept, scratch files gone
    assert not any("_b" in ln for ln in rt.store.replay)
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
    r2.close()

    info = os.path.join(state, "kernel", "base.json")   # pretend build-out/ was rebuilt: reseed + re-splice the journal
    _edit(info, '"microkernel.txt": "', '"microkernel.txt": "0')
    r3 = Runtime(state)
    assert any("reseeded" in n for n in r3.stats()["notes"]) and r3.run("hi")["text"] == "hi\n"
    r3.close()

    _edit(info, '"microkernel.txt": "', '"microkernel.txt": "1')
    monkeypatch.setattr(RT, "resplice_live", lambda live: (_ for _ in ()).throw(RuntimeError("boom")))
    r4 = Runtime(state)                                 # re-splicing fails: the old copy, and its tools, are kept
    assert any("boom" in n for n in r4.stats()["notes"]) and r4.run("hi")["text"] == "hi\n"
    r4.close()
    print(f"reopen: {boot:.1f}s")
