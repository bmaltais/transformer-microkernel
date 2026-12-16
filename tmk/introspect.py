"""What the layers of a state dir are and offer, answered without an engine or a brain (Issue #15): the fact /sys/layers.json (the app `layers`) and `explain <layer>`.

layers(state) reads the header and the manifest of every layer file of the state dir (tmk/layers.py read_head: never the body, so a
layer of any size costs the same), bottom to top: the base kernel, then security, policy, user-code, user-fs, reflex, memory,
context, trace, evo, history, net, ui, style and packs/*. A layer that does not exist is left out; the base kernel is always there, its manifest made from
BASE_HELP, builtins.txt and the usage table below. A damaged layer or one without a manifest is listed with a note, never an exception.
The answer is cached per file on (mtime_ns, ctime_ns, size, inode): a warm call is a few stat calls."""

from __future__ import annotations

import os
import stat
import time
from dataclasses import dataclass

from .kernel import BASE_HELP, BUILTINS_DIR, KERNEL_BIN, builtin_names
from .layers import PRIVATE_TYPES, LayerError, LayerType, read_head
from .manifest import Capability, Entry, Manifest, ManifestError, body_digest

# state dir file -> layer name, bottom to top (the base kernel comes first, packs/*.tmk last)
FILES = (("security", "security.tmk"), ("policy", "policy.tmk"), ("user-code", "user-code.tmk"), ("user-fs", "user-fs.tmk"),
         ("reflex", "reflex.tmk"), ("memory", "memory.tmk"), ("context", "context.tmk"), ("trace", "trace.tmk"), ("evo", "evo.tmk"), ("history", "history.tmk"),
         ("net", "net.tmk"), ("ui", "ui.tmk"), ("style", "style.tmk"), ("skills", "skills.tmk"), ("components", "components.tmk"), ("level", "level.tmk"), ("brains", "brains.tmk"))
EXPECTED = {"security": LayerType.SECURITY, "policy": LayerType.POLICY, "user-code": LayerType.USER_CODE, "user-fs": LayerType.USER_FS,
            "reflex": LayerType.REFLEX, "memory": LayerType.MEMORY, "context": LayerType.CONTEXT, "trace": LayerType.TRACE,
            "evo": LayerType.EVO, "history": LayerType.HISTORY, "net": LayerType.PACK, "ui": LayerType.PACK, "style": LayerType.PACK,
            "skills": LayerType.PACK, "components": LayerType.PACK, "brains": LayerType.PACK}
PACKS = "packs"
CACHE_MAX = 512

BASE_SUMMARY = ("The kernel compiled into the transformer weights: the shell and its commands. It never changes while you work: "
                "only git pull and ./build.sh replace it.")
# What each kernel command is for and how it is typed (the examples use the folders a fresh state dir has). A test fails when a
# command of the kernel is not in this table.
BUILTIN_USAGE = {
    "help": ("help", "lists the commands and the operators"),
    "uname": ("uname", "prints the name of the kernel"),
    "ls": ("ls /home", "lists a folder (a name that ends in / is a folder)"),
    "mkdir": ("mkdir /home/docs", "makes a folder, one level at a time"),
    "cd": ("cd /home/docs", "changes the current folder"),
    "pwd": ("pwd", "prints the current folder"),
    "echo": ("echo hello > /home/note.txt", "prints its words; with > or >> it writes or appends a file"),
    "cat": ("cat /home/note.txt", "prints a file"),
    "wc": ("wc -l /home/note.txt", "counts lines, words and bytes of a file or of its input (-l, -w or -c: only that count)"),
    "rm": ("rm /home/note.txt", "removes files and empty folders; rm -r /home/docs removes a folder and all it holds"),
    "grep": ("grep -i hello /home/note.txt", "prints the lines that contain a text (-i: any case, -v: the lines that do not, -c: only how many)"),
    "head": ("head -n 3 /home/note.txt", "prints the first lines of a file or of its input (-c N: the first N bytes)"),
    "tail": ("tail -n 3 /home/note.txt", "prints the last lines of a file or of its input (-c N: the last N bytes)"),
    "json": ("json /home/wx.json current.temperature_2m", "prints the value at each path of a JSON file or of its input (a . between parts, a number for a place in a list)"),
    "tr": ("tr el ip /home/note.txt", "replaces each character of the first set by the one in the same place of the second"),
    "touch": ("touch /home/empty.txt", "makes an empty file when there is none"),
    "stat": ("stat /home/note.txt", "tells whether a path is a file or a folder, and its size"),
    "ps": ("ps", "lists the running processes"),
    "wait": ("wait", "does nothing and ends at once: a command finishes before the next one starts"),
    "persist": ("persist /home/note.txt", "writes a file into the weights, so it is there at every start"),
    "tas": ("tas /tmp/tool.s", "assembles a tool inside the weights and splices it into the program"),
    "post": ("post 7", "the power-on self-test of the weights, run by the host"),
    "tc": ("tc /home/tool.c -n tool -o /tmp/tool.s", "compiles Tiny C inside the weights into assembly for tas"),
    "write": ("write /home/data 68690a", "writes the bytes of a hex text into a file (with -a it appends)"),
}


@dataclass(frozen=True)
class LayerInfo:
    name: str                        # "base", "user-fs", "packs/<name>" ...
    file: str                        # the path of the layer file
    type: LayerType
    manifest: Manifest | None
    note: str = ""                   # why there is no manifest (an older build wrote it, damaged ...); "" when all is well

    @property
    def private(self) -> bool:
        return self.type in PRIVATE_TYPES


