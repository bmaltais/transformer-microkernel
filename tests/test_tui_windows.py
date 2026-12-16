"""The app windows of the terminal (tmk/tui_windows.py, tmk/tui_blocks.py): the real Tui with a real Desktop (tests/test_desktop.py's World: the layers
in a scratch state dir, a fake clock, fake data sources), driven by Textual's pilot. No kernel, no brain, no terminal."""
import asyncio
import contextlib
import functools
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from rich.cells import cell_len
from rich.style import Style
from test_desktop import World, panes_app, tables_app, trees_app
from test_tui import FakeCockpit, home, run, until  # noqa: F401
from textual import events
from textual.widgets import Button, DataTable, Input

from tmk import panels, tui, tui_blocks, tui_windows, ui_schema
from tmk.style import parse_setting

G = 2 ** 30
THEMED = {**panels.PLAIN_INK, "raised": "#222233", "accent": "#88aaff", "dim": "#778899", "ok": "#99cc99"}
HOST = {"host.cpu": {"total": 37.5, "cores": [12.0, 55.5, 81.0, 4.5], "load": [0.5, 0.4, 0.3], "freq": 3400.0, "name": "cpu"},
        "host.mem": {"total": 16 * G, "used": 6 * G, "available": 9 * G, "percent": 37.5, "swap_total": 2 * G, "swap_used": G // 4, "swap_percent": 12.5},
        "host.disk": {"total": 500 * G, "used": 200 * G, "percent": 40.0, "read": 1_200_000, "write": 350_000},
        "host.net": {"up": 12_000, "down": 480_000, "sent": 3 * G, "received": 9 * G},
        "host.procs": [[1, "systemd", 0.1, 12_000_000], [42, "tmk", 18.5, 900_000_000], [77, "firefox", 9.2, 2_500_000_000]],
        "host.gpu": {"name": "gpu", "percent": 22.0, "mem_used": 2 * G, "mem_total": 24 * G, "temp": 51.0, "power": 120.0},
        "host.info": {"name": "box", "system": "Linux", "uptime": 93784}}


async def hit(pilot, widget):
    """A click that lands on `widget`: while a window still finds its place the pointer may come down beside it, and that click is aimed again."""
    for _ in range(50):
        if await pilot.click(widget):
            return
        await pilot.pause(0.05)
    raise AssertionError(f"no click landed on {widget}")


async def settle(pilot, least):
    """At least `least` seconds (for what must not happen), then until no widget comes, goes or moves between two looks: a busy machine needs longer."""
    def look():
        return [(id(w), w.region) for w in pilot.app.screen.query("*")]
    await pilot.pause(least)
    seen = [look()]

    def at_rest():
        seen.append(look())
        return seen[-1] == seen[-2]
    await until(pilot, at_rest, "the screen to rest")


@contextlib.asynccontextmanager
async def desktop(world, size=(120, 35), **kw):
    """The Tui on a world's cockpit, with every window that is open already drawn and at rest: a widget that has no place yet is at 0,0, and a
    click on it would land on the transcript."""
    app = tui.Tui(world.ck, **kw)
    async with app.run_test(size=size) as pilot:
        await until(pilot, lambda: app.desk is not None and len(app.desk.panes) == len(world.desk.snapshot()["windows"]), "the windows")
        await settle(pilot, 0.1)
        await until(pilot, lambda: all(any(w.region for w in p.widgets.values()) for p in app.desk.panes.values()), "the layout")
        yield app, pilot


@pytest.fixture
def world(tmp_path):
    made = []

    def make(*apps):
        w = World(tmp_path, ())
        made.append(w)
        w.sources.values.update(HOST)
        for a in apps:
            w.desk.open(a)
        return w
    yield make
    for w in made:
        w.ck.close()


def pane(app, name):
    return next(p for p in app.desk.panes.values() if p.wname == name)


def block_text(w, wid):
    return w.text(wid)


# ---- the bar and the keys ----------------------------------------------------------------------------------------------------------------
def test_the_bar_is_todays_plus_apps_and_follows_ui_tmk_live_and_a_key_opens_focuses_and_closes_an_app(world):
    w = world()

    async def go():
        async with desktop(w) as (app, pilot):
            assert [k.key for k in app.query(tui.Key)] == ["f1", "f2", "f3", "f4", "f5", "f6", "f10"]
            w.desk.ui.configure({"keys": {"f7": "app:calc", "f2": "none"}}, "user"); w.desk.sync()
            await until(pilot, lambda: [k.key for k in app.query(tui.Key)] == ["f1", "f3", "f4", "f5", "f6", "f7", "f10"], "the new bar")
            assert next(k for k in app.query(tui.Key) if k.key == "f7").name == "app:calc"
            await pilot.press("f2")                                   # unbound now: nothing opens
            await pilot.press("f7")
            await until(pilot, lambda: app.desk.panes, "the calculator")
            await until(pilot, lambda: app.desk.has_focus(pane(app, "calc")), "its focus")
            await pilot.press("escape")
            assert app.focused is app.query_one(tui.Prompt) and app.desk.panes
            await pilot.press("f7")                                   # open, not focused: focus it
            await until(pilot, lambda: app.desk.has_focus(pane(app, "calc")), "the focus back")
            await pilot.press("f7")                                   # focused: close it
            await until(pilot, lambda: not app.desk.panes and not w.desk.snapshot()["windows"], "the close")
    run(go())


def test_a_bar_rebuild_that_a_newer_one_cancels_leaves_no_dead_key_and_the_pilot_does_not_wait_for_one(world):
    """The second rebuild lands at every step of the first one's removal of the old keys, counted in turns of the event loop: no clock, no load."""
    w = world()

    async def go():
        async with desktop(w) as (app, pilot):
            for steps in range(12):
                app.configure({**w.ui.config, "keys": {**w.ui.keys(), "f9": "none"}})
                for _ in range(steps):
                    await asyncio.sleep(0)
                idle = asyncio.create_task(pilot.pause(0))            # what the test that timed out was doing
                await asyncio.sleep(0)
                app.configure({**w.ui.config, "keys": {**w.ui.keys(), "f9": "app:calc"}})
                await asyncio.wait_for(idle, 5)
                await until(pilot, lambda: [k.key for k in app.query(tui.Key) if k.is_running] == ["f1", "f2", "f3", "f4", "f5", "f6", "f9", "f10"],
                            f"the newer bar, {steps} steps")
                assert len(app.query(tui.Key)) == 8, steps
    run(go())


@pytest.mark.parametrize("change", ["bar", "panel"])
def test_leaving_while_the_bar_or_a_panel_is_rebuilt_is_not_an_error(world, change):
    w = world()

    async def go():
        for steps in range(8):
            app = tui.Tui(w.ck)
            async with app.run_test(size=(120, 35)) as pilot:         # its end raises what the app ended with
                await app.show_panel("help")
                await pilot.pause(0)
                app.run_worker(app.rebuild_bar if change == "bar" else functools.partial(app.show_panel, "apps"))
                for _ in range(steps):
                    await asyncio.sleep(0)
                app.exit()
                await asyncio.sleep(0.02)
    run(go())


def test_a_test_pane_is_not_a_name_the_bar_calls_hidden_or_open():
    import types
    pane = lambda wid, name, test: types.SimpleNamespace(wid=wid, wname=name, docked=False, win={"test": test})
    desk = types.SimpleNamespace(panes={1: pane(1, "go", False), 2: pane(2, "go", True), 3: pane(3, "other", True)}, geo={i: types.SimpleNamespace(hidden=True) for i in (1, 2, 3)})
    assert tui_windows.Desk.hidden(desk) == {"go"} and tui_windows.Desk.names(desk) == {"go"}      # (the test windows of a brain's `use` are in neither)


def test_a_cockpit_without_a_desktop_keeps_todays_screen():
    async def go():
        app = tui.Tui(FakeCockpit())
        async with app.run_test(size=(100, 30)) as pilot:
            await settle(pilot, 0.1)
            assert app.desk is None and not app.query("#dock") and [k.key for k in app.query(tui.Key)] == ["f1", "f3", "f10"]
            await pilot.press("f6", "f7")
            assert app.panel is None
    run(go())


def test_f2_f4_and_f5_open_the_telemetry_brains_and_layers_apps_and_the_key_bar_names_them(world):
    w = world()

    async def go():
        async with desktop(w) as (app, pilot):
            labels = {k.key: k.label for k in app.query(tui.Key)}
            assert "Telemetry" in labels["f2"] and "Brains" in labels["f4"] and "Layers" in labels["f5"]
            for key, name in (("f2", "telemetry"), ("f4", "brains"), ("f5", "layers")):
                await pilot.press(key)
                await until(pilot, lambda name=name: any(p.wname == name for p in app.desk.panes.values()), f"the {name} window")
                assert app.panel is None
            assert w.ck.submit(":app calls")["ok"]
            await until(pilot, lambda: any(p.wname == "calls" for p in app.desk.panes.values()), "the calls window")
    run(go())


def test_the_apps_panel_lists_apps_with_their_key_and_enter_opens_one(world):
    w = world()

    async def go():
        async with desktop(w) as (app, pilot):
            await pilot.press("f6")
            await until(pilot, lambda: app.query(panels.AppsPanel) and "System monitor" in str(app.query_one(panels.AppsPanel).content), "the list")
            text = str(app.query_one(panels.AppsPanel).content)
            assert "Calculator" in text and "F7" in text and "not installed" in text and "CPU, memory" in text
            await pilot.press("down", "up", "enter")                  # the first one, installed by the chrome
            await until(pilot, lambda: app.desk.panes, "the window")
            assert pane(app, "brains") and app.panel is None
    run(go())


# ---- the calculator, by mouse and by keys --------------------------------------------------------------------------------------------------
def test_the_calculator_takes_clicks_and_declared_keys_and_a_click_keeps_the_window_focus(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            wid = next(iter(app.desk.panes))
            tiles = {str(t.content): t for t in app.query(tui_blocks.Tile)}
            await hit(pilot, tiles["7"])
            await until(pilot, lambda: w.text(wid).startswith("7"), "the 7")
            assert app.desk.has_focus(pane(app, "calc")) and not isinstance(app.focused, tui_blocks.Tile)
            await pilot.press("plus", "5", "enter")                   # declared keys: + 5 enter
            await until(pilot, lambda: w.text(wid).startswith("12"), "12")
            await until(pilot, lambda: app.query_one(tui_blocks.Display).b["text"] == "12", "the 12 drawn")      # (the desktop has it before the screen has drawn it)
    run(go())


def test_keys_go_to_the_prompt_unless_a_window_has_the_focus_and_no_field_does(world):
    w = world("sysmon")

    async def go():
        async with desktop(w) as (app, pilot):
            wid = next(iter(app.desk.panes))
            p = app.query_one(tui.Prompt)
            await pilot.press("p")                                    # the prompt has the focus: `p` is text
            assert p.value == "p" and "PAUSED" not in w.text(wid)
            pane(app, "sysmon").focus()
            await settle(pilot, 0.05)
            await pilot.press("p")                                    # the window has it: the declared key
            await until(pilot, lambda: "PAUSED" in w.text(wid), "the pause")
            field = pane(app, "sysmon").query_one(Input)
            field.focus()
            await settle(pilot, 0.05)
            await pilot.press("p")                                    # a field has it: text again
            assert field.value == "p" and "PAUSED" in w.text(wid)
    run(go())


# ---- live frames -------------------------------------------------------------------------------------------------------------------------------
def test_a_frame_updates_widgets_in_place_and_keeps_the_caret_the_half_typed_field_and_the_focus(world):
    w = world("sysmon")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "sysmon")
            before = {id(x) for x in p.query(tui_blocks.Display)} | {id(x) for x in p.query(tui_blocks.Meters)} | {id(x) for x in p.query(DataTable)}
            field = p.query_one(Input)
            field.focus()
            await settle(pilot, 0.05)
            await pilot.press("f", "i")
            def cpu():
                return p.query(tui_blocks.Display).first().b["text"]
            old = cpu()
            for t in range(3):
                w.sources.values["host.cpu"] = {**HOST["host.cpu"], "total": 90.0 + t, "cores": [90.0, 20.0, 30.0, 40.0]}
                w.tick(1)
            await until(pilot, lambda: cpu() != old and "9" in cpu(), "the new cpu")
            assert app.focused is field and field.value == "fi" and field.cursor_position == 2
            assert before == {id(x) for x in p.query(tui_blocks.Display)} | {id(x) for x in p.query(tui_blocks.Meters)} | {id(x) for x in p.query(DataTable)}
            table = p.query_one(DataTable)
            assert table.row_count == 3
    run(go())


def test_a_hot_reload_of_the_app_keeps_a_half_typed_field(world):
    w = world("sysmon")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "sysmon")
            field = p.query_one(Input)
            field.focus()
            await settle(pilot, 0.05)
            await pilot.press("a", "b")
            entry = w.ui.apps()["sysmon"]
            defn = {**entry.definition, "title": "Monitor two"}
            w.desk.put_app("sysmon", defn, "user")
            await until(pilot, lambda: "Monitor two" in str(p.border_title), "the new title")
            assert p.query_one(Input) is field and field.value == "ab" and app.focused is field
    run(go())


