"""Actions, UI payload schema and the document store: pure Python, no engine."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk.actions import MAX_ACTIONS, ActionError, parse_reply
from tmk.store import DirStore, check_path
from tmk.ui_schema import (
    UIError,
    callback_of,
    find_payload,
    resolve_callback,
    validate_payload,
)

GOOD = {"title": "T", "blocks": [
    {"type": "text", "text": "hi"},
    {"type": "table", "columns": ["a", "b"], "rows": [[1, "x"]], "on_row": {"run": "cat {a}"}},
    {"type": "chart", "kind": "bar", "labels": ["x", "y"], "series": [{"name": "s", "values": [1, 2.5]}]},
    {"type": "form", "fields": [{"name": "n", "type": "number"}, {"name": "c", "type": "select", "options": ["u"]}],
     "submit": {"ask": "do {n}"}},
    {"type": "button", "label": "Go", "on_click": {"run": "ls"}},
    {"type": "image", "src": "data:image/png;base64,AAAA"},
    {"type": "html", "html": "<b>x</b>", "callbacks": {"go": {"run": "pwd"}}}]}


def act(*actions, say=""):
    return json.dumps({"say": say, "actions": list(actions)})


def test_parse_reply_accepts_bare_fenced_and_prose_wrapped_json():
    body = act({"kind": "run", "cmd": "ls"}, say="ok")
    for text in (body, f"```json\n{body}\n```", f"Sure! {body} Hope that helps."):
        r = parse_reply(text)
        assert r.say == "ok" and r.actions[0].kind == "run" and r.actions[0].args == {"cmd": "ls"}


@pytest.mark.parametrize("text,why", [
    ("no json here", "no JSON object"),
    (act({"kind": "launch"}), "kind must be one of"),
    (act({"kind": "run"}), "non-empty string"),
    (act({"kind": "run", "cmd": "a\nb"}), "one line"),
    (act({"kind": "run", "cmd": "x" * 600}), "one line"),
    (act({"kind": "build", "name": "Bad-Name", "source": "int x() {}"}), "name must match"),
    (act({"kind": "build", "name": "post", "source": "int post() {}"}), "reserved"),
    (act({"kind": "build", "name": "ok", "source": "é"}), "ASCII"),
    (act({"kind": "build", "name": "ok", "source": "x" * 131072}), "at most"),
    (act({"kind": "ui", "payload": {"title": "", "blocks": []}}), "ui:"),
    (act({"kind": "persist", "path": "/a", "text": "x" * 70000}), "over"),
    (json.dumps({"say": 5}), "must be a string"),
    (act(*[{"kind": "run", "cmd": "ls"}] * (MAX_ACTIONS + 1)), "at most"),
])
def test_parse_reply_rejects_with_a_reason(text, why):
    with pytest.raises(ActionError, match=why):
        parse_reply(text)


def test_remember_action_takes_one_text():
    assert parse_reply(act({"kind": "remember", "text": "my editor is vim"})).actions[0].args == {"text": "my editor is vim"}
    for bad in ({"kind": "remember"}, {"kind": "remember", "text": "  "}, {"kind": "remember", "text": 5}):
        with pytest.raises(ActionError, match="non-empty string"):
            parse_reply(act(bad))


def test_run_action_strips_only_the_spaces_around_it():
    assert parse_reply(act({"kind": "run", "cmd": "  ls \n"})).actions[0].args["cmd"] == "ls"


def test_ui_payload_valid_and_each_rule():
    assert validate_payload(GOOD) is GOOD
    bad = [
        {"title": "T", "blocks": []},
        {"title": "T" * 81, "blocks": [{"type": "text", "text": "x"}]},
        {"title": "T", "blocks": [{"type": "marquee"}]},
        {"title": "T", "blocks": [{"type": "table", "columns": ["a"], "rows": [[1, 2]]}]},
        {"title": "T", "blocks": [{"type": "table", "columns": ["a"], "rows": [[[1]]]}]},
        {"title": "T", "blocks": [{"type": "table", "columns": ["a"], "rows": [], "on_row": {"sh": "ls"}}]},
        {"title": "T", "blocks": [{"type": "chart", "kind": "pie", "labels": [], "series": []}]},
        {"title": "T", "blocks": [{"type": "chart", "kind": "bar", "labels": ["x"], "series": [{"name": "s", "values": [True]}]}]},
        {"title": "T", "blocks": [{"type": "form", "fields": [{"name": "bad name!"}], "submit": {"run": "ls"}}]},
        {"title": "T", "blocks": [{"type": "form", "fields": [{"name": "s", "type": "select"}], "submit": {"run": "ls"}}]},
        {"title": "T", "blocks": [{"type": "button", "label": "x", "on_click": {"run": "a\nb"}}]},
        {"title": "T", "blocks": [{"type": "image", "src": "http://evil/x.png"}]},
        {"title": "T", "blocks": [{"type": "text", "text": "x" * 300_000}]},
        {"title": "T", "blocks": [{"type": "text", "text": float("nan")}]},
    ]
    for p in bad:
        with pytest.raises(UIError):
            validate_payload(p)


def test_a_card_has_no_tree_and_no_pane():
    for block in ({"type": "tree", "items": [{"id": "a", "label": "A"}], "on_click": {"run": "ls"}}, {"type": "pane", "span": 3}):
        with pytest.raises(UIError, match="unknown type"):
            validate_payload({"title": "T", "blocks": [block]})
        assert validate_payload({"title": "T", "blocks": [{k: v for k, v in {**block, "id": 0}.items() if k != "on_click"}]}, app=True)      # the same block is an app's own: only `app` decides


NEW_BLOCKS = {"title": "T", "blocks": [
    {"type": "display", "text": "42", "sub": "tokens", "align": "right", "tone": "ok", "span": 6},
    {"type": "meters", "items": [{"label": "cpu", "value": 0.5, "text": "50%", "tone": "warn"}, {"label": "gpu", "value": None}], "span": 6},
    {"type": "buttons", "columns": 2, "items": [{"label": "ls", "on_click": {"run": "ls"}, "tone": "accent", "span": 6}, {"label": "why", "on_click": {"ask": "why {x}"}}]},
    {"type": "chart", "kind": "line", "labels": ["a"], "series": [{"name": "s", "values": [1]}], "height": "l", "max": 100},
    {"type": "text", "text": "x", "tone": "dim", "span": 12}, {"type": "button", "label": "b", "on_click": {"run": "ls"}, "tone": "err"}]}


def test_display_meters_buttons_tone_span_and_chart_size_are_valid_payloads():
    assert validate_payload(NEW_BLOCKS) is NEW_BLOCKS
    bad = [
        {"type": "display", "text": 5}, {"type": "display", "text": "x", "align": "up"}, {"type": "display", "text": "x", "tone": "pink"}, {"type": "text", "text": "x", "tone": 5},
        {"type": "text", "text": "x", "span": 0}, {"type": "text", "text": "x", "span": 13}, {"type": "text", "text": "x", "span": True}, {"type": "text", "text": "x", "span": 1.5},
        {"type": "meters", "items": "x"}, {"type": "meters", "items": [{"value": 0.5}]}, {"type": "meters", "items": [{"label": "a", "value": 1.5}]},
        {"type": "meters", "items": [{"label": "a", "value": -0.1}]}, {"type": "meters", "items": [{"label": "a", "value": True}]}, {"type": "meters", "items": [{"label": "a", "tone": "x"}]},
        {"type": "meters", "items": [{"label": "a"}] * 257},
        {"type": "buttons", "items": []}, {"type": "buttons", "items": [{"label": "", "on_click": {"run": "ls"}}]}, {"type": "buttons", "items": [{"label": "a"}]},
        {"type": "buttons", "columns": 13, "items": [{"label": "a", "on_click": {"run": "ls"}}]}, {"type": "buttons", "items": [{"label": "a", "on_click": {"on": "h"}}]},
        {"type": "buttons", "items": [{"label": "a", "on_click": {"run": "ls"}, "span": 99}]}, {"type": "buttons", "items": [{"label": "a", "on_click": {"run": "a\nb"}}]},
        {"type": "chart", "kind": "bar", "labels": [], "series": [{"name": "s", "values": []}], "height": "xl"},
        {"type": "chart", "kind": "bar", "labels": [], "series": [{"name": "s", "values": []}], "max": 0},
        {"type": "chart", "kind": "bar", "labels": [], "series": [{"name": "s", "values": []}], "max": "9"},
    ]
    for b in bad:
        with pytest.raises(UIError):
            validate_payload({"title": "T", "blocks": [b]})


def test_a_card_may_have_flat_and_left_buttons_and_never_a_pane_nor_an_expression_for_a_span():
    items = [{"label": "ls", "on_click": {"run": "ls"}}]
    ok = {"title": "T", "blocks": [{"type": "buttons", "variant": "flat", "align": "left", "items": items}, {"type": "buttons", "variant": "flat", "items": items}]}
    assert validate_payload(ok) is ok
    for extra in ({"variant": "boxed"}, {"variant": None, "align": "right"}, {"align": 1}, {"variant": ["flat"]}):
        with pytest.raises(UIError, match="variant is"):
            validate_payload({"title": "T", "blocks": [{"type": "buttons", "items": items, **extra}]})
    for pane in ({"type": "pane"}, {"type": "pane", "span": 3}, {"type": "pane", "span": 3, "show": True}):
        with pytest.raises(UIError, match="unknown type 'pane'"):
            validate_payload({"title": "T", "blocks": [pane, {"type": "text", "text": "x"}]})
    with pytest.raises(UIError, match="span"):
        validate_payload({"title": "T", "blocks": [{"type": "text", "text": "x", "span": "=w"}]})
    with pytest.raises(UIError, match="span"):
        validate_payload({"title": "T", "blocks": [{"type": "text", "text": "x", "span": None, "id": 0}]}, app=True)      # an app's span that came out as None is no width


def test_on_callbacks_exist_only_in_the_frame_of_an_app():
    frame = {"title": "T", "blocks": [
        {"type": "buttons", "id": 0, "items": [{"label": "a", "on_click": {"on": "h", "with": [1, "x", None, True]}}, {"label": "b", "on_click": {"on": "g"}}]},
        {"type": "table", "id": 2, "columns": ["a"], "rows": [[1]], "on_row": {"on": "pick"}}, {"type": "form", "id": 3, "fields": [{"name": "q"}], "submit": {"on": "go"}},
        {"type": "button", "id": 4, "label": "x", "on_click": {"on": "h"}}, {"type": "text", "id": 5, "text": "x"}]}
    assert validate_payload(frame, app=True) is frame
    with pytest.raises(UIError, match="run"):
        validate_payload(frame)                                  # a tool or a brain turn cannot name a handler
    for bad in (
        {"type": "button", "id": 1, "label": "x", "on_click": {"run": "ls"}},                        # an app names no command
        {"type": "button", "id": 1, "label": "x", "on_click": {"ask": "hi"}},
        {"type": "button", "id": 1, "label": "x", "on_click": {"on": ""}},
        {"type": "button", "id": 1, "label": "x", "on_click": {"on": "h", "with": [[1]]}},
        {"type": "button", "id": 1, "label": "x", "on_click": {"on": "h", "with": [1] * 9}},
        {"type": "button", "id": 1, "label": "x", "on_click": {"on": "h", "with": ["x" * 401]}},
        {"type": "button", "id": 1, "label": "x", "on_click": {"on": "h", "run": "ls"}},
        {"type": "button", "label": "x", "on_click": {"on": "h"}},                                    # every block carries the id of its template
        {"type": "button", "id": True, "label": "x", "on_click": {"on": "h"}},
        {"type": "html", "id": 1, "html": "<b>x</b>"},                                               # html never runs in an app
    ):
        with pytest.raises(UIError):
            validate_payload({"title": "T", "blocks": [bad]}, app=True)


def test_a_buttons_callback_is_chosen_by_item_index():
    assert callback_of(NEW_BLOCKS, 2, 0) == {"run": "ls"} and callback_of(NEW_BLOCKS, 2, 1) == {"ask": "why {x}"}
    for event in (None, -1, 2, True, "0", 1.0, 10 ** 20):
        with pytest.raises(UIError):
            callback_of(NEW_BLOCKS, 2, event)
    assert resolve_callback(callback_of(NEW_BLOCKS, 2, 1), {"x": "y"}) == ("ask", "why y")
    assert callback_of(NEW_BLOCKS, 5) == {"run": "ls"}                    # the other block types are as before


def test_find_payload_and_ui1_convention():
    assert find_payload("hello\nUI1 " + json.dumps(GOOD) + "\nbye") == GOOD
    assert find_payload("no ui here") is None
    for bad in ("UI1 {oops", 'UI1 {"title": "", "blocks": []}'):
        with pytest.raises(UIError):
            find_payload(bad)


def test_callbacks_are_looked_up_in_the_payload_only():
    assert callback_of(GOOD, 1) == {"run": "cat {a}"} and callback_of(GOOD, 3) == {"ask": "do {n}"}
    assert callback_of(GOOD, 4) == {"run": "ls"} and callback_of(GOOD, 6, "go") == {"run": "pwd"}
    for args in ((GOOD, 0), (GOOD, 6, "nope"), (GOOD, 6), (GOOD, 99), (GOOD, -9)):
        with pytest.raises(UIError):
            callback_of(*args)


def test_resolve_callback_fills_slots_and_passes_a_value_with_shell_characters_as_one_quoted_word():
    assert resolve_callback({"run": "cat {0} {name}"}, {"0": "a", "name": "b.txt"}) == ("run", "cat a b.txt")
    assert resolve_callback({"run": "echo {x} {y}"}, {"x": True, "y": None}) == ("run", "echo true ")
    # an ask is prose, not a command line
    assert resolve_callback({"ask": "why {x}"}, {"x": "a; b | c\nd"}) == ("ask", "why a; b | c d")
    # a value with shell characters is one word (L9: "pay #5 bill" works), as the kernel reads a quote
    assert resolve_callback({"run": "todo add {x}"}, {"x": "pay #5 bill"}) == ("run", 'todo add "pay #5 bill"')
    assert resolve_callback({"run": "todo add {x} now"}, {"x": 'say "hi" \\ ok'}) == ("run", 'todo add "say \\"hi\\" \\\\ ok" now')
    assert resolve_callback({"run": 'echo "{x}"'}, {"x": 'a"b;c'}) == ("run", 'echo "a\\"b;c"')      # already inside quotes: escaped only
    assert resolve_callback({"run": "echo {x}"}, {"x": "plain words"}) == ("run", 'echo "plain words"')      # one word, as a form field is: not split into two
    assert resolve_callback({"run": 'echo "{x}"'}, {"x": "plain words"}) == ("run", 'echo "plain words"')      # already inside quotes
    for bad in ("a\x01b", "a\nb"):      # a control character is none of a word
        with pytest.raises(UIError):
            resolve_callback({"run": "echo {x}"}, {"x": bad})
    for tpl, want in (("echo --to={x}", 'echo --to="a;b"'), ("echo a{x}", 'echo a"a;b"'), ("echo {x}.txt", 'echo "a;b".txt'), ("echo {x}{x}", 'echo "a;b""a;b"')):      # a word goes on across quotes: glued, the value is quoted too
        assert resolve_callback({"run": tpl}, {"x": "a;b"})[1] == want
        assert resolve_callback({"run": tpl}, {"x": "ab"})[1] == tpl.replace("{x}", "ab")      # a plain value is as it is
    with pytest.raises(UIError):
        resolve_callback({"run": "echo {x}"}, {})


def _plain_value(value):
    return not any(c in value for c in ';|<>&"\\#\'') and bool(value) and " " not in value      # one word that no quote has to protect


def _shape(line):
    """The segments of a line with their stages' word counts, redirects and refusal, as the kernel reads them (policy._parse)."""
    from tmk import policy as P
    from tmk.kernel import shell_segments
    return [(len(P._parse(g)[0]), P._parse(g)[1:]) for g in shell_segments(line)], [[len(st) for st in P._parse(g)[0]] for g in shell_segments(line)]


