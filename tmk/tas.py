"""Host side of the in-weights assembler (M6): TMKS1 frame parsing, verifier, linker -> ext-chain region.

Trust model: tas tools are trusted-author code spliced into the kernel's address space. The verifier enforces
structure (ops, control flow, P1 immediates, no INPORT/INBOX stores, no raw 'output'), NOT memory safety: a tool can
still read or write any kernel memory. It is not a sandbox.

The kernel builtin 'tas' (kernel/builtins/tas.c, baked into the weights) assembles ramfs source into a frame;
the host never assembles: it checks the frame, resolves R1 (extern call) relocations against ksyms.json and
builds the region that tmk/splice.py turns into knot rows. Frame:
  TMKS1 <tool> <n> <nrel>
  <op 2hex> <imm 8hex little-endian>[ R1:<extern>]      x n
  END <s1> <s2>        (sums over the 5 raw bytes per instruction, printed as signed i32)
"""

from __future__ import annotations

import bisect
import re

from .splice import IMM_OPS, _ins, _region

OPBYTE = {"return": 0x0F, "call": 0x10, "br": 0x0C, "br_if": 0x0D, "drop": 0x1A, "select": 0x1B, "local.get": 0x20,
          "local.set": 0x21, "local.tee": 0x22, "i32.load": 0x28, "i32.load8_s": 0x2C, "i32.load8_u": 0x2D,
          "i32.load16_s": 0x2E, "i32.load16_u": 0x2F, "i32.store": 0x36, "i32.store8": 0x3A, "i32.store16": 0x3B,
          "i32.const": 0x41, "i32.eqz": 0x45, "i32.eq": 0x46, "i32.ne": 0x47, "i32.lt_s": 0x48, "i32.lt_u": 0x49,
          "i32.gt_s": 0x4A, "i32.gt_u": 0x4B, "i32.le_s": 0x4C, "i32.le_u": 0x4D, "i32.ge_s": 0x4E, "i32.ge_u": 0x4F,
          "i32.add": 0x6A, "i32.sub": 0x6B, "output": 0xFF}
BYTEOP = {v: k for k, v in OPBYTE.items()}
_HDR = re.compile(r"TMKS1 ([A-Za-z0-9_-]{1,15}) (\d{1,7}) (\d{1,7})\n")
_END = re.compile(r"END (-?\d{1,10}) (-?\d{1,10})")
_LINE = re.compile(r"([0-9a-f]{2}) ([0-9a-f]{8})(?: R1:([A-Za-z0-9_]{1,15}))?")
MAX_INS = 16384


def _s32(v):
    return v - (1 << 32) if v >= 1 << 31 else v


def find_frame(stdout):
    """The TMKS1 frame text in a step's stdout (or None)."""
    m = _HDR.search(stdout)
    if not m:
        return None
    n = int(m.group(2))
    lines = stdout[m.end():].split("\n")[:n + 1]
    return m.group(0) + "\n".join(lines) + "\n"


def rename_frame(text, name):
    """The frame with another tool name in its header. The checksum covers the instructions only, so nothing else changes."""
    m = _HDR.match(text)
    if not m:
        raise ValueError("TMKS1: bad header")
    return f"TMKS1 {name} {m.group(2)} {m.group(3)}\n" + text[m.end():]


def parse_frame(text):
    """-> dict(name, ins=[(op, imm, reloc)]). Checks magic, counts, hex well-formedness and the checksum."""
    m = _HDR.match(text)
    if not m:
        raise ValueError("TMKS1: bad header")
    name, n, nrel = m.group(1), int(m.group(2)), int(m.group(3))
    if not 0 < n <= MAX_INS:
        raise ValueError(f"TMKS1: bad instruction count {n}")
    lines = text[m.end():].split("\n")
    if len(lines) < n + 1:
        raise ValueError("TMKS1: truncated frame")
    em = _END.fullmatch(lines[n])
    if not em:
        raise ValueError("TMKS1: missing END trailer")
    s1, s2 = int(em.group(1)), int(em.group(2))
    ins, a, b, rel = [], 0, 0, 0
    for ln in lines[:n]:
        lm = _LINE.fullmatch(ln)
        if not lm:
            raise ValueError(f"TMKS1: bad line {ln!r}")
        ob, raw = int(lm.group(1), 16), bytes.fromhex(lm.group(2))
        if ob not in BYTEOP:
            raise ValueError(f"TMKS1: opcode 0x{ob:02x} not in the 32-op set")
        for x in (ob, *raw):
            a = (a + x) & 0xFFFFFFFF
            b = (b + a) & 0xFFFFFFFF
        imm = int.from_bytes(raw, "little")
        rel += lm.group(3) is not None
        ins.append((BYTEOP[ob], imm, lm.group(3)))
    if rel != nrel:
        raise ValueError("TMKS1: relocation count mismatch")
    if (_s32(a), _s32(b)) != (s1, s2):
        raise ValueError("TMKS1: checksum mismatch")
    return {"name": name, "ins": ins, "text": text}


