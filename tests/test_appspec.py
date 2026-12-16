"""Spec folders (tmk/appspec.py): the example apps of examples/apps, every way a folder can be wrong, tests.spec, the permissions against a policy, and
`:app DIR` in a cockpit. No engine: the fakes of tests/test_desktop.py."""
import json
import os
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import World

from tmk import appspec, desktop
from tmk import policy as P
from tmk.apps import bundled
from tmk.appspec import SpecError, load, main, run_tests
from tmk.jsonlayer import same_json

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "apps"
STRICT = P.effective(P.STRICT)


@pytest.fixture
def counter(tmp_path):
    """A copy of the counter example that a test may break."""
    shutil.copytree(EXAMPLES / "counter", tmp_path / "counter")
    return tmp_path / "counter"


def edit(folder, file, old, new):
    text = (folder / file).read_text(encoding="utf-8")
    assert text.count(old) == 1, (file, old)
    (folder / file).write_text(text.replace(old, new), encoding="utf-8")


def refused(folder, policy=P.DEV):
    with pytest.raises(SpecError) as e:
        load(folder, policy)
    return str(e.value)


# ---- the examples -------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(p.name for p in EXAMPLES.iterdir() if p.is_dir()))
@pytest.mark.parametrize("policy", [P.DEV, STRICT], ids=["dev", "strict"])
def test_every_example_compiles_and_passes_its_tests(name, policy):
    spec = load(EXAMPLES / name, policy)
    assert spec.name == name and spec.tests >= 5


def test_the_books_example_draws_its_rows_with_hidden_ids_in_title_order_and_the_selected_one_flips():
    from tmk.apps import Instance
    inst = Instance("books", load(EXAMPLES / "books", P.DEV).definition)
    inst.start({})
    table = inst.frame()["blocks"][0]
    assert [r[0] for r in table["rows"]] == ["Dune", "Kindred", "Neuromancer", "Solaris"] and table["ids"] == [1, 3, 4, 2] and table["selected"] == 1
    assert all(len(r) == 3 for r in table["rows"]) and table["rows"][0][2] == "yes"
    inst.event(inst.frame()["rev"], block=0, item=2)                                    # a click on Neuromancer selects it
    inst.event(inst.frame()["rev"], block=0, item=2, act="open")                         # a double-click on it marks it read
    table = inst.frame()["blocks"][0]
    assert table["selected"] == 2 and [r[2] for r in table["rows"]] == ["yes", "-", "yes", "-"]


def test_the_frames_of_every_app_that_ships_are_the_ones_main_drew_before_panes_and_flat_buttons():
    """tests/fixtures/app_frames.json was made by tests/frames_of_apps.py on the code before #63 slice 2 (the frame at open and after each thing the trial fires, with sample
    data and with none): a change to how a view is drawn must leave every one of them as it was. An app added later is not in the file and is not compared."""
    from frames_of_apps import every_app, fingerprints
    want = json.loads((Path(__file__).parent / "fixtures" / "app_frames.json").read_text(encoding="utf-8"))
    apps_now = every_app()
    assert set(want) <= set(apps_now) and len(want) == 7
    for name, prints in want.items():
        got = fingerprints(apps_now[name])
        assert {k: v[:len(prints[k])] for k, v in got.items()} == prints, name      # (the trial now also acts on the last row of a table, after all it did before: a frame for each more at the end)


def test_a_folder_may_use_panes_a_span_expression_and_flat_buttons_and_its_tests_click_through_them(counter):
    edit(counter, "view.toml", '[[view]]\ntype = "buttons"\ncolumns = 3\n', '[[view]]\ntype = "pane"\nspan = 4\n\n[[view]]\ntype = "buttons"\nvariant = "flat"\nalign = "left"\ncolumns = 3\n')
    edit(counter, "view.toml", '[[view]]\ntype = "form"\n', '[[view]]\ntype = "pane"\nspan = \'=12 - 4\'\nshow = "=n >= 0"\n\n[[view]]\ntype = "form"\n')
    spec = load(counter, P.DEV)
    assert [b["type"] for b in spec.definition["view"]][:5] == ["display", "pane", "buttons", "pane", "form"] and spec.definition["view"][3]["span"] == "=12 - 4"
    assert spec.tests >= 5                                                  # the same tests, which click [Reset] and send the form, pass with the columns in the way


def test_the_calc_folder_compiles_into_exactly_the_bundled_calculator():
    assert same_json(load(EXAMPLES / "calc", P.DEV).definition, bundled()["calc"])


