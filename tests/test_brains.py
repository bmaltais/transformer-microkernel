"""tmk/brains.py: brains (fake claude script, local http.server), TOML registry, scorecard and ranking. No real model, no network."""
import json
import os
import random
import stat
import sys
import threading
import time

import pytest
from fake_http import sse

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
    assert "--effort" not in argv
    for flag in ("-p", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands", "--verbose"):
        assert flag in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--input-format") + 1] == argv[argv.index("--output-format") + 1] == "stream-json"
    assert not os.path.exists(seen["cwd"]) and not seen["cwd"].startswith(os.getcwd())   # a private temp dir, removed after
    content = json.loads(seen["stdin"])["message"]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/png"
    assert content[0]["source"]["type"] == "base64" and content[-1] == {"type": "text", "text": "what is this"}


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_claude_effort_is_passed_to_the_cli(fake_claude, effort):
    base, log = fake_claude
    ClaudeBrain("claude", exe=base.exe, effort=effort).ask("SYS", "hello")
    argv = json.loads(log.read_text())["argv"]
    assert argv[argv.index("--effort") + 1] == effort


@pytest.mark.parametrize(("word", "sent"), [("none", "low"), ("minimal", "low"), ("low", "low"), ("medium", "medium"), ("high", "high"), ("xhigh", "xhigh"), ("max", "max")])
def test_claude_rounds_an_effort_word_it_lacks_up_to_the_lowest_it_has(fake_claude, word, sent):
    base, log = fake_claude
    for brain, kw in ((ClaudeBrain("a", exe=base.exe, effort=word), {}), (ClaudeBrain("b", exe=base.exe), {"effort": word})):      # the entry's word and a call's
        brain.ask("SYS", "hello", **kw)
        argv = json.loads(log.read_text())["argv"]
        assert argv[argv.index("--effort") + 1] == sent


def test_a_call_chooses_its_model_and_effort_over_the_entry_for_that_call_only(fake_claude):
    base, log = fake_claude       # model = "haiku"
    brain = ClaudeBrain("c", model="haiku", exe=base.exe, effort="low", timeout=20)
    brain.ask("S", "q", model="opus", effort="max")
    argv = json.loads(log.read_text())["argv"]
    assert (argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) == ("opus", "max")
    brain.ask("S", "q")
    argv = json.loads(log.read_text())["argv"]
    assert (argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) == ("haiku", "low")


@pytest.mark.parametrize(("model", "effort"), [("--dangerously-skip-permissions", None), ("a b", None), (None, "extreme"), (None, "--x"), (None, "HIGH")])
def test_a_call_that_names_no_model_or_no_effort_of_the_scale_is_refused_before_anything_runs(fake_claude, model, effort):
    base, log = fake_claude
    with pytest.raises(BrainError, match="model name|effort must be"):
        base.ask("S", "q", model=model, effort=effort)
    assert not log.exists()


def test_claude_reports_an_unsupported_effort_flag(tmp_path):
    exe = tmp_path / "old-claude"
    exe.write_text("#!/bin/sh\nprintf '%s\\n' \"unknown option '--effort'\" >&2\nexit 2\n")
    exe.chmod(0o755)
    with pytest.raises(BrainError, match="Claude CLI does not support --effort"):
        ClaudeBrain("claude", exe=str(exe), effort="low").ask("s", "hello")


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
    assert "reasoning_effort" not in req["body"]
    OpenAIBrain("plain", server.url + "/v1", "m").ask("s", "hi")
    assert server.seen[1]["auth"] is None and server.seen[1]["body"]["messages"][1]["content"] == "hi"   # text only: a plain string


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_openai_effort_is_sent_as_reasoning_effort(server, effort):
    OpenAIBrain("g", server.url, "m", effort=effort).ask("s", "hello")
    assert server.seen[0]["body"]["reasoning_effort"] == effort


def test_an_openai_call_chooses_its_model_and_effort_and_a_rejected_effort_is_still_dropped(server, capsys):
    brain = OpenAIBrain("g", server.url, "m", effort="low")
    brain.ask("s", "hello", model="m2", effort="xhigh")
    brain.ask("s", "again")
    assert (server.seen[0]["body"]["model"], server.seen[0]["body"]["reasoning_effort"]) == ("m2", "xhigh")
    assert (server.seen[1]["body"]["model"], server.seen[1]["body"]["reasoning_effort"]) == ("m", "low")
    server.reply = lambda body: ((400, {"error": {"message": "Unknown parameter: reasoning_effort"}})
                                 if "reasoning_effort" in body else (200, {"choices": [{"message": {"content": "pong"}}]}))
    assert OpenAIBrain("h", server.url, "m").ask("s", "x", effort="none") == "pong"      # no entry effort: the call's word alone is retried without
    assert "reasoning_effort" in server.seen[2]["body"] and "reasoning_effort" not in server.seen[3]["body"]
    assert capsys.readouterr().err.count("server rejected reasoning_effort") == 1


def test_openai_retries_once_without_rejected_effort(server, capsys):
    server.reply = lambda body: ((400, {"error": {"message": "Unknown parameter: reasoning_effort"}})
                                 if "reasoning_effort" in body else (200, {"choices": [{"message": {"content": "pong"}}]}))
    brain = OpenAIBrain("g", server.url, "m", effort="high")
    assert brain.ask("s", "hello") == "pong"
    assert "reasoning_effort" in server.seen[0]["body"] and "reasoning_effort" not in server.seen[1]["body"]
    assert brain.ask("s", "again") == "pong"
    assert "reasoning_effort" not in server.seen[2]["body"]
    assert capsys.readouterr().err.count("server rejected reasoning_effort") == 1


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
    example = "\n".join(row[4:] for row in brains.__doc__.split("Registry")[1].split("\n\n", 1)[1].split("\n\nThe Router")[0].splitlines())
    got = _load(tmp_path, example)
    assert [b.name for b in got] == ["claude", "local", "ollama", "gemini"]
    claude, local, ollama, gemini = got
    assert isinstance(claude, ClaudeBrain) and claude.vision and claude.cost == 1.0 and claude.model == "sonnet" and claude.effort == "high"
    assert local.url == "http://127.0.0.1:8080/v1/chat/completions" and local.cost == 0 and not local.vision and local.effort == "low"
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
    ('[[brain]]\nname="a"\nkind="claude"\neffort="extreme"', r"brain 'a': effort must be one of none, minimal, low, medium, high, xhigh, max"),
    ('[[brain]]\nname="a"\nkind="command"\ncommand="x"\neffort="low"', r"brain 'a': effort is not a key of a command brain"),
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


def test_a_file_becomes_an_attachment_by_its_name_and_content():
    from tmk.brains import attachment
    assert attachment("a.png", b"\x89PNG").mime == "image/png"
    assert attachment("notes.md", "café".encode()).mime == "text/markdown" and attachment("data.json", b"{}").mime == "text/plain"      # an application type is text too
    assert attachment("README", b"hello").mime == "text/plain" and attachment("a.txt", b"").data == b""
    with pytest.raises(ValueError, match="neither an image nor text"):
        attachment("blob.bin", bytes(range(128, 256)))


# ---- the timeout is silence, not the length of an answer ----------------------------------------------------------------------

CHATTY = r'''#!{python}
import json, sys, time
if {live}:
    sys.stdin.readline()
for i in range(7):
    print(json.dumps({{"type": "stream_event", "n": i}}) if {live} else "word%d " % i, flush=True)
    time.sleep(0.3)
print(json.dumps({{"type": "result", "subtype": "success", "result": "whole"}}) if {live} else "end", flush=True)
'''
CHATTY_SECONDS = 2.1    # longer than the 1 s of silence the tests allow


def chatty(tmp_path, live=False):
    script = tmp_path / "chatty.py"
    script.write_text(CHATTY.format(python=sys.executable, live=live))
    script.chmod(0o755)
    return script


def chatty_http(server):
    pieces = []
    for i in range(7):
        pieces += [*sse(f"w{i} ", done=False), 0.3]
    server.reply = lambda body: (200, [*pieces, b"data: [DONE]\n\n"])
    return OpenAIBrain("t", server.url, "m", timeout=1)


def command_call(tmp_path):
    return lambda: CommandBrain("c", str(chatty(tmp_path)), timeout=1).ask("s", "q", on_event=lambda *a: None).strip().endswith("end")


def test_a_command_that_keeps_printing_is_not_killed_by_the_silence_limit(tmp_path):
    started = time.monotonic()
    assert command_call(tmp_path)()
    assert time.monotonic() - started > CHATTY_SECONDS


def test_a_conversation_process_that_keeps_sending_lines_is_not_killed_by_the_silence_limit(tmp_path):
    live = brains._Live([str(chatty(tmp_path, live=True))], "live")
    try:
        started = time.monotonic()
        assert live.turn("q\n", threading.Event(), 1)["result"] == "whole"
        assert time.monotonic() - started > CHATTY_SECONDS
    finally:
        live.close()


def test_an_http_stream_that_keeps_coming_is_not_killed_by_the_silence_limit(server):
    started = time.monotonic()
    assert chatty_http(server).ask("s", "q", on_event=lambda *a: None).startswith("w0 w1")
    assert time.monotonic() - started > CHATTY_SECONDS


def test_a_command_that_goes_silent_is_killed_and_the_error_says_silent(tmp_path):
    silent = CommandBrain("c", "sh -c 'printf start; sleep 30 & wait'", timeout=1)
    started = time.monotonic()
    with pytest.raises(BrainError) as e:
        silent.ask("s", "q")
    assert time.monotonic() - started < 3 and str(e.value).startswith(f"{brains.TRANSPORT} c: timed out, silent for 1 s")


def test_the_total_cap_ends_a_brain_that_never_stops_trickling(tmp_path, server, monkeypatch):
    monkeypatch.setattr(brains, "MAX_ANSWER", 1.0)
    live = brains._Live([str(chatty(tmp_path, live=True))], "live")
    try:
        for call in (command_call(tmp_path), lambda: live.turn("q\n", threading.Event(), 1), lambda: chatty_http(server).ask("s", "q", on_event=lambda *a: None)):
            started = time.monotonic()
            with pytest.raises(BrainError, match=r"timed out, over the 1 s limit for one answer"):
                call()
            assert time.monotonic() - started < 2.5
    finally:
        live.close()


# ---- the model of a claude brain with none of its own -------------------------------------------------------------------------------------------
def test_a_claude_brain_without_a_model_asks_for_sonnet_and_one_with_a_model_for_that_one(fake_claude, tmp_path):
    b, log = fake_claude
    plain = ClaudeBrain("plain", exe=b.exe, timeout=20)
    assert plain.model is None and plain.using == "sonnet" and plain.model_shown() == "sonnet (/etc/model)"
    plain.ask("S", "q")
    argv = json.loads(log.read_text())["argv"]
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert b.using == "haiku" and b.model_shown() == "haiku"


def test_etc_model_sets_the_default_of_the_claude_brains_and_never_the_one_of_an_entry(fake_claude):
    b, log = fake_claude
    plain, other = ClaudeBrain("plain", exe=b.exe, timeout=20), CommandBrain("c", "cat")
    assert brains.use_model_file([plain, b, other], b"opus\n") == ""
    assert (plain.using, b.using) == ("opus", "haiku")
    plain.ask("S", "q")
    argv = json.loads(log.read_text())["argv"]
    assert argv[argv.index("--model") + 1] == "opus"
    assert brains.use_model_file([plain], None) == "" and plain.using == "sonnet"      # no file: back to sonnet


@pytest.mark.parametrize("raw", [b"opus\n", b"  opus  \nmore lines\n", b"claude-opus-4-1-20250805", b"sonnet[1m]", b"my.model_2-x"])
def test_model_from_takes_the_first_line_when_it_is_a_model_name(raw):
    model, effort, note = brains.model_from(raw)
    assert note == "" and effort == "" and model == raw.decode().strip().splitlines()[0].strip()
    assert brains.model_from(raw.decode()) == (model, "", "")      # text as well as bytes


@pytest.mark.parametrize("raw", [None, b"", b"\n", b"  \n", ""])
def test_model_from_an_empty_or_missing_file_is_sonnet_without_a_note(raw):
    assert brains.model_from(raw) == ("sonnet", "", "")


@pytest.mark.parametrize("raw", [b"--model", b"-x", b"--foo=bar", b"a;b", b"$(id)", b"../x", b"a" * 65, b"\xff\xfe", b"\n--foo\n", b"-x high"])
def test_model_from_a_line_that_could_be_a_flag_or_is_no_name_is_sonnet_with_a_note(raw):
    model, effort, note = brains.model_from(raw)
    assert (model, effort) == ("sonnet", "") and "model name" in note and "/etc/model" in note and "--" not in note


@pytest.mark.parametrize("word", brains._EFFORTS)
def test_model_from_a_second_word_on_the_scale_is_the_effort(word):
    assert brains.model_from(f"opus {word}\n") == ("opus", word, "")
    assert brains.model_from(f"  opus   {word}  \nmore\n") == ("opus", word, "")


@pytest.mark.parametrize("raw", [b"opus extreme", b"opus --foo", b"opus HIGH", b"opus high more", b"o p"])
def test_model_from_a_bad_effort_word_keeps_the_model_and_gives_a_note_without_the_line(raw):
    model, effort, note = brains.model_from(raw)
    assert model == raw.split()[0].decode() and effort == "" and "effort" in note and "/etc/model" in note and "--" not in note and "extreme" not in note


def test_etc_model_sets_the_default_effort_and_an_entry_effort_wins(fake_claude):
    b, log = fake_claude       # (model = "haiku")
    plain, own = ClaudeBrain("plain", exe=b.exe, timeout=20), ClaudeBrain("own", exe=b.exe, timeout=20, effort="low")
    assert brains.use_model_file([plain, own, b], b"opus high\n") == ""
    assert (plain.using, b.using, own.using) == ("opus", "haiku", "opus") and plain.effort_shown() == "high (/etc/model)" and own.effort_shown() == "low"
    for brain, effort in ((plain, "high"), (b, "high"), (own, "low")):      # a model of the entry does not stop the file's effort, and the entry's effort wins
        brain.ask("S", "q")
        argv = json.loads(log.read_text())["argv"]
        assert argv[argv.index("--effort") + 1] == effort
    assert brains.use_model_file([plain], b"opus\n") == "" and plain.effort_shown() == "default"      # "opus" alone: the CLI's own effort
    plain.ask("S", "q")
    assert "--effort" not in json.loads(log.read_text())["argv"]
    assert "effort" in brains.use_model_file([plain], b"opus extreme\n") and plain._effort() == ""      # a bad word: a note, the default effort


def test_a_brains_file_claude_entry_without_a_model_follows_etc_model_and_one_with_a_model_does_not(tmp_path):
    cfg = tmp_path / "brains.toml"
    cfg.write_text('[[brain]]\nname = "a"\nkind = "claude"\n[[brain]]\nname = "b"\nkind = "claude"\nmodel = "haiku"\n')
    a, b = load_brains(cfg)
    assert (a.using, b.using) == ("sonnet", "haiku")
    brains.use_model_file([a, b], b"opus")
    assert (a.using, b.using) == ("opus", "haiku")


def test_with_no_brains_file_the_claude_brain_runs_sonnet(monkeypatch):
    monkeypatch.setattr(brains.shutil, "which", lambda name: "/usr/bin/claude")
    [claude] = load_brains()
    assert claude.model is None and claude.using == "sonnet"
    assert claude._argv("S")[claude._argv("S").index("--model") + 1] == "sonnet"


# ---- the command brain's holes ------------------------------------------------------------------------------------------------------------------
def test_a_command_brain_fills_its_model_and_effort_holes_as_single_argv_words(tmp_path):
    exe = tmp_path / "echo-args"
    exe.write_text("#!/bin/sh\nprintf '%s|' \"$@\"\n")
    exe.chmod(0o755)
    brain = CommandBrain("c", f"{exe} -m {{model}} -e {{effort}} --keep {{model}}x", timeout=5)
    assert brain.ask("s", "q", model="my.model", effort="high") == "-m|my.model|-e|high|--keep|{model}x|"      # a hole is a whole word, nothing more
    assert CommandBrain("c", f"{exe} plain", timeout=5).ask("s", "q", model="m", effort="low") == "plain|"       # no hole: nothing is added
    with pytest.raises(BrainError, match=r"\{effort\} and this call chose none"):
        brain.ask("s", "q", model="m")
    with pytest.raises(BrainError, match="model name"):
        brain.ask("s", "q", model="a b", effort="low")


# ---- the gate hands a call's model and effort to each kind --------------------------------------------------------------------------------------
def test_gate_ask_hands_the_model_and_effort_of_a_call_to_the_brain_and_only_when_it_chose_them(fake_claude, server, tmp_path):
    from tmk import policy as P
    from tmk.actions import parse_reply
    from tmk.gate import Gate

    gate = Gate.for_store(DirStore(tmp_path / "docs"), P.DEV, (), env={})
    base, log = fake_claude
    gate.ask(ClaudeBrain("c", exe=base.exe, timeout=20), "S", "q", lambda raw: raw, model="opus", effort="none")
    argv = json.loads(log.read_text())["argv"]
    assert (argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) == ("opus", "low")
    gate.ask(OpenAIBrain("g", server.url, "m"), "S", "q", lambda raw: raw, model="m2", effort="minimal")
    assert (server.seen[0]["body"]["model"], server.seen[0]["body"]["reasoning_effort"]) == ("m2", "minimal")

    class Old:      # a brain written before the choice: it is never given the keywords
        name, cost, streams = "old", 0.0, False

        def ask(self, system, prompt, attachments=(), cancel=None):
            return json.dumps({"say": "ok", "actions": []})
    assert gate.ask(Old(), "S", "q", parse_reply).value.say == "ok"
    with pytest.raises(BrainError, match="effort must be"):
        gate.ask(ClaudeBrain("c", exe=base.exe, timeout=20), "S", "q", lambda raw: raw, effort="extreme")