def test_a_glued_slot_is_quoted_so_no_value_changes_the_shape_of_the_line():
    """The kernel's word goes on across quotes, so `{x}` glued to a template's next `"` is carried like any other: whatever the value, the line has the words, stages and
    segments of the line with a plain value (an empty one is `""`, no word of its own)."""
    for tpl in ('say {x}" ";rm a;"x"', 'echo {x}"a"', 'echo a{x}b', 'echo {x}#c | wc', "echo --to={x} x", "echo {x}'q;r' > f", 'echo "a" {x}"b c"'):
        want = _shape(tpl.replace("{x}", "ab"))
        for value in ("", " ", "a ", "a b", ";", "a;b", "|", ">", "#", "'", '"', "\\", "x; rm a", "> f"):
            _, line = resolve_callback({"run": tpl}, {"x": value})
            assert _shape(line) == want, (tpl, value, line)
    assert resolve_callback({"run": 'say {x}" ";rm a;"x"'}, {"x": ""})[1] == 'say """ ";rm a;"x"'      # glued to the start of a word: an explicit empty part, not nothing
    assert resolve_callback({"run": 'say a{x}" ";rm a;"x"'}, {"x": ""})[1] == 'say a" ";rm a;"x"'      # after a character of a word an empty value takes nothing away from it
    for tpl_, value, want_ in (("echo {x} now", "a b", 'echo "a b" now'), ("echo {x}", " ", 'echo " "'), ("echo {x} {y}", "", "echo  ")):
        assert resolve_callback({"run": tpl_}, {"x": value, "y": ""})[1] == want_