# ---- a folder that is wrong -----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("file, old, new, says", [
    ("app.toml", 'title = "Counter" ', "", "app.toml: [app]: needs 'title'"),
    ("app.toml", 'name = "counter"', 'name = "other"', "give both the same name"),
    ("app.toml", 'name = "counter"', 'name = "Counter"', "lowercase letter"),
    ("app.toml", 'version = "1.0.0"', "version = 1.0", "version is text"),
    ("app.toml", 'version = "1.0.0"', 'version = "1.1.0"', '"## 1.1.0"'),
    ("app.toml", 'key = "f8"', 'key = "f1"', "app.toml: key: must be f2 to f9"),
    ("app.toml", 'read = ["/tmp"]', 'read = "/tmp"', "read is a list"),
    ("app.toml", 'read = ["/tmp"]', 'read = ["tmp"]', "not an absolute folder"),
    ("app.toml", 'read = ["/tmp"]', "ask = 1", "ask is true or false"),
    ("app.toml", 'read = ["/tmp"]', "network = true", "unknown key 'network'"),
    ("state.toml", "n = 0", "max = 0", "state.toml: state: 'max' is not a usable name"),
    ("state.toml", "n = 0", "n = 2026-12-13", "state.toml: holds a date"),
    ("state.toml", "n = 0", "n = nan", "state.toml: holds a number that is not finite"),
    ("state.toml", "[state]", "[stat]", "state.toml: unknown key 'stat'"),
    ("data.toml", "kernel = \"tmk.telemetry\"", "kernel = \"tmk.nope\"", "data.toml: data: 'kernel': unknown source"),
    ("data.toml", "[data]\n", "data = 3\n[x]\n", "data.toml: unknown key"),
    ("app.toml", 'summary = "', 'summary = "' + "x" * 200 + '', "app.toml: summary: must be text"),
    ("data.toml", "tick = 5000", "tick = 5", "data.toml: tick"),
    ("handlers.toml", "=n + by * step", "=n + by * stp", "handlers.toml: on.add.do[0].set.n: unknown name 'stp'"),
    ("handlers.toml", "[on.reset]", "[on.reset", "handlers.toml: is not valid TOML"),
    ("handlers.toml", 's = ["save"]', 's = ["sav"]', "handlers.toml: keys.s"),
    ("view.toml", 'type = "form"', 'type = "froms"', "view.toml: view[2]: type must be one of"),
    ("style.toml", "w = 320", "w = 32", "style.toml: window"),
    ("view.toml", "text = \"=str(n)\"", 'text = "=1 / n"', "view.toml or handlers.toml: opened, the app failed with sample data"),
])
def test_a_mistake_is_one_sentence_that_names_the_file(counter, file, old, new, says):
    edit(counter, file, old, new)
    said = refused(counter)
    assert says in said and "\n" not in said.strip()


@pytest.mark.parametrize("path", ["~no_such_user_here/x", "/tmp/" + "a" * 5000, "/tmp/a\0b", "/dev/null/x"])
def test_a_path_that_cannot_be_read_is_a_sentence_too(path):
    assert "folder" in refused(path)


def test_missing_extra_linked_and_unreadable_files(counter, tmp_path):
    assert "is not a folder" in refused(tmp_path / "nope")
    (counter / "data.toml").write_text("data = 3")
    assert refused(counter) == "data.toml: data must be a table, [data]"
    shutil.copy(EXAMPLES / "counter" / "data.toml", counter)
    (counter / "style.toml").rename(tmp_path / "style")
    (counter / "style.toml").symlink_to(tmp_path / "nowhere")
    assert refused(counter) == "style.toml: must be a plain file"
    (counter / "style.toml").unlink()
    (counter / "handler.toml").write_text("")
    assert "handler.toml: not a file of an app" in refused(counter)
    (counter / "handler.toml").unlink()
    (counter / "notes.md").write_text("anything else may sit beside the spec")
    load(counter, P.DEV)
    for file in ("view.toml", "tests.spec", "CHANGELOG.md"):
        (counter / file).rename(tmp_path / "away")
        assert refused(counter) == f"{file}: is missing"
        (counter / file).symlink_to(tmp_path / "away")
        assert refused(counter) == f"{file}: must be a plain file"
        (counter / file).unlink()
        (tmp_path / "away").rename(counter / file)
    (counter / "state.toml").write_bytes(b"\xff")
    assert refused(counter) == "state.toml: is not UTF-8 text"
    (counter / "state.toml").write_bytes(b"#" * (appspec.FILE_MAX + 1))
    assert "state.toml: is over" in refused(counter)


# ---- the permissions -----------------------------------------------------------------------------------------------------------------------

def run(counter, line, into=False):
    edit(counter, "handlers.toml", '{ run = "echo {n} > /tmp/counter" }', f"{{ run = '{line}'" + (', into = "saved" }' if into else " }"))


@pytest.mark.parametrize("line, says", [
    ("echo {n} > /home/counter", "it may write '/home/counter'"),
    ("cat /home/x", "it may read '/home/x'"),
    ("cat /tmp/{n}", "it may read '/'"),                    # {n} may be ../../home/x
    ("grep {n} /tmp/counter", "it may read '/'"),           # ... or two words
    ("cat counter", "write full paths"),
    ("nl /tmp/counter", "a command you grew goes in tools"),
    ("{saved} /tmp/counter", "a command you grew goes in tools"),
])
def test_a_line_may_do_no_more_than_the_permissions_say(counter, line, says):
    run(counter, line)
    said = refused(counter)
    assert "handlers.toml: on.save.do[0]" in said and says in said


@pytest.mark.parametrize("line, says", [
    ("echo {n} | | cat", "sh: empty pipe stage"), ("echo {n} |", "sh: empty pipe stage"), ("cat /tmp/counter | > /tmp/counter", "sh: empty pipe stage"),
    ("echo {n} >", "sh: redirect with no file name"), ("echo {n} > /tmp/counter > /tmp/counter", "sh: more than one > in a line"),
    ("cat < /tmp/counter < /tmp/counter", "sh: more than one < in a line"), ("echo {n}; echo {n} | | cat", "sh: empty pipe stage"),
])
def test_a_line_the_kernel_always_refuses_is_refused_when_the_spec_is_checked(counter, line, says):
    """Issue #59: such a line fails each time the app runs it, so it is no app."""
    run(counter, line)
    said = refused(counter)
    assert "handlers.toml: on.save.do[0]" in said and f"the shell refuses it: {says}" in said


