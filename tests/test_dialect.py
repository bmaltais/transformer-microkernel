"""tmk/dialect.py: one prompt line -> Intent. Pure, so the whole table runs in milliseconds."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.dialect import Intent, calls, command_spans, interpret, memory_subject

KNOWN = {"help", "uname", "ls", "mkdir", "cd", "pwd", "echo", "cat", "wc", "rm", "grep", "head", "tr", "touch", "stat", "ps", "wait", "persist", "tas", "post", "tc", "write"}


def got(line, known=KNOWN):
    i = interpret(line, known)
    return i.kind, i.text


def run(text):
    return "run", text


ASK = "ask"


def test_forced_prefixes():
    assert interpret("!whatever -x", KNOWN) == Intent("run", "whatever -x", "forced")
    assert interpret("?ls -al", KNOWN) == Intent("ask", "ls -al", "forced")
    assert got("   ") == run("")


@pytest.mark.parametrize("line", [
    "ls", "ls /tmp", "ls /apps; ls /apps/todo /apps/habits", "cd ..", "pwd", "cat a.txt b.txt", "echo hello > f.txt", 'echo "a;b" ; pwd', "ls | grep x | head -n 3",
    "echo what is this?", "grep the notes", "grep foo notes.txt", "head -n 5 f", "head -3 f", "cat f | head -3", "wc f", "rm a b", "rm -r /d", 'cat "my file"',
    "# just a comment", "ls ; pwd ; ps",
])
def test_known_lines_go_native_unchanged(line):
    assert interpret(line, KNOWN) == Intent("run", line, "native")


@pytest.mark.parametrize("line", [
    "write a haiku about kernels into haiku.txt", "write a poem", "post a note", "persist the notes",
    "head over to the tmp folder and tell me what is there?", "ls the files in my folder", "rm the old files please",
    "cat the notes and tell me", "cd to the tmp folder", "help me with this", "grep what is this?",
    "cd Bob's folder", "head bob's file", "rm bob's file", "echo it's ok", "grep -i it's f", "cat Bob's notes", 'echo say "hi',      # an apostrophe or a quote that never closes: the kernel refuses it, so it is a sentence
])
def test_prose_that_starts_with_a_command_is_asked(line):
    assert got(line) == (ASK, line)


@pytest.mark.parametrize("line", ["rm -rf build", "rm -R build", "rm /d -r", "cat -n f", "grep -x foo f", "wc -x f", "ls -R", "ls |", "tr -d a", "head -3x f", "tail -3 -n 2 f"])
def test_flags_the_kernel_would_read_as_paths_are_never_run_as_typed(line):
    assert got(line) == (ASK, line)


def test_a_single_quoted_word_is_one_word_for_the_host_as_it_is_for_the_kernel():
    """The kernel keeps what is inside `'...'` as one word, `;` `|` `&&` and all: the host must not find a second command in it."""
    known = KNOWN | {"printf", "sort"}
    for line in ("echo 'a b'", r"printf 'x%sy\n' 1", r"printf 'b\na\nb\n' | sort", "echo 'a; rm b' > f"):
        assert interpret(line, known) == Intent("run", line, "native")
    assert [w for *_, w in command_spans("echo 'a; rm b || rm c' && ls 'x y' | wc")] == ["echo", "ls", "wc"]
    assert not calls(["echo 'a; rm b | rm c'", "echo 'rm' > 'x | rm'"], "rm") and calls(["echo 'x'; 'rm' a"], "rm")
    assert [(a, b, w) for a, b, w in command_spans("'my tool' 'a b'")] == [(0, 9, "my tool")]


@pytest.mark.parametrize("line", ["ls | | wc", "| ls", "cat a | wc >", "cat a > b > c", "cat < a < b", "ls; ls | | wc"])
def test_a_line_the_kernel_refuses_is_never_run_as_typed(line):
    """Issue #59: such a line is a line the kernel refuses whole (policy.refusal), so it is no "run": the brain is asked, and `calls` and
    `command_spans` see no command in the part the kernel refuses."""
    assert got(line) == (ASK, line)
    assert not calls([line.split("; ")[-1]], "ls") and command_spans(line.split("; ")[-1]) == []


@pytest.mark.parametrize("line", ["| name | size | " * 40, "ls | | " + "w" * 600, "ls | " * 200])
def test_a_long_text_with_an_empty_stage_goes_to_the_brain(line):
    """Over the kernel's size the refusal names the length, not the stage: a pasted table or question must still be read without a fault."""
    assert len(line) > 511 and interpret(line, KNOWN).kind == "ask" and command_spans(line) == []