def test_a_frame_the_terminal_cannot_draw_is_a_fault_and_the_cockpit_stays_usable(world, monkeypatch):
    w = world("calc")
    faults = []
    monkeypatch.setattr(w.desk, "fault", lambda win, why, rev=None: faults.append((win, why, rev)))

    async def go():
        async with desktop(w) as (app, pilot):
            monkeypatch.setattr(tui_blocks.Display, "set_block", lambda self, b: 1 / 0)
            p = pane(app, "calc")
            w.desk.event(p.wid, p.rev, key="5")                       # a new frame with a display: the builder fails
            await until(pilot, lambda: faults, "the fault")
            assert faults[0][0] == p.wid and "ZeroDivision" in faults[0][1] and faults[0][2] == p.rev > 1
            await until(pilot, lambda: p.err.display, "the message in the window")
            await pilot.press("f1")                                   # the cockpit still answers
            assert app.panel == "help"
    run(go())


def test_a_window_from_the_web_says_so_in_its_border(world):
    w = world("calc")
    w.ui.put_app("calc", w.ui.apps()["calc"].definition, "user", web=True)

    async def go():
        async with desktop(w) as (app, _):
            assert "web" in str(pane(app, "calc").border_subtitle)
    run(go())


# ---- geometry and window keys --------------------------------------------------------------------------------------------------------------
def test_drag_resize_snap_maximize_restore_minimize_tile_next_and_close(world):
    w = world("calc", "telemetry")

    async def go():
        async with desktop(w, size=(140, 40)) as (app, pilot):
            area = app.desk.area()
            calc, tele = pane(app, "calc"), pane(app, "telemetry")
            x0, y0, w0, h0 = calc.region.x, calc.region.y, calc.region.width, calc.region.height
            app.desk.raise_(calc)                                     # the windows overlap: the one that is clicked must be on top
            await settle(pilot, 0.05)
            await pilot.mouse_down(calc, offset=(10, 0))              # the title bar
            await pilot.hover(calc, offset=(10 + 6, 0 + 2))
            await settle(pilot, 0.1)
            assert (calc.region.x, calc.region.y) == (x0 + 6, y0 + 2)
            await pilot.mouse_up(calc, offset=(10, 0))                # offsets are the moved window's own
            await settle(pilot, 0.1)
            assert (calc.region.x, calc.region.y) == (x0 + 6, y0 + 2)
            await pilot.mouse_down(calc, offset=(w0 - 1, h0 - 1))     # the corner
            await pilot.hover(calc, offset=(w0 - 1 + 8, h0 - 1))
            await settle(pilot, 0.1)
            await pilot.mouse_up(calc, offset=(w0 + 7, h0 - 1))
            await settle(pilot, 0.1)
            assert calc.region.width == min(w0 + 8, area[0] - (x0 + 6))
            calc.focus()
            await pilot.press("ctrl+left")
            await settle(pilot, 0.1)
            assert (calc.region.x, calc.region.width) == (app.query_one("#main").region.x, area[0] // 2)
            await pilot.press("ctrl+right")
            await settle(pilot, 0.1)
            assert calc.region.right == app.query_one("#main").region.right
            await pilot.press("ctrl+up")
            await settle(pilot, 0.1)
            assert (calc.region.width, calc.region.height) == area
            await pilot.press("ctrl+down")                            # restore first ...
            await settle(pilot, 0.1)
            assert calc.region.width < area[0] and calc.display
            await pilot.press("ctrl+down")                            # ... then minimize
            await settle(pilot, 0.1)
            assert not calc.display and app.focused is app.query_one(tui.Prompt)
            tele.focus()
            await pilot.press("ctrl+n")                               # the next one comes back
            await until(pilot, lambda: calc.display and app.desk.has_focus(calc), "the next window")
            await pilot.press("ctrl+t")
            await settle(pilot, 0.1)
            assert tele.region.right <= calc.region.x or calc.region.right <= tele.region.x
            assert not (set(range(*(calc.region.x, calc.region.right))) & set(range(tele.region.x, tele.region.right))) or calc.region.y != tele.region.y
            await pilot.press("ctrl+w")
            await until(pilot, lambda: "calc" not in {p.wname for p in app.desk.panes.values()} and len(w.desk.snapshot()["windows"]) == 1, "the close")
    run(go())


def test_a_window_the_person_raises_is_the_one_used_last_and_a_resize_or_a_raise_by_the_desktop_is_not(world):
    w = world("calc", "telemetry")

    async def go():
        async with desktop(w, size=(140, 40)) as (app, pilot):
            calc, tele = pane(app, "calc"), pane(app, "telemetry")
            assert w.desk.last_used() == "telemetry"
            await pilot.mouse_down(calc, offset=(10, 0))              # the title bar of the one behind
            await pilot.mouse_up(calc, offset=(10, 0))
            await until(pilot, lambda: w.desk.last_used() == "calc", "the raise to be told")
            await pilot.resize_terminal(120, 36)                      # a resize may reach every window: it stamps none
            await settle(pilot, 0.1)
            assert w.desk.last_used() == "calc"
            app.desk.raise_(tele, user=False)                         # the desktop raised it (an open of a window that is there)
            await settle(pilot, 0.1)
            assert w.desk.last_used() == "calc"
            app.desk.next(calc)                                       # the key for the next window
            await until(pilot, lambda: w.desk.last_used() == "telemetry", "the next window to be told")
    run(go())


def test_the_marks_in_the_border_close_and_maximize_and_window_keys_leave_the_prompt_alone(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "calc")
            await pilot.press("ctrl+w", "ctrl+t", "ctrl+left")        # the prompt has the focus: readline's, not the windows'
            assert app.desk.panes and p.region.x != 0
            await pilot.click(p, offset=(p.hits[0][0] + 1, 0))        # maximize
            await settle(pilot, 0.1)
            assert p.region.width == app.desk.area()[0]
            await pilot.click(p, offset=(p.hits[1][0] + 1, 0))        # close
            await until(pilot, lambda: not app.desk.panes and not w.desk.snapshot()["windows"], "the close")
    run(go())


def test_a_resize_keeps_windows_inside_and_a_compact_screen_gives_one_the_whole_area(world):
    w = world("sysmon", "calc")

    async def go():
        async with desktop(w, size=(160, 45)) as (app, pilot):
            await pilot.resize_terminal(70, 20)
            await settle(pilot, 0.3)
            area = app.query_one("#main").region
            for p in app.desk.panes.values():
                assert p.region.x >= area.x and p.region.right <= area.right and p.region.bottom <= area.bottom and (p.region.width, p.region.height) == (area.width, area.height)
            await pilot.resize_terminal(150, 40)
            await settle(pilot, 0.3)
            for p in app.desk.panes.values():
                assert p.region.width < app.query_one("#main").size.width
    run(go())


def test_layout_side_sets_the_side_column_and_layout_panes_dock_in_it(world):
    w = world("telemetry", "calc")

    async def go():
        async with desktop(w) as (app, pilot):
            main = app.query_one("#main").size.width
            w.desk.ui.configure({"layout": {"side": 40, "panes": ["telemetry"]}}, "user"); w.desk.sync()
            await until(pilot, lambda: pane(app, "telemetry").docked and app.query_one("#side").region.width == round(main * 0.4), "the dock")
            assert pane(app, "telemetry").parent is app.query_one("#dock") and not pane(app, "calc").docked
            w.desk.ui.configure({"layout": {"panes": None}}, "user"); w.desk.sync()
            await until(pilot, lambda: not pane(app, "telemetry").docked, "the window floats again")
    run(go())


# ---- look ----------------------------------------------------------------------------------------------------------------------------------------
def test_a_theme_and_a_density_of_style_tmk_recolour_the_terminal_live(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            assert app.ansi_color is True
            w.restyle(parse_setting("theme", "nord"))
            await until(pilot, lambda: app.ansi_color is False, "the theme")
            bg = app.screen.styles.background.hex
            w.restyle(parse_setting("theme", "paper"))
            await until(pilot, lambda: app.screen.styles.background.hex != bg, "the light theme")
            w.restyle({"density": "compact", "window": {"buttons": "left"}})
            await until(pilot, lambda: app.screen.has_class("-d-compact") and pane(app, "calc").hits[0][0] == 3, "the density and the marks")
    run(go())


# ---- blocks ---------------------------------------------------------------------------------------------------------------------------------------
def test_the_new_blocks_work_in_a_card_of_the_transcript_and_fire_their_callbacks():
    async def go():
        fc = FakeCockpit()
        app = tui.Tui(fc)
        async with app.run_test(size=(100, 40)) as pilot:
            fc.emit("ui", ui="u9", pinned=None, payload={"title": "Mix", "blocks": [
                {"type": "display", "text": "CPU 37%", "sub": "load"}, {"type": "meters", "items": [{"label": "a", "value": 0.5, "tone": "ok"}, {"label": "b", "value": None}]},
                {"type": "buttons", "columns": 2, "items": [{"label": "Go", "on_click": {"run": "ls"}}, {"label": "Stop", "on_click": {"ask": "why"}}]},
                {"type": "chart", "kind": "line", "height": "s", "labels": ["a", "b"], "series": [{"name": "s", "values": [1, 3]}], "max": 4}]})
            await until(pilot, lambda: app.query(tui_blocks.Tile) and app.query(tui_blocks.Display) and app.query(tui_blocks.Meters) and app.query(tui_blocks.Tile)[1].region, "the card")
            await settle(pilot, 0.05)
            assert "CPU 37%" in str(app.query_one(tui_blocks.Display).content) and "50%" in str(app.query_one(tui_blocks.Meters).content)
            await hit(pilot, list(app.query(tui_blocks.Tile))[1])
            await until(pilot, lambda: fc.ui_calls, "the callback")
            assert fc.ui_calls[0][:3] == ("u9", 2, 1)
    run(go())


def test_large_figures_eighth_bars_and_braille_plots():
    assert tui_blocks._figure("CPU 37%") == ("CPU", "37%") and tui_blocks._figure("Error") == ("", "") and tui_blocks._figure("-3.5") == ("", "-3.5")
    assert [len(r) for r in tui_blocks.big("12")] == [7, 7, 7] and tui_blocks.eighths(0.5, 4) == "██" and tui_blocks.eighths(0.0625, 4) == "▎"
    assert tui_blocks.eighths(0.001, 4) == "▏"                              # a sliver, never nothing
    assert tui_blocks.plot([[10, 10]], 1, 1, 0.0, 10.0, fill=True)[0][0][0] == 0xFF       # a full cell
    assert tui_blocks.plot([[0, 0]], 1, 1, 0.0, 10.0, fill=True)[0][0][0] == 0xC0         # zero keeps its baseline dots
    assert tui_windows.app_key(type("E", (), {"key": "plus", "character": "+"})()) == "+"
    assert tui_windows.app_key(type("E", (), {"key": "ctrl+x", "character": None})()) == "ctrl+x"
    assert tui_windows.app_key(type("E", (), {"key": "f5", "character": None})()) is None


def test_a_figure_keeps_a_column_free_and_a_meter_gives_its_text_what_it_needs_and_its_empty_part_is_never_as_bright_as_the_bar():
    big = tui_blocks.big("75%")
    wid = max(map(len, big))
    d = tui_blocks.Display({"type": "display", "text": "75%"})
    d.roomy = True
    def drawn(width, ink=None):
        return d.draw(width, panels.Paint(ink)).plain.split("\n")
    assert drawn(wid + 1) == [r.ljust(wid + 1) for r in big]                  # with a column to spare: the large figure
    assert drawn(wid) == ["75%".ljust(wid)]                                   # with none: bold text, so the next block's figure is not read as more digits
    m = tui_blocks.Meters({"type": "meters", "items": [{"label": "Disk", "value": 0.5, "text": "500 GB / 1000 GB"}, {"label": "Mem", "value": 0.2, "text": "6.0 GB / 16 GB"}]})
    for width in (40, 30, 24):                                                # the text column takes what it needs, the bar gets the rest
        lines = m.draw(width, panels.Paint(None)).plain.split("\n")
        assert lines[0].endswith("500 GB / 1000 GB") and lines[1].endswith("6.0 GB / 16 GB") and all(len(ln) <= width for ln in lines)
    assert "─" in m.draw(34, panels.Paint(None)).plain and "─" not in m.draw(34, panels.Paint(THEMED)).plain
    spans = m.draw(34, panels.Paint(THEMED)).spans
    assert any("on #222233" in str(s.style) for s in spans)                   # the Omarchy palette keeps its darker track


def test_a_new_window_opens_in_free_room_beside_the_open_ones_before_it_cascades(world):
    assert tui_windows.free_spot(30, 10, (100, 40), []) == (0, 0)
    assert tui_windows.free_spot(30, 10, (100, 40), [(0, 0, 30, 10)]) == (30, 0)              # beside, then ...
    assert tui_windows.free_spot(30, 10, (60, 40), [(0, 0, 30, 10), (30, 0, 30, 10)]) == (0, 10)   # ... below
    assert tui_windows.free_spot(30, 10, (60, 20), [(0, 0, 30, 10), (30, 0, 30, 10), (0, 10, 30, 10), (30, 10, 30, 10)]) is None
    w = world("calc", "telemetry", "sysmon")

    async def go():
        async with desktop(w, size=(200, 50)) as (app, _):
            boxes = [p.region for p in app.desk.panes.values()]
            assert len(boxes) == 3
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:]:
                    assert a.right <= b.x or b.right <= a.x or a.bottom <= b.y or b.bottom <= a.y, "windows on a wide screen overlap"
    run(go())


def test_a_frame_that_comes_before_the_window_is_on_screen_is_not_a_fault(world):
    w = world()

    async def go():
        app = tui.Tui(w.ck)
        async with app.run_test(size=(120, 35)) as pilot:
            await settle(pilot, 0.1)
            w.desk.open("sysmon")
            for _ in range(3):                                        # frames right behind the open, before the pane is mounted
                w.tick(1.0)
            await until(pilot, lambda: app.desk.panes, "the window")
            await settle(pilot, 0.3)
            assert [x["name"] for x in w.desk.snapshot()["windows"]] == ["sysmon"] and len(app.desk.panes) == 1
            assert "CPU" in str(next(iter(app.desk.panes.values())).query(tui_blocks.Display).first().content)
    run(go())


def test_outbox_runs_calls_in_order_off_the_caller_and_reports_a_failure():
    out, notes = [], []
    box = tui_windows.Outbox(notes.append)
    box.put(out.append, 1)
    box.put(lambda: 1 / 0)
    box.put(out.append, 2)
    box.stop()
    for _ in range(100):
        if out == [1, 2] and notes:
            break
        asyncio.run(asyncio.sleep(0.01))
    assert out == [1, 2] and "ZeroDivision" in notes[0]


# ---- the mouse is given back when a window goes in the middle of a drag (review F3) ----------------------------------------------------------------
@pytest.mark.parametrize("how", ["closed by the desktop", "docked by the layout", "closed by its key", "minimized by the key"])
def test_a_window_that_goes_during_a_title_drag_does_not_keep_the_mouse(world, how):
    w = world("calc", "telemetry")

    async def go():
        async with desktop(w, size=(140, 40)) as (app, pilot):
            calc = pane(app, "calc")
            app.desk.raise_(calc)
            await settle(pilot, 0.05)
            await pilot.mouse_down(calc, offset=(10, 0))
            assert app.mouse_captured is calc
            if how == "closed by the desktop":
                w.desk.close("calc")
                await until(pilot, lambda: calc.wid not in app.desk.panes, "the close")
            elif how == "docked by the layout":
                w.desk.ui.configure({"layout": {"panes": ["calc"]}}, "user"); w.desk.sync()
                await until(pilot, lambda: calc.wid not in app.desk.panes or app.desk.panes[calc.wid] is not calc, "the dock")
            elif how == "closed by its key":
                await pilot.press("ctrl+w")
                await until(pilot, lambda: calc.wid not in app.desk.panes, "the close")
            else:
                await pilot.press("ctrl+down", "ctrl+down")
                await until(pilot, lambda: not calc.display, "the minimize")
            assert app.mouse_captured is None and calc.grab is None
            tele = pane(app, "telemetry")
            await pilot.mouse_down(tele, offset=(10, 0))             # a click on another window works: it takes the drag
            assert app.mouse_captured is tele
            await pilot.mouse_up(tele, offset=(10, 0))
    run(go())


# ---- the wanted geometry survives a temporary one (review f11) -----------------------------------------------------------------------------------
def test_going_narrow_or_opening_a_panel_and_back_leaves_every_window_where_it_was(world):
    w = world("sysmon", "calc")

    async def go():
        async with desktop(w, size=(160, 45)) as (app, pilot):
            calc, sysmon = pane(app, "calc"), pane(app, "sysmon")
            sysmon.focus()
            await pilot.press("ctrl+left")                            # a snapped window comes back as a half, not as what the narrow screen made of it
            await settle(pilot, 0.1)
            def boxes():
                return {p.wname: (p.region.x, p.region.y, p.region.width, p.region.height) for p in (calc, sysmon)}
            before = boxes()
            await pilot.resize_terminal(70, 20)
            await until(pilot, lambda: calc.region.width <= 70 and app.screen.has_class("-compact"), "the narrow screen")
            await pilot.resize_terminal(160, 45)
            await until(pilot, lambda: not app.screen.has_class("-compact") and calc.region.width < 100, "the wide screen")
            await until(pilot, lambda: boxes() == before, "the windows where they were")
            await pilot.press("f1")                                   # a panel takes the side column's room, and gives it back
            await until(pilot, lambda: app.panel == "help" and app.desk.area()[0] < 160, "the panel")
            await pilot.press("f1")
            await until(pilot, lambda: app.panel is None, "the panel closed")
            await until(pilot, lambda: boxes() == before, "the windows where they were, again")
    run(go())


# ---- no row of a block is wider than the block (review f1) --------------------------------------------------------------------------------------
def test_no_row_of_a_chart_a_meter_or_a_figure_is_wider_than_its_width_even_with_wide_letters():
    chart = tui_blocks.Chart({"type": "chart", "kind": "bar", "labels": ["alpha", "日本語の名前", "c"], "series": [{"name": "s", "values": [3, 10, -12.5]}]})
    meters = tui_blocks.Meters({"type": "meters", "items": [{"label": "日本語のラベル", "value": 0.5, "text": "50% 日本"}, {"label": "b", "value": 1.0}]})
    line = tui_blocks.Chart({"type": "chart", "kind": "line", "labels": ["a", "z"], "series": [{"name": "日本語の系列", "values": [1, 5, 3, 1234.5]}, {"name": "b", "values": [2, 2, None, 4]}]})
    dated = tui_blocks.Chart({"type": "chart", "kind": "line", "labels": ["2026-12-13 10:00:00", "2026-12-13 11:00:00"], "series": [{"name": "requests per second", "values": [1, 2, 3]}]})
    shown = tui_blocks.Display({"type": "display", "text": "日本語の値 12%", "sub": "日本語の説明がとても長い"})
    for roomy in (False, True):
        line.roomy = dated.roomy = shown.roomy = roomy
        for width in range(12, 61):
            for block in (chart, meters, line, dated, shown):
                for ln in block.draw(width, panels.Paint(None)).plain.split("\n"):
                    assert cell_len(ln) <= width, (type(block).__name__, roomy, width, ln)
    rows = chart.draw(40, panels.Paint(None)).plain.split("\n")
    assert max(cell_len(r) for r in rows) == 40                  # the longest bar uses the whole width, no less


# ---- the order of the desktop's messages (design 27, second pass) ---------------------------------------------------------------------------------
def test_a_config_look_or_open_older_than_one_already_applied_is_ignored(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            snap = w.desk.snapshot()
            def keys(f7):
                return {**snap["config"], "keys": {**snap["config"]["keys"], "f7": f7}}
            def send(**m):
                return app.post_message(tui.Incoming("desk", m))
            send(type="config", gen=10, config=keys("app:calc"), apps=snap["apps"])
            await until(pilot, lambda: app.gen == 10 and "f7" in [k.key for k in app.query(tui.Key)], "the newer config")
            send(type="config", gen=9, config=keys("none"), apps=snap["apps"])      # an older one that arrives late
            send(type="open", gen=8, win={**snap["windows"][0], "win": "w99", "name": "late"})
            looks = []

            async def poll():
                looks.append(1)
            app.poll_theme = poll
            send(type="look", gen=7)
            send(type="note", text="sentinel")                                        # messages are taken in order: the old ones are done with
            await until(pilot, lambda: "sentinel" in "\n".join(str(x.content) for x in app.query("#transcript Static")), "the note")
            await settle(pilot, 0.1)
            assert "f7" in [k.key for k in app.query(tui.Key)] and "w99" not in app.desk.panes and not looks
            send(type="config", gen=11, config=keys("none"), apps=snap["apps"])
            await until(pilot, lambda: app.gen == 11 and "f7" not in [k.key for k in app.query(tui.Key)], "the newest config")
            send(type="look", gen=12)
            await until(pilot, lambda: looks, "a newer look")
            send(type="open", gen=13, win={**snap["windows"][0], "win": "w99", "name": "late"})
            await until(pilot, lambda: "w99" in app.desk.panes, "a newer open")
    run(go())


# ---- the charts card --------------------------------------------------------------------------------------------------------------------------
def test_a_card_of_charts_fills_its_room_with_a_scale_a_legend_and_bars_to_the_room_there_is():
    from tui_screens import CHARTS, settle, text_of

    async def go():
        app = tui.Tui(FakeCockpit())
        async with app.run_test(size=(100, 50)) as pilot:
            await settle(pilot, app)
            app.cockpit.emit("ui", ui="u2", pinned=None, payload={"title": "Charts", "blocks": CHARTS})
            await settle(pilot, app, 1)
            return text_of(app)
    rows = asyncio.run(asyncio.wait_for(go(), 60)).splitlines()
    top = next(i for i, r in enumerate(rows) if "Charts" in r)
    edge = rows[top].index("╮")
    card = [r for r in rows[top + 1:] if r.count("│") == 2][:16]
    assert card and all(r.index("│", 3) == edge for r in card), "a row of the card is wider than the card"
    inner = [r.split("│")[1] for r in card]
    plot = [r for r in inner if "⣀" in r or "⣿" in r]
    assert len(plot) == 3 and plot[0].strip().startswith("3 ") and plot[-1].strip().startswith("0 ")      # a plot with its scale
    assert any("■ cpu 2" in r and r.rstrip().endswith("mon .. wed") for r in inner)                         # the legend, the labels to the right
    bars = [r for r in inner if r.startswith(("   a ", "   bb "))]
    assert len(bars) == 2 and bars[1].rstrip().endswith(" 10") and bars[1].count("█") > bars[0].count("█") > 0       # in the room there is
    assert len(bars[1].rstrip()) == max(len(r.rstrip()) for r in plot)                                                                # and the longest fills the row, not one cell more


# ---- the help ---------------------------------------------------------------------------------------------------------------------------------
MAIN_HELP_ROWS = (   # tmk/panels.py HELP_ROWS on origin/main
    ("Function keys", (("F1", "this help"), ("F2", "live stats: tokens, speed, brains, latency, memory"),
                       ("F3", "canvas: the UIs drawn this session, and the pinned ones"), ("F4", "the scorecard of the brains"),
                       ("F5", "layers and grown tools"), ("F10", "leave, even with text on the line"),
                       ("Esc", "close the open panel (it ends a history search first)"),
                       ("PgUp PgDn", "scroll the open panel, else the transcript"))),
    ("Editing", (("Left Right Home End", "move on the line"), ("Ctrl+A  Ctrl+E", "start / end of the line"),
                 ("Ctrl+W", "delete the word before the cursor"), ("Ctrl+U  Ctrl+K", "delete to the start / to the end"),
                 ("Tab", "complete a command, a path or a pin name"))),
    ("History", (("Up Down  Ctrl+P N", "older / newer line; the unsent line is kept"),
                 ("Ctrl+R", "search: type, Ctrl+R again for an older match, Enter takes it, Esc cancels"))),
    ("Attachments", (("@path", "attach an image or a text file (up to 10 MB) to a line for a brain; `@someone` stays plain text"),)),
    ("Ctrl+C", (("selection", "copies it (Shift+drag uses the terminal's own selection)"), ("a turn runs", "cancels it"),
                ("otherwise", "clears the line; twice on an empty line leaves, like Ctrl+D"))),
)


def test_the_help_keeps_main_s_groups_but_for_the_function_keys_the_composer_and_the_windows():
    now = dict(panels.HELP_ROWS)
    assert [t for t, _ in panels.HELP_ROWS if t not in dict(MAIN_HELP_ROWS)] == ["Windows"]
    assert [t for t, r in MAIN_HELP_ROWS if now[t] != r] == ["Function keys", "Editing", "History", "Attachments"]      # the groups that changed: F2 to F6, and the composer (#41) ...
    keys = dict(now["Function keys"])
    assert [r[0] for r in now["Function keys"]][:6] == ["F1", "F2", "F3", "F4", "F5", "F6"] and "telemetry app" in keys["F2"] and "brains app" in keys["F4"] and "layers app" in keys["F5"]      # ... by one row, after F5; F2, F4 and F5 open apps (9c)
    assert [r for r in now["Function keys"] if r[0] in ("F1", "F3", "F10", "Esc", "PgUp PgDn")] == [r for r in MAIN_HELP_ROWS[0][1] if r[0] in ("F1", "F3", "F10", "Esc", "PgUp PgDn")]


# ---- a form after it is sent ------------------------------------------------------------------------------------------------------------------
FORM_APP = {"title": "Form", "state": {"items": [], "keep": "x", "n": 0},
            "on": {"add": {"args": ["t", "d"], "do": [{"set": {"items": "=push(items, [t], 9)", "n": "=10 // d"}}]}},
            "view": [{"type": "text", "text": "=str(len(items)) + ' items'"},
                     {"type": "form", "fields": [{"name": "t", "type": "text"}, {"name": "d", "type": "number"}, {"name": "k", "type": "text", "value": "=keep"},
                                                 {"name": "c", "type": "checkbox"}],
                      "submit": {"on": "add", "with": ["=t", "=d"]}}]}


def test_a_form_that_the_app_took_empties_its_fields_without_a_value_and_one_it_refused_keeps_its_text(world):
    w = world()
    w.desk.put_app("form", FORM_APP, "user")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "form")
            form = p.query_one(tui_blocks.Form)
            t, d, k = (form.fields[n][1] for n in "tdk")
            c = form.fields["c"][1]

            async def send(text, divisor):
                t.value, d.value, c.value = text, divisor, True
                k.value = "typed"
                t.focus()
                await settle(pilot, 0.05)
                form.query_one(Button).press()

            await send("milk", "0")                                    # the app refuses it (a division by zero): the window says so and the text stays
            await until(pilot, lambda: p.err.display, "the error")
            await settle(pilot, 0.1)
            assert (t.value, d.value) == ("milk", "0") and "0 items" in w.text(p.wid)
            await send("milk", "2")
            await until(pilot, lambda: "1 items" in w.text(p.wid) and t.value == "" and d.value == "", "the empty fields")
            assert not p.err.display and k.value == "typed" and c.value is True and app.focused is t      # a field with a value follows the app (unchanged: x), a checkbox keeps its choice
    run(go())


# ---- the focus is not left behind by a widget that goes (the same shape as F3) -----------------------------------------------------------------
def test_a_hot_reload_that_removes_the_widget_with_the_focus_keeps_the_focus_in_its_window(world):
    w = world("sysmon")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "sysmon")
            p.query_one(Input).focus()
            await settle(pilot, 0.05)
            defn = w.ui.apps()["sysmon"].definition
            w.desk.put_app("sysmon", {**defn, "view": [b for b in defn["view"] if b.get("type") != "form"]}, "user")
            await until(pilot, lambda: not p.query(Input), "the form gone")
            await until(pilot, lambda: app.desk.has_focus(p), "the focus in the window")
            await pilot.press("p")                                    # the window has it, so it still takes the keys it declares
            await until(pilot, lambda: "PAUSED" in w.text(p.wid), "the key")
    run(go())


