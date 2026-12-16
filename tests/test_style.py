"""tmk.style (style.tmk): themes, fonts, density and window tokens as a checked layer, and Look, which replaces theme.Watcher in the frontends.
A fake $HOME (no real Omarchy, no real fc-match) and a state dir per test."""
import json
import os
import re
import shutil
import stat
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import layers as L
from tmk import manifest as M
from tmk import style as S
from tmk import theme as T
from tmk import userfs as UF

H = bytes(range(32))
OMARCHY = 'mode = "dark"\naccent = "#faa968"\nbackground = "#05182e"\nlighter_background = "#0a2540"\nforeground = "#f6dcac"\nred = "#f85525"\n'
OTHER = 'mode = "light"\naccent = "#8839ef"\nbackground = "#eff1f5"\nforeground = "#4c4f69"\n'


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (tmp_path / "bin").mkdir()
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    return h


def omarchy(home, colors=OMARCHY, name="retro"):
    d = home / ".local" / "state" / "omarchy" / "current"
    (d / "theme").mkdir(parents=True, exist_ok=True)
    (d / "theme.name").write_text(name + "\n")
    (d / "theme" / "colors.toml").write_text(colors)


def fc_match(home, family):
    p = home.parent / "bin" / "fc-match"
    p.write_text(f"#!/bin/sh\nprintf '%s' '{family}'\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def layer(tmp_path):
    return S.StyleLayer(UF.StateDir(str(tmp_path / "s")), H)


def setting(layer, key, value, by="user"):
    return layer.configure(S.parse_setting(key, value), by)


def props(css):
    return dict(re.findall(r"--([a-z0-9-]+): ([^;]*);", css))


# ---------------------------------------------------------------- no file: today's look
def test_with_no_file_the_look_is_todays_theme_and_css_byte_for_byte(home, tmp_path):
    layer = S.StyleLayer(UF.StateDir(str(tmp_path / "s")), H)
    assert not os.path.exists(os.path.join(layer._file.state.path, "style.tmk"))
    for fonts in (False, True):
        look, bare = S.Look(layer, fonts=fonts), S.Look(fonts=fonts)
        assert look.theme is None and look.desk_css() == "" == T.desk_css(None) and bare.desk_css() == ""
        omarchy(home)
        fc_match(home, "DejaVu Sans Mono")
        assert look.poll() and bare.poll()
        want = T.Watcher(fonts=fonts).theme
        assert look.theme == bare.theme == want and look.desk_css() == bare.desk_css() == T.desk_css(want) and want is not None
        assert ("--font-mono" in look.desk_css()) == fonts
        assert look.tokens == {"density": "normal", **S.WINDOW_DEFAULTS} == bare.tokens
        assert not look.poll() and not bare.poll()
        shutil.rmtree(home / ".local/state/omarchy")
        assert look.poll() and look.desk_css() == ""


def test_an_omarchy_theme_that_changes_is_followed(home, layer):
    omarchy(home)
    look = S.Look(layer)
    first = look.desk_css()
    omarchy(home, OTHER, "latte")
    assert look.poll() and look.desk_css() != first and look.theme.name == "latte" and not look.theme.dark and not look.poll()


# ---------------------------------------------------------------- themes
def test_a_named_theme_replaces_omarchys_and_auto_brings_it_back(home, layer):
    omarchy(home)
    look = S.Look(layer)
    omarchy_css = look.desk_css()
    setting(layer, "theme", "nord")
    assert look.poll() and look.theme.name == "nord" and look.theme.dark and look.theme.colors["background"] == "#2e3440"
    assert props(look.desk_css())["color-bg"] == "#2e3440" and "color-scheme: dark" in look.desk_css()
    assert layer.doc["themes"]["nord"]["colors"]["background"] == "#2e3440"            # the document is complete in itself
    setting(layer, "theme", "latte")
    assert look.poll() and not look.theme.dark and "color-scheme: light" in look.desk_css()
    setting(layer, "theme", "auto")
    assert look.poll() and look.desk_css() == omarchy_css and look.theme.name == "retro"
    setting(layer, "theme", "default")
    assert "theme" not in layer.doc and layer.doc["themes"].keys() == {"nord", "latte"}


def test_a_theme_without_omarchy_and_the_contrast_correction_for_every_palette(home, layer):
    look = S.Look(layer)
    assert look.theme is None
    layer.configure({"theme": "bad", "themes": {"bad": {"dark": False, "colors": {"background": "#ffffff", "foreground": "#eeeeee",
                                                                                    "accent": "#fefefe"}}}}, "user")
    assert look.poll()
    ink = look.theme.ink
    assert all(T.contrast(ink[r], ink[b]) >= 4.5 for r in ("fg", "dim", "accent", "err", "ok", "warn") for b in ("bg", "surface"))


def test_the_bundled_themes_are_valid_light_and_dark_and_readable():
    b = S.bundled_themes()
    assert len(b) >= 4 and {t["dark"] for t in b.values()} == {True, False} and {"nord", "latte"} <= set(b)
    for name, t in b.items():
        ink = T.from_palette(name, t["dark"], t["colors"]).ink
        assert all(T.contrast(ink[r], ink[g]) >= 4.5 for r in ("fg", "dim", "accent", "err", "ok", "warn") for g in ("bg", "surface")), name
        assert len(set(ink["series"])) == 8, name
    b["nord"]["colors"]["background"] = "#000"
    assert S.bundled_themes()["nord"]["colors"]["background"] == "#2e3440"            # a copy


def test_a_theme_of_the_document_that_is_not_valid_is_refused(layer):
    bad = [{"dark": True, "colors": {"foreground": "#fff"}}, {"dark": "yes", "colors": {"background": "#000", "foreground": "#fff"}},
           {"dark": True, "colors": {"background": "#000", "foreground": "#fff", "shadow": "#123"}},
           {"dark": True, "colors": {"background": "#000", "foreground": "#fff", "accent": "red"}},
           {"dark": True, "colors": {"background": "#000", "foreground": "#fff", "accent": "#fff;}"}}, {"colors": {"background": "#000"}}, "nord"]
    for t in bad:
        with pytest.raises(S.StyleError):
            layer.configure({"themes": {"x": t}}, "user")
    for name in ("Nord", "auto", "a b", "", "x" * 25):
        with pytest.raises(S.StyleError, match="theme name"):
            layer.configure({"themes": {name: {"dark": True, "colors": {"background": "#000", "foreground": "#fff"}}}}, "user")
    with pytest.raises(S.StyleError, match="no theme called ghost; there is auto"):
        layer.configure({"theme": "ghost"}, "user")
    with pytest.raises(S.StyleError, match="at most 16"):
        layer.configure({"themes": {f"t{i}": {"dark": True, "colors": {"background": "#000", "foreground": "#fff"}} for i in range(17)}}, "user")
    assert layer.doc == {"subtype": "style", "version": 1}


# ---------------------------------------------------------------- fonts, density, window
def test_the_fonts_the_window_tokens_the_density_and_the_accent_reach_the_desk_as_what_is_set(home, layer):
    look = S.Look(layer)
    setting(layer, "font-mono", '"JetBrains Mono"')
    assert look.poll() and look.theme is None                                           # no palette: only what is set
    p = props(look.desk_css())
    assert p["font-mono"].startswith('"JetBrains Mono", ui-monospace') and p["font-sans"] == "var(--font-mono)" and "color-bg" not in p
    assert "color-scheme" not in look.desk_css()
    setting(layer, "font-sans", "Inter")
    setting(layer, "density", "roomy")
    for k, v in (("radius", "12"), ("title", "40"), ("shadow", "3"), ("opacity", "0.9"), ("buttons", "left"), ("wallpaper", "dots")):
        setting(layer, k, v)
    assert look.poll()
    p = props(look.desk_css())
    assert p["font-sans"].startswith('"Inter", system-ui') and p["wm-title"] == "40px"
    assert look.tokens == {"density": "roomy", "radius": 12, "title": 40, "shadow": 3, "opacity": 0.9, "buttons": "left", "wallpaper": "dots"}
    assert {k: p[k] for k in p if k.startswith("tmk-") or k in ("pad", "row")} == {"tmk-radius": "12", "tmk-shadow": "3", "tmk-opacity": "0.9", "tmk-buttons": "-1", "tmk-wall": "2", "pad": "12px", "row": "1.65"}
    assert set(p) == {"font-mono", "font-sans", "wm-title", "tmk-radius", "tmk-shadow", "tmk-opacity", "tmk-buttons", "tmk-wall", "pad", "row"}   # only what is set
    setting(layer, "title", "default")
    setting(layer, "radius", "default")
    assert look.poll() and "wm-title" not in props(look.desk_css()) and "tmk-radius" not in props(look.desk_css()) and look.tokens["radius"] == 18 and look.tokens["title"] == 34
    hue = [None]
    assert S.Look(layer, hue=lambda: hue[0]).desk_css() == look.desk_css()      # (no accent set: the sheet is what it was)
    mine = S.Look(layer, hue=lambda: hue[0])
    hue[0] = 20
    assert mine.poll() and props(mine.desk_css())["color-accent"] == "light-dark(oklch(.55 .2 20), oklch(.72 .16 20))"


def test_the_settings_that_reach_a_face_are_its_last_style_and_only_what_is_set():
    assert S.face_css({}) == "" and S.face_css({"theme": "dark", "window": {"title": 40, "buttons": "left"}}) == ""
    assert S.face_css({"window": {"radius": 4}, "density": "compact", "font": {"mono": "Hack", "sans": "Inter"}}) == (
        ':root{--r:4px;--mono:"Hack", ui-monospace, "SF Mono", "DejaVu Sans Mono", Menlo, Consolas, monospace;--sans:"Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;--gap:8px}')


def test_a_gap_of_the_first_desktop_loads_but_no_line_sets_it(layer):
    layer.configure({"window": {"gap": 4}}, "user")      # (a style.tmk written before: it still loads)
    assert layer.doc["window"] == {"gap": 4} and S.desk_props(layer.doc) == {} and "gap" not in S.SETTINGS
    with pytest.raises(S.StyleError, match="no style setting 'gap' .the desktop draws no gap between windows.; the settings are theme"):
        S.parse_setting("gap", "4")
    assert [c.name for c in S._capabilities(layer.doc)] == []


def test_the_users_font_wins_over_the_detected_one(home, layer):
    omarchy(home)
    fc_match(home, "DejaVu Sans Mono")
    look = S.Look(layer, fonts=True)
    assert props(look.desk_css())["font-mono"].startswith('"DejaVu Sans Mono"') and look.theme.font == "DejaVu Sans Mono"
    setting(layer, "font-mono", "Fira Code")
    assert look.poll() and look.theme.font == "Fira Code" and props(look.desk_css())["font-mono"].startswith('"Fira Code"')
    setting(layer, "theme", "nord")                                                     # a named theme keeps the detected font where the user set none
    setting(layer, "font-mono", "default")
    assert look.poll() and look.theme.name == "nord" and look.theme.font == "DejaVu Sans Mono"


def test_look_polls_the_layer_it_was_given_even_when_another_process_changed_it(home, tmp_path):
    st = UF.StateDir(str(tmp_path / "s"))
    mine, theirs = S.StyleLayer(st, H), S.StyleLayer(st, H)
    look = S.Look(mine)
    assert not look.poll()
    setting(theirs, "density", "compact")
    assert look.poll() and look.tokens["density"] == "compact" and not look.poll()
    setting(mine, "density", "roomy")                                                   # a change in this process too
    assert look.poll() and look.tokens["density"] == "roomy" and not look.poll()


# ---------------------------------------------------------------- hostile values
HOSTILE = [
    {"theme": "red;}body{"}, {"theme": "url(http://x)"}, {"density": "roomy;}"}, {"density": "url(x)"}, {"density": None, "window": {"buttons": "left;}"}},
    {"window": {"wallpaper": "url(http://x/a.png)"}}, {"window": {"radius": "9px;}body{"}}, {"window": {"radius": 9.5}}, {"window": {"radius": True}},
    {"window": {"radius": 25}}, {"window": {"radius": -1}}, {"window": {"radius": 10 ** 30}}, {"window": {"radius": float("nan")}},
    {"window": {"radius": float("inf")}}, {"window": {"title": 23}}, {"window": {"title": 49}}, {"window": {"gap": 33}}, {"window": {"shadow": 4}},
    {"window": {"shadow": False}}, {"window": {"opacity": 0.59}}, {"window": {"opacity": 1.01}}, {"window": {"opacity": float("nan")}},
    {"window": {"opacity": True}}, {"window": {"opacity": "0.9"}}, {"window": {"opacity": 10 ** 400}}, {"window": {"colour": 1}}, {"window": []},
    {"font": {"mono": 'A"; } body {'}}, {"font": {"mono": "url(x)"}}, {"font": {"mono": "a;b"}}, {"font": {"sans": "x\ny"}}, {"font": {"mono": 5}},
    {"font": {"mono": "x" * 65}}, {"font": {"size": float("nan")}}, {"font": {"size": 4.9}}, {"font": {"size": 40.1}}, {"font": {"size": True}},
    {"font": {"size": "16"}}, {"font": {"size": 1e308 * 10}}, {"font": {"family": "x"}}, {"font": "mono"}, {"subtype": "ui"},
    {"version": 2}, {"subtype": None}, {"themes": {"x": {"dark": True, "colors": {"background": "#000", "foreground": "#fff;} body{"}}}},
    {"themes": {"x": {"dark": True, "colors": {"background": "url(a)", "foreground": "#fff"}}}}]


@pytest.mark.parametrize("patch", HOSTILE, ids=lambda p: json.dumps(p, default=str)[:60])
def test_a_hostile_value_is_refused_and_never_reaches_css(home, layer, patch):
    setting(layer, "title", "40")      # (a setting that the desk has a counterpart for: its sheet is not empty)
    before = layer.doc
    look = S.Look(layer)
    with pytest.raises(S.StyleError):
        layer.configure(patch, "user")
    assert layer.doc == before and not look.poll()
    css = look.desk_css()
    assert "body" not in css and "url" not in css and css.count("{") == 1 and css.count("}") == 1 and all(
        re.fullmatch(r'[#\w .,"()-]*', v) for v in props(css).values())


def test_a_hand_edited_file_with_a_hostile_value_is_damaged_and_never_reaches_css(home, tmp_path):
    st = UF.StateDir(str(tmp_path / "s"))
    for doc in ({"window": {"radius": "9px;}body{"}}, {"font": {"mono": 'A"; }'}}, {"window": {"opacity": 1e999}}, {"density": "roomy;"}):
        with open(os.path.join(st.path, "style.tmk"), "wb") as f:
            f.write(L.encode_layer(L.LayerType.PACK, json.dumps({"subtype": "style", "version": 1, **doc}).encode(), H))
        look = S.Look(S.StyleLayer(st, H))
        assert look.desk_css() == "" and "rejected" in look.layer.note
        assert look.tokens == {"density": "normal", **S.WINDOW_DEFAULTS}


def test_a_value_that_is_not_json_never_gets_as_far_as_the_file(layer):
    with pytest.raises(S.StyleError):
        layer.configure({"window": {"radius": {1, 2}}}, "user")
    with pytest.raises(S.StyleError):
        layer.configure({"font": {"mono": b"x"}}, "user")
    with pytest.raises(S.StyleError, match="object of settings"):
        layer.configure(["x"], "user")
    assert layer.doc == {"subtype": "style", "version": 1} and not os.path.exists(os.path.join(layer._file.state.path, "style.tmk"))


# ---------------------------------------------------------------- the typed line
@pytest.mark.parametrize("key, value, patch", [
    ("density", "roomy", {"density": "roomy"}),
    ("font-mono", '"JetBrains Mono"', {"font": {"mono": "JetBrains Mono"}}), ("font-mono", "Fira Code", {"font": {"mono": "Fira Code"}}),
    ("font-sans", "'Inter'", {"font": {"sans": "Inter"}}), ("radius", "12", {"window": {"radius": 12}}), ("TITLE", " 40 ", {"window": {"title": 40}}),
    ("shadow", "1", {"window": {"shadow": 1}}), ("opacity", "0.9", {"window": {"opacity": 0.9}}),
    ("buttons", "left", {"window": {"buttons": "left"}}), ("wallpaper", "dots", {"window": {"wallpaper": "dots"}}),
    ("radius", "default", {"window": {"radius": None}}), ("theme", "default", {"theme": None}), ("theme", "mine", {"theme": "mine"})])
def test_parse_setting(key, value, patch):
    assert S.parse_setting(key, value) == patch


def test_naming_a_bundled_theme_is_enough_whoever_asks_and_a_theme_of_the_users_own_stays(layer):
    layer.configure({"theme": "nord", "window": {"radius": 12}}, "brain:x")            # what a brain sends: it has no palette to give
    assert layer.doc["theme"] == "nord" and layer.doc["themes"] == {"nord": S.bundled_themes()["nord"]}
    own = {"dark": True, "colors": {"background": "#101010", "foreground": "#fafafa"}}
    layer.configure({"themes": {"latte": own}}, "user")
    layer.configure({"theme": "latte"}, "user")
    assert layer.doc["themes"]["latte"] == own
    with pytest.raises(S.StyleError, match="there is auto.*mocha.*nord"):
        layer.configure({"theme": "nosuch"}, "brain:x")


def test_parse_setting_names_the_known_keys_for_an_unknown_one():
    assert S.parse_setting("theme", "nord") == {"theme": "nord"}
    with pytest.raises(S.StyleError) as e:
        S.parse_setting("colour", "red")
    for k in S.SETTINGS:
        assert k in str(e.value)
    for key, value in (("radius", "big"), ("radius", "1.5"), ("opacity", "x")):
        with pytest.raises(S.StyleError):
            S.parse_setting(key, value)


def test_value_is_the_text_of_a_file_and_patch_of_turns_the_writes_of_a_line_into_one_patch(layer):
    assert {k: S.value(layer.doc, k) for k in ("theme", "density", "font-mono", "radius", "opacity", "buttons")} == {
        "theme": "auto", "density": "normal", "font-mono": "default", "radius": "18", "opacity": "1", "buttons": "right"}
    layer.configure(S.patch_of({"theme": "nord", "font-mono": "Fira Code", "wallpaper": "plain", "opacity": "0.8", "radius": "3"}), "user")
    assert [S.value(layer.doc, k) for k in S.SETTINGS if k in ("theme", "font-mono", "wallpaper", "opacity", "radius")] == ["nord", "Fira Code", "3", "0.8", "plain"]
    assert layer.doc["window"] == {"radius": 3, "opacity": 0.8, "wallpaper": "plain"}      # one change: the sections are merged, not replaced
    layer.configure(S.patch_of({"radius": None, "theme": "\n  dark \n"}), "user")       # a removed file is the default; a value is read like a typed one
    assert layer.doc["theme"] == "dark" and "radius" not in layer.doc["window"] and S.value(layer.doc, "radius") == "18"
    with pytest.raises(S.StyleError, match="no style setting 'accent'"):
        S.patch_of({"accent": "150"})      # (the accent is components.tmk's: osfiles.py takes it out first)
    for k in S.SETTINGS:      # every setting the files list has a value to show
        assert S.value(layer.doc, k)


# ---------------------------------------------------------------- the file
def test_the_manifest_offers_exactly_the_things_that_are_set(layer):
    def caps():
        return sorted(c.name for c in M.Manifest.decode(L.read_layer(os.path.join(layer._file.state.path, "style.tmk")).manifest).capabilities)
    setting(layer, "theme", "nord")
    assert caps() == ["theme"]
    setting(layer, "density", "compact")
    setting(layer, "font-mono", "Fira Code")
    setting(layer, "radius", "3")
    setting(layer, "shadow", "0")
    assert caps() == ["density", "font", "theme", "window"]
    m = M.Manifest.decode(L.read_layer(os.path.join(layer._file.state.path, "style.tmk")).manifest)
    assert {c.name: c.example for c in m.capabilities}["font"] == 'echo "Fira Code" > /etc/style/font-mono'
    assert m.changelog[0].reason == "style: window" and m.changelog[0].proposed_by == "user"
    layer.configure({"window": None, "font": None, "density": None}, "user")
    assert caps() == ["theme"]
    layer.undo("user")
    assert caps() == ["density", "font", "theme", "window"]
    layer.configure({"theme": None, "themes": None, "density": None, "font": None, "window": None}, "user")
    assert caps() == [] and layer.doc == {"subtype": "style", "version": 1}
    p = os.path.join(layer._file.state.path, "style.tmk")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600 and not L.read_layer(p).private


def test_undo_goes_back_through_the_settings_and_the_look_follows(home, layer):
    look = S.Look(layer)
    setting(layer, "density", "roomy")
    setting(layer, "density", "compact")
    setting(layer, "radius", "20")
    assert look.poll()
    layer.undo("user")
    layer.undo("user")
    assert look.poll() and look.tokens["density"] == "roomy" and look.tokens["radius"] == 18 and "tmk-radius" not in look.desk_css()


def test_two_threads_that_change_the_style_at_once_lose_nothing(layer):
    keys = [("radius", "5"), ("title", "30"), ("shadow", "1"), ("buttons", "left"), ("wallpaper", "dots"), ("density", "roomy"),
            ("font-mono", "Fira")]
    errors = []

    def work(chunk):
        try:
            for k, v in chunk:
                setting(layer, k, v)
        except Exception as e:   # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=work, args=(keys[i::2],)) for i in (0, 1)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert not errors
    assert layer.doc["window"] == {"radius": 5, "title": 30, "shadow": 1, "buttons": "left", "wallpaper": "dots"}
    assert layer.doc["density"] == "roomy" and layer.doc["font"] == {"mono": "Fira"}


def test_nan_and_huge_numbers_cannot_be_typed_into_the_line(layer):
    for v in ("nan", "inf", "-inf", "1e999", "1e308"):
        with pytest.raises(S.StyleError):
            setting(layer, "opacity", v)
    assert layer.doc == {"subtype": "style", "version": 1}


def test_font_size_is_no_setting_any_more_but_a_file_that_holds_one_still_loads(layer):
    assert "font-size" not in S.SETTINGS
    with pytest.raises(S.StyleError, match="no style setting"):
        S.parse_setting("font-size", "14")
    layer.configure({"font": {"size": 14.0, "mono": "Fira Code"}}, "user")      # the old key: valid, kept, read by nothing
    assert S.Look(layer).theme.font == "Fira Code" and S.value(layer.doc, "font-mono") == "Fira Code"
