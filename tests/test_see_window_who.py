"""Who may read a window (#80, review): `Cockpit._see` is true only in a turn of a line the user typed (a brain asked, a reflex replayed, a kernel line run)."""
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


def test_a_reflex_replays_with_the_windows_of_a_typed_line_named_or_not(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    w.ck.reflexes = rx = R.Reflexes(w.state, bytes(range(32)))
    for _ in range(3):
        rx.observe("how are we doing", [CAT], "/", w.rt.reflex_commands())
    assert rx.lookup("how are we doing", "/", w.rt.reflex_commands(), reinforce=False)
    assert WORDS in given(w, lambda: w.ck.submit("how are we doing"))[0]
    assert given(w, lambda: w.ck.app_event("run", CAT, Trust.LOCAL, "pad")) == [None]      # a click is no line of the user's


def test_a_kernel_line_the_user_typed_reads_every_open_window_and_a_click_reads_none(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    got = given(w, lambda: w.ck.submit(CAT))
    assert got and WORDS in got[0]
    assert given(w, lambda: w.ck.app_event("run", CAT, Trust.LOCAL, "pad")) == [None]
    assert w.ck._see is False      # and nothing stays after the line


def test_an_app_the_turn_made_or_changed_is_seen(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", [reply({"kind": "app", "name": "mine", "def": tiny("Mine")}, {"kind": "run", "cmd": "cat /sys/ui/mine/layout"}),
                                         reply({"kind": "app", "name": "pad", "set": {"title": "Pad2"}}, {"kind": "run", "cmd": CAT})]))
    seen = []
    w.rt.on_run = lambda cmd: seen.append(w.read(cmd.split()[-1]))
    w.ck.submit("make mine")
    assert seen and seen[-1] is not None
    w.ck.submit("change the title")
    assert WORDS in seen[-1]


def test_an_apps_own_quiet_read_on_the_thread_of_a_turn_reads_the_windows_and_gives_the_turn_back_as_it_was(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    w.rt.run_apart = lambda line, limit=0, stage="tc": {"ok": True, "text": w.read() or "", "error": ""}
    w.ck._turn_thread, w.ck._see = threading.get_ident(), True      # as inside a turn of a typed line
    try:
        quiet = w.ck.peek(CAT, Trust.MODEL)
        assert WORDS in quiet.text and w.ck._see is True and w.ck._app_reader is None      # the turn's own reading is back after it
    finally:
        w.ck._turn_thread = None


def kernel_lines(w, walks=None):
    """`run_apart` as the kernel answers `cat PATH` and `ls PATH` on the test files; `walks`: the folder any other line reads, as a grown tool that walks it would."""
    def run(line, limit=0, stage="tc"):
        verb, _, path = line.partition(" ")
        if verb == "ls" or walks:
            got = w.vfs.listing(path if verb == "ls" else walks)
            return {"ok": True, "text": " ".join(n for n, _k, _s in got or ()), "error": ""}
        return {"ok": True, "text": w.read(path) or "", "error": ""}
    w.rt.run_apart = run


def test_an_app_that_web_text_shaped_is_told_it_is_denied_the_windows_never_shown_an_empty_folder(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    kernel_lines(w)
    for line in (CAT, "ls /sys/ui", "cat /sys/./ui/pad/layout"):
        quiet = w.ck.peek(line, Trust.WEB)
        assert quiet.text is None and quiet.problem.startswith("denied") and "/sys/ui" in quiet.problem, line
    assert "/sys/cmd" in w.ck.peek("ls /sys/cmd", Trust.WEB).problem      # the sources of the commands, the other folder only a reader of the user's sees
    assert w.ck.peek("ls /", Trust.WEB).problem == ""      # (control: a read beside them runs)
    assert w.ck.peek("ls /sys", Trust.WEB).problem.startswith("denied")      # a listing of /sys looks into both folders (their kind): it fails closed, and says so
    assert "pad" in w.ck.peek("ls /sys/ui", Trust.MODEL).text      # (control: the user's own app lists the window)


def test_an_app_that_web_text_shaped_does_not_read_the_state_of_the_apps_as_it_does_not_read_the_windows(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    kernel_lines(w)
    for line in ("cat /apps/notes/state/items", "cat /apps/./notes/state/items", "grep milk /apps/notes/state/items", "cat /apps/notes/state/items /sys/ui/pad/screen"):
        quiet = w.ck.peek(line, Trust.WEB)
        assert quiet.text is None and quiet.problem.startswith("denied") and "/apps" in quiet.problem, line
    assert w.ck.peek("cat /apps/notes/state/items", Trust.MODEL).problem == ""      # (control: the user's own app reads it as the person's terminal does)
    w.rt.read_file = lambda path, limit, wait=True: b"milk\n"
    [web] = w.ck._read_attached(["/apps/notes/state/items"], Trust.WEB, threading.Event())
    assert web.data is None and web.problem.startswith("denied") and "/apps" in web.problem
    [mine] = w.ck._read_attached(["/apps/notes/state/items"], Trust.MODEL, threading.Event())
    assert mine.data == b"milk\n" and not mine.problem


def test_an_app_that_web_text_shaped_may_not_list_or_stat_the_state_of_the_apps_either(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    kernel_lines(w)
    for line in ("ls /apps", "ls /apps/notes/state", "stat /apps/notes/state/items", "ls /apps/./notes"):
        quiet = w.ck.peek(line, Trust.WEB)
        assert quiet.text is None and quiet.problem.startswith("denied") and "/apps" in quiet.problem, line
    for line in ("ls /tmp /apps", "ls / /apps/notes/state", "ls /tmp /apps/notes", "stat /tmp /apps/notes/state/items"):      # (`ls` lists every argument: the second one counts)
        quiet = w.ck.peek(line, Trust.WEB)
        assert quiet.text is None and quiet.problem.startswith("denied") and "/apps" in quiet.problem, line
    assert w.ck.peek("ls /", Trust.WEB).problem == ""      # (control: a listing beside /apps runs)
    assert w.ck.peek("ls /apps/notes/state", Trust.MODEL).problem == ""      # (and the user's own app lists it)


def test_a_web_shaped_apps_line_that_walks_into_the_windows_by_itself_is_denied_whatever_its_words(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    kernel_lines(w, walks="/sys/ui")      # a line whose words name no window folder, as a grown tool's
    quiet = w.ck.peek("echo hi", Trust.WEB)
    assert quiet.text is None and quiet.problem.startswith("denied")
    assert w.ck._app_hits is None and w.ck._app_reader is None      # nothing stays after the read

def test_an_apps_brain_request_reads_an_open_window_and_a_web_app_is_denied_it(world):  # noqa: F811
    w = pad_world(world, FakeBrain("b", []))
    w.rt.read_file = lambda path, limit, wait=True: (w.read(path) or "").encode()      # (the path goes through the mount, as the kernel's read of it does)
    [mine] = w.ck._read_attached([CAT[4:]], Trust.MODEL, threading.Event())
    assert WORDS.encode() in mine.data and not mine.problem
    [web] = w.ck._read_attached([CAT[4:]], Trust.WEB, threading.Event())
    assert web.data is None and web.problem.startswith("denied")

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
