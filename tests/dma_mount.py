"""Writing a UserFS into the ramfs of a session with no state dir, by poking the kernel's tables (tmk/dma.py has the layout and `dump`, the read back).
The product does not need it (a session with a state dir keeps its files in the host VFS); the tests use it to put a 128 KiB source or a whole tree in
a ramfs session at no token cost."""
import os
import struct
import tempfile
import time

from tmk.dma import (
    COUNTS,
    FILE_BYTES,
    INODE,
    NAMELEN,
    NINODE,
    T_DIR,
    T_FILE,
    T_FREE,
    _inodes,
    _name,
    _peek,
    _tables,
)
from tmk.userfs import BASE_DIRS, K_DIR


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
    """(nodes, {ino: bytes}, cwd inode) after mounting fs into the ramfs, or None."""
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
    """Write fs into the live ramfs. Returns {"entries", "lines", "tokens", "seconds", "errors", "via": "dma"}, or None."""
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