def test_an_ampersand_before_a_file_name_is_a_blank_as_it_is_to_the_kernel():
    assert [w for *_, w in command_spans("< & cat rm notes.txt")] == ["rm"] and [w for *_, w in command_spans("echo a > & f")] == ["echo"]


def test_two_ampersands_or_bars_end_a_part_as_they_do_to_the_kernel():
    """`&&` and `||` are operators of the kernel's shell: each part is read on its own, and a part the kernel refuses (`cat a >`) has no command."""
    assert [w for *_, w in command_spans("cat a > && ls")] == ["ls"] and [w for *_, w in command_spans("ls || rm a && echo b # c && d")] == ["ls", "rm", "echo"]
    assert got("ls && pwd") == ("run", "ls && pwd") and got("rm a || ls") == ("run", "rm a || ls") and got("ls && | wc")[0] == ASK


def test_the_hex_write_command_still_runs_as_typed():
    for line in ("write f 6869", "write -a f 6869"):
        assert interpret(line, KNOWN) == Intent("run", line, "native")


def test_grown_tools_take_any_arguments():
    known = KNOWN | {"roll", "dir"}
    assert interpret("roll -v 3 dice", known) == Intent("run", "roll -v 3 dice", "native")
    assert got("dir", known) == run("dir")  # a grown tool wins over the PowerShell alias


def test_same_listing_in_every_dialect():
    ls, ps, en = (interpret(x, KNOWN) for x in ("ls -al", "Get-ChildItem", "list the files with details"))
    assert (ls.kind, ls.text) == (ps.kind, ps.text) == (en.kind, en.text) == ("details", ".")
    assert (ls.source, ps.source, en.source) == ("bash", "powershell", "english")


@pytest.mark.parametrize("line,want", [
    ("ls -l", ("details", ".")), ("ls -la /tmp", ("details", "/tmp")), ("ls -alh /tmp", ("details", "/tmp")),
    ("ll", ("details", ".")), ("ll /tmp", ("details", "/tmp")), ("dir", ("details", ".")), ("gci", ("details", ".")),
    ("GET-CHILDITEM -Path /tmp", ("details", "/tmp")), ("get-childitem -LiteralPath /tmp -Force", ("details", "/tmp")),
    ("Get-ChildItem .\\sub\\dir", ("details", "./sub/dir")), ('Get-ChildItem "my dir"', ("details", "my dir")),
    ("ls -a", run("ls")), ("ls -1 /tmp", run("ls /tmp")), ("gci -Name", run("ls")),
    ("list the files with details", ("details", ".")), ("show files in /tmp with details", ("details", "/tmp")),
    ("Please show me all the files in the folder /tmp in long format.", ("details", "/tmp")),
    ("list files with sizes in the current directory", ("details", ".")), ("list the files", run("ls")),
    ("show files in /tmp", run("ls /tmp")), ("where am I?", run("pwd")), ("what files are here", run("ls")),
    ("What is the current directory?", run("pwd")),
])
def test_listing_variants(line, want):
    assert got(line) == want


