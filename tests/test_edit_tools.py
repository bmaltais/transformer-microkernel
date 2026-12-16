"""Runtime.edit_tools (#32) on a real engine: grown commands are removed, renamed and replaced by name, in one swap, and a failure at any step
leaves the tools, the weights, the files and the folder as they were. The tests share one Runtime and run in order (about 2 GB each)."""
import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import layers as L
from tmk import manifest as MF
from tmk import runtime as RT
from tmk.evolve import EvolvingShell
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"),
              pytest.mark.xdist_group("swap"), pytest.mark.slow]

OLD = 'int htop() { puts("old"); return 0; }'
# the new htop is written as htop2, with a helper that is called htop: renamed to htop, tc would start the helper unless it is renamed too
NEW = 'int htop() { return 7; }\nint htop2() { puts("new"); puti(htop()); putc(10); return 0; }'
KEEP = 'int keep() { puts("keep"); return 0; }'
V3 = 'int htop() { puts("v3"); return 0; }'


def _files(state, skip=("cache",)):
    out = {}
    for d, dirs, names in os.walk(state):
        dirs[:] = [x for x in dirs if not (d == state and x in skip)]
        for n in names:
            p = os.path.join(d, n)
            out[os.path.relpath(p, state)] = hashlib.sha256(Path(p).read_bytes()).hexdigest()
    return out


def _weights(r):
    return [open(os.path.join(r.state.code_dir, f"microkernel.{e}"), "rb").read() for e in ("txt", "bin")]


def _out(r, line):
    return r.run(line)["text"]


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    return str(tmp_path_factory.mktemp("edit_state"))


@pytest.fixture(scope="module")
def rt(state):
    r = Runtime(state)
    r.run("mkdir /home/u")
    r.run("cd /home/u")
    r.put_files({"/home/u/a.txt": b"hello\n"})
    for name, src in (("htop", OLD), ("htop2", NEW), ("keep", KEEP)):
        assert r.build(name, src)["ok"]
    r._sync()
    yield r
    r.close()


@pytest.fixture(scope="module")
def start(rt):
    return rt.tool_entries()


def _reset(rt, start):
    r = rt.swap_tools(start)
    assert r["ok"], r


def _alive(rt):
    """The session is the one the fixture built: folder, files and tools."""
    assert _out(rt, "pwd") == "/home/u\n" and _out(rt, "cat a.txt") == "hello\n"
    assert _out(rt, "htop") == "old\n" and _out(rt, "htop2") == "new\n7\n" and _out(rt, "keep") == "keep\n"
    assert not os.path.exists(rt.state.marker) and not [n for n in os.listdir(rt.state.cache) if n.startswith("swap-")]


@pytest.fixture
def swaps(monkeypatch):
    """One item for every swap a call makes."""
    n = []
    real = Runtime._swap
    monkeypatch.setattr(Runtime, "_swap", lambda self, *a, **k: n.append(1) or real(self, *a, **k))
    return n


@pytest.fixture
def compiled(monkeypatch):
    """The names of the tools that were compiled."""
    names = []
    real = Runtime._compile
    monkeypatch.setattr(Runtime, "_compile", lambda self, name, source, *a, **k: names.append(name) or real(self, name, source, *a, **k))
    return names


def test_delete_frees_the_name_at_once_and_a_second_swap_is_not_made(rt, start, swaps):
    _alive(rt)
    r = rt.edit_tools([("remove", "htop")])
    assert r["ok"] and r["stage"] == "done" and r["error"] == "" and r["post"]["ok"], r
    assert "htop" not in rt.commands() and rt.tools() == {"htop2", "keep"} and len(swaps) == 1
    assert "command not found" in _out(rt, "htop") and _out(rt, "keep") == "keep\n"
    again = rt.build("htop", V3)                                       # the name is free: a plain build takes it
    assert again["ok"] and _out(rt, "htop") == "v3\n"
    _reset(rt, start)


