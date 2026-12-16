"""A picture of tmk's own desktop for a brain that reads images (`use NAME {shot}`). Never of the person's screen and never from the person's page: tmk opens its own /desk/ in a headless chromium,
the same server and state and page code, at the size the person's page said in its scene, with a throwaway profile and no display. That copy is a reader: it sends `X-TMK-Viewer` with every
request (`WebUI.viewing`), so the server lets it read and ask for a face's document and refuses every other post (no scene, no focus, no size, no click). Chromium is needed for this alone.

`take(url, viewer, want, scene)` is the one function: PNG bytes and "", or None and the sentence that says why not."""
import contextlib
import json
import shutil
import tempfile
import threading
import time
from pathlib import Path

from .cdp import CHROMIUM, Browser

LONG_EDGE = 1568      # px: a picture that is longer is scaled down to it (about 650 image tokens for 800x600, and no more than a brain would shrink itself)
SIZE = (1280, 800)      # the page's size when no page has said how big it is
WAIT = 12.0      # seconds the copy of the desk may take to show what is asked for
FRONT = 2147483000      # the z-index that brings the window to be photographed over every other (the copy orders its windows as it likes, the person's order is not known to it)
_LOCK = threading.Lock()      # one picture at a time, for every turn: a chromium is a heavy thing to start, and four of them would each be one
NOT_WANTED = "it is not wanted any more"
NO_CHROMIUM = "no picture can be made: this needs chromium (or chrome) installed, and none was found"
# before the page's own code: keep what the copy would say of its desktop (its post is refused; what it says is only used to match the size of the person's page)
SPY = ("window.__scene = null; const f = window.fetch; window.fetch = (u, o) => { try { if (String(u).includes('desk_scene')) window.__scene = JSON.parse(o.body); } catch (e) {} return f(u, o); };")
SETTLE = ("(async () => { const g = (e) => JSON.stringify(e.getBoundingClientRect()); const ws = [...document.querySelectorAll('[id^=win-]')]; const a = ws.map(g);"
          "await new Promise((r) => setTimeout(r, 120)); await document.fonts.ready; return ws.every((e, i) => g(e) === a[i]); })()")      # (a window opens with a short animation)


def _fit(page, scene):
    """The copy's page is the person's size: its area is what the scene said (a window's chrome and the Dock are the page's own, so the difference is found, not guessed)."""
    for _ in range(3):
        mine = page.wait("window.__scene", WAIT, "the copy of the desk to say how it looks")["area"]
        dw, dh = scene["area"]["w"] - mine["w"], scene["area"]["h"] - mine["h"]
        if not (dw or dh):
            return
        page.size = (page.size[0] + dw, page.size[1] + dh)
        page.eval("window.__scene = null")
        page.resize(*page.size)


def _place(page, scene):
    """The windows are where the person's page has them, as it said (a page keeps them in memory only, so a copy would open them at their first places): a maximized one is at the place the scene
    gives it, one that is minimized or not shown is not drawn at all (it would be open in the copy and could cover what is photographed)."""
    for w in scene["wins"]:
        style = "{display: 'none'}" if w["min"] or not w["shown"] else f"{{left: '{w['x']}px', top: '{w['y']}px', width: '{w['w']}px', height: '{w['h']}px'}}"
        page.eval(f"(() => {{ const e = document.getElementById({json.dumps('win-' + w['id'])}); if (e) Object.assign(e.style, {style}); }})()")


def _raise(page, win):
    """The window to be photographed is the top one: what lies over it in the copy (the copy's own order) is not in its picture, so nothing is in it that its trust does not cover."""
    page.eval(f"(() => {{ const e = document.getElementById({json.dumps('win-' + win)}); if (e) e.style.zIndex = {FRONT}; }})()")