def test_a_template_with_a_quote_that_never_closes_is_refused_whole():
    """An open quote at a newline or at the end would make every slot after it read as inside it (the kernel refuses such a line, `sh: unclosed quote`)."""
    for tpl in ("echo it's done\nrm {x}", "echo it's done", 'echo "a {x}', "echo {x} 'a\nb'", 'echo "a\\" {x}'):
        with pytest.raises(UIError, match="never closes"):
            resolve_callback({"run": tpl}, {"x": "a b; rm -r /home"})
    assert resolve_callback({"ask": "it's {x}"}, {"x": "a"}) == ("ask", "it's a")      # a prompt is prose, not a line


def test_an_empty_value_is_refused_or_an_explicit_empty_word_where_it_would_change_the_shape():
    """An empty value used to vanish everywhere (an absent argument: `rm {a0} {a1}` with a1 empty is `rm a`), which moved the words around it:
    after an odd backslash in double quotes the next `"` of the template was escaped and a `;` went out of the quote; as a lone slot after `<` the next word became the file."""
    with pytest.raises(UIError, match="not allowed in a command"):
        resolve_callback({"run": 'say "a\\{x}" "; rm x"'}, {"x": ""})      # `say "a\" "; rm x"`: the quote closes late and `; rm x` runs
    assert resolve_callback({"run": 'say "a\\{x}" "; rm x"'}, {"x": "b"})[1] == 'say "a\\b" "; rm x"'      # a plain value is fine there
    assert resolve_callback({"run": 'say "a\\\\{x}" "; rm x"'}, {"x": ""})[1] == 'say "a\\\\" "; rm x"'      # after an even run the backslash escapes itself: nothing moves
    for tpl, want in (("rm < {x} \\", 'rm < "" \\'), ("rm <{x}", 'rm <""'), ("cat >> {x} | wc", 'cat >> "" | wc'), ("a &{x}& b", 'a &""& b'), ("a |{x}| b", 'a |""| b'),
                      ("echo >{x}>", 'echo >"">'), ("rm < & {x}", 'rm < & ""'), ("echo {x} {x}", "echo  "), ("cat f | {x} wc", "cat f |  wc"), ("echo a; {x}", "echo a; "), ("ls {x}", "ls ")):
        assert resolve_callback({"run": tpl}, {"x": ""})[1] == want, tpl      # an empty file name or operand is a word of its own where it would move the next word or join two operators; elsewhere it is absent as ever
    _, line = resolve_callback({"run": "rm < {x} \\"}, {"x": ""})
    from tmk import policy as P
    assert P._parse(line)[1] == "" and P._parse(line)[0] == [["rm", "\\"]]      # the file is the empty word, and the backslash stays an argument


