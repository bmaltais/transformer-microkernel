"""tmk/webui.py against a FakeCockpit: no kernel, no brain, no browser. Security first (token, Host, Origin, content type, body cap,
path traversal), then the event stream (replay, live, Last-Event-ID, slow clients) and the wiring of the POST endpoints."""

import base64
import http.client
import json
import re
import threading
import time
from pathlib import Path

import pytest

from tmk import composer, theme, webui
from tmk.brains import Attachment
from tmk.cockpit import Busy

WEB = Path(webui.__file__).parent / "web"


class FakeCockpit:
    """Just the Cockpit surface of docs/ARCHITECTURE.md that the web frontend touches."""

    def __init__(self):
        self._events, self._subs, self._seq, self._lock = [], [], 0, threading.Lock()
        self.history, self.calls, self.running = ["ls", "cat notes"], [], False
        self.ui_calls = []
        self.numbers = []      # (ask, window) of each submit
        self.gate = None                       # set to an Event to hold a turn open
        self.refusal = ""                      # set to a text: `submit` raises Busy with it (a line that may not run beside the turn that waits for a brain)

    def emit(self, type_, **fields):
        with self._lock:
            self._seq += 1
            ev = {"id": self._seq, "turn": 1, "type": type_, **fields}
            self._events.append(ev)
            subs = list(self._subs)
        for fn in subs:
            fn(ev)
        return ev

    _emit = emit      # (what the cockpit's own code calls)

    def subscribe(self, fn):
        self._subs.append(fn)
        return lambda: self._subs.remove(fn) if fn in self._subs else None

    def events(self, since=0):
        with self._lock:
            return [e for e in self._events if e["id"] > since]

    stops = 0

    def submit(self, line, attachments=(), ask=None, window=None, since=None):
        self.numbers.append((ask, window))
        if self.refusal:
            raise Busy(self.refusal)
        with self._lock:
            if self.running:
                raise Busy("a turn is already running")
            self.running = True
        try:
            self.calls.append(("submit", line, tuple(attachments)))
            self.emit("input", text=line, attachments=[a.name for a in attachments])
            if self.gate:
                self.gate.wait(5)
            self.emit("output", text="ok", cmd=line, tokens=3, seconds=0.1)
            return self.emit("done", ok=True, cancelled=False, seconds=0.1)
        finally:
            self.running = False

    def cancel(self):
        self.calls.append(("cancel",))
        return True

    def ui_event(self, ui, block, event=None, values=None):
        self.ui_calls.append((ui, block, event, values))

    def complete(self, text):
        return [w for w in ("ls", "list", "cat") if w.startswith(text.split(" ")[-1])]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """The host's Omarchy must never leak into a test: an empty $HOME, and no `omarchy font current` subprocess."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(theme, "_family", lambda: None)
    return h


def write_theme(home, bg="#101418", fg="#e0e0e0", accent="#58a6ff", size=None):
    """What Omarchy keeps in ~/.local/state/omarchy/current, plus a ghostty config with the font size."""
    cur = home / ".local" / "state" / "omarchy" / "current"
    (cur / "theme").mkdir(parents=True, exist_ok=True)
    (cur / "theme.name").write_text("test-theme\n")
    rest = 'blue = "#58a6ff"\nred = "#ff6b6b"\ngreen = "#7ee787"\nyellow = "#e3b341"\nmagenta = "#d2a8ff"\ncyan = "#76e3ea"\n'
    (cur / "theme" / "colors.toml").write_text(f'background = "{bg}"\nforeground = "{fg}"\naccent = "{accent}"\n{rest}')
    if size:
        (home / ".config" / "ghostty").mkdir(parents=True, exist_ok=True)
        (home / ".config" / "ghostty" / "config").write_text(f"font-size = {size}\n")


@pytest.fixture
def fake():
    return FakeCockpit()


@pytest.fixture
def ui(fake):
    w = webui.WebUI(fake, port=0)
    w.grace, w.heartbeat = 0.05, 0.2
    w.start()
    yield w
    w.stop()


def req(ui, method, path, body=None, token=True, headers=None, raw=None):
    h = {"Host": f"127.0.0.1:{ui.port}", **(headers or {})}
    if token:
        h["X-TMK-Token"] = ui.token if token is True else token
    if body is not None and raw is None:
        raw = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    c = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=3)
    c.request(method, path, body=raw, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    try:
        return r.status, r, json.loads(data)
    except ValueError:
        return r.status, r, data


def post(ui, path, body, **kw):
    return req(ui, "POST", "/api/" + path, body, **kw)


class SSE:
    def __init__(self, ui, since=0, headers=None):
        self.c = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=3)
        self.c.request("GET", f"/api/events?since={since}", headers={"X-TMK-Token": ui.token, **(headers or {})})
        self.r = self.c.getresponse()

    def next(self):
        """(event, id, data) of the next message, ('comment', ...) for a heartbeat, None at the end of the stream."""
        ev, id_, data = "message", None, None
        while True:
            ln = self.r.readline()
            if not ln:
                return None
            ln = ln.decode().rstrip("\n")
            if ln.startswith(":"):
                return ("comment", None, ln)
            if ln.startswith("event:"):
                ev = ln[6:].strip()
            elif ln.startswith("id:"):
                id_ = int(ln[3:])
            elif ln.startswith("data:"):
                data = json.loads(ln[5:])
            elif ln == "":
                return (ev, id_, data)

    def ids(self, n):
        out = []
        while len(out) < n:
            m = self.next()
            if m and m[0] == "message":
                out.append(m[1])
        return out

    def close(self):
        self.r.close()
        self.c.close()


# ---- the page and its headers ---------------------------------------------------------------------------------------------
def test_the_old_address_goes_to_the_desk_and_blocks_js_is_served_under_the_strict_policy(ui):
    st, r, body = req(ui, "GET", "/", token=False)
    assert st == 302 and r.getheader("Location") == "/desk/" and body == b""      # no fragment in it: a browser keeps its own (`/#token=...`) over a redirect
    assert req(ui, "GET", "/", token=False, headers={"Host": "evil.example"})[0] == 403
    st, r, body = req(ui, "GET", "/blocks.js", token=False)
    csp = r.getheader("Content-Security-Policy")
    assert st == 200 and r.getheader("Content-Type").startswith("text/javascript") and csp == webui.PAGE_CSP and r.getheader("X-Frame-Options") == "DENY"
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp and "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
    assert r.getheader("X-Content-Type-Options") == "nosniff" and r.getheader("Referrer-Policy") == "no-referrer"
    js = body.decode()
    assert "innerHTML" not in js and "outerHTML" not in js and "document.write" not in js and "eval(" not in js and "srcdoc" not in js
    assert ui.url == f"http://127.0.0.1:{ui.port}/desk/#token={ui.token}"


def test_install_manifest_uses_the_style_background_and_serves_an_app_icon(ui, fake):
    from types import SimpleNamespace

    style = SimpleNamespace(doc={"theme": "test", "themes": {"test": {
        "dark": True, "colors": {"background": "#15202b", "foreground": "#e0e0e0", "accent": "#58a6ff"}}}}, generation=0, poll=lambda: False)
    fake.desktop = SimpleNamespace(style=style, components=SimpleNamespace(doc={}))
    st, r, manifest = req(ui, "GET", "/manifest.webmanifest", token=False)
    assert st == 200 and r.getheader("Content-Type") == "application/manifest+json"
    assert manifest["name"] == manifest["short_name"] == "tmk" and manifest["display"] == "standalone"
    assert manifest["start_url"] == "/desk/" and manifest["scope"] == "/desk/"
    assert manifest["theme_color"] == manifest["background_color"] == "#15202b"
    assert manifest["icons"] == [{"src": "/app-icon.svg", "sizes": "any", "type": "image/svg+xml"}]
    st, icon, body = req(ui, "GET", "/app-icon.svg", token=False)
    assert st == 200 and icon.getheader("Content-Type") == "image/svg+xml" and b'width="512"' in body


def test_install_bootstrap_is_same_origin_only_uncached_and_returns_the_current_token(ui):
    st, r, body = req(ui, "GET", "/api/bootstrap", token=False)
    assert st == 200 and body == {"token": ui.token}
    assert r.getheader("Cache-Control") == "no-store" and r.getheader("Cross-Origin-Resource-Policy") == "same-origin"
    assert req(ui, "GET", "/api/bootstrap", token=False, headers={"Origin": "https://evil.example"})[0] == 403
    assert req(ui, "GET", "/api/bootstrap", token=ui.token + "x")[0] == 200


@pytest.mark.parametrize("path", ["/../tmk/webui.py", "/theme.css/x", "/stats", "/theme.css%2f..", "/%2e%2e/webui.py", "/web/../webui.py",
                                  "//etc/passwd", "/app.js/../../webui.py", "/..%2fwebui.py", "/static/app.js", "/index.html", "/frame/",
                                  "/frame/../app.js", "/api/../app.js", "/app.js", "/desktop.js", "/geometry.js", "/desktop.css", "/style.css", "/blocks-page.js", "/theme.css"])
def test_static_paths_are_a_whitelist(ui, path):
    st, _, body = req(ui, "GET", path)
    assert st in (404, 401) and b"import" not in (body if isinstance(body, bytes) else b"")


def test_the_new_desktop_is_served_from_its_folder_under_the_same_policy_plus_own_fonts(ui, tmp_path, monkeypatch):
    (tmp_path / "desk").mkdir()
    (tmp_path / "desk" / "index.html").write_text("<p>desk</p>")
    (tmp_path / "desk" / "f.woff2").write_bytes(b"font")
    (tmp_path / "secret.js").write_text("secret")
    monkeypatch.setattr(webui, "DESK", tmp_path / "desk")
    st, r, body = req(ui, "GET", "/desk/", token=False)
    csp = r.getheader("Content-Security-Policy")
    assert st == 200 and body == b"<p>desk</p>" and "font-src 'self'" in csp and "manifest-src 'self'" in csp and "unsafe-inline" not in csp
    assert csp.replace("manifest-src 'self'; font-src 'self'; ", "") == webui.PAGE_CSP
    assert req(ui, "GET", "/desk/f.woff2", token=False)[2] == b"font"
    for path in ("/desk/../secret.js", "/desk/%2e%2e/secret.js", "/desk/nothing.js", "/desk/f.exe",
                 "/desk/a%00b.js", f"/desk/{'a' * 300}.js", "/desk/" + "a/" * 3000 + "b.js"):      # a NUL byte and names that are too long are no files, not a 500
        assert req(ui, "GET", path, token=False)[0] == 404, path
    assert req(ui, "GET", "/desk/", token=False, headers={"Host": "evil.example"})[0] == 403


# ---- token, Host, Origin, body ---------------------------------------------------------------------------------------------
def test_every_api_call_needs_the_token(ui):
    for method, path in (("GET", "/api/state"), ("GET", "/api/events"), ("GET", "/api/complete?text=l"), ("GET", "/api/bar?text=l"), ("POST", "/api/submit"),
                         ("POST", "/api/cancel"), ("POST", "/api/frame"), ("GET", "/api/desk")):
        for tok in (False, "wrong", ui.token[:-1], ui.token + "x"):
            st, _, body = req(ui, method, path, {} if method == "POST" else None, token=tok)
            assert st == 401 and "token" in body["error"], (method, path, tok)
    assert req(ui, "GET", "/api/state")[0] == 200
    assert req(ui, "GET", "/api/state?token=" + ui.token, token=False)[0] == 401          # a token in the URL is never accepted


def test_host_is_checked_against_dns_rebinding(ui):
    for host in ("evil.example", f"evil.example:{ui.port}", "127.0.0.1", f"127.0.0.1.evil.example:{ui.port}", f"[::1]:{ui.port}"):
        for path in ("/", "/api/state", "/frame/x"):
            st = req(ui, "GET", path, headers={"Host": host})[0]
            assert st == 403, (host, path)
    assert req(ui, "GET", "/api/state", headers={"Host": f"localhost:{ui.port}"})[0] == 200


def test_origin_is_checked_on_posts(ui):
    for origin in ("http://evil.example", "null", f"http://127.0.0.1:{ui.port + 1}", f"https://127.0.0.1:{ui.port}"):
        assert post(ui, "cancel", {}, headers={"Origin": origin})[0] == 403, origin
    assert post(ui, "cancel", {}, headers={"Origin": f"http://127.0.0.1:{ui.port}"})[0] == 200
    assert post(ui, "cancel", {}, headers={"Origin": f"http://localhost:{ui.port}"})[0] == 200


def test_posts_must_be_json_and_under_the_cap(ui):
    st, _, body = post(ui, "cancel", None, raw=b"{}", headers={"Content-Type": "text/plain"})
    assert st == 415 and "json" in body["error"].lower()
    assert post(ui, "cancel", None, raw=b"{}", headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 415
    assert post(ui, "cancel", None, raw=b"{}", headers={"Content-Type": "application/json; charset=utf-8"})[0] == 200
    assert post(ui, "submit", None, raw=b"{nope", headers={"Content-Type": "application/json"})[0] == 400
    assert post(ui, "submit", None, raw=b"[1]", headers={"Content-Type": "application/json"})[0] == 400
    c = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=3)      # claims one byte over the cap, sends none: refused before reading
    c.request("POST", "/api/submit", headers={"Host": f"127.0.0.1:{ui.port}", "X-TMK-Token": ui.token, "Content-Type": "application/json",
                                              "Content-Length": str(webui.MAX_BODY + 1)})
    r = c.getresponse()
    assert r.status == 413 and f"{webui.MAX_BODY >> 20} MB" in json.loads(r.read())["error"]


def test_wrong_method_and_unknown_api(ui):
    assert req(ui, "GET", "/api/submit")[0] == 405
    assert post(ui, "state", {})[0] == 405
    assert post(ui, "nothing", {})[0] == 404 and req(ui, "GET", "/api/__class__")[0] == 404


# ---- event stream ------------------------------------------------------------------------------------------------------------
def test_sse_replays_then_goes_live_in_order(ui, fake):
    for i in range(3):
        fake.emit("status", text=f"s{i}")
    s = SSE(ui, since=1)
    assert s.r.status == 200 and s.r.getheader("Content-Type") == "text/event-stream"
    assert s.ids(2) == [2, 3]
    assert s.next()[0] == "ready"
    fake.emit("status", text="live1")
    fake.emit("status", text="live2")
    assert s.ids(2) == [4, 5]
    m = s.next()                                                   # idle: a heartbeat comment, not silence
    assert m[0] == "comment"
    s.close()


def test_sse_last_event_id_wins_over_a_lower_since(ui, fake):
    for i in range(4):
        fake.emit("status", text=f"s{i}")
    s = SSE(ui, since=0, headers={"Last-Event-ID": "2"})
    assert s.ids(2) == [3, 4]
    s.close()


def test_sse_no_event_is_lost_or_doubled_while_replaying(ui, fake):
    stop = threading.Event()

    def spam():
        while not stop.is_set():
            fake.emit("status", text="x")
            time.sleep(0.0005)

    t = threading.Thread(target=spam)
    t.start()
    time.sleep(0.05)
    s = SSE(ui, since=0)
    ids = s.ids(150)
    stop.set()
    t.join()
    s.close()
    assert ids == list(range(ids[0], ids[0] + 150)) and ids[0] == 1


def test_a_slow_client_never_blocks_the_turn_and_resumes_with_last_event_id(ui, fake):
    s = SSE(ui)
    assert s.next()[0] == "ready"                                  # connected, then never reads again while the turn runs
    blob = "x" * 200_000
    t0 = time.monotonic()
    for _ in range(webui.CLIENT_QUEUE + 100):
        fake.emit("output", text=blob, cmd="", tokens=0, seconds=0)
    assert time.monotonic() - t0 < 2
    seen = []
    while (m := s.next()):                                         # the server cut the stream: it ends cleanly
        if m[0] == "message":
            seen.append(m[1])
    assert len(seen) < webui.CLIENT_QUEUE + 100
    last = seen[-1] if seen else 0
    again = SSE(ui, since=0, headers={"Last-Event-ID": str(last)})
    assert again.ids(1) == [last + 1]
    again.close()


def test_client_queue_is_bounded_and_push_never_blocks():
    c = webui._Client()
    for i in range(webui.CLIENT_QUEUE + 5):
        c.push({"id": i})
    assert c.q.get_nowait() is webui._DROP and c.q.empty()


def test_stop_ends_open_streams_and_clients_leaving_are_forgotten(ui, fake):
    s = SSE(ui)
    assert s.next()[0] == "ready"
    gone = SSE(ui)
    assert gone.next()[0] == "ready"
    gone.close()
    for _ in range(40):                                            # a vanished client is noticed at the next write
        fake.emit("status", text="x")
        time.sleep(0.01)
        if len(ui._clients) == 1:
            break
    assert len(ui._clients) == 1
    ui.stop()
    deadline = time.monotonic() + 2
    while s.next() is not None:
        assert time.monotonic() < deadline
    assert fake._subs == []


# ---- turns -----------------------------------------------------------------------------------------------------------------
def wait_for(cond, secs=2):
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def test_submit_is_202_then_409_while_busy(ui, fake):
    fake.gate = threading.Event()
    st, _, body = post(ui, "submit", {"line": "ls"})
    assert st == 202 and body == {"started": True}
    wait_for(lambda: fake.running)
    st, _, body = post(ui, "submit", {"line": "ls again"})
    assert st == 409 and "already running" in body["error"]
    fake.gate.set()
    wait_for(lambda: not fake.running)
    assert [c[1] for c in fake.calls if c[0] == "submit"] == ["ls"]
    assert post(ui, "submit", {"line": "   "})[0] == 400 and post(ui, "submit", {})[0] == 400
    assert post(ui, "submit", {"line": "x" * (composer.MAX_TEXT + 1)})[0] == 400
    assert post(ui, "submit", {"line": "x" * (webui.MAX_LINE + 1)})[0] == 202           # a long text is no longer a "line": it is taken up to the composer's limit


def test_submit_takes_a_text_of_many_lines(ui, fake):
    text = "look at this:\n" + "a log line\n" * 5000
    assert post(ui, "submit", {"line": text})[0] == 202
    wait_for(lambda: fake.calls)
    assert fake.calls[0][1] == text


def test_submit_takes_a_text_up_to_the_composers_limit_and_no_more(ui, fake):
    assert post(ui, "submit", {"line": "x" * (composer.MAX_TEXT + 1)})[0] == 400 and fake.calls == []
    assert post(ui, "submit", {"line": "x\n" * (composer.MAX_TEXT // 2)})[0] == 202


def test_submit_decodes_attachments(ui, fake):
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
    att = {"name": "../../etc/pic.png", "mime": "image/png", "data": base64.b64encode(png).decode()}
    assert post(ui, "submit", {"line": "what is this", "attachments": [att]})[0] == 202
    wait_for(lambda: fake.calls)
    (_, _line, atts), = fake.calls
    assert isinstance(atts[0], Attachment) and atts[0].data == png and atts[0].mime == "image/png" and "/" not in atts[0].name
    wait_for(lambda: not fake.running)
    for bad in ({**att, "data": "not base64!"}, {**att, "mime": "image/png; x=y"}, {"name": "a"}, "str"):
        st, _, body = post(ui, "submit", {"line": "x", "attachments": [bad]})
        assert st == 400 and body["error"].endswith(".")
    assert post(ui, "submit", {"line": "x", "attachments": [att] * 9})[0] == 400


def test_a_full_set_of_attachments_and_the_longest_line_fit_the_body_cap_and_one_byte_more_is_refused(ui, fake):
    each = composer.MAX_ATTACH_TOTAL // webui.MAX_ATTACH
    full = [{"name": f"f{i}.bin", "mime": "application/octet-stream", "data": base64.b64encode(bytes(each)).decode()} for i in range(webui.MAX_ATTACH)]
    line = "é" * composer.MAX_TEXT      # the worst case once escaped: six bytes a character
    assert post(ui, "submit", {"line": line, "attachments": full})[0] == 202
    wait_for(lambda: fake.calls)
    assert sum(len(a.data) for a in fake.calls[0][2]) == composer.MAX_ATTACH_TOTAL
    wait_for(lambda: not fake.running)
    over = [*full[:-1], {**full[-1], "data": base64.b64encode(bytes(each + 1)).decode()}]
    st, _, body = post(ui, "submit", {"line": "x", "attachments": over})
    assert st == 413 and "15 MB" in body["error"]


def test_the_other_endpoints_reach_the_cockpit(ui, fake):
    st, _, state = req(ui, "GET", "/api/state")
    assert st == 200 and state["history"] == ["ls", "cat notes"] and set(state) == {"history", "theme", "look"}      # what the page reads (the history) and the look's stamp
    assert req(ui, "GET", "/api/complete?text=cat%20l")[2] == {"candidates": ["ls", "list"]}
    assert req(ui, "GET", "/api/bar?text=cat%20l")[2] == {}      # the bar is off in this cockpit
    assert post(ui, "cancel", {})[2] == {"cancelled": True}
    assert [c[0] for c in fake.calls] == ["cancel"]
    for gone in ("stats", "pin", "unpin", "open", "ui_event", "desk_popout", "desk_layout", "desk_style", "desk_key"):      # what only the old page called
        assert post(ui, gone, {})[0] == 404, gone


# ---- html apps -------------------------------------------------------------------------------------------------------------
def test_html_blocks_are_served_as_a_sandboxed_frame_with_their_own_csp(ui):
    app = "<button id=b>go</button><script>document.getElementById('b').onclick=()=>tmk.call('go',{n:1})</script>"
    st, _, body = post(ui, "frame", {"html": app})
    assert st == 200
    st, r, doc = req(ui, "GET", "/frame/" + body["id"], token=False)       # an iframe navigation cannot send the header
    csp = r.getheader("Content-Security-Policy")
    assert st == 200 and "sandbox allow-scripts" in csp and "default-src 'none'" in csp and "script-src 'unsafe-inline'" in csp
    assert "allow-same-origin" not in csp and "connect-src" not in csp and "img-src data:" in csp
    assert app.encode() in doc and b"parent.postMessage" in doc and doc.index(b"window.tmk") < doc.index(b"<button")
    assert "var " not in webui.FRAME_HEAD                                   # a global of the head would break an app that declares the same name
    assert r.getheader("Connection-Allowlist") == "()"                      # no host at all, not even a preconnect
    assert "webrtc" not in csp and doc.index(b"RTCPeerConnection") < doc.index(b"<button")     # the head removes WebRTC first
    assert req(ui, "GET", "/frame/nope", token=False)[0] == 404
    assert post(ui, "frame", {"html": ""})[0] == 400
    for _ in range(webui.MAX_FRAMES + 2):
        fid = post(ui, "frame", {"html": "<p>x"})[2]["id"]
    assert req(ui, "GET", "/frame/" + body["id"], token=False)[0] == 404 and req(ui, "GET", "/frame/" + fid, token=False)[0] == 200


def test_tui_mini_app_is_sandboxed_and_callbacks_return_to_its_original_ui(ui, fake):
    app = """<button onclick="tmk.call('go',{n:1})">go</button>"""
    url = ui.add_tui_frame(app, "u3", 2)
    fid = url.split("/tui/")[1].split("#", 1)[0]
    assert url.endswith(f"/tui/{fid}#token={ui.token}")
    st, r, page = req(ui, "GET", f"/tui/{fid}", token=False)
    assert st == 200 and r.getheader("Content-Security-Policy") == webui.PAGE_CSP
    assert f'src="/frame/{fid}"'.encode() in page and b'sandbox="allow-scripts"' in page and b'/tui-app.js' in page
    assert ui.token.encode() not in page
    st, r, frame = req(ui, "GET", f"/frame/{fid}", token=False)
    assert st == 200 and "sandbox allow-scripts" in r.getheader("Content-Security-Policy") and app.encode() in frame
    assert post(ui, "tui_event", {"frame": fid, "name": "go", "values": {"n": 1}})[0] == 202
    wait_for(lambda: fake.ui_calls)
    assert fake.ui_calls == [("u3", 2, "go", {"n": 1})]
    assert post(ui, "tui_event", {"frame": "A" * 22, "name": "go"})[0] == 404
    assert post(ui, "tui_event", {"frame": fid, "name": "x" * 25})[0] == 400


def test_serve_prints_the_url_and_stops_on_ctrl_c(fake, capsys, monkeypatch):
    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(webui.time, "sleep", interrupt)
    webui.serve(fake, port=0)
    out = capsys.readouterr().out
    assert re.search(r"http://127\.0\.0\.1:\d+/desk/#token=\S+", out) and fake._subs == []


def test_serve_window_explains_headless_mode_and_keeps_the_manual_url(fake, capsys, monkeypatch):
    from types import SimpleNamespace

    fake.runtime = SimpleNamespace(state=SimpleNamespace(path="/tmp"))
    monkeypatch.setenv("DISPLAY", "")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    def interrupt(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(webui.time, "sleep", interrupt)
    webui.serve(fake, port=0, window=True)
    out = capsys.readouterr().out
    assert "cannot open a browser window (no graphical display is available)" in out
    assert re.search(r"http://127\.0\.0\.1:\d+/desk/#token=\S+", out) and fake._subs == []


def test_a_refused_line_gets_the_cockpits_reason_in_the_409_and_the_page_keeps_its_text_and_ignores_the_events_of_a_line_beside(ui, fake):
    """#34: the reason is the cockpit's (one decision, not a copy in the page); a line beside is no turn of the busy bar."""
    fake.refusal = "a turn is waiting for a brain, and this line cannot run beside it: it needs a brain"
    st, _, body = post(ui, "submit", {"line": "ask more"})
    assert st == 409 and body["error"] == "A turn is waiting for a brain, and this line cannot run beside it: it needs a brain. Wait for it or press Stop."
    fake.refusal = ""


