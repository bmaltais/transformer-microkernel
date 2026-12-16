"""`run.py --ui`: the local web frontend of the cockpit. It only renders Cockpit events and forwards what the user does.

The page is the desktop at `/desk/` (`desktop/`, built into tmk/web/desk); `/` answers a 302 to it. It can run commands (a prompt line, a form callback), so the server is built like a small password-protected
service even though it listens on loopback only:
  * 127.0.0.1 only, a random token per start, `Host` and `Origin` checked (DNS rebinding, cross-site POST);
  * the token is handed over in the URL *fragment* (`/desk/#token=...`): a fragment is never sent to the server, never in a
    Referer and never in a log (a browser keeps it over the 302 of `/`, whose Location has none). The page moves it into sessionStorage and
    strips it from the address bar. It travels in an `X-TMK-Token` header, so no URL anywhere carries it. The static files and `/desk/theme.css`
    hold nothing secret and need no token;
  * only `application/json` POSTs, body cap (MAX_BODY), strict CSP, no inline script and no inline style attribute anywhere;
  * `html` blocks of a payload are served from `/frame/<id>`, not srcdoc: a srcdoc document inherits its parent's CSP, so
    the page's `script-src 'self'` would silence the mini-app's inline script. The frame has its own CSP (inline script
    and style, `data:` images, no network) plus `sandbox allow-scripts`: an opaque origin that can only postMessage up.

The windows of the desktop (tmk/desktop.py) reach the page as a named SSE event `desk` without an `id` (a replay with Last-Event-ID
touches only the cockpit's events; after every (re)connect the page asks `/api/desk` for a snapshot). A client names a window id, a
`rev`, a block id, an item index, a key, form values or the size of a window's body (columns and rows) and nothing else: never a command, an expression or a handler name; every field
is checked for type and size here and the desktop checks the rest.

Slow clients cannot stall a turn: the cockpit's subscriber only does `put_nowait` into a bounded queue per SSE client; a
client that falls behind is cut off and reconnects with Last-Event-ID, which replays from `Cockpit.events(since)`."""

from __future__ import annotations

import base64
import binascii
import contextlib
import functools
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

from . import bar, composer, face, shot, uifiles
from . import style as styles
from .apps import SIZE_MAX
from .cockpit import Busy, Cockpit
from .ui_schema import UIError
from .uilayer import APP_NAME, PIN_NAME

WEB = Path(__file__).parent / "web"
JS, CSS = "text/javascript; charset=utf-8", "text/css; charset=utf-8"
BLOCKS = "/blocks.js"      # the block renderer: one file that /desk/ imports from the server (style.css is bundled into the build)
DESK = WEB / "desk"      # the new desktop (desktop/build.sh builds it): static files under /desk/
DESK_TYPES = {".html": "text/html; charset=utf-8", ".js": JS, ".css": CSS, ".svg": "image/svg+xml", ".webp": "image/webp", ".png": "image/png",
              ".woff2": "font/woff2", ".json": "application/json", ".md": "text/markdown; charset=utf-8"}
# The most a POST holds: the attachments of one line in base64 (4 bytes for 3) and 2 MiB for the line itself (MAX_TEXT characters, each escaped as 6 bytes at worst), names and the JSON around them.
MAX_BODY = -(-composer.MAX_ATTACH_TOTAL // 3) * 4 + 2 * 1024 * 1024
MAX_LINE, MAX_ATTACH, MAX_FRAMES, CLIENT_QUEUE = 10_000, 8, 64, 512       # MAX_LINE: what a completion looks at (a text sent is bounded by composer.MAX_TEXT)
MAX_VALUES, MAX_TEXT = 64, 8192
_STOP, _DROP = object(), object()
_MIME = re.compile(r"^[A-Za-z0-9][\w.+-]*/[\w.+-]+$")
_WIN = re.compile(r"w\d{1,9}")
_APP = re.compile(rf"{APP_NAME.pattern}|pin:{PIN_NAME.pattern}|ui:u\d{{1,9}}")      # what a window is opened by: an app, a pin, a drawn UI
_KEYNAME = re.compile(r"[!-~]{1,16}")
VIEWER_POSTS = ("/api/desk_face",)      # what a viewer (tmk/shot.py) may post: the request for the document of a face, which draws it and changes nothing of the desktop
_FRAME_ID = re.compile(r"[A-Za-z0-9_-]{22}")

PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src 'self'; "
            "base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors 'none'")
