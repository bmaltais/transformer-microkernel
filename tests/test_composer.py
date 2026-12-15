"""tmk/composer.py, what the prompts of both frontends do with a big paste (#41): pure, no terminal, no files. The page (desktop/overlay/prompt.ts) holds the
same numbers and the same token; the last tests read them out of it."""
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tmk import composer as C

APP = (Path(__file__).parent.parent / "desktop" / "overlay" / "prompt.ts").read_text()


def test_line_ends_become_one_kind():
    assert C.newlines("a\r\nb\rc\nd\r\n\r\ne") == "a\nb\nc\nd\n\ne" and C.newlines("one line") == "one line"


@pytest.mark.parametrize(("text", "big"), [
    ("one", False), ("\n".join("x" * 5 for _ in range(8)), False), ("\n".join("x" * 5 for _ in range(9)), True),
    ("y" * C.FOLD_AT_CHARS, False), ("y" * (C.FOLD_AT_CHARS + 1), True), ("", False), ("\n" * 7, False), ("\n" * 8, True),
])
def test_a_text_is_big_over_eight_lines_or_two_thousand_characters(text, big):
    assert C.is_big(text) is big


def test_a_token_names_its_lines_or_its_characters_and_numbers_are_not_used_twice():
    p = C.Pastes()
    assert p.add_text("a\nb\nc") == "[Pasted text #1 +2 lines]"
    assert p.add_text("a\nb") == "[Pasted text #2 +1 line]"
    assert p.add_text("x" * 2500) == "[Pasted text #3 2500 characters]"
    assert p.add_image("/tmp/a.png") == "[Image #4]"


def test_numbers_start_above_every_token_an_older_session_left_in_the_history():
    p = C.Pastes(["ls", "see [Pasted text #7 +30 lines] and [Image #2]"])
    assert p.add_text("a\nb") == "[Pasted text #8 +1 line]"
    assert not list(p.tokens("[Pasted text #7 +30 lines]")), "the old token stands for nothing here"


def test_expand_puts_the_whole_text_in_the_place_of_each_token_in_one_pass():
    p = C.Pastes()
    one, two = p.add_text("first\nlog"), p.add_text(f"has {'[Pasted text #1 +1 line]'} inside\nand more")
    assert p.expand(f"a {one} b {two} c") == "a first\nlog b has [Pasted text #1 +1 line] inside\nand more c", "what a pasted text holds is not read as a token again"
    assert p.expand("[Pasted text #9 +3 lines]") == "[Pasted text #9 +3 lines]", "an unknown token is just text"
    assert p.used(f"{two}{one}{two}", "text") == [2, 1]


def test_a_picture_token_is_not_expanded_as_text():
    p = C.Pastes()
    img = p.add_image("/x/a.png")
    assert p.expand(f"look {img}") == f"look {img}" and p.used(f"look {img}", "image") == [1]


def test_the_limits_of_the_page_are_the_limits_of_the_composer():
    got = {k: int(v.replace("_", "")) for k, v in re.findall(r"\b(MAX_TEXT|FOLD_AT_LINES|FOLD_AT_CHARS) = ([\d_]+)", APP)}
    assert got == {"MAX_TEXT": C.MAX_TEXT, "FOLD_AT_LINES": C.FOLD_AT_LINES, "FOLD_AT_CHARS": C.FOLD_AT_CHARS}


def test_the_most_the_page_attaches_is_what_the_composer_and_the_web_servers_body_cap_allow():
    from tmk import webui
    settings = (Path(__file__).parent.parent / "desktop" / "overlay" / "settings.ts").read_text()
    assert math.prod(int(n) for n in re.search(r"ATTACH_BYTES = ([\d* ]+);", settings)[1].split("*")) == C.MAX_ATTACH_TOTAL
    assert webui.MAX_BODY >= (C.MAX_ATTACH_TOTAL + 2) // 3 * 4 + C.MAX_TEXT * 6      # the files in base64, and the longest line with every character escaped


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_token_of_the_page_reads_what_the_composer_writes_and_nothing_else():
    regex = re.search(r"const TOKEN = (/.*/g);", APP)[1]
    p = C.Pastes()
    made = [p.add_text("a\nb"), p.add_text("a\nb\nc"), p.add_text("x" * 2500), p.add_text("a\n" * 40)]
    wrong = ["[Pasted text #1]", "[Pasted text #x +2 lines]", "[Pasted text #1 +2 line s]", "[pasted text #1 +2 lines]", "[Image #1]", "[Pasted text #1 +2 lines"]
    script = (f"const t = {regex}; const m = (s) => [...s.matchAll(t)].map((x) => +x[1]);"
              f"console.log(JSON.stringify([{json.dumps(made)}.map(m), {json.dumps(wrong)}.map(m)]))")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout
    ours, theirs = json.loads(out)
    assert ours == [[n] for n in (1, 2, 3, 4)] and theirs == [[]] * len(wrong)


def test_the_numbers_of_a_session_start_above_the_history_but_never_at_an_absurd_one():
    assert C.Pastes(["see [Image #7]", "[Pasted text #999999999 +1 line]", "[Image #" + "9" * 5000 + "]"]).last == 7
