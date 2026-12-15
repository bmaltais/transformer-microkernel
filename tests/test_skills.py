"""skills.tmk (tmk/skills.py): the layer, the skills that ship, the match of a request, the files of /skills, the prompt and the `:skill` lines.
A scratch state dir per test; the real kernel only for the files."""
import os
import pathlib
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import World

from tmk import components as complib
from tmk import introspect, uifiles
from tmk import skills as S
from tmk import userfs as UF
from tmk.runtime import Runtime
from tmk.security import Trust

H = bytes(range(32))
GUI = [("make me an app to track my habits", True), ("build an app to track brain's token consumption (input and output) overtime", True),
       ("I want a nice calculator", True), ("make the weather app prettier", True), ("restyle my timer", True), ("design a habit tracker app", True),
       ("what is the weather", False), ("count the lines in a.txt", False), ("make a tool that reverses text", False), ("show top in the terminal", False),
       ("list the files in /home", False), ("what does the layers command say", False), ("rename the command foo to bar", False)]


@pytest.fixture
def layer(tmp_path):
    return S.SkillLayer(UF.StateDir(str(tmp_path / "s")), H)


def own(when="do the thing", text="how to do it", ref=None, by="user"):
    return {"when": when, "text": text, "ref": ref or {}, "by": by}


def put(layer, name, entry, by="user"):
    layer.change(lambda doc: doc["skills"].__setitem__(name, entry), by, f"skill {name}")


def shipped_dir(tmp_path, name="mine", front=None, text="the text", ref=None):
    d = tmp_path / "ship" / name
    (d / "ref").mkdir(parents=True)
    (d / "skill.md").write_text(f"---\nname: {name}\nwhen: a thing\n---\n{text}\n" if front is None else front)
    for p, t in (ref or {}).items():
        (d / "ref" / p).parent.mkdir(parents=True, exist_ok=True)
        (d / "ref" / p).write_text(t)
    return str(tmp_path / "ship")


# ---- the skills that ship ---------------------------------------------------------------------------------------------------------
def test_every_skill_that_ships_checks_and_gui_app_is_the_first():
    folders = {n for n in os.listdir(S.SHIPPED) if os.path.isdir(os.path.join(S.SHIPPED, n))}
    assert set(S.shipped()) == folders and "gui-app" in folders       # a damaged folder is not offered: here it would be a bug
    g = S.shipped()["gui-app"]
    assert not g.own and g.on and g.by == "host" and g.trust == Trust.KEYBOARD
    assert len(g.text) <= S.TEXT_MAX and "/skills/gui-app/ref/reminders" in g.text
    assert sorted(g.ref) == ["components.md", "reminders/app.json", "reminders/face.html", "talk.md", "terminal/app.json", "terminal/face.html", "testing.md"]
    assert g.files()["skill.md"].startswith("---\nname: gui-app\nwhen: ") and g.files()["ref/reminders/app.json"] == g.ref["reminders/app.json"]


def test_a_folder_is_read_with_its_files_and_a_damaged_one_is_not_offered(tmp_path):
    root = shipped_dir(tmp_path, ref={"a.txt": "ref a", "sub/b.txt": "ref b"})
    shipped_dir(tmp_path, "nofront", front="no front matter\n")
    shipped_dir(tmp_path, "wrong", front="---\nname: other\nwhen: x\n---\ntext\n")
    shipped_dir(tmp_path, "huge", text="x" * (S.TEXT_MAX + 1))
    shipped_dir(tmp_path, "bigref", ref={"r.txt": "x" * (S.REF_FILE_MAX + 1)})
    shipped_dir(tmp_path, "Bad Name")
    got = S.shipped(root)
    assert sorted(got) == ["mine"] and got["mine"].text == "the text" and got["mine"].ref == {"a.txt": "ref a", "sub/b.txt": "ref b"}


