"""SSH console bridge: log into tmk-os (the kernel baked into transformer weights).

  uv run python run.py --ssh                                   # 127.0.0.1:2222, local dev login (no auth)
  ssh -p 2222 127.0.0.1
  uv run python run.py --ssh --ssh-host 100.x.y.z --ssh-authorized-keys ~/.ssh/authorized_keys --session

Modes:
  per-connection : plain run (no --session / --evolve / --state-dir): every connection gets its own
                   live engine (LiveShell), closed when the connection ends.
  shared         : --session, --evolve and/or --state-dir: one persistent Console (one ramfs, one
                   session file, one evolving kernel) that every connection attaches to;
                   commands are serialized, state survives disconnects, and the session
                   file is saved after state-changing commands and on shutdown. (Several
                   independent consoles would race on the same session.json and on the
                   same kernel/builtins promotion, and a state dir is held by one process.)

PTY sessions get a small line editor (backspace / Ctrl-C / Ctrl-U / Ctrl-D, arrow keys
ignored, CRLF output). Without a PTY, stdin lines are run as they arrive; an exec request
(ssh host 'cmd; cmd') runs its lines and exits (127 if a command was not found).
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import signal
import sys
import time
import warnings

with warnings.catch_warnings():  # cryptography's DSA deprecation noise at import time
    warnings.simplefilter("ignore")
    import asyncssh

from .console import Console
from .shell import missing_commands, sanitize

PROMPT = "tmk$ "
MAX_LINE = 4096  # PTY line buffer cap (extra typed chars are ignored)
DEFAULT_MAX_SESSIONS = 16
EXIT_WORDS = ("exit", "logout", ":quit", ":q")
DEFAULT_HOST_KEY = os.path.join(".tmk_ssh", "host_key")


def is_loopback(host) -> bool:
    if host in ("localhost", "ip6-localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_auth_policy(host, authorized_keys=None, allow_no_auth=False):
    """Raise ValueError unless the bind/auth combination is safe (or explicitly allowed)."""
    if authorized_keys:
        if not os.path.isfile(authorized_keys):
            raise ValueError(f"--ssh-authorized-keys {authorized_keys}: no such file")
        return "publickey"
    if is_loopback(host):
        return "none-loopback"
    if allow_no_auth:
        return "none-explicit"
    raise ValueError(f"refusing to bind SSH on non-loopback address {host!r} without authentication: "
                     "pass --ssh-authorized-keys <file> (recommended) or --ssh-allow-no-auth")


def load_or_create_host_key(path):
    """Ed25519 host key, generated once and persisted with mode 0600 (dir 0700)."""
    if os.path.exists(path):
        if os.stat(path).st_mode & 0o077:
            os.chmod(path, 0o600)
        return asyncssh.read_private_key(path), False
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, mode=0o700, exist_ok=True)
    key = asyncssh.generate_private_key("ssh-ed25519", comment="tmk-os host key")
    tmp = path + f".{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.export_private_key())
    os.replace(tmp, path)
    with open(path + ".pub", "wb") as f:
        f.write(key.export_public_key())
    return key, True


class _Server(asyncssh.SSHServer):
    def __init__(self, bridge):
        self.bridge = bridge

    def connection_made(self, conn):
        self.conn = conn
        self.bridge.connections.add(conn)

    def connection_lost(self, exc):
        self.bridge.connections.discard(getattr(self, "conn", None))

    def begin_auth(self, username):
        return self.bridge.require_auth  # False = no authentication (loopback dev / explicit opt-in)

    def public_key_auth_supported(self):
        return self.bridge.require_auth

    def password_auth_supported(self):
        return False


class SSHBridge:
    def __init__(self, opts, host="127.0.0.1", port=2222, host_key=DEFAULT_HOST_KEY, authorized_keys=None,
                 allow_no_auth=False, log=None, max_sessions=DEFAULT_MAX_SESSIONS):
        if int(max_sessions) < 1:
            raise ValueError("--ssh-max-sessions must be >= 1")
        self.max_sessions = int(max_sessions)
        self.active = 0  # open sessions (event-loop confined, so a plain counter is the semaphore)
        self.rejected = 0
        self.opts, self.host, self.port = opts, host, port
        self.host_key_path, self.authorized_keys = host_key, authorized_keys
        self.policy = check_auth_policy(host, authorized_keys, allow_no_auth)  # fail fast, before anything starts
        self.require_auth = self.policy == "publickey"
        self.log = log or (lambda m: print(m, file=sys.stderr, flush=True))
        self.shared_mode = bool(getattr(opts, "session", None) or getattr(opts, "evolve", False) or getattr(opts, "state_dir", None))
        self.shared = None
        self.acceptor = None
        self.connections = set()
        self.tasks = set()
        self.consoles = set()  # per-connection consoles still open
        self.stopping = False
        self.served = 0

    # ------------------------------------------------------------------ lifecycle
    async def start(self):
        key, created = load_or_create_host_key(self.host_key_path)
        if self.shared_mode:
            self.shared = await asyncio.to_thread(Console, self.opts, self.log)
        self.acceptor = await asyncssh.create_server(
            lambda: _Server(self), self.host, self.port, server_host_keys=[key], process_factory=self._handle,
            encoding="utf-8", line_editor=False, authorized_client_keys=self.authorized_keys if self.require_auth else None,
            keepalive_interval=30)
        socks = self.acceptor.sockets
        self.port = socks[0].getsockname()[1] if socks else self.port
        fp = key.get_fingerprint()
        self.log(f"[tmk-ssh] host key {self.host_key_path} ({'generated' if created else 'loaded'}, {fp})")
        if self.policy == "none-loopback":
            self.log("[tmk-ssh] WARNING: no --ssh-authorized-keys given: local dev login WITHOUT authentication "
                     "(loopback only; anyone on this machine can connect)")
        elif self.policy == "none-explicit":
            self.log(f"[tmk-ssh] WARNING: --ssh-allow-no-auth on {self.host}: ANYONE who can reach this address gets a shell")
        else:
            self.log(f"[tmk-ssh] public-key auth: {self.authorized_keys}")
        mode = "shared persistent console" if self.shared_mode else "one live engine per connection"
        self.log(f"[tmk-ssh] listening on {self.host}:{self.port} ({mode}); connect: ssh -p {self.port} {self.host}")
        return self

    async def shutdown(self, grace=60.0):
        """Stop accepting, tell clients, let running commands finish, save the session and
        close every engine. Idempotent."""
        if self.stopping:
            return
        self.stopping = True
        self.log("[tmk-ssh] shutting down: closing connections, saving session, stopping engines")
        if self.acceptor is not None:
            self.acceptor.close()
        for conn in list(self.connections):
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        if self.tasks:
            done, pending = await asyncio.wait(list(self.tasks), timeout=grace)
            for t in pending:
                t.cancel()
        for c in list(self.consoles):  # handlers that did not finish in time
            await asyncio.to_thread(_close_or_kill, c)
            self.consoles.discard(c)
        if self.shared is not None:
            await asyncio.to_thread(_close_or_kill, self.shared)
        if self.acceptor is not None:
            try:
                await asyncio.wait_for(self.acceptor.wait_closed(), 10)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        self.log(f"[tmk-ssh] stopped ({self.served} connection(s) served)")

    # ------------------------------------------------------------------ per connection
    async def _handle(self, process):
        task = asyncio.current_task()
        if self.active >= self.max_sessions:
            self.rejected += 1
            try:
                process.stderr.write(f"tmk-os: too many sessions (max {self.max_sessions}); try again later\r\n")
                process.exit(1)
            except Exception:  # noqa: BLE001
                pass
            return
        self.active += 1
        self.tasks.add(task)
        self.served += 1
        console = None
        code = 0
        try:
            if self.stopping:
                process.stderr.write("tmk-os is shutting down\r\n")
                code = 1
                return
            if self.shared is not None:
                console = self.shared
            else:
                try:
                    console = await asyncio.to_thread(Console, self.opts, lambda m: None)
                except Exception as e:  # noqa: BLE001
                    process.stderr.write(f"tmk-os: cannot start the engine: {e}\r\n")
                    code = 1
                    return
                self.consoles.add(console)
            if process.command is not None:
                code = await self._exec(process, console, process.command)
            elif process.get_terminal_type():
                await self._pty(process, console)
            else:
                code = await self._lines(process, console)
        except (asyncssh.Error, ConnectionError, BrokenPipeError, asyncio.CancelledError):
            pass
        finally:
            if console is not None and console is not self.shared:
                await asyncio.to_thread(_close_or_kill, console)
                self.consoles.discard(console)
            try:
                process.exit(code)
            except Exception:  # noqa: BLE001
                pass
            self.active -= 1
            self.tasks.discard(task)

    async def _run(self, console, line):
        return await asyncio.to_thread(console.run, line)

    def _meta(self, console, line):
        import json

        cmd = line[1:].split()
        if cmd[:1] == ["ledger"] and console.evolve:
            return json.dumps(console.sh.ledger.snapshot(), indent=1) + "\n"
        st = console.live_shell.steps[-1] if console.live_shell.steps else {}
        return json.dumps({k: v for k, v in st.items() if k not in ("stdout", "notes")}) + "\n"

    async def _exec(self, process, console, command):
        missing = False
        for line in command.replace("\r", "").split("\n"):
            line = sanitize(line)
            if not line.strip():
                continue
            if line.strip() in EXIT_WORDS:
                break
            st = await self._run(console, line)
            missing |= bool(missing_commands(st["stdout"]))
            process.stdout.write(Console.render(st))
        return 127 if missing else 0

    async def _lines(self, process, console):
        """No PTY: a pipe of lines (ssh -T host < script)."""
        missing = False
        while not self.stopping:
            try:
                line = await process.stdin.readline()
            except asyncssh.TerminalSizeChanged:
                continue
            if not line:
                break
            line = sanitize(line.rstrip("\n"))
            if line.strip() in EXIT_WORDS:
                break
            if not line.strip():
                continue
            st = await self._run(console, line)
            missing |= bool(missing_commands(st["stdout"]))
            process.stdout.write(Console.render(st))
        return 127 if missing else 0

    async def _pty(self, process, console):
        w = process.stdout.write
        w(console.banner())
        w(PROMPT)
        buf = []
        esc = 0  # 0 none, 1 after ESC, 2 inside CSI / SS3
        last_cr = False
        while not self.stopping:
            try:
                data = await process.stdin.read(1024)
            except asyncssh.TerminalSizeChanged:
                continue
            except asyncssh.BreakReceived:
                data = "\x03"
            except asyncssh.SignalReceived:
                continue
            if not data:
                return
            for ch in data:
                if esc == 1:
                    esc = 2 if ch in "[O" else 0
                    continue
                if esc == 2:
                    if "@" <= ch <= "~":
                        esc = 0
                    continue
                if ch == "\x1b":
                    esc = 1
                    continue
                if ch == "\n" and last_cr:
                    last_cr = False
                    continue
                last_cr = ch == "\r"
                if ch in "\r\n":
                    w("\r\n")
                    line = sanitize("".join(buf))
                    buf = []
                    if line.strip() in EXIT_WORDS:
                        w("logout\r\n")
                        return
                    if line.strip().startswith(":"):
                        w(self._meta(console, line.strip()).replace("\n", "\r\n"))
                    elif line.strip():
                        t0 = time.time()
                        st = await self._run(console, line)
                        out = Console.render(st)
                        w(out.replace("\r\n", "\n").replace("\n", "\r\n"))
                        if getattr(self.opts, "verbose", False):
                            w(f"[{st['generated_tokens']} tokens, {time.time() - t0:.2f}s]\r\n")
                    if self.stopping:
                        return
                    w(PROMPT)
                elif ch in ("\x7f", "\x08"):
                    if buf:
                        buf.pop()
                        w("\b \b")
                elif ch == "\x03":  # Ctrl-C: drop the current line
                    buf = []
                    w("^C\r\n" + PROMPT)
                elif ch == "\x15":  # Ctrl-U: erase the line on screen
                    w("\b \b" * len(buf))
                    buf = []
                elif ch == "\x04":  # Ctrl-D: logout on an empty line
                    if not buf:
                        w("logout\r\n")
                        return
                elif ch == "\x0c":  # Ctrl-L: clear screen, keep the line
                    w("\x1b[H\x1b[2J" + PROMPT + "".join(buf))
                elif ch == "\t" or ch >= " ":
                    if ch == "\x7f" or len(buf) >= MAX_LINE:
                        continue  # line full: ignore until Enter / Backspace / Ctrl-C / Ctrl-U
                    buf.append(ch)
                    w(ch)
                # every other control byte is ignored (sanitize() would drop it anyway)


def _close_or_kill(console, timeout=30.0):
    """Graceful close if the console lock frees up in time, else a lock-free hard kill
    (a hung command holding the lock must not block shutdown)."""
    if not console.lock.acquire(timeout=timeout):
        console.kill()
        return
    try:
        console.close()
    except Exception:  # noqa: BLE001
        console.kill()
    finally:
        console.lock.release()


async def serve(opts, host, port, host_key, authorized_keys=None, allow_no_auth=False, ready=None,
                max_sessions=DEFAULT_MAX_SESSIONS):
    """Run until SIGINT / SIGTERM, then shut down gracefully."""
    bridge = SSHBridge(opts, host, port, host_key, authorized_keys, allow_no_auth, max_sessions=max_sessions)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await bridge.start()
        if ready:
            ready(bridge)
        await stop.wait()
    finally:
        await bridge.shutdown()
    return bridge


def main_ssh(opts):
    try:
        check_auth_policy(opts.ssh_host, opts.ssh_authorized_keys, opts.ssh_allow_no_auth)
    except ValueError as e:
        print(f"tmk-ssh: {e}", file=sys.stderr)
        return 2
    from .policy import Denied
    from .userfs import PendingLines, StateLocked

    try:
        _serve(opts)
    except (StateLocked, PendingLines, Denied) as e:
        print(f"tmk-ssh: {e}", file=sys.stderr)
        return 2
    return 0


def _serve(opts):
    asyncio.run(serve(opts, opts.ssh_host, opts.ssh_port, opts.ssh_host_key, opts.ssh_authorized_keys, opts.ssh_allow_no_auth,
                      max_sessions=getattr(opts, "ssh_max_sessions", DEFAULT_MAX_SESSIONS)))
