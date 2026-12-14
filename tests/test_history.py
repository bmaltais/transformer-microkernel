"""One history of the changes to grown tools, and one `:undo` (#85, step 1 of #82). The first half has no engine: the journals, the settling of a
change that was cut off, the trimming, the file. The second half runs the real Runtime (about 2 GB each, in order, one shared state): each kind of
change is taken back byte for byte, and a kill at each step of a change leaves the old or the new tools."""
import contextlib
import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_cockpit import FakeBrain, FakeRouter, FakeRuntime

from tmk import cockpit as C
from tmk import history as H
from tmk import userfs as U
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.store import DirStore

ABI = bytes(range(32))


def read(path):
    with open(path, "rb") as f:
        return f.read()


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def tool(name, source="x", **more):
    return {"kind": "tas", "name": name, "frame": "f-" + name + source, "source": source, **more}


def hist(tmp_path):
    return H.History(U.StateDir(str(tmp_path / "state")), ABI)


def made(h, before, after, who="user", why="did it", **kw):
    """A change from `before` to `after`, in force."""
    n = h.add(who, why, before, after, **kw)
    h.commit(n)
    return n


# ------------------------------------------------------------------ the journals
def test_taking_a_change_back_gives_the_journal_it_came_from_in_the_same_order(tmp_path):
    h = hist(tmp_path)
    a, b, c, d = tool("a"), tool("b"), tool("c"), tool("d")
    cases = {
        "replace": ([a, b, c], [a, tool("b", "new"), c]),
        "new": ([a, b], [a, b, c]),
        "remove the middle": ([a, b, c], [a, c]),
        "remove the first": ([a, b, c], [b, c]),
        "remove the last": ([a, b, c], [a, b]),
        "remove two that follow each other": ([a, b, c, d], [a, d]),
        "rename in place": ([a, b, c], [a, tool("bb"), c]),
        "remove one and replace another": ([a, b, c, d], [a, tool("c", "new"), d]),
        "a name twice": ([a, b, tool("a", "dead")], [a, tool("b", "new"), tool("a", "dead")]),
    }
    for what, (before, after) in cases.items():
        n = made(h, before, after)
        got, why = h.undo_journal(after, h.get(n))
        assert (got, why) == (before, ""), what


def test_a_change_made_since_is_kept_and_a_tool_touched_since_is_not_put_back(tmp_path):
    h = hist(tmp_path)
    a, b, c = tool("a"), tool("b"), tool("c")
    n = made(h, [a, b, c], [a, tool("b", "new"), c])
    later = [tool("z"), a, tool("b", "new"), c, tool("y")]                        # tools added around it since
    assert h.undo_journal(later, h.get(n)) == ([tool("z"), a, b, c, tool("y")], "")
    got, why = h.undo_journal([a, tool("b", "by hand"), c], h.get(n))
    assert got is None and "b is not as change 1 left it" in why and "was not touched" in why
    assert h.undo_journal([a, c], h.get(n))[0] is None


def test_the_generation_of_an_entry_is_only_its_position(tmp_path):
    h = hist(tmp_path)
    a, b = tool("a"), tool("b")
    n = made(h, [{**a, "generation": 1}, {**b, "generation": 2}], [{**b, "generation": 1}])
    assert h.undo_journal([{**b, "generation": 1}], h.get(n)) == ([a, b], "")


def test_the_record_says_who_what_and_why_and_keeps_the_web_mark(tmp_path):
    h = hist(tmp_path)
    n = made(h, [tool("a")], [tool("a"), tool("w", web=True)], "brain:x", "built the tool w")
    c = h.get(n)
    assert (c["who"], c["why"], c["tools"], c["web"], c["layer"], c["undone"], c["pending"]) == ("brain:x", "built the tool w", ["w"], True, "tools", False, False)
    assert not h.get(made(h, [tool("a")], [tool("a"), tool("v")]))["web"]
    gone = made(h, [tool("a"), tool("w", web=True)], [tool("a")])
    assert h.undo_journal([tool("a")], h.get(gone)) == ([tool("a"), tool("w", web=True)], "")        # put back as it was: still web


