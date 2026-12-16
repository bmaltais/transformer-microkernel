"""Phase 3.6: in-weights Tiny C compiler 'tc' -> tas -> zero-replay live splice -> native weight-executable tool.
clang, wasmtime and the reference interpreter are patched to raise for the whole pipeline (zero external oracle)."""
import contextlib
import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dma_mount

from tmk import dma
from tmk import kernel as K
from tmk import userfs as U
from tmk.evolve import EvolvingShell, make_proposer
from tmk.kernel import KERNEL_BIN, shell_segments
from tmk.runner import ENGINE
from tmk.shell import LiveShell, strip_echo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bench"))
from wasmmap import wasm_names

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def q(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def write_src(sh, path, lines):
    sh.run(f'echo "{q(lines[0])}" > {path}')
    for ln in lines[1:]:
        sh.run(f'echo "{q(ln)}" >> {path}')


AR = ["int ar() {", "  int a = 7, b = 3;", "  puti(a + b * 2 - (a - b) / 2); putc(' ');", "  puti(-a % b); print(\" \");",
      "  puti(a / -b); putc(32);", "  puti(!0 + !5 + (a > b) + (a <= b) + (a == 7) + (b != 3)); putc(' ');",
      "  puti(12345 * 678);", "  puts(\"\\t\\\"q\\\"\\\\\");", "  return 0;", "}"]
AR_OUT = "11 -1 -2 3 8369910\t\"q\"\\\n"
FIB = ["// fibonacci + factorial", "int fib() {", "  int i = 0, a = 0, b = 1, t, f = 1;", "  while (i < 10) { puti(a); putc(' '); t = a + b; a = b; b = t; i = i + 1; }",
       "  /* 10! */ i = 1;", "  while (i <= 10) { f = f * i; i = i + 1; }", "  if (a == 55) print(\"ok \"); else puts(\"bad\");", "  puti(f % 1000);", "  putc('\\n');", "  return a - 55;", "}"]
FIB_OUT = "0 1 1 2 3 5 8 13 21 34 ok 800\n"


# the reported helper-call regression: kernel calls with negative operands and puti from a spliced tool
HC = ["int hc() {", "  int m = 0 - 2147483647;", "  puti(42); puti(6*7); putc(48+7/2); putc(48+7%4); putc(32); puti(0-5);",
      "  puti(-7 / 2); puti(-7 % 2); puti(7 % -2); putc(32); puti(-6 * -7); puti(m - 1);",
      "  putc(32); puti(5 / 0); puti(5 % 0); puti(1000000 / 7);", "}"]
HC_OUT = "424233 -5-3-11 42-2147483648 05142857"


def boom(*a, **k):
    raise AssertionError("external compiler/oracle used")


@contextlib.contextmanager
def _no_wasmtime():
    """`import wasmtime` fails inside. (mock.patch.dict(sys.modules) would also forget every module imported meanwhile, yaml's among them, and the
    next import of it would break the C loader of the tests that run after this module.)"""
    had = sys.modules.get("wasmtime", _ABSENT)
    sys.modules["wasmtime"] = None
    try:
        yield
    finally:
        if had is _ABSENT:
            sys.modules.pop("wasmtime", None)
        else:
            sys.modules["wasmtime"] = had


_ABSENT = object()


@pytest.fixture(scope="module")
def tc_session(module_kernel_copy):
    """Four consecutive sessions on one live kernel (each boots the spliced weights, no replay): keeps every session's
    KV context well below the length where a long session starts misreading tokens."""
    live, tmp = module_kernel_copy
    r = {"live": live, "tmp": tmp}
    with mock.patch.object(K, "compile_kernel", boom), mock.patch("tmk.evolve.compile_kernel", boom), \
            mock.patch.object(K, "reference_trace", boom), mock.patch.object(K, "wasmtime_stdout", boom), \
            _no_wasmtime():
        def session():
            sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9,
                               turn_max_tokens=30_000_000)
            assert sh.ev.oracle == "self"
            sh.run("mkdir /src")
            sh.run("cd /src")
            return sh
        sh = session()
        sh.run("echo kept > k.txt")
        write_src(sh, "ar.c", AR)
        r["tc_ar"] = sh.run("tc ar.c -o ar.tas")
        r["ar_tas"] = strip_echo(sh.run("cat ar.tas")["stdout"])
        r["tas_ar"] = sh.run("tas ar.tas")
        r["ar"] = sh.run("ar")
        r["pwd"] = sh.run("pwd")
        r["cat"] = sh.run("cat k.txt")
        sh.close()
        sh = session()
        write_src(sh, "fib.c", FIB)
        r["tc_fib"] = sh.run("tc fib.c fib.tas")
        r["tas_fib"] = sh.run("tas fib.tas")
        r["fib"] = sh.run("fib")
        sh.close()
        sh = session()
        write_src(sh, "hc.c", HC)
        r["tc_hc"] = sh.run("tc hc.c -o hc.tas")
        r["tas_hc"] = sh.run("tas hc.tas")
        r["hc"] = sh.run("hc")
        r["ar2"] = sh.run("ar")              # tool spliced in the previous session still runs
        sh.close()
        sh = session()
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
        write_src(sh, "e7.c", ["int e7() {", "  int a = 1", "}"])
        r["e7"] = sh.run("tc e7.c -o e7.tas")
        r["ls"] = strip_echo(sh.run("ls")["stdout"])
        # safety
        write_src(sh, "p.c", ["int post() { return 0; }"])
        r["post"] = sh.run("tc p.c -o p.tas")
        write_src(sh, "a.c", ["int a() { return 0; }"])
        r["post_n"] = sh.run("tc a.c -n post -o p.tas")
        write_src(sh, "cb.c", ["int cb() {", "  putc(4); putc('A'); putc(5); putc(30); putc(127); putc('\\t'); putc(66); putc('\\n');", "}"])
        r["tc_cb"] = sh.run("tc cb.c -o cb.tas")
        r["tas_cb"] = sh.run("tas cb.tas")
        r["cb"] = sh.run("cb")
        r["pwd2"] = sh.run("pwd")
        r["sh"] = sh
        yield r
        sh.close()


