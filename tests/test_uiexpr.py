"""The expression language of UI apps: what it computes, what it refuses, and that a hostile text can only ever cost an ExprError. Pure Python."""
import os
import random
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk.uiexpr import (
    MAX_LIST,
    MAX_TEXT,
    ExprError,
    Fuel,
    Late,
    check,
    evaluate,
    is_expr,
    measure,
)

N = {"a": 3, "b": 4.5, "s": "hi", "z": None, "cores": [10, 55.5, 80], "d": {"x": 7, "name": "cpu"}, "rows": [[3, "c"], [1, "a"], [2, "b"], [9, None]],
     "t": True, "objs": [{"k": 5}, {"k": 1}, {}]}


def ev(src, names=N):
    return evaluate(src, names)


@pytest.mark.parametrize("src, want", [
    ("=1 + 2 * 3", 7), ("=(1 + 2) * 3", 9), ("=7 // 2", 3), ("=-7 // 2", -4), ("=7 % 4", 3), ("=1 / 4", 0.25), ("=-a", -3), ("=+a", 3), ("=not a", False),
    ("=a + b", 7.5), ("=s + s", "hihi"), ("=[1, 2] + [3]", [1, 2, 3]), ("=a < b", True), ("=1 < a < 5", True), ("=1 < a < 2", False), ("=a == 3", True),
    ("=s in 'this'", True), ("=3 in cores", False), ("=55.5 in cores", True), ("='x' in d", True), ("='x' not in d", False),
    ("=a and s", "hi"), ("=0 or s", "hi"), ("=z or 5", 5), ("=1 if a > 2 else 0", 1), ("=cores[0]", 10), ("=cores[-1]", 80), ("=cores[9]", None),
    ("=d.x", 7), ("=d['name']", "cpu"), ("=d.nope", None), ("=z.x", None), ("=z[3]", None), ("=s[0]", "h"), ("=d.x + d.x", 14),
    ("=True", True), ("=None", None), ("=[]", []), ("=[a, [b]]", [3, [4.5]]), ("='='", "="),
    # None flows through arithmetic and lookups; an order comparison with None is false
    ("=z + 1", None), ("=a * z", None), ("=-z", None), ("=z < 1", False), ("=z > 1", False), ("=z == None", True), ("=z / 0", None),
    # numbers
    ("=0.1 + 0.2", 0.30000000000000004), ("=str(0.1 + 0.2)", "0.3"), ("=str(3.0)", "3"), ("=str(1/3)", "0.333333333333333"), ("=str(-0.0)", "0"),
    ("=str(None)", ""), ("=str(True)", "true"), ("=str(12)", "12"), ("=str(2 / 3 * 3)", "2"),
    ("=round(2.567, 2)", 2.57), ("=round(2.5)", 3), ("=round(-2.5)", -3), ("=round(2.675, 2)", 2.68), ("=round(7)", 7), ("=floor(-1.5)", -2), ("=ceil(1.2)", 2), ("=abs(-4)", 4), ("=int(3.9)", 3), ("=int(-3.9)", -3),
    ("=int('42')", 42), ("=int('x')", None), ("=num(' 3.5 ')", 3.5), ("=num('1e3')", 1000.0), ("=num('0x10')", None), ("=num(s)", None), ("=num(7)", 7),
    ("=min(3, 1, 2)", 1), ("=max([3, 1, 2])", 3), ("=min(z, 4)", 4), ("=max([])", None), ("=sum(cores)", 145.5), ("=sum([])", 0), ("=sum(z)", 0),
    ("=clamp(1.5, 0, 1)", 1), ("=clamp(-3, 0, 1)", 0), ("=clamp(z, 0, 1)", None), ("=len(s)", 2), ("=len(cores)", 3), ("=len(z)", 0), ("=len(d)", 2),
    # text
    ("=fmt(3.14159, 2)", "3.14"), ("=fmt(z, 2)", "-"), ("=fmt(5)", "5"), ("=bytes(0)", "0 B"), ("=bytes(1023)", "1023 B"), ("=bytes(1536)", "1.5 KB"),
    ("=bytes(10 * 1024 * 1024)", "10 MB"), ("=bytes(-2048)", "-2.0 KB"), ("=bytes(z)", "-"),
    ("=pct(37.5)", "38%"), ("=pct(37.5, 1)", "37.5%"), ("=pct(z)", "-"), ("=dur(5)", "5s"), ("=dur(65)", "1m 05s"), ("=dur(3725)", "1h 02m"),
    ("=dur(93784)", "1d 2h"), ("=dur(z)", "-"), ("=upper(s)", "HI"), ("=lower('AB')", "ab"), ("=strip('  x ')", "x"), ("=replace('a-b-c', '-', '+')", "a+b+c"),
    ("=split('a,b,c', ',')", ["a", "b", "c"]), ("=join(['a', 1, 2.5, None], '/')", "a/1/2.5/"), ("=join(['a', 'b'])", "ab"), ("=contains('hello', 'ell')", True),
    ("=contains(cores, 80)", True), ("=contains(z, 1)", False), ("=startswith('hello', 'he')", True), ("=slice('hello', 1, 3)", "el"), ("=slice('hello', 2)", "llo"),
    ("=slice(cores, 0, 2)", [10, 55.5]), ("=slice(z, 0, 2)", None), ("=pad('ab', 4) + '|'", "ab  |"), ("=pad('ab', -4)", "  ab"), ("=pad(7, 3) + '|'", "7  |"),
    # lists and rows
    ("=push([1, 2], 3, 5)", [1, 2, 3]), ("=push([1, 2, 3], 4, 3)", [2, 3, 4]), ("=push(z, 1, 3)", [1]), ("=col(rows, 0)", [3, 1, 2, 9]),
    ("=col(rows, 1)", ["c", "a", "b", None]), ("=col(rows, 7)", [None] * 4), ("=col(objs, 'k')", [5, 1, None]),
    ("=sort(rows, 0)", [[1, "a"], [2, "b"], [3, "c"], [9, None]]), ("=sort(rows, 0, True)", [[9, None], [3, "c"], [2, "b"], [1, "a"]]),
    ("=sort(rows, 1)", [[1, "a"], [2, "b"], [3, "c"], [9, None]]), ("=sort(rows, 1, True)", [[3, "c"], [2, "b"], [1, "a"], [9, None]]),
    ("=sort(objs, 'k')", [{"k": 1}, {"k": 5}, {}]), ("=filter(rows, 1, 'B')", [[2, "b"]]), ("=filter(rows, 1, '')", N["rows"]), ("=filter(rows, 0, '1')", [[1, "a"]]),
    ("=filter(z, 0, 'x')", []), ("=get(d, 'x')", 7), ("=get(d, 'q', 'dflt')", "dflt"), ("=get(cores, 1)", 55.5), ("=get(z, 'q', 3)", 3), ("=keys(d)", ["name", "x"]),
    ("=keys(z)", []), ("=if_none(z, 5)", 5), ("=if_none(0, 5)", 0),
    # toggle: out when held (every copy, by the language's ==), else in at the end; None is an empty list and a None item changes nothing
    ("=toggle(['a', 'b'], 'c')", ["a", "b", "c"]), ("=toggle(['a', 'b', 'c'], 'b')", ["a", "c"]), ("=toggle(['a', 'b', 'a'], 'a')", ["b"]), ("=toggle(z, 'a')", ["a"]),
    ("=toggle([], 1)", [1]), ("=toggle([1], 1)", []), ("=toggle([1, 2], 1.0)", [2]), ("=toggle([[1, 2], [3]], [1, 2])", [[3]]), ("=toggle([[1, 2]], [1])", [[1, 2], [1]]),
    ("=toggle(['a'], z)", ["a"]), ("=toggle(z, z)", []), ("=toggle(['1'], 1)", ["1", 1]),
    # find: the first row whose key equals the value, else None; a column number for a row that is a list; a missing value is no id
    ("=find(objs, 'k', 1)", {"k": 1}), ("=find(objs, 'k', 5)", {"k": 5}), ("=find(objs, 'k', 7)", None), ("=find(objs, 'k', '1')", None), ("=find(objs, 'nope', 1)", None),
    ("=find(rows, 1, 'b')", [2, "b"]), ("=find(rows, 0, 9)", [9, None]), ("=find(rows, 5, 1)", None), ("=find(rows, 'k', 1)", None), ("=find(objs, 0, 1)", None),
    ("=find(z, 'k', 1)", None), ("=find(objs, 'k', z)", None), ("=find(objs, z, 1)", None), ("=find([5, 'x', z, objs[0]], 'k', 5)", {"k": 5}),
    ("=find([[1, 2], [1, 3]], 0, 1)", [1, 2]), ("=find(objs, 'k', 1).k", 1), ("=find(objs, 'k', 7).k", None),
])
def test_what_it_computes(src, want):
    got = ev(src)
    assert got == want and type(got) is type(want)