def test_a_window_that_docks_and_floats_again_keeps_its_focus_and_its_wanted_place(world):
    w = world("calc", "telemetry")

    async def go():
        async with desktop(w) as (app, pilot):
            calc = pane(app, "calc")
            app.desk.place(calc, (7, 3, 30, 20))
            await until(pilot, lambda: (calc.region.x, calc.region.y, calc.region.width) == (7, 3, 30), "the place")
            before = calc.region
            calc.focus()
            await settle(pilot, 0.05)
            w.desk.ui.configure({"layout": {"panes": ["calc"]}}, "user"); w.desk.sync()
            await until(pilot, lambda: pane(app, "calc").docked and app.desk.has_focus(pane(app, "calc")), "the dock, with the focus")
            w.desk.ui.configure({"layout": {"panes": None}}, "user"); w.desk.sync()
            await until(pilot, lambda: not pane(app, "calc").docked and app.desk.has_focus(pane(app, "calc")), "the window floats again, with the focus")
            await until(pilot, lambda: pane(app, "calc").region == before, "the place it had")
    run(go())


def test_docking_another_app_leaves_the_focus_where_it_was(world):
    """e3 of the second front-end review: only the pane that had the focus gets it back after a dock or a float."""
    w = world("calc", "telemetry")

    async def go():
        async with desktop(w) as (app, pilot):
            pane(app, "calc").focus()
            await until(pilot, lambda: app.desk.has_focus(pane(app, "calc")), "the calculator's focus")
            w.desk.ui.configure({"layout": {"panes": ["telemetry"]}}, "user"); w.desk.sync()
            await until(pilot, lambda: pane(app, "telemetry").docked, "the dock")
            await settle(pilot, 0.1)
            assert app.desk.has_focus(pane(app, "calc")) and not app.desk.has_focus(pane(app, "telemetry"))
            app.query_one(tui.Prompt).focus()
            w.desk.ui.configure({"layout": {"panes": None}}, "user"); w.desk.sync()
            await until(pilot, lambda: not pane(app, "telemetry").docked, "the window floats again")
            await settle(pilot, 0.1)
            assert app.focused is app.query_one(tui.Prompt)
    run(go())


