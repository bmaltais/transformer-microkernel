"""`"height": "fill"` in the page (`fillLists` in tmk/web/desktop.js, desktop.css): the same apps as the terminal's (tests/fill_cases.py), in real headless chromium, at three sizes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fill_cases import CASES, LISTS, SIZES, app, checks, holds
from test_desktop import world  # noqa: F401 - the fixture
from test_web_page import browser, load, opened, page, pytestmark, site  # noqa: F401 - the fixtures and the marks
from test_web_sees import newer, scrolls
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests


def sized(page, wid, wide, high):  # noqa: F811
    """The window as a person would drag it to wide x high pixels."""
    page.eval(f"(() => {{ const e = document.querySelector('.win[data-win={wid}]'); e.style.width = '{wide}px'; e.style.height = '{high}px'; }})()")


def test_a_list_that_fills_takes_the_height_that_is_left_at_three_sizes_and_a_block_that_comes_and_goes_changes_it(site, page):  # noqa: F811
    w, ui = site
    for case in CASES:
        w.ui.put_app(case, app(case), "user")
    load(page, ui, 1000, 800)
    for case in CASES:
        wid = opened(page, w, case)
        report = newer(w, case, None)      # (the window is at rest before it is sized)
        for size, (wide, high) in SIZES.items():
            sized(page, wid, wide, high)
            report = newer(w, case, report)
            checks(holds(report, LISTS[case], case), case)
            assert scrolls(page, wid) == (case == "tall"), (case, size)      # a person sees no scroll bar on the window
        if case in ("below", "panes"):      # a person who scrolled the list stays where they are: at a new size, and when a frame comes
            lists = f"[...document.querySelectorAll('.win[data-win={wid}] .fill:is(.tablewrap, .tree)')]"
            page.eval(f"{lists}.forEach((e) => {{ e.scrollTop = 1000; }})")
            sized(page, wid, wide + 20, high + 20)
            report = newer(w, case, report)
            w.desk.event(wid, w.desk.seen(case)[1]["rev"], key="n")
            report = newer(w, case, report)
            assert page.eval(f"{lists}.map((e) => Math.round(e.scrollTop))") == [1000] * LISTS[case]
        if case == "show":
            tall = holds(report, 1)[0]["h"]
            for _ in "ff":      # the buttons go, then come back
                w.desk.event(wid, w.desk.seen(case)[1]["rev"], key="f")
                report = newer(w, case, report)
                now = holds(report, 1)[0]["h"]
                assert (now > tall) == (len(report["blocks"]) == 1), report
        page.eval(f"document.querySelector('.win[data-win={wid}] .wb.close').click()")