def test_toggle_refuses_a_full_list_and_both_refuse_what_is_not_a_list_and_pay_for_a_walk():
    full = list(range(MAX_LIST))
    assert ev("=len(toggle(l, 5))", {"l": full}) == MAX_LIST - 1 and ev("=len(toggle(slice(l, 1), 0))", {"l": full}) == MAX_LIST
    with pytest.raises(ExprError, match="at most 1000 items"):
        ev("=toggle(l, -1)", {"l": full})
    for bad in ("=toggle(5, 1)", "=toggle('ab', 'a')", "=toggle(d, 'x')", "=find(5, 'k', 1)", "=find(d, 'x', 7)", "=find(objs, [1], 1)", "=find(rows, 1.5, 1)"):
        with pytest.raises(ExprError, match="needs a"):
            ev(bad)
    for walk in ("=toggle(l, 5)", "=find(l, 0, 5)", "=toggle(l, [5])"):          # a walk is paid for: a list of 1,000 does not fit the fuel of 50
        with pytest.raises(ExprError, match="too much work"):
            evaluate(walk, {"l": [[i] for i in full]}, Fuel(50))


def test_clock_formats_a_time_and_refuses_odd_formats():
    t = time.mktime((2026, 12, 13, 7, 5, 9, 0, 0, -1))
    assert ev('=clock(t, "%H:%M:%S")', {"t": t}) == "07:05:09" and ev('=clock(t, "%Y-%m-%d")', {"t": t}) == "2026-12-13" and ev("=clock(t)", {"t": t}) == "07:05:09"
    assert ev("=clock(z)") == "-"
    for bad in ('=clock(0, "%c")', '=clock(0, "%n")', '=clock(1e15)', '=clock(0, "' + "%H" * 40 + '")', "=clock(0, 5)"):
        with pytest.raises(ExprError):
            ev(bad)


