"""Direct ramfs access (Issue #8): mount and dump the kernel's ramfs by reading and writing its tables in RAM through
the engine's peek/poke meta commands, with no tokens generated, plus the post-mount engine checkpoint.

Layout (kernel/microkernel.c): itab = 32 x inode(type, parent, size, pad : int32, name[16], pad2[2] : int32), fdata =
32 x FCAP bytes (FCAP is in the kernel's ksyms), cwd = one int32 inode number. The host only ever writes inside those three tables. mount and dump
return None whenever the typed route (userfs.mount_live / dump_live) must handle the state instead; nothing is written
in that case."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import struct
import tempfile
import time

from .kernel import ksyms_path
from .userfs import BASE_DIRS, K_DIR, UserFS

NINODE, NAMELEN = 32, 16
INODE = struct.Struct("<iiii16s8s")
T_FREE, T_FILE, T_DIR = 0, 1, 2
KEEP_CHECKPOINTS = 2
FILE_BYTES = bytes([9, 10, *range(32, 127), *range(128, 256)])   # the kernel drops every other control byte
# successful peeks and pokes of this process (a stats panel reads them)
COUNTS = {"reads": 0, "read_bytes": 0, "writes": 0, "write_bytes": 0}


def _tables(sh):
    """(itab, fdata, cwd, fcap): addresses and the file capacity of the running program, or None (no data symbols, or a
    layout this module does not know)."""
    try:
        with open(ksyms_path(sh.program)) as f:
            ks = json.load(f)
        d, fcap = ks["data"], ks["fcap"]
        sizes = {k: d[k][1] for k in ("itab", "fdata", "cwd")}
        if sizes != {"itab": INODE.size * NINODE, "fdata": NINODE * fcap, "cwd": 4}:
            return None
        return d["itab"][0], d["fdata"][0], d["cwd"][0], fcap
    except (AttributeError, OSError, KeyError, IndexError, TypeError, ValueError):
        return None


def _peek(sh, addr, n):
    r = sh._meta(f"peek {addr} {n}")
    if not r.get("ok"):
        return None
    data = bytes.fromhex(r["hex"])
    COUNTS["reads"] += 1
    COUNTS["read_bytes"] += len(data)
    return data


def _inodes(sh, tables):
    raw = _peek(sh, tables[0], INODE.size * NINODE)
    return None if raw is None else [list(INODE.unpack_from(raw, i * INODE.size)) for i in range(NINODE)]


def _name(node):
    return node[4].split(b"\0")[0]


def _parts(path):
    """Components of a normalised absolute path, or None."""
    parts = path[1:].split("/") if path.startswith("/") else [""]
    return None if any(p in ("", ".", "..") for p in parts) else parts


def _find(nodes, parts):
    ino = 0
    for p in parts:
        if nodes[ino][0] != T_DIR:
            return None
        ino = next((i for i in range(1, NINODE) if nodes[i][0] != T_FREE and nodes[i][1] == ino and _name(nodes[i]) == p.encode()), None)
        if ino is None:
            return None
    return ino


def _place(nodes, parts, kind):
    """Inode of the path: reused when it exists (its kind must match), else the lowest free one. (ino, created) or None."""
    parent = _find(nodes, parts[:-1])
    name = parts[-1].encode()
    if parent is None or nodes[parent][0] != T_DIR or not 0 < len(name) < NAMELEN or any(b < 32 or b == 127 for b in name):
        return None
    ino = _find(nodes, parts)
    if ino is not None:
        return (ino, False) if nodes[ino][0] == kind else None
    ino = next((i for i in range(1, NINODE) if nodes[i][0] == T_FREE), None)
    if ino is None:
        return None
    old = nodes[ino][4]   # like the kernel's ialloc: bytes after the new name's NUL keep their old value
    nodes[ino] = [kind, parent, 0, 0, name + b"\0" + old[len(name) + 1:], b"\0" * 8]
    return ino, True


def _layout(nodes, fs, cwd, fcap):
    """(nodes, {ino: bytes}, cwd inode) after mounting fs the way the typed mount does, or None."""
    dirs = sorted((p for p, (k, _) in fs.entries.items() if k == K_DIR and p not in BASE_DIRS), key=lambda p: (p.count("/"), p))
    files = sorted(fs.files().items())
    data = {}
    for path, kind, content in [(p, T_DIR, b"") for p in dirs] + [(p, T_FILE, d) for p, d in files]:
        parts = _parts(path)
        if parts is None or len(content) > fcap or content.translate(None, FILE_BYTES):
            return None
        placed = _place(nodes, parts, kind)
        if placed is None:
            return None
        if kind == T_FILE:
            nodes[placed[0]][2] = len(content)
            data[placed[0]] = content
    if fs.cwd != "/":
        parts = _parts(fs.cwd)
        cwd = None if parts is None else _find(nodes, parts)
        if cwd is None or nodes[cwd][0] != T_DIR:
            return None
    return nodes, data, cwd


def mount(sh, fs):
    """Write fs into the live ramfs. Returns the stats of userfs.mount_live (+ "via": "dma"), or None."""
    t0 = time.time()
    tables = _tables(sh)
    if tables is None:
        return None
    old = _inodes(sh, tables)
    cwd_raw = _peek(sh, tables[2], 4)
    if old is None or cwd_raw is None:
        return None
    nodes = [list(n) for n in old]
    try:
        laid = _layout(nodes, fs, struct.unpack("<i", cwd_raw)[0], tables[3])
    except UnicodeError:   # a path that is not valid text
        laid = None
    if laid is None:
        return None
    nodes, data, cwd = laid
    writes = [(tables[0] + i * INODE.size, INODE.pack(*nodes[i])) for i in range(NINODE) if nodes[i] != old[i]]
    writes += [(tables[1] + ino * tables[3], d) for ino, d in data.items() if d]
    if cwd != struct.unpack("<i", cwd_raw)[0]:
        writes.append((tables[2], struct.pack("<i", cwd)))
    if writes:
        fd, path = tempfile.mkstemp(prefix="dma-", dir=getattr(sh, "tmp", None))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(b"".join(struct.pack("<II", a, len(b)) + b for a, b in writes))
            if not sh._meta("poke " + path).get("ok"):
                return None
            COUNTS["writes"] += 1
            COUNTS["write_bytes"] += sum(len(b) for _, b in writes)
        finally:
            os.unlink(path)
    return {"entries": len(fs.entries), "lines": 0, "tokens": 0, "seconds": round(time.time() - t0, 3), "errors": [], "via": "dma"}


def absent(sh, paths):
    """The absolute paths (normalised) the ramfs does not hold, read from its inode table: no tokens, no turn. None when the table cannot be
    read (no data symbols, a dead engine): a caller that acts on a path being gone must then act as if it were there."""
    tables = _tables(sh)
    nodes = _inodes(sh, tables) if tables else None
    if nodes is None:
        return None
    try:
        return {p for p in paths if p != "/" and ((parts := _parts(p)) is None or _find(nodes, parts) is None)}
    except UnicodeEncodeError:      # a name that is not text (a stray byte): not told apart, so not called gone
        return None


def dump(sh):
    """Read the live ramfs into a UserFS, equal to userfs.dump_live's, or None."""
    tables = _tables(sh)
    if tables is None:
        return None
    nodes, cwd_raw = _inodes(sh, tables), _peek(sh, tables[2], 4)
    if nodes is None or cwd_raw is None:
        return None
    paths, fs, queue = {0: ""}, UserFS(), [0]
    for ino in queue:
        for i in range(1, NINODE):
            t, parent, size = nodes[i][:3]
            if t == T_FREE or parent != ino:
                continue
            try:
                name = _name(nodes[i]).decode()
            except UnicodeDecodeError:
                return None
            if t not in (T_FILE, T_DIR) or not name or "/" in name or any(ord(c) < 32 or ord(c) == 127 for c in name) \
                    or not 0 <= size <= tables[3] or paths[ino] + "/" + name in fs.entries:
                return None
            paths[i] = paths[ino] + "/" + name
            if t == T_DIR:
                fs.set_dir(paths[i])
                queue.append(i)
            else:
                content = _peek(sh, tables[1] + i * tables[3], size) if size else b""
                if content is None:
                    return None
                fs.set_file(paths[i], content)
    cwd = struct.unpack("<i", cwd_raw)[0]
    if cwd not in paths or (cwd and nodes[cwd][0] != T_DIR):
        return None
    fs.cwd = paths[cwd] or "/"
    return fs


