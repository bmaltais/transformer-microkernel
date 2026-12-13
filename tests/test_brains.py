"""tmk/brains.py: brains (fake claude script, local http.server), TOML registry, scorecard and ranking. No real model, no network."""
import http.server
import json
import os
import random
import stat
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import brains
from tmk.brains import (
    Attachment,
    BrainError,
    ClaudeBrain,
    CommandBrain,
    OpenAIBrain,
    Router,
    classify_task,
    load_brains,
)
from tmk.store import DirStore

SECRET = "AIzaSy-SUPERSECRET-0123456789"
PNG = b"\x89PNG\r\n\x1a\n" + b"fake"
FAKE_CLAUDE = r'''#!{python}
import json, os, subprocess, sys, time
log = os.environ["FAKE_LOG"]
line = sys.stdin.readline()
open(log, "w").write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": line}}))
prompt = "".join(c.get("text", "") for c in json.loads(line)["message"]["content"])
if "SLEEP" in prompt:
    child = subprocess.Popen(["sleep", "30"])
    open(log + ".pid", "w").write(str(child.pid))
    time.sleep(30)
if "CRASH" in prompt:
    sys.stderr.write("boom")
    sys.exit(3)
print(json.dumps({{"type": "system", "subtype": "init"}}))
bad = "BAD" in prompt
print(json.dumps({{"type": "result", "subtype": "error" if bad else "success", "is_error": bad, "result": "went wrong" if bad else "hello"}}))
'''


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE_CLAUDE.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.json"))
    return ClaudeBrain("claude", model="haiku", exe=str(exe), timeout=20), tmp_path / "log.json"


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