# ---- the desktop theme ------------------------------------------------------------------------------------------------------
def test_desk_theme_css_puts_the_palette_and_font_on_unkernels_variables(ui, home, monkeypatch):
    assert ui._look is None                                          # built on first use, not by the constructor
    st, r, body = req(ui, "GET", "/desk/theme.css", token=False)
    assert st == 200 and body == b"" and r.getheader("Content-Type") == "text/css; charset=utf-8"      # no theme, no sheet
    assert r.getheader("X-Frame-Options") == "DENY" and r.getheader("Cache-Control") == "no-store" and r.getheader("X-Content-Type-Options") == "nosniff"
    assert req(ui, "GET", "/desk/theme.css?v=abc", token=False)[0] == 200 and req(ui, "GET", "/api/state")[2]["theme"] == ""
    write_theme(home, size=11)
    ui.theme_poll = 0
    monkeypatch.setattr(theme, "_family", lambda: "Fira Code")
    st, r, body = req(ui, "GET", "/desk/theme.css", token=False)
    css = body.decode()
    assert st == 200 and r.getheader("Content-Security-Policy") == webui.DESK_CSP and r.getheader("Cross-Origin-Resource-Policy") == "same-origin"
    assert css.startswith(":root[data-theme] {") and "color-scheme: dark;" in css and "--color-bg: #101418;" in css and "--color-accent: #58a6ff;" in css
    assert '--font-mono: "Fira Code"' in css and "--font-sans: var(--font-mono);" in css
    assert "--bg:" not in css and "--size" not in css and "--wm-glass: #1014189e;" in css and "prefers-reduced-transparency: reduce" in css                  # tmk's own names stay out of it
    assert req(ui, "GET", "/desk/theme.css", token=False, headers={"Host": "evil.example"})[0] == 403
    assert re.fullmatch(r"[0-9a-f]{10}", req(ui, "GET", "/api/state")[2]["theme"])


