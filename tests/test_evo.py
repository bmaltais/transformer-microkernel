"""Evolution (Milestone 5, Issue #12): brains compete to make a grown tool cheaper or to write a new one; only a proven winner is installed.
Most tests use a fake world (runtimes, shadows, brains): no engine, no network. The last ones run the real engine with scripted brains (skipped
without build-out/; about 20 s, the longest one marked slow)."""
import contextlib
import copy
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk import evo as E
from tmk import layers as L
from tmk import userfs as U
from tmk.brains import BrainError
from tmk.history import History
from tmk.kernel import BUILD, KERNEL_BIN, KERNEL_TXT
from tmk.outcomes import Outcomes
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.shadow import Shadow
from tmk.trace import KEYBOARD, Trace

ABI = bytes(range(32))


# ------------------------------------------------------------------ the fake world
def src(out="3 lines\n", tokens=1000, **more):
    """A fake Tiny C source: its first line says what the tool does, the rest is there to be a program. By default it prints `out` for
    /home/a and a different text for /home/b, as a tool that depends on its input does; by={} gives a tool that prints `out` always."""
    return "// " + json.dumps({"out": out, "tokens": tokens, "by": {"/home/b": "1 lines\n"}, **more}) + "\nint tool(int argc, char **argv) { return 0; }\n"


def fenced(source):
    return "Here it is.\n```c\n" + source + "```\nThat is all.\n"


class World:
    """What the fake runtimes of one test share: a log, a hook that sees each step, and what was opened."""

    def __init__(self):
        self.opened, self.log, self.hook, self.swap_fail, self.builds, self.n = [], [], None, set(), [], 0
        self.authors, self.swaps = [], []     # (name, usage, by) of every build, (by, reason) of every swap

    def step(self, kind, rt):
        self.log.append((kind, rt.index))
        if self.hook:
            self.hook(kind, rt)


class FakeRT:
    def __init__(self, world, entries, files, cwd="/home", shadow=False, history=None):
        self.w, self.files, self._cwd, self.is_shadow, self.history = world, dict(files), cwd, shadow, history
        self.entries, self.closed, self.cancels, self.index = copy.deepcopy(entries), False, 0, 0
        self.written, self.lie = 0, False   # lie: every tool prints garbage
        for i, e in enumerate(self.entries, 1):
            e["generation"] = i

    # what Runtime offers
    def tool_entries(self):
        self.w.step("entries", self)
        return copy.deepcopy(self.entries)

    def tools(self):
        return {e["name"] for e in self.entries if "name" in e}

    def writers(self):
        return {e["name"] for e in self.entries if e.get("writes")}

    def commands(self):
        return {"ls", "cat", "echo", "cd", "wc"} | self.tools()

    def cwd(self):
        return self._cwd

    def details(self, path):
        return [{"name": f.rsplit("/", 1)[1], "type": "file", "size": len(t)} for f, t in sorted(self.files.items()) if f.rsplit("/", 1)[0] == path.rstrip("/")]

    def cancel(self):
        self.cancels += 1
        return True

    def close(self):
        self.closed = True

    def build(self, name, source, usage="", by="user", tag=None):
        self.w.step("build", self)
        self.w.builds.append(name)
        self.w.authors.append((name, usage, by))
        spec = json.loads(source.splitlines()[0][3:])
        if name in self.commands():
            return {"ok": False, "stage": "name", "error": "already a command", "post": None, "aborted": None}
        if spec.get("build"):
            return {"ok": False, "stage": "tc", "error": spec["build"], "post": None, "aborted": None}
        self.entries.append({"kind": "tas", "name": name, "frame": hashlib.sha256(source.encode()).hexdigest()[:8], "source": source,
                             "generation": len(self.entries) + 1, **({"usage": usage} if usage else {}), **({"writes": True} if spec.get("writes") else {})})
        return {"ok": True, "stage": "done", "error": "", "post": None, "aborted": None}

    # what Runtime.undo needs of the runtime: the real one runs here, over a swap without an engine
    _op = staticmethod(lambda name: contextlib.nullcontext())
    undo = Runtime.undo
    _undo_tools = Runtime._undo_tools

    def _journal(self):
        return copy.deepcopy(self.entries)

    def swap_tools(self, entries, by="host", reason=None):
        return self._swap(entries, by, reason)

    def _swap(self, entries, by="host", reason=None, undo=None, renamed=()):
        self.w.step("swap", self)
        self.w.swaps.append((by, reason))
        if "shadow" in self.w.swap_fail and self.is_shadow or "live" in self.w.swap_fail and not self.is_shadow:
            return {"ok": False, "error": "POST failed on the new weights", "post": None, "seconds": 0, "change": None}
        new = [{**e, "generation": i} for i, e in enumerate(copy.deepcopy(entries), 1)]
        change = self.history.begin(by, reason, self.entries, new, undo, renamed) if self.history else None
        self.entries = new
        if change:
            self.history.finish(True)
        return {"ok": True, "error": "", "post": None, "seconds": 0, "change": change}

    def run(self, cmd):
        self.w.step("run", self)
        aborted = None
        if cmd.startswith("cd "):
            path = cmd[3:].strip('"')
            gone = path not in {f.rsplit("/", 1)[0] for f in self.files} and path != "/"
            if not gone:
                self._cwd = path
            return {"text": f"cd: {path}: no such directory\n" if gone else "", "tokens": 20, "missing": [], "aborted": None}
        for name in sorted(self.tools(), key=len, reverse=True):
            if E.calls([cmd], name):
                spec = json.loads(next(e for e in self.entries if e.get("name") == name)["source"].splitlines()[0][3:])
                text = next((v for k, v in spec.get("by", {}).items() if k in cmd), spec["out"])
                if "/home/b" in spec.get("by", {}) and (cmd == name or E.MISSING in cmd):
                    text = "nothing to read\n"
                if spec.get("loop"):
                    aborted, text = "max_tokens", ""
                if ">" in cmd:   # the output goes into a file
                    text = ""
                if self.lie:
                    text = "garbled\n"
                return {"text": text.replace("{n}", str(self.written)), "tokens": spec["tokens"], "missing": [], "aborted": aborted}
        if ">" in cmd:
            self.written += 1
            self.files[f"/w{self.written}"] = "x"
        miss = [cmd.split()[0]] if cmd.split()[0] not in self.commands() else []
        return {"text": "" if not miss else "not found\n", "tokens": 7, "missing": miss, "aborted": None}


class FakeShadow:
    def __init__(self, rt):
        self.rt = rt

    def open(self):
        c = FakeRT(self.rt.w, self.rt.entries, self.rt.files, self.rt._cwd, shadow=True)
        self.rt.w.n += 1
        c.index = self.rt.w.n
        self.rt.w.opened.append(c)
        return c

    def __enter__(self):
        return self

    def __exit__(self, *a):
        for c in self.rt.w.opened:
            c.close()
        self.rt.w.step("exit", self.rt)


class Brain:
    def __init__(self, name, answer=None, error=None, wait=False):
        self.name, self.answer, self.error, self.wait, self.prompts = name, answer, error, wait, []

    def ask(self, system, prompt, attachments=(), cancel=None):
        self.prompts.append((system, prompt))
        while self.wait and not cancel.is_set():
            time.sleep(0.01)
        if self.wait:
            raise BrainError(f"{self.name}: cancelled")
        if self.error:
            raise self.error
        return self.answer


class Store:
    def __init__(self):
        self.d = {}

    def get(self, path):
        return self.d.get(path)

    def put(self, path, data):
        self.d[path] = data


INCUMBENT = src("3 lines\n", 1000)
FILES = {"/home/a": "one\ntwo\nthree\n", "/home/b": "x\n", "/home/sub/c": "y"}


def outcome_log():
    return Outcomes(None, lambda text: None)


