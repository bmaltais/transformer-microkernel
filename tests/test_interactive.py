"""Live persistent shell: state across commands, wait_input injection, no replay."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.kernel import KERNEL_BIN, load_program, reference_trace, session_input, wasmtime_stdout  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

LINES = ["mkdir /home/u", "cd /home/u", "echo persistent state > f", "pwd", "cat f", "echo more >> f", "cat f | wc", "ls", "pwd"]


def test_live_shell_state_and_bit_exact():
    sh = LiveShell()
    outs = [sh.run(ln) for ln in LINES]
    fin = sh.close()
    assert fin["halted"]
    assert strip_echo(outs[3]["stdout"]) == "/home/u\n"           # cd persisted
    assert strip_echo(outs[4]["stdout"]) == "persistent state\n"  # file persisted
    assert strip_echo(outs[6]["stdout"]) == "2 3 22\n"
    assert strip_echo(outs[7]["stdout"]) == "f\n"
    # the whole live session (boot + injected bytes + every command) is bit-exact
    inp = session_input(LINES)
    _, ref, ref_out = reference_trace(load_program(), "", input_stream=inp)
    assert fin["tokens"] == ref
    assert "".join(o["stdout"] for o in outs) == ref_out.replace("\x05", "")
    assert ref_out == wasmtime_stdout("", input_stream=inp)


def test_no_history_replay():
    """Each command costs only its own tokens: context grows by exactly the
    tokens generated for that command, and repeating a command later in a long
    session costs the same as the first time."""
    sh = LiveShell()
    a = sh.run("pwd")
    ctx = a["context_tokens"]
    for i in range(4):
        sh.run(f"echo filler {i} > /tmp/f{i}")
    b = sh.run("pwd")
    sh.close()
    assert a["generated_tokens"] == b["generated_tokens"]
    total = sum(s["generated_tokens"] for s in sh.steps[1:])
    assert b["context_tokens"] == ctx + total
