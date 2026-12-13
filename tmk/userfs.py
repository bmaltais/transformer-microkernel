"""Milestone 2 (Issue #7): Base ROM + user state dir + sparse user-fs.tmk overlay + user-code.tmk.

Base ROM  = the repo-owned build (build-out/microkernel.{txt,bin,ksyms.json}): immutable kernel + core builtins,
            updated by 'git pull' + ./build.sh. Never written by a user session in state-dir mode.
State dir = $TMK_STATE_DIR, else $XDG_DATA_HOME/tmk-os/default (XDG default ~/.local/share), or --state-dir PATH;
            outside the repo:
  user-fs.tmk    TMK2 USER_FS layer: the ramfs (dirs, files incl. /src/*.c, /src/builtins/*.c, /etc/memory) + cwd, and
                 host documents (K_DOC: the cockpit's /ui and /memory) that are never mounted
  user-code.tmk  TMK2 USER_CODE layer: user tools compiled in-weights from /src (tc -> tas -> live splice), stamped
                 with the base_abi_hash of the ROM they were built against
  code/          working kernel = Base ROM + spliced user tools (evolve mode; ext_tools.json journal)
  kernel/        kernel sources for clang grows in evolve mode (copied from the repo once)
  slots/         rollback slots: the previous user-fs.tmk / user-code.tmk generations (newest SLOTS kept)
  cache/         post-boot engine checkpoints of the base kernel (--boot-checkpoint)
  pending.json   write-ahead of the cockpit runtime (Pending); splicing: marker while the files of code/ are replaced

user-fs.tmk payload is sparse and address-keyed: one entry per live path (the ramfs address), sorted. Overwriting a
file replaces its entry, deleting removes it; each sync rewrites the layer atomically from the live table, so the
file is always exactly the live state (no append log, tombstones or GC). Load = mount: the entries are written
straight into the live kernel ramfs after boot (base boot checkpoint first, untouched): by writing its tables in RAM
(tmk/dma.py), else with the kernel's own mkdir / echo / write builtins; nothing is added to the shell history or replay
log. cache/ also holds the post-mount checkpoints (mount-<tag>.ckpt, newest two)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import struct
import sys
import threading
import time

from .hostos import try_lock
from .layers import LayerError, LayerType, atomic_write, encode_layer, fsync_dir, read_layer, unique_suffix

FS_NAME, CODE_NAME = "user-fs.tmk", "user-code.tmk"
SLOTS = 3
K_DIR, K_FILE, K_DOC = 0, 1, 2   # K_DOC: a host document (cockpit /ui, /memory) that lives in the layer and is never mounted
LINE_MAX = 440   # bytes per injected command line (kernel line buffer is 511)
BASE_DIRS = ("/tmp", "/home")
UFS_MAGIC = b"UFS1"
# Typed mount only (tmk/dma.py has no such limit): a typed byte costs about 2,000 tokens and a session ends at 50M
# (--max-gen), so a larger mount is refused up front (user-fs.tmk untouched, no write-back).
MOUNT_BYTE_BUDGET = 16_000


def default_state_dir():
    env = os.environ.get("TMK_STATE_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(os.path.abspath(data), "tmk-os", "default")


def log(msg):
    print("[tmk] " + msg, file=sys.stderr)


class StateLocked(RuntimeError):
    """Another process holds this state dir."""


def lock_state(state):
    """Take the one-process-per-state-dir lock (runtime.lock); returns the descriptor, and closing it drops the lock.
    The cockpit and the console both take it, so they cannot write the same state dir at once."""
    fd = os.open(os.path.join(state.path, "runtime.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try_lock(fd)
    except OSError:
        os.close(fd)
        raise StateLocked(f"{state.path} is in use by another tmk-os process") from None
    return fd


class StateDir:
    def __init__(self, path=None):
        self.path = os.path.abspath(os.path.expanduser(path or default_state_dir()))
        for d in ("", "slots", "cache"):
            os.makedirs(os.path.join(self.path, d), exist_ok=True)
        self.lock = threading.RLock()   # user-fs.tmk is read-modified-written by the runtime (sync) and by the document store
        self.marker = os.path.join(self.path, "splicing")   # present while the files of code/ are being replaced
        self.pending_path = os.path.join(self.path, "pending.json")
        self.fs_path = os.path.join(self.path, FS_NAME)
        self.code_path = os.path.join(self.path, CODE_NAME)
        self.code_dir = os.path.join(self.path, "code")
        self.kernel_dir = os.path.join(self.path, "kernel")
        self.cache = os.path.join(self.path, "cache")
        self.slots = os.path.join(self.path, "slots")

    def rotate(self, path):
        """Keep the current generation of a layer as rollback slot <name>.1 (older ones shift, SLOTS kept)."""
        if not os.path.exists(path):
            return
        name = os.path.basename(path)
        for i in range(SLOTS, 1, -1):
            src = os.path.join(self.slots, f"{name}.{i - 1}")
            if os.path.exists(src):
                os.replace(src, os.path.join(self.slots, f"{name}.{i}"))
        shutil.copy2(path, os.path.join(self.slots, f"{name}.1"))

    def slot_files(self, name):
        return [os.path.join(self.slots, f"{name}.{i}") for i in range(1, SLOTS + 1)
                if os.path.exists(os.path.join(self.slots, f"{name}.{i}"))]


# ------------------------------------------------------------------ USER_FS payload
class UserFS:
    """Sparse address-keyed ramfs table: path -> (kind, bytes), plus the host documents of the layer (never mounted).
    docs None = unknown: save_userfs keeps the documents the file already holds."""

    def __init__(self, entries=None, cwd="/", docs=None):
        self.entries: dict[str, tuple[int, bytes]] = dict(entries or {})
        self.cwd = cwd
        self.docs: dict[str, bytes] | None = None if docs is None else dict(docs)

    def __eq__(self, other):
        return (isinstance(other, UserFS) and self.entries == other.entries and self.cwd == other.cwd
                and (self.docs or {}) == (other.docs or {}))

    def set_file(self, path, data: bytes):
        self.entries[path] = (K_FILE, bytes(data))

    def set_dir(self, path):
        self.entries[path] = (K_DIR, b"")

    def delete(self, path):
        for p in [p for p in self.entries if p == path or p.startswith(path.rstrip("/") + "/")]:
            del self.entries[p]

    def files(self):
        return {p: d for p, (k, d) in self.entries.items() if k == K_FILE}

    def tag(self) -> str:
        """Identity of the mountable state (files, dirs, cwd): what a write-ahead line was run on. Documents are not in it."""
        return hashlib.sha256(UserFS(self.entries, self.cwd).encode()).hexdigest()

    def encode(self) -> bytes:
        cw = self.cwd.encode()
        items = [(p, k, d) for p, (k, d) in self.entries.items()] + [(p, K_DOC, d) for p, d in (self.docs or {}).items()]
        out = [UFS_MAGIC, struct.pack("<IH", len(items), len(cw)), cw]
        for p, k, d in sorted(items, key=lambda i: i[:2]):
            pb = p.encode()
            out += [struct.pack("<BHI", k, len(pb), len(d)), pb, d]
        return b"".join(out)

    @classmethod
    def decode(cls, b: bytes):
        if b[:4] != UFS_MAGIC:
            raise LayerError("USER_FS payload: bad magic")
        try:
            n, cl = struct.unpack_from("<IH", b, 4)
            o = 10
            cwd = b[o:o + cl].decode()
            o += cl
            fs = cls(cwd=cwd or "/", docs={})
            for _ in range(n):
                k, pl, dl = struct.unpack_from("<BHI", b, o)
                o += 7
                if k not in (K_DIR, K_FILE, K_DOC) or o + pl + dl > len(b):
                    raise LayerError("USER_FS payload: entry out of bounds")
                p = b[o:o + pl].decode()
                o += pl
                if k == K_DOC:
                    fs.docs[p] = b[o:o + dl]
                else:
                    fs.entries[p] = (k, b[o:o + dl])
                o += dl
        except (struct.error, UnicodeDecodeError) as e:
            raise LayerError(f"USER_FS payload: {e}") from None
        if o != len(b):
            raise LayerError("USER_FS payload: trailing bytes")
        return fs


def quarantine_file(path, tag="corrupt"):
    """Move a layer file aside under a unique name (never overwrites an earlier quarantined copy). Returns the new path."""
    bad = path + f".{tag}-{unique_suffix()}"
    os.replace(path, bad)
    return bad


def quarantine(state: StateDir, tag="corrupt"):
    """Move user-fs.tmk aside under a unique name, and with it the cockpit's pending lines: they ran on the state that is gone,
    so no later open may run or delete them. (path, text for the warning)"""
    bad = quarantine_file(state.fs_path, tag)
    kept = Pending(state.pending_path).set_aside()
    return bad, f"moved to {bad}" + (f"; the commands run since the last save are kept in {kept}" if kept else "")


def load_slot_userfs(state: StateDir):
    """(UserFS, slot path) of the newest decodable rollback slot, else (empty UserFS, None)."""
    for s in state.slot_files(FS_NAME):
        try:
            return UserFS.decode(read_layer(s, LayerType.USER_FS).payload), s
        except LayerError:
            continue
    return UserFS(), None


def load_userfs(state: StateDir):
    """(UserFS, warning). A corrupt / truncated user-fs.tmk is moved aside and the newest valid rollback slot is
    used (else an empty fs); user data is never silently overwritten."""
    with state.lock:
        return _load_userfs(state)


def read_saved(state: StateDir) -> UserFS:
    """What user-fs.tmk holds, read only: an empty UserFS when it is missing or damaged (load_userfs reports and repairs that)."""
    try:
        return UserFS.decode(read_layer(state.fs_path, LayerType.USER_FS).payload)
    except (LayerError, OSError):
        return UserFS()


def load_or_recover(state: StateDir, path, layer_type, decode, empty, aside=None, mode=None,
                    restored="mounted rollback slot", fresh="starting with an empty user fs"):
    """(value, warning) for one layer file, the same way for every layer. decode(Layer) -> value, raising LayerError.
    A missing file gives (empty(), None). A file that is corrupt, truncated or of another layer_type is moved aside under a unique
    name (aside() -> text for the warning, default: quarantine_file) and the newest valid rollback slot becomes the file again, so
    a later open does not start empty; with no valid slot the result is empty() and the warning says so. Data is never
    silently overwritten."""
    if not os.path.exists(path):
        return empty(), None
    try:
        return decode(read_layer(path, layer_type)), None
    except LayerError as e:
        name = os.path.basename(path)
        warn = f"{name} rejected ({e}); " + (aside() if aside else f"moved to {quarantine_file(path)}")
        for s in state.slot_files(name):
            try:
                value = decode(read_layer(s, layer_type))
                with open(s, "rb") as f:
                    atomic_write(path, f.read(), mode)   # the slot is the saved file again: a later open must not start empty
                warn += f"; {restored} {os.path.basename(s)}"
                log(warn)
                return value, warn
            except (LayerError, OSError):
                continue
        warn += f"; {fresh}"
        log(warn)
        return empty(), warn


def _load_userfs(state: StateDir):
    return load_or_recover(state, state.fs_path, LayerType.USER_FS, lambda layer: UserFS.decode(layer.payload), UserFS,
                           aside=lambda: quarantine(state)[1])


def _stored_abi(state: StateDir):
    """The base_abi_hash the file was stamped with (a document write keeps it), else the repo ROM's."""
    try:
        return read_layer(state.fs_path, LayerType.USER_FS).base_abi_hash
    except (LayerError, OSError):
        from .kernel import KERNEL_TXT
        from .layers import compute_base_abi_hash

        return compute_base_abi_hash(KERNEL_TXT)