EVIL = ["a b", " ", "a ", " a", "a  b", "a;b", "x; rm a", "x | cat", "x > f", "x < f", "a&b", 'a"b', "a\\b", "a#b", '"; rm a; "', '\\"; rm a', 'x" > f "', "x\\", "\\\\\\\"", "#", ";", "|", "> f", "a\\; rm b",
        "'", "a'b", "'; rm a; '", "x' > f '", "it's"]


GLUED_QUOTE = ['say {x}" ";rm a;"x"', 'echo {x}"a"', "echo --to={x}", "echo a{x}b | wc", "echo {x}.txt"]      # a slot glued to a quote or to other text of its word
SINGLE = ["echo '{x}'", "echo 'a; {x}' b", "echo \"it's\" '{x}' | wc"]      # a slot inside single quotes: nothing escapes there, so a value with a `'` cannot be carried
ODD_BACKSLASH = ['echo "C:\\{x}"', 'echo "a\\\\\\{x}"', 'echo "\\{x}" done', 'echo "a\\{x}b" | wc']      # an odd run of backslashes right before the slot, inside quotes


def test_a_slot_in_single_quotes_takes_any_value_but_one_with_a_quote():
    """The kernel reads `'...'` as literal bytes to the next `'`: a `;` or a space in a value stays in the word, but a `'` would close it."""
    for value in ("a b", "x; rm a", 'say "hi" \\ #', "plain"):
        assert resolve_callback({"run": "echo '{x}'"}, {"x": value})[1] == f"echo '{value}'"
    with pytest.raises(UIError, match="not allowed in a command"):
        resolve_callback({"run": "echo '{x}'"}, {"x": "a'; rm b; echo '"})
    assert resolve_callback({"run": "echo {x}"}, {"x": "it's"})[1] == 'echo "it\'s"'      # a quote in a value is quoted like any shell character: it must not open one
    assert resolve_callback({"run": 'echo "a {x}"'}, {"x": "it's"})[1] == 'echo "a it\'s"'


