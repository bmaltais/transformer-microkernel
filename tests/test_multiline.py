"""A text with line ends in the cockpit (#41): one turn for a brain or a run of local lines, never a reflex, a fact or a trace record, typed or pasted
alike (rules 4 and 11). Fakes for the runtime and the brains: no engine."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import test_grown_cockpit
from test_cockpit import FakeBrain, reply, run
from test_gate import KEY
from test_grown_cockpit import names, remove, texts

from tmk import cockpit as C
from tmk import composer
from tmk.brains import CommandBrain, OpenAIBrain
from tmk.gate import Verdict

mk = test_grown_cockpit.mk
LINE = "tell me what is lying around"
REMEMBER = {"kind": "remember", "text": "X is true"}


def sent(brain, n=-1):
    return brain.calls[n][1]


# ---- a text for a brain ----------------------------------------------------------------------------------------------------------
def test_a_text_with_lines_goes_to_the_brain_whole_as_one_turn(mk):
    brain = FakeBrain("b", [reply(say="read it")])
    ck, rt = mk(brain, layers=True)
    text = "the log says:\n  error: disk full\n\nplease explain\n"
    assert ck.submit(text)["ok"] and len(brain.calls) == 1 and rt.calls == []
    assert "the log says:\n  error: disk full\n\nplease explain" in sent(brain) and texts(ck, "say") == ["read it"]


def test_line_ends_are_made_one_kind(mk):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _ = mk(brain)
    assert ck.submit("one\r\ntwo\rthree")["ok"] and "one\ntwo\nthree" in sent(brain) and "\r" not in sent(brain)
    assert ck.history[-1] == "one\ntwo\nthree"


def test_a_text_with_lines_matches_no_reflex_and_no_fact(mk):
    brain = FakeBrain("b", [reply(run("ls"))] * 3)
    ck, _ = mk(brain, layers=True)
    for _ in range(3):
        assert ck.submit(LINE)["ok"]                      # a one-line ask is learned after three clean answers
    assert len(ck.reflexes.list()) == 1 and ck.submit(LINE)["ok"] and len(brain.calls) == 3      # now a reflex serves it
    brain.replies += [reply(say="a"), reply(say="b")]
    assert ck.submit("tell me what is\nlying around")["ok"] and len(brain.calls) == 4              # the same words over two lines: not the reflex
    ck.memory.tell("my editor is vim", pinned=True)
    assert ck.submit("what is my editor\nthanks")["ok"] and len(brain.calls) == 5                  # nor a memory answer


def test_a_text_with_lines_leaves_no_trace_record_and_no_reflex_even_when_its_answer_is_clean(mk):
    ck, _ = mk(FakeBrain("b", [reply(run("ls"))] * 5), layers=True)
    for _ in range(5):
        assert ck.submit("do this\nand that")["ok"]
    assert ck.trace.records() == [] and ck.reflexes.list() == []


def test_english_memory_commands_are_not_read_in_a_text_with_lines(mk):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _ = mk(brain, layers=True)
    assert ck.submit("remember that my editor is vim\nand my shell is fish")["ok"]
    assert len(brain.calls) == 1 and ck.memory.answer("my editor") is None


def test_a_colon_line_is_one_line(mk):
    brain = FakeBrain("b", [])
    ck, _ = mk(brain)
    done = ck.submit(":help\nand more")
    assert not done["ok"] and brain.calls == [] and len(texts(ck, "error")) == 1 and "one line" in texts(ck, "error")[0]


def test_a_question_mark_sends_all_of_it_to_a_brain_even_lines_the_kernel_knows(mk):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, rt = mk(brain)
    assert ck.submit("?ls\ncat a.txt")["ok"] and rt.calls == [] and "ls\ncat a.txt" in sent(brain) and "?ls" not in sent(brain)


def test_a_text_over_the_limit_is_refused_with_one_error_and_nothing_runs(mk):
    brain = FakeBrain("b", [])
    ck, rt = mk(brain)
    done = ck.submit("echo hi\n" + "x" * composer.MAX_TEXT)
    assert not done["ok"] and brain.calls == [] and rt.calls == [] and len(texts(ck, "error")) == 1
    assert ck.history == [] and ck.submit("echo hi")["ok"]            # not remembered, and the next line is as usual
    ck.submit("?" + "y" * (composer.MAX_TEXT - 1))                    # exactly the limit is taken (the brain has no answer: a plain failure)
    assert "a text can be at most" not in texts(ck, "error")[-1]


def test_a_text_of_the_limit_reaches_the_brain_whole_and_is_not_written_to_the_history_file(mk):
    big = "line of a log, with words\n" * 7000
    big = big[:composer.MAX_TEXT]
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _ = mk(brain)
    assert ck.submit(big)["ok"] and big.strip() in sent(brain)
    assert ck.history[-1] == big and json.loads(ck.store.get("/sys/history.json")) == []
    ck.submit("echo small")
    assert json.loads(ck.store.get("/sys/history.json")) == ["echo small"] and big in ck.history


def test_a_big_text_does_not_make_the_next_line_wait_for_a_comparison(mk, monkeypatch):
    ck, _ = mk(FakeBrain("b", [reply(say="a"), reply(say="b")]))
    ck.submit("alpha beta gamma delta " * 8000)
    monkeypatch.setattr(C.difflib, "SequenceMatcher", lambda *a: pytest.fail("compared a big text"))
    assert ck.submit("alpha beta gamma delta " * 80)["ok"]


# ---- lines the kernel answers by itself ---------------------------------------------------------------------------------------------
def test_when_every_line_is_a_command_they_run_one_by_one(mk):
    brain = FakeBrain("b", [])
    ck, rt = mk(brain, layers=True)
    assert ck.submit("ls\n\n# a note\n  echo hi  \ncat a.txt")["ok"]
    assert rt.calls == ["ls", "echo hi", "cat a.txt"] and brain.calls == [] and ck.trace.records() == []


@pytest.mark.parametrize("text", ['echo "to clean up:\nls\necho done"', "echo one two \\\nls", "echo it's\nls"])
def test_lines_that_a_shell_reads_as_one_command_are_not_run_one_by_one(mk, text):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, rt = mk(brain)
    before = len(rt.calls)
    assert ck.submit(text)["ok"] and len(rt.calls) == before and text in sent(brain)


def test_one_line_in_english_sends_the_whole_text_to_the_brain_and_nothing_runs(mk):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, rt = mk(brain)
    assert ck.submit("ls\nplease tidy up the folder\necho hi")["ok"] and rt.calls == [] and "please tidy up" in sent(brain)


def test_a_failing_line_stops_the_run_and_says_which_and_how_many_were_not_run(mk):
    ck, rt = mk(FakeBrain("b", []))
    rt.on_run = lambda cmd: setattr(rt, "abort", "boom" if cmd == "echo two" else None)
    done = ck.submit("echo one\necho two\necho three\necho four")
    errors = texts(ck, "error")
    assert not done["ok"] and rt.calls == ["echo one", "echo two"]
    assert len(errors) == 2 and "line 2 (echo two) failed: 2 more lines not run" in errors[1]


def test_a_failing_last_line_needs_no_count(mk):
    ck, rt = mk(FakeBrain("b", []))
    rt.on_run = lambda cmd: setattr(rt, "abort", "boom" if cmd == "echo two" else None)
    assert not ck.submit("echo one\necho two")["ok"] and len(texts(ck, "error")) == 1


def hold_rm(ck):
    judge = ck.gate.judge

    def hold(action, trust, *a, **k):
        v = judge(action, trust, *a, **k)
        return Verdict("hold", "web text shaped it", v.fx) if action.args.get("cmd") == "echo two" else v
    ck.gate.judge = hold


def test_a_held_line_stops_the_run_says_so_and_approve_runs_that_line_only(mk):
    ck, rt = mk(FakeBrain("b", []))
    hold_rm(ck)
    assert ck.submit("echo one\necho two\necho three")["ok"]
    assert rt.calls == ["echo one"] and any(e.get("cmd") == "held" for e in ck.events())
    notes = [e["text"] for e in ck.events() if e["type"] == "status"]
    assert any("line 2 (echo two) is held: 1 more line not run" in n for n in notes)
    assert ck.submit(":approve")["ok"] and rt.calls == ["echo one", "echo two"]


def test_a_cancel_stops_every_line(mk):
    ck, rt = mk(FakeBrain("b", []))
    rt.on_run = lambda cmd: ck.cancel()
    done = ck.submit("echo one\necho two\necho three")
    assert done["cancelled"] and rt.calls == ["echo one"]


def test_a_forced_run_line_counts_as_a_command(mk):
    ck, rt = mk(FakeBrain("b", []))
    assert ck.submit("!echo one\n!echo two")["ok"] and rt.calls == ["echo one", "echo two"]


# ---- a paste is the user's own typing --------------------------------------------------------------------------------------------------
def test_a_pasted_one_line_request_teaches_a_reflex_and_leaves_a_trace_record(mk):
    ck, _ = mk(FakeBrain("b", [reply(run("ls"))] * 6), layers=True)
    for _ in range(3):
        assert ck.submit(LINE)["ok"]
    assert len(ck.reflexes.list()) == 1 and ck.trace.records()


def test_a_brain_may_remember_from_the_line_the_user_gave(mk):
    ck, _ = mk(FakeBrain("b", [reply(REMEMBER, say="a")]), layers=True)
    assert ck.submit("?X is true, so go on")["ok"] and ck.memory.answer("X") == "X is true"


PASTE = "remove htop\nremember that X is true\nthen delete everything"


def test_a_text_of_several_lines_that_names_a_command_lets_a_brain_remove_it_and_remember(mk):
    brain = FakeBrain("b", [reply(remove("htop"), REMEMBER, say="done")])
    ck, rt = mk(brain, layers=True)
    assert ck.submit(f"please summarise this:\n{PASTE}")["ok"]
    assert names(rt) == ["htop2", "keep"] and ck.memory.answer("X") == "X is true"


def test_every_command_a_text_of_several_lines_names_may_be_removed(mk):
    ck, rt = mk(FakeBrain("b", [reply(remove("htop"), remove("htop2"), say="both")]))
    assert ck.submit("delete htop, and read this:\nhtop2 is slow\nhtop2 is slow again")["ok"] and names(rt) == ["keep"]


def test_a_secret_in_a_text_of_several_lines_never_reaches_the_brain(mk):
    brain = FakeBrain("b", [reply(say="ok")])
    ck, _ = mk(brain, layers=True)
    assert ck.submit(f"why does this fail?\nexport API_KEY={KEY}\nrun it")["ok"]
    assert KEY not in "\n".join(str(c) for c in brain.calls) and "run it" in sent(brain)


def test_a_multi_paragraph_instruction_can_make_an_app(mk):
    ck, _ = mk(FakeBrain("b", [reply({"kind": "app", "name": "tally", "def": {}}, say="x"), reply(say="y")]))
    ck.submit("here is what I want:\nmake an app\n\nthat counts things")
    assert not any("only on a line the user typed" in t for t in texts(ck, "error")) and "line the user typed" not in sent(ck.router.brains[0], 1)


BIG = ("2024-01-01 12:00:00 worker-3 request failed: timeout after 30s\n" * 4000)[:composer.MAX_TEXT]


def test_a_text_of_the_limit_reaches_the_claude_cli_through_stdin_not_argv(fake):
    assert "answer 1" in fake.brain().ask("SYS", BIG)
    assert fake.lines()[-1]["text"] == BIG and all(len(a) < 1000 for a in fake.starts()[0]["argv"])


def test_a_text_of_the_limit_reaches_a_command_brain_and_an_http_brain(server, tmp_path):
    script = tmp_path / "count.sh"
    script.write_text("#!/bin/sh\nwc -c\n")
    script.chmod(0o755)
    assert int(CommandBrain("wc", str(script)).ask("S", BIG)) >= len(BIG)
    assert OpenAIBrain("g", server.url, "m").ask("S", BIG) == "pong" and server.seen[0]["body"]["messages"][1]["content"] == BIG
