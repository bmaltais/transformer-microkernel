"""The work a definition can make a host do is bounded, for every function, operator and block of the language at the size limits of its values (text 8,192
characters, lists 1,000, a value of 20,000 values counted as a tree, a definition of 64 KB), hidden from the trial behind `now > 1750000000` so that the layer
stores it. One event, one frame, one `open` (a start, eight quiet reads each followed by its `ready`) and one `snapshot` are measured in the CPU time of the
thread that makes them, never the wall clock, so the test is the same on a busy machine. No lock is held for more than about 0.5 s of CPU, nor is more than
about 100 MB of memory taken. The rows run on a tenth of the fuel and of the CPU budget (the table must stay quick), and their limits are a tenth of the real
ones: a unit of fuel costs the same at any scale, so that is the bound at the real one; two rows run at full scale to show it. The bundled apps and a rich good
app use under a tenth of the budget."""
import gc
import json
import os
import re
import resource
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_desktop import World

from tmk import apps as A
from tmk import uiexpr as X

HIDDEN = "now > 1750000000"            # the trial's clock is 1,700,000,000: what is behind this is never run by it
LIMIT = 0.5                            # seconds of CPU one call may hold a lock for (an `open` is several calls: a start, its reads, a frame)
SCALE = 10
T, U = "a" * 8192, "a" * 8191 + "b"
BIG = {
    "t": T, "u": U, "tt": "needle", "l": list(range(1000)), "l2": list(range(1000)), "s": [f"item{i:03d}" for i in range(1000)],
    "rows": [[i, f"n{i}", i / 2] for i in range(300)], "rows2": [[i, f"n{i}", i / 2] for i in range(300)],
    "h": list(range(400)), "h2": list(range(400)), "nodes": [{"id": i, "label": "n", "depth": i % 17} for i in range(1000)],
    "d": {f"k{i}": i for i in range(2500)}, "x": 3.14159, "n": 7, "idx": list(range(200)), "img": "data:image/png;base64," + "A" * 8000,
}

