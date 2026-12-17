"""The Dock's list is the shipped panel app `dock` (9d): its handlers and its clock, the `panel` key, and what the desktop does with a panel app. No page: tests/test_desk_dock.py draws it."""
import json
import os
import sys
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_desktop import world  # noqa: F401 - the fixture of a desktop with no cockpit around it

from tmk import apps as A
from tmk.security import Trust
from tmk.uilayer import UILayerError

TERM = "tmk-os-terminal"


def row(name, installed=True):
    return {"name": name, "title": name, "about": "", "icon": "", "key": None, "installed": installed, "open": False, "by": "host", "web": False}


def dock(apps, **state):
    inst = A.Instance("dock", {**A.bundled()["dock"], "state": {**A.bundled()["dock"]["state"], **state}})
    inst.start({"apps": apps})
    return inst


def call(inst, name, **values):
    inst.call(name, values, inst.epoch)


def walk(inst, apps, ticks=6):
    for _ in range(ticks):
        inst.tick({"apps": apps})


def test_the_panel_key_is_dock_and_nothing_else():
    d = {"title": "T", "view": [{"type": "text", "text": "x"}]}
    assert A.validate_app({**d, "panel": "dock"})
    for bad in ("hidden", "left", "", None, ["dock"]):
        with pytest.raises(A.AppError, match="panel"):
            A.validate_app({**d, "panel": bad})


def test_pin_unpin_and_move_change_the_list_and_nothing_else():
    inst = dock([], tiles=[TERM, "tmk-a", "tmk-b"])
    call(inst, "pin", id="tmk-c", at=-1)
    assert inst.state["tiles"] == [TERM, "tmk-a", "tmk-b", "tmk-c"] and inst.state["offered"] == [TERM]      # a pin is the person's: it offers nothing
    call(inst, "pin", id="tmk-d", at=1)
    assert inst.state["tiles"] == [TERM, "tmk-d", "tmk-a", "tmk-b", "tmk-c"]
    call(inst, "pin", id="tmk-d", at=0)      # a tile that is there stays where it is
    assert inst.state["tiles"] == [TERM, "tmk-d", "tmk-a", "tmk-b", "tmk-c"]
    call(inst, "move", id="tmk-c", to=0)
    assert inst.state["tiles"] == ["tmk-c", TERM, "tmk-d", "tmk-a", "tmk-b"]
    call(inst, "move", id="tmk-c", to=-1)
    assert inst.state["tiles"] == [TERM, "tmk-d", "tmk-a", "tmk-b", "tmk-c"]
    call(inst, "move", id="tmk-c", to=9)      # past the end: the end
    call(inst, "move", id="tmk-zz", to=0)      # not a tile: nothing
    assert inst.state["tiles"] == [TERM, "tmk-d", "tmk-a", "tmk-b", "tmk-c"]
    call(inst, "unpin", id="tmk-a")
    call(inst, "unpin", id="tmk-a")
    assert inst.state["tiles"] == [TERM, "tmk-d", "tmk-b", "tmk-c"] and "tmk-a" not in inst.state["tiles"]


def test_a_handler_is_for_a_face_only_by_name_and_the_clock_is_not():
    inst = dock([])
    with pytest.raises(A.AppError):
        inst.call("tick", {}, inst.epoch)
    with pytest.raises(A.AppError):
        inst.call("pin", {"id": "tmk-a", "at": -1}, inst.epoch + 1)      # an older page


def test_an_installed_app_gets_one_tile_and_a_tile_that_was_taken_off_stays_off():
    apps = [row("calc"), row("sysmon", False), row("zed")]
    inst = dock(apps)
    walk(inst, apps)
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-zed"] and inst.state["offered"] == [TERM, "tmk-calc", "tmk-zed"]
    call(inst, "unpin", id="tmk-calc")
    walk(inst, apps, 12)
    assert inst.state["tiles"] == [TERM, "tmk-zed"] and "tmk-calc" in inst.state["offered"]


def test_the_installed_apps_are_found_among_the_ones_that_are_not_and_in_the_order_of_the_list():
    apps = [row("a", False), row("calc"), row("b", False), row("c", False), row("zed"), row("zz", False)]
    inst = dock(apps)
    walk(inst, apps, 12)
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-zed"] and not inst.state["walking"]
    before = dict(inst.state)
    walk(inst, apps, 4)      # quiet: nothing changes, so no frame goes out
    assert inst.state == before


