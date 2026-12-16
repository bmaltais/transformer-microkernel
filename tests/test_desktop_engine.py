"""A quiet line of an app against the real engine: the text of `wc` reaches the app's state, and the session is as it was (one engine, a few seconds)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakeRouter, reply, run
from test_desktop import Clock, Sources
from test_gate import more

from tmk import cockpit as C
from tmk import desktop as D
from tmk import uifiles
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


def test_a_quiet_wc_result_reaches_the_state_of_an_app_and_leaves_the_session_alone(tmp_path):
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([]), DirStore(tmp_path / "docs"))
    try:
        rt.put_files({"/f": b"one two three\nfour\n"})
        clock = Clock()
        desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=clock, thread=False)
        ck.desktop = desk
        desk.ui.put_app("w", {"title": "W", "state": {"out": "", "seen": ""}, "tick": 500,
                              "on": {"start": {"do": [{"run": "wc /f", "into": "out"}]}, "tick": {"do": []}, "ready": {"args": ["v"], "do": [{"set": {"seen": "=v"}}]}},
                              "view": [{"type": "text", "text": "=out"}, {"type": "text", "text": "=seen"}]}, "user")
        before = (rt.stats()["context_tokens"], list(ck.events()), rt.cwd())
        wid = desk.open("w")
        frame = next(w for w in desk.snapshot()["windows"] if w["win"] == wid)["frame"]
        assert frame["blocks"][0]["text"].split()[:3] == ["2", "4", "19"] and "/f" in frame["blocks"][0]["text"] and frame["blocks"][1]["text"] == "out"
        assert (rt.stats()["context_tokens"], list(ck.events()), rt.cwd()) == before            # undone: no token stays, no line in the history
        q = ck.peek("cat /f > /g", Trust.LOCAL)
        assert q.text is None and "an app's line only reads" in q.problem and "/g" not in rt.paths("/")
        too_big = ck.peek("wc /f", Trust.LOCAL)
        assert too_big.text is not None and too_big.trust == Trust.LOCAL
    finally:
        ck.close()


def test_a_use_reads_quietly_in_the_real_engine_and_names_the_line_that_would_remove_the_file(tmp_path):
    from tmk import appspec
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([]), DirStore(tmp_path / "docs"))
    try:
        rt.put_files({"/f": b"one two\n"})
        desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        ck.desktop = desk
        desk.ui.put_app("w", {"title": "W", "state": {"out": ""}, "on": {"look": {"do": [{"run": "wc /f", "into": "out"}]}, "wipe": {"do": [{"run": "rm /f"}]}},
                              "view": [{"type": "text", "text": "=out"}, {"type": "buttons", "items": [{"label": "Look", "on_click": {"on": "look"}}, {"label": "Wipe", "on_click": {"on": "wipe"}}]}]}, "user")
        desk.open("w")
        with desk.using("w", Trust.MODEL, lambda s: None) as win:
            right, of, wrong = appspec.play_lines(win, ["[Look] | ~ /f", "[Wipe] | ! run rm /f"], win.wait)
        assert (right, of, wrong) == (2, 2, []) and [str(e.text) for e in win.named] == ["rm /f"]      # read for real, the removal only named
        assert rt.read_file("/f", 100) == b"one two\n"
    finally:
        ck.close()


def test_a_use_names_every_visible_line_of_a_handler_and_takes_the_steps_between_them_at_once(tmp_path):
    from tmk import appspec
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([]), DirStore(tmp_path / "docs"))
    try:
        rt.put_files({"/f": b"one\n"})
        rt.put_files({"/g": b"two\n"})
        desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        ck.desktop = desk
        desk.ui.put_app("w", {"title": "W", "state": {"note": "", "out": ""}, "on": {"wipe": {"do": [{"run": "rm /f"}, {"set": {"note": "wiped"}}, {"run": "ls /", "into": "out"}, {"run": "rm /g"}]}},
                              "view": [{"type": "text", "text": "=note"}, {"type": "buttons", "items": [{"label": "Wipe", "on_click": {"on": "wipe"}}]}]}, "user")
        desk.open("w")
        with desk.using("w", Trust.MODEL, lambda s: None) as win:
            right, of, wrong = appspec.play_lines(win, ["[Wipe] | ~ wiped"], win.wait)
        assert (right, of, wrong) == (1, 1, []) and [str(e.text) for e in win.named] == ["rm /f", "rm /g"]      # a line that is not run has nothing to wait for
        assert rt.read_file("/f", 100) == b"one\n" and rt.read_file("/g", 100) == b"two\n"
    finally:
        ck.close()


def test_a_source_and_a_definition_of_10_kb_reach_a_brain_whole_in_the_real_engine(tmp_path):
    src = 'int big() { puts("loud"); return 0; }\n/* ' + "z" * 10000 + " */"
    brain = FakeBrain("b", [more(run("cat /sys/cmd/big"), run("cat /sys/ui/w/definition")), reply(say="ok")])
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([brain]), DirStore(tmp_path / "docs"))
    try:
        ck.desktop = desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        rt.mount("/sys/cmd", lambda vfs: uifiles.sources(vfs, ck._command_sources))
        rt.mount("/sys/ui", lambda vfs: uifiles.mount(vfs, ck._seeing, lambda name: ck.desktop.seen(name), ck._window_note, lambda: ck._seeing(True), ck._definition, None, {}, lambda: True))
        ck.gate.windows = ck._window_trust
        assert rt.build("big", src, "big")["ok"]
        desk.ui.put_app("w", {"title": "W", "state": {"s": "y" * 10000}, "view": [{"type": "text", "text": "hi"}]}, "user")
        assert ck.submit("make big and w quieter")["ok"]
        seen = brain.calls[1][1]
        assert src in seen and "y" * 10000 in seen and "more characters]" not in seen
    finally:
        ck.close()


def test_the_users_line_that_names_no_app_uses_and_reads_the_open_window_in_the_real_engine(tmp_path):
    """What happened with the real Claude: one app window open, a line that does not name it. A brain answers with a `use` and a read of /sys/ui (the engine's own
    file calls, through the mount), then removes a grown command nobody named: nothing is refused, and `:undo` takes the removal back."""
    brain = FakeBrain("b", [reply({"kind": "use", "name": "w", "do": ["[Look] | ~ /f"]}, run("cat /sys/ui/w/screen"), {"kind": "remove_tool", "name": "old"}), reply(say="ok")])
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([brain]), DirStore(tmp_path / "docs"))
    try:
        rt.put_files({"/f": b"one two\n"})
        ck.desktop = desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        rt.mount("/sys/ui", lambda vfs: uifiles.mount(vfs, ck._seeing, lambda name: ck.desktop.seen(name), ck._window_note, lambda: ck._seeing(True), ck._definition, None, {}, lambda: True))
        ck.gate.windows = ck._window_trust
        assert rt.build("old", 'int old() { puts("x"); return 0; }', "old")["ok"]
        desk.ui.put_app("w", {"title": "W", "state": {"out": ""}, "on": {"look": {"do": [{"run": "wc /f", "into": "out"}]}},
                              "view": [{"type": "text", "text": "=out"}, {"type": "button", "label": "Look", "on_click": {"on": "look"}}]}, "user")
        desk.open("w")
        assert ck.submit("test the app by using each buttons to make sure it display properly at different size")["ok"]
        out = "\n".join(e.get("text", "") for e in ck.events() if e["type"] in ("output", "error"))
        assert "use w: 1 of 1 as expected" in out and "[Look]" in out and "removed old" in out and ":undo takes it back" in out and "old" not in rt.tools()
        assert ck.submit(":undo")["ok"] and "old" in rt.tools()
    finally:
        ck.close()


def test_an_undo_of_a_group_that_removed_a_name_and_renamed_another_to_it_names_the_apps_that_run_it_and_leaves_them_as_they_are(tmp_path):
    """remove old, rename new1 to old: an app that ran new1 follows to old, and one that ran old now runs the other's code. `:undo` cannot tell them apart, so it moves none and says which."""
    brain = FakeBrain("b", [reply({"kind": "remove_tool", "name": "old"}, {"kind": "rename_tool", "name": "new1", "to": "old"}), reply(say="ok")])
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([brain]), DirStore(tmp_path / "docs"))
    try:
        ck.desktop = desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        for name in ("old", "new1"):
            assert rt.build(name, f'int {name}() {{ puts("{name}"); return 0; }}', name)["ok"]
        for app, cmd in (("ranold", "old"), ("rannew", "new1")):
            desk.ui.put_app(app, {"title": app, "on": {"go": {"do": [{"run": cmd}]}}, "view": [{"type": "button", "label": "Go", "on_click": {"on": "go"}}]}, "user")
        runs = lambda app: desk.ui.apps()[app].definition["on"]["go"]["do"][0]["run"]
        assert ck.submit("clean up the commands")["ok"] and (runs("ranold"), runs("rannew")) == ("old", "old")      # new1 was followed to old
        assert ck.submit(":undo")["ok"] and (runs("ranold"), runs("rannew")) == ("old", "new1")      # the newest change first: the apps that followed (#85)
        assert ck.submit(":undo")["ok"] and {"old", "new1"} <= set(rt.tools())
        out = "\n".join(e.get("text", "") for e in ck.events() if e["type"] == "output")
        assert (runs("ranold"), runs("rannew")) == ("old", "new1")      # the follow was taken back first (#85)
        assert "ranold. old is back as it was" in out and "rannew, ranold" not in out.split("renamed new1 to old")[-1]
    finally:
        ck.close()


