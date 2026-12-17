"""UI apps as data: an app is a JSON definition (state, a view, event handlers, data bindings) that `Instance` makes live. No I/O, no clock of its own, no host name in it;
the host feeds data in and carries effects out. The handlers, the expressions ("=expr" strings) and the view are run by the kernel (the `app` builtin, in the lane: tmk/applane.py); this module checks
the definition's structure, keeps an app's state and trust and turns what the kernel printed into effects.

Definition (strict: an unknown key is an error, at most 64 KB):
  {"title": "=expr|text", "about"?, "icon"?, "window"?: {"w", "h"}, "key"?: "f2".."f9", "state"?: {var: json}, "data"?: {name: source},
   "tick"?: 250..3600000 ms, "on"?: {handler: {"args"?: [names], "do": [steps]}}, "keys"?: {key: [handler, literal args...]}, "view"?: [blocks], "face"?: "HTML", "line"?: {"into": text state var, "hint"?: text},
   "hosts"?: [at most 8 host names], "panel"?: "dock" | "top", "triggers"?: [at most 8: {"at": "open"} | {"every": "15m"} | {"when": "=expr"}, plus "on": handler, "with"?: [values]]}
Names are [a-z][a-z0-9_]{0,23} and may not be a function, `now`, `it`, `i` or `row`. A state value is plain JSON (at most 64 KB in all, always). A data
name holds the latest value of a source (see SOURCES; any value may be None) and is read at open and before every tick.
Steps (at most 50 per event, `if` nested 5 deep): {"set": {var: value|"=expr"}} (every value is computed from the state before the step) |
  {"if": "=expr", "then": [...], "else"?: [...]} | {"run": "cmd {name}", "into"?: var} (with into: a quiet read whose text comes back through
  `result` and the handler `ready`; without: a visible turn, and the steps behind it wait until it has run: a line that failed, was refused or was held skips them, and its
  `"failed"?: {"on": h, "with"?: [values]}` hears why, else the window shows it) | {"ask": "text {name}"} (a visible turn) | a request {"ask": "text {name}" or "=expr", "into"?: var,
  "reply"?: {"on": h, "with"?: [values]}, "failed"?: {"on": h, "with"?: [values]}, "attach"?: ["/path" or "=expr", at most 4]} (needs into or reply: a question of
  its own to a brain, with any number out at once; the text is up to 2,000 characters over several lines, a value in it keeps any character up to 8,192 and 32,000
  in all; the answer comes back through `reply` (`Instance.reply`: handler h takes the answer's text, then the `with` values as they were when the request
  was made), else `ready` as for run; a failure through `failed` (the reason, then its values), else as an error in the window; a new request with the same
  into replaces the one out) | {"open": app} or {"open": app, "with": {var: "text" or "=expr"}} (up to 8 variables of the opened app's state, each a text of at most 4,096 characters:
  the host sets only the ones the opened app declares as text, at the trust of this app, then its `when` triggers look; Desktop.give) | {"close": true}. `{name}` is a state variable or argument; in `run` a value with a space or a shell character (`; | < > &`, a quote, a backslash, `#`) is passed as one quoted word (`ui_schema.resolve_callback`).
  In `tick`, `start`, `resized`, a trigger's handler and a reply or failed handler only set, if, run with into and requests; in `ready` (which takes the variable's name,
  or nothing) only set, if and requests. No `ask` and no request in an app that binds host.* data or has a `line` (a visible line is in the next prompt, and host data or a typed line's output must not be there).
  `start` runs at open (else `tick` does). `resized` takes two values, `cols` and `rows`, the room of the window's body in characters (its width in columns and its
  height in text rows, what is left for blocks: no title bar, border or scroll bar); the frontend measures it and the host calls it after `start` when it has the size
  of a new window, and each time the size changes (`Instance.resized`: the same size twice is one call, a size is a whole number from 1 to 1,000). A trigger is {"at": "open"} (once, after start), {"every": "15m"} (text of a number and s, m or h, 5m to 24h; a late
  one is skipped) or {"when": "=expr"} (once each time it goes from false to true, looked at after every start, tick, event and reply); "on" names its handler,
  "with" gives the handler's values.
  A step that fails changes nothing: the error shows in the window.
Panel: `"panel": "dock"` or `"top"` (the place the page gives its frame: an edge, or across the top with the room it says) makes an app part of the desktop: it opens at start, cannot be closed or minimized, is in no list of windows and is drawn in no window (and not in the list of apps). The Dock is the
face of the shipped app `dock`, the top bar the face of `topbar`: its CSS and script draw the tiles (the page only holds the frame, tells it the windows and does what a click asks of them), its settings and its `tiles` are state, and the handlers `pin`, `unpin` and `move` are what a drag or a tile's menu calls. Only the shipped app that `PANELS` names for a kind can have it (tmk/uilayer.py `put_app`), and web text never makes one (tmk/desktop.py `_Win.panel`). A panel app runs from its shipped definition with no entry in ui.tmk, so nothing of it is in the history; an entry of the same name (the person's edit) is used instead.
Face: a web page for the desktop (tmk/face.py, tmk/web/face/bridge.js): one string of HTML, CSS and JS, drawn in a frame of the window under the CSP of an html card (no network). It
gets the state and the data by name, calls a handler of the app by name (`Instance.call`) and stores declared state (`Instance.set`); it is not a block, so `view` may be absent:
an app has a view, a face or both (the terminal draws the view and the desktop draws either; with none, one line says the app needs the desktop). Web text never shapes one (tmk/uilayer.py).
A brain reads a face as it reads blocks: /sys/ui/NAME/layout (each control, and what is cut, clipped or covered), screen, and `use` with {size WxH} | fits (`bridge.js` measures it; tmk/uifiles.py). It presses it too: `use` words [Label] and (field=value) click and fill the page's own controls (roadmap 3b: `_Using.press`, tmk/desktop.py).
Line: a face app may have `"line": {"into": VAR, "hint"?: TEXT}` (VAR a declared state variable that holds text): the desktop draws an input bar of the page's own at the foot of the window,
outside the face's frame, and a line typed there is run as a line of the main prompt (AGENTS.md rule 16; `Desktop.line`). Its output is appended to VAR (`Instance.line_out`: capped at LINE_MAX
characters, the oldest dropped) with the trust the line earned. The face never sends a line of that route; the page does, and only for what a person typed in its bar.
The bar is optional. An app may draw an input of its own in its face instead and send what is typed with an `ask` step ({"ask": "{text}"}, a visible turn): a person's own click or key in a window that
web text did not shape, at the window's trust (`Cockpit.app_event`, own act), so a brain answers and may build, change apps and run commands as for a typed line. Its answer shows in the Terminal, not in the page: an app that must show the output uses the bar (`into`).
Keys: one printable character ("7", "+", "/"), ctrl+x, or enter backspace delete tab space up down left right home end pageup pagedown.
View: a list of blocks of ui_schema (not html), any value may be an expression; "show": "=expr" hides a block, "span": 1..12 or an expression that gives such a whole number (else the app
  cannot draw its frame). A block {"type": "pane", "span"?, "show"?} is a marker, not a block that draws: the blocks after it, up to the next marker, are its column (those before the first
  marker are one full-width area). A marker whose "show" is false hides itself and its blocks, which are not evaluated; so the frame never holds a shut column, and a block's id is still its index
  in the view (the front ends place the columns: tmk/tui_windows.py, tmk/web/blocks.js). The trial tries only what is on screen at first, so a handler that only a shut column reaches is checked
  as one behind a block whose show is false is: by the definition (it exists, takes these values, the names are known), not run.
  {"each": "=list", "item": template} makes a list of the first 200 items (a tree's `items`: 1,000): the template sees `it` and `i`. A text value that is a number or None is shown as text or "-".
  Callbacks are {"on": handler, "with": [values]}: in a button or buttons item the values are computed with the frame; in a table's on_row, on_select and
  on_open they see `row` (the cells), `i`, `now` and `id` (the row's id, or None); in a form's submit the field values by name. A client names a block id
  and an item, row or key: never a command.
  A table: {"columns", "rows", "on_row"?, "activate"?: "click"|"double", "on_select"?, "on_open"?, "selected"?}. A row is a list of cells or {"id": number|text,
  "cells": [cells]}: the id is never drawn. on_row runs on a double-click, or on one click
  when "activate" is "click", in both frontends. on_select (one click, Space) and on_open (double-click, Enter) take its place and are refused beside on_row. "selected" is the
  id of the row to highlight (its index when every row is a plain list; None or no match: none; a list is an error). Both frontends send only the row's index, the
  frame's rev and what was done (`act`: "click", or "open" for a double-click or Enter): the id and the cells come from our copy of that frame.
  A tree: {"items", "selected"?, "on_click"?, "on_toggle"?}; an item is {"id": number|text, "label", "icon"?: a name of ui_schema.TREE_ICONS, "depth"?: 0..16 (0), "expanded"?: true|false}.
  An id is required, no two are alike, and one that is a whole number is at most ui_schema.MAX_SAFE (2^53 - 1: the page cannot tell larger ones apart); `expanded` true or false makes an item a parent (open or shut), none (or null) a leaf, and the app keeps the whole list: the host leaves out
  of the frame every item deeper than a shut parent, up to the next item that is not. At most 1,000 items, paid for in fuel as table rows are. A literal icon that is not in the table
  is refused here; one that an expression gives and is not in it draws none. "selected" is an id (one that is not in sight, or a list: none, or an error). on_click (a click or
  Enter on an item) and on_toggle (a click on its arrow, Right or Left) see `id`, `item` (the item, as the frame holds it) and `now`, never an index: hidden items would make one
  ambiguous. The frontends send the item's index in the frame, its rev and `act` ("click" or "toggle"); an act the block has no meaning for ("toggle" for a table, "open" for a
  tree or a button), a callback it has not, a toggle of a leaf, or an item that is not in that frame is ignored, and so is a
  toggle of an item that is open or shut another way now, or gone, than in the frame it was sent from (a second press before the new frame came). A card (a payload) cannot hold a tree.
A frame is {"title", "blocks" (each with "id": its place in the view), "keys", "error", "rev"}; the last 8 are kept and an event on an older one is ignored.
A table of a frame keeps rows as cell lists, and adds "ids" (one per row, None where it has none) when a row has an id and "selected" (an index) when one is.
A tree of a frame keeps the items in sight, each with its id, and "selected" (an index) when one is; its callbacks are {"on": handler} only.
The work of an event and of a frame is the app engine's, in the kernel (`app`, kernel/builtins/app.c, run by tmk/applane.py): its token limit bounds each, whatever a definition holds.

An Instance owns what the host must never read in one step and use in another: its `epoch` (it grows when the definition is replaced, the state started anew
or forgotten, or the instance closed) and its trust (the lower of the entry's, `web` when web text shaped the definition, and `low`, what the state has
touched; `low` goes up only when the state is fresh). Every Effect carries the epoch and the trust of the moment it was made, and what the host asked
for (readings, a quiet answer) comes back with the epoch it was asked for: anything of an older epoch is dropped, never applied with another trust."""

from __future__ import annotations

import contextlib
import copy
import json
import math
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from . import requests, ui_schema
from .security import Trust

