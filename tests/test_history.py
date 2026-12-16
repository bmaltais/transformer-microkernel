"""One history of the changes to grown tools, and one `:undo` (#85, step 1 of #82). The first half has no engine: the journals, the settling of a
change that was cut off, the trimming, the file, the cockpit. The second half runs the real Runtime (about 2 GB each, in order, one shared state):
each kind of change is taken back byte for byte, and a kill at each step of a change leaves the old or the new tools."""
import contextlib
import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_cockpit import FakeBrain, FakeRouter
from test_grown_cockpit import KERNEL, Tools, src

from tmk import cockpit as C
from tmk import grown
from tmk import history as H
from tmk import layers as L
from tmk import reflex as R
from tmk import userfs as U
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.shell import LiveShell, strip_echo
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


def hist(tmp_path, journal=()):
    h = H.History(U.StateDir(str(tmp_path / "state")), ABI)
    h.start(list(journal))
    return h


def made(h, before, after, who="user", why="did it", **kw):
    """The swap from `before` to `after`, in force: the number of its change."""
    n = h.begin(who, why, before, after, **kw)
    h.finish(True)
    return n


def newest(h):
    return next((c["n"] for c in reversed(h.changes()) if not c["undone"]), 0)


# ------------------------------------------------------------------ the journals
def test_taking_a_change_back_gives_the_journal_it_came_from_in_the_same_order(tmp_path):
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
        "remove the only tool": ([a], []),
        "the same tools in another order": ([a, b], [b, a]),
    }
    for what, (before, after) in cases.items():
        h = hist(tmp_path / what, before)
        n = made(h, before, after)
        c, got, why = h.restore(after)
        assert (c["n"], got, why) == (n, before, ""), what


def test_an_undo_is_one_list_a_reorder_cannot_loop_and_an_older_change_comes_back_after_a_newer_one(tmp_path):
    hi, keep, odd = tool("hi"), tool("keep"), {"source": "z", "name": "odd", "kind": "tas", "frame": "f-odd", "usage": "odd"}
    h = hist(tmp_path, [hi, keep])
    one = made(h, [hi, keep], [keep, hi], why="removed hi; built hi")                    # only the order changed
    two = made(h, [keep, hi], [keep, hi, odd], why="built odd")
    c, got, _ = h.restore([keep, hi, odd], one)                                          # back to before change 1: both changes in one list
    assert (c["n"], got) == (one, [hi, keep])
    assert made(h, [keep, hi, odd], got, undo=one) == one and [c["undone"] for c in h.changes()] == [True, True] and newest(h) == 0
    assert h.restore(got)[2] == "no change to take back" and h.restore(got, two)[2] == f"change {two} was taken back already"
    assert h.restore(got, 9)[2] == "there is no change 9"
    h2 = hist(tmp_path / "again", [hi])
    made(h2, [hi], [hi, odd])
    made(h2, [hi, odd], [odd])
    c, got, _ = h2.restore([odd])
    assert got == [hi, odd] and json.dumps(got[1]) == json.dumps(odd)                    # the text of the line, so the bytes come back
    made(h2, [odd], got, undo=2)
    c, got, _ = h2.restore(got)
    assert (c["n"], got) == (1, [hi])


def test_a_tool_that_left_came_back_and_is_taken_back_again_is_still_there_for_the_older_changes(tmp_path):
    """A, B, A again: the first undo takes A out of the journal, and change 1 still needs its text."""
    a, b = tool("a"), tool("b")
    h = hist(tmp_path, [a])
    made(h, [a], [b])
    made(h, [b], [a])
    for live, back in (([a], [b]), ([b], [a])):
        c, got, why = h.restore(live)
        assert (got, why) == (back, "")
        made(h, live, got, undo=c["n"])
    assert newest(h) == 0


def test_a_killed_undo_whose_journal_a_rebuild_then_changed_still_comes_back(tmp_path):
    a, b, typed = tool("a"), tool("b"), tool("t")
    h = hist(tmp_path, [a])
    made(h, [a], [b])
    h.begin("user", "took back", [b], [a], undo=1)
    again = H.History(h._file.state, ABI)
    assert again.start([a, typed]) == ""
    c, got, why = again.restore([a, typed])
    assert (c["who"], got, why) == ("host", [b], "")


