"""style.tmk: how the cockpit looks. Themes, fonts, density and the tokens of a window. A TMK2 PACK layer in the root of the state dir, mode
0600, one canonical JSON document (tmk/livelayer.py holds what it shares with ui.tmk: the change, the rollback slot per change, undo, the
quarantine of a damaged file, poll). Every key is optional.

  {"subtype": "style", "version": 1, "theme": "auto"|"light"|"dark"|NAME, "themes": {NAME: {"dark": bool, "colors": {the keys of an Omarchy colors.toml}}},
   "font": {"mono": FAMILY, "sans": FAMILY}, "density": "compact"|"normal"|"roomy",
   "window": {"radius": 0..24, "title": 24..48, "gap": 0..32, "shadow": 0..3, "opacity": 0.6..1, "buttons": "right"|"left",
              "wallpaper": "plain"|"gradient"|"dots"}}

The look of the app faces is no part of this layer: it is in components.tmk (tmk/components.py), the named elements that every face uses. A style.tmk
written by the first form of faces, with a `components` CSS key, still loads: the key is ignored (never quarantined) and nothing reads it; a change that
names it is refused. The same holds for `font.size` (points; the old `:style font-size`): a file that holds one loads, nothing reads it, and no line sets it.

Only validated values reach CSS: `#rgb`/`#rrggbb` colours, a font family of tmk.theme.FAMILY, numbers in range (a bool is not a number, nor is
NaN) and fixed words; the document is checked when it is written and again when it is read, so a file edited by hand cannot put anything else
in a stylesheet. `auto` is the Omarchy theme when there is one, else today's look; the contrast correction of Theme.ink applies to every
palette. Look is what a frontend holds: it follows the Omarchy theme (tmk.theme.Watcher) and this layer, and gives the Theme (colours),
the stylesheet of the desk page (`desk_css()`), and the tokens (`tokens`, with defaults) of the window. With no style.tmk its stylesheet is
`theme.desk_css(...)` byte for byte. A few palettes ship in packs/themes/*.json (bundled_themes()); `:style theme NAME` copies one into the document, which stays complete in
itself. `light` and `dark` are two of them, so that "make it light" is a name and not a guess: `auto` follows the Omarchy theme (or the system), `light` and
`dark` are the plain palettes of the Glassy look (a name is read in lower case). The manifest offers one rule per thing that is set (theme, density, font, window) with the `:style ...` line that sets it."""

from __future__ import annotations

import dataclasses
import json
import os
import re
from functools import cache

from . import theme
from .livelayer import LiveError, LiveLayer, keys_in, merge, one_line, real, whole, word
from .manifest import Capability

NAME = "style.tmk"
THEME_NAME = re.compile(r"[a-z][a-z0-9_-]{0,23}")
MAX_THEMES = 16
DENSITY = ("compact", "normal", "roomy")      # (the desk has no counterpart: the TUI reads the word)
WINDOW = {"radius": (0, 24), "title": (24, 48), "gap": (0, 32), "shadow": (0, 3), "opacity": (0.6, 1)}   # numbers: whole, bar opacity
WORDS = {"buttons": ("right", "left"), "wallpaper": ("plain", "gradient", "dots")}
WINDOW_DEFAULTS = {"radius": 10, "title": 34, "gap": 8, "shadow": 2, "opacity": 1, "buttons": "right", "wallpaper": "gradient"}
SUMMARY = "How the cockpit looks: the theme, the fonts, the density and the window tokens. :style KEY VALUE changes one, :undo-ui goes back."
PACKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs", "themes")


class StyleError(LiveError):
    """A refused change, an unknown setting, or a file that could not be written: one plain sentence."""


def _palette(name, t):
    keys_in(f"theme {name}", t, ("dark", "colors"))
    if type(t.get("dark")) is not bool:
        raise ValueError(f"theme {name} needs dark (true or false)")
    colors = keys_in(f"the colours of {name}", t.get("colors"), theme.PALETTE_KEYS)
    bad = next((k for k, v in colors.items() if theme._norm(v) is None), None)
    if bad:
        raise ValueError(f"the colour {bad} of {name} must be #rgb or #rrggbb")
    if theme.from_palette(name, t["dark"], colors) is None:
        raise ValueError(f"theme {name} needs a background and a foreground")


def _family(what, v):
    if not isinstance(v, str) or not theme.FAMILY.fullmatch(v):
        raise ValueError(f"{what} must be a font name of letters, digits and . _ + - and spaces")


