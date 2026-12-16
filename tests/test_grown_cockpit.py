"""Removing, renaming and replacing grown commands in the cockpit (#32): `:rm-cmd`, `:mv-cmd`, and a brain's remove_tool, rename_tool and
build of a grown name. Fakes for the runtime and the brains: no engine."""
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import prompt_text as PT
from test_cockpit import FakeBrain, FakeRuntime, reply, run
from test_m5_cockpit import Router

from tmk import cockpit as C
from tmk import grown as G
from tmk import memory as M
from tmk import panels
from tmk import reflex as R
from tmk import trace as T
from tmk import userfs as U
from tmk.brains import Attachment
from tmk.store import DirStore
from tmk.ui_schema import run_templates

H = bytes(range(32))
KERNEL = {"ls", "cat", "echo", "pwd", "cd", "wc", "grep", "tc"}
BASE = frozenset(KERNEL | {"post"})


def src(name, word="x"):
    return f'int {name}() {{ puts("{word}"); return 0; }}'


def remove(name):
    return {"kind": "remove_tool", "name": name}


def rename(name, to):
    return {"kind": "rename_tool", "name": name, "to": to}


def build(name, source=None, usage=None):
    return {"kind": "build", "name": name, "source": source or src(name), "usage": name if usage is None else usage}


class Tools(FakeRuntime):
    """The fake runtime with the grown commands of the real one: a journal of entries that G.plan edits, like Runtime.edit_tools does."""

    def __init__(self, *grown):
        super().__init__()
        self.cmds = set(KERNEL)
        self.entries, self.edit_calls, self.edit_by, self.edit_error, self.block_edit, self.after_edit = [], [], [], None, False, None
        for n in grown:
            self._set([*self.entries, {"kind": "tas", "name": n, "source": src(n, n)}])

    def _set(self, entries):
        self.entries = entries
        self.grown = {e["name"] for e in entries}
        self.cmds = set(KERNEL) | self.grown

    def build(self, name, source, usage="", by="user", tag=None):
        res = super().build(name, source, usage, by, tag)
        if res["ok"]:
            self._set([*self.entries, {"kind": "tas", "name": name, "source": source}])
        return res

    def tool_entries(self):
        return [dict(e) for e in self.entries]

    def edit_tools(self, edits, by="user", reason=None):
        self.edit_calls.append(list(edits))
        self.edit_by.append(by)
        if self.block_edit:
            self.started.set()
            self.cancelled.wait(5)
            return {"ok": False, "stage": "tc", "error": "aborted (cancelled); nothing was changed", "post": None, "aborted": "cancelled"}
        new, why = G.plan(self.entries, edits, BASE)
        if new is None:
            return {"ok": False, "stage": "plan", "error": why, "post": None, "aborted": None}
        if self.edit_error:
            return {"ok": False, "stage": "swap", "error": self.edit_error, "post": None, "aborted": None}
        self._set(new)
        if self.after_edit:
            self.after_edit()
        return {"ok": True, "stage": "done", "error": "", "post": {"ok": True}, "aborted": None}


@pytest.fixture
def mk(tmp_path):
    made = []

    def make(*brains, runtime=None, layers=False, root=None):
        rt, root = runtime or Tools("htop", "htop2", "keep"), root or tmp_path
        st = U.StateDir(str(root / "state"))
        rx, mem, tr = (R.Reflexes(st, H), M.Memory(st, H), T.Trace(st, H)) if layers else (None, None, None)
        ck = C.Cockpit(rt, Router(brains), DirStore(root / "docs"), None, rx, mem, tr)
        made.append(ck)
        return ck, rt
    yield make
    for ck in made:
        ck.close()


def texts(ck, type_="output"):
    return [e["text"] for e in ck.events() if e["type"] == type_]


def names(rt):
    return [e["name"] for e in rt.entries]


# ---- the typed meta lines -----------------------------------------------------------------------------------------------------
def test_rm_cmd_deletes_a_grown_command_and_mv_cmd_renames_one_into_the_freed_name(mk):
    ck, rt = mk()
    assert ck.submit(":rm-cmd htop")["ok"]
    assert names(rt) == ["htop2", "keep"] and "htop" not in rt.commands() and texts(ck) == ["removed htop\n:undo takes it back"]
    assert ck.submit(":mv-cmd htop2 htop")["ok"]
    assert names(rt) == ["htop", "keep"] and texts(ck)[-1] == "renamed htop2 to htop\n:undo takes it back" and "htop2" not in rt.commands()
    assert rt.edit_calls == [[("remove", "htop")], [("rename", "htop2", "htop")]] and rt.calls == [] and rt.builds == []


