"""P5 and P6 of the brains layer: the seam that asks the tool `pick` which brain answers next, and the outcome log with its honest pass (docs/ARCHITECTURE.md, "The brains' outcome log").
Fakes only: the runtime says what `pick` printed (the real tool is built inside tmk by its own brain), so no engine runs here."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cockpit import (
    BUILD,
    PAYLOAD,
    FakeBrain,
    FakePool,
    FakeRuntime,
    outcomes,
    reply,
    run,
)

from tmk import cockpit as C
from tmk.brains import BrainError
from tmk.store import DirStore

LINE = re.compile(r"\d+ \w+ \w+ [\w.-]+ [\w.\[\]-]+ [\w.-]+ (ok|fail|down|corrected) \d+\.\d \d+ \d+ \d+")


class Brain(FakeBrain):
    """A brain that takes the model and effort of a call, and keeps them."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.over = []

    def ask(self, system, prompt, attachments=(), cancel=None, model=None, effort=None):
        self.over.append((model, effort))
        return super().ask(system, prompt, attachments, cancel)


class Runtime(FakeRuntime):
    """`pick` is a grown tool whose line prints what `says` holds (a string, an Exception to raise, or a dict that is the whole answer); `exits` gives a line its exit status."""

    def __init__(self, says=None):
        super().__init__()
        self.says, self.apart, self.exits = says, [], {}
        if says is not None:
            self.grown.add("pick")
            self.cmds.add("pick")

    def run(self, cmd, *a, **k):
        return {**super().run(cmd, *a, **k), "exit": self.exits.get(cmd, 0)}

    def run_apart(self, cmd, limit=None, stage="tc"):
        self.apart.append((cmd, limit))
        if isinstance(self.says, Exception):
            raise self.says
        return self.says if isinstance(self.says, dict) else {"ok": True, "text": self.says + "\n", "error": ""}


@pytest.fixture
def make(tmp_path):
    def build(says, *brains):
        rt = Runtime(says)
        return C.Cockpit(rt, FakePool(brains), DirStore(tmp_path / "docs")), rt
    return build


def two(**k):
    return Brain("a", [reply(say="from a")] * 4, **k), Brain("b", [reply(say="from b")] * 4)


def test_a_good_answer_is_used_with_its_model_and_effort(make):
    a, b = two()
    ck, rt = make("b opus high", a, b)
    assert ck.submit("tell me a joke")["ok"] and not a.calls and len(b.calls) == 1 and b.over == [("opus", "high")]
    cmd, limit = rt.apart[0]
    assert re.fullmatch(r"pick chat command text \d{10} \d+", cmd) and limit == C.PICK_TOKENS      # the role, the task type, what is needed, the time and a random number
    assert outcomes(ck) == [("b", "command", "ok")] and rt.logs["/var/brains/log"].split()[4:6] == ["opus", "high"]


def test_a_dash_is_the_brains_own_model_and_effort(make):
    a, b = two()
    ck, _ = make("a - -", a, b)
    assert ck.submit("tell me a joke")["ok"] and a.over == [(None, None)] and not b.calls


@pytest.mark.parametrize("says", ["nobody - -", "b", "b - - extra", "b --x -", "b opus extreme", "b ../x -", ""])
def test_a_wrong_answer_falls_back_to_the_first_allowed_brain(make, says):
    a, b = two()
    ck, _ = make(says, a, b)
    assert ck.submit("tell me a joke")["ok"] and len(a.calls) == 1 and not b.calls


@pytest.mark.parametrize("says", [{"ok": False, "text": "", "error": "pick: too many kernel tokens"}, RuntimeError("the engine is gone"), TimeoutError("slow")])
def test_a_timeout_or_a_failed_run_falls_back(make, says):
    a, b = two()
    ck, rt = make(says, a, b)
    assert ck.submit("tell me a joke")["ok"] and len(a.calls) == 1 and rt.apart


def test_no_pick_tool_means_the_first_allowed_brain_and_no_run(make):
    a, b = two()
    ck, rt = make(None, a, b)
    assert ck.submit("tell me a joke")["ok"] and len(a.calls) == 1 and rt.apart == []


def test_a_pick_that_web_text_shaped_or_that_writes_is_not_run(make):
    a, b = two()
    ck, rt = make("b - -", a, b)
    ck._web_tools = lambda: {"pick"}
    assert ck.submit("tell me a joke")["ok"] and rt.apart == [] and len(a.calls) == 1
    ck, rt = make("b - -", a, b)
    rt.writes.add("pick")
    assert ck.submit("tell me a joke please")["ok"] and rt.apart == [] and len(a.calls) == 2


def test_after_a_failed_attempt_pick_is_asked_again_with_the_brains_that_failed(make):
    a, b = Brain("a", [BrainError("transport: down")]), Brain("b", [reply(say="from b")])
    ck, rt = make("a - -", a, b)      # pick names the brain that just failed: the host does not take it
    assert ck.submit("tell me a joke")["ok"] and len(b.calls) == 1
    assert re.fullmatch(r"pick chat command text \d{10} \d+", rt.apart[0][0]) and rt.apart[1][0].endswith(" a")
    assert outcomes(ck) == [("a", "command", "down"), ("b", "command", "ok")]


def test_a_brain_the_policy_does_not_allow_is_not_chosen(make):
    a, b = two()
    ck, _ = make("a - -", a, b)
    ck.gate.brain_problem = lambda brain: "not allowed" if brain.name == "a" else ""
    assert ck.submit("tell me a joke")["ok"] and not a.calls and len(b.calls) == 1


# ---- the outcome log --------------------------------------------------------------------------------------------------------------------------------------------


