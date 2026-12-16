"""UI apps as data: the definition checks, an Instance as a user drives it (the bundled calculator, system monitor and telemetry), and hostile
definitions and clients. Pure Python, no engine."""
import copy
import json
import os
import random
import re
import shutil
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import prompt_text as PT

from tmk import apps
from tmk import userfs as U
from tmk.apps import (
    SOURCES,
    AppError,
    Effect,
    Instance,
    bindings,
    bundled,
    trial,
    validate_app,
)
from tmk.ui_schema import UIError, validate_payload

NOW = 1_700_000_000.0


def app(**kw):
    return {"title": "T", "view": [{"type": "text", "text": "hi"}], **kw}


def counter(**kw):
    """A small app with state, a button, a handler with an argument and a key."""
    return app(state={"n": 0, "name": ""}, on={"inc": {"args": ["by"], "do": [{"set": {"n": "=n + by"}}]}, "reset": {"do": [{"set": {"n": 0}}]}},
               keys={"+": ["inc", 1]},
               view=[{"type": "display", "text": "=n"}, {"type": "buttons", "items": [{"label": "+1", "on_click": {"on": "inc", "with": [1]}},
                                                                                   {"label": "+10", "on_click": {"on": "inc", "with": [10]}}]}], **kw)


def sample(defn):
    return {n: SOURCES[s] for n, s in bindings(defn).items()}


class Screen:
    """What a user does with an Instance: read the frame, click by label, press keys, type into a form."""

    def __init__(self, name, defn, data=None, clock=lambda: NOW):
        self.inst = Instance(name, defn, clock=clock)
        self.effects = self.inst.start(data if data is not None else sample(defn))

    @property
    def frame(self):
        return self.inst.frame()

    def block(self, i):
        return next(b for b in self.frame["blocks"] if b["id"] == i)

    def click(self, label):
        f = self.frame
        for b in f["blocks"]:
            for n, it in enumerate(b["items"] if b["type"] == "buttons" else []):
                if it["label"] == label:
                    self.effects = self.inst.event(f["rev"], block=b["id"], item=n)
                    return
        raise KeyError(label)

    def press(self, *keys):
        for k in keys:
            self.effects = self.inst.event(self.frame["rev"], key=k)

    def tick(self, data):
        self.effects = self.inst.tick(data)

    def of(self, type_):
        return [b for b in self.frame["blocks"] if b["type"] == type_]


# ---- the definition ------------------------------------------------------------------------------------------------------------------

def test_a_good_definition_is_returned_unchanged_and_its_bindings_listed():
    d = counter(data={"cpu": "host.cpu", "mem": "host.mem"}, tick=1000, about="x", icon="calc", key="f9", window={"w": 300, "h": 400})
    assert validate_app(d) is d and bindings(d) == {"cpu": "host.cpu", "mem": "host.mem"} and bindings(app()) == {} and bindings("junk") == {}
    assert set(SOURCES) == {"host.cpu", "host.mem", "host.disk", "host.net", "host.procs", "host.gpu", "host.info", "tmk.telemetry", "tmk.stats", "tmk.brains"}
    for v in SOURCES.values():
        json.dumps(v, allow_nan=False)


def with_(**kw):
    d = {**counter(), **kw}
    if "on" in kw and "keys" not in kw:
        del d["keys"]
    if "on" in kw and "view" not in kw:      # (the counter's buttons call its handlers: the structure is checked before the expressions)
        d["view"] = [{"type": "text", "text": "x"}]
    return d


@pytest.mark.parametrize("defn, why", [
    ("x", "must be an object"), ({"title": "T"}, "needs 'view'"), ({"view": []}, "needs 'title'"), (with_(nope=1), "unknown key 'nope'"),
    (with_(title=""), "title"), (with_(title="x" * 81), "title"), (with_(title="=nope"), "unknown name"), (with_(about="x" * 201), "about"), (with_(icon="Bad Icon"), "icon"),
    (with_(window={"w": 5, "h": 400}), "window"), (with_(window={"w": 300}), "window"), (with_(window={"w": 300, "h": 400, "x": 1}), "unknown key 'x'"),
    (with_(key="f10"), "f2 to f9"), (with_(key="f1"), "f2 to f9"), (with_(tick=100), "tick"), (with_(tick=True), "tick"), (with_(tick="1000"), "tick"),
    (with_(state={"Bad": 1}), "not a usable name"), (with_(state={"_x": 1}), "not a usable name"), (with_(state={"max": 1}), "not a usable name"),
    (with_(state={"now": 1}), "not a usable name"), (with_(state={"it": 1}), "not a usable name"), (with_(state={"a" * 25: 1}), "not a usable name"),
    (with_(state={"n": {1, 2}}), "plain data"), (with_(state={"n": "x" * 70_000}), "over"), (with_(data={"c": "host.nope"}), "unknown source"),
    (with_(data={"n": "host.cpu"}), "also a state variable"), (with_(data={"c": 5}), "unknown source"), (with_(data={"c": ["host.cpu"]}), "unknown source"),
    (with_(on={"x": {"do": [{"set": {"nope": 1}}]}}), "not a state variable"), (with_(on={"x": {"do": [{"set": {"n": "=nope"}}]}}), "unknown name 'nope'"),
    (with_(on={"x": {"do": [{"set": {"n": "=1 +"}}]}}), "valid expression"), (with_(on={"x": {"do": [{"set": {"n": "=lambda: 1"}}]}}), "lambda"),
    (with_(on={"x": {"do": [{"set": "n"}]}}), "set needs"), (with_(on={"x": {"do": [{"zap": 1}]}}), "a step is set"), (with_(on={"x": {"do": [{"set": {"n": 1}, "if": "=1"}]}}), "unknown key"),
    (with_(on={"x": {"do": ["set"]}}), "a step is an object"), (with_(on={"x": {"do": {}}}), "list of steps"), (with_(on={"x": {}}), "needs 'do'"),
    (with_(on={"X": {"do": []}}), "handler name"), (with_(on={"x": {"args": ["n"], "do": []}}), "also a state variable"),
    (with_(on={"x": {"args": ["a", "a"], "do": []}}), "different names"), (with_(on={"x": {"args": list("abcdefghi"), "do": []}}), "at most 8"),
    (with_(on={"x": {"do": [{"if": "=n", "then": []}]}, "y": {"do": [{"if": "n", "then": []}]}}), "if needs an expression"),
    (with_(on={"x": {"do": [{"if": "=n", "then": "no"}]}}), "list of steps"),
    (with_(on={"x": {"do": [{"run": "ls {zzz}"}]}}), "{zzz} is not a state variable"), (with_(on={"x": {"do": [{"run": "a\nb"}]}}), "one non-empty line"),
    (with_(on={"x": {"do": [{"run": "ls", "into": "zzz"}]}}), "not a state variable"), (with_(on={"x": {"do": [{"open": "Bad Name"}]}}), "app name"),
    (with_(on={"x": {"do": [{"ask": "q", "into": "zzz"}]}}), "not a state variable"), (with_(on={"x": {"do": [{"ask": "q", "into": 5}]}}), "not a state variable"),
    (with_(on={"x": {"do": [{"ask": "q", "into": "name", "more": 1}]}}), "unknown key"),
    (with_(on={"ready": {"do": [{"ask": "q"}]}}), "ask without into or reply is not allowed in a ready handler"),
    (with_(on={"ready": {"do": [{"ask": "q", "into": "name", "bogus": 1}]}}), "unknown key 'bogus'"),
    (with_(data={"c": "host.cpu"}, on={"x": {"do": [{"ask": "why", "into": "name"}]}}), "cannot ask a brain"),
    (with_(on={"x": {"do": [{"close": False}]}}), "close is true"), (with_(on={"tick": {"args": ["a"], "do": []}}), "tick takes no arguments"),
    (with_(on={"tick": {"do": [{"run": "ls"}]}}), "not allowed in a clock handler"), (with_(on={"tick": {"do": [{"ask": "hi"}]}}), "not allowed in a clock handler"),
    (with_(on={"start": {"do": [{"open": "calc"}]}}), "not allowed in a clock handler"), (with_(on={"tick": {"do": [{"close": True}]}}), "not allowed"),
    (with_(on={"ready": {"do": [{"run": "ls", "into": "name"}]}}), "not allowed in a ready handler"), (with_(on={"ready": {"args": ["a", "b"], "do": []}}), "at most one"),
    (with_(data={"c": "host.cpu"}, on={"x": {"do": [{"ask": "why"}]}}), "cannot ask a brain"),
    (with_(keys={"f2": ["reset"]}), "not a key name"), (with_(keys={"escape": ["reset"]}), "not a key name"), (with_(keys={"ab": ["reset"]}), "not a key name"),
    (with_(keys={"x": ["nope"]}), "handler of the app"), (with_(keys={"x": ["inc"]}), "takes 1 plain values"), (with_(keys={"x": ["inc", [1]]}), "plain values"),
    (with_(keys={"x": "reset"}), "handler of the app"), (with_(view=[]), "1 to 32 blocks"), (with_(view=[{"type": "html", "html": "x"}]), "type must be one of"),
    (with_(view=[{"type": "marquee"}]), "type must be one of"), (with_(view=["x"]), "type must be one of"), (with_(view=[{"type": "text", "text": "x", "bogus": 1}]), "unknown key 'bogus'"),
    (with_(view=[{"type": "text", "text": "x", "span": 13}]), "span"), (with_(view=[{"type": "text", "text": "x", "span": True}]), "span"),
    (with_(view=[{"type": "text", "text": "x", "show": "=nope"}]), "unknown name"), (with_(view=[{"type": "text", "text": "=n +"}]), "valid expression"),
    (with_(view=[{"type": "text", "text": {"each": "=[1]"}}]), "unknown key|needs 'item'"), (with_(view=[{"type": "text", "text": {"each": "=[1]", "item": "=zz"}}]), "unknown name 'zz'"),
    (with_(view=[{"type": "text", "text": {"each": "[1]", "item": "x"}}]), "each needs an expression"),
    (with_(view=[{"type": "button", "label": "x", "on_click": {"on": "nope"}}]), "no handler 'nope'"), (with_(view=[{"type": "button", "label": "x", "on_click": {"run": "ls"}}]), "unknown key 'run'"),
    (with_(view=[{"type": "button", "label": "x", "on_click": {"on": "inc"}}]), "takes 1 values"), (with_(view=[{"type": "button", "label": "x", "on_click": {"on": "inc", "with": ["=zz"]}}]), "unknown name"),
    (with_(view=[{"type": "button", "label": "x", "on_click": {"on": "inc", "with": [[1]]}}]), "a number, text"), (with_(view=[{"type": "button", "label": "x", "on_click": "inc"}]), "must be an object"),
    (with_(view=[{"type": "table", "columns": ["a"], "rows": [], "on_row": {"on": "inc", "with": ["=n"]}}]), "unknown name 'n'"),
    (with_(view=[{"type": "form", "fields": [{"name": "q"}], "submit": {"on": "inc", "with": ["=n"]}}]), "unknown name 'n'"),
    (with_(view=[{"type": "form", "fields": [{"name": "Bad name"}], "submit": {"on": "reset"}}]), "not a usable name"),
])
def test_a_bad_definition_is_refused_with_one_sentence_that_says_where(defn, why):
    with pytest.raises(AppError, match=why) as e:
        validate_app(defn)
    assert "\n" not in str(e.value) and len(str(e.value)) < 400


def test_step_limits_are_static():
    ok = [{"set": {"n": "=n + 1"}}] * 50
    validate_app(app(state={"n": 0}, on={"x": {"do": ok}}))
    with pytest.raises(AppError, match="at most 50 steps"):
        validate_app(app(state={"n": 0}, on={"x": {"do": ok + ok[:1]}}))
    with pytest.raises(AppError, match="at most 50 steps"):
        validate_app(app(state={"n": 0}, on={"x": {"do": [{"if": "=n", "then": ok, "else": ok[:1]}]}}))
    deep = [{"set": {"n": 1}}]
    for _ in range(5):
        deep = [{"if": "=n", "then": deep}]
    validate_app(app(state={"n": 0}, on={"x": {"do": deep}}))
    with pytest.raises(AppError, match="nested at most 5"):
        validate_app(app(state={"n": 0}, on={"x": {"do": [{"if": "=n", "then": deep}]}}))


def test_a_definition_over_64kb_is_refused():
    with pytest.raises(AppError, match="over"):
        validate_app(app(view=[{"type": "text", "text": "x" * 70_000}]))
    with pytest.raises(AppError, match="nested too deeply"):
        deep = "x"
        for _ in range(30):
            deep = [deep]
        validate_app(app(state={"n": deep}))


# ---- an instance ---------------------------------------------------------------------------------------------------------------------

def test_a_click_and_a_key_run_a_handler_with_values_from_the_frame():
    s = Screen("counter", counter())
    f = s.frame
    assert f["title"] == "T" and f["keys"] == ["+"] and f["error"] is None and f["rev"] == 1 and f["blocks"][0] == {"type": "display", "text": "0", "id": 0}
    assert f["blocks"][1]["items"][1] == {"label": "+10", "on_click": {"on": "inc", "with": [10]}}
    validate_payload({"title": f["title"], "blocks": f["blocks"]}, app=True)
    s.click("+10")
    s.press("+")
    assert s.inst.state["n"] == 11 and s.block(0)["text"] == "11" and s.frame["rev"] == 3
    assert s.frame["rev"] == s.frame["rev"]          # asking again changes nothing
    s.press("x", "F5", "", "ctrl+z")                  # a key the app does not map does nothing
    assert s.inst.state["n"] == 11


def test_a_frame_is_a_copy():
    s = Screen("counter", counter())
    f = s.frame
    f["blocks"][1]["items"][0]["on_click"]["with"] = [10 ** 6]
    f["blocks"][0]["id"] = 77
    s.click("+1")
    assert s.inst.state["n"] == 1


def test_stale_and_wrong_events_are_ignored_and_change_nothing():
    s = Screen("counter", counter())
    rev = s.frame["rev"]
    for _ in range(12):
        s.click("+1")
    assert s.inst.state["n"] == 12
    cases = [{"rev": rev}, {"rev": 999}, {"rev": -1}, {"rev": True}, {"rev": None}, {"rev": "1"}, {"rev": 1.0}, {"rev": [1]}, {"rev": {}}]
    for c in cases:
        assert s.inst.event(**c, block=1, item=0) == []
    cur = s.frame["rev"]
    for kw in [{"block": 9}, {"block": -1}, {"block": True}, {"block": "1"}, {"block": None}, {"block": 1.0}, {"block": [1]}, {"block": 0}, {"block": 1, "item": -1},
               {"block": 1, "item": 2}, {"block": 1, "item": True}, {"block": 1, "item": "0"}, {"block": 1, "item": None}, {"block": 1, "item": 1.0}, {"block": 1, "item": 10 ** 30},
               {"key": 5}, {"key": ["+"]}, {"key": None, "block": None}, {"key": "nope"}]:
        assert s.inst.event(cur, **kw) == []
    assert s.inst.state["n"] == 12 and s.frame["error"] is None and s.frame["rev"] == cur
    s.inst.event(cur, block=1, item=1)
    assert s.inst.state["n"] == 22


def test_only_the_last_eight_frames_can_be_answered():
    s = Screen("counter", counter())
    first = s.frame["rev"]
    for _ in range(8):
        s.click("+1")
    assert s.frame["rev"] == 9
    s.inst.event(first, block=1, item=0)
    assert s.inst.state["n"] == 8
    old = s.frame["rev"] - 7
    s.inst.event(old, block=1, item=0)
    assert s.inst.state["n"] == 9          # an old frame within the last eight still names the same callback


def test_a_handler_that_fails_changes_nothing_and_shows_in_the_frame():
    d = app(state={"a": 1, "b": 1}, on={"go": {"do": [{"set": {"a": 2}}, {"set": {"b": "=1 / 0"}}]}, "fine": {"do": [{"set": {"a": "=a + 1"}}]}},
            view=[{"type": "text", "text": "=str(a) + str(b)"}, {"type": "buttons", "items": [{"label": "go", "on_click": {"on": "go"}}, {"label": "fine", "on_click": {"on": "fine"}}]}])
    s = Screen("x", d)
    s.click("go")
    f = s.frame
    assert s.inst.state == {"a": 1, "b": 1} and f["error"] == "handler go step 2 (set 'b'): division by zero; the expression is 1 / 0" and f["blocks"][0]["text"] == "11"
    s.click("fine")
    assert s.inst.state["a"] == 2 and s.frame["error"] is None       # the next good event clears it


def test_set_computes_all_values_from_the_state_before_the_step():
    d = app(state={"a": 1, "b": 2}, on={"swap": {"do": [{"set": {"a": "=b", "b": "=a"}}]}, "two": {"do": [{"set": {"a": "=a + 1"}}, {"set": {"b": "=a * 10"}}]}})
    inst = Instance("x", d)
    inst.start({})
    inst._call("swap", [], "event")
    assert inst.state == {"a": 2, "b": 1}
    inst._call("two", [], "event")
    assert inst.state == {"a": 3, "b": 30}


def test_if_then_else_and_the_effects_of_a_handler():
    d = app(state={"f": "a.txt", "out": "", "go": True},
            on={"all": {"args": ["w"], "do": [{"if": "=go", "then": [{"run": "wc {f}"}, {"run": "cat {f}", "into": "out"}], "else": [{"run": "no"}]},
                                              {"ask": "why {w}"}, {"open": "calc"}, {"close": True}]},
                "ready": {"args": ["v"], "do": [{"set": {"f": "=upper(out)"}}]}})
    inst = Instance("x", d)
    inst.start({})
    got = inst._call("all", ["now"], "event")
    assert got == [Effect("run", "wc a.txt")]      # it stops at a visible line: what is behind it (the rest of the `if`, then the steps after it) waits until the line has run
    assert inst.resume(got[0].then) == [Effect("read", "cat a.txt", "out"), Effect("ask", "why now"), Effect("open", "calc"), Effect("close")]
    assert inst.result("out", "line\x01\nx\ttab") == [] and inst.state["out"] == "line\nx\ttab" and inst.state["f"] == "LINE\nX\tTAB"
    assert inst.result("f", "x") == [] and inst.state["f"] == "LINE\nX\tTAB"      # not an `into` variable
    assert inst.result("nope", "x") == [] and inst.result("out", 5) == [] and inst.result(["out"], "x") == []
    inst.state["go"] = False
    got = inst._call("all", ["w"], "event")
    assert got == [Effect("run", "no")] and inst.resume(got[0].then) == [Effect("ask", "why w"), Effect("open", "calc"), Effect("close")]
    assert inst.result("out", "x" * 20000) == [] and len(inst.state["out"]) == apps.TEXT_MAX


def test_a_command_slot_passes_shell_characters_as_one_word_and_still_cannot_carry_lists_or_a_second_command():
    d = app(state={"f": "x", "l": [1]}, on={"go": {"args": ["a"], "do": [{"run": "cat {a}"}]}, "lst": {"do": [{"run": "cat {l}"}]},
                                            "glued": {"args": ["a"], "do": [{"run": "cat x{a}"}]}})
    inst = Instance("x", d)
    inst.start({})
    for bad, word in (("a;b", '"a;b"'), ("a|b", '"a|b"'), ("a>b", '"a>b"'), ("a b; rm x", '"a b; rm x"'), ("a&b", '"a&b"'), ('a"b', '"a\\"b"'), ("pay #5 bill", '"pay #5 bill"'),
                      ("a\\b", '"a\\\\b"')):
        assert inst._call("go", [bad], "event") == [Effect("run", f"cat {word}")] and inst.frame()["error"] is None      # one word: no second command, no redirect
    assert inst._call("go", ["a\x01b"], "event") == [Effect("run", 'cat "a b"')]      # (the kernel's reading of the value makes a control character a space: one quoted word still)
    assert inst._call("glued", ["a;b"], "event") == [] and "not allowed in a command" in inst.frame()["error"]      # a quote cannot open in the middle of a word
    assert inst._call("glued", ["fine"], "event") == [Effect("run", "cat xfine")] and inst.frame()["error"] is None
    assert inst._call("go", ["fine.txt"], "event") == [Effect("run", "cat fine.txt")] and inst.frame()["error"] is None
    assert inst._call("lst", [], "event") == [] and "missing value" in inst.frame()["error"]
    assert inst._call("go", [], "event") == []        # a wrong number of values


def test_effects_per_event_are_capped():
    d = app(state={"n": 0}, on={"spam": {"do": [{"set": {"n": 1}}] + [{"open": "calc"}] * 9}, "ok": {"do": [{"open": "calc"}] * 8}})
    inst = Instance("x", d)
    inst.start({})
    assert inst._call("spam", [], "event") == [] and inst.state["n"] == 0 and "at most 8 effects" in inst.frame()["error"]
    assert len(inst._call("ok", [], "event")) == 8


