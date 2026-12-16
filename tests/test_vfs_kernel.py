"""Issue #42 slice B: the kernel and the engine side of the host-backed files. The host here is tests/vfs_host.py's TinyHost (the op table of the
design); the driver that answers the engine's 0x06 stop is HostShell, written to be lifted into LiveShell."""
import os
import random
import re
import struct
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vfs_host
from vfs_host import HostShell, TinyHost, serve_call, vfs_addresses

from tmk import tas as T
from tmk.kernel import (
    KERNEL_BIN,
    KERNEL_TXT,
    load_program,
    reference_trace,
    session_input,
    wasmtime_stdout,
)
from tmk.runner import ENGINE
from tmk.shell import strip_echo

built = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
pytestmark = built

MODES = {"fused": (), "generic": ("--no-fused",), "dense": ("--no-fastpath",)}


def out(sh, line, **kw):
    return strip_echo(sh.run(line, **kw)["stdout"])


def new(host=None, args=(), max_gen=None, **kw):
    host = TinyHost() if host is None else host
    return host, HostShell(host, extra_args=args, max_gen=max_gen, **kw).turn_on()


def data_of(host, path, cwd=0):
    n = host.walk(path.encode(), cwd)
    return None if n is None else bytes(host.nodes[n]["data"])


def lines_of(seed, n, width=9):
    rnd = random.Random(seed)
    words = [b"alpha", b"beta", b"gamma", b"delta", b"foo", b"bar", b"x"]
    return b"".join(b" ".join(rnd.choice(words) for _ in range(rnd.randint(1, width))) + b"\n" for _ in range(n))


# ---------------------------------------------------------------- the program itself (model-free)
def test_the_program_has_one_host_stop_and_one_wait_input_and_no_tool_can_add_one():
    prog = load_program()
    pairs = {k: [i for i in range(1, len(prog)) if prog[i][0] == "output" and prog[i - 1] == ("i32.const", k)] for k in (5, 6)}
    assert len(pairs[5]) == 1 and len(pairs[6]) == 1, pairs
    # a tas tool is refused any raw output op, so it cannot hold the "i32.const 6; output" pair any more than the 5 one
    for k in (5, 6):
        fr = {"ins": [("i32.const", k, None), ("output", 0, None), ("i32.const", 0, None), ("return", 0xFFFFFFFE, None)]}
        with pytest.raises(ValueError, match="raw 'output'"):
            T.verify_body(fr, {"funcs": {}})


def _lowered(op, *params, const=None):
    """what the lowered form of `params... op` (or `param const op`) leaves on the stack"""
    from transformer_vm.compilation import decoder as D
    from transformer_vm.compilation.lower import lower_hard_ops

    ins = [D.WasmInstr(D.OP_LOCAL_GET, (i,)) for i in range(len(params))] + ([] if const is None else [D.WasmInstr(D.OP_I32_CONST, (const,))])
    f = D.FuncBody(num_locals=0, locals=[], instructions=ins + [D.WasmInstr(op, ())])
    loc, st = dict(enumerate(params)), []
    for x in lower_hard_ops(f, len(params)).instructions:
        if x.opcode == D.OP_LOCAL_GET:
            st.append(loc[x.immediates[0]])
        elif x.opcode == D.OP_LOCAL_SET:
            loc[x.immediates[0]] = st.pop()
        elif x.opcode == D.OP_I32_CONST:
            st.append(x.immediates[0])
        elif x.opcode == D.OP_I32_LT_S:
            b, a = st.pop(), st.pop()
            st.append(int(a < b))
        elif x.opcode == D.OP_SELECT:
            c, b, a = st.pop(), st.pop(), st.pop()
            st.append(a if c else b)
        else:
            raise AssertionError(x)
    assert len(st) == 1
    return st[0]


def test_the_lowering_of_or_and_of_a_sign_shift():
    from transformer_vm.compilation import decoder as D

    assert [_lowered(D.OP_I32_OR, a, b) for a in (0, 1) for b in (0, 1)] == [0, 1, 1, 1]
    assert [_lowered(D.OP_I32_AND, a, b) for a in (0, 1) for b in (0, 1)] == [0, 0, 0, 1]
    assert [_lowered(D.OP_I32_SHR_S, x, const=31) for x in (-5, -1, 0, 7)] == [-1, -1, 0, 0]


def test_no_function_of_the_kernel_has_a_signed_shift_the_lowering_gets_wrong():
    """the lowering makes an i32.shr_s by anything but a multiple of 8 or 31 a logical shift (31 too, before #42: clang turns `r < 0 ? -1 : 0` into
    `r >> 31`, so a failed mkdir reported success). tests/test_tc.py scans only the tmk_ functions; this is every one."""
    from transformer_vm.compilation.decoder import decode

    from tmk.kernel import KERNEL_WASM

    raw = Path(KERNEL_WASM).read_bytes()
    mod = decode(raw)
    for fi, func in enumerate(mod.functions):
        ins = func.instructions
        for j, x in enumerate(ins):
            if x.opcode == 0x75:   # i32.shr_s
                assert ins[j - 1].opcode == 0x41 and ((ins[j - 1].immediates[0] & 31) % 8 == 0 or ins[j - 1].immediates[0] == 31), (fi, j)


