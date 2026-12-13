"""tmk.theme: the Omarchy theme as safe, readable colours and a stylesheet. A fake $HOME and fake `omarchy`/`fc-match`
binaries; nothing is read from the real home."""
import os
import re
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk import theme as T  # noqa: E402

RETRO = """mode = "dark"
accent = "#faa968"
muted = "#2a6b78"
background = "#05182e"
lighter_background = "#0a2540"
foreground = "#f6dcac"
dark_foreground = "#3f8f8a"
light_foreground = "#a7c9c6"
red = "#f85525"
yellow = "#e97b3c"
orange = "#faa968"
green = "#028391"
cyan = "#8cbfb8"
blue = "#3f8f8a"
magenta = "#3f8f8a"
bright_red = "#f85525"
bright_green = "#028391"
bright_blue = "#faa968"
bright_magenta = "#3f8f8a"
"""
LATTE = """mode = "light"
accent = "#8839ef"
muted = "#acb0be"
background = "#eff1f5"
lighter_background = "#dce0e8"
foreground = "#4c4f69"
dark_foreground = "#9ca0b0"
light_foreground = "#5c5f77"
red = "#d20f39"
yellow = "#df8e1d"
green = "#40a02b"
blue = "#1e66f5"
cyan = "#179299"
magenta = "#ea76cb"
orange = "#fe640b"
"""
TEXT = ("fg", "dim", "accent", "err", "ok", "warn")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (tmp_path / "bin").mkdir()
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))   # no real omarchy or fc-match
    return h


def put(home, colors, name="retro-82"):
    d = home / ".local" / "state" / "omarchy" / "current"
    (d / "theme").mkdir(parents=True, exist_ok=True)
    (d / "theme.name").write_text(name + "\n")
    (d / "theme" / "colors.toml").write_text(colors)