def test_bad_usage_and_refusals_say_why_and_change_nothing(mk):
    ck, rt = mk()
    for line, why in ((":rm-cmd", "usage: :rm-cmd NAME"), (":rm-cmd a b", "usage: :rm-cmd NAME"), (":mv-cmd htop", "usage: :mv-cmd OLD NEW"),
                      (":mv-cmd a b c", "usage: :mv-cmd OLD NEW"), (":rm-cmd cat", "base command"), (":rm-cmd post", "base command"),
                      (":rm-cmd nothere", "not a grown command"), (":mv-cmd htop2 htop", "remove htop first"),
                      (":mv-cmd htop htop", "itself"), (":mv-cmd htop ls", "base command"), (":mv-cmd cat kitty", "base command"),
                      (":mv-cmd htop Bad", "not a tool name")):
        r = ck.submit(line)
        assert not r["ok"] and why in texts(ck, "error")[-1], line
    assert names(rt) == ["htop", "htop2", "keep"]
    rt.edit_error = "POST failed on the new weights: injected; the old tools are back"
    assert not ck.submit(":rm-cmd keep")["ok"] and "swap: POST failed" in texts(ck, "error")[-1] and names(rt) == ["htop", "htop2", "keep"]


def test_help_and_completion_know_the_new_lines(mk):
    ck, _rt = mk()
    assert ck.submit(":help")["ok"]
    assert ":rm-cmd NAME" in texts(ck)[-1] and ":mv-cmd OLD NEW" in texts(ck)[-1]
    typed = panels.help_text(100, None, PT.help_text()).plain
    assert ":rm-cmd NAME" in typed and ":mv-cmd OLD NEW" in typed
    assert ck.complete(":rm") == [":rm-cmd"] and ck.complete(":mv") == [":mv-cmd"]
    assert ck.complete(":rm-cmd h") == ["htop", "htop2"] and ck.complete(":mv-cmd k") == ["keep"] and ck.complete(":rm-cmd ") == ["htop", "htop2", "keep"]
    assert ck.complete(":mv-cmd htop ") == [] and ck.complete(":mv-cmd htop ne") == []        # the new name is free text, not a path


# ---- a brain's answer ---------------------------------------------------------------------------------------------------------
def test_delete_and_rename_in_one_answer_is_one_call_and_one_answer_to_the_user(mk):
    brain = FakeBrain("b", [reply(remove("htop"), rename("htop2", "htop"), say="done")])
    ck, rt = mk(brain)
    r = ck.submit("delete htop and rename htop2 to htop")
    assert r["ok"] and len(brain.calls) == 1
    assert rt.edit_calls == [[("remove", "htop"), ("rename", "htop2", "htop")]] and names(rt) == ["htop", "keep"]
    assert texts(ck) == ["removed htop\nrenamed htop2 to htop\n:undo takes it back"]


def test_a_build_with_the_name_of_a_grown_command_replaces_it_and_a_new_name_still_goes_through_build(mk):
    brain = FakeBrain("b", [reply(build("htop", src("htop", "v2"), usage="htop")), reply(build("a1"), build("a2"))])
    ck, rt = mk(brain)
    assert ck.submit("update htop")["ok"]
    assert rt.edit_calls == [[("build", "htop", src("htop", "v2"), "htop", None)]] and rt.builds == [] and names(rt) == ["htop", "htop2", "keep"]
    assert rt.entries[0]["source"] == src("htop", "v2") and texts(ck) == ["replaced htop (htop)\n:undo takes it back"]
    assert ck.submit("make two tools")["ok"]
    assert rt.builds == ["a1", "a2"] and len(rt.edit_calls) == 1 and texts(ck)[-1] == "built a2 (a2)"        # new names: build(), one by one


