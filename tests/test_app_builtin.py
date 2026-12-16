"""The `app` builtin (kernel/builtins/app.c): one event of one window of an app, in the kernel. The kernel runs here as the original wasm in wasmtime with a
TinyHost behind the files (tests/vfs_host.py) serving the `/app` tree, as tests/test_json_builtin.py does. The expression tables run through
the one door there is: a handler `{"do": [{"set": {"r": EXPR}}]}` and the line `=r JSON` it prints (`! WHY` when the event fails). Numbers are decimal text, not floats (0.1 + 0.2 is 0.3
and 1.5 * 2 is 3): the cases that show it are in DIFFS and FUNC_DIFFS."""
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
    KERNEL_BIN,
    ksyms_path,
    session_input,
    wasmtime_stdout,
)
from tmk.runner import ENGINE

# the lane kernel (build-out/lane: the base plus builtins-lane.txt) has its weights, circuit and engine of its own
LANE = os.path.join(os.path.dirname(KERNEL_BIN), "lane")
LANE_WASM, LANE_TXT, LANE_BIN, LANE_ENGINE = (os.path.join(LANE, n) for n in ("microkernel.wasm", "microkernel.txt", "microkernel.bin", os.path.basename(ENGINE)))
pytestmark = pytest.mark.skipif(not (os.path.exists(LANE_WASM) and os.path.exists(LANE_BIN) and os.path.exists(LANE_ENGINE)), reason="run ./build.sh first")


def _status_at():
    with open(ksyms_path(LANE_TXT)) as f:
        return pyjson.load(f)["data"]["exit_status"][0]


def run(lines, files=None, host=None):
    """[(output, exit status)] for each typed line, the echo cut off. `files`: {path: bytes} the host holds (`host`: the TinyHost, to read what the lines wrote)."""
    host = host or TinyHost()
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


class Raw(str):
    """A number as the builtin wrote it."""


def _dump(v):
    if isinstance(v, Raw):
        return str(v)
    if isinstance(v, list):
        return "[" + ",".join(map(_dump, v)) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(f"{_dump(k)}:{_dump(x)}" for k, x in v.items()) + "}"
    return pyjson.dumps(v, ensure_ascii=False, separators=(",", ":"))


def lines(text):
    """The output of `app` (one JSON object; or the builtin's own error text) as the lines these cases were written for: `? WHY` for each failed trigger, `=VAR JSON`, `when BITS`, `title JSON`, `! WHY`."""
    text = text.strip()
    if not text.startswith("{"):
        return [text] if text else []
    obj = pyjson.loads(text, parse_float=Raw, parse_int=Raw)
    out = [f"? {w}" for w in obj.get("soft", [])] + [f"={k} {_dump(v)}" for k, v in obj.get("sets", {}).items()]
    out += [f"when {obj['when']}"] if "when" in obj else []
    out += [f"title {_dump(obj['title'])}"] if "title" in obj else []
    return out + ([f"! {obj['error']}"] if "error" in obj else [])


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
        [line] = lines(text)
        if st == 0:
            assert line.startswith("=r "), text
            out.append(pyjson.loads(line[3:], parse_float=Decimal, parse_int=Decimal))
        else:
            assert st == 1 and line.startswith("! "), (text, st)
            out.append(line[2:])
    return out


N = {"a": 3, "b": 4.5, "s": "hi", "z": None, "cores": [10, 55.5, 80], "d": {"x": 7, "name": "cpu"}, "rows": [[3, "c"], [1, "a"], [2, "b"], [9, None]],
     "t": True, "objs": [{"k": 5}, {"k": 1}, {}]}


def D(x):
    return Decimal(x)


# ---- values and operators (the part without functions). A number is a Decimal here; True is the one bool.
WHAT = [
    ("=1 + 2 * 3", 7), ("=(1 + 2) * 3", 9), ("=7 // 2", 3), ("=-7 // 2", -4), ("=7 % 4", 3), ("=1 / 4", D("0.25")), ("=-a", -3), ("=+a", 3), ("=not a", False),
    ("=a + b", D("7.5")), ("=s + s", "hihi"), ("=[1, 2] + [3]", [1, 2, 3]), ("=a < b", True), ("=1 < a < 5", True), ("=1 < a < 2", False), ("=a == 3", True),
    ("=s in 'this'", True), ("=3 in cores", False), ("=55.5 in cores", True), ("='x' in d", True), ("='x' not in d", False),
    ("=a and s", "hi"), ("=0 or s", "hi"), ("=z or 5", 5), ("=1 if a > 2 else 0", 1), ("=cores[0]", 10), ("=cores[-1]", 80), ("=cores[9]", None),
    ("=d.x", 7), ("=d['name']", "cpu"), ("=d.nope", None), ("=z.x", None), ("=z[3]", None), ("=s[0]", "h"), ("=d.x + d.x", 14),
    ("=True", True), ("=None", None), ("=[]", []), ("=[a, [b]]", [3, [D("4.5")]]), ("='='", "="),
    ("=z + 1", None), ("=a * z", None), ("=-z", None), ("=z < 1", False), ("=z > 1", False), ("=z == None", True), ("=z / 0", None),
    # more of the same, the edges the python table does not name
    ("=7 // -2", -4), ("=-7 % 4", 1), ("=7 % -4", -1), ("=-7 % -4", -3), ("=7.5 % 2", D("1.5")), ("=-7.5 // 2", -4), ("=1 / -4", D("-0.25")), ("=-1 / 3", D("-0.333333333")),
    ("=1 / 3", D("0.333333333")), ("=2 // 3", 0), ("=-2 // 3", -1), ("=-2 % 3", 1), ("=0 / 5", 0), ("=-0", 0), ("=0.5 + 0.5", 1), ("=1 - 1.5", D("-0.5")), ("=True + True", 2),
    ("=999999999999999999 + 0", 999999999999999999), ("=123456789.123456789 * 1", D("123456789.123456789")), ("=0.000000001 * 1000000000", 1),
    # a literal written in an expression past the range saturates, sign kept: a guard such as abs(x) > 1e99 compares as python's does for every number the kernel holds; a number that comes in (a page, a state file, num()) is never changed into another: it is null
    ("=1e99 > 5", True), ("=5 > 1e99", False), ("=-1e99 < -5", True), ("=abs(-1e99) > 1e99", False), ("=abs(-1e99) == 1e99", True), ("=1e99 > 999999999999999999", True),
    ("=-1e99 < -999999999999999999", True), ("=abs(999999999999999999) > 1e99", False), ("=1e30 == 1e99", True), ("=1e100000 > 1", True), ("=0e99", 0), ("=1e-99", 0),
    ("=" + "9" * 400 + " > 1", True), ("=num('1e99')", None), ("=num('1e99') > 5", False), ("=num('-1e99')", None), ("=num('999999999999999999')", 999999999999999999), ("=json('1e99')", None), ("=json('[1e99, 2]', '0')", None),
    ("=json('{\"a\": 12345678901234567890}', 'a')", None), ("=json('{\"a\": 12345678901234567890}', 'a') == None", True), ("=json('{\"a\": 1e-99}', 'a')", 0), ("=1e99 > 5 and 3 or 4", 3), ("=1e99 - 1e99", 0),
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


# What a decimal gives where a binary float would not: (source, the kernel's value)
DIFFS = [
    ("=0.1 + 0.2", D("0.3")),                  # a binary float is 0.30000000000000004; decimals add exactly
    ("=2 / 3 * 3", D("2.000000001")),          # 9 fraction digits, rounded half up: 0.666666667 * 3
    ("=1.5 * 2", D("3")),                      # not 3.0
    ("=1 / 3 * 3", D("0.999999999")),
    ("=10 / 4", D("2.5")),
]

# `/` rounds half up at the ninth fraction digit, by magnitude (a tie goes away from zero, a negative like a positive); `//` and `%` keep python's floor rule
DIVISION = [
    ("=2 / 3", D("0.666666667")), ("=-2 / 3", D("-0.666666667")), ("=5 / 9", D("0.555555556")), ("=-5 / 9", D("-0.555555556")), ("=1 / 8", D("0.125")),
    ("=1 / 3", D("0.333333333")), ("=-1 / 3", D("-0.333333333")), ("=1999999999 / 2000000000", 1), ("=2.999999999 / 3", 1), ("=-2.999999999 / 3", -1),   # (a rounding that carries into the whole part)
   
    ("=1 / 2000000000", D("0.000000001")), ("=1 / 4000000000", 0), ("=3 / 4000000000", D("0.000000001")),        # (a divisor over 10^8 takes the long division)
    ("=2 / 3000000000", D("0.000000001")), ("=1 / 3000000000", 0), ("=1.5 / 1000000000", D("0.000000002")), ("=-1.5 / 1000000000", D("-0.000000002")),
    ("=2 / 30000000", D("0.000000067")), ("=999999999999999999 / 1", 999999999999999999), ("=999999999999999999 / 3", D("333333333333333333")),
    ("=-2 // 3", -1), ("=2 // 3", 0), ("=-2 % 3", 1), ("=-7 // 2", -4), ("=7 % -4", -1),
]


def test_division_rounds_half_up_at_the_ninth_fraction_digit():
    got = values([src for src, _ in DIVISION])
    for (src, want), g in zip(DIVISION, got, strict=True):
        assert _same(g, _norm(want)), (src, g, want)


@pytest.mark.parametrize("src, ours", DIFFS)
def test_where_a_float_and_a_decimal_differ(src, ours):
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
    ("=" + "1 " * 300, "at most 500"), ("=999999999999999999 + 999999999999999999", "number too large"), ("=1e99 + 1e99", "number too large"), ("=-1e99 - 1", "number too large"),
    ("=1e99 * 2", "number too large"),
    ("=1000000000 * 1000000000 * 1000000000", "number too large"), ("=1 / 0.0000000001", "division by zero"),     # (a number is rounded to nine fraction digits: that one is 0)
    ("=" + "9" * 400 + " + 1", "number too large"),
]


