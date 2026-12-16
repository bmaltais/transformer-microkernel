"""One history and one undo for every self-change (#85, step 1 of #82): a change to a grown tool, to a layer (an app in ui.tmk) and to a setting
(the look in style.tmk) are each taken back by the same :undo; a broken newest state still starts (the last good one, then the original system); and a
kill in the middle of a change leaves the old or the new state, never a mix. No engine: the tools run on the fake runtime of the grown-command tests
(the real Runtime.undo over a swap without weights) and Runtime's start runs with a fake open."""
import json
import os
import subprocess
import sys
import textwrap

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_cockpit import FakeBrain, FakeRouter
from test_history import Journal, tool
from test_uilayer import APP

from tmk import cockpit as C
from tmk import history as H
from tmk import jsonlayer as J
from tmk import layers as L
from tmk import livelayer as LL
from tmk import runtime as RT
from tmk import style as S
from tmk import uilayer as U
from tmk import userfs as UF
from tmk.store import DirStore

ABI = bytes(range(32))
ROOT = os.path.join(os.path.dirname(__file__), "..")


def load(path):
    with open(path) as f:
        return json.load(f)


class Killed(BaseException):
    """A kill: nothing after it runs, not even an except or a finally of the code under test that catches Exception."""


@pytest.fixture(autouse=True)
def fresh_registry():
    H._open.clear()
    yield
    H._open.clear()


def restart():
    """A new process: no History in memory, every file read again."""
    H._open.clear()


@pytest.fixture
def world(tmp_path):
    """A state dir with the fake tool runtime (its history registered, as Runtime does) and the live layers ui.tmk and style.tmk on it."""
    st = UF.StateDir(str(tmp_path / "state"))
    rt = Journal(H.History(st, ABI), "keep")
    rt.state = st
    H.register(rt.history)
    return st, rt, U.UILayer(st, ABI), S.StyleLayer(st, ABI)


def swap(rt, entries, why):
    assert rt._swap(entries, "user", why)["ok"]


# ------------------------------------------------------------------ one :undo for a tool, a layer and a setting
def test_a_tool_change_a_layer_change_and_a_setting_change_are_each_taken_back_by_the_same_undo(world):
    st, rt, ui, style = world
    tools0, ui0, style0 = list(rt.entries), ui.doc, style.doc
    swap(rt, [*rt.entries, tool("hi")], "built the tool hi")                 # 1: a tool
    ui.put_app("a1", APP, "user")                                             # 2: a layer (an app)
    style.configure({"window": {"radius": 5}}, "user")                        # 3: a setting (the look)
    changes = rt.history.changes()
    assert [(c["n"], c["layer"]) for c in changes] == [(1, ""), (2, "ui.tmk"), (3, "style.tmk")]
    r = rt.undo()
    assert r["ok"] and r["layers"] == ["style.tmk"] and style.doc == style0 and "a1" in ui.apps() and len(rt.entries) == 2
    r = rt.undo()
    assert r["ok"] and r["layers"] == ["ui.tmk"] and ui.doc == ui0 and len(rt.entries) == 2
    r = rt.undo()
    assert r["ok"] and r["layers"] == [] and rt.entries == tools0
    assert not rt.undo()["ok"] and rt.undo()["error"] == "no change to take back"
    assert all(c["undone"] for c in rt.history.changes())
    restart()                                                                 # what was taken back stays taken back after a restart
    assert U.UILayer(st, ABI).doc == ui0 and S.StyleLayer(st, ABI).doc == style0 and all(c["undone"] for c in H.of(st, ABI).changes())


