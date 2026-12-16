"""A small TOML writer and patcher for the spec folder of an app (tmk/appspec.py), with no dependency (tomlkit is not one).

The files of a spec folder carry comments that explain the app (packs/apps/src/dock/style.toml), so an export must not regenerate them. `set_root`,
`set_table` and `set_blocks` change only what changed and keep every other line byte for byte:
  - a root key (`panel = "dock"`, `face = '''...'''`) is replaced where it stands;
  - a key of a table (`size = 56` under `[state]`) is replaced where it stands, one line or one value;
  - `[on.NAME]` blocks and `[[view]]` / `[[triggers]]` arrays are re-emitted whole (the comments inside the replaced lines are lost, and said so).
A new key or block goes where it belongs (root keys before the first table). `emit_file` writes a whole file for a new app. The writer takes the
values of a JSON document (what tmk/appspec.py compiles to), so a string, number, boolean, list or table; null has no TOML spelling.
Every result is checked by the caller: it compiles the folder and compares it with the definition."""

from __future__ import annotations

import json
import math
import re

DELETE = object()      # as a new value: take the key out
BARE = re.compile(r"[A-Za-z0-9_-]+")
HEADER = re.compile(r"^\s*(\[\[?)\s*(.+?)\s*\]\]?\s*(?:#.*)?$")
KEYLINE = re.compile(r"""^\s*(?:([A-Za-z0-9_-]+)|"([^"]*)"|'([^']*)')\s*=""")
PIECE = re.compile(r"""\"[^\"]*\"|'[^']*'|[^.\s]+""")


class TomlError(ValueError):
    """A value TOML cannot hold, or a file this module cannot patch: one plain sentence."""


# ---- writing ------------------------------------------------------------------------------------------------------------------------
def _key(k):
    return k if BARE.fullmatch(k) else _string(k)


def _string(s):
    return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")


def _scalar(v):
    if v is None:
        raise TomlError("null cannot be written in TOML")
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise TomlError("a number that is not finite cannot be written in TOML")
        return repr(v)
    return _string(v)


def value(v) -> str:
    """`v` on one line: a scalar, [list] or { inline = table }."""
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {value(x)}" for k, x in v.items()) + " }" if v else "{}"
    if isinstance(v, (list, tuple)):
        return "[ " + ", ".join(value(x) for x in v) + " ]" if v else "[]"
    return _scalar(v)


def _literal_block(s):
    """`s` as a multi-line literal string that reads back exactly, or None when it cannot be one."""
    if "\n" in s and "'''" not in s and not any(ord(c) < 32 and c not in "\n\t" or c == "\x7f" for c in s) and not s.endswith("'"):
        return "'''\n" + s + "'''"
    return None


def entry(k, v) -> str:
    """`k = v` as lines: a long text with new lines as a ''' block, a list that holds tables one item to a line, else one line."""
    if isinstance(v, str) and (block := _literal_block(v)) and len(v) > 60:
        return f"{_key(k)} = {block}\n"
    if isinstance(v, (list, tuple)) and any(isinstance(x, (dict, list, tuple)) for x in v) and len(value(v)) > 100:
        return f"{_key(k)} = [\n" + "".join(f"  {value(x)},\n" for x in v) + "]\n"
    return f"{_key(k)} = {value(v)}\n"


def _table(path, d):
    return f"[{'.'.join(map(_key, path))}]\n" + "".join(entry(k, v) for k, v in d.items())


def block(key, v) -> str:
    """The lines of one top-level key of a file: `key = scalar`, `[key]` and its entries, `[on.NAME]` blocks, or `[[key]]` blocks."""
    if isinstance(v, dict) and key == "on":
        return "\n".join(_table((key, n), h) for n, h in v.items()) if v else f"{_key(key)} = {{}}\n"
    if isinstance(v, dict):
        return _table((key,), v)
    if isinstance(v, (list, tuple)) and v and all(isinstance(x, dict) for x in v):
        return "\n".join(_table_array(key, x) for x in v)
    return entry(key, v)


