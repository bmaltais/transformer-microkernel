"""A headless chromium for the tests of /desk/ (tests/test_desk_*.py): tmk/cdp.py (the DevTools code tmk/shot.py shares) and the real pointer and key input only a test needs."""
import contextlib

from tmk import cdp
from tmk.cdp import CHROMIUM, FLAGS, WS  # noqa: F401 - what the tests import from here

IN_PROCESS = ["--disable-features=IsolateSandboxedIframes"]      # a sandboxed frame (a face, an html card) stays in the page's process, so the debugger can run a script in it
MODS = {"alt": 1, "ctrl": 2, "meta": 4, "shift": 8}


class Page(cdp.Page):
    """A tab with real input. `errors` collects what the page threw or logged as an error; the page keeps the focus when it is not the one in front."""

    def __init__(self, ws):
        self.errors = []
        super().__init__(ws)
        for m in ("Runtime.enable", "Log.enable"):
            self.call(m)
        self.call("Emulation.setFocusEmulationEnabled", enabled=True)

    def _note(self, msg):
        p = msg.get("params", {})
        if msg.get("method") == "Runtime.exceptionThrown":
            d = p["exceptionDetails"]
            self.errors.append((d.get("exception") or {}).get("description") or d.get("text"))
        elif msg.get("method") == "Runtime.consoleAPICalled" and p.get("type") == "error":
            self.errors.append(" ".join(str(a.get("value", a.get("description"))) for a in p.get("args", [])))
        elif msg.get("method") == "Log.entryAdded" and p["entry"].get("level") == "error" and "Failed to load resource" not in p["entry"].get("text", ""):
            self.errors.append(p["entry"]["text"])
        else:
            super()._note(msg)

    def wait(self, js, timeout=5, what=""):
        try:
            return super().wait(js, timeout, what)
        except AssertionError as e:
            raise AssertionError(f"{e}\n  errors: {self.errors[-3:]}") from None

    def goto(self, url, width=1100, height=700):
        self.resize(width, height)
        self.call("Page.navigate", url=url)

    def mouse(self, kind, x, y, **kw):
        return self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=kw.pop("button", "left"), clickCount=kw.pop("clicks", 1), **kw)

    def click(self, x, y, clicks=1):
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for k in range(clicks):
            self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=k + 1)
            self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=k + 1)

    def click_on(self, selector, nth=0, clicks=1):
        r = self.rect(selector, nth)
        assert r and r["w"] > 0, f"nothing to click: {selector}"
        self.click(r["cx"], r["cy"], clicks)

    def drag(self, x0, y0, x1, y1, steps=6, release=True):
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0)
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", clickCount=1)
        for k in range(1, steps + 1):
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0 + (x1 - x0) * k / steps, y=y0 + (y1 - y0) * k / steps, buttons=1)
        if release:
            self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1, button="left", clickCount=1)

    def key(self, key, code=None, mods=(), wait=True):
        """A key down and up as the browser sends them. `key` is a character or a name (Enter, F7, Escape ...); the call returns once both are handled."""
        m = sum(MODS[x] for x in mods)
        printable = len(key) == 1 and not (set(mods) & {"ctrl", "alt", "meta"})
        code = code or (f"Key{key.upper()}" if key.isalpha() and len(key) == 1 else f"Digit{key}" if key.isdigit() and len(key) == 1 else key)
        vk = {"Enter": 13, "Escape": 27, "Tab": 9, "Backspace": 8, "ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40, " ": 32}.get(key)
        if vk is None:
            vk = 111 + int(key[1:]) if key[0] == "F" and key[1:].isdigit() else ord(key.upper()) if len(key) == 1 and key.isalnum() else 0      # a sign has no such code: "." would be Delete
        base = {"key": key, "code": code, "modifiers": m, "windowsVirtualKeyCode": vk}
        down = self.send("Input.dispatchKeyEvent", type="keyDown", **base, **({"text": key} if printable else {}))
        up = self.send("Input.dispatchKeyEvent", type="keyUp", **base)
        if wait:
            self.result(down)
            self.result(up)
        return down, up

    def type(self, text):
        """Fast typing: every key is sent before the first answer is read."""
        ids = [i for ch in text for i in self.key("\r" if ch == "\n" else ch, wait=False)]
        for i in ids:
            self.result(i)


class Browser(cdp.Browser):
    page_class = Page

    def drop(self, page):
        self.pages.remove(page)
        page.ws.close()
        with contextlib.suppress(TimeoutError):                    # a tab that closed itself is gone already
            self._call("Target.closeTarget", targetId=page.target)
