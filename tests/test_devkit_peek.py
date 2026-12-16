"""packs/devkit/peek.c, the tool that tmk's brain grew to read the one-line definition of an app, and that a second brain on another model reviewed inside:
it compiles with `tc` in the real kernel, and on the real engine it undoes the JSON escapes that read as text and leaves the rest as written, so no
control character is ever printed raw."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_tc import strip_echo

from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.shell import LiveShell

ROOT = Path(__file__).resolve().parents[1]
REAL = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

# What a file holds and what `peek FILE @` prints of it. A file cannot hold a byte below 32 but tab and newline (the kernel drops them, `put_files`
# refuses them), so the raw control byte a file can hold is DEL.
CASES = {
    "plain": (b"abc", "abc"),
    "ascii": (b"\\u0041\\u0041", "AA"),
    "letter": (b"\\u004a", "J"),
    "printable": (b"\\u0020\\u007e\\u0022", ' ~"'),
    "e_acute": (b"\\u0065\\u00e9", "e\\u00e9"),
    "surrogates": (b"\\ud83d\\ude00", "\\ud83d\\ude00"),
    "nul": (b"a\\u0000b", "a\\u0000b"),
    "escape": (b"\\u001b[2J", "\\u001b[2J"),
    "del_escape": (b"\\u007f", "\\u007f"),
    "cr_bs_ff": (b"\\r\\b\\f", "\\r\\b\\f"),
    "classic": (b'\\n\\t\\"\\\\\\/', '\n\t"\\/'),
    "backslash_n": (b"\\\\n", "\\n"),
    "trailing_backslash": (b"ab\\", "ab\\"),
    "cut_u00": (b"ab\\u00", "ab\\u00"),
    "cut_u001": (b"ab\\u001", "ab\\u001"),
    "bad_hex": (b"\\u00zz", "\\u00zz"),
    "raw_del": (b"a\x7fb", "a\\u007fb"),
    "raw_utf8": ("é".encode(), "é"),
}


def test_peek_compiles_and_the_pack_names_it(tmp_path):
    with LiveShell(state_dir=str(tmp_path / "s")) as sh:
        with sh.vfs.unscoped():
            sh.vfs.write_file("/tmp/peek.c", (ROOT / "packs/devkit/peek.c").read_bytes())
        assert strip_echo(sh.run("tc /tmp/peek.c -n peek -o /tmp/peek.tas")["stdout"]) == ""
    assert 'name = "peek"' in (ROOT / "packs/devkit/pack.toml").read_text()


@REAL
def test_peek_undoes_the_escapes_that_read_as_text_and_prints_no_raw_control_byte(tmp_path):
    with Runtime(str(tmp_path / "s")) as rt:
        assert rt.build("peek", (ROOT / "packs/devkit/peek.c").read_text(), "peek FILE TEXT")["ok"]
        rt.put_files({f"/{k}.txt": b"@" + data + b"#" for k, (data, _) in CASES.items()})
        for k, (_, want) in CASES.items():
            r = rt.run(f"peek /{k}.txt @")
            assert (k, r["text"], r["exit"]) == (k, f"@{want}#\n", 0)
            assert all(b >= 32 and b != 127 or b in (9, 10) for b in r["text"].encode()), k


@REAL
def test_peek_says_when_there_is_no_match_or_no_file_and_a_file_cannot_hold_a_control_byte(tmp_path):
    with Runtime(str(tmp_path / "s")) as rt:
        assert rt.build("peek", (ROOT / "packs/devkit/peek.c").read_text(), "peek FILE TEXT")["ok"]
        rt.put_files({"/a.txt": b"abc"})
        assert [(r["text"], r["exit"]) for r in (rt.run("peek /a.txt zzz"), rt.run("peek /none x"))] == [("peek: no match\n", 1), ("peek: no such file\n", 1)]
        with pytest.raises(ValueError):
            rt.put_files({"/ctl.txt": b"a\x01b"})