def test_undo_n_goes_back_to_any_earlier_point_across_tools_and_layers_in_one_command(world):
    st, rt, ui, style = world
    swap(rt, [*rt.entries, tool("a")], "built a")                            # 1
    ui.put_app("a1", APP, "user")                                             # 2
    point_ui, point_tools = ui.doc, list(rt.entries)
    style.configure({"window": {"radius": 7}}, "user")                        # 3
    swap(rt, [*rt.entries, tool("b")], "built b")                            # 4
    swap(rt, [*rt.entries, tool("c")], "built c")                            # 5 (4 and 5: one run of tool changes, one swap)
    ui.put_app("a2", APP, "user")                                             # 6
    r = rt.undo(3)
    assert r["ok"] and r["text"].splitlines()[0].startswith("took back change 6") and r["layers"] == ["ui.tmk", "style.tmk"]
    assert ui.doc == point_ui and style.doc == S.StyleLayer(UF.StateDir(str(st.path) + "-new"), ABI).doc and rt.entries == point_tools
    assert [c["n"] for c in rt.history.changes() if c["undone"]] == [3, 4, 5, 6]
    assert rt.undo(3)["error"] == "change 3 was taken back already" and rt.undo(99)["error"] == "there is no change 99"


def test_the_cockpit_undo_and_history_cover_the_layers(world, tmp_path):
    _, rt, ui, _ = world
    ck = C.Cockpit(rt, FakeRouter([FakeBrain("a", [])]), DirStore(tmp_path / "docs"), None)
    try:
        ui.put_app("a1", APP, "brain:claude")
        assert "ui.tmk" in json.dumps(ck.facts.read("changes", False)[0])      # /sys/changes.json
        assert ck.submit(":undo")["ok"] and "a1" not in ui.apps()
        said = [e["text"] for e in ck.events() if e["type"] == "output"][-1]
        assert said.startswith("took back change 1:") and "(ui.tmk)" in said
    finally:
        ck.close()


def test_a_layer_undo_takes_back_the_newest_change_of_that_layer_through_the_same_history(world):
    st, rt, ui, style = world
    ui.put_app("a1", APP, "user")                                             # 1
    style.configure({"window": {"radius": 3}}, "user")                        # 2
    assert ui.undo("user").startswith("undid: ") and "a1" not in ui.apps()    # :undo-ui / LiveLayer.undo: the newest change of ui.tmk
    assert [c["undone"] for c in rt.history.changes()] == [True, False]
    assert rt.undo()["layers"] == ["style.tmk"]                               # and :undo the rest
    assert not st.slot_files("ui.tmk") and not st.slot_files("style.tmk")    # no rollback slot per change any more


def test_a_change_while_another_is_pending_is_refused_and_nothing_changes(world):
    st, rt, ui, _ = world
    assert rt.history.begin_layer("style.tmk", "user", "x", None, b"{}")[0]
    with pytest.raises(LL.LiveError, match="another change is under way"):
        ui.put_app("a1", APP, "user")
    assert ui.apps() == {} and not os.path.exists(os.path.join(st.path, "ui.tmk"))
    rt.history.finish(False)
    ui.put_app("a1", APP, "user")


# ------------------------------------------------------------------ a kill in the middle of a change
def _kill_at(monkeypatch, layer, where):
    """`before`: the history has the change ahead, the layer is not written. `after`: the layer is written, the history not settled."""
    real = layer._file.save

    def save(*a, **k):
        if where == "before":
            raise Killed
        real(*a, **k)
        raise Killed
    monkeypatch.setattr(layer._file, "save", save)
    monkeypatch.setattr(H.History, "finish", lambda self, *a, **k: (_ for _ in ()).throw(Killed()))      # (a kill runs no cleanup)


@pytest.mark.parametrize("where", ["before", "after"])
def test_a_kill_in_the_middle_of_a_layer_change_leaves_the_old_or_the_new_document(world, monkeypatch, where):
    st, _, ui, _ = world
    ui.put_app("a1", APP, "user")
    old = ui.doc
    with monkeypatch.context() as m:
        _kill_at(m, ui, where)
        with pytest.raises(Killed):
            ui.put_app("a2", APP, "user")
    restart()
    again = U.UILayer(st, ABI)
    h = H.of(st, ABI)
    assert h._doc["pending"] is None
    if where == "before":                                                     # never happened
        assert again.doc == old and [c["n"] for c in h.changes()] == [1]
    else:                                                                     # happened: recorded, said, and :undo takes it back
        assert set(again.apps()) == {"a1", "a2"} and [c["n"] for c in h.changes()] == [1, 2] and "change 2 was written" in h.note
        assert again.undo("user") and again.doc == old


