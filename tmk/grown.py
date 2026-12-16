"""Managing grown commands as names (#32): remove, rename and replace them in the journal's entries. Pure: no engine, no I/O.

The kernel runs the FIRST splice of a name, and `tc -n NAME` starts the function called NAME, else `main`, else the last function. So a
rename changes the frame's header (the checksum covers the instructions, not the name) and the stored source, so that a later rebuild of
the renamed tool still starts the same function; a removal drops every entry of the name (a journal may hold one twice).
plan() decides all of it on names alone, before anything is compiled; Runtime.edit_tools() compiles what has no frame yet and swaps once."""

from __future__ import annotations

import re

from .actions import TOOL_NAME
from .dialect import command_spans
from .manifest import TEXT_MAX
from .tas import rename_frame

_TYPES = ("int", "char", "void")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TOKEN = re.compile(r"""//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|[A-Za-z_][A-Za-z0-9_]*|[0-9][A-Za-z0-9_]*|\s+|.""",
                    re.DOTALL)


def _tokens(source):
    """The source as a list of text pieces that join back to it: identifiers, strings, char literals, comments, and everything else."""
    return _TOKEN.findall(source)


def _is_ident(tok):
    return _IDENT.fullmatch(tok) is not None


def _functions(toks):
    """The names of the functions tc sees: a definition or a prototype at brace depth 0, `int|char|void [*] name (`. A call in a global
    initialiser (`int n = strlen("abc");`) is not one."""
    found, depth, prev = set(), 0, ""
    for i, t in enumerate(toks):
        if t.isspace() or t.startswith(("//", "/*")):
            continue
        if t == "{":
            depth += 1
        elif t == "}":
            depth -= 1
        elif depth == 0 and _is_ident(t) and prev in _TYPES:
            j = i + 1
            while j < len(toks) and (toks[j].isspace() or toks[j].startswith(("//", "/*"))):
                j += 1
            if j < len(toks) and toks[j] == "(":
                found.add(t)
        if t != "*":      # a pointer star between the type and the name
            prev = t
    return found


def _fresh(name, used):
    while name in used:
        name += "_"
    return name


def renamed_source(source, old, new):
    """The Tiny C `source` of the tool `old`, so that `tc -n new` starts the same function as `tc -n old` did. The function called `old`
    becomes `main` (any name is a legal tool name, but not every name is a legal function name: `while`, `puts`), and a `main` already
    there gets a fresh name; a function called `new` (it would be started instead) gets a fresh name. A fresh name is the name plus `_`
    until it is unused. Only whole identifier tokens change, never strings or comments, and a variable that is called like the tool
    is not a function (`int main() { int lines = 0; ...`)."""
    toks = _tokens(source)
    funcs = _functions(toks)
    used = {t for t in toks if _is_ident(t)} | {old, new, "main"}
    ren = {}
    if old in funcs and old != "main":
        ren[old] = "main"
        ren["main"] = _fresh("main", used)     # main as a variable too: it is renamed everywhere, so the program means the same
    if new in funcs and new != "main":
        ren[new] = _fresh(new, used | set(ren.values()))
    return "".join(ren.get(t, t) for t in toks) if ren else source


def _put(entries, name, entry):
    """`entries` with the first entry of `name` replaced by `entry` (in place: the position is its splice order) and the dead repeats dropped."""
    first = next(i for i, e in enumerate(entries) if _of(e, name))
    return [entry if i == first else e for i, e in enumerate(entries) if i == first or not _of(e, name)]


def owns_name(entry):
    """True for a tool entry that wins over a /src/NAME.c at a Base ROM change: it has its own source (it was built by a brain or by edit_tools),
    or its own assembly (`build {from}`), or it was renamed (a typed `tas` tool has no source, so plan() marks the rename). Used by evolve.refresh_code and rebuild_user_code."""
    return entry.get("kind") != "wfs" and bool(entry.get("source") or entry.get("asm") or entry.get("renamed"))


def replaceable(entry):
    """A tool of a pack of tmk's own repo (built by the host or `:pack add NAME`), not of an outside pack (web)."""
    return bool(entry.get("shipped")) and not entry.get("web")


def _of(entry, name):
    """True for a tool entry (tas or text, not a persisted file) called `name`."""
    return entry.get("kind") != "wfs" and entry.get("name") == name


