"""Issue #23 part A: the limits of the in-weights tools (fixed memory map, FCAP, tas with functions) and the runtime ABI that
compiled tools call. The model-free checks come first."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dma_mount

from tmk import dma, kernel
from tmk import splice as S
from tmk import tas as T
from tmk import userfs as U
from tmk.evolve import EvolvingShell, make_proposer
from tmk.kernel import KERNEL_BIN, KERNEL_TXT, ksyms_path
from tmk.runner import ENGINE
from tmk.shell import strip_echo

built = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def _ksyms():
    with open(ksyms_path()) as f:
        return json.load(f)


@built
def test_every_memory_immediate_and_input_base_stay_below_2_16():
    """P1 (docs/phase3-spec.md 2.6): the buffers sit high in memory, but clang must reach them through i32.const, never
    through a load/store offset."""
    worst = {}
    with open(KERNEL_TXT) as f:
        for ln in f:
            t = ln.split()
            if t and t[0] in S.IMM_OPS:
                worst[t[0]] = max(worst.get(t[0], 0), int.from_bytes(bytes.fromhex("".join(t[1:5])), "little"))
    assert "input_base" in worst and all(v < 1 << 16 for v in worst.values()), worst
    ks = _ksyms()
    assert ks["input_base"] < ks["tool_ram"][0] and ks["fcap"] == kernel.FCAP
    assert ks["data"]["fdata"][0] + ks["data"]["fdata"][1] <= 0x800000


@built
def test_a_batch_script_must_end_below_tool_ram():
    room = kernel.script_room()
    assert kernel.input_tokens("x" * (room - 1))[0] == "start"
    with pytest.raises(ValueError, match="below tool RAM"):
        kernel.input_tokens("x" * room)


def _ins(*items):
    return {"ins": [(op, imm, None if len(i) < 3 else i[2]) for i in items for op, imm in [i[:2]]]}


def _verify(*items):
    return T.verify_body(_ins(*items), {"funcs": {"tmk_putc": {"pc": 0, "nparams": 1, "nresults": 0}}})


def _R(i, start):
    return ("return", ~(i - start))


def test_verifier_accepts_several_functions_and_old_single_frames():
    _verify(("i32.const", 0), ("call", 1), _R(2, 0), ("local.set", 0), ("local.get", 0), _R(5, 3))   # call at pc 1 -> the start at 3, one parameter, one result
    _verify(("i32.const", 0), _R(1, 0))


@pytest.mark.parametrize("prog,why", [
    ([("i32.const", 0), ("call", 3), _R(2, 0), ("local.set", 0), ("local.get", 0), ("drop", 0), _R(6, 3)], "function start"),   # call into the middle
    ([("br_if", 3), ("i32.const", 0), _R(2, 0), ("local.set", 0), ("local.get", 0), _R(5, 3)], "leaves its function"),         # branch across
    ([("i32.const", 0), _R(1, 0), ("local.set", 0), ("local.get", 0), _R(4, 2), _R(5, 0)], "not ~"),                          # wrong start
    ([("i32.const", 0), ("drop", 0), ("local.set", 0), ("local.get", 0), _R(4, 2)], "falls through"),                          # into a function
])
def test_verifier_rejects_broken_function_structure(prog, why):
    with pytest.raises(ValueError, match=why):
        _verify(*prog)


@built
def test_a_splice_past_two_to_the_17_instructions_is_refused_before_anything_is_written():
    prog = S.read_program(KERNEL_TXT)
    ks = _ksyms()
    once = S.wfs_program(prog, ks, "/a", bytes(100_000))   # 100 KB: about 75k instructions
    assert len(prog) < len(once) < S.MAX_PROGRAM
    with pytest.raises(ValueError, match="splice refused"):
        S.wfs_program(once, ks, "/b", bytes(100_000))
    assert all(i["bytes"] == j["bytes"] for i, j in zip(once[:50], prog[:50]))   # the base is never edited in place


# ---------------------------------------------------------------- the kernel's own tas, splice and run
@pytest.fixture(scope="module")
def sess(module_kernel_copy):
    live, tmp = module_kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    yield sh
    sh.close()


def _tas(sh, name, lines, files=None):
    fs = U.UserFS()
    fs.set_file("/tmp/" + name + ".s", ("\n".join(lines) + "\n").encode())
    for p, d in (files or {}).items():
        fs.set_file(p, d)
    assert dma_mount.mount(sh.sh, fs)["via"] == "dma"
    return sh.run("tas /tmp/" + name + ".s")


def _two(n):
    """n calls of a helper function from the entry: 3 instructions each."""
    main = [".tool two"] + [x for k in range(n) for x in (f"i32.const {65 + k % 26}", "call putx", "drop")]
    main += ["i32.const 10", "call putx", "drop", "i32.const 0", "return", ".func putx", "local.set 0", "local.get 0", "call tmk_putc",
             "i32.const 0", "return"]
    return main, "".join(chr(65 + k % 26) for k in range(n)) + "\n"


@built
def test_tas_two_functions_over_256_instructions_splice_and_run(sess):
    src, want = _two(100)
    st = _tas(sess, "two", src)
    assert st["tas"]["pass"] and "TMKS1 two 310 " in st["stdout"], st["tas"]
    assert strip_echo(sess.run("two")["stdout"]) == want


@built
def test_tas_a_thousand_instructions_and_three_hundred_labels(sess):
    """A thousand instructions and 300 labels: far past the old limits of 200 and 64, in one turn."""
    n = 300
    lines = [".tool wide", "i32.const 0", "local.set 0"] + [x for k in range(n) for x in (f"lab{k}:", "local.get 0", "i32.const 1", "i32.add", "local.set 0")]
    lines += [x for k in (0, n - 1) for x in ("i32.const 0", f"br_if lab{k}")] + ["local.get 0", "call tmk_puti", "i32.const 10", "call tmk_putc", "i32.const 0", "return"]
    st = _tas(sess, "wide", lines)
    assert st["generated_tokens"] < 45_000_000 and st["tas"]["pass"], st.get("tas", {}).get("reason") or st["tas"]


@built
def test_runtime_abi_stores_only_in_tool_ram_and_reads_safely(sess):
    ks = _ksyms()
    ram, size = ks["tool_ram"]
    fdata, itab = ks["data"]["fdata"][0], ks["data"]["itab"][0]
    src = [".tool probe",
           f"i32.const {fdata + 32768}", "i32.const 85", "call tmk_sb", "drop",           # a file's data
           f"i32.const {itab}", "i32.const 0x55555555", "call tmk_sw", "drop",             # the inode table
           f"i32.const {ram - 4}", "i32.const 0x55555555", "call tmk_sw", "drop",          # just below tool RAM
           f"i32.const {ram + size - 3}", "i32.const 0x55555555", "call tmk_sw", "drop",   # a word that straddles the end
           f"i32.const {ram + size}", "i32.const 85", "call tmk_sb", "drop",               # the first byte above it
           f"i32.const {ram + 16}", "i32.const 90", "call tmk_sb", "call tmk_putc",        # inside: stored, and the value comes back
           f"i32.const {ram + 16}", "i32.load8_u 0", "call tmk_putc",
           f"i32.const {ram}", "call tmk_seek", "i32.const 0x706d742f", "call tmk_lit", "i32.const 0", "call tmk_lit",   # "/tmp"
           "i32.const 0x706d742f", "call tmk_lit", "i32.const 0x0031662f", "call tmk_lit",                       # "/tmp/f1"
           "i32.const 0", "call tmk_open", "call tmk_puti", "i32.const 32", "call tmk_putc",                       # null: -1
           f"i32.const {ram}", "call tmk_open", "call tmk_puti", "i32.const 32", "call tmk_putc",                  # a directory: -1
           f"i32.const {ram + 8}", "call tmk_open", "local.set 0",                                                 # a file
           "local.get 0", "call tmk_getc", "call tmk_puti", "i32.const 32", "call tmk_putc",
           "local.get 0", "call tmk_close", "call tmk_puti", "i32.const 32", "call tmk_putc",
           "call tmk_argc", "call tmk_puti", "i32.const 32", "call tmk_putc",
           "call tmk_argv", "call tmk_argc", "call tmk_ix", "i32.load 0", "call tmk_puti", "i32.const 10", "call tmk_putc",   # argv[argc]
           "i32.const 0", "return"]
    peeks = [(itab, 1280), (fdata + 32768, 64), (ram - 4, 4), (ram + size - 4, 12)]

    def snap():
        return [sess.sh._meta(f"peek {a} {n}")["hex"] for a, n in peeks]
    _tas(sess, "probe", src, {"/tmp/f1": b"Q"})
    before = snap()
    out = strip_echo(sess.run("probe a b")["stdout"])
    assert out == "ZZ-1 -1 81 0 3 0\n", out
    assert snap() == before


@built
def test_the_new_operations_run_and_a_store_outside_tool_ram_changes_nothing(sess):
    """tool.store8 and tool.store write each byte inside tool RAM (a word across the end writes the bytes inside; tmk_sw drops it whole) and
    nothing outside it; local.addi adds to a local."""
    ks = _ksyms()
    ram, size = ks["tool_ram"]
    fdata, itab = ks["data"]["fdata"][0], ks["data"]["itab"][0]
    src = [".tool newops",
           f"i32.const {fdata + 32768}", "i32.const 85", "tool.store8 0",           # a file's data
           f"i32.const {itab}", "i32.const 0x55555555", "tool.store 0",             # the inode table
           f"i32.const {ram - 4}", "i32.const 0x55555555", "tool.store 0",          # just below tool RAM
           f"i32.const {ram - 1}", "i32.const 0x55555555", "tool.store 0",          # one byte below, three inside
           f"i32.const {ram + size}", "i32.const 85", "tool.store8 0",              # the first byte above it
           f"i32.const {ram + size - 3}", "i32.const 0x55555555", "tool.store 0",   # a word across the end: three bytes inside
           f"i32.const {ram + 16}", "i32.const 90", "tool.store8 0",                # inside
           f"i32.const {ram + 16}", "i32.load8_u 0", "call tmk_putc",
           f"i32.const {ram + size - 3}", "i32.load8_u 0", "call tmk_putc",
           f"i32.const {ram + size - 4}", "i32.load8_u 0", "call tmk_puti",
           f"i32.const {ram}", "i32.load8_u 0", "call tmk_puti",
           "i32.const 7", "local.set 1", "local.addi 1,5", "local.addi 1,-2", "local.get 1", "call tmk_puti", "i32.const 10", "call tmk_putc",
           "i32.const 0", "return"]
    peeks = [(itab, 1280), (fdata + 32768, 64), (ram - 4, 4), (ram + size, 16)]

    def snap():
        return [sess.sh._meta(f"peek {a} {n}")["hex"] for a, n in peeks]
    _tas(sess, "newops", src)
    before = snap()
    assert strip_echo(sess.run("newops")["stdout"]) == "ZU08510\n"   # Z; U at the end; 0 below it; 85 at the start (the word across the start wrote three bytes); 7 + 5 - 2
    assert snap() == before


@built
def test_tmk_ram_of_all_tool_ram_costs_under_a_million_tokens(sess):
    """A compiled tool's first act may be to zero its RAM (tc does): 32768 words, 8 to a round. Measured against the same tool zeroing nothing.
    A loop of one word a round cost 2.5 million, and stores folded to a base and offsets (each offset an add in the lowering) 1.0 million."""
    costs = {}
    for n in (0, 131072):
        assert _tas(sess, f"ram{n}", [f".tool ram{n}", f"i32.const {n}", "call tmk_ram", "i32.const 0", "return"])["tas"]["pass"]
        st = sess.run(f"ram{n}")
        costs[n] = st["generated_tokens"]
    assert 500_000 < costs[131072] - costs[0] < 900_000, costs


def _tokens_of_two_runs(sh, name, src):
    assert _tas(sh, name, src)["tas"]["pass"]
    return [sh.run(name)["generated_tokens"] for _ in range(2)]


@built
def test_the_first_tool_of_a_kernel_finds_its_ram_zero_and_stores_nothing(kernel_copy):
    """Tool RAM is zero from boot, so the first tool run skips the stores of tmk_ram (a 64 KB array cost 7 ms a run); the second finds a tool has run and stores all of it."""
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    try:
        first, second = _tokens_of_two_runs(sh, "rskip", [".tool rskip", "i32.const 131072", "call tmk_ram", "i32.const 0", "return"])
        assert 500_000 < second - first < 900_000, (first, second)
    finally:
        sh.close()


@built
def test_a_wild_store_of_one_tool_is_zeroed_for_the_next(kernel_copy):
    """A wrote far past its own array (legal in tc: no bounds); B, a bigger tool, starts with the byte zero. Also in a peek that follows A's committed run."""
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    ram = _ksyms()["tool_ram"][0]
    try:
        assert _tas(sh, "wilda", [".tool wilda", "i32.const 4", "call tmk_ram", f"i32.const {ram + 100000}", "i32.const 65", "tool.store8 0", "i32.const 0", "return"])["tas"]["pass"]
        assert _tas(sh, "wildb", [".tool wildb", "i32.const 120000", "call tmk_ram", f"i32.const {ram + 100000}", "i32.load8_u 0", "call tmk_puti", "i32.const 0", "return"])["tas"]["pass"]
        sh.run("wilda")
        assert strip_echo(sh.run("wildb")["stdout"]) == "0"
        sh.run("wilda")
        live = sh.sh
        live.set_limit(50_000_000, 30_000)
        out = strip_echo(live.run("wildb")["stdout"])
        assert live.restore()["ok"]
        assert out == "0"   # a peek after a committed tool run is no fresh memory
    finally:
        sh.close()