def test_the_record_says_who_what_and_why_and_keeps_the_web_mark(tmp_path):
    h = hist(tmp_path, [tool("a")])
    n = made(h, [tool("a")], [tool("a"), tool("w", web=True)], "brain:x", "built the tool w")
    c = h.changes()[0]
    assert (c["n"], c["who"], c["why"], c["tools"], c["web"], c["undone"]) == (n, "brain:x", "built the tool w", ["w"], True, False)
    plain = made(h, [tool("a"), tool("w", web=True)], [tool("a"), tool("w", web=True), tool("v")])
    assert not h.changes()[plain - 1]["web"]
    gone = made(h, [tool("a"), tool("w", web=True), tool("v")], [tool("a")], renamed=[("w", "x")])
    assert h.changes()[gone - 1]["renamed"] == [["w", "x"]] and h.changes()[gone - 1]["tools"] == ["w", "v"]
    assert h.restore([tool("a")])[1] == [tool("a"), tool("w", web=True), tool("v")]      # put back as it was: still web


def test_a_journal_that_changed_outside_a_swap_is_recorded_first_so_an_undo_takes_it_back_first(tmp_path):
    a, b = tool("a"), tool("b")
    h = hist(tmp_path, [a])
    assert h.record([a, b], "user", "ran tas") is None and h.record([a, b], "user", "again") is None
    assert [(c["who"], c["why"], c["tools"]) for c in h.changes()] == [("user", "ran tas", ["b"])]
    assert h.begin("user", "x", [a, b, tool("c")], [a, b], renamed=()) and [c["who"] for c in h.changes()] == ["user", "host"]


# ------------------------------------------------------------------ the file
def test_a_new_history_reads_what_the_last_one_wrote(tmp_path):
    h = hist(tmp_path, [tool("a")])
    made(h, [tool("a")], [tool("b")], "brain:x", "why")
    again = H.History(h._file.state, ABI)
    assert again.note == "" and again.changes() == h.changes() and again.restore([tool("b")])[1] == [tool("a")]
    raw = read(os.path.join(h._file.state.path, H.NAME))
    assert raw[:4] == b"TMK2" and int.from_bytes(raw[8:10], "little") == 11


def test_a_new_history_starts_from_the_tools_there_are_and_writes_nothing_until_a_change(tmp_path):
    h = hist(tmp_path, [tool("a")])
    assert h.changes() == [] and not os.path.exists(os.path.join(h._file.state.path, H.NAME))


@pytest.mark.parametrize("damage", [b"garbage", b"", L.MAGIC + b"\x00" * 10, "newer"])
def test_a_damaged_or_too_new_history_starts_again_with_a_note(tmp_path, damage):
    h = hist(tmp_path, [tool("a")])
    made(h, [tool("a")], [tool("b")])
    path = os.path.join(h._file.state.path, H.NAME)
    raw = read(path)
    write(path, raw[:4] + (255).to_bytes(2, "little") + raw[6:] if damage == "newer" else damage)
    again = H.History(h._file.state, ABI)
    assert again.note and again.changes() == []
    again.start([tool("b")])
    assert made(again, [tool("b")], [tool("c")]) == 1 and again.restore([tool("c")])[1] == [tool("b")]


def test_a_file_of_the_wrong_shape_is_refused(tmp_path):
    st = U.StateDir(str(tmp_path / "state"))
    H.JsonLayer(st, H.NAME, L.LayerType.HISTORY, ABI, lambda d: True, dict, H.SUMMARY, ()).save({"changes": [{"n": "one"}]})
    assert H.History(st, ABI).changes() == []


def test_the_oldest_change_goes_when_the_kept_tools_are_too_big_and_the_newest_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "MAX_ENTRY_BYTES", 1500)
    j = [[tool("a", str(i) * 600)] for i in range(6)]
    h = hist(tmp_path, j[0])
    for i in range(1, 6):
        made(h, j[i - 1], j[i])
    kept = [c["n"] for c in h.changes()]
    assert 5 in kept and 1 not in kept and len(kept) < 5 and h.restore(j[5])[1] == j[4]
    assert sum(len(t) for t in h._doc["entries"].values()) <= 1500
    big = hist(tmp_path / "big", [tool("a", "x" * 3000)])
    made(big, [tool("a", "x" * 3000)], [tool("a", "y")])
    assert [c["n"] for c in big.changes()] == [1] and big.restore([tool("a", "y")])[1] is not None      # the newest always stays


def test_only_the_last_changes_are_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "MAX_CHANGES", 5)
    h = hist(tmp_path, [tool("a", "0")])
    for i in range(8):
        made(h, [tool("a", str(i))], [tool("a", str(i + 1))])
    assert [c["n"] for c in h.changes()] == [4, 5, 6, 7, 8]


