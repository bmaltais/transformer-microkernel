#!/usr/bin/env python3
"""tmk-export: copy what was built inside a running tmk back into the repo, so nothing made inside is lost (docs/DEVELOPING-INSIDE.md, "Export").

    tools/tmk-export/export.py --state-dir S [--repo R] [--into WORKTREE] [--pack NAME] [--list] [NAMES...]

It reads a copy of the world's files (a reflink copy where the disk has them, so a running tmk is never read mid-write), compares each thing the
person or a brain made with the repo, and prints one row for each: kind, name, status (new, changed, same or refused), who made it, whether web
text shaped it, and the repo files it goes to. With `--into WORKTREE` (a git worktree on a branch, never main) it writes the new and the changed ones,
checks them and prints `git diff --stat`. It never commits, pushes or merges: the agent or the person does, as for any change.

What is exported (the OS path -> the repo path):
  an app (ui.tmk)           -> packs/apps/NAME.json, and the spec folder packs/apps/src/NAME when the app has one (only the keys that changed are patched in their
                               file, so the comments stay; a new app gets a whole folder)
  a skill (skills.tmk)      -> packs/skills/NAME/skill.md and ref/...
  a component (components.tmk) -> packs/components/NAME/element.{md,css,js}
  a theme of style.tmk      -> packs/themes/NAME.json
  a grown tool (ext_tools)  -> the source file of the pack tool it replaces (packs/PACK/FILE); a tool no pack has is written only when named, to --pack (devkit)
Refused, with the reason: an app that web text shaped, anything with a secret in it (the vault's own scan), and what is never exported: state, notes, history,
trace, memory and conversations (they are not even read). The settings of the person (/etc/style, keys, layout) have no repo home: a new default is a host change.
Nothing here is imported by tmk: this is a development tool that runs beside it, on a copy."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]      # the checkout this tool lives in: its tmk package is what checks the result
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import tomlpatch as T

from tmk import apps as A
from tmk import appspec
from tmk import components as C
from tmk import policy as P
from tmk import skills as K
from tmk import style as ST
from tmk.jsonlayer import same_json
from tmk.layers import LayerError, LayerType, read_layer
from tmk.security import Vault

LAYERS = ("ui.tmk", "skills.tmk", "components.tmk", "style.tmk")
TOOLS = "code/ext_tools.json"
NEVER = {"state": "an app's state is what the person did with it", "notes": "the person's notes", "history": "what the person did, and what undo needs", "trace": "what the person typed",
         "memory": "what the person asked tmk to remember", "conversations": "what was said to a brain", "vault": "secrets", "reflex": "what tmk learned from the person's lines"}
PROTECTED = ("main", "master")
APP_FILES = ("app.toml", "view.toml", "state.toml", "data.toml", "handlers.toml", "style.toml", "tests.spec", "CHANGELOG.md")


class ExportError(Exception):
    """Why the export cannot go on: one plain sentence."""


@dataclass
class Item:
    kind: str       # app, skill, component, theme, tool
    name: str
    status: str     # new, changed, same, refused
    by: str = "?"
    web: bool = False
    repo: list = field(default_factory=list)      # the repo paths it goes to (relative to the repo)
    why: str = ""       # why it is refused, or a note
    data: dict = field(default_factory=dict)      # what to write
    named_only: bool = False      # written only when its name is given

    @property
    def ref(self):
        return f"{self.kind}:{self.name}"


# ---- the world ---------------------------------------------------------------------------------------------------------------------------
def snapshot(state: Path, dest: Path):
    """A copy of the layer files of `state` in `dest` (a reflink copy where the disk has them: a running tmk is not read mid-write, and the copy costs nothing)."""
    for rel in (*LAYERS, TOOLS):
        src = state / rel
        if src.is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["cp", "-a", "--reflink=auto", str(src), str(dest / rel)], check=True, timeout=60)


def _layer(dir_: Path, name: str, notes: list) -> dict:
    """The document of a layer file, {} when there is none; a damaged one is a note and counts as none."""
    path = dir_ / name
    if not path.is_file():
        return {}
    try:
        return json.loads(read_layer(str(path), LayerType.PACK).payload)
    except (LayerError, ValueError, OSError) as e:
        notes.append(f"{name}: not read ({e})")
        return {}


def _journal(dir_: Path, notes: list) -> dict:
    """{name: entry} of the grown tools that kept their source (the last entry of a name is the one that runs)."""
    path = dir_ / TOOLS
    if not path.is_file():
        return {}
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        return {e["name"]: e for e in entries if isinstance(e, dict) and e.get("kind") == "tas" and isinstance(e.get("source"), str) and isinstance(e.get("name"), str)}
    except (ValueError, OSError) as e:
        notes.append(f"{TOOLS}: not read ({e})")
        return {}


# ---- the secret scan ---------------------------------------------------------------------------------------------------------------------
def _strings(v, where=""):
    if isinstance(v, str):
        yield where or "text", v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from _strings(x, f"{where}.{k}" if where else str(k))
    elif isinstance(v, (list, tuple)):
        for n, x in enumerate(v):
            yield from _strings(x, f"{where}[{n}]")


def secret(value, vault=None) -> str:
    """"" or what looks like a secret in `value` (any text inside it): the kind and where, never the secret."""
    vault = vault or Vault()
    for where, text in _strings(value):
        if found := vault.findings(text):
            return f"{found[0][1]} in {where} (line {found[0][0]})"
    return ""


# ---- reading the repo --------------------------------------------------------------------------------------------------------------------
def _read(path: Path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _base_app(repo: Path, name):
    text = _read(repo / "packs" / "apps" / f"{name}.json")
    try:
        return json.loads(text)["def"] if text else None
    except (ValueError, KeyError, TypeError):
        return None


def pack_tools(repo: Path) -> dict:
    """{tool name: (pack, source file, usage)} of the packs of the repo."""
    out = {}
    for toml in sorted((repo / "packs").glob("*/pack.toml")):
        try:
            doc = tomllib.loads(toml.read_text(encoding="utf-8"))
            for t in doc.get("tool", []):
                out[t["name"]] = (toml.parent.name, t["source"], t.get("usage", t["name"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


# ---- what there is to export ---------------------------------------------------------------------------------------------------------------
def items(dir_: Path, repo: Path, notes: list, pack="devkit") -> list:
    """Every item of the world (a snapshot in `dir_`) as an Item, compared with `repo`."""
    out, vault = [], Vault()
    ui, skills, comps, style = (_layer(dir_, n, notes) for n in LAYERS)
    for name, e in sorted(ui.get("apps", {}).items()):
        base, spec = _base_app(repo, name), repo / "packs" / "apps" / "src" / name
        paths = [f"packs/apps/{name}.json", *([f"packs/apps/src/{name}"] if spec.is_dir() or base is None else [])]
        it = Item("app", name, "new" if base is None else "changed" if not same_json(base, e["def"]) else "same", e.get("by", "?"), bool(e.get("web")), paths, data={"def": e["def"], "base": base})
        out.append(_vet(it, vault, e["def"], "web text shaped it, so it is not exported (retype it, or let a brain rewrite it in a typed turn)" if e.get("web") else ""))
    for name, e in sorted(skills.get("skills", {}).items()):
        files = K.Skill(name, e["when"], e["text"], e.get("ref", {}), True, True, e["by"]).files()
        base = K.shipped(str(repo / "packs" / "skills")).get(name)
        old = base.files() if base else None
        out.append(_vet(_files_item("skill", name, "packs/skills", files, old, e["by"]), vault, files))
    for name, e in sorted(comps.get("elements", {}).items()):
        files = C.Element(name, e["use"], e["css"], e.get("js"), e.get("example"), True, True, e["by"]).files()
        base = C.shipped(str(repo / "packs" / "components")).get(name)
        out.append(_vet(_files_item("component", name, "packs/components", files, base.files() if base else None, e["by"]), vault, files))
    for name, theme in sorted(style.get("themes", {}).items()):
        base = _read(repo / "packs" / "themes" / f"{name}.json")
        text = json.dumps(theme, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        it = Item("theme", name, "new" if base is None else "same" if same_json(json.loads(base), theme) else "changed", "user", False, [f"packs/themes/{name}.json"], data={"text": text})
        out.append(_vet(it, vault, theme))
    packs = pack_tools(repo)
    for name, e in sorted(_journal(dir_, notes).items()):
        if name in packs:
            where, source, _ = packs[name]
            old = _read(repo / "packs" / where / source)
            it = Item("tool", name, "same" if old == e["source"] else "changed", "?", False, [f"packs/{where}/{source}"], data={"source": e["source"], "usage": e.get("usage", name)})
        else:
            it = Item("tool", name, "new", "?", False, [f"packs/{pack}/{name}.c", f"packs/{pack}/pack.toml"], "no pack has it: written only when named",
                      {"source": e["source"], "usage": e.get("usage", name), "pack": pack}, named_only=True)
        it.web = bool(e.get("web"))
        out.append(_vet(it, vault, e["source"], "web text shaped it, so it is not exported (`:trust /sys/cmd/NAME` if you vouch for it, or rebuild it in a typed turn)" if it.web else ""))
    return out


def _files_item(kind, name, home, files, old, by):
    status = "new" if old is None else "same" if files == old else "changed"
    return Item(kind, name, status, by, False, [f"{home}/{name}/{p}" for p in files], data={"files": files, "old": old})


def _vet(it: Item, vault, value, web_reason="") -> Item:
    """Refuse an item that web text shaped or that holds a secret."""
    if web_reason:
        it.status, it.why = "refused", web_reason
    elif it.status != "same" and (found := secret(value, vault)):
        it.status, it.why = "refused", f"looks like a secret: {found}"
    return it


def select(all_items, names):
    """The items to act on: those named (NAME or KIND:NAME), else every new and changed one that needs no name. A word that is never exported, or names nothing, is an ExportError."""
    if not names:
        return [i for i in all_items if i.status in ("new", "changed") and not i.named_only]
    out = []
    for n in names:
        if n.lower() in NEVER:
            raise ExportError(f"{n}: never exported ({NEVER[n.lower()]})")
        hit = [i for i in all_items if n in (i.name, i.ref)]
        if not hit:
            raise ExportError(f"{n}: nothing of that name in the world")
        out += [i for i in hit if i not in out]
    return out


# ---- writing -------------------------------------------------------------------------------------------------------------------------------
def _put(into: Path, rel: str, text: str):
    path = (into / rel).resolve()
    if into.resolve() not in path.parents:
        raise ExportError(f"{rel}: outside the worktree")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _json_app(name, definition) -> str:
    return json.dumps({"name": name, "def": definition}, ensure_ascii=False, indent=1) + "\n"


def _like(new, base):
    """`new` with the keys of each table in the order of `base` (new keys after, sorted): the file of an app reads as it did."""
    if isinstance(new, dict) and isinstance(base, dict):
        return {**{k: _like(new[k], base[k]) for k in base if k in new}, **{k: new[k] for k in sorted(new) if k not in base}}
    return new


@contextlib.contextmanager
def _compile_only():
    """appspec.load without its tests: the question is whether the folder compiles to the definition, not whether its tests still pass."""
    real = appspec.run_tests
    appspec.run_tests = lambda defn, text: (1, [])
    try:
        yield
    finally:
        appspec.run_tests = real


def compiled(folder: Path, tests=False):
    """The Spec of a folder; `tests`: with its tests.spec run too."""
    if tests:
        return appspec.load(folder, P.DEV)
    with _compile_only():
        return appspec.load(folder, P.DEV)


ADDED = "# added by export from the run lines: review"


def infer_permissions(defn) -> dict:
    """What [permissions] of a new app says: `appspec.needed` (the rule `appspec.load` judges the app by), with the folder and tool lists left out when empty."""
    got = appspec.needed(defn)
    return {k: v for k, v in got.items() if v or k in ("host", "ask")}


def _mark_added(text, changed) -> str:
    """`text` with ADDED on the line above the first of the entries of `changed` ({key: list}) in it: the diff of app.toml is where the person reviews them."""
    at = [i for k, v in changed.items() if (i := text.find(T.entry(k, v))) >= 0]
    return text if not at else text[:min(at)] + ADDED + "\n" + text[min(at):]


def add_permissions(folder: Path, defn) -> list:
    """Say in app.toml of the spec `folder` what its run lines need and it does not: kept what is declared, added what `appspec.needed` finds, marked with ADDED. Returns the sentences for what was added."""
    path = folder / "app.toml"
    asked = appspec._manifest(folder)[1]
    need = appspec.needed(defn, asked)
    changes = {k: v for k, v in need.items() if v != asked[k] and k != "hosts"}      # hosts are the app's own key: patch_app_folder wrote them
    if not changes:
        return []
    text = path.read_text(encoding="utf-8")
    try:
        text, _ = T.set_table(text, "permissions", changes)
    except T.TomlError:      # no [permissions] yet
        text, _ = T.set_blocks(text, "permissions", {"host": need["host"], "ask": need["ask"], **{k: need[k] for k in ("read", "write", "tools") if need[k]}})
    path.write_text(_mark_added(text, {k: v for k, v in changes.items() if isinstance(v, list)}), encoding="utf-8")
    return [f"{folder.name}/app.toml: [permissions] {k} gets {' '.join(sorted(set(v) - set(asked[k]))) or v}" for k, v in changes.items() if isinstance(v, list)]


def opened_title(defn) -> str:
    """The title of the app's window as tests.spec sees it: the app is opened on sample data, so a title that is an expression has its value."""
    try:
        app = A.Instance("export", defn, clock=lambda: A._SAMPLE_NOW, checked=True)
        app.start({n: A.sample(src) for n, src in A.bindings(defn).items()})
        app.opened()
        return str(app.frame()["title"])
    except (ValueError, KeyError, TypeError, AttributeError, RuntimeError):      # a title is only a smoke test: the checks that follow say what is wrong
        return str(defn["title"])


