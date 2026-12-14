"""The calls the OS starts by itself (#82, slice 2): `Policy.self_calls`, the second Spend in /sys/self-spend.json and `Gate.ask(own=True)`.
Fakes only: no brain process, no network, scratch folders."""
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import policy as P
from tmk.actions import parse_reply
from tmk.brains import BrainError
from tmk.gate import Gate
from tmk.store import DirStore

H = bytes(range(32))
REPLY = json.dumps({"say": "", "actions": []})
DAY = 1_800_000_000          # a UTC day


class Brain:
    def __init__(self, name="b", remote=True, fail=None, tokens=None):
        self.name, self.remote, self.cost, self.calls, self.fail, self.tokens = name, remote, 0.0, 0, fail, tokens
        self.streams = tokens is not None

    def ask(self, system, prompt, attachments=(), cancel=None, on_event=None):
        self.calls += 1
        if self.fail:
            raise self.fail
        if self.tokens is not None and on_event:
            on_event("tokens", str(self.tokens))
        return REPLY


def gate(tmp_path, calls=10, clock=lambda: DAY, store=None):
    store = store or DirStore(tmp_path / "docs")
    return Gate(P.replace(P.DEV, self_calls=calls), spend=P.Spend(store, clock), self_spend=P.Spend(store, clock, path=P.SELF_SPEND))


def ask(g, brain, own):
    return g.ask(brain, "system", "prompt", parse_reply, own=own)


# ---- the policy key --------------------------------------------------------------------------------------------------------------------
def test_no_profile_calls_a_remote_brain_by_itself_and_an_old_file_reads_as_none():
    assert [p.self_calls for p in P.PROFILES.values()] == [0, 0, 0] and P.CEILING.self_calls == P.SELF_CALLS_MAX
    assert "self_calls" not in P.DEV.to_dict() and P.Policy.from_body(P.DEV.body()).self_calls == 0
    assert P.effective(P.replace(P.DEV, self_calls=7)).self_calls == 7 and P.effective(P.replace(P.DEV, self_calls=7)).to_dict()["self_calls"] == 7


def test_a_policy_may_only_narrow_the_calls_and_a_wrong_value_is_refused():
    a, b = P.replace(P.DEV, self_calls=5), P.replace(P.DEV, self_calls=9)
    assert a.narrow(b).self_calls == b.narrow(a).self_calls == 5 and P.DEV.narrow(b).self_calls == 0 == b.narrow(P.DEV).self_calls
    assert P.effective(P.replace(P.DEV, self_calls=P.SELF_CALLS_MAX)).self_calls == P.SELF_CALLS_MAX
    for bad in (-1, 1.5, "3", True, P.SELF_CALLS_MAX + 1):
        with pytest.raises(P.PolicyError):
            P.replace(P.DEV, self_calls=bad)
    body = json.loads(P.replace(P.DEV, self_calls=3).body())
    assert body["self_calls"] == 3
    for bad in (-2, 2.5, "x", 10**9):
        with pytest.raises(P.PolicyError):
            P.Policy.from_body(json.dumps({**body, "self_calls": bad}).encode())


def test_a_damaged_policy_stays_strict_and_means_no_self_started_calls(tmp_path):
    P.mount(tmp_path, P.replace(P.DEV, self_calls=5), H)
    assert P.load(tmp_path)[0].self_calls == 5
    path = tmp_path / "policy.tmk"
    path.write_bytes(path.read_bytes()[:-9] + b"damaged!!")
    pol, note = P.load(tmp_path)
    assert pol == P.STRICT and note and pol.self_calls == 0 and P.effective(pol).self_calls == 0


# ---- the count -------------------------------------------------------------------------------------------------------------------------
def test_the_eleventh_call_the_os_makes_by_itself_is_refused_and_a_typed_one_passes(tmp_path):
    g, b = gate(tmp_path), Brain()
    for _ in range(10):
        ask(g, b, own=True)
    with pytest.raises(P.SelfLimit) as e:
        ask(g, b, own=True)
    assert e.value.kind == "over" and "calls a day" in str(e.value) and "$" not in str(e.value) and b.calls == 10
    ask(g, b, own=False)                                              # the user's own line is not counted, nor stopped
    assert b.calls == 11 and g.self_spend.used()[0] == 10 and g.spend.used()[0] == 11     # the general count keeps counting everything
    assert json.loads(g.self_spend.store.get(P.SELF_SPEND))["calls"] == 10