def _frames(page, want):
    """Wait until the page has shown what is asked: every window of `want["wins"]` is there and each face in them has loaded."""
    for win in want["wins"]:
        page.wait(f"document.getElementById({json.dumps('win-' + win)})", WAIT, f"the window {win}")
    n = page.eval("document.querySelectorAll('iframe').length")
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        page.pump(0.05)
        if len({e["params"]["frameId"] for e in page.events if e.get("method") == "Page.frameStoppedLoading"}) > n:      # (the page's own frame stops too)
            break
    page.wait(SETTLE, WAIT, "the windows to stand still")


def _clip(page, want):
    """The part of the page to take: ({x, y, width, height}, why). `want`: `wins` (ids the page has to show), `of` None (the whole page) or the window, `at` the control's box in its face."""
    if want["of"] is None:
        size = page.eval("({w: innerWidth, h: innerHeight})")
        return {"x": 0, "y": 0, "width": size["w"], "height": size["h"]}, ""
    box = page.rect(f"#win-{want['of']}" + (" iframe" if want.get("at") else ""))
    if box is None:
        return None, "the window is not in the copy of the desk"
    x, y, w, h = ([box["x"] + want["at"][0], box["y"] + want["at"][1], *want["at"][2:]] if want.get("at") else [box["x"], box["y"], box["w"], box["h"]])
    left, top = max(x, 0), max(y, 0)
    size = page.eval("({w: innerWidth, h: innerHeight})")
    right, bottom = min(x + w, size["w"]), min(y + h, size["h"])
    if right - left < 1 or bottom - top < 1:
        return None, "what is asked for is out of the page"
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}, ""


def take(url, viewer, want, scene=None, stop=None):
    """(PNG, "") of the desk at `url` (with its token) as `viewer` (a token of `WebUI.viewing`) sees it, or (None, why). `want`: {"wins": ids of the windows the page must show, "of": the id of the
    window to take (None: the whole page), "at": [x, y, w, h] of a control in that window's face}. `scene`: the person's page's account of its desktop (`Desktop.scene_view`), for its size and its windows.
    One at a time, whatever the turn: a picture waits its turn for the one before it, and gives up (as one that is running does, at its next step) when `stop` (an Event) is set."""
    if CHROMIUM is None:
        return None, NO_CHROMIUM
    while not _LOCK.acquire(timeout=0.1):
        if stop and stop.is_set():
            return None, f"no picture was made: {NOT_WANTED}"
    try:
        return _take(url, viewer, want, scene, stop)
    finally:
        _LOCK.release()


def _take(url, viewer, want, scene, stop):
    cache = Path.home() / ".cache"
    root = Path(tempfile.mkdtemp(prefix="tmk-shot-", dir=cache if cache.is_dir() else Path.home()))      # the home disk, not the tmpfs
    browser = None
    try:
        browser = Browser(root / "profile")
        page = browser.page(*(size := (scene["area"]["w"], scene["area"]["h"]) if scene else SIZE))
        page.size, page.halt = size, stop
        page.call("Network.enable")
        page.call("Network.setExtraHTTPHeaders", headers={"X-TMK-Viewer": viewer})
        page.call("Page.addScriptToEvaluateOnNewDocument", source=SPY)
        page.call("Page.navigate", url=url)
        if scene:
            _fit(page, scene)
        _frames(page, want)
        if scene:
            _place(page, scene)
        if want["of"] is not None:
            _raise(page, want["of"])
        if scene or want["of"] is not None:
            page.wait(SETTLE, WAIT, "the windows to stand still")
        clip, why = _clip(page, want)
        if clip is None:
            return None, why
        return page.shot(scale=min(1, LONG_EDGE / max(clip["width"], clip["height"])), **clip), ""
    except Exception as e:      # noqa: BLE001 - whatever the page or the browser did: the person and the brain get one sentence, never a trace
        return None, f"no picture could be made: {str(e).splitlines()[0][:160] if str(e) else type(e).__name__}"
    finally:
        with contextlib.suppress(Exception):
            browser and browser.close()
        shutil.rmtree(root, ignore_errors=True)