@built
def test_a_tool_that_returns_a_negative_code_still_counts_as_run(kernel_copy):
    """A found tool's negative code reads like "no such tool"; the flag must stay set: A calls tmk_ram, stores 0x55 and returns -1, B's statics start zero."""
    live, tmp = kernel_copy
    sh = EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)
    ram = _ksyms()["tool_ram"][0]
    try:
        # the status is 1 - argc: 0 for the gate's dry run (it refuses a negative one), -1 for `negr x`
        assert _tas(sh, "negr", [".tool negr", "i32.const 72", "call tmk_ram", f"i32.const {ram}", "i32.const 85", "tool.store8 0", "i32.const 1", "call tmk_argc", "i32.sub", "return"])["tas"]["pass"]
        assert _tas(sh, "negb", [".tool negb", "i32.const 72", "call tmk_ram", f"i32.const {ram}", "i32.load8_u 0", "call tmk_puti", "i32.const 0", "return"])["tas"]["pass"]
        sh.run("negr x")
        assert sh.sh._meta(f"peek {ram} 1")["hex"] == "55"   # A wrote its byte
        assert strip_echo(sh.run("negb")["stdout"]) == "0"
    finally:
        sh.close()


@built
def test_tmk_ram_zeroes_exactly_the_first_n_bytes_whatever_n_is(sess):
    """The rounds of 32 bytes, the words after them and the bytes after those each stop at n: a byte before n is zero, the byte at n is not touched."""
    ram = _ksyms()["tool_ram"][0]
    assert _tas(sess, "zfirst", [".tool zfirst", "i32.const 0", "return"])["tas"]["pass"]
    sess.run("zfirst")   # a tool has run: the first one finds tool RAM zero and its tmk_ram stores nothing
    for n in (0, 1, 3, 4, 5, 31, 32, 33, 36, 67, 70):
        src = [f".tool zram{n}"]
        for i in range(72):
            src += [f"i32.const {ram + i}", "i32.const 85", "tool.store8 0"]
        src += [f"i32.const {n}", "call tmk_ram", "i32.const 0", "return"]
        assert _tas(sess, f"zram{n}", src)["tas"]["pass"]
        sess.run(f"zram{n}")
        assert sess.sh._meta(f"peek {ram} 72")["hex"] == "00" * n + "55" * (72 - n), n


