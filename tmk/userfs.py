"""Milestone 2 (Issue #7): Base ROM + user state dir + sparse user-fs.tmk overlay + user-code.tmk.

Base ROM  = the repo-owned build (build-out/microkernel.{txt,bin,ksyms.json}): immutable kernel + core builtins,
            updated by 'git pull' + ./build.sh. Never written by a user session in state-dir mode.
State dir = $TMK_STATE_DIR, else $XDG_DATA_HOME/tmk-os/default (XDG default ~/.local/share), or --state-dir PATH;
            outside the repo:
  user-fs.tmk    TMK2 USER_FS layer: the ramfs (dirs, files incl. /src/*.c, /src/builtins/*.c, /etc/memory) + cwd, and
                 host documents (K_DOC: the cockpit's /ui and /memory) that are never mounted
  user-code.tmk  TMK2 USER_CODE layer: user tools compiled in-weights from /src (tc -> tas -> live splice), stamped
                 with the base_abi_hash of the ROM they were built against; its manifest lists every grown tool of the
                 journal with its usage (commit_usercode is the one writer)
  code/          working kernel = Base ROM + spliced user tools (evolve mode; ext_tools.json journal)
  kernel/        kernel sources for clang grows in evolve mode (copied from the repo once)
  blobs/         chunks of the files over INLINE_MAX bytes (tmk/blobs.py)
  slots/         rollback slots: the previous user-fs.tmk / user-code.tmk generations (newest SLOTS kept)
  cache/         post-boot engine checkpoints of the base kernel (--boot-checkpoint)
  pending.json   write-ahead of the cockpit runtime (Pending); splicing: marker while the files of code/ are replaced

user-fs.tmk payload is sparse and address-keyed: one entry per live path (the ramfs address), sorted. Overwriting a
file replaces its entry, deleting removes it; each sync rewrites the layer atomically from the live table, so the
file is always exactly the live state (no append log, tombstones). A file over INLINE_MAX bytes is not in the index: the index
names its 64 KiB chunks (K_BLOB) and the bytes sit in the chunk store (tmk/blobs.py, <state>/blobs), written before the index;
gc_blobs removes the chunks no layer names. Load = mount: the entries are written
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

from .blobs import CHUNK, BlobError, BlobStore, chunk_sizes, digest, split
from .hostos import try_lock
from .layers import PRIVATE_TYPES, LayerError, LayerType, atomic_write, decode_layer, fsync_dir, read_layer, unique_suffix
from .manifest import CAPABILITIES_MAX, TEXT_MAX, Capability, Change, Entry, Manifest, ManifestError, commit, describe

FS_NAME, CODE_NAME = "user-fs.tmk", "user-code.tmk"
SLOTS = 3
K_DIR, K_FILE, K_DOC, K_BLOB = 0, 1, 2, 3   # K_DOC: a host document (cockpit /ui, /memory) that lives in the layer and is never mounted
                                           # K_BLOB: a file whose bytes are chunks in the blob store (the index holds size and hashes)
INLINE_MAX = 4096         # a file up to this size is in the index, a bigger one is K_BLOB
LAZY_MIN = 128 * 1024     # decode reads a K_BLOB file up to this size into memory (the ramfs holds no more); a bigger one stays a BigFile
MAX_FILE = (1 << 31) - 1  # 32-bit offsets
LINE_MAX = 440   # bytes per injected command line (kernel line buffer is 511)
BASE_DIRS = ("/tmp", "/home")
UFS1, UFS2 = b"UFS1", b"UFS2"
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
        self.blobs = BlobStore(os.path.join(self.path, "blobs"))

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
class BigFile:
    """A saved file whose bytes are in the chunk store: size and chunk hashes, nothing read until asked. Stands where bytes do in
    UserFS.entries (len, ==, bytes()); read() and bytes() raise BlobError when a chunk is missing or damaged."""

    def __init__(self, size, chunks, store=None):
        self.size, self.chunks, self.store = size, list(chunks), store

    def __len__(self):
        return self.size

    def read(self, off, n):
        if self.store is None:
            raise BlobError("no chunk store")
        off, end = max(0, off), min(self.size, off + n)
        out = []
        for i in range(off // CHUNK, (end - 1) // CHUNK + 1 if end > off else 0):
            base = i * CHUNK
            out.append(self.store.get(self.chunks[i])[max(0, off - base):end - base])
        return b"".join(out)

    def bytes(self) -> bytes:
        return self.read(0, self.size)

    def __eq__(self, other):
        if isinstance(other, BigFile):
            return self.size == other.size and self.chunks == other.chunks
        if isinstance(other, (bytes, bytearray)):
            try:
                return len(other) == self.size and self.bytes() == other
            except BlobError:
                return False
        return NotImplemented

    __hash__ = None


def _chunks_of(content) -> list[bytes]:
    return list(content.chunks) if isinstance(content, BigFile) else [digest(c) for c in split(content)]


class Tag(str):
    """The tag of a state. `older` holds the tag the same state had in UFS1 (when it differs): Pending.lines accepts either, so lines an
    older build wrote still match after the upgrade."""

    def __new__(cls, value, state):
        tag = super().__new__(cls, value)
        tag._state = state
        return tag

    @property
    def older(self) -> tuple[str, ...]:
        legacy = self._state.legacy_tag()
        return () if legacy in (None, str(self)) else (legacy,)


class UserFS:
    """Sparse address-keyed ramfs table: path -> (kind, bytes or BigFile), plus the host documents of the layer (never mounted).
    docs None = unknown: save_userfs keeps the documents the file already holds."""

    def __init__(self, entries=None, cwd="/", docs=None):
        self.entries: dict[str, tuple[int, bytes | BigFile]] = dict(entries or {})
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

    def tag(self) -> Tag:
        """Identity of the mountable state (files, dirs, cwd): what a write-ahead line was run on. Documents are not in it. Needs no
        store: a file's chunk hashes are in the index, or computed from its bytes."""
        state = UserFS(dict(self.entries), self.cwd)
        return Tag(hashlib.sha256(state.encode()).hexdigest(), state)

    def legacy_tag(self) -> str | None:
        """The tag a UFS1 file had (every file whole in the index), for pending lines an older build wrote. None when a file is a
        BigFile: such a file was never in a UFS1 one."""
        if any(isinstance(d, BigFile) for _, d in self.entries.values()):
            return None
        return hashlib.sha256(UserFS(self.entries, self.cwd).encode(legacy=True)).hexdigest()

    def encode(self, legacy=False) -> bytes:
        """The payload: UFS1 when every file is whole in it (so a state of small files is the same bytes as before UFS2, and has the
        same tag), UFS2 when a file is K_BLOB. legacy: every file whole, for legacy_tag only."""
        cw = self.cwd.encode()
        items = []
        for p, (k, d) in self.entries.items():
            if k == K_FILE and not legacy and len(d) > INLINE_MAX:
                k, d = K_BLOB, struct.pack("<Q", len(d)) + b"".join(_chunks_of(d))
            items.append((p, k, d))
        items += [(p, K_DOC, d) for p, d in (self.docs or {}).items()]
        out = [UFS2 if any(k == K_BLOB for _, k, _ in items) else UFS1, struct.pack("<IH", len(items), len(cw)), cw]
        for p, k, d in sorted(items, key=lambda i: i[:2]):
            pb = p.encode()
            out += [struct.pack("<BHI", k, len(pb), len(d)), pb, d]
        return b"".join(out)

    def put_chunks(self, store: BlobStore):
        """Write the chunks of the files that are bytes and big, as put(sync=False): the caller syncs the store before the index."""
        for k, d in self.entries.values():
            if k == K_FILE and not isinstance(d, BigFile) and len(d) > INLINE_MAX:
                for c in split(d):
                    store.put(c, sync=False)

    @classmethod
    def decode(cls, b: bytes, blobs: BlobStore | None = None, lazy_min=LAZY_MIN):
        """The state a payload holds (UFS1 or UFS2). A big file is read into bytes when it is at most lazy_min and the store has it, and
        stays a BigFile else (a chunk that is missing is told when the file is read, not here). LayerError on anything odd."""
        if b[:4] not in (UFS1, UFS2):
            raise LayerError("USER_FS payload: bad magic")
        try:
            n, cl = struct.unpack_from("<IH", b, 4)
            o = 10
            cwd = b[o:o + cl].decode()
            o += cl
            fs = cls(cwd=cwd or "/", docs={})
            kinds = (K_DIR, K_FILE, K_DOC) + ((K_BLOB,) if b[:4] == UFS2 else ())
            for _ in range(n):
                k, pl, dl = struct.unpack_from("<BHI", b, o)
                o += 7
                if k not in kinds or o + pl + dl > len(b):
                    raise LayerError("USER_FS payload: entry out of bounds")
                p = b[o:o + pl].decode()
                o += pl
                d = b[o:o + dl]
                if k == K_BLOB:
                    size = struct.unpack_from("<Q", d)[0] if dl >= 8 else -1
                    count = len(chunk_sizes(size)) if INLINE_MAX < size <= MAX_FILE else -1
                    if count < 0 or dl != 8 + 32 * count:
                        raise LayerError("USER_FS payload: bad file record")
                    big = BigFile(size, [d[8 + 32 * i:40 + 32 * i] for i in range(count)], blobs)
                    try:
                        d = big.bytes() if blobs is not None and size <= lazy_min else big
                    except BlobError:
                        d = big
                    k = K_FILE
                if k == K_DOC:
                    fs.docs[p] = d
                else:
                    fs.entries[p] = (k, d)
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
            return UserFS.decode(read_layer(s, LayerType.USER_FS).payload, state.blobs), s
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
        return UserFS.decode(read_layer(state.fs_path, LayerType.USER_FS).payload, state.blobs)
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
    return load_or_recover(state, state.fs_path, LayerType.USER_FS, lambda layer: UserFS.decode(layer.payload, state.blobs), UserFS,
                           aside=lambda: quarantine(state)[1], mode=0o600)