def test_tiny_c_runtime_avoids_unlowerable_sign_idioms():
    """Root cause of the Phase 3.6 helper bug: the vendor lowering turns i32.shr_s by a non-multiple of 8 into a logical
    shift and a non-constant i32.xor into i32.ne (exact only for 0/1), so clang's abs idiom (x ^ x>>31) - x>>31
    produced garbage (puti(42) printed 1, 7/2 gave 1). The integer runtime and tc must never contain either pattern."""
    from transformer_vm.compilation.decoder import decode

    raw = Path(os.path.join(os.path.dirname(KERNEL_BIN), "microkernel.wasm")).read_bytes()
    mod = decode(raw)
    names = wasm_names(raw)
    nimp = sum(1 for imp in mod.imports if imp.kind == 0)
    checked = set()
    for fi, func in enumerate(mod.functions):
        nm = names.get(fi + nimp, "")
        if not (nm.startswith(("tmk_", "dm_", "tc_", "fmt_int", "putn_fd", "in_ram")) or nm == "cmd_tc"):
            continue
        checked.add(nm)
        ins = func.instructions
        for j, x in enumerate(ins):
            prev = ins[j - 1]
            if x.opcode == 0x75:   # i32.shr_s
                assert prev.opcode == 0x41 and (prev.immediates[0] & 31) % 8 == 0, (nm, j)
            if x.opcode == 0x73:   # i32.xor
                assert prev.opcode == 0x41, (nm, j)
            if x.opcode in (0x71, 0x72):   # i32.and / i32.or: lowered as select(), exact only for 0/1 operands or a constant mask
                assert prev.opcode == 0x41 or 0x45 <= prev.opcode <= 0x4F, (nm, j)
            if nm in ("tmk_sb", "tmk_sw"):   # every store of a compiled tool: the lowering expands a mask, a shift or a rotate into many instructions
                assert not 0x71 <= x.opcode <= 0x78, (nm, j)
    abi = {"tmk_ram", "tmk_sb", "tmk_sw", "tmk_ix", "tmk_p4", "tmk_seek", "tmk_lit", "tmk_puts", "tmk_argc", "tmk_argv", "tmk_open",
           "tmk_read", "tmk_getc", "tmk_close", "tmk_strlen", "tmk_strcmp", "tmk_atoi", "tmk_fopen", "tmk_write", "tmk_unlink", "tmk_mkdir", "tmk_rename",
           "tmk_opendir", "tmk_readdir", "tmk_hash"}
    assert len(checked) >= 10 and abi <= checked, abi - checked


@pytest.mark.parametrize("sub", ["", "lane"])      # the base kernel, and the lane kernel (the base plus the app builtin: build-out/lane)
def test_kernel_has_no_shift_by_a_variable(sub):
    """clang folds a chain of compares (c == ' ' || c == '|' ...) into a bit test, 1 << c & mask. The lowering does a shift by a variable one bit a
    round: about 1100 tokens for one character (it was a fifth of a shell session). An empty asm barrier between the compares stops the fold."""
    from transformer_vm.compilation.decoder import decode

    path = Path(os.path.join(os.path.dirname(KERNEL_BIN), sub, "microkernel.wasm"))
    if not path.exists():
        pytest.skip("run ./build.sh first")
    raw = path.read_bytes()
    mod, names = decode(raw), wasm_names(raw)
    nimp = sum(1 for imp in mod.imports if imp.kind == 0)
    bad = [(names.get(fi + nimp, fi), j) for fi, func in enumerate(mod.functions) for j, x in enumerate(func.instructions)
           if 0x74 <= x.opcode <= 0x76 and func.instructions[j - 1].opcode != 0x41]
    assert not bad, bad


def test_shell_quotes_protect_semicolons():
    assert shell_segments('echo "a; b" > f; ls') == ['echo "a; b" > f', " ls"]
    assert shell_segments('echo "x\\"; y" ; z') == ['echo "x\\"; y" ', " z"]
    assert shell_segments("a;b\nc") == ["a", "b", "c"]
    assert shell_segments("echo 'a; b || c' > f; ls") == ["echo 'a; b || c' > f", " ls"]       # single quotes protect too, and nothing escapes inside them
    assert shell_segments("echo 'x\\'; y' ; z") == ["echo 'x\\'", " y' ; z"]      # the `'` after the `y` opens a quote (anywhere in a word, as in sh) that holds the rest
    assert shell_segments("echo 'a'b'; c'd; e") == ["echo 'a'b'; c'd", " e"]      # a word goes on across quotes
    assert shell_segments("echo \"it's\"; echo a'b; c") == ["echo \"it's\"", " echo a'b; c"]      # a `'` inside `"` opens nothing; in the middle of a word it opens a quote that never closes
    assert shell_segments("echo 'open; ls") == ["echo 'open; ls"]


@pytest.mark.slow
def test_tc_compiles_inside_weights_and_live_splices(tc_session):
    s = tc_session
    assert strip_echo(s["tc_ar"]["stdout"]) == ""
    assert ".tool ar\n" in s["ar_tas"] and "call tmk_mul" in s["ar_tas"] and "call tmk_div" in s["ar_tas"]
    assert strip_echo(s["hc"]["stdout"]) == HC_OUT
    for k in ("tas_ar", "tas_fib", "tas_hc", "tas_cb"):
        rec = s[k]["tas"]
        assert rec["pass"] and rec["live"] and rec["replay_tokens"] == 0, (k, rec)
    assert strip_echo(s["ar"]["stdout"]) == AR_OUT
    assert strip_echo(s["fib"]["stdout"]) == FIB_OUT
    assert strip_echo(s["pwd"]["stdout"]) == "/src\n" and strip_echo(s["cat"]["stdout"]) == "kept\n"
    assert strip_echo(s["ar2"]["stdout"]) == AR_OUT