def _table_array(key, d):
    return f"[[{_key(key)}]]\n" + "".join(entry(k, v) for k, v in d.items())


def _is_root(v, key):
    """Is `key = v` a line of the root (a plain value, `on = {}`), not a table or a list of tables?"""
    if isinstance(v, dict):
        return key == "on" and not v
    return not (isinstance(v, (list, tuple)) and v and all(isinstance(x, dict) for x in v))


def emit_file(part: dict, header="") -> str:
    """A whole file from {key: value}: the keys that are plain values first, then each table, with a blank line between."""
    roots = "".join(entry(k, v) for k, v in part.items() if _is_root(v, k))
    tables = [block(k, v) for k, v in part.items() if not _is_root(v, k)]
    return header + roots + ("\n" if roots and tables else "") + "\n".join(tables)


# ---- reading the places of a file ------------------------------------------------------------------------------------------------------
def _value_end(lines, i, col):
    """The index of the line where the value that starts at lines[i][col:] ends (it may be a ''' text or a list over many lines)."""
    depth, j, k, open_ = 0, i, col, None
    while j < len(lines):
        line = lines[j]
        while k < len(line):
            if open_:
                at = line.find(open_, k)
                while at > 0 and open_ == '"""' and line[at - 1] == "\\":
                    at = line.find(open_, at + 1)
                if at < 0:
                    k = len(line)
                    break
                k, open_ = at + 3, None
                continue
            c = line[k]
            if line.startswith(("'''", '"""'), k):
                open_, k = line[k:k + 3], k + 3
            elif c in "\"'":
                k += 1
                while k < len(line) and line[k] != c:
                    k += 2 if c == '"' and line[k] == "\\" else 1
                k += 1
            elif c in "[{":
                depth, k = depth + 1, k + 1
            elif c in "]}":
                depth, k = depth - 1, k + 1
            elif c == "#":
                break
            else:
                k += 1
        if not open_ and depth <= 0:
            return j
        j, k = j + 1, 0
    return len(lines) - 1


def _units(text):
    """(lines, units): each unit is {path, header, start, end, keys: [(name, start, end)]}, the lines [start, end) of a root key or of a table header with its keys.
    Comments and blank lines between units belong to no unit."""
    lines = text.splitlines(keepends=True)
    units, i = [], 0
    while i < len(lines):
        line = lines[i]
        if (m := HEADER.match(line)) and not KEYLINE.match(line):
            path = tuple(p.strip("\"'") for p in PIECE.findall(m[2]))
            units.append({"path": path, "header": True, "array": m[1] == "[[", "start": i, "end": i + 1, "keys": []})
            i += 1
        elif m := KEYLINE.match(line):
            name = next(g for g in m.groups() if g is not None)
            end = _value_end(lines, i, m.end()) + 1
            if units and units[-1]["header"]:
                units[-1]["keys"].append((name, i, end))
                units[-1]["end"] = end
            else:
                units.append({"path": (name,), "header": False, "array": False, "start": i, "end": end, "keys": []})
            i = end
        else:
            i += 1
    return lines, units


def _comments(lines, a, b):
    """How many comment lines of lines[a:b] stand outside a text (a unit's own words: what a re-emit would lose)."""
    n, inside = 0, None
    for line in lines[a:b]:
        if inside:
            inside = None if inside in line else inside
        elif line.lstrip().startswith("#"):
            n += 1
        elif (m := re.search(r"('''|\"\"\")", line)) and line.count(m[1]) == 1:
            inside = m[1]
    return n