def test_the_newest_change_that_can_be_taken_back_is_found_and_an_undo_marks_its_target(tmp_path):
    h = hist(tmp_path)
    one = made(h, [], [tool("a")])
    two = made(h, [tool("a")], [tool("a"), tool("b")])
    assert h.newest() == two and h.target() == (h.get(two), "") and h.target(one)[0] is h.get(one)
    n = made(h, [tool("a"), tool("b")], [tool("a")], who="user", why="took back", undo_of=two)
    assert h.get(two)["undone"] and h.newest() == one and h.get(n)["removed"] == [] and h.get(n)["added"] == []
    assert "taken back already" in h.target(two)[1] and "is an undo" in h.target(n)[1] and h.target(9) == (None, "there is no change 9")
    made(h, [tool("a")], [], undo_of=one)
    assert h.newest() == 0 and h.target() == (None, "no change to take back")


def test_a_change_that_is_pending_is_not_taken_back(tmp_path):
    h = hist(tmp_path)
    n = h.add("user", "x", [], [tool("a")], pending=True)
    assert h.newest() == 0 and h.target(n)[0] is None


# ------------------------------------------------------------------ the file
def test_a_new_history_reads_what_the_last_one_wrote(tmp_path):
    h = hist(tmp_path)
    n = made(h, [tool("a")], [tool("b")], "brain:x", "why")
    again = hist(tmp_path)
    assert again.note == "" and again.changes() == h.changes() and again.undo_journal([tool("b")], again.get(n)) == ([tool("a")], "")
    raw = read(os.path.join(h._file.state.path, H.NAME))
    assert raw[:4] == b"TMK2" and int.from_bytes(raw[8:10], "little") == 11


@pytest.mark.parametrize("damage", [b"garbage", b"", b"TMK2" + b"\x00" * 10])
def test_a_damaged_history_starts_empty_with_a_note(tmp_path, damage):
    h = hist(tmp_path)
    made(h, [], [tool("a")])
    write(os.path.join(h._file.state.path, H.NAME), damage)
    again = hist(tmp_path)
    assert again.note and again.changes() == [] and made(again, [], [tool("b")]) == 1


def test_a_file_of_the_wrong_shape_is_refused(tmp_path):
    st = U.StateDir(str(tmp_path / "state"))
    H.JsonLayer(st, H.NAME, H.LayerType.HISTORY, ABI, lambda d: True, dict, H.SUMMARY, ()).save({"changes": [{"n": "one"}]})
    assert H.History(st, ABI).changes() == []


def test_only_the_newest_changes_keep_their_tools_and_a_taken_back_one_keeps_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "KEEP_ENTRIES", 3)
    h = hist(tmp_path)
    journals = [[tool("a", str(i))] for i in range(6)]
    for i in range(1, 6):
        made(h, journals[i - 1], journals[i])
    kept = [c["n"] for c in h.changes() if all(r["e"] for r in c["removed"])]
    assert kept == [3, 4, 5] and "too old" in h.undo_journal(journals[1], h.get(1))[1]
    assert h.undo_journal(journals[5], h.get(5)) == (journals[4], "")
    made(h, journals[4], journals[3], undo_of=5)
    assert h.get(5)["undone"] and h.get(5)["removed"] == [] and h.newest() == 4


def test_tools_that_are_too_big_are_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "MAX_ENTRY_BYTES", 500)
    h = hist(tmp_path)
    n = made(h, [tool("a", "x" * 600)], [tool("a", "y")])
    assert "too old" in h.undo_journal([tool("a", "y")], h.get(n))[1]


def test_only_the_last_changes_are_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "MAX_CHANGES", 5)
    h = hist(tmp_path)
    for i in range(8):
        made(h, [tool("a", str(i))], [tool("a", str(i + 1))])
    assert [c["n"] for c in h.changes()] == [4, 5, 6, 7, 8]


