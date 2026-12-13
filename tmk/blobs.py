"""Content-addressed chunk store of a state dir (`<state>/blobs/ab/<sha256 hex>`): where the bytes of files that do not fit
in the index of user-fs.tmk live. A chunk is immutable and named by its hash, so it is written once (temp + rename), read
back with its hash checked, and a damaged or missing one fails alone: the rest of the files stay readable.

Durability: put(data) is durable when it returns. A spill may put(data, sync=False): the chunk is complete on disk (renamed)
but not yet flushed, and sync() flushes every such chunk. The index that names a chunk is written only after sync(), so a
chunk the saved index names is always durable. gc(live) removes what nothing names."""

from __future__ import annotations

import hashlib
import os
import threading
import time

from .layers import fsync_dir, unique_suffix

CHUNK = 64 * 1024
TEMP_AGE = 3600     # seconds: a temp file older than this is the leftover of a crash
HASH_LEN = 32


class BlobError(Exception):
    """A chunk is missing or damaged."""


class BlobMissing(BlobError):
    pass


class BlobDamaged(BlobError):
    pass


def digest(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def chunk_sizes(size: int):
    """The length of each chunk of a file of `size` bytes: CHUNK each, the last one what is left."""
    n, last = divmod(size, CHUNK)
    return [CHUNK] * n + ([last] if last else [])


def split(data: bytes):
    return [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]


class BlobStore:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.lock = threading.RLock()
        self._unsynced: dict[bytes, str] = {}     # chunks written by put(sync=False) that no sync() has flushed

    def file(self, h: bytes) -> str:
        hx = h.hex()
        return os.path.join(self.path, hx[:2], hx)

    def has(self, h: bytes, size=None) -> bool:
        """The chunk is there (and has `size` bytes when given): existence and size only, no content is read."""
        try:
            st = os.stat(self.file(h))
        except (OSError, TypeError, ValueError, AttributeError):
            return False
        return size is None or st.st_size == size

    def put(self, data: bytes, sync=True) -> bytes:
        """Store a chunk and return its hash. A chunk that is there already and whole is not rewritten (a damaged one is: else the save
        would name bad bytes); it is flushed instead (with sync=False: at the next sync()), since an earlier put(sync=False), maybe of another process, may not be.
        OSError: the disk refused."""
        h = digest(data)
        path = self.file(h)
        with self.lock:
            if self._whole(h):
                if sync:
                    self._flush(h, path)
                else:
                    self._unsynced.setdefault(h, path)     # an earlier process may have spilled it and died: the next sync() flushes it
                return h
            d = os.path.dirname(path)
            fresh = not os.path.isdir(d)
            os.makedirs(d, exist_ok=True)
            tmp = f"{path}.tmp.{unique_suffix()}"
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    if sync:
                        f.flush()
                        os.fsync(f.fileno())
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            if sync:
                fsync_dir(d)
                if fresh:
                    fsync_dir(self.path)
            else:
                self._unsynced[h] = path
        return h

    def _whole(self, h) -> bool:
        try:
            self.get(h)
        except BlobError:
            return False
        return True

    def _flush(self, h, path):
        """fsync a chunk that is there, and its folder. OSError when the disk refuses: the index that names it must not be written then."""
        fd = os.open(path, os.O_RDWR)      # Windows flushes only a handle that may write
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        fsync_dir(os.path.dirname(path))
        self._unsynced.pop(h, None)

    def sync(self):
        """Flush every chunk written with sync=False. After it returns they are as durable as put(data)."""
        with self.lock:
            if not self._unsynced:
                return
            for h, path in list(self._unsynced.items()):
                self._flush(h, path)
            fsync_dir(self.path)

    def get(self, h: bytes) -> bytes:
        """The chunk, its hash checked. BlobMissing when it is not there, BlobDamaged when it cannot be read or is not what its name says."""
        if not isinstance(h, (bytes, bytearray)) or len(h) != HASH_LEN:
            raise BlobMissing("not a chunk name")
        try:
            with open(self.file(bytes(h)), "rb") as f:
                data = f.read()
        except FileNotFoundError:
            raise BlobMissing(f"chunk {h.hex()[:12]} is missing") from None
        except OSError as e:
            raise BlobDamaged(f"chunk {h.hex()[:12]} cannot be read: {e.strerror or e}") from None
        if digest(data) != h:
            raise BlobDamaged(f"chunk {h.hex()[:12]} is damaged")
        return data

    def hashes(self):
        """Every chunk in the store (names only)."""
        try:
            subs = os.listdir(self.path)
        except OSError:
            return
        for sub in subs:
            try:
                for name in os.listdir(os.path.join(self.path, sub)):
                    if len(name) == 2 * HASH_LEN:
                        try:
                            yield bytes.fromhex(name)
                        except ValueError:
                            pass
            except OSError:
                continue

    def gc(self, live) -> int:
        """Remove every chunk that `live` (a set of hashes) does not hold, and temp files a crash left. Returns the number of chunks
        removed. The caller names everything that is still wanted, including what a running session holds."""
        removed, now = 0, time.time()
        with self.lock:
            try:
                subs = os.listdir(self.path)
            except OSError:
                return 0
            for sub in subs:
                d = os.path.join(self.path, sub)
                try:
                    names = os.listdir(d)
                except OSError:
                    continue
                for name in names:
                    p = os.path.join(d, name)
                    try:
                        if len(name) == 2 * HASH_LEN and bytes.fromhex(name) not in live:
                            os.unlink(p)
                            removed += 1
                        elif ".tmp." in name and now - os.stat(p).st_mtime > TEMP_AGE:
                            os.unlink(p)
                    except (OSError, ValueError):
                        continue
                try:
                    os.rmdir(d)
                except OSError:
                    pass
            self._unsynced = {h: p for h, p in self._unsynced.items() if os.path.exists(p)}
        return removed
