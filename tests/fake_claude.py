"""A stand-in for `claude -p --input-format stream-json` that serves SEVERAL user lines per process, as the real CLI 2.1 does (one `result`
event per line, nothing in between, exit 0 at the end of stdin). Every process start (argv, pid, cwd) and every line it gets is appended to
a log, so a test can say which process answered which question. What it answers: the k-th line served in all (counted over the log) gets
answers[k] when the test wrote one with `script()`, else a reply that says "answer N of PID" (N: lines this process has served: its memory).

With `--include-partial-messages` (the argv has it, as the real CLI's does) it streams as the real one does: a thinking and three text `content_block_delta`
lines, the whole `assistant` message, `message_stop`, a `rate_limit_event`, then the `result` with its usage and cost (FAKE_NO_STREAM in the environment
makes it silent as an older CLI is).

MIDSTREAM sends the thinking and the first piece of the text, then hangs as SLEEP does (a cancel or a timeout in the middle of an answer).
A line whose last line holds SLEEP starts a child (`sleep 60`, its pid in <log>.child) and hangs; CRASH exits 3 with "boom" on stderr; BAD answers with an error."""
import json
import os
import stat
import sys

from tmk.brains import ClaudeBrain

SCRIPT = r'''#!{python}
import json, os, subprocess, sys, time
log = os.environ["FAKE_LOG"]
answers_file = os.environ["FAKE_ANSWERS"]


def note(**kw):
    with open(log, "a") as f:
        f.write(json.dumps(dict(kw, pid=os.getpid())) + "\n")


note(event="start", argv=sys.argv[1:], cwd=os.getcwd())
n = 0
for line in sys.stdin:
    content = json.loads(line)["message"]["content"]
    text = "".join(c.get("text", "") for c in content)
    served = sum(json.loads(l)["event"] == "line" for l in open(log))
    n += 1
    tail = text.splitlines()[-1] if text else ""      # the new question: what a record in front of it quotes does not count
    if "SLEEP" in tail:      # before the line is logged: a test that saw the line may end this process at once, and then asks for the child
        with open(log + ".child", "w") as f:
            f.write(str(subprocess.Popen(["sleep", "60"]).pid))
    note(event="line", text=text, pictures=sum(c["type"] == "image" for c in content), n=n)
    if "MIDSTREAM" in tail:
        for kind, key, text in (("thinking_delta", "thinking", "thinking it over"), ("text_delta", "text", "half an ans")):
            print(json.dumps({{"type": "stream_event", "event": {{"type": "content_block_delta", "index": 0, "delta": {{"type": kind, key: text}}}}}}), flush=True)
        time.sleep(60)
    if "SLEEP" in tail:
        time.sleep(60)
    if "CRASH" in tail:
        sys.stderr.write("boom")
        sys.exit(3)
    answers = json.load(open(answers_file)) if os.path.exists(answers_file) else []
    bad = "BAD" in tail
    out = answers[served] if served < len(answers) else json.dumps({{"say": f"answer {{n}} of {{os.getpid()}}", "actions": []}})
    print(json.dumps({{"type": "system", "subtype": "init"}}), flush=True)
    if "--include-partial-messages" in sys.argv and not bad:
        def delta(kind, key, text):
            return {{"type": "stream_event", "event": {{"type": "content_block_delta", "index": 0, "delta": {{"type": kind, key: text}}}}}}
        if not os.environ.get("FAKE_NO_STREAM"):
            print(json.dumps(delta("thinking_delta", "thinking", "thinking it over")), flush=True)
            third = max(len(out) // 3, 1)
            for i in range(0, len(out), third):
                print(json.dumps(delta("text_delta", "text", out[i:i + third])), flush=True)
        print(json.dumps({{"type": "assistant", "message": {{"role": "assistant", "content": [{{"type": "text", "text": out}}]}}}}), flush=True)
        print(json.dumps({{"type": "stream_event", "event": {{"type": "message_stop"}}}}), flush=True)
        print(json.dumps({{"type": "rate_limit_event", "rate_limit_info": {{"status": "allowed"}}}}), flush=True)
    print(json.dumps({{"type": "result", "subtype": "error" if bad else "success", "is_error": bad, "result": "went wrong" if bad else out,
                       "usage": {{"input_tokens": 12, "output_tokens": 34}}, "total_cost_usd": 0.0123, "duration_ms": 5}}), flush=True)
'''


class Fake:
    """The fake CLI of one test: `exe`, its log, and what the log says."""

    def __init__(self, tmp_path):
        self.log, self.answers, self.exe = tmp_path / "log.jsonl", tmp_path / "answers.json", tmp_path / "claude"
        self.exe.write_text(SCRIPT.format(python=sys.executable))
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)

    def script(self, *answers):
        self.answers.write_text(json.dumps(list(answers)))

    def events(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def starts(self):
        return [e for e in self.events() if e["event"] == "start"]

    def lines(self):
        return [e for e in self.events() if e["event"] == "line"]

    def child(self):
        return int(open(f"{self.log}.child").read())

    def brain(self, name="claude", **kw):
        return ClaudeBrain(name, exe=str(self.exe), **{"timeout": 20, **kw})


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
