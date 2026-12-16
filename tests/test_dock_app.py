"""The Dock's list is the shipped panel app `dock` (9d): its handlers and its clock, the `panel` key, and what the desktop does with a panel app. No page: tests/test_desk_dock.py draws it."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tmk import apps as A
from tmk.security import Trust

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
    assert inst.state["tiles"] == [TERM, "tmk-a", "tmk-b", "tmk-c"] and "tmk-c" in inst.state["offered"]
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
    assert inst.state["tiles"] == [TERM, "tmk-calc", "tmk-zed"] and inst.state["c"] == 2 and inst.state["d"] == -1
    before = dict(inst.state)
    walk(inst, apps, 4)      # quiet: nothing changes, so no frame goes out
    assert inst.state == before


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


def test_the_state_of_the_dock_is_the_files_a_line_reads_and_writes(ck):
    assert ck.desktop.flush()
    assert ck.runtime.run("cat /apps/dock/state/tiles")["text"].strip() == f'["{TERM}"]'
    ck.submit(f'echo ["{TERM}","tmk-calc"] > /apps/dock/state/tiles')
    assert ck.desktop.flush()
    assert ck.desktop._named("dock").inst.state["tiles"] == [TERM, "tmk-calc"]


def test_a_line_that_read_web_text_writes_the_dock_as_it_writes_any_state_and_the_dock_goes_web(ck):
    """Not held, whatever the level: an app's state is written, labelled web, and the app that reads it is lowered (the rule of every /apps state). The page draws only ids it knows (tests/test_desk_dock.py)."""
    ck.runtime.put_files({"/notes/page.txt": b"hello"}, parents=True)
    ck.gate.labels.mark("/notes/page.txt", Trust.WEB)
    ck.submit('cat /notes/page.txt; echo ["tmk-evil"] > /apps/dock/state/tiles')
    assert ck.desktop.flush()
    inst = ck.desktop._named("dock").inst
    assert inst.state["tiles"] == ["tmk-evil"] and inst.trust == Trust.WEB and ck.gate.labels.of("/apps/dock/state/tiles") == Trust.WEB
    assert ck.desktop._named("dock").panel == "dock"      # (what web text wrote into its state does not make it a window)


def test_web_text_never_makes_a_panel(ck):
    ck.desktop.ui.put_app("fake", {"title": "Fake", "panel": "dock", "view": [{"type": "text", "text": "x"}]}, "brain:x", web=True)
    ck.desktop.open("fake")
    assert "fake" in ck.desktop.names() and any(a["name"] == "fake" for a in ck.desktop.apps())      # a window like any other, in the list
    assert ck.desktop.close("fake") and "fake" not in ck.desktop.names()