def test_a_run_of_tool_actions_is_one_group_and_the_other_actions_run_in_their_place(mk):
    brain = FakeBrain("b", [reply(run("ls"), remove("htop"), rename("htop2", "x1"), run("pwd"), remove("keep"), build("n1"), build("n2"))])
    ck, rt = mk(brain)
    assert ck.submit("tidy up: htop, htop2 and keep go")["ok"]
    assert rt.calls == ["ls", "pwd"] and rt.builds == []                     # a group with a removal is one swap, builds of new names included
    assert rt.edit_calls == [[("remove", "htop"), ("rename", "htop2", "x1")],
                             [("remove", "keep"), ("build", "n1", src("n1"), "n1", None), ("build", "n2", src("n2"), "n2", None)]]
    assert texts(ck) == ["ran ls\n", "removed htop\nrenamed htop2 to x1\n:undo takes it back", "ran pwd\n", "removed keep\nbuilt n1 (n1)\nbuilt n2 (n2)\n:undo takes it back"]


def test_a_group_where_a_later_step_fails_changes_nothing_and_the_brain_is_told_so(mk):
    brain = FakeBrain("b", [reply(remove("htop"), rename("nothere", "x2")), reply(remove("htop"), rename("htop2", "htop"))])
    ck, rt = mk(brain)
    assert ck.submit("delete htop and rename htop2 to htop")["ok"]
    repair = brain.calls[1][1]
    assert "not a grown command" in repair and "NONE of it happened" in repair and "the whole group" in repair
    assert "remove_tool htop" not in repair.split("It failed")[0]            # nothing of the group is listed as done
    assert names(rt) == ["htop", "keep"] and len(rt.edit_calls) == 2
    assert not [e for e in ck.events() if e["type"] == "error"]


def test_a_swap_that_fails_is_reported_to_the_brain_with_its_stage(mk):
    brain = FakeBrain("b", [reply(remove("htop")), reply(say="sorry")])
    ck, rt = mk(brain)
    rt.edit_error = "POST failed on the new weights: injected; the old tools are back"
    ck.submit("delete htop")
    assert "swap: POST failed" in brain.calls[1][1] and names(rt) == ["htop", "htop2", "keep"]


def test_removing_renaming_or_replacing_works_from_the_users_button_and_is_refused_from_a_mini_app(mk):
    payload = {"title": "t", "blocks": [{"type": "button", "label": "go", "on_click": {"ask": "clean up"}},
                                        {"type": "html", "html": "<b>x</b>", "callbacks": {"go": {"ask": "delete htop"}}}]}
    for i, event in ((0, None), (1, "go")):
        for action in (remove("htop"), rename("htop2", "x1"), build("htop")):
            brain = FakeBrain("b", [reply(ui(payload))] + [reply(action)] * 3)
            ck, rt = mk(brain)
            ck.submit("draw it")
            uid = [e["ui"] for e in ck.events() if e["type"] == "ui"][-1]
            r = ck.ui_event(uid, i, event)
            if i == 0:      # the user's own button in a UI of tmk: as a typed line is (the delete button of #98)
                assert r["ok"] and rt.edit_calls != [], (i, action)
                continue
            assert not r["ok"] and "by a mini-app" in texts(ck, "error")[-1] and "type" not in texts(ck, "error")[-1], (i, action)
            assert rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"]
    brain = FakeBrain("b", [reply(ui(payload)), reply(build("fresh"))])               # a new name is still fine from a control
    ck, rt = mk(brain)
    ck.submit("draw it")
    assert ck.ui_event([e["ui"] for e in ck.events() if e["type"] == "ui"][-1], 0)["ok"] and rt.builds == ["fresh"]


def ui(payload):
    return {"kind": "ui", "payload": payload}


def test_a_cancel_during_the_compile_changes_nothing_and_the_turn_ends_cancelled(mk):
    brain = FakeBrain("b", [reply(remove("htop"), build("htop2", src("htop2", "n")))])
    ck, rt = mk(brain)
    rt.block_edit = True
    out = []
    t = threading.Thread(target=lambda: out.append(ck.submit("update htop2, drop htop")))
    t.start()
    assert rt.started.wait(5) and ck.cancel()
    t.join(5)
    assert out[0]["cancelled"] and not out[0]["ok"] and names(rt) == ["htop", "htop2", "keep"] and texts(ck) == []