def test_the_value_of_an_expression_does_not_change_its_inputs():
    names = {"x": [3, 1, 2], "rows": [[2, "b"], [1, "a"]], "d": {"k": [1]}}
    for src in ("=push(x, 1, 2)", "=toggle(x, 1)", "=toggle(x, 9)", "=find(rows, 0, 1)", "=sort(rows, 0)", "=filter(rows, 1, 'a')", "=slice(x, 1)", "=x + [4]", "=col(rows, 0)"):
        evaluate(src, names)
    assert names == {"x": [3, 1, 2], "rows": [[2, "b"], [1, "a"]], "d": {"k": [1]}}


@pytest.mark.parametrize("src, why", [
    ("=a +", "valid expression"), ("=(", "valid expression"), ("=1 2", "valid expression"), ("=a = 1", "valid expression"), ("=import os", "valid expression"),
    ("=lambda: 1", "lambda"), ("=(lambda: 1)()", "function name"), ("=[x for x in cores]", "comprehensions"), ("={x: 1}", "dictionaries"), ("={1, 2}", "sets"),
    ("=(1, 2)", "tuples"), ("=(a := 3)", ":="), ("=f'{a}'", "f-strings"), ("=[*cores]", r"\*args"), ("=cores[1:2]", "slices"), ("=cores[0, 1]", "tuples"),
    ("=2 ** 3", r"\*\*"), ("=a & 1", "bit operators"), ("=~a", "bit operators"), ("=a is None", "is"), ("=a @ 1", "@"), ("=b'x'", "only numbers"), ("=1j", "only numbers"),
    ("=...", "only numbers"), ("=await a", "await"), ("=yield", "valid expression"),
    ("=__class__", "_"), ("=s.__class__", "_"), ("=s._x", "_"), ("=d._private", "_"), ("=__import__('os')", "_"), ("=().__class__.__mro__", "_"),
    ("=a.upper()", "function name"), ("=d.x()", "function name"), ("=s.__len__()", "function name"), ("=open('f')", "unknown function 'open'"), ("=eval('1')", "unknown function"),
    ("=exec('1')", "unknown function"), ("=getattr(s, 'x')", "unknown function"), ("=print(1)", "unknown function"),
    ("=len()", "takes 1"), ("=len(1, 2)", "takes 1"), ("=push(1, 2)", "takes 3"), ("=round(1, 2, 3)", "1 to 2"), ("=max(1, 2, 3, 4, 5, 6, 7, 8, 9)", "1 to 8"),
    ("=len(x=1)", "positional"), ("=nope", "unknown name"), ("=a + nope", "unknown name"), ("=max", "unknown name"), ("=len", "unknown name"),
])
def test_refused_constructs_say_what_and_never_run(src, why):
    with pytest.raises(ExprError, match=why):
        ev(src)
    if "unknown name" not in why:
        with pytest.raises(ExprError):
            check(src, N)