def save_userfs(state: StateDir, fs: UserFS, base_abi_hash=None, rotate=True) -> bool:
    """Atomic write-back (temp + fsync + rename) when the content changed; the previous generation becomes slot 1 (not with
    rotate=False: a save after every line would fill the slots with the last few lines).
    fs.docs None keeps the documents the file holds; base_abi_hash None keeps its stamp."""
    with state.lock:
        if fs.docs is None:
            try:
                docs = UserFS.decode(read_layer(state.fs_path, LayerType.USER_FS).payload).docs
            except (LayerError, OSError):
                docs = {}
            fs = UserFS(fs.entries, fs.cwd, docs)
        data = encode_layer(LayerType.USER_FS, fs.encode(), base_abi_hash if base_abi_hash is not None else _stored_abi(state))
        if os.path.exists(state.fs_path):
            with open(state.fs_path, "rb") as f:
                if f.read() == data:
                    return False
            if rotate:
                state.rotate(state.fs_path)
        atomic_write(state.fs_path, data)
        return True


class PendingLines(RuntimeError):
    """The cockpit left commands in pending.json that still match the saved files: only the cockpit may run them again."""


class Pending:
    """The write-ahead file: one JSON header with the tag of the state the lines ran on (UserFS.tag), then one JSON string per
    line, each after a newline and fsynced (a torn last line is skipped). A tag that does not match the saved state means a sync
    wrote user-fs.tmk and died before clearing this file: the lines are in it already, so they are dropped, never run twice."""

    def __init__(self, path):
        self.path = path

    def lines(self, tag):
        """(lines to re-run, lines dropped)."""
        try:
            with open(self.path) as f:
                rows = [ln for ln in f.read().split("\n") if ln.strip()]
        except OSError:
            return [], 0
        lines = []
        for r in rows[1:]:
            try:
                lines.append(json.loads(r))
            except ValueError:
                pass
        try:
            same = json.loads(rows[0]).get("tag") == tag
        except (ValueError, IndexError, AttributeError):
            same = False
        return (lines, 0) if same else ([], len(lines))

    def add(self, tag, line):
        new = not os.path.exists(self.path)
        with open(self.path, "a") as f:
            if new:
                f.write(json.dumps({"tag": tag}))
            f.write("\n" + json.dumps(line))
            f.flush()
            os.fsync(f.fileno())
        if new:
            fsync_dir(os.path.dirname(self.path))

    def set_aside(self):
        """Keep lines that cannot be re-run as <path>.failed (a unique name when one is there already), out of the way of the
        next open. Returns the new path, or None when there was nothing to keep."""
        dest = self.path + ".failed"
        if os.path.exists(dest):
            dest += f"-{unique_suffix()}"
        try:
            os.replace(self.path, dest)
        except FileNotFoundError:
            return None
        return dest

    def clear(self):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.path)