DESK_CSP = PAGE_CSP.replace("img-src", "manifest-src 'self'; font-src 'self'; img-src")      # the manifest and the desktop's own fonts
# What a mini-app may do: run its own inline script and style, show data: images, talk to nobody.
FRAME_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; "
             "base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts")
# CSP has no working `webrtc` directive in Chromium 153 or 159 (it only logs "Unrecognized Content-Security-Policy directive 'webrtc'", so none is sent), and ICE/STUN packets ignore
# connect-src, so the frame's script loses RTCPeerConnection before any of its own code runs. A frame it makes is cross-origin (opaque) and cannot lend it
# back.
# Nor does CSP stop a connection that carries no request: `<link rel="preconnect">`, a DNS prefetch and a navigation away reach a host that the
# frame names, and the name itself can hold data. `Connection-Allowlist: ()` allows none (Chromium; a browser that does not know the header ignores it).
FRAME_HEADERS = [("Content-Security-Policy", FRAME_CSP), ("Connection-Allowlist", "()"), ("X-DNS-Prefetch-Control", "off")]
FRAME_HEAD = ('<!doctype html><meta charset="utf-8"><script>window.tmk={call:function(n,v){parent.postMessage('
              '{tmk:"call",name:String(n),values:v||{}},"*")}};'
              'for(const n of["RTCPeerConnection","webkitRTCPeerConnection"])Object.defineProperty(window,n,{value:undefined})</script>')


_DREW = {"id", "x", "y", "w", "h", "out", "cut"}
_SEEN, _SEEN_CONTROL = {"win", "rev", "page", "after", "cols", "rows", "w", "h", "sw", "sh", "text", "controls", "errors", "look"}, {"k", "l", "x", "y", "w", "h", "p"}
_SEEN_KIND = re.compile(r"button|link|field|select|heading|text|tmk-[a-z0-9-]{1,30}")


def _whole(n, lo, hi):
    return type(n) is int and lo <= n <= hi


def _token(v, lo):
    """Whether `v` is a name of a page or of a press: `lo` to 64 characters of the URL-safe alphabet (what a press token and a page's name are made of), nothing that `hmac` or a log could trip on."""
    return isinstance(v, str) and lo <= len(v) <= 64 and v.isascii() and all(c.isalnum() or c in "-_" for c in v)


_COLOR = re.compile(r"#[0-9a-f]{6}([0-9a-f]{2})?|transparent")      # a colour as the page says it: its sRGB hex (with an alpha when it has one), or nothing
_FACE_LOOK = {"r", "ctl", "ff", "fs", "ac", "bg", "fg", "gap"}
_WIN_LOOK = {"r", "tb", "sh", "glass", "ff", "fs", "btn"}
_DESK_LOOK = {"wall", "accent", "scheme"}
_SHADOW = re.compile(r"none|small|medium|large|\d{1,3}px")


def _text(v, n):
    return isinstance(v, str) and len(v) <= n


def _face_look(v):
    """Whether `v` is how a face's root looks (`uifiles.layout`): exactly its keys, whole numbers, a font family of at most `uifiles.LOOK_FONT` characters, colours as `_COLOR`. A face says it of itself: data, and no more than this."""
    return (isinstance(v, dict) and set(v) == _FACE_LOOK and all(_whole(v[k], 0, 10**4) for k in ("r", "fs", "gap")) and (v["ctl"] is None or _whole(v["ctl"], 0, 10**4))
            and _text(v["ff"], uifiles.LOOK_FONT) and all(isinstance(v[k], str) and _COLOR.fullmatch(v[k]) for k in ("ac", "bg", "fg")))


def _win_look(v):
    """Whether `v` is how the page drew a window's frame (None for a window that is not drawn)."""
    return v is None or (isinstance(v, dict) and set(v) == _WIN_LOOK and all(_whole(v[k], 0, 10**4) for k in ("r", "tb", "fs")) and _whole(v["glass"], 0, 100)
                         and isinstance(v["sh"], str) and _SHADOW.fullmatch(v["sh"]) and _text(v["ff"], uifiles.LOOK_FONT) and v["btn"] in ("left", "right"))


def _desk_look(v):
    return isinstance(v, dict) and set(v) == _DESK_LOOK and v["wall"] in ("plain", "gradient", "dots") and v["scheme"] in ("dark", "light") and isinstance(v["accent"], str) and _COLOR.fullmatch(v["accent"]) is not None


