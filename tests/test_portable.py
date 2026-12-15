"""Portability (issue #17) as far as Linux can check it: the host's OS helpers with fakes, the state-dir lock, and the engine's
handling of the bytes a Windows text-mode stream would change. The real proof on Windows and macOS is scripts/portable_check.py in CI."""
import os
import signal
import subprocess
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import hostos
from tmk.kernel import KERNEL_BIN, KERNEL_TXT, input_tokens, session_input
from tmk.runner import ENGINE, decode_stdout
from tmk.userfs import StateDir, StateLocked, lock_state

needs_engine = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


class FakeProc:
    pid = 4242

    def __init__(self):
        self.sent = []

    def send_signal(self, sig):
        self.sent.append(sig)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(hostos, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    monkeypatch.setattr(signal, "CTRL_BREAK_EVENT", 1, raising=False)


def test_engine_name_follows_the_os(monkeypatch):
    assert hostos.engine_name() == ("tmk_engine.exe" if os.name == "nt" else "tmk_engine")
    monkeypatch.setattr(hostos, "WINDOWS", True)
    assert hostos.engine_name() == "tmk_engine.exe"
    monkeypatch.setattr(hostos, "WINDOWS", False)
    assert hostos.engine_name() == "tmk_engine"


def test_process_start_flags(windows, monkeypatch):
    assert hostos.engine_kwargs() == {"creationflags": 512} and hostos.group_kwargs() == {"creationflags": 512}
    monkeypatch.setattr(hostos, "WINDOWS", False)
    assert hostos.engine_kwargs() == {}                       # the live engine stays in the host's group on POSIX, as before
    assert hostos.group_kwargs() == {"start_new_session": True}


def test_cancel_signal(windows, monkeypatch):
    p = FakeProc()
    hostos.cancel(p)
    monkeypatch.setattr(hostos, "WINDOWS", False)
    hostos.cancel(p)
    assert p.sent == [1, signal.SIGUSR1]                      # CTRL_BREAK_EVENT on Windows, SIGUSR1 elsewhere


def test_kill_group(windows, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    hostos.kill_group(FakeProc())
    assert calls == [["taskkill", "/F", "/T", "/PID", "4242"]]
    monkeypatch.setattr(hostos, "WINDOWS", False)
    killed = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    hostos.kill_group(FakeProc())
    assert killed == [(4242, signal.SIGKILL)]


def test_a_group_is_killed_as_a_tree():
    p = subprocess.Popen([sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"],
                         **hostos.group_kwargs())
    hostos.kill_group(p)
    assert p.wait(10) != 0


def test_state_lock_is_exclusive():
    with tempfile.TemporaryDirectory() as d:
        st = StateDir(d)
        fd = lock_state(st)
        with pytest.raises(StateLocked):
            lock_state(st)                                    # a second open of the same file, even in this process
        os.close(fd)
        os.close(lock_state(st))                              # closing drops the lock


def test_userfs_imports_without_fcntl():
    code = "import sys; sys.modules['fcntl'] = None; import tmk.userfs, tmk.shell, tmk.dma, tmk.layers"
    r = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr


@needs_engine
def test_engine_input_file_is_binary(tmp_path):
    """A text-mode stream on Windows ends at 0x1a and turns CR LF into LF: the engine reads --input and writes traces as bytes."""
    tok, inp, out = (str(tmp_path / n) for n in ("a.tok", "a.in", "a.trace"))
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens("")))
    with open(inp, "wb") as f:
        f.write(session_input(["echo a\x1ab\r", "echo after"]))
    p = subprocess.run([ENGINE, KERNEL_BIN, "--program", KERNEL_TXT, "--input", inp, "--max-tokens", "5000000", tok, out], capture_output=True, check=False)
    assert p.returncode == 0 and b"\r" not in p.stdout
    with open(out, "rb") as f:
        raw = f.read()
    assert b"\r" not in raw and raw.endswith(b"\n")
    text = decode_stdout(raw.decode().split())
    assert "$ echo ab\nab\n" in text and "$ echo after\nafter\n" in text


@needs_engine
def test_engine_counts_beyond_32_bits_clamp(tmp_path):
    """long is 32 bits on Windows: a budget above 2^31 must clamp, not wrap negative (and stop the session at once)."""
    tok, out = str(tmp_path / "a.tok"), str(tmp_path / "a.trace")
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens("echo big\n")))
    p = subprocess.run([ENGINE, KERNEL_BIN, "--max-gen", "99999999999", "--timeout-ms", "99999999999", tok, out], capture_output=True, text=True, check=False)
    assert p.returncode == 0, p.stderr
    assert '"halted": true' in p.stdout


@needs_engine
def test_a_session_opens_with_the_standard_library_only(tmp_path):
    """scripts/portable_check.py runs on Windows and macOS with no packages installed: a live session with a state dir must need none."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import sys; sys.modules['numpy'] = None; from tmk.shell import LiveShell; "
            "sh = LiveShell(checkpoint='', state_dir=sys.argv[1]); print(sh.run('cat /etc/model')['stdout']); sh.close()")
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=root, capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0 and "sonnet" in r.stdout, r.stderr[-2000:]
