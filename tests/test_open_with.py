"""`{"open": APP, "with": {VAR: TEXT}}`: an app opens another and gives it text (a path) for variables of its state, so no file in /tmp is polled for it. The host sets only the variables
the opened app declares with a text, cut and cleaned, at the trust of the opener, and the opened app's own `when` trigger reacts (it is the app's, not the opener's, code that runs).
The fake runtime and the real app engine, as tests/test_desktop_cockpit.py has them."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_desktop import World

from tmk import apps as A
from tmk import requests
from tmk.security import Trust

VIEWER = {"title": "Viewer", "state": {"want": "", "seen": "", "count": 0, "tabs": []},
          "triggers": [{"when": "=want != ''", "on": "load"}],
          "on": {"load": {"do": [{"set": {"seen": "loading"}}, {"run": "cat {want}", "into": "seen"}]}},
          "view": [{"type": "text", "text": "=want + ' | ' + seen + ' | ' + str(count)"}]}


def opener(sel="/notes/a.md", **steps):
    return {"title": "Files", "state": {"sel": sel, "other": ""},
            "on": {"go": {"do": [{"open": "viewer", "with": steps or {"want": "=sel"}}]}},
            "keys": {"g": ["go"]}, "view": [{"type": "text", "text": "files"}]}


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.ck.close()


def press(w, name):
    wid = w.desk.open(name)
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="g")
    return wid


def viewer(w):
    return next(x for x in w.desk.snapshot()["windows"] if x["name"] == "viewer")


def text_of(w):
    return w.text(viewer(w)["win"])


def test_an_open_with_text_sets_the_variable_and_the_openers_trigger_free_app_reacts(world):
    w = world
    w.ui.put_app("viewer", VIEWER, "user")
    w.ui.put_app("files", opener(), "user")
    press(w, "files")
    assert [c[0] for c in w.rt.apart_calls] == ["cat /notes/a.md"]
    assert text_of(w).startswith("/notes/a.md | read cat /notes/a.md")


def test_it_sets_an_open_window_again_and_does_not_open_a_second(world):
    w = world
    w.ui.put_app("viewer", VIEWER, "user")
    w.ui.put_app("files", opener(), "user")
    w.desk.open("viewer")
    w.desk.open("files")
    press(w, "files")
    first = [c[0] for c in w.rt.apart_calls]
    assert first == ["cat /notes/a.md"] and [x["name"] for x in w.desk.snapshot()["windows"]].count("viewer") == 1
    w.desk.sync()
    wid = next(x["win"] for x in w.desk.snapshot()["windows"] if x["name"] == "files")
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="g")      # the same text again: want did not change, so its trigger does not rise again
    assert [c[0] for c in w.rt.apart_calls] == first


def test_only_text_variables_the_target_declares_are_set(world):
    w = world
    w.ui.put_app("viewer", VIEWER, "user")
    w.ui.put_app("files", opener(want="/x", count="9", tabs="t", nothere="v"), "user")
    press(w, "files")
    assert "| 0" in text_of(w) and "/x" in text_of(w)      # count (a number) and tabs (a list) keep their values
    assert any("no text variable" in n and "count" in n and "nothere" in n for n in w.desk.notes)


def test_the_text_is_cleaned_and_a_text_over_the_limit_fails_the_opener_not_the_target(world):
    w = world
    w.ui.put_app("viewer", {**VIEWER, "triggers": [], "view": [{"type": "text", "text": "=want"}]}, "user")
    w.ui.put_app("files", opener(sel="a" + "x" * (requests.WITH_TEXT - 1)), "user")
    press(w, "files")
    assert text_of(w) == "a" + "x" * (requests.WITH_TEXT - 1)
    inst = A.Instance("viewer", {**VIEWER, "triggers": []})      # (what a request line carries, whoever wrote it, is cleaned and cut again where it is set)
    assert inst.given({"want": "a\x01b\x1b[2J" + "y" * 9000, "count": "1", "tabs": "x"}, Trust.KEYBOARD)[1] == ["count", "tabs"]
    assert inst.state["want"].startswith("ab[2J") and len(inst.state["want"]) == requests.WITH_TEXT and inst.state["count"] == 0 and inst.state["tabs"] == []
    w.ui.put_app("files2", opener(sel="x" * (requests.WITH_TEXT + 1)), "user")
    wid = press(w, "files2")
    assert "at most 4096 characters" in (w.win(wid)["frame"]["error"] or "") and text_of(w).startswith("axx")      # the viewer keeps what it had


def test_a_web_shaped_opener_lowers_the_app_it_opens_and_what_its_trigger_reads(world, monkeypatch):
    w = world
    asked = []
    real = w.ck.peek
    monkeypatch.setattr(w.ck, "peek", lambda text, trust, *a, **k: asked.append((text, trust)) or real(text, trust, *a, **k))
    w.ui.put_app("viewer", VIEWER, "user")
    w.ui.put_app("files", opener(), "brain:x", web=True)
    press(w, "files")
    assert asked == [("cat /notes/a.md", Trust.WEB)] and w.desk._named("viewer").inst.trust == Trust.WEB      # the read is the opener's level, and so is every one after it


def test_a_user_opener_leaves_the_target_trusted(world):
    w = world
    w.ui.put_app("viewer", VIEWER, "user")
    w.ui.put_app("files", opener(), "user")
    press(w, "files")
    assert w.desk._named("viewer").inst.trust >= Trust.MODEL


def test_a_window_that_is_loading_takes_it_after_its_saved_state(world):
    w = world
    w.ui.put_app("viewer", {**VIEWER, "triggers": [], "view": [{"type": "text", "text": "=want"}]}, "user")
    w.ui.put_app("files", opener(), "user")
    wid = w.desk.open("viewer")
    win = w.desk._named("viewer")
    win.loading = True      # (as a window that opened while the files were held)
    w.desk._give(win, (("want", "/late"),), Trust.KEYBOARD)
    w.desk._give(win, (("seen", "/second"), ("want", "/later")), Trust.WEB)      # a second open-with before the load: the newest text of each variable, nothing lost, the lowest trust
    assert win.given == ({"want": "/later", "seen": "/second"}, Trust.WEB) and w.text(wid) == ""
    win.loading = False
    w.desk._give(win, *win.given)
    assert w.text(wid) == "/later" and win.inst.state["seen"] == "/second" and win.inst.trust == Trust.WEB


@pytest.mark.parametrize("step, why", [
    ({"open": "viewer", "with": {}}, "with is an object"),
    ({"open": "viewer", "with": ["want"]}, "with is an object"),
    ({"open": "viewer", "with": {"Bad Name": "x"}}, "not a variable name"),
    ({"open": "viewer", "with": {"want": 5}}, "a text or an expression"),
    ({"open": "viewer", "with": {f"v{n}": "x" for n in range(9)}}, "with is an object"),
    ({"open": "viewer", "with": {"want": "=nosuch"}}, "nosuch"),
    ({"open": "viewer", "to": {"want": "x"}}, "to"),
])
def test_a_bad_with_is_refused_when_the_app_is_made(step, why):
    d = {"title": "O", "state": {"sel": ""}, "on": {"go": {"do": [step]}}, "view": [{"type": "text", "text": "o"}]}
    with pytest.raises(A.AppError, match=why):
        A.validate_app(d)


def test_a_request_line_with_with_parses_for_an_app_only():
    line = '@open {"app": "viewer", "with": {"want": "/a b/c.md"}}'
    assert requests.parse(line, app=True)[0].args == {"app": "viewer", "with": {"want": "/a b/c.md"}}
    with pytest.raises(ValueError, match="no key 'with'"):
        requests.parse(line)      # (the typed side: a line, a tool or a brain's open is only an app's name)
    for bad in ('{"app": "v", "with": {}}', '{"app": "v", "with": {"a": 1}}', '{"app": "v", "with": {"a": "' + "x" * 4097 + '"}}', '{"app": "v", "with": "x"}'):
        with pytest.raises(ValueError, match="with is an object"):
            requests.parse("@open " + bad, app=True)
