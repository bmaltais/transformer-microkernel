"""Where batches of kernel sessions run: one lane per resource (cpu, cuda, remote), each a daemon worker thread with a priority
queue, so a CPU batch, a GPU batch and a remote batch run at the same time and none of them blocks a live shell.

* `Scheduler.submit(...)` queues a batch on a background lane and returns a Future of (results, info), the shape of
  `runner.run_engine`. A background lane lowers its own thread's priority (children inherit it) and leaves one physical core to the
  foreground: measured, that is what keeps the live shell's round trip near its idle value (bench/latency_bench.py).
* `Scheduler.run(...)` runs on the caller's thread at normal priority with every core: a foreground batch is never queued behind
  background work.
* `place()` is the whole placement rule and is a pure function. A live shell is not placed: it always runs on the CPU (one GPU thread
  is about 60 times slower than a core), see tmk/shell.py.
* The remote is any object with `.name` and `.run_engine(scripts, *, model, tokens, max_gen, timeout, device, fastpath) ->
  (results, info)` that raises when it fails (tmk/offload.py: `OffloadError`). A failed remote batch runs locally and `info["fallback"]` says why."""

from __future__ import annotations

import itertools
import logging
import os
import queue
import sys
import threading
from concurrent.futures import Future
from dataclasses import replace

from .hardware import EngineError, Hardware, backend, probe
from .kernel import KERNEL_BIN
from .runner import run_engine

log = logging.getLogger("tmk.scheduler")
LANES = ("cpu", "cuda", "remote")
URGENT, NORMAL, BACKGROUND = 0, 5, 9     # a lower number runs first, within one lane
BACKGROUND_NICE = 10
_END = 1 << 30                            # the priority of a lane's "stop" item: after everything queued


def place(n_sessions: int, hw: Hardware, device: str = "auto", cpu_jobs: int = 1, gpu_busy: bool = False, remote=None) -> str:
    """The lane for a batch: "cpu", "cuda" or "remote".
    An explicit device wins. Otherwise the GPU takes a batch from the engine's own threshold (base + per_job x cpu_jobs sessions: below
    it the CPU is faster), unless it is busy or none may be used; then a configured remote takes a batch that big; else the CPU."""
    if device in ("cpu", "cuda", "remote"):
        return device
    if device != "auto":
        raise ValueError(f"device is auto, cpu, cuda or remote, not {device!r}")
    if n_sessions >= hw.cuda_min(cpu_jobs):
        if hw.gpu is not None and not gpu_busy:
            return "cuda"
        if remote is not None:
            return "remote"
    return "cpu"


def lower_priority(cpus=None, nice: int = BACKGROUND_NICE) -> bool:
    """Make the calling thread, and every process it starts, yield to the foreground. Linux only: there a nice value and an affinity
    are per thread; elsewhere a thread cannot be lowered alone and nothing is done. Returns whether it did."""
    if not sys.platform.startswith("linux"):
        return False
    tid = threading.get_native_id()
    try:
        os.setpriority(os.PRIO_PROCESS, tid, min(19, os.getpriority(os.PRIO_PROCESS, tid) + nice))   # below this program, which may be niced itself
        if cpus:
            os.sched_setaffinity(tid, cpus)
        return True
    except OSError:
        return False


def background_cpus(hw: Hardware | None = None):
    """The cpus background work may use: all but one physical core, which stays free for the live shell. With 12 threads and
    background batches on 12 cpus the live round trip went from 0.48 ms idle to 0.6-0.8 ms (a busy SMT sibling, whatever the nice
    value); with one core left free it stays at 0.52. Below 4 cores the loss is too large: None (no restriction)."""
    try:
        groups = (hw or probe(gpu=False)).core_groups
    except EngineError:
        return None
    return tuple(sorted(c for g in groups[:-1] for c in g)) if len(groups) >= 4 else None


