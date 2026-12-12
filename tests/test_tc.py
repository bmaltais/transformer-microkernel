"""Phase 3.6: in-weights Tiny C compiler 'tc' -> tas -> zero-replay live splice -> native weight-executable tool.
clang, wasmtime and the reference interpreter are patched to raise for the whole pipeline (zero external oracle)."""
import json
import os
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import kernel as K  # noqa: E402
from tmk.evolve import EvolvingShell, make_proposer  # noqa: E402
from tmk.kernel import KERNEL_BIN, shell_segments  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402
from test_tas import live_copy  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def q(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def write_src(sh, path, lines):
    sh.run('echo "%s" > %s' % (q(lines[0]), path))
    for ln in lines[1:]:
        sh.run('echo "%s" >> %s' % (q(ln), path))


AR = ["int ar() {", "  int a = 7, b = 3;", "  puti(a + b * 2 - (a - b) / 2); putc(' ');", "  puti(-a % b); print(\" \");",
      "  puti(a / -b); putc(32);", "  puti(!0 + !5 + (a > b) + (a <= b) + (a == 7) + (b != 3)); putc(' ');",
      "  puti(12345 * 678);", "  puts(\"\\t\\\"q\\\"\\\\\");", "  return 0;", "}"]
AR_OUT = "11 -1 -2 3 8369910\t\"q\"\\\n"
FIB = ["// fibonacci + factorial", "int fib() {", "  int i = 0, a = 0, b = 1, t, f = 1;", "  while (i < 10) { puti(a); putc(' '); t = a + b; a = b; b = t; i = i + 1; }",
       "  /* 10! */ i = 1;", "  while (i <= 10) { f = f * i; i = i + 1; }", "  if (a == 55) print(\"ok \"); else puts(\"bad\");", "  puti(f % 1000);", "  putc('\\n');", "  return a - 55;", "}"]
FIB_OUT = "0 1 1 2 3 5 8 13 21 34 ok 800\n"


def boom(*a, **k):
    raise AssertionError("external compiler/oracle used")


@pytest.fixture(scope="module")
def tc_session():
    live, tmp = live_copy()
    with mock.patch.object(K, "compile_kernel", boom), mock.patch("tmk.evolve.compile_kernel", boom), \
            mock.patch.object(K, "reference_trace", boom), mock.patch.object(K, "wasmtime_stdout", boom), \
            mock.patch.dict(sys.modules, {"wasmtime": None}):
        sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9,
                          turn_max_tokens=30_000_000)
        assert sh.ev.oracle == "self"
        sh.run("mkdir /src")
        sh.run("cd /src")
        sh.run("echo kept > k.txt")
        r = {"sh": sh, "live": live, "tmp": tmp}
        write_src(sh, "ar.c", AR)
        r["tc_ar"] = sh.run("tc ar.c -o ar.tas")
        r["ar_tas"] = strip_echo(sh.run("cat ar.tas")["stdout"])
        r["tas_ar"] = sh.run("tas ar.tas")
        r["ar"] = sh.run("ar")
        r["pwd"] = sh.run("pwd")
        write_src(sh, "fib.c", FIB)
        r["tc_fib"] = sh.run("tc fib.c fib.tas")
        r["tas_fib"] = sh.run("tas fib.tas")
        r["fib"] = sh.run("fib")
        r["cat"] = sh.run("cat k.txt")
        # diagnostics: nothing written on error
        write_src(sh, "e1.c", ["int e1() {", "  int a = 1;", "  b = 2;", "}"])
        r["e1"] = sh.run("tc e1.c -o e1.tas")
        write_src(sh, "e2.c", ["int e2() {", "  puti(1 +);", "}"])
        r["e2"] = sh.run("tc e2.c -o e2.tas")
        write_src(sh, "e3.c", ["int e3() {", "", "  puti(99999999999);", "}"])
        r["e3"] = sh.run("tc e3.c -o e3.tas")
        write_src(sh, "e4.c", ["int e4() {", "  int a; int a;", "}"])
        r["e4"] = sh.run("tc e4.c -o e4.tas")
        write_src(sh, "e5.c", ["int e5() {", "  puts(\"oops);", "}"])
        r["e5"] = sh.run("tc e5.c -o e5.tas")
        write_src(sh, "e6.c", ["int e6() {", "  return 0;", "}", "junk"])
        r["e6"] = sh.run("tc e6.c -o e6.tas")
        r["ls"] = strip_echo(sh.run("ls")["stdout"])
        # safety
        write_src(sh, "p.c", ["int post() { return 0; }"])
        r["post"] = sh.run("tc p.c -o p.tas")
        r["post_n"] = sh.run("tc ar.c -n post -o p.tas")
        write_src(sh, "cb.c", ["int cb() {", "  putc(4); putc('A'); putc(5); putc(30); putc(127); putc('\\t'); putc(66); putc('\\n');", "}"])
        r["tc_cb"] = sh.run("tc cb.c -o cb.tas")
        r["tas_cb"] = sh.run("tas cb.tas")
        r["cb"] = sh.run("cb")
        r["pwd2"] = sh.run("pwd")
        yield r
        sh.close()


