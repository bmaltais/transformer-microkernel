"""Packs (Issue #15): Tiny C tools and text that one user hands to another, as one `.tmk` file, without trusting either side.

    python -m tmk.packs export DIR OUT        pack DIR/pack.toml and the files it names into OUT
    python -m tmk.packs import FILE           install a pack file into <state>/packs/<name>.tmk
    python -m tmk.packs list | remove NAME    (import, list and remove take --state-dir)

pack.toml (every table and key is closed: an unknown one is refused):
    [pack]   name = "wordtools"   version = "1.0"   summary = "Two small word tools."
    [[tool]] name = "roll"   source = "roll.c"   usage = "roll [n]"      # usage is optional (default: the name)
    [[file]] path = "README.md"                                          # .txt and .md only

A pack file is a TMK2 layer of type PACK: manifest (summary, one `command` capability per tool) + a canonical JSON body with the
tools' source and the text files. Both ends treat the other as hostile.
  export reads pack.toml and the files it names, nothing else: no link anywhere on their way, no TMK2 file, paths that stay inside
    DIR. It REFUSES, and does not hide, anything a secret detector finds (file, line and kind, never the value): a scrubbed source
    would be a broken tool, and the user must decide. It judges the text of every file AND every string pack.toml decodes to (a TOML
    escape spells a secret that the raw text does not hold), and it will not overwrite an OUT that is not a pack file.
  import reads at most 4 MB, decodes, re-validates every field (sizes, types, names, paths, nesting, duplicates, characters), checks
    that the manifest says exactly what the body holds (a manifest that lies about its tools is refused), refuses a layer that is
    not a PACK or is marked private (a private layer renamed to a pack), then writes it again from the validated data as a read-only
    (FLAG_READ_ONLY, 0444) file with one more changelog line: "imported from <file>, unsigned". The pack's name is the file name, so
    it is validated strictly. A pack already installed under that name is never replaced: remove it first.
A Pack is frozen data with web trust (Trust.WEB) and no grants. Nothing in this module splices, compiles or runs a pack's tools: the cockpit
does, on a typed `:pack add NAME` after it showed the sources (Cockpit._pack_add). `remove` here deletes the file only; `:pack remove` the tools too.
Signatures are not checked yet: a pack is "unsigned" and the changelog says so. Detectors are not run on import (the exporter's job):
the text of a pack reaches a brain only through the Vault, as any web text does."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tomllib
from dataclasses import dataclass, field

from .actions import MAX_SOURCE, TOOL_NAME
from .layers import (
    FLAG_PRIVATE,
    FLAG_READ_ONLY,
    LayerError,
    LayerType,
    atomic_write,
    decode_layer,
    encode_layer,
    fsync_dir,
)
from .manifest import (
    SUMMARY_MAX,
    TEXT_MAX,
    Capability,
    Change,
    Manifest,
    ManifestError,
    advance,
    body_digest,
    check,
)
from .security import Trust, Vault
from .selfcheck import RESERVED

MAX_IMPORT = 4 * 1024 * 1024    # the largest pack file that is read at all
MAX_TOML = 64 * 1024
MAX_TOOLS = MAX_FILES = 64
MAX_TEXT = 128 * 1024           # one text file, in characters
MAX_TOTAL = 1024 * 1024         # all sources and texts of a pack
MAX_DEPTH = 4                   # folders deep, for a file path
FORMAT = 1
PACKS_DIR = "packs"
NO_ABI = bytes(32)              # a pack holds source text: it is built against no Base ROM
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,31}")
_SEGMENT = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9_])?")
_WIN_RESERVED = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))})
# control characters other than \t \n \r, and the invisible ones that make text lie (bidi overrides, zero-width, BOM, tags, private use)
_BAD_CHAR = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff"
                       r"\ud800-\uf8ff\U000e0000-\U000e007f]")
_TEXT_EXT, _SOURCE_EXT = (".txt", ".md"), (".c",)


class PackError(ValueError):
    """A pack that was refused, in plain words. Never holds the value of a secret or a dump of hostile text."""


class NoPack(PackError):
    """No pack of this name is installed."""


def is_name(text) -> bool:
    """`text` can be the name of a pack (else it is taken for a file)."""
    return _NAME.fullmatch(text) is not None


def _show(x, n=40) -> str:
    """A short, printable, scrubbed rendering of something that came from a file, for a message."""
    s = "".join(c if c.isprintable() else "?" for c in str(x)[:n])
    return Vault(env={}).scrub(s) + ("..." if len(str(x)) > n else "")


# ------------------------------------------------------------------------------------------------------------------ the data
def _only(d, keys, where, optional=()):
    """`d` is a table with exactly the keys `keys` and perhaps some of `optional`."""
    if not isinstance(d, dict):
        raise PackError(f"{where} must be a table")
    extra = sorted(set(d) - set(keys) - set(optional))
    if extra:
        raise PackError(f"{where}: unknown key {_show(extra[0])!r}")
    missing = [k for k in keys if k not in d]
    if missing:
        raise PackError(f"{where}: missing key {missing[0]!r}")


def _str(where, v, pattern=None, line=None):
    if type(v) is not str:
        raise PackError(f"{where} must be a string")
    if pattern is not None and not pattern.fullmatch(v):
        raise PackError(f"{where} is not in the allowed form")
    if line is not None and not (0 < len(v) <= line and v.isprintable()):
        raise PackError(f"{where} must be one printable line of 1 to {line} characters")
    return v


def _path(where, v, exts):
    _str(where, v)
    parts = v.split("/")
    if (len(v) > 200 or not v.endswith(exts) or len(parts) > MAX_DEPTH + 1 or not all(_SEGMENT.fullmatch(p) for p in parts)
            or any(p.split(".")[0].lower() in _WIN_RESERVED for p in parts)):
        raise PackError(f"{where} must be a relative path of plain names ending in {' or '.join(exts)}")
    return v


def _text(where, v, limit, ascii_only=False):
    _str(where, v)
    if len(v) > limit or (ascii_only and not v.isascii()) or _BAD_CHAR.search(v):
        raise PackError(f"{where} is too long or holds control or invisible characters" + (" or is not ASCII" if ascii_only else ""))
    return v


@dataclass(frozen=True)
class Tool:
    name: str
    usage: str
    source: str     # Tiny C

    def __post_init__(self):
        n = _str("a tool's name", self.name, TOOL_NAME)
        if n in RESERVED:
            raise PackError("a tool's name is reserved")
        _str(f"the usage of {n}", self.usage, line=TEXT_MAX)
        if not (self.usage == n or self.usage.startswith(n + " ")):
            raise PackError(f"the usage of {n} must start with its name")
        if not _text(f"the source of {n}", self.source, MAX_SOURCE, ascii_only=True).strip():
            raise PackError(f"the source of {n} is empty")


@dataclass(frozen=True)
class PackFile:
    path: str
    text: str


@dataclass(frozen=True)
class Pack:
    """What a pack is once it has been validated. Frozen; web trust; no grants (nothing a pack holds is allowed to do anything)."""
    name: str
    version: str
    summary: str
    tools: tuple[Tool, ...]
    files: tuple[PackFile, ...]
    trust: Trust = field(default=Trust.WEB, init=False)
    grants: tuple = field(default=(), init=False)

    def __post_init__(self):
        _str("the pack's name", self.name, _NAME)
        if self.name in _WIN_RESERVED:
            raise PackError("the pack's name is reserved")
        _str("the version", self.version, _VERSION)
        _str("the summary", self.summary, line=SUMMARY_MAX)
        if len(self.tools) > MAX_TOOLS or len(self.files) > MAX_FILES:
            raise PackError(f"at most {MAX_TOOLS} tools and {MAX_FILES} files")
        for what, items, key in (("tool", self.tools, lambda t: t.name), ("file", self.files, lambda f: f.path.casefold())):
            if len({key(i) for i in items}) != len(items):
                raise PackError(f"two {what}s of one name")
        for f in self.files:
            _path("a file path", f.path, _TEXT_EXT)
            _text(f"the text of {f.path}", f.text, MAX_TEXT)
        if sum(len(t.source) for t in self.tools) + sum(len(f.text) for f in self.files) > MAX_TOTAL:
            raise PackError(f"a pack holds at most {MAX_TOTAL} characters")

    @classmethod
    def from_dict(cls, d) -> Pack:
        """Strict: exactly these keys, these types. The body of a pack file and the result of reading pack.toml both come through here."""
        _only(d, ("format", "name", "version", "summary", "tools", "files"), "the pack")
        if d["format"] != FORMAT or type(d["format"]) is not int:
            raise PackError("an unknown pack format")
        if not isinstance(d["tools"], list) or not isinstance(d["files"], list):
            raise PackError("tools and files must be lists")
        if len(d["tools"]) > MAX_TOOLS or len(d["files"]) > MAX_FILES:
            raise PackError(f"at most {MAX_TOOLS} tools and {MAX_FILES} files")
        for t in d["tools"]:
            _only(t, ("name", "usage", "source"), "a tool")
        for f in d["files"]:
            _only(f, ("path", "text"), "a file")
        return cls(d["name"], d["version"], d["summary"], tuple(Tool(t["name"], t["usage"], t["source"]) for t in d["tools"]),
                   tuple(PackFile(f["path"], f["text"]) for f in d["files"]))

    def body(self) -> bytes:
        """The canonical JSON a pack file holds: the same pack always gives the same bytes."""
        d = {"format": FORMAT, "name": self.name, "version": self.version, "summary": self.summary,
             "tools": [{"name": t.name, "usage": t.usage, "source": t.source} for t in self.tools],
             "files": [{"path": f.path, "text": f.text} for f in self.files]}
        return json.dumps(d, sort_keys=True, separators=(",", ":")).encode()

    def capabilities(self) -> tuple[Capability, ...]:
        return tuple(Capability("command", t.name, t.usage) for t in self.tools)


def _unique_pairs(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("a key twice")
    return d


def _never(_):
    raise ValueError("not a JSON number")


def _decode_body(body: bytes) -> Pack:
    try:
        return Pack.from_dict(json.loads(body.decode(), object_pairs_hook=_unique_pairs, parse_constant=_never))
    except (ValueError, RecursionError) as e:   # PackError is a ValueError: its own words are kept, a parser's are not shown
        raise e if isinstance(e, PackError) else PackError("the pack's body is not valid JSON of the pack format") from None


# ------------------------------------------------------------------------------------------------------------------ the file
def encode_pack(pack: Pack, old: Manifest | None = None, reason="exported") -> bytes:
    """The pack file: a PACK layer, read-only, with the manifest `advance` makes from `old` (None: a first generation)."""
    body = pack.body()
    m = advance(old, body, Change("host", reason, pack.summary, pack.capabilities()))
    check(old, m, body, [t.name for t in pack.tools])
    return encode_layer(LayerType.PACK, body, NO_ABI, flags=FLAG_READ_ONLY, manifest=m.encode())


def open_pack(data: bytes) -> tuple[Pack, Manifest]:
    """Everything import checks, on the bytes of a pack file. PackError for anything wrong."""
    try:
        layer = decode_layer(data, LayerType.PACK)
        if layer.flags & FLAG_PRIVATE or not layer.manifest:
            raise PackError("the layer is marked private or has no manifest")
        m = Manifest.decode(layer.manifest)
        if m.body != body_digest(layer.payload):
            raise PackError("the manifest does not describe the body")
    except PackError:
        raise
    except LayerError as e:
        raise PackError(f"not a pack file: {_show(e, 80)}") from None
    pack = _decode_body(layer.payload)
    told = {c.name: (c.kind, c.example) for c in m.capabilities}
    real = {c.name: (c.kind, c.example) for c in pack.capabilities()}
    if told != real or len(told) != len(m.capabilities) or m.summary != pack.summary:
        bad = sorted(set(told) ^ set(real)) or sorted(n for n in told if told[n] != real[n]) or ["the summary or a duplicate"]
        raise PackError(f"the manifest does not say what the pack holds ({_show(bad[0])})")
    return pack, m


def _bounded_read(path, limit) -> bytes:
    with open(path, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise PackError("not a plain file")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise PackError(f"a file over {limit} bytes")
    return data


def _abs(path) -> str:
    """A path as the user meant it: `~` is the home folder (a shell does not expand it after `--state-dir=`), then made absolute."""
    return os.path.abspath(os.path.expanduser(os.fspath(path)))


def _packs_dir(state_dir):
    return os.path.join(_abs(state_dir), PACKS_DIR)


def _pack_path(state_dir, name):
    _str("the pack's name", name, _NAME)
    return os.path.join(_packs_dir(state_dir), name + ".tmk")


def import_pack(file, state_dir) -> Pack:
    """Installs a pack file as <state_dir>/packs/<name>.tmk, read-only. PackError (nothing written) for anything wrong."""
    try:
        data = _bounded_read(_abs(file), MAX_IMPORT)
    except OSError as e:
        raise PackError(f"cannot read the file: {e.strerror}") from None
    pack, old = open_pack(data)
    dest = _pack_path(state_dir, pack.name)
    if os.path.lexists(dest):
        raise PackError(f"a pack named {pack.name} is installed: remove it first")
    src = _show(os.path.basename(str(file)), 60)
    out = encode_pack(pack, old, f"imported from {src}, unsigned")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    atomic_write(dest, out, 0o444)
    return pack


def installed(state_dir) -> tuple[list[Pack], list[str]]:
    """(the packs in <state_dir>/packs, a problem line for every file there that is not a valid pack of its own name)."""
    packs, problems, root = [], [], _packs_dir(state_dir)
    for fn in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        try:
            pack, _ = open_pack(_bounded_read(os.path.join(root, fn), MAX_IMPORT))
            if fn != pack.name + ".tmk":
                raise PackError("the file is not named after its pack")
            packs.append(pack)
        except (PackError, OSError) as e:
            problems.append(f"{_show(fn)}: {_show(e if isinstance(e, PackError) else e.strerror, 80)}")
    return packs, problems


def remove_pack(name, state_dir) -> None:
    """Deletes <state_dir>/packs/<name>.tmk (the one file), and the folder when it is then empty."""
    path = _pack_path(state_dir, name)
    try:
        if stat.S_ISDIR(os.lstat(path).st_mode):
            raise PackError("not a pack file")
    except FileNotFoundError:
        raise NoPack(f"no pack named {name}") from None
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)    # Windows will not delete a read-only file
    except OSError:
        pass
    os.unlink(path)
    fsync_dir(os.path.dirname(path))
    try:
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass


# ------------------------------------------------------------------------------------------------------------------ export
def _read_inside(root, rel, limit) -> bytes:
    """The bytes of root/rel, where no part of the way is a link or a junction and the file is plain, single and small."""
    here = root
    for part in rel.split("/"):
        here = os.path.join(here, part)
        try:
            st = os.lstat(here)
        except OSError:
            raise PackError(f"{_show(rel)} cannot be read") from None
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise PackError(f"{_show(rel)} is, or sits behind, a link")
    if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
        raise PackError(f"{_show(rel)} is not a plain file with one name")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(here, flags)
    except OSError:
        raise PackError(f"{_show(rel)} cannot be read") from None
    with os.fdopen(fd, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise PackError(f"{_show(rel)} is over {limit} bytes")
    if data[:4] == b"TMK2":
        raise PackError(f"{_show(rel)} is a TMK2 layer, which a pack never carries")
    return data


def _utf8(rel, data):
    try:
        return data.decode()
    except UnicodeDecodeError:
        raise PackError(f"{_show(rel)} is not UTF-8 text") from None


def _may_replace(out):
    """`out` is free, or is a pack file made before (a second export of the same folder): never a file of the user's."""
    if not os.path.lexists(out):
        return
    try:
        if stat.S_ISLNK(os.lstat(out).st_mode):
            raise PackError("not a pack")
        open_pack(_bounded_read(out, MAX_IMPORT))
    except (PackError, OSError):
        raise PackError(f"{_show(os.path.basename(out), 60)} exists and is not a pack: export will not overwrite it") from None


