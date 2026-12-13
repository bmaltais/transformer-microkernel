"""Declarative UI payloads: what a tool or a brain turn emits to draw on the canvas.

Payload: {"title": str, "blocks": [block, ...]}. Block types:
  text    {"text"}
  table   {"columns": [str], "rows": [[scalar]], "on_row"?: callback}
  chart   {"kind": "bar"|"line", "labels": [str], "series": [{"name", "values": [number]}]}
  form    {"fields": [{"name", "label"?, "type": "text"|"number"|"select"|"checkbox", "options"?, "value"?}],
           "submit": callback, "submit_label"?}
  button  {"label", "on_click": callback}
  image   {"src": "data:image/...;base64,...", "alt"?}
  html    {"html": str, "callbacks"?: {name: callback}}     runs in a sandboxed iframe; may only call its named callbacks
Callback: {"run": "<command template>"} (local, no brain) or {"ask": "<prompt template>"} (a brain turn). Templates
name values as {field}; a table row gives {0}, {1}, ... and {column}. resolve_callback() fills them in.

A tool prints a payload as one line: "UI1 " + JSON (find_payload)."""

from __future__ import annotations

import json
import re

MAX_BYTES = 256 * 1024
MAX_BLOCKS, MAX_ROWS, MAX_FIELDS = 32, 1000, 32
MARK = "UI1 "
_SLOT = re.compile(r"\{([A-Za-z0-9_ -]{1,40})\}")
_IMG = re.compile(r"^data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]+$")
_ARG = re.compile(r"^[^\x00-\x1f\x7f;|<>&\"\\#]*$")   # value characters that cannot change the shape of a kernel shell line


class UIError(ValueError):
    pass


def _need(ok, why):
    if not ok:
        raise UIError(why)


def _scalar(v):
    return v is None or isinstance(v, (str, int, float, bool))