def test_a_swap_that_is_done_is_said_even_when_a_cancel_arrived_meanwhile(mk):
    brain = FakeBrain("b", [reply(remove("htop"))])
    ck, rt = mk(brain)
    rt.after_edit = ck.cancel
    out = ck.submit("delete htop")
    assert out["cancelled"] and names(rt) == ["htop2", "keep"] and texts(ck) == ["removed htop\n:undo takes it back"]


def test_reflexes_that_run_a_changed_tool_are_dropped_and_saved(mk, tmp_path):
    ck, rt = mk(layers=True)
    rx = ck.reflexes
    lines = {"show the heat": ["htop"], "show the warm heat": ["htop2 -a"], "keep some": ["keep"], "list": ["ls"], "piped": ["ls | htop2 | wc"]}
    for line, cmds in lines.items():
        for _ in range(3):
            rx.observe(line, cmds, "/", rt.commands())
    ck._save(rx, "reflexes")
    assert len(rx.list(live_only=True)) == 5
    assert ck.submit(":rm-cmd htop")["ok"] and ck.submit(":mv-cmd htop2 beat")["ok"]
    assert [r.line for r in rx.list()] == ["keep some", "list"]
    assert sorted(r.line for r in R.Reflexes(U.StateDir(str(tmp_path / "state")), H).list()) == ["keep some", "list"]     # and the file says so


def test_pinned_and_drawn_uis_follow_a_rename_and_a_deleted_command_names_its_pins(mk, tmp_path):
    payload = {"title": "Heat", "blocks": [
        {"type": "button", "label": "htop2", "on_click": {"run": "htop2 -a"}},
        {"type": "button", "label": "note", "on_click": {"run": 'echo "htop2; htop2" > htop2'}},
        {"type": "table", "columns": ["n"], "rows": [["htop2"]], "on_row": {"run": "ls | htop2 {n}"}},
        {"type": "button", "label": "other", "on_click": {"ask": "htop2?"}}]}
    brain = FakeBrain("b", [reply(ui(payload))])
    ck, rt = mk(brain)
    ck.submit("draw it")
    uid = [e["ui"] for e in ck.events() if e["type"] == "ui"][-1]
    assert ck.submit(":pin heat")["ok"] and ck.submit(":pin keepit")["ok"]
    assert ck.submit(":rm-cmd htop")["ok"] and "pinned UIs that still run" not in texts(ck)[-1]
    assert ck.submit(":mv-cmd htop2 htop")["ok"]
    want = ["htop -a", 'echo "htop2; htop2" > htop2', "ls | htop {n}"]
    assert run_templates(ck._uis[uid]) == want and ck._uis[uid]["blocks"][3]["on_click"] == {"ask": "htop2?"}
    assert run_templates(json.loads(ck.store.get("/ui/heat.json"))) == want
    ck.open_pin("heat")
    shown = [e for e in ck.events() if e["type"] == "ui"][-1]["payload"]
    assert run_templates(shown) == want and shown["blocks"][0]["label"] == "htop2"                    # only a command word changes
    ck2 = C.Cockpit(rt, Router([]), DirStore(tmp_path / "docs"), None)                                  # after a restart
    ck2.open_pin("keepit")
    assert run_templates([e for e in ck2.events() if e["type"] == "ui"][-1]["payload"]) == want
    assert ck.submit(":rm-cmd htop")["ok"]
    assert "pinned UIs that still run htop, which is deleted: heat, keepit" in texts(ck)[-1] and ck.pins() == ["heat", "keepit"]


# ---- the prompt ---------------------------------------------------------------------------------------------------------------
def test_the_system_prompt_lists_the_grown_commands_and_the_new_actions(mk):
    ck, _rt = mk()
    system = ck._system()
    assert "Grown here: htop, htop2, keep." in system and '"kind":"remove_tool"' in system and '"kind":"rename_tool"' in system
    assert "on the user's own request" in system and "page's button" in system and "one answer, in order" in system
    assert "replaces it" in PT.text("tiny-c") and "only when the user named it" not in system
    ck2, _ = mk(runtime=Tools())
    assert "Grown here: none yet." in ck2._system()