def _read(path, layer_type):
    """The layer at `path`, or None when it is missing or damaged (the owner of the layer reports that and sets it aside)."""
    try:
        return read_layer(path, layer_type)
    except (LayerError, OSError):
        return None


def _stored_abi(old):
    """The base_abi_hash the file was stamped with (a document write keeps it), else the repo ROM's."""
    if old is not None:
        return old.base_abi_hash
    from .kernel import KERNEL_TXT
    from .layers import compute_base_abi_hash

    return compute_base_abi_hash(KERNEL_TXT)


def _commit(state: StateDir, path, layer_type, body, base_abi_hash, change, old, names=None, rotate=True):
    """manifest.commit() for a layer of this state dir, and its rollback slot. `old` is the layer as it is now (read by the caller).
    The slot is made for a real change only: another body, another ROM stamp, or the first manifest of a layer without one. A refresh
    of the description alone (a tool added to the list) must not push the earlier generations out of the slots."""
    real = old is None or old.payload != body or old.base_abi_hash != bytes(base_abi_hash) or not old.manifest
    return commit(path, layer_type, body, base_abi_hash, change, names=names, mode=0o600 if layer_type in PRIVATE_TYPES else None,
                  before_write=(lambda: state.rotate(path)) if rotate and real else None)


FS_SUMMARY = "Your files and folders, kept between sessions, and the notes the cockpit stores. Private: it is never exported."
FS_CAPABILITIES = (Capability("store", "files", "echo hello > /home/note.txt",
                              "the folders and files of the in-weights file system; they are mounted again at every start"),)


