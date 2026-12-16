"""components.tmk: the named elements of the Glassy look that every face uses, in one place, so that one change restyles every app. An element is CSS and,
where it needs behaviour, a small JS (a custom element `tmk-NAME` built on `tmk.Element`, tmk/web/face/bridge.js). A TMK2 PACK layer in the root of the state
dir, mode 0600, one canonical JSON document (tmk/livelayer.py holds what it shares with skills.tmk, ui.tmk and style.tmk: the change, the rollback slot per
change, undo, the quarantine of a damaged file, poll).

  {"subtype": "components", "version": 1,
   "elements": {NAME: {"use": LINE, "css": CSS, "js": JS?, "example": HTML?, "by": "user"|"host"|"brain:X"}},
   "off": [NAME ...], "accent": HUE}

`accent` (a whole hue, 0 to 360) is the person's accent colour: one more style that comes after every element and holds `--hue` as `!important`, so it
beats a face that pins its own `:root{--hue:258}` (what a brain wrote by habit) and every face follows it. Without it, nothing changes: the `--hue` of the
tokens is the default and a face may set its own.

The elements that ship are folders of the repo, `packs/components/NAME/` (`element.md`: front matter `name` and `use`, then the example HTML; `element.css`;
`element.js` when it has behaviour), and are read from there: nothing is copied into the layer until the user changes something. An entry of `elements` is the
user's own version and replaces the shipped one of that name; `off` lists the elements (shipped or own) that no face gets any more. Two elements are the
base of all the others and may be replaced but never turned off: `tokens` (the `:root` variables: colour roles, radius, spacing, type, motion, focus) and
`base` (plain tags and layout helpers). A face gets, in this order, the CSS of `tokens`, `base` and then the others by name, each in a style element of its
own (so one that does not parse cannot swallow another), then the bridge, then the JS of each element that has some, each in a script of its own (so one that
throws leaves the others), then the page itself (`document`, tmk/face.py).

An element is code that runs in every face, so it comes from tmk, the user or a brain on the user's own act (a typed line, or a click in a window of tmk), never from the web (the cockpit refuses a change
made in a turn that web text shaped). The CSS may not load anything or leave its tag (`css_fault`), the JS may not leave its script (`js_fault`), and the sizes are
capped. The manifest offers one rule per element of the user's, with the file `/components/NAME/` that shows it, never its text."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, replace
from functools import cache

from .livelayer import (
    BY,
    LiveError,
    LiveLayer,
    digest,
    front,
    keys_in,
    plain,
    shipped_in,
)
from .manifest import Capability
from .security import Trust

NAME = "components.tmk"
ELEMENT_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
CORE = ("tokens", "base")              # first in every face, replaced but never turned off
USE_MAX, TEXT_MAX, ELEMENT_MAX, ALL_MAX, MAX_ELEMENTS = 1000, 64 * 1024, 64 * 1024, 512 * 1024, 96      # `use` is a line of the gui-app skill per element on (96 KB at worst); ALL_MAX is what every face loads
FIELDS = ("use", "css", "js", "example")
STYLE_PART = "_style"      # the style of the settings (tmk/style.py face_css), after the accent's
ACCENT_PART = "_accent"      # the name of that style in a frame (an element is never called this: ELEMENT_NAME has no underscore)
SHIPPED = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs", "components")
MARKER = "{{components}}"      # where a skill wants the list of the elements that are on (`fill`)
SUMMARY = ("The named elements of the look that every face gets: CSS and a small JS each, as the files /components/NAME/element.css, element.js and element.md. "
           "The ones tmk ships are read from its folder; yours replace them by name.")
# what the check of a CSS refuses: a way to load a file (the frame's CSP would stop it, this says so at the change), a way out of the style tag, an escape
FORBIDDEN = ((r"@\s*import", "@import"), (r"url\s*\(", "url("), ("image-set", "image-set"), (r"src\s*:", "src:"), (r"src\s*\(", "src("), (r"\bimage\s*\(", "image("), (r"</", "</"), (r"\\", "a backslash escape"))


class ComponentsError(LiveError):
    """A refused change, an unknown element, or a file that could not be written: one plain sentence."""


@dataclass(frozen=True)
class Element:
    name: str
    use: str
    css: str
    js: str | None
    example: str | None
    own: bool           # the user's own version (the layer holds it), else the one that ships
    on: bool
    by: str             # who wrote it: host for a shipped one, else user or brain:NAME

    @property
    def trust(self):
        """What its text is worth in a prompt or a read: the user's and tmk's are KEYBOARD, a brain's own words MODEL."""
        return Trust.MODEL if self.by.startswith("brain:") else Trust.KEYBOARD

    def files(self):
        """{path under /components/NAME: text}: element.md as it ships (front matter, then the example), element.css and, with behaviour, element.js."""
        return {"element.md": f"---\nname: {self.name}\nuse: {self.use}\n---\n{self.example or ''}\n", "element.css": self.css, **({"element.js": self.js} if self.js else {})}