# what the language is asked to do at the limits of its values: an expression of a number (a measure of what the call made when it makes a text or a list)
FUNCS = {
    "abs": "abs(-x)", "floor": "floor(x)", "ceil": "ceil(x)", "round": "round(x, 15)", "clamp": "clamp(x, 1, 2)", "int": "int(t)", "num": "num(t)",
    "min": "min(l)", "max": "max(l)", "sum": "sum(l)", "len": "len(t)", "str": "len(str(x))", "fmt": "len(fmt(x, 12))", "bytes": "len(bytes(n * 1e12))",
    "pct": "len(pct(x, 12))", "dur": "len(dur(n * 1e9))", "clock": "len(clock(1.7e9, '%A %B %d %Y %H:%M:%S %p'))", "upper": "len(upper(t))",
    "lower": "len(lower(t))", "strip": "len(strip(t))", "replace": "len(replace(t, 'aa', 'b'))", "split": "len(split(slice(t, 0, 1998), 'aa'))",
    "join": "len(join(l, ','))", "contains text": "contains(u, tt)", "contains list": "contains(l, -1)", "contains rows": "contains(rows, [5000, 'x', 1.5])",
    "startswith": "startswith(t, u)", "slice": "len(slice(t, 1, 8000))", "slice list": "len(slice(l, 1, 999))", "pad": "len(pad(t, 8192))",
    "pad left": "len(pad('x', -8192))", "push": "len(push(l, 1, 1000))", "push rows": "len(push(rows, [1, 'a', 2], 1000))", "col": "len(col(rows, 1))",
    "sort": "len(sort(rows, 1, True))", "filter": "len(filter(rows, 1, 'n99'))", "get": "get(d, 'k5', 0)", "keys": "len(keys(d))", "if_none": "if_none(None, 1)",
    "toggle out": "len(toggle(l, 999))", "toggle in": "len(toggle(slice(l, 0, 999), -1))", "toggle rows": "len(toggle(rows, [5000, 'x', 1.5]))",
    "find": "len(find(nodes, 'id', 999))", "find in rows": "len(find(rows, 1, 'n299'))", "find none": "len(find(rows, 2, 'zz') or [])",
}
OPS = {
    "+ text": "len(slice(t, 0, 4096) + slice(t, 0, 4096))", "+ list": "len(slice(l, 0, 500) + slice(l, 500, 1000))", "-": "x - n", "*": "x * n", "/": "x / n",
    "//": "x // n", "%": "x % n", "neg": "-x", "not": "not t", "== text": "t == u", "== list": "l == l2", "== rows": "rows == rows2",
    "== shared": "[[h, h], [h, h]] == [[h2, h2], [h2, h2]]", "!= shared": "[[h, h], [h, h]] != [[h2, h2], [h2, h2]]",
    "<": "t < u", "in text": "tt in u", "in list": "-1 in l", "in rows": "[5000, 'x', 1.5] in rows", "in dict": "'zz' in d", "not in": "-1 not in l",
    "and": "len(t and u and l)", "or": "len(None or None or t)", "if else": "1 if t else 2", "index": "l[999] + len(t[8000])", "key": "d['k5']", "attribute": "d.k5",
    "list": "len([l, l, l, l, l, l, l, l, l, l])", "shared list": "len([[l, l, l, l, l], [l, l, l, l, l], 1])",
}
BLOCKS = {          # one block at its limits, 32 times (the most a view holds): the values come from the state, the lists from the blocks themselves
    "text": {"type": "text", "text": "=t"},
    "display": {"type": "display", "text": "=t", "sub": "=u"},
    "table": {"type": "table", "columns": ["a", "b", "c"], "rows": "=rows", "on_row": {"on": "go"}},
    "chart": {"type": "chart", "kind": "line", "labels": "=s", "series": [{"name": "n", "values": "=l"}] * 8},
    "form": {"type": "form", "fields": [{"name": f"f{i}", "type": "select", "options": "=s", "value": "=t"} for i in range(32)], "submit": {"on": "go"}},
    "button": {"type": "button", "label": "=t", "on_click": {"on": "go"}},
    "image": {"type": "image", "src": "=img", "alt": "=t"},
    "meters": {"type": "meters", "items": {"each": "=idx", "item": {"label": "=s[i]", "value": "=i / 1000", "text": "=t"}}},
    "buttons": {"type": "buttons", "columns": 12, "items": {"each": "=idx", "item": {"label": "=s[i]", "on_click": {"on": "pick", "with": ["=s[i]"]}}}},
    "table of each": {"type": "table", "columns": ["a"], "rows": {"each": "=idx", "item": ["=t"]}},
    "table of ids": {"type": "table", "columns": ["a"], "rows": {"each": "=idx", "item": {"id": "=s[i]", "cells": ["=t"]}}, "selected": "=u",
                     "on_select": {"on": "pick", "with": ["=id"]}, "on_open": {"on": "pick", "with": ["=id"]}},
    "table of lists": {"type": "table", "columns": ["a"], "rows": {"each": "=idx", "item": "=l"}},
    "tree": {"type": "tree", "items": "=nodes", "selected": "=tt", "on_click": {"on": "pick", "with": ["=item.label"]}, "on_toggle": {"on": "pick", "with": ["=id"]}},
    "tree of each": {"type": "tree", "items": {"each": "=idx", "item": {"id": "=s[i]", "label": "=t", "depth": "=i % 17", "icon": "=u", "expanded": "=i % 2 == 0"}}, "selected": "=u"},
    "series of each": {"type": "chart", "kind": "line", "labels": "=s", "series": {"each": "=idx", "item": {"name": "n", "values": "=l", "labels": "=l", "rows": "=rows"}}},
}


def used(text):
    return {n for n in re.findall(r"[a-z][a-z0-9_]*", text) if n in BIG}


