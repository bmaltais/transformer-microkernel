"""Runtime.swap_tools / tool_entries / snapshot and tmk.shadow.Shadow (Milestone 5, section 1): grown tools are replaced and removed,
the way back is byte for byte, a failure or a kill leaves the old tools and every file, and a shadow never touches the live state
dir. Real engines (about 2 GB each); the tests share one Runtime and run in order."""
import copy
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import layers as L
from tmk import manifest as MF
from tmk import policy as P
from tmk import runtime as RT
from tmk import security as SEC
from tmk import shadow as SH
from tmk import userfs as U
from tmk.evolve import EvolvingShell
from tmk.kernel import BUILD, KERNEL_BIN, KERNEL_TXT, ROOT
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.shadow import Shadow

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"),
              pytest.mark.xdist_group("swap")]

V1 = 'int hi() { puts("v1"); return 0; }'
V2 = 'int hi() {\n  int i;\n  for (i = 0; i < 2; i++) puts("v2");\n  return 0;\n}'
KEEP = 'int keep() { puts("keep"); return 0; }'


class Killed(BaseException):
    """A kill -9 at this point: nothing runs after it (the code under test catches Exception only)."""


def _inputs():
    names = ("microkernel.txt", "microkernel.bin", "microkernel.ksyms.json", "microkernel.wasm", "allocation.yaml")
    files = [os.path.join(BUILD, n) for n in names]
    for d, _, fnames in os.walk(os.path.join(ROOT, "kernel")):
        files += [os.path.join(d, n) for n in fnames]
    return {f: (os.stat(f).st_size, os.stat(f).st_mtime_ns) for f in sorted(files)}


@pytest.fixture(scope="module", autouse=True)
def inputs_untouched():
    before = _inputs()
    yield
    assert _inputs() == before, "a Runtime or a shadow wrote to build-out/ or kernel/"


def _files(state, skip=("cache",)):
    """{path: sha256} of every file of a state dir (the cache holds only what an engine can rebuild)."""
    out = {}
    for d, dirs, names in os.walk(state):
        dirs[:] = [x for x in dirs if not (d == state and x in skip)]
        for n in names:
            p = os.path.join(d, n)
            out[os.path.relpath(p, state)] = hashlib.sha256(Path(p).read_bytes()).hexdigest()
    return out


def _kept(rt):
    """Every file of the state dir but history.tmk (its manifest counts the writes of a swap that was written ahead and then dropped), and the
    document of history.tmk: a swap that failed leaves no record."""
    return {k: v for k, v in _files(rt.state.path).items() if k != "history.tmk"}, copy.deepcopy(rt.history.changes()), copy.deepcopy(rt.history._doc["entries"])


def _weights(r):
    return [open(os.path.join(r.state.code_dir, f"microkernel.{e}"), "rb").read() for e in ("txt", "bin")]


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    return str(tmp_path_factory.mktemp("swap_state"))


@pytest.fixture(scope="module")
def rt(state):
    r = Runtime(state)
    yield r
    r.close()


@pytest.fixture(scope="module")
def grown(rt):
    """The live Runtime holds `hi` (v1, tagged) and `keep`; `v2` is another `hi`, built in a shadow (the live one cannot build a name twice)."""
    rt.run("mkdir /home/u")
    rt.run("cd /home/u")
    rt.put_files({"/home/u/a.txt": b"hello\n"})
    with Shadow(rt) as sh:
        s = sh.open()
        r = s.build("hi", V2, tag={"pack": "p2"})
        assert r["ok"], r
        v2 = s.tool_entries()[0]
    assert rt.build("hi", V1, tag={"pack": "p"})["ok"] and rt.build("keep", KEEP)["ok"]
    rt._sync()
    return {"v1": rt.tool_entries(), "v2": v2}


def _reset(rt, grown):
    r = rt.swap_tools(grown["v1"])
    assert r["ok"], r


def _alive(rt, hi="v1\n"):
    """The session is the one the test built: files, cwd and tools."""
    assert rt.run("pwd")["text"] == "/home/u\n" and rt.run("cat a.txt")["text"] == "hello\n"
    assert rt.run("hi")["text"] == hi and rt.run("keep")["text"] == "keep\n"
    assert not os.path.exists(rt.state.marker) and not [n for n in os.listdir(rt.state.cache) if n.startswith("swap-")]