# The kernel calls a tool can make that reach a file: open it for writing (tmk_fopen), remove, make or move one, or the weight-native
# materializer. tmk_write alone cannot: its fd 0 is a read-only file or a pipe, its fd 1 is the console, a pipe or the target of a `>` the
# line shows, and a descriptor from tmk_open is read-only (tests/test_vfs_live.py holds each of these to it).
FILE_WRITERS = frozenset({"tmk_fopen", "tmk_unlink", "tmk_mkdir", "tmk_rename", "tmk_wfs_open"})


def writes_files(entry) -> bool:
    """True when the grown tool of this journal entry may create, change, move or remove a file: its frame calls one of FILE_WRITERS. The
    one place that says so, and from the spliced code alone (never the name, the usage or the source). Fails closed: an entry without a
    frame that parses (a `text` entry, a broken frame) may do anything."""
    try:
        frame = parse_frame(entry["frame"])
    except (KeyError, TypeError, ValueError):
        return True
    return any(rel in FILE_WRITERS for _, _, rel in frame["ins"])


def verify_body(fr, ksyms):
    """Host verifier (spec 3.6 steps 3-6) on the position-independent body. A tool is one or more functions. The starts are
    pc 0 and the start each `return` declares (return imm = ~(pc - start)); an internal call may only target a start, a return
    must declare the nearest start at or before it, a branch stays in its function, and no function falls into the next."""
    ins = fr["ins"]
    n = len(ins)
    funcs = ksyms["funcs"]
    declared = {i: i + _s32(imm) + 1 for i, (op, imm, _) in enumerate(ins) if op == "return"}
    for i, d in declared.items():
        if not 0 <= d <= i:
            raise ValueError(f"tas verify: return at {i} has imm {_s32(ins[i][1])}, not ~({i} - a function start)")
    starts = sorted({0, *declared.values()})
    is_start = set(starts)   # a call target is looked up once per call: a list search made a 16384-instruction frame take seconds
    for i, (op, imm, rel) in enumerate(ins):
        if op == "output":
            raise ValueError(f"tas verify: raw 'output' at {i} is not allowed (use call tmk_putc, which filters control bytes)")
        k = bisect.bisect_right(starts, i)
        mine, end = starts[k - 1], starts[k] if k < len(starts) else n
        if op in ("br", "br_if") or (op == "call" and rel is None):
            t = i + 1 + _s32(imm)
            if not 0 <= t < n:
                raise ValueError(f"tas verify: pc {i} {op} target {t} outside the tool")
            if op == "call" and t not in is_start:
                raise ValueError(f"tas verify: internal call at {i} must target a function start")
            if op != "call" and not mine <= t < end:
                raise ValueError(f"tas verify: pc {i} {op} target {t} leaves its function")
        if rel is not None and op != "call":   # linking would replace the immediate that is checked here
            raise ValueError(f"tas verify: relocation on {op} at {i}")
        if rel is not None:
            if rel not in funcs or rel == "ext_dispatch":
                raise ValueError(f"tas verify: unknown extern {rel}")
        if op == "return" and declared[i] != mine:
            raise ValueError(f"tas verify: return at {i} has imm {_s32(imm)}, not ~({i} - {mine}) for its function")
        if op in ("local.get", "local.set", "local.tee") and imm >= 64:
            raise ValueError(f"tas verify: local {imm} >= 64 at {i}")
        if op in IMM_OPS and imm >= 1 << 16:
            raise ValueError(f"tas verify: P1 memory/local immediate {imm} >= 2^16 at {i}")
        if op.startswith("i32.store") and 0x200 <= imm < 0x208:
            raise ValueError("tas verify: store into INPORT/INBOX")
    for s in starts:
        if s > 0 and ins[s - 1][0] not in ("return", "br"):
            raise ValueError(f"tas verify: the instruction before the function at {s} falls through (must be return or br)")
    if ins[-1][0] not in ("return", "br"):
        raise ValueError("tas verify: the last instruction falls through (must be return or br)")
    return True


def frame_program(prog, ksyms, fr):
    """Link the frame into an ext-chain region appended to prog (one base-stub mutation)."""
    verify_body(fr, ksyms)
    funcs = ksyms["funcs"]

    def body(t0):
        out = []
        for i, (op, imm, rel) in enumerate(fr["ins"]):
            if rel is not None:
                imm = funcs[rel]["pc"] - (t0 + i) - 1
            out.append(_ins(op, imm))
        return out
    return _region(prog, ksyms, fr["name"].encode(), body, cont=False)