def fits(d):
    try:
        X.measure(d, 64 * 1024, depth=24)
    except X.ExprError:
        return False
    return True


def chain_of(expr):
    """`expr` added to itself as many times as one expression (500 characters, 40 deep) allows."""
    one = f"({expr})"
    for k in (30, 20, 12, 8, 5, 3, 2, 1):
        chain = "+".join([one] * k)
        if len(chain) + len(HIDDEN) + 20 > 500:
            continue
        try:
            X.evaluate("=" + chain, {**BIG, "now": 2e9}, X.Fuel(10 ** 9))
            return chain
        except X.ExprError:
            continue
    raise AssertionError(f"not even one {expr} is allowed")


def hostile(expr, most=20):
    """The definition of an app that does `expr` as often as an event, a frame and eight `ready` can, behind the clock, in `most` steps of a handler or as many as 64 KB
    hold (the rows of the table need no more than 20 to run out of what they may do, and a definition of 64 KB costs a trial 40 ms for each row)."""
    work = f"=({chain_of(expr)}) if {HIDDEN} else 0"
    st, reads = {n: BIG[n] for n in used(expr) | {"idx"}}, {f"r{i}": "" for i in range(1, 9)}
    for steps in range(most, 8, -1):
        d = {"title": "H", "state": {**st, **reads, "out": 0}, "keys": {"g": ["go"]},
             "on": {"go": {"do": [{"set": {"out": work}}] * steps},
                    "start": {"do": [{"run": "wc f", "into": f"r{i}"} for i in range(1, 9)] + [{"set": {"out": work}}] * (steps - 8)},
                    "ready": {"args": ["v"], "do": [{"set": {"out": work}}] * steps}},
             "view": [{"type": "table", "columns": ["a"], "rows": {"each": "=idx", "item": [work]}, "show": f"={HIDDEN}"}]}
        if fits(d):
            return d
    raise AssertionError("no definition of 64 KB holds this")


def of_blocks(block):
    """An app of the block, `show`n only behind the clock, as many times as 64 KB hold of the 32 that a view holds."""
    for k in range(32, 0, -1):
        d = {"title": "B", "state": {n: BIG[n] for n in used(json.dumps(block)) | {"idx"}} | {"out": 0}, "keys": {"g": ["go"]},
             "on": {"go": {"do": [{"set": {"out": 1}}]}, "pick": {"args": ["v"], "do": [{"set": {"out": 2}}]}}, "view": [{**block, "show": f"={HIDDEN}"}] * k}
        if fits(d):
            return d
    raise AssertionError("not even one block")


def cpu(fn):
    t0 = time.thread_time()
    fn()
    return time.thread_time() - t0


def of_requests(expr, most=20):
    """An app that asks from every place there is, with `expr` as the work of everything behind the clock: three `at: open` triggers, four `when` triggers (the
    condition is the work too), a timer whose handler makes eight requests at the limits of a message (five values of 8,192 characters, four files), and replies
    and failures whose `with` values are the work. As many steps for each handler as 64 KB hold."""
    work = f"=({chain_of(expr)}) if {HIDDEN} else 0"
    ask = {"ask": "{t}{t}{t}{t}{t}", "into": "o", "attach": ["=upper(slice(t, 0, 150))"] * 2 + ["/a/b"] * 2, "reply": {"on": "back", "with": [work, work]}, "failed": {"on": "oops", "with": [work, work]}}
    for steps in range(most, 0, -1):
        d = {"title": "R", "state": {n: BIG[n] for n in used(expr) | {"t"}} | {"out": 0, "o": ""}, "tick": 250, "keys": {"g": ["ask8"]},
             "on": {"work": {"do": [{"set": {"out": work}}] * steps}, "ask8": {"do": [ask] * 8},
                    "start": {"do": [{"set": {"out": work}}] * steps}, "tick": {"do": [{"set": {"out": work}}] * steps},
                    "back": {"args": ["text", "a", "b"], "do": [{"set": {"out": work}}] * steps}, "oops": {"args": ["why", "a", "b"], "do": [{"set": {"out": work}}] * steps}},
             "triggers": [{"at": "open", "on": "work"}] * 3 + [{"when": work, "on": "work"}] * 4 + [{"every": "5m", "on": "ask8"}],
             "view": [{"type": "text", "text": "=str(out)"}]}
        if fits(d):
            return d
    raise AssertionError("no definition of 64 KB holds this")