def test_layout_side_changed_while_a_panel_is_open_keeps_the_windows_off_the_panel(world):
    """e6: the windows are fitted after the side column has its new width, not before."""
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            await pilot.press("f1")
            await until(pilot, lambda: app.panel == "help", "the panel")
            calc = pane(app, "calc")
            app.desk.act(calc, "max")
            w.desk.ui.configure({"layout": {"side": 55}}, "user"); w.desk.sync()
            main = app.query_one("#main").size.width
            await until(pilot, lambda: app.query_one("#side").region.width == round(main * 0.55), "the wider column")
            await until(pilot, lambda: calc.region.x + calc.region.width <= app.query_one("#side").region.x, "the window clear of the panel")
    run(go())


def test_the_web_mark_follows_the_desktop_in_an_open_a_snapshot_and_a_frame(world):
    """e2: a known window's trust is updated by `open`, by a snapshot and by a `frame` message, and the mark goes both ways."""
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            p, win = pane(app, "calc"), w.desk.snapshot()["windows"][0]
            def marked():
                return "web" in str(p.border_subtitle)
            assert not marked()
            def send(**m):
                return app.post_message(tui.Incoming("desk", m))
            send(type="frame", win=p.wid, frame={**p.frame, "rev": p.rev + 1}, trust="web")
            await until(pilot, marked, "the mark from a frame")
            send(type="frame", win=p.wid, frame={**p.frame, "rev": p.rev + 1}, trust="")
            await until(pilot, lambda: not marked(), "the mark gone with a frame")
            send(type="open", gen=app.gen + 1, win={**win, "trust": "web"})
            await until(pilot, marked, "the mark from an open")
            send(type="snapshot", gen=app.gen, config=w.desk.snapshot()["config"], windows=[{**win, "trust": ""}])
            await until(pilot, lambda: not marked(), "the mark gone with a snapshot")
    run(go())


def test_a_window_with_requests_out_says_so_in_its_border_and_a_message_that_arrives_late_says_nothing(world):
    """#68: the mark follows the `busy` messages by their `seq`, and a snapshot (a screen that starts later) carries the numbers as of its moment."""
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            p, win = pane(app, "calc"), w.desk.snapshot()["windows"][0]
            def says():
                return str(p.border_subtitle)
            def send(**m):
                return app.post_message(tui.Incoming("desk", m))
            assert "brain" not in says()
            send(type="busy", seq=3, apps={"calc": 2, "other": 1})
            await until(pilot, lambda: "waiting for a brain (2)" in says(), "the mark")
            send(type="busy", seq=2, apps={})      # older: said nothing
            send(type="busy", seq=4, apps={"calc": 1})
            await until(pilot, lambda: "waiting for a brain (1)" in says(), "the newer count")
            send(type="open", gen=app.gen + 1, win={**win, "trust": "web"})
            await until(pilot, lambda: "from the web" in says() and "(1)" in says(), "both marks")
            send(type="snapshot", gen=app.gen, config=w.desk.snapshot()["config"], windows=[{**win, "trust": ""}], busy={"seq": 9, "apps": {}})
            await until(pilot, lambda: says() == "", "no mark after a snapshot with none out")
    run(go())


# ---- real tiles in the plain look, the single button at the left (review p3 and f17) -------------------------------------------------------------
def test_in_the_terminals_own_colours_a_tile_is_a_bordered_box_and_on_a_palette_a_filled_row(world):
    w = world("calc")

    async def go():
        async with desktop(w, size=(100, 24)) as (app, pilot):      # a window that is not tall: the palette's tile is one row
            def tile():
                return next(t for t in app.query(tui_blocks.Tile) if str(t.content) == "7")
            await until(pilot, lambda: tile().region.height == 3, "the plain tiles")
            assert tile().styles.border.top[0] == "round" and "reverse" not in str(tile().styles.text_style)      # the label is the default colour on the default one
            tile().focus()
            await settle(pilot, 0.1)
            assert tile().styles.border.top[0] == "heavy" and "reverse" in str(tile().styles.text_style)           # the one with the focus is filled
            w.restyle(parse_setting("theme", "nord"))
            await until(pilot, lambda: app.ansi_color is False and tile().region.height == 1 and not tile().styles.border.top[0], "the palette's tiles")
            w.restyle(parse_setting("theme", "auto"))
            await until(pilot, lambda: app.ansi_color is True and tile().region.height == 3, "the plain tiles again")
    run(go())


