"""tmk.trace and tmk.jsonlayer: the trace of typed turns and the JSON layer file under it. No engine."""
import os
import stat
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import jsonlayer as J
from tmk import layers as L
from tmk import manifest as MF
from tmk import trace as T
from tmk import userfs as U

H = bytes(range(32))


@pytest.fixture
def st(tmp_path):
    return U.StateDir(str(tmp_path / "s"))


def add(t, line="show the files", cmds=("ls",), cwd="/home", brain="b1", ok=True, trust=T.KEYBOARD):
    return t.add(line, cwd, list(cmds), brain, ok, trust)


def write_payload(st, payload, name=T.NAME):
    with open(os.path.join(st.path, name), "wb") as f:
        f.write(L.encode_layer(L.LayerType.TRACE, payload, H))


def stray_files(st):
    return [f for f in os.listdir(st.path) + [os.path.join("slots", f) for f in os.listdir(st.slots)] if f.startswith(T.NAME)]


# ---------------------------------------------------------------- the trace
def test_a_record_survives_a_restart_and_the_file_is_private_with_no_copy(st):
    t = T.Trace(st, H)
    assert add(t) == 0 and add(t, "list sub", ("ls sub",)) == 1 and t.save() and not t.save()
    for _ in range(3):
        add(t)
        t.save()
    back = T.Trace(st, H)
    assert back.records() == t.records() and back.note == "" and [r["id"] for r in back.records()] == [0, 1, 2, 3, 4]
    assert stat.S_IMODE(os.stat(os.path.join(st.path, T.NAME)).st_mode) == 0o600
    assert stray_files(st) == [T.NAME]       # no rollback slot, however many saves


def test_records_come_and_go_as_copies(st):
    t = T.Trace(st, H)
    add(t)
    t.records()[0]["cmds"].append("rm x")
    t.records()[0]["line"] = "changed"
    assert t.records()[0]["cmds"] == ["ls"] and t.records()[0]["line"] == "show the files"
    cmds = ["ls"]
    t.add("again", "/", cmds, "b", True, T.MODEL)
    cmds.append("rm x")
    assert t.records()[1]["cmds"] == ["ls"]


