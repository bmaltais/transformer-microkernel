"""style.tmk: how the cockpit looks. Themes, fonts, density and the tokens of a window. A TMK2 PACK layer in the root of the state dir, mode
0600, one canonical JSON document (tmk/livelayer.py holds what it shares with ui.tmk: the change, the rollback slot per change, undo, the
quarantine of a damaged file, poll). Every key is optional.

  {"subtype": "style", "version": 1, "theme": "auto"|"light"|"dark"|NAME, "themes": {NAME: {"dark": bool, "colors": {the keys of an Omarchy colors.toml}}},
   "font": {"mono": FAMILY, "sans": FAMILY}, "density": "compact"|"normal"|"roomy",
   "window": {"radius": 0..24, "title": 24..48, "shadow": 0..3, "opacity": 0.6..1, "buttons": "right"|"left",
              "wallpaper": "plain"|"gradient"|"dots"}}

Where each key shows (tests/test_desk_style.py draws them in the real page; the same table for a brain is gui-app/ref/components.md): the page gets what is SET as custom properties in
its stylesheet (`desk_props`: `--tmk-*`, `--wm-title`, `--pad`, `--row`, `--color-accent` from components.tmk's hue; desktop/overlay/glass.css holds the default of each and the CSS that reads it), every face gets
`face_css` as the last style of its frame (radius `--r`, the fonts, the density's `--gap`; a face's own `:root{--r:..}` is after it and wins), the TUI reads theme, density and buttons. A `window.gap` of the first
desktop (the gap of tiled windows) still loads and nothing reads it: it is no setting.

The look of the app faces is no part of this layer: it is in components.tmk (tmk/components.py), the named elements that every face uses. A style.tmk
written by the first form of faces, with a `components` CSS key, still loads: the key is ignored (never quarantined) and nothing reads it. The same holds for `font.size` (points; the old font-size setting): a file that holds one loads, nothing reads it, and no line sets it.

Only validated values reach CSS: `#rgb`/`#rrggbb` colours, a font family of tmk.theme.FAMILY, numbers in range (a bool is not a number, nor is
NaN) and fixed words; the document is checked when it is written and again when it is read, so a file edited by hand cannot put anything else
in a stylesheet. `auto` is the Omarchy theme when there is one, else today's look; the contrast correction of Theme.ink applies to every
palette. Look is what a frontend holds: it follows the Omarchy theme (tmk.theme.Watcher) and this layer, and gives the Theme (colours),
the stylesheet of the desk page (`desk_css()`), and the tokens (`tokens`, with defaults) of the window. With no style.tmk its stylesheet is
`theme.desk_css(...)` byte for byte. A few palettes ship in packs/themes/*.json (bundled_themes()); `echo NAME > /etc/style/theme` copies one into the document, which stays complete in
itself. `light` and `dark` are two of them, so that "make it light" is a name and not a guess: `auto` follows the Omarchy theme (or the system), `light` and
`dark` are the plain palettes of the Glassy look (a name is read in lower case). The manifest offers one rule per thing that is set (theme, density, font, window) with the line that sets it.
The files are /etc/style/KEY, one for each of SETTINGS, and /etc/style/accent (components.tmk): a line writes them, the cockpit applies them (tmk/osfiles.py)."""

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
DENSITY = ("compact", "normal", "roomy")      # (the TUI reads the word; the desk takes padding, line height and the faces' gap from DESK_DENSITY)
WINDOW = {"radius": (0, 24), "title": (24, 48), "shadow": (0, 3), "opacity": (0.6, 1)}   # numbers: whole, the glass's opacity
WORDS = {"buttons": ("right", "left"), "wallpaper": ("plain", "gradient", "dots")}
WINDOW_DEFAULTS = {"radius": 18, "title": 34, "shadow": 2, "opacity": 1, "buttons": "right", "wallpaper": "gradient"}      # (what the desk draws with nothing set)
UNUSED = {"gap": (0, 32)}      # the gap of tiled windows of the first desktop: a file that holds one loads, nothing reads it and no line sets it
DESK_DENSITY = {"compact": ("4px", "1.3", "8px"), "normal": ("8px", "1.45", "12px"), "roomy": ("12px", "1.65", "16px")}      # (padding and line height of the blocks, the gap of a face)
SUMMARY = "How the cockpit looks: the theme, the fonts, the density and the window tokens. A line writes /etc/style/KEY (echo dark > /etc/style/theme), :undo goes back."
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
    win = keys_in("window", doc.get("window", {}), (*WINDOW_DEFAULTS, *UNUSED))
    for k, v in win.items():
        if k in WORDS:
            word(f"window {k}", v, WORDS[k])
        elif k == "opacity":
            real("window opacity", v, *WINDOW[k])
        else:
            whole(f"window {k}", v, *(WINDOW | UNUSED)[k])


