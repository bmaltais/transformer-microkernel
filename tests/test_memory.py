"""tmk.memory: facts the user told the assistant, in the shared associative layer. No engine."""
import errno
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import assoc as A
from tmk import layers as L
from tmk import manifest as MF
from tmk import memory as M
from tmk import userfs as U

H = bytes(range(32))
H2 = bytes(range(1, 33))


@pytest.fixture
def st(tmp_path):
    return U.StateDir(str(tmp_path / "s"))


def texts(mem):
    return sorted(r.text for r in mem.all())


def raw_files(st):
    return {os.path.join(r, n): Path(r, n).read_bytes() for r, _, fs in os.walk(st.path) for n in fs}


def test_the_same_address_is_replaced_and_different_facts_stay(st):
    m = M.Memory(st, H)
    assert m.tell("my editor is vim") == M.Told("new", 0, "my editor is vim", None)
    t = m.tell("my editor is emacs")
    assert (t.status, t.old) == ("replaced", "my editor is vim") and texts(m) == ["my editor is emacs"]
    assert m.answer("my editor") == "my editor is emacs" and m.answer("The editor") is None and m.answer("my editor?") == "my editor is emacs"
    m.tell("I prefer tabs over spaces")
    m.tell("I prefer spaces over tabs")                                  # the same words, a different fact
    assert texts(m) == ["I prefer spaces over tabs", "I prefer tabs over spaces", "my editor is emacs"]
    assert m.tell("I do not like tea").status == "new" and m.tell("I like tea").status == "new"


@pytest.mark.parametrize("text, subject", [
    ("my editor is vim", "my editor"), ("my editors are vim and emacs", "my editors"), ("the colour = blue", "colour"),
    ("The project is   big ", "project"), ("MY EDITOR IS vim", "my editor"),
])
def test_x_is_y_splits_on_the_first_copula(st, text, subject):
    m = M.Memory(st, H)
    m.tell(text)
    assert m.answer(subject) == " ".join(text.split())


@pytest.mark.parametrize("text", ["this is fine", "it is raining", "there is a cat", "my editor is", "is vim", "= x", "buy milk", "http://a.b/c", "colour=blue", "1+1=2", "colour =blue", "x= 5"])
def test_without_a_usable_subject_the_whole_text_is_the_address(st, text):
    m = M.Memory(st, H)
    assert m.tell(text).status == "new" and m.tell(text).status == "already" and m.answer(text) == text
    assert len(m.all()) == 1
    m.tell("this is different")                                         # two such facts do not share the pronoun's address
    assert len(m.all()) == 2 or text == "this is fine"


def test_the_first_copula_wins_and_a_repeat_is_already_known(st):
    m = M.Memory(st, H)
    m.tell("my hint is a is b")
    assert m.answer("my hint") == "my hint is a is b"
    t = m.tell("MY hint IS a is b.")
    assert t.status == "already" and t.old == "my hint is a is b" and len(m.all()) == 1   # the stored text stays


@pytest.mark.parametrize("text, why", [
    ("what is my editor?", "question"), ("", "nothing"), ("   ", "nothing"), ("x" * (M.MAX_TEXT + 1), f"at most {M.MAX_TEXT}"), ("a\x01b", "control"), ("a\x7fb", "control"),
])
def test_what_is_not_a_fact_is_refused_with_a_reason(st, text, why):
    m = M.Memory(st, H)
    with pytest.raises(ValueError, match=why):
        m.tell(text)
    assert m.all() == [] and not m.save() and not os.path.exists(os.path.join(st.path, M.NAME))