def tool(home, name, out, counter=None):
    p = home.parent / "bin" / name
    p.write_text(f"#!/bin/sh\n{f'echo x >> {counter}' if counter else ''}\nprintf '%s' '{out}'\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def readable(ink):
    return all(T.contrast(ink[r], ink[b]) >= 4.5 for r in TEXT for b in ("bg", "surface"))


def test_the_active_theme_becomes_readable_roles_and_eight_distinct_series_colours(home):
    put(home, RETRO)
    t = T.load()
    assert (t.name, t.dark, t.font, t.size) == ("retro-82", True, None, None) and t.colors["background"] == "#05182e"
    ink = t.ink
    assert readable(ink) and T.contrast(ink["on_accent"], ink["accent"]) >= 4.5 and T.contrast(ink["line"], ink["bg"]) >= 1.3
    assert ink["fg"] == "#f6dcac" and ink["dim"] != ink["fg"] and ink["surface"] == "#0a2540" and ink["line"] == "#2a6b78"
    s = ink["series"]   # retro-82 has magenta == blue == dark_foreground: duplicates must not reach the chart
    assert len(s) == len(set(s)) == 8 and all(T.contrast(c, ink["surface"]) >= 3 for c in s)
    assert all(T.distance(a, b) >= 5 for i, a in enumerate(s) for b in s[i + 1:])
    put(home, LATTE.replace('mode = "light"\n', "").replace("#eff1f5", "#EFF"), "latte")   # no mode: from the luminance; #rgb accepted
    light = T.load()
    assert not light.dark and light.colors["background"] == "#eeffff" and readable(light.ink) and len(set(light.ink["series"])) == 8
    put(home, LATTE.replace("#4c4f69", "#e8eaf0").replace("#eff1f5", "#e9ebf0"))   # a foreground that is not readable is moved, not trusted
    assert readable(T.load().ink)
    put(home, 'background = "#ffffff"\nforeground = "#000000"\nlighter_background = "#c0c0c0"\ndark_foreground = "#c0c0c0"\n'
              'muted = "#808080"\n')
    white = T.load().ink
    assert readable(white) and white["dim"] != white["fg"] and len(white["series"]) == 8   # the real `white` theme has almost no colours


def test_off_omarchy_or_a_damaged_file_gives_none_and_never_raises(home):
    assert T.load() is None
    for bad in ("", "not = [toml", 'foreground = "#fff"', 'background = "#000"', 'background = "red"\nforeground = "#fff"',
                'background = 5\nforeground = "#fff"', 'background = "#00000"\nforeground = "#ffffff"', "\x00\xff" * 50):
        put(home, bad)
        assert T.load() is None, bad
    (home / ".local/state/omarchy/current/theme/colors.toml").write_bytes(b"\xff\xfe\x00 = 1")
    assert T.load() is None and T.css(None) == ""


def test_nothing_from_a_user_file_can_reach_the_stylesheet(home, monkeypatch):
    evil = "#fff;} body{display:none} /*"
    bad = RETRO.replace("#faa968", evil, 1).replace('green = "#028391"', 'green = "url(http://x)"')
    put(home, bad + f'\nextra = "{evil}"\n[t]\nred = "{evil}"\n')
    tool(home, "omarchy", 'Evil"}; x{y:z')
    tool(home, "fc-match", "a;b")
    (home / ".config/ghostty").mkdir(parents=True)
    (home / ".config/ghostty/config").write_text("font-size = 9; x\n")
    t = T.load(fonts=True)
    assert (t.font, t.size) == (None, None) and evil not in str(t.colors.values()) and "extra" not in t.colors and "t" not in t.colors
    css = T.css(t)
    assert "url" not in css and "body" not in css and "Evil" not in css and "display" not in css
    t = T.Theme("x", True, {"background": "#000000", "foreground": "#ffffff"}, font='A"; } body {', size=9999.0)   # even a hand-made Theme
    assert "body" not in T.css(t) and "--size" not in T.css(t) and "--mono" not in T.css(t)
    values = re.findall(r"--[a-z0-9-]+: ([^;]*);", T.css(T.load()))
    assert all(re.fullmatch(r"#[0-9a-f]{6}|var\(--mono\)", v) for v in values)


def test_the_font_family_comes_from_omarchy_then_fontconfig(home, monkeypatch):
    put(home, RETRO)
    assert T.load(fonts=True).font is None                                  # neither binary
    tool(home, "fc-match", "DejaVu Sans Mono,DejaVu Sans Mono Book")
    assert T.load(fonts=True).font == "DejaVu Sans Mono"                    # first of a comma list
    tool(home, "omarchy", "JetBrainsMono Nerd Font")
    assert T.load(fonts=True).font == "JetBrainsMono Nerd Font" and T.load().font is None   # off by default
    tool(home, "omarchy", "")
    assert T.load(fonts=True).font == "DejaVu Sans Mono"                    # omarchy has nothing: fall back
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("omarchy", 2)))
    assert T.load(fonts=True).font is None


def test_the_font_size_comes_from_the_default_terminal_first(home):
    put(home, RETRO)
    cfg = home / ".config"
    files = {"ghostty/config": "# font-size = 30\nfont-size = 11\n", "alacritty/alacritty.toml": '[font]\n# size = 30\nsize = 12.5\n',
             "foot/foot.ini": "[main]\n# font=x:size=30\nfont=Mono:size=13\nfont-bold=Mono:size=30\n",
             "kitty/kitty.conf": "# font_size 30\nfont_size 14\n"}
    for name, text in files.items():
        (cfg / name).parent.mkdir(parents=True)
        (cfg / name).write_text(text)
    assert T.load(fonts=True).size == 11                                    # no default terminal: ghostty, alacritty, foot, kitty
    for term, want in (("kitty", 14), ("foot", 13), ("alacritty", 12.5), ("ghostty", 11)):
        (cfg / "xdg-terminals.list").write_text(f"# first valid wins\ncom.example.{term}.desktop\n")
        assert T.load(fonts=True).size == want, term
    (cfg / "xdg-terminals.list").write_text("kitty.desktop\n")
    (cfg / "kitty/kitty.conf").write_text("font_size 4\n")                  # out of 5..40: the next terminal answers
    assert T.load(fonts=True).size == 11
    (cfg / "kitty/kitty.conf").write_text("font_size 41\n")
    (cfg / "ghostty/config").write_text("font-size = 8 # small\nfont-size=nine\n")
    assert T.load(fonts=True).size == 8
    (cfg / "ghostty/config").write_text("# font-size = 9\n")
    (cfg / "alacritty/alacritty.toml").write_text("[font")                  # damaged
    (cfg / "foot/foot.ini").write_text("font=Mono:size=9:weight=bold\n")
    assert T.load(fonts=True).size == 9


