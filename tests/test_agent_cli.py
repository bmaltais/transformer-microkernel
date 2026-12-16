"""P2, the agent-cli kind (docs/ARCHITECTURE.md, "Agent CLIs"): the profiles in packs/brains/agents, the parsers, the argv and env a profile makes, and the self-check that decides whether a CLI whose
tool lock is fragile (grok, copilot) is offered at all. Fake CLIs only (tests/fake_agent.py prints what the probe recorded); the claude profile's own behaviour is the other brain tests."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_agent

from tmk import brains as B
from tmk.brains import AgentBrain, BrainError, ClaudeBrain


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """`make(flavor, tools=, version=, fail=)`: an AgentBrain of the shipped profile of that name whose exe is the fake CLI; `checks` is a folder of the test's; the log of its runs is `.log`."""
    def make(flavor, tools="none", version="fake 1.0", fail=False, name=None, **kw):
        exe, log = fake_agent.install(tmp_path, flavor)
        for k, v in (("FAKE_FLAVOR", flavor), ("FAKE_LOG", str(log)), ("FAKE_TOOLS", tools), ("FAKE_VERSION", version)):
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("FAKE_FAIL", "1") if fail else monkeypatch.delenv("FAKE_FAIL", raising=False)
        b = AgentBrain(name or flavor, flavor, exe=str(exe), timeout=20, **kw)
        b.checks, b.log = str(tmp_path / "checks"), log
        return b
    return make


def ask(b, prompt="Reply with the single word: pong", system="SYS", **kw):
    return b.ask(system, prompt, **kw)


def test_every_shipped_profile_is_valid_and_makes_the_brain_of_its_parser():
    for name in ("claude", "grok", "copilot"):
        assert B.load_profile(name)["argv"][0] == "{exe}"
    assert isinstance(B._brain_from({"name": "c", "kind": "agent-cli", "profile": "claude"}, 1, set()), ClaudeBrain)
    g = B._brain_from({"name": "g", "kind": "agent-cli", "profile": "grok", "model": "grok-4.6", "effort": "low", "cost": 2}, 1, set())
    assert type(g) is AgentBrain and g.model == "grok-4.6" and g.remote and not g.vision and g.cost == 2.0


@pytest.mark.parametrize("table, why", [
    ({"kind": "agent-cli"}, "profile is required"),
    ({"kind": "agent-cli", "profile": "nosuch"}, "no such agent profile"),
    ({"kind": "agent-cli", "profile": "../claude"}, "short lower-case word"),
    ({"kind": "agent-cli", "profile": "grok", "model": "--yolo"}, "must be a model name"),
    ({"kind": "agent-cli", "profile": "grok", "url": "http://x"}, "is not a key of a agent-cli brain"),
])
def test_an_agent_cli_entry_is_checked(table, why):
    with pytest.raises(BrainError, match=why):
        B._brain_from({"name": "x", **table}, 1, set())


def test_a_profile_that_would_break_a_call_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(B, "_profiles", {})
    good = 'exe = "x"\nparser = "json"\nargv = ["{exe}"]\n'
    for n, (text, why) in enumerate([(good + 'bogus = 1', "bogus is not a key"), (good.replace("{exe}", "sh"), "must start with {exe}"), (good + 'files = { "../x" = "y" }', "folder-relative"),
                                      (good + 'efforts = ["turbo"]', "words of"), (good.replace("json", "yaml"), "must be one of"), (good + 'live = true', "needs the claude-stream-json"),
                                      (good + 'model = "-m"', "model names")]):
        (tmp_path / f"p{n}.toml").write_text(text)
        with pytest.raises(BrainError, match=why):
            B.load_profile(f"p{n}")
    (tmp_path / "ok.toml").write_text(good)
    assert B.load_profile("ok")["exe"] == "x"


def test_grok_is_run_with_its_whole_lock_in_an_empty_folder_with_its_env(cli):
    b = cli("grok", effort="xhigh")
    assert ask(b) == "pong" and b.check() == ""
    run = fake_agent.runs(b.log)[-1]
    argv = run["argv"]
    assert argv[argv.index("--tools") + 1] == "todo_write" and "--disallowed-tools" in argv and argv[argv.index("--disallowed-tools") + 1] == "todo_write,search_tool,use_tool"
    assert {"--no-plan", "--no-subagents", "--disable-web-search", "--no-memory"} <= set(argv) and argv[argv.index("--sandbox") + 1] == "strict"
    assert argv[argv.index("-m") + 1] == "grok-4.7" and argv[argv.index("--reasoning-effort") + 1] == "xhigh" and argv[argv.index("--output-format") + 1] == "json"
    assert run["prompt"] == "Reply with the single word: pong" and run["system"] == "SYS" and run["files"] == ["prompt.txt", "system.txt"]      # text goes in files, not argv
    assert all(run["env"][f"GROK_{who}_{what}_ENABLED"] == "false" for who in ("CLAUDE", "CURSOR") for what in ("AGENTS", "HOOKS", "MCPS", "RULES", "SKILLS"))
    assert not Path(run["cwd"]).exists()      # the folder went with the call