# ---- the layer --------------------------------------------------------------------------------------------------------------------
def test_a_skill_is_read_from_its_folder_until_the_user_changes_it_and_nothing_is_copied_into_the_layer(tmp_path):
    layer = S.SkillLayer(UF.StateDir(str(tmp_path / "s")), H, shipped_dir(tmp_path))
    assert list(layer.skills()) == ["mine"] and not os.path.exists(layer._file.path)      # the file is not even made
    assert layer.skills()["mine"].text == "the text" and not layer.skills()["mine"].own
    put(layer, "mine", own("my own when", "my text", {"x.txt": "xx"}))
    s = layer.skills()["mine"]
    assert s.own and s.text == "my text" and s.when == "my own when" and s.ref == {"x.txt": "xx"} and s.by == "user"      # an own version replaces the shipped one by name
    put(layer, "extra", own())
    assert list(layer.skills()) == ["extra", "mine"]


def test_off_and_on_are_changes_with_a_manifest_and_undo_takes_them_back(layer, tmp_path):
    assert layer.switch("gui-app", False, "user") == "gui-app is off"
    assert "gui-app" not in layer.skills() and layer.skills(only_on=False)["gui-app"].on is False
    assert layer.switch("gui-app", False, "user") == "gui-app is already off" and layer.generation == 2
    m = introspect.layers(layer._file.path.rsplit("/", 1)[0])[-1]
    assert (m.name, m.type.name) == ("skills", "PACK") and [(c.kind, c.name, c.example) for c in m.manifest.capabilities] == [("rule", "skill gui-app off", ":skill on gui-app")]
    assert m.manifest.changelog[0].reason == "skill gui-app off" and "gui-app" not in m.manifest.summary
    assert layer.undo("user").startswith("undid: skill gui-app off") and "gui-app" in layer.skills()
    layer.switch("gui-app", False, "user")
    assert layer.switch("gui-app", True, "user") == "gui-app is on" and layer.doc["off"] == []
    with pytest.raises(S.SkillsError, match="no skill called nope"):
        layer.switch("nope", True, "user")
    with pytest.raises(S.SkillsError, match="nothing to undo"):
        S.SkillLayer(UF.StateDir(str(tmp_path / "fresh")), H).undo("user")


def test_the_layer_survives_a_restart_and_an_outside_edit_is_picked_up(tmp_path):
    state = UF.StateDir(str(tmp_path / "s"))
    a = S.SkillLayer(state, H)
    put(a, "mine", own(ref={"d/f.txt": "ref"}))
    a.switch("gui-app", False, "user")
    b = S.SkillLayer(state, H)
    assert list(b.skills()) == ["mine"] and b.skills()["mine"].ref == {"d/f.txt": "ref"}
    b.switch("gui-app", True, "user")
    assert "gui-app" in a.skills()      # `skills()` polls: the other writer's change is seen at once


@pytest.mark.parametrize("name,entry,why", [
    ("Bad", own(), "skill name"), ("on", own(), "skill name"), ("a" * 40, own(), "skill name"),
    ("ok", {**own(), "extra": 1}, "no setting called extra"), ("ok", own(when="two\nlines"), "plain text on one line"), ("ok", own(when="x" * 201), "at most 200"),
    ("ok", own(text=""), "must be text"), ("ok", own(text="x" * 4097), "at most 4096"), ("ok", own(text="a\x01b"), "plain text"),
    ("ok", own(by="web"), "by: user, host or brain"), ("ok", own(ref={"../x": "t"}), "reference file is named"), ("ok", own(ref={"a/b/c/d": "t"}), "reference file is named"),
    ("ok", own(ref={"f": "x" * 8193}), "at most 8192"), ("ok", own(ref={f"f{i}": "t" for i in range(9)}), "at most 8 files")])
def test_a_skill_that_is_not_valid_is_refused_and_the_file_is_as_it_was(layer, name, entry, why):
    layer.switch("gui-app", False, "user")
    before = pathlib.Path(layer._file.path).read_bytes()
    with pytest.raises(S.SkillsError, match=why):
        put(layer, name, entry)
    assert pathlib.Path(layer._file.path).read_bytes() == before and layer.doc["skills"] == {}


