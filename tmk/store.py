"""Where the cockpit keeps what must outlive a restart: /ui/<name>.json, /memory/..., /sys/history, /sys/scorecard.json.

DocStore is the whole contract. open_store() keeps /ui and /memory as documents inside user-fs.tmk (the layer of
Milestone 2, so they are rolled back and backed up with the user's files) and /sys as files in <state-dir>/cockpit:
history and scorecard are rewritten every turn and would push the rollback slots out."""

from __future__ import annotations

import os
import re
import threading
from typing import Protocol

from .userfs import load_userfs, save_userfs

_PART = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")


def check_path(path) -> str:
    """'/a/b.json': absolute, plain names only (no '..', no hidden names)."""
    if not isinstance(path, str) or not path.startswith("/") or not all(_PART.match(p) for p in path[1:].split("/")):
        raise ValueError(f"bad document path {path!r}")
    return path


class DocStore(Protocol):
    def get(self, path: str) -> bytes | None: ...
    def put(self, path: str, data: bytes) -> None: ...
    def delete(self, path: str) -> bool: ...
    def list(self, prefix: str = "/") -> list[str]: ...


class DirStore:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, mode=0o700, exist_ok=True)

    def _file(self, path):
        return os.path.join(self.root, *check_path(path)[1:].split("/"))

    def get(self, path):
        try:
            with open(self._file(path), "rb") as f:
                return f.read()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return None

    def put(self, path, data):
        f = self._file(path)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f + ".tmp~", "wb") as h:
            h.write(data)
            h.flush()
            os.fsync(h.fileno())
        os.replace(f + ".tmp~", f)

    def delete(self, path):
        try:
            os.unlink(self._file(path))
            return True
        except FileNotFoundError:
            return False

    def list(self, prefix="/"):
        out = []
        for d, _, names in os.walk(self.root):
            rel = os.path.relpath(d, self.root)
            base = "/" if rel == "." else "/" + rel.replace(os.sep, "/") + "/"
            out += [base + n for n in names if not n.endswith("~")]
        return sorted(p for p in out if p.startswith(prefix))


class LayerStore:
    """Documents in user-fs.tmk. Every put rewrites the layer with the file entries it holds untouched, under the state dir's
    lock, so a sync of the live files (which keeps the documents) and a put cannot lose each other's data."""

    def __init__(self, state):
        self.state = state

    def get(self, path):
        with self.state.lock:
            return (load_userfs(self.state, 0)[0].docs or {}).get(check_path(path))

    def put(self, path, data):
        self._edit(lambda docs: docs.__setitem__(check_path(path), bytes(data)))

    def delete(self, path):
        return self._edit(lambda docs: docs.pop(check_path(path), None) is not None)

    def list(self, prefix="/"):
        with self.state.lock:
            return sorted(p for p in (load_userfs(self.state, 0)[0].docs or {}) if p.startswith(prefix))

    def _edit(self, change):
        with self.state.lock:
            fs, _ = load_userfs(self.state, 0)
            fs.docs = dict(fs.docs or {})
            res = change(fs.docs)
            save_userfs(self.state, fs)
            return res


class SplitStore:
    """Routes a path by its first part: `docs` for these roots, `rest` for everything else. One lock for both."""

    def __init__(self, docs, rest, roots=("ui", "memory")):
        self._docs, self._rest, self._roots = docs, rest, roots
        self._lock = threading.RLock()

    def _pick(self, path):
        return self._docs if check_path(path)[1:].split("/")[0] in self._roots else self._rest

    def get(self, path):
        with self._lock:
            return self._pick(path).get(path)

    def put(self, path, data):
        with self._lock:
            self._pick(path).put(path, data)

    def delete(self, path):
        with self._lock:
            return self._pick(path).delete(path)

    def list(self, prefix="/"):
        with self._lock:
            return sorted(self._docs.list(prefix) + self._rest.list(prefix))


def open_store(state) -> DocStore:
    """The cockpit's documents: /ui and /memory in <state>/user-fs.tmk, the rest under <state>/cockpit. `state` is a
    userfs.StateDir (Runtime.state)."""
    return SplitStore(LayerStore(state), DirStore(os.path.join(state.path, "cockpit")))
