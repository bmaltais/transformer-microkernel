"""The fixed workloads of the cost check, and their token counts.

Speed here is counted in generated tokens (about 5 per executed instruction), and a kernel's token count is the same on every run and machine.
A change that makes a command dearer shows up as a count, long before anyone times it. Another clang makes another kernel, so the record
names the clang it was made with and is compared only under that one. Each workload is one batch run of a script on the
real engine; the counts of the last accepted kernel are in bench/token_record.json.

  uv run python bench/workloads.py            # count every workload and compare with the record
  uv run python bench/workloads.py --update   # accept the counts as the new record (after a change you meant to make)

tests/test_token_record.py runs the same comparison; scripts/hotspots.py says where the tokens go."""
import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tmk.kernel import KERNEL_BIN, KERNEL_TXT
from tmk.runner import run_engine

RECORD = os.path.join(ROOT, "bench", "token_record.json")
TOOL_SOURCES = os.path.join(ROOT, "tests", "tc_tools")
MARGIN = 0.01   # a workload may differ from its record by this share before the check complains

# a 588 byte text file for the tools that read: one line, then 12 copies of it appended
MAKE_TEXT = ["echo The quick brown fox jumps over the lazy dog 1984 > /tmp/a"] + ["cat /tmp/a >> /tmp/b"] * 12
COMPILE_C = [
    "echo \"int f(int a) { int s = 0; while (a > 0) { s += a; a--; } return s; }\" > /tmp/p.c",
    "echo \"int p() { int i; for (i = 0; i < 9; i++) { puti(f(i)); putc(10); } return 0; }\" >> /tmp/p.c",
    "tc /tmp/p.c -n p -o /tmp/p.s", "tas /tmp/p.s", "post 7",
]

# name -> (lines of the script, Tiny C tools to grow first: tests/tc_tools/<name>.c)
WORKLOADS = {
    "shell": (["mkdir /tmp/x", "cd /tmp/x", *MAKE_TEXT, "ls /tmp", "cat /tmp/b", "grep fox /tmp/b", "wc /tmp/b", "tr o 0 < /tmp/a",
               "head -n 2 /tmp/b", "ps", "stat /tmp/b"], []),
    "compile": (COMPILE_C, []),
    "tools": ([*MAKE_TEXT, "csieve", "digits /tmp/b", "collatz 27", "sortn 5 3 9 -4 22 7 1"], ["csieve", "digits", "collatz", "sortn"]),
    "short": (["uname; echo ok"], []),
}


def script_of(name):
    """The script as the engine reads it. The one-line workload has no final newline: its count is the one the owner quotes."""
    lines = WORKLOADS[name][0]
    return "\n".join(lines) + ("\n" if len(lines) > 1 else "")


def read_source(tool):
    with open(os.path.join(TOOL_SOURCES, tool + ".c")) as f:
        return f.read()


@contextlib.contextmanager
def kernel_for(name):
    """(weights, program text) that run the workload: the built kernel, or a copy with the workload's tools spliced in (kept until the
    block ends)."""
    tools = WORKLOADS[name][1]
    if not tools:
        yield KERNEL_BIN, KERNEL_TXT
        return
    from tmk.runtime import Runtime

    with tempfile.TemporaryDirectory(prefix="tmk_workload_") as state, Runtime(state) as rt:
        edits = [("build", tool, read_source(tool), f"{tool} (cost check)") for tool in tools]
        built = rt.edit_tools(edits, by="user")
        if not built["ok"]:
            raise RuntimeError(f"growing the tools of {name!r}: {built['error']}")
        yield os.path.join(rt.live.out_dir, "microkernel.bin"), os.path.join(rt.live.out_dir, "microkernel.txt")


def engine_tokens(name, weights):
    """Tokens the real engine generates for the workload on these weights."""
    results, _ = run_engine([script_of(name)], model=weights, tokens=False)
    if results[0]["aborted"]:
        raise RuntimeError(f"workload {name!r} stopped: {results[0]['aborted']}")
    return results[0]["generated_tokens"]


def count_tokens(name):
    with kernel_for(name) as (weights, _):
        return engine_tokens(name, weights)


def clang_version():
    """'23.1.5': the clang that builds the kernel here."""
    from transformer_vm.compilation.compile_wasm import find_clang

    text = subprocess.run([find_clang(), "--version"], capture_output=True, text=True, check=True).stdout
    return re.search(r"version (\d+(?:\.\d+)*)", text).group(1)


def load_record():
    """(clang version, {workload: tokens}) of the last accepted kernel."""
    with open(RECORD) as f:
        record = json.load(f)
    return record["clang"], record["tokens"]


def compare(counts, record):
    """One line per workload that left its record by MARGIN or more, saying which, by how much, and what to do. [] when all are within."""
    problems = []
    for name, now in counts.items():
        was = record.get(name)
        if was is None:
            problems.append(f"{name}: no record yet ({now:,} tokens)")
            continue
        change = now / was - 1
        if abs(change) >= MARGIN:
            word = "dearer" if change > 0 else "cheaper"
            problems.append(f"{name}: {now:,} tokens against {was:,} on record, {abs(change):.1%} {word}")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--update", action="store_true", help="write the counts as the new record")
    args = ap.parse_args()
    counts = {name: count_tokens(name) for name in WORKLOADS}
    if args.update:
        with open(RECORD, "w") as f:
            json.dump({"clang": clang_version(), "tokens": counts}, f, indent=1)
            f.write("\n")
        print("record updated:", json.dumps(counts))
        return 0
    clang, record = load_record()
    if clang != clang_version():
        print(f"the record was made with clang {clang}, this is {clang_version()}: differences may come from the compiler")
    for name, now in counts.items():
        print(f"{name:8} {now:>10,} tokens  (record {record.get(name, 0):,})")
    problems = compare(counts, record)
    print("\n".join(problems) or "all within the margin")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
