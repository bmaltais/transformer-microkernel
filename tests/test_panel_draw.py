"""A panel's face is drawn by the page's strip, which reports no frame rev, so a brain's edit of the Dock does not wait for a drawing report that never comes (DRAW_WAIT, one second of every turn)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_see_window

world = test_see_window.world      # the fixture: a name bound here is found by pytest


def test_the_answer_about_a_panel_app_does_not_wait_for_a_report_of_its_drawing(world):
    w = world(frontend=False)
    w.desk.subscribe(lambda msg: None, draws=True)      # a page that draws and reports nothing of a panel
    w.desk.panels()
    assert w.desk.is_panel("dock")
    t0 = time.monotonic()
    report, _, _ = w.desk.seen("dock", 5)
    assert report is None and time.monotonic() - t0 < 1
    assert "no page said" not in w.ck._drawing("dock")      # the answer does not blame a page for a drawing nobody reports