def test_the_stamp_follows_a_theme_switch_and_is_polled_at_most_every_two_seconds(ui, home):
    write_theme(home)
    first = req(ui, "GET", "/api/state")[2]["theme"]
    write_theme(home, bg="#fafafa", fg="#202020")                    # a switch right after: inside the poll interval, so not seen yet
    assert req(ui, "GET", "/api/state")[2]["theme"] == first and webui.WebUI.theme_poll == 2.0
    ui._theme_at -= 1.5                                              # the request above did not start the two seconds again
    assert req(ui, "GET", "/api/state")[2]["theme"] == first
    ui._theme_at -= 1.5
    second = req(ui, "GET", "/api/state")[2]["theme"]
    ui.theme_poll = 0
    assert second != first and "color-scheme: light;" in req(ui, "GET", "/desk/theme.css", token=False)[2].decode()
    assert req(ui, "GET", "/api/state")[2]["theme"] == second        # unchanged files: the same stamp


def test_the_server_follows_the_cockpit_only_while_it_runs(fake):
    w = webui.WebUI(fake, port=0)
    assert fake._subs == []
    w.start()
    assert len(fake._subs) == 1
    w.stop()
    assert fake._subs == []


def test_blocks_js_reads_no_table_or_chart_option_from_a_payload():
    js = (WEB / "blocks.js").read_text()
    assert "b.stacked" not in js and "b.num" not in js and "b.tips" not in js      # (the page's own `opt` has only `fit`, `rev`: nothing else is read)


