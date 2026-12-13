"""Issue #12: a higher-level compiler built in Tiny C. packs/pseudo/pseudo.c turns indentation-based pseudocode into Tiny C; `tc`
inside the weights compiles it, so a person's shorthand becomes a tool with no model. Proof on the real engine: pseudo.c builds through
every gate; each example, compiled by it and then built, prints what a hand-written Tiny C program prints and what Python computes;
malformed programs end in exactly one `pseudo: line N: reason` line. (The volume check, random programs against a direct Python
evaluation, ran natively behind a shim and is not part of the suite.)"""
import math
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.cockpit import NO_PROGRAM  # noqa: E402
from tmk import dma, layers as L, userfs as U  # noqa: E402
from tmk.kernel import KERNEL_BIN, KERNEL_TXT  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.runtime import Runtime  # noqa: E402

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"),
              pytest.mark.xdist_group("pseudo")]   # one shared session: one worker, in order

PACK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs", "pseudo")
EXAMPLES = ("primes", "gcd", "collatz", "words")
TEXT = "the quick  brown fox\n\tjumps over\nthe lazy dog \n\nend"
COSTS = []   # (what, lines, tokens, seconds)


def example(name):
    return open(os.path.join(PACK, "examples", name + ".txt")).read()


@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    state = U.StateDir(str(tmp_path_factory.mktemp("pseudo")))
    fs = U.UserFS(cwd="/home")
    for d in ("/tmp", "/home"):
        fs.set_dir(d)
    for name in EXAMPLES:
        fs.set_file(f"/home/{name}.txt", example(name).encode())
    fs.set_file("/home/words.in", TEXT.encode())
    U.save_userfs(state, fs, L.compute_base_abi_hash(KERNEL_TXT))
    r = Runtime(state.path)
    yield r
    r.close()
    for row in COSTS:
        print("cost %-12s %3d lines: %9d tokens %6.2fs" % row)


def out(rt, cmd):
    r = rt.run(cmd)
    assert r["aborted"] is None and not r["missing"], r
    return r["text"]


def built(rt, name, src):
    t0 = time.time()
    res = rt.build(name, src)
    assert res["ok"] and res["stage"] == "done" and res["post"]["ok"], res
    return time.time() - t0


def put(rt, path, text):
    """A file into the live ramfs with no typed tokens (the way Runtime.build places its source)."""
    fs = U.UserFS()
    fs.set_file(path, text if isinstance(text, bytes) else text.encode())
    assert dma.mount(rt.shell.sh, fs)


def compile_text(rt, program):
    put(rt, "/home/in.txt", program)
    return out(rt, "pseudo /home/in.txt")


@pytest.fixture(scope="module")
def compiler(rt):
    src = open(os.path.join(PACK, "pseudo.c")).read()
    steps, real = [], Runtime._raw

    def raw(self, sh, line):
        t0 = time.time()
        st = real(self, sh, line)
        steps.append((line.split()[0], st["generated_tokens"], time.time() - t0))
        return st
    Runtime._raw = raw
    try:
        seconds = built(rt, "pseudo", src)
    finally:
        Runtime._raw = real
    tc, tas = ([s for s in steps if s[0] == "tc"] or [("tc", 0, 0.0)])[-1], ([s for s in steps if s[0] == "tas"] or [("tas", 0, 0.0)])[-1]
    print(f"build pseudo: {len(src)} bytes, tc {tc[1]} tokens {tc[2]:.1f}s, tas {tas[1]} tokens {tas[2]:.1f}s, {seconds:.1f}s in all")
    return src


def test_pseudo_builds_through_every_gate_and_compiles_the_empty_program(rt, compiler):
    """tc, tas, verifier, dry run (no argument, no input: it must end at once), POST, splice."""
    assert "pseudo" in rt.tools()
    assert out(rt, "pseudo") == "int main(int argc, char **argv) {\nreturn 0;\n}\n"
    assert out(rt, "pseudo /home/nothing.txt") == "pseudo: line 0: cannot open the file /home/nothing.txt\n"
    assert out(rt, "cat /home/gcd.txt | pseudo") == out(rt, "pseudo /home/gcd.txt")


def test_an_equals_sign_assigns_like_set(rt, compiler):
    with_set = compile_text(rt, "list a 5\nset x to 3\nset a[x - 1] to x * 2\nsay a[2]\n")
    assert with_set.startswith("int a_") and compile_text(rt, "list a 5\nx = 3\na[x - 1]=x * 2\nsay a[2]\n") == with_set
    assert compile_text(rt, "x == 3\n").startswith("pseudo: line 1: ")
    assert compile_text(rt, "x = x + 1\n") == "pseudo: line 1: 'x' was never set: set a variable before you use it\n"


