"""A brain builds, installs, runs and uses its own tools (the owner, 2026-12-15), on the real engine with a scripted brain and a scratch state.

1. `build {name, from, usage}` installs any .tas file, whatever made it, through build's own checks (the verifier is the one of a tc tool: no raw store).
2. A grown tool's trust comes from what it really opens, not from "/".
3. A line that runs tc or any grown tool is retried once at the build budget after a max_tokens abort.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakeRouter, run

from tmk import cockpit as C
from tmk.gate import Gate
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.security import Trust
from tmk.store import DirStore

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tc_tools")
UP = ('int up(int argc, char **argv) { int i, c; for (i = 1; i < argc; i++) puts(argv[i]); '
      'while ((c = getchar()) != -1) putc(c); return 0; }')
HI = 'int hi(int argc, char **argv) { puts("hello"); return 3; }'
HI2 = 'int hi(int argc, char **argv) { puts("hello again"); return 4; }'


def tool(name):
    with open(os.path.join(TOOLS, name + ".c")) as f:
        return f.read()


def more(*actions):
    return json.dumps({"say": "", "actions": list(actions), "more": True})


def reply(*actions):
    return json.dumps({"say": "done", "actions": list(actions)})


def build_from(name, path, usage=None):
    return {"kind": "build", "name": name, "from": path, "usage": usage or name}


def build_c(name, source):
    return {"kind": "build", "name": name, "source": source, "usage": name}


def cockpit(tmp_path, *replies, state=None):
    store = DirStore(tmp_path / "docs")
    brain = FakeBrain("b", list(replies))
    return C.Cockpit(Runtime(str(state or tmp_path / "state")), FakeRouter([brain]), store, None, None, None, gate=Gate.for_store(store, env={})), brain


def outs(ck, since=0):
    return [e["text"] for e in ck.events(since) if e["type"] == "output"]


def errs(ck, since=0):
    return [e["text"] for e in ck.events(since) if e["type"] == "error"]


def last_id(ck):
    ev = ck.events()
    return ev[-1]["id"] if ev else 0


def asm_of(rt, source, name):
    """The assembly tc makes of `source`, as text: what any compiler or code generator would leave in a file."""
    rt.put_files({"/gen.c": source.encode()})
    assert rt.run(f"tc /gen.c -n {name} -o /gen.tas")["text"] == ""
    return rt.run("cat /gen.tas")["text"]


def generator(asm, name="gen"):
    """The Tiny C of a tool that is no compiler: it prints `asm` one line at a time."""
    lines = "\n".join(f'  puts("{ln}");' for ln in asm.splitlines())
    return f"int {name}(int argc, char **argv) {{\n{lines}\n  return 0;\n}}"


def test_the_owners_pipeline_tc_then_a_tool_then_build_from_installs_the_command_and_the_brain_uses_it(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        assert rt.build("cp", tool("cp"))["ok"]                                      # the stand-in for tcpp, tclint and topt: a tool the brain built before
        rt.put_files({"/x.c": UP.encode()})
        brain.replies += [reply(run("tc /x.c -n up -o /x.tas"), run("cp /x.tas /b.tas"), build_from("up", "/b.tas", "up WORDS or lines on stdin"),
                                run("up a b"), run("echo hi | up")),
                          reply(run("up again"))]
        assert ck.submit("build me up")["ok"]
        assert "up" in rt.tools() and not errs(ck)
        shown = outs(ck)
        assert any(t.split() == ["a", "b"] for t in shown), shown
        assert any(t.strip() == "hi" for t in shown), shown                           # stdin reached it, in the same turn
        entry = next(e for e in rt.tool_entries() if e["name"] == "up")
        assert "source" not in entry and entry["asm"].startswith("call F0") and entry["usage"] == "up WORDS or lines on stdin"
        mark = last_id(ck)
        assert ck.submit("again")["ok"] and any(t.strip() == "again" for t in outs(ck, mark))        # and in the next turn
        assert ck.submit("up typed words")["ok"] and any(t.split() == ["typed", "words"] for t in outs(ck, mark))
        assert ck.submit(":undo")["ok"] and "up" not in rt.tools()                   # `:undo` takes it back
    finally:
        ck.close()


def test_a_generator_tool_that_is_no_compiler_makes_a_tas_that_build_from_installs(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        assert rt.build("gen", generator(asm_of(rt, HI, "hi")))["ok"]
        brain.replies += [reply(run("gen > /g.tas"), build_from("hi", "/g.tas", "hi"), run("hi"))]
        assert ck.submit("make hi")["ok"] and not errs(ck)
        assert "hello" in "".join(outs(ck)) and "hi" in rt.tools()
        assert rt.run("hi")["exit"] == 3
    finally:
        ck.close()


def test_a_tas_the_brain_wrote_itself_installs_and_runs(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        brain.replies += [reply(run("echo .tool rc7 > /r.tas"), run("echo i32.const 7 >> /r.tas"), run("echo return >> /r.tas"),
                                build_from("rc7", "/r.tas", "rc7"), run("rc7"))]
        assert ck.submit("make rc7")["ok"] and not errs(ck)
        assert "rc7" in ck.runtime.tools() and ck.runtime.run("rc7")["exit"] == 7
    finally:
        ck.close()


def test_a_later_build_from_replaces_an_earlier_one_of_the_same_name_and_undo_brings_the_first_back(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        rt.put_files({"/one.tas": asm_of(rt, HI, "hi").encode(), "/two.tas": asm_of(rt, HI2, "hi").encode()})
        brain.replies += [reply(build_from("hi", "/one.tas")), reply(build_from("hi", "/two.tas"))]
        assert ck.submit("one")["ok"] and rt.run("hi")["text"].strip() == "hello"
        assert ck.submit("two")["ok"] and not errs(ck)
        assert rt.run("hi")["text"].strip() == "hello again" and sum(e["name"] == "hi" for e in rt.tool_entries()) == 1
        assert ck.submit(":undo")["ok"] and rt.run("hi")["text"].strip() == "hello"
    finally:
        ck.close()


def test_a_tas_with_a_raw_store_is_refused_when_built_this_way_and_nothing_is_installed(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        rt.put_files({"/s.tas": b".tool st\ni32.const 4096\ni32.const 1\ni32.store 0\ni32.const 0\nreturn\n"})
        brain.replies += [reply(build_from("st", "/s.tas")), reply(run("echo ok"))]
        ck.submit("make st")
        said = [e["text"] for e in ck.events() if e["type"] == "status"]
        assert "st" not in rt.tools() and any("raw i32.store at 2 is not allowed" in t for t in said), said
        assert rt.run("tas /s.tas")["text"].startswith("TMKS1 st")                    # the person's typed `tas` of the same file is still theirs
    finally:
        ck.close()


def test_a_tas_file_that_is_from_the_web_holds_the_build_until_approved_and_the_tool_is_web(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        rt.put_files({"/w.tas": b".tool rc7\ni32.const 7\nreturn\n"})
        ck.gate.labels.mark("/w.tas", Trust.WEB)
        brain.replies += [reply(build_from("rc7", "/w.tas", "rc7"))]
        assert ck.submit("make rc7")["ok"]
        assert "rc7" not in rt.tools() and any(e.get("cmd") == "held" for e in ck.events())
        assert ck.submit(":approve")["ok"] and "rc7" in rt.tools()
        assert next(e for e in rt.tool_entries() if e["name"] == "rc7").get("web") is True
    finally:
        ck.close()


def test_the_action_takes_a_plain_path_in_place_of_the_source_and_never_both():
    from tmk.actions import ActionError, validate
    a = validate({"kind": "build", "name": "up", "from": "/b.tas", "usage": "up X"})
    assert a.args == {"name": "up", "from": "/b.tas", "usage": "up X"}
    for bad in ({"kind": "build", "name": "up", "from": "/b.tas", "source": "int up() { return 0; }"}, {"kind": "build", "name": "up", "from": "/a b.tas"},
                {"kind": "build", "name": "up", "from": "/b.tas; rm /x"}, {"kind": "build", "name": "up", "from": ""}):
        with pytest.raises(ActionError):
            validate(bad)


def test_a_journal_entry_of_assembly_is_a_tool_without_raw_stores_like_one_of_tiny_c():
    from tmk.tas import typed
    assert typed({}) and typed({"usage": "x"}) and not typed({"source": "int a() {}"}) and not typed({"asm": ".tool a"})


def test_the_gate_holds_a_build_from_to_the_read_scope_and_the_deny_points_to_it(tmp_path):
    import dataclasses

    from tmk import policy as P
    from tmk.actions import Action
    gate = Gate(dataclasses.replace(P.DEV, read=("/home",)))
    inside = gate.judge(Action("build", {"name": "up", "from": "/home/b.tas", "usage": "up"}), Trust.MODEL)
    outside = gate.judge(Action("build", {"name": "up", "from": "/etc/b.tas", "usage": "up"}), Trust.MODEL)
    assert inside.kind == "ok" and outside.kind == "deny" and "outside /home" in outside.why
    splice = Gate().judge(Action("run", {"cmd": "tas /b.tas"}), Trust.MODEL)
    assert splice.kind == "deny" and "from, usage" in splice.why and "for a brain" not in splice.why
    assert "/home/b.tas" in Gate.describe(Action("build", {"name": "up", "from": "/home/b.tas", "usage": "up"}))