def test_no_remote_call_by_itself_until_the_user_sets_a_number_and_a_local_brain_is_never_limited(tmp_path):
    g, remote, local = gate(tmp_path, calls=0), Brain("r"), Brain("l", remote=False)
    with pytest.raises(P.SelfLimit) as e:
        ask(g, remote, own=True)
    assert e.value.kind == "off" and ":budget 10" in str(e.value) and remote.calls == 0 and g.spend.used() == (0, 0.0)     # refused before the general count too
    for _ in range(30):
        ask(g, local, own=True)
    assert local.calls == 30 and g.self_spend.used() == (0, 0.0)
    g.policy = P.replace(g.policy, self_calls=1)                      # the number set, a pass that goes on sees it at its next call
    ask(g, remote, own=True)
    g.policy = P.replace(g.policy, self_calls=0)                      # and removed again while it runs: its next call is the one refused
    with pytest.raises(P.SelfLimit):
        ask(g, remote, own=True)
    assert remote.calls == 1


def test_a_gate_with_no_count_calls_no_remote_brain_by_itself():
    g = Gate(P.replace(P.DEV, self_calls=10))
    with pytest.raises(P.SelfLimit):
        ask(g, Brain(), own=True)
    ask(g, Brain(remote=False), own=True)


def test_the_count_starts_again_on_the_next_utc_day(tmp_path):
    now = [DAY]
    g, b = gate(tmp_path, calls=2, clock=lambda: now[0]), Brain()
    ask(g, b, own=True), ask(g, b, own=True)
    with pytest.raises(P.SelfLimit):
        ask(g, b, own=True)
    now[0] += 86_400
    ask(g, b, own=True)
    assert g.self_spend.used()[0] == 1 and b.calls == 3


def test_a_kill_between_the_charge_and_the_call_costs_one_call_and_never_gives_one(tmp_path):
    class Killed(BaseException):
        pass
    g = gate(tmp_path, calls=1)
    with pytest.raises(Killed):
        ask(g, Brain(fail=Killed()), own=True)
    again = gate(tmp_path, calls=1, store=g.self_spend.store)         # the next start reads the file
    assert again.self_spend.used()[0] == 1
    b = Brain()
    with pytest.raises(P.SelfLimit):
        ask(again, b, own=True)
    assert b.calls == 0


def test_two_passes_at_once_cannot_make_more_calls_than_the_limit(tmp_path):
    g, b, refused = gate(tmp_path, calls=10), Brain(), []

    def worker():
        for _ in range(8):
            try:
                ask(g, b, own=True)
            except P.SelfLimit:
                refused.append(1)
    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert b.calls == 10 and len(refused) == 38 and g.self_spend.used()[0] == 10


def test_a_damaged_count_counts_as_spent(tmp_path):
    g = gate(tmp_path)
    g.self_spend.store.put(P.SELF_SPEND, b"{nope")
    b = Brain()
    with pytest.raises(P.SelfLimit):
        ask(g, b, own=True)
    assert b.calls == 0 and g.self_spend.store.get(P.SELF_SPEND) == b"{nope"


def test_the_tokens_a_brain_reports_are_added_for_what_the_os_called_by_itself_only(tmp_path):
    g, b = gate(tmp_path), Brain(tokens=4100)
    ask(g, b, own=False)
    assert g.self_spend.used() == (0, 0.0)
    ask(g, b, own=True)
    ask(g, Brain(remote=False, tokens=999), own=True)
    assert g.self_spend.used() == (1, 4100.0)
    with pytest.raises(BrainError):
        ask(g, Brain(fail=BrainError("down"), tokens=5), own=True)
    assert g.self_spend.used() == (2, 4100.0)                         # a call that failed counts as a call, with no tokens
