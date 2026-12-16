"""The fixed workloads of the cost check, and their token counts.

Speed here is counted in generated tokens (about 5 per executed instruction), and a kernel's token count is the same on every run and machine.
A change that makes a command dearer shows up as a count, long before anyone times it. Another clang makes another kernel, so the record
names the clang it was made with and is compared only under that one. Each workload is one batch run of a script on the
real engine; the counts of the last accepted kernel are in bench/token_record.json. The EVENTS are the costs of the app lane: one event of an app (a
calc press, a todo add, a weather reply, the frame of calc, of a todo and of sysmon) on the lane kernel (build-out/lane), counted from the one `app` line it runs.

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


# The apps of the click workloads and of tests/test_app_speed_load.py (the bundled calc and the example weather are read from the repo)
STOPWATCH = {
    "title": "Stopwatch", "state": {"t": 0, "running": False, "laps": []},
    "on": {"toggle": {"do": [{"set": {"running": "=not running"}}]},
           "lap": {"do": [{"set": {"t": "=t + 1", "laps": "=slice([fmt(t, 0)] + laps, 0, 8)"}}]},
           "reset": {"do": [{"set": {"t": 0, "running": False, "laps": []}}]}},
    "view": [{"type": "display", "text": '=str(t) + " s"', "sub": '="running" if running else "stopped"'},
             {"type": "buttons", "items": [{"label": "Start", "on_click": {"on": "toggle"}}, {"label": "Lap", "on_click": {"on": "lap"}}, {"label": "Reset", "on_click": {"on": "reset"}}]},
             {"type": "table", "columns": ["Lap"], "rows": {"each": "=laps", "item": {"id": "=i", "cells": ["=it"]}}}]}

TODO = {
    "title": "Todo", "state": {"items": [], "n": 0},
    "on": {"add": {"args": ["text"], "do": [{"if": '=strip(text) != ""', "then": [{"set": {"items": '=slice([strip(text) + " #" + str(n)] + items, 0, 20)', "n": "=n + 1"}}]}]},
           "clear": {"do": [{"set": {"items": []}}]}},
    "view": [{"type": "display", "text": '=str(len(items)) + " items"'},
             {"type": "table", "columns": ["Item"], "rows": {"each": "=items", "item": {"id": "=i", "cells": ["=it"]}}},
             {"type": "form", "fields": [{"name": "text", "label": "New", "type": "text", "value": ""}], "submit_label": "Add", "submit": {"on": "add", "with": ["=text"]}},
             {"type": "buttons", "items": [{"label": "Clear", "on_click": {"on": "clear"}}]}]}

GEO = '{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}'
FORECAST = ('{"current":{"temperature_2m":14.2,"relative_humidity_2m":71,"weather_code":2,"wind_speed_10m":11.5},"daily":{"time":["2026-12-15","2026-12-16","2026-12-17","2026-12-18",'
            '"2026-12-19","2026-12-20","2026-12-21"],"weather_code":[3,61,2,0,1,45,95],"temperature_2m_max":[12.4,11,9.5,8,10,13,14],"temperature_2m_min":[6.1,7,3,1.5,2,5,8]}}')


def _press(inst, label, frame=None):
    frame = frame or inst.frame()
    for b in frame["blocks"]:
        for n, it in enumerate(b.get("items", [])):
            if it.get("label") == label:
                return inst.event(frame["rev"], block=b["id"], item=n)
    raise KeyError(label)


def _calc(label, before):
    def run(inst_of):
        from tmk.apps import bundled
        inst = inst_of("calc", bundled()["calc"])
        for b in before:
            _press(inst, b)
        frame = inst.frame()      # (drawn before: the frame is an event of its own, counted by the FRAMES below)
        return lambda: _press(inst, label, frame)
    return run


def _todo_add(inst_of):
    inst = inst_of("todo", TODO)
    frame = inst.frame()
    form = next(b["id"] for b in frame["blocks"] if b["type"] == "form")
    return lambda: inst.event(frame["rev"], block=form, values={"text": "buy milk"})


def _weather_reply(inst_of):
    from tmk.appspec import load
    from tmk.policy import DEV
    inst = inst_of("weather", load(os.path.join(ROOT, "examples", "apps", "weather"), DEV).definition)
    fetch = inst.opened()[0]
    forecast = inst.reply(fetch, GEO, 3)[0]      # (the place of the city: the forecast is fetched next)
    return lambda: inst.reply(forecast, FORECAST, 3)


def _frame_of(name, defn, data=None, ticks=0):
    """The frame of an app, drawn after `ticks` ticks over `data` (the setup events are not counted): the one `frame` event of the lane."""
    def run(inst_of):
        inst = inst_of(name, defn)
        if data is not None:
            inst.start(data)
        for _ in range(ticks):
            inst.tick(data or {})
        return inst.frame
    return run


def _sysmon_frame(inst_of):
    """The bundled sysmon over the sample sources (4 processes), after two ticks (the history charts hold two points). With 200 processes the frame is 16.5M tokens and a tick 7.3M (it was 35M and 23M before 7b speed): the data's 800 numbers are the cost."""
    from tmk.apps import SOURCES, bindings, bundled
    defn = bundled()["sysmon"]
    return _frame_of("sysmon", defn, {n: SOURCES[s] for n, s in bindings(defn).items()}, 2)(inst_of)


# name -> how to set it up: a function of `inst_of(name, definition)` that gives the event to measure. The tokens of that one event in the app lane (the lane kernel, build-out/lane)
EVENTS = {
    "click_calc_digit": _calc("7", []),
    "click_calc_equals": _calc("=", ["7", "+", "3"]),
    "click_todo_add": _todo_add,
    "reply_weather": _weather_reply,
    "frame_calc": lambda inst_of: _frame_of("calc", __import__("tmk.apps", fromlist=["bundled"]).bundled()["calc"])(inst_of),
    "frame_todo": lambda inst_of: _frame_of("todo", TODO)(inst_of),
    "frame_sysmon": _sysmon_frame,
}


def event_tokens(name):
    """Tokens the app lane generates for one event of an app (the weights of build-out/lane): the setup events run first and are not counted."""
    from tmk import applane
    from tmk.apps import KernelInstance

    applane.lane().up.wait(applane.START_WAIT)
    lane, counted = applane.lane(), []
    raw = lane.rt._raw

    def counting(sh, line):
        st = raw(sh, line)
        counted.append(st["generated_tokens"])
        return st
    lane.rt._raw = counting

    def inst_of(app, defn):
        inst = KernelInstance(app, defn, clock=lambda: 1_700_000_000.0)
        inst.start({})
        return inst
    try:
        event = EVENTS[name](inst_of)
        counted.clear()
        event()
    finally:
        lane.rt._raw = raw
    if len(counted) != 1:
        raise RuntimeError(f"event workload {name!r} ran {len(counted)} events in the lane, not 1")
    return counted[0]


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
    if name in EVENTS:
        return event_tokens(name)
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
    counts = {name: count_tokens(name) for name in (*WORKLOADS, *EVENTS)}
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