@pytest.mark.parametrize("batch", [ERRORS[i:i + 30] for i in range(0, len(ERRORS), 30)])
def test_what_it_refuses_says_why_and_the_failure_names_its_place(batch):
    import re
    got = values([src for src, _ in batch], N)
    for (src, why), g in zip(batch, got, strict=True):
        assert isinstance(g, str) and re.search(why, g), (src, g, why)
        assert g.startswith("handler h") and " step 1 (set 'r')" in g, g


# ---- the functions. `x` marks a case where a float would answer differently.
FUNCS = [
    ("=str(0.1 + 0.2)", "0.3"), ("=str(3.0)", "3"), ("=str(-0.0)", "0"), ("=str(None)", ""), ("=str(True)", "true"), ("=str(12)", "12"),
    ("=round(2.567, 2)", D("2.57")), ("=round(2.5)", 3), ("=round(-2.5)", -3), ("=round(2.675, 2)", D("2.68")), ("=round(7)", 7), ("=round(z)", None),
    ("=floor(-1.5)", -2), ("=ceil(1.2)", 2), ("=floor(1.5)", 1), ("=ceil(-1.2)", -1), ("=abs(-4)", 4), ("=abs(-4.5)", D("4.5")), ("=int(3.9)", 3), ("=int(-3.9)", -3),
    ("=int('42')", 42), ("=int('x')", None), ("=num(' 3.5 ')", D("3.5")), ("=num('1e3')", 1000), ("=num('0x10')", None), ("=num(s)", None), ("=num(7)", 7), ("=num('')", None),
    ("=min(3, 1, 2)", 1), ("=max([3, 1, 2])", 3), ("=min(z, 4)", 4), ("=max([])", None), ("=sum(cores)", D("145.5")), ("=sum([])", 0), ("=sum(z)", 0), ("=min(1.5, 1)", 1),
    ("=clamp(1.5, 0, 1)", 1), ("=clamp(-3, 0, 1)", 0), ("=clamp(z, 0, 1)", None), ("=clamp(0.5, 0, 1)", D("0.5")), ("=len(s)", 2), ("=len(cores)", 3), ("=len(z)", 0), ("=len(d)", 2),
    ("=len('héé')", 3),
    ("=fmt(3.14159, 2)", "3.14"), ("=fmt(z, 2)", "-"), ("=fmt(5)", "5"), ("=fmt(2.5, 3)", "2.500"), ("=fmt('x')", "x"), ("=fmt(-0.126, 2)", "-0.13"), ("=fmt(1234.5, 0)", "1235"), ("=fmt(-1 / 2.000000004, 0)", "-0"), ("=fmt(-0.4, 0)", "-0"), ("=fmt(-0.001, 2)", "-0.00"),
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
    ("=str(1/3)", "0.333333333"),                 # a decimal keeps its 9 fraction digits
    ("=str(2 / 3 * 3)", "2.000000001"),
    ("=num('1e3')", D("1000")),
    ("=fmt(2.675, 2)", "2.68"),                   # the decimal is on the tie, and rounds half up
    ("=pct(2.5)", "3%"),
]


@pytest.mark.parametrize("src, ours", FUNC_DIFFS)
def test_where_a_function_gives_another_text_than_a_float_would(src, ours):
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
    assert got[0] == 999999999999999999 and "number too large" in got[1] and got[2] == D("0.123456789") and got[3] == D("0.123456789") and got[4] == 999999998000000001
    assert "number too large" in got[5] and got[6] == -3 and got[7] == D("1428571428571.428571429") and got[8] == 9 and got[9] == D("0.000000002") and got[10] == 0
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
    sh = HostShell(host, model=LANE_BIN, program=LANE_TXT, engine=LANE_ENGINE, extra_args=("--device", "cpu")).turn_on()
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


# ---- piece 3: the steps that ask the host (request lines in /sys/req, written only once the event has succeeded), resume, `when` triggers, title and check.
# The cases are tests/test_apps.py's, run through `app` instead of Instance._call, `resume`, `_whens` and `_exec`.
def go(on, state=None, data=None, triggers=None, title=None, ev="call h", when="", now="1700000000.5 0", extra=None, raw=None):
    """(the lines printed, exit status, the request lines written) of one event of an app. `on`: {handler: definition}. `extra`: more files (they win); `raw`: a list that gets the request lines as written."""
    files = {**ev_files(on, state, data), **(extra or {})}
    files["/app/ev"] = f"app t\n{ev}\nnow {now}\nwhen {when}\n"
    if triggers is not None:
        files["/app/def/triggers"] = pyjson.dumps(triggers)
    if title is not None:
        files["/app/def/title"] = pyjson.dumps(title)
    files["/sys/req"] = b""
    host = TinyHost()
    [(out, st)] = run(["app"], files, host)
    out = out.encode("latin-1").decode("utf-8", "replace").rstrip("\n")
    req = bytes(host.nodes[host.walk(b"/sys/req", 0)]["data"]).decode().split("\n")[:-1]
    if raw is not None:
        raw.extend(req)
    return lines(out), st, [(ln.split(" ", 1)[0], pyjson.loads(ln.split(" ", 1)[1])) for ln in req]