@pytest.mark.parametrize("where", ["before", "after"])
def test_a_kill_in_the_middle_of_an_undo_leaves_the_old_or_the_new_document(world, monkeypatch, where):
    st, _, ui, _ = world
    ui.put_app("a1", APP, "user")
    ui.put_app("a2", APP, "user")
    new = ui.doc
    with monkeypatch.context() as m:
        _kill_at(m, ui, where)
        with pytest.raises(Killed):
            ui.undo("user")
    restart()
    again = U.UILayer(st, ABI)
    h = H.of(st, ABI)
    assert h._doc["pending"] is None
    if where == "before":
        assert again.doc == new and not any(c["undone"] for c in h.changes())
    else:
        assert set(again.apps()) == {"a1"} and [c["undone"] for c in h.changes()] == [False, True]


SCRIPT = textwrap.dedent('''
    import os, sys
    sys.path.insert(0, sys.argv[1])
    from tmk import uilayer as U, userfs as UF
    st, where = UF.StateDir(sys.argv[2]), sys.argv[3]
    ui = U.UILayer(st, bytes(range(32)))
    real = ui._file.save
    def save(*a, **k):
        if where == "before":
            os._exit(9)                       # the history has the change ahead; the layer is not written
        real(*a, **k)
        os._exit(9)                           # the layer is written; the history is not settled
    ui._file.save = save
    ui.put_app(sys.argv[4], {"title": "Hi", "about": "says hi", "state": {}, "view": [{"type": "text", "text": "hi"}]}, "user")
''')


@pytest.mark.parametrize("where", ["before", "after"])
def test_a_process_killed_in_the_middle_of_a_change_leaves_the_old_or_the_new_state_never_a_mix(tmp_path, where):
    st = UF.StateDir(str(tmp_path / "state"))
    U.UILayer(st, ABI).put_app("a1", APP, "user")
    old = U.UILayer(st, ABI).doc
    p = subprocess.run([sys.executable, "-c", SCRIPT, ROOT, st.path, where, "a2"], capture_output=True, timeout=60, check=False)
    assert p.returncode == 9, p.stderr.decode()[-2000:]
    restart()
    raw = J._dump(U.UILayer(st, ABI).doc)
    h = H.of(st, ABI)
    assert h._doc["pending"] is None and h._doc["layers"]["ui.tmk"] == H.layer_digest(raw)      # the history and the file agree
    if where == "before":
        assert U.UILayer(st, ABI).doc == old and len(h.changes()) == 1
    else:
        assert set(U.UILayer(st, ABI).apps()) == {"a1", "a2"} and len(h.changes()) == 2 and U.UILayer(st, ABI).undo("user")
        assert U.UILayer(st, ABI).doc == old


# ------------------------------------------------------------------ a broken newest state still starts
class _Shell:
    base_abi = ABI

    class sh:
        @staticmethod
        def kill():
            pass


def _fake_open(bad):
    """Runtime._open that dies when the journal of code/ has a tool named in `bad`, like an engine that does not boot; the recovery of a killed swap
    (the marker) is what a real open does with it: code/ is rebuilt from the journal and the marker goes."""
    def _open(self):
        path = os.path.join(self.state.code_dir, "ext_tools.json")
        journal = self._read_journal(path)      # (as the real open reads it: a damaged journal is rebuilt)
        self.opened.append([e.get("name") or e.get("path") for e in journal])
        if any(e.get("name") in bad for e in journal):
            raise RuntimeError("the engine stopped while it booted")
        if os.path.exists(self.state.marker):
            os.unlink(self.state.marker)
        self.live = type("Live", (), {"out_dir": self.state.code_dir})()
        self.shell = _Shell()
    return _open