@built
def test_tmk_ram_of_a_negative_n_returns_at_once_and_changes_nothing(sess):
    """n comes from argv, so the gate's dry run (no arguments: n = 0) cannot see it. A negative n once made the end pointer wrap, and the unsigned compare of the
    byte loop zeroed memory from tool RAM up to the token cap (the kernel's buffers and the file tables). Now it does nothing, and costs a few tokens."""
    ks = _ksyms()
    ram, size = ks["tool_ram"]
    fdata, itab = ks["data"]["fdata"][0], ks["data"]["itab"][0]
    src = [".tool zneg"]
    for i in range(72):
        src += [f"i32.const {ram + i}", "i32.const 85", "tool.store8 0"]
    src += ["call tmk_argv", "i32.const 1", "call tmk_ix", "i32.load 0", "call tmk_atoi", "local.tee 0", "call tmk_puti",
            "local.get 0", "call tmk_ram", "i32.const 0", "return"]
    assert _tas(sess, "zneg", src)["tas"]["pass"]
    peeks = [(itab, 1280), (fdata + 32768, 64), (ram - 64, 64), (ram, 72), (ram + 72, 4096), (ram + size, 4096)]

    def snap():
        return [sess.sh._meta(f"peek {a} {n}")["hex"] for a, n in peeks]
    base = sess.run("zneg 0")["generated_tokens"]
    before = snap()
    for n in (-1, -200000, -2147483648):
        st = sess.run(f"zneg {n}")
        assert strip_echo(st["stdout"]) == str(n), (n, st["stdout"])
        assert st["generated_tokens"] < 100_000, (n, st["generated_tokens"], base)   # the digits of n cost most of it; the fault ran to the token cap
        assert snap() == before, n