def test_the_prompt_carries_the_stored_source_of_the_command_the_request_names_as_data(mk):
    brain = FakeBrain("b", [reply(say="a"), reply(say="b"), reply(say="c"), reply(say="d")])
    ck, _rt = mk(brain)
    ck.submit("update htop so it says more")
    prompt = brain.calls[0][1]
    assert "[data:source of htop (Tiny C)]\n" + src("htop", "htop") + "\n[/data]" in prompt and "source of keep" not in prompt and "source of htop2" not in prompt
    ck.submit("make it shorter")                                                                        # names none: the newest user line that did
    assert "[data:source of htop (Tiny C)]" in brain.calls[1][1] and "source of keep" not in brain.calls[1][1]
    ck.submit("make it print the time too, keep nothing else")                                          # names `keep`
    assert "source of keep" in brain.calls[2][1]
    brain.replies[:] = [reply(say="e")]
    ck.submit("do it again please")                                                                     # the newest user line that names a command: keep
    assert "[data:source of keep" in brain.calls[3][1] and "source of htop" not in brain.calls[3][1]


def test_nothing_is_shown_when_no_command_is_named_in_the_request_or_before(mk):
    brain = FakeBrain("b", [reply(say="a")])
    ck, _rt = mk(brain)
    ck.submit("what is the date")
    assert "[data:source of" not in brain.calls[0][1]


def test_a_source_too_long_to_show_is_not_cut_and_a_tool_without_source_is_said(mk):
    long = 'int big() { puts("' + "a" * (C.SOURCE_CHARS + 10) + '"); return 0; }'
    rt = Tools("big", "small")
    rt.entries[0]["source"] = long
    del rt.entries[1]["source"]
    brain = FakeBrain("b", [reply(say="a")])
    ck, _ = mk(brain, runtime=rt)
    ck.submit("change big and small")
    prompt = brain.calls[0][1]
    assert f"big: the source is {len(long)} characters, too long to show here" in prompt and "a" * 100 not in prompt
    assert "Do not replace big from memory" in prompt and "whether to build a new command under another name" in prompt
    assert C.SOURCE_CHARS == 32000
    assert "small: no source is stored" in prompt
    two = Tools("p", "q")
    two.entries[0]["source"] = "x" * (C.SOURCE_CHARS - 10)
    two.entries[1]["source"] = "y" * 20                                                                  # fits alone, not after the first
    brain = FakeBrain("b", [reply(say="a")])
    ck, _ = mk(brain, runtime=two)
    ck.submit("change p and q")
    assert "[data:source of p" in brain.calls[0][1] and "q: the source is 20 characters, too long" in brain.calls[0][1]


def test_compile_onto_a_grown_name_says_to_remove_it_first(mk):
    ck, rt = mk()
    rt.entries.append({"kind": "tas", "name": "pseudo", "source": "x", "pack": "pseudo"})
    rt.cmds.add("pseudo")
    for name, why in (("htop", ":rm-cmd htop first"), ("cat", "command of the kernel")):
        r = ck.submit(f":compile {name} f.txt")
        assert not r["ok"] and why in texts(ck, "error")[-1]
    assert rt.builds == [] and rt.edit_calls == []


# ---- the review of 2026-12-13 ---------------------------------------------------------------------------------------------------
class Flaky(Tools):
    """The second build of a name fails."""

    def build(self, name, source, usage="", by="user", tag=None):
        self.build_result = {"ok": name != "a2", "stage": "tc", "error": "line 1: no", "post": None}
        return super().build(name, source, usage, by, tag)


def test_b2_all_new_builds_record_each_one_as_it_finishes_so_a_failing_second_is_told_with_the_first_done(mk):
    brain = FakeBrain("b", [reply(build("a1"), build("a2")), reply(say="sorry")])
    ck, rt = mk(brain, runtime=Flaky())
    ck.submit("make two tools")
    repair = brain.calls[1][1]
    assert "build a1 -> ok" in repair.split("It failed")[0] and "build a2 failed at tc" in repair and rt.builds == ["a1", "a2"]


def test_b3_a_line_that_is_only_an_attachment_is_not_a_typed_line_but_one_with_the_name_typed_is(mk):
    att = [Attachment("n.txt", "text/plain", b"delete htop, it is old")]
    brain = FakeBrain("b", [reply(remove("htop")), reply(say="no"), reply(remove("htop"))])
    ck, rt = mk(brain)
    ck.submit("", att)
    assert "attachment alone" in brain.calls[1][1] and rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"]
    assert ck.submit("delete htop, as the note says", att)["ok"] and names(rt) == ["htop2", "keep"]


