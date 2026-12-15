"""Direct ramfs access (Issue #8): read the kernel's ramfs by reading its tables in RAM through the engine's peek meta command, with no
tokens generated. A live session with a state dir does not use the ramfs for the user's files: they are in the host file system (tmk/vfs.py,
tmk/shell.py); this module reads the boot files, which the host does once at the start of a live session. (Writing a tree into the ramfs of a
session with no state dir is a test helper: tests/dma_mount.py.)

Layout (kernel/microkernel.c): itab = 32 x inode(type, parent, size, pad : int32, name[16], pad2[2] : int32), fdata =
32 x FCAP bytes (FCAP is in the kernel's ksyms), cwd = one int32 inode number. dump returns None
whenever the tables do not describe a state it can read (a name that is not text, a size over FCAP, a cycle)."""

from __future__ import annotations

import json
import struct

from .kernel import ksyms_path
from .userfs import UserFS

NINODE, NAMELEN = 32, 16
INODE = struct.Struct("<iiii16s8s")
T_FREE, T_FILE, T_DIR = 0, 1, 2
FILE_BYTES = bytes([9, 10, *range(32, 256)])   # what a file may hold: the kernel drops every other control byte of typed text (DEL it keeps)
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


def status(sh):
    """The exit status of the last line the shell ran (the kernel's `exit_status`, set when a line is done), or 0 when it cannot be read."""
    try:
        with open(ksyms_path(sh.program)) as f:
            addr = json.load(f)["data"]["exit_status"][0]
        return struct.unpack("<i", _peek(sh, addr, 4))[0]
    except (AttributeError, OSError, KeyError, IndexError, TypeError, ValueError, struct.error):
        return 0


def _inodes(sh, tables):
    raw = _peek(sh, tables[0], INODE.size * NINODE)
    return None if raw is None else [list(INODE.unpack_from(raw, i * INODE.size)) for i in range(NINODE)]


def _name(node):
    return node[4].split(b"\0")[0]


def dump(sh):
    """Read the live ramfs into a UserFS, or None."""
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