def _seen(body):
    """Whether `body` is a report of how a page measured a face (`api_desk_seen`) and holds nothing more than it should: the keys exactly, whole numbers and strings within
    limits, at most `uifiles.FACE_CONTROLS` controls, each of exactly its keys, kind and problems (a code of `uifiles.FACE_PROBLEMS` and a short text). What a face says of itself is
    data and still not trusted to be small."""
    controls, errors = body.get("controls"), body.get("errors")
    return (set(body) == _SEEN and _token(body["page"], 8) and (body["after"] == "" or _token(body["after"], 1)) and isinstance(body["text"], str) and len(body["text"]) <= uifiles.SCREEN_MAX and _whole(body["rev"], 0, 10**9)
            and all(_whole(body[k], 1, SIZE_MAX) for k in ("cols", "rows")) and all(_whole(body[k], 1, 10**5) for k in ("w", "h")) and all(_whole(body[k], 0, 10**6) for k in ("sw", "sh"))
            and isinstance(errors, list) and len(errors) <= uifiles.FACE_ERRORS and all(isinstance(e, str) and len(e) <= 200 for e in errors) and _face_look(body["look"])
            and isinstance(controls, list) and len(controls) <= uifiles.FACE_CONTROLS
            and all(isinstance(c, dict) and set(c) == _SEEN_CONTROL and isinstance(c["k"], str) and _SEEN_KIND.fullmatch(c["k"]) and isinstance(c["l"], str) and len(c["l"]) <= uifiles.FACE_LABEL
                    and all(_whole(c[k], -10**6, 10**6) for k in ("x", "y")) and all(_whole(c[k], 0, 10**6) for k in ("w", "h"))
                    and isinstance(c["p"], list) and len(c["p"]) <= len(uifiles.FACE_PROBLEMS)
                    and all(isinstance(q, list) and len(q) == 2 and q[0] in uifiles.FACE_PROBLEMS and isinstance(q[1], str) and len(q[1]) <= uifiles.FACE_DETAIL for q in c["p"]) for c in controls))


_SCENE = {"page", "area", "compact", "focused", "wins", "dock", "errors", "look"}
_SCENE_WIN = {"id", "t", "x", "y", "w", "h", "min", "max", "shown", "look"}
_SCENE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


def _scene(body):
    """Whether `body` is the page's account of its desktop (`api_desk_scene`) and holds nothing more than it should: the keys exactly, whole numbers within limits, booleans that are booleans,
    strings of at most `uifiles.DESK_TEXT` characters (a title `DESK_TITLE`, a tile `DESK_TILE`), at most `uifiles.DESK_WINDOWS` windows (each id once, each of exactly its keys), `uifiles.DESK_DOCK` tiles and `uifiles.DESK_ERRORS`
    errors. What the page says is data: `Desktop.scene` defangs every string, and `uifiles.desktop` quotes it."""
    area, wins, dock, errors = body.get("area"), body.get("wins"), body.get("dock"), body.get("errors")

    def text(v, n=uifiles.DESK_TEXT):
        return _text(v, n)
    return (set(body) == _SCENE and _token(body["page"], 8) and type(body["compact"]) is bool and isinstance(body["focused"], str) and (body["focused"] == "" or _SCENE_ID.fullmatch(body["focused"]))
            and isinstance(area, dict) and set(area) == {"w", "h"} and all(_whole(area[k], 0, 10**6) for k in area)
            and isinstance(wins, list) and len(wins) <= uifiles.DESK_WINDOWS
            and all(isinstance(w, dict) and set(w) == _SCENE_WIN and isinstance(w["id"], str) and _SCENE_ID.fullmatch(w["id"]) and text(w["t"], uifiles.DESK_TITLE)
                    and all(_whole(w[k], -10**6, 10**6) for k in ("x", "y")) and all(_whole(w[k], 0, 10**6) for k in ("w", "h")) and all(type(w[k]) is bool for k in ("min", "max", "shown")) and _win_look(w["look"]) for w in wins)
            and len({w["id"] for w in wins}) == len(wins)      # (each window once)
            and _desk_look(body["look"]) and isinstance(dock, list) and len(dock) <= uifiles.DESK_DOCK and all(text(t, uifiles.DESK_TILE) for t in dock)
            and isinstance(errors, list) and len(errors) <= uifiles.DESK_ERRORS and all(text(e) for e in errors))


