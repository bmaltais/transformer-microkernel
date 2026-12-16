"""The host side of a file system whose files are not in the kernel's RAM: count, size and names are not limited by the ramfs tables.

The kernel stores a request (op, a, b, c, d) and the host answers it with `VFS.call` (see the table in the design: OPEN READ WRITE
MKDIR UNLINK STAT READDIR PATH RENAME PIPE). `call` never raises: a bad request, a disk error or a damaged chunk gives an error code.

  -1 missing or not possible    -2 folder not empty    -3 the policy forbids it    -4 no space (quota, disk)    -5 the stored data is damaged

A path is read as the kernel's namei() does: '/' and the cwd start it, '' and '.' parts vanish, '..' of the root is the root, every part but
the last is a folder. Node ids grow and are not reused (but by a rollback), so a readdir cookie (the last id given) survives deletes. A node that was removed
stays readable by id until the next begin(). Nodes are objects with the small interface of `Node`: a mount (`VFS.mount`) grafts any other
kind of node at a path. Nothing here is thread safe: one thread (the engine's) calls it.

A file is a list of 64 KiB chunks, each held in memory (dirty) or named by its hash in the blob store. Past SPILL_AT bytes of dirty chunks
the files spill to the store, so a file of any size is streamed through. `begin()` opens a turn, `rollback()` puts everything back as it
was at the begin: the undo log holds chunk lists, never content, so a turn that wrote a 1 GB file copies nothing. Scopes (`read`, `write`:
tuples of folders, as policy.in_scope) bind every op by the real path of the node it reaches; a nameless node (a pipe) has none.
`unscoped()` is for host work. The host helpers (read_file, write_file, ...) bind to the same scopes and raise VFSError."""

from __future__ import annotations

import bisect
import contextlib
import itertools
from typing import ClassVar

from .blobs import CHUNK, BlobDamaged, BlobError, BlobStore, chunk_sizes
from .dma import FILE_BYTES
from .policy import in_scope
from .userfs import BASE_DIRS, INLINE_MAX, K_DIR, K_FILE, MAX_FILE, BigFile, UserFS

FILE, DIR = 1, 2          # the type byte of a readdir record (dma.T_FILE, dma.T_DIR)
OPEN, READ, WRITE, MKDIR, UNLINK, STAT, READDIR, PATH, RENAME, PIPE = range(1, 11)
E_NO, E_NOTEMPTY, E_POLICY, E_FULL, E_DAMAGED = -1, -2, -3, -4, -5
NAME_MAX = 255
PATH_MAX = 4096           # bytes of a path the host reads from the kernel
PAGE = 16384              # bytes of a READDIR answer at most: the kernel's buffer of a descriptor (HBUF)
PATH_SAVED = 65535        # bytes of a path the index of user-fs.tmk can hold (a 16-bit length): a deeper one could never be saved
XFER_MAX = 8 << 20        # the kernel's memory is 8 MiB: nothing it asks to move is more
SPILL_AT = 8 << 20        # bytes of dirty chunks of big files kept in memory
SLICE = 1 << 20           # a host write goes in pieces of this size, so memory stays near SPILL_AT
_CONTROL = bytes([*range(32), 127])


class VFSError(Exception):
    """A host helper failed: `code` is the error code of `call`."""

    def __init__(self, code, what=""):
        super().__init__(what or f"error {code}")
        self.code = code


