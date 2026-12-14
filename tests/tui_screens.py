"""The screens of the terminal front end as plain text, for the test that holds the no-layer screen to main's (tests/test_tui_windows.py).

It imports nothing of the desktop, so it also runs against main's tmk (`git archive origin/main tmk | tar -x -C TREE; TMK_TREE=TREE .venv/bin/python tests/tui_screens.py
tests/fixtures/tui_main_screens.txt` writes the screens as main shows them). `screens(make_tui)` opens the app `make_tui()` makes at a few sizes and
returns {name: text}."""
import asyncio
import os
import sys

BLOCKS = [{"type": "text", "text": "plain text, then a table"},
          {"type": "table", "columns": ["name", "n"], "rows": [["alpha", 1], ["beta", 22]], "on_row": {"run": "ls"}},
          {"type": "form", "fields": [{"name": "who", "type": "text", "value": "me", "label": "Who"}, {"name": "ok", "type": "checkbox", "value": True}],
           "submit_label": "Send", "on_submit": {"run": "ls"}},
          {"type": "button", "label": "Reset", "on_click": {"ask": "reset it"}},
          {"type": "image", "alt": "a cat", "src": "data:image/png;base64,AA=="}, {"type": "html", "html": "<b>x</b>"}]
CHARTS = [{"type": "chart", "kind": "line", "labels": ["mon", "tue", "wed"], "series": [{"name": "cpu", "values": [1, 3, 2]}]},
          {"type": "chart", "kind": "bar", "labels": ["a", "bb"], "series": [{"name": "s", "values": [3, 10]}]}]


def text_of(app) -> str:
    """The screen as lines of text, trailing blanks off."""
    return "\n".join(s.text.rstrip() for s in app.screen._compositor.render_strips()).rstrip("\n")


async def settle(pilot, app, cards=0):
    """Wait for what the screen shows to be there: the key bar, the telemetry, what the open panel reads, the cards of the transcript. Then until the screen is at rest."""
    from tmk import tui
    for _ in range(300):
        if app.tele and all(app.data.get(k) for k in tui.WANT.get(app.panel, ())) and len(app.query(".ui")) >= cards:
            break
        await pilot.pause(0.02)
    seen = ""
    for _ in range(60):      # at rest: the key bar is there (it is drawn anew when its keys or its width change) and two looks in a row are the same
        await pilot.pause(0.1)
        if (now := text_of(app)) == seen and "F10" in now:
            break
        seen = now


async def screens(make_tui) -> dict:
    out = {}
    app = make_tui()
    async with app.run_test(size=(100, 50)) as pilot:
        await settle(pilot, app)
        out["bindings"] = " ".join(sorted(app._bindings.key_to_bindings))
        out["idle 100x50"] = text_of(app)
        app.cockpit.emit("input", text="hello", attachments=[])
        app.cockpit.emit("output", text="ran hello\n", cmd="hello", tokens=1, seconds=0.1)
        app.cockpit.emit("say", brain="claude", text="hi there")
        app.cockpit.emit("error", text="it failed")
        app.cockpit.emit("ui", ui="u1", pinned="demo", payload={"title": "Every old block", "blocks": BLOCKS})
        await settle(pilot, app, 1)
        app.turn = None      # main's screen had no `done` for that input (it would add a turn to the stats): it is idle there
        app.refresh_status()
        await settle(pilot, app)
        out["a card of the transcript 100x50"] = text_of(app)
        for key, name in (("f2", "stats"), ("f3", "canvas"), ("f4", "brains"), ("f5", "layers")):
            await pilot.press(key)
            await settle(pilot, app)
            out[f"{name} panel 100x50"] = text_of(app)
            await pilot.press("escape")
            while app.panel:
                await pilot.pause(0.02)
        app.cockpit.emit("ui", ui="u2", pinned=None, payload={"title": "Charts", "blocks": CHARTS})
        await settle(pilot, app, 2)
        out["a card of charts 100x50"] = text_of(app)
    app = make_tui()
    async with app.run_test(size=(80, 24)) as pilot:
        await settle(pilot, app)
        out["idle 80x24"] = text_of(app)
        await pilot.press("f5")
        await settle(pilot, app)
        out["layers panel 80x24"] = text_of(app)
    return out


def dump(texts: dict) -> str:
    return "".join(f"=== {name}\n{text}\n" for name, text in texts.items())


def load(text: str) -> dict:
    parts = text.split("=== ")[1:]
    return {p.split("\n", 1)[0]: p.split("\n", 1)[1].rstrip("\n") for p in parts}


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_tui import FakeCockpit
    if os.environ.get("TMK_TREE"):      # the package of another tree: test_tui has imported this one's, and so has the editable install
        sys.meta_path[:] = [f for f in sys.meta_path if "editable" not in getattr(f, "__module__", "")]
        sys.path[:] = [os.environ["TMK_TREE"], *(p for p in sys.path if p != os.path.dirname(os.path.dirname(os.path.abspath(__file__))))]
        for name in [n for n in sys.modules if n == "tmk" or n.startswith("tmk.")]:
            del sys.modules[name]
    from tmk import tui
    os.environ["HOME"] = "/nonexistent-home-for-the-recorder"
    print("recording", tui.__file__)
    texts = asyncio.run(screens(lambda: tui.Tui(FakeCockpit())))
    with open(sys.argv[1], "w") as f:
        f.write(dump(texts))
