"""Issues #53 and #59: a line typed into the kernel never loses a word, and a line it cannot carry out as written (an empty
stage, a redirect with no file name, a second `>` or `<`) is refused whole, before any stage of it runs. The kernel runs here as the original wasm in wasmtime (no engine: the engine's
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
EMPTY = "sh: empty pipe stage\n"
UNCLOSED = "sh: unclosed quote\n"      # a quote that never closes before the end of the line: sh refuses it, and the segment runs nothing
NO_FILE = "sh: redirect with no file name\n"
TWICE_OUT, TWICE_IN = "sh: more than one > in a line\n", "sh: more than one < in a line\n"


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
             "echo " + " ".join('""' for _ in range(168))]      # empty words apart (glued, `""""` is one)
    assert len(lines[1]) == 5 + len(full) == 511
    got = live(lines)
    assert got[0] == numbers(15) + "\n" and got[1] == full + "\n"
    assert got[2] == "" and got[3] == numbers(15) + "\n"                      # through '>'
    assert got[4] == numbers(15) + "\n" and got[5] == numbers(15) + "\n"      # in a pipe, first and last stage
    assert all(f"{i}: no such file" in got[6] for i in range(1, 15))           # the middle stage: cat names each of its 14 words
    assert got[7] == " " * 167 + "\n"                                         # 168 empty words


def test_single_quotes_make_one_literal_word_as_in_sh():
    """`'...'` is one word whose every byte is literal: no escape (`\n` stays a backslash and an n), no `"` special, and no `;` `|` `&&` `<` `>` `#` inside it
    splits or redirects. It opens at the start of a word, and a quote that never closes holds the rest of the line (as `"` does)."""
    cases = [
        (r"echo 'a b'", "a b\n"),
        (r"echo 'x%sy\n' 1", "x%sy\\n 1\n"),
        (r"echo 'q r' s", "q r s\n"),
        (r"""echo 'a\\b' '\"' 'it"s'""", 'a\\\\b \\" it"s\n'),
        (r"echo ';|&&<>#' x", ";|&&<># x\n"),
        (r"echo 'b\na\nb\n' | cat", "b\\na\\nb\\n\n"),
        (r"echo 'a b' > /tmp/s", ""),
        (r"cat /tmp/s", "a b\n"),
        (r"echo ''", "\n"),
        (r"echo ' x ' y", " x  y\n"),
        (r"""echo "it's" 'say "hi"'""", 'it\'s say "hi"\n'),
        (r"echo 'open ; echo no", UNCLOSED), (r"echo it's ok", UNCLOSED), ('echo "open', UNCLOSED), (r"echo 'a\' x'", UNCLOSED), ("echo a # it's", UNCLOSED), ('echo "a\\" x', UNCLOSED),
        (r"echo don''t", "dont\n"),
    ]
    got = live([line for line, _ in cases])
    assert got == [want for _, want in cases]
    assert live(["echo 'one'; echo 'two;'"]) == ["one\n", "two;\n"]        # a `;` outside the quotes still ends the statement (one record each)


GLUED = [      # (what follows `echo `, the words the kernel makes of it): a word goes on across a quote, as in sh
    ("'my file'.txt", ["my file.txt"]), ("'a'b", ["ab"]), ('"a"b', ["ab"]), ("a'b c'", ["ab c"]), ("'x'\"y\"", ["xy"]), ("\"a b\"'c d'e f", ["a bc de", "f"]),
    ('--to="a b" x', ["--to=a b", "x"]), ("'a'#b", ["a#b"]), ("x'a;b'y", ["xa;by"]), ("'a'\"b|c\"'d>e'", ["ab|cd>e"]), ("''x''", ["x"]), ("''''", [""]),
    ("a'b'c'd'e", ["abcde"]), (r"'a\'b", ["a\\b"]), (r'"a\"b"c', ['a"bc']),
]


def test_a_word_goes_on_across_quotes_as_in_sh_in_the_kernel_and_in_the_host_readers():
    """`'my file'.txt` is one word, and so is `a'b c'` or `--to="a b"`: a quote opens anywhere in a word and a word goes on after its closing quote. The kernel
    prints the words of `echo`, and the host's readers (kernel.segment_spans, policy._parse, dialect.kernel_parse) read them the same."""
    got = live([f"echo {line}" for line, _ in GLUED])
    for (line, words), out in zip(GLUED, got, strict=True):
        assert out == " ".join(words) + "\n", line
        assert P.shell_segments(f"echo {line}") == [f"echo {line}"], line
        assert P._parse(f"echo {line}")[0] == [["echo", *words]], line
        assert kernel_parse(f"echo {line}")[0] == [["echo", *words]], line
    script = "echo 'a;b'c; echo d; echo x'y;z'w"
    assert batch(script) == ["a;bc\n", "d\n", "xy;zw\n"]
    assert P.shell_segments(script) == ["echo 'a;b'c", " echo d", " echo x'y;z'w"]
    assert live(["echo 'a'|cat", "echo a'b c'&&echo d"]) == ["a\n", "ab c\nd\n"]      # an operator right after a closing quote ends the word


