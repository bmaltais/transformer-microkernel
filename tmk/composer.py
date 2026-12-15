"""What the prompt of both frontends does with text that is too big to show: a big paste stands in the prompt as one token,
`[Pasted text #1 +12 lines]`, and is sent in full. A pasted picture is `[Image #1]`. Pure: no terminal, no files. `desktop/overlay/prompt.ts` holds
the same rules for the browser (tests/test_composer.py compares the numbers)."""

from __future__ import annotations

import re

MAX_TEXT = 200_000        # characters of one submitted text, pastes included
MAX_ATTACH = 10 * 1024 * 1024    # bytes of one attached file or picture (`@path`, a pasted picture, an app's `attach`)
MAX_ATTACH_TOTAL = 15 * 1024 * 1024      # bytes of the files and pictures that go with one line, together (the page's ATTACH_BYTES and the web server's body cap follow it)
FOLD_AT_LINES = 8         # a paste of more lines than this becomes a token
FOLD_AT_CHARS = 2000      # and one of more characters than this
LAST_SEEN = 10**8         # a token of the history with a higher number is no token of ours (a hostile paste): it does not move the count
_TOKEN = re.compile(r"\[(?:Pasted text #([0-9]{1,9}) (?:\+[0-9]+ lines?|[0-9]+ characters)|Image #([0-9]{1,9}))\]")
_LINE_END = re.compile("\r\n?|[\x0b\x0c\x85\u2028\u2029]")      # what Textual and str.splitlines end a line at, besides \n


def newlines(text: str) -> str:
    """The text with one kind of line end (a terminal pastes CR, a browser or Windows CRLF; a page may hold U+2028): what looks like a line must count as one."""
    return _LINE_END.sub("\n", text)


def is_big(text: str) -> bool:
    return text.count("\n") + 1 > FOLD_AT_LINES or len(text) > FOLD_AT_CHARS


def reads_like_token(text: str) -> bool:
    """Does a pasted text hold something that looks like one of our tokens (a copied transcript)? A token alone does not count: that is one the user
    cut from the prompt to put it elsewhere."""
    return _TOKEN.search(text) is not None and _TOKEN.fullmatch(text.strip()) is None


def needs_token(text: str) -> bool:
    """Does a paste stand in the prompt as a token? A big one, and one that reads like a token: inside a token it stays the words it is."""
    return is_big(text) or reads_like_token(text)


def has_token(text: str) -> bool:
    return _TOKEN.search(text) is not None


def holds_text_token(text: str) -> bool:
    return any(m[1] for m in _TOKEN.finditer(text))


class Pastes:
    """The tokens of one session: what each stands for. Numbers are never used twice, and start above those of `seen` (the history), so a
    token that an older session left in the history cannot name something of this one."""

    def __init__(self, seen=()):
        self.texts: dict[int, str] = {}       # token number -> the whole pasted text
        self.images: dict[int, str] = {}      # token number -> the path of the picture
        self.last = max((n for line in seen for m in _TOKEN.finditer(line) if (n := int(m[1] or m[2])) < LAST_SEEN), default=0)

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