def calls_of(inst):
    """The CPU seconds of each call that a host makes on an app that asks: start, opened, a tick, a timer, a key that asks (it may run out of what it may do: that is
    the bound at work), and a reply and a failure of a request with values."""
    ask = A.Effect("request", "q", "o", inst.epoch, reply=("back", (1, 2)), failed=("oops", (1, 2)))
    return {"start": cpu(lambda: inst.start({})), "opened": cpu(inst.opened), "tick": cpu(lambda: inst.tick({})), "timer": cpu(lambda: inst.timer(7)),
            "key": cpu(lambda: inst.event(0, key="g")), "reply": cpu(lambda: inst.reply(ask, "x" * 8192, None)), "failure": cpu(lambda: inst.refused(ask, "no", None))}


@pytest.fixture
def desk(tmp_path):
    w = World(tmp_path)
    w.clock.now = 8e7                          # the desktop's clock is then past the gate: the hidden work is the work it does
    yield w
    w.ck.close()


@pytest.fixture
def scaled(monkeypatch):
    monkeypatch.setattr(X, "EVENT_FUEL", X.EVENT_FUEL // SCALE)
    monkeypatch.setattr(X, "CPU_SECONDS", X.CPU_SECONDS / SCALE)


def measure_row(w, defn):
    """The CPU seconds of an `open`, an event, a frame and a snapshot of an app that the layer (and so its trial) has let in. No collection of the garbage of
    the other tests of this process meanwhile: its cost follows the heap, not the app."""
    w.ui.put_app("h", defn, "user")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    gc.collect()
    gc.disable()
    try:
        got = {"open": cpu(lambda: w.desk.open("h"))}
        wid = next(iter(w.desk._wins))
        inst = w.desk._wins[wid].inst
        got["event"] = cpu(lambda: w.desk.event(wid, inst.frame()["rev"], key="g"))

        def frame():
            inst._dirty = True
            inst.frame()
        got["frame"] = cpu(frame)
        inst._dirty = True
        got["snapshot"] = cpu(w.desk.snapshot)
    finally:
        gc.enable()
    got["mb"] = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - peak) / 1024      # (kilobytes on Linux)
    assert inst.error is None or "too " in inst.error       # what it did was the work, or it ran out of what it may do: never a failure of another kind
    w.desk.close("all")
    return got


def check_row(got, scale):
    assert all(got[k] <= LIMIT / scale for k in ("event", "frame", "snapshot")) and got["open"] <= 2 * LIMIT / scale, got
    assert got["mb"] < 100, got


@pytest.mark.parametrize("name", [*FUNCS, *OPS])
def test_every_function_and_operator_at_the_limits_stays_in_its_bound(desk, scaled, name):
    check_row(measure_row(desk, hostile({**FUNCS, **OPS}[name])), SCALE)


@pytest.mark.parametrize("name", BLOCKS)
def test_every_block_at_the_limits_stays_in_its_bound(desk, scaled, name):
    defn = of_blocks(BLOCKS[name])
    check_row(measure_row(desk, defn), SCALE)


