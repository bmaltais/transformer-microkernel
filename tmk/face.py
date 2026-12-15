"""Faces: the web page of an app (`"face"` in its definition), and what goes into every one of them. Pure: files of tmk/web/face/ and text in, text out.

A face is one string of HTML, CSS and JS. The server serves it as a frame of its window (tmk/webui.py: the CSP of `FRAME_CSP`, no network, one inline
document), made of, in this order: the frame's head, the CSS of every element of components.tmk (tmk/components.py: the tokens, the plain tags, then the
others, each in a style of its own: this is the one place that restyles every face), the bridge (`bridge.js`: `tmk.on`, `tmk.call`, `tmk.set`, `tmk.draw`,
`html`, `tmk.chart`, `data-call`, `tmk.Element`), the JS of each element that has some (each in a script of its own) and the face. A face talks to its window
only through the bridge, which posts messages to the page; the page (tmk/web/blocks.js) checks a click and sends the server a handler's name, and the server
checks it against the definition (`Instance.call`)."""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path

DIR = Path(__file__).parent / "web" / "face"
FIRST = "/*first*/{state:{},keys:[]}"      # the place in the bridge where the state the window has now goes


@cache
def bridge() -> str:
    text = (DIR / "bridge.js").read_text(encoding="utf-8")
    if FIRST not in text:
        raise RuntimeError("the bridge lost the place of its first state")
    return text


def stamp(face, elements="", epoch=0) -> str:
    """What the page compares to know that a face must be loaded again: the face, the elements (`Bundle.digest`) and the instance's epoch (a reset or a `:forget`
    is a new document: a click on the old one must not reach what replaced it), not the state."""
    return hashlib.sha256(f"{face}\0{elements or ''}\0{epoch}".encode()).hexdigest()[:12]


def _js(value) -> str:
    """JSON that is safe inside a script element: no `<` (so no `</script>` and no `<!--`), no line separators."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True).replace("<", "\\u003c")


def document(head, face, parts=(), state=None, keys=()) -> str:
    """The face as the frame serves it. `head` is the frame's own opening (webui.FRAME_HEAD); `parts` is ((name, css, js or None), ...) of the elements that are on
    (`Bundle.parts`; the checks of tmk/components.py keep each inside its tag); `state` is the declared state and data by name, `keys` the keys of the app, which the
    bridge holds until the page's first message."""
    first = f"{{state:{_js(state or {})},keys:{_js(list(keys))}}}"
    styles = "".join(f'<style data-element="{n}">{css}</style>' for n, css, _ in parts)
    scripts = "".join(f'<script data-element="{n}">{js}</script>' for n, _, js in parts if js)
    return f"{head}{styles}<script>{bridge().replace(FIRST, first)}</script>{scripts}{face}"