def test_a_change_that_cannot_be_written_is_not_kept(tmp_path, monkeypatch):
    h = hist(tmp_path)

    def full(doc, *a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(h._file, "save", full)
    assert h.add("user", "x", [], [tool("a")]) is None and h.changes() == []


def test_a_change_that_did_not_happen_leaves_the_file_as_it_was(tmp_path):
    h = hist(tmp_path)
    made(h, [], [tool("a")])
    path = os.path.join(h._file.state.path, H.NAME)

    def slots():
        return sorted(os.listdir(h._file.state.slots))
    before, kept = read(path), slots()
    n = h.add("user", "x", [tool("a")], [], pending=True)
    assert read(path) != before
    assert h.drop(n) is None and read(path) == before and slots() == kept and [c["n"] for c in h.changes()] == [1]
    first = hist(tmp_path / "other")                       # and when there was no file at all
    m = first.add("user", "x", [], [tool("a")], pending=True)
    first.drop(m)
    assert not os.path.exists(os.path.join(first._file.state.path, H.NAME))


# ------------------------------------------------------------------ settling at the start
def test_a_pending_change_is_done_when_its_tools_are_there_and_never_happened_when_they_are_not(tmp_path):
    h = hist(tmp_path)
    a, b = tool("a"), tool("b")
    done = h.add("brain:x", "evolved the tool a", [a], [b], pending=True)
    never = h.add("user", "built the tool c", [b], [b, tool("c")], pending=True)
    again = hist(tmp_path)
    note = again.settle([b])                                      # the journal has b: the first happened, the second did not
    assert not again.get(done)["pending"] and again.get(never) is None
    assert f"change {done} was installed" in note and ":undo takes it back" in note and again.newest() == done
    assert hist(tmp_path).get(never) is None                      # written
    withdrawn = hist(tmp_path)
    withdrawn.add("user", "removed the tool b", [a, b], [a], pending=True)      # a removal that is still in the journal never happened
    assert withdrawn.settle([a, b]) == "" and withdrawn.changes()[-1]["n"] == done


def test_a_pending_undo_that_was_done_marks_its_target_and_says_nothing(tmp_path):
    h = hist(tmp_path)
    a, b = tool("a"), tool("b")
    one = made(h, [a], [b])
    h.add("user", "took back", [b], [a], undo_of=one, pending=True)
    again = hist(tmp_path)
    assert again.settle([a]) == "" and again.get(one)["undone"] and again.newest() == 0
    other = hist(tmp_path / "x")
    two = made(other, [a], [b])
    other.add("user", "took back", [b], [a], undo_of=two, pending=True)
    assert hist(tmp_path / "x").settle([b]) == "" and not other.get(two)["undone"]


# ------------------------------------------------------------------ the cockpit
class Journal(FakeRuntime):
    """The fake runtime with a journal, and the real Runtime.undo over a swap that has no engine."""

    _op = staticmethod(lambda name: contextlib.nullcontext())
    undo = Runtime.undo

    def __init__(self, history, entries):
        super().__init__()
        self.history, self.entries = history, entries

    def _journal(self):
        return copy.deepcopy(self.entries)

    def _swap(self, entries, by="host", reason=None, undo_of=None):
        n = self.history.add(by, reason, self.entries, entries, undo_of, pending=True)
        self.entries = copy.deepcopy(entries)
        self.history.commit(n)
        return {"ok": True, "error": "", "change": n}


@pytest.fixture
def cockpit(tmp_path):
    made_ = []

    def build(entries=(), steps=()):
        h = hist(tmp_path)
        rt = Journal(h, list(entries))
        for before, after, who, why in steps:
            made(h, before, after, who, why)
        ck = C.Cockpit(rt, FakeRouter([FakeBrain("a", [])]), DirStore(tmp_path / "docs"), None)
        made_.append(ck)
        return ck, rt
    yield build
    for ck in made_:
        ck.close()


def said(ck, kind="output"):
    return [e["text"] for e in ck.events() if e["type"] == kind]


def test_undo_takes_back_the_newest_change_whoever_made_it_and_history_lists_them(cockpit):
    a, b, c = tool("a"), tool("b"), tool("c", web=True)
    ck, rt = cockpit([a, tool("b", "new"), c], [([a, b], [a, tool("b", "new")], "brain:x", "evolved the tool b"), ([a, tool("b", "new")], [a, tool("b", "new"), c], "user", "built the tool c")])
    assert ck.submit(":history")["ok"] and [ln.split()[0] for ln in said(ck)[-1].splitlines()] == ["change", "2", "1"]
    assert "web" in said(ck)[-1].splitlines()[1] and "brain:x" in said(ck)[-1].splitlines()[2]
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "took back change 2: built the tool c" and rt.entries == [a, tool("b", "new")]
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "took back change 1: evolved the tool b" and rt.entries == [a, b]
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "no change to take back"
    assert ck.submit(":history")["ok"] and len(said(ck)[-1].splitlines()) == 5 and said(ck)[-1].count("taken back") == 2


def test_undo_n_goes_back_to_before_change_n_newest_first_and_stops_at_a_tool_changed_since(cockpit):
    j = [[tool("a", str(i))] for i in range(5)]
    steps = [(j[i], j[i + 1], "user", f"step {i + 1}") for i in range(4)]
    ck, rt = cockpit(j[4], steps)
    assert ck.submit(":undo 3")["ok"] and said(ck)[-1].splitlines() == ["took back change 4: step 4", "took back change 3: step 3"] and rt.entries == j[2]
    assert ck.submit(":undo 9")["ok"] and said(ck)[-1] == "no change to take back"
    rt.entries = [tool("a", "by hand")]
    assert ck.submit(":undo 1")["ok"] and "was not touched" in said(ck)[-1] and rt.entries == [tool("a", "by hand")]
    assert not ck.submit(":undo x")["ok"] and not ck.submit(":undo 1 2")["ok"] and "usage: :undo [N]" in said(ck, "error")[-1]


def test_no_change_yet_is_said_in_plain_words(cockpit):
    ck, _ = cockpit()
    assert ck.submit(":history")["ok"] and said(ck)[-1] == "no change to a tool yet"
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "no change to take back"


# ------------------------------------------------------------------ the real engine
real = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
V1 = 'int hi() { puts("v1"); return 0; }'
V2 = 'int hi() { puts("v2"); return 0; }'
KEEP = 'int keep() { puts("keep"); return 0; }'
NEW = 'int newt() { puts("new"); return 0; }'


class Killed(BaseException):
    """A kill -9 at this point: nothing runs after it (the code under test catches Exception only)."""


def _bytes(r, *names):
    """The journal file of the tools (and the files of the weights, when asked): what an undo must give back."""
    return [open(os.path.join(r.state.code_dir, f), "rb").read() for f in ("ext_tools.json", *names)]


def _crash(r):
    r._closed = True
    r.shell.sh.kill()
    r._release()


@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    r = Runtime(str(tmp_path_factory.mktemp("history_state")))
    assert r.build("hi", V1)["ok"] and r.build("keep", KEEP)["ok"]
    yield r
    r.close()


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_each_kind_of_change_is_taken_back_and_the_tools_file_is_the_same_byte_for_byte(rt):
    base = rt.history.newest()
    assert [c["why"] for c in rt.history.changes()] == ["built the tool hi", "built the tool keep"] and base == 2
    start, weights = _bytes(rt), []

    def check(what, who, why, tools):
        c = rt.history.get(rt.history.newest())
        assert (c["who"], c["why"], c["tools"]) == (who, why, tools), what
        assert not os.path.exists(rt.state.marker)
        got = rt.undo()
        assert got["ok"] and got["text"] == f"took back change {c['n']}: {why}", (what, got)
        assert _bytes(rt) == start, what
        weights.append(_bytes(rt, "microkernel.txt", "microkernel.bin")[1:])      # the same tools give the same weights, whatever way they came
        assert weights[-1] == weights[0], what
        assert rt.history.newest() == base and rt.run("hi")["text"] == "v1\n" and rt.run("keep")["text"] == "keep\n", what

    assert rt.edit_tools([("build", "hi", V2, "hi")], "brain:x")["ok"] and rt.run("hi")["text"] == "v2\n"                      # a rebuild under the same name
    check("replace", "brain:x", "replaced the tool hi", ["hi"])
    assert rt.edit_tools([("remove", "hi")], "user")["ok"] and "hi" not in rt.tools()                                      # :rm-cmd
    check("remove", "user", "removed the tool hi", ["hi"])
    assert rt.edit_tools([("rename", "hi", "ho")], "user")["ok"] and rt.tools() == {"ho", "keep"}                          # :mv-cmd
    check("rename", "user", "renamed the tool hi to ho", ["hi", "ho"])
    assert rt.edit_tools([("remove", "keep")], "user")["ok"]                                                              # the last tool of the journal
    check("remove the last", "user", "removed the tool keep", ["keep"])
    assert rt.build("newt", NEW, by="user")["ok"] and rt.run("newt")["text"] == "new\n"                                  # :compile, a grown tool
    check("build", "user", "built the tool newt", ["newt"])
    assert rt.tools() == {"hi", "keep"}
    v2 = _other_hi(rt)
    assert rt.swap_tools([v2 if e["name"] == "hi" else e for e in rt.tool_entries()], by="brain:y", reason="evolved the tool hi")["ok"]                                       # :evolve
    check("evolve", "brain:y", "evolved the tool hi", ["hi"])


def _other_hi(rt):
    """The journal entry of a `hi` that prints v2, built in a trial copy (the live runtime cannot build a name twice)."""
    from tmk.shadow import Shadow
    with Shadow(rt) as sh:
        s = sh.open()
        assert s.edit_tools([("build", "hi", V2)])["ok"]
        return next(e for e in s.tool_entries() if e["name"] == "hi")


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_a_tool_changed_since_is_not_touched_and_an_undo_is_not_taken_back_twice(rt):
    start = _bytes(rt)
    assert rt.edit_tools([("build", "hi", V2, "hi")], "brain:x")["ok"]
    assert rt.edit_tools([("build", "hi", V1)], "user")["ok"]
    n = rt.history.newest()
    got = rt.undo(n - 1)
    assert not got["ok"] and "was not touched" in got["error"] and rt.run("hi")["text"] == "v1\n"
    assert rt.undo()["ok"] and rt.undo()["ok"] and _bytes(rt) == start
    assert not rt.undo(n)["ok"] and "taken back already" in rt.undo(n)["error"] and rt.history.newest() == 2


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_an_undo_never_loosens_trust_a_web_tag_stays_and_a_web_change_says_so(rt):
    assert rt.edit_tools([("build", "hi", V2, "hi", {"web": True})], "brain:x")["ok"]
    assert rt.history.get(rt.history.newest())["web"] and next(e for e in rt.tool_entries() if e["name"] == "hi")["web"]
    assert rt.edit_tools([("build", "hi", V1)], "user")["ok"] and "web" not in next(e for e in rt.tool_entries() if e["name"] == "hi")
    assert not rt.history.get(rt.history.newest())["web"]
    assert rt.undo()["ok"] and next(e for e in rt.tool_entries() if e["name"] == "hi")["web"]            # the tool as it was: still web
    assert rt.edit_tools([("remove", "hi")], "user")["ok"] and rt.undo()["ok"]
    assert next(e for e in rt.tool_entries() if e["name"] == "hi")["web"] and rt.run("hi")["text"] == "v2\n"
    assert rt.undo()["ok"] and "web" not in next(e for e in rt.tool_entries() if e["name"] == "hi") and rt.run("hi")["text"] == "v1\n"


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_a_kill_at_each_step_of_a_change_leaves_the_old_or_the_new_tools_and_the_next_start_settles_it(tmp_path, monkeypatch):
    st = str(tmp_path / "s")
    r = Runtime(st)
    assert r.build("hi", V1)["ok"] and r.build("keep", KEEP)["ok"]
    code, real_replace, v2 = r.state.code_dir, os.replace, _other_hi(r)
    swap = [v2, r.tool_entries()[1]]
    old = _bytes(r)

    def kill_before(target):
        def replace(src, dst, *a, **k):
            if dst == os.path.join(code, target):
                raise Killed(target)
            return real_replace(src, dst, *a, **k)
        monkeypatch.setattr(os, "replace", replace)

    def restart(r):
        _crash(r)
        return Runtime(st)

    for target in ("microkernel.txt", "ext_tools.json"):                    # the record is on disk, the files are not changed (yet all of them)
        kill_before(target)
        with pytest.raises(Killed):
            r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")
        monkeypatch.undo()
        assert H.History(r.state, ABI).changes()[-1]["pending"], target
        r = restart(r)
        assert [c["n"] for c in r.history.changes()] == [1, 2] and r.history.newest() == 2, target     # it never happened
        assert r.run("hi")["text"] == "v1\n" and _bytes(r)[0] == old[0] and not any("change 3" in n for n in r.notes)

    monkeypatch.setattr(Runtime, "_open", lambda self: (_ for _ in ()).throw(Killed("open")))   # everything in place, the engine not yet
    with pytest.raises(Killed):
        r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")
    monkeypatch.undo()
    r = restart(r)
    assert r.run("hi")["text"] == "v2\n" and r.history.newest() == 3 and not r.history.get(3)["pending"]
    assert len(r.notes) == 1 and "change 3 was installed" in r.notes[0] and ":undo takes it back" in r.notes[0]
    assert r.undo()["ok"] and _bytes(r) == old                              # and the settled change is undone like any other

    real_commit = H.History.commit                                           # everything done, the record not yet marked
    monkeypatch.setattr(H.History, "commit", lambda self, n: (_ for _ in ()).throw(Killed("commit")))
    with pytest.raises(Killed):
        r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")
    monkeypatch.setattr(H.History, "commit", real_commit)
    r = restart(r)
    assert r.run("hi")["text"] == "v2\n" and r.history.get(r.history.newest())["pending"] is False and "was installed" in r.notes[-1]

    monkeypatch.setattr(Runtime, "_open", lambda self: (_ for _ in ()).throw(Killed("open")))   # an undo that is cut off after its files are in place
    with pytest.raises(Killed):
        r.undo()
    monkeypatch.undo()
    r = restart(r)
    assert r.run("hi")["text"] == "v1\n" and _bytes(r) == old and r.notes == [] and r.history.newest() == 2 and r.history.get(5)["undone"]

    assert r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")["ok"]
    kill_before("ext_tools.json")                                           # an undo that is cut off before its journal is: it never happened
    with pytest.raises(Killed):
        r.undo()
    monkeypatch.undo()
    r = restart(r)
    assert r.run("hi")["text"] == "v2\n" and not r.history.get(7)["undone"] and r.history.newest() == 7 and r.history.get(8) is None
    assert r.undo()["ok"] and _bytes(r) == old
    r.close()


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_a_swap_that_fails_leaves_no_record_and_the_history_file_as_it_was(rt):
    path = os.path.join(rt.state.path, H.NAME)
    before, slots, changes = read(path), sorted(os.listdir(rt.state.slots)), rt.history.changes()
    bad = [{"kind": "tas", "name": "zz", "frame": "not a frame", "source": "x"}]
    assert not rt.swap_tools(bad)["ok"] and read(path) == before and rt.history.changes() == changes
    assert json.loads(read(os.path.join(rt.state.code_dir, "ext_tools.json"))) == [{**e, "generation": i} for i, e in enumerate(rt.tool_entries(), 1)]
    assert sorted(os.listdir(rt.state.slots)) == slots
