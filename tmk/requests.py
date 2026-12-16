"""Request lines: how the OS asks the host for what it cannot do itself (docs/HOST-BOUNDARY.md). A line or a grown tool writes lines to the file /sys/req (`echo "@open calc" > /sys/req`); after the
line the cockpit serves each as the action it is, judged by the gate (`Cockpit._serve_requests`). Pure: the one parser. A request is one line, at most 8 to a line and 64 KiB each:
    "@" verb [" " (words | one JSON object)]    verb: run | fetch | open; words: @run CMD, @fetch URL [FILE], @open APP; the object (text after the verb starts with "{") has the keys of KEYS
An app's lines (`app=True`: what the `app` builtin of the lane writes, tmk/applane.py) add the verbs ask and close, the key `trigger` and the keys of APP_KEYS: a callback is [handler, [values]], `then` is [handler, place, [values]].
"""

from __future__ import annotations

import json
import re
from typing import NamedTuple

MAX_LINES, MAX_LINE = 8, 64 * 1024
WITH_MAX, WITH_TEXT = 8, 4096      # an app's open with: how many variables, and the longest text for one (a path)
KEYS = {"run": ("cmd", "tpl", "slots"), "fetch": ("url", "out"), "open": ("app",)}
APP_KEYS = {"run": ("tpl", "slots", "into", "failed", "then", "trigger"), "ask": ("tpl", "slots", "text", "into", "reply", "failed", "attach", "role", "trigger"), "fetch": ("url", "into", "reply", "failed", "trigger"),
            "open": ("app", "with", "trigger"), "close": ("trigger",)}      # (the keys of the lines the builtin writes, no more: an app's request is never a typed command or a file path; `trigger`: true, a trigger of the app made it, not the user's own click)
_WORDS = {"fetch": ("url", "out"), "open": ("app",), "close": (), "ask": ()}      # the words of a verb, in order (`@run` takes the rest of the line)
LINE = re.compile(r"@([a-z]+)(?:\s+(.*))?", re.DOTALL)
ROLE = re.compile(r"[a-z][a-z0-9_]{0,23}")      # a role's name (/etc/brains/roles)
BRAIN = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,62}")      # a brain's name: 63 is what the 64-byte name slot of the tool `pick` holds (a found one is `HOST-RECIPE`, up to about 50)


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def _call(v):      # a callback: [handler, [values]]
    return isinstance(v, list) and len(v) == 2 and _text(v[0]) and isinstance(v[1], list)


_SHAPE = {"slots": lambda v: isinstance(v, dict), "then": lambda v: isinstance(v, list) and len(v) == 3 and _text(v[0]) and _text(v[1]) and isinstance(v[2], list), "reply": _call, "failed": _call,
          "attach": lambda v: isinstance(v, list) and all(_text(x) for x in v), "role": lambda v: isinstance(v, str) and bool(ROLE.fullmatch(v)), "trigger": lambda v: v is True,
          "with": lambda v: isinstance(v, dict) and 0 < len(v) <= WITH_MAX and all(isinstance(k, str) and isinstance(x, str) and len(x) <= WITH_TEXT for k, x in v.items())}
_WHY = {"slots": "an object", "then": "[handler, place, [values]]", "reply": "[handler, [values]]", "failed": "[handler, [values]]", "attach": "a list of paths", "role": "a role name (a lowercase word)", "trigger": "true", "with": f"an object of up to {WITH_MAX} variables, each a text of at most {WITH_TEXT} characters"}


class Req(NamedTuple):
    verb: str
    args: dict


def parse(text, app=False) -> list[Req]:
    """The requests of the lines of `text` (blank lines are none). ValueError, `bad request line N: why`, refuses the whole batch."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if len(lines) > MAX_LINES:
        raise ValueError(f"bad request line {MAX_LINES + 1}: at most {MAX_LINES} request lines to a line")
    out = []
    for n, ln in enumerate(lines, 1):
        try:
            out.append(_one(ln, APP_KEYS if app else KEYS))
        except ValueError as e:
            raise ValueError(f"bad request line {n}: {e}") from None
    return out


def _one(ln, keys) -> Req:
    if len(ln.encode()) > MAX_LINE:
        raise ValueError(f"over {MAX_LINE // 1024} KiB")
    m = LINE.fullmatch(ln)
    if not m or m[1] not in keys:
        raise ValueError("a request is @" + "|".join(keys) + " and its words or one JSON object")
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
    if bad := next((k for k in a if k not in keys[verb]), None):
        raise ValueError(f"@{verb} has no key {bad!r}; it takes {', '.join(keys[verb]) or 'no key'}")
    if bad := next((k for k, v in a.items() if not _SHAPE.get(k, _text)(v)), None):
        raise ValueError(f"@{verb}: {bad} is {_WHY.get(bad, 'one non-empty string')}")
    if not {"run": "cmd" in a or {"tpl", "slots"} <= a.keys(), "ask": "text" in a or {"tpl", "slots"} <= a.keys(), "fetch": "url" in a, "open": "app" in a, "close": True}[verb]:
        raise ValueError(f"@{verb} needs {(keys[verb] or ('',))[0]}" + (" (or tpl and slots)" if verb in ("run", "ask") else ""))
    return Req(verb, a)
