"""Phase 3.5: in-weights POST, C++ watchdog (abort + atomic KV rollback), zero-oracle gate, empty-session wfs nit."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import splice as S
from tmk.evolve import EvolvingShell, make_proposer
from tmk.kernel import BUILD, KERNEL_BIN, ksyms_path
from tmk.runner import ENGINE
from tmk.selfcheck import post_expected, post_line, post_ok
from tmk.shell import LiveShell, strip_echo

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


LOOP = [".tool spin", "top:", "br top"]


def _splice_raw(sh, live, lines, gen):
    """Low-level live splice of a tas-like tool body WITHOUT any gate (to get a looping tool into the engine)."""
    from tmk.tas import frame_program

    prog = S.read_program(live.path("txt"))
    ks = json.loads(Path(ksyms_path(live.path("txt"))).read_text())
    fr = {"name": "spin", "ins": [("br", (1 << 32) - 1, None)]}
    new = frame_program(prog, ks, fr)
    edits = S.splice_rows(prog, new)
    with tempfile.TemporaryDirectory(prefix="tmk_t35_sp_") as d:
        lay = S.apply_offline(live.path("bin"), os.path.join(d, "m.bin"), os.path.join(live.out_dir, "allocation.yaml"), edits)
        return sh.splice(S.write_record(os.path.join(d, "r.splice"), lay, edits, prog, new, gen=gen))


@pytest.mark.slow
def test_post_builtin_checksum_matches_python_port():
    with LiveShell() as sh:
        st = sh.run("post")
        assert strip_echo(st["stdout"]) == post_line(0) and post_ok(st["stdout"])
        outs = {}
        for seed in (1, 17, 2024, 4095):           # B1: host nonce folded into the checksum
            st = sh.run(f"post {seed:d}")
            assert strip_echo(st["stdout"]) == post_line(seed) and post_ok(st["stdout"], seed), (seed, st["stdout"])
            outs[seed] = post_expected(seed)
        assert len(set(outs.values())) == 4 and not post_ok(st["stdout"], 17)


@pytest.mark.slow
def test_watchdog_aborts_infinite_loop_and_restores_state_exactly(kernel_copy):
    live, _ = kernel_copy
    slow = ("--no-fused",)   # the compiled circuit runs the whole 50M-token session in under a second: no wall-time budget to hit
    a = LiveShell(live.path("bin"), live.path("txt"), extra_args=slow)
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
    b = LiveShell(live.path("bin"), live.path("txt"), extra_args=slow)   # same lines, no loop/abort ever happened
    for ln in ("mkdir /w", "echo keep > /w/f", "cat /w/f", "pwd"):
        b.run(ln)
    assert b.close()["tokens"] == ta                            # bit-identical token trace: the abort left no trace


@pytest.mark.slow
def test_post_failure_after_live_splice_rolls_back_atomically(monkeypatch, kernel_copy):
    import tmk.selfcheck as SC

    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.run("echo z > /tmp/z")
    ok = sh.splice_tool("hi", "hi\n")
    assert ok["pass"] and ok["post"]["ok"], ok
    monkeypatch.setattr(SC, "post_line", lambda seed=0: "POST ffff\n")   # simulate a precision/splice defect
    bad = sh.splice_tool("yo", "yo\n")
    assert not bad["pass"] and "POST" in bad["reason"]                  # the engine gate (POST on the staged weights) catches it
    sh.ev.oracle = "reference"                                           # skip the engine gate: the live POST must catch it
    bad = sh.splice_tool("yo", "yo\n")
    assert not bad["pass"] and "POST" in bad["reason"] and bad["rollback"]["ok"]
    assert live.generation == 1                                  # artifacts untouched
    assert "command not found" in strip_echo(sh.run("yo")["stdout"])
    assert strip_echo(sh.run("hi")["stdout"]) == "hi\n" and strip_echo(sh.run("cat /tmp/z")["stdout"]) == "z\n"
    sh.close()


@pytest.mark.slow
def test_zero_oracle_grow_without_wasmtime(monkeypatch, kernel_copy):
    import glob

    import tmk.kernel as K

    def boom(*a, **k):
        raise AssertionError("oracle used")
    monkeypatch.setattr(K, "wasmtime_stdout", boom)
    monkeypatch.setattr(K, "reference_trace", boom)
    monkeypatch.setitem(sys.modules, "wasmtime", None)          # import wasmtime -> ImportError
    live, tmp = kernel_copy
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


def test_empty_session_keeps_preexisting_wfs_files(kernel_copy):
    from tmk.session import SessionStore

    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.run("echo w > /tmp/pw")
    assert sh.run("persist /tmp/pw")["persist"][0]["pass"]
    sh.close()
    fresh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9,
                          session=SessionStore(os.path.join(tmp, "new_session")))
    assert fresh.restored["wfs_clear_tokens"] == 0
    assert strip_echo(fresh.run("cat /tmp/pw")["stdout"]) == "w\n"
    fresh.close()


@pytest.mark.slow
def test_post_promotion_post_failure_reverts_atomically(monkeypatch, kernel_copy):
    import glob
    import hashlib

    live, tmp = kernel_copy
    cache = os.path.join(tmp, "milp")
    os.makedirs(cache)
    for f in glob.glob(os.path.join(BUILD, "milp_template-*.pkl")):
        shutil.copy(f, cache)
    monkeypatch.setenv("TMK_MILP_CACHE", cache)
    real = EvolvingShell.run_post

    def fail_on_new_engine(self, sh=None):
        if sh is None:
            return real(self)
        return {"ok": False, "why": "forced", "tokens": 0, "seconds": 0.0}
    monkeypatch.setattr(EvolvingShell, "run_post", fail_on_new_engine)
    sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
    before = {e: sha(live.path(e)) for e in ("bin", "txt", "wasm")}
    btxt = Path(os.path.join(live.builtins, "builtins.txt")).read_text()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9, cooldown=0)
    sh.run("echo hello there > /tmp/f")
    st = sh.run("rev /tmp/f")                      # gate passes -> promote -> hot-swap -> live POST fails -> revert
    assert not st.get("rerun") and "command not found" in strip_echo(st["stdout"])
    rec = [n["evolve"] for n in st["notes"] if "evolve" in n][-1]
    assert rec["reverted"] and not rec["pass"] and "post-promotion POST failed" in rec["reason"], rec
    assert {e: sha(live.path(e)) for e in ("bin", "txt", "wasm")} == before
    assert Path(os.path.join(live.builtins, "builtins.txt")).read_text() == btxt
    assert not os.path.exists(os.path.join(live.builtins, "rev.c"))
    assert live.generation == 2 and sh.gen == 2
    assert strip_echo(sh.run("cat /tmp/f")["stdout"]) == "hello there\n"
    sh.close()


@pytest.mark.slow
def test_zero_oracle_splice_gates_run_in_the_engine(monkeypatch, kernel_copy):
    import transformer_vm.wasm.reference as REF

    import tmk.kernel as K

    def boom(*a, **k):
        raise AssertionError("reference oracle used")
    monkeypatch.setattr(K, "reference_trace", boom)
    monkeypatch.setattr(REF, "run", boom)
    monkeypatch.setitem(sys.modules, "wasmtime", None)
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.SPLICE_GATE_TOKENS = 300_000
    r = sh.splice_tool("hi", "hi\n")
    assert r["pass"] and r["oracle"] == "self" and r["post"]["ok"], r
    sh.run("echo w > /tmp/pw")
    p = sh.run("persist /tmp/pw")["persist"][0]
    assert p["pass"] and p["oracle"] == "self", p
    for ln, path in (([".tool spin", "top:", "br top"], "/tmp/s.s"),
                     ([".tool yo", "i32.const 89", "call tmk_putc", "i32.const 10", "call tmk_putc", "i32.const 0", "return"], "/tmp/y.s")):
        sh.run(f'echo "{ln[0]}" > {path}')
        for x in ln[1:]:
            sh.run(f'echo "{x}" >> {path}')
    spin = sh.run("tas /tmp/s.s")["tas"]
    assert not spin["pass"] and "watchdog" in spin["reason"], spin      # non-terminating tool rejected in the engine
    yo = sh.run("tas /tmp/y.s")["tas"]
    assert yo["pass"] and yo["oracle"] == "self", yo
    out = [strip_echo(sh.run(x)["stdout"]) for x in ("hi", "yo", "cat /tmp/pw")]
    assert out == ["hi\n", "Y\n", "w\n"] and "command not found" in strip_echo(sh.run("spin")["stdout"])
    sh.close()


def test_b1_post_is_reserved_nonce_and_hash_pinned(kernel_copy):
    from tmk.evolve import Ledger

    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    for action in ("grow", "optimize"):
        rec = sh.ev.attempt(action, "post")
        assert not rec["pass"] and "reserved" in rec["reason"], rec
    assert "reserved" in sh.splice_tool("post", "POST 19e5\n")["reason"]
    src = [".tool post", "i32.const 0", "return"]
    sh.run(f'echo "{src[0]}" > /tmp/p.s')
    for x in src[1:]:
        sh.run(f'echo "{x}" >> /tmp/p.s')
    st = sh.run("tas /tmp/p.s")
    assert st["tas"]["pass"] is False and "reserved" in st["tas"]["reason"], st.get("tas")
    lg = Ledger(hot_threshold=1)
    lg.record("post", 10**6)
    lg.record("post", 10**6)
    assert "post" not in lg.u and lg.next_task() is None                # never an auto-optimize target
    with open(os.path.join(live.builtins, "post.c"), "a") as f:          # hollowed / modified self-test source
        f.write("/* hollow */\n")
    rec = sh.ev.attempt("grow", "rev")
    assert not rec["pass"] and "post.c hash mismatch" in rec["reason"], rec
    sh.close()


def test_m1_passing_post_is_restored_out_of_the_kv_context(kernel_copy):
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    c0 = sh.run("pwd")["context_tokens"]
    p = sh.run_post()
    assert p["ok"] and p["restored"] and p["tokens"] > 10_000, p
    st = sh.run("pwd")
    assert st["context_tokens"] == c0 + st["generated_tokens"]          # the POST tokens left the engine
    sh.close()


def test_b2_m4_revert_is_generation_keyed_guarded_and_logged(monkeypatch, kernel_copy):
    from tmk.evolve import PostFailure

    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    ev = sh.ev
    with ev.lock:                                   # two promotions: slots keyed by target generation 1 and 2
        ev._backup("rev", "grow"); live.generation = 1
        ev._backup("uniq", "grow"); live.generation = 2
    assert ev.revert(1, 0)[0] is None                # a later promotion sits on top: refused, nothing restored
    assert ev._read_slot(2)["generation"] == 1       # slot describes 1 -> 2 (a chained revert handles 0 -> 2)
    sh.gen = 1
    monkeypatch.setattr(EvolvingShell, "hot_swap", lambda self, skip=(), check_post=False: (_ for _ in ()).throw(PostFailure("forced", 2)))
    notes = sh.poll()                                # background promotion (rec=None) fails its live POST -> revert
    info = notes[0]["post_revert"]
    assert info["reverted"] and info["tool_name"] == "uniq" and live.generation == 3 and sh.gen == 3, info
    assert sh.ledger.u["uniq"].failures == 1        # background revert recorded in the ledger
    assert not os.path.exists(ev._slot(2)) and os.path.exists(ev._slot(1))
    ev.drop_slots(3)                                 # M4 cleanup after a successful swap
    assert not os.path.exists(ev._slot(1))
    live.generation = 4                              # promotion without a slot: poll must not raise
    notes = sh.poll()
    assert notes[0]["post_revert"]["reverted"] is False and sh.gen == 3 and live.generation == 4
    log = [json.loads(x) for x in Path(os.path.join(tmp, "evo.jsonl")).read_text().splitlines()]
    assert [r["action"] for r in log if r["action"] == "revert"] == ["revert", "revert"]
    sh.close()


@pytest.mark.slow
def test_m3_engine_gate_catches_a_ramfs_corrupting_tas_tool(kernel_copy):
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    src = [".tool mk", "call tmk_wbuf", "local.set 1", "local.get 1", "i32.const 47", "i32.store8 0", "local.get 1",
           "i32.const 122", "i32.store8 1", "i32.const 2", "i32.const 0", "call tmk_wfs_open", "drop", "i32.const 0", "return"]
    sh.run(f'echo "{src[0]}" > /tmp/m.s')
    for x in src[1:]:
        sh.run(f'echo "{x}" >> /tmp/m.s')
    st = sh.run("tas /tmp/m.s")
    rec = st["tas"]
    assert rec["pass"] is False and "probe differs" in rec["reason"], rec    # creates /z behind the kernel's back
    assert "command not found" in strip_echo(sh.run("mk")["stdout"]) and "z" not in strip_echo(sh.run("ls /")["stdout"]).split()
    sh.close()


def _tas_tool(sh, name, body):
    sh.run(f'echo ".tool {name}" > /tmp/m.s')
    for x in body:
        sh.run(f'echo "{x}" >> /tmp/m.s')
    return sh.run("tas /tmp/m.s")["tas"]


@pytest.mark.slow
def test_the_engine_gate_still_refuses_a_tool_that_corrupts_kernel_memory_whether_or_not_it_writes_files(kernel_copy):
    """#42: a tool that opens files runs its dry run on a throwaway VFS, and any other change of kernel state is still refused: the first tool
    renames an inode of the ramfs behind the kernel's back (it calls no file function), the second does that and also opens a file."""
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)

    from tmk.kernel import ksyms_path

    itab = json.loads(Path(ksyms_path()).read_text())["data"]["itab"][0]
    poke = [f"i32.const {itab + 40 + 16}", "i32.const 120", "i32.store8 0"]            # the first byte of the name of inode 1 (40 bytes each, name at 16)
    rec = _tas_tool(sh, "poke", [*poke, "i32.const 0", "return"])
    assert rec["pass"] is False and "probe differs" in rec["reason"], rec
    rec = _tas_tool(sh, "pokeopen", ["call tmk_wbuf", "local.set 1", "local.get 1", "i32.const 47", "i32.store8 0", "local.get 1", "i32.const 122",
                                     "i32.store8 1", "local.get 1", "i32.const 0", "i32.store8 2", "local.get 1", "i32.const 1", "call tmk_fopen", "drop",
                                     *poke, "i32.const 0", "return"])
    assert rec["pass"] is False and "probe differs" in rec["reason"], rec
    assert "command not found" in strip_echo(sh.run("poke")["stdout"]) and "tmp/" in strip_echo(sh.run("ls /")["stdout"])
    sh.close()