def test_css_overrides_exactly_the_stylesheets_custom_properties(home):
    put(home, RETRO)
    tool(home, "omarchy", "JetBrainsMono Nerd Font")
    (home / ".config/ghostty").mkdir(parents=True)
    (home / ".config/ghostty/config").write_text("font-size = 9\n")
    css = T.css(T.load(fonts=True))
    props = set(re.findall(r"--([a-z0-9-]+):", css))
    sheet = open(os.path.join(os.path.dirname(__file__), "..", "tmk", "web", "style.css")).read()
    declared = set(re.findall(r"--([a-z0-9-]+):", sheet.split("* {")[0]))
    assert props == {d for d in declared if not d.startswith("fs-")}     # --fs-*: text sizes the sheet itself derives from --size
    assert css.startswith(":root { color-scheme: dark; --bg: #05182e;") and '--mono: "JetBrainsMono Nerd Font", ui-monospace' in css
    assert "--sans: var(--mono);" in css and "--size: 9pt;" in css and css.count("\n") == 1
    assert "color-scheme: light" in T.css(T.Theme("l", False, {"background": "#ffffff", "foreground": "#000000"}))
    assert "--mono" not in T.css(T.load())


def test_the_watcher_reports_a_change_once_and_survives_a_swap_in_progress(home):
    w = T.Watcher()
    assert w.theme is None and not w.poll()                                 # off Omarchy
    put(home, RETRO)
    assert w.poll() and w.theme.name == "retro-82" and not w.poll() and not w.poll()
    put(home, LATTE, "latte")
    colors = home / ".local/state/omarchy/current/theme/colors.toml"
    assert w.poll() and w.theme.name == "latte" and not w.theme.dark
    old = w.theme
    colors.unlink()                                                         # the swap: colors.toml is gone for a moment
    assert not w.poll() and w.theme is old
    colors.write_text("not = [toml")                                        # or half-written
    assert not w.poll() and w.theme is old
    put(home, RETRO)
    assert w.poll() and w.theme.name == "retro-82"                          # looked again, although the file's stamp is new anyway
    colors.write_text(RETRO)
    os.utime(colors, (time.time() + 5, time.time() + 5))                    # touched, same colours: not a change
    assert not w.poll()
    (home / ".local/state/omarchy/current/theme.name").unlink()             # Omarchy gone
    colors.unlink()
    assert w.poll() and w.theme is None


def test_the_watcher_runs_the_font_commands_only_when_a_font_file_changed(home):
    put(home, RETRO)
    counter = home.parent / "calls"
    tool(home, "omarchy", "Mono One", counter)
    w = T.Watcher(fonts=True)
    calls = lambda: len(counter.read_text().split()) if counter.exists() else 0  # noqa: E731
    assert w.theme.font == "Mono One" and calls() == 1
    assert not w.poll() and not w.poll() and calls() == 1
    tool(home, "omarchy", "Mono Two", counter)
    cfg = home / ".config/foot"
    cfg.mkdir(parents=True)
    (cfg / "foot.ini").write_text("font=Mono Two:size=10\n")                # a terminal config changes: font and size are read again
    assert w.poll() and (w.theme.font, w.theme.size) == ("Mono Two", 10) and calls() == 2
    put(home, LATTE, "latte")
    assert w.poll() and w.theme.name == "latte" and w.theme.font == "Mono Two" and calls() == 2   # a new theme keeps the font, no command
