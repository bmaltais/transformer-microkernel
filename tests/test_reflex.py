"""tmk.reflex: lines the brain answered the same way become reflexes of the weights' own associative layer. No engine."""
import errno
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import assoc as A
from tmk import layers as L
from tmk import manifest as MF
from tmk import reflex as R
from tmk import userfs as U

H = bytes(range(32))
H2 = bytes(range(1, 33))
KNOWN = {"ls", "cd", "pwd", "cat", "rm", "echo", "head", "grep", "wc", "mkdir", "touch", "tc", "tas", "write", "persist", "post"}


@pytest.fixture
def st(tmp_path):
    return U.StateDir(str(tmp_path / "s"))


def teach(r, line, cmds, cwd="/home", n=R.REPEATS):
    return [r.observe(line, cmds, cwd, KNOWN) for _ in range(n)]


def test_a_reflex_is_live_after_the_same_answer_three_times(st):
    r = R.Reflexes(st, H)
    assert teach(r, "show my files", ["ls"]) == [False, False, True]
    assert r.lookup("show my files", "/home", KNOWN) == ["ls"] and r.live() == 1
    assert r.lookup("show my files", "/home", KNOWN) is not r.lookup("show my files", "/home", KNOWN)   # a copy, not the stored list
    assert r.lookup("show my file", "/home", KNOWN) is None and r.lookup("my files show", "/home", KNOWN) is None


@pytest.mark.parametrize("a, b", [
    ("show the files.", "show the files"), ("show the files?", "show the files"), ("show the files!", "show the files"),
    ("Show the files?!", "show the files"), ("show a.txt.", "show a.txt"), ("show the files ?", "show the files"),
])
def test_the_key_drops_a_final_question_mark_exclamation_and_one_full_stop(a, b):
    assert R.key(a) == R.key(b) == b


@pytest.mark.parametrize("line", ["files in .", "files in ..", "files in sub/..", "files in ./", "files in sub/.", "show .."])
def test_the_key_keeps_the_dots_of_a_path(line):
    assert R.key(line) == line


def test_the_key_ignores_spacing_trailing_punctuation_and_a_leading_capital(st):
    assert R.key("  Show   my  files?! ") == "show my files" and R.key("Show My Files.") == "show My Files"
    assert R.key("LS now") == "LS now" and R.key("I want ls") == "i want ls" and R.key("...") == "..."
    r = R.Reflexes(st, H)
    teach(r, "Show my files.", ["ls"])
    assert r.lookup("show   my files", "/home", KNOWN) == ["ls"] and r.lookup("Show my Files", "/home", KNOWN) is None


