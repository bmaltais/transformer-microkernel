"""Who may read a window (#80, review): `Cockpit._see` is empty unless the typed words name the app, a kernel line the user typed runs, or the turn made the app."""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import tiny
from test_see_window import PAD, WORDS, given, pad_world, world  # noqa: F401

from tmk import cockpit as C
from tmk import reflex as R
from tmk.brains import Attachment
from tmk.security import Trust

CAT = "cat /sys/ui/pad/screen"


def test_a_line_with_only_an_attachment_sees_no_window(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", [reply({"kind": "run", "cmd": CAT})]))
    got = given(w, lambda: w.ck.submit("", [Attachment("a.txt", "text/plain", b"hi")]))
    assert got == [None]


def test_a_reflex_replays_with_no_window_unless_the_words_name_the_app(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    w.ck.reflexes = rx = R.Reflexes(w.state, bytes(range(32)))
    for line in ("how are we doing", "how is the pad doing"):
        for _ in range(3):
            rx.observe(line, [CAT], "/", w.rt.reflex_commands())
        assert rx.lookup(line, "/", w.rt.reflex_commands(), reinforce=False)
    assert given(w, lambda: w.ck.submit("how are we doing")) == [None]
    assert WORDS in given(w, lambda: w.ck.submit("how is the pad doing"))[0]


def test_a_kernel_line_the_user_typed_reads_every_open_window_and_a_click_reads_none(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    got = given(w, lambda: w.ck.submit(CAT))
    assert got and WORDS in got[0]
    assert given(w, lambda: w.ck.app_event("run", CAT, Trust.LOCAL, "pad")) == [None]
    assert w.ck._see == frozenset()      # and nothing stays after the line


def test_a_refused_set_on_an_app_the_user_did_not_name_does_not_open_its_window(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", [reply({"kind": "app", "name": "pad", "set": {"window.w": "wide"}}), reply({"kind": "run", "cmd": CAT})]))
    got = given(w, lambda: w.ck.submit("do something else"))      # the brain is told of the refusal and answers again with a read
    assert len(w.ck.router.brains[0].calls) == 2 and got == [None]


def test_an_app_the_turn_made_is_seen_and_one_it_changed_after_the_user_named_it_stays_seen(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", [reply({"kind": "app", "name": "mine", "def": tiny("Mine")}, {"kind": "run", "cmd": "cat /sys/ui/mine/layout"}),
                                         reply({"kind": "app", "name": "pad", "set": {"title": "Pad2"}}, {"kind": "run", "cmd": CAT})]))
    seen = []
    w.rt.on_run = lambda cmd: seen.append(w.read(cmd.split()[-1]))
    w.ck.submit("make mine")
    assert seen and seen[-1] is not None
    w.ck.submit("change the pad title")
    assert WORDS in seen[-1]


def test_an_apps_own_quiet_read_on_the_thread_of_a_turn_sees_no_window(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    w.rt.run_apart = lambda line, limit=0, stage="tc": {"ok": True, "text": w.read() or "", "error": ""}
    w.ck._turn_thread, w.ck._see = threading.get_ident(), frozenset({"pad"})      # as inside a turn that was told of the pad
    try:
        quiet = w.ck.peek(CAT, Trust.LOCAL)
        assert WORDS not in (quiet.text or "") and w.ck._see == frozenset({"pad"})      # the turn's own reading is back after it
    finally:
        w.ck._turn_thread = None


def test_a_window_that_turns_web_after_the_judgement_lowers_the_result_and_labels_what_the_line_wrote(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", [reply({"kind": "run", "cmd": "cat /sys/ui/pad/screen > /copy.txt"})]))
    real, web = w.desk.seen, []

    def seen(name, wait=0.0):
        report, frame, trust = real(name, wait)
        return report, frame, Trust.WEB if web else trust
    w.desk.seen = seen
    assert w.ck.gate.read_trust(w.ck.gate.judge(C.Action("run", {"cmd": CAT}), Trust.KEYBOARD, "/", w.rt.tools(), w.rt.writers()).fx) >= Trust.LOCAL

    def line(cmd):
        w.rt.watch.write("/copy.txt")      # the redirect opens its file first
        web.append(1)      # the pad turns web before the line reads it
        w.read()
    w.rt.on_run = line
    assert w.ck.submit("look at the pad")["ok"]
    assert w.ck._ran_low == Trust.WEB and w.ck.gate.labels.of("/copy.txt") == Trust.WEB


def test_a_whole_def_of_an_app_that_was_there_and_that_the_user_did_not_name_does_not_open_its_window(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", [reply({"kind": "app", "name": "pad", "def": {**PAD, "title": "Pad2"}}, {"kind": "run", "cmd": CAT})]))
    assert given(w, lambda: w.ck.submit("make me something nice")) == [None] and w.ui.apps()["pad"].definition["title"] == "Pad2"
