"""The expression language of UI apps (tmk/apps.py): total, bounded, pure. A string value of an app definition is an expression when it starts
with "=" and has more characters ("=" alone is the text "="). Nothing is ever passed to eval or compile: Python's parser reads the text and
our own walker computes it.

Syntax (a subset of Python): numbers, "text", True False None, names, + - * / // %, unary - + not, comparisons (chained, in, not in), and or,
`a if c else b`, lists [a, b], x[0], x["key"], x.key (a plain key lookup; a name starting with _ is refused), and calls f(a, b) of the functions
below by bare name. Nothing else: no lambda, comprehension, f-string, walrus, tuple, dict, slice, ** or keyword argument.
`*` is for numbers only, + joins two texts or two lists. A missing key or an index out of range is None, and None flows through
arithmetic and lookups (None + 1 is None, a comparison with None is false), so a source that has no value on some machine shows "-".
A number past 1e15 becomes a float, a result that is not finite is an error, so is a division by zero.

Functions: abs min max round clamp(x, lo, hi) floor ceil int num str len sum | fmt(x, digits) bytes(x) pct(x[, digits]) dur(seconds) clock(t[, "%H:%M:%S"]) |
upper lower strip replace(s, a, b) split(s, sep) join(list[, sep]) contains(x, y) startswith(s, p) slice(x, a[, b]) pad(s, n) (n < 0 pads on the left) |
push(list, item, max) toggle(list, x) col(rows, i) sort(rows, i[, desc]) filter(rows, i, text) find(rows, i, x) (i: a column number, or a key for rows that are objects) get(x, key[, default]) keys(dict) if_none(x, d).
str(0.1 + 0.2) is "0.3" (15 significant digits). Functions return new values and never change their arguments.

Bounds: source 500 characters, depth 40, text 8,192 characters, lists 1,000 items, and a value an expression makes is at most MAX_VALUE values counted as a
tree (a list that holds one part twice counts it twice, so a list of lists of shared parts cannot grow past what any later walk can bear). Every bound
is checked before the big value is made. A compare (`==`, `!=`, `in`, contains) is our own walk that spends a step per pair of values (and per 64
characters), never a C call that runs to the end of a structure that shares its parts.
The work is bounded twice, by one `Fuel` for an event or a frame (evaluation, rendering and the copies the host makes of what it drew): 20,000 units, where
a step is one and a call that walks a value is charged by what it walks (a unit is a few microseconds, whatever it is spent on), and CPU_SECONDS of the
thread's own CPU time (`time.thread_time`), looked at every LOOK units and after a costly step, which holds whatever a charge missed and is never the wall
clock. Every failure is an ExprError with one plain sentence (`Late` for the clock); nothing else leaves this module."""

from __future__ import annotations

import ast
import math
import operator
import re
import time
import warnings
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