class _Lane:
    """One worker thread and its priority queue. `pending` counts what is queued or running."""

    def __init__(self, name: str, cpus=None):
        self.name, self.cpus = name, cpus
        self.q: queue.PriorityQueue = queue.PriorityQueue()
        self.seq = itertools.count()
        self.lock = threading.Lock()
        self.pending, self.procs, self.killed, self.stopped = 0, set(), False, False
        self.thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return self.pending > 0

    def put(self, priority: int, fut: Future, fn) -> None:
        with self.lock:
            if self.stopped:   # checked where stop() sets it: a batch after the stop item would never run and never resolve
                raise RuntimeError("the scheduler is closed")
            self.pending += 1
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, name=f"tmk-lane-{self.name}", daemon=True)
                self.thread.start()
            self.q.put((priority, next(self.seq), fut, fn))

    def track(self, proc) -> None:
        """run_engine's on_start: remember the engine, so stop(cancel=True) can end it."""
        with self.lock:
            self.procs = {p for p in self.procs if p.poll() is None} | {proc}
            if self.killed:
                proc.kill()

    def _loop(self) -> None:
        lower_priority(self.cpus)   # every lane: a GPU or remote batch that fails ends on the CPU
        while True:
            _, _, fut, fn = self.q.get()
            if fut is None:
                return
            try:
                if fut.set_running_or_notify_cancel():
                    try:
                        fut.set_result(fn())
                    except BaseException as e:   # noqa: BLE001 - it belongs to the Future
                        fut.set_exception(e)
            finally:
                with self.lock:
                    self.pending -= 1

    def stop(self, cancel: bool) -> None:
        with self.lock:
            self.stopped = True
        if cancel:
            while True:   # first the queue (the worker is busy with the running batch, so nothing new starts), then the engines
                try:
                    _, _, fut, _ = self.q.get_nowait()
                except queue.Empty:
                    break
                if fut is not None:
                    if fut.cancel():
                        fut.set_running_or_notify_cancel()   # or wait() and as_completed() never count it as done
                    with self.lock:
                        self.pending -= 1
            with self.lock:
                self.killed = True
                for p in self.procs:
                    if p.poll() is None:
                        p.kill()
        if self.thread is not None:
            self.q.put((_END, next(self.seq), None, None))