def _insert(lines, new, root):
    """Put the text `new` where a root key (after the last one, else before the first table's own comments) or a table (at the end) belongs."""
    new = new if new.endswith("\n") else new + "\n"
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    if not root:
        lines.extend([*(["\n"] if lines and lines[-1].strip() else []), new])
        return
    _, units = _units("".join(lines))
    roots = [u for u in units if not u["header"]]
    if roots:
        at = roots[-1]["end"]
    else:
        at = next((u["start"] for u in units if u["header"]), len(lines))
        while at > 0 and (not lines[at - 1].strip() or lines[at - 1].lstrip().startswith("#")):
            at -= 1
    after_table = at < len(lines) and HEADER.match(lines[at]) and not roots
    lines[at:at] = [new, *(["\n"] if after_table else [])]


def _splice(lines, units, new, root):
    """Replace the units by the text `new` (empty: remove them): in place when `new` is of the same shape as the first one (a root key or a table), else the old go and `new` is
    put where it belongs. Returns the comment lines that were in the old."""
    lost = sum(_comments(lines, u["start"], u["end"]) for u in units)
    same = bool(units) and (not units[0]["header"]) == root
    for u in reversed(units[1:] if same and new else units):
        a, b = u["start"], u["end"]
        while b < len(lines) and not lines[b].strip():      # the blank lines after it go with it, so the ones that were between two units stay one
            b += 1
        if b == len(lines):                                 # nothing follows (end of file): the blank lines before it go instead
            while a > 0 and not lines[a - 1].strip():
                a -= 1
        del lines[a:b]
    if same and new:
        lines[units[0]["start"]:units[0]["end"]] = [new if new.endswith("\n") else new + "\n"]
    elif new:
        _insert(lines, new, root)
    return lost


def _under(units, prefix):
    return [u for u in units if u["path"][:len(prefix)] == prefix]


# ---- patching -----------------------------------------------------------------------------------------------------------------------
def set_root(text, key, new):
    """`text` with the root key `key` set to `new` (or taken out: DELETE); (text, comment lines lost). A key that is a table or a list of tables is `set_blocks`."""
    lines, units = _units(text)
    mine = _under(units, (key,))
    lost = _splice(lines, mine, "" if new is DELETE else block(key, new), new is DELETE or _is_root(new, key))
    return "".join(lines), lost


def set_blocks(text, key, new, name=None):
    """`text` with every block of `key` (`[key]`, `[[key]]` items, or with `name` the one `[key.name]`) replaced by `new`'s: a list of tables, a table, or DELETE."""
    lines, units = _units(text)
    prefix, root = (key,) if name is None else (key, name), False
    mine = _under(units, prefix)
    if new is DELETE:
        text_ = ""
    elif name is None:
        text_ = block(key, new)
        root = _is_root(new, key)
    else:
        text_ = _table(prefix, new)
    lost = _splice(lines, mine, text_, root)
    return "".join(lines), lost


def set_table(text, table, changes):
    """`text` with the keys of `[table]` changed as {key: new value or DELETE}, each in place where it stands; a new key goes at the end of the table. (text, comment lines lost).
    A table that does not exist, or one with sub-tables, is written whole by `set_blocks` from what the caller gives (`rewrite`)."""
    lines, units = _units(text)
    mine = [u for u in units if u["path"] == (table,) and u["header"]]
    if len(mine) != 1 or any(len(u["path"]) > 1 and u["path"][0] == table for u in units):
        raise TomlError(f"[{table}] cannot be patched in place")
    for k, new in changes.items():
        _, units = _units("".join(lines))
        u = next(u for u in units if u["path"] == (table,) and u["header"])
        found = [(a, b) for name, a, b in u["keys"] if name == k]
        if len(found) > 1:
            raise TomlError(f"[{table}] has {k} twice")
        if found:
            a, b = found[0]
            lines[a:b] = [] if new is DELETE else [entry(k, new)]
        elif new is not DELETE:
            lines[u["end"]:u["end"]] = [entry(k, new)] if lines[u["end"] - 1].endswith("\n") else ["\n", entry(k, new)]
    return "".join(lines), 0
