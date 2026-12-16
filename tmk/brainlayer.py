"""brains.tmk: the brains the person adds while tmk runs, as files `/etc/brains/NAME` (tmk/osfiles.py): one JSON document in a TMK2 PACK layer (tmk/livelayer.py: change, undo, history row)

  {"subtype": "brains", "version": 1, "brains": {NAME: {KEY: VALUE, ..., "by": "user"|"host"|"brain:X", "over": {KEY: VALUE, ...}}}, "off": [NAME ...], "roles": {ROLE: [BRAIN|null, MODEL|null, EFFORT|null]}}

A file is the `key = value` lines of one `[[brain]]` table of brains.toml (a pasted table with its `[[brain]]` line works), checked as brains.toml is (`brains._brain_from`: an unknown key is an
error). The brains in use are brains.toml's, each replaced by the entry of the same name here, plus the new ones; /etc/brains/off (one name a line) hides one (hidden by the person's typed line or own click; shown again only by a typed line; never by a brain). Nothing migrates.
/etc/brains/roles (`parse_roles`) is lines `ROLE BRAIN|- MODEL|- EFFORT|-`: which brain, model and effort a role asks for (`-`: the tool `pick` decides, or the brain's own). It is the person's alone, a typed line (it chooses which brain gets a prompt).
An entry that stands over a brains.toml table keeps that table as it was when written (`over`): a key the writer did not change follows brains.toml afterwards (`merged`), so a line that only appends `effort` does not freeze the url.
`ENDPOINT` are the keys that decide where a prompt or a key goes, what runs and what is spent: only a line the person typed writes them (`Cockpit._brains_may`). An entry holds the NAME of a
variable or the PATH of a file for a key, never a key."""

from __future__ import annotations

import json
import re
import tomllib
from urllib.parse import urlsplit

from .brains import (
    _EFFORTS,
    _MODEL_NAME,
    AgentBrain,
    BrainError,
    CommandBrain,
    OpenAIBrain,
    _brain_from,
    _own_models,
)
from .livelayer import BY, LiveLayer, keys_in
from .manifest import Capability
from .requests import ROLE

NAME = "brains.tmk"
RESERVED = ("off", "roles", "agents")      # files of /etc/brains that are no brain
# The keys that decide where a prompt (and a key) goes, what program runs and what is spent: adding a brain changes them all.
ENDPOINT = frozenset({"kind", "url", "command", "exe", "profile", "api_key_env", "api_key_file", "local", "cost", "accept_reads", "start"})
MAX_BRAINS, TEXT_MAX = 32, 4096
MAX_ROLES = 16
VERBS = ("run", "fetch", "open", "ask", "call", "start", "stop")      # the request verbs: never a role, so a typed `@run` stays what it was
UNUSED = ("sleep", "image", "vision")      # named by the design, used by no caller yet: sleep asks the brain that answered the line (a reflex must come out as it did awake)
USED = ("chat", "apps", "evolve")      # the roles tmk asks for: typed turns, an app's request, `:evolve`
ROLES_HEAD = f"# ROLE BRAIN MODEL EFFORT, a - lets pick (or the brain's own) decide. tmk asks for: {', '.join(USED)}. Any other name is yours: type @NAME and a line to use it.\n"
SUMMARY = "The brains you added, as files /etc/brains/NAME: lines of a [[brain]] table. Where a prompt or a key goes is written only by a line you typed."


def entry_table(name, entry):
    """The `[[brain]]` table of a layer entry, checked as brains.toml is; ValueError with one sentence when it is not one."""
    if name in RESERVED:
        raise ValueError(f"{name} is not a brain name: /etc/brains/{name} is a file of its own")
    if not isinstance(entry, dict) or not (isinstance(entry.get("by"), str) and BY.fullmatch(entry["by"])):
        raise ValueError(f"brain {name} needs by: user, host or brain:NAME")
    if not isinstance(entry.get("over", {}), dict):
        raise ValueError(f"brain {name}: over must be the table it stands over")  # noqa: TRY004 - a ValueError is the sentence for the user
    table = {"name": name, **{k: v for k, v in entry.items() if k not in ("by", "over")}}
    try:
        _brain_from(table, 0, set())
    except BrainError as e:
        raise ValueError(str(e)) from None
    return table