@dataclass(frozen=True)
class Bundle:
    """What a face gets of the elements that are on: `parts` is ((name, css, js or None), ...) in the order of the frame, `digest` says when any of it changed."""
    parts: tuple
    digest: str


# ---- the checks: each raises ValueError with one sentence --------------------------------------------------------------------------
def css_fault(css, what="the CSS") -> str | None:
    """Why `css` cannot be the CSS of an element (a sentence), else None. Compared in lower case, as it is and with the comments taken out (`u/**/rl(` is `url(`;
    a comment is no safe place either: the HTML parser ignores CSS comments, so `/* </style><script> */` leaves the style, and a string that holds `/*` or `*/`
    makes a comment of what is not one); a backslash is refused on its own, since an escape can spell any word."""
    if not isinstance(css, str):
        return f"{what} is CSS text"
    if len(css) > TEXT_MAX:
        return f"{what} is at most {TEXT_MAX // 1024} KB"
    low = css.lower()
    for text in (low, _uncommented(low)) if "/*" in low else (low,):
        for pattern, name in FORBIDDEN:
            if re.search(pattern, text):
                return f"{what} may not hold {name} (it would load something, or leave the style)"
    return None


def _uncommented(css):
    out, i = [], 0
    while True:
        j = css.find("/*", i)
        if j < 0:
            return "".join(out) + css[i:]
        out.append(css[i:j])
        k = css.find("*/", j + 2)
        if k < 0:
            return "".join(out)
        i = k + 2


def js_fault(js, what="the JS") -> str | None:
    """Why `js` cannot be the JS of an element, else None: it sits in a script element, which `</` ends and `<!--` changes the way it is read."""
    if not isinstance(js, str):
        return f"{what} is JS text"
    if len(js) > TEXT_MAX:
        return f"{what} is at most {TEXT_MAX // 1024} KB"
    return next((f"{what} may not hold {bad} (it would leave the script)" for bad in ("</", "<!--") if bad in js), None)


def _element(name, e):
    if not isinstance(name, str) or not ELEMENT_NAME.fullmatch(name):
        raise ValueError("an element name is a lowercase letter and up to 31 letters, digits or -")
    keys_in(f"element {name}", e, (*FIELDS, "by"))
    plain(f"the `use` of {name}", e.get("use"), USE_MAX, multi=False)
    plain(f"the css of {name}", e.get("css"), TEXT_MAX)
    if why := css_fault(e["css"], f"the css of {name}") or (js_fault(e["js"], f"the js of {name}") if "js" in e else None):
        raise ValueError(why)
    for k in ("js", "example"):
        if k in e:
            plain(f"the {k} of {name}", e[k], TEXT_MAX)
    if sum(len(e.get(k) or "") for k in FIELDS) > ELEMENT_MAX:
        raise ValueError(f"element {name} must be at most {ELEMENT_MAX // 1024} KB in all")
    if not (isinstance(e.get("by"), str) and BY.fullmatch(e["by"])):
        raise ValueError(f"element {name} needs by: user, host or brain:NAME")