def split_app(name, defn, version="1.0.0") -> dict:
    """{file: text} of a whole spec folder for a new app."""
    head = f"# {defn.get('title', name)}: made inside tmk and exported by tools/tmk-export. Comment what is not plain.\n"
    app = {"name": name, "version": version, "summary": defn["about"], "title": defn["title"], **({"key": defn["key"]} if "key" in defn else {})}
    perms = infer_permissions(defn)
    files = {"app.toml": head + "\n" + _mark_added(T.emit_file({"app": app, "permissions": perms}), {k: v for k, v in perms.items() if isinstance(v, list) and k != "hosts"}),
             "tests.spec": f"# one test that the app opens: add the ones that say what it does (`input | expected`)\n | ~ {opened_title(defn)}\n",
             "CHANGELOG.md": f"# Changelog of {name}\n\n## {version}\n\n- First version, made inside tmk.\n"}
    for file, keys in appspec.PARTS.items():
        part = {k: defn[k] for k in keys if k in defn}
        if part or file in appspec.NEEDED:
            files[file] = T.emit_file(part) if part else "# the app has no view: its face is all of it\n"
    return files


def patch_app_folder(folder: Path, old: dict, new: dict) -> list:
    """Change the files of the spec `folder` so that it compiles to `new` instead of `old`; only the keys that differ are touched. Returns what was said about comments lost."""
    said = []
    with contextlib.suppress(appspec.SpecError):      # what the folder says is what is patched, whatever the JSON of the repo holds (a view.toml of one comment says no view, the JSON may still hold one)
        old = compiled(folder).definition
    changed = [k for k in sorted({*old, *new}) if k not in old or k not in new or not same_json(old[k], new[k])]
    edits = {}      # file -> [(key, new or DELETE)]
    for k in changed:
        edits.setdefault(appspec.HOME[k], []).append((k, new.get(k, T.DELETE)))
    for file, keys in edits.items():
        path = folder / file
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        lost = 0
        for k, v in keys:
            if file == "app.toml":
                text, n = _patch_manifest(text, k, v, new)
            else:
                text, n = _patch_key(text, k, v, old.get(k))
            lost += n
        path.write_text(text, encoding="utf-8")
        if lost:
            said.append(f"{folder.name}/{file}: {lost} comment line(s) inside what changed were replaced")
    return said