def test_delete_and_rename_into_the_name_is_one_swap_that_survives_a_reopen_and_the_renamed_source_builds_again(tmp_path, swaps):
    state = str(tmp_path / "s")
    with Runtime(state) as r:
        r.run("mkdir /home/u")
        r.run("cd /home/u")
        r.put_files({"/home/u/a.txt": b"hello\n"})
        assert r.build("htop", OLD)["ok"] and r.build("htop2", NEW)["ok"]
        res = r.edit_tools([("remove", "htop"), ("rename", "htop2", "htop")])
        assert res["ok"], res
        assert len(swaps) == 1 and r.tools() == {"htop"}
        assert _out(r, "htop") == "new\n7\n" and "command not found" in _out(r, "htop2")
        e = r.tool_entries()
        assert [x["name"] for x in e] == ["htop"] and "htop2" not in e[0]["source"]
        assert "int htop_()" in e[0]["source"] and "int main()" in e[0]["source"]   # the helper called like the new name had to give way
        stored = e[0]["source"]
    with Runtime(state) as again:                                      # still right after closing and opening
        assert again.tools() == {"htop"} and _out(again, "htop") == "new\n7\n" and "not found" in _out(again, "htop2")
        assert _out(again, "pwd") == "/home/u\n" and _out(again, "cat a.txt") == "hello\n"
        rebuilt = again.edit_tools([("build", "htop", stored)])        # the stored renamed source compiles to a tool that behaves the same
        assert rebuilt["ok"], rebuilt
        assert _out(again, "htop") == "new\n7\n" and [x["name"] for x in again.tool_entries()] == ["htop"]


def test_a_rebuild_replaces_in_place_and_a_group_of_builds_and_a_rename_compiles_each_tool_once(rt, start, swaps, compiled):
    _reset(rt, start)
    swaps.clear()
    r = rt.edit_tools([("build", "htop", V3)])
    assert r["ok"] and len(swaps) == 1, r
    assert [e["name"] for e in rt.tool_entries()] == ["htop", "htop2", "keep"] and rt.tool_entries()[0]["source"] == V3
    assert _out(rt, "htop") == "v3\n" and _out(rt, "htop2") == "new\n7\n"
    compiled.clear()
    swaps.clear()
    r = rt.edit_tools([("build", "tmp1", 'int tmp1() { puts("t1"); return 0; }'), ("rename", "tmp1", "fresh"),
                       ("build", "gone", 'int gone() { puts("g"); return 0; }'), ("remove", "gone")])
    assert r["ok"] and compiled == ["fresh"] and len(swaps) == 1, (r, compiled)
    assert _out(rt, "fresh") == "t1\n" and "gone" not in rt.tools() and "tmp1" not in rt.tools()
    _reset(rt, start)


def test_a_failing_compile_a_failing_gate_and_a_failing_post_each_change_nothing(rt, start, monkeypatch, swaps):
    _reset(rt, start)
    rt._sync()
    def files():      # history.tmk is compared by its changes: a swap written ahead and dropped leaves no change, but its manifest counts the writes
        return {k: v for k, v in _files(rt.state.path).items() if k != "history.tmk"}, rt.history.changes()
    before, entries, weights = files(), rt.tool_entries(), _weights(rt)

    def unchanged():
        assert rt.tool_entries() == entries and _weights(rt) == weights and files() == before
        _alive(rt)
    swaps.clear()
    bad_c = rt.edit_tools([("remove", "keep"), ("build", "htop", "int htop() { return nothere; }")])      # tc refuses it
    assert not bad_c["ok"] and bad_c["stage"] == "tc" and "htop" in bad_c["error"] and not swaps, bad_c
    unchanged()
    loop = rt.edit_tools([("remove", "keep"), ("build", "newone", "int newone() { while (1) { } return 0; }")])   # the dry run stops it
    assert not loop["ok"] and loop["stage"] == "swap" and "did not end" in loop["error"] and len(swaps) == 1, loop
    unchanged()
    monkeypatch.setattr(EvolvingShell, "run_post", lambda self, sh=None: {"ok": False, "why": "injected", "tokens": 0, "seconds": 0})
    post = rt.edit_tools([("remove", "htop"), ("rename", "htop2", "htop")])                              # POST fails on the new weights
    monkeypatch.undo()
    assert not post["ok"] and post["stage"] == "swap" and "injected" in post["error"] and "old tools are back" in post["error"], post
    unchanged()
    assert rt.edit_tools([("remove", "htop"), ("rename", "htop2", "htop")])["ok"]                        # the same request works without the fault
    assert _out(rt, "htop") == "new\n7\n"
    _reset(rt, start)