@pytest.mark.parametrize("name", ["sort", "filter", "col"])
def test_the_cpu_budget_alone_holds_the_bound_when_the_fuel_would_not(desk, monkeypatch, name):
    """No fuel to speak of: what is left is the clock of the thread, looked at every 256 units. Without it these rows take over a second for each call."""
    monkeypatch.setattr(X, "EVENT_FUEL", 10 ** 9)
    monkeypatch.setattr(X, "CPU_SECONDS", 0.05)
    got = measure_row(desk, hostile({**FUNCS, **OPS}[name]))
    assert got["frame"] < 0.05 + 0.1 and got["snapshot"] < 0.05 + 0.1 and got["event"] < 2 * 0.05 + 0.1 and got["open"] < 4 * 0.05 + 0.1, got      # the budget and a step
    assert got["frame"] > 0.04, got                  # (it was the clock that stopped it)


@pytest.mark.parametrize("name", ["upper", "push rows"])
def test_the_bound_at_full_scale(desk, name):
    check_row(measure_row(desk, hostile({**FUNCS, **OPS}[name], 50)), 1)


def test_a_definition_of_64_kb_is_checked_and_tried_in_a_bound(desk, monkeypatch):
    """What `validate_app` and `trial` do with the largest definition, for the apps that are loaded, and what a trial does with work that is not hidden."""
    defn = hostile(FUNCS["upper"], 50)
    assert len(json.dumps(defn)) > 40 * 1024
    assert cpu(lambda: A.validate_app(defn)) < 0.3 and A.trial(defn) == []
    monkeypatch.setattr(A, "TRIAL_SECONDS", 0.2)
    plain = json.loads(json.dumps(defn).replace(HIDDEN, "now > 0"))
    took = cpu(lambda: A.trial(plain))
    assert took < 0.2 + 0.25, took           # the limit and one step


def test_a_reload_of_an_open_hostile_window_and_a_source_bound_under_many_names_stay_in_their_bound(desk, scaled):
    defn = {**hostile(FUNCS["upper"], 50), "view": [{"type": "text", "text": "=t"}]}       # (a view that runs out of fuel is sent back, which is another test's business)
    desk.ui.put_app("h", defn, "user")
    wid = desk.desk.open("h")
    desk.ui.put_app("h", {**defn, "title": "H2"}, "user")
    assert cpu(desk.desk.sync) <= LIMIT / SCALE and desk.win(wid)["title"] == "H2"           # the window is carried into the new definition: the sync lock is held for that
    names = {f"d{i}": "tmk.stats" for i in range(300)}
    many = {"title": "D", "data": names, "tick": 250, "view": [{"type": "text", "text": "x"}]}
    inst = A.Instance("d", many, clock=lambda: 1.8e9)
    big = {"series": [{"t": i, "turn": i, "label": "x" * 20, "tokens": i, "seconds": 0.5, "kind": "local", "ok": True, "cancelled": False} for i in range(2000)]}
    assert cpu(lambda: inst.tick({n: big for n in names})) < X.CPU_SECONDS      # (a source's 20,000 values, under 300 names: once, not 300 times)


@pytest.mark.parametrize("name", ["calc", "security", "sysmon", "telemetry"])
def test_a_bundled_app_uses_under_a_tenth_of_the_budget(name):
    defn = A.bundled()[name]
    data = {n: A.SOURCES.get(s, "low\n") for n, s in A.bindings(defn).items()}      # (a file, bound by its path, reads as text)
    inst = A.Instance(name, defn, clock=lambda: 1.8e9)
    spent = cpu(lambda: (inst.start(data), inst.tick(data), inst.frame()))
    for act in A._actions(inst.frame(), defn):
        spent = max(spent, cpu(lambda act=act: (inst.event(inst.frame()["rev"], **act), inst.frame())))
    assert spent < X.CPU_SECONDS / 10, spent


