"""The `json` builtin (kernel/builtins/json.c): FILE PATH... prints one line for each PATH out of a JSON file, in one pass over text that was
checked first. The kernel runs here as the original wasm in wasmtime with a TinyHost behind the files (tests/vfs_host.py), so a test puts a
file of any size where it wants it and reads each line's output and exit status; one case runs it on the real engine for time."""
import json as pyjson
import os
import struct
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_vfs_kernel import reference_host
from vfs_host import HostShell, TinyHost

from tmk.kernel import (
    KERNEL_BIN,
    KERNEL_WASM,
    ksyms_path,
    session_input,
    wasmtime_stdout,
)
from tmk.runner import ENGINE
from tmk.shell import strip_echo

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_WASM) and os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def _status_at():
    with open(ksyms_path()) as f:
        return pyjson.load(f)["data"]["exit_status"][0]


def run(lines, files=None):
    """[(output, exit status)] for each typed line, the echo of the line cut off. `files`: {path: bytes} the host holds."""
    host = TinyHost()
    for path, data in (files or {}).items():
        host.put(path, data)
    serve, at, seen = reference_host(host), _status_at(), []

    def hook(mem, byte):
        if byte == 5:
            seen.append(struct.unpack("<i", bytes(mem[at:at + 4]))[0])
        serve(mem, byte)

    out = wasmtime_stdout("", input_stream=session_input(lines), host=hook)
    res, k, cur = [], 0, []
    for ch in out:                       # the status of a line is read at the first wait (byte 5) after its record separator (0x1e)
        if ch == "\x05":
            k += 1
        elif ch == "\x1e":
            res.append(["".join(cur), k])
            cur = []
        elif ch != "\x06":
            cur.append(ch)
    assert len(res) == len(lines)
    return [(o.split("\n", 1)[1] if o.startswith("$ ") else o, seen[k]) for o, k in res]


def js(doc, *paths, stdin=False):
    """What `json` prints for the paths over the document (bytes or str), and its status."""
    data = doc if isinstance(doc, bytes) else doc.encode()
    args = " ".join(paths)
    if stdin:
        return run([f"cat /d.json | json - {args}"], {"/d.json": data})[0]
    return run([f"json /d.json {args}"], {"/d.json": data})[0]


DOC = '{"a": {"b": [10, 20, {"c": "deep"}], "d": null}, "t": true, "f": false, "s": "x", "n": -1.5e+3, "e": [], "o": {}}'


def test_a_path_walks_objects_and_arrays_and_prints_each_value():
    assert js(DOC, "a.b.1", "a.b.2.c", "a.d", "t", "f", "n", "s") == ("20\ndeep\nnull\ntrue\nfalse\n-1.5e+3\nx\n", 0)
    assert js(DOC, "e", "o") == ("[]\n{}\n", 0)


def test_dot_is_the_whole_value_and_blanks_outside_strings_go():
    assert js(' {\n "k" : [ 1 , 2 ,\t{ "x" : "a b" } ] }\n', ".", "k") == ('{"k":[1,2,{"x":"a b"}]}\n[1,2,{"x":"a b"}]\n', 0)
    assert js("  42  ", ".") == ("42\n", 0)
    assert js('"top"', ".") == ("top\n", 0)
    assert js("null", ".") == ("null\n", 0)


def test_a_missing_path_prints_an_empty_line_and_the_status_is_1_the_others_still_print():
    assert js(DOC, "a.b.1", "a.z", "a.b.7", "t.x", "s.0", "a.b.x", "a.b.1") == ("20\n\n\n\n\n\n20\n", 1)
    assert js("[]", "0") == ("\n", 1)
    assert js("[1,2]", ".", "2", "00001", "01", "1000000", "0", "00") == ("[1,2]\n\n\n\n\n1\n\n", 1)    # no leading zero but 0 itself, and no index of over 6 digits


def test_an_array_takes_digits_only_and_an_object_takes_any_part_as_a_key():
    assert js('{"0": "zero", "1": "one", "2024": [5]}', "0", "2024.0", "2") == ("zero\n5\n\n", 1)
    assert js('[0, 1, 2]', "-1", "+1", "1a") == ("\n\n\n", 1)


def test_the_first_of_two_equal_keys_wins_and_a_key_is_compared_decoded():
    assert js('{"a": 1, "a": 2, "b\\u0063": 3, "d\\"": 4}', "a", "bc", "'d\"'") == ("1\n3\n4\n", 0)     # the path d" is single-quoted: a bare " would open a quote that never closes
    assert js('{"a": {"b": 1}}', "a.b.c", "a.b") == ("\n1\n", 1)                    # a key may not hold a dot: a.b is two parts


