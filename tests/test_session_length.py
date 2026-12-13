"""Issue #14: a long live session must not drift. Every token must move stack_depth by exactly what its opcode does; `output`
once did not pop its operand, so each output byte left the depth one higher and the latest-write lookup broke after ~2 KB."""
import os
import re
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