def save_userfs(state: StateDir, fs: UserFS, base_abi_hash=None, rotate=True, by="host", reason="saved the files") -> bool:
    """Atomic write-back (temp + fsync + rename) when the content changed; the previous generation becomes slot 1 (not with
    rotate=False: a save after every line would fill the slots with the last few lines). The manifest (tmk/manifest.py) is
    renewed with the write; `by` and `reason` go into its changelog (the same pair twice in a row takes one entry).
    fs.docs None keeps the documents the file holds; base_abi_hash None keeps its stamp. The chunks of the big files are written
    and flushed before the index that names them, so a crash in between leaves the old index whole (the chunks are garbage for gc_blobs)."""
    with state.lock:
        old = _read(state.fs_path, LayerType.USER_FS)
        if fs.docs is None:
            try:
                docs = UserFS.decode(old.payload, None, 0).docs if old else {}
            except LayerError:
                docs = {}
            fs = UserFS(fs.entries, fs.cwd, docs)
        abi = base_abi_hash if base_abi_hash is not None else _stored_abi(old)
        change = Change(by, reason, FS_SUMMARY, FS_CAPABILITIES)
        body = fs.encode()
        if old is None or old.payload != body:
            fs.put_chunks(state.blobs)
            state.blobs.sync()
        return _commit(state, state.fs_path, LayerType.USER_FS, body, abi, change, old, ["files"], rotate) is not None