DEF_MAX = STATE_MAX = 64 * 1024
DATA_NODES = 20_000
FRAME_MAX, EACH_MAX, STEPS_MAX, EFFECTS_MAX, FRAMES_KEPT, IF_DEPTH, TEXT_MAX = 256 * 1024, 200, 50, 8, 8, 5, 8192
NAME = re.compile(r"[a-z][a-z0-9_]{0,15}")
VAR = re.compile(r"[a-z][a-z0-9_]{0,23}")
KEY = re.compile(r"[!-~]|ctrl\+[a-z]|enter|backspace|delete|tab|space|up|down|left|right|home|end|pageup|pagedown")
TOP = {"title", "about", "icon", "window", "key", "state", "data", "tick", "on", "keys", "view", "face", "line", "hosts", "triggers", "panel"}
PANELS = {"dock": "dock", "topbar": "top"}      # the panel apps, shipped in packs/apps: app name -> its panel kind (`dock` draws the Dock at an edge, `topbar` the strip across the top). No other app may have a `panel`, and none may have a kind that is not its own (uilayer.put_app)
NEEDS_DESKTOP = "This app needs the desktop: open it at /desk/ in a browser."      # the one line of an app that has a face and no view, for a frontend that draws only blocks
ACTS = {"table": ("click", "open"), "tree": ("click", "toggle")}      # what can be done to a block (the others: click)
TREE_CALLS = ("on_click", "on_toggle")      # a tree's callbacks: they see the item that was acted on
CLOCKED = ("tick", "start", "resized")          # handlers of a clock (and of a size): they only read
SIZE_MAX = 1000      # the most columns or rows a frontend may say its window's body has
REQUEST_MAX, SLOTS_MAX, ATTACH_MAX, TRIGGERS_MAX = 2000, 32_000, 4, 8      # a request: its template, the values put in it, files; triggers of an app
MESSAGE_MAX = REQUEST_MAX + SLOTS_MAX      # the whole message of a request, which the brain service (tmk/brainservice.py) takes whole
PATH_MAX = 200      # characters of the path of a file a request attaches (the runtime's own bound): the service takes the same
LINE_MAX, HINT_MAX = 16_000, 80      # characters a window's line output keeps (the oldest go), and of its bar's hint
EVERY = re.compile(r"([1-9][0-9]{0,4})([smh])")
EVERY_MIN, EVERY_MAX = 300, 86_400          # seconds: 5m to 24h
WHERE = {"clock": "a clock handler (tick, start, resized)", "ready": "a ready handler", "called": "a handler that a trigger or a reply calls"}
_SLOT = ui_schema._SLOT      # the one pattern of a {slot}
_SAMPLE_NOW = 1_700_000_000.0
_TEXTY = ("text", "sub", "label", "name")
BIG = 1e15      # a number of a client or a source that is larger is a float: JSON numbers stay exact in the page
# The functions of the expression language, by name: what a name of a state variable may not be. The language is the kernel's (kernel/builtins/app.c, `ap_ft`); a test holds the two together.
FUNCTION_NAMES = frozenset(["abs", "floor", "ceil", "round", "clamp", "int", "num", "min", "max", "sum", "len", "str", "fmt", "bytes", "pct", "dur", "clock", "upper", "lower", "strip", "replace", "split", "join", "contains", "startswith", "slice", "pad", "push", "col", "sort", "filter", "toggle", "find", "get", "keys", "if_none", "json"])
RESERVED = {*FUNCTION_NAMES, "now", "it", "i", "row"}


class ExprError(ValueError):
    """A plain sentence that says what is wrong with a value or an expression."""


class Late(ExprError):
    """The app engine ran out of time or was not there: what that says of a definition depends on the machine, so nothing is reverted or refused for it by a host."""


def is_expr(value) -> bool:
    """A string value of a definition is an expression when it starts with "=" and has more characters ("=" alone is the text "=")."""
    return isinstance(value, str) and len(value) > 1 and value[0] == "="


def measure(value, limit, depth=12) -> int:
    """About how many bytes of JSON the value takes, counted up to `limit`: ExprError past it, or past `depth` levels, or for a value that is
    not plain JSON. Walks at most `limit` bytes of work even when a list holds the same list many times."""
    left = [limit]

    def walk(v, d):
        if d > depth:
            raise ExprError("a value is nested too deeply")
        if isinstance(v, str):
            left[0] -= len(v) + 2
        elif v is None or isinstance(v, (bool, int, float)):
            left[0] -= 8
        elif isinstance(v, (list, tuple)):
            left[0] -= 2 + len(v)
            for x in v:
                walk(x, d + 1)
                if left[0] < 0:
                    break
        elif isinstance(v, dict):
            left[0] -= 2
            for k, x in v.items():
                if not isinstance(k, str):
                    raise ExprError("a key is not text")
                left[0] -= len(k) + 4
                walk(x, d + 1)
                if left[0] < 0:
                    break
        else:
            raise ExprError("a value is not plain data")
        if left[0] < 0:
            raise ExprError(f"a value is over {limit} bytes")

    walk(value, 0)
    return limit - left[0]


class AppError(ValueError):
    """A definition that cannot run: one plain sentence that says where."""


@dataclass(frozen=True)
class Effect:
    """What the host must do for an app: run (a visible turn), read (a quiet line whose text goes to `into`), ask (a visible brain turn), request (a
    question of its own to a brain: the reply goes to `into` and to the handler of `reply`, a failure to the handler of `failed`; `attach` are files
    of tmk's file system), fetch (the kernel engine: a page, its url in `text`; answered as a request is, with no brain), open, close. `reply` and `failed` are None or (handler, (values...)), the values computed when the request was made.
    `epoch`, `trust` and `attended` (a click, row, form or key made it) are the instance's when it made the effect, not part of the comparison: the host
    judges the effect by them, and drops it when the epoch is gone. `failed` of a visible `run` is the handler that hears why the line did not run."""
    kind: str
    text: str = ""
    into: str = ""
    epoch: int = field(default=0, compare=False)
    trust: int = field(default=Trust.KEYBOARD, compare=False)
    attach: tuple = ()
    reply: tuple | None = None
    failed: tuple | None = None
    attended: bool = field(default=False, compare=False)
    role: str = ""      # a request's role (/etc/brains/roles); "" is `apps`
    then: Resume | None = field(default=None, compare=False, repr=False)      # a visible `run`: the steps of its handler behind it, which wait until the line has run (`Instance.resume`)
    given: tuple = ()      # an open with: ((variable, text), ...) for the opened app's state (`Instance.given`)


@dataclass
class Resume:
    """Where the steps behind a visible `run` go on (the handler, the place `PATH~STEPS` the kernel named, the values the handler had). `resume`
    posts it to the lane once; whoever asks again gets the same effects (`out`)."""
    name: str
    path: str
    args: list
    attended: bool
    out: list | None = field(default=None, compare=False, repr=False)


def every_seconds(text) -> int | None:
    """The seconds of an `every` such as "15m", "300s" or "1h" (5m to 24h), else None."""
    m = EVERY.fullmatch(text) if isinstance(text, str) else None
    seconds = int(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2]] if m else 0
    return seconds if EVERY_MIN <= seconds <= EVERY_MAX else None


# ---- the data sources an app may bind: the one list of names and shapes (tmk/sources.py reads them from the machine) ------------------

