"""Faces: the web page of an app (`"face"` in its definition), and what goes into every one of them. Pure: files of tmk/web/face/ and text in, text out.

A face is one string of HTML, CSS and JS. The server serves it as a frame of its window (tmk/webui.py: the CSP of `FRAME_CSP`, no network, one inline
document), made of, in this order: the frame's head, the shipped sheet (`sheet.css`: the tokens and the look of plain tags, then the glass), the user's
components CSS (style.tmk, `components`: one place that restyles every face), the bridge (`bridge.js`: `tmk.on`, `tmk.call`, `tmk.set`, `tmk.draw`,
`html`, `tmk.chart`, `data-call`) and the face. A face talks to its window only through the bridge, which posts messages to the page; the page
(tmk/web/blocks.js) checks a click and sends the server a handler's name, and the server checks it against the definition (`Instance.call`).

`components_fault` is the check of the components CSS: a sheet is text a brain writes, so it may not load anything or leave its tag."""

from __future__ import annotations

import hashlib
import json
import re
from functools import cache
from pathlib import Path

DIR = Path(__file__).parent / "web" / "face"
COMPONENTS_MAX = 32 * 1024
FIRST = "/*first*/{state:{},keys:[]}"      # the place in the bridge where the state the window has now goes
# what the check of the components refuses: a way to load a file (the frame's CSP would stop it, this says so at the change), a way out of the style tag, an escape
FORBIDDEN = ((r"@\s*import", "@import"), (r"url\s*\(", "url("), ("image-set", "image-set"), (r"src\s*:", "src:"), (r"src\s*\(", "src("), (r"\bimage\s*\(", "image("), ("<", "<"), (r"\\", "a backslash escape"))


@cache
def sheet() -> str:
    return (DIR / "sheet.css").read_text(encoding="utf-8")


@cache
def bridge() -> str:
    text = (DIR / "bridge.js").read_text(encoding="utf-8")
    if FIRST not in text:
        raise RuntimeError("the bridge lost the place of its first state")
    return text


def components_fault(css) -> str | None:
    """Why `css` cannot be the components CSS (a sentence), else None. Compared in lower case, as it is and with the comments taken out (`u/**/rl(` is `url(`;
    a comment is no safe place either: the HTML parser ignores CSS comments, so `/* </style><script> */` leaves the style, and a string that holds `/*` or `*/`
    makes a comment of what is not one); a backslash is refused on its own, since an escape can spell any word."""
    if not isinstance(css, str):
        return "components is CSS text"
    if len(css) > COMPONENTS_MAX:
        return f"components is at most {COMPONENTS_MAX // 1024} KB of CSS"
    low = css.lower()
    for text in (low, _uncommented(low)) if "/*" in low else (low,):
        for pattern, name in FORBIDDEN:
            if re.search(pattern, text):
                return f"components may not hold {name} (it would load something, or leave the style)"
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


def stamp(face, components="", epoch=0) -> str:
    """What the page compares to know that a face must be loaded again: the face, the components and the instance's epoch (a reset or a `:forget` is a new
    document: a click on the old one must not reach what replaced it), not the state."""
    return hashlib.sha256(f"{face}\0{components or ''}\0{epoch}".encode()).hexdigest()[:12]


def _js(value) -> str:
    """JSON that is safe inside a script element: no `<` (so no `</script>` and no `<!--`), no line separators."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True).replace("<", "\\u003c")


def document(head, face, components="", state=None, keys=()) -> str:
    """The face as the frame serves it. `head` is the frame's own opening (webui.FRAME_HEAD); `state` is the declared state and data by name, `keys` the keys of
    the app, which the bridge holds until the page's first message."""
    first = f"{{state:{_js(state or {})},keys:{_js(list(keys))}}}"
    return f"{head}<style>{sheet()}</style><style>{components or ''}</style><script>{bridge().replace(FIRST, first)}</script>{face}"