MAX_SRC, MAX_DEPTH, MAX_NODES = 500, 40, 2000
MAX_TEXT, MAX_LIST, BIG = 8192, 1000, 1e15
MAX_VALUE = 20_000          # values in a value an expression makes, counted as a tree (the cap on the data of a source is the same)
EVENT_FUEL = 20_000
CPU_SECONDS = 0.25          # of its own thread's CPU that one event, one frame or the first reads of one call may take (the units of fuel are charged to stay under it)
LOOK = 256                  # units of fuel between two looks at the clock
_CLOCK = re.compile(r"(%[HMSdmYyjaAbBpI%]|[^%])*")
_NUMBER = re.compile(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*")


class ExprError(ValueError):
    """The one error of this module: a plain sentence that says what is wrong."""


def deadline() -> float:
    """The reading of `time.thread_time()` that CPU_SECONDS of this thread's work from now will reach."""
    return time.thread_time() + CPU_SECONDS


class Late(ExprError):
    """The CPU budget ran out (not the fuel): what that says of a definition depends on the machine, so nothing is reverted or refused for it by a host."""


class Fuel:
    """Work left for one event or one frame, shared by every expression it evaluates, and the sizes of the values it has seen. Two limits, both
    ExprError: `left` units of fuel (a step is one, and a step that walks a value is charged by what it walks, so that a unit is a few microseconds
    whatever it is spent on) and `until`, a reading of `time.thread_time()` (default: `deadline()`) that the clock is compared with every LOOK
    units and after every costly step. The first stops what a definition asks for; the second is what makes the bound hold for a step nobody charged
    well: the CPU of this thread, never the wall clock, so a loaded machine refuses nothing. `until` is passed in to share one budget among the
    calls of one host step (the quiet reads of an `open`); `cap` is a trial's own limit, checked through the same fuel."""

    def __init__(self, n=None, until=None, cap=None):
        self.left, self._sizes = EVENT_FUEL if n is None else n, {}
        self.until = min(until if until is not None else deadline(), math.inf if cap is None else cap)
        self._look = self.left - LOOK

    def spend(self, n=1):
        self.left -= n
        if self.left < 0:
            raise ExprError("this takes too much work to compute")
        if self.left <= self._look or n >= LOOK // 8:
            self._look = self.left - LOOK
            if time.thread_time() > self.until:
                raise Late("this takes too long to compute")

    def size(self, v) -> int:
        """How many values `v` holds counted as a tree (a part that is used twice counts twice), ExprError past MAX_VALUE. Each distinct list or
        object is walked once, so a structure that shares its parts costs what it has, not what it would print as."""
        if isinstance(v, str):
            return 1 + len(v) // 64
        if not isinstance(v, (list, tuple, dict)):
            return 1
        got = self._sizes.get(id(v))
        if got is None:
            n = 1 + sum(self.size(x) for x in (v.values() if isinstance(v, dict) else v))
            got = self._sizes[id(v)] = (v, self._most(n))      # the value is kept with its size: its id stays its own
        return got[1]

    def made(self, items):
        """The new list `items`, its size counted (and remembered for the next list that holds it): ExprError when it holds too much."""
        self._sizes[id(items)] = (items, self._most(1 + sum(self.size(x) for x in items)))
        return items

    @staticmethod
    def _most(n):
        if n > MAX_VALUE:
            raise ExprError(f"a value holds at most {MAX_VALUE} values, counting a part once for each time it is used")
        return n


def is_expr(value) -> bool:
    return isinstance(value, str) and len(value) > 1 and value[0] == "="


def measure(value, limit, depth=12) -> int:
    """About how many bytes of JSON the value takes, counted up to `limit`: ExprError past it, or past `depth` levels, or for a value that is
    not plain JSON. Walks at most `limit` bytes of work even when a list holds the same list many times."""
    left = [limit]

    def walk(v, d):
        if d > depth:
            raise ExprError("a value is nested too deeply")
        if isinstance(v, str):
            left[0] -= len(v) + 2
        elif v is None or isinstance(v, (bool, int, float)):
            left[0] -= 8
        elif isinstance(v, (list, tuple)):
            left[0] -= 2 + len(v)
            for x in v:
                walk(x, d + 1)
                if left[0] < 0:
                    break
        elif isinstance(v, dict):
            left[0] -= 2
            for k, x in v.items():
                if not isinstance(k, str):
                    raise ExprError("a key is not text")
                left[0] -= len(k) + 4
                walk(x, d + 1)
                if left[0] < 0:
                    break
        else:
            raise ExprError("a value is not plain data")
        if left[0] < 0:
            raise ExprError(f"a value is over {limit} bytes")

    walk(value, 0)
    return limit - left[0]


# ---- reading the text ---------------------------------------------------------------------------------------------------------------

def _kind(x):
    return "none" if x is None else "text" if isinstance(x, str) else "number" if isinstance(x, (bool, int, float)) else \
        "list" if isinstance(x, (list, tuple)) else "object" if isinstance(x, dict) else "a value"


def _norm(v):
    """A number the language holds: ints beyond 1e15 become floats, a float must be finite."""
    if isinstance(v, bool):
        return int(v)
    try:
        if isinstance(v, int) and abs(v) > BIG:
            v = float(v)
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError
    except (OverflowError, ValueError):
        raise ExprError("the result is not a finite number") from None
    return v


_BAD = {"JoinedStr": "f-strings", "FormattedValue": "f-strings", "NamedExpr": ":=", "Starred": "*args", "Lambda": "lambda", "Dict": "dictionaries",
        "ListComp": "comprehensions", "SetComp": "comprehensions", "DictComp": "comprehensions", "GeneratorExp": "comprehensions",
        "Tuple": "tuples (use a list)", "Set": "sets", "Slice": "slices (use slice(x, a, b))", "Await": "await", "Yield": "yield", "YieldFrom": "yield",
        "Pow": "** (use * or a function)", "BitAnd": "bit operators", "BitOr": "bit operators", "BitXor": "bit operators",
        "LShift": "bit operators", "RShift": "bit operators", "Invert": "bit operators", "MatMult": "@", "Is": "is", "IsNot": "is not"}
_OK = (ast.Expression, ast.Constant, ast.Name, ast.Load, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.List, ast.Subscript,
       ast.Attribute, ast.Call, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or,
       ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)


def _strip(src):
    if not isinstance(src, str):
        raise ExprError("an expression is text")
    return src.removeprefix("=")


@lru_cache(maxsize=2048)
def _parse(src):
    """(the checked tree of an expression, the names it reads that are not functions it calls, in the order they come, and the functions it calls): syntax, allowed nodes, depth, size,
    functions and their argument counts. The names are checked by the caller. A definition says the same few expressions many times: this is cached."""
    if len(src) > MAX_SRC:
        raise ExprError(f"an expression is at most {MAX_SRC} characters")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(src.strip(), mode="eval")
    except SyntaxError as e:
        raise ExprError(f"this is not a valid expression ({str(e.msg)[:60]})") from None
    except Exception:  # noqa: BLE001 - RecursionError, MemoryError, a null byte: one answer
        raise ExprError("this is not a valid expression") from None
    count, names, fns = [0], {}, set()

    def walk(n, depth):
        count[0] += 1
        if depth > MAX_DEPTH or count[0] > MAX_NODES:
            raise ExprError("this expression is too long or too deeply nested")
        t = type(n).__name__
        if not isinstance(n, _OK):
            raise ExprError(f"{_BAD.get(t, t)} cannot be used in an expression")
        if isinstance(n, ast.Constant) and not (n.value is None or isinstance(n.value, (bool, int, float, str))):
            raise ExprError("only numbers, text, True, False and None are allowed as values")
        if isinstance(n, ast.Name) and n.id.startswith("_") or isinstance(n, ast.Attribute) and n.attr.startswith("_"):
            raise ExprError("a name starting with _ cannot be used")
        if isinstance(n, ast.Name):
            names[n.id] = None
        if isinstance(n, ast.Call):
            f = n.func
            if not isinstance(f, ast.Name):
                raise ExprError("only a function name can be called")
            if f.id not in FUNCS:
                raise ExprError(f"unknown function {f.id!r}")
            fns.add(f.id)
            lo, hi = FUNCS[f.id][1:]
            if n.keywords or not lo <= len(n.args) <= hi:
                raise ExprError(f"{f.id} takes {lo if lo == hi else f'{lo} to {hi}'} positional arguments")
            for a in n.args:
                walk(a, depth + 1)
            return
        for c in ast.iter_child_nodes(n):
            walk(c, depth + 1)

    walk(tree, 0)
    return tree.body, tuple(names), frozenset(fns)


def calls(src) -> frozenset:
    """The functions an expression calls (ExprError when it is not one)."""
    return _parse(_strip(src))[2]


def check(src, names) -> None:
    """Static check of an expression (with or without the leading "="): ExprError for a syntax error, a refused construct, an unknown function,
    a wrong argument count or a name that is not in `names`. Computes nothing."""
    for n in _parse(_strip(src))[1]:
        if n not in names:
            raise ExprError(f"unknown name {n!r}")


# ---- computing ----------------------------------------------------------------------------------------------------------------------

def _num(x, what):
    if isinstance(x, (bool, int, float)):
        return int(x) if isinstance(x, bool) else x
    raise ExprError(f"{what} needs a number, not {_kind(x)}")


def _int(x, what):
    x = _num(x, what)
    if isinstance(x, float):
        if not x.is_integer():
            raise ExprError(f"{what} needs a whole number")
        x = int(x)
    return x


def _txt(x, what="this"):
    """How a scalar reads as text: None is empty, 3.0 is 3, 0.30000000000000004 is 0.3."""
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        return str(int(x)) if x.is_integer() and abs(x) < BIG else f"{x:.15g}"
    raise ExprError(f"{what} needs text or a number, not {_kind(x)}")


as_text = _txt


def _fits(n):
    if n > MAX_TEXT:
        raise ExprError(f"a text is at most {MAX_TEXT} characters")


def _list(x, what):
    if x is None:
        return []
    if isinstance(x, (list, tuple)):
        return list(x)
    raise ExprError(f"{what} needs a list, not {_kind(x)}")


def _cell(row, i):
    """Column i of a row: a list takes a whole number, an object (a row of a source such as tmk.stats) takes a key."""
    if isinstance(row, dict):
        return row.get(i) if isinstance(i, str) else None
    return row[i] if isinstance(row, (list, tuple)) and isinstance(i, int) and -len(row) <= i < len(row) else None


def _col_of(i, what):
    return i if isinstance(i, str) else _int(i, what)


def _sort_key(v):
    return (0, v) if isinstance(v, (int, float)) else (1, v) if isinstance(v, str) else (1, "")


def _order(op, a, b):
    if a is None or b is None:
        return False
    num = isinstance(a, (bool, int, float)) and isinstance(b, (bool, int, float))
    if not (num or isinstance(a, str) and isinstance(b, str)):
        raise ExprError(f"cannot compare {_kind(a)} with {_kind(b)}")
    return op(a, b)


_ORDER = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


def _same(e, a, b):
    """a == b by a walk of our own that spends a step per pair of values (and per 64 characters of text): a structure that shares its parts can
    hold a compare that is exponential in what it takes to hold it, and a C call that never reaches its end is not a thing a definition may start."""
    todo = [(a, b)]
    while todo:
        x, y = todo.pop()
        if x is y:
            continue
        xs, ys = isinstance(x, (list, tuple)), isinstance(y, (list, tuple))
        if xs and ys:
            if len(x) != len(y):
                return False
            e.spend(len(x))
            todo.extend(zip(x, y, strict=True))
        elif isinstance(x, dict) and isinstance(y, dict):
            if x.keys() != y.keys():
                return False
            e.spend(len(x))
            todo.extend((v, y[k]) for k, v in x.items())
        elif xs or ys or isinstance(x, dict) or isinstance(y, dict):
            return False
        else:
            if isinstance(x, str):
                e.spend(len(x) // 64)
            if x != y:
                return False
    return True


def _in(e, a, b):
    if b is None or a is None:
        return False
    if isinstance(b, str):
        if not isinstance(a, str):
            raise ExprError("'in' on text needs a text")
        e.spend(len(b) // 128)
        return a in b
    if isinstance(b, dict):
        return isinstance(a, str) and a in b
    if isinstance(b, (list, tuple)):
        e.spend(len(b))
        return any(_same(e, a, x) for x in b)
    raise ExprError(f"cannot use 'in' on {_kind(b)}")


class _Eval:
    def __init__(self, names, fuel):
        self.names, self.fuel, self.spend = names, fuel, fuel.spend

    def value(self, n):
        self.spend()
        return getattr(self, "n_" + type(n).__name__)(n)

    def n_Constant(self, n):
        return _norm(n.value) if isinstance(n.value, (int, float)) and not isinstance(n.value, bool) else n.value

    def n_Name(self, n):
        if n.id not in self.names:
            raise ExprError(f"unknown name {n.id!r}")
        return self.names[n.id]

    def n_List(self, n):
        self.spend(len(n.elts))
        if len(n.elts) > MAX_LIST:
            raise ExprError(f"a list is at most {MAX_LIST} items")
        return self.fuel.made([self.value(e) for e in n.elts])

    def n_IfExp(self, n):
        return self.value(n.body if self.value(n.test) else n.orelse)

    def n_BoolOp(self, n):
        r = None
        for e in n.values:
            r = self.value(e)
            if bool(r) == isinstance(n.op, ast.Or):
                break
        return r

    def n_UnaryOp(self, n):
        v = self.value(n.operand)
        if isinstance(n.op, ast.Not):
            return not v
        if v is None:
            return None
        v = _num(v, "a sign")
        return _norm(-v if isinstance(n.op, ast.USub) else v)

    def n_BinOp(self, n):
        a, b, op = self.value(n.left), self.value(n.right), type(n.op)
        if a is None or b is None:
            return None
        if op is ast.Add and isinstance(a, str) and isinstance(b, str):
            _fits(len(a) + len(b))
            self.spend(len(a) // 64 + 1)
            return a + b
        if op is ast.Add and isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            self.spend(len(a) + len(b))
            if len(a) + len(b) > MAX_LIST:
                raise ExprError(f"a list is at most {MAX_LIST} items")
            return self.fuel.made([*a, *b])
        sign = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%"}[op]
        if not all(isinstance(v, (bool, int, float)) for v in (a, b)):
            raise ExprError(f"cannot use {sign} on {_kind(a)} and {_kind(b)}")
        a, b = int(a) if isinstance(a, bool) else a, int(b) if isinstance(b, bool) else b
        if sign in ("/", "//", "%") and b == 0:
            raise ExprError("division by zero")
        try:
            r = a + b if sign == "+" else a - b if sign == "-" else a * b if sign == "*" else a / b if sign == "/" else a // b if sign == "//" else a % b
        except OverflowError:
            raise ExprError("the result is not a finite number") from None
        return _norm(r)

    def n_Compare(self, n):
        left = self.value(n.left)
        for op, c in zip(n.ops, n.comparators, strict=True):
            right, t = self.value(c), type(op)
            if t is ast.Eq:
                ok = _same(self, left, right)
            elif t is ast.NotEq:
                ok = not _same(self, left, right)
            elif t is ast.In:
                ok = _in(self, left, right)
            elif t is ast.NotIn:
                ok = not _in(self, left, right)
            else:
                ok = _order(_ORDER[t], left, right)
            if not ok:
                return False
            left = right
        return True

    def n_Subscript(self, n):
        v, i = self.value(n.value), self.value(n.slice)
        if v is None or i is None:
            return None
        if isinstance(v, (list, tuple, str)):
            i = _int(i, "an index")
            return v[i] if -len(v) <= i < len(v) else None
        if isinstance(v, dict):
            return v.get(i) if isinstance(i, str) else None
        raise ExprError(f"cannot take an item of {_kind(v)}")

    def n_Attribute(self, n):
        v = self.value(n.value)
        if v is None:
            return None
        if isinstance(v, dict):
            return v.get(n.attr)
        raise ExprError(f"cannot read .{n.attr} of {_kind(v)}")

    def n_Call(self, n):
        args = [self.value(a) for a in n.args]
        return FUNCS[n.func.id][0](self, *args)


def evaluate(src, names, fuel=None):
    """The value of an expression (with or without the leading "=") over `names` (a dict). ExprError for anything wrong; nothing else escapes."""
    try:
        return _Eval(names, fuel if fuel is not None else Fuel()).value(_parse(_strip(src))[0])
    except ExprError:
        raise
    except Exception as e:  # noqa: BLE001 - the contract is one error type, whatever a value or the platform does
        raise ExprError(f"this cannot be computed ({type(e).__name__})") from None


# ---- the functions ------------------------------------------------------------------------------------------------------------------

def _unary(name, fn):
    def f(e, x):
        return None if x is None else _norm(fn(_num(x, name)))
    return f


def _round(e, x, n=0):
    if x is None:
        return None
    n = _int(n, "round's digits")
    if not 0 <= n <= 15:
        raise ExprError("round keeps 0 to 15 digits")
    x = _num(x, "round")
    if isinstance(x, int) or abs(x) >= BIG:
        return x
    q = Decimal(repr(x)).quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_UP)     # half away from zero on the shortest text of x: 2.5 is 3, 2.675 is 2.68
    return int(q) if n == 0 else float(q)


def _clamp(e, x, lo, hi):
    return None if x is None else _norm(max(_num(lo, "clamp"), min(_num(hi, "clamp"), _num(x, "clamp"))))


def _int_of(e, x):
    x = _to_num(x)
    return None if x is None else _norm(math.trunc(_num(x, "int")))


def _to_num(x):
    if isinstance(x, str):
        if len(x) > 64 or not _NUMBER.fullmatch(x):
            return None
        v = float(x)
        return _norm(int(v) if re.fullmatch(r"\s*[-+]?\d+\s*", x) and abs(int(x)) <= BIG else v)
    return x


def _num_of(e, x):
    x = _to_num(x)
    return None if x is None else _norm(_num(x, "num"))


def _picks(e, name, args):
    items = args[0] if len(args) == 1 and isinstance(args[0], (list, tuple)) else args
    e.spend(len(items) // 4 + len(args))
    return [_num(v, name) for v in items if v is not None]


def _min(e, *args):
    v = _picks(e, "min", args)
    return min(v) if v else None


def _max(e, *args):
    v = _picks(e, "max", args)
    return max(v) if v else None


def _sum(e, x):
    x = _list(x, "sum")
    e.spend(len(x))
    return _norm(sum(_num(v, "sum") for v in x if v is not None))


def _len(e, x):
    if x is None:
        return 0
    if isinstance(x, (str, list, tuple, dict)):
        return len(x)
    raise ExprError(f"len needs text or a list, not {_kind(x)}")


def _str(e, x):
    return _txt(x, "str")


def _digits(d, what):
    d = _int(d, what)
    if not 0 <= d <= 12:
        raise ExprError(f"{what} is 0 to 12")
    return d


def _fmt(e, x, digits=0):
    if x is None:
        return "-"
    if isinstance(x, str):
        return x
    return f"{_num(x, 'fmt'):.{_digits(digits, 'fmt digits')}f}"


def _bytes(e, x):
    if x is None:
        return "-"
    v, sign = abs(_num(x, "bytes")), "-" if _num(x, "bytes") < 0 else ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{sign}{v:.0f} B" if unit == "B" else f"{sign}{v:.1f} {unit}" if v < 10 else f"{sign}{v:.0f} {unit}"
        v /= 1024


def _pct(e, x, digits=0):
    return "-" if x is None else f"{_num(x, 'pct'):.{_digits(digits, 'pct digits')}f}%"


def _dur(e, x):
    if x is None:
        return "-"
    s = int(max(_num(x, "dur"), 0))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}d {h}h" if d else f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s" if m else f"{s}s"


def _clock(e, t, fmt="%H:%M:%S"):
    if t is None:
        return "-"
    if not isinstance(fmt, str) or len(fmt) > 64 or not _CLOCK.fullmatch(fmt):
        raise ExprError("clock takes a format of %H %M %S %d %m %Y %y %j %a %A %b %B %p %I")
    t = _num(t, "clock")
    if abs(t) > 4e10:
        raise ExprError("clock takes seconds since 1970")
    try:
        return time.strftime(fmt, time.localtime(t))
    except (OverflowError, OSError, ValueError):
        raise ExprError("clock takes seconds since 1970") from None


def _case(name, fn):
    def call(e, s):
        s = _txt(s, name)
        e.spend(len(s) // 256)      # (a text of capitals that become two letters costs more than a plain one)
        return fn(s)
    return call


def _replace(e, s, a, b):
    s, a, b = _txt(s, "replace"), _txt(a, "replace"), _txt(b, "replace")
    if not a:
        raise ExprError("replace needs something to look for")
    e.spend(len(s) // 64 + 1)
    _fits(len(s) + s.count(a) * (len(b) - len(a)))
    return s.replace(a, b)


def _split(e, s, sep):
    s, sep = _txt(s, "split"), _txt(sep, "split")
    if not sep:
        raise ExprError("split needs a separator")
    e.spend(len(s) // 64 + 1)
    if s.count(sep) + 1 > MAX_LIST:
        raise ExprError(f"a list is at most {MAX_LIST} items")
    return s.split(sep)


def _join(e, x, sep=""):
    x, sep = _list(x, "join"), _txt(sep, "join")
    e.spend(len(x))
    parts = [_txt(v, "join") for v in x]
    if sum(map(len, parts)) + len(sep) * max(len(parts) - 1, 0) > MAX_TEXT:
        raise ExprError(f"a text is at most {MAX_TEXT} characters")
    return sep.join(parts)


def _contains(e, x, y):
    return _in(e, y, x)


def _startswith(e, s, p):
    return _txt(s, "startswith").startswith(_txt(p, "startswith"))


def _slice(e, x, a, b=None):
    if x is None:
        return None
    if not isinstance(x, (str, list, tuple)):
        raise ExprError(f"slice needs text or a list, not {_kind(x)}")
    e.spend(len(x) // 16 + 1)
    r = x[None if a is None else _int(a, "slice"):None if b is None else _int(b, "slice")]
    return r if isinstance(r, str) else list(r)


def _pad(e, s, n):
    s, n = _txt(s, "pad"), _int(n, "pad")
    if abs(n) > MAX_TEXT:
        raise ExprError(f"a text is at most {MAX_TEXT} characters")
    e.spend(abs(n) // 256)      # what it makes is paid for: a frame of 8,192-character pads made 163 MB
    return s.ljust(n) if n >= 0 else s.rjust(-n)


def _push(e, x, item, most):
    x, most = _list(x, "push"), _int(most, "push's max")
    if not 1 <= most <= MAX_LIST:
        raise ExprError(f"push keeps 1 to {MAX_LIST} items")
    e.spend(len(x) // 4 + 1)
    return e.fuel.made([*x, item][-most:])


def _col(e, rows, i):
    rows, i = _list(rows, "col"), _col_of(i, "col")
    e.spend(len(rows))
    return [_cell(r, i) for r in rows]


def _sort(e, rows, i, desc=False):
    rows, i = _list(rows, "sort"), _col_of(i, "sort")
    e.spend(len(rows))
    have = [r for r in rows if _cell(r, i) is not None]
    return sorted(have, key=lambda r: _sort_key(_cell(r, i)), reverse=bool(desc)) + [r for r in rows if _cell(r, i) is None]


def _filter(e, rows, i, text):
    rows, i, text = _list(rows, "filter"), _col_of(i, "filter"), _txt(text, "filter").lower()
    e.spend(len(rows))
    return rows if not text else [r for r in rows if isinstance(_cell(r, i), (str, int, float)) and text in _txt(_cell(r, i)).lower()]


def _toggle(e, x, item):
    """The list without `item` when it holds it (every item equal to it, by the language's own ==), else the list with `item` at its end: an open
    and close in one call. None is an empty list; None as the item changes nothing, as no list holds None for a compare."""
    x = _list(x, "toggle")
    e.spend(len(x))
    if item is None:
        return e.fuel.made(x)
    kept = [v for v in x if not _same(e, item, v)]
    if len(kept) == len(x):
        if len(x) >= MAX_LIST:
            raise ExprError(f"a list is at most {MAX_LIST} items")
        kept = [*x, item]
    return e.fuel.made(kept)


def _find(e, rows, key, value):
    """The first row whose `key` (a column number for a row that is a list, a key for an object) equals `value`, else None: a row that has no such
    column, a list that is None and a value that is None find nothing (a missing value is no id)."""
    rows = _list(rows, "find")
    e.spend(len(rows))
    if key is None or value is None:
        return None
    key = _col_of(key, "find")
    return next((r for r in rows if _same(e, _cell(r, key), value)), None)


def _get(e, x, key, default=None):
    if isinstance(x, dict):
        v = x.get(key) if isinstance(key, str) else None
    elif isinstance(x, (list, tuple)) and key is not None:
        k = _int(key, "get")
        v = x[k] if -len(x) <= k < len(x) else None
    else:
        v = None
    return default if v is None else v


def _keys(e, x):
    if x is None:
        return []
    if not isinstance(x, dict):
        raise ExprError(f"keys needs an object, not {_kind(x)}")
    e.spend(len(x) // 16)
    return sorted(x)[:MAX_LIST]


def _json(e, *args):
    raise ExprError("json needs TMK_APP_ENGINE=kernel")


FUNCS = {
    "json": (_json, 1, 2), "abs": (_unary("abs", abs), 1, 1), "floor": (_unary("floor", math.floor), 1, 1), "ceil": (_unary("ceil", math.ceil), 1, 1),
    "round": (_round, 1, 2), "clamp": (_clamp, 3, 3), "int": (_int_of, 1, 1), "num": (_num_of, 1, 1), "min": (_min, 1, 8), "max": (_max, 1, 8), "sum": (_sum, 1, 1),
    "len": (_len, 1, 1), "str": (_str, 1, 1), "fmt": (_fmt, 1, 2), "bytes": (_bytes, 1, 1), "pct": (_pct, 1, 2), "dur": (_dur, 1, 1),
    "clock": (_clock, 1, 2), "upper": (_case("upper", str.upper), 1, 1), "lower": (_case("lower", str.lower), 1, 1),
    "strip": (_case("strip", str.strip), 1, 1), "replace": (_replace, 3, 3), "split": (_split, 2, 2), "join": (_join, 1, 2),
    "contains": (_contains, 2, 2), "startswith": (_startswith, 2, 2), "slice": (_slice, 2, 3), "pad": (_pad, 2, 2), "push": (_push, 3, 3),
    "col": (_col, 2, 2), "sort": (_sort, 2, 3), "filter": (_filter, 3, 3), "toggle": (_toggle, 2, 2), "find": (_find, 3, 3), "get": (_get, 2, 3), "keys": (_keys, 1, 1),
    "if_none": (lambda e, x, d: d if x is None else x, 2, 2),
}
