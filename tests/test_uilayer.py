"""tmk.uilayer (ui.tmk) and what it shares with style.tmk (tmk.livelayer, tmk.jsonlayer per_change): a self-describing layer with a rollback slot per
change that a bad change cannot leave unusable. The apps are checked by fakes here (tmk/apps.py is another module); one test runs the real ones."""
import os
import shutil
import stat
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import jsonlayer as J
from tmk import layers as L
from tmk import livelayer as LL
from tmk import manifest as M
from tmk import style as S
from tmk import uilayer as U
from tmk import userfs as UF

H = bytes(range(32))
APP = {"title": "Hi", "about": "says hi", "state": {}, "view": [{"type": "text", "text": "hi"}]}


def fake_validate(defn):
    if not isinstance(defn, dict) or not defn.get("title") or defn.get("bad"):
        raise ValueError("an app needs a title")


def fake_trial(defn):
    return ["it divides by zero"] if defn.get("slow") else []


@pytest.fixture
def st(tmp_path):
    return UF.StateDir(str(tmp_path / "s"))


def make_ui(st, abi=H):
    return U.UILayer(st, abi, validate=fake_validate, trial=fake_trial)


def make_style(st, abi=H):
    return S.StyleLayer(st, abi)


def step_ui(layer, i):
    layer.put_app(f"a{i}", {**APP, "title": f"App {i}"}, "user")


def step_style(layer, i):
    layer.configure({"window": {"radius": i}}, "user")


# the behaviour of every live layer, whatever it holds: (name of the file, how to make one, how to make its i-th change)
KINDS = {"ui": (U.NAME, make_ui, step_ui), "style": (S.NAME, make_style, step_style)}
both = pytest.mark.parametrize("kind", list(KINDS))


def path_of(st, kind):
    return os.path.join(st.path, KINDS[kind][0])


def raw(path):
    with open(path, "rb") as f:
        return f.read()


def files(st):
    return {p: raw(p) for p in [*(os.path.join(st.path, f) for f in os.listdir(st.path) if f.endswith(".tmk")),
                                *(os.path.join(st.slots, f) for f in os.listdir(st.slots))]}


# ---------------------------------------------------------------- no file
def test_no_file_is_the_defaults_and_none_is_made(st):
    ui = make_ui(st)
    assert ui.apps() == {} and ui.note == "" and ui.keys() == U.DEFAULT_KEYS
    assert ui.config == {"keys": U.DEFAULT_KEYS, "layout": {"web": "split", "side": None, "panes": []}, "autostart": []}
    assert ui.keys()["f1"] == "help" and ui.keys()["f10"] == "quit" and ui.keys()["f6"] == "apps"
    assert not os.path.exists(path_of(st, "ui")) and not os.path.exists(path_of(st, "style"))
    assert make_style(st).doc == {"subtype": "style", "version": 1}


# ---------------------------------------------------------------- the file and its manifest
def test_an_app_survives_a_restart_in_a_private_pack_layer_that_describes_itself(st):
    ui = make_ui(st)
    assert ui.put_app("hi", APP, "user") and ui.put_app("two", {**APP, "title": "Two"}, "brain:claude")
    ui.configure({"keys": {"f7": "app:hi", "f8": "none"}, "layout": {"web": "desktop", "panes": ["hi"]}, "autostart": ["hi", "pin:todo"]}, "user")
    again = make_ui(st)
    assert again.apps()["hi"] == U.Entry(APP, "user") and again.apps()["two"].by == "brain:claude"
    assert again.keys()["f7"] == "app:hi" and again.keys()["f8"] == "none" and again.keys()["f2"] == "app:telemetry"
    assert again.config["layout"] == {"web": "desktop", "side": None, "panes": ["hi"]} and again.config["autostart"] == ["hi", "pin:todo"]
    p = path_of(st, "ui")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    layer = L.read_layer(p, L.LayerType.PACK)
    assert not layer.private and layer.manifest
    m = M.Manifest.decode(layer.manifest)
    assert {(c.kind, c.name) for c in m.capabilities} == {("panel", "hi"), ("panel", "two"), ("hotkey", "F7"), ("hotkey", "F8"),
                                                          ("rule", "desk layout"), ("rule", "desk autostart")}
    assert {c.name: c.example for c in m.capabilities}["hi"] == ":app hi" and {c.name: c.about for c in m.capabilities}["hi"] == "says hi"
    assert [(e.proposed_by, e.reason) for e in m.changelog][:2] == [("user", "config: autostart, keys, layout"), ("brain:claude", "added two")]
    assert m.generation == 3 and "undo-ui" in m.summary


