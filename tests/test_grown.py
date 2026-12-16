"""tmk/grown.py (#32): the pure name logic of removing, renaming and replacing grown commands, the Tiny C source of a renamed tool, the command
words of a UI callback, and the actions that ask for them. No engine."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk import grown as G
from tmk.actions import ActionError, parse_reply
from tmk.dialect import kernel_parse
from tmk.kernel import shell_segments
from tmk.tas import parse_frame, rename_frame
from tmk.ui_schema import rewrite_runs, run_templates

BASE = frozenset({"ls", "cat", "help", "post"})


def frame(name):
    """A one-instruction frame (a return) with its real checksum: it parses."""
    a = b = 0
    for x in (0x0F, 0, 0, 0, 0):
        a = (a + x) & 0xFFFFFFFF
        b = (b + a) & 0xFFFFFFFF
    return f"TMKS1 {name} 1 0\n0f 00000000\nEND {a} {b}\n"


def tool(name, source=None, **extra):
    return {"kind": "tas", "name": name, "frame": frame(name), "source": source if source is not None else f"int {name}() {{ return 0; }}", **extra}


def names(entries):
    return [e.get("name") or e.get("path") for e in entries]


# ---- the source of a renamed tool ---------------------------------------------------------------------------------------------
def test_the_function_named_like_the_tool_becomes_main():
    src = 'int lines(int argc, char **argv) {\n  puts("hi");\n  return 0;\n}\n'
    assert G.renamed_source(src, "lines", "cnt") == src.replace("int lines(", "int main(")


def test_a_main_only_source_stays_as_it_is_and_a_local_variable_called_like_the_tool_is_not_a_function():
    src = "int main() { int lines = 0; lines++; return lines; }"
    assert G.renamed_source(src, "lines", "cnt") == src
    src = "int helper() { return 1; }\nint main() { int cnt = helper(); return cnt; }"   # a variable called like the NEW name is no function either
    assert G.renamed_source(src, "lines", "cnt") == src


def test_a_source_with_the_tool_function_and_main_gives_main_a_fresh_name():
    src = "int lines() { return 1; }\nint main() { return lines(); }"
    assert G.renamed_source(src, "lines", "cnt") == "int main() { return 1; }\nint main_() { return main(); }"


def test_a_helper_called_like_the_new_name_is_renamed_because_tc_would_start_it():
    src = "int cnt(int x) { return x + 1; }\nint lines() { return cnt(1); }"
    assert G.renamed_source(src, "lines", "cnt") == "int cnt_(int x) { return x + 1; }\nint main() { return cnt_(1); }"
    src = "int cnt(int x) { return x; }\nint main() { return cnt(2); }"                 # no tool function: only the helper changes
    assert G.renamed_source(src, "lines", "cnt") == "int cnt_(int x) { return x; }\nint main() { return cnt_(2); }"


def test_only_identifiers_change_never_a_string_a_char_or_a_comment():
    src = 'int lines() {\n  puts("lines"); // lines\n  /* lines\n lines */ putc(\'l\'); print("a\\"lines");\n  return 0;\n}\n'
    out = G.renamed_source(src, "lines", "cnt")
    assert out == src.replace("int lines()", "int main()")
    assert 'puts("lines"); // lines' in out and "/* lines\n lines */" in out and 'print("a\\"lines")' in out


def test_recursion_follows_and_a_fresh_name_is_not_one_that_is_taken():
    src = "int fact(int n) { return n < 2 ? 1 : n * fact(n - 1); }"
    assert G.renamed_source(src, "fact", "f") == "int main(int n) { return n < 2 ? 1 : n * main(n - 1); }"
    src = "int lines() { return 0; }\nint main() { return main_(); }\nint main_() { return 1; }"       # main_ is taken: main__
    assert G.renamed_source(src, "lines", "cnt") == "int main() { return 0; }\nint main__() { return main_(); }\nint main_() { return 1; }"


def test_a_tool_named_like_a_keyword_or_runtime_function_still_renames_cleanly():
    out = G.renamed_source("int lines() { return 1; }", "lines", "while")
    assert out == "int main() { return 1; }"
    assert G.renamed_source("int puts2() { return 1; }", "puts2", "read") == "int main() { return 1; }"


def test_a_frame_is_renamed_by_its_header_only():
    f = frame("a")
    r = rename_frame(f, "bee")
    assert r == f.replace("TMKS1 a ", "TMKS1 bee ") and parse_frame(r)["name"] == "bee"
    with pytest.raises(ValueError):
        rename_frame("nope", "x")


# ---- plan ---------------------------------------------------------------------------------------------------------------------
def test_remove_drops_every_entry_of_the_name_and_only_a_grown_tool_can_be_removed():
    wfs = {"kind": "wfs", "path": "/f", "data": "x"}
    cur = [tool("a"), wfs, tool("b"), tool("a")]                   # `a` twice: the second would come alive if only the first went
    new, why = G.plan(cur, [("remove", "a")], BASE)
    assert why == "" and names(new) == ["/f", "b"]
    assert cur[0]["name"] == "a" and len(cur) == 4                  # the input is not touched
    new, why = G.plan(cur, [("remove", "zz")], BASE)
    assert new is None and "not a grown command" in why
    new, why = G.plan(cur, [("remove", "/f")], BASE)                # a persisted file is no tool
    assert new is None and "not a grown command" in why


def test_rename_changes_the_frame_the_name_and_the_source_in_place_and_drops_the_dead_repeats():
    cur = [tool("a", "int a() { return 1; }"), tool("b"), tool("a", "int a() { return 2; }")]
    new, why = G.plan(cur, [("rename", "a", "c")], BASE)
    assert why == "" and names(new) == ["c", "b"]
    assert new[0]["source"] == "int main() { return 1; }" and parse_frame(new[0]["frame"])["name"] == "c"
    assert new[0]["kind"] == "tas"


def test_delete_then_rename_into_the_freed_name_and_rename_chains_and_a_swap_through_a_third():
    cur = [tool("htop"), tool("htop2")]
    new, why = G.plan(cur, [("remove", "htop"), ("rename", "htop2", "htop")], BASE)
    assert why == "" and names(new) == ["htop"] and parse_frame(new[0]["frame"])["name"] == "htop"
    new, why = G.plan(cur, [("rename", "htop2", "htop")], BASE)     # taken, with the way out in the message
    assert new is None and "taken" in why and "remove htop first" in why
    new, why = G.plan([tool("a")], [("rename", "a", "b"), ("rename", "b", "c")], BASE)
    assert why == "" and names(new) == ["c"]
    new, why = G.plan([tool("a", "int a() { return 1; }"), tool("b", "int b() { return 2; }")],
                      [("rename", "a", "t"), ("rename", "b", "a"), ("rename", "t", "b")], BASE)
    assert why == "" and names(new) == ["b", "a"] and [parse_frame(e["frame"])["name"] for e in new] == ["b", "a"]
    assert new[0]["source"] == "int main() { return 1; }" and new[1]["source"] == "int main() { return 2; }" 


def test_f5_6_a_tool_renamed_into_a_freed_name_without_a_usage_is_described_by_its_name_not_by_the_usage_of_the_tool_that_had_it():
    """`[remove aa, rename nou aa]`: the manifest takes a usage from the old description when the journal has none, and it is looked up by name."""
    from tmk import manifest as MF
    from tmk.userfs import tool_capabilities
    old = MF.Manifest("s", tool_capabilities([tool("aa", usage="aa -x FILE"), tool("nou")], None), 1, (MF.Entry(1, "now", "user", "built"),), "x")
    assert {c.name: c.example for c in old.capabilities} == {"aa": "aa -x FILE", "nou": "nou"}
    cur = [tool("aa", usage="aa -x FILE"), tool("nou"), tool("kept", usage="kept FILE")]
    new, why = G.plan(cur, [("remove", "aa"), ("rename", "nou", "aa")], BASE)
    assert why == "" and {c.name: c.example for c in tool_capabilities(new, old)} == {"aa": "aa", "kept": "kept FILE"}
    new, why = G.plan([tool("nou", usage="nou FILE")], [("rename", "nou", "aa")], BASE)           # a usage that it has still follows the name
    assert why == "" and new[0]["usage"] == "aa FILE"


def test_a_rename_is_marked_so_that_it_wins_over_a_src_file_and_so_does_an_entry_with_a_source():
    typed = {"kind": "tas", "name": "a", "frame": frame("a")}            # a typed `tas`: no source, nothing marks it
    assert not G.owns_name(typed) and G.owns_name(tool("a")) and not G.owns_name({"kind": "wfs", "path": "/f", "source": "x"})
    new, _ = G.plan([typed], [("rename", "a", "b")], BASE)
    assert new[0]["renamed"] is True and G.owns_name(new[0])
    new, _ = G.plan([typed], [("build", "a", "S")], BASE)
    assert "renamed" not in new[0] and G.owns_name(new[0])


def test_only_the_definitions_and_prototypes_of_a_source_are_functions_not_a_call_in_a_global_initialiser():
    src = 'int n = strlen("abc");\nchar *s = "x";\nint one(int a);\nint *two(char **v) { return n; }\nvoid three() { four(); }\nint arr[2] = {f(1), 2};'
    assert G._functions(G._tokens(src)) == {"one", "two", "three"}
    src = 'int n = strlen("abc");\nint main() { return n; }'     # `strlen` is the runtime's, not a function of the file: nothing to rename
    assert G.renamed_source(src, "strlen", "x") == src


def test_a_remove_of_an_entry_that_a_later_base_rom_has_the_name_of_is_allowed_and_a_rename_or_build_of_it_is_not():
    later = BASE | {"cat2"}
    cur = [tool("cat2"), tool("a")]
    new, why = G.plan(cur, [("remove", "cat2")], later)
    assert why == "" and names(new) == ["a"]                           # only the entry goes; the base command stays
    assert G.plan(cur, [("rename", "cat2", "x")], later)[0] is None and G.plan(cur, [("build", "cat2", "S")], later)[0] is None
    assert G.plan(cur, [("remove", "ls")], later)[0] is None            # no entry: a base name stays refused
    assert G.plan(cur, [("remove", "cat2"), ("remove", "cat2")], later)[0] is None


def test_rename_to_itself_and_to_a_bad_name_are_refused():
    cur = [tool("a")]
    assert "itself" in G.plan(cur, [("rename", "a", "a")], BASE)[1]
    for bad in ("Has Space", "1x", "x" * 13, "A", ""):
        new, why = G.plan(cur, [("rename", "a", bad)], BASE)
        assert new is None and "not a tool name" in why, bad
    assert "not a tool name" in G.plan(cur, [("build", "Bad", "int main() { return 0; }")], BASE)[1]


def test_build_of_a_new_name_appends_without_a_frame_and_of_a_grown_name_replaces_in_place_and_keeps_no_tag():
    cur = [tool("a"), tool("b", pack="p"), tool("c", generation=3, extra=1), tool("a")]
    cur.pop(1)                                                      # no pack tool here: the next test is about those
    new, why = G.plan(cur, [("build", "n", "SRC")], BASE)
    assert why == "" and names(new) == ["a", "c", "a", "n"] and new[-1] == {"kind": "tas", "name": "n", "source": "SRC"}
    new, why = G.plan(cur, [("build", "c", "NEW")], BASE)
    assert why == "" and names(new) == ["a", "c", "a"] and new[1] == {"kind": "tas", "name": "c", "source": "NEW"}
    new, why = G.plan(cur, [("build", "a", "NEW")], BASE)           # in place, the repeat dropped
    assert names(new) == ["a", "c"] and "frame" not in new[0]


def test_a_build_that_a_later_edit_renames_or_removes_is_one_entry_under_the_final_name():
    new, _ = G.plan([], [("build", "a", "int a() { return 1; }"), ("rename", "a", "b")], BASE)
    assert names(new) == ["b"] and "frame" not in new[0] and new[0]["source"] == "int main() { return 1; }"
    new, _ = G.plan([], [("build", "a", "SRC"), ("remove", "a")], BASE)
    assert new == []
    new, _ = G.plan([tool("a")], [("remove", "a"), ("build", "a", "SRC")], BASE)
    assert names(new) == ["a"] and "frame" not in new[0]


def test_base_and_reserved_names_are_refused_in_every_position():
    cur = [tool("a")]
    for edit in (("remove", "ls"), ("remove", "post"), ("rename", "ls", "x"), ("rename", "a", "ls"), ("rename", "a", "post"),
                 ("build", "ls", "S"), ("build", "post", "S")):
        new, why = G.plan(cur, [("rename", "a", "b"), edit], BASE)       # a later edit too
        assert new is None and "base command or a reserved name" in why, edit
        assert G.plan(cur, [edit], BASE)[0] is None


def test_a_tool_of_a_pack_can_be_removed_but_not_renamed_or_replaced_and_a_text_entry_can_be_removed_or_replaced():
    cur = [tool("pseudo", pack="pseudo"), {"kind": "text", "name": "old", "text": "x"}]
    assert "pack" in G.plan(cur, [("rename", "pseudo", "p")], BASE)[1]
    assert "pack" in G.plan(cur, [("build", "pseudo", "S")], BASE)[1]
    assert names(G.plan(cur, [("remove", "pseudo")], BASE)[0]) == ["old"]
    assert "without a frame" in G.plan(cur, [("rename", "old", "o")], BASE)[1]
    assert names(G.plan(cur, [("remove", "old")], BASE)[0]) == ["pseudo"]
    new, _ = G.plan(cur, [("build", "old", "S")], BASE)
    assert [e["kind"] for e in new] == ["tas", "tas"] and new[1]["source"] == "S"


def test_a_tool_of_a_pack_of_tmks_own_repo_is_replaced_by_a_build_of_the_same_name_with_none_of_its_tags_and_one_of_an_outside_pack_is_not():
    cur = [tool("peek", pack="devkit", shipped=True, usage="peek FILE TEXT"), tool("roll", pack="words", web=True), tool("both", pack="x", shipped=True, web=True)]
    new, why = G.plan(cur, [("build", "peek", "S", "peek FILE", None)], BASE)
    assert why == "" and (new[0]["name"], new[0]["source"]) == ("peek", "S") and {"pack", "shipped"}.isdisjoint(new[0]) and new[0]["usage"] == "peek FILE"
    assert "removed, not replaced" in G.plan(cur, [("build", "roll", "S")], BASE)[1] and "removed, not replaced" in G.plan(cur, [("build", "both", "S")], BASE)[1]
    assert "pack" in G.plan(cur, [("rename", "peek", "p")], BASE)[1]          # (renaming it stays refused)


def test_a_tool_without_a_stored_source_renames_by_its_frame_alone():
    e = {"kind": "tas", "name": "a", "frame": frame("a")}
    new, why = G.plan([e], [("rename", "a", "b")], BASE)
    assert why == "" and "source" not in new[0] and parse_frame(new[0]["frame"])["name"] == "b"


def test_a_failed_edit_refuses_the_whole_plan():
    cur = [tool("a"), tool("b")]
    new, why = G.plan(cur, [("remove", "a"), ("remove", "a")], BASE)
    assert new is None and "not a grown command" in why


# ---- command words of a callback ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line,out", [
    ("htop", "top"), ("htop -n 3", "top -n 3"), ("ls; htop", "ls; top"), ("ls | htop | wc", "ls | top | wc"), ("ls|htop", "ls|top"),
    ("echo htop", "echo htop"), ('echo "htop; htop"', 'echo "htop; htop"'), ("cat htop", "cat htop"), ("ls > htop; htop", "ls > htop; top"),
    ("ls # htop", "ls # htop"), ("htop;htop {name}", "top;top {name}"), ("{name}", "{name}"), ("htop2", "htop2"), ("", ""),
    ("ls\nhtop", "ls\ntop"), ('cat "htop" x', 'cat "htop" x'),
    ("< f htop", "< f top"), ("> out htop", "> out top"), ('"htop" -a', '"top" -a'), ("ls # x; htop", "ls # x; top"), ("ls # htop; htop", "ls # htop; top"),
    ("ls a#b; htop", "ls a#b; top"), ("ls && htop", "ls && top"), ("ls || htop", "ls || top"), ("ls # a && htop", "ls # a && htop"), ('"unterminated htop', '"unterminated htop'), ("ls &htop", "ls &htop"), ("&htop", "&top"),
])
def test_only_a_command_word_is_renamed(line, out):
    assert G.renamed_command(line, "htop", "top") == out


def test_the_rename_of_a_line_agrees_with_the_kernels_parse_of_every_generated_line():
    """The parse of the renamed line equals the renamed parse (kernel_parse is what calls() reads): redirects, quotes, comments, `&` and pipes."""
    import random

    parts = ["htop", "top", "ls", "-a", "f", "|", ";", "\n", "<", ">", ">>", "&", "&&", "#", '"', '"htop"', '"a b"', "x#y", "\\", " ", " ", "{n}"]
    rng = random.Random(32)
    for _ in range(3000):
        line = "".join(rng.choice(parts) + rng.choice(["", " ", " "]) for _ in range(rng.randint(1, 9)))
        out = G.renamed_command(line, "htop", "top")
        # every segment: the stages of the renamed segment are the stages of the segment with their command word renamed
        got = [kernel_parse(s) for s in shell_segments(out)]
        was = [kernel_parse(s) for s in shell_segments(line)]
        assert len(got) == len(was), line
        for g, w in zip(got, was):
            if w is None:
                assert g is None, (line, out)
                continue
            stages = [["top" if i == 0 and x == "htop" else x for i, x in enumerate(st)] for st in w[0]]
            assert g == (stages, w[1], w[2]), (line, out)


def test_a_payload_follows_a_rename_in_every_kind_of_callback_and_nothing_else_changes():
    payload = {"title": "htop", "blocks": [
        {"type": "button", "label": "htop", "on_click": {"run": "htop"}}, {"type": "button", "label": "x", "on_click": {"ask": "htop?"}},
        {"type": "table", "columns": ["n"], "rows": [["htop"]], "on_row": {"run": "htop {n}; cat {n}"}},
        {"type": "form", "fields": [{"name": "run"}], "submit": {"run": "ls | htop"}},
        {"type": "html", "html": "<b>htop</b>", "callbacks": {"go": {"run": "htop -a"}}}]}
    assert sorted(run_templates(payload)) == ["htop", "htop -a", "htop {n}; cat {n}", "ls | htop"]
    moved = rewrite_runs(payload, lambda t: G.renamed_command(t, "htop", "top"))
    assert sorted(run_templates(moved)) == ["ls | top", "top", "top -a", "top {n}; cat {n}"]
    assert moved["title"] == "htop" and moved["blocks"][1]["on_click"] == {"ask": "htop?"} and moved["blocks"][0]["label"] == "htop"
    assert payload["blocks"][0]["on_click"] == {"run": "htop"}        # a copy


# ---- the actions --------------------------------------------------------------------------------------------------------------
def test_remove_tool_and_rename_tool_are_validated():
    r = parse_reply('{"actions": [{"kind": "remove_tool", "name": "htop"}, {"kind": "rename_tool", "name": "htop2", "to": "htop"}]}')
    assert [(a.kind, a.args) for a in r.actions] == [("remove_tool", {"name": "htop"}), ("rename_tool", {"name": "htop2", "to": "htop"})]
    for bad in ('{"kind": "remove_tool"}', '{"kind": "remove_tool", "name": "has space"}', '{"kind": "remove_tool", "name": "../x"}',
                '{"kind": "rename_tool", "name": "a"}', '{"kind": "rename_tool", "name": "a", "to": "Bad Name"}',
                '{"kind": "rename_tool", "name": "a", "to": "x' + "y" * 12 + '"}', '{"kind": "rename_tool", "name": "", "to": "b"}'):
        with pytest.raises(ActionError):
            parse_reply('{"actions": [' + bad + "]}")


def test_an_entry_the_journal_holds_as_it_is_may_stay_whatever_its_name_and_a_new_one_is_checked():
    """Smaller 7: a typed `tas` tool called `2048` (not a name a build can have) must not block every other edit."""
    from types import SimpleNamespace

    from tmk.runtime import Runtime
    me = SimpleNamespace(commands=lambda: {"ls", "2048"}, tools=lambda: {"2048"})
    old = {"kind": "tas", "name": "2048", "frame": frame("2048")}
    new, why = Runtime._check_entries(me, [old, tool("a")], [old])
    assert why == "" and [e["name"] for e in new] == ["2048", "a"]
    odd = {"kind": "tas", "name": "3d", "frame": frame("3d")}
    assert "not a tool name" in Runtime._check_entries(me, [old, odd], [old])[1]       # a new one is still checked
    changed = {**old, "source": "x"}
    assert "not a tool name" in Runtime._check_entries(me, [changed], [old])[1]        # and one that was changed is not "as it is"


def test_a_name_is_matched_whole_in_a_plan_too_not_up_to_a_trailing_newline():
    cur = [tool("a")]
    assert G.plan(cur, [("build", "b\n", "S")], BASE)[0] is None
    assert G.plan(cur, [("rename", "a", "c\n")], BASE)[0] is None
    assert G.plan(cur, [("rename", "a", "c")], BASE)[0] is not None


def test_a_rename_keeps_every_key_of_the_entry_with_the_usage_under_the_new_name_and_a_replacement_keeps_none():
    cur = [tool("a", usage="a FILE", web=True, origin="o", future=[1]), tool("b", usage="b", origin="o")]
    new, _ = G.plan(cur, [("rename", "a", "c")], BASE)
    assert new[0]["usage"] == "c FILE" and new[0]["web"] is True and new[0]["origin"] == "o" and new[0]["future"] == [1] and new[0]["renamed"]
    new, _ = G.plan(cur, [("build", "b", "int b() { return 1; }", "b -x", {"web": True})], BASE)
    assert {k: v for k, v in new[1].items() if k != "frame"} == {"kind": "tas", "name": "b", "source": "int b() { return 1; }", "usage": "b -x", "web": True}
    new, _ = G.plan(cur, [("build", "b", "int b() { return 1; }")], BASE)
    assert set(new[1]) == {"kind", "name", "source"}         # the tool is no longer what the old entry said it was: no usage, no origin, no tag


def test_the_reason_of_the_description_names_each_edit_and_stays_within_a_changelog_line():
    cur = [tool("a"), tool("b"), tool("c")]
    edits = [("rename", "a", "d"), ("remove", "b"), ("build", "c", "S"), ("build", "e", "S")]
    assert G.reason(cur, edits) == "renamed the tool a to d; removed the tool b; replaced the tool c; built the tool e"
    assert len(G.reason(cur, [("remove", "x" * 12)] * 30)) <= 200