def test_every_font_size_follows_the_base_size_and_the_default_is_unchanged():
    css = (WEB / "style.css").read_text()
    assert re.search(r":root \{[^}]*--size: 14px;", css)
    sizes = {k: v for k, v in re.findall(r"--(fs-[a-z]+): ([^;]+);", css)}
    assert set(sizes) == {"fs-xs", "fs-s", "fs-m", "fs-big"} and "10px" in sizes["fs-xs"]    # the floor for small text
    for ln in css.splitlines():
        rest = re.sub(r"--[\w-]+:[^;]*;", "", ln)                  # the variables themselves may hold px
        assert not re.search(r"\bfont(-size)?:[^;}]*\d(\.\d+)?px", rest), ln
    for want in ("11rem / 14", "12rem / 14", "13rem / 14"):         # 14px base: the 11, 12 and 13 px of before
        assert want in css


def test_a_line_says_which_question_its_page_shows_and_a_window_which_it_answers_and_only_numbers_are_taken(ui, fake):
    def taken(body):
        n = len(fake.numbers)
        assert post(ui, "submit", body)[0] == 202
        deadline = time.time() + 5
        while len(fake.numbers) == n and time.time() < deadline:
            time.sleep(0.01)
        return fake.numbers[n:]
    assert taken({"line": ":approve", "q": 3}) == [(3, None)]
    assert taken({"line": ":approve"}) == [(0, None)]            # a page that says nothing shows nothing: a stale tab decides nothing asked since
    assert taken({"line": ":approve", "q": None}) == [(0, None)]
    assert taken({"line": ":approve", "window": 3}) == [(0, 3)]    # the security window's own answer
    for field in ("q", "window"):
        for bad in ("3", True, [3], {"n": 3}, 1.5):
            assert post(ui, "submit", {"line": ":approve", field: bad})[0] == 400