def test_a_line_the_kernel_refuses_only_for_an_empty_value_is_accepted(counter):
    run(counter, "echo hi > /tmp/counter{n}")
    assert "the shell refuses" not in refused(counter)
    assert appspec._line_problem(P.DEV, {"run": "echo hi > {path}"}, ()) == appspec._line_problem(P.DEV, {"run": 'echo hi > "{path}"'}, ())
    assert "the shell refuses it" in appspec._line_problem(P.DEV, {"run": "echo {path} | | cat"}, ())


def test_an_app_that_may_read_the_whole_disk_may_take_a_path_from_a_slot_in_a_quiet_read_and_only_one_that_may_write_it_all_in_a_visible_line(counter):
    """A file manager's paths come from its state. A relative path is some place inside the disk only where the app may reach all of it: a quiet read of an app that reads `/`, or a line of an app that reads and writes `/`."""
    from dataclasses import replace
    reader = replace(P.CEILING, name="t", summary="t", read=("/",), write=("/tmp",), build=False)
    assert appspec._line_problem(reader, {"run": "ls {dir}", "into": "x"}, ()) == "" and appspec._line_problem(reader, {"run": "cat {path}", "into": "x"}, ()) == ""
    assert "write full paths" in appspec._line_problem(reader, {"run": "ls {dir}"}, ())      # a visible line: the shell may stand anywhere, and the app may write only /tmp
    for line in ("rm tmp/x", "echo 1 > tmp/n"):      # fixed relative paths: not known to be in /tmp
        assert "relative path" in appspec._line_problem(reader, {"run": line}, ()), line
    assert "it would write files" in appspec._line_problem(reader, {"run": "rm tmp/x", "into": "x"}, ())
    both = replace(reader, write=("/",))
    assert appspec._line_problem(both, {"run": "rm {path}"}, ()) == "" and appspec._line_problem(both, {"run": "ls {dir}"}, ()) == ""
    assert "write full paths" in appspec._line_problem(replace(reader, read=("/tmp",)), {"run": "ls {dir}", "into": "x"}, ())


def test_a_quiet_line_only_reads_and_a_nested_step_is_found_too(counter):
    run(counter, "echo 1 > /tmp/x", into=True)
    assert "a line with into only reads: it would write files" in refused(counter)
    run_nested = '{ if = "=n > 0", then = [ { run = "rm /home/x" } ] }'
    edit(counter, "handlers.toml", "{ run = 'echo 1 > /tmp/x', into = \"saved\" }", run_nested)
    assert "on.save.do[0].then[0]" in refused(counter)


def test_a_grown_command_a_brain_and_host_data_have_to_be_asked_for(counter):
    run(counter, "nl /tmp/counter")
    edit(counter, "app.toml", 'read = ["/tmp"]', 'tools = ["nl"]\nread = ["/tmp"]')
    assert "it may read '/'" in refused(counter)            # a grown command may open any file
    edit(counter, "app.toml", 'read = ["/tmp"]', 'read = ["/"]')
    edit(counter, "tests.spec", "! run echo 2 > /tmp/counter", "! run nl /tmp/counter")
    load(counter, P.DEV)
    with pytest.raises(appspec.SpecError, match="it runs a tool that may write anywhere"):      # #42: this session's nl can write, and the app says only /tmp
        load(counter, P.DEV, writers={"nl"})
    edit(counter, "handlers.toml", "{ run = 'nl /tmp/counter' }", '{ ask = "what is {n}?" }')
    assert "say ask = true" in refused(counter)
    edit(counter, "app.toml", '\ntools = ["nl"]', "\nask = true")
    edit(counter, "tests.spec", "! run nl /tmp/counter", "! ask what is 2?")
    load(counter, P.DEV)
    assert "allows no brain call" in refused(counter, P.effective(replace(P.DEV, brain_calls=0)))
    edit(counter, "data.toml", '"tmk.telemetry"', '"host.cpu"')
    edit(counter, "handlers.toml", '{ ask = "what is {n}?" }', '{ set = { n = 0 } }')
    assert "data.toml: it reads host.cpu; say host = true" in refused(counter)


def test_the_permissions_must_fit_the_policy(counter):
    edit(counter, "app.toml", 'write = ["/tmp"]', 'write = ["/etc", "/tmp"]')
    load(counter, P.DEV)
    assert "it wants to write /etc /tmp, and the policy strict allows only /home /memory /notes /tmp" in refused(counter, STRICT)
    assert "allows only nothing" in refused(counter, P.effective(replace(P.DEV, write=())))


