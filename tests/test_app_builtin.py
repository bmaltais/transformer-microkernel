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

from tmk.kernel import (
    LANE_BIN,
    LANE_TXT,
    LANE_WASM,
    ksyms_path,
    session_input,
    wasmtime_stdout,
)
from tmk.runner import ENGINE

pytestmark = pytest.mark.skipif(not (os.path.exists(LANE_WASM) and os.path.exists(LANE_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def _status_at():
    with open(ksyms_path(LANE_TXT)) as f:
        return pyjson.load(f)["data"]["exit_status"][0]


def run(lines, files=None):
    """[(output, exit status)] for each typed line, the echo cut off. `files`: {path: bytes} the host holds."""
    host = TinyHost()
    for path, data in (files or {}).items():
        host.put(path, data if isinstance(data, bytes) else data.encode())
    serve, at, seen = reference_host(host, LANE_TXT), _status_at(), []

    def hook(mem, byte):
        if byte == 5:
            seen.append(struct.unpack("<i", bytes(mem[at:at + 4]))[0])
        serve(mem, byte)

    out = wasmtime_stdout("", LANE_WASM, input_stream=session_input(lines), host=hook)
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


# ---- the functions: the same table, the cases of the first python test that name one. `x` marks a case the python engine answers with a float.
FUNCS = [
    ("=str(0.1 + 0.2)", "0.3"), ("=str(3.0)", "3"), ("=str(-0.0)", "0"), ("=str(None)", ""), ("=str(True)", "true"), ("=str(12)", "12"),
    ("=round(2.567, 2)", D("2.57")), ("=round(2.5)", 3), ("=round(-2.5)", -3), ("=round(2.675, 2)", D("2.68")), ("=round(7)", 7), ("=round(z)", None),
    ("=floor(-1.5)", -2), ("=ceil(1.2)", 2), ("=floor(1.5)", 1), ("=ceil(-1.2)", -1), ("=abs(-4)", 4), ("=abs(-4.5)", D("4.5")), ("=int(3.9)", 3), ("=int(-3.9)", -3),
    ("=int('42')", 42), ("=int('x')", None), ("=num(' 3.5 ')", D("3.5")), ("=num('1e3')", 1000), ("=num('0x10')", None), ("=num(s)", None), ("=num(7)", 7), ("=num('')", None),
    ("=min(3, 1, 2)", 1), ("=max([3, 1, 2])", 3), ("=min(z, 4)", 4), ("=max([])", None), ("=sum(cores)", D("145.5")), ("=sum([])", 0), ("=sum(z)", 0), ("=min(1.5, 1)", 1),
    ("=clamp(1.5, 0, 1)", 1), ("=clamp(-3, 0, 1)", 0), ("=clamp(z, 0, 1)", None), ("=clamp(0.5, 0, 1)", D("0.5")), ("=len(s)", 2), ("=len(cores)", 3), ("=len(z)", 0), ("=len(d)", 2),
    ("=len('héé')", 3),
    ("=fmt(3.14159, 2)", "3.14"), ("=fmt(z, 2)", "-"), ("=fmt(5)", "5"), ("=fmt(2.5, 3)", "2.500"), ("=fmt('x')", "x"), ("=fmt(-0.126, 2)", "-0.13"), ("=fmt(1234.5, 0)", "1235"),
    ("=bytes(0)", "0 B"), ("=bytes(1023)", "1023 B"), ("=bytes(1536)", "1.5 KB"), ("=bytes(10 * 1024 * 1024)", "10 MB"), ("=bytes(-2048)", "-2.0 KB"), ("=bytes(z)", "-"),
    ("=bytes(1024)", "1.0 KB"), ("=bytes(5 * 1024 * 1024 * 1024 * 1024 * 1024)", "5120 TB"),
    ("=pct(37.5)", "38%"), ("=pct(37.5, 1)", "37.5%"), ("=pct(z)", "-"), ("=dur(5)", "5s"), ("=dur(65)", "1m 05s"), ("=dur(3725)", "1h 02m"),
    ("=dur(93784)", "1d 2h"), ("=dur(z)", "-"), ("=dur(-5)", "0s"), ("=dur(3600)", "1h 00m"),
    ("=upper(s)", "HI"), ("=lower('AB')", "ab"), ("=strip('  x ')", "x"), ("=replace('a-b-c', '-', '+')", "a+b+c"), ("=replace('aaa', 'a', 'bb')", "bbbbbb"), ("=replace('abc', 'x', 'y')", "abc"),
    ("=split('a,b,c', ',')", ["a", "b", "c"]), ("=split('a,,b', ',')", ["a", "", "b"]), ("=join(['a', 1, 2.5, None], '/')", "a/1/2.5/"), ("=join(['a', 'b'])", "ab"), ("=join([])", ""),
    ("=contains('hello', 'ell')", True), ("=contains(cores, 80)", True), ("=contains(z, 1)", False), ("=startswith('hello', 'he')", True), ("=startswith('hello', 'x')", False),
    ("=slice('hello', 1, 3)", "el"), ("=slice('hello', 2)", "llo"), ("=slice(cores, 0, 2)", [10, D("55.5")]), ("=slice(z, 0, 2)", None), ("=slice('hello', -3)", "llo"),
    ("=slice('hello', 0, -1)", "hell"), ("=slice('héllo', 1, 3)", "él"), ("=slice('abc', 5)", ""), ("=slice('abc', 2, 1)", ""), ("=slice(cores, -1)", [80]),
    ("=pad('ab', 4) + '|'", "ab  |"), ("=pad('ab', -4)", "  ab"), ("=pad(7, 3) + '|'", "7  |"), ("=pad('abcd', 2)", "abcd"), ("=pad('é', 3) + '|'", "é  |"),
    ("=push([1, 2], 3, 5)", [1, 2, 3]), ("=push([1, 2, 3], 4, 3)", [2, 3, 4]), ("=push(z, 1, 3)", [1]), ("=col(rows, 0)", [3, 1, 2, 9]),
    ("=col(rows, 1)", ["c", "a", "b", None]), ("=col(rows, 7)", [None] * 4), ("=col(objs, 'k')", [5, 1, None]), ("=col(rows, -1)", ["c", "a", "b", None]),
    ("=sort(rows, 0)", [[1, "a"], [2, "b"], [3, "c"], [9, None]]), ("=sort(rows, 0, True)", [[9, None], [3, "c"], [2, "b"], [1, "a"]]),
    ("=sort(rows, 1)", [[1, "a"], [2, "b"], [3, "c"], [9, None]]), ("=sort(rows, 1, True)", [[3, "c"], [2, "b"], [1, "a"], [9, None]]),
    ("=sort(objs, 'k')", [{"k": 1}, {"k": 5}, {}]), ("=filter(rows, 1, 'B')", [[2, "b"]]), ("=filter(rows, 1, '')", N["rows"]), ("=filter(rows, 0, '1')", [[1, "a"]]),
    ("=filter(z, 0, 'x')", []), ("=get(d, 'x')", 7), ("=get(d, 'q', 'dflt')", "dflt"), ("=get(cores, 1)", D("55.5")), ("=get(z, 'q', 3)", 3), ("=keys(d)", ["name", "x"]),
    ("=keys(z)", []), ("=if_none(z, 5)", 5), ("=if_none(0, 5)", 0),
    ("=toggle(['a', 'b'], 'c')", ["a", "b", "c"]), ("=toggle(['a', 'b', 'c'], 'b')", ["a", "c"]), ("=toggle(['a', 'b', 'a'], 'a')", ["b"]), ("=toggle(z, 'a')", ["a"]),
    ("=toggle([], 1)", [1]), ("=toggle([1], 1)", []), ("=toggle([1, 2], 1.0)", [2]), ("=toggle([[1, 2], [3]], [1, 2])", [[3]]), ("=toggle([[1, 2]], [1])", [[1, 2], [1]]),
    ("=toggle(['a'], z)", ["a"]), ("=toggle(z, z)", []), ("=toggle(['1'], 1)", ["1", 1]),
    ("=find(objs, 'k', 1)", {"k": 1}), ("=find(objs, 'k', 5)", {"k": 5}), ("=find(objs, 'k', 7)", None), ("=find(objs, 'k', '1')", None), ("=find(objs, 'nope', 1)", None),
    ("=find(rows, 1, 'b')", [2, "b"]), ("=find(rows, 0, 9)", [9, None]), ("=find(rows, 5, 1)", None), ("=find(rows, 'k', 1)", None), ("=find(objs, 0, 1)", None),
    ("=find(z, 'k', 1)", None), ("=find(objs, 'k', z)", None), ("=find(objs, z, 1)", None), ("=find([5, 'x', z, objs[0]], 'k', 5)", {"k": 5}),
    ("=find([[1, 2], [1, 3]], 0, 1)", [1, 2]), ("=find(objs, 'k', 1).k", 1), ("=find(objs, 'k', 7).k", None),
    ("=clock(1700000000)", "22:13:20"), ("=clock(1700000000, '%Y-%m-%d %a %b')", "2023-11-14 Tue Nov"), ("=clock(0, '%d/%m/%Y %a %%')", "01/01/1970 Thu %"),
    ("=clock(951782400, '%Y-%m-%d')", "2000-02-29"), ("=clock(z)", "-"), ("=clock(-86400, '%Y-%m-%d %a')", "1969-12-31 Wed"), ("=clock(1700000000.9)", "22:13:20"),
    # json: the scanner of the `json` command on a text
    ("=json('{\"a\": [1, {\"b\": \"x\"}]}', 'a.1.b')", "x"), ("=json('[1, 2.5, true, null]')", [1, D("2.5"), True, None]), ("=json('{\"a\": 1}', 'z')", None),
    ("=json(z)", None), ("=json('7') + 1", 8), ("=json('{\"a\": {\"b\": [3]}}', 'a').b[0]", 3),
]


@pytest.mark.parametrize("batch", [FUNCS[i:i + 40] for i in range(0, len(FUNCS), 40)])
def test_the_functions_compute_what_the_python_table_says(batch):
    got = values([src for src, _ in batch], N)
    for (src, want), g in zip(batch, got, strict=True):
        assert _same(g, _norm(want)), (src, g, want)


FUNC_DIFFS = [
    ("=str(1/3)", "0.333333333333333", "0.333333333"),                 # 15 significant digits for a float; a decimal keeps its 9 fraction digits
    ("=str(2 / 3 * 3)", "2", "1.999999998"),
    ("=num('1e3')", 1000.0, D("1000")),
    ("=fmt(2.675, 2)", "2.67", "2.68"),                                  # the binary float 2.675 is below the tie; the decimal is on it, and rounds half up
    ("=pct(2.5)", "2%", "3%"),                                           # python's format rounds half to even
]


@pytest.mark.parametrize("src, py, ours", FUNC_DIFFS)
def test_where_a_function_gives_another_text_than_python(src, py, ours):
    from tmk.uiexpr import evaluate
    got = evaluate(src, N)
    assert got == py or got == float(py)
    assert _same(values([src], N)[0], _norm(ours) if not isinstance(ours, str) else ours)


FUNC_ERRORS = [
    ("=len(5)", "len needs text or a list, not number"), ("=len()", "len takes 1 positional"), ("=push(1, 2)", "push takes 3 positional"), ("=round(1, 2, 3)", "round takes 1 to 2"),
    ("=max(1, 2, 3, 4, 5, 6, 7, 8, 9)", "max takes 1 to 8"), ("=sum(['a'])", "sum needs a number, not text"), ("=round(1.5, 99)", "0 to 15"), ("=fmt(1, 99)", "0 to 12"),
    ("=push([], 1, 0)", "1 to 1000"), ("=replace('a', '', 'b')", "something to look for"), ("=split('a', '')", "separator"), ("=pad('a', 99999)", "at most"),
    ("=bytes('x')", "bytes needs a number"), ("=sort(5, 0)", "needs a list"), ("=keys(5)", "needs an object"), ("=slice(5, 1)", "text or a list"),
    ("=toggle(5, 1)", "needs a list"), ("=toggle('ab', 'a')", "needs a list"), ("=find(5, 'k', 1)", "needs a list"), ("=find(objs, [1], 1)", "needs a number"),
    ("=find(rows, 1.5, 1)", "whole number"), ("=clock(0, '%c')", "clock takes a format"), ("=clock(0, '%n')", "clock takes a format"), ("=clock(1e15)", "number too large|seconds since 1970"),
    ("=clock(50000000000)", "seconds since 1970"), ("=clock(0, 5)", "clock takes a format"), ("=upper([])", "upper needs text or a number, not list"), ("=join([[1]])", "join needs text or a number"),
    ("=json('{')", "bad JSON at byte 1"), ("=json('[1]', 'a..b')", "json: a path"), ("=json(5)", "json needs text"), ("=int([])", "int needs a number"), ("=abs('x')", "abs needs a number, not text"),
    ("=fmt([])", "fmt needs a number"), ("=replace(s, 'x' * 2, 'y')", "cannot use \\*"),
]


@pytest.mark.parametrize("batch", [FUNC_ERRORS[i:i + 40] for i in range(0, len(FUNC_ERRORS), 40)])
def test_the_functions_refuse_what_they_cannot_use_and_say_so(batch):
    import re
    got = values([src for src, _ in batch], N)
    for (src, why), g in zip(batch, got, strict=True):
        assert isinstance(g, str) and re.search(why, g), (src, g, why)


# ---- bounds: what a hostile definition or state can only turn into an error, never a crash or a long wait
def test_nested_values_and_deep_expressions_fit_the_kernels_small_stack():
    deep = "(" * 38 + "1 + 2" + ")" * 38
    nest = "[" * 36 + "7" + "]" * 36
    state = {"j": pyjson.loads("[" * 60 + "1" + "]" * 60)}
    got = values([f"={deep}", f"={nest}", "=j", "=len(j)", "=" + "-" * 30 + "5", "=" + "not " * 30 + "a"], {**N, **state})
    assert got[0] == 3 and got[1] == pyjson.loads(nest) and _same(got[2], _norm(state["j"])) and got[3] == 1 and got[4] == 5 and got[5] is True


def test_text_and_list_growth_is_stopped_before_the_value_exists():
    s = "x" * (AP_TEXT // 2 + 1)
    got = values(["=s + s", "=join([s, s], '')", "=replace(s, 'x', 'xx')", "=pad(s, 99999)", "=len(s + 'y')", "=len(split(c, ','))", "=l + l", "=len(push(m, 1, 1000))", "=len(l + [1])"],
                 {"s": s, "c": "," * 1001, "l": list(range(AP_LIST // 2 + 1)), "m": list(range(1000))})
    for g in got[:4]:
        assert "at most 8192" in g, g
    assert got[4] == AP_TEXT // 2 + 2 and "at most 1000" in got[5] and "at most 1000" in got[6] and got[7] == 1000 and got[8] == AP_LIST // 2 + 2


AP_TEXT, AP_LIST = 8192, 1000


def test_a_value_that_holds_itself_twice_over_and_over_hits_the_count_of_values_at_once():
    steps = [{"set": {"a": [1]}}] + [{"set": {"a": "=[a, a]"}}] * 18
    files = ev_files({"h": {"do": steps}}, evs={0: event("h")})
    out, st = run(["app /e/0"], files)[0]
    assert st == 1 and "a value holds at most 20000 values" in out and "step 14 (set 'a')" in out, out


def test_a_text_literal_keeps_escapes_and_unicode_and_a_quote_inside_another():
    got = values(["='a\\nb'", "=\"it's\"", "='\\\\'", "='é' + 'ü'", "=len('日本語')", "='x\\q'"], N)
    assert got == ["a\nb", "it's", "\\", "éü", 3, "x\\q"]


def test_the_numbers_of_the_bounds_are_the_ones_of_the_spec():
    got = values(["=999999999999999999", "=999999999999999999 + 1", "=0.123456789", "=0.1234567891", "=999999999 * 999999999", "=999999999999 * 999999999999", "=-5 // 2", "=10000000000000 / 7",
                  "=9 / 2 * 2", "=2 * 0.000000001", "=0.000000001 * 0.1", "=str(123456789012345678)", "=str(1234567890123456.78)", "=str(0.000000123)"])
    assert got[0] == 999999999999999999 and "number too large" in got[1] and got[2] == D("0.123456789") and "number too large" in got[3] and got[4] == 999999998000000001
    assert "number too large" in got[5] and got[6] == -3 and got[7] == D("1428571428571.428571428") and got[8] == 9 and got[9] == D("0.000000002") and "number too large" in got[10]
    assert got[11] == "123456789012346000" and got[12] == "1234567890123460" and got[13] == "0.000000123"


# ---- the real engine (CPU lane): the lowering gives the same answers as wasmtime, and what an event costs in tokens
ENGINE_CASES = ["=1 + 2 * 3 - 0.5", "=-7 // 2", "=7 % -4", "=1 / 3", "=sort(rows, 0, True)[0][1]", "=round(2.675, 2)", "=clock(1700000000, '%Y-%m-%d %a')", "=len('abc') + 1",
                "=json('{\"a\": [1, 2]}', 'a.1') + 1", "=bytes(1536)", "=dur(3725)", "=join(split('a,b', ','), '+') + upper(s)", "=str(1234567890123456.78)", "=fmt(-0.126, 2)"]


def test_the_cpu_engine_gives_wasmtimes_answers_and_one_event_costs_tokens():
    import time

    from vfs_host import HostShell
    exprs = ENGINE_CASES
    handlers = {f"h{i}": {"do": [{"set": {"r": e}}]} for i, e in enumerate(exprs)}
    files = ev_files(handlers, N, None, {i: event(f"h{i}") for i in range(len(exprs))})
    want = [t[0] for t in run([f"app /e/{i}" for i in range(len(exprs))], files)]
    host = TinyHost()
    for path, data in files.items():
        host.put(path, data.encode() if isinstance(data, str) else data)
    sh = HostShell(host, model=LANE_BIN, program=LANE_TXT, extra_args=("--device", "cpu")).turn_on()
    got, costs = [], []
    for i in range(len(exprs)):
        t = time.perf_counter()
        r = sh.run(f"app /e/{i}")
        costs.append((r["generated_tokens"], round(time.perf_counter() - t, 3)))
        got.append(r["stdout"].split("\n", 1)[1] if r["stdout"].startswith("$ ") else r["stdout"])
    sh.close()
    print("app, tokens and seconds per event:", costs)
    assert [g.rstrip("\x1e") for g in got] == [w for w in want], (got, want)
    assert max(c for c, _ in costs) < 4_000_000, costs