def test_the_input_bar_answers_the_page_with_the_ghost_and_the_hint_of_the_text_and_nothing_when_it_is_off_or_gone_quiet(ui, fake, monkeypatch):
    from tmk import bar

    class FakeBar:      # answers the text it is asked, as `bar.Bar` does on its thread; "mute" gets no answer, "boom" turns the bar off
        def __init__(self, cockpit, deliver):
            self.deliver, self.stopped = deliver, threading.Event()

        def offer(self, text):
            if text == "boom":
                self.deliver("input bar off for this session")
            elif text != "mute":
                threading.Thread(target=self.deliver, args=(bar.Offer(text, text + " notes", "cat: show a file"),)).start()

        def stop(self):
            self.stopped.set()
    monkeypatch.setattr(bar, "Bar", FakeBar)
    monkeypatch.setattr(ui.bar, "WAIT", 0.3)
    fake.bar_on = True
    assert req(ui, "GET", "/api/bar?text=cat")[2] == {"ghost": "cat notes", "hint": "cat: show a file"}
    assert req(ui, "GET", "/api/bar?text=mute")[2] == {}      # no answer in time: nothing is offered
    fake.bar_on = False
    assert req(ui, "GET", "/api/bar?text=cat")[2] == {} and ui.bar.bar is None      # `:bar off`: the bar is closed
    fake.bar_on = True
    assert req(ui, "GET", "/api/bar?text=boom")[2] == {} and ui.bar.bar is False      # gone for the session
    assert req(ui, "GET", "/api/bar?text=cat")[2] == {}


