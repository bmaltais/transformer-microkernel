"""Declarative UI payloads: what a tool or a brain turn emits to draw on the canvas.

Payload: {"title": str, "blocks": [block, ...]}. Block types:
  text    {"text"}
  table   {"columns": [str], "rows": [[scalar]], "on_row"?: callback, "activate"?: "click"|"double"}
  chart   {"kind": "bar"|"line", "labels": [str], "series": [{"name", "values": [number]}]}
  form    {"fields": [{"name", "label"?, "type": "text"|"number"|"select"|"checkbox", "options"?, "value"?}],
           "submit": callback, "submit_label"?}
  button  {"label", "on_click": callback}
  image   {"src": "data:image/...;base64,...", "alt"?}
  html    {"html": str, "callbacks"?: {name: callback}}     runs in a sandboxed iframe; may only call its named callbacks
  display {"text", "sub"?, "align"?: "left"|"center"|"right"}     one large value
  meters  {"items": [{"label", "value": 0..1 or null, "text"?, "tone"?}]}
  buttons {"columns"?: 1..12, "items": [{"label", "on_click": callback, "tone"?, "span"?}], "variant"?: "flat", "align"?: "left"}     a click runs the callback of that item;
           flat: no box until hover or focus; left: each button as wide as its label, packed from the left, wrapping (default: a box each, the columns shared out)
  pane    {}     an app's only (a card with one is refused): a column. The blocks after it, up to the next pane, stack in it; columns stand side by side while their
           spans fit in 12, else the next one starts a row; blocks before the first pane are one full-width area. "span" is the column's width, "show" hides it and its blocks
  tree    {"items": [{"id", "label", "icon"?, "depth"?, "expanded"?}], "selected"?, "on_click"?, "on_toggle"?}     an app's only (a card with one is refused, as for a pane: the app owns what is open, and a card has no state to keep it in; a
           card's table does call run/ask templates, but a tree's whole use is on_toggle): see tmk/apps.py. A frame holds only the items in sight (the host leaves out
           those under an item with "expanded": false); its "selected" is the index of an item
Any block may carry "span": 1..12 (width on a 12-column row); text, display, button, meter and buttons items "tone": accent ok warn err dim;
chart "height": s m l and "max": number.
Callback: {"run": "<command template>"} (local, no brain) or {"ask": "<prompt template>"} (a brain turn). Templates
name values as {field}; a table row gives {0}, {1}, ... and {column}. resolve_callback() fills them in.

A table's "activate" (with on_row) says how many clicks run it, in both frontends: "click" one, "double" (the default) two. An app's table also has on_select (one click) and on_open (double-click or Enter) instead of on_row, rows that are
{"id", "cells"} (the id is never drawn), and "selected" (the id of the row to highlight): see tmk/apps.py. Its frame carries "ids" (one per row, None where a row
has none) and "selected" (the row's index), and a payload loses any of the four it has.

A tool prints a payload as one line: "UI1 " + JSON (find_payload)."""

from __future__ import annotations

import json
import re