def test_check_is_static_and_knows_the_names():
    check("=a + d.x * len(cores)", N)
    check("a + 1", ["a"])                               # the "=" is optional
    check("=1 if z else 2", N)                          # computes nothing: no zero division, no unknown index
    check("=1 / 0", N)
    with pytest.raises(ExprError, match="unknown name 'q'"):
        check("=a + q", N)
    with pytest.raises(ExprError, match="unknown name 'len'"):
        check("=len", N)
    check("=len(len_)", ["len_"])
    with pytest.raises(ExprError):
        check(5, N)


def test_is_expr():
    assert is_expr("=1") and is_expr("=a") and is_expr("==") and not is_expr("=") and not is_expr("a=1") and not is_expr("") and not is_expr(5) and not is_expr(None)


def test_errors_of_values_are_plain_sentences():
    for src, why in [("=1 / 0", "division by zero"), ("=1 // 0", "division by zero"), ("=1 % 0", "division by zero"), ("=s + 1", "cannot use \\+ on text and number"),
                     ("=s - s", "cannot use -"), ("=cores * cores", "cannot use \\*"), ("=s < 1", "cannot compare text with number"), ("=len(5)", "len needs"),
                     ("=s[s]", "index needs a number"), ("=a[0]", "cannot take an item of number"), ("=a.x", "cannot read .x of number"), ("=sum(['a'])", "sum needs a number"),
                     ("=round(1.5, 99)", "0 to 15"), ("=fmt(1, 99)", "0 to 12"), ("=push([], 1, 0)", "1 to 1000"), ("=replace('a', '', 'b')", "something to look for"),
                     ("=split('a', '')", "separator"), ("=pad('a', 99999)", "at most"), ("=bytes('x')", "bytes needs a number"), ("=sort(5, 0)", "needs a list"),
                     ("=1 in 5", "cannot use 'in'"), ("=keys(5)", "needs an object"), ("=slice(5, 1)", "text or a list"), ("=cores[1.5]", "whole number")]:
        with pytest.raises(ExprError, match=why):
            ev(src)


# ---- hostile definitions ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("src", [
    '=("a" * 9) * 9', '="a" * 9 ** 9', '="a" * 99999999', "=[0] * 99999999", "=9 ** 9 ** 9", "=10 ** 100000", "=" + "(" * 300 + "1" + ")" * 300, "=" + "-" * 450 + "1",
    "=" + "[" * 100 + "]" * 100, "=" + " + ".join(["1"] * 400), "=a" + " + a" * 160, "=" + "not " * 120 + "a", "=" + "a if a else " * 80 + "a", "=x" + ".y" * 200,
    "=" + "len(" * 60 + "s" + ")" * 60, "=1" + "e5" * 250, "=" + "9" * 450,
])
def test_a_text_that_would_blow_up_or_nest_deep_is_refused_cheaply(src):
    t = time.time()
    with pytest.raises(ExprError):
        evaluate(src, {**N, "x": {"y": {}}})
    assert time.time() - t < 0.5


def test_long_source_and_big_numbers():
    with pytest.raises(ExprError, match="at most 500"):
        ev("=" + "1 " * 300)
    assert ev("=999999999999999 * 999999999999999") == 9.99999999999998e29          # past 1e15 an int becomes a float
    assert isinstance(ev("=10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10 * 10"), float)
    assert ev("=1000000000000000") == 1e15 and isinstance(ev("=1000000000000000"), int)
    assert isinstance(ev("=1000000000000001"), float)
    for src in ("=1e308 * 10", "=1e999", "=-1e999", "=1e308 + 1e308", "=1e200 * 1e200", "=" + "9" * 400, "=" + "9" * 400 + " * 9"):
        with pytest.raises(ExprError, match="finite"):
            ev(src)
    with pytest.raises(ExprError, match="finite"):
        ev("=a * 1e308 * 1e308", N)
    with pytest.raises(ExprError, match="finite"):
        ev("=x * x", {"x": 1e200})


