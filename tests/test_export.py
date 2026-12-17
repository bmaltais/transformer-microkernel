"""tools/tmk-export: what was made inside a world is copied into a worktree of the repo, checked, and never anything else. Scratch worlds are built with the layers
themselves (UILayer, SkillLayer, ComponentLayer, StyleLayer), the repo is a scratch git repo that holds a copy of packs/, and no tmk runs."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("tmk_export", ROOT / "tools" / "tmk-export" / "export.py")
X = importlib.util.module_from_spec(spec)
sys.modules["tmk_export"] = X
spec.loader.exec_module(X)
import tomlpatch as T

from tmk import appspec
from tmk import components as C
from tmk import policy as P
from tmk import skills as K
from tmk import style as ST
from tmk import uilayer as U
from tmk import userfs as UF
from tmk.jsonlayer import same_json

H = bytes(range(32))
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(where, *args):
    r = subprocess.run(["git", "-C", str(where), *args], check=False, capture_output=True, text=True, env=GIT_ENV, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.fixture
def repo(tmp_path):
    """A scratch repo with a copy of packs/ on main, and a worktree `wt` on a branch of its own."""
    main = tmp_path / "repo"
    shutil.copytree(ROOT / "packs", main / "packs", ignore=shutil.ignore_patterns("*.tmk"))
    git(tmp_path, "init", "-q", "-b", "main", str(main))
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "base")
    git(main, "worktree", "add", "-q", "-b", "feat/export", str(tmp_path / "wt"))
    return main, tmp_path / "wt"


@pytest.fixture
def world(tmp_path):
    """A world's state dir with its layers, as a person or a brain left them."""
    state = UF.StateDir(str(tmp_path / "world"))
    return state


def run(capsys, *args):
    code = X.main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def dock():
    return appspec.load(ROOT / "packs/apps/src/dock", P.DEV).definition


def put_app(state, name, defn, by="brain:claude", web=False):
    U.UILayer(state, H).put_app(name, defn, by, web=web)


def args(world, repo, *more):
    return ["--state-dir", world.path, "--repo", repo[0], "--into", repo[1], *more]


# ---- an app that was changed ---------------------------------------------------------------------------------------------------------------

def test_a_changed_dock_is_patched_in_its_files_with_its_comments_and_compiles_to_what_is_inside(world, repo, capsys):
    inside = dock()
    face = inside["face"]
    assert face.count("transform .22s") == 1
    inside["face"] = face.replace("transform .22s", "transform .18s")
    inside["state"] = {**inside["state"], "size": 64}
    inside["tick"] = 1500
    put_app(world, "dock", inside)
    src = repo[1] / "packs/apps/src/dock"
    before = {f: (src / f).read_text() for f in ("style.toml", "state.toml", "data.toml", "handlers.toml", "app.toml")}
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    assert "wrote   app:dock" in out and "bump version in packs/apps/src/dock/app.toml" in out
    assert (src / "style.toml").read_text() == before["style.toml"].replace("transform .22s", "transform .18s")      # the face block and nothing else, comments included
    assert (src / "state.toml").read_text() == before["state.toml"].replace("size = 56", "size = 64")
    assert (src / "data.toml").read_text() == before["data.toml"].replace("tick = 2000", "tick = 1500")
    assert (src / "handlers.toml").read_text() == before["handlers.toml"] and (src / "app.toml").read_text() == before["app.toml"]
    shipped = json.loads((repo[1] / "packs/apps/dock.json").read_text())
    assert shipped["name"] == "dock" and same_json(shipped["def"], inside)
    assert same_json(appspec.load(src, P.DEV).definition, inside)
    assert " 4 files changed" in out or "packs/apps/dock.json" in out
    assert git(repo[0], "log", "--oneline").count("\n") == 1      # nothing was committed
    assert (repo[0] / "packs/apps/dock.json").read_text() == git(repo[0], "show", "HEAD:packs/apps/dock.json")


