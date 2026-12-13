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

from tmk import webui
from tmk.brains import Attachment
from tmk.cockpit import Busy
from tmk.ui_schema import UIError

WEB = Path(webui.__file__).parent / "web"


class FakeCockpit:
    """Just the Cockpit surface of docs/ARCHITECTURE.md that the web frontend touches."""

    def __init__(self):
        self._events, self._subs, self._seq, self._lock = [], [], 0, threading.Lock()
        self.history, self.calls, self.running = ["ls", "cat notes"], [], False
        self.gate = None                       # set to an Event to hold a turn open
        self.router = type("R", (), {"scores": staticmethod(lambda: [{"brain": "fake", "task": "command", "passes": 3}])})()

    def emit(self, type_, **fields):
        with self._lock:
            self._seq += 1
            ev = {"id": self._seq, "turn": 1, "type": type_, **fields}
            self._events.append(ev)
            subs = list(self._subs)
        for fn in subs:
            fn(ev)
        return ev

    def subscribe(self, fn):
        self._subs.append(fn)
        return lambda: self._subs.remove(fn) if fn in self._subs else None

    def events(self, since=0):
        with self._lock:
            return [e for e in self._events if e["id"] > since]

    def submit(self, line, attachments=()):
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

    def ui_event(self, ui, block, event=None, values=None):
        if ui != "u1" or event == "nope":
            raise UIError("this block declares no such callback")
        self.calls.append(("ui_event", ui, block, event, values))
        return self.emit("done", ok=True, cancelled=False, seconds=0)

    def cancel(self):
        self.calls.append(("cancel",))
        return True

    def telemetry(self):
        return {"busy": self.running, "tok_s": 1.5, "context_tokens": 10, "tools": 4, "brain": "fake", "post": "pass", "net": False}

    def pins(self):
        return ["demo"]

    def pin(self, ui, name):
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", name):
            raise ValueError("a pin name is 1 to 40 characters of a-z, 0-9, _ and -")
        self.calls.append(("pin", ui, name))

    def unpin(self, name):
        self.calls.append(("unpin", name))
        return True

    def open_pin(self, name):
        if name != "demo":
            raise UIError(f"no pinned UI named {name!r}")
        return self.emit("ui", ui="u9", payload={"title": "demo", "blocks": [{"type": "text", "text": "hi"}]}, pinned="demo")

    def complete(self, text):
        return [w for w in ("ls", "list", "cat") if w.startswith(text.split(" ")[-1])]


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
def test_page_is_served_with_a_strict_csp_and_no_inline_code(ui):
    st, r, body = req(ui, "GET", "/", token=False)
    assert st == 200 and r.getheader("Content-Type").startswith("text/html")
    csp = r.getheader("Content-Security-Policy")
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
    assert r.getheader("X-Content-Type-Options") == "nosniff" and r.getheader("Referrer-Policy") == "no-referrer"
    html = body.decode()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html) and not re.search(r"\son[a-z]+\s*=", html) and "style=" not in html
    js = (WEB / "app.js").read_text()
    assert "innerHTML" not in js and "outerHTML" not in js and "document.write" not in js and "eval(" not in js
    assert "'unsafe-inline'" not in webui.PAGE_CSP
    for path in ("/app.js", "/style.css"):
        assert req(ui, "GET", path, token=False)[0] == 200
    assert ui.url == f"http://127.0.0.1:{ui.port}/#token={ui.token}"


@pytest.mark.parametrize("path", ["/../tmk/webui.py", "/%2e%2e/webui.py", "/web/../webui.py", "//etc/passwd", "/app.js/../../webui.py",
                                  "/..%2fwebui.py", "/static/app.js", "/index.html", "/frame/", "/frame/../app.js", "/api/../app.js"])
def test_static_paths_are_a_whitelist(ui, path):
    st, _, body = req(ui, "GET", path)
    assert st in (404, 401) and b"import" not in (body if isinstance(body, bytes) else b"")


# ---- token, Host, Origin, body ---------------------------------------------------------------------------------------------
def test_every_api_call_needs_the_token(ui):
    for method, path in (("GET", "/api/state"), ("GET", "/api/events"), ("GET", "/api/complete?text=l"), ("POST", "/api/submit"), ("POST", "/api/cancel"),
                         ("POST", "/api/pin"), ("POST", "/api/frame")):
        for tok in (False, "wrong", ui.token[:-1], ui.token + "x"):
            st, _, body = req(ui, method, path, {} if method == "POST" else None, token=tok)
            assert st == 401 and "token" in body["error"], (method, path, tok)
    assert req(ui, "GET", "/api/state")[0] == 200
    assert req(ui, "GET", "/api/state?token=" + ui.token, token=False)[0] == 401          # a token in the URL is never accepted


def test_host_is_checked_against_dns_rebinding(ui):
    for host in ("evil.example", f"evil.example:{ui.port}", "127.0.0.1", f"127.0.0.1.evil.example:{ui.port}", "[::1]:%d" % ui.port):
        for path in ("/", "/api/state", "/frame/x"):
            st, _, body = req(ui, "GET", path, headers={"Host": host})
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
    c = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=3)      # claims 21 MB, sends none: refused before reading
    c.request("POST", "/api/submit", headers={"Host": f"127.0.0.1:{ui.port}", "X-TMK-Token": ui.token, "Content-Type": "application/json",
                                              "Content-Length": str(21 * 1024 * 1024)})
    r = c.getresponse()
    assert r.status == 413 and "20 MB" in json.loads(r.read())["error"]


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
    assert post(ui, "submit", {"line": "x" * (webui.MAX_LINE + 1)})[0] == 400