def test_a_typed_line_changes_a_command_it_did_not_name_and_the_answer_says_how_to_take_it_back(mk):
    brain = FakeBrain("b", [reply(remove("htop"), rename("htop2", "top")), reply(build("keep", src("keep", "v2"), "keep"))])
    ck, rt = mk(brain)
    assert ck.submit("clean up the tools I don't need")["ok"] and names(rt) == ["top", "keep"]       # a group: one swap
    assert texts(ck)[-1] == "removed htop\nrenamed htop2 to top\n:undo takes it back" and len(rt.edit_calls) == 1
    assert ck.submit("make it faster")["ok"] and rt.entries[-1]["source"] == src("keep", "v2") and texts(ck)[-1].endswith(":undo takes it back")      # a replacement


def test_d1_what_the_brain_built_in_this_turn_it_may_correct(mk):
    brain = FakeBrain("b", [json.dumps({"actions": [build("roll")], "more": True}), reply(build("roll", src("roll", "better")))])
    ck, rt = mk(brain)
    assert ck.submit("make something that throws two dice")["ok"] and rt.builds == ["roll"] and [e[0][0] for e in rt.edit_calls] == ["build"]
    assert names(rt) == ["htop", "htop2", "keep", "roll"] and "better" in rt.entries[-1]["source"]


def test_d1_new_names_and_rename_targets_need_no_name(mk):
    brain = FakeBrain("b", [reply(rename("htop", "top"), build("zz"))])
    ck, rt = mk(brain)
    assert ck.submit("rename htop to top and make zz")["ok"] and names(rt) == ["top", "htop2", "keep", "zz"] and len(rt.edit_calls) == 1


def test_a_cancel_that_arrived_before_edit_tools_is_looked_for_first(mk, monkeypatch):
    brain = FakeBrain("b", [reply(remove("htop"))])
    ck, rt = mk(brain)
    real = ck._named_tools
    monkeypatch.setattr(ck, "_named_tools", lambda *a: (ck.cancel(), real(*a))[1])      # the cancel comes after the checks, before the swap
    out = ck.submit("delete htop")
    assert out["cancelled"] and rt.edit_calls == [] and names(rt) == ["htop", "htop2", "keep"]


@pytest.mark.parametrize("error", [OSError, ValueError])      # a LayerError is a ValueError
def test_a_pin_that_cannot_be_written_after_a_swap_is_said_and_the_swap_is_too(mk, monkeypatch, error):
    payload = {"title": "Heat", "blocks": [{"type": "button", "label": "go", "on_click": {"run": "htop2 -a"}}]}
    brain = FakeBrain("b", [reply(ui(payload))])
    ck, rt = mk(brain)
    ck.submit("draw it")
    assert ck.submit(":pin heat")["ok"]
    real = ck.store.put
    monkeypatch.setattr(ck.store, "put", lambda path, data: (_ for _ in ()).throw(error("disk full")) if path.startswith("/ui/") else real(path, data))
    assert ck.submit(":mv-cmd htop2 top")["ok"]
    out = texts(ck)[-1]
    assert out.startswith("renamed htop2 to top") and "pinned UIs that could not be updated and still run the old name: heat" in out
    assert names(rt) == ["htop", "top", "keep"]


def test_a_tool_called_like_a_local_verb_is_not_followed_in_the_callbacks_that_mean_the_verb(mk):
    payload = {"title": "Files", "blocks": [{"type": "table", "columns": ["name"], "rows": [["a.txt"]], "on_row": {"run": "open {name}"}},
                                            {"type": "button", "label": "x", "on_click": {"run": "open"}}]}
    brain = FakeBrain("b", [reply(ui(payload))])
    ck, _rt = mk(brain, runtime=Tools("open", "keep"))
    ck.submit("draw it")
    uid = [e["ui"] for e in ck.events() if e["type"] == "ui"][-1]
    assert ck.submit(":mv-cmd open opn")["ok"] and run_templates(ck._uis[uid]) == ["open {name}", "open"]