def test_a_changed_handler_and_a_removed_key_are_patched_one_block_at_a_time(world, repo, capsys):
    inside = dock()
    inside["on"] = {**inside["on"], "pin": {**inside["on"]["pin"], "args": ["id", "at", "why"]}}
    del inside["on"]["move"]
    del inside["tick"]
    put_app(world, "dock", inside)
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    src = repo[1] / "packs/apps/src/dock"
    handlers = (src / "handlers.toml").read_text()
    assert code in (0, 1), out + err
    assert 'args = [ "id", "at", "why" ]' in handlers and "[on.move]" not in handlers and "[on.unpin]" in handlers
    assert "tick" not in (src / "data.toml").read_text() and "[data]" in (src / "data.toml").read_text()
    assert same_json(X.compiled(src).definition, inside)


def test_the_same_dock_is_listed_as_same_and_nothing_is_written(world, repo, capsys):
    put_app(world, "dock", dock())
    code, out, _ = run(capsys, "--state-dir", world.path, "--repo", repo[0], "--list")
    assert code == 0 and "dock" in out and "same" in out and "brain:claude" in out
    code, out, _ = run(capsys, *args(world, repo), "--no-build")
    assert code == 0 and "wrote" not in out and git(repo[1], "status", "--short") == ""


# ---- a new app ---------------------------------------------------------------------------------------------------------------------------

def test_a_new_app_gets_a_whole_spec_folder_that_loads_and_equals_the_app_inside(world, repo, capsys):
    inside = appspec.load(ROOT / "examples/apps/counter", P.DEV).definition
    put_app(world, "tally", inside, by="brain:claude")
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    folder = repo[1] / "packs/apps/src/tally"
    assert sorted(f.name for f in folder.iterdir()) == sorted(f for f in X.APP_FILES if (folder / f).exists()) and {"app.toml", "view.toml", "tests.spec", "CHANGELOG.md"} <= {f.name for f in folder.iterdir()}
    loaded = appspec.load(folder, P.DEV)
    assert same_json(loaded.definition, inside) and loaded.tests >= 1 and loaded.name == "tally"
    assert same_json(json.loads((repo[1] / "packs/apps/tally.json").read_text())["def"], inside)
    assert " new " in out or "new" in out


def test_a_new_app_a_brain_made_with_no_about_line_is_exported_with_an_empty_summary(world, repo, capsys):
    inside = {k: v for k, v in appspec.load(ROOT / "examples/apps/counter", P.DEV).definition.items() if k != "about"}
    put_app(world, "bare", inside, by="brain:claude")
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    folder = repo[1] / "packs/apps/src/bare"
    loaded = appspec.load(folder, P.DEV)
    assert same_json(loaded.definition, inside) and "bare" in out


def test_a_new_app_that_runs_a_command_and_asks_a_brain_says_so_in_its_permissions(world, repo):
    inside = {"title": "Ask", "about": "asks", "state": {"q": ""}, "view": [{"type": "button", "label": "Go", "on": "go"}],
              "on": {"go": {"do": [{"run": "cat /sys/apps.json"}, {"ask": "hello"}]}}}
    perm = X.infer_permissions(inside)
    assert perm["ask"] is True and perm["read"] == ["/sys"] and perm["host"] is False      # the folder of the file: how a scope is judged


# ---- the permissions the run lines need ----------------------------------------------------------------------------------------------------

BRAINS = {"state": {"name": ""}, "on": {"turnon": {"do": [{"run": "grep -v off /etc/brains/off > /tmp/boff"}, {"run": "echo x > /tmp/x"}, {"run": "echo on > /etc/brains/off"}]}}}


def with_brains(**more):
    inside = dock()
    return {**inside, "state": {**inside["state"], **BRAINS["state"]}, "on": {**inside["on"], **BRAINS["on"]}, **more}