def _check(doc):
    keys_in("the document", doc, ("subtype", "version", "brains", "off", "roles"))
    brains, off = doc.get("brains"), doc.get("off")
    roles = doc.get("roles", {})
    if not isinstance(roles, dict) or len(roles) > MAX_ROLES:
        raise ValueError(f"roles must be an object of at most {MAX_ROLES} roles")
    for r, row in roles.items():
        role_row(r, row)
    if not isinstance(brains, dict) or len(brains) > MAX_BRAINS or not isinstance(off, list) or len(off) > MAX_BRAINS:
        raise ValueError(f"the document needs brains (an object of at most {MAX_BRAINS}) and off (a list of names)")
    for n, e in brains.items():
        entry_table(n, e)
    if len(set(off)) != len(off) or not all(isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", n) for n in off):
        raise ValueError("off must be a list of different brain names")


def _capabilities(doc):
    return (*(Capability("rule", f"brain {n}", f"cat /etc/brains/{n}", "a brain of your own") for n in sorted(doc["brains"])),
            *(Capability("rule", f"brain {n} off", "cat /etc/brains/off", "hidden") for n in sorted(doc["off"])),
            *(Capability("rule", f"role {r}", "cat /etc/brains/roles", "a role") for r in sorted(doc.get("roles", {}))))


def parse(name, text):
    """The table (without its name) that the text of /etc/brains/NAME says; ValueError when it is not lines of key = value."""
    if len(text) > TEXT_MAX:
        raise ValueError(f"/etc/brains/{name} is at most {TEXT_MAX} characters")
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"/etc/brains/{name} must be lines of key = value, as in a [[brain]] table of brains.toml ({e})") from None
    if set(doc) == {"brain"} and isinstance(doc["brain"], list) and len(doc["brain"]) == 1 and isinstance(doc["brain"][0], dict):
        doc = doc["brain"][0]      # a table pasted whole, with its [[brain]] line
    if "over" in doc:
        raise ValueError(f"/etc/brains/{name}: over is set by tmk, from brains.toml, and is not a line to write")
    if doc.pop("name", name) != name:
        raise ValueError(f"the name inside /etc/brains/{name} must be {name}: the file name is the brain's name")
    return doc


def role_row(role, row):
    """ValueError, one sentence, unless `role` and its row [brain or None, model or None, effort or None] are what /etc/brains/roles may hold (no value is echoed)."""
    if not (isinstance(role, str) and ROLE.fullmatch(role)):
        raise ValueError("a role is a lowercase word (letters, digits, _; up to 24) that starts with a letter")
    if role in VERBS:
        raise ValueError(f"{role} is a request verb, not a role name: pick another word")
    if role in UNUSED:
        raise ValueError(f"the role {role} is not used yet: {'sleep asks the brain that answered the line, so that a reflex comes out as it did awake' if role == 'sleep' else 'nothing in tmk asks for it'}")
    brain, model, effort = row if isinstance(row, (list, tuple)) and len(row) == 3 else (0, 0, 0)
    if not (brain is None or isinstance(brain, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", brain)) or not (model is None or isinstance(model, str) and _MODEL_NAME.fullmatch(model)) or not (effort is None or effort in _EFFORTS):
        raise ValueError(f"the role {role} is `{role} BRAIN MODEL EFFORT`: a brain name, a model name and an effort ({', '.join(_EFFORTS)}), each a - when it is left to pick")
    if model and brain is None:
        raise ValueError(f"the role {role} names a model but no brain: a model belongs to its brain")


def parse_roles(text):
    """{role: [brain, model, effort]} (None for a `-`) of the text of /etc/brains/roles: lines `ROLE BRAIN MODEL EFFORT` (the last words may be left out), `#` lines and blank lines ignored; ValueError, one sentence."""
    if len(text) > TEXT_MAX:
        raise ValueError(f"/etc/brains/roles is at most {TEXT_MAX} characters")
    roles = {}
    for n, line in enumerate(text.splitlines(), 1):
        words = line.split("#")[0].split()
        if not words:
            continue
        if len(words) > 4 or words[0] in roles:
            raise ValueError(f"/etc/brains/roles line {n}: {'a role is given once' if len(words) <= 4 else 'ROLE BRAIN MODEL EFFORT, no more words'}")
        row = [None if w == "-" else w for w in (words[1:] + ["-"] * 3)[:3]]
        try:
            role_row(words[0], row)
        except ValueError as e:
            raise ValueError(f"/etc/brains/roles line {n}: {e}") from None
        roles[words[0]] = row
    if len(roles) > MAX_ROLES:
        raise ValueError(f"/etc/brains/roles holds at most {MAX_ROLES} roles")
    return roles


def show_roles(roles):
    return ROLES_HEAD + "".join(f"{r} " + " ".join(w or "-" for w in row) + "\n" for r, row in roles.items())


def takes(brain, model, effort):
    """Why `brain` does not take what a role asks of it, or "": a command takes a model or an effort only at its `{model}` or `{effort}` word, an openai server only the models the person gave it (as `pick_answer` holds a tool to)."""
    if isinstance(brain, CommandBrain):
        no = [w for w, v in (("model", model), ("effort", effort)) if v and "{" + w + "}" not in brain.argv]
        return f"{brain.name} takes no {no[0]}: its command has no {{{no[0]}}} word" if no else ""
    if isinstance(brain, OpenAIBrain) and model and model not in _own_models(brain):
        return f"{brain.name} does not take the model {model}: give it one (a `model` or a `cost` table of /etc/brains/{brain.name})"
    return ""


def words(table):
    """Every text an entry holds (its key names, its string values, and the same in a table inside it: the models of a cost table), for the vault."""
    return [*map(str, table), *(v for v in table.values() if isinstance(v, str)), *(t for v in table.values() if isinstance(v, dict) for t in words(v))]


def endpoint(table):
    return {k: v for k, v in table.items() if k in ENDPOINT}


def _toml(v):
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k if re.fullmatch(r'[A-Za-z0-9_-]+', k) else json.dumps(k)} = {_toml(x)}" for k, x in v.items()) + " }"
    return json.dumps(v) if isinstance(v, (str, bool)) else repr(v)      # (a bool is JSON's true or false, as TOML's)


