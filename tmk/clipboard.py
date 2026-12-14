"""Ctrl+V of the terminal's prompt: the system clipboard, read by the tool of the platform (wl-paste, xclip, pngpaste or osascript, pbpaste).
A picture is checked (size, magic bytes) and saved 0600 under `<state dir>/attachments/`; text comes back as text. Never a shell, never a wait:
every tool call has a time limit and a bound on its output, and the caller runs `read` on a thread of its own. Windows has no reader: the
prompt says so and points at `@path`."""

from __future__ import annotations

import contextlib
import itertools
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from . import composer

MAX_IMAGE = 10 * 1024 * 1024      # bytes, the same bound as `@path` (tui.MAX_ATTACH)
MAX_TEXT_BYTES = composer.MAX_TEXT * 4
TIMEOUT = 3.0                     # seconds for one tool call
KEEP = 50                         # pictures that stay in the folder
EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}      # in the order we prefer them
TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "STRING")
_count = itertools.count(1)


class ClipError(Exception):
    """Why there is nothing to paste, in words for the user."""


@dataclass
class Clip:
    kind: str       # "image" (value: the saved file), "text" (value: the text) or "note" (value: what to tell the user)
    value: str


def platform() -> str:
    return sys.platform


def which(name: str) -> str | None:
    return shutil.which(name)


def kill(proc):
    """End the tool and whatever it started (its own process group; it was not waited for yet, so the number is still its own)."""
    with contextlib.suppress(OSError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()


def run(cmd: list[str], limit: int = MAX_IMAGE + 1) -> tuple[int | None, bytes]:
    """(exit code, the first `limit` bytes of the output) of a tool. One that is still running after TIMEOUT seconds is killed."""
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=os.name == "posix")      # wl-paste starts a helper that holds the pipe: the limit must end both
    except OSError as e:
        raise ClipError(f"{cmd[0]}: {e.strerror or e}") from e
    late = threading.Event()
    timer = threading.Timer(TIMEOUT, lambda: (late.set(), kill(proc)))
    timer.start()
    try:
        out = proc.stdout.read(limit)
    finally:
        timer.cancel()
        kill(proc)
        proc.stdout.close()
        proc.wait()
    if late.is_set():
        raise ClipError(f"{os.path.basename(cmd[0])} did not answer in {TIMEOUT:g} s")
    return proc.returncode, out


def need(tool: str, package: str) -> str:
    path = which(tool)
    if not path:
        raise ClipError(f"Ctrl+V needs {tool} (package {package}); until then attach a file with @path")
    return path


def magic(mime: str, data: bytes) -> bool:
    """Do the first bytes say what `mime` says?"""
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    return mime == "image/webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def pick(types: list[str], command) -> tuple[str, bytes, str] | None:
    """The newest kind of content among the clipboard's `types`, read with `command(type)`: (kind, bytes, mime), or None."""
    for mime in EXT:
        if mime in types:
            code, data = run(command(mime))
            if len(data) > MAX_IMAGE:
                raise ClipError(f"the picture on the clipboard is over {MAX_IMAGE >> 20} MB; save it and use @path")
            if code == 0 and data:
                return "image", data, mime
    for t in TEXT_TYPES:
        if t in types:
            code, data = run(command(t), MAX_TEXT_BYTES)
            if code == 0 and data:
                return "text", data, t
    return None


def listing(cmd: list[str]) -> list[str]:
    code, out = run(cmd, 1 << 16)
    return out.decode("utf-8", "replace").split() if code == 0 else []


def wayland():
    exe = need("wl-paste", "wl-clipboard")
    return pick(listing([exe, "--list-types"]), lambda t: [exe, "--no-newline", "--type", t])


def x11():
    exe = need("xclip", "xclip")
    base = [exe, "-selection", "clipboard"]
    return pick(listing([*base, "-t", "TARGETS", "-o"]), lambda t: [*base, "-t", t, "-o"])


def mac():
    png = which("pngpaste")
    if png:
        code, data = run([png, "-"])
        if code == 0 and data:
            return "image", data, "image/png"
    else:
        osa = which("osascript")
        if osa:
            code, out = run([osa, "-e", "the clipboard as «class PNGf»"], 2 * MAX_IMAGE + 64)
            m = re.search(rb"PNGf([0-9A-Fa-f]+)", out) if code == 0 else None
            if m and len(m[1]) % 2 == 0:
                return "image", bytes.fromhex(m[1].decode()), "image/png"
    paste = which("pbpaste")
    if paste:
        code, data = run([paste], MAX_TEXT_BYTES)
        if code == 0 and data:
            return "text", data, "text/plain"
    return None


def fetch():
    """(kind, bytes, mime) of what the clipboard holds, None when it is empty. ClipError says why it cannot be read."""
    env = os.environ
    if platform().startswith("win"):
        raise ClipError("Ctrl+V cannot read the clipboard on Windows; attach a file with @path")
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        if not env.get("DISPLAY", "").startswith(":") and env.get("DISPLAY"):      # "host:10": the X of the user's own machine, forwarded (ssh -X)
            return x11()
        raise ClipError("over SSH the clipboard of the other machine cannot be read: copy the file over and use @path")
    if platform() == "darwin":
        return mac()
    if env.get("WAYLAND_DISPLAY"):
        return wayland()
    if env.get("DISPLAY"):
        return x11()
    raise ClipError("no display, so no clipboard to read; attach a file with @path")


def save(folder: str, data: bytes, ext: str) -> str:
    """The picture in `<folder>/attachments/paste-<time>-<n>.<ext>`, readable by the user alone."""
    d = os.path.join(folder, "attachments")
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in _count:
        path = os.path.join(d, f"paste-{stamp}-{n}.{ext}")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return path
    raise AssertionError("unreachable")


def prune(folder: str, used=()):
    """Keep the newest KEEP pictures of the folder, and every one in `used` (the ones this session's tokens stand for)."""
    d = os.path.join(folder, "attachments")
    keep = {os.path.abspath(p) for p in used}
    try:
        files = sorted((e for e in os.scandir(d) if e.name.startswith("paste-") and e.is_file()),
                       key=lambda e: (e.stat().st_mtime_ns, e.name), reverse=True)
        for e in files[KEEP:]:
            if os.path.abspath(e.path) not in keep:
                os.unlink(e.path)
    except OSError:
        pass      # a folder that cannot be tidied is only untidy


def read(folder: str, used=lambda: ()) -> Clip:
    """What Ctrl+V finds: a saved picture, text, or a note. `folder` is the state dir; `used()` lists the pictures that must stay."""
    try:
        got = fetch()
        if got is None:
            return Clip("note", "nothing to paste: the clipboard holds no picture and no text")
        kind, data, mime = got
        if kind == "text":
            return Clip("text", data.decode("utf-8", "replace"))
        if len(data) > MAX_IMAGE:
            raise ClipError(f"the picture on the clipboard is over {MAX_IMAGE >> 20} MB; save it and use @path")
        if not magic(mime, data):
            raise ClipError(f"the clipboard's data is not a valid {EXT[mime].upper()} picture")
        path = save(folder, data, EXT[mime])
        prune(folder, used())
        return Clip("image", path)
    except ClipError as e:
        return Clip("note", str(e))
    except OSError as e:
        return Clip("note", f"Ctrl+V failed: {e.strerror or e}")
