"""The active Omarchy theme, for the cockpit's frontends: colours (and the terminal's font) as one small, safe, readable set.

Omarchy keeps its theme in ~/.local/state/omarchy/current/ (`theme.name`, `theme/colors.toml`); this module only reads there. A
user-edited file is untrusted: only `#rgb`/`#rrggbb` colours, a font family of letters, digits and " ._+-", and a size of 5 to 40 survive,
so nothing in the stylesheet css() writes can come from anywhere else. A palette is not trusted to be readable either: every text role of
`Theme.ink` is checked (WCAG contrast >= 4.5 against the background and the surface) and mixed toward the foreground until it passes, and
the chart colours are picked for contrast and distance from each other (OKLab), as Omarchy themes repeat
colours (retro-82 has magenta == blue).
A palette can also come from tmk/style.py (style.tmk): from_palette() builds a Theme from a dict of the same keys, through the same checks.
Everything here returns None or a default instead of raising: off Omarchy a frontend keeps its own look."""

from __future__ import annotations

import dataclasses
import math
import os
import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

TEXT_CONTRAST = 4.5       # WCAG AA for body text
SERIES_CONTRAST = 3.0     # chart colours against the surface
SERIES_DISTANCE = 12.0    # OKLab distance x100 between two chart colours
LINE_CONTRAST = 1.3       # a border is decoration: visible is enough
SIZE_RANGE = (5.0, 40.0)  # points
MAX_BYTES = 64 * 1024
# the fallbacks of tmk/web/style.css, so a page that gets no theme looks the same as one that got a stylesheet without a family
MONO = 'ui-monospace, "SF Mono", "DejaVu Sans Mono", Menlo, Consolas, monospace'
DEFAULT_SERIES = {True: ("#6fb1f2", "#f29a56", "#4fd1a5", "#e58cc0", "#e0b04a", "#7cc7ee", "#a99bff", "#a3acb6"),
                  False: ("#0b64c0", "#c4520a", "#00805f", "#b8508a", "#a67400", "#3a94c9", "#6d4bd8", "#5f6670")}
DEFAULT_TEXT = {True: {"err": "#ff8a80", "ok": "#6fcf8c", "warn": "#e0b04a"}, False: {"err": "#b42318", "ok": "#1a7f37", "warn": "#8a5a00"}}
SERIES_ORDER = ("accent", "blue", "red", "green", "yellow", "magenta", "cyan", "orange")
SANS = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'   # the other fallback of tmk/web/style.css
# the keys of an Omarchy colors.toml that Theme.ink reads: the only ones a palette of style.tmk may hold
PALETTE_KEYS = frozenset({"accent", "muted", "background", "lighter_background", "foreground", "dark_foreground", "light_foreground",
                          *SERIES_ORDER[1:], *("bright_" + k for k in SERIES_ORDER[1:])})
FAMILY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}")
HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
NUM = r"(\d{1,3}(?:\.\d{1,2})?)"
TERMINALS = ("ghostty", "alacritty", "foot", "kitty")


# ---- colour maths ---------------------------------------------------------------------------------------------------------
def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb)


def _norm(v):
    """`#rgb` or `#rrggbb` as `#rrggbb`, or None."""
    if not isinstance(v, str) or not HEX.fullmatch(v):
        return None
    return "#" + "".join(c * 2 for c in v[1:]).lower() if len(v) == 4 else v.lower()


def _linear(c):
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(h):
    r, g, b = (_linear(c) for c in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def mix(a, b, t):
    """a moved a fraction t of the way to b (in sRGB: plain and predictable for small steps)."""
    return _hex(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b), strict=True))


def _oklab(h):
    r, g, b = (_linear(c) for c in _rgb(h))
    lc, mc, sc = (math.cbrt(v) for v in (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
                                       0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
                                       0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b))
    return (0.2104542553 * lc + 0.7936177850 * mc - 0.0040720468 * sc, 1.9779984951 * lc - 2.4285922050 * mc + 0.4505937099 * sc,
            0.0259040371 * lc + 0.7827717662 * mc - 0.8086757660 * sc)


def distance(a, b):
    """OKLab distance x100: about 2 is a just-noticeable difference, 12 is clearly another colour."""
    return 100 * math.dist(_oklab(a), _oklab(b))


# ---- the roles ------------------------------------------------------------------------------------------------------------
def _pick(cands, fg, bgs, avoid=()):
    """The first candidate readable on every background; else the first one mixed toward fg until it is (fg is readable by now)."""
    cands = [c for c in cands if c and c not in avoid]
    ok = lambda c: all(contrast(c, b) >= TEXT_CONTRAST for b in bgs)
    for c in cands:
        if ok(c):
            return c
    for i in range(1, 21) if cands else ():
        if ok(m := mix(cands[0], fg, i / 20)):
            return m
    return fg