def test_a_failed_mkdir_says_so_on_the_ramfs_too():
    from tmk.shell import LiveShell

    sh = LiveShell()
    assert out(sh, "mkdir /tmp/abcdefghijklmnopqrstuvw") == "mkdir: /tmp/abcdefghijklmnopqrstuvw: cannot create\n"
    assert out(sh, "mkdir /tmp/ok") == "" and out(sh, "mkdir /tmp/ok") == "mkdir: /tmp/ok: cannot create\n"
    sh.close()


# ---------------------------------------------------------------- the ops
def test_every_op_is_served_and_files_behave_like_the_ramfs():
    h, sh = new()
    sh.run("mkdir /d")
    sh.run("echo hello > /d/a")
    sh.run("echo world >> /d/a")
    assert out(sh, "cat /d/a") == "hello\nworld\n"
    assert out(sh, "cat < /d/a | wc") == "2 2 12\n"
    assert out(sh, "ls /d") == "a\n" and out(sh, "ls /") == "d/\n"
    assert re.fullmatch(r"/d/a: file inode=\d+ size=12\n", out(sh, "stat /d/a"))
    assert out(sh, "cd /d") == "" and out(sh, "pwd") == "/d\n" and out(sh, "cat a") == "hello\nworld\n"
    assert out(sh, "rm /d") == "rm: /d: directory not empty\n"
    assert out(sh, "rm /d/a") == "" and out(sh, "ls") == ""
    assert out(sh, "cat /nope") == "cat: /nope: no such file\n"
    assert set(h.calls) == set(range(1, 11)) - {9}, sorted(set(h.calls))   # rename has no shell word: the tools test below
    assert data_of(h, "/d/a") is None
    assert sh.close()["halted"]


@pytest.mark.slow
def test_files_over_128_kib_and_pipes_are_not_cut():
    big = lines_of(7, 7000, 8)             # about 150 KiB
    assert 131072 * 1.1 < len(big) < 131072 * 1.4
    h, sh = new(max_gen=300_000_000)
    h.put("/big", big)
    assert out(sh, "cat /big > /copy") == "" and data_of(h, "/copy") == big
    assert out(sh, "cat /big | cat > /piped") == "" and data_of(h, "/piped") == big      # the pipe is a nameless node, not 128 KiB of RAM
    nl = big.count(b"\n")
    assert out(sh, "wc /big") == f"{nl} {len(big.split())} {len(big)} /big\n"
    assert out(sh, "cat /big | wc") == f"{nl} {len(big.split())} {len(big)}\n"
    assert out(sh, "grep foo /big > /g") == ""
    assert data_of(h, "/g") == b"".join(x + b"\n" for x in big.split(b"\n") if b"foo" in x)
    first = b"".join(x + b"\n" for x in big.split(b"\n")[:3])
    assert out(sh, "head -n 3 /big") == first.decode() and out(sh, "head -n 3 /big > /hd") == "" and data_of(h, "/hd") == first
    assert out(sh, "tr a-c A-C /big > /t") == ""
    assert data_of(h, "/t") == big.translate(bytes.maketrans(b"a-c", b"A-C"))
    sh.close()


def test_tail_of_a_file_past_its_window_keeps_the_end_and_starts_on_a_whole_line():
    big = lines_of(9, 7000, 8)             # about 150 KiB: more than the 128 KiB window of tail
    assert len(big) > 131072 * 1.1
    h, sh = new(max_gen=300_000_000)
    h.put("/big", big)
    last3 = b"".join(x + b"\n" for x in big.split(b"\n")[-4:-1])
    assert out(sh, "tail -n 3 /big") == last3.decode() and out(sh, "tail -c 11 /big") == big[-11:].decode()
    assert out(sh, "cat /big | tail -n 3") == last3.decode()
    assert out(sh, "tail -n 1000000 /big > /t") == ""
    kept = data_of(h, "/t")
    assert big.endswith(kept) and 65536 <= len(kept) <= 131072 and big[len(big) - len(kept) - 1:][:1] == b"\n"    # a suffix that starts after a newline
    assert out(sh, "wc -l /big") == f"{big.count(chr(10).encode())} /big\n"
    sh.close()


def test_a_line_over_128_kib_is_refused_by_grep_not_cut_and_tools_that_need_a_buffer_say_so():
    h, sh = new(max_gen=300_000_000)
    h.put("/long", b"x" * 140000 + b"\nfoo\n")
    assert out(sh, "grep foo /long") == "grep: line too long\n"
    h.put("/src.c", b"/" + b"*" * 140000 + b"*/\nint main() { return 0; }\n")
    assert out(sh, "tc /src.c -o /o.tas") == "tc: /src.c: too big (limit 131071 bytes)\n"
    assert data_of(h, "/o.tas") is None
    h.put("/big.s", b"#" * 140000 + b"\n")
    assert "tas: /big.s: too big" in out(sh, "tas /big.s")
    h.put("/p", b"y" * 140000)
    assert "persist: /p: too big" in out(sh, "persist /p")
    h.put("/q/" + "n" * 16, b"z")
    assert "name too long for the boot filesystem" in out(sh, f"persist /q/{'n' * 16}")
    h.put("/r", b"abc")
    assert out(sh, "persist /r").startswith("TMKW1 /r 3 ")
    sh.close()