class Arena:
    def __init__(self, tmp_path, monkeypatch, entries=None, files=FILES, uses=True):
        monkeypatch.setattr(E, "Shadow", FakeShadow)
        self.w = World()
        self.entries = [{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT}] if entries is None else entries
        self.state = U.StateDir(str(tmp_path / "state"))
        self.rt = FakeRT(self.w, self.entries, files, history=History(self.state, ABI))
        self.rt.history.start(self.rt.entries)
        self.trace = Trace(self.state, ABI)
        if uses:
            self.trace.add("please tally zebra.txt", "/home", ["lines /home/a"], "claude", True, KEYBOARD)
        self.store = Store()
        self.cancel = threading.Event()
        self.said = []

    def evo(self, *brains):
        self.outcomes = outcome_log()
        self.ev = E.Evolution(self.rt, brains, self.outcomes, self.trace, self.state, ABI, lambda: "TINY C")
        return self.ev

    def run(self, text, *brains, new=False):
        ev = self.evo(*brains) if brains else self.ev
        return ev.run(E.parse_request(text), self.cancel, self.said.append)

    def live(self):
        return [{k: v for k, v in e.items() if k != "generation"} for e in self.rt.entries]

    def add(self, entry):
        """A tool that came in some other way than a swap (a build, a typed tas): put in the journal and in the history."""
        self.rt.entries.append({**entry, "generation": len(self.rt.entries) + 1})
        self.rt.history.record(self.rt.entries, "user", f"built the tool {entry['name']}")

    def file(self):
        return open(os.path.join(self.state.path, E.NAME), "rb").read()


@pytest.fixture
def ar(tmp_path, monkeypatch):
    before = threading.active_count()
    a = Arena(tmp_path, monkeypatch)
    yield a
    assert all(c.closed for c in a.w.opened), "a trial copy was left open"
    deadline = time.monotonic() + 3   # a brain that was given up on needs a moment to notice
    while threading.active_count() > before and time.monotonic() < deadline:
        time.sleep(0.01)
    assert threading.active_count() <= before, [t.name for t in threading.enumerate()]


GOOD, WRONG, SLOW = src("3 lines\n", 400), src("4 lines\n", 100), src("3 lines\n", 980)


def verdicts(res):
    return {c["brain"]: c["verdict"] for c in res.candidates}


# ------------------------------------------------------------------ parse_request
@pytest.mark.parametrize("text, want", [
    ("lines", E.Request("lines", "", ())),
    ("  lines  ", E.Request("lines", "", ())),
    ("lines count the lines of FILE -- lines /f => 3 lines -- lines /g => 1 lines",
     E.Request("lines", "count the lines of FILE", (("lines /f", "3 lines"), ("lines /g", "1 lines")))),
    ("rev reverse a line -- echo ab | rev => ba -- echo a\\nb | rev => a\\nb",
     E.Request("rev", "reverse a line", (("echo ab | rev", "ba"), ("echo a\\nb | rev", "a\nb")))),
    ("sq square -- sq 3 => 9 -- sq 4 => 16", E.Request("sq", "square", (("sq 3", "9"), ("sq 4", "16")))),
])
def test_parse_request_accepts(text, want):
    assert E.parse_request(text) == want


@pytest.mark.parametrize("text, words", [
    ("", "say which tool"),
    ("   ", "say which tool"),
    ("9lines", "not a tool name"),
    ("a-b", "not a tool name"),
    ("lines count them", "at least two examples"),
    ("lines count -- lines /f => 3", "at least two examples with different outputs"),
    ("lines count -- lines /f => 3 -- lines /g => 3", "different outputs"),
    ("lines -- lines /f => 3", "what the tool does"),
    ("lines count -- lines /f", "COMMAND => OUTPUT"),
    ("lines count -- => 3", "COMMAND => OUTPUT"),
    ("lines count -- lines /f =>", "COMMAND => OUTPUT"),
    ("lines count -- ls /f => 3", "must run lines"),
    ("lines count -- pipelines /f => 3", "must run lines"),
    ("lines count -- lines /f => 3 -- cat => 4", "example 2"),
    ("lines count -- lines " + "x" * 600 + " => 3", "over 500 bytes"),
    ("lines count" + " -- lines /f => 3" * 9, "at most 8"),
])
def test_parse_request_refuses_in_plain_words(text, words):
    with pytest.raises(ValueError, match=words):
        E.parse_request(text)


def test_trailing_newlines_do_not_count_for_examples_but_do_for_the_current_tool():
    assert E._same("3 lines\n\n", "3 lines", False) and E._same("3", "3\n", False) and not E._same("3 \n", "3", False)
    assert not E._same("3 lines\n", "3 lines", True)


# ------------------------------------------------------------------ refusals
@pytest.mark.parametrize("entries, text, words", [
    ([{"kind": "tas", "name": "lines", "frame": "f", "source": INCUMBENT, "pack": "text"}], "lines", "pack text"),
    ([{"kind": "tas", "name": "lines", "frame": "f"}], "lines", "without its Tiny C source"),
    ([{"kind": "tas", "name": "lines", "frame": "f", "source": ""}], "lines", "without its Tiny C source"),
    ([], "wc", "base command"),
    ([], "nosuch", "no grown tool called nosuch"),
    ([], "post", "reserved"),
    ([], "post make a self test -- post => x -- post 2 => y", "reserved"),
    ([], "wc count words -- wc /f => 3 -- wc /g => 4", "base command"),
    ([{"kind": "tas", "name": "lines", "frame": "f", "source": INCUMBENT}], "lines count lines -- lines /f => 3 -- lines /g => 4", "already a command"),
])
def test_refusals(tmp_path, monkeypatch, entries, text, words):
    a = Arena(tmp_path, monkeypatch, entries=entries)
    b = Brain("claude", fenced(GOOD))
    res = a.run(text, b)
    assert not res.promoted and words in res.why and words in res.text and res.candidates == []
    assert b.prompts == [] and a.w.opened == [] and a.live() == entries and not os.path.exists(os.path.join(a.state.path, E.NAME))


def test_no_brain_is_refused_before_anything_costs(ar):
    res = ar.evo().run(E.parse_request("lines"), ar.cancel)
    assert not res.promoted and "no brain" in res.why and ar.w.opened == []


def test_an_optimization_with_nothing_in_the_trace_is_refused_before_a_brain_is_asked(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, uses=False)
    b = Brain("claude", fenced(GOOD))
    res = a.run("lines", b)
    assert not res.promoted and "nothing in the trace" in res.why and b.prompts == [] and a.w.opened == []


@pytest.mark.parametrize("printed", ["", "lines: no such file\n"])
def test_a_tool_that_prints_nothing_or_one_constant_is_refused_before_a_brain_is_asked(tmp_path, monkeypatch, printed):
    """`cnt log.txt` is in the trace, the file is gone, and the tool says the same thing every time: `int cnt() { return 1; }` would win."""
    inc = src(printed, 1000, by={})
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": inc}])
    b = Brain("claude", fenced(src(printed, 10, by={})))
    res = a.run("lines", b)
    assert not res.promoted and "same text" in res.why and res.candidates == [] and b.prompts == []
    assert a.live()[0]["source"] == inc and a.w.builds == [] and not a.ev.rows()


def test_a_tool_whose_only_traced_use_is_redirected_to_a_file_is_refused_before_a_brain_is_asked(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, files={"/home/x": "1\n"}, uses=False)   # everything it can be tried on prints the same
    a.trace.add("tally into a file", "/home", ["lines /home/a > /home/out"], "claude", True, KEYBOARD)
    b = Brain("claude", fenced(GOOD))
    res = a.run("lines", b)
    assert not res.promoted and "prints nothing" in res.why and "into a file" in res.why and b.prompts == []


def test_a_second_round_while_one_runs_is_refused(ar):
    slow = Brain("claude", wait=True)
    ar.evo(slow)
    first = threading.Thread(target=lambda: ar.ev.run(E.parse_request("lines"), ar.cancel))
    first.start()
    end = time.monotonic() + 10
    while not slow.prompts and time.monotonic() < end:
        time.sleep(0.01)
    assert "running already" in ar.ev.run(E.parse_request("lines"), threading.Event()).why
    assert "running" in ar.ev.devolve()
    ar.cancel.set()
    first.join(10)
    assert not first.is_alive()


