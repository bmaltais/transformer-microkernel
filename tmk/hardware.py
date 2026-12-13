"""What this machine is, and the process-wide backend choice (device, fastpath) every engine start reads.

`probe()` asks the engine itself (`tmk_engine --probe`: the SIMD it was built for and the CPU has, the CUDA device) and adds what
the standard library knows (cores, RAM, CPU name). Every host fact may be missing (no /proc on Windows or macOS): it is then None,
never an exception. Only a missing or crashing engine raises, with the message that says to run ./build.sh.

`set_backend()` / `engine_args()` are the one place the overrides (`run.py --cpu --cuda --no-fastpath`) reach an engine start:
tmk/runner.py, tmk/evolve.py and tmk/shell.py all take their device and fastpath flags from `engine_args`."""

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import threading
from dataclasses import dataclass, replace

DEVICES = ("auto", "cpu", "cuda")
_SIMD_RANK = {"none": 0, "sse2": 1, "neon": 1, "avx2": 2, "avx512": 3}
_REBUILD = "run ./build.sh to build it for this machine"


class EngineError(RuntimeError):
    """The engine is missing or does not run here; the message says what to do."""


@dataclass(frozen=True)
class Gpu:
    name: str
    count: int
    vram: int            # bytes
    vram_free: int
    l2_kb: int


@dataclass(frozen=True)
class Hardware:
    os: str                                # "Linux", "Windows", "Darwin"
    arch: str                              # the engine's: "x86_64", "aarch64", "other"
    simd: str                              # what the engine binary was compiled for: avx512 | avx2 | sse2 | neon | none
    cpu_simd: str                          # what this CPU has
    cpu_model: str | None
    logical_cores: int                     # usable by this process (its affinity), not all the machine has
    physical_cores: int | None
    core_groups: tuple[tuple[int, ...], ...]   # the usable logical cpus of each physical core (empty when unknown)
    ram: int | None                        # bytes
    gpu: Gpu | None                        # None when there is none, it may not be used (--cpu) or CUDA does not work
    gpu_why: str                           # why there is no gpu ("" when there is one)
    auto_min: tuple[int, int]              # the engine's own rule: a batch goes to the GPU from base + per_job x jobs sessions
    circuit: str                           # hash of the compiled circuit the engine holds ("none": no circuit, so no GPU)

    def cuda_min(self, jobs: int) -> int:
        return self.auto_min[0] + self.auto_min[1] * max(1, jobs)

    @property
    def simd_lesser(self) -> bool:
        return _SIMD_RANK.get(self.simd, 0) < _SIMD_RANK.get(self.cpu_simd, 0)

    def describe(self) -> str:
        gb = lambda n: f"{n / 2**30:.0f} GB"   # noqa: E731
        cores = f"{self.physical_cores} cores / " if self.physical_cores else ""
        built = f" (engine built for {self.simd})" if self.simd != self.cpu_simd else ""
        lines = [f"system  {self.os} {self.arch}",
                 f"cpu     {self.cpu_model or 'unknown model'}: {cores}{self.logical_cores} threads usable, {self.cpu_simd}{built}",
                 f"ram     {gb(self.ram) if self.ram else 'unknown'}"]
        if self.gpu:
            g = self.gpu
            lines.append(f"gpu     {g.name}{f' (+{g.count - 1} more)' if g.count > 1 else ''}: {gb(g.vram)} ({gb(g.vram_free)} free), "
                         f"{g.l2_kb // 1024} MB L2")
        else:
            lines.append(f"gpu     none: {self.gpu_why or 'no CUDA device'}")
        if self.simd_lesser:
            lines.append(f"warning the engine is built for {self.simd} but this CPU has {self.cpu_simd}: {_REBUILD}")
        return "\n".join(lines)


# ------------------------------------------------------------------ the probe
def _engine_json(gpu: bool) -> dict:
    from .runner import ENGINE   # lazy: runner imports this module

    cmd = [ENGINE, "--probe", *([] if gpu else ["--device", "cpu"])]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise EngineError(f"the engine {ENGINE} cannot be started ({e}); {_REBUILD}") from None
    if p.returncode < 0:
        sig = signal.Signals(-p.returncode).name if -p.returncode in signal.valid_signals() else f"signal {-p.returncode}"
        raise EngineError(f"the engine {ENGINE} died with {sig}" + (" (an instruction this CPU lacks: it was built elsewhere)"
                          if sig == "SIGILL" else "") + f"; {_REBUILD}")
    try:
        return json.loads(p.stdout.splitlines()[-1])
    except (ValueError, IndexError):
        raise EngineError(f"the engine {ENGINE} gave no probe answer (exit {p.returncode}: {p.stderr.strip()[-200:]}); "
                          f"it is too old or broken: {_REBUILD}") from None