def test_the_folders_a_changed_apps_run_lines_use_are_added_to_its_permissions_under_one_comment(world, repo, capsys):
    inside = with_brains()
    put_app(world, "dock", inside)
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    src = repo[1] / "packs/apps/src/dock"
    perms = __import__("tomllib").loads((src / "app.toml").read_text())["permissions"]
    assert perms["read"] == ["/etc/brains"] and perms["write"] == ["/etc/brains", "/tmp"]      # a file's folder, not the file
    assert (src / "app.toml").read_text().count(X.ADDED) == 1 and "[permissions] write gets /etc/brains /tmp" in out
    assert same_json(appspec.load(src, P.DEV).definition, inside)


def test_the_line_a_brain_wrote_in_the_brains_app_exports_when_the_whole_disk_is_read(world, repo, capsys):
    src = repo[1] / "packs/apps/src/mdview"      # declares read = ["/"], which the {name} of the line asks for (it may be a word and a path)
    inside = appspec.load(src, P.DEV).definition
    inside = {**inside, "state": {**inside["state"], "name": ""}, "on": {**inside["on"], "turnon": {"do": [{"run": "grep -v {name} /etc/brains/off > /tmp/boff"}]}}}
    put_app(world, "mdview", inside)
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    perms = __import__("tomllib").loads((src / "app.toml").read_text())["permissions"]
    assert perms["read"] == ["/"] and perms["write"] == ["/tmp"] and (src / "app.toml").read_text().count(X.ADDED) == 1


def test_what_an_apps_permissions_already_say_is_kept_as_it_is(world, repo, capsys):
    toml = repo[1] / "packs/apps/src/files/app.toml"
    inside = appspec.load(repo[1] / "packs/apps/src/files", P.DEV).definition
    inside = {**inside, "on": {**inside["on"], **BRAINS["on"]}, "state": {**inside["state"], **BRAINS["state"]}}
    before = toml.read_text()
    put_app(world, "files", inside)
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    assert toml.read_text() == before and X.ADDED not in out      # read and write "/" cover both lines: nothing is added, no byte changes


def test_files_an_app_declares_are_not_widened_to_their_folder():
    defn = {"state": {}, "on": {"go": {"do": [{"run": "cat /sys/brains.json /sys/engines.json"}]}}}
    asked = {"read": ["/sys/brains.json", "/sys/engines.json"]}
    assert appspec.needed(defn, asked)["read"] == asked["read"]
    assert appspec.needed(defn, {"read": ["/sys/brains.json"]})["read"] == ["/sys/brains.json", "/sys"]      # a file not declared still asks for its folder


def test_a_new_apps_derived_permissions_are_marked_too(world, repo, capsys):
    inside = {"title": "Brains", "about": "turns brains on", **BRAINS, "view": [{"type": "buttons", "items": [{"label": "Go", "on_click": {"on": "turnon"}}]}]}
    put_app(world, "turner", inside)
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    text = (repo[1] / "packs/apps/src/turner/app.toml").read_text()
    assert text.count(X.ADDED) == 1 and text.index(X.ADDED) < text.index("read = ") and 'write = [ "/etc/brains", "/tmp" ]' in text


def test_a_line_that_fails_for_another_reason_than_a_missing_permission_is_refused_and_nothing_stays(world, repo, capsys):
    inside = with_brains()
    inside["on"] = {**inside["on"], "turnon": {"do": [{"run": "grep -v {name} etc/brains/off > /tmp/boff"}]}}      # a relative path: no permission makes it right
    put_app(world, "dock", inside)
    before = (repo[1] / "packs/apps/src/dock/app.toml").read_text()
    code, out, _ = run(capsys, *args(world, repo), "--no-build")
    assert code == 1 and "FAILED" in out and "relative path" in out
    assert (repo[1] / "packs/apps/src/dock/app.toml").read_text() == before and git(repo[1], "status", "--short") == ""