def test_more_than_32_files_and_names_up_to_255_bytes():
    _, sh = new()
    sh.run("mkdir /m")
    for i in range(40):
        sh.run(f"echo {i} > /m/f{i:02d}")
    listing = out(sh, "ls /m").split()
    assert listing == [f"f{i:02d}" for i in range(40)]
    assert out(sh, "cat /m/f39") == "39\n"
    name = "n" * 200
    sh.run(f"echo long > /m/{name}")
    assert out(sh, f"cat /m/{name}") == "long\n" and name in out(sh, "ls /m").split()
    assert out(sh, "ls /m").count("\n") == 41
    sh.close()


def test_redirections_stdin_and_buffered_small_writes():
    h, sh = new()
    sh.run("echo a > /f")
    sh.run("echo b >> /f")
    sh.run("echo c >> /f")
    assert data_of(h, "/f") == b"a\nb\nc\n"
    assert out(sh, "cat < /f") == "a\nb\nc\n" and out(sh, "wc < /f") == "3 3 6\n"
    assert out(sh, "cat /f > /g") == "" and data_of(h, "/g") == b"a\nb\nc\n"
    assert out(sh, "cat /f >> /g") == "" and data_of(h, "/g") == b"a\nb\nc\n" * 2
    assert "input is the output file" in out(sh, "cat /g >> /g") and "input is the output file" in out(sh, "cat /g > /g")
    assert data_of(h, "/g") == b""                                          # the redirect truncated it first, as in the ramfs
    assert out(sh, "cat < /missing") == "sh: /missing: no such file\n"
    # a command that prints a few thousand bytes in small pieces asks the host once per full buffer, not once per piece
    sh.run("mkdir /many")
    for i in range(30):
        sh.run(f"touch /many/file-number-{i:03d}")
    h.calls.clear()
    assert out(sh, "ls /many > /listing") == ""
    assert data_of(h, "/listing") == b"".join(f"file-number-{i:03d}\n".encode() for i in range(30))
    assert h.calls.count(3) == 1
    sh.close()


def _stream_check(sh, big=None):
    """A command that streams its input reads the file only up to the size it had when the command began: `CMD f >> f` ends, with the result of a
    command that read it all first. On a small file, and (when `big` makes /f over 16 KiB of lines of x) on one of several buffers."""
    for cmd, lines in (("head -n 99999 /f >> /f", 6), ("tr a b /f >> /f", 6), ("grep o /f >> /f", 5), ("head -n 99999 < /f >> /f", 6), ("tr a b < /f >> /f", 6),
                       ("grep o < /f >> /f", 5), ("cat < /f >> /f", 6)):
        sh.run("echo foo > /f; echo bar >> /f; echo boo >> /f")
        assert out(sh, cmd) == "", cmd
        assert out(sh, "wc /f").split()[0] == str(lines), cmd
    if big:
        big()
        size = int(out(sh, "wc /f").split()[2])
        assert size > 16384
        assert out(sh, "head -n 99999 /f >> /f") == "" and out(sh, "wc /f").split()[2] == str(2 * size)
        assert out(sh, "grep x < /f >> /f") == "" and out(sh, "wc /f").split()[2] == str(4 * size)


def test_a_streaming_command_stops_at_the_size_its_input_had_over_the_host_and_the_ramfs():
    from tmk.shell import LiveShell

    h, sh = new(max_gen=300_000_000)
    _stream_check(sh, lambda: h.nodes[h.walk(b"/f", 0)]["data"].__setitem__(slice(None), (b"x" * 99 + b"\n") * 170))
    sh.close()
    ram = LiveShell()
    _stream_check(ram)
    ram.close()


def test_a_tool_reading_a_file_it_is_writing_sees_its_own_writes_and_a_failed_open_leaves_nothing():
    _, sh = new()
    sh.run("echo one > /f")
    for _ in range(40):
        sh.run("echo a | cat > /nodir/x")
        sh.run("cat /nodir/none")
        sh.run("echo a > /f/inside")
    assert out(sh, "echo a | cat | cat | wc") == "1 1 2\n"                  # the 16 files and 8 descriptors are all still there
    assert out(sh, "cat /f") == "one\n"
    sh.close()


def test_four_stage_pipelines_two_pipes_alive_and_many_times():
    h, sh = new()
    text = b"alpha beta\ngamma delta\nfoo bar\nbeta\n"
    h.put("/in", text)
    mapped = text.replace(b"a", b"A")
    nl = mapped.count(b"\n")
    want = f"{nl} {len(mapped.split())} {len(mapped)}\n"
    for _ in range(12):   # 12 pipelines of 3 pipes: the ramfs has two, the host has no limit; no entry is left behind
        assert out(sh, "cat /in | tr a A | grep A | wc") == want
    assert out(sh, "cat /in | tr a A | grep gAmmA | wc") == "1 2 12\n"
    assert out(sh, "wc < /in | wc") == "1 3 7\n"
    sh.close()