def test_names_the_kernel_owns_and_names_that_are_not_grown_are_refused_before_anything_is_compiled(rt, start, swaps, compiled):
    _reset(rt, start)
    swaps.clear()
    compiled.clear()
    for edits in ([("remove", "cat")], [("remove", "post")], [("rename", "cat", "kitty")], [("rename", "htop", "ls")],
                  [("build", "ls", "int ls() { return 0; }")], [("build", "post", "int post() { return 0; }")],
                  [("remove", "nothere")], [("rename", "htop2", "htop")], [("rename", "htop", "htop")],
                  [("build", "fine", "int fine() { return 0; }"), ("remove", "cat")]):
        r = rt.edit_tools(edits)
        assert not r["ok"] and r["stage"] == "plan" and r["error"], edits
    assert not compiled and not swaps
    assert "cat" in rt.commands() and rt.tools() == {"htop", "htop2", "keep"}
    assert not rt.edit_tools([("rename", "htop2", "htop")])["ok"] and "remove htop first" in rt.edit_tools([("rename", "htop2", "htop")])["error"]
    assert rt.build("cat", "int cat() { return 0; }")["stage"] == "name"        # build() on a taken name says to use edit_tools


def _grow_typed(r, name, src, tag=None):
    """A tool the way a user grows one by hand: its source in /src, then typed tc and tas (the journal entry has no source). `tag`: what the
    cockpit adds to the entry of a tas that reads a file from the web."""
    r.put_files({f"/src/{name}.c": src.encode()}, parents=True)
    assert "error" not in _out(r, f"tc /src/{name}.c -n {name} -o /tmp/{name}.s").lower()
    r.run(f"tas /tmp/{name}.s", tag)
    assert name in r.tools(), name


@pytest.mark.parametrize("how", ["new base rom", "kill under the splicing marker"])
def test_a_base_rom_change_keeps_what_edit_tools_removed_replaced_and_renamed(tmp_path, how):
    """B1: refresh_code left out every journal entry that has a /src/NAME.c and rebuild_user_code compiled that file: removed tools came back
    and replaced or renamed ones were lost. An entry with its own source, or a renamed one, wins over /src; the files of /src stay."""
    from tmk import layers as L
    from tmk import userfs as U
    from tmk.kernel import KERNEL_TXT

    state = str(tmp_path / "s")
    rep2 = 'int rep() { puts("rep2"); return 0; }'
    with Runtime(state) as r:
        for name, text in (("htop", OLD), ("foo", 'int foo() { puts("foo"); return 0; }'), ("rep", 'int rep() { puts("rep1"); return 0; }')):
            _grow_typed(r, name, text)
        assert r.build("htop2", NEW)["ok"]
        res = r.edit_tools([("remove", "htop"), ("rename", "htop2", "htop"), ("remove", "foo"), ("build", "rep", rep2)])
        assert res["ok"], res
        assert _out(r, "htop") == "new\n7\n" and _out(r, "rep") == "rep2\n" and "foo" not in r.tools()
        r._sync()
    sd = U.StateDir(state)
    if how == "new base rom":
        L.write_layer(sd.code_path, L.LayerType.USER_CODE, b'{"tools": []}', b"\x11" * 32)   # the Base ROM changed
        assert L.compute_base_abi_hash(KERNEL_TXT) != b"\x11" * 32
    else:
        with open(sd.marker, "w") as f:                                                       # a kill while the files of code/ were replaced
            f.write("splicing\n")
    with Runtime(state) as again:
        assert _out(again, "htop") == "new\n7\n" and _out(again, "rep") == "rep2\n", again.notes
        assert _out(again, "cat /src/foo.c").startswith("int foo()") and _out(again, "cat /src/htop.c").startswith("int htop()")   # never touched
        # a removed tool with nothing of its own in the journal is built again from its file: the answer to the removal says so
        assert _out(again, "foo") == "foo\n" and sorted(e["name"] for e in again.tool_entries()) == ["foo", "htop", "rep"]