@pytest.mark.parametrize("line,want", [
    ("Get-Content a.txt", "cat a.txt"), ("gc -Path a.txt", "cat a.txt"), ("type a.txt b.txt", "cat a.txt b.txt"),
    ("Get-Content a.txt -TotalCount 3", "head -n 3 a.txt"), ("Get-Content -Head 3 -Path a.txt", "head -n 3 a.txt"),
    ("Set-Location /tmp", "cd /tmp"), ("sl ..", "cd .."), ("Set-Location .\\sub", "cd ./sub"), ("Get-Location", "pwd"), ("gl", "pwd"),
    ("New-Item -ItemType Directory -Path docs", "mkdir docs"), ("ni docs -ItemType Directory", "mkdir docs"),
    ("New-Item -ItemType File -Name notes.txt", "touch notes.txt"), ("New-Item -Path sub -Name n.txt -ItemType File", "touch sub/n.txt"),
    ("Remove-Item old.txt", "rm old.txt"), ("ri a b", "rm a b"), ("del .\\x\\y.txt", "rm ./x/y.txt"),
    ("Write-Host hello world", "echo hello world"), ("Write-Output hello", "echo hello"), ('Write-Output "hi there"', 'echo "hi there"'),
    ("Get-Process", "ps"), ("gps", "ps"),
    ("Get-Content a.txt | Select-String foo -CaseSensitive", "cat a.txt | grep foo"),
    ("gc a.txt | Select-Object -First 2", "cat a.txt | head -n 2"), ("Get-Content a.txt | head -n 1", "cat a.txt | head -n 1"),
    ("Set-Location /tmp; Get-Location", "cd /tmp; pwd"),
])
def test_powershell_translations(line, want):
    assert interpret(line, KNOWN) == Intent("run", want, "powershell")


@pytest.mark.parametrize("line", [
    "Get-ChildItem *.txt", "Get-ChildItem -Recurse", "Get-ChildItem C:\\Users", "Get-ChildItem \\\\srv\\share", "Get-ChildItem ~/x",
    "Get-ChildItem $HOME", "ls -R /tmp", "ls -l a b", "ls -l | grep x", "ls -l; pwd", "Get-Content", "Get-Content a,b", "Get-Content $f",
    "Get-Content a -Tail 3", "Get-Content a -Raw", "Set-Location", "Set-Location -", "Remove-Item -Recurse dir", "Remove-Item dir -Force",
    "Remove-Item *.log", "rm -rf dir", "Copy-Item a b", "Move-Item a b", "cp a b", "mv a b", "New-Item x",
    "New-Item -ItemType File x -Value 1",
    "New-Item -ItemType Directory -Path a -Force", "Write-Output a b", "Write-Host -ForegroundColor Red hi", 'Write-Host "a\\b"',
    "Write-Host $x", "Select-String foo", "Get-Content a | Select-String foo", "Get-Content a | Select-String 'a.c' -CaseSensitive",
    "Get-Content a | Where-Object { $_ -match 'x' }", "Get-Process chrome", "Measure-Object", "gc a | Measure-Object -Line",
    "Get-ChildItem | Sort-Object Name", "Get-Content a > b", "Get-Content a; Get-ChildItem", "Get-Content a |", "foo bar baz",
    "make me a tool that rolls dice", "ls -al $HOME/x", "Invoke-WebRequest", "iwr http://a -Method Post", "Remove-Item 'it''s'",
])
def test_anything_not_certainly_right_is_asked(line):
    assert got(line) == (ASK, line)


def test_select_string_regex_only_when_simplematch():
    assert got("gc a | Select-String 'a.c' -CaseSensitive -SimpleMatch") == run("cat a | grep a.c")


def test_translation_needs_the_target_in_known():
    assert got("Get-Process", {"ls"}) == (ASK, "Get-Process")


