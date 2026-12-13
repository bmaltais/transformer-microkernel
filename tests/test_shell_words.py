"""Issue #53: a line typed into the kernel never loses a word. The kernel runs here as the original wasm in wasmtime (no engine: the engine's
bit-exactness has its own tests) and the host's copy of its parser, `policy._parse`, must read every line the same way: the gate judges a
line as the kernel will read it."""
import os
import random

import pytest

from tmk import policy as P
from tmk.dialect import kernel_parse
from tmk.kernel import KERNEL_WASM, session_input, wasmtime_stdout

pytestmark = pytest.mark.skipif(not os.path.exists(KERNEL_WASM), reason="run ./build.sh first")

TOO_LONG = "sh: line too long (511 bytes at most)\n"
TOO_MANY = "sh: too many pipes (4 stages at most)\n"


def live(lines):
    """What each typed line of one live session printed, without the echo of the line."""
    outs = wasmtime_stdout("", input_stream=session_input(lines)).replace("\x05", "").split("\x1e")[:-1]
    return [o.split("\n", 1)[1] if o.startswith("$ ") else o for o in outs]


def batch(script):
    return [o.split("\n", 1)[1] if o.startswith("$ ") else o for o in wasmtime_stdout(script).split("\x1e")[:-1]]


def numbers(n):
    return " ".join(str(i) for i in range(1, n + 1))


def test_echo_keeps_every_word_alone_redirected_and_in_a_pipe():
    full = " ".join(["a"] * 252 + ["bb"])               # echo + 253 words: 511 bytes, the longest line
    lines = [f"echo {numbers(15)}", f"echo {full}", f"echo {numbers(15)} > /tmp/f", "cat /tmp/f", f"echo {numbers(15)} | cat | cat | cat",
             f"echo x | echo {numbers(15)}", f"echo x | cat {numbers(14)} | cat",
             "echo " + "" .join('""' for _ in range(253))]
    assert len(lines[1]) == 5 + len(full) == 511
    got = live(lines)
    assert got[0] == numbers(15) + "\n" and got[1] == full + "\n"
    assert got[2] == "" and got[3] == numbers(15) + "\n"                      # through '>'
    assert got[4] == numbers(15) + "\n" and got[5] == numbers(15) + "\n"      # in a pipe, first and last stage
    assert all(f"{i}: no such file" in got[6] for i in range(1, 15))           # the middle stage: cat names each of its 14 words
    assert got[7] == " " * 252 + "\n"                                         # 253 empty words


def test_the_worst_line_for_the_word_buffer_fits_exactly():
    """echo>a>a>...>aa: 511 bytes, 255 words and targets, the 512 bytes of text of the kernel are full to the last NUL."""
    line = "echo" + ">a" * 252 + ">aa"
    assert len(line) == 511
    assert live([line, "ls", "cat aa"]) == ["", "tmp/\nhome/\naa\n", "\n"] and P._parse(line)[2] == "aa"


def test_a_line_that_does_not_fit_is_refused_whole_and_changes_nothing():
    lines = ["echo keep > /tmp/f", "echo " + "b" * 507 + " > /tmp/f", "echo ok; echo " + "c" * 600, "echo a | cat | cat | cat | cat > /tmp/g",
             "echo a | cat | cat | cat | touch /tmp/h", "echo a | cat | cat | cat |", "ls /tmp", "cat /tmp/f",
             "echo " + "d" * 506]                       # 511 bytes: fits
    got = live(lines)
    assert got[1] == got[2] == TOO_LONG and got[3] == got[4] == got[5] == TOO_MANY
    assert got[6] == "f\n" and got[7] == "keep\n" and got[8] == "d" * 506 + "\n"
    assert live(["echo \x01a\x04 " + "x" * 500, "pwd"]) == ["a " + "x" * 500 + "\n", "/\n"]      # control bytes are dropped, not counted


def test_a_batch_script_refuses_a_long_statement_and_goes_on():
    script = (f"echo {numbers(15)}; echo " + "z" * 520 + " > /tmp/q; echo " + "z" * 50 + "\n   echo " + "y" * 500 + "\necho a|b|c|d|e;echo still\nls /tmp")
    assert batch(script) == [numbers(15) + "\n", TOO_LONG, "z" * 50 + "\n", "y" * 500 + "\n", TOO_MANY, "still\n", "f\n"[:0] + "\n"[:0]]


def line_words(line):
    """What the host reads of a line for the kernel's last stage: its words, and its `>` target."""
    stages, _, rout, over = P._parse(line)
    return stages, rout, over


def random_line(r):
    pieces = ["a", "bb", "x1", '""', '"c d"', '"e|f"', "g\\h", '"\\""', '"i\\\\j"', "k#l", "m&n", "'", "$"]
    def stage():
        words = [r.choice(pieces) for _ in range(r.choice([0, 1, 2, 5, 14, 15, 16, 40, 120]))]
        return "echo " + " ".join(words)
    n = r.choice([1, 1, 1, 2, 3, 4, 4, 5])
    line = " | ".join([stage() for _ in range(n)])
    return line if r.random() < 0.5 else line + " " + r.choice(["# tail", "> /tmp/t", "<", ""])


def test_the_hosts_reading_of_a_line_is_the_kernels():
    """Random lines, up to five stages and over the line limit: policy._parse says which are refused and what the last stage's words are,
    and the kernel's echo prints exactly those words (or says why it ran nothing)."""
    r = random.Random(53)
    lines = []
    while len(lines) < 150:
        line = random_line(r)
        if "\n" not in line and "\x00" not in line and not line.rstrip().endswith("|"):
            lines.append(line)
    typed = [P._typed(ln)[0] for ln in lines]
    got = live(lines)
    refused = 0
    for line, kept, out in zip(lines, typed, got):
        _, cut = P._typed(line)
        segs = P.shell_segments(kept)
        assert len(segs) == 1, line                      # '#' ends the line and no ';' is generated
        stages, rout, over = line_words(segs[0])
        if cut:
            assert out == TOO_LONG, line
        elif over:
            assert out == TOO_MANY, line
        else:
            assert out == ("" if rout is not None else " ".join(stages[-1][1:]) + "\n"), line
        refused += out in (TOO_LONG, TOO_MANY)
        assert kernel_parse(segs[0])[0] == stages or over, line      # the host's other reader agrees on the words
    assert refused >= 5


def test_every_word_of_a_line_is_in_the_other_host_reader_too():
    line = "echo " + numbers(100) + " | cat a b c d e f g h i j k l m n o p"
    assert kernel_parse(line)[0] == P._parse(line)[0] and len(P._parse(line)[0][0]) == 101 and len(P._parse(line)[0][1]) == 17