def show(table, source):
    """What `cat /etc/brains/NAME` prints: where the entry comes from, then its lines. A key is only ever a name or a path."""
    return f"# {source}\n" + "".join(f"{k} = {_toml(v)}\n" for k, v in table.items() if k != "name")


def said(table):
    """One sentence for what a brain's entry sends where: the host, the program, and the variable or file of the key (never the key)."""
    kind, key = table.get("kind"), table.get("api_key_env") or table.get("api_key_file")
    where = (f"prompts go to {u.hostname}{f':{u.port}' if u.port else ''}" if (u := urlsplit(table.get("url", ""))).hostname and kind == "openai"
             else f"runs the program {(table.get('command') or '').split(' ')[0]}" if kind == "command" else f"runs {table.get('exe') or table.get('profile') or 'claude'}")
    return f"{table['name']}: {where}; " + ("no key" if not key else f"the key is read from {'environment variable' if 'api_key_env' in table else 'the file'} {key}")


class BrainLayer(LiveLayer):
    """The brains.tmk of one state dir."""

    def __init__(self, state, base_abi):
        super().__init__(state, base_abi, NAME, "brains", {"brains": {}, "off": []}, _check, SUMMARY, _capabilities)


class Registry:
    """The brains in use: the tables of brains.toml with the layer's laid over them by name, the hidden ones left out. `brains()` builds each once and keeps it
    while its table is the same (what a brain learned about its server stays); `generation()` changes when the layer does."""

    def __init__(self, tables, layer, checks=None):
        self.toml, self.layer, self._made, self.checks = {t["name"]: t for t in tables}, layer, {}, checks      # `checks`: the folder where an agent CLI's tool check is kept (state dir)

    def generation(self):
        self.layer.poll()
        return self.layer.generation

    def roles(self):
        """{role: (brain, model, effort)} as /etc/brains/roles has it now, a field None when it is left to pick."""
        return {r: tuple(row) for r, row in self.layer.doc.get("roles", {}).items()}

    def entry(self, name, table, by):
        """The layer entry of `table` written by `by`: over the table of brains.toml of that name, as it is now, when there is one."""
        return {**table, "by": by, **({"over": {k: v for k, v in self.toml[name].items() if k != "name"}} if name in self.toml else {})}

    def tables(self):
        """{name: (table, where it comes from)}: brains.toml's in its order, an own entry in the place of the one it replaces, and the new ones after."""
        doc = self.layer.doc
        out = {n: (t, "brains.toml") for n, t in self.toml.items()}
        for n, e in doc["brains"].items():
            out[n] = (self.merged(n, e), f"your own entry ({e['by']})" + (", it replaces the one of brains.toml" if n in self.toml else ""))
        return {n: v for n, v in out.items() if n not in doc["off"]}

    def merged(self, name, entry):
        """The table of an entry: what its writer set, and for every other key what brains.toml says now (a key the entry has as `over` had it is the entry's no more than brains.toml's).
        The entry itself when brains.toml's change would not make a brain of it."""
        own, over = {k: v for k, v in entry.items() if k not in ("by", "over")}, entry.get("over")
        if name not in self.toml or over is None:
            return {"name": name, **own}
        now, gone = {k: v for k, v in self.toml[name].items() if k != "name"}, object()
        table = {"name": name, **{k: own.get(k, gone) if own.get(k, gone) != over.get(k, gone) else now.get(k, gone) for k in dict.fromkeys((*now, *own, *over))}}
        table = {k: v for k, v in table.items() if v is not gone}
        try:
            _brain_from(table, 0, set())
        except BrainError:
            return {"name": name, **own}
        return table

    def brains(self):
        made = {}
        for n, (t, _) in self.tables().items():
            key = json.dumps(t, sort_keys=True)
            if n in self._made and self._made[n][0] == key:
                made[n] = self._made[n]
                continue
            try:
                made[n] = (key, _brain_from(t, 0, set()))
                if isinstance(made[n][1], AgentBrain):
                    made[n][1].checks = self.checks
                    made[n][1].prewarm()
            except BrainError:      # (an entry that was valid when written: a brains.toml table that is not, was refused at the start)
                continue
        self._made = made
        return [b for _, b in made.values()]