def _check(doc):
    keys_in("the document", doc, ("subtype", "version", "elements", "off", "accent"))
    if "accent" in doc and not (type(doc["accent"]) is int and 0 <= doc["accent"] <= 360):
        raise ValueError("the accent is a hue: a whole number from 0 to 360 (258 blue, 150 green, 55 orange, 300 purple, 20 red), or default")
    elements, off = doc.get("elements"), doc.get("off")
    if not isinstance(elements, dict) or len(elements) > MAX_ELEMENTS or not isinstance(off, list) or len(off) > 2 * MAX_ELEMENTS:
        raise ValueError(f"the document needs elements (an object of at most {MAX_ELEMENTS}) and off (a list of names)")
    for n, e in elements.items():
        _element(n, e)
    if len(set(off)) != len(off) or not all(isinstance(n, str) and ELEMENT_NAME.fullmatch(n) for n in off):
        raise ValueError("off must be a list of different element names")
    if core := next((n for n in off if n in CORE), None):
        raise ValueError(f"{core} is the base of the other elements: it can be replaced but not turned off")


def _capabilities(doc):
    caps = [Capability("rule", "accent", f"echo {doc['accent']} > /etc/style/accent", f"the accent colour of every face: hue {doc['accent']}")] if "accent" in doc else []
    caps += [Capability("rule", f"element {n}", f"cat /components/{n}/element.css", "an element of your own") for n in sorted(doc["elements"])]
    return (*caps, *(Capability("rule", f"element {n} off", f"rm /components/{n}/off", "turned off") for n in sorted(doc["off"])))


# ---- the elements that ship --------------------------------------------------------------------------------------------------------
def parse(name, files):
    """The Element that `files` ({"element.md": ..., "element.css": ..., "element.js": ...}, the text of each) make: a shipped folder, or what a line wrote to /components/NAME
    (`osfiles.py`). ValueError when they are not one. Without element.css the CSS is empty: one write makes the element (element.md first), the next gives it its CSS."""
    keys_in("the files of an element", files, ("element.md", "element.css", "element.js"))
    keys, example = front(files.get("element.md", ""), "element.md", "name and use")
    keys_in("the front matter", keys, ("name", "use"))
    if keys.get("name") != name:
        raise ValueError(f"the front matter names {keys.get('name')}, the folder {name}")
    entry = {"use": keys.get("use"), "css": files.get("element.css", "/**/"), "by": "host", **({"example": example} if example else {}), **({"js": files["element.js"]} if "element.js" in files else {})}
    _element(name, entry)
    return Element(name, entry["use"], entry["css"], entry.get("js"), entry.get("example"), False, True, "host")


@cache
def shipped(root=SHIPPED):
    """{name: Element} of the folders under `root`."""
    return shipped_in(root, parse)


def _ordered(names):
    return [*(n for n in CORE if n in names), *sorted(n for n in names if n not in CORE)]