@pytest.mark.parametrize("how", ["new base rom", "kill under the splicing marker", "labels damaged"])
def test_f5_3_a_rebuild_from_src_keeps_the_web_tag_and_builds_no_web_file_nobody_built(tmp_path, how):
    """#15 F5: the tools of /src files are built again after a new Base ROM or a cut-off install, outside the cockpit. `evil` was typed by the user
    from a web file (its entry says `web`): it stays web. `never` is a web file nobody built: it is not a live command, and the user is told.
    A clean tool of a clean file stays clean, unless the labels cannot be read: then every file counts as web (fail closed)."""
    from tmk import layers as L
    from tmk import userfs as U
    from tmk.kernel import KERNEL_TXT
    from tmk.security import Labels, Trust
    from tmk.store import DirStore

    state = str(tmp_path / "s")
    with Runtime(state) as r:
        _grow_typed(r, "evil", 'int evil() { puts("evil"); return 0; }', {"web": True})
        _grow_typed(r, "calm", 'int calm() { puts("calm"); return 0; }')
        r.put_files({"/src/never.c": b'int never() { puts("never"); return 0; }'}, parents=True)
        assert [e.get("web") for e in r.tool_entries()] == [True, None]
        r._sync()
    sd = U.StateDir(state)
    labels = Labels(DirStore(os.path.join(state, "cockpit")))
    labels.mark("/src/evil.c", Trust.WEB)
    labels.mark("/src/never.c", Trust.WEB)
    if how == "labels damaged":
        with open(os.path.join(state, "cockpit", "sys", "provenance.json"), "w") as f:
            f.write("{not json")
    if how != "new base rom":
        with open(sd.marker, "w") as f:
            f.write("splicing\n")
    else:
        L.write_layer(sd.code_path, L.LayerType.USER_CODE, b'{"tools": []}', b"\x11" * 32)
        assert L.compute_base_abi_hash(KERNEL_TXT) != b"\x11" * 32
    with Runtime(state) as again:
        by_name = {e["name"]: e for e in again.tool_entries()}
        assert "never" not in again.tools() and any("never" in n and "web" in n for n in again.notes), again.notes
        assert by_name["evil"].get("web") is True and _out(again, "evil") == "evil\n"
        assert bool(by_name["calm"].get("web")) == (how == "labels damaged") and _out(again, "calm") == "calm\n"
        assert _out(again, "cat /src/never.c").startswith("int never()")                                        # the file stays: the user's


def test_build_splices_inside_the_armed_and_cancellable_turns_as_it_did_before_edit_tools(rt, start, monkeypatch):
    """R1: the live splice of build() runs under the per-turn limits and can be cancelled."""
    seen = []
    real = EvolvingShell.splice_frame

    def spy(self, frame, extra=None, by="user"):
        seen.append(rt._cancellable)
        return real(self, frame, extra, by)
    monkeypatch.setattr(EvolvingShell, "splice_frame", spy)
    assert rt.build("spy", 'int spy() { puts("s"); return 0; }')["ok"]
    monkeypatch.undo()
    assert seen == [True]
    _reset(rt, start)