def one(steps, **kw):
    return go({"h": {"do": steps}}, **kw)


def test_a_visible_run_stops_the_handler_and_names_the_place_where_it_goes_on():
    on = {"all": {"args": ["w"], "do": [{"if": "=go", "then": [{"run": "wc {f}"}, {"run": "cat {f}", "into": "out"}], "else": [{"run": "no"}]},
                                        {"ask": "why {w}"}, {"open": "calc"}, {"close": True}]}}
    st = {"f": "a.txt", "out": "", "go": True}
    out, status, req = go(on, st, ev='call all ["now"]')
    assert (out, status) == ([], 0) and req == [("@run", {"tpl": "wc {f}", "slots": {"f": "a.txt"}, "then": ["all", "1t1~2", ["now"]]})]      # it stops: what is behind waits (the place, then ~ and the steps used)
    out, status, req = go(on, {**st, "go": False}, ev='resume all 1t1~2 ["now"]')           # (the `if` is not computed again: go is False now and the `then` goes on)
    assert (out, status) == ([], 0) and req == [("@run", {"tpl": "cat {f}", "slots": {"f": "a.txt"}, "into": "out"}), ("@ask", {"tpl": "why {w}", "slots": {"w": "now"}}),
                                                  ("@open", {"app": "calc"}), ("@close", {})]
    out, status, req = go(on, {**st, "go": False}, ev='call all ["w"]')
    assert req == [("@run", {"tpl": "no", "slots": {}, "then": ["all", "1e1~2", ["w"]]})]
    out, status, req = go(on, st, ev='resume all 1e1~2 ["w"]')                              # an else path goes on behind the `if` all the same
    assert req == [("@ask", {"tpl": "why {w}", "slots": {"w": "w"}}), ("@open", {"app": "calc"}), ("@close", {})]


def test_the_state_before_a_visible_run_stands_and_the_steps_behind_it_do_not_run():
    out, status, req = one([{"set": {"n": "=n + 1"}}, {"run": "rm x", "failed": {"on": "bad", "with": ["=n", "q"]}}, {"set": {"n": 99}}], state={"n": 1})
    assert (out, status) == (["=n 2"], 0)
    assert req == [("@run", {"tpl": "rm x", "slots": {}, "failed": ["bad", [2, "q"]], "then": ["h", "2~2", []]})]
    out, status, req = one([{"run": "rm x"}], ev="resume h 1~1")                         # nothing is behind the line: nothing happens
    assert (out, status, req) == ([], 0, [])


def test_continuations_go_through_nested_ifs_and_on_with_the_steps_after_each():
    steps = [{"set": {"log": "=log + 'a'"}},
             {"if": "=1", "then": [{"set": {"log": "=log + 'b'"}}, {"if": "=1", "then": [{"run": "x"}, {"set": {"log": "=log + 'c'"}}], "else": []}, {"set": {"log": "=log + 'd'"}}]},
             {"set": {"log": "=log + 'e'"}}]
    out, status, req = one(steps, state={"log": ""})
    assert out == ['=log "ab"'] and req[0][1]["then"] == ["h", "2t2t1~5", []]
    out, status, req = one(steps, state={"log": "ab"}, ev="resume h 2t2t1~5")
    assert (out, status, req) == (['=log "abcde"'], 0, [])
    out, status, req = one(steps, state={"log": "ab"}, ev="resume h 2t2t9~5")             # (a place past the end of a list: the last steps of the others still run, then it says)
    assert status == 1 and "not in the handler" in out[0]


def test_every_kind_of_step_makes_its_request_and_a_quiet_read_does_not_stop():
    out, status, req = one([{"run": "cat {f}", "into": "o"}, {"run": "ls", "into": "p"}, {"open": "calc"}, {"ask": "visible {f}"}, {"close": True}], state={"f": "a b", "o": "", "p": ""})
    assert (out, status) == ([], 0)
    assert req == [("@run", {"tpl": "cat {f}", "slots": {"f": "a b"}, "into": "o"}), ("@run", {"tpl": "ls", "slots": {}, "into": "p"}), ("@open", {"app": "calc"}),
                   ("@ask", {"tpl": "visible {f}", "slots": {"f": "a b"}}), ("@close", {})]
    out, status, req = one([{"run": "x {n} {n} {t} {z}"}], state={"n": 3, "t": True, "z": None})
    assert req[0][1]["slots"] == {"n": 3, "t": True, "z": None}                          # each name once, with its value as it is: the host puts them in (ui_schema.resolve_callback)
    for step, why in (({"run": "ls {zzz}"}, "missing value for {zzz}"), ({"run": "ls {l}"}, "missing value for {l}"), ({"ask": "hi {zzz}"}, "missing value for {zzz}")):
        out, status, req = one([{"set": {"n": 7}}, step], state={"l": [1], "n": 0})
        assert status == 1 and why in out[0] and "handler h step 2" in out[0] and req == []          # all or none: the set before it is not printed either
    out, status, req = one([{"run": "ls", "into": "o"}, {"set": {"n": "=1 / 0 / 0"}}], state={"n": 0, "o": ""})
    assert status == 1 and req == [] and out == ["! handler h step 2 (set 'n'): division by zero; the expression is 1 / 0 / 0"]


def test_a_request_to_a_brain_may_name_a_role():
    out, status, req = one([{"ask": "q", "into": "o", "role": "review"}, {"ask": "p", "reply": {"on": "back"}}], state={"o": ""})
    assert (out, status) == ([], 0) and req == [("@ask", {"text": "q", "into": "o", "role": "review"}), ("@ask", {"text": "p", "reply": ["back", []]})]