def _sha_files(live):
    import hashlib

    return {k: hashlib.sha256(open(live.path(k), "rb").read()).hexdigest() for k in ("bin", "txt")}


def test_b2_wedge_chained_revert_restores_to_the_engine_generation(monkeypatch, kernel_copy):
    from tmk.evolve import PostFailure

    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    ev = sh.ev
    gen0 = _sha_files(live)
    bdir = live.builtins
    bt = os.path.join(bdir, "builtins.txt")
    bt0 = Path(bt).read_bytes()                      # generation-0 builtins.txt
    bad1_c, good2_c = os.path.join(bdir, "bad1.c"), os.path.join(bdir, "good2.c")
    assert not os.path.exists(bad1_c) and not os.path.exists(good2_c)
    with ev.lock:                                   # 0 -> 1 (bad) then 1 -> 2 (good), shell still on generation 0
        ev._backup("bad1", "grow"); live.generation = 1   # first grow: creates bad1.c, registers it
        Path(bad1_c).write_text("/* bad1 */\n")
        with open(bt, "ab") as f:
            f.write(b"bad1\n")
        bt1 = Path(bt).read_bytes()
        ev._backup("good2", "grow"); live.generation = 2  # second grow: creates good2.c (only in slot 2), registers it
        Path(good2_c).write_text("/* good2 */\n")
        with open(bt, "ab") as f:
            f.write(b"good2\n")
    slot1, slot2 = ev._read_slot(1)["files"], ev._read_slot(2)["files"]
    assert good2_c not in slot1 and slot2[good2_c] is None   # good2.c is touched only by the second promotion
    assert bad1_c not in slot2 and slot1[bad1_c] is None
    real = EvolvingShell.hot_swap

    def failing(self, skip=(), check_post=False):
        raise PostFailure("forced", self.live.generation)
    monkeypatch.setattr(EvolvingShell, "hot_swap", failing)
    notes = sh.poll()
    info = notes[0]["post_revert"]
    assert info["reverted"] and info["reverted_tools"] == ["good2", "bad1"], info
    assert live.generation == 3 and sh.gen == 3 and _sha_files(live) == gen0     # back to generation-0 files, in sync
    assert sh.ledger.u["bad1"].failures == 1 and sh.ledger.u["good2"].failures == 1
    assert not os.path.exists(ev._slot(1)) and not os.path.exists(ev._slot(2))
    assert not os.path.exists(good2_c)                # file touched only by the second promotion is removed
    assert not os.path.exists(bad1_c)                 # file created by the first promotion is removed
    assert Path(bt).read_bytes() == bt0 != bt1         # builtins.txt back to generation 0 (oldest backup wins)
    monkeypatch.setattr(EvolvingShell, "hot_swap", real)
    assert sh.poll() == []                                                     # no more swaps: not wedged
    assert strip_echo(sh.run("pwd")["stdout"]) == "/\n"
    sp = sh.splice_tool("hi", "hi\n")                                           # splices are not stale any more
    assert sp["pass"] and strip_echo(sh.run("hi")["stdout"]) == "hi\n", sp
    sh.close()