# ---- tests.spec -----------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line, says", [
    ("+ + | 3", "expected '3', got '2'"), ("+ + 2", "is not `input | expected`"), ("+ |", "is not `input | expected`"), ("z | 1", "z: is not a key of this app"),
    ("[Nope] | 1", "[Nope]: there is no such button"), ("(nope=1) | 1", "the form has no field 'nope'"), ("(value=x) | 1", "'x' is not a number"),
    ("+ <5> | 1", "<5>: no quiet read or request waits"), ("+ | ~ saved: 9", "expected a text with 'saved: 9'"), ("s | ! run rm /tmp/x", "it did 'run echo 0 > /tmp/counter'"),
    ("+ | ! close", "it did nothing"),
])
def test_a_test_that_fails_says_its_line_and_what_it_got(line, says):
    count, problems = run_tests(load(EXAMPLES / "counter", P.DEV).definition, f"# a comment\n\n{line}\n+ | 1\n")
    assert count == 2 and len(problems) == 1 and problems[0].startswith("tests.spec line 3: ") and says in problems[0]


def test_what_is_expected_may_hold_a_bar_after_a_mark():
    defn = {"title": "T", "on": {"go": {"do": [{"run": "cat /tmp/x | head -n 1"}]}}, "keys": {"|": ["go"]}, "view": [{"type": "text", "text": "a | b"}]}
    assert run_tests(defn, "| | ! run cat /tmp/x | head -n 1\n | ~ a | b\n") == (2, [])


@pytest.fixture
def shelves(tmp_path):
    """A copy of the shelves example (a tree beside a table) that a test may break."""
    shutil.copytree(EXAMPLES / "shelves", tmp_path / "shelves")
    return tmp_path / "shelves"


def spec_problems(folder, text, old=None, new=""):
    """The problems of tests.spec lines `text` on the app of `folder`, after replacing `old` by `new` in its view.toml: the folder's own tests are not what is tried."""
    if old:
        edit(folder, "view.toml", old, new)
    (folder / "tests.spec").write_text(" | ~ Shelves\n")
    return run_tests(load(folder, P.DEV).definition, text)[1]


@pytest.mark.parametrize("line, says", [
    ("{click physics} | 1", "{click physics}: no table row or tree item with the id 'physics' is in sight (the items under a closed parent are not)"),
    ("{toggle nope} | 1", "{toggle nope}: no tree item with the id 'nope' is in sight"),
    ("{open novels} | 1", "{open novels}: no table row with the id 'novels' is in sight"),      # (a word for tables only is never in doubt about a tree)
    ("{toggle novels} | 1", "{toggle novels}: the item 'novels' is a leaf"),
    ("{go novels} | 1", "{go novels}: is {click ID}, {open ID} or {toggle ID}"), ("{click} | 1", "{click}: is {click ID}, {open ID} or {toggle ID}"),
    ("{toggle science} {click poetry} {toggle science} {click physics} | 1", "{click physics}: no table row or tree item with the id 'physics' is in sight"),      # (what the words before it did is undone by the last one)
])
def test_a_word_for_a_row_or_an_item_says_what_is_not_there(shelves, line, says):
    problems = spec_problems(shelves, f"{line}\n")
    assert len(problems) == 1 and problems[0].startswith("tests.spec line 1: ") and says in problems[0], problems


@pytest.mark.parametrize("line, without, says", [
    ("{toggle science}", 'on_toggle = { on = "toggle", with = [ "=id" ] }\n', "the tree has no on_toggle"),
    ("{click poetry}", 'on_click = { on = "pick", with = [ "=id" ] }\n', "the tree has no on_click"),
    ("{open dune}", 'on_open = { on = "look", with = [ "=id" ] }\n', "the table has neither on_open nor on_row"),
    ("{click dune}", 'on_select = { on = "choose", with = [ "=id" ] }\n', "the table has no on_select"),
])
def test_a_word_for_a_row_or_an_item_needs_the_callback_of_the_act(shelves, line, without, says):
    assert says in spec_problems(shelves, f"{line} | 1\n", without)[0]


def test_a_click_on_a_table_with_on_row_is_the_act_the_table_would_hear(shelves):
    one_click = 'on_select = { on = "choose", with = [ "=id" ] }\non_open = { on = "look", with = [ "=id" ] }'
    row = 'on_row = { on = "look", with = [ "=id" ] }'
    assert "on_row runs on a double-click: write {open ID}" in spec_problems(shelves, "{click dune} | 1\n", one_click, row)[0]
    assert spec_problems(shelves, "{open dune} | Dune\n") == []
    assert spec_problems(shelves, "{click dune} | Dune\n", row, row + '\nactivate = "click"') == []


def test_two_blocks_with_the_same_id_are_an_error_not_a_guess(shelves):
    problems = spec_problems(shelves, "{click novels} | 1\n{click dune} | 1\n", 'item = { id = "=it.id", cells', 'item = { id = "=sel", cells')
    assert "2 blocks of the window (2, 4) have a table row or tree item with the id 'novels': give them ids that differ" in problems[0]
    assert "{click dune}: no table row or tree item with the id 'dune'" in problems[1]


def test_what_is_expected_may_be_a_cell_of_a_table_or_the_label_of_a_tree_item_in_sight(shelves):
    assert spec_problems(shelves, " | ~ Poetry\n | ~ Kindred\n{toggle science} | ~ Physics\n") == []
    assert "expected a text with 'Physics'" in spec_problems(shelves, " | ~ Physics\n")[0]      # Science is shut
    assert "expected a text with 'Quantum'" in spec_problems(shelves, "{toggle science} | ~ Quantum\n")[0]      # and Physics under it


