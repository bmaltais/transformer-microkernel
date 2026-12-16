"""What is left of the F-key panels of the terminal cockpit as plain functions (data + width + ink -> Text): the help, the canvas and the apps list. The stats, the brains, the layers and the
brain trace are apps now (packs/apps, tests/test_panel_apps.py). No app, no engine."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from rich.cells import cell_len

from tmk import panels

THEMED = {"bg": "#101820", "surface": "#18222c", "raised": "#222e3a", "line": "#44505c", "fg": "#e0e0e0", "dim": "#98a4b0",
          "accent": "#ff8800", "on_accent": "#000000", "err": "#ff6666", "ok": "#66cc88", "warn": "#e0b04a",
          "series": ("#ff8800", "#4fd1c5", "#a99bff", "#e58cc0", "#e0b04a", "#7cc7ee", "#6fcf8c", "#a3acb6")}


def lines(t):
    return t.plain.split("\n")


@pytest.mark.parametrize("ink", [None, THEMED])
@pytest.mark.parametrize("width", [1, 20, 33, 48, 60, 90, 140])
def test_no_panel_line_is_wider_than_the_panel_and_none_raises(width, ink):
    text = panels.help_text(width, ink, ":pins   list\nCtrl+C   cancel\nprose " * 3)
    assert all(cell_len(ln) <= max(width, 1) for ln in lines(text)), (width, [ln for ln in lines(text) if cell_len(ln) > width])


def test_numbers_are_human_readable_and_odd_values_are_a_dash():
    assert [panels.short(v) for v in (0, 7, 12.5, 999, 1234, 48_200_000, 1_000_000, 999_999, 2.5e12, -1500)] == \
        ["0", "7", "12.5", "999", "1.2k", "48.2M", "1M", "1M", "2.5T", "-1.5k"]
    assert [panels.short(v) for v in (None, "x", True, float("nan"), float("inf"))] == ["-"] * 5


def test_text_from_outside_is_cleaned_in_the_help():
    bad = "x\x1b[31mred\x1b[0m\x00y"
    text = panels.help_text(80, None, f":pins   {bad}\n{bad}").plain
    assert "\x1b" not in text and "\x00" not in text and "xredy" in text


def test_help_lists_function_keys_and_re_columns_the_cockpits_own_text():
    typed = "Type a command (ls), or ! to force.\n:pins          list pinned UIs        :open NAME   open a pinned UI\nCtrl+C   cancel"
    text = panels.help_text(70, None, typed).plain
    for part in ("F1", "F10", "PgUp PgDn", "Ctrl+R", "@path", "Typed commands", "Type a command (ls), or ! to force.", ":open NAME",
                 "open a pinned UI", "Ctrl+C"):
        assert part in text, part


def test_fmt_and_clean():
    assert panels.fmt({"ok": True, "why": "", "seed": "a", "seconds": 0.44}) == "ok (0.4 s)"
    assert panels.fmt({"ok": True, "seconds": None}) == "ok"
    assert panels.fmt({"ok": False, "why": "tc: x\x1b[31m"}) == "FAILED: tc: x" and panels.fmt({"ok": 0}) == "FAILED"
    assert panels.fmt(["a", "b"]) == "a, b" and panels.fmt([]) == "none" and panels.fmt(1234) == "1,234" and panels.fmt(1.25) == "1.2"
    assert panels.clean("a\x1b]0;t\x07b\rc\t") == "ab\nc    "


def test_the_palette_has_the_same_names_themed_and_plain():
    assert panels.palette(None).keys() == panels.palette(THEMED).keys()
    assert panels.palette(THEMED)["tmk-bar-style"] == "none" and panels.palette(None)["tmk-bar-style"] == "reverse"


def test_dim_text_off_omarchy_is_the_dim_attribute_not_bright_black():
    """Bright black is the background's neighbour in some terminal palettes (Solarized)."""
    style = panels.Paint(None)("x", "dim").style
    assert style.dim and style.color is None
    assert panels.palette(None)["tmk-dim"] == "ansi_default" and panels.palette(None)["tmk-dim-style"] == "dim"


def test_the_f1_help_names_the_apps_that_the_keys_open_and_how_to_watch_a_brain():
    plain = panels.help_text(100, None, "").plain
    assert "telemetry app" in plain and "brains app" in plain and "layers app" in plain and ":app calls" in plain and "/etc/keys" in plain
    assert ":trace" not in plain
