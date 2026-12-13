"""Self-growing / self-optimizing loop (offline mock proposer)."""
import hashlib
import json
import os
import glob
import shutil
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.evolve import Evolver, EvolvingShell, Ledger, LiveKernel, make_proposer  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, ROOT  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.shell import strip_echo  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def live_copy(tmp_path, monkeypatch):
    """Isolated live kernel (sources + weights + MILP template cache) so tests never touch the repo."""
    cache = tmp_path / "milp"
    cache.mkdir()
    for f in glob.glob(os.path.join(BUILD, "milp_template-*.pkl")):
        shutil.copy(f, cache)
    monkeypatch.setenv("TMK_MILP_CACHE", str(cache))
    shutil.copytree(os.path.join(ROOT, "kernel"), tmp_path / "kernel")
    os.makedirs(tmp_path / "out")
    for e in ("wasm", "txt", "bin"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), tmp_path / "out" / ("microkernel." + e))
    return LiveKernel(str(tmp_path / "kernel"), str(tmp_path / "out"))


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def read_log(p):
    return [json.loads(x) for x in open(p)]


@pytest.mark.slow
def test_grow_then_optimize(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    log = tmp_path / "evo.jsonl"
    es = EvolvingShell(live, make_proposer("mock"), str(log), hot_threshold=2, cooldown=0)
    es.run("mkdir /tmp/w")
    es.run("cd /tmp/w")
    es.run("echo hello there > f")
    st = es.run("rev f")  # unknown -> grow -> gate -> promote -> hot-swap -> re-run
    assert st.get("rerun") and strip_echo(st["stdout"]) == "ereht olleh\n"
    grow = read_log(log)[0]
    assert grow["action"] == "grow" and grow["pass"] and grow["generation"] == 1
    assert grow["instruction_count"] > 0 and grow["nonzero_weights"] > 0
    assert "rev" in open(os.path.join(live.builtins, "builtins.txt")).read().split()
    assert strip_echo(es.run("pwd")["stdout"]) == "/tmp/w\n"  # state survived the hot-swap
    # hot command -> tighter rewrite -> bit-exact + strictly fewer tokens -> promote
    before = es.run("rev f")
    es.run("rev f")  # 2nd use crosses hot_threshold -> foreground optimize
    opt = [r for r in read_log(log) if r["action"] == "optimize"]
    assert opt and opt[0]["pass"], opt
    for k in ("compile_s", "bake_s", "verify_s", "hotswap_s", "total_s", "instructions", "l2_neurons",
              "nonzero_weights", "sparsity_pct", "bench_tokens_before", "bench_tokens_after", "tok_per_s", "tok_per_s_before"):
        assert k in opt[0], k
    assert opt[0]["token_delta"] < 0 and opt[0]["bench_tokens"] < opt[0]["bench_tokens_live"]
    after = es.run("rev f")
    assert after["stdout"] == before["stdout"]
    assert after["generated_tokens"] < before["generated_tokens"]
    assert "write(1, iobuf, n);" in open(os.path.join(live.builtins, "rev.c")).read()
    es.close()


@pytest.mark.slow
def test_broken_candidate_rejected(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    log = tmp_path / "evo.jsonl"
    snap = {p: sha(p) for p in (live.path("bin"), live.path("txt"), os.path.join(live.builtins, "builtins.txt"))}
    es = EvolvingShell(live, make_proposer("broken"), str(log))
    es.run("echo keep > /tmp/k")
    st = es.run("rev /tmp/k")
    assert "rev: command not found" in st["stdout"] and not st.get("rerun")
    rec = read_log(log)[0]
    # the sabotaged rev wipes the ramfs, so its own cases diverge from the expected output
    assert rec["pass"] is False and rec["reason"].startswith("case 0: expected")
    assert {p: sha(p) for p in snap} == snap  # live weights + manifest untouched
    assert not os.path.exists(os.path.join(live.builtins, "rev.c"))
    assert live.generation == 0
    assert strip_echo(es.run("cat /tmp/k")["stdout"]) == "keep\n"  # existing commands intact
    assert es.ledger.snapshot()["rev"]["failures"] == 1 and es.ledger.snapshot()["rev"]["cooldown_s"] > 0
    es.close()


@pytest.mark.slow
def test_background_workers_race_and_promote(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    log = tmp_path / "evo.jsonl"
    es = EvolvingShell(live, make_proposer("mock"), str(log), workers=2, cooldown=600)
    es.run("echo b > /tmp/q")
    es.run("echo a >> /tmp/q")
    es.run("echo a >> /tmp/q")
    t0 = time.time()
    r1 = es.run("rev /tmp/q")   # both missing: queued, the shell does not block
    r2 = es.run("uniq /tmp/q")
    assert time.time() - t0 < 15
    assert "command not found" in r1["stdout"] and "command not found" in r2["stdout"]
    assert es.pool.wait_idle(900)
    recs = read_log(log)
    passed = [r for r in recs if r["pass"]]
    assert sorted(r["tool_name"] for r in passed) == ["rev", "uniq"]
    assert sorted(r["generation"] for r in passed) == [1, 2] and live.generation == 2
    assert {r["worker"] for r in recs} == {"w0", "w1"} and es.pool.max_active == 2  # raced in parallel
    # losers of the promotion race are logged as stale and retried on the new base
    assert all(r["reason"].startswith("stale") for r in recs if not r["pass"]), [(r["tool_name"], r.get("reason")) for r in recs if not r["pass"]]
    names = open(os.path.join(live.builtins, "builtins.txt")).read().split()
    assert "rev" in names and "uniq" in names
    notes = es.poll()  # atomic swap to generation 2 + re-run of the missing lines
    assert notes[0]["hot_swap"]["generation"] == 2
    reruns = {n["rerun"]["line"]: strip_echo(n["rerun"]["stdout"]) for n in notes if "rerun" in n}
    assert reruns == {"rev /tmp/q": "b\na\na\n", "uniq /tmp/q": "b\na\n"}
    assert strip_echo(es.run("cat /tmp/q")["stdout"]) == "b\na\na\n"  # state preserved across swap
    snap = es.ledger.snapshot()
    assert snap["rev"]["cooldown_s"] > 0 and snap["uniq"]["cooldown_s"] > 0 and not snap["rev"]["missing"]
    assert es.ledger.next_task() is None  # cooldowns stop it from spinning
    es.close()


def test_ledger_priority():
    lg = Ledger(hot_threshold=2, cooldown=0)
    for _ in range(3):
        lg.record("cat", 100)
    for _ in range(2):
        lg.record("wc", 1000)
    lg.record("sort", 0, missing=True)
    assert lg.next_task() == ("grow", "sort")        # missing first
    assert lg.next_task() == ("optimize", "wc")      # then highest times_used * avg_tokens
    lg.finish("wc", "optimize", {"pass": False, "reason": "x"})
    assert lg.next_task() == ("optimize", "cat")     # wc is cooling down after a failure


def _children_with(marker):
    """Live processes whose command line mentions marker (leak check)."""
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if marker.encode() in f.read():
                    out.append(int(pid))
        except OSError:
            pass
    return out


@pytest.mark.slow
def test_non_terminating_candidate_rejected_without_leaks(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tdir))
    log = tmp_path / "evo.jsonl"
    snap = sha(live.path("bin"))
    ev = Evolver(live, make_proposer("loop"), str(log), gate_max_gen=450_000, gate_timeout=300)
    t0 = time.time()
    rec = ev.attempt("grow", "rev")
    assert rec["pass"] is False and rec["reason"].startswith("did not halt"), rec
    assert time.time() - t0 < 300
    assert sha(live.path("bin")) == snap and live.generation == 0
    assert list(tdir.glob("tmk_gate_*")) == [] and list(tdir.glob("tmk_stage_*")) == []
    assert _children_with(str(tdir)) == []
    assert read_log(log)[0]["reason"].startswith("did not halt")


def test_invalid_name_and_min_gain(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tdir))
    ev = Evolver(live, make_proposer("mock"), str(tmp_path / "e.jsonl"))
    for bad in ("../x", "Rev", "a;b", "x" * 17, ""):
        assert ev.attempt("grow", bad)["reason"] == "invalid command name"
    assert list(tdir.iterdir()) == []  # rejected before any temp dir
    for g in (0, 1, -0.1, 1.5):
        with pytest.raises(ValueError):
            Evolver(live, make_proposer("mock"), "x", min_gain=g)
