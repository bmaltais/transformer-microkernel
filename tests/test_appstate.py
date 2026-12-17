"""The state of an app as files (`Desktop` `runtime=`): /apps/NAME/state/VAR, one file per variable, written with `Runtime.put_files` and read back when a window
opens. Against the real engine (a few seconds each): the files are the kernel's, so `cat`, `echo` and `rm` are the person's way in."""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakePool
from test_desktop import Clock, Sources

from tmk import apps as A
from tmk import appspec
from tmk import cockpit as C
from tmk import desktop as D
from tmk import runtime as RT
from tmk.components import ComponentLayer
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.security import Trust
from tmk.store import DirStore
from tmk.style import StyleLayer
from tmk.uilayer import UILayer

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"), pytest.mark.xdist_group("runtime")]
H = bytes(range(32))


def multi():
    """Eight variables of every declared type; one click ("go") changes five of them, "web" reads a web file into `page`."""
    return {"title": "Multi", "state": {"n": 0, "ratio": 0.5, "name": "x", "on": False, "items": [], "cfg": {"a": 1}, "page": "", "idle": "same"},
            "on": {"go": {"do": [{"set": {"n": "=n + 1", "ratio": "=ratio * 2", "name": '="n" + str(n)', "on": "=not on", "items": "=push(items, n, 20)"}}]},
                   "web": {"do": [{"run": "cat /page", "into": "page"}]}, "ready": {"do": []}},
            "view": [{"type": "text", "text": "=str(n)"}, {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}, {"label": "Web", "on_click": {"on": "web"}}]}]}


class Box:
    """One session on a state dir: the runtime, a cockpit and a desktop that saves the state of its apps (`files=`)."""

    def __init__(self, root, defs=None):
        self.root = root
        self.rt = Runtime(str(root / "state"))
        self.ck = C.Cockpit(self.rt, FakePool([]), DirStore(root / "docs"))
        self.desk = D.Desktop(self.ck, UILayer(self.rt.state, H), StyleLayer(self.rt.state, H), ComponentLayer(self.rt.state, H), Sources(), monotonic=Clock(), thread=False, runtime=self.rt)
        self.ck.desktop = self.desk
        for name, defn in (defs or {}).items():
            self.desk.ui.put_app(name, defn, "user")

    def inst(self, name):
        return self.desk._named(name).inst

    def open(self, name):
        wid = self.desk.open(name)
        self.desk.flush()      # (the first save of its files is the writer's)
        return wid, self.inst(name)

    def press(self, wid, label):
        """A click, and the state writer done with what it saved."""
        self.click(wid, label)
        self.desk.flush()

    def click(self, wid, label):
        win = next(w for w in self.desk.snapshot()["windows"] if w["win"] == wid)
        block = next(b for b in win["frame"]["blocks"] if any(i.get("label") == label for i in b.get("items", [])))
        self.desk.event(wid, win["frame"]["rev"], block=block["id"], item=[i["label"] for i in block["items"]].index(label))

    def save(self, name):
        """The window's state queued, and the state writer done with it."""
        self.desk._save(self.desk._named(name))
        self.desk.flush()

    def scrub(self, words):
        """`:forget WORDS` of the cockpit, and the state writer done with the files."""
        self.ck._scrub(words)
        self.desk.flush()

    def cat(self, path):
        self.desk.flush()      # (the state writer is another thread: what a click saved is there once it is done)
        return self.rt.run(f"cat {path}")["text"]

    def close(self):
        self.desk.shutdown()
        self.ck.close()


@pytest.fixture
def box(tmp_path):
    made = []

    def make(defs=None, root=None):
        made.append(Box(root or tmp_path, defs))
        return made[-1]
    yield make
    for b in made:
        b.close() if not b.rt._closed else None


def restart(b, defs=None):
    root = b.root
    b.close()
    return Box(root, defs)


def test_the_state_comes_back_after_a_restart_and_the_files_are_the_kernels(box):
    b = box({"multi": multi()})
    wid, inst = b.open("multi")
    b.press(wid, "Go")
    b.press(wid, "Go")
    want = dict(inst.state)
    assert want["n"] == 2 and want["on"] is False and want["items"] == [0, 1] and want["cfg"] == {"a": 1}
    # a person's view of it: text as it is, numbers as digits, a bool as true or false, a list or object as JSON
    assert [b.cat(f"/apps/multi/state/{v}") for v in ("n", "name", "on", "items", "cfg", "idle")] == ["2\n", "n1\n", "false\n", "[0, 1]\n", '{"a": 1}\n', "same\n"]
    b = restart(b)
    assert dict(b.open("multi")[1].state) == want
    wid = b.desk._named("multi").id
    b.press(wid, "Go")
    assert b.inst("multi").state["n"] == 3                      # it goes on from there
    assert b.cat("/apps/multi/state/n") == "3\n"


