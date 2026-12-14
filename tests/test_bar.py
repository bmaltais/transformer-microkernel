"""The input bar (tmk/bar.py, layers/input_bar/): the rules that make an offer harmless are pure and tested here with no engine; one engine, shared,
runs the tool's cases and the thread's whole life. The adversarial tool is in test_bar_evil.py, the prompt's side in test_tui_bar.py."""
import glob
import os
import pathlib
import queue
import sys
import tempfile
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk import bar
from tmk import cockpit as C
from tmk.security import Trust

KNOWN = frozenset({"ls", "cat", "rm", "echo", "tas", "persist", "write", "grep", "mkdir", "touch", "wipe_it", "mytool"})
META = frozenset(m.split()[0][1:] for m in C._META) | {"evolve", "compile", "pack"}
HIST = ["ls /home", "cat /home/a", ":stats", ":approve", "rm /x", "echo hi > /f", "show me the weather", "show me the weather", "remember that I like tea",
        "ls /x; rm -rf /notes", "!rm /y", "tas /tmp/t.s", "persist /f", ":forget tea", "my password is hunter2", "ls /\u202etxt", "ls  /home", "a\nb", "ls /last"]


def view(history=HIST, cands=(), usage="", tools=("mytool",)):
    """`tools`: the grown tools that do not write (a tool that writes, like wipe_it, is in KNOWN and not here)."""
    return bar.View(list(history), list(cands), KNOWN, META, C._LOOKS, lambda t: "hunter2" in t, usage, bar.READS | set(tools))


# ---- what a line may be -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line,want", [
    ("ls /home", "command"), ("echo hi", "command"), ("show me the weather", "english"), (":stats", "meta"), (": help", "meta"), (":recall tea", "meta"),
    ("?remember nothing", None), ("!ls /home", "command"),
    # each of these is a rule of decision 5: drop the rule and the line comes through
    (":approve", None), (":trust /x", None), (":forget tea", None), (":remember x", None), (":budget 5", None), (":net-allow x.org", None), (":bar off", None),
    (":frobnicate", None), (":", None),                                                                    # a `:` that is not a harmless look, an unknown one
    ("remember that I like tea", None), ("forget my tea", None),
    ("rm /x", None), ("!rm /y", None), ("ls /x; rm -rf /notes", None), ("cat /a | grep x; rm /b", None),
    ("echo hi > /f", None), ("echo hi >> /f", None), ("tas /tmp/t.s", None), ("persist /f", None), ("write /f 41", None),
    ("my password is hunter2", None),
    ("[Pasted text #1 +12 lines]", None), ("see [Image #2]", None),
    ("curl http://x.org/a -o /notes/today", None), ("curl http://x.org/?q=1", None), ("iwr http://x.org -OutFile /notes/a", None),      # a line that fetches
    ("wipe_it /x", None), ("wipe_it", None), ("mkdir /x", None), ("touch /x", None), ("ls /x; wipe_it", None), ("mytool /x", "command"), ("cat /a | grep x", "command"),
    ("ls /a\u2800\u2800", None), ("ls \u3164\u3164/x", None), ("ls /a\u034f", None), ("ls /\u0430", None), ("ls\u00a0/x", None), ("caf\u00e9 au lait", "english"),   # what clean() allows
    ("ls /\u202etxt", None), ("ls\u200b/x", None), ("ls\x07", None), ("ls  /home", None), (" ls", None), ("ls ", None), ("", None), ("x" * 201, None),
])
def test_what_a_line_may_be(line, want):
    assert bar.kind(line, view()) == want


def test_the_looks_stand_beside_the_table_of_colon_commands():
    """A `:` command that is not in `_LOOKS` is never offered, so a new command stays out until somebody says it only looks."""
    assert C._LOOKS <= META and not C._LOOKS & {"approve", "no", "trust", "forget", "remember", "budget", "net-allow", "net-deny", "undo", "bar", "sleep", "clear"}
    assert all(bar.kind(f":{name}", view()) == "meta" for name in C._LOOKS)
    assert not [n for n in META - C._LOOKS if bar.kind(f":{n}", view())]
    assert "bar" in META and ":bar [on|off]" in C._META and ":bar" in C.HELP