def test_a_request_to_a_brain_has_its_text_its_variable_its_handlers_and_its_files():
    steps = [{"ask": "q {a}\nline é {b}", "into": "seen", "reply": {"on": "back", "with": ["=a + 1", "lit"]}, "failed": {"on": "bad"}, "attach": ["/x/f", "='/y/' + b"]}]
    out, status, req = one(steps, state={"a": 1, "b": "é", "seen": ""})
    assert (out, status) == ([], 0)
    assert req == [("@ask", {"text": "q 1\nline é é", "into": "seen", "reply": ["back", [2, "lit"]], "failed": ["bad", []], "attach": ["/x/f", "/y/é"]})]
    out, status, req = one([{"ask": "='say ' + b", "reply": {"on": "back"}}], state={"b": "x"})
    assert req == [("@ask", {"text": "say x", "reply": ["back", []]})]
    out, status, req = one([{"ask": "{a}", "into": "o"}, {"ask": "{a}{a}", "into": "o"}], state={"a": "x" * 8200, "o": ""})      # a value is cut to 8192 characters, and 32,000 are the most of all
    assert [len(r[1]["text"]) for r in req] == [8192, 16384]
    out, status, req = one([{"ask": "{a}{a}{a}{a}{a}", "into": "o"}], state={"a": "é" * 7000, "o": ""})      # (characters, not bytes)
    assert len(req[0][1]["text"]) == 32000 and req[0][1]["text"].endswith("é")
    for step, why in (({"ask": "q", "into": "o", "attach": ["x"]}, "attach needs full paths"), ({"ask": "q", "into": "o", "attach": ["=5"]}, "attach needs full paths"),
                      ({"ask": "{l}", "into": "o"}, "{l} needs text or a number, not list"), ({"ask": "{nope}", "into": "o"}, "missing value for {nope}"),
                      ({"ask": "=l", "into": "o"}, "the message needs text or a number, not list")):
        out, status, req = one([step], state={"l": [1], "o": ""})
        assert status == 1 and why in out[0] and req == [], (step, out)


def test_fetch_asks_for_a_url_into_a_variable_or_for_a_reply():
    out, status, req = one([{"fetch": "http://h/x?q={q}", "into": "body"}, {"fetch": "='http://h/' + q", "reply": {"on": "got", "with": ["=q"]}, "failed": {"on": "bad", "with": [1]}}],
                           state={"q": "a", "body": ""})
    assert (out, status) == ([], 0)
    assert req == [("@fetch", {"url": "http://h/x?q={q}", "into": "body"}), ("@fetch", {"url": "http://h/a", "reply": ["got", ["a"]], "failed": ["bad", [1]]})]      # (a literal url is as written: no slots)
    out, status, req = one([{"fetch": "=1 / 0"}])
    assert status == 1 and "handler h step 1 (fetch)" in out[0] and "division by zero" in out[0] and req == []


def test_an_event_makes_at_most_8_effects_and_50_steps_and_fails_whole():
    out, status, req = one([{"set": {"n": 1}}, *[{"open": "calc"}] * 8], state={"n": 0})
    assert status == 0 and len(req) == 8 and out == ["=n 1"]
    out, status, req = one([{"set": {"n": 1}}, *[{"open": "calc"}] * 9], state={"n": 0})
    assert (status, req) == (1, []) and out == ["! handler h step 10 (open): an event has at most 8 effects"]
    out, status, req = one([{"set": {"n": "=n + 1"}}] * 50, state={"n": 0})
    assert (status, out) == (0, ["=n 50"])
    out, status, req = one([{"set": {"n": "=n + 1"}}] * 51, state={"n": 0})
    assert status == 1 and out == ["! handler h step 51 (?): an event runs at most 50 steps"] and req == []
    deep = {"set": {"n": 7}}
    for _ in range(5):
        deep = {"if": "=1", "then": [deep]}
    assert one([deep], state={"n": 0})[:2] == (["=n 7"], 0)
    assert "nested at most 5" in one([{"if": "=1", "then": [deep]}], state={"n": 0})[0][0]


def test_a_handler_that_is_not_there_does_nothing_and_a_wrong_count_of_values_fails():
    assert one([], ev="call nope") == ([], 0, [])
    out, status, _ = go({"h": {"args": ["a", "b"], "do": []}}, ev="call h [1]")
    assert (out, status) == (["! h takes 2 values"], 1)


def test_the_values_of_a_handler_hide_the_state_for_its_steps_and_a_set_of_one_is_a_set_of_the_variable():
    out, status, _ = go({"h": {"args": ["a"], "do": [{"set": {"b": "=a + 1"}}, {"set": {"a": "=a * 10"}}, {"set": {"c": "=a"}}]}}, {"a": 5, "b": 0, "c": 0}, ev="call h [2]")
    assert (out, status) == (["=b 3", "=a 20", "=c 20"], 0)


# ---- when: a trigger that went from false to true runs its handler in the same event
def triggered(*triggers, on=None):
    return {"on": {"hit": {"args": ["k"], "do": [{"set": {"hits": "=hits + k"}}]}, "tick": {"do": [{"set": {"n": "=n + 1"}}]}, "boom": {"do": [{"set": {"hits": 500}}, {"set": {"n": "=1 / 0"}}]},
                   **(on or {})}, "state": {"n": 1, "hits": 0}, "triggers": list(triggers)}


def fire(d, bits="", ev="call tick", state=None):
    return go(d["on"], {**d["state"], **(state or {})}, triggers=d["triggers"], ev=ev, when=bits)


def test_a_when_trigger_runs_in_the_event_each_time_its_expression_goes_from_false_to_true():
    d = triggered({"when": "=n >= 2", "on": "hit", "with": [1]})
    out, status, _ = fire(d)                                                                  # n is 2 after the tick: false before, true now
    assert (out, status) == (["=n 2", "=hits 1", "when 1"], 0)
    out, _, _ = fire(d, "1", state={"n": 2})                                                    # it stays true: it does not fire again
    assert out == ["=n 3", "when 1"]
    out, _, _ = fire(d, "0", state={"n": 0, "hits": 4})                                         # false after the event: nothing, the bit is 0
    assert out == ["=n 1", "when 0"]
    out, _, _ = fire(d, "", state={"n": 5})                                                     # (no bits is all false: a new window or one reset)
    assert out == ["=n 6", "=hits 1", "when 1"]
    out, _, _ = fire(d, "1", ev="call nope", state={"n": 0})                                    # a call of no handler still looks at the triggers
    assert out == ["when 0"]


def test_a_when_that_cannot_be_computed_counts_as_false_and_shows_nothing():
    d = triggered({"when": "=1 / zero > 0", "on": "hit", "with": [1]}, {"when": "=1 / (n - 1) > 0", "on": "hit", "with": [1]}, {"at": "open", "on": "hit", "with": [1]})
    out, status, _ = fire(d, state={"n": 0})                                                    # (n is 1 after the tick: n - 1 is 0)
    assert (out, status) == (["=n 1", "when 000"], 0)
    out, _, _ = fire(d, state={"n": 1})
    assert out == ["=n 2", "=hits 1", "when 010"]


def test_the_conditions_are_all_looked_at_once_and_a_trigger_that_changes_one_waits_for_the_next_event():
    d = {"on": {"pa": {"do": [{"set": {"b": True, "log": "=log + 'a'"}}]}, "pb": {"do": [{"set": {"log": "=log + 'b'"}}]}, "flip": {"do": [{"set": {"a": True}}]}},
         "state": {"a": False, "b": False, "log": ""}, "triggers": [{"when": "=a", "on": "pa"}, {"when": "=b", "on": "pb"}]}
    out, _, _ = fire(d, ev="call flip")
    assert out == ["=a true", "=b true", '=log "a"', "when 10"]
    out, _, _ = fire(d, bits="10", ev="call nope", state={"a": True, "b": True, "log": "a"})
    assert out == ['=log "ab"', "when 11"]


