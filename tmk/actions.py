"""Structured OS actions: the only thing a brain can ask the OS to do.

A brain answers with one JSON object {"say": str?, "actions": [...], "more": bool?}; "more" asks for another round once the
results of these actions are known. parse_reply() turns the raw text into validated
Action objects or raises ActionError with a reason that can be sent back to the brain for a repair turn. Nothing here
executes anything; tmk/cockpit.py does, and new code always goes through tc -> tas -> POST -> splice.

A key a kind does not take is refused with the key and what to use, never dropped (a dropped one is a change the brain believes it made).

Kinds (fields):
  run      cmd                        one tmk-os shell line
  build    name, source, usage?       grow a tool from Tiny C (see tc.c for the subset); the name of a grown tool replaces it
           name, from, usage?         or install a .tas file (assembly, from any tool or written by hand) as the command: through the same checks (the verifier, a
                                      dry run, POST), as a tool with no raw stores
  remove_tool  name                   delete a grown command (a typed line of the user that names it only: see Cockpit._tool_group)
  rename_tool  name, to               rename a grown command (same)
  ui       payload                    render an interactive UI (tmk/ui_schema.py)
  persist  path, text                 write a document to the state store
  fetch    url, out?                  HTTP GET (out: save the page to this file instead of reading it into the prompt): any host on the user's own request that no web text shaped, else one they allowed (--net-allow, :net-allow) or approved when held (tmk/netaccess.py)
  app      name, def                  make or replace an app of the desktop (tmk/apps.py; ui.tmk) and open it
  remove_app   name                   remove an app
  open_app name                       open an app that is installed (a typed line of the user may also open one that ships with tmk-os)
  use      name, do                   work an open app window (a closed installed app is opened), in the words of tests.spec; what it would do beyond a quiet read is named, never made
  security level                      change the security level (open, low, moderate or tight; `off` is open): only when the person asks. Raising is always allowed; lowering it needs the person's own act
                                      (Cockpit._lower_verdict), and asks for their :approve when web text shaped the turn.
  remember text                       keep a fact in memory.tmk; the cockpit accepts it only when the text is quoted from the line the
                                      user typed in this turn (so nothing from a file, a page or a mini-app can be promoted), and only
                                      when memory is on. Everything else about it (length, a question) is memory.tell()'s to refuse; a secret-looking text is kept too, as typed (plain text in the private file).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from . import apps
from .kernel import FCAP
from .selfcheck import RESERVED
from .ui_schema import UIError, validate_payload
from .uilayer import APP_NAME

MAX_ACTIONS = 8
USE_LINES, USE_CHARS = 20, 500      # a `use` has at most this many lines, each this long (checked when it runs, `Cockpit._do_use`: a bad one fails that action alone)
MAX_CMD = 500           # kernel ARGCAP is 512
MAX_SOURCE = FCAP - 1     # a kernel file holds FCAP bytes
MAX_DOC = 64 * 1024
TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,11}")   # "<name>.tas" must fit the kernel's 16-byte names; always fullmatch ("$" takes a trailing newline)
TOOL_REF = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,14}")   # a grown tool that exists already: what Runtime.build lets a tool be called; fullmatch
_FIELDS = {"run": ("cmd",), "build": ("name", "source"), "ui": ("payload",), "persist": ("path", "text"), "fetch": ("url",),
           "remember": ("text",), "security": ("level",), "remove_tool": ("name",), "rename_tool": ("name", "to"),
           "app": ("name", "def"), "remove_app": ("name",), "open_app": ("name",), "use": ("name",)}
UI_KINDS = ("app", "remove_app", "open_app", "use")      # the apps, the keys and the look: the effect `ui`, and only on the user's own act (a typed line, or a click in a window of tmk that web text did not make)
FROM_PATH = re.compile(r"[A-Za-z0-9_./-]{1,200}")      # the file of a `build {from}`: a plain path, so it is one word of the line that judges its read
_OBJECTS = ("payload", "def", "set")
_PATH = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*")
_OPTIONAL = {"build": ("usage",), "fetch": ("out",)}
_ALTERNATES = {"app": ("def", "set"), "build": ("source", "from")}      # the keys of the other form, named when a key is refused
_EXTRA = {"use": ("do",)}      # keys a kind takes that `validate` does not store in args by field name (`do` is any JSON value, checked when it runs)


class ActionError(ValueError):
    """The brain's answer is not a valid action list; the message says why."""


@dataclass(frozen=True)
class Action:
    kind: str
    args: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Reply:
    say: str = ""
    actions: tuple[Action, ...] = ()
    more: bool = False