def test_a_change_that_cannot_be_written_is_not_kept(tmp_path, monkeypatch):
    h = hist(tmp_path, [])

    def full(doc, *a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(h._file, "save", full)
    assert h.begin("user", "x", [], [tool("a")]) is None and h.changes() == [] and h._doc["pending"] is None
    assert h.record([tool("a")], "user", "x") == "OSError"


def test_a_swap_that_did_not_happen_leaves_the_file_as_it_was(tmp_path):
    h = hist(tmp_path, [])
    made(h, [], [tool("a")])
    before = H.History(h._file.state, ABI)._doc
    assert h.begin("user", "x", [tool("a")], []) and H.History(h._file.state, ABI)._doc["pending"]
    assert h.finish(False) is None and H.History(h._file.state, ABI)._doc == before == h._doc


# ------------------------------------------------------------------ settling at the start
def test_a_pending_change_is_done_when_its_list_is_there_and_never_happened_when_it_is_not(tmp_path):
    a, b = tool("a"), tool("b")
    h = hist(tmp_path, [a])
    assert h.begin("brain:x", "evolved the tool a", [a], [b])
    again = H.History(h._file.state, ABI)
    note = again.start([b])
    assert "change 1 was installed" in note and ":undo takes it back" in note and newest(again) == 1 and again._doc["head"] == [H.digest(b)]
    never = hist(tmp_path / "n", [a])
    never.begin("user", "removed the tool b", [a], [])
    assert H.History(never._file.state, ABI).start([a]) == "" and H.History(never._file.state, ABI).changes() == []


def test_a_pending_undo_that_was_done_marks_its_changes_and_says_nothing(tmp_path):
    a, b = tool("a"), tool("b")
    h = hist(tmp_path, [a])
    made(h, [a], [b])
    h.begin("user", "took back", [b], [a], undo=1)
    again = H.History(h._file.state, ABI)
    assert again.start([a]) == "" and newest(again) == 0 and again._doc["head"] == [H.digest(a)]
    other = hist(tmp_path / "x", [a])
    made(other, [a], [b])
    other.begin("user", "took back", [b], [a], undo=1)
    assert newest(H.History(other._file.state, ABI)) == 1 and H.History(other._file.state, ABI).start([b]) == ""


def test_tools_that_changed_while_the_program_was_off_are_a_change_of_the_host(tmp_path):
    a, b = tool("a"), tool("b")
    h = hist(tmp_path, [a])
    made(h, [a], [a, b])
    again = H.History(h._file.state, ABI)
    assert again.start([tool("a", "moved"), tool("b", "moved")]) == "" and [c["who"] for c in again.changes()] == ["user", "host"]
    assert "not kept any more" in again.restore([tool("a", "moved"), tool("b", "moved")])[2]     # the old lines are gone: said, nothing is touched


def test_a_kill_after_the_journal_was_replaced_and_a_typed_tool_rebuilt_still_leaves_the_text_an_undo_needs(tmp_path):
    """The journal is the new one plus a tool that a rebuild from /src added after it: not `pending.after`, so the swap is settled as never made.
    The tool that left must still be kept for the change that records the difference."""
    old, new, typed = tool("old"), tool("new"), tool("t")
    h = hist(tmp_path, [old])
    assert h.begin("brain:x", "evolved the tool old", [old], [new])
    again = H.History(h._file.state, ABI)
    assert again.start([new, typed]) == ""
    c, got, why = again.restore([new, typed])
    assert (c["who"], got, why) == ("host", [old], "") and again._doc["pending"] is None
    assert H.History(h._file.state, ABI).restore([new, typed])[1] == [old]          # and it is on disk


def test_the_oldest_change_is_not_dropped_for_a_swap_that_then_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "MAX_ENTRY_BYTES", 1500)
    j = [[tool("a", str(i) * 300)] for i in range(7)]
    h = hist(tmp_path, j[0])
    for i in range(1, 6):
        made(h, j[i - 1], j[i])
    kept = [c["n"] for c in h.changes()]
    assert len(kept) == 2 and h.begin("user", "big", j[5], j[6]) and h.finish(False) is None
    assert [c["n"] for c in h.changes()] == kept and h.restore(j[5], kept[0])[1] == j[kept[0] - 1]       # as before the swap, in memory and on disk
    assert [c["n"] for c in H.History(h._file.state, ABI).changes()] == kept


def test_the_kept_text_is_measured_as_it_is_written_to_the_file_with_its_escapes(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "MAX_ENTRY_BYTES", 4000)
    j = [[tool("a", '"' * 400 + str(i))] for i in range(5)]       # every quote is escaped twice in the file: the text is about 4 times its length
    h = hist(tmp_path, j[0])
    for i in range(1, 5):
        made(h, j[i - 1], j[i])
    assert sum(len(json.dumps(t, ensure_ascii=False).encode()) for t in h._doc["entries"].values()) <= 4000
    assert len(h.changes()) < 4 and h.restore(j[4])[1] == j[3]