class Scheduler:
    """See the module doc. `hw` and `runner` are for tests (a fixed Hardware; a fake of run_engine)."""

    def __init__(self, remote=None, *, hw: Hardware | None = None, runner=run_engine):
        self.remote, self.hw, self.runner = remote, hw, runner
        bg = background_cpus(hw)
        self.lanes = {name: _Lane(name, bg) for name in LANES}
        self.bg_jobs = len(bg) if bg else None

    # ------------------------------------------------------------------ placement
    def _hw(self, n: int, jobs: int) -> Hardware:
        """The machine as far as placing this batch needs it: the 3 ms CPU probe, and the GPU probe (0.4 s, once) only when the
        batch is big enough for a GPU."""
        if self.hw is not None:
            return self.hw
        hw = probe(gpu=False)
        return probe(gpu=True) if backend().device != "cpu" and n >= hw.cuda_min(jobs) else hw

    def _lane_for(self, n: int, device: str | None, jobs: int, remote=None) -> str:
        b = backend().device
        if device == "remote" and remote is None:
            raise ValueError("no remote is configured")
        if b == "cpu":   # this machine's GPU is never opened; a batch big enough for one may still go to the remote
            device = "cpu" if device == "cuda" else (device or "auto")
        device, hw = device or b, self._hw(n, jobs)
        if b == "cpu":
            hw = replace(hw, gpu=None)
        return place(n, hw, device, jobs, self.lanes["cuda"].busy, remote)

    @staticmethod
    def _remote_device(device: str | None) -> str:
        """The peer's --device: what was asked for, or --cuda. "remote" is our word, and --cpu is about this machine's GPU."""
        return device if device in ("cpu", "cuda") else "cuda" if backend().device == "cuda" else "auto"

    def explain(self) -> str:
        return explain(self.hw or probe(gpu=backend().device != "cpu"), self.remote)

    # ------------------------------------------------------------------ running
    def submit(self, scripts, *, model=KERNEL_BIN, tokens=False, max_gen=None, timeout=None, device=None, priority=NORMAL,
               threads=1, jobs=None) -> Future:
        """Queue a batch on its lane (background priority, off the foreground's core) and return a Future of (results, info).
        tokens=True keeps each session's token trace in its result; timeout is the seconds the whole batch may take. Future.cancel() works until the batch starts."""
        scripts = list(scripts)
        jobs = jobs or self.bg_jobs or self._hw(0, 1).logical_cores
        lane = self._lane_for(len(scripts), device, jobs, self.remote)
        fut: Future = Future()
        self.lanes[lane].put(priority, fut, lambda: self._execute(lane, scripts, model, tokens, max_gen, timeout, device, threads, jobs))
        return fut

    def run(self, scripts, *, model=KERNEL_BIN, tokens=False, max_gen=None, timeout=None, device=None, threads=1, jobs=None):
        """A foreground batch: runs now, on the caller's thread, at normal priority and with every core (not queued, not lowered)."""
        scripts = list(scripts)
        jobs = jobs or self._hw(0, 1).logical_cores
        lane = self._lane_for(len(scripts), device, jobs, self.remote)
        return self._execute(lane, scripts, model, tokens, max_gen, timeout, device, threads, jobs)

    def _execute(self, lane, scripts, model, tokens, max_gen, timeout, device, threads, jobs):
        """Runs on a lane's thread (submit) or the caller's (run)."""
        fallback = None
        if lane == "remote":
            try:
                res, info = self.remote.run_engine(scripts, model=model, tokens=tokens, max_gen=max_gen, timeout=timeout,
                                                   device=self._remote_device(device), fastpath=backend().fastpath)
                return res, {**info, "lane": "remote"}
            except Exception as e:   # noqa: BLE001 - OffloadError, or anything the remote's transport raises
                fallback = f"{self.remote.name}: {e}"
                log.warning("offload failed, running locally: %s", fallback)
            lane = self._lane_for(len(scripts), device if device != "remote" else None, jobs)
        res, info = self.runner(scripts, threads=threads, jobs=jobs, model=model, tokens=tokens, max_gen=max_gen, timeout=timeout,
                                device=lane, on_start=self.lanes[lane].track)
        info = {**info, "lane": lane, "device": (info.get("model") or {}).get("device", lane)}
        if fallback:
            info["fallback"] = fallback
        return res, info

    # ------------------------------------------------------------------ ending
    def close(self, cancel: bool = False, timeout: float | None = None) -> None:
        """Stop the lanes. cancel=False lets what is queued finish; cancel=True cancels the queued batches and kills the engines
        that run (their futures fail), so no process and no temp dir is left. A batch running on a remote cannot be ended from
        here: its lane thread is a daemon and its result is dropped."""
        for lane in self.lanes.values():
            lane.stop(cancel)
        for lane in self.lanes.values():
            if lane.thread is not None:
                lane.thread.join(timeout if timeout is not None else (30 if cancel else None))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close(cancel=exc[0] is not None)


def explain(hw: Hardware, remote=None) -> str:
    """What will run where, for `run.py --hardware`."""
    b = backend()
    jobs = background_cpus(hw)
    lines = ["live shell, cockpit, evolution gates: the CPU, always (one GPU thread is about 60x slower than a core)"]
    if b.device == "cpu":
        lines.append("batches: the CPU only (--cpu: CUDA is never opened here)")
    elif b.device == "cuda":
        lines.append("batches: the GPU (--cuda); the CPU if it fails")
    elif hw.gpu:
        lines.append(f"batches: the CPU below {hw.cuda_min(hw.logical_cores)} sessions with {hw.logical_cores} jobs "
                     f"(base {hw.auto_min[0]} + {hw.auto_min[1]} per job), the GPU from there; the CPU if the GPU fails")
    else:
        lines.append(f"batches: the CPU ({hw.gpu_why or 'no CUDA device'})")
    if remote is not None:
        lines.append(f"remote: {remote.name} takes a batch big enough for a GPU when the local one is busy or may not be used")
    lines.append(f"background batches: {len(jobs)} of {hw.logical_cores} threads, one physical core stays free for the live shell"
                 if jobs else "background batches: every thread, at a lowered priority")
    if not b.fastpath:
        lines.append("fastpath: off (--no-fastpath, the dense oracle)")
    return "\n".join(lines)
