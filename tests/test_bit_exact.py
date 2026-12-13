"""Bit-exact tests: baked transformer vs reference interpreter vs wasmtime."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.kernel import KERNEL_BIN, load_program, reference_trace, wasmtime_stdout  # noqa: E402
from tmk.runner import ENGINE, RS, plan_script, run_engine, run_script  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

SESSION = """uname
mkdir /tmp/lab
echo hello from weights > /tmp/lab/hi
echo second line >> /tmp/lab/hi
cat /tmp/lab/hi
ls /tmp/lab
cat /tmp/lab/hi | wc
rm /tmp/lab/hi
ls /tmp/lab
"""

EXPECTED = (
    "$ uname\ntmk-os 0.1 wasm32-transformer\n"
    "$ mkdir /tmp/lab\n"
    "$ echo hello from weights > /tmp/lab/hi\n"
    "$ echo second line >> /tmp/lab/hi\n"
    "$ cat /tmp/lab/hi\nhello from weights\nsecond line\n"
    "$ ls /tmp/lab\nhi\n"
    "$ cat /tmp/lab/hi | wc\n2 5 31\n"
    "$ rm /tmp/lab/hi\n"
    "$ ls /tmp/lab\n"
)

PARALLEL = """mkdir /tmp/p
echo alpha beta > /tmp/p/f
echo gamma >> /tmp/p/f
cat /tmp/p/f | wc &
grep gamma /tmp/p/f &
echo job-local > /tmp/p/g &
wait
ls /tmp/p
"""


@pytest.fixture(scope="module")
def prog():
    return load_program()


def test_session_bit_exact(prog):
    n_instr, ref, ref_out = reference_trace(prog, SESSION)
    res, _ = run_engine([SESSION])
    r = res[0]
    assert r["halted"]
    assert r["tokens"] == ref, "token trace differs from reference interpreter"
    assert r["stdout"] == ref_out == wasmtime_stdout(SESSION)
    assert r["stdout"].replace(RS, "") == EXPECTED


@pytest.mark.slow
def test_threads_bit_exact(prog):
    _, ref, _ = reference_trace(prog, SESSION)
    res, _ = run_engine([SESSION], threads=4)
    assert res[0]["tokens"] == ref


def test_parallel_jobs_bit_exact(prog):
    plan = plan_script(PARALLEL)
    assert len(plan.sessions) == 4  # parent + 3 jobs
    out, res, _, _ = run_script(PARALLEL, jobs=4, parallel=True)
    for s, r in zip(plan.sessions, res):
        _, ref, ref_out = reference_trace(prog, s)
        assert r["tokens"] == ref
        assert r["stdout"] == wasmtime_stdout(s)
    # job output is in script order; the job's write to /tmp/p/g is not visible to the parent (fork semantics)
    assert "2 3 17\n" in out and "gamma\n" in out
    assert out.endswith("$ ls /tmp/p\nf\n")
