"""Multi-protocol proposers (Issue #5 part 1) + reviewer round-2 nits."""
import glob
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_evolve import live_copy, read_log

from tmk import bake
from tmk.evolve import (
    MAX_RESPONSE_BYTES,
    MOCK_LIBRARY,
    Evolver,
    EvolvingShell,
    OpenAIProposer,
    ProposerError,
    QueueProposer,
    chat_completions_url,
    extract_c,
    make_proposer,
)
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.shell import strip_echo

FENCE = chr(96) * 3
SECRET = "sk-test-SUPERSECRET-0123456789"
REV = MOCK_LIBRARY[("rev", "grow")]
needs_build = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        srv = self.server
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        srv.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": json.loads(body or b"{}")})
        mode = srv.mode
        if mode == "sleep":
            time.sleep(3)
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", srv.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if mode == "huge":
            out = b'{"choices": [{"message": {"content": "' + b"x" * (2 * 1024 * 1024 + 10) + b'"}}]}'
            self.send_response(200)
        elif mode == "500":
            out = json.dumps({"error": f"boom, your key was {self.headers.get('Authorization')}"}).encode()
            self.send_response(500)
        elif mode == "garbage":
            out = b"not json"
            self.send_response(200)
        else:
            content = "Here you go:\n" + FENCE + "c\n" + REV + FENCE + "\nDone."
            out = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        try:
            self.wfile.write(out)
        except BrokenPipeError:
            pass


@pytest.fixture
def http_srv():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    srv.seen, srv.mode = [], "ok"
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv
    srv.shutdown()
    srv.server_close()


def test_chat_url_and_extract():
    assert chat_completions_url("http://h:8080") == "http://h:8080/v1/chat/completions"
    assert chat_completions_url("http://h:8080/") == "http://h:8080/v1/chat/completions"
    assert chat_completions_url("https://api.x.ai/v1") == "https://api.x.ai/v1/chat/completions"
    assert chat_completions_url("https://api.x.ai/v1/") == "https://api.x.ai/v1/chat/completions"
    assert chat_completions_url("http://h/v1/chat/completions") == "http://h/v1/chat/completions"
    txt = FENCE + "c\nint other(void){return 0;}\n" + FENCE + "\n" + FENCE + "c\nstatic int cmd_rev(void) { return 0; }\n" + FENCE
    assert extract_c(txt, "rev").startswith("static int cmd_rev")
    assert extract_c("no code here", "rev") is None and extract_c(None, "rev") is None


def test_openai_happy_path_with_key(http_srv, monkeypatch):
    monkeypatch.setenv("TMK_TEST_KEY", SECRET)
    p = make_proposer("openai", url=http_srv.url + "/", model="qwen-coder", api_key_env="TMK_TEST_KEY", timeout=10)
    prop = p.propose("grow", "rev")
    assert prop.name == "rev" and "static int cmd_rev(void)" in prop.source and "proposer=openai" in prop.source
    assert "Here you go" not in prop.source and len(prop.cases) == 4
    req = http_srv.seen[0]
    assert req["path"] == "/v1/chat/completions" and req["auth"] == "Bearer " + SECRET
    assert req["body"]["model"] == "qwen-coder" and "cmd_rev" in req["body"]["messages"][-1]["content"]
    # no key env -> no Authorization header (local llama-server / Ollama)
    OpenAIProposer(http_srv.url, "m", timeout=10).propose("optimize", "rev", current_source=REV)
    assert http_srv.seen[1]["auth"] is None and REV.strip() in http_srv.seen[1]["body"]["messages"][-1]["content"]