def test_a_line_that_may_touch_the_whole_disk_is_not_given_it(world, repo, capsys):
    inside = with_brains()
    inside["on"] = {**inside["on"], "turnon": {"do": [{"run": "cat /tmp/{name}"}]}}      # {name} may be a way up to the root
    put_app(world, "dock", inside)
    code, out, _ = run(capsys, *args(world, repo), "--no-build")
    assert code == 1 and "FAILED" in out and git(repo[1], "status", "--short") == ""


def test_the_permissions_are_not_in_the_compiled_definition(world, repo, capsys):
    inside = with_brains()
    put_app(world, "dock", inside)
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    shipped = json.loads((repo[1] / "packs/apps/dock.json").read_text())["def"]
    assert same_json(shipped, inside) and "permissions" not in shipped and "read" not in shipped and "write" not in shipped


# ---- the other kinds -----------------------------------------------------------------------------------------------------------------------

def test_the_persons_own_skill_is_written_and_a_new_one_too(world, repo, capsys):
    base = K.shipped(str(ROOT / "packs/skills"))["edit-app"]
    layer = K.SkillLayer(world, H)
    layer.change(lambda d: d["skills"].update({"edit-app": {"when": base.when, "text": base.text + "\nOne more line.", "ref": {}, "by": "user"},
                                               "notes-tidy": {"when": "tidy the notes", "text": "Do it.", "ref": {"a.md": "ref text"}, "by": "brain:claude"}}), "user", "t")
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    assert (repo[1] / "packs/skills/edit-app/skill.md").read_text() == (ROOT / "packs/skills/edit-app/skill.md").read_text().rstrip("\n") + "\nOne more line.\n"
    assert K.parse("notes-tidy", {"skill.md": (repo[1] / "packs/skills/notes-tidy/skill.md").read_text(), "ref/a.md": (repo[1] / "packs/skills/notes-tidy/ref/a.md").read_text()}).ref == {"a.md": "ref text"}


def test_a_changed_component_and_a_new_theme_are_written(world, repo, capsys):
    el = C.shipped(str(ROOT / "packs/components"))["chip"]
    C.ComponentLayer(world, H).change(lambda d: d["elements"].update({"chip": {"use": el.use, "css": el.css + "\n.x{color:red}", "by": "user", **({"js": el.js} if el.js else {})}}), "user", "t")
    theme = {"dark": True, "colors": ST.bundled_themes()["dark"]["colors"]}
    ST.StyleLayer(world, H).change(lambda d: d.setdefault("themes", {}).update({"mine": theme}), "user", "t")
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    assert (repo[1] / "packs/components/chip/element.css").read_text().endswith("\n.x{color:red}")
    assert json.loads((repo[1] / "packs/themes/mine.json").read_text()) == theme


def write_tools(world, **sources):
    path = Path(world.path) / "code" / "ext_tools.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"kind": "tas", "name": n, "source": s, "usage": f"{n} X", "frame": "TMKS1", "generation": 1} for n, s in sources.items()]))


def test_a_replaced_shipped_tool_goes_to_its_pack_file_and_a_tool_no_pack_has_only_when_named(world, repo, capsys):
    peek = (ROOT / "packs/devkit/peek.c").read_text()
    write_tools(world, peek=peek + "// changed\n", mine="int mine(int argc, char **argv) { return 0; }\n", rev=(ROOT / "packs/textkit/rev.c").read_text())
    code, out, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 0, out + err
    assert (repo[1] / "packs/devkit/peek.c").read_text() == peek + "// changed\n"
    assert not (repo[1] / "packs/devkit/mine.c").exists() and "same    tool:rev" not in out      # rev is the pack's own: nothing to write
    assert "bump the version of packs/devkit/pack.toml" in out
    code, out, err = run(capsys, *args(world, repo), "mine", "--no-build")
    pack = (repo[1] / "packs/devkit/pack.toml").read_text()
    assert code == 0 and (repo[1] / "packs/devkit/mine.c").read_text().startswith("int mine") and 'name = "mine"' in pack and 'source = "mine.c"' in pack
    assert 'path = "README.md"' in pack and pack.index('name = "mine"') < pack.index("[[file]]")      # the new row is before the files, and the pack still loads
    tomllib_pack = __import__("tomllib").loads(pack)
    assert [t["name"] for t in tomllib_pack["tool"]] == ["peek", "brainset", "mine"]