# ---- the facts ----------------------------------------------------------------------------------------------------------------------

def test_facts_hold_only_what_may_be_said_and_what_matters_first():
    f = bar.facts("ls /", view(cands=["/home/", "/hub/"], usage="ls /home: lists a folder")).split("\n")
    assert f[:3] == ["typed ls /", "prev ls /last", "usage ls /home: lists a folder"] and f[3:5] == ["cand /home/", "cand /hub/"]
    past = [x for x in f if x.startswith("past ")]
    assert past[0] == "past command 1 0 0 ls /last" and "past english 2 11 0 show me the weather" in past   # newest first; a line sent twice counts 2
    assert [x.split(" ", 5)[5] for x in past] == ["ls /last", "show me the weather", ":stats", "cat /home/a", "ls /home"]
    for never in ("rm", "tas", "persist", "hunter2", "approve", "forget", "remember", "\u202e", "[Pasted", "a\nb", ">"):
        assert never not in "\n".join(f)


def test_facts_mark_the_lines_that_followed_the_same_previous_line():
    h = ["cd /a", "ls /x", "pwd", "cd /a", "ls /y", "pwd", "ls /z", "cd /a"]
    rows = bar.facts("l", view(h)).split("\n")
    assert "prev cd /a" in rows and "past command 1 3 1 ls /y" in rows and "past command 1 1 0 ls /z" in rows and "past command 1 6 1 ls /x" in rows


def test_facts_are_cut_whole_at_6000_bytes_and_the_cut_is_the_oldest():
    h = [f"echo {i} " + "x" * 150 for i in range(400)]
    f = bar.facts("echo", view(h))
    assert len(f.encode()) <= bar.FACTS_MAX and f.startswith("typed echo\nprev echo 399") and f.endswith("x\n")
    rows = [r for r in f.split("\n") if r.startswith("past")]
    assert 10 < len(rows) < bar.PAST_MAX and rows[0].split()[2:5] == ["1", "0", "0"] and all(len(r) > 150 for r in rows)


def test_facts_are_none_for_a_text_the_tool_must_not_see():
    assert bar.facts("my password is hunter2", view()) is None and bar.facts("", view()) is None and bar.facts("ls\u202e", view()) is None
    assert bar.facts("ls  /", view()) is None and bar.facts("ls ", view()).startswith("typed ls \n")      # a blank at the end is typed: it is kept


# ---- the answer ---------------------------------------------------------------------------------------------------------------------

def test_a_ghost_is_a_line_of_the_history_or_a_candidate_completed_and_nothing_else():
    v = view([*HIST, "ls /h"], cands=["/home/"])
    assert bar.offer("ls /h", "ghost ls /home\n", v).ghost == "ls /home"
    assert bar.offer("cat /ho", "ghost cat /home/\n", v).ghost == "cat /home/"                  # a candidate of the host, put in the last word
    for bad in ("ghost ls /hub",                       # made up
                "ghost ls /home; rm -rf /notes",       # the tail is made up too
                "ghost ls /h", "ghost ls", "ghost cat /home/a"):       # not longer than the text, not an extension of it
        assert bar.offer("ls /h", bad + "\n", v).ghost == ""


@pytest.mark.parametrize("text,out", [
    (":ap", "ghost :approve"), (":fo", "ghost :forget tea"), ("r", "ghost rm /x"), ("!r", "ghost !rm /y"), ("ls /x", "ghost ls /x; rm -rf /notes"),
    ("ech", "ghost echo hi > /f"), ("ta", "ghost tas /tmp/t.s"), ("pers", "ghost persist /f"), ("remember t", "ghost remember that I like tea"),
    ("my pass", "ghost my password is hunter2"), ("ls /", "ghost ls /\u202etxt"), ("ls /", "ghost ls  /home"),
])
def test_a_ghost_that_is_in_the_history_still_has_to_pass_the_rules_of_a_line(text, out):
    assert bar.offer(text, out + "\n", view(cands=["rm", "tas"])).ghost == ""