def test_a_single_button_is_as_wide_as_its_label_and_stands_at_the_left_in_a_card_and_alone_in_a_window():
    async def go():
        fc = FakeCockpit()
        app = tui.Tui(fc)
        async with app.run_test(size=(100, 30)) as pilot:
            fc.emit("ui", ui="u3", pinned=None, payload={"title": "One", "blocks": [{"type": "button", "label": "Reset", "on_click": {"ask": "x"}}]})
            await until(pilot, lambda: app.query(tui_blocks.Btn) and app.query_one(tui_blocks.Btn).region, "the card")
            card, btn = app.query_one(".ui"), app.query_one(tui_blocks.Btn)
            assert btn.region.x - card.region.x <= 2 and btn.region.width < 14 and btn.region.width < card.region.width // 2
    run(go())


# ---- tables: one click, two clicks, Enter and Space, the selected row ----------------------------------------------------------------
def test_the_tables_of_a_window_run_on_the_clicks_their_keys_and_their_highlight_tell(world):
    w = world()
    w.ui.put_app("tables", tables_app(), "user")
    wid = w.desk.open("tables")
    def log():
        return w.desk._wins[wid].inst.state["log"]

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "tables")
            a, b, c, d = p.query(tui_blocks.Rows)
            def rows(tbl):
                return [str(tbl.get_row_at(i)[0]) for i in range(tbl.row_count)]
            def click(tbl, i, times=1):
                return pilot.click(tbl, offset=(2, 1 + i), times=times)

            async def got(n, what):
                await until(pilot, lambda: len(log()) >= n, what)
                await settle(pilot, 0.1)          # (a later event would show)
                assert len(log()) == n, log()
            await click(a, 1)                                         # one click: select, and the cursor is there
            await got(1, "the select")
            assert log() == [["sel", "y", "Y"]] and a.cursor_row == 0 and rows(a) == ["Y", "X"]      # the click put y first, and the cursor went with it
            await click(a, 1)                                         # a double-click on row 1 (x): the first click selects x, which turns the rows ...
            await got(2, "the first click")
            await until(pilot, lambda: rows(a) == ["X", "Y"], "the rows turned")
            a.post_message(events.Click(a, 2, 2, 0, 0, 1, False, False, False, style=Style.from_meta({"row": 1, "column": 0}), chain=2))      # ... the second opens the row first pointed at: x, not y, which is there now
            await got(3, "the double-click")
            assert log()[1:] == [["sel", "x", "X"], ["open", "x", "X"]]
            await click(a, 0, 3)                                      # a third click of a chain does nothing more
            await got(5, "the first two of three clicks")
            assert [e[0] for e in log()[3:]] == ["sel", "open"]
            a.focus()
            await settle(pilot, 0.05)
            a.move_cursor(row=0)
            await pilot.press("enter")                                # Enter opens
            await got(6, "enter")
            await pilot.press("space")                                # Space selects
            await got(7, "space")
            assert [e[0] for e in log()[5:]] == ["open", "sel"] and log()[5][1] == log()[6][1]
            n = len(log())
            await click(b, 1)                                         # activate click: one click
            await got(n + 1, "activate click")
            await click(b, 1, 2)                                      # two clicks on it: the second does nothing
            await got(n + 2, "the second click of a click table")
            await click(c, 0)                                         # activate double: one click does nothing, two run it
            await settle(pilot, 0.2)
            assert len(log()) == n + 2
            await click(c, 0, 2)
            await got(n + 3, "activate double")
            assert log()[n:] == [["b", "y", "Y"], ["b", "y", "Y"], ["c", "x", "X"]]
            await click(d, 1)                                         # on_row alone is the same as activate double
            await settle(pilot, 0.2)
            assert len(log()) == n + 3 and d.cursor_row == 1
            await click(d, 1, 2)
            await got(n + 4, "on_row alone")
            d.focus()
            await settle(pilot, 0.05)
            await pilot.press("space")                                # Space runs it too
            await got(n + 5, "space")
            assert log()[-2:] == [["d", "y", "Y"]] * 2
            await click(a, -1)                                        # the header is the base class's: nothing runs
            await settle(pilot, 0.1)
            assert len(log()) == n + 5
    run(go())


def test_the_selected_row_is_bold_accent_ink_underlined_when_there_is_no_accent_and_the_cursor_follows_it(world):
    w = world()
    still = tables_app()
    del still["on"]["sel"]["do"][0]["set"]["rows"]          # a click selects and the rows stay as they are
    w.ui.put_app("tables", still, "user")
    wid = w.desk.open("tables")

    async def go():
        async with desktop(w) as (app, pilot):
            a, b = pane(app, "tables").query(tui_blocks.Rows)[:2]
            def cell(tbl, i):
                return tbl.get_row_at(i)[0]
            assert a.cursor_row == 0 and cell(a, 0).style.bold and cell(a, 0).style.underline and cell(a, 0).style.color is None      # the plain look
            assert not cell(a, 1).style and not cell(b, 0).style                                                                       # the others, and a table with no selected, as ever
            app.ink = THEMED
            app.desk.redraw()
            assert cell(a, 0).style.bold and not cell(a, 0).style.underline and cell(a, 0).style.color.name == "#88aaff" and not cell(a, 1).style
            w.desk.event(wid, w.win(wid)["frame"]["rev"], block=0, item=1)      # the app selects Y: the highlight moves down
            await until(pilot, lambda: cell(a, 1).style and cell(a, 1).style.bold and not cell(a, 0).style, "the new highlight")
            assert a.cursor_row == 1          # the selected row moved, so the cursor went with it (two rows would look current otherwise)
            a.move_cursor(row=0)
            w.tick(1)
            await settle(pilot, 0.1)
            assert a.cursor_row == 0          # a frame that does not move the selection leaves the cursor where the person put it
    run(go())


def test_selecting_a_row_of_a_long_table_leaves_the_list_where_it_is(world):
    w = world()
    w.ui.put_app("long", {"title": "Long", "state": {"sel": None, "ids": list(range(60))}, "on": {"sel": {"args": ["id"], "do": [{"set": {"sel": "=id"}}]}, "turn": {"do": [{"set": {"ids": "=slice(ids, 1, 60) + [ids[0]]"}}]}}, "keys": {"t": ["turn"]},
                          "view": [{"type": "table", "columns": ["n"], "rows": {"each": "=ids", "item": {"id": "=it", "cells": ["=it"]}}, "selected": "=sel",
                                    "on_select": {"on": "sel", "with": ["=id"]}}]}, "user")
    wid = w.desk.open("long")

    async def go():
        async with desktop(w) as (app, pilot):
            t = pane(app, "long").query_one(tui_blocks.Rows)
            t.scroll_to(y=20, animate=False)
            await settle(pilot, 0.1)
            assert t.scroll_y == 20
            await pilot.click(t, offset=(2, 4))          # the fourth row in sight
            await until(pilot, lambda: t.b.get("selected") is not None, "the selection")
            await settle(pilot, 0.1)
            assert w.desk._wins[wid].inst.state["sel"] == 23 and t.cursor_row == 23 and t.scroll_y == 20
            w.desk.event(wid, w.win(wid)["frame"]["rev"], block=0, item=55)          # selected from elsewhere, out of sight: it is scrolled to
            await until(pilot, lambda: t.cursor_row == 55 and t.scroll_y > 35, "the row in sight")
            t.scroll_to(y=5, animate=False)          # the person scrolls away, and the rows turn under the selection: the list stays where they are reading
            await settle(pilot, 0.1)
            w.desk.event(wid, w.win(wid)["frame"]["rev"], key="t")
            await until(pilot, lambda: t.cursor_row == 54, "the rows turned")
            await settle(pilot, 0.2)
            assert t.scroll_y == 5
    run(go())


def test_home_and_end_move_the_cursor_of_a_table_to_its_first_and_last_row_as_they_do_in_a_tree_and_do_nothing_to_an_empty_table(world):
    w = world()
    w.ui.put_app("long", {"title": "Long", "view": [{"type": "table", "columns": ["n", "m"], "rows": [[str(n), "x" * 40] for n in range(60)]}, {"type": "table", "columns": ["n"], "rows": []}]}, "user")
    w.desk.open("long")

    async def go():
        async with desktop(w, size=(50, 30)) as (app, pilot):
            t, empty = pane(app, "long").query(tui_blocks.Rows)
            t.focus()
            await pilot.press("end")
            await until(pilot, lambda: t.cursor_row == 59, "the last row")
            assert t.scroll_x == 0 and t.scroll_y > 0
            await pilot.press("home")
            await until(pilot, lambda: t.cursor_row == 0, "the first row")
            assert t.scroll_y == 0
            empty.focus()
            await pilot.press("end", "home")
    run(go())


# ---- trees: the arrow toggles, the rest of the row acts, the keys of the WAI-ARIA pattern, updates that keep the cursor ---------------------------------
def tree_world(world, **replace):
    w = world()
    w.ui.put_app("trees", {**trees_app(), **replace}, "user")
    return w, w.desk.open("trees")


def lines(tree):
    return [tree.get_row_at(i)[0].plain.rstrip() for i in range(tree.row_count)]


def test_a_tree_in_a_narrow_left_pane_draws_indent_arrows_icons_and_a_bar_that_covers_the_row(world):
    w, wid = tree_world(world)

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            p = pane(app, "trees")
            tree = p.query_one(tui_blocks.Tree)
            await until(pilot, lambda: tree.scrollable_content_region.width > 5 and tree.get_row_at(0)[0].cell_len == tree.scrollable_content_region.width, "the rows at the width")
            assert lines(tree)[:6] == ["▾ ■ src", "  ▾ ■ app", "      { main", "      ▪ util", "      lib", "      f0"], lines(tree)      # (an unknown icon draws none, but its place is kept as another item has one; a leaf has no arrow)
            def bold(i):
                return any("bold" in str(sp.style) for sp in tree.get_row_at(i)[0].spans)
            assert tree.cursor_row == 2 and bold(2) and not bold(3) and not bold(0)          # the selected one: bold accent ink (not its indent), and the cursor on it
            assert all(sp.start >= 4 for sp in tree.get_row_at(2)[0].spans)          # (the indent of a depth 2 item is 4 cells: the ink starts after it, or an underline would run in from the edge)
            assert tree.region.width < p.region.width // 2 and tree.styles.height.value == 16      # a left pane of its own; 16 rows, then it scrolls itself
            assert all(tree.get_row_at(i)[0].cell_len == tree.scrollable_content_region.width for i in range(tree.row_count))      # the bar of the cursor covers the row
            assert tui_blocks.GLYPHS.keys() == set(ui_schema.TREE_ICONS) and all(cell_len(g) == 1 for g in tui_blocks.GLYPHS.values())
            w.desk.event(wid, w.win(wid)["frame"]["rev"], block=1, item=0, act="toggle")
            await until(pilot, lambda: lines(tree)[0] == "▸ ■ src", "src shut")
            assert [x.split()[-1] for x in lines(tree)] == ["src", "docs"]      # what is under it is out of the widget
    run(go())


def test_the_keys_of_a_tree_move_the_cursor_or_act_as_the_wai_aria_pattern_says(world):
    w, wid = tree_world(world)

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            tree = pane(app, "trees").query_one(tui_blocks.Tree)

            def log():
                return w.desk._wins[wid].inst.state["log"]
            tree.focus()
            await settle(pilot, 0.1)

            async def key(name, cursor=None, n=None):
                await pilot.press(name)
                if n is not None:
                    await until(pilot, lambda: len(log()) == n, f"{name} to act")
                await settle(pilot, 0.1)
                assert cursor is None or tree.cursor_row == cursor, (name, tree.cursor_row)
            at = {x.split()[-1]: i for i, x in enumerate(lines(tree))}
            await key("up", at["main"] - 1)
            await key("down", at["main"])
            await key("home", 0)
            await key("end", tree.row_count - 1)
            assert log() == []                                                         # moving the cursor asks for nothing
            await key("home", 0)
            await key("right", at["app"])                                              # an open parent: the first child (here, a parent: the cursor, no toggle)
            await key("right", at["main"])
            await key("right", at["main"])                                             # a leaf: nothing
            assert log() == []
            await key("left", at["app"])                                               # a leaf goes to its parent
            await key("left", at["app"], 1)                                            # an open parent shuts
            assert log() == [["flip", "app"]]
            await key("left", 0)                                                       # a shut parent goes to its parent
            await key("left", 0, 2)                                                    # a root that is open shuts
            await key("left", 0)                                                       # a shut root: nothing
            await key("right", 0, 3)                                                   # a shut parent opens, the cursor stays
            assert [e[1] for e in log()] == ["app", "src", "src"] and tree.cursor_row == 0
            await key("down", 1)
            await key("enter", None, 4)                                                # Enter acts as a click does (the item has an on_click): pick, not flip
            await key("space", None, 5)
            assert log()[3:] == [["pick", "app", "app"]] * 2
            await key("end", tree.row_count - 1)
            await key("enter", None, 6)
            assert log()[5] == ["pick", "docs", "docs"] and w.desk._wins[wid].inst.state["sel"] == "docs"
    run(go())


