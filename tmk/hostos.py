"""The few places the host side differs between Linux, macOS and Windows: the engine's file name, process groups, the cancel
signal, killing a process tree and the state-dir lock. Standard library only; the engine's side of this is engine/platform.h."""
from __future__ import annotations

import os
import signal
import subprocess

WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""


def engine_name() -> str:
    return "tmk_engine" + EXE


def group_kwargs() -> dict:
    """Popen arguments that put the child in a process group of its own (so it can be cancelled or killed as a tree)."""
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}


def engine_kwargs() -> dict:
    """Popen arguments for the live engine. Windows delivers CTRL_BREAK_EVENT only to a process group's leader, so the engine gets
    its own group (which also turns Ctrl+C off for it). POSIX keeps the engine in the host's group, as before."""
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {}


def cancel(p) -> None:
    """Ask the engine in `p` (started with engine_kwargs) to abort its turn: SIGUSR1, or CTRL_BREAK_EVENT on Windows."""
    p.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGUSR1)   # a no-op once the process is reaped (Popen checks)


def kill_group(p) -> None:
    """Kill `p` and everything it started (p came from a Popen with group_kwargs)."""
    if WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        os.killpg(p.pid, signal.SIGKILL)


def try_lock(fd) -> None:
    """Take an exclusive lock on the open file `fd` without waiting; OSError when someone else holds it. Closing `fd` drops it."""
    if WINDOWS:
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
