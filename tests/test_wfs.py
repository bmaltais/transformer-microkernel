"""Phase 3B M7: weight-native files ('persist') - zero-replay live splice, cold-boot survival, overwrite, rebuild."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import dma, splice as S, userfs as U  # noqa: E402
import dma_mount  # noqa: E402
from tmk.evolve import EvolvingShell, LiveKernel, make_proposer  # noqa: E402
from tmk.kernel import BUILD, KERNEL_BIN, input_tokens, ksyms_path, reference_trace  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def live_copy():
    """Isolated LiveKernel (copy of kernel/ + build-out artifacts): splices rewrite its txt/bin."""
    tmp = tempfile.mkdtemp(prefix="tmk_t3b_")
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    for e in ("txt", "bin", "ksyms.json", "wasm"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), out)
    shutil.copy(os.path.join(BUILD, "allocation.yaml"), out)
    shutil.copytree(os.path.join(os.path.dirname(BUILD), "kernel"), os.path.join(tmp, "kernel"))
    return LiveKernel(os.path.join(tmp, "kernel"), out), tmp


def batch(model, program, script):
    tmp = tempfile.mkdtemp(prefix="tmk_t3b_")
    tok, tr = os.path.join(tmp, "a.tok"), os.path.join(tmp, "a.trace")
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens(script)))
    p = subprocess.run([ENGINE, model, "--program", program, tok, tr], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return open(tr).read().split()


LONG = b"".join(b"row %04d of a persisted file over 512 bytes\n" % i for i in range(60))


@pytest.fixture(scope="module")
def wfs():
    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    for ln in ("mkdir /home/u", "cd /home/u", "echo baked into weights > notes.txt", "echo second file > /tmp/two",
               "echo v1 > ver"):
        sh.run(ln)
    p1 = sh.run("persist notes.txt /tmp/two")
    sh.run("persist ver")
    sh.run("echo v2 longer > ver")
    p3 = sh.run("persist ver")
    after = [strip_echo(sh.run(x)["stdout"]) for x in ("pwd", "cat notes.txt")]
    missing = sh.run("persist nope")
    fs = U.UserFS()
    fs.set_file("/tmp/long", LONG)
    dma_mount.mount(sh.sh, fs)                                 # a file over the old 512 bytes, put in through the ramfs tables
    long_rec = sh.run("persist /tmp/long")
    sh.close()
    yield {"live": live, "p1": p1, "p3": p3, "after": after, "missing": missing, "long": long_rec}


@pytest.mark.slow
def test_persist_live_zero_replay(wfs):
    recs = wfs["p1"]["persist"]
    assert len(recs) == 2 and all(r["pass"] and r["live"] and r["replay_tokens"] == 0 for r in recs), recs
    assert "TMKW1 /home/u/notes.txt 19 " in wfs["p1"]["stdout"]
    assert wfs["after"] == ["/home/u\n", "baked into weights\n"]
    assert "no such file" in strip_echo(wfs["missing"]["stdout"]) and wfs["missing"]["persist"] == []


@pytest.mark.slow
def test_cold_boot_reads_files_from_weights(wfs):
    live = wfs["live"]
    sh = LiveShell(live.path("bin"), live.path("txt"))                     # new process, no session file, no replay
    out = [strip_echo(sh.run(x)["stdout"]) for x in ("cat /home/u/notes.txt", "ls /home/u", "cat /tmp/two", "cat /home/u/ver",
                                                     "cat /home/u/notes.txt | wc")]
    sh.close()
    assert out[0] == "baked into weights\n" and out[1] == "notes.txt\nver\n" and out[2] == "second file\n"
    assert out[3] == "v2 longer\n"                                       # later persist of the same path wins
    assert out[4].split()[:3] == ["1", "3", "19"]


@pytest.mark.slow
def test_cold_boot_trace_bit_exact_vs_reference(wfs):
    live = wfs["live"]
    script = "cat /home/u/notes.txt\nls /tmp\n"
    toks = batch(live.path("bin"), live.path("txt"), script)
    _, ref, out = reference_trace(S.to_ref(S.read_program(live.path("txt"))), script)
    assert toks == ref and "baked into weights" in out


@pytest.mark.slow
def test_rebuild_resplices_persisted_files(wfs):
    """Clang-rebuild persistence: re-append the ext_tools.json journal onto a fresh base (what promote() does)."""
    live = wfs["live"]
    out = tempfile.mkdtemp(prefix="tmk_t3b_rb_")
    for e in ("txt", "bin", "ksyms.json"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), out)
    txt, binp = os.path.join(out, "microkernel.txt"), os.path.join(out, "microkernel.bin")
    n = S.resplice_journal(txt, binp, os.path.join(BUILD, "allocation.yaml"), json.load(open(ksyms_path())),
                           os.path.join(live.out_dir, "ext_tools.json"))
    assert n == 5
    toks = batch(binp, txt, "cat /home/u/ver\n")
    _, ref, o = reference_trace(S.to_ref(S.read_program(txt)), "cat /home/u/ver\n")
    assert toks == ref and "v2 longer" in o


@pytest.mark.slow
def test_b1_persisted_append_not_doubled_on_hot_swap_and_rehydrate():
    """B1: '>>' + persist + hot_swap / rehydrate: the boot-time materialization is cleared before the replay."""
    from tmk.session import SessionStore

    live, tmp = live_copy()
    sdir = os.path.join(tmp, "session")
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9, session=SessionStore(sdir))
    sh.run("echo a >> /tmp/f")
    st = sh.run("persist /tmp/f; mkdir /tmp/newdir")            # B3: compound line, frame found mid-line
    assert st["persist"][0]["pass"] and "notes" in st
    sw = sh.hot_swap()
    assert sw["replayed_lines"] >= 2
    assert strip_echo(sh.run("cat /tmp/f")["stdout"]) == "a\n"         # not "a\na\n"
    assert "newdir" in strip_echo(sh.run("ls /tmp")["stdout"])           # the mkdir segment was accounted + replayed
    sh.close()
    sh2 = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9, session=SessionStore(sdir))
    assert strip_echo(sh2.run("cat /tmp/f")["stdout"]) == "a\n"        # rehydrate: no doubling either
    sh2.close()
    cold = LiveShell(live.path("bin"), live.path("txt"))               # cold boot, no replay: file from the weights
    assert strip_echo(cold.run("cat /tmp/f")["stdout"]) == "a\n"
    cold.close()


def test_b3_frame_text_in_a_file_is_not_spliced():
    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.run("echo hi > /tmp/g")
    sh.run("persist /tmp/g > /tmp/frame")                               # redirected: no frame reaches the host
    st = sh.run("cat /tmp/frame")
    assert "TMKW1 /tmp/g" in st["stdout"] and "persist" not in st
    assert not os.path.exists(os.path.join(live.out_dir, "ext_tools.json"))
    sh.close()


@pytest.mark.slow
def test_persisted_file_over_512_bytes_comes_back_at_cold_boot(wfs):
    assert len(LONG) > 2500 and all(r["pass"] for r in wfs["long"]["persist"]), wfs["long"]["persist"]
    live = wfs["live"]
    sh = LiveShell(live.path("bin"), live.path("txt"))
    out = strip_echo(sh.run("cat /tmp/long")["stdout"])
    sh.close()
    assert out == LONG.decode()


@pytest.mark.slow
def test_a_128_kib_file_is_persisted_into_a_live_engine_and_present_after_a_cold_boot():
    """The size part A set (FCAP = 128 KiB): spliced with no replay, and read back from the weights by a brand-new engine."""
    data = b"".join(b"line %06d of a persisted file of 128 KiB\n" % i for i in range(4000))[:131072]
    assert len(data) == 131072
    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    fs = U.UserFS()
    fs.set_file("/tmp/big128k", data)
    assert dma_mount.mount(sh.sh, fs)["via"] == "dma"
    rec = sh.run("persist /tmp/big128k")
    sh.close()
    assert len(rec["persist"]) == 1 and rec["persist"][0]["pass"] and rec["persist"][0]["live"] and rec["persist"][0]["replay_tokens"] == 0, rec["persist"]
    cold = LiveShell(live.path("bin"), live.path("txt"))
    back = dma.dump(cold)
    cold.close()
    shutil.rmtree(tmp, ignore_errors=True)
    assert back is not None and back.files()["/tmp/big128k"] == data
