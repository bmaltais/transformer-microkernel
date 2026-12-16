"""Host side of the in-weights assembler (M6): TMKS1 frame parsing, verifier, linker -> ext-chain region.

Trust model: tas tools are spliced into the kernel's address space. The verifier enforces structure (ops, control flow, the
stack, P1 immediates, locals, the extern calls) and that a tool built by tc writes only through tool.store8 / tool.store (tool RAM
only); a tool typed in `tas` may still use a raw store, as before (not INPORT/INBOX), and any tool can READ any kernel memory.
It is not a sandbox for typed tas.

The kernel builtin 'tas' (kernel/builtins/tas.c, baked into the weights) assembles ramfs source into a frame;
the host never assembles: it checks the frame, resolves R1 (extern call) relocations against ksyms.json and
builds the region that tmk/splice.py turns into knot rows. Frame:
  TMKS1 <tool> <n> <nrel>
  <op 2hex> <imm 8hex little-endian>[ R1:<extern>]      x n
  END <s1> <s2>        (sums over the 5 raw bytes per instruction, printed as signed i32)
"""

from __future__ import annotations

import bisect
import functools
import os
import re

from .splice import IMM_OPS, _ins, _region

OPBYTE = {"return": 0x0F, "call": 0x10, "br": 0x0C, "br_if": 0x0D, "drop": 0x1A, "select": 0x1B, "local.get": 0x20,
          "local.set": 0x21, "local.tee": 0x22, "i32.load": 0x28, "i32.load8_s": 0x2C, "i32.load8_u": 0x2D,
          "i32.load16_s": 0x2E, "i32.load16_u": 0x2F, "i32.store": 0x36, "i32.store8": 0x3A, "i32.store16": 0x3B,
          "i32.const": 0x41, "i32.eqz": 0x45, "i32.eq": 0x46, "i32.ne": 0x47, "i32.lt_s": 0x48, "i32.lt_u": 0x49,
          "i32.gt_s": 0x4A, "i32.gt_u": 0x4B, "i32.le_s": 0x4C, "i32.le_u": 0x4D, "i32.ge_s": 0x4E, "i32.ge_u": 0x4F,
          "i32.add": 0x6A, "i32.sub": 0x6B, "output": 0xFF, "local.addi": 0xE0, "tool.store8": 0xE1, "tool.store": 0xE2}
BYTEOP = {v: k for k, v in OPBYTE.items()}
_RAW_STORES = ("i32.store", "i32.store8", "i32.store16")
# What each op does to the operand stack, (popped, pushed): the ops a verified tool may run, but call and return (the verifier knows those).
_EFFECT = {op: pp for pp, ops in {
    (0, 0): ("br", "local.addi"), (0, 1): ("local.get", "i32.const"), (1, 0): ("drop", "local.set", "br_if"),
    (1, 1): ("local.tee", "i32.eqz", "i32.load", "i32.load8_s", "i32.load8_u", "i32.load16_s", "i32.load16_u"),
    (2, 0): ("tool.store8", "tool.store", *_RAW_STORES), (3, 1): ("select",),
    (2, 1): ("i32.eq", "i32.ne", "i32.lt_s", "i32.lt_u", "i32.gt_s", "i32.gt_u", "i32.le_s", "i32.le_u", "i32.ge_s", "i32.ge_u", "i32.add", "i32.sub"),
}.items() for op in ops}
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


_TC_SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kernel", "builtins", "tc.c")
# The two stores that stay for a frame saved before tool.store: by call, tool RAM only like tool.store8 / tool.store (kernel/microkernel.c tmk_sb, tmk_sw).
_RAM_STORES = frozenset({"tmk_sb", "tmk_sw"})


