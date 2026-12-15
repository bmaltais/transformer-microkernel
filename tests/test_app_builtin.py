"""The `app` builtin (kernel/builtins/app.c): one event of one window of an app, in the kernel. The kernel runs here as the original wasm in wasmtime with a
TinyHost behind the files (tests/vfs_host.py) serving the `/app` tree, as tests/test_json_builtin.py does. The expression tables are test_uiexpr.py's, run through
the one door there is: a handler `{"do": [{"set": {"r": EXPR}}]}` and the line `=r JSON` it prints (`! WHY` when the event fails). The Python engine (tmk/uiexpr.py)
is the reference. Where a float shows in it and a decimal here, the case is in DIFFS with what each gives."""
import json as pyjson
import os
import struct
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_vfs_kernel import reference_host
from vfs_host import TinyHost

from tmk.kernel import KERNEL_BIN, KERNEL_WASM, ksyms_path, session_input, wasmtime_stdout
from tmk.runner import ENGINE

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_WASM) and os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def _status_at():
    with open(ksyms_path()) as f:
        return pyjson.load(f)["data"]["exit_status"][0]


def run(lines, files=None):
    """[(output, exit status)] for each typed line, the echo cut off. `files`: {path: bytes} the host holds."""
    host = TinyHost()
    for path, data in (files or {}).items():
        host.put(path, data if isinstance(data, bytes) else data.encode())
    serve, at, seen = reference_host(host), _status_at(), []

    def hook(mem, byte):
        if byte == 5:
            seen.append(struct.unpack("<i", bytes(mem[at:at + 4]))[0])
        serve(mem, byte)

    out = wasmtime_stdout("", input_stream=session_input(lines), host=hook)
    res, k, cur = [], 0, []
    for ch in out:
        if ch == "\x05":
            k += 1
        elif ch == "\x1e":
            res.append(["".join(cur), k])
            cur = []
        elif ch != "\x06":
            cur.append(ch)
    assert len(res) == len(lines)
    return [(o.split("\n", 1)[1] if o.startswith("$ ") else o, seen[k]) for o, k in res]


def event(handler, args=None, now="1700000000.5 0"):
    a = "" if args is None else " " + pyjson.dumps(args)
    return f"app t\ncall {handler}{a}\nnow {now}\nwhen \n"


def ev_files(steps_by_handler, state=None, data=None, evs=None):
    files = {}
    for name, v in (state or {}).items():
        files[f"/app/state/{name}"] = pyjson.dumps(v)
    for name, v in (data or {}).items():
        files[f"/app/data/{name}"] = pyjson.dumps(v)
    for h, d in steps_by_handler.items():
        files[f"/app/def/on/{h}"] = pyjson.dumps(d)
    for n, text in (evs or {}).items():
        files[f"/e/{n}"] = text
    return files


def evaluate_all(exprs, state=None, data=None, now="1700000000.5 0"):
    """[(JSON text of r or None, exit status, the line printed)] for each expression, each run as its own event of one session."""
    handlers = {f"h{i}": {"do": [{"set": {"r": e}}]} for i, e in enumerate(exprs)}
    files = ev_files(handlers, state, data, {i: event(f"h{i}", now=now) for i in range(len(exprs))})
    got = run([f"app /e/{i}" for i in range(len(exprs))], files)
    return got


def _norm(v):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, float, Decimal)):
        return Decimal(repr(v)) if isinstance(v, float) else Decimal(v)
    if isinstance(v, list):
        return [_norm(x) for x in v]
    return {k: _norm(x) for k, x in v.items()}


def _same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def values(exprs, state=None, data=None):
    """The value each expression gives, as Python (numbers as Decimal), or the `! ...` line of a failure."""
    out = []
    for text, st in evaluate_all(exprs, state, data):
        text = text.encode("latin-1").decode("utf-8", "replace")      # wasmtime's output is bytes read as latin-1
        if st == 0:
            assert text.startswith("=r "), text
            out.append(pyjson.loads(text[3:], parse_float=Decimal, parse_int=Decimal))
        else:
            assert st == 1 and text.startswith("! "), (text, st)
            out.append(text[2:].rstrip("\n"))
    return out