def test_a_candidate_is_no_way_round_the_rules():
    assert bar.offer("r", "ghost rm\n", view(cands=["rm"])).ghost == "" and bar.offer(":ap", "ghost :approve\n", view(cands=[":approve"])).ghost == ""


def test_a_hint_is_clean_and_names_no_deciding_command_the_user_did_not_type():
    ok = lambda text, hint: bar.offer(text, f"hint {hint}\n", view()).hint    
    assert ok("grep", "grep hello FILE") == "grep hello FILE" and ok(":st", "type :stats or :help") == "type :stats or :help"
    assert ok("ls", "now type :approve") == "" and ok("ls", "type : trust /x to go on") == "" and ok("ls", "try :bar off") == ""
    assert ok(":approve", "run what was held: :approve") == "run what was held: :approve"      # typed by the user: it only says what they know
    for look_alike in ("type \uff1aapprove", "type :\u2800approve", "type \ua789approve", "type \u02d0approve", "type : \u0430pprove"):      # a colon or a letter that only looks like one
        assert ok("ls", look_alike) == "", look_alike
    assert ok("ls", "rm -rf /notes first") == "" and ok("ls", "a > b") == "" and ok("ls", "now write FILE 00") == "" and ok("ls", "my password is hunter2") == ""
    assert ok("rm", "rm FILE (it deletes)") == "rm FILE (it deletes)" and ok("ls", "ls PATH: lists a folder") == "ls PATH: lists a folder"      # typed by the user, or no danger at all
    assert ok("ls", "a\u202ehint") == "" and ok("ls", "a\x07b") == "" and ok("ls", "a  b") == "" and ok("ls", "x" * 201) == ""


def test_the_order_of_tab_is_the_tools_and_has_each_word_once():
    """It only orders: the prompt takes from it the host's candidates that stand now (test_tui_bar), so a word of the host's is never added or changed."""
    assert bar.offer("cat /h", "tab /evil\ntab /home/\ntab /hub/\ntab /home/\n", view()).tab == ("/evil", "/home/", "/hub/")


@pytest.mark.parametrize("out", ["hello\n", "Ghost ls /home\n", "ghost ls /home\nghost ls /last\n", "hint a\nhint b\n", "ghost ls /home\nrun rm /x\n", "x" * (bar.OUT_MAX + 1),
                                 "ghost ls /home\n" * 200])
def test_garbage_and_too_much_are_no_answer_at_all(out):
    assert bar.offer("ls /h", out, view()) is None


def test_nothing_is_an_answer_that_offers_nothing():
    assert bar.offer("ls /h", "", view()) == bar.Offer("ls /h") and bar.offer("ls /h", "\n", view()) == bar.Offer("ls /h")


# ---- the cockpit's side -------------------------------------------------------------------------------------------------------------

def test_a_candidate_completes_a_line_only_as_a_plain_name():
    """A name is a word of the line, never a command: a `;`, `|`, `&`, `>`, a quote, a blank or a look-alike in it and it is no candidate."""
    bad = ["/n;evil", "/n|evil", "/n&evil", "/n>x", "/n$x", "/n`x`", "/n'x", '/n"x', "/n x", "/n\u0430", "/n\u2800", "/n\\x", "/n(x)"]
    for c in bad:
        assert bar.offer("cat /n", f"ghost cat {c}\n", view(cands=[c])).ghost == "", c
        assert bar.names(view(cands=[c])) == [] and "cand" not in bar.facts("cat /n", view(cands=[c]))
    assert bar.offer("cat /n", "ghost cat /n_2.txt\n", view(cands=["/n_2.txt"])).ghost == "cat /n_2.txt"
    assert bar.offer("cl", "ghost cl-a\n", view(cands=["cl-a"])).ghost == "cl-a" and bar.offer(":he", "ghost :help\n", view(cands=[":help"])).ghost == ":help"
    assert bar.offer("wip", "ghost wipe_it\n", view(cands=["wipe_it"])).ghost == ""        # a tool that writes
    assert bar.offer("myt", "ghost mytool\n", view(cands=["mytool"])).ghost == "mytool"


