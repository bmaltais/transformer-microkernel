"""`run.py --ui`: the local web frontend of the cockpit. It only renders Cockpit events and forwards what the user does.

This page can run commands (a prompt line, a form callback), so the server is built like a small password-protected
service even though it listens on loopback only:
  * 127.0.0.1 only, a random token per start, `Host` and `Origin` checked (DNS rebinding, cross-site POST);
  * the token is handed over in the URL *fragment* (`/#token=...`): a fragment is never sent to the server, never in a
    Referer and never in a log. The page moves it into sessionStorage and strips it from the address bar. It travels in
    an `X-TMK-Token` header, so no URL anywhere carries it. The static files and `/theme.css` hold nothing secret and need no token;
  * only `application/json` POSTs, 20 MB body cap, strict CSP, no inline script and no inline style attribute anywhere;
  * `html` blocks of a payload are served from `/frame/<id>`, not srcdoc: a srcdoc document inherits its parent's CSP, so
    the page's `script-src 'self'` would silence the mini-app's inline script. The frame has its own CSP (inline script
    and style, `data:` images, no network) plus `sandbox allow-scripts`: an opaque origin that can only postMessage up.

The windows of the desktop (tmk/desktop.py) reach the page as a named SSE event `desk` without an `id` (a replay with Last-Event-ID
touches only the cockpit's events; after every (re)connect the page asks `/api/desk` for a snapshot). A client names a window id, a
`rev`, a block id, an item index, a key, form values or the size of a window's body (columns and rows) and nothing else: never a command, an expression or a handler name; every field
is checked for type and size here and the desktop checks the rest. A pop-out is a second page of the same origin (`/#popout=w3`) whose own
event stream holds the desktop's slot and frees it when the stream ends.

Slow clients cannot stall a turn: the cockpit's subscriber only does `put_nowait` into a bounded queue per SSE client; a
client that falls behind is cut off and reconnects with Last-Event-ID, which replays from `Cockpit.events(since)`."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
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

from . import bar, composer, face
from . import style as styles
from .apps import SIZE_MAX
from .cockpit import Busy
from .metrics import Metrics
from .ui_schema import UIError

WEB = Path(__file__).parent / "web"
JS, CSS = "text/javascript; charset=utf-8", "text/css; charset=utf-8"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", JS), "/desktop.js": ("desktop.js", JS), "/geometry.js": ("geometry.js", JS), "/blocks.js": ("blocks.js", JS), "/blocks-page.js": ("blocks-page.js", JS),
          "/style.css": ("style.css", CSS), "/desktop.css": ("desktop.css", CSS)}
DESK = WEB / "desk"      # the new desktop (desktop/build.sh builds it): static files under /desk/
DESK_TYPES = {".html": "text/html; charset=utf-8", ".js": JS, ".css": CSS, ".svg": "image/svg+xml", ".webp": "image/webp", ".png": "image/png",
              ".woff2": "font/woff2", ".json": "application/json", ".md": "text/markdown; charset=utf-8"}
MAX_BODY = 20 * 1024 * 1024
MAX_LINE, MAX_ATTACH, MAX_FRAMES, CLIENT_QUEUE = 10_000, 8, 64, 512       # MAX_LINE: what a completion looks at (a text sent is bounded by composer.MAX_TEXT)
MAX_VALUES, MAX_TEXT = 64, 8192
_STOP, _DROP = object(), object()
_MIME = re.compile(r"^[A-Za-z0-9][\w.+-]*/[\w.+-]+$")
_WIN = re.compile(r"w\d{1,9}")
_APP = re.compile(r"[a-z][a-z0-9_]{0,15}|pin:[a-z0-9_-]{1,40}|ui:u\d{1,9}")      # what a window is opened by: an app, a pin, a drawn UI
_KEYNAME = re.compile(r"[!-~]{1,16}")
_FKEY = re.compile(r"f[2-9]")
_TARGET = re.compile(r"none|default|help|stats|canvas|brains|layers|apps|quit|app:[a-z][a-z0-9_]{0,15}|pin:[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")

PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src 'self'; "
            "base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors 'none'")
DESK_CSP = PAGE_CSP.replace("img-src", "font-src 'self'; img-src")      # the new desktop's own fonts, and nothing more
# What a mini-app may do: run its own inline script and style, show data: images, talk to nobody.
FRAME_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; "
             "webrtc 'block'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts")
# CSP has no working `webrtc` directive in Chromium 153 or 159 (it logs "unrecognized"), and ICE/STUN packets ignore connect-src, so
# the frame's script loses RTCPeerConnection before any of its own code runs. A frame it makes is cross-origin (opaque) and cannot lend it
# back.
# Nor does CSP stop a connection that carries no request: `<link rel="preconnect">`, a DNS prefetch and a navigation away reach a host that the
# frame names, and the name itself can hold data. `Connection-Allowlist: ()` allows none (Chromium; a browser that does not know the header ignores it).
FRAME_HEADERS = [("Content-Security-Policy", FRAME_CSP), ("Connection-Allowlist", "()"), ("X-DNS-Prefetch-Control", "off")]
FRAME_HEAD = ('<!doctype html><meta charset="utf-8"><script>window.tmk={call:function(n,v){parent.postMessage('
              '{tmk:"call",name:String(n),values:v||{}},"*")}};'
              'for(const n of["RTCPeerConnection","webkitRTCPeerConnection"])Object.defineProperty(window,n,{value:undefined})</script>')


_DREW = {"id", "x", "y", "w", "h", "out", "cut"}


class HTTPError(Exception):
    def __init__(self, code, why):
        super().__init__(why)
        self.code, self.why = code, why


class _Named:
    """A named SSE event without an id: what the desktop says. It is never replayed."""

    def __init__(self, name, data):
        self.name, self.data = name, data


class _Client:
    """One SSE connection: a bounded queue the turn thread can fill without ever blocking. `popout` is the window of a pop-out's stream:
    it gets that window's messages and the page-wide ones, and none of the cockpit's events."""

    def __init__(self, popout=None):
        self.q, self.dropped, self.popout = queue.Queue(CLIENT_QUEUE), False, popout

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


class _BarAnswers:
    """The input bar for the page (`GET /api/bar?text=`): one `bar.Bar` of this server, started by the first ask (and again after `:bar on`), whose answer for a text is waited
    for at most WAIT seconds; an empty answer says nothing is offered (the bar is off, something waits for the user's word, the tool had no answer, a newer text came).
    A bar that turned itself off stays off until the server restarts, as the terminal's does for its session."""
    WAIT = 1.5

    def __init__(self, cockpit):
        self.cockpit, self.bar, self.lock, self.want = cockpit, None, threading.Lock(), None      # want: [text, event, offer] of the newest ask

    def _said(self, o):
        if isinstance(o, str):      # it turned itself off
            self.bar = False
            self.cockpit._emit("output", record=False, text=o, cmd=":bar", tokens=0, seconds=0)
            return
        with self.lock:
            if self.want and self.want[0] == o.text:
                self.want[2] = o
                self.want[1].set()

    def ask(self, text):
        with self.lock:
            on = getattr(self.cockpit, "bar_on", False)
            if self.bar and not on:
                self.bar.stop()
                self.bar = None
            if on and self.bar is None:
                self.bar = bar.Bar(self.cockpit, self._said)
            if not self.bar:
                return {}
            self.want = want = [text, threading.Event(), None]
        self.bar.offer(text)
        want[1].wait(self.WAIT)
        o = want[2]
        return {"ghost": o.ghost, "hint": o.hint} if o else {}

    def close(self):
        if self.bar:
            self.bar.stop()


class WebUI:
    """WebUI(cockpit, port=8765).start() / .stop(); .url carries the token. port=0 picks a free port (tests)."""

    grace = 0.3        # how long a submit waits to learn that the turn was refused (busy, undeclared callback)
    heartbeat = 15.0   # seconds between SSE comments, so a vanished client is noticed
    theme_poll = 2.0   # seconds between looks at the Omarchy theme files (a few stat() calls)
    popout_grace = 3.0   # how long a pop-out keeps its slot after its event stream ended (a reconnect is not a leave)
    popout_wait = 15.0   # how long a slot asked for waits for the pop-out's stream to come

    def __init__(self, cockpit, port=8765):
        self.cockpit, self.token = cockpit, secrets.token_urlsafe(24)
        self._want_port, self._server, self._thread, self._unsub, self._desk_unsub = port, None, None, None, None
        self._clients, self._lock, self._stopped = [], threading.Lock(), threading.Event()
        self._frames = OrderedDict()
        self._pops, self._pop_timers = {}, {}          # window id -> open pop-out streams; window id -> the timer that frees its slot
        self.metrics, self.bar = None, _BarAnswers(cockpit)
        # The look is built on first use: its first poll runs `omarchy font current`, which must not slow the constructor.
        self._theme_lock, self._look, self._theme_at, self._theme = threading.Lock(), None, 0.0, ("", "")

    @property
    def desk(self):
        """The cockpit's Desktop, or None (a cockpit without one keeps the page as it was, without windows)."""
        return getattr(self.cockpit, "desktop", None)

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
        if self.desk is not None:
            self._desk_unsub = self.desk.subscribe(self._desk_out)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True, name="webui")
        self._thread.start()
        return self

    def stop(self):
        self._stopped.set()
        for unsub in (self._unsub, self._desk_unsub):
            if unsub:
                unsub()
        if self.metrics:
            self.metrics.close()
        self.bar.close()
        with self._lock:
            for c in self._clients:
                c.push(_STOP)
            for t in self._pop_timers.values():
                t.cancel()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(2)

    def _fan_out(self, event):
        with self._lock:
            for c in self._clients:
                if c.popout is None:
                    c.push(event)

    def _desk_out(self, msg):
        """A message of the desktop to every page, as one named event (serialized once). Never blocks: a client's queue is bounded."""
        if msg.get("type") == "look":       # the style changed: the page needs the stylesheet's new stamp and the tokens with it
            msg = {"type": "look", **self.look_info(force=True)}
        data = json.dumps(msg, default=str)
        about = msg.get("win")
        about = about.get("win") if isinstance(about, dict) else about      # `open` carries the window, `frame` and `close` its id
        with self._lock:
            for c in self._clients:
                if c.popout is None or about is None or about == c.popout:
                    c.push(_Named("desk", data))

    def _add_client(self, popout=None):
        c = _Client(popout)
        with self._lock:
            self._clients.append(c)
            self.desk and self.desk.drawers(1)      # a page that is open can draw: a brain's change of an app waits for its report
        return c

    def _drop_client(self, c):
        with self._lock:
            if c in self._clients:
                self._clients.remove(c)
                self.desk and self.desk.drawers(-1)

    # ---- pop-outs: the slot of the desktop is held by the pop-out's event stream ---------------------------------------------------
    def popout_open(self, win):
        """A pop-out page's stream begins: the window must have (or get) a slot of the policy's cap."""
        desk = self.desk
        if desk is None or not desk.popout(win):
            raise HTTPError(409, "No pop-out is allowed for this window (the policy's popouts, or the window is gone).")
        with self._lock:
            self._pops[win] = self._pops.get(win, 0) + 1
            if t := self._pop_timers.pop(win, None):
                t.cancel()

    def popout_end(self, win):
        with self._lock:
            self._pops[win] = max(0, self._pops.get(win, 1) - 1)
        self._popout_later(win, self.popout_grace)

    def _popout_later(self, win, delay):
        """The slot of `win` is freed after `delay` seconds unless a pop-out stream is open (or came) by then."""
        t = threading.Timer(delay, self._popout_free, [win])
        t.daemon = True
        with self._lock:
            if old := self._pop_timers.get(win):
                old.cancel()
            if not self._stopped.is_set():
                self._pop_timers[win] = t
                t.start()

    def _popout_free(self, win):
        with self._lock:
            if self._pops.get(win, 0) > 0:
                return
            self._pop_timers.pop(win, None)
            self._pops.pop(win, None)
        if self.desk is not None:
            self.desk.popin(win)

    # ---- the look ------------------------------------------------------------------------------------------------------------------
    def theme(self, force=False):
        """(stylesheet, stamp) of the look (Omarchy's theme and style.tmk): ("", "") when there is neither. The stamp changes when the stylesheet
        or a token of the windows does. `force` looks now, whatever the poll interval."""
        with self._theme_lock:
            now = time.monotonic()
            if self._look is not None and not force and now - self._theme_at < self.theme_poll:
                return self._theme
            self._theme_at = now            # of the last look, not of the last request: several tabs must not keep postponing it
            desk = self.desk
            if self._look is None:
                self._look, changed = styles.Look(desk.style if desk is not None else None, fonts=True), True
            else:
                changed = self._look.poll()
            if changed:
                css = self._look.css()
                mark = css + (json.dumps(self._look.tokens, sort_keys=True) if desk is not None else "")
                self._theme = (css, hashlib.sha256(mark.encode()).hexdigest()[:10] if mark else "")
            return self._theme

    def desk_theme(self):
        """The stylesheet of /desk/ (`Look.desk_css`): the look of `theme()`, on unkernel's variables."""
        self.theme()
        return self._look.desk_css()

    def look_info(self, force=False):
        """What the page needs of the look besides the stylesheet: the stamp, the tokens of the windows and what the settings menu offers."""
        stamp = self.theme(force)[1]
        desk = self.desk
        if desk is None:
            return {"stamp": stamp}
        doc = desk.style.doc
        names = sorted({*doc.get("themes", {}), *styles.bundled_themes()})
        return {"stamp": stamp, "tokens": dict(self._look.tokens), "theme": doc.get("theme", "auto"), "themes": ["auto", *names],
                "size": doc.get("font", {}).get("size"), "dark": None if self._look.theme is None else self._look.theme.dark}

    def add_frame(self, html):
        fid = secrets.token_urlsafe(16)
        with self._lock:
            self._frames[fid] = html
            while len(self._frames) > MAX_FRAMES:
                self._frames.popitem(last=False)
        return fid

    def start_turn(self, fn, *args):
        """Runs a turn in a thread. Waits `grace` seconds so a refusal (Busy, UIError) can still be answered as 409/400 (the cockpit says why: a line that
        needs a brain waits for the turn that waits for one, and the page keeps its text); a turn still running after that is simply 202 and its outcome arrives as events."""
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
            raise HTTPError(409, f"{str(err)[:1].upper()}{str(err)[1:]}. Wait for it or press Stop.")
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

    def _static_desk(self, rel):
        """A file of the new desktop. Nothing secret in it, so no token; a path that leaves the folder, or a type we do not know, is a 404."""
        try:
            f = (DESK / rel).resolve()
            ok = DESK.resolve() in f.parents and f.suffix in DESK_TYPES and f.is_file()
        except (ValueError, OSError):      # a NUL byte, a name that is too long: no such file
            ok = False
        if not ok:
            raise HTTPError(404, "Not found.")
        self._send(200, f.read_bytes(), DESK_TYPES[f.suffix], [("Content-Security-Policy", DESK_CSP), ("X-Frame-Options", "DENY")])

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
            if method == "GET" and path == "/desk/theme.css":     # the look on unkernel's variables (nothing secret; the page asks for it again with the stamp)
                return self._send(200, self.ui.desk_theme().encode(), "text/css; charset=utf-8", [
                    ("Content-Security-Policy", DESK_CSP), ("X-Frame-Options", "DENY"), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path.startswith("/desk/"):
                return self._static_desk(path[6:] or "index.html")
            if method == "GET" and path == "/theme.css":     # the palette and font of the desktop: nothing secret, but not for other sites
                return self._send(200, self.ui.theme()[0].encode(), "text/css; charset=utf-8", [
                    ("Content-Security-Policy", PAGE_CSP), ("X-Frame-Options", "DENY"), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path.startswith("/frame/"):
                html = self.ui._frames.get(path[7:])
                if html is None:
                    raise HTTPError(404, "No such frame.")
                return self._send(200, (FRAME_HEAD + html).encode(), "text/html; charset=utf-8", FRAME_HEADERS)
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
        popout = q.get("popout", [None])[0]
        if popout is not None:
            if not _WIN.fullmatch(popout):
                raise HTTPError(400, "popout must be a window id.")
            ui.popout_open(popout)
        client = ui._add_client(popout)      # live events queue up from now on; the replay below fills the gap
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Referrer-Policy", "no-referrer"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            last = since
            for ev in () if popout else cockpit.events(since):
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
                if isinstance(ev, _Named):          # the desktop's: no id, so a reconnect replays nothing of it (the page asks for a snapshot)
                    self.wfile.write(f"event: {ev.name}\ndata: {ev.data}\n\n".encode())
                elif ev["id"] > last:
                    self._sse(ev)
                    last = ev["id"]
        except OSError:                 # the client left (BrokenPipe, reset, write timeout)
            pass
        finally:
            ui._drop_client(client)
            if popout:
                ui.popout_end(popout)
        self.close_connection = True

    api_events.method = "GET"

    def _sse(self, ev):
        self.wfile.write(f"id: {ev['id']}\ndata: {json.dumps(ev, default=str)}\n\n".encode())

    def api_state(self, q):
        c = self.ui.cockpit
        scores = getattr(c, "scores", None) or getattr(getattr(c, "router", None), "scores", None)   # the router owns the scorecard
        self._json({"telemetry": c.telemetry(), "history": list(c.history), "pins": c.pins(),
                    "scores": scores() if callable(scores) else [], "theme": self.ui.theme()[1], "look": self.ui.look_info()})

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

    def api_bar(self, q):
        """What the input bar offers for the text typed: {ghost, hint}, or {} (tmk/bar.py; the page draws them, and takes a ghost only by a key)."""
        self._json(self.ui.bar.ask(q.get("text", [""])[0][:MAX_LINE]))

    api_bar.method = "GET"

    def api_submit(self, body):
        line = body.get("line")
        if not isinstance(line, str) or not line.strip():
            raise HTTPError(400, "Type something to send.")
        if len(line) > composer.MAX_TEXT:
            raise HTTPError(400, f"A text can be at most {composer.MAX_TEXT:,} characters.")
        ask, window = body.get("q"), body.get("window")
        for n in (ask, window):
            if not (n is None or isinstance(n, int) and not isinstance(n, bool)):
                raise HTTPError(400, "q and window must be numbers.")
        # a typed line says which question its page shows; a page that says none is a page that shows none (0), so it decides nothing that was asked since
        self.ui.start_turn(self.ui.cockpit.submit, line, _attachments(body.get("attachments")), ask or 0, *(() if window is None else (window,)))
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

    # ---- the windows of the desktop ---------------------------------------------------------------------------------------------
    # A page names a window by its id and sends no command, expression or handler name. Everything is checked here for type and size; the desktop
    # (tmk/desktop.py) checks the rest against the frame the page saw. The chrome's own controls (launcher, dock, settings) act as the user.
    def _desk(self):
        desk = self.ui.desk
        if desk is None:
            raise HTTPError(404, "This cockpit has no desktop.")
        return desk

    def _win(self, body):
        win = body.get("win")
        if not isinstance(win, str) or not _WIN.fullmatch(win):
            raise HTTPError(400, "win must be a window id.")
        return win

    def _opt_int(self, body, key, hi=10_000):
        v = body.get(key)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= hi):
            raise HTTPError(400, f"{key} must be a whole number from 0 to {hi}.")
        return v

    def _word(self, body, key, pattern, what):
        v = body.get(key)
        if not isinstance(v, str) or not pattern.fullmatch(v):
            raise HTTPError(400, f"{key} must be {what}.")
        return v

    def _values(self, raw):
        if raw is None:
            return {}
        ok = isinstance(raw, dict) and len(raw) <= MAX_VALUES
        for k, v in (raw.items() if ok else ()):
            ok = ok and isinstance(k, str) and 0 < len(k) <= 64 and (v is None or isinstance(v, (bool, int)) or (isinstance(v, float) and math.isfinite(v))
                                                                      or (isinstance(v, str) and len(v) <= MAX_TEXT))
        if not ok:
            raise HTTPError(400, f"values must be an object of at most {MAX_VALUES} plain values.")
        return raw

    def api_desk(self, q):
        desk = self.ui.desk
        if desk is None:
            return self._json({"desktop": False})
        self._json({**desk.snapshot(), "desktop": True, "look": self.ui.look_info()})

    api_desk.method = "GET"

    def api_desk_open(self, body):
        desk = self._desk()
        self._json({"win": self._guard(desk.open, self._word(body, "name", _APP, "an app name, pin:NAME or ui:ID"))})

    api_desk_open.method = "POST"

    def api_desk_close(self, body):
        self._json({"closed": self._desk().close(self._win(body))})

    api_desk_close.method = "POST"

    def api_desk_event(self, body):
        desk = self._desk()
        rev, item, key = self._opt_int(body, "rev", 10**9), body.get("item"), body.get("key")
        block = self._opt_int(body, "block")
        if rev is None or (block is None and key is None):
            raise HTTPError(400, "rev and a block or a key are required.")
        if not (item is None or (isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 10_000)
                or (isinstance(item, str) and 0 < len(item) <= 80 and item.isprintable())):
            raise HTTPError(400, "item must be an index or a name.")
        if not (key is None or (isinstance(key, str) and _KEYNAME.fullmatch(key))):
            raise HTTPError(400, "key must be a key name.")
        act = body.get("act", "click")
        if act not in ("click", "open", "toggle"):
            raise HTTPError(400, "act must be click, open or toggle.")
        self._guard(desk.event, self._win(body), rev, block, item, key, self._values(body.get("values")), act)
        self._json({"ok": True})

    api_desk_event.method = "POST"

    @staticmethod
    def _epoch(body):
        """The epoch of the instance that the face was made in (`desk_face` gave it): a call or a set carries it, and a stale one is refused (`Instance.call`)."""
        epoch = body.get("epoch")
        if not isinstance(epoch, int) or isinstance(epoch, bool):
            raise HTTPError(400, "epoch must be the number the face was given.")
        return epoch

    # A face (tmk/face.py) is a page of its own in a frame of its window. The page asks for its document (`desk_face`), then calls a handler by name (`desk_call`: the
    # one place a frontend sends a name, and the desktop checks it against the definition of the app) and stores declared state (`desk_set`).
    def api_desk_face(self, body):
        """The id of a frame that serves the face of a window as it is now (a new document each time: it holds the state the window has now), and its stamp."""
        got = self._desk().face_of(self._win(body))
        if got is None:
            raise HTTPError(404, "That window has no face.")
        doc = face.document(FRAME_HEAD, got["face"], got["elements"], got["state"], got["keys"])
        self._json({"id": self.ui.add_frame(doc), "stamp": got["stamp"], "epoch": got["epoch"]})

    api_desk_face.method = "POST"

    def api_desk_call(self, body):
        name = body.get("name")
        if not isinstance(name, str) or not 0 < len(name) <= 24:
            raise HTTPError(400, "name must be the name of a handler.")
        self._guard(self._desk().call, self._win(body), name, self._values(body.get("values")), self._epoch(body))
        self._json({"ok": True})

    api_desk_call.method = "POST"

    def api_desk_set(self, body):
        values = body.get("values")
        if not isinstance(values, dict) or not 0 < len(values) <= MAX_VALUES:
            raise HTTPError(400, f"values must be an object of 1 to {MAX_VALUES} variables.")
        self._json({"ok": True, "rev": self._guard(self._desk().store, self._win(body), values, self._epoch(body))})

    api_desk_set.method = "POST"

    def api_desk_size(self, body):
        desk = self._desk()
        cols, rows = body.get("cols"), body.get("rows")
        if not all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= SIZE_MAX for n in (cols, rows)):
            raise HTTPError(400, f"cols and rows must be whole numbers from 1 to {SIZE_MAX}.")
        desk.resize(self._win(body), cols, rows, body.get("temp") is True)
        self._json({"ok": True})

    api_desk_size.method = "POST"

    def api_desk_focus(self, body):
        self._desk().touch(self._win(body))
        self._json({"ok": True})

    api_desk_focus.method = "POST"

    def api_desk_drew(self, body):
        """How the page drew a window: whole numbers and the ids of the frame's blocks, nothing else (a block's type is the frame's own); only for its newest frame."""
        desk, blocks = self._desk(), body.get("blocks")
        if set(body) != {"win", "rev", "cols", "rows", "need", "blocks"} or not isinstance(blocks, list) or not all(isinstance(b, dict) and set(b) == _DREW for b in blocks):
            raise HTTPError(400, "A report is win, rev, cols, rows, need and blocks of id, x, y, w, h, out and cut.")
        if not all(type(n) is int and 0 <= n <= top for top, n in [(10**9, body["rev"]), (10**6, body["need"]), *((10**6, n) for b in blocks for n in b.values())]) or not all(type(body[k]) is int and 1 <= body[k] <= SIZE_MAX for k in ("cols", "rows")):
            raise HTTPError(400, f"The numbers of a report are whole numbers from 0 to 1000000 (rev to 1000000000, cols and rows from 1 to {SIZE_MAX}).")
        win, frame = self._win(body), desk.frame_of(self._win(body))
        if frame is not None and frame["rev"] == body["rev"]:      # (one for a frame that is gone is of no use)
            types = {b["id"]: b["type"] for b in frame["blocks"] if b["type"] != "pane"}
            if sorted(types) != sorted(b["id"] for b in blocks):
                raise HTTPError(400, "blocks must be the blocks of the frame.")
            desk.drew(win, body["rev"], {**body, "blocks": [{**b, "type": types[b["id"]]} for b in blocks]})
        self._json({"ok": True})

    api_desk_drew.method = "POST"

    def api_desk_popout(self, body):
        win = self._win(body)
        ok = self._desk().popout(win)
        if ok:
            self.ui._popout_later(win, self.ui.popout_wait)      # freed again if no pop-out stream comes
        self._json({"ok": bool(ok)})

    api_desk_popout.method = "POST"

    def api_desk_fault(self, body):
        why = body.get("why")
        if not isinstance(why, str):
            raise HTTPError(400, "why must be a string.")
        self._desk().fault(self._win(body), why[:200], self._opt_int(body, "rev", 10**9))      # the frame it failed on, if the page says
        self._json({"ok": True})

    api_desk_fault.method = "POST"

    def api_desk_layout(self, body):
        web = body.get("web")
        if web not in ("split", "desktop"):
            raise HTTPError(400, "web must be split or desktop.")
        self._guard(self._desk().configure, {"layout": {"web": web}}, "user")
        self._json({"ok": True})

    api_desk_layout.method = "POST"

    def api_desk_style(self, body):
        key, value = body.get("key"), body.get("value")
        if not isinstance(key, str) or not isinstance(value, (str, int, float)) or isinstance(value, bool) or len(str(value)) > 100:
            raise HTTPError(400, "key and value are required.")
        desk = self._desk()
        self._guard(lambda: desk.restyle(styles.parse_setting(key, value), "user"))
        self._json({"ok": True})

    api_desk_style.method = "POST"

    def api_desk_key(self, body):
        key, target = self._word(body, "key", _FKEY, "f2 to f9"), self._word(body, "target", _TARGET, "a key target")
        self._guard(self._desk().configure, {"keys": {key: None if target == "default" else target}}, "user")
        self._json({"ok": True})

    api_desk_key.method = "POST"

    def api_desk_remove(self, body):
        name = self._word(body, "name", re.compile(r"[a-z][a-z0-9_]{0,15}"), "an app name")
        self._guard(self._desk().remove_app, name, "user")
        self._json({"ok": True})

    api_desk_remove.method = "POST"

    def api_desk_undo(self, body):
        self._json({"said": self._guard(self._desk().undo, "user")})

    api_desk_undo.method = "POST"