def test_a_brain_reads_the_source_of_a_command_the_line_does_not_name_before_it_changes_it_and_one_that_web_text_shaped_is_not_shown(tmp_path):
    new = 'int old() { puts("quieter"); return 0; }'
    brain = FakeBrain("b", [more(run("cat /sys/cmd/old"), run("cat /sys/cmd/webby")), reply({"kind": "build", "name": "old", "source": new, "usage": "old"}), reply(say="ok")])
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([brain]), DirStore(tmp_path / "docs"))
    try:
        rt.mount("/sys/cmd", lambda vfs: uifiles.sources(vfs, ck._command_sources))
        assert rt.build("old", 'int old() { puts("loud"); return 0; }', "old")["ok"] and rt.build("webby", 'int webby() { puts("page"); return 0; }', "webby", tag={"web": True})["ok"]
        assert ck._command_sources() == {}      # outside a turn of a typed line nothing is shown
        assert ck.submit("make it quieter")["ok"]
        asked = brain.calls[1][1]
        assert 'puts("loud")' in asked and "webby was shaped by web text: its source is not shown here" in asked and 'puts("page")' not in asked
        assert any(e["name"] == "old" and e["source"] == new for e in rt.tool_entries())      # changed from what it read, with the line naming no command
    finally:
        ck.close()


