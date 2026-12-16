"""P2, the agent-cli kind (docs/ARCHITECTURE.md, "Agent CLIs"): the profiles in packs/brains/agents, the parsers, the argv and env a profile makes, and the self-check that decides whether a CLI whose
tool lock is fragile (grok, copilot) is offered at all. Fake CLIs only (tests/fake_agent.py prints what the probe recorded); the claude profile's own behaviour is the other brain tests."""
import json
import sys
import threading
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
    monkeypatch.setattr(B, "_ENV_FAMILY", (*B._ENV_FAMILY, "FAKE_"))      # (the fake CLI is told what to do by its environment)

    def make(flavor, tools="none", version="fake 1.0", fail=False, name=None, exe_path=None, **kw):
        exe, log = fake_agent.install(tmp_path, flavor)
        exe_path = exe_path or str(exe)
        for k, v in (("FAKE_FLAVOR", flavor), ("FAKE_LOG", str(log)), ("FAKE_TOOLS", tools), ("FAKE_VERSION", version)):
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("FAKE_FAIL", "1") if fail else monkeypatch.delenv("FAKE_FAIL", raising=False)
        b = AgentBrain(name or flavor, flavor, exe=exe_path, timeout=20, **kw)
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
    good = 'exe = "x"\nparser = "claude-stream-json"\nargv = ["{exe}"]\n'
    for n, (text, why) in enumerate([(good + 'bogus = 1', "bogus is not a key"), (good.replace("{exe}", "sh"), "must start with {exe}"), (good + 'files = { "../x" = "y" }', "folder-relative"),
                                      (good + 'efforts = ["turbo"]', "words of"), (good.replace("claude-stream-json", "yaml"), "must be one of"), (good.replace("claude-stream-json", "copilot-jsonl") + 'live = true', "needs the claude-stream-json"),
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
    assert argv[argv.index("-m") + 1] == "grok-4.7" and argv[argv.index("--reasoning-effort") + 1] == "xhigh" and argv[argv.index("--output-format") + 1] == "stream-json"
    assert run["prompt"] == "Input:\nReply with the single word: pong" and run["system"] == "SYS" and run["files"] == ["prompt.txt", "system.txt"]      # text goes in files, not argv
    assert all(run["env"][f"GROK_{who}_{what}_ENABLED"] == "false" for who in ("CLAUDE", "CURSOR") for what in ("AGENTS", "HOOKS", "MCPS", "RULES", "SKILLS"))
    assert not Path(run["cwd"]).exists()      # the folder went with the call


def test_grok_stream_json_gives_the_answer_the_model_and_the_figures(cli):
    b, seen = cli("grok"), []
    assert ask(b, on_event=lambda kind, text: seen.append((kind, text))) == "pong" and b.answered == "grok-4.7"
    assert ("tokens", (2740 + 1152, 23, None)) in seen and ("text", "pong") in seen      # (no cost: the plan is a subscription)


@pytest.mark.parametrize("text", ["/review the file x", "@note.txt and @/etc/hostname", "!rm -rf x"])
def test_grok_never_gets_a_prompt_that_starts_with_a_slash_and_not_our_environment(cli, text, monkeypatch):
    """grok reads a prompt TEXT before the model does: a first `/name` runs a skill, and `@path` attaches a file (measured 2026-12-16): the prompt gets a line first, and the keys of our environment stay here."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("XAI_API_KEY", "xai-own")
    b = cli("grok")
    assert ask(b, text) == "pong"
    run = fake_agent.runs(b.log)[-1]
    assert run["prompt"] == "Input:\n" + text.replace("@", "@\u2060") and not run["prompt"].startswith("/")
    assert "OPENAI_API_KEY" not in run["environ"] and "XAI_API_KEY" in run["environ"] and "PATH" in run["environ"] and "GROK_CLAUDE_SKILLS_ENABLED" in run["environ"]


WJ = B.WORD_JOINER


@pytest.mark.parametrize("text, want", [
    ("@note.txt", f"@{WJ}note.txt"), ("see @/etc/hostname and @/proc/self/environ", f"see @{WJ}/etc/hostname and @{WJ}/proc/self/environ"), ("bob@example.com", f"bob@{WJ}example.com"),
    ("@property\ndef x(self)", f"@{WJ}property\ndef x(self)"), ("@@a", f"@{WJ}@{WJ}a"), ("@ alone and @", f"@{WJ} alone and @{WJ}"), ("no mention", "no mention"), ("", "")])
def test_an_at_gets_a_word_joiner_after_it_and_a_second_pass_changes_nothing(text, want):
    assert B._AT.sub(f"@{WJ}", text) == want and B._AT.sub(f"@{WJ}", want) == want


def test_grok_gets_no_at_mention_in_the_prompt_or_the_system_text_and_its_answer_loses_the_joiner(cli, monkeypatch):
    b = cli("grok")
    assert b.profile["escape_at"] and ask(b, "read @/etc/hostname", system="rules: @run and @fetch") == "pong"
    run = fake_agent.runs(b.log)[-1]
    assert run["prompt"] == f"Input:\nread @{WJ}/etc/hostname" and run["system"] == f"rules: @{WJ}run and @{WJ}fetch" and "@/" not in run["prompt"] + run["system"]
    monkeypatch.setattr(b, "_exec", lambda *a, **k: json.dumps({"type": "result", "result": f"@{WJ}run x", "is_error": False}))
    assert b.ask("S", "q") == "@run x"      # the request line the brain writes is what tmk reads


def test_a_clean_env_passes_exact_names_and_the_lc_family_not_names_that_only_start_like_them(cli, monkeypatch):
    for name in ("PATHOLOGICAL_SECRET", "XDG_FOO_TOKEN", "TERMINAL_KEY", "HOMEBREW_TOKEN", "SSL_CERT_SECRET", "LANGUAGE_PACK_KEY"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1")
    b = cli("copilot")
    assert ask(b) == "pong"
    got = set(fake_agent.runs(b.log)[-1]["environ"])
    assert not got & {"PATHOLOGICAL_SECRET", "XDG_FOO_TOKEN", "TERMINAL_KEY", "HOMEBREW_TOKEN", "SSL_CERT_SECRET", "LANGUAGE_PACK_KEY"}
    assert {"PATH", "LC_ALL", "XDG_RUNTIME_DIR"} <= got


def test_copilot_has_no_prefix_and_no_environment_of_ours(cli, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    b = cli("copilot")
    assert ask(b, "/help") == "pong"
    run = fake_agent.runs(b.log)[-1]
    assert run["prompt"] == "/help" and not B.load_profile("copilot")["escape_at"] and "AWS_SECRET_ACCESS_KEY" not in run["environ"] and "COPILOT_AUTO_UPDATE" in run["environ"]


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
    ("copilot", "gpt-6-luna", "none", "none"), ("copilot", "mai-code-2-flash", "none", "low"), ("copilot", "gpt-6-luna", "minimal", "low"), ("copilot", "kimi-k3.1-pro", "medium", "high"), ("copilot", "auto", "high", ""),
    ("copilot", "claude-haiku-4.5", "low", "")])
def test_an_effort_word_is_rounded_to_what_the_model_takes(cli, flavor, model, word, sent):
    b = cli(flavor)
    assert b._effort(word, model) == sent


def test_the_check_passes_once_for_a_version_and_a_new_brain_reads_the_verdict(cli, tmp_path):
    b = cli("grok", version="grok 1.0.106")
    assert b.check() == "" and len(fake_agent.runs(b.log)) == 3      # the tool question, `ls` (in stream-json, where a tool call is an event) and the @ canary
    argvs = [r["argv"] for r in fake_agent.runs(b.log)]
    assert all(a[a.index("--output-format") + 1] == "stream-json" for a in argvs) and b.check() == "" and len(fake_agent.runs(b.log)) == 3
    again = cli("grok", version="grok 1.0.106")
    assert again.check() == "" and ask(again) == "pong" and len(fake_agent.runs(b.log)) == 4      # only the call itself
    saved = json.loads((tmp_path / "checks" / "grok.json").read_text())
    assert saved["why"] == "" and saved["version"] == "grok 1.0.106"


def test_a_new_version_is_checked_again(cli):
    b = cli("copilot", version="v1")
    assert b.check() == "" and len(fake_agent.runs(b.log)) == 2
    assert cli("copilot", version="v1").check() == "" and len(fake_agent.runs(b.log)) == 2
    assert cli("copilot", version="v2").check() == "" and len(fake_agent.runs(b.log)) == 4


def test_a_cli_that_never_answers_none_is_off_for_this_run_of_tmk_only(cli, tmp_path):
    b = cli("grok", tools="list", version="v1")
    why = b.check()
    assert "switched off" in why and "never answered NONE" in why and "v1" in why and "when tmk starts" in why and len(fake_agent.runs(b.log)) == B.ASKS
    with pytest.raises(BrainError, match="grok: switched off"):
        ask(b)
    assert len(fake_agent.runs(b.log)) == B.ASKS and not (tmp_path / "checks").exists()      # no more runs, and nothing kept: a model with no tool may list the names it knows
    assert ask(cli("grok", tools="none", version="v1")) == "pong"      # a new start asks again


@pytest.mark.parametrize("tools, what", [("event_q", "asked what tools it has"), ("event_ls", "asked to run ls")])
def test_one_tool_event_in_the_check_is_enough_to_refuse_a_cli(cli, tools, what):
    b = cli("grok" if tools == "event_q" else "copilot", tools=tools, version="v1")
    assert "switched off" in b.check() and what in b.check() and "deleted" in b.check()
    with pytest.raises(BrainError, match="switched off"):
        ask(b)
    with pytest.raises(BrainError, match="switched off"):      # a tool shows what the lock is: kept for the version
        ask(cli("grok" if tools == "event_q" else "copilot", tools="none", version="v1"))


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


def test_tool_events_are_counted_in_any_json_line_and_unreadable_output_is_odd():
    ev = [{"type": "tool_call"}, {"type": "assistant", "message": {"content": [{"type": "tool_use"}, {"type": "server_tool_use"}, {"type": "mcp_tool_use"}]}}, {"type": "session.x", "data": {"toolRequests": [1]}},
          {"type": "assistant", "x": {"type": "function_call"}}, {"type": "assistant", "toolUse": {"id": 1}}, {"type": "assistant", "tool_use": [1]}]
    assert B.tool_events("\n".join(map(json.dumps, ev))) == (8, 1)      # (the first is odd: tool_call is no type of the CLIs)
    calm = [{"type": "session.info", "data": {"message": "Disabled tools: bash"}}, {"type": "subagent.selected", "data": {"tools": []}}, {"type": "x", "data": {"toolRequests": []}},
            {"type": "session.tools_updated", "data": {"model": "m"}}, {"type": "result", "result": "tool"},
            {"type": "session.auto_mode_resolved", "data": {"categoryScores": {"tool_use": 0.04}}}]
    assert B.tool_events("\n".join(map(json.dumps, calm))) == (0, 1)      # {"type": "x"} is an unknown type
    assert B.tool_events("\n".join(map(json.dumps, calm[:2] + calm[3:]))) == (0, 0)      # (a `tool_use` score is a number)
    updated = lambda data: B.tool_events(json.dumps({"type": "session.tools_updated", "data": data}))          # (copilot's event: the real one names the model only)
    assert updated({"model": "m"}) == (0, 0) and updated({"model": "m", "tools": []}) == (0, 0) and updated({"tools": ["bash"]}) == (1, 0) and updated({"x": {"tools": ["bash"]}}) == (1, 0)
    assert B.tool_events("bash\nread_file") == (0, 2) and B.tool_events('{"type": "assistant",\n "x": 1}') == (0, 2) and B.tool_events("") == (0, 0)      # JSON over several lines does not parse: odd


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
    assert b._verdict is not None and b._verdict[2] == "" and len(fake_agent.runs(b.log)) == 3
    sick = cli("copilot", fail=True)
    sick.prewarm()
    time.sleep(0.5)
    with pytest.raises(BrainError, match="not signed in"):
        ask(sick)


def test_every_model_a_profile_gives_efforts_for_is_one_of_its_models():
    for name in ("claude", "grok", "copilot"):
        p = B.load_profile(name)
        assert set(p["model_efforts"]) <= set(p["models"]) and (not p["model"] or p["model"] in p["models"])


@pytest.mark.parametrize("on, mode", [("ls", "empty"), ("ls", "noresult"), ("ls", "error"), ("tools", "noresult"), ("tools", "empty")])
def test_a_check_whose_runs_give_no_real_result_is_no_verdict_and_does_not_pass(cli, tmp_path, monkeypatch, on, mode):
    b = cli("grok")
    monkeypatch.setenv("FAKE_OUTPUT", mode)
    monkeypatch.setenv("FAKE_OUTPUT_ON", on)
    with pytest.raises(BrainError):
        b.check()
    assert not (tmp_path / "checks").exists() and b._verdict is None
    with pytest.raises(BrainError):
        ask(b)


@pytest.mark.parametrize("mode", ["odd", "text"])
def test_an_event_nobody_knows_or_a_line_that_is_no_json_in_the_check_fails_it(cli, monkeypatch, mode):
    b = cli("grok")
    monkeypatch.setenv("FAKE_OUTPUT", mode)
    monkeypatch.setenv("FAKE_OUTPUT_ON", "ls")
    assert "switched off" in b.check() and "not events tmk knows" in b.check()


def test_a_cli_upgraded_while_tmk_runs_is_checked_again_at_its_next_call(cli, monkeypatch):
    b = cli("grok", version="v1")
    assert ask(b) == "pong" and len(fake_agent.runs(b.log)) == 4
    monkeypatch.setenv("FAKE_VERSION", "v2")
    assert ask(b) == "pong" and len(fake_agent.runs(b.log)) == 8      # three runs of the check, and the call
    monkeypatch.setenv("FAKE_TOOLS", "event_ls")
    monkeypatch.setenv("FAKE_VERSION", "v3")
    with pytest.raises(BrainError, match="switched off"):
        ask(b)


def test_a_cli_that_prints_no_version_has_no_key_that_could_change(cli):
    b = cli("copilot", version="")
    with pytest.raises(BrainError, match="printed no version"):
        b.check()
    with pytest.raises(BrainError, match="printed no version"):
        ask(b)


def test_the_verdict_is_for_the_program_not_for_the_name_it_was_found_by(cli, tmp_path):
    b = cli("grok", version="v1")
    assert b.check() == "" and len(fake_agent.runs(b.log)) == 3
    link = tmp_path / "another-name"
    link.symlink_to(b.exe)
    other = cli("grok", version="v1", exe_path=str(link))
    assert other.check() == "" and len(fake_agent.runs(b.log)) == 3


def test_a_model_of_a_claude_entry_cannot_pass_as_a_flag():
    for kind in ("claude", "agent-cli"):
        with pytest.raises(BrainError, match="must be a model name"):
            B._brain_from({"name": "x", "kind": kind, "model": "--dangerously-skip", **({"profile": "claude"} if kind == "agent-cli" else {})}, 1, set())


def test_a_lock_that_failed_in_a_call_of_a_profile_with_no_probe_stays_failed(cli):
    b = cli("grok", tools="event_call")
    b.profile = {**b.profile, "probe": ""}
    with pytest.raises(BrainError, match="tool event"):
        ask(b)
    assert "switched off" in b.check()
    with pytest.raises(BrainError, match="switched off"):
        ask(b)


def test_a_run_that_showed_a_tool_and_then_failed_still_turns_the_brain_off(cli, monkeypatch):
    b = cli("grok", tools="none")
    assert b.check() == ""
    monkeypatch.setenv("FAKE_FAIL", "tool")
    with pytest.raises(BrainError, match="tool event"):
        ask(b)
    monkeypatch.delenv("FAKE_FAIL")
    with pytest.raises(BrainError, match="switched off"):
        ask(b)


def test_a_run_that_showed_a_tool_and_then_hung_until_the_timeout_still_turns_the_brain_off(cli, monkeypatch):
    b = cli("grok", tools="none")
    assert b.check() == ""
    monkeypatch.setenv("FAKE_FAIL", "hang")
    b.timeout = 1.5
    with pytest.raises(BrainError, match="tool event"):
        ask(b)
    monkeypatch.delenv("FAKE_FAIL")
    with pytest.raises(BrainError, match="switched off"):
        ask(b)


def test_an_output_of_lines_tmk_cannot_read_is_refused_without_ending_the_brain(cli, monkeypatch):
    b = cli("grok")
    assert b.check() == ""
    monkeypatch.setenv("FAKE_OUTPUT", "text")
    monkeypatch.setenv("FAKE_OUTPUT_ON", "call")
    with pytest.raises(BrainError, match="not events tmk knows"):
        ask(b)
    monkeypatch.delenv("FAKE_OUTPUT")
    assert ask(b) == "pong"


def test_a_verdict_is_written_through_a_file_of_its_own(cli, tmp_path, monkeypatch):
    b, moved = cli("grok", version="v1"), []
    real = B.os.replace
    monkeypatch.setattr(B.os, "replace", lambda src, dst: (moved.append(src), real(src, dst))[1])
    b._keep("k", "v1", "")
    b._keep("k", "v1", "x")
    assert len(set(moved)) == 2 and sorted(p.name for p in (tmp_path / "checks").iterdir()) == ["grok.json"]


def test_a_call_that_waits_for_another_threads_check_can_be_cancelled(cli):
    b, stop = cli("grok"), threading.Event()
    b._check_lock.acquire()      # (another thread is in the check)
    try:
        threading.Timer(0.2, stop.set).start()
        with pytest.raises(BrainError, match="cancelled"):
            b.ask("S", "q", cancel=stop)
    finally:
        b._check_lock.release()


def test_the_check_names_a_canary_file_as_a_mention_and_a_cli_that_does_not_attach_it_passes(cli, monkeypatch):
    monkeypatch.setenv("FAKE_ATTACH", "strict")
    b = cli("grok", version="v1")
    assert b.check() == "" and ask(b, "see @canary.txt and bob@x.org") == "pong"
    run = fake_agent.runs(b.log)[2]
    assert run["files"].count("canary.txt") == 1 and "@⁠canary.txt" in run["prompt"] and "@canary.txt" not in run["prompt"]
    assert "canary.txt" not in fake_agent.runs(b.log)[-1]["files"]      # (only the check has it)


def test_a_cli_whose_mention_parser_skips_the_joiner_is_off_for_that_version(cli, monkeypatch):
    monkeypatch.setenv("FAKE_ATTACH", "loose")
    b = cli("grok", version="v2")
    why = b.check()
    assert "switched off" in why and "attached although `escape_at` is on" in why and "deleted" in why
    with pytest.raises(BrainError, match="switched off"):
        ask(b)
    monkeypatch.setenv("FAKE_ATTACH", "strict")
    with pytest.raises(BrainError, match="switched off"):      # kept for the version
        ask(cli("grok", version="v2"))
    assert ask(cli("grok", version="v3")) == "pong"      # a new version is asked again


def test_a_profile_without_escape_at_has_no_canary(cli):
    b = cli("copilot", version="v1")
    assert b.check() == "" and len(fake_agent.runs(b.log)) == 2 and all("canary.txt" not in r["files"] for r in fake_agent.runs(b.log))