def test_enter_and_a_click_toggle_a_parent_when_the_tree_has_no_on_click_and_do_nothing_for_a_leaf(world):
    d = trees_app()
    del d["view"][1]["on_click"]
    w, wid = tree_world(world, view=d["view"])

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            tree = pane(app, "trees").query_one(tui_blocks.Tree)

            def log():
                return w.desk._wins[wid].inst.state["log"]
            tree.focus()
            await settle(pilot, 0.1)
            tree.move_cursor(row=2)
            await pilot.press("enter")
            await pilot.press("space")
            await settle(pilot, 0.2)
            assert log() == []                                                         # a leaf: no on_click, nothing to toggle
            tree.move_cursor(row=1)
            await pilot.press("enter")
            await until(pilot, lambda: len(log()) == 1, "the toggle")
            await pilot.click(tree, offset=(10, 0))
            await until(pilot, lambda: len(log()) == 2, "a click on a parent's name")
            assert log() == [["flip", "app"], ["flip", "src"]]
    run(go())


def test_a_click_on_the_arrow_toggles_and_one_on_the_rest_of_the_row_acts_and_a_click_on_nothing_does_nothing(world):
    w, wid = tree_world(world)

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            tree = pane(app, "trees").query_one(tui_blocks.Tree)

            def log():
                return w.desk._wins[wid].inst.state["log"]
            await pilot.click(tree, offset=(2, 1))                                     # the arrow of app (depth 1)
            await until(pilot, lambda: len(log()) == 1, "the arrow")
            await pilot.click(tree, offset=(9, 1))                                     # its name
            await until(pilot, lambda: len(log()) == 2, "the name")
            await pilot.click(tree, offset=(1, 1))                                     # the indent of a child: the row
            await until(pilot, lambda: len(log()) == 3, "the indent")
            assert log() == [["flip", "app"], ["pick", "app", "app"], ["pick", "app", "app"]] and tree.cursor_row == 1
            await pilot.click(tree, offset=(2, 2))                                     # the arrow place of a leaf (lib, with app shut): a click on the row
            await until(pilot, lambda: len(log()) == 4, "a leaf")
            assert log()[3] == ["pick", "lib", "lib"]
    run(go())


def test_a_tree_keeps_the_cursor_on_its_item_the_scroll_and_the_focus_when_the_list_changes(world):
    w, _wid = tree_world(world)

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            p = pane(app, "trees")
            tree = p.query_one(tui_blocks.Tree)
            tree.focus()
            await settle(pilot, 0.1)
            await pilot.press("end")
            await pilot.press("up", "up")
            await settle(pilot, 0.1)
            on = lines(tree)[tree.cursor_row].split()[-1]
            top = tree.scroll_y
            assert tree.row_count > 16 and top > 0 and on not in ("src", "docs")
            await pilot.press("u")                                                     # a new item at the top: every item moves down, the cursor is on the same one
            await until(pilot, lambda: lines(tree)[0].endswith("new"), "the new item")
            await settle(pilot, 0.1)
            assert lines(tree)[tree.cursor_row].split()[-1] == on and tree.scroll_y == top and app.focused is tree
            await pilot.press("t")                                                     # a frame that changes something else
            await settle(pilot, 0.2)
            assert lines(tree)[tree.cursor_row].split()[-1] == on and tree.scroll_y == top and app.focused is tree
            tree.move_cursor(row=4)
            assert lines(tree)[4].endswith("util")
            await pilot.press("r")                                                     # an item above the cursor goes out of the list (the third one: `r` takes the third out)
            await settle(pilot, 0.2)
            assert lines(tree)[tree.cursor_row].endswith("util") and tree.cursor_row == 3 and all(not x.endswith("app") for x in lines(tree)) and app.focused is tree
    run(go())


def test_the_cursor_of_a_tree_goes_to_the_nearest_item_above_when_its_item_is_gone_and_to_the_selected_item_when_the_app_selects_another(world):
    w, _wid = tree_world(world)

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            tree = pane(app, "trees").query_one(tui_blocks.Tree)
            tree.focus()
            await settle(pilot, 0.1)
            assert lines(tree)[tree.cursor_row].endswith("main")                       # the selected one at the start
            await pilot.press("r")                                                     # main is gone: the nearest one above it, app
            await until(pilot, lambda: all(not x.endswith("main") for x in lines(tree)), "main gone")
            await settle(pilot, 0.1)
            assert lines(tree)[tree.cursor_row].endswith("app") and app.focused is tree
            await pilot.press("s")                                                     # the app selects util: the cursor goes with the selection
            await until(pilot, lambda: lines(tree)[tree.cursor_row].endswith("util"), "the cursor on util")
            tree.move_cursor(row=0)
            await pilot.press("t")                                                     # the same selection again: the cursor stays where the person put it
            await settle(pilot, 0.2)
            assert tree.cursor_row == 0
            await pilot.press("x")                                                     # src shut (and docs open): the selected item is out of sight, the cursor's own item stays
            await until(pilot, lambda: lines(tree)[0].startswith("▸"), "src shut")
            assert tree.cursor_row == 0 and "selected" not in tree.b
    run(go())


def test_a_card_table_with_activate_runs_on_the_clicks_it_says():
    async def go():
        fc, fired = FakeCockpit(), []
        app = tui.Tui(fc)
        app.fire = lambda ref, event=None, values=None: fired.append((ref[1], values["n"]))
        async with app.run_test(size=(100, 40)) as pilot:
            def table(activate):
                return {"type": "table", "columns": ["n"], "rows": [["a"], ["b"]], "on_row": {"run": "cat {n}"}, "activate": activate}
            fc.emit("ui", ui="u1", pinned=None, payload={"title": "T", "blocks": [table("click"), table("double")]})
            await until(pilot, lambda: len(app.query(tui_blocks.Rows)) == 2 and app.query(tui_blocks.Rows)[1].region, "the card")
            one, two = app.query(tui_blocks.Rows)
            await pilot.click(one, offset=(2, 2))
            await until(pilot, lambda: fired, "one click")
            await pilot.click(two, offset=(2, 2))
            await settle(pilot, 0.6)
            assert fired == [(0, "b")]
            await pilot.click(two, offset=(2, 2), times=2)
            await until(pilot, lambda: len(fired) == 2, "two clicks")
            assert fired[1] == (1, "b")
    run(go())


def test_rows_that_turn_round_under_a_selection_leave_the_cursor_where_the_person_took_it_and_a_second_click_on_another_table_is_nobodys(world):
    w = world()
    def on(tag):
        return {"on": tag, "with": ["=id"]}
    w.ui.put_app("live", {"title": "Live", "state": {"sel": "a", "log": [], "r": [{"id": x, "cells": [x]} for x in "abcd"]},
                          "on": {"turn": {"do": [{"set": {"r": "=slice(r, 1, 4) + [r[0]]"}}]}, "sel": {"args": ["id"], "do": [{"set": {"sel": "=id"}}]},
                                 "open": {"args": ["id"], "do": [{"set": {"log": "=push(log, id, 9)"}}]}}, "keys": {"t": ["turn"]},
                          "view": [{"type": "table", "columns": ["n"], "rows": "=r", "selected": "=sel", "on_select": on("sel"), "on_open": on("open")}]}, "user")
    wid = w.desk.open("live")
    def state():
        return w.desk._wins[wid].inst.state

    async def go():
        async with desktop(w) as (app, pilot):
            t = pane(app, "live").query_one(tui_blocks.Rows)

            async def turn():
                first = str(t.get_row_at(0)[0])
                w.desk.event(wid, w.win(wid)["frame"]["rev"], key="t")
                await until(pilot, lambda: str(t.get_row_at(0)[0]) != first, "the rows turned")
            await turn()
            assert t.b["selected"] == 3 and t.cursor_row == 3          # the cursor was on the selected row: it goes with it
            t.focus()
            t.move_cursor(row=1)
            await turn()
            assert t.b["selected"] == 2 and t.cursor_row == 1          # the person took it elsewhere: it stays there
            at = t.b["ids"][1]
            await pilot.press("enter")
            await until(pilot, lambda: state()["log"], "the open")
            assert state()["log"] == [at] and at != "a"
            t.seen = None          # the first click of this pair was on something that is gone
            t.post_message(events.Click(t, 2, 1, 0, 0, 1, False, False, False, style=Style.from_meta({"row": 0, "column": 0}), chain=2))
            await settle(pilot, 0.2)
            assert state()["log"] == [at] and state()["sel"] == "a"
    run(go())


# ---- columns (a pane marker of an app's view) and flat buttons (#63) --------------------------------------------------------------------------
def open_panes(w, **put):
    w.desk.put_app("panes", {**panes_app(), **put}, "user")


def tile_of(p, label):
    return next(t for t in p.query(tui_blocks.Tile) if str(t.content) == label)


def test_columns_stand_side_by_side_wrap_when_their_spans_pass_12_and_stack_in_a_narrow_window(world):
    w = world()
    open_panes(w)

    async def go():
        async with desktop(w, size=(120, 40)) as (app, pilot):
            p = pane(app, "panes")
            nav, mid, side, status, head = (p.cols[k].region for k in (1, 4, 7, 9, None))
            assert nav.y == mid.y == side.y and nav.x < mid.x < side.x and head.y < nav.y < status.y and head.width == status.width
            assert abs(nav.width * 2 - mid.width) <= 2 and abs(nav.width - side.width) <= 1, (nav, mid, side)      # 3 : 6 : 3 of 12
            await hit(pilot, tile_of(p, "Wide"))                       # the main column takes 9: 3 + 9 + 3 passes 12 and the side one starts a row
            await until(pilot, lambda: p.cols[7].region.y > p.cols[4].region.y, "the wrap")
            assert p.cols[7].region.x == p.cols[1].region.x and p.cols[9].region.y > p.cols[7].region.y and p.cols[4].region.width > 2 * p.cols[1].region.width
            await hit(pilot, tile_of(p, "Side"))                       # the side column closes: its widgets and its place are gone, the rest stays
            await until(pilot, lambda: 7 not in p.cols, "the column closed")
            assert 8 not in p.widgets and 5 in p.widgets and p.cols[9].region.y > p.cols[4].region.y
            await pilot.resize_terminal(30, 40)                        # a narrow window: every column has its own row
            await until(pilot, lambda: p.narrow, "the narrow window")
            await settle(pilot, 0.1)
            regions = [p.cols[k].region for k in (1, 4, 9)]
            assert len({r.x for r in regions}) == 1 and regions[0].y < regions[1].y < regions[2].y, regions
    run(go())