class _Err(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------ nodes
class Node:
    """What the VFS needs of a node. A node takes its id from the VFS at construction (`Node.__init__`), and a node that makes children
    gives each its `parent` and `name`. Folders: lookup, names, create, remove. Files: size, read, write, truncate.
      size       bytes of a file, -1 for a folder
      lookup(name) -> child or None
      names(after=0) -> (name, child) pairs of the children whose id is above `after`, in id order
      create(name, kind, node=None) -> a new FILE or DIR child; with `node`, that node put back under `name` (an undo, a rename)
      remove(name) -> the child, taken out of the folder
      read(off, n) -> bytes     write(off, data)     truncate(n): to n bytes, never longer
    Anything that cannot be done raises OSError or BlobError (the VFS gives -1 or -5)."""

    kind = FILE
    size = 0
    nameless = False      # a pipe: no path, so no scope applies
    counted = False       # its bytes and its name count against max_bytes and max_files
    mount = False         # a mount point or the root: cannot be removed or renamed

    def __init__(self, vfs):
        self.vfs, self.parent, self.name, self.gone = vfs, None, "", False
        self.id = vfs._alloc(self)

    def lookup(self, name):
        return None

    def names(self, after=0):
        return ()

    def create(self, name, kind, node=None):
        raise OSError("not a folder")

    def remove(self, name):
        raise OSError("not a folder")

    def read(self, off, n):
        raise OSError("not a file")

    def write(self, off, data):
        raise OSError("not a file")

    def truncate(self, n):
        raise OSError("not a file")


class Chunk:
    """Up to CHUNK bytes of a file: `data` while it is in memory, else the `hash` it has in the store. Never changes content."""

    __slots__ = ("data", "hash", "n")

    def __init__(self, n, data=None, hash=None):
        self.n, self.data, self.hash = n, data, hash


class MemDir(Node):
    kind = DIR
    size = -1
    counted = True

    def __init__(self, vfs):
        super().__init__(vfs)
        self.kids: dict[str, Node] = {}
        self.order: list[Node] = []        # the children by id

    def lookup(self, name):
        return self.kids.get(name)

    def names(self, after=0):
        i = bisect.bisect_right(self.order, after, key=lambda n: n.id)
        return ((n.name, n) for n in itertools.islice(self.order, i, None))

    def create(self, name, kind, node=None):
        node = (MemDir if kind == DIR else MemFile)(self.vfs) if node is None else node
        node.parent, node.name = self, name
        self.kids[name] = node
        bisect.insort(self.order, node, key=lambda n: n.id)
        return node

    def remove(self, name):
        node = self.kids.pop(name)
        del self.order[bisect.bisect_left(self.order, node.id, key=lambda n: n.id)]
        return node


class MemFile(Node):
    counted = True

    def __init__(self, vfs):
        super().__init__(vfs)
        self.chunks: list[Chunk] = []
        self.size = 0
        self.res = 0       # bytes of the chunks that are in memory

    def _changed(self, old_size, old_res):
        """Keep the VFS's count of dirty bytes of big files right after this file changed from (old_size, old_res)."""
        v = self.vfs
        if old_size > INLINE_MAX:
            v.hot -= old_res
        if self.size > INLINE_MAX:
            v.hot += self.res
        if self.size > INLINE_MAX and self.res:
            v.hotset.add(self)
        else:
            v.hotset.discard(self)

    def read(self, off, n):
        end = min(self.size, off + n)
        if off >= end:
            return b""
        out = []
        for i in range(off // CHUNK, (end - 1) // CHUNK + 1):
            base = i * CHUNK
            out.append(self.vfs._load(self.chunks[i])[max(off - base, 0):end - base])
        return b"".join(out)

    def write(self, off, data):
        """Write at `off` (at most the size: a file has no holes). Every chunk it changes is built first, so a chunk that cannot be read
        (BlobError) leaves the file as it was."""
        if not data:
            return
        end, was = off + len(data), (self.size, self.res)
        top = max(end, self.size)
        new = []
        for i in range(off // CHUNK, (end - 1) // CHUNK + 1):
            lo = i * CHUNK
            a, b = max(off, lo) - lo, min(end, lo + CHUNK) - lo
            piece = data[lo + a - off:lo + b - off]
            old = self.chunks[i] if i < len(self.chunks) else None
            if old is not None and not (a == 0 and b >= old.n):
                kept = self.vfs._load(old)
                piece = kept[:a] + piece + kept[b:]
            new.append((i, Chunk(len(piece), piece)))
        for i, ch in new:
            if i < len(self.chunks):
                self.res -= self.chunks[i].n if self.chunks[i].data is not None else 0
                self.chunks[i] = ch
            else:
                self.chunks.append(ch)
            self.res += ch.n
        self.size = top
        self._changed(*was)

    def truncate(self, n):
        if n >= self.size:
            return
        was = (self.size, self.res)
        full, rem = divmod(n, CHUNK)
        kept = self.chunks[:full]
        if rem:
            kept.append(Chunk(rem, self.vfs._load(self.chunks[full])[:rem]))
        self.chunks, self.size = kept, n
        self.res = sum(c.n for c in self.chunks if c.data is not None)
        self._changed(*was)

    def spill(self):
        """Move the dirty chunks to the store (not flushed: the save does that before it writes the index that names them)."""
        was = (self.size, self.res)
        try:
            for ch in self.chunks:
                if ch.data is not None:
                    ch.hash = self.vfs.blobs.put(ch.data, sync=False)
                    self.vfs.spilled = True
                    ch.data = None
                    self.res -= ch.n
        finally:
            self._changed(*was)

    def snap(self):
        return list(self.chunks), self.size

    def restore(self, snap):
        was = (self.size, self.res)
        self.chunks, self.size = list(snap[0]), snap[1]
        self.res = sum(c.n for c in self.chunks if c.data is not None)
        self._changed(*was)


class Pipe(MemFile):
    """A nameless file: a stream that is not cut at 128 KiB. It is dropped at the next begin()."""

    nameless = True


class _Res:
    """What a path leads to: `node` when it is there; else `parent` (a folder) and `leaf` when the last part is the one that is missing.
    `path` is the real path: the walk done lexically to the end, as policy.norm does."""

    __slots__ = ("leaf", "node", "parent", "path")

    def __init__(self, node, parent, leaf, path):
        self.node, self.parent, self.leaf, self.path = node, parent, leaf, path


def _valid_name(name):
    try:
        raw = name.encode("utf-8")
    except UnicodeError:
        return False
    return 0 < len(raw) <= NAME_MAX and name not in (".", "..") and "/" not in name and len(raw.translate(None, _CONTROL)) == len(raw)


def _int(x):
    if not isinstance(x, int):
        raise _Err(E_NO)
    return x


def _addr(x):
    if not (isinstance(x, int) and 0 <= x < 1 << 32):
        raise _Err(E_NO)
    return x


class VFS:
    def __init__(self, root_fs: UserFS | None, blobs: BlobStore, max_bytes=None, max_files=None, on_write=None, on_move=None, read=("/",), write=("/",), on_remove=None):
        """`root_fs` is the state to mount, in the order of its entries (a folder lists what it holds in that order: `snapshot` writes the
        creation order), then the folders the ramfs has at boot that it lacks; its cwd is `self.cwd` (a node id). max_bytes / max_files:
        None = no limit (a quota refuses growth only, never the host's own work inside `unscoped()`, and a state that is over it when
        opened loads whole). on_write(path) is called
        before the first change of a path in a turn, on_move(old, new) before a rename changes anything, on_remove(path) before a path is
        taken away (a removal, and the old name of a rename: no content is written there); an exception in any of them denies the op."""
        self.blobs, self.max_bytes, self.max_files, self.on_write, self.on_move, self.on_remove = blobs, max_bytes, max_files, on_write, on_move, on_remove
        self.read, self.write = read, write
        self.on_read = None               # on_read(path, listing) is called before a file is opened for reading and a folder's names are read: what a line really opens (`gate.Watch.read`)
        self.nodes: dict[int, Node] = {}
        self.total = self.count = 0       # bytes of the files (pipes too), and named files and folders, in memory nodes
        self.hot, self.hotset = 0, set()  # dirty bytes of big files, and the files that hold them
        self.changed = False              # the files differ from what begin() found
        self.rev = 0                      # counts every change and every rollback: a saved state is current while it has not moved
        self.spilled = False              # a spill wrote chunks since the owner last looked: nothing names them until a save does, so they may be garbage
        self.fault = None                 # the last exception `call` did not expect (a bug, never a bad request)
        self.rejected: list[str] = []     # entries of root_fs that could not be mounted
        self._mounts = []                 # the paths grafted by `mount`
        self._next, self._next_at, self._unscoped, self.removing = 0, 0, 0, False
        self._undo, self._logged, self._held, self._noted, self._gone, self._pipes = [], set(), [], set(), [], []
        self._cache = (None, b"")
        self.root = MemDir(self)
        self.root.mount = True
        self.cwd = 0
        if root_fs is not None:
            self._mount_fs(root_fs)
        for d in BASE_DIRS:     # one the state lacks; `rm /tmp; echo x > /tmp`: the user's file is there, and this leaves it
            self._mkdirs(d)
        if root_fs is not None:
            self._set_cwd(root_fs.cwd)
        self.begin()

    # -------------------------------------------------------------- ids, chunks, the turn
    def _alloc(self, node):
        nid, self._next = self._next, self._next + 1
        self.nodes[nid] = node
        return nid

    def _load(self, ch):
        """The bytes of a chunk, from memory or the store (hash checked, and its length must be what the file says)."""
        if ch.data is not None:
            return ch.data
        if self._cache[0] != ch.hash:
            data = self.blobs.get(ch.hash)
            if len(data) != ch.n:
                raise BlobDamaged("chunk has another length than the file says")
            self._cache = (ch.hash, data)
        return self._cache[1]

    def _forget(self, node):
        del self.nodes[node.id]
        if node in self.hotset:
            self.hotset.discard(node)
        if isinstance(node, MemFile) and node.size > INLINE_MAX:
            self.hot -= node.res

    def begin(self):
        """Start a turn: what the last one did can no longer be rolled back, removed nodes and pipes are gone."""
        for n in self._gone + self._pipes:
            if self.nodes.get(n.id) is n and (n.gone or n.nameless):
                if n.nameless:
                    self.total -= n.size
                self._forget(n)
        self._undo, self._logged, self._held, self._noted, self._gone, self._pipes = [], set(), [], set(), [], []
        self.changed = False
        self._next_at = self._next

    def rollback(self):
        """Put everything the turn did back (files, folders, names), by the undo log. The ids it gave are free again: the kernel went
        back to before the turn too, so nothing holds them, and a cancelled turn leaves no trace in the ids the next one gets."""
        self.rev += bool(self._undo)
        while self._undo:
            self._undo.pop()()
        self._logged, self._held = set(), []
        self.changed = False
        self._next = self._next_at

    def _touch(self):
        """The files changed (a pipe is no file)."""
        self.changed = True
        self.rev += 1

    def _log(self, undo, persists=True):
        self._undo.append(undo)
        if persists:
            self._touch()

    def chunk_hashes(self):
        """The hashes of every chunk a node holds in the store, and the turn's undo log holds: what gc_blobs must keep for a running session."""
        out = set()
        for n in self.nodes.values():
            if isinstance(n, MemFile):
                out.update(c.hash for c in n.chunks if c.hash is not None)
        for chunks in self._held:
            out.update(c.hash for c in chunks if c.hash is not None)
        return out

    def _make_room(self, extra):
        if self.hot + extra > SPILL_AT:
            try:
                for f in list(self.hotset):
                    f.spill()
            except OSError:
                raise _Err(E_FULL) from None

    # -------------------------------------------------------------- scopes and hooks
    @contextlib.contextmanager
    def unscoped(self):
        """For host work (build scratch, scans): no scope applies inside."""
        self._unscoped += 1
        try:
            yield self
        finally:
            self._unscoped -= 1

    @contextlib.contextmanager
    def scoped(self, read, write):
        """The scopes of one turn; nothing is unscoped inside."""
        old = self.read, self.write, self._unscoped
        self.read, self.write, self._unscoped = read, write, 0
        try:
            yield self
        finally:
            self.read, self.write, self._unscoped = old

    def _guard(self, path, write):
        scope = self.write if write else self.read
        if path is not None and not self._unscoped and scope is not None and not in_scope(path, scope):
            raise _Err(E_POLICY)

    def _reads(self, path, listing=False):
        """Tell on_read what is about to be read (not the host's own work, `unscoped`); an exception in it denies the read."""
        if self.on_read is None or path is None or self._unscoped:
            return
        try:
            self.on_read(path, listing)
        except Exception:  # noqa: BLE001 - whatever a host callback raises is a refusal, never a crash
            raise _Err(E_POLICY) from None

    def _note(self, path, removal=False):
        """Tell on_write about a path before its first change of the turn (a removal goes to on_remove instead, every time: it writes no content, so
        the watch labels nothing); an exception in it denies the change."""
        hook = self.on_remove if removal else self.on_write
        if path is None or hook is None or (path in self._noted and not removal):
            return
        try:
            hook(path)
        except Exception:  # noqa: BLE001 - whatever a host callback raises is a refusal, never a crash
            raise _Err(E_POLICY) from None
        if not removal:
            self._noted.add(path)

    def _moved(self, old, new):
        if self.on_move is None:
            return
        try:
            self.on_move(old, new)
        except Exception:  # noqa: BLE001 - whatever a host callback raises is a refusal, never a crash
            raise _Err(E_POLICY) from None

    def _over(self, room):
        """A change that makes the files `room` bytes bigger (a new file: a name) does not fit the quota. Not for the host's own work."""
        return not self._unscoped and room > 0 and self.max_bytes is not None and self.total + room > self.max_bytes

    # -------------------------------------------------------------- paths
    def _names(self, node):
        """The names from the root to `node`, also for a removed one (its last place); None for a nameless node."""
        out = []
        while node is not self.root:
            if node.parent is None:
                return None
            out.append(node.name)
            node = node.parent
        return out[::-1]

    def path_of(self, node):
        """The absolute path of a node (a node id is accepted), None for a nameless or a removed one or an unknown id."""
        node = self.nodes.get(node) if isinstance(node, int) else node
        if node is None or node.gone:
            return None
        return self._real(node)

    def _real(self, node):
        """The path of a node as it was last (also of a removed one), None for a nameless one."""
        names = self._names(node)
        return None if names is None else "/" + "/".join(names)

    def _resolve(self, raw: bytes, cwd: Node) -> _Res:
        """namei(): the node `raw` leads to from `cwd`, or the folder and name where it would be made."""
        text = raw.decode("utf-8", "surrogateescape")
        node = self.root if text.startswith("/") else cwd
        names = [] if node is self.root else (self._names(node) or [])
        parts = [p for p in text.split("/") if p]
        miss = None
        for i, p in enumerate(parts):
            if p == ".":
                continue
            if p == "..":
                if names:
                    self._guard("/" + "/".join(names), False)    # what is left must be readable, or `a/b/../..` tells whether b exists in a place that may not be read
                    names.pop()
                if miss is None:
                    node = node.parent or node
                continue
            names.append(p)
            if miss is None:
                child = node.lookup(p) if node.kind == DIR else None
                if child is None:
                    miss = (node if node.kind == DIR and i == len(parts) - 1 else None, p)
                else:
                    node = child
        path = "/" + "/".join(names)
        return _Res(node, None, None, path) if miss is None else _Res(None, miss[0], miss[1], path)

    def _path_arg(self, mem, addr, cwd_id) -> _Res:
        raw = self._mem(mem, "cstr", _addr(addr), PATH_MAX)
        if not isinstance(raw, (bytes, bytearray)):
            raise _Err(E_NO)
        cwd = self.nodes.get(_int(cwd_id))
        if (cwd is None or cwd.kind != DIR or cwd.gone) and not raw.startswith(b"/"):    # a removed working folder spoils only the paths that start in it
            raise _Err(E_NO)
        return self._resolve(bytes(raw), cwd)

    @staticmethod
    def _mem(mem, op, *args):
        try:
            return getattr(mem, op)(*args)
        except Exception:  # noqa: BLE001 - a bad address or a memory that fails is a refused call
            raise _Err(E_NO) from None

    def _node(self, nid, want=None):
        node = self.nodes.get(_int(nid))
        if node is None or (want is not None and node.kind != want):
            raise _Err(E_NO)
        return node

    # -------------------------------------------------------------- the primitives (every change is logged)
    def _create(self, parent, name, kind, path):
        if parent is None or parent.kind != DIR or parent.gone or not _valid_name(name) or len(path.encode("utf-8", "surrogateescape")) > PATH_SAVED:
            raise _Err(E_NO)
        self._guard(path, True)
        if self.max_files is not None and parent.counted and self.count >= self.max_files and not self._unscoped:
            raise _Err(E_FULL)
        self._note(path)
        node = parent.create(name, kind)
        self.count += node.counted
        self._log(lambda: self._unmake(parent, node))
        return node

    def _unmake(self, parent, node):
        parent.remove(node.name)
        self.count -= node.counted
        self._forget(node)

    def _unlink(self, parent, node):
        parent.remove(node.name)
        node.gone = True
        self._gone.append(node)
        if node.counted:
            self.count -= 1
            self.total -= max(node.size, 0)
        self._log(lambda: self._relink(parent, node))

    def _relink(self, parent, node):
        parent.create(node.name, node.kind, node)
        node.gone = False
        if node.counted:
            self.count += 1
            self.total += max(node.size, 0)

    def _move(self, node, parent, name):
        old_parent, old_name = node.parent, node.name
        old_parent.remove(old_name)
        parent.create(name, node.kind, node)

        def undo():
            parent.remove(name)
            old_parent.create(old_name, node.kind, node)
        self._log(undo)

    def _snap(self, f):
        """Remember a file's chunks once per turn, for rollback (the chunk list, not the content)."""
        if f.nameless or f.id in self._logged:
            return
        self._logged.add(f.id)
        snap = f.snap()
        self._held.append(snap[0])

        def undo():
            delta = snap[1] - f.size
            f.restore(snap)
            if not f.gone:
                self.total += delta
        self._log(undo, persists=False)

    def _store(self, f, off, data, path):
        """f.write with the checks of an op: size, quota, on_write, room in memory."""
        end = off + len(data)
        if f.gone or off > f.size or off < 0:
            raise _Err(E_NO)
        if end > MAX_FILE or (f.counted and self._over(end - f.size)):
            raise _Err(E_FULL)
        if not data:
            return
        self._note(path)
        self._make_room(len(data))
        self._snap(f)
        was = f.size
        f.write(off, data)
        self.total += f.size - was
        if not f.nameless:
            self._touch()

    def _cut(self, f, path):
        """Truncate a file to nothing (open for write)."""
        if f.size:
            self._note(path)
            self._snap(f)
            was = f.size
            f.truncate(0)
            self.total -= was
            if not f.nameless:
                self._touch()

    # -------------------------------------------------------------- the ops
    def call(self, op, a, b, c, d, mem):
        """Answer one request: (r, r2). Never raises. `mem` has read(addr, n), cstr(addr, limit) (the bytes before the NUL, None when
        there is none within `limit`) and write(addr, bytes); a request that makes it raise gives -1."""
        try:
            fn = self._ops.get(op) if isinstance(op, int) else None
            r = fn(self, a, b, c, d, mem) if fn else E_NO
            return r if isinstance(r, tuple) else (r, 0)
        except _Err as e:
            return e.code, 0
        except BlobError:
            return E_DAMAGED, 0
        except OSError:     # a node that cannot do what was asked
            return E_NO, 0
        except Exception as e:   # noqa: BLE001 - a bug in this module must not end the session: the request fails and the test of the fuzz sees it
            self.fault = e
            return E_NO, 0

    def _open(self, a, b, c, d, mem):
        res = self._path_arg(mem, a, d)
        mode = _int(b)
        if mode not in (0, 1, 2):
            raise _Err(E_NO)
        self._guard(res.path, mode != 0)
        if res.node is None:
            if mode == 0:
                raise _Err(E_NO)
            return self._create(res.parent, res.leaf, FILE, res.path).id, 0
        node = res.node
        if node.kind == DIR:
            if mode:
                raise _Err(E_NO)
            return node.id, -1 - self._next      # where the ids given from now on start: the opener's listing ends there (see _readdir)
        if mode == 0:
            self._reads(res.path)
        if mode == 1 and isinstance(node, MemFile):
            self._cut(node, res.path)
        elif mode == 1:
            node.truncate(0)
        return node.id, node.size

    def _data_node(self, nid, write):
        node = self._node(nid)
        if node.kind != FILE:
            raise _Err(E_NO)
        self._guard(self._real(node), write)
        return node

    def _read(self, a, b, c, d, mem):
        node = self._data_node(a, False)
        off, n, buf = _int(b), _int(c), _addr(d)
        if off < 0 or n < 0:
            raise _Err(E_NO)
        data = node.read(off, min(n, XFER_MAX))
        if data:
            self._mem(mem, "write", buf, data)
        return len(data)

    def _write(self, a, b, c, d, mem):
        node = self._data_node(a, True)
        off, n, buf = _int(b), _int(c), _addr(d)
        if off < 0 or n < 0 or n > XFER_MAX:
            raise _Err(E_NO)
        data = self._mem(mem, "read", buf, n) if n else b""
        if not isinstance(data, (bytes, bytearray)) or len(data) != n:
            raise _Err(E_NO)
        data = bytes(data)
        if not node.nameless and data.translate(None, FILE_BYTES):
            raise _Err(E_NO)
        if isinstance(node, MemFile):
            self._store(node, off, data, self._real(node))
        elif node.gone:
            raise _Err(E_NO)
        else:
            node.write(off, data)
        return n

    def _mkdir(self, a, b, c, d, mem):
        res = self._path_arg(mem, a, d)
        self._guard(res.path, True)
        if res.node is not None:
            raise _Err(E_NO)
        self._create(res.parent, res.leaf, DIR, res.path)
        return 0

    def _unlink_op(self, a, b, c, d, mem):
        """Remove a file or an empty folder; with b = 1 (rm -r) a folder and all it holds, children first (an undo puts a folder back before what is in
        it). Every path is checked (scope, mount, the watch) before the first change: a refusal anywhere removes nothing."""
        res = self._path_arg(mem, a, d)
        self._guard(res.path, True)
        node = res.node
        if node is None or node.mount or node.parent is None:
            raise _Err(E_NO)
        rec = node.kind == DIR and _int(b) == 1
        if node.kind == DIR and not rec and next(iter(node.names(0)), None) is not None:
            raise _Err(E_NOTEMPTY)
        tree = self._subtree(node, res.path) if rec else [(node, res.path)]
        for _, p in tree:
            self._guard(p, True)
        for _, p in tree:
            self._note(p, removal=True)
        self.removing = rec      # (a folder that keeps its files, like /sys/ui/NAME, gives them up only to the removal of the whole folder)
        try:
            for n, _ in tree:
                self._unlink(n.parent, n)
        finally:
            self.removing = False
        return 0

    @staticmethod
    def _subtree(top, path):
        """(node, path) of `top` and all under it, each folder after what it holds. A mount in the way (E_NO) is never walked into."""
        out, stack = [], [(top, path)]
        while stack:
            n, p = stack.pop()
            if n.mount:
                raise _Err(E_NO)
            out.append((n, p))
            if n.kind == DIR:
                stack.extend((c, f"{p.rstrip('/')}/{name}") for name, c in n.names(0))
        return out[::-1]

    def _stat(self, a, b, c, d, mem):
        res = self._path_arg(mem, a, d)
        self._guard(res.path, False)
        if res.node is None:
            raise _Err(E_NO)
        return res.node.id, res.node.size

    def _readdir(self, a, b, c, d, mem):
        """Up to PAGE bytes of entries after `cookie`, of ids below `until` (what open said: a tool that makes files in the folder it lists
        must come to the end of its listing, whoever else opens the folder meanwhile)."""
        node = self._node(a, DIR)
        cookie, until, buf = _int(b), _int(c), _addr(d)
        if cookie < 0:
            raise _Err(E_NO)
        self._guard(self._real(node), False)
        self._reads(self._real(node), True)
        out, used, last = [], 0, cookie
        for name, child in node.names(cookie):
            if child.id >= until:
                break
            rec = bytes([child.kind]) + name.encode("utf-8") + b"\0"
            if used + len(rec) > PAGE:
                break
            out.append(rec)
            used += len(rec)
            last = child.id
        data = b"".join(out)
        if data:
            self._mem(mem, "write", buf, data)
        return len(data), last

    def _path_op(self, a, b, c, d, mem):
        node = self._node(a)
        cap, buf = _int(c), _addr(d)
        raw = self.path_of(node)
        if raw is None or not 0 <= cap <= XFER_MAX:
            raise _Err(E_NO)
        self._guard(raw, False)
        raw = raw.encode("utf-8")
        if cap:
            self._mem(mem, "write", buf, (raw + b"\0")[:cap])      # the length tells a caller that it was cut
        return len(raw)

    def _rename(self, a, b, c, d, mem):
        old, new = self._path_arg(mem, a, d), self._path_arg(mem, b, d)
        self._guard(old.path, False)      # a move must not carry a file out of a place that may not be read
        self._guard(old.path, True)
        self._guard(new.path, True)
        node, target = old.node, new.node
        if node is None or node.mount or not isinstance(node, (MemFile, MemDir)) or not isinstance(node.parent, MemDir):
            raise _Err(E_NO)
        if any(m.startswith(old.path.rstrip("/") + "/") for m in self._mounts):      # a mount below it would get a path no label knows
            raise _Err(E_NO)
        if target is node:
            return 0
        if target is not None:
            if target.mount or not isinstance(target.parent, MemDir) or not isinstance(target, (MemFile, MemDir)):
                raise _Err(E_NO)
            if target.kind != node.kind:
                raise _Err(E_NO)
            if target.kind == DIR and next(iter(target.names(0)), None) is not None:
                raise _Err(E_NOTEMPTY)
            parent, name = target.parent, target.name
        else:
            parent, name = new.parent, new.leaf
            if not isinstance(parent, MemDir) or parent.gone or not _valid_name(name):
                raise _Err(E_NO)
        if len(new.path.encode("utf-8", "surrogateescape")) + self._depth(node) > PATH_SAVED:
            raise _Err(E_NO)
        up = parent
        while up is not None and node.kind == DIR:      # a folder never goes into itself
            if up is node:
                raise _Err(E_NO)
            up = up.parent
        self._moved(old.path, new.path)
        self._note(old.path, removal=True)
        self._note(new.path)
        if target is not None:
            self._unlink(parent, target)
        self._move(node, parent, name)
        return 0

    @staticmethod
    def _depth(node):
        """Bytes of the longest path under a folder, relative to it (0 for a file or an empty folder)."""
        deepest, stack = 0, [(node, 0)]
        while stack:
            n, used = stack.pop()
            deepest = max(deepest, used)
            if n.kind == DIR:
                stack.extend((child, used + 1 + len(name.encode("utf-8", "surrogateescape"))) for name, child in n.names(0))
        return deepest

    def _pipe(self, a, b, c, d, mem):
        p = Pipe(self)
        self._pipes.append(p)
        self._log(lambda: self._unpipe(p), persists=False)
        return p.id

    def _unpipe(self, p):
        self.total -= p.size
        self._pipes.remove(p)
        self._forget(p)

    _ops: ClassVar[dict] = {OPEN: _open, READ: _read, WRITE: _write, MKDIR: _mkdir, UNLINK: _unlink_op, STAT: _stat, READDIR: _readdir, PATH: _path_op,
            RENAME: _rename, PIPE: _pipe}

    # -------------------------------------------------------------- mounts
    def mount(self, path, node, displace=False):
        """Graft `node` (made with this VFS) at `path`: the folder there, which must be empty, is replaced, or a new one is made. Done
        once, before any turn: it is not in the undo log. `displace`: what is there when it is not an empty folder is moved to a free name beside it (`NAME.old`,
        `NAME.old2` ..., nothing of it lost) instead of refusing the mount; returns the path it was moved to, else None."""
        names = self._split(path)
        if not names:
            raise ValueError("cannot mount at the root")
        parent = self._mkdirs("/" + "/".join(names[:-1]))
        if parent is None:
            raise ValueError(f"{path} is under a file")
        old, moved = parent.lookup(names[-1]), None
        if old is not None:
            if old.kind != DIR or next(iter(old.names(0)), None) is not None:
                if not displace:
                    raise ValueError(f"{path} is not an empty folder")
                free = next(n for n in (f"{names[-1]}.old", *(f"{names[-1]}.old{i}" for i in range(2, 1000))) if parent.lookup(n) is None)
                parent.create(free, old.kind, parent.remove(names[-1]))
                moved = "/" + "/".join((*names[:-1], free))
            else:
                parent.remove(names[-1])
                self.count -= old.counted
                self._forget(old)
        parent.create(names[-1], node.kind, node)
        node.mount = True
        self._mounts.append("/" + "/".join(names))
        return moved

    @staticmethod
    def _split(path):
        """The names of an absolute path with no '.', '..' or empty part, or None."""
        if not isinstance(path, str) or not path.startswith("/"):
            return None
        names = path[1:].split("/") if path != "/" else []
        return names if all(_valid_name(n) for n in names) else None

    def _mkdirs(self, path):
        """The folder at `path`, made with the folders above it; None when a part of it is a file."""
        parent = self.root
        for name in self._split(path) or []:
            child = parent.lookup(name)
            if child is None:
                child = parent.create(name, DIR)
                self.count += 1
            elif child.kind != DIR:
                return None
            parent = child
        return parent

    def _mount_fs(self, fs: UserFS):
        for p, (kind, content) in fs.entries.items():
            names = self._split(p)
            if kind == K_DIR:
                if names is None or self._mkdirs(p) is None:
                    self.rejected.append(p)
                continue
            if not names or (not isinstance(content, BigFile) and content.translate(None, FILE_BYTES)):
                self.rejected.append(p)
                continue
            parent = self._mkdirs("/" + "/".join(names[:-1]))
            if parent is None or parent.lookup(names[-1]) is not None:
                self.rejected.append(p)
                continue
            f = parent.create(names[-1], FILE)
            self.count += 1
            if isinstance(content, BigFile):
                f.chunks = [Chunk(n, None, h) for n, h in zip(chunk_sizes(content.size), content.chunks)]
                f.size = content.size
            else:
                for i in range(0, len(content), SLICE):
                    self._make_room(SLICE)
                    f.write(i, content[i:i + SLICE])
            self.total += f.size

    def _set_cwd(self, path):
        names = self._split(path) if path != "/" else []
        node = self.root
        for n in names or []:
            node = node.lookup(n) if node is not None else None
        self.cwd = node.id if node is not None and node.kind == DIR else 0

    # -------------------------------------------------------------- host helpers: no tokens, for the runtime
    @contextlib.contextmanager
    def _host(self):
        try:
            yield
        except _Err as e:
            raise VFSError(e.code) from None
        except BlobError as e:
            raise VFSError(E_DAMAGED, str(e)) from None
        except OSError as e:
            raise VFSError(E_NO, str(e)) from None

    def _find(self, path):
        return self._resolve(str(path).encode("utf-8", "surrogateescape"), self.root)

    def read_file(self, path) -> bytes:
        """The content of a file. VFSError: -1 missing or a folder, -3 scope, -5 damaged."""
        with self._host():
            res = self._find(path)
            self._guard(res.path, False)
            if res.node is None or res.node.kind != FILE:
                raise _Err(E_NO)
            return res.node.read(0, res.node.size)

    def write_file(self, path, data: bytes):
        """Make the file hold `data`, with the folders above it. VFSError: -1 (a name or a folder that cannot be), -3, -4 quota or disk."""
        data = bytes(data)
        with self._host():
            res = self._find(path)
            names = res.path[1:].split("/")
            if not all(map(_valid_name, names)) or data.translate(None, FILE_BYTES) or (res.node is not None and res.node.kind != FILE):
                raise _Err(E_NO)
            self._guard(res.path, True)
            if self._over(len(data) - (res.node.size if res.node else 0)):
                raise _Err(E_FULL)
            parent = self.root
            for i, name in enumerate(names[:-1]):
                parent = parent.lookup(name) or self._create(parent, name, DIR, "/" + "/".join(names[:i + 1]))
            f = parent.lookup(names[-1]) or self._create(parent, names[-1], FILE, res.path)
            if f.kind != FILE:
                raise _Err(E_NO)
            if isinstance(f, MemFile):
                self._cut(f, res.path)
                for i in range(0, len(data), SLICE):
                    self._store(f, i, data[i:i + SLICE], res.path)
            else:
                f.truncate(0)
                f.write(0, data)

    def remove(self, path):
        """Remove a file, or a folder with everything under it. VFSError: -1 missing or the root, -3 scope."""
        with self._host():
            res = self._find(path)
            self._guard(res.path, True)
            if res.node is None or res.node.mount or res.node.parent is None:
                raise _Err(E_NO)
            tree = self._subtree(res.node, res.path)       # each folder after what it holds
            for _, p in tree:
                self._note(p, removal=True)
            for n, _ in tree:
                self._unlink(n.parent, n)

    def exists(self, path) -> bool:
        return self._find(path).node is not None

    def stat(self, path):
        """(type, size) of a file (1) or a folder (2, size -1), None when there is nothing there. VFSError -3 when the scope forbids it."""
        with self._host():
            res = self._find(path)
            self._guard(res.path, False)
        return None if res.node is None else (res.node.kind, res.node.size)

    def absent(self, paths) -> set:
        """The given paths that hold nothing (the root is never absent)."""
        return {p for p in paths if (r := self._find(p)).node is None and r.path != "/"}

    def listing(self, path, sizes=True):
        """[(name, type, size)] of a folder in creation order (type 1 file, 2 folder; size -1 for a folder), None when it is not a folder.
        VFSError -3 when the scope forbids it. `sizes` False: 0 for a file (a size may be made by running something: a fact)."""
        with self._host():
            res = self._find(path)
            self._guard(res.path, False)
        if res.node is None or res.node.kind != DIR:
            return None
        return [(name, kind := child.kind, child.size if sizes or kind == DIR else 0) for name, child in res.node.names(0)]

    def _tree(self):
        """(path, node) of every memory node under the root, a folder before what it holds, each folder's children in creation order."""
        stack = [(iter(self.root.names(0)), "")]
        while stack:
            children, path = stack[-1]
            for name, child in children:
                if isinstance(child, (MemDir, MemFile)):
                    yield f"{path}/{name}", child
                    if child.kind == DIR:
                        stack.append((iter(child.names(0)), f"{path}/{name}"))
                        break
            else:
                stack.pop()

    def folders(self) -> list[str]:
        """Every folder but the root, by depth then name."""
        return sorted((p for p, n in self._tree() if n.kind == DIR), key=lambda p: (p.count("/"), p))

    def snapshot(self, cwd=0) -> UserFS:
        """The files and folders as a UserFS to save, in the order `_tree` walks them (a mount makes them again in it, so no listing
        changes order): a file over INLINE_MAX bytes becomes a BigFile (its dirty chunks go to the store first; OSError when the disk
        refuses), a small one its bytes. `cwd` is a node id (or a node); a removed or unknown one is the root."""
        fs = UserFS()
        for p, n in self._tree():
            if n.kind == DIR:
                fs.set_dir(p)
            elif n.size > INLINE_MAX:
                n.spill()
                fs.entries[p] = (K_FILE, BigFile(n.size, [c.hash for c in n.chunks], self.blobs))
            else:
                fs.entries[p] = (K_FILE, n.read(0, n.size))
        fs.cwd = self.path_of(cwd) or "/"
        return fs