# ------------------------------------------------------------------ the cockpit
class Journal(Tools):
    """The fake runtime of the grown-command tests with a history: its edits are changes, and the real Runtime.undo runs over a swap without an engine."""

    _op = staticmethod(lambda name: contextlib.nullcontext())
    undo = Runtime.undo
    _undo_tools = Runtime._undo_tools

    def __init__(self, history, *names):
        super().__init__(*names)
        self.history = history
        history.start(self.entries)

    def _set(self, entries):
        self.entries = entries
        self.grown = {e["name"] for e in entries if "name" in e}      # a file saved with persist has a path, not a name
        self.cmds = KERNEL | self.grown

    def _journal(self):
        return copy.deepcopy(self.entries)

    def _swap(self, entries, by="host", reason=None, undo=None, renamed=()):
        n = self.history.begin(by, reason, self.entries, entries, undo, renamed)
        self._set(copy.deepcopy(entries))
        self.history.finish(True)
        return {"ok": True, "error": "", "change": n}

    def edit_tools(self, edits, by="user", reason=None):
        before = copy.deepcopy(self.entries)
        res = super().edit_tools(edits, by, reason)
        if res["ok"]:
            self.history.begin(by, reason or grown.reason(before, edits), before, self.entries, renamed=[e[1:] for e in edits if e[0] == "rename"])
            self.history.finish(True)
        return res


@pytest.fixture
def cockpit(tmp_path):
    made_ = []

    def build(*names, layers=False):
        st = U.StateDir(str(tmp_path / "cstate"))
        rt = Journal(H.History(st, ABI), *names)
        rx = R.Reflexes(st, ABI) if layers else None
        ck = C.Cockpit(rt, FakeRouter([FakeBrain("a", [])]), DirStore(tmp_path / "docs"), None, rx)
        made_.append(ck)
        return ck, rt
    yield build
    for ck in made_:
        ck.close()


def said(ck, kind="output"):
    return [e["text"] for e in ck.events() if e["type"] == kind]


def changes(ck):
    """The fact /sys/changes.json (what `:history` listed), oldest first."""
    ck.facts.forget()      # (a reading is kept for a moment)
    return json.loads(ck.facts.text("changes")[0])


def test_undo_takes_back_the_newest_change_whoever_made_it_and_history_lists_them(cockpit):
    ck, rt = cockpit("htop", "keep")
    assert ck.submit(":rm-cmd htop")["ok"] and ck.submit(":mv-cmd keep stay")["ok"]
    assert [c["n"] for c in changes(ck)] == [1, 2]
    assert ck.submit(":undo")["ok"] and said(ck)[-1].splitlines()[0] == "took back change 2: renamed the tool keep to stay" and [e["name"] for e in rt.entries] == ["keep"]
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "took back change 1: removed the tool htop" and [e["name"] for e in rt.entries] == ["htop", "keep"]
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "no change to take back"
    assert [bool(c["undone"]) for c in changes(ck)] == [True, True], changes(ck)


def test_undo_n_takes_back_change_n_and_every_one_after_it_in_one_swap(cockpit):
    ck, rt = cockpit("a", "b", "c", "d")
    for name in ("a", "b", "c"):
        assert ck.submit(f":rm-cmd {name}")["ok"]
    swaps = []
    real = rt._swap
    rt._swap = lambda *a, **k: swaps.append(a) or real(*a, **k)
    assert ck.submit(":undo 2")["ok"] and said(ck)[-1].splitlines()[:2] == ["took back change 3: removed the tool c", "took back change 2: removed the tool b"]
    assert len(swaps) == 1 and [e["name"] for e in rt.entries] == ["b", "c", "d"]
    assert ck.submit(":undo 9")["ok"] and said(ck)[-1] == "there is no change 9"
    assert not ck.submit(":undo x")["ok"] and not ck.submit(":undo 1 2")["ok"] and "usage: :undo [N]" in said(ck, "error")[-1]


