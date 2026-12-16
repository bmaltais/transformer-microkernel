"""Issue #15, part C: the profile that limits a brain (tmk/policy.py). Parsing a line is checked against the real kernel, narrowing against
a seeded random property, load() against every way a policy.tmk can be wrong, Spend against a fake clock."""
import json
import os
import random

import pytest

from tmk import layers as L
from tmk import manifest as M
from tmk import policy as P
from tmk import userfs as U
from tmk.dialect import kernel_parse
from tmk.kernel import KERNEL_BIN, builtin_names, kernel_defines
from tmk.runner import ENGINE

needs_engine = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")
H = bytes(range(32))


def fx(line, cwd="/", **kw):
    return P.line_effects(line, cwd, **kw)


def reads(line, cwd="/", **kw):
    return set(fx(line, cwd, **kw).reads)


def writes(line, cwd="/", **kw):
    return set(fx(line, cwd, **kw).writes)


# ------------------------------------------------------------------ paths
def test_norm_and_scope():
    for path, cwd, want in [("/a/b", "/", "/a/b"), ("a//b/./c/", "/x", "/x/a/b/c"), ("../..", "/a", "/"), ("/a/../../b", "/", "/b"),
                            ("", "/q", "/q"), (".", "/q/r", "/q/r"), ("/", "/q", "/"), ("//a///b", "/", "/a/b"), ("..x", "/", "/..x")]:
        assert P.norm(path, cwd) == want
    assert P.in_scope("/tmp", ["/tmp"]) and P.in_scope("/tmp/a", ["/tmp"]) and P.in_scope("/anything", ["/"])
    assert not P.in_scope("/tmpx", ["/tmp"]) and not P.in_scope("/tm", ["/tmp"]) and not P.in_scope("/", ["/tmp"])


# ------------------------------------------------------------------ the kernel's reading of a line
def test_typed_line_as_the_live_shell_keeps_it():
    assert P._typed("a\x01b\x1bc\td\x7f") == ("abc\td\x7f", False)             # control bytes but tab are dropped, DEL is not
    line, cut = P._typed("x" * 600)
    assert len(line) == 511 and cut and not P._typed("x" * 511)[1]
    assert P._typed("é" * 300)[0] == "Ã©" * 255 + "Ã"                          # bytes, not characters: 511 of them
    assert writes("touch /tmp/é") == {"/tmp/é"}                       # and a path comes back as the text it was typed as
    assert writes("touch /tm\x01p/a") == {"/tmp/a"}
    assert "longer than" in fx("touch /tmp/" + "a" * 600).opaque and not fx("touch /tmp/a").opaque


@pytest.mark.parametrize("line,want", [
    ('touch a "b c" "d;e"', [["touch", "a", "b c", "d;e"]]),
    ("touch a;touch b", [["touch", "a;touch", "b"]]),                         # ';' is a word character here: run_script splits first
    ('echo a"b c"', [["echo", "ab c"]]),                                      # a quote opens anywhere in a word
    ('echo "a"b', [["echo", "ab"]]),                                          # and the word goes on after a closing quote
    ('echo "a \\" \\\\ \\n"', [["echo", 'a " \\ \\n']]),
    ("echo 'a b' c", [["echo", "a b", "c"]]),                                 # single quotes: one word, every byte literal until the next one
    ("echo 'a\\n \\\\ \" ;|&<>#' x", [["echo", 'a\\n \\\\ " ;|&<>#', "x"]]),
    ("echo a'b c' ''", [["echo", "ab c", ""]]),                                # as `"` does; an empty pair is an empty word
    ("echo 'a' | cat 'b | c'", [["echo", "a"], ["cat", "b | c"]]),
    ('echo "it\'s" \'say "hi"\'', [["echo", "it's", 'say "hi"']]),
    ("echo a#b #c d", [["echo", "a#b"]]),
    ("echo a & b && c", [["echo", "a", "b", "c"]]),                           # '&' is a blank
    ("echo a|cat", [["echo", "a"], ["cat"]]),
    ("a b c d e f g h i j k l m n", [list("abcdefghijklmn")]),                # every word reaches the command
    ("a | b | c | d | e | f | g | h | i", [list(c) for c in "abcdefghi"]),    # no stage limit short of the line's
    ("", []), ("  \t ", []), ("# only a comment", []), ("> f", []),
])
def test_parse_words_and_stages(line, want):
    assert P._parse(line)[0] == want


@pytest.mark.parametrize("line", ["echo 'open > f", 'echo "open', "echo it's ok", 'echo a"b', "rm bob's file", "echo a # it's", 'echo "a\\" x', "echo 'a\\' x'"])
def test_a_quote_that_never_closes_refuses_the_segment_as_the_kernel_does(line):
    """run_script reads the quotes first: a segment with one open at its end runs nothing ("sh: unclosed quote"), a comment's included, and no sentence with an apostrophe is a command."""
    assert P._parse(line)[3] == P.UNCLOSED and P.refusal(line) == P.UNCLOSED
    assert not P.line_effects(line).writes and kernel_parse(line) is None
    assert P._parse("echo 'a b' \"c\" d'e'")[3] == ""


def test_every_part_of_a_chain_may_run_and_the_one_after_an_operator_may_not_have_moved_the_shell():
    """`&&` and `||` run a part on the status of the one before, which the host cannot know: each part's files count, a part behind an operator leaves the shell where it
    may still be (a `cd` there may not have run), and an operator after a `#` or in a quoted word is no operator."""
    here = {"dirs": ["/", "/d"]}
    assert writes("echo a && rm f", **here) == {"/f"} and writes("echo a || rm /d/f", **here) == {"/d/f"} and writes("rm f && rm g || rm h", **here) == {"/f", "/g", "/h"}
    assert writes("echo a && cd /d; rm f", **here) == {"/f", "/d/f"} and fx("echo a || cd /d", **here).cwd == ("/", "/d") and fx("cd /d && ls", **here).cwd == ("/d",)
    assert fx("cd /d; ls", **here).cwd == ("/d",)
    assert writes("echo a # && rm f", **here) == set() and writes('echo "a && rm f"', **here) == set()


def test_parse_redirections_like_run_line():
    def out(line):
        return P._parse(line)[1:3]

    assert out("cat a > b") == (None, "b") and out("cat a >> b") == (None, "b") and out("cat < a") == ("a", None)
    assert out("cat>b<a") == ("a", "b") and out("cat a | wc < b") == ("b", None)
    assert out('echo > ""') == (None, "") and out("echo >") == (None, None)
    assert out("echo a b c d e f g h i j k l m n o p q r s t u v w x y z A B C D E F G H I J K L M N O P Q R S T > f")[1] == "f"
    assert len(P._parse(" ".join(f"w{i}" for i in range(60)))[0][0]) == 60


def test_parse_refuses_what_the_kernel_cannot_hold_whole():
    """An empty stage and a line over LINE_MAX bytes are refused by the kernel before anything runs: no stage, no redirect, flagged. Any number of
    stages that fits the line is not (a line of 511 bytes holds 256 of them)."""
    assert P._parse("a | b | c | d")[3] == "" and len(P._parse("|".join("a" * 256))[0]) == 256
    for line in ("a | b | | e", "echo hi > /tmp/f | a | b | c | |", "a|b|c|d|", "x " * 256):
        assert P._parse(line)[:3] == ([], None, None) and P._parse(line)[3], line
    assert P._parse("a" * 511)[3] == "" and P._parse("a" * 512)[3] == P.TOO_LONG and P._parse(" " * 20 + "a" * 511)[3] == ""
    got = fx("touch /tmp/a; touch /tmp/b | touch /tmp/c | touch /tmp/d | touch /tmp/e | touch /tmp/f > /tmp/g | | touch /tmp/i; touch /tmp/h")
    assert set(got.writes) == {"/tmp/a", "/tmp/h"} and not got.opaque and not fx("a | b | | e").code    # nothing of the refused segment ran
    assert "refuses" in fx("a " * 300).opaque
    assert "refuses" in P.quiet_problem("a | b | | e")


