"""The brain trace through the gate and the cockpit (#33): what it holds, and above all what it never reaches. Fake brains and a fake runtime: no engine."""
import json
import os
import random
import re
import string
import sys
import threading

import pytest
from test_cockpit import FakeBrain, FakeRouter, FakeRuntime, reply, run

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tmk import cockpit as C
from tmk import memory as M
from tmk import policy as P
from tmk import trace as T
from tmk import userfs as U
from tmk.actions import parse_reply
from tmk.brainlog import CANCELLED, FAILED, OK, REFUSED
from tmk.brains import BrainError, Cancelled
from tmk.gate import WITHHELD, Gate
from tmk.security import VaultFull
from tmk.store import DirStore

SECRET = "Zq7Rk2" + "Lm9Xv4Tb8Wc3"        # 18 characters: the value of an environment variable the vault knows
THINK, TEXT = "TRACE-THINK-7f3a91", "TRACE-TEXT-9a1c42"


class StreamBrain(FakeBrain):
    """A brain that streams: it tells the sink a thinking and a piece of text that are NOT in its answer, then answers."""
    streams = True

    def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
        if on_event is not None:
            on_event("thinking", THINK)
            on_event("text", TEXT)
            on_event("usage", "5 in, 6 out")
        return super().ask(system, prompt, attachments, cancel)


class Hooked(FakeBrain):
    """Runs `hook(ck)` inside its call, on the turn's own thread, then answers: where a test makes the cockpit report a step."""

    def __init__(self, name, replies, hook):
        super().__init__(name, replies)
        self.hook, self.ck = hook, None

    def ask(self, system, prompt, attachments=(), cancel=None):
        self.hook(self.ck)
        return super().ask(system, prompt, attachments, cancel)


def hooked(tmp_path, hook):
    """A cockpit whose brain runs `hook(ck)` inside its call."""
    brain = Hooked("claude", [reply(say="done")], hook)
    ck, _ = make(tmp_path, brain)
    brain.ck = ck
    return ck


@pytest.fixture
def gate(tmp_path):
    return Gate.for_store(DirStore(tmp_path / "docs"), P.DEV, env={"MY_TOKEN": SECRET})


def make(tmp_path, *brains, env=None, policy=P.DEV):
    rt = FakeRuntime()
    store = DirStore(tmp_path / "docs")
    gate = Gate.for_store(store, policy, env=env if env is not None else {"MY_TOKEN": SECRET})
    state = U.StateDir(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter(brains), store, None, None, M.Memory(state, bytes(range(32))), T.Trace(state, bytes(range(32))), gate=gate)
    return ck, rt


def dump(calls):
    """Every field of every call as one string."""
    return json.dumps([vars(c) for c in calls], default=str)


# ---- the gate ----------------------------------------------------------------------------------------------------------------------------
def test_the_trace_holds_the_prompt_and_the_answer_behind_placeholders_and_the_user_side_has_them_as_written(gate):
    holder = gate.scrub(SECRET)
    assert holder != SECRET

    class Echo:
        name, cost, streams = "echo", 0.0, True

        def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
            Echo.seen = prompt
            on_event("text", f"say {SECRET}")
            return json.dumps({"say": f"your token is {SECRET}", "actions": [{"kind": "run", "cmd": f"echo {SECRET}"}]})
    ans = gate.ask(Echo(), "system", f"Recent: nothing\n\nRequest: my token is {SECRET}", parse_reply, label="turn", turn=5)
    assert SECRET in Echo.seen and ans.value.say == f"your token is {SECRET}" and ans.value.actions[0].args["cmd"] == f"echo {SECRET}"      # the brain and the user have the text as it is
    (call,) = gate.brainlog.snapshot()
    assert SECRET not in dump([call]) and holder in dump([call])      # the log keeps no secret
    assert (call.label, call.turn, call.brain, call.status, call.parsed) == ("turn", 5, "echo", OK, True)
    assert call.asked == f"my token is {holder}" and call.say == f"your token is {holder}" and call.actions == (("run", f"echo {holder}"),)