def test_a_changed_tool_builds_with_tc_in_the_real_kernel(world, repo, capsys):
    from tmk.kernel import KERNEL_BIN
    from tmk.runner import ENGINE
    if not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)):
        pytest.skip("run ./build.sh first")
    peek = (ROOT / "packs/devkit/peek.c").read_text()
    write_tools(world, peek=peek + "// changed\n")
    code, out, err = run(capsys, *args(world, repo), "peek")
    assert code == 0 and "CHECK" not in out, out + err
    write_tools(world, peek="int peek(int argc, char **argv) { return nope; }\n")
    code, out, _ = run(capsys, *args(world, repo), "peek")
    assert code == 1 and "CHECK   tool:peek" in out


# ---- what is refused -----------------------------------------------------------------------------------------------------------------------

def test_an_app_that_web_text_shaped_is_refused_and_not_written(world, repo, capsys):
    put_app(world, "tally", appspec.load(ROOT / "examples/apps/counter", P.DEV).definition, by="brain:claude", web=True)
    code, out, _ = run(capsys, *args(world, repo), "--no-build")
    assert "refused" in out and "web text shaped it" in out and not (repo[1] / "packs/apps/tally.json").exists() and git(repo[1], "status", "--short") == ""
    code, out, _ = run(capsys, *args(world, repo), "tally", "--no-build")
    assert code == 1 and "refused app:tally" in out


def test_a_tool_that_web_text_shaped_is_refused_and_not_written(world, repo, capsys):
    peek = (ROOT / "packs/devkit/peek.c").read_text()
    write_tools(world, peek=peek + "// changed\n")
    path = Path(world.path) / "code" / "ext_tools.json"
    path.write_text(json.dumps([e | {"web": True} for e in json.loads(path.read_text())]))
    code, out, _ = run(capsys, *args(world, repo), "peek", "--no-build")
    assert code == 1 and "refused tool:peek" in out and (repo[1] / "packs/devkit/peek.c").read_text() == peek


def test_anything_that_looks_like_a_secret_is_refused_whatever_the_kind(world, repo, capsys):
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    defn = appspec.load(ROOT / "examples/apps/counter", P.DEV).definition | {"about": f"counts, token {token}"}
    put_app(world, "tally", defn)
    K.SkillLayer(world, H).change(lambda d: d["skills"].update({"leaky": {"when": "w", "text": f"use {token}", "ref": {}, "by": "user"}}), "user", "t")
    write_tools(world, leak=f"int leak(int a, char **b) {{ puts(\"{token}\"); return 0; }}\n")
    _, out, _ = run(capsys, *args(world, repo), "--no-build")
    assert out.count("looks like a secret: github") == 3 and token not in out
    assert git(repo[1], "status", "--short") == ""


def test_state_notes_history_trace_memory_and_conversations_are_never_exported_even_when_named(world, repo, capsys):
    for word in ("state", "notes", "history", "trace", "memory", "conversations"):
        code, _, err = run(capsys, *args(world, repo), word)
        assert code == 2 and "never exported" in err, word
    assert "state, notes, history, trace, memory, conversations" in run(capsys, "--state-dir", world.path, "--repo", repo[0], "--list")[1]


def test_export_writes_only_into_a_worktree_on_a_branch_that_is_not_main(world, repo, capsys):
    put_app(world, "tally", appspec.load(ROOT / "examples/apps/counter", P.DEV).definition)
    code, _, err = run(capsys, "--state-dir", world.path, "--into", repo[0], "--no-build")
    assert code == 2 and "never main" in err and not (repo[0] / "packs/apps/tally.json").exists()
    git(repo[1], "checkout", "-q", "--detach")
    code, _, err = run(capsys, *args(world, repo), "--no-build")
    assert code == 2 and "no branch" in err
    code, _, err = run(capsys, "--state-dir", world.path, "--repo", repo[0], "--into", repo[0] / "packs", "--no-build")
    assert code == 2 and "not the top of a git worktree" in err