# ------------------------------------------------------------------ what a brain is asked
def test_a_brain_is_told_the_task_and_the_first_example_or_the_source_and_no_other_case(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[])
    b = Brain("claude", fenced(src("R7\n", 10)))
    a.run("tally tally the newlines of FILE -- tally /home/a => R7 -- tally /home/b => R9", b)
    system, prompt = b.prompts[0]
    assert system == "TINY C" and "tally the newlines of FILE" in prompt and "do not see" in prompt
    assert "tally /home/a" in prompt and "R7" in prompt and "/home/b" not in prompt and "R9" not in prompt
    a2 = Arena(tmp_path / "x", monkeypatch)
    b2 = Brain("claude", fenced(GOOD))
    a2.run("lines", b2)
    prompt = b2.prompts[0][1]
    assert INCUMBENT in prompt and "do not see" in prompt and "zebra" not in prompt and "/home/a" not in prompt


# ------------------------------------------------------------------ verdicts
def test_every_kind_of_verdict_in_one_round(ar):
    same = Brain("same", fenced(INCUMBENT + "\n\n"))
    res = ar.run("lines", Brain("good", fenced(GOOD)), Brain("wrong", fenced(WRONG)), Brain("nocompile", fenced(src(build="tc: line 3: syntax error"))),
                 Brain("slow", fenced(SLOW)), Brain("down", error=BrainError("transport: down: cannot reach it")), Brain("none", ""),
                 Brain("prose", "I would rather not."), same)
    assert verdicts(res) == {"good": "won", "wrong": "output", "nocompile": "build", "slow": "benchmark", "down": "brain", "none": "brain",
                             "prose": "brain", "same": "brain"}
    why = {c["brain"]: c["why"] for c in res.candidates}
    assert "tc: line 3: syntax error" in why["nocompile"] and "less than 5%" in why["slow"] and why["down"] == "transport: down: cannot reach it"
    assert "empty answer" in why["none"] and "no code" in why["prose"] and "unchanged" in why["same"]
    assert res.promoted and "good's version of lines is installed" in res.text and "60% fewer" in res.text and "devolve lines" in res.text
    assert all(c.closed for c in ar.w.opened)


def test_each_brain_of_a_round_shows_in_the_trace_as_an_evolve_call_outside_any_turn(ar):
    ar.run("lines", Brain("a", fenced(GOOD)), Brain("b", fenced(WRONG)))
    calls = ar.ev.gate.brainlog.snapshot()
    assert sorted((c.brain, c.label, c.turn) for c in calls) == [("a", "evolve", 0), ("b", "evolve", 0)]


def test_the_model_and_effort_of_the_evolve_role_go_with_each_call(ar):
    got = []

    class Taker(Brain):
        def ask(self, system, prompt, attachments=(), cancel=None, model=None, effort=None):
            got.append((model, effort))
            return super().ask(system, prompt, attachments, cancel)
    brains = [Taker("a", fenced(GOOD)), Taker("b", fenced(WRONG))]
    ar.evo(*brains)._brains = lambda: (brains, "opus", "high", "")
    ar.run("lines")
    assert got == [("opus", "high")] * 2


def test_a_brain_that_raises_something_else_is_a_verdict_and_leaks_nothing(ar):
    res = ar.run("lines", Brain("crash", error=OSError("boom: sk-secret")), Brain("a", fenced(GOOD)))
    assert verdicts(res) == {"crash": "brain", "a": "won"} and "OSError" in res.candidates[0]["why"] and "secret" not in res.text


def test_the_cheapest_right_answer_wins_and_a_tie_goes_to_the_first_brain(ar):
    res = ar.run("lines", Brain("a", fenced(src("3 lines\n", 500))), Brain("b", fenced(src("3 lines\n", 300))), Brain("c", fenced(src("3 lines\n", 300, k=1))))
    assert verdicts(res) == {"a": "lost", "b": "won", "c": "lost"}
    assert next(e for e in ar.live() if e["name"] == "lines")["source"] == src("3 lines\n", 300)


def test_two_brains_with_the_same_program_cost_one_trial(ar):
    res = ar.run("lines", Brain("a", fenced(GOOD)), Brain("b", "```\n" + GOOD + "```"), Brain("c", GOOD))
    assert verdicts(res) == {"a": "won", "b": "lost", "c": "lost"} and ar.w.builds == ["lines"] and len(ar.w.opened) == 2   # the baseline and one trial


def test_an_answer_with_no_fence_is_taken_when_it_is_code(ar):
    res = ar.run("lines", Brain("a", GOOD))
    assert res.promoted and verdicts(res) == {"a": "won"}


def test_nothing_is_installed_when_no_candidate_is_right_and_cheaper(ar):
    before = ar.live()
    res = ar.run("lines", Brain("a", fenced(WRONG)), Brain("b", fenced(SLOW)))
    assert not res.promoted and "no candidate" in res.why and "Nothing was installed" in res.text and ar.live() == before


def test_all_brains_failing_costs_no_trial_copy_of_a_candidate(ar):
    res = ar.run("lines", Brain("a", error=BrainError("a: HTTP 500")), Brain("b", ""))
    assert not res.promoted and len(ar.w.opened) == 1 and ar.w.builds == [] and "no brain gave a usable program" in res.why and verdicts(res) == {"a": "brain", "b": "brain"}


def test_hidden_cases_catch_a_program_that_only_knows_the_trace(ar):
    cheat = src("oops\n", 100, by={"lines /home/a": "3 lines\n"})
    res = ar.run("lines", Brain("cheat", fenced(cheat)))
    assert verdicts(res) == {"cheat": "output"} and "case" in res.candidates[0]["why"] and not res.promoted


def test_a_program_that_never_ends_fails_its_case(ar):
    res = ar.run("lines", Brain("loop", fenced(src(loop=True))))
    assert verdicts(res) == {"loop": "output"} and "did not finish" in res.candidates[0]["detail"]


def test_a_session_that_cannot_be_copied_is_said_in_words_and_changes_nothing(ar, monkeypatch):
    def refuse(self):
        raise RuntimeError("the saved files did not load completely, so the session cannot be copied")
    monkeypatch.setattr(FakeShadow, "open", refuse)
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "could not be made or run" in res.why and "cannot be copied" in res.why and ar.live()[0]["source"] == INCUMBENT


def test_a_failed_swap_in_the_trial_copy_is_a_build_verdict(ar):
    ar.w.swap_fail = {"shadow"}
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert verdicts(res) == {"a": "build"} and "could not drop the old version" in res.candidates[0]["why"] and not res.promoted


def test_the_outcome_log_gets_every_candidate_under_the_task_evolve(ar):
    ar.run("lines", Brain("good", fenced(GOOD)), Brain("wrong", fenced(WRONG)), Brain("slow", fenced(SLOW)), Brain("down", error=BrainError("transport: x")))
    rows = {(s["brain"], s["task"]): s for s in ar.outcomes.tallies()}
    assert {k: (v["tries"], v["passes"]) for k, v in rows.items()} == {("good", "evolve"): (1, 1), ("wrong", "evolve"): (1, 0), ("slow", "evolve"): (1, 1),
                                                                      ("down", "evolve"): (1, 0)}


# ------------------------------------------------------------------ the cases
def test_the_trace_case_runs_in_its_own_folder_and_the_hidden_ones_follow(ar):
    ar.trace.add("count in sub", "/home/sub", ["lines c"], "claude", True, KEYBOARD)
    ar.run("lines", Brain("a", fenced(GOOD)))
    base = ar.w.opened[0]
    assert base.is_shadow and base.index == 1
    ran = [k for k in ar.w.log if k[0] == "run" and k[1] == 1]
    assert len(ran) >= 7   # two trace cases with their cd, two own files, stdin, no arguments


def test_a_folder_that_is_gone_is_no_evidence_and_is_skipped_for_everyone(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch)
    a.trace.add("old", "/gone", ["lines x"], "claude", True, KEYBOARD)
    res = a.run("lines", Brain("a", fenced(GOOD)))
    assert res.promoted and verdicts(res) == {"a": "won"}


def test_a_case_whose_incumbent_was_aborted_or_missing_is_left_out(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f", "source": src(by={"lines /home/a": "3 lines\n"}, loop=True)}],
              uses=False)
    a.trace.add("only", "/home", ["lines /home/a"], "claude", True, KEYBOARD)
    res = a.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "no usable answer" in res.why and a.w.builds == []