@pytest.mark.parametrize("line, why", [
    ("echo a | | cat", P.EMPTY_STAGE), ("echo a |", P.EMPTY_STAGE), ("| echo a", P.EMPTY_STAGE), ("|", P.EMPTY_STAGE), ("a | > f | b", P.EMPTY_STAGE),
    ("a | b | c | d | e | f | g | h |", P.EMPTY_STAGE),
    ("echo a >", P.NO_FILE), ("echo a > | b", P.NO_FILE), ("cat <", P.NO_FILE), ("cat < > f", P.NO_FILE), ("echo a > # x", P.NO_FILE), ("echo >>", P.NO_FILE),
    ("echo a > x > y", "more than one > in a line"), ("echo a > x >> y", "more than one > in a line"), ("cat < x < y", "more than one < in a line"),
])
def test_a_line_the_shell_cannot_carry_out_as_written_is_refused_whole(line, why):
    """An empty stage, a redirect with no file name, a second > or <: no stage, no effect."""
    assert P._parse(line) == ([], None, None, why) and P.refusal(line) == why
    assert fx(f"touch /tmp/a; {line}; touch /tmp/b").writes == ("/tmp/a", "/tmp/b")     # the other parts of a line still run
    assert P.quiet_problem(line) == "the kernel refuses the line"


@pytest.mark.parametrize("line", ["cat < a | wc > b", "cat < a > b", "cat >> b < a", "echo a | cat | cat > f", "> f", "echo > \"\"", "a|b|c|d", "echo a &", "echo > & f"])
def test_what_the_shell_carries_out_as_written_is_not_refused(line):
    assert P.refusal(line) == ""


def test_the_most_words_a_line_holds_is_what_the_kernel_has_room_for():
    """The kernel keeps every word of a line of LINE_MAX bytes in ARGCAP / 2 slots (+ one 0 per stage) and ARGCAP bytes of text:
    nothing a line can say needs more, whatever the quoting, so no word is ever dropped."""
    r, most, kept = random.Random(7), 0, 0
    pieces = ["a", "b", '""', '"a"', '"a b"', ' ', ' ', '\t', '>', '>>', '<', '|', '&', '#', 'ab', '"x"y', '\\', '"\\""']
    for _ in range(4000):
        line = "".join(r.choice(pieces) for _ in range(r.randint(1, 400)))[:P.LINE_MAX]
        stages, *_, refused = P._parse(line)
        assert refused != P.TOO_LONG
        kept += not refused
        most = max(most, sum(map(len, stages)))
        # one NUL per word and redirect target: they need no more bytes than the line has
        assert sum(len(w) + 1 for st in stages for w in st) <= P.ARGCAP
    assert most <= P.ARGCAP // 2 and kept > 500     # the operators are frequent in these lines, and a line that misuses one is refused
    assert len(P._parse(" ".join("a" * 256))[0][0]) == 256 and P._parse(" ".join("a" * 256))[3] == ""    # 511 bytes: 256 words
    assert len(P._parse(" ".join(['""'] * 168))[0][0]) == 168 and len(P._parse('""' * 255)[0][0]) == 1      # glued, empty pairs are one word


def test_the_kernels_own_limits_are_read_from_its_source():
    assert (P.ARGCAP, P.LINE_MAX) == (512, 511)
    assert kernel_defines()["MAXSTAGE"] >= P.ARGCAP // 2    # a line of LINE_MAX bytes holds at most ARGCAP / 2 stages ("a|a|..."): the kernel has room for all of them


# ------------------------------------------------------------------ what each command opens
@pytest.mark.parametrize("line,r,w", [
    ("cat a b", {"/a", "/b"}, set()), ("cat", set(), set()), ("ls", set(), set()), ("ls /x/y", set(), set()),
    ("ls a b", set(), set()), ("stat a b", set(), set()), ("wc a b", {"/a"}, set()), ("wc", set(), set()),
    ("grep pat f g", {"/f"}, set()), ("grep pat", set(), set()), ("grep", set(), set()),
    ("head f", {"/f"}, set()), ("head -n 3 f", {"/f"}, set()), ("head -n 3", set(), set()), ("head -n", {"/-n"}, set()),
    ("tr a b f", {"/f"}, set()), ("tr a b", set(), set()), ("tr a f", set(), set()),
    ("persist a b", {"/a", "/b"}, set()), ("tas src.s", {"/src.s"}, set()),
    ("mkdir a b", set(), {"/a", "/b"}), ("rm a -rf", set(), {"/a", "/-rf"}), ("rm -r a b", set(), {"/a", "/b"}), ("rm -r", set(), set()), ("rm -rf a", set(), {"/-rf", "/a"}), ("rm a -r", set(), {"/a", "/-r"}), ("touch a", set(), {"/a"}),
    ("write f 6869", set(), {"/f"}), ("write -a f 6869", set(), {"/f"}), ("write f", set(), set()), ("write -a f", set(), set()),
    ("write f 68 69", set(), set()), ("write -a", set(), set()),
    ("tc a.c -o o", {"/a.c"}, {"/o"}), ("tc a.c o", {"/a.c"}, {"/o"}), ("tc a.c -n foo -o o", {"/a.c"}, {"/o"}),
    ("tc a.c -o o -n foo", {"/a.c"}, {"/o"}), ("tc a.c -n foo", set(), set()), ("tc a.c -o", {"/a.c"}, {"/-o"}),
    ("tc a.c -n", {"/a.c"}, {"/-n"}), ("tc a.c", set(), set()), ("tc", set(), set()), ("tc a.c x y", {"/a.c"}, {"/y"}),
    ("echo a > o", set(), {"/o"}), ("cat < i", {"/i"}, set()), ("cat < i > o", {"/i"}, {"/o"}), ("echo a | cat > o", set(), {"/o"}),
    ("echo a > o | cat", set(), {"/o"}), ("echo a | cat < i", {"/i"}, set()),     # '<' belongs to stage 0, whatever stage 0 does with it
    ("echo a; touch b # ; rm c", set(), {"/b", "/c"}), ("echo a # ; rm c", set(), {"/c"}),   # run_script splits at ';' inside a comment
    ("pwd; ps; uname; help; wait; post; echo x y", set(), set()),
])
def test_what_each_builtin_opens(line, r, w):
    got = fx(line)
    assert (set(got.reads), set(got.writes)) == (r, w), line
    assert not got.opaque


def test_every_builtin_of_the_kernel_is_modelled():
    assert set(builtin_names()) <= P.BUILTINS and not P.BUILTINS - set(P._OPS)
    assert set(P._OPS) <= P.BUILTINS


def test_json_reads_the_file_it_names_and_nothing_for_its_standard_input():
    assert reads("json /home/wx.json a.b 0", "/") == {"/home/wx.json"} and not writes("json wx.json a", "/home")
    assert reads("json wx.json a", "/home") == {"/home/wx.json"} and reads("cat /home/f | json - a.b") == {"/home/f"} and not fx("json - a").opaque


def test_a_builtin_nobody_modelled_is_opaque(monkeypatch):
    monkeypatch.setattr(P, "BUILTINS", P.BUILTINS | {"rev"})
    assert "not modelled" in fx("rev f").opaque


# ------------------------------------------------------------------ code, tools, the current folder
def test_code_tools_and_unknown_commands():
    assert fx("tas x.s").code and fx("persist f").code and fx("cat a | tas x").code and fx("echo a; tas").code
    assert fx("nosuch").code and fx("cat a | nosuch").code and not fx("cat a | wc").code
    assert not fx("grow", tools=["grow"]).code and fx("grow x", tools=["grow"]).opens and not reads("grow x", tools=["grow"]) and not writes("grow x", tools=["grow"])
    assert writes("grow x > o", tools=["grow"]) == {"/o"}
    assert not fx("cat", tools=["cat"]).code and reads("cat", tools=["cat"]) == set()      # a builtin comes first
    assert fx('"tas" x').code                                                    # quoted, the host does not see it; the kernel runs it