def test_a_change_a_brain_made_on_a_line_that_named_nothing_is_said_and_each_kind_and_a_group_is_taken_back(cockpit):
    from test_grown_cockpit import build, remove, rename
    ck, rt = cockpit("htop", "htop2", "keep")
    ck.router.brains[0].replies = [json.dumps({"say": "ok", "actions": [a]}) for a in (remove("htop"), rename("htop2", "top"), build("keep", src("keep", "v2"), "keep"))]
    for line in ("clean up the tools I don't need", "give them better names", "make it faster"):
        assert ck.submit(line)["ok"] and said(ck)[-1].endswith(":undo takes it back")      # (nothing named: the line changed it, and the answer says how to go back)
    assert [e["name"] for e in rt.entries] == ["top", "keep"] and rt.entries[1]["source"] == src("keep", "v2")
    for back in ("replaced the tool keep", "renamed the tool htop2 to top", "removed the tool htop"):      # the newest first
        assert ck.submit(":undo")["ok"] and back in said(ck)[-1].splitlines()[0]
    assert [e["name"] for e in rt.entries] == ["htop", "htop2", "keep"] and rt.entries[2]["source"] == src("keep", "keep")
    ck.router.brains[0].replies = [json.dumps({"say": "ok", "actions": [remove("htop"), rename("htop2", "top")]})]      # a group is one change
    assert ck.submit("tidy up")["ok"] and ck.submit(":undo")["ok"] and [e["name"] for e in rt.entries] == ["htop", "htop2", "keep"]


def test_no_change_yet_is_said_in_plain_words(cockpit):
    ck, _ = cockpit()
    assert changes(ck) == []
    assert ck.submit(":undo")["ok"] and said(ck)[-1] == "no change to take back"


class Desk:
    """The apps of a desktop as far as a rename reaches them: the `run` step of each, followed like the real desktop follows it (tmk/desktop.py)."""

    def __init__(self, **runs):
        self.runs = runs

    def follow(self, follow):
        gone = {}
        for app in self.runs:
            self.runs[app], dead = follow(self.runs[app])
            for n in dead:
                gone.setdefault(n, []).append(app)
        return gone, []

    def scrub(self, drawn):
        pass

    def shutdown(self):
        pass


def test_after_an_undo_pins_apps_and_reflexes_follow_a_rename_back(cockpit):
    ck, rt = cockpit("hi", "keep", layers=True)
    ck.desktop = Desk(greet="hi -a")
    payload = {"title": "Hi", "blocks": [{"type": "button", "label": "go", "on_click": {"run": "hi -a"}}]}
    ck.store.put("/ui/greet.json", json.dumps(payload).encode())
    for _ in range(3):
        ck.reflexes.observe("say hi", ["ho"], "/", {"ho", "ls"})
        ck.reflexes.observe("keep going", ["keep"], "/", {"keep", "ls"})
    assert ck.submit(":mv-cmd hi ho")["ok"] and json.loads(ck.store.get("/ui/greet.json"))["blocks"][0]["on_click"] == {"run": "ho -a"}
    assert ck.desktop.runs == {"greet": "ho -a"}
    assert ck.submit(":undo")["ok"] and [e["name"] for e in rt.entries] == ["hi", "keep"]
    assert json.loads(ck.store.get("/ui/greet.json"))["blocks"][0]["on_click"] == {"run": "hi -a"}      # the pin runs hi again
    assert ck.desktop.runs == {"greet": "hi -a"}                                                          # so does the run step of an app
    assert [r.line for r in ck.reflexes.list()] == ["keep going"]                                         # a reflex that ran a changed tool is gone


def test_an_undo_keeps_each_file_saved_with_persist_by_count_so_the_newest_content_of_a_path_wins(cockpit):
    ck, rt = cockpit("a")
    for data in ("01", "02", "01"):
        rt._set([*rt.entries, {"kind": "wfs", "path": "/p", "data": data}])
        assert rt.history.record(rt.entries, "user", "ran persist") is None
    assert ck.submit(":undo")["ok"] and [e["data"] for e in rt.entries if e["kind"] == "wfs"] == ["01", "02", "01"]       # the third is not dropped
    assert ck.submit(":undo 1")["ok"] and [e["data"] for e in rt.entries if e["kind"] == "wfs"] == ["01", "02", "01"] and "stays" in said(ck)[-1]


def test_the_reason_of_an_undo_fits_the_manifest(cockpit):
    ck, rt = cockpit("a", "b")
    assert rt.edit_tools([("remove", "a")], reason="x" * 200)["ok"]
    swaps, real_swap = [], rt._swap
    rt._swap = lambda *a, **k: swaps.append(a) or real_swap(*a, **k)
    assert ck.submit(":undo")["ok"] and len(swaps[0][2]) == 200 and swaps[0][2].startswith("took back change 1: xxx")


