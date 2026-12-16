"""Cross-session persistence for the live shell.

Portable snapshot (session.json, written atomically after every state-changing
command and on exit):
  - history  : every line typed (for display / audit)
  - replay   : the state-changing lines only (mkdir, cd, rm, touch, redirections,
               unknown commands that were later grown, ...). This is the ramfs +
               cwd in a weight-independent form: commands are the stable ABI of
               the kernel, while instruction addresses, memory layout and FFN
               neurons change with every promoted generation.
  - ledger   : evolution usage ledger (times_used / tokens / failures)
  - weights_sha256, generation, saved_at
  - ramfs    : a human-readable listing of dirs/files/cwd computed from the replay
               on the host reference interpreter (diagnostic; rehydration uses replay)

Rehydration = boot the live shell on the CURRENT weights and inject the replay
lines through wait_input (no prompt replay, one engine process), so it works
after restarts and after weight upgrades alike.

Raw KV/hull caching is intentionally not done: the hull state is ~L*H convex-hull
structures over every token in the session (hundreds of thousands of points),
it lives inside upstream's hull2d_cht.h objects with no serialization, and it is
only valid for byte-identical weights. Replaying the compact replay log is a few
seconds and is verified bit-exact like any other session.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time

# Kernel commands that never change the files, and nothing else: a grown tool is never on it, whatever its name (it may write files: a `rev` or
# a `uniq` of the user's own would be run on the live files as if it only read). persist/tas: frames only; splices are journaled in ext_tools.json
READ_ONLY = {"cat", "ls", "pwd", "wc", "grep", "head", "tail", "tr", "stat", "ps", "uname", "help", "wait", "echo", "persist", "tas", ""}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def changes_state(line: str, missing=()) -> bool:
    """Conservative: anything not known to be read-only is kept for replay. Commands in
    'missing' (reported not found) count as read-only, but a redirection on their
    segment still changes state (the kernel opens the target before dispatch)."""
    from .kernel import shell_segments

    for seg in shell_segments(line):
        seg = seg.strip()
        if not seg or seg.startswith("#"):
            continue
        if ">" in seg:
            return True
        for stage in seg.split("|"):
            w = stage.strip().split()
            name = w[0] if w else ""
            if name not in READ_ONLY and name not in missing:
                return True
    return False


class SessionStore:
    def __init__(self, path):
        self.dir = path
        os.makedirs(path, exist_ok=True)
        self.file = os.path.join(path, "session.json")
        self.data = {"version": 1, "history": [], "replay": [], "ledger": {}, "generation": 0}
        self.warning = None
        if os.path.exists(self.file):
            try:
                with open(self.file) as f:
                    loaded = json.load(f)
                if not isinstance(loaded, dict) or not isinstance(loaded.get("replay", []), list):
                    raise ValueError("unexpected session layout")  # noqa: TRY004  (caught below with a corrupt file)
                self.data.update(loaded)
            except (OSError, ValueError) as e:  # corrupt / truncated: keep a copy, start fresh
                bad = self.file + f".corrupt-{int(time.time())}"
                os.replace(self.file, bad)
                self.warning = f"session.json unreadable ({e}); moved to {bad}, starting a fresh session"
                print("[tmk] " + self.warning, file=sys.stderr)

    @property
    def replay(self):
        return list(self.data["replay"])

    def record(self, line, missing=()):
        """missing: command names the kernel reported as not found for this line."""
        self.data["history"].append(line)
        if changes_state(line, missing):
            self.data["replay"].append(line)
            return True
        return False

    def drop_from_replay(self, line):
        """Remove the latest occurrence (the run that was not found)."""
        r = self.data["replay"]
        for k in range(len(r) - 1, -1, -1):
            if r[k] == line:
                del r[k]
                return

    def save(self, weights=None, ledger=None, generation=None, ramfs=False, program=None):
        t0 = time.time()
        if weights:
            self.data["weights_sha256"] = sha256(weights)
        if ledger is not None:
            self.data["ledger"] = ledger
        if generation is not None:
            self.data["generation"] = generation
        if ramfs and program:
            self.data["ramfs"] = ramfs_listing(program, self.data["replay"])
        self.data["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        tmp = self.file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.file)
        try:  # make the rename durable too
            fd = os.open(self.dir, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass
        return time.time() - t0


def ramfs_listing(program_txt, replay):
    """Diagnostic ramfs view (cwd + 'ls' of /, /tmp, /home) on the reference interpreter."""
    from .kernel import load_program, reference_trace, session_input

    probe = list(replay) + ["pwd", "ls /", "ls /tmp", "ls /home"]
    _, _, out = reference_trace(load_program(program_txt), "", input_stream=session_input(probe))
    recs = [r for r in out.replace("\x05", "").split("\x1e") if r]
    tail = recs[-4:]
    body = [r.split("\n", 1)[1] if "\n" in r else "" for r in tail]
    return {"cwd": body[0].strip(), "/": body[1].split(), "/tmp": body[2].split(), "/home": body[3].split()}


def rehydrate(shell, store: SessionStore):
    """Inject the portable replay into a freshly booted LiveShell. Returns stats."""
    t0 = time.time()
    tok = 0
    for ln in store.replay:
        tok += shell.run(ln)["generated_tokens"]
    shell.history = store.replay
    shell.steps = []
    return {"lines": len(store.replay), "tokens": tok, "seconds": round(time.time() - t0, 3)}