class _Cockpit:
    bar_on = True

    def _emit(self, *a, **k):
        pass


class _HeldBar:      # takes every text and answers none
    def __init__(self, cockpit, deliver):
        self.offered = []

    def offer(self, text):
        self.offered.append(text)

    def stop(self):
        pass


def test_a_newer_ask_of_the_input_bar_frees_the_older_one_at_once_so_it_holds_no_connection(monkeypatch):
    from tmk import bar
    monkeypatch.setattr(bar, "Bar", _HeldBar)
    answers = webui._BarAnswers(_Cockpit())
    answers.WAIT = 20
    got, t0 = [], time.monotonic()
    first = threading.Thread(target=lambda: got.append(answers.ask("a")))
    first.start()
    while not answers.want:
        time.sleep(0.005)
    answers.WAIT = 0.2
    assert answers.ask("ab") == {}
    first.join(5)
    assert got == [{}] and time.monotonic() - t0 < 5      # the first did not wait its 20 s


def test_the_input_bar_going_off_between_the_lock_and_the_offer_is_an_empty_answer_not_an_error(monkeypatch):
    from tmk import bar
    monkeypatch.setattr(bar, "Bar", _HeldBar)
    answers = webui._BarAnswers(_Cockpit())
    answers.WAIT = 0.05

    class Gone:      # the lock of the ask is let go, and then `:bar off` (or the bar's own "off") sets the bar to False before the offer
        def __init__(self, lock):
            self.lock = lock

        def __enter__(self):
            self.lock.acquire()

        def __exit__(self, *a):
            self.lock.release()
            if answers.bar:
                answers.bar = False
    answers.lock = Gone(threading.Lock())
    assert answers.ask("cat") == {}
    assert answers.bar is False