@pytest.mark.parametrize("src,want", [
    (r'"a\"b\\c\/d"', 'a"b\\c/d'),
    (r'"\u00e9\u20ac"', "\u00e9\u20ac"),
    (r'"\ud83d\ude00!"', "\U0001F600!"),                    # a surrogate pair is one 4-byte character
    (r'"\ud83dx"', "\ufffdx"),                              # a lone high surrogate, then a lone low one: U+FFFD each
    (r'"\ude00"', "\ufffd"),
    (r'"\ud83d\u0041"', "\ufffdA"),                          # a high surrogate before an escape that is no low one
    (r'"\u0041\u00E9"', "A\u00e9"),                          # hex digits in either case
    ('"caf\u00e9 \U0001F600"', "caf\u00e9 \U0001F600"),    # UTF-8 as it comes
])
def test_a_string_prints_decoded_to_utf8(src, want):
    out, st = js(src, ".")
    assert st == 0 and out.encode("latin-1") == (want + "\n").encode()     # wasmtime's output is bytes read as latin-1


def test_every_control_byte_prints_as_a_space_in_a_string_and_in_a_container():
    assert js(r'"a\nb\tc\rd\be\ff\u0000g\u001fh\u007fi"', ".") == ("a b c d e f g h i\n", 0)
    assert js('"a\tb"', ".") == ("a b\n", 0)                                         # a raw tab in a string
    assert js('{"k": "a\\nb\tc"}', ".", "k") == ('{"k":"a\\nb c"}\na b c\n', 0)       # the container keeps the escape as written, a raw tab is a space
    raw = js(b'"a\nb"', ".")                                                          # a raw newline inside a string
    assert raw == ("a b\n", 0)


def test_numbers_print_as_written():
    nums = ["0", "-0", "7", "-12", "3.25", "1e5", "1E+5", "-2.5e-10", "0.0", "123456789012345678901234567890"]
    for n in nums:
        assert js(f"[{n}]", "0") == (n + "\n", 0), n
    assert js("[1.50, 2e0]", ".") == ("[1.50,2e0]\n", 0)


def test_an_object_or_array_prints_as_compact_json_with_strings_as_written():
    doc = '{"a" : [ 1, {"b" :"c d" } , "e\\u00e9\\"f" ], "g": { "h" : [ ] , "i": { } } }'
    assert js(doc, "a", "g", "g.i") == ('[1,{"b":"c d"},"e\\u00e9\\"f"]\n{"h":[],"i":{}}\n{}\n', 0)


def test_nesting_of_64_is_read_and_65_is_refused():
    ok = "[" * 64 + "1" + "]" * 64
    assert js(ok, ".")[1] == 0
    assert js(ok, ".")[0] == ok + "\n"
    assert js("[" * 65 + "]" * 65, ".") == ("json: bad JSON at byte 64\n", 2)
    assert js("[" * 65 + "1" + "]" * 65, "0")[1] == 2
    assert js('{"a":' * 65 + "1" + "}" * 65, ".")[1] == 2
    assert js('[[[[]]]]' * 8, ".")[1] == 2                                       # two values in a row


@pytest.mark.parametrize("doc,at", [
    ("", 0), ("   ", 3), ("{", 1), ("[1,", 3), ("[1,]", 3), ("{,}", 1), ('{"a"}', 4), ('{"a":}', 5), ('{"a":1,}', 7), ('{1:2}', 1),
    ("[1 2]", 3), ("[1}", 2), ("{]", 1), ("1 2", 2), ("true false", 5), ("tru", 3), ("trux", 3), ("nul", 3), ("nulll", 4),
    ("01", 1), ("-", 1), ("-a", 1), ("1.", 2), (".5", 0), ("1e", 2), ("1e+", 3), ("+1", 0), ("0x1", 1),
    ('"abc', 4), ('"a\\', 3), ('"a\\x"', 3), ('"\\u12g4"', 5), ('"\\u12"', 5), ("'a'", 0), ("]", 0), ("[1]]", 3), ("[1] x", 4),
    ("[1,\n2,\n,3]", 7), ("\ufeff1", 0), ('{"a":1 "b":2}', 7), ("{\"a\":1}}", 7),
])
def test_bad_json_says_the_byte_where_it_stops_and_status_2(doc, at):
    data = doc.encode()
    out, st = js(data, ".")
    assert (out, st) == (f"json: bad JSON at byte {at}\n", 2), doc


