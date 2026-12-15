"""What the brains used, as numbers (#102): the transports tell them, `Gate.ask` counts them once per call, `tmk.brains` offers them to an app. Fakes only."""
import os
import sys

import pytest
from fake_http import sse
from test_brain_stream import SYSTEM, Sink, brain
from test_cockpit import FakeBrain, reply
from test_desktop import QRuntime
from test_m5_cockpit import Router

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import prompt_text as PT

from tmk import apps as A
from tmk import brains as B
from tmk import cockpit as C
from tmk import desktop as D
from tmk import policy as P
from tmk import userfs as U
from tmk.actions import parse_reply
from tmk.components import ComponentLayer
from tmk.conversation import Conversation
from tmk.gate import Gate
from tmk.store import DirStore
from tmk.style import StyleLayer
from tmk.tokenuse import TokenUse
from tmk.uilayer import UILayer


class Counting(FakeBrain):
    """A brain that streams and tells the sink what its transport would: `told` is a list of (kind, text) to send before it answers."""
    streams = True

    def __init__(self, name, replies, told=()):
        super().__init__(name, replies)
        self.told = list(told)

    def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
        for kind, text in self.told:
            on_event(kind, text)
        return super().ask(system, prompt, attachments, cancel)


@pytest.fixture
def gate(tmp_path):
    return Gate.for_store(DirStore(tmp_path / "docs"), P.DEV, env={})


def ask(gate, brain):
    return gate.ask(brain, "system", "a prompt", parse_reply)


# ---- the count -------------------------------------------------------------------------------------------------------------------------------
def test_totals_brains_and_a_bounded_list_of_recent_calls():
    clock = iter(range(100, 200))
    use = TokenUse(clock=lambda: next(clock), keep=3)
    for brain_name, tin, tout, cost in (("a", 10, 1, 0.5), ("b", 20, 2, None), ("a", 30, 3, 0.25), ("b", 40, 4, None)):
        use.add(brain_name, tin, tout, cost)
    snap = use.snapshot()
    assert (snap["calls"], snap["input"], snap["output"], snap["cost"]) == (4, 100, 10, 0.75)
    assert snap["brains"] == [{"brain": "a", "calls": 2, "input": 40, "output": 4, "cost": 0.75}, {"brain": "b", "calls": 2, "input": 60, "output": 6, "cost": 0.0}]
    assert snap["recent"] == [{"t": 101, "brain": "b", "input": 20, "output": 2, "cost": None}, {"t": 102, "brain": "a", "input": 30, "output": 3, "cost": 0.25},
                              {"t": 103, "brain": "b", "input": 40, "output": 4, "cost": None}]      # the last 3, oldest first; the totals kept them all
    snap["recent"][0]["input"] = 0
    assert use.snapshot()["recent"][0]["input"] == 20      # a copy


def test_the_snapshot_has_the_shape_of_the_sample_of_the_source():
    use = TokenUse()
    use.add("a", 1, 2, 0.1)

    def shape(v):
        return {k: shape(x) for k, x in v.items()} if isinstance(v, dict) else [shape(v[0])] if isinstance(v, list) and v else type(v).__name__ if v is not None else "none"
    assert shape(use.snapshot()) == shape(A.SOURCES["tmk.brains"])


def test_a_call_that_reported_its_figures_is_counted_once_by_the_gate(gate):
    ok = Counting("claude", [reply(say="hi")], [("usage", "5 in, 6 out"), ("tokens", (5, 6, 0.01)), ("tokens", (7, 8, 0.02))])      # a stream may report twice: the last counts
    ask(gate, ok)
    snap = gate.tokens.snapshot()
    assert (snap["calls"], snap["input"], snap["output"], snap["cost"]) == (1, 7, 8, 0.02) and snap["recent"][0]["brain"] == "claude"


def test_a_call_that_failed_after_reporting_still_counts_and_one_that_never_reported_does_not(gate):
    with pytest.raises(B.BrainError):
        ask(gate, Counting("a", [B.BrainError("down")], [("tokens", (3, 0, None))]))
    ask(gate, Counting("b", [reply(say="hi")]))                  # streams, said nothing of tokens
    ask(gate, FakeBrain("c", [reply(say="hi")]))                 # does not stream at all
    snap = gate.tokens.snapshot()
    assert snap["calls"] == 1 and snap["recent"][0]["brain"] == "a" and snap["recent"][0]["cost"] is None


def test_the_brain_trace_keeps_a_phrase_and_the_count_holds_no_text(gate):
    ask(gate, Counting("claude", [reply(say="hi")], [("usage", "12 in, 34 out"), ("tokens", (12, 34, None))]))
    call = gate.brainlog.snapshot()[0]
    assert call.usage == "12 in, 34 out"                         # the trace shows the phrase, as ever
    assert "a prompt" not in repr(gate.tokens.snapshot())        # the count holds numbers, a brain's name and a time


