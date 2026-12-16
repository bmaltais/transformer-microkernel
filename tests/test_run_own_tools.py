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


# ---- 2. what a grown tool really opens, not "/" ---------------------------------------------------------------------------------------------------

def held(ck, since=0):
    return [e for e in ck.events(since) if e.get("cmd") == "held"]


def web_state(ck):
    """A tool that reads (`up`, built by the brain on a local turn), and a file from the web that nothing has read."""
    rt = ck.runtime
    assert rt.build("cp", tool("cp"))["ok"]
    rt.put_files({"/dl/page.txt": b"from the web\n", "/mine.txt": b"mine\n"}, parents=True)
    ck.gate.labels.mark("/dl/page.txt", Trust.WEB)


def test_b3_a_web_file_nobody_read_no_longer_holds_the_next_build_of_a_turn_that_ran_a_tool(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        web_state(ck)
        brain.replies += [more(build_c("up", UP), run("up a")), reply(build_c("up2", UP.replace("up", "up2")))]
        assert ck.submit("build two tools")["ok"]
        assert not held(ck) and {"up", "up2"} <= ck.runtime.tools(), [e.get("text") for e in held(ck)]
    finally:
        ck.close()


def test_b3_reading_that_web_file_in_the_tool_does_hold_the_next_build_and_says_which_file(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        web_state(ck)
        brain.replies += [more(run("cp /dl/page.txt /copy.txt")), reply(build_c("up", UP))]
        assert ck.submit("copy it, then build")["ok"]
        assert "up" not in ck.runtime.tools() and held(ck)
        assert "/dl/page.txt" in "\n".join(e["text"] for e in held(ck)) and ck.gate.labels.of("/copy.txt") == Trust.WEB
    finally:
        ck.close()


def test_b4_an_open_window_with_fetched_data_no_longer_holds_a_tool_run_or_the_next_build(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        web_state(ck)
        ck.gate.windows = lambda path: (Trust.WEB, "wx") if path == "/" or path.startswith("/sys") else (Trust.KEYBOARD, "")   # the window of the app wx shows fetched text
        brain.replies += [more(build_c("up", UP), run("up a")), reply(build_c("up2", UP.replace("up", "up2")))]
        assert ck.submit("build two tools")["ok"]
        assert not held(ck) and {"up", "up2"} <= ck.runtime.tools()
        brain.replies += [reply(run("cat /sys/ui/wx"))]      # naming the window in the line is a read of it, as ever
        ck.submit("what does wx show")
        assert ck.gate.read_trust(C.P.line_effects("cat /sys/ui/wx")) == Trust.WEB
    finally:
        ck.close()


def test_b5_a_writer_tool_typed_by_the_person_labels_its_file_web_only_when_it_really_read_the_web_file(tmp_path):
    ck, _brain = cockpit(tmp_path)
    try:
        web_state(ck)
        assert ck.submit("cp /mine.txt /m1.txt")["ok"] and ck.gate.labels.of("/m1.txt") == Trust.LOCAL       # a web file elsewhere is none of its business
        assert ck.submit("cp /dl/page.txt /m2.txt")["ok"] and ck.gate.labels.of("/m2.txt") == Trust.WEB
    finally:
        ck.close()


def test_the_scopes_still_hold_a_grown_tool_to_the_files_it_may_read_for_a_brain(tmp_path):
    import dataclasses

    from tmk import policy as P
    fx = P.line_effects("up x", tools=["up"])
    assert fx.reads == () and fx.opens and fx.used == ("up",)
    narrow = dataclasses.replace(P.DEV, read=("/pub",))
    with pytest.raises(P.Denied):
        P.check_line(narrow, "up x", tools=["up"])
    assert not P.check_line(P.DEV, "up x", tools=["up"]).writes


def test_the_watch_hears_a_file_and_a_listing_that_web_text_made_and_taints_the_line_once(tmp_path):
    from tmk.gate import Watch
    from tmk.security import Labels
    store = DirStore(tmp_path / "w")
    labels, names = Labels(store), Labels(store, "/sys/names.json")
    labels.mark("/dl/page.txt", Trust.WEB)
    names.mark("/d/zq1", Trust.WEB)
    labels.mark("/dl/page.txt", Trust.WEB)
    w = Watch(labels, False, names=names)
    w.read("/mine.txt"), w.read("/e", True)
    assert not w.tainted and not w.web_read
    w.write("/out")
    w.read("/d", True)
    assert w.tainted and w.web_read == "/d" and labels.of("/out") == Trust.WEB      # what it wrote before it read is web too
    w.read("/dl/page.txt")
    assert w.web_read == "/d"


# ---- 3. one retry at the build budget ---------------------------------------------------------------------------------------------------------------
BURN = ('int burn(int argc, char **argv) { int i, n = 0, k = atoi(argv[1]); for (i = 0; i < k; i++) n += i; '
        'puti(n); puts(""); return 0; }')      # about 47 kernel tokens a turn of the loop: 1.2M turns are about 57M tokens, over the 35M a line may use


def test_a_line_that_runs_a_grown_tool_past_the_usual_limit_runs_again_with_the_build_budget_and_says_what_it_used(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        assert ck.runtime.build("burn", BURN, "burn N")["ok"]
        brain.replies += [reply(run("burn 1200000"))]
        assert ck.submit("please run the burn tool for a while")["ok"] and not errs(ck)
        assert any(t.strip() == "-1555105728" for t in outs(ck))      # sum of 0..1199999 in 32 bits, outs(ck)
        said = [e["text"] for e in ck.events() if e["type"] == "status"]
        assert any("ran again with up to 150M" in t and "used 5" in t for t in said), said
        assert ck.submit("burn 1000")["ok"] and not [t for t in [e["text"] for e in ck.events() if e["type"] == "status"][len(said):] if "ran again" in t]
    finally:
        ck.close()


def test_the_retry_is_for_tc_and_tools_only_and_never_when_a_limit_was_set(tmp_path):
    ck, _brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        assert rt.build("burn", BURN, "burn N")["ok"]
        assert rt._retry_room("burn 5") and rt._retry_room("echo a | burn 5") and rt._retry_room("tc /x.c -n x -o /x.tas")
        assert not rt._retry_room("echo burn") and not rt._retry_room("cat /x")      # a builtin that loops is not retried
        rt.turn_max = 10_000_000                                                      # the person or the policy set one
        assert not rt._retry_room("burn 5")
        rt.turn_max = 35_000_000
        assert rt.run("burn 1200000")["aborted"] == "max_tokens"                      # the caller did not say it can take the line twice (:evolve, a quiet read): no second run
        r = rt.run("burn 5000000", before_retry=lambda: None)                         # 235M: past the build budget too
        assert r["aborted"] == "max_tokens" and r["retried"] == 150_000_000 and rt.run("burn 3")["text"].strip() == "3"      # rolled back, and the next line runs
    finally:
        ck.close()


# ---- 4. words ---------------------------------------------------------------------------------------------------------------------------------------
def test_a_click_on_a_button_that_runs_tas_is_refused_and_the_words_point_to_build_from_not_to_a_brain(tmp_path):
    ck, _brain = cockpit(tmp_path)
    try:
        ck.runtime.put_files({"/r.tas": b".tool rc7\ni32.const 7\nreturn\n"})
        ck._emit_ui({"title": "T", "blocks": [{"type": "button", "label": "Go", "on_click": {"run": "tas /r.tas"}}]}, view="t", trust=Trust.LOCAL)
        ui = [e for e in ck.events() if e["type"] == "ui"][-1]["ui"]
        mark = last_id(ck)
        ck.ui_event(ui, 0)
        said = " ".join(errs(ck, mark))
        assert "from, usage" in said and "for a brain" not in said and "rc7" not in ck.runtime.tools(), said
    finally:
        ck.close()


def test_the_shipped_tiny_c_skill_teaches_build_from_for_any_tas_file_and_names_no_tool():
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packs", "skills", "tiny-c", "skill.md")) as f:
        text = f.read()
    line = next(ln for ln in text.splitlines() if '"from"' in ln)
    assert "Any .tas file, from any tool" in line and "run tas" in line and not any(w in line for w in ("topt", "tcpp", "tclint"))


# ---- 5. review fixes ----------------------------------------------------------------------------------------------------------------------------
def test_a_retried_line_serves_its_os_request_and_writes_its_os_file_once(ck):
    """The outbox (/sys/req, /etc/style, skills) is not the VFS: the aborted first run left its writes there, so the rerun must start from an empty one."""
    assert ck.runtime.build("burn", BURN, "burn N")["ok"]
    applied = []
    real = ck._apply_files
    ck._apply_files = lambda wrote: (applied.append(dict(wrote)), real(wrote))[1]
    ck.submit('echo "@run echo hi >> /home/a" > /sys/req; echo x >> /skills/note.md; burn 1200000')
    assert ck.runtime.run("cat /home/a")["text"] == "hi\n"                               # the request was served once
    assert applied and applied[0].get("/skills/note.md") == b"x\n", applied             # and so was the write to the OS file: one `>>`, not two


def test_the_retry_is_only_for_a_caller_that_asks_for_it_and_an_evolve_case_runs_once(tmp_path):
    import threading

    from tmk import evo
    ck, _brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        assert rt.build("burn", BURN, "burn N")["ok"]
        calls = []
        r = rt.run("burn 1200000", before_retry=lambda: calls.append(1))
        assert r["retried"] and r["aborted"] is None and calls == [1]
        r = evo._step(rt, "burn 1200000", threading.Event())                            # a looping candidate of :evolve costs 35M, not 185M
        assert r["aborted"] == "max_tokens" and "retried" not in r
    finally:
        ck.close()


def test_a_tas_that_calls_a_boot_only_extern_is_refused_and_so_is_the_materializer(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        for call, args in (("tmk_wfs_open", "i32.const 0\ni32.const 0\n"), ("tmk_wbuf", "")):
            rt.put_files({f"/{call}.tas": f".tool bad\n{args}call {call}\nreturn\n".encode()})
        brain.replies += [reply(build_from("bad", "/tmk_wfs_open.tas")), reply(build_from("bad", "/tmk_wbuf.tas"))]
        for _ in range(2):
            ck.submit("make bad")
        said = " ".join(e["text"] for e in ck.events() if e["type"] in ("status", "error"))
        assert "bad" not in rt.tools() and "unknown extern tmk_wfs_open" in said and "unknown extern tmk_wbuf" in said, said
        assert rt.run("tas /tmk_wfs_open.tas")["text"].startswith("TMKS1 bad")           # the person's typed tas is theirs, as ever
    finally:
        ck.close()


def test_the_externs_of_a_tool_without_raw_stores_come_from_tcs_own_source():
    from tmk.tas import tc_externs
    ext = tc_externs()
    assert {"tmk_putc", "tmk_puti", "tmk_puts", "tmk_getc", "tmk_open", "tmk_read", "tmk_close", "tmk_strlen", "tmk_strcmp", "tmk_atoi", "tmk_fopen", "tmk_write",
            "tmk_unlink", "tmk_mkdir", "tmk_rename", "tmk_opendir", "tmk_readdir", "tmk_hash", "tmk_ram", "tmk_seek", "tmk_lit", "tmk_p4", "tmk_ix", "tmk_mul",
            "tmk_div", "tmk_mod", "tmk_argc", "tmk_argv"} <= ext
    assert not {"tmk_wfs_open", "tmk_wbuf", "ext_dispatch"} & ext


def test_an_empty_tas_file_is_refused_in_a_sentence_and_the_tool_it_would_replace_stays(tmp_path):
    ck, brain = cockpit(tmp_path)
    try:
        rt = ck.runtime
        assert rt.build("hi", HI, "hi")["ok"]
        rt.put_files({"/e.tas": b""})
        brain.replies += [reply(build_from("hi", "/e.tas")), reply(run("hi"))]
        ck.submit("replace hi")
        said = " ".join(e["text"] for e in ck.events() if e["type"] in ("status", "error"))
        assert "/e.tas is empty" in said and "internal" not in said.lower(), said
        assert rt.run("hi")["text"].strip() == "hello"
    finally:
        ck.close()