def _state_with(tmp_path, *steps):
    """A state dir whose code/ journal went through `steps` (each a journal), every step a change of history.tmk."""
    st = UF.StateDir(str(tmp_path / "state"))
    os.makedirs(st.code_dir, exist_ok=True)
    h = H.History(st, ABI)
    h.start([])
    before = []
    for s in steps:
        assert h.begin("brain:x", f"made {len(s)}", before, s)
        h.finish(True)
        before = s
    L.atomic_write(os.path.join(st.code_dir, "ext_tools.json"), json.dumps(before).encode())
    return st


def _start(st, monkeypatch, bad):
    restart()
    monkeypatch.setattr(RT.Runtime, "opened", [], raising=False)
    monkeypatch.setattr(RT.Runtime, "_open", _fake_open(bad))
    return RT.Runtime(st.path)


def test_a_broken_newest_tool_state_starts_with_the_last_good_one_and_undo_brings_the_newest_back(tmp_path, monkeypatch):
    ok, broken, f = tool("ok"), tool("broken"), {"kind": "wfs", "path": "/notes", "data": "x"}
    st = _state_with(tmp_path, [ok], [ok, f], [ok, f, broken])
    rt = _start(st, monkeypatch, {"broken"})
    try:
        assert rt.opened == [["ok", "/notes", "broken"], ["ok", "/notes"]]          # the newest, then the tools of before change 3
        assert load(os.path.join(st.code_dir, "ext_tools.json")) == [ok, f] and not os.path.exists(st.marker)
        assert any("the newest tools did not start" in n and "before change 3" in n for n in rt.notes)
        last = rt.history.changes()[-1]
        assert last["who"] == "host" and last["why"].startswith("the newest tools did not start") and last["tools"] == ["broken"]
        assert rt.history.restore(rt._journal(), last["n"])[1] == [ok, f, broken]        # the newest tools are kept: :undo brings them back
    finally:
        rt._release()


def test_when_the_last_good_state_fails_too_the_original_system_starts_with_the_saved_files(tmp_path, monkeypatch):
    bad, broken, f = tool("bad"), tool("broken"), {"kind": "wfs", "path": "/notes", "data": "x"}
    st = _state_with(tmp_path, [bad, f], [bad, f, broken])
    rt = _start(st, monkeypatch, {"broken", "bad"})
    try:
        assert rt.opened == [["bad", "/notes", "broken"], ["bad", "/notes"], ["/notes"]]
        assert load(os.path.join(st.code_dir, "ext_tools.json")) == [f]      # the Base ROM, and the file saved with persist
        assert any("the original system" in n for n in rt.notes)
    finally:
        rt._release()


def test_when_nothing_starts_the_error_is_raised_and_the_newest_journal_is_put_back(tmp_path, monkeypatch):
    broken = tool("broken")
    st = _state_with(tmp_path, [broken])
    monkeypatch.setattr(RT.Runtime, "_open", lambda self: (_ for _ in ()).throw(RuntimeError("no engine")))
    restart()
    with pytest.raises(RuntimeError, match="no engine"):
        RT.Runtime(st.path)
    assert load(os.path.join(st.code_dir, "ext_tools.json")) == [broken] and os.path.exists(st.marker)   # the next start tries it again
    assert [c["n"] for c in H.History(st, ABI).changes()] == [1]                                                     # nothing was recorded


def test_a_damaged_newest_layer_starts_with_the_last_good_version(world):
    st, _, ui, _ = world
    for i in (1, 2):
        ui.put_app(f"a{i}", APP, "user")
    good = ui.doc
    with open(os.path.join(st.path, "ui.tmk"), "r+b") as f:
        f.seek(-3, 2)
        f.write(b"zzz")
    restart()
    again = U.UILayer(st, ABI)
    assert again.doc == good and "came back from history.tmk" in again.note