@functools.cache
def tc_externs() -> frozenset:
    """The kernel exports a tool without raw stores (one built by tc, or installed from a .tas file by `build`) may call: exactly what tc emits, read from tc's own source
    (kernel/builtins/tc.c): each `call tmk_NAME` it writes (the runtime helpers) and each name of its list of runtime functions (`tc_reg(..., 4)`: putc ... hash, each a
    `call tmk_<name>`; the aliases that tc turns into other calls, and names the kernel does not export, are none to the verifier, which also asks ksyms). One source: the
    boot-only exports (tmk_wfs_open, tmk_wbuf: the materializer) and ext_dispatch are not in it."""
    with open(_TC_SOURCE) as f:
        src = f.read()
    names = set(re.findall(r"call tmk_(\w+)", src))
    for lst in re.findall(r'tc_reg\("((?:\d\w+ )+)", 4\)', src):
        names.update(w[1:] for w in lst.split())
    return frozenset(f"tmk_{n}" for n in names) | _RAM_STORES


def writes_files(entry) -> bool:
    """True when the grown tool of this journal entry may create, change, move or remove a file: its frame calls one of FILE_WRITERS. The
    one place that says so, and from the spliced code alone (never the name, the usage or the source). Fails closed: an entry without a
    frame that parses (a `text` entry, a broken frame) may do anything."""
    try:
        frame = parse_frame(entry["frame"])
    except (KeyError, TypeError, ValueError):
        return True
    return any(rel in FILE_WRITERS for _, _, rel in frame["ins"])