def test_tick_reads_data_first_and_start_falls_back_to_the_tick_handler():
    d = app(state={"seen": [], "boots": 0}, data={"cpu": "host.cpu"}, tick=1000,
            on={"tick": {"do": [{"set": {"seen": "=push(seen, cpu.total, 3)"}}]}, "start": {"do": [{"set": {"boots": "=boots + 1"}}]}},
            view=[{"type": "text", "text": "=fmt(cpu.total, 0)"}])
    s = Screen("x", d, {"cpu": {"total": 10.0}})
    assert s.inst.state == {"seen": [], "boots": 1} and s.block(0)["text"] == "10"          # start ran, not tick
    for v in (20.0, 30.0, 40.0, 50.0):
        s.tick({"cpu": {"total": v}})
    assert s.inst.state["seen"] == [30.0, 40.0, 50.0] and s.block(0)["text"] == "50"
    s.tick({})                                          # no value for the binding: None, not an error
    assert s.block(0)["text"] == "-" and s.frame["error"] is None and s.inst.state["seen"] == [40.0, 50.0, None]
    d2 = copy.deepcopy(d)
    del d2["on"]["start"]
    s2 = Screen("x", d2, {"cpu": {"total": 10.0}})
    assert s2.inst.state["seen"] == [10.0]               # no start handler: the tick handler runs once at open


def test_data_from_a_source_is_made_plain_before_an_app_sees_it():
    d = app(data={"x": "host.cpu"}, tick=1000, view=[{"type": "text", "text": "=x.name"}, {"type": "text", "text": "=len(x.cores)"}])
    nasty = {"total": float("nan"), "cores": [float("inf"), 10 ** 40, (1, 2), "y" * 100_000, object()], "name": "n" * 20000, 5: "int key", "deep": None}
    inst = Instance("x", d)
    inst.start({"x": nasty})
    assert inst.data["x"]["total"] is None and inst.data["x"]["cores"][0] is None and inst.data["x"]["cores"][1] == 1e40 and inst.data["x"]["cores"][2] == [1, 2]
    assert len(inst.data["x"]["cores"][3]) == apps.TEXT_MAX and inst.data["x"]["cores"][4] is None and 5 not in inst.data["x"]
    assert inst.frame()["error"] is None
    inst2 = Instance("x", app(data={"x": "host.procs"}, tick=1000, view=[{"type": "text", "text": "=len(x)"}]))
    deep = []
    for _ in range(50):
        deep = [deep]
    inst2.tick({"x": deep})
    assert inst2.frame()["error"] is None
    inst2.tick({"x": list(range(5000))})
    assert len(inst2.data["x"]) == 1000 and inst2.frame()["blocks"][0]["text"] == "1000"


def test_hot_reload_keeps_the_state_that_still_fits():
    d = app(state={"keep": 5, "retype": 7, "gone": 1, "txt": "hello", "l": [1, 2]}, data={"cpu": "host.cpu", "mem": "tmk.telemetry"}, tick=1000,
            view=[{"type": "text", "text": "=str(keep) + str(retype)"}])
    inst = Instance("x", d)
    inst.start(sample(d))
    inst.state.update(keep=50, retype=70, gone=10, txt="changed", l=[9])
    new = app(state={"keep": 1, "retype": "now text", "txt": "default", "l": [], "added": 3}, data={"cpu": "host.cpu", "mem": "tmk.stats"}, tick=1000,
              view=[{"type": "text", "text": "=str(keep) + retype + str(added)"}])
    inst.replace(new)
    assert inst.state == {"keep": 50, "retype": "now text", "txt": "changed", "l": [9], "added": 3}
    assert inst.data["cpu"] == SOURCES["host.cpu"] and inst.data["mem"] is None      # same source keeps its value, a changed one starts anew
    f = inst.frame()
    assert f["blocks"][0]["text"] == "50now text3" and f["error"] is None
    with pytest.raises(AppError):
        inst.replace(app(view=[]))
    assert inst.state["keep"] == 50 and inst.frame()["blocks"][0]["text"] == "50now text3"      # a refused replacement leaves the app as it was
    assert inst.event(f["rev"] - 1, block=0) == []                                      # a frame of the old definition cannot be answered


def test_a_new_definition_answers_no_event_of_the_old_frame():
    s = Screen("counter", counter())
    old = s.frame["rev"]
    s.inst.replace(counter())
    assert s.inst.event(old, block=1, item=0) == [] and s.inst.state["n"] == 0
    assert s.frame["rev"] > old


def test_a_frame_that_cannot_be_drawn_says_so_and_does_not_raise():
    d = app(state={"v": 0}, on={"set": {"do": [{"set": {"v": "=1"}}]}},
            view=[{"type": "text", "text": "=1 / v"}, {"type": "buttons", "items": [{"label": "z", "on_click": {"on": "set"}}]}])
    s = Screen("x", d)
    f = s.frame
    assert f["error"] == 'cannot draw this app: view.0 (text) "text": division by zero; the expression is 1 / v'
    assert f["blocks"][0]["type"] == "text" and f["blocks"][0]["tone"] == "err" and f["title"] == "T"
    d2 = app(view=[{"type": "chart", "kind": "bar", "labels": ["a"], "series": [{"name": "s", "values": [None]}]}])
    f = Instance("x", d2).frame()
    assert "cannot draw this app" in f["error"] and "finite number" in f["error"]
    d3 = app(title="=1", view=[{"type": "text", "text": "x"}])
    assert Instance("name", d3).frame()["title"] == "name"


def test_show_hides_a_block_and_ids_stay_the_templates_places():
    d = app(state={"on": False}, on={"flip": {"do": [{"set": {"on": "=not on"}}]}},
            view=[{"type": "text", "text": "a", "show": "=on"}, {"type": "buttons", "items": [{"label": "flip", "on_click": {"on": "flip"}}]}, {"type": "text", "text": "c", "show": "=on"}])
    s = Screen("x", d)
    assert [b["id"] for b in s.frame["blocks"]] == [1]
    s.click("flip")
    assert [b["id"] for b in s.frame["blocks"]] == [0, 1, 2]
    d["view"][1]["show"] = "=False"
    assert Instance("x", {**d, "view": [{"type": "text", "text": "a", "show": "=False"}]}).frame()["blocks"] == [{"type": "text", "text": "(nothing to show)", "id": 0}]


def test_text_values_that_are_numbers_or_none_show_as_text():
    d = app(state={"z": None}, view=[{"type": "text", "text": "=z"}, {"type": "display", "text": "=3.0", "sub": "=0.1 + 0.2"},
                                     {"type": "meters", "items": [{"label": "=7", "value": None, "text": "=z"}]},
                                     {"type": "table", "columns": ["a", "b"], "rows": [["=z", "=2"]]},
                                     {"type": "chart", "kind": "bar", "labels": {"each": "=[1, 2.5, None]", "item": "=it"}, "series": [{"name": "=5", "values": [1, 2, 3]}]}])
    f = Instance("x", d).frame()
    assert f["error"] is None
    assert [b.get("text") for b in f["blocks"][:2]] == ["-", "3"] and f["blocks"][1]["sub"] == "0.3" and f["blocks"][2]["items"][0] == {"label": "7", "value": None, "text": "-"}
    assert f["blocks"][3]["rows"] == [["-", 2]] and f["blocks"][4]["labels"] == ["1", "2.5", "-"] and f["blocks"][4]["series"][0]["name"] == "5"


def test_each_makes_lists_and_is_capped_and_pays_fuel():
    d = app(data={"c": "host.cpu"}, view=[{"type": "meters", "items": {"each": "=c.cores", "item": {"label": '="C" + str(i)', "value": "=it / 100"}}}])
    s = Screen("x", d, {"c": {"cores": list(range(0, 100, 10))}})
    assert [m["label"] for m in s.of("meters")[0]["items"]] == [f"C{i}" for i in range(10)] and s.of("meters")[0]["items"][3]["value"] == 0.3
    s.inst.tick({"c": {"cores": [1] * 500}})
    assert len(s.of("meters")[0]["items"]) == apps.EACH_MAX
    s.inst.tick({"c": None})
    assert s.of("meters")[0]["items"] == []
    # a template nested in a template cannot multiply without paying
    big = app(state={"l": list(range(200))}, view=[{"type": "text", "text": {"each": "=l", "item": {"each": "=l", "item": {"each": "=l", "item": "x"}}}}])
    f = Instance("x", big).frame()
    assert f["error"] and "too much work" in f["error"]


def test_table_row_and_form_values_come_from_our_own_copy():
    d = app(state={"picked": "", "q": "", "n": 0, "ok": False, "kind": ""},
            on={"pick": {"args": ["pid", "who"], "do": [{"set": {"picked": '=str(pid) + ":" + who'}}]},
                "send": {"args": ["a", "b", "c", "e"], "do": [{"set": {"q": "=a", "n": "=b", "ok": "=c", "kind": "=e"}}]}},
            view=[{"type": "table", "columns": ["pid", "name"], "rows": [[1, "a"], [2, "b"], [3, "c"]], "on_row": {"on": "pick", "with": ["=row[0]", "=upper(row[1])"]}},
                  {"type": "form", "fields": [{"name": "name", "type": "text"}, {"name": "amt", "type": "number"}, {"name": "flag", "type": "checkbox"},
                                              {"name": "sel", "type": "select", "options": ["x", "y"]}],
                   "submit": {"on": "send", "with": ["=name", "=amt", "=flag", "=sel"]}}])
    s = Screen("x", d)
    f = s.frame
    assert f["blocks"][0]["on_row"] == {"on": "pick"} and f["blocks"][1]["submit"] == {"on": "send"}
    inst = s.inst
    inst.event(f["rev"], block=0, item=2)
    assert inst.state["picked"] == "3:C"
    inst.state["picked"] = ""
    for item in (-1, 3, True, "1", None, 1.5, 10 ** 20):
        inst.event(f["rev"], block=0, item=item)
        assert inst.state["picked"] == ""
    inst.event(f["rev"], block=1, values={"name": "bob\x1b[31m\n", "amt": 5, "flag": True, "sel": "y"})
    assert inst.state["q"] == "bob[31m" and inst.state["n"] == 5 and inst.state["ok"] is True and inst.state["kind"] == "y"
    inst.event(f["rev"], block=1, values={"name": "x" * 5000, "amt": "7", "flag": "yes", "sel": "z"})
    assert len(inst.state["q"]) == 400 and inst.state["n"] is None and inst.state["ok"] is False and inst.state["kind"] == "x"
    for junk in (None, "x", [1], 5, {"name": ["a"], "amt": float("nan"), "flag": 1, "sel": {"a": 1}}, {"amt": 10 ** 30}):
        inst.event(f["rev"], block=1, values=junk)
        assert inst.state["q"] == "" and inst.state["n"] is None and inst.state["ok"] is False and inst.state["kind"] == "x"


def test_a_with_expression_that_fails_shows_in_the_window():
    d = app(on={"go": {"args": ["a"], "do": []}}, view=[{"type": "table", "columns": ["a"], "rows": [[1]], "on_row": {"on": "go", "with": ["=1 / (row[0] - 1)"]}}])
    s = Screen("x", d)
    assert s.inst.event(s.frame["rev"], block=0, item=0) == [] and "division by zero" in s.frame["error"]


# ---- hostile definitions --------------------------------------------------------------------------------------------------------------

def hammer(defn, label, times, **kw):
    s = Screen("x", defn)
    for _ in range(times):
        s.click(label)
    return s


def test_a_state_that_doubles_stops_growing_and_the_app_stays_alive():
    d = app(state={"s": "x"}, on={"grow": {"do": [{"set": {"s": "=s + s"}}]}, "reset": {"do": [{"set": {"s": "x"}}]}},
            view=[{"type": "text", "text": "=len(s)"}, {"type": "buttons", "items": [{"label": "grow", "on_click": {"on": "grow"}}, {"label": "reset", "on_click": {"on": "reset"}}]}])
    s = hammer(d, "grow", 200)
    n = s.inst.state["s"]
    assert 4096 <= len(n) <= apps.TEXT_MAX and "at most 8192 characters" in s.frame["error"]
    assert len(json.dumps(s.inst.state)) < apps.STATE_MAX
    s.click("reset")
    assert s.inst.state["s"] == "x" and s.frame["error"] is None


def test_lists_that_hold_themselves_or_grow_are_cut_by_the_state_bound():
    d = app(state={"l": [], "t": ["x"]}, on={"self": {"do": [{"set": {"l": "=push(l, l, 1000)"}}]}, "wide": {"do": [{"set": {"t": "=push(t, join(t, ''), 1000)"}}]},
                                            "dbl": {"do": [{"set": {"t": "=t + t"}}]}},
            view=[{"type": "buttons", "items": [{"label": "self", "on_click": {"on": "self"}}, {"label": "wide", "on_click": {"on": "wide"}}, {"label": "dbl", "on_click": {"on": "dbl"}}]}])
    for label in ("self", "wide", "dbl"):
        s = Screen("x", d)
        t = time.time()
        for _ in range(3000):
            s.click(label) if _ < 600 else None
        assert time.time() - t < 20
        assert len(json.dumps(s.inst.state)) <= apps.STATE_MAX and s.frame["error"], label


def test_a_handler_cannot_reach_another_handler_or_loop():
    # there is no step that calls a handler; the only ways back in are `ready` (set/if only) and the clock (set/if/read only)
    for bad in ({"ready": {"do": [{"run": "ls", "into": "o"}]}}, {"ready": {"do": [{"open": "x"}]}}, {"tick": {"do": [{"run": "ls"}]}}, {"tick": {"do": [{"call": "tick"}]}},
                {"x": {"do": [{"on": "x"}]}}, {"x": {"do": [{"set": {"o": "=call('x')"}}]}}):
        with pytest.raises(AppError):
            validate_app(app(state={"o": ""}, on=bad))
    d = app(state={"o": "", "n": 0}, tick=250, on={"tick": {"do": [{"run": "ls", "into": "o"}]}, "ready": {"do": [{"set": {"n": "=n + 1"}}]}})
    inst = Instance("x", d)
    assert inst.start({}) == [Effect("read", "ls", "o")]
    assert inst.result("o", "a") == [] and inst.state["n"] == 1          # the answer sets state and stops there: no new effect


def test_ids_rows_and_keys_from_a_hostile_client_never_raise():
    s = Screen("x", counter())
    inst, rev = s.inst, s.frame["rev"]
    weird = [None, True, -1, 0, 1, 2 ** 70, 1.5, float("nan"), "0", "", "x" * 10000, [], [0], {}, {"a": 1}, (0,), b"x", object()]
    for rev_ in weird + [rev]:
        for block in weird:
            for item in weird[:12]:
                inst.event(rev_, block=block, item=item, values=item)
        inst.event(rev_, key=rev_)
    for k in weird:
        inst.event(rev, key=k)
    assert s.frame["error"] is None
    assert inst.state["n"] >= 0


def test_a_clock_handler_error_does_not_hide_a_click_error_and_clears_itself():
    d = app(state={"n": 0, "bad": False}, data={"c": "host.cpu"}, tick=1000,
            on={"tick": {"do": [{"set": {"n": "=n + 1 / (0 if bad else 1)"}}]}, "flip": {"do": [{"set": {"bad": "=not bad"}}]}, "boom": {"do": [{"set": {"n": "=1 / 0"}}]}},
            view=[{"type": "text", "text": "=n"}, {"type": "buttons", "items": [{"label": "flip", "on_click": {"on": "flip"}}, {"label": "boom", "on_click": {"on": "boom"}}]}])
    s = Screen("x", d, {})
    s.tick({})
    assert s.frame["error"] is None and s.inst.state["n"] == 2
    s.click("flip")
    s.tick({})
    assert s.frame["error"].startswith("handler tick step 1 (set 'n'): division by zero") and s.inst.state["n"] == 2          # a failing tick changes nothing
    s.click("flip")
    s.tick({})
    assert s.frame["error"] is None and s.inst.state["n"] == 3
    s.click("boom")
    s.tick({})
    assert "division by zero" in s.frame["error"]                                         # a tick that works does not hide an error of a click


def test_an_expression_that_is_too_expensive_in_a_frame_is_an_error_not_a_stall():
    d = app(state={"l": list(range(1000))}, view=[{"type": "text", "text": "=len(sort(sort(sort(sort(sort(l, 0), 0), 0), 0), 0))"},
                                               {"type": "text", "text": {"each": "=l", "item": "=sum(l)"}}])
    t = time.time()
    f = Instance("x", d).frame()
    assert time.time() - t < 1 and ("too much work" in f["error"] or "steps of work" in f["error"])


def test_the_state_cap_is_checked_after_every_event_and_by_replace():
    d = app(state={"l": ["x" * 4000] * 10}, on={"more": {"do": [{"set": {"l": "=l + l"}}]}})
    inst = Instance("x", d)
    inst.start({})
    inst._call("more", [], "event")
    assert len(inst.state["l"]) == 10 and "at most 64 KB" in inst.frame()["error"]
    with pytest.raises(AppError, match="over"):
        validate_app(app(state={"l": ["x" * 4000] * 20}))


# ---- the trial -----------------------------------------------------------------------------------------------------------------------

def test_trial_finds_what_only_shows_with_a_missing_value_or_a_click():
    assert trial(counter()) == []
    assert trial(app(view=[])) and "view" in trial(app(view=[]))[0]
    none_only = app(data={"c": "host.cpu"}, view=[{"type": "text", "text": "=c.cores[0] + 1 if c else 1 / 0"}])
    assert trial(none_only) == ['with no data: drawn: cannot draw this app: view.0 (text) "text": division by zero; the expression is c.cores[0] + 1 if c else 1 / 0']
    sample_only = app(data={"c": "host.cpu"}, view=[{"type": "text", "text": "=1 / 0 if c else 'x'"}])
    assert any(p.startswith("with sample data") and "division by zero" in p for p in trial(sample_only))
    click_only = app(state={"n": 0}, on={"go": {"do": [{"set": {"n": "=1 / 0"}}]}}, keys={"g": ["go"]},
                     view=[{"type": "buttons", "items": [{"label": "go", "on_click": {"on": "go"}}]}])
    got = trial(click_only)
    assert any("block 0 item 0" in p for p in got) and any("key g" in p for p in got)
    broken_frame = app(view=[{"type": "meters", "items": [{"label": "x", "value": 2}]}])
    assert any("meter value" in p for p in trial(broken_frame))
    tick_bad = app(state={"n": 0}, tick=1000, on={"tick": {"do": [{"set": {"n": "=n + 'x'"}}]}})
    assert any(p.startswith("with sample data: drawn: handler tick step 1 (set 'n'): cannot use +") for p in trial(tick_bad))
    tick_late = app(state={"n": 0}, tick=1000, on={"tick": {"do": [{"set": {"n": "=n + 1"}}]}}, view=[{"type": "text", "text": "=1 / (2 - n)"}])
    late = 'cannot draw this app: view.0 (text) "text": division by zero; the expression is 1 / (2 - n)'
    assert trial(tick_late) == [f"with sample data: ticked: {late}", f"with no data: ticked: {late}"]
    ready_bad = app(state={"o": ""}, tick=1000, on={"tick": {"do": [{"run": "ls", "into": "o"}]}, "ready": {"do": [{"set": {"o": "=1 / 0"}}]}})
    assert any("result of o" in p for p in trial(ready_bad))
    assert len(trial(app(state={"n": 0}, on={"go": {"do": [{"set": {"n": "=1 / 0"}}]}}, keys={str(c): ["go"] for c in range(10)}))) <= 8


def test_trial_runs_nothing_and_does_not_change_the_definition():
    d = app(state={"n": 0}, on={"go": {"do": [{"run": "rm x"}, {"open": "calc"}, {"set": {"n": 1}}]}}, view=[{"type": "buttons", "items": [{"label": "go", "on_click": {"on": "go"}}]}])
    before = json.dumps(d)
    assert trial(d) == [] and json.dumps(d) == before


# ---- the apps that ship ----------------------------------------------------------------------------------------------------------------

def test_the_bundled_apps_are_valid_and_pass_the_trial():
    notes = []
    b = bundled(notes)
    assert sorted(b) == ["brains", "calc", "calls", "layers", "security", "sysmon", "telemetry"] and notes == []
    for name, d in b.items():
        assert validate_app(d) is d and trial(d) == [], name
        assert len(json.dumps(d)) < 20_000 and d["title"] and d["about"] and d["window"]
    assert bindings(b["calc"]) == {} and "tick" not in b["calc"] and b["sysmon"]["tick"] == 1000
    assert set(bindings(b["sysmon"]).values()) == {"host.cpu", "host.mem", "host.disk", "host.net", "host.procs", "host.gpu", "host.info"}
    assert set(bindings(b["telemetry"]).values()) == {"tmk.telemetry", "tmk.stats"} and set(bindings(b["security"]).values()) == {"/etc/security/level"}
    assert not any("host." in json.dumps(b[n]) for n in ("calc", "telemetry"))


