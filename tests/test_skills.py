"""skills.tmk (tmk/skills.py): the layer, the skills that ship, the match of a request, the files of /skills (the writes are in tests/test_os_files.py), the prompt and the layer lines.
A scratch state dir per test; the real cockpit only for the files."""
import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import World

from tmk import components as complib
from tmk import skills as S
from tmk import userfs as UF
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


def switch(layer, name, on, by="user"):
    """Turn a skill or an element on or off, as `touch` and `rm` of its `off` file do (`osfiles.py`)."""
    layer.change(lambda doc: doc.__setitem__("off", [n for n in doc["off"] if n != name] + ([] if on else [name])), by, f"{name} {'on' if on else 'off'}")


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
    assert sorted(g.ref) == ["components.md", "fetch.md", "reminders/app.json", "reminders/face.html", "talk.md", "terminal/app.json", "terminal/face.html", "testing.md"]
    assert g.files()["skill.md"].startswith("---\nname: gui-app\nwhen: ") and g.files()["ref/reminders/app.json"] == g.ref["reminders/app.json"]


def test_the_terminal_example_does_not_take_the_name_or_icon_the_desk_keeps_for_tmks_own_terminal():
    """3e2: a terminal app made from the example was shown as "term (app)": the desk shows no app as "Terminal" (desktop/overlay/bridge.ts `titleOf`, `glyph`)."""
    d = json.loads(S.shipped()["gui-app"].ref["terminal/app.json"])
    assert d["title"] != "Terminal" and d.get("icon") != "console"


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


def test_the_layer_survives_a_restart_and_an_outside_edit_is_picked_up(tmp_path):
    state = UF.StateDir(str(tmp_path / "s"))
    a = S.SkillLayer(state, H)
    put(a, "mine", own(ref={"d/f.txt": "ref"}))
    switch(a, "gui-app", False)
    b = S.SkillLayer(state, H)
    assert "gui-app" not in b.skills() and b.skills()["mine"].ref == {"d/f.txt": "ref"}
    switch(b, "gui-app", True)
    assert "gui-app" in a.skills()      # `skills()` polls: the other writer's change is seen at once


@pytest.mark.parametrize("name,entry,why", [
    ("Bad", own(), "skill name"), ("a" * 40, own(), "skill name"),
    ("ok", {**own(), "extra": 1}, "no setting called extra"), ("ok", own(when="two\nlines"), "plain text on one line"), ("ok", own(when="x" * (S.WHEN_MAX + 1)), f"at most {S.WHEN_MAX}"),
    ("ok", own(text=""), "must be text"), ("ok", own(text="x" * (S.TEXT_MAX + 1)), f"at most {S.TEXT_MAX}"), ("ok", own(text="a\x01b"), "plain text"),
    ("ok", own(by="web"), "by: user, host or brain"), ("ok", own(ref={"../x": "t"}), "reference file is named"), ("ok", own(ref={"a/b/c/d": "t"}), "reference file is named"),
    ("ok", own(ref={"f": "x" * (S.REF_FILE_MAX + 1)}), f"at most {S.REF_FILE_MAX}"), ("ok", own(ref={f"f{i}": "t" for i in range(S.REF_FILES_MAX + 1)}), f"at most {S.REF_FILES_MAX} files")])
def test_a_skill_that_is_not_valid_is_refused_and_the_file_is_as_it_was(layer, name, entry, why):
    switch(layer, "gui-app", False)
    before = pathlib.Path(layer._file.path).read_bytes()
    with pytest.raises(S.SkillsError, match=why):
        put(layer, name, entry)
    assert pathlib.Path(layer._file.path).read_bytes() == before and layer.doc["skills"] == {}


def test_a_document_with_a_name_off_twice_or_too_many_skills_is_refused(layer):
    with pytest.raises(S.SkillsError, match="different skill names"):
        layer.change(lambda doc: doc.__setitem__("off", ["a", "a"]), "user", "x")
    with pytest.raises(S.SkillsError, match=f"at most {S.MAX_SKILLS}"):
        layer.change(lambda doc: doc["skills"].update({f"s{i}": own() for i in range(S.MAX_SKILLS + 1)}), "user", "x")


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