def test_the_working_folder_removed_and_ps():
    _, sh = new()
    sh.run("mkdir /w")
    sh.run("cd /w")
    sh.run("echo x > f")
    assert out(sh, "pwd") == "/w\n" and out(sh, "ls") == "f\n"
    sh.run("rm f")
    sh.run("rm /w")                                       # the host drops the folder under the shell's feet
    assert out(sh, "pwd") == "pwd: no such directory\n"
    assert out(sh, "ls") == "ls: .: no such file or directory\n"
    assert out(sh, "echo y > g") == "sh: g: cannot write\n"
    assert out(sh, "cd /") == "" and out(sh, "pwd") == "/\n"
    assert [ln.split()[2] for ln in out(sh, "ps").splitlines()[1:]] == ["init", "sh", "ps"]
    sh.close()


# ---------------------------------------------------------------- errors, in words
def test_errors_are_said_in_words_and_a_write_that_fails_is_never_silent():
    h, sh = new(TinyHost(quota=100, deny=("/secret",)))
    h.put("/bad", b"data")
    h.fail_reads.add(h.walk(b"/bad", 0))
    assert out(sh, "cat /secret/x") == "cat: /secret/x: denied by policy\n"
    assert out(sh, "mkdir /secret") == "mkdir: /secret: denied by policy\n"
    assert out(sh, "echo x > /secret/y") == "sh: /secret/y: denied by policy\n"
    assert out(sh, "cat /bad") == "cat: /bad: read failed (stored data damaged)\n"
    assert out(sh, "wc /bad") == "wc: /bad: read failed (stored data damaged)\n"
    assert out(sh, "echo ok > /small") == "" and data_of(h, "/small") == b"ok\n"
    # the small write is held in the buffer and fails at the close: the shell says so
    assert out(sh, "echo " + "a" * 150 + " > /toolong") == "sh: /toolong: write failed (no space)\n"
    assert data_of(h, "/toolong") == b""
    # a big one fails straight away; cat stops copying
    h.put("/b200", b"b" * 200)
    assert out(sh, "cat /b200 > /c200").startswith("sh: /c200: write failed (no space)")
    assert out(sh, "touch /t") == "" and out(sh, "cat /small") == "ok\n"     # the shell is fine afterwards
    sh.close()


def test_a_stop_answered_with_end_of_input_fails_the_call_and_the_session_ends_cleanly(monkeypatch):
    _, sh = new()
    monkeypatch.setattr(vfs_host, "serve_stop", lambda shell: shell.p.stdin.close())   # nobody answers: the engine reads the end of its input
    r = sh.run("cat /anything")
    assert "cat: /anything: no such file" in r["stdout"]                                # the call failed with -1
    assert sh.close()["halted"]                                                         # and the next wait found no more input


def test_user_data_0x06_is_never_a_host_call():
    h, sh = new()
    h.put("/six", b"a\x06b\n")
    n = len(h.calls)
    raw = sh.run("cat /six")["stdout"]
    assert "a\x1ab\n" in raw and "\x06" not in raw          # SUB, like the 0x05 of user data
    assert sh.served == len(h.calls) and len(h.calls) > n
    sh.close()


# ---------------------------------------------------------------- costs
def test_token_costs_of_cat_and_of_a_small_write():
    """cat of 128 KiB: two host calls and no byte through the engine (the ramfs cost 21 million tokens); a small write about what the ramfs costs."""
    from tmk.shell import LiveShell

    big = (bytes(range(32, 127)) * 1400)[:131072]
    h, sh = new()
    h.put("/big", big)
    sh.run("echo warm > /w")
    cat = sh.run("cat /big > /c")["generated_tokens"]
    echo = sh.run("echo hi > /f")["generated_tokens"]
    assert data_of(h, "/c") == big
    sh.close()
    ram = LiveShell()
    ram.run("echo warm > /tmp/w")
    ram_echo = ram.run("echo hi > /tmp/f")["generated_tokens"]
    ram.close()
    print("cost: cat of 128 KiB", cat, "tokens; echo hi > f", echo, "over the host,", ram_echo, "over the ramfs")
    assert cat < 100_000 and echo < 1.3 * ram_echo, (cat, echo, ram_echo)


# ---------------------------------------------------------------- a turn that is undone takes the host call's pokes with it
def kernel_memory(sh):
    """The kernel's statics and stack, the file buffers and the I/O buffer: what a host call writes into, and what a turn changes."""
    import json

    from tmk.kernel import ksyms_path

    with open(ksyms_path(sh.program)) as f:
        ks = json.load(f)
    fdata = ks["data"]["fdata"][0]
    iobuf = ks["tool_ram"][0] + ks["tool_ram"][1]
    spans = [(0, ks["input_base"]), (iobuf, 1 << 16), (fdata, 16 * 16384)]
    return b"".join(bytes.fromhex(sh._meta(f"peek {a} {n}")["hex"]) for a, n in spans)


LINE = "cat /f2 > /g"   # opens twice, reads 3000 bytes straight into the I/O buffer, writes them straight out, closes


@pytest.mark.parametrize("mode,how", [
    ("fused", "limit"), ("fused", "cancel"), ("fused", "restore"), ("generic", "limit"), ("generic", "cancel"), ("generic", "restore"),
    pytest.param("dense", "restore", marks=pytest.mark.slow)])   # the dense oracle runs 6000 tokens a second
