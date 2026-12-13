"""Where the cockpit keeps what must outlive a restart: /ui/<name>.json, /memory/..., /sys/history, /sys/scorecard.json.

DocStore is the whole contract. DirStore keeps documents as files in <state-dir>/docs today. When Milestone 2 lands,
a store backed by user-fs.tmk implements the same four methods and open_store() returns it; nothing else changes."""

from __future__ import annotations

import os
import re
from typing import Protocol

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


def open_store(state_dir) -> DocStore:
    """The M2 hook: return the user-fs.tmk store here once it exists."""
    return DirStore(os.path.join(state_dir, "docs"))