def test_a_slot_after_an_odd_run_of_backslashes_in_quotes_refuses_a_value_that_needs_a_quote():
    """The kernel reads `\\\\` as one escaped backslash, so the `\\` before the slot and the `\\` that quoting puts first would close the quote."""
    for tpl in ODD_BACKSLASH:
        with pytest.raises(UIError, match="not allowed in a command"):
            resolve_callback({"run": tpl}, {"x": '"; rm a; echo "'})
        assert resolve_callback({"run": tpl}, {"x": "plain"})[1] == tpl.replace("{x}", "plain")      # a plain value is as before
    assert resolve_callback({"run": 'echo "a\\\\{x}"'}, {"x": '";'})[1] == 'echo "a\\\\\\";"'      # an even run: the quoting is read as meant


@pytest.mark.parametrize("tpl", ["echo {x}", "echo {x} done", 'echo "{x}"', "cat f | wc {x}", "echo a; echo {x}", "echo {x} | wc",
                                 'echo "a\\\\{x}"', 'echo "\\"{x}"', 'echo "\\\\" {x}', 'echo "a" "{x}" b', *ODD_BACKSLASH, *SINGLE, 'say {x}" ";rm a;"x"', 'echo {x}"a"'])
@pytest.mark.parametrize("value", EVIL)
def test_a_form_value_can_never_become_a_second_command_a_redirect_or_a_comment(tpl, value):
    """L9: whatever the value holds, the kernel (policy's port of its parser) reads the line with the stages and redirects of the template alone
    (or the slot is refused)."""
    from tmk import policy as P
    from tmk.kernel import shell_segments
    try:
        _, line = resolve_callback({"run": tpl}, {"x": value})
    except UIError:
        assert (tpl in ODD_BACKSLASH or tpl in SINGLE and "'" in value) and not _plain_value(value)      # only a value that needs a quote, in a slot a quote cannot protect
        return
    want = shell_segments(tpl.replace("{x}", "VALUE"))
    got = shell_segments(line)
    assert len(got) == len(want)      # no `;` outside quotes that the template did not hold
    for g, w in zip(got, want, strict=True):
        stages, rin, rout, refused = P._parse(g)
        wstages, win, wout, _ = P._parse(w)
        assert not refused and (rin, rout) == (win, wout) == (None, None)      # no redirect, no comment
        assert [len(st) for st in stages] == [len(st) for st in wstages]      # as many words in each stage as the template has: the value is one word
    assert any(value in word for g in got for stage in P._parse(g)[0] for word in stage)      # and the kernel gets exactly the value, inside one word