def plan(entries, edits, base):
    """(the entries after the edits, "") or (None, what is refused). `entries`: the journal; `base`: every name that is never touched (the
    kernel's own commands and the reserved ones: Runtime.base_names()). The edits run in order on a copy, so a delete frees a name for a
    later rename, a rename chain or a swap of two names through a third works, and a tool built earlier in the list can be renamed or
    removed. Edits: ("remove", name), ("rename", old, new), ("build", name, source) or ("build", name, None, usage, tag, asm) for a tool made from assembly text (`build {from}`: no source, its own `asm`).
    A build of a new name appends an entry that has no frame yet; a build of a grown name replaces it in place, and keeps none of its tags:
    the entry is the source, the usage and the tag of the edit only. A rename keeps every key of the entry (its usage under the new name, or the new name alone when it has none, the
    `web` tag, a key a later feature adds).
    A tool of a pack (`:compile` and `:pack remove` go by that tag) can be removed, not renamed or replaced, except one of a pack of tmk's own repo (`replaceable`): a build
    of that name replaces it, with none of its tags. An older text tool can be removed or replaced."""
    cur = [dict(e) for e in entries]

    def grown(name):
        return next((e for e in cur if _of(e, name)), None)
    for edit in edits:
        verb, *names = edit
        name = names[0]
        e = grown(name)
        for n in names[:2 if verb == "rename" else 1]:
            if n in base and not (verb == "remove" and e is not None):   # a later Base ROM may have taken the name of an entry: only the entry goes
                return None, f"{n} is a base command or a reserved name: it cannot be removed, renamed or replaced"
        if verb == "build":
            if e is not None and "pack" in e and not replaceable(e):
                return None, f"{name} is a tool of the pack {e['pack']}: it can be removed, not replaced"
            if not TOOL_NAME.fullmatch(name):
                return None, f"{name!r} is not a tool name: [a-z][a-z0-9_]{{0,11}}"
            _, source, usage, tag, asm = (*names, *(None,) * 5)[:5]
            new = {"kind": "tas", "name": name, **({"source": source} if source is not None else {}), **({"asm": asm} if asm is not None else {}),
                   **({"usage": usage} if usage else {}), **(tag or {})}
            cur = _put(cur, name, new) if e is not None else [*cur, new]
            continue
        if e is None:
            return None, f"{name} is not a grown command: only grown commands can be removed or renamed"
        if verb == "remove":
            cur = [x for x in cur if not _of(x, name)]
        elif verb == "rename":
            to = names[1]
            if not TOOL_NAME.fullmatch(to):
                return None, f"{to!r} is not a tool name: [a-z][a-z0-9_]{{0,11}}"
            if to == name:
                return None, f"cannot rename {name} to itself"
            if grown(to) is not None:
                return None, f"cannot rename {name} to {to}: {to} is taken; to take its name, remove {to} first, in the same request"
            if "pack" in e:
                return None, f"{name} is a tool of the pack {e['pack']}: it can be removed, not renamed"
            if e.get("kind") != "tas":
                return None, f"{name} is an older tool without a frame: it can be removed, not renamed"
            moved = {**e, "name": to, "renamed": True}
            usage = e.get("usage")
            # The usage line starts with the tool's name. A tool with none gets its new name: with no usage in its entry the manifest would look
            # one up by name in the old description, and `remove aa, rename nou aa` would show the removed aa's.
            moved["usage"] = to + usage[len(name):] if isinstance(usage, str) and usage.split()[:1] == [name] else to
            if "frame" in e:
                moved["frame"] = rename_frame(e["frame"], to)
            if isinstance(e.get("source"), str):
                moved["source"] = renamed_source(e["source"], name, to)
            cur = _put(cur, name, moved)
        else:
            return None, f"unknown edit {verb!r}"
    return cur, ""


def reason(entries, edits):
    """What the edits did, for the changelog of user-code.tmk: "removed the tool htop; renamed the tool a to b; replaced the tool c; built the
    tool d", cut to the length a changelog line may have. Only tool names: no text of the user."""
    have, out = {e.get("name") for e in entries if e.get("kind") != "wfs"}, []
    for verb, *names in edits:
        if verb == "rename":
            out.append(f"renamed the tool {names[0]} to {names[1]}")
            have.discard(names[0])
            have.add(names[1])
        elif verb == "remove":
            out.append(f"removed the tool {names[0]}")
            have.discard(names[0])
        else:
            out.append(("replaced" if names[0] in have else "built") + f" the tool {names[0]}")
            have.add(names[0])
    text = "; ".join(out)
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 3] + "..."


def followed_commands(line, edits, skip=()):
    """(the kernel line or UI template with each command word followed through the edits, the command words an edit removed). A word follows a
    rename, once and in order, so a chain comes out right; a removed name stops following and stays as it is. Only a command word changes,
    never an argument or quoted text; the words in `skip` are never touched. A quoted word stays quoted: `"htop"x` is two words."""
    out, at, gone = [], 0, set()
    for a, b, word in command_spans(line):
        if word in skip:
            continue
        cur = word
        for verb, *names in edits:
            if cur is not None and verb != "build" and cur == names[0]:
                cur = None if verb == "remove" else names[1]
        if cur is None:
            gone.add(word)
        elif cur != word:
            out += [line[at:a], f'"{cur}"' if line[a] == '"' else cur]
            at = b
    return "".join(out) + line[at:], gone


def renamed_command(line, old, new):
    """A kernel line (or a UI callback's template) with the command `old` run as `new`."""
    return followed_commands(line, [("rename", old, new)])[0]