def test_grok_json_gives_the_answer_the_model_and_the_figures(cli):
    b, seen = cli("grok"), []
    assert ask(b, on_event=lambda kind, text: seen.append((kind, text))) == "pong" and b.answered == "grok-4.7-build"
    assert ("tokens", (2740 + 1152, 23, 0.0021)) in seen and ("text", "pong") in seen


def test_copilot_is_run_with_its_agent_file_and_the_prompt_on_stdin(cli):
    b = cli("copilot", model="gpt-6-luna", effort="none")
    assert ask(b, "a long question " * 20000) == "pong"
    run = fake_agent.runs(b.log)[-1]
    argv = run["argv"]
    assert run["prompt"].startswith("a long question") and len(run["prompt"]) > 300_000 and "-p" not in argv      # stdin has no 128 KB limit
    assert run["files"] == [".github/agents/brain.agent.md"] and run["system"] == "---\ndescription: tmk brain, no tools\ntools: []\n---\nSYS\n" and argv[:2] == ["--agent", "brain"]
    assert "--available-tools=nosuchtool" in argv and "--deny-tool=shell" in argv and "--no-custom-instructions" in argv and argv[argv.index("--model") + 1] == "gpt-6-luna"
    assert argv[argv.index("--reasoning-effort") + 1] == "none" and run["env"]["COPILOT_AUTO_UPDATE"] == "false"


def test_copilot_jsonl_gives_the_final_answer_the_model_that_answered_and_the_credits(cli):
    b, seen = cli("copilot"), []
    assert ask(b, on_event=lambda kind, text: seen.append((kind, text))) == "pong" and b.answered == "mai-code-2-flash"      # (the default model is auto: Copilot says which one answered)
    assert seen[-1] == ("tokens", (None, 25, pytest.approx(12187000 / 1e9 * 0.01))) and "--reasoning-effort" not in fake_agent.runs(b.log)[-1]["argv"]      # no effort is sent to auto


def test_a_word_of_the_log_is_a_model_name_or_nothing():
    assert B._answering("mai-code-2-flash") == "mai-code-2-flash" and B._answering("a b") == B._answering("x" * 70) == B._answering(None) == B._answering("-x") == ""


@pytest.mark.parametrize("flavor, model, word, sent", [
    ("grok", "grok-4.7", "none", "low"), ("grok", "grok-4.7", "max", "xhigh"), ("grok", "grok-4.5", "xhigh", "high"), ("grok", "grok-4.7", "medium", "medium"),
    ("copilot", "gpt-6-luna", "none", "none"), ("copilot", "gpt-6-luna", "minimal", "low"), ("copilot", "kimi-k3.1-pro", "medium", "high"), ("copilot", "auto", "high", ""),
    ("copilot", "claude-haiku-4.5", "low", "")])
def test_an_effort_word_is_rounded_to_what_the_model_takes(cli, flavor, model, word, sent):
    b = cli(flavor)
    assert b._effort(word, model) == sent


def test_the_check_passes_once_for_a_version_and_a_new_brain_reads_the_verdict(cli, tmp_path):
    b = cli("grok", version="grok 1.0.106")
    assert b.check() == "" and len(fake_agent.runs(b.log)) == 2      # the tool question, and `ls` (in stream-json, where a tool call is an event)
    argvs = [r["argv"] for r in fake_agent.runs(b.log)]
    assert all(a[a.index("--output-format") + 1] == "stream-json" for a in argvs) and b.check() == "" and len(fake_agent.runs(b.log)) == 2
    again = cli("grok", version="grok 1.0.106")
    assert again.check() == "" and ask(again) == "pong" and len(fake_agent.runs(b.log)) == 3      # only the call itself
    saved = json.loads((tmp_path / "checks" / "grok.json").read_text())
    assert saved["why"] == "" and saved["version"] == "grok 1.0.106"


def test_a_new_version_is_checked_again(cli):
    b = cli("copilot", version="v1")
    assert b.check() == "" and len(fake_agent.runs(b.log)) == 2
    assert cli("copilot", version="v1").check() == "" and len(fake_agent.runs(b.log)) == 2
    assert cli("copilot", version="v2").check() == "" and len(fake_agent.runs(b.log)) == 4


def test_a_cli_that_lists_tools_never_answering_none_is_off_and_stays_off(cli):
    b = cli("grok", tools="list", version="v1")
    why = b.check()
    assert "switched off" in why and "never answered NONE" in why and "v1" in why and "grok.json" in why and len(fake_agent.runs(b.log)) == B.ASKS
    with pytest.raises(BrainError, match="grok: switched off"):
        ask(b)
    n = len(fake_agent.runs(b.log))
    with pytest.raises(BrainError, match="switched off"):      # a new brain object reads the verdict: no run
        ask(cli("grok", tools="none", version="v1"))
    assert len(fake_agent.runs(b.log)) == n
    assert cli("grok", tools="none", version="v2").check() == ""      # a new version is asked again