# ------------------------------------------------------------------ USER_CODE payload
def load_usercode(state: StateDir):
    """(base_abi_hash bytes | None, meta dict). Missing / corrupt -> (None, {}) = must rebuild."""
    if not os.path.exists(state.code_path):
        return None, {}
    try:
        lay = read_layer(state.code_path, LayerType.USER_CODE)
        return lay.base_abi_hash, json.loads(lay.payload.decode())
    except (LayerError, ValueError) as e:
        log(f"{CODE_NAME} rejected ({e}); user tools will be rebuilt from /src")
        return None, {}


def save_usercode(state: StateDir, base_abi_hash, meta):
    state.rotate(state.code_path)
    atomic_write(state.code_path, encode_layer(LayerType.USER_CODE, json.dumps(meta, sort_keys=True).encode(), base_abi_hash))


def code_artifacts_valid(state: StateDir, base_abi_hash) -> bool:
    h, _ = load_usercode(state)
    return h == base_abi_hash and all(os.path.exists(os.path.join(state.code_dir, "microkernel." + e)) for e in ("txt", "bin", "ksyms.json"))


def refresh_kernel_dir(state: StateDir, base_kernel):
    """B2: <state>/kernel = the repo's kernel/ (upgraded ROM sources), keeping only user-created builtins (a
    builtins/<name>.c the ROM does not ship, plus its builtins.txt entry). ROM files always win, so the next
    grow/optimize builds against the new ROM. Returns the preserved builtin names."""
    old_b, rom_b = os.path.join(state.kernel_dir, "builtins"), os.path.join(base_kernel, "builtins")
    rom = set(os.listdir(rom_b)) if os.path.isdir(rom_b) else set()
    keep, old_list = {}, []
    if os.path.isdir(old_b):
        for f in os.listdir(old_b):
            if f.endswith(".c") and f not in rom:
                with open(os.path.join(old_b, f), "rb") as fh:
                    keep[f] = fh.read()
        if os.path.exists(os.path.join(old_b, "builtins.txt")):
            with open(os.path.join(old_b, "builtins.txt")) as fh:
                old_list = [ln.strip() for ln in fh if ln.strip()]
    tmp = state.kernel_dir + f".new-{unique_suffix()}"
    shutil.copytree(base_kernel, tmp)
    for f, data in keep.items():
        with open(os.path.join(tmp, "builtins", f), "wb") as fh:
            fh.write(data)
    lst = os.path.join(tmp, "builtins", "builtins.txt")
    if keep and os.path.exists(lst):
        with open(lst) as fh:
            names = [ln.strip() for ln in fh if ln.strip()]
        names += [n for n in old_list if n + ".c" in keep and n not in names]
        with open(lst, "w") as fh:
            fh.write(chr(10).join(names) + chr(10))
    if os.path.exists(state.kernel_dir):
        trash = state.kernel_dir + f".old-{unique_suffix()}"
        os.replace(state.kernel_dir, trash)
        os.replace(tmp, state.kernel_dir)
        shutil.rmtree(trash, ignore_errors=True)
    else:
        os.replace(tmp, state.kernel_dir)
    return sorted(f[:-2] for f in keep)