def kernel_commands(builtins_dir=BUILTINS_DIR):
    """Every command of the base kernel, in the order help prints them."""
    return list(dict.fromkeys([*BASE_HELP, *builtin_names(builtins_dir)]))


def _stamp(path):
    st = os.stat(path)
    return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino


_cache: dict[str, tuple[tuple, LayerInfo | None]] = {}


def _cached(path, key, make):
    hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    info = make()
    if len(_cache) >= CACHE_MAX:
        _cache.clear()
    _cache[path] = (key, info)
    return info


def base_info(builtins_dir=BUILTINS_DIR) -> LayerInfo:
    """The base kernel as a layer. Its manifest is made here: the weights carry none."""
    lst = os.path.join(builtins_dir, "builtins.txt")
    try:
        key = (_stamp(KERNEL_BIN)[0], _stamp(lst)[0])
    except OSError:
        key = None   # not built yet, or no sources: made again every time

    def make():
        names = kernel_commands(builtins_dir)
        caps = tuple(Capability("command", n, *BUILTIN_USAGE.get(n, (n, ""))) for n in names)
        built = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(key[0] / 1e9)) if key else "not built"
        man = Manifest(BASE_SUMMARY, caps, 1, (Entry(1, built, "host", "built from the repo"),), body_digest(" ".join(names).encode()))
        return LayerInfo("base", KERNEL_BIN, LayerType.BASE, man)
    return _cached("base:" + builtins_dir, key, make) if key else make()


def _load(name, path) -> LayerInfo:
    """The header and manifest of one layer file, as a LayerInfo. Never raises."""
    want = EXPECTED.get(name, LayerType.PACK)
    try:
        head = read_head(path)
    except (LayerError, ValueError) as e:
        return LayerInfo(name, path, want, None, f"damaged or unreadable ({e})")
    if head.layer_type != want:
        return LayerInfo(name, path, head.layer_type, None, f"holds a {head.layer_type.name} layer, not {want.name}")
    if not head.manifest:
        return LayerInfo(name, path, want, None, "no manifest: written by an older build, it gets one at its next write")
    try:
        return LayerInfo(name, path, want, Manifest.decode(head.manifest))
    except ManifestError as e:
        return LayerInfo(name, path, want, None, f"the manifest is damaged ({e})")


def _file_info(name, path):
    try:
        st = os.stat(path)
    except OSError:
        _cache.pop(path, None)
        return None
    if not stat.S_ISREG(st.st_mode):   # a named pipe would block the read for ever
        return LayerInfo(name, path, EXPECTED.get(name, LayerType.PACK), None, "not a regular file")
    return _cached(path, (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino), lambda: _load(name, path))


def layers(state) -> list[LayerInfo]:
    """The layers of a state dir (a StateDir or its path), bottom to top. The base kernel is always first."""
    root = getattr(state, "path", state)
    out = [base_info()]
    for name, file in FILES:
        if info := _file_info(name, os.path.join(root, file)):
            out.append(info)
    try:
        with os.scandir(os.path.join(root, PACKS)) as it:
            packs = sorted(e.name for e in it if e.name.endswith(".tmk") and e.is_file())
    except OSError:
        packs = []
    for f in packs:
        if info := _file_info(f"{PACKS}/{f[:-4]}", os.path.join(root, PACKS, f)):
            out.append(info)
    return out


def table(infos) -> str:
    """One line per layer: name, type, generation, number of capabilities, last change, summary (or why there is none)."""
    rows = [("layer", "type", "gen", "offers", "changed", "what it is")]
    for i in infos:
        m = i.manifest
        what = m.summary if m else i.note
        rows.append((i.name, i.type.name.lower() + (" (private)" if i.private else ""), str(m.generation) if m else "-",
                     str(len(m.capabilities)) if m else "-", m.changelog[0].updated_at[:10] if m else "-",
                     what if len(what) <= 90 else what[:89] + "..."))
    widths = [max(len(r[c]) for r in rows) for c in range(5)]
    return "\n".join("  ".join(r[c].ljust(widths[c]) for c in range(5)) + "  " + r[5] for r in rows)


def find(infos, name):
    """The layer called `name`: "user-fs", "user-fs.tmk", "packs/x" or just "x" for a pack. None when there is none."""
    name = (name or "").strip()
    name = name.removesuffix(".tmk")
    by = {i.name: i for i in infos}
    return by.get(name) or by.get(f"{PACKS}/{name}")


def explain(infos, name) -> str | None:
    """What a layer is, what it offers (each capability with its usage example) and what changed, in plain text. None when no layer has
    this name (so `explain <something else>` can go to a brain)."""
    info = find(infos, name)
    if info is None:
        return None
    m = info.manifest
    private = ", private (never exported)" if info.private else ""
    lines = [f"{info.name}: {os.path.basename(info.file)}, {info.type.name.lower()} layer{private}"]
    if m is None:
        return "\n".join([*lines, info.note])
    lines += [m.summary, f"generation {m.generation}, changed {m.changelog[0].updated_at}", ""]
    if m.capabilities:
        lines.append("What it offers:")
        width = max(len(c.name) for c in m.capabilities)
        lines += [f"  {c.kind:<7} {c.name:<{width}}  {c.example}" + (f"  ({c.about})" if c.about else "") for c in m.capabilities]
    else:
        lines.append("It offers nothing to call.")
    lines += ["", "Changes, newest first:"]
    lines += [f"  {e.generation:>5}  {e.updated_at}  {e.proposed_by}: {e.reason}" for e in m.changelog]
    return "\n".join(lines)