def test_a_trigger_whose_handler_makes_its_own_when_false_leaves_its_bit_off():
    d = {"on": {"tick": {"do": [{"set": {"a": True}}]}, "h": {"do": [{"set": {"a": False, "hits": "=hits + 1"}}]}},
         "state": {"a": False, "hits": 0}, "triggers": [{"when": "=a", "on": "h"}]}
    out, _, _ = fire(d)                                                                       # it rose and ran, and its own handler put it out again: the bit says false
    assert out == ["=a false", "=hits 1", "when 0"]
    out, _, _ = fire(d, "0", state={"hits": 1})                                                  # so the next time it is true, it rises again
    assert out == ["=a false", "=hits 2", "when 0"]


def test_the_effects_of_triggers_count_in_the_cap_of_the_event_and_a_failed_trigger_takes_back_only_its_own_work():
    ask = {"ask": "q", "into": "seen"}
    many = {"do": [{"set": {"hits": 50}}, *[ask] * 8]}
    d = triggered({"when": "=n >= 2", "on": "many"}, {"when": "=n >= 2", "on": "one"}, {"when": "=n >= 2", "on": "hit", "with": [1]},
                  on={"many": many, "one": {"do": [ask]}, "tick": {"do": [{"set": {"n": "=n + 1"}}, ask]}})
    out, status, req = fire(d, state={"seen": ""})
    assert status == 0 and req == [("@ask", {"text": "q", "into": "seen"}), ("@ask", {"text": "q", "into": "seen", "trigger": True})]                  # the tick's, and the second trigger's: the first one's 8 do not fit, and none of its work stands
    assert out[0].startswith("? handler many step 9 (ask)") and "at most 8 effects" in out[0] and out[1:] == ["=n 2", "=hits 1", "when 111"]
    d = triggered({"at": "open", "on": "boom"}, {"when": "=n >= 2", "on": "boom"}, {"when": "=n >= 2", "on": "hit", "with": [3]})
    out, status, req = fire(d)
    assert status == 0 and out[0].startswith("? handler boom step 2 (set 'n'): division by zero") and out[1:] == ["=n 2", "=hits 3", "when 011"]
    d = triggered({"when": "=n >= 2", "on": "hit", "with": ["=1 / 0"]}, {"when": "=n >= 2", "on": "hit", "with": [2]})
    out, status, req = fire(d)
    assert out == ["? the `with` of the trigger for hit: division by zero", "=n 2", "=hits 2", "when 11"]


def test_a_trigger_sees_what_the_handler_set_and_a_failed_event_runs_none():
    d = triggered({"when": "=hits == 7", "on": "hit", "with": [1]}, on={"seven": {"do": [{"set": {"hits": 7}}]}, "bad": {"do": [{"set": {"hits": 7}}, {"set": {"n": "=1 / 0"}}]}})
    out, status, _ = fire(d, ev="call seven")
    assert out == ["=hits 8", "when 0"]                                                       # (the trigger's handler made its own condition false: its bit is off, not left on)
    out, status, _ = fire(d, ev="call bad")
    assert status == 1 and out[0].startswith("! handler bad step 2") and len(out) == 1


# ---- title and check
def test_the_title_is_text_or_an_expression_of_the_state():
    assert go({}, {"n": 3}, title="=upper('n=' + str(n))", ev="title") == (['title "N=3"'], 0, [])
    assert go({}, title="Tally", ev="title") == (['title "Tally"'], 0, [])
    out, status, _ = go({}, {"n": 0}, title="=1 / n", ev="title")
    assert status == 1 and out[0].startswith("! title: division by zero")


def check(groups):
    """The `check` event for [[names, [expression, ...]], ...]: (the lines printed, exit status)."""
    files = {"/app/ev": "app t\ncheck\nnow 1 0\nwhen \n", "/app/check": pyjson.dumps(groups)}
    [(out, st)] = run(["app"], files)
    return "\n".join(lines(out)), st


def test_check_reads_expressions_and_the_names_they_use_and_computes_nothing():
    assert check([[["a", "b"], ["=a + b * now"]], [["a"], ["len(a) if a else 1 / 0"]], [[], ["='x'"]]]) == ("", 0)       # (a division by zero is not computed)
    assert check([[["a", "b"], ["=a", "=a + c"]]]) == ("! 1: unknown name 'c'", 1)
    assert check([[["a"], ["=a"]], [["b"], ["=b", "=a"]]]) == ("! 2: unknown name 'a'", 1)       # (the number counts every expression of every group)
    assert check([[["a"], ["=1 +"]]]) == ("! 0: this is not a valid expression", 1)
    assert check([[[], ["=nope(1)"]]]) == ("! 0: unknown function 'nope'", 1)
    assert check([[["a"], ["=len(a, a)"]]])[0].startswith("! 0: len takes 1 positional arguments")
    assert check([[["c"], ["=a +", "=b"]]])[0].startswith("! 0:") and check([[[], ["=x" * 300]]])[0] == "! 0: an expression is at most 500 characters"
    assert check([["a", ["=a"]]])[0].startswith("! ") and check([[[], [1]]])[0].startswith("! ")      # (a shape that is not [names, expressions])
    big = [[[f"v{i}" for i in range(60)], [f"=v{i % 60} + v{(i * 7) % 60} + now" for i in range(300)]]]
    assert check(big) == ("", 0) and check([[big[0][0], big[0][1] + ["=v60"]]]) == ("! 300: unknown name 'v60'", 1)       # (the names are told once: 300 expressions over 60 names are one event)


def test_it_runs_in_the_app_engine_only():
    [(out, st)] = run(["app"], {})
    assert st == 2 and "app: runs in the app engine only" in out


def test_the_cpu_engine_gives_the_same_requests_and_what_a_click_with_requests_and_a_trigger_costs():
    import time

    from vfs_host import HostShell
    on = {"all": {"args": ["w"], "do": [{"set": {"n": "=n + 1"}}, {"if": "=n > 1", "then": [{"run": "wc {f}"}, {"set": {"n": 0}}], "else": [{"ask": "q {f}", "into": "o"}, {"open": "calc"}]}]},
          "hit": {"args": ["k"], "do": [{"set": {"hits": "=hits + k"}}, {"fetch": "http://h/{f}", "into": "o"}]}}
    state = {"n": 1, "f": "a.txt", "o": "", "hits": 0}
    trig = [{"when": "=n > 1", "on": "hit", "with": [1]}]
    cases = [("call all [\"x\"]", ""), ("resume all 2t1~2 [\"x\"]", "0")]
    want = [go(on, state, triggers=trig, ev=ev, when=bits) for ev, bits in cases]
    files = ev_files(on, state, None, {i: f"app t\n{ev}\nnow 1700000000.5 0\nwhen {bits}\n" for i, (ev, bits) in enumerate(cases)})
    files["/app/def/triggers"] = pyjson.dumps(trig)
    host = TinyHost()
    for path, data in files.items():
        host.put(path, data.encode() if isinstance(data, str) else data)
    host.put("/sys/req", b"")
    sh = HostShell(host, model=LANE_BIN, program=LANE_TXT, engine=LANE_ENGINE, extra_args=("--device", "cpu")).turn_on()
    costs = []
    for i, w in enumerate(want):
        node = host.walk(b"/sys/req", 0)
        host.nodes[node]["data"] = bytearray()
        t = time.perf_counter()
        r = sh.run(f"app /e/{i}")
        costs.append((r["generated_tokens"], round(time.perf_counter() - t, 3)))
        got = r["stdout"].split("\n", 1)[1] if r["stdout"].startswith("$ ") else r["stdout"]
        assert lines(got.rstrip("\x1e\n")) == w[0] or not w[0], (got, w[0])
        assert [(ln.split(" ", 1)[0], pyjson.loads(ln.split(" ", 1)[1])) for ln in bytes(host.nodes[node]["data"]).decode().splitlines()] == w[2]
    sh.close()
    print("app, tokens and seconds per event with requests:", costs)
    assert max(c for c, _ in costs) < 4_000_000, costs