def test_a_tile_the_person_pinned_for_an_app_that_is_listed_and_not_installed_stays_and_is_not_given_twice():
    apps = [row("calc"), row("sysmon", False)]
    inst = dock(apps)
    walk(inst, apps, 6)
    call(inst, "pin", id="tmk-sysmon", at=-1)      # the launcher lets the person pin an app that ships and is not installed
    apps = [*apps, row("zed")]      # another app is installed: the walk starts
    walk(inst, apps, 12)
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-sysmon", "tmk-zed"] and inst.state["offered"] == [TERM, "tmk-calc", "tmk-zed"]
    apps = [row("calc"), row("sysmon"), row("zed")]      # now it is installed: its tile is there, so it gets no second one
    walk(inst, apps, 12)
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-sysmon", "tmk-zed"] and inst.state["offered"] == [TERM, "tmk-calc", "tmk-zed", "tmk-sysmon"]
    apps = [row("calc"), row("sysmon", False), row("zed")]      # uninstalled: it was offered, so its tile and its offer go
    walk(inst, apps, 12)
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-zed"] and inst.state["offered"] == [TERM, "tmk-calc", "tmk-zed"]


def test_one_app_installed_as_another_is_removed_in_the_same_look_is_seen():
    apps = [row("a"), row("b", False), row("c", False)]
    inst = dock(apps)
    walk(inst, apps, 6)
    assert inst.state["tiles"] == [TERM, "tmk-a"]
    apps = [row("a", False), row("b"), row("c", False)]      # the same number of installed apps
    walk(inst, apps, 6)
    assert inst.state["tiles"] == [TERM, "tmk-b"]


def test_a_quiet_tick_changes_nothing_and_reads_the_apps_once():
    apps = [row("calc"), row("zed", False)]
    inst = dock(apps)
    walk(inst, apps, 8)
    before = json.dumps(inst.state, sort_keys=True)
    walk(inst, apps, 3)
    assert json.dumps(inst.state, sort_keys=True) == before and not inst.state["walking"]


def test_a_tile_and_an_offer_of_an_app_that_is_gone_leave_but_an_empty_list_of_apps_is_no_news():
    apps = [row("calc"), row("zed")]
    inst = dock(apps)
    walk(inst, apps)
    walk(inst, [], 12)      # the apps are not known (yet): nothing leaves
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-zed"]
    call(inst, "unpin", id="tmk-calc")
    walk(inst, [row("sysmon", False)], 12)      # a list that has no calc and zed
    assert inst.state["tiles"] == [TERM] and inst.state["offered"] == [TERM]
    walk(inst, apps, 12)      # installed again: a new app, offered again
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-zed"]


def test_a_file_that_names_what_is_no_app_is_cleaned_out_by_the_clock():
    apps = [row("calc")]
    inst = dock(apps, tiles=[TERM, "<img src=x>", "tmk-calc", "evil"], offered=[TERM, "tmk-calc"])
    walk(inst, apps, 12)
    assert inst.state["tiles"] == [TERM, "tmk-calc"]


def dock_open(ck):
    """The panel apps open at start on a thread of their own: wait for the dock and for its first state files."""
    for _ in range(500):
        if ck.desktop._named("dock") is not None and not ck.desktop._unopened_panels() and ck.desktop.flush() and "no such file" not in ck.runtime.run("cat /apps/dock/state/tiles")["text"]:
            return ck.desktop._named("dock")
        time.sleep(0.02)
    raise AssertionError("the dock did not open")


def session(tmp_path):
    from tmk import cockpit as C
    (tmp_path / "brains.toml").write_text("")
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=str(tmp_path / "brains.toml"), net=False, net_allow=[]))
    dock_open(ck)
    return ck


def test_the_state_of_the_dock_is_the_files_a_line_reads_and_writes(ck):
    dock_open(ck)
    assert ck.runtime.run("cat /apps/dock/state/tiles")["text"].strip() == f'["{TERM}"]'
    ck.submit(f"echo '[\"{TERM}\",\"tmk-calc\"]' > /apps/dock/state/tiles")
    assert ck.desktop.flush()
    assert ck.desktop._named("dock").inst.state["tiles"] == [TERM, "tmk-calc"]


def test_a_line_that_read_web_text_writes_the_dock_as_it_writes_any_state_and_the_dock_goes_web(ck):
    """A line the person typed that read web text and then wrote the tiles: the write goes through (the person's own act) but is labelled web, and the dock that reads it is lowered (the rule of every
    /apps state); the page draws only ids it knows (tests/test_desk_dock.py). It does not say what a line a brain wrote from web text may do: that is the gate's rule for /apps state, not the dock's."""
    dock_open(ck)
    ck.runtime.put_files({"/notes/page.txt": b"hello"}, parents=True)
    ck.gate.labels.mark("/notes/page.txt", Trust.WEB)
    ck.submit("""cat /notes/page.txt; echo '["tmk-evil"]' > /apps/dock/state/tiles""")
    assert ck.desktop.flush()
    inst = ck.desktop._named("dock").inst
    assert inst.state["tiles"] == ["tmk-evil"] and inst.trust == Trust.WEB and ck.gate.labels.of("/apps/dock/state/tiles") == Trust.WEB
    assert ck.desktop._named("dock").panel == "dock"      # (what web text wrote into its state does not make it a window)