def test_bundled_skips_damaged_files_with_a_note_and_rereads_only_changed_ones(tmp_path, monkeypatch):
    for f in apps.PACK_DIR.glob("*.json"):
        shutil.copy(f, tmp_path / f.name)
    (tmp_path / "broken.json").write_text("{not json")
    (tmp_path / "wrongname.json").write_text(json.dumps({"name": "Bad Name", "def": counter()}))
    (tmp_path / "baddef.json").write_text(json.dumps({"name": "baddef", "def": {"title": "x"}}))
    (tmp_path / "extra.json").write_text(json.dumps({"name": "extra", "def": counter(), "more": 1}))
    (tmp_path / "bytes.json").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "list.json").write_text("[1]")
    monkeypatch.setattr(apps, "PACK_DIR", tmp_path)
    monkeypatch.setattr(apps, "_seen", {})
    notes = []
    b = bundled(notes)
    assert sorted(b) == ["brains", "calc", "calls", "layers", "security", "sysmon", "telemetry"] and len(notes) == 6 and all(n.startswith("app file skipped, ") for n in notes)
    assert any("broken.json" in n for n in notes) and any("baddef.json" in n and "needs 'view'" in n for n in notes) and any("extra.json" in n for n in notes)
    assert bundled() == b                                   # no notes list: still fine
    reads = []
    real = apps._load
    monkeypatch.setattr(apps, "_load", lambda f: reads.append(f.name) or real(f))
    bundled()
    assert reads == []                                       # nothing changed: nothing read
    (tmp_path / "extra.json").write_text(json.dumps({"name": "extra", "def": counter()}))
    os.utime(tmp_path / "extra.json", (1, 1))
    assert "extra" in bundled() and reads == ["extra.json"]
    (tmp_path / "extra.json").unlink()
    assert "extra" not in bundled()
    monkeypatch.setattr(apps, "PACK_DIR", tmp_path / "missing")
    assert bundled() == {}


# ---- the calculator, as a user uses it ----------------------------------------------------------------------------------------------------

CALC = bundled()["calc"]


def calc():
    return Screen("calc", CALC)


def shown(s):
    b = s.frame["blocks"][0]
    return b["text"], b["sub"]


def clicks(s, text):
    for ch in text.replace(" ", ""):
        s.click({"-": "−", "*": "×", "/": "÷", "C": "AC", "<": "⌫", "~": "±"}.get(ch, ch))
    return shown(s)[0]


@pytest.mark.parametrize("keys, shows", [
    ("0", "0"), ("7", "7"), ("007", "7"), ("12345", "12345"), ("1.5", "1.5"), (".5", "0.5"), ("1.2.3", "1.23"), ("12<", "1"), ("1<<<", "0"), ("<", "0"),
    ("1+2=", "3"), ("12+3=", "15"), ("9-4=", "5"), ("3*4=", "12"), ("8/2=", "4"), ("1-5=", "-4"), ("2+3*4=", "20"), ("2+3+4+5=", "14"), ("10/4=", "2.5"),
    ("0.1+0.2=", "0.3"), ("0.1*3=", "0.3"), ("1/3=", "0.3333333333"), ("2/3=", "0.6666666667"), ("0.7+0.1=", "0.8"), ("1.1+2.2=", "3.3"),
    ("2+3==", "8"), ("2+3===", "11"), ("2*3==", "18"), ("10-1==", "8"), ("2+3=7=", "10"), ("2+3=+4=", "9"), ("5=", "5"), ("=", "0"),
    ("5+", "5"), ("5+3", "3"), ("5+3+", "8"), ("5+3*", "8"), ("5+*3=", "15"), ("5+-3=", "2"), ("5+=", "10"), ("5*=", "25"), ("9/=", "1"),
    ("200+10%=", "220"), ("200*10%=", "4000"), ("50%", "0.5"), ("5~", "-5"), ("5~~", "5"), ("0~", "0"), ("5~+3=", "-2"), ("5+3~=", "2"), ("12~<", "-1"), ("12~<<", "0"),
    ("1/0=", "Error"), ("0/0=", "Error"), ("1/0=7", "7"), ("1/0=.", "0."), ("1/0=+", "Error"), ("1/0=<", "Error"), ("1/0=~", "Error"), ("1/0=%", "0"), ("1/0=5+1=", "6"),
    ("1/0=C", "0"), ("1+1/0+5=", "5"), ("123456789012345", "123456789012345"), ("1234567890123456", "123456789012345"),
    ("999999999999999*999999999999999=", "9.99999999999998e+29"), ("5C", "0"), ("5+3C", "0"), ("5+3C=", "0"), ("5+3C4=", "4"), ("2+3=C7", "7"),
])
def test_calculator_by_clicks(keys, shows):
    s = calc()
    assert clicks(s, keys) == shows
    assert s.frame["error"] is None


def test_calculator_error_chain_and_recovery_in_detail():
    s = calc()
    assert clicks(s, "5/0=") == "Error" and shown(s)[1] == "5 ÷ 0 =" and s.frame["blocks"][0]["tone"] == "err"
    assert clicks(s, "7") == "7" and s.frame["blocks"][0]["tone"] is None and shown(s)[1] == ""
    assert clicks(s, "+2=") == "9"
    s = calc()
    for _ in range(60):                                   # multiplying past 1e99 is an Error, never an exception
        clicks(s, "9999999999*")
        if shown(s)[0] == "Error":
            break
    assert shown(s)[0] == "Error" and s.frame["error"] is None
    assert clicks(s, "3+4=") == "7"


def test_calculator_sub_line_shows_the_pending_operation_and_history_the_last_results():
    s = calc()
    clicks(s, "12+3")
    assert shown(s) == ("3", "12 +")
    clicks(s, "=")
    assert shown(s) == ("15", "12 + 3 =") and len(s.frame["blocks"]) == 4 and "History\n12 + 3 = 15" == s.frame["blocks"][2]["text"]
    for n in range(2, 9):
        clicks(s, f"C{n}*{n}=")
    h = s.frame["blocks"][2]["text"].split("\n")
    assert h[0] == "History" and len(h) == 7 and h[1] == "8 × 8 = 64" and h[2] == "7 × 7 = 49" and h[-1] == "3 × 3 = 9"
    s.click("Clear history")
    assert len(s.frame["blocks"]) == 2 and shown(s)[0] == "64"
    clicks(s, "C1+1=")
    assert s.frame["blocks"][2]["text"] == "History\n1 + 1 = 2"


def test_calculator_with_the_keyboard():
    s = calc()
    s.press(*"7*8")
    s.press("enter")
    assert shown(s)[0] == "56"
    s.press("c", *"1,5", "+", "2", "=")
    assert shown(s)[0] == "3.5"
    s.press("delete", "5", "/", "0", "enter")
    assert shown(s)[0] == "Error"
    s.press("9", "backspace", "n", "x", "3", "-", "1", "enter")
    assert shown(s)[0] == "-1" or shown(s)[0] == "0"
    s.press("c", "2", "+", "3", "enter", "enter")
    assert shown(s)[0] == "8"
    s.press("c", "5", "0", "+", "1", "0", "%", "=")
    assert shown(s)[0] == "55"
    for k in ("0123456789.,+-*x/=%n") + "":
        assert k in s.frame["keys"]
    assert {"enter", "backspace", "delete", "c"} <= set(s.frame["keys"])
    assert s.frame["error"] is None


def test_calculator_clicks_and_keys_agree_on_a_longer_session():
    a, b = calc(), calc()
    script = "12.5*4=-8+0.5*2=/3=="
    keyname = {"*": "*", "-": "-", "/": "/", "=": "enter"}
    for ch in script:
        clicks(a, ch)
        b.press(keyname.get(ch, ch))
    assert shown(a) == shown(b) and a.inst.state == b.inst.state


def test_calculator_never_leaves_the_frame_or_the_state_in_a_bad_shape():
    rnd = random.Random(7)
    s = calc()
    labels = [str(n) for n in range(10)] + [".", "+", "−", "×", "÷", "=", "%", "±", "⌫", "AC"]
    for _ in range(1500):
        s.click(rnd.choice(labels))
        if rnd.random() < 0.3:
            s.press(rnd.choice("0123456789.+-*/%n=") if rnd.random() < 0.9 else "backspace")
        f = s.frame
        assert f["error"] is None, f
        assert len(shown(s)[0]) <= 40
    assert len(json.dumps(s.inst.state)) < 2000


# ---- the system monitor ---------------------------------------------------------------------------------------------------------------------

SYSMON = bundled()["sysmon"]


def reading(k, cores=4, procs=6):
    """One tick of changing host data."""
    cores_ = [(k * 13 + c * 29) % 101 for c in range(cores)]
    return {"dcpu": {"total": sum(cores_) / cores, "cores": cores_, "load": [0.5 + k / 10, 0.4, 0.3], "freq": 3000.0 + k, "name": "cpu"},
            "dmem": {"total": 16 * 2 ** 30, "used": (4 + k % 5) * 2 ** 30, "available": 8 * 2 ** 30, "percent": 25.0 + k % 50, "swap_total": 2 ** 31,
                     "swap_used": k * 2 ** 20, "swap_percent": min(k, 100) / 2},
            "ddisk": {"total": 10 ** 12, "used": 4 * 10 ** 11, "percent": 40.0, "read": k * 10_000, "write": k * 5_000},
            "dnet": {"up": k * 1000, "down": k * 90_000, "sent": 10 ** 9 + k, "received": 10 ** 10 + k},
            "dprocs": [[100 + p, ["init", "tmk", "firefox", "bash", "Xorg", "kworker"][p % 6] + (str(p) if p >= 6 else ""), (p * 7 + k) % 40 + 0.5, (p * 37 + k) * 1_000_000]
                       for p in range(procs)],
            "dgpu": {"name": "RTX", "percent": 30.0 + k, "mem_used": 3 * 2 ** 30, "mem_total": 24 * 2 ** 30, "temp": 55.0, "power": 150.0},
            "dinfo": {"name": "box", "system": "Linux", "uptime": 1000 + k}}


def by_type(s):
    return {b["type"]: [x for x in s.frame["blocks"] if x["type"] == b["type"]] for b in s.frame["blocks"]}


def table_rows(s):
    return s.of("table")[0]["rows"]


def test_sysmon_over_several_ticks_with_changing_data():
    s = Screen("sysmon", SYSMON, reading(0), clock=iter(range(100, 100000)).__next__)
    f = s.frame
    assert f["error"] is None and f["title"] == "System monitor"
    texts = [b["text"] for b in f["blocks"] if b["type"] in ("text", "display")]
    assert texts[0].startswith("box   up 16m 40s") and any(t.startswith("CPU ") for t in texts) and any(t.startswith("MEM ") for t in texts)
    for k in range(1, 90):
        s.tick(reading(k))
        assert s.frame["error"] is None
    st = s.inst.state
    assert len(st["hcpu"]) == len(st["htimes"]) == len(st["hdown"]) == 60            # a history keeps the last 60 readings
    charts = s.of("chart")
    assert len(charts) == 3 and all(len(c["labels"]) == 60 for c in charts) and charts[0]["max"] == 100 and charts[1]["series"][0]["name"] == "down KB/s"
    assert charts[1]["series"][0]["values"][-1] == round(89 * 90_000 / 1024, 1)
    meters = s.of("meters")
    assert [m["label"] for m in meters[0]["items"]] == ["C0", "C1", "C2", "C3"] and all(0 <= m["value"] <= 1 for m in meters[0]["items"])
    assert [m["label"] for m in meters[1]["items"]] == ["Mem", "Swap", "Disk"] and [m["label"] for m in meters[2]["items"]] == ["GPU", "VRAM"]
    assert meters[1]["items"][0]["text"].endswith("/ 16 GB")
    d = {b["text"].split(" ")[0]: b for b in s.of("display")}
    assert d["NET"]["text"] == "NET ↓ 7.6 MB/s" and d["NET"]["sub"].startswith("↑ 87 KB/s") and d["DISK"]["text"] == "DISK R 869 KB/s"
    assert s.frame["rev"] > 60 and len(s.inst._frames) == 8


def test_sysmon_process_table_sorts_by_cpu_memory_and_name_and_filters():
    s = Screen("sysmon", SYSMON, reading(0))
    cpu = [r[2] for r in table_rows(s)]
    assert cpu == sorted(cpu, key=float, reverse=True) and table_rows(s)[0][3].endswith("MB") and len(table_rows(s)) == 6
    s.click("MEM")
    mem = [r[3] for r in table_rows(s)]
    assert [r[0] for r in table_rows(s)] == [105, 104, 103, 102, 101, 100] and mem[0] == "176 MB"
    assert [b["tone"] for b in s.of("buttons")[0]["items"]] == [None, None, "accent", None]
    s.click("NAME")
    names = [r[1] for r in table_rows(s)]
    assert names == sorted(names) and s.inst.state["sortcol"] == 1 and s.inst.state["desc"] is False
    s.click("CPU")
    assert s.inst.state["sortcol"] == 2 and s.inst.state["desc"] is True
    form = s.of("form")[0]
    s.inst.event(s.frame["rev"], block=form["id"], values={"q": "  FIRE "})
    assert [r[1] for r in table_rows(s)] == ["firefox"] and s.inst.state["flt"] == "FIRE" and "name has FIRE" in [b["text"] for b in s.of("text")][-1]
    assert s.of("form")[0]["fields"][0]["value"] == "FIRE"
    s.inst.event(s.frame["rev"], block=form["id"], values={"q": "zzz"})
    assert table_rows(s) == [] and s.frame["error"] is None
    s.inst.event(s.frame["rev"], block=form["id"], values={"q": "x" * 500})
    assert len(s.inst.state["flt"]) == 40
    s.press("x")
    assert s.inst.state["flt"] == "" and len(table_rows(s)) == 6
    s.press("m")
    assert s.inst.state["sortcol"] == 3
    s.press("n")
    assert s.inst.state["sortcol"] == 1
    s.press("c")
    assert s.inst.state["sortcol"] == 2


def test_sysmon_shows_at_most_fifteen_rows_of_two_hundred_processes_and_many_cores():
    s = Screen("sysmon", SYSMON, reading(0, cores=64, procs=200))
    assert s.frame["error"] is None and len(table_rows(s)) == 15 and len(s.of("meters")[0]["items"]) == 64
    for k in range(1, 30):
        s.tick(reading(k, cores=64, procs=200))
        assert s.frame["error"] is None
    assert len(json.dumps(s.inst.state)) < apps.STATE_MAX
    s2 = Screen("sysmon", SYSMON, reading(0, cores=256, procs=200))
    assert s2.frame["error"] is None and len(s2.of("meters")[0]["items"]) == 200      # one block shows at most 200 items


def test_sysmon_pause_freezes_the_picture_and_resume_catches_up():
    s = Screen("sysmon", SYSMON, reading(0))
    s.tick(reading(1))
    s.click("Pause")
    before = s.frame
    assert s.inst.state["paused"] is True and "PAUSED" in before["blocks"][0]["text"] and s.of("buttons")[0]["items"][0]["label"] == "Resume"
    for k in range(2, 8):
        s.tick(reading(k))
    after = s.frame
    assert after["blocks"] == before["blocks"] and after["rev"] == before["rev"]       # not a pixel moved, not a new frame sent
    s.click("Resume")
    assert "PAUSED" not in s.frame["blocks"][0]["text"] and len(s.inst.state["hcpu"]) == 2
    s.tick(reading(8))
    assert len(s.inst.state["hcpu"]) == 3
    s.press("p")
    s.tick(reading(9))
    assert s.inst.state["paused"] is True and len(s.inst.state["hcpu"]) == 3
    s.press("space")
    assert s.inst.state["paused"] is False


def test_sysmon_with_no_data_at_all_and_with_parts_missing():
    s = Screen("sysmon", SYSMON, {})
    f = s.frame
    assert f["error"] is None and [b["type"] for b in f["blocks"]].count("meters") == 1          # no cores, no gpu: those blocks are left out
    assert f["blocks"][0]["text"] == "   up -" and s.of("display")[0]["text"] == "CPU -"
    for _ in range(5):
        s.tick({})
        assert s.frame["error"] is None
    assert all(m["value"] is None for m in s.of("meters")[0]["items"]) and table_rows(s) == []
    full = reading(1)
    for drop in ("dgpu", "dprocs", "dcpu", "dmem", "ddisk", "dnet", "dinfo"):
        s.tick({k: v for k, v in full.items() if k != drop})
        assert s.frame["error"] is None, drop
    s.tick({**full, "dcpu": {"total": None, "cores": [None, 5], "load": [], "freq": None, "name": None}, "dgpu": {"percent": None}, "dprocs": [[1, None, None, None], [], "x"]})
    assert s.frame["error"] is None


def test_sysmon_gpu_blocks_follow_the_gpu():
    s = Screen("sysmon", SYSMON, reading(0))
    n = len(s.frame["blocks"])
    s.tick({**reading(1), "dgpu": None})
    assert len(s.frame["blocks"]) == n - 2 and not any(b.get("text", "").startswith("GPU") for b in s.frame["blocks"])
    s.tick(reading(2))
    assert len(s.frame["blocks"]) == n


def test_sysmon_layout_works_in_a_narrow_window_and_a_wide_one():
    for w in (420, 1600):
        s = Screen("sysmon", SYSMON, reading(0))
        spans = [b.get("span", 12) for b in s.frame["blocks"]]
        row = 0
        for sp in spans:                      # rows of blocks are filled to 12 columns and never overflow
            row = row + sp if row + sp <= 12 else sp
            assert row <= 12
        assert w and max(len(b["text"]) for b in s.frame["blocks"] if b["type"] in ("display", "text")) < 60
        assert max(len(b.get("sub", "")) for b in s.frame["blocks"]) <= 45


# ---- telemetry ------------------------------------------------------------------------------------------------------------------------

TELEMETRY = bundled()["telemetry"]


def test_telemetry_shows_the_figures_of_tmk_itself():
    s = Screen("telemetry", TELEMETRY)
    f = s.frame
    assert f["error"] is None and [b["text"] for b in s.of("display")] == ["9500", "75%", "7"]
    assert [d["sub"] for d in s.of("display")] == ["tokens per second", "turns answered locally", "brain calls"]
    local, brain = s.of("meters")[0]["items"]
    assert local["value"] == 0.75 and brain["value"] == 0.25 and local["text"] == "12 turns"
    tokens, speed = s.of("chart")
    assert tokens["series"][0]["values"] == [1000, 2000, 3000, 4000, 5000] and len(tokens["labels"]) == 5 and speed["series"][0]["values"][0] == 9000
    ctx = s.of("meters")[1]["items"][0]
    assert ctx["text"] == "4.2M of 199M tokens" and round(ctx["value"], 3) == 0.021
    assert "session total 15,000" not in f["blocks"][-1]["text"] and "15000 tokens" in f["blocks"][-1]["text"]


def test_telemetry_follows_new_numbers_and_survives_empty_and_missing_ones():
    s = Screen("telemetry", TELEMETRY)
    t, st = copy.deepcopy(SOURCES["tmk.telemetry"]), copy.deepcopy(SOURCES["tmk.stats"])
    t.update(tok_s=12000, brain_calls=9, context_tokens=190_000_000)
    st["turns"].update(local=1, brain=3, local_pct=25)
    st["series"].append({"t": NOW, "tokens": None})
    s.tick({"tele": t, "snap": st})
    assert [b["text"] for b in s.of("display")] == ["12000", "25%", "9"] and s.of("meters")[0]["items"][0]["value"] == 0.25
    assert s.of("chart")[0]["series"][0]["values"][-1] == 0 and s.of("meters")[1]["items"][0]["tone"] == "warn" and s.frame["error"] is None
    s.tick({"tele": {}, "snap": {"turns": {"local": 0, "brain": 0, "local_pct": None}, "series": [], "speed": []}})
    assert s.frame["error"] is None and [b["text"] for b in s.of("display")] == ["-", "-", "-"] and s.of("meters")[0]["items"][0]["value"] is None
    s.tick({})
    assert s.frame["error"] is None and s.of("chart")[0]["labels"] == []


# ---- review of #27 (M1): a hostile value of any type in any place is a sentence, never another exception --------------------------------------
_WEIRD = [None, 1.5, "x", [], ["x"], [[]], {}, {"x": []}]


def _positions(v, path=()):
    yield path
    for k, x in (v.items() if isinstance(v, dict) else enumerate(v) if isinstance(v, list) else ()):
        yield from _positions(x, (*path, k))


def _put(v, path, new):
    if not path:
        return new
    out = copy.deepcopy(v)
    at = out
    for k in path[:-1]:
        at = at[k]
    at[path[-1]] = new
    return out