def test_the_world_is_read_from_a_copy_and_is_not_changed(world, repo, capsys):
    put_app(world, "dock", dict(dock(), tick=1500))
    before = {p: p.read_bytes() for p in Path(world.path).rglob("*") if p.is_file()}
    run(capsys, *args(world, repo), "--no-build")
    assert {p: p.read_bytes() for p in Path(world.path).rglob("*") if p.is_file()} == before
    assert not [p for p in Path(X.tempfile.gettempdir()).glob("tmk-export-*") if p.is_dir() and (p / "ui.tmk").exists()]


# ---- the TOML patcher ---------------------------------------------------------------------------------------------------------------------

TEXT = '''# the file's own words
panel = "dock"          # an end comment
face = \'\'\'
<style>a{color:red}</style>
\'\'\'

# the window
[window]
w = 10   # wide
h = 5
'''


def test_the_patcher_replaces_a_value_where_it_stands_and_keeps_every_other_byte():
    out, lost = T.set_root(TEXT, "panel", "dock2")
    assert out == TEXT.replace('panel = "dock"          # an end comment', 'panel = "dock2"') and lost == 0
    out, _ = T.set_root(TEXT, "face", "<b>x</b>\nsecond line of a longer face text, long enough for a block, more than sixty characters wide\n")
    assert out.startswith("# the file's own words\npanel") and out.endswith("# the window\n[window]\nw = 10   # wide\nh = 5\n") and "'''\n<b>x</b>" in out
    out, _ = T.set_table(TEXT, "window", {"h": 6, "d": [1, 2]})
    assert out == TEXT.replace("h = 5\n", "h = 6\nd = [ 1, 2 ]\n")
    out, _ = T.set_table(TEXT, "window", {"w": T.DELETE})
    assert out == TEXT.replace("w = 10   # wide\n", "")


def test_the_patcher_puts_a_new_root_key_before_the_tables_and_a_new_table_at_the_end():
    out, _ = T.set_root(TEXT, "icon", "x")
    assert out.index("icon") < out.index("[window]") and out.index("icon") > out.index("face")
    import tomllib
    assert tomllib.loads(out)["icon"] == "x"
    out, _ = T.set_blocks(TEXT, "state", {"n": 1})
    assert out.endswith("h = 5\n\n[state]\nn = 1\n") and tomllib.loads(out)["state"] == {"n": 1}
    out, lost = T.set_blocks(TEXT, "window", {"w": 1})
    assert out.endswith("[window]\nw = 1\n") and "# the window" in out and lost == 0      # the comment above a table is not the table's


def test_replacing_or_deleting_blocks_leaves_no_extra_blank_lines():
    three = "[[view]]\ntype = \"a\"\n\n[[view]]\ntype = \"b\"\n\n[[view]]\ntype = \"c\"\n"
    out, _ = T.set_blocks(three, "view", [{"type": "x"}, {"type": "y"}])
    assert out == "[[view]]\ntype = \"x\"\n\n[[view]]\ntype = \"y\"\n"
    out, _ = T.set_blocks(three, "view", [{"type": "x"}])
    assert out == "[[view]]\ntype = \"x\"\n"
    out, _ = T.set_blocks(three + "\n[state]\nn = 1\n", "view", [{"type": "x"}])
    assert out == "[[view]]\ntype = \"x\"\n\n[state]\nn = 1\n"
    out, _ = T.set_blocks(three, "view", T.DELETE)
    assert out == ""
    last = "[[view]]\ntype = \"a\"\n\n[[view]]\ntype = \"b\"\n"
    out, _ = T.set_blocks(last, "view", [{"type": "a"}])
    assert out == "[[view]]\ntype = \"a\"\n"