_G = 2 ** 30
SOURCES = {
    "host.cpu": {"total": 37.5, "cores": [12.0, 55.5, 81.0, 4.5], "load": [0.52, 0.48, 0.40], "freq": 3400.0, "name": "Sample CPU"},
    "host.mem": {"total": 16 * _G, "used": 6 * _G, "available": 9 * _G, "percent": 37.5, "swap_total": 2 * _G, "swap_used": _G // 4, "swap_percent": 12.5},
    "host.disk": {"total": 500 * _G, "used": 200 * _G, "percent": 40.0, "read": 1_200_000, "write": 350_000},
    "host.net": {"up": 12_000, "down": 480_000, "sent": 3_000_000_000, "received": 90_000_000_000},
    "host.procs": [[1, "systemd", 0.1, 12_000_000], [42, "tmk", 18.5, 900_000_000], [77, "firefox", 9.2, 2_500_000_000], [901, "bash", 0.0, 6_000_000]],
    "host.gpu": {"name": "Sample GPU", "percent": 22.0, "mem_used": 2 * _G, "mem_total": 24 * _G, "temp": 51.0, "power": 120.0},
    "host.info": {"name": "sample-host", "system": "Linux", "uptime": 93784},
    "tmk.telemetry": {"tok_s": 9500, "instructions": 3000, "tools": 12, "weights_mb": 410.0, "post": None, "refreshes": 1, "context_tokens": 4_200_000,
                      "busy": False, "notes": [], "engine_mb": 1900.0, "brain": "sample", "net": False, "reflexes": 3, "reflex_hits": 5,
                      "brain_calls": 7, "memories": 2, "sleep": "waiting", "idle": 12.5},
    "tmk.stats": {"turns": {"local": 12, "brain": 4, "other": 1, "local_pct": 75},
                  "series": [{"t": _SAMPLE_NOW - 60 * (5 - k), "turn": k, "label": "ls", "tokens": 1000 * (k + 1), "seconds": 0.5, "kind": "local",
                              "ok": True, "cancelled": False} for k in range(5)],
                  "tokens": 15000, "speed": [{"t": _SAMPLE_NOW - 60 * (5 - k), "tok_s": 9000 + 100 * k} for k in range(5)], "latency": [],
                  "brain_seconds": 2.1},
    # what the brains used (tmk/tokenuse.py, counted in `Gate.ask`), since tmk started; `recent` is the last 300 calls, oldest first
    "tmk.brains": {"calls": 5, "input": 21_000, "output": 2_400, "cost": 0.12,
                   "brains": [{"brain": "sample", "calls": 5, "input": 21_000, "output": 2_400, "cost": 0.12}],
                   "recent": [{"t": _SAMPLE_NOW - 60 * (5 - k), "brain": "sample", "input": 4000 + 100 * k, "output": 400 + 20 * k, "cost": 0.024} for k in range(5)]},
}


# The OS facts (tmk/cockpit.py `_fact_producers`, a test holds the two together): `tmk.NAME` reads the file /sys/NAME.json, as a line does. `"/PATH"` is the text of any file.
FACT_SOURCES = tuple(f"tmk.{n}" for n in ("apps", "brains", "calls", "changes", "engines", "evolution", "layers", "net", "requests", "scores", "security", "stats", "telemetry"))
PRIVATE_FACTS = {"calls": "the brain trace", "net": "the hosts the user allowed", "requests": "what the apps asked the brains"}      # an app that web text shaped is given none, a line only on the user's own act
# What the OS facts that the shipped panel apps draw (packs/apps: brains, layers, calls, dock) and `engines` (the next app) look like, for their tests and trials: not in SOURCES, so a brain is not told their shapes (it reads the file
# /sys/NAME.json for them). The other facts have none: an app of theirs is tried with no reading.
FACT_SAMPLES = {
    "tmk.engines": {"engines": [{"role": "live", "pid": 4242, "device": "cpu", "threads": 1, "tokens": 90_000_000, "busy_s": 12.5, "tok_s": 0, "busy": 0.0, "window_s": 5.0, "rss_mb": 1900.0},
                                {"role": "lane", "pid": 4243, "device": "cpu", "threads": 1, "tokens": 600_000_000, "busy_s": 31.0, "tok_s": 9_000_000, "busy": 0.2, "window_s": 5.0, "rss_mb": 1700.0}],
                    "apps": [{"name": "sysmon", "tokens": 120_000_000, "tok_s": 9_000_000, "open": True}]},
    "tmk.scores": {"scores": [{"task": "build", "brain": "sample", "tries": 4, "passes": 3, "corrected": 0, "down": 0, "avg_seconds": 2.0},
                              {"task": "ask", "brain": "other", "tries": 2, "passes": 0, "corrected": 2, "down": 1, "avg_seconds": 0.5}],
                   "settings": [{"brain": "sample", "model": "default", "effort": "default"}],
                   "talks": [{"brain": "sample", "questions": 3, "tokens": 1200, "limit": 200_000, "web": False, "summary": False}]},
    "tmk.apps": [{"name": "calc", "title": "Calculator", "about": "", "icon": "calc", "key": "f9", "installed": True, "open": False, "by": "host", "web": False},
                 {"name": "sysmon", "title": "System monitor", "about": "", "icon": "", "key": None, "installed": False, "open": False, "by": "host", "web": False}],
    "tmk.layers": [{"name": "user-fs", "type": "user", "summary": "Your files.", "explain": "user-fs: user-fs.tmk, user layer\nYour files."},
                   {"name": "packs/notes", "type": "pack", "summary": "A pack of notes.", "explain": "packs/notes: notes.tmk, pack layer\nA pack of notes."}],
    "tmk.calls": [{"id": 1, "turn": 1, "label": "turn", "brain": "sample", "started": _SAMPLE_NOW - 30, "asked": "list my files", "sent": 900, "status": "ok", "seconds": 1.5,
                   "thinking": "", "text": "", "usage": "", "error": "", "say": "Here they are.", "actions": [["run", "ls"]], "actions_more": 0, "parsed": True,
                   "steps": [["ok", "ls", "3 files"]], "steps_cut": 0},
                  {"id": 2, "turn": 2, "label": "app", "brain": "other", "started": _SAMPLE_NOW - 2, "asked": "what is new", "sent": 400, "status": "running", "seconds": 0.0,
                   "thinking": "Looking at the files.", "text": "{\"say\": \"Wait", "usage": "", "error": "", "say": "", "actions": [], "actions_more": 0, "parsed": False,
                   "steps": [], "steps_cut": 0}],
}


def sample(source):
    """What an app that binds `source` is tried with: the sample of SOURCES or FACT_SAMPLES, None for a source with neither."""
    return SOURCES.get(source, FACT_SAMPLES.get(source))


PATH_SOURCE = re.compile(r"/[^\x00-\x1f\x7f]{1,199}")


def _jtype(v):
    return "null" if v is None else "bool" if isinstance(v, bool) else "number" if isinstance(v, (int, float)) else "text" if isinstance(v, str) else \
        "list" if isinstance(v, list) else "object"


def _kept(old, start):
    """`start` (the definition's state) with each variable that `old` holds under the same JSON type taken from `old`: the rule of a hot reload and of a
    state read back from its files. The rest, and a variable the definition does not have, start anew or are dropped."""
    return {k: old[k] if k in old and _jtype(old[k]) == _jtype(v) else copy.deepcopy(v) for k, v in start.items()}


_LONE = re.compile("[\ud800-\udfff]")


def state_text(default, value) -> str:
    """The file of a state variable, by the type its definition declares (`default`, its value in the definition): text as it is, any other type as JSON (a number
    as its digits, a bool as true or false, a letter as itself, not as an escape: `:forget` and `grep` read the words), each ending in a line end, so `cat` and `echo` work
    on it. A value of another type than the declared one is saved as the default, as a hot reload would start it anew."""
    if _jtype(value) != _jtype(default):
        value = default
    if isinstance(value, str):
        return _LONE.sub("\ufffd", _cleaned_all(value)) + "\n"      # (a kernel file holds no other control characters, and a lone surrogate has no UTF-8: it is the cockpit's U+FFFD)
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
        text.encode()
    except UnicodeEncodeError:      # a lone surrogate has no UTF-8: its escape does
        text = json.dumps(value, allow_nan=False)
    except ValueError:
        text = json.dumps(default)
    return text + "\n"


def state_value(default, text):
    """The value a file's text gives a variable whose definition says `default`: `state_text` read back (one line end of text goes; any whitespace round a
    number, a bool or JSON). A value of another type than the declared one is `_kept`'s to drop, and ValueError (or RecursionError) says the text is no JSON."""
    return text.removesuffix("\n") if isinstance(default, str) else json.loads(text, parse_constant=int)      # (int("NaN") refuses NaN and Infinity, which are no numbers here)


def _host(defn) -> set:
    """What makes an app one that may not ask a brain: the host.* sources it binds, and `line` (what a person's typed line read lands in its state)."""
    return {s for s in bindings(defn).values() if s.startswith("host.")} | ({"line"} if isinstance(defn, dict) and "line" in defn else set())


def bindings(defn) -> dict:
    """name -> source (such as "host.cpu") of the data an app binds."""
    data = defn.get("data") if isinstance(defn, dict) else None
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


# ---- the definition ----------------------------------------------------------------------------------------------------------------

def _fail(where, why):
    raise AppError(f"{where}: {why}")


def _only(d, allowed, where, required=()):
    if not isinstance(d, dict):
        _fail(where, "must be an object")
    for k in d:
        if k not in allowed:
            _fail(where, f"unknown key {k!r}")
    for k in required:
        if k not in d:
            _fail(where, f"needs {k!r}")


def _var(n, where):
    if not isinstance(n, str) or not VAR.fullmatch(n) or n in RESERVED:
        _fail(where, f"{n!r} is not a usable name (a-z, 0-9 and _, at most 24 characters, not a function or now, it, i, row)")


class _Check:
    def __init__(self, d):
        self.d = d
        self.state, self.data, self.on = d.get("state", {}), d.get("data", {}), d.get("on", {})
        self.names = {*self.state, *self.data, "now"}
        self.host = bool(_host(d))      # host data, or a typed line's output in the state: neither may reach a brain or a visible line of the app's own accord
        self.into = set()
        self.exprs = []      # [expression, [names it may use], where] of each, in the order found: the lane checks them all in one event (`lane_check`)

    def expr(self, v, names, where):
        if is_expr(v):
            self.exprs.append((v, sorted(names), where))

    def value(self, v, names, where):
        """A value of a set step or a callback: an expression or plain JSON."""
        if is_expr(v):
            return self.expr(v, names, where)
        try:
            measure(v, STATE_MAX)
        except ExprError as e:
            _fail(where, str(e))

    def template(self, tpl, names, where):
        if not (isinstance(tpl, str) and tpl.strip() and "\n" not in tpl and len(tpl) <= 500):
            _fail(where, "must be one non-empty line of at most 500 characters")
        for slot in ui_schema.slots(tpl):
            if slot not in names:
                _fail(where, f"{{{slot}}} is not a state variable or argument")

    def message(self, tpl, names, where):
        """The message of a request: an expression, or text of up to REQUEST_MAX characters (lines too) with {slots}."""
        if is_expr(tpl):
            return self.expr(tpl, names, where)
        if not (isinstance(tpl, str) and tpl.strip() and len(tpl) <= REQUEST_MAX):
            _fail(where, f"must be text of 1 to {REQUEST_MAX} characters, or an expression")
        for slot in ui_schema.slots(tpl):
            if slot not in names:
                _fail(where, f"{{{slot}}} is not a state variable or argument")

    def url(self, v, names, where):
        """The url of a fetch: an expression, or the whole text of it (no {slot}: build it with an expression)."""
        if is_expr(v):
            return self.expr(v, names, where)
        if not (isinstance(v, str) and v.strip() and len(v) <= REQUEST_MAX and "\n" not in v):
            _fail(where, f"must be one line of 1 to {REQUEST_MAX} characters, or an expression")
        if ui_schema.slots(v):
            _fail(where, "has a {slot}, which a url does not fill: build it with an expression (='https://host/' + name)")

    def attach(self, paths, names, where):
        if not isinstance(paths, list) or len(paths) > ATTACH_MAX:
            _fail(where, f"must be a list of at most {ATTACH_MAX} paths")
        for n, p in enumerate(paths):
            if is_expr(p):
                self.expr(p, names, f"{where}[{n}]")
            elif not (isinstance(p, str) and p.startswith("/") and len(p) <= PATH_MAX):
                _fail(f"{where}[{n}]", "must be a full path of tmk's file system (it starts with /) or an expression")

    def steps(self, steps, names, where, mode, depth, count):
        if not isinstance(steps, list):
            _fail(where, "must be a list of steps")
        for n, s in enumerate(steps):
            w = f"{where}[{n}]"
            count[0] += 1
            if count[0] > STEPS_MAX:
                _fail(where, f"at most {STEPS_MAX} steps in a handler")
            if not isinstance(s, dict) or not s:
                _fail(w, "a step is an object")
            kind = next((k for k in ("set", "if", "run", "ask", "fetch", "open", "close") if k in s), None)
            if kind is None:
                _fail(w, "a step is set, if, run, ask, fetch, open or close")
            _only(s, {"if": {"if", "then", "else"}, "run": {"run", "into", "failed"}, "ask": {"ask", "into", "reply", "failed", "attach", "role"}, "fetch": {"fetch", "into", "reply", "failed"}, "open": {"open", "with"}}.get(kind, {kind}), w)
            request = kind in ("ask", "fetch") and ("into" in s or "reply" in s)      # else a visible turn of the user's
            if kind == "fetch" and not request:
                _fail(w, "fetch needs into or reply: where the page goes")
            if kind == "ask" and not request and ("failed" in s or "attach" in s or "role" in s):
                _fail(w, "failed, attach and role go with a request: add into or reply")
            if "role" in s and not (isinstance(s["role"], str) and requests.ROLE.fullmatch(s["role"])):
                _fail(w, "role is a role name: a lowercase word of /etc/brains/roles")
            if kind == "run" and "failed" in s and "into" in s:
                _fail(w, "failed goes with a visible line (a quiet read has none: its text comes back through ready)")
            if mode != "full" and not (kind in ("set", "if") or request or kind == "run" and "into" in s and mode != "ready"):
                _fail(w, f"{kind}{' without into' if kind == 'run' else ' without into or reply' if kind == 'ask' else ''} is not allowed in {WHERE[mode]}")
            if kind == "set":
                if not isinstance(s["set"], dict) or not s["set"]:
                    _fail(w, "set needs an object of variables")
                for var, v in s["set"].items():
                    if var not in self.state:
                        _fail(w, f"{var!r} is not a state variable")
                    self.value(v, names, f"{w}.set.{var}")
            elif kind == "if":
                self.expr(s["if"], names, f"{w}.if")
                if not is_expr(s["if"]):
                    _fail(w, "if needs an expression")
                if depth >= IF_DEPTH:
                    _fail(w, f"if is nested at most {IF_DEPTH} deep")
                for part in ("then", "else"):
                    if part in s or part == "then":
                        self.steps(s.get(part), names, f"{w}.{part}", mode, depth + 1, count)
            elif kind in ("run", "ask", "fetch"):
                if self.host and (kind != "run" or "into" not in s):     # a visible line is in the next prompt: host data must never be; nor may it leave in a request or a url
                    _fail(w, f"an app that binds host data or has a line cannot {'ask a brain' if kind == 'ask' else 'fetch' if kind == 'fetch' else 'run a visible line (only a quiet read, with into)'}")
                (self.url if kind == "fetch" else self.message if request else self.template)(s[kind], names, f"{w}.{kind}")
                if "into" in s:
                    if not isinstance(s["into"], str) or s["into"] not in self.state:
                        _fail(w, f"into: {s['into']!r} is not a state variable")
                    self.into.add(s["into"])
                if request:
                    if kind == "ask":
                        self.attach(s.get("attach", []), names, f"{w}.attach")
                    for k in ("reply", "failed"):
                        if k in s:
                            self.callback(s[k], names, f"{w}.{k}", 1)
                elif "failed" in s:
                    self.callback(s["failed"], names, f"{w}.failed", 1)
            elif kind == "open":
                if not isinstance(s["open"], str) or not NAME.fullmatch(s["open"]):
                    _fail(w, "open needs an app name")
                if "with" in s:      # the text for variables of the opened app's state: which ones it has is for the host to say when it opens
                    given = s["with"]
                    if not isinstance(given, dict) or not 0 < len(given) <= requests.WITH_MAX:
                        _fail(w, f"with is an object of 1 to {requests.WITH_MAX} variables of the opened app, each a text or an expression")
                    for var, v in given.items():
                        if not VAR.fullmatch(var):
                            _fail(w, f"with: {var!r} is not a variable name")
                        self.value(v, names, f"{w}.with.{var}")
                        if not (isinstance(v, str) or is_expr(v)):
                            _fail(w, f"with.{var}: a text or an expression (a number or a list is not text)")
            elif s["close"] is not True:
                _fail(w, "close is true")

    def callback(self, cb, with_names, where, extra=0):
        """`extra`: values the host gives before those of 'with' (the text of a reply)."""
        _only(cb, {"on", "with"}, where, ("on",))
        h = self.on.get(cb["on"]) if isinstance(cb["on"], str) else None
        if h is None:
            _fail(where, f"no handler {cb['on']!r}")
        w, took = cb.get("with", []), len(h.get("args", []))
        if not isinstance(w, list) or len(w) + extra != took:
            _fail(where, f"handler {cb['on']!r} takes {took} values in 'with'" if not extra else
                  f"handler {cb['on']!r} takes {took} values, and a reply gives its text first, then the values of 'with'")
        for n, v in enumerate(w):
            if is_expr(v):
                self.expr(v, with_names, f"{where}.with[{n}]")
            elif not (v is None or isinstance(v, (bool, int, float, str))):
                _fail(where, "a 'with' value is a number, text, true, false or null")

    def walk(self, v, names, where, fields):
        if isinstance(v, str):
            return self.expr(v, names, where)
        if isinstance(v, list):
            for n, x in enumerate(v):
                self.walk(x, names, f"{where}[{n}]", fields)
        elif isinstance(v, dict):
            if "each" in v:
                _only(v, {"each", "item"}, where, ("each", "item"))
                self.expr(v["each"], names, f"{where}.each")
                if not is_expr(v["each"]):
                    _fail(where, "each needs an expression")
                return self.walk(v["item"], names | {"it", "i"}, f"{where}.item", fields)
            for k, x in v.items():
                if k in ("on_click", "on_row", "on_select", "on_open", "submit"):
                    self.callback(x, names if k == "on_click" else {*fields, "now"} if k == "submit" else {"row", "i", "now", "id"}, f"{where}.{k}")
                else:
                    self.walk(x, names, f"{where}.{k}", fields)

    def called(self):
        """The handlers that a trigger, a reply or a failed calls: they may do no more than a trigger may. (Looks only: what is wrong is said later.)"""
        return called_by_the_system(self.d)

    def handlers(self):
        if not isinstance(self.on, dict):
            _fail("on", "must be an object")
        for name, h in self.on.items():
            w = f"on.{name}"
            if not isinstance(name, str) or not VAR.fullmatch(name):
                _fail("on", f"{name!r} is not a usable handler name")
            _only(h, {"args", "do"}, w, ("do",))
            args = h.get("args", [])
            if not isinstance(args, list) or len(args) > 8 or len(set(map(str, args))) != len(args):
                _fail(w, "args is a list of at most 8 different names")
            for a in args:
                _var(a, f"{w}.args")
                if a in self.names:
                    _fail(w, f"argument {a!r} is also a state variable or data name")
            if name == "tick" and args or name == "ready" and len(args) > 1 or name == "resized" and len(args) != 2:
                _fail(w, "tick takes no arguments, ready at most one and resized two (cols, rows)")
        called = self.called()      # (all the headers are right before a step looks at a handler's arguments)
        for name, h in self.on.items():
            mode = "clock" if name in CLOCKED else "ready" if name == "ready" else "called" if name in called else "full"
            self.steps(h["do"], {*self.names, *h.get("args", [])}, f"on.{name}.do", mode, 0, [0])

    def triggers(self):
        triggers = self.d.get("triggers", [])
        if not isinstance(triggers, list) or len(triggers) > TRIGGERS_MAX:
            _fail("triggers", f"must be a list of at most {TRIGGERS_MAX} triggers")
        for n, t in enumerate(triggers):
            w = f"triggers[{n}]"
            kind = next((k for k in ("at", "every", "when") if isinstance(t, dict) and k in t), None)
            if kind is None:
                _fail(w, 'is {"at": "open", "on": handler}, {"every": "15m", "on": handler} or {"when": "=expression", "on": handler}')
            _only(t, {kind, "on", "with"}, w, (kind, "on"))
            if kind == "at" and t["at"] != "open":
                _fail(w, 'at is "open"')
            if kind == "every" and every_seconds(t["every"]) is None:
                _fail(w, 'every is text such as "15m", "300s" or "1h", from 5m to 24h')
            if kind == "when":
                if not is_expr(t["when"]):
                    _fail(w, "when needs an expression")
                self.expr(t["when"], self.names, f"{w}.when")
            self.callback({k: t[k] for k in ("on", "with") if k in t}, self.names, w)

    def hosts(self):
        """The hosts an app may fetch from, as plain names written the way a fetch compares them."""
        if "hosts" not in self.d:
            return
        # (not at the top: netaccess imports the gate, which imports the actions, which import this module)
        from .netaccess import MAX_APP_HOSTS, clean_host
        hosts = self.d["hosts"]
        if not isinstance(hosts, list) or len(hosts) > MAX_APP_HOSTS:
            _fail("hosts", f"must be a list of at most {MAX_APP_HOSTS} host names")
        for n, h in enumerate(hosts):
            name, why = clean_host(h)
            if why or name != h:
                _fail(f"hosts[{n}]", f"{str(h)[:60]!r}: {why or f'write the name as {name}'}")

    def view(self):
        view = self.d["view"]
        if not isinstance(view, list) or not 1 <= len(view) <= ui_schema.MAX_BLOCKS:
            _fail("view", f"must be a list of 1 to {ui_schema.MAX_BLOCKS} blocks" + (" (an app with only a face has no view key at all: leave it out)" if "face" in self.d else ""))
        for i, b in enumerate(view):
            w = f"view[{i}]"
            t = b.get("type") if isinstance(b, dict) else None
            if not isinstance(t, str) or t not in ui_schema.BLOCK_KEYS or t == "html":
                _fail(w, f"type must be one of {', '.join(k for k in ui_schema.BLOCK_KEYS if k != 'html')}")
            if "height" in b and t not in ("table", "tree", "chart"):
                _fail(w, 'height is for a table or tree ("fill") or a chart (s, m, l)')
            if t in ("table", "tree") and "height" in b and not is_expr(b["height"]) and b["height"] not in (None, "fill"):
                _fail(w, 'height is "fill", or an expression that gives "fill" or none')
            _only(b, ui_schema.BLOCK_KEYS[t] | {"type", "show", "span"}, w, ("items",) if t == "tree" else ())
            if "show" in b:
                self.expr(b["show"], self.names, f"{w}.show")
            if "span" in b and not (is_expr(b["span"]) or isinstance(b["span"], int) and not isinstance(b["span"], bool) and 1 <= b["span"] <= 12):
                _fail(w, "span is a whole number from 1 to 12, or an expression that gives one")
            fields = set()
            if t == "table":
                self.table(b, w)
            if t == "tree":
                self.tree(b, w)
            if t == "form":
                fs = b.get("fields")
                names = [f.get("name") for f in fs if isinstance(f, dict)] if isinstance(fs, list) else []
                for n in names:
                    _var(n, f"{w}.fields")      # before the set: an unhashable name would be a TypeError, not a sentence
                fields = set(names)
            self.walk({k: x for k, x in b.items() if k not in ("type", "show") + (TREE_CALLS if t == "tree" else ())}, self.names, w, fields)

    def tree(self, b, w):
        """A tree's callbacks (they see `id`, `item` and `now`, not the state: the values are computed when the item is acted on) and the items written out in `items`
        (or as the `item` of an `each`): their keys, a literal icon, depth and expanded."""
        for k in TREE_CALLS:
            if k in b:
                self.callback(b[k], {"id", "item", "now"}, f"{w}.{k}")
        items = b["items"]
        each = isinstance(items, dict) and "each" in items
        if not (is_expr(items) or each or isinstance(items, list) and len(items) <= ui_schema.MAX_ROWS):
            _fail(w, f"items is a list of at most {ui_schema.MAX_ROWS}, or an expression")
        for where, it in [(f"{w}.items.item", items.get("item"))] if each else [(f"{w}.items[{n}]", it) for n, it in enumerate(items if isinstance(items, list) else [])]:
            if isinstance(it, dict) and "each" not in it:      # (an each makes a list: here an item)
                _only(it, ui_schema.TREE_ITEM, where, ("id", "label"))
                if fault := ui_schema.tree_item_fault(it, skip=is_expr):
                    _fail(where, f"{fault[0]} is {fault[1]}")

    def table(self, b, w):
        """The combinations of a table's callbacks and `activate`, and the row objects written out in `rows` (or as the `item` of an `each`)."""
        try:
            ui_schema.table_keys(b, w)
        except ui_schema.UIError as e:
            raise AppError(str(e)) from None
        rows = b.get("rows")
        each = isinstance(rows, dict) and "each" in rows
        for where, r in [(f"{w}.rows.item", rows.get("item"))] if each else [(f"{w}.rows[{n}]", r) for n, r in enumerate(rows if isinstance(rows, list) else [])]:
            if isinstance(r, dict) and "each" not in r:      # (an each makes a list: here a row of cells)
                _only(r, {"id", "cells"}, where, ("id", "cells"))
                if not (is_expr(r["id"]) or isinstance(r["id"], (str, int, float, bool))):
                    _fail(where, "id is a number or text")
                if not (isinstance(r["cells"], list) or is_expr(r["cells"]) or isinstance(r["cells"], dict) and "each" in r["cells"]):
                    _fail(where, "cells is a list")

    def keys(self):
        keys = self.d.get("keys", {})
        if not isinstance(keys, dict) or len(keys) > 64:
            _fail("keys", "must be an object of at most 64 keys")
        for k, call in keys.items():
            w = f"keys.{k}"
            if not isinstance(k, str) or not KEY.fullmatch(k):
                _fail("keys", f"{k!r} is not a key name")
            h = self.on.get(call[0]) if isinstance(call, list) and call and isinstance(call[0], str) else None
            if h is None:
                _fail(w, "must be [handler, literal values...] of a handler of the app")
            if len(call) - 1 != len(h.get("args", [])) or not all(v is None or isinstance(v, (bool, int, float, str)) for v in call[1:]):
                _fail(w, f"handler {call[0]!r} takes {len(h.get('args', []))} plain values")


def called_by_the_system(defn, triggers=True) -> set:
    """The handlers that a trigger (unless `triggers` is False), a reply or a failed calls (looks only: the definition may not be checked yet)."""
    found = set()

    def walk(steps):
        for s in steps if isinstance(steps, list) else ():
            if isinstance(s, dict):
                found.update(cb["on"] for cb in (s.get("reply"), s.get("failed")) if isinstance(cb, dict) and isinstance(cb.get("on"), str))
                walk(s.get("then"))
                walk(s.get("else"))
    on = defn.get("on")
    for h in on.values() if isinstance(on, dict) else ():
        walk(h.get("do") if isinstance(h, dict) else None)
    named = defn.get("triggers")
    found |= {t["on"] for t in named if isinstance(t, dict) and isinstance(t.get("on"), str)} if triggers and isinstance(named, list) else set()
    return found


def system_handlers(defn) -> set:
    """The handlers that only the app's own machinery calls, never a face: the clock's, ready and every reply's or failed's (a face could forge the text of an answer). A trigger's is a face's too."""
    return {*CLOCKED, "ready"} | called_by_the_system(defn, False)


def _check_line(defn):
    """`line`: {"into": a declared state variable that holds text, "hint"?: text}, for a face (the page draws the bar; there is none for blocks)."""
    line = defn["line"]
    _only(line, {"into", "hint"}, "line", ("into",))
    if "face" not in defn:
        _fail("line", "needs a 'face': the desktop draws the input bar of a window with one")
    into = line["into"]
    if not isinstance(into, str) or not isinstance(defn.get("state", {}).get(into), str):
        _fail("line", "'into' must be a state variable that holds text (give it \"\" in state)")
    hint = line.get("hint", "")
    if not (isinstance(hint, str) and len(hint) <= HINT_MAX and hint.isprintable()):
        _fail("line", f"'hint' must be one line of at most {HINT_MAX} characters")


def validate_app(defn, expressions=True) -> dict:
    """The definition unchanged, or AppError with one plain sentence that says where. Every expression is checked by the app engine (`lane_check`: it must be running, else the app
    is refused); `expressions=False` checks the structure only, for a definition that was checked when it was installed (the layer's re-read of its document, which the engine may not be up for)."""
    _only(defn, TOP, "definition", ("title",))
    if "view" not in defn and "face" not in defn:
        _fail("definition", "needs 'view' (a list of blocks) or 'face' (a web page: HTML, CSS and JS in one string)")
    if "face" in defn and not (isinstance(defn["face"], str) and defn["face"].strip()):
        _fail("face", "must be text: the HTML, CSS and JS of the page")
    try:
        measure(defn, DEF_MAX, depth=24)
        json.dumps(defn, allow_nan=False)
    except ExprError as e:
        raise AppError(f"definition: {e}") from None
    except ValueError:
        raise AppError("definition: is not plain JSON") from None
    t = defn["title"]
    if not isinstance(t, str) or not (is_expr(t) or 0 < len(t) <= 80):
        _fail("title", "must be 1 to 80 characters or an expression")
    for k, limit in (("about", 200), ("icon", 16)):
        if k in defn and not (isinstance(defn[k], str) and len(defn[k]) <= limit and (k == "about" or re.fullmatch(r"[a-z0-9_-]*", defn[k]))):
            _fail(k, f"must be text of at most {limit} characters" + (" (a-z, 0-9, - and _)" if k == "icon" else ""))
    if "window" in defn:
        w = defn["window"]
        _only(w, {"w", "h"}, "window", ("w", "h"))
        if not all(isinstance(v, int) and not isinstance(v, bool) and 160 <= v <= 4000 for v in w.values()):
            _fail("window", "w and h are whole numbers from 160 to 4000")
    if "key" in defn and not (isinstance(defn["key"], str) and re.fullmatch(r"f[2-9]", defn["key"])):
        _fail("key", "must be f2 to f9")
    if "panel" in defn and defn["panel"] not in PANELS.values():
        _fail("panel", f"must be {' or '.join(map(repr, PANELS.values()))}")
    if not isinstance(defn.get("state", {}), dict) or not isinstance(defn.get("data", {}), dict):
        _fail("state", "state and data are objects")
    for n in defn.get("state", {}):
        _var(n, "state")
    for n, src in defn.get("data", {}).items():
        _var(n, "data")
        if n in defn.get("state", {}):
            _fail("data", f"{n!r} is also a state variable")
        if not isinstance(src, str) or not (src in SOURCES or src in FACT_SOURCES or PATH_SOURCE.fullmatch(src)):
            _fail("data", f"{n!r}: unknown source {src!r}; the sources are {', '.join([*SOURCES, *FACT_SOURCES])}, or the path of a file such as \"/etc/style/theme\"")
    if "tick" in defn and not (isinstance(defn["tick"], int) and not isinstance(defn["tick"], bool) and 250 <= defn["tick"] <= 3_600_000):
        _fail("tick", "must be a number of milliseconds from 250 to 3600000")
    if "line" in defn:
        _check_line(defn)
    c = _Check(defn)
    c.expr(t, c.names, "title")
    c.handlers()
    c.triggers()
    c.hosts()
    c.keys()
    if "view" in defn:
        c.view()
    if expressions:
        lane_check(c.exprs)
    return defn


# What one `check` event carries at most (the engine's tokens and memory for an event are bounded: `applane.LIMIT`). Measured on the lane: an expression costs about 11,000 tokens
# and 25 to 30 more for each character of it times each name it may use (a name is looked up in the list), a group of names its bytes in memory (past about 60 KB an event is refused).
CHECK_BYTES = 16_000       # bytes of the expressions and of the names, as the event is sent
CHECK_UNITS = 300_000      # the cost of an event in units of about 30 tokens: 400 for an expression, and its characters times (its names + 1): about 9M of the 24M tokens


def _check_events(exprs):
    """[(first index, the event's list)] for `exprs` ([expression, names, where]): the list is [[names, [expression, ...]], ...], the names told once for a run of expressions that may use the same ones."""
    events, cur, size, units, first = [], [], 0, 0, 0
    for n, (e, names, _) in enumerate(exprs):
        grown = len(json.dumps(e)) + 2 + (0 if cur and cur[-1][0] == names else len(json.dumps(names)))      # (as sent: a non-ASCII character is 6 bytes)
        cost = 400 + len(e) * (len(names) + 1)
        if cur and (size + grown > CHECK_BYTES or units + cost > CHECK_UNITS):
            events.append((first, cur))
            cur, size, units, first = [], 0, 0, n
            grown = len(json.dumps(e)) + 2 + len(json.dumps(names))
        if cur and cur[-1][0] == names:
            cur[-1][1].append(e)
        else:
            cur.append([names, [e]])
        size, units = size + grown, units + cost
    if cur:
        events.append((first, cur))
    return events


def lane_check(exprs):
    """AppError for the first of `exprs` ([expression, names, where]) that is not an expression of the language or uses a name that is not in its `names`: the lane's `check` event reads
    them and computes nothing, as many at a time as one event holds (`_check_events`), so a definition of any size up to DEF_MAX is checked. An install needs the engine up: with it down the app is refused."""
    if not exprs:
        return
    # (not at the top: the lane's engine is the runtime, which imports the actions, which import this module)
    from . import applane
    for first, groups in _check_events(exprs):
        try:
            out = applane.lane().run(applane.snapshot("check", "check", {}, {}, {}, 0.0, 0, check=groups))
        except applane.LaneError as e:
            raise AppError(str(e)) from None
        if out.error:
            n, _, why = out.error.partition(": ")
            at = first + int(n) if n.isdigit() else len(exprs)
            _fail(exprs[at][2] if at < len(exprs) else "definition", why or out.error)


# ---- a running app -----------------------------------------------------------------------------------------------------------------

def _clean(v, left, d=0):
    """Data from a source as plain JSON: no NaN, no tuple, no huge int, nothing deeper than 8 levels or past 20,000 values in all (`left`), text cut."""
    left[0] -= 1
    if left[0] < 0:
        return None
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, str):
        return v[:TEXT_MAX]
    if isinstance(v, int):
        return float(v) if abs(v) > BIG else v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if d < 8 and isinstance(v, (list, tuple)):
        return [_clean(x, left, d + 1) for x in v[:1000]]
    if d < 8 and isinstance(v, dict):
        return {k: _clean(x, left, d + 1) for k, x in list(v.items())[:200] if isinstance(k, str)}
    return None