@pytest.fixture
def server():
    """A 127.0.0.1 chat-completions server. Set s.reply = (status, body) or s.hold = seconds; s.seen holds each request."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            time.sleep(s.hold)
            status, out = s.reply or (200, {"choices": [{"message": {"content": "pong"}}]})
            data = out if isinstance(out, bytes) else json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    s = _Server(("127.0.0.1", 0), H)
    s.seen, s.reply, s.hold, s.url = [], None, 0, f"http://127.0.0.1:{s.server_address[1]}"
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def stopwatch_cancel(delay):
    """(cancel event, list that gets the time the event was set): the call must return soon after."""
    ev, at = threading.Event(), []
    threading.Timer(delay, lambda: (at.append(time.monotonic()), ev.set())).start()
    return ev, at


# ---- the claude brain -------------------------------------------------------------------------------------------------

def test_claude_runs_with_no_reach_and_sends_images(fake_claude, tmp_path):
    b, log = fake_claude
    assert b.ask("SYS", "what is this", [Attachment("a.png", "image/png", PNG)]) == "hello"
    seen = json.loads(log.read_text())
    argv = seen["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--system-prompt") + 1] == "SYS" and argv[argv.index("--model") + 1] == "haiku"
    for flag in ("-p", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands", "--verbose"):
        assert flag in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--input-format") + 1] == argv[argv.index("--output-format") + 1] == "stream-json"
    assert not os.path.exists(seen["cwd"]) and not seen["cwd"].startswith(os.getcwd())   # a private temp dir, removed after
    content = json.loads(seen["stdin"])["message"]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/png"
    assert content[0]["source"]["type"] == "base64" and content[-1] == {"type": "text", "text": "what is this"}


def test_claude_failures_are_brain_errors(fake_claude, tmp_path):
    b, _ = fake_claude
    with pytest.raises(BrainError, match="went wrong"):
        b.ask("s", "BAD")
    with pytest.raises(BrainError, match="exited 3: boom"):
        b.ask("s", "CRASH")
    with pytest.raises(BrainError) as e:
        ClaudeBrain("c", exe=str(tmp_path / "nope")).ask("s", "x")
    assert str(e.value).startswith(brains.TRANSPORT)
    with pytest.raises(BrainError) as e:
        ClaudeBrain("c", exe=b.exe, timeout=0.3).ask("s", "SLEEP")
    assert str(e.value).startswith(brains.TRANSPORT) and "timed out" in str(e.value)


def test_cancel_kills_the_cli_process_group(fake_claude):
    b, log = fake_claude
    cancel, at = stopwatch_cancel(0.4)
    with pytest.raises(BrainError, match="cancelled"):
        b.ask("s", "SLEEP", cancel=cancel)
    assert time.monotonic() - at[0] < 0.4
    pid = int((log.parent / "log.json.pid").read_text())
    time.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)     # the grandchild went with its group


def test_command_brain_reads_stdin(tmp_path):
    script = tmp_path / "cat.sh"
    script.write_text("#!/bin/sh\ncat\n")
    script.chmod(0o755)
    b = CommandBrain("cat", f"{script}")
    out = b.ask("SYS", "hello", [Attachment("n.txt", "text/plain", b"notes")])
    assert out.startswith("SYS") and "hello" in out and "[attached file n.txt]\nnotes" in out
    with pytest.raises(BrainError, match="cannot look at images"):
        b.ask("s", "x", [Attachment("a.png", "image/png", PNG)])


# ---- attachments ------------------------------------------------------------------------------------------------------

def test_text_attachments_are_inlined_and_capped(fake_claude):
    b, log = fake_claude
    big = ("Z" * (brains.MAX_TEXT + 50)).encode()
    b.ask("s", "look", [Attachment("big.txt", "text/plain", big), Attachment("n.py", "application/octet-stream", b"print(1)")])
    text = json.loads(json.loads(log.read_text())["stdin"])["message"]["content"][-1]["text"]
    assert f"[cut: first {brains.MAX_TEXT} of {brains.MAX_TEXT + 50} characters]" in text and "print(1)" in text
    assert text.count("Z") == brains.MAX_TEXT


def test_bad_attachments(fake_claude, tmp_path):
    b, _ = fake_claude
    with pytest.raises(BrainError, match="only text files and images"):
        b.ask("s", "x", [Attachment("a.bin", "application/octet-stream", b"\xff\xfe\x00")])
    with pytest.raises(BrainError, match="image/svg.xml is not supported"):
        b.ask("s", "x", [Attachment("a.svg", "image/svg+xml", b"<svg/>")])
    plain = ClaudeBrain("t", exe=b.exe, vision=False)
    with pytest.raises(BrainError, match="t cannot look at images"):
        plain.ask("s", "x", [Attachment("a.png", "image/png", PNG)])


# ---- the openai brain -------------------------------------------------------------------------------------------------

def test_openai_request_shape(server, monkeypatch):
    monkeypatch.setenv("TEST_KEY", SECRET)
    b = OpenAIBrain("g", server.url, "m1", api_key_env="TEST_KEY", vision=True)
    assert b.ask("SYS", "describe", [Attachment("a.png", "image/png", PNG)]) == "pong"
    req = server.seen[0]
    assert req["path"] == "/v1/chat/completions" and req["auth"] == "Bearer " + SECRET
    assert req["body"]["model"] == "m1" and req["body"]["messages"][0] == {"role": "system", "content": "SYS"}
    user = req["body"]["messages"][1]["content"]
    assert user[0] == {"type": "text", "text": "describe"}
    assert user[1]["image_url"]["url"].startswith("data:image/png;base64,")
    OpenAIBrain("plain", server.url + "/v1", "m").ask("s", "hi")
    assert server.seen[1]["auth"] is None and server.seen[1]["body"]["messages"][1]["content"] == "hi"   # text only: a plain string


def test_openai_non_vision_refuses_images_before_any_request(server):
    with pytest.raises(BrainError, match="cannot look at images"):
        OpenAIBrain("t", server.url, "m").ask("s", "x", [Attachment("a.png", "image/png", PNG)])
    assert server.seen == []


def test_openai_errors(server):
    b = OpenAIBrain("t", server.url, "m")
    server.reply = (500, b"upstream broke")
    with pytest.raises(BrainError, match="HTTP 500.*upstream broke") as e:
        b.ask("s", "x")
    assert not str(e.value).startswith(brains.TRANSPORT)
    for bad in ({"choices": []}, b"not json", {"choices": [{"message": {"content": "  "}}]}):
        server.reply = (200, bad)
        with pytest.raises(BrainError):
            b.ask("s", "x")
    server.reply = (302, b"")
    with pytest.raises(BrainError, match="redirect"):
        b.ask("s", "x")
    with pytest.raises(BrainError) as e:     # nothing listens on port 1
        OpenAIBrain("t", "http://127.0.0.1:1", "m").ask("s", "x")
    assert str(e.value).startswith(brains.TRANSPORT)
    server.hold = 3
    with pytest.raises(BrainError) as e:
        OpenAIBrain("t", server.url, "m", timeout=0.3).ask("s", "x")
    assert str(e.value).startswith(brains.TRANSPORT) and "timed out" in str(e.value)


def test_cancel_drops_the_http_call(server):
    server.hold = 5
    cancel, at = stopwatch_cancel(0.3)
    with pytest.raises(BrainError, match="cancelled"):
        OpenAIBrain("t", server.url, "m").ask("s", "x", cancel=cancel)
    assert time.monotonic() - at[0] < 0.4


def test_secrets_never_reach_errors_or_reprs(server, monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_KEY", SECRET)
    b = OpenAIBrain("g", server.url, "m", api_key_env="TEST_KEY")
    server.reply = (401, f"bad key {SECRET}".encode())
    with pytest.raises(BrainError) as e:
        b.ask("s", "x")
    assert SECRET not in str(e.value) and "***" in str(e.value)
    down = OpenAIBrain("g", f"http://user:{SECRET}@127.0.0.1:1/p?key={SECRET}", "m", api_key_env="TEST_KEY")
    with pytest.raises(BrainError) as e:
        down.ask("s", "x")
    assert SECRET not in str(e.value) and SECRET not in repr(down) and SECRET not in repr(b)
    monkeypatch.delenv("TEST_KEY")
    with pytest.raises(BrainError, match="TEST_KEY is not set"):
        b.ask("s", "x")
    cfg = tmp_path / "b.toml"       # a key pasted where the variable name belongs is refused without echoing it
    cfg.write_text(f'[[brain]]\nname="g"\nkind="openai"\nurl="http://x"\nmodel="m"\napi_key_env="{SECRET}"\n')
    with pytest.raises(BrainError, match="NAME of an environment variable") as e:
        load_brains(cfg)
    assert SECRET not in str(e.value)
    store = DirStore(tmp_path / "s")
    r = Router([b], store)
    monkeypatch.setenv("TEST_KEY", SECRET)
    with pytest.raises(BrainError) as e:
        b.ask("s", "x")
    r.record(b, "command", False, 1.0, str(e.value))
    assert SECRET not in store.get(brains.SCORECARD).decode() and SECRET not in json.dumps(r.scores())


# ---- registry ---------------------------------------------------------------------------------------------------------

def _load(tmp_path, text):
    p = tmp_path / "brains.toml"
    p.write_text(text)
    return load_brains(p)


def test_docstring_example_loads(tmp_path):
    example = "\n".join(l[4:] for l in brains.__doc__.split("Registry")[1].split("\n\n", 1)[1].split("\n\nThe Router")[0].splitlines())
    got = _load(tmp_path, example)
    assert [b.name for b in got] == ["claude", "local", "ollama", "gemini"]
    claude, local, ollama, gemini = got
    assert isinstance(claude, ClaudeBrain) and claude.vision and claude.cost == 1.0 and claude.model == "sonnet"
    assert local.url == "http://127.0.0.1:8080/v1/chat/completions" and local.cost == 0 and not local.vision
    assert ollama.url == "http://127.0.0.1:11434/v1/chat/completions"
    assert gemini.vision and gemini.api_key_env == "GEMINI_API_KEY" and gemini.cost == 0.3


@pytest.mark.parametrize("text,msg", [
    ('[[brain]]\nname="a"\nkind="openai"\nurl="http://x"\nmodel="m"\nmodle="typo"', r"brain 'a': modle is not a key of a openai brain"),
    ('[[brain]]\nname="a"\nkind="openai"\nmodel="m"', r"brain 'a': url is required"),
    ('[[brain]]\nname="a"\nkind="command"\ncommand="x"\nvision=true', r"brain 'a': vision is not a key of a command brain"),
    ('[[brain]]\nname="a"\nkind="gpt"', r"brain 'a': kind must be one of"),
    ('[[brain]]\nname="a"\nkind="claude"\ncost="cheap"', r"brain 'a': cost must be a number"),
    ('[[brain]]\nname="a"\nkind="claude"\ntimeout=0', r"brain 'a': timeout must be a number"),
    ('[[brain]]\nname="a"\nkind="claude"\nvision="yes"', r"brain 'a': vision must be true or false"),
    ('[[brain]]\nname="a"\nkind="openai"\nurl="ftp://x"\nmodel="m"', r"brain 'a': url is not usable"),
    ('[[brain]]\nname="a"\nkind="claude"\n[[brain]]\nname="a"\nkind="claude"', r"brain 'a': name is used twice"),
    ('[[brain]]\nkind="claude"', r"brain #1: 'name'"),
    ('[other]\nx=1', r"only \[\[brain\]\] tables"),
    ('[[brain', r"not valid TOML"),
])
def test_registry_errors_name_the_brain_and_key(tmp_path, text, msg):
    with pytest.raises(BrainError, match=msg):
        _load(tmp_path, text)


def test_registry_without_a_file(tmp_path, monkeypatch):
    with pytest.raises(BrainError, match="cannot read brain config"):
        load_brains(tmp_path / "missing.toml")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert load_brains() == []
    (tmp_path / "claude").write_text("")
    (tmp_path / "claude").chmod(0o755)
    assert [b.name for b in load_brains()] == ["claude"]
    assert _load(tmp_path, "") == []


def test_classify_task():
    img = Attachment("a.png", "image/png", PNG)
    assert classify_task("what is this", [img]) == "vision"
    assert classify_task("show a table of the files") == "ui"
    assert classify_task("make a chart of sizes") == "ui"
    assert classify_task("write a new command that reverses lines") == "build"
    assert classify_task("add a tool to count words") == "build"
    assert classify_task("list the files with details") == "command"
    assert classify_task("") == "command"


# ---- the router -------------------------------------------------------------------------------------------------------

class Fake(brains.Brain):
    pass


def firsts(router, task, n, **kw):
    out = {}
    for _ in range(n):
        name = router.rank(task, **kw)[0].name
        out[name] = out.get(name, 0) + 1
    return out


def test_router_learns_the_better_brain_and_keeps_it_after_a_reload(tmp_path):
    good, weak = Fake("good"), Fake("weak")
    store, world = DirStore(tmp_path), random.Random(7)
    r = Router([good, weak], store, rng=random.Random(1))
    picks = []
    for _ in range(80):
        b = r.rank("build")[0]
        picks.append(b.name)
        ok = world.random() < (0.9 if b is good else 0.3)
        r.record(b, "build", ok, 1.0, "" if ok else "tc failed")
    assert picks[-40:].count("good") >= 34
    assert "weak" in picks                      # it was tried at least once
    again = Router([good, weak], store, rng=random.Random(2))
    assert firsts(again, "build", 100)["good"] >= 90
    assert {(s["brain"], s["task"]) for s in again.scores()} == {("good", "build"), ("weak", "build")}
    assert firsts(again, "ui", 200).get("weak", 0) > 60    # another task type starts even: nothing carries over


def test_uncertain_brains_still_get_probed(tmp_path):
    known, fresh = Fake("known"), Fake("fresh")
    r = Router([known, fresh], DirStore(tmp_path), rng=random.Random(3))
    for _ in range(20):
        r.record(known, "command", True, 0.5)
    got = firsts(r, "command", 300)
    assert 0 < got["fresh"] < 100 and got["known"] > 200


def test_cost_breaks_ties(tmp_path):
    local, cloud = Fake("local", cost=0), Fake("cloud", cost=1)
    r = Router([cloud, local], DirStore(tmp_path), rng=random.Random(4))
    for b in (local, cloud):
        for _ in range(20):
            r.record(b, "command", True, 1.0)
    assert firsts(r, "command", 200)["local"] >= 170


def test_latency_breaks_ties(tmp_path):
    quick, slow = Fake("quick"), Fake("slow")
    r = Router([slow, quick], DirStore(tmp_path), rng=random.Random(5))
    for _ in range(30):
        r.record(quick, "command", True, 1.0)
        r.record(slow, "command", True, 60.0)
    assert firsts(r, "command", 200)["quick"] >= 150


def test_vision_filter_and_single_brain(tmp_path):
    eye, blind = Fake("eye", vision=True), Fake("blind")
    r = Router([blind, eye], DirStore(tmp_path), rng=random.Random(6))
    assert [b.name for b in r.rank("vision", vision=True)] == ["eye"]
    assert sorted(b.name for b in r.rank("command")) == ["blind", "eye"]
    assert Router([blind], DirStore(tmp_path / "x")).rank("vision", vision=True) == []
    solo = Router([blind], DirStore(tmp_path / "y"))
    solo.record("blind", "command", False, 1.0, f"{brains.TRANSPORT} down")
    assert solo.rank("command") == [blind]      # the only brain is never left out
    assert Router([], DirStore(tmp_path / "z")).rank("command") == []


def test_transport_failure_sits_out_for_a_minute(tmp_path):
    now = [1000.0]
    a, b = Fake("a"), Fake("b")
    r = Router([a, b], DirStore(tmp_path), rng=random.Random(8), clock=lambda: now[0])
    r.record(a, "command", False, 5.0, f"{brains.TRANSPORT} a: timed out")
    assert {r.rank("command")[0].name for _ in range(30)} == {"b"} and len(r.rank("command")) == 1
    now[0] += 59
    assert len(r.rank("command")) == 1
    now[0] += 2
    assert len(r.rank("command")) == 2
    r.record(a, "command", False, 5.0, f"{brains.TRANSPORT} a: timed out")     # out again; a good answer ends it
    r.record(a, "command", True, 1.0)
    assert len(r.rank("command")) == 2
    r.record(b, "command", False, 1.0, "bad json")                              # a bad answer is not a transport failure
    assert len(r.rank("command")) == 2


def test_correct_last_turns_one_pass_into_a_fail(tmp_path):
    store = DirStore(tmp_path)
    a = Fake("a")
    r = Router([a], store)
    assert r.correct_last() is False
    r.record(a, "build", True, 2.0)
    assert r.correct_last() is True and r.correct_last() is False
    s = r.scores()[0]
    assert (s["tries"], s["passes"], s["why"]) == (1, 0, "corrected by the user")
    saved = json.loads(store.get(brains.SCORECARD))
    assert saved["calls"][-1]["ok"] is False and Router([a], store).scores() == r.scores()
    r.record(a, "build", False, 1.0, "tc failed")
    assert r.correct_last() is False            # the last call was not a pass


def test_calls_are_kept_and_capped(tmp_path):
    store = DirStore(tmp_path)
    r = Router([Fake("a")], store)
    for i in range(brains.KEEP_CALLS + 5):
        r.record("a", "command", i % 2 == 0, 0.1, f"why {i}")
    calls = json.loads(store.get(brains.SCORECARD))["calls"]
    assert len(calls) == brains.KEEP_CALLS and calls[-1]["why"] == f"why {brains.KEEP_CALLS + 4}"
    assert set(calls[-1]) == {"time", "task", "brain", "ok", "seconds", "why"}
    assert r.scores()[0]["tries"] == brains.KEEP_CALLS + 5       # the tally keeps counting past the log


@pytest.mark.parametrize("junk", [b"", b"{not json", b"[]", b'{"tally": 3, "calls": []}', b'{"tally": {"t": {"b": {"tries": 1}}}, "calls": []}',
                                  b'{"tally": {"t": {"b": {"tries": 1, "passes": 5, "seconds": 1, "why": ""}}}, "calls": []}',
                                  b'{"tally": {}, "calls": [{"x": 1}]}', b"\xff\xfe"])
def test_corrupt_scorecard_starts_fresh(tmp_path, junk):
    store = DirStore(tmp_path)
    store.put(brains.SCORECARD, junk)
    r = Router([Fake("a")], store)
    assert r.scores() == []
    r.record("a", "command", True, 1.0)
    assert Router([Fake("a")], store).scores()[0]["passes"] == 1


def test_router_is_thread_safe(tmp_path):
    r = Router([Fake("a"), Fake("b")], DirStore(tmp_path))
    errors = []

    def turn(n):
        try:
            for i in range(25):
                r.record(r.rank("command")[0], "command", i % 2 == 0, 0.01)
                r.scores()
        except Exception as e:      # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=turn, args=(n,)) for n in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and sum(s["tries"] for s in r.scores()) == 150
    assert len(json.loads(r.store.get(brains.SCORECARD))["calls"]) == 150


def test_cancel_while_the_connect_hangs(monkeypatch):
    """A host that is switched off swallows the connect: there is no socket to shut, and cancel must still return at once."""
    sent = []
    release = threading.Event()
    monkeypatch.setattr(brains.HTTPConnection, "connect", lambda self: release.wait(5))
    monkeypatch.setattr(brains.HTTPConnection, "request", lambda self, *a, **k: sent.append(a))
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    t0 = time.monotonic()
    with pytest.raises(brains.BrainError, match="cancelled"):
        brains.OpenAIBrain("off", "http://127.0.0.1:9", "m").ask("s", "p", cancel=cancel)
    assert time.monotonic() - t0 < 1
    release.set()
    time.sleep(0.1)
    assert sent == []


def test_the_documented_registry_example_loads(tmp_path):
    doc = [ln[4:] for ln in brains.__doc__.splitlines() if ln.startswith("    ")]
    f = tmp_path / "brains.toml"
    f.write_text("\n".join(doc))
    got = {b.name: b for b in brains.load_brains(str(f))}
    assert list(got) == ["claude", "local", "ollama", "gemini"]
    assert got["gemini"].url.endswith("/v1beta/openai/chat/completions") and got["ollama"].url.endswith(":11434/v1/chat/completions")


# ---- review of #15: which address is this machine ---------------------------------------------------------------------------------
@pytest.mark.parametrize("url, local", [
    ("http://127.0.0.1:8080/v1", True), ("http://127.1.2.3/v1", True), ("http://localhost:1/v1", True), ("http://[::1]:8080/v1", True),
    ("http://[::ffff:127.0.0.1]/v1", True), ("http://LOCALHOST/v1", True),
    ("http://127.evil.com/v1", False), ("http://127.0.0.1.evil.com/v1", False), ("http://localhost.evil.com/", False),
    ("http://localhostx/", False), ("http://10.0.0.5/v1", False), ("http://0.0.0.0/v1", False), ("https://api.example.com", False),
    ("http://2130706433/v1", False), ("http://[::ffff:10.0.0.1]/v1", False), ("", False)])
def test_a_brain_is_local_only_when_its_address_is_loopback(url, local):
    from tmk.gate import local_brain
    assert local_brain(url) is local


def test_an_openai_brain_at_a_name_that_only_starts_like_loopback_is_remote():
    from tmk.brains import OpenAIBrain
    assert OpenAIBrain("a", "http://127.evil.com/v1", "m").remote and not OpenAIBrain("b", "http://127.0.0.1:1/v1", "m").remote