def _check(doc):
    keys_in("the document", doc, ("subtype", "version", "theme", "themes", "font", "density", "window", "components"))      # (components: the old key, ignored)
    themes = doc.get("themes", {})
    if not isinstance(themes, dict) or len(themes) > MAX_THEMES:
        raise ValueError(f"themes must be an object of at most {MAX_THEMES} themes")
    for n, t in themes.items():
        if not isinstance(n, str) or not THEME_NAME.fullmatch(n) or n == "auto":
            raise ValueError("a theme name is a lowercase letter and up to 23 letters, digits, _ or -, and not auto")
        _palette(n, t)
    if "theme" in doc and doc["theme"] != "auto" and doc["theme"] not in themes:
        raise ValueError(f"there is no theme called {doc['theme']}; there is auto" + "".join(f", {n}" for n in sorted({*themes, *_bundled()})))
    font = keys_in("font", doc.get("font", {}), ("mono", "sans", "size"))
    for k in ("mono", "sans"):
        if k in font:
            _family(f"font {k}", font[k])
    if "size" in font:      # the old key of `font-size`: nothing draws it any more (the terminal and /desk/ have their own), a file that holds one still loads
        real("font size", font["size"], 5.0, 40.0)
    if "density" in doc:
        word("density", doc["density"], DENSITY)
    win = keys_in("window", doc.get("window", {}), WINDOW_DEFAULTS)
    for k, v in win.items():
        if k in WORDS:
            word(f"window {k}", v, WORDS[k])
        elif k == "opacity":
            real("window opacity", v, *WINDOW[k])
        else:
            whole(f"window {k}", v, *WINDOW[k])


def _capabilities(doc):
    caps = []
    if "theme" in doc or "themes" in doc:
        caps.append(Capability("rule", "theme", f":style theme {doc.get('theme', 'auto')}", f"the colours: {doc.get('theme', 'auto')}"))
    if "density" in doc:
        caps.append(Capability("rule", "density", f":style density {doc['density']}", f"the spacing: {doc['density']}"))
    if font := doc.get("font"):
        k, v = next(iter(font.items()))
        shown = f'"{v}"' if isinstance(v, str) else f"{v:g}"
        caps.append(Capability("rule", "font", f":style font-{k} {shown}", one_line("the fonts: " + ", ".join(f"{k} {v}" for k, v in font.items()))))
    if win := doc.get("window"):
        k, v = next(iter(win.items()))
        caps.append(Capability("rule", "window", f":style {k} {v}", one_line("the windows: " + ", ".join(f"{k} {v}" for k, v in win.items()))))
    return tuple(caps)


class StyleLayer(LiveLayer):
    """The style.tmk of one state dir: `doc` is the document (a copy), `configure` changes it, the rest is in LiveLayer."""
    Error = StyleError

    def __init__(self, state, base_abi):
        super().__init__(state, base_abi, NAME, "style", {}, _check, SUMMARY, _capabilities)

    def configure(self, patch, by):
        """Lay a patch over the document: sections merge key by key, null removes a key (a setting goes back to its default). A theme that ships is
        copied in when it is named and the document has none of that name: for a typed line, a frontend's menu and a brain alike."""
        names = ", ".join(sorted(map(str, patch))) if isinstance(patch, dict) else ""
        if isinstance(patch, dict) and "components" in patch:
            raise self.Error("the CSS of the app faces is in components.tmk now: the component action changes an element, :component lists them")
        def edit(doc):
            merged = merge(doc, patch)   # subtype and version are in the patch's reach: the check refuses a document that lost them
            name, themes = merged.get("theme"), merged.get("themes", {})
            if isinstance(name, str) and isinstance(themes, dict) and name not in themes and name in _bundled():
                merged["themes"] = {**themes, name: bundled_themes()[name]}
            doc.clear()
            doc.update(merged)
        return self.change(edit, by, f"style: {names}" if names else "style")


# ---- the themes that ship ---------------------------------------------------------------------------------------------------------
@cache
def _bundled():
    out = {}
    try:
        files = sorted(f for f in os.listdir(PACKS) if f.endswith(".json"))
    except OSError:
        return out
    for f in files:
        try:
            with open(os.path.join(PACKS, f), encoding="utf-8") as fh:
                t = json.load(fh)
            n = f[:-5]
            if not THEME_NAME.fullmatch(n) or n == "auto":
                continue
            _palette(n, t)
            out[n] = t
        except (OSError, ValueError, AttributeError, TypeError):
            continue   # a bundled palette that is damaged is not offered
    return out


def bundled_themes():
    """name -> {"dark", "colors"} of the palettes in packs/themes/*.json that are valid (a fresh copy)."""
    return json.loads(json.dumps(_bundled()))


# ---- the typed line `:style KEY VALUE` -------------------------------------------------------------------------------------------
def _text(v):
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v


def _whole(key):
    def parse(v):
        try:
            return int(v)
        except ValueError:
            raise StyleError(f"{key} takes a whole number, not {one_line(v, 30)!r}") from None
    return parse


def _number(key):
    def parse(v):
        try:
            return float(v)
        except ValueError:
            raise StyleError(f"{key} takes a number, not {one_line(v, 30)!r}") from None
    return parse


