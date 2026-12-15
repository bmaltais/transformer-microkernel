"""Phase 3B M6: in-weights assembler 'tas' -> TMKS1 frame -> host verifier/linker -> zero-replay live splice."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import splice as S
from tmk.evolve import EvolvingShell, LiveKernel, make_proposer
from tmk.kernel import (
    BUILD,
    KERNEL_BIN,
    KERNEL_TXT,
    input_tokens,
    ksyms_path,
    reference_trace,
)
from tmk.runner import ENGINE
from tmk.shell import LiveShell, strip_echo

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def live_copy():
    """Isolated LiveKernel (copy of kernel/ + build-out artifacts): splices rewrite its txt/bin."""
    tmp = tempfile.mkdtemp(prefix="tmk_t3b_")
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    for e in ("txt", "bin", "ksyms.json", "wasm"):
        shutil.copy(os.path.join(BUILD, "microkernel." + e), out)
    shutil.copy(os.path.join(BUILD, "allocation.yaml"), out)
    shutil.copytree(os.path.join(os.path.dirname(BUILD), "kernel"), os.path.join(tmp, "kernel"))
    return LiveKernel(os.path.join(tmp, "kernel"), out), tmp


def batch(model, program, script):
    tmp = tempfile.mkdtemp(prefix="tmk_t3b_")
    tok, tr = os.path.join(tmp, "a.tok"), os.path.join(tmp, "a.trace")
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens(script)))
    p = subprocess.run([ENGINE, model, "--program", program, tok, tr], capture_output=True, text=True, check=False)
    assert p.returncode == 0, p.stderr
    return open(tr).read().split()

SRC = [".tool xs", "# print n x's then a newline (loop + extern call)", "i32.const 3", "local.set 1", "top:", "local.get 1",
       "i32.eqz", "br_if done", "i32.const 120", "call tmk_putc", "local.get 1", "i32.const 1", "i32.sub", "local.set 1",
       "br top", "done:", "i32.const 10", "call tmk_putc", "i32.const 0", "return"]


@pytest.fixture(scope="module")
def tas_session():
    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    sh.run("mkdir /src")
    sh.run("cd /src")
    sh.run("echo kept > k.txt")
    sh.run(f'echo "{SRC[0]}" > xs.s')
    for ln in SRC[1:]:
        sh.run(f'echo "{ln}" >> xs.s')
    ctx = sh.sh.steps[-1]["context_tokens"]
    st = sh.run("tas xs.s")
    after = [sh.run(x) for x in ("xs", "pwd", "cat k.txt")]
    bad = sh.run('echo "bogus op" > bad.s') and sh.run("tas bad.s")
    nolabel = sh.run('echo ".tool nl" > nl.s') and sh.run('echo "br nowhere" >> nl.s') and sh.run("tas nl.s")
    still = sh.run("xs")
    yield {"live": live, "tmp": tmp, "ctx": ctx, "tas": st, "after": after, "bad": bad, "nolabel": nolabel, "still": still, "sh": sh}
    sh.close()


@pytest.mark.slow
def test_tas_assembles_inside_weights_and_live_splices(tas_session):
    st = tas_session["tas"]
    rec = st["tas"]
    assert rec["pass"] and rec["live"] and rec["replay_tokens"] == 0, rec
    assert "TMKS1 xs 16 2\n" in st["stdout"] and "R1:tmk_putc" in st["stdout"]
    xs, pwd, cat = (strip_echo(x["stdout"]) for x in tas_session["after"])
    assert xs == "xxx\n" and pwd == "/src\n" and cat == "kept\n"         # new builtin runs; cwd + ramfs survived
    assert tas_session["after"][0]["context_tokens"] == st["context_tokens"] + tas_session["after"][0]["generated_tokens"]  # nothing replayed; the POST turn was restored away (M1)


@pytest.mark.slow
def test_tas_syntax_errors_are_reported_from_inside_weights(tas_session):
    assert "tas: line 1: bad op" in strip_echo(tas_session["bad"]["stdout"]) and tas_session["bad"].get("tas") is None
    assert "undefined label" in strip_echo(tas_session["nolabel"]["stdout"]) and tas_session["nolabel"].get("tas") is None
    assert strip_echo(tas_session["still"]["stdout"]) == "xxx\n"          # session intact, nothing spliced


@pytest.mark.slow
def test_tas_frame_verifier_rejects_tampering(tas_session):
    from tmk.tas import find_frame, parse_frame, verify_body

    fr_text = find_frame(tas_session["tas"]["stdout"])
    fr = parse_frame(fr_text)
    with pytest.raises(ValueError, match="checksum"):
        parse_frame(fr_text.replace("41 03000000", "41 04000000"))
    with pytest.raises(ValueError, match="unknown extern"):
        verify_body({**fr, "ins": [(o, i, "slurp" if r else None) for o, i, r in fr["ins"]]}, {"funcs": {"tmk_putc": {"pc": 1}}})
    with pytest.raises(ValueError, match="falls through"):
        verify_body({**fr, "ins": fr["ins"][:-1] + [("drop", 0, None)]}, json.loads(Path(ksyms_path()).read_text()))


@pytest.mark.slow
def test_tas_tool_persists_across_cold_boot(tas_session):
    live = tas_session["live"]
    journal = json.loads(Path(os.path.join(live.out_dir, "ext_tools.json")).read_text())
    assert journal[-1]["kind"] == "tas" and journal[-1]["name"] == "xs"
    toks = batch(live.path("bin"), live.path("txt"), "xs\n")             # brand-new engine, no session, no replay
    _, ref, out = reference_trace(S.to_ref(S.read_program(live.path("txt"))), "xs\n")
    assert toks == ref and "xxx\n" in out


@pytest.mark.slow
def test_clang_grow_after_tas_and_persist_keeps_them(monkeypatch):
    """A clang grow on a live kernel that already carries a tas tool and a weight-native file: the journal is
    re-spliced onto the candidate before the gate, the grow passes, and both survive the promotion + hot-swap."""
    import glob

    live, tmp = live_copy()
    cache = os.path.join(tmp, "milp")
    os.makedirs(cache)
    for f in glob.glob(os.path.join(BUILD, "milp_template-*.pkl")):
        shutil.copy(f, cache)
    monkeypatch.setenv("TMK_MILP_CACHE", cache)
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9, cooldown=0)
    src = [".tool yo", "i32.const 89", "call tmk_putc", "i32.const 10", "call tmk_putc", "i32.const 0", "return"]
    sh.run(f'echo "{src[0]}" > /tmp/yo.s')
    for ln in src[1:]:
        sh.run(f'echo "{ln}" >> /tmp/yo.s')
    assert sh.run("tas /tmp/yo.s")["tas"]["pass"]
    sh.run("mkdir /tmp/w")
    sh.run("cd /tmp/w")
    sh.run("echo hello there > f")
    assert sh.run("persist f")["persist"][0]["pass"]
    st = sh.run("rev f")                                   # unknown -> clang grow -> gate -> promote -> hot-swap
    grow = [json.loads(x) for x in Path(os.path.join(tmp, "evo.jsonl")).read_text().splitlines() if '"grow"' in x][-1]
    assert grow["pass"] and grow["resplice"] == 2, grow
    assert st.get("rerun") and strip_echo(st["stdout"]) == "ereht olleh\n"
    assert strip_echo(sh.run("yo")["stdout"]) == "Y\n"     # tas tool survived the clang rebuild
    sh.close()
    cold = LiveShell(live.path("bin"), live.path("txt"))   # fresh engine on the promoted weights, no replay
    out = [strip_echo(cold.run(x)["stdout"]) for x in ("cat /tmp/w/f", "yo", "rev /tmp/w/f")]
    cold.close()
    assert out == ["hello there\n", "Y\n", "ereht olleh\n"]


def _tas(sh, path, lines):
    sh.run(f'echo "{lines[0]}" > {path}')
    for ln in lines[1:]:
        sh.run(f'echo "{ln}" >> {path}')
    return sh.run("tas " + path)


@pytest.mark.slow
def test_b2_b4_output_rejected_putc_filters_label_line():
    live, tmp = live_copy()
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    # B2: raw output is rejected by the host verifier (frame assembled fine inside the weights)
    st = _tas(sh, "/tmp/o.s", [".tool oo", "i32.const 4", "output", "i32.const 0", "return"])
    assert st["tas"]["pass"] is False and "output" in st["tas"]["reason"]
    assert "command not found" in strip_echo(sh.run("oo")["stdout"])
    # B2: tmk_putc drops control bytes (4, 5, 0x1e, 0x7f) but keeps printable, \t and \n; session stays in sync
    body = []
    for ch in (65, 4, 5, 9, 30, 127, 66, 10):
        body += [f"i32.const {ch:d}", "call tmk_putc"]
    st = _tas(sh, "/tmp/p.s", [".tool pp"] + body + ["i32.const 0", "return"])
    assert st["tas"]["pass"], st["tas"]
    assert strip_echo(sh.run("pp")["stdout"]) == "A\tB\n"
    assert strip_echo(sh.run("pwd")["stdout"]) == "/\n"
    # B4: an instruction on a label line is a syntax error, not silently dropped
    st = _tas(sh, "/tmp/l.s", [".tool ll", "x: i32.const 66", "i32.const 0", "return"])
    assert "tas: line 2: syntax" in strip_echo(st["stdout"]) and st.get("tas") is None
    sh.close()


# ---------------------------------------------------------------- the assembler's cost and its tables
def test_the_mnemonic_chain_matches_the_host_tables():
    """kernel/builtins/tas.c recognises a mnemonic by h = 2h + c and a compare chain: every row must agree with the host's opcode table
    (and a hash must not be used twice), so the chain can be reordered by how often a compiler emits an op without a silent change."""
    import re

    from tmk.splice import IMM_OPS
    from tmk.tas import OPBYTE

    src = Path(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kernel", "builtins", "tas.c")).read_text()
    rows = re.findall(r"if \(h == (\d+)u\) \{ tas_cls = (\d); return 0x([0-9a-f]+); \} /\* (\S+) \*/", src)
    assert sorted(r[3] for r in rows) == sorted(OPBYTE) and len({r[0] for r in rows}) == len(rows)
    for h, cls, op, name in rows:
        want = 0
        for ch in name.encode():
            want = want + want + ch
        assert int(h) == want and int(op, 16) == OPBYTE[name], name
        assert int(cls) == {"call": 3, "br": 2, "br_if": 2, "return": 4, "local.addi": 5}.get(name, 1 if name in IMM_OPS or name == "i32.const" else 0), name
    assert [r[3] for r in rows][:4] == ["i32.const", "local.get", "call", "local.set"]   # the ops a compiler emits most come first


def test_verifier_takes_a_full_frame_in_well_under_a_second():
    """16384 instructions in 2000 functions that call each other: the call target is looked up once per call, in constant time."""
    import time

    nf, per = 2000, 8
    starts = [k * per for k in range(nf)]
    ins = []
    for f in range(nf):
        for c in range(per):
            i = f * per + c
            if c == per - 1:
                ins.append(("return", (~(i - starts[f])) & 0xFFFFFFFF, None))
            elif c % 2:
                ins.append(("drop", 0, None))
            elif c % 4 == 0 and f + 1 < nf:   # a value, then dropped; the last one is the result
                ins.append(("call", (starts[f + 1] - i - 1) & 0xFFFFFFFF, None))
            else:
                ins.append(("i32.const", 1, None))
    ins += [("i32.const", 0, None)] * (16384 - len(ins) - 1) + [("return", (~(16384 - 1 - starts[-1])) & 0xFFFFFFFF, None)]
    ks = json.loads(Path(ksyms_path()).read_text())
    t0 = time.time()
    from tmk.tas import verify_body

    ins[starts[-1] + per - 1] = ("br", 0xFFFFFFFF, None)   # the last function runs on into the filler: its end is the final return
    assert verify_body({"ins": ins}, ks) is True
    assert time.time() - t0 < 1.0


def _mix(n, seed=1):
    """About n instructions of what a compiler emits: functions, L<n> labels, constants, locals, calls, branches, loads, stores."""
    import random

    r = random.Random(seed)
    out, lab, fn = [".tool mix"], 0, 1
    while sum(1 for x in out if not x.endswith(":") and not x.startswith(".")) < n:
        if r.random() < 0.012:
            fn += 1
            out += ["i32.const 0", "return", f".func F{fn}"]
        x = r.random()
        if x < 0.06:
            lab += 1
            out.append(f"L{lab}:")
        elif x < 0.26:
            out.append(f"i32.const {r.choice([0, 1, 2, 4, 10, 32, 65, 120, 255, -1, 4096, 0x2a0000])}")
        elif x < 0.44:
            out.append(f"local.get {r.randrange(12)}")
        elif x < 0.54:
            out.append(f"local.set {r.randrange(12)}")
        elif x < 0.62:
            out.append("call " + (r.choice(["tmk_putc", "tmk_puti", "tmk_mul", "tmk_sb"]) if fn == 1 or r.random() < 0.6 else f"F{r.randrange(2, fn + 1)}"))
        elif x < 0.70 and lab:
            out.append(f"br_if L{r.randrange(1, lab + 1)}")
        elif x < 0.74 and lab:
            out.append(f"br L{r.randrange(1, lab + 1)}")
        elif x < 0.84:
            out.append(r.choice(["i32.add", "i32.sub", "i32.eqz", "i32.eq", "i32.lt_s", "i32.ne", "drop"]))
        else:
            out.append(r.choice(["i32.load 0", "i32.load8_u 0", "i32.store 0", "i32.store8 0"]))
    return out + ["i32.const 0", "return"]


@pytest.mark.slow
def test_tas_costs_at_most_5000_tokens_per_instruction_on_a_realistic_mix():
    """35M tokens a turn, 5000 instructions a program: the assembler's budget. The host's parser checks the frame (hex form, counts,
    checksum)."""
    import dma_mount

    from tmk import userfs as U
    from tmk.tas import find_frame, parse_frame

    sh = LiveShell(KERNEL_BIN, KERNEL_TXT, checkpoint="")
    costs = {}
    for n in (1000, 4000):
        fs = U.UserFS()
        fs.set_file("/tmp/mix.s", ("\n".join(_mix(n, seed=n)) + "\n").encode())
        assert dma_mount.mount(sh, fs)["via"] == "dma"
        st = sh.run("tas /tmp/mix.s")
        fr = parse_frame(find_frame(st["stdout"]))
        assert len(fr["ins"]) >= n
        costs[n] = st["generated_tokens"] / len(fr["ins"])
    sh.close()
    assert max(costs.values()) <= 5000, costs


def test_verifier_refuses_a_relocation_that_is_not_on_a_call():
    """Linking replaces the immediate of a relocated instruction, after it was checked: a `br` with one would jump into the kernel."""
    from tmk.tas import verify_body

    ks = json.loads(Path(ksyms_path()).read_text())
    for op in ("br", "br_if", "return", "i32.store", "local.get"):
        for rel in ("tmk_putc", "no_such"):
            with pytest.raises(ValueError, match="relocation on"):
                verify_body({"ins": [("i32.const", 0, None), (op, 0 if op != "return" else 0xFFFFFFFE, rel), ("i32.const", 0, None), ("return", 0xFFFFFFFC, None)]}, ks)


# ---- #42: which tools may change files, found from the frame alone
def _frame(name, *externs):
    from tmk.tas import OPBYTE, _s32
    ins = [("i32.const", 0, None), *[("call", 0, e) for e in externs], ("return", 0xFFFFFFFF - len(externs), None)]    # return imm = ~(pc - start)
    a = b = 0
    lines = []
    for op, imm, rel in ins:
        raw = imm.to_bytes(4, "little")
        for x in (OPBYTE[op], *raw):
            a, b = (a + x) & 0xFFFFFFFF, (b + a + x) & 0xFFFFFFFF
        lines.append(f"{OPBYTE[op]:02x} {raw.hex()}" + (f" R1:{rel}" if rel else ""))
    return f"TMKS1 {name} {len(ins)} {len(externs)}\n" + "\n".join(lines) + f"\nEND {_s32(a)} {_s32(b)}\n"


def test_a_tool_writes_files_when_its_frame_calls_what_opens_removes_makes_or_moves_one_and_for_no_other_reason():
    from tmk.tas import FILE_WRITERS, parse_frame, writes_files
    for call in ("tmk_fopen", "tmk_unlink", "tmk_mkdir", "tmk_rename", "tmk_wfs_open"):
        assert call in FILE_WRITERS and writes_files({"kind": "tas", "name": "t", "frame": _frame("t", "tmk_putc", call)}), call
    for name, calls in (("cp", ("tmk_putc",)), ("rm", ("tmk_open", "tmk_read", "tmk_close")), ("writer", ("tmk_write", "tmk_putc")),
                        ("w", ("tmk_opendir", "tmk_readdir", "tmk_strlen", "tmk_write")), ("mkdir", ())):    # a name says nothing; tmk_write alone reaches no file
        entry = {"kind": "tas", "name": name, "frame": _frame(name, *calls), "usage": "it writes files", "source": "int x() { fopen(0, 1); }"}
        assert parse_frame(entry["frame"])["name"] == name and not writes_files(entry), (name, calls)
    good = _frame("t", "tmk_putc")
    for entry in ({"kind": "text", "name": "t"}, {"kind": "tas", "name": "t"}, {"kind": "tas", "name": "t", "frame": None}, {"kind": "tas", "frame": "junk"},
                  {"kind": "tas", "frame": good.replace("END", "ENX")}, {"kind": "tas", "frame": good.replace("TMKS1", "TMKS2")},
                  {"kind": "tas", "frame": good.rsplit(" ", 1)[0] + " 1\n"}):                            # whatever cannot be read may do anything
        assert writes_files(entry), entry
    assert not writes_files({"kind": "tas", "frame": good})


# ---- the verifier's rules, each with a hostile frame (model-free)
KS = {"funcs": {"tmk_putc": {"pc": 1, "nparams": 1, "nresults": 0}, "tmk_mul": {"pc": 2, "nparams": 2, "nresults": 1},
                "tmk_sb": {"pc": 3, "nparams": 2, "nresults": 1}, "tmk_argc": {"pc": 4, "nparams": 0, "nresults": 1},
                "ext_dispatch": {"pc": 5, "nparams": 1, "nresults": 1}}}


def _body(*items, typed=False):
    """A frame as the verifier gets it, from items: 'op', ('op', imm), ('call', 'extern'), ('br' | 'br_if' | 'call', pc) with the target's
    pc, 'ret' (a return of the function that starts at 0) or ('ret', start). Verified as a tool built by tc is, unless `typed`."""
    from tmk.tas import verify_body

    ins = []
    for i, it in enumerate(items):
        op, arg = (it, 0) if isinstance(it, str) else it
        if op == "ret":
            ins.append(("return", ~(i - (arg if isinstance(it, tuple) else 0)) & 0xFFFFFFFF, None))
        elif op in ("br", "br_if", "call") and isinstance(arg, int) and isinstance(it, tuple):
            ins.append((op, (arg - i - 1) & 0xFFFFFFFF, None))
        elif op == "call":
            ins.append((op, 0, arg))
        else:
            ins.append((op, arg, None))
    return verify_body({"ins": ins}, KS, raw_stores=typed)


C = "i32.const"


@pytest.mark.parametrize("prog,why", [
    (["local.set", C, "ret"], "takes 1 from a stack of 0"),                                       # pops below the frame
    (["drop", C, "ret"], "takes 1 from a stack of 0"),
    ([C, C, "i32.add", "i32.add", "ret"], "takes 2 from a stack of 1"),
    ([C, ("br_if", 4), C, C, "ret"], "stack is 2 deep on one path to 4 and 0 on another"),         # unbalanced branches: one path is deeper
    ([C, C, ("br_if", 4), C, "ret"], "stack is 2 deep on one path to 4 and 1 on another"),        # different depths at a join
    ([C, ("br", 0), C, "ret"], "stack is 1 deep at the jump from 1 and 0 at 0"),                   # a loop that grows the stack
    ([C, ("call", "tmk_mul"), "ret"], "takes 2 from a stack of 1"),                                # a call with too few arguments
    ([("call", "tmk_putc"), C, "ret"], "takes 1 from a stack of 0"),
    ([C, C, "ret"], "with 2 on the stack, not 1"),                                                 # a return with the wrong depth
    ([C, "drop", C, "drop", "ret"], "with 0 on the stack, not 1"),
    ([C, ("call", "tmk_putc"), C, ("call", "tmk_argc"), "ret"], "with 2 on the stack, not 1"),
    ([C, ("call", "ext_dispatch"), "ret"], "unknown extern"),                                      # a call off the list
    ([C, ("call", "tmk_nothing"), "ret"], "unknown extern"),
    ([C, C, "i32.store", C, "ret"], "raw i32.store at 2"),                                         # raw stores
    ([C, C, "i32.store8", C, "ret"], "raw i32.store8 at 2"),
    ([C, C, "i32.store16", C, "ret"], "raw i32.store16 at 2"),
    ([C, "output", C, "ret"], "output"),
    ([("local.addi", 64 << 24 | 1), C, "ret"], "local 64 >= 64"),                                  # the packed index
    ([("local.addi", 255 << 24), C, "ret"], "local 255 >= 64"),
    ([C, ("local.set", 64), C, "ret"], "local 64 >= 64"),
])
def test_the_verifier_refuses_each_hostile_frame(prog, why):
    with pytest.raises(ValueError, match=why):
        _body(*prog)


def test_the_verifier_accepts_what_is_balanced_and_what_the_old_tc_wrote():
    assert _body(C, C, ("call", "tmk_mul"), "ret")
    assert _body(C, C, ("call", "tmk_sb"), "ret")                                                  # a frame saved before tool.store: it calls tmk_sb
    assert _body(C, C, "tool.store8", C, C, "tool.store", ("local.addi", 63 << 24 | 0xFFFFFF), C, "ret")
    assert _body(C, ("br_if", 4), C, "drop", C, "ret")                                             # a branch over code: the same depth on both paths
    assert _body(C, "ret", C, C, "ret")                                                            # code that nothing reaches is not counted


def test_a_tool_typed_in_tas_may_still_store_raw_and_nothing_else_is_widened():
    assert _body(C, C, "i32.store8", C, "ret", typed=True)
    for prog, why in (([C, "output", C, "ret"], "output"), ([C, "i32.store", C, "ret"], "takes 2 from a stack of 1"),
                      ([C, ("call", "ext_dispatch"), "ret"], "unknown extern"), ([C, ("br", 0), C, "ret"], "stack is")):
        with pytest.raises(ValueError, match=why):
            _body(*prog, typed=True)


def test_an_internal_call_takes_the_parameters_its_callee_sets_first():
    def callee(start):
        return [("local.set", 3), ("local.set", 2), ("local.get", 2), ("ret", start)]
    assert _body(C, C, ("call", 4), "ret", *callee(4))
    with pytest.raises(ValueError, match="takes 2 from a stack of 1"):
        _body(C, ("call", 3), "ret", *callee(3))
    with pytest.raises(ValueError, match="takes 1 from a stack of 0"):   # the entry of a tool has no parameters to set
        _body(("local.set", 2), C, "ret")


def test_verify_append_refuses_a_packed_local_index_of_64_in_a_region_that_never_met_the_verifier():
    base, ks = S.read_program(KERNEL_TXT), json.loads(Path(ksyms_path()).read_text())

    def region(index):
        return S._region(base, ks, b"zz", lambda t0: [S._ins("local.addi", index << 24 | 1), S._ins("i32.const", 0), S._ins("return", ~2 & 0xFFFFFFFF)])
    assert S.verify_append(base, region(63))
    with pytest.raises(RuntimeError, match="local 64 >= 64"):
        S.verify_append(base, region(64))


def _assemble(sources):
    """tas on the engine for each source (lines); the text it printed: a frame, or its error."""
    from tmk.runner import run_engine

    scripts = ["".join(f'echo "{ln}" {">" if i == 0 else ">>"} a.s\n' for i, ln in enumerate(src)) + "tas a.s\n" for src in sources]
    res, _ = run_engine(scripts, jobs=3)
    return [r["stdout"].replace("\x1e", "").split("$ tas a.s\n")[-1] for r in res]


def _addi(index, k):
    """The frame line of local.addi INDEX,K: the constant in bytes 0 to 2, the index in byte 3."""
    return "e0 " + ((k & 0xFFFFFF) | index << 24).to_bytes(4, "little").hex()


def test_tas_assembles_local_addi_and_the_tool_stores_and_refuses_what_does_not_fit():
    tail = ["i32.const 0", "return"]
    good = [(f"local.addi {i},{k}", _addi(i, k)) for i, k in ((3, 1), (3, -1), (0, 0), (63, 8388607), (2, -8388608), (7, 0x10), (5, -16))]
    bad = ["local.addi 64,1", "local.addi 3,8388608", "local.addi 3,-8388609", "local.addi 3", "local.addi 3,", "local.addi ,1", "local.addi", "local.addi -1,1", "local.addi x,1",
           "tool.store8 x"]
    outs = _assemble([[".tool t", line, *tail] for line, _ in good] + [[".tool t", ".func f", "tool.store8 0", "tool.store 7", "return", *tail]] + [[".tool t", b, *tail] for b in bad])
    for (line, want), got in zip(good, outs):
        assert got.startswith("TMKS1 t 3 0\n" + want + "\n"), (line, got)
    stores = outs[len(good)]
    assert stores.startswith("TMKS1 t 5 0\ne1 00000000\ne2 07000000\n"), stores
    for b, got in zip(bad, outs[len(good) + 1:]):
        assert got.startswith("tas: line 2: bad arg"), (b, got)


# ---------------------------------------------------------------- what the cheaper assembler must still do (the frame of every input is the one it always made)
def _frame_of(text):
    """The parsed frame of a tas output (the checksum is checked by parse_frame)."""
    from tmk.tas import find_frame, parse_frame

    return parse_frame(find_frame(text))


def _line(op, imm=0, reloc=None):
    from tmk.tas import OPBYTE

    return f"{OPBYTE[op]:02x} {(imm & 0xFFFFFFFF).to_bytes(4, 'little').hex()}" + (f" R1:{reloc}" if reloc else "")


def test_tas_assembles_every_mnemonic_and_each_number_form_into_the_frame_the_tables_say():
    from tmk.splice import IMM_OPS
    from tmk.tas import OPBYTE

    plain = [op for op in OPBYTE if op not in IMM_OPS and op not in ("call", "br", "br_if", "return", "local.addi", "i32.const", "output")]
    numbered = [op for op in OPBYTE if op in IMM_OPS or op == "i32.const"]
    numbers = [("0", 0), ("1", 1), ("9", 9), ("10", 10), ("255", 255), ("256", 256), ("65535", 65535), ("65536", 65536), ("2147483647", 2147483647),
               ("4294967295", 4294967295), ("4294967296", 0), ("99999999999", 99999999999), ("-0", 0), ("-1", -1), ("-255", -255), ("-2147483648", -2147483648),
               ("0x0", 0), ("0xff", 255), ("0xFF", 255), ("0xAbCd", 0xABCD), ("0x7fffffff", 0x7FFFFFFF), ("0xffffffff", 0xFFFFFFFF), ("0x100000000", 0),
               ("-0x10", -16), ("'a'", 97), ("'Z", 90), ("007", 7)]
    srcs = [[".tool all", *plain, "return"]]
    wants = [[_line(op) for op in plain] + [_line("return", ~len(plain))]]
    for op in numbered:   # the same operand forms on every op that takes a number
        srcs.append([".tool num", *[f"{op} {text}" for text, _ in numbers], "return"])
        wants.append([_line(op, n) for _, n in numbers] + [_line("return", ~len(numbers))])
    srcs.append([".tool lab", "L1:", "i32.const 5", "br_if L1", "br L2", "call ext", "L2:", ".func f", "call f", "return", "local.addi 3,-1", "output"])
    outs = _assemble(srcs)
    for out, want in zip(outs, wants):
        fr = _frame_of(out)
        got = [_line(op, imm, rel) for op, imm, rel in fr["ins"]]
        assert got == want, (out[:200], got[:3], want[:3])
    lab = [(op, imm & 0xFFFFFFFF, rel) for op, imm, rel in _frame_of(outs[-1])["ins"]]   # branches and calls are relative, a return is ~(pc - its function's start)
    assert lab == [("i32.const", 5, None), ("br_if", 0xFFFFFFFE, None), ("br", 1, None), ("call", 0, "ext"), ("call", 0xFFFFFFFF, None), ("return", 0xFFFFFFFE, None),
                   ("local.addi", 0x03FFFFFF, None), ("output", 0, None)]


def test_tas_reports_the_same_errors_in_the_same_words():
    """The messages and line numbers of the assembler before its scans were made cheaper (a number with nothing after it, or '0x' alone, is 0)."""
    bad = {"bogus": "tas: line 2: bad op", "i32.const x": "tas: line 2: bad arg", "i32.add 1": "tas: line 2: bad arg", "br": "tas: line 2: bad arg",
           ".func": "tas: line 2: syntax", ".bogus x": "tas: line 2: bad op", "local.addi 64,1": "tas: line 2: bad arg", "L" + "9" * 15 + ":": "tas: line 2: overflow"}
    srcs = [[".tool t", line] for line in bad] + [[".tool t", "br nowhere", "return"], [".tool t", "L1:", "L1:"], [".tool t", "L1: return"], [".tool " + "n" * 16],
                                                    ["return"], [".tool t"], [".tool t", "i32.const"], [".tool t", "i32.const 0x"]]
    outs = _assemble(srcs)
    want = [*(f"{msg}\n" for msg in bad.values()), "tas: line 0: undefined label\n", "tas: line 3: duplicate label\n", "tas: line 2: syntax\n", "tas: line 1: syntax\n",
            "tas: line 1: no .tool\n", "tas: line 1: empty\n", "TMKS1 t 1 0\n41 00000000\nEND 65 325\n", "TMKS1 t 1 0\n41 00000000\nEND 65 325\n"]
    assert [o.rstrip("\x1e") for o in outs] == want


def _run_files(files, cmds):
    """The stdout of each command on a shell that has the files (name -> text) in /tmp, mounted by dma: sources too long to echo."""
    import dma_mount

    from tmk import userfs as U

    sh = LiveShell(KERNEL_BIN, KERNEL_TXT, checkpoint="")
    fs = U.UserFS()
    for name, text in files.items():
        fs.set_file("/tmp/" + name, text.encode())
    assert dma_mount.mount(sh, fs)["via"] == "dma"
    outs = [sh.run(c)["stdout"].replace("\x1e", "") for c in cmds]
    sh.close()
    return outs


def test_tas_finds_each_of_hundreds_of_labels_and_externs_by_name():
    """The symbol slots are 16 bits of h * 17 + c: the labels L1... and the externs that tc writes spread over them and each is found again."""
    n = 700
    src = [".tool many"]
    for k in range(1, n + 1):
        src += [f"L{k}:", "i32.const 1", f"br_if L{n + 1 - k}", f"call ext{k % 37}"]
    src += [f"L{n + 1}:", "return"]
    fr = _frame_of(_run_files({"m.s": "\n".join(src) + "\n"}, ["tas /tmp/m.s"])[0])
    ins = fr["ins"]
    assert len(ins) == 3 * n + 1
    for k in range(1, n + 1):
        pc = 3 * (k - 1) + 1   # the br_if of label k: it jumps to label n + 1 - k, which sits at the const of its group
        assert (ins[pc][0], ins[pc][1] & 0xFFFFFFFF) == ("br_if", (3 * (n - k) - pc - 1) & 0xFFFFFFFF), k
        assert ins[pc + 1][2] == f"ext{k % 37}", k


def test_the_frame_is_the_same_on_the_console_in_a_pipe_and_in_a_file_even_past_one_chunk():
    """The console gets each byte as it is made; a pipe or a file gets chunks of 16 KB: 1501 instructions of 16 bytes cross one."""
    src = [".tool bigger", *["i32.const 70000", "drop", "call tmk_putc"] * 500, "return"]
    console, piped, _, filed = _run_files({"b.s": "\n".join(src) + "\n"}, ["tas /tmp/b.s", "tas /tmp/b.s | cat", "tas /tmp/b.s > /tmp/o.txt", "cat /tmp/o.txt"])
    frames = [_frame_of(o) for o in (console, piped, filed)]
    assert len(frames[0]["ins"]) == 1501 and frames[0]["text"] == frames[1]["text"] == frames[2]["text"]
    assert len(frames[0]["text"]) > 16384   # more than one chunk of tas_ob