def test_only_the_shipped_dock_has_a_panel_and_web_text_does_not_keep_it(ck):
    dock_open(ck)
    with pytest.raises(UILayerError, match="only the apps that ship"):
        ck.desktop.ui.put_app("fake", {"title": "Fake", "panel": "dock", "view": [{"type": "text", "text": "x"}]}, "user")
    with pytest.raises(UILayerError, match="only the apps that ship"):
        ck.desktop.ui.put_app("fake", {"title": "Fake", "panel": "dock", "view": [{"type": "text", "text": "x"}]}, "brain:x", web=True)
    assert "fake" not in ck.desktop.ui.apps() and ck.desktop._named("fake") is None
    assert ck.desktop._named("dock").panel == "dock"
    ck.desktop.ui.put_app("dock", {**A.bundled()["dock"]}, "brain:x", web=True)      # web text shaped the dock itself: it is a window like any other
    ck.desktop.sync()
    assert ck.desktop._named("dock").panel == "" and "dock" in ck.desktop.names()


def test_the_dock_is_in_no_history_so_undo_takes_back_the_persons_last_change_and_a_restart_keeps_the_tiles(tmp_path):
    ck = session(tmp_path)
    try:
        assert "dock" not in ck.desktop.ui.apps()      # it runs from its shipped definition: nothing was installed, so nothing is in the history
        ck.submit("echo app:sysmon > /etc/keys/f7")
        ck.submit(f"echo '[\"{TERM}\",\"tmk-calc\"]' > /apps/dock/state/tiles")
        assert ck.desktop.flush() and ck.desktop._named("dock").inst.state["tiles"] == [TERM, "tmk-calc"]
    finally:
        ck.close()
    ck = session(tmp_path)      # a start on a state that holds the person's changes
    try:
        assert json.loads(ck.runtime.run("cat /apps/dock/state/tiles")["text"]) == [TERM, "tmk-calc"]
        assert ck.desktop.ui.keys().get("f7") == "app:sysmon"
        ck.submit(":undo")
        assert ck.desktop.flush()
        assert ck.desktop.ui.keys().get("f7") != "app:sysmon"      # the person's last change is what went
        dock = ck.desktop._named("dock")
        assert dock is not None and dock.panel == "dock" and dock.inst.state["tiles"] == [TERM, "tmk-calc"]
    finally:
        ck.close()
    ck = session(tmp_path)      # and a restart keeps the tiles
    try:
        assert json.loads(ck.runtime.run("cat /apps/dock/state/tiles")["text"]) == [TERM, "tmk-calc"]
    finally:
        ck.close()


def test_a_panel_that_web_text_shaped_does_not_start_and_the_dock_is_no_window_of_the_cap(world):  # noqa: F811
    w = world()
    w.desk.ui.put_app("dock", {"title": "Dock", "panel": "dock", "view": [{"type": "text", "text": "x"}]}, "brain:x", web=True)      # a dock that web text made: no start of its own
    w.desk.panels()
    assert w.desk._named("dock") is None
    w.desk.ui.remove_app("dock", "user")
    w.desk.sync()
    w.desk.panels()
    assert w.desk._named("dock") is not None and w.desk.names() == frozenset()      # the shipped dock, and not a window
    for n in range(16):      # MAX_WINDOWS of the person's own
        w.desk.ui.put_app(f"a{n}", {"title": f"A{n}", "view": [{"type": "text", "text": "x"}]}, "user")
        w.desk.open(f"a{n}")
    with pytest.raises(ValueError, match="16 windows are open"):
        w.desk.ui.put_app("extra", {"title": "E", "view": [{"type": "text", "text": "x"}]}, "user")
        w.desk.open("extra")