def test_store_round_trip_list_delete_and_atomic_replace(tmp_path):
    s = DirStore(tmp_path / "docs")
    assert s.get("/ui/a.json") is None and s.list() == []
    s.put("/ui/a.json", b"1")
    s.put("/ui/b.json", b"2")
    s.put("/sys/history.json", b"3")
    s.put("/ui/a.json", b"one")
    assert s.get("/ui/a.json") == b"one" and s.list("/ui/") == ["/ui/a.json", "/ui/b.json"] and len(s.list()) == 3
    assert not [n for _, _, ns in os.walk(tmp_path) for n in ns if n.endswith("~")]
    assert s.delete("/ui/a.json") and not s.delete("/ui/a.json") and s.get("/ui/a.json") is None
    assert s.get("/ui") is None                                   # a directory is not a document


def test_store_failed_write_leaves_the_old_document(tmp_path, monkeypatch):
    s = DirStore(tmp_path)
    s.put("/a", b"old")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        s.put("/a", b"new")
    monkeypatch.undo()
    assert s.get("/a") == b"old"


@pytest.mark.parametrize("path", ["a", "/", "/../etc", "/a/../b", "/.hidden", "/a//b", "/a b", "/a/\x00", "", None, "/" + "x" * 65])
def test_store_refuses_paths_that_could_escape(path, tmp_path):
    with pytest.raises(ValueError):
        check_path(path)
    with pytest.raises(ValueError):
        DirStore(tmp_path).get(path)