def test_a_person_sets_a_variable_with_echo_and_a_bad_or_changed_one_costs_only_itself(box):
    b = box({"multi": multi()})
    b.open("multi")
    b.rt.run("echo 41 > /apps/multi/state/n")                      # a number as digits
    b.rt.run("echo hello there > /apps/multi/state/name")           # text as it is
    b.rt.run("echo maybe > /apps/multi/state/on")                    # not a bool: that variable starts from the definition
    b.rt.run("echo [1, 2 > /apps/multi/state/items")                 # damaged JSON
    b.rt.run("echo true > /apps/multi/state/ratio")                  # the wrong type
    b.rt.run("echo 9 > /apps/multi/state/gone")                      # not in the definition: ignored
    b = restart(b)
    state = b.open("multi")[1].state
    assert state["n"] == 41 and state["name"] == "hello there" and state["idle"] == "same"
    assert (state["on"], state["items"], state["ratio"]) == (False, [], 0.5)
    assert "gone" not in state


def test_a_variable_whose_type_changed_in_the_definition_starts_from_the_new_default_and_the_others_stay(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    other = multi()
    other["state"] = {**other["state"], "idle": 5, "cfg": ["x"], "extra": 7}
    b = restart(b, {"multi": other})
    state = b.open("multi")[1].state
    assert (state["idle"], state["cfg"], state["extra"]) == (5, ["x"], 7)       # a new type, a new variable: from the definition (a variable that became text reads whatever its file says)
    assert state["n"] == 1 and state["name"] == "n0" and state["on"] is True and state["items"] == [0]      # the rest is kept


def test_rm_r_of_the_state_folder_starts_the_app_fresh(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    listing = b.rt.run("ls /apps/multi/state")["text"].split()
    assert sorted(listing) == sorted(multi()["state"])
    out = b.rt.run("rm -r /apps/multi/state")      # the app's whole state, as a person resets it
    assert out["exit"] == 0 and "state/" not in b.rt.run("ls /apps/multi")["text"].split()
    b = restart(b)
    assert b.open("multi")[1].state == multi()["state"]


def test_forget_removes_the_files_that_hold_the_text_of_apps_that_are_open_or_not(box):
    defs = {"multi": multi(), "other": {**multi(), "title": "Other"}}
    b = box(defs)
    for name in defs:
        b.press(b.open(name)[0], "Go")
    b.rt.put_files({"/apps/multi/state/name": b"pineapple tea\n", "/apps/other/state/name": b"pineapple\n", "/apps/other/state/idle": b"kept\n"})
    b = restart(b, defs)                      # nothing is open: the files are all there is
    b.scrub(["pineapple"])                # `:forget pineapple` of the cockpit reaches the desktop, and the desktop the files
    assert "pineapple" not in b.rt.run("cat /apps/multi/state/name /apps/other/state/name")["text"]
    assert b.cat("/apps/other/state/idle") == "kept\n" and b.cat("/apps/multi/state/n") == "1\n"      # the others stay
    assert b.open("multi")[1].state["name"] == "x" and b.inst("multi").state["n"] == 1


def test_forget_starts_an_open_window_anew_and_its_files_with_it(box):
    app = {**multi(), "face": "<p>x</p>"}
    b = box({"multi": app})
    wid, inst = b.open("multi")
    b.press(wid, "Go")
    inst.set({"idle": "pineapple"}, inst.epoch)
    b.save("multi")
    assert b.cat("/apps/multi/state/idle") == "pineapple\n"
    b.scrub(["pineapple"])
    assert b.inst("multi").state["n"] == 0 and b.cat("/apps/multi/state/idle") == "same\n" and b.cat("/apps/multi/state/n") == "0\n"




def test_a_click_that_changes_several_variables_is_one_batch_and_one_fsync(box, monkeypatch):
    b = box({"multi": multi()})
    wid, inst = b.open("multi")
    syncs, real = [], os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (syncs.append(fd), real(fd))[1])
    b.press(wid, "Go")
    assert len(syncs) == 1 and inst.state["n"] == 1 and b.cat("/apps/multi/state/items") == "[0]\n"
    syncs.clear()
    b.press(wid, "Web")                                    # one variable changes (the quiet read's answer): one write
    assert len(syncs) == 1 and "no such file" in b.cat("/apps/multi/state/page")
    syncs.clear()
    b.save("multi")                   # nothing changed since: no write at all
    assert not syncs


def test_an_app_that_binds_host_data_saves_only_the_definitions_values_and_reads_the_files_a_person_wrote(box):
    host = {"title": "Host", "state": {"n": 0}, "data": {"cpu": "host.cpu"}, "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}},
            "view": [{"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}]}]}
    b = box({"host": host})
    wid, inst = b.open("host")
    b.press(wid, "Go")
    assert inst.state["n"] == 1 and b.cat("/apps/host/state/n") == "0\n"      # (its file holds the definition's value: the live one is never written)
    b.rt.put_files({"/apps/host/state/n": b"5\n"}, parents=True)      # (a file of the person's: its host data is never written, and a file they wrote is read)
    b = restart(b, {"host": host})
    assert b.open("host")[1].state["n"] == 5 and b.cat("/apps/host/state/n") == "5\n"


def test_a_state_the_definition_cannot_draw_starts_anew(box):
    app = {"title": "First", "state": {"n": 1, "k": 0}, "on": {"go": {"do": [{"set": {"k": "=k + 1"}}]}},
           "view": [{"type": "text", "text": "=str(10 / n)"}, {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}]}]}
    b = box({"first": app})
    wid, _ = b.open("first")
    b.press(wid, "Go")
    b.rt.put_files({"/apps/first/state/n": b"0\n"})          # a hand-made file: a number the view cannot divide by
    b = restart(b, {"first": app})
    state = b.open("first")[1].state
    assert state["n"] == 1 and state["k"] == 0                  # all of it starts anew


def test_a_failed_save_is_told_once_and_tried_again_with_what_is_still_unsaved(box, monkeypatch):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    put = b.rt.put_files
    monkeypatch.setattr(b.rt, "put_files", lambda *a, **k: (_ for _ in ()).throw(ValueError("denied by policy")))
    b.press(wid, "Go")
    b.press(wid, "Go")
    assert [n for n in b.desk.notes if "not saved" in n and "denied by policy" in n] and sum("not saved" in n for n in b.desk.notes) == 1
    monkeypatch.setattr(b.rt, "put_files", put)
    b.press(wid, "Go")
    assert b.cat("/apps/multi/state/n") == "3\n"


def holding(b, fn, *a):
    """`fn` on a thread while the test holds the runtime's lock (a run or a build has it): it must answer, at once, with the lock still held."""
    box = []
    t = threading.Thread(target=lambda: box.append(fn(*a)), daemon=True)
    t0 = time.monotonic()
    t.start()
    t.join(3)
    assert not t.is_alive() and time.monotonic() - t0 < 2, "it waited for the runtime"
    return box[0] if box else None


def held(b):
    """The runtime's lock held by the test, as a run or a build holds it (a context manager)."""
    class Lock:
        def __enter__(self):
            b.rt._lock.acquire()

        def __exit__(self, *exc):
            b.rt._lock.release()
    return Lock()


def test_a_save_never_waits_for_the_runtime_and_a_tick_never_waits_for_the_writer(box):
    b = box({"multi": multi()})
    b.desk.subscribe(lambda m: None)                          # (the clock only ticks for someone who looks)
    wid, inst = b.open("multi")
    b.desk.flush()
    with held(b):                                             # a long run or a build: the writer waits for it, nobody else
        holding(b, b.click, wid, "Go")                        # a click: its frame, and the save queued after it
        holding(b, b.desk.tick_once)                          # the clock: it carries every window's ticks and timers
        assert inst.state["n"] == 1
    assert b.cat("/apps/multi/state/n") == "1\n"              # (the writer was waiting for the runtime: it wrote when it came free)


def test_a_click_then_a_close_while_the_runtime_is_held_is_not_lost(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.desk.flush()
    with held(b):
        holding(b, b.click, wid, "Go")
        holding(b, b.click, wid, "Go")
        assert holding(b, b.desk.close, "multi")              # the window goes; its last state is the writer's
    assert b.cat("/apps/multi/state/n") == "2\n"
    b = restart(b)
    assert b.open("multi")[1].state["n"] == 2


def test_a_shutdown_while_the_runtime_is_held_writes_the_state_before_it_returns(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.desk.flush()
    b.rt._lock.acquire()
    try:
        holding(b, b.click, wid, "Go")
        timer = threading.Timer(0.5, b.rt._lock.release)      # the run ends while the desktop is shutting down
        timer.start()
        b.desk.shutdown()
        timer.join()
    finally:
        if b.rt._lock.locked():
            b.rt._lock.release()
    assert b.rt.run("cat /apps/multi/state/n")["text"] == "1\n"      # (before the runtime closes: the cockpit closes it after the desktop)


def test_a_shutdown_that_cannot_write_in_time_says_so(box, monkeypatch):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.desk.flush()
    monkeypatch.setattr(D, "FLUSH_WAIT", 0.3)
    with held(b):
        holding(b, b.click, wid, "Go")
        holding(b, b.desk.shutdown)
        assert any("not all written" in n for n in b.desk.notes)


def test_an_open_during_a_run_shows_the_window_at_once_and_takes_its_state_when_the_runtime_is_free(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    b.press(wid, "Go")
    b = restart(b)
    seen = []
    b.desk.subscribe(lambda m: seen.append(m["type"]))
    with held(b):
        wid = holding(b, b.desk.open, "multi")
        assert "open" in seen and b.desk._named("multi").loading and any("saved state" in n for n in b.desk.notes)
        assert b.inst("multi").state["n"] == 0                # as it starts, until the files can be read
        with pytest.raises(ValueError, match="loading"):      # (a click meanwhile is answered: refused, at once)
            b.click(wid, "Go")
        holding(b, b.desk.tick_once)
        assert b.desk._named("multi").loading
    b.desk.flush()
    assert not b.desk._named("multi").loading and b.inst("multi").state["n"] == 2 and b.cat("/apps/multi/state/n") == "2\n"      # the files, as they were, are not written over
    assert seen.index("open") < len(seen)


def test_a_window_that_opens_with_no_files_during_a_run_takes_clicks_once_the_writer_found_none(box):
    b = box({"multi": multi()})
    with held(b):
        wid = holding(b, b.desk.open, "multi")
        with pytest.raises(ValueError, match="loading"):
            b.click(wid, "Go")
    b.desk.flush()
    assert not b.desk._named("multi").loading and b.inst("multi").state["n"] == 0      # there was nothing to take: it starts as it was
    b.press(wid, "Go")
    assert b.cat("/apps/multi/state/n") == "1\n" and b.inst("multi").state["n"] == 1


def test_a_window_that_opens_before_the_last_save_of_its_app_is_written_takes_that_state(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.desk.flush()
    with held(b):
        holding(b, b.click, wid, "Go")
        holding(b, b.desk.close, "multi")                     # its last state is queued, not written
        holding(b, b.desk.open, "multi")                      # the files do not say it yet: the window waits for the writer
        assert b.desk._named("multi").loading
    b.desk.flush()
    assert b.inst("multi").state["n"] == 1 and b.cat("/apps/multi/state/n") == "1\n"


def test_a_forget_of_many_files_racing_an_open_never_shows_the_forgotten_text(box):
    """More than eight files means several `rm` lines, with the runtime free between them: an open that read its files there got the text back."""
    names = [f"a{i}" for i in range(10)]
    defs = {n: {**multi(), "title": n} for n in names}
    b = box(defs)
    b.rt.put_files({f"/apps/{n}/state/name": b"pineapple tea\n" for n in names}, parents=True)
    b.rt.put_files({f"/apps/{n}/state/idle": b"pineapple\n" for n in names}, parents=True)
    first, release, real = threading.Event(), threading.Event(), b.rt.run
    b.rt.run = lambda cmd, *a, **k: (first.set(), release.wait(5), real(cmd, *a, **k))[2] if cmd.startswith("rm ") else real(cmd, *a, **k)
    scrub = threading.Thread(target=b.ck._scrub, args=(["pineapple"],), daemon=True)
    scrub.start()
    assert first.wait(5), "the forget never began to remove"
    holding(b, b.desk.open, "a3")                             # between two removals: the window opens, at once
    assert b.desk._named("a3").loading
    release.set()
    scrub.join(5)
    b.desk.flush()
    inst = b.inst("a3")
    assert not b.desk._named("a3").loading and inst.state["name"] == "x" and inst.state["idle"] == "same"
    assert "pineapple" not in b.rt.run("cat " + " ".join(f"/apps/{n}/state/{v}" for n in names for v in ("name", "idle")))["text"]


def test_a_forget_reaches_a_window_that_was_waiting_for_its_files_when_it_came(box):
    b = box({"multi": multi()})
    b.rt.put_files({"/apps/multi/state/name": b"pineapple\n"}, parents=True)
    with held(b):
        holding(b, b.desk.open, "multi")                      # its load is queued first ...
        holding(b, b.ck._scrub, ["pineapple"])                # ... the forget behind it
    b.desk.flush()
    assert b.inst("multi").state["name"] == "x" and b.cat("/apps/multi/state/name") == "x\n"      # (the load went behind the forget, found nothing, and the window wrote its own)


def test_a_state_that_holds_a_lone_surrogate_is_saved_with_it_replaced_and_stops_no_other_window(box):
    ticker = {"title": "Ticker", "state": {"t": 0}, "tick": 250, "on": {"tick": {"do": [{"set": {"t": "=t + 1"}}]}}, "view": [{"type": "text", "text": "=str(t)"}]}
    b = box({"multi": {**multi(), "face": "<p>x</p>"}, "ticker": ticker})
    b.desk.subscribe(lambda m: None)
    _, inst = b.open("multi")
    b.open("ticker")
    inst.set({"idle": "a\ud800b", "items": ["\ud800"]}, inst.epoch)
    before = b.inst("ticker").state["t"]
    b.desk._after(b.desk._named("multi"), [])                  # a frame and a save: neither raises
    b.desk._named("ticker").due = 0
    b.desk.tick_once()
    b.desk.flush()
    assert b.inst("ticker").state["t"] > before                # the other window's tick ran
    assert b.cat("/apps/multi/state/idle") == "a\ufffdb\n" and "\\ud800" in b.cat("/apps/multi/state/items")
    assert not any("not saved" in n for n in b.desk.notes)


def test_a_save_that_raises_is_told_and_the_writer_goes_on_with_the_next_window(box, monkeypatch):
    b = box({"multi": multi(), "other": {**multi(), "title": "Other"}})
    _, inst = b.open("multi")
    wid, _ = b.open("other")
    b.desk.flush()
    monkeypatch.setattr(inst, "keep", lambda: (_ for _ in ()).throw(RuntimeError("odd")))
    b.desk._save(b.desk._named("multi"))
    b.press(wid, "Go")
    assert b.cat("/apps/other/state/n") == "1\n" and any("odd" in n for n in b.desk.notes)


def test_a_file_whose_name_is_no_variable_is_no_state_and_no_line_of_a_forget(box):
    """A web page can name a file anything (spaces, `;`, 200 characters): `:forget` ran `rm` lines made of the names, so a name was a command."""
    b = box({"multi": {**multi(), "face": "<p>x</p>"}})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    b.rt.put_files({"/notes.txt": b"milk and eggs\n"})
    b.rt.run('echo milk > "/apps/multi/state/a;rm notes.txt"')
    b.rt.run('echo milk > "/apps/multi/state/two words"')
    long = "x" * 200
    b.rt.run(f'echo milk > "/apps/multi/state/{long}"')
    b.rt.run('mkdir "/apps/UP;rm notes.txt"')
    b.rt.run('mkdir "/apps/UP;rm notes.txt/state"')
    b.rt.run('echo milk > "/apps/UP;rm notes.txt/state/n"')
    inst = b.inst("multi")
    inst.set({"idle": "milk"}, inst.epoch)
    b.save("multi")
    b.scrub(["milk"])
    assert b.cat("/notes.txt") == "milk and eggs\n"                                                  # nothing else was removed
    assert b.inst("multi").state["n"] == 0 and b.cat("/apps/multi/state/idle") == "same\n"           # the real variable was forgotten, and the open window with it (the scrub went on)
    assert "a;rm" in b.rt.run("ls /apps/multi/state")["text"] and "milk" in b.rt.run('cat "/apps/UP;rm notes.txt/state/n"')["text"]      # those files are not the apps' state: left as they are


def test_a_state_file_that_holds_text_beyond_ascii_is_forgotten_by_its_words_open_or_not(box):
    app = {**multi(), "face": "<p>x</p>"}
    b = box({"multi": app})
    _, inst = b.open("multi")
    inst.set({"items": ["café secret", "plain"]}, inst.epoch)
    b.save("multi")
    assert "café secret" in b.cat("/apps/multi/state/items")                          # a letter is written as itself, not as an escape
    b.rt.put_files({"/apps/multi/state/cfg": b'{"a": "caf\\u00e9 old"}\n'})     # a file of a build that escaped it
    b = restart(b, {"multi": app})
    b.scrub(["café"])
    assert "no such file" in b.cat("/apps/multi/state/items") and "no such file" in b.cat("/apps/multi/state/cfg")
    assert b.cat("/apps/multi/state/n") == "0\n"                                       # (the other variables stay)


def test_a_refused_save_is_told_once_and_not_tried_again_until_the_state_changes(box, monkeypatch):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    tries = []
    monkeypatch.setattr(b.rt, "put_files", lambda *a, **k: (tries.append(1), (_ for _ in ()).throw(ValueError("denied by policy")))[1])
    b.press(wid, "Go")
    assert len(tries) == 1
    for _ in range(5):                                         # frames and ticks that change nothing
        b.desk._after(b.desk._named("multi"), [])
        b.save("multi")
    assert len(tries) == 1 and sum("not saved" in n for n in b.desk.notes) == 1
    b.press(wid, "Go")                                         # the state is another one
    assert len(tries) == 2 and sum("not saved" in n for n in b.desk.notes) == 1




def ticker():
    """`multi` with a clock (every second `t` counts) and a face."""
    app = multi()
    app["state"]["t"], app["tick"], app["face"] = 0, 1000, "<p>x</p>"
    app["on"]["tick"] = {"do": [{"set": {"t": "=t + 1"}}]}
    return app


def error_of(b, wid):
    return next(w for w in b.desk.snapshot()["windows"] if w["win"] == wid)["frame"]["error"]


def test_a_window_that_is_loading_refuses_input_says_so_and_runs_no_clock_until_its_state_lands(box):
    b = box({"multi": ticker()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    b.press(wid, "Go")
    b = restart(b, {"multi": ticker()})
    b.desk.subscribe(lambda m: None)
    with held(b):
        wid = holding(b, b.desk.open, "multi")
        assert error_of(b, wid) == D.LOADING                  # the window's own line, in the web desk and the terminal
        rev = next(w for w in b.desk.snapshot()["windows"] if w["win"] == wid)["frame"]["rev"]
        for refused in (lambda: b.click(wid, "Go"), lambda: b.desk.event(wid, rev, key="x"), lambda: b.desk.call(wid, "go", {}, 0)):
            with pytest.raises(ValueError, match="loading its saved state"):
                refused()
        started = dict(b.inst("multi").state)                 # (an app with no `start` runs its tick handler as it starts: t is 1)
        b.desk._mono.now += 5
        holding(b, b.desk.tick_once)
        assert b.inst("multi").state == started and started["n"] == 0      # no click, no tick: nothing the load would write over
        assert holding(b, b.desk.tick_once) is not None
    b.desk.flush()
    assert not b.desk._named("multi").loading and not error_of(b, wid)
    assert b.inst("multi").state["n"] == 2                    # the files, as they were
    b.press(wid, "Go")
    assert b.inst("multi").state["n"] == 3 and b.cat("/apps/multi/state/n") == "3\n"
    b.desk._mono.now += 5
    b.desk.tick_once()
    assert b.inst("multi").state["t"] > started["t"]          # its clock runs again


def test_an_open_when_a_refresh_is_due_runs_none_on_the_calling_thread_and_the_writer_takes_the_state(box, monkeypatch):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    b.press(wid, "Go")
    b = restart(b)
    b.rt.run("pwd")                                           # (a context that has grown since the open)
    refreshed, real = [], b.rt._refresh

    def spy(*a, **k):
        before = b.rt.stats()["refreshes"]
        try:
            return real(*a, **k)
        finally:
            if b.rt.stats()["refreshes"] > before:
                refreshed.append(threading.get_ident())
    monkeypatch.setattr(b.rt, "_refresh", spy)
    monkeypatch.setattr(RT, "REFRESH_TOKENS", 0)              # a sync and a reopen are due
    loading = []
    b.desk.subscribe(lambda m: loading.append(b.desk._named(m["win"]["name"]).loading) if m["type"] == "open" else None)
    t0 = time.monotonic()
    b.desk.open("multi")                                      # the calling thread, as the UI's, under the sync lock
    assert time.monotonic() - t0 < 2 and loading == [True]    # (the window opened loading)
    assert threading.get_ident() not in refreshed
    b.desk.flush()
    assert refreshed and threading.get_ident() not in refreshed      # the writer's own thread did it
    assert not b.desk._named("multi").loading and b.inst("multi").state["n"] == 2


def test_rm_app_keeps_the_last_save_and_a_later_app_that_takes_the_name_starts_from_nothing(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    with held(b):                                             # the last save of the closing window is queued while a run holds the runtime
        holding(b, b.click, wid, "Go")
        holding(b, b.desk.remove_app, "multi", "user")
    b.desk.flush()
    assert b.rt.details("/apps/multi/state")                  # removal keeps the state (:undo brings the app back whole), the last click included
    b.desk.ui.put_app("multi", dict(multi(), title="Other"), "user")      # another app that takes the name
    assert b.open("multi")[1].state == multi()["state"]


def test_a_state_that_cannot_be_read_at_close_is_a_note_and_the_window_still_closes(box, monkeypatch):
    b = box({"multi": multi()})
    b.open("multi")

    def boom(self):
        raise RuntimeError("no state")
    monkeypatch.setattr(A.Instance, "keep", boom)
    assert b.desk.close("multi") and b.desk._named("multi") is None
    assert any("not saved" in n and "no state" in n for n in b.desk.notes)


@pytest.mark.parametrize("raised", [RuntimeError("runtime is closed"), RT.Held("details")])
def test_a_forget_that_finds_the_runtime_closed_or_held_is_a_note_and_not_the_writers_catch_all(box, monkeypatch, raised):
    b = box({"multi": multi()})
    real = b.rt.details

    def details(path=".", wait=True):
        if path == "/apps":
            raise raised
        return real(path, wait)
    monkeypatch.setattr(b.rt, "details", details)
    b.scrub(["pineapple"])
    assert any(n.startswith("forget:") and "not looked at" in n for n in b.desk.notes)
    assert not any(n.startswith("state:") for n in b.desk.notes)


# ---- a brain's `use` works a test window: the person's state and files are never touched (3e2) ------------------------------------------
def play(b, *lines, inside=None):
    """The lines worked on a test window of `multi`; `inside(win)` runs while it is open. Its state when the lines were done."""
    with b.desk.using("multi", Trust.MODEL, lambda s: None) as win:
        appspec.play_lines(win, list(lines), win.wait)
        inside and inside(win)
        return dict(win.state)


def test_a_use_of_a_window_that_is_closed_works_a_copy_of_its_saved_files_and_writes_none(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    b.press(wid, "Go")
    b.desk.close(wid)
    b.desk.flush()
    assert play(b, "[Go]", "[Go]")["n"] == 4      # it began at the saved 2
    b.desk.flush()
    assert b.cat("/apps/multi/state/n") == "2\n" and b.desk.names() == frozenset() and len(b.desk._wins) == 0


def test_a_use_of_a_window_that_is_still_loading_says_so_and_never_writes_its_start_over_the_files(box, monkeypatch):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    b.press(wid, "Go")
    b = restart(b, {"multi": multi()})
    b.desk.subscribe(lambda m: None)
    monkeypatch.setattr(D, "DRAW_WAIT", 0.2)
    with held(b):
        wid = holding(b, b.desk.open, "multi")      # the window opens while a run has the files: it is loading
        def enter():
            try:
                return b.desk.using("multi", Trust.MODEL, time.sleep).__enter__()
            except ValueError as e:
                return str(e)
        assert "cannot be read now" in holding(b, enter)
        assert b.desk._named("multi").loading and len(b.desk._wins) == 1      # no test window was left
    b.desk.flush()
    assert b.inst("multi").state["n"] == 2 and b.cat("/apps/multi/state/n") == "2\n"      # the load took the files as they were
    assert play(b, "[Go]")["n"] == 3 and b.inst("multi").state["n"] == 2


def test_a_hot_reload_during_a_use_reaches_the_test_window_only_and_its_state_is_never_saved(box):
    b = box({"multi": multi()})
    wid, _ = b.open("multi")
    b.press(wid, "Go")
    new = {**multi(), "title": "Multi2"}

    def reload(win):
        b.desk.put_app("multi", new, "user")      # the app is changed while the use works
        assert win.state["n"] == 2 and win.defn["title"] == "Multi2"
    assert play(b, "[Go]", inside=reload)["n"] == 2
    b.desk.flush()
    assert b.inst("multi").state["n"] == 1 and b.cat("/apps/multi/state/n") == "1\n" and len(b.desk._wins) == 1


def test_a_typed_echo_into_the_state_of_an_open_window_updates_it_with_no_handler_run(box):
    defn = multi()
    defn["state"]["runs"] = 0
    defn["on"]["seen"] = {"do": [{"set": {"runs": "=runs + 1"}}]}
    defn["triggers"] = [{"when": "=n > 40", "on": "seen"}]
    b = box({"multi": defn})
    wid, inst = b.open("multi")
    before = dict(inst.state)
    assert b.ck.submit("echo 41 > /apps/multi/state/n")["ok"] and b.ck.submit("echo typed > /apps/multi/state/name")["ok"]
    b.desk.flush()
    assert (inst.state["n"], inst.state["name"]) == (41, "typed")      # the open window took the files: no reopen
    assert {k: v for k, v in inst.state.items() if k not in ("n", "name")} == {k: v for k, v in before.items() if k not in ("n", "name")}      # `runs` too: the trigger's handler did not run
    assert next(w for w in b.desk.snapshot()["windows"] if w["win"] == wid)["frame"]["blocks"][0]["text"] == "41"
    assert b.desk._named("multi").kept["n"] == "41\n"      # the writer's record of the files is the window's: its next save does not write the file back


def test_a_typed_echo_reaches_a_panel_app_a_brain_edited_to_bind_host_data_and_to_keep_a_state_key_of_its_own(box):
    """The top bar as a brain grew it: the shipped panel (its state files are written at the first start), then an edit that binds host.cpu and adds the state key `right`. The settings are files a
    typed line writes; the open window takes them, and a restart too. The edited app saves no file of its own (its host data stays out of them)."""
    shipped = A.bundled()["topbar"]
    edited = {**shipped, "state": {**shipped["state"], "right": "net,cpu"}, "data": {"cpu": "host.cpu"}}
    b = box()
    b.desk.panels()
    b.desk.flush()
    inst = b.inst("topbar")
    assert b.desk._named("topbar").panel == "top" and b.cat("/apps/topbar/state/height") == "28\n"
    b.desk.put_app("topbar", edited, "user")
    b.desk.flush()
    assert b.inst("topbar") is inst and inst.state["right"] == "net,cpu"
    assert b.ck.submit("echo 40 > /apps/topbar/state/height")["ok"] and b.ck.submit("echo net,mem > /apps/topbar/state/right")["ok"]
    b.desk.flush()
    assert (inst.state["height"], inst.state["right"]) == (40, "net,mem")
    b = restart(b, {"topbar": edited})
    assert b.open("topbar")[1].state["height"] == 40      # a restart takes the settings again


def test_a_fresh_worlds_shipped_topbar_has_its_state_files_with_the_definitions_values_and_a_host_bound_value_never_lands_in_one(box):
    """The shipped top bar binds host.* data, so it saves none of its own state; each declared variable still has its file, from the definition, for the person to edit."""
    b = box()
    b.desk.panels()
    b.desk.flush()
    inst = b.inst("topbar")
    state = A.bundled()["topbar"]["state"]
    assert [b.cat(f"/apps/topbar/state/{v}") for v in ("height", "time", "menus")] == ["28\n", "\n", "File,Edit,View,Window\n"] and "height" in state
    with inst._lock:      # (live readings: the clock's text and a changed height)
        inst.state["time"], inst.state["height"] = "12:34", 31
    b.save("topbar")
    assert [b.cat(f"/apps/topbar/state/{v}") for v in ("height", "time")] == ["28\n", "\n"]


def test_a_reread_that_runs_after_a_click_takes_only_what_the_line_wrote_and_a_removed_file_resets_its_variable(box):
    b = box({"multi": multi()})
    wid, inst = b.open("multi")
    b.rt.put_files({"/apps/multi/state/idle": b"typed\n"})      # what a typed line wrote (the writer has not reread it yet) ...
    frame = next(w for w in b.desk.snapshot()["windows"] if w["win"] == wid)["frame"]
    inst.event(frame["rev"], block=next(x["id"] for x in frame["blocks"] if x["type"] == "buttons"), item=0)      # ... a click comes first, and its save is not written yet: n is 1
    win = b.desk._named("multi")
    b.desk._reread(win)
    assert (inst.state["idle"], inst.state["n"], inst.state["items"]) == ("typed", 1, [0])      # the click is kept: only `idle` came from the files
    b.desk._write(win, inst.keep())
    assert b.cat("/apps/multi/state/n").strip() == "1" and b.cat("/apps/multi/state/idle").strip() == "typed"      # its save writes the click and leaves the line's file alone
    b.rt.run("rm /apps/multi/state/idle")
    b.desk._reread(win)
    assert (inst.state["idle"], inst.state["n"]) == ("same", 1)      # a file the line removed: that variable starts anew from the definition


def test_a_line_that_printed_a_rejected_ui1_line_still_makes_the_window_reread_what_it_wrote(box, monkeypatch):
    b = box({"multi": multi()})
    _, inst = b.open("multi")
    monkeypatch.setattr(b.ck, "_show", lambda *a, **k: "a rejected line")      # (the line fails after it ran: the file is written all the same)
    assert not b.ck.submit("echo 41 > /apps/multi/state/n")["ok"]
    b.desk.flush()
    assert inst.state["n"] == 41