def test_a_quote_that_never_closes_is_refused_by_the_kernel_and_the_gate_alike():
    """sh refuses it, and so does the kernel ("sh: unclosed quote", nothing of the segment runs, the segments before it have run); the gate's readers all say so too
    (policy._parse, policy.refusal, dialect.kernel_parse), so a sentence with an apostrophe never runs as a command."""
    lines = ["echo a; echo it's ok", "echo keep > /tmp/q", "echo gone > /tmp/q; echo 'x > /tmp/q", "cat /tmp/q", "echo a && echo 'b", 'echo "a\\" b']
    assert live(lines) == ["a\n", UNCLOSED, "", "", UNCLOSED, "gone\n", UNCLOSED, UNCLOSED]
    for line in ("echo it's ok", "echo 'x > /tmp/q", 'echo "a\\" b', "echo a # it's"):
        assert P._parse(line)[3] == P.UNCLOSED == "unclosed quote" and P.refusal(line) == P.UNCLOSED and kernel_parse(line) is None


def test_the_worst_line_for_the_word_buffer_fits_exactly():
    """echo&a&a&...&bb: 511 bytes, 254 words ('&' ends a word and is a blank), the 512 bytes of text of the kernel are full to the last NUL."""
    line = "echo" + "&a" * 252 + "&bb"
    assert len(line) == 511 and len(P._parse(line)[0][0]) == 254
    assert live([line]) == [" ".join(["a"] * 252 + ["bb"]) + "\n"]


def test_a_line_that_does_not_fit_is_refused_whole_and_changes_nothing():
    lines = ["echo keep > /tmp/f", "echo " + "b" * 507 + " > /tmp/f", "echo ok; echo " + "c" * 600, "echo a | cat | cat | cat | cat > /tmp/g",
             "echo a | cat | cat | cat | touch /tmp/h", "echo a | cat | cat | cat |", "ls /tmp", "cat /tmp/f",
             "echo " + "d" * 506]                       # 511 bytes: fits
    got = live(lines)
    assert got[1] == got[2] == TOO_LONG and got[3] == got[4] == "" and got[5] == EMPTY        # five stages run (the file g and h are made)
    assert got[6] == "f\ng\nh\n" and got[7] == "keep\n" and got[8] == "d" * 506 + "\n"
    assert live(["echo \x01a\x04 " + "x" * 500, "pwd"]) == ["a " + "x" * 500 + "\n", "/\n"]      # control bytes are dropped, not counted


def test_a_batch_script_refuses_a_long_statement_and_goes_on():
    script = (f"echo {numbers(15)}; echo " + "z" * 520 + " > /tmp/q; echo " + "z" * 50 + "\n   echo " + "y" * 500 + "\necho a|cat|cat|cat|cat;echo still\nls /tmp")
    assert batch(script) == [numbers(15) + "\n", TOO_LONG, "z" * 50 + "\n", "y" * 500 + "\n", "a\n", "still\n", ""]


def test_a_line_may_have_as_many_stages_as_it_has_room_for():
    """The stage limit was 4. Now a line's own 511 bytes bound it: "a|a|...|a" is 256 stages, each one run (and each one a command that is not found)."""
    deep = "|".join(["a"] * 256)
    assert len(deep) == 511
    got = live(["echo hi | cat | cat | cat | cat | cat | cat | cat | cat | cat | wc -c", "echo " + "x" * 20 + "|" + "|".join(["cat"] * 100) + "|wc -c", deep, "pwd"])
    assert got[0] == "3\n" and got[1] == "21\n"
    assert got[2].count("command not found") == 256 and "too many" not in got[2] and got[3] == "/\n"