# ------------------------------------------------------------------ an older history.tmk
def test_a_history_of_93_with_tool_changes_only_loads_and_takes_layer_changes_too(tmp_path):
    st = UF.StateDir(str(tmp_path / "state"))
    a = tool("a")
    old = {"head": [H.digest(a)], "entries": {}, "pending": None,
           "changes": [{"n": 1, "time": 1, "who": "user", "why": "built a", "web": False, "undone": False, "tools": ["a"], "renamed": [], "before": []}]}
    J.JsonLayer(st, H.NAME, L.LayerType.HISTORY, ABI, lambda d: True, dict, "s", ()).save(old)
    h = H.History(st, ABI)
    assert h.note == "" and h.changes()[0]["layer"] == "" and h.restore([a], 1)[1] == []
    ui = U.UILayer(st, ABI)
    ui.put_app("a1", APP, "user")
    restart()
    h = H.of(st, ABI)
    assert [(c["n"], c["layer"]) for c in h.changes()] == [(1, ""), (2, "ui.tmk")] and h.plan()[0][0]["n"] == 2



# ------------------------------------------------------------------ review of #123
def test_a_fallback_with_no_history_records_the_newest_tools_so_undo_brings_them_back(tmp_path, monkeypatch):
    ok, broken = tool("ok"), tool("broken")
    st = _state_with(tmp_path, [ok], [ok, broken])
    os.remove(os.path.join(st.path, H.NAME))                       # missing (or set aside, or #93-era): no head to go back from
    rt = _start(st, monkeypatch, {"broken"})
    try:
        journal = os.path.join(st.code_dir, "ext_tools.json")
        assert load(journal) == [] and load(journal + ".failed") == [ok, broken]
        last = rt.history.changes()[-1]
        assert last["why"].startswith("the newest tools did not start") and rt.history.restore(rt._journal(), last["n"])[1] == [ok, broken]
    finally:
        rt._release()


def test_a_transient_error_at_the_start_is_raised_and_nothing_is_walked_back(tmp_path, monkeypatch):
    broken = tool("broken")
    st = _state_with(tmp_path, [broken])
    monkeypatch.setattr(RT.Runtime, "_open", lambda self: (_ for _ in ()).throw(OSError(28, "no space left")))
    restart()
    with pytest.raises(OSError):
        RT.Runtime(st.path)
    assert load(os.path.join(st.code_dir, "ext_tools.json")) == [broken] and not os.path.exists(os.path.join(st.code_dir, "ext_tools.json.failed"))


def test_a_layer_change_left_pending_while_its_file_could_not_be_read_is_settled_when_the_layer_loads(world, monkeypatch):
    st, _, ui, _ = world
    ui.put_app("a1", APP, "user")
    with monkeypatch.context() as m:
        _kill_at(m, ui, "before")
        with pytest.raises(Killed):
            ui.put_app("a2", APP, "user")
    restart()
    with monkeypatch.context() as m:
        m.setattr(H, "read_payload", lambda state, name: False)      # the layer file cannot be read when history.tmk loads
        assert H.of(st, ABI)._doc["pending"] is not None
    again = U.UILayer(st, ABI)
    h = H.of(st, ABI)
    assert h._doc["pending"] is None and [c["n"] for c in h.changes()] == [1] and set(again.apps()) == {"a1"}


def test_a_damaged_tool_journal_is_rebuilt_from_the_history_or_empty(tmp_path, monkeypatch):
    ok = tool("ok")
    st = _state_with(tmp_path, [ok])
    h = H.History(st, ABI)
    h._doc["entries"][H.digest(ok)] = json.dumps(H.bare(ok))      # the text of the head is kept (it is when the head went back to entries that left)
    h._file.save(h._doc)
    journal = os.path.join(st.code_dir, "ext_tools.json")
    with open(journal, "w") as f:
        f.write("{not json")
    restart()
    rt = _start(st, monkeypatch, set())
    try:
        assert load(journal) == [ok] and os.path.exists(journal + ".corrupt") and any("tool journal was damaged" in n for n in rt.notes)
    finally:
        rt._release()
    with open(journal, "w") as f:
        f.write("{not json")
    os.remove(os.path.join(st.path, H.NAME))
    rt = _start(st, monkeypatch, set())
    try:
        assert load(journal) == []
    finally:
        rt._release()
