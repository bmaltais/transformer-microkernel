"""The data an app may bind (`apps.SOURCES` names them and gives their shapes): read-only readings of this machine (`host.*`, through psutil, which
covers Linux, macOS and Windows) and of the cockpit (`tmk.*`, given as callables). No app is named here and nothing is written.

  read(names)   {name: value} for the sources asked for, and only those: a source no open app binds is never read. A value that is missing, a
                counter that went backwards, a first reading that needs a previous one (every rate, CPU load) and a reader that fails are None.
  sharing       a reading younger than FRESH seconds is reused, so apps that tick together cost one reading. `host.procs` is the dear one
                (about 30 ms for 500 processes here): it is read no more often than 20 times its own cost, so it stays under 5% of one core.
  gpu           `nvidia-smi` runs on a thread of its own at most every GPU_EVERY seconds; a tick takes the latest answer and never waits. No
                `nvidia-smi` (or one that fails) means None. The thread ends when nobody has asked for GPU_IDLE seconds.

Text from outside (a process name, a host name, a GPU name) is cut to NAME_MAX printable characters here; the desktop cleans every frame again."""

from __future__ import annotations

import contextlib
import math
import os
import platform
import shutil
import subprocess
import threading
import time

import psutil

from .apps import SOURCES
from .runtime import Held

FRESH = 0.25          # seconds a reading is shared by apps that tick together
GPU_EVERY, GPU_IDLE = 2.0, 10.0
PROCS_MAX, NAME_MAX = 200, 64
PROCS_SHARE = 20      # a process list is read at most once per this many times its own cost
_MIB = 2 ** 20
_GPU_FIELDS = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw"


def text(v, n=NAME_MAX):
    """Printable text of at most n characters, or None."""
    return "".join(c for c in v if c.isprintable())[:n] if isinstance(v, str) else None


