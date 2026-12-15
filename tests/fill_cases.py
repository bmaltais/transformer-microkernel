"""The apps of `"height": "fill"` (tests/test_tui_fill.py, tests/test_desk_fill.py): one set, drawn in both frontends at three sizes, and what each drawing must hold."""
GO = {"on": "go"}
SIZES = {"large": (680, 440), "default": (460, 340), "small": (320, 300)}      # the window in pixels (a character is 8x17 in the terminal)
LISTS = {"alone": 1, "below": 1, "few": 1, "wide": 1, "two": 2, "panes": 2, "beside": 1, "chart": 1, "tall": 1, "show": 1}      # the lists that fill in each case
TABLE = {"type": "table", "columns": ["n", "v"], "rows": "=rows", "height": "fill"}
BUTTONS = {"type": "buttons", "columns": 2, "items": [{"label": "Add", "on_click": GO}, {"label": "Drop", "on_click": GO}]}
TREE = {"type": "tree", "items": {"each": "=rows", "item": {"id": "=i", "label": "=it[0]"}}, "height": "fill"}
CASES = {
    "alone": [TABLE],
    "below": [TABLE, BUTTONS],
    "few": [{**TABLE, "rows": "=few"}, BUTTONS],
    "wide": [{**TABLE, "rows": "=wide"}, BUTTONS],      # wider than the window: a scrollbar along the bottom of the list, inside its height
    "two": [TABLE, TABLE, BUTTONS],
    "panes": [{"type": "pane", "span": 6}, TABLE, BUTTONS, {"type": "pane", "span": 6}, TREE],
    "beside": [{**TABLE, "span": 6}, {"type": "text", "text": "\n".join("abcde"), "span": 6}, BUTTONS],      # a block beside it that is taller than its least height
    "chart": [{"type": "chart", "kind": "bar", "labels": ["a", "b"], "series": [{"name": "s", "values": [1, 2]}], "height": "s"}, TABLE],      # (the page draws a chart after the rest)
    "tall": [{"type": "pane", "span": 6}, TABLE, BUTTONS, {"type": "pane", "span": 6}, {"type": "text", "text": "\n".join(["long"] * 60)}],      # a column beside it that is taller than the window
    "show": [TABLE, {**BUTTONS, "show": "=more"}],
}


def app(case, size="default"):
    rows = [[f"row {i}", "x" * 8] for i in range(300)]
    return {"title": "Fill", "window": dict(zip("wh", SIZES[size])), "state": {"rows": rows, "few": rows[:3], "wide": [[r[0], "x" * 150] for r in rows], "more": True}, "on": {"go": {"do": []}, "grow": {"do": [{"set": {"rows": "=push(rows, ['new', 'x'], 400)"}}]}, "flip": {"do": [{"set": {"more": "=not more"}}]}}, "keys": {"f": ["flip"], "n": ["grow"]},
            "view": CASES[case]}


def holds(report, lists, case=""):
    """What a drawing of any of the cases is: the lists have the height that is left (what is below them ends at the window's end), none is out of sight, and each has its header and two rows."""
    blocks = report["blocks"]
    if case == "tall":      # (the window scrolls for the long text: the column of the list is judged alone)
        *blocks, text = blocks
        if text["y"]:      # (a narrow page stacks the columns: nothing is left for the list)
            return blocks[:1]
        report = {**report, "need": max(b["y"] + b["h"] for b in blocks)}
    assert not any(b["out"] for b in blocks) and report["need"] <= report["rows"], report
    assert -1 <= report["rows"] - max(b["y"] + b["h"] for b in blocks) <= 1 + 1, report      # (the last block ends at the window's end, or a row of margin before it in a roomy one; a pixel more or less in the page)
    mine = [b for b in blocks if b["type"] in ("table", "tree")]
    assert len(mine) == lists and all(3 <= b["h"] < 300 for b in mine), mine
    return mine


def checks(mine, case):
    """What else a case says of its lists."""
    if case == "few":
        assert mine[0]["h"] > 4      # (three rows of it: it has still the height that is left)
    if case == "two":
        assert abs(mine[0]["h"] - mine[1]["h"]) <= 1