def _rows(out):
    """A rendered table as a frame carries it: `rows` as cell lists, `ids` beside them when a row has an id (None for one that has none), `selected` as the
    index of the first row whose id (its position when every row is a plain list) is the value of `selected` (a bool never equals a number), and no key when none is.
    A row object that is not {"id", "cells"} or a `selected` that is a list is a UIError: the frame is not drawn, and a trial reports it."""
    rows, sel = out["rows"], out.pop("selected", None)
    ids, cells, objects = [], [], False
    for n, r in enumerate(rows):
        if isinstance(r, dict):
            objects = True
            if set(r) != {"id", "cells"} or not isinstance(r["cells"], list) or isinstance(r["id"], (list, dict)):
                raise ui_schema.UIError(f'row {n} of a table is a list of cells or {{"id": number or text, "cells": [cells]}}')
            r, i = r["cells"], r["id"]
        else:
            i = None
        ids.append(i)
        cells.append(r)
    out["rows"] = cells
    if any(i is not None for i in ids):
        out["ids"] = ids
    if isinstance(sel, (list, dict)):
        raise ui_schema.UIError("selected is the id of a row or its position, not a list or an object")
    if sel is not None:
        keys = ids if objects else range(len(cells))
        at = next((n for n, k in enumerate(keys) if k == sel and isinstance(k, bool) == isinstance(sel, bool)), None)
        if at is not None:
            out["selected"] = at