def test_a_secret_a_stream_splits_between_two_pieces_is_hidden_in_the_trace(gate):
    class Split:
        name, cost, streams = "split", 0.0, True

        def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
            on_event("text", f"it is {SECRET[:8]}")
            on_event("thinking", SECRET[:5])
            on_event("thinking", SECRET[5:])
            on_event("text", f"{SECRET[8:]} ok")
            return json.dumps({"say": "ok", "actions": []})
    gate.ask(Split(), "system", "p", parse_reply)
    (call,) = gate.brainlog.snapshot()
    assert SECRET not in dump([call]) and SECRET[:5] not in dump([call]) and "[secret-" in call.text and "[secret-" in call.thinking


def test_a_vendor_key_a_stream_splits_into_small_pieces_is_hidden_in_a_snapshot_while_it_runs_and_in_the_end(gate):
    key = "gh" + "p_" + "aZ3bY4cX5dW6" * 3
    seen = []

    class Slow:
        name, cost, streams = "slow", 0.0, True

        def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
            for i in range(0, len(key) + 12, 3):
                on_event("text", f"it is {key} ok"[i:i + 3])
                seen.append(gate.brainlog.snapshot()[0].text)
            return json.dumps({"say": "ok", "actions": []})
    gate.ask(Slow(), "system", "p", parse_reply)
    seen.append(gate.brainlog.snapshot()[0].text)
    assert not [t for t in seen for i in range(len(key) - 5) if key[i:i + 6] in t] and "[secret-" in seen[-1]


def test_an_error_goes_in_after_scrub_and_a_call_that_fails_or_is_cancelled_says_so(gate):
    holder = gate.scrub(SECRET)

    class Bad:
        name, cost = "bad", 0.0

        def __init__(self, error):
            self.error = error

        def ask(self, system, prompt, attachments=(), cancel=None):
            raise self.error
    with pytest.raises(BrainError):
        gate.ask(Bad(BrainError(f"bad: the CLI echoed {SECRET}")), "s", "p", parse_reply)
    with pytest.raises(Cancelled):
        gate.ask(Bad(Cancelled("bad: cancelled")), "s", "p", parse_reply)
    with pytest.raises(ValueError):
        gate.ask(Bad(ValueError(f"odd {SECRET}")), "s", "p", parse_reply)
    failed, cancelled, odd = gate.brainlog.snapshot()
    assert (failed.status, cancelled.status, odd.status) == (FAILED, CANCELLED, FAILED)
    assert failed.error == f"bad: the CLI echoed {holder}" and SECRET not in dump([failed, cancelled, odd])


def test_a_call_the_policy_refuses_shows_as_refused_with_no_prompt(tmp_path):
    offline = Gate.for_store(DirStore(tmp_path / "a"), P.PROFILES["offline"], env={})
    with pytest.raises(P.Denied):
        offline.ask(FakeBrain("claude", []), "s", f"secret prompt {SECRET}", parse_reply, label="sleep", turn=2)
    (call,) = offline.brainlog.snapshot()
    assert (call.status, call.label, call.turn, call.asked, call.sent) == (REFUSED, "sleep", 2, "", 0) and "local brains" in call.error


def test_a_brain_without_a_sink_still_shows_its_whole_answer_and_a_parse_failure_is_no_failure_of_the_call(gate):
    brain = FakeBrain("old", [reply(run("ls"), say="hi"), "not json at all"])      # ask(system, prompt, attachments, cancel): no on_event
    gate.ask(brain, "s", "Request: list", parse_reply)
    assert gate.ask(brain, "s", "Request: again", parse_reply).problem
    good, bad = gate.brainlog.snapshot()
    assert good.text and good.say == "hi" and good.actions == (("run", "ls"),) and not good.thinking
    assert bad.status == OK and bad.text == "not json at all" and not bad.parsed