FILES_DELETE = {"title": "Files", "state": {"clist": "", "note": ""}, "face": "<p>files",
                "on": {"del": {"args": ["path", "where"], "do": [{"run": "rm {path}", "failed": {"on": "bad", "with": ["=path"]}}, {"set": {"note": "='Deleted ' + path"}}, {"run": "ls {where}", "into": "clist"}]},
                       "bad": {"args": ["why", "path"], "do": [{"set": {"note": "='Not deleted: ' + path + ': ' + why"}}]}}}


def _wait(cond, seconds=10):
    import time
    end = time.time() + seconds
    while not cond() and time.time() < end:
        time.sleep(0.02)
    return cond()


def test_a_delete_click_in_files_removes_the_file_at_once_with_no_brain_and_the_listing_read_after_it_is_fresh(tmp_path):
    """The owner's Files app (2026-12-15): Delete is `run rm {path}` and then a quiet `ls` of the folder. The user's own click runs the line itself (no brain
    turn, no question), and the `ls` that follows it in the same handler waits for it, so the folder the app shows no longer holds the file."""
    brain = FakeBrain("b", [])
    rt = Runtime(str(tmp_path / "state"))
    ck = C.Cockpit(rt, FakeRouter([brain]), DirStore(tmp_path / "docs"))
    try:
        rt.run("mkdir /notes")
        rt.put_files({"/notes/a.txt": b"one\n"})
        rt.put_files({"/notes/b.txt": b"two\n"})
        desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
        ck.desktop = desk
        desk.ui.put_app("files", FILES_DELETE, "brain:claude")      # made by a brain on a typed line, as the owner's was
        wid = desk.open("files")
        state = lambda: desk._wins[wid].inst.shown()[0]["face"]["state"]
        desk.call(wid, "del", {"path": "/notes/a.txt", "where": "/notes"}, desk._wins[wid].inst.shown()[0]["face"]["epoch"])
        assert _wait(lambda: state()["clist"] and not ck.telemetry()["busy"]), state()
        assert not any(p.endswith("a.txt") for p in rt.paths("/notes/")) and any(p.endswith("b.txt") for p in rt.paths("/notes/"))      # the file is gone
        assert state()["clist"].split() == ["b.txt"] and state()["note"] == "Deleted /notes/a.txt"      # and the folder the app read after it says so
        kinds = [e["type"] for e in ck.events()]
        assert brain.calls == [] and "ask" not in kinds and "error" not in kinds      # no brain turn, no question, no refusal
        assert [e["text"] for e in ck.events() if e["type"] == "input"] == ["[ui] rm /notes/a.txt"]
    finally:
        ck.close()