MAX_BYTES = 256 * 1024
MAX_BLOCKS, MAX_ROWS, MAX_FIELDS, MAX_ITEMS = 32, 1000, 32, 256
MAX_DEPTH = 16          # the deepest item of a tree
# the icons of a tree item: the one list of names (the page draws each as an SVG, tmk/web/blocks.js; the terminal as one plain glyph, tmk/tui_blocks.py); a test holds the three together
TREE_ICONS = ("folder", "folder-open", "file", "text", "image", "audio", "video", "code", "archive", "app", "home", "star", "search", "settings", "trash", "warning")
TREE_ITEM = {"id", "label", "icon", "depth", "expanded"}
MAX_SAFE = 2 ** 53 - 1          # the largest whole number the page keeps exactly: two ids above it would be one row there
TONES = ("accent", "ok", "warn", "err", "dim")
# the keys of each block type: an app definition is checked against them strictly (tmk/apps.py), a payload is not
BLOCK_KEYS = {
    "text": {"text", "tone"}, "display": {"text", "sub", "align", "tone"}, "table": {"columns", "rows", "on_row", "activate", "on_select", "on_open", "selected", "height"},
    "chart": {"kind", "labels", "series", "height", "max"}, "form": {"fields", "submit", "submit_label"}, "button": {"label", "on_click", "tone"},
    "image": {"src", "alt"}, "html": {"html", "callbacks"}, "meters": {"items"}, "buttons": {"columns", "items", "variant", "align"}, "pane": set(),
    "tree": {"items", "selected", "on_click", "on_toggle", "height"},
}
MARK = "UI1 "
_SLOT = re.compile(r"\{([A-Za-z0-9_ -]{1,40})\}")
_IMG = re.compile(r"^data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]+$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_PLAIN = re.compile(r"^[^;|<>&\"\\#]*$")      # value characters that cannot change the shape of a kernel shell line: such a value goes in as it is
_BREAK = " \t|><&"                              # the characters that end a word in the kernel's shell (kernel/microkernel.c `ends_word`); `;` and a newline end the segment


class UIError(ValueError):
    pass


def _need(ok, why):
    if not ok:
        raise UIError(why)


def _scalar(v):
    return v is None or isinstance(v, (str, int, float, bool))


def _strs(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _callback(cb, where, app=False):
    if app:     # an app's block calls one of its own handlers by name, with plain values; it names no command
        _need(isinstance(cb, dict) and set(cb) <= {"on", "with"} and isinstance(cb.get("on"), str) and 0 < len(cb["on"]) <= 24,
              f'{where}: callback must be {{"on": handler, "with"?: [values]}}')
        w = cb.get("with", [])
        _need(isinstance(w, list) and len(w) <= 8 and all(_scalar(x) and (not isinstance(x, str) or len(x) <= 400) for x in w), f"{where}: 'with' is a list of at most 8 values")
        return
    _need(isinstance(cb, dict) and len(cb) == 1 and next(iter(cb)) in ("run", "ask"), f'{where}: callback must be {{"run": ...}} or {{"ask": ...}}')
    v = next(iter(cb.values()))
    _need(isinstance(v, str) and v.strip() and "\n" not in v and len(v) <= 500, f"{where}: callback template must be one non-empty line")


def _tone(o, w):
    _need(o.get("tone") is None or o["tone"] in TONES, f"{w}: tone must be one of {', '.join(TONES)}")


def _int_in(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


# what each field of a tree item may hold, in one place for the definition (a literal), the frame's item and the payload: (the test of a value, the end of its sentence)
TREE_FIELD = {
    "id": (lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool) and not (isinstance(v, int) and abs(v) > MAX_SAFE),
           f"a number or text (a whole number at most {MAX_SAFE}: the page cannot tell larger ones apart)"),
    "icon": (lambda v: v is None or v in TREE_ICONS, f"one of {', '.join(TREE_ICONS)}"),
    "depth": (lambda v: v is None or _int_in(v, 0, MAX_DEPTH), f"a whole number from 0 to {MAX_DEPTH}"),
    "expanded": (lambda v: v is None or isinstance(v, bool), "true or false"),
}


def tree_item_fault(it, fields=TREE_FIELD, skip=lambda v: False):
    """(the name, what it may be) of the first of `fields` of the tree item `it` that breaks its rule, else None. A value for which `skip(v)` is true is not judged (an
    expression of a definition: it is checked when it is drawn)."""
    for k in fields:
        if k in it and not skip(it[k]) and not TREE_FIELD[k][0](it[k]):
            return k, TREE_FIELD[k][1]
    return None


def table_keys(b, w):
    """UIError unless a table's `activate` is click or double and goes with on_row, and on_select and on_open come without on_row."""
    _need("activate" not in b or b["activate"] in ("click", "double") and b.get("on_row") is not None, f'{w}: activate is "click" or "double" and needs on_row')
    _need(b.get("on_row") is None or b.get("on_select") is None and b.get("on_open") is None, f"{w}: on_select and on_open are used instead of on_row, not with it")


def _block(b, i, app=False):
    _need(isinstance(b, dict), f"block {i} is not an object")
    t, w = b.get("type"), f"block {i} ({b.get('type')})"
    _need(t not in ("table", "tree") or b.get("height") in (None, "fill"), f'{w}: height is "fill" (the height that is left in a window), or left out')
    _need("span" not in b or _int_in(b["span"], 1, 12) or b["span"] is None and not app, f"{w}: span must be a whole number from 1 to 12")      # (an app's span is an expression that may give None: not a width)
    _need(not app or _int_in(b.get("id"), 0, 10_000), f"{w}: an app block needs its id")
    _need(not (app and t == "html"), f"{w}: an app cannot show html")
    if t in ("text", "display", "button"):
        _tone(b, w)
    if t == "text":
        _need(isinstance(b.get("text"), str), f"{w}: text must be a string")
    elif t == "display":
        _need(isinstance(b.get("text"), str) and isinstance(b.get("sub", ""), str), f"{w}: text and sub must be strings")
        _need(b.get("align", "left") in ("left", "center", "right"), f"{w}: align must be left, center or right")
    elif t == "meters":
        items = b.get("items")
        _need(isinstance(items, list) and len(items) <= MAX_ITEMS, f"{w}: items must be a list of at most {MAX_ITEMS}")
        for m in items:
            _need(isinstance(m, dict) and isinstance(m.get("label"), str) and isinstance(m.get("text", ""), str), f"{w}: a meter needs a label")
            _need(m.get("value") is None or isinstance(m["value"], (int, float)) and not isinstance(m["value"], bool) and 0 <= m["value"] <= 1,
                  f"{w}: a meter value is a number from 0 to 1, or null")
            _tone(m, w)
    elif t == "buttons":
        items = b.get("items")
        _need(isinstance(items, list) and 1 <= len(items) <= MAX_ITEMS, f"{w}: 1 to {MAX_ITEMS} items")
        _need(b.get("columns") is None or _int_in(b["columns"], 1, 12), f"{w}: columns must be a whole number from 1 to 12")
        _need(b.get("variant") in (None, "flat") and b.get("align") in (None, "left"), f'{w}: variant is "flat" and align is "left"')
        for it in items:
            _need(isinstance(it, dict) and isinstance(it.get("label"), str) and it["label"], f"{w}: a button needs a label")
            _need(it.get("span") is None or _int_in(it["span"], 1, 12), f"{w}: span must be a whole number from 1 to 12")
            _tone(it, w)
            _callback(it.get("on_click"), w, app)
    elif t == "table":
        cols, rows = b.get("columns"), b.get("rows")
        _need(_strs(cols) and cols, f"{w}: columns must be a list of strings")
        _need(isinstance(rows, list) and len(rows) <= MAX_ROWS, f"{w}: rows must be a list of at most {MAX_ROWS}")
        _need(all(isinstance(r, list) and len(r) == len(cols) and all(map(_scalar, r)) for r in rows), f"{w}: every row needs {len(cols)} scalars")
        if not app:      # these mean something in the frame of an app only; a payload that has them is shown without, as it always was
            for k in ("on_select", "on_open", "selected", "ids"):
                b.pop(k, None)
        table_keys(b, w)
        for k in ("on_row", "on_select", "on_open"):
            if b.get(k) is not None:
                _callback(b[k], w, app)
        ids, sel = b.get("ids"), b.get("selected")
        _need(ids is None or isinstance(ids, list) and len(ids) == len(rows) and all(map(_scalar, ids)), f"{w}: ids is one value for each row")
        _need(sel is None or _int_in(sel, 0, len(rows) - 1), f"{w}: selected is the index of a row")
    elif t == "chart":
        _need(b.get("kind") in ("bar", "line"), f"{w}: kind must be bar or line")
        _need(b.get("height", "m") in ("s", "m", "l"), f"{w}: height must be s, m or l")
        _need(b.get("max") is None or isinstance(b["max"], (int, float)) and not isinstance(b["max"], bool) and 0 < b["max"] < 1e300, f"{w}: max must be a positive number")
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
        _callback(b.get("submit"), w, app)
    elif t == "button":
        _need(isinstance(b.get("label"), str) and b["label"], f"{w}: label must be a string")
        _callback(b.get("on_click"), w, app)
    elif t == "image":
        _need(isinstance(b.get("src"), str) and _IMG.match(b["src"]), f"{w}: src must be a base64 data:image URL (png, jpeg, gif, webp)")
    elif t == "html":
        _need(isinstance(b.get("html"), str) and b["html"], f"{w}: html must be a string")
        cbs = b.get("callbacks", {})
        _need(isinstance(cbs, dict), f"{w}: callbacks must be an object")
        for n, cb in cbs.items():
            _callback(cb, f"{w}.{n}")
    elif t == "tree" and app:      # (the frame of an app's tree: tmk/apps.py `_tree` has hidden what is under a closed item and found the selected one)
        items, sel = b.get("items"), b.get("selected")
        _need(isinstance(items, list) and len(items) <= MAX_ROWS, f"{w}: items must be a list of at most {MAX_ROWS}")
        for it in items:
            _need(isinstance(it, dict) and set(it) <= TREE_ITEM and "id" in it and isinstance(it.get("label"), str), f"{w}: an item is {{id, label, icon?, depth?, expanded?}}")
            if fault := tree_item_fault(it):
                raise UIError(f"{w}: {fault[0]} is {fault[1]}")
        _need(sel is None or _int_in(sel, 0, len(items) - 1), f"{w}: selected is the index of an item")
        for k in ("on_click", "on_toggle"):
            if b.get(k) is not None:
                _callback(b[k], w, app)
    elif t not in ("pane", "tree") or not app:      # a pane is a marker of an app's view and a tree needs an app to keep what is open: a card has no use for either
        raise UIError(f"block {i}: unknown type {t!r}")


def validate_payload(p, app=False) -> dict:
    """Returns the payload (a table of a payload without the keys that only an app's has), or raises UIError. app=True is the frame of an app (tmk/apps.py): its callbacks are {"on", "with"}
    (a handler of the app) instead of run/ask, every block carries its template "id", and html is refused."""
    _need(isinstance(p, dict), "payload must be an object")
    _need(isinstance(p.get("title"), str) and 0 < len(p["title"]) <= 80, "title must be 1 to 80 characters")
    bl = p.get("blocks")
    _need(isinstance(bl, list) and 1 <= len(bl) <= MAX_BLOCKS, f"1 to {MAX_BLOCKS} blocks")
    for i, b in enumerate(bl):
        _block(b, i, app)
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
    """The callback declared at blocks[block] (event = the name inside an html block, or the index of the item of a buttons block). UIError if there is none:
    a client can only trigger what the payload declared, never send its own command."""
    try:
        b = payload["blocks"][block]
    except (IndexError, TypeError, KeyError):
        raise UIError("no such block") from None
    if b["type"] == "buttons":      # the event is the index of the item
        items = b["items"]
        cb = items[event].get("on_click") if _int_in(event, 0, len(items) - 1) else None
    else:
        cb = (b.get("callbacks") or {}).get(event) if b["type"] == "html" else b.get({"table": "on_row", "form": "submit", "button": "on_click"}.get(b["type"], ""))
    if not cb:
        raise UIError("this block declares no such callback")
    return cb


def slots(template):
    """The names of the {slots} of a command or prompt template."""
    return _SLOT.findall(template)


def resolve_callback(cb, values) -> tuple[str, str]:
    """(kind, text) with {slots} filled. In a 'run' template a value with a space or a shell character (`; | < > & " \\ #`) is passed as one quoted word, as the
    kernel reads one, so form input ("pay #5 bill", "a b") works and can never add a second command or a redirection. That needs the slot to be a word of its own
    (or inside quotes already): glued to other text (`--to={x}`) such a value is refused, since a quote opens only at the start of a word."""
    kind, tpl = next(iter(cb.items()))

    def sub(m):
        if m.group(1) not in values:
            raise UIError(f"missing value for {{{m.group(1)}}}")
        v = values[m.group(1)]
        v = ("true" if v else "false") if isinstance(v, bool) else "" if v is None else str(v)
        if kind != "run":
            return v[:400].replace("\n", " ")
        if _CTRL.search(v):
            raise UIError(f"value of {{{m.group(1)}}} has control characters that are not allowed in a command")
        v = v[:400]
        plain = _PLAIN.match(v) is not None
        if plain and v and " " not in v:      # nothing to protect: one word, and no shell character
            return v
        quoted = v.replace("\\", "\\\\").replace('"', '\\"')
        inside, alone, starts = _slot_place(tpl, m.start(), m.end())
        if inside:
            return quoted
        if not v and not starts:
            return v      # an empty value after a word's first character takes nothing away from the word the template wrote
        if alone:
            return f'"{quoted}"' if v else v      # an empty value is no word (an absent argument), as it always was
        raise UIError(f"value of {{{m.group(1)}}} has characters that are not allowed in a command here: the slot must be a word of its own, or inside quotes and not right after a backslash, "
                      "for a value with a space or ; | < > & \" \\ or # (or an empty one) to be passed")
    return kind, _SLOT.sub(sub, tpl)


def _slot_place(tpl, start, end):
    """(inside quotes, a word of its own, at the start of a word) for the slot at tpl[start:end], read as the kernel reads a line: a `"` opens a quote only at the start of a word,
    inside quotes `\\"` and `\\\\` are escapes, and `;` ends a segment only outside them. A slot inside quotes right after a backslash of the
    template that escapes nothing is no safe place: that backslash and the one quoting puts first would read as one escaped backslash, and the quote
    would close."""
    quote, word, i, loose = False, True, 0, False
    while i < start:
        c = tpl[i]
        loose = False
        if quote:
            if c == "\\":
                if tpl[i + 1:i + 2] in ('"', "\\"):
                    i += 1
                else:
                    loose = True
            elif c == '"':
                quote, word = False, True
        elif c == '"' and word:
            quote = True
        else:
            word = c in _BREAK or c in ";\n"
        i += 1
    if quote:
        return not loose, False, False
    return False, word and (end >= len(tpl) or tpl[end] in _BREAK or tpl[end] in ";\n"), word