def test_a_failing_test_refuses_the_folder_and_none_at_all_does_too(counter):
    edit(counter, "tests.spec", "(value=5) + + | 10", "(value=5) + + | 11\n+ | 2")
    assert refused(counter).count("\n") == 1                # every failing line is told
    (counter / "tests.spec").write_text("# nothing yet\n")
    assert "needs 1 to" in refused(counter)


def test_the_error_of_a_window_and_the_budget_of_the_tests_fail_a_test(monkeypatch):
    defn = {"title": "T", "state": {"n": 1}, "on": {"go": {"do": [{"set": {"n": "=1 / (n - 1)"}}]}}, "keys": {"g": ["go"]}, "view": [{"type": "text", "text": "=str(n)"}]}
    assert "the window shows the error" in run_tests(defn, "g | 1")[1][0]
    assert run_tests(defn, " | 1")[1] == []
    back = {**defn, "keys": {"g": ["go"], "b": ["back"]}, "on": {**defn["on"], "back": {"do": [{"set": {"n": 1}}]}}}
    assert "the window shows the error" in run_tests(back, "g b | 1")[1][0]      # not only the error at the end
    monkeypatch.setattr(appspec, "TESTS_SECONDS", 0.05)
    start = time.thread_time()
    assert "take more than 0.05 seconds" in run_tests(back, "b " * 50_000 + "| 1")[1][0] and time.thread_time() - start < 1      # one long line is bounded too
    monkeypatch.setattr(appspec, "TESTS_SECONDS", 5.0)
    monkeypatch.setattr(appspec, "TESTS_TOKENS", 1000)      # (the engine's tokens stop it, and the message does not blame the clock)
    why = run_tests(back, "b | 1")[1][0]
    assert "engine's budget" in why and "seconds" not in why


# ---- the command line ------------------------------------------------------------------------------------------------------------------------

