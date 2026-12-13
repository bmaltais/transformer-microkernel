"""The code of #12 (sleep, evolution, the trace, pseudocode) behind the rules of #15: one gate for every brain call, a policy that can switch
building off, web text that cannot shape an installed tool, trust on every new output, layers that describe themselves.
Fakes for the runtime and the brains; no engine except where a test says so."""
import json
import os
import re
import sys
from dataclasses import replace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_cockpit import FakeBrain, reply, run
from test_evo import (
    ABI,
    INCUMBENT,
    ar,  # noqa: F401  (a fixture)
    fenced,
    src,
)
from test_evo import Brain as EvoBrain
from test_m5_cockpit import LINE, Router, Runtime, texts

from tmk import cockpit as C
from tmk import evo as E
from tmk import memory as M
from tmk import policy as P
from tmk import reflex as R
from tmk import trace as T
from tmk import userfs as U
from tmk.brains import Router as BrainRouter
from tmk.gate import Gate
from tmk.security import VaultFull
from tmk.store import DirStore

H = bytes(range(32))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACEHOLDER = re.compile(r"\[secret-[^\]]+\]")
SECRET = "Zq7Rk2" + "Lm9Xv4Tb8Wc3"        # 18 characters: the value of an environment variable the vault knows


class Brain(FakeBrain):
    """A brain that answers the same text every time and says whether it is remote (a policy may forbid those)."""

    def __init__(self, name="b", answer="", remote=True):
        super().__init__(name, [])
        self.answer, self.remote = answer or reply(run("ls")), remote

    def ask(self, system, prompt, attachments=(), cancel=None):
        self.calls.append((system, prompt, tuple(attachments)))
        return self.answer


@pytest.fixture
def mk(tmp_path):
    made = []

    def build(*brains, policy=P.DEV, env=None, runtime=None, evolution=None, router=None):
        rt, root = runtime or Runtime(), tmp_path
        st = U.StateDir(str(root / "state"))
        store = DirStore(root / "docs")
        gate = Gate.for_store(store, policy, env=env or {})
        rt.state = st                                        # the prompt lists the layers of the state dir
        ck = C.Cockpit(rt, router or Router(brains), store, None, R.Reflexes(st, H), M.Memory(st, H), T.Trace(st, H),
                       lambda: (R.Reflexes(st, H), M.Memory(st, H)), evolution, gate=gate)
        made.append(ck)
        return ck, rt
    yield build
    for ck in made:
        ck.close()


def teach(ck, n=2, line=LINE, cmds=("ls",)):
    """The brain answers `line` n times: the reflex layer and the trace hold it."""
    for _ in range(n):
        assert ck.submit(line)["ok"]


# ---- 1. every brain call goes through the gate ---------------------------------------------------------------------------------------------
def test_1_only_the_gate_holds_a_call_of_a_brain():
    """A call of `.ask(` on anything but the gate is a call that skipped the policy, the day's count or the secret check. The proposers of
    evolve.py are another thing (they write code for `--evolve`, which has its own refusal in gate.evolve_refusal)."""
    found = []
    for name in sorted(os.listdir(os.path.join(ROOT, "tmk"))):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(ROOT, "tmk", name), encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                code = line.split("#")[0]
                found += [(name, n, m[1]) for m in re.finditer(r"(\w+)\.ask\(", code) if m[1] != "gate" and not code.lstrip().startswith(("def ", '"""'))]
    assert found == [("gate.py", found[0][1], "brain")], found


def test_1_the_gate_scrubs_the_prompt_puts_the_secret_back_into_the_parsed_answer_and_counts_the_call(tmp_path):
    from tmk.actions import parse_reply
    gate = Gate.for_store(DirStore(tmp_path), P.DEV, env={"MY_TOKEN": SECRET})

    class Echo:
        name, cost = "echo", 0.0
        seen = None

        def ask(self, system, prompt, attachments=(), cancel=None):
            Echo.seen = prompt
            placeholder = re.search(r"\[secret-[^\]]+\]", prompt)[0]
            return json.dumps({"say": "", "actions": [{"kind": "run", "cmd": f'echo "{placeholder}"'}]})   # a quote inside a JSON string
    ans = gate.ask(Echo(), "system", f"my token is {SECRET}", parse_reply)
    assert SECRET not in Echo.seen and ans.value.actions[0].args["cmd"] == f'echo "{SECRET}"' and gate.spend.used() == (1, 0.0)
    assert "[secret-" in ans.raw and SECRET not in ans.raw


def test_1_a_brain_that_the_policy_forbids_or_a_day_that_is_spent_is_never_asked(tmp_path):
    from tmk.actions import parse_reply
    brain = Brain()
    offline = Gate.for_store(DirStore(tmp_path / "a"), P.PROFILES["offline"], env={})
    with pytest.raises(P.Denied, match="local brains"):
        offline.ask(brain, "s", "p", parse_reply)
    spent = Gate.for_store(DirStore(tmp_path / "b"), replace(P.DEV, brain_calls=1), env={})
    spent.ask(brain, "s", "p", parse_reply)
    with pytest.raises(P.Denied):
        spent.ask(brain, "s", "p", parse_reply)
    assert len(brain.calls) == 1


def test_1_sleep_under_a_policy_without_remote_brains_makes_no_call_and_says_nothing_new(mk):
    brain = Brain()
    ck, _ = mk(brain)
    teach(ck)
    calls = len(brain.calls)
    off, _ = mk(Brain("c"), policy=P.PROFILES["offline"])
    off.trace.add("show me files, my editor is vim", "/", ["ls"], "c", True, T.KEYBOARD)
    off.trace.add(LINE, "/", ["ls"], "c", True, T.KEYBOARD)
    assert off.submit(":sleep")["ok"] and texts(off)[-1] == "sleep: nothing learned"
    assert not off.router.brains[0].calls and len(brain.calls) == calls and off._sleeper.work() is False      # its records wait: no pass is due