def test_a_line_the_shell_cannot_carry_out_is_refused_before_anything_of_it_runs():
    lines = ["echo keep > /tmp/f", "rm /tmp/f | | echo b", "rm /tmp/f |", "| rm /tmp/f", "rm /tmp/f | > /tmp/g | cat",
             "echo hi > /tmp/x > /tmp/y", "echo hi > /tmp/x >> /tmp/y", "echo hi >", "echo hi > # /tmp/x", "echo hi > | cat", "cat < /tmp/f <", "cat < /tmp/f < /tmp/f",
             "cat < /tmp/f > /tmp/g < /tmp/f", "rm /tmp/f > > /tmp/x", "ls /tmp", "cat /tmp/f", "> /tmp/z", "|", "&", "echo ok > /tmp/f", "cat /tmp/f"]
    got = live(lines)
    assert got[1] == got[2] == got[3] == got[4] == EMPTY                       # nothing before or after the empty stage runs
    assert got[5] == got[6] == TWICE_OUT and got[7] == got[8] == got[9] == NO_FILE
    assert got[10] == got[11] == got[12] == TWICE_IN and got[13] == NO_FILE
    assert got[14] == "f\n" and got[15] == "keep\n"                            # no target was made or emptied, /tmp/f is still there
    assert got[16] == "" and got[17] == EMPTY and got[18] == "" and got[19] == "" and got[20] == "ok\n"      # a lone "> f" and "&" stay quiet no-ops


def test_a_refused_part_does_not_stop_the_other_parts_of_the_line():
    script = "echo a; echo b | | cat; echo c > /tmp/x > /tmp/y; echo d >; echo e"
    assert batch(script) == ["a\n", EMPTY, TWICE_OUT, NO_FILE, "e\n"]


def line_words(line):
    """What the host reads of a line for the kernel's last stage: its words, its `>` target and why the kernel refuses it ("" when it does not)."""
    stages, _, rout, refused = P._parse(line)
    return stages, rout, refused


def random_line(r):
    pieces = ["a", "bb", "x1", '""', '"c d"', '"e|f"', "g\\h", '"\\""', '"i\\\\j"', "k#l", "m&n", "$", "'j k'", "'l|m'", "'n\\o'", "''", "'p\"q'", "'r;s'", "p'q r's",
              "'a'b", '"a"b', "a'b c'", "'x'\"y\"", "--t='u v'", "'w'#", '"\\"x"y', "'a;b'c'd;e'f"]
    redirects = ["> /tmp/t", ">> /tmp/t", "< /tmp/u", ">", "<", ">>", "> > /tmp/t", "> # c"]
    def stage():
        words = [r.choice(pieces) for _ in range(r.choice([0, 1, 2, 5, 14, 15, 16, 40, 120]))]
        stage = "echo " + "".join(w + r.choice([" ", " ", " ", ""]) for w in words) if r.random() < 0.85 else r.choice(["", " ", "&"])      # sometimes an empty stage
        return stage + (" " + r.choice(redirects) if r.random() < 0.2 else "")
    n = r.choice([1, 1, 1, 2, 3, 4, 4, 5])
    line = " | ".join([stage() for _ in range(n)])
    return line if r.random() < 0.5 else line + " " + r.choice(["# tail", "> /tmp/t", "<", "|", ">> /tmp/t < /tmp/u", ""])


def test_the_hosts_reading_of_a_line_is_the_kernels():
    """Random lines, up to five stages and over the line limit: policy._parse says which are refused and what the last stage's words are,
    and the kernel's echo prints exactly those words (or says why it ran nothing)."""
    r = random.Random(59)
    lines = ["echo x > /tmp/u"]
    while len(lines) < 400:
        line = random_line(r)
        if "\n" not in line and "\x00" not in line:
            lines.append(line)
    typed = [P._typed(ln)[0] for ln in lines]
    got = live(lines)
    refusals = {}
    for line, kept, out in zip(lines[1:], typed[1:], got[1:]):
        _, cut = P._typed(line)
        segs = P.shell_segments(kept)
        assert len(segs) == 1, line                      # '#' ends the line and no ';' is generated
        stages, rout, refused = line_words(segs[0])
        if cut:
            assert out == TOO_LONG, line
        elif refused:
            assert out == f"sh: {refused}\n", line
            refusals[refused] = refusals.get(refused, 0) + 1
        else:
            assert out == ("" if rout is not None or not stages else " ".join(stages[-1][1:]) + "\n"), line
        assert P.refusal(line) == (P.TOO_LONG if cut else refused), line
        host = kernel_parse(segs[0])             # the host's other reader agrees on the words, and never keeps a line the kernel refuses
        assert (host is None) == bool(refused) and (host is None or host[0] == stages), line
    assert {P.EMPTY_STAGE, P.NO_FILE, "more than one > in a line", "more than one < in a line"} <= set(refusals), refusals


def test_every_word_of_a_line_is_in_the_other_host_reader_too():
    line = "echo " + numbers(100) + " | cat a b c d e f g h i j k l m n o p"
    assert kernel_parse(line)[0] == P._parse(line)[0] and len(P._parse(line)[0][0]) == 101 and len(P._parse(line)[0][1]) == 17