def test_capabilities_are_exactly_what_is_present_and_follow_every_change(st):
    ui = make_ui(st)

    def caps():
        return sorted((c.kind, c.name) for c in M.Manifest.decode(L.read_layer(path_of(st, "ui")).manifest).capabilities)
    ui.put_app("a", APP, "user")
    assert caps() == [("panel", "a")]
    ui.configure({"keys": {"f9": "canvas"}}, "user")
    assert caps() == [("hotkey", "F9"), ("panel", "a")]
    ui.configure({"keys": {"f9": None}}, "user")
    ui.remove_app("a", "user")
    assert caps() == [] and ui.config["keys"] == U.DEFAULT_KEYS
    ui.put_app("f9", APP, "user")                       # an app named like a key does not collide with the key's capability
    ui.configure({"keys": {"f9": "app:f9"}}, "user")
    assert caps() == [("hotkey", "F9"), ("panel", "f9")]


# ---------------------------------------------------------------- damage
def damage(st, kind, how):
    p = path_of(st, kind)
    data = bytearray(raw(p))
    if how == "truncated":
        data = data[:len(data) // 2]
    elif how == "flipped":
        data[-3] ^= 0x55
    elif how == "empty":
        data = b""
    elif how == "other type":
        data = L.encode_layer(L.LayerType.USER_CODE, J._dump({"subtype": kind, "version": 1}), H)
    elif how == "wrong subtype":
        other = {"subtype": "style" if kind == "ui" else "ui", "version": 1, **({} if kind == "ui" else {"apps": {}, "config": {}})}
        data = L.encode_layer(L.LayerType.PACK, J._dump(other), H)
    elif how == "bad entry":     # valid JSON, valid container, one app entry of the wrong shape
        doc = {"subtype": "ui", "version": 1, "apps": {"x": {"def": "not an object", "by": "user", "web": False}}, "config": {}}
        data = L.encode_layer(L.LayerType.PACK, J._dump(doc), H)
    elif how == "hostile value":
        doc = {"subtype": "style", "version": 1, "window": {"radius": "9px;}body{"}}
        data = L.encode_layer(L.LayerType.PACK, J._dump(doc), H)
    with open(p, "wb") as f:
        f.write(bytes(data))
    return bytes(data)


def test_an_older_entry_with_a_web_key_still_loads(st):
    """The `web` tag of an app is gone (web text is the person's own text), but a ui.tmk written before still has the key: ignored, never an error."""
    doc = {"subtype": "ui", "version": 1, "apps": {"old": {"def": APP, "by": "brain:claude", "web": True}, "plain": {"def": APP, "by": "user", "web": False}}, "config": {}}
    with open(path_of(st, "ui"), "wb") as f:
        f.write(L.encode_layer(L.LayerType.PACK, J._dump(doc), H))
    ui = make_ui(st)
    assert ui.note == "" and set(ui.apps()) == {"old", "plain"} and ui.apps()["old"] == U.Entry(APP, "brain:claude")
    ui.put_app("new", APP, "user")
    assert "web" not in ui.doc["apps"]["new"] and make_ui(st).apps()["old"].by == "brain:claude"      # (a new entry has no key; the old ones are kept as they were)


@both
@pytest.mark.parametrize("how", ["truncated", "flipped", "empty", "other type", "wrong subtype"])
def test_a_damaged_file_is_set_aside_and_the_last_good_version_comes_back_from_the_history(st, kind, how):
    _, make, step = KINDS[kind]
    layer = make(st)
    for i in (1, 2, 3, 4):
        step(layer, i)
    good = layer.doc                                                                          # the newest change: history.tmk keeps it (#85)
    bad = damage(st, kind, how)
    again = make(st)
    assert again.doc == good and "rejected" in again.note and "came back from history.tmk" in again.note and again.note.count("moved to") == 1
    quarantined = [f for f in os.listdir(st.path) if ".corrupt-" in f]
    assert len(quarantined) == 1 and raw(os.path.join(st.path, quarantined[0])) == bad       # set aside, not lost
    assert make(st).note == "" and make(st).doc == good                                       # the file is whole again
    step(again, 5)                                                                            # and it can be changed


@both
@pytest.mark.parametrize("how", ["truncated", "flipped", "other type", "wrong subtype"])
def test_a_damaged_file_with_no_slot_and_no_history_is_the_defaults_and_is_kept_aside(st, kind, how):
    _, make, step = KINDS[kind]
    layer = make(st)
    step(layer, 1)
    bad = damage(st, kind, how)
    os.unlink(os.path.join(st.path, "history.tmk"))                          # (with the history, the last good version comes back: the test above)
    again = make(st)
    assert again.doc == make(UF.StateDir(str(st.path) + "-x")).doc and "starting empty" in again.note
    assert [raw(os.path.join(st.path, f)) for f in os.listdir(st.path) if ".corrupt-" in f] == [bad]
    assert not os.path.exists(path_of(st, kind))
    step(again, 2)
    assert make(st).doc == again.doc


@pytest.mark.parametrize("kind, how", [("ui", "bad entry"), ("style", "hostile value")])
def test_a_document_with_a_value_of_the_wrong_shape_is_damaged_too(st, kind, how):
    _, make, step = KINDS[kind]
    layer = make(st)
    step(layer, 1)
    step(layer, 2)
    damage(st, kind, how)
    again = make(st)
    assert "rejected" in again.note and "came back from history.tmk" in again.note and again.doc == layer.doc
    assert len([f for f in os.listdir(st.path) if ".corrupt-" in f]) == 1


def test_one_app_that_does_not_validate_is_kept_and_not_offered_and_the_others_work(st):
    ui = make_ui(st)
    ui.put_app("good", APP, "user")
    ui.put_app("old", {"title": "Old"}, "user")
    doc = ui.doc
    doc["apps"]["old"]["def"] = {"bad": True, "title": "Old"}       # a build that wrote it knew a key this one does not
    with open(path_of(st, "ui"), "wb") as f:
        f.write(L.encode_layer(L.LayerType.PACK, J._dump(doc), H))
    again = make_ui(st)
    assert list(again.apps()) == ["good"] and "not offered" in again.note and "old" in again.note and "an app needs a title" in again.note
    assert not [f for f in os.listdir(st.path) if ".corrupt-" in f]
    assert again.doc["apps"]["old"]["def"]["bad"] is True                    # still in the file
    again.put_app("third", APP, "user")                                      # a later change keeps it
    assert set(make_ui(st).doc["apps"]) == {"good", "old", "third"} and list(make_ui(st).apps()) == ["good", "third"]
    again.put_app("old", {"title": "Fixed"}, "user")                         # replacing it fixes it
    assert set(again.apps()) == {"good", "old", "third"} and again.note == ""


# ---------------------------------------------------------------- a change that fails leaves the file as it was
@both
def test_a_failing_commit_a_failed_readback_and_a_failed_manifest_leave_every_file_as_it_was(st, kind, monkeypatch):
    _, make, step = KINDS[kind]
    layer = make(st)
    for i in (1, 2, 3, 4):
        step(layer, i)
    before, doc, gen = files(st), layer.doc, layer.generation
    with monkeypatch.context() as m:                                         # the disk is full
        m.setattr(M, "atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(LL.LiveError, match="could not be written"):
            step(layer, 5)
    assert files(st) == before and layer.doc == doc and layer.generation == gen
    with monkeypatch.context() as m:                                         # the file does not read back as written
        m.setattr(J, "read_layer", lambda p, t=None: L.Layer(L.LayerType.PACK, H, J._dump(make(UF.StateDir(str(st.path) + "-y")).doc)))
        with pytest.raises(LL.LiveError, match="could not be written"):
            step(layer, 6)
    assert files(st) == before and layer.doc == doc
    with monkeypatch.context() as m:                                         # the manifest gate refuses
        m.setattr(M, "check", lambda *a, **k: (_ for _ in ()).throw(M.ManifestError("no")))
        with pytest.raises(LL.LiveError):
            step(layer, 7)
    assert files(st) == before and layer.doc == doc
    step(layer, 8)                                                            # and the layer is still usable
    assert layer.doc != doc and len(layer.journal().changes()) == 5                         # every change is in the history, the failed ones are not


def test_a_failing_first_write_leaves_no_file(st, monkeypatch):
    ui = make_ui(st)
    monkeypatch.setattr(M, "atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(U.UILayerError):
        ui.put_app("a", APP, "user")
    assert not os.path.exists(path_of(st, "ui")) and os.listdir(st.slots) == [] and ui.apps() == {}


def test_a_failing_trial_or_validation_refuses_the_app_with_one_sentence_and_changes_nothing(st):
    ui = make_ui(st)
    ui.put_app("a", APP, "user")
    ui.put_app("b", APP, "user")
    before = files(st)
    with pytest.raises(U.UILayerError, match=r"app c is refused: its trial failed \(it divides by zero\)"):
        ui.put_app("c", {**APP, "slow": True}, "user")
    with pytest.raises(U.UILayerError, match="app c is refused: an app needs a title"):
        ui.put_app("c", {"bad": True}, "user")
    with pytest.raises(U.UILayerError, match="app a is refused"):
        ui.put_app("a", {**APP, "slow": True}, "user")
    assert files(st) == before and set(ui.apps()) == {"a", "b"}
    crash = U.UILayer(st, H, validate=lambda d: 1 / 0, trial=fake_trial)      # a validator that crashes refuses, never raises its own error
    with pytest.raises(U.UILayerError, match="could not be checked"):
        crash.put_app("c", APP, "user")
    assert files(st) == before
    for bad in ("Calc", "9a", "a-b", "", "a" * 17, None):
        with pytest.raises(U.UILayerError, match="app name"):
            ui.put_app(bad, APP, "user")
    with pytest.raises(U.UILayerError, match="no app called zzz"):
        ui.remove_app("zzz", "user")
    with pytest.raises(U.UILayerError, match="made by user, host or brain"):
        ui.put_app("c", APP, "root")
    assert files(st) == before


def test_the_trial_runs_only_for_apps_that_changed(st):
    seen = []
    ui = U.UILayer(st, H, validate=fake_validate, trial=lambda d: seen.append(d["title"]) or [])
    ui.put_app("a", {**APP, "title": "A"}, "user")
    ui.put_app("b", {**APP, "title": "B"}, "user")
    ui.configure({"layout": {"side": 40}}, "user")
    ui.put_app("a", {**APP, "title": "A"}, "user")                           # the same definition again: nothing changed
    assert seen == ["A", "B"] and ui.generation == 4 and ui.config["layout"]["side"] == 40


# ---------------------------------------------------------------- undo and revert
@both
def test_the_first_change_can_be_undone_to_the_empty_document_and_then_there_is_nothing(st, kind):
    _, make, step = KINDS[kind]
    layer = make(st)
    empty = layer.doc
    step(layer, 1)
    assert layer.doc != empty
    layer.undo("user")
    assert layer.doc == empty and make(st).doc == empty
    with pytest.raises(LL.LiveError, match="nothing to undo"):
        layer.undo("user")
    step(layer, 2)                                                             # the file exists now: its change keeps the earlier file as the slot
    layer.undo("user")
    assert layer.doc == empty


@both
def test_undo_takes_back_every_change_of_a_new_file_the_first_one_too(st, kind):
    _, make, step = KINDS[kind]
    layer = make(st)
    empty, docs = layer.doc, []
    for i in (1, 2):
        step(layer, i)
        docs.append(layer.doc)
    layer.undo("user")
    assert layer.doc == docs[0]
    layer = make(st)                                                           # also after a restart
    layer.undo("user")
    assert layer.doc == empty
    with pytest.raises(LL.LiveError, match="nothing to undo"):
        layer.undo("user")


@both
def test_every_change_the_history_keeps_can_be_undone_back_to_the_empty_document_and_a_quarantine_back_to_the_defaults(st, kind):
    name, make, step = KINDS[kind]
    layer = make(st)
    empty = layer.doc
    for i in (1, 2, 3, 4, 5):                                                  # no slot per change any more: history.tmk keeps each one (#85)
        step(layer, i)
    for _ in range(5):
        layer.undo("user")
    assert layer.doc == empty
    with pytest.raises(LL.LiveError, match="nothing to undo"):
        layer.undo("user")
    other = UF.StateDir(str(st.path) + "-q")                                   # a damaged file with no slot and no history, set aside: the defaults
    with open(os.path.join(other.path, name), "wb") as f:
        f.write(b"garbage")
    q = make(other)
    assert "rejected" in q.note
    step(q, 1)
    q.undo("user")                                                             # back to the defaults the change started from
    assert q.doc == make(UF.StateDir(str(st.path) + "-fresh")).doc
    with pytest.raises(LL.LiveError, match="nothing to undo"):
        q.undo("user")


@both
def test_undo_twice_goes_back_two_changes_and_each_is_a_change_of_its_own(st, kind):
    _, make, step = KINDS[kind]
    layer = make(st)
    docs = []
    for i in (1, 2, 3, 4):
        step(layer, i)
        docs.append(layer.doc)
    assert layer.undo("user").startswith("undid: ")
    assert layer.doc == docs[2] and make(st).doc == docs[2]
    layer.undo("user")
    assert layer.doc == docs[1] and make(st).doc == docs[1]
    m = M.Manifest.decode(L.read_layer(path_of(st, kind)).manifest)
    assert m.generation == 6 and m.changelog[0].proposed_by == "user" and m.changelog[0].reason.startswith("undid: ")
    layer.undo("host")
    assert layer.doc == docs[0] and layer.generation > 0
    step(layer, 9)
    assert layer.undo("user") and layer.doc == docs[0]                        # a new change makes a new slot
    layer.undo("user")                                                         # the first change itself: no slot, the empty document
    assert layer.doc == make(type(st)(str(st.path) + "-new")).doc
    with pytest.raises(LL.LiveError, match="nothing to undo"):
        layer.undo("user")
    assert len(st.slot_files(KINDS[kind][0])) == 0


def test_undo_needs_no_rollback_slot(st):
    ui = make_ui(st)
    for i in (1, 2, 3):
        step_ui(ui, i)
    for p in st.slot_files("ui.tmk"):                                         # the slots are for damage only: going back is the history's
        os.unlink(p)
    ui.undo("user")
    assert set(ui.apps()) == {"a1", "a2"}
    ui.undo("user")
    assert set(ui.apps()) == {"a1"} and st.slot_files("ui.tmk") == []


def test_revert_puts_one_app_back_to_its_previous_definition(st):
    ui = make_ui(st)
    ui.put_app("a", {**APP, "title": "one"}, "user")
    ui.put_app("b", APP, "user")
    ui.put_app("a", {**APP, "title": "two"}, "brain:claude")
    ui.put_app("b", {**APP, "title": "other"}, "user")
    assert ui.revert("a") and ui.apps()["a"].definition["title"] == "one" and ui.apps()["a"].by == "user"
    assert ui.apps()["b"].definition["title"] == "other"                      # b was not touched
    assert make_ui(st).apps()["a"].definition["title"] == "one"
    assert not ui.revert("nope") and not make_ui(UF.StateDir(str(st.path) + "-z")).revert("a")
    ui.put_app("fresh", APP, "user")
    assert not ui.revert("fresh")                                             # it has no earlier definition


# ---------------------------------------------------------------- outside edits, copies, other ROMs
@both
def test_an_outside_edit_is_picked_up_by_poll_and_by_the_next_change(st, kind):
    _, make, step = KINDS[kind]
    mine, other = make(st), make(st)
    step(mine, 1)
    assert not mine.poll() and other.poll()                                   # other has not seen mine's first write
    step(other, 2)
    gen = mine.generation
    assert mine.poll() and mine.doc == other.doc and mine.generation == gen + 1 and not mine.poll()
    step(other, 3)
    step(mine, 4)                                                             # a change starts from what is on disk: nothing of other's is lost
    assert make(st).doc == mine.doc
    if kind == "ui":
        assert set(mine.doc["apps"]) == {"a1", "a2", "a3", "a4"}
    with open(path_of(st, kind), "wb") as f:                                  # an outside edit that damages the file
        f.write(b"junk")
    assert mine.poll() and "rejected" in mine.note


@both
def test_the_state_dir_can_be_copied_and_another_rom_does_not_matter(st, kind, tmp_path):
    _, make, step = KINDS[kind]
    layer = make(st)
    for i in (1, 2, 3):
        step(layer, i)
    copy_to = str(tmp_path / "elsewhere" / "state")
    shutil.copytree(st.path, copy_to)
    moved = make(UF.StateDir(copy_to))
    assert moved.doc == layer.doc and moved.note == ""
    other_rom = make(UF.StateDir(copy_to), abi=b"\xee" * 32)
    assert other_rom.doc == layer.doc and other_rom.note == ""
    step(other_rom, 4)
    assert make(UF.StateDir(copy_to)).doc == other_rom.doc != layer.doc
    assert L.read_layer(os.path.join(copy_to, KINDS[kind][0])).base_abi_hash == b"\xee" * 32
    assert moved.undo("user") and moved.doc != other_rom.doc                  # the slots came along


@both
def test_threads_that_change_at_once_lose_nothing(st, kind):
    _, make, step = KINDS[kind]
    layer = make(st)
    errors = []

    def work(lo):
        try:
            for i in range(lo, lo + 4):
                step(layer, i)
        except Exception as e:   # noqa: BLE001 - reported below
            errors.append(e)
    ts = [threading.Thread(target=work, args=(lo,)) for lo in (1, 5)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert not errors and layer.generation == 9 and make(st).doc == layer.doc
    assert M.Manifest.decode(L.read_layer(path_of(st, kind)).manifest).generation == 8
    if kind == "ui":
        assert set(layer.doc["apps"]) == {f"a{i}" for i in range(1, 9)}


# ---------------------------------------------------------------- the config is strict
@pytest.mark.parametrize("patch, says", [
    ({"keys": {"f1": "stats"}}, "F1 always opens help"), ({"keys": {"f10": "none"}}, "F10 quits"),
    ({"keys": {"Bad Key": "help"}}, "a key is a name of letters"), ({"keys": {"x" * 25: "apps"}}, "a key is a name"), ({"keys": {"f2": "rm -rf"}}, "a key goes to"), ({"keys": {"f2": 3}}, "a key goes to"),
    ({"keys": {"f2": "app:Bad Name"}}, "a key goes to"), ({"keys": {"f2": "pin:"}}, "a key goes to"), ({"keys": ["f2"]}, "keys must be an object"),
    ({"layout": {"web": "grid"}}, "layout web must be one of split, desktop"), ({"layout": {"side": 19}}, "from 20 to 60"),
    ({"layout": {"side": 61}}, "from 20 to 60"), ({"layout": {"side": True}}, "whole number"), ({"layout": {"side": 30.5}}, "whole number"),
    ({"layout": {"side": float("nan")}}, "whole number"), ({"layout": {"panes": ["a"] * 2}}, "different names"),
    ({"layout": {"panes": [str(i) for i in range(9)]}}, "at most 8"), ({"layout": {"colour": 1}}, "no setting called colour"),
    ({"autostart": ["a"] * 9}, "at most 8"), ({"autostart": ["Bad"]}, "autostart must be"), ({"autostart": "sysmon"}, "autostart must be"),
    ({"autostart": [["x"]]}, "autostart must be"), ({"wallpaper": "dots"}, "no setting called wallpaper"), ("keys", "must be an object of settings"),
    ({"keys": {"f2": {"a": {"b": {"c": 1}}}}}, "a key goes to"), ({"keys": {"meta": "rm -rf"}}, "a key goes to"), ({"keys": {"ctrl+c": "apps"}}, "Ctrl.C is the browser")])
def test_a_config_that_is_not_strict_is_refused_and_nothing_is_written(st, patch, says):
    ui = make_ui(st)
    ui.configure({"keys": {"f3": "none"}}, "user")
    before = files(st)
    with pytest.raises(U.UILayerError, match=says):
        ui.configure(patch, "user")
    assert files(st) == before and ui.keys()["f3"] == "none"


def test_a_key_is_any_name_of_letters_digits_plus_and_minus_but_the_four_the_desk_keeps(st):
    ui = make_ui(st)
    ui.configure({"keys": {"f11": "help", "ctrl+k": "app:calc", "a-b": "none"}}, "user")
    assert ui.keys()["f11"] == "help" and ui.keys()["ctrl+k"] == "app:calc" and ui.keys()["f2"] == "app:telemetry"
    ui.configure({"keys": {"ctrl+k": None}}, "user")
    now = ui.keys()
    assert "ctrl+k" not in now


def test_the_windows_key_is_a_key_of_the_desk_that_opens_the_apps_view_until_it_is_rebound(st):
    ui = make_ui(st)
    assert ui.keys()["meta"] == "apps"
    ui.configure({"keys": {"meta": "app:hi"}}, "user")
    assert ui.keys()["meta"] == "app:hi" and ui.doc["config"]["keys"] == {"meta": "app:hi"}
    ui.configure({"keys": {"meta": "none"}}, "user")
    assert ui.keys()["meta"] == "none"
    ui.configure({"keys": {"meta": None}}, "user")      # null puts it back
    assert ui.keys()["meta"] == "apps" and "keys" not in ui.doc["config"]


def test_a_patch_nested_deeply_is_refused_not_recursed_into(st):
    ui = make_ui(st)
    patch = cur = {}
    for _ in range(5000):
        cur["x"] = {}
        cur = cur["x"]
    with pytest.raises(U.UILayerError, match="too deeply"):
        ui.configure(patch, "user")


def test_configure_merges_by_section_and_null_takes_a_key_out(st):
    ui = make_ui(st)
    ui.configure({"keys": {"f2": "none", "f7": "app:a"}, "layout": {"web": "desktop", "side": 40}}, "user")
    ui.configure({"keys": {"f7": None}, "layout": {"side": None}}, "user")
    assert ui.doc["config"] == {"keys": {"f2": "none"}, "layout": {"web": "desktop"}}
    ui.configure({"keys": {"f2": None}, "layout": None}, "user")
    assert ui.doc["config"] == {} and ui.keys() == U.DEFAULT_KEYS
    assert ui.configure({"keys": {"f2": None}}, "user") is False              # nothing to change: no write


def test_a_changelog_reason_is_one_printable_line(st):
    ui = make_ui(st)
    ui.change(lambda d: d["config"].update(autostart=["a"]), "user", "line one\nline two\x07 " + "x" * 400)
    m = M.Manifest.decode(L.read_layer(path_of(st, "ui")).manifest)
    assert "\n" not in m.changelog[0].reason and m.changelog[0].reason.isprintable() and len(m.changelog[0].reason) <= 200


# ---------------------------------------------------------------- the real tmk.apps
def test_the_real_apps_module_accepts_a_minimal_app_and_refuses_a_bad_one(st):
    apps = pytest.importorskip("tmk.apps")
    ui = U.UILayer(st, H)
    ui.put_app("hi", {"title": "Hi", "state": {}, "view": [{"type": "text", "text": "hi"}]}, "user")
    assert list(ui.apps()) == ["hi"] and make_ui(st).apps().keys() == {"hi"}
    with pytest.raises(U.UILayerError):
        ui.put_app("bad", {"title": "Bad", "nonsense": 1}, "user")
    assert apps.AppError.__mro__[1] is ValueError and list(U.UILayer(st, H).apps()) == ["hi"]


# ---------------------------------------------------------------- review of #27: M7 and M8
@both
def test_m7_an_undo_whose_layer_cannot_be_written_leaves_the_file_the_history_and_memory_as_they_were(st, kind, monkeypatch):
    _, make, step = KINDS[kind]
    layer = make(st)
    for i in (1, 2, 3, 4):
        step(layer, i)
    before, doc = files(st), layer.doc
    with monkeypatch.context() as m:                                         # history.tmk has the undo ahead; then the layer cannot be written
        m.setattr(layer._file, "save", lambda *a, **k: (_ for _ in ()).throw(OSError(5, "Input/output error")))
        with pytest.raises(LL.LiveError, match="could not be written"):
            layer.undo("user")
    assert files(st) == before and layer.doc == doc and make(st).doc == doc      # history.tmk too, byte for byte: nothing was taken back
    assert layer.poll() is False and layer.doc == doc and not layer.journal().changes()[-1]["undone"]
    assert layer.undo("user") and make(st).doc == layer.doc != doc                # and the undo works once the disk does


@both
def test_m8_a_full_disk_during_a_change_costs_no_rollback_slot(st, kind, monkeypatch):
    _, make, step = KINDS[kind]
    layer = make(st)
    for i in (1, 2, 3, 4):
        step(layer, i)
    before, doc = files(st), layer.doc
    assert len(layer.journal().changes()) == 4
    with monkeypatch.context() as m:
        m.setattr(L.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "No space left on device")))      # the new bytes cannot be made safe
        with pytest.raises(LL.LiveError, match="could not be written"):
            step(layer, 5)
    assert files(st) == before and layer.doc == doc       # the oldest slot is still there, and the newest is still the one before the file


def test_m9_a_config_value_of_a_newer_build_is_kept_and_not_used_and_takes_no_app_with_it(st):
    ui = make_ui(st)
    ui.put_app("a", APP, "user")
    doc = ui.doc
    doc["config"] = {"keys": {"f2": "apps", "f3": "newthing"}, "layout": {"side": 99, "web": "desktop"}, "wallpaper": "dots", "autostart": ["a"]}
    ui._file.save(doc, "user", "a newer build wrote this")
    again = make_ui(st)
    assert set(again.apps()) == {"a"} and not [f for f in os.listdir(st.path) if ".corrupt-" in f]        # nothing was set aside
    assert again.config["keys"]["f2"] == "apps" and again.config["keys"]["f3"] == "canvas" and again.config["layout"] == {"web": "desktop", "side": None, "panes": []}
    assert again.config["autostart"] == ["a"] and all(x in again.note for x in ("keys.f3", "layout.side", "wallpaper"))
    again.configure({"keys": {"f4": "none"}}, "user")                                                  # the layer can still be changed ...
    assert again.doc["config"]["keys"]["f3"] == "newthing" and again.doc["config"]["wallpaper"] == "dots"      # ... and keeps what it cannot use
    with pytest.raises(U.UILayerError, match="a key is a name"):
        again.configure({"keys": {"Bad Key": "help"}}, "user")                                         # a new bad value is still refused


# ---- second review of #27 -----------------------------------------------------------------------------------------------------------------------
def test_r5_a_definition_taken_back_from_a_rollback_slot_is_checked_but_not_tried_again(st):
    ui = make_ui(st)
    ui.put_app("a", APP, "user")
    ui.put_app("a", {**APP, "title": "Two"}, "user")
    tried = []
    ui._trial = lambda defn: tried.append(defn["title"]) or ["too slow now"]      # a trial that would refuse anything (a loaded machine, a changed limit)
    assert ui.revert("a") is True and ui.apps()["a"].definition["title"] == "Hi" and tried == []
    with pytest.raises(U.UILayerError, match="trial failed"):
        ui.put_app("a", {**APP, "title": "Three"}, "user")                  # a new definition is still tried
    ui._validate = lambda defn: (_ for _ in ()).throw(ValueError("this build refuses it"))
    with pytest.raises(U.UILayerError, match="this build refuses it"):      # a slot's definition is still validated: a build that no longer takes it refuses the revert
        ui.revert("a")


def test_a_key_is_mapped_with_the_app_in_one_change_only_when_nobody_said_anything_of_it(st):
    ui = make_ui(st)
    ui.configure({"keys": {"f8": "apps"}}, "user")
    ui.put_app("a", APP, "host", key="f9")
    ui.put_app("b", APP, "host", key="f8")           # the user mapped it: not taken
    ui.put_app("c", APP, "host", key="f3")           # it has a default: not taken
    assert ui.keys()["f9"] == "app:a" and ui.keys()["f8"] == "apps" and ui.keys()["f3"] == "canvas"
    ui.undo("user")
    ui.undo("user")
    assert "a" in ui.apps() and ui.keys()["f9"] == "app:a"
    ui.undo("user")
    assert "a" not in ui.apps() and ui.keys()["f9"] == "none"             # one undo takes back the app and its key together


def test_r5_a_config_value_this_build_cannot_use_does_not_make_the_install_of_an_app_fail(st):
    ui = make_ui(st)
    doc = ui.doc
    doc["config"] = {"keys": 5}
    ui._file.save(doc, "user", "a newer build wrote this")
    again = make_ui(st)
    assert again.config["keys"]["f9"] == "none"
    again.put_app("a", APP, "host", key="f9")        # the config's keys is not an object: it is kept as it is, and the key is not mapped
    assert "a" in again.apps() and again.doc["config"] == {"keys": 5} and again.keys()["f9"] == "none"


# ---------------------------------------------------------------- third core review
@both
def test_c3_each_undo_names_the_change_it_takes_back_not_the_undo_before_it(st, kind):
    _, make, step = KINDS[kind]
    layer, reasons = make(st), []
    for i in (1, 2, 3):
        step(layer, i)
        reasons.append(M.Manifest.decode(L.read_layer(path_of(st, kind)).manifest).changelog[0].reason)
    said = [layer.undo("user") for _ in range(2)]      # the first change has no slot: it was written to a file that did not exist
    assert said == [f"undid: {reasons[2]}", f"undid: {reasons[1]}"]


def test_c2_a_change_checks_only_the_apps_it_changes(st):
    """32 apps of 64 KB took 6 s to check again for one `:key`: an entry whose definition is unchanged is kept as it is."""
    seen = []

    def counting(defn):
        seen.append(defn["title"])
        fake_validate(defn)
    ui = U.UILayer(st, H, validate=counting, trial=fake_trial)
    for i in range(5):
        step_ui(ui, i)
    seen.clear()
    ui.configure({"keys": {"f7": "app:a1"}}, "user")
    assert seen == []
    step_ui(ui, 2)
    assert seen == []                                           # nothing changed: nothing is written, nothing is checked
    ui.put_app("a3", {**APP, "title": "Three"}, "user")
    assert sorted(seen) == ["Three", "Three"]                   # once for the change, once for what is offered
    seen.clear()
    ui.put_app("a3", {**APP, "title": "Three"}, "host")      # the same definition by another author: the entry is new, its definition is not checked again
    assert seen == [] and ui.apps()["a3"].by == "host"
    assert {n: e.definition["title"] for n, e in ui.apps().items()}["a4"] == "App 4"


# ---------------------------------------------------------------- fourth core review
def test_d1_a_per_change_layer_keeps_every_change_in_its_changelog_so_each_undo_names_its_own(st):
    ui = make_ui(st)
    for title in ("One", "Two", "Three"):
        ui.put_app("a1", {**APP, "title": title}, "user")           # "added a1", then "changed a1" twice: equal reasons, one author
    log = M.Manifest.decode(L.read_layer(path_of(st, "ui")).manifest).changelog
    assert [e.reason for e in log] == ["changed a1", "changed a1", "added a1"]
    assert [ui.undo("user") for _ in range(2)] == ["undid: changed a1", "undid: changed a1"]
    assert ui.apps()["a1"].definition["title"] == "One"


def test_d1_a_layer_that_saves_after_every_line_still_merges_equal_reasons(st):
    layer = J.JsonLayer(st, "x.tmk", L.LayerType.PACK, H, lambda d: True, dict, "s", (), slots=False)
    for i in range(3):
        layer.save({"i": i}, "host", "saved a change")
    assert len(M.Manifest.decode(L.read_layer(layer.path).manifest).changelog) == 1


def test_d4_same_json_tells_one_from_true_and_from_one_point_zero():
    assert J.same_json({"a": [1, "x"]}, {"a": [1, "x"]}) and J.same_json({"b": 1, "a": 2}, {"a": 2, "b": 1})
    assert not J.same_json(1, True) and not J.same_json({"n": 1}, {"n": True}) and not J.same_json([1], [1.0])
    assert not J.same_json(float("nan"), float("nan")) and not J.same_json({1, 2}, {1, 2})      # what is no JSON is the same as nothing


def test_d4_a_definition_that_differs_only_in_the_type_of_a_value_is_checked_and_stored_as_it_is(st):
    seen = []

    def validate(defn):
        seen.append(defn["state"]["n"])
        if defn["state"]["n"] is True:
            raise ValueError("n must be a number")
    ui = U.UILayer(st, H, validate=validate, trial=fake_trial)
    ui.put_app("a1", {**APP, "state": {"n": 1}}, "user")
    seen.clear()
    with pytest.raises(U.UILayerError, match="n must be a number"):
        ui.put_app("a1", {**APP, "state": {"n": True}}, "user")           # == took it for the same definition: unchecked, and not stored
    assert True in seen and ui.apps()["a1"].definition["state"]["n"] == 1
    assert make_ui(st).put_app("a1", {**APP, "state": {"n": 1.0}}, "user") is True
    assert repr(make_ui(st).apps()["a1"].definition["state"]["n"]) == "1.0"


def test_a_pin_name_is_one_definition_for_the_layer_the_cockpit_and_the_web_server():
    from tmk import cockpit, webui
    assert cockpit._PIN is U.PIN_NAME
    for name, ok in (("todo", True), ("a-b_9", True), ("x" * 40, True), ("x" * 41, False), ("Todo", False), ("a.b", False), ("", False), ("a\n", False)):
        assert bool(U.PIN_NAME.fullmatch(name)) is ok and bool(webui._APP.fullmatch(f"pin:{name}")) is ok, name