def _fs_layers(state: StateDir):
    """The saved states that name chunks: user-fs.tmk, its rollback slots and the copies set aside, as (path, must_read): a file that
    is the live one or a slot must be read, a set-aside copy only counts when it can be (it is kept for the owner to look at)."""
    out = [(state.fs_path, True)] if os.path.exists(state.fs_path) else []
    out += [(s, True) for s in state.slot_files(FS_NAME)]
    out += [(os.path.join(state.path, n), False) for n in sorted(os.listdir(state.path)) if n.startswith(FS_NAME + ".") and ".tmp." not in n]
    return out


def gc_blobs(state: StateDir, keep=()) -> int | None:
    """Remove the chunks that no saved state names. Kept: what user-fs.tmk, its slots and the quarantined copies name, and `keep` (the
    chunks a running session holds that no index names yet). Nothing is removed, and None is returned, when user-fs.tmk or a slot
    cannot be read or decoded, or when a quarantined copy cannot be read (OSError): a chunk may be named by what is not understood.
    A quarantined copy that is read but does not decode is ignored. Returns the number of chunks removed."""
    with state.lock:
        live = {bytes(h) for h in keep}
        for path, must in _fs_layers(state):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                log(f"blob gc skipped: {path} cannot be read ({e.strerror or e})")
                return None
            try:
                fs = UserFS.decode(decode_layer(data, LayerType.USER_FS).payload, None, 0)
            except LayerError as e:
                if must:
                    log(f"blob gc skipped: {path} is not understood ({e})")
                    return None
                continue
            live.update(h for _, d in fs.files().items() if isinstance(d, BigFile) for h in d.chunks)
        return state.blobs.gc(live)


def missing_files(state: StateDir) -> list[str]:
    """The files of user-fs.tmk that have a chunk missing from the store, or of another size than the index says (existence and size
    only: no content is read, so this is cheap enough for every start). A file whose chunk is damaged but there shows at its first read."""
    try:
        fs = UserFS.decode(read_layer(state.fs_path, LayerType.USER_FS).payload, state.blobs, 0)
    except (LayerError, OSError):
        return []
    return sorted(p for p, (k, d) in fs.entries.items()
                  if k == K_FILE and isinstance(d, BigFile)
                  and not all(state.blobs.has(h, n) for h, n in zip(d.chunks, chunk_sizes(d.size))))


class PendingLines(RuntimeError):
    """The cockpit left commands in pending.json that still match the saved files: only the cockpit may run them again."""


class Pending:
    """The write-ahead file: one JSON header with the tag of the state the lines ran on (UserFS.tag), then one JSON string per
    line, each after a newline and fsynced (a torn last line is skipped). A tag that does not match the saved state means a sync
    wrote user-fs.tmk and died before clearing this file: the lines are in it already, so they are dropped, never run twice."""

    def __init__(self, path):
        self.path = path

    def lines(self, tag):
        """(lines to re-run, lines dropped). The header's tag may be the one of UserFS.tag() or one of its `older` (a file written before UFS2)."""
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
            same = json.loads(rows[0]).get("tag") in (tag, *getattr(tag, "older", ()))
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


USERCODE_SUMMARY = "The tools you or a brain built into the weights on top of the base kernel, and the kernel build they were made for."
TOOL_KINDS = ("text", "tas")   # the entries of ext_tools.json that are commands; a "wfs" entry is a file
TOOL_ABOUT = {"tas": "a tool built into the weights", "text": "a kernel builtin grown with the compiler"}


def journal_tools(journal) -> list[dict]:
    """The commands of the journal (code/ext_tools.json), oldest first. ValueError/OSError when it cannot be read."""
    if not os.path.exists(journal):
        return []
    with open(journal) as f:
        return [t for t in json.load(f) if isinstance(t, dict) and t.get("kind", "text") in TOOL_KINDS and isinstance(t.get("name"), str)]


def usage_ok(name, usage) -> bool:
    """A usage example: one printable line of at most TEXT_MAX characters that starts with the tool's name, as the user would type it."""
    return isinstance(usage, str) and usage == usage.strip() and 0 < len(usage) <= TEXT_MAX and usage.isprintable() and usage.split()[0] == name


def tool_capabilities(tools, prev: Manifest | None) -> tuple[Capability, ...]:
    """One `command` capability per tool of the journal, in order. The usage is the journal's, else the one the layer told before
    (a tool rebuilt from its source after a new base kernel has none in the journal), else the name alone."""
    told = {c.name: c.example for c in prev.capabilities} if prev else {}
    caps: dict[str, Capability] = {}
    for t in tools:
        n = t["name"]
        if n not in caps:
            usage = next((u for u in (t.get("usage"), told.get(n)) if usage_ok(n, u)), n)
            caps[n] = Capability("command", n, usage, TOOL_ABOUT[t.get("kind", "text")])
    return tuple(caps.values())