def test_validate_app_gives_a_sentence_for_any_value_of_any_type_in_any_place():
    form = {"title": "F", "state": {"a": 1, "out": ""}, "on": {"go": {"args": ["name"], "do": [{"set": {"a": "=a + 1"}}, {"run": "wc {a}", "into": "out"},
                                                                                              {"if": "=a > 1", "then": [{"close": True}], "else": [{"open": "x"}]}]}},
            "keys": {"g": ["go", "q"]}, "data": {"c": "host.cpu"},
            "view": [{"type": "form", "fields": [{"name": "name", "type": "select", "options": ["a"]}], "submit": {"on": "go", "with": ["=name"]}},
                     {"type": "table", "columns": ["a"], "rows": [[1]], "on_row": {"on": "go", "with": ["=row[0]"]}},
                     {"type": "buttons", "columns": 2, "items": [{"label": "b", "on_click": {"on": "go", "with": ["z"]}}]},
                     {"type": "button", "label": "B", "on_click": {"on": "go", "with": ["z"]}}]}
    for base in (form, apps.EXAMPLE):
        for path in _positions(base):
            for new in _WEIRD:
                try:
                    validate_app(_put(base, path, new))
                except AppError:
                    pass


# ---- review of #27 (B6): what a definition asks of the lock that holds a trial is bounded --------------------------------------------------
def _many_buttons(args, n=200, blocks=4):
    item = {"type": "buttons", "columns": 12, "items": {"each": "=l", "item": {"label": "=str(it)", "on_click": {"on": "hit", "with": [args]}}}}
    return {"title": "Many", "state": {"c": 0, "l": list(range(n))}, "on": {"hit": {"args": ["n"], "do": [{"set": {"c": "=c + n"}}]}}, "view": [item] * blocks}


def test_a_trial_fires_one_action_per_distinct_call_and_at_most_sixty_four(monkeypatch):
    fired = []
    real = Instance.event
    monkeypatch.setattr(Instance, "event", lambda self, *a, **k: fired.append(k) or real(self, *a, **k))
    t0 = time.monotonic()
    assert trial(_many_buttons("=it", 80, 1)) == []              # 80 buttons, each with its own argument: 64 are tried (in each of the two passes)
    assert len(fired) == 2 * apps.ACTIONS_MAX and time.monotonic() - t0 < apps.TRIAL_SECONDS
    fired.clear()
    assert trial(_many_buttons(1, 80, 4)) == [] and len(fired) == 2  # 320 buttons that call the same thing: one


def test_a_trial_that_takes_too_long_refuses_the_app_with_a_sentence(monkeypatch):
    monkeypatch.setattr(apps, "TRIAL_SECONDS", 0.3)               # the review's case: 4 blocks of 200 buttons took 18 s, under the layer's lock
    t0 = time.monotonic()
    assert any("took more than" in p for p in trial(_many_buttons("=it")))
    assert time.monotonic() - t0 < 2


# ---- second review of #27: an instance owns its trust and its epoch ---------------------------------------------------------------------------
def _bomb(levels=6, width=30, guard=False):
    """The reviewer's shape, 4 KB or less: each level of a nest of `each` makes two chains that hold the level below `width` times, and the innermost compares them."""
    item = {"label": "=str(it[0] == it[1])", "value": 0.5}
    for _ in range(levels - 1):
        item = {"each": "=[[[" + ",".join(["it[0]"] * width) + "],[" + ",".join(["it[1]"] * width) + "]]]", "item": item}
    block = {"type": "meters", "items": {"each": "=[[[1],[1]]]", "item": item}}
    return app(view=[{**block, "show": "=now > 1750000000"} if guard else block])


@pytest.mark.parametrize("guard", [False, True])
def test_r3_a_nest_of_each_that_widens_and_a_compare_of_its_parts_is_an_error_in_the_frame_not_a_frozen_process(guard):
    d = _bomb(guard=guard)
    assert len(json.dumps(d)) < 4096
    out = []

    def draw():
        out.append(Instance("b", d, clock=lambda: 1_800_000_000.0).frame())      # a day after the trial's sample clock
    t = threading.Thread(target=draw, daemon=True)
    t0 = time.monotonic()
    t.start()
    t.join(5)
    assert not t.is_alive(), "the frame never ended"
    assert time.monotonic() - t0 < 0.5 and out[0]["error"].startswith("cannot draw this app: ") and "holds at most" in out[0]["error"]
    assert bool(trial(d)) == (not guard)                # the trial's clock is before the guard: it passes, and only the fuel and the size cap save the real frame


def test_the_effects_an_instance_makes_carry_its_epoch_and_trust_of_that_moment():
    d = app(state={"t": "x"}, on={"go": {"do": [{"ask": "say {t}"}, {"run": "wc f", "into": "t"}, {"run": "ls"}]}}, keys={"g": ["go"]}, view=[{"type": "text", "text": "=t"}])
    inst = Instance("x", d, trust=apps.Trust.WEB)
    first = inst.event(0, key="g")
    assert [(fx.epoch, fx.trust) for fx in first] == [(0, apps.Trust.WEB)] * 3 and inst.trust == apps.Trust.WEB
    inst.reset()
    assert inst.event(0, key="g")[0].epoch == 1 and inst.trust == apps.Trust.WEB          # a fresh state is clean; the entry's trust is still the entry's
    assert first[0] == Effect("ask", "say x")                                                 # an effect compares by what it asks


def test_an_ask_with_into_is_a_question_of_its_own_whose_answer_comes_back_like_a_quiet_read():
    d = app(state={"note": "", "n": 0}, on={"go": {"do": [{"ask": "what is {n}", "into": "note"}, {"ask": "visible"}]}, "ready": {"args": ["v"], "do": [{"set": {"n": "=n + 1"}}]}},
            keys={"g": ["go"]}, view=[{"type": "text", "text": "=note"}])
    inst = Instance("x", validate_app(d), trust=apps.Trust.LOCAL)
    assert trial(d) == [] and inst._into() == {"note"}
    asks = inst.event(0, key="g")
    assert asks == [Effect("request", "what is 0", "note"), Effect("ask", "visible")] and [fx.into for fx in asks] == ["note", ""]
    assert inst.result("note", "sunny\x1b", asks[0].epoch, apps.Trust.WEB) == [] and inst.state == {"note": "sunny\x1b"[:5], "n": 1}      # stored cleaned, ready ran
    assert inst.trust == apps.Trust.WEB
    assert inst.result("n", "x") == [] and inst.state["n"] == 1                       # not an `into` variable
    bad = app(state={"note": ""}, on={"go": {"do": [{"ask": "q", "into": "note"}]}, "ready": {"do": [{"set": {"note": "=1 / 0"}}]}}, keys={"g": ["go"]}, view=[{"type": "text", "text": "=note"}])
    assert any("result of note" in p for p in trial(bad))                                 # a handler `ready` that cannot read the answer is found by the trial
    many = Instance("x", validate_app(app(state={"note": ""}, on={"go": {"do": [{"ask": "q", "into": "note"}] * 9}}, keys={"g": ["go"]})))
    assert many.event(0, key="g") == [] and "at most 8 effects" in many.frame()["error"]      # a request is paid for like any effect


def test_what_was_asked_for_before_a_replace_a_reset_a_forget_or_a_close_is_not_taken():
    d = app(state={"out": "", "f": "a"}, on={"start": {"do": []}, "tick": {"do": [{"set": {"f": "=f + 'x'"}}]}, "ready": {"args": ["v"], "do": []}}, tick=500,
            view=[{"type": "text", "text": "=out + f"}])
    inst = Instance("x", d)
    for how in (lambda: inst.replace({**d, "title": "T2"}), inst.reset, lambda: inst.scrub(lambda v: False), inst.close):
        epoch, _ = inst.ticket()
        how()
        assert inst.live(epoch) is False
        before = dict(inst.state)
        assert inst.tick({}, epoch) == [] and inst.start({}, epoch) == [] and inst.result("out", "late", epoch) == [] and inst.state == before
        inst.refuse("late", epoch)
        inst.feed({}, epoch)
        assert inst.frame()["error"] is None
        if how == inst.close:
            assert inst.event(0, key="g") == [] and inst.tick({}) == []
        else:
            assert inst.tick({}) == [] and inst.state["f"] == before["f"] + "x"                # the present epoch (None) still works


def test_a_quiet_answer_stores_its_text_and_lowers_the_app_in_one_step():
    d = app(state={"out": ""}, on={"tick": {"do": [{"run": "wc f", "into": "out"}]}}, tick=500, view=[{"type": "text", "text": "=out"}])
    inst = Instance("x", d)
    epoch, _ = inst.ticket()
    inst.result("out", "page", epoch, apps.Trust.WEB)
    assert inst.state["out"] == "page" and inst.trust == apps.Trust.WEB
    inst.reset()
    inst.result("out", "page", epoch, apps.Trust.WEB)               # stale: neither the text nor the lowering
    assert inst.state["out"] == "" and inst.trust == apps.Trust.LOCAL
    inst.refuse("no", None, apps.Trust.MODEL)
    assert inst.trust == apps.Trust.MODEL                              # a refused line lowers too: what it was asked at is what it counts at


def test_the_trust_of_an_instance_goes_up_only_with_a_fresh_state():
    d = app(state={"n": 0}, view=[{"type": "text", "text": "=n"}])
    inst = Instance("x", d, trust=apps.Trust.WEB)
    inst.replace({**d, "title": "T2"}, apps.Trust.LOCAL)            # the entry is clean now, the state has been touched by web text while it was not
    assert inst.trust == apps.Trust.WEB
    inst.retrust(apps.Trust.LOCAL)
    assert inst.trust == apps.Trust.WEB
    assert inst.replace({**d, "title": "T3"}, apps.Trust.LOCAL, keep=False) is True and inst.trust == apps.Trust.LOCAL      # started anew
    inst.reset()
    assert inst.trust == apps.Trust.LOCAL


def test_scrub_looks_and_resets_in_one_step_and_says_whether_it_did():
    d = app(state={"t": "the plum"}, view=[{"type": "text", "text": "=t"}])
    inst = Instance("x", d)
    inst.frame()
    assert inst.scrub(lambda v: "kiwi" in json.dumps(v)) is False and inst.state["t"] == "the plum" and inst.epoch == 1
    assert inst.scrub(lambda v: "plum" in json.dumps(v)) is True and inst.epoch == 2


def test_a_trial_counts_the_work_of_its_own_thread_not_the_wall_clock(monkeypatch):
    monkeypatch.setattr(apps, "TRIAL_SECONDS", 0.25)
    real = Instance.tick
    monkeypatch.setattr(Instance, "tick", lambda self, data, epoch=None: (time.sleep(0.3), real(self, data, epoch))[1])      # waiting is not work
    assert trial(counter(tick=500)) == []
    calls = iter(range(10_000))
    monkeypatch.setattr(apps.time, "thread_time", lambda: next(calls) * 0.2)                                                  # work is
    assert any("took more than" in p for p in trial(counter(tick=500)))


def test_a_frame_that_runs_out_of_cpu_time_says_so_and_is_no_reason_to_go_back(monkeypatch):
    """The fuel is the same on every machine, the CPU is not: only the first is a fault of the definition (`undrawable`, which sends an app back)."""
    from tmk import uiexpr
    heavy = app(state={"n": 1}, view=[{"type": "table", "columns": ["a"], "rows": {"each": "=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]", "item": ["=n + 1 + 2 + 3 + 4 + 5 + 6 + 7 + 8 + 9"]}}] * 20)
    inst = Instance("h", heavy)
    assert not inst.frame()["error"] and inst.undrawable() == ""
    monkeypatch.setattr(uiexpr, "CPU_SECONDS", -1.0)
    inst.replace({**heavy, "title": "T2"})
    assert "too long" in inst.frame()["error"] and inst.undrawable() == ""
    monkeypatch.undo()
    monkeypatch.setattr(uiexpr, "EVENT_FUEL", 100)
    inst.replace({**heavy, "title": "T3"})
    assert "too much work" in inst.undrawable()


# ---------------------------------------------------------------- fourth core review
def _heavy_counter(t=""):
    """A counter whose frame costs enough that a CPU budget of zero stops it (see the test above), and a button on a block ahead of the heavy ones."""
    table = {"type": "table", "columns": ["a"], "rows": {"each": "=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]", "item": ["=n + 1 + 2 + 3 + 4 + 5 + 6 + 7 + 8 + 9"]}}
    return app(state={"n": 0, "t": t}, on={"inc": {"args": ["by"], "do": [{"set": {"n": "=n + by"}}]}},
               view=[{"type": "display", "text": "=n"}, {"type": "text", "text": "=t"},
                     {"type": "buttons", "items": [{"label": "+1", "on_click": {"on": "inc", "with": [1]}}]}, *[table] * 20])


def test_d3_a_frame_that_runs_out_of_cpu_keeps_the_last_good_blocks_with_the_error_and_is_drawn_again_at_the_next_look(monkeypatch):
    from tmk import uiexpr
    inst = Instance("h", _heavy_counter())
    inst.start({})
    good = inst.frame()
    monkeypatch.setattr(uiexpr, "CPU_SECONDS", -1.0)
    inst.tick({})                                                       # an app with no clock: nothing asks for another frame
    late = inst.frame()
    assert late["blocks"] == good["blocks"] and late["title"] == good["title"] and "too long" in late["error"] and inst.undrawable() == ""
    assert inst.frame()["rev"] == late["rev"]                           # looking again at the same trouble is no new frame
    monkeypatch.undo()
    again = inst.frame()
    assert again["error"] is None and again["blocks"] == good["blocks"]


def test_d3_an_event_on_the_kept_blocks_resolves_as_on_any_kept_frame(monkeypatch):
    from tmk import uiexpr
    inst = Instance("h", _heavy_counter())
    inst.start({})
    inst.frame()
    monkeypatch.setattr(uiexpr, "CPU_SECONDS", -1.0)
    inst.tick({})
    late = inst.frame()
    button = next(b["id"] for b in late["blocks"] if b["type"] == "buttons")
    assert inst.event(late["rev"], block=button, item=0) == [] and inst.state["n"] == 1
    assert inst.event(late["rev"], block=99) == [] and inst.state["n"] == 1      # an id the frame does not hold is ignored as ever


def test_d3_the_kept_blocks_are_never_of_a_forgotten_state_nor_of_an_earlier_definition(monkeypatch):
    from tmk import uiexpr
    inst = Instance("h", _heavy_counter("the kiwi"))
    inst.start({})
    assert any("kiwi" in json.dumps(b) for b in inst.frame()["blocks"])
    assert inst.scrub(lambda v: "kiwi" in json.dumps(v)) is True
    monkeypatch.setattr(uiexpr, "CPU_SECONDS", -1.0)
    inst.tick({})
    late = inst.frame()
    assert "kiwi" not in json.dumps(late) and "too long" in late["error"]
    monkeypatch.undo()
    inst.replace({**_heavy_counter(), "title": "Second"})
    first = inst.frame()
    monkeypatch.setattr(uiexpr, "CPU_SECONDS", -1.0)
    inst.replace({**_heavy_counter(), "title": "Third"})
    assert inst.frame()["title"] != first["title"] and "too long" in inst.frame()["error"]


def test_d3_a_frame_that_failed_for_its_fuel_is_not_kept_as_a_good_one(monkeypatch):
    from tmk import uiexpr
    inst = Instance("h", _heavy_counter())
    inst.start({})
    monkeypatch.setattr(uiexpr, "EVENT_FUEL", 100)
    inst.tick({})
    assert "too much work" in inst.frame()["error"]
    monkeypatch.undo()
    monkeypatch.setattr(uiexpr, "CPU_SECONDS", -1.0)
    inst.tick({})
    late = inst.frame()
    assert "too long" in late["error"] and len(late["blocks"]) == 1 and late["blocks"][0]["tone"] == "err"


# ---- tables: one click, two clicks, hidden ids, a selected row ---------------------------------------------------------------------------
SHELF = [{"id": "a", "cells": ["A"]}, {"id": "b", "cells": ["B"]}, {"id": "c", "cells": ["C"]}]


def shelf(**table):
    """Rows from the state; one click logs `pick` and puts the rows in the other order, a double-click logs `open`. A table key given as None is left out."""
    block = {"type": "table", "columns": ["x"], "rows": "=shelf", "selected": "=sel", "on_select": {"on": "pick", "with": ["=id", "=i"]},
             "on_open": {"on": "open", "with": ["=id"]}, **table}
    return app(state={"log": [], "shelf": SHELF, "sel": "b"},
               on={"pick": {"args": ["id", "at"], "do": [{"set": {"log": "=push(log, ['pick', id, at], 20)", "shelf": '=sort(shelf, "id", True)'}}]},
                   "open": {"args": ["id"], "do": [{"set": {"log": "=push(log, ['open', id], 20)"}}]}},
               view=[{k: v for k, v in block.items() if v is not None}])


def test_a_table_with_ids_and_a_selected_row_is_checked_and_its_frame_keeps_the_old_shape():
    one, no = {"on_row": {"on": "open", "with": ["=id"]}}, {"on_select": None, "on_open": None}
    for table, why in [
        ({"on_row": {"on": "open", "with": ["=id"]}}, "view[0]: on_select and on_open are used instead of on_row, not with it"),
        ({"activate": "click"}, 'view[0]: activate is "click" or "double" and needs on_row'),
        ({**no, **one, "activate": "twice"}, 'view[0]: activate is "click" or "double" and needs on_row'), ({**no, **one, "activate": "=sel"}, 'activate is "click" or "double"'),
        ({"ids": ["a"]}, "unknown key 'ids'"), ({"rows": [{"id": "a", "cells": ["A"], "x": 1}]}, "view[0].rows[0]: unknown key 'x'"),
        ({"rows": [["A"], {"id": "a"}]}, "view[0].rows[1]: needs 'cells'"), ({"rows": [{"cells": ["A"]}]}, "view[0].rows[0]: needs 'id'"),
        ({"rows": [{"id": None, "cells": ["A"]}]}, "view[0].rows[0]: id is a number or text"), ({"rows": [{"id": [1], "cells": ["A"]}]}, "id is a number or text"),
        ({"rows": [{"id": 1, "cells": "A"}]}, "view[0].rows[0]: cells is a list"), ({"rows": {"each": "=shelf", "item": {"id": "=it.id"}}}, "view[0].rows.item: needs 'cells'"),
        ({"on_open": {"on": "open", "with": ["=sel"]}}, "unknown name 'sel'"),
    ]:
        with pytest.raises(AppError, match=re.escape(why)):
            validate_app(shelf(**table))
    validate_app(shelf())
    validate_app(shelf(**no, **one, activate="double", rows={"each": "=shelf", "item": {"id": "=it.id", "cells": ["=it.cells"]}}))
    old = Screen("t", {**counter(), "view": [{"type": "table", "columns": ["a"], "rows": [[1], [None]], "on_row": {"on": "reset"}}]}).frame["blocks"][0]
    assert old == {"type": "table", "columns": ["a"], "rows": [[1], ["-"]], "on_row": {"on": "reset"}, "id": 0}      # no ids, no selected: as it was
    new = Screen("t", shelf()).frame["blocks"][0]
    assert new["rows"] == [["A"], ["B"], ["C"]] and new["ids"] == ["a", "b", "c"] and new["selected"] == 1 and new["on_select"] == {"on": "pick"}
    for bad, why in [({"ids": [1]}, "ids is one value for each row"), ({"selected": 5}, "selected is the index of a row"), ({"selected": True}, "selected is the index"),
                     ({"on_row": {"on": "a"}}, "used instead of on_row")]:
        with pytest.raises(Exception, match=re.escape(why)):
            validate_payload({"title": "T", "blocks": [{**new, **bad}]}, app=True)


def test_a_payload_may_use_activate_and_loses_the_keys_that_only_an_app_has():
    card = {"type": "table", "columns": ["a"], "rows": [[1]], "on_row": {"run": "ls"}}
    validate_payload({"title": "T", "blocks": [{**card, "activate": "double"}]})
    stray = {"on_select": {"run": "ls"}, "on_open": 5, "selected": 0, "ids": "x"}          # a UI of before that happens to have them is shown as it was, without them
    assert validate_payload({"title": "T", "blocks": [{**card, **stray}]})["blocks"] == [card]
    for extra, why in [({"activate": "often"}, 'activate is "click" or "double"'), ({"activate": None}, 'activate is "click" or "double"'),
                       ({"on_row": None, "activate": "click"}, "needs on_row")]:
        with pytest.raises(Exception, match=re.escape(why)):
            validate_payload({"title": "T", "blocks": [{**card, **extra}]})