def refresh_code_dir(state: StateDir, base_out, base_kernel=None):
    """Fresh working kernel = Base ROM artifacts (drops tools spliced against an older ROM)."""
    shutil.rmtree(state.code_dir, ignore_errors=True)
    os.makedirs(state.code_dir)
    for f in ("microkernel.txt", "microkernel.bin", "microkernel.ksyms.json", "microkernel.wasm", "allocation.yaml"):
        if os.path.exists(os.path.join(base_out, f)):
            shutil.copy2(os.path.join(base_out, f), state.code_dir)
    if base_kernel:   # called on a base_abi_hash mismatch: refresh the kernel sources too (B2)
        return refresh_kernel_dir(state, base_kernel)
    return []


# ------------------------------------------------------------------ live ramfs <-> UserFS
def quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


DUMP_MAX_TOKENS = 50_000_000


def _raw(sh, line, undo=False):
    """Run a host-internal line on a LiveShell without recording it (history / steps / replay untouched).
    undo=True (read-only lines): the turn runs under the engine watchdog and is then restored away, so a dump adds
    nothing to the live KV/hull context (or the pid counter)."""
    if undo:
        st = sh.run(line, max_tokens=DUMP_MAX_TOKENS)
        if st.get("aborted"):
            raise RuntimeError(f"user-fs dump aborted by the watchdog ({st['aborted']})")
        if sh.history and sh.history[-1] == line:
            sh.history.pop()
        if sh.steps and sh.steps[-1] is st:
            sh.steps.pop()
        rs = sh.restore()
        if not rs.get("ok"):
            raise RuntimeError(f"user-fs dump turn not restored: {rs}")
        return st
    st = sh.run(line)
    if sh.history and sh.history[-1] == line:
        sh.history.pop()
    if sh.steps and sh.steps[-1] is st:
        sh.steps.pop()
    return st