def test_a_document_with_a_name_off_twice_or_too_many_skills_is_refused(layer):
    with pytest.raises(S.SkillsError, match="different skill names"):
        layer.change(lambda doc: doc.__setitem__("off", ["a", "a"]), "user", "x")
    with pytest.raises(S.SkillsError, match="at most 32"):
        layer.change(lambda doc: doc["skills"].update({f"s{i}": own() for i in range(33)}), "user", "x")


# ---- the match --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("request_text,wanted", GUI)
def test_the_words_of_a_request_choose_gui_app_on_the_machine(request_text, wanted):
    got = S.matching(request_text, S.shipped()["gui-app"])
    assert bool(got) is wanted, (request_text, got)


def test_what_is_in_brackets_never_chooses_and_the_best_skills_come_first(tmp_path):
    mk = lambda n, when: S.Skill(n, when, "t", {}, False, True, "host")
    a, b, c = mk("alpha", "paint the fence (not a roller)"), mk("beta", "paint a roller or a brush"), mk("gamma", "roller")
    assert S.matching("a roller please", a) == [] and S.matching("paint with a roller", a) == ["paint"]
    assert [s.name for s in S.needed("paint with a brush", [a, b, c])] == ["beta", "alpha"]
    assert [s.name for s in S.needed("paint the roller brush", [c, b, a], limit=2)] == ["beta", "alpha"]
    assert S.needed("nothing here", [a, b, c]) == []


# ---- the files of /skills ---------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    layer = S.SkillLayer(UF.StateDir(str(tmp_path_factory.mktemp("skillfiles") / "s")), H)
    put(layer, "mine", own("my when", "my text", {"d/f.txt": "ref text"}))
    put(layer, "theirs", own("brain wrote it", "their text", by="brain:b"))
    layer.switch("gui-app", True, "user")
    noted = []
    r = Runtime(str(tmp_path_factory.mktemp("skillkernel")))
    r.mount("/skills", lambda vfs: uifiles.folders(vfs, lambda: {n: (s.files(), None if s.trust >= Trust.KEYBOARD else s.trust) for n, s in layer.skills().items()},
                                                  lambda low, name: noted.append((low, name))))
    r.noted, r.layer = noted, layer
    yield r
    r.close()


def read(rt, line):
    res = rt.run(line)
    assert not res["aborted"], res
    return res["text"]


def test_ls_and_cat_read_the_skills_that_are_on_and_nothing_can_be_written(rt):
    assert read(rt, "ls /skills").split() == ["gui-app/", "mine/", "theirs/"]
    assert read(rt, "ls /skills/gui-app").split() == ["ref/", "skill.md"] and read(rt, "ls /skills/gui-app/ref").split() == ["components.md", "reminders/", "talk.md", "terminal/", "testing.md"]
    assert read(rt, "ls /skills/gui-app/ref/reminders").split() == ["app.json", "face.html"]
    assert read(rt, "cat /skills/gui-app/skill.md").startswith("---\nname: gui-app\nwhen: ") and '"title":"Reminders"' in read(rt, "cat /skills/gui-app/ref/reminders/app.json")
    assert read(rt, "cat /skills/mine/ref/d/f.txt") == "ref text" and "my text" in read(rt, "cat /skills/mine/skill.md")
    for line in ("echo x > /skills/mine/skill.md", "echo x > /skills/new", "rm /skills/mine/skill.md", "mv /skills/mine /skills/other"):
        read(rt, line)
        assert "my text" in read(rt, "cat /skills/mine/skill.md") and "new" not in read(rt, "ls /skills").split(), line


def test_a_file_made_at_a_lower_trust_says_so_when_read_and_the_user_s_do_not(rt):
    rt.noted.clear()
    read(rt, "cat /skills/mine/skill.md")
    read(rt, "cat /skills/gui-app/skill.md")
    assert rt.noted == []
    assert "their text" in read(rt, "cat /skills/theirs/skill.md") and rt.noted == [(Trust.MODEL, "theirs")]


