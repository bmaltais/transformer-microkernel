"""The app windows of the terminal (tmk/tui_windows.py, tmk/tui_blocks.py): the real Tui with a real Desktop (tests/test_desktop.py's World: the layers
in a scratch state dir, a fake clock, fake data sources), driven by Textual's pilot. No kernel, no brain, no terminal."""
import asyncio
import contextlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from test_desktop import World
from test_tui import FakeCockpit, home, run, until  # noqa: F401
from textual.widgets import DataTable, Input

from tmk import panels, tui, tui_blocks, tui_windows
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


@contextlib.asynccontextmanager
async def desktop(world, size=(120, 35), **kw):
    """The Tui on a world's cockpit, with every window that is open already drawn."""
    app = tui.Tui(world.ck, **kw)
    async with app.run_test(size=size) as pilot:
        await until(pilot, lambda: app.desk is not None and len(app.desk.panes) == len(world.desk.snapshot()["windows"]), "the windows")
        await pilot.pause(0.1)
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
            w.desk.configure({"keys": {"f7": "app:calc", "f2": "none"}}, "user")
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


def test_a_cockpit_without_a_desktop_keeps_todays_screen():
    async def go():
        app = tui.Tui(FakeCockpit())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            assert app.desk is None and not app.query("#dock") and [k.key for k in app.query(tui.Key)] == ["f1", "f2", "f3", "f4", "f5", "f10"]
            await pilot.press("f6", "f7")
            assert app.panel is None
    run(go())


def test_the_apps_panel_lists_apps_with_their_key_and_enter_opens_one(world):
    w = world()

    async def go():
        async with desktop(w) as (app, pilot):
            await pilot.press("f6")
            await until(pilot, lambda: app.query(panels.AppsPanel) and "System monitor" in str(app.query_one(panels.AppsPanel).content), "the list")
            text = str(app.query_one(panels.AppsPanel).content)
            assert "Calculator" in text and "F7" in text and "not installed" in text and "CPU, memory" in text
            await pilot.press("down", "up", "enter")                  # the first one (calc), installed by the chrome
            await until(pilot, lambda: app.desk.panes, "the window")
            assert pane(app, "calc") and app.panel is None
    run(go())