def test_a_different_answer_overwrites_the_reflex_and_starts_again(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    assert r.observe("show my files", ["ls /tmp"], "/home", KNOWN) is False
    assert r.lookup("show my files", "/home", KNOWN) is None and len(r.list()) == 1 and r.list()[0].cmds == ["ls /tmp"]
    assert r.list()[0].seen == 1


def test_a_reflex_that_came_from_two_folders_works_anywhere(st):
    r = R.Reflexes(st, H)
    r.observe("show files", ["ls"], "/a", KNOWN)
    r.observe("show files", ["ls"], "/a", KNOWN)
    assert r.observe("show files", ["ls"], "/a", KNOWN) and r.lookup("show files", "/a", KNOWN) == ["ls"]
    assert r.lookup("show files", "/b", KNOWN) is None and r.list()[0].cwd == "/a"           # one folder: only there
    r.observe("show files", ["ls"], "/b", KNOWN)
    assert r.list()[0].cwd is None and r.lookup("show files", "/anywhere", KNOWN) == ["ls"]


def test_a_hit_needs_every_command_to_be_known_still(st):
    r = R.Reflexes(st, H)
    teach(r, "count words", ["cat a | wc"])
    assert r.lookup("count words", "/home", KNOWN) == ["cat a | wc"]
    assert r.lookup("count words", "/home", KNOWN - {"wc"}) is None and r.lookup("count words", "/home", KNOWN - {"cat"}) is None


def test_drop_removes_a_reflex(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    assert r.drop("Show my files?") and not r.drop("show my files") and r.lookup("show my files", "/home", KNOWN) is None and r.live() == 0


@pytest.mark.parametrize("line, cmds", [
    ("show it", ["ls"]), ("do that again", ["ls"]), ("same as before", ["ls"]), ("undo", ["ls"]), ("list the other folder", ["ls"]),
    ("show the previous files", ["ls"]), ("what is above", ["ls"]), ("do it instead", ["ls"]), ("list them", ["ls"]), ("those", ["ls"]),
    ("no, I meant the other one", ["ls"]), ("No list files", ["ls"]), ("wrong list files", ["ls"]), ("actually list files", ["ls"]),
    ("i meant list files", ["ls"]), ("list files", []), ("", ["ls"]), ("list files", ["nosuch"]), ("list files", ["ls | nosuch"]),
    ("list files", ["ls |"]), ("my password is x", ["echo hi"]), ("say hi", ["echo ghp_abcdefghijklmnopqrstuvwxyz0123"]),
    ("build the tool", ["tc a.c"]), ("verify", ["tas x"]), ("save the tool", ["persist x"]), ("poke it", ["write a 00"]),
    ("run post", ["post 1"]), ("list files", ["ls", "tc x"]), ("x " * (R.MAX_LINE // 2 + 1), ["ls"]), ("list files", ["ls"] * (R.MAX_CMDS + 1)),
    ("remove it", ["rm a.txt"]), ("clean up", ["rm a.txt"]), ("delete a.txt", ["rm a.txt"]), ("delete a.txt", ["rm a.txt b.txt"]),
    ("clean the folder", ["ls; rm a.txt"]), ("save hi", ["echo hi > out.txt"]), ("write hi to a.txt", ["echo hi > a.txt"]),
    ("note hi", ["echo hi >> log"]), ("delete files", ["rm -r a"]), ("count a.txt", ["cat a.txt | rm x"]),   # destructive: never learned
    ("list files", ["ls; > notes.txt"]), ("empty the notes", ["> notes.txt"]), ("show a.txt", ["cat a.txt>b"]),
    ("save it", ['echo "a > b" >> log']),
    ("list it", ["ls | cat | cat | cat | wc"]), ("list again", ["ls | | wc"]), ("list twice", ["cat a | wc |"]),       # a line the kernel refuses is no reflex (#59)
    ("show twice", ["cat < a < b"]), ("show nothing", ["cat <"]), ("show to nowhere", ["cat a | wc >"]), ("show both", ["| cat a"]), ("tidy the folder", ["< & cat rm notes.txt"]),      # the last one runs rm: cat is the file it reads
    ("yes", ["ls"]), ("Yes.", ["ls"]), ("yep", ["ls"]), ("yeah", ["ls"]), ("y", ["ls"]), ("ok", ["ls"]), ("okay!", ["ls"]), ("sure", ["ls"]),
    ("go", ["ls"]), ("go on", ["ls"]), ("go ahead", ["ls"]), ("continue", ["ls"]), ("next", ["ls"]), ("more", ["ls"]), ("proceed", ["ls"]),
    ("do so", ["ls"]), ("please", ["ls"]), ("the second one", ["ls"]), ("show files, that one", ["ls"]), ("one", ["ls"]),
    ("Makefile lines", ["wc Makefile"]), ("makefile lines", ["cat Makefile | wc"]),        # key() lowers the capital: two lines, one key
    ("my password for github is x", ["echo hi"]), ("token for the api = x", ["echo hi"]),
])
def test_what_is_not_learnable_is_not_learned_and_nothing_is_written(st, line, cmds):
    r = R.Reflexes(st, H)
    assert not R.learnable(line, cmds, KNOWN) and not any(teach(r, line, cmds))
    assert r.list() == [] and not r.save() and not os.path.exists(os.path.join(st.path, R.NAME))


@pytest.mark.parametrize("line, cmds", [
    ("show my files", ["ls"]), ("count a.txt", ["cat a.txt | wc"]), ("go home", ["cd /home"]), ("show a.txt", ["cat < a.txt"]),
    ("count words in a.txt", ["cat a.txt | wc", "pwd"]), ("count lines of Makefile", ["wc Makefile"]), ("count in a.txt", ["wc < a.txt"]),
    ("my token budget", ["echo hi"]), ("go home now", ["cd /home"]), ("ok go to home", ["cd /home"]), ("show the files", ["ls"]),
])
def test_what_is_learnable(line, cmds):
    assert R.learnable(line, cmds, KNOWN)


def test_a_destructive_command_is_never_learned_even_when_every_operand_is_typed(st):
    r = R.Reflexes(st, H)
    for line, cmds in (("delete a.txt", ["rm a.txt"]), ("save hi into out.txt", ["echo hi > out.txt"]), ("append hi to log", ["echo hi >> log"])):
        assert not any(teach(r, line, cmds)) and r.list() == []
    assert teach(r, "show a.txt", ["cat < a.txt"]) == [False, False, True]               # reading a file through < is not destructive


def test_an_answer_that_cannot_be_learned_drops_the_reflex_the_line_had(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    assert r.observe("show my files", ["rm a.txt"], "/home", KNOWN) is False and r.list() == []
    assert r.observe("show my files", ["ls"], "/home", KNOWN) is False and r.list()[0].seen == 1


def test_a_changed_base_rom_puts_every_reflex_on_probation(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    teach(r, "where am I", ["pwd"], n=2)
    r.save()
    again = R.Reflexes(st, H)
    assert again.note == "" and again.live() == 1
    new = R.Reflexes(st, H2)
    assert "probation" in new.note and "2 reflexes" in new.note and new.live() == 0
    assert new.lookup("show my files", "/home", KNOWN) is None
    assert new.observe("show my files", ["ls"], "/home", KNOWN) is True                 # one brain answer that agrees: live again
    assert new.observe("where am I", ["ls"], "/home", KNOWN) is False                   # one that disagrees: overwritten
    assert new.save() and L.read_layer(new._file.path, L.LayerType.REFLEX).base_abi_hash == H2
    assert R.Reflexes(st, H2).note == ""


def test_nothing_is_written_until_something_is_learned_and_a_hit_is_written_with_the_next_save(st):
    r = R.Reflexes(st, H)
    assert r.note == "" and r.lookup("x", "/", KNOWN) is None and r.live() == 0 and not r.save()
    assert not os.path.exists(os.path.join(st.path, R.NAME))
    teach(r, "show my files", ["ls"])
    assert r.save() and not r.save() and os.stat(r._file.path).st_mode & 0o777 == 0o600
    again = R.Reflexes(st, H)
    assert again.list() == [R.Row("show my files", ["ls"], "/home", 3, True)]
    again.lookup("show my files", "/home", KNOWN)
    assert again.save() and again._file.load()[0].clock > 3                             # the reinforcement was kept


def test_list_shows_rows_by_line_and_live_only_filters(st):
    r = R.Reflexes(st, H)
    teach(r, "zeta", ["pwd"])
    teach(r, "alpha", ["ls"], n=1)
    assert [x.line for x in r.list()] == ["alpha", "zeta"] and [x.line for x in r.list(live_only=True)] == ["zeta"]
    assert r.list()[0] == R.Row("alpha", ["ls"], "/home", 1, False)


def test_a_line_is_forgotten_by_its_exact_key(st):
    r = R.Reflexes(st, H)
    for line, cmds in (("show a.txt", ["cat a.txt"]), ("list the files", ["ls"]), ("where am I", ["pwd"])):
        teach(r, line, cmds)
    assert r.forget_line("  LIST the files? ") == R.Gone([], 0) and r.forget_line("List the files.") == R.Gone(["list the files"], 0)
    assert r.forget_line("show") == R.Gone([], 0) and r.forget_line("") == R.Gone([], 0) and sorted(x.line for x in r.list()) == ["show a.txt", "where am I"]


def test_forget_words_erases_every_reflex_that_shares_a_distinctive_word_with_the_forgotten_texts(st):
    r = R.Reflexes(st, H)
    for line, cmds in (("show alpha notes", ["ls"]), ("read the first page now", ["cat alpha/notes"]), ("list the files", ["ls"]),
                       ("where am I", ["pwd"]), ("open a.txt", ["cat a.txt"]), ("go to the zebra", ["cd zebra"])):
        teach(r, line, cmds)
    assert r.forget_words(["my files", "the file", "and with show list", "it is a"]).lines == []                      # only stop words and short ones
    gone = r.forget_words(["the alpha shelf is mine"])
    assert sorted(gone.lines) == ["read the first page now", "show alpha notes"]        # a command shares it too
    assert sorted(r.forget_words(["a.txt is here", "zebra"]).lines) == ["go to the zebra", "open a.txt"] and r.forget_words([]).lines == []
    assert [x.line for x in r.list()] == ["list the files", "where am I"]


def test_forget_erases_a_text_from_the_lines_and_commands_in_every_file(st):
    for n in range(3):                                                                  # sessions: the slots hold older generations
        r = R.Reflexes(st, H)
        teach(r, "show zebra files", ["ls zebra"], n=1 if n else 3)
        r.observe("where am I", ["pwd"], "/home", KNOWN)
        r.save()
    Path(r._file.path + ".corrupt-hand").write_bytes(b"junk ls zebra junk")
    assert any(b"zebra" in Path(os.path.join(a, b)).read_bytes() for a, _, fs in os.walk(st.path) for b in fs)
    assert r.forget_words(["ZEBRA"]).lines == ["show zebra files"] and r.forget_words(["nothing"]).lines == []
    for a, _, fs in os.walk(st.path):
        for b in fs:
            assert b"zebra" not in Path(a, b).read_bytes(), b
    assert [x.line for x in R.Reflexes(st, H).list()] == ["where am I"]


def test_probation_puts_every_reflex_back_to_one_agreeing_answer_from_live(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    teach(r, "where am I", ["pwd"], n=1)
    r.probation()
    assert r.live() == 0 and [x.seen for x in r.list()] == [R.REPEATS - 1, 1] and r.lookup("show my files", "/home", KNOWN) is None
    assert r.observe("show my files", ["ls"], "/home", KNOWN) is True                   # one answer that agrees
    assert r.save() and R.Reflexes(st, H).live() == 1


def test_a_damaged_file_is_quarantined_and_the_last_session_comes_back(st):
    for line in ("show my files", "where am I"):
        r = R.Reflexes(st, H)
        teach(r, line, ["ls"], n=3)
        r.save()
    Path(r._file.path).write_bytes(Path(r._file.path).read_bytes()[:70])
    again = R.Reflexes(st, H)
    assert [x.line for x in again.list()] == ["show my files"] and "restored rollback slot reflex.tmk.1" in again.note
    Path(again._file.path).write_bytes(L.encode_layer(L.LayerType.MEMORY, b"", H))        # another layer's file
    assert R.Reflexes(st, H).note.startswith("reflex.tmk rejected (layer_type MEMORY, expected REFLEX)")


def test_a_value_of_the_wrong_shape_is_not_loaded_and_is_never_written(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    next(iter(r._assoc.slots.values())).value["cmds"] = "ls"                            # a string where a list belongs
    with pytest.raises(L.LayerError):
        r.save()
    assert not os.path.exists(r._file.path)
    A.LayerFile(st, R.NAME, L.LayerType.REFLEX, H, 8).save(r._assoc)                     # a writer that did not check
    again = R.Reflexes(st, H)
    assert again.list() == [] and "rejected" in again.note


def test_growth_is_bounded(st):
    r = R.Reflexes(st, H, capacity=32)
    for n in range(1500):
        r.observe(f"do task number {n}", [f"echo {n}"], "/home", KNOWN)
        r.observe(f"do task number {n % 20}", [f"echo {n}"], "/home", KNOWN)
        assert len(r.list()) <= 32
    assert r.save() and os.path.getsize(r._file.path) < 32 * 600


def test_a_full_disk_on_save_keeps_the_old_file_and_the_reflexes_usable(st, monkeypatch):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    r.save()
    before = Path(r._file.path).read_bytes()
    teach(r, "where am I", ["pwd"])

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(L.os, "fsync", full)
    with pytest.raises(OSError):
        r.save()
    monkeypatch.undo()
    assert Path(r._file.path).read_bytes() == before and r.lookup("where am I", "/home", KNOWN) == ["pwd"]
    assert r.save() and R.Reflexes(st, H).live() == 2


def test_the_kernel_parser_names_redirect_targets_and_the_old_view_is_unchanged():
    from tmk.dialect import _kernel_stages, kernel_parse

    assert kernel_parse('echo "a b" > out.txt') == ([["echo", "a b"]], ["out.txt"], True)
    assert kernel_parse("cat a >> log | wc < in") == ([["cat", "a"], ["wc"]], ["log", "in"], True)
    assert kernel_parse("wc < in") == ([["wc"]], ["in"], False)                       # < reads: only > and >> write
    assert kernel_parse('cat > ""') == ([["cat"]], [""], True) and kernel_parse("ls &&") is None and kernel_parse("ls |") is None
    assert all(kernel_parse(seg) is None for seg in ("cat >", "ls | | wc", "| ls", "a | b | c | d | e", "cat > a > b", "cat < a < b"))     # the kernel refuses them (#59)
    assert _kernel_stages("ls > x") == ([["ls"]], True) and _kernel_stages("ls") == ([["ls"]], False) and _kernel_stages("ls |") is None


# ---- the manifest (Issue #15)
WORDS = ["quokka", "zephyr9", "東京タワー"]


def test_the_manifest_says_how_reflexes_work_and_never_a_line_or_a_command_before_or_after_a_forget(st):
    r = R.Reflexes(st, H)
    for w in WORDS:
        teach(r, f"list the {w} files", [f"ls /{w}", f"cat /{w}/a.txt"])
    r.save()
    path = os.path.join(st.path, R.NAME)
    head = L.read_head(path)
    man = MF.describe(head)
    assert man.summary == R.SUMMARY and man.capabilities == R.CAPABILITIES and (man.generation, len(man.changelog)) == (1, 1)
    assert not any(w.encode() in head.manifest for w in WORDS) and all(w.encode() in Path(path).read_bytes() for w in WORDS)
    again = R.Reflexes(st, H)
    teach(again, "list the quokka files", ["ls /quokka"])                      # a second session: the slot holds the first
    again.save()
    assert again.forget_words(["quokka zephyr9"]).lines and again.forget_line(f"list the {WORDS[2]} files").lines
    for p, raw in {os.path.join(d, n): Path(d, n).read_bytes() for d, _, fs in os.walk(st.path) for n in fs}.items():
        assert not any(w.encode() in raw for w in WORDS), p
        if ".tmp." not in p and not p.endswith(".lock"):
            assert MF.describe(L.read_layer(p)) is not None, p
    assert (MF.describe(L.read_head(path)).changelog[0].reason) == "forgot something" and R.Reflexes(st, H).list() == []


def test_a_file_written_by_main_without_a_manifest_keeps_its_reflexes_and_gets_a_manifest_at_the_next_save(st):
    r = R.Reflexes(st, H)
    teach(r, "show my files", ["ls"])
    path = os.path.join(st.path, R.NAME)
    Path(path).write_bytes(L.encode_layer(L.LayerType.REFLEX, r._assoc.encode(), H))
    again = R.Reflexes(st, H)
    assert [x.line for x in again.list(live_only=True)] == ["show my files"] and L.read_head(path).manifest == b""
    assert again.lookup("show my files", "/home", KNOWN) == ["ls"] and again.save() and MF.describe(L.read_head(path)).capabilities == R.CAPABILITIES


def test_every_way_to_use_reflexes_that_the_manifest_lists_is_one_the_code_has(st):
    """The examples are checked against the cockpit's own tables and the layer's own rules."""
    from tmk import cockpit as C
    from tmk import dialect

    by = {c.name: c for c in R.CAPABILITIES}
    assert set(by) == {":reflexes", "?line", "learning"} and by[":reflexes"].example in C._META
    asked = dialect.interpret(by["?line"].example, KNOWN)
    assert (asked.kind, asked.source, asked.text) == ("ask", "forced", R.EXAMPLE_LINE)    # the cockpit never serves a forced line from a reflex
    line = by["learning"].example
    assert line == R.EXAMPLE_LINE and str(R.REPEATS) in by["learning"].about
    r = R.Reflexes(st, H)
    assert teach(r, line, ["ls"], n=R.REPEATS) == [False] * (R.REPEATS - 1) + [True] and r.lookup(line, "/home", KNOWN) == ["ls"]
    assert not R.learnable(line, ["rm a.txt"], KNOWN) and not R.learnable(line, ["echo a > b"], KNOWN) and not R.learnable(line, ["echo a >> b"], KNOWN)