# ---- the review's findings: each of these failed before its fix
def test_a_trigger_that_fails_last_does_not_fail_the_event():
    d = triggered({"when": "=n >= 2", "on": "boom"})
    out, status, _ = fire(d)
    assert status == 0 and out[0].startswith("? handler boom step 2 (set 'n'): division by zero") and out[1:] == ["=n 2", "when 1"]
    out, status, _ = fire(triggered({"when": "=n >= 2", "on": "nope"}, {"at": "open", "on": "boom"}), ev="call tick")
    assert status == 0 and out == ["=n 2", "when 10"]


PAD = {"t": {"do": [{"set": {"t": "=pad('', 8192)"}}, {"set": {"x": "=[t, t, t, t, t, t]"}}, {"fetch": "http://h/x"}]}}


def test_an_output_too_big_to_print_makes_no_request_and_the_state_may_be_64_kb():
    out, status, req = go(PAD, {"t": "", "x": []}, ev="call t")
    assert status == 0 and len(out) == 2 and len(out[1]) > 49000 and req == [("@fetch", {"url": "http://h/x"})]
    big = {"t": {"do": [PAD["t"]["do"][0], {"set": {"x": "=[t, t, t, t, t, t, t, t]"}}, PAD["t"]["do"][2]]}}      # 8 x 8192 and t itself: over 64 KB
    out, status, req = go(big, {"t": "", "x": []}, ev="call t")
    assert (status, req) == (1, []) and out == ["! the state of an app is at most 64 KB"]


def test_a_text_with_thousands_of_matches_is_replaced_without_a_handle_for_each():
    s = " " * 15000
    got = values(["=replace(s, ' ', '')", "=replace(s, ' ', 'xx')", "=len(split(s, ' '))"], {"s": s})
    assert got[0] == "" and "at most 8192" in got[1] and "at most 1000" in got[2]
    assert values(["=replace('a-b-c', '-', '')", "=replace('abab', 'ab', 'abc')", "=replace('x', 'x', '')"]) == ["abc", "abcabc", ""]


def test_numbers_with_more_than_nine_fraction_digits_are_rounded_half_up_where_they_come_in_and_where_they_are_made():
    body = '{"latitude": 52.52, "generationtime_ms": 0.0209808349609375, "hourly": {"temperature_2m": [0.30000000000000004, 1e-12, -0.0000000004, 1.5]}}'
    got = values(["=json(body, 'generationtime_ms')", "=json(body, 'hourly.temperature_2m')", "=json(body, 'latitude')", "=third", "=py", "=0.123456789 * 0.5", "=-0.123456789 * 0.5",
                  "=0.000000001 * 0.5", "=0.000000001 * 0.4", "=0.1234567895", "=999999999999999999.9999999999", "=num('0.30000000000000004')", "=2 / 3", "=0.5 * 0.5 * 0.5"],
                 {"body": body, "third": 0.3333333333333333, "py": 0.30000000000000004})
    assert got[0] == D("0.020980835") and got[1] == [D("0.3"), 0, 0, D("1.5")] and got[2] == D("52.52") and got[3] == D("0.333333333") and got[4] == D("0.3")
    assert got[5] == D("0.061728395") and got[6] == D("-0.061728395") and got[7] == D("0.000000001") and got[8] == 0 and got[9] == D("0.123456790")
    assert "number too large" in got[10] and got[11] == D("0.3") and got[12] == D("0.666666667") and got[13] == D("0.125")
    assert "number too large" in values(["=999999999999 * 999999999999"])[0]


def test_an_expression_nested_past_40_is_refused_at_once_however_deep_it_goes():
    got = values(["=" + "(" * n + "1" + ")" * n for n in (39, 40, 41, 249)] + ["=" + "-" * 249 + "1", "=" + "not " * 120 + "a", "=" + "[" * 100 + "]" * 100, "=1" + " + 1" * 39, "=1" + " + 1" * 41])
    assert got[0] == 1 and all("too long or too deeply nested" in g for g in got[1:4]) and all("too long or too deeply" in g for g in got[4:7]) and got[7] == 40 and "deeply" in got[8]


def test_control_bytes_in_a_text_of_the_output_are_escaped_so_the_output_is_one_line_of_json():
    files = {**ev_files({"h": {"do": [{"set": {"a\nwhen 1": "=1 / 0"}}]}}), "/app/ev": event("h"), "/sys/req": b""}
    [(raw, _)] = run(["app"], files)
    assert raw.count("\n") <= 1 and "\\n" in raw and pyjson.loads(raw)["error"].startswith("handler h step 1 (set 'a\nwhen 1')")
    out, status, _ = one([{"set": {"a\nwhen 1": "=1 / 0"}}])
    assert status == 1 and len(out) == 1 and out[0].startswith("! handler h step 1 (set 'a\nwhen 1'): division by zero")
    out, status, _ = one([{"set": {"r": "=1 / 0 +\n\t2"}}])
    assert status == 1 and len(out) == 1 and out[0].endswith("the expression is 1 / 0 +\n\t2")
    out, status, _ = one([{"set": {"a\nwhen 1": 5}}], state={"a\nwhen 1": 0})
    assert status == 0 and out == ["=a\nwhen 1 5"]
    d = triggered({"when": "=n >= 2", "on": "b\n=n 9"}, on={"b\n=n 9": {"do": [{"set": {"n": "=1 / 0"}}]}})
    out, status, _ = fire(d)
    assert status == 0 and out[0].startswith("? ") and out[1:] == ["=n 2", "when 1"]


def test_request_lines_escape_control_bytes_compactly_and_stay_within_the_line_cap():
    raw = []
    out, status, req = one([{"ask": "a\nb\tc\r{v}", "into": "o"}], state={"v": "x\r\ny", "o": ""}, raw=raw)
    assert status == 0 and req[0][1]["text"] == "a\nb\tc\rx\r\ny"
    assert raw[0] == '@ask {"text":"a\\nb\\tc\\rx\\r\\ny","into":"o"}'
    cjk = "\u65e5" * 5000                                       # 3 bytes each: 4 of them are 60,000 bytes of a line, 5 are over its 64 KiB
    out, status, req = one([{"ask": "{a}{a}{a}{a}", "into": "o"}], state={"a": cjk, "o": ""}, raw=raw)
    assert status == 0 and len(req[0][1]["text"]) == 20000
    out, status, req = one([{"set": {"n": 1}}, {"ask": "{a}{a}{a}{a}{a}", "into": "o"}], state={"a": cjk, "o": "", "n": 0})
    assert (status, req) == (1, []) and out == ["! handler h step 2 (ask): a request line is at most 64 KiB"]


def test_a_carriage_return_stays_in_a_text_as_a_newline_and_a_tab_do():
    assert values(["=s", "=len(s)", "=json('\"a\\\\r\\\\nb\"')"], {"s": "a\r\nb"}) == ["a\r\nb", 4, "a\r\nb"]