class HTTPError(Exception):
    def __init__(self, code, why):
        super().__init__(why)
        self.code, self.why = code, why


class _Named:
    """A named SSE event without an id: what the desktop says. It is never replayed."""

    def __init__(self, name, data):
        self.name, self.data = name, data


class _Client:
    """One SSE connection: a bounded queue the turn thread can fill without ever blocking."""

    def __init__(self):
        self.q, self.dropped, self.viewer = queue.Queue(CLIENT_QUEUE), False, False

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
            with self.lock:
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
                self.bar = bar.lease(self.cockpit, self._said)
            b = self.bar
            if not b:
                return {}
            if self.want:
                self.want[1].set()      # the older waiter's text is stale: it answers {} now instead of holding a connection for WAIT
            self.want = want = [text, threading.Event(), None]
        b.offer(text)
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

    def __init__(self, cockpit, port=8765):
        self.cockpit, self.token = cockpit, secrets.token_urlsafe(24)
        self._want_port, self._server, self._thread, self._unsub, self._desk_unsub = port, None, None, None, None
        self._viewers = set()      # the tokens of the viewers there are now (`viewing`)
        self._clients, self._lock, self._stopped = [], threading.Lock(), threading.Event()
        self._frames = OrderedDict()
        self._tui_frames = OrderedDict()
        self.bar = _BarAnswers(cockpit)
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
        return f"http://127.0.0.1:{self.port}/desk/#token={self.token}"

    def start(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", self._want_port), _Handler)
        self._server.daemon_threads, self._server.ui = True, self
        self._unsub = self.cockpit.subscribe(self._fan_out)
        if self.desk is not None:
            self._desk_unsub = self.desk.subscribe(self._desk_out)
            self.desk.shooter = self._shoot
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True, name="webui")
        self._thread.start()
        return self

    def stop(self):
        self._stopped.set()
        for unsub in (self._unsub, self._desk_unsub):
            if unsub:
                unsub()
        self.bar.close()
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
                if not c.viewer:      # (a viewer reads the desk only: the Terminal of its copy would draw the log, which the trust of the picture does not count)
                    c.push(event)

    def _desk_out(self, msg):
        """A message of the desktop to every page, as one named event (serialized once). Never blocks: a client's queue is bounded."""
        if msg.get("type") == "look":       # the style changed: the page needs the stylesheet's new stamp and the tokens with it
            msg = {"type": "look", **self.look_info(force=True)}
        data = json.dumps(msg, default=str)
        with self._lock:
            for c in self._clients:
                c.push(_Named("desk", data))

    def _add_client(self, viewer=False):
        c = _Client()
        c.viewer = viewer
        with self._lock:
            self._clients.append(c)
            self.desk and not viewer and self.desk.drawers(1)      # a page that is open can draw: a brain's change of an app waits for its report (a viewer's reports are refused)
        return c

    def _drop_client(self, c):
        with self._lock:
            if c in self._clients:
                self._clients.remove(c)
                self.desk and not c.viewer and self.desk.drawers(-1)

    def _shoot(self, want, scene, stop):
        """A picture of this desktop for a brain (`Desktop.shoot`): tmk/shot.py takes it in a copy of /desk/ that holds a viewer's token for as long as it runs (and ends when `stop` is set)."""
        with self.viewing() as viewer:
            return shot.take(self.url, viewer, want, scene, stop)

    @contextlib.contextmanager
    def viewing(self):
        """The token of a viewer for as long as the block lasts: a page that tmk opens itself to photograph the desktop (tmk/shot.py) sends it as `X-TMK-Viewer` with every request, and
        the server lets that page read and ask for a face's document, and carries out no other post (`_Handler._viewer`): it can neither say how the desktop looks nor change a window."""
        token = secrets.token_urlsafe(18)
        with self._lock:
            self._viewers.add(token)
        try:
            yield token
        finally:
            with self._lock:
                self._viewers.discard(token)

    # ---- the look ------------------------------------------------------------------------------------------------------------------
    def theme(self, force=False):
        """(the stylesheet of /desk/, stamp) of the look (Omarchy's theme and style.tmk): ("", "") when there is neither. The stamp changes when the
        stylesheet or a token of the windows does. `force` looks now, whatever the poll interval."""
        with self._theme_lock:
            now = time.monotonic()
            if self._look is not None and not force and now - self._theme_at < self.theme_poll:
                return self._theme
            self._theme_at = now            # of the last look, not of the last request: several tabs must not keep postponing it
            desk = self.desk
            if self._look is None:
                hue = (lambda: desk.components.doc.get("accent")) if desk is not None else (lambda: None)
                self._look, changed = styles.Look(desk.style if desk is not None else None, fonts=True, hue=hue), True
            else:
                changed = self._look.poll()
            if changed:
                css = self._look.desk_css()
                mark = css + (json.dumps(self._look.tokens, sort_keys=True) if desk is not None else "")
                self._theme = (css, hashlib.sha256(mark.encode()).hexdigest()[:10] if mark else "")
            return self._theme

    def desk_theme(self):
        """The stylesheet of /desk/: the look of `theme()`, on unkernel's variables."""
        return self.theme()[0]

    def look_info(self, force=False):
        """What the page needs of the look besides the stylesheet: the stamp (it follows the tokens of the windows too) and whether the palette is dark."""
        stamp = self.theme(force)[1]
        if self.desk is None:
            return {"stamp": stamp}
        return {"stamp": stamp, "dark": None if self._look.theme is None else self._look.theme.dark}

    def add_frame(self, html):
        return self._add_frame(html)

    def add_tui_frame(self, html, uid, block):
        if not isinstance(html, str) or not html or len(html) > 256 * 1024:
            raise ValueError("html must be a string of at most 256 KB")
        if not isinstance(uid, str) or not re.fullmatch(r"u\d{1,9}", uid):
            raise ValueError("ui must be a UI id")
        if not isinstance(block, int) or isinstance(block, bool) or not 0 <= block <= 10_000:
            raise ValueError("block must be a non-negative index")
        fid = self._add_frame(html, (uid, block))
        return f"http://127.0.0.1:{self.port}/tui/{fid}#token={self.token}"

    def _add_frame(self, html, tui_ref=None):
        fid = secrets.token_urlsafe(16)
        with self._lock:
            self._frames[fid] = html
            if tui_ref is not None:
                self._tui_frames[fid] = tui_ref
            while len(self._frames) > MAX_FRAMES:
                expired, _ = self._frames.popitem(last=False)
                self._tui_frames.pop(expired, None)
        return fid

    def start_turn(self, fn, *args):
        """Runs a turn in a thread. Waits `grace` seconds so a refusal (Busy, UIError) can still be answered as 409/400 (the cockpit says why: a click that may not run
        beside the waiting turn, or an undo line while a turn runs; the page keeps its text); a typed line that meets a turn waits on this thread (`Cockpit.submit`) and is simply 202, and so is a turn still
        running after that: its outcome arrives as events."""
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