def _lines(cmds):
    out, cur = [], []
    for c in cmds:
        if cur and len("; ".join(cur + [c]).encode()) > LINE_MAX:
            out.append(cur)
            cur = []
        cur.append(c)
    if cur:
        out.append(cur)
    return out


def _batch(sh, cmds):
    """Run commands joined by ';' in lines of <= LINE_MAX bytes; returns per-command record bodies, in order."""
    from .shell import RS, clean

    out = []
    for grp in _lines(cmds):
        recs = [r for r in _raw(sh, "; ".join(grp), undo=True)["stdout"].split(RS) if r]
        out += [clean(r.split("\n", 1)[1]) if "\n" in r else "" for r in recs]
    return out


def dump_live(sh) -> UserFS:
    """Read the live kernel ramfs (ls walk + stat + cat; 'persist' hex for anything that is not plain text). Every
    dump turn is read-only and restored away afterwards (zero net context growth). tmk/dma.py reads the tables directly
    when it can."""
    from . import dma

    if (direct := dma.dump(sh)) is not None:
        return direct
    from .splice import parse_wfs_frames   # numpy: only the typed fallback needs it
    fs = UserFS()
    queue = ["/"]
    while queue:
        nxt = []
        for d, body in zip(queue, _batch(sh, ["ls " + quote(d) for d in queue])):
            for name in body.split("\n"):
                if not name:
                    continue
                p = d.rstrip("/") + "/" + name.rstrip("/")
                if name.endswith("/"):
                    fs.set_dir(p)
                    nxt.append(p)
                else:
                    fs.set_file(p, b"")
        queue = nxt
    files = sorted(fs.files())
    sizes = {}
    for body in _batch(sh, ["stat " + quote(p) for p in files]):
        head, _, tail = body.rstrip("\n").rpartition(": file inode=")
        if head and "size=" in tail:
            sizes[head] = int(tail.split("size=")[1])
    hexed = []
    for p, body in zip(files, _batch(sh, ["cat " + quote(p) for p in files])):
        data = body.encode("utf-8")
        if "\ufffd" in body or len(data) != sizes.get(p, -1):
            hexed.append(p)
        else:
            fs.set_file(p, data)
    for body in _batch(sh, ["persist " + quote(p) for p in hexed]):
        for path, data in parse_wfs_frames(body + "\n"):
            fs.set_file(path, data)
    cwd = _batch(sh, ["pwd"])
    fs.cwd = (cwd[0].strip() if cwd else "") or "/"
    return fs