@built
def test_tmk_div_costs_about_170_tokens_a_bit_of_the_quotient(sess):
    """1,000,000,000 / 7 has a 28 bit quotient: 4,842 tokens measured (173 a bit). The table of doublings with a second table of powers cost 237 a bit (a store, a load and
    an add more in each round), a quotient made as q + q + 1 became an or, 250 tokens, and a select paid for the subtraction in every round."""
    costs = {}
    for n, ins in (("none", []), ("div", ["i32.const 1000000000", "i32.const 7", "call tmk_div", "drop"]),
                   ("out", ["i32.const 1000000000", "i32.const 7", "call tmk_div", "call tmk_puti"])):
        assert _tas(sess, f"dv{n}", [f".tool dv{n}", *ins, "i32.const 0", "return"])["tas"]["pass"]
        st = sess.run(f"dv{n}")
        costs[n] = st["generated_tokens"]
        if n == "out":
            assert strip_echo(st["stdout"]) == "142857142"
    assert costs["div"] - costs["none"] < 5600, costs


@built
def test_tas_of_a_full_size_source_leaves_the_next_file_it_writes_to_intact(sess):
    """The scan's end mark lies after the source: for a source of exactly FCAP bytes that is the first byte of the next inode's file,
    here the one the frame goes to."""
    asm = b".tool full\ni32.const 0\nreturn\n"
    src = asm + b"#" * (kernel.FCAP - len(asm) - 1) + b"\n"
    fs = U.UserFS()
    fs.set_file("/tmp/full.s", src)
    fs.set_file("/tmp/full.t", b"old\n")
    assert dma_mount.mount(sess.sh, fs)["via"] == "dma"
    nodes = dma._inodes(sess.sh, dma._tables(sess.sh))
    ino = {dma._name(n): i for i, n in enumerate(nodes) if n[0] == dma.T_FILE}
    assert ino[b"full.t"] == ino[b"full.s"] + 1
    sess.sh.run("tas /tmp/full.s > /tmp/full.t")
    files = dma.dump(sess.sh).files()
    assert files["/tmp/full.t"].startswith(b"TMKS1 full 2 0\n") and files["/tmp/full.s"] == src