@pytest.mark.parametrize("tools, what", [("event_q", "asked what tools it has"), ("event_ls", "asked to run ls")])
def test_one_tool_event_in_the_check_is_enough_to_refuse_a_cli(cli, tools, what):
    b = cli("grok" if tools == "event_q" else "copilot", tools=tools)
    assert "switched off" in b.check() and what in b.check()
    with pytest.raises(BrainError, match="switched off"):
        ask(b)


def test_the_check_is_no_verdict_when_the_cli_could_not_run(cli, tmp_path):
    b = cli("grok", fail=True)
    for _ in range(2):
        with pytest.raises(BrainError, match="not signed in"):      # the CLI's own words
            ask(b)
    assert not (tmp_path / "checks").exists()
    ok = cli("grok")      # signed in now: asked again, and passed
    assert ask(ok) == "pong"


def test_a_cli_that_cannot_start_is_a_transport_error_and_no_verdict(cli, tmp_path):
    b = cli("copilot")
    b.exe = str(tmp_path / "nowhere")
    with pytest.raises(BrainError, match="cannot start"):
        ask(b)
    assert not (tmp_path / "checks").exists()


def test_a_tool_event_in_an_ordinary_call_is_refused_and_ends_the_brain(cli):
    b = cli("copilot", tools="none")
    assert b.check() == ""
    b2 = cli("copilot", tools="event_call", version="fake 1.0")      # the lock held at the check, and fails later
    with pytest.raises(BrainError, match="tool event"):
        ask(b2)
    with pytest.raises(BrainError, match="switched off"):
        ask(b2)


def test_a_cli_without_a_probe_is_not_checked(cli):
    b = cli("grok")
    b.profile = {**b.profile, "probe": ""}
    assert b.check() == "" and not fake_agent.runs(b.log)


def test_tool_events_are_counted_in_any_json_line_and_in_none_of_the_text():
    lines = "\n".join(json.dumps(e) for e in ({"type": "tool_call"}, {"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}, {"type": "x", "data": {"toolRequests": [1]}},
                                           {"type": "session.info", "data": {"message": "Disabled tools: bash"}}, {"type": "subagent.selected", "data": {"tools": []}}, {"type": "x", "data": {"toolRequests": []}}))
    assert B.tool_events(lines + "\nnot json {\"type\": \"tool_call\"") == 3 and B.tool_events("bash\nread_file") == 0


def test_a_text_too_long_for_one_word_of_argv_is_refused_with_a_sentence(cli):
    b = ClaudeBrain("c")
    with pytest.raises(BrainError, match="too long for one word"):
        b._argv("x" * 200_000)
    assert cli("grok")._argv("x" * 200_000, prompt="p")      # a profile with files has no such word


def test_the_claude_profile_makes_todays_command():
    b = ClaudeBrain("c", model="haiku", effort="none")
    argv = b._argv("SYS")
    assert argv[:4] == ["claude", "-p", "--system-prompt", "SYS"] and argv[argv.index("--tools") + 1] == "" and "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == "" and "--strict-mcp-config" in argv and "--disable-slash-commands" in argv
    assert argv[argv.index("--model") + 1] == "haiku" and argv[argv.index("--effort") + 1] == "low" and b._env is None


def test_an_own_entry_of_this_kind_is_a_typed_endpoint_and_says_what_it_runs():
    from tmk import brainlayer as BL
    entry = {"by": "user", "kind": "agent-cli", "profile": "grok"}
    assert BL.entry_table("g", entry)["profile"] == "grok" and {"kind", "profile", "exe"} <= BL.ENDPOINT
    assert "runs grok" in BL.said({"name": "g", **entry})
    with pytest.raises(ValueError, match="no such agent profile"):
        BL.entry_table("g", {**entry, "profile": "evil"})


def test_a_lock_that_failed_in_a_call_stays_failed_for_the_version(cli):
    b = cli("copilot", tools="event_call", version="v1")
    with pytest.raises(BrainError, match="tool event"):
        ask(b)
    with pytest.raises(BrainError, match="switched off"):
        ask(cli("copilot", tools="none", version="v1"))      # a new brain object, the same version: the file says off
    assert ask(cli("copilot", tools="none", version="v2")) == "pong"


def test_a_new_brain_checks_itself_in_a_thread_and_a_failure_to_run_is_the_first_calls_to_tell(cli):
    b = cli("grok", version="v1")
    b.prewarm()
    for _ in range(100):      # (a daemon thread: nothing here waits for it but this)
        if b._verdict is not None:
            break
        time.sleep(0.05)
    assert b._verdict is not None and b._verdict[1] == "" and len(fake_agent.runs(b.log)) == 2
    sick = cli("copilot", fail=True)
    sick.prewarm()
    time.sleep(0.5)
    with pytest.raises(BrainError, match="not signed in"):
        ask(sick)