def test_a_member_is_read_only_from_an_object():
    on = {"h": {"do": [{"ask": "q", "into": "o", "reply": "zzzzzzzzzz", "failed": [1, 2, 3]}, {"set": {"n": 1}}]}}
    out, status, req = go(on, {"o": "", "n": 0}, triggers=[5, "x", [1, 2], None, {"when": "=1", "on": "hit"}], ev="call h")
    assert status == 0 and out[0] == "=n 1" and req[0][1]["reply"] == [None, []] and req[0][1]["failed"] == [None, []], (out, req)
    assert out == ["=n 1", "when 00001"]


def test_every_variable_an_event_sets_is_printed_even_one_that_holds_the_value_it_had():
    out, status, _ = one([{"set": {"f": 1, "l": "=[1, 2]", "g": "=[True]", "same": "=[1]"}}], state={"f": True, "l": [True, 2], "g": [True], "same": [1.0]})
    assert (out, status) == (["=f 1", "=l [1,2]", "=g [true]", "=same [1]"], 0)      # (the facade stores the whole state on every event: the files are not read back to compare)
    big = " " * 8000
    steps = [{"set": {f"v{i}": "=1"}} for i in range(8)]
    out, status, _ = one(steps, state={f"v{i}": big for i in range(8)})
    assert status == 0 and len(out) == 8


def test_a_key_given_twice_keeps_its_first_place_and_its_last_value():
    extra = {"/app/state/o": '{"a": 1, "b": 2, "a": 3, "c": {"x": 1, "x": 2}}'}
    out, status, _ = go({"h": {"do": [{"set": {"r": "=[o, len(o), keys(o), o.a, o.c.x]"}}]}}, {"r": None}, extra=extra)
    assert status == 0 and pyjson.loads(out[0][3:]) == [{"a": 3, "b": 2, "c": {"x": 2}}, 3, ["a", "b", "c"], 3, 2]


def test_a_resume_goes_on_with_the_steps_that_are_left_of_the_50():
    steps = [{"run": "x"}, *[{"set": {"n": "=n + 1"}}] * 50]
    out, status, req = one(steps, state={"n": 0})
    assert status == 0 and req[0][1]["then"] == ["h", "1~1", []]
    out, status, req = one(steps, state={"n": 0}, ev="resume h 1~1")                       # 1 used, 50 more: 51
    assert status == 1 and out == ["! handler h step 51 (?): an event runs at most 50 steps"] and req == []
    out, status, req = one(steps[:-1], state={"n": 0}, ev="resume h 1~1")
    assert (status, out) == (0, ["=n 49"])
    assert one(steps, state={"n": 0}, ev="resume h 1~0")[:2] == (["=n 50"], 0)             # (0 used: the whole 50 are left)
    out, status, req = one(steps, state={"n": 0}, ev="resume h 1")                          # no ~N: refused (the steps used are not known)
    assert status == 2 and req == [] and "PLACE~STEPS" in out[0]


# ---- 7a-H: the events the lane's host needs
def test_fire_runs_the_triggers_named_by_place_with_their_with_values_and_a_failing_one_stands_alone():
    on = {"a": {"args": ["x"], "do": [{"set": {"n": "=n + x"}}]}, "b": {"do": [{"set": {"n": "=n / 0"}}]}, "c": {"do": [{"set": {"m": "=n * 10"}}]}}
    trig = [{"at": "open", "on": "a", "with": ["=n + 1"]}, {"every": "5m", "on": "b"}, {"at": "open", "on": "c"}, {"when": "=n > 5", "on": "a", "with": [100]}]
    out, status, _ = go(on, {"n": 1, "m": 0}, triggers=trig, ev="fire 0 1 2", when="0")
    assert status == 0
    assert out[0].startswith("? ") and "step 1" in out[0] and out[1:] == ["=n 3", "=m 30", "when 0000"], out      # b failed alone; a ran, c saw its result
    out, status, _ = go(on, {"n": 5, "m": 0}, triggers=trig, ev="fire 0", when="0000")
    assert status == 0 and out == ["=n 111", "when 0001"], out      # (6 more, then the when that the fire made true runs in the same event: 100 more)
    assert go(on, {"n": 1}, triggers=trig, ev="fire 9", when="0")[:2] == (["when 0000"], 0)                                         # (no such trigger: nothing)


def test_an_object_with_many_keys_is_read_in_linear_time_and_a_repeated_key_keeps_its_last_value():
    body = "{" + ",".join(f'"k{i}": {i}' for i in range(900)) + ', "k5": "last", "k899": 0}'
    out, status, _ = go({"h": {"do": [{"set": {"n": "=len(keys(o))" if False else "=o.k5", "z": "=o.k899", "y": "=o.k0"}}]}}, {"o": {}, "n": 0, "z": 1, "y": 1}, extra={"/app/state/o": body})
    assert status == 0 and out == ['=n "last"', "=z 0", "=y 0"], out


def test_a_request_of_a_trigger_says_so_for_the_host_that_judges_it_by_who_asked():
    ask = {"ask": "q", "into": "seen"}
    d = triggered({"when": "=n >= 2", "on": "one"}, on={"one": {"do": [ask, {"close": True}]}, "tick": {"do": [{"set": {"n": "=n + 1"}}, ask]}})
    _, status, req = fire(d, state={"seen": ""})
    assert status == 0 and req == [("@ask", {"text": "q", "into": "seen"}), ("@ask", {"text": "q", "into": "seen", "trigger": True}), ("@close", {"trigger": True})]


def test_a_number_in_a_state_file_or_a_page_past_the_range_is_null_and_never_the_maximum():
    got = values(["=big", "=big == None", "=abs(big) > 1e99", "=small"], {"big": 1e99, "small": 5})
    assert got == [None, True, False, 5]      # (the file says 1e+99: the app sees nothing there; a literal in the expression still saturates)


# ---- 7b: views. The `frame` event renders the view (the blocks in sight, then the title) as one JSON object; `cb view.N.KEY ENV` runs a callback that sees a row, an item or the fields
def frame(view, state=None, data=None, title="T", on=None, ev="frame"):
    """(the object `frame` printed, or the error text; the exit status)."""
    files = ev_files(on or {}, state, data)
    files["/app/def/view"] = pyjson.dumps(view)
    if title is not None:
        files["/app/def/title"] = pyjson.dumps(title)
    files["/app/ev"] = f"app t\n{ev}\nnow 1700000000.5 0\nwhen \n"
    files["/sys/req"] = b""
    [(out, st)] = run(["app"], files)
    out = out.encode("latin-1").decode("utf-8", "replace").strip()
    return (pyjson.loads(out) if out.startswith("{") else out), st


def test_a_frame_has_the_blocks_with_their_places_in_the_view_and_the_title():
    got, st = frame([{"type": "text", "text": "=n + 1", "tone": "dim"}, {"type": "text", "text": "hi", "show": "=n > 5"}, {"type": "display", "text": '="a" + str(n)', "sub": None, "n": 2.5, "ok": True}],
                    {"n": 2}, title='="T" + str(n)')
    assert st == 0 and got == {"blocks": [{"type": "text", "text": 3, "tone": "dim", "id": 0}, {"type": "display", "text": "a2", "sub": None, "n": 2.5, "ok": True, "id": 2}], "title": "T2"}


