"""Issue #42 slice B: the kernel and the engine side of the host-backed files. The host here is tests/vfs_host.py's TinyHost (the op table of the
design); the driver that answers the engine's 0x06 stop is HostShell, written to be lifted into LiveShell."""
import os
import random
import re
import struct
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tmk import tas as T  # noqa: E402
from tmk.kernel import KERNEL_BIN, KERNEL_TXT, load_program, reference_trace, session_input, wasmtime_stdout  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.shell import strip_echo  # noqa: E402
from vfs_host import EngineMem, HostShell, T_DIR, T_FILE, TinyHost, serve_call, vfs_addresses  # noqa: E402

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


def test_no_function_of_the_kernel_shifts_by_31_the_way_the_lowering_gets_wrong():
    """clang turns `r < 0 ? -1 : 0` into `r >> 31`, and the lowering makes an i32.shr_s by a non-multiple of 8 a logical shift: a failed mkdir
    reported success (a name over 15 bytes), and so would a failed tmk_rename. tests/test_tc.py scans only the tmk_ functions; this is every one."""
    from tmk.kernel import KERNEL_WASM
    from transformer_vm.compilation.decoder import decode

    raw = open(KERNEL_WASM, "rb").read()
    mod = decode(raw)
    for fi, func in enumerate(mod.functions):
        ins = func.instructions
        for j, x in enumerate(ins):
            if x.opcode == 0x75:   # i32.shr_s
                assert ins[j - 1].opcode == 0x41 and (ins[j - 1].immediates[0] & 31) % 8 == 0, (fi, j)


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
    assert out(sh, "wc /big") == f"{big.count(b'\n')} {len(big.split())} {len(big)} /big\n"
    assert out(sh, "cat /big | wc") == f"{big.count(b'\n')} {len(big.split())} {len(big)}\n"
    assert out(sh, "grep foo /big > /g") == ""
    assert data_of(h, "/g") == b"".join(x + b"\n" for x in big.split(b"\n") if b"foo" in x)
    first = b"".join(x + b"\n" for x in big.split(b"\n")[:3])
    assert out(sh, "head -n 3 /big") == first.decode() and out(sh, "head -n 3 /big > /hd") == "" and data_of(h, "/hd") == first
    assert out(sh, "tr a-c A-C /big > /t") == ""
    assert data_of(h, "/t") == big.translate(bytes.maketrans(b"a-c", b"A-C"))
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
    h, sh = new()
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


def test_a_tool_reading_a_file_it_is_writing_sees_its_own_writes_and_a_failed_open_leaves_nothing():
    h, sh = new()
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
    want = f"{mapped.count(b'\n')} {len(mapped.split())} {len(mapped)}\n"
    for _ in range(12):   # 12 pipelines of 3 pipes: the ramfs has two, the host has no limit; no entry is left behind
        assert out(sh, "cat /in | tr a A | grep A | wc") == want
    assert out(sh, "cat /in | tr a A | grep gAmmA | wc") == "1 2 12\n"
    assert out(sh, "wc < /in | wc") == "1 3 7\n"
    sh.close()


def test_the_working_folder_removed_and_ps():
    h, sh = new()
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
    assert out(sh, "cat /secret/x") == "cat: /secret/x: no such file (denied by policy)\n"
    assert out(sh, "mkdir /secret") == "mkdir: /secret: cannot create (denied by policy)\n"
    assert out(sh, "echo x > /secret/y") == "sh: /secret/y: cannot write (denied by policy)\n"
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


def test_a_stop_answered_with_end_of_input_fails_the_call_and_the_session_ends_cleanly():
    h, sh = new()
    sh.host = None

    def eof(self):
        self.p.stdin.close()
    sh._serve = eof.__get__(sh)
    r = sh.run("cat /anything")
    assert r["stdout"].startswith("$ cat /anything") and "no such file" in r["stdout"]
    assert sh.halted is not None or sh.dead is False


def test_user_data_0x06_is_never_a_host_call():
    h, sh = new()
    h.put("/six", b"a\x06b\n")
    n = len(h.calls)
    raw = sh.run("cat /six")["stdout"]
    assert "a\x1ab\n" in raw and "\x06" not in raw          # SUB, like the 0x05 of user data
    assert sh.served == len(h.calls) and len(h.calls) > n
    sh.close()


# ---------------------------------------------------------------- costs
def test_token_costs_of_cat_a_small_write_and_getc():
    big = bytes(range(32, 127)) * 1400    # 128 KiB - a bit, in 95-byte rows without a newline: fine for cat
    big = big[:131072]
    h, sh = new(max_gen=300_000_000)
    h.put("/big", big)
    sh.run("echo warm > /w")
    cat = sh.run("cat /big > /c")["generated_tokens"]
    echo = sh.run("echo hi > /f")["generated_tokens"]
    ramfs = sh.run("echo hi > /tmp/g")["generated_tokens"]
    assert data_of(h, "/c") == big
    print("cost: cat 128 KiB", cat, "tokens; echo hi > /f", echo)
    assert cat < 100_000 and echo < 80_000, (cat, echo)
    sh.close()