def test_a_limit_a_cancel_or_a_restore_undoes_the_host_calls_pokes_with_the_turn(mode, how):
    h, sh = new(args=MODES[mode])
    h.put("/f2", bytes(range(32, 127)) * 32)
    sh.run("echo warm > /w")                       # the first turn writes its own state: the first snapshot is a clean one
    before = kernel_memory(sh)
    served = sh.served
    if how == "limit":
        total = sh.run(LINE)["generated_tokens"]
        sh.run("rm /g")
        assert kernel_memory(sh) != before
        sh.run("echo again > /w")
        h.nodes[h.walk(b"/f2", 0)]["data"] = bytearray(reversed(bytes(range(32, 127)) * 32))   # other bytes in the same places
        before = kernel_memory(sh)
        served = sh.served
        r = sh.run(LINE, max_tokens=int(total * 0.8))
        assert r["aborted"] == "max_tokens" and sh.served > served, (r, sh.served - served)
    elif how == "cancel":
        calls = []
        orig = h.call

        def slow(op, a, b, c, d, mem):
            calls.append(op)
            if len(calls) == 3:                    # in the middle of the line: the host asks the shell to cancel it and answers
                assert sh.cancel()
                time.sleep(0.2)
            return orig(op, a, b, c, d, mem)
        h.call = slow
        sh.set_limit(10 ** 9, 0)
        r = sh.run(LINE)
        h.call = orig
        sh.set_limit(0, 0)
        assert r["aborted"] == "cancelled" and len(calls) >= 3, (r, calls)
    else:
        sh.set_limit(10 ** 9, 0)
        r = sh.run(LINE)
        assert "aborted" not in r and kernel_memory(sh) != before
        assert sh.restore()["ok"]
        sh.set_limit(0, 0)
    assert kernel_memory(sh) == before             # every byte the host poked and the kernel wrote in the turn is gone
    h.nodes[h.walk(b"/g", 0)]["data"] = bytearray()
    assert out(sh, LINE) == "" and data_of(h, "/g") == data_of(h, "/f2")     # and the next turn is a normal one
    assert out(sh, "cat /w") == "again\n" if how == "limit" else out(sh, "cat /w") == "warm\n"
    sh.close()


def test_only_peek_and_poke_are_served_during_a_host_call_and_a_stop_is_not_a_wait():
    h, sh = new()
    seen = []
    orig = h.call

    def probe(op, a, b, c, d, mem):
        if not seen:
            seen.append(sh._meta("restore"))
            seen.append(sh._meta("limit 5 5"))
        return orig(op, a, b, c, d, mem)
    h.call = probe
    assert out(sh, "echo x > /f") == ""
    assert [x["ok"] for x in seen] == [False, False] and "only peek and poke" in seen[0]["error"]
    assert sh.run("cat /f")["context_tokens"] > 0 and data_of(h, "/f") == b"x\n"
    fin = sh.close()
    assert fin["halted"]


# ---------------------------------------------------------------- the same tokens everywhere
SESSION = ["echo hi > /f", "cat /f", "mkdir /d", "ls /", "echo x | cat > /d/p", "wc /d/p", "rm /d/p", "cat /nope"]


def reference_host(host, program=KERNEL_TXT):
    """The hook of the reference interpreter and of wasmtime: the host the engine's driver is, on a bytearray-like memory."""
    vfs, cwd_at = vfs_addresses(program)
    state = {"on": False}

    def hook(mem, byte):
        if byte == 5 and not state["on"]:   # the first wait: the host takes the files over, like HostShell.turn_on
            mem[vfs:vfs + 4] = struct.pack("<i", 1)
            mem[cwd_at:cwd_at + 4] = struct.pack("<i", 0)
            state["on"] = True
        elif byte == 6:
            serve_call(host, mem, vfs)
    return hook


def run_session(args, lines):
    h, sh = new(args=args)
    outs = [sh.run(ln)["stdout"] for ln in lines]
    fin = sh.close()
    return h, outs, fin["tokens"]


def test_the_trace_of_a_session_with_host_calls_equals_the_reference_interpreters_and_wasmtimes():
    h, outs, tokens = run_session((), SESSION)
    assert h.calls and 7 in h.calls and 10 in h.calls
    ref_host = TinyHost()
    inp = session_input(SESSION)
    _, ref, ref_out = reference_trace(load_program(), "", input_stream=inp, host=reference_host(ref_host))
    assert tokens == ref
    assert ref_host.calls == h.calls
    assert "".join(outs) == ref_out.replace("\x05", "").replace("\x06", "")
    wt_host = TinyHost()
    assert wasmtime_stdout("", input_stream=inp, host=reference_host(wt_host)) == ref_out
    assert wt_host.calls == h.calls


@pytest.mark.slow
def test_fused_generic_and_dense_engines_give_one_trace_with_host_calls():
    lines = SESSION[:4]
    traces = {name: run_session(args, lines) for name, args in MODES.items()}
    assert traces["fused"][2] == traces["generic"][2] == traces["dense"][2]
    assert traces["fused"][1] == traces["generic"][1] == traces["dense"][1]
    assert traces["fused"][0].calls == traces["generic"][0].calls == traces["dense"][0].calls