def test_after_an_undo_the_pins_that_run_a_command_that_is_gone_are_named(cockpit):
    ck, rt = cockpit("keep", layers=True)
    rt._set([*rt.entries, {"kind": "tas", "name": "x", "source": src("x")}])
    assert rt.history.record(rt.entries, "user", "built the tool x") is None
    ck.store.put("/ui/greet.json", json.dumps({"title": "Hi", "blocks": [{"type": "button", "label": "go", "on_click": {"run": "x -a"}}]}).encode())
    assert ck.submit(":mv-cmd x y")["ok"] and json.loads(ck.store.get("/ui/greet.json"))["blocks"][0]["on_click"] == {"run": "y -a"}
    assert ck.submit(":undo 1")["ok"] and [e["name"] for e in rt.entries] == ["keep"]
    assert "pinned UIs that still run y, which is deleted: greet" in said(ck)[-1]       # y is gone, and so is x that it was renamed from: the pin is named


def test_a_devolve_that_removes_a_command_names_the_pins_that_run_it(cockpit):
    ck, rt = cockpit("keep", layers=True)
    rt._set([*rt.entries, {"kind": "tas", "name": "x", "source": src("x")}])
    ck.store.put("/ui/greet.json", json.dumps({"title": "Hi", "blocks": [{"type": "button", "label": "go", "on_click": {"run": "x -a"}}]}).encode())

    class Evo:
        def devolve(self, name):
            rt._set(rt.entries[:-1])
            return f"{name} is removed again"
    ck.evolution = Evo()
    assert ck.submit(":devolve x")["ok"]
    assert said(ck)[-1].startswith("x is removed again\npinned UIs that still run x, which is deleted: greet")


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
    return [read(os.path.join(r.state.code_dir, f)) if os.path.exists(os.path.join(r.state.code_dir, f)) else b"" for f in ("ext_tools.json", *names)]


def _weights(r, path):
    """What a path holds in the weights themselves (a cold engine on microkernel.bin: the file system of the user does not answer)."""
    cold = LiveShell(os.path.join(r.state.code_dir, "microkernel.bin"), os.path.join(r.state.code_dir, "microkernel.txt"))
    try:
        return strip_echo(cold.run(f"cat {path}")["stdout"])
    finally:
        cold.close()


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


def last(r):
    """The number of the newest change that is not taken back."""
    return newest(r.history)


def _other_hi(rt):
    """The journal entry of a `hi` that prints v2, built in a trial copy (the live runtime cannot build a name twice)."""
    from tmk.shadow import Shadow
    with Shadow(rt) as sh:
        s = sh.open()
        assert s.edit_tools([("build", "hi", V2)])["ok"]
        return next(e for e in s.tool_entries() if e["name"] == "hi")