def test_build_keeps_the_source_and_a_tag_and_a_bad_entry_touches_nothing(rt, grown):
    e = {x["name"]: x for x in grown["v1"]}
    assert e["hi"]["source"] == V1 and e["hi"]["pack"] == "p" and e["keep"]["source"] == KEEP and "pack" not in e["keep"]
    assert [x["generation"] for x in grown["v1"]] == [1, 2] and rt.tool_entries() == grown["v1"]
    rt.tool_entries()[0]["name"] = "x"
    assert rt.tool_entries() == grown["v1"]                               # a copy
    assert rt.build("zz", KEEP, tag={"frame": "x"})["stage"] == "tag" and rt.build("zz", KEEP, tag={"a": {1, 2}})["stage"] == "tag"
    before = _files(rt.state.path)
    frame = e["hi"]["frame"]
    wfs_new = {"kind": "text", "name": "t", "text": "x"}
    cases = {
        "twice": [e["hi"], e["hi"]], "reserved": [{**e["hi"], "name": "post"}], "base": [{**e["hi"], "name": "cat"}],
        "kind": [{"kind": "wasm", "name": "q"}], "name": [{**e["hi"], "name": "other"}], "broken": [{**e["hi"], "frame": frame[:40]}],
        "dict": ["hi"], "text": [wfs_new], "tag": [{**e["hi"], "x": {1, 2}}],
    }
    for why, entries in cases.items():
        r = rt.swap_tools(entries)
        assert not r["ok"] and r["error"] and r["post"] is None, (why, r)
        assert _files(rt.state.path) == before, why
    _alive(rt)


def test_snapshot_refuses_a_session_that_cannot_be_synced(rt, grown, tmp_path):
    rt.shell.sh.mounted["errors"].append("injected")
    try:
        with pytest.raises(RuntimeError, match="did not load completely"):
            rt.snapshot(str(tmp_path / "d"))
        assert not os.path.exists(tmp_path / "d") and not rt.swap_tools([])["ok"]
    finally:
        rt.shell.sh.mounted["errors"].clear()
    assert rt.tools() == {"hi", "keep"}


@pytest.mark.slow
def test_a_tool_is_replaced_removed_built_again_and_the_way_back_is_byte_identical(rt, grown):
    _reset(rt, grown)
    txt, binary, entries = *_weights(rt), rt.tool_entries()
    r = rt.swap_tools([grown["v2"], grown["v1"][1]])                       # a different `hi`, `keep` untouched
    assert r["ok"] and r["error"] == "" and r["post"]["ok"] and r["seconds"] > 0, r
    _alive(rt, hi="v2\nv2\n")
    assert rt.tools() == {"hi", "keep"} and [e["name"] for e in rt.tool_entries()] == ["hi", "keep"]
    assert rt.tool_entries()[0]["source"] == V2 and rt.tool_entries()[0]["pack"] == "p2"
    assert rt.state.slot_files("ext_tools.json")                           # the old journal is a rollback slot

    assert rt.swap_tools([grown["v1"][1]])["ok"]                           # `hi` removed
    assert "command not found" in rt.run("hi")["text"] and "hi" not in rt.commands() and rt.tools() == {"keep"}
    assert rt.build("hi", V1)["ok"] and rt.run("hi")["text"] == "v1\n"     # its name is free again
    assert rt.swap_tools([e for e in rt.tool_entries() if e["name"] == "keep"])["ok"] and rt.tools() == {"keep"}

    assert rt.swap_tools(entries)["ok"]                                    # and back
    assert [txt, binary] == _weights(rt) and rt.tool_entries() == entries
    _alive(rt)
    t = rt.swap_tools(entries)                                             # the same set: nothing to do
    assert t["ok"] and t["seconds"] < 0.5 and [txt, binary] == _weights(rt)