def test_bad_json_after_the_wanted_value_is_still_refused_and_nothing_prints():
    assert js('{"a": 1, "b": ?}', "a") == ("json: bad JSON at byte 14\n", 2)


def test_a_nul_byte_is_refused_not_taken_for_the_end():
    # a file can hold NUL only from the host: the check must not stop at it
    assert js(b'[1]\x00[2]', ".") == ("json: bad JSON at byte 3\n", 2)
    assert js(b'"a\x00b"', ".") == ("json: bad JSON at byte 2\n", 2)


def test_input_up_to_131071_bytes_is_read_and_131072_or_more_is_refused():
    """the limit of `slurp`, which json shares with wc, tr and the others that read a whole file"""
    n = 131071
    assert js(b" " * (n - 1) + b"1", ".") == ("1\n", 0)
    assert js(b"[" + b" " * (n - 3) + b"7]", "0") == ("7\n", 0)
    assert js(b" " * n + b"1", ".") == ("json: /d.json: too big (limit 131071 bytes)\n", 2)
    assert js(b" " * (n - 1) + b"1", ".", stdin=True) == ("1\n", 0)


def test_8_paths_are_the_most_and_a_path_is_200_bytes_and_32_parts_at_most():
    assert js("[0,1,2,3,4,5,6,7,8]", *map(str, range(8))) == ("0\n1\n2\n3\n4\n5\n6\n7\n", 0)
    out, st = js("[0]", *["0"] * 9)
    assert st == 2 and out.startswith("json: usage")
    deep = "".join('{"a":' for _ in range(32)) + "9" + "}" * 32
    assert js(deep, ".".join(["a"] * 32)) == ("9\n", 0)
    assert js(deep, ".".join(["a"] * 33))[1] == 2
    key = "k" * 200
    assert js(f'{{"{key}": 5}}', key) == ("5\n", 0)
    out, st = js(f'{{"{key}": 5}}', key + "k")
    assert st == 2 and "usage" in out
    assert js(f'{{"{"k" * 300}": 5}}', "k" * 200) == ("\n", 1)                       # a longer key never matches, and costs no overflow
    long_parts = ".".join(["ab"] * 66)                                                # 197 bytes but 66 parts
    assert js("{}", long_parts)[1] == 2
    assert js("{}", ".".join(["a"] * 100))[1] == 2


@pytest.mark.parametrize("path", ["..", ".a", "a.", "a..b", "a.b."])
def test_an_empty_part_is_refused_before_the_file_is_read(path):
    out, st = run([f"json /missing.json {path}"])[0]
    assert st == 2 and out.startswith("json: ") and "usage" in out and "no such file" not in out


def test_usage_and_a_missing_file_are_status_2():
    assert run(["json", "json /d.json", "json /nope.json ."], {"/d.json": b"1"}) == [
        ("json: usage: FILE PATH...\n", 2), ("json: usage: FILE PATH...\n", 2), ("json: /nope.json: no such file\n", 2)]


def test_dash_reads_standard_input_from_a_pipe_or_a_redirect():
    assert js(DOC, "a.b.2.c", "t", stdin=True) == ("deep\ntrue\n", 0)
    assert run(["json - n < /d.json"], {"/d.json": DOC.encode()})[0] == ("-1.5e+3\n", 0)
    assert run(['echo "[1, 2]" | json - 1 0'])[0] == ("2\n1\n", 0)
    assert run(['echo "[1," | json - 0'])[0] == ("json: bad JSON at byte 4\n", 2)


def test_a_path_must_not_be_taken_for_the_file():
    assert run(["json /d.json /d.json"], {"/d.json": b"[1]"})[0][1] == 1


def test_paths_that_share_a_prefix_or_end_inside_each_other_are_all_answered_in_the_order_given():
    doc = '{"a": {"b": 1, "c": [1, 2, {"d": "x"}]}, "e": 2}'
    assert js(doc, "a.c.2.d", "a.b", "e", "a", "a.c.1", "a.c.2", "a.b", ".") == (
        'x\n1\n2\n{"b":1,"c":[1,2,{"d":"x"}]}\n2\n{"d":"x"}\n1\n{"a":{"b":1,"c":[1,2,{"d":"x"}]},"e":2}\n', 0)
    assert js("[[1], [2], [3]]", "2.0", "0.0", "1.0", "1.1") == ("3\n1\n2\n\n", 1)           # found out of order, printed in order