def test_a_figure_that_is_not_a_number_is_left_out():
    sink = Sink()
    B._tell_figures(sink, True, "9", float("nan"))
    B._tell_figures(sink, 5, -1, None)
    assert sink.got == [("usage", "5 in"), ("tokens", (5, None, None))]      # nothing at all of the first


# ---- what the transports tell ----------------------------------------------------------------------------------------------------------------
def tokens_of(sink):
    return [t for k, t in sink.got if k == "tokens"]


def test_claude_input_counts_what_was_read_from_the_cache_and_cost_is_the_call_s_own():
    sink = Sink()
    first = B._tell_usage(sink, {"usage": {"input_tokens": 2, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 100, "output_tokens": 7}, "total_cost_usd": 0.5})
    second = B._tell_usage(sink, {"usage": {"input_tokens": 3, "output_tokens": 4}, "total_cost_usd": 0.75}, spent=first)      # the total of an open process is a sum
    assert (first, second) == (0.5, 0.75) and tokens_of(sink) == [(602, 7, 0.5), (3, 4, 0.25)]
    assert sink.of("usage") == "602 in, 7 out, $0.500" "3 in, 4 out, $0.250"


def test_a_result_with_no_usage_tells_nothing_to_count():
    sink = Sink()
    assert B._tell_usage(sink, {"result": "x"}) is None and tokens_of(sink) == []


def test_the_fake_claude_reports_its_figures_to_the_sink(fake):
    fake.script("the answer")
    sink = Sink()
    assert fake.brain().ask(SYSTEM, "q", on_event=sink) == "the answer"
    assert tokens_of(sink) == [(12, 34, 0.0123)]


def test_an_open_claude_process_tells_each_question_its_own_cost(fake):
    fake.script("one", "two")
    brain_, sink = fake.brain(), Sink()
    talk = Conversation(brain_, SYSTEM)
    talk.ask(SYSTEM, "a", on_event=sink)
    talk.ask(SYSTEM, "b", on_event=sink)
    assert [t[:2] for t in tokens_of(sink)] == [(12, 34), (12, 34)] and tokens_of(sink)[1][2] == 0.0      # the fake's total does not move: nothing more was spent
    talk.close()


def test_an_openai_server_tells_the_figures_of_its_usage_chunk(server):
    server.reply = lambda body: (200, sse("answer", {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}}))
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "answer"
    assert tokens_of(sink) == [(9, 3, None)]


# ---- the source ------------------------------------------------------------------------------------------------------------------------------
def test_an_app_on_tmk_brains_shows_what_a_brain_call_used(tmp_path):
    state = U.StateDir(str(tmp_path / "state"))
    ck = C.Cockpit(QRuntime(), Router([Counting("claude", [reply(say="ok")], [("tokens", (4200, 310, 0.02))])]), DirStore(tmp_path / "docs"))
    now = [1_700_000_000.0]
    desk = D.Desktop(ck, UILayer(state, bytes(range(32))), StyleLayer(state, bytes(range(32))), ComponentLayer(state, bytes(range(32))), clock=lambda: now[0], monotonic=lambda: now[0], thread=False)
    ck.desktop = desk
    desk.subscribe(lambda m: None)      # nothing is read for a desktop that nobody watches
    try:
        desk.ui.put_app("tok", {"title": "Tokens", "data": {"b": "tmk.brains"}, "tick": 1000,
                                "view": [{"type": "text", "text": "=str(b.input) + ' in ' + str(b.output) + ' out, ' + str(len(b.recent)) + ' calls ' + b.brains[0].brain"}]}, "user")
        wid = desk.open("tok")
        assert ck.submit("say ok")["ok"]
        now[0] += 2
        desk.tick_once()
        texts = [b.get("text") for w in desk.snapshot()["windows"] if w["win"] == wid for b in w["frame"]["blocks"]]
        assert texts == ["4200 in 310 out, 1 calls claude"]
    finally:
        ck.close()


# ---- the guide a brain reads -----------------------------------------------------------------------------------------------------------------
def test_the_guide_lists_every_source_with_its_fields_made_from_the_samples():
    guide = PT.app_reference()
    for name in A.SOURCES:
        assert f"\n{name} " in guide
    assert "tmk.stats {turns{local,brain,other,local_pct},series[{t,turn,label:text,tokens,seconds,kind:text,ok:bool,cancelled:bool}]" in guide
    assert "host.procs [[num,text,num,num]]" in guide and "tmk.brains {calls,input,output,cost,brains[{brain:text,calls,input,output,cost}],recent[{t,brain:text,input,output,cost}]}" in guide
    assert "KERNEL's" in guide and "bind tmk.brains" in guide      # the kernel's tokens are not the brain's
