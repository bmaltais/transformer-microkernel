"""The cost check: each fixed workload (bench/workloads.py) must cost within 1 % of the tokens on record (bench/token_record.json).

Speed here is counted in tokens and a count never varies, so a change that makes a command dearer is seen at once, wherever the
extra instructions come from (a compare that clang turned into a shift, the lowering of a divide, a longer loop). A workload that got
cheaper fails too: with a loose record, a later change of the same size would pass unseen. Both are answered by the same command, which
puts the new counts in the record and so in the diff of the change."""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bench"))
import workloads

from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE

UPDATE = "uv run python bench/workloads.py --update"


LANE = os.path.join(os.path.dirname(KERNEL_BIN), "lane", "microkernel.bin")


@pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
@pytest.mark.parametrize("name", [*workloads.WORKLOADS, *(pytest.param(n, marks=pytest.mark.skipif(not os.path.exists(LANE), reason="run ./build.sh first")) for n in workloads.EVENTS)])
def test_workload_costs_what_the_record_says(name):
    clang, record = workloads.load_record()
    if clang != workloads.clang_version():
        pytest.skip(f"the record was made with clang {clang}, this kernel with {workloads.clang_version()}: {UPDATE} on the old kernel first")
    problems = workloads.compare({name: workloads.count_tokens(name)}, record)
    assert not problems, f"{problems[0]}.\nIf the change was meant: {UPDATE}  (then look at scripts/hotspots.py for where the tokens went)"


def test_compare_names_the_workload_the_size_and_the_direction():
    record = {"a": 1000, "b": 1000, "c": 1000}
    counts = {"a": 1009, "b": 1011, "c": 989, "d": 5}
    assert workloads.compare(counts, record) == [
        "b: 1,011 tokens against 1,000 on record, 1.1% dearer",
        "c: 989 tokens against 1,000 on record, 1.1% cheaper",
        "d: no record yet (5 tokens)",
    ]