def test_text_and_list_growth_is_stopped_before_the_big_value_exists():
    s = "x" * (MAX_TEXT // 2 + 1)
    for src in ("=s + s", "=join([s, s], '')", "=replace(s, 'x', 'xx')", "=pad(s, 99999)"):
        with pytest.raises(ExprError, match="at most"):
            evaluate(src, {"s": s})
    big = list(range(MAX_LIST // 2 + 1))
    with pytest.raises(ExprError, match="at most 1000"):
        evaluate("=l + l", {"l": big})
    with pytest.raises(ExprError, match="at most 1000"):
        evaluate("=split(s, ',')", {"s": "," * 1001})
    assert len(evaluate("=push(l, 1, 1000)", {"l": list(range(1000))})) == 1000        # push cuts to its max rather than grow
    assert len(evaluate("=l + [1]", {"l": list(range(999))})) == 1000


def test_repeated_growth_through_events_is_cut_by_the_bounds():
    """What an app does over many events: s = s + s, l = push(l, l, 1000), replace and pad again and again. Each step is bounded, so the loop ends in an ExprError."""
    for step in ("=s + s", "=replace(s, 'x', 'xx')", "=pad(s, len(s) * 2)", "=join([s, s])"):
        s = "x"
        with pytest.raises(ExprError):
            for _ in range(60):
                s = evaluate(step, {"s": s})
        assert len(s) <= MAX_TEXT
    state = []
    for _ in range(500):
        state = evaluate("=push(l, l, 1000)", {"l": state})        # nesting grows by one level per step: measure() is what stops it
        try:
            measure(state, 64 * 1024)
        except ExprError:
            break
    else:
        pytest.fail("a list that holds itself should hit the bound of measure")


def test_fuel_bounds_the_work_of_an_expression_and_of_an_event():
    with pytest.raises(ExprError, match="too much work"):
        evaluate("=sum([" + ", ".join(["sum(l)"] * 30) + "])", {"l": list(range(1000))})
    fuel = Fuel(60)
    evaluate("=1 + 1", N, fuel)
    with pytest.raises(ExprError, match="too much work"):
        for _ in range(100):
            evaluate("=a + a * a + a", N, fuel)
    assert fuel.left < 0


def test_sort_filter_and_col_cost_fuel_by_size():
    rows = [[i, "x"] for i in range(1000)]
    f = Fuel(5000)
    evaluate("=sort(rows, 0)", {"rows": rows}, f)
    assert f.left < 5000 - 1000
    with pytest.raises(ExprError):
        evaluate("=sort(sort(sort(sort(sort(sort(rows, 0), 0), 0), 0), 0), 0)", {"rows": rows}, Fuel(5000))


def test_non_text_sources_and_odd_values_only_raise_exprerror():
    for src in (None, 5, b"1", ["1"], object()):
        with pytest.raises(ExprError):
            evaluate(src, N)
        with pytest.raises(ExprError):
            check(src, N)
    for v in (object(), {1: 2}, {"a": {1}}, (1, 2), float("nan"), float("inf"), 10 ** 400, b"x", complex(1, 2)):
        try:
            evaluate("=[v, v]", {"v": v})
            evaluate("=v + 1", {"v": v})
            evaluate("=len(v)", {"v": v})
            evaluate("=str(v)", {"v": v})
            evaluate("=sum(v)", {"v": v})
            evaluate("=sort(v, 0)", {"v": v})
        except ExprError:
            pass


# ---- measure -------------------------------------------------------------------------------------------------------------------------

def test_measure_counts_plain_json_and_stops_early():
    assert 10 < measure({"a": [1, 2, "xyz"], "b": None}, 1000) < 80
    for bad in ("x" * 2000, [1] * 2000, {"k": "y" * 3000}, object(), {1: 2}, {"a": {1}}):
        with pytest.raises(ExprError):
            measure(bad, 1000)
    deep = []
    for _ in range(40):
        deep = [deep]
    with pytest.raises(ExprError, match="nested"):
        measure(deep, 10 ** 6)
    h = []
    for _ in range(12):              # the same list 100 times inside itself, again and again: shared, so tiny in memory and enormous as JSON
        h = [h] * 100
    t = time.time()
    with pytest.raises(ExprError):
        measure(h, 64 * 1024)
    assert time.time() - t < 0.5


# ---- fuzz: a random text may only give an ExprError ---------------------------------------------------------------------------------

PIECES = ["a", "b", "s", "z", "cores", "d", "rows", "d.x", "1", "0", "2.5", "1e9", "'x'", '"y"', "None", "True", "[", "]", "(", ")", ",", "+", "-", "*", "/", "//", "%", "**",
          "<", ">", "==", "!=", "<=", "in", "not", "and", "or", "if", "else", "len", "sum", "push", "sort", "filter", "fmt", "bytes", "pad", "slice", "split", "join", "replace",
          "clock", "col", "get", "toggle", "find", "keys", "min", "max", "round", "int", "num", "str", "if_none", ".", ":", "lambda", "for", "_", "__x", "\\", "'", '"', " ", " ", " ", "é", "\x00"]


def test_random_bytes_and_random_token_soup_only_raise_exprerror():
    rnd = random.Random(20261213)
    texts = ["".join(chr(rnd.choice((rnd.randrange(32, 127), rnd.randrange(0, 256), rnd.randrange(0, 0x3000)))) for _ in range(rnd.randrange(0, 60))) for _ in range(1500)]
    texts += [bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 80))).decode("latin-1") for _ in range(1000)]
    texts += ["".join(rnd.choice(PIECES) for _ in range(rnd.randrange(1, 18))) for _ in range(4000)]
    texts += ["=" + "".join(rnd.choice(PIECES) for _ in range(rnd.randrange(1, 12))) for _ in range(1500)]
    ok = 0
    for t in texts:
        for fn, args in ((evaluate, (t, N)), (evaluate, ("=" + t, N, Fuel(300))), (check, (t, N))):
            try:
                fn(*args)
                ok += 1
            except ExprError:
                pass
    assert ok > 50       # the soup does hold some real expressions: the fuzz is not all syntax errors