# ---- review of #15: what a run command may hold ---------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", ["ls\x1b]0;x\x07 rm victim", "ls\u202e rm", "ls\u200b; rm victim", "ls\x9b31m", "ls\tfoo", "ls\x7f", "ls\x00; rm x",
                                 "ls\x01", "ls\u2028rm x", "ls\u00a0x", "l\x0cs", "ls\x04\r"])
def test_a_run_command_with_a_character_that_is_not_printable_is_refused_not_cleaned(cmd):
    with pytest.raises(ActionError, match="printable"):
        parse_reply(act({"kind": "run", "cmd": cmd}))


def test_a_run_command_with_letters_of_other_alphabets_is_still_fine():
    assert parse_reply(act({"kind": "run", "cmd": "echo h\u00e9llo \u65e5\u672c > f"})).actions[0].args["cmd"] == "echo h\u00e9llo \u65e5\u672c > f"


@pytest.mark.parametrize("name", ["roll\n", "roll\n\n", "ro ll", "Roll", "r" * 13, "1roll", "ro-ll"])
def test_a_tool_name_is_matched_whole_and_a_trailing_newline_is_not_part_of_it(name):
    with pytest.raises(ActionError, match="name must match"):
        parse_reply(act({"kind": "build", "name": name, "source": "int roll() { return 1; }", "usage": "roll"}))
    assert parse_reply(act({"kind": "build", "name": "roll_2", "source": "int x() {}"})).actions[0].args["name"] == "roll_2"


@pytest.mark.parametrize("kind, field", [("remove_tool", "name"), ("rename_tool", "name"), ("rename_tool", "to")])
def test_the_names_of_remove_and_rename_are_matched_whole_too(kind, field):
    ok = {"kind": kind, "name": "htop", **({"to": "top"} if kind == "rename_tool" else {})}
    assert parse_reply(act(ok)).actions[0].args["name"] == "htop"
    for bad in ("htop\n", "top\n\n"):
        with pytest.raises(ActionError):
            parse_reply(act({**ok, field: bad}))


def test_the_desktop_actions_are_checked_before_anything_judges_them():
    good = {"kind": "app", "name": "tally", "def": {"title": "T", "state": {"n": 0}, "view": [{"type": "text", "text": "=str(n)"}]}}
    acts = parse_reply(json.dumps({"say": "ok", "actions": [good, {"kind": "open_app", "name": "tally"}]})).actions
    assert [a.kind for a in acts] == ["app", "open_app"] and acts[0].args["def"]["title"] == "T"
    bad = [({**good, "name": "Not A Name"}, "name"), ({**good, "name": ""}, "name"), ({**good, "def": {}}, "def"), ({**good, "def": "text"}, "def"),
           ({**good, "def": {"title": "T", "view": "x"}}, "view"), ({"kind": "app", "name": "t"}, "def"), ({"kind": "open_app"}, "name"),
           ({"kind": "remove_app", "name": "tally"}, "kind must be one of"),      # an app is removed with `rm -r /sys/ui/NAME`: a `run`

           ({"kind": "desk", "set": {"keys": {"f6": "app:w"}}}, "kind must be one of"),      # the keys are files now: `run` of echo app:w > /etc/keys/f6
           ({"kind": "style", "set": {"density": "compact"}}, "kind must be one of"),      # the look is a file now: `run` of echo dark > /etc/style/theme
           ({**good, "def": {"title": "T", "view": [{"type": "text", "text": "x"}], "pad": "x" * 70000}}, "65536")]
    for action, why in bad:
        with pytest.raises(ActionError, match=why):
            parse_reply(json.dumps({"say": "x", "actions": [action]}))