def test_the_first_of_equal_keys_decides_even_when_the_next_one_goes_deeper():
    assert js('{"a": {"x": 1}, "a": {"b": 2}}', "a.b", "a.x") == ("\n1\n", 1)


def test_a_key_must_match_whole_and_a_dot_in_a_key_is_not_a_separator():
    assert js('{"ab": 1, "a": 2, "abc": 3}', "a", "ab", "abc", "abcd", "b") == ("2\n1\n3\n\n\n", 1)
    assert js('{"a.b": 1, "a": {"b": 2}}', "a.b") == ("2\n", 0)
    assert js('{"a.b": 1}', "a.b", "a") == ("\n\n", 1)


def test_a_key_with_escapes_is_matched_decoded_inside_a_container_on_the_way():
    assert js('{"a\\u0062": {"\\u0063": 1}, "d": 2}', "ab.c", "d") == ("1\n2\n", 0)
    assert js('{"' + "\\u0061" * 300 + '": {"x": 1}}', "a.x", "x") == ("\n\n", 1)             # an escaped key longer than a path can be
    assert js('{"k": 1}', "k", "k", "k") == ("1\n1\n1\n", 0)


def test_the_root_may_be_a_scalar_and_a_path_into_it_is_missing():
    assert js("5", ".", "a", "0") == ("5\n\n\n", 1)


def _doc20k():
    """About 20 KB of compact JSON as an API gives it: a list of records, then the part the paths are after"""
    rows = [{"id": i, "name": f"item {i}", "tags": ["a", "b"], "v": i * 1.5, "ok": True, "n": None} for i in range(275)]
    doc = {"rows": rows, "meta": {"count": 275, "next": None, "ok": True}, "title": "t\u00e9st \U0001F600"}
    return pyjson.dumps(doc, separators=(",", ":"), ensure_ascii=True).encode()


PATHS8 = ["meta.count", "meta.next", "meta.ok", "title", "rows.0.name", "rows.80.tags.1", "rows.274.v", "rows.274.name"]
WANT8 = "275\nnull\ntrue\nt\u00e9st \U0001F600\nitem 0\nb\n411.0\nitem 274\n"


def test_the_8_paths_of_a_20_kb_document_are_the_same_in_wasmtime():
    data = _doc20k()
    assert 18_000 < len(data) < 22_000
    out, st = js(data, *PATHS8)
    assert st == 0 and out.encode("latin-1").decode("utf-8") == WANT8


def test_20_kb_with_8_paths_costs_under_3_6_million_tokens_on_the_cpu_engine():
    """The real engine (CPU lane) behind a TinyHost. Tokens are the deterministic cost: 3.36M took 67-77 ms warm on the dev machine (100 ms is the goal,
    at about 40M tokens a second), so the limit is a regression of 7 %. The wall time is printed."""
    data = _doc20k()
    host = TinyHost()
    host.put("/d.json", data)
    sh = HostShell(host, extra_args=("--device", "cpu")).turn_on()
    line = "json /d.json " + " ".join(PATHS8)
    runs = []
    for _ in range(3):                                   # the first is cold: the host walks the file, the caches fill
        t = time.perf_counter()
        r = sh.run(line)
        runs.append((r["generated_tokens"], round(time.perf_counter() - t, 4)))
        assert strip_echo(r["stdout"]) == WANT8
    sh.close()
    print("json", len(data), "bytes, 8 paths: (tokens, seconds) per run", runs)
    assert max(tokens for tokens, _ in runs) < 3_600_000, runs


def test_json_leaves_the_compiler_what_it_needs():
    """json works in the tc output buffer: a compile after it is the one before it, byte for byte"""
    src = ['echo "int f(int a) { int s = 0; while (a > 0) { s += a; a--; } return s; }" > /p.c', "echo \"int p() { puti(f(9)); return 0; }\" >> /p.c"]
    one = ["tc /p.c -n p -o /p.s", "cat /p.s"]
    got = run([*src, *one, "json /d.json k a.b", *one], {"/d.json": b'{"k": 1, "a": {"b": [1, 2]}}'})
    assert got[2] == got[5] == ("", 0) and got[3] == got[6] and ".func" in got[3][0]
    assert got[4] == ("1\n[1,2]\n", 0)


def test_a_raw_control_byte_in_a_key_of_a_container_on_the_way_is_a_space_like_an_escaped_one():
    assert js('{"a\tb": 1, "c": 2}', "c", "a") == ("2\n\n", 1)