def check_tool(journal, name, usage, by) -> str:
    """The usage text to record for a tool about to be built, or ValueError saying what to fix. Runs BEFORE anything is spliced, so a
    tool never goes live without a description. A brain must give a usage; the user may leave it out (the name alone is recorded)."""
    if not (isinstance(by, str) and by.isprintable() and 0 < len(by) <= 64):
        raise ValueError(f"the author {by!r} must be one printable line of 1 to 64 characters")
    if usage is None or (isinstance(usage, str) and not usage.strip()):
        if by.startswith("brain"):
            raise ValueError(f"a tool built by a brain needs a usage example: one line that starts with the tool's name, such as '{name} FILE'")
        usage = name
    elif not usage_ok(name, usage):
        raise ValueError(f"the usage must be one printable line of at most {TEXT_MAX} characters that starts with the tool's name '{name}' "
                         f"(for example '{name} FILE'), without spaces around it")
    try:
        caps = tool_capabilities([*journal_tools(journal), {"kind": "tas", "name": name, "usage": usage}], None)
        if len(caps) > CAPABILITIES_MAX:
            raise ManifestError("too many tools")
        Manifest(USERCODE_SUMMARY, caps, 1, (Entry(1, "now", by, "built a tool"),), "x").encode()
    except ManifestError:
        raise ValueError("the list of tools would be too big to describe: remove a tool first") from None
    except (OSError, ValueError):
        pass   # an unreadable journal is reported when the tool is spliced
    return usage


def commit_usercode(state: StateDir, journal, by, reason=None, base_abi_hash=None, meta=None):
    """The one writer of user-code.tmk: its manifest is the journal. Every command of `journal` is a capability, with its usage, so a
    tool that is live is described and a tool that was removed is not. Called after every splice, after a rebuild on a new base kernel
    (base_abi_hash and meta given: the layer is stamped and its body replaced) and at open (repairs a kill between a splice and its
    commit, and gives an older layer its first manifest). base_abi_hash None keeps the stamp; a layer that does not exist or is
    damaged and no stamp given: nothing is written. Returns the new Manifest, None when nothing changed. LayerError: refused, as it was.
    The rollback slot is made for a new body or stamp only (see _commit)."""
    with state.lock:
        old = _read(state.code_path, LayerType.USER_CODE)
        abi = base_abi_hash if base_abi_hash is not None else old.base_abi_hash if old else None
        if abi is None:
            return None
        try:
            tools = journal_tools(journal)
        except (OSError, ValueError):
            return None   # an unreadable journal says nothing: the layer stays as it is
        prev = describe(old) if old else None
        doc = meta if meta is not None else _object(old.payload) if old else {}
        body = json.dumps({**doc, "frames": _frames_digest(tools)}, sort_keys=True).encode() if doc is not None else old.payload
        caps = tool_capabilities(tools, prev)
        if reason is None:
            older = doc is not None and "frames" not in doc      # a layer made before the digest
            reason = "described the layer, made by an older build" if not prev else "recorded the digest of the tools" if older else "repaired the list of tools"
        change = Change(by, reason, USERCODE_SUMMARY, caps)
        # The slot is for a change of the layer (a rebuild on a new ROM, a first manifest); a tool that is added or replaced moves the digest only
        rotate = meta is not None or old is None or not old.manifest or old.base_abi_hash != bytes(abi)
        return _commit(state, state.code_path, LayerType.USER_CODE, body, abi, change, old, list(dict.fromkeys(t["name"] for t in tools)), rotate)


def _object(payload):
    """The JSON object a payload holds, None when it holds anything else."""
    try:
        doc = json.loads(payload.decode())
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def _frames_digest(tools) -> str:
    """What the tools are, apart from how they are described: the body of user-code.tmk holds it, so a tool that is replaced by another with
    the same usage still changes the layer and leaves a line in its changelog. A file made before the digest has none and loads as before."""
    return hashlib.sha256(json.dumps([[t["name"], t.get("frame", t.get("text", ""))] for t in tools]).encode()).hexdigest()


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
    from .splice import parse_wfs_frames  # numpy: only the typed fallback needs it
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