def test_openai_errors_never_leak_the_key(http_srv, monkeypatch):
    monkeypatch.setenv("TMK_TEST_KEY", SECRET)
    p = OpenAIProposer(http_srv.url, "m", api_key_env="TMK_TEST_KEY", timeout=1.0)
    http_srv.mode = "500"
    with pytest.raises(ProposerError) as e:
        p.propose("grow", "rev")
    assert "HTTP 500" in str(e.value) and SECRET not in str(e.value) and SECRET not in repr(e.value)
    assert e.value.__cause__ is None and e.value.__context__ is None or SECRET not in str(e.value.__context__)
    http_srv.mode = "garbage"
    with pytest.raises(ProposerError, match="not a chat completion"):
        p.propose("grow", "rev")
    http_srv.mode = "sleep"
    t0 = time.time()
    with pytest.raises(ProposerError, match="timed out") as e:
        p.propose("grow", "rev")
    assert time.time() - t0 < 2.9 and SECRET not in str(e.value)
    # unreachable endpoint
    dead = OpenAIProposer("http://127.0.0.1:9", "m", api_key_env="TMK_TEST_KEY", timeout=2)
    with pytest.raises(ProposerError, match="cannot reach|network error") as e:
        dead.propose("grow", "rev")
    assert SECRET not in str(e.value)


@needs_build
def test_openai_failure_is_a_clean_rejection(tmp_path, monkeypatch, http_srv):
    """Through the Evolver: logged as a failed attempt, no key in evolution.jsonl, no staging dir left."""
    live = live_copy(tmp_path, monkeypatch)
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tdir))
    monkeypatch.setenv("TMK_TEST_KEY", SECRET)
    http_srv.mode = "500"
    log = tmp_path / "evo.jsonl"
    ev = Evolver(live, OpenAIProposer(http_srv.url, "m", api_key_env="TMK_TEST_KEY", timeout=5), str(log))
    rec = ev.attempt("grow", "rev")
    assert rec["pass"] is False and rec["reason"].startswith("proposer error: openai: HTTP 500")
    assert SECRET not in Path(log).read_text() and list(tdir.iterdir()) == []
    assert live.generation == 0


def _request(p):
    """The request in inbox file `p`, or None when the proposer took it away between the glob and the read."""
    try:
        return json.loads(Path(p).read_text())
    except FileNotFoundError:
        return None


def _responder(qdir, kind, stop, seen):
    """Background agent: answers every inbox request (json or .c)."""
    inbox, outbox = os.path.join(qdir, "inbox"), os.path.join(qdir, "outbox")
    while not stop.is_set():
        for p in glob.glob(os.path.join(inbox, "*.request.json")):
            req = _request(p)
            if req is None or req["id"] in seen:
                continue
            seen[req["id"]] = req
            if kind == "json":
                ans = {"content": "sure\n" + FENCE + "c\n" + MOCK_LIBRARY[(req["tool_name"], req["action"])] + FENCE,
                       "cases": [{"script": "echo xy > /tmp/c\n" + req["tool_name"] + " /tmp/c", "expected_tail": "yx\n"}]}
                tmp = os.path.join(outbox, "." + req["id"] + ".tmp")
                Path(tmp).write_text(json.dumps(ans))
                os.replace(tmp, req["respond_to"]["json"])
            else:
                tmp = os.path.join(outbox, "." + req["id"] + ".tmp")
                Path(tmp).write_text(MOCK_LIBRARY[(req["tool_name"], req["action"])])
                os.replace(tmp, req["respond_to"]["c"])
        time.sleep(0.05)


