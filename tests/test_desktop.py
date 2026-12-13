"""tmk.desktop: the windows of the cockpit (apps and cards), their clock, hot reload, the pop-out slots and the lock order. Fakes for the runtime,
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
from tmk import policy as P
from tmk import userfs as U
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

    def read(self, names):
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
        self.ui, self.style = UILayer(self.state, H), StyleLayer(self.state, H)
        self.desk = D.Desktop(self.ck, self.ui, self.style, self.sources, clock=self.clock.wall, monotonic=self.clock, thread=False)
        self.ck.desktop = self.desk
        self.got = []
        self.desk.subscribe(self.got.append)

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

    def slow(self, data):
        time.sleep(0.25)
        return real(self, data)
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


# ---- cards, pins, pop-outs --------------------------------------------------------------------------------------------------------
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


def test_the_popout_slots_are_the_policys(world):
    w = world()
    w.ui.put_app("a", tiny(), "user")
    w.ui.put_app("b", tiny(), "user")
    a, b = w.desk.open("a"), w.desk.open("b")
    assert w.ck.gate.policy.popouts == 0 and not w.desk.popout(a)            # opt-in with a policy file
    w.ck.gate.policy = P.effective(P.replace(P.DEV, popouts=1))
    assert w.desk.popout(a) and w.desk.popout(a) and not w.desk.popout(b) and not w.desk.popout("w99")
    w.desk.popin(a)
    assert w.desk.popout(b)
    w.desk.close(b)                                                            # closing frees the slot too
    assert w.desk.popout(a) and w.desk.snapshot()["popouts"] == 1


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
        w.ck.submit(f":style density {'compact' if n % 2 else 'roomy'}")
        w.ck.submit(":undo-ui")

    def windows(n):
        w.desk.open(f"c{n % 3}")
        w.desk.snapshot()
        w.desk.close(f"c{(n + 1) % 3}")

    def layers(n):
        w.desk.put_app(f"c{n % 3}", {**counter(), "title": f"C{n}"}, "user")
        w.desk.configure({"autostart": [f"c{n % 3}"]}, "user")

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
    assert [m["gen"] for m in cfgs] == sorted({m["gen"] for m in cfgs}) and cfgs[-1]["apps"][0]["title"] == "v3"      # the last config message is the newest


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
    w = world()
    w.ui.put_app("c", tiny("C"), "user")
    both, real, ids = threading.Barrier(2), w.desk._app, []

    def app(name, install):
        win = real(name, install)
        both.wait(10)            # both have made their window and neither has put it in the table
        return win
    w.desk._app = app
    threads = [threading.Thread(target=lambda: ids.append(w.desk.open("c"))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(ids) == 2 and ids[0] == ids[1] and len(w.desk.snapshot()["windows"]) == 1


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
