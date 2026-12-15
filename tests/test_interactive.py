"""Live persistent shell: state across commands, wait_input injection, no replay."""
import os
import sys
from typing import ClassVar

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.kernel import (
    KERNEL_BIN,
    load_program,
    reference_trace,
    session_input,
    wasmtime_stdout,
)
from tmk.runner import ENGINE
from tmk.shell import LiveShell, strip_echo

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


def test_control_bytes_cannot_desync_or_corrupt():
    """B1: user bytes 0x05 / 0x04 / NUL / CR never act as protocol events."""
    # host side: LiveShell strips them; kernel side: drops every control byte but \\t
    sh = LiveShell()
    a = sh.run("echo a\x05b")
    b = sh.run("echo c\x04d\re")
    c = sh.run("echo f\x00g")
    p = sh.run("pwd")
    fin = sh.close()
    assert strip_echo(a["stdout"]) == "ab\n" and strip_echo(b["stdout"]) == "cde\n" and strip_echo(c["stdout"]) == "fg\n"
    assert strip_echo(p["stdout"]) == "/\n" and fin["halted"]
    _, ref, _ = reference_trace(load_program(), "", input_stream=session_input(["echo ab", "echo cde", "echo fg", "pwd"]))
    assert fin["tokens"] == ref
    # kernel side, bypassing the host filter: raw control bytes are dropped by getc_in's caller
    raw = b"echo a\x05b\x04\r\x15\npwd\n"
    _, ref2, out2 = reference_trace(load_program(), "", input_stream=raw)
    assert "$ echo ab\nab\n" in out2 and "$ pwd\n/\n" in out2
    assert wasmtime_stdout("", input_stream=raw) == out2


def test_user_0x05_output_is_not_a_wait_signal():
    """Batch prompt with a literal 0x05 in user output on the --program (wait_input) engine
    path: the engine must not inject input (trace stays bit-exact, pwd unaffected)."""
    from tmk.evolve import run_batch
    from tmk.kernel import KERNEL_TXT

    script = "echo a\x05b\npwd\n"
    r = run_batch(KERNEL_BIN, KERNEL_TXT, [script])[0]
    _, ref, ref_out = reference_trace(load_program(), script)
    assert r["halted"] and r["tokens"] == ref and r["stdout"] == ref_out
    assert "a\x05b\n" in r["stdout"] and "$ pwd\n/\n" in r["stdout"]
    # same with an input stream present: reference only waits on getc_in's PC
    _, ref3, out3 = reference_trace(load_program(), script, input_stream=b"echo zz\n")
    assert ref3 == ref and out3 == ref_out


def test_ctrl_c_in_the_interactive_loop_closes_without_a_traceback(monkeypatch, capsys):
    import io

    import run as run_py
    from tmk import console

    log = []

    class Con:
        boot: ClassVar[dict] = {"wall_seconds": 0.0, "segment_generated": 0}
        sh = live_shell = None

        def __init__(self, opts):
            pass

        def run(self, line):
            raise KeyboardInterrupt

        def close(self):
            log.append("close")
            return {}

        def kill(self):
            log.append("kill")
    monkeypatch.setattr(console, "Console", Con)
    monkeypatch.setattr(sys, "stdin", io.StringIO("ls\n"))
    run_py.interactive(type("A", (), {"evolve": False, "verbose": False})())
    assert log == ["close"] and "[interrupted]" in capsys.readouterr().err


def test_a_strict_console_refuses_tas_and_persist_but_not_a_grown_tool_or_a_typo(tmp_path, monkeypatch):
    """The build switch binds typed lines, and only for a line that splices (Effects.splice): `roll 3` and `lss` are not one."""
    from types import SimpleNamespace

    from tmk import policy as P
    from tmk.console import Console
    from tmk.userfs import StateDir
    state, ran = StateDir(str(tmp_path / "s")), []
    P.mount(state, "strict", bytes(32))

    class Sh:
        halted, _mount_had_errors = None, False
        vfs = SimpleNamespace(changed=False, folders=list, absent=lambda paths: set(), exists=lambda path: False)

        def cwd_path(self):
            return "/"

        def run(self, line, max_tokens=None, timeout_ms=None):
            ran.append(line)
            return {"stdout": f"$ {line}\n", "generated_tokens": 1, "engine_seconds": 0.0, "wall_seconds": 0.0}

        def sync(self, rotate=False):
            return {"changed": False}

        def close(self):
            return {}

    def start(self, opts, threads):
        self.sh, self.live, self.restored, self._program = Sh(), None, None, lambda: ""
    monkeypatch.setattr(Console, "_start", start)
    con = Console(SimpleNamespace(state_dir=state.path, threads=1, evolve=False, session=None, turn_max_tokens=0), log=lambda m: None)
    try:
        for line in ("tas f", "echo a | tas", '"tas" f', "ls;persist f"):
            assert "may not build code" in con.run(line)["stdout"]
        for line in ("roll 3", "lss", "echo tas"):
            assert con.run(line)["stdout"] == f"$ {line}\n"
        assert ran == ["roll 3", "lss", "echo tas"]
    finally:
        con.close()


def test_a_del_of_a_file_is_not_sent_to_the_terminal():
    from tmk.console import Console

    assert Console.render({"stdout": "\x1e$ cat f\na\x7fb\n"}) == "ab\n"
    assert "\x7f" not in Console.render({"stdout": "", "notes": [{"rerun": {"stdout": "\x1e$ x\n\x7f\n"}}]})
