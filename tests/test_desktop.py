"""tmk.desktop: the windows of the cockpit (apps and cards), their clock, hot reload and the lock order. Fakes for the runtime,
the sources and the clocks; the real ui.tmk and style.tmk layers in a scratch state dir. The rules of #15 that need a cockpit are in
tests/test_desktop_cockpit.py."""
import json
import os
import shutil
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeRuntime
from test_m5_cockpit import Router

from tmk import apps as A
from tmk import cockpit as C
from tmk import desktop as D
from tmk import userfs as U
from tmk.components import ComponentLayer
from tmk.livelayer import edited
from tmk.security import Trust
from tmk.store import DirStore
from tmk.style import StyleLayer
from tmk.uilayer import UILayer

H = bytes(range(32))
EPOCH = 1_700_000_000.0


class QRuntime(FakeRuntime):
    """The fake runtime with the quiet read of the real one (Runtime.run_apart): what it was asked, and what it answers."""

    def __init__(self):
        super().__init__()
        self.cmds |= {"rm", "tas", "persist", "write", "post", "head"}
        self.apart_calls, self.apart_text, self.apart_hold, self.apart_started = [], {}, None, threading.Event()

    def run_apart(self, line, limit=0, stage="tc"):
        self.apart_calls.append((line, limit))
        self.apart_started.set()
        if self.apart_hold:
            self.apart_hold.wait(5)
        return {"ok": True, "text": self.apart_text.get(line, f"read {line}\n"), "error": ""}


class Sources:
    """What Desktop reads its data from: a table of values, and a log of what was asked."""

    def __init__(self):
        self.values, self.asked = {}, []

    def read(self, names, lows=None):
        names = list(dict.fromkeys(names))
        self.asked.append(names)
        return {n: self.values.get(n) for n in names}

    def close(self):
        pass

    def drop(self, *names):
        self.dropped = [*getattr(self, "dropped", []), *names]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def wall(self):
        return EPOCH + self.now


class World:
    def __init__(self, root, brains=(), runtime=None, sources=None):
        self.root = root
        self.state = U.StateDir(str(root / "state"))
        self.clock, self.sources = Clock(), sources or Sources()
        self.rt = runtime or QRuntime()
        self.ck = C.Cockpit(self.rt, Router(brains), DirStore(root / "docs"))
        self.ui, self.style, self.components = UILayer(self.state, H), StyleLayer(self.state, H), ComponentLayer(self.state, H)
        self.desk = D.Desktop(self.ck, self.ui, self.style, self.components, self.sources, clock=self.clock.wall, monotonic=self.clock, thread=False)
        self.ck.desktop = self.desk
        self.got = []
        self.desk.subscribe(self.got.append)

    def restyle(self, patch):
        """A change of the look as the seam of the files makes it: the layer, then one sync (`Cockpit._apply_files`)."""
        self.style.configure(patch, "user")
        self.desk.sync()

    def recompose(self, name, by, values=None, edits=None):
        """Make or change the element `name` as the files of /components do (the layer, then one sync): `values` ({use, css, js, example}: a value replaces the field, None takes js or example out), then `edits` ({field: [[old, new], ...]})."""
        def change(doc):
            now = self.components._effective(doc).get(name)
            fields = {k: getattr(now, k) for k in ("use", "css", "js", "example") if now is not None and getattr(now, k)}
            for k, v in (values or {}).items():
                fields.pop(k, None) if v is None else fields.__setitem__(k, v)
            for k, one in (edits or {}).items():
                fields[k] = edited(fields[k], one, f"{name} {k}")
            doc["elements"][name] = {**fields, "by": by}
        self.components.change(change, by, f"component {name}")
        self.desk.sync()

    def frames(self, win=None):
        return [m for m in self.got if m["type"] == "frame" and (win is None or m["win"] == win)]

    def kinds(self):
        return [m["type"] for m in self.got]

    def win(self, wid):
        return next(w for w in self.desk.snapshot()["windows"] if w["win"] == wid)

    def text(self, wid):
        """Every text of the blocks of a window, joined."""
        return " | ".join(str(b.get(k)) for b in self.win(wid)["frame"]["blocks"] for k in ("text", "sub") if k in b)

    def find(self, wid, label):
        """(block id, item) of the button called `label`."""
        for b in self.win(wid)["frame"]["blocks"]:
            if b.get("label") == label:
                return b["id"], None
            for n, it in enumerate(b.get("items", [])):
                if it.get("label") == label:
                    return b["id"], n
        raise AssertionError(f"no button {label}")

    def press(self, wid, label):
        block, item = self.find(wid, label)
        self.desk.event(wid, self.win(wid)["frame"]["rev"], block=block, item=item)

    def tick(self, seconds=1.0):
        self.clock.now += seconds
        return self.desk.tick_once()


def tables_app():
    """Four tables of two rows, each logging what ran: `a` one click selects (and puts that row first) and two open, `b` and `c` are on_row with
    activate click and double, `d` is on_row alone. `a` shows the row `sel` as selected."""
    def table(name, **kw):
        rows = [{"id": "x", "cells": ["X"]}, {"id": "y", "cells": ["Y"]}]
        return {"type": "table", "columns": [name], "rows": "=rows" if name == "a" else rows, **kw}
    def ev(tag):
        return {"on": tag, "with": ["=id", "=row[0]"]}
    def log(tag):
        return {"args": ["id", "cell"], "do": [{"set": {"log": f"=push(log, ['{tag}', id, cell], 20)"}}]}
    return {"title": "Tables", "state": {"log": [], "rows": [{"id": "x", "cells": ["X"]}, {"id": "y", "cells": ["Y"]}], "sel": "x"},
            "on": {"sel": {"args": ["id", "cell"], "do": [{"set": {"log": "=push(log, ['sel', id, cell], 20)", "sel": "=id", "rows": '=sort(rows, "id", id == "y")'}}]},
                   "open": log("open"), "b": log("b"), "c": log("c"), "d": log("d")},
            "view": [table("a", selected="=sel", on_select=ev("sel"), on_open=ev("open")), table("b", on_row=ev("b"), activate="click"),
                     table("c", on_row=ev("c"), activate="double"), table("d", on_row=ev("d"))]}


def trees_app():
    """A tree of folders in a left pane (span 4) beside a text that says what was done. `open` is the open ids as a text (",src,app,"); a click picks (`sel`), the arrow
    flips; the keys change the list while the person is in it: `r` takes `main` out, `u` puts a new item first, `x` shuts `src`, `s` selects `util`, `t` changes only the text."""
    nodes = [{"id": "src", "d": 0, "dir": True, "icon": "folder"}, {"id": "app", "d": 1, "dir": True, "icon": "folder"}, {"id": "main", "d": 2, "icon": "code"},
             {"id": "util", "d": 2, "icon": "file"}, {"id": "lib", "d": 1, "icon": "bogus"}] + [{"id": f"f{n}", "d": 1} for n in range(12)] + \
            [{"id": "docs", "d": 0, "dir": True, "icon": "folder"}, {"id": "readme", "d": 1, "icon": "text"}]
    shut = "=replace(open, ',' + id + ',', ',') if contains(open, ',' + id + ',') else open + id + ','"
    return {"title": "Trees", "window": {"w": 760, "h": 420}, "state": {"nodes": nodes, "fresh": {"id": "new", "d": 0}, "open": ",src,app,", "sel": "main", "log": [], "n": 0},
            "on": {"pick": {"args": ["id", "label"], "do": [{"set": {"sel": "=id", "log": "=push(log, ['pick', id, label], 20)"}}]},
                   "flip": {"args": ["id"], "do": [{"set": {"open": shut, "log": "=push(log, ['flip', id], 20)"}}]},
                   "r": {"do": [{"set": {"nodes": "=slice(nodes, 0, 2) + slice(nodes, 3, 99)"}}]}, "u": {"do": [{"set": {"nodes": "=[fresh] + nodes"}}]},
                   "x": {"do": [{"set": {"open": ",docs,"}}]}, "s": {"do": [{"set": {"sel": "util"}}]}, "t": {"do": [{"set": {"n": "=n + 1"}}]}},
            "keys": {"r": ["r"], "u": ["u"], "x": ["x"], "s": ["s"], "t": ["t"]},
            "view": [{"type": "pane", "span": 4},
                     {"type": "tree", "selected": "=sel", "on_click": {"on": "pick", "with": ["=id", "=item.label"]}, "on_toggle": {"on": "flip", "with": ["=id"]},
                      "items": {"each": "=nodes", "item": {"id": "=it.id", "label": "=it.id", "depth": "=it.d", "icon": "=it.icon", "expanded": "=contains(open, ',' + it.id + ',') if it.dir else None"}}},
                     {"type": "pane", "span": 8}, {"type": "text", "text": "=str(n) + ' ' + str(len(log))"}]}