def serve(cockpit, port=8765, window=False):
    """Starts the web frontend and blocks until Ctrl+C; a browser window is optional."""
    ui = WebUI(cockpit, port).start()
    if window:
        from .window import open_window

        mode, reason = open_window(ui.url, cockpit.runtime.state.path)
        if mode == "app":
            print("tmk-os web UI opened in an app window; closing it leaves tmk-os running; Ctrl+C to stop.", flush=True)
        elif mode == "tab":
            print(f"tmk-os: {reason}; opened a browser tab; closing it leaves tmk-os running; Ctrl+C to stop.", flush=True)
        else:
            print(f"tmk-os: cannot open a browser window ({reason}); open this URL manually: {ui.url}", flush=True)
    else:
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
    if sum(len(a.data) for a in out) > composer.MAX_ATTACH_TOTAL:
        raise HTTPError(413, f"The attachments are over {composer.MAX_ATTACH_TOTAL >> 20} MB together.")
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

    def _manifest(self):
        self.ui.theme(force=True)
        look = self.ui._look
        color = look.theme.ink["bg"] if look is not None and look.theme is not None else "#111111"
        manifest = {
            "id": "/desk/",
            "name": "tmk",
            "short_name": "tmk",
            "start_url": "/desk/",
            "scope": "/desk/",
            "display": "standalone",
            "background_color": color,
            "theme_color": color,
            "icons": [{"src": "/app-icon.svg", "sizes": "any", "type": "image/svg+xml"}],
        }
        self._send(200, json.dumps(manifest).encode(), "application/manifest+json", [
            ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"), ("Cross-Origin-Resource-Policy", "same-origin")])

    def _tui_page(self, fid):
        with self.ui._lock:
            if fid not in self.ui._tui_frames or fid not in self.ui._frames:
                raise HTTPError(404, "No such mini-app.")
        page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>tmk mini-app</title><link rel="stylesheet" href="/tui-app.css"></head><body>'
                f'<iframe sandbox="allow-scripts" src="/frame/{fid}" title="tmk mini-app"></iframe>'
                f'<p id="error" role="alert" aria-live="polite" hidden></p><script defer src="/tui-app.js"></script></body></html>')
        self._send(200, page.encode(), "text/html; charset=utf-8", [("Content-Security-Policy", PAGE_CSP), ("X-Frame-Options", "DENY"),
                                                                    ("Cross-Origin-Resource-Policy", "same-origin")])

    def _check_token(self):
        got = self.headers.get("X-TMK-Token", "")
        if not hmac.compare_digest(got.encode(), self.ui.token.encode()):
            raise HTTPError(401, "The token is missing or wrong. Open the URL printed at start.")

    def _viewer(self, method, path):
        """Whether the request is a viewer's (tmk/shot.py) post that is not for it: its token must be one that is open, it may read and ask for a face (`VIEWER_POSTS`), and any other post
        is not carried out (the caller answers it as done)."""
        got = self.headers.get("X-TMK-Viewer")
        if got is None:
            return False
        with self.ui._lock:
            known = any(hmac.compare_digest(got.encode(), t.encode()) for t in self.ui._viewers)
        if not known:
            raise HTTPError(403, "That viewer is not open.")
        return method == "POST" and path not in VIEWER_POSTS

    def _body(self):
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            raise HTTPError(415, "Send application/json.")
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise HTTPError(411, "Content-Length is required.") from None
        if n < 0 or n > MAX_BODY:
            raise HTTPError(413, f"The request is over {MAX_BODY >> 20} MB.")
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
            if method == "GET" and path == "/":      # the old address: the page is /desk/ (a browser keeps the #token fragment over this redirect)
                return self._send(302, b"", "text/plain", [("Location", "/desk/")])
            if method == "GET" and path == BLOCKS:
                return self._send(200, (WEB / "blocks.js").read_bytes(), JS, [("Content-Security-Policy", PAGE_CSP), ("X-Frame-Options", "DENY")])
            if method == "GET" and path == "/manifest.webmanifest":
                return self._manifest()
            if method == "GET" and path == "/app-icon.svg":
                return self._send(200, (WEB / "app-icon.svg").read_bytes(), "image/svg+xml", [
                    ("Content-Security-Policy", "default-src 'none'; style-src 'none'; sandbox"), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path == "/tui-app.js":
                return self._send(200, (WEB / "tui-app.js").read_bytes(), JS, [
                    ("Content-Security-Policy", PAGE_CSP), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path == "/tui-app.css":
                return self._send(200, (WEB / "tui-app.css").read_bytes(), "text/css; charset=utf-8", [
                    ("Content-Security-Policy", PAGE_CSP), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path == "/desk/theme.css":     # the look on unkernel's variables (nothing secret; the page asks for it again with the stamp)
                return self._send(200, self.ui.desk_theme().encode(), "text/css; charset=utf-8", [
                    ("Content-Security-Policy", DESK_CSP), ("X-Frame-Options", "DENY"), ("Cross-Origin-Resource-Policy", "same-origin")])
            if method == "GET" and path.startswith("/desk/"):
                return self._static_desk(path[6:] or "index.html")
            if method == "GET" and path.startswith("/tui/"):
                fid = path[5:]
                if not _FRAME_ID.fullmatch(fid):
                    raise HTTPError(404, "No such mini-app.")
                return self._tui_page(fid)
            if method == "GET" and path.startswith("/frame/"):
                html = self.ui._frames.get(path[7:])
                if html is None:
                    raise HTTPError(404, "No such frame.")
                return self._send(200, (FRAME_HEAD + html).encode(), "text/html; charset=utf-8", FRAME_HEADERS)
            if not path.startswith("/api/"):
                raise HTTPError(404, "Not found.")
            self._check_origin()
            if path != "/api/bootstrap":
                self._check_token()
            if self._viewer(method, path):
                return self._json({"ok": True, "viewer": "only reads"})      # (said as done, so the copy's page shows no error in the picture; nothing was done)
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
        client = ui._add_client(self.headers.get("X-TMK-Viewer") is not None)      # live events queue up from now on; the replay below fills the gap
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Referrer-Policy", "no-referrer"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            last = since
            for ev in () if client.viewer else cockpit.events(since):      # (a viewer's page has no transcript to draw)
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
        self.close_connection = True

    api_events.method = "GET"

    def _sse(self, ev):
        if (ev := Cockpit.for_terminal(ev)) is None:      # a turn of an app's bar speaks in that window
            return
        self.wfile.write(f"id: {ev['id']}\ndata: {json.dumps(ev, default=str)}\n\n".encode())

    def api_state(self, q):
        self._json({"history": list(self.ui.cockpit.history), "theme": self.ui.theme()[1], "look": self.ui.look_info()})

    api_state.method = "GET"

    def api_bootstrap(self, q):
        # A same-origin page may recover its current token after an installed app is relaunched; browsers cannot read this across origins.
        self._send(200, json.dumps({"token": self.ui.token}).encode(), extra=[("Cross-Origin-Resource-Policy", "same-origin")])

    api_bootstrap.method = "GET"

    def api_complete(self, q):
        text = q.get("text", [""])[0][:MAX_LINE]
        self._json({"candidates": list(self.ui.cockpit.complete(text))})

    api_complete.method = "GET"

    def api_bar(self, q):
        """What the input bar offers for the text typed: {ghost, hint}, or {} (tmk/bar.py; the page draws them, and takes a ghost only by a key)."""
        self._json(self.ui.bar.ask(q.get("text", [""])[0][:MAX_LINE]))

    api_bar.method = "GET"

    @staticmethod
    def _typed(body):
        """The line of a body that a page sends as typed: text, not empty, at most composer.MAX_TEXT."""
        line = body.get("line")
        if not isinstance(line, str) or not line.strip():
            raise HTTPError(400, "Type something to send.")
        if len(line) > composer.MAX_TEXT:
            raise HTTPError(400, f"A text can be at most {composer.MAX_TEXT:,} characters.")
        return line

    def api_submit(self, body):
        line = self._typed(body)
        ask, window = body.get("q"), body.get("window")
        for n in (ask, window):
            if not (n is None or isinstance(n, int) and not isinstance(n, bool)):
                raise HTTPError(400, "q and window must be numbers.")
        # a typed line says which question its page shows; a page that says none is a page that shows none (0), so it decides nothing that was asked since
        cockpit = self.ui.cockpit
        self.ui.start_turn(functools.partial(cockpit.submit, since=cockpit.stops), line, _attachments(body.get("attachments")), ask or 0, *(() if window is None else (window,)))      # (a Stop that comes before the thread appends the line drops it)
        self._json({"started": True}, 202)

    api_submit.method = "POST"

    def api_cancel(self, body):
        self._json({"cancelled": bool(self.ui.cockpit.cancel())})

    api_cancel.method = "POST"

    def api_frame(self, body):
        html = body.get("html")
        if not isinstance(html, str) or not html or len(html) > 256 * 1024:
            raise HTTPError(400, "html must be a string of at most 256 KB.")
        self._json({"id": self.ui.add_frame(html)})

    api_frame.method = "POST"

    def api_tui_event(self, body):
        fid = self._word(body, "frame", _FRAME_ID, "a mini-app frame id")
        name = body.get("name")
        if not isinstance(name, str) or not 0 < len(name) <= 24:
            raise HTTPError(400, "name must be the name of a handler.")
        with self.ui._lock:
            ref = self.ui._tui_frames.get(fid) if fid in self.ui._frames else None
        if ref is None:
            raise HTTPError(404, "No such mini-app.")
        self.ui.start_turn(self.ui.cockpit.ui_event, *ref, name, self._values(body.get("values")))
        self._json({"started": True}, 202)

    api_tui_event.method = "POST"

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
        self._json({"win": self._guard(functools.partial(desk.open, own=True), self._word(body, "name", _APP, "an app name, pin:NAME or ui:ID"))})      # (the launcher: the user's click)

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
        self._guard(self._desk().call, self._win(body), name, self._values(body.get("values")), self._epoch(body), *self._press(body))
        self._json({"ok": True})

    api_desk_call.method = "POST"

    @staticmethod
    def _press(body):
        """(the token of the press that a call or a set is tagged with, the page that says so) (a face's call or set made while the page's bridge carried out a brain's `use` word:
        `_Using.press`), or (None, None) for an ordinary one. It is only a name for a press that is open: `_Using` checks it, the window, the epoch, the page and how many it has let through."""
        press = body.get("press")
        if press is None:
            return None, None
        if not _token(press, 1) or not _token(body.get("page"), 8):
            raise HTTPError(400, "press must be the token of a press, and page the page that was told to press.")
        return press, body["page"]

    def api_desk_pressed(self, body):
        """The page says how a press went (blocks.js `fromFace` `pressed`, or `facePress` when no face could take it): the `use` that waits for it goes on. Only the token of the press that is
        open counts, from the page it was sent to, and all it can do is end that wait with a reason, so a face that forges it can do no more than a face that never answers."""
        token, why = body.get("token"), body.get("why", "")
        if not _token(token, 1) or not _token(body.get("page"), 8) or not isinstance(body.get("ok"), bool) or not isinstance(why, str) or len(why) > 100:
            raise HTTPError(400, "A press is answered with its token, the page, ok and a reason of at most 100 characters.")
        self._desk().pressed(self._win(body), token, body["page"], body["ok"], why)
        self._json({"ok": True})

    api_desk_pressed.method = "POST"

    def api_desk_line(self, body):
        """A line typed in the input bar of an app's window (a definition's `line`; tmk/apps.py): the page's own bar, outside the face's frame, so a face can neither call this
        nor make a person type. It runs as a line of the main prompt does (`Desktop.line`), with no question to answer (ask 0); the window must exist, hold an app with a `line`
        and a face, and the epoch must be the one the page drew (the same refusals as a call)."""
        line, desk = self._typed(body), self._desk()
        w = self._guard(desk.line_window, self._win(body), self._epoch(body))
        self.ui.start_turn(desk.line, w, body["epoch"], line)
        self._json({"started": True}, 202)

    api_desk_line.method = "POST"

    def api_desk_set(self, body):
        values = body.get("values")
        if not isinstance(values, dict) or not 0 < len(values) <= MAX_VALUES:
            raise HTTPError(400, f"values must be an object of 1 to {MAX_VALUES} variables.")
        self._json({"ok": True, "rev": self._guard(self._desk().store, self._win(body), values, self._epoch(body), *self._press(body))})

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

    def api_desk_seen(self, body):
        """How the page measured a face (tmk/web/face/bridge.js, said by blocks.js `faceTell`): what `uifiles` reads of a face. A report of a window with no face, or of a frame that is not the
        newest, is of no use and ignored; one that is not as `_seen` says is a 400 for the page to drop (a face cannot reach this route: the page builds the report again from its own fields)."""
        desk, win = self._desk(), self._win(body)
        if not _seen(body):
            raise HTTPError(400, "A report of a face is win, rev, cols, rows, w, h, sw, sh, text, controls, errors and look, each within its limits.")
        frame = desk.frame_of(win)
        if frame is not None and frame.get("face") and frame["rev"] == body["rev"]:
            face_part = {k: body[k] for k in ("w", "h", "sw", "sh", "text", "controls", "errors", "look")}
            desk.drew(win, body["rev"], {"cols": body["cols"], "rows": body["rows"], "page": body["page"], "after": body["after"], "face": face_part})
        self._json({"ok": True})

    api_desk_seen.method = "POST"

    def api_desk_scene(self, body):
        """How the page's desktop looks as a whole (desktop/overlay/scene.ts): what `uifiles.desktop` reads as `/sys/ui/desktop`. One that is not as `_scene` says is a 400 for the page to drop, and
        changes nothing. It is kept for the page that said it (`Desktop.scene`); a face cannot reach this route, and nothing in it is a line, a call or state."""
        desk = self._desk()
        if not _scene(body):
            raise HTTPError(400, "A scene is page, area, compact, focused, wins, dock, errors and look, each within its limits.")
        desk.scene(body)
        self._json({"ok": True})

    api_desk_scene.method = "POST"

    def api_desk_fault(self, body):
        why = body.get("why")
        if not isinstance(why, str):
            raise HTTPError(400, "why must be a string.")
        self._desk().fault(self._win(body), why[:200], self._opt_int(body, "rev", 10**9))      # the frame it failed on, if the page says
        self._json({"ok": True})

    api_desk_fault.method = "POST"

    def api_desk_remove(self, body):
        name = self._word(body, "name", re.compile(r"[a-z][a-z0-9_]{0,15}"), "an app name")
        self._guard(self._desk().remove_app, name, "user")
        self._json({"ok": True})

    api_desk_remove.method = "POST"

    def api_desk_undo(self, body):
        self._json({"said": self._guard(self._desk().undo, "user")})

    api_desk_undo.method = "POST"