N = {"a": 3, "b": 4.5, "s": "hi", "z": None, "cores": [10, 55.5, 80], "d": {"x": 7, "name": "cpu"}, "rows": [[3, "c"], [1, "a"], [2, "b"], [9, None]],
     "t": True, "objs": [{"k": 5}, {"k": 1}, {}]}


def D(x):
    return Decimal(x)


# ---- values and operators: test_uiexpr.py's table (the part without functions). A number is a Decimal here; True is the one bool.
WHAT = [
    ("=1 + 2 * 3", 7), ("=(1 + 2) * 3", 9), ("=7 // 2", 3), ("=-7 // 2", -4), ("=7 % 4", 3), ("=1 / 4", D("0.25")), ("=-a", -3), ("=+a", 3), ("=not a", False),
    ("=a + b", D("7.5")), ("=s + s", "hihi"), ("=[1, 2] + [3]", [1, 2, 3]), ("=a < b", True), ("=1 < a < 5", True), ("=1 < a < 2", False), ("=a == 3", True),
    ("=s in 'this'", True), ("=3 in cores", False), ("=55.5 in cores", True), ("='x' in d", True), ("='x' not in d", False),
    ("=a and s", "hi"), ("=0 or s", "hi"), ("=z or 5", 5), ("=1 if a > 2 else 0", 1), ("=cores[0]", 10), ("=cores[-1]", 80), ("=cores[9]", None),
    ("=d.x", 7), ("=d['name']", "cpu"), ("=d.nope", None), ("=z.x", None), ("=z[3]", None), ("=s[0]", "h"), ("=d.x + d.x", 14),
    ("=True", True), ("=None", None), ("=[]", []), ("=[a, [b]]", [3, [D("4.5")]]), ("='='", "="),
    ("=z + 1", None), ("=a * z", None), ("=-z", None), ("=z < 1", False), ("=z > 1", False), ("=z == None", True), ("=z / 0", None),
    # more of the same, the edges the python table does not name
    ("=7 // -2", -4), ("=-7 % 4", 1), ("=7 % -4", -1), ("=-7 % -4", -3), ("=7.5 % 2", D("1.5")), ("=-7.5 // 2", -4), ("=1 / -4", D("-0.25")), ("=-1 / 3", D("-0.333333334")),
    ("=1 / 3", D("0.333333333")), ("=2 // 3", 0), ("=-2 // 3", -1), ("=-2 % 3", 1), ("=0 / 5", 0), ("=-0", 0), ("=0.5 + 0.5", 1), ("=1 - 1.5", D("-0.5")), ("=True + True", 2),
    ("=999999999999999999 + 0", 999999999999999999), ("=123456789.123456789 * 1", D("123456789.123456789")), ("=0.000000001 * 1000000000", 1),
    ("=1e3", 1000), ("=2.5e-2", D("0.025")), ("=.5 + 5.", D("5.5")), ("=1 == 1.0", True), ("=True == 1", True), ("=1 != 2", True), ("=[1, 'a'] == [1.0, 'a']", True),
    ("=d == d", True), ("='a' < 'b'", True), ("='b' <= 'a'", False), ("='é' > 'z'", True), ("=1 <= 1 >= 1", True), ("=s[-1]", "i"), ("='héllo'[1]", "é"), ("=s[5]", None),
    ("=a if z else s", "hi"), ("=z if z else 2", 2), ("=1 / a if a else 0", D("0.333333333")), ("=1 / 0 if z else 7", 7), ("=7 if a else 1 / 0", 7), ("=a or 1 / 0", 3),
    ("=z and 1 / 0", None), ("=1 < 2 and 3 < 2", False), ("=not z", True), ("=not not s", True), ("=not []", True), ("=0 == 0.0 == False", True), ("=a == 3 == 3", True),
    ("=3 > 2 > 3 > 1 / 0", False), ("= 1 +\n 2 ", 3), ("=(((1)))", 1), ("=[[], [[]]]", [[], [[]]]), ("=cores[1]", D("55.5")), ("=d['x'] + cores[0]", 17),
    ("=t == True", True), ("=t + 1", 2), ("=objs[0].k", 5), ("=objs[2].k", None), ("=rows[3][1]", None), ("=rows[0][1]", "c"),
]