def test_a_trace_command_that_changes_files_does_not_disturb_the_next_case(tmp_path, monkeypatch):
    """Every candidate plays the same cases in the same order from the same snapshot, so a write in one case is a write for all of them."""
    inc = src("{n} written\n", 1000)
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f", "source": inc}], uses=False)
    a.trace.add("make and count", "/home", ["echo x > /home/n", "lines /home/a"], "claude", True, KEYBOARD)
    a.trace.add("count", "/home", ["lines /home/b"], "claude", True, KEYBOARD)
    res = a.run("lines", Brain("a", fenced(src("{n} written\n", 300))))
    assert res.promoted, res.text
    assert [r for r in a.w.log if r[0] == "run" and r[1] == 0], "the cases that read ran on the live runtime"
    assert not any(f.startswith("/w") for f in a.rt.files)   # the live files were never written by a case


def test_the_live_check_runs_only_cases_that_read_and_leaves_the_folder_alone(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, uses=False)
    a.trace.add("writes", "/home/sub", ["echo x > /home/n", "lines /home/a"], "claude", True, KEYBOARD)
    a.trace.add("reads", "/home", ["lines /home/a", "lines /home/b"], "claude", True, KEYBOARD)
    a.rt._cwd = "/home/sub"
    live_runs = []
    a.w.hook = lambda kind, rt: live_runs.append(rt.index) if kind == "run" and not rt.is_shadow else None
    res = a.run("lines", Brain("a", fenced(GOOD)))
    assert res.promoted and a.rt._cwd == "/home/sub" and "w1" not in "".join(a.rt.files) and a.rt.written == 0
    assert live_runs, "the reading case runs live"
    assert len(live_runs) < len(a.w.log)


def test_a_version_that_changes_files_may_not_replace_or_become_a_tool_that_cannot(tmp_path, monkeypatch):
    """Tiny C `fopen` and friends make a writer (tmk/tas.py); evolution may keep a writer a writer and never make one of a tool that is not."""
    writes = src("3 lines\n", 400, writes=True)
    a = Arena(tmp_path, monkeypatch)
    res = a.run("lines", Brain("w", fenced(writes)), Brain("ok", fenced(GOOD)))
    assert verdicts(res) == {"w": "build", "ok": "won"} and "the tool it replaces cannot" in res.candidates[0]["why"] and res.promoted
    assert a.live()[0]["source"] == GOOD and "writes" not in a.live()[0]                                    # the one that only reads went in
    a = Arena(tmp_path / "new", monkeypatch, entries=[])
    res = a.run("lines count the lines -- lines /home/a => 3 lines -- lines /home/b => 1 lines", Brain("w", fenced(writes)))
    assert verdicts(res) == {"w": "build"} and "a new tool is not built here" in res.candidates[0]["why"] and a.live() == []


def test_a_tool_that_changes_files_is_never_evolved_and_no_brain_is_asked(tmp_path, monkeypatch):
    """:evolve compares what a tool prints and costs, not which files it changes: a version that no longer wrote, or wrote another file, would win."""
    inc = src("3 lines\n", 1000, writes=True)
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": inc, "writes": True}])
    lazy = Brain("lazy", fenced(src("3 lines\n", 400)))                                       # prints the same and costs less: it writes nothing any more
    for text in ("lines", "lines count the lines -- lines /home/a => 3 lines -- lines /home/b => 1 lines"):
        res = a.run(text, lazy)
        assert not res.promoted and "can change files" in res.why and "compares only what a tool prints" in res.why, text
    assert lazy.prompts == [] and a.w.opened == [] and a.w.builds == [] and a.live()[0]["source"] == inc          # nothing was asked, tried or built


def test_a_writer_among_the_lines_of_a_case_keeps_the_case_off_the_live_files_whatever_its_name_is(tmp_path, monkeypatch):
    """`rev` and `uniq` are not kernel commands: a grown writer of that name is as much a change of files as any other."""
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                                {"kind": "tas", "name": "rev", "frame": "f1", "source": src(writes=True), "writes": True}], uses=False)
    a.trace.add("sets up with a writer", "/home", ["rev /home/a", "lines /home/a"], "claude", True, KEYBOARD)
    a.trace.add("reads", "/home", ["lines /home/a"], "claude", True, KEYBOARD)
    live, real = [], a.rt.run
    a.rt.run = lambda cmd: (live.append(cmd), real(cmd))[1]
    res = a.run("lines", Brain("a", fenced(GOOD)))
    assert res.promoted and "lines /home/a" in live and "rev /home/a" not in live          # the case that reads ran live, the one that set up with `rev` did not


def test_examples_judge_a_new_tool_with_trailing_newlines_ignored(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[])
    res = a.run("tally count -- tally /home/a => 3 lines -- tally /home/b => 1 lines", Brain("a", fenced(src("3 lines", 90))), Brain("b", fenced(src("3 lines\n\n", 50))))
    assert res.promoted and verdicts(res) == {"a": "lost", "b": "won"}
    assert a.live()[-1]["name"] == "tally" and a.live()[-1]["source"] == src("3 lines\n\n", 50)


def test_a_new_tool_is_judged_by_the_examples_only(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[])
    res = a.run("tally count -- tally /home/a => 3 lines -- tally /home/b => 1 lines",
                Brain("wrong", fenced(src("3 lines\n", 5, by={}))), Brain("right", fenced(src("3 lines\n", 50))))
    assert verdicts(res) == {"wrong": "output", "right": "won"} and res.promoted
    assert [e["name"] for e in a.rt.entries] == ["tally"] and len(a.w.opened) == 2 and a.w.builds == ["tally", "tally"]


# ------------------------------------------------------------------ promotion and its refusals
def test_the_winner_replaces_the_incumbent_in_place_and_undo_puts_it_back_exactly(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "first", "frame": "f1", "source": src("a")},
                                              {"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                              {"kind": "tas", "name": "last", "frame": "f2", "source": src("b")}])
    before = copy.deepcopy(a.rt.entries)
    res = a.run("lines", Brain("a", fenced(GOOD)))
    assert res.promoted
    assert [e["name"] for e in a.rt.entries] == ["first", "lines", "last"] and a.rt.entries[1]["source"] == GOOD
    assert a.rt.entries[0] == before[0] and a.rt.entries[2] == before[2]
    assert a.ev.devolve() == "lines is back as it was before change 1" and a.rt.entries == before
    assert a.ev.devolve() == "no evolution to undo"


def test_devolve_changes_only_that_tool_and_every_tool_built_since_stays(ar):
    ar.run("lines", Brain("a", fenced(GOOD)))
    ar.add({"kind": "tas", "name": "later", "frame": "f9", "source": src("z")})
    assert ar.ev.devolve("lines") == "lines is back as it was before change 1"
    assert [(e["name"], e["source"]) for e in ar.rt.entries] == [("lines", INCUMBENT), ("later", src("z"))]


def test_a_new_tool_is_appended_and_undo_removes_only_it(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "old", "frame": "f1", "source": src("a")}])
    res = a.run("tally count -- tally /home/a => 3 lines -- tally /home/b => 1 lines", Brain("a", fenced(src("3 lines\n", 5))))
    assert res.promoted and [e["name"] for e in a.rt.entries] == ["old", "tally"]
    a.add({"kind": "tas", "name": "later", "frame": "f9", "source": src("z")})
    assert "tally is removed again (it was written by change 1)" == a.ev.devolve("tally")
    assert [e["name"] for e in a.rt.entries] == ["old", "later"]


def test_a_name_that_the_journal_holds_twice_is_evolved_and_undone_where_it_is_live(tmp_path, monkeypatch):
    """`tas` typed twice for one name: the kernel runs the first splice, the second is dead code that stays as it is."""
    dead = {"kind": "tas", "name": "lines", "frame": "f9", "source": src("DEAD\n", 1)}
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                              {"kind": "tas", "name": "other", "frame": "f1", "source": src("o")}, dead])
    before = copy.deepcopy(a.rt.entries)
    assert a.run("lines", Brain("a", fenced(GOOD))).promoted
    assert [(e["name"], e["source"]) for e in a.rt.entries] == [("lines", GOOD), ("other", src("o")), ("lines", dead["source"])]
    a.add({**dead, "frame": "f10"})       # and another typed since
    assert "is back as it was" in a.ev.devolve("lines")
    assert [(e["name"], e["source"]) for e in a.rt.entries][:3] == [(e["name"], e["source"]) for e in before] and len(a.rt.entries) == 4