def _readable_fg(fg, bgs, dark):
    """The foreground, or when it is not readable, moved toward white or black (the nearer end first) until it is."""
    ok = lambda c: all(contrast(c, b) >= TEXT_CONTRAST for b in bgs)
    ends = ("#ffffff", "#000000") if dark else ("#000000", "#ffffff")
    for end in ends:
        for i in range(21):
            if ok(m := mix(fg, end, i / 20)):
                return m
    return max(ends, key=lambda c: min(contrast(c, b) for b in bgs))


def _series(p, surface, dark):
    cands = [p.get(k) for k in SERIES_ORDER] + [p.get("bright_" + k) for k in SERIES_ORDER[1:]]
    fills = [c if contrast(c, surface) >= SERIES_CONTRAST else mix(c, p["foreground"], 0.5) for c in DEFAULT_SERIES[dark]]
    pool = [c for c in cands if c and contrast(c, surface) >= SERIES_CONTRAST] + fills
    kept = []
    for need in (SERIES_DISTANCE, 9, 6, 4, 2, 0.5, -1):   # relax the distance only when 8 distinct colours are otherwise out of reach
        for c in pool:
            if len(kept) < 8 and c not in kept and all(distance(c, k) >= need for k in kept):
                kept.append(c)
    return tuple(kept)


def _ink(p, dark):
    bg = p["background"]
    surface = p.get("lighter_background")
    if surface in (None, bg):
        surface = mix(bg, p["foreground"], 0.06)
    bgs = (bg, surface)
    fg = _readable_fg(p["foreground"], bgs, dark)
    text = lambda *keys: [p.get(k) for k in keys]
    d = DEFAULT_TEXT[dark]
    accent = _pick(text("accent", "blue", "orange"), fg, bgs)
    line = next((c for c in text("muted") + [mix(bg, fg, 0.2)] if c and min(contrast(c, b) for b in bgs) >= LINE_CONTRAST),
                mix(bg, fg, 0.3))
    return {"bg": bg, "surface": surface, "raised": mix(surface, fg, 0.07), "line": line, "fg": fg,
            "dim": _pick(text("dark_foreground", "light_foreground", "muted"), fg, bgs, avoid=(fg,)),
            "accent": accent, "on_accent": max((bg, fg, "#000000", "#ffffff"), key=lambda c: contrast(c, accent)),
            "err": _pick(text("red", "bright_red") + [d["err"]], fg, bgs), "ok": _pick(text("green", "bright_green") + [d["ok"]], fg, bgs),
            "warn": _pick(text("yellow", "bright_yellow", "orange") + [d["warn"]], fg, bgs), "series": _series(p, surface, dark)}


@dataclass(frozen=True)
class Theme:
    name: str
    dark: bool
    colors: dict[str, str]          # every valid `#rrggbb` of colors.toml, as written there
    font: str | None = None
    size: float | None = None       # points

    @cached_property
    def ink(self):
        """Roles -> `#rrggbb` (bg surface raised line fg dim accent on_accent err ok warn), and "series": 8 chart colours."""
        return _ink(self.colors, self.dark)


# ---- reading the files ----------------------------------------------------------------------------------------------------
def _state(home):
    return home / ".local" / "state" / "omarchy" / "current"


def _read(path):
    with open(path, "rb") as f:
        return f.read(MAX_BYTES).decode("utf-8", "replace")


def _name(home):
    try:
        line = _read(_state(home) / "theme.name").strip().splitlines()[0]
    except (OSError, IndexError):
        return None
    return re.sub(r"[^\x20-\x7e]", "", line)[:64] or None


def _colors(home):
    """Theme without fonts, or None: not Omarchy, or colors.toml missing, damaged, or without a valid background and foreground."""
    try:
        data = tomllib.loads(_read(_state(home) / "theme" / "colors.toml"))
    except (OSError, ValueError):
        return None
    p = {k: c for k, v in data.items() if isinstance(k, str) and (c := _norm(v))}
    if "background" not in p or "foreground" not in p:
        return None
    mode = data.get("mode")
    dark = mode == "dark" if mode in ("dark", "light") else contrast(p["background"], "#ffffff") > contrast(p["background"], "#000000")
    return Theme(_name(home) or "omarchy", dark, p)


