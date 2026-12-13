"""Issue #8 fast CPU engine: fast_head.h parity with upstream hull2d_cht.h, and live-engine bit-exactness of the
vector-CHT attention + dead-head skip + COW undo-log turn snapshots (armed turn, \x01restore, watchdog abort)."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tmk.kernel import KERNEL_BIN, load_program, reference_trace, session_input  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402

INC = ["-I" + os.path.join(ROOT, "engine"), "-I" + os.path.join(ROOT, "vendor/transformer-vm/transformer_vm/attention")]


@pytest.mark.parametrize("shift,full", [(64, 256), (3, 256), (64, 0), (3, 0)])   # shift 3: forces vector -> multiset
def test_fast_head_parity_vs_hull(tmp_path, shift, full):                         # conversions (also mid-turn); full 0: undo log only
    exe = tmp_path / "parity"
    subprocess.run(["g++", "-O2", "-std=c++17", f"-DFH_MAX_SHIFT={shift}", f"-DFH_FULL_COPY={full}", *INC, "-o", str(exe),
                    os.path.join(ROOT, "tests/fast_head_parity.cpp")], check=True)
    for seed in (1, 2):
        p = subprocess.run([str(exe), str(seed)], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        r = json.loads(p.stdout)
        assert r["fails"] == 0
        if shift == 3:
            assert r["conversions"] > 0


@pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
def test_live_armed_turns_bit_exact():
    """Armed turns committed, restored (\x01restore) and aborted (watchdog) leave the live session exactly where the
    reference interpreter says the surviving lines put it."""
    from tmk.shell import LiveShell

    with LiveShell() as s:
        s.run("mkdir /tmp/a")
        s.set_limit(10_000_000, 0)
        s.run("echo kept > /tmp/a/f")        # armed, committed by the next armed line
        s.run("echo gone > /tmp/a/g")        # armed, then undone
        assert s.restore()["ok"]
        s.history.pop()
        s.set_limit(0, 0)
        st = s.run("cat /tmp/a/f /tmp/a/f /tmp/a/f /tmp/a/f", max_tokens=2000)
        assert st.get("aborted") == "max_tokens"
        out = s.run("ls /tmp/a")["stdout"]
        assert out.endswith("f\n\x1e") and "g" not in out.split("\n", 1)[1]
        hist = list(s.history)
        r = s.close()
    _, ref, _ = reference_trace(load_program(), "", input_stream=session_input(hist))
    assert r["tokens"] == ref


@pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
def test_boot_checkpoint_resume_bit_exact_and_invalidation(tmp_path):
    """Post-boot checkpoint: a resumed session is bit-identical to a booted one; a changed model/program (mtime) or a
    corrupt file is never loaded (the engine boots normally and rewrites it)."""
    import shutil
    from tmk.kernel import KERNEL_TXT
    from tmk.shell import LiveShell

    model, prog = tmp_path / "m.bin", tmp_path / "m.txt"
    shutil.copy(KERNEL_BIN, model)
    shutil.copy(KERNEL_TXT, prog)
    ck = str(tmp_path / "boot.ckpt")

    def session(checkpoint):
        with LiveShell(model=str(model), program=str(prog), checkpoint=checkpoint) as s:
            state = s.boot.get("checkpoint")
            outs = [s.run(ln)["stdout"] for ln in ("echo hi", "mkdir /tmp/c", "ls /tmp")]
            r = s.close()
        return state, outs, r["tokens"]

    plain = session("")
    first = session(ck)
    second = session(ck)
    assert (first[0], second[0]) == ("saved", "loaded")
    assert first[1:] == plain[1:] and second[1:] == plain[1:]
    os.utime(model, ns=(1, 1))                     # rebuilt / grown weights -> stale key
    assert session(ck)[0] == "saved"
    os.utime(prog, ns=(2, 2))
    assert session(ck)[0] == "saved"
    with open(ck, "r+b") as f:                     # corrupt / truncated file
        f.truncate(1000)
    stale = session(ck)
    assert stale[0] == "saved" and stale[1:] == plain[1:]
    assert session(ck)[0] == "loaded"