def test_undo_refuses_a_tool_that_is_not_the_promoted_version_any_more(ar):
    ar.run("lines", Brain("a", fenced(GOOD)))
    ar.rt.entries[0]["source"] = src("changed by hand")
    held = copy.deepcopy(ar.rt.entries)
    assert ar.ev.devolve() == "no evolution to undo"
    assert ar.rt.entries == held and not ar.ev.rows()[0]["live"]
    ar.rt.entries.clear()
    assert ar.ev.devolve("lines") == "no evolution of lines to undo"


def test_undo_refuses_a_tool_that_the_user_deleted_renamed_or_replaced_since(ar):
    from test_grown import frame

    from tmk import grown as G
    ar.run("lines", Brain("a", fenced(GOOD)))
    kept = copy.deepcopy(ar.rt.entries)
    for edits in ([("remove", "lines")], [("rename", "lines", "cnt")], [("build", "lines", src("rebuilt"))]):
        new, why = G.plan([{**e, "frame": frame(e["name"])} for e in kept], edits, {"ls", "cat", "echo", "cd", "wc", "post"})
        assert why == ""
        ar.rt.entries = new
        held = copy.deepcopy(new)
        assert ar.ev.devolve("lines") == "no evolution of lines to undo" and ar.rt.entries == held and not ar.ev.rows()[0]["live"]
    ar.rt.entries = kept
    assert "is back as it was" in ar.ev.devolve("lines")


def test_undo_goes_back_one_promotion_at_a_time_and_each_tool_has_its_own(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                              {"kind": "tas", "name": "words", "frame": "f1", "source": src("w", 1000)}])
    a.trace.add("w", "/home", ["words /home/a"], "claude", True, KEYBOARD)
    a.run("lines", Brain("a", fenced(src("3 lines\n", 500))))
    a.run("lines", Brain("a", fenced(src("3 lines\n", 100))))
    a.run("words", Brain("a", fenced(src("w", 100))))
    assert [e["source"] for e in a.rt.entries] == [src("3 lines\n", 100), src("w", 100)]
    assert a.ev.devolve() == "words is back as it was before change 3"
    assert a.ev.devolve("lines") == "lines is back as it was before change 2" and a.rt.entries[0]["source"] == src("3 lines\n", 500)
    assert a.ev.devolve("lines") == "lines is back as it was before change 1" and a.rt.entries[0]["source"] == INCUMBENT
    assert "no evolution of lines to undo" == a.ev.devolve("lines")


def test_devolve_one_tool_and_then_the_other_gives_the_first_journal_back_byte_for_byte(tmp_path, monkeypatch):
    """Two evolutions, then the older one is taken back first: its tool goes back in place, and the dead copy of a name stays behind the live one."""
    dead = {"kind": "tas", "name": "lines", "frame": "f9", "source": src("DEAD\n", 1)}
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                              {"kind": "tas", "name": "words", "frame": "f1", "source": src("w", 1000)}, dead])
    a.trace.add("w", "/home", ["words /home/a"], "claude", True, KEYBOARD)
    start = json.dumps(a.rt.entries)
    a.run("lines", Brain("a", fenced(GOOD)))
    a.run("words", Brain("a", fenced(src("w", 100))))
    assert a.ev.devolve("lines") == "lines is back as it was before change 1" and a.rt.entries[0]["source"] == INCUMBENT
    assert a.ev.devolve("words") == "words is back as it was before change 2" and json.dumps(a.rt.entries) == start
    assert a.ev.devolve() == "no evolution to undo"


def test_devolve_twice_reaches_the_first_version_of_a_tool_evolved_twice(ar):
    for tokens in (500, 100):
        assert ar.run("lines", Brain("a", fenced(src("3 lines\n", tokens)))).promoted
    assert "change 2" in ar.ev.devolve() and ar.live()[0]["source"] == src("3 lines\n", 500)
    assert "change 1" in ar.ev.devolve() and ar.live()[0]["source"] == INCUMBENT


def test_devolve_takes_back_only_what_evo_installed_never_another_change_by_a_brain(tmp_path, monkeypatch):
    """A brain that builds or renames a tool made a change of the history too, but `:devolve` is for the evolutions: it must not remove that tool."""
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                              {"kind": "tas", "name": "hi", "frame": "f1", "source": src("hi")}])
    assert a.run("lines", Brain("a", fenced(GOOD))).promoted
    live = a.rt.tool_entries()
    assert a.rt.swap_tools([*live, {"kind": "tas", "name": "dice", "frame": "f2", "source": src("d")}], by="brain:b", reason="built the tool dice")["ok"]
    assert "lines is back as it was before change 1" == a.ev.devolve() and a.live()[0]["source"] == INCUMBENT      # the newest change is dice: it stays
    assert [e["name"] for e in a.rt.entries] == ["lines", "hi", "dice"]


def test_devolve_does_not_remove_a_tool_that_a_brain_renamed(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "hi", "frame": "f1", "source": src("hi")}])
    renamed = [{**e, "name": "ho"} if e["name"] == "hi" else e for e in a.rt.tool_entries()]
    a.evo(Brain("a"))
    assert a.rt.swap_tools(renamed, by="brain:b", reason="renamed the tool hi to ho")["ok"]
    a.add({"kind": "tas", "name": "later", "frame": "f9", "source": src("z")})
    held = copy.deepcopy(a.rt.entries)
    assert a.ev.devolve("ho") == "no evolution of ho to undo" and a.rt.entries == held
    assert a.ev.devolve() == "no evolution to undo" and a.rt.entries == held


def test_devolve_is_an_ordinary_change_that_undo_takes_back_even_when_it_is_the_newest(ar):
    ar.run("lines", Brain("a", fenced(GOOD)))
    assert ar.ev.devolve("lines") == "lines is back as it was before change 1" and ar.live()[0]["source"] == INCUMBENT
    change = ar.rt.history.changes()[-1]
    assert (change["n"], change["who"], change["undone"]) == (2, "user", False) and not ar.rt.history.changes()[0]["undone"]
    assert ar.rt.undo()["ok"] and ar.live()[0]["source"] == GOOD


def test_devolve_finds_the_old_tool_when_another_entry_of_the_journal_changed_outside_the_history(tmp_path, monkeypatch):
    """The lines before that change were never kept (the host changed `other` while the program was off), but `lines` is: it comes back."""
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT},
                                              {"kind": "tas", "name": "other", "frame": "f1", "source": src("o")}])
    assert a.run("lines", Brain("a", fenced(GOOD))).promoted
    a.rt.entries[1]["source"] = src("moved by the host")
    assert a.ev.devolve("lines") == "lines is back as it was before change 1" and a.live()[0]["source"] == INCUMBENT
    assert a.live()[1]["source"] == src("moved by the host")


def test_a_kill_in_the_live_check_leaves_a_promotion_that_devolve_finds_after_the_next_start(ar):
    class Killed(BaseException):
        pass

    def dies(kind, rt):
        if kind == "run" and not rt.is_shadow:
            raise Killed
    ar.w.hook = dies
    with pytest.raises(Killed):
        ar.run("lines", Brain("a", fenced(GOOD)))
    ar.w.hook = None
    ar.rt.history = History(ar.state, ABI)                      # the next start
    assert ar.rt.history.start(ar.rt.entries) == "" and ar.live()[0]["source"] == GOOD
    assert "is back as it was before change 1" in ar.evo().devolve("lines") and ar.live()[0]["source"] == INCUMBENT