@pytest.mark.slow
def test_a_failed_swap_leaves_the_old_files_tools_and_session(rt, grown, monkeypatch):
    _reset(rt, grown)
    rt._sync()
    before, new = _kept(rt), [grown["v2"], grown["v1"][1]]

    monkeypatch.setattr(RT, "resplice_live", lambda live: (_ for _ in ()).throw(RuntimeError("boom")))
    r = rt.swap_tools(new)
    assert not r["ok"] and "boom" in r["error"] and _kept(rt) == before
    monkeypatch.undo()

    monkeypatch.setattr(EvolvingShell, "run_post", lambda self, sh=None: {"ok": False, "why": "injected", "tokens": 0, "seconds": 0})
    r = rt.swap_tools(new)                                                  # POST fails on the new weights
    assert not r["ok"] and "POST failed" in r["error"] and "injected" in r["error"] and "old tools are back" in r["error"], r
    monkeypatch.undo()
    assert _kept(rt) == before
    _alive(rt)

    class Flaky(EvolvingShell):                                             # the engine on the new weights does not start
        starts = 0

        def __init__(self, *a, **k):
            Flaky.starts += 1
            if Flaky.starts == 1:
                raise OSError("engine will not start (injected)")
            super().__init__(*a, **k)
    monkeypatch.setattr(RT, "EvolvingShell", Flaky)
    r = rt.swap_tools(new)
    assert not r["ok"] and "will not start" in r["error"], r
    monkeypatch.undo()
    assert _kept(rt) == before and Flaky.starts == 2
    _alive(rt)
    assert rt.swap_tools(new)["ok"]                                         # the same swap works once the fault is gone
    _alive(rt, hi="v2\nv2\n")
    _reset(rt, grown)


@pytest.mark.slow
def test_a_kill_at_any_step_of_the_install_opens_with_the_old_or_the_new_tools(tmp_path, grown, monkeypatch):
    st = str(tmp_path / "s")
    r = Runtime(st)
    r.put_files({"/a.txt": b"hello\n"})
    assert r.swap_tools(grown["v1"])["ok"]
    code, real = r.state.code_dir, os.replace

    def crash(r):                                                           # what a kill -9 leaves: no engine, no lock, nothing saved
        r._closed = True
        r.shell.sh.kill()
        r._release()

    def kill_before(target):
        def replace(src, dst, *a, **k):
            if dst == os.path.join(code, target):
                raise Killed(target)
            return real(src, dst, *a, **k)
        monkeypatch.setattr(os, "replace", replace)

    for target in ("microkernel.txt", "ext_tools.json"):                    # after the weights, and after the program: the journal still old
        kill_before(target)
        with pytest.raises(Killed):
            r.swap_tools([grown["v2"], grown["v1"][1]])
        monkeypatch.undo()
        assert os.path.exists(r.state.marker)
        crash(r)
        r = Runtime(st)
        assert any("cut off" in n for n in r.notes) and r.tools() == {"hi", "keep"} and r.run("hi")["text"] == "v1\n", r.notes
        assert r.run("cat /a.txt")["text"] == "hello\n" and not os.path.exists(r.state.marker)

    monkeypatch.setattr(Runtime, "_open", lambda self: (_ for _ in ()).throw(Killed("open")))   # everything in place, the engine not yet
    with pytest.raises(Killed):
        r.swap_tools([grown["v2"], grown["v1"][1]])
    monkeypatch.undo()
    crash(r)
    r = Runtime(st)
    assert len(r.notes) == 1 and "change 2 was installed" in r.notes[0]       # the change was written ahead: the next start settles it as done
    assert r.run("hi")["text"] == "v2\nv2\n" and r.run("cat /a.txt")["text"] == "hello\n" and r.tools() == {"hi", "keep"}
    r.close()


@pytest.mark.slow
def test_wfs_entries_pass_through_and_source_and_tag_survive_a_restart_and_a_new_base_rom(tmp_path, grown):
    st = str(tmp_path / "s")
    r = Runtime(st)
    r.put_files({"/pf.txt": b"kept\n"})
    assert r.shell.persist_file("/pf.txt", b"kept\n")["pass"]
    wfs = r.tool_entries()
    assert [e["kind"] for e in wfs] == ["wfs"]
    assert r.swap_tools([*wfs, grown["v2"]])["ok"] and r.tool_entries()[0] == wfs[0]   # a wfs entry stays as it was
    assert r.swap_tools([*wfs])["ok"] and r.tool_entries() == wfs and r.run("cat /pf.txt")["text"] == "kept\n"
    assert not r.swap_tools([{**wfs[0], "data": b"x".hex()}])["ok"]
    assert r.swap_tools([*wfs, grown["v2"]])["ok"]
    entries = r.tool_entries()
    r.close()
    for _ in range(2):
        if _:                                                                # the Base ROM changed: code/ is rebuilt from the journal
            L.write_layer(os.path.join(st, "user-code.tmk"), L.LayerType.USER_CODE, b'{"tools": []}', b"\x11" * 32)
        r = Runtime(st)
        assert r.tool_entries() == entries and r.tool_entries()[1]["source"] == V2 and r.tool_entries()[1]["pack"] == "p2"
        assert r.run("hi")["text"] == "v2\nv2\n" and r.run("cat /pf.txt")["text"] == "kept\n"
        r.close()