def _number_text(x) -> str:
    """How a scalar reads as text: a bool as true or false, 3.0 as 3, 0.30000000000000004 as 0.3."""
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, float):
        return str(int(x)) if x.is_integer() and abs(x) < BIG else f"{x:.15g}"
    return str(x)


def _text(v):
    """A value where text belongs: text as it is, None as "-", a number or a bool as its text; a list or an object is left as it is (the frame is refused)."""
    return v if isinstance(v, (str, list, dict)) else "-" if v is None else _number_text(v)


def _tree(out):
    """A rendered tree as a frame carries it: the items in sight, each with its `id` (every one is checked, whether it is in sight or not: an item is {"id", "label", "icon"?,
    "depth"?, "expanded"?}, ids are numbers or text and all different, a whole number at most ui_schema.MAX_SAFE, depth 0 to 16, at most 1,000 items), `selected` as the index of
    the item whose id it is (no key when it is none of those in sight, and an error when it is a list), a label as text (as `each` makes it), no `icon` that is not in the table (an
    expression may give any text) and no key that is null. Everything deeper than a shut parent (`expanded` false) is left out, up to the next item that is not: the app keeps
    its whole list and what is open, the frontends draw what is in sight. Each item of the frame is a new dict: `items` may be the state's own list (or a data source's), which a
    frame never changes, and an older frame keeps what it showed."""
    items, sel = out["items"], out.pop("selected", None)
    if len(items) > ui_schema.MAX_ROWS:
        raise ui_schema.UIError(f"a tree holds at most {ui_schema.MAX_ROWS} items")
    seen, shown, shut = set(), [], None
    for n, it in enumerate(items):
        if not isinstance(it, dict) or not set(it) <= ui_schema.TREE_ITEM or "id" not in it:
            raise ui_schema.UIError(f"item {n} of a tree is {{id, label, icon?, depth?, expanded?}}")
        if fault := ui_schema.tree_item_fault(it, ("id", "depth")):
            raise ui_schema.UIError(f"the {fault[0]} of item {n} of a tree is {fault[1]}")
        i, depth = it["id"], it.get("depth") or 0
        if i in seen:
            raise ui_schema.UIError(f"two items of a tree have the id {_sentence(i)[:40]!r}")
        seen.add(i)
        if shut is not None and depth > shut:
            continue
        shut = depth if it.get("expanded") is False else None
        item = {k: _text(v) if k == "label" else v for k, v in it.items() if v is not None or k == "label"}
        if item.get("icon") not in (*ui_schema.TREE_ICONS, None):
            del item["icon"]
        shown.append(item)
    out["items"] = shown
    if isinstance(sel, (list, dict)):
        raise ui_schema.UIError("selected is the id of an item, not a list or an object")
    if sel is not None:
        at = next((n for n, it in enumerate(shown) if it["id"] == sel and not isinstance(sel, bool)), None)
        if at is not None:
            out["selected"] = at


def _tidy(out):
    """A rendered dict with text where text belongs: a number or None in text, sub, label or name becomes text or "-"."""
    for k in _TEXTY:
        if k in out:
            out[k] = _text(out[k])
    if isinstance(out.get("labels"), list):
        out["labels"] = [_text(x) for x in out["labels"]]
    if out.get("type") == "tree" and isinstance(out.get("items"), list):
        _tree(out)
    if isinstance(out.get("rows"), list):
        if out.get("type") == "table":
            _rows(out)
        out["rows"] = [[("-" if c is None else c) for c in r] if isinstance(r, list) else r for r in out["rows"]]
    return out


def _tidied(v):
    """`_tidy` applied to every object of a rendered value, the innermost first (the lane renders the frame; what drawing needs of it is done here)."""
    if isinstance(v, list):
        return [_tidied(x) for x in v]
    return _tidy({k: _tidied(x) for k, x in v.items()}) if isinstance(v, dict) else v


def _cleaned(text):
    """The text of a reply as the state stores it: control characters out (not line ends and tabs), cut to TEXT_MAX."""
    return _cleaned_all(text)[:TEXT_MAX]


def _cleaned_all(text):
    """`_cleaned` without the cut: control characters out (not line ends and tabs)."""
    return "".join(c for c in text if c >= " " or c in "\n\t")


def _sentence(why):
    """A reason as one line of printable characters, at most 200: what a window shows or a `failed` handler gets."""
    return "".join(c for c in str(why) if c.isprintable())[:200]


def _fits(state):
    """ExprError unless the state is plain JSON of at most 64 KB and 12 levels."""
    try:
        measure(state, STATE_MAX)
        ok = len(json.dumps(state)) <= STATE_MAX
    except ExprError:
        ok = False
    if not ok:
        raise ExprError(f"the state of an app is at most {STATE_MAX // 1024} KB and 12 levels deep")


def _coerce(field, v):
    """What a client sent for one form field, as that field's type: anything wrong becomes the field's empty value."""
    kind = field.get("type", "text")
    if kind == "number":
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < BIG else None
    if kind == "checkbox":
        return v is True
    if kind == "select":
        return v if isinstance(v, str) and v in field.get("options", []) else (field.get("options") or [""])[0]
    return "".join(c for c in v if c >= " " and c != "\x7f")[:400] if isinstance(v, str) else ""