def test_1_sleep_with_the_days_calls_used_up_ends_quietly(mk):
    brain = Brain()
    ck, _ = mk(brain, policy=replace(P.DEV, brain_calls=2))
    teach(ck)
    assert len(brain.calls) == 2
    assert ck.submit(":sleep")["ok"] and texts(ck)[-1] == "sleep: nothing learned" and len(brain.calls) == 2
    assert ck.reflexes.live() == 0 and len(ck.trace.records()) == 2      # nothing confirmed, nothing dropped


# ---- 11. sleep asks a reflex the way an awake turn does -------------------------------------------------------------------------------------
def test_11_the_question_of_sleep_is_the_awake_prompt_word_for_word_with_the_same_secret_hidden_the_same_way(mk):
    line = f"list the stuff, then think about {SECRET}"
    brain = Brain()
    ck, _ = mk(brain, env={"MY_TOKEN": SECRET})
    ck.memory.tell("my editor is vim")
    assert ck.submit(line)["ok"]                                 # a fact, a folder listing, a secret, no conversation before it
    awake = brain.calls[0][1]
    assert "my editor is vim" in awake and "a.txt" in awake and SECRET not in awake and "[secret-" in awake
    ck.reflexes.observe(line, ["ls"], "/", ck.runtime.commands())      # two answers seen: sleep brings the third; reflex.tmk and trace.tmk are new
    ck.reflexes.save()
    ck.trace.save()
    assert ck.submit(":sleep")["ok"]
    assert len(brain.calls) == 2 and brain.calls[1][1] == awake and brain.calls[1][0] == brain.calls[0][0]
    assert ck.reflexes.live() == 1                               # the same commands: live


def test_11_the_layer_list_of_a_prompt_holds_no_date(mk):
    brain = Brain()
    ck, _ = mk(brain)
    ck.submit(LINE)
    assert "Layers of this system" in brain.calls[0][1] and not re.search(r"\d{4}-\d\d-\d\d", brain.calls[0][1])


def full_vault(text):
    raise VaultFull


def test_11_a_refusal_of_the_gate_is_no_answer_the_reflex_is_neither_confirmed_nor_dropped(mk, monkeypatch):
    brain = Brain()
    ck, _ = mk(brain)
    ck.reflexes.observe(LINE, ["ls"], "/", ck.runtime.commands())
    ck.reflexes.observe(LINE, ["ls"], "/", ck.runtime.commands())
    ck.trace.add(LINE, "/", ["ls"], "b", True, T.KEYBOARD)
    ck.trace.add(LINE, "/", ["ls"], "b", True, T.KEYBOARD)
    ck.gate.policy = replace(ck.gate.policy, remote_brains=False)
    assert ck.submit(":sleep")["ok"] and not brain.calls
    assert [r.line for r in ck.reflexes.list()] == [LINE] and len(ck.trace.records()) == 2
    ck.gate.policy = replace(ck.gate.policy, remote_brains=True)
    monkeypatch.setattr(ck.gate.vault, "scrub", full_vault)
    assert ck.submit(":sleep")["ok"] and not brain.calls and [r.line for r in ck.reflexes.list()] == [LINE]


# ---- 1. the arena of :evolve asks through the gate too ---------------------------------------------------------------------------------------
def evolve(world, gate, *brains, text="lines"):
    world.router = BrainRouter(brains, world.store)
    world.ev = E.Evolution(world.rt, brains, world.router, world.trace, world.state, ABI, lambda: "TINY C", gate)
    return world.ev.run(E.parse_request(text), world.cancel, world.said.append)


def test_1_an_evolution_round_asks_no_remote_brain_under_offline_and_scrubs_what_it_sends(ar, tmp_path):  # noqa: F811
    cheaper = EvoBrain("cheap", fenced(src("3 lines\n", 400)))
    res = evolve(ar, Gate.for_store(DirStore(tmp_path / "o"), P.PROFILES["offline"], env={}), cheaper)
    assert not cheaper.prompts and not res.promoted and "local brains" in res.candidates[0]["why"]
    ar.rt.entries[0]["source"] = INCUMBENT.replace("int tool", f"// the key is {SECRET}\nint tool")          # a source that holds a secret
    gate = Gate.for_store(DirStore(tmp_path / "d"), P.DEV, env={"MY_TOKEN": SECRET})
    evolve(ar, gate, cheaper)
    assert cheaper.prompts and SECRET not in cheaper.prompts[0][1] and "[secret-" in cheaper.prompts[0][1] and gate.spend.used() == (1, 0.0)


def test_1_a_candidate_comes_back_with_its_secret_so_it_builds_as_written(ar, tmp_path):  # noqa: F811
    ar.rt.entries[0]["source"] = INCUMBENT.replace("int tool", f"// the key is {SECRET}\nint tool")
    gate = Gate.for_store(DirStore(tmp_path / "d"), P.DEV, env={"MY_TOKEN": SECRET})

    class Echo(EvoBrain):
        def ask(self, system, prompt, attachments=(), cancel=None):
            self.prompts.append((system, prompt))
            return fenced(src("3 lines\n", 400).replace("int tool", f"// the key is {PLACEHOLDER.search(prompt)[0]}\nint tool"))
    brain = Echo("cheap")
    evolve(ar, gate, brain)
    assert SECRET in ar.w.opened[0].entries[-1]["source"]       # the copy built the source with the value put back