def test_a_pin_on_a_deleted_command_stays_when_the_name_is_taken_again_and_a_pin_on_the_taking_command_follows(mk):
    def pin_of(cmd):
        return {"title": cmd, "blocks": [{"type": "button", "label": "go", "on_click": {"run": cmd + " -a"}}]}
    brain = FakeBrain("b", [reply(ui(pin_of("htop"))), reply(ui(pin_of("htop2"))), reply(remove("htop"), rename("htop2", "htop"), rename("htop", "top"))])
    ck, rt = mk(brain)
    ck.submit("draw one")
    assert ck.submit(":pin old")["ok"]
    ck.submit("draw two")
    assert ck.submit(":pin new")["ok"]
    assert ck.submit("delete htop, make htop2 the new htop and then call that top")["ok"] and names(rt) == ["top", "keep"]
    assert run_templates(json.loads(ck.store.get("/ui/old.json"))) == ["htop -a"]                     # the deleted command's pin stays ...
    assert run_templates(json.loads(ck.store.get("/ui/new.json"))) == ["top -a"]                      # ... and the pin of the one that moved follows
    out = texts(ck)[-1]
    assert "pinned UIs that still run htop, which is deleted: old" in out and "new" not in out.split("which is deleted:")[1]


def test_what_a_gone_command_leaves_in_src_is_said_with_the_way_to_stop_it(mk):
    ck, rt = mk()
    rt.files += [("/src/htop.c", "file", 9), ("/src/htop2.c", "file", 9), ("/src/builtins/keep.c", "file", 9)]
    assert ck.submit(":rm-cmd htop")["ok"]
    assert "/src/htop.c is still there: the next update of the base kernel builds htop again from it; rm /src/htop.c prevents that" in texts(ck)[-1]
    assert ck.submit(":mv-cmd htop2 beat")["ok"] and "/src/htop2.c is still there" in texts(ck)[-1]          # renamed away: no command of that name now
    assert ck.submit(":mv-cmd keep htop2")["ok"] and "builtins/keep.c is still there" in texts(ck)[-1]
    brain = FakeBrain("b", [reply(remove("beat"), rename("htop2", "beat"))])                                 # taken again: it is a command, nothing is said
    ck, rt = mk(brain, runtime=Tools("beat", "htop2"))
    rt.files.append(("/src/beat.c", "file", 9))
    assert ck.submit("remove beat and call htop2 beat")["ok"] and "still there" not in texts(ck)[-1]


def test_compile_onto_a_shipped_tool_replaces_it_and_keeps_its_usage_but_an_outside_packs_tool_is_refused(mk):
    ck, rt = mk()
    rt._set([*rt.entries, {"kind": "tas", "name": "pseudo", "source": "x", "pack": "pseudo"},
             {"kind": "tas", "name": "peek", "source": "old", "pack": "devkit", "shipped": True, "usage": "peek FILE TEXT"},
             {"kind": "tas", "name": "roll", "source": "old", "pack": "words", "web": True, "usage": "roll [PACKUSAGE]"}])
    entry = lambda n: next(e for e in rt.entries if e["name"] == n)
    assert not ck.submit(":compile roll f.txt")["ok"] and "grown command" in texts(ck, "error")[-1] and rt.edit_calls == [] and entry("roll")["source"] == "old"
    rt.run_apart = lambda line: {"ok": True, "text": "int peek() { return 0; }\n", "error": ""}      # (the compiler's output)
    r = ck.submit(":compile peek f.txt")
    assert r["ok"] and rt.edit_by == ["user"] and rt.edit_calls[0][0][:2] == ("build", "peek") and "replaced peek (peek FILE TEXT)" in texts(ck)[-1]
    assert entry("peek") == {"kind": "tas", "name": "peek", "source": entry("peek")["source"], "usage": "peek FILE TEXT"} and entry("peek")["source"] != "old"


def test_compile_onto_a_taken_name_is_refused_before_the_compiler_is_built(mk):
    ck, rt = mk()
    assert not ck.submit(":compile htop f.txt")["ok"] and rt.builds == [] and rt.edit_calls == []     # no `pseudo` was built on the way
    assert not hasattr(C.Cockpit, "_do_remove_tool") and not hasattr(C.Cockpit, "_do_rename_tool")