# typed key -> (where in the document, how its text is read, what it takes)
SETTINGS = {"theme": (("theme",), lambda v: _text(v).lower(), "auto, light, dark, or the name of a theme"),
            "density": (("density",), _text, " | ".join(DENSITY)),
            "font-mono": (("font", "mono"), _text, "a font name"),
            "font-sans": (("font", "sans"), _text, "a font name"),
            **{k: (("window", k), _whole(k), f"{lo} to {hi}") for k, (lo, hi) in WINDOW.items() if k != "opacity"},
            "opacity": (("window", "opacity"), _number("opacity"), "0.6 to 1"),
            **{k: (("window", k), _text, " | ".join(w)) for k, w in WORDS.items()}}
DESK_USES = ("theme", "font-mono", "font-sans", "title")      # the settings that /desk/ has a counterpart for (tmk/theme.py `desk_css`); the others are the terminal's


def parse_setting(key, value):
    """The patch for `:style KEY VALUE`. StyleError names the known keys for an unknown one. A value of `default` takes the setting out.
    The range is checked when the patch is applied, in one place (the layer)."""
    key = str(key).strip().lower()
    if key not in SETTINGS:
        raise StyleError(f"there is no style setting {one_line(key, 30)!r}; the settings are {', '.join(SETTINGS)}")
    path, read, _ = SETTINGS[key]
    value = _text(str(value))
    if not value:
        raise StyleError(f"{key} needs a value: {SETTINGS[key][2]}")
    v = None if value.lower() == "default" else read(value)
    patch = v
    for part in reversed(path):
        patch = {part: patch}
    return patch


def describe(doc):
    """`:style` alone: what is set, what is not, and what a setting takes."""
    themes = doc.get("themes", {})
    lines = [f"theme    {doc.get('theme', 'auto')}" + (" (the Omarchy theme when there is one, else the built-in look)" if doc.get("theme", "auto") == "auto" else ""),
             f"density  {doc.get('density', 'normal')}"]
    font = doc.get("font", {})
    lines.append("font     " + (", ".join(f"{k} {v}" for k, v in font.items() if k != "size") or "the terminal's (Omarchy), else built in"))
    win = {**WINDOW_DEFAULTS, **doc.get("window", {})}
    lines.append("window   " + ", ".join(f"{k} {v}" for k, v in win.items()))
    lines += ["", "Set one with :style KEY VALUE (VALUE `default` takes it out):"]
    width = max(map(len, SETTINGS))
    lines += [f"  {k:<{width}}  {what}" for k, (_, _, what) in SETTINGS.items()]
    lines.append("The look of the app faces is in the elements (:component lists them); their accent colour is :component accent HUE (0 to 360).")
    names = sorted({*themes, *_bundled()})
    lines += ["", "Themes: auto" + "".join(f", {n}" for n in names)]
    return "\n".join(lines)


# ---- what a frontend holds ------------------------------------------------------------------------------------------------------
class Look:
    """The look of the cockpit: the Omarchy theme followed live (tmk.theme.Watcher) and, when there is one, style.tmk laid over it.
    poll() every couple of seconds is a few stat() calls; it says whether anything a frontend draws with changed."""

    def __init__(self, layer=None, fonts=False):
        self.layer, self._watch, self._seen = layer, theme.Watcher(fonts=fonts), None
        self.theme, self.tokens, self._desk = None, {}, ""
        self._build()

    def poll(self):
        """True when the theme, the tokens or the stylesheet changed since the last call."""
        moved = self._watch.poll()
        if self.layer is not None:
            moved = self.layer.poll() | moved | (self.layer.generation != self._seen)
        if not moved:
            return False
        before = (self.theme, self.tokens, self._desk)
        self._build()
        return (self.theme, self.tokens, self._desk) != before

    def desk_css(self):
        """The same look for the desk page (tmk/theme.py `desk_css`)."""
        return self._desk

    def _build(self):
        doc = self.layer.doc if self.layer is not None else {}
        self._seen = self.layer.generation if self.layer is not None else None
        font, found = doc.get("font", {}), self._watch.fonts_found
        palette = doc.get("themes", {}).get(doc.get("theme", "auto"))
        base = self._watch.theme
        if palette is not None and (named := theme.from_palette(doc["theme"], palette["dark"], palette["colors"])):
            base = dataclasses.replace(named, font=found)
        if base is not None and "mono" in font:
            base = dataclasses.replace(base, font=font["mono"])
        self.theme = base
        win = {**WINDOW_DEFAULTS, **doc.get("window", {})}
        self.tokens = {"density": doc.get("density", "normal"), **win}
        extra = {} if base is not None else theme.font_props(font.get("mono"))
        if "sans" in font:
            extra["sans"] = theme.font_props(sans=font["sans"])["sans"]
        if "title" in doc.get("window", {}):       # (the one window token that /desk/ has a counterpart for)
            extra["win-title"] = f"{doc['window']['title']:g}px"
        self._desk = theme.desk_css(base, extra)