@pytest.mark.parametrize("line, cmds, trust", [
    ("x" * (T.MAX_LINE + 1), ["ls"], T.KEYBOARD),
    ("show it", ["ls"] * (T.MAX_CMDS + 1), T.KEYBOARD),
    ("show it", ["x" * (T.MAX_CMD_BYTES // 2), "y" * (T.MAX_CMD_BYTES // 2 + 1)], T.KEYBOARD),
    ("", ["ls"], T.KEYBOARD),
    ("my password is hunter2", ["ls"], T.KEYBOARD),
    ("show it", ["echo token: abc"], T.KEYBOARD),
    ("show it", ["echo sk-" + "a" * 20], T.KEYBOARD),
    ("show it", ["ls"], 4),
    ("show it", ["ls"], -1),
    ("my emoji is cut \ud83d", ["ls"], T.KEYBOARD),        # a lone surrogate (a cut emoji from a web page) cannot be written as UTF-8
    ("show it", ["echo \ude00"], T.KEYBOARD),
])
def test_what_may_not_be_stored_is_not(st, line, cmds, trust):
    t = T.Trace(st, H)
    assert t.add(line, "/", cmds, "b", True, trust) is None and t.records() == [] and not t.save()
    assert not os.path.exists(os.path.join(st.path, T.NAME))


def test_the_brains_asked_are_kept_in_order_only_when_there_were_several_and_survive_a_restart(st):
    t = T.Trace(st, H)
    t.add("one line", "/", ["ls"], "b", True, T.KEYBOARD, ("a", "b"))
    t.add("two line", "/", ["ls"], "b", True, T.KEYBOARD, ("b",))
    t.add("tri line", "/", ["ls"], "b", True, T.KEYBOARD)
    recs = t.records()
    assert recs[0]["tried"] == ["a", "b"] and recs[0]["brain"] == "b" and "tried" not in recs[1] and "tried" not in recs[2]
    recs[0]["tried"].append("x")
    assert t.records()[0]["tried"] == ["a", "b"] and t.save()          # a copy: the caller cannot change the record
    assert T.Trace(st, H).records() == t.records() and T.Trace(st, H).records()[0]["tried"] == ["a", "b"]


def test_a_line_typed_in_an_apps_bar_names_the_app_and_survives_a_restart(st):
    t = T.Trace(st, H)
    t.add("one line", "/", ["ls"], "", True, T.KEYBOARD, via="term")
    add(t, "two line")
    recs = t.records()
    assert recs[0]["via"] == "term" and "via" not in recs[1] and t.save()
    assert T.Trace(st, H).records() == recs


@pytest.mark.parametrize("via", ["", "x" * 17, 5, None])
def test_a_malformed_via_makes_the_file_damaged(st, via):
    write_doc(st, _doc(via=via))
    t = T.Trace(st, H)
    assert t.records() == [] and t.note


def _doc(**extra):
    rec = {"id": 0, "line": "show it", "cwd": "/", "cmds": ["ls"], "brain": "b", "ok": True, "corrected": False, "trust": 3, "slept": False, **extra}
    return {"next": 1, "records": [rec]}


def write_doc(st, doc):
    """The file as the layer writes it, whatever the document holds (the trace's own check is what is tested)."""
    J.JsonLayer(st, T.NAME, L.LayerType.TRACE, H, lambda d: True, T._empty, T.SUMMARY, T.CAPABILITIES, slots=False).save(doc)


def test_a_file_from_before_tried_loads_unchanged(st):
    write_doc(st, _doc())
    t = T.Trace(st, H)
    assert t.note == "" and [r["line"] for r in t.records()] == ["show it"] and "tried" not in t.records()[0]


@pytest.mark.parametrize("tried", [[], ["a"], "ab", ["a", 1], ["a", "b" * 101], ["a"] * 21, None])
def test_a_malformed_tried_makes_the_file_damaged(st, tried):
    write_doc(st, _doc(tried=tried))
    t = T.Trace(st, H)
    assert t.records() == [] and t.note


def test_a_folder_that_does_not_encode_is_refused_and_the_trace_still_saves(st):
    t = T.Trace(st, H)
    assert t.add("show it", "/\ud83d", ["ls"], "b", True, T.KEYBOARD) is None and t.add("show it", "/", ["ls"], "b\ud83d", True, T.KEYBOARD) is None
    assert add(t) == 0 and t.save()


def test_the_limits_are_allowed_exactly(st):
    t = T.Trace(st, H)
    assert t.add("x" * 400, "/", ["ls"] * 16, "b", True, T.WEB) == 0


def test_at_most_500_records_and_the_oldest_slept_goes_first(st):
    t = T.Trace(st, H)
    for i in range(500):
        add(t, f"line {i}")
    t.slept([3])
    add(t, "newest")
    ids = [r["id"] for r in t.records()]
    assert len(ids) == 500 and 3 not in ids and ids[0] == 0 and ids[-1] == 500
    add(t, "one more")
    ids = [r["id"] for r in t.records()]
    assert len(ids) == 500 and ids[0] == 1 and ids[-1] == 501           # none slept left: the oldest
    t.save()
    assert len(T.Trace(st, H).records()) == 500


def test_correct_last_marks_the_newest_record_a_brain_answered(st):
    t = T.Trace(st, H)
    assert not t.correct_last()
    add(t, "one")
    add(t, "two")
    add(t, "reflex hit", brain="")
    assert t.correct_last() and [r["corrected"] for r in t.records()] == [False, True, False]


def test_using_parses_commands_as_the_kernel_does(st):
    t = T.Trace(st, H)
    for line, cmds in [("a", ["roll 3"]), ("b", ["ls | roll | wc"]), ("c", ["cd x; roll"]), ("d", ["echo roll"]), ("e", ["cat roll.txt"]),
                       ("f", ["rollx 3"]), ("g", ['echo "a; roll"']), ("h", ["ls > roll"]), ("i", ["ls", "roll"])]:
        add(t, line, cmds)
    assert [r["line"] for r in t.using("roll")] == ["a", "b", "c", "i"]
    assert t.using("nothing") == []


def test_counts_are_by_the_reflex_key(st):
    t = T.Trace(st, H)
    for line in ["Show the files?", "show the files.", "show the files", "other"]:
        add(t, line)
    assert t.counts() == {"show the files": 3, "other": 1}


def test_forget_drops_every_record_that_shares_a_distinctive_word(st):
    t = T.Trace(st, H)
    add(t, "my editor is vim", ("cat vimrc",))
    add(t, "launch the Editor", ("ls",))
    add(t, "show vimrc", ("cat vimrc",))
    add(t, "show it", ("grep editor notes",))
    add(t, "unrelated", ("ls",))
    t.save()
    assert t.forget(["my editor is vim"]) == 3 and [r["line"] for r in t.records()] == ["show vimrc", "unrelated"]


def test_forget_is_on_disk_before_it_returns(st):
    t = T.Trace(st, H)
    add(t, "tell me about Felix the cat", ("cat felix",))
    add(t, "unrelated", ("ls",))
    t.save()
    assert b"Felix" in Path(os.path.join(st.path, T.NAME)).read_bytes()
    assert t.forget(["Felix"]) == 1
    raw = Path(os.path.join(st.path, T.NAME)).read_bytes()
    assert b"Felix" not in raw and b"felix" not in raw and [r["line"] for r in T.Trace(st, H).records()] == ["unrelated"]
    assert t.forget(["Felix"]) == 0 and t.forget([]) == 0 and t.forget([" "]) == 0


def test_forget_matches_a_text_the_tokens_mention_even_when_short(st):
    t = T.Trace(st, H)
    add(t, "open a.txt", ("cat a.txt",))
    add(t, "open b.txt", ("cat b.txt",))
    assert t.forget(["a.txt"]) == 1 and [r["line"] for r in t.records()] == ["open b.txt"]


def test_a_failed_write_forgets_nothing(st, monkeypatch):
    t = T.Trace(st, H)
    add(t, "tell me about Felix", ("ls",))
    t.save()

    def boom(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(MF, "atomic_write", boom)
    with pytest.raises(OSError):
        t.forget(["Felix"])
    assert len(t.records()) == 1
    monkeypatch.undo()
    assert t.forget(["Felix"]) == 1 and T.Trace(st, H).records() == []


def test_forget_cleans_the_file_even_when_memory_no_longer_holds_the_record(st, monkeypatch):
    t = T.Trace(st, H)
    add(t, "tell me about Felix", ("ls",))
    add(t, "unrelated", ("ls",))
    t.save()
    t.slept([0])
    assert t.prune([]) == 1                                  # dropped in memory, its save failed (disk full): the file still holds it
    assert b"Felix" in Path(os.path.join(st.path, T.NAME)).read_bytes()
    assert t.forget(["Felix"]) == 0
    assert b"Felix" not in Path(os.path.join(st.path, T.NAME)).read_bytes()


def test_forget_with_an_exact_text_drops_only_the_records_that_mention_it(st):
    t = T.Trace(st, H)
    add(t, "for the form, my salary is ninety thousand", ("ls",))
    add(t, "show the salary review", ("cat review",))
    add(t, "unrelated", ("ls",))
    t.save()
    assert t.forget([], exact=["my salary is ninety thousand"]) == 1
    assert [r["line"] for r in t.records()] == ["show the salary review", "unrelated"]
    assert b"ninety" not in Path(os.path.join(st.path, T.NAME)).read_bytes()


def test_prune_drops_slept_records_that_ran_no_grown_tool(st):
    t = T.Trace(st, H)
    add(t, "a", ("ls",))
    add(t, "b", ("roll 3",))
    add(t, "c", ("ls",))
    t.slept([0, 1])
    assert t.prune(["roll"]) == 1 and [r["line"] for r in t.records()] == ["b", "c"]
    assert t.prune([]) == 1 and [r["line"] for r in t.records()] == ["c"]
    t.save()
    assert [r["line"] for r in T.Trace(st, H).records()] == ["c"]


def test_a_damaged_file_is_deleted_and_no_copy_is_kept(st):
    t = T.Trace(st, H)
    add(t, "secret-ish line about Felix")
    t.save()
    path = os.path.join(st.path, T.NAME)
    with open(path, "r+b") as f:
        f.seek(-3, 2)
        f.write(b"zzz")
    back = T.Trace(st, H)
    assert back.records() == [] and "deleted" in back.note and not os.path.exists(path) and stray_files(st) == []


def test_copies_of_the_name_that_something_else_left_are_deleted(st):
    t = T.Trace(st, H)
    add(t)
    t.save()
    for p in (os.path.join(st.slots, T.NAME + ".1"), os.path.join(st.path, T.NAME + ".corrupt-1.2.3"), os.path.join(st.path, T.NAME + ".tmp.9")):
        Path(p).write_bytes(b"old Felix")
    back = T.Trace(st, H)
    assert stray_files(st) == [T.NAME] and "stray" in back.note and len(back.records()) == 1


def test_threads_add_while_another_reads(st):
    t = T.Trace(st, H)
    errors, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                t.records(), t.counts(), t.using("ls")
            except Exception as e:      # noqa: BLE001
                errors.append(e)
                return

    def writer(n):
        for i in range(150):
            add(t, f"line {n} {i}")
    r = threading.Thread(target=reader)
    ws = [threading.Thread(target=writer, args=(n,)) for n in range(3)]
    r.start()
    [w.start() for w in ws]
    [w.join(10) for w in ws]
    stop.set()
    r.join(10)
    ids = [x["id"] for x in t.records()]
    assert not errors and len(ids) == 450 and len(set(ids)) == 450


# ---------------------------------------------------------------- the JSON layer
def jl(st, slots, valid=lambda d: isinstance(d, dict)):
    return J.JsonLayer(st, "doc.tmk", L.LayerType.TRACE, H, valid, dict, "A test document.", (), slots=slots)


@pytest.mark.parametrize("payload", [
    b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b'{"a": 1}', b'{"b":1,"a":2}', b'{"a":1} ', b'\xff{}', b'[]', b'{"a":' + b"[" * 5000 + b"]" * 5000 + b"}",
    b"", b'{"a":1}' + b" " * (J.MAX_BYTES + 1),
])
def test_a_document_that_is_not_strictly_ours_is_damaged(st, payload):
    path = os.path.join(st.path, "doc.tmk")
    with open(path, "wb") as f:
        f.write(L.encode_layer(L.LayerType.TRACE, payload, H))
    doc, note = jl(st, slots=False).load()
    assert doc == {} and "rejected" in note and not os.path.exists(path)


def test_the_owner_decides_the_shape(st):
    jl(st, slots=False).save({"a": 1})
    doc, note = jl(st, slots=False, valid=lambda d: d == {"b": 1}).load()
    assert doc == {} and "rejected" in note


def test_save_writes_only_a_change_and_never_an_empty_document(st):
    j = jl(st, slots=True)
    assert not j.save({}) and not os.path.exists(j.path)
    assert j.save({"a": 1}) and not j.save({"a": 1}) and j.save({"a": 2})
    assert stat.S_IMODE(os.stat(j.path).st_mode) == 0o600 and jl(st, slots=True).load() == ({"a": 2}, "")


def test_a_document_that_does_not_encode_is_refused(st):
    with pytest.raises(L.LayerError):
        jl(st, slots=False).save({"a": float("nan")})
    with pytest.raises(L.LayerError):
        jl(st, slots=False).save({"a": object()})
    with pytest.raises(L.LayerError):
        jl(st, slots=False, valid=lambda d: False).save({"a": 1})


def test_with_slots_one_rollback_slot_per_session_and_a_damaged_file_comes_back(st):
    j = jl(st, slots=True)
    j.save({"v": 1})
    j.save({"v": 2})
    assert st.slot_files("doc.tmk") == []                     # the session made the file: nothing older to keep
    j2 = jl(st, slots=True)
    j2.save({"v": 3})
    j2.save({"v": 4})
    assert len(st.slot_files("doc.tmk")) == 1                 # the file as the session found it, once
    j3 = jl(st, slots=True)
    j3.save({"v": 5})
    assert len(st.slot_files("doc.tmk")) == 2
    with open(j3.path, "r+b") as f:
        f.seek(-2, 2)
        f.write(b"zz")
    doc, note = jl(st, slots=True).load()
    assert doc == {"v": 4} and "moved to" in note and "restored" in note
    assert any(".corrupt-" in f for f in os.listdir(st.path))
    assert jl(st, slots=True).load() == ({"v": 4}, "")        # the slot is the file again


def test_without_slots_no_copy_exists_ever(st):
    j = jl(st, slots=False)
    for v in range(4):
        j.save({"v": v})
    assert os.listdir(st.slots) == [] and [f for f in os.listdir(st.path) if f.startswith("doc")] == ["doc.tmk"]


def test_a_failed_write_leaves_the_previous_file(st, monkeypatch):
    j = jl(st, slots=False)
    j.save({"v": 1})
    before = Path(j.path).read_bytes()
    monkeypatch.setattr(MF, "atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(OSError):
        j.save({"v": 2})
    assert Path(j.path).read_bytes() == before


# ---------------------------------------------------------------- what each command cost (#86)
def test_the_tokens_of_each_command_are_kept_as_copies_and_survive_a_restart(st):
    t = T.Trace(st, H)
    t.add("one line", "/", ["ls", "wc2 a"], "b", True, T.KEYBOARD, tokens=[5, 1200])
    t.add("two line", "/", ["ls"], "b", True, T.KEYBOARD)
    t.add("tri line", "/", ["ls"], "b", True, T.KEYBOARD, tokens=[1, 2])      # not one for each command: not kept
    recs = t.records()
    assert recs[0]["tokens"] == [5, 1200] and "tokens" not in recs[1] and "tokens" not in recs[2]
    recs[0]["tokens"].append(9)
    assert t.records()[0]["tokens"] == [5, 1200] and t.save()
    assert T.Trace(st, H).records() == t.records()


def test_a_file_from_before_tokens_loads_unchanged_and_a_new_record_joins_it(st):
    write_doc(st, _doc())
    t = T.Trace(st, H)
    assert t.note == "" and "tokens" not in t.records()[0]
    t.add("new line", "/", ["ls"], "b", True, T.KEYBOARD, tokens=[7])
    assert t.save() and [r.get("tokens") for r in T.Trace(st, H).records()] == [None, [7]]


@pytest.mark.parametrize("tokens", [[], [1, 2], "5", [-1], [1.5], [True], [None], [T.MAX_TOKENS + 1], None])
def test_a_malformed_tokens_makes_the_file_damaged(st, tokens):
    write_doc(st, _doc(tokens=tokens))
    t = T.Trace(st, H)
    assert t.records() == [] and t.note


def _rec(trust, cmds, tokens=None):
    return {"trust": trust, "cmds": cmds, **({} if tokens is None else {"tokens": tokens})}


def test_spent_adds_up_uses_and_tokens_per_tool_from_records_that_count():
    recs = [_rec(T.KEYBOARD, ["wc2 a", "ls"], [100, 3]), _rec(T.MODEL, ["cat f | wc2; up x"], [50]), _rec(T.LOCAL, ["up y"], [7]),
            _rec(T.WEB, ["wc2 page"], [10_000]),                 # web text shaped the turn: no evidence
            _rec(T.KEYBOARD, ["wc2 old"]),                       # a record from before tokens: no figure, so no use either
            _rec(T.KEYBOARD, ["wc2x a", "echo wc2"], [4, 4])]    # another command; a word of an argument
    assert T.spent(recs, ["wc2", "up", "idle"]) == {"wc2": [2, 150], "up": [2, 57], "idle": [0, 0]}
    assert T.spent([], ["wc2"]) == {"wc2": [0, 0]} and T.spent(recs, []) == {}
