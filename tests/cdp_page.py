"""A headless chromium driven over the DevTools protocol, standard library only: what tests/test_web_page.py needs to run the real page.

Never on anybody's screen (no DISPLAY, WAYLAND_DISPLAY or XAUTHORITY), a throwaway profile, and no address but loopback can be reached.
Every wait is on a condition (`Page.wait`), never a sleep."""
import base64
import contextlib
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
IN_PROCESS = ["--disable-features=IsolateSandboxedIframes"]      # a sandboxed frame (a face, an html card) stays in the page's process, so the debugger can run a script in it
MODS = {"alt": 1, "ctrl": 2, "meta": 4, "shift": 8}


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
    """One tab: `eval`, `wait`, real pointer and key input, screenshots. `errors` collects what the page threw or logged as an error."""

    def __init__(self, ws):
        self.ws, self.n, self.errors, self.events = ws, 0, [], []
        for m in ("Page.enable", "Runtime.enable", "Log.enable"):
            self.call(m)
        self.call("Emulation.setFocusEmulationEnabled", enabled=True)

    def _note(self, msg):
        p = msg.get("params", {})
        if msg.get("method") == "Runtime.exceptionThrown":
            d = p["exceptionDetails"]
            self.errors.append((d.get("exception") or {}).get("description") or d.get("text"))
        elif msg.get("method") == "Runtime.consoleAPICalled" and p.get("type") == "error":
            self.errors.append(" ".join(str(a.get("value", a.get("description"))) for a in p.get("args", [])))
        elif msg.get("method") == "Log.entryAdded" and p["entry"].get("level") == "error" and "Failed to load resource" not in p["entry"].get("text", ""):
            self.errors.append(p["entry"]["text"])
        else:
            self.events.append(msg)

    def send(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        return self.n

    def result(self, want, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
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
            raw = self.ws.recv(seconds or 0.001)
            while raw is not None:
                self._note(json.loads(raw))
                raw = self.ws.recv(0.001)
        except ConnectionError:         # the page closed itself (a pop-out whose window is gone does)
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
        raise AssertionError(f"timed out waiting for {what or js}\n  errors: {self.errors[-3:]}")

    def goto(self, url, width=1100, height=700):
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        self.call("Page.navigate", url=url)

    def resize(self, width, height):
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

    def rect(self, selector, nth=0):
        """The box of an element in the page's own pixels, or None."""
        return self.eval(f"(()=>{{const e=document.querySelectorAll({json.dumps(selector)})[{nth}];if(!e)return null;const r=e.getBoundingClientRect();"
                         "return {x:r.x,y:r.y,w:r.width,h:r.height,cx:r.x+r.width/2,cy:r.y+r.height/2}})()")

    # ---- real input ---------------------------------------------------------------------------------------------------------------
    def mouse(self, kind, x, y, **kw):
        return self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=kw.pop("button", "left"), clickCount=kw.pop("clicks", 1), **kw)

    def click(self, x, y, clicks=1):
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for k in range(clicks):
            self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=k + 1)
            self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=k + 1)

    def click_on(self, selector, nth=0, clicks=1):
        r = self.rect(selector, nth)
        assert r and r["w"] > 0, f"nothing to click: {selector}"
        self.click(r["cx"], r["cy"], clicks)

    def drag(self, x0, y0, x1, y1, steps=6, release=True):
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0)
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", clickCount=1)
        for k in range(1, steps + 1):
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0 + (x1 - x0) * k / steps, y=y0 + (y1 - y0) * k / steps, buttons=1)
        if release:
            self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1, button="left", clickCount=1)

    def key(self, key, code=None, mods=(), wait=True):
        """A key down and up as the browser sends them. `key` is a character or a name (Enter, F7, Escape ...); the call returns once both are handled."""
        m = sum(MODS[x] for x in mods)
        printable = len(key) == 1 and not (set(mods) & {"ctrl", "alt", "meta"})
        code = code or (f"Key{key.upper()}" if key.isalpha() and len(key) == 1 else f"Digit{key}" if key.isdigit() and len(key) == 1 else key)
        vk = {"Enter": 13, "Escape": 27, "Tab": 9, "Backspace": 8, "ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40, " ": 32}.get(key)
        if vk is None:
            vk = 111 + int(key[1:]) if key[0] == "F" and key[1:].isdigit() else ord(key.upper()) if len(key) == 1 and key.isalnum() else 0      # a sign has no such code: "." would be Delete
        base = {"key": key, "code": code, "modifiers": m, "windowsVirtualKeyCode": vk}
        down = self.send("Input.dispatchKeyEvent", type="keyDown", **base, **({"text": key} if printable else {}))
        up = self.send("Input.dispatchKeyEvent", type="keyUp", **base)
        if wait:
            self.result(down)
            self.result(up)
        return down, up

    def type(self, text):
        """Fast typing: every key is sent before the first answer is read."""
        ids = [i for ch in text for i in self.key("\r" if ch == "\n" else ch, wait=False)]
        for i in ids:
            self.result(i)

    def shot(self, path):
        Path(path).write_bytes(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))


class Browser:
    """One chromium with a throwaway profile in `profile`; `page()` opens a tab. `close()` kills it and removes the profile."""

    def __init__(self, profile, flags=()):
        self.profile = Path(profile)
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")}
        env["HOME"] = str(self.profile.parent)
        self.proc = subprocess.Popen([CHROMIUM, *FLAGS, *flags, f"--user-data-dir={self.profile}", "about:blank"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.port, mark = None, self.profile / "DevToolsActivePort"
        end = time.monotonic() + 15
        while time.monotonic() < end and self.port is None:
            if self.proc.poll() is not None:
                raise RuntimeError("chromium did not start")
            if mark.exists() and mark.read_text().strip():
                self.port, self.path = int(mark.read_text().split()[0]), mark.read_text().split()[1]
            else:
                time.sleep(0.02)
        if self.port is None:
            self.close()
            raise RuntimeError("chromium opened no debugging port")
        self.ws = WS(f"ws://127.0.0.1:{self.port}{self.path}")
        self.pages = []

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

    def targets(self):
        """The ids of the open tabs."""
        return {t["targetId"] for t in self._call("Target.getTargets")["targetInfos"] if t["type"] == "page"}

    def _open(self, target, width, height):
        p = Page(WS(f"ws://127.0.0.1:{self.port}/devtools/page/{target}"))
        p.target = target
        if width:
            p.resize(width, height)
        self.pages.append(p)
        return p

    def page(self, width=1100, height=700):
        return self._open(self._call("Target.createTarget", url="about:blank")["targetId"], width, height)

    def attach(self, before, timeout=10):
        """The tab that a page opened since `before` (a pop-out): as a Page, at the size it has."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            new = self.targets() - before
            if new:
                return self._open(new.pop(), 0, 0)
            time.sleep(0.02)
        raise AssertionError("no new tab opened")

    def drop(self, page):
        self.pages.remove(page)
        page.ws.close()
        with contextlib.suppress(TimeoutError):                    # a tab that closed itself is gone already
            self._call("Target.closeTarget", targetId=page.target)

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