def _capabilities(doc):
    caps = []
    if "theme" in doc or "themes" in doc:
        caps.append(Capability("rule", "theme", f"echo {doc.get('theme', 'auto')} > /etc/style/theme", f"the colours: {doc.get('theme', 'auto')}"))
    if "density" in doc:
        caps.append(Capability("rule", "density", f"echo {doc['density']} > /etc/style/density", f"the spacing: {doc['density']}"))
    if font := doc.get("font"):
        k, v = next(iter(font.items()))
        shown = f'"{v}"' if isinstance(v, str) else f"{v:g}"
        caps.append(Capability("rule", "font", f"echo {shown} > /etc/style/font-{k}", one_line("the fonts: " + ", ".join(f"{k} {v}" for k, v in font.items()))))
    if win := {k: v for k, v in doc.get("window", {}).items() if k not in UNUSED}:
        k, v = next(iter(win.items()))
        caps.append(Capability("rule", "window", f"echo {v} > /etc/style/{k}", one_line("the windows: " + ", ".join(f"{k} {v}" for k, v in win.items()))))
    return tuple(caps)


class StyleLayer(LiveLayer):
    """The style.tmk of one state dir: `doc` is the document (a copy), `configure` changes it, the rest is in LiveLayer."""
    Error = StyleError

    def __init__(self, state, base_abi):
        super().__init__(state, base_abi, NAME, "style", {}, _check, SUMMARY, _capabilities)

    def configure(self, patch, by, dry=False):
        """Lay a patch over the document: sections merge key by key, null removes a key (a setting goes back to its default). A theme that ships is
        copied in when it is named and the document has none of that name: for a typed line, a frontend's menu and a brain alike."""
        names = ", ".join(sorted(map(str, patch))) if isinstance(patch, dict) else ""
        def edit(doc):
            merged = merge(doc, patch)   # subtype and version are in the patch's reach: the check refuses a document that lost them
            name, themes = merged.get("theme"), merged.get("themes", {})
            if isinstance(name, str) and isinstance(themes, dict) and name not in themes and name in _bundled():
                merged["themes"] = {**themes, name: bundled_themes()[name]}
            doc.clear()
            doc.update(merged)
        return self.change(edit, by, f"style: {names}" if names else "style", dry=dry)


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


# ---- the files /etc/style/KEY -------------------------------------------------------------------------------------------
def _text(v):
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v


def _number(key, kind=float, what="a number"):
    def parse(v):
        try:
            return kind(v)
        except ValueError:
            raise StyleError(f"{key} takes {what}, not {one_line(v, 30)!r}") from None
    return parse


def blank(text):
    """The one rule of the files of the OS for "the default": a removed file, an empty one (`echo >`) and the word `default`."""
    return text is None or _text(str(text)).lower() in ("", "default")


# typed key -> (where in the document, how its text is read, what it takes)
SETTINGS = {"theme": (("theme",), lambda v: _text(v).lower(), "auto, light, dark, or the name of a theme"),
            "density": (("density",), _text, " | ".join(DENSITY)),
            "font-mono": (("font", "mono"), _text, "a font name"),
            "font-sans": (("font", "sans"), _text, "a font name"),
            **{k: (("window", k), _number(k, int, "a whole number"), f"{lo} to {hi}") for k, (lo, hi) in WINDOW.items() if k != "opacity"},
            "opacity": (("window", "opacity"), _number("opacity"), "0.6 to 1"),
            **{k: (("window", k), _text, " | ".join(w)) for k, w in WORDS.items()}}