# ---- the files of /skills (a real cockpit: the writes are in tests/test_os_files.py) -------------------------------------------------
def test_ls_and_cat_read_the_skills_that_are_on_and_the_off_file_of_one_that_is_off(ck):
    put(ck.skills, "mine", own("my when", "my text", {"d/f.txt": "ref text"}))
    ls = lambda path: ck.runtime.run(f"ls {path}")["text"].split()
    cat = lambda path: ck.runtime.run(f"cat {path}")["text"]
    assert {"gui-app/", "mine/"} <= set(ls("/skills")) and ls("/skills/gui-app") == ["ref/", "skill.md"] and ls("/skills/gui-app/ref") == ["components.md", "fetch.md", "reminders/", "talk.md", "terminal/", "testing.md"]
    assert ls("/skills/gui-app/ref/reminders") == ["app.json", "face.html"]
    assert cat("/skills/gui-app/skill.md").startswith("---\nname: gui-app\nwhen: ") and '"title":"Reminders"' in cat("/skills/gui-app/ref/reminders/app.json")
    assert cat("/skills/mine/ref/d/f.txt") == "ref text" and "my text" in cat("/skills/mine/skill.md")
    switch(ck.skills, "mine", False)
    assert sorted(ls("/skills/mine")) == ["off", "ref/", "skill.md"]      # a skill that is off keeps its files and says so


def test_a_file_made_at_a_lower_trust_says_so_when_read_and_the_user_s_do_not_and_a_skill_filled_with_a_brain_s_element_is_worth_no_more(ck):
    put(ck.skills, "mine", own())
    put(ck.skills, "theirs", own("brain wrote it", "their text", by="brain:b"))
    noted = []
    ck._window_read = lambda low, name: noted.append((low, name))
    read = lambda path: ck.runtime.run(f"cat {path}")["text"]
    read("/skills/mine/skill.md")
    read("/skills/gui-app/skill.md")
    assert noted == [] and "their text" in read("/skills/theirs/skill.md") and set(noted) == {(Trust.MODEL, "theirs")}
    noted.clear()
    ck.desktop.components.change(lambda doc: doc["elements"].__setitem__("stars", {"use": "five stars", "css": "tmk-stars{color:red}", "by": "brain:x"}), "brain:x", "element stars")      # the skill lists it: it is that brain's text now
    assert "- stars: five stars" in read("/skills/gui-app/skill.md") and set(noted) == {(Trust.MODEL, "gui-app")}


# ---- the prompt and the lines of the cockpit ---------------------------------------------------------------------------------------
@pytest.fixture
def world(tmp_path):
    made = []

    def make(*replies, shipped_root=S.SHIPPED):
        w = World(tmp_path, [FakeBrain("b", list(replies))])
        w.skills = w.ck.skills = S.SkillLayer(w.state, H, shipped_root)
        w.rt.state = w.state      # `/sys/layers.json`, `explain` and the layer lines read the state dir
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
    switch(w.skills, "gui-app", False)
    again = prompt(w, "make me an app to track my habits")
    assert line not in again and text not in again and "gui-app" not in again      # off: not listed, not given
    assert "core: " not in plain and "tiny-c: " in plain      # (core is the system prompt: not in the index)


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


def prompt_of(w, line):
    assert w.ck.submit(line)["ok"]
    return w.ck.router.brains[0].calls[-1][1]


def test_the_trust_of_a_skill_is_its_makers_and_a_users_skill_is_not_web_text(world):
    w = world()
    put(w.skills, "theirs", own(by="brain:b"))
    assert w.skills.skills()["gui-app"].trust == Trust.KEYBOARD and w.skills.skills()["theirs"].trust == Trust.MODEL      # (a read takes it from the file: tests/test_os_files.py)
    switch(w.skills, "theirs", False)
    assert w.skills.skills(only_on=False)["theirs"].trust == Trust.MODEL      # off or on, its files are there to read: the trust stays with them


def test_skills_are_a_layer_like_the_others_and_explain_names_the_file_that_undoes_an_off(world):
    w = world(reply(say="ok"))
    switch(w.skills, "gui-app", False)
    assert "skills" in [row["name"] for row in w.ck.facts.read("layers", False)[0]]      # /sys/layers.json
    w.ck.submit("explain skills")
    assert "skill gui-app off" in texts(w.ck)[-1] and "rm /skills/gui-app/off" in texts(w.ck)[-1]
    layers = prompt_of(w, "what is the weather").split("\n\n")[0]
    assert layers.startswith("Layers of this system") and "skills.tmk" not in layers and "\nskills:" not in layers      # the layer lines leave it out, as they do ui and style


def test_the_fetch_recipe_says_the_network_is_off_by_default_and_a_new_host_is_held_for_approval():
    """3e2: a brain that followed the recipe met a failing fetch with no hint that the network is opt-in or that an unlisted host waits for `:approve`."""
    text = S.shipped()["gui-app"].ref["fetch.md"]
    assert "network is off unless" in text and '"hosts"' in text and "held for the person's :approve" in text and "this one too" not in text