def test_host_view_of_code_is_covered():
    """EvolvingShell splices a TMKS1/TMKW1 frame found anywhere in the output of a line whose segment *looks* like tas or persist. Whatever
    its reading says, `code` says too: a fake frame cat'ed from a file must not slip through a profile that cannot build."""
    from tmk.evolve import EvolvingShell
    lines = ["tas x", "cat f; tas", "cat f | tas x", 'echo "| tas y"', "echo a|persist f", 'cat f; echo "a | persist"', "echo tas",
             "ls; pwd",
             "tas x > o", "cat f > g; persist g", "x\x0btas", 'echo "x" ;tas', "cat\ttas", "echo a | tas | cat"]
    for line in lines:
        if set(EvolvingShell._segment_cmds(line)) & set(P.CODE):
            assert fx(line).code, line


def test_splice_is_what_the_kernel_or_the_host_reads_as_tas_or_persist():
    """`splice` = a frame in the output may be spliced: the kernel runs tas or persist (quotes included), or EvolvingShell._segment_cmds
    reads one. A typo or a grown tool is `code` (the evolver may grow it) but cannot splice a frame."""
    for line in ("tas x.s", "persist f", "cat a | tas x", "echo a; tas", '"tas" x', 'echo "| tas y"', "echo a|persist f", "cat f; echo a | persist",
                 'echo x ;tas', "echo a | tas | cat", "tas x > o", "cat f > g; persist g", 'cat "a;b"; persist f', "'tas' x", "echo 'a;b'; 'persist' f"):
        assert fx(line).splice, line
    for line in ("nosuch", "cat a | nosuch", "echo tas", "ls; pwd", "cat tas", "echo persist > f", "grow x", "cat\ttas", "x\x0btas"):
        assert not fx(line, tools=["grow"]).splice, line
    assert fx("nosuch").code and not fx("nosuch").splice and fx("tas x").code and not fx("cat a | wc").code


def test_splice_covers_the_hosts_own_reading():
    from tmk.evolve import EvolvingShell
    for line in ["tas x", "cat f; tas", 'echo "| tas y"', "echo a|persist f", 'cat f; echo "a | persist"', "x\x0btas", 'echo "x" ;tas',
                 "cat\ttas", "echo a | tas | cat", "echo a ; \"tas\" b", 'echo "a;tas"', "cat f |\ttas"]:
        if set(EvolvingShell._segment_cmds(line)) & set(P.CODE):
            assert fx(line).splice, line


def test_cd_moves_when_the_folder_is_there_and_stays_when_it_is_not():
    assert fx("cd /tmp").cwd == ("/", "/tmp") and fx("cd /").cwd == ("/",) and fx("cd").cwd == ("/",)
    assert fx("cd /tmp", dirs={"/tmp"}).cwd == ("/tmp",) and fx("cd /nope", dirs={"/tmp"}).cwd == ("/",)
    assert fx("cd /tmp; cd /nope", dirs={"/tmp"}).cwd == ("/tmp",)
    assert fx("cd /tmp; cd ..", dirs={"/tmp"}).cwd == ("/",) and fx("cd ..", "/a/b", dirs={"/a/b", "/a"}).cwd == ("/a",)
    assert fx("cd x", "/tmp", dirs={"/tmp"}).cwd == ("/tmp",) and fx("cd .", "/tmp").cwd == ("/tmp",)
    assert fx("mkdir /n; cd /n", dirs=set()).cwd == ("/", "/n")                       # the mkdir may have worked
    assert fx("rm /n; cd /n", dirs={"/n"}).cwd == ("/", "/n")                          # and the rm may have
    assert fx("cd /tmp < nofile", dirs={"/tmp"}).cwd == ("/", "/tmp") and fx("cd /tmp > /x/y", dirs={"/tmp"}).cwd == ("/", "/tmp")
    assert fx("cd /tmp | cat < nofile", dirs={"/tmp"}).cwd == ("/", "/tmp")             # a '<' that fails ends the line before any stage
    assert fx("cd /tmp > o | cat", dirs={"/tmp"}).cwd == ("/tmp",)                      # a '>' belongs to the last stage only
    assert fx("cd /tmp | touch f").writes == ("/f", "/tmp/f")                           # stages run one after another, the cd stays
    assert fx("touch f", "/", dirs=None).writes == ("/f",) and fx("touch f", ["/a", "/b"]).writes == ("/a/f", "/b/f")
    assert fx("cd /tmp", dirs={"/tmp"}).listed == ("/tmp",) and fx("cd /tmp").reads == ()   # looking for a folder reads no content
    assert fx("echo a > o; cd /tmp; touch f", dirs={"/tmp"}).writes == ("/f".replace("/f", "/o"), "/tmp/f")


def test_a_chain_of_cds_that_may_fail_is_not_followed_for_ever():
    got = fx("; ".join(f"cd d{i}" for i in range(40)))
    assert got.cwd == ()                                    # 2**40 places are not followed: the place is not known
    assert "not known" in fx("touch f", ()).opaque and writes("touch /abs", ()) == {"/abs"}


def test_removing_the_folder_one_stands_in_loses_the_place():
    """The kernel frees the inode; the next mkdir takes it, and the shell stands in a folder of the same number."""
    for line in ("rm /tmp/d", "rm .", 'rm ""', "rm ../d", "rm /tmp/d/", "rm /tmp/./d"):
        got = fx(line + "; mkdir /home/z; touch f", "/tmp/d")
        assert got.cwd == () and "not known" in got.opaque and "/tmp/d/f" not in got.writes and "/home/z/f" not in got.writes, line
    assert fx("rm /", "/").cwd == ("/",) and fx("rm /tmp/other", "/tmp/d").cwd == ("/tmp/d",)


def test_rm_r_removes_what_is_below_too():
    """`rm -r /tmp` frees the folder one stands in below it, and no folder under it exists afterwards (so a `cd` there is not known to move)."""
    got = fx("rm -r /tmp; mkdir /home/z; touch f", "/tmp/d")
    assert got.cwd == () and "not known" in got.opaque and fx("rm /tmp/other", "/tmp/d").cwd == ("/tmp/d",)
    assert fx("rm -r /tmp; cd /tmp/d", "/", dirs={"/tmp", "/tmp/d"}).cwd == ("/", "/tmp/d")      # still maybe: the folder may not have been there to remove
    assert fx("cd /tmp/d", "/", dirs={"/tmp", "/tmp/d"}).cwd == ("/tmp/d",)
    assert writes("rm -r /x") == {"/x"} and writes("rm -r a b", "/d") == {"/d/a", "/d/b"} and writes("rm -r") == set() and writes("rm a -r", "/") == {"/a", "/-r"}
    assert not P.in_scope("/", ("/home",)) and all(P.in_scope(w, ("/home",)) for w in writes("rm -r /home/a/b"))      # a scope that holds X holds all under it


# ------------------------------------------------------------------ the policy decides
STRICT = P.effective(P.STRICT)


@pytest.mark.parametrize("line,ok", [
    ("echo a > /tmp/x", True), ("cat /etc/x > /tmp/x", True), ("echo a > /tmp/../etc/x", False), ("echo a > /tmpx", False),
    ("touch /tmp/./a/../../home/b", True), ("touch /home/../b", False), ("cd /tmp; touch f", False), ("touch /notes /memory/a", True),
    ("mkdir /tmp /home", True), ("rm /", False), ("rm -r /tmp/x", True), ("rm -r /", False), ("rm -r /etc", False), ("rm -r /tmp/../etc", False), ("cat a < /x > /tmp/c", True), ("write /etc 68", False), ("tc /s.c -o /tmp/o", True),
    ("tc /tmp/s.c -o o", False), ("tas /tmp/a.s", False), ("persist /tmp/a", False), ("nosuch", False), ("echo tas", True),
    ("touch " + "a" * 600, False),
])
def test_strict_profile(line, ok):
    if ok:
        assert P.check_line(STRICT, line).writes is not None
    else:
        with pytest.raises(P.Denied):
            P.check_line(STRICT, line)