@pytest.mark.slow
def test_a_shadow_is_a_copy_in_which_anything_can_be_tried_and_the_live_state_is_never_touched(rt, grown):
    _reset(rt, grown)
    rt._sync()
    live, cache = _files(rt.state.path), rt.state.cache
    with Shadow(rt) as sh:
        a, b = sh.open(), sh.open(turn_max_tokens=1_000_000)
        assert a.state.path != b.state.path and a.state.path.startswith(cache) and b.turn_max == 1_000_000
        assert a.run("pwd")["text"] == "/home/u\n" and a.run("cat a.txt")["text"] == "hello\n" and a.tools() == {"hi", "keep"}
        assert _files(a.state.path, skip=("cache", "slots")).keys() >= {"code/microkernel.bin", "user-fs.tmk", "user-code.tmk", "code/ext_tools.json"}
        a.put_files({"/home/u/only_a.txt": b"a\n"})
        assert "no such file" in b.run("cat only_a.txt")["text"]
        assert a.build("fresh", 'int fresh() { puts("fresh"); return 0; }')["ok"] and "fresh" not in b.tools() and "fresh" not in rt.tools()
        assert a.swap_tools([grown["v2"]])["ok"] and a.run("hi")["text"] == "v2\nv2\n" and "keep" not in a.tools()
        assert b.run("hi")["text"] == "v1\n" and rt.run("hi")["text"] == "v1\n" and rt.tools() == {"hi", "keep"}
        assert not rt.run("cat only_a.txt")["text"].strip().startswith("a")
        with Shadow(rt) as other:                                            # a second Shadow in this process leaves these copies alone
            assert os.path.exists(a.state.path) and other.open().run("hi")["text"] == "v1\n"
        assert os.path.exists(a.state.path) and a.run("pwd")["text"] == "/home/u\n"
    assert not [n for n in os.listdir(cache) if n.startswith("shadow-")]
    assert _files(rt.state.path) == live
    with pytest.raises(ZeroDivisionError), Shadow(rt) as sh:               # an error inside: closed and deleted all the same
        sh.open().build("fresh", 'int fresh() { puts("fresh"); return 0; }')
        raise ZeroDivisionError
    assert not [n for n in os.listdir(cache) if n.startswith("shadow-")] and _files(rt.state.path) == live
    _alive(rt)
    assert json.loads(Path(rt.state.code_dir, "ext_tools.json").read_text()) == grown["v1"]


@pytest.mark.slow
def test_a_swap_whose_last_step_cannot_save_the_old_journal_is_still_a_success(rt, grown, monkeypatch):
    _reset(rt, grown)

    def full(self, path):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(U.StateDir, "rotate", full)
    r = rt.swap_tools([grown["v2"], grown["v1"][1]])
    monkeypatch.undo()
    assert r["ok"] and r["error"] == "" and rt.tool_entries()[0]["source"] == V2
    _alive(rt, hi="v2\nv2\n")
    _reset(rt, grown)