def test_a_key_the_kind_does_not_take_is_refused_not_dropped():
    # trial 2026-12-15: a top-level `face` beside `set` was dropped and the brain claimed the heading changed
    with pytest.raises(ActionError, match=r"app: 'face' is a key of the app.*inside 'set'.*nothing was changed"):
        parse_reply(act({"kind": "app", "name": "todo", "set": {"title": "Errands"}, "face": [["Todo", "Errands"]]}))
    with pytest.raises(ActionError, match=r"app: 'view' is a key of the app"):
        parse_reply(act({"kind": "app", "name": "todo", "def": {"title": "T", "view": [{"type": "text", "text": "x"}]}, "view": []}))
    one_of_each = [{"kind": "run", "cmd": "ls"}, {"kind": "build", "name": "roll", "source": "int x() {}"}, {"kind": "remove_tool", "name": "htop"},
                   {"kind": "rename_tool", "name": "htop", "to": "top2"}, {"kind": "ui", "payload": {"title": "T", "blocks": [{"type": "text", "text": "x"}]}},
                   {"kind": "persist", "path": "a.txt", "text": "x"}, {"kind": "fetch", "url": "https://example.com"}, {"kind": "remember", "text": "x"},
                   {"kind": "open_app", "name": "tally"},
                   {"kind": "use", "name": "tally", "do": ["[Pause]"]},
                   {"kind": "app", "name": "tally", "set": {"window.h": 700}}]
    for action in one_of_each:
        with pytest.raises(ActionError, match=f"{action['kind']}: unknown key 'pad'.*nothing was changed"):
            parse_reply(act({**action, "pad": "x"}))
    with pytest.raises(ActionError, match="unknown key 'edit'"):      # the other form's key is named, with what the kind takes
        parse_reply(act({"kind": "app", "name": "tally", "set": {"window.h": 700}, "edit": {"a": 1}}))


def test_every_key_a_kind_takes_today_is_still_accepted():
    ok = [{"kind": "build", "name": "roll", "source": "int x() {}", "usage": "roll [n]"}, {"kind": "use", "name": "tally", "do": "[Pause]"},
          {"kind": "use", "name": "tally"}, {"kind": "app", "name": "tally", "def": {"title": "T", "view": [{"type": "text", "text": "x"}]}},
          {"kind": "app", "name": "tally", "set": {"window.h": 700}}, {"kind": "fetch", "url": "https://x.org/a", "out": "/home/a.json"}]
    assert [a.kind for a in parse_reply(act(*ok)).actions] == [a["kind"] for a in ok]
    assert parse_reply(act(ok[-1])).actions[0].args == {"url": "https://x.org/a", "out": "/home/a.json"} and "out" not in parse_reply(act({"kind": "fetch", "url": "https://x.org"})).actions[0].args


@pytest.mark.parametrize("out", ["", "  ", 3, ["/home/a"]])
def test_a_fetch_out_that_is_no_file_path_is_refused_not_dropped(out):
    with pytest.raises(ActionError, match="fetch: 'out' must be a file path"):
        parse_reply(act({"kind": "fetch", "url": "https://x.org", "out": out}))


def test_a_value_over_400_characters_is_refused_in_a_command_never_cut():
    """A cut `rm {path}` would remove a shorter path that exists, and a cut `cat {path}` open another file."""
    assert resolve_callback({"run": "rm {p}"}, {"p": "/d/" + "a" * 395}) == ("run", "rm /d/" + "a" * 395)      # 398 characters: whole
    with pytest.raises(UIError, match="over 400 characters.*nothing was run"):
        resolve_callback({"run": "rm {p}"}, {"p": "/d/" + "a" * 398})
    with pytest.raises(UIError, match="over 400"):
        resolve_callback({"run": 'echo "{p}"'}, {"p": "a b " * 101})
