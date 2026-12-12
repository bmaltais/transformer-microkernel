"""Phase 3.5: in-weights POST, C++ watchdog (abort + atomic KV rollback), zero-oracle gate, empty-session wfs nit."""
import os
import shutil
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import splice as S  # noqa: E402
from tmk.evolve import EvolvingShell, LiveKernel, make_proposer  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, ksyms_path  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.selfcheck import POST_EXPECT, POST_LINE, post_ok, post_source_expect  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def live_copy():
    tmp = tempfile.mkdtemp(prefix="tmk_t35_")
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    for e in ("txt", "bin", "ksyms.json", "wasm"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), out)
    shutil.copy(os.path.join(BUILD, "allocation.yaml"), out)
    shutil.copytree(os.path.join(os.path.dirname(BUILD), "kernel"), os.path.join(tmp, "kernel"))
    return LiveKernel(os.path.join(tmp, "kernel"), out), tmp


LOOP = [".tool spin", "top:", "br top"]


def _splice_raw(sh, live, lines, gen):
    """Low-level live splice of a tas-like tool body WITHOUT any gate (to get a looping tool into the engine)."""
    from tmk.tas import frame_program

    prog = S.read_program(live.path("txt"))
    ks = __import__("json").load(open(ksyms_path(live.path("txt"))))
    fr = {"name": "spin", "ins": [("br", (1 << 32) - 1, None)]}
    new = frame_program(prog, ks, fr)
    edits = S.splice_rows(prog, new)
    d = tempfile.mkdtemp(prefix="tmk_t35_sp_")
    lay = S.apply_offline(live.path("bin"), os.path.join(d, "m.bin"), os.path.join(live.out_dir, "allocation.yaml"), edits)
    return sh.splice(S.write_record(os.path.join(d, "r.splice"), lay, edits, prog, new, gen=gen))


def test_post_builtin_checksum_matches_python_port():
    assert post_source_expect() == POST_EXPECT
    with LiveShell() as sh:
        st = sh.run("post")
        assert strip_echo(st["stdout"]) == POST_LINE and post_ok(st["stdout"])


def test_watchdog_aborts_infinite_loop_and_restores_state_exactly():
    live, tmp = live_copy()
    a = LiveShell(live.path("bin"), live.path("txt"))
    a.run("mkdir /w")
    a.run("echo keep > /w/f")
    r = _splice_raw(a, live, LOOP, 1)
    assert r["ok"], r
    ctx = a.steps[-1]["context_tokens"]
    st = a.run("spin", max_tokens=200_000)                       # token budget
    assert st["aborted"] == "max_tokens" and st["context_tokens"] == ctx
    st = a.run("spin", timeout_ms=1500)                          # wall-time budget
    assert st["aborted"] == "timeout" and st["context_tokens"] == ctx
    assert a.rollback()["ok"]                                    # atomic: splice rolled back too
    out = [strip_echo(a.run(x)["stdout"]) for x in ("cat /w/f", "pwd")]
    assert out == ["keep\n", "/\n"] and a.history == ["mkdir /w", "echo keep > /w/f", "cat /w/f", "pwd"]
    ta = a.close()["tokens"]
    b = LiveShell(live.path("bin"), live.path("txt"))            # same lines, no loop/abort ever happened
    for ln in ("mkdir /w", "echo keep > /w/f", "cat /w/f", "pwd"):
        b.run(ln)
    assert b.close()["tokens"] == ta                            # bit-identical token trace: the abort left no trace


def test_post_failure_after_live_splice_rolls_back_atomically(monkeypatch):
    import tmk.selfcheck as SC

    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.run("echo z > /tmp/z")
    ok = sh.splice_tool("hi", "hi\n")
    assert ok["pass"] and ok["post"]["ok"], ok
    monkeypatch.setattr(SC, "POST_LINE", "POST OK ffff\n")      # simulate a precision/splice defect
    bad = sh.splice_tool("yo", "yo\n")
    assert not bad["pass"] and "POST" in bad["reason"] and bad["rollback"]["ok"]
    assert live.generation == 1                                  # artifacts untouched
    assert "command not found" in strip_echo(sh.run("yo")["stdout"])
    assert strip_echo(sh.run("hi")["stdout"]) == "hi\n" and strip_echo(sh.run("cat /tmp/z")["stdout"]) == "z\n"
    sh.close()


def test_zero_oracle_grow_without_wasmtime(monkeypatch):
    import glob

    import tmk.kernel as K

    def boom(*a, **k):
        raise AssertionError("oracle used")
    monkeypatch.setattr(K, "wasmtime_stdout", boom)
    monkeypatch.setattr(K, "reference_trace", boom)
    monkeypatch.setitem(sys.modules, "wasmtime", None)          # import wasmtime -> ImportError
    live, tmp = live_copy()
    cache = os.path.join(tmp, "milp")
    os.makedirs(cache)
    for f in glob.glob(os.path.join(BUILD, "milp_template-*.pkl")):
        shutil.copy(f, cache)
    monkeypatch.setenv("TMK_MILP_CACHE", cache)
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9, cooldown=0)
    sh.run("echo hello there > /tmp/f")
    st = sh.run("rev /tmp/f")
    assert st.get("rerun") and strip_echo(st["stdout"]) == "ereht olleh\n"
    rec = sh.optimize("rev")
    assert rec["pass"] and rec["oracle"] == "self" and rec["bench_tokens_after"] < rec["bench_tokens_before"], rec
    sh.close()
    loop = EvolvingShell(live, make_proposer("loop"), os.path.join(tmp, "evo2.jsonl"), hot_threshold=10**9, cooldown=0,
                         gate_max_gen=300_000)
    rec = loop.ev.attempt("grow", "uniq")
    assert not rec["pass"] and "watchdog" in rec["reason"], rec
    loop.close()


def test_empty_session_keeps_preexisting_wfs_files():
    from tmk.session import SessionStore

    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.run("echo w > /tmp/pw")
    assert sh.run("persist /tmp/pw")["persist"][0]["pass"]
    sh.close()
    fresh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9,
                          session=SessionStore(os.path.join(tmp, "new_session")))
    assert fresh.restored["wfs_clear_tokens"] == 0
    assert strip_echo(fresh.run("cat /tmp/pw")["stdout"]) == "w\n"
    fresh.close()
