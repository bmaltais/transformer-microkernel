"""Request lines (tmk/requests.py): the grammar of what the OS writes to /sys/req. Pure: no engine, no cockpit."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.requests import MAX_LINE, MAX_LINES, Req, parse


def only(text):
    (r,) = parse(text)
    return r


def test_the_words_of_each_verb():
    assert only("@run ls /home | grep a\n") == Req("run", {"cmd": "ls /home | grep a"})
    assert only("@fetch https://x.org/a?b=1&c=2") == Req("fetch", {"url": "https://x.org/a?b=1&c=2"})
    assert only("@fetch https://x.org/a /home/wx.json") == Req("fetch", {"url": "https://x.org/a", "out": "/home/wx.json"})
    assert only("@open calc") == Req("open", {"app": "calc"})


def test_the_object_form_is_used_when_the_text_after_the_verb_starts_with_a_brace():
    assert only('@run {"tpl": "echo {x}", "slots": {"x": 1}}').args == {"tpl": "echo {x}", "slots": {"x": 1}}
    assert only('@fetch {"url": "https://x.org", "out": "/home/a"}') == Req("fetch", {"url": "https://x.org", "out": "/home/a"})
    assert only('@open {"app": "calc"}') == Req("open", {"app": "calc"})


def test_blank_lines_are_none_and_up_to_eight_lines_are_read_in_order():
    assert parse("") == [] and parse("\n  \n") == []
    got = parse("\n".join(f"@open a{i}" for i in range(MAX_LINES)) + "\n")
    assert [r.args["app"] for r in got] == [f"a{i}" for i in range(MAX_LINES)]


def test_nine_lines_are_refused_whole():
    with pytest.raises(ValueError, match="at most 8"):
        parse("\n".join("@open calc" for _ in range(MAX_LINES + 1)))


@pytest.mark.parametrize("text, why", [
    ("open calc", "a request is"),                       # no @
    ("@boom x", "a request is"),
    ("@ask {}", "a request is"),                         # an app's verbs come with step 7
    ("@close", "a request is"),
    ("@run", "@run needs cmd \\(or tpl and slots\\)"),
    ("@run {}", "@run needs cmd"),
    ("@run {not json}", "not one JSON object"),
    ('@run {"cmd": 3}', "one non-empty string"),
    ('@run {"cmd": "ls", "slots": 3}', "slots is an object"),
    ('@run {"cmd": "ls", "then": ["h", "p", []]}', "no key 'then'"),      # nor do their keys
    ('@fetch {"url": "https://x.org", "into": "v"}', "no key 'into'"),
    ('@fetch {"url": "https://x.org", "cmd": "ls"}', "no key 'cmd'"),
    ("@fetch", "@fetch needs url"),
    ("@fetch https://x.org/a /home/a b", "takes URL OUT, not more words"),
    ("@open", "@open needs app"),
    ("@open calc sysmon", "takes APP, not more words"),
])
def test_a_line_that_does_not_parse_is_named_by_its_number_and_why(text, why):
    with pytest.raises(ValueError, match=r"bad request line 1: .*" + why):
        parse(text)


def test_the_number_is_the_place_among_the_lines_read_and_one_bad_line_refuses_the_batch():
    with pytest.raises(ValueError, match="bad request line 2"):
        parse("@open calc\n\n@open\n@open sysmon")


def test_a_line_over_64_kib_is_refused():
    parse("@run " + "x" * (MAX_LINE - 10))
    with pytest.raises(ValueError, match="bad request line 1: over 64 KiB"):
        parse("@run " + "x" * MAX_LINE)


def test_the_json_of_a_line_may_hold_any_text_in_its_strings():
    cmd = 'echo "a; b" > /home/x # {not a brace}'
    assert only("@run " + json.dumps({"cmd": cmd})).args["cmd"] == cmd


@pytest.mark.parametrize("line,why", [('@run {"cmd": "ls"}', "no key 'cmd'"), ("@run ls", "no key 'cmd'"), ('@fetch {"url": "http://h/", "out": "/x"}', "no key 'out'"), ("@fetch http://h/ /x", "no key 'out'")])
def test_an_apps_lines_have_no_typed_command_and_no_file_to_write(line, why):
    with pytest.raises(ValueError, match=why):
        parse(line, app=True)
    assert parse('@run {"tpl": "ls {d}", "slots": {"d": "/"}}', app=True)[0].args["tpl"] == "ls {d}"