def _patch_manifest(text, key, v, new):
    if key == "hosts":
        if v is T.DELETE:
            return T.set_table(text, "permissions", {"hosts": T.DELETE})
        try:
            return T.set_table(text, "permissions", {"ask": True, "hosts": v})
        except T.TomlError:
            return T.set_blocks(text, "permissions", {"ask": True, "hosts": v})
    field_ = {"about": "summary"}.get(key, key)
    return T.set_table(text, "app", {field_: v})


def _patch_key(text, key, v, old):
    """`text` of a file with the key of the definition `key` set to `v` (or T.DELETE); (text, comment lines lost)."""
    if v is T.DELETE or not (isinstance(v, dict) or (isinstance(v, (list, tuple)) and v and all(isinstance(x, dict) for x in v))):
        return T.set_root(text, key, v)      # a plain value (or none): in place
    if isinstance(v, dict) and isinstance(old, dict) and old:
        if key == "on":      # one block for each handler
            lost = 0
            for n in sorted({*old, *v}):
                if n not in v or n not in old or not same_json(old[n], v[n]):
                    text, n_lost = T.set_blocks(text, "on", v.get(n, T.DELETE), name=n)
                    lost += n_lost
            return text, lost
        changes = {k: v.get(k, T.DELETE) for k in sorted({*old, *v}) if k not in old or k not in v or not same_json(old[k], v[k])}
        with contextlib.suppress(T.TomlError):
            return T.set_table(text, key, changes)
    return T.set_blocks(text, key, v)


