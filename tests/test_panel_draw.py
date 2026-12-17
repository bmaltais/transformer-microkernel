"""A panel's face is drawn by the page's strip, which reports how it drew (the page gives it a room: strip.ts), so a brain's edit of the Dock or the top bar is checked like a window's. The wait for that report ends
the moment it comes, and the answer does not blame a page for a drawing nobody reports."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_see_window

world = test_see_window.world      # the fixture: a name bound here is found by pytest


def test_the_answer_about_a_panel_app_waits_only_until_the_strip_reports_its_drawing(world):
    w = world(frontend=False)
    w.desk.subscribe(lambda msg: None, draws=True)      # a page that draws
    w.desk.panels()
    assert w.desk.is_panel("dock")
    win = w.desk._named("dock")
    t0 = time.monotonic()
    report, _, _ = w.desk.seen("dock", 1)      # (nothing reported yet: it waits to its limit)
    assert report is None and time.monotonic() - t0 >= 0.9
    w.desk.drew(win.id, win.inst.since, {"cols": 120, "rows": 2})      # the strip's report
    t0 = time.monotonic()
    report, _, _ = w.desk.seen("dock", 5)
    assert report is not None and report["cols"] == 120 and time.monotonic() - t0 < 1
    assert "no page said" not in w.ck._drawing("dock")      # the answer does not blame a page for a drawing nobody reports
