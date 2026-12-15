"""Request lines: how the OS asks the host for something it cannot do itself (docs/HOST-BOUNDARY.md). A line, a grown tool or an app writes lines to the file /sys/req
(`echo '@fetch URL FILE' > /sys/req`); after the line the cockpit serves each one as the action it is, judged by the gate like a brain's (`Cockpit._serve_requests`). Pure: one parser.

    line   := "@" verb [" " (object | words)]          one request a line, at most 8, each at most 64 KiB
    verb   := run | fetch | open | ask | close
    words  := @run CMD (the rest of the line) | @fetch URL [FILE] | @open APP
    object := one JSON object on one line, used when the text after the verb starts with "{"; the keys of each verb are in KEYS
"""

from __future__ import annotations

import json
import re
from typing import NamedTuple

MAX_LINES, MAX_LINE = 8, 64 * 1024
KEYS = {"run": ("cmd", "tpl", "slots", "into", "then", "failed"), "fetch": ("url", "out", "into", "reply", "failed"), "open": ("app",),
        "ask": ("text", "tpl", "slots", "into", "reply", "failed", "attach"), "close": ()}
_WORDS = {"run": lambda rest: {"cmd": rest}, "fetch": lambda rest: dict(zip(("url", "out"), rest.split(None, 1))), "open": lambda rest: {"app": rest}}
_TEXTS = ("cmd", "tpl", "url", "out", "app", "text", "into")      # the keys that hold one non-empty string
_LISTS = ("then", "reply", "failed", "attach")                    # and the ones that hold a list
LINE = re.compile(r"@([a-z]+)(?:\s+(.*))?", re.S)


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
    elif verb in _WORDS:
        a = {k: v for k, v in _WORDS[verb](rest).items() if v}
    elif rest:
        raise ValueError(f"@{verb} takes {'one JSON object' if verb == 'ask' else 'no words'}")
    else:
        a = {}
    if bad := next((k for k in a if k not in KEYS[verb]), None):
        raise ValueError(f"@{verb} has no key {bad!r}; it takes {', '.join(KEYS[verb]) or 'none'}")
    if not (all(isinstance(a[k], str) and a[k].strip() for k in _TEXTS if k in a) and all(isinstance(a[k], list) for k in _LISTS if k in a) and isinstance(a.get("slots", {}), dict)):
        raise ValueError(f"@{verb}: a text holds one non-empty string, then/reply/failed/attach a list, slots an object")
    tpl = {"tpl", "slots"} <= a.keys()
    if not {"run": "cmd" in a or tpl, "fetch": "url" in a, "open": "app" in a, "ask": "text" in a or tpl, "close": True}[verb]:
        raise ValueError(f"@{verb} needs {KEYS[verb][0]}" + (" (or tpl and slots)" if verb in ("run", "ask") else ""))
    return Req(verb, a)
