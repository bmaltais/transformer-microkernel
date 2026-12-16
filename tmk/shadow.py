"""A throwaway copy of a Runtime's state, to try a tool in without touching the live layers (Milestone 5).

    with Shadow(runtime) as sh:
        a, b = sh.open(), sh.open()      # two independent copies, two engines
        a.build(...); b.swap_tools(...)
    # both closed and deleted here, also after an exception

The copies live in <state>/cache/shadow-*. A process that was killed leaves them there; the next Runtime on that state dir removes
them when it opens (`sweep`: it holds the lock, so nobody else can own them, and a copy that a Shadow of this process still owns stays).
"""

from __future__ import annotations

import glob
import os
import shutil
import tempfile
import threading

from .runtime import Runtime

_OWNED: set[str] = set()   # copies of the Shadows of this process that are open
_LOCK = threading.Lock()


def sweep(cache):
    """Delete the shadow copies in a state dir's cache that no open Shadow of this process owns."""
    with _LOCK:
        for path in glob.glob(os.path.join(cache, "shadow-*")):
            if path not in _OWNED:
                shutil.rmtree(path, ignore_errors=True)


class Shadow:
    def __init__(self, runtime):
        self.runtime = runtime
        self._copies: list[tuple[Runtime, str]] = []

    def open(self, turn_max_tokens=None):
        """A new Runtime on its own copy of the live state as of now (the live files are synced first, and not otherwise touched). It has
        the turn limits of the live Runtime (the cap of the policy too: a candidate program must not run longer here than it may there)
        unless `turn_max_tokens` is given. The copy holds the files and the tools only (snapshot), and is held to the live scopes and quotas:
        no security.tmk, policy.tmk or pack of the live state dir is copied or linked, so nothing it writes can reach them."""
        path = tempfile.mkdtemp(prefix="shadow-", dir=self.runtime.state.cache)
        with _LOCK:
            _OWNED.add(path)
        try:
            self.runtime.snapshot(path)
            rt = Runtime(path, threads=self.runtime.threads, turn_max_tokens=turn_max_tokens or self.runtime.turn_max,
                         turn_timeout_ms=self.runtime.turn_ms, role="shadow")
        except BaseException:
            self._drop(path)
            raise
        self._copies.append((rt, path))
        return rt

    @staticmethod
    def _drop(path):
        shutil.rmtree(path, ignore_errors=True)
        with _LOCK:
            _OWNED.discard(path)

    def close(self):
        """Close every copy and delete it. Idempotent."""
        copies, self._copies = self._copies, []
        for rt, path in reversed(copies):
            try:
                rt.close()
            except Exception:  # noqa: BLE001  (a copy that will not close is deleted all the same)
                rt.shell.sh.kill()
                rt._release()
            finally:
                self._drop(path)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