@pytest.mark.parametrize("batch", [WHAT[i:i + 40] for i in range(0, len(WHAT), 40)])
def test_what_it_computes(batch):
    got = values([src for src, _ in batch], N)
    for (src, want), g in zip(batch, got, strict=True):
        assert _same(g, _norm(want)), (src, g, want)


# Where the python engine shows a float and the kernel a decimal: (source, python's value, the kernel's)
DIFFS = [
    ("=0.1 + 0.2", 0.30000000000000004, D("0.3")),                  # a binary float; decimals add exactly
    ("=2 / 3 * 3", 2.0, D("1.999999998")),                          # 9 fraction digits, the floor rule: 0.666666666 * 3
    ("=1.5 * 2", 3.0, D("3")),                                      # python shows 3.0; a decimal 3 is 3
    ("=1 / 3 * 3", 1.0, D("0.999999999")),
    ("=10 / 4", 2.5, D("2.5")),
]


@pytest.mark.parametrize("src, py, ours", DIFFS)
def test_where_a_float_and_a_decimal_differ(src, py, ours):
    from tmk.uiexpr import evaluate
    assert evaluate(src, N) == py
    assert _same(values([src], N)[0], ours)


ERRORS = [
    ("=1 / 0", "division by zero"), ("=1 // 0", "division by zero"), ("=1 % 0", "division by zero"), ("=s + 1", "cannot use \\+ on text and number"),
    ("=s - s", "cannot use -"), ("=cores * cores", "cannot use \\*"), ("=s < 1", "cannot compare text with number"), ("=s[s]", "index needs a number"),
    ("=a[0]", "cannot take an item of number"), ("=a.x", "cannot read .x of number"), ("=cores[1.5]", "whole number"), ("=1 in 5", "cannot use 'in'"),
    ("=1 in 'a'", "'in' on text needs a text"), ("=-s", "a sign needs a number, not text"), ("=[] + 1", "cannot use \\+ on list and number"), ("=2 ** 3", "\\*\\*"),
    ("=nope", "unknown name 'nope'"), ("=a + nope", "unknown name"), ("=max", "unknown name"), ("=_x", "starting with _"), ("=s._x", "starting with _"),
    ("=open('f')", "unknown function 'open'"),
    ("=a +", "not a valid expression"), ("=(", "not a valid expression"), ("=1 2", "not a valid expression"), ("=a = 1", "not a valid expression"), ("=lambda: 1", "not a valid expression"),
    ("=[x for x in cores]", "not a valid expression"), ("={x: 1}", "not a valid expression"), ("=(1, 2)", "not a valid expression"), ("=f'{a}'", "not a valid expression"),
    ("=cores[1:2]", "not a valid expression"), ("=a is None", "not a valid expression"), ("=~a", "not a valid expression"), ("=1j", "not a valid expression"),
    ("=a.upper()", "only a function name"), ("=1 if a", "not a valid expression"), ("=\"x", "not a valid expression"),
    ("=" + "(" * 60 + "1" + ")" * 60, "too long or too deeply nested"), ("=" + "-" * 450 + "1", "too long or too deeply nested"), ("=" + "not " * 120 + "a", "too long or too deeply"),
    ("=" + "1 " * 300, "at most 500"), ("=999999999999999999 + 999999999999999999", "number too large"), ("=1e30", "number too large"),
    ("=0.0000000001", "number too large"), ("=1000000000 * 1000000000 * 1000000000", "number too large"), ("=1 / 0.0000000001", "number too large"),
    ("=" + "9" * 400, "number too large"),
]


@pytest.mark.parametrize("batch", [ERRORS[i:i + 30] for i in range(0, len(ERRORS), 30)])
def test_what_it_refuses_says_why_and_the_failure_names_its_place(batch):
    import re
    got = values([src for src, _ in batch], N)
    for (src, why), g in zip(batch, got, strict=True):
        assert isinstance(g, str) and re.search(why, g), (src, g, why)
        assert g.startswith("handler h") and " step 1 (set 'r')" in g, g
