"""The look, the keys, the desktop, the elements, the skills and the apps as files of the OS: /etc/style/KEY, /etc/keys/KEY, /etc/desk/{layout,autostart}, /components/NAME/{element.md,element.css,element.js}, /skills/NAME/{skill.md,ref/...}, /etc/brains/NAME
(a file `off` in a folder turns the entry off) and /sys/ui/NAME/definition. `echo dark > /etc/style/theme` restyles, `rm` puts the default back, `rm -r /components/NAME` deletes an element of
your own (a shipped one is turned off). The layers stay the only copy, so `:undo` needs nothing here. A line writes into a box (`uifiles.Place`); after it the cockpit hands what it wrote to
`Folder.apply`: one change of the layer for each folder (an undo row, validation) or ValueError with the layer's sentence, and the line fails. Every folder is asked with `dry` first: all or nothing."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import NamedTuple

from . import brainlayer as bl
from . import components as complib
from . import skills as skilllib
from . import style
from .security import Trust


class Folder(NamedTuple):
    names: Callable | None     # the paths of its files (None: /sys/ui, a mount of its own)
    text: Callable | None      # (text, trust) of a path
    apply: Callable            # ({path: text, None for a removed file}, who, dry, web): change the layer or ValueError; `dry` only checks; `web`: web text shaped the line
    code: bool = False         # runs in every face or is read as instructions: never from web text
    free: bool = False         # its own writer says who may write it (the level): the OS-file rule of the cockpit does not hold it


def _style(desk) -> Folder:
    def apply(writes, by, dry, web):
        if patch := style.patch_of({k: t for k, t in writes.items() if k != "accent"}):
            desk.style.configure(patch, by, dry)
        if "accent" in writes:
            word = None if style.blank(writes["accent"]) else writes["accent"].strip()
            hue = int(word) if word and word.isascii() and word.isdigit() else word      # (the layer says what a hue is)
            desk.components.change(lambda doc: doc.pop("accent", None) if hue is None else doc.__setitem__("accent", hue), by, f"style: accent {'default' if hue is None else hue}", dry=dry)

    def text(name):
        desk.components.poll()
        return (style.value(desk.style.doc, name) if name != "accent" else str(desk.components.doc.get("accent", "default"))) + "\n", None
    return Folder(lambda: [*style.SETTINGS, "accent"], text, apply)


def _keys(desk) -> Folder:
    def apply(writes, by, dry, web):
        desk.ui.configure({"keys": {k: None if style.blank(t) else t.strip() for k, t in writes.items()}}, by, dry)
    return Folder(lambda: sorted(desk.ui.keys()), lambda name: (desk.ui.keys().get(name, "none") + "\n", None), apply)


def _desk_config(desk) -> Folder:
    """/etc/desk/layout (desktop | split: how the page lays out the windows) and /etc/desk/autostart (the apps that open at start, a word each, `pin:NAME` too): `rm` or an empty file is the default."""
    text = {"layout": lambda: desk.ui.config["layout"]["web"], "autostart": lambda: "\n".join(desk.ui.config["autostart"])}

    def apply(writes, by, dry, web):
        if set(writes) - set(text):
            raise ValueError("/etc/desk has the files layout and autostart")
        patch = {k: None if style.blank(t) else t.split() for k, t in writes.items()}
        desk.ui.configure({**patch, **({"layout": {"web": " ".join(patch["layout"] or []).lower() or None}} if "layout" in patch else {})}, by, dry)
    return Folder(lambda: list(text), lambda name: (text[name]() + "\n", None), apply)


def _fields(entry):
    """What an element or a skill is, as its layer keeps it: not its name, who made it, or its switches."""
    return {k: v for k, v in vars(entry).items() if v and k not in ("name", "own", "on", "by")}


def _named(items, layer, key, label, parse, view=lambda o: o) -> Folder:
    """A folder of entries (`items()`: {name: Element or Skill}, on or off) kept in `layer.doc[key]`, each a folder of files; `view(entry)` is what its files show."""
    def files(o):
        return {**view(o).files(), **({} if o.on else {"off": ""})}

    def text(rel):
        name, _, path = rel.partition("/")
        got = files(o).get(path) if (o := items().get(name)) else None
        return None if got is None else (got, None if view(o).trust >= Trust.KEYBOARD else view(o).trust)

    def apply(writes, by, dry, web):
        groups, now = {}, items()
        for path, t in writes.items():
            name, _, rest = path.partition("/")
            if rest:
                groups.setdefault(name, {})[rest] = t

        def edit(doc):
            for name, wrote in groups.items():
                cur = now.get(name)
                got = {p: t for p, t in {**(files(cur) if cur else {}), **wrote}.items() if t is not None}
                off = got.pop("off", None) is not None
                if not got:      # nothing left of it: one of your own is deleted, one that ships is turned off
                    if cur is None:
                        continue
                    if cur.own:
                        del doc[key][name]
                    off = off or not cur.own
                else:
                    new = parse(name, got)
                    if cur is None or _fields(new) != _fields(cur):
                        doc[key][name] = {**_fields(new), "by": by}
                doc["off"] = [*(n for n in doc["off"] if n != name), *[name] * off]
        layer.change(edit, by, f"{label} {', '.join(groups)}", dry=dry)
    return Folder(lambda: [f"{n}/{p}" for n, o in items().items() for p in files(o)], text, apply, True)


def _apps(desk) -> Folder:
    """/sys/ui/NAME/definition is an app: a write makes or changes it, `rm -r /sys/ui/NAME` removes it with its keys (`:undo` and `:undo-ui` bring it back with its saved state: removing keeps /apps/NAME/state, and a new app that takes the name erases it)."""
    def apply(writes, by, dry, web):
        for path, t in writes.items():
            name, _, rest = path.partition("/")
            try:
                if rest != "definition":
                    raise ValueError(f"an app is its file /sys/ui/NAME/definition, not {path}")
                if t is not None:
                    desk.ui.put_app(name, json.loads(t), by, web, dry=dry)
                elif name not in desk.ui.apps():
                    raise ValueError(f"there is no app called {name}")
                elif not dry:
                    desk.remove_app(name, by)
            except json.JSONDecodeError:
                raise ValueError(f"/sys/ui/{name}/definition is not JSON") from None
    return Folder(None, None, apply)


def _security(read, write) -> Folder:
    """/etc/security/level: the security level (`read()` its word; `write(writes, by, dry, web)` changes it by the cockpit's rule of who may lower it). `rm` is the default level."""
    return Folder(lambda: ["level"], lambda name: (read() + "\n", None), write, free=True)


def _brains(reg, may, secret, say) -> Folder:
    """/etc/brains/NAME: a brain, the `key = value` lines of a [[brain]] table of brains.toml (`cat` shows the entry in use and where it comes from; `rm` removes your own entry, the one of brains.toml comes back);
    /etc/brains/off: the names of the brains it hides; /etc/brains/roles: the roles (`brainlayer.parse_roles`); /etc/brains/refresh: the line of the refresh hook (`brainlayer.parse_refresh`: a write runs it again).
    A brain the host found (tmk/omarchy.py) is listed and shown as the others, `found, ...` for its source; a file of your own with its name replaces it. `may(tier, by)` is the cockpit's rule (tier "endpoint", "on", "roles", "off" or ""; why not, or ""), `secret(text)` the vault's, `say(text)` the status line. Free: this folder is its own writer."""
    def text(name):
        if name == "off":
            return "".join(f"{n}\n" for n in reg.layer.doc["off"]), None
        if name == "roles":
            return bl.show_roles(reg.roles()), None
        if name == "refresh":
            return bl.show_refresh(reg.layer.doc), None
        return bl.show(*reg.tables()[name]), None

    def apply(writes, by, dry, web):
        now, own, new, off, roles, refresh = reg.tables(), reg.layer.doc["brains"], {}, None, None, ...      # (refresh: ... is untouched, None is the default, "" is none)
        for name, t in writes.items():
            if name == "off":
                off = [] if t is None else t.split()
            elif name == "roles":
                roles = {} if t is None else bl.parse_roles(t)
            elif name == "refresh":
                refresh = None if t is None else bl.parse_refresh(t)
            elif t is None:
                if name not in own:
                    raise ValueError(f"there is no brain of your own called {name}" + (": one that is not your own (brains.toml's or a found one) is hidden by putting its name in /etc/brains/off" if name in now else ""))
                new[name] = None
            else:
                new[name] = bl.parse(name, t)
                if secret(*bl.words(new[name])):
                    raise ValueError(f"/etc/brains/{name} holds what looks like a secret: name the environment variable that holds the key (api_key_env) or the file (api_key_file), never the key")
        # (an entry over a found brain that holds an endpoint key is a new brain too: it would outlive the model or the pairing it was found from)
        added = [n for n, t in new.items() if t is not None and (n not in now or bl.endpoint(t) != bl.endpoint(now[n][0]) or (bl.endpoint(t) and now[n][1].startswith(bl.FOUND)))]
        # a removal brings back another endpoint (the entry of brains.toml), so it changes where a prompt goes as an added url does: typed only. /etc/brains/off only narrows the prompts to brains the person set up,
        # turning one back on re-opens a destination they may have hidden: a typed line only
        on = off is not None and bool(set(reg.layer.doc["off"]) - set(off))      # (a write that adds and removes names turns some on)
        # the roles choose which brain gets a prompt, and no write of them is known to narrow that (which brain is the more remote is the policy's to say at the call): a typed line only, as turning a brain on is
        tier = "endpoint" if added or None in new.values() else "on" if on else "roles" if roles is not None else "off" if off is not None else ""
        if why := may(tier, by):      # (before the checks of the entry: a write that may not be made says so, whatever else is wrong with it)
            raise ValueError(why)
        for name, t in new.items():
            if t is not None:
                bl.entry_table(name, reg.entry(name, t, by))

        def edit(doc):
            for name, t in new.items():
                if t is None:
                    del doc["brains"][name]
                elif (e := reg.entry(name, t, by)) and {k: v for k, v in doc["brains"].get(name, {}).items() if k != "by"} != {k: v for k, v in e.items() if k != "by"}:
                    doc["brains"][name] = e
            if off is not None:
                doc["off"] = off
            if roles is not None:
                doc["roles"] = roles
            if refresh is None:
                doc.pop("refresh", None)
            elif refresh is not ...:
                doc["refresh"] = refresh
        reg.layer.change(edit, by, f"brains: {', '.join(sorted(writes))}", dry=dry)
        if refresh is not ... and not dry and reg.omarchy:
            reg.omarchy.reload()      # (a write of the file runs the hook again, whatever it says)
        for name in () if dry else added:
            say(bl.said({"name": name, **new[name]}))
    return Folder(lambda: ["off", "roles", "refresh", *reg.tables()], text, apply, free=True)


def folders(desk, skills, level=None, brains=None) -> dict[str, Folder]:
    """{root: its Folder} for the Desktop `desk` and the SkillLayer `skills`; `level`: (read, write, own_rules) of /etc/security and whether the level keeps `core` for the person, when there is a level layer;
    `brains`: (the Registry, may, secret, say) of /etc/brains."""
    own_rules = level[2] if level else (lambda: True)
    def parse_skill(name, files):      # (a skill that a brain read has the list of the elements where its marker was: the marker comes back before the checks)
        return skilllib.parse(name, {**files, "skill.md": complib.unfill(files.get("skill.md", ""), desk.components.elements())})
    skill_folder = _named(lambda: skills.skills(only_on=False), skills, "skills", "skill", parse_skill, lambda s: complib.fill_skill(s, desk.components.elements()))

    def skill_apply(writes, by, dry, web):      # `core` is the system prompt of every brain: a brain does not write its own (the person's typed line does)
        if own_rules() and by.startswith("brain:") and any(p.partition("/")[0] == skilllib.CORE for p in writes):
            raise ValueError(f"/skills/{skilllib.CORE} is the system prompt of every brain: only a line you typed changes it, not a brain's answer")
        skill_folder.apply(writes, by, dry, web)
    return {**({"/etc/security": _security(*level[:2])} if level else {}), **({"/etc/brains": _brains(*brains)} if brains else {}), "/etc/style": _style(desk), "/etc/keys": _keys(desk), "/etc/desk": _desk_config(desk), "/sys/ui": _apps(desk),
            "/components": _named(lambda: desk.components.elements(only_on=False), desk.components, "elements", "component", complib.parse),
            "/skills": skill_folder._replace(apply=skill_apply)}