def _cpu_ids() -> set[int]:
    try:
        return set(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return set(range(os.cpu_count() or 1))


def _parse_cpu_list(text: str) -> set[int]:
    out = set()
    for part in text.strip().split(","):
        lo, _, hi = part.partition("-")
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


def _core_groups(usable: set[int]) -> tuple[tuple[int, ...], ...]:
    """The usable logical cpus that share a physical core, from sysfs (Linux). Empty when it cannot be read."""
    groups = set()
    for c in sorted(usable):
        base = f"/sys/devices/system/cpu/cpu{c}/topology/"
        for name in ("core_cpus_list", "thread_siblings_list"):
            try:
                with open(base + name) as f:
                    groups.add(tuple(sorted(_parse_cpu_list(f.read()) & usable)))
                break
            except (OSError, ValueError):
                continue
        else:
            return ()
    return tuple(sorted(groups))


def _cpu_model() -> str | None:
    try:
        with open("/proc/cpuinfo") as f:
            for ln in f:
                if ln.split(":")[0].strip().lower() in ("model name", "hardware"):
                    return ln.split(":", 1)[1].strip() or None
    except OSError:
        pass
    return platform.processor() or None


def _ram() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        return None


def build(d: dict) -> Hardware:
    """The engine's probe answer plus this host's facts."""
    c, usable = d.get("cuda") or {}, _cpu_ids()
    groups = _core_groups(usable)
    gpu = Gpu(c.get("name") or "unknown", int(c.get("count", 1)), int(c.get("vram", 0)), int(c.get("vram_free", 0)),
              int(c.get("l2_kb", 0))) if c.get("usable") else None
    m = d.get("cuda_auto_min") or {}
    return Hardware(platform.system() or "unknown", d.get("arch", "other"), d.get("simd", "none"), d.get("cpu_simd", "none"),
                    _cpu_model(), len(usable), len(groups) or None, groups, _ram(), gpu, "" if gpu else (c.get("why") or "no CUDA device"),
                    (int(m.get("base", 40)), int(m.get("per_job", 20))), d.get("circuit", "none"))


_cache: dict[bool, Hardware] = {}
_lock = threading.Lock()


def probe(gpu: bool = True) -> Hardware:
    """This machine, probed once per process. gpu=False never touches CUDA (3 ms instead of about 0.4 s); a later gpu=True asks again.
    Raises EngineError when the engine is missing or does not run."""
    with _lock:
        if gpu not in _cache:
            if gpu is False and True in _cache:
                _cache[False] = replace(_cache[True], gpu=None, gpu_why="not asked (--cpu)")
            else:
                _cache[gpu] = build(_engine_json(gpu))
        return _cache[gpu]


# ------------------------------------------------------------------ the backend choice
@dataclass(frozen=True)
class Backend:
    device: str = "auto"      # auto | cpu | cuda: where batch sessions run
    fastpath: bool = True     # False = the dense oracle (--no-fastpath)


_backend = Backend()


def set_backend(device: str = "auto", fastpath: bool = True) -> Backend:
    global _backend
    if device not in DEVICES:
        raise ValueError(f"device is one of {DEVICES}, not {device!r}")
    _backend = Backend(device, fastpath)
    return _backend


def backend() -> Backend:
    return _backend


def engine_args(batch: bool = True, device: str | None = None) -> list[str]:
    """The device and fastpath flags of an engine start. batch=False (a live shell, an evolution gate) always runs on the CPU, so
    it is told so and never opens a CUDA context. A batch takes `device` (a scheduler's placement) unless --cpu is set, which wins."""
    b = _backend
    dev = "cpu" if (not batch or b.device == "cpu") else (device or b.device)
    return [*(["--device", dev] if dev != "auto" else []), *([] if b.fastpath else ["--no-fastpath"])]