# ---- second review of #27 (R3): nothing walks a whole value without paying for it -------------------------------------------------------------
def _twins(depth=60, width=2):
    """Two equal values, each a chain in which every level holds the level below `width` times: a few objects, 2^60 values as a tree, and no part
    of one is a part of the other, so a compare cannot stop at an identical part."""
    a, b = [1], [1]
    for _ in range(depth):
        a, b = [a] * width, [b] * width
    return a, b


def test_r3_a_compare_of_values_that_share_parts_spends_fuel_and_ends_in_an_error():
    a, b = _twins()
    for src in ("=a == b", "=a != b", "=a in [b]", "=b in [a, b]", "=contains([a], b)"):
        t0 = time.perf_counter()
        with pytest.raises(ExprError, match="work|holds at most"):      # a list that holds one is too big at once, a compare of two is too much work
            evaluate(src, {"a": a, "b": b})
        assert time.perf_counter() - t0 < 0.05


def test_r3_a_compare_is_the_same_answer_as_python_gives_and_costs_its_size():
    rows = [[1, "a", None], {"k": [1.0, True], "z": {}}, [], "text", None, 0, False, 2.5]
    for x in rows:
        for y in rows:
            assert evaluate("=x == y", {"x": x, "y": y}) == (x == y) and evaluate("=x != y", {"x": x, "y": y}) == (x != y)
            assert evaluate("=x in [y, 5]", {"x": x, "y": y}) == (x is not None and x in [y, 5])      # nothing is `in` for None
    f = Fuel(100)
    evaluate("=a == b", {"a": [[1] * 10] * 5, "b": [[1] * 10] * 5}, f)
    assert 60 > 100 - f.left > 5                       # a step for each pair of values it walked, not one for the whole structure


def test_r3_a_value_an_expression_makes_holds_at_most_so_many_values_counting_a_shared_part_each_time_it_is_used():
    a, _ = _twins(depth=8, width=10)                      # 10^8 values as a tree
    for src in ("=[a, a]", "=[a] + [a]", "=push([a], a, 5)", "=[a, 1]"):
        with pytest.raises(ExprError, match="holds at most"):
            evaluate(src, {"a": a})
    assert evaluate("=[1, [2, 3]]", {}) == [1, [2, 3]] and evaluate("=[a[0], a[1]]", {"a": [[1] * 100, [2] * 100]}) == [[1] * 100, [2] * 100]
    assert evaluate("=a[0]", {"a": a}) is a[0]             # taking a part makes nothing: it costs nothing