def test_shell_quotes_protect_semicolons():
    assert shell_segments('echo "a; b" > f; ls') == ['echo "a; b" > f', " ls"]
    assert shell_segments('echo "x\\"; y" ; z') == ['echo "x\\"; y" ', " z"]
    assert shell_segments("a;b\nc") == ["a", "b", "c"]


def test_tc_compiles_inside_weights_and_live_splices(tc_session):
    s = tc_session
    assert strip_echo(s["tc_ar"]["stdout"]) == ""
    assert s["ar_tas"].startswith(".tool ar\n") and "call tmk_mul" in s["ar_tas"] and "call tmk_div" in s["ar_tas"]
    for k in ("tas_ar", "tas_fib", "tas_cb"):
        rec = s[k]["tas"]
        assert rec["pass"] and rec["live"] and rec["replay_tokens"] == 0, (k, rec)
    assert strip_echo(s["ar"]["stdout"]) == AR_OUT
    assert strip_echo(s["fib"]["stdout"]) == FIB_OUT
    assert strip_echo(s["pwd"]["stdout"]) == "/src\n" and strip_echo(s["cat"]["stdout"]) == "kept\n"


def test_tc_diagnostics_are_line_numbered_and_write_nothing(tc_session):
    s = tc_session
    exp = {"e1": "tc: line 3: undefined variable", "e2": "tc: line 2: syntax", "e3": "tc: line 3: overflow",
           "e4": "tc: line 2: duplicate variable", "e5": "tc: line 2: unclosed string", "e6": "tc: line 4: trailing junk"}
    for k, msg in exp.items():
        out = strip_echo(s[k]["stdout"])
        assert msg in out, (k, out)
        assert k + ".tas" not in s["ls"], k
        assert s[k].get("tas") is None


def test_tc_safety_reserved_post_and_control_bytes(tc_session):
    s = tc_session
    assert "reserved name 'post'" in strip_echo(s["post"]["stdout"])
    assert "reserved name 'post'" in strip_echo(s["post_n"]["stdout"])
    assert strip_echo(s["cb"]["stdout"]) == "A\tB\n"
    assert strip_echo(s["pwd2"]["stdout"]) == "/src\n"


def test_tc_tools_survive_cold_boot(tc_session):
    live = tc_session["live"]
    journal = json.load(open(os.path.join(live.out_dir, "ext_tools.json")))
    assert [t["name"] for t in journal if t["kind"] == "tas"] == ["ar", "fib", "cb"]
    with mock.patch.object(K, "reference_trace", boom), mock.patch.object(K, "wasmtime_stdout", boom):
        cold = LiveShell(live.path("bin"), live.path("txt"))   # fresh engine on the spliced weights, no replay
        out = [strip_echo(cold.run(x)["stdout"]) for x in ("ar", "fib", "cb")]
        cold.close()
    assert out == [AR_OUT, FIB_OUT, "A\tB\n"]
