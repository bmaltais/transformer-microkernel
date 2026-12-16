"""What the tests of the real page share: one headless chromium for a file, a tab for a test, a page with a World behind it (tests/test_desktop.py) and its
apps. Not a test file: a test module imports the fixtures it uses (and `home`, which keeps Omarchy out of the tests)."""
import pytest
from cdp_page import CHROMIUM, IN_PROCESS, Browser
from test_desktop import world  # noqa: F401 - the fixture the pages below build on

from tmk import webui

MARKS = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed")]


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    b = Browser(tmp_path_factory.mktemp("chromium") / "profile", IN_PROCESS)      # (under the run's basetemp: a killed run leaves nothing of its own behind; the Dock is a face, which the debugger reaches only in the page's process)
    yield b
    b.close()


@pytest.fixture
def page(browser):
    p = browser.page()
    yield p
    p.pump()
    errors = [e for e in p.errors if e]
    browser.drop(p)
    assert errors == [], errors


@pytest.fixture
def live(world):  # noqa: F811
    w = world()
    ui = webui.WebUI(w.ck, port=0)
    ui.heartbeat = 0.5
    ui.start()
    yield w, ui
    ui.stop()


def dock_ticks(w, n=4):
    """The dock app (a panel app, opened at start by a real cockpit) of a World that is ticked by hand: open it, and let its clock walk the apps n times."""
    w.desk.panels()
    for _ in range(n):
        w.sources.values["tmk.apps"] = w.desk.listing()      # (the World has no files of /sys: the fact of the apps is what the desktop lists)
        w.tick(2.1)


@pytest.fixture
def waiting_site(world):  # noqa: F811
    """A page on a cockpit whose only brain waits for the Stop: a turn that asks it is parked (#34)."""
    from test_cockpit import FakeBrain
    brain = FakeBrain("b", ["BLOCK"])
    w = world(brain)
    ui = webui.WebUI(w.ck, port=0)
    ui.heartbeat = 0.5
    ui.start()
    yield w, ui, brain
    w.ck.cancel()
    ui.stop()


def counter(**kw):
    return {"title": "Counter", "state": {"n": 0, "hist": []}, "tick": 250,
            "on": {"tick": {"do": [{"set": {"n": "=n + 1", "hist": "=push(hist, n, 12)"}}]}}, "view": [{"type": "display", "text": "=str(n)"}], **kw}


def settle(page, ms=150):
    """For the absence of something: give the page a moment and look (a wait on a condition cannot show that nothing happens)."""
    page.eval(f"new Promise((ok) => setTimeout(ok, {ms}))")


def desk_url(ui):
    return ui.url


def desk_page(page, ui, size=(1100, 700)):
    page.goto(desk_url(ui), *size)
    page.wait("document.activeElement && document.activeElement.classList.contains('tmk-line')", 10, "the Terminal to take the keys")      # (it takes them 50 ms after it opens: a focus given before is taken from the window that has it)


def opened(page, w, ui, name, size=(1100, 700), front=False):
    """Load /desk/, open an app and wait for its window; its id. A window that tmk opens stays behind the Terminal that has the focus (and partly under it): with
    `front` the test does what a person does before aiming at it, a click on its title bar, so that a click at a block lands on the app and not on the Terminal."""
    desk_page(page, ui, size)
    wid = w.desk.open(name)
    page.wait("document.querySelector('.tmk-app .wbody')", what=f"the window of {name}")
    still(page, f"#win-tmk-{wid}")      # the window opens with a short animation (not `pump(0.5)`: a pump ends once the page has said something and gone quiet, so it can return at once)
    if front:
        page.click_on(f"#win-tmk-{wid} .wm-name")
        page.wait(f"document.querySelector('#win-tmk-{wid}[data-focused]')", what="the window to come to the front")
    return wid


def ticks(w, page, n=3):
    """Let the open apps tick n times and wait until the page shows what the last tick made."""
    for _ in range(n):
        w.tick()
    want = w.text(next(x["win"] for x in w.desk.snapshot()["windows"] if not x.get("panel"))).split(" | ")[0]      # (the first window that is not a panel app: the Dock is one)
    page.wait(f"[...document.querySelectorAll('.tmk-app .dv')].some((d) => d.textContent === {want!r})", what="the page to show the new frame")


def still(page, selector):
    """Wait until an element has stopped moving (a window opens with a short animation): what is clicked is where it stays."""
    page.wait("(async (e) => { if (!e) return false; const at = () => JSON.stringify(e.getBoundingClientRect()), a = at(); await new Promise((r) => setTimeout(r, 90)); return a === at(); })"
              f"(document.querySelector({selector!r}))", 5, f"{selector} to stand still")