@pytest.mark.slow
def test_tc_diagnostics_are_line_numbered_and_write_nothing(tc_session):
    s = tc_session
    exp = {"e1": "tc: line 3: undefined variable", "e2": "tc: line 2: syntax", "e3": "tc: line 3: overflow",
           "e4": "tc: line 2: duplicate variable", "e5": "tc: line 2: unclosed", "e6": "tc: line 4: trailing junk", "e7": "tc: line 3: expected ';'"}
    for k, msg in exp.items():
        out = strip_echo(s[k]["stdout"])
        assert msg in out, (k, out)
        assert k + ".tas" not in s["ls"], k
        assert s[k].get("tas") is None


@pytest.mark.slow
def test_tc_safety_reserved_post_and_control_bytes(tc_session):
    s = tc_session
    assert "reserved name 'post'" in strip_echo(s["post"]["stdout"])
    assert "reserved name 'post'" in strip_echo(s["post_n"]["stdout"])
    assert strip_echo(s["cb"]["stdout"]) == "A\tB\n"
    assert strip_echo(s["pwd2"]["stdout"]) == "/src\n"


@pytest.mark.slow
def test_tc_tools_survive_cold_boot(tc_session):
    live = tc_session["live"]
    journal = json.loads(Path(os.path.join(live.out_dir, "ext_tools.json")).read_text())
    assert [t["name"] for t in journal if t["kind"] == "tas"] == ["ar", "fib", "hc", "cb"]
    with mock.patch.object(K, "reference_trace", boom), mock.patch.object(K, "wasmtime_stdout", boom):
        cold = LiveShell(live.path("bin"), live.path("txt"))   # fresh engine on the spliced weights, no replay
        out = [strip_echo(cold.run(x)["stdout"]) for x in ("ar", "fib", "hc", "cb")]
        cold.close()
    assert out == [AR_OUT, FIB_OUT, HC_OUT, "A\tB\n"]


# ---- tc against gcc: the kernel's own tc compiles each program, a small tas interpreter runs it, gcc runs the same source.
import shutil
import subprocess
import tempfile

SHIM = r'''#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#undef putc
#undef getc
#define putc tc_putc
#define getc tc_getc
#define puts tc_puts
#define open tc_open
#define read tc_read
#define close tc_close
#define strlen tc_strlen
#define strcmp tc_strcmp
#define atoi tc_atoi
#define print tc_print
#define getchar tc_getchar
static void tc_putc(int c) { c &= 255; if (c < 32 && c != 9 && c != 10) return; if (c == 127) return; putchar(c); }
static void puti(int n) { printf("%d", n); }
static void tc_puts(const char *s) { printf("%s\n", s); }
static void tc_print(const char *s) { printf("%s", s); }
static FILE *tc_fds[64];
static int tc_open(const char *p) { int i; FILE *f; if (!p) return -1; f = fopen(p, "rb"); if (!f) return -1; for (i = 3; i < 64; i++) if (!tc_fds[i]) { tc_fds[i] = f; return i; } return -1; }
static int tc_read(int fd, char *b, int n) { return fd == 0 ? (int)fread(b, 1, n, stdin) : (int)fread(b, 1, n, tc_fds[fd]); }
static int tc_getc(int fd) { return fd == 0 ? fgetc(stdin) : fgetc(tc_fds[fd]); }
static int tc_getchar(void) { return fgetc(stdin); }
static int tc_close(int fd) { if (fd > 2) fclose(tc_fds[fd]); tc_fds[fd] = 0; return 0; }
static int tc_strlen(const char *s) { return (int)__builtin_strlen(s); }
static int tc_strcmp(const char *a, const char *b) { return __builtin_strcmp(a, b); }
static int tc_atoi(const char *s) { return atoi(s); }
static int hash(const char *s, int n) { unsigned h = 0; while (n > 0) { h = h * 5 + (unsigned char)*s; s++; n--; } return h & 255; }
'''
RAM, RAMSZ = 0x20000, 0x20000


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >> 31 else v