def test_a_rich_good_app_uses_under_a_tenth_of_the_budget():
    """A dashboard of the kind a user writes: a clock, a table and a chart of a list that grows, a filter, a form, and one meter per core."""
    defn = {"title": "=\"Rich \" + str(n)", "state": {"n": 0, "hist": [], "q": "", "rows": [[i, f"name{i}", i * 1.5] for i in range(60)]}, "tick": 1000,
            "data": {"cpu": "host.cpu", "procs": "host.procs"},
            "on": {"tick": {"do": [{"set": {"n": "=n + 1", "hist": "=push(hist, if_none(cpu.total, 0), 60)"}}]},
                   "find": {"args": ["text"], "do": [{"set": {"q": "=text"}}]}},
            "view": [{"type": "display", "text": "=pct(cpu.total, 1)", "sub": "=clock(now)"},
                     {"type": "chart", "kind": "line", "labels": {"each": "=hist", "item": "=str(i)"}, "series": [{"name": "cpu", "values": "=hist"}]},
                     {"type": "table", "columns": ["id", "name", "v"], "rows": "=slice(filter(sort(rows, 2, True), 1, q), 0, 30)"},
                     {"type": "form", "fields": [{"name": "text", "type": "text"}], "submit": {"on": "find", "with": ["=text"]}},
                     {"type": "meters", "items": {"each": "=cpu.cores", "item": {"label": "=\"core \" + str(i)", "value": "=it / 100", "text": "=pct(it)"}}},
                     {"type": "table", "columns": ["pid", "name", "cpu", "rss"], "rows": "=if_none(procs, [])"}]}
    A.validate_app(defn)
    assert A.trial(defn) == []
    inst, data = A.Instance("rich", defn, clock=lambda: 1.8e9), {"cpu": A.SOURCES["host.cpu"], "procs": A.SOURCES["host.procs"]}
    inst.start(data)
    for _ in range(60):
        inst.tick(data)
    inst.frame()
    spent = cpu(lambda: (inst.tick(data), inst.frame()))
    assert not inst.frame()["error"] and spent < X.CPU_SECONDS / 10, (spent, inst.frame()["error"])


@pytest.mark.parametrize("name", ["upper", "push rows", "== rows"])
def test_requests_triggers_replies_and_conditions_at_the_limits_stay_in_their_bound(scaled, name):
    """One fuel pays for a handler and the triggers that follow it, so a call is bounded however many of them hold the work."""
    inst = A.Instance("r", of_requests({**FUNCS, **OPS}[name]), clock=lambda: 2e9)
    got = calls_of(inst)
    assert all(v <= LIMIT / SCALE for v in got.values()), got


def test_requests_triggers_replies_and_conditions_at_full_scale():
    got = calls_of(A.Instance("r", of_requests(FUNCS["upper"], 50), clock=lambda: 2e9))
    assert all(v <= LIMIT for v in got.values()), got


def test_the_trial_of_an_app_that_asks_everywhere_stays_in_its_bound():
    """What the trial does with the requests, replies, failures, triggers and timers of such an app, not hidden behind the clock: it answers in about its limit."""
    defn = json.loads(json.dumps(of_requests(FUNCS["upper"], 6)).replace(HIDDEN, "now > 0"))
    assert cpu(lambda: A.trial(defn)) < A.TRIAL_SECONDS + 0.5


def test_eight_requests_at_the_limits_of_a_message_take_a_fraction_of_the_budget():
    """The biggest request an app can make, eight times in one call: five values of 8,192 characters cut to 32,000 in all, four files, and the callbacks."""
    big = {"title": "M", "state": {"t": T, "o": ""}, "keys": {"g": ["go"]},
           "on": {"go": {"do": [{"ask": "{t}{t}{t}{t}{t}", "into": "o", "attach": ["/a/b", "/a/c", "='/a/' + slice(t, 0, 150)", "/a/d"], "reply": {"on": "back"}}] * 8}, "back": {"args": ["text"], "do": []}},
           "view": [{"type": "text", "text": "=o"}]}
    inst, asked = A.Instance("m", big), []
    spent = cpu(lambda: asked.extend(inst.event(0, key="g")))
    assert len(asked) == 8 and all(len(fx.text) == 32_000 and len(fx.attach) == 4 and len(fx.attach[2]) == 153 for fx in asked)
    assert spent < X.CPU_SECONDS / 10, spent
