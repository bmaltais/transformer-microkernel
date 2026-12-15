"""Request lines: how the OS asks the host for what it cannot do itself (docs/HOST-BOUNDARY.md). A line or a grown tool writes lines to the file /sys/req (`echo "@open calc" > /sys/req`); after the
line the cockpit serves each as the action it is, judged by the gate (`Cockpit._serve_requests`). Pure: the one parser. A request is one line, at most 8 to a line and 64 KiB each:
    "@" verb [" " (words | one JSON object)]    verb: run | fetch | open; words: @run CMD, @fetch URL [FILE], @open APP; the object (text after the verb starts with "{") has the keys of KEYS
"""

from __future__ import annotations

import json
import re
from typing import NamedTuple

MAX_LINES, MAX_LINE = 8, 64 * 1024
KEYS = {"run": ("cmd", "tpl", "slots"), "fetch": ("url", "out"), "open": ("app",)}      # (an app's request lines add keys and verbs at step 7)
_WORDS = {"fetch": ("url", "out"), "open": ("app",)}      # the words of a verb, in order (`@run` takes the rest of the line)
LINE = re.compile(r"@([a-z]+)(?:\s+(.*))?", re.DOTALL)


class Req(NamedTuple):
    verb: str
    args: dict


def parse(text) -> list[Req]:
    """The requests of the lines of `text` (blank lines are none). ValueError, `bad request line N: why`, refuses the whole batch."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if len(lines) > MAX_LINES:
        raise ValueError(f"bad request line {MAX_LINES + 1}: at most {MAX_LINES} request lines to a line")
    out = []
    for n, ln in enumerate(lines, 1):
        try:
            out.append(_one(ln))
        except ValueError as e:
            raise ValueError(f"bad request line {n}: {e}") from None
    return out


def _one(ln) -> Req:
    if len(ln.encode()) > MAX_LINE:
        raise ValueError(f"over {MAX_LINE // 1024} KiB")
    m = LINE.fullmatch(ln)
    if not m or m[1] not in KEYS:
        raise ValueError("a request is @" + "|".join(KEYS) + " and its words or one JSON object")
    verb, rest = m[1], (m[2] or "").strip()
    if rest.startswith("{"):
        try:
            a = json.loads(rest)
        except ValueError:
            a = None
        if not isinstance(a, dict):
            raise ValueError(f"@{verb}: not one JSON object")
    elif verb == "run":
        a = {"cmd": rest} if rest else {}
    elif len(words := rest.split()) > len(_WORDS[verb]):
        raise ValueError(f"@{verb} takes {' '.join(_WORDS[verb]).upper()}, not more words")
    else:
        a = dict(zip(_WORDS[verb], words))
    if bad := next((k for k in a if k not in KEYS[verb]), None):
        raise ValueError(f"@{verb} has no key {bad!r}; it takes {', '.join(KEYS[verb])}")
    if not (all(isinstance(v, str) and v.strip() for k, v in a.items() if k != "slots") and isinstance(a.get("slots", {}), dict)):
        raise ValueError(f"@{verb}: a text holds one non-empty string, slots an object")
    if not {"run": "cmd" in a or {"tpl", "slots"} <= a.keys(), "fetch": "url" in a, "open": "app" in a}[verb]:
        raise ValueError(f"@{verb} needs {KEYS[verb][0]}" + (" (or tpl and slots)" if verb == "run" else ""))
    return Req(verb, a)
