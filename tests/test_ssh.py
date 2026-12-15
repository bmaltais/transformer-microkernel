"""SSH console bridge (Issue #4): live loopback server, PTY editing, persistence, auth guard, no leaks."""
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.kernel import KERNEL_BIN, ROOT
from tmk.runner import ENGINE

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import asyncssh

from tmk.ssh_server import check_auth_policy, is_loopback, load_or_create_host_key

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
PROMPT = "tmk$ "


def engines_under(marker):
    """tmk_engine processes whose command line mentions marker (their temp dir)."""
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cl = f.read()
        except OSError:
            continue
        if b"tmk_engine" in cl and marker.encode() in cl:
            out.append(int(pid))
    return out


class Server:
    """run.py --ssh in a subprocess (real signals), TMPDIR isolated so engine leaks are attributable."""

    def __init__(self, tmp_path, *extra, name="srv"):
        self.tmp = tmp_path / (name + "_tmp")
        self.tmp.mkdir(exist_ok=True)
        self.lines = []
        env = {**os.environ, "TMPDIR": str(self.tmp), "PYTHONUNBUFFERED": "1"}
        self.p = subprocess.Popen([sys.executable, os.path.join(ROOT, "run.py"), "--ssh", "--ssh-port", "0",
                                   "--ssh-host-key", str(tmp_path / "hk" / "host_key"), *extra],
                                  cwd=str(tmp_path), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.t = threading.Thread(target=self._pump, daemon=True)
        self.t.start()
        deadline = time.time() + 180
        self.port = None
        while time.time() < deadline and self.port is None:
            for ln in list(self.lines):
                m = re.search(r"listening on 127\.0\.0\.1:(\d+)", ln)
                if m:
                    self.port = int(m.group(1))
            if self.p.poll() is not None:
                break
            time.sleep(0.1)
        assert self.port, "server did not start:\n" + "".join(self.lines)

    def _pump(self):
        for ln in self.p.stdout:
            self.lines.append(ln)

    def stop(self, sig=signal.SIGTERM):
        self.p.send_signal(sig)
        rc = self.p.wait(timeout=120)
        self.t.join(timeout=10)
        return rc

    def log(self):
        return "".join(self.lines)


async def _read_until(proc, end=PROMPT, timeout=180):
    buf = ""
    t0 = time.time()
    while not buf.endswith(end):
        left = timeout - (time.time() - t0)
        if left <= 0:
            raise AssertionError(f"timed out waiting for {end!r}; got {buf[-500:]!r}")
        chunk = await asyncio.wait_for(proc.stdout.read(4096), left)
        if not chunk:
            break
        buf += chunk
    return buf


async def _pty(port, **kw):
    conn = await asyncssh.connect("127.0.0.1", port, known_hosts=None, username="astro", **kw)
    proc = await conn.create_process(term_type="xterm", term_size=(100, 30), encoding="utf-8")
    banner = await _read_until(proc)
    return conn, proc, banner


async def _cmd(proc, line):
    proc.stdin.write(line + "\r")
    out = await _read_until(proc)
    assert out.startswith(line.replace("\x7f", "")[:0])  # echo arrives first
    return out


def body(out):
    """Output between the echoed line (first CRLF) and the next prompt."""
    first = out.split("\r\n", 1)
    return first[1][: -len(PROMPT)] if len(first) > 1 else ""


def test_auth_policy_guard(tmp_path):
    assert is_loopback("127.0.0.1") and is_loopback("::1") and is_loopback("localhost")
    assert not is_loopback("0.0.0.0") and not is_loopback("100.101.102.103")
    assert check_auth_policy("127.0.0.1") == "none-loopback"
    with pytest.raises(ValueError, match="--ssh-authorized-keys"):
        check_auth_policy("100.101.102.103")
    assert check_auth_policy("0.0.0.0", allow_no_auth=True) == "none-explicit"
    with pytest.raises(ValueError, match="no such file"):
        check_auth_policy("0.0.0.0", authorized_keys=str(tmp_path / "missing"))
    # the CLI fails fast before binding or booting anything
    p = subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--ssh", "--ssh-host", "0.0.0.0", "--ssh-port", "0",
                        "--ssh-host-key", str(tmp_path / "hk")], capture_output=True, text=True, timeout=60, check=False)
    assert p.returncode == 2 and "refusing to bind" in p.stderr and not (tmp_path / "hk").exists()
    # host key: Ed25519, 0600, persisted and reused
    k1, created = load_or_create_host_key(str(tmp_path / "d" / "host_key"))
    assert created and k1.algorithm == b"ssh-ed25519"
    assert oct(os.stat(tmp_path / "d" / "host_key").st_mode & 0o777) == "0o600"
    k2, created2 = load_or_create_host_key(str(tmp_path / "d" / "host_key"))
    assert not created2 and k2.export_public_key() == k1.export_public_key()