def _strs(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _callback(cb, where):
    _need(isinstance(cb, dict) and len(cb) == 1 and next(iter(cb)) in ("run", "ask"), f'{where}: callback must be {{"run": ...}} or {{"ask": ...}}')
    v = next(iter(cb.values()))
    _need(isinstance(v, str) and v.strip() and "\n" not in v and len(v) <= 500, f"{where}: callback template must be one non-empty line")


def _block(b, i):
    _need(isinstance(b, dict), f"block {i} is not an object")
    t, w = b.get("type"), f"block {i} ({b.get('type')})"
    if t == "text":
        _need(isinstance(b.get("text"), str), f"{w}: text must be a string")
    elif t == "table":
        cols, rows = b.get("columns"), b.get("rows")
        _need(_strs(cols) and cols, f"{w}: columns must be a list of strings")
        _need(isinstance(rows, list) and len(rows) <= MAX_ROWS, f"{w}: rows must be a list of at most {MAX_ROWS}")
        _need(all(isinstance(r, list) and len(r) == len(cols) and all(map(_scalar, r)) for r in rows), f"{w}: every row needs {len(cols)} scalars")
        if b.get("on_row") is not None:
            _callback(b["on_row"], w)
    elif t == "chart":
        _need(b.get("kind") in ("bar", "line"), f"{w}: kind must be bar or line")
        _need(_strs(b.get("labels")) and len(b["labels"]) <= MAX_ROWS, f"{w}: labels must be strings")
        ser = b.get("series")
        _need(isinstance(ser, list) and 1 <= len(ser) <= 8, f"{w}: 1 to 8 series")
        for s in ser:
            _need(isinstance(s, dict) and isinstance(s.get("name"), str) and isinstance(s.get("values"), list)
                  and len(s["values"]) == len(b["labels"])
                  and all(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e300 for v in s["values"]),
                  f"{w}: a series needs a name and one finite number per label")
    elif t == "form":
        fs = b.get("fields")
        _need(isinstance(fs, list) and 1 <= len(fs) <= MAX_FIELDS, f"{w}: 1 to {MAX_FIELDS} fields")
        for f in fs:
            _need(isinstance(f, dict) and isinstance(f.get("name"), str) and _SLOT.fullmatch("{" + f["name"] + "}"), f"{w}: bad field name")
            _need(f.get("type", "text") in ("text", "number", "select", "checkbox"), f"{w}: bad field type")
            _need(f.get("type") != "select" or (_strs(f.get("options")) and f["options"]), f"{w}: select needs options")
        _callback(b.get("submit"), w)
    elif t == "button":
        _need(isinstance(b.get("label"), str) and b["label"], f"{w}: label must be a string")
        _callback(b.get("on_click"), w)
    elif t == "image":
        _need(isinstance(b.get("src"), str) and _IMG.match(b["src"]), f"{w}: src must be a base64 data:image URL (png, jpeg, gif, webp)")
    elif t == "html":
        _need(isinstance(b.get("html"), str) and b["html"], f"{w}: html must be a string")
        cbs = b.get("callbacks", {})
        _need(isinstance(cbs, dict), f"{w}: callbacks must be an object")
        for n, cb in cbs.items():
            _callback(cb, f"{w}.{n}")
    else:
        raise UIError(f"block {i}: unknown type {t!r}")


def validate_payload(p) -> dict:
    """Returns the payload unchanged, or raises UIError."""
    _need(isinstance(p, dict), "payload must be an object")
    _need(isinstance(p.get("title"), str) and 0 < len(p["title"]) <= 80, "title must be 1 to 80 characters")
    bl = p.get("blocks")
    _need(isinstance(bl, list) and 1 <= len(bl) <= MAX_BLOCKS, f"1 to {MAX_BLOCKS} blocks")
    for i, b in enumerate(bl):
        _block(b, i)
    try:
        size = len(json.dumps(p, allow_nan=False).encode())
    except ValueError:
        raise UIError("payload is not plain JSON") from None
    _need(size <= MAX_BYTES, f"payload is over {MAX_BYTES} bytes")
    return p


def find_payload(stdout):
    """The first valid 'UI1 {json}' line of a tool's output, or None. A bad one raises UIError."""
    for ln in stdout.splitlines():
        if ln.startswith(MARK):
            try:
                return validate_payload(json.loads(ln[len(MARK):]))
            except UIError:
                raise
            except ValueError:
                raise UIError("UI1 line is not JSON") from None
    return None


def rewrite_runs(payload, fn):
    """A copy of the payload in which every command template of a "run" callback is fn(template): the way to keep a pinned or drawn UI
    true when a command is renamed. Nothing else changes."""
    def walk(v):
        if isinstance(v, dict):
            return {k: fn(x) if k == "run" and isinstance(x, str) else walk(x) for k, x in v.items()}
        return [walk(x) for x in v] if isinstance(v, list) else v
    return walk(payload)


def run_templates(payload):
    """Every command template of a "run" callback of the payload."""
    found = []
    rewrite_runs(payload, lambda t: found.append(t) or t)
    return found


def callback_of(payload, block, event=None):
    """The callback declared at blocks[block] (event = the name inside an html block). UIError if there is none:
    a client can only trigger what the payload declared, never send its own command."""
    try:
        b = payload["blocks"][block]
    except (IndexError, TypeError, KeyError):
        raise UIError("no such block") from None
    cb = (b.get("callbacks") or {}).get(event) if b["type"] == "html" else b.get({"table": "on_row", "form": "submit", "button": "on_click"}.get(b["type"], ""))
    if not cb:
        raise UIError("this block declares no such callback")
    return cb


def resolve_callback(cb, values) -> tuple[str, str]:
    """(kind, text) with {slots} filled. In a 'run' template a value may not carry shell metacharacters, so form
    input can never add a second command or a redirection."""
    kind, tpl = next(iter(cb.items()))

    def sub(m):
        if m.group(1) not in values:
            raise UIError(f"missing value for {{{m.group(1)}}}")
        v = values[m.group(1)]
        v = ("true" if v else "false") if isinstance(v, bool) else "" if v is None else str(v)
        if kind == "run" and not _ARG.match(v):
            raise UIError(f"value of {{{m.group(1)}}} has characters that are not allowed in a command")
        return v[:400].replace("\n", " ")
    return kind, _SLOT.sub(sub, tpl)
