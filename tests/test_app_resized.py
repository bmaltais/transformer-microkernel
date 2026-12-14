"""The handler `resized` of an app (tmk/apps.py): the room of the window's body in characters, said by a frontend through `Desktop.resize`. A tiny
inline app, no frontend: tests/test_tui_windows.py has the real terminal window."""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_desktop import World

from tmk import apps as A
from tmk import appspec as S


def sized(**extra):
    """cols and rows in state, shown in a text block; `n` counts the calls of `resized`."""
    return {"title": "Sized", "state": {"cols": 0, "rows": 0, "n": 0},
            "on": {"resized": {"args": ["w", "h"], "do": [{"set": {"cols": "=w", "rows": "=h", "n": "=n + 1"}}]}},
            "view": [{"type": "text", "text": "=str(cols) + 'x' + str(rows) + ' ' + str(n)"}], **extra}


def shown(inst):
    return inst.frame()["blocks"][0]["text"]


@pytest.fixture
def world(tmp_path):
    made = []

    def make():
        w = World(tmp_path, ())
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def text(w, wid):
    return w.win(wid)["frame"]["blocks"][0]["text"]


def test_the_handler_runs_with_a_new_size_and_not_twice_with_the_same_one():
    inst = A.Instance("s", sized())
    inst.start({})
    assert shown(inst) == "0x0 0"                    # a window that was told no size has not run it
    inst.resized(60, 20)
    inst.resized(60, 20)
    assert shown(inst) == "60x20 1"
    inst.resized(61, 20)
    assert shown(inst) == "61x20 2"


@pytest.mark.parametrize("bad", [(0, 5), (5, 0), (A.SIZE_MAX + 1, 5), (5.0, 5), (True, 5), ("5", 5), (None, 5)])
def test_a_size_that_is_not_a_whole_number_in_range_is_ignored(bad):
    inst = A.Instance("s", sized())
    inst.start({})
    assert inst.resized(*bad) == [] and shown(inst) == "0x0 0" and inst.size is None


def test_an_app_without_the_handler_ignores_sizes():
    inst = A.Instance("s", {"title": "T", "view": [{"type": "text", "text": "hi"}]})
    assert inst.start({}) == [] and inst.resized(60, 20) == [] and shown(inst) == "hi"


def test_a_window_runs_the_handler_when_it_has_a_size_and_on_every_change_and_after_a_reload(world):
    w = world()
    w.ui.put_app("s", sized(), "user")
    wid = w.desk.open("s")
    assert text(w, wid) == "0x0 0"
    w.desk.resize(wid, 60, 20)
    assert text(w, wid) == "60x20 1"
    w.desk.resize(wid, 60, 20)                                   # the same size again: not reported twice
    assert text(w, wid) == "60x20 1"
    w.desk.resize(wid, 80, 24)
    assert text(w, wid) == "80x24 2"
    w.desk.put_app("s", sized(title="Renamed"), "user")         # a new definition that keeps the state: it is told the size again
    w.desk.sync()
    assert text(w, wid) == "80x24 3"
    w.desk.resize("w99", 10, 10)                                 # a window that is not there
    w.desk.resize(wid, 0, 24)                                    # not a size
    assert text(w, wid) == "80x24 3"


def test_a_state_that_starts_anew_is_told_the_size_before_its_open_triggers_run(world):
    w = world()
    defn = sized(triggers=[{"at": "open", "on": "seen"}])
    defn["state"]["seen"] = ""
    defn["on"]["seen"] = {"do": [{"set": {"seen": "=str(cols) + 'x' + str(rows)"}}]}
    w.ui.put_app("s", defn, "user")
    wid = w.desk.open("s")
    w.desk.resize(wid, 40, 10)
    inst = w.desk._wins[wid].inst
    assert inst.state["seen"] == "0x0"                           # the first open had no size
    w.desk.scrub(lambda v: True)                                 # everything is forgotten: the state starts again, with the size known
    assert inst.state["seen"] == "40x10" and inst.state["n"] == 1


def test_only_the_newest_of_the_sizes_that_come_while_one_is_applied_counts(world):
    w = world()
    w.ui.put_app("s", sized(), "user")
    wid = w.desk.open("s")
    inst = w.desk._wins[wid].inst
    inst._lock.acquire()                                         # the handler cannot run: the first size waits inside its call
    first = threading.Thread(target=w.desk.resize, args=(wid, 50, 10))
    first.start()
    try:
        deadline = time.time() + 5
        while not w.desk._wins[wid].sizing and time.time() < deadline:
            time.sleep(0.01)
        for size in ((51, 10), (52, 10), (53, 10)):
            w.desk.resize(wid, *size)                            # returns at once: it only keeps the size
    finally:
        inst._lock.release()
    first.join(5)
    assert not first.is_alive()
    assert text(w, wid) == "53x10 2"                             # the first size and the newest: the two between were never applied
    assert not w.desk._wins[wid].sizing and w.desk._wins[wid].want is None


def test_resized_may_do_what_tick_does_and_no_more():
    ok = sized()
    ok["on"]["resized"]["do"].append({"run": "wc {w}", "into": "note"})
    ok["state"]["note"] = ""
    assert A.trial(ok) == []
    for step, said in (({"run": "ls"}, "run without into"), ({"open": "calc"}, "open"), ({"close": True}, "close")):
        bad = sized()
        bad["on"]["resized"]["do"].append(step)
        with pytest.raises(A.AppError, match=f"{said}.*is not allowed in a clock handler"):
            A.validate_app(bad)
    for args in ([], ["a"], ["a", "b", "c"]):
        bad = sized()
        bad["on"]["resized"]["args"] = args
        with pytest.raises(A.AppError, match="resized two"):
            A.validate_app(bad)


def test_the_trial_tells_the_app_two_sizes_and_reports_what_fails_for_one():
    assert A.trial(sized()) == []
    bad = sized()
    bad["on"]["resized"]["do"][0]["set"]["n"] = "=n + 1 // (h - 3)"          # fails at the smallest window, not at a wide one
    problems = A.trial(bad)
    assert problems and problems[0].startswith("with sample data: sized small")


def test_the_word_size_of_a_test_spec_sends_a_size_to_the_open_window():
    run = S.run_tests
    assert run(sized(), "{size 60x20} | 60x20 1\n{size 60x20} {size 60x20} | 60x20 1\n{size 60x20} {size 61x20} | 61x20 2\ntick | 0x0 0") == (4, [])
    count, problems = run(sized(), "{size 60} | 0x0 0\n{size 0x5} | 0x0 0\n{size 60x20} | 0x0 0")
    assert count == 3 and "is {size COLSxROWS}" in problems[0] and "is {size COLSxROWS}" in problems[1] and "expected" in problems[2]