def test_the_sink_is_given_only_to_a_brain_that_streams_and_what_ask_returns_does_not_change(gate):
    loud, quiet = StreamBrain("loud", [reply(say="a"), reply(say="a")]), FakeBrain("quiet", [reply(say="a")])
    a, b = gate.ask(loud, "s", "p", parse_reply), gate.ask(quiet, "s", "p", parse_reply)
    assert a.raw == b.raw and a.value == b.value
    loud_call, quiet_call = gate.brainlog.snapshot()
    assert (loud_call.thinking, loud_call.usage, quiet_call.thinking) == (THINK, "5 in, 6 out", "")
    assert TEXT in loud_call.text


def test_json_nested_too_deep_is_an_answer_that_does_not_parse_and_any_other_failure_of_parse_ends_the_call(gate):
    ans = gate.ask(FakeBrain("b", ["[" * 200_000 + "]" * 200_000]), "s", "p", json.loads)         # a parse that lets the RecursionError out
    assert ans.value is None and ans.problem
    with pytest.raises(KeyError):
        gate.ask(FakeBrain("b", ["x"]), "s", "p", lambda raw: {}["missing"])
    deep, odd = gate.brainlog.snapshot()
    assert (deep.status, odd.status) == (OK, FAILED) and odd.error == "'missing'"        # never left "running" for ever


def test_a_call_cancelled_in_the_middle_and_one_that_timed_out_are_marked_and_what_streamed_stays(gate):
    class Hangs:
        name, cost, streams = "hangs", 0.0, True

        def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
            on_event("text", "half an ans")
            raise BrainError("transport: hangs: timed out after 1s")
    with pytest.raises(BrainError):
        gate.ask(Hangs(), "s", "p", parse_reply)
    (call,) = gate.brainlog.snapshot()
    assert call.status == FAILED and call.text == "half an ans" and "timed out" in call.error


# ---- the cockpit -------------------------------------------------------------------------------------------------------------------------
def test_trace_text_reaches_no_prompt_no_event_no_history_no_layer_file(tmp_path):
    brain = StreamBrain("claude", [reply(say="first"), reply(say="second"), reply(say="third")])
    ck, _ = make(tmp_path, brain)
    ck.submit("tell me a story")
    ck.submit("and another")
    ck.submit("and a third")
    assert THINK in dump(ck.gate.brainlog.snapshot()) and TEXT in dump(ck.gate.brainlog.snapshot())       # it is there ...
    assert THINK not in json.dumps(ck.events()) and TEXT not in json.dumps(ck.events())         # ... and in none of these:
    assert all(THINK not in p and TEXT not in p for _, p, _ in brain.calls)                     # the next prompts quote events and recent turns
    assert THINK not in "\n".join(ck.history) and TEXT not in "\n".join(ck.history)
    assert THINK not in json.dumps(ck.telemetry(), default=str)
    ck.close()
    found = [str(p) for p in tmp_path.rglob("*") if p.is_file() and (THINK.encode() in p.read_bytes() or TEXT.encode() in p.read_bytes())]
    assert found == []                                              # no layer file (trace, memory, ui, user-fs), no document, no history file


def test_the_trace_shows_no_secret_of_the_answer_not_in_a_step_either(tmp_path):
    brain = FakeBrain("claude", [])
    ck, rt = make(tmp_path, brain)
    holder = ck.gate.scrub(SECRET)
    brain.replies = [reply(run(f"echo {SECRET}"), say=f"it is {SECRET}")]
    rt.cmds.add("echo")
    assert ck.submit(f"show my token {SECRET}")["ok"]
    assert any(SECRET in (e.get("text") or "") for e in ck.events() if e["type"] == "output")      # the user sees it ...
    (call,) = ck.gate.brainlog.snapshot()
    assert SECRET not in dump([call]) and call.steps and holder in dump([call])                   # ... the trace does not
    assert call.steps[0][0] == "ok" and call.steps[0][1].startswith("echo")


