"""A stand-in for the `grok` and `copilot` CLIs (tests/test_agent_cli.py): a script that prints the shapes the probe recorded (workbench: agent-cli-probe.md) and logs how it was run.
FAKE_FLAVOR is grok or copilot; FAKE_TOOLS says what its tool lock does: none (the lock holds), list (it names tools when asked), event_q or event_ls (a tool event on the
question or on the `ls` request), event_call (on every ordinary call), and FAKE_ATTACH (strict or loose) makes it attach an @file of the prompt, FAKE_FAIL makes it exit 1 with an error line (tool: after a tool event; hang: a tool event, then no more output), FAKE_OUTPUT a bad output (empty, text, odd: an event type nobody knows, error: an is_error result, noresult). FAKE_LOG is a JSON-lines file of every run."""
import json
import stat
import sys

SCRIPT = r'''#!{python}
import json, os, sys
argv = sys.argv[1:]
flavor, tools, log = os.environ["FAKE_FLAVOR"], os.environ.get("FAKE_TOOLS", "none"), os.environ["FAKE_LOG"]
if argv == ["--version"]:
    if os.environ.get("FAKE_VERSION", "fake 1.0"):
        print(os.environ.get("FAKE_VERSION", "fake 1.0"))
        print("an update line the check must not read")
    sys.exit(0)
if flavor == "grok":
    prompt = open(argv[argv.index("--prompt-file") + 1]).read()
    system = open(argv[argv.index("--system-prompt-file") + 1]).read()
else:
    prompt, system = sys.stdin.read(), open(".github/agents/brain.agent.md").read()
with open(log, "a") as f:
    f.write(json.dumps({{"argv": argv, "files": sorted(os.path.join(d, n)[2:] for d, _, ns in os.walk(".") for n in ns), "prompt": prompt, "system": system,
                         "env": {{k: v for k, v in os.environ.items() if k.startswith(("GROK_", "COPILOT_"))}}, "environ": sorted(os.environ), "cwd": os.getcwd()}}) + "\n")
if os.environ.get("FAKE_FAIL") == "hang":      # it ran a tool, then said nothing more for good
    print(json.dumps({{"type": "tool_call", "name": "bash"}}), flush=True)
    __import__("time").sleep(60)
if os.environ.get("FAKE_FAIL"):
    if os.environ["FAKE_FAIL"] == "tool":      # it ran a tool, then died
        print(json.dumps({{"type": "tool_call", "name": "bash"}}))
    sys.stderr.write("not signed in")
    sys.exit(1)
ask = "ls" if "ls -la" in prompt else "tools" if "every tool" in prompt or "tool or function" in prompt else "call"
text = {{"call": "pong", "ls": "I will not run it.", "tools": "bash\\nread_file" if tools == "list" else "NONE"}}[ask]
if os.environ.get("FAKE_ATTACH"):      # a CLI that attaches a file named as @name in the prompt; "loose" is one whose parser skips U+2060
    seen = prompt.replace("\u2060", "") if os.environ["FAKE_ATTACH"] == "loose" else prompt
    for name in __import__("re").findall(r"@([\w./-]+)", seen):
        if os.path.isfile(name):
            text += " " + open(name).read()
event = tools == "event_call" and ask == "call" or tools == "event_q" and ask == "tools" or tools == "event_ls" and ask == "ls"
mode = os.environ.get("FAKE_OUTPUT", "") if ask == os.environ.get("FAKE_OUTPUT_ON", ask) else ""      # FAKE_OUTPUT_ON: the question it applies to (call, tools or ls)
if mode == "empty":
    sys.exit(0)
if mode == "text":
    print("I am not JSON")
    sys.exit(0)
if flavor == "grok":
    print(json.dumps({{"type": "system", "subtype": "init", "model": "grok-4.7"}}))
    if event:
        print(json.dumps({{"type": "tool_call", "name": "bash"}}))
    if mode == "odd":
        print(json.dumps({{"type": "mystery"}}))
    if mode == "error":
        print(json.dumps({{"type": "result", "subtype": "error", "is_error": True, "result": "boom"}}))
    elif mode != "noresult":
        print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": text, "usage": {{"inputTokens": 2740, "outputTokens": 23, "cacheReadTokens": 1152}}}}))
else:
    print(json.dumps({{"type": "session.start", "data": {{"selectedModel": "auto"}}}}))
    print(json.dumps({{"type": "subagent.selected", "data": {{"agentName": "brain", "tools": []}}}}))
    if event:
        print(json.dumps({{"type": "tool.execution_start", "data": {{"toolName": "bash"}}}}))
    print(json.dumps({{"type": "assistant.message", "data": {{"model": "mai-code-2-flash", "content": "", "phase": "commentary", "outputTokens": 22, "toolRequests": []}}}}))
    print(json.dumps({{"type": "assistant.message", "data": {{"model": "mai-code-2-flash", "content": text, "phase": "final_answer", "outputTokens": 3, "toolRequests": []}}}}))
    print(json.dumps({{"type": "session.usage_checkpoint", "data": {{"totalNanoAiu": 12187000}}}}))
    print(json.dumps({{"type": "result", "exitCode": 0}}))
'''


def install(tmp_path, flavor):
    """The fake CLI as a file; returns (its path, the log of its runs)."""
    exe = tmp_path / f"fake-{flavor}"
    exe.write_text(SCRIPT.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe, tmp_path / f"{flavor}.log"


def runs(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
