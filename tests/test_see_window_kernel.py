"""The files of /sys/ui on the real kernel (#80): `cat`, `grep`, `ls`, a name that is not there, a write that is refused, and what the saved files hold of them.
One Runtime in a scratch state dir, a fixed report and frame in place of a desktop."""
import os
import pathlib
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_desktop import tiny

from tmk import cockpit as C
from tmk import uifiles
from tmk.runtime import Runtime
from tmk.security import Trust

TEXT = "drawn-text-of-the-window"
FRAME = {"blocks": [{"id": 0, "type": "text", "text": TEXT}, {"id": 1, "type": "button", "label": "Go"}], "error": None}
REPORT = {"cols": 40, "rows": 10, "need": 3, "rev": 1, "blocks": [{"id": 0, "type": "text", "x": 0, "y": 0, "w": 40, "h": 1, "cut": 0, "out": 0},
                                                              {"id": 1, "type": "button", "x": 0, "y": 1, "w": 40, "h": 3, "cut": 0, "out": 0}]}
SEEN = {"pad"}


def mounted(rt):
    rt.mount("/sys/ui", lambda vfs: uifiles.mount(vfs, lambda: frozenset(SEEN), lambda name: (REPORT, FRAME, Trust.KEYBOARD) if name == "pad" else (None, None, None), lambda low, name: None, frozenset, lambda name: ("", None), None, {}, lambda: True))
    return rt


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    return str(tmp_path_factory.mktemp("seekernel"))


@pytest.fixture(scope="module")
def rt(state):
    r = mounted(Runtime(state))
    yield r
    r.close()


def read(rt, line):
    res = rt.run(line)
    assert not res["aborted"], res
    return res["text"]


def saved(state):
    """Every byte the saved files of the state dir hold, for a search."""
    out = b""
    for root, _, files in os.walk(state):
        for f in files:
            if f.endswith(".tmk"):
                out += pathlib.Path(root, f).read_bytes()
    return out


def test_ls_cat_and_grep_read_the_window_and_a_name_that_is_not_there_is_not(rt):
    assert read(rt, "ls /sys/ui").split() == ["pad/"] and read(rt, "ls /sys/ui/pad").split() == ["layout", "screen", "definition", "screen.0", "screen.1"]      # the first look of all
    assert "40x10 characters; the view needs 3 rows: it fits" in read(rt, "cat /sys/ui/pad/layout")
    assert TEXT in read(rt, "cat /sys/ui/pad/screen") and read(rt, "cat /sys/ui/pad/screen.1").strip().endswith("[Go]")
    assert "view.1 button at 0,1 40x3" in read(rt, "grep button /sys/ui/pad/layout") and TEXT not in read(rt, "grep button /sys/ui/pad/layout")
    gone = read(rt, "cat /sys/ui/other/layout")
    assert "40x10" not in gone and TEXT not in gone and "pad" not in gone


def test_a_write_to_a_window_file_is_refused(rt):
    for line in ("echo x > /sys/ui/pad/layout", "echo x > /sys/ui/pad/new", "rm /sys/ui/pad/layout", "mv /sys/ui/pad/layout /sys/ui/pad/other"):
        read(rt, line)
        assert "40x10 characters" in read(rt, "cat /sys/ui/pad/layout") and "new" not in read(rt, "ls /sys/ui/pad").split(), line


def test_the_saved_files_hold_nothing_of_the_windows_also_after_a_restart_and_after_a_new_engine(rt, state):
    read(rt, "echo note > /note.txt")
    rt._sync()
    for needle in (b"/sys/ui", TEXT.encode(), b"it fits"):
        assert needle not in saved(state), needle
    assert b"note" in saved(state) or os.path.getsize(os.path.join(state, "user-fs.tmk")) > 0
    built = rt.build("seeker", "int seeker() { return 0; }", "seeker")      # a new engine: the window files are grafted again
    assert built["ok"], built
    assert TEXT in read(rt, "cat /sys/ui/pad/screen")
    rt._sync()
    assert TEXT.encode() not in saved(state) and b"/sys/ui" not in saved(state)
    rt.close()
    again = mounted(Runtime(state))      # a restart: the files are grafted by the new session, never read from the saved ones
    try:
        assert TEXT in read(again, "cat /sys/ui/pad/screen") and "note" in read(again, "cat /note.txt")
        again._sync()
        assert TEXT.encode() not in saved(state)
    finally:
        again.close()


@pytest.mark.parametrize("setup", ["echo mine > /sys", "mkdir /sys; mkdir /sys/ui; echo mine > /sys/ui/note"])
def test_a_file_of_the_user_where_the_mount_goes_is_a_start_note_and_nothing_of_theirs_is_moved_or_lost(tmp_path, setup):
    first = Runtime(str(tmp_path))
    for line in setup.split("; "):
        read(first, line)
    first._sync()
    first.close()
    again = mounted(Runtime(str(tmp_path)))      # no exception
    try:
        assert any("/sys/ui" in n for n in again.notes) and "mine" in read(again, "cat /sys" if setup.endswith("/sys") else "cat /sys/ui/note")
        notes = len(again.notes)
        assert again.build("seeker", "int seeker() { return 0; }", "seeker")["ok"]      # a new engine goes on in the same way
        assert len(again.notes) == notes and "mine" in read(again, "cat /sys" if setup.endswith("/sys") else "cat /sys/ui/note")
    finally:
        again.close()


def test_a_folder_the_user_made_empty_where_the_mount_goes_is_not_the_folder_the_session_starts_in(tmp_path):
    first = Runtime(str(tmp_path))
    for line in ("mkdir /sys", "mkdir /sys/ui", "cd /sys/ui"):
        read(first, line)
    first._sync()
    first.close()
    again = mounted(Runtime(str(tmp_path)))
    try:
        assert read(again, "pwd").strip() == "/" and read(again, "ls /sys/ui").split() == ["pad/"] and again.cwd() == "/"
    finally:
        again.close()


def test_a_line_that_changes_files_does_not_read_the_open_web_window_and_a_line_that_reads_it_labels_what_it_writes(tmp_path):
    ck = C.open_cockpit(types.SimpleNamespace(state_dir=str(tmp_path / "s"), brains=None, net=False, net_allow=[]))
    try:
        ck.desktop.put_app("weather", tiny("Weather"), "brain:x", True)      # made from web text
        ck.desktop.open("weather")
        assert ck.submit("echo two > /two.txt")["ok"] and ck.submit("mkdir /proj")["ok"]      # the scan of the folders asks the size of every file
        assert ck.gate.labels.of("/two.txt") >= Trust.LOCAL and ck.gate.labels.of("/proj") >= Trust.LOCAL and ck._turn_low == Trust.KEYBOARD
        assert ck.submit("cat /sys/ui/weather/layout > /copy.txt")["ok"]
        assert ck.gate.labels.of("/copy.txt") == Trust.WEB
    finally:
        ck.close()