def _grow_typed(r, name, src):
    """A tool the way a user grows one by hand: its source in /src, then typed tc and tas."""
    r.put_files({f"/src/{name}.c": src.encode()}, parents=True)
    assert "error" not in r.run(f"tc /src/{name}.c -n {name} -o /tmp/{name}.s")["text"].lower()
    r.run(f"tas /tmp/{name}.s")
    assert name in r.tools(), name


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_each_kind_of_change_is_taken_back_and_the_tools_file_is_the_same_byte_for_byte(rt):
    base = last(rt)
    assert [c["why"] for c in rt.history.changes()] == ["built the tool hi", "built the tool keep"] and base == 2
    start, weights = _bytes(rt), []

    def check(what, who, why, tools):
        c = rt.history.changes()[last(rt) - 1]
        assert (c["who"], c["why"], c["tools"]) == (who, why, tools), what
        assert not os.path.exists(rt.state.marker)
        got = rt.undo()
        assert got["ok"] and got["text"] == f"took back change {c['n']}: {why}", (what, got)
        assert _bytes(rt) == start, what
        weights.append(_bytes(rt, "microkernel.txt", "microkernel.bin")[1:])      # the same tools give the same weights, whatever way they came
        assert weights[-1] == weights[0], what
        assert last(rt) == base and rt.run("hi")["text"] == "v1\n" and rt.run("keep")["text"] == "keep\n", what

    assert rt.edit_tools([("build", "hi", V2, "hi")], "brain:x")["ok"] and rt.run("hi")["text"] == "v2\n"                      # a rebuild under the same name
    check("replace", "brain:x", "replaced the tool hi", ["hi"])
    assert rt.edit_tools([("remove", "hi")], "user")["ok"] and "hi" not in rt.tools()                                      # :rm-cmd
    check("remove", "user", "removed the tool hi", ["hi"])
    assert rt.edit_tools([("rename", "hi", "ho")], "user")["ok"] and rt.tools() == {"ho", "keep"}                          # :mv-cmd
    check("rename", "user", "renamed the tool hi to ho", ["hi", "ho"])
    assert rt.edit_tools([("remove", "keep")], "user")["ok"]                                                              # the last tool of the journal
    check("remove the last", "user", "removed the tool keep", ["keep"])
    assert rt.edit_tools([("remove", "hi"), ("build", "hi", V1)], "user")["ok"] and [e["name"] for e in rt.tool_entries()] == ["keep", "hi"]
    check("the same tool in another place", "user", "removed the tool hi; built the tool hi", ["hi"])                        # only the order changed
    assert rt.build("newt", NEW, by="user")["ok"] and rt.run("newt")["text"] == "new\n"                                  # :compile, a grown tool
    check("build", "user", "built the tool newt", ["newt"])
    assert rt.tools() == {"hi", "keep"}
    v2 = _other_hi(rt)
    assert rt.swap_tools([v2 if e["name"] == "hi" else e for e in rt.tool_entries()], by="brain:y", reason="evolved the tool hi")["ok"]                                       # :evolve
    check("evolve", "brain:y", "evolved the tool hi", ["hi"])


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_undo_n_takes_back_the_newer_changes_in_one_swap_and_an_undone_change_is_not_taken_back_twice(rt):
    start = _bytes(rt)
    assert last(rt) == 2 and rt.edit_tools([("build", "hi", V2, "hi")], "brain:x")["ok"] and rt.edit_tools([("build", "hi", V1)], "user")["ok"]
    n = last(rt)
    assert not rt.undo(99)["ok"] and rt.undo(n - 1)["ok"] and _bytes(rt) == start and last(rt) == 2
    assert not rt.undo(n)["ok"] and f"change {n} was taken back already" == rt.undo(n)["error"]


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_an_undo_never_loosens_trust_the_web_and_pack_tags_stay_and_a_web_change_says_so(rt):
    assert rt.edit_tools([("build", "hi", V2, "hi", {"web": True})], "brain:x")["ok"]
    assert rt.history.changes()[-1]["web"] and next(e for e in rt.tool_entries() if e["name"] == "hi")["web"]
    assert rt.edit_tools([("build", "hi", V1)], "user")["ok"] and "web" not in next(e for e in rt.tool_entries() if e["name"] == "hi")
    assert not rt.history.changes()[-1]["web"]
    assert rt.undo()["ok"] and next(e for e in rt.tool_entries() if e["name"] == "hi")["web"]            # the tool as it was: still web
    assert rt.edit_tools([("remove", "hi")], "user")["ok"] and rt.undo()["ok"]
    assert next(e for e in rt.tool_entries() if e["name"] == "hi")["web"] and rt.run("hi")["text"] == "v2\n"
    assert rt.undo()["ok"] and "web" not in next(e for e in rt.tool_entries() if e["name"] == "hi") and rt.run("hi")["text"] == "v1\n"
    assert rt.edit_tools([("build", "hi", V2, "hi", {"pack": "p"})], "user")["ok"] and rt.edit_tools([("remove", "hi")], "user")["ok"]
    assert rt.undo()["ok"] and next(e for e in rt.tool_entries() if e["name"] == "hi")["pack"] == "p"
    assert rt.undo()["ok"] and rt.undo()["ok"] and "pack" not in next(e for e in rt.tool_entries() if e["name"] == "hi")


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_a_typed_tas_and_a_persist_are_recorded_and_a_tool_typed_twice_comes_back(tmp_path):
    with Runtime(str(tmp_path / "s")) as r:
        start = [b"[]"]
        _grow_typed(r, "t", V1.replace("hi", "t"))
        assert [(c["who"], c["why"], c["tools"]) for c in r.history.changes()] == [("user", "ran tas", ["t"])]      # it was not recorded before
        assert r.undo()["ok"] and "t" not in r.tools() and _bytes(r) == start      # takes back the tas, not what came before it
        _grow_typed(r, "t", V1.replace("hi", "t"))
        once = _bytes(r)
        r.run("tas /tmp/t.s")                                                     # the same tool again: a dead copy
        assert len(r.tool_entries()) == 2 and last(r) == 3
        assert r.edit_tools([("remove", "t")])["ok"] and r.tool_entries() == []
        assert r.undo()["ok"] and len(r.tool_entries()) == 2 and r.run("t")["text"] == "v1\n"      # "in the entries twice" does not block an undo
        assert r.undo()["ok"] and _bytes(r) == once and r.undo()["ok"] and _bytes(r) == start and r.undo()["error"] == "no change to take back"
        r.put_files({"/p.txt": b"hello\n"})
        before = _bytes(r)
        assert "TMKW1" in r.run("persist /p.txt")["text"] and r.history.changes()[-1]["why"] == "ran persist"
        saved = _bytes(r)
        got = r.undo()
        assert got["ok"] and "stays" in got["text"] and _bytes(r) == saved and r.run("cat /p.txt")["text"] == "hello\n"      # the file is not lost
        assert r.undo()["error"] == "no change to take back" and before != saved
        for text in ("v1", "v2", "v1"):                                          # the same content twice: the third persist is the one that wins
            r.put_files({"/q.txt": (text + "\n").encode()})
            assert "TMKW1" in r.run("persist /q.txt")["text"]
        assert r.undo()["ok"] and _weights(r, "/q.txt") == "v1\n"                # what the weights hold, not only the journal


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
        assert H.History(r.state, ABI)._doc["pending"], target
        r = restart(r)
        assert [c["n"] for c in r.history.changes()] == [1, 2] and last(r) == 2, target     # it never happened
        assert r.run("hi")["text"] == "v1\n" and _bytes(r)[0] == old[0] and not any("change 3" in n for n in r.notes)

    monkeypatch.setattr(Runtime, "_open", lambda self: (_ for _ in ()).throw(Killed("open")))   # everything in place, the engine not yet
    with pytest.raises(Killed):
        r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")
    monkeypatch.undo()
    r = restart(r)
    assert r.run("hi")["text"] == "v2\n" and last(r) == 3 and r.history._doc["pending"] is None
    assert len(r.notes) == 1 and "change 3 was installed" in r.notes[0] and ":undo takes it back" in r.notes[0]
    assert r.undo()["ok"] and _bytes(r) == old                              # and the settled change is undone like any other

    real_finish = H.History.finish                                           # everything done, the record not yet marked
    monkeypatch.setattr(H.History, "finish", lambda self, done: (_ for _ in ()).throw(Killed("finish")))
    with pytest.raises(Killed):
        r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")
    monkeypatch.setattr(H.History, "finish", real_finish)
    r = restart(r)
    assert r.run("hi")["text"] == "v2\n" and last(r) == 4 and "change 4 was installed" in r.notes[-1]

    monkeypatch.setattr(Runtime, "_open", lambda self: (_ for _ in ()).throw(Killed("open")))   # an undo that is cut off after its files are in place
    with pytest.raises(Killed):
        r.undo()
    monkeypatch.undo()
    r = restart(r)
    assert r.run("hi")["text"] == "v1\n" and _bytes(r) == old and r.notes == [] and last(r) == 2 and r.history.changes()[3]["undone"]

    assert r.swap_tools(swap, by="brain:a", reason="evolved the tool hi")["ok"]
    kill_before("ext_tools.json")                                           # an undo that is cut off before its journal is: it never happened
    with pytest.raises(Killed):
        r.undo()
    monkeypatch.undo()
    r = restart(r)
    assert r.run("hi")["text"] == "v2\n" and last(r) == 5 and not r.history.changes()[-1]["undone"]
    assert r.undo()["ok"] and _bytes(r) == old
    r.close()


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_a_swap_that_fails_leaves_no_record_and_the_history_as_it_was(rt):
    before, changes = H.History(rt.state, ABI)._doc, rt.history.changes()
    bad = [{"kind": "tas", "name": "zz", "frame": "not a frame", "source": "x"}]
    assert not rt.swap_tools(bad)["ok"] and H.History(rt.state, ABI)._doc == before and rt.history.changes() == changes
    assert json.loads(read(os.path.join(rt.state.code_dir, "ext_tools.json"))) == [{**e, "generation": i} for i, e in enumerate(rt.tool_entries(), 1)]


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_history_unwritable_a_swap_is_refused_and_a_build_goes_in_with_a_note(tmp_path, monkeypatch):
    with Runtime(str(tmp_path / "s")) as r:
        assert r.build("hi", V1)["ok"]
        start = _bytes(r)

        def full(doc, *a, **k):
            raise OSError("disk full")
        monkeypatch.setattr(r.history._file, "save", full)
        got = r.edit_tools([("build", "hi", V2, "hi")])
        assert not got["ok"] and "could not be written" in got["error"] and _bytes(r) == start and r.run("hi")["text"] == "v1\n"
        assert r.build("keep", KEEP)["ok"] and r.run("keep")["text"] == "keep\n" and any("could not be written" in n and "keep" in n for n in r.notes)


@real
@pytest.mark.slow
@pytest.mark.xdist_group("history")
def test_a_damaged_history_is_set_aside_and_the_os_starts_with_its_tools(tmp_path):
    st = str(tmp_path / "s")
    with Runtime(st) as r:
        assert r.build("hi", V1)["ok"]
    write(os.path.join(st, H.NAME), b"garbage")
    with Runtime(st) as r:
        assert r.notes and r.run("hi")["text"] == "v1\n" and r.history.changes() == []
        assert r.build("keep", KEEP)["ok"] and r.undo()["ok"] and r.tools() == {"hi"}