@built
def test_cat_refuses_its_own_output_file_and_a_failed_redirect_leaks_no_pipe(sess):
    sess.run("echo ab > /tmp/own")
    assert "input is the output file" in strip_echo(sess.run("cat /tmp/own >> /tmp/own")["stdout"])
    assert strip_echo(sess.run("cat /tmp/own")["stdout"]) == "ab\n"
    for _ in range(40):
        sess.run("echo a | cat > /nodir/x")
    assert strip_echo(sess.run("echo a | cat | wc")["stdout"]).split()[0] == "1"


@built
def test_tmk_puti_prints_every_length_and_sign_and_a_digit_costs_under_300_tokens(sess):
    """The digits come from the top, by compares with 8, 4, 2 and 1 times a power of ten: 170 to 250 tokens a digit. A divide by ten for each digit (tmk_udiv) cost about
    2,000 a digit."""
    nums = [0, 5, 9, 10, 99, 100, 999, 1000, 9999, 10000, 99999, 100000, 999999, 1000000, 9999999, 10000000, 99999999, 100000000, 999999999, 1000000000,
            1999999999, 2000000000, 2147483647, 4000000000 - (1 << 32), -1, -9, -10, -2147483648, 123456789, 876543210, 1095216660]
    body = [x for n in nums for x in (f"i32.const {n}", "call tmk_puti", "i32.const 10", "call tmk_putc")]
    assert _tas(sess, "putis", [".tool putis", *body, "i32.const 0", "return"])["tas"]["pass"]
    out = sess.run("putis")
    assert strip_echo(out["stdout"]) == "".join(f"{n}\n" for n in nums)
    one = ["i32.const 123456", "call tmk_puti"]
    costs = {}
    for name, ins in (("none", []), ("one", one)):
        assert _tas(sess, f"pu{name}", [f".tool pu{name}", *ins, "i32.const 0", "return"])["tas"]["pass"]
        costs[name] = sess.run(f"pu{name}")["generated_tokens"]
    assert costs["one"] - costs["none"] < 6 * 300, costs