class _Hook(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.server.got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()


def test_queue_proposer_json_c_webhook_and_timeout(tmp_path):
    hook = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    hook.got = []
    threading.Thread(target=hook.serve_forever, daemon=True).start()
    qdir = str(tmp_path / "q")
    stop, seen = threading.Event(), {}
    try:
        th = threading.Thread(target=_responder, args=(qdir, "json", stop, seen), daemon=True)
        qp = QueueProposer(qdir, timeout=20, webhook=f"http://127.0.0.1:{hook.server_address[1]}/hook", poll=0.05)
        th.start()
        prop = qp.propose("grow", "rev")
        assert "static int cmd_rev" in prop.source and "proposer=queue" in prop.source
        assert len(prop.cases) == 5 and prop.cases[-1]["expected_tail"] == "yx\n" and prop.cases[-1]["script"].endswith("\n")
        req = next(iter(seen.values()))
        assert req["action"] == "grow" and req["tool_name"] == "rev" and "cmd_rev" in req["prompt"]
        assert hook.got and hook.got[0]["event"] == "tmk.proposal_request" and hook.got[0]["id"] == req["id"]
        assert qp.last_webhook["ok"] is True
        assert os.listdir(os.path.join(qdir, "inbox")) == [] and os.listdir(os.path.join(qdir, "outbox")) == []
        assert os.listdir(os.path.join(qdir, "done")) == [req["id"] + ".response.json"]
        stop.set()
        th.join()
        # .c answers, optimize requests carry the current source
        stop, seen = threading.Event(), {}
        th = threading.Thread(target=_responder, args=(qdir, "c", stop, seen), daemon=True)
        th.start()
        prop = QueueProposer(qdir, timeout=20, poll=0.05).propose("optimize", "rev", current_source=REV)
        assert "write(1, iobuf, n);" in prop.source and len(prop.cases) == 4
        assert next(iter(seen.values()))["current_source"] == REV
    finally:
        stop.set()
        hook.shutdown()
    # nobody answers -> clean failure, request removed; a dead webhook is non-fatal
    t0 = time.time()
    qp = QueueProposer(qdir, timeout=0.5, webhook="http://127.0.0.1:9/none", poll=0.05)
    with pytest.raises(ProposerError, match="no answer"):
        qp.propose("grow", "uniq")
    assert time.time() - t0 < 15 and qp.last_webhook["ok"] is False
    assert os.listdir(os.path.join(qdir, "inbox")) == []
    # a responder refusal is reported, not crashed on
    stop2 = threading.Event()

    def refuse():
        while not stop2.is_set():
            for p in glob.glob(os.path.join(qdir, "inbox", "*.request.json")):
                r = _request(p)
                if r is not None:
                    Path(r["respond_to"]["json"]).write_text(json.dumps({"error": "cannot do that"}))
            time.sleep(0.05)

    threading.Thread(target=refuse, daemon=True).start()
    try:
        with pytest.raises(ProposerError, match="declined"):
            QueueProposer(qdir, timeout=10, poll=0.05).propose("grow", "uniq")
    finally:
        stop2.set()


@needs_build
@pytest.mark.slow
def test_queue_proposer_end_to_end_grow(tmp_path, monkeypatch):
    """External agent answers through the file queue -> compile -> bake -> bit-exact gate -> promote."""
    live = live_copy(tmp_path, monkeypatch)
    qdir = str(tmp_path / "q")
    stop, seen = threading.Event(), {}
    th = threading.Thread(target=_responder, args=(qdir, "json", stop, seen), daemon=True)
    th.start()
    try:
        log = tmp_path / "evo.jsonl"
        es = EvolvingShell(live, make_proposer("queue", queue_dir=qdir, timeout=60), str(log), cooldown=0, auto_optimize=False)
        es.run("echo hello queue > /tmp/f")
        st = es.run("rev /tmp/f")
        assert st.get("rerun") and strip_echo(st["stdout"]) == "eueuq olleh\n", read_log(log)
        rec = read_log(log)[0]
        assert rec["pass"] and rec["proposer"] == "queue" and rec["generation"] == 1 and rec["gate_sessions"] == 3 + 5
        assert "proposer=queue" in Path(os.path.join(live.builtins, "rev.c")).read_text()
        es.close()
    finally:
        stop.set()


class _Raising:
    name = "raising"

    def propose(self, action, name, current_source=None):
        raise RuntimeError("proposer exploded")


@needs_build
def test_raising_proposer_leaks_no_staging_dir(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tdir))
    ev = Evolver(live, _Raising(), str(tmp_path / "e.jsonl"))
    rec = ev.attempt("grow", "rev")
    assert rec["pass"] is False and "proposer exploded" in rec["reason"]
    assert list(tdir.iterdir()) == [] and live.generation == 0