# ---- the writers: one for each kind ---------------------------------------------------------------------------------------------------------
def write_app(it: Item, into: Path, notes: list) -> list:
    name, defn, base = it.name, it.data["def"], it.data["base"]
    folder, written = into / "packs" / "apps" / "src" / name, []
    if folder.is_dir() or base is None:
        keep = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} if folder.is_dir() else {}
        if folder.is_dir():
            notes += patch_app_folder(folder, base or {}, defn)
            with contextlib.suppress(appspec.SpecError):      # a folder that cannot be read is what `compiled` says next
                notes += add_permissions(folder, defn)
        else:
            for file, text in split_app(name, defn).items():
                _put(into, f"packs/apps/src/{name}/{file}", text)
        try:
            spec = compiled(folder)
            exact = same_json(spec.definition, defn)
            why = "" if exact else "the folder compiles to something else than the app inside: " + ", ".join(sorted(k for k in {*spec.definition, *defn} if not same_json(spec.definition.get(k), defn.get(k))))
        except appspec.SpecError as e:
            exact, why = False, str(e)
        if not exact:      # the folder is put back as it was: a folder that does not say what the JSON says is worse than a stale one
            for p in folder.rglob("*"):
                if p.is_file() and p not in keep:
                    p.unlink()
            for p, data in keep.items():
                p.write_bytes(data)
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)
            raise ExportError(f"app {name}: the spec folder cannot say it ({why}); nothing of it was written, edit packs/apps/src/{name} by hand and write packs/apps/{name}.json from `python -m tmk.appspec DIR --json`")
        defn = spec.definition
        written += [f"packs/apps/src/{name}/{f.name}" for f in sorted(folder.iterdir()) if f.name in APP_FILES]
    else:
        defn = _like(defn, base)
    _put(into, f"packs/apps/{name}.json", _json_app(name, defn))
    return [f"packs/apps/{name}.json", *written]