def test_denied_says_what_and_where():
    with pytest.raises(P.Denied, match=r"strict: it may write '/etc/x', outside /home /memory /notes /tmp"):
        P.check_line(STRICT, "echo a > /etc/x")
    with pytest.raises(P.Denied, match="may not build"):
        P.check_line(STRICT, "tas /tmp/a.s")
    with pytest.raises(P.Denied, match="cannot be checked: a relative path"):
        P.check_line(STRICT, "touch f", ())
    with pytest.raises(P.Denied, match=r"and 3 more"):
        P.check_line(STRICT, "touch /a /b /c /d / e")
    narrow_read = P.Policy("r", "reads /pub only", ("/pub",), ("/",), "off", None, True, True, True, None, None, None)
    with pytest.raises(P.Denied, match="read '/etc/p', outside /pub"):
        P.check_line(narrow_read, "cat /etc/p")
    with pytest.raises(P.Denied, match="read '/'"):
        P.check_line(narrow_read, "grow x", tools=["grow"])                               # a grown tool reads anything
    assert P.check_line(narrow_read, "cat /pub/a > /anywhere/b").reads == ("/pub/a",)


def test_dev_profile_allows_what_tmk_os_does_today():
    dev = P.effective(P.DEV)
    for line in ("rm /tmp/../x", "tas a; persist b; nosuch", "touch " + "a" * 600, "grow x", "touch f", "cat a | wc > /home/o"):
        assert P.check_line(dev, line, tools=["grow"]) is not None
    assert P.check_line(dev, "touch f", ()).opaque                                        # nothing is refused, even what cannot be known


# ------------------------------------------------------------------ narrow, as a property
POOL = ["/", "/tmp", "/tmp/a", "/tmp/a/b", "/home", "/home/u", "/notes", "/memory", "/tmpx"]
PROBES = ["/", "/tmp", "/tmp/a", "/tmp/a/b/c", "/tmp/z", "/tmpx/q", "/home/u/f", "/home/v", "/notes/n", "/memory", "/etc", "/x/y"]
HOSTS = ["a.example", "b.example", "c.example", "localhost"]


def rand_policy(r, i=0):
    net = r.choice(P.NETS)
    return P.Policy(
        f"p{i}", "random", r.sample(POOL, r.randint(0, 3)), r.sample(POOL, r.randint(0, 3)), net,
        r.sample(HOSTS, r.randint(0, 3)) if net == "allowlist" else None, r.random() < .5, r.random() < .5, r.random() < .5,
        r.choice([None, 1, 5, 100]), r.choice([None, 0, 3, 200]), r.choice([None, 0, 0.5, 2, 10.0]),
        r.choice([None, 0, 4096, 10**9]), r.choice([None, 0, 10, 10_000]), self_calls=r.choice([0, 0, 3, 10, P.SELF_CALLS_MAX]))


def hosts_ok(p, host):
    """The oracle of the property test: may a brain fetch from this host under `p` (the production check is net.on_allowlist)."""
    h = P._host(host)
    return h is not None and (p.net == "public" or (p.net == "allowlist" and h in (p.hosts or ())))


def effect(p):
    d = p.to_dict()
    d.pop("name"), d.pop("summary")
    return d


def lows(a, b):
    return b if a is None else a if b is None else min(a, b)


def test_narrow_is_the_meet_of_both_sides():
    r = random.Random(15)
    for _ in range(400):
        a, b = rand_policy(r, 1), rand_policy(r, 2)
        n = a.narrow(b)
        assert effect(n) == effect(b.narrow(a))                                   # commutative in effect
        assert effect(n.narrow(b)) == effect(n.narrow(a)) == effect(n) == effect(n.narrow(n))   # idempotent, and nothing left to take off
        assert effect(a.narrow(a)) == effect(a) and effect(P.effective(a)) == effect(a)
        c = rand_policy(r, 3)
        assert effect(a.narrow(b).narrow(c)) == effect(a.narrow(b.narrow(c)))
        for probe in PROBES:                                                      # never wider than either side, and no narrower than both
            for scope in ("read", "write"):
                both = P.in_scope(probe, getattr(a, scope)) and P.in_scope(probe, getattr(b, scope))
                assert P.in_scope(probe, getattr(n, scope)) == both
        for h in HOSTS + ["d.example", "A.EXAMPLE."]:
            assert hosts_ok(n, h) == (hosts_ok(a, h) and hosts_ok(b, h))
        assert (n.remote_brains, n.offload, n.build) == tuple(x and y for x, y in zip(
            (a.remote_brains, a.offload, a.build), (b.remote_brains, b.offload, b.build), strict=True))
        assert (n.turn_tokens, n.brain_calls, n.brain_cost) == (lows(a.turn_tokens, b.turn_tokens), lows(a.brain_calls, b.brain_calls),
                                                                lows(a.brain_cost, b.brain_cost))
        assert P.NETS.index(n.net) == min(P.NETS.index(a.net), P.NETS.index(b.net))
        assert (n.fs_bytes, n.fs_files) == (lows(a.fs_bytes, b.fs_bytes), lows(a.fs_files, b.fs_files))
        assert n.self_calls == min(a.self_calls, b.self_calls)


def test_ceiling_and_the_profiles():
    assert effect(P.effective(P.STRICT)) == effect(P.STRICT) and P.effective(P.STRICT).name == "strict"
    assert (P.STRICT.write, P.STRICT.net, P.STRICT.hosts, P.STRICT.build, P.STRICT.offload, P.STRICT.turn_tokens, P.STRICT.brain_calls) == (
        ("/home", "/memory", "/notes", "/tmp"), "allowlist", None, False, False, 10_000_000, 200)
    assert (P.OFFLINE.net, P.OFFLINE.remote_brains, P.OFFLINE.offload) == ("off", False, False) and P.OFFLINE.build
    assert effect(P.replace(P.DEV, self_calls=P.SELF_CALLS_MAX)) == effect(P.CEILING) and set(P.PROFILES) == {"dev", "strict", "offline"}
    assert P.STRICT.narrow(P.OFFLINE).net == "off" and P.STRICT.narrow(P.OFFLINE).hosts is None
    assert P.STRICT.hosts is None and P.STRICT.narrow(P.replace(P.STRICT, hosts=["a.example"])).hosts == ("a.example",)
    assert P.replace(P.STRICT, hosts=["B.example", "a.example"]).hosts == ("a.example", "b.example")
    assert P.DEV.net == "public" and P.DEV.hosts is None and P.OFFLINE.hosts is None


@pytest.mark.parametrize("kw", [
    {"read": "/"}, {"read": ["tmp"]}, {"write": ["/a/../b"]}, {"write": ["/a/."]}, {"read": [1]}, {"net": "lan"}, {"hosts": ["x"]},
    {"net": "allowlist", "hosts": ["http://x"]}, {"net": "allowlist", "hosts": "x"},
    {"net": "allowlist", "hosts": ["*.x"]}, {"build": 1}, {"offload": "yes"}, {"turn_tokens": 0}, {"turn_tokens": 1.5},
    {"brain_calls": -1}, {"brain_calls": True}, {"brain_cost": float("nan")}, {"brain_cost": -0.1}, {"brain_cost": "1"},
    {"fs_bytes": -1}, {"fs_files": 1.5}, {"fs_bytes": True}, {"fs_files": "9"},
    {"name": ""}, {"name": "x" * 65}, {"summary": "a\nb"}, {"summary": "x" * 241}, {"name": 3},
])
def test_a_malformed_profile_is_refused(kw):
    with pytest.raises(P.PolicyError):
        P.replace(P.DEV, **kw)