@pytest.mark.parametrize("line,want", [
    ("curl https://example.com", "https://example.com"), ("curl -s -L -o out.txt example.com/x", "-s -L -o out.txt example.com/x"),
    ('curl "http://a.b/?q=1&r=2"', '"http://a.b/?q=1&r=2"'), ("curl", ""),
    ("Invoke-WebRequest https://a.b/x", "https://a.b/x"), ("iwr -Uri https://a.b/x -OutFile .\\out.txt", "https://a.b/x -o ./out.txt"),
    ("irm https://a.b -UseBasicParsing", "https://a.b"),
])
def test_curl_and_iwr_are_fetch(line, want):
    assert got(line) == ("fetch", want)
    assert got(line, KNOWN | {"curl"}) == ("fetch", want)  # curl is a fetch even when the kernel has a curl


def test_curl_inside_a_longer_line_is_not_a_fetch():
    assert got("curl http://a.b | head", KNOWN | {"curl"}) == run("curl http://a.b | head")
    assert got("curl http://a.b | head")[0] == ASK
    assert got("curl http://a.b > f")[0] == ASK


def test_english_keeps_the_case_of_a_path():
    assert interpret("Show files in Notes WITH details", KNOWN) == Intent("details", "Notes", "english")
    assert interpret("List files in /Tmp", KNOWN).text == "ls /Tmp"


@pytest.mark.parametrize("line,want", [
    ("remember that my editor is vim", ("remember", "my editor is vim")), ("Remember: my editor is vim.", ("remember", "my editor is vim.")),
    ("please remember that my cat is grey", ("remember", "my cat is grey")), ("Please remember: my cat is grey", ("remember", "my cat is grey")),
    ("remember that my IP is 1.2.3.4.", ("remember", "my IP is 1.2.3.4.")),
    ("what do you remember about my editor?", ("recall", "my editor")), ("what do you remember", ("recall", "")),
    ("forget that my editor is vim", ("forget", "my editor is vim")), ("forget my editor", ("forget", "my editor")),
    ("forget about my editor", ("forget", "my editor")),
])
def test_remember_recall_and_forget_are_english_intents(line, want):
    assert got(line) == want and interpret(line, KNOWN).source == "english"


@pytest.mark.parametrize("line", ["remember this", "remember it.", "remember that", "remember", "remember that x?", "forget it", "forget that",
                                  "forget about it", "forget", "forgetful people", "remembering that x", "?remember that my editor is vim",
                                  "!remember that x",
                                  "remember my editor is vim", "please remember my cat is grey", "remember to buy milk",              # bare: a brain's job
                                  "remember that my editor is vim, so show me my config", "remember that a is b; c is d", "remember that x. then y",
                                  "remember that my editor is vim and my shell is fish", "remember that I like tea but not coffee",
                                  "remember that I will also need it", "remember that I like tea then", "remember that a is b. c is d"])
def test_these_remember_and_forget_lines_are_not_facts(line):
    assert got(line)[0] != "remember" and got(line)[0] != "forget"


def test_a_command_called_remember_or_forget_wins_over_the_english_intent():
    assert got("remember that x is y", KNOWN | {"remember"}) == run("remember that x is y")
    assert got("forget x", KNOWN | {"forget"}) == run("forget x")


@pytest.mark.parametrize("line,want", [
    ("what is my editor", "my editor"), ("What's my editor?", "my editor"), ("where is my editor", None), ("where are our keys", None), ("who's our boss", "our boss"),
    ("who is my boss?", "my boss"), ("what are my editors", "my editors"), ("what is the editor", None), ("what is my", None), ("tell me my editor", None),
])
def test_memory_subject(line, want):
    assert memory_subject(line) == want


def test_contents_of_a_name_is_a_brains_job_because_it_may_be_a_file_or_a_folder():
    for line in ("show me the contents of a.txt", "list the contents of the Makefile", "show the contents of sub"):
        assert interpret(line, KNOWN) == Intent("ask", line), line
    for line, cmd in (("show the contents of the folder sub", "ls sub"), ("show the contents of sub/", "ls sub/"), ("show the contents of this folder", "ls")):
        assert interpret(line, KNOWN) == Intent("run", cmd, "english"), line