def num(v):
    """A finite number (never a bool), else None."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _rate(before, now, t0, t1):
    """Bytes per second between two counter readings; None without a previous one or when the counter went backwards."""
    if before is None or now is None or t1 <= t0 or now < before:
        return None
    return (now - before) / (t1 - t0)


def _gpu_reading(run=subprocess.run, which=shutil.which):
    """One nvidia-smi reading in the shape of host.gpu; None without one or when it fails."""
    exe = which("nvidia-smi")
    if not exe:
        return None
    try:
        out = run([exe, f"--query-gpu={_GPU_FIELDS}", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, check=True).stdout
        cells = [c.strip() for c in out.splitlines()[0].split(",")]
        if len(cells) != 6:
            return None
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None

    def one(c, scale=1):
        try:
            return num(float(c) * scale)
        except ValueError:      # "[N/A]" or "[Not Supported]"
            return None
    return {"name": text(cells[0]), "percent": one(cells[1]), "mem_used": one(cells[2], _MIB), "mem_total": one(cells[3], _MIB),
            "temp": one(cells[4]), "power": one(cells[5])}


class _Gpu:
    """The latest nvidia-smi answer, kept fresh by a thread that exists only while somebody asks."""

    def __init__(self, reading, clock):
        self._reading, self._clock = reading, clock
        self._lock, self._value, self._asked, self._thread = threading.Lock(), None, 0.0, None
        self._stop = threading.Event()

    def value(self):
        with self._lock:
            self._asked = self._clock()
            if self._thread is None and not self._stop.is_set():
                self._thread = threading.Thread(target=self._loop, name="tmk-gpu", daemon=True)
                self._thread.start()
            return self._value

    def _loop(self):
        while not self._stop.is_set():
            value = self._reading()
            with self._lock:
                self._value = value
                if self._clock() - self._asked > GPU_IDLE:      # nobody looks: the thread ends and the next ask starts another
                    self._thread = None
                    return
            self._stop.wait(GPU_EVERY)

    def close(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(1)


class Sources:
    """`tmk`: {"tmk.telemetry": fn, "tmk.stats": fn}, the cockpit's own readings, cut to the keys of their sample in `apps.SOURCES`; `facts` (`uifiles.Facts`): every `tmk.NAME` is the fact /sys/NAME.json
    as it is, with the trust it carries (`low`); `file(path)` gives (text, trust) of a file for a source named "/PATH" (None for no text; `Held`: the last text stays). `clock` is monotonic seconds; `gpu` gives one host.gpu reading."""

    def __init__(self, tmk=None, clock=time.monotonic, gpu=_gpu_reading, facts=None, file=None):
        self._tmk, self._clock, self._file, self._low = dict(tmk or {}), clock, file, {}
        self._lock = threading.Lock()
        self._seen = {}            # name -> (time, value)
        self._prev = {}            # what a rate needs: name -> (time, counters)
        self._cost = {}            # name -> seconds the last reading took
        self._static = {}          # host name, CPU name: they do not change
        self._gpu = _Gpu(gpu, clock)
        self._readers = {"host.cpu": self._cpu, "host.mem": self._mem, "host.disk": self._disk, "host.net": self._net, "host.procs": self._procs,
                         "host.gpu": lambda now: self._gpu.value(), "host.info": self._info, **{n: self._outer(n) for n in self._tmk},
                         **{f"tmk.{n}": self._fact(facts, n) for n in (facts.names if facts else ()) if f"tmk.{n}" not in self._tmk}}

    def close(self):
        self._gpu.close()

    def drop(self, *names):
        """Forget the readings kept of these sources (none named: of every one that is not the machine's): the next read asks the reader again (`:forget`: a reading may hold the text that was forgotten)."""
        with self._lock:
            for n in names or [n for n in self._seen if not n.startswith("host.")]:
                self._seen.pop(n, None)

    def read(self, names):
        """{name: value} of each source in `names`. One reader runs at a time (they keep what a rate needs), and none touches a cockpit lock."""
        out = {}
        with self._lock:
            for n in dict.fromkeys(names):
                reader = self._readers.get(n) or (self._text(n) if n.startswith("/") and self._file else None)
                now = self._clock()
                seen = self._seen.get(n)
                if reader is None:
                    out[n] = None
                    continue
                share = max(FRESH, PROCS_SHARE * self._cost.get(n, 0)) if n == "host.procs" else FRESH
                if seen and now - seen[0] < share:
                    out[n] = seen[1]
                    continue
                t0 = time.perf_counter()
                try:
                    value = reader(now)
                except Exception:   # noqa: BLE001 - a source that fails is None: a tick must not die of a vanished process or a missing sensor
                    value = None
                self._cost[n] = time.perf_counter() - t0
                self._seen[n] = (now, value)
                out[n] = value
        return out

    def low(self, names):
        """The lowest trust of the readings of these sources, None when none is lowered: what an app that bound them is no more trusted than."""
        return min((t for n in names if (t := self._low.get(n)) is not None), default=None)

    # ---- the machine ------------------------------------------------------------------------------------------------------------
    def _cpu(self, now):
        cores = psutil.cpu_percent(interval=None, percpu=True)
        first = "host.cpu" not in self._prev       # the first call has nothing to measure against: psutil answers 0.0 for it
        self._prev["host.cpu"] = (now, None)
        cores = None if first else [num(c) for c in cores]
        try:
            load = [num(x) for x in os.getloadavg()]
        except (AttributeError, OSError):          # Windows
            load = None
        freq = None
        with contextlib.suppress(Exception):      # some machines (VMs, containers) have no frequency to report
            freq = num(psutil.cpu_freq().current) or None
        if "cpu" not in self._static:
            self._static["cpu"] = text(self._cpu_name())
        known = [c for c in cores or () if c is not None]
        return {"total": sum(known) / len(known) if known else None, "cores": cores, "load": load, "freq": freq, "name": self._static["cpu"]}

    @staticmethod
    def _cpu_name():
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("model name"):
                        return line.partition(":")[2].strip()
        except OSError:
            pass
        return platform.processor() or platform.machine()

    def _mem(self, now):
        m, s = psutil.virtual_memory(), psutil.swap_memory()
        return {"total": num(m.total), "used": num(m.used), "available": num(m.available), "percent": num(m.percent),
                "swap_total": num(s.total), "swap_used": num(s.used), "swap_percent": num(s.percent)}

    def _disk(self, now):
        u = psutil.disk_usage(os.path.abspath(os.sep))
        io = psutil.disk_io_counters()
        prev = self._prev.get("host.disk")
        counters = (io.read_bytes, io.write_bytes) if io else None
        self._prev["host.disk"] = (now, counters)
        read = write = None
        if prev and counters and prev[1]:
            read, write = (_rate(a, b, prev[0], now) for a, b in zip(prev[1], counters, strict=True))
        return {"total": num(u.total), "used": num(u.used), "percent": num(u.percent), "read": read, "write": write}

    def _net(self, now):
        io = psutil.net_io_counters()
        prev = self._prev.get("host.net")
        counters = (io.bytes_sent, io.bytes_recv) if io else None
        self._prev["host.net"] = (now, counters)
        up = down = None
        if prev and counters and prev[1]:
            up, down = (_rate(a, b, prev[0], now) for a, b in zip(prev[1], counters, strict=True))
        return {"up": up, "down": down, "sent": num(io.bytes_sent) if io else None, "received": num(io.bytes_recv) if io else None}

    def _procs(self, now):
        rows = []
        first = "host.procs" not in self._prev
        self._prev["host.procs"] = (now, None)
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
            i = p.info
            mem = i.get("memory_info")
            rows.append([i.get("pid"), text(i.get("name")) or "?", None if first else num(i.get("cpu_percent")), num(mem.rss) if mem else None])
        rows.sort(key=lambda r: (r[2] or 0, r[3] or 0), reverse=True)
        return rows[:PROCS_MAX]

    def _info(self, now):
        if "host" not in self._static:
            self._static["host"] = (text(platform.node()), text(platform.system()))
        boot = num(psutil.boot_time())
        return {"name": self._static["host"][0], "system": self._static["host"][1], "uptime": max(0, int(time.time() - boot)) if boot else None}

    # ---- the cockpit ------------------------------------------------------------------------------------------------------------
    def _outer(self, name):
        """The reader of a tmk.* source: the callable's dict cut to the keys of the source's shape (no key it does not name leaves)."""
        def read(now):
            got = self._tmk[name]()
            return {k: got.get(k) for k in SOURCES[name]} if isinstance(got, dict) else None
        return read

    def _fact(self, facts, name):
        def read(now):
            obj, self._low[f"tmk.{name}"] = facts.read(name, False)
            return obj
        return read

    def _text(self, path):
        """The reader of a source "/PATH": the file's text without its last line end; a run that holds the runtime keeps what was read before."""
        def read(now):
            try:
                text, self._low[path] = self._file(path)
            except Held:
                return self._seen.get(path, (0, None))[1]
            return text.removesuffix("\n") if text is not None else None      # (one line end goes, as for a state file)
        return read