def test_scopes_are_canonical():
    p = P.replace(P.DEV, read=["/b/", "/a//x", "/a", "/b/c", "/a"], write=[])
    assert p.read == ("/a", "/b") and p.write == ()


# ------------------------------------------------------------------ policy.tmk
def test_mount_and_load_roundtrip(tmp_path):
    assert P.load(tmp_path) == (P.DEV, None)
    for name in ("strict", "offline", "dev"):
        assert P.mount(tmp_path, name, H) == P.PROFILES[name]
        assert P.load(tmp_path) == (P.PROFILES[name], None)
    head = L.read_head(tmp_path / "policy.tmk")
    man = M.describe(head)
    assert head.layer_type == L.LayerType.POLICY and man.generation == 3
    assert [c.name for c in man.capabilities] == list(P._ABOUT) and {c.kind for c in man.capabilities} == {"limit"}
    assert man.changelog[0].proposed_by == "user" and "dev" in man.changelog[0].reason and man.summary == P.DEV.summary
    P.mount(tmp_path, P.STRICT, H)
    assert [c.example for c in M.describe(L.read_head(tmp_path / "policy.tmk")).capabilities][:3] == [
        "read: /", "write: /home /memory /notes /tmp", "net: allowlist"]
    before = (tmp_path / "policy.tmk").read_bytes()
    P.mount(tmp_path, P.STRICT, H)
    assert (tmp_path / "policy.tmk").read_bytes() == before                          # nothing changed: no write


def test_mount_takes_a_state_dir_a_policy_file_or_json(tmp_path):
    from tmk.userfs import StateDir
    state = StateDir(tmp_path / "st")
    custom = P.replace(P.STRICT, name="mine", hosts=["a.example"], brain_cost=1.5)
    (tmp_path / "mine.json").write_bytes(custom.body())
    assert P.mount(state, str(tmp_path / "mine.json"), H) == custom and P.load(state) == (custom, None)
    assert P.mount(tmp_path / "other", str(state.path + "/policy.tmk"), H) == custom      # another state dir's policy.tmk
    assert P.load(tmp_path / "other") == (custom, None)
    for bad in ("nope", str(tmp_path / "missing.json"), str(tmp_path), 7):
        with pytest.raises(P.PolicyError):
            P.mount(tmp_path / "x", bad, H)
    (tmp_path / "junk.json").write_bytes(b'{"read": ["/"]}')
    with pytest.raises(P.PolicyError, match="unknown|missing"):
        P.mount(tmp_path / "x", str(tmp_path / "junk.json"), H)
    assert not (tmp_path / "x" / "policy.tmk").exists()                                 # a refused mount writes nothing


def forge(state, body, flags=0, layer_type=L.LayerType.POLICY, with_manifest=True):
    """A policy.tmk with this body, through the real writer, so only the body is wrong."""
    path = os.path.join(state, "policy.tmk")
    if layer_type == L.LayerType.POLICY and with_manifest:
        M.commit(path, layer_type, body, H, M.Change("user", "forged", "forged", ()))
    else:
        L.write_layer(path, layer_type, body, H)


def good(**kw):
    d = P.STRICT.to_dict()
    d.update(kw)
    return d


def enc(d):
    return json.dumps(d).encode()


@pytest.mark.parametrize("body", [
    enc(good(extra=1)), enc(good(version=2)), enc(good(version=True)), enc(good(build="no")), enc(good(read="/")),
    enc(good(read=["/a/.."])),
    enc(good(net="lan")), enc(good(hosts=["x"], net="off")), enc(good(brain_cost=-1)), enc(good(turn_tokens=1.5)), enc(good(name=7)),
    enc({k: v for k, v in good().items() if k != "build"}), b"[]", b"null", b"3", b"{", b"", b"\xff\xfe", b'{"a":1,"a":2}',
    enc(good()).replace(b'"brain_cost": null', b'"brain_cost": NaN'),
    enc(good()).replace(b'"brain_calls": 200', b'"brain_calls": Infinity'),
    b"[" * 100000, enc(good())[:-3], b"x" * (P.MAX_BODY + 1), enc(good(summary="y" * 5000)),
], ids=lambda b: repr(b[:30]))
def test_a_damaged_policy_is_strict_with_a_note(tmp_path, body):
    forge(tmp_path, body)
    pol, note = P.load(tmp_path)
    assert pol == P.STRICT and note and "strict" in note and "damaged" in note
    assert (tmp_path / "policy.tmk").exists() and sorted(os.listdir(tmp_path)) == ["policy.tmk"]    # where it was: no litter, no way to dev
    for _ in range(3):                                                                    # strict at every start, not just the first
        assert P.load(tmp_path) == (pol, note)


def test_a_damaged_policy_stays_strict_until_a_policy_is_mounted(tmp_path):
    forge(tmp_path, b"{")
    bad = (tmp_path / "policy.tmk").read_bytes()
    assert P.load(tmp_path)[0] == P.STRICT and P.load(tmp_path)[0] == P.STRICT
    assert P.mount(tmp_path, "offline", H) == P.OFFLINE                                   # the owner's mount ends it
    assert P.load(tmp_path) == (P.OFFLINE, None)
    aside = [f for f in os.listdir(tmp_path) if f.startswith("policy.tmk.damaged-")]
    assert len(aside) == 1 and (tmp_path / aside[0]).read_bytes() == bad                  # the damaged file is kept, set aside by the mount


def test_a_policy_that_is_not_a_file_is_strict_not_a_crash(tmp_path):
    (tmp_path / "policy.tmk").mkdir()
    pol, note = P.load(tmp_path)
    assert pol == P.STRICT and note and "strict" in note
    assert P.load(tmp_path)[0] == P.STRICT


def test_a_good_body_forged_the_same_way_loads(tmp_path):
    forge(tmp_path, enc(good()))
    assert P.load(tmp_path) == (P.STRICT, None)
    forge(tmp_path, P.OFFLINE.body())
    assert P.load(tmp_path) == (P.OFFLINE, None)


def test_a_policy_of_an_older_build_that_says_popouts_still_loads(tmp_path):
    old = {**P.STRICT.to_dict(), "popouts": 3}      # the desktop has no pop-out windows now; the key is dropped, whatever its value
    assert P.Policy.from_body(enc(old)) == P.STRICT
    forge(tmp_path, enc(old))
    assert P.load(tmp_path) == (P.STRICT, None)
    assert "popouts" not in P.STRICT.to_dict() and not any(c.name == "popouts" for c in P.capabilities(P.DEV))


def test_a_policy_file_that_is_not_what_mount_writes(tmp_path):
    path = tmp_path / "policy.tmk"
    cases = {
        "no manifest": lambda: L.write_layer(path, L.LayerType.POLICY, P.DEV.body(), H),
        "wrong type": lambda: M.commit(path, L.LayerType.CONTEXT, P.DEV.body(), H, M.Change("user", "r", "s", ())),
        "garbage": lambda: path.write_bytes(b"not a layer"),
        "empty": lambda: path.write_bytes(b""),
        "truncated": lambda: (P.mount(tmp_path, "dev", H), path.write_bytes(path.read_bytes()[:-10])),
        "bit rot": lambda: (P.mount(tmp_path, "dev", H), path.write_bytes(path.read_bytes()[:-3] + b"xyz")),
    }
    for name, make in cases.items():
        make()
        pol, note = P.load(tmp_path)
        assert pol == P.STRICT and note, name
    # a manifest that describes another body: the body was swapped under it
    man = M.advance(None, P.DEV.body(), M.Change("user", "r", "s", ()))
    path.write_bytes(L.encode_layer(L.LayerType.POLICY, P.OFFLINE.body(), H, manifest=man.encode()))
    pol, note = P.load(tmp_path)
    assert pol == P.STRICT and "does not describe" in note