def _decoded_strings(value, where):
    """(where, text) of every string in a decoded TOML value, keys too: a TOML escape (\\u0067hp_...) or a line continuation spells
    a secret that the raw text of pack.toml does not hold."""
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _decoded_strings(k, f"{where} key")
            yield from _decoded_strings(v, f"{where}.{k}" if where else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _decoded_strings(v, f"{where}[{i}]")


def export_pack(src, out, vault) -> Pack:
    """Packs <src>/pack.toml and the files it names into the pack file `out`. `vault` (security.Vault) judges every text and every
    string pack.toml decodes to: one secret anywhere refuses the whole export. PackError, and no file written, for anything wrong,
    and for an `out` that is a file of the user's and not a pack."""
    out = _abs(out)
    _may_replace(out)
    pack = pack_from_dir(src, vault)
    atomic_write(out, encode_pack(pack))
    return pack


def pack_from_dir(src, vault) -> Pack:
    """The pack that <src>/pack.toml and the files it names make (what `export_pack` writes), checked by `vault` as there. PackError for anything wrong."""
    root = os.path.realpath(_abs(src))
    toml = _utf8("pack.toml", _read_inside(root, "pack.toml", MAX_TOML))
    try:
        doc = tomllib.loads(toml)
    except (tomllib.TOMLDecodeError, RecursionError, ValueError):
        raise PackError("pack.toml is not valid TOML") from None
    _only(doc, ("pack",), "pack.toml", ("tool", "file"))
    meta, tools, files = doc["pack"], doc.get("tool", []), doc.get("file", [])
    _only(meta, ("name", "version", "summary"), "[pack]")
    if not isinstance(tools, list) or not isinstance(files, list) or len(tools) > MAX_TOOLS or len(files) > MAX_FILES:
        raise PackError(f"[[tool]] and [[file]] are lists of at most {MAX_TOOLS} and {MAX_FILES}")
    texts = {"pack.toml": toml}
    named = set()

    def once(rel):
        if rel.casefold() in named:
            raise PackError("one file is named twice")
        named.add(rel.casefold())
        return rel
    d = {"format": FORMAT, **meta, "tools": [], "files": []}
    for t in tools:
        _only(t, ("name", "source"), "[[tool]]", ("usage",))
        rel = once(_path("a tool's source", t["source"], _SOURCE_EXT))
        texts[rel] = _utf8(rel, _read_inside(root, rel, MAX_SOURCE))
        d["tools"].append({"name": t["name"], "usage": t.get("usage", t["name"]), "source": texts[rel]})
    for f in files:
        _only(f, ("path",), "[[file]]")
        rel = once(_path("a file path", f["path"], _TEXT_EXT))
        texts[rel] = _utf8(rel, _read_inside(root, rel, MAX_TEXT * 4))
        d["files"].append({"path": rel, "text": texts[rel]})
    pack = Pack.from_dict(d)
    found = [f"{rel} line {line}: {kind}" for rel, text in texts.items() for line, kind in vault.findings(text)]
    found += [f"pack.toml {where}: {kind}" for where, text in _decoded_strings(doc, "") for _, kind in vault.findings(text)]
    if found:
        raise PackError(f"{len(found)} secret(s) found, nothing exported: " + "; ".join(found[:10]) + ("; ..." if len(found) > 10 else ""))
    return pack


def shipped(root) -> dict[str, str]:
    """{tool name: pack name} for the packs of tmk's own repo (<root>/packs/NAME/pack.toml), read from the folder: the cockpit builds the ones a world lacks when it
    starts. Names only; `pack_from_dir` checks the whole pack when it is built. A folder with no readable pack.toml is not a pack, and a tool whose source file is not
    there (packs/conway holds the recipe of packs/conway.tmk, its source lives in examples/apps/conway) is not shipped."""
    out = {}
    try:
        names = sorted(os.listdir(os.path.join(root, "packs")))
    except OSError:      # (an installed tmk with no packs folder ships no pack)
        return out
    for name in names:
        try:
            with open(os.path.join(root, "packs", name, "pack.toml"), "rb") as f:
                out.update({t["name"]: name for t in tomllib.load(f).get("tool", []) if os.path.isfile(os.path.join(root, "packs", name, t["source"]))})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


OFFERED = "shipped-packs"      # in the state dir, a name a line: the shipped packs this world was given (one the person removed is not built again at a start)


def offered(state_dir) -> set[str]:
    try:
        with open(os.path.join(_abs(state_dir), OFFERED), encoding="utf-8") as f:
            return set(f.read().split())
    except (OSError, ValueError):
        return set()


def offer(state_dir, names) -> None:
    atomic_write(os.path.join(_abs(state_dir), OFFERED), "\n".join(sorted(offered(state_dir) | set(names))).encode(), 0o600)


def ships(pack, root, vault) -> bool:
    """Is `pack` the very pack that <root>/packs/<its name> makes: a pack of tmk's own repo, part of tmk like the shipped apps and skills (its
    tools are not web text)? Compared by content, so a file from anywhere else that only has the same name is not."""
    try:
        return pack_from_dir(os.path.join(root, "packs", pack.name), vault).body() == pack.body()
    except (PackError, OSError):
        return False


# ------------------------------------------------------------------------------------------------------------------ command line
def main(argv=None, out=None, err=None, env=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    state = argparse.ArgumentParser(add_help=False)
    state.add_argument("--state-dir", default=None, help="default: the cockpit's own (TMK_STATE_DIR or XDG_DATA_HOME)")
    ap = argparse.ArgumentParser(prog="python -m tmk.packs", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="pack DIR/pack.toml into OUT")
    e.add_argument("dir")
    e.add_argument("out")
    sub.add_parser("import", parents=[state], help="install a pack file").add_argument("file")
    sub.add_parser("list", parents=[state], help="the installed packs")
    sub.add_parser("remove", parents=[state], help="delete an installed pack").add_argument("name")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "export":
            p = export_pack(a.dir, a.out, Vault(env))
            print(f"exported {p.name} {p.version}: {len(p.tools)} tools, {len(p.files)} files -> {a.out}", file=out)
            return 0
        from .userfs import (
            default_state_dir,  # not at the top: userfs will import the layers that import this module
        )
        sd = a.state_dir or default_state_dir()
        if a.cmd == "import":
            p = import_pack(a.file, sd)
            print(f"imported {p.name} {p.version} (unsigned, web trust, nothing runs): {len(p.tools)} tools, {len(p.files)} files",
                  file=out)
        elif a.cmd == "remove":
            remove_pack(a.name, sd)
            print(f"removed {a.name}", file=out)
        else:
            packs, problems = installed(sd)
            for p in packs:
                print(f"{p.name} {p.version}  {len(p.tools)} tools  {p.summary}", file=out)
            for line in problems:
                print(f"problem: {line}", file=err)
        return 0
    except PackError as e:
        print(f"tmk.packs: {e}", file=err)
    except (OSError, ManifestError) as e:
        print(f"tmk.packs: {type(e).__name__}: {getattr(e, 'strerror', None) or _show(e, 80)}", file=err)
    return 1


if __name__ == "__main__":
    sys.exit(main())