# the assembly of the compile workload (bench/workloads.py: p.c through tc): 47 instructions, 9 labels, 3 externs
P_S = ["call F0", "drop", "call F2", "local.tee 0", "i32.const 0", "i32.lt_s", "br_if L1", "local.get 0", "return", "L1:", "i32.const 1", "return", ".func F1", "local.set 2",
       "i32.const 0", "local.set 3", "L2:", "local.get 2", "i32.const 0", "i32.le_s", "br_if L3", "local.get 3", "local.get 2", "i32.add", "local.set 3", "local.addi 2,-1",
       "br L2", "L3:", "local.get 3", "return", ".func F2", "i32.const 0", "local.set 2", "i32.const 0", "local.set 2", "L4:", "local.get 2", "i32.const 9", "i32.ge_s",
       "br_if L5", "local.get 2", "call F1", "call tmk_puti", "i32.const 10", "call tmk_putc", "L6:", "local.addi 2,1", "br L4", "L5:", "i32.const 0", "return", ".func F0",
       "i32.const 0", "call tmk_ram", "i32.const 0", "return", ".tool p"]


@built
def test_tas_costs_under_190k_tokens_for_the_47_instructions_of_the_compile_workload(sess):
    """About 3,800 tokens an instruction. 252,000 before the divides of its numbers, the symbol hash, the scans, the opcode chain (clang made it a switch sorted
    by value, i32.const 26th of 35) and the byte-by-byte copy of the frame were made cheaper. The frame is the same."""
    st = _tas(sess, "pw", P_S)
    assert st["tas"]["pass"], st["tas"]
    assert "TMKS1 p 47 3\n" in st["stdout"]
    assert 150_000 < st["generated_tokens"] < 190_000, st["generated_tokens"]
