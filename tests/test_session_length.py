"""Issue #14: a long live session must not drift. Every token must move stack_depth by exactly what its opcode does; `output`
once did not pop its operand, so each output byte left the depth one higher and the latest-write lookup broke after ~2 KB."""
import os
import re
import time
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.shell import LiveShell, strip_echo  # noqa: E402


def test_every_output_token_pops_the_stack():
    from tmk.bake import build_graph, template_program

    deltas = {}
    for tok, expr in build_graph(template_program()).input_tokens.items():
        d = {dim.name: c for dim, c in expr.terms.items()}
        if tok.startswith("out("):
            deltas[tok] = d.get("delta_stack", 0)
        elif m := re.match(r"commit\(([+-]\d+),", tok):
            assert d.get("delta_stack", 0) == int(m[1]), tok
    assert len(deltas) == 256 and set(deltas.values()) == {-1}


@pytest.mark.slow
def test_live_session_past_the_old_limits():
    """The old limits were ~2,000 typed bytes or ~3.6M tokens; this goes past both."""
    sh = LiveShell()
    try:
        typed = tokens = i = 0
        while typed < 5000 or tokens < 5_000_000:
            line = f"echo {'b' * (i % 390)}{i}"
            st = sh.run(line)
            assert strip_echo(st["stdout"]) == line[5:] + "\n", f"after {typed} bytes, {tokens} tokens"
            typed, tokens, i = typed + len(line) + 1, tokens + st["generated_tokens"], i + 37
    finally:
        sh.kill()


@pytest.mark.slow
def test_a_mount_larger_than_the_old_cap_round_trips(tmp_path):
    from tmk.layers import compute_base_abi_hash
    from tmk.kernel import KERNEL_TXT
    from tmk.userfs import StateDir, UserFS, save_userfs

    fs, state = UserFS(cwd="/home"), StateDir(str(tmp_path / "s"))
    for d in ("/tmp", "/home"):
        fs.set_dir(d)
    for i in range(3):
        fs.set_file(f"/home/f{i}", (f"line {i} " + "x" * 70 + "\n").encode() * 12)
    save_userfs(state, fs, compute_base_abi_hash(KERNEL_TXT))
    sh = LiveShell(state_dir=state)
    try:
        assert sh.mounted["errors"] == []
        sh.sync()
        assert {p: d for p, d in sh.userfs.files().items() if p.startswith("/home/f")} == fs.files()
    finally:
        sh.kill()


def _rss_mb(sh):
    """(current, peak) resident memory of the engine process in MB."""
    mem = {}
    for ln in open(f"/proc/{sh.p.pid}/status"):
        if ln.startswith(("VmRSS", "VmHWM")):
            mem[ln.split(":")[0]] = int(ln.split()[1]) / 1024
    return round(mem["VmRSS"]), round(mem["VmHWM"])


@pytest.mark.slow
def test_a_session_past_100m_tokens_is_still_right(tmp_path):
    """The Runtime's engine runs 200M tokens (--max-gen). Past 100M it must still run the kernel's self-test, read files back
    byte for byte and take a new mount (the ramfs tables written in RAM), as it does at 1M."""
    from tmk import dma
    from tmk.kernel import KERNEL_TXT
    from tmk.layers import compute_base_abi_hash
    from tmk.selfcheck import nonce, post_cmd, post_ok
    from tmk.userfs import StateDir, UserFS, save_userfs

    big = bytes(range(32, 127)) * 1370 + b"\n"                       # 130 KB, nearly a full file
    fs, state = UserFS(cwd="/"), StateDir(str(tmp_path / "s"))
    for d in ("/tmp", "/home"):
        fs.set_dir(d)
    fs.set_file("/home/big", big)
    fs.set_file("/home/small", b"still here\n")
    save_userfs(state, fs, compute_base_abi_hash(KERNEL_TXT))
    sh = LiveShell(state_dir=state, max_gen=200_000_000)
    try:
        t0, turns, ctx = time.time(), 0, sh.boot["context"]
        while ctx < 110_000_000:
            st = sh.run("cat /home/big")                                # 21M tokens a turn
            assert strip_echo(st["stdout"]).encode() == big, f"cat differs in turn {turns} (context {st['context_tokens']})"
            turns, ctx = turns + 1, st["context_tokens"]
        seconds = time.time() - t0
        assert ctx > 100_000_000 and not sh.halted
        seed = nonce()
        assert post_ok(sh.run(post_cmd(seed))["stdout"], seed)
        assert strip_echo(sh.run("cat /home/small")["stdout"]) == "still here\n"
        assert strip_echo(sh.run("echo new > /home/new;cat /home/new")["stdout"]) == "new\n"
        saved = sh.sync()                                                   # dump of the live tables, past 100M tokens
        assert sh.userfs.files()["/home/big"] == big and sh.userfs.files()["/home/new"] == b"new\n" and saved["entries"] >= 3
        again = UserFS(cwd="/home")                                         # a new mount over the live session
        again.set_dir("/tmp")
        again.set_dir("/home")
        again.set_file("/home/other", b"mounted late\n")
        again.set_file("/home/big", big[::-1])
        assert dma.mount(sh, again) is not None
        assert strip_echo(sh.run("cat /home/other")["stdout"]) == "mounted late\n"
        assert sorted(strip_echo(sh.run("ls /home")["stdout"]).split()) == ["big", "new", "other", "small"]   # a mount adds to what is there
        assert strip_echo(sh.run("cat /home/big")["stdout"]).encode() == big[::-1]
        assert sh.steps[-1]["context_tokens"] < 200_000_000
        rss, peak = _rss_mb(sh)
        print(f"{turns} cats, context {ctx / 1e6:.0f}M tokens in {seconds:.1f}s; engine memory {rss} MB (peak {peak} MB)")
    finally:
        sh.kill()


@pytest.mark.slow
def test_a_generic_engine_is_not_harmed_by_a_long_session_limit(tmp_path):
    """--no-fused (the generic sparse path) allocates by use, not by --max-gen: the same small session, the same memory."""
    out = {}
    for gen in (None, 200_000_000):
        sh = LiveShell(extra_args=("--no-fused",), max_gen=gen, checkpoint="")
        try:
            assert strip_echo(sh.run("echo hello")["stdout"]) == "hello\n"
            out[gen] = _rss_mb(sh)[1]
        finally:
            sh.kill()
    print(f"--no-fused peak memory: default limit {out[None]} MB, 200M limit {out[200_000_000]} MB")
    assert out[200_000_000] < out[None] * 1.1 + 50