def test_a_span_that_changes_and_a_column_that_closes_and_opens_keep_what_stays_the_focus_the_caret_and_the_half_typed_text(world):
    w = world()
    open_panes(w)

    async def go():
        async with desktop(w, size=(120, 40)) as (app, pilot):
            p = pane(app, "panes")
            form = p.query_one(tui_blocks.Form)
            field = form.fields["t"][1]
            kept = {k: id(x) for k, x in p.widgets.items() if k != 8}
            field.focus()
            await settle(pilot, 0.05)
            await pilot.press("a", "b")
            for label in ("Wide", "Side", "Side", "Wide"):            # the span changes, the side column closes and opens again, the span comes back
                w.press(p.wid, label)
                await settle(pilot, 0.1)
                assert app.focused is field and field.value == "ab" and field.cursor_position == 2, label
                await pilot.press("c")
                await pilot.press("backspace")
            await until(pilot, lambda: 7 in p.cols and p.cols[7].region.y == p.cols[4].region.y, "everything as it was")
            assert {k: id(x) for k, x in p.widgets.items() if k != 8} == kept and form.parent is p.cols[4]
            await pilot.press("d")
            assert field.value == "abd" and app.focused is field
    run(go())



TOOLBAR_APP = {"title": "Bar", "view": [{"type": "buttons", "variant": "flat", "align": "left", "items": [{"label": name, "on_click": {"on": "x"}} for name in ("Open", "Rename", "Delete", "A longer one")]},
                                        {"type": "buttons", "columns": 2, "items": [{"label": "One", "on_click": {"on": "x"}}, {"label": "Two", "on_click": {"on": "x"}}]}],
               "on": {"x": {"do": []}}}


def test_flat_buttons_have_their_own_width_from_the_left_wrap_and_show_focus_hover_and_pressed_without_a_box(world):
    w = world()
    w.desk.put_app("bar", TOOLBAR_APP, "user")

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            w.restyle(parse_setting("theme", "nord"))      # a palette: a boxed tile is a filled row
            await until(pilot, lambda: app.ansi_color is False, "the palette")
            p = pane(app, "bar")
            open_, rename, delete, longer = (tile_of(p, n) for n in ("Open", "Rename", "Delete", "A longer one"))
            two = tile_of(p, "Two")
            assert open_.region.x == p.cols[None].region.x and open_.region.width == len("Open") + 2 and rename.region.x == open_.region.right + 1      # packed from the left, no stretch
            assert two.region.width > 20 and not two.has_class("-flat") and open_.parent.has_class("-flat")                                           # the boxed block still shares the row out
            assert open_.styles.background.a == 0 and two.styles.background.a == 1
            await settle(pilot, 0.05)
            before = open_.styles.background
            open_.focus()
            await settle(pilot, 0.1)
            assert open_.styles.background != before and open_.styles.background.a == 1      # the focus is a visible fill
            await pilot.mouse_down(rename)
            assert rename.has_class("-down")
            await pilot.mouse_up(rename)
            assert not rename.has_class("-down")
            open_.focus()
            await pilot.press("right", "right")                       # the arrows go along the toolbar
            assert app.focused is delete
            p.styles.width = 24                                       # a window too narrow for the row: the next button starts a second row, none is cut off
            await until(pilot, lambda: longer.region.y > open_.region.y, "the wrap")
            assert all(t.region.right <= p.grid.region.right for t in (open_, rename, delete, longer))
    run(go())


def test_flat_buttons_in_the_terminals_own_colours_have_no_box_and_the_focus_is_the_reverse_bar(world):
    w = world()
    w.desk.put_app("bar", TOOLBAR_APP, "user")

    async def go():
        async with desktop(w, size=(100, 30)) as (app, pilot):
            p = pane(app, "bar")
            open_, two = tile_of(p, "Open"), tile_of(p, "Two")
            await until(pilot, lambda: two.region.height == 3, "the plain tiles")
            assert open_.region.height == 1 and not open_.styles.border.top[0]      # a flat one is a label, not a box
            open_.focus()
            await settle(pilot, 0.1)
            assert "reverse" in str(open_.styles.text_style)
    run(go())


def test_a_hot_reload_that_drops_a_block_of_a_column_shifts_the_ids_after_it_and_the_window_still_draws(world):
    """The ids are places in the view: with the form gone, the text after it has the form's id, in the same column."""
    w = world()
    open_panes(w)

    async def go():
        async with desktop(w, size=(120, 40)) as (app, pilot):
            p = pane(app, "panes")
            w.desk.put_app("panes", {**panes_app(), "view": [b for n, b in enumerate(panes_app()["view"]) if n != 5]}, "user")
            await until(pilot, lambda: not p.query(tui_blocks.Form), "the form gone")
            assert not p.err.display and set(p.cols) == {None, 1, 4, 6, 8} and len(p.query(tui_blocks.Tiles)) == 1
            assert p.cols[1].region.y == p.cols[4].region.y == p.cols[6].region.y < p.cols[8].region.y
    run(go())


def kids_of(p):
    """Every widget that stands in a column of the window: it is what is on the screen, whatever `p.widgets` says."""
    return [w for c in p.cols.values() for w in c.children]


def put_view(w, view, **state):
    w.desk.put_app("rl", {"title": "Reload", "state": {"on": True, **state}, "on": {"x": {"do": [{"set": {"on": "=not on"}}]}}, "view": view}, "user")


def test_a_hot_reload_that_makes_a_block_id_a_pane_marker_leaves_no_ghost_widget(world):
    """The ids are places in the view: `[text, form, button, text]` then `[text, pane, form, pane, button, text]` makes ids 1 and 3 markers, which hold no widget."""
    w = world()
    form = {"type": "form", "fields": [{"name": "t", "type": "text"}], "submit": {"on": "x"}}
    button = {"type": "button", "label": "Go", "on_click": {"on": "x"}}
    put_view(w, [{"type": "text", "text": "A"}, form, button, {"type": "text", "text": "B"}])

    async def go():
        async with desktop(w, size=(120, 40)) as (app, pilot):
            p = pane(app, "rl")
            assert len(kids_of(p)) == 4
            put_view(w, [{"type": "text", "text": "A"}, {"type": "pane", "span": 6}, form, {"type": "pane", "span": 6}, button, {"type": "text", "text": "B"}])
            await until(pilot, lambda: set(p.cols) == {None, 1, 3}, "the columns")
            await settle(pilot, 0.1)
            assert len(kids_of(p)) == 4 and len(p.query(tui_blocks.Form)) == 1 and len(p.query(tui_blocks.Btn)) == 1 and set(p.widgets) == {0, 2, 4, 5}
            assert {id(x) for x in kids_of(p)} == {id(x) for x in p.widgets.values()}
    run(go())


def test_a_block_that_is_hidden_inside_an_open_column_loses_its_widget_and_one_that_moves_to_another_column_gets_a_new_one(world):
    w = world()
    put_view(w, [{"type": "pane", "span": 6}, {"type": "text", "text": "A"}, {"type": "text", "text": "gone", "show": "=on"}, {"type": "text", "text": "C"},
                 {"type": "pane", "span": 6}, {"type": "text", "text": "D"}, {"type": "button", "label": "ok", "on_click": {"on": "x"}}], on=True)

    async def go():
        async with desktop(w, size=(120, 40)) as (app, pilot):
            p = pane(app, "rl")
            assert len(kids_of(p)) == 5
            w.press(p.wid, "ok")      # flips `on`: the block that shows only then is not in the frame any more
            await until(pilot, lambda: len(kids_of(p)) == 4, "the hidden block's widget gone")
            assert 2 not in p.widgets and {id(x) for x in kids_of(p)} == {id(x) for x in p.widgets.values()}
            was = p.widgets[3]
            put_view(w, [{"type": "pane", "span": 6}, {"type": "text", "text": "A"}, {"type": "text", "text": "B"}, {"type": "text", "text": "C"}, {"type": "text", "text": "D"}, {"type": "text", "text": "E"},
                         {"type": "button", "label": "ok", "on_click": {"on": "x"}}])
            await until(pilot, lambda: len(kids_of(p)) == 6 and set(p.cols) == {0}, "one column")      # id 4 was the second marker: its widgets moved to the first column
            await settle(pilot, 0.1)
            assert p.widgets[3] is was and all(x.is_attached and x.parent is p.cols[0] for x in p.widgets.values()) and {id(x) for x in kids_of(p)} == {id(x) for x in p.widgets.values()}
    run(go())


@pytest.mark.parametrize("size", [(120, 30), (36, 30)])
def test_a_lone_button_is_as_wide_as_its_label_and_stands_at_the_left_in_a_wide_and_in_a_narrow_window(world, size):
    """What the terminal always drew for a `button` block (a `Btn` in a card): the width of its label, not the window's."""
    w = world()
    w.desk.put_app("one", {"title": "One", "view": [{"type": "text", "text": "x"}, {"type": "button", "label": "Go", "on_click": {"on": "x"}}], "on": {"x": {"do": []}}}, "user")

    async def go():
        async with desktop(w, size=size) as (app, pilot):
            p = pane(app, "one")
            btn = p.query_one(tui_blocks.Btn)
            card = tui_blocks.Btn({"type": "button", "label": "Go"})
            await app.mount(card)
            await settle(pilot, 0.1)
            assert 0 < btn.region.width == card.region.width < p.grid.region.width // 2 and btn.region.x == p.grid.region.x, (btn.region, card.region)
    run(go())


COMBOS = {"boxed": {}, "flat": {"variant": "flat"}, "left": {"align": "left"}, "left flat": {"align": "left", "variant": "flat"}}


@pytest.mark.parametrize("look", ["plain", "palette"])
@pytest.mark.parametrize("room", ["roomy", "short"])
def test_every_kind_of_buttons_block_shows_its_labels_in_both_looks_in_a_roomy_and_a_short_window(world, look, room):
    """In a roomy window boxes are 3 high in the plain look (a border has to fit), and in a palette too (a filled row) unless they are left ones; flat ones are 1.
    The short window would scroll with those, so every button in it is one line."""
    w = world()
    w.desk.put_app("kinds", {"title": "Kinds", "on": {"x": {"do": []}},
                             "view": [{"type": "buttons", **kw, "items": [{"label": name, "on_click": {"on": "x"}}, {"label": name + "2", "on_click": {"on": "x"}}]} for name, kw in COMBOS.items()]}, "user")

    async def go():
        async with desktop(w, size=(120, 70) if room == "roomy" else (120, 12)) as (app, pilot):
            if look == "palette":
                w.restyle(parse_setting("theme", "nord"))
                await until(pilot, lambda: app.ansi_color is False, "the palette")
            p = pane(app, "kinds")
            if room == "roomy":
                p.styles.width, p.styles.height = 100, 60
            await until(pilot, lambda: p.roomy == (room == "roomy"), "the room")
            await settle(pilot, 0.1)
            got = {name: tile_of(p, name) for name in COMBOS}
            assert all(t.content_size.height >= 1 for t in got.values()), {n: (t.region.height, t.content_size.height) for n, t in got.items()}      # the label is on screen
            plain, tall = look == "plain", room == "roomy"
            assert {n: t.region.height for n, t in got.items()} == {"boxed": 3 if tall else 1, "flat": 1, "left": 3 if plain and tall else 1, "left flat": 1}, {n: t.region.height for n, t in got.items()}
    run(go())


def test_the_wrap_layout_puts_every_child_where_a_row_by_row_arrangement_does():
    """The first version arranged each child alone to measure it and again in its row; one Horizontal pass cut into rows must give the same places."""
    from textual.app import App
    from textual.geometry import Offset, Size
    from textual.layout import WidgetPlacement
    from textual.layouts.horizontal import HorizontalLayout

    def by_rows(parent, children, size):
        rows, used = [[]], 0
        for c in children:
            put = HorizontalLayout().arrange(parent, [c], size, False)[0]
            used += put.region.width + put.margin.right
            if rows[-1] and used > size.width:
                rows.append([])
                used = put.region.width + put.margin.right
            rows[-1].append(c)
        out, y = [], 0
        for row in rows:
            put = HorizontalLayout().arrange(parent, row, size, False)
            out += WidgetPlacement.translate(put, Offset(0, y))
            y += WidgetPlacement.get_bounds(put).height
        return [(p.widget, p.region, p.margin) for p in out]

    class Probe(App):
        CSS = ".tile {height: 1; margin: 0 1 1 0;} .tiles.-left .tile {width: auto; padding: 0 1;} .tiles {height: auto;}"

        def compose(self):
            self.tiles = tui_blocks.Tiles({"type": "buttons", "align": "left", "items": [{"label": "x" * (1 + n * 7 % 11)} for n in range(40)]}, ("w", 0))
            yield self.tiles

    async def go():
        app = Probe()
        async with app.run_test(size=(80, 40)) as pilot:
            await pilot.pause(0.1)
            t = app.tiles
            for width in (5, 20, 33, 80, 200):
                got = tui_blocks.WrapLayout().arrange(t, list(t.children), Size(width, 40))
                assert [(p.widget, p.region, p.margin) for p in got] == by_rows(t, list(t.children), Size(width, 40)), width
    run(go())