def test_no_helper_can_be_taken_for_the_tool(rt, compiler):
    """tc starts the function that is named like the tool: a tool called pa once ran the helper that reads an argument."""
    assert built(rt, "pa", compile_text(rt, "say arg 1 + arg 2\n")) and out(rt, "pa 3 4") == "7\n"
    assert compile_text(rt, "# nothing\n") == NO_PROGRAM


# the same programs written by hand in Tiny C: one tool, `hand NAME` runs the one named (a build costs 1.5 s)
HAND = """int comp[60];
int primes() {
  int n, m, count = 0;
  for (n = 2; n < 60; n++) {
    if (comp[n] == 0) {
      puti(n); putc(10);
      count++;
      for (m = n * n; m < 60; m += n) comp[m] = 1;
    }
  }
  puti(count); print(" primes"); putc(10);
  return 0;
}
int gcd(int a, int b) {
  int t;
  while (b != 0) { t = b; b = a % b; a = t; }
  return a;
}
int fact(int n) {
  if (n <= 1) return 1;
  return n * fact(n - 1);
}
int gcds() {
  int i;
  print("gcd of 1071 and 462 is "); puti(gcd(1071, 462)); putc(10);
  for (i = 1; i <= 6; i++) { puti(i); putc(32); puti(gcd(i, 12)); putc(32); puti(fact(i)); putc(10); }
  return 0;
}
int steps(int n) {
  int count = 0;
  while (n != 1) {
    if (n % 2 == 0) n = n / 2; else n = 3 * n + 1;
    count++;
  }
  return count;
}
int collatz() {
  int n, k;
  for (n = 1; n <= 12; n++) {
    puti(n); print(" |");
    for (k = steps(n); k > 0; k--) print("#");
    putc(10);
  }
  return 0;
}
int words() {
  int lines = 0, words = 0, chars = 0, inword = 0, c;
  while ((c = getchar()) != -1) {
    chars++;
    if (c == '\\n') lines++;
    if (c == ' ' || c == '\\n' || c == '\\t') inword = 0;
    else if (inword == 0) { inword = 1; words++; }
  }
  puti(lines); putc(32); puti(words); putc(32); puti(chars); putc(10);
  return 0;
}
int hand(int argc, char **argv) {
  if (argc < 2) return 0;
  if (strcmp(argv[1], "primes") == 0) return primes();
  if (strcmp(argv[1], "gcd") == 0) return gcds();
  if (strcmp(argv[1], "collatz") == 0) return collatz();
  return words();
}
"""


def collatz_steps(n):
    k = 0
    while n != 1:
        n = n // 2 if n % 2 == 0 else 3 * n + 1
        k += 1
    return k


# name -> [(how to run the tool, its name left out; the answer computed in Python)]
PRIMES = [p for p in range(2, 60) if all(p % d for d in range(2, p))]
RUNS = {
    "primes": [("{}", "".join(f"{p}\n" for p in PRIMES) + f"{len(PRIMES)} primes\n")],
    "gcd": [("{}", f"gcd of 1071 and 462 is {math.gcd(1071, 462)}\n"
                   + "".join(f"{i} {math.gcd(i, 12)} {math.factorial(i)}\n" for i in range(1, 7)))],
    "collatz": [("{}", "".join(f"{n} |{'#' * collatz_steps(n)}\n" for n in range(1, 13)))],
    "words": [("cat /home/words.in | {}", f"{TEXT.count(chr(10))} {len(TEXT.split())} {len(TEXT)}\n"),
              ("cat /home/empty.in | {}", "0 0 0\n")],
}


@pytest.fixture(scope="module")
def hand(rt):
    built(rt, "hand", HAND)
    put(rt, "/home/empty.in", b"")


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_compiles_to_what_the_hand_written_tool_does(rt, compiler, hand, name):
    src = example(name)
    lines = sum(1 for ln in src.splitlines() if ln.strip() and not ln.lstrip().startswith("#"))
    r = rt.run(f"pseudo /home/{name}.txt")
    assert r["aborted"] is None and "int main" in r["text"], r
    COSTS.append(("compile " + name, lines, r["tokens"], r["seconds"]))
    built(rt, f"p_{name}", r["text"])
    for how, want in RUNS[name]:
        assert out(rt, how.format(f"p_{name}")) == want
        assert out(rt, how.format(f"hand {name}")) == want


