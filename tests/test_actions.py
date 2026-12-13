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


def test_resolve_callback_fills_slots_and_refuses_metacharacters_in_commands():
    assert resolve_callback({"run": "cat {0} {name}"}, {"0": "a", "name": "b.txt"}) == ("run", "cat a b.txt")
    assert resolve_callback({"run": "echo {x} {y}"}, {"x": True, "y": None}) == ("run", "echo true ")
    # an ask is prose, not a command line
    assert resolve_callback({"ask": "why {x}"}, {"x": "a; b | c\nd"}) == ("ask", "why a; b | c d")
    for v in ("a;b", "a|b", "a>b", "a<b", "a&b", 'a"b', "a\\b", "a#b", "a\x01b"):
        with pytest.raises(UIError):
            resolve_callback({"run": "echo {x}"}, {"x": v})
    with pytest.raises(UIError):
        resolve_callback({"run": "echo {x}"}, {})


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