@pytest.mark.slow
def test_a_journal_that_holds_a_name_or_a_path_twice_still_swaps_and_a_new_repeat_is_refused(tmp_path):
    r = Runtime(str(tmp_path / "s"))
    r.put_files({"/pf.txt": b"one\n"})
    assert r.shell.persist_file("/pf.txt", b"one\n")["pass"]               # the later persist of a path overrides
    r.put_files({"/pf.txt": b"two\n"})
    assert r.shell.persist_file("/pf.txt", b"two\n")["pass"]
    assert r.build("hi", V1)["ok"] and r.shell.splice_frame(r.tool_entries()[-1]["frame"], {"source": "again"})["pass"]   # `tas` typed twice
    entries = r.tool_entries()
    assert [(e["kind"], e.get("name") or e["path"]) for e in entries] == [("wfs", "/pf.txt")] * 2 + [("tas", "hi")] * 2
    assert r.build("keep", KEEP)["ok"]
    keep = r.tool_entries()[-1]
    swapped = r.swap_tools(entries)                                          # keep removed, the repeats stay as they are
    assert swapped["ok"], swapped
    assert r.tool_entries() == entries and r.tools() == {"hi"}
    assert r.swap_tools([*entries, keep])["ok"] and r.tools() == {"hi", "keep"}
    assert r.run("hi")["text"] == "v1\n" and r.run("keep")["text"] == "keep\n" and r.run("cat /pf.txt")["text"] == "two\n"
    for more in ([*entries, keep, entries[0]], [*entries, keep, entries[-1]], [*entries, keep, keep]):   # a repeat that is new
        bad = r.swap_tools(more)
        assert not bad["ok"] and "twice" in bad["error"], more
    gone = r.swap_tools([*entries[:3], keep])                                # the dead second `hi` can be dropped: same behaviour
    assert gone["ok"], gone
    assert r.run("hi")["text"] == "v1\n"
    r.close()


@pytest.mark.slow
def test_a_runtime_deletes_the_shadow_copies_a_killed_process_left_and_not_those_of_an_open_shadow(tmp_path):
    st = str(tmp_path / "s")
    Runtime(st).close()
    cache = os.path.join(st, "cache")
    dead, owned = os.path.join(cache, "shadow-killed"), os.path.join(cache, "shadow-owned")
    for d in (dead, owned):
        os.makedirs(d)
        open(os.path.join(d, "junk"), "w").close()
    SH._OWNED.add(owned)
    try:
        r = Runtime(st)
        assert not os.path.exists(dead) and os.path.exists(owned)
        r.close()
    finally:
        SH._OWNED.discard(owned)


def _described(state):
    """(the manifest of user-code.tmk, {tool: usage}) as the file says it now."""
    man = MF.describe(L.read_head(state.code_path))
    return man, {c.name: c.example for c in man.capabilities}


def test_the_description_of_the_tools_follows_a_swap_an_undo_and_a_failed_swap(rt, grown, monkeypatch):
    v2 = {**grown["v2"], "usage": "hi FILE"}
    _reset(rt, grown)
    man, usage = _described(rt.state)
    assert usage == {"hi": "hi", "keep": "keep"} and man.changelog[0].proposed_by != "brain:a"
    assert rt.swap_tools([v2, grown["v1"][1]], by="brain:a", reason="evolved the tool hi")["ok"]
    man, usage = _described(rt.state)
    assert usage == {"hi": "hi FILE", "keep": "keep"} and (man.changelog[0].proposed_by, man.changelog[0].reason) == ("brain:a", "evolved the tool hi")
    assert rt.swap_tools(grown["v1"], by="user", reason="put the tool hi back")["ok"]               # the way back: the earlier usage is back
    man, usage = _described(rt.state)
    assert usage == {"hi": "hi", "keep": "keep"} and (man.changelog[0].proposed_by, man.changelog[0].reason) == ("user", "put the tool hi back")
    before = man.encode()
    monkeypatch.setattr(RT, "resplice_live", lambda live: (_ for _ in ()).throw(RuntimeError("boom")))
    assert not rt.swap_tools([v2, grown["v1"][1]], by="brain:a", reason="evolved the tool hi")["ok"]    # a failed swap: the old tools, described
    monkeypatch.undo()
    man, usage = _described(rt.state)
    assert usage == {"hi": "hi", "keep": "keep"} and man.encode() == before
    assert rt._repair is None
    _reset(rt, grown)


