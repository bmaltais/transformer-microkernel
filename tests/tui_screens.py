"""The screen of the terminal front end as plain text, for the tests that read what a card draws (tests/test_tui_windows.py, tests/test_shelves.py)."""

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