def from_palette(name, dark, colors) -> Theme | None:
    """A Theme from a palette that does not come from Omarchy (style.tmk): the colours that pass the same checks as colors.toml, or None
    when there is no valid background and foreground."""
    p = {k: c for k, v in dict(colors).items() if k in PALETTE_KEYS and (c := _norm(v))}
    return Theme(str(name), bool(dark), p) if "background" in p and "foreground" in p else None


def _family():
    for cmd in (["omarchy", "font", "current"], ["fc-match", "monospace", "-f", "%{family}"]):
        if not shutil.which(cmd[0]):
            continue
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=2, check=False).stdout
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        fam = next(iter(out.strip().splitlines()), "").split(",")[0].strip()
        if FAMILY.fullmatch(fam):
            return fam
    return None


def _first(text, pattern):
    """The last match of pattern (group 1) over the lines of a config that are not comments, as a number."""
    hits = [m.group(1) for ln in text.splitlines() if not ln.lstrip().startswith(("#", ";")) and (m := re.fullmatch(pattern, ln.strip()))]
    return float(hits[-1]) if hits else None


def _toml_size(text):
    font = tomllib.loads(text).get("font")
    v = font.get("size") if isinstance(font, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _terminal_sizes(home):
    cfg = home / ".config"
    return {"ghostty": (cfg / "ghostty" / "config", lambda t: _first(t, r"font-size\s*=\s*\"?" + NUM + r"\"?\s*(?:#.*)?")),
            "alacritty": (cfg / "alacritty" / "alacritty.toml", _toml_size),
            "foot": (cfg / "foot" / "foot.ini", lambda t: _first(t, r"font\s*=.*?:size=" + NUM + r"(?:[:\s].*)?")),
            "kitty": (cfg / "kitty" / "kitty.conf", lambda t: _first(t, r"font_size\s+" + NUM))}


def _default_terminal(home):
    try:
        lines = [ln.strip().lower() for ln in _read(home / ".config" / "xdg-terminals.list").splitlines()]
    except OSError:
        return None
    first = next((ln for ln in lines if ln and not ln.startswith("#")), "")
    return next((t for t in TERMINALS if t in first), None)


def _size(home):
    """The font size in points of the user's default terminal, else of the first terminal config that has one."""
    sizes, default = _terminal_sizes(home), _default_terminal(home)
    for name in ([default] if default else []) + list(TERMINALS):
        path, parse = sizes[name]
        try:
            v = parse(_read(path))
        except (OSError, ValueError):
            continue
        if v is not None and SIZE_RANGE[0] <= v <= SIZE_RANGE[1]:
            return v
    return None


def _fonts(home):
    return _family(), _size(home)


def _font_files(home):
    """Everything _fonts() reads: a change in one is the only reason to run it again."""
    return [home / ".config" / "xdg-terminals.list", home / ".config" / "fontconfig" / "fonts.conf",
            *(path for path, _ in _terminal_sizes(home).values())]


def load(fonts=False):
    """The active theme, or None (off Omarchy, or colors.toml missing or damaged). Never raises."""
    try:
        home = Path.home()
        theme = _colors(home)
        if theme is not None and fonts:
            theme = dataclasses.replace(theme, **dict(zip(("font", "size"), _fonts(home), strict=True)))
        return theme
    except Exception:   # noqa: BLE001 - a theme is a nicety: whatever went wrong, the caller keeps its own look
        return None


def _stamp(paths):
    """(inode, size, mtime) of each file, None when it is missing: cheap, and it also changes when a symlink is swapped."""
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
    return tuple(out)


class Watcher:
    """The theme as it changes: poll() every couple of seconds is a few stat() calls, and reads only what changed."""

    def __init__(self, fonts=False):
        self.fonts, self.theme, self._base, self._colors_stamp, self._fonts_stamp, self._fam = fonts, None, None, None, None, (None, None)
        self.poll()

    @property
    def fonts_found(self):
        """(family, size) of the terminal, as of the last poll: (None, None) when fonts were not asked for."""
        return self._fam if self.fonts else (None, None)

    def poll(self):
        """True when the theme changed since the last call (the first call included, when there is a theme)."""
        try:
            home = Path.home()
            stamp = _stamp([_state(home) / "theme.name", _state(home) / "theme" / "colors.toml"])
            if stamp != self._colors_stamp:
                new = _colors(home)
                # theme.name there but colors.toml gone or damaged: a swap in progress. Keep what we have and look again at the next poll.
                if new is not None or stamp[0] is None:
                    self._colors_stamp, self._base = stamp, new
            if self.fonts:
                fonts_stamp = _stamp(_font_files(home))
                if fonts_stamp != self._fonts_stamp:
                    self._fonts_stamp, self._fam = fonts_stamp, _fonts(home)   # the only place that runs a subprocess
        except Exception:   # noqa: BLE001 - polling must never raise into a frontend's timer
            return False
        new = self._base
        if new is not None and self.fonts:
            new = dataclasses.replace(new, font=self._fam[0], size=self._fam[1])
        changed, self.theme = new != self.theme, new
        return changed


# ---- the stylesheet -------------------------------------------------------------------------------------------------------
def font_props(mono=None, size=None, sans=None):
    """The custom properties of a font family (monospace, and the sans that follows it unless one is given) and size in points; what
    fails the checks is left out."""
    props = {}
    if isinstance(mono, str) and FAMILY.fullmatch(mono):
        props["mono"] = f'"{mono}", {MONO}'
        props["sans"] = "var(--mono)"
    if isinstance(sans, str) and FAMILY.fullmatch(sans):
        props["sans"] = f'"{sans}", {SANS}'
    if isinstance(size, (int, float)) and not isinstance(size, bool) and SIZE_RANGE[0] <= size <= SIZE_RANGE[1]:
        props["size"] = f"{size:g}pt"
    return props


def _props(theme, extra):
    """(custom properties by name, the color-scheme declaration) of a theme and the validated `extra` that goes after it."""
    props, scheme = {}, ""
    if theme is not None:
        ink = theme.ink
        props = {"bg": ink["bg"], "panel": ink["surface"], "fg": ink["fg"], "dim": ink["dim"], "line": ink["line"], "accent": ink["accent"],
                 "on-accent": ink["on_accent"], "err": ink["err"], "ok": ink["ok"], "warn": ink["warn"], "chip": ink["raised"],
                 **{f"s{i}": c for i, c in enumerate(ink["series"])}, **font_props(theme.font, theme.size)}
        scheme = f"color-scheme: {'dark' if theme.dark else 'light'}; "
    props.update(extra or {})
    return props, scheme


def css(theme, extra=None):
    """A `:root` block that overrides the custom properties of tmk/web/style.css; "" for no theme and no extra. Only validated values go in.
    extra: more custom properties ({name: text}, written after the theme's own) that the caller has validated (tmk/style.py)."""
    props, scheme = _props(theme, extra)
    if not props and not scheme:
        return ""
    body = " ".join(f"--{k}: {v};" for k, v in props.items())
    return f":root {{ {scheme}{body} }}\n"


# The same palette for the desk page (/desk/theme.css): its variables are unkernel's, not style.css's. A name of `props` -> the variables it sets there.
# What has no counterpart there (density `pad` and `row`, the window tokens but the title's height) is not written. The glass of the windows is theirs and ours (desktop/overlay/glass.css): only its colour follows the theme.
DESK_NAMES = {"bg": ("--color-bg",), "panel": ("--color-surface",), "chip": ("--color-hover",), "fg": ("--color-fg", "--color-ink"),
              "dim": ("--color-muted", "--color-faint", "--color-off"), "accent": ("--color-accent",), "err": ("--color-err",), "ok": ("--color-ok",),
              "warn": ("--color-warn",), "mono": ("--font-mono",), "sans": ("--font-sans",), "win-title": ("--wm-title",)}


def desk_css(theme, extra=None):
    """The stylesheet of the desk page: the palette and the fonts of `css()` on unkernel's `--color-*`, `--font-*` and `--wm-*`, for both of its
    schemes (the page sets `data-theme` to the theme's own; a rule on `:root[data-theme]` placed after theirs beats theirs of the same weight).
    "" when `css()` is."""
    props, scheme = _props(theme, extra)
    if not props and not scheme:
        return ""
    out = {}
    for k, v in props.items():
        for name in DESK_NAMES.get(k, ()):
            out[name] = v.replace("var(--mono)", "var(--font-mono)")      # (the sans that follows the mono)
    tail = ""
    if theme is not None:
        ink = theme.ink
        out.update({"--color-line-strong": ink["line"], "--color-line": mix(ink["bg"], ink["line"], 0.5), "--wm-glass": ink["bg"] + ("9e" if theme.dark else "ba")})      # the windows' glass takes the theme's background (62 % or 73 %)
        tail = f"@media (prefers-reduced-transparency: reduce), (prefers-contrast: more) {{ :root[data-theme] {{ --wm-glass: {ink['surface']}; --wm-blur: none; }} }}\n"      # (a solid fill for a person who asks for less)
    return f":root[data-theme] {{ {scheme}{' '.join(f'{k}: {v};' for k, v in out.items())} }}\n{tail}"