def parse_setting(key, value):
    """The patch for the file /etc/style/KEY holding VALUE. StyleError names the known keys for an unknown one. A `blank` value takes the setting out.
    The range is checked when the patch is applied, in one place (the layer)."""
    key = str(key).strip().lower()
    if key not in SETTINGS:
        raise StyleError(f"there is no style setting {one_line(key, 30)!r}" + (" (the desktop draws no gap between windows)" if key in UNUSED else "") + f"; the settings are {', '.join(SETTINGS)}")
    path, read, _ = SETTINGS[key]
    v = None if blank(value) else read(_text(str(value)))
    patch = v
    for part in reversed(path):
        patch = {part: patch}
    return patch


def value(doc, key):
    """The text of the setting `key` as its file holds it (`/etc/style/KEY`): what the document says, else its default."""
    path, here = SETTINGS[key][0], doc
    for part in path:
        here = here.get(part) if isinstance(here, dict) else None
    if here is None:
        here = {"theme": "auto", "density": "normal"}.get(key, WINDOW_DEFAULTS.get(path[-1], "default") if path[0] == "window" else "default")
    return f"{here:g}" if isinstance(here, float) else str(here)


def patch_of(writes):
    """The one patch for what lines wrote to the files of /etc/style: {key: text, or None for a removed file (the default)}."""
    patch = {}
    for key, text in writes.items():
        part, here = parse_setting(key, text), patch
        while len(part) == 1 and isinstance(next(iter(part.values())), dict):      # (a key of a section: merged with the others of it)
            k = next(iter(part))
            here, part = here.setdefault(k, {}), part[k]
        here.update(part)
    return patch


# ---- what a frontend holds ------------------------------------------------------------------------------------------------------
def desk_props(doc, hue=None):
    """What is SET of the window tokens, the density and the accent hue, as the names of theme.DESK_NAMES (desktop/overlay/glass.css reads them and holds the default of each)."""
    win = doc.get("window", {})
    out = {f"win-{k}": f"{win[k]:g}" for k in ("radius", "shadow", "opacity") if k in win}
    out.update({"win-title": f"{win['title']}px"} if "title" in win else {})
    out.update({"win-buttons": "-1" if win["buttons"] == "left" else "1"} if "buttons" in win else {})
    out.update({"win-wall": {"gradient": "0", "plain": "1", "dots": "2"}[win["wallpaper"]]} if "wallpaper" in win else {})
    out.update(dict(zip(("pad", "row"), DESK_DENSITY[doc["density"]])) if "density" in doc else {})
    return {**out, "accent": f"light-dark(oklch(.55 .2 {hue}), oklch(.72 .16 {hue}))"} if hue is not None else out      # (the formula of --accent in packs/components/tokens)


def face_css(doc):
    """The CSS that the settings add to every face, its last style (a face's own `:root{--r:..}` keeps its corners): the radius, the fonts and the density's gap, on the variables of components.tmk. "" when none is set."""
    font, props = doc.get("font", {}), {}
    props.update({"--r": f"{doc['window']['radius']}px"} if "radius" in doc.get("window", {}) else {})
    props.update({f"--{k}": v for k, v in theme.font_props(font.get("mono"), font.get("sans")).items()})
    props.update({"--gap": DESK_DENSITY[doc["density"]][2]} if "density" in doc else {})
    return ":root{" + ";".join(f"{k}:{v}" for k, v in props.items()) + "}" if props else ""


class Look:
    """The look of the cockpit: the Omarchy theme followed live (tmk.theme.Watcher) and, when there is one, style.tmk laid over it.
    poll() every couple of seconds is a few stat() calls; it says whether anything a frontend draws with changed. `hue` says the accent hue of the faces (components.tmk), which the desk follows."""

    def __init__(self, layer=None, fonts=False, hue=lambda: None):
        self.layer, self._watch, self._seen, self._hue, self._hued = layer, theme.Watcher(fonts=fonts), None, hue, None
        self.theme, self.tokens, self._desk = None, {}, ""
        self._build()

    def poll(self):
        """True when the theme, the tokens or the stylesheet changed since the last call."""
        moved = self._watch.poll() | (self._hue() != self._hued)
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
        self._hued = self._hue()
        self._desk = theme.desk_css(base, {**extra, **desk_props(doc, self._hued)})