def test_r3_every_function_and_operator_on_values_that_share_parts_ends_in_an_error_or_a_result_within_50_ms():
    a, b = _twins(60, 2)
    wide, wide2 = _twins(4, 40)
    pool = [None, 0, 1, -1, 2.5, True, "", "abc", "x" * 8000, [], [1, 2, 3], [[1, 2], [3, 4]], {"a": 1}, {"a": [1, 2]}, a, b, [a, b], {"k": a}, [{"a": a}, {"a": b}], wide, wide2]
    slow = []

    def run(src, **names):
        for _ in range(2):          # a call that is slow is tried once more: a busy machine is not a slow expression
            t0 = time.perf_counter()
            try:
                evaluate(src, names)
            except ExprError:
                pass
            if time.perf_counter() - t0 < 0.05:
                return
        slow.append(src)
    for op in ("+", "-", "*", "/", "//", "%", "==", "!=", "<", "<=", ">", ">=", "in", "not in", "and", "or"):
        for x in pool:
            for y in pool:
                run(f"=x {op} y", x=x, y=y)
    for x in pool:
        for src in ("=-x", "=+x", "=not x", "=x[0]", "=x[-1]", "=x['a']", "=x.a", "=x.k", "=[x, x]", "=x if x else x", "=[x] == [x]"):
            run(src, x=x)
    from tmk.uiexpr import FUNCS
    for name, (_, lo, hi) in FUNCS.items():
        for n in range(lo, hi + 1):
            args = pool if n <= 2 else pool[:9] + pool[14:17]
            stack = [[]]
            for _ in range(min(n, 3)):
                stack = [s + [v] for s in stack for v in args]
            for combo in stack:
                run(f"={name}(" + ", ".join(f"v{i}" for i in range(len(combo))) + ")", **{f"v{i}": v for i, v in enumerate(combo)})
    assert slow == []


def test_the_cpu_budget_of_a_fuel_stops_what_the_charges_missed_and_is_looked_at_often_enough():
    f = Fuel(until=time.thread_time() - 1)               # the time is already out: the first look says so (every LOOK units, or at once for a costly step)
    with pytest.raises(Late, match="too long"):
        for _ in range(1000):
            f.spend()
    assert 20_000 - f.left <= 300
    with pytest.raises(ExprError, match="too long"):
        Fuel(until=time.thread_time() - 1).spend(40)
    with pytest.raises(ExprError, match="too long"):     # a trial's own limit comes in as `cap`, and the nearer of the two counts
        Fuel(until=time.thread_time() + 100, cap=time.thread_time() - 1).spend(40)
    ok = Fuel(until=time.thread_time() + 100)
    ok.spend(40)
    assert issubclass(Late, ExprError) and ok.left == 20_000 - 40


def test_a_step_that_walks_a_value_is_charged_by_what_it_walks():
    big, text = list(range(1000)), "a" * 8192
    for src in ("=min(big)", "=max(big)", "=len(keys(d))", "=len(upper(text))", "=tt in text", "=len(push(big, 1, 1000))"):
        f = Fuel(10 ** 9)
        evaluate(src, {"big": big, "text": text, "tt": "needle", "d": {f"k{i}": i for i in range(3000)}}, f)
        assert 10 ** 9 - f.left >= 30, src


def test_d6_pad_is_charged_by_its_length_so_a_frame_of_pads_cannot_make_gigabytes():
    fuel = Fuel()
    evaluate("=pad('a', 8192)", {}, fuel)
    assert Fuel().left - fuel.left >= 8192 // 256
    evaluate("=pad('a', -8192)", {}, fuel := Fuel())
    assert Fuel().left - fuel.left >= 8192 // 256
    made = 0
    with pytest.raises(ExprError, match="too much work"):
        for _ in range(10_000):                  # one frame's fuel: far fewer pads than it had before, so far fewer bytes
            evaluate("=pad('a', 8192)", {}, fuel)
            made += 8192
    assert made <= 20_000_000