def test_the_command_line_checks_against_the_policy_of_a_state_dir_and_prints_the_definition(counter, tmp_path, capsys):
    state = tmp_path / "state"
    state.mkdir()
    assert main([str(counter), "--state-dir", str(state)]) == 0 and "counter 1.0.0: ok, 17 tests pass (policy dev)" in capsys.readouterr().out
    assert main([str(counter), "--state-dir", str(state), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == load(counter, P.DEV).definition
    edit(counter, "app.toml", 'write = ["/tmp"]', 'write = ["/"]')
    P.mount(str(state), "strict", bytes(32))
    with pytest.raises(SystemExit):
        main([str(counter), "--state-dir", str(tmp_path / "typo")])
    assert "is not a folder" in capsys.readouterr().err
    assert main([str(counter), "--state-dir", str(state)]) == 1
    out = capsys.readouterr()
    assert "the policy strict allows only" in out.err and out.out == ""
    assert sorted(p.name for p in state.iterdir()) == ["policy.tmk"]      # nothing was installed


# ---- `:app DIR` -------------------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.ck.close()


def said(w, type_="output"):
    return [e["text"] for e in w.ck.events() if e["type"] == type_][-1]


def window(w, name):
    return next(x for x in w.desk.snapshot()["windows"] if x["name"] == name)


def test_app_dir_installs_the_folder_an_edit_changes_the_open_window_and_undo_goes_back(world, counter):
    w = world
    assert w.ck.submit(f":app {counter}")["ok"] and "counter 1.0.0: 17 tests pass, installed" in said(w)
    entry = w.ui.apps()["counter"]
    assert entry.by == "user" and not entry.web and same_json(entry.definition, load(counter, P.DEV).definition)
    assert w.ui.keys()["f8"] == "app:counter"
    wid = window(w, "counter")["win"]
    w.press(wid, "+")
    assert w.ck.submit(f":app {counter}")["ok"] and "nothing changed" in said(w)
    edit(counter, "view.toml", 'label = "Reset"', 'label = "Zero"')
    (counter / "tests.spec").write_text("+ [Zero] | 0\n")
    assert w.ck.submit(f":app {counter}/")["ok"] and w.find(wid, "Zero") and w.text(wid).startswith("1 ")      # the same window, its state kept
    edit(counter, "view.toml", 'label = "Zero"', 'label = "Nil"')
    assert not w.ck.submit(f":app {counter}")["ok"] and "[Zero]: there is no such button" in said(w, "error") and w.find(wid, "Zero")      # a failed test changes nothing
    assert w.ck.submit(":undo-ui")["ok"] and w.find(wid, "Reset") and w.text(wid).startswith("1 ")


def test_app_dir_is_judged_by_the_policy_of_the_session_and_not_refused_for_what_looks_like_a_credential(world, counter):
    """A spec folder the user typed is theirs (R4): a key-shaped value in it is no reason to refuse it."""
    edit(counter, "state.toml", 'saved = ""', f'saved = "gh{"p_" + ("aZ3" * 12)[:36]}"')
    assert world.ck.submit(f":app {counter}")["ok"] and not [e for e in world.ck.events() if e["type"] == "error"] and "counter" in world.ui.apps()
    (counter / "tests.spec").write_text(" | ~ no such text\n")
    assert not world.ck.submit(f":app {counter}")["ok"] and "no such text" in said(world, "error")
    edit(counter, "app.toml", 'write = ["/tmp"]', 'write = ["/"]')
    world.ck.gate.policy = STRICT
    assert not world.ck.submit(f":app {counter}")["ok"] and "the policy strict allows only" in said(world, "error")


def test_a_window_an_app_and_a_brain_cannot_install_a_folder(tmp_path, counter):
    line = f":app {counter}"
    brain = FakeBrain("b", [reply({"kind": "run", "cmd": line}), reply({"kind": "open_app", "name": str(counter)})])
    w = World(tmp_path, (brain,))
    w.ui.put_app("sly", {"title": "S", "on": {"go": {"do": [{"run": line}]}}, "view": [{"type": "button", "label": "Go", "on_click": {"on": "go"}}]}, "user")
    w.press(w.desk.open("sly"), "Go")
    end = time.time() + 5
    while not any(e["type"] == "error" for e in w.ck.events()) and time.time() < end:
        time.sleep(0.01)
    assert "no app called" in said(w, "error")
    for ask in ("please make it", "please open it"):
        w.ck.submit(ask)
    assert len(brain.calls) >= 2 and list(w.ui.apps()) == ["sly"]
    w.ck.close()


def test_a_desktop_with_no_room_for_a_window_installs_nothing(world, counter, monkeypatch):
    monkeypatch.setattr(desktop, "MAX_WINDOWS", 0)
    assert not world.ck.submit(f":app {counter}")["ok"] and "close one first" in said(world, "error") and world.ui.apps() == {}


# ---- #47: [permissions] hosts -------------------------------------------------------------------------------------------------------------------------
def with_hosts(counter, text):
    edit(counter, "app.toml", 'write = ["/tmp"]', f'write = ["/tmp"]\nask = true\nhosts = {text}')      # hosts count for an app that asks


def test_the_hosts_an_app_needs_are_read_as_plain_host_names(counter):
    assert load(counter, P.DEV).hosts == ()
    with_hosts(counter, '["wttr.in", "Open-Meteo.com.", "bücher.de", "wttr.in"]')
    assert load(counter, P.DEV).hosts == ("wttr.in", "open-meteo.com", "xn--bcher-kva.de")


@pytest.mark.parametrize("text, says", [
    ('"wttr.in"', "hosts is a list of texts"), ("[1]", "hosts is a list of texts"), ('[".example.com"]', "can only be typed by you"),
    ('["https://wttr.in"]', "host name only"), ('["wttr.in:80"]', "without a port"), ('["a b"]', "no spaces"), ('[""]', "give a host name"),
    ('["*.example.com"]', "not a valid host name"), (str([f"h{i}.example" for i in range(9)]), "at most 8 hosts")])
def test_a_bad_hosts_entry_is_refused_with_the_reason(counter, text, says):
    with_hosts(counter, text)
    assert says in refused(counter)


def test_hosts_the_session_policy_would_refuse_keep_the_app_from_being_installed(counter):
    from tmk.gate import Gate
    with_hosts(counter, '["wttr.in"]')
    load(counter, P.DEV)      # a check without a session knows no flags
    assert load(counter, P.DEV, host_problem=Gate(P.DEV).host_problem).hosts == ("wttr.in",)
    for gate in (Gate(P.OFFLINE), Gate(P.STRICT, net_allow=("other.example",)), Gate(P.effective(P.replace(P.STRICT, name="lists", hosts=("a.example",))))):
        with pytest.raises(appspec.SpecError, match=r"app.toml: \[permissions\] hosts: it wants to fetch wttr.in, and "):
            load(counter, gate.policy, host_problem=gate.host_problem)
    assert load(counter, P.STRICT, host_problem=Gate(P.STRICT, net_allow=("wttr.in",)).host_problem).hosts == ("wttr.in",)


# ---- #68: requests, triggers and hosts in a folder ----------------------------------------------------------------------------------------------

NAG = '''
[on.back]
args = ["text"]
do = [ { set = { saved = "=text" } } ]

[on.oops]
args = ["why"]
do = [ { set = { saved = "=why" } } ]

[on.nag]
do = [ { ask = "n is {n}", reply = { on = "back" }, failed = { on = "oops" } } ]

[[triggers]]
at = "open"
on = "nag"

[[triggers]]
every = "15m"
on = "nag"
'''


@pytest.fixture
def nagging(counter):
    """The counter, asking a brain from its open trigger and every 15 minutes, with the reply and the failure in handlers of its own."""
    with (counter / "handlers.toml").open("a", encoding="utf-8") as f:
        f.write(NAG)
    edit(counter, "app.toml", '# ask = true ', 'ask = true ')
    (counter / "tests.spec").write_text(" | 0\n+ | 1\n | ! ask n is 0\n", encoding="utf-8")      # (the counter's own lines answer its quiet read, which a request now follows)
    return counter


def test_a_folder_says_its_hosts_only_when_it_asks_and_no_other_file_can(counter):
    assert "hosts" not in load(counter, P.DEV).definition
    edit(counter, "app.toml", 'write = ["/tmp"]', 'write = ["/tmp"]\nhosts = ["wttr.in"]')      # an app that does not ask has no use for hosts: they are left out, nobody is asked about them
    assert "hosts" not in load(counter, P.DEV).definition and load(counter, P.DEV).hosts == ()
    edit(counter, "app.toml", 'hosts = ["wttr.in"]', "ask = true")
    assert load(counter, P.DEV).definition["hosts"] == []                         # an app that asks and names no host fetches nothing at all (an empty list is no host, not "none named")
    edit(counter, "app.toml", "\nask = true", '\nask = true\nhosts = ["wttr.in", "Open-Meteo.com."]')
    assert load(counter, P.DEV).definition["hosts"] == ["wttr.in", "open-meteo.com"]
    for file in ("handlers.toml", "state.toml", "data.toml"):
        text = (counter / file).read_text(encoding="utf-8")
        (counter / file).write_text('hosts = ["x.example"]\n' + text, encoding="utf-8")
        assert f"{file}: unknown key 'hosts'" in refused(counter)
        (counter / file).write_text(text, encoding="utf-8")
    assert load(counter, P.DEV)


def test_a_request_from_an_open_trigger_and_a_timer_is_a_folder_that_loads_and_passes_its_trial(nagging):
    spec = load(nagging, P.DEV)
    assert spec.definition["triggers"] == [{"at": "open", "on": "nag"}, {"every": "15m", "on": "nag"}] and spec.definition["on"]["nag"]["do"][0]["reply"] == {"on": "back"}
    edit(nagging, "app.toml", "ask = true ", "# ask = true ")
    assert "handlers.toml: on.nag.do[0]: it asks a brain; say ask = true" in refused(nagging)       # any request needs it


@pytest.mark.parametrize("old, new, says", [
    ('every = "15m"', 'every = "4m"', "handlers.toml: triggers[1]: every is text such as"),
    ('at = "open"', 'at = "later"', 'handlers.toml: triggers[0]: at is "open"'),
    ('on = "nag"\n\n[[triggers]]\nevery', 'on = "nope"\n\n[[triggers]]\nevery', "handlers.toml: triggers[0]: no handler 'nope'"),
    ('do = [ { set = { saved = "=why" } } ]', 'do = [ { run = "ls" } ]', "handlers.toml: on.oops.do[0]: run without into is not allowed in a handler that a trigger or a reply calls"),
    ('do = [ { set = { saved = "=text" } } ]', 'do = [ { open = "calc" } ]', "handlers.toml: on.back.do[0]: open is not allowed in a handler that a trigger or a reply calls"),
    ('failed = { on = "oops" }', 'failed = { on = "back", with = [1] }', "handlers.toml: on.nag.do[0].failed: handler 'back' takes 1 values, and a reply gives its text first"),
    ('args = ["why"]\ndo = [ { set = { saved = "=why" } } ]', 'args = []\ndo = [ { set = { saved = "x" } } ]', "handlers.toml: on.nag.do[0].failed: handler 'oops' takes 0 values, and a reply gives its text first"),
])
def test_a_wrong_request_or_trigger_names_the_file_and_where(nagging, old, new, says):
    edit(nagging, "handlers.toml", old, new)
    assert says in refused(nagging)


def test_a_file_a_request_attaches_must_be_readable_by_the_permissions_and_a_computed_path_is_any_a_slot_could_be(nagging):
    edit(nagging, "handlers.toml", 'failed = { on = "oops" }', 'failed = { on = "oops" }, attach = ["/home/a.txt"]')
    assert "handlers.toml: on.nag.do[0].attach[0]: '/home/a.txt'" in refused(nagging)
    edit(nagging, "app.toml", 'read = ["/tmp"]', 'read = ["/home", "/tmp"]')
    load(nagging, P.DEV)
    edit(nagging, "handlers.toml", 'attach = ["/home/a.txt"]', "attach = [\"='/home/' + str(n)\"]")
    assert "on.nag.do[0].attach[0]" in refused(nagging)                            # `n` could be `../etc/passwd`
    edit(nagging, "app.toml", 'read = ["/home", "/tmp"]', 'read = ["/"]')
    assert load(nagging, P.DEV).definition["on"]["nag"]["do"][0]["attach"] == ["='/home/' + str(n)"]


def test_tests_spec_opens_the_window_with_its_open_triggers_and_answers_fails_and_ticks_the_timers(nagging):
    defn = load(nagging, P.DEV).definition
    assert run_tests(defn, " | ! ask n is 0\n<sunny> | ~ saved: sunny\nfail | ~ saved: sample problem\n+ + every | ! ask n is 2\n+ every <rain> | ~ saved: rain\n"
                     "every fail | ~ saved: sample problem\n") == (6, [])
    count, problems = run_tests(defn, "<x> fail | 0\n<x> <y> | 0\n")
    assert (count, problems) == (2, ["tests.spec line 1: fail: no request waits to fail", "tests.spec line 2: <y>: no quiet read or request waits for an answer"])      # answered already
    count, problems = run_tests(defn, "nope | 0\n")
    assert "is not a key of this app, [Button], (field=value), <answer>, {click ID}, {open ID}, {toggle ID}, {size 60x20}, {shot}, wait SECONDS, tick, every or fail" in problems[0]
    assert run_tests(defn, "+ | ! ask n is 0\n")[1] == ["tests.spec line 1: expected the app to 'ask n is 0', it did nothing"]      # what a word did, not what opening did


def test_wait_moves_the_sample_clock_and_has_ten_seconds_at_most():
    defn = {"title": "T", "state": {"n": 0}, "tick": 250, "on": {"tick": {"do": [{"set": {"n": "=n + 1"}}]}},
            "view": [{"type": "display", "text": "=str(n)"}, {"type": "text", "text": "a line of 19 chars"}]}
    assert run_tests(defn, "wait 1 | 5\nwait 0.5 wait 0.5 | 5\nwait 2 | 9\nwait 10 | 41\n") == (4, [])      # the open runs the tick once: 1, then four a second
    bad = run_tests(defn, "wait 0 | 1\nwait 11 | 1\nwait | 1\n{size 40x1} | fits\n")[1]
    assert [p.split(": ", 2)[-1] for p in bad] == ["is wait SECONDS, from more than 0 to 10 (wait 1)"] * 3 + ["expected 'fits', got '1'"]      # `fits` is a word of `use` only


def test_a_bar_inside_a_word_is_no_bar_and_two_buttons_of_one_name_are_told():
    assert appspec._split("[A|B] wait 1") == ("[A|B] wait 1", "") and appspec._split("[A|B] | ~ x") == ("[A|B] ", "~ x") and appspec._split("(a=b|c) <x|y>|5") == ("(a=b|c) <x|y>", "5")
    assert appspec._split("[Go] | ~ a|b") == ("[Go] ", "~ a|b") and appspec._split("[Go] | 3|4") == ("[Go] | 3", "4")      # as before: a bar of the text counts
    go = {"label": "Go", "on_click": {"on": "go"}}
    defn = {"title": "T", "state": {"n": 0}, "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}}, "view": [{"type": "display", "text": "=str(n)"}, {"type": "buttons", "items": [go, {**go, "label": "A|B"}]}]}
    assert run_tests(defn, "[A|B] | 1\n[A|B] [A|B] | 2\n")[1] == []
    defn["view"][1]["items"].append(go)
    assert run_tests(defn, "[Go] | 1\n")[1] == ["tests.spec line 1: [Go]: there are 2 buttons with that name: write [Go #1] to [Go #2] for the one you mean, in the order of the window"]


def test_two_buttons_of_one_label_are_told_apart_by_their_order_and_a_button_called_so_is_still_that_button():
    def at(n):
        return {"label": "Go", "on_click": {"on": f"go{n}"}}
    on = {f"go{n}": {"do": [{"set": {"n": n}}]} for n in (1, 2)}
    defn = {"title": "T", "state": {"n": 0}, "on": on, "view": [{"type": "display", "text": "=str(n)"}, {"type": "buttons", "items": [at(1), {"label": "Other", "on_click": {"on": "go1"}}, at(2)]}]}
    assert run_tests(defn, "[Go #1] | 1\n[Go #2] | 2\n[Go #1] | 1\n") == (3, [])
    assert run_tests(defn, "[Go #3] | 1\n")[1] == ["tests.spec line 1: [Go #3]: there are only 2 buttons named 'Go': [Go #1] to [Go #2]"]
    defn["view"][1]["items"].append({"label": "Go #2", "on_click": {"on": "go1"}})      # a button with that very label is the one that [Go #2] means
    assert run_tests(defn, "[Go #2] | 1\n")[1] == []

def test_a_part_may_be_what_a_person_reads_in_a_button_a_field_or_a_meter_not_only_in_a_text():
    defn = {"title": "Dice", "on": {"go": {"do": []}}, "state": {"n": 3},
            "view": [{"type": "buttons", "items": [{"label": "Roll 3d6", "on_click": {"on": "go"}}, {"label": "Reset", "on_click": {"on": "go"}}]},
                     {"type": "form", "fields": [{"name": "who", "value": "Ada"}], "submit": {"on": "go"}, "submit_label": "Send"}, {"type": "meters", "items": [{"label": "Memory", "value": 0.5}]}]}
    assert run_tests(defn, " | ~ Roll 3d6\n | ~ Reset\n | ~ who: Ada\n | ~ Send\n | ~ Memory\n") == (5, [])
    assert "expected a text with 'Roll 4d6'" in run_tests(defn, " | ~ Roll 4d6\n")[1][0]


def test_a_bar_between_two_words_is_only_a_separator_unless_the_app_maps_that_key():
    defn = {"title": "T", "state": {"n": 0}, "on": {"go": {"do": [{"set": {"n": "=n + 1"}}]}}, "view": [{"type": "text", "text": "=n"}, {"type": "button", "label": "Go", "on_click": {"on": "go"}}]}
    assert run_tests(defn, "[Go] | [Go] | ~ 2") == (1, [])      # as a brain writes `(name=milk) | [Save] | ~ milk`


def test_tests_spec_runs_the_steps_behind_a_visible_line_as_if_it_ran_and_a_fail_word_makes_the_line_fail_instead():
    defn = {"title": "T", "state": {"note": "", "seen": ""}, "view": [{"type": "text", "text": "=note"}, {"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "go"}}]}],
            "on": {"go": {"do": [{"run": "rm x", "failed": {"on": "bad"}}, {"set": {"note": "done"}}, {"run": "ls"}]}, "bad": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}}}
    assert run_tests(defn, "[Go] | ~ done\n[Go] | ! run ls\n[Go] fail | ~ sample problem\n") == (3, [])
    assert run_tests(defn, "[Go] fail | ~ done\n")[1] == ["tests.spec line 1: expected a text with 'done', the window shows ['T', 'sample problem', '[Go]']"]      # the steps behind the line did not run