class ComponentLayer(LiveLayer):
    """The components.tmk of one state dir. `elements()` is what a face may be given (the shipped ones under `shipped_root`, the user's own over them);
    `bundle()` is what goes into a face; the files of the OS change it (`osfiles.py`); the rest is in LiveLayer."""
    Error = ComponentsError
    _home = "/components"

    def __init__(self, state, base_abi, shipped_root=SHIPPED):
        self._root = shipped_root
        self._all = {}
        super().__init__(state, base_abi, NAME, "components", {"elements": {}, "off": []}, self._check_whole, SUMMARY, _capabilities)

    def _check_whole(self, doc):
        """The document is valid and its own elements are within the totals: all a file is held to when it is read, so a file of the user's stays good
        when a later tmk ships more or bigger elements. A file edited by hand past them is set aside as a bad file."""
        _check(doc)
        self._check_totals({n: Element(n, e["use"], e["css"], e.get("js"), e.get("example"), True, n not in doc["off"], e["by"]) for n, e in doc["elements"].items()})

    def _check_change(self, old, new, proven=False):
        """A change must also stay within the totals with the elements that ship."""
        self._check_totals(self._effective(new))

    @staticmethod
    def _check_totals(elements):
        if len(elements) > MAX_ELEMENTS:
            raise ValueError(f"there can be at most {MAX_ELEMENTS} elements")
        if sum(len(e.css) + len(e.js or "") for e in elements.values() if e.on) > ALL_MAX:
            raise ValueError(f"the elements that are on are at most {ALL_MAX // 1024} KB of CSS and JS in all")

    def _effective(self, doc):
        """{name: Element} for every element, on or off, in the order of a face: the shipped ones, each replaced by the user's own of the same name."""
        out = dict(shipped(self._root))
        for n, e in doc["elements"].items():
            out[n] = Element(n, e["use"], e["css"], e.get("js"), e.get("example"), True, True, e["by"])
        return {n: Element(e.name, e.use, e.css, e.js, e.example, e.own, n not in doc["off"], e.by) for n in _ordered(out) for e in [out[n]]}

    def _reindex(self):
        self._all = self._effective(self._doc)

    def _forms(self):
        with self._lock:
            doc = self._doc
        return ({n: digest([e.use, e.css, e.js, e.example]) for n, e in shipped(self._root).items()},
                {n: digest([e["use"], e["css"], e.get("js"), e.get("example")]) for n, e in doc["elements"].items()})

    def _follow(self, doc, names):
        return [n for n in names if doc["elements"].pop(n, None) is not None]

    def elements(self, only_on=True):
        """{name: Element} in the order of a face; only those that are on, unless `only_on` is false."""
        self.poll()
        with self._lock:
            return {n: e for n, e in self._all.items() if e.on or not only_on}

    def bundle(self, tail=""):
        """The Bundle of the elements that are on. `tail` is more CSS for the last style of a face (the settings of tmk/style.py: the radius, the fonts), after the accent."""
        self.poll()
        with self._lock:      # (the elements and the accent of one state of the document)
            parts = tuple((e.name, e.css, e.js) for e in self._all.values() if e.on)
            accent = self._doc.get("accent")
        if accent is not None:
            parts += ((ACCENT_PART, f":root{{--hue:{accent}!important}}", None),)
        if tail:
            parts += ((STYLE_PART, tail, None),)
        digest = hashlib.sha256("\0".join(f"{n}\1{c}\1{j or ''}" for n, c, j in parts).encode()).hexdigest()[:12]
        return Bundle(parts, digest)


def fill(text, elements) -> str:
    """`text` with `MARKER` replaced by one line for each element of `elements` ({name: Element}), `- NAME: use`: the one list of the elements that a skill shows."""
    return text.replace(MARKER, "\n".join(f"- {n}: {e.use}" for n, e in elements.items()))


def unfill(text, elements) -> str:
    """`text` with the list that `fill` makes put back as `MARKER`, so a skill that a brain read filled and wrote back keeps its marker."""
    return text.replace(fill(MARKER, elements), MARKER) if elements else text


def fill_skill(skill, elements):
    """`skill` with its marker filled (`fill`). A brain's element is MODEL text, so a filled skill is worth no more than its lowest part: `by` becomes the
    one of the first element a brain wrote (a skill that is a brain's own already is MODEL). The one place that fills a skill, for the prompt and for `cat /skills/NAME/skill.md`."""
    if MARKER not in skill.text:
        return skill
    by = skill.by if skill.trust < Trust.KEYBOARD else next((e.by for e in elements.values() if e.trust < Trust.KEYBOARD), skill.by)
    return replace(skill, text=fill(skill.text, elements), by=by)