def _files(tmp_path, app=FILES_DELETE, **limits):
    """(the cockpit, the desktop, the Files window, what the page was sent for it): two files in /notes. `limits`: the Runtime's."""
    rt = Runtime(str(tmp_path / "state"), **limits)
    ck = C.Cockpit(rt, FakeRouter([FakeBrain("b", [])]), DirStore(tmp_path / "docs"))
    rt.run("mkdir /notes")
    rt.put_files({"/notes/a.txt": b"one\n"})
    rt.put_files({"/notes/b.txt": b"two\n"})
    desk = D.Desktop(ck, UILayer(rt.state, H), StyleLayer(rt.state, H), ComponentLayer(rt.state, H), Sources(), monotonic=Clock(), thread=False)
    ck.desktop = desk
    desk.ui.put_app("files", app, "brain:claude")
    wid, sent = desk.open("files"), []
    desk.subscribe(lambda m: sent.append(m["frame"]["face"]["state"]) if m.get("type") == "frame" and m.get("win") == wid else None)
    return ck, desk, wid, sent


def _click_del(desk, wid, path="/notes/a.txt", name="del"):
    desk.call(wid, name, {"path": path, "where": "/notes"}, desk._wins[wid].inst.shown()[0]["face"]["epoch"])


def test_the_frame_the_page_is_sent_after_a_delete_click_has_the_listing_read_after_the_line(tmp_path):
    """The page draws only the frames it is sent (`Desktop._send`): the last one of the click must hold the folder as it is after `rm`, and no frame may say "Deleted" before the
    line has run (owner's Files app, 2026-12-15: a real click left the file in the list, and the note said Deleted at once)."""
    ck, desk, wid, sent = _files(tmp_path)
    try:
        _click_del(desk, wid)
        assert _wait(lambda: sent and sent[-1]["clist"].split() == ["b.txt"] and sent[-1]["note"] == "Deleted /notes/a.txt"), sent
        assert not any(s["note"] == "Deleted /notes/a.txt" and "a.txt" in s["clist"] for s in sent)      # never "Deleted" beside a list that still has it
        assert not any(p.endswith("a.txt") for p in ck.runtime.paths("/notes/"))
    finally:
        ck.close()


def test_a_line_that_does_not_run_gives_the_rest_of_the_handler_up_and_tells_its_failed_handler_why(tmp_path):
    """Like a shell's `&&`: an unknown command, a line refused because a turn is on, each skip the note and the listing, and `failed` hears the reason."""
    app = {**FILES_DELETE, "on": {**FILES_DELETE["on"], "trash": {"args": ["path", "where"], "do": [{"run": "nosuchcmd {path}", "failed": {"on": "bad", "with": ["=path"]}}, {"set": {"note": "deleted"}}]}}}
    ck, desk, wid, sent = _files(tmp_path, app)
    try:
        _click_del(desk, wid, name="trash")
        assert _wait(lambda: sent and sent[-1]["note"].startswith("Not deleted: /notes/a.txt: ")), sent
        assert "unknown command: nosuchcmd" in sent[-1]["note"] and not any(s["note"] == "deleted" for s in sent) and sent[-1]["clist"] == ""
        ck._turn_lock.acquire()      # a turn is on: the line is refused, and nothing after it is made
        try:
            _click_del(desk, wid)
            assert _wait(lambda: sent[-1]["note"].startswith("Not deleted: /notes/a.txt: busy")), sent
        finally:
            ck._turn_lock.release()
        assert any(p.endswith("a.txt") for p in ck.runtime.paths("/notes/")) and sent[-1]["clist"] == ""
    finally:
        ck.close()