def test_submit_decodes_attachments(ui, fake):
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
    att = {"name": "../../etc/pic.png", "mime": "image/png", "data": base64.b64encode(png).decode()}
    assert post(ui, "submit", {"line": "what is this", "attachments": [att]})[0] == 202
    wait_for(lambda: fake.calls)
    (_, line, atts), = fake.calls
    assert isinstance(atts[0], Attachment) and atts[0].data == png and atts[0].mime == "image/png" and "/" not in atts[0].name
    wait_for(lambda: not fake.running)
    for bad in ({**att, "data": "not base64!"}, {**att, "mime": "image/png; x=y"}, {"name": "a"}, "str"):
        st, _, body = post(ui, "submit", {"line": "x", "attachments": [bad]})
        assert st == 400 and body["error"].endswith(".")
    assert post(ui, "submit", {"line": "x", "attachments": [att] * 9})[0] == 400


def test_ui_event_is_forwarded_and_undeclared_ones_are_refused(ui, fake):
    st, _, _ = post(ui, "ui_event", {"ui": "u1", "block": 2, "event": "go", "values": {"a": 1}})
    assert st == 202
    wait_for(lambda: fake.calls)
    assert fake.calls == [("ui_event", "u1", 2, "go", {"a": 1})]
    st, _, body = post(ui, "ui_event", {"ui": "u1", "block": 2, "event": "nope"})
    assert st == 400 and "no such callback" in body["error"]
    st, _, body = post(ui, "ui_event", {"ui": "u2", "block": 0})
    assert st == 400
    for bad in ({"ui": "u1"}, {"ui": "u1", "block": "0"}, {"block": 0}, {"ui": "u1", "block": 0, "values": []}, {"ui": "u1", "block": 0, "event": 3}):
        assert post(ui, "ui_event", bad)[0] == 400, bad


def test_the_other_endpoints_reach_the_cockpit(ui, fake):
    st, _, state = req(ui, "GET", "/api/state")
    assert st == 200 and state["history"] == ["ls", "cat notes"] and state["pins"] == ["demo"] and state["telemetry"]["tok_s"] == 1.5
    assert state["scores"][0]["brain"] == "fake"
    assert req(ui, "GET", "/api/complete?text=cat%20l")[2] == {"candidates": ["ls", "list"]}
    assert post(ui, "cancel", {})[2] == {"cancelled": True}
    assert post(ui, "pin", {"ui": "u1", "name": "mine"})[2] == {"pins": ["demo"]}
    st, _, body = post(ui, "pin", {"ui": "u1", "name": "Bad Name!"})
    assert st == 400 and "1 to 40" in body["error"]
    assert post(ui, "pin", {"ui": "u1"})[0] == 400
    assert post(ui, "unpin", {"name": "demo"})[0] == 200
    st, _, body = post(ui, "open", {"name": "demo"})
    assert st == 200 and body["payload"]["title"] == "demo" and body["ui"] == "u9"
    st, _, body = post(ui, "open", {"name": "ghost"})
    assert st == 400 and "ghost" in body["error"]
    assert [c[0] for c in fake.calls] == ["cancel", "pin", "unpin"]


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
    assert "webrtc 'block'" in csp and doc.index(b"RTCPeerConnection") < doc.index(b"<button")     # the head removes WebRTC first
    assert req(ui, "GET", "/frame/nope", token=False)[0] == 404
    assert post(ui, "frame", {"html": ""})[0] == 400
    for _ in range(webui.MAX_FRAMES + 2):
        fid = post(ui, "frame", {"html": "<p>x"})[2]["id"]
    assert req(ui, "GET", "/frame/" + body["id"], token=False)[0] == 404 and req(ui, "GET", "/frame/" + fid, token=False)[0] == 200


def test_page_never_embeds_payload_html(ui, fake):
    fake.emit("ui", ui="u1", payload={"title": "t", "blocks": [{"type": "html", "html": "<script>alert(1)</script>"}]}, pinned=None)
    html = req(ui, "GET", "/", token=False)[2].decode()
    assert "alert(1)" not in html and "srcdoc" not in html and "srcdoc" not in (WEB / "app.js").read_text()


def test_serve_prints_the_url_and_stops_on_ctrl_c(fake, capsys, monkeypatch):
    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(webui.time, "sleep", interrupt)
    webui.serve(fake, port=0)
    out = capsys.readouterr().out
    assert re.search(r"http://127\.0\.0\.1:\d+/#token=\S+", out) and fake._subs == []


def test_page_has_a_busy_indicator_and_the_script_drives_it_from_the_turn_events(ui):
    """Issue #21: the spinner/clock element is in the page, the script shows it from input to done, and folds a brain's fetch."""
    html = req(ui, "GET", "/", token=False)[2].decode()
    assert 'id="working"' in html and 'role="status"' in html and 'id="spin"' in html and 'id="working-text"' in html
    js = (WEB / "app.js").read_text()
    assert '$("working").hidden = !b' in js and "setBusy(true)" in js and "setBusy(false)" in js and "ev.fold" in js
    assert 'case "status":' in js and "workText = ev.text" in js
    css = (WEB / "style.css").read_text()
    assert "@keyframes tmk-spin" in css and "#working[hidden]" in css and "details.fold" in css