def test_a_session_with_no_host_is_the_session_it_was():
    """vfs[0] == 0: the ramfs answers, no stop is ever made, and the reference without a hook gives the same tokens."""
    lines = ["echo hi > /tmp/f", "cat /tmp/f", "mkdir /tmp/d", "ls /tmp", "echo x | cat > /tmp/d/p", "wc /tmp/d/p", "rm /tmp/d/p", "cat /nope"]
    from tmk.shell import LiveShell

    sh = LiveShell()
    outs = [sh.run(ln)["stdout"] for ln in lines]
    fin = sh.close()
    assert "\x06" not in "".join(outs)
    assert [strip_echo(o) for o in outs] == ["", "hi\n", "", "f\nd/\n", "", "1 1 2 /tmp/d/p\n", "", "cat: /nope: no such file\n"]
    _, ref, _ = reference_trace(load_program(), "", input_stream=session_input(lines))
    assert fin["tokens"] == ref


BATTERY = ["mkdir /tmp/a", "echo one two > /tmp/a/x", "echo three >> /tmp/a/x", "cat /tmp/a/x", "wc /tmp/a/x", "ls /tmp/a", "ls /tmp", "cd /tmp/a", "pwd", "cat x | tr o 0",
           "grep t x", "grep -z x", "head -n 1 x", "head x", "cat x x | wc", "cat < x", "wc < x", "ls x", "ls nofile", "rm x", "cat x", "rm /tmp/a", "cd /", "rm /tmp/a",
           "mkdir /tmp/a/b/c", "echo | wc", "tr a b", "echo \"quoted ; text\" > /tmp/q", "cat /tmp/q", "ps", "touch /tmp/t1 /tmp/t2", "ls /tmp"]


def test_the_ramfs_and_the_host_files_answer_every_command_alike():
    from tmk.shell import LiveShell

    ram = LiveShell()
    _, sh = new()
    sh.run("mkdir /tmp")
    for ln in BATTERY:
        a, b = out(ram, ln), out(sh, ln)
        assert a == b or re.sub(r"\d+", "N", a) == re.sub(r"\d+", "N", b), (ln, a, b)   # only the pids of ps differ
    ram.close()
    sh.close()


# ---------------------------------------------------------------- the tool ABI, over the ramfs and over the host
def put_str(addr, text):
    """tas lines that store `text` (and a NUL) at addr in tool RAM, a word at a time."""
    raw = text + b"\0" * (4 - len(text) % 4)
    lines = [f"i32.const {addr}", "call tmk_seek"]
    for i in range(0, len(raw), 4):
        lines += [f"i32.const {int.from_bytes(raw[i:i + 4], 'little')}", "call tmk_lit"]
    return lines


def show(*lines):
    """each value the lines leave on the stack, printed and followed by a space"""
    return [*lines, "call tmk_puti", "i32.const 32", "call tmk_putc"]


def ram_base():
    import json

    from tmk.kernel import ksyms_path

    with open(ksyms_path()) as f:
        return json.load(f)["tool_ram"][0]


def abi_tool():
    r = ram_base()
    a, b, d, data, bad, nm = r, r + 16, r + 32, r + 48, r + 64, r + 128
    L = [".tool kt"]
    for addr, text in ((a, b"/t/a"), (b, b"/t/b"), (d, b"/t"), (data, b"hello\n"), (bad, b"x\x01y")):
        L += put_str(addr, text)
    L += show(f"i32.const {d}", "call tmk_mkdir")                                                         # 0
    L += [f"i32.const {a}", "i32.const 1", "call tmk_fopen", "local.set 0"]
    L += show("local.get 0", f"i32.const {data}", "i32.const 6", "call tmk_write")                          # 6
    L += show("local.get 0", f"i32.const {bad}", "i32.const 3", "call tmk_write")                           # -1: a control byte, nothing written
    L += show("local.get 0", f"i32.const {data}", "i32.const 0", "call tmk_write")                          # 0
    L += show("local.get 0", "call tmk_close")                                                              # 0
    L += show(f"i32.const {a}", f"i32.const {b}", "call tmk_rename")                                        # 0
    L += show(f"i32.const {a}", "i32.const 0", "call tmk_fopen")                                            # -1: it moved
    L += [f"i32.const {b}", "i32.const 0", "call tmk_fopen", "local.set 0"]
    L += show("local.get 0", "call tmk_getc") + show("local.get 0", "call tmk_getc")                        # 104 101
    L += show("local.get 0", f"i32.const {nm}", "i32.const 3", "call tmk_read")                             # 3: the rest, llo
    L += show("local.get 0", "call tmk_close")
    L += [f"i32.const {b}", "i32.const 2", "call tmk_fopen", "local.set 0"]                                 # append
    L += show("local.get 0", f"i32.const {data}", "i32.const 6", "call tmk_write")                          # 6
    L += show("local.get 0", "call tmk_close")
    L += [f"i32.const {d}", "call tmk_opendir", "local.set 1"]
    L += show("local.get 1", f"i32.const {nm}", "i32.const 32", "call tmk_readdir") + [f"i32.const {nm}", "call tmk_puts", "i32.const 32", "call tmk_putc"]   # 1 b
    L += show("local.get 1", f"i32.const {nm}", "i32.const 32", "call tmk_readdir")                         # 0
    L += show("local.get 1", f"i32.const {nm}", "i32.const 32", "call tmk_read")                            # 0: a folder reads nothing
    L += show("local.get 1", "call tmk_close")
    L += show(f"i32.const {d}", "call tmk_open")                                                            # -1: tmk_open is for files
    L += show(f"i32.const {b}", "call tmk_opendir")                                                         # -1: a file is not a folder
    L += show(f"i32.const {d}", "call tmk_unlink")                                                          # -2: not empty
    L += show(f"i32.const {b}", "call tmk_unlink")                                                          # 0
    L += show(f"i32.const {d}", "call tmk_unlink")                                                          # 0
    L += show(f"i32.const {d}", "i32.const 3", "call tmk_fopen")                                            # -1: no such mode
    L += show("i32.const 1", f"i32.const {data}", "i32.const 6", "call tmk_write")                          # hello\n on the console, then 6
    L += ["i32.const 0", "return"]
    return L