def write_files(it: Item, into: Path, home: str) -> list:
    old, new = it.data["old"] or {}, it.data["files"]
    for gone in sorted(set(old) - set(new)):
        (into / home / it.name / gone).unlink(missing_ok=True)
    for path, text in new.items():
        _put(into, f"{home}/{it.name}/{path}", text)
    return [f"{home}/{it.name}/{p}" for p in new]


def write_tool(it: Item, into: Path) -> list:
    d = it.data
    if not it.named_only:
        _put(into, it.repo[0], d["source"])
        return [it.repo[0]]
    _put(into, f"packs/{d['pack']}/{it.name}.c", d["source"])
    toml = into / "packs" / d["pack"] / "pack.toml"
    text = toml.read_text(encoding="utf-8") if toml.is_file() else f'[pack]\nname = "{d["pack"]}"\nversion = "1.0"\nsummary = "Tools made inside tmk."\n'
    row = f'[[tool]]\nname = "{it.name}"\nsource = "{it.name}.c"\nusage = {T.value(d["usage"])}\n\n'
    at = text.find("[[file]]")
    _put(into, f"packs/{d['pack']}/pack.toml", text + ("\n" if not text.endswith("\n") else "") + "\n" + row.rstrip() + "\n" if at < 0 else text[:at] + row + text[at:])
    return it.repo