def test_a_skill_that_is_off_has_no_files_and_one_that_is_turned_on_again_has(rt):
    rt.layer.switch("mine", False, "user")
    assert read(rt, "ls /skills").split() == ["gui-app/", "theirs/"]
    rt.layer.switch("mine", True, "user")
    assert "mine/" in read(rt, "ls /skills").split()


# ---- the prompt and the lines of the cockpit ---------------------------------------------------------------------------------------
@pytest.fixture
def world(tmp_path):
    made = []

    def make(*replies, shipped_root=S.SHIPPED):
        w = World(tmp_path, [FakeBrain("b", list(replies))])
        w.skills = w.ck.skills = S.SkillLayer(w.state, H, shipped_root)
        w.rt.state = w.state      # `:layers`, `:explain` and the layer lines read the state dir
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def prompt(w, line):
    brain = w.ck.router.brains[0]
    assert w.ck.submit(line)["ok"]
    return brain.calls[-1][1]


def texts(ck):
    return [e["text"] for e in ck.events() if e["type"] == "output"]


def test_every_request_lists_the_skills_that_are_on_and_a_request_that_needs_one_has_its_whole_text(world):
    w = world(reply(say="ok"), reply(say="ok"), reply(say="ok"))
    g = S.shipped()["gui-app"]
    text = complib.fill(g.text, w.components.elements())      # the place of the elements is filled with the layer's list
    plain, matched = prompt(w, "what is the weather"), prompt(w, "make me an app to track my habits")
    line = f"gui-app: {g.when}"
    assert line in plain and line in matched and "cat /skills/NAME/skill.md" in plain and text not in plain
    assert text in matched and matched.count(text) == 1 and "this request needs it" in matched
    assert plain.index("Skills (") < plain.index("Request: ") and matched.index(text) < matched.index("Request: ")
    w.ck.submit(":skill off gui-app")
    again = prompt(w, "make me an app to track my habits")
    assert line not in again and text not in again and "Skills (" not in again      # off: not listed, not given, and no empty heading


def test_the_text_of_a_skill_a_brain_wrote_is_not_above_model_trust_and_nothing_gives_it_rights(world):
    w = world(reply(say="ok"))
    put(w.skills, "pottery", own("make pottery", "throw it on the wheel", by="brain:b"))
    brain = w.ck.router.brains[0]
    text, low, _ = w.ck._compose("please make pottery", (), (), "", None, [], [], [], Trust.KEYBOARD, frozenset())
    assert "throw it on the wheel" in text and low == Trust.MODEL
    assert w.ck._compose("please make bread", (), (), "", None, [], [], [], Trust.KEYBOARD, frozenset())[1] == Trust.KEYBOARD
    assert brain.calls == []


def test_a_follow_up_of_the_same_turn_does_not_repeat_the_text(world):
    w = world()
    g = S.shipped()["gui-app"]
    first = w.ck._compose("make an app", (), (), "", None, [], [], [], Trust.KEYBOARD, frozenset())[0]
    follow = w.ck._compose("make an app", (), (), "", "prev", [], [], [], Trust.KEYBOARD, frozenset(), follow=True)[0]
    text = complib.fill(g.text, w.components.elements())
    assert text in first and text not in follow and f"gui-app: {g.when}" in follow


def test_a_bare_cockpit_has_no_skills_and_a_prompt_as_before(tmp_path):
    w = World(tmp_path, [FakeBrain("b", [reply(say="ok")])])
    assert w.ck.skills is None and "Skills (" not in prompt_of(w, "make me an app")
    with pytest.raises(ValueError, match="no skills layer"):
        w.ck._m_skill([])
    assert w.ck._skills_trust(()) == (Trust.KEYBOARD, "")
    w.ck.close()