def test_a_delete_of_a_file_that_is_not_there_gives_the_rest_of_the_handler_up_and_failed_hears_the_kernels_own_words(tmp_path):
    """The kernel's `rm` of a missing file gives 1: the steps behind it never say "Deleted", and `failed` hears what the kernel printed (the exit status travels in `done`)."""
    ck, desk, wid, sent = _files(tmp_path)
    try:
        _click_del(desk, wid, path="/notes/gone.txt")
        assert _wait(lambda: sent and sent[-1]["note"].startswith("Not deleted: /notes/gone.txt: ")), sent
        assert sent[-1]["note"] == "Not deleted: /notes/gone.txt: rm: /notes/gone.txt: no such file" and not any(s["note"].startswith("Deleted") for s in sent) and sent[-1]["clist"] == ""
        assert [p for p in ck.runtime.paths("/notes/") if p.endswith(".txt")] == ["/notes/a.txt", "/notes/b.txt"]
    finally:
        ck.close()


def test_failed_hears_the_last_line_of_what_the_kernel_printed_and_at_most_200_characters(tmp_path):
    """The kernel prints its error last: a line that printed a lot before it failing gives that line, not the whole output."""
    app = {**FILES_DELETE, "on": {**FILES_DELETE["on"], "show": {"args": ["path", "where"], "do": [{"run": "ls {where} && rm /nope", "failed": {"on": "bad", "with": ["=path"]}}, {"set": {"note": "shown"}}]}}}
    ck, desk, wid, sent = _files(tmp_path, app)
    try:
        _click_del(desk, wid, name="show")
        assert _wait(lambda: sent and sent[-1]["note"].startswith("Not deleted: /notes/a.txt: ")), sent
        assert sent[-1]["note"] == "Not deleted: /notes/a.txt: rm: /nope: no such file", sent[-1]["note"]
        _click_del(desk, wid, path="/notes/" + "n" * 300)
        assert _wait(lambda: sent[-1]["note"].startswith("Not deleted: /notes/n")), sent
        assert sent[-1]["note"].startswith("Not deleted: /notes/nnn") and len(sent[-1]["note"].split(": ", 2)[2]) <= 200
    finally:
        ck.close()


def test_a_line_the_runtime_aborts_gives_the_rest_of_the_handler_up_and_failed_hears_the_reason(tmp_path):
    """The owner's Files `cpy` (a copy of a big file hit the turn's token limit and was rolled back): the line gave exit 0 and printed nothing, so the handler said "Copied".
    Now the aborted line fails: 124 and a reason line, `failed` hears it, and the note behind the line is never set."""
    big = "cat " + "/notes/big " * 8 + "> /notes/copy"
    app = {**FILES_DELETE, "on": {**FILES_DELETE["on"], "cpy": {"args": ["path", "where"], "do": [{"run": big, "failed": {"on": "bad", "with": ["=path"]}}, {"set": {"note": "Copied"}}]}}}
    ck, desk, wid, sent = _files(tmp_path, app, turn_max_tokens=60_000)
    try:
        ck.runtime.put_files({"/notes/big": (b"y" * 99 + b"\n") * 100})
        _click_del(desk, wid, name="cpy")
        assert _wait(lambda: sent and sent[-1]["note"].startswith("Not deleted: /notes/a.txt: ")), sent
        assert "was aborted (max_tokens) and its state rolled back" in sent[-1]["note"] and not any(s["note"] == "Copied" for s in sent), sent[-1]["note"]
        assert not any(p.endswith("copy") for p in ck.runtime.paths("/notes/"))      # rolled back
    finally:
        ck.close()
