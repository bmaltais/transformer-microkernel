"""The flags a brain reaches for: head -c, tail, wc -l/-w/-c, grep -i/-v/-c. The kernel runs here as the original wasm in wasmtime (no engine), except
the one test of a file past the window of tail, which needs a host-backed file. The host's copy of how each command opens its files (`policy.line_effects`)
and `dialect` must read the flags the same way: a policy that took `-l` for the file name would let `wc -l /secret` read what it never checked."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tmk import policy as P
from tmk.dialect import Intent, interpret
from tmk.kernel import KERNEL_WASM, session_input, wasmtime_stdout

pytestmark = pytest.mark.skipif(not os.path.exists(KERNEL_WASM), reason="run ./build.sh first")

HEX = "".join(f"{b:02x}" for b in b"Alpha one\nbeta TWO\n\nGamma\nalpha three\n")      # five lines, one empty, ends in a newline
NOEOL = "".join(f"{b:02x}" for b in b"a\nb\nc")                                         # the last line has no newline


def live(lines):
    """What each typed line of one session printed, without the echo of the line."""
    outs = wasmtime_stdout("", input_stream=session_input(["write /f " + HEX, "write /g " + NOEOL, *lines])).replace("\x05", "").split("\x1e")[:-1]
    return [o.split("\n", 1)[1] if o.startswith("$ ") else o for o in outs][2:]


def test_head_takes_bytes_with_dash_c():
    got = live(["head -c 5 /f", "cat /f | head -c 12", "head -c 0 /f", "head -c 9999 /f | wc -c", "head -c 3", "head -c 4 /nope", "head -n 1 /f", "head -c 2 /f /g"])
    assert got[:4] == ["Alpha", "Alpha one\nbe", "", "38\n"] and got[4] == "" and "no such file" in got[5] and got[6] == "Alpha one\n" and got[7] == "Al"


def test_tail_prints_the_last_lines_or_bytes():
    got = live(["tail -n 2 /f", "tail /g", "tail -n 2 /g", "tail -n 1 /g", "tail -n 0 /f", "tail -n 99 /g", "tail -c 6 /f", "tail -c 99 /g", "cat /f | tail -n 1",
                "tail -n 2 /nope", "tail -n 2", "tail -c 0 /g"])
    assert got[0] == "Gamma\nalpha three\n" and got[1] == "a\nb\nc" and got[2] == "b\nc" and got[3] == "c" and got[4] == ""
    assert got[5] == "a\nb\nc" and got[6] == "three\n" and got[7] == "a\nb\nc" and got[8] == "alpha three\n"
    assert "no such file" in got[9] and got[10] == "" and got[11] == ""


def test_tail_of_a_file_is_the_whole_of_a_short_one_by_default():
    assert live(["tail /f"]) == ["Alpha one\nbeta TWO\n\nGamma\nalpha three\n"]


def test_wc_counts_one_thing_with_a_flag():
    got = live(["wc /f", "wc -l /f", "wc -w /f", "wc -c /f", "cat /f | wc -l", "cat /f | wc -c", "wc -l /nope", "wc -l", "wc -x"])
    assert got[:6] == ["5 7 38 /f\n", "5 /f\n", "7 /f\n", "38 /f\n", "5\n", "38\n"] and "no such file" in got[6] and got[7] == "0\n" and "-x: no such file" in got[8]


def test_grep_has_v_i_and_c():
    got = live(["grep alpha /f", "grep -i alpha /f", "grep -v alpha /f", "grep -c alpha /f", "grep -ic alpha /f", "grep -vc alpha /f", "grep -c zzz /f",
                "grep -i -v ALPHA /f", "cat /f | grep -i gamma", "grep -i", "grep -x /f", "grep -v zzz /g", "grep -c a /g", "grep - /f"])
    assert got[0] == "alpha three\n" and got[1] == "Alpha one\nalpha three\n" and got[2] == "Alpha one\nbeta TWO\n\nGamma\n"
    assert got[3] == "1\n" and got[4] == "2\n" and got[5] == "4\n" and got[6] == "0\n"
    assert got[7] == "beta TWO\n\nGamma\n" and got[8] == "Gamma\n" and "usage" in got[9]
    assert got[10] == "" and got[11] == "a\nb\nc\n" and got[12] == "1\n" and got[13] == ""   # "-x" and "-" are patterns, as before


def test_grep_flags_and_an_empty_line():
    """-v prints an empty line (it has no match); without it an empty line never matches."""
    assert live(["grep -v a /f | wc -l", "grep -c beta /f", "echo a | grep -v b | wc -l"]) == ["1\n", "1\n", "1\n"]


def test_the_status_of_grep_follows_what_it_printed():
    got = live(["grep -v Alpha /g && echo yes", "grep -vc a /g && echo yes", "grep -v a /g && echo yes", "grep -c zzz /g || echo none"])
    assert got[0] == "a\nb\nc\nyes\n" and got[1] == "2\nyes\n" and got[2] == "b\nc\nyes\n" and got[3] == "0\nnone\n"


def test_head_and_tail_take_the_obsolete_dash_number_for_dash_n():
    """`head -3 f` is `head -n 3 f`: a word of `-` and digits only (`-3x`, `-` and `-n` are not)."""
    got = live(["head -1 /f", "head -2 /g", "cat /f | head -1", "head -0 /f", "head -1", "head -3x /g", "tail -1 /f", "tail -2 /g", "cat /f | tail -1", "tail -0 /f", "tail -2",
                "tail -2x /g", "head -1 -n 2 /f", "head -n -1 /f", "head - /g", "head -1 /nope",
                "head -2147483648 /g", "head -4294967295 /g", "tail -99999999999999999999 /g", "head -2147483647 /g", "head -4294967297 /g"])
    assert got[0] == "Alpha one\n" and got[1] == "a\nb\n" and got[2] == "Alpha one\n" and got[3] == "" and got[4] == ""
    assert "no such file" in got[5] and got[6] == "alpha three\n" and got[7] == "b\nc" and got[8] == "alpha three\n" and got[9] == "" and got[10] == ""
    assert "no such file" in got[11] and "no such file" in got[12] and got[13] == "" and "no such file" in got[14] and "no such file" in got[15]
    assert got[16:] == ["a\nb\nc"] * 5      # a run of digits is a count, however big (it saturates at 2147483647): never a file name
    for line in ("head -2147483648 f", "head -4294967295 f", "tail -99999999999999999999 f", "head -4294967297 f"):
        assert set(P.line_effects(line).reads) == {"/f"}, line      # the gate reads what the kernel opens


# ------------------------------------------------------------------ the host reads the flags as the kernel does
@pytest.mark.parametrize("line, reads", [
    ("wc -l f", {"/f"}), ("wc -w f", {"/f"}), ("wc -c f", {"/f"}), ("wc -l", set()), ("wc f", {"/f"}), ("wc -x f", {"/-x"}),
    ("grep -i pat f", {"/f"}), ("grep -vc pat f", {"/f"}), ("grep -i -v pat f", {"/f"}), ("grep -i", set()), ("grep -x f", {"/f"}), ("grep -x pat f", {"/pat"}),
    ("grep pat f", {"/f"}), ("grep - f", {"/f"}), ("grep -ix f", {"/f"}),
    ("head -c 5 f", {"/f"}), ("head -c 5", set()), ("head -c", {"/-c"}), ("tail f", {"/f"}), ("tail -n 3 f", {"/f"}), ("tail -c 3 f", {"/f"}),
    ("tail -n 3", set()), ("tail -n", {"/-n"}),
    ("head -3 f", {"/f"}), ("tail -3 f", {"/f"}), ("head -3", set()), ("tail -12", set()), ("head -3x f", {"/-3x"}), ("head - f", {"/-"}), ("head -3 -n f", {"/-n"}), ("head -n -3 f", {"/f"}),
])
def test_the_policy_sees_the_file_a_flagged_command_opens(line, reads):
    assert set(P.line_effects(line).reads) == reads, line


@pytest.mark.parametrize("line", ["wc -l f", "grep -i foo f", "grep -vc foo f", "head -c 5 f", "tail f", "tail -n 3 f", "tail -c 3 f", "cat f | tail -n 2 | wc -l", "head -5 f", "tail -5 f", "tail -12"])      # -NUM too
def test_a_flagged_line_is_run_as_typed(line):
    assert interpret(line, {"wc", "grep", "head", "tail", "cat"}) == Intent("run", line, "native")


@pytest.mark.parametrize("line", ["wc -x f", "grep -x foo f", "tail -5x f", "head -5 f g", "tail -5 -n 3 f", "tail -n 3 f g", "wc -l f g", "tail over to the end of it"])
def test_other_flags_are_still_not_run_as_typed(line):
    assert interpret(line, {"wc", "grep", "head", "tail", "cat"}).kind == "ask"