@pytest.mark.parametrize("fail", ["copy", "write"])
def test_a_mount_over_a_damaged_policy_that_fails_leaves_the_damaged_file_in_place_so_the_folder_stays_strict(tmp_path, monkeypatch, fail):
    forge(tmp_path, b"{")
    bad = (tmp_path / "policy.tmk").read_bytes()
    def boom(*a, **k):
        raise OSError("read-only")
    monkeypatch.setattr(*((P.shutil, "copy2") if fail == "copy" else (M, "atomic_write")), boom)
    with pytest.raises(L.LayerError):
        P.mount(tmp_path, "dev", H)
    assert (tmp_path / "policy.tmk").read_bytes() == bad and P.load(tmp_path)[0] == P.STRICT         # never "no file", which is dev
    assert sorted(f for f in os.listdir(tmp_path) if f != "policy.tmk") == []                         # and no litter


def test_the_copy_of_a_damaged_policy_is_made_before_the_replace(tmp_path, monkeypatch):
    forge(tmp_path, b"{")
    bad, seen = (tmp_path / "policy.tmk").read_bytes(), []
    real = M.atomic_write
    monkeypatch.setattr(M, "atomic_write", lambda *a, **k: (seen.append([(tmp_path / f).read_bytes() for f in os.listdir(tmp_path)]), real(*a, **k)))
    assert P.mount(tmp_path, "offline", H) == P.OFFLINE
    assert seen == [[bad, bad]]                                                                       # the file and its copy, both there when the replace starts


# ------------------------------------------------------------------ what a day may cost
class Docs:
    def __init__(self):
        self.d, self.fail = {}, False

    def get(self, path):
        return self.d.get(path)

    def put(self, path, data):
        if self.fail:
            raise OSError("disk full")
        self.d[path] = bytes(data)


def day(y, m, d, h=12):
    import calendar
    return calendar.timegm((y, m, d, h, 0, 0))


def test_spend_counts_before_the_call_and_stops_at_the_cap():
    docs, now = Docs(), [day(2026, 12, 13)]
    sp = P.Spend(docs, lambda: now[0])
    cap = P.replace(P.DEV, brain_calls=3, brain_cost=1.0)
    assert sp.used() == (0, 0.0)
    sp.charge(cap, .25), sp.charge(cap, .25)
    assert sp.used() == (2, .5) and json.loads(docs.d["/sys/spend.json"]) == {"calls": 2, "cost": .5, "day": "2026-12-13"}
    with pytest.raises(P.Denied, match="cost 0.5 of 1 used today"):
        sp.charge(cap, .75)
    assert sp.used() == (2, .5)                                                          # a refused call is not counted
    sp.charge(cap, .5)
    with pytest.raises(P.Denied, match="3 of 3 brain calls used today"):
        sp.charge(cap)
    now[0] = day(2026, 12, 13, 23) + 3599
    with pytest.raises(P.Denied):
        sp.charge(cap)
    now[0] = day(2026, 12, 14, 0)                                                        # the UTC day rolls over
    sp.charge(cap, 1.0)
    assert sp.used() == (1, 1.0)
    now[0] = day(2026, 12, 13)                                                           # a clock that goes back never resets the count
    assert sp.used() == (1, 1.0)
    with pytest.raises(P.Denied):
        sp.charge(cap, .5)
    assert P.Spend(docs, lambda: day(2026, 12, 14)).used() == (1, 1.0)                  # a new object reads the same record


def test_spend_without_a_cap_counts_and_never_refuses():
    docs = Docs()
    sp = P.Spend(docs, lambda: day(2026, 1, 1))
    for _ in range(5):
        sp.charge(P.DEV, 3)
    assert sp.used() == (5, 15.0)
    docs.fail = True
    sp.charge(P.DEV, 1)                                                                  # no cap: a store that fails is not fatal
    with pytest.raises(P.Denied, match="cannot record"):
        sp.charge(P.replace(P.DEV, brain_calls=100))
    for bad in (-1, float("inf"), float("nan"), "1"):
        with pytest.raises(ValueError):
            sp.charge(P.DEV, bad)


@pytest.mark.parametrize("raw", [b"{", b"[]", b"{}", b'{"day":"2026-12-13","calls":1}', b'{"day":"x","calls":1,"cost":0}',
                                 b'{"day":"2026-12-13","calls":-1,"cost":0}', b'{"day":"2026-12-13","calls":1.5,"cost":0}',
                                 b'{"day":"2026-12-13","calls":true,"cost":0}', b'{"day":"2026-12-13","calls":1,"cost":-1}',
                                 b'{"day":"2026-12-13","calls":1,"cost":NaN}', b'{"day":"2026-12-13","calls":1,"cost":0,"x":1}', b"\xff"])
def test_a_damaged_spend_record_counts_as_spent_when_a_cap_is_set(raw):
    docs = Docs()
    docs.d["/sys/spend.json"] = raw
    sp = P.Spend(docs, lambda: day(2026, 12, 13))
    assert sp.used() is None
    for cap in (P.replace(P.DEV, brain_calls=5), P.replace(P.DEV, brain_cost=5), P.STRICT):
        with pytest.raises(P.Denied, match="damaged"):
            sp.charge(cap)
    assert docs.d["/sys/spend.json"] == raw                                              # left for the owner to look at
    sp.charge(P.DEV, 1)                                                                  # no cap: counting starts again
    assert sp.used() == (1, 1.0)


# ------------------------------------------------------------------ against the real kernel
HELLO = "int main() { return 0; }\n"
def _hex(text):
    return text.encode().hex()


SETUP = ["mkdir /tmp/d /tmp/e /home/h /tmp/d/dd", f"write /tmp/m1 {_hex('MARK1' + chr(10))}",
         f"write /tmp/m2 {_hex('MARK2 MARK2' + chr(10) + 'line2' + chr(10))}", f"write /tmp/p.c {_hex(HELLO)}",
         f"write /tmp/bad.c {_hex('int main( {')}", "touch /tmp/e/old /home/h/f1", f"write /tmp/d/dd/deep {_hex('MARK3' + chr(10))}"]