# (program, line, reason): every one of them ends with exactly `pseudo: line N: reason`
BAD = [
    ("say x\n", 1, "'x' was never set: set a variable before you use it"),
    ("set x to 1\nset y to x + z\n", 2, "'z' was never set: set a variable before you use it"),
    ("set x to x + 1\n", 1, "'x' was never set: set a variable before you use it"),
    ("set a to 1\n\n# note\nfoo(3)\n", 4, "'foo' is not a function (no line says `to` and its name)"),
    ("to f a\n  give a\nsay f(1, 2)\n", 3, "'f' is called with the wrong number of arguments"),
    ("to f\n  say 1\nsay f\n", 3, "'f' needs its arguments in ( ), like f(1, 2)"),
    ("set top to 5\nto f\n  say top\n", 3, "'top' was never set: set a variable before you use it"),
    ("if 1\nsay 2\n", 1, "nothing is indented under this line"),
    ("else\n  say 1\n", 1, "else needs an if just above it, at the same indent"),
    ("if 1\n  say 1\nsay 2\nelse\n  say 3\n", 4, "else needs an if just above it, at the same indent"),
    ("stop\n", 1, "stop only works inside a loop"),
    ("if 1\n  skip\n", 2, "skip only works inside a loop"),
    ("while 1\n    say 1\n  say 2\n", 3, "this line is indented differently from the lines above it"),
    ("if 1\n\tsay 1\n", 2, "indent with spaces, not tabs"),
    ('say "abc\n', 1, 'the closing " of a text is missing'),
    ('say "a\\qb"\n', 1, 'text may only use the escapes \\n \\t \\\\ \\"'),
    ("say 3 +\n", 1, "the line ends too soon: a value is missing"),
    ("say (1 + 2\n", 1, "a ) is missing"),
    ("list a\n", 1, "list needs a size, as in: list a 100"),
    ("list a 0\n", 1, "a list holds 1 to 8000 numbers"),
    ("list a 8000\nlist b 8000\nlist c 1\n", 3, "lists hold 16000 numbers at most in all"),
    ("set a to 1\nlist a 5\n", 2, "'a' is already in use"),
    ("set a[1] to 2\n", 1, "'a' is not a list"),
    ("list a 3\nsay a\n", 2, "'a' is a list: write it like NAME[3]"),
    ("set x to 1\nsay x[0]\n", 2, "'x' is not a list"),
    ("set if to 3\n", 1, "'if' is a word of the language and cannot be a name"),
    ("say 1 + and\n", 1, "'and' is a word of the language, not a value"),
    ("for i 1 to 3\n  say i\n", 1, "for needs `from`, as in: for i from 1 to 10"),
    ("for i from 1\n  say i\n", 1, "for needs `to`, as in: for i from 1 to 10"),
    ("to f a a\n  give a\n", 1, "'a' is already in use"),
    ("to f\n  give 1\nto f\n  give 2\n", 3, "'f' is defined twice"),
    ("to f\n  give 1\nset f to 2\n", 3, "'f' is already in use"),
    ("if 1\n  to f\n    say 1\n", 2, "a function (`to`) must start at the left margin"),
    ("to\n  say 1\n", 1, "the line ends too soon: a name is missing"),
    ("set a to 1\nset b to 2\nif a < b < 3\n  say 1\n", 3, "'<' is not understood here"),
    ("to f a\n  give a\nf(1) = 3\n", 3, "'=' is not understood here"),
    ("x 3\n", 1, "'x' does not start a line I know"),
    ("say 1 2 )\n", 1, "')' is not understood here"),
    ("say " + "(" * 60 + "1" + ")" * 60 + "\n", 1, "this is nested too deeply"),
    ("say \xe9\n", 1, "'?' is not understood here"),
    ("set x to 1\nsubtract 1 x\n", 2, "subtract needs `from`, as in: subtract 1 from x"),
    ("set x to 1\nadd 1\n", 2, "add needs `to`, as in: add 1 to x"),
    ("repeat\n  say 1\n", 1, "the line ends too soon: a value is missing"),
    ("set abcdefghijklmnopqrst to 1\n", 1, "'abcdefghijklmnopqrst' is too long for a name (19 characters at most)"),
    ("say 1234567890\n", 1, "'1234567890' is too big (9 digits at most)"),
    ("say 'ab'\n", 1, "a character in single quotes is one letter, like 'a' or '\\n'"),
    ("set x to 1\nsay x,\n", 2, "the line ends too soon: an item is missing after the comma"),
    ("if 1 then\n  say 1\nelse if\n  say 2\n", 3, "the line ends too soon: a value is missing"),
    ("".join("  " * i + f"for i{i} from 1 to 2\n" for i in range(9)) + "  " * 9 + "say 1\n", 9, "loops are nested too deeply (8 at most)"),
    ("".join(f"set v{i} to {i}\n" for i in range(49)), 49, "'v48' has too many variables (48 at most in one function)"),
]