def test_a_row_or_the_cells_of_a_row_may_be_an_each_like_any_other_list():
    def shown(rows):
        d = app(state={"m": [[1, 2], [3, 4]]}, view=[{"type": "table", "columns": ["a", "b"], "rows": rows}])
        assert trial(d) == []
        b = Instance("x", d).frame()["blocks"][0]
        return b["rows"], b.get("ids")
    twice = {"each": "=it", "item": "=it*2"}
    assert shown({"each": "=m", "item": twice}) == ([[2, 4], [6, 8]], None)
    assert shown([{"each": "=m[0]", "item": "=it"}]) == ([[1, 2]], None)
    assert shown({"each": "=m", "item": {"id": "=i", "cells": twice}}) == ([[2, 4], [6, 8]], [0, 1])


def test_a_table_event_hands_over_the_id_picks_the_callback_by_the_act_and_uses_the_frame_the_client_saw():
    s = Screen("t", shelf())
    first = s.frame["rev"]
    s.inst.event(first, block=0, item=1)
    assert s.inst.state["log"] == [["pick", "b", 1]] and s.frame["blocks"][0]["ids"] == ["c", "b", "a"] and s.frame["rev"] > first      # the click changed the rows
    s.inst.event(first, block=0, item=0, act="open")           # the double-click of the row first pointed at, on the frame that was seen
    assert s.inst.state["log"][-1] == ["open", "a"]
    n = len(s.inst.state["log"])
    for junk in ("yes", 1, [True], None, True, "toggle", "OPEN"):      # a table is clicked or opened: any other act has no meaning for it and is ignored
        assert s.inst.event(first, block=0, item=2, act=junk) == []
    assert s.inst.state["log"][n:] == []
    assert s.inst.event(first, block=0, item=3, act="open") == [] and s.inst.event(99, block=0, item=0) == [] and len(s.inst.state["log"]) == n
    only = Screen("t", shelf(on_open=None))                      # a callback that is not there: ignored, not an error
    only.inst.event(only.frame["rev"], block=0, item=0, act="open")
    assert only.inst.state["log"] == [] and only.inst.error is None
    plain = shelf(on_select=None, on_open=None, on_row={"on": "open", "with": ["=id"]}, rows=[["x"], {"id": 7, "cells": ["y"]}])
    row = Screen("t", plain)
    for item in (0, 1):
        row.inst.event(row.frame["rev"], block=0, item=item, act="open" if item == 1 else "click")    # on_row runs for either; a row with no id gives None
    assert row.inst.state["log"] == [["open", None], ["open", 7]]


# ---- trees: a list with depths, what is shut hides what is under it, one id and an act for each callback -------------------------------------
NODES = [{"id": "src", "d": 0, "dir": True}, {"id": "app", "d": 1, "dir": True}, {"id": "main", "d": 2}, {"id": "util", "d": 2}, {"id": "lib", "d": 1},
         {"id": "docs", "d": 0, "dir": True}, {"id": "readme", "d": 1}]


def forest(**tree):
    """A tree of the NODES with the open ids in a text (`open`: ",src,app,"); a click picks (`sel`, `log`), the arrow flips. A tree key given as None is left out."""
    block = {"type": "tree", "selected": "=sel", "on_click": {"on": "pick", "with": ["=id", "=item.label", "=now"]}, "on_toggle": {"on": "flip", "with": ["=id"]},
             "items": {"each": "=nodes", "item": {"id": "=it.id", "label": "=upper(it.id)", "depth": "=it.d", "expanded": "=contains(open, ',' + it.id + ',') if it.dir else None"}},
             **tree}
    return app(state={"nodes": NODES, "open": ",src,app,", "sel": "main", "log": []},
               on={"pick": {"args": ["id", "label", "at"], "do": [{"set": {"sel": "=id", "log": "=push(log, ['pick', id, label, at], 20)"}}]},
                   "flip": {"args": ["id"], "do": [{"set": {"open": "=replace(open, ',' + id + ',', ',') if contains(open, ',' + id + ',') else open + id + ','",
                                                            "log": "=push(log, ['flip', id], 20)"}}]}},
               view=[{k: v for k, v in block.items() if v is not None}])


def in_sight(screen, block=0):
    return [(it["id"], it.get("depth", 0), it.get("expanded")) for it in screen.block(block)["items"]]


def test_height_fill_is_for_a_table_or_a_tree_and_says_what_is_allowed():
    table = {"type": "table", "columns": ["a"], "rows": [["x"]]}
    for block, why in [({**table, "height": "tall"}, 'height is "fill"'), ({**table, "height": 12}, 'height is "fill"'), ({"type": "tree", "items": [], "height": "m"}, 'height is "fill"'),
                       ({"type": "text", "text": "x", "height": "fill"}, "height is for a table or tree"), ({"type": "meters", "items": [], "height": "fill"}, "height is for a table or tree")]:
        with pytest.raises(AppError, match=re.escape(why)):
            validate_app(app(view=[block]))
    for height in ("fill", None, '=if_none(None, "fill")', "=None"):
        defn = app(view=[{**table, "height": height}, {"type": "tree", "items": [], "height": height}])
        assert validate_app(defn) and trial(defn) == []
    assert [Screen("t", app(view=[{**table, "height": "fill"}])).block(0)["height"], Screen("t", forest(height="=None")).block(0)["height"]] == ["fill", None]
    assert validate_payload({"title": "T", "blocks": [{**table, "height": "fill"}]}) and pytest.raises(UIError, validate_payload, {"title": "T", "blocks": [{**table, "height": 3}]})      # (a card holds it, and keeps its cap)
    assert trial(app(view=[{**table, "height": '="tall"'}]))      # an expression that gives anything else is a fault of the frame, as for a chart


def test_a_tree_is_checked_in_its_definition_strictly():
    for tree, why in [
        ({"on_row": {"on": "pick"}}, "unknown key 'on_row'"), ({"on_select": {"on": "pick"}}, "unknown key 'on_select'"), ({"columns": ["a"]}, "unknown key 'columns'"),
        ({"on_click": {"on": "pick", "with": ["=sel", "=id", "=now"]}}, "unknown name 'sel'"), ({"on_toggle": {"on": "flip", "with": ["=open"]}}, "unknown name 'open'"),
        ({"on_toggle": {"on": "flip", "with": ["=row"]}}, "unknown name 'row'"), ({"on_toggle": {"on": "nope"}}, "no handler 'nope'"), ({"on_click": {"on": "pick"}}, "takes 3 values"),
        ({"items": None}, "view[0]: needs 'items'"), ({"items": [{"label": "a"}]}, "view[0].items[0]: needs 'id'"), ({"items": [{"id": "a"}]}, "view[0].items[0]: needs 'label'"),
        ({"items": [{"id": "a", "label": "A", "more": 1}]}, "view[0].items[0]: unknown key 'more'"), ({"items": [{"id": True, "label": "A"}]}, "id is a number or text"),
        ({"items": [{"id": ["a"], "label": "A"}]}, "id is a number or text"), ({"items": [{"id": None, "label": "A"}]}, "id is a number or text"),
        ({"items": [{"id": "a", "label": "A", "icon": "rocket"}]}, "icon is one of folder, folder-open"), ({"items": [{"id": "a", "label": "A", "icon": "<svg>"}]}, "icon is one of"),
        ({"items": [{"id": "a", "label": "A", "icon": 5}]}, "icon is one of"), ({"items": [{"id": "a", "label": "A", "depth": 17}]}, "depth is a whole number from 0 to 16"),
        ({"items": [{"id": "a", "label": "A", "depth": -1}]}, "depth is a whole number"), ({"items": [{"id": "a", "label": "A", "depth": 1.5}]}, "depth is a whole number"),
        ({"items": [{"id": "a", "label": "A", "depth": True}]}, "depth is a whole number"), ({"items": [{"id": "a", "label": "A", "expanded": "yes"}]}, "expanded is true or false"),
        ({"items": [{"id": "a", "label": "A", "expanded": 1}]}, "expanded is true or false"), ({"items": "text"}, "items is a list"),
        ({"items": [{"id": str(n), "label": "x"} for n in range(1001)]}, "at most 1000"), ({"items": {"each": "=nodes", "item": {"id": "=it.id"}}}, "view[0].items.item: needs 'label'"),
        ({"items": {"each": "=nodes", "item": {"id": "=it.id", "label": "x", "icon": "rocket"}}}, "view[0].items.item: icon is one of"),
        ({"items": {"each": "=nodes", "item": {"id": "=nope", "label": "x"}}}, "unknown name"),
    ]:
        with pytest.raises(AppError, match=re.escape(why)):
            validate_app(forest(**tree))
    validate_app(forest())
    validate_app(forest(items=[{"id": 1, "label": "a", "icon": "folder-open", "depth": 16, "expanded": False}, {"id": 2.5, "label": "b", "depth": "=sel", "icon": "=sel", "expanded": None}],
                        on_click=None, on_toggle=None))
    validate_app(forest(items=[{"id": str(n), "label": "x"} for n in range(1000)]))
    validate_app(forest(items="=nodes", selected=None))                    # (an expression is checked when it is drawn)
    with pytest.raises(AppError, match="type must be one of"):
        validate_app(app(view=[{"type": "treee"}]))


def test_a_tree_frame_leaves_out_what_is_under_a_shut_parent_and_says_which_item_is_selected():
    s = Screen("t", forest())
    assert in_sight(s) == [("src", 0, True), ("app", 1, True), ("main", 2, None), ("util", 2, None), ("lib", 1, None), ("docs", 0, False)]      # docs is shut: readme is not in the frame
    b = s.block(0)
    assert b["selected"] == 2 and b["on_click"] == {"on": "pick"} and b["on_toggle"] == {"on": "flip"} and b["items"][2] == {"id": "main", "label": "MAIN", "depth": 2}
    assert "expanded" not in b["items"][2] and "icon" not in b["items"][2]                  # a leaf has no expanded, an item no icon of nothing
    s.inst.state["open"] = ",docs,"                                                              # the app keeps its list, the host hides: src shut hides app, main, util and lib
    s.inst.state["sel"] = "util"
    s.inst._dirty = True
    assert in_sight(s) == [("src", 0, False), ("docs", 0, True), ("readme", 1, None)] and "selected" not in s.block(0)      # util is out of sight: nothing is selected
    for sel, want in (("readme", 2), ("docs", 1), (None, None), (["a"], "not a list"), (5, None), (True, None)):
        s.inst.state["sel"] = sel
        s.inst._dirty = True
        f = s.frame
        assert (f["error"] and "not a list" in f["error"]) if want == "not a list" else f["blocks"][0].get("selected") == want


def test_a_tree_item_a_frame_cannot_draw_is_an_error_that_says_so_and_a_hidden_one_counts_too():
    def drawn(items, **kw):
        s = Screen("t", forest(items=items, **kw))
        return s.frame["error"] or s.frame["blocks"][0]
    one = {"id": "a", "label": "A"}
    assert "two items of a tree have the id 'a'" in drawn([one, {**one, "depth": 1}])
    assert "two items of a tree have the id 'b'" in drawn([{"id": "a", "label": "A", "expanded": False}, {"id": "b", "label": "B", "depth": 1}, {"id": "b", "label": "B", "depth": 1}])      # hidden, still checked
    assert "two items" in drawn([{"id": 1, "label": "x"}, {"id": 1.0, "label": "y"}]) and drawn([{"id": 1, "label": "x"}, {"id": "1", "label": "y"}])["items"]
    assert "the depth of item 1 of a tree is a whole number from 0 to 16" in drawn([one, {"id": "b", "label": "B", "depth": "=17"}])
    assert "the depth of item 0" in drawn([{**one, "depth": "=1.5"}]) and "the depth of item 0" in drawn([{**one, "depth": "=True"}])
    assert "the id of item 0 of a tree is a number or text" in drawn([{"id": "=None", "label": "A"}]) and "the id of item 0" in drawn([{"id": "=[1]", "label": "A"}])
    assert "expanded is true or false" in drawn([{"id": "a", "label": "A", "expanded": "=1"}]) and "expanded is true or false" in drawn([{"id": "a", "label": "A", "expanded": "=[]"}])
    assert "item 0 of a tree is {id, label" in drawn("=nodes") and "items must be a list" in drawn("=5") and "items must be a list" in drawn("=None")
    frame = drawn([{"id": "a", "label": "=None", "icon": "=upper('folder')", "expanded": "=None"}, {"id": "b", "label": "B", "icon": "=sel"}])
    assert frame["items"] == [{"id": "a", "label": "-"}, {"id": "b", "label": "B"}]       # an icon an expression gave and the table does not hold draws none; a null `expanded` is no key
    assert drawn([{"id": "a", "label": "A", "icon": "=lower('FOLDER-OPEN')"}])["items"][0]["icon"] == "folder-open"


def test_a_tree_of_1000_items_is_drawn_and_one_more_is_refused():
    def drawn(n):
        d = forest(items="=ids")
        d["state"]["ids"] = [{"id": i, "label": "x"} for i in range(n)]
        return Screen("t", d).frame
    f = drawn(1000)
    assert f["error"] is None and len(f["blocks"][0]["items"]) == 1000
    over = drawn(1001)
    assert over["error"] and "cannot draw" in over["error"]


def test_a_tree_event_hands_over_id_item_and_now_picks_the_callback_by_the_act_and_refuses_what_the_block_has_no_meaning_for():
    s = Screen("t", forest(), clock=lambda: 42.0)
    first = s.frame["rev"]
    s.inst.event(first, block=0, item=3)                                                      # a click on util
    assert s.inst.state["log"] == [["pick", "util", "UTIL", 42.0]] and s.inst.state["sel"] == "util"
    s.inst.event(first, block=0, item=1, act="toggle")                                        # the arrow of app: shut, on the frame that was seen
    assert s.inst.state["log"][-1] == ["flip", "app"] and s.inst.state["open"] == ",src,"
    assert in_sight(s) == [("src", 0, True), ("app", 1, False), ("lib", 1, None), ("docs", 0, False)]      # main and util are out of sight now
    n = len(s.inst.state["log"])
    for what in ({"item": 2, "act": "toggle"}, {"item": 4, "act": "toggle"},                         # a leaf has nothing to open or shut
                 {"item": 0, "act": "open"}, {"item": 0, "act": "OPEN"}, {"item": 0, "act": "doubleclick"}, {"item": 0, "act": None}, {"item": 0, "act": True}, {"item": 0, "act": ["toggle"]},
                 {"item": 99, "act": "click"}, {"item": -1, "act": "click"}, {"item": True, "act": "click"}, {"item": "0", "act": "click"}, {"item": None}, {"item": 0.0, "act": "click"},
                 {"item": 0, "act": "toggle", "rev": 10 ** 6}, {"item": 0, "act": "toggle", "block": 7}, {"item": 0, "act": "toggle", "block": True}, {"block": None, "item": 0}):
        kw = {"rev": s.frame["rev"], "block": 0, **what}
        assert s.inst.event(kw.pop("rev"), **kw) == [], what
    assert len(s.inst.state["log"]) == n and s.inst.error is None
    s.inst.event(s.frame["rev"], block=0, item=0, act="toggle")                                  # src shut: its descendants are out
    s.inst.event(s.frame["rev"], block=0, item=0, act="click")
    assert s.inst.state["log"][n:] == [["flip", "src"], ["pick", "src", "SRC", 42.0]]
    old = s.inst.frame()["rev"]
    s.inst.event(old, block=0, item=1, act="toggle")                                              # docs is open now: the frame the person saw is the one the item is looked up in
    s.inst.event(old, block=0, item=1, act="click")
    assert s.inst.state["log"][-2:] == [["flip", "docs"], ["pick", "docs", "DOCS", 42.0]]


def test_a_tree_with_only_one_callback_ignores_the_act_of_the_other_and_a_frame_holds_no_expression():
    only = Screen("t", forest(on_toggle=None))
    only.inst.event(only.frame["rev"], block=0, item=0, act="toggle")
    assert only.inst.state["log"] == [] and "on_toggle" not in only.block(0)
    none = Screen("t", forest(on_click=None))
    none.inst.event(none.frame["rev"], block=0, item=2)
    assert none.inst.state["log"] == [] and "on_click" not in none.block(0)
    none.inst.event(none.frame["rev"], block=0, item=0, act="toggle")
    assert none.inst.state["log"] == [["flip", "src"]]
    for b in (only.block(0), none.block(0)):
        assert all(not str(v).startswith("=") for it in b["items"] for v in it.values())


def test_the_acts_that_only_a_table_or_a_tree_means_something_for_are_ignored_by_every_other_block():
    d = counter()
    d["view"].append({"type": "table", "columns": ["x"], "rows": [["a"]], "on_row": {"on": "reset"}})
    d["view"].append({"type": "button", "label": "b", "on_click": {"on": "reset"}})
    s = Screen("t", d)
    s.inst.state["n"] = 5
    for act in ("open", "toggle", "dbl", None):
        assert s.inst.event(s.frame["rev"], block=1, item=0, act=act) == []                       # a buttons item: clicked
        assert s.inst.event(s.frame["rev"], block=3, act=act) == []                               # a button: clicked
    for act in ("toggle", "dbl", None):
        assert s.inst.event(s.frame["rev"], block=2, item=0, act=act) == []                       # a table row: clicked or opened
    assert s.inst.state["n"] == 5
    s.inst.event(s.frame["rev"], block=2, item=0, act="open")
    assert s.inst.state["n"] == 0
    s.inst.state["n"] = 5
    s.inst.event(s.frame["rev"], block=3)
    assert s.inst.state["n"] == 0


def test_a_card_cannot_hold_a_tree_as_a_card_cannot_hold_a_pane():
    tree = {"type": "tree", "items": [{"id": "a", "label": "A"}], "id": 0}
    validate_payload({"title": "T", "blocks": [tree]}, app=True)
    with pytest.raises(Exception, match="unknown type 'tree'"):
        validate_payload({"title": "T", "blocks": [{k: v for k, v in tree.items() if k != "id"}]})
    with pytest.raises(Exception, match="unknown type 'tree'"):
        validate_payload({"title": "T", "blocks": [{"type": "tree", "items": [{"id": "a", "label": "A"}], "on_click": {"run": "ls"}}]})
    with pytest.raises(Exception, match="id is a number or text"):
        validate_payload({"title": "T", "blocks": [{**tree, "items": [{"id": [1], "label": "A"}]}]}, app=True)
    with pytest.raises(Exception, match="selected is the index of an item"):
        validate_payload({"title": "T", "blocks": [{**tree, "selected": 3}]}, app=True)


def test_the_trial_acts_on_the_first_parent_the_first_leaf_and_the_last_row_and_reports_what_fails_there(monkeypatch):
    seen, real = [], Instance._call
    monkeypatch.setattr(Instance, "_call", lambda self, name, args, origin, until=None: (origin == "event" and seen.append((name, args)), real(self, name, args, origin, until))[1])
    assert trial(forest()) == []
    assert [x for x in seen if x[0] in ("pick", "flip")][:3] == [("flip", ["src"]), ("pick", ["src", "SRC", 1_700_000_000.0]), ("pick", ["main", "MAIN", 1_700_000_000.0])]      # (run twice: with data and with none)
    # a handler that fails for one kind of item is found: a parent, a leaf, and the last row of a table
    bad = forest()
    bad["on"]["flip"]["do"][0]["set"]["open"] = "=1 / (1 if contains(open, ',src,') else 0)"
    assert any("block 0 item 0" in p for p in trial(bad))
    bad = forest()
    bad["on"]["pick"]["do"].append({"set": {"sel": "=1 / (0 if id == 'main' else 1)"}})
    assert any("block 0 item 2" in p for p in trial(bad))
    rows = app(state={"n": 1}, on={"go": {"args": ["v"], "do": [{"set": {"n": "=1 / v"}}]}},
               view=[{"type": "table", "columns": ["x"], "rows": [[1], [2], [0]], "on_row": {"on": "go", "with": ["=row[0]"]}}])
    got = trial(rows)
    assert got and "block 0 item 2" in got[0], got
    rows["view"][0]["rows"] = [[1], [2], [3]]
    assert trial(rows) == []
    both = app(state={"n": 1}, on={"go": {"args": ["v"], "do": [{"set": {"n": "=1 / (v - 7)"}}]}},
               view=[{"type": "table", "columns": ["x"], "rows": [[7]], "on_row": {"on": "go", "with": ["=row[0]"]}}])
    assert trial(both) and "block 0 item 0" in trial(both)[0]


def test_the_actions_of_a_trial_are_the_old_ones_in_the_old_order_then_the_last_row_of_a_table():
    s = Screen("t", forest())
    assert apps._actions(s.frame, forest()) == [{"block": 0, "item": 0, "act": "toggle"}, {"block": 0, "item": 0, "act": "click"}, {"block": 0, "item": 2, "act": "click"}]
    d = app(view=[{"type": "table", "columns": ["x"], "rows": [[1], [2]], "on_select": {"on": "reset"}, "on_open": {"on": "reset", "with": ["=i"]}}],
            on={"reset": {"args": ["a"], "do": []}})
    d["view"][0]["on_select"] = {"on": "reset", "with": ["=id"]}
    assert apps._actions(Screen("t", d).frame, d) == [{"block": 0, "item": 0}, {"block": 0, "item": 0, "act": "open"}, {"block": 0, "item": 1}, {"block": 0, "item": 1, "act": "open"}]