def _texty(data: bytes):
    try:
        t = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any((ord(ch) < 32 and ch not in "\t\n") or ord(ch) == 127 for ch in t):
        return None
    return t


def file_cmds(path, data: bytes):
    """Kernel commands that recreate one file exactly: echo per text line (fast path); 'write [-a] hex' for a tail
    without newline, overlong lines and non-text bytes."""
    qp = quote(path)
    room = LINE_MAX - len(qp.encode()) - 12
    if not data:
        return [f'write {qp} ""']
    t = _texty(data)
    chunks = []
    if t is not None:
        lines = t.split("\n")
        tail = lines.pop()
        for ln in lines:
            chunks.append(("echo", ln) if len(quote(ln).encode()) <= room else ("hex", (ln + "\n").encode()))
        if tail:
            chunks.append(("hex", tail.encode()))
    else:
        chunks.append(("hex", data))
    cmds, first = [], True
    for kind, v in chunks:
        if kind == "echo":
            cmds.append(f"echo {quote(v)} {'>' if first else '>>'} {qp}")
            first = False
            continue
        step = max(1, room // 2)
        for i in range(0, len(v), step):
            cmds.append(f"write {'' if first else '-a '}{qp} {v[i:i + step].hex()}")
            first = False
    return cmds


def mount_live(sh, fs: UserFS):
    """Write the overlay into the live ramfs on top of the post-boot base state. Returns stats. Typed into the shell
    (about 2,000 tokens a byte) only when tmk/dma.py cannot write the tables directly."""
    from . import dma

    if (stats := dma.mount(sh, fs)) is not None:
        return stats
    t0 = time.time()
    dirs = sorted((p for p, (k, _) in fs.entries.items() if k == K_DIR and p not in BASE_DIRS), key=lambda p: (p.count("/"), p))
    cmds = ["mkdir " + quote(d) for d in dirs]
    for p, d in sorted(fs.files().items()):
        cmds += file_cmds(p, d)
    if fs.cwd and fs.cwd != "/":
        cmds.append("cd " + quote(fs.cwd))
    groups = _lines(cmds)
    need = sum(len("; ".join(g).encode()) + 1 for g in groups)
    if need > MOUNT_BYTE_BUDGET:   # refused before anything is written
        return {"entries": len(fs.entries), "lines": 0, "tokens": 0, "seconds": round(time.time() - t0, 3), "bytes": need,
                "errors": [f"mount needs {need} injected bytes > session budget {MOUNT_BYTE_BUDGET} (not mounted)"]}
    tok, errors, ctx = 0, [], None
    for grp in groups:
        st = _raw(sh, "; ".join(grp))
        tok += st["generated_tokens"]
        ctx = st["context_tokens"]
        errors += mount_errors(st["stdout"], len(grp))
    return {"entries": len(fs.entries), "lines": len(groups), "tokens": tok, "seconds": round(time.time() - t0, 3),
            "errors": errors, "context": ctx}


def mount_errors(stdout: str, n_cmds: int):
    """B1: mount commands print nothing on success, so every non-echo output line is an error (e.g.
    'sh: /home/zz: cannot write', 'write: bad hex', not-found), and so is a record count != command count."""
    from .shell import RS, clean

    errs, recs = [], [r for r in stdout.split(RS) if r]
    for r in recs:
        body = r.split("\n", 1)[1] if r.startswith("$ ") and "\n" in r else ("" if r.startswith("$ ") else r)
        errs += [ln for ln in clean(body).split("\n") if ln.strip()]
    if len(recs) != n_cmds:
        errs.append(f"mount batch: {len(recs)} records for {n_cmds} commands")
    return errs