def _json_object(text):
    """The first JSON object in text (bare, fenced, or after some prose)."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text or ""):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and ("actions" in obj or "say" in obj):
            return obj
    raise ActionError('answer has no JSON object with "say" or "actions"')


def validate(raw) -> Action:
    if not isinstance(raw, dict) or raw.get("kind") not in _FIELDS:
        raise ActionError(f"action kind must be one of {', '.join(_FIELDS)}")
    kind = raw["kind"]
    fields = _FIELDS[kind]
    if kind == "app" and "set" in raw:      # an app is a whole `def` or a `set` of paths and their new values
        if "def" in raw:
            raise ActionError("app: give a whole 'def' or a 'set' of paths, not both")
        fields = ("name", "set")
    if kind == "build" and "from" in raw:      # a .tas file instead of Tiny C
        if "source" in raw:
            raise ActionError("build: give 'source' (Tiny C) or 'from' (a .tas file), not both")
        fields = ("name", "from")
    _refuse_unknown_keys(kind, raw, fields)
    args = {}
    for f in fields:
        v = raw.get(f)
        if f in _OBJECTS and f != "payload" and not (isinstance(v, dict) and v):
            raise ActionError(f"{kind}: '{f}' must be a non-empty object")
        if f not in _OBJECTS and (not isinstance(v, str) or not v.strip()):
            raise ActionError(f"{kind}: '{f}' must be a non-empty string")
        args[f] = v
    for f in _OPTIONAL.get(kind, ()):
        if isinstance(raw.get(f), str):
            args[f] = raw[f]
    if kind == "run":
        cmd = args["cmd"].strip()
        if not cmd.isprintable() or len(cmd.encode()) > MAX_CMD:     # refused, not cleaned: what the user is shown must be what runs
            raise ActionError(f"run: cmd must be one line of at most {MAX_CMD} bytes, printable only (no control, zero-width or direction character, no tab)")
        args["cmd"] = cmd
    elif kind == "build":
        if not TOOL_NAME.fullmatch(args["name"]) or args["name"] in RESERVED:
            raise ActionError("build: name must match [a-z][a-z0-9_]{0,11} and not be reserved")
        if "from" in args:
            if not FROM_PATH.fullmatch(args["from"]):
                raise ActionError("build: 'from' is the path of a .tas file: letters, digits and _ . / - only, at most 200 characters")
        elif not args["source"].isascii() or len(args["source"]) > MAX_SOURCE:
            raise ActionError(f"build: source must be ASCII and at most {MAX_SOURCE} bytes")
    elif kind in ("remove_tool", "rename_tool"):
        if not TOOL_REF.fullmatch(args["name"]):
            raise ActionError(f"{kind}: name is not the name of a command")
        if kind == "rename_tool" and not TOOL_NAME.fullmatch(args["to"]):
            raise ActionError("rename_tool: 'to' must match [a-z][a-z0-9_]{0,11}")
    elif kind == "ui":
        try:
            args["payload"] = validate_payload(args["payload"])
        except UIError as e:
            raise ActionError(f"ui: {e}") from None
    elif kind == "fetch" and "out" in raw and not (isinstance(raw["out"], str) and raw["out"].strip()):
        raise ActionError("fetch: 'out' must be a file path")
    elif kind == "persist" and len(args["text"].encode()) > MAX_DOC:
        raise ActionError(f"persist: text is over {MAX_DOC} bytes")
    elif kind in UI_KINDS:
        _ui_action(kind, args)
    if kind == "use":
        args["do"] = [raw["do"]] if isinstance(raw.get("do"), str) else raw.get("do")      # (any JSON value: `Cockpit._do_use` checks it, so a bad one does not void the answer beside it)
    return Action(kind, args)


def _refuse_unknown_keys(kind, raw, fields):
    """A key the kind does not take is refused, never dropped: a dropped one is a change the brain believes it made."""
    known = {"kind", *fields, *_OPTIONAL.get(kind, ()), *_EXTRA.get(kind, ())}
    bad = [k for k in raw if k not in known]
    if not bad:
        return
    k = bad[0]
    if kind == "app" and k in apps.TOP:      # a key of the definition, put beside 'set' instead of inside it
        raise ActionError(f"app: '{k}' is a key of the app, not of the action: put it inside 'set' ({{\"set\": {{\"{k}\": ...}}}}) or inside 'def'; nothing was changed")
    takes = sorted(known - {"kind"} | set(_ALTERNATES.get(kind, ())))
    raise ActionError(f"{kind}: unknown key '{k}'; this action takes {', '.join(takes)}; nothing was changed")


def _ui_action(kind, args):
    if "name" in args and not APP_NAME.fullmatch(args["name"]):
        raise ActionError(f"{kind}: an app name is a lowercase letter and up to 15 letters, digits or _")
    body = args.get("def", args.get("set"))
    try:
        size = len(json.dumps(body, allow_nan=False)) if body is not None else 0
        if size <= MAX_DOC and kind == "app" and "def" in args:
            apps.validate_app(args["def"])
    except (ValueError, RecursionError) as e:     # an AppError, and a value that is not plain JSON
        raise ActionError(f"{kind}: {e}") from None
    if size > MAX_DOC:
        raise ActionError(f"{kind}: more than {MAX_DOC} characters")
    if kind == "app" and "set" in args and not all(_PATH.fullmatch(p) for p in args["set"]):
        raise ActionError("app: each key of 'set' is a path of keys and list indexes joined by dots, like view.1.columns")


def parse_reply(text) -> Reply:
    obj = _json_object(text)
    say, actions = obj.get("say") or "", obj.get("actions") or []
    if not isinstance(say, str) or not isinstance(actions, list):
        raise ActionError('"say" must be a string and "actions" a list')
    if len(actions) > MAX_ACTIONS:
        raise ActionError(f"at most {MAX_ACTIONS} actions per answer")
    return Reply(say, tuple(validate(a) for a in actions), more=obj.get("more") is True and bool(actions))
