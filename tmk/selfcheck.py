"""Self-validation helpers (Phase 3.5): the in-weights POST expectation and output checks.

post_expected(seed) is a Python port of kernel/builtins/post.c with exact 32-bit C semantics (no reference
interpreter, no wasmtime). The host runs 'post <nonce>' with a fresh random nonce and compares the line, so a
candidate that hard-codes POST output can never pass; post.c itself is pinned by SHA-256 (POST_SHA256)."""

from __future__ import annotations

import hashlib
import os
import secrets

from .kernel import ROOT

M32 = 0xFFFFFFFF
RESERVED = frozenset({"post"})   # never grown, optimized, spliced or tas-assembled over (B1)
POST_C = os.path.join(ROOT, "kernel", "builtins", "post.c")


def _fib(n):
    return n if n < 2 else _fib(n - 1) + _fib(n - 2)


def post_expected(seed=0):
    h = (7 + (seed & 4095)) & M32
    mem = [0] * 4
    for i in range(4):
        v = (h * 5 + i) & 1023
        v = v + (v >> 2) if v & 1 else v - (v >> 1) + (h << 1)
        mem[i] = v & 255
        h = (h + v) & 4095
    for i in range(4):
        h = (h + mem[3 - i] // 7 + mem[i] % 10) & 4095
    return (h * 3 + _fib(5)) & 65535


def post_line(seed=0):
    return "POST %04x\n" % post_expected(seed)


def nonce():
    return 1 + secrets.randbelow(4095)


def post_cmd(seed):
    return "post %d" % seed


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


POST_SHA256 = _sha(POST_C)


def post_source_ok(builtins_dir):
    """The post.c in builtins_dir is byte-identical to the pinned repo post.c."""
    p = os.path.join(builtins_dir, "post.c")
    return os.path.exists(p) and _sha(p) == POST_SHA256


def post_ok(stdout, seed=0):
    """True iff the 'post <seed>' record of a step / batch session is exactly post_line(seed)."""
    body = stdout.replace("\x05", "")
    cmd = "$ post\n" if seed == 0 and "$ post\n" in body else "$ " + post_cmd(seed) + "\n"
    for rec in body.split("\x1e"):
        if rec.startswith(cmd):
            return rec.split("\n", 1)[1].replace("\x15", "") == post_line(seed)
    return False


CTRL = "".join(chr(c) for c in range(32) if chr(c) not in "\n\t") + "\x7f"


def has_ctrl(text, allow="\x1e\x15"):
    return any(ch in CTRL and ch not in allow for ch in text)
