"""Parallel-run (pytest-xdist) resource guards.

Each tmk_engine process on the generic path (--no-fused) holds ~1.6-2.2 GB RSS (the Phase 3.6 kernel), and one evolution gate
(evolve.run_batch) starts one engine per gate session at once (regression batch + live session +
cases + POST, up to ~8). With `-n auto` = one worker per CPU, several concurrent gates exhaust a
16 GB machine and the OOM killer takes engines down (seen as "engine exited" / "engine meta reply
missing" / BrokenPipe). Two guards, active only while the suite runs (never in bench/phase_bench.py):

* ``pytest_xdist_auto_num_workers``: size ``-n auto`` by available memory as well as CPUs
  (override with $PYTEST_XDIST_AUTO_NUM_WORKERS, which xdist honours itself);
* a cross-worker gate lock plus chunking: only one gate batch runs at a time across all workers and
  it starts at most GATE_CHUNK engines at once, so the peak is one gate chunk plus the live shells
  of the workers. Gate verdicts do not depend on how many sessions run concurrently.
"""
import fcntl
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

import pytest

ENGINE_GB = 1.8          # typical tmk_engine RSS (peaks near 2.2 GB late in long gates)
GATE_CHUNK = 2           # gate engines started at once under pytest (production starts the whole batch)
WORKER_BASE_GB = 0.5     # a pytest worker's own interpreter
RESERVED_GB = 0.5        # leave room for the rest of the machine

_LOCK_ENV = "TMK_PYTEST_GATE_LOCK"
_lock_owned = None   # the lock file this process made (the controller, or a plain run): removed at the end


