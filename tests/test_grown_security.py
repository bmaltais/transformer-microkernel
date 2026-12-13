"""What #15 guarantees about the commands a brain may remove, rename and replace (#32): the gate judges each action of a group before any of
it runs, a held group is approved as one change of the tools, a policy that forbids building forbids all three, the sources that a prompt
quotes are scrubbed and carry their trust, a pin keeps its label through a rename, and what is printed has its author's trust. Fakes for
the runtime and the brains: no engine (the manifest and the keys of an entry on a real one: test_edit_tools.py)."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import test_gate
from test_cockpit import FakeBrain, reply, run
from test_gate import KEY, fetch, held, more, web
from test_grown_cockpit import Tools, build, names, remove, rename, src, texts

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
def test_2_approve_makes_the_held_group_one_call_as_the_brain_would_have(make):
    ck, rt, _ = hostile(make, reply(remove("htop"), rename("htop2", "top"), build("zz", usage="zz FILE")))
    assert ck.submit(LINE)["ok"] and rt.edit_calls == []
    assert ck.submit(":approve")["ok"]                      # the line is ":approve": it names no command, what was held did
    assert len(rt.edit_calls) == 1 and rt.edit_by == ["brain:b"] and rt.builds == []
    assert [e[0] for e in rt.edit_calls[0]] == ["remove", "rename", "build"] and names(rt) == ["top", "keep", "zz"]
    assert "web" in rt.edit_calls[0][2][4]                     # a web text shaped the build: its entry says so


def test_2_a_change_nobody_named_is_refused_when_the_answer_comes_not_held(make):
    ck, rt, brain = hostile(make, reply(remove("keep")), reply(say="ok"))
    assert ck.submit(LINE)["ok"]
    assert held(ck) == [] and "did not name keep" in brain.calls[-1][1] and rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"]
    assert not ck.submit(":approve")["ok"]


def test_2_approve_checks_the_commands_against_what_was_held_and_a_later_typed_line_cannot_stretch_it(make):
    ck, rt, _ = hostile(make, reply(remove("htop")))
    assert ck.submit(LINE)["ok"] and held(ck)
    ck._held_named = frozenset()                            # the line that was held named nothing: the group does not run
    assert not ck.submit(":approve")["ok"] and rt.edit_calls == [] and "did not name htop" in texts(ck, "error")[-1]


def test_f5_4_a_group_that_names_no_command_of_the_user_is_refused_before_anything_before_it_is_held(make):
    """`[run rm /v, remove_tool keep]` after "delete htop": :approve would run the `rm` and only then refuse `keep` as unnamed."""
    ck, rt, brain = hostile(make, reply(run("rm /v"), remove("keep")), reply(say="ok"))
    assert ck.submit("delete htop, then look at the page")["ok"]
    assert not held(ck) and rt.calls == [] and rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"]
    assert "they did not name keep." in brain.calls[-1][1] and not ck.submit(":approve")["ok"]       # nothing waits: no half of it can run


# ---- 3. policy build off --------------------------------------------------------------------------------------------------------
def test_3_a_typed_rm_cmd_and_mv_cmd_are_allowed_when_the_policy_forbids_building(make):
    ck, rt = make(FakeBrain("b", []), policy=P.STRICT, rt=three())
    assert ck.submit(":mv-cmd htop2 top")["ok"] and ck.submit(":rm-cmd htop")["ok"]
    assert names(rt) == ["top", "keep"]


# ---- 4. sources in the prompt ------------------------------------------------------------------------------------------------------
def test_4_a_source_in_the_prompt_is_scrubbed_and_the_brain_gets_its_secret_back_in_the_replacement(make):
    rt = three()
    rt.entries[0]["source"] = f'int htop() {{ puts("{KEY}"); return 0; }}'
    brain = FakeBrain("b", [])
    ck, rt = make(brain, rt=rt)
    ph = ck.gate.scrub(f"key {KEY}").split()[-1]
    brain.replies = [reply(build("htop", f'int htop() {{ puts("{ph}"); return 1; }}', "htop"))]
    assert ck.submit("change htop")["ok"]
    assert KEY not in brain.calls[0][1] and ph in brain.calls[0][1]          # what the brain was shown
    assert KEY in rt.entries[0]["source"] and "return 1" in rt.entries[0]["source"]    # what the replacement stores


def test_4_a_source_is_measured_after_it_is_scrubbed_so_a_secret_does_not_make_it_too_long_to_show(make):
    rt = three()
    rt.entries[0]["source"] = "/* " + "x" * 31934 + f" {KEY} */ int htop() {{ return 0; }}"       # over SOURCE_CHARS with the key, under it without
    brain = FakeBrain("b", [reply(say="ok")])
    ck, rt = make(brain, rt=rt)
    assert ck.submit("what does htop do")["ok"] and "source of htop" in brain.calls[0][1] and "too long" not in brain.calls[0][1]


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


def test_6_the_web_tag_goes_on_what_web_text_shaped_and_the_usage_is_the_name_alone(make):
    ck, rt, _ = hostile(make, reply(remove("htop"), build("zz", usage="zz secret-from-the-page")))
    assert ck.submit(LINE)["ok"] and ck.submit(":approve")["ok"]
    build_edit = rt.edit_calls[0][1]
    assert build_edit[3] == "zz" and build_edit[4] == {"web": True}


def test_6_a_group_the_user_typed_for_carries_no_web_tag(make):
    ck, rt = make(FakeBrain("b", [reply(remove("htop"), build("zz", usage="zz FILE"))]), rt=three())
    assert ck.submit("delete htop")["ok"]
    assert rt.edit_calls[0][1][3:] == ("zz FILE", None)


# ---- 7. pins and drawn UIs keep their label -------------------------------------------------------------------------------------
def test_7_a_pin_that_web_text_drew_is_still_web_after_a_rename_and_a_pin_of_the_user_is_still_theirs(make):
    ck, _rt = make(FakeBrain("b", []), rt=three())
    payload = {"title": "Heat", "blocks": [{"type": "button", "label": "go", "on_click": {"run": "htop2 -a"}}]}
    for pin in ("webby", "mine"):
        ck.store.put(f"/ui/{pin}.json", json.dumps(payload).encode())
    ck.gate.doc_labels.mark("/ui/webby.json", Trust.WEB)
    assert ck.submit(":mv-cmd htop2 top")["ok"]
    for pin in ("webby", "mine"):
        assert "top -a" in ck.store.get(f"/ui/{pin}.json").decode()
    assert ck.gate.doc_trust("/ui/webby.json") == Trust.WEB and ck.gate.doc_trust("/ui/mine.json") == Trust.LOCAL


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
    assert asleep == awake and "source of htop" in awake and KEY not in awake and low == Trust.KEYBOARD