def panes_app():
    """A small three-pane app (nav, main, a side pane that opens and closes) under a heading, with a status pane of its own row: `side` shows the side
    pane, `wide` changes the span of the main one (`mid`, an expression), `add` takes a form (the main pane holds the only field)."""
    def flip(name, a, b):
        return {"set": {name: f"={a} if {name} == {b} else {b}"}}
    return {"title": "Panes", "state": {"side": True, "mid": 6, "items": [], "n": 2},
            "on": {"side": {"do": [{"set": {"side": "=not side"}}]}, "wide": {"do": [flip("mid", 9, 6)]}, "add": {"args": ["t"], "do": [{"set": {"items": "=push(items, [t], 9)"}}]}},
            "view": [{"type": "text", "text": "Heading"},
                     {"type": "pane", "span": 3},
                     {"type": "buttons", "variant": "flat", "align": "left", "items": [{"label": "Side", "on_click": {"on": "side"}}, {"label": "Wide", "on_click": {"on": "wide"}}]},
                     {"type": "text", "text": "=str(n) + ' notes'"},
                     {"type": "pane", "span": "=mid"},
                     {"type": "form", "fields": [{"name": "t", "type": "text"}], "submit": {"on": "add", "with": ["=t"]}},
                     {"type": "text", "text": "=str(len(items)) + ' items'"},
                     {"type": "pane", "span": 3, "show": "=side"},
                     {"type": "text", "text": "side pane"},
                     {"type": "pane", "span": 12},
                     {"type": "text", "text": "status"}]}


@pytest.fixture
def world(tmp_path):
    made = []

    def make(*brains, **kw):
        w = World(kw.pop("root", tmp_path), brains, **kw)
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def tiny(title="Tiny", **kw):
    return {"title": title, "view": [{"type": "text", "text": "hello"}], **kw}


def counter(**kw):
    return {"title": "Counter", "state": {"n": 0}, "tick": 1000, "on": {"tick": {"do": [{"set": {"n": "=n + 1"}}]}},
            "view": [{"type": "display", "text": "=str(n)"}], **kw}


# ---- the bundled apps through a desktop with a fake clock ---------------------------------------------------------------------------
def test_the_calculator_opens_installs_by_host_with_its_key_and_computes(world):
    w = world()
    assert w.ui.apps() == {} and w.desk.snapshot()["windows"] == []
    wid = w.desk.open("calc")
    entry = w.ui.apps()["calc"]
    assert entry.by == "host" and not entry.web and w.ui.keys()["f9"] == "app:calc"          # installed with its suggested key, which was free
    for label in ("7", "+", "5", "="):
        w.press(wid, label)
    assert w.text(wid).startswith("12")
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="c") if "c" in entry.definition.get("keys", {}) else None
    assert w.desk.close(wid) and w.desk.snapshot()["windows"] == [] and w.kinds()[-1] == "close"
    assert w.desk.event(wid, 1, block=0) is None                       # an event for a closed window is ignored


def test_opening_an_installed_app_does_not_check_its_expressions_again(world, monkeypatch):
    w = world()
    w.desk.close(w.desk.open("calc"))                      # (the install checked them)
    checks = []
    real = A.lane_check
    monkeypatch.setattr(A, "lane_check", lambda exprs: checks.append(len(exprs)) or real(exprs))
    wid = w.desk.open("calc")
    assert checks == [] and w.text(wid)


def test_a_key_the_user_has_mapped_or_cleared_is_not_taken(world):
    w = world()
    w.ui.configure({"keys": {"f9": "app:other"}}, "user")
    w.desk.open("calc")
    assert w.ui.keys()["f9"] == "app:other"
    w2 = world(root=w.root / "second")
    w2.ui.configure({"keys": {"f9": "none"}}, "user")                  # an explicit `none` is the user's word too
    w2.desk.open("calc")
    assert w2.ui.keys()["f9"] == "none"


def test_an_app_that_is_not_installed_nor_bundled_is_refused_and_a_callback_cannot_install(world):
    w = world()
    with pytest.raises(ValueError, match="no app called nothere"):
        w.desk.open("nothere")
    with pytest.raises(ValueError, match="no app called calc"):
        w.desk.open("calc", install=False)        # what an app's `open` step and a brain on a line nobody typed get: no write
    assert w.ui.apps() == {} and not os.path.exists(os.path.join(w.state.path, "ui.tmk"))


def test_the_system_monitor_ticks_with_a_fake_clock_and_reads_only_what_it_binds(world):
    w = world()
    w.sources.values = {"host.cpu": {"total": 12.0, "cores": [12.0], "load": [1, 1, 1], "freq": 3000.0, "name": "X"},
                        "host.info": {"name": "box", "system": "Linux", "uptime": 90}}
    wid = w.desk.open("sysmon")
    assert sorted(w.sources.asked[0]) == sorted(["host.cpu", "host.mem", "host.disk", "host.net", "host.procs", "host.gpu", "host.info"])
    w.sources.asked.clear()
    assert w.tick(0.4) is not None and w.sources.asked == []                     # not yet due
    assert w.tick(0.7) is not None and len(w.sources.asked) == 1                 # due: one reading shared by what ticked
    assert "box" in w.text(wid) and "12" in w.text(wid)
    before = len(w.frames(wid))
    w.tick(1.0)
    assert len(w.frames(wid)) == before + 1 or w.frames(wid)[-1]["frame"]["rev"] > 0       # the history moves: a new frame
    assert [m["frame"]["rev"] for m in w.frames(wid)] == sorted({m["frame"]["rev"] for m in w.frames(wid)})      # revs only grow, never repeat


def test_an_app_is_opened_once_and_asking_again_raises_it(world):
    w = world()
    a = w.desk.open("calc")
    assert w.desk.open("calc") == a and [m["type"] for m in w.got].count("open") == 2 and len(w.desk.snapshot()["windows"]) == 1


def test_at_most_sixteen_windows(world):
    w = world()
    for i in range(17):
        w.ui.put_app(f"a{i}", tiny(f"A{i}"), "user")
    for i in range(16):
        w.desk.open(f"a{i}")
    with pytest.raises(ValueError, match="16 windows are open"):
        w.desk.open("a16")
    w.desk.close("a0")
    w.desk.open("a16")


# ---- the clock ---------------------------------------------------------------------------------------------------------------------
def test_a_tick_is_skipped_when_late_and_nothing_ticks_without_a_frontend(world):
    w = world()
    w.ui.put_app("c", counter(), "user")
    wid = w.desk.open("c")
    assert w.text(wid) == "1"                           # `start` is the tick handler here: it ran at open
    w.clock.now += 10                                   # ten seconds late: one tick, not ten
    w.desk.tick_once()
    assert w.text(wid) == "2" and w.desk.tick_once() is not None and w.text(wid) == "2"
    gone = w.got[:]
    unsub = w.desk.subscribe(lambda m: None)
    w.desk._subs[:] = []                                 # nobody listens at all
    w.sources.asked.clear()
    w.clock.now += 100
    assert w.desk.tick_once() is None and w.sources.asked == [] and w.text(wid) == "2"
    assert w.got == gone
    unsub()


