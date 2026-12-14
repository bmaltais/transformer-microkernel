"""What the prompt of both frontends does with text that is too big to show: a big paste stands in the prompt as one token,
`[Pasted text #1 +12 lines]`, and is sent in full. A pasted picture is `[Image #1]`. Pure: no terminal, no files. `tmk/web/app.js` holds
the same rules for the browser (tests/test_composer.py compares the numbers)."""

from __future__ import annotations

import re

MAX_TEXT = 200_000        # characters of one submitted text, pastes included
FOLD_AT_LINES = 8         # a paste of more lines than this becomes a token
FOLD_AT_CHARS = 2000      # and one of more characters than this
_TOKEN = re.compile(r"\[(?:Pasted text #(\d+) (?:\+\d+ lines?|\d+ characters)|Image #(\d+))\]")


def newlines(text: str) -> str:
    """The text with one kind of line end (a terminal pastes CR, a browser or Windows CRLF)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def is_big(text: str) -> bool:
    return text.count("\n") + 1 > FOLD_AT_LINES or len(text) > FOLD_AT_CHARS


class Pastes:
    """The tokens of one session: what each stands for. Numbers are never used twice, and start above those of `seen` (the history), so a
    token that an older session left in the history cannot name something of this one."""

    def __init__(self, seen=()):
        self.texts: dict[int, str] = {}       # token number -> the whole pasted text
        self.images: dict[int, str] = {}      # token number -> the path of the picture
        self.last = max((int(m[1] or m[2]) for line in seen for m in _TOKEN.finditer(line)), default=0)

    def add_text(self, text: str) -> str:
        self.last += 1
        self.texts[self.last] = text
        more = text.count("\n")
        what = f"+{more} line{'s' * (more != 1)}" if more else f"{len(text)} characters"
        return f"[Pasted text #{self.last} {what}]"

    def add_image(self, path: str) -> str:
        self.last += 1
        self.images[self.last] = path
        return f"[Image #{self.last}]"

    def tokens(self, text: str):
        """(start, end, kind, number) of every token in `text` that stands for something: kind is "text" or "image"."""
        for m in _TOKEN.finditer(text):
            kind, n = ("text", int(m[1])) if m[1] else ("image", int(m[2]))
            if n in (self.texts if kind == "text" else self.images):
                yield m.start(), m.end(), kind, n

    def expand(self, text: str) -> str:
        """`text` with the whole of each paste in the place of its token. One pass: a token that a pasted text holds stays as it is."""
        out, at = [], 0
        for a, b, kind, n in self.tokens(text):
            if kind == "text":
                out += [text[at:a], self.texts[n]]
                at = b
        return "".join(out) + text[at:]

    def used(self, text: str, kind: str) -> list[int]:
        return list(dict.fromkeys(n for _, _, k, n in self.tokens(text) if k == kind))
