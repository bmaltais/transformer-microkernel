"""Milestone 5 in the cockpit (Issue #12): the trace, sleep, :evolve / :devolve / :evolution and :compile, with fakes for the runtime, the brains and
the evolution (no engine). The last tests use the real Runtime and skip without build-out/."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import prompt_text as PT
from test_cockpit import PAYLOAD, FakeBrain, FakeRouter, FakeRuntime, reply, run

from tmk import cockpit as C
from tmk import evo as E
from tmk import layers as L
from tmk import manifest as MF
from tmk import memory as M
from tmk import policy as P
from tmk import reflex as R
from tmk import sleep as S
from tmk import trace as T
from tmk import userfs as U
from tmk.brains import Attachment, BrainError
from tmk.metrics import Metrics
from tmk.security import Trust
from tmk.store import DirStore

H = bytes(range(32))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINE = "list the stuff lying around here"        # no command, no pronoun, no statement: a line only a brain understands, and sleep takes for no fact
FACT_LINE = "show me the files, my editor is vim"
FACT = "my editor is vim"


class Runtime(FakeRuntime):
    """The fake runtime with what Milestone 5 asks of the real one."""

    def __init__(self):
        super().__init__()
        self.dirs = {"/": ["home/", "a.txt"], "/home": ["x"], "/other": []}
        self.entries, self.apart, self.apart_calls = [], {"ok": True, "text": "int main() { return 0; }\n", "error": ""}, []

    def run(self, cmd, tag=None, watch=None, before_retry=None):
        res = super().run(cmd, tag, watch)
        if cmd.startswith("cd "):
            self.where = cmd[3:].strip()
        return res

    def names(self, folder):
        return self.dirs.get(folder)

    def paths(self, prefix):
        head = prefix[:prefix.rfind("/") + 1]
        return [head + n for n in self.dirs.get(head.rstrip("/") or "/", []) if n.startswith(prefix[len(head):])]

    def build(self, name, source, usage="", by="user", tag=None):
        if self.build_result["ok"]:
            self.entries.append({"kind": "tas", "name": name, "source": source, **(tag or {})})
        return super().build(name, source, usage, by, tag)

    def tool_entries(self):
        return [dict(e) for e in self.entries]

    def run_apart(self, line):
        self.apart_calls.append(line)
        return self.apart


class Router(FakeRouter):
    def correct_last(self):
        self.corrections += 1
        return True


class Evolution:
    """What Cockpit asks of tmk.evo.Evolution: run(request, cancel, status), devolve(name), rows()."""

    def __init__(self):
        self.requests, self.undone, self.block, self.started = [], [], False, threading.Event()
        self.result = E.Result(True, [{"brain": "scripted", "verdict": "won", "why": "", "tokens": 90, "seconds": 0.5, "digest": "ab12"}], "ok", "Evolution of dice: won")
        self.table = [{"run": 1, "time": 0, "tool": "dice", "brain": "scripted", "verdict": "won", "tokens": 90, "digest": "ab12", "live": True}]

    def run(self, request, cancel, status=None):
        self.requests.append(request)
        status("every brain is writing")
        if self.block:
            self.started.set()
            cancel.wait(5)
            return E.Result(False, [], "cancelled", "Evolution cancelled: nothing was changed.")
        return self.result

    def devolve(self, name=None):
        self.undone.append(name)
        return f"{name or 'dice'} is back as it was"

    def rows(self):
        return self.table


@pytest.fixture
def mk(tmp_path):
    made = []

    def build(*brains, runtime=None, root=None, evolution=None, layers=True, router=None):
        for b in brains:
            b.remote = False       # these tests are about the idle pass, not about its budget (tests/test_self_spend.py): a local brain is not limited
        rt, root = runtime or Runtime(), root or tmp_path
        st = U.StateDir(str(root / "state"))
        rx, mem, tr = (R.Reflexes(st, H), M.Memory(st, H), T.Trace(st, H)) if layers else (None, None, None)
        ck = C.Cockpit(rt, router or Router(brains), DirStore(root / "docs"), None, rx, mem, tr,
                       (lambda: (R.Reflexes(st, H), M.Memory(st, H))) if layers else None, evolution)
        made.append(ck)
        return ck, rt
    yield build
    for ck in made:
        ck.close()


def state(tmp_path):
    return U.StateDir(str(tmp_path / "state"))


def texts(ck, type_="output"):
    return [e["text"] for e in ck.events() if e["type"] == type_]


def errors(ck):
    return texts(ck, "error")


def fresh(tmp_path):
    """The layers read again from the files."""
    st = state(tmp_path)
    return R.Reflexes(st, H), M.Memory(st, H), T.Trace(st, H)


def teach(ck, n, line=LINE, cmds=("ls",)):
    ck.router.brains[0].replies += [reply(*[run(c) for c in cmds])] * n
    for _ in range(n):
        assert ck.submit(line)["ok"]


# ---- the trace: what is recorded -----------------------------------------------------------------------------------------------------
def test_a_typed_line_leaves_one_record_with_the_folder_from_before_the_line(mk):
    ck, _rt = mk(FakeBrain("b", [reply(run("ls"))]))
    ck.submit("cd /home")
    ck.submit("ls")
    ck.submit(LINE)
    r = ck.trace.records()
    assert [(x["line"], x["cwd"], x["cmds"], x["brain"], x["ok"], x["trust"], x["corrected"]) for x in r] == [
        ("cd /home", "/", ["cd /home"], "", True, T.KEYBOARD, False),
        ("ls", "/home", ["ls"], "", True, T.KEYBOARD, False),
        (LINE, "/home", ["ls"], "b", True, T.KEYBOARD, False)]


def test_a_record_keeps_the_tokens_each_command_cost_and_no_output(mk):
    ck, _ = mk(FakeBrain("b", [reply(run("ls"), run("echo secret-looking-output"))]))
    ck.submit("echo one")
    ck.submit(LINE)
    r = ck.trace.records()
    assert [(x["cmds"], x["tokens"]) for x in r] == [(["echo one"], [7]), (["ls", "echo secret-looking-output"], [7, 7])]
    assert "ran echo one" not in json.dumps(r)                 # the fake's output is nowhere in the record


def test_a_reflex_a_memory_answer_and_a_dialect_line_are_recorded_with_no_brain(mk):
    ck, _rt = mk(FakeBrain("b", []))
    teach(ck, 3)
    ck.memory.tell("my editor is vim")
    ck.submit(LINE)                                      # served by the reflex
    ck.submit("what is my editor")                       # answered by memory
    ck.submit("Get-ChildItem")                           # PowerShell for ls
    got = [(x["line"], x["cmds"], x["brain"]) for x in ck.trace.records()][-3:]
    assert got == [(LINE, ["ls"], ""), ("what is my editor", [], ""), ("Get-ChildItem", ["ls"], "")]


def test_a_line_that_failed_is_recorded_not_ok(mk):
    ck, _rt = mk(FakeBrain("b", []))
    ck.submit("nosuchcommand")
    assert [(x["line"], x["ok"]) for x in ck.trace.records()] == [("nosuchcommand", False)]


def test_a_forced_brain_line_is_recorded_without_its_question_mark(mk):
    ck, _rt = mk(FakeBrain("b", [reply(run("ls"))]))
    ck.submit("?" + LINE)
    assert [x["line"] for x in ck.trace.records()] == [LINE]


def test_what_is_never_recorded(mk):
    ck, rt = mk(FakeBrain("b", [reply(run("ls"))] * 3))
    ck.submit(":help")                                                   # a meta line
    ck.submit(":remember my cat is called Tom")
    ck.submit("remember that my token is abc123 and ghp_abcdefghijklmnopqrstuvwxyz0123456789")   # refused as a secret
    ck.submit("remember my password is hunter2")
    ck.submit("fetch it", [])                                            # no attachment: this one is recorded (below)
    ck.submit("what is in this", [Attachment("n.txt", "text/plain", b"hello")])      # an attachment
    assert [x["line"] for x in ck.trace.records()] == ["fetch it"]
    rt.outputs["dice"] = ""
    ck.ui_event(*ui(ck, "Roll"))                                         # a UI callback
    ck.ui_event(*ui(ck, "Explain"))                                      # an ask callback reaches a brain, still no record
    assert [x["line"] for x in ck.trace.records()] == ["fetch it"]


def ui(ck, label):
    ck._emit_ui(PAYLOAD)
    ev = next(e for e in reversed(ck.events()) if e["type"] == "ui")
    block = {"Roll": 0, "Explain": 1}[label]
    return ev["ui"], block, "click"


def test_a_mini_app_and_a_cancelled_turn_leave_no_record(mk):
    ck, rt = mk(FakeBrain("b", [reply(run("ls"))] * 3))
    html = {"title": "App", "blocks": [{"type": "html", "html": "<p>x</p>", "callbacks": {"go": {"ask": "do {text}"}}}]}
    ck._emit_ui(html)
    uid = next(e["ui"] for e in ck.events() if e["type"] == "ui")
    ck.ui_event(uid, 0, "go", {"text": "hello"})
    rt.block = True
    t = threading.Thread(target=ck.submit, args=("sleepy",))
    t.start()
    assert rt.started.wait(5)
    assert ck.cancel()
    t.join(5)
    assert ck.trace.records() == []


def test_an_answer_to_a_brain_question_is_not_a_record(mk):
    ck, _rt = mk(FakeBrain("b", [reply(run("ls"), say="which folder?"), reply(run("ls"))]))
    ck.submit("list some folder")
    ck.submit("the second one")
    assert [x["line"] for x in ck.trace.records()] == ["list some folder"]


def test_a_correction_marks_the_last_brain_record(mk):
    ck, _rt = mk(FakeBrain("b", [reply(run("ls")), reply(run("ls"))]))
    ck.submit(LINE)
    ck.submit("no, that is wrong")
    assert ck.router.corrections == 1 and [x["corrected"] for x in ck.trace.records()] == [True, False]


def test_without_a_trace_nothing_is_recorded_and_sleep_says_so(mk):
    ck, _rt = mk(FakeBrain("b", []), layers=False)
    assert ck.submit("ls")["ok"] and not ck.submit(":sleep")["ok"] and "sleep needs" in errors(ck)[-1]
    with pytest.raises(ValueError):
        ck.start_sleep(1)


# ---- when the trace is written -------------------------------------------------------------------------------------------------------
def test_the_trace_is_written_a_few_seconds_after_a_turn_and_at_close(mk, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "TRACE_SAVE_SECONDS", 0.2)
    ck, _rt = mk(FakeBrain("b", []))
    path = os.path.join(state(tmp_path).path, T.NAME)
    ck.submit("ls")
    assert not os.path.exists(path)                       # not on the turn's own time
    deadline = time.monotonic() + 5
    while not os.path.exists(path) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [r["line"] for r in fresh(tmp_path)[2].records()] == ["ls"]
    monkeypatch.setattr(C, "TRACE_SAVE_SECONDS", 60)
    ck.submit("pwd")
    ck.close()                                            # what the timer has not written yet
    assert [r["line"] for r in fresh(tmp_path)[2].records()] == ["ls", "pwd"]


# ---- :forget reaches the trace -------------------------------------------------------------------------------------------------------
def test_forget_erases_the_trace_file_before_memory_and_a_failed_write_forgets_nothing(mk, tmp_path, monkeypatch):
    ck, _rt = mk(FakeBrain("b", [reply(say="ok")]))
    ck.submit(f":remember {FACT}")
    ck.submit(FACT_LINE)
    ck.submit("ls")
    assert len(ck.trace.records()) == 2
    real = ck.trace._file.save

    def full(doc):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ck.trace._file, "save", full)
    assert not ck.submit(":forget my editor")["ok"] and "not forgotten" in errors(ck)[-1] and "try again" in errors(ck)[-1]
    assert ck.memory.answer("my editor") == FACT                       # memory is changed last
    monkeypatch.setattr(ck.trace._file, "save", real)
    assert ck.submit(":forget my editor")["ok"] and ck.memory.answer("my editor") is None
    _rx, mem, tr = fresh(tmp_path)
    assert [r["line"] for r in tr.records()] == ["ls"] and mem.answer("my editor") is None
    assert FACT not in Path(os.path.join(state(tmp_path).path, T.NAME)).read_text(errors="replace")


def test_forget_removes_a_fact_only_the_trace_holds_and_says_how_many_lines(mk, tmp_path):
    ck, _rt = mk(FakeBrain("b", [reply(say="ok")] * 3))
    ck.submit("for the form, my salary is ninety thousand")
    ck.submit("show the salary review")                                # shares a word only: it stays, in the trace and in the history
    ck.trace.save()
    assert ck.memory.count() == 0
    assert ck.submit(":forget my salary is ninety thousand")["ok"] and "1 typed line" in texts(ck)[-1] and "nothing to forget" not in texts(ck)[-1]
    assert [r["line"] for r in ck.trace.records()] == ["show the salary review"] and "ninety" not in Path(os.path.join(state(tmp_path).path, T.NAME)).read_text(errors="replace")
    assert ck.history == ["show the salary review"] and not any("ninety" in str(e) for e in ck.events())
    brain = ck.router.brains[0]
    n = len(brain.calls)
    assert ck.submit(":sleep")["ok"] and "nothing learned" in texts(ck)[-1] and ck.memory.count() == 0 and len(brain.calls) == n   # no line left to ask about


def test_forget_says_that_the_facts_stay_when_it_only_removed_typed_lines(mk):
    ck, _rt = mk(FakeBrain("b", []))
    ck.submit(":remember my editor is vim")
    ck.submit(":remember the editor font is mono")
    ck.trace.add("cat editor", "/home", ["cat editor"], None, True, T.KEYBOARD)
    assert ck.submit(":forget editor")["ok"]
    said = texts(ck)[-1]
    assert "1 typed line" in said and "no fact was erased" in said and "my editor is vim" in said and ":forget ID" in said and ck.memory.count() == 2


def test_forget_with_nothing_anywhere_still_says_so(mk):
    ck, _rt = mk(FakeBrain("b", []))
    ck.submit("ls")
    assert ck.submit(":forget my salary is ninety thousand")["ok"] and "nothing to forget" in texts(ck)[-1]
    assert [r["line"] for r in ck.trace.records()] == ["ls"]


def test_a_forget_that_cannot_write_the_trace_says_not_forgotten_and_keeps_the_record(mk, monkeypatch):
    ck, _rt = mk(FakeBrain("b", [reply(say="ok")]))
    ck.submit("for the form, my salary is ninety thousand")

    def full(doc):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ck.trace._file, "save", full)
    assert not ck.submit(":forget my salary is ninety thousand")["ok"] and "not forgotten" in errors(ck)[-1] and "try again" in errors(ck)[-1]
    assert len(ck.trace.records()) == 1 and "for the form, my salary is ninety thousand" in ck.history


def test_a_cut_emoji_from_a_web_page_is_text_the_files_can_hold(mk, tmp_path):
    ck, _rt = mk(FakeBrain("b", [reply(say="ok")]))
    assert ck.submit("my editor is vim \ud83d")["ok"] and ck.submit(":remember my cat is Tom \ude00")["ok"]
    ck.trace.save()
    ck.memory.save()
    assert all("\ud83d" not in h and "\ude00" not in h for h in ck.history) and ck.memory.count() == 1 and len(ck.trace.records()) == 1
    assert fresh(tmp_path)[2].records()[0]["line"].startswith("my editor is vim")
    assert ck.submit(f":forget {ck.memory.all()[0].text}")["ok"] and ck.memory.count() == 0


def test_forgetting_a_learned_line_drops_its_records_too(mk, tmp_path):
    ck, _rt = mk(FakeBrain("b", []))
    teach(ck, 3)
    ck.submit("ls")
    assert ck.submit(f":forget {LINE}")["ok"]
    assert ck.reflexes.list() == [] and [r["line"] for r in fresh(tmp_path)[2].records()] == ["ls"]


# ---- sleep ----------------------------------------------------------------------------------------------------------------------------
def test_the_criterion_two_answers_then_sleep_then_no_brain_even_after_reopening(mk, tmp_path):
    brain = FakeBrain("b", [])
    ck, _rt = mk(brain)
    teach(ck, 2)
    assert ck.reflexes.live() == 0 and len(brain.calls) == 2
    brain.replies.append(reply(run("ls")))                           # the third answer, asked for while the user is away
    assert ck.submit(":sleep")["ok"]
    assert "1 reflex live" in texts(ck)[-1] and len(brain.calls) == 3 and ck.telemetry()["brain_calls"] == 3
    assert ck.submit(LINE)["ok"] and len(brain.calls) == 3          # served by the reflex
    assert ck.close() is None
    ck2, _rt2 = mk(FakeBrain("b", []), root=tmp_path)                # the same state dir, opened again
    assert ck2.submit(LINE)["ok"] and ck2.router.brains[0].calls == [] and "ran ls" in texts(ck2)[-1]


def test_sleep_asks_the_brain_the_router_puts_first_and_says_what_it_learned_in_a_table_free_line(mk):
    first, second = FakeBrain("first", [reply(run("ls"))]), FakeBrain("second", [])
    ck, _rt = mk(first, second)
    first.replies = [reply(run("ls"))] * 2
    for _ in range(2):
        ck.submit(LINE)
    first.replies.append(reply(run("ls")))
    ck.submit(":sleep")
    assert len(first.calls) == 3 and second.calls == []


def test_a_sleep_pass_shows_in_the_trace_with_the_turn_of_a_typed_sleep_and_none_when_idle(mk):
    brain = FakeBrain("b", [reply(run("ls"))] * 3)
    ck, _ = mk(brain)
    for _ in range(2):
        ck.submit(LINE)
    ck.submit(":sleep")
    typed = ck._turn
    brain.replies.append(reply(say=""))
    ck._sleep_ask("p", threading.Event(), "b")                       # the idle loop asks outside a turn
    assert [(c.label, c.turn) for c in ck.brainlog.snapshot()] == [("turn", 1), ("turn", 2), ("sleep", typed), ("sleep", 0)]
    ck.close()


def test_a_sleep_with_nothing_to_do_says_so(mk):
    ck, _rt = mk(FakeBrain("b", []))
    assert ck.submit(":sleep")["ok"] and texts(ck)[-1].startswith("sleep: nothing learned")


def test_a_transport_failure_of_the_sleep_brain_is_scored_an_answer_is_not(mk):
    brain = FakeBrain("b", [BrainError("transport: connection refused"), reply(say="")])
    ck, _rt = mk(brain)
    ev = threading.Event()
    with pytest.raises(BrainError):
        ck._sleep_ask("p", ev, "b")
    assert ck.router.records == [("b", "command", False, "transport: connection refused")]
    assert ck._sleep_ask("p", ev, "b").value.say == "" and len(ck.router.records) == 1 and ck.telemetry()["brain_calls"] == 2
    with pytest.raises(BrainError, match="no brain"):
        mk(layers=True)[0]._sleep_ask("p", ev, "b")
    with pytest.raises(BrainError, match="no longer configured"):
        ck._sleep_ask("p", ev, "gone")
    assert len(brain.calls) == 2


def test_the_listing_of_a_folder_does_not_run_the_kernel(mk):
    ck, rt = mk(FakeBrain("b", []))
    assert ck._folder("/home") == ["x"] and ck._folder("/") == ["home/", "a.txt"] and ck._folder("/gone") is None and ck._folder("/home/gone") is None
    assert rt.calls == []


def test_a_fact_a_brain_quotes_from_a_typed_line_is_remembered_by_sleep(mk, tmp_path):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _rt = mk(brain)
    ck.submit(FACT_LINE)
    brain.replies.append(json.dumps({"say": "", "actions": [{"kind": "remember", "text": FACT}]}))
    assert ck.submit(":sleep")["ok"] and "1 fact remembered" in texts(ck)[-1]
    assert fresh(tmp_path)[1].answer("my editor") == FACT and ck.telemetry()["memories"] == 1


def test_sleep_keeps_memory_as_it_reports_on_a_full_disk(mk, tmp_path, monkeypatch):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _rt = mk(brain)
    ck.submit(FACT_LINE)
    brain.replies.append(json.dumps({"say": "", "actions": [{"kind": "remember", "text": FACT}]}))

    real = MF.atomic_write

    def full(path, data, *a):
        if os.path.basename(path).startswith("memory.tmk"):
            raise OSError(28, "No space left on device")
        return real(path, data, *a)
    monkeypatch.setattr(MF, "atomic_write", full)
    assert ck.submit(":sleep")["ok"] and "memory not saved" in texts(ck)[-1] and "0 fact" not in texts(ck)[-1]
    assert ck.memory.count() == 0 and len(ck.trace.records()) == 1


def test_sleep_asks_the_brain_that_answered_the_line_not_the_one_ranked_first(mk):
    first, second = FakeBrain("first", [BrainError("transport: down")]), FakeBrain("second", [reply(say="ok")])
    ck, _rt = mk(first, second)
    assert ck.submit(FACT_LINE)["ok"] and ck.trace.records()[0]["brain"] == "second"       # the first one failed: the second answered
    n = len(first.calls)
    second.replies.append(json.dumps({"say": "", "actions": [{"kind": "remember", "text": FACT}]}))
    assert ck.submit(":sleep")["ok"] and "1 fact remembered" in texts(ck)[-1]
    assert len(first.calls) == n and len(second.calls) == 2


def test_a_brain_that_is_not_configured_any_more_is_not_asked_by_sleep(mk):
    first, second = FakeBrain("first", [BrainError("transport: down")]), FakeBrain("second", [reply(say="ok")])
    ck, _rt = mk(first, second)
    assert ck.submit(FACT_LINE)["ok"]
    ck.router.brains.remove(second)
    n = len(first.calls)
    assert ck.submit(":sleep")["ok"] and "nothing learned" in texts(ck)[-1] and len(first.calls) == n and len(second.calls) == 1
    assert [r["line"] for r in ck.trace.records()] == [FACT_LINE]


# ---- the idle loop and the user ------------------------------------------------------------------------------------------------------
def idle(ck, seconds=0):
    """An IdleLoop of the cockpit that is not started: the test calls step() itself."""
    ck._idle = S.IdleLoop(ck._sleeper, seconds, notify=ck._status)
    return ck._idle


def test_a_line_typed_during_an_idle_pass_is_served_at_once_and_the_pass_writes_nothing(mk, tmp_path):
    brain = FakeBrain("b", [])
    ck, _rt = mk(brain)
    teach(ck, 2)
    ck.reflexes.save()
    before = Path(os.path.join(state(tmp_path).path, R.NAME)).read_bytes()
    brain.replies.append("BLOCK")                          # the pass waits for the answer until the user is back
    loop = idle(ck)
    t = threading.Thread(target=loop.step)
    t.start()
    assert brain.asked.wait(5)
    t0 = time.monotonic()
    done = ck.submit("ls")
    assert done["ok"] and time.monotonic() - t0 < 2 and "ran ls" in texts(ck)[-1]
    t.join(5)
    assert not t.is_alive()
    assert any("stopped, you were back" in e["text"] for e in ck.events() if e["type"] == "status")
    assert Path(os.path.join(state(tmp_path).path, R.NAME)).read_bytes() == before and ck.reflexes.live() == 0


def test_an_idle_pass_calls_no_brain_while_a_turn_runs_and_stops_asking_when_one_starts(mk):
    brain = FakeBrain("b", [])
    ck, rt = mk(brain)
    teach(ck, 2)
    teach(ck, 2, line="list some other stuff nearby")
    n = len(brain.calls)
    loop = idle(ck)
    rt.block = True
    turn = threading.Thread(target=ck.submit, args=("ls",))
    turn.start()
    assert rt.started.wait(5)
    assert loop.step() is False and len(brain.calls) == n         # a turn is on: the pass does not even start
    ck.cancel()
    turn.join(5)
    rt.block = None
    brain.replies[:] = ["BLOCK", reply(run("ls"))]                # two reflexes are one answer short; the pass is blocked on the first
    brain.asked.clear()
    box = []
    t = threading.Thread(target=lambda: box.append(loop.step()))
    t.start()
    assert brain.asked.wait(5)
    assert ck.submit("ls")["ok"]                                  # a turn starts
    t.join(5)
    assert not t.is_alive() and len(brain.calls) == n + 1         # the second reflex was never asked


def test_a_turn_waits_a_moment_for_a_commit_but_two_turns_are_busy(mk):
    ck, rt = mk(FakeBrain("b", []))
    inside, release = threading.Event(), threading.Event()
    t = threading.Thread(target=ck._commit, args=(lambda: (inside.set(), release.wait(5)),))
    t.start()
    assert inside.wait(5)
    threading.Timer(0.2, release.set).start()
    assert ck.submit("ls")["ok"]                          # no Busy: the commit held the lock for a moment
    t.join(5)
    rt.block = True
    turn = threading.Thread(target=ck.submit, args=("ls",))
    turn.start()
    assert rt.started.wait(5)
    t0 = time.monotonic()
    with pytest.raises(C.Busy):
        ck.app_event("run", "ls", Trust.KEYBOARD, "demo")      # (a typed line waits for the turn instead: tests/test_cockpit_beside.py)
    assert time.monotonic() - t0 < 1                      # at once: a turn is no commit to wait for
    assert ck._commit(lambda: 1 / 0) is False             # a commit gives up when a turn is on
    ck.cancel()
    turn.join(5)


def test_a_commit_that_ends_between_the_failed_acquire_and_the_check_is_no_busy(mk):
    ck, _rt = mk(FakeBrain("b", []))
    real = ck._turn_lock

    class Late:
        """The first try fails as if a commit held the lock, which is let go at once."""

        def __init__(self):
            self.n = 0

        def acquire(self, blocking=True, timeout=-1):
            self.n += 1
            return False if self.n == 1 else real.acquire(blocking, timeout)

        def release(self):
            real.release()
    ck._turn_lock = Late()
    assert ck.submit("ls")["ok"]


def test_four_effects_of_apps_against_a_running_turn_are_all_busy_at_once(mk):
    ck, rt = mk(FakeBrain("b", []))
    rt.block = True
    turn = threading.Thread(target=ck.submit, args=("ls",))
    turn.start()
    assert rt.started.wait(5)
    errs = []

    def other():
        try:
            ck.app_event("run", "ls", Trust.KEYBOARD, "demo")      # a typed line would wait its turn; no click or line of the user's does
        except C.Busy:
            errs.append(1)
    ts = [threading.Thread(target=other) for _ in range(4)]
    t0 = time.monotonic()
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert errs == [1] * 4 and time.monotonic() - t0 < 1
    ck.cancel()
    turn.join(5)


def test_a_typed_line_a_ui_event_and_cancel_all_touch_the_idle_loop(mk):
    ck, _rt = mk(FakeBrain("b", []))
    loop = idle(ck, 1000)
    touched = []
    loop.touch = lambda: touched.append(1)
    ck.submit("ls")
    ck._emit_ui(PAYLOAD)
    uid = next(e["ui"] for e in ck.events() if e["type"] == "ui")
    n = len(touched)
    ck.ui_event(uid, 0, "click")
    ck.cancel()
    assert n >= 2 and len(touched) >= n + 3


def test_a_forget_wins_over_a_pass_that_is_asking_a_brain(mk, tmp_path):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _rt = mk(brain)
    ck.submit(FACT_LINE)
    gate = threading.Event()
    answer = json.dumps({"say": "", "actions": [{"kind": "remember", "text": FACT}]})

    class Slow(FakeBrain):
        def ask(self, system, prompt, attachments=(), cancel=None):
            self.asked.set()
            gate.wait(5)
            return answer
    ck.router.brains[0] = slow = Slow("b", [])
    slow.remote = False
    cancel = threading.Event()
    box = []
    t = threading.Thread(target=lambda: box.append(ck._sleeper.run(cancel)))     # a pass nobody touches: the forget alone must stop it
    t.start()
    assert slow.asked.wait(5)
    assert ck.submit(f":remember {FACT}")["ok"] and ck.submit(":forget my editor")["ok"]
    gate.set()
    t.join(5)
    assert ck.memory.answer("my editor") is None and fresh(tmp_path)[1].answer("my editor") is None
    assert fresh(tmp_path)[2].records() == [] and box and "1 fact" not in box[0].text


def test_an_idle_pass_that_did_nothing_says_nothing_and_one_that_learned_says_so_outside_a_turn(mk):
    brain = FakeBrain("b", [])
    ck, _rt = mk(brain)
    loop = idle(ck)
    assert loop.step() is False and [e for e in ck.events() if e["type"] == "status"] == []      # no records: no work
    teach(ck, 2)
    brain.replies.append(reply(run("ls")))
    turns = ck._turn
    assert loop.step() is True
    said = [e for e in ck.events() if e["type"] == "status" and e["text"].startswith("sleep")]
    assert len(said) == 1 and "1 reflex live" in said[0]["text"] and ck._turn == turns and "working" not in said[0]


def test_a_sleep_status_outside_a_turn_is_not_a_turn_for_the_stats_panel(mk):
    ck, _rt = mk(FakeBrain("b", []))
    ck.submit("ls")
    m = Metrics(ck)
    before = m.snapshot()["turns"]
    ck._status("sleep: 1 reflex live (1 brain call)")
    ck._status("sleep: nothing", working=False)
    assert m.snapshot()["turns"] == before
    m.close()


def test_telemetry_says_whether_sleep_is_on(mk):
    ck, _rt = mk(FakeBrain("b", []))
    assert ck.telemetry()["sleep"] == "off"
    ck.start_sleep(1000)
    assert ck.telemetry()["sleep"] == "waiting"
    ck._idle._mark -= 10 ** 6
    assert ck.telemetry()["sleep"] == "asleep"


def test_close_stops_the_loop_before_it_saves_the_layers(mk):
    ck, _rt = mk(FakeBrain("b", []))
    ck.start_sleep(1000)
    order = []
    stop, save = ck._idle.stop, ck.memory.save
    ck._idle.stop = lambda *a: (order.append("stop"), stop(*a))
    ck.memory.save = lambda: (order.append("save"), save())
    ck.close()
    assert order[:2] == ["stop", "save"] and not ck._idle._thread.is_alive()


def test_sleep_minutes_below_one_are_refused_and_help_lists_the_option():
    for bad in ("0", "-3"):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--tui", "--sleep", bad], capture_output=True, text=True, timeout=60, check=False)
        assert r.returncode == 2 and "at least 1" in r.stderr
    r = subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--sleep", "5"], capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 2 and "--tui or --ui" in r.stderr
    assert "--sleep MINUTES" in subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--help"], capture_output=True, text=True, timeout=60, check=False).stdout


# ---- only a typed line reaches the tools --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line", [":sleep", ":evolve dice", ":devolve dice", ":compile x /f", ":evolution"])
def test_a_brain_action_or_a_ui_callback_cannot_reach_the_meta_lines(mk, line):
    evo = Evolution()
    brain = FakeBrain("b", [reply(run(line)), *[reply(say="no")] * 6])
    ck, rt = mk(brain, evolution=evo)
    ck.submit(LINE)                                       # the kernel does not know it: the brain is asked to fix it
    payload = {"title": "x", "blocks": [{"type": "button", "label": "go", "on_click": {"run": line}}]}
    ck._emit_ui(payload)
    uid = next(e["ui"] for e in ck.events() if e["type"] == "ui")
    ck.ui_event(uid, 0, "click")
    assert rt.calls.count(line) == 2
    assert evo.requests == [] and evo.undone == [] and rt.apart_calls == [] and rt.builds == [] and ck.telemetry()["brain_calls"] == len(brain.calls)
    assert all(not c.startswith(":") or c == line for c in rt.calls)    # the kernel got it as an unknown command, nothing else ran
    assert not any("sleep:" in t for t in texts(ck))


# ---- :evolve, :evolution, :devolve --------------------------------------------------------------------------------------------------
def test_evolve_is_a_turn_with_status_lines_a_table_and_a_text(mk):
    evo = Evolution()
    ck, _rt = mk(FakeBrain("b", []), evolution=evo)
    assert ck.submit(":evolve dice")["ok"]
    assert evo.requests == [E.Request("dice", "", ())] and texts(ck)[-1] == "Evolution of dice: won"
    assert any(e["type"] == "status" and e["text"] == "every brain is writing" and e["working"] for e in ck.events())
    table = next(e for e in ck.events() if e["type"] == "ui")
    assert table["payload"]["blocks"][0]["rows"] == [["scripted", "won", 90, 0.5, ""]] and table["view"] == "evolve"
    assert ck.trace.records() == []                       # a meta line


def test_a_new_tool_form_reaches_evolution_and_nonsense_gets_a_usage_line(mk):
    evo = Evolution()
    ck, _rt = mk(FakeBrain("b", []), evolution=evo)
    assert ck.submit(":evolve twice double a number -- twice 4 => 8 -- twice 5 => 10")["ok"]
    assert evo.requests[0].name == "twice" and evo.requests[0].examples == (("twice 4", "8"), ("twice 5", "10"))
    for bad in ("", "2bad", "x do something", "x do something -- no arrow here", "x -- a => b", "x " + "y " * 2000 + "-- a => b -- c"):
        n = len(evo.requests)
        assert not ck.submit(f":evolve {bad}")["ok"] and "usage: :evolve NAME" in errors(ck)[-1]
        assert len(evo.requests) == n


def test_ctrl_c_cancels_an_evolution(mk):
    evo = Evolution()
    evo.block = True
    ck, _rt = mk(FakeBrain("b", []), evolution=evo)
    box = []
    t = threading.Thread(target=lambda: box.append(ck.submit(":evolve dice")))
    t.start()
    assert evo.started.wait(5)
    assert ck.cancel()
    t.join(5)
    assert box[0]["cancelled"] and not box[0]["ok"]


def test_close_in_the_middle_of_an_evolution_cancels_it_waits_for_it_and_leaves_no_trial(mk):
    evo = Evolution()
    evo.block = True
    ck, rt = mk(FakeBrain("b", []), evolution=evo)
    order = []
    run_ = evo.run

    def run_then_note(request, cancel, status=None):
        out = run_(request, cancel, status)
        time.sleep(0.2)                                         # a trial engine that takes a moment to stop
        order.append("trial stopped")
        return out
    evo.run = run_then_note
    rt.close = lambda: order.append("engine closed")
    box = []
    t = threading.Thread(target=lambda: box.append(ck.submit(":evolve dice")))
    t.start()
    assert evo.started.wait(5)
    ck.close()
    assert order == ["trial stopped", "engine closed"]
    t.join(5)
    assert not t.is_alive() and box[0]["cancelled"]


def test_close_in_the_middle_of_a_sleep_pass_cancels_it(mk):
    brain = FakeBrain("b", [])
    ck, rt = mk(brain)
    teach(ck, 2)
    brain.replies.append("BLOCK")
    brain.asked.clear()
    order = []
    rt.close = lambda: order.append("engine closed")
    box = []
    t = threading.Thread(target=lambda: box.append(ck.submit(":sleep")))
    t.start()
    assert brain.asked.wait(5)
    t0 = time.monotonic()
    ck.close()
    t.join(5)
    assert time.monotonic() - t0 < 5 and box[0]["cancelled"] and order == ["engine closed"] and not t.is_alive()


def test_after_close_no_turn_and_no_sleep_loop_starts(mk):
    ck, rt = mk(FakeBrain("b", []))
    ck.close()
    with pytest.raises(C.Busy):
        ck.submit("ls")
    ck.start_sleep(1)
    assert rt.calls == [] and ck._idle is None


def test_close_waits_a_bounded_time_for_a_turn_that_ignores_the_cancel(mk, monkeypatch):
    monkeypatch.setattr(C, "CLOSE_WAIT", 0.3)
    evo = Evolution()
    ck, rt = mk(FakeBrain("b", []), evolution=evo)
    release = threading.Event()
    evo.run = lambda request, cancel, status=None: (release.wait(5), evo.result)[1]
    t = threading.Thread(target=ck.submit, args=(":evolve dice",))
    t.start()
    time.sleep(0.1)
    t0 = time.monotonic()
    ck.close()
    assert 0.25 < time.monotonic() - t0 < 2 and rt.closed
    release.set()
    t.join(5)


def test_evolution_and_devolve(mk):
    evo = Evolution()
    ck, _rt = mk(FakeBrain("b", []), evolution=evo)
    assert ck.submit(":evolution")["ok"] and "dice" in texts(ck)[-1] and "in use" in texts(ck)[-1]
    assert ck.submit(":devolve")["ok"] and ck.submit(":devolve dice")["ok"] and evo.undone == [None, "dice"]
    assert texts(ck)[-1] == "dice is back as it was" and not ck.submit(":devolve a b")["ok"]
    evo.table = []
    ck.submit(":evolution")
    assert "no evolution yet" in texts(ck)[-1]


def test_evolution_off_says_so(mk):
    ck, _rt = mk(FakeBrain("b", []))
    for line in (":evolve dice", ":evolution", ":devolve"):
        assert not ck.submit(line)["ok"] and "evolution is off" in errors(ck)[-1]


# ---- :compile ------------------------------------------------------------------------------------------------------------------------
def test_compile_builds_the_compiler_once_then_the_tool_from_its_output(mk):
    ck, rt = mk(FakeBrain("b", []))
    assert ck.submit(":compile sq /home/sq.txt")["ok"]
    assert rt.build_tags["pseudo"][0] == {"pack": "pseudo"} and rt.build_tags["pseudo"][1].startswith("/* pseudo")
    assert rt.build_tags["sq"] == (None, "int main() { return 0; }\n") and rt.apart_calls == ['pseudo "/home/sq.txt"']
    assert any("pseudocode compiler" in t for t in texts(ck)) and "built sq from /home/sq.txt" in texts(ck)[-1]
    assert ck.submit(":compile sq2 f.txt")["ok"] and [n for n in rt.builds].count("pseudo") == 1       # the compiler is there already
    assert rt.calls == [] and ck.trace.records() == []                                                 # nothing ran as a user line
    m = Metrics(ck)                                                                                     # no brain was asked: not a brain turn
    assert m.snapshot()["turns"]["brain"] == 0
    m.close()


def test_a_compile_error_is_the_one_line_the_compiler_printed_and_builds_nothing(mk):
    ck, rt = mk(FakeBrain("b", []))
    rt.apart = {"ok": True, "text": "pseudo: line 3: unknown name 'x'\n", "error": ""}
    assert not ck.submit(":compile sq f.txt")["ok"] and errors(ck)[-1] == "pseudo: line 3: unknown name 'x'"
    assert "sq" not in rt.build_tags
    rt.apart = {"ok": True, "text": "", "error": ""}
    assert not ck.submit(":compile sq f.txt")["ok"] and "printed nothing" in errors(ck)[-1]
    rt.apart = {"ok": True, "text": C.NO_PROGRAM, "error": ""}
    assert not ck.submit(":compile sq f.txt")["ok"] and "holds no program" in errors(ck)[-1]
    rt.apart = {"ok": False, "text": "", "error": "cancelled"}
    assert not ck.submit(":compile sq f.txt")["ok"] and errors(ck)[-1] == "cancelled"


def test_a_tool_named_pseudo_that_is_not_the_packs_is_never_replaced(mk):
    ck, rt = mk(FakeBrain("b", []))
    rt.entries.append({"kind": "tas", "name": "pseudo", "source": "mine"})
    rt.cmds.add("pseudo")
    assert not ck.submit(":compile sq f.txt")["ok"] and "in the way" in errors(ck)[-1] and rt.builds == [] and rt.apart_calls == []
    rt.entries.clear()          # a base command of that name
    assert not ck.submit(":compile sq f.txt")["ok"] and "command of the kernel" in errors(ck)[-1] and rt.builds == []


def test_compile_quotes_a_file_name_and_refuses_what_it_cannot(mk):
    ck, rt = mk(FakeBrain("b", []))
    assert ck.submit(':compile sq /my files/a "b".txt')["ok"] and rt.apart_calls == ['pseudo "/my files/a \\"b\\".txt"']
    for line in (":compile", ":compile sq", ":compile Bad f", ":compile sq " + "f" * 300, ":compile gcd_ f"):
        assert not ck.submit(line)["ok"]
    assert len(rt.apart_calls) == 1


def test_a_failed_build_of_the_output_is_reported_with_its_stage(mk):
    ck, rt = mk(FakeBrain("b", []))
    ck.submit(":compile ok1 f.txt")
    rt.build_result = {"ok": False, "stage": "tc", "error": "line 2: bad", "post": None}
    assert not ck.submit(":compile sq f.txt")["ok"] and "tc: line 2: bad" in errors(ck)[-1]


# ---- :help, completion -----------------------------------------------------------------------------------------------------------------
def test_help_and_completion_know_the_new_lines(mk):
    ck, rt = mk(FakeBrain("b", []), evolution=Evolution())
    rt.grown = {"dice"}
    for word in (":sleep", ":evolve", ":evolution", ":devolve", ":compile"):
        assert word in PT.help_text()
    assert "two examples" in C.EVOLVE_USAGE and "different outputs" in PT.help_text()
    assert ck.complete(":ev") == [":evolution", ":evolve"] and ck.complete(":sl") == [":sleep"] and ck.complete(":co") == [":compile"]
    assert ck.complete(":evolve di") == ["dice"] and ck.complete(":devolve d") == ["dice"] and ck.complete(":compile sq a") == ["a.txt"]
    from tmk import panels
    rows = panels._cockpit_rows(PT.help_text())
    assert all(r[0] == "pair" for r in rows if r[1].startswith(":")) and {":sleep", ":compile NAME FILE", ":evolution"} <= {r[1] for r in rows}


def test_the_web_page_shows_a_status_outside_a_turn_as_a_line():
    assert 'if (!busy || ev.beside) say("note", ev.text); break;' in Path(ROOT, "desktop", "overlay", "bridge.ts").read_text()


# ---- the real engine -----------------------------------------------------------------------------------------------------------------
real = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "build-out", "microkernel.bin")), reason="run ./build.sh first")


@pytest.fixture
def engine(tmp_path):
    from tmk.runtime import Runtime as Real
    opened = []

    def open_(*brains):
        st = U.StateDir(str(tmp_path / "state"))
        rt = Real(st.path)
        ck = C.Cockpit(rt, Router(brains), DirStore(tmp_path / "docs"), None, R.Reflexes(st, H), M.Memory(st, H), T.Trace(st, H),
                       lambda: (R.Reflexes(st, H), M.Memory(st, H)))
        opened.append(ck)
        return ck, rt
    yield open_
    for ck in opened:
        ck.close()


@real
@pytest.mark.slow
def test_compile_a_typed_file_to_a_working_tool_with_nothing_left_behind(engine):
    ck, rt = engine()
    program = 'set total to 0\nfor i from 1 to args\n  add arg i to total\nsay "the sum of" args "numbers is" total\n'
    rt.put_files({"/sum.txt": program.encode()})
    rt.run("mkdir /work")
    rt.run("cd /work")
    def where():       # a reopened session lists a folder in another order: the names are what counts
        return rt.cwd(), sorted(rt.run("ls /tmp")["text"].split()), sorted(rt.run("ls /")["text"].split())
    before = where()
    assert ck.submit(":compile addup /sum.txt")["ok"], errors(ck)
    assert "pseudocode compiler" in " ".join(texts(ck)) and "built addup from /sum.txt" in texts(ck)[-1]
    assert where() == before                                                                # no scratch file, the folder is the same
    assert next(e for e in rt.tool_entries() if e["name"] == "pseudo")["pack"] == "pseudo" and "pack" not in next(e for e in rt.tool_entries() if e["name"] == "addup")
    assert ck.submit("addup 4 5 6")["ok"] and "the sum of 3 numbers is 15" in texts(ck)[-1]
    assert ck.submit(":compile again /sum.txt")["ok"] and len([e for e in rt.tool_entries() if e["name"] == "pseudo"]) == 1
    rt.put_files({"/bad.txt": b"set x to 1\nsay y\n"})
    pending = rt._npend
    assert not ck.submit(":compile broken /bad.txt")["ok"] and errors(ck)[-1].startswith("pseudo: line 2:") and "broken" not in rt.tools()
    assert not ck.submit(":compile broken /nope.txt")["ok"] and "broken" not in rt.tools()
    assert rt._npend == pending                                                             # the compiler's own runs are no pending lines


@real
@pytest.mark.slow
def test_evolve_with_scripted_brains_installs_the_cheaper_tool_and_devolve_puts_the_old_one_back(tmp_path):
    from test_evo import A_TXT, B_TXT, LINES_FAST, LINES_OFF_BY_ONE, LINES_SLOW, fenced
    from test_evo import Brain as EvoBrain

    from tmk import layers as L
    from tmk.kernel import KERNEL_TXT
    from tmk.runtime import Runtime as Real
    st = U.StateDir(str(tmp_path / "state"))
    fs = U.UserFS(cwd="/home")
    for d in ("/home", "/tmp"):
        fs.set_dir(d)
    fs.set_file("/home/a.txt", A_TXT)
    fs.set_file("/home/b.txt", B_TXT)
    abi = L.compute_base_abi_hash(KERNEL_TXT)
    U.save_userfs(st, fs, abi)
    rt = Real(st.path)
    chat = FakeBrain("chat", [reply(run("lines /home/a.txt"))] * 3)
    trace = T.Trace(st, abi)
    ck = C.Cockpit(rt, Router([chat]), DirStore(tmp_path / "docs"), None, R.Reflexes(st, H), M.Memory(st, H), trace,
                   lambda: (R.Reflexes(st, H), M.Memory(st, H)))
    try:
        assert rt.build("lines", LINES_SLOW)["ok"]
        ck.evolution = E.Evolution(rt, [EvoBrain("fast", fenced(LINES_FAST)), EvoBrain("off", fenced(LINES_OFF_BY_ONE))], Router([]), trace, st, abi, ck._system)
        for _ in range(3):
            assert ck.submit(LINE)["ok"]                                            # a reflex that runs the tool, and the trace that uses it
        assert ck.reflexes.live() == 1 and len(chat.calls) == 3
        slow_tokens = next(e["tokens"] for e in reversed(ck.events()) if e["type"] == "output" and e["cmd"] == "lines /home/a.txt")
        before, texts_before = rt.tool_entries(), texts(ck)
        assert ck.submit(":evolve lines")["ok"], errors(ck)
        assert [e["source"].strip() for e in rt.tool_entries()] == [LINES_FAST.strip()] and "is installed" in texts(ck)[-1]
        table = [e for e in ck.events() if e["type"] == "ui" and e["view"] == "evolve"][-1]["payload"]["blocks"][0]["rows"]
        assert [(r[0], r[1]) for r in table] == [("fast", "won"), ("off", "output")]
        assert any(e["type"] == "status" and e["working"] for e in ck.events() if e["turn"] == ck._turn)
        assert ck.submit(LINE)["ok"] and len(chat.calls) == 3 and "3 lines" in texts(ck)[-1]          # the reflex still serves, with the new tool
        fast_tokens = next(e["tokens"] for e in reversed(ck.events()) if e["type"] == "output" and e["cmd"] == "lines /home/a.txt")
        assert fast_tokens < slow_tokens * 0.95 and "lines" in ck.complete("li") and "lines" in ck.layers()["tools"]
        assert ck.submit(":evolution")["ok"] and "in use" in texts(ck)[-1]
        assert ck.submit(":devolve")["ok"] and "is back as it was before change" in texts(ck)[-1] and rt.tool_entries() == before
        assert ck.submit(LINE)["ok"] and len(chat.calls) == 3 and "3 lines" in texts(ck)[-1] and "lines" in ck.complete("li")
        assert texts_before == texts(ck)[:len(texts_before)]
    finally:
        ck.close()


@real
def test_sleep_on_the_real_runtime_reads_the_folder_from_the_cache_and_serves_the_line_with_no_brain(engine, tmp_path):
    brain = FakeBrain("b", [reply(run("ls"))] * 2)
    ck, rt = engine(brain)
    rt.run("mkdir /docs")
    assert sorted(ck._folder("/")) == sorted(["tmp/", "home/", "etc/", "docs/"])
    assert ck._folder("/docs") == [] and ck._folder("/nope") is None
    for _ in range(2):
        assert ck.submit(LINE)["ok"]
    brain.replies.append(reply(run("ls")))
    assert ck.submit(":sleep")["ok"] and "1 reflex live" in texts(ck)[-1]
    ck.close()
    ck2, _ = engine(FakeBrain("b", []))
    assert ck2.submit(LINE)["ok"] and ck2.router.brains[0].calls == []


# ---- the calls the OS starts by itself: `:budget` (#82) ---------------------------------------------------------------------------------
@pytest.fixture
def budgeted(mk, tmp_path):
    """A cockpit whose brain is remote, with a state folder for policy.tmk (scratch), and a helper that asks as the idle pass does."""
    def build(brain):
        ck, rt = mk(brain)
        brain.remote = True
        ck.policy_dir = (state(tmp_path), H)
        return ck, rt
    return build


def own_ask(ck, name="b"):
    """The call of an idle pass: from a thread that holds no turn."""
    return ck._sleep_ask("prompt", threading.Event(), name)


def statuses(ck):
    return [e["text"] for e in ck.events() if e["type"] == "status" and e["text"].startswith("sleep:")]


def test_the_budget_is_off_by_default_shows_so_and_a_typed_sleep_still_asks_a_remote_brain(budgeted, tmp_path):
    brain = FakeBrain("b", [json.dumps({"say": "", "actions": []})] * 3)
    ck, _rt = budgeted(brain)
    assert ck.submit(":budget")["ok"] and "0, none" in texts(ck)[-1] and "`:budget 10`" in texts(ck)[-1] and "calls a day" in texts(ck)[-1]
    assert not os.path.exists(os.path.join(state(tmp_path).path, "policy.tmk"))
    assert ck.submit(":policy")["ok"] and "self_calls: 0" in texts(ck)[-1]
    ck.submit(FACT_LINE)
    assert ck.submit(":sleep")["ok"] and brain.calls and ck.gate.self_spend.used() == (0, 0.0)      # the user's own line is nobody's budget


def test_budget_n_sets_it_for_the_session_and_after_a_restart_and_off_removes_it(budgeted, tmp_path):
    ck, _rt = budgeted(FakeBrain("b", []))
    for line in (":budget 10", ":budget 10 calls", ":budget  7 CALLS"):
        assert ck.submit(line)["ok"]
    assert ck.gate.policy.self_calls == 7 and "7; 0 of 7 calls used today" in texts(ck)[-1] and "`:budget off`" in texts(ck)[-1]
    reread, note = P.load(state(tmp_path))
    assert note is None and reread.self_calls == 7 and reread.name == "dev"
    assert "self-started calls: 7 a day" in changelog(tmp_path)
    for line in (":budget off", ":budget 0"):
        assert ck.submit(":budget 3")["ok"] and ck.submit(line)["ok"]
        assert ck.gate.policy.self_calls == 0 and P.load(state(tmp_path))[0].self_calls == 0 and "0, none" in texts(ck)[-1]
    assert b"self_calls" not in L.read_layer(os.path.join(state(tmp_path).path, "policy.tmk"), L.LayerType.POLICY).payload      # no key in the body: as it was before


def changelog(tmp_path):
    return " ".join(c.reason for c in MF.describe(L.read_head(os.path.join(state(tmp_path).path, "policy.tmk"))).changelog)


@pytest.mark.parametrize("line", [":budget abc", ":budget -1", ":budget 1.5", ":budget $5", ":budget 0.20", ":budget 5 dollars", ":budget 10 20", ":budget 5000",
                                  ":budget calls", ":budget 1e3", ":budget ten", ":budget 5 calls calls", ":budget $"])
def test_nonsense_for_the_budget_is_refused_in_one_line_and_changes_nothing(budgeted, tmp_path, line):
    ck, _rt = budgeted(FakeBrain("b", []))
    assert ck.submit(":budget 4")["ok"]
    before = Path(os.path.join(state(tmp_path).path, "policy.tmk")).read_bytes()
    out = ck.submit(line)
    assert not out["ok"] and ck.gate.policy.self_calls == 4 and Path(os.path.join(state(tmp_path).path, "policy.tmk")).read_bytes() == before
    said = errors(ck)[-1]
    assert "\n" not in said and "calls a day, not money" in said


def test_a_damaged_policy_file_is_not_rewritten_by_the_budget(budgeted, tmp_path):
    ck, _rt = budgeted(FakeBrain("b", []))
    path = os.path.join(state(tmp_path).path, "policy.tmk")
    Path(path).write_bytes(b"not a layer")
    assert not ck.submit(":budget 5")["ok"] and "damaged" in errors(ck)[-1] and Path(path).read_bytes() == b"not a layer" and ck.gate.policy.self_calls == 0
    assert P.load(state(tmp_path))[0].self_calls == 0


def test_budget_off_holds_in_the_session_even_when_the_file_cannot_be_written(budgeted, tmp_path):
    ck, _rt = budgeted(FakeBrain("b", []))
    assert ck.submit(":budget 9")["ok"]
    Path(state(tmp_path).path, "policy.tmk").write_bytes(b"not a layer")
    assert not ck.submit(":budget 20")["ok"] and ck.gate.policy.self_calls == 9
    assert not ck.submit(":budget off")["ok"] and ck.gate.policy.self_calls == 0


def test_a_bare_session_has_no_place_for_a_budget(mk):
    ck, _rt = mk(FakeBrain("b", []))
    assert not ck.submit(":budget 5")["ok"] and "no state folder" in errors(ck)[-1]


def test_the_idle_pass_asks_only_local_brains_until_a_budget_is_set_and_the_user_is_told_once_a_day(budgeted):
    brain = FakeBrain("b", [])
    ck, _rt = budgeted(brain)
    teach(ck, 2)
    brain.replies.append(reply(run("ls")))
    loop, n = idle(ck), len(brain.calls)                # the two typed lines asked it
    for _ in range(3):
        loop._mark -= 10
        assert loop.step() is True                      # a pass runs; it asks nothing
    assert len(brain.calls) == n and len(statuses(ck)) == 1 and "`:budget 10`" in statuses(ck)[0] and "Local brains" in statuses(ck)[0]
    assert ck.submit(":budget 2")["ok"]
    loop._mark -= 10
    assert loop.step() is True and len(brain.calls) == n + 1 and ck.gate.self_spend.used()[0] == 1 and "1 reflex live" in statuses(ck)[-1]


def test_at_the_limit_a_pass_stops_cleanly_and_the_user_is_told_once(budgeted, tmp_path):
    brain = FakeBrain("b", [])
    ck, _rt = budgeted(brain)
    assert ck.submit(":budget 1")["ok"]
    teach(ck, 2)
    brain.replies += [reply(run("ls")), reply(run("ls"))]
    n = len(brain.calls)
    own_ask(ck)                                                     # the one call of the day
    ck.reflexes.save(), ck.trace.save()
    files = {n: Path(os.path.join(state(tmp_path).path, n)).read_bytes() for n in (R.NAME, T.NAME)}
    loop = idle(ck)
    for _ in range(2):
        loop._mark -= 10
        loop._spent = None
        assert loop.step() is True
    assert len(brain.calls) == n + 1 and len([s for s in statuses(ck) if "used up" in s]) == 1
    assert files == {n: Path(os.path.join(state(tmp_path).path, n)).read_bytes() for n in files}      # as a cancelled pass leaves it
    assert ck.submit(":budget")["ok"] and "1 of 1 calls used today" in texts(ck)[-1]


def test_a_failed_call_the_os_made_by_itself_ends_the_pass_and_the_brain_waits_until_the_user_types(budgeted):
    brain = FakeBrain("b", [BrainError("claude failed: usage limit reached"), json.dumps({"say": "", "actions": []})])
    ck, _rt = budgeted(brain)
    assert ck.submit(":budget 5")["ok"]
    with pytest.raises(P.SelfLimit) as e:
        own_ask(ck)
    assert e.value.kind == "failed" and len(statuses(ck)) == 1 and "usage limit" not in statuses(ck)[0]       # no text of the failure goes on
    with pytest.raises(P.SelfLimit):
        own_ask(ck)
    assert len(brain.calls) == 1 and ck.gate.self_spend.used()[0] == 1 and len(statuses(ck)) == 1
    assert ck.submit("ls")["ok"]
    assert own_ask(ck) is not None and len(brain.calls) == 2


def test_a_budget_removed_while_a_pass_runs_stops_its_next_call(budgeted):
    brain = FakeBrain("b", [json.dumps({"say": "", "actions": []})] * 2)
    ck, _rt = budgeted(brain)
    assert ck.submit(":budget 5")["ok"]
    own_ask(ck)
    assert ck.submit(":budget off")["ok"]
    with pytest.raises(P.SelfLimit):
        own_ask(ck)
    assert len(brain.calls) == 1


def test_a_local_brain_is_asked_by_the_idle_pass_with_no_budget(mk):
    brain = FakeBrain("b", [json.dumps({"say": "", "actions": []})] * 2)
    ck, _rt = mk(brain)                                              # `mk` makes it local
    own_ask(ck), own_ask(ck)
    assert len(brain.calls) == 2 and ck.gate.self_spend.used() == (0, 0.0) and statuses(ck) == []


def test_budget_is_a_typed_line_only(budgeted, tmp_path):
    ck, _rt = budgeted(FakeBrain("b", [reply(run(":budget 99"))]))
    ck.submit(LINE)                                                 # a brain's answer cannot make it a command
    assert ck.gate.policy.self_calls == 0 and not os.path.exists(os.path.join(state(tmp_path).path, "policy.tmk"))
    assert ":budget" not in ck._ui_verbs