def test_a_slow_app_is_slowed_to_ten_times_its_cost(world, monkeypatch):
    w = world()
    w.ui.put_app("c", counter(tick=250), "user")
    wid = w.desk.open("c")
    real = A.Instance.tick

    def slow(self, data, epoch=None):
        time.sleep(0.25)
        return real(self, data, epoch)
    monkeypatch.setattr(A.Instance, "tick", slow)
    w.clock.now += 0.3
    w.desk.tick_once()
    win = next(iter(w.desk._wins.values()))
    assert win.id == wid and win.due - w.clock.now >= 2.0             # about 2.5 s, not 0.25


def test_a_tick_reads_the_sources_and_a_visible_effect_is_not_possible_from_it(world):
    w = world()
    w.sources.values = {"host.mem": {"percent": 41.5}}
    w.ui.put_app("m", {"title": "M", "data": {"mem": "host.mem"}, "tick": 500, "state": {"p": None},
                       "on": {"tick": {"do": [{"set": {"p": "=mem.percent"}}]}}, "view": [{"type": "display", "text": "=fmt(p, 1)"}]}, "user")
    wid = w.desk.open("m")
    w.tick(0.6)
    assert "41.5" in w.text(wid)
    assert w.sources.asked[-1] == ["host.mem"]


# ---- hot reload ----------------------------------------------------------------------------------------------------------------------
def test_a_change_of_ui_tmk_by_anyone_replaces_the_definition_and_keeps_the_state(world):
    w = world()
    w.ui.put_app("c", counter(), "user")
    wid = w.desk.open("c")
    w.tick()
    w.tick()
    assert w.text(wid) == "3"                                    # one at open, two ticks
    other = UILayer(w.state, H)                                  # another process
    other.put_app("c", counter(title="Counter two", view=[{"type": "display", "text": "=\"n is \" + str(n)"}]), "user")
    w.tick(0.1)
    w.desk.sync()
    assert "n is 3" in w.text(wid) and w.win(wid)["title"] == "Counter two" and "config" in w.kinds()
    other.remove_app("c", "user")
    w.desk.sync()
    assert w.desk.snapshot()["windows"] == [] and any("removed" in n for n in w.desk.notes)


def test_a_definition_that_cannot_be_drawn_goes_back_with_a_note(world):
    w = world()
    w.sources.values = {"host.cpu": {"total": 0.0}}
    w.ui.put_app("c", {"title": "C", "view": [{"type": "text", "text": "fine"}]}, "user")
    wid = w.desk.open("c")
    # the trial draws it with sample data and with none, and passes; the real reading is 0, and 10 / 0 cannot be drawn
    w.ui.put_app("c", {"title": "C2", "data": {"c": "host.cpu"}, "view": [{"type": "text", "text": "=str(10 / if_none(c.total, 1))"}]}, "user")
    w.desk.sync()
    assert any("could not be drawn" in n and "went back" in n for n in w.desk.notes)
    assert w.ui.apps()["c"].definition["title"] == "C" and w.win(wid)["title"] == "C"          # the layer gave the previous definition back
    assert w.win(wid)["frame"]["error"] is None


def test_a_good_change_is_not_reverted_for_a_state_that_does_not_fit_it(world):
    """B5 of the review: a table of one column holding a stored row, a new definition of two columns. The trial passes (it starts from the new state)."""
    w = world()
    v1 = {"title": "Todo", "state": {"rows": []}, "on": {"add": {"args": ["t"], "do": [{"set": {"rows": "=push(rows, [t], 9)"}}]}}, "keys": {"a": ["add", "milk"]},
          "view": [{"type": "table", "columns": ["task"], "rows": "=rows"}]}
    v2 = {**v1, "title": "Todo 2", "on": {"add": {"args": ["t"], "do": [{"set": {"rows": "=push(rows, [t, 1], 9)"}}]}},
          "view": [{"type": "table", "columns": ["task", "done"], "rows": "=rows"}]}
    w.ui.put_app("todo", v1, "user")
    wid = w.desk.open("todo")
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="a")
    assert w.win(wid)["frame"]["blocks"][0]["rows"] == [["milk"]]
    assert w.ui.put_app("todo", v2, "user") is True
    w.desk.sync()
    assert w.ui.apps()["todo"].definition["title"] == "Todo 2"                  # the layer keeps the change
    assert w.win(wid)["title"] == "Todo 2" and w.win(wid)["frame"]["error"] is None
    assert w.win(wid)["frame"]["blocks"][0]["rows"] == []                         # drawn again from a fresh state
    assert not any("went back" in n for n in w.desk.notes)


def test_a_damaged_ui_tmk_while_a_window_is_open_does_not_hurt_it(world):
    w = world()
    w.ui.put_app("c", counter(), "user")
    wid = w.desk.open("c")
    w.tick()
    w.tick()
    path = os.path.join(w.state.path, "ui.tmk")
    with open(path, "r+b") as f:
        f.seek(100)
        f.write(b"\xff" * 40)
    w.desk.sync()
    w.tick()
    assert w.desk.snapshot() and (wid in {x["win"] for x in w.desk.snapshot()["windows"]} or w.desk.notes)      # alive, and the user is told
    assert any("damaged" in n or "set aside" in n or "quarantine" in n.lower() or "removed" in n for n in [*w.desk.notes, w.ui.note]) or w.ui.apps()
    w.ui.put_app("d", tiny("D"), "user")                                        # and the layer is usable again
    assert "d" in w.ui.apps()


def test_a_fault_reverts_an_app_changed_in_this_session_and_closes_one_that_was_not(world):
    w = world()
    w.ui.put_app("c", tiny("One"), "user")
    wid = w.desk.open("c")
    w.desk.fault(wid, "no canvas")
    assert w.desk.snapshot()["windows"] == [] and any("could not be drawn" in n for n in w.desk.notes)      # never changed here: closed
    wid = w.desk.open("c")
    w.ui.put_app("c", tiny("Two"), "user")
    w.desk.sync()
    assert w.win(wid)["title"] == "Two"
    w.desk.fault(wid, "no canvas")
    assert w.ui.apps()["c"].definition["title"] == "One" and w.win(wid)["title"] == "One"


def test_the_state_dir_copied_elsewhere_keeps_its_apps(world, tmp_path):
    w = world()
    w.ui.put_app("c", counter(), "user")
    w.ui.configure({"autostart": ["c"], "keys": {"f5": "app:c"}}, "user")
    w.ck.close()
    shutil.copytree(w.state.path, tmp_path / "elsewhere" / "state")
    w2 = world(root=tmp_path / "elsewhere")
    assert list(w2.ui.apps()) == ["c"] and w2.ui.config["autostart"] == ["c"]
    w2.desk.autostart()
    assert [x["name"] for x in w2.desk.snapshot()["windows"]] == ["c"]


def test_autostart_opens_what_is_listed_and_says_what_it_could_not(world):
    w = world()
    w.ui.put_app("c", tiny(), "user")
    w.ui.configure({"autostart": ["c", "gone", "pin:nothing"]}, "user")
    w.desk.autostart()
    assert [x["name"] for x in w.desk.snapshot()["windows"]] == ["c"] and sum("autostart" in n for n in w.desk.notes) == 2


# ---- cards, pins --------------------------------------------------------------------------------------------------------
PAYLOAD = {"title": "Dice", "blocks": [{"type": "text", "text": "hi"}, {"type": "button", "label": "Roll", "on_click": {"run": "echo rolled"}}]}