def write(it: Item, into: Path, notes: list) -> list:
    if it.kind == "app":
        return write_app(it, into, notes)
    if it.kind == "skill":
        return write_files(it, into, "packs/skills")
    if it.kind == "component":
        return write_files(it, into, "packs/components")
    if it.kind == "theme":
        _put(into, it.repo[0], it.data["text"])
        return it.repo
    return write_tool(it, into)


# ---- the checks (design 5) ---------------------------------------------------------------------------------------------------------------
def build_check(source: str, name: str) -> str:
    """"" when the Tiny C source builds with the kernel's `tc` on a scratch shell, else why not (or a note that there is nothing to build with)."""
    try:
        from tmk.kernel import KERNEL_BIN
        from tmk.shell import LiveShell
    except ImportError as e:
        return f"not checked: {e}"
    if not os.path.exists(KERNEL_BIN):
        return "not checked: no build-out (run ./build.sh)"
    with tempfile.TemporaryDirectory(prefix="tmk-export-tc-") as tmp, LiveShell(state_dir=str(Path(tmp) / "s")) as sh:
        with sh.vfs.unscoped():
            sh.vfs.write_file("/tmp/t.c", source.encode())
        out = sh.run(f"tc /tmp/t.c -n {name} -o /tmp/t.tas")["stdout"]
    out = "\n".join(line for line in out.splitlines() if not line.startswith(("$", ">"))).strip()
    return out[:300]


def check(it: Item, into: Path, build=True) -> str:
    """"" when the written item passes the checks that cost little, else why not."""
    try:
        if it.kind == "app":
            folder = into / "packs" / "apps" / "src" / it.name
            if folder.is_dir():
                spec = compiled(folder, tests=True)
                text = json.loads((into / "packs" / "apps" / f"{it.name}.json").read_text(encoding="utf-8"))["def"]
                return "" if same_json(spec.definition, text) and same_json(text, it.data["def"]) else "packs/apps JSON, the spec folder and the app inside are not the same"
            A.validate_app(it.data["def"])
            return "; ".join(A.trial(it.data["def"])[:1])
        if it.kind == "skill":
            K.parse(it.name, it.data["files"])
        elif it.kind == "component":
            C.parse(it.name, it.data["files"])
        elif it.kind == "theme":
            ST._palette(it.name, json.loads(it.data["text"]))
        elif build:
            return build_check(it.data["source"], it.name)
    except (appspec.SpecError, A.AppError, ValueError) as e:
        return str(e)
    return ""


def reminders(done: list, into: Path) -> list:
    out = []
    for it in done:
        if it.kind == "app" and it.status == "changed" and (into / "packs" / "apps" / "src" / it.name).is_dir():
            out.append(f"app {it.name}: bump version in packs/apps/src/{it.name}/app.toml and add a `## VERSION` line to its CHANGELOG.md")
        if it.kind == "tool":
            pack = it.repo[0].split("/")[1]
            out.append(f"tool {it.name}: bump the version of packs/{pack}/pack.toml")
    return out


