"""What the terminal says it drew (#80): `Pane.facts` and `Desktop.drew` in the real Textual window (offscreen), read back through `uifiles`. Waits on conditions."""
import os
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from test_tui import home, run, until  # noqa: F401
from test_tui_windows import desktop, pane, settle, world  # noqa: F401

from tmk import uifiles
from tmk.tui_windows import Pane

ROWS = [{"id": str(i), "cells": [f"row {i}", "x" * 10]} for i in range(40)]
APP = {"title": "Pad", "window": {"w": 480, "h": 340}, "state": {"n": 0},
       "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}},
       "view": [{"type": "text", "text": "pad"},
                {"type": "buttons", "columns": 3, "items": [{"label": "Reset the whole board now", "on_click": {"on": "go"}}, {"label": "Ok", "on_click": {"on": "go"}}]},
                {"type": "table", "columns": ["a", "b"], "rows": ROWS},
                *({"type": "text", "text": f"line {i}"} for i in range(12))]}
GO = {"on": "go"}
FITS = {"title": "Fits", "on": {"go": {"do": []}}, "view": [{"type": "text", "text": "hello"}, {"type": "buttons", "columns": 2, "items": [{"label": "A", "on_click": GO}, {"label": "B", "on_click": GO}]}]}


def drawn(w, name, cols, rows):
    """The report of the window `name` once it is drawn for a body of cols x rows."""
    report = []

    def there():
        report[:] = [w.desk.seen(name)[0]]
        return report[0] is not None and (report[0]["cols"], report[0]["rows"]) == (cols, rows)
    return report, there


def test_the_layout_agrees_with_the_widgets_at_two_sizes_and_says_what_is_cut_or_out_of_sight(world):  # noqa: F811
    w = world()
    w.ui.put_app("pad", APP, "user")
    w.desk.open("pad")

    async def go():
        async with desktop(w, size=(150, 50)) as (tui, pilot):
            p = pane(tui, "pad")
            cuts = []
            for cols, rows in ((60, 24), (30, 12)):
                tui.desk.place(p, (2, 1, cols + 4, rows + 2))
                report, there = drawn(w, "pad", cols, rows)
                await until(pilot, there, f"the report of {cols}x{rows}")
                await settle(pilot, 0.2)
                await until(pilot, there, "the report again")
                r, top = report[0], p.grid.region
                assert (r["cols"], r["rows"]) == p.room()
                for b in r["blocks"]:                      # each block is where its widget is, and as big
                    reg = p.widgets[b["id"]].region
                    assert (b["x"], b["y"], b["w"], b["h"]) == (reg.x - top.x, reg.y - top.y, reg.width, reg.height), b
                table = next(b for b in r["blocks"] if b["type"] == "table")
                assert table["out"] == 0 and (cols == 60 or table["y"] + table["h"] > rows)      # a table scrolls by itself: no fault, though it reaches past the window
                assert r["need"] == max(b["y"] + b["h"] for b in r["blocks"]) and r["need"] > rows
                for b in r["blocks"]:
                    assert b["out"] == (0 if b["type"] == "table" else max(min(b["h"], b["y"] + b["h"] - rows), 0)), b
                said = uifiles.problems(r)
                last = max(r["blocks"], key=lambda b: b["id"])
                assert f"view.{last['id']}: 1 of 1 rows out of sight" in said and not any(f"view.{table['id']}:" in x for x in said), said
                buttons = next(b for b in r["blocks"] if b["type"] == "buttons")
                cuts.append(buttons["cut"])
                assert f"view.{buttons['id']}: {buttons['cut']} columns cut off" in said and "cut" in uifiles.layout(r, {})
            assert 0 < cuts[0] < cuts[1]                    # the label is cut more in the narrower window
    run(go())


def test_a_label_that_is_cut_and_an_app_that_fits_and_a_failing_expression(world):  # noqa: F811
    w = world()
    w.ui.put_app("fits", FITS, "user")
    w.ui.put_app("pad", {**APP, "view": [APP["view"][1]]}, "user")
    w.sources.values["host.info"] = {"name": ""}      # the trial has other data: a real source that is empty breaks the expression
    w.ui.put_app("bad", {"title": "Bad", "data": {"info": "host.info"}, "view": [{"type": "text", "text": '=str(1 // len(if_none(info.name, "x")))'}]}, "user")
    for n in ("fits", "pad", "bad"):
        w.desk.open(n)

    async def go():
        async with desktop(w, size=(150, 50)) as (tui, pilot):
            for n in ("fits", "pad", "bad"):
                tui.desk.place(pane(tui, n), (2, 1, 34, 10))
            await until(pilot, lambda: all(w.desk.seen(n)[0] for n in ("fits", "pad")), "the reports")
            await settle(pilot, 0.2)
            assert uifiles.problems(w.desk.seen("fits")[0]) == [] and "it fits" in uifiles.layout(*w.desk.seen("fits")[:2])      # an app that fits reports nothing
            report = w.desk.seen("pad")[0]
            assert next(b for b in report["blocks"] if b["type"] == "buttons")["cut"] > 0
            assert any("columns cut off" in x for x in uifiles.problems(report))
            await until(pilot, lambda: w.desk.seen("bad")[1]["error"], "the error")
            frame = w.desk.seen("bad")[1]
            assert frame["error"] and uifiles.problems(w.desk.seen("bad")[0], frame["error"])[0].startswith("error: ")
            assert "error: " in uifiles.layout(w.desk.seen("bad")[0], frame)
    run(go())


def test_a_report_that_waits_in_a_blocked_outbox_is_replaced_by_the_newer_facts_never_by_a_none(world):  # noqa: F811
    w = world()
    w.ui.put_app("pad", FITS, "user")
    w.desk.open("pad")

    async def go():
        async with desktop(w, size=(150, 50)) as (tui, pilot):
            p = pane(tui, "pad")
            await until(pilot, lambda: w.desk.seen("pad")[0], "the first report")
            gate = threading.Event()
            tui.outbox.put(gate.wait, 10)                                       # the outbox is busy: what comes now waits
            for cols in (50, 40, 30):                                           # three sizes, each drawn and said while the outbox is blocked
                tui.desk.place(p, (2, 1, cols + 4, 12))
                await until(pilot, lambda cols=cols: p.room()[0] == cols, "the size")
                await settle(pilot, 0.3)
            assert w.desk.seen("pad")[0]["cols"] not in (50, 40, 30)           # none of it has got through
            gate.set()
            await until(pilot, lambda: w.desk.seen("pad")[0]["cols"] == 30, "the newest facts")      # the one that waited was the newest, with its facts
    run(go())


def test_a_window_with_a_block_that_is_not_laid_out_gives_no_report_not_a_fit():
    def pane(width, widgets=True):
        reg = SimpleNamespace(x=0, y=0, width=width, height=1, right=width, bottom=1)
        return SimpleNamespace(room=lambda: (40, 10), grid=SimpleNamespace(is_mounted=True, region=SimpleNamespace(x=0, y=0)), cut=Pane.cut,
                               frame={"blocks": [{"id": 0, "type": "pane"}, {"id": 1, "type": "text"}]}, widgets={1: SimpleNamespace(region=reg)} if widgets else {})
    assert Pane.facts(pane(0)) is None and Pane.facts(pane(5, widgets=False)) is None      # hidden, or not laid out yet
    assert [b["id"] for b in Pane.facts(pane(5))["blocks"]] == [1]                        # (a pane marker has no widget)