def test_a_history_that_started_again_never_takes_back_another_tool(ar):
    """The numbers of a damaged history.tmk start again: what had change 1 before is not what change 1 is now."""
    assert ar.run("lines", Brain("a", fenced(GOOD))).promoted
    with open(os.path.join(ar.state.path, "history.tmk"), "wb") as f:
        f.write(b"garbage")
    ar.rt.history = History(ar.state, ABI)
    assert ar.rt.history.note and ar.rt.history.start(ar.rt.entries) == ""
    ar.add({"kind": "tas", "name": "newt", "frame": "f9", "source": src("n")})
    assert ar.rt.history.changes()[0]["n"] == 1 and ar.evo().devolve("lines") == "no evolution of lines to undo"
    assert [e["name"] for e in ar.rt.entries] == ["lines", "newt"] and ar.live()[0]["source"] == GOOD


def test_a_failed_swap_back_leaves_the_tool_as_it_is_and_says_so(ar):
    ar.run("lines", Brain("a", fenced(GOOD)))
    held = copy.deepcopy(ar.rt.entries)
    ar.w.swap_fail = {"live"}
    assert "could not be put back" in ar.ev.devolve() and ar.rt.entries == held and ar.ev.rows()[0]["live"]


def test_tools_that_changed_while_the_brains_worked_cancel_the_promotion(ar):
    def builds_a_tool_meanwhile(kind, rt):
        if kind == "build":
            ar.rt.entries.append({"kind": "tas", "name": "other", "frame": "f9", "source": src("z"), "generation": 2})
    ar.w.hook = builds_a_tool_meanwhile
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "tools changed" in res.why and [e["name"] for e in ar.rt.entries] == ["lines", "other"]
    assert ar.rt.entries[0]["source"] == INCUMBENT and verdicts(res) == {"a": "won"}


def test_a_failed_swap_of_the_live_tools_changes_nothing(ar):
    ar.w.swap_fail = {"live"}
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "could not be installed" in res.why and "POST failed" in res.why and ar.live()[0]["source"] == INCUMBENT


def test_a_promotion_is_a_change_of_the_history_and_the_rows_say_which_version_is_in_use(ar):
    assert ar.run("lines", Brain("a", fenced(GOOD))).promoted
    change = ar.rt.history.changes()[0]
    assert (change["who"], change["why"], change["tools"], change["undone"]) == ("brain:a", "evolved the tool lines", ["lines"], False)
    assert ar.ev.rows()[0]["live"] and "is back as it was before change 1" in ar.ev.devolve() and not ar.ev.rows()[0]["live"]


def test_an_engine_that_dies_in_the_live_check_is_a_failed_check_and_the_old_version_is_put_back(ar):
    def dies(kind, rt):
        if kind == "run" and not rt.is_shadow:
            ar.w.hook = None
            raise RuntimeError("the engine died")
    ar.w.hook, before = dies, ar.live()
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "old version was put back" in res.why and "RuntimeError" in res.why and ar.live() == before
    assert ar.ev.devolve() == "no evolution to undo"
    assert [c["undone"] for c in ar.rt.history.changes()] == [True]


def test_a_live_runtime_that_answers_differently_is_put_back_at_once(ar):
    def lies(kind, rt):   # the live tool answers wrongly after the swap
        if kind == "run" and not rt.is_shadow:
            rt.lie = True
    ar.w.hook = lies
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "did not answer like the trial" in res.why and "old version was put back" in res.why
    assert ar.live()[0]["source"] == INCUMBENT


def test_when_putting_back_fails_the_text_says_what_to_run(ar):
    calls = []

    def lies(kind, rt):
        if kind == "run" and not rt.is_shadow:
            rt.lie = True
        if kind == "swap" and not rt.is_shadow:
            calls.append(1)
            if len(calls) == 2:
                ar.w.swap_fail = {"live"}
    ar.w.hook = lies
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "PUTTING THE OLD VERSION BACK FAILED" in res.why and "devolve lines" in res.why
    assert ar.live()[0]["source"] == GOOD   # the new version is still in
    ar.w.hook, ar.w.swap_fail = None, set()
    assert "is back as it was before change 1" in ar.ev.devolve("lines")   # and :devolve has it
    assert ar.live()[0]["source"] == INCUMBENT


# ------------------------------------------------------------------ cancel at each stage
def _on(kind, index=None, shadow=None, nth=1):
    n = [0]

    def when(k, rt):
        if k == kind and (index is None or rt.index == index) and (shadow is None or rt.is_shadow == shadow):
            n[0] += 1
            return n[0] == nth
    return when


@pytest.mark.parametrize("stage, when", [
    ("measuring the current version", _on("run", 1)),
    ("dropping the old version in a trial copy", _on("swap", 2)),
    ("building", _on("build")),
    ("running the cases of a candidate", _on("run", 2, nth=3)),
    ("after the trials, before the install", _on("exit", nth=2)),
])
def test_cancel_at_each_stage_stops_everything_and_changes_nothing(ar, stage, when):
    before = ar.live()
    ar.w.hook = lambda kind, rt: ar.cancel.set() if when(kind, rt) else None
    res = ar.run("lines", Brain("a", fenced(GOOD)), Brain("b", fenced(src("3 lines\n", 300))))
    assert not res.promoted and res.why == "cancelled" and "cancelled" in res.text and ar.live() == before, stage
    assert not os.path.exists(os.path.join(ar.state.path, E.NAME)) and ar.outcomes.tallies() == [] and ar.ev.rows() == []


def test_cancel_while_the_brains_think_stops_every_one_of_them(ar):
    brains = [Brain(f"b{i}", wait=True) for i in range(4)]
    ar.evo(*brains)
    threading.Timer(0.2, ar.cancel.set).start()
    t0 = time.monotonic()
    res = ar.ev.run(E.parse_request("lines"), ar.cancel, ar.said.append)
    assert not res.promoted and res.why == "cancelled" and time.monotonic() - t0 < 3 and ar.w.builds == []
    assert all(b.prompts for b in brains)


def test_cancel_while_the_live_tools_are_checked_puts_the_old_version_back(ar):
    seen = []

    def hook(kind, rt):
        if kind == "run" and not rt.is_shadow:
            seen.append(1)
            ar.cancel.set()
    ar.w.hook = hook
    res = ar.run("lines", Brain("a", fenced(GOOD)))
    assert not res.promoted and "cancelled while checking" in res.why and "put back" in res.why and ar.live()[0]["source"] == INCUMBENT
    assert ar.rt.cancels >= 0 and seen


def test_a_brain_that_ignores_a_cancel_is_given_up_on_after_a_grace_period(ar, monkeypatch):
    monkeypatch.setattr(E, "GRACE", 0.1)
    stuck = threading.Event()

    class Deaf(Brain):
        def ask(self, system, prompt, attachments=(), cancel=None):
            stuck.wait(5)
            return ""
    ar.evo(Deaf("deaf"))
    ar.cancel.set()
    t0 = time.monotonic()
    res = ar.ev.run(E.parse_request("lines"), ar.cancel)
    stuck.set()
    assert res.why == "cancelled" and time.monotonic() - t0 < 2


def test_the_trial_runtime_is_told_to_cancel(ar):
    seen = []

    def hook(kind, rt):
        if kind == "run" and rt.index == 2:
            ar.cancel.set()
            deadline = time.monotonic() + 3
            while not rt.cancels and time.monotonic() < deadline:
                time.sleep(0.01)
            seen.append(rt.cancels)
    ar.w.hook = hook
    ar.run("lines", Brain("a", fenced(GOOD)))
    assert seen and seen[0] > 0


# ------------------------------------------------------------------ evo.tmk
def test_the_lineage_holds_no_text_the_user_typed(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[])
    a.trace.add("please tally zebra.txt", "/home", ["tally /home/a"], "claude", True, KEYBOARD)
    a.run("tally tally the newlines of the zebra -- tally /home/a => 3 lines -- tally /home/b => 1 lines", Brain("claude", fenced(src("3 lines\n", 5))))
    raw = a.file()
    for text in (b"zebra", b"tally the newlines", b"tally /home/a", b"please"):
        assert text not in raw
    assert raw[:4] == L.MAGIC and int.from_bytes(raw[8:10], "little") == L.LayerType.EVO
    assert [r["verdict"] for r in a.ev.rows()] == ["won"] and a.ev.rows()[0]["tokens"] == 10 and len(a.ev.rows()[0]["digest"]) == 12