def test_every_text_the_writer_makes_reads_back_exactly():
    import tomllib
    values = {"s": 'a "quoted" \\ back', "multi": "line one\nline two\n" * 5, "tab": "a\tb", "uni": "café — \U0001f600", "del": "x\x7fy", "n": 3, "f": 1.5, "t": True, "l": [1, "a", [2]], "d": {"a": {"b": [1, {"c": 2}]}},
              "begin_nl": "\nstarts with a new line, and is long enough to be a block of text for sure, yes", "ends_q": "it ends with a quote'\nand has a second line, long enough for a block, yes"}
    for k, v in values.items():
        assert tomllib.loads(T.entry(k, v)) == {k: v}, k
    part = {"s": "x", "view": [{"type": "text", "text": "hi"}, {"type": "text", "text": "yo"}], "state": {"a": 1}, "on": {"go": {"do": [{"run": "ls"}]}}}
    assert tomllib.loads(T.emit_file(part)) == part


def test_every_shipped_spec_folder_compiles_to_its_json_and_a_face_goes_whole_into_style_toml(tmp_path):
    """The spec folder is the source of an app that has one: its compiled definition (the face included, in style.toml) is exactly packs/apps/NAME.json. A new app exports with its face."""
    for folder in sorted((ROOT / "packs" / "apps" / "src").iterdir()):
        shipped = json.loads((ROOT / "packs" / "apps" / f"{folder.name}.json").read_text(encoding="utf-8"))["def"]
        assert same_json(X.compiled(folder).definition, shipped), folder.name
    for name in ("files", "mdview"):
        assert "face = " in (ROOT / "packs" / "apps" / "src" / name / "style.toml").read_text(encoding="utf-8")
    for face in ("<b>one line</b>", "<style>b{color:red}</style>\n<b>two lines, long enough to be a block of the file, more than sixty characters wide</b>\n"):
        defn = {"title": "F", "about": "a face", "state": {"n": 0}, "face": face}
        files = X.split_app("faced", defn)
        assert "face = " in files["style.toml"]
        folder = tmp_path / str(len(face)) / "faced"
        folder.mkdir(parents=True)
        for f, text in files.items():
            (folder / f).write_text(text, encoding="utf-8")
        assert X.compiled(folder).definition["face"] == face


def test_an_app_that_loses_its_view_and_gets_one_again_round_trips_and_keeps_the_comment(tmp_path):
    folder = tmp_path / "dock"
    shutil.copytree(ROOT / "packs/apps/src/dock", folder)
    full = appspec.load(folder, P.DEV).definition
    gone = {k: v for k, v in full.items() if k != "view"}
    X.patch_app_folder(folder, full, gone)      # the view goes: a file of one comment is left
    assert (folder / "view.toml").read_text().lstrip().startswith("#") and "[[view]]" not in (folder / "view.toml").read_text()
    X.patch_app_folder(folder, gone, full)      # and comes back, as a list of tables written after the comment
    text = (folder / "view.toml").read_text()
    assert text.count("[[view]]") == len(full["view"]) and text.lstrip().startswith("#")
    assert same_json(X.compiled(folder).definition, full)
    X.patch_app_folder(folder, full, gone)      # and goes once more
    assert same_json(X.compiled(folder).definition, gone)


def test_a_folder_that_says_no_view_gets_the_view_the_json_of_the_repo_still_holds(tmp_path):
    folder = tmp_path / "dock"
    shutil.copytree(ROOT / "packs/apps/src/dock", folder)
    full = appspec.load(folder, P.DEV).definition
    (folder / "view.toml").write_text("# the app has no view: its face is all of it\n")
    X.patch_app_folder(folder, full, full)      # old and new agree (the JSON), the folder does not
    assert (folder / "view.toml").read_text().count("[[view]]") == len(full["view"])
    assert same_json(X.compiled(folder).definition, full)
