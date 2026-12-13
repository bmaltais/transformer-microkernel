"""tmk/hardware.py: the probe (parsing, degraded hosts, a missing or crashing engine), the backend flags every engine start reads."""
import builtins
import os
import subprocess
import tempfile

import pytest

from tmk import evolve, hardware, runner
from tmk.hardware import EngineError, build, engine_args, probe, set_backend

PROBE = {"arch": "x86_64", "simd": "avx2", "cpu_simd": "avx512", "circuit": "abc",
         "cuda": {"usable": True, "why": "", "count": 2, "name": "RTX Test", "vram": 24 << 30, "vram_free": 20 << 30, "l2_kb": 6144},
         "cuda_auto_min": {"base": 40, "per_job": 20}}


@pytest.fixture(autouse=True)
def fresh():
    hardware._cache.clear()
    set_backend()
    yield
    hardware._cache.clear()
    set_backend()


def test_build_parses_the_engine_answer():
    hw = build(PROBE)
    assert (hw.arch, hw.simd, hw.cpu_simd, hw.circuit) == ("x86_64", "avx2", "avx512", "abc")
    assert hw.gpu.name == "RTX Test" and hw.gpu.count == 2 and hw.gpu.vram_free == 20 << 30 and hw.gpu_why == ""
    assert hw.cuda_min(12) == 40 + 20 * 12 and hw.cuda_min(0) == 60
    assert hw.logical_cores == len(os.sched_getaffinity(0)) and hw.logical_cores >= 1
    assert hw.simd_lesser
    text = hw.describe()
    assert "RTX Test (+1 more)" in text and "engine built for avx2" in text and "./build.sh" in text


def test_no_gpu_says_why():
    d = {**PROBE, "cuda": {"usable": False, "why": "no libcuda", "count": 0, "name": "", "vram": 0, "vram_free": 0, "l2_kb": 0}}
    hw = build(d)
    assert hw.gpu is None and hw.gpu_why == "no libcuda" and "gpu     none: no libcuda" in hw.describe()
    assert not build({**PROBE, "simd": "avx512"}).simd_lesser


def test_a_host_without_proc_and_sysfs_degrades_to_none(monkeypatch):
    real_open = builtins.open

    def no_open(path, *a, **k):
        if str(path).startswith(("/proc", "/sys")):
            raise FileNotFoundError(path)
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", no_open)
    monkeypatch.setattr(hardware.platform, "processor", lambda: "")
    monkeypatch.setattr(hardware.os, "sysconf", lambda name: (_ for _ in ()).throw(ValueError(name)))
    monkeypatch.delattr(hardware.os, "sched_getaffinity")   # Windows, macOS
    hw = build({**PROBE, "simd": "avx512"})
    assert (hw.cpu_model, hw.ram, hw.physical_cores, hw.core_groups) == (None, None, None, ())
    assert hw.logical_cores == (os.cpu_count() or 1)
    assert "unknown model" in hw.describe() and "ram     unknown" in hw.describe()


def test_core_groups_follow_the_affinity(monkeypatch):
    sib = {0: "0,4", 4: "0,4", 1: "1,5", 5: "1,5", 2: "2-3", 3: "2-3", 6: "6"}
    real_open = builtins.open

    def fake_open(path, *a, **k):
        p = str(path)
        if p.startswith("/sys/devices/system/cpu/cpu") and p.endswith("core_cpus_list"):
            import io
            return io.StringIO(sib[int(p.split("/cpu")[2].split("/")[0])] + "\n")
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", fake_open)
    assert hardware._core_groups({0, 1, 4, 5}) == ((0, 4), (1, 5))
    assert hardware._core_groups({0, 4, 6, 2}) == ((0, 4), (2,), (6,))
    assert hardware._parse_cpu_list("0-2,6") == {0, 1, 2, 6}


def test_probe_is_cached_and_the_cpu_probe_never_asks_for_the_gpu(monkeypatch):
    calls = []
    monkeypatch.setattr(hardware, "_engine_json", lambda gpu: calls.append(gpu) or PROBE)
    a = probe(gpu=False)
    assert probe(gpu=False) is a and calls == [False]
    b = probe()
    assert b.gpu is not None and probe() is b and calls == [False, True]
    hardware._cache.pop(False)
    assert probe(gpu=False).gpu is None and calls == [False, True]   # derived from the full probe, the engine not asked again


def test_a_missing_engine_says_to_build(monkeypatch):
    monkeypatch.setattr(runner, "ENGINE", "/nonexistent/tmk_engine")
    with pytest.raises(EngineError, match=r"\./build\.sh"):
        probe()