def verify_body(fr, ksyms, raw_stores=False):
    """Host verifier (spec 3.6 steps 3-6) on the position-independent body, in one linear pass. A tool is one or more functions. The
    starts are pc 0 and the start each `return` declares (return imm = ~(pc - start)); an internal call may only target a start, a
    return must declare the nearest start at or before it, a branch stays in its function, and no function falls into the next.
    Stack: a function starts with its parameters on the stack (the `local.set`s it opens with: the count `tc` writes) and ends each
    path with one value; the depth at an instruction is the same on every path, never negative, and 1 at a return. An extern is a
    kernel export but ext_dispatch (the tool ABI: ksyms `funcs`, with its parameters and results); a tool without raw stores calls only what tc emits
    (`tc_externs`: never the boot-only exports such as tmk_wfs_open). Only ops of `_EFFECT` run: no
    `output`, `input_base`, `halt`, and no raw store unless `raw_stores` (a tool typed in `tas`; a tool built by `tc` has none)."""
    ins = fr["ins"]
    n = len(ins)
    funcs = ksyms["funcs"]
    declared = {i: i + _s32(imm) + 1 for i, (op, imm, _) in enumerate(ins) if op == "return"}
    for i, d in declared.items():
        if not 0 <= d <= i:
            raise ValueError(f"tas verify: return at {i} has imm {_s32(ins[i][1])}, not ~({i} - a function start)")
    starts = sorted({0, *declared.values()})
    params = {}   # the parameters of each function: the local.sets it opens with (the tool's own entry takes none)
    for s in starts:
        k = s
        while s and k < n and ins[k][0] == "local.set":
            k += 1
        params[s] = k - s
    at = [None] * n   # the depth before an instruction, once a path has reached it (a jump, or the instruction before it)
    d = None          # the depth before this instruction; None after a br or return that nothing has jumped past
    for i, (op, imm, rel) in enumerate(ins):
        if op == "output":
            raise ValueError(f"tas verify: raw 'output' at {i} is not allowed (use call tmk_putc, which filters control bytes)")
        k = bisect.bisect_right(starts, i)
        mine, end = starts[k - 1], starts[k] if k < len(starts) else n
        t = i + 1 + _s32(imm)
        if op in ("br", "br_if") or (op == "call" and rel is None):
            if not 0 <= t < n:
                raise ValueError(f"tas verify: pc {i} {op} target {t} outside the tool")
            if op == "call" and t not in params:
                raise ValueError(f"tas verify: internal call at {i} must target a function start")
            if op != "call" and not mine <= t < end:
                raise ValueError(f"tas verify: pc {i} {op} target {t} leaves its function")
        if rel is not None and op != "call":   # linking would replace the immediate that is checked here
            raise ValueError(f"tas verify: relocation on {op} at {i}")
        if rel is not None and (rel not in funcs or rel == "ext_dispatch" or (not raw_stores and rel not in tc_externs())):
            raise ValueError(f"tas verify: unknown extern {rel}")
        if op == "return" and declared[i] != mine:
            raise ValueError(f"tas verify: return at {i} has imm {_s32(imm)}, not ~({i} - {mine}) for its function")
        if op in ("local.get", "local.set", "local.tee") and imm >= 64:
            raise ValueError(f"tas verify: local {imm} >= 64 at {i}")
        if op == "local.addi" and imm >> 24 >= 64:
            raise ValueError(f"tas verify: local {imm >> 24} >= 64 at {i}")
        if op in IMM_OPS and imm >= 1 << 16:
            raise ValueError(f"tas verify: P1 memory/local immediate {imm} >= 2^16 at {i}")
        if op in _RAW_STORES:
            if not raw_stores:
                raise ValueError(f"tas verify: raw {op} at {i} is not allowed (a tool stores with tool.store8 / tool.store)")
            if 0x200 <= imm < 0x208:
                raise ValueError("tas verify: store into INPORT/INBOX")
        # the stack
        if i in params:
            d = params[i]
        elif at[i] is not None:
            if d is not None and d != at[i]:
                raise ValueError(f"tas verify: the stack is {d} deep on one path to {i} and {at[i]} on another")
            d = at[i]
        at[i] = d
        if d is None:   # nothing reaches it
            continue
        if op == "call":
            pops, pushes = (params[t], 1) if rel is None else (funcs[rel]["nparams"], funcs[rel]["nresults"])
        elif op == "return":
            pops, pushes = 1, 0
            if d != 1:
                raise ValueError(f"tas verify: return at {i} with {d} on the stack, not 1")
        elif op in _EFFECT:
            pops, pushes = _EFFECT[op]
        else:
            raise ValueError(f"tas verify: {op} at {i} is not allowed")
        if d < pops:
            raise ValueError(f"tas verify: {op} at {i} takes {pops} from a stack of {d} (below its function's frame)")
        d += pushes - pops
        if op in ("br", "br_if"):
            if at[t] is None:
                if t <= i:
                    raise ValueError(f"tas verify: pc {i} jumps back into code that nothing else reaches")
                at[t] = d
            elif at[t] != d:
                raise ValueError(f"tas verify: the stack is {d} deep at the jump from {i} and {at[t]} at {t}")
        if op in ("br", "return"):
            d = None
    for s in starts:
        if s > 0 and ins[s - 1][0] not in ("return", "br"):
            raise ValueError(f"tas verify: the instruction before the function at {s} falls through (must be return or br)")
    if ins[-1][0] not in ("return", "br"):
        raise ValueError("tas verify: the last instruction falls through (must be return or br)")
    return True


def typed(entry) -> bool:
    """True for a journal entry (or the extra keys of one) of a tool typed in `tas`: the entry of a tool built by tc keeps its Tiny C source, and
    one built from a file (`build {from}`, any .tas, whatever made it) keeps its assembly: neither may store raw, a tc tool cannot either."""
    return not ({"source", "asm"} & (entry or {}).keys())


def frame_program(prog, ksyms, fr, raw_stores=False):
    """Link the frame into an ext-chain region appended to prog (one base-stub mutation)."""
    verify_body(fr, ksyms, raw_stores)
    funcs = ksyms["funcs"]

    def body(t0):
        out = []
        for i, (op, imm, rel) in enumerate(fr["ins"]):
            if rel is not None:
                imm = funcs[rel]["pc"] - (t0 + i) - 1
            out.append(_ins(op, imm))
        return out
    return _region(prog, ksyms, fr["name"].encode(), body, cont=False)