TOUCH13 = "touch " + " ".join(f"/tmp/b{i}" for i in range(13))
CASES = {
    "/": [
        "echo a > /tmp/a", "echo a >> /tmp/a", "echo a>/tmp/a", "echo a > /tmp//./d/../a", "echo a > /tmp/d/../../tmp/./a/",
        "touch /tmp/t1 /tmp/t2",
        "mkdir /tmp/n1 /tmp/n1/n2", "mkdir /nope/x", "mkdir /tmp/d", "mkdir /tmp/m1/x", "mkdir /tmp/", "mkdir /tmp/ts/", "touch /tmp/ts2/",
        "rm /tmp/m1", "rm /tmp/d", "rm /tmp/e", "rm /tmp/e/old /tmp/e", "rm /tmp/d/dd", "rm /tmp/d/dd/deep /tmp/d/dd",
        "rm /tmp/d/./dd/deep",
        "rm /tmp/e/../e/old", "rm /nothing", "rm /", "rm /tmp/m1/..", "rm /tmp/m1/../m2", "rm -rf /tmp/e", "rm /tmp/e/.",
        "rm /tmp/e/old/..",
        "rm -r /tmp/d", "rm -r /tmp/e /home/h", "rm -r /nothing", "rm -r /", "rm -r /tmp/m1", "rm -r", "rm -r -r /tmp/e", "rm /tmp/e -r",
        "cd /tmp/d/dd; rm -r /tmp/d; mkdir /home/zz; touch f", "cd /tmp/d/dd; rm -r /tmp/d/dd/deep; cd ..; touch g", "rm -r /tmp/d; cd /tmp/d; touch h",
        "write /tmp/w 6869", "write -a /tmp/m1 6869", "write /tmp/w", "write /tmp/w 6", "write /tmp/w zz", "write -a /tmp/w 68 69",
        "write /tmp/d 68",
        "tc /tmp/p.c -o /tmp/o.tas", "tc /tmp/p.c /tmp/o2.tas", "tc /tmp/p.c -n foo -o /tmp/o3.tas", "tc /tmp/p.c -o /tmp/o4.tas -n bar",
        "tc /tmp/p.c -n foo /tmp/o5.tas", "tc /tmp/p.c -o", "tc /tmp/p.c -n", "tc /tmp/bad.c -o /tmp/o6.tas", "tc /tmp/p.c",
        "tc /tmp/p.c -o /tmp/d",
        "tc /tmp/nope.c -o /tmp/o7.tas", "tc /tmp/p.c -o /tmp/o8.tas -o /tmp/o9.tas",
        "touch /tmp/abcdefghijklmno", "touch /tmp/abcdefghijklmnop", "touch /tmp/abcdefghijklmnopq/x", "mkdir /tmp/abcdefghijklmnop",
        "cd /tmp; touch r1", "cd /nope; touch r2", "cd /tmp/d; touch ../r3 ./r4 ../d/r5", "cd /tmp | touch r6", "cd /tmp/m1; touch r7",
        "cd /tmp/d/dd; cd ../..; touch r8", "cd /tmp/d; rm /tmp/d/dd/deep /tmp/d/dd /tmp/d; mkdir /home/zz; touch f",
        "cd /tmp/e; rm /tmp/e/old; rm \"\"; mkdir /home/zz; touch f", "cd /tmp/e; rm /tmp/e/old; rm .; mkdir /home/zz; touch f",
        "cd /tmp/e; rm old; rm /tmp/e; touch g; mkdir /home/zz; touch h", "mkdir /tmp/n; cd /tmp/n; touch f; cd ..; rm n/f; rm n; touch k",
        "cd /../..; touch rr", "touch /../../tmp/rootdots", "cd /tmp; cd /home; cd /nope; touch q",
        "cd /tmp ; cd .. ; cd ../tmp/e ; touch w",
        "cd /tmp/e; cd /tmp/d; cd dd; touch x; cd /nope; touch y; cd /; touch z",
        'touch "/tmp/a b"', 'touch "/tmp/q;x"', 'touch /tmp/"x"', 'touch "/tmp/x"y', 'touch "/tmp/a\\"b" "/tmp/c\\\\d"',
        "echo hi ;touch /tmp/c1 # ; touch /tmp/c2", 'echo "a;b" > /tmp/e1', 'echo "a" > "/tmp/e 2"', "touch /tmp/a1 & touch /tmp/a2",
        "echo a &> /tmp/a3", "echo a && touch /tmp/a4", "touch\t/tmp/tab1", "touch /tmp/c\x01x", "touch /tmp/z\x1bz",
        "cat /tmp/m1 > /tmp/o1 > /tmp/o2", "echo x > /tmp/f1 | cat", "echo x | cat > /tmp/f2", "cat < /tmp/m1 > /tmp/o3", "echo > | cat",
        "echo hi > /tmp/h > | touch /tmp/hh", "cat /tmp/m1 >/tmp/g1 >>/tmp/g2", "cat /tmp/m1 > /tmp/m1", "cat /tmp/m1 >> /tmp/m1",
        "cat /tmp/m2 > /tmp/d",
        "echo a > /tmp/e/old/x", "> /tmp/lone", "echo a >", TOUCH13, "echo a | cat | cat | cat | touch /tmp/stg",
        "echo a | cat | cat | cat | cat > /tmp/p5",
        "echo a | cat | cat > /tmp/p3 | cat", "cat /tmp/m1 | cat | cat > /tmp/p6",
        "nosuch > /tmp/ns", "nosuch /tmp/arg", "tas /tmp/none.s", "persist /tmp/m1 | cat", "cat /tmp/m1; tas /tmp/m1", "post", "ps",
        "uname", "ls /tmp",
        "touch /tmp/q1 # touch /tmp/q2", "touch # /tmp/q3", "touch /tmp/q#4", "touch /tmp/q5 #", "  touch   /tmp/q6   ", "\ttouch /tmp/q7",
        "touch '/tmp/q8'", "touch /tmp/q9/.", "touch /tmp/.", "touch /tmp/..", "touch .", "touch ..", "touch ''", 'touch ""',
        "touch / /tmp", "touch //tmp//y",
        "touch " + "/tmp/" + "m" * 300, "touch /tmp/" + "x" * 480 + " /tmp/after",
        ("x " * 240) + "> /tmp/redir-late", ("x " * 250) + "> /tmp/redir-late2", ("a;" * 100) + "touch /tmp/many",
    ],
    "/tmp/d": [
        "touch f", "touch ./f ../g dd/h ../../tmp/i", "cd ..; touch j", "cd dd; touch k; cd ..; cd .. ; touch l", "echo a > f",
        "echo a > ../d/m", "mkdir n; cd n; touch o",
        "rm dd/deep dd", "rm .", 'rm ""', "rm ../d", "rm -r .", "rm -r dd", "rm -r ../d; touch w", "rm -r dd; cd dd; touch w", "cd /tmp/e; touch p", "cd e; touch q",
        "cd /tmp/d/dd; rm /tmp/d/dd/deep; rm /tmp/d/dd; touch r",
        "tc ../p.c -o t.tas", "tc ../p.c t2.tas", "write w 6869", "write ../m1 6869", "rm ../m1 ../m2", "touch /tmp/abs",
        "cd ../../home/h; touch s",
        "mkdir x; rm x; cd x; touch t", "cd /nowhere; touch u", "cd dd/../dd/.; touch v",
    ],
    "/home/h": [
        "touch a", "echo x > b", "cd /tmp/d; touch c", "cd /nope; touch d", "cd ..; touch e", "cd ../../..; touch f", "rm f1",
        "rm ../h/f1", "rm /home/h",
        "rm f1 /home/h; mkdir /tmp/zzz; touch g",
    ],
}


def changed(before, after):
    return {p for p in set(before.entries) | set(after.entries) if before.entries.get(p) != after.entries.get(p)}


def booted(cwd):
    """A real shell with the SETUP tree, standing in `cwd`, armed so that restore() undoes one line. -> (shell, marks of files by path)."""
    from tmk import dma
    from tmk.shell import LiveShell

    sh = LiveShell()
    for line in SETUP + [f"cd {cwd}"]:
        assert "cannot" not in sh.run(line)["stdout"], line
    assert sh.set_limit(200_000_000, 0).get("ok")
    return sh, {p: d.decode().split()[0] for p, d in dma.dump(sh).files().items() if d.startswith(b"MARK")}


def check_against_kernel(sh, marks, line, cwd):
    """Run `line` for real, compare the ramfs, put it back. -> (something changed, effects were opaque)."""
    from tmk import dma

    before = dma.dump(sh)
    assert before is not None and before.cwd == cwd
    dirs = {p for p, (k, _) in before.entries.items() if k == U.K_DIR}
    out = sh.run(line)
    assert not out.get("aborted"), (line, out)
    after = dma.dump(sh)
    did, opaque = False, False
    if after is not None:                                  # None: a freed inode or a name with a control byte, which the dump cannot show
        did = bool(changed(before, after))
        for known in (dirs, None):
            got = P.line_effects(line, cwd, dirs=known)
            gone = {p for p in changed(before, after) if p in before.entries and p not in after.entries}      # `rm -r X` writes X: all that was under it goes too
            lost = changed(before, after) - set(got.writes) - {p for p in gone if any(P.inside(p, w) for w in got.writes)}
            assert not lost or got.opaque, (line, known, sorted(lost), got)
            assert got.cwd == () or after.cwd in got.cwd, (line, known, after.cwd, got.cwd)
            for path, mark in marks.items():
                if mark in out["stdout"].split("\n", 1)[-1] and path in before.entries:
                    assert any(P.inside(path, r) for r in got.reads), (line, path)
        opaque = bool(P.line_effects(line, cwd, dirs=dirs).opaque)
    assert sh.restore()["ok"], line
    sh.history.pop()
    assert dma.dump(sh) == before, line
    return did, opaque