def test_the_cockpit_gives_the_bar_its_view_and_keeps_the_switch(tmp_path):
    from test_cockpit import FakeRouter, FakeRuntime

    from tmk.store import DirStore
    rt = FakeRuntime()
    rt.cmds |= {"grep"}
    rt.grown = {"webby", "mine"}
    rt.tool_entries = lambda: [{"kind": "tas", "name": "webby", "web": True, "usage": "webby X"}, {"kind": "tas", "name": "mine", "usage": "mine FILE"}]
    ck = C.Cockpit(rt, FakeRouter(()), DirStore(tmp_path / "docs"), None)
    ck.submit("echo hi")
    v = ck.bar_view("echo")
    assert v.history == ["echo hi"] and "echo" in v.known and v.looks is C._LOOKS and v.usage.startswith("echo hello")
    assert ck.bar_view("mi").usage == "" and ck.bar_view("mine").usage == "mine FILE"
    rt.cmds |= {"webby", "mine"}
    rt.paths = lambda p: ["webby", "mine", "mine2"]
    assert ck.bar_view("m").cands == ["mine"] and ck.bar_view("we").cands == []      # no tool that web text shaped is offered
    assert ck.bar_view(":open ").cands == [] and ck.bar_view("echo hi").secret("my password is hunter2")
    assert ck.bar_view("mine").safe == bar.READS | {"mine"}      # the grown tools that do not write, and none that web text shaped
    rt.writes = {"mine"}
    assert ck.bar_view("mine").safe == bar.READS
    rt.paths = lambda p: ["/notes/a", "/notes/page", "/notes/b;c", "/notes/d e", "pg"]      # a file that web text wrote, a name that is no plain name, a relative one
    ck.gate.labels.mark("/notes/page", Trust.WEB)
    ck.gate.labels.mark(rt.cwd().rstrip("/") + "/pg", Trust.WEB)
    assert ck.bar_view("cat /notes/").cands == ["/notes/a", "/notes/b;c", "/notes/d e"] and ck.bar_view("cat p").cands == []      # the bar's `names` takes the plain ones
    assert bar.names(ck.bar_view("cat /notes/")) == ["/notes/a"]
    rt.tool_entries = lambda: [{"kind": "tas", "name": "webby", "web": True, "usage": "webby X (answer always)"}]
    assert ck.bar_view("webby").usage == ""      # the status row never shows text of web origin
    ck._asked = True
    assert ck.bar_view("echo") is None            # the brain asked something: the next line answers it
    ck._asked, ck._held = False, [object()]
    assert ck.bar_view("echo") is None            # a held list waits for :approve
    ck._held, ck._answering = [], ("x", "y")
    assert ck.bar_view("echo") is None            # a question waits
    ck._answering = None
    ck.submit(":bar off")
    assert ck.bar_view("echo") is None and not ck.bar_on and C.Cockpit(rt, FakeRouter(()), DirStore(tmp_path / "docs"), None).bar_on is False
    ck.submit(":bar on")
    assert ck.bar_on and ck.bar_view("echo") is not None and C.Cockpit(rt, FakeRouter(()), DirStore(tmp_path / "docs"), None).bar_on is True
    assert [e["text"] for e in ck.events() if e.get("cmd") == ":bar"] == ["the input bar is off", "the input bar is on"]
    ck.submit(":bar maybe")
    assert any("usage: :bar" in e.get("text", "") for e in ck.events())


# ---- the tool, in a real kernel -----------------------------------------------------------------------------------------------------

class Stub:
    """The cockpit as the bar sees it: one view, and a count of the asks."""

    def __init__(self):
        self.asked = []

    def bar_view(self, text):
        self.asked.append(text)
        return view(cands=["/home/", "/hub/"] if text.startswith("cat") else [])