def tree_of(items, **tree):
    """An app whose tree draws the state's own list `items`."""
    return app(state={"items": items, "sel": None, "log": []}, on={"flip": {"args": ["id"], "do": [{"set": {"log": "=push(log, ['flip', id], 20)"}}]}},
               view=[{"type": "tree", "items": "=items", "selected": "=sel", "on_toggle": {"on": "flip", "with": ["=id"]}, **tree}])


def test_drawing_a_tree_changes_nothing_of_the_state_and_an_older_frame_keeps_what_it_showed():
    items = [{"id": 1, "label": "a.pdf", "icon": "pdf", "expanded": None}, {"id": 2, "label": 7, "icon": "folder", "expanded": False}, {"id": 3, "label": "c", "depth": 1, "icon": None}]
    s = Screen("t", tree_of(items))
    before = copy.deepcopy(s.inst.state)
    f = s.frame
    kept = copy.deepcopy(s.inst._frames[f["rev"]])
    assert s.inst.state == before and s.inst.state["items"][0] == {"id": 1, "label": "a.pdf", "icon": "pdf", "expanded": None}       # (the drawn item has neither key)
    assert f["blocks"][0]["items"] == [{"id": 1, "label": "a.pdf"}, {"id": 2, "label": "7", "icon": "folder", "expanded": False}]
    assert all(a is not b for a in s.inst._cur["blocks"][0]["items"] for b in s.inst.state["items"])
    for _ in range(3):
        s.inst.event(f["rev"], block=0, item=1, act="toggle")
        s.inst._dirty = True
        assert s.frame["blocks"]                                         # drawn again and again
    assert s.inst.state["items"] == before["items"] and s.inst._frames[f["rev"]] == kept      # the older frame is what it was


def test_a_toggle_asked_of_an_older_frame_is_ignored_when_the_item_looks_other_now_or_is_gone_and_one_of_the_current_frame_always_goes():
    s = Screen("t", forest())
    old = s.frame["rev"]
    s.inst.event(old, block=0, item=1, act="toggle")                      # app shuts
    assert s.inst.state["open"] == ",src,"
    for _ in range(3):
        s.inst.event(old, block=0, item=1, act="toggle")                  # the same press again, before the new frame was drawn: not a second flip
    assert s.inst.state["log"] == [["flip", "app"]]
    s.inst.event(s.frame["rev"], block=0, item=1, act="toggle")           # from the frame that is current: it goes (app opens)
    assert s.inst.state["log"][-1] == ["flip", "app"] and s.inst.state["open"] == ",src,app,"
    s.inst.event(s.frame["rev"], block=0, item=0, act="toggle")           # src shuts: app, lib and the rest are out of the frame
    n = len(s.inst.state["log"])
    for item in (1, 3):                                                   # (app, util of the frame before: out of sight now)
        s.inst.event(old, block=0, item=item, act="toggle")
        s.inst.event(s.frame["rev"] - 1, block=0, item=item, act="toggle")
    assert len(s.inst.state["log"]) == n
    seen = s.frame["rev"]                                                 # src and docs are shut
    s.inst.state["open"] = ",app,docs,"                                    # the state moved on and nobody has drawn it: the check draws it first. docs is open now, src as it was
    s.inst._dirty = True
    s.inst.event(seen, block=0, item=1, act="toggle")
    assert len(s.inst.state["log"]) == n
    s.inst.event(seen, block=0, item=0, act="toggle")
    assert s.inst.state["log"][n:] == [["flip", "src"]]


def test_a_tree_of_an_each_holds_as_many_items_as_a_tree_does_and_other_lists_still_stop_at_200():
    d = forest()
    d["state"]["nodes"] = [{"id": f"n{i}", "d": i % 3, "dir": False} for i in range(500)]
    d["view"][0]["items"] = {"each": "=nodes", "item": {"id": "=it.id", "label": "=it.id", "depth": "=it.d"}}
    f = Screen("t", d).frame
    assert f["error"] is None and len(f["blocks"][0]["items"]) == 500
    d["state"]["nodes"] = [{"id": f"n{i}", "d": 0, "dir": False} for i in range(1200)]
    assert len(Screen("t", d).frame["blocks"][0]["items"]) == 1000                    # (a tree holds 1,000)
    d["view"].append({"type": "table", "columns": ["x"], "rows": {"each": "=nodes", "item": ["=it.id"]}})
    d["view"].append({"type": "buttons", "items": {"each": "=nodes", "item": {"label": "=it.id", "on_click": {"on": "pick", "with": ["=it.id", "x", 1]}}}})
    f = Screen("t", d).frame
    assert len(f["blocks"][1]["rows"]) == 200 and len(f["blocks"][2]["items"]) == 200
    d["view"] = d["view"][:1]
    d["view"][0]["items"]["item"]["label"] = "=upper(lower(upper(lower(it.id + it.id + it.id + it.id))))"
    d["state"]["nodes"] = [{"id": f"n{i}", "d": 0, "dir": False} for i in range(1000)]
    assert "too much work" in Screen("t", d).frame["error"]                            # (an item costs what it computes: 1,000 of them are paid for in fuel)


def test_a_label_that_is_a_number_or_none_in_a_list_from_an_expression_is_text_as_each_makes_it_and_a_list_label_is_refused():
    f = Screen("t", tree_of([{"id": "a", "label": 5}, {"id": "b", "label": None}, {"id": "c", "label": 2.5}, {"id": "d", "label": "x"}])).frame
    assert [it["label"] for it in f["blocks"][0]["items"]] == ["5", "-", "2.5", "x"]
    assert "item" in Screen("t", tree_of([{"id": "a", "label": [1]}])).frame["error"]
    each = tree_of([{"id": "a", "label": 5}, {"id": "b", "label": None}])
    each["view"][0]["items"] = {"each": "=items", "item": {"id": "=it.id", "label": "=it.label"}}
    assert [it["label"] for it in Screen("t", each).frame["blocks"][0]["items"]] == ["5", "-"]


def test_whole_number_ids_the_page_cannot_tell_apart_are_refused_in_a_tree_and_a_table_does_not_mind():
    top = 2 ** 53 - 1
    ok = Screen("t", tree_of([{"id": top, "label": "a"}, {"id": -top, "label": "b"}, {"id": 1e300, "label": "c"}, {"id": 2.0 ** 60, "label": "d"}])).frame
    assert ok["error"] is None and len(ok["blocks"][0]["items"]) == 4
    for big in (2 ** 53, 2 ** 60, 2 ** 60 + 1, -(2 ** 70)):
        why = Screen("t", tree_of([{"id": big, "label": "a"}])).frame["error"]
        assert why and "the id of item 0 of a tree is a number or text (a whole number at most 9007199254740991" in why, why
    with pytest.raises(AppError, match="id is a number or text \\(a whole number at most 9007199254740991"):
        validate_app(forest(items=[{"id": 2 ** 60, "label": "a"}]))
    validate_app(forest(items=[{"id": top, "label": "a"}, {"id": "=sel", "label": "b"}]))
    rows = app(view=[{"type": "table", "columns": ["x"], "rows": [{"id": 2 ** 60, "cells": ["a"]}, {"id": 2 ** 60 + 1, "cells": ["b"]}], "selected": 2 ** 60 + 1}])
    t = Screen("t", rows).frame["blocks"][0]
    assert t.get("selected") == 1 and t["ids"] == [2 ** 60, 2 ** 60 + 1]         # (the page is sent the index, never an id, and Python tells them apart)


def test_the_trial_counts_the_last_rows_of_tables_that_call_one_handler_once():
    tables = [{"type": "table", "columns": ["x"], "rows": "=rows", "on_row": {"on": "go", "with": ["=row[0]"]}} for _ in range(20)]
    d = app(state={"rows": [[n] for n in range(500)]}, on={"go": {"args": ["v"], "do": []}}, view=tables)
    assert apps._actions(Screen("t", d).frame, d) == [{"block": 0, "item": 0}, {"block": 0, "item": 499}]      # the first row and the last, whatever the number of tables
    d["view"].append({"type": "table", "columns": ["x"], "rows": "=rows", "on_row": {"on": "go", "with": ["=id"]}})      # another call: its own first and last
    assert apps._actions(Screen("t", d).frame, d) == [{"block": 0, "item": 0}, {"block": 20, "item": 0}, {"block": 0, "item": 499}, {"block": 20, "item": 499}]
    d["view"].pop()
    assert trial(d) == []


def test_selected_is_an_id_or_an_index_and_the_first_match_wins():
    def at(value, rows):
        d = shelf()
        d["state"].update(sel=value, shelf=rows)
        f = Screen("t", d).frame
        return f["blocks"][0].get("selected") if not f["error"] else f["error"]
    ids = [{"id": i, "cells": [str(i)]} for i in ("a", "b", "b", 1, True)]
    assert [at(v, ids) for v in ("a", "b", 1, 1.0, True, "zz", None, False)] == [0, 1, 3, 3, 4, None, None, None]
    assert [at(v, [["p"], ["q"]]) for v in (0, 1, 1.0, 2, "1", True, None, -1)] == [0, 1, 1, None, None, None, None, None]      # no ids: an index
    assert [at(v, [["p"], {"id": "k", "cells": ["q"]}]) for v in (1, "k")] == [None, 1]                                          # one id: ids it is
    assert "not a list or an object" in at([1], ids) and "not a list or an object" in at({"a": 1}, ids)
    assert "list of cells or" in at("a", [{"id": 1, "cells": ["x"], "more": 1}]) and "list of cells or" in at("a", [{"id": [1], "cells": []}])
    assert at("a", [{"id": None, "cells": ["x"]}, {"id": "a", "cells": ["y"]}]) == 1          # a source with no value yet: a row with no id, not a blank window
    assert at(1, [{"id": None, "cells": ["x"]}, {"id": None, "cells": ["y"]}]) is None          # nor does an id fall back to a position while the ids are missing


def test_the_trial_fires_on_row_on_select_and_on_open_of_every_table_and_a_table_that_fails_is_reported(monkeypatch):
    seen, real = [], Instance._call
    monkeypatch.setattr(Instance, "_call", lambda self, name, args, origin, until=None: (origin == "event" and seen.append((name, args)), real(self, name, args, origin, until))[1])
    noop = {"args": ["v"], "do": []}
    tables = [{"type": "table", "columns": ["x"], "rows": [{"id": "a", "cells": ["A"]}], **t} for t in (
        {"on_row": {"on": "r", "with": ["=id"]}, "activate": "click"}, {"on_row": {"on": "r", "with": ["=row[0]"]}},
        {"on_select": {"on": "s", "with": ["=id"]}, "on_open": {"on": "o", "with": ["=id"]}}, {"on_select": {"on": "s", "with": ["=id"]}})]
    assert trial(app(on={"r": noop, "s": noop, "o": noop}, view=tables)) == []
    assert {(n, tuple(a)) for n, a in seen if n in "rso"} == {("o", ("a",)), ("r", ("A",)), ("r", ("a",)), ("s", ("a",))}
    assert seen.count(("s", ["a"])) == seen.count(("o", ["a"]))      # the same call of two tables once
    boom = {"args": ["v"], "do": [{"set": {"n": "=1 / 0"}}]}
    found = trial(app(state={"n": 0}, on={"s": noop, "o": boom}, view=[tables[2]]))
    assert found and found[0].startswith("with sample data: block 0 item 0: ")


def test_a_trial_draws_a_frame_that_ran_out_of_cpu_time_once_more_and_never_gives_none_as_the_reason(monkeypatch):
    d, real, late = app(view=[{"type": "text", "text": "x"}]), Instance._render, []

    def render(self, v, env, fuel):
        if late:
            late.pop()
            raise apps.Late("this takes too long to compute")
        return real(self, v, env, fuel)
    monkeypatch.setattr(Instance, "_render", render)
    late.append(1)                                                  # a busy moment: the next look draws it
    assert trial(d) == []
    late += [1] * 4                                                 # every look is late: the reason is said
    got = trial(d)
    assert got and all("takes too long" in p for p in got)


# ---- #68: a request from any handler and from a trigger; replies, failures, timers and conditions ---------------------------------------------

def asker(**kw):
    """An app that asks from a key and takes the reply and the failure in handlers of its own: values it carries are those of the moment of the request."""
    d = app(state={"city": "Rome", "note": "", "bad": "", "n": 0},
            on={"go": {"do": [{"ask": "weather {city}\nplease", "reply": {"on": "got", "with": ["=city"]}, "failed": {"on": "oops", "with": ["=city"]}}]},
                "got": {"args": ["text", "where"], "do": [{"set": {"note": "=where + ': ' + text"}}]},
                "oops": {"args": ["why", "where"], "do": [{"set": {"bad": "=why + ' (' + where + ')'"}}]}},
            keys={"g": ["go"]}, view=[{"type": "display", "text": "=note", "sub": "=bad"}])
    return {**d, **kw}


def test_a_request_is_made_from_a_key_with_its_text_and_the_values_of_that_moment():
    inst = Instance("x", asker())
    inst.start({})
    [fx] = inst.event(0, key="g")
    assert fx == Effect("request", "weather Rome\nplease", "", attach=(), reply=("got", ("Rome",)), failed=("oops", ("Rome",))) and fx.attended is True
    inst.state["city"] = "Oslo"                                                          # (the host's copy of the state is not the point: the effect holds what it was made with)
    assert fx.reply == ("got", ("Rome",))
    assert Effect("request", "q", epoch=3, trust=1, attended=True) == Effect("request", "q")      # epoch, trust and attended are not what the app asked for
    assert Effect("request", "q", attach=("/a",)) != Effect("request", "q") and Effect("request", "q", reply=("h", ())) != Effect("request", "q", reply=("h", (1,)))


def test_a_reply_goes_to_its_handler_first_the_text_then_the_values_and_is_stored_and_lowered_in_one_step():
    inst = Instance("x", asker())
    [fx] = inst.event(0, key="g")
    assert inst.reply(fx, "sunny\x1b\ttoday", apps.Trust.WEB) == []
    assert inst.state["note"] == "Rome: sunny\ttoday" and inst.trust == apps.Trust.WEB      # cleaned as `result` does, stored and lowered together
    assert inst.state["bad"] == "" and inst.frame()["error"] is None
    stale = inst.event(0, key="g")[0]
    inst.reset()
    assert inst.reply(stale, "late", apps.Trust.WEB) == [] and inst.state["note"] == "" and inst.trust == apps.Trust.LOCAL      # an older epoch: nothing stored, nothing lowered
    assert inst.reply(Effect("read", "ls", "note"), "x", None) == [] and inst.reply(stale, 5, None) == []      # only a request is answered, with text


def test_a_failed_request_goes_to_its_failed_handler_or_shows_as_an_error_in_the_window():
    inst = Instance("x", asker())
    [fx] = inst.event(0, key="g")
    assert inst.refused(fx, "no brain\x1b is\nasked", apps.Trust.MODEL) == [] and inst.state["bad"] == "no brain isasked (Rome)" and inst.frame()["error"] is None
    assert inst.trust == apps.Trust.MODEL and inst.state["note"] == ""
    plain = Instance("x", asker(on={"go": {"do": [{"ask": "q", "reply": {"on": "got", "with": [1]}}]}, "got": {"args": ["text", "w"], "do": []}}))
    [fx] = plain.event(0, key="g")
    assert fx.failed is None
    plain.refused(fx, "the brain is busy", None)
    assert plain.frame()["error"] == "the brain is busy"                                 # as `refuse` shows it
    plain.reset()
    assert plain.refused(fx, "late", apps.Trust.WEB) == [] and plain.frame()["error"] is None and plain.trust == apps.Trust.LOCAL


def test_a_reply_with_into_stores_the_text_and_runs_the_handler_and_one_without_a_handler_runs_ready():
    d = asker(state={"city": "Rome", "note": "", "bad": "", "n": 0, "out": ""},
              on={"go": {"do": [{"ask": "q", "into": "out", "reply": {"on": "got", "with": ["=city"]}}, {"ask": "r", "into": "out"}, {"ask": "s", "reply": {"on": "only", "with": []}}]},
                  "got": {"args": ["text", "where"], "do": [{"set": {"note": "=where + text"}}]}, "only": {"args": ["text"], "do": [{"set": {"bad": "=text"}}]},
                  "ready": {"args": ["v"], "do": [{"set": {"n": "=n + 1"}}]}})
    inst = Instance("x", d)
    first, second, third = inst.event(0, key="g")
    assert [fx.into for fx in (first, second, third)] == ["out", "out", ""]
    inst.reply(first, "A", None)
    assert inst.state["out"] == "A" and inst.state["note"] == "RomeA" and inst.state["n"] == 0      # the handler ran, `ready` did not
    inst.reply(second, "B", None)
    assert inst.state["out"] == "B" and inst.state["n"] == 1                                         # no handler: stored, then `ready`
    inst.reply(third, "C", None)
    assert inst.state["out"] == "B" and inst.state["bad"] == "C"                                     # a reply alone stores nothing of its own
    assert inst.reply(Effect("request", "q", "n", inst.epoch), "x", None) == [] and inst.state["n"] == 1      # an `into` that no step names is not stored
    inst.reply(second, "B\x00" + "x" * 9000, None)
    assert inst.state["out"] == "B" + "x" * (apps.TEXT_MAX - 1)                                    # cut like the text of a quiet read


def test_the_message_of_a_request_keeps_any_character_and_line_end_and_is_cut_by_value_and_in_all():
    t = "{y}\nline\ttwo"
    d = app(state={"t": t, "n": 3.0, "l": [1], "o": "", "a": "a" * 9000, "b": "b" * 9000, "c": "c" * 9000, "d": "d" * 9000, "e": "e"},
            on={"x": {"do": [{"ask": "a {t} b {n} c {o}.", "into": "o"}]}, "wide": {"do": [{"ask": "{a}", "into": "o"}]}, "all": {"do": [{"ask": "{b}{a}{c}{d}{e}", "into": "o"}]},
                "bad": {"do": [{"ask": "{l}", "into": "o"}]}, "calc": {"do": [{"ask": "=t + '!' + str(n)", "into": "o"}]}, "list": {"do": [{"ask": "=l", "into": "o"}]},
                "long": {"do": [{"ask": "x\n" * 999, "into": "o"}]}},
            keys={"1": ["x"], "2": ["wide"], "3": ["all"], "4": ["bad"], "5": ["calc"], "6": ["list"], "7": ["long"]})
    inst = Instance("x", d)

    def asked(key):
        return inst.event(0, key=key)
    assert [fx.text for fx in asked("1")] == ["a {y}\nline\ttwo b 3 c ."]                # the value is not read as a template again; 3.0 is 3
    assert len(asked("2")[0].text) == apps.TEXT_MAX
    assert len(asked("3")[0].text) == 32_000 and asked("3")[0].text.endswith("d" * (32_000 - 3 * apps.TEXT_MAX))      # 3 whole values, a part of the 4th, none of the 5th
    assert asked("5")[0].text == "{y}\nline\ttwo!3"
    assert asked("7")[0].text == "x\n" * 999
    for key, says in (("4", "needs text or a number"), ("6", "needs text or a number")):
        assert asked(key) == [] and says in inst.frame()["error"]


def test_a_request_may_attach_up_to_four_files_by_full_path_or_expression():
    d = app(state={"name": "a.txt", "o": ""},
            on={"go": {"do": [{"ask": "see", "into": "o", "attach": ["/home/a.txt", "='/home/' + name"]}]}, "none": {"do": [{"ask": "see", "into": "o"}]},
                "wrong": {"do": [{"ask": "see", "into": "o", "attach": ["=name"]}]}},
            keys={"g": ["go"], "n": ["none"], "w": ["wrong"]})
    inst = Instance("x", d)
    assert inst.event(0, key="g")[0].attach == ("/home/a.txt", "/home/a.txt") and inst.event(0, key="n")[0].attach == ()
    assert inst.event(0, key="w") == [] and "full paths" in inst.frame()["error"]

    def ok(**s):
        return validate_app({**d, "on": {"go": {"do": [{"ask": "q", "into": "o", **s}]}}, "keys": {}})
    assert ok(attach=["/a"] * 4) and ok(attach=["/" + "a" * 199])
    for bad, says in ((["/a"] * 5, "at most 4"), (["a.txt"], "full path"), ("/a", "at most 4"), ([5], "full path"), (["=nope"], "unknown name"), (["/" + "a" * 200], "full path")):
        with pytest.raises(AppError, match=says):
            ok(attach=bad)


