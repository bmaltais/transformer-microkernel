"""Self-validation helpers (Phase 3.5): the in-weights POST expectation and output checks.

post_expected() is a Python port of kernel/builtins/post.c with exact 32-bit C semantics (no reference interpreter,
no wasmtime). The kernel compares against the same POST_EXPECT constant and prints "POST OK <hex>"."""

from __future__ import annotations

import os
import re

from .kernel import ROOT

M32 = 0xFFFFFFFF


def _fib(n):
    return n if n < 2 else _fib(n - 1) + _fib(n - 2)


def post_expected(seed=7):
    h = seed & M32
    mem = [0] * 8
    for i in range(8):
        v = (h * 5 + i) & 1023
        v = v + (v >> 2) if v & 1 else v - (v >> 1) + (h << 1)
        mem[i] = v & 255
        h = (h + v) & 4095
    for i in range(8):
        h = (h + mem[7 - i] // 7 + mem[i] % 10) & 4095
    return (h * 3 + _fib(10)) & 65535


POST_EXPECT = post_expected()
POST_LINE = "POST OK %04x\n" % POST_EXPECT
CTRL = "".join(chr(c) for c in range(32) if chr(c) not in "\n\t") + "\x7f"


def post_source_expect(path=os.path.join(ROOT, "kernel", "builtins", "post.c")):
    with open(path) as f:
        m = re.search(r"#define POST_EXPECT (0x[0-9a-fA-F]+)u?", f.read())
    return int(m.group(1), 16) if m else None


def post_ok(stdout):
    """True iff the 'post' record of a step / batch session is exactly the expected line."""
    body = stdout.replace("\x05", "")
    for rec in body.split("\x1e"):
        if rec.startswith("$ post\n"):
            return rec.split("\n", 1)[1].replace("\x15", "") == POST_LINE
    return False


def has_ctrl(text, allow="\x1e\x15"):
    return any(ch in CTRL and ch not in allow for ch in text)
