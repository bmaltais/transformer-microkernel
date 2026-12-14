"""engine/build.sh builds an engine once for the same inputs (a stand-in compiler: no real build)."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell script")

CXX = """#!/bin/sh
case " $* " in *" --version "*) cat "$FAKE/version"; exit 0;; *" -fsyntax-only "*|*" -Q "*) exit 0;; esac
echo built >>"$FAKE/log"
echo "${NVCC_CCBIN:-none}" >"$FAKE/ccbin"
[ ! -f "$FAKE/broken" ] || exit 1
while [ $# -gt 0 ]; do [ "$1" = -o ] && { echo engine >"$2"; chmod +x "$2"; }; shift; done
"""


class Build:
    def __init__(self, tmp):
        self.fake, self.out = tmp / "fake", tmp / "out"
        self.fake.mkdir()
        self.out.mkdir()
        (self.fake / "version").write_text("1")
        (self.fake / "cxx").write_text(CXX)
        (self.fake / "cxx").chmod(0o755)

    def __call__(self, **env):
        """Run the script; (it succeeded, how many times the compiler has built so far)."""
        done = subprocess.run(["sh", os.path.join(ROOT, "engine", "build.sh"), str(self.out)], capture_output=True, check=False, timeout=30,
                              env={**os.environ, "CXX": str(self.fake / "cxx"), "NVCC": str(self.fake / "cxx"), "FAKE": str(self.fake), **env})
        log = self.fake / "log"
        return done.returncode == 0, len(log.read_text().split()) if log.exists() else 0


@pytest.fixture
def build(tmp_path):
    return Build(tmp_path)


def test_the_same_inputs_build_once_and_each_changed_input_builds_again(build):
    assert build() == (True, 1) and build() == (True, 1)
    (build.fake / "version").write_text("2")                       # another compiler
    assert build() == (True, 2) and build() == (True, 2)
    assert build(TMK_MARCH="x86-64") == (True, 3)
    (build.out / "tmk_circuit.h").write_text("// one")             # a circuit: the engine and the GPU library
    assert build() == (True, 5) and build() == (True, 5)
    (build.out / "tmk_circuit.h").write_text("// two")
    assert build() == (True, 7) and build() == (True, 7)


def test_a_missing_output_or_a_failed_build_is_built_again(build):
    (build.out / "tmk_circuit.h").write_text("// one")
    assert build() == (True, 2)
    (build.out / "libtmk_cuda.so").unlink()
    assert build() == (True, 4)
    (build.fake / "version").write_text("2")
    (build.fake / "broken").touch()
    assert build() == (False, 5)
    (build.fake / "broken").unlink()
    (build.fake / "version").write_text("1")                       # the engine on disk is the older one, but its key is gone
    assert build() == (True, 7)


def test_a_host_compiler_of_nvcc_that_is_gone_is_left_out(build):
    (build.out / "tmk_circuit.h").write_text("// one")
    assert build(NVCC_CCBIN="/nowhere/g++-15") == (True, 2) and (build.fake / "ccbin").read_text() == "none\n"
    there = str(build.fake / "cxx")
    assert build(NVCC_CCBIN=there) == (True, 4) and (build.fake / "ccbin").read_text() == there + "\n"