# ------------------------------------------------------------------ mount checkpoint
def mount_checkpoint(state, base_abi, fs):
    """(tag, path) of the engine checkpoint that holds the ramfs mounted from fs, or None when there is nothing to
    mount. The engine only resumes it when its own key (engine, model, program, boot prompt) matches too."""
    if not fs.entries:
        return None
    tag = hashlib.sha256(bytes(base_abi) + fs.tag().encode()).hexdigest()[:32]   # files, dirs, cwd: a pin or a note does not change it
    return tag, os.path.join(state.cache, f"mount-{tag}.ckpt")


def save_mount_checkpoint(sh):
    """After a clean DMA mount: save the engine state under the mount's tag (a failed save only costs the speed-up);
    keep the newest KEEP_CHECKPOINTS files."""
    if not sh._mount_ckpt or sh.mounted.get("via") != "dma" or sh.mounted["errors"]:
        return
    tag, path = sh._mount_ckpt
    if not sh._meta(f"save {tag} {path}").get("ok"):
        return
    with contextlib.suppress(OSError):   # another session on the same state dir may be pruning too
        files = sorted((os.path.join(sh.state.cache, f) for f in os.listdir(sh.state.cache) if f.startswith("mount-") and f.endswith(".ckpt")),
                       key=os.path.getmtime, reverse=True)
        for f in files[KEEP_CHECKPOINTS:]:
            os.unlink(f)