# ---- the command ---------------------------------------------------------------------------------------------------------------------------
def worktree_of(path: Path) -> Path:
    """`path` when it is a git worktree on a branch that is not main; else ExportError."""
    def git(*args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        r = subprocess.run(["git", "-C", str(path), *args], check=False, capture_output=True, text=True, timeout=60, env=env)
        return r.stdout.strip() if r.returncode == 0 else None
    top = git("rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != path.resolve():
        raise ExportError(f"{path} is not the top of a git worktree")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch in (None, "HEAD") or branch in PROTECTED:
        raise ExportError(f"{path} is on {branch if branch != 'HEAD' else 'no branch'}: export writes only into a worktree on a branch of its own, never main (git worktree add ../NAME -b feat/NAME origin/main)")
    return path


def table(rows) -> str:
    cols = ["KIND", "NAME", "STATUS", "BY", "WEB", "REPO"]
    body = [[i.kind, i.name, i.status, i.by, "web" if i.web else "-", ", ".join(i.repo) + (f"  [{i.why}]" if i.why else "")] for i in rows]
    widths = [max(len(r[c]) for r in [cols, *body]) for c in range(5)]
    return "\n".join("  ".join(r[c].ljust(widths[c]) for c in range(5)) + "  " + r[5] for r in [cols, *body])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="export.py", description="Copy what was built inside a running tmk back into the repo (see the top of this file).")
    ap.add_argument("names", nargs="*", help="what to export: NAME or KIND:NAME (default: every new and changed item; a tool no pack has only by name)")
    ap.add_argument("--state-dir", required=True, help="the world: a tmk state dir (it is copied first, never changed)")
    ap.add_argument("--repo", help="the repo to compare with (default: --into)")
    ap.add_argument("--into", help="a git worktree on a branch (not main) to write into")
    ap.add_argument("--pack", default="devkit", help="the pack a tool that no pack has goes to (default devkit)")
    ap.add_argument("--list", action="store_true", help="only list what there is, and write nothing")
    ap.add_argument("--no-build", action="store_true", help="do not build the tools with tc to check them")
    a = ap.parse_args(argv)
    try:
        return run(a)
    except ExportError as e:
        print(f"export: {e}", file=sys.stderr)
        return 2


def run(a) -> int:
    state, into = Path(a.state_dir).expanduser(), Path(a.into).expanduser() if a.into else None
    repo = Path(a.repo or a.into or ".").expanduser()
    if not state.is_dir():
        raise ExportError(f"{state} is not a folder")
    if not (repo / "packs").is_dir():
        raise ExportError(f"{repo} is not a tmk repo (no packs folder)")
    if into and not a.list:
        into = worktree_of(into)
    notes = []
    scratch = Path(tempfile.mkdtemp(prefix="tmk-export-"))
    try:
        snapshot(state, scratch)
        every = items(scratch, repo, notes, a.pack)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(table(every) if every else "nothing made inside: no app, skill, component, theme or grown tool of the person's own")
    for n in notes:
        print(f"note: {n}")
    print(f"never exported, and not read: {', '.join(NEVER)}; the settings of the person (/etc/style, keys, layout) have no repo home")
    chosen = select(every, a.names)
    if a.list or not into:
        if not a.list:
            print("no --into WORKTREE: nothing written")
        return 1 if any(i.status == "refused" for i in chosen if a.names) else 0
    return apply(chosen, into, notes, build=not a.no_build, named=bool(a.names))


def apply(chosen, into: Path, notes: list, build=True, named=False) -> int:
    failed, done = 0, []
    for it in chosen:
        if it.status == "refused":
            print(f"refused {it.ref}: {it.why}")
            failed += named
            continue
        if it.status == "same":
            print(f"same    {it.ref}: nothing to write")
            continue
        try:
            files = write(it, into, notes)
        except ExportError as e:
            print(f"FAILED  {it.ref}: {e}")
            failed += 1
            continue
        why = check(it, into, build)
        print(f"wrote   {it.ref}: {', '.join(files)}")
        if why:
            print(f"CHECK   {it.ref}: {why}")
            failed += 1
        done.append(it)
    for n in notes:
        print(f"note: {n}")
    for r in reminders(done, into):
        print(f"remember: {r}")
    if done:
        print("remember: add the CHANGELOG or PR lines that say what was made inside, and the reason; then commit and open the PR (export never does)")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for cmd in (["diff", "--stat"], ["status", "--short"]):
            print(subprocess.run(["git", "-C", str(into), *cmd], check=False, capture_output=True, text=True, env=env, timeout=60).stdout.rstrip())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
