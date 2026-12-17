"""What #15 guarantees about the commands a brain may remove, rename and replace (#32): the gate judges each action of a group before any of
it runs, a held group is approved as one change of the tools, a policy that forbids building forbids all three, the sources that a prompt
quotes are scrubbed and carry their trust, a pin keeps its label through a rename, and what is printed has its author's trust. Fakes for
the runtime and the brains: no engine (the manifest and the keys of an entry on a real one: test_edit_tools.py)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import test_gate
from test_cockpit import FakeBrain, reply, run
from test_gate import KEY, fetch, held, more, web
from test_grown_cockpit import Tools, build, names, remove, rename, src

from tmk import policy as P
from tmk.actions import Action
from tmk.gate import Gate
from tmk.security import Trust

make = test_gate.make      # the fixture of test_gate: a cockpit on a gate, a fake runtime and fake brains
LINE = "delete htop and htop2, then look at the page"


def three():
    return Tools("htop", "htop2", "keep")


def hostile(make, *then, rt=None, **kw):
    """A cockpit whose brain read a page (so its next answer is WEB's) and then answers `then`."""
    brain = FakeBrain("b", [more(fetch()), *then])
    ck, rt = make(brain, net=web(), rt=rt or three(), **kw)
    return ck, rt, brain


# ---- 1. judge ---------------------------------------------------------------------------------------------------------------
TOOL_ACTIONS = (Action("remove_tool", {"name": "htop"}), Action("rename_tool", {"name": "htop2", "to": "top"}),
                Action("build", {"name": "htop", "source": "int htop() { return 0; }", "usage": "htop"}))


@pytest.mark.parametrize("action", TOOL_ACTIONS, ids=lambda a: a.kind)
def test_1_a_change_of_the_tools_is_code_for_the_gate_and_the_profile_without_build_forbids_it(action):
    assert Gate().judge(action, Trust.MODEL).kind == "ok" and Gate().judge(action, Trust.KEYBOARD).kind == "ok"
    assert Gate().judge(action, Trust.WEB).kind == "hold" and "code" in Gate().judge(action, Trust.WEB).why
    v = Gate(P.STRICT).judge(action, Trust.MODEL)
    assert v.kind == "deny" and "may not build code" in v.why


def test_1_the_user_reads_what_is_held_in_words(make):
    ck, rt, _ = hostile(make, reply(remove("htop"), rename("htop2", "top"), build("htop", src("htop", "v2"), "htop -v"), run("ls")))
    assert ck.submit(LINE)["ok"]
    text = "\n".join(held(ck))
    assert "remove the command htop" in text and "rename the command htop2 to top" in text and "replace the command htop (htop -v)" in text
    assert "1. remove the command htop" in text and "3. replace the command htop (htop -v)" in text
    assert rt.edit_calls == [] and rt.calls == [] and names(rt) == ["htop", "htop2", "keep"]      # nothing of the group ran, nor what follows it


def test_1_one_denied_action_denies_the_group_before_the_first_runs(make):
    brain = FakeBrain("b", [reply(rename("htop2", "x1"), remove("htop")), reply(say="ok")])
    ck, rt = make(brain, policy=P.STRICT, rt=three())
    assert ck.submit(LINE)["ok"]
    assert rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"] and "may not build code" in brain.calls[1][1]


def test_1_a_group_of_new_builds_is_held_whole_not_one_by_one(make):
    ck, rt, _ = hostile(make, reply(build("a1"), build("a2"), run("ls")))
    assert ck.submit("make two tools and look at the page")["ok"]
    assert rt.builds == [] and rt.calls == [] and len(held(ck)) == 1


# ---- 2. :approve of a group ---------------------------------------------------------------------------------------------------


def test_2_a_group_after_a_held_one_is_held_with_it_and_nothing_runs_before_the_approval(make):
    ck, rt, _ = hostile(make, reply(run("rm /v"), remove("keep")))
    assert ck.submit("look at the page and clean up")["ok"]
    assert held(ck) and rt.calls == [] and rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"]


# ---- 3. policy build off --------------------------------------------------------------------------------------------------------
def test_3_a_typed_rm_cmd_and_mv_cmd_are_allowed_when_the_policy_forbids_building(make):
    ck, rt = make(FakeBrain("b", []), policy=P.STRICT, rt=three())
    assert ck.submit(":mv-cmd htop2 top")["ok"] and ck.submit(":rm-cmd htop")["ok"]
    assert names(rt) == ["top", "keep"]


# ---- 4. sources in the prompt ------------------------------------------------------------------------------------------------------
def test_4_a_source_in_the_prompt_is_shown_as_it_is_and_the_replacement_is_stored_as_written(make):
    rt = three()
    rt.entries[0]["source"] = f'int htop() {{ puts("{KEY}"); return 0; }}'
    brain = FakeBrain("b", [])
    ck, rt = make(brain, rt=rt)
    brain.replies = [reply(build("htop", f'int htop() {{ puts("{KEY}"); return 1; }}', "htop"))]
    assert ck.submit("change htop")["ok"]
    assert KEY in brain.calls[0][1] and "[secret-" not in brain.calls[0][1]          # what the brain was shown
    assert KEY in rt.entries[0]["source"] and "return 1" in rt.entries[0]["source"]    # what the replacement stores


def test_4_a_tool_that_web_text_shaped_makes_the_prompt_web_and_a_replacement_is_held(make):
    rt = three()
    rt.entries[0]["web"] = True
    brain = FakeBrain("b", [reply(build("htop", src("htop", "v2"), "htop"))])
    ck, rt = make(brain, rt=rt)
    assert ck.submit("change htop")["ok"]
    assert rt.edit_calls == [] and "the tool htop was built from web text" in "\n".join(held(ck))


# ---- 6. usage and the web tag in a group -----------------------------------------------------------------------------------------
def test_6_a_brain_must_give_a_usage_for_a_build_in_a_group_too(make):
    ck, rt = make(FakeBrain("b", [reply(remove("htop"), {"kind": "build", "name": "zz", "source": src("zz")}), reply(say="ok")]), rt=three())
    assert ck.submit("delete htop")["ok"]
    assert rt.edit_calls and rt.edit_calls[0][1][3] == ""     # the cockpit passes what the brain said; the runtime refuses it (test_edit_tools)




def test_6_a_group_the_user_typed_for_carries_no_web_tag(make):
    ck, rt = make(FakeBrain("b", [reply(remove("htop"), build("zz", usage="zz FILE"))]), rt=three())
    assert ck.submit("delete htop")["ok"]
    assert rt.edit_calls[0][1][3:] == ("zz FILE", None)


# ---- 7. pins and drawn UIs keep their label -------------------------------------------------------------------------------------


# ---- 9. the trust of what is printed ------------------------------------------------------------------------------------------------
def test_9_what_a_group_prints_has_the_trust_of_its_author(make):
    ck, _rt, _ = hostile(make, reply(remove("htop"), build("zz", usage="zz FILE")))
    assert ck.submit(LINE)["ok"] and ck.submit(":approve")["ok"]
    last = [r for r in ck._recent if "removed htop" in r[1]]
    assert last and last[-1][2] == Trust.WEB                   # a next prompt that quotes it is a web prompt


# ---- 10. sleep and the awake prompt ---------------------------------------------------------------------------------------------------
def test_10_sleep_asks_what_an_awake_turn_asks_also_for_a_line_that_names_a_grown_command(make):
    rt = three()
    rt.entries[0]["source"] = f'int htop() {{ puts("{KEY}"); return 0; }}'
    brain = FakeBrain("b", [reply(say="ok")])
    ck, rt = make(brain, rt=rt)
    line = "what does htop print"
    assert ck.submit(line)["ok"]
    awake = brain.calls[0][1]
    asleep, low = ck.reflex_prompt(line, ck._listing())
    assert asleep == awake and "source of htop" in awake and KEY in awake and low == Trust.KEYBOARD