def test_rows_list_every_candidate_newest_run_first(ar):
    ar.run("lines", Brain("a", fenced(GOOD)), Brain("b", fenced(WRONG)))
    ar.run("lines", Brain("c", fenced(src("3 lines\n", 100))))
    rows = ar.ev.rows()
    assert [(r["run"], r["brain"], r["verdict"]) for r in rows] == [(2, "c", "won"), (1, "a", "won"), (1, "b", "output")]
    assert rows[1]["tool"] == "lines" and rows[2]["tokens"] is None


def test_a_new_evolution_reads_what_the_last_one_saved(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch)
    a.run("lines", Brain("a", fenced(GOOD)))
    again = E.Evolution(a.rt, [], a.outcomes, a.trace, a.state, ABI, lambda: "")
    assert again.rows() == a.ev.rows() and again.note == ""
    assert "is back as it was" in again.devolve() and a.live()[0]["source"] == INCUMBENT


def test_the_lineage_keeps_the_last_runs_only(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch)
    a.evo(Brain("a", fenced(GOOD)))
    for n in range(E.MAX_RUNS + 4):
        a.ev.brains = [Brain("a", fenced(src("3 lines\n", 900 - n * 10 if n < 80 else 1)))]
        a.ev.run(E.parse_request("lines"), a.cancel)
    runs = a.ev._doc["runs"]
    assert len(runs) == E.MAX_RUNS and [r["run"] for r in runs] == list(range(5, E.MAX_RUNS + 5))
    assert "is back as it was" in a.ev.devolve("lines")      # the entries of a change are the history's: tests/test_history.py


def test_a_file_made_before_history_tmk_is_set_aside_like_any_file_the_program_cannot_read(tmp_path, monkeypatch):
    a = Arena(tmp_path, monkeypatch, entries=[{"kind": "tas", "name": "lines", "frame": "f0", "source": GOOD}])
    cand = [{"brain": "old", "digest": E._digest(GOOD), "tokens": 5, "verdict": "won"}]
    old = {"run": 7, "time": 1000, "tool": "lines", "new": False, "promoted": True, "undone": False, "pending": False, "unchecked": False,
           "candidates": cand, "before": {"kind": "tas", "name": "lines", "frame": "f0", "source": INCUMBENT}, "after": a.rt.tool_entries()[0]}
    E.JsonLayer(a.state, E.NAME, L.LayerType.EVO, ABI, lambda d: True, lambda: {"runs": []}, E.SUMMARY, E.CAPABILITIES).save({"runs": [old]})
    ev = a.evo()
    assert ev.note and ev.rows() == [] and ev.devolve("lines") == "no evolution of lines to undo" and a.rt.entries[0]["source"] == GOOD


@pytest.mark.parametrize("damage", [b"garbage", b"", L.MAGIC + b"\x00" * 10])
def test_a_damaged_evo_tmk_starts_empty_with_a_note_and_the_next_round_works(tmp_path, monkeypatch, damage):
    a = Arena(tmp_path, monkeypatch)
    a.run("lines", Brain("a", fenced(src("3 lines\n", 500))))
    path = os.path.join(a.state.path, E.NAME)
    with open(path, "wb") as f:
        f.write(damage)
    again = E.Evolution(a.rt, [Brain("b", fenced(src("3 lines\n", 100)))], a.outcomes, a.trace, a.state, ABI, lambda: "")
    assert again.note and again.rows() in ([], again.rows())
    res = again.run(E.parse_request("lines"), a.cancel)
    assert res.promoted and again.rows()[0]["brain"] == "b"


def test_an_evo_tmk_of_the_wrong_shape_is_refused(tmp_path):
    state = U.StateDir(str(tmp_path / "s"))
    layer = E.JsonLayer(state, E.NAME, L.LayerType.EVO, ABI, lambda d: True, E._empty, E.SUMMARY, ())
    layer.save({"runs": [{"run": "one"}]})
    ev = E.Evolution(FakeRT(World(), [], {}), [], outcome_log(), None, state, ABI, lambda: "")
    assert ev.rows() == [] and ev.note


def test_a_save_of_evo_tmk_that_fails_is_a_note_and_the_round_still_reports(ar, monkeypatch):
    ar.evo(Brain("a", fenced(GOOD)))

    def save(doc):
        raise OSError("disk full")
    monkeypatch.setattr(ar.ev._file, "save", save)
    res = ar.ev.run(E.parse_request("lines"), ar.cancel)
    assert res.promoted and "could not be written" in ar.ev.note and ar.ev.rows()[0]["verdict"] == "won" and ar.live()[0]["source"] == GOOD


# ------------------------------------------------------------------ the real engine, with scripted brains
real = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
LINES_SLOW = """int lines(int argc, char **argv) {
  int fd, c, n = 0, k, waste = 0;
  if (argc < 2) {
    while ((c = getchar()) != -1) { for (k = 0; k < 12; k++) waste += k; if (c == '\\n') n++; }
  } else {
    fd = open(argv[1]);
    if (fd < 0) { puts("lines: no such file"); return 1; }
    while ((c = getc(fd)) != -1) { for (k = 0; k < 12; k++) waste += k; if (c == '\\n') n++; }
    close(fd);
  }
  puti(n);
  puts(" lines");
  return 0;
}
"""
LINES_FAST = LINES_SLOW.replace(" for (k = 0; k < 12; k++) waste += k;", "")
LINES_OFF_BY_ONE = LINES_FAST.replace("puti(n);", "puti(n + 1);")
LINES_NO_COMPILE = LINES_FAST.replace("close(fd);", "close(fd)")
LINES_COUNTS_THE_LAST = LINES_FAST.replace("int fd, c, n = 0, k, waste = 0;", "int fd, c, n = 0, last = 10;").replace(
    "if (c == '\\n') n++;", "if (c == '\\n') n++; last = c;").replace("  puti(n);", "  if (last != 10) n++;\n  puti(n);")
LC_RIGHT = LINES_FAST.replace("lines(", "lc(")
LC_WRONG = LC_RIGHT.replace('puts(" lines")', 'puts(" line")')
A_TXT, B_TXT, NONL = b"one two\nthree\nfour five six\n", b"x\ny\n", b"a\nb"


def _hashes(state, skip=("cache", "evo.tmk")):
    out = {}
    for d, dirs, names in os.walk(state):
        dirs[:] = [x for x in dirs if not (d == state and x in skip)]
        out.update({os.path.relpath(os.path.join(d, n), state): hashlib.sha256(Path(d, n).read_bytes()).hexdigest()
                    for n in names if not (d == state and n in skip)})
    return out


def _build_out():
    files = [os.path.join(BUILD, n) for n in sorted(os.listdir(BUILD)) if os.path.isfile(os.path.join(BUILD, n))]
    return {f: (os.stat(f).st_size, os.stat(f).st_mtime_ns) for f in files}


class Live:
    """The state of one real session: a grown `lines`, files, and the trace of how it was used."""

    def __init__(self, path):
        self.state = U.StateDir(path)
        fs = U.UserFS(cwd="/home")
        for d in ("/home", "/data", "/tmp"):
            fs.set_dir(d)
        for f, data in (("/home/a.txt", A_TXT), ("/home/b.txt", B_TXT), ("/data/nonl", NONL)):
            fs.set_file(f, data)
        abi = L.compute_base_abi_hash(KERNEL_TXT)
        U.save_userfs(self.state, fs, abi)
        self.rt = Runtime(path)
        assert self.rt.build("lines", LINES_SLOW)["ok"]
        self.trace = Trace(self.state, abi)
        self.trace.add("count the lines of a", "/home", ["lines /home/a.txt"], "claude", True, KEYBOARD)
        self.trace.add("count the lines of nonl", "/home", ["cat /data/nonl | lines"], "claude", True, KEYBOARD)
        self.store = Store()
        self.status = []

    def evolution(self, *brains):
        self.outcomes = outcome_log()
        return E.Evolution(self.rt, brains, self.outcomes, self.trace, self.state, L.compute_base_abi_hash(KERNEL_TXT), lambda: "TINY C")

    def tokens(self, line):
        res = self.rt.run(line)
        return res["text"], res["tokens"]


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    outside = _build_out()
    lv = Live(str(tmp_path_factory.mktemp("evo_live")))
    yield lv
    lv.rt.close()
    assert _build_out() == outside, "a round wrote to build-out/"