# ---- the calculator, by mouse and by keys --------------------------------------------------------------------------------------------------
def test_the_calculator_takes_clicks_and_declared_keys_and_a_click_keeps_the_window_focus(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            wid = next(iter(app.desk.panes))
            tiles = {str(t.content): t for t in app.query(tui_blocks.Tile)}
            await pilot.click(tiles["7"])
            await until(pilot, lambda: w.text(wid).startswith("7"), "the 7")
            assert app.desk.has_focus(pane(app, "calc")) and not isinstance(app.focused, tui_blocks.Tile)
            await pilot.press("plus", "5", "enter")                   # declared keys: + 5 enter
            await until(pilot, lambda: w.text(wid).startswith("12"), "12")
            assert app.query_one(tui_blocks.Display).b["text"] == "12"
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
            await pilot.pause(0.05)
            await pilot.press("p")                                    # the window has it: the declared key
            await until(pilot, lambda: "PAUSED" in w.text(wid), "the pause")
            field = pane(app, "sysmon").query_one(Input)
            field.focus()
            await pilot.pause(0.05)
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
            await pilot.pause(0.05)
            await pilot.press("f", "i")
            cpu = lambda: p.query(tui_blocks.Display).first().b["text"]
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
            await pilot.pause(0.05)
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
    monkeypatch.setattr(w.desk, "fault", lambda win, why: faults.append((win, why)))

    async def go():
        async with desktop(w) as (app, pilot):
            monkeypatch.setattr(tui_blocks.Display, "set_block", lambda self, b: 1 / 0)
            p = pane(app, "calc")
            w.desk.event(p.wid, p.rev, key="5")                       # a new frame with a display: the builder fails
            await until(pilot, lambda: faults, "the fault")
            assert faults[0][0] == p.wid and "ZeroDivision" in faults[0][1]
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
            await pilot.pause(0.05)
            await pilot.mouse_down(calc, offset=(10, 0))              # the title bar
            await pilot.hover(calc, offset=(10 + 6, 0 + 2))
            await pilot.pause(0.1)
            assert (calc.region.x, calc.region.y) == (x0 + 6, y0 + 2)
            await pilot.mouse_up(calc, offset=(10, 0))                # offsets are the moved window's own
            await pilot.pause(0.1)
            assert (calc.region.x, calc.region.y) == (x0 + 6, y0 + 2)
            await pilot.mouse_down(calc, offset=(w0 - 1, h0 - 1))     # the corner
            await pilot.hover(calc, offset=(w0 - 1 + 8, h0 - 1))
            await pilot.pause(0.1)
            await pilot.mouse_up(calc, offset=(w0 + 7, h0 - 1))
            await pilot.pause(0.1)
            assert calc.region.width == min(w0 + 8, area[0] - (x0 + 6))
            calc.focus()
            await pilot.press("ctrl+left")
            await pilot.pause(0.1)
            assert (calc.region.x, calc.region.width) == (app.query_one("#main").region.x, area[0] // 2)
            await pilot.press("ctrl+right")
            await pilot.pause(0.1)
            assert calc.region.right == app.query_one("#main").region.right
            await pilot.press("ctrl+up")
            await pilot.pause(0.1)
            assert (calc.region.width, calc.region.height) == area
            await pilot.press("ctrl+down")                            # restore first ...
            await pilot.pause(0.1)
            assert calc.region.width < area[0] and calc.display
            await pilot.press("ctrl+down")                            # ... then minimize
            await pilot.pause(0.1)
            assert not calc.display and app.focused is app.query_one(tui.Prompt)
            tele.focus()
            await pilot.press("ctrl+n")                               # the next one comes back
            await until(pilot, lambda: calc.display and app.desk.has_focus(calc), "the next window")
            await pilot.press("ctrl+t")
            await pilot.pause(0.1)
            assert tele.region.right <= calc.region.x or calc.region.right <= tele.region.x
            assert not (set(range(*(calc.region.x, calc.region.right))) & set(range(tele.region.x, tele.region.right))) or calc.region.y != tele.region.y
            await pilot.press("ctrl+w")
            await until(pilot, lambda: "calc" not in {p.wname for p in app.desk.panes.values()} and len(w.desk.snapshot()["windows"]) == 1, "the close")
    run(go())


def test_the_marks_in_the_border_close_and_maximize_and_window_keys_leave_the_prompt_alone(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            p = pane(app, "calc")
            await pilot.press("ctrl+w", "ctrl+t", "ctrl+left")        # the prompt has the focus: readline's, not the windows'
            assert app.desk.panes and p.region.x != 0
            await pilot.click(p, offset=(p.hits[0][0] + 1, 0))        # maximize
            await pilot.pause(0.1)
            assert p.region.width == app.desk.area()[0]
            await pilot.click(p, offset=(p.hits[1][0] + 1, 0))        # close
            await until(pilot, lambda: not app.desk.panes and not w.desk.snapshot()["windows"], "the close")
    run(go())


def test_a_resize_keeps_windows_inside_and_a_compact_screen_gives_one_the_whole_area(world):
    w = world("sysmon", "calc")

    async def go():
        async with desktop(w, size=(160, 45)) as (app, pilot):
            await pilot.resize_terminal(70, 20)
            await pilot.pause(0.3)
            area = app.query_one("#main").region
            for p in app.desk.panes.values():
                assert p.region.x >= area.x and p.region.right <= area.right and p.region.bottom <= area.bottom and (p.region.width, p.region.height) == (area.width, area.height)
            await pilot.resize_terminal(150, 40)
            await pilot.pause(0.3)
            for p in app.desk.panes.values():
                assert p.region.width < app.query_one("#main").size.width
    run(go())


def test_layout_side_sets_the_side_column_and_layout_panes_dock_in_it(world):
    w = world("telemetry", "calc")

    async def go():
        async with desktop(w) as (app, pilot):
            main = app.query_one("#main").size.width
            w.desk.configure({"layout": {"side": 40, "panes": ["telemetry"]}}, "user")
            await until(pilot, lambda: pane(app, "telemetry").docked and app.query_one("#side").region.width == round(main * 0.4), "the dock")
            assert pane(app, "telemetry").parent is app.query_one("#dock") and not pane(app, "calc").docked
            w.desk.configure({"layout": {"panes": None}}, "user")
            await until(pilot, lambda: not pane(app, "telemetry").docked, "the window floats again")
    run(go())


# ---- look ----------------------------------------------------------------------------------------------------------------------------------------
def test_a_theme_and_a_density_of_style_tmk_recolour_the_terminal_live(world):
    w = world("calc")

    async def go():
        async with desktop(w) as (app, pilot):
            assert app.ansi_color is True
            w.desk.restyle(parse_setting("theme", "nord"), "user")
            await until(pilot, lambda: app.ansi_color is False, "the theme")
            bg = app.screen.styles.background.hex
            w.desk.restyle(parse_setting("theme", "paper"), "user")
            await until(pilot, lambda: app.screen.styles.background.hex != bg, "the light theme")
            w.desk.restyle({"density": "compact", "window": {"buttons": "left"}}, "user")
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
            await until(pilot, lambda: app.query(tui_blocks.Tile), "the card")
            assert "CPU 37%" in str(app.query_one(tui_blocks.Display).content) and "50%" in str(app.query_one(tui_blocks.Meters).content)
            await pilot.click(list(app.query(tui_blocks.Tile))[1])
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
    drawn = lambda width, ink=None: d.draw(width, panels.Paint(ink)).plain.split("\n")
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
            await pilot.pause(0.1)
            w.desk.open("sysmon")
            for _ in range(3):                                        # frames right behind the open, before the pane is mounted
                w.tick(1.0)
            await until(pilot, lambda: app.desk.panes, "the window")
            await pilot.pause(0.3)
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