# ---- a list shows its cursor only while it has the focus; a table wider than its place keeps the room of its scrollbar -----------------------------------------------
def lists_app(**table):
    """A table with no row selected and a tree with no item selected, each calling a handler that logs what it was given."""
    return {"title": "Lists", "state": {"log": []},
            "on": {"pick": {"args": ["id"], "do": [{"set": {"log": "=push(log, id, 20)"}}]}},
            "view": [{"type": "table", "columns": ["a", "b", "c"], "rows": {"each": "=[1, 2, 3]", "item": {"id": "=it", "cells": ["=it", "x", "y"]}}, "on_select": {"on": "pick", "with": ["=id"]}, **table},
                     {"type": "tree", "items": [{"id": "r", "label": "root", "expanded": True}, {"id": "k", "label": "kid", "depth": 1}], "on_click": {"on": "pick", "with": ["=id"]}}]}


def painted(widget, y):
    """The background colours (hex) a line of a widget is drawn with."""
    return {seg.style.bgcolor.get_truecolor().hex for seg in widget.render_line(y) if seg.style and seg.style.bgcolor and seg.style.bgcolor.get_truecolor()}


def test_a_list_with_nothing_selected_draws_no_cursor_until_it_has_the_focus_and_keeps_working_by_keyboard_and_a_card_keeps_its_cursor(world):
    w = world()
    w.ui.put_app("lists", lists_app(), "user")
    wid = w.desk.open("lists")
    log = lambda: w.desk._wins[wid].inst.state["log"]

    async def go():
        async with desktop(w, size=(80, 30)) as (app, pilot):
            w.restyle(parse_setting("theme", "nord"))
            await until(pilot, lambda: app.ansi_color is False, "the theme")
            await settle(pilot, 0.1)
            accent = tui.panels.Paint(app.ink).ink["accent"].lower()
            table, tree = pane(app, "lists").query_one(tui_blocks.Rows), pane(app, "lists").query_one(tui_blocks.Tree)
            for lst, first in ((table, 1), (tree, 0)):
                assert lst.show_cursor is False and accent not in painted(lst, first), lst      # no cursor, so no row that looks selected
            table.focus()
            await until(pilot, lambda: table.show_cursor, "the cursor of the table")
            await settle(pilot, 0.1)
            assert accent in painted(table, 1) and tree.show_cursor is False                      # (the first row is the cursor)
            await pilot.press("down", "enter")                                                    # still usable by keyboard with nothing selected
            await until(pilot, lambda: log() == [2], "Enter on the second row")
            tree.focus()
            await until(pilot, lambda: tree.show_cursor and not table.show_cursor, "the cursor moved to the tree")
            await pilot.press("down", "enter")
            await until(pilot, lambda: log() == [2, "k"], "Enter on the second item")
            card = tui_blocks.Rows({"type": "table", "columns": ["a"], "rows": [["x"]], "id": 0}, ("card", 0))
            assert card.show_cursor is True and not card.in_window                                # a card is as it was
    run(go())


def test_a_click_on_a_blurred_list_selects_the_row_under_the_pointer_wherever_the_list_was_scrolled_and_shows_the_cursor_there(world):
    w = world()
    w.ui.put_app("long", {"title": "Long", "state": {"log": [], "ids": list(range(60))}, "on": {"sel": {"args": ["id"], "do": [{"set": {"log": "=push(log, id, 20)"}}]}},
                          "view": [{"type": "table", "columns": ["n"], "rows": {"each": "=ids", "item": {"id": "=it", "cells": ["=it"]}}, "on_select": {"on": "sel", "with": ["=id"]}}]}, "user")
    wid = w.desk.open("long")

    async def go():
        async with desktop(w) as (app, pilot):
            t = pane(app, "long").query_one(tui_blocks.Rows)
            t.scroll_to(y=20, animate=False)
            await settle(pilot, 0.1)
            assert t.show_cursor is False
            await pilot.click(t, offset=(2, 4))
            await until(pilot, lambda: w.desk._wins[wid].inst.state["log"] == [23], "the row under the pointer")
            assert t.show_cursor and t.cursor_row == 23 and t.scroll_y == 20
    run(go())


def test_a_table_wider_than_its_place_is_as_high_as_its_rows_and_its_horizontal_scrollbar(world):
    w = world()
    wide = lists_app()
    wide["state"]["text"] = "long text " * 2
    wide["on"]["shorter"] = {"do": [{"set": {"text": "x"}}]}
    wide["keys"] = {"s": ["shorter"]}
    wide["view"] = [{"type": "table", "columns": ["a", "b", "c", "d", "e", "f"], "rows": {"each": "=[1, 2, 3, 4]", "item": ["=it", "=text", "=text", "=text", "=text", "=text"]}}]
    w.ui.put_app("wide", wide, "user")
    wid = w.desk.open("wide")

    async def go():
        async with desktop(w, size=(50, 30)) as (app, pilot):
            t = pane(app, "wide").query_one(tui_blocks.Rows)
            await until(pilot, lambda: t.show_horizontal_scrollbar, "the scrollbar")
            await settle(pilot, 0.1)
            assert t.scrollable_content_region.height == t.row_count + 1 and t.size.height == t.row_count + 2      # the header, every row, and the bar
            t.focus()
            await pilot.press("end")                                                               # the last row, and the bar does not cover it
            await settle(pilot, 0.1)
            assert t.cursor_row == t.row_count - 1 and t.scroll_y == 0
            w.desk.event(wid, w.win(wid)["frame"]["rev"], key="s")                                 # short cells: no bar, no spare line
            await until(pilot, lambda: not t.show_horizontal_scrollbar, "no scrollbar")
            await settle(pilot, 0.1)
            assert t.size.height == t.row_count + 1
    run(go())


def test_a_long_cell_wraps_in_a_table_and_its_row_is_as_tall_as_it_needs(world):
    """A review in a table: a sentence in a cell is read in full, wrapped in the room the other columns leave (the widest column gives up what is over, 20 cells at the
    least), not cut at the pane's edge. The table is as high as its wrapped rows."""
    w = world()
    said = "Pause does not stop reads. Clicking pause only stops the writes to the log"
    app = {"title": "Review", "view": [{"type": "table", "columns": ["Finding", "Detail"], "rows": [["Pause", said], ["Short", "ok"]]}]}
    w.ui.put_app("review", app, "user")
    w.desk.open("review")

    async def go():
        async with desktop(w, size=(60, 30)) as (app_, pilot):
            t = pane(app_, "review").query_one(tui_blocks.Rows)
            await until(pilot, lambda: t.virtual_size.height > t.row_count + 1 and not t.show_horizontal_scrollbar and t.size.height == t.virtual_size.height, "the sentence to wrap")
            assert next(iter(t.columns.values())).width == 7                       # nothing to scroll to: it all fits
            rows = [r.height for r in t.rows.values()]
            assert rows[0] > 1 and rows[1] == 1 and t.size.height == 1 + sum(rows), (rows, t.size)
            shown = " ".join(t.render_line(y).text for y in range(t.size.height)).split()
            assert said in " ".join(shown)                 # every word, in order, wrapped over the lines of its row
    run(go())


def test_a_refit_queued_for_a_pane_that_is_then_removed_does_nothing(world):
    """`call_after_refresh(self.refit)` runs after the window was closed: it must not read the size of a parent that is gone (it crashed the terminal)."""
    w = world("calc")

    async def go():
        async with desktop(w, size=(140, 40)) as (app, pilot):
            calc = pane(app, "calc")
            calc.call_after_refresh(calc.refit)
            app.desk.drop(calc.wid)
            await settle(pilot, 0.2)                                      # the queued one runs now, and the app does not fail
            assert calc.wid not in app.desk.panes and not calc.is_attached
            assert calc.refit() is False                                  # gone: no parent to measure
    run(go())


# ---- a window whose buttons are many fits them (the owner's 12 x 12 board scrolled) -----------------------------------------------------------------
def board_app(rows, kw):
    return {"title": "Board", "on": {"x": {"do": []}}, "view": [{"type": "text", "text": "a board"},
            {"type": "buttons", **({} if kw.get("align") else {"columns": 12}), **kw, "items": [{"label": ".", "on_click": {"on": "x"}} for _ in range(12 * rows)]}]}


@pytest.mark.parametrize("look", ["plain", "palette"])
@pytest.mark.parametrize("kind", COMBOS)
def test_buttons_are_the_tallest_with_which_the_window_does_not_scroll(world, look, kind):
    w = world()
    w.desk.put_app("board", board_app(12, COMBOS[kind]), "user")

    async def go():
        async with desktop(w, size=(120, 70)) as (app, pilot):
            if look == "palette":
                w.restyle(parse_setting("theme", "nord"))
                await until(pilot, lambda: app.ansi_color is False, "the palette")
            p = pane(app, "board")
            body, tiles = p.grid.parent, next(x for x in p.widgets.values() if isinstance(x, tui_blocks.Tiles))
            for height in (64, 30, 22, 64, 8, 30):      # larger and smaller again: what a height shows does not depend on the one before
                p.styles.width, p.styles.height = 62, height
                await until(pilot, lambda h=height: p.size.height == h - 2, "the size")
                await until(pilot, lambda: tiles.region.height == tiles.lines(tiles.tight) and tiles.tight == next(
                    (n for n in (0, 1, 2) if p.grid.size.height - tiles.region.height + tiles.lines(n) <= body.size.height), 0), f"the buttons at {height}")
                await settle(pilot, 0.05)
                rest = p.grid.size.height - tiles.region.height
                assert tiles.region.height == tiles.lines(tiles.tight), (height, tiles.tight)      # `lines` is what CSS draws
                assert tiles.tight == next((n for n in (0, 1, 2) if rest + tiles.lines(n) <= body.size.height), 0), (height, rest, body.size.height)
                assert body.show_vertical_scrollbar == (p.grid.size.height > body.size.height), height
                if height >= 22 and kind in ("boxed", "flat"):
                    assert not body.show_vertical_scrollbar, (height, tiles.tight)
    run(go())


@pytest.mark.parametrize("themed", [True, False])
def test_an_app_titled_like_the_security_window_is_an_ordinary_window_and_the_real_one_covers_every_window_with_its_fixed_orange(world, home, themed):  # noqa: F811
    from test_tui import write_theme

    from tmk.tui_ask import LOOK, Ask
    if themed:
        write_theme(home, accent="#3366ff")      # the theme's own accent is not the orange
    w = world()
    w.ui.put_app("fake", {"title": "Security: tmk-os asks", "view": [{"type": "text", "text": "hello"}]}, "user")
    w.desk.open("fake")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "fake")
            assert "Security: tmk-os asks" in str(p.border_title) and not isinstance(app.screen, Ask) and not list(app.query("#bar"))      # a window like any other
            w.ck._ask_user("A web page read in this request may have shaped it.", ["run: rm victim"], "run: rm victim", [("Run it", ":approve"), ("Don't", ":no")])
            await until(pilot, lambda: isinstance(app.screen, Ask), "the window")
            bar = app.screen.query_one("#bar")
            if themed:      # whatever the theme says
                assert bar.styles.background.hex == LOOK["bar"].upper() and bar.styles.color.hex == LOOK["ink"].upper()
            else:           # the terminal's own 16 colours: a filled white bar with black words
                assert bar.styles.background.ansi == 7 and bar.styles.color.ansi == 0
            assert str(bar.content) == "!  Security: tmk-os asks"
    run(go())