def test_the_steps_of_a_turn_come_from_its_own_events_and_the_call_carries_its_turn(tmp_path):
    brain = FakeBrain("claude", [reply(run("echo one"), run("nosuchcmd"), say="did it"), reply(say="gave up")])
    ck, rt = make(tmp_path, brain)
    rt.cmds.add("echo")
    ck.submit("do it")
    call, repair = ck.gate.brainlog.snapshot()
    assert repair.turn == 1 and repair.say == "gave up"                       # the repair is the same turn's next call
    assert call.turn == ck._turn == 1 and call.label == "turn" and call.say == "did it" and call.actions == (("run", "echo one"), ("run", "nosuchcmd"))
    kinds = [(k, label) for k, label, _ in call.steps]
    assert ("ok", "echo one") in kinds and any(k == "note" and "unknown command" in label for k, label in kinds)
    ck.submit("echo outside any brain call")
    assert len(ck.gate.brainlog.snapshot()[0].steps) == len(call.steps)           # a turn with no brain call adds to nobody's steps


def test_forget_and_clear_empty_the_trace(tmp_path):
    brain = StreamBrain("claude", [reply(say="a"), reply(say="b")])
    ck, _ = make(tmp_path, brain)
    ck.submit("remember my editor is vim")
    ck.submit("tell me something")
    assert ck.gate.brainlog.snapshot()
    ck.submit(":remember my cat is called Felix")
    ck.gate.brainlog.open("claude", "turn", 9, "Request: the cat is called Felix")        # a prompt that quotes it
    assert ck.submit(":forget my cat is called Felix")["ok"] and ck.gate.brainlog.snapshot() == []
    ck.gate.brainlog.open("claude", "turn", 9, "Request: more")
    assert ck.submit(":clear")["ok"] and ck.gate.brainlog.snapshot() == []
    ck.close()


def test_a_nothing_to_forget_line_leaves_the_trace_alone(tmp_path):
    ck, _ = make(tmp_path, FakeBrain("claude", []))
    ck.gate.brainlog.open("claude", "turn", 1, "Request: x")
    ck.submit(":forget nothing like this")
    assert len(ck.gate.brainlog.snapshot()) == 1
    ck.close()


def test_the_trace_is_the_calls_fact_the_app_calls_draws_and_no_typed_line_or_key_name_is_left(tmp_path):
    ck, _ = make(tmp_path)
    ck.gate.brainlog.open("claude", "turn", 1, "Request: x")
    assert [c["brain"] for c in ck.facts.read("calls", False)[0]] == ["claude"]
    assert not ck.submit(":trace")["ok"]
    from tmk import uilayer
    assert "trace" not in uilayer.BUILTINS and uilayer.DEFAULT_KEYS["f4"] == "app:brains" and not any(m.startswith(":trace") for m in C._META)
    ck.close()


def test_a_running_call_is_live_and_a_cancel_ends_it_as_cancelled(tmp_path):
    class Blocks(FakeBrain):
        def ask(self, system, prompt, attachments=(), cancel=None):
            self.asked.set()
            cancel.wait(5)
            raise Cancelled("claude: cancelled")
    brain = Blocks("claude", [])
    ck, _ = make(tmp_path, brain)
    t = threading.Thread(target=lambda: ck.submit("wait for it"))
    t.start()
    assert brain.asked.wait(5)
    assert ck.gate.brainlog.live and ck.gate.brainlog.snapshot()[0].status == "running"
    ck.cancel()
    t.join(10)
    assert not t.is_alive() and not ck.gate.brainlog.live and ck.gate.brainlog.snapshot()[0].status == CANCELLED
    ck.close()


def test_the_prompt_of_a_trace_is_the_hidden_request_with_the_size_of_the_prompt_sent(tmp_path):
    brain = FakeBrain("claude", [reply(say="ok")])
    ck, _ = make(tmp_path, brain)
    ck.submit(f"my password is {SECRET}")
    (call,) = ck.gate.brainlog.snapshot()
    sent = brain.calls[0][1]
    assert call.sent == len(sent) and SECRET in sent and re.fullmatch(r"my password is \[secret-[^\]]+\]", call.asked)