def test_every_malformed_program_ends_with_one_error_line(rt, compiler):
    t0 = time.time()
    for program, line, reason in BAD:
        got = compile_text(rt, program.encode("latin-1") if "\xe9" in program else program)
        assert got == f"pseudo: line {line}: {reason}\n", program
    print(f"{len(BAD)} malformed programs in {time.time() - t0:.1f}s")


def test_names_calls_in_any_order_lists_and_loops(rt, compiler):
    """int, puts, getc, k0, ac, pa, main are Tiny C words or the compiler's own: the output adds a '_' to every user name. A function may
    be called before it is defined, a list is visible below its line, `arg` works inside a function, stop and skip count rounds."""
    prog = """# a list is global when it is made at the top level
list data 5
set int to 3
set puts to int * 2
set getc to puts + 1
set ac to getc
list char 4
set char[int] to ac
set k0 to 0
for k1 from 1 to 3
  add k1 to k0
say int puts getc ac char[3] k0
fill()
say total(5) total(3)
set x to 7
while x > 0
  repeat 2 times
    if x = 4
      skip
    else if x = 2 or x < 0
      stop
    show x
  say
  subtract 3 from x
say main(5) args
to total n
  set sum to 0
  for i from 0 to n - 1
    add data[i] to sum
  give sum
to fill
  for i from 0 to 4
    set data[i] to even(i) * 10 + i
to even n
  if n mod 2 is 0
    give 1
  otherwise
    give 0
to pa ac
  give ac + arg 1
to main argc
  say argc
  give pa(argc) times 2
"""
    text = compile_text(rt, prog)
    built(rt, "names", text)
    data = [(1 - i % 2) * 10 + i for i in range(5)]
    want, x = f"3 6 7 7 7 6\n{sum(data)} {sum(data[:3])}\n", 7
    while x > 0:
        for _ in range(2):
            if x == 4:
                continue
            if x == 2 or x < 0:
                break
            want += str(x)
        want += "\n"
        x -= 3
    assert out(rt, "names 10") == want + "5\n30 1\n"


def test_a_program_at_the_limits_goes_through_tc(rt, compiler):
    """60 functions, 48 variables, 8 nested loops, 50 nested brackets: nothing pseudo accepts may reach a tc error."""
    funcs = "".join(f"to f{i} x\n  give {'x' if i == 0 else f'f{i - 1}(x)'} + 1\n" for i in range(60))
    names = "".join(f"set v{i} to {i}\n" for i in range(40))
    loops = "".join("  " * i + f"for j{i} from 1 to 2\n" for i in range(8)) + "  " * 8 + "add 1 to v0\n"
    prog = funcs + names + loops + "say f59(0) v0 v39 " + "(" * 50 + "7" + ")" * 50 + "\n" + 'say "a" "b"\n' * 20
    assert len(prog) < 12288
    text = compile_text(rt, prog)
    assert not text.startswith("pseudo:"), text
    built(rt, "limits", text)
    assert out(rt, "limits") == f"60 {2 ** 8} 39 7\n" + "a b\n" * 20
    assert compile_text(rt, "say 1\n" * 2500) == "pseudo: line 1: the program is longer than 12288 bytes\n"


def test_thirty_lines_cost(rt, compiler):
    prog = example("primes") + "\n".join(example("gcd").splitlines()[1:]) + "\n"
    lines = sum(1 for ln in prog.splitlines() if ln.strip() and not ln.lstrip().startswith("#"))
    put(rt, "/home/in.txt", prog)
    r = rt.run("pseudo /home/in.txt")
    assert r["aborted"] is None and "int main" in r["text"], r
    COSTS.append(("thirty", lines, r["tokens"], r["seconds"]))
    assert r["tokens"] < 30_000_000
    assert "gcd_(" in r["text"]