@needs_build
@pytest.mark.slow
def test_failed_hot_swap_keeps_pending_reruns(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    es = EvolvingShell(live, make_proposer("mock"), str(tmp_path / "e.jsonl"), auto_optimize=False)
    es.run("echo x > /tmp/a")
    es.run("mkdir /tmp/d; rev /tmp/a")  # not found, but mkdir changed state
    es.pending_rerun = ["mkdir /tmp/d; rev /tmp/a"]
    replay = list(es.replay_log)
    assert replay == ["echo x > /tmp/a", "mkdir /tmp/d; rev /tmp/a"]
    live.generation += 1  # pretend a worker promoted new weights

    def boom(**kw):
        raise RuntimeError("swap failed")

    monkeypatch.setattr(es, "hot_swap", boom)
    with pytest.raises(RuntimeError, match="swap failed"):
        es.poll()
    assert es.pending_rerun == ["mkdir /tmp/d; rev /tmp/a"] and es.replay_log == replay
    assert EvolvingShell._without(replay, ["mkdir /tmp/d; rev /tmp/a"]) == ["echo x > /tmp/a"]
    monkeypatch.undo()
    es.close()


def test_template_key_covers_bake_py(tmp_path, monkeypatch):
    k0 = bake.template_key()
    cp = tmp_path / "bake.py"
    shutil.copy(bake.__file__, cp)
    monkeypatch.setattr(bake, "__file__", str(cp))
    assert bake.template_key() == k0  # same content, same key
    with open(cp, "a") as f:
        f.write("\n# changed expansion logic\n")
    assert bake.template_key() != k0


def _serve(mode):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    srv.seen, srv.mode, srv.daemon_threads = [], mode, True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_openai_redirect_never_forwards_the_key(monkeypatch):
    """B1: a 302 to another host must not be followed (the Bearer token would go with it)."""
    monkeypatch.setenv("TMK_TEST_KEY", SECRET)
    target = _serve("ok")
    src = _serve("redirect")
    try:
        # different host name (localhost vs 127.0.0.1) and port: a cross-host redirect
        src.redirect_to = f"http://localhost:{target.server_address[1]}/v1/chat/completions"
        p = OpenAIProposer(f"http://127.0.0.1:{src.server_address[1]}", "m", api_key_env="TMK_TEST_KEY", timeout=5)
        with pytest.raises(ProposerError, match="refusing to follow HTTP 302 redirect") as e:
            p.propose("grow", "rev")
        assert SECRET not in str(e.value)
        assert src.seen and src.seen[0]["auth"] == "Bearer " + SECRET  # sent only to the configured host
        assert target.seen == []  # never reached, so never saw the Authorization header
        # queue webhooks do not follow redirects either
        qp = QueueProposer(str(_tmpdir()), timeout=0.3, webhook=f"http://127.0.0.1:{src.server_address[1]}/hook", poll=0.05)
        with pytest.raises(ProposerError, match="no answer"):
            qp.propose("grow", "rev")
        assert qp.last_webhook["ok"] is False and target.seen == []
    finally:
        for s_ in (src, target):
            s_.shutdown()
            s_.server_close()


def _tmpdir():
    return tempfile.mkdtemp(prefix="tmk_q_test_")


def test_non_http_schemes_rejected(tmp_path):
    for bad in ("file:///etc/passwd", "ftp://h/v1", "data:text/plain,x", "gopher://h", "http://", "/v1/chat", ""):
        with pytest.raises((ProposerError, ValueError)):  # "" -> "needs a base URL"
            OpenAIProposer(bad, "m")
        with pytest.raises(ProposerError):
            chat_completions_url(bad)
    with pytest.raises(ProposerError):
        QueueProposer(str(tmp_path / "q"), webhook="file:///tmp/x")
    assert chat_completions_url("HTTPS://api.x.ai/v1") == "HTTPS://api.x.ai/v1/chat/completions"
    # the CLI refuses it up front
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py"),
                        "-i", "--evolve", "--proposer", "openai", "--proposer-url", "file:///etc/passwd", "--proposer-model", "m"],
                       capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, check=False)
    assert r.returncode == 2 and "http:// or https://" in r.stderr


def test_openai_response_size_cap():
    srv = _serve("huge")
    try:
        p = OpenAIProposer(f"http://127.0.0.1:{srv.server_address[1]}", "m", timeout=10)
        with pytest.raises(ProposerError, match=f"exceeds {MAX_RESPONSE_BYTES} bytes"):
            p.propose("grow", "rev")
    finally:
        srv.shutdown()
        srv.server_close()