class TasRun:
    """Runs tc's tas text the way the kernel's runtime ABI would (tool RAM only, argv at 0x100, files and stdin as data)."""

    def __init__(self, tas, argv=(), stdin=b"", files=None):
        self.prog, self.lab = [], {}
        for ln in tas.split("\n"):
            ln = ln.strip()
            if not ln or ln.startswith(".tool"):
                continue
            if ln.startswith(".func"):
                ln = ln.split()[1] + ":"
            if ln.endswith(":"):
                self.lab[ln[:-1]] = len(self.prog)
            else:
                t = ln.split(None, 1)
                self.prog.append((t[0], t[1] if len(t) > 1 else None))
        self.ram, self.kmem, self.out, self.lit, self.steps = bytearray(RAMSZ), bytearray(0x10000), bytearray(), 0, 0
        self.files, self.fds, self.nfd, self.argv = files or {}, {0: (stdin, 0)}, 3, ["tool", *argv]
        p = 0x1000
        for i, a in enumerate(self.argv):
            b = a.encode() + b"\0"
            self.kmem[p:p + len(b)] = b
            self.kmem[0x100 + 4 * i:0x104 + 4 * i] = p.to_bytes(4, "little")
            p += len(b)

    def rb(self, a):
        a &= 0xFFFFFFFF
        if RAM <= a < RAM + RAMSZ:
            return self.ram[a - RAM]
        assert a < 0x10000, f"bad read {a:x}"
        return self.kmem[a]

    def cstr(self, a):
        s = bytearray()
        while self.rb(a):
            s.append(self.rb(a)); a += 1
        return bytes(s)

    def putc(self, c):
        c &= 255
        if (c >= 32 or c in (9, 10)) and c != 127:
            self.out.append(c)

    def sw(self, a, v, n):
        a &= 0xFFFFFFFF
        if RAM <= a and a + n <= RAM + RAMSZ:
            for i in range(n):
                self.ram[a - RAM + i] = (v >> (8 * i)) & 255
        return v

    def tool_store(self, a, v, n):
        """tool.store8 / tool.store: each byte is written when its own address is in tool RAM (a word across an end writes the bytes inside)."""
        for i in range(n):
            if RAM <= (a + i) & 0xFFFFFFFF < RAM + RAMSZ:
                self.ram[((a + i) & 0xFFFFFFFF) - RAM] = (v >> (8 * i)) & 255

    def ext(self, n, st):
        pop = st.pop
        if n == "tmk_putc": self.putc(pop())
        elif n == "tmk_puti": self.out += str(s32(pop())).encode()
        elif n in ("tmk_mul", "tmk_div", "tmk_mod"):
            b, a = s32(pop()), s32(pop())
            q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1) if b else 0
            st.append(s32(a * b if n == "tmk_mul" else q if n == "tmk_div" else (a - q * b if b else a)))
        elif n == "tmk_ram": [self.ram.__setitem__(i, 0) for i in range(min(pop(), RAMSZ))]
        elif n == "tmk_sb": v, a = pop(), pop(); st.append(self.sw(a, v, 1))
        elif n == "tmk_sw": v, a = pop(), pop(); st.append(self.sw(a, v, 4))
        elif n == "tmk_ix": i, b = pop(), pop(); st.append((b + 4 * i) & 0xFFFFFFFF)
        elif n == "tmk_p4":
            w = pop() & 0xFFFFFFFF
            while w & 255: self.putc(w); w >>= 8
        elif n == "tmk_seek": self.lit = pop()
        elif n == "tmk_lit": self.sw(self.lit, pop(), 4); self.lit += 4
        elif n == "tmk_puts": [self.putc(c) for c in self.cstr(pop())]
        elif n == "tmk_argc": st.append(len(self.argv))
        elif n == "tmk_argv": st.append(0x100)
        elif n == "tmk_open":
            p = pop(); path = self.cstr(p).decode() if p else None
            if path in self.files: self.fds[self.nfd] = (self.files[path], 0); st.append(self.nfd); self.nfd += 1
            else: st.append(-1)
        elif n == "tmk_read":
            c, buf, fd = pop(), pop(), pop(); d, o = self.fds[fd]; ch = d[o:o + c]; self.fds[fd] = (d, o + len(ch))
            for i, x in enumerate(ch): self.sw(buf + i, x, 1)
            st.append(len(ch))
        elif n == "tmk_getc":
            d, o = self.fds[pop()]
            st.append(d[o] if o < len(d) else -1)
            self.fds[0 if d is self.fds[0][0] else next(k for k, v in self.fds.items() if v[0] is d)] = (d, o + (o < len(d)))
        elif n == "tmk_close": pop(); st.append(0)
        elif n == "tmk_strlen": st.append(len(self.cstr(pop())))
        elif n == "tmk_strcmp": b, a = self.cstr(pop()), self.cstr(pop()); st.append((a > b) - (a < b))
        elif n == "tmk_atoi": st.append(int(self.cstr(pop()) or 0))
        elif n == "tmk_hash":
            k, a, h = s32(pop()), pop(), 0
            for i in range(max(k, 0)): h = h * 5 + self.rb(a + i)
            st.append(h & 255)
        else: raise AssertionError("extern " + n)

    def run(self, maxsteps=30_000_000):
        st, pc, frames, loc, M = [], 0, [], {}, 0xFFFFFFFF
        while True:
            op, a = self.prog[pc]; pc += 1; self.steps += 1
            assert self.steps < maxsteps, "step limit"
            if op == "i32.const": st.append(int(a, 0) & M)
            elif op == "local.get": st.append(loc.get(int(a), 0))
            elif op == "local.set": loc[int(a)] = st.pop()
            elif op == "local.tee": loc[int(a)] = st[-1]
            elif op == "local.addi": i, k = a.split(","); loc[int(i)] = (loc.get(int(i), 0) + int(k, 0)) & M
            elif op in ("tool.store8", "tool.store"): v, ad = st.pop(), st.pop(); self.tool_store(ad, v, 1 if op == "tool.store8" else 4)
            elif op == "drop": st.pop()
            elif op == "i32.add": y = st.pop(); st[-1] = (st[-1] + y) & M
            elif op == "i32.sub": y = st.pop(); st[-1] = (st[-1] - y) & M
            elif op == "i32.eqz": st[-1] = int(st[-1] == 0)
            elif op in ("i32.eq", "i32.ne", "i32.lt_s", "i32.gt_s", "i32.le_s", "i32.ge_s"):
                y, x = s32(st.pop()), s32(st.pop())
                st.append(int({"eq": x == y, "ne": x != y, "lt_s": x < y, "gt_s": x > y, "le_s": x <= y, "ge_s": x >= y}[op[4:]]))
            elif op == "i32.load": st[-1] = sum(self.rb(st[-1] + i) << (8 * i) for i in range(4))
            elif op == "i32.load8_u": st[-1] = self.rb(st[-1])
            elif op == "br": pc = self.lab[a]
            elif op == "br_if":
                if st.pop(): pc = self.lab[a]
            elif op == "call":
                if a in self.lab: frames.append((pc, loc)); loc = {}; pc = self.lab[a]
                else: self.ext(a, st)
            elif op == "return":
                if not frames: return s32(st.pop())
                pc, loc = frames.pop()
            else: raise AssertionError("op " + op)


def tc_batch(sources, jobs=3):
    """tc on the engine for every source; returns [(tas text or None, stderr line)]."""
    from tmk.runner import run_engine

    scripts = []
    for src in sources:
        w = "".join(f'echo "{q(ln)}" {">" if i == 0 else ">>"} a.c\n' for i, ln in enumerate(src.split("\n")))
        scripts.append(w + "tc a.c -o a.s\ncat a.s\n")
    res, _ = run_engine(scripts, jobs=jobs)
    out = []
    for r in res:
        so = r["stdout"].replace("\x1e", "").split("$ tc a.c -o a.s\n")[-1]
        out.append((None, so.split("$ cat")[0].strip()) if "no such file" in so else (so.split("$ cat a.s\n")[-1], ""))
    return out