def test_a_log_line_has_the_eleven_fields_and_no_text(make):
    a = Brain("a", [reply(run("echo hi"), say="the secret sauce is paprika")])
    ck, rt = make(None, a)
    assert ck.submit("please do a thing")["ok"]
    [line] = rt.logs["/var/brains/log"].splitlines()
    assert LINE.fullmatch(line) and "paprika" not in line and "echo" not in line
    day = next(v for k, v in rt.logs.items() if k.startswith("/var/brains/days/"))
    assert day == rt.logs["/var/brains/log"]


def test_the_log_keeps_the_last_300_lines(make):
    a = Brain("a", [reply(say="x")] * 305)
    ck, rt = make(None, a)
    for i in range(305):
        assert ck.submit(f"tell me joke {i}")["ok"]
    lines = rt.logs["/var/brains/log"].splitlines()
    assert len(lines) == 300 and lines[0].split()[0].isdigit()


def test_a_brain_that_could_not_be_reached_is_down_not_fail(make):
    ck, _ = make(None, Brain("a", [BrainError("transport: refused")]))
    assert not ck.submit("tell me a joke")["ok"] and outcomes(ck) == [("a", "command", "down")]
    ck, _ = make(None, Brain("a", [BrainError("a: no auth")]))
    assert not ck.submit("tell me a joke")["ok"] and outcomes(ck) == [("a", "command", "fail")]


# ---- the honest pass: what each task type asks ---------------------------------------------------------------------------------------------------------------------


def test_a_build_that_built_nothing_is_a_fail_and_one_that_built_is_ok(make):
    ck, rt = make(None, Brain("a", [reply(say="the command twice needs the skill tiny-c to be present")]))
    assert ck.submit("make a dice tool")["ok"] and outcomes(ck) == [("a", "build", "fail")]      # it only talked
    ck, rt = make(None, Brain("a", [reply(BUILD, say="built")]))
    assert ck.submit("make a roll tool")["ok"] and rt.builds == ["roll"] and outcomes(ck) == [("a", "build", "ok")]


def test_a_ui_that_was_not_drawn_is_a_fail_and_one_that_was_drawn_is_ok(make):
    ck, _ = make(None, Brain("a", [reply(say="a chart would show it")]))
    assert ck.submit("chart the sizes")["ok"] and outcomes(ck) == [("a", "ui", "fail")]
    ck, _ = make(None, Brain("a", [reply({"kind": "ui", "payload": PAYLOAD}, say="here")]))
    assert ck.submit("chart the sizes")["ok"] and outcomes(ck) == [("a", "ui", "ok")]


def test_a_command_is_ok_when_its_last_line_exited_0_and_a_question_has_no_check(make):
    ck, rt = make(None, Brain("a", [reply(run("echo one")), reply(run("grep x a.txt"))]))
    rt.exits["grep x a.txt"] = 1
    assert ck.submit("do one thing")["ok"] and ck.submit("do another thing")["ok"]
    assert outcomes(ck) == [("a", "command", "ok"), ("a", "command", "fail")]
    ck, _ = make(None, Brain("a", [reply(say="because")]))
    assert ck.submit("why is the sky blue")["ok"] and outcomes(ck) == [("a", "command", "ok")]      # no line ran: the protocol pass stands


def test_an_app_that_drew_is_ok_and_one_that_drew_wrong_is_a_fail(make, monkeypatch):
    drawn = []

    def app(self, name, **a):      # (the desk is a real thing in tests/test_desktop_cockpit.py: here only what `_drawing` tells the host matters)
        self._did["app"] = "bad" if drawn.pop(0) else "ok"
        return f"app {name} -> ok"
    monkeypatch.setattr(C.Cockpit, "_do_app", app)
    monkeypatch.setattr(C.Cockpit, "_authority", lambda self: True)
    act = {"kind": "app", "name": "tally", "def": {"title": "Tally", "view": [{"type": "text", "text": "hi"}]}}
    drawn[:] = [False, True]
    ck, _ = make(None, Brain("a", [reply(act), reply(act)]))
    assert ck.submit("make a tally app")["ok"] and ck.submit("make a counter app")["ok"]
    assert outcomes(ck) == [("a", "ui", "ok"), ("a", "ui", "fail")]


def test_undo_of_what_the_last_turn_made_corrects_that_call(make):
    ck, rt = make(None, Brain("a", [reply(BUILD, say="built"), reply(say="x")]))
    rt.undo = lambda n=None: {"ok": True, "text": "undone", "error": "", "edits": [("remove", "roll")], "layers": False}
    assert ck.submit("make a roll tool")["ok"] and outcomes(ck) == [("a", "build", "ok")]
    assert ck.submit(":undo")["ok"] and outcomes(ck) == [("a", "build", "ok"), ("a", "build", "corrected")]
    assert ck.submit(":undo")["ok"] and len(outcomes(ck)) == 2      # once
    ck, rt = make(None, Brain("a", [reply(say="x")]))
    rt.undo = lambda n=None: {"ok": True, "text": "undone", "error": "", "edits": [], "layers": False}
    assert ck.submit("tell me a joke")["ok"] and ck.submit(":undo")["ok"] and outcomes(ck) == [("a", "command", "ok")]      # it made nothing: not its undo


def test_a_log_that_cannot_be_written_is_said_once_and_the_turn_goes_on(make):
    ck, rt = make(None, Brain("a", [reply(say="x")] * 2))
    rt.put_files = lambda files, parents=False: (_ for _ in ()).throw(ValueError("no room left"))
    assert ck.submit("tell me a joke")["ok"] and ck.submit("tell me another joke")["ok"]
    assert len([t for t in (e["text"] for e in ck.events() if e["type"] == "status") if "outcome log" in t]) == 1