def prompt_of(w, line):
    assert w.ck.submit(line)["ok"]
    return w.ck.router.brains[0].calls[-1][1]


def test_skill_lists_shows_turns_off_and_on_and_undoes(world):
    w = world()
    put(w.skills, "mine", own("my when", "my text", {"d/f.txt": "ref"}))
    w.ck.submit(":skill")
    listing = texts(w.ck)[-1]
    assert listing.splitlines()[0].split() == ["skill", "from", "when"] and any(r.split()[:3] == ["gui-app", "on", "shipped"] for r in listing.splitlines())
    assert any(r.split()[:3] == ["mine", "on", "own"] for r in listing.splitlines())
    w.ck.submit(":skill mine")
    shown = texts(w.ck)[-1]
    assert shown.startswith("mine: on, your own\nwhen: my when\n\nmy text") and "/skills/mine/ref/d/f.txt (3 characters)" in shown
    w.ck.submit(":skill off gui-app")
    assert texts(w.ck)[-1] == "gui-app is off" and "gui-app" not in w.skills.skills()
    w.ck.submit(":skill")
    assert any(r.split()[:3] == ["gui-app", "off", "shipped"] for r in texts(w.ck)[-1].splitlines())
    w.ck.submit(":skill gui-app")
    assert texts(w.ck)[-1].startswith("gui-app: off, ships with tmk-os")
    w.ck.submit(":skill on gui-app")
    assert texts(w.ck)[-1] == "gui-app is on"
    w.ck.submit(":skill off gui-app")
    w.ck.submit(":skill undo")
    assert texts(w.ck)[-1].startswith("undid: skill gui-app off") and "gui-app" in w.skills.skills()


@pytest.mark.parametrize("line,why", [(":skill nope", "no skill called nope"), (":skill off nope", "no skill called nope"), (":skill off", "usage: :skill off NAME"),
                                      (":skill on a b", "usage: :skill on NAME"), (":skill undo now", "usage: :skill"), (":skill a b", "usage: :skill \\[NAME\\]")])
def test_skill_lines_that_do_not_fit_say_how_to_type_them(world, line, why):
    w = world()
    w.ck.submit(line)
    errors = [e["text"] for e in w.ck.events() if e["type"] == "error"]
    assert errors and re.search(why, errors[-1]), errors


def test_a_read_of_skills_takes_the_trust_of_the_skill_and_a_user_s_skill_is_not_web_text(world):
    w = world()
    put(w.skills, "theirs", own(by="brain:b"))
    assert w.ck._window_trust("/skills/gui-app/skill.md") == (Trust.KEYBOARD, "")
    assert w.ck._window_trust("/skills/theirs/skill.md") == (Trust.MODEL, "theirs") and w.ck._window_trust("/skills") == (Trust.MODEL, "theirs")
    assert w.ck._window_trust("/") == (Trust.MODEL, "theirs")      # a line that reads everything may read it too
    w.skills.switch("theirs", False, "user")
    assert w.ck._window_trust("/") == (Trust.KEYBOARD, "")


def test_skills_are_a_layer_like_the_others_and_complete_by_name(world):
    w = world(reply(say="ok"))
    w.ck.submit(":skill off gui-app")
    w.ck.submit(":layers")
    assert any(line.split()[0] == "skills" for line in texts(w.ck)[-1].splitlines())
    w.ck.submit(":explain skills")
    assert "skill gui-app off" in texts(w.ck)[-1] and ":skill on gui-app" in texts(w.ck)[-1]
    assert w.ck.complete(":skill g") == ["gui-app"] and w.ck.complete(":skill o") == ["off", "on"] and w.ck.complete(":ski") == [":skill"]
    assert w.ck.complete(":skill off ") == sorted(w.skills.skills(only_on=False))
    layers = prompt_of(w, "what is the weather").split("\n\n")[0]
    assert layers.startswith("Layers of this system") and "skills.tmk" not in layers and "\nskills:" not in layers      # the layer lines leave it out, as they do ui and style