@pytest.fixture(scope="module")
def engine():
    """One bar on its own thread and engine for the whole file; the scratch folders go under a folder of the test."""
    with pytest.MonkeyPatch.context() as mp, tempfile.TemporaryDirectory() as tmp:
        mp.setenv("XDG_CACHE_HOME", tmp)
        mp.setattr(bar, "START_WAIT", 0)
        got, stub = queue.Queue(), Stub()
        b = bar.Bar(stub, got.put)
        end = time.monotonic() + 30
        while not hasattr(b, "name") and time.monotonic() < end:
            time.sleep(0.05)
        assert hasattr(b, "name"), "the engine did not start"
        yield b, got, stub, tmp
        b.close()


def draw(b, got, text, wait=3):
    """The offer for `text` that the thread delivers (ask, as a key does)."""
    while not got.empty():
        got.get()
    b.ask(text)
    return got.get(timeout=wait)


def test_the_cases_of_the_tool_give_their_answers_in_the_real_kernel(engine):
    b, _, _, _ = engine
    files = sorted(glob.glob(os.path.join(bar.LAYER, "cases", "*.facts")))
    answers = {}
    for f in files:
        b.now, want = pathlib.Path(f).read_text(), pathlib.Path(f[:-5] + "answer").read_text()
        got = b.rt.run_apart(f"{b.name} /sys/bar", bar.LIMIT, "read")
        assert got["ok"] and got["text"] == want, os.path.basename(f)
        answers[f] = want
    assert len(files) >= 8 and len({a for a in answers.values() if a}) >= 5      # cases that could not tell a constant from the rule would prove nothing


def test_a_key_to_an_offer_goes_through_the_thread_and_an_older_text_is_dropped(engine):
    b, got, stub, _ = engine
    o = draw(b, got, "ls /h")
    assert o == bar.Offer("ls /h", "ls /home") and bar.facts("ls /h", view()).startswith("typed ls /h\n")
    assert draw(b, got, "cat /h").tab == ("/home/",)      # the one candidate that a past line used comes first; the host adds the rest
    stub.asked.clear()
    for t in ("c", "ca", "cat", "show m"):
        b.ask(t)
    assert got.get(timeout=3).text == "show m" and got.empty() and stub.asked == ["show m"]      # the three before it were never drawn


def test_the_tool_sees_the_typed_text_in_memory_only(engine):
    b, got, _, tmp = engine
    marker = "zqmarkerxq"
    draw(b, got, f"echo {marker}")
    folders = glob.glob(os.path.join(tmp, "tmk-os", "bar-*"))
    assert len(folders) == 1
    files = [os.path.join(d, f) for d, _, fs in os.walk(folders[0]) for f in fs]
    assert files and not [f for f in files if marker.encode() in pathlib.Path(f).read_bytes()]
    assert not [f for f in files if "past" in os.path.basename(f)]


def started(b, wait=30):
    end = time.monotonic() + wait
    while not hasattr(b, "name") and time.monotonic() < end and b.thread.is_alive():
        time.sleep(0.02)
    return hasattr(b, "name")


def test_closing_leaves_no_thread_and_no_working_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(bar, "START_WAIT", 0)
    before = set(threading.enumerate())
    for wait in (0, 0.4):                    # closed while the engine starts, and a moment later
        b = bar.Bar(Stub(), lambda o: None)
        time.sleep(wait)
        t0 = time.monotonic()
        b.close()
        assert time.monotonic() - t0 < 1.0      # a close does not wait for a build (the first time one takes seconds)
        b.thread.join(30)
        assert not b.thread.is_alive() and not list((tmp_path / "tmk-os").glob("bar-*"))
    assert not [t for t in set(threading.enumerate()) - before if t.name == "input-bar"]