@real
@pytest.mark.xdist_group("evo_real")
def test_a_rejected_round_leaves_every_file_of_the_live_state_as_it_was(live):
    live.rt.run("pwd")
    live.rt._sync()     # the session's first save: it adds /etc/model and puts the files in creation order, so the hand-made file the fixture wrote is not the baseline
    before = _hashes(live.state.path)
    res = live.evolution(Brain("off", fenced(LINES_OFF_BY_ONE)), Brain("broken", fenced(LINES_NO_COMPILE))).run(E.parse_request("lines"), threading.Event())
    assert not res.promoted and verdicts(res) == {"off": "output", "broken": "build"}, res.text
    assert "syntax" in res.candidates[1]["why"] or "tc" in res.candidates[1]["why"]
    assert _hashes(live.state.path) == before
    assert os.path.exists(os.path.join(live.state.path, E.NAME)) and not [d for d in os.listdir(live.state.cache) if d.startswith("shadow-")]
    assert [(s["brain"], s["task"]) for s in live.outcomes.tallies()] == [("broken", "evolve"), ("off", "evolve")]


@real
@pytest.mark.xdist_group("evo_real")
@pytest.mark.slow
def test_a_cheaper_tool_wins_over_wrong_ones_and_undo_puts_the_weights_back_byte_for_byte(live):
    text_before, tokens_before = live.tokens("lines /home/a.txt")
    assert text_before == "3 lines\n"
    code, entries = _hashes(live.state.code_dir), live.rt.tool_entries()
    ev = live.evolution(Brain("fast", fenced(LINES_FAST)), Brain("off", fenced(LINES_OFF_BY_ONE)), Brain("broken", fenced(LINES_NO_COMPILE)),
                        Brain("last", fenced(LINES_COUNTS_THE_LAST)))
    res = ev.run(E.parse_request("lines"), threading.Event(), live.status.append)
    assert res.promoted and verdicts(res) == {"fast": "won", "off": "output", "broken": "build", "last": "output"}, res.text
    # "last" is right on every hidden case and on the first trace case: only the trace command of a file with no final newline catches it
    assert "case 2" in res.candidates[3]["why"] and "nonl" in res.candidates[3]["detail"]
    text, tokens = live.tokens("lines /home/a.txt")
    assert text == "3 lines\n" and tokens < tokens_before * 0.95
    assert [e["source"].strip() for e in live.rt.tool_entries()] == [LINES_FAST.strip()]
    assert any("measuring" in s for s in live.status)
    assert [r["verdict"] for r in ev.rows()[:4]] == ["won", "output", "build", "output"] and ev.rows()[0]["live"]
    assert "is back as it was before change" in ev.devolve()
    assert _hashes(live.state.code_dir) == code and live.rt.tool_entries() == entries
    assert live.tokens("lines /home/a.txt") == (text_before, tokens_before) and not ev.rows()[0]["live"]


@real
@pytest.mark.xdist_group("evo_real")
def test_usage_and_error_texts_are_no_evidence_for_a_version_that_lost_the_work(tmp_path):
    """The traced file was deleted since: a tool that knows only its usage line and its error text must not replace the one that works."""
    broken = 'int cnu(int argc, char **argv) { if (argc < 2) puts("usage: cnu FILE"); else puts("cnu: no such file"); return 1; }'
    works = LINES_SLOW.replace("int lines(", "int cnu(").replace("lines: no", "cnu: no").replace("if (argc < 2) {", 'if (argc < 2) { puts("usage: cnu FILE"); return 1;')
    lv = Live(str(tmp_path / "state"))
    try:
        assert lv.rt.build("cnu", works)["ok"]
        lv.rt.run("cd /tmp")
        lv.trace.add("count log", "/tmp", ["cnu log.txt"], "claude", True, KEYBOARD)
        lv.trace.add("count it from a pipe", "/tmp", ["cat log.txt | cnu"], "claude", True, KEYBOARD)
        brain = Brain("claude", fenced(broken))
        res = lv.evolution(brain).run(E.parse_request("cnu"), threading.Event())
        assert not res.promoted and "missing file" in res.why and brain.prompts == [], res.text
        # with two arguments no blank case reaches the error: the same complaint about two files is one piece of evidence
        two = 'int cch(int argc, char **argv) { if (argc < 3) { puts("usage: cch CHAR FILE"); return 1; } puts("cch: "); puts(argv[2]); puts(": no such file"); return 1; }'
        assert lv.rt.build("cch", two)["ok"]
        for f in ("log.txt", "old.txt"):
            lv.trace.add(f"count a in {f}", "/tmp", [f"cch a {f}"], "claude", True, KEYBOARD)
        res = lv.evolution(brain).run(E.parse_request("cch"), threading.Event())
        assert not res.promoted and "missing file" in res.why and brain.prompts == [], res.text
    finally:
        lv.rt.close()


@real
@pytest.mark.xdist_group("evo_real")
def test_a_tool_line_costs_the_same_tokens_in_any_copy_and_after_any_other_lines(live):
    """The measurement the design stands on: tokens of a tool line do not depend on the session (cwd, files written, pids, other lines)."""
    seen = []
    with Shadow(live.rt) as sh:
        for noise in ([], ["cd /data", "echo hi > /tmp/x", "ps", "ps", "cat /tmp/x"]):
            rt = sh.open()
            try:
                for line in noise:
                    rt.run(line)
                seen.append([rt.run("cat /data/nonl | lines")["tokens"], rt.run("lines /home/a.txt")["tokens"]])
            finally:
                rt.close()
    assert seen[0] == seen[1] and seen[0][0] > 0


@real
@pytest.mark.xdist_group("evo_real")
def test_cancel_stops_a_trial_engine_that_is_busy_and_leaves_nothing_behind(live):
    def children():
        return subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True, text=True, check=False).stdout.split()
    forever = LINES_FAST.replace("  if (argc < 2) {", "  if (argc > 1) { while (1) { n++; } }\n  if (argc < 2) {")
    cancel, held, procs = threading.Event(), live.rt.tool_entries(), children()
    seen = []

    def status(text):
        seen.append(text)
        if text.startswith("trying"):
            threading.Timer(1.0, cancel.set).start()
    t0 = time.monotonic()
    res = live.evolution(Brain("loop", fenced(forever))).run(E.parse_request("lines"), cancel, status)
    assert not res.promoted and res.why == "cancelled" and time.monotonic() - t0 < 20 and any(s.startswith("trying") for s in seen)
    assert live.rt.tool_entries() == held and children() == procs
    assert not [d for d in os.listdir(live.state.cache) if d.startswith("shadow-")] and live.tokens("lines /home/a.txt")[0] == "3 lines\n"


@real
@pytest.mark.xdist_group("evo_real")
def test_a_new_tool_is_written_from_examples_and_judged_on_them(live):
    ev = live.evolution(Brain("wrong", fenced(LC_WRONG)), Brain("right", fenced(LC_RIGHT)))
    task = "lc count the lines of FILE or of standard input -- lc /home/a.txt => 3 lines -- cat /home/b.txt | lc => 2 lines"
    res = ev.run(E.parse_request(task), threading.Event())
    assert res.promoted and verdicts(res) == {"wrong": "output", "right": "won"}, res.text
    assert live.tokens("lc /data/nonl")[0] == "1 lines\n" and "lc" in live.rt.tools() and "lines" in live.rt.tools()
    before = live.rt.tool_entries()
    assert "lc is removed again" in ev.devolve("lc") and "lc" not in live.rt.tools() and live.rt.tool_entries() == before[:-1]
    assert b"count the lines" not in Path(live.state.path, E.NAME).read_bytes()


def test_code_is_taken_from_a_build_action_a_fence_or_a_bare_source():
    c = "int rev() { return 0; }"
    for answer in (json.dumps({"say": "", "actions": [{"kind": "build", "name": "rev", "source": c}]}), f"Here:\n```c\n{c}\n```", c):
        assert E._code(answer) == c + "\n"
    assert E._code("I would rather not.") is None