@needs_engine
@pytest.mark.parametrize("cwd", list(CASES))
def test_effects_cover_what_the_real_kernel_changes(cwd):
    """Every line of the table runs in a real shell (the watchdog's restore puts the ramfs back after each), and every path whose
    kind or bytes changed is in Effects.writes, with and without the list of existing folders; the shell's real folder afterwards is one
    of Effects.cwd; and a file whose marker line shows in the output is in Effects.reads. `opaque` is the one excuse, and it
    must be said."""
    sh, marks = booted(cwd)
    with sh:
        seen = [check_against_kernel(sh, marks, line, cwd) for line in CASES[cwd]]
    assert sum(c for c, _ in seen) >= len(seen) // 4           # the table must actually change things, or it proves little
    assert sum(o for _, o in seen) <= 5


WORDS = ["touch", "mkdir", "rm", "echo", "cat", "write", "write -a", "tc", "cd", "ls", "grep", "head -n 1", "wc", "tr a b", "stat",
         "nosuch", "/tmp/x", "/tmp/d", "/tmp/e/old", "/home/h", "/tmp/m1", "/tmp/p.c", "x", "rm -r", "d", "dd", "e", "old", ".", "..", "../..", "./x", "d/..",
         "/tmp/../home/y", "//tmp//z", "/", "/tmp/d/dd/", '""', '"a b"', "-o", "-n foo", "6869", "hi", "abcdefghijklmnop",
         "abcdefghijklmno", "/tmp/abcdefghijklmno", "/tmp/m1/.."]
OPS = [" ", " ", " ", " ; ", ";", " | ", " > ", " >> ", " < ", " & ", " # ", "\t", ">", "|", " \"", " &&"]


def random_line(r):
    return "".join(r.choice(WORDS) + r.choice(OPS) for _ in range(r.randint(1, 7))).strip()


@needs_engine
@pytest.mark.parametrize("cwd,seed", [("/", 1), ("/tmp/d", 2), ("/tmp/e", 3)])
def test_random_lines_against_the_real_kernel(cwd, seed):
    """The same comparison on lines nobody wrote by hand: random words, paths with dots, quotes and every operator."""
    r = random.Random(seed)
    sh, marks = booted(cwd)
    with sh:
        seen = [check_against_kernel(sh, marks, line, cwd) for line in (random_line(r) for _ in range(150))]
    assert sum(c for c, _ in seen) >= 10 and sum(o for _, o in seen) <= 10


@needs_engine
def test_the_names_the_kernel_keeps_are_the_names_scopes_see():
    """A name of 16 or more bytes is refused by the kernel (not cut), a 15-byte one is kept whole: neither can land in a scope the
    path does not name."""
    from tmk import dma
    from tmk.shell import LiveShell

    with LiveShell() as sh:
        for name, kept in (("a" * 15, True), ("a" * 16, False), ("b" * 40, False)):
            sh.run(f"touch /tmp/{name}")
            assert (f"/tmp/{name}" in dma.dump(sh).entries) == kept
            assert f"/tmp/{name}" in P.line_effects(f"touch /tmp/{name}").writes
            assert not P.in_scope(f"/tmp/{name}", ["/tmp/" + name[:14]])


@pytest.mark.parametrize("line,listed", [("ls", {"/"}), ("ls /x/y", {"/x/y"}), ("ls a b", {"/a", "/b"}), ("stat a b", {"/a", "/b"}), ("cd /x", {"/x"}),
                                         ("ls; cat f", {"/"}), ("cat f", set())])
def test_what_a_line_only_lists_is_not_what_it_reads_but_the_scopes_still_apply_to_it(line, listed):
    """ls, stat and cd show names, sizes and kinds, never content: what the gate calls read (and taints) is the content only."""
    got = fx(line)
    assert set(got.listed) == listed and set(got.reads) <= {"/f"}
    narrow = P.replace(P.DEV, read=("/pub",), write=("/pub",))
    if listed - {"/pub"}:
        with pytest.raises(P.Denied, match="outside /pub"):
            P.check_line(narrow, line)


# ------------------------------------------------------------------ #42: the quotas of the files, and the tools that write
def old_body(p):
    """The body a build before the quotas wrote for a policy: the same keys, none of the two new ones."""
    d = p.to_dict()
    assert "fs_bytes" not in d and "fs_files" not in d
    return json.dumps(d, sort_keys=True, separators=(",", ":")).encode()


def test_a_policy_without_quotas_is_what_it_always_was_and_one_with_them_roundtrips(tmp_path):
    assert set(P.DEV.to_dict()) == {"name", "summary", "read", "write", "net", "hosts", "remote_brains", "offload", "build", "turn_tokens", "brain_calls",
                                    "brain_cost", "version"}
    for prof in P.PROFILES.values():
        assert P.Policy.from_body(old_body(prof)) == prof                              # a policy.tmk of the build before reads as it did
        assert prof.body() == old_body(prof) and [c.name for c in P.capabilities(prof)] == list(P._ABOUT)
    cap = P.replace(P.STRICT, fs_bytes=5_000_000, fs_files=300)
    assert P.Policy.from_body(cap.body()) == cap and cap.to_dict()["fs_bytes"] == 5_000_000
    assert P.Policy.from_body(P.replace(P.DEV, fs_bytes=None).body()) == P.DEV
    assert [c.example for c in P.capabilities(cap)][-2:] == ["fs_bytes: 5000000", "fs_files: 300"]
    P.mount(tmp_path, cap, H)
    assert P.load(tmp_path) == (cap, None)
    with pytest.raises(P.PolicyError):
        P.Policy.from_body(json.dumps({**cap.to_dict(), "fs_other": 1}).encode())      # any other key is still a newer build's
    narrow = P.replace(P.DEV, fs_bytes=1000).narrow(P.replace(P.DEV, fs_bytes=10, fs_files=5))
    assert (narrow.fs_bytes, narrow.fs_files) == (10, 5) and P.effective(cap).fs_files == 300


def test_a_line_that_runs_a_writer_is_a_write_to_anywhere_and_only_a_writer_is():
    both = {"tools": ["cp", "grow"], "writers": ["cp"]}
    assert fx("cp a b", **both).writer and not fx("grow a b", **both).writer and not fx("cp a b", tools=["cp"]).writer
    for line in ("echo x | cp a b", "ls; cp a b", '"cp" a b', "cd /tmp; cp a b", "cat a | grow | cp a b", "ls > o; cp a b", "echo cp"):
        assert fx(line, **both).writer == ("echo cp" != line), line
    assert writes("cp a b", **both) == set() and fx("cp a b", **both).opens and not reads("cp a b", **both) and fx("cp a b", **both).used == ("cp",)   # no `writes`: nothing to label
    strict, free = P.effective(P.STRICT), P.effective(P.DEV)
    assert P.check_line(free, "cp a b", tools=["cp"], writers=["cp"]).writer
    with pytest.raises(P.Denied, match="write anywhere"):
        P.check_line(strict, "cp a b", tools=["cp"], writers=["cp"])                   # a narrowed write scope: the cautious side of a `>`
    assert P.check_line(strict, "grow a b", tools=["grow"]).used == ("grow",) and P.check_line(strict, "cp a b > /tmp/o", tools=["cp"]).writes == ("/tmp/o",)
    assert P.check_line(P.replace(strict, write=["/"]), "cp a b", tools=["cp"], writers=["cp"]).writer


def test_a_missing_command_name_is_named_in_the_effects_and_a_known_one_is_not():
    fx = P.line_effects("ls; nosuchcmd f | other x", "/", tools=("mytool",))
    assert fx.unknown == ("nosuchcmd", "other") and fx.code      # each is also the reason `code` is set
    assert P.line_effects("ls | mytool x; wc f", "/", tools=("mytool",)).unknown == () and P.line_effects("tas f").unknown == ()      # a grown tool and a builtin are known