def test_an_engine_that_dies_on_an_illegal_instruction(tmp_path, monkeypatch):
    fake = tmp_path / "tmk_engine"
    fake.write_text("#!/bin/sh\nkill -ILL $$\n")
    fake.chmod(0o755)
    monkeypatch.setattr(runner, "ENGINE", str(fake))
    with pytest.raises(EngineError, match=r"SIGILL.*\./build\.sh"):
        probe()
    fake.write_text("#!/bin/sh\necho not json\n")
    with pytest.raises(EngineError, match=r"too old or broken.*\./build\.sh"):
        probe()


def test_the_real_engine_probe():
    hw = probe(gpu=False)
    assert hw.gpu is None and hw.circuit != "" and hw.logical_cores >= 1 and hw.simd in ("avx512", "avx2", "sse2", "neon", "none")
    assert hw.cuda_min(1) == 60
    assert hw.describe().startswith("system")


# ------------------------------------------------------------------ the backend flags
@pytest.mark.parametrize("device,fastpath,batch,placed,args", [
    ("auto", True, True, None, []),
    ("auto", True, True, "cuda", ["--device", "cuda"]),
    ("auto", True, True, "cpu", ["--device", "cpu"]),
    ("cpu", True, True, "cuda", ["--device", "cpu"]),      # --cpu wins over a placement
    ("cuda", True, True, None, ["--device", "cuda"]),
    ("cuda", True, False, None, ["--device", "cpu"]),      # a live shell and a gate are CPU whatever --cuda says
    ("auto", True, False, None, ["--device", "cpu"]),
    ("auto", False, True, None, ["--no-fastpath"]),
    ("cpu", False, False, None, ["--device", "cpu", "--no-fastpath"]),
])
def test_engine_args(device, fastpath, batch, placed, args):
    set_backend(device, fastpath)
    assert engine_args(batch, placed) == args


def test_set_backend_refuses_an_unknown_device():
    with pytest.raises(ValueError):
        set_backend("tpu")


class _Stop(Exception):
    pass


def test_the_flags_reach_all_three_engine_starts(monkeypatch, tmp_path):
    """run_engine, evolve.run_batch and LiveShell take their flags from engine_args alone: no parameter is threaded through."""
    from tmk.shell import LiveShell

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    seen = []

    def fake_popen(args, *a, **k):
        seen.append(list(args))
        raise _Stop

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    set_backend("cpu", fastpath=False)
    with pytest.raises(_Stop):
        runner.run_engine(["ls"], device="cuda")
    with pytest.raises(_Stop):
        evolve.run_batch("m.bin", "p.txt", ["ls"])
    with pytest.raises(_Stop):
        LiveShell(checkpoint="")
    assert len(seen) == 3
    for args in seen:
        assert args[args.index("--device") + 1] == "cpu" and "--no-fastpath" in args and "cuda" not in args
    assert list(tmp_path.iterdir()) == [] or all(p.name.startswith("tmk_live_") for p in tmp_path.iterdir())   # run_engine and the gate clean up


def _loaded_libs(tmp_path, run):
    """The files the dynamic loader opened in every engine process `run` started (glibc LD_DEBUG)."""
    mp = pytest.MonkeyPatch()
    mp.setenv("LD_DEBUG", "files")
    mp.setenv("LD_DEBUG_OUTPUT", str(tmp_path / "ld"))
    try:
        run()
    finally:
        mp.undo()
    return "".join(p.read_text(errors="replace") for p in tmp_path.glob("ld*"))


def test_cpu_never_loads_the_cuda_library(tmp_path):
    scripts = ["ls /tmp"] * 70      # past the engine's own threshold with 1 job: the GPU would be taken
    set_backend("cpu")
    libs = _loaded_libs(tmp_path, lambda: runner.run_engine(scripts, device="cuda", tokens=False))
    assert "libc.so" in libs and "tmk_cuda" not in libs and "libcuda" not in libs   # the loader log is there, the library is not
    hardware._cache.clear()
    assert "tmk_cuda" not in _loaded_libs(tmp_path, lambda: probe(gpu=False))


def test_the_loader_log_sees_the_cuda_library_when_it_is_used(tmp_path):
    """The control of the test above: a forced GPU run does load it, so the log can tell."""
    if not probe().gpu:
        pytest.skip("no usable GPU")
    libs = _loaded_libs(tmp_path, lambda: runner.run_engine(["ls /tmp"] * 4, device="cuda", tokens=False))
    assert "tmk_cuda" in libs