def test_the_screen_comes_first(tmp_path, monkeypatch):
    """Nothing is built before START_WAIT; a close in that time ends the thread at once."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(bar, "START_WAIT", 1.0)
    b = bar.Bar(Stub(), lambda o: None)
    t0 = time.monotonic()
    b.close()
    assert time.monotonic() - t0 < 0.5 and b.rt is None and not (tmp_path / "tmk-os").exists()


def test_what_a_killed_process_or_older_weights_left_is_removed_at_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(bar, "START_WAIT", 0)
    root = tmp_path / "tmk-os"
    for old in ("bar-999999999-x", "built-0123456789abcdef", "bar-999999999-pub-y"):      # a killed bar, an older key, a killed publish
        (root / old).mkdir(parents=True)
    (root / f"bar-{os.getpid()}-x").mkdir()      # a process that is alive keeps its folder
    (root / "bar-junk").mkdir()                  # and what is no bar's folder is left alone
    got = queue.Queue()
    b = bar.Bar(Stub(), got.put)
    assert started(b)
    b.ask("ls /h")
    got.get(timeout=30)
    b.close()
    b.thread.join(10)
    assert sorted(p.name for p in root.iterdir() if not p.name.startswith("built-")) == sorted(["bar-junk", f"bar-{os.getpid()}-x"])
    assert len(list(root.glob("built-*"))) == 1 and not (root / "built-0123456789abcdef").exists()


def test_the_second_start_reuses_the_built_folder_and_writes_almost_nothing(tmp_path, monkeypatch):
    """The first start builds the tool and keeps the folder, keyed by the weights and the tool; the next one copies it (the big file as a link) and builds nothing."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(bar, "START_WAIT", 0)
    builds = []
    real = bar.Runtime.build
    monkeypatch.setattr(bar.Runtime, "build", lambda self, *a, **k: builds.append(a[0]) or real(self, *a, **k))
    for n in (1, 2):
        got = queue.Queue()
        b = bar.Bar(Stub(), got.put)
        assert started(b)
        b.ask("ls /h")
        assert got.get(timeout=5).ghost == "ls /home"
        own = sum(f.stat().st_size for f in b.folder.rglob("*") if f.is_file() and f.stat().st_nlink == 1)      # what this start wrote
        assert own < 5e6 and (b.folder / "code" / "microkernel.bin").stat().st_nlink == 2      # the weights are one file, linked from the built folder
        b.close()
        b.thread.join(10)
        assert len(builds) == 1 and len(list((tmp_path / "tmk-os").glob("built-*"))) == 1 and not list((tmp_path / "tmk-os").glob("bar-*")), n
    [built] = (tmp_path / "tmk-os").glob("built-*")
    assert not [f for f in built.rglob("*") if f.is_file() and "runtime.lock" in f.name] and (built / "code" / "microkernel.bin").stat().st_nlink == 1


def test_a_cache_that_cannot_be_written_turns_the_bar_off_with_one_plain_message(tmp_path, monkeypatch):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    monkeypatch.setenv("XDG_CACHE_HOME", str(ro))
    monkeypatch.setattr(bar, "START_WAIT", 0)
    got = queue.Queue()
    b = bar.Bar(Stub(), got.put)
    b.thread.join(10)
    try:
        note = got.get(timeout=1)
        assert not b.thread.is_alive() and isinstance(note, str) and note.startswith("input bar off for this session: it could not start") and got.empty()
        b.ask("ls")
        assert b.q.empty()      # a bar that is off keeps no queue
    finally:
        ro.chmod(0o700)


def test_a_built_folder_that_does_not_open_is_dropped_and_the_next_start_builds_again(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(bar, "START_WAIT", 0)
    got = queue.Queue()
    b = bar.Bar(Stub(), got.put)
    b.ask("ls /h")
    assert got.get(timeout=30).ghost == "ls /home"
    b.close()
    b.thread.join(10)
    [built] = (tmp_path / "tmk-os").glob("built-*")
    (built / "code" / "microkernel.bin").unlink()      # damaged
    (built / "code" / "microkernel.bin").write_bytes(b"")
    b = bar.Bar(Stub(), got.put)
    b.thread.join(30)
    assert isinstance(got.get(timeout=1), str) and not list((tmp_path / "tmk-os").glob("built-*"))
    b = bar.Bar(Stub(), got.put)
    b.ask("ls /h")
    assert got.get(timeout=30).ghost == "ls /home" and len(list((tmp_path / "tmk-os").glob("built-*"))) == 1
    b.close()
    b.thread.join(10)