def rw_tool(ram):
    p, data = ram, ram + 16
    L = [".tool rw"] + put_str(p, b"/rw") + put_str(data, b"abcd")
    L += [f"i32.const {p}", "i32.const 1", "call tmk_fopen", "local.set 0", "local.get 0", f"i32.const {data}", "i32.const 3", "call tmk_write", "drop",
          f"i32.const {p}", "i32.const 0", "call tmk_fopen", "local.set 1"]
    L += show("local.get 1", "call tmk_getc")                                                      # 97: the bytes written, not yet closed
    L += ["local.get 0", f"i32.const {data + 3}", "i32.const 1", "call tmk_write", "drop"]         # one more
    for _ in range(4):
        L += show("local.get 1", "call tmk_getc")                                                  # 98 99 100 -1
    L += ["local.get 0", "call tmk_close", "drop", "local.get 1", "call tmk_close", "drop", f"i32.const {p}", "call tmk_unlink", "drop", "i32.const 0", "return"]
    return L


def swap_tool(ram):
    """writes the new version of /sw beside it and renames it over the old one, then shows what /sw starts with; a folder is not replaced.
    Without /sw it does nothing: the splice gate runs a tool on the ramfs and refuses one that leaves a file there"""
    p, n, d, data = ram, ram + 16, ram + 32, ram + 48
    L = [".tool sw"] + put_str(p, b"/sw") + put_str(n, b"/sw.new") + put_str(d, b"/tmp") + put_str(data, b"new") + put_str(data + 8, b"\x7f")
    L += [f"i32.const {p}", "i32.const 0", "call tmk_fopen", "local.set 0", "local.get 0", "i32.const 0", "i32.lt_s", "br_if done", "local.get 0", "call tmk_close", "drop"]
    L += [f"i32.const {n}", "i32.const 1", "call tmk_fopen", "local.set 0", "local.get 0", f"i32.const {data}", "i32.const 3", "call tmk_write", "drop"]
    L += show("local.get 0", f"i32.const {data + 8}", "i32.const 1", "call tmk_write")             # 1: DEL is a file byte, as for a typed line
    L += show("i32.const 1", f"i32.const {data + 8}", "i32.const 1", "call tmk_write")             # -1: but the console is not given it
    L += ["local.get 0", "call tmk_close", "drop"]
    L += show(f"i32.const {n}", f"i32.const {d}", "call tmk_rename")                               # -1: a file never replaces a folder
    L += show(f"i32.const {n}", f"i32.const {p}", "call tmk_rename")                               # 0
    L += show(f"i32.const {p}", f"i32.const {p}", "call tmk_rename")                               # 0: onto itself, nothing happens
    L += show(f"i32.const {n}", "i32.const 0", "call tmk_fopen")                                   # -1: it moved
    L += [f"i32.const {p}", "i32.const 0", "call tmk_fopen", "local.set 0"] + show("local.get 0", "call tmk_getc")   # 110
    L += ["local.get 0", "call tmk_close", "drop", "done:", "i32.const 0", "return"]
    return L


def copy_tool(ram):
    """copies /in to /out a byte at a time: one tmk_getc, one tmk_write"""
    i, o, b = ram, ram + 16, ram + 32
    L = [".tool cpy"] + put_str(i, b"/in") + put_str(o, b"/out") + put_str(b, b"")
    L += [f"i32.const {i}", "i32.const 0", "call tmk_fopen", "local.set 0", "local.get 0", "i32.const 0", "i32.lt_s", "br_if none", f"i32.const {o}", "i32.const 1", "call tmk_fopen", "local.set 1",
          "loop:", "local.get 0", f"i32.const {b}", "i32.const 1", "call tmk_read", "i32.const 1", "i32.ne", "br_if done",
          "local.get 1", f"i32.const {b}", "i32.const 1", "call tmk_write", "drop", "br loop", "done:",
          "local.get 0", "call tmk_close", "drop", "local.get 1", "call tmk_close", "drop", "none:", "i32.const 0", "return"]
    return L


def getc_tool(ram, n):
    """reads n bytes of /gc with tmk_getc, prints how many it got"""
    L = [".tool gc"] + put_str(ram, b"/gc")
    L += ["i32.const 0", "local.set 1", f"i32.const {ram}", "i32.const 0", "call tmk_fopen", "local.set 0", "loop:", "local.get 0", "call tmk_getc", "i32.const 0", "i32.lt_s", "br_if done",
          "local.get 1", "i32.const 1", "i32.add", "local.set 1", "br loop", "done:"]
    L += show("local.get 1") + ["i32.const 0", "return"]
    return L