def gcc_run(src, argv=(), stdin=b"", files=None):
    d = tempfile.mkdtemp(prefix="tc_gcc_")
    try:
        Path(d + "/n.c").write_text(SHIM + src)
        subprocess.run(["gcc", "-w", "-O0", "-o", d + "/n", d + "/n.c"], check=True)
        for k, v in (files or {}).items():
            Path(d + "/" + k).write_bytes(v)
        p = subprocess.run([d + "/n", *argv], input=stdin, capture_output=True, cwd=d, timeout=20, check=False)
        return p.stdout, p.returncode
    finally:
        shutil.rmtree(d, ignore_errors=True)


def assert_same(src, tas, argv=(), stdin=b"", files=None):
    assert tas is not None, "tc failed"
    t = TasRun(tas[tas.find("call F0\n"):], argv, stdin, files)
    rc = t.run()
    want, wrc = gcc_run(src, argv, stdin, files)
    assert (bytes(t.out), rc) == (want, wrc if wrc < 128 else 1), (bytes(t.out), want, rc, wrc)   # a negative exit code is 1


# the corpus: precedence, short circuit, nested calls, recursion, compound assignment, ++/-- on every kind of lvalue, loops with
# break/continue, block scope, strings, char **argv, arrays, negative division, ?: chains, mixed && || (), and programs that
# stress the peephole state (tc_lt/tc_ls after labels, ternaries, calls, folded indexes)
CORPUS_C1 = r'''int g = 5;
int ga[8];
char gb[16];
char *names[3] = {"alpha", "beta", "gamma"};
int sq(int x) { return x * x; }
int add3(int a, int b, int c) { return a + b + c; }
int fact(int n) { if (n <= 1) return 1; return n * fact(n - 1); }
int cnt(char *s) { int n = 0; while (*s) { n++; s++; } return n; }
int side;
int bump(void) { side++; return side; }
int main(int argc, char **argv) {
  int i, j, k;
  int a[5];
  char c;
  char *p;
  int *q;
  puti(1 + 2 * 3 - 4 / 2 % 3); putc(10);
  puti((1 + 2) * (3 - 4)); putc(10);
  puti(10 - 3 - 2); putc(10);
  puti(100 / 7 / 2); putc(10);
  puti(-7 / 2); putc(' '); puti(-7 % 3); putc(' '); puti(7 / -2); putc(' '); puti(7 % -3); putc(10);
  puti(1 < 2); puti(2 < 1); puti(2 <= 2); puti(3 >= 4); puti(1 == 1); puti(1 != 1); putc(10);
  puti(1 && 2); puti(0 && bump()); puti(1 || bump()); puti(0 || 0); puti(0 || 5); puti(3 && 0); putc(10);
  puti(side); putc(10);
  puti(!5); puti(!0); puti(!!7); puti(-(-3)); puti(- -3); putc(10);
  puti(1 ? 2 : 3); puti(0 ? 2 : 3); puti(1 ? 0 ? 5 : 6 : 7); putc(10);
  puti(sq(sq(3)) + add3(1, sq(2), fact(4))); putc(10);
  g += 3; g *= 2; g -= 1; g /= 3; g %= 4; puti(g); putc(10);
  g = 10; puti(g++); puti(g); puti(++g); puti(g--); puti(--g); putc(10);
  for (i = 0; i < 8; i++) ga[i] = i * i;
  for (i = 0; i < 8; i++) { puti(ga[i]); putc(' '); } putc(10);
  i = 2; ga[i++] += 10; ga[i++] *= 2; puti(i); puti(ga[2]); puti(ga[3]); putc(10);
  ga[3]++; ga[3]++; --ga[4]; puti(ga[3]); puti(ga[4]); puti(ga[5]++); puti(ga[5]); putc(10);
  for (i = 0; i < 4; i++) gb[i] = 'a' + i; gb[4] = 0;
  puts(gb);
  p = gb; p++; puti(*p); putc(*p++); putc(*p); putc(p[1]); putc(10);
  p = gb + 2; putc(*p); p = p - 1; putc(*p); putc(10);
  puti(p - gb); putc(10);
  q = ga; q++; puti(*q); q = q + 2; puti(*q); puti(q[1]); q -= 1; puti(*q); putc(10);
  q = &ga[3]; puti(*q); *q = 99; puti(ga[3]); q++; puti(*q); putc(10);
  p = &gb[1]; putc(*p); putc(10);
  puts(names[1]); puts(names[2]); puti(cnt(names[0])); puti(cnt("hello")); putc(10);
  p = "xyz"; putc(p[0]); putc(p[2]); putc(10);
  for (i = 0; i < 3; i++) { for (j = 0; j < 3; j++) { if (j == 1) continue; if (i == 2) break; puti(i * 10 + j); putc(' '); } } putc(10);
  i = 0; while (1) { i++; if (i > 5) break; if (i % 2) continue; puti(i); } putc(10);
  i = 0; while (i < 3) { int t = i * 2; { int t = 100; puti(t); } puti(t); i++; } putc(10);
  i = 1; { int i = 2; puti(i); } puti(i); putc(10);
  puti(argc); putc(10);
  c = 65; putc(c); c++; putc(c); putc(10);
  k = (i = 3) + (j = 4); puti(k); puti(i); puti(j); putc(10);
  i = j = k = 9; puti(i + j + k); putc(10);
  puti(2147483647); puti(-2147483647); puti(100000 * 3); puti(1000000 / 7); putc(10);
  print("a\tb\\\"q\"\n");
  i = 3; while (i--) puti(i); putc(10);
  if (i == -1) puts("neg"); else puts("pos");
  if (0) puts("no"); else if (1) puts("elseif"); else puts("no");
  puti(ga[1 + 1]); puti(ga[7]); puti(gb[1]); putc(10);
  return fact(5) - 100;
}
'''
CORPUS_TOPWORDS = r'''// topwords: print the 5 most frequent words of a file (or of stdin)
char store[6000];
char *words[300];
int counts[300];
int nwords;
int used;

int lower(int c) {
  if (c >= 'A' && c <= 'Z') return c + 32;
  return c;
}

int is_letter(int c) {
  return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

int find(char *w) {
  int i;
  for (i = 0; i < nwords; i++) {
    if (strcmp(words[i], w) == 0) return i;
  }
  return -1;
}

int add(char *w) {
  int n = strlen(w), i;
  if (nwords >= 300 || used + n + 1 > 6000) return -1;
  words[nwords] = store + used;
  for (i = 0; i <= n; i++) store[used + i] = w[i];
  used += n + 1;
  counts[nwords] = 0;
  nwords++;
  return nwords - 1;
}

void show(int rank, int k) {
  puti(rank);
  print(". ");
  puti(counts[k]);
  putc(' ');
  puts(words[k]);
}

int main(int argc, char **argv) {
  int fd = 0, c, len = 0, k, r, best, total = 0;
  char w[40];
  if (argc > 1) {
    fd = open(argv[1]);
    if (fd < 0) {
      print("cannot open ");
      puts(argv[1]);
      return 1;
    }
  }
  while (1) {
    c = getc(fd);
    if (c >= 0 && is_letter(c)) {
      if (len < 39) { w[len] = lower(c); len++; }
      continue;
    }
    if (len > 0) {
      w[len] = 0;
      k = find(w);
      if (k < 0) k = add(w);
      if (k >= 0) { counts[k]++; total++; }
      len = 0;
    }
    if (c < 0) break;
  }
  close(fd);
  for (r = 1; r <= 5; r++) {
    best = -1;
    for (k = 0; k < nwords; k++)
      if (counts[k] > 0 && (best < 0 || counts[k] > counts[best])) best = k;
    if (best < 0) break;
    show(r, best);
    counts[best] = 0 - counts[best];
  }
  print("total ");
  puti(total);
  putc(10);
  return 0;
}
'''
CORPUS_QUALS = r'''static const int K = 3;
static int g[4];
const char *msg = "hi";
static int sum(const int a[], int n) { int i, s = 0; for (i = 0; i < n; i++) s += a[i]; return s; }
int len(const char s[]) { int n = 0; while (s[n]) n++; return n; }
int first(char *argv[]) { return argv[0][0]; }
int cls(int x) {
  if (x == 0) return 10; else if (x == 1) return 11; else if (x == 2) return 12; else if (x == 3) return 13;
  else if (x == 4) return 14; else if (x == 5) return 15; else return 99;
}
int proto(int a);
int proto(int a) { return a + 1; }
int many(int a, int b, int c, int d, int e, int f, int g, int h, int i, int j) { return a + 2*b + 3*c + 4*d + 5*e + 6*f + 7*g + 8*h + 9*i + 10*j; }
int main(int argc, char **argv) {
  const int x = 5; char *const p = "abc"; int i; int arr[3] = {1, 2, 3};
  g[1] = 4; puti(sum(arr, 3) + sum(g, 4) + K + x); putc(32);
  puti(len(msg) + len(p)); putc(32); puti(first(argv) == 0 ? 0 : 1); putc(32);
  for (i = 0; i < 8; i++) { puti(cls(i)); putc(32); }
  puti(proto(4)); putc(32); puti(many(1,2,3,4,5,6,7,8,9,10)); putc(10);
  return 0;
}
'''
CORPUS_PEEP1 = r'''int g[6]; int cnt; int f(int x) { cnt++; return x * 2; }
int pick(int c, int a, int b) { return c ? a < b : a > b; }
int main() {
  int a = 3, b = 5, x, i = 0, c = 0; int *p = g; char s[8];
  g[0] = 1; g[1] = 9; g[2] = 4; g[3] = 4; s[0] = 'a'; s[1] = 'b';
  if (a < b) x = 1; else x = 2; if (x) puti(x); if (!(a < b)) puti(7); else puti(8); putc(10);
  puti(a < b); puti(a > b); puti(!(a == b)); puti(!!(a < b)); puti((a < b) + (b < a) + (a <= 3) + (b >= 6)); putc(10);
  puti(g[0] < g[1]); puti(g[2] == g[3]); puti(g[1] > g[2] && g[2] >= g[3]); puti(p[1] != p[2]); puti(*(p + 1) < *p); putc(10);
  while (i < 4 && g[i] < 9) i++; puti(i); i = 0; while (i++ < 5) c += i; puti(c); puti(i); putc(10);
  if ((x = f(2)) > 3) puti(x); if (f(1) < 3 || f(5) > 100) puti(cnt); if (!f(0)) puti(99); putc(10);
  if (pick(1, 1, 2) == 1) puti(5); if (pick(0, 1, 2) == 0) puti(6); puti(a < b == 1); puti(a < b != b < a); putc(10);
  i = (x = 3) < 4; puti(i + x); puti(x == 3 ? a < b : a > b); puti(a ? b ? 1 : 2 : 3); puti(c ? 0 : a > b ? 10 : 20); putc(10);
  puti(s[0] < s[1]); puti(s[1] - s[0]); puti(g[1] / g[2] > 2); puti(-g[1] < -g[2]); puti(g[i % 3] + g[1] - g[2] * 2); putc(10);
  for (i = 0; i < 3; i++) { if (i == 1) continue; puti(i < 2); } putc(10);
  puti(!a + !!b + !(a - 3)); puti(a-- > 2); puti(--b < 5); puti(a++ == 2); puti(a); puti(b); putc(10);
  g[1]++; g[2] += g[1]++; puti(g[1] > g[2]); puti(g[2]); p++; puti(*p > p[1]); puti(p[1]--); puti(*++p); putc(10);
  return cnt;
}
'''
CORPUS_PEEP2 = r'''int t[8]; char b[16];
int h(int n) { if (n <= 0) return 0; return n + h(n - 1); }
int up(char *s) { int n = 0; while (*s) { if (*s >= 'a' && *s <= 'z') n++; s++; } return n; }
int main(int argc, char **argv) {
  int i, j, k = 0, m; char *w = "Hello, tiny c!"; int *q = t;
  for (i = 0; i < 8; i++) t[i] = i * i - 10;
  for (i = 0; i < 8; i++) { m = t[i] < 0 ? -t[i] : t[i]; if (m % 2 == 0 && !(m > 20)) k += m; else if (m > 20 || m == 1) k -= 1; }
  puti(k); putc(32); puti(h(10)); putc(32); puti(up(w)); putc(32); puti(argc); putc(10);
  for (i = 0; i < 3; i++) for (j = 0; j < 3; j++) { if (j > i) break; if ((i + j) % 2) continue; puti(i * 3 + j); } putc(10);
  i = 5; { int i = 2; { int i = i + 1; puti(i); } puti(i); } puti(i); putc(10);
  t[i - 3] = t[i - 4] + (t[1] = 7); puti(t[1]); puti(t[2]); q[3] += q[1] -= 2; puti(q[3]); puti(q[1]); putc(10);
  i = 0; b[i++] = 'x'; b[i++] = 'y'; b[i] = 0; puts(b); b[0]++; --b[1]; puts(b); putc(b[0] < b[1] ? 'T' : 'F'); putc(10);
  puti(-7 / 2); puti(-7 % 3); puti(7 / -2); puti(7 % -3); puti(-8 / -2); putc(32); puti(1 || 0 && 0); puti((1 || 0) && 0); puti(2 + 3 * 4 - 6 / 2 % 2); putc(10);
  puti(t[argc + 1] * 2 > t[3] ? t[2] : t[7]); puti(*(q + 2) + *q++ + *q); puti(argv[0][0] > 0); putc(10);
  return 0;
}
'''