def test_f4_9_a_tool_replaced_by_one_that_keeps_its_usage_still_leaves_a_changelog_line_and_the_slots_of_the_layer_stay(rt, grown):
    """The usage did not change, so the list of tools did not: the body of user-code.tmk holds a digest of the frames, and a changed frame changes it."""
    _reset(rt, grown)
    man, usage = _described(rt.state)
    before = len(man.changelog)
    slots = rt.state.slot_files("user-code.tmk")
    assert rt.swap_tools([grown["v2"], grown["v1"][1]], by="brain:a", reason="evolved the tool hi")["ok"]
    man, usage2 = _described(rt.state)
    assert usage2 == usage and len(man.changelog) == before + 1
    assert (man.changelog[0].proposed_by, man.changelog[0].reason) == ("brain:a", "evolved the tool hi")
    assert rt.swap_tools(grown["v1"], by="user", reason="put the tool hi back")["ok"] and len(_described(rt.state)[0].changelog) == before + 2
    assert rt.swap_tools(grown["v1"])["ok"] and len(_described(rt.state)[0].changelog) == before + 2           # the same tools: nothing to say
    assert rt.swap_tools([grown["v2"], grown["v1"][1]])["ok"] and "replaced" in _described(rt.state)[0].changelog[0].reason    # no reason given: plain words
    assert rt.state.slot_files("user-code.tmk") == slots             # a tool's change is no change of the layer's stamp
    _reset(rt, grown)


@pytest.mark.slow
def test_a_kill_between_the_journal_and_the_description_is_repaired_at_the_next_open(tmp_path, grown, monkeypatch):
    st = str(tmp_path / "s")
    r = Runtime(st)
    assert r.swap_tools(grown["v1"])["ok"]
    v2 = {**grown["v2"], "usage": "hi FILE"}
    real = EvolvingShell.usercode_manifest

    def killed(self, by, *a, **k):                                          # the open that follows the swap dies before it describes the tools
        raise Killed("manifest")
    monkeypatch.setattr(EvolvingShell, "usercode_manifest", killed)
    with pytest.raises(Killed):
        r.swap_tools([v2, grown["v1"][1]], by="brain:a", reason="evolved the tool hi")
    monkeypatch.undo()
    assert _described(r.state)[1] == {"hi": "hi", "keep": "keep"}          # journal and description are apart
    r._closed = True
    r.shell.sh.kill()
    r._release()
    r = Runtime(st)
    assert len(r.notes) == 1 and "change 2 was installed" in r.notes[0]
    assert _described(r.state)[1] == {"hi": "hi FILE", "keep": "keep"} and r.run("hi")["text"] == "v2\nv2\n"
    assert real is EvolvingShell.usercode_manifest
    r.close()


def _identity(state, names):
    """{name: (inode, bytes, mtime)} of files of a state dir: a file written in place keeps its inode and changes its bytes, one replaced by
    rename changes its inode."""
    return {n: (os.stat(os.path.join(state, n)).st_ino, Path(state, n).read_bytes(), os.stat(os.path.join(state, n)).st_mtime_ns) for n in names}


def test_a_shadow_has_the_turn_limits_of_the_live_runtime_and_never_touches_the_security_policy_and_pack_files(tmp_path, grown):
    st = str(tmp_path / "s")
    r = Runtime(st, turn_max_tokens=700_000, turn_timeout_ms=60_000)
    try:
        abi = L.compute_base_abi_hash(KERNEL_TXT)
        SEC.install(r.state, abi)
        P.mount(r.state, "strict", abi)
        os.makedirs(os.path.join(st, "packs"))
        Path(st, "packs", "p.tmk").write_bytes(b"a pack of the live state dir")
        names = ["security.tmk", "policy.tmk", os.path.join("packs", "p.tmk")]
        before = _identity(st, names)
        with Shadow(r) as sh:
            a = sh.open()
            assert (a.turn_max, a.turn_ms) == (700_000, 60_000) and sh.open(turn_max_tokens=900_000).turn_max == 900_000
            assert not [n for n in names if n != "policy.tmk" and os.path.exists(os.path.join(a.state.path, n))]       # a copy needs none of them ...
            copy_policy = P.load(a.state)[0]                                                    # ... but the live scopes and quotas: a policy of its own, not the live file
            assert (copy_policy.name, copy_policy.read, copy_policy.write) == ("trial copy", r.shell.sh.vfs.read, r.shell.sh.vfs.write)   # the live session's (the strict policy applies from its next start)
            a.build("fresh", 'int fresh() { puts("fresh"); return 0; }')
            assert a.swap_tools([])["ok"]
        assert _identity(st, names) == before and sorted(os.listdir(os.path.join(st, "packs"))) == ["p.tmk"]
    finally:
        r.close()