@pytest.mark.parametrize("text, secret", [
    ("my password is hunter2", "hunter2"), ("api key: abc123xyz", "abc123xyz"), ("API_KEY = abcdefgh", "abcdefgh"),
    ("my token = xyzzy1234", "xyzzy1234"), ("passphrase is correct-horse", "correct-horse"), ("the Token is 12345678", "12345678"),
    ("use sk-abcdefghijklmnopqrstuv for it", "sk-abcdefghijklmnopqrstuv"),
    ("ghp_abcdefghijklmnopqrstuvwxyz0123456789", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
    ("github_pat_11ABCDEFG0abcdefghijkl_xyz", "github_pat_11ABCDEFG0abcdefghijkl_xyz"),
    ("AKIAIOSFODNN7EXAMPLE is mine", "AKIAIOSFODNN7EXAMPLE"), ("xoxb-1234567890-abcdefghij", "xoxb-1234567890-abcdefghij"),
    ("-----BEGIN RSA PRIVATE KEY-----", "RSA PRIVATE KEY"),
])
def test_a_secret_is_refused_and_the_error_never_repeats_it(st, text, secret):
    m = M.Memory(st, H)
    with pytest.raises(ValueError, match="secret") as e:
        m.tell(text)
    assert secret not in str(e.value) and m.all() == []


@pytest.mark.parametrize("text", [
    "my token budget is 35M", "the password manager is bitwarden", "I like the sk-learn library", "my desk-lamp is blue", "ask-ai is a tool",
])
def test_ordinary_facts_pass_the_secret_check(st, text):
    assert M.Memory(st, H).tell(text).status == "new"


def test_an_observed_fact_never_replaces_one_the_user_said_but_a_user_can_pin_it(st):
    m = M.Memory(st, H)
    m.tell("my shell is fish", pinned=True)
    t = m.tell("my shell is zsh", pinned=False)
    assert (t.status, t.old) == ("kept", "my shell is fish") and m.answer("my shell") == "my shell is fish"
    m.tell("my disk is nvme", pinned=False)
    assert not next(r for r in m.all() if r.text == "my disk is nvme").pinned
    assert m.tell("my disk is nvme", pinned=True).status == "already"
    assert next(r for r in m.all() if r.text == "my disk is nvme").pinned


def test_recall_ranks_by_content_words_and_keeps_negations(st):
    m = M.Memory(st, H)
    for t in ("my editor is vim", "my shell is fish", "my editor theme is dark", "I do not like tea", "I like coffee"):
        m.tell(t)
    assert [t for _, t in m.recall("editor theme")] == ["my editor theme is dark", "my editor is vim"]
    assert m.recall("tea not")[0][1] == "I do not like tea"
    assert m.recall("zebra") == [] and len(m.recall("my", limit=2)) == 2
    first = m.recall("editor")[0]
    assert isinstance(first[0], int) and m.all()[0].text == "I like coffee"            # all(): newest first


def test_forget_erases_only_on_an_exact_hit_by_id_subject_or_whole_text(st):
    m = M.Memory(st, H)
    for t in ("my editor is vim", "my shell is fish", "my pet is a dog", "my other pet is a cat", "I like tea", "I like coffee"):
        m.tell(t)
    assert m.forget("nothing like it") == M.Forgotten(0, [], 0) and m.find("nothing like it") == M.Found([], [])
    assert m.forget("my shell") == M.Forgotten(1, ["my shell is fish", "my shell is", "my shell are", "my shell ="], 0)             # by address
    assert m.forget("My Editor Is Vim.").count == 1 and m.answer("my editor") is None                                              # by text
    i = next(r.id for r in m.all() if r.text == "I like tea")
    assert m.forget(str(i)).count == 0 and m.forget(f"  {i}", by_id=True).traces == ["I like tea"]                                # an id is for :forget ID only
    pets = m.find("pet")                                                                 # words only list candidates: nothing is erased
    assert pets.traces == [] and sorted(t for _, t in pets.candidates) == ["my other pet is a cat", "my pet is a dog"]
    assert m.forget("pet").count == 0 and m.forget("coffee").count == 0 and len(m.all()) == 3
    assert m.find("coffee").candidates == [(next(r.id for r in m.all() if r.text == "I like coffee"), "I like coffee")]
    assert m.forget(str(pets.candidates[0][0]), by_id=True).count == 1 and m.forget("9999", by_id=True).count == 0


def test_a_replaced_value_is_found_in_the_copies_by_its_whole_text_or_by_its_subject(st):
    for t in ("my editor is vim", "my editor is emacs", "my editor is nano"):              # sessions: the slots hold the older values
        m = M.Memory(st, H)
        m.tell(t)
        m.save()
    m = M.Memory(st, H)
    assert m.answer("my editor") == "my editor is nano"
    f = m.find("editor")                                                                  # words: the layer's id, and "-" for what only a copy holds
    assert f.traces == [] and f.candidates[0][1] == "my editor is nano" and sorted(f.candidates[1:]) == [("-", "my editor is emacs"), ("-", "my editor is vim")]
    assert m.find("my editor is vim").traces[0] == "my editor is vim"
    assert m.forget("my editor is vim").count == 1 and m.answer("my editor") == "my editor is nano"       # only that text goes
    files = raw_files(st)
    assert not any(b"vim" in b for b in files.values()) and any(b"emacs" in b for b in files.values())
    m2 = M.Memory(U.StateDir(st.path + "-2"), H)
    for t in ("my shell is fish", "my shell is zsh"):
        m2 = M.Memory(m2._file.state, H)
        m2.tell(t)
        m2.save()
    m2 = M.Memory(m2._file.state, H)
    assert m2.forget("my shell").count == 1 and not any(b"fish" in b or b"zsh" in b for b in raw_files(m2._file.state).values())   # by subject: all


def test_a_forget_that_finds_a_value_only_in_the_copies_says_so_by_the_count_and_a_missing_one_changes_nothing(st):
    for t in ("my editor is vim", "my editor is nano"):
        m = M.Memory(st, H)
        m.tell(t)
        m.save()
    m = M.Memory(st, H)
    junk = m._file.path + ".corrupt-1"
    Path(junk).write_bytes(b"junk")
    assert m.forget("my editor is zebra") == M.Forgotten(0, [], 0) and os.path.exists(junk)          # nothing found: nothing touched
    f = m.forget("my editor is vim")
    assert f.count == 1 and f.damaged == 1 and not os.path.exists(junk)                              # a hit deletes the damaged copies


def test_a_successful_forget_deletes_every_undecodable_slot_and_quarantined_copy(st):
    m = M.Memory(st, H)
    m.tell("my editor is zebra")
    m.tell("my shell is fish")
    m.save()
    Path(os.path.join(st.slots, "memory.tmk.2")).write_bytes(b"bad slot")
    Path(m._file.path + ".corrupt-a").write_bytes(b"junk")
    Path(m._file.path + ".corrupt-b").write_bytes(bytes(100))
    f = m.forget("my editor")
    assert f.count == 1 and f.damaged == 3 and [n for n in os.listdir(st.path) if ".corrupt-" in n] == [] and st.slot_files("memory.tmk.2") == []


def test_a_forget_that_cannot_write_leaves_the_fact_found_and_a_retry_works(st, monkeypatch):
    m = M.Memory(st, H)
    m.tell("my editor is zebra")
    m.tell("my shell is fish")
    m.save()
    m = M.Memory(st, H)
    m.tell("my editor is zebra-2")
    m.save()

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(MF, "atomic_write", full)
    with pytest.raises(OSError):
        m.forget("my editor")
    assert m.answer("my editor") == "my editor is zebra-2" and m.find("my editor").traces
    monkeypatch.undo()
    assert m.forget("my editor").count == 1 and m.answer("my editor") is None
    assert not any(b"zebra" in b for b in raw_files(st).values()) and M.Memory(st, H).answer("my shell") == "my shell is fish"


def test_forget_leaves_no_trace_in_any_file_of_the_layer_family(st):
    secret, newer = "my editor is zebra-vim 東京 \"q\"", "my editor is zebra-emacs"
    for t in (secret, newer, "my shell is fish"):                                       # three sessions: the slots hold older values
        m = M.Memory(st, H)
        m.tell(t)
        m.save()
    m = M.Memory(st, H)
    Path(m._file.path).write_bytes(Path(m._file.path).read_bytes()[:-3])                # damaged: the next load quarantines a copy
    m = M.Memory(st, H)
    assert "rejected" in m.note and [n for n in os.listdir(st.path) if ".corrupt-" in n]
    m.tell("my editor is zebra-nano")
    m.tell("my shell is fish")
    m.save()
    Path(m._file.path + ".corrupt-hand").write_bytes(b"junk " + secret.encode() + b" junk")
    assert sum(b"zebra" in b for b in raw_files(st).values()) >= 3
    assert m.forget("my editor").count == 1                                             # the address goes, so every older value goes too
    for path, raw in raw_files(st).items():
        assert b"zebra" not in raw and "東京".encode() not in raw, path
    assert os.stat(m._file.path).st_mode & 0o777 == 0o600
    again = M.Memory(st, H)
    assert texts(again) == ["my shell is fish"] and again.note == "" and again.answer("my editor") is None


def test_a_text_with_a_quote_or_backslash_is_erased_from_undecodable_copies_too(st):
    m = M.Memory(st, H)
    m.tell('the path is C:\\tmp\\"x"')
    m.save()
    Path(m._file.path + ".corrupt-1").write_bytes(b'junk {"text":"the path is C:\\\\tmp\\\\\\"x\\""} junk')
    assert b'C:\\\\tmp' in Path(m._file.path + ".corrupt-1").read_bytes()
    m.forget("path")
    assert not os.path.exists(m._file.path + ".corrupt-1")


def test_nothing_is_written_until_something_is_learned_then_it_survives_a_restart(st):
    m = M.Memory(st, H)
    assert m.note == "" and not m.save() and m.answer("x") is None and m.recall("x") == [] and m.all() == []
    assert not os.path.exists(os.path.join(st.path, M.NAME))
    m.tell("my editor is vim", pinned=False)
    m.tell("I like tea")
    assert m.save() and not m.save() and os.stat(os.path.join(st.path, M.NAME)).st_mode & 0o777 == 0o600
    again = M.Memory(st, H)
    assert texts(again) == ["I like tea", "my editor is vim"] and again.answer("my editor") == "my editor is vim"
    assert [r.pinned for r in again.all() if r.text == "my editor is vim"] == [False]


def test_a_changed_base_rom_only_restamps_the_layer(st):
    m = M.Memory(st, H)
    m.tell("I like tea")
    m.save()
    again = M.Memory(st, H2)
    assert again.note == "" and texts(again) == ["I like tea"]
    assert again.save() and L.read_layer(again._file.path, L.LayerType.MEMORY).base_abi_hash == H2


@pytest.mark.parametrize("damage", ["truncate", "other_type", "garbage"])
def test_a_damaged_file_is_quarantined_and_the_last_session_comes_back(st, damage):
    for t in ("my editor is vim", "I like tea"):                                         # slot 1 holds the first session
        m = M.Memory(st, H)
        m.tell(t)
        m.save()
    path = m._file.path
    bad = {"truncate": Path(path).read_bytes()[:70], "other_type": L.encode_layer(L.LayerType.REFLEX, b"", H), "garbage": b"nope"}[damage]
    Path(path).write_bytes(bad)
    again = M.Memory(st, H)
    assert texts(again) == ["my editor is vim"] and "rejected" in again.note and "restored rollback slot memory.tmk.1" in again.note
    assert [Path(os.path.join(st.path, n)).read_bytes() for n in os.listdir(st.path) if ".corrupt-" in n] == [bad]
    for s in [path, *st.slot_files(M.NAME)]:
        Path(s).write_bytes(b"garbage")
    nothing = M.Memory(st, H)
    assert nothing.all() == [] and "starting empty" in nothing.note


def test_a_layer_with_a_hostile_value_is_not_loaded(st):
    a = A.Assoc(8)
    a.write(A.address_of(["x"]), (), {"text": "ok", "extra": 1})                         # a shape memory never writes
    A.LayerFile(st, M.NAME, L.LayerType.MEMORY, H, 8).save(a)
    m = M.Memory(st, H)
    assert m.all() == [] and "rejected" in m.note


def test_growth_is_bounded_and_pinned_facts_survive(st):
    m = M.Memory(st, H, capacity=40)
    for n in range(2500):
        m.tell(f"the thing {n} has colour {n % 13} and size {n}", pinned=n in (3, 1000))
        m.tell(f"gadget {n % 30} is value {n}", pinned=False)                           # the same 30 addresses overwritten again and again
        assert len(m.all()) <= 40
    t = texts(m)
    assert "the thing 3 has colour 3 and size 3" in t and "the thing 1000 has colour 12 and size 1000" in t
    assert m.save() and os.path.getsize(m._file.path) < 40 * 300


def test_a_layer_full_of_pinned_facts_refuses_with_a_clear_message(st):
    m = M.Memory(st, H, capacity=4)
    for n in range(4):
        m.tell(f"fact number {n}")
    with pytest.raises(A.LayerFull, match="all 4 slots are pinned; forget one first"):
        m.tell("one more fact")
    assert len(m.all()) == 4 and m.tell("fact number 1 is replaced").status == "replaced"   # overwriting an address needs no free slot
    m.forget("fact number 0")
    assert m.tell("one more fact").status == "new"


def test_a_full_disk_on_save_keeps_the_old_file_and_the_memory_usable(st, monkeypatch):
    m = M.Memory(st, H)
    m.tell("I like tea")
    m.save()
    before = Path(m._file.path).read_bytes()
    m.tell("my editor is vim")

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(L.os, "fsync", full)
    with pytest.raises(OSError):
        m.save()
    monkeypatch.undo()
    assert Path(m._file.path).read_bytes() == before and m.answer("my editor") == "my editor is vim"
    assert m.save() and texts(M.Memory(st, H)) == ["I like tea", "my editor is vim"]


def test_exact_things_are_different_facts_not_the_same_one(st):
    m = M.Memory(st, H)
    assert m.tell("c is X").status == "new" and m.tell("c++ is X").status == "new" and len(m.all()) == 2   # two subjects
    assert m.answer("c") == "c is X" and m.answer("c++") == "c++ is X"
    for a, b in (("x is 5", "x is -5"), ("my folder is /src", "my folder is src")):                          # one subject, a new value
        m.tell(a)
        t = m.tell(b)
        assert (t.status, t.text, t.old) == ("replaced", b, a)
    assert m.tell("MY FOLDER IS src.").status == "already"                                                   # a case difference alone is no change


def test_a_colon_is_not_a_copula_and_a_condition_is_not_a_subject(st):
    m = M.Memory(st, H)
    assert m.tell("todo: a").status == "new" and m.tell("todo: b").status == "new" and len(m.all()) == 2
    for t in ("when I am tired my editor is vim", "if it rains my shell is fish", "because of x my pet is a dog", "after lunch my tea is hot",
              "before noon my tea is cold", "while away my mail is off", "unless told my city is Paris"):
        assert m.tell(t).status == "new" and m.answer(t) == t
    assert m.answer("my editor") is None and len(m.all()) == 9


def test_forgotten_carries_every_text_erased_in_any_copy(st):
    for t in ("my editor is vim", "my editor is emacs"):
        m = M.Memory(st, H)
        m.tell(t)
        m.save()
    m = M.Memory(st, H)
    f = m.forget("my editor")
    assert f.count == 1 and set(f.traces) >= {"my editor is emacs", "my editor is vim", "my editor is"}
    assert m.forget("my editor") == M.Forgotten(0, [], 0)
    m.tell("my shell is fish")                                                              # a replaced value is covered by "my shell is"
    m.tell("my shell is zsh")
    assert set(m.forget("my shell").traces) == {"my shell is zsh", "my shell is", "my shell are", "my shell ="}


def test_context_lists_ranked_facts_then_the_rest_newest_first_and_only_whole_facts(st):
    m = M.Memory(st, H)
    for t in ("my editor is vim", "my shell is fish", "I like tea", "my pet is a dog"):
        m.tell(t)
    assert [t for _, t in m.context("which editor", 1000)] == ["my editor is vim", "my pet is a dog", "I like tea", "my shell is fish"]
    assert m.context("anything", 0) == [] and [t for _, t in m.context("editor", 18)] == ["my editor is vim"]    # 17 + newline
    assert [t for _, t in m.context("editor", 36)] == ["my editor is vim", "my pet is a dog"]
    assert M.Memory(U.StateDir(st.path + "-empty"), H).context("x", 100) == []


# ---- the manifest (Issue #15)
WORDS = ["quokka", "zephyr9", "東京タワー", "ñandú"]


def test_the_manifest_says_what_the_layer_offers_and_never_a_fact_before_or_after_a_forget(st):
    for n, w in enumerate(WORDS):
        m = M.Memory(st, H)                                                 # one session each: the slots hold older values
        m.tell(f"my thing{n} is {w}")
        m.save()
    m = M.Memory(st, H)
    m.tell("my thing0 is quokka-two")
    m.save()
    path = os.path.join(st.path, M.NAME)
    head = L.read_head(path)
    man = MF.describe(head)
    assert man.summary == M.SUMMARY and man.capabilities == M.CAPABILITIES and man.generation >= 2
    assert not any(w.encode() in head.manifest for w in WORDS) and all(w.encode() in Path(path).read_bytes() for w in WORDS[1:])
    for n, w in enumerate(WORDS):
        assert m.forget(f"my thing{n}").count == 1
    for p, raw in raw_files(st).items():
        assert not any(w.encode() in raw for w in WORDS) and b"thing0" not in L.read_layer(p).manifest, p
    last = MF.describe(L.read_head(path))
    assert (last.changelog[0].proposed_by, last.changelog[0].reason) == ("host", "forgot something") and M.Memory(st, H).count() == 0
    for p in raw_files(st):
        if ".tmp." not in p:
            assert MF.describe(L.read_layer(p)) is not None, p              # every copy still has a manifest of its own body


def test_a_file_written_by_main_without_a_manifest_keeps_its_facts_and_gets_a_manifest_at_the_next_save(st):
    m = M.Memory(st, H)
    m.tell("my editor is vim")
    path = os.path.join(st.path, M.NAME)
    Path(path).write_bytes(L.encode_layer(L.LayerType.MEMORY, m._assoc.encode(), H))
    again = M.Memory(st, H)
    assert texts(again) == ["my editor is vim"] and again.note == "" and L.read_head(path).manifest == b""
    again.tell("my shell is fish")
    assert again.save() and MF.describe(L.read_head(path)).capabilities == M.CAPABILITIES and texts(M.Memory(st, H)) == ["my editor is vim", "my shell is fish"]


def test_every_way_to_use_memory_that_the_manifest_lists_is_one_the_code_has(st):
    """The examples are checked against the cockpit's own tables, so a renamed command fails here instead of lying in a prompt."""
    from tmk import cockpit as C
    from tmk import dialect

    metas = [c for c in M.CAPABILITIES if c.example.startswith(":")]
    assert {c.example for c in metas} <= set(C._META) and {c.name for c in metas} == {c.example.split()[0] for c in metas} == {
        ":remember", ":recall", ":forget", ":memory"}
    english = [c for c in M.CAPABILITIES if not c.example.startswith(":")]
    assert [c.name for c in english] == ["what is my X"]
    m = M.Memory(st, H)
    m.tell("my editor is vim")
    assert m.answer(dialect.memory_subject(english[0].example)) == "my editor is vim"      # the example question finds the fact it names


def test_full_and_would_replace_let_a_writer_that_must_not_evict_or_overwrite_decide_first(tmp_path):
    mem = M.Memory(U.StateDir(str(tmp_path / "s")), H, capacity=2)
    assert not mem.full() and not mem.would_replace("my editor is vim")
    told = mem.tell("my editor is vim")
    assert not mem.would_replace("my editor is vim") and not mem.would_replace("MY editor  is vim") and mem.would_replace("my editor is emacs")
    assert not mem.would_replace("my shell is fish")
    mem.tell("my shell is fish")
    assert mem.full()
    mem.erase(told.id)                                  # memory only: the file never held it
    assert not mem.full() and mem.answer("my editor") is None and M.Memory(U.StateDir(str(tmp_path / "s")), H).count() == 0
