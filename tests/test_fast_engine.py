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
@pytest.mark.parametrize("engine_args", [(), ("--no-fused",)])
def test_live_armed_turns_bit_exact(engine_args):
    """Armed turns committed, restored (\x01restore) and aborted (watchdog) leave the live session exactly where the
    reference interpreter says the surviving lines put it."""
    from tmk.shell import LiveShell

    with LiveShell(extra_args=engine_args) as s:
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
@pytest.mark.parametrize("engine_args", [(), ("--no-fused",)])
def test_boot_checkpoint_resume_bit_exact_and_invalidation(tmp_path, engine_args):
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
        with LiveShell(model=str(model), program=str(prog), checkpoint=checkpoint, extra_args=engine_args) as s:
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


def _ckpt_hash(b):
    """Python port of ckpt_hash() in engine/tmk_engine.cpp (so a test can forge a checkpoint with a VALID checksum)."""
    import array
    M = (1 << 64) - 1
    C1, C2 = 0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F
    n = len(b)
    h = 0x2545F4914F6CDD1D ^ n
    words = array.array("Q")
    words.frombytes(b[: n - n % 8])
    for w in words:
        h ^= (w * C1) & M
        h = (((h << 31) | (h >> 33)) & M) * C2 & M
    if n % 8:
        w = int.from_bytes(b[n - n % 8:], "little")
        h ^= (w * C1) & M
        h = (((h << 31) | (h >> 33)) & M) * C2 & M
    h ^= h >> 29
    h = h * C1 & M
    h ^= h >> 32
    return h


@pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
def test_boot_checkpoint_corrupt_files_fall_back_to_normal_boot(tmp_path):
    """Reviewer B2: a corrupt checkpoint (huge length fields, bit flips, bad checksum, out-of-range token ids, trailing
    garbage, empty file) must never OOM/crash the engine: it boots normally, rewrites the file, and the next boot loads."""
    import shutil
    import struct
    from tmk.kernel import KERNEL_TXT
    from tmk.shell import LiveShell

    model, prog = tmp_path / "m.bin", tmp_path / "m.txt"
    shutil.copy(KERNEL_BIN, model)
    shutil.copy(KERNEL_TXT, prog)
    ck = tmp_path / "boot.ckpt"

    def session():
        with LiveShell(model=str(model), program=str(prog), checkpoint=str(ck)) as s:
            state = s.boot.get("checkpoint")
            out = s.run("echo hi")["stdout"]
            s.close()
        return state, out

    state, good_out = session()
    assert state == "saved"
    good = ck.read_bytes()
    assert session() == ("loaded", good_out)

    def seal(body):                                    # valid trailing checksum over a (possibly forged) body
        return body + struct.pack("<Q", _ckpt_hash(body))

    body = good[:-8]
    assert struct.pack("<Q", _ckpt_hash(body)) == good[-8:]   # the port matches the engine
    klen = struct.unpack_from("<Q", body, 0)[0]
    ids_off = 8 + klen + 48                                   # key vec, CkptState (48 bytes), then the token-id vector
    n_ids = struct.unpack_from("<Q", body, ids_off)[0]
    assert struct.unpack_from("<Q", body, 8 + klen)[0] + 1 == n_ids

    forged = {}
    forged["huge_key_len"] = seal(struct.pack("<Q", 0xFFFFFFFFFFFFFFFF) + body[8:])
    forged["huge_ids_len"] = seal(body[:ids_off] + struct.pack("<Q", 0xFFFFFFFFFFFFFFFF) + body[ids_off + 8:])
    forged["id_out_of_range"] = seal(body[: ids_off + 8] + struct.pack("<i", 0x7FFFFFFF) + body[ids_off + 12:])
    forged["negative_id"] = seal(body[: ids_off + 8] + struct.pack("<i", -1) + body[ids_off + 12:])
    forged["trailing_garbage"] = seal(body + b"junk")
    flip = bytearray(good); flip[len(good) // 2] ^= 0x01
    forged["bit_flip"] = bytes(flip)
    forged["bad_checksum"] = good[:-8] + b"\0" * 8
    forged["huge_len_no_checksum"] = struct.pack("<Q", 0xFFFFFFFFFFFFFFFF) + good[8:]
    forged["truncated"] = good[: len(good) // 2]
    forged["empty"] = b""
    for name, data in forged.items():
        ck.write_bytes(data)
        state, out = session()
        assert (state, out) == ("saved", good_out), name        # fell back to a normal boot and replaced the bad file
        assert session() == ("loaded", good_out), name


@pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
def test_boot_checkpoint_key_includes_engine_binary_identity(tmp_path):
    """Reviewer B1: rebuilding tmk_engine (a different binary at a different size/mtime) invalidates old checkpoints."""
    import shutil
    from tmk.kernel import KERNEL_TXT
    from tmk.shell import LiveShell

    model, prog, eng = tmp_path / "m.bin", tmp_path / "m.txt", tmp_path / "tmk_engine"
    shutil.copy(KERNEL_BIN, model)
    shutil.copy(KERNEL_TXT, prog)
    shutil.copy(ENGINE, eng)
    ck = str(tmp_path / "boot.ckpt")

    def state():
        with LiveShell(model=str(model), program=str(prog), engine=str(eng), checkpoint=ck) as s:
            st = s.boot.get("checkpoint")
            s.close()
        return st

    assert state() == "saved"
    assert state() == "loaded"
    os.utime(eng, ns=(1, 1))                        # same bytes, new mtime == a rebuilt engine binary
    assert state() == "saved"
    assert state() == "loaded"
    with open(eng, "ab") as f:                      # different size
        f.write(b"\0")
    assert state() == "saved"