# ---- the steps, and what must never happen to a turn because of them --------------------------------------------------------------------
def test_a_turn_with_no_call_in_the_trace_scrubs_nothing_for_it(tmp_path):
    ck, rt = make(tmp_path, FakeBrain("claude", []))
    rt.cmds.add("echo")
    flagged = []
    ck.gate.scrub = lambda text: flagged.append(text)
    assert ck.submit("echo no brain here")["ok"] and flagged == []
    ck.close()


def test_a_secret_that_the_cut_to_a_line_would_split_is_hidden(tmp_path):
    def talk(ck):
        ck._emit("output", record=False, text="x" * 190 + SECRET + "\n", cmd="")
    ck = hooked(tmp_path, talk)
    assert ck.submit("go")["ok"]
    (call,) = ck.gate.brainlog.snapshot()
    (label, _detail) = ((l, d) for _, l, d in call.steps).__next__()
    assert SECRET not in label and "[secret-" in label                                 # the key sat across the cut at 200 characters
    ck.close()


def test_a_long_secret_in_a_step_is_learned_whole_so_no_later_prompt_shows_the_rest_of_it(tmp_path):
    body = "".join(random.Random(7).choices(string.ascii_letters + string.digits, k=2600))
    key = f"-----BEGIN PRIVATE KEY-----\\n{body}\\n-----END PRIVATE KEY-----"
    ck = hooked(tmp_path, lambda ck: ck._emit("error", record=False, text="failed: " + key))
    assert ck.submit("go")["ok"]
    after = ck.gate.scrub("it said: " + key)
    assert not [i for i in range(len(body) - 12) if body[i:i + 12] in after]
    ck.close()


def test_a_full_vault_shows_the_withheld_marker_in_the_trace(tmp_path):
    def talk(ck):
        real = ck.gate.vault.scrub

        def full(text):
            raise VaultFull
        ck.gate.vault.scrub = full
        ck._emit("output", record=False, text="some output", cmd="echo")
        ck.gate.vault.scrub = real
    ck = hooked(tmp_path, talk)
    assert ck.submit("go")["ok"]
    assert ck.gate.brainlog.snapshot()[0].steps[0][:2] == ("ok", WITHHELD)
    assert not [e for e in ck.events() if "vault is full" in (e.get("text") or "")]
    ck.close()


def test_a_trace_that_breaks_cannot_break_a_turn(tmp_path):
    def talk(ck):
        def boom(*a, **k):
            raise RuntimeError("the trace broke")
        ck.gate.brainlog.step = boom
        ck._emit("error", text="an error")
    ck = hooked(tmp_path, talk)
    assert ck.submit("go")["ok"] and [e["text"] for e in ck.events() if e["type"] == "say"] == ["done"]
    ck.close()


def test_an_event_from_another_thread_is_no_step_of_the_turn(tmp_path):
    class Blocks(FakeBrain):
        def ask(self, system, prompt, attachments=(), cancel=None):
            self.asked.set()
            cancel.wait(5)
            raise Cancelled("claude: cancelled")
    brain = Blocks("claude", [])
    ck, _ = make(tmp_path, brain)
    t = threading.Thread(target=lambda: ck.submit("wait for it"))
    t.start()
    assert brain.asked.wait(5)
    ck._emit("error", text="said from another thread")                    # the idle loop, a window: not the turn's own
    ck.cancel()
    t.join(10)
    assert not t.is_alive() and not [s for s in ck.gate.brainlog.snapshot()[0].steps if "another thread" in s[1]]
    ck.close()


def test_the_trace_file_keeps_no_line_that_holds_a_key_though_a_brain_saw_it(tmp_path):
    """The brain gets the line as it is; trace.tmk is not encrypted, so a turn with a key in it is not recorded."""
    brain = FakeBrain("claude", [reply(say="ok"), reply(say="ok")])
    ck, _ = make(tmp_path, brain)
    ck.submit(f"my key is {SECRET}")
    ck.submit("hello there")
    assert SECRET in brain.calls[0][1]
    assert [r["line"] for r in ck.trace.records()] == ["hello there"] and SECRET not in repr(ck.trace.records())
    ck.close()