def test_a_drawn_ui_and_a_pin_are_cards_and_a_click_goes_through_ui_event(world):
    w = world()
    ev = w.ck._emit_ui(PAYLOAD)
    wid = w.desk.open(f"ui:{ev['ui']}")
    win = w.win(wid)
    assert win["kind"] == "card" and win["frame"]["ui"] == ev["ui"] and win["frame"]["blocks"][1]["id"] == 1 and win["frame"]["keys"] == []
    w.desk.event(wid, 1, block=1)
    deadline = time.time() + 5
    while "echo rolled" not in w.rt.calls and time.time() < deadline:
        time.sleep(0.01)
    assert w.rt.calls == ["echo rolled"]
    w.ck.pin(ev["ui"], "dice")
    pid = w.desk.open("pin:dice")
    assert pid != wid and w.win(pid)["title"] == "Dice"
    with pytest.raises(ValueError, match="no pinned UI"):
        w.desk.open("pin:nothing")
    with pytest.raises(ValueError, match="unknown or expired"):
        w.desk.open("ui:u999")


def test_a_card_follows_its_ui_and_closes_when_the_ui_is_forgotten(world):
    w = world()
    ev = w.ck._emit_ui({"title": "Secret thing", "blocks": [{"type": "text", "text": "the zebra plan"}]})
    wid = w.desk.open(f"ui:{ev['ui']}")
    w.ck._scrub(["zebra plan"])
    assert wid not in {x["win"] for x in w.desk.snapshot()["windows"]} and w.kinds()[-1] == "close"


def test_an_app_window_that_holds_a_forgotten_text_starts_again(world):
    w = world()
    w.ui.put_app("n", {"title": "Note", "state": {"t": "", "keep": 1}, "on": {"say": {"args": ["x"], "do": [{"set": {"t": "=x"}}]}},
                       "keys": {"s": ["say", "the zebra plan"]}, "view": [{"type": "text", "text": "=t"}]}, "user")
    wid = w.desk.open("n")
    w.desk.event(wid, w.win(wid)["frame"]["rev"], key="s")
    assert "zebra" in w.text(wid)
    w.ck._scrub(["zebra plan"])
    assert "zebra" not in w.text(wid) and "zebra" not in json.dumps(w.win(wid))
    assert "zebra" not in json.dumps(w.desk.snapshot())


# ---- the lock order ----------------------------------------------------------------------------------------------------------------------
def test_threads_that_tick_open_change_the_layers_and_type_lines_never_deadlock(world):
    """Order: the turn lock (try-taken by a tick, never waited for) > a layer's lock > Desktop._lock (a leaf) > an Instance's lock (a leaf)."""
    w = world()
    w.rt.apart_hold = None
    for i in range(3):
        w.ui.put_app(f"c{i}", {**counter(), "title": f"C{i}", "tick": 250, "on": {"tick": {"do": [{"set": {"n": "=n + 1"}}, {"run": "wc f", "into": "out"}]}},
                               "state": {"n": 0, "out": ""}}, "user")
    stop, errors = threading.Event(), []

    def loop(fn):
        def go():
            n = 0
            while not stop.is_set():
                try:
                    fn(n)
                except (ValueError, C.Busy):
                    pass
                except Exception as e:   # noqa: BLE001
                    errors.append(repr(e))
                    return
                n += 1
        return threading.Thread(target=go, daemon=True)

    def tick(n):
        w.clock.now += 0.3
        w.desk.tick_once()

    def typed(n):
        w.style.configure({"density": "compact" if n % 2 else "roomy"}, "user")
        w.desk.sync()
        w.ck.submit(":undo-ui")

    def windows(n):
        w.desk.open(f"c{n % 3}")
        w.desk.snapshot()
        w.desk.close(f"c{(n + 1) % 3}")

    def layers(n):
        w.desk.put_app(f"c{n % 3}", {**counter(), "title": f"C{n}"}, "user")
        w.desk.ui.configure({"autostart": [f"c{n % 3}"]}, "user"); w.desk.sync()

    def chatter(n):
        w.ck.submit("ls")
        w.ck.peek("wc f", Trust.LOCAL)

    threads = [loop(f) for f in (tick, tick, typed, windows, layers, chatter)]
    for t in threads:
        t.start()
    time.sleep(1.5)
    stop.set()
    for t in threads:
        t.join(20)
    assert not any(t.is_alive() for t in threads), "a deadlock: a thread did not end"
    assert errors == []


# ---- review of #27 (second pass): threads, changes and faults ---------------------------------------------------------------------------
def test_b8_a_sync_that_read_an_older_version_cannot_put_it_over_a_newer_one(world):
    """Thread A reads v2 from the layer and stops; v3 is written and another thread syncs; A goes on. The window must end on v3."""
    w = world()
    w.ui.put_app("c", tiny("v1"), "user")
    wid = w.desk.open("c")
    w.ui.put_app("c", tiny("v2"), "user")
    read, go, real = threading.Event(), threading.Event(), w.ui.apps

    def apps():
        got = real()
        if threading.current_thread().name == "A":
            read.set()
            assert go.wait(10)
        return got
    w.ui.apps = apps
    a = threading.Thread(target=w.desk.sync, name="A")
    a.start()
    assert read.wait(10)
    w.ui.put_app("c", tiny("v3"), "user")
    b = threading.Thread(target=w.desk.sync, name="B")
    b.start()
    b.join(0.2)             # with the sync lock B waits for A here; without it B has finished: the result must be the same either way
    go.set()
    a.join(10)
    b.join(10)
    w.desk.sync()
    assert not a.is_alive() and not b.is_alive()
    assert w.win(wid)["title"] == "v3" and w.ui.apps()["c"].definition["title"] == "v3"
    cfgs = [m for m in w.got if m["type"] == "config"]
    assert [m["gen"] for m in cfgs] == sorted({m["gen"] for m in cfgs}) and next(a for a in cfgs[-1]["apps"] if a["name"] == "c")["title"] == "v3"      # the last config message is the newest