def test_each_makes_a_list_of_its_item_for_the_first_200_it_and_i():
    got, st = frame([{"type": "table", "columns": ["a", "b"], "rows": {"each": "=xs", "item": {"id": "=it", "cells": ["=i", "=it * 2"]}}}], {"xs": list(range(250))})
    rows = got["blocks"][0]["rows"]
    assert st == 0 and len(rows) == 200 and rows[0] == {"id": 0, "cells": [0, 0]} and rows[199] == {"id": 199, "cells": [199, 398]}
    got, _ = frame([{"type": "meters", "items": {"each": "=xs", "item": {"label": "=str(i) + str(it)", "value": 0.5}}}, {"type": "chart", "labels": {"each": "=ys", "item": {"each": "=it", "item": "=it + i"}}}], {"xs": ["a", "b"], "ys": [[1, 2], [3]]})
    assert got["blocks"] == [{"type": "meters", "items": [{"label": "0a", "value": 0.5}, {"label": "1b", "value": 0.5}], "id": 0}, {"type": "chart", "labels": [[1, 3], [3]], "id": 1}]
    assert frame([{"type": "chart", "labels": {"each": "=n", "item": "=it"}}], {"n": 3})[0]["blocks"][0]["labels"] == []      # (what is not a list gives none)


def test_a_tree_holds_a_thousand_items_and_its_callbacks_keep_only_the_handler():
    view = [{"type": "tree", "items": {"each": "=xs", "item": {"id": "=i", "label": "=it"}}, "on_click": {"on": "pick", "with": ["=id"]}, "on_toggle": {"on": "flip"}},
            {"type": "table", "columns": ["a"], "rows": [["x"]], "on_row": {"on": "go", "with": ["=row"]}, "on_select": {"on": "s"}, "on_open": {"on": "o"}},
            {"type": "form", "fields": [], "submit": {"on": "add", "with": ["=text"]}},
            {"type": "buttons", "items": [{"label": "=l", "on_click": {"on": "press", "with": ["=l", 7, "=n + 1"]}}, {"label": "no", "on_click": {"on": "x"}}]}]
    got, st = frame(view, {"xs": list(range(1100)), "l": "L", "n": 1})
    b = got["blocks"]
    assert st == 0 and len(b[0]["items"]) == 1000 and b[0]["on_click"] == {"on": "pick"} and b[0]["on_toggle"] == {"on": "flip"}
    assert b[1]["on_row"] == {"on": "go"} and b[1]["on_select"] == {"on": "s"} and b[1]["on_open"] == {"on": "o"} and b[2]["submit"] == {"on": "add"}
    assert b[3]["items"] == [{"label": "L", "on_click": {"on": "press", "with": ["L", 7, 2]}}, {"label": "no", "on_click": {"on": "x", "with": []}}]


def test_a_pane_marker_that_is_shut_hides_the_blocks_behind_it_unevaluated_and_the_next_marker_opens_them():
    view = [{"type": "text", "text": "a"}, {"type": "pane", "span": 6, "show": "=open"}, {"type": "text", "text": "=1 / 0", "show": "=1 / 0"}, {"type": "text", "text": "=1 / 0"}, {"type": "pane"}, {"type": "text", "text": "b", "show": "=False"}, {"type": "text", "text": "c", "span": "=3 + 4"}]
    got, st = frame(view, {"open": False})
    assert st == 0 and [(b["type"], b["id"]) for b in got["blocks"]] == [("text", 0), ("pane", 4), ("text", 6)] and got["blocks"][2]["span"] == 7
    got, _ = frame(view[:2] + [{"type": "text", "text": "in"}], {"open": True})
    assert [(b["type"], b["id"]) for b in got["blocks"]] == [("text", 0), ("pane", 1), ("text", 2)] and got["blocks"][1] == {"type": "pane", "span": 6, "id": 1}


def test_a_failure_in_the_view_says_which_block_and_key_as_the_python_engine_does():
    cases = [([{"type": "text", "text": "ok"}, {"type": "chart", "series": [{"name": "x", "values": "=1 / n"}]}], {"n": 0}, 'view.1 (chart) "series.0.values": division by zero; the expression is 1 / n'),
             ([{"type": "table", "rows": {"each": "=xs", "item": [1, "=it.a.b"]}}], {"xs": [{"a": 1}]}, 'view.0 (table) "rows.item[0].1": '),
             ([{"type": "table", "rows": {"each": "=nope", "item": []}}], {}, 'view.0 (table) "rows.each": '),
             ([{"type": "text", "text": "x", "show": "=nope"}], {}, 'view.0 (text) "show": '),
             ([{"type": "buttons", "items": [{"label": "a", "on_click": {"on": "h", "with": ["=1 / n"]}}]}], {"n": 0}, 'view.0 (buttons) "items.0.on_click.with": division by zero')]
    for view, state, why in cases:
        got, st = frame(view, state)
        assert st == 1 and got["error"].startswith(why), got
    got, st = frame([{"type": "text", "text": "x"}], {"n": 0}, title="=1 / n")
    assert st == 1 and got["error"].startswith("the title: division by zero")
    assert frame([{"type": "text", "text": "x"}], {"n": 0}, title='="a" + 1')[1] == 1


def test_a_frame_that_is_too_big_fails_and_prints_nothing_else():
    got, st = frame([{"type": "text", "text": "=s"}] * 20, {"s": "x" * 8000})
    assert st == 1 and got == {"error": "this frame is too big"}


def test_a_callback_computes_its_with_over_the_names_of_the_host_and_runs_its_handler():
    view = [{"type": "table", "columns": ["a"], "rows": [], "on_row": {"on": "pick", "with": ["=row", "=i", "=id", "=n + i"]}},
            {"type": "form", "fields": [], "submit": {"on": "add", "with": ["=text", "=done"]}}]
    on = {"pick": {"args": ["r", "k", "id", "m"], "do": [{"set": {"got": "=[r, k, id, m]"}}]}, "add": {"args": ["t", "d"], "do": [{"set": {"got": "=[upper(t), d]"}}]}}
    state = {"n": 10, "got": None}
    assert go2(view, on, state, 'cb view.0.on_row {"row": ["a", 2.5], "i": 3, "id": "x7"}') == (['=got [["a",2.5],3,"x7",13]'], 0)
    assert go2(view, on, state, 'cb view.1.submit {"text": "hi", "done": true}') == (['=got ["HI",true]'], 0)
    out, st = go2(view, on, state, 'cb view.0.on_row {"i": 3}')
    assert st == 1 and out[0].startswith("! the `with` of view.0.on_row: ") and "row" in out[0]
    assert go2(view, on, state, 'cb view.1.on_row {}')[1] == 1 and go2(view, on, state, 'cb view.9.submit {}')[1] == 1
    assert go2(view, {}, state, 'cb view.1.submit {"text": "a", "done": false}') == ([], 0)      # (a handler the app has not: nothing happens, as for a call)


def go2(view, on, state, ev):
    out, st, _ = go(on, state, extra={"/app/def/view": pyjson.dumps(view)}, ev=ev)
    return out, st