def test_edit_tools_refuses_a_source_that_build_refuses_with_the_same_words(rt, start, swaps):
    """Smaller 8: what check_text refuses (a byte that is not printable ASCII) is one refusal for build() and edit_tools()."""
    _reset(rt, start)
    swaps.clear()
    bad = 'int x() { puts("café"); return 0; }'
    a, b = rt.build("xx", bad), rt.edit_tools([("build", "xx", bad)])
    assert not a["ok"] and not b["ok"] and a["stage"] == b["stage"] == "write" and a["error"] in b["error"] and not swaps, (a, b)
    assert rt.tools() == {"htop", "htop2", "keep"}


def _described(state):
    """(the manifest of user-code.tmk as the file says it now, {tool: usage})."""
    man = MF.describe(L.read_head(state.code_path))
    return man, {c.name: c.example for c in man.capabilities}


def test_the_description_of_the_tools_follows_edit_tools_in_one_step_and_the_keys_of_an_entry_follow_a_rename(rt, start, monkeypatch):
    """#15: user-code.tmk says what is live after the one swap (a removed tool gone, a renamed one with its usage under the new name, a replaced one
    with the new usage), the changelog says who and what; a rename keeps every key of the entry and a replacement none; a failed edit changes nothing."""
    _reset(rt, start)
    marked = [{**e, "usage": f"{e['name']} FILE", "origin": "o", "web": True} if e["name"] == "htop" else e for e in start]
    assert rt.swap_tools(marked)["ok"]
    v3 = 'int htop2() { puts("v3"); return 0; }'
    r = rt.edit_tools([("rename", "htop", "top"), ("remove", "keep"), ("build", "htop2", v3, "htop2 -x", {"web": True})], by="brain:a")
    assert r["ok"], r
    man, usage = _described(rt.state)
    assert usage == {"top": "top FILE", "htop2": "htop2 -x"}
    assert (man.changelog[0].proposed_by, man.changelog[0].reason) == ("brain:a", "renamed the tool htop to top; removed the tool keep; replaced the tool htop2")
    by_name = {e["name"]: e for e in rt.tool_entries()}
    assert {k: by_name["top"][k] for k in ("usage", "origin", "web", "renamed")} == {"usage": "top FILE", "origin": "o", "web": True, "renamed": True}
    assert {k: v for k, v in by_name["htop2"].items() if k not in ("frame", "generation")} == {
        "kind": "tas", "name": "htop2", "source": v3, "usage": "htop2 -x", "web": True}
    assert _out(rt, "top") == "old\n" and _out(rt, "htop2") == "v3\n"
    before = man.encode()
    monkeypatch.setattr(RT, "resplice_live", lambda live: (_ for _ in ()).throw(RuntimeError("boom")))
    assert not rt.edit_tools([("remove", "top")], by="brain:a")["ok"]            # a failed swap: the old tools and their description
    monkeypatch.undo()
    assert _described(rt.state)[0].encode() == before and rt.tools() == {"top", "htop2"}
    again = rt.edit_tools([("build", "htop2", V3, "htop2")])                      # a replacement the web did not shape: no tag, no key of the old entry
    assert again["ok"] and "web" not in {e["name"]: e for e in rt.tool_entries()}["htop2"]
    _reset(rt, start)


def test_a_brain_must_give_a_usage_for_a_build_in_a_group_and_a_bad_tag_or_usage_changes_nothing(rt, start, swaps):
    _reset(rt, start)
    swaps.clear()
    for edit, why in ((("build", "zz", V3.replace("htop", "zz")), "needs a usage"), (("build", "zz", "S", "other FILE"), "starts with the tool's name"),
                      (("build", "zz", "S", "zz", {"usage": 1}), "tag")):
        r = rt.edit_tools([("remove", "keep"), edit], by="brain:a")
        assert not r["ok"] and r["stage"] == "plan" and why in r["error"], (edit, r)
    assert not swaps and rt.tools() == {"htop", "htop2", "keep"}
    assert rt.edit_tools([("build", "zz", 'int zz() { return 0; }')])["ok"]   # the user may leave the usage out: the name alone is recorded
    assert _described(rt.state)[1]["zz"] == "zz"
    _reset(rt, start)
