"""The top bar is the shipped panel app `topbar` (packs/apps/src/topbar): the one table of panel apps, what only the shipped app may have, its clock, what a panel that binds the machine's readings can still do, and
that the terminal draws no part of it. No page: tests/test_desk_topbar.py draws it."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

pytest.importorskip("textual")
from test_desktop import world  # noqa: F401 - the fixture of a desktop with no cockpit around it
from test_tui import home, run, until  # noqa: F401
from test_tui_windows import world as tui_world  # noqa: F401

from tmk import apps as A
from tmk import tui
from tmk.uilayer import UILayerError

NOW = 1_700_000_000.0
VIEW = [{"type": "text", "text": "x"}]


def topbar(**state):
    return A.Instance("topbar", {**A.bundled()["topbar"], "state": {**A.bundled()["topbar"]["state"], **state}}, clock=lambda: NOW)


def test_one_table_names_the_panel_apps_and_the_kind_of_each():
    assert A.PANELS == {"dock": "dock", "topbar": "top"}
    d = A.bundled()["topbar"]
    assert d["panel"] == "top" and A.bundled()["dock"]["panel"] == "dock" and "face" in d
    assert A.validate_app(d) and A.validate_app({"title": "T", "view": VIEW, "panel": "top"})
    for bad in ("bottom", "topbar", "", None, ["top"]):
        with pytest.raises(A.AppError, match="panel"):
            A.validate_app({"title": "T", "view": VIEW, "panel": bad})


def test_the_shipped_topbar_passes_its_own_checks():
    assert A.trial(A.bundled()["topbar"]) == []
    assert set(A.bundled()["topbar"]["state"]) == {"height", "clockfmt", "autohide", "time", "right", "menus"}      # (`clock` is a function of the language: it cannot be the name of a variable)


def test_the_clock_is_the_os_clock_in_the_format_of_the_state_file():
    inst = topbar()
    inst.start({})
    inst.tick({})
    assert inst.state["time"] == time.strftime("%a %d %b %H:%M", time.localtime(NOW))
    inst.state["clockfmt"] = "%H:%M:%S"
    inst.tick({})
    assert inst.state["time"] == time.strftime("%H:%M:%S", time.localtime(NOW))


def test_only_the_shipped_apps_have_a_panel_and_only_of_their_own_kind(world):  # noqa: F811
    ui = world().desk.ui
    for name, kind in (("fake", "top"), ("fake", "dock"), ("dock", "top"), ("topbar", "dock")):
        with pytest.raises(UILayerError, match="only the apps that ship"):
            ui.put_app(name, {"title": "Fake", "panel": kind, "view": VIEW}, "user")
    assert "fake" not in ui.apps()
    ui.put_app("topbar", {**A.bundled()["topbar"], "about": "mine"}, "user")      # the person's own edit of it keeps its kind
    assert ui.apps()["topbar"].definition["panel"] == "top"


def test_the_desktop_opens_the_topbar_as_a_panel_that_is_in_no_list_and_cannot_be_closed(ck):
    desk = ck.desktop
    bar = desk._named("topbar")
    assert bar is not None and bar.panel == "top" and desk._named("dock").panel == "dock"
    assert "topbar" not in desk.names() and all(w["name"] not in ("dock", "topbar") for w in desk.apps()) and "topbar" not in ck.desktop.listing()
    assert desk.close("topbar") is False and desk.close(bar.id) is False and desk.close("all") is False and desk.is_panel("topbar")
    assert {w["name"]: w["panel"] for w in desk.snapshot()["windows"] if w.get("panel")} == {"dock": "dock", "topbar": "top"}


def test_a_topbar_that_web_text_shaped_is_a_plain_window(ck):
    ck.desktop.ui.put_app("topbar", {**A.bundled()["topbar"]}, "brain:x", web=True)
    ck.desktop.sync()
    assert ck.desktop._named("topbar").panel == "" and "topbar" in ck.desktop.names()


# ---- what a panel that shows the machine can still do (AGENTS.md rule 16: an app that binds host.* cannot ask, fetch or run a visible line) ----------------------------------------------------
def bound(sources, do):
    """The topbar of the shipped state with these data bindings and a handler `go` that does `do`."""
    return {**A.bundled()["topbar"], "data": {n: s for n, s in zip(("a", "b", "c", "d", "e"), sources, strict=False)},
            "on": {**A.bundled()["topbar"]["on"], "go": {"do": do}}}


HOST = ["host.cpu", "host.mem", "host.net"]
FACTS = ["tmk.telemetry", "tmk.brains"]


@pytest.mark.parametrize("do", [[{"set": {"time": "=str(a)"}}], [{"run": "cat /etc/hostname", "into": "time"}], [{"open": "calc"}], [{"close": True}]])
def test_a_topbar_that_binds_host_readings_still_has_buttons_that_set_open_close_and_read_quietly(do):
    assert A.validate_app(bound(HOST + FACTS, do))
    assert A.trial(bound(HOST + FACTS, do)) == []


@pytest.mark.parametrize("do", [[{"ask": "what is up"}], [{"fetch": "https://example.com", "into": "time"}], [{"run": "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle"}]])
def test_but_not_ask_fetch_or_a_visible_line(do):
    with pytest.raises(A.AppError, match="binds host data"):
        A.validate_app(bound(HOST, do))


@pytest.mark.parametrize("do", [[{"ask": "what is up"}], [{"run": "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle"}]])
def test_the_facts_tmk_telemetry_and_tmk_brains_do_not_make_it_a_host_app(do):
    assert A.validate_app(bound(FACTS, do))


# ---- the terminal ------------------------------------------------------------------------------------------------------------------------
def test_the_terminal_draws_no_part_of_a_top_panel(tui_world):  # noqa: F811
    w = tui_world("calc")
    w.desk.panels()
    assert {x["name"]: x["panel"] for x in w.desk.snapshot()["windows"] if x.get("panel")} == {"dock": "dock", "topbar": "top"}

    async def go():
        app = tui.Tui(w.ck)
        async with app.run_test(size=(120, 35)) as pilot:
            await until(pilot, lambda: app.desk is not None and [p.wname for p in app.desk.panes.values()] == ["calc"], "only the calculator")
            await pilot.pause(0.3)      # (a pane for a panel would come in this time)
            assert [p.wname for p in app.desk.panes.values()] == ["calc"]
    run(go())