def _mem_available_gb():
    try:
        with open("/proc/meminfo") as f:
            for ln in f:
                if ln.startswith("MemAvailable:"):
                    return int(ln.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return None


def pytest_xdist_auto_num_workers(config):
    env = os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS")
    if env and env.strip().isdigit():  # explicit override, as xdist itself honours it
        return int(env)
    cpus = os.cpu_count() or 1
    avail = _mem_available_gb()
    if avail is None:
        return cpus
    # one gate chunk + one live shell per worker
    budget = avail - RESERVED_GB - GATE_CHUNK * ENGINE_GB
    by_mem = int(budget // (ENGINE_GB + WORKER_BASE_GB))
    return max(1, min(cpus, by_mem))


def pytest_configure(config):
    # controller (or a non-xdist run) creates the lock file; workers inherit the env var
    if not os.environ.get(_LOCK_ENV):
        fd, path = tempfile.mkstemp(prefix="tmk_pytest_gate_", suffix=".lock")
        os.close(fd)
        os.environ[_LOCK_ENV] = path
        global _lock_owned
        _lock_owned = path
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from tmk import evolve

    orig = evolve.run_batch
    if getattr(orig, "_tmk_gate_locked", False):
        return

    def run_batch(model, program, scripts, inputs=None, *a, **k):
        path = os.environ.get(_LOCK_ENV)
        if not path:
            return orig(model, program, scripts, inputs, *a, **k)
        with open(path, "a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
                if len(scripts) <= GATE_CHUNK:
                    return orig(model, program, scripts, inputs, *a, **k)
                out = []
                for i in range(0, len(scripts), GATE_CHUNK):
                    ins = None if inputs is None else inputs[i:i + GATE_CHUNK]
                    out.extend(orig(model, program, scripts[i:i + GATE_CHUNK], ins, *a, **k))
                return out
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    run_batch._tmk_gate_locked = True
    evolve.run_batch = run_batch
    for name, mod in list(sys.modules.items()):  # modules that did `from tmk.evolve import run_batch`
        if name != "tmk.evolve" and getattr(mod, "run_batch", None) is orig:
            mod.run_batch = run_batch


def pytest_collection_modifyitems(config, items):
    """A `slow` test may take minutes: its bound is 1800 s, not the 300 s of pyproject.toml (a test's own `timeout` mark wins)."""
    for item in items:
        if item.get_closest_marker("slow") and not item.get_closest_marker("timeout"):
            item.add_marker(pytest.mark.timeout(1800))


def pytest_unconfigure(config):
    if _lock_owned:
        Path(_lock_owned).unlink(missing_ok=True)


def _copy_kernel(root):
    """An isolated LiveKernel under `root` (a copy of kernel/ + the build-out artifacts): splices rewrite its txt/bin. Returns (live, root)."""
    from tmk.evolve import LiveKernel
    from tmk.kernel import BUILD

    root = Path(root)
    out = root / "out"
    out.mkdir()
    for e in ("txt", "bin", "ksyms.json", "wasm"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), out)
    shutil.copy(os.path.join(BUILD, "allocation.yaml"), out)
    shutil.copytree(os.path.join(os.path.dirname(BUILD), "kernel"), root / "kernel")
    return LiveKernel(str(root / "kernel"), str(out)), str(root)


@pytest.fixture
def make_kernel_copy(tmp_path):
    """A function that returns a new (live, folder) private kernel copy each call, for a test that needs more than one.
    Every copy is removed at teardown, pass or fail: it is 250 MB, so it is not left to pytest's
    `tmp_path_retention_policy = "failed"` (the test's other files stay)."""
    roots = []

    def make():
        root = tmp_path / f"kernel_copy{len(roots)}"
        root.mkdir()
        roots.append(root)
        return _copy_kernel(root)

    try:
        yield make
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def kernel_copy(make_kernel_copy):
    """(live, folder): a private kernel copy for one test, removed at teardown, pass or fail (see make_kernel_copy)."""
    return make_kernel_copy()


@pytest.fixture(scope="module")
def module_kernel_copy(tmp_path_factory):
    """(live, folder): a private kernel copy shared by one module, removed when the module ends."""
    root = tmp_path_factory.mktemp("kernel")
    try:
        yield _copy_kernel(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(autouse=True)
def no_shipped_packs(request, monkeypatch):
    """A cockpit builds the packs of tmk's own repo when a world starts (about 2 s): only a test marked `ships` wants that (a child process inherits it)."""
    if request.node.get_closest_marker("ships") is None:
        monkeypatch.setenv("TMK_SHIP_PACKS", "0")


@pytest.fixture(autouse=True)
def no_omarchy(monkeypatch):
    """A cockpit shows and reads Omarchy's files (tmk/omarchy.py) from the real home: a test never does (it builds an `Omarchy` of a scratch home, or none)."""
    monkeypatch.setenv("TMK_OMARCHY", "0")


@pytest.fixture(autouse=True)
def sigterm_kept():
    """run.py's `closing()` ignores SIGTERM for the rest of the process (right for a session that ends). A test that runs it in-process left its
    worker so, and every child started after it inherited the ignore: the offload heartbeat never ended and its test waited for ever."""
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


@pytest.fixture(scope="session")
def _brain_cli_stubs(tmp_path_factory):
    """A folder with a stub of every agent CLI a brain may run by name (the `exe` of packs/brains/agents/*.toml, and `claude`): each fails at once."""
    import tomllib

    from tmk.brains import PROFILE_DIR

    d = tmp_path_factory.mktemp("brain_cli_stubs")
    names = {"claude"} | {tomllib.loads(p.read_text())["exe"] for p in Path(PROFILE_DIR).glob("*.toml")}
    for name in names:
        stub = d / name
        stub.write_text(f"#!/bin/sh\necho 'a test never runs the real {name}' >&2\nexit 1\n")
        stub.chmod(0o755)
    return d


@pytest.fixture(autouse=True)
def no_real_brain_cli(_brain_cli_stubs, monkeypatch):
    """No test asks a real agent CLI: one installed on this machine (claude, grok, copilot) would be asked over the network, for minutes under
    load and on the owner's account. The stubs come first on PATH; a test's own fake is named by its path or put before them."""
    monkeypatch.setenv("PATH", f"{_brain_cli_stubs}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A fake `claude` that serves several lines per process (tests/fake_claude.py)."""
    from fake_claude import Fake

    f = Fake(tmp_path)
    monkeypatch.setenv("FAKE_LOG", str(f.log))
    monkeypatch.setenv("FAKE_ANSWERS", str(f.answers))
    return f


@pytest.fixture
def server():
    """A 127.0.0.1 chat-completions server. Set s.reply = (status, body) or s.hold = seconds; s.seen holds each request."""
    from fake_http import serve

    yield from serve()


@pytest.fixture
def ck(tmp_path):
    """A real cockpit on a scratch state with no brain (tests/test_os_files.py, test_components.py, test_skills.py): a stray line must never reach the real `claude` of this machine."""
    import types

    from tmk import apps, security
    from tmk import cockpit as C
    (tmp_path / "brains.toml").write_text("")
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "state"), brains=str(tmp_path / "brains.toml"), net=False, net_allow=[]))
    for _ in range(500):      # (the panel apps open at start, on a thread of their own, and read and write the files of their state: a test starts after that, not in the middle of it. A panel has a window before its first save is queued, so an empty queue is not enough: its first save must be written (`kept`) too, or it takes the runtime in the middle of a test's read that does not wait)
        if all((w := ck.desktop._named(n)) is not None and w.kept for n in apps.PANELS) and ck.desktop.flush():
            break
        time.sleep(0.02)
    ck.levels, ck.gate.lv = None, security.LEVELS[security.BARE]      # these tests are about the rules as written (moderate)
    ck.got = []
    ck.desktop.subscribe(ck.got.append)
    yield ck
    ck.close()