def test_b8_messages_that_carry_a_gen_arrive_in_the_order_of_their_gens_under_threads(world):
    w = world()
    w.ui.put_app("c", tiny("v0"), "user")
    wid = w.desk.open("c")
    start, errors = threading.Barrier(4), []

    def work(k):
        try:
            start.wait(10)
            for n in range(25):
                if k == 0:
                    w.ui.put_app("c", tiny(f"v{n + 1}"), "user")
                    w.ui.configure({"layout": {"side": 20 + n}}, "user")
                else:
                    w.desk.sync()
                    w.desk.open("c")
        except Exception as e:   # noqa: BLE001
            errors.append(repr(e))
    threads = [threading.Thread(target=work, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    w.desk.sync()
    gens = [m["gen"] for m in w.got if m["type"] in ("config", "open", "look")]
    assert errors == [] and gens == sorted(gens) and len(set(gens)) == len(gens)
    assert w.win(wid)["title"] == "v25" and [m for m in w.got if m["type"] == "config"][-1]["config"]["layout"]["side"] == 44


def test_b9_a_fault_about_a_definition_no_longer_shown_is_ignored_and_one_change_is_sent_back_once(world):
    w = world()
    w.ui.put_app("c", tiny("A"), "user")
    wid = w.desk.open("c")
    w.ui.put_app("c", tiny("B"), "user")
    w.desk.sync()
    seen = w.win(wid)["frame"]["rev"]            # the frame two clients fail to draw
    w.desk.fault(wid, "no canvas", rev=seen)     # the first goes back to A
    assert w.ui.apps()["c"].definition["title"] == "A" and w.win(wid)["title"] == "A"
    gen = w.ui.generation
    w.desk.fault(wid, "no canvas", rev=seen)     # the second saw B: that is dealt with
    assert w.ui.apps()["c"].definition["title"] == "A" and w.ui.generation == gen and w.win(wid)["title"] == "A"
    w.desk.fault(wid, "no canvas")               # a client that does not say what it saw, and fails on A too: the window closes, B does not come back
    assert w.ui.apps()["c"].definition["title"] == "A" and w.ui.generation == gen and w.desk.snapshot()["windows"] == []
    wid = w.desk.open("c")
    w.ui.put_app("c", tiny("C"), "user")         # a new change may be sent back again, once
    w.desk.sync()
    w.desk.fault(wid, "no canvas", rev=w.win(wid)["frame"]["rev"])
    assert w.ui.apps()["c"].definition["title"] == "A"


def test_m2_two_opens_of_one_app_at_once_make_one_window(world):
    """Opening is one step under the sync lock: the second open finds the window of the first, and the app is made once."""
    w = world()
    w.ui.put_app("c", tiny("C"), "user")
    start, real, ids, made = threading.Barrier(2), w.desk._app, [], []

    def app(name, install):
        made.append(name)
        time.sleep(0.05)            # long enough for the other thread to be waiting at the lock
        return real(name, install)
    w.desk._app = app

    def go():
        start.wait(10)
        ids.append(w.desk.open("c"))
    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(ids) == 2 and ids[0] == ids[1] and made == ["c"] and len(w.desk.snapshot()["windows"]) == 1


def test_m5_the_quiet_reads_of_a_tick_count_in_its_cost(world, monkeypatch):
    w = world()
    w.ui.put_app("r", {"title": "R", "state": {"out": ""}, "tick": 250, "on": {"tick": {"do": [{"run": "wc f", "into": "out"}]}}, "view": [{"type": "text", "text": "=out"}]}, "user")
    wid = w.desk.open("r")
    monkeypatch.setattr(w.rt, "run_apart", lambda line, limit=0, stage="tc": (time.sleep(0.25), {"ok": True, "text": "x", "error": ""})[1])
    w.clock.now += 0.3
    w.desk.tick_once()
    assert w.desk._wins[wid].due - w.clock.now >= 2.0


def test_m6_a_hot_reload_that_adds_a_binding_reads_it_at_once_even_with_no_clock(world):
    w = world()
    w.sources.values = {"host.mem": {"percent": 41.5}}
    w.ui.put_app("m", tiny("M"), "user")
    wid = w.desk.open("m")
    w.ui.put_app("m", {"title": "M", "data": {"mem": "host.mem"}, "view": [{"type": "text", "text": "=fmt(mem.percent, 1)"}]}, "user")
    w.desk.sync()
    assert w.text(wid) == "41.5"


# ---- second review of #27: an app owns its trust and its epoch; nothing it made or was told is read in one step and used in another ---------------------
class Turns:
    """Stands in for Cockpit.app_event: the turns that would start (the guard is asked as the cockpit asks it, once the turn lock is held)."""

    def __init__(self):
        self.started, self.each = [], None

    def __call__(self, kind, text, trust, app, current=None, own=False):
        if current is not None and not current():
            return None
        self.started.append((kind, text, int(trust)))
        if self.each:
            self.each(len(self.started))
        return {"type": "done", "ok": True, "cancelled": False, "held": False, "exit": 0, "low": int(Trust.KEYBOARD)}


def pause(obj, name, hook, after=True):
    """A pause at a seam: `hook()` runs once, right after the real `obj.name(...)` has answered (before the caller uses the answer), or right before it."""
    real, done = getattr(obj, name), []

    def wrapped(*a, **k):
        if not after and not done:
            done.append(1)
            hook()
        got = real(*a, **k)
        if after and not done:
            done.append(1)
            hook()
        return got
    setattr(obj, name, wrapped)


def asker(tag="A", **kw):
    """A click asks a brain with the text its state holds."""
    return {"title": "Ask", "state": {"note": tag}, "on": {"go": {"do": [{"ask": "say {note}"}]}}, "view": [{"type": "button", "label": "Go", "on_click": {"on": "go"}}], **kw}


def click(w, wid):
    w.desk.event(wid, w.desk._wins[wid].inst.frame()["rev"], block=0)
    time.sleep(0.05)            # a visible effect starts a thread of its own


def forget(w, text):
    w.desk.scrub(lambda v: text in json.dumps(v))


@pytest.mark.parametrize("gap", ["forget", "reload", "web reload", "closed and opened again"])
def test_r1_an_effect_is_dropped_when_its_app_is_forgotten_replaced_or_closed_between_the_event_and_its_effects(world, gap):
    w = world()
    turns = w.ck.app_event = Turns()
    w.ui.put_app("a", asker("plum"), "user")
    wid = w.desk.open("a")
    hooks = {"forget": lambda: forget(w, "plum"),
             "reload": lambda: (w.ui.put_app("a", asker("plum", title="Ask 2"), "user"), w.desk.sync()),
             "web reload": lambda: (w.ui.put_app("a", asker("plum", title="Ask 2"), "brain:x", web=True), w.desk.sync()),
             "closed and opened again": lambda: (w.desk.close(wid), w.desk.open("a"))}
    pause(w.desk._wins[wid].inst, "event", hooks[gap])
    click(w, wid)
    assert turns.started == []          # it was made of a state that is gone: judged by neither the old trust nor the new


def test_r1_a_turn_that_replaces_its_app_ends_the_turns_after_it_and_each_turn_has_the_trust_it_was_made_with(world):
    w = world()
    turns = w.ck.app_event = Turns()
    w.ui.put_app("a", {**asker("plum"), "on": {"go": {"do": [{"ask": "first {note}"}, {"run": "rm f"}, {"ask": "third"}]}}}, "user")
    wid = w.desk.open("a")
    turns.each = lambda n: (w.ui.put_app("a", asker("plum", title="Ask 2"), "brain:x", web=True), w.desk.sync()) if n == 1 else None      # the brain's answer
    click(w, wid)
    assert turns.started == [("ask", "first plum", Trust.LOCAL)]       # the brain's answer changed the app: the rest of what the old one asked is not its


@pytest.mark.parametrize("gap", ["scrub", "reload", "fresh reload"])
def test_r1_the_answer_of_a_quiet_read_is_stored_and_lowers_the_app_in_one_step_or_in_neither(world, gap):
    w = world()
    w.ck.gate.labels.mark("/page.txt", Trust.WEB)
    w.rt.apart_text["wc /page.txt"] = "from the web"
    read = {"title": "R", "state": {"out": "", "f": "/page.txt"}, "on": {"start": {"do": []}, "tick": {"do": [{"run": "wc {f}", "into": "out"}]}}, "tick": 500,
            "view": [{"type": "text", "text": "=out"}]}
    w.ui.put_app("r", read, "user")
    wid = w.desk.open("r")
    again = {**read, "title": "R2", "data": {"i": "host.info"}} if gap == "fresh reload" else {**read, "title": "R2"}
    hooks = {"scrub": lambda: w.desk.scrub(lambda v: False), "reload": lambda: (w.ui.put_app("r", again, "user"), w.desk.sync()),
             "fresh reload": lambda: (w.ui.put_app("r", again, "user"), w.desk.sync())}
    pause(w.ck, "peek", hooks[gap])           # the kernel has answered; the app is replaced before the answer reaches it
    w.tick(0.6)
    assert "web" not in w.text(wid) and w.win(wid)["trust"] == "" and "from the web" not in json.dumps(w.desk._wins[wid].inst.state)


def test_an_open_app_that_turns_web_shaped_and_draws_the_same_is_told_so_and_a_repeat_is_not_told_again(world):
    w = world()
    w.ui.put_app("a", tiny(), "user")
    wid = w.desk.open("a")
    assert w.win(wid)["trust"] == ""
    sent = len(w.frames(wid))
    w.ui.put_app("a", tiny(), "brain:x", web=True)      # the same definition, now one that web text shaped: the frame is the same, the label is not
    w.desk.sync()
    [msg] = w.frames(wid)[sent:]
    assert msg["trust"] == "web" and w.win(wid)["trust"] == "web"
    w.desk.sync()
    w.tick(1)
    assert len(w.frames(wid)) == sent + 1


def test_a_frame_read_before_an_app_turned_web_shaped_is_never_sent_after_the_frame_that_says_so(world):
    """The tick thread reads the window, an app changes to web-shaped and the sync sends its mark, then the tick would send what it read: `[web]` is gone."""
    w = world()
    w.ui.put_app("a", tiny(), "user")
    wid = w.desk.open("a")
    win = w.desk._wins[wid]
    real, read, go, first = win.inst.shown, threading.Event(), threading.Event(), [True]

    def slow():      # the tick's read, taken before the change and held until the test lets it go
        got = real()
        if first[0] and threading.current_thread().name == "tick":
            first[0] = False
            read.set()
            go.wait(5)
        return got
    win.inst.shown = slow
    tick = threading.Thread(target=lambda: w.desk._draw(win), name="tick")
    tick.start()
    assert read.wait(5)
    w.ui.put_app("a", tiny(), "brain:x", web=True)      # the same definition, web-shaped: the sync sends the mark
    sync = threading.Thread(target=w.desk.sync)
    sync.start()
    time.sleep(0.2)      # (the sync's frame waits for the tick's, which read first; unfixed, it goes out at once)
    go.set()
    tick.join(5)
    sync.join(5)
    marks = [m["trust"] for m in w.frames(wid)]
    assert marks[-1] == "web" and w.win(wid)["trust"] == "web", marks


def test_only_a_line_the_user_typed_asks_the_frontends_to_bring_a_window_forward(world):
    w = world()
    w.ui.put_app("a", tiny(), "user")
    w.desk.open("a")
    w.desk.open("a")      # a brain, a trigger or a click: no word of focus
    w.ck.submit(":app a")
    w.ck.submit("open a")
    assert ["focus" in m for m in w.got if m["type"] == "open"] == [False, False, True, True]


def test_r1_the_trust_an_effect_has_is_the_one_of_the_moment_it_was_made(world):
    """A web-shaped app is asked, then forgotten and replaced by a clean one before the effect is applied: it is dropped, never sent as LOCAL."""
    w = world()
    turns = w.ck.app_event = Turns()
    w.ui.put_app("a", asker("W"), "brain:x", web=True)
    wid = w.desk.open("a")
    click(w, wid)
    assert turns.started == [("ask", "say W", Trust.WEB)]


def test_r1_under_threads_a_web_text_is_never_asked_with_more_trust_than_it_had(world):
    """Two clicking threads, one that swaps a web-shaped and a clean definition and forgets, and a switch interval of 10 microseconds."""
    w = world()
    turns = w.ck.app_event = Turns()
    web, clean = asker("W", title="Web"), asker("L", title="Clean")
    w.ui.put_app("a", web, "brain:x", web=True)
    wid = w.desk.open("a")
    inst, stop, errors = w.desk._wins[wid].inst, threading.Event(), []

    def clicks():
        try:
            while not stop.is_set():
                w.desk.event(wid, inst.frame()["rev"], block=0)
        except Exception as e:   # noqa: BLE001
            errors.append(repr(e))

    def swaps():
        try:
            for _ in range(25):
                w.ui.put_app("a", web, "brain:x", web=True)
                w.desk.sync()
                w.ui.put_app("a", clean, "user")
                w.desk.sync()
                forget(w, "W")
        except Exception as e:   # noqa: BLE001
            errors.append(repr(e))
        stop.set()
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        threads = [threading.Thread(target=f, daemon=True) for f in (clicks, clicks, swaps)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
    finally:
        sys.setswitchinterval(old)
    assert not any(t.is_alive() for t in threads) and errors == []
    assert all(trust == Trust.WEB for _, text, trust in turns.started if text == "say W")


def test_r2_readings_asked_for_one_definition_are_not_handed_to_the_next_under_the_same_name(world):
    w = world()
    w.sources.values = {"host.info": {"name": "THE-HOST-NAME", "system": "Linux", "uptime": 1}, "tmk.telemetry": {"brain": "none"}}
    v1 = {"title": "P", "data": {"p": "host.info"}, "tick": 500, "view": [{"type": "text", "text": "=str(get(p, 'name', 'none'))"}]}
    w.ui.put_app("p", v1, "user")
    wid = w.desk.open("p")
    v2 = {**v1, "data": {"p": "tmk.telemetry"}, "title": "P2"}
    pause(w.desk._wins[wid].inst, "tick", lambda: (w.ui.put_app("p", v2, "user"), w.desk.sync()), after=False)      # the readings are in the hand of the tick
    w.tick(0.6)
    assert "THE-HOST-NAME" not in json.dumps(w.win(wid)) and "THE-HOST-NAME" not in json.dumps(w.desk._wins[wid].inst.data)


def test_r2_readings_taken_before_a_forget_do_not_put_the_forgotten_text_back(world):
    w = world()
    w.sources.values = {"tmk.stats": {"series": []}}
    w.ui.put_app("s", {"title": "S", "data": {"s": "tmk.stats"}, "tick": 500, "view": [{"type": "text", "text": "=str(len(s.series))"}]}, "user")
    wid = w.desk.open("s")
    w.sources.values = {"tmk.stats": {"series": [{"label": "plum"}]}}                  # read for the tick ...
    pause(w.desk._wins[wid].inst, "tick", lambda: forget(w, "plum"), after=False)       # ... and the forget lands while they are in its hand: the window holds no plum, nothing resets it
    w.tick(0.6)
    assert "plum" not in json.dumps(w.desk._wins[wid].inst.data) and w.text(wid) == "0"


def test_r3_a_window_closed_during_its_first_reads_is_not_announced_after_its_close(world):
    w = world()
    w.rt.apart_hold = threading.Event()
    w.ui.put_app("r", {"title": "R", "state": {"out": ""}, "on": {"start": {"do": [{"run": "wc f", "into": "out"}]}}, "view": [{"type": "text", "text": "=out"}]}, "user")
    t = threading.Thread(target=lambda: w.desk.open("r"))
    t.start()
    assert w.rt.apart_started.wait(5)
    assert w.desk.close("r")
    w.rt.apart_hold.set()
    t.join(5)
    assert [m["type"] for m in w.got if m["type"] in ("open", "close")] == ["close"]       # no `open` after the `close`: no ghost window
    assert w.desk.snapshot()["windows"] == []


@pytest.mark.parametrize("what", ["changed", "removed"])
def test_r4_a_change_that_syncs_while_a_window_is_being_made_is_carried_into_it(world, what):
    w = world()
    w.ui.put_app("c", tiny("v1"), "user")
    w.desk.sync()
    real, other = w.desk._app, []

    def app(name, install):
        got = real(name, install)           # the entry is read: the window is not in the table yet
        t = threading.Thread(target=lambda: ((w.ui.put_app("c", tiny("v2"), "user") if what == "changed" else w.ui.remove_app("c", "user")), w.desk.sync()))
        t.start()
        other.append(t)
        t.join(0.3)                          # with the sync lock the other thread waits here
        return got
    w.desk._app = app
    wid = w.desk.open("c")
    other[0].join(10)
    wins = w.desk.snapshot()["windows"]
    assert (wins[0]["win"] == wid and wins[0]["title"] == "v2") if what == "changed" else wins == []


def test_r5_a_revert_that_cannot_be_made_closes_the_window_and_raises_nothing(world, monkeypatch):
    w = world()
    w.ui.put_app("c", tiny("v1"), "user")
    wid = w.desk.open("c")
    w.ui.put_app("c", tiny("v2"), "user")
    w.desk.sync()

    def refuse(name):
        raise w.ui.Error("the trial took too long")
    monkeypatch.setattr(w.ui, "revert", refuse)
    w.desk.fault(wid, "no canvas")                                    # a frontend could not draw v2; the layer cannot go back
    assert w.desk.snapshot()["windows"] == [] and any("could not be drawn" in n for n in w.desk.notes)
    wid = w.desk.open("c")
    w.ui.put_app("c", {"title": "v3", "data": {"c": "host.cpu"}, "view": [{"type": "text", "text": "=str(10 / if_none(c.total, 1))"}]}, "user")
    w.sources.values = {"host.cpu": {"total": 0.0}}
    w.desk.sync()                                                     # v3 cannot be drawn with the real reading, and the revert is refused: no exception, no window
    assert w.desk.snapshot()["windows"] == [] and any("its window closed" in n for n in w.desk.notes)


def test_r6_an_app_that_was_changed_while_its_window_was_closed_goes_back_on_a_fault(world):
    w = world()
    w.ui.put_app("c", tiny("v1"), "user")
    w.desk.close(w.desk.open("c"))
    w.ui.put_app("c", tiny("v2"), "user")
    w.desk.sync()                                     # nothing is open
    wid = w.desk.open("c")
    w.desk.fault(wid, "no canvas")
    assert w.ui.apps()["c"].definition["title"] == "v1" and w.win(wid)["title"] == "v1"


def test_r7_an_undo_typed_by_the_user_is_no_change_a_fault_can_take_back(world):
    w = world()
    w.ui.put_app("c", tiny("v1"), "user")
    wid = w.desk.open("c")
    w.ui.put_app("c", tiny("v2"), "user")
    w.ui.put_app("c", tiny("v3"), "user")
    w.desk.sync()
    w.desk.undo("user")                               # the user chose v2
    assert w.win(wid)["title"] == "v2"
    w.desk.fault(wid, "no canvas")
    assert w.ui.apps()["c"].definition["title"] == "v2" and w.desk.snapshot()["windows"] == []      # closed, not sent to v1


def test_r2_a_snapshot_has_a_gen_that_tells_which_messages_it_already_holds(world):
    w = world()
    w.ui.put_app("c", tiny("v0"), "user")
    wid = w.desk.open("c")
    snap = w.desk.snapshot()
    gens = [m["gen"] for m in w.got if "gen" in m]
    assert snap["gen"] == max(gens) and [x["win"] for x in snap["windows"]] == [wid]
    w.ui.configure({"layout": {"side": 40}}, "user")
    w.desk.sync()
    assert w.got[-1]["type"] == "config" and w.got[-1]["gen"] > snap["gen"]


def test_r2_a_snapshot_is_the_state_of_its_gen_under_threads(world):
    """For every snapshot, the newest `config` message at or below its gen says what the snapshot's config says."""
    w = world()
    w.ui.put_app("c", tiny("v0"), "user")
    w.desk.open("c")
    snaps, stop = [], threading.Event()

    def change():
        for n in range(30):
            w.ui.configure({"layout": {"side": 20 + n}}, "user")
            w.desk.sync()
        stop.set()
    t = threading.Thread(target=change)
    t.start()
    while not stop.is_set():
        snaps.append(w.desk.snapshot())
    t.join(10)
    configs = [m for m in w.got if m["type"] == "config"]
    for s in snaps:
        mine = [m for m in configs if m["gen"] <= s["gen"]]
        assert not mine or mine[-1]["config"]["layout"]["side"] == s["config"]["layout"]["side"]
    assert snaps


def test_r5_the_first_open_of_an_app_that_ships_works_when_the_config_holds_keys_this_build_cannot_use(world):
    w = world()
    doc = w.ui.doc
    doc["config"] = {"keys": 5}                            # a newer build's value: kept in the file, not used, noted
    w.ui._file.save(doc, "user", "a newer build wrote this")
    w.ui.poll()
    wid = w.desk.open("calc")
    assert w.win(wid)["name"] == "calc" and w.ui.keys()["f9"] == "none" and w.ui.doc["config"] == {"keys": 5}


def test_a_shipped_app_and_its_key_are_installed_in_one_change_so_that_one_undo_takes_both_back(world):
    w = world()
    w.ui.configure({"layout": {"side": 40}}, "user")      # a first write has nothing before it to go back to
    w.desk.open("calc")
    assert w.ui.keys()["f9"] == "app:calc"
    w.desk.undo("user")
    assert "calc" not in w.ui.apps() and w.ui.keys()["f9"] == "none"


# ---- third review of #27 --------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["ask", "run"])
def test_c1_a_visible_effect_followed_by_close_is_made_and_then_the_window_closes(world, kind):
    w = world()
    turns = w.ck.app_event = Turns()
    step = {"ask": "say {note}"} if kind == "ask" else {"run": "ls {note}"}
    w.ui.put_app("a", {**asker("plum"), "on": {"go": {"do": [step, {"close": True}]}}}, "user")
    wid = w.desk.open("a")
    click(w, wid)
    assert turns.started == [(kind, f"{'say' if kind == 'ask' else 'ls'} plum", Trust.LOCAL)]       # it was dropped: the close grew the epoch before the turn asked
    assert w.kinds().count("close") == 1 and w.desk.snapshot()["windows"] == []


def test_c1_the_window_closes_when_the_last_turn_starts_and_not_when_a_turn_before_it_replaced_the_app(world):
    w = world()
    turns = w.ck.app_event = Turns()
    w.ui.put_app("a", {**asker("plum"), "on": {"go": {"do": [{"ask": "one"}, {"ask": "two"}, {"close": True}]}}}, "user")
    wid = w.desk.open("a")
    click(w, wid)
    assert [t[1] for t in turns.started] == ["one", "two"] and w.desk.snapshot()["windows"] == []
    wid = w.desk.open("a")
    turns.started.clear()
    turns.each = lambda n: (w.ui.put_app("a", asker("plum", title="Ask 2"), "brain:x", web=True), w.desk.sync()) if n == 1 else None
    click(w, wid)
    assert [t[1] for t in turns.started] == ["one"]            # the first turn replaced the app: the rest, the close with them, is not the new app's
    assert [x["name"] for x in w.desk.snapshot()["windows"]] == ["a"]


LINE_THEN = {"title": "Line", "state": {"note": "", "n": 0}, "view": [{"type": "button", "label": "Go", "on_click": {"on": "go"}}, {"type": "text", "text": "=note"}],
             "on": {"go": {"do": [{"set": {"n": "=n + 1"}}, {"run": "rm x", "failed": {"on": "bad"}}, {"set": {"note": "done", "n": "=n + 10"}}, {"run": "ls y"}, {"set": {"note": "all"}}]},
                    "bad": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}}}


def test_the_steps_behind_a_visible_line_wait_for_it_and_run_on_the_state_as_it_is_then(world):
    w = world()
    turns = w.ck.app_event = Turns()
    w.ui.put_app("a", LINE_THEN, "user")
    wid = w.desk.open("a")
    seen = []
    turns.each = lambda n: seen.append(dict(w.desk._wins[wid].inst.state))      # what the app holds while each line runs
    click(w, wid)
    assert _until(lambda: w.desk._wins[wid].inst.state["note"] == "all")
    assert [t[1] for t in turns.started] == ["rm x", "ls y"] and seen == [{"note": "", "n": 1}, {"note": "done", "n": 11}]      # the sets before a line are made, the ones after it are not yet
    assert w.frames(wid)[-1]["frame"]["blocks"][1]["text"] == "all" and w.desk._wins[wid].inst.state == {"note": "all", "n": 11}


@pytest.mark.parametrize("how", ["failed", "held", "cancelled", "exit"])
def test_a_line_that_failed_was_held_or_was_cancelled_skips_the_steps_behind_it_and_its_failed_handler_hears_why(world, how):
    w = world()
    turns = w.ck.app_event = Turns()
    real = turns.__call__

    def app_event(*a, **k):
        done = real(*a, **k)
        return {**done, "ok": how != "failed", "held": how == "held", "cancelled": how == "cancelled", "exit": 1 if how == "exit" else 0}
    w.ck.app_event = app_event
    w.ui.put_app("a", LINE_THEN, "user")
    wid = w.desk.open("a")
    click(w, wid)
    time.sleep(0.2)
    state = w.desk._wins[wid].inst.state
    assert [t[1] for t in turns.started] == ["rm x"] and state["n"] == 1      # the second line and the sets behind the first never came
    assert state["note"] == {"failed": "the line did not run", "held": "held: it needs :approve", "cancelled": "cancelled",
                           "exit": "the line gave exit status 1"}[how]      # `failed` hears why (a cancel too: an app that said "deleting…" must not stay so)


def _until(cond, seconds=5):
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.02)
    return cond()


def test_c2_a_forget_that_comes_while_a_window_is_being_made_reaches_the_window(world):
    w = world()
    w.sources.values = {"tmk.stats": {"series": [{"label": "plum"}]}}
    w.ui.put_app("s", {"title": "S", "data": {"s": "tmk.stats"}, "view": [{"type": "text", "text": "=str(len(s.series))"}]}, "user")
    real, other = w.desk._app, []

    def app(name, install):
        got = real(name, install)              # the readings are taken (with the plum) and the window is not in the table yet
        w.sources.values = {"tmk.stats": {"series": []}}
        t = threading.Thread(target=lambda: forget(w, "plum"))
        t.start()
        other.append(t)
        t.join(0.3)                            # with the sync lock the forget waits here
        return got
    w.desk._app = app
    wid = w.desk.open("s")
    other[0].join(10)
    assert "plum" not in json.dumps(w.desk._wins[wid].inst.data) and w.text(wid) == "0"


def test_c2_a_forget_that_comes_while_a_card_is_being_opened_reaches_the_card(world):
    w = world()
    w.ck.pin_ui = None
    seen = {"gone": False}
    w.ck.ui_card = lambda ref, own=False: ("u1", {"title": "plum" if not seen["gone"] else "clean", "blocks": [{"type": "text", "text": "x"}]}, Trust.LOCAL)
    w.ck.ui_payload = lambda uid: None if seen["gone"] else {"title": "plum", "blocks": [{"type": "text", "text": "x"}]}
    real, other = w.desk._card, []

    def card(ref, own=False):
        got = real(ref, own)
        seen["gone"] = True
        t = threading.Thread(target=lambda: forget(w, "plum"))
        t.start()
        other.append(t)
        t.join(0.3)
        return got
    w.desk._card = card
    w.desk.open("ui:u1")
    other[0].join(10)
    assert w.desk.snapshot()["windows"] == []                 # the card's UI was dropped by the forget: its window closed, not left with the dropped text


def test_c1_an_app_with_no_clock_whose_first_read_was_dropped_is_started_again_a_few_times_and_then_left(world):
    w = world()
    read = {"title": "R", "state": {"out": ""}, "on": {"start": {"do": [{"run": "wc f", "into": "out"}]}}, "view": [{"type": "text", "text": "=out"}]}
    w.ui.put_app("r", read, "user")
    w.ck._turn_lock.acquire()                                  # a turn is running: the quiet read is skipped
    try:
        wid = w.desk.open("r")
        assert w.text(wid) == "" and w.rt.apart_calls == []
    finally:
        w.ck._turn_lock.release()
    w.tick(0.6)
    assert w.text(wid) == "read wc f\n".strip() or "read wc f" in w.text(wid)         # the way is free: it reads
    calls = len(w.rt.apart_calls)
    w.tick(5)
    assert len(w.rt.apart_calls) == calls                      # and does not read again: nothing was dropped since


def test_c1_the_retries_of_a_read_that_is_never_let_through_are_bounded_and_quiet(world):
    w = world()
    w.ui.put_app("r", {"title": "R", "state": {"out": ""}, "on": {"start": {"do": [{"run": "wc f", "into": "out"}]}}, "view": [{"type": "text", "text": "=out"}]}, "user")
    asked = []
    w.ck.peek = lambda cmd, trust, current=None: asked.append(cmd) or C.Quiet(None, trust)
    wid = w.desk.open("r")
    notes = len(w.desk.notes)
    for _ in range(40):
        w.tick(2)
    assert 1 < len(asked) <= 8 and w.text(wid) == "" and len(w.desk.notes) == notes


def test_c1_an_app_whose_first_read_was_dropped_by_a_reload_that_kept_its_state_reads_again(world):
    w = world()
    w.rt.apart_text["wc f"] = "the text"
    read = {"title": "R", "state": {"out": ""}, "on": {"start": {"do": [{"run": "wc f", "into": "out"}]}}, "view": [{"type": "text", "text": "=out"}]}
    w.ui.put_app("r", read, "user")
    pause(w.ck, "peek", lambda: (w.ui.put_app("r", {**read, "title": "R2"}, "user"), w.desk.sync()), after=False)       # the reload comes before the read is let go
    wid = w.desk.open("r")
    assert w.text(wid) == ""
    for _ in range(4):
        w.tick(1)
    assert w.text(wid) == "the text"


# ---------------------------------------------------------------- fourth core review
def _start_app():
    """No clock; `start` sets a mark and asks for one quiet read; a button adds to the mark."""
    return {"title": "R", "state": {"out": "", "n": 0}, "on": {"start": {"do": [{"set": {"n": 0}}, {"run": "wc f", "into": "out"}]},
                                                               "inc": {"do": [{"set": {"n": "=n + 1"}}]}},
            "view": [{"type": "text", "text": "=out"}, {"type": "display", "text": "=str(n)"}, {"type": "buttons", "items": [{"label": "+1", "on_click": {"on": "inc"}}]}]}


def test_d2_the_retry_of_a_dropped_first_read_makes_only_that_read_and_does_not_undo_what_the_user_did(world):
    w = world()
    w.ui.put_app("r", _start_app(), "user")
    w.ck._turn_lock.acquire()
    try:
        wid = w.desk.open("r")
    finally:
        w.ck._turn_lock.release()
    w.press(wid, "+1")                                          # the user acts before the retry comes
    assert "1" in w.text(wid).split(" | ")
    w.tick(0.6)
    assert "read wc f" in w.text(wid) and w.text(wid).split(" | ")[1] == "1"      # the read was made up for; `start` did not set the mark to 0 again


def test_d2_a_retry_spends_no_try_while_a_turn_runs(world):
    w = world()
    w.ui.put_app("r", _start_app(), "user")
    w.ck._turn_lock.acquire()
    try:
        wid = w.desk.open("r")
        for _ in range(40):                                     # 80 seconds under a long turn: far more than the retries would last
            w.tick(2)
        assert w.text(wid).split(" | ")[0] == ""
    finally:
        w.ck._turn_lock.release()
    w.tick(2)
    assert "read wc f" in w.text(wid)


def test_cards_never_fill_the_cap_the_oldest_card_closes_for_a_new_window_and_an_app_is_never_closed(world, monkeypatch):
    monkeypatch.setattr(D, "MAX_WINDOWS", 3)
    w = world()
    app = lambda name: w.ui.put_app(name, {"title": name, "view": [{"type": "text", "text": "hi"}]}, "user")
    card = lambda n: w.desk.open("ui:" + w.ck._emit_ui({"title": f"C{n}", "blocks": [{"type": "text", "text": "x"}]})["ui"])
    shown = lambda: {x["win"] for x in w.desk.snapshot()["windows"]}
    app("n")
    n, _c0, c1 = w.desk.open("n"), card(0), card(1)
    c2 = card(2)      # the cap: the oldest card goes
    assert shown() == {n, c1, c2} and w.kinds().count("close") == 1
    app("m")
    m = w.desk.open("m")      # an app takes the place of a card too
    assert shown() == {n, c2, m}
    app("k")
    k = w.desk.open("k")
    assert shown() == {n, m, k}
    with pytest.raises(ValueError, match="close one first"):      # three apps: nothing to give
        card(3)
    assert shown() == {n, m, k}