def test_an_ask_with_neither_into_nor_reply_is_the_visible_turn_of_today_and_no_other_key_goes_with_it():
    inst = Instance("x", asker(on={"go": {"do": [{"ask": "weather {city}"}]}}))
    assert inst.event(0, key="g") == [Effect("ask", "weather Rome")] and inst.event(0, key="g")[0].attended is False
    for extra in ({"failed": {"on": "oops"}}, {"attach": ["/a"]}):
        with pytest.raises(AppError, match="failed and attach go with a request"):
            validate_app(asker(on={"go": {"do": [{"ask": "q", **extra}]}, "oops": {"args": ["a"], "do": []}}))


def ok_app(**on):
    """A good definition with handlers `on` added to a small base."""
    return app(state={"n": 0, "o": ""}, on={"back": {"args": ["text"], "do": [{"set": {"o": "=text"}}]}, "two": {"args": ["text", "w"], "do": [{"set": {"o": "=text"}}]},
                                           "noarg": {"do": [{"set": {"n": 1}}]}, **on}, view=[{"type": "text", "text": "=o"}])


@pytest.mark.parametrize("on, why", [
    ({"x": {"do": [{"ask": "q", "reply": {"on": "nope"}}]}}, "no handler 'nope'"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "noarg"}}]}}, "takes 0 values, and a reply gives its text first"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back", "with": [1]}}]}}, "takes 1 values, and a reply gives its text first"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "two"}}]}}, "takes 2 values, and a reply gives its text first"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}, "failed": {"on": "noarg"}}]}}, r"\.failed: handler 'noarg' takes 0 values, and a reply"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "two", "with": ["=zz"]}}]}}, "unknown name"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "two", "with": [[1]]}}]}}, "a number, text"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back", "more": 1}}]}}, "unknown key 'more'"),
    ({"x": {"do": [{"ask": "q", "reply": "back"}]}}, "must be an object"),
    ({"x": {"do": [{"ask": "q" * 2001, "into": "o"}]}}, "1 to 2000 characters"), ({"x": {"do": [{"ask": " ", "into": "o"}]}}, "1 to 2000 characters"),
    ({"x": {"do": [{"ask": "{zz}", "into": "o"}]}}, "{zz} is not a state variable"), ({"x": {"do": [{"ask": "=1 +", "into": "o"}]}}, "valid expression"),
    ({"x": {"do": [{"ask": 5, "into": "o"}]}}, "1 to 2000 characters"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}, "more": 1}]}}, "unknown key 'more'"),
    # what a trigger or a reply calls does not touch what the user sees or files
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}}]}, "back": {"args": ["text"], "do": [{"run": "ls"}]}}, "run without into is not allowed in a handler that a trigger or a reply calls"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}}]}, "back": {"args": ["text"], "do": [{"ask": "visible"}]}}, "ask without into or reply is not allowed in a handler that a trigger or a reply calls"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}}]}, "back": {"args": ["text"], "do": [{"open": "calc"}]}}, "open is not allowed in a handler that a trigger or a reply calls"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}}]}, "back": {"args": ["text"], "do": [{"if": "=1", "then": [{"close": True}]}]}}, "close is not allowed in a handler that a trigger or a reply calls"),
    ({"x": {"do": [{"ask": "q", "reply": {"on": "back"}, "failed": {"on": "bad"}}]}, "bad": {"args": ["text"], "do": [{"run": "ls"}]}}, "not allowed in a handler that a trigger or a reply calls"),
    ({"ready": {"args": ["v"], "do": [{"run": "ls", "into": "o"}]}}, "run without into is not allowed in a ready handler"),
    ({"start": {"do": [{"open": "calc"}]}}, "not allowed in a clock handler"), ({"tick": {"do": [{"close": True}]}}, "not allowed in a clock handler"),
])
def test_a_wrong_request_is_refused_with_one_sentence_that_says_where(on, why):
    with pytest.raises(AppError, match=why) as e:
        validate_app(ok_app(**on))
    assert "\n" not in str(e.value) and len(str(e.value)) < 400


def test_a_request_is_allowed_in_every_handler_and_a_handler_may_serve_a_button_and_a_trigger():
    ask = {"ask": "q {n}", "into": "o"}
    good = app(state={"n": 0, "o": ""}, tick=500,
               on={"tick": {"do": [ask]}, "start": {"do": [ask, {"run": "wc f", "into": "o"}]}, "ready": {"args": ["v"], "do": [{"ask": "again", "reply": {"on": "back"}}]},
                   "back": {"args": ["text"], "do": [ask, {"set": {"n": "=n + 1"}}, {"run": "wc f", "into": "o"}, {"if": "=n", "then": [ask]}]},
                   "go": {"do": [{"ask": "visible"}, {"run": "ls"}]}, "both": {"do": [ask, {"set": {"n": 1}}]}},
               triggers=[{"at": "open", "on": "both"}, {"every": "5m", "on": "both"}],
               keys={"b": ["both"], "g": ["go"]}, view=[{"type": "buttons", "items": [{"label": "b", "on_click": {"on": "both"}}]}])
    assert validate_app(good) is good and trial(good) == []
    for step in ({"ask": "visible"}, {"run": "ls"}):      # the same handler may not do what a trigger may not
        with pytest.raises(AppError, match="not allowed in a handler that a trigger or a reply calls"):
            validate_app({**good, "on": {**good["on"], "both": {"do": [step]}}})
    assert validate_app({**good, "triggers": [], "on": {**good["on"], "both": {"do": [{"ask": "visible"}]}}})      # called by a button only: the user's own


def test_an_app_that_binds_host_data_cannot_make_a_request():
    for step in ({"ask": "q", "into": "o"}, {"ask": "q", "reply": {"on": "back"}}):
        with pytest.raises(AppError, match="cannot ask a brain"):
            validate_app({**ok_app(x={"do": [step]}), "data": {"c": "host.cpu"}})


def test_the_hosts_of_a_definition_are_at_most_eight_plain_names():
    good = app(hosts=["wttr.in", "open-meteo.com"])
    assert validate_app(good) is good and Instance("x", good).hosts() == ("wttr.in", "open-meteo.com")
    assert Instance("x", app(hosts=[])).hosts() == () and Instance("x", app()).hosts() is None      # none named: nothing may be fetched; no key: not said
    for bad, says in (("wttr.in", "at most 8 host names"), ([f"h{i}.example" for i in range(9)], "at most 8 host names"), ([5], "give a host name"), ([".example.com"], "can only be typed by you"),
                      (["*.example.com"], "not a valid host name"), (["https://wttr.in"], "host name only"), (["Wttr.in"], "write the name as wttr.in"), (["wttr.in:80"], "without a port"),
                      ([""], "give a host name"), ([["a"]], "give a host name")):
        with pytest.raises(AppError, match=f"^hosts.*{says}"):
            validate_app(app(hosts=bad))


def triggered(*triggers, **kw):
    return app(state={"n": 0, "hits": 0, "seen": "", "zero": 0}, tick=500,
               on={"tick": {"do": [{"set": {"n": "=n + 1"}}]}, "hit": {"args": ["by"], "do": [{"set": {"hits": "=hits + by"}}]},
                   "ask": {"args": ["by"], "do": [{"ask": "n is {n}", "into": "seen"}]}, "boom": {"do": [{"set": {"n": "=n / zero"}}]}},
               triggers=list(triggers), view=[{"type": "display", "text": "=str(hits)"}], **kw)


@pytest.mark.parametrize("trigger, why", [
    ({"at": "open"}, "needs 'on'"), ({"on": "hit"}, "is {\"at\": \"open\""), ({"at": "open", "on": "hit", "with": [1], "when": "=n"}, "unknown key"), ({"at": "start", "on": "hit", "with": [1]}, 'at is "open"'),
    ({"at": "open", "on": "nope"}, "no handler 'nope'"), ({"at": "open", "on": "hit"}, "takes 1 values in 'with'"), ({"at": "open", "on": "hit", "with": ["=zz"]}, "unknown name"),
    ({"when": "n > 1", "on": "boom"}, "when needs an expression"), ({"when": "=zz", "on": "boom"}, "unknown name 'zz'"), ({"when": "=1 +", "on": "boom"}, "valid expression"),
    ({"every": 15, "on": "boom"}, "every is text such as"), ({"every": "15 m", "on": "boom"}, "every is text such as"), ({"every": "4m", "on": "boom"}, "every is text such as"),
    ({"every": "299s", "on": "boom"}, "every is text such as"), ({"every": "25h", "on": "boom"}, "every is text such as"), ({"every": "86401s", "on": "boom"}, "every is text such as"),
    ({"every": "1.5h", "on": "boom"}, "every is text such as"), ({"every": "0m", "on": "boom"}, "every is text such as"), ({"every": "15M", "on": "boom"}, "every is text such as"),
    ({"every": "-5m", "on": "boom"}, "every is text such as"), ({"every": "", "on": "boom"}, "every is text such as"), ({"every": "015m", "on": "boom"}, "every is text such as"),
    ("every 5m", "is {\"at\": \"open\""), ({"at": "open", "on": ["boom"]}, "no handler"),
])
def test_a_wrong_trigger_is_refused_with_one_sentence_that_says_where(trigger, why):
    with pytest.raises(AppError, match=why) as e:
        validate_app(triggered(trigger))
    assert str(e.value).startswith("triggers[0]") and "\n" not in str(e.value) and len(str(e.value)) < 400


def test_triggers_are_a_list_of_at_most_eight_and_every_goes_from_five_minutes_to_a_day():
    for every in ("5m", "300s", "1h", "24h", "86400s", "90m"):
        assert validate_app(triggered({"every": every, "on": "boom"}))
    assert validate_app(triggered(*[{"at": "open", "on": "boom"}] * 8))
    for bad in (triggered(*[{"at": "open", "on": "boom"}] * 9), triggered({"at": "open", "on": "boom"}) | {"triggers": {"at": "open"}}):
        with pytest.raises(AppError, match="^triggers: must be a list of at most 8 triggers"):
            validate_app(bad)
    assert [apps.every_seconds(t) for t in ("5m", "300s", "1h", "24h", "4m", "x", None, 5)] == [300, 300, 3600, 86400, None, None, None, None]


def test_the_open_triggers_fire_in_order_after_start_and_not_in_start_and_each_has_its_values():
    d = triggered({"at": "open", "on": "hit", "with": [5]}, {"every": "5m", "on": "hit", "with": [100]}, {"at": "open", "on": "ask", "with": ["=n"]}, {"at": "open", "on": "hit", "with": ["=n"]})
    inst = Instance("x", d)
    assert inst.start({}) == [] and inst.state["hits"] == 0                              # `start` runs the handler of the clock only: a retry must not fire them
    assert inst.opened() == [Effect("request", "n is 1", "seen")] and inst.state["hits"] == 6 and inst.frame()["error"] is None
    assert inst.opened(inst.epoch + 1) == [] and inst.state["hits"] == 6                 # not the epoch of the host's ticket: nothing
    epoch = inst.epoch
    inst.reset()
    assert inst.opened(epoch) == [] and inst.state["hits"] == 0 and inst.opened(inst.epoch) != [] and inst.state["hits"] == 5
    assert all(fx.attended is False for fx in Instance("x", d).opened())                 # nobody clicked: a trigger's request is unattended
    inst.close()
    assert inst.opened() == [] and inst.timer(1) == []


def test_each_every_trigger_is_a_timer_that_the_host_runs_by_its_index():
    d = triggered({"at": "open", "on": "hit", "with": [1]}, {"every": "15m", "on": "hit", "with": [10]}, {"when": "=n > 99", "on": "hit", "with": [1]}, {"every": "1h", "on": "ask", "with": [0]})
    inst = Instance("x", d)
    inst.start({})
    assert inst.timers() == [(1, 900), (3, 3600)]
    assert inst.timer(1) == [] and inst.state["hits"] == 10
    fx = inst.timer(3)
    assert fx == [Effect("request", "n is 1", "seen")] and fx[0].attended is False
    for index in (0, 2, 4, -1, True, "1", None):
        assert inst.timer(index) == [], index                                            # not a timer
    assert inst.state["hits"] == 10
    epoch = inst.epoch
    inst.reset()
    assert inst.timer(1, epoch) == [] and inst.state["hits"] == 0 and inst.timer(1, inst.epoch) == [] and inst.state["hits"] == 10
    assert Instance("x", app()).timers() == []


def test_a_when_trigger_fires_once_each_time_its_expression_goes_from_false_to_true():
    inst = Instance("x", triggered({"when": "=n >= 2", "on": "hit", "with": [1]}))
    inst.start({})
    assert inst.state["n"] == 1 and inst.state["hits"] == 0                              # false before the first look and after it
    for _ in range(3):
        inst.tick({})
    assert inst.state["n"] == 4 and inst.state["hits"] == 1                              # it went true at the second tick, and stayed true
    inst.event(0, key="x")
    inst.reset()                                                                         # after a reset it counts as false again
    inst.start({})
    assert inst.state["hits"] == 0
    inst.tick({})
    assert inst.state["hits"] == 1
    again = Instance("x", {**triggered({"when": "=n >= 1", "on": "hit", "with": [1]})})
    again.start({})
    assert again.state["hits"] == 1                                                      # true at the first look: it fires, after start


def test_a_when_trigger_goes_false_and_true_again_and_a_hot_reload_does_not_fire_it_again():
    d = triggered({"when": "=n % 2 == 0", "on": "hit", "with": [1]})
    inst = Instance("x", d)
    inst.start({})
    hits = []
    for _ in range(5):
        inst.tick({})
        hits.append(inst.state["hits"])
    assert hits == [1, 1, 2, 2, 3]
    assert inst.replace({**d, "title": "T2"}) is False
    inst.tick({})
    assert inst.state["hits"] == 3                                                       # n is 7: false, and the same expression had not changed
    inst.tick({})
    assert inst.state["hits"] == 4
    inst.replace({**d, "triggers": [{"when": "=n % 2 == 0", "on": "hit", "with": [10]}]}, keep=False)
    assert inst.state["hits"] == 0


def test_a_when_that_cannot_be_evaluated_counts_as_false_and_shows_no_error():
    inst = Instance("x", triggered({"when": "=1 / zero > 0", "on": "hit", "with": [1]}, {"when": "=1 / (n - 1) > 0", "on": "hit", "with": [1]}))
    inst.start({})
    assert inst.state["hits"] == 0 and inst.frame()["error"] is None                    # (both fail: zero, and n - 1 is 0)
    inst.tick({})
    assert inst.state["hits"] == 1 and inst.frame()["error"] is None                     # the second one is fine from n = 2


def test_the_conditions_are_all_looked_at_once_and_a_trigger_that_changes_one_waits_for_the_next_call():
    d = app(state={"a": False, "b": False, "log": ""}, tick=500, on={"tick": {"do": []}, "pa": {"do": [{"set": {"b": True, "log": "=log + 'a'"}}]}, "pb": {"do": [{"set": {"log": "=log + 'b'"}}]},
                                                                      "flip": {"do": [{"set": {"a": True}}]}}, keys={"f": ["flip"]},
            triggers=[{"when": "=a", "on": "pa"}, {"when": "=b", "on": "pb"}], view=[{"type": "text", "text": "=log"}])
    inst = Instance("x", d)
    inst.start({})
    inst.event(0, key="f")
    assert inst.state["log"] == "a"                                                      # b became true while the call ran: not looked at again in it
    inst.tick({})
    assert inst.state["log"] == "ab"
    inst.tick({})
    assert inst.state["log"] == "ab"


def test_the_effects_of_triggers_count_in_the_cap_of_the_call_and_the_error_of_one_is_not_hidden_by_the_next():
    ask = {"ask": "q", "into": "seen"}
    d = triggered({"when": "=n >= 2", "on": "many"}, {"when": "=n >= 2", "on": "one"}, {"when": "=n >= 2", "on": "hit", "with": [1]})
    d["on"].update({"many": {"do": [{"set": {"hits": 50}}, *[ask] * 8]}, "one": {"do": [ask]}, "tick": {"do": [{"set": {"n": "=n + 1"}}, ask]}})
    inst = Instance("x", validate_app(d))
    inst.start({})
    effects = inst.tick({})
    assert "at most 8 effects" in inst.frame()["error"] and inst.state["hits"] == 1       # the tick's own and the 8 of the first trigger are past the cap: none of that trigger's work stands
    assert effects == [Effect("request", "q", "seen")] * 2                           # the tick's, and the second trigger's that fits (1 + 1), and the error is not hidden by it
    inst.tick({})
    assert "at most 8 effects" in inst.frame()["error"]                                   # it stays until a trigger runs again


def test_a_failed_trigger_changes_nothing_and_shows_its_error_while_the_rest_of_the_call_stands():
    inst = Instance("x", triggered({"at": "open", "on": "boom"}, {"at": "open", "on": "hit", "with": [3]}))
    inst.start({})
    inst.opened()
    assert inst.state["hits"] == 3 and inst.state["n"] == 1 and "zero" in inst.frame()["error"]      # the first failed; the second ran after it, and did not hide the error


@pytest.mark.parametrize("call", [lambda i, fx: i.reply(fx, "t", None), lambda i, fx: i.refused(fx, "p", None), lambda i, fx: i.opened(), lambda i, fx: i.timer(0),
                                  lambda i, fx: i.timers(), lambda i, fx: i.hosts()], ids=["reply", "refused", "opened", "timer", "timers", "hosts"])
def test_the_new_calls_hold_the_lock_of_the_instance(call):
    inst = Instance("x", {**asker(), "hosts": ["wttr.in"], "triggers": [{"every": "5m", "on": "go"}]})
    [fx] = inst.event(0, key="g")
    done = threading.Event()
    with inst._lock:
        t = threading.Thread(target=lambda: (call(inst, fx), done.set()))
        t.start()
        assert not done.wait(0.2)                                                         # it waits for the lock another thread holds
    t.join(5)
    assert done.is_set()


def test_a_trial_fires_the_open_triggers_the_timers_and_every_reply_and_failed_handler():
    base = asker(state={"city": "Rome", "note": "", "bad": "", "n": 0, "zero": 0})
    assert trial(base) == []
    boom = {"set": {"n": "=1 / zero"}}
    for place in ("got", "oops"):
        d = {**base, "on": {**base["on"], place: {"args": base["on"][place]["args"], "do": [boom]}}}
        assert any("key g: " in p and "division by zero" in p for p in trial(d)), place
    on = {**base["on"], "bang": {"do": [boom]}}
    assert any(": drawn: " in p and "division by zero" in p for p in trial({**base, "on": on, "triggers": [{"at": "open", "on": "bang"}]}))
    assert any(": timer 0: " in p and "division by zero" in p for p in trial({**base, "on": on, "triggers": [{"every": "5m", "on": "bang"}]}))


def test_a_trial_stops_a_chain_of_replies_that_ask_again_and_runs_nothing_outside():
    d = app(state={"n": 0, "o": ""}, on={"go": {"do": [{"ask": "q", "reply": {"on": "again"}}]}, "again": {"args": ["t"], "do": [{"set": {"n": "=n + 1"}}, {"ask": "q", "reply": {"on": "again"}, "failed": {"on": "again"}}]}},
            keys={"g": ["go"]}, view=[{"type": "text", "text": "=str(n)"}])
    assert trial(d) == []
    inst = Instance("x", d)
    [fx] = inst.event(0, key="g")
    while fx:
        [fx] = inst.reply(fx, "again", None)
        if inst.state["n"] >= 30:
            break
    assert inst.state["n"] == 30                                                         # a callback may ask again, without end: the host bounds it (they count as unattended)


# ---- #63: panes (a marker in the flat view), `span` as an expression, flat buttons ------------------------------------------------------------
def paned(side=False, w=6, view=None, **kw):
    """Three columns under a heading: `side` shows the last one, `w` is the span of the middle one; the last holds a text that divides by `k` and a button
    whose handler divides by zero (neither is a fault until the column shows)."""
    return app(state={"side": side, "w": w, "n": 1, "k": 5, "items": []},
               on={"open": {"do": [{"set": {"side": True}}]}, "wide": {"args": ["v"], "do": [{"set": {"w": "=v"}}]}, "add": {"args": ["t"], "do": [{"set": {"items": "=push(items, [t], 9)"}}]},
                   "boom": {"do": [{"set": {"n": "=1 / 0"}}]}, "tick": {"do": [{"set": {"n": "=n + 1"}}]}},
               view=view or [{"type": "text", "text": "head"}, {"type": "pane", "span": 3},
                             {"type": "buttons", "variant": "flat", "align": "left", "items": [{"label": "Open", "on_click": {"on": "open"}}, {"label": "Wide", "on_click": {"on": "wide", "with": [9]}}]},
                             {"type": "pane", "span": "=w"}, {"type": "text", "text": "main"}, {"type": "form", "fields": [{"name": "q"}], "submit": {"on": "add", "with": ["=q"]}},
                             {"type": "pane", "span": 3, "show": "=side"}, {"type": "text", "text": "=str(10 // k)"}, {"type": "button", "label": "Boom", "on_click": {"on": "boom"}}], **kw)