def test_a_dock_edit_that_cannot_be_drawn_closes_it_and_its_undo_brings_the_shipped_dock_back_with_its_tiles(tmp_path):
    """The Dock is a face the person edits: an edit that cannot be drawn, with no earlier definition to go back to, closes its window; the `:undo` of that edit opens it again (a sync that finds
    a panel app with no window and no entry of the person's), with the tiles it had."""
    ck = session(tmp_path)
    try:
        ck.submit(f"echo '[\"{TERM}\",\"tmk-calc\"]' > /apps/dock/state/tiles")
        assert ck.desktop.flush()
        ck.desktop.ui.put_app("dock", {"title": "Dock", "panel": "dock", "state": {"tiles": ["tmk-x"]}, "data": {"apps": "tmk.apps"}, "view": [{"type": "text", "text": '=1 / sum(col(apps, "installed"))'}]}, "user")      # (the sample of the apps has one installed; this session has none: the trial passes, the draw does not)
        ck.desktop.sync()
        assert ck.desktop._named("dock") is None
        ck.submit(":undo")
        assert (dock := ck.desktop._named("dock")) is not None and dock.panel == "dock" and "dock" not in ck.desktop.ui.apps() and "face" in dock.defn
        assert dock.inst.state["tiles"] == [TERM, "tmk-calc"] and json.loads(ck.runtime.run("cat /apps/dock/state/tiles")["text"]) == [TERM, "tmk-calc"]
    finally:
        ck.close()


def test_a_dock_that_web_text_shaped_is_closed_and_opened_again_as_a_window_and_its_undo_sorts_it_back(ck):
    """A window keeps its id when its edit turns it into a plain window (or back): the page must be told to sort it anew, or it keeps what it drew as the other (the Dock's powers on a web page's window)."""
    dock = dock_open(ck)
    got = []
    ck.desktop.subscribe(got.append)
    dock.sent = None
    ck.desktop._draw(dock)
    assert [m["panel"] for m in got if m["type"] == "frame" and m["win"] == dock.id] == ["dock"]      # (a frame says what the window is: the page takes it as the Dock's only then)
    got.clear()
    ck.desktop.ui.put_app("dock", {**A.bundled()["dock"]}, "brain:x", web=True)
    ck.desktop.sync()
    sorted_ = [m for m in got if m["type"] in ("close", "open")]
    assert [m["type"] for m in sorted_] == ["close", "open"] and sorted_[1]["win"]["win"] == dock.id and "panel" not in sorted_[1]["win"]
    assert not any("panel" in m for m in got if m["type"] == "frame")
    got.clear()
    ck.desktop.undo("user")
    sorted_ = [m for m in got if m["type"] in ("close", "open")]
    assert [m["type"] for m in sorted_] == ["close", "open"] and sorted_[1]["win"]["panel"] == "dock"


def test_a_dock_edit_that_starts_its_state_anew_is_sorted_by_the_page_as_well(ck, monkeypatch):
    """The restart (`fresh`: the kept state cannot be drawn, so the retry keeps none) is a way of reloading too: the close and the open must go out in it, in both directions."""
    dock = dock_open(ck)
    inst, undrawable, once = dock.inst, type(dock.inst).undrawable, []

    def forced(self):      # (the kept state cannot be drawn, once: the retry with `keep=False` can)
        return "forced" if self is inst and not once and not once.append(1) else undrawable(self)
    got = []
    ck.desktop.subscribe(got.append)
    monkeypatch.setattr(type(inst), "undrawable", forced)
    ck.desktop.ui.put_app("dock", {**A.bundled()["dock"], "about": "changed"}, "brain:x", web=True)      # (a new definition, not the trust alone)
    ck.desktop.sync()
    assert once and [m["type"] for m in got if m["type"] in ("close", "open")] == ["close", "open"] and "panel" not in next(m for m in got if m["type"] == "open")["win"]
    got.clear()
    once.clear()
    ck.desktop.undo("user")
    assert once and [m["type"] for m in got if m["type"] in ("close", "open")] == ["close", "open"] and next(m for m in got if m["type"] == "open")["win"]["panel"] == "dock"


def test_a_good_write_of_the_dock_opens_it_again_after_a_bad_edit_closed_it(tmp_path):
    """The `:undo` of a bad edit is not the only way back: the next edit that can be drawn opens the Dock too (a sync that sees its definition change)."""
    ck = session(tmp_path)
    try:
        bad = {"title": "Dock", "panel": "dock", "state": {"tiles": ["tmk-x"]}, "data": {"apps": "tmk.apps"}, "view": [{"type": "text", "text": '=1 / sum(col(apps, "installed"))'}]}
        ck.desktop.ui.put_app("dock", bad, "user")
        ck.desktop.sync()
        assert ck.desktop._named("dock") is None
        ck.desktop.sync()      # (a sync that sees nothing new leaves it closed: the bad entry stands)
        assert ck.desktop._named("dock") is None
        ck.desktop.ui.put_app("dock", {**bad, "state": {"tiles": ["tmk-y"]}}, "user")      # (a second edit that cannot be drawn: it stays closed too)
        ck.desktop.sync()
        assert ck.desktop._named("dock") is None
        ck.desktop.ui.put_app("dock", {**A.bundled()["dock"]}, "user")
        ck.desktop.sync()
        assert (dock := ck.desktop._named("dock")) is not None and dock.panel == "dock"
    finally:
        ck.close()