class Instance:
    """One running app. Not a thread of its own: the host calls start/tick/event/result and reads frame(); a lock keeps the calls apart. `trust` is what
    the entry in ui.tmk says of the definition (WEB when web text shaped it)."""

    def __init__(self, name, defn, clock=time.time, checked=False, trust=Trust.LOCAL):
        if not checked:      # (the trial, the tests, and the desktop open one that was validated when it was installed: the layer holds no other)
            validate_app(defn)
        self.name, self._clock, self._lock = name, clock, threading.RLock()
        self.defn = json.loads(json.dumps(defn))
        self.state = copy.deepcopy(self.defn.get("state", {}))
        self.data = {n: None for n in bindings(self.defn)}
        self.error, self._error_from, self._late = None, "", False
        self._rev, self._frames, self._cur, self._dirty = 0, OrderedDict(), None, True
        self._good = 0          # the rev of the last frame drawn without a fault: looked up in `_frames`, which a reset, a reload and a scrub empty or test
        self._entry, self._low, self.epoch, self._closed, self.since = trust, Trust.KEYBOARD, 0, False, 1      # since: the rev of this definition's first frame
        self.started = -1       # the epoch `start` last ran in: a first read of an older epoch that was dropped is not made up for by it
        self._was = {}          # trigger index -> the `when` text last found true there (a reset, or a changed expression, counts as false)
        self.size, self._told = None, None      # the body's (cols, rows) the frontend last said; the size the handler `resized` last ran with (a reset or a new definition forgets it)
        self._pre = None        # (state, data, definition, title, blocks, now): the frame the last click's event printed, good while those are still the ones it was drawn from
        self._tokens = [0]      # what the app engine spent on this instance's events and frames ; a list so that the events of a run of tests.spec share one count

    # -- the host's calls. `epoch` is the one `ticket()` gave when the host asked for what it hands back (None: the present one)
    @property
    def trust(self):
        """The lower of the entry's trust and what the state has touched."""
        with self._lock:
            return min(self._entry, self._low)

    def ticket(self):
        """(epoch, bindings): the host asks the sources for these names and hands the readings back with the epoch."""
        with self._lock:
            return self.epoch, bindings(self.defn)

    @property
    def shaped(self) -> bool:
        """Web text shaped the definition (its entry's trust, not what the state has touched)."""
        return self._entry < Trust.MODEL

    def live(self, epoch=None) -> bool:
        """False when the instance was replaced, reset or closed since `epoch`: what was made or asked for then is not for this instance."""
        with self._lock:
            return not self._closed and (epoch is None or epoch == self.epoch)

    def shown(self):
        """(the frame, the trust, the definition) as they are at once: what a window is drawn with and the label it is drawn under."""
        with self._lock:
            return self.frame(), self.trust, self.defn

    def start(self, data, epoch=None) -> list:
        with self._lock:
            if not self.live(epoch):
                return []
            self.started = self.epoch
            self._set_data(data)
            return self._call("start" if "start" in self.defn.get("on", {}) else "tick", [], "tick")

    def resized(self, cols, rows, epoch=None) -> list:
        """The room of the window's body in characters, as the frontend measured it (a whole number from 1 to SIZE_MAX each; anything else is ignored): the handler
        `resized` runs with it unless it has run with this size already."""
        with self._lock:
            if any(not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= SIZE_MAX for n in (cols, rows)):
                return []
            self.size = (cols, rows)
            return self.sized(epoch)

    def sized(self, epoch=None) -> list:
        """`resized` with the size the frontend last said, when the handler has not run with it since the state or the definition started anew: the host calls it
        after `start` and after a new definition took the state."""
        with self._lock:
            if not self.live(epoch) or self.size is None or self.size == self._told:
                return []
            self._told = self.size
            return self._call("resized", list(self.size), "tick") if "resized" in self.defn.get("on", {}) else []

    def tick(self, data, epoch=None) -> list:
        with self._lock:
            if not self.live(epoch):
                return []
            self._set_data(data)
            return self._call("tick", [], "tick")

    def result(self, var, text, epoch=None, trust=None) -> list:
        """The text a quiet `run ... into var` read, with the trust it was read at (what that read touched lowers the instance for good, in the same
        step that stores it). Stored (cut to 8,192 characters, control characters out), then the handler `ready` runs."""
        with self._lock:
            if not self.live(epoch):
                return []
            self.lower(trust)
            if not isinstance(var, str) or not isinstance(text, str) or var not in self._into():
                return []
            return self._stored(var, _cleaned(text))

    def reply(self, effect, text, trust) -> list:
        """The reply to a request: the epoch is checked, the trust lowered and the text (cleaned and cut as for `result`) stored in one step, then the handler of
        `effect.reply` runs with the text and the values it carries; with none, `ready` runs as for `result`, when the request had an `into`."""
        with self._lock:
            if not self.live(effect.epoch) or effect.kind not in ("request", "fetch") or not isinstance(text, str):
                return []
            self.lower(trust)
            if effect.kind == "fetch" and len(text) > TEXT_MAX:      # (a cut page is no JSON: it is a failure, not half an answer)
                return self.refused(effect, f"the page is {len(text)} characters: an app holds at most {TEXT_MAX}", trust)
            text = _cleaned(text)
            if effect.into and effect.into not in self._into():
                return []
            if effect.reply:
                if effect.into:
                    try:
                        self._store({**self.state, effect.into: text})
                    except ExprError as e:
                        return self._fail("tick", e)
                return self._call(effect.reply[0], [text, *effect.reply[1]], "tick")
            return self._stored(effect.into, text) if effect.into else []

    def refused(self, effect, problem, trust) -> list:
        """A request that got no reply, or a visible line that did not run (failed, refused, held): the handler of `effect.failed` runs with the sentence of why and its
        values, else the window shows the error as for `refuse`. A definition that changed meanwhile must still have it, with that many arguments and as a handler that calls like this one may reach: a button's
        handler of the same name could run a visible line that nobody asked for."""
        with self._lock:
            if not self.live(effect.epoch) or effect.kind not in ("request", "fetch", "run"):
                return []
            self.lower(trust)
            handler = self.defn.get("on", {}).get(effect.failed[0]) if effect.failed else None
            if handler is not None and len(handler.get("args", [])) == 1 + len(effect.failed[1]) and effect.failed[0] in called_by_the_system(self.defn):
                return self._call(effect.failed[0], [_sentence(problem), *effect.failed[1]], "tick")
            self._show(problem)
            return []

    def hosts(self) -> tuple | None:
        """The hosts the definition says it fetches from, None when it has no such key (an app that names none)."""
        with self._lock:
            hosts = self.defn.get("hosts")
            return None if hosts is None else tuple(hosts)

    def opened(self, epoch=None) -> list:
        """The `at: open` triggers, in order. The host calls it after `start`, once for each time the window opened or its state started anew (`start`
        may run again as a retry, so it does not fire them)."""
        with self._lock:
            return self._opening() if self.live(epoch) else []

    def timers(self) -> list:
        """[(index, seconds)] of the `every` triggers: the host calls `timer(index)` that often, the first one an interval after the window opened."""
        with self._lock:
            return [(n, every_seconds(t["every"])) for n, t in enumerate(self.defn.get("triggers", [])) if "every" in t]

    def timer(self, index, epoch=None) -> list:
        """One `every` trigger is due."""
        with self._lock:
            triggers = self.defn.get("triggers", [])
            if not self.live(epoch) or not (isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(triggers) and "every" in triggers[index]):
                return []
            return self._timed(index)

    def event(self, rev, block=None, item=None, key=None, values=None, act="click") -> list:
        """A click, a row, a form submit or a key. The callback comes from the frame the client saw (`rev`), the values from our own copy of it:
        a stale rev, an id that is not in that frame, an item out of range, a key the app does not map are ignored. `act` is what was done: "click"; for a table row "open"
        (double-click or Enter: on_open instead of on_select; a table with on_row runs it either way); for a tree item "toggle" (on_toggle). An act that the block has no
        meaning for, or that is not one of these, is ignored."""
        with self._lock:
            if self._closed:
                return []
            try:
                if key is not None:
                    call = self.defn.get("keys", {}).get(key) if isinstance(key, str) else None
                    return self._call(call[0], call[1:], "event") if call else []
                return self._click(rev, block, item, values, act)
            except ExprError as e:
                return self._fail("event", e)

    def call(self, name, values, epoch) -> list:
        """A face's call of a handler of the definition by its name, with `values` by the names of the handler's arguments (extra ones are dropped, a missing one
        or a value that is not plain is refused): as a click is, so its effects are the user's own. AppError says why not: the app has no face, no such
        handler (the clock's and the reply's are not for a face), the face is of an older epoch than the instance (a reset, a replace), or a value
        is wrong. A face only asks; what runs is the definition's."""
        with self._lock:
            self._face_epoch(epoch)
            handler = self.defn.get("on", {}).get(name) if isinstance(name, str) and "face" in self.defn and name not in system_handlers(self.defn) else None
            if handler is None:
                raise AppError(f"this app has no handler {str(name)[:40]!r} for a face to call")
            if self._closed or not isinstance(values, dict):
                return []
            args = []
            for a in handler.get("args", []):
                v = values.get(a)
                if a not in values or not (v is None or isinstance(v, (bool, int, str)) or isinstance(v, float) and math.isfinite(v)) or isinstance(v, str) and len(v) > TEXT_MAX:
                    raise AppError(f"{name} needs {a} as a plain value (text up to {TEXT_MAX} characters, a number, true, false or null)")
                args.append(v)
            return self._call(name, args, "event")

    def _face_epoch(self, epoch) -> None:
        if not self.live(epoch) or epoch is None:
            raise AppError("that page is out of date: the app was reset or changed since it was drawn")

    def set(self, values, epoch) -> None:
        """A face's store of state: only variables the definition declares, any plain JSON, the whole state still at most 64 KB. Nothing runs and nothing
        is asked of the host (a handler is for that); the next frame has it. AppError says why not (a face of an older epoch too, as for `call`)."""
        with self._lock:
            self._face_epoch(epoch)
            if "face" not in self.defn:
                raise AppError("this app has no face to set its state")
            bad = [k for k in values if k not in self.defn.get("state", {})] if isinstance(values, dict) else []
            if not isinstance(values, dict) or not values or bad:
                raise AppError("tmk.set takes variables of the app's state: " + (f"{bad[0]!r} is not one" if bad else "none given"))
            try:
                json.dumps(values, allow_nan=False)
                self._store({**self.state, **values})
            except (ExprError, ValueError):
                raise AppError(f"tmk.set: not plain JSON, or the state would pass {STATE_MAX // 1024} KB") from None
            self._dirty = True

    def given(self, values, trust) -> tuple:
        """What an opener gave this app (`{"open": app, "with": {variable: text}}`): (the effects of the triggers that looked, the names that were not set). Only a variable the
        definition declares with a text value (its start value is text) is set, to the text cleaned and cut as a reply's is (at most requests.WITH_TEXT); nothing else runs, no handler
        is called and the opener names no handler: what this app does with the new value is its own `when` triggers' (they look once after the set). What the opener touched
        lowers this instance (`lower`), so the reads its triggers then make are judged at the opener's trust."""
        with self._lock:
            if self._closed or not isinstance(values, dict):
                return [], []
            self.lower(trust)
            declared = self.defn.get("state", {})
            put = {k: _cleaned(v)[:requests.WITH_TEXT] for k, v in values.items() if isinstance(k, str) and isinstance(v, str) and isinstance(declared.get(k), str)}
            skipped = [_sentence(k)[:24] for k in values if k not in put]
            if not put:
                return [], skipped
            try:
                self._store({**self.state, **put})
            except ExprError as e:
                return self._fail("tick", e), skipped
            self._dirty = True
            return (self._event("fire ", "tick", False, fire=True) if self.defn.get("triggers") else []), skipped

    def line(self, epoch, lifted=False) -> str:
        """The state variable that a line typed in this window's bar goes into (`line_out`), when the window may run one: the app has a `line`, the entry is not web
        (web text never gives a face, so never a line: checked again here, unless the security level lifts it: `lifted`), the instance is open and `epoch` is the one the page was drawn in (a stale page is
        refused, as for `call`). AppError says why not."""
        with self._lock:
            self._face_epoch(epoch)
            if "line" not in self.defn:
                raise AppError("this app has no input line")
            if self._entry < Trust.MODEL and not lifted:
                raise AppError("an app that web text shaped cannot run a line")
            return self.defn["line"]["into"]

    def line_out(self, text, epoch, trust) -> bool:
        """The output of a line that the person typed in the bar: appended to the `into` variable (the oldest characters go past LINE_MAX), and the window's trust
        lowered by `trust` (what the line read, as for `result`), in one step with the epoch check. False when the instance is not the one the line was typed
        in (replaced, reset, forgotten or closed meanwhile): the output is dropped, the cockpit's event log still has it. It runs no handler."""
        with self._lock:
            if not self.live(epoch) or "line" not in self.defn or not isinstance(text, str):
                return False
            self.lower(trust)
            var = self.defn["line"]["into"]
            old = self.state.get(var)
            new = _cleaned_all((old if isinstance(old, str) else "") + text)[-LINE_MAX:]
            while True:      # a state that would pass 64 KB (text of other scripts is six bytes a character as JSON) gives up its oldest half until it fits
                try:
                    self._store({**self.state, var: new})
                    break
                except ExprError:
                    if len(new) < 200:
                        return False
                    new = new[len(new) // 2:]
            self._dirty = True
            return True

    def refuse(self, why, epoch=None, trust=None) -> None:
        """The host would not do what a step asked (a quiet line it refused): the window shows `why` until the user's next event."""
        with self._lock:
            if not self.live(epoch):
                return
            self.lower(trust)
            self._show(why)

    def waiting(self, why) -> None:
        """The window says `why` (one line, shown where an error is) while it waits for its saved state; None takes that line away (and no other)."""
        with self._lock:
            if why is not None or self._error_from == "loading":
                self.error, self._error_from, self._dirty = why, "loading" if why else "", True

    def reset(self) -> None:
        """Start again from the definition: its state, no data, no error, and a fresh state has touched nothing. The host calls `start` next."""
        with self._lock:
            self.state, self.data = copy.deepcopy(self.defn.get("state", {})), {n: None for n in bindings(self.defn)}
            self.error, self._error_from, self._frames, self._cur, self._dirty = None, "", OrderedDict(), None, True
            self._low, self.epoch, self.since, self._was, self._told = Trust.KEYBOARD, self.epoch + 1, self._rev + 1, {}, None

    def scrub(self, test) -> bool:
        """`:forget`: whatever was asked for before it is stale now (the epoch grows), and when `test(value)` is true of the state, the data, the error or a
        frame kept, the instance starts again (True: the host calls `start`). Looking and resetting are one step: nothing is stored between them."""
        with self._lock:
            found = any(test(v) for v in (self.state, self.data, self.error, *self._frames.values()))
            if found:
                self.reset()
            else:
                self.epoch += 1
                self._dirty = True      # (a face drawn at the old epoch is told)
            return found

    @property
    def tokens(self) -> int:
        """Kernel tokens the app lane spent on this instance's events and frames; an event the lane gave up on is booked as the whole `applane.LIMIT` (charged, not measured)."""
        return self._tokens[0]

    def close(self) -> None:
        """The window is gone: nothing made or asked for before is applied."""
        with self._lock:
            self._closed = True
            self.epoch += 1

    def frame(self) -> dict:
        """The window as the client sees it; a copy, so a caller cannot change what events are resolved against."""
        with self._lock:
            if self._dirty or self._cur is None:
                self._build()
            return copy.deepcopy(self._cur)

    def replace(self, defn, trust=None, keep=True) -> bool:
        """Hot reload, with the entry's new `trust`. A state variable keeps its value when the new definition has it with the same JSON type; the rest
        start anew. The whole state starts anew (True: the host calls `start`) when `keep=False` asks for it (the kept state cannot be drawn by the new
        definition: see `undrawable`) and when the old definition bound host.* data or had a `line` that the new one does not (such data is only ever in an app that
        cannot ask a brain, so it must not move into one that can). The state, the data, the trust and the epoch change in one step."""
        validate_app(defn)
        with self._lock:
            new = json.loads(json.dumps(defn))
            had, start = bindings(self.defn), new.get("state", {})
            fresh = not keep or not _host(self.defn) <= _host(new)
            self.state = copy.deepcopy(start) if fresh else _kept(self.state, start)
            self.data = {n: None if fresh else self.data.get(n) if had.get(n) == s else None for n, s in bindings(new).items()}
            self._retrust(trust)
            if fresh:
                self._low, self._was = Trust.KEYBOARD, {}      # a state that started anew has touched nothing
            self.defn, self.error, self._error_from, self._frames, self._cur, self._dirty = new, None, "", OrderedDict(), None, True
            self.epoch, self.since, self._told = self.epoch + 1, self._rev + 1, None
            return fresh

    def keep(self) -> tuple[dict, Trust]:
        """({variable: the text of its file} (`state_text`), the trust): the state as the host saves it, with the label it is saved under, read in one step (a `:forget`
        between two reads could give web-shaped text a label that no longer says so). Nothing for an app that binds host.* or has a `line`: it starts anew at every
        open, so nothing of it is kept."""
        with self._lock:
            start = self.defn.get("state", {})
            return ({} if _host(self.defn) else {k: state_text(v, self.state.get(k, v)) for k, v in start.items()}), self.trust

    def declared(self) -> dict:
        """{variable: the text of its file} for the DEFINITION's values, never the live state: what a host-binding app (whose `keep` is empty) gets for a file that does not exist yet (`Desktop._write`)."""
        with self._lock:
            return {k: state_text(v, v) for k, v in self.defn.get("state", {}).items()}

    def restore(self, files, trust=None, names=None) -> bool:
        """Take the state back from the texts of its files ({variable: text}), before `start`: each variable that reads as its declared type (`state_value`) is kept and the rest start from the
        definition (`_kept`), so a changed type or a damaged file costs that variable only. `trust`: the lowest label of the files, which lowers the instance as what touched the state. Nothing is restored (False)
        for an app that has a `line` (its output is transient), as for a reload, and when the whole would pass 64 KB. An app that binds host.* takes the files (the person's settings, a typed `echo`) and saves none of its own (`keep`). `names`: only these variables are taken (one with no file, or a damaged one, starts anew) and the rest stays."""
        with self._lock:
            start, got = self.defn.get("state", {}), {}
            for k, text in files.items():
                if k in start:
                    with contextlib.suppress(ValueError, RecursionError):      # (a damaged file, JSON too deep, a number that is none)
                        if _jtype(value := state_value(start[k], text)) == _jtype(start[k]):
                            got[k] = value
            state = _kept(got, start)
            if names is not None:
                state = {**self.state, **{k: state[k] for k in names if k in state}}
            try:
                _fits(state)
            except ExprError:
                return False
            if "line" in self.defn or not (got or names):
                return False
            self.state, self._dirty = state, True
            self.lower(trust)
            return True

    def undrawable(self) -> str:
        """The sentence of why the definition cannot draw the state it holds (after a replace and a feed), else ''."""
        error = self.frame()["error"] or ""
        return error if error.startswith("cannot draw") and not self._late else ""      # a frame that ran out of the engine's tokens or time (`Late`) says so, but is no reason to go back

    def feed(self, data, epoch=None) -> None:
        """New readings of the data sources, without running a handler (after a hot reload: an app with no clock would show none)."""
        with self._lock:
            if self.live(epoch):
                self._set_data(data)

    def retrust(self, trust) -> None:
        """The entry's trust changes with the definition the same: what the state touched while the old one stood stays, whatever the new one says."""
        with self._lock:
            self._low, self._entry = min(self._low, self._entry), trust

    def _retrust(self, trust):
        if trust is not None:
            self.retrust(trust)

    def lower(self, trust):
        """What touched the state is no more trusted than `trust` (the host's too: what a brain types in the window is its own text)."""
        with self._lock:
            if trust is not None:
                self._low = min(self._low, trust)

    # -- running a handler
    def _into(self):
        found = set()

        def walk(steps):
            for s in steps:
                if "into" in s:
                    found.add(s["into"])
                for part in ("then", "else"):
                    walk(s.get(part, []))
        for h in self.defn.get("on", {}).values():
            walk(h["do"])
        return found

    def _set_data(self, data):
        data, clean = data if isinstance(data, dict) else {}, {}
        for n in self.data:      # a source bound under a hundred names is cleaned once (the names are the definition's, the source's size is not)
            if id(data.get(n)) not in clean:
                clean[id(data.get(n))] = _clean(data.get(n), [DATA_NODES])
        self.data = {n: clean[id(data.get(n))] for n in self.data}
        self._dirty = True

    def _store(self, state):
        _fits(state)
        self.state = state

    def _fail(self, origin, e):
        self.error, self._error_from, self._dirty = str(e), origin, True
        return []

    def _clear(self):
        """The error of a trigger goes when the triggers of a new call run (before them, so that a trigger of the call does not hide the error of another)."""
        if self._error_from == "trigger":
            self.error = None

    def _show(self, why):
        self.error, self._error_from, self._dirty = _sentence(why), "read", True

    def _stored(self, var, text):
        """`text` into the variable of a quiet read or a request, then `ready`."""
        try:
            self._store({**self.state, var: text})
        except ExprError as e:
            return self._fail("tick", e)
        self._dirty = True
        h = self.defn.get("on", {}).get("ready")
        return self._call("ready", [var] if h and h.get("args") else [], "tick")

    def resume(self, rest, epoch=None) -> list:
        """The steps of a handler that came behind a visible line, now that the line has run (or, for a brain's `use`, been named): they run on the state as it is now, with
        the values the handler had. Its effects, and those of the `when` triggers its sets made true. They are taken once: a second call (a `use` names the line, and the test
        driver asks again for what it names) gets the same effects, and changes nothing. Nothing behind the line: nothing runs. The error a window shows stays: the click
        that began the handler took away its own, and an error that came since (a request's, a read's) is not this call's to clear."""
        with self._lock:
            if rest.out is not None:
                return list(rest.out)
            if not self.live(epoch) or self._closed:
                return []
            rest.out = self._resume(rest)
            return list(rest.out)

    # -- events from a client
    def _click(self, rev, block, item, values, act="click"):
        frame = self._frames.get(rev) if isinstance(rev, int) and not isinstance(rev, bool) else None
        if frame is None or not isinstance(block, int) or isinstance(block, bool):
            return []
        pos = next((n for n, b in enumerate(frame["blocks"]) if b["id"] == block), None)
        if pos is None:
            return []
        b, tpl = frame["blocks"][pos], self.defn.get("view", [])[block:block + 1]
        if not tpl:      # (a face-only app's one line of text is no block of a view)
            return []
        tpl = tpl[0]
        if act not in ACTS.get(b["type"], ("click",)):
            return []
        payload = {"title": frame["title"], "blocks": frame["blocks"]}
        names, which = {"now": self._clock()}, "on_row"
        try:
            if b["type"] == "buttons":
                cb = ui_schema.callback_of(payload, pos, item)
            elif b["type"] == "table":
                which = "on_row" if "on_row" in b else "on_open" if act == "open" else "on_select"
                if not (isinstance(item, int) and not isinstance(item, bool) and 0 <= item < len(b["rows"]) and b.get(which)):
                    return []
                cb = b[which]
                names.update(row=b["rows"][item], i=item, id=(b.get("ids") or [None] * len(b["rows"]))[item])
            elif b["type"] == "tree":
                which = "on_toggle" if act == "toggle" else "on_click"
                if not (isinstance(item, int) and not isinstance(item, bool) and 0 <= item < len(b["items"]) and b.get(which)) or (act == "toggle" and "expanded" not in b["items"][item]):
                    return []      # (an item that is not in this frame, a callback the block has not, a leaf has nothing to open or shut)
                if act == "toggle" and self._moved(b, b["items"][item]):
                    return []
                cb = b[which]
                names.update(item=b["items"][item], id=b["items"][item]["id"])
            elif b["type"] == "form":
                cb = ui_schema.callback_of(payload, pos)
                sent = values if isinstance(values, dict) else {}
                names.update({f["name"]: _coerce(f, sent.get(f["name"])) for f in b["fields"]})
            else:
                cb = ui_schema.callback_of(payload, pos)
        except ui_schema.UIError:
            return []
        if b["type"] in ("table", "form", "tree"):     # the values are computed now, from the cells, fields or item, not carried by the frame
            key = "submit" if b["type"] == "form" else which
            return self._computed(cb["on"], names, f"view.{block}.{key}")
        return self._call(cb["on"], cb.get("with", []), "event")

    def _moved(self, tree, it) -> bool:
        """True when the item `it` of a tree of an older frame is not as the frame now shows it (open or shut another way, a leaf now, or out of sight): a toggle asks to flip
        what the person saw, so a second press before the new frame arrived must not flip it back. A toggle of the frame that is current always goes."""
        if self._dirty or self._cur is None:
            self._build()
        now = next((x for b in self._cur["blocks"] if b["id"] == tree["id"] and b["type"] == "tree" for x in b["items"] if x["id"] == it["id"]), None)
        return now is None or now.get("expanded") != it.get("expanded")

    # -- the frame, and the events that run in the lane
    def _build(self):
        d = self.defn
        try:
            title, blocks = self._parts()
            if not blocks:
                blocks = [{"type": "text", "text": NEEDS_DESKTOP if "view" not in d else "(nothing to show)", "id": 0}]
            measure(blocks, FRAME_MAX)
            if "face" in d:
                measure({"state": self.state, "data": self.data}, FRAME_MAX)
            ui_schema.validate_payload({"title": title, "blocks": blocks}, app=True)
            error, self._late, drawn = self.error, False, True
        except (ExprError, ui_schema.UIError) as e:
            self._late, drawn = isinstance(e, Late), False
            error = f"cannot draw this app: {e}"
            kept = self._frames.get(self._good) if self._late else None      # the CPU of this machine is no fault of the definition: its last good blocks stay, the error beside them
            if kept:
                title, blocks = kept["title"], kept["blocks"]
            else:
                title, blocks = (d["title"] if not is_expr(d["title"]) else self.name), [{"type": "text", "text": error, "tone": "err", "id": 0}]
        cur = {"title": title, "blocks": blocks, "keys": sorted(d.get("keys", {})), "error": error}
        if "face" in d:      # what the face is drawn from (the page puts it in the frame): the state and the data as they are, so a change of either is a new frame
            cur["face"] = {"view": "view" in d, "state": self.state, "data": self.data, "epoch": self.epoch}
        if "line" in d:      # the page draws the bar of this window's line (its hint); the variable it goes into is the definition's, not the page's
            cur["line"] = {"hint": d["line"].get("hint", "")}
        if self._cur is None or {k: self._cur[k] for k in cur} != cur:
            self._rev += 1
            self._cur = {**cur, "rev": self._rev}
            self._frames[self._rev] = self._cur
            while len(self._frames) > FRAMES_KEPT:
                self._frames.popitem(last=False)
        if drawn:
            self._good = self._cur["rev"]
        self._dirty = self._late      # a frame that ran out of the engine's tokens or time is drawn again at the next look: an app with no clock has no other chance

    def _opening(self):
        triggers = self.defn.get("triggers")
        if not triggers:
            self._clear()
            return []
        return self._event("fire " + " ".join(str(n) for n, t in enumerate(triggers) if t.get("at") == "open"), "tick", False, fire=True)

    def _timed(self, index):
        return self._event(f"fire {index}", "tick", False, fire=True)

    def _resume(self, rest):
        return self._event(f"resume {rest.name} {rest.path} {json.dumps(rest.args)}", "event", rest.attended, frame=True)

    def _call(self, name, args, origin):
        return self._run(name, f"call {name} {json.dumps(args)}", origin)

    def _computed(self, name, names, where):
        return self._run(name, f"cb {where} {json.dumps({k: v for k, v in names.items() if k != 'now'})}", "event")

    def _run(self, name, event, origin):
        if name not in self.defn.get("on", {}) and not self.defn.get("triggers"):
            self._dirty = True
            return []
        return self._event(event, origin, origin == "event", own=name in self.defn.get("on", {}), frame=origin == "event")

    def _parts(self):
        """The frame is rendered in the lane (`frame`: the template, the expressions and `each`); what drawing needs of it is done here, as `_render` does for each object: `_tidy`. The frame that the
        event of a click printed with it (`_event`, `frame`) is the one when the state, the data and the definition are still those it was drawn from: one run of the lane for a click."""
        from . import applane
        pre, self._pre = self._pre, None
        if pre and pre[0] is self.state and pre[1] is self.data and pre[2] is self.defn and int(self._clock()) == int(pre[5]):      # (a frame is of its second: `now` is part of what it was drawn from; the same second, not under one: a clock showing seconds)
            return _tidied(pre[3]), _tidied(pre[4])
        now = self._clock()
        try:
            out = applane.lane().run(applane.snapshot(self.name, "frame", self.state, self.data, self.defn, now, time.localtime(now).tm_gmtoff))
        except applane.LaneError as e:
            self._tokens[0] += applane.LIMIT      # (an event that ran past the limit or timed out cost the whole limit: a trial's budget counts it)
            raise Late(str(e)) from None      # (the engine's time or state is no fault of the definition: the last good frame stays)
        self._tokens[0] += out.tokens
        if out.error:
            raise ExprError(out.error)
        return _tidied(out.title), _tidied(out.blocks)

    def _event(self, event, origin, attended, fire=False, own=False, frame=False) -> list:
        """One event in the lane, as `_call`, `_fire` and `_whens` do it: the variables it set are stored, a failure (its own, or a trigger's) shown, the `when` bits kept, and what it
        asked of the host made into effects. A failed event changes nothing; a failed trigger took back its own work in the kernel. `fire`: the triggers it names run, no handler
        (an `at: open` or an `every`); `own`: the handler it names exists, and its success takes away the error of the origin."""
        from . import applane
        triggers = self.defn.get("triggers", [])
        now = self._clock()
        bits = "".join("1" if "when" in t and self._was.get(n) == t["when"] else "0" for n, t in enumerate(triggers))
        try:
            out = applane.lane().run(applane.snapshot(self.name, event, self.state, self.data, self.defn, now, time.localtime(now).tm_gmtoff, bits if "1" in bits else "", frame))
        except applane.LaneError as e:
            self._tokens[0] += applane.LIMIT
            return self._fail(origin, e)
        self._tokens[0] += out.tokens
        if out.error:
            return self._fail(origin, out.error)
        try:
            effects = [self._effect(r, attended) for r in out.reqs]
            if out.sets:
                self._store({**self.state, **out.sets})
        except (ExprError, ui_schema.UIError) as e:
            return self._fail(origin, e)
        if frame and out.blocks is not None:      # (an event asked for the frame that follows it: it is kept for the next look, while nothing else has changed)
            self._pre = (self.state, self.data, self.defn, out.title, out.blocks, now)
        rising = False
        for n, t in enumerate(triggers if out.when is not None else ()):
            if "when" in t:
                on = n < len(out.when) and out.when[n] == "1"
                rising = rising or on and self._was.get(n) != t["when"]
                self._was[n] = t["when"] if on else None
        if own and (origin == "event" or self._error_from == origin):
            self.error = None
        if fire or rising:
            self._clear()
        for why in out.soft:
            self._fail("trigger", why)
        self._dirty = True
        return effects

    def _effect(self, r, attended):
        """The effect of one request line the kernel wrote."""
        a, e, t = r.args, self.epoch, self.trust
        attended = attended and not a.get("trigger")
        call = {k: (a[k][0], tuple(a[k][1])) if k in a else None for k in ("reply", "failed")}
        text = ui_schema.resolve_callback({r.verb: a["tpl"]}, a["slots"])[1] if "tpl" in a else a.get("text") or a.get("url") or a.get("app") or ""
        if r.verb == "run" and "into" in a:
            return Effect("read", text, a["into"], e, t)
        if r.verb == "run":
            return Effect("run", text, "", e, t, failed=call["failed"], then=Resume(a["then"][0], a["then"][1], a["then"][2], attended))
        if r.verb == "ask" and "tpl" in a:
            return Effect("ask", text, "", e, t)
        if r.verb in ("ask", "fetch"):
            return Effect("request" if r.verb == "ask" else "fetch", text, a.get("into", ""), e, t, tuple(a.get("attach", ())), call["reply"], call["failed"], attended, a.get("role", ""))
        return Effect(r.verb, text if r.verb == "open" else "", "", e, t, given=tuple(a.get("with", {}).items()))


def trial(defn) -> list:
    """Problems (plain sentences; empty = fine) found by opening a validated app with sample data (`start` and the `at: open` triggers run, what they ask of the host is dropped) and drawing
    its first frame, both in the lane: what a window does first. `validate_app` has found the faults of the definition itself, every expression too (the lane's `check`)."""
    data = {n: sample(s) for n, s in bindings(defn).items()}
    try:
        inst = Instance("trial", defn, clock=lambda: _SAMPLE_NOW, checked=True)
        inst.start(data)
        inst.opened()
        error = inst.frame()["error"] or inst.error
    except Exception as e:  # noqa: BLE001 - a trial must answer, whatever is wrong with the definition
        return [f"trial: failed with {type(e).__name__}: {str(e)[:100]}"]
    return [f"with sample data: drawn: {error}"] if error else []


# ---- the apps that ship ----------------------------------------------------------------------------------------------------------------

PACK_DIR = Path(__file__).resolve().parent.parent / "packs" / "apps"
_seen: dict = {}      # file -> (mtime_ns, size, (name, definition) or None, note)


def bundled(notes=None) -> dict:
    """name -> definition of every valid file of packs/apps (read again only when a file changed). A damaged one is skipped and says why in `notes`."""
    found, files = {}, sorted(PACK_DIR.glob("*.json")) if PACK_DIR.is_dir() else []
    for f in files:
        try:
            st = f.stat()
            key = (st.st_mtime_ns, st.st_size)
            if _seen.get(f, (None,))[:2] != key:
                _seen[f] = (*key, *_load(f))
            _, _, entry, note = _seen[f]
        except OSError as e:
            entry, note = None, f"{f.name}: {e.strerror or 'cannot be read'}"
        if entry:
            found[entry[0]] = entry[1]
        elif notes is not None:
            notes.append(f"app file skipped, {note}")
    return found


def _load(f):
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
        _only(doc, {"name", "def"}, f.name, ("name", "def"))
        if not isinstance(doc["name"], str) or not NAME.fullmatch(doc["name"]):
            _fail(f.name, "name is not a usable app name")
        return (doc["name"], validate_app(doc["def"], expressions=False)), ""      # (the shipped files are checked by tests/test_apps.py and tests.spec; the lane's check is not run for them: a lane that is slow or not up yet must not hide them)
    except (OSError, ValueError) as e:     # a JSON error, an AppError and a bad encoding are all ValueErrors
        return None, f"{f.name}: {str(e)[:150]}"


# ---- what a brain is told, to write an app that works (tmk/cockpit.py puts it in the system prompt; a test builds EXAMPLE) ---------------

# One line for each source, made from SOURCES (the one list of names and shapes) and told to a brain, so it never has to read a source to learn its fields.
# A note says what the sample cannot: what a field means, and which source holds the figure it may be looking for.
_SOURCE_NOTES = {
    "host.procs": "a row is pid,name,cpu,rss",
    "tmk.telemetry": "the kernel and the cockpit now",
    "tmk.stats": "tokens and speed are the KERNEL's, not a brain's: bind tmk.brains for those",
    "tmk.brains": "tokens and cost the BRAINS used since tmk started: input and output per call and in total, `recent` up to 300 calls, cost null when a brain does not say",
}


_FACTS_NOTE = f'tmk.NAME ({" ".join(s[4:] for s in FACT_SOURCES if s not in SOURCES)}): /sys/NAME.json (a web-shaped app gets no {", ".join(PRIVATE_FACTS)}). "/PATH": the file text.'


def _shape(v) -> str:
    """The shape of a sample value: `{a,b:text,c:bool,d[num],e[{x,y}]}` (a bare field is a number; a list shows its first item, a row of cells as `[num,text]`)."""
    if isinstance(v, dict):
        return "{" + ",".join(k + _after(x) for k, x in v.items()) + "}"
    if isinstance(v, list):
        row = v[0] if v else ""
        return "[" + ("[" + ",".join(_shape(x) for x in row) + "]" if isinstance(row, list) else _shape(row) if v else "") + "]"
    return {"text": "text", "bool": "bool"}.get(_jtype(v), "num")


def _after(v) -> str:
    """What follows a field's name in `_shape`."""
    shape = _shape(v)
    return shape if isinstance(v, (dict, list)) else "" if shape == "num" else ":" + shape


def source_guide() -> str:
    """The sources an app may bind, one line each from SOURCES: name, fields and their types, and what the sample cannot say (`_SOURCE_NOTES`). The skill gui-app lists them (a test holds the two together)."""
    return "\n".join([*(f"{name} {_shape(sample)}" + (f" ({_SOURCE_NOTES[name]})" if name in _SOURCE_NOTES else "") for name, sample in SOURCES.items()), _FACTS_NOTE])


EXAMPLE = {"title": "Tally", "state": {"n": 0, "note": ""}, "tick": 1000, "keys": {"+": ["inc", 1]},
           "on": {"inc": {"args": ["by"], "do": [{"set": {"n": "=n + by"}}]},
                  "tick": {"do": [{"run": "wc notes", "into": "note"}]}},
           "view": [{"type": "display", "text": "=str(n)", "sub": "=note"},
                    {"type": "buttons", "items": [{"label": "+1", "on_click": {"on": "inc", "with": [1]}}]}]}
