"""The Dock is the face of the dock app (packs/apps/src/dock), an iframe of the page that only the debugger can reach: what the tests of the Dock share to read it and to click in it.
Not a test file. The browser must keep a sandboxed frame in the page's process (cdp_page.IN_PROCESS)."""
import time

ALL = "[...document.querySelectorAll('.tile')]"


def face_ctx(page, marker="lay"):
    """The script context of the Dock's face (the document that has `#lay`), or None while it has none. Another face is found by an element id of its own."""
    main = page.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
    page.pump(0.02)
    live = {}
    for e in page.events:
        if e.get("method") == "Runtime.executionContextCreated":
            live[e["params"]["context"]["id"]] = e["params"]["context"]
        elif e.get("method") == "Runtime.executionContextDestroyed":
            live.pop(e["params"]["executionContextId"], None)
        elif e.get("method") == "Runtime.executionContextsCleared":
            live.clear()
    for c in reversed(list(live.values())):
        if not c["auxData"].get("isDefault") or c["auxData"].get("frameId") == main:
            continue
        try:
            if page.call("Runtime.evaluate", expression=f"!!document.getElementById({marker!r})", contextId=c["id"], returnByValue=True)["result"].get("value"):
                return c["id"]
        except RuntimeError:      # the document was replaced between the list and the call
            continue
    return None


def in_dock(page, js, marker="lay"):
    """What a script gives in the Dock's face (or, by `marker`, the face that has an element of that id); None while there is no face (or its document was just replaced)."""
    ctx = face_ctx(page, marker)
    if ctx is None:
        return None
    try:
        return page.call("Runtime.evaluate", expression=js, contextId=ctx, awaitPromise=True, returnByValue=True)["result"].get("value")
    except RuntimeError as e:
        if "context" in str(e):
            return None
        raise


def until(page, what, fn, seconds=10):
    """The value of `fn()` once it is truthy; the page is read meanwhile."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := fn():
            return got
        page.pump(0.05)
    raise AssertionError(f"timed out waiting for {what}; the page said {page.errors[-3:]}")


KILL_GAP_MS = 1500      # dockstrip.tsx: one destructive act (close, quit, undo, remove) in this time


def page_clock(page):
    """The page's own clock in ms (the strip's gap between destructive acts counts on it): read it right after an act's effect shows, and `after_gap` waits from there."""
    return page.eval("performance.now()")


def after_gap(page, since):
    """Wait until the strip lets another destructive act through: its gap has run on the page's clock since `since` (what `page_clock` gave after the last act)."""
    until(page, "the gap between destructive acts to pass", lambda: page_clock(page) - since > KILL_GAP_MS + 50, seconds=KILL_GAP_MS / 1000 + 5)


def frames(page, n=3):
    """Wait for the page to draw n frames: what its handlers were sent before this has been handled (a test that shows that nothing happened waits here, not for a time)."""
    page.eval(f"(async () => {{ for (let i = 0; i < {n}; i++) await new Promise((r) => requestAnimationFrame(r)); return true; }})()")


def clock_ticks(ck, page, n=2):
    """Wait until the Dock's own clock has ticked n more times (the window's `due`, the time of its next tick, moves at each one)."""
    win = ck.desktop._named("dock")
    seen = {win.due}

    def ticked():
        seen.add(win.due)
        return len(seen) > n
    until(page, f"{n} ticks of the Dock's clock", ticked, seconds=2 * n + 6)


def wait_dock(page, js, what, seconds=10):
    return until(page, what, lambda: in_dock(page, js), seconds)


def tiles(page):
    """The labels of the tiles, in the order they are drawn."""
    return in_dock(page, f"{ALL}.sort((a, b) => a.getBoundingClientRect().x - b.getBoundingClientRect().x || a.getBoundingClientRect().y - b.getBoundingClientRect().y).map((e) => e.getAttribute('aria-label'))") or []


def has(page, label):
    return label in tiles(page)


def wait_tile(page, label, seconds=10):
    until(page, f"the tile {label}", lambda: has(page, label), seconds)


def wait_no_tile(page, label, seconds=10):
    until(page, f"the tile {label} to go", lambda: in_dock(page, "true") and not has(page, label), seconds)


def centre(page, label):
    """Where a tile is on the page (the face covers the whole page: its coordinates are the page's)."""
    r = in_dock(page, f"(() => {{ const e = {ALL}.find((x) => x.getAttribute('aria-label') === {label!r}); if (!e) return null; const r = e.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height}}; }})()")
    assert r, f"no tile {label}"
    return r


def settle(page, label):
    """Wait until a tile has stopped moving (a magnified Dock grows under the pointer): what is clicked is where it stays."""
    last = [None]

    def stopped():
        now = in_dock(page, f"(() => {{ const e = {ALL}.find((x) => x.getAttribute('aria-label') === {label!r}); if (!e) return null; const r = e.getBoundingClientRect(); return [r.x, r.y, r.width].map(Math.round).join(); }})()")
        was, last[0] = last[0], now
        return now and now == was
    until(page, f"{label} to stand still", stopped)


def wait_win(page, label, f=None, m=None):
    """Wait until the face knows its tile's window as focused (`f`) and minimized (`m`): a click acts on what the face last heard, so a test that clicks right after the page changed a window waits for this first (a person never clicks that fast)."""
    flags = f"(() => {{ const e = {ALL}.find((x) => x.getAttribute('aria-label') === {label!r}); const w = e && e._it && e._it.w; return w ? [!!w.f, !!w.m] : null; }})()"
    until(page, f"the face to know {label} as f={f} m={m}", lambda: (got := in_dock(page, flags)) and (f is None or got[0] == f) and (m is None or got[1] == m))


def reveal(page):
    """A hidden Dock (autohide, or a maximized window) comes out when the pointer reaches its edge: put the pointer there and wait for it."""
    pos, w, h = wait_dock(page, "[document.documentElement.dataset.pos, innerWidth, innerHeight]", "the Dock's face")
    if not in_dock(page, "document.getElementById('all').classList.contains('hid')"):
        return
    x, y = {"bottom": (w / 2, h - 1), "left": (1, h / 2), "right": (w - 1, h / 2)}[pos]
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    until(page, "the Dock to come out", lambda: in_dock(page, "!document.getElementById('all').classList.contains('hid')"))


def move_to(page, label):
    reveal(page)
    c = centre(page, label)
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=c["x"], y=c["y"])
    settle(page, label)
    return centre(page, label)


def click_tile(page, label):
    c = move_to(page, label)
    page.click(c["x"], c["y"])


def menu_of(page, label):
    """Right-click a tile; the entries of its menu."""
    c = move_to(page, label)
    for kind in ("mousePressed", "mouseReleased"):
        page.call("Input.dispatchMouseEvent", type=kind, x=c["x"], y=c["y"], button="right", clickCount=1)
    return wait_dock(page, "(() => { const m = document.getElementById('menu'); return m.hidden ? null : [...m.querySelectorAll('button')].map((b) => b.textContent); })()", f"the menu of {label}")


def choose(page, label, entry):
    """Right-click a tile and choose an entry of its menu."""
    menu_of(page, label)
    r = in_dock(page, f"(() => {{ const b = [...document.querySelectorAll('#menu button')].find((x) => x.textContent === {entry!r}); const r = b.getBoundingClientRect(); return {{x: r.x + r.width / 2, y: r.y + r.height / 2}}; }})()")
    page.click(r["x"], r["y"])