WANT_ABI = "0 6 -1 0 0 0 -1 104 101 3 0 6 0 1 b 0 0 0 -1 -1 -2 0 0 -1 hello\n6 "


def _shell(kernel_copy):
    """An EvolvingShell on a private kernel copy (tests/conftest.py `kernel_copy`, removed at teardown)."""
    from tmk.evolve import EvolvingShell, make_proposer

    live, tmp = kernel_copy
    return EvolvingShell(live, make_proposer("mock"), os.path.join(tmp, "evo.jsonl"), hot_threshold=10**9)


@pytest.mark.slow
def test_a_tool_replaces_a_file_by_rename_and_a_byte_copy_asks_the_host_once_per_buffer(monkeypatch, kernel_copy):
    from test_limits import _tas

    from tmk.shell import LiveShell

    monkeypatch.setattr(LiveShell, "_read_until_wait", vfs_host.read_until_wait)
    sess = _shell(kernel_copy)
    try:
        for name, body in (("sw", swap_tool), ("cpy", copy_tool)):
            st = _tas(sess, name, body(ram_base()))["tas"]
            assert st["pass"], f"{name}: {st}"
        want = "1 -1 -1 0 0 -1 110 "
        sess.run("echo old > /sw")
        assert strip_echo(sess.run("sw")["stdout"]) == want
        assert strip_echo(sess.run("cat /sw")["stdout"]) == "new\x7f"
        h = TinyHost()
        vfs_host.attach(sess.sh, h)
        sess.run("mkdir /tmp")
        sess.run("echo old > /sw")
        assert strip_echo(sess.run("sw")["stdout"]) == want and data_of(h, "/sw") == b"new\x7f"
        body = lines_of(3, 900)
        assert len(body) > 16384
        h.put("/in", body)
        h.calls.clear()
        sess.run("cpy")
        assert data_of(h, "/out") == body
        # one read per buffer plus the end, and at most one more after each flush: never one per byte
        assert h.calls.count(2) <= 2 * (len(body) // 16384 + 2) and h.calls.count(3) <= len(body) // 16384 + 2, h.calls
    finally:
        sess.close()


@pytest.mark.slow
def test_the_tool_abi_is_the_same_over_the_ramfs_and_over_the_host(monkeypatch, kernel_copy):
    from test_limits import _tas

    from tmk.shell import LiveShell

    monkeypatch.setattr(LiveShell, "_read_until_wait", vfs_host.read_until_wait)
    sess = _shell(kernel_copy)
    try:
        st = _tas(sess, "kt", abi_tool())
        assert st["tas"]["pass"], st["tas"]
        want = WANT_ABI
        ram = strip_echo(sess.run("kt")["stdout"])
        assert ram == want, ram
        assert _tas(sess, "rw", rw_tool(ram_base()))["tas"]["pass"] and _tas(sess, "gc", getc_tool(ram_base(), 0))["tas"]["pass"]
        assert strip_echo(sess.run("rw")["stdout"]) == "97 98 99 100 -1 "
        gcb = sess.run("gc")["generated_tokens"]
        sess.sh.run("echo xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx > /gc")
        gcr = sess.run("gc")
        ram_cost = (gcr["generated_tokens"] - gcb) / 100
        h = TinyHost()
        vfs_host.attach(sess.sh, h)
        assert strip_echo(sess.run("rw")["stdout"]) == "97 98 99 100 -1 "
        assert strip_echo(sess.run("kt")["stdout"]) == want
        h.put("/gc", b"")
        base = sess.run("gc")["generated_tokens"]
        h.nodes[h.walk(b"/gc", 0)]["data"] = bytearray(b"x" * 20000)
        r = sess.run("gc")
        assert strip_echo(r["stdout"]) == "20000 "
        host_cost = (r["generated_tokens"] - base) / 20000
        print("cost: tmk_getc per byte (the loop is about 100 of it), ramfs", ram_cost, "host", host_cost)
        assert host_cost < 1.3 * ram_cost
        assert sess.sh.served > 10 and {1, 2, 3, 4, 5, 7, 9} <= set(h.calls)
        # the tool's files went to the host and are gone again
        assert h.walk(b"/t", 0) is None
    finally:
        sess.close()


def test_the_time_the_host_takes_is_not_the_turns_time():
    """A host call is not a turn boundary: a per-turn wall-clock limit does not count the time blocked in it, nor does the engine's report."""
    h, sh = new()
    h.put("/f", b"abc\n")
    orig = h.call

    def slow(op, a, b, c, d, mem):
        time.sleep(1.2)
        return orig(op, a, b, c, d, mem)
    h.call = slow
    r = sh.run("cat /f", timeout_ms=1000)               # three calls and more: 3.6 s of waiting, under a 1 s limit
    assert "aborted" not in r and strip_echo(r["stdout"]) == "abc\n"
    assert r["engine_seconds"] < 1.0 and r["wall_seconds"] > 3.0, r
    sh.close()
