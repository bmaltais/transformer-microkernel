"""A headless chromium driven over the DevTools protocol, standard library only: what tmk/shot.py photographs the desktop with and what the tests of /desk/ (tests/cdp_page.py, test_desk_*.py) run the real page with.

Never on anybody's screen (no DISPLAY, WAYLAND_DISPLAY or XAUTHORITY), a throwaway profile, and no address but loopback can be reached.
Every wait is on a condition (`Page.wait`), never a sleep."""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

CHROMIUM = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
FLAGS = ["--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-component-update",
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
         "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1", "--remote-debugging-port=0"]
START = 15      # seconds chromium has to open its debugging port


class WS:
    """The client end of one WebSocket (RFC 6455): text frames, no extensions."""

    def __init__(self, url, timeout=10):
        u = urlsplit(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buf = b""
        head = self._until(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise OSError(f"no websocket: {head[:80]!r}")

    def _until(self, mark):
        while mark not in self.buf:
            self._more()
        out, _, self.buf = self.buf.partition(mark)
        return out

    def _more(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("the browser closed the connection")
        self.buf += chunk

    def _take(self, n):
        while len(self.buf) < n:
            self._more()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text):
        data = text.encode()
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self, timeout):
        """The next text message, or None when none comes in `timeout` seconds."""
        self.sock.settimeout(timeout)
        parts = []
        try:
            while True:
                b0, b1 = self._take(2)
                n = b1 & 0x7F
                n = struct.unpack(">H", self._take(2))[0] if n == 126 else struct.unpack(">Q", self._take(8))[0] if n == 127 else n
                data = self._take(n)
                if b0 & 0x0F == 8:
                    raise ConnectionError("the browser closed the page")
                if b0 & 0x0F in (0, 1, 2):
                    parts.append(data)
                    if b0 & 0x80:
                        return b"".join(parts).decode()
        except TimeoutError:
            return None

    def close(self):
        self.sock.close()


class Page:
    """One tab: `eval`, `wait`, screenshots. `events` holds what the page has said (`_note`: a test keeps its errors apart); `halt`, an Event, ends every call of the tab once it is set."""

    def __init__(self, ws):
        self.ws, self.n, self.events, self.halt = ws, 0, [], None
        self.call("Page.enable")

    def _note(self, msg):
        self.events.append(msg)

    def send(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        return self.n

    def result(self, want, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.halt and self.halt.is_set():
                raise RuntimeError("the picture is not wanted any more")
            raw = self.ws.recv(max(0.01, end - time.monotonic()))
            if raw is None:
                break
            msg = json.loads(raw)
            if msg.get("id") == want:
                if "error" in msg:
                    raise RuntimeError(f"{msg['error']}")
                return msg["result"]
            self._note(msg)
        raise TimeoutError(f"no answer to call {want}")

    def call(self, method, **params):
        return self.result(self.send(method, **params))

    def pump(self, seconds=0.0):
        """Read what the page has said (errors, logs) without asking for anything."""
        try:
            raw, end = self.ws.recv(seconds or 0.001), time.monotonic() + max(seconds, 0.5)
            while raw is not None and time.monotonic() < end and not (self.halt and self.halt.is_set()):      # (bounded: a page that never stops talking cannot keep a shot's lock)
                self._note(json.loads(raw))
                raw = self.ws.recv(0.001)
        except ConnectionError:         # the page closed itself
            pass

    def eval(self, js, timeout=10):
        """The value of a JS expression (a promise is awaited); an exception in it is an AssertionError carrying the page's text."""
        r = self.call("Runtime.evaluate", expression=js, awaitPromise=True, returnByValue=True, timeout=int(timeout * 1000))
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise AssertionError(f"in the page: {(d.get('exception') or {}).get('description') or d.get('text')}\n  {js[:200]}")
        return r["result"].get("value")

    def wait(self, js, timeout=5, what=""):
        """Poll a JS expression until it is truthy; returns its value. The poll is in the page, so it costs one round trip."""
        end, last = time.monotonic() + timeout, None
        while time.monotonic() < end:
            last = self.eval(f"(async()=>{{const t=Date.now()+400;do{{const v=await (async()=>({js}))();if(v)return {{v:v instanceof Node?true:v}};"
                             "await new Promise(r=>setTimeout(r,15))}while(Date.now()<t);return null})()", timeout + 2)
            if last:
                return last["v"]
        raise AssertionError(f"timed out waiting for {what or js}")

    def resize(self, width, height):
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

    def rect(self, selector, nth=0):
        """The box of an element in the page's own pixels, or None."""
        return self.eval(f"(()=>{{const e=document.querySelectorAll({json.dumps(selector)})[{nth}];if(!e)return null;const r=e.getBoundingClientRect();"
                         "return {x:r.x,y:r.y,w:r.width,h:r.height,cx:r.x+r.width/2,cy:r.y+r.height/2}})()")

    def shot(self, path=None, **clip):
        """The page as a PNG (written to `path` when given); `clip`: x, y, width, height, scale of the part to take."""
        png = base64.b64decode(self.call("Page.captureScreenshot", format="png", **({"clip": {"scale": 1, **clip}, "captureBeyondViewport": False} if clip else {}))["data"])
        path and Path(path).write_bytes(png)
        return png


class Browser:
    """One chromium with a throwaway profile in `profile`; `page()` opens a tab. `close()` kills it and removes the profile."""

    page_class = Page

    def __init__(self, profile, flags=()):
        self.profile, self.pages = Path(profile), []
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")}
        env["HOME"] = str(self.profile.parent)
        self.proc = subprocess.Popen([CHROMIUM, *FLAGS, *flags, f"--user-data-dir={self.profile}", "about:blank"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.port, mark = None, self.profile / "DevToolsActivePort"
        try:      # (a chromium that does not come up, or does not answer, is stopped before the error goes on)
            end = time.monotonic() + START
            while time.monotonic() < end and self.port is None:
                if self.proc.poll() is not None:
                    raise RuntimeError("chromium did not start")
                if mark.exists() and mark.read_text().strip():
                    self.port, self.path = int(mark.read_text().split()[0]), mark.read_text().split()[1]
                else:
                    time.sleep(0.02)
            if self.port is None:
                raise RuntimeError("chromium opened no debugging port")
            self.ws = WS(f"ws://127.0.0.1:{self.port}{self.path}")
        except Exception:
            self.close()
            raise

    def _call(self, method, **params):
        self.n = getattr(self, "n", 0) + 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            raw = self.ws.recv(10)
            if raw is None:
                raise TimeoutError(method)
            msg = json.loads(raw)
            if msg.get("id") == self.n:
                return msg.get("result", {})

    def page(self, width=1100, height=700):
        target = self._call("Target.createTarget", url="about:blank")["targetId"]
        p = self.page_class(WS(f"ws://127.0.0.1:{self.port}/devtools/page/{target}"))
        p.target = target
        if width:
            p.resize(width, height)
        self.pages.append(p)
        return p

    def close(self):
        for p in self.pages:
            p.ws.close()
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        shutil.rmtree(self.profile, ignore_errors=True)