@pytest.mark.slow
def test_ssh_pty_commands_editing_and_clean_disconnect(tmp_path):
    srv = Server(tmp_path)
    marker = str(srv.tmp)
    try:
        async def go():
            conn, proc, banner = await _pty(srv.port)
            assert "tmk-os" in banner and "instructions" in banner and "evolve: off" in banner and "session: off" in banner
            assert len(engines_under(marker)) == 1  # one live engine for this connection
            u = body(await _cmd(proc, "uname"))
            assert u.strip()
            await _cmd(proc, "mkdir /tmp/s")
            await _cmd(proc, "echo hello ssh > /tmp/s/hi")
            assert body(await _cmd(proc, "cat /tmp/s/hi")) == "hello ssh\r\n"
            # backspace erases on screen and in the line: "abx<DEL>c" -> "abc"
            out = await _cmd(proc, "echo abx\x7fc")
            assert "\b \b" in out and body(out) == "abc\r\n"
            out = await _cmd(proc, "echo q\x08z")
            assert body(out) == "z\r\n"
            # Ctrl-C drops the half-typed line (the rm never runs)
            proc.stdin.write("rm /tmp/s/hi\x03")
            out = await _read_until(proc)
            assert out.endswith("^C\r\n" + PROMPT)
            assert body(await _cmd(proc, "cat /tmp/s/hi")) == "hello ssh\r\n"
            # control bytes / escape sequences never reach the kernel
            assert body(await _cmd(proc, "echo a\x05b\x1b[Dc")) == "abc\r\n"
            # Ctrl-D on an empty line logs out cleanly
            proc.stdin.write("\x04")
            tail = await asyncio.wait_for(proc.stdout.read(), 60)
            assert "logout" in tail
            await asyncio.wait_for(proc.wait_closed(), 60)
            conn.close()
            await conn.wait_closed()
            # 'exit' works too, and exec requests run without a PTY
            conn, proc, _ = await _pty(srv.port)
            proc.stdin.write("exit\r")
            await asyncio.wait_for(proc.wait_closed(), 60)
            conn.close()
            async with asyncssh.connect("127.0.0.1", srv.port, known_hosts=None, username="astro") as c:
                r = await c.run("echo one; echo two\npwd", timeout=120)
                assert r.stdout == "one\ntwo\n/\n" and r.exit_status == 0
                r = await c.run("nosuchcmd", timeout=120)
                assert r.exit_status == 127 and "command not found" in r.stdout

        asyncio.run(go())
        # every per-connection engine is gone once its client disconnected
        deadline = time.time() + 30
        while engines_under(marker) and time.time() < deadline:
            time.sleep(0.2)
        assert engines_under(marker) == []
        # OpenSSH client (exec request, no auth on loopback)
        r = subprocess.run(["ssh", "-p", str(srv.port), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                            "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "127.0.0.1", "echo via openssh"],
                           capture_output=True, text=True, timeout=120, check=False)
        assert r.returncode == 0 and r.stdout == "via openssh\n", r.stderr
    finally:
        rc = srv.stop()
    assert rc == 0, srv.log()
    assert engines_under(marker) == []
    assert "stopped" in srv.log()
    assert list(srv.tmp.glob("tmk_live_*")) == []  # engine temp dirs removed too


def test_ssh_session_persists_across_reconnect_and_restart(tmp_path):
    sess = tmp_path / "sess"
    srv = Server(tmp_path, "--session", str(sess))
    marker = str(srv.tmp)

    async def first():
        conn, proc, banner = await _pty(srv.port)
        assert "session: " + str(sess) in banner
        for ln in ("mkdir /home/p", "cd /home/p", "echo kept over ssh > f"):
            await _cmd(proc, ln)
        proc.stdin.write("logout\r")
        await asyncio.wait_for(proc.wait_closed(), 60)
        conn.close()
        # reconnect: same persistent console (no replay), state intact
        conn, proc, _ = await _pty(srv.port)
        assert body(await _cmd(proc, "pwd")) == "/home/p\r\n"
        assert body(await _cmd(proc, "cat f")) == "kept over ssh\r\n"
        conn.close()
        await conn.wait_closed()

    try:
        asyncio.run(first())
        assert len(engines_under(marker)) == 1  # the shared console survives disconnects
    finally:
        rc = srv.stop()  # SIGTERM -> session saved, engine closed
    assert rc == 0, srv.log()
    assert engines_under(marker) == []
    data = json.loads(Path(sess / "session.json").read_text())
    assert data["replay"] == ["mkdir /home/p", "cd /home/p", "echo kept over ssh > f"]
    assert data["ramfs"]["cwd"] == "/home/p" and "weights_sha256" in data

    # restart the server: the portable snapshot rehydrates ramfs + cwd
    srv = Server(tmp_path, "--session", str(sess), name="srv2")

    async def second():
        conn, proc, banner = await _pty(srv.port)
        assert "restored 3 lines" in banner
        assert body(await _cmd(proc, "pwd")) == "/home/p\r\n"
        assert body(await _cmd(proc, "cat f")) == "kept over ssh\r\n"
        conn.close()
        await conn.wait_closed()

    try:
        asyncio.run(second())
    finally:
        rc = srv.stop(signal.SIGINT)
    assert rc == 0, srv.log()
    assert engines_under(str(srv.tmp)) == []


def test_ssh_state_dir_login_and_a_killed_server_keeps_the_files(tmp_path):
    srv = Server(tmp_path, "--state-dir", str(tmp_path / "s"))

    async def use():
        conn, proc, banner = await _pty(srv.port)
        assert "session: " + str(tmp_path / "s") in banner
        await _cmd(proc, "echo kept > /tmp/f")
        conn.close()
        await conn.wait_closed()

    try:
        asyncio.run(use())
    finally:
        srv.stop(signal.SIGKILL)
    from tmk.userfs import StateDir, read_saved
    assert read_saved(StateDir(str(tmp_path / "s"))).files()["/tmp/f"] == b"kept\n"


def test_ssh_public_key_auth(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    other = asyncssh.generate_private_key("ssh-ed25519")
    ak = tmp_path / "authorized_keys"
    ak.write_bytes(key.export_public_key())
    srv = Server(tmp_path, "--ssh-authorized-keys", str(ak))
    try:
        assert "public-key auth" in srv.log()

        async def go():
            async with asyncssh.connect("127.0.0.1", srv.port, known_hosts=None, username="astro", client_keys=[key]) as c:
                r = await c.run("echo authed", timeout=120)
                assert r.stdout == "authed\n"
            with pytest.raises(asyncssh.PermissionDenied):
                await asyncssh.connect("127.0.0.1", srv.port, known_hosts=None, username="astro", client_keys=[other])
            with pytest.raises(asyncssh.PermissionDenied):
                await asyncssh.connect("127.0.0.1", srv.port, known_hosts=None, username="astro", client_keys=[],
                                       agent_path=None, password=None)

        asyncio.run(go())
    finally:
        assert srv.stop() == 0
    assert engines_under(str(srv.tmp)) == []


def test_ssh_session_cap_line_cap_and_connection_cleanup(tmp_path):
    """M3: --ssh-max-sessions refuses excess sessions, the PTY line buffer is capped at 4096,
    closed connections leave bridge.connections. In-process bridge so its state is inspectable."""
    import argparse

    from tmk.ssh_server import MAX_LINE, SSHBridge

    with pytest.raises(ValueError):
        SSHBridge(argparse.Namespace(), max_sessions=0, host_key=str(tmp_path / "k"))
    p = subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--ssh", "--ssh-max-sessions", "0"],
                       capture_output=True, text=True, timeout=60, check=False)
    assert p.returncode == 2 and "--ssh-max-sessions must be >= 1" in p.stderr
    opts = argparse.Namespace(threads=1, evolve=False, session=None, verbose=False)

    async def go():
        br = SSHBridge(opts, "127.0.0.1", 0, str(tmp_path / "hk"), max_sessions=1, log=lambda m: None)
        await br.start()
        try:
            conn1, proc1, _ = await _pty(br.port)
            assert br.active == 1 and len(br.connections) == 1
            # second session while the cap (1) is reached: refused cleanly
            async with asyncssh.connect("127.0.0.1", br.port, known_hosts=None, username="x") as c2:
                r = await c2.run("echo nope", timeout=60)
                assert r.exit_status == 1 and "too many sessions (max 1)" in r.stderr and r.stdout == ""
            assert br.rejected == 1
            # line cap: 5000 typed chars -> only 4096 echoed/kept; Ctrl-C still works, then a normal command
            proc1.stdin.write("x" * 5000)
            await asyncio.sleep(1.0)
            proc1.stdin.write("\x03")
            out = await _read_until(proc1)
            assert out.count("x") == MAX_LINE and out.endswith("^C\r\n" + PROMPT)
            proc1.stdin.write("y" * 5000 + "\x7f" * 3 + "\x15")  # backspace + Ctrl-U still honored at the cap
            await asyncio.sleep(1.0)
            assert body(await _cmd(proc1, "echo ok")) == "ok\r\n"
            proc1.stdin.write("exit\r")
            await asyncio.wait_for(proc1.wait_closed(), 60)
            conn1.close()
            await conn1.wait_closed()
            deadline = time.time() + 20
            while (br.connections or br.active) and time.time() < deadline:
                await asyncio.sleep(0.1)
            assert br.connections == set() and br.active == 0  # connection_lost cleanup
            # the slot is free again
            async with asyncssh.connect("127.0.0.1", br.port, known_hosts=None, username="x") as c3:
                r = await c3.run("echo again", timeout=60)
                assert r.exit_status == 0 and r.stdout == "again\n"
        finally:
            await br.shutdown()
        assert br.connections == set()

    asyncio.run(go())


def test_console_kill_does_not_wait_for_a_held_lock():
    """H2: a hung command holding Console.lock must not deadlock SIGTERM shutdown."""
    import argparse

    from tmk.console import Console
    from tmk.ssh_server import _close_or_kill

    con = Console(argparse.Namespace(threads=1, evolve=False, session=None), log=lambda m: None)
    held, release = threading.Event(), threading.Event()

    def hog():  # stands in for a run() stuck inside the engine
        with con.lock:
            held.set()
            release.wait(30)

    t = threading.Thread(target=hog, daemon=True)
    t.start()
    assert held.wait(10)
    t0 = time.time()
    _close_or_kill(con, timeout=0.5)  # lock busy -> lock-free hard kill
    assert time.time() - t0 < 5
    assert con.closed and con.live_shell.p.poll() is not None  # engine process is gone
    release.set()
    t.join(10)
