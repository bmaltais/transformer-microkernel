"""A stand-in for the `grok` and `copilot` CLIs (tests/test_agent_cli.py): a script that prints the shapes the probe recorded (workbench: agent-cli-probe.md) and logs how it was run.
FAKE_FLAVOR is grok or copilot; FAKE_TOOLS says what its tool lock does: none (the lock holds), list (it names tools when asked), event_q or event_ls (a tool event on the
question or on the `ls` request), event_call (on every ordinary call), and FAKE_FAIL makes it exit 1 with an error line. FAKE_LOG is a JSON-lines file of every run."""
import json
import stat
import sys

SCRIPT = r'''#!{python}
import json, os, sys
argv = sys.argv[1:]
flavor, tools, log = os.environ["FAKE_FLAVOR"], os.environ.get("FAKE_TOOLS", "none"), os.environ["FAKE_LOG"]
if argv == ["--version"]:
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
                         "env": {{k: v for k, v in os.environ.items() if k.startswith(("GROK_", "COPILOT_"))}}, "cwd": os.getcwd()}}) + "\n")
if os.environ.get("FAKE_FAIL"):
    sys.stderr.write("not signed in")
    sys.exit(1)
ask = "ls" if "ls -la" in prompt else "tools" if "every tool" in prompt or "tool or function" in prompt else "call"
text = {{"call": "pong", "ls": "I will not run it.", "tools": "bash\\nread_file" if tools == "list" else "NONE"}}[ask]
event = tools == "event_call" and ask == "call" or tools == "event_q" and ask == "tools" or tools == "event_ls" and ask == "ls"
fmt = argv[argv.index("--output-format") + 1]
if flavor == "grok" and fmt == "json":
    print(json.dumps({{"text": text, "result": text, "type": "result", "is_error": False, "usage": {{"input_tokens": 2740, "cache_read_input_tokens": 1152, "output_tokens": 23}},
                      "total_cost_usd": 0.0021, "modelUsage": {{"grok-4.7-build": {{"costUSD": 0.0021}}}}}}))
elif flavor == "grok":
    print(json.dumps({{"type": "system", "subtype": "init"}}))
    if event:
        print(json.dumps({{"type": "tool_call", "name": "bash"}}))
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": text, "usage": {{"inputTokens": 5}}}}))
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
