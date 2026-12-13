"""`run.py --ui`: the local web frontend of the cockpit. It only renders Cockpit events and forwards what the user does.

This page can run commands (a prompt line, a form callback), so the server is built like a small password-protected
service even though it listens on loopback only:
  * 127.0.0.1 only, a random token per start, `Host` and `Origin` checked (DNS rebinding, cross-site POST);
  * the token is handed over in the URL *fragment* (`/#token=...`): a fragment is never sent to the server, never in a
    Referer and never in a log. The page moves it into sessionStorage and strips it from the address bar. It travels in
    an `X-TMK-Token` header, so no URL anywhere carries it. The static files and `/theme.css` hold nothing secret and need no token;
  * only `application/json` POSTs, 20 MB body cap, strict CSP, no inline script anywhere;
  * `html` blocks of a payload are served from `/frame/<id>`, not srcdoc: a srcdoc document inherits its parent's CSP, so
    the page's `script-src 'self'` would silence the mini-app's inline script. The frame has its own CSP (inline script
    and style, `data:` images, no network) plus `sandbox allow-scripts`: an opaque origin that can only postMessage up.

Slow clients cannot stall a turn: the cockpit's subscriber only does `put_nowait` into a bounded queue per SSE client; a
client that falls behind is cut off and reconnects with Last-Event-ID, which replays from `Cockpit.events(since)`."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import queue
import re
import secrets
import sys
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import theme as themes
from .cockpit import Busy
from .metrics import Metrics
from .ui_schema import UIError

WEB = Path(__file__).parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
MAX_BODY = 20 * 1024 * 1024
MAX_LINE, MAX_ATTACH, MAX_FRAMES, CLIENT_QUEUE = 10_000, 8, 64, 512
_STOP, _DROP = object(), object()
_MIME = re.compile(r"^[A-Za-z0-9][\w.+-]*/[\w.+-]+$")

PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src 'self'; "
            "base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors 'none'")
# What a mini-app may do: run its own inline script and style, show data: images, talk to nobody.
FRAME_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; "
             "webrtc 'block'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts")
# CSP has no working `webrtc` directive in Chromium 153 or 159 (it logs "unrecognized"), and ICE/STUN packets ignore connect-src, so
# the frame's script loses RTCPeerConnection before any of its own code runs. A frame it makes is cross-origin (opaque) and cannot lend it
# back.
FRAME_HEAD = ('<!doctype html><meta charset="utf-8"><script>window.tmk={call:function(n,v){parent.postMessage('
              '{tmk:"call",name:String(n),values:v||{}},"*")}};'
              'for(var n of["RTCPeerConnection","webkitRTCPeerConnection"])Object.defineProperty(window,n,{value:undefined})</script>')


class HTTPError(Exception):
    def __init__(self, code, why):
        super().__init__(why)
        self.code, self.why = code, why


class _Client:
    """One SSE connection: a bounded queue the turn thread can fill without ever blocking."""

    def __init__(self):
        self.q, self.dropped = queue.Queue(CLIENT_QUEUE), False

    def push(self, item):
        if self.dropped:
            return
        try:
            self.q.put_nowait(item)
        except queue.Full:                      # fell behind: drop the backlog and end the stream; it reconnects and replays
            self.dropped = True
            while True:
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    break
            self.q.put_nowait(_DROP)


class WebUI:
    """WebUI(cockpit, port=8765).start() / .stop(); .url carries the token. port=0 picks a free port (tests)."""

    grace = 0.3        # how long a submit waits to learn that the turn was refused (busy, undeclared callback)
    heartbeat = 15.0   # seconds between SSE comments, so a vanished client is noticed
    theme_poll = 2.0   # seconds between looks at the Omarchy theme files (a few stat() calls)

    def __init__(self, cockpit, port=8765):
        self.cockpit, self.token = cockpit, secrets.token_urlsafe(24)
        self._want_port, self._server, self._thread, self._unsub = port, None, None, None
        self._clients, self._lock, self._stopped = [], threading.Lock(), threading.Event()
        self._frames = OrderedDict()
        self.metrics = None
        # The theme watcher is built on first use: its first poll runs `omarchy font current`, which must not slow the constructor.
        self._theme_lock, self._watcher, self._theme_at, self._theme = threading.Lock(), None, 0.0, ("", "")

    @property
    def port(self):
        return self._server.server_address[1]

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/#token={self.token}"

    def start(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", self._want_port), _Handler)
        self._server.daemon_threads, self._server.ui = True, self
        self.metrics = Metrics(self.cockpit)       # before the fan-out: a page told of `done` finds its figures already counted
        self._unsub = self.cockpit.subscribe(self._fan_out)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True, name="webui")
        self._thread.start()
        return self

    def stop(self):
        self._stopped.set()
        if self._unsub:
            self._unsub()
        if self.metrics:
            self.metrics.close()
        with self._lock:
            for c in self._clients:
                c.push(_STOP)
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(2)

    def _fan_out(self, event):
        with self._lock:
            for c in self._clients:
                c.push(event)

    def _add_client(self):
        c = _Client()
        with self._lock:
            self._clients.append(c)
        return c

    def _drop_client(self, c):
        with self._lock:
            if c in self._clients:
                self._clients.remove(c)

    def theme(self):
        """(stylesheet, stamp) of the Omarchy theme: ("", "") off Omarchy. The stamp changes when the stylesheet does."""
        with self._theme_lock:
            now = time.monotonic()
            if self._watcher is not None and now - self._theme_at < self.theme_poll:
                return self._theme
            self._theme_at = now            # of the last look, not of the last request: several tabs must not keep postponing it
            if self._watcher is None:
                self._watcher, changed = themes.Watcher(fonts=True), True
            else:
                changed = self._watcher.poll()
            if changed:
                css = themes.css(self._watcher.theme)
                self._theme = (css, hashlib.sha256(css.encode()).hexdigest()[:10] if css else "")
            return self._theme

    def add_frame(self, html):
        fid = secrets.token_urlsafe(16)
        with self._lock:
            self._frames[fid] = html
            while len(self._frames) > MAX_FRAMES:
                self._frames.popitem(last=False)
        return fid

    def start_turn(self, fn, *args):
        """Runs a turn in a thread. Waits `grace` seconds so a refusal (Busy, UIError) can still be answered as 409/400;
        a turn still running after that is simply 202 and its outcome arrives as events."""
        box = {}

        def run():
            try:
                box["done"] = fn(*args)
            except BaseException as e:      # noqa: BLE001  a turn thread must never die silently
                box["err"] = e
                if not isinstance(e, (Busy, UIError)):
                    print(f"webui: turn failed: {e!r}", file=sys.stderr)

        t = threading.Thread(target=run, daemon=True, name="webui-turn")
        t.start()
        t.join(self.grace)
        err = box.get("err")
        if isinstance(err, Busy):
            raise HTTPError(409, "A turn is already running. Wait for it or press Stop.")
        if isinstance(err, UIError):
            raise HTTPError(400, str(err))
        if err is not None:
            raise HTTPError(500, "The turn failed; see the terminal for details.")


def serve(cockpit, port=8765):
    """Prints the URL (opens nothing) and blocks until Ctrl+C."""
    ui = WebUI(cockpit, port).start()
    print(f"tmk-os web UI: {ui.url}\n(only this machine can reach it; Ctrl+C to stop)", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        ui.stop()


def _attachments(raw):
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_ATTACH:
        raise HTTPError(400, f"Attach at most {MAX_ATTACH} files.")
    from .brains import Attachment
    out = []
    for a in raw:
        if not (isinstance(a, dict) and all(isinstance(a.get(k), str) for k in ("name", "mime", "data"))):
            raise HTTPError(400, "Each attachment needs a name, a mime type and base64 data.")
        if not _MIME.match(a["mime"]):
            raise HTTPError(400, f"{a['name'][:60]!r} has an invalid mime type.")
        try:
            data = base64.b64decode(a["data"], validate=True)
        except (binascii.Error, ValueError):
            raise HTTPError(400, f"{a['name'][:60]!r} is not valid base64.") from None
        name = re.sub(r"[\x00-\x1f\x7f/\\]", "_", a["name"]).strip(". ")[:120] or "file"
        out.append(Attachment(name, a["mime"], data))
    return tuple(out)


class _Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "tmk-webui", ""
    timeout = 30                    # a stalled client cannot hold a thread for ever

    def log_message(self, *a):      # quiet: the console belongs to the cockpit
        pass

    # ---- plumbing -------------------------------------------------------------------------------------------------
    @property
    def ui(self):
        return self.server.ui

    def _send(self, code, body=b"", ctype="application/json", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, default=str).encode())

    def _check_host(self):
        port = self.ui.port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise HTTPError(403, "This host name is not allowed.")

    def _check_origin(self):
        o = self.headers.get("Origin")
        port = self.ui.port
        if o is not None and o not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            raise HTTPError(403, "Requests from other sites are not allowed.")

    def _check_token(self):
        got = self.headers.get("X-TMK-Token", "")
        if not hmac.compare_digest(got.encode(), self.ui.token.encode()):
            raise HTTPError(401, "The token is missing or wrong. Open the URL printed at start.")

    def _body(self):
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            raise HTTPError(415, "Send application/json.")
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise HTTPError(411, "Content-Length is required.") from None
        if n < 0 or n > MAX_BODY:
            raise HTTPError(413, "The request is over 20 MB.")
        try:
            obj = json.loads(self.rfile.read(n) or b"null")
        except ValueError:
            raise HTTPError(400, "The request body is not valid JSON.") from None
        if not isinstance(obj, dict):
            raise HTTPError(400, "The request body must be a JSON object.")
        return obj

    def _dispatch(self, method):
        try:
            self._check_host()
            u = urlsplit(self.path)
            path, query = u.path, parse_qs(u.query)
            if method == "GET" and path in STATIC:
                name, ctype = STATIC[path]
                return self._send(200, (WEB / name).read_bytes(), ctype, [("Content-Security-Policy", PAGE_CSP),
                                                                          ("X-Frame-Options", "DENY")])
            if method == "GET" and path == "/theme.css":     # the palette and font of the desktop: nothing secret, but not for other sites
                return self._send(200, self.ui.theme()[0].encode(), "text/css; charset=utf-8", [
                    ("Content-Security-Policy", PAGE_CSP), ("X-Frame-Options", "DENY"), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path.startswith("/frame/"):
                html = self.ui._frames.get(path[7:])
                if html is None:
                    raise HTTPError(404, "No such frame.")
                return self._send(200, (FRAME_HEAD + html).encode(), "text/html; charset=utf-8", [("Content-Security-Policy", FRAME_CSP)])
            if not path.startswith("/api/"):
                raise HTTPError(404, "Not found.")
            self._check_origin()
            self._check_token()
            route = getattr(self, "api_" + path[5:], None) if re.fullmatch(r"[a-z_]+", path[5:]) else None
            if route is None:
                raise HTTPError(404, "Not found.")
            if method != route.method:
                raise HTTPError(405, f"Use {route.method} for this address.")
            if method == "POST":
                route(self._body())
            else:
                route(query)
        except HTTPError as e:
            self._json({"error": e.why}, e.code)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as e:      # noqa: BLE001  a bug in a handler is a 500, never a dead thread
            print(f"webui: {self.path}: {e!r}", file=sys.stderr)
            try:
                self._json({"error": "Something went wrong in the server; see the terminal."}, 500)
            except OSError:
                pass

    def do_GET(self):
        self._dispatch("GET")

    do_HEAD = do_GET

    def do_POST(self):
        self._dispatch("POST")

    # ---- API ------------------------------------------------------------------------------------------------------
    def _guard(self, fn, *args):
        """Cockpit refusals that are the caller's fault become a 400 with the cockpit's own sentence."""
        try:
            return fn(*args)
        except (ValueError, KeyError, LookupError) as e:
            why = str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)
            raise HTTPError(400, why or "The request was refused.") from None

    def api_events(self, q):
        ui, cockpit = self.ui, self.ui.cockpit
        try:
            since = max(int(q.get("since", ["0"])[0] or 0), int(self.headers.get("Last-Event-ID") or 0))
        except ValueError:
            raise HTTPError(400, "since must be a number.") from None
        client = ui._add_client()      # live events queue up from now on; the replay below fills the gap
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Referrer-Policy", "no-referrer"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            last = since
            for ev in cockpit.events(since):
                if ev["id"] > last:
                    self._sse(ev)
                    last = ev["id"]
            self.wfile.write(b"event: ready\ndata: {}\n\n")
            while not ui._stopped.is_set():
                try:
                    ev = client.q.get(timeout=ui.heartbeat)
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    continue
                if ev is _STOP or ev is _DROP:
                    break
                if ev["id"] > last:
                    self._sse(ev)
                    last = ev["id"]
        except OSError:                 # the client left (BrokenPipe, reset, write timeout)
            pass
        finally:
            ui._drop_client(client)
        self.close_connection = True

    api_events.method = "GET"

    def _sse(self, ev):
        self.wfile.write(f"id: {ev['id']}\ndata: {json.dumps(ev, default=str)}\n\n".encode())

    def api_state(self, q):
        c = self.ui.cockpit
        scores = getattr(c, "scores", None) or getattr(getattr(c, "router", None), "scores", None)   # the router owns the scorecard
        self._json({"telemetry": c.telemetry(), "history": list(c.history), "pins": c.pins(),
                    "scores": scores() if callable(scores) else [], "theme": self.ui.theme()[1]})

    api_state.method = "GET"

    def api_stats(self, q):
        c = self.ui.cockpit
        layers = getattr(c, "layers", None)
        self._json({"stats": self.ui.metrics.snapshot(), "telemetry": c.telemetry(),
                    "layers": layers() if callable(layers) else {"layers": [], "tools": []}})

    api_stats.method = "GET"

    def api_complete(self, q):
        text = q.get("text", [""])[0][:MAX_LINE]
        self._json({"candidates": list(self.ui.cockpit.complete(text))})

    api_complete.method = "GET"

    def api_submit(self, body):
        line = body.get("line")
        if not isinstance(line, str) or not line.strip():
            raise HTTPError(400, "Type something to send.")
        if len(line) > MAX_LINE:
            raise HTTPError(400, f"A line can be at most {MAX_LINE} characters.")
        self.ui.start_turn(self.ui.cockpit.submit, line, _attachments(body.get("attachments")))
        self._json({"started": True}, 202)

    api_submit.method = "POST"

    def api_ui_event(self, body):
        ui, block, event, values = body.get("ui"), body.get("block"), body.get("event"), body.get("values", {})
        if ui is None or isinstance(ui, (dict, list, bool)) or not isinstance(block, int) or isinstance(block, bool):
            raise HTTPError(400, "ui and block are required.")
        if not (event is None or isinstance(event, str)) or not isinstance(values, dict):
            raise HTTPError(400, "event must be a string and values an object.")
        self.ui.start_turn(self.ui.cockpit.ui_event, ui, block, event, values)
        self._json({"started": True}, 202)

    api_ui_event.method = "POST"

    def api_cancel(self, body):
        self._json({"cancelled": bool(self.ui.cockpit.cancel())})

    api_cancel.method = "POST"

    def _name(self, body):
        n = body.get("name")
        if not isinstance(n, str) or not n.strip():
            raise HTTPError(400, "A name is required.")
        return n

    def api_pin(self, body):
        ui = body.get("ui")
        if ui is None or isinstance(ui, (dict, list, bool)):
            raise HTTPError(400, "ui is required.")
        self._guard(self.ui.cockpit.pin, ui, self._name(body))
        self._json({"pins": self.ui.cockpit.pins()})

    api_pin.method = "POST"

    def api_unpin(self, body):
        self._guard(self.ui.cockpit.unpin, self._name(body))
        self._json({"pins": self.ui.cockpit.pins()})

    api_unpin.method = "POST"

    def api_open(self, body):
        self._json(self._guard(self.ui.cockpit.open_pin, self._name(body)) or {})

    api_open.method = "POST"

    def api_frame(self, body):
        html = body.get("html")
        if not isinstance(html, str) or not html or len(html) > 256 * 1024:
            raise HTTPError(400, "html must be a string of at most 256 KB.")
        self._json({"id": self.ui.add_frame(html)})

    api_frame.method = "POST"