def test_a_splice_whose_fallback_hot_swap_fails_its_post_leaves_no_scratch_dir(monkeypatch, tmp_path, kernel_copy):
    from tmk import evolve
    from tmk.evolve import PostFailure

    live, tmp = kernel_copy
    shared = tmp_path / "shared-tmp"
    shared.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    gen0 = _sha_files(live)
    monkeypatch.setattr(sh.sh, "splice", lambda path: {"ok": False, "error": "forced"})        # the live splice is refused: the fallback hot-swap runs
    monkeypatch.setattr(EvolvingShell, "hot_swap", lambda self, skip=(), check_post=False: (_ for _ in ()).throw(PostFailure("forced", 1)))
    sp = sh.splice_tool("hi", "hi\n")
    assert sp["pass"] is False and "fallback hot-swap POST failed" in sp["reason"], sp
    assert _sha_files(live) == gen0                                               # the pre-splice files are back
    assert list(shared.glob("tmk_splice*")) == []                                 # nothing in the shared tmp
    assert os.listdir(os.path.join(live.out_dir, evolve.SPLICE_SCRATCH)) == []    # and nothing left in the kernel's own folder
    sh.close()


def test_b2_refused_revert_does_not_reswap_on_every_poll(monkeypatch, kernel_copy):
    from tmk.evolve import PostFailure

    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    live.generation = 1                              # promoted, but its rollback slot is missing
    calls = []

    def failing(self, skip=(), check_post=False):
        calls.append(self.live.generation)
        raise PostFailure("forced", self.live.generation)
    monkeypatch.setattr(EvolvingShell, "hot_swap", failing)
    info = sh.poll()[0]["post_revert"]
    assert info["reverted"] is False and sh.gen == 0 and len(calls) == 1, info
    for _ in range(3):
        sh.run("pwd")
        sh.poll()
    assert len(calls) == 1                           # not re-swapped on every command
    live.generation = 2                              # a newer generation is tried again
    sh.poll()
    assert len(calls) == 2
    sh.close()


def test_run_post_with_zero_limits_still_restores(kernel_copy):
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9,
                       post_max_tokens=0, post_timeout_ms=0)
    c0 = sh.run("pwd")["context_tokens"]
    p = sh.run_post()
    assert p["ok"] and p["restored"] and p["why"] == "", p
    st = sh.run("pwd")
    assert st["context_tokens"] == c0 + st["generated_tokens"]
    sh.close()