def test_a_span_is_a_number_or_an_expression_that_gives_one_and_the_frame_carries_the_number():
    s = Screen("p", paned())
    assert [(b["id"], b["type"], b.get("span")) for b in s.frame["blocks"]] == [(0, "text", None), (1, "pane", 3), (2, "buttons", None), (3, "pane", 6), (4, "text", None), (5, "form", None)]
    s.inst.event(s.frame["rev"], block=2, item=1)                            # Wide: the handler sets w to 9
    assert s.frame["blocks"][3]["span"] == 9 and not s.frame["error"]
    for bad in ("x", 0, 13, True, 2.5, None):
        s = Screen("p", paned(w=bad))
        assert "cannot draw this app" in s.frame["error"] and "span" in s.frame["error"], bad
        assert trial(paned(w=bad)) and "span" in trial(paned(w=bad))[0], bad     # the trial refuses an app that cannot draw its own first frame
    d = paned()
    d["view"][3]["span"] = "=w + 1"
    assert Screen("p", d).frame["blocks"][3]["span"] == 7 and trial(d) == []
    for bad in (None, {}, 13, True, "w", "=nope"):
        d = paned()
        d["view"][3]["span"] = bad
        with pytest.raises(AppError, match="span|unknown name"):
            validate_app(d)


def test_the_reference_says_a_span_expression_gives_a_whole_number_and_names_the_keys_it_accepts():
    """`=6/2` is 3.0 and refused, `=6//2` is 3; the reference tells both, and the key names it lists are the ones that `keys` takes (and `Return` is refused)."""
    d = paned()
    d["view"][3]["span"] = "=6/2"
    assert "cannot draw this app" in Screen("p", d).frame["error"]
    d["view"][3]["span"] = "=6//2"
    assert Screen("p", d).frame["blocks"][3]["span"] == 3
    assert "use // not /" in PT.app_reference()
    listed = re.search(r"Keys: a character, ctrl\+x, ([a-z ]+)\.", PT.app_reference()).group(1).split()
    assert "enter" in listed and "pagedown" in listed and all(apps.KEY.fullmatch(k) for k in listed) and len(listed) == 13
    d = paned()
    d["keys"] = {"Return": ["add", "x"]}
    with pytest.raises(AppError, match="not a key name"):
        validate_app(d)


def test_the_tree_app_a_brain_writes_from_the_reference_alone_opens_and_closes_a_parent_and_keeps_a_leaf_a_leaf():
    """The app a reader of REFERENCE writes for a tree: the ids of the open parents in a list changed by `toggle`, `expanded` null for a leaf (what `push(open, id, 100)` with
    `contains` did not give: it never closed, and a leaf got an `expanded` of false)."""
    for said in ('"expanded": "=contains(open, it.id)"', '{"set": {"open": "=toggle(open, id)"}}', "toggle(list,x)", "find(rows,i,x)", "null or absent: a leaf"):
        assert said in PT.app_reference()
    items = [{"id": "docs", "label": "Docs", "depth": 0, "kids": True}, {"id": "guide", "label": "Guide", "depth": 1}, {"id": "api", "label": "Api", "depth": 1, "kids": True},
             {"id": "calls", "label": "Calls", "depth": 2}, {"id": "notes", "label": "Notes", "depth": 0}]
    defn = {"title": "Files", "state": {"items": items, "open": [], "sel": ""},
            "on": {"flip": {"args": ["id"], "do": [{"set": {"open": "=toggle(open, id)"}}]}, "pick": {"args": ["id"], "do": [{"set": {"sel": "=id"}}]}},
            "view": [{"type": "tree", "selected": "=sel", "on_click": {"on": "pick", "with": ["=id"]}, "on_toggle": {"on": "flip", "with": ["=id"]},
                      "items": {"each": "=items", "item": {"id": "=it.id", "label": "=it.label", "depth": "=it.depth", "expanded": "=contains(open, it.id) if it.kids else None"}}},
                     {"type": "text", "text": '=find(items, "id", sel).label + " selected"', "show": "=sel"}]}
    assert validate_app(defn) and apps.trial(defn) == []
    s = Screen("f", defn)
    shown = lambda: [(it["id"], it.get("expanded")) for it in s.block(0)["items"]]
    flip = lambda i: s.inst.event(s.frame["rev"], block=0, item=i, act="toggle")
    assert shown() == [("docs", False), ("notes", None)]                       # a parent is shut, a leaf has no `expanded` at all
    flip(0)
    assert shown() == [("docs", True), ("guide", None), ("api", False), ("notes", None)] and s.inst.state["open"] == ["docs"]
    flip(2)
    assert shown() == [("docs", True), ("guide", None), ("api", True), ("calls", None), ("notes", None)]
    flip(0)                                                                    # docs shuts: everything under it goes, and the app keeps api open
    assert shown() == [("docs", False), ("notes", None)] and s.inst.state["open"] == ["api"]
    flip(0)
    assert shown() == [("docs", True), ("guide", None), ("api", True), ("calls", None), ("notes", None)] and s.inst.state["open"] == ["api", "docs"]
    flip(1)                                                                    # a leaf's arrow is nothing: the frame has no parent there
    assert s.inst.state["open"] == ["api", "docs"]
    s.inst.event(s.frame["rev"], block=0, item=3, act="click")
    assert s.inst.state["sel"] == "calls" and any(b.get("text") == "Calls selected" for b in s.frame["blocks"])


def test_a_pane_marker_takes_only_span_and_show_and_a_shut_pane_hides_its_blocks_up_to_the_next_marker_without_evaluating_them(monkeypatch):
    for key in ("tone", "text", "items"):
        d = paned()
        d["view"][1][key] = "x"
        with pytest.raises(AppError, match="unknown key"):
            validate_app(d)
    d = paned()
    d["state"]["k"] = 0                                                   # the text of the side column divides by zero, but is not drawn
    s = Screen("p", d)
    assert {b["id"] for b in s.frame["blocks"]} == {0, 1, 2, 3, 4, 5} and not s.frame["error"]
    s.inst.event(s.frame["rev"], block=2, item=0)                         # Open
    assert "cannot draw this app" in s.frame["error"] and "division" in s.frame["error"]
    from tmk import uiexpr
    many = [{"type": "text", "text": "x"}, {"type": "pane", "span": 4, "show": "=side"}] + [{"type": "text", "text": {"each": "=xs", "item": "=str(it)"}}] * 5
    monkeypatch.setattr(uiexpr, "EVENT_FUEL", 400)
    shut, opened = paned(view=many), paned(side=True, view=many)
    shut["state"]["xs"] = opened["state"]["xs"] = list(range(200))
    s = Screen("p", shut)
    assert not s.frame["error"] and [b["type"] for b in s.frame["blocks"]] == ["text"]      # a column that is shut is not in the frame and costs no fuel
    assert "too much work" in Screen("p", opened).frame["error"]                                   # and the same column open does


def test_an_event_for_a_marker_or_a_block_of_a_shut_column_is_ignored_and_keys_and_ticks_go_on():
    s = Screen("p", paned(keys={"o": ["open"]}, tick=1000))
    rev, n = s.frame["rev"], s.inst.state["n"]
    for block in (1, 3, 6, 7, 8, 99):                                      # a marker, a block of the shut column, none at all: nothing runs
        assert s.inst.event(rev, block=block, item=0) == [] and s.inst.state["n"] == n and not s.inst.state["side"], block
    s.inst.tick({})
    assert s.inst.state["n"] == n + 1
    s.inst.event(s.frame["rev"], block=5, values={"q": "milk"})            # a form in a column that is open takes its value
    assert s.inst.state["items"] == [["milk"]]
    s.inst.event(s.frame["rev"], key="o")                                  # a key opens the side column
    assert s.inst.state["side"] is True and s.frame["blocks"][-1]["id"] == 8
    assert s.inst.event(rev, block=8, item=0) == [] and s.inst.state["n"] == n + 1      # a client that saw the frame without Boom: its click is ignored, not run


def test_a_handler_behind_a_column_that_starts_shut_is_checked_like_one_behind_a_block_that_is_not_shown():
    """Only what is on screen is tried; the definition's own checks (the handler exists, takes these values, the names are known) hold for every block, shown or not."""
    plain = paned(view=[{"type": "text", "text": "x"}, {"type": "button", "label": "Boom", "on_click": {"on": "boom"}, "show": "=side"}])
    assert trial(paned()) == [] and trial(plain) == []                    # `boom` divides by zero, and neither is ever clicked by the trial
    for d in (paned(), plain):
        d["view"][-1]["on_click"] = {"on": "nobody"}
        with pytest.raises(AppError, match="no handler 'nobody'"):
            validate_app(d)
    assert trial(paned(side=True))                                        # the same block when its column starts open: tried, and Boom is reported


def test_buttons_may_be_flat_and_packed_left_and_nothing_else_is_taken():
    d = app(view=[{"type": "buttons", "variant": "flat", "align": "left", "items": [{"label": "a", "on_click": {"on": "x"}}]}], on={"x": {"do": []}})
    assert validate_app(d)
    assert Screen("p", d).frame["blocks"][0]["variant"] == "flat" and trial(d) == []
    for key, bad in (("variant", "bold"), ("variant", "Flat"), ("align", "right"), ("align", "center"), ("variant", 1)):
        e = copy.deepcopy(d)
        e["state"], e["view"][0][key] = {"pick": bad}, "=pick"                  # an expression gives the key a value the page cannot take: the app is refused its frame
        assert "cannot draw" in Screen("p", e).frame["error"], (key, bad)
    e = copy.deepcopy(d)
    e["view"][0]["variant"] = "=nope"
    with pytest.raises(AppError, match="unknown name"):
        validate_app(e)


# ---- an expression error names where it happened (#102): the brain that wrote the app can fix only what it can find ----------------------------------------------

def test_a_failing_expression_of_the_view_names_its_block_and_key_and_the_expression():
    d = app(data={"b": "tmk.brains"}, view=[{"type": "text", "text": "hi"}, {"type": "table", "columns": ["a"], "rows": {"each": "=b.recent", "item": [["=num(it)", "x"]]}}])
    got = trial(d)
    assert got == ['with sample data: drawn: cannot draw this app: view.1 (table) "rows.item[0].0.0": num needs a number, not object; the expression is num(it)']
    d["view"][1]["rows"] = "=num(b)"
    assert 'view.1 (table) "rows": num needs a number, not object; the expression is num(b)' in trial(d)[0]


def test_where_it_happened_covers_show_the_title_a_long_expression_and_a_handler_in_an_if():
    long = "=" + " + ".join(["1"] * 30) + " + 1 / 0"
    assert 'view.0 (text) "text": division by zero' in trial(app(view=[{"type": "text", "text": long}]))[0] and "the expression is" not in trial(app(view=[{"type": "text", "text": long}]))[0]
    assert 'view.0 (text) "show": division by zero' in trial(app(view=[{"type": "text", "text": "x", "show": "=1 / 0"}]))[0]
    assert "cannot draw this app: the title: division by zero" in trial(app(title="=1 / 0"))[0]
    nested = app(state={"n": 0}, tick=1000, on={"tick": {"do": [{"set": {"n": 1}}, {"if": "=n == 1", "then": [{"set": {"n": 2}}, {"set": {"n": "=1 / 0"}}]}]}})
    assert "handler tick step 2.2 (set 'n'): division by zero; the expression is 1 / 0" in trial(nested)[0]
    cond = app(tick=1000, on={"tick": {"do": [{"if": "=1 / 0", "then": []}]}})
    assert "handler tick step 1 (if): division by zero; the expression is 1 / 0" in trial(cond)[0]


def test_a_budget_that_ran_out_is_not_a_fault_of_the_definition_and_is_not_dressed_as_one():
    from tmk.uiexpr import ExprError, Late
    e = Late("ran out")
    assert apps._located(e, "view.0 (text)") is e and isinstance(apps._located(ExprError("x"), "w"), ExprError) and not isinstance(apps._located(ExprError("x"), "w"), Late)
    once = apps._located(ExprError("x"), "inner")
    assert apps._located(once, "outer") is once      # located once, at the innermost


def test_a_refusal_of_the_layer_says_the_whole_place_of_the_fault(tmp_path):
    from tmk.uilayer import UILayer, UILayerError
    layer = UILayer(U.StateDir(str(tmp_path / "state")), bytes(range(32)))
    bad = app(data={"b": "tmk.brains"}, view=[{"type": "text", "text": "=num(b)"}])
    with pytest.raises(UILayerError) as e:
        layer.put_app("t", bad, "brain:x")
    assert 'view.0 (text) "text": num needs a number, not object; the expression is num(b)' in str(e.value)


def test_a_visible_run_may_name_a_failed_handler_and_a_quiet_read_may_not():
    base = {"state": {"seen": ""}, "on": {"bad": {"args": ["why"], "do": [{"set": {"seen": "=why"}}]}}}
    ok = app(**{**base, "on": {**base["on"], "go": {"do": [{"run": "rm x", "failed": {"on": "bad"}}]}}})
    validate_app(ok)
    for step, said in (({"run": "ls", "into": "seen", "failed": {"on": "bad"}}, "a quiet read has none"), ({"run": "rm x", "failed": {"on": "nope"}}, "no handler 'nope'"),
                       ({"run": "rm x", "failed": {"on": "bad", "with": [1]}}, "takes 1 values")):
        with pytest.raises(AppError, match=said):
            validate_app(app(**{**base, "on": {**base["on"], "go": {"do": [step]}}}))
    with pytest.raises(AppError, match="run without into is not allowed"):      # the handler that hears a failure is a system handler: it only sets and reads
        validate_app(app(**{**base, "on": {"bad": {"args": ["why"], "do": [{"run": "rm x"}]}, "go": {"do": [{"run": "rm x", "failed": {"on": "bad"}}]}}}))


def test_what_is_behind_a_visible_line_runs_after_it_with_the_handler_values_and_a_failed_line_calls_its_handler():
    d = app(state={"note": "", "n": 0}, on={"del": {"args": ["p"], "do": [{"set": {"n": "=n + 1"}}, {"run": "rm {p}", "failed": {"on": "bad", "with": ["=p"]}}, {"set": {"note": "='gone ' + p"}},
                                                                    {"if": "=n > 0", "then": [{"run": "ls {p}"}, {"set": {"n": "=n + 5"}}]}, {"set": {"note": "=note + '!'"}}]},
                                  "bad": {"args": ["why", "p"], "do": [{"set": {"note": "=p + ': ' + why"}}]}})
    inst = Instance("x", d)
    inst.start({})
    first = inst._call("del", ["a"], "event")
    assert first == [Effect("run", "rm a", failed=("bad", ("a",)))] and inst.state == {"note": "", "n": 1}      # only what comes before the line is made
    second = inst.resume(first[0].then)
    assert second == [Effect("run", "ls a")] and inst.state["note"] == "gone a"      # the rest of the branch and what follows the `if` still wait for the second line
    assert inst.resume(second[0].then) == [] and inst.state == {"note": "gone a!", "n": 6}
    inst.state["note"] = ""
    assert inst.refused(first[0], "no such command", None) == [] and inst.state["note"] == "a: no such command"


# ---- the state as files (apps.state_text / state_value / Instance.keep / restore) -----------------------------------------------------------

STATE_APP = {"title": "S", "state": {"t": "", "n": 0, "x": 0.5, "b": False, "l": [], "o": {"a": 1}, "z": None}, "view": [{"type": "text", "text": "=t"}]}


@pytest.mark.parametrize("default, value, text", [
    ("", "hello there", "hello there\n"), ("", "", "\n"), ("", "a\nb\n", "a\nb\n\n"), ("", "a\x1bb", "ab\n"),     # text as it is, one line end after it, control characters out
    (0, 5, "5\n"), (0, -12, "-12\n"), (0.5, 2.5, "2.5\n"), (0, 3.0, "3.0\n"), (False, True, "true\n"), (False, False, "false\n"),
    ([], [1, "a", None], '[1, "a", null]\n'), ({}, {"k": [1]}, '{"k": [1]}\n'), (None, None, "null\n"), ("", "é", "é\n"), ([], ["é"], '["é"]\n'), ([], ["\ud800"], '["\\ud800"]\n'),
])
def test_a_state_variable_is_a_file_by_the_type_its_definition_declares_and_reads_back_equal(default, value, text):
    assert apps.state_text(default, value) == text
    assert apps.state_value(default, text) == (value if value != "a\x1bb" else "ab")


@pytest.mark.parametrize("default, value", [(0, "5"), ("", 5), (False, 1), (0, True), ([], {}), ({}, []), (None, 0), (0, None)])
def test_a_value_of_another_type_than_declared_is_saved_as_the_default(default, value):
    assert apps.state_value(default, apps.state_text(default, value)) == default


@pytest.mark.parametrize("default, text", [
    (0, "five\n"), (0, ""), (0, "5 6"), (0, "NaN"), (0, "Infinity"), (0, "true"), (0, '"5"'), (False, "yes"), (False, "1"), ([], "[1,"), ([], "{}"), ({}, "[]"), (None, "0"),
    ([], "[" * 100000 + "]" * 100000),
])
def test_a_file_that_is_not_its_declared_type_costs_that_variable_only(default, text):
    app = {"title": "S", "state": {"v": default, "other": 3}, "view": [{"type": "text", "text": "x"}]}
    i = Instance("s", app)
    assert not i.restore({"v": text}) and i.state == {"v": default, "other": 3}      # (JSON that is none, one of another type, NaN, one too deep: nothing is taken)
    assert i.restore({"v": text, "other": "7"}) and i.state == {"v": default, "other": 7}


@pytest.mark.parametrize("text, want", [("5", 5), (" 5 \n\n", 5), ("5.5e1\n", 55.0), ("-0\n", 0)])
def test_a_number_file_may_be_made_by_hand(text, want):
    assert apps.state_value(0, text) == want
    assert apps.state_value("", "5") == "5" and apps.state_value("", "5\n\n") == "5\n"      # (text loses one line end only)


def test_keep_and_restore_make_the_same_state_and_a_damaged_variable_costs_only_itself():
    a = Instance("s", STATE_APP)
    a.state = {"t": "x y", "n": 7, "x": 1.5, "b": True, "l": [1, 2], "o": {"q": [True]}, "z": None}
    files, trust = a.keep()
    assert sorted(files) == sorted(STATE_APP["state"]) and files["n"] == "7\n" and trust == a.trust
    b = Instance("s", STATE_APP)
    assert b.restore(files) and b.state == a.state
    files["n"], files["l"], files["gone"] = "seven", "[1", "9"        # one is not a number, one is not JSON, one is not in the definition
    c = Instance("s", STATE_APP)
    assert c.restore(files) and c.state == {**a.state, "n": 0, "l": []} and "gone" not in c.state
    d = Instance("s", STATE_APP)
    assert not d.restore({"n": "seven", "gone": "1"}) and d.state == STATE_APP["state"]      # nothing readable: nothing restored


def test_restore_lowers_the_instance_by_the_trust_of_the_files_and_an_app_with_host_data_or_a_line_starts_fresh():
    from tmk.security import Trust
    a = Instance("s", STATE_APP)
    assert a.trust >= Trust.LOCAL and a.restore({"n": "3"}, Trust.WEB) and a.trust == Trust.WEB and a.state["n"] == 3
    host = {**STATE_APP, "data": {"cpu": "host.cpu"}}
    h = Instance("s", host)
    assert h.keep()[0] == {} and not h.restore({"n": "3"}) and h.state["n"] == 0
    line = {"title": "S", "state": {"out": ""}, "face": "<p>x</p>", "line": {"into": "out"}}
    assert Instance("s", line).keep()[0] == {}


def test_a_state_that_would_pass_64_kb_is_not_restored():
    app = {"title": "S", "state": {"a": "", "b": ""}, "view": [{"type": "text", "text": "=a"}]}
    big = "x" * 40000
    i = Instance("s", app)
    assert not i.restore({"a": big + "\n", "b": big + "\n"}) and i.state == {"a": "", "b": ""}


def test_a_line_apps_output_is_transient_nothing_of_it_is_kept_and_a_planted_file_is_not_taken_back():
    """3e2: the output of a `line` may not reach an app that asks a brain (a `line` app may not), so like a terminal's scrollback it is not kept; a file planted under its state is refused too."""
    inst = apps.Instance("term", {"title": "Shell", "state": {"out": ""}, "line": {"into": "out", "hint": "type"}, "face": "<pre id=o></pre>"})
    inst.state["out"] = "$ ls\nsecret.txt\n"
    assert inst.keep()[0] == {}
    assert inst.restore({"out": '"planted"'}) is False and inst.state["out"] == "$ ls\nsecret.txt\n"