CORPUS_HASH = r'''char w[24]; int bucket[256];
int main(int argc, char **argv) {
  int i, n = 0, k = 0;
  for (i = 0; i < 20; i++) w[i] = 'a' + i * 7 % 26;   /* 20 bytes; the string ends at the array's zero */
  w[20] = 0;
  puti(hash(w, 20)); putc(32); puti(hash(w, 0)); putc(32); puti(hash(w + 3, 9)); putc(32); puti(hash("hello", strlen("hello"))); putc(32); puti(hash("x", -4)); putc(10);
  for (i = 0; i < 20; i++) bucket[hash(w + i, 20 - i)]++;
  for (i = 0; i < 256; i++) { if (bucket[i]) n++; if (bucket[i] > k) k = bucket[i]; }
  puti(n); putc(32); puti(k); putc(10);
  return 0;
}
'''

TEXT = b"the quick brown fox jumps over the lazy dog. The dog barks; the fox runs away! Quick quick QUICK.\nA fox is a fox.\n" * 3
GCC = pytest.mark.skipif(shutil.which("gcc") is None, reason="gcc not found")
CASES = [  # (source, argv, stdin, files)
    (CORPUS_C1, ("x",), b"", None), (CORPUS_QUALS, ("x",), b"", None), (CORPUS_PEEP1, (), b"", None), (CORPUS_PEEP2, ("a", "b"), b"", None), (CORPUS_HASH, ("prog",), b"", None),
    (CORPUS_TOPWORDS, ("t.txt",), b"", {"t.txt": TEXT}), (CORPUS_TOPWORDS, (), TEXT, None), (CORPUS_TOPWORDS, ("nofile",), b"", None),
    (Path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tc_tools", "stores.c")).read_text(), (), b"", None)]   # every store and increment form


@pytest.fixture(scope="module")
def tc_out():
    srcs = []
    for c in CASES:
        if c[0] not in srcs:
            srcs.append(c[0])
    return dict(zip(srcs, tc_batch(srcs)))


@GCC
@pytest.mark.parametrize("i", range(len(CASES)))
def test_tc_matches_gcc(tc_out, i):
    src, argv, stdin, files = CASES[i]
    assert_same(src, tc_out[src][0], argv, stdin, files)


def deep(n, a, b):
    return a * n + "1" + b * n


# source, message the output must hold (the line number is the first one); each stops tc without writing the output
ERRORS = [
    ("int wide() {\n  xxxx\n}", "line 2: undefined variable"),
    ("int f(int a) { return a; }\nint main() {\n return f(1,\n 2\n);\n}", "line 3: bad call"),
    ("int main() {\n int a; int\n a\n;\n}", "line 3: duplicate variable"),
    ("int f() { return 1; }\nint f() { return 2; }\nint main() { return f(); }", "line 2: duplicate name"),
    ("int g;\nint g;\nint main() { return 0; }", "line 2: duplicate name"),
    ("int f;\nint f() { return 2; }", "line 2: duplicate name"),
    ("int f() { return 2; }\nint f;", "line 2: duplicate name"),
    ("int f(int a);\nint f(int a, int b) { return 1; }", "line 2: duplicate name"),
    ("int f();\nint main() { return f(); }", "line 2: undefined function"),
    ("int main() { static int x; return 0; }", "line 1: no local static"),
    ("int main() {\n  int a = 1;\n  { int b; int b; }\n}", "line 3: duplicate variable"),
    ("int main() { return " + deep(201, "(", ")") + "; }", "too complex"),
    ("int main() {\n" + "{\n" * 401 + "}\n" * 401 + "}", "too complex"),
    ("int main() { return " + "!" * 400 + "1; }", "too complex"),
    ("int main() { int x = 0; " + "".join(f"if (x == {i:d}) x = 1; else " for i in range(5)) + "x = 2; return x; }" + "\n" * 3 + "int f() { return 0 }", "line 4: expected ';'"),
    ("char b[4000] = {\n" + ("1," * 200 + "\n") * 17 + "};\nint main() { return 0; }", "program too big"),
]


def test_tc_errors_limits_and_no_output(tc_out):
    res = tc_batch([e[0] for e in ERRORS])
    for (src, msg), (tas, err) in zip(ERRORS, res):
        assert tas is None and msg in err, (src[:50], err)


@GCC
def test_tc_deep_nesting_and_else_if_chain_compile_and_run():
    chain = "int main() { int x = 7;\n" + "".join(f"if (x == {i:d}) puti({i:d}); else\n" for i in range(200)) + "puti(-1); return 0; }"
    nest = "int main() { puti(" + deep(150, "(", ")") + ");\n{ { { { puti(2); } } } }\n" + "{" * 150 + "puti(3);" + "}" * 150 + "\nreturn 0; }"
    for src, (tas, err) in zip((chain, nest), tc_batch([chain, nest])):
        assert_same(src, tas)


def test_tc_uses_no_c_stack():
    """Nesting is bounded by TC_DEP (calls, 256 local keys each), not by the 4 KiB C stack: no tc function has a stack frame."""
    from transformer_vm.compilation.decoder import decode

    raw = Path(os.path.join(os.path.dirname(KERNEL_BIN), "microkernel.wasm")).read_bytes()
    mod, names = decode(raw), None
    names = wasm_names(raw)
    nimp = sum(1 for imp in mod.imports if imp.kind == 0)
    for fi, func in enumerate(mod.functions):
        nm = names.get(fi + nimp, "")
        if nm.startswith("tc_") or nm == "cmd_tc":
            assert not [x for x in func.instructions if x.opcode in (0x23, 0x24)], nm


def test_tc_negative_exit_code_becomes_1():
    """ext_dispatch reads a negative result as "no such tool": the entry stub turns it into 1 and keeps 0 and positive values."""
    srcs = [f"int main() {{ return {v:d}; }}" for v in (-1, -300, 0, 5)]
    got = [TasRun(t[0][t[0].find("call F0\n"):]).run() for t in tc_batch(srcs)]
    assert got == [1, 1, 0, 5]


# Found by reading and by fuzzing tc against a C compiler (random programs, 400 of 400 equal after the fixes)
REVIEW_C = r"""int two(int, char *);
int two(int a, char *s) { return a + strlen(s); }
int hit;
int arr[4] = {7, 8, 9};
char *pick(int c) { char *p = "pear"; return c ? p : "plum"; }
int main(int argc, char **argv) {
  int i, n = 0;
  for (i = 0; "abc)\"|"[i]; i++) n++;
  while ("xy"[n - 6]) n++;
  puti(n); putc(10);
  if (n && i ? n > 100 : n) puts("wrong"); else puts("right");
  if (n > 1 && i > 1 ? i : 0) puts("yes");
  puti((argc > 9 ? 0 : pick(1))[1]); putc(10);
  puti(arr[two(0, "") * 2 + 1]); puti(two(2, "abc")); putc(10);
  puts(pick(0)); puti('\r'); putc(10);
  return 0;
}"""


@GCC
def test_tc_review_findings_match_gcc():
    tas, err = tc_batch([REVIEW_C])[0]
    assert tas is not None, err
    assert_same(REVIEW_C, tas)


def test_tc_refuses_what_it_would_get_wrong():
    bad = [("int main() { puti('\\a'); return 0; }", "bad literal"), ('int main() { puts("\\x41"); return 0; }', "bad literal"),
           ("int a[1073741825];\nint main() { return 0; }", "line 1: too big"), ("char a[131073];\nint main() { return 0; }", "line 1: too big"),
           ("int " + "n" * 300 + ";\nint main() { return 0; }", "bad name")]
    for (src, msg), (tas, err) in zip(bad, tc_batch([b[0] for b in bad])):
        assert tas is None and msg in err, (src, err)


@GCC
def test_tc_more_than_a_thousand_labels():
    """Ids are counted as text in one 4 byte word: the four-digit ones must not run into the next variable."""
    src = "int f(int x) {\n  int n = 0;\n" + "".join(f"  if (x == {i:d}) n += {i % 7:d};\n" for i in range(1300)) + "  return n;\n}\nint main() { puti(f(5)); putc(32); puti(f(998)); putc(32); puti(f(1299)); return 0; }"
    sh = LiveShell(max_gen=200_000_000)
    fs = U.UserFS()
    fs.set_file("/tmp/l.c", src.encode())
    assert dma_mount.mount(sh, fs)["via"] == "dma"
    out = strip_echo(sh.run("tc /tmp/l.c -o /tmp/l.s")["stdout"])
    files = dma.dump(sh).files()
    sh.close()
    assert out == "" and "/tmp/l.s" in files, out
    assert_same(src, files["/tmp/l.s"].decode())


# #42 added builtins to tc (fopen write unlink mkdir rename opendir readdir). A source that does not use them must compile to the same bytes
# as before: the sha256 (first 16 hex digits) of `tc SRC -n x -o OUT` for every Tiny C source in the repo, recorded with the compiler of
# the commit that made `tc` store with tool.store8 / tool.store and add with local.addi (re-recorded then; nl.c and rev.c re-recorded when their sources changed, 2026-12-16). A function of one of those names in a source still wins over the builtin.
SAME_BYTES = {"packs/pseudo/pseudo.c": "b7b74957ee5007f4", "packs/textkit/nl.c": "456243f381ed2f04", "packs/textkit/rev.c": "094d111f404c86ad",
              "tests/tc_tools/suite.c": "c5752fbd1edd0cfc", "tests/tc_tools/topwords.c": "4ca38685016d0221"}
SHADOWING = """int write(int fd, char *b, int n) { return n + 1; }
int rename(char *a) { return 7; }
int mkdir;
int readdir() { return 3; }
int main() { puti(write(1, "x", 2)); puti(rename("a")); puti(readdir()); return 0; }
"""


def test_old_sources_compile_to_the_same_bytes_and_a_function_of_a_new_name_wins(tmp_path):
    import hashlib

    from tmk.shell import LiveShell

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with LiveShell(state_dir=str(tmp_path / "s")) as sh:
        def compile_(src):
            with sh.vfs.unscoped():
                sh.vfs.write_file("/tmp/g.c", src.encode())
            err = strip_echo(sh.run("tc /tmp/g.c -n x -o /tmp/g.tas")["stdout"])
            with sh.vfs.unscoped():
                return err, sh.vfs.read_file("/tmp/g.tas") if not err else b""
        for path, want in SAME_BYTES.items():
            err, tas = compile_(Path(os.path.join(root, path)).read_text())
            assert err == "" and hashlib.sha256(tas).hexdigest()[:16] == want, path
        err, tas = compile_(SHADOWING)
        assert err == "" and b"call tmk_write" not in tas and b"call tmk_rename" not in tas and b"call tmk_readdir" not in tas   # the source's own ones
