"""A world follows what ships (LiveLayer.follow_shipped, run at a start by Cockpit.follow_shipped): an own entry that is a copy of a shipped skill, element or app, of the version now or of one the
world was offered (state/shipped-seen), stops masking the shipped item; one the person or a brain changed away from every shipped version stays, and one line says the shipped one differs.
A scratch state dir per test; a "start" is a new layer over the same state dir and a shipped folder of that version."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain
from test_desktop import World

from tmk import components as C
from tmk import skills as S
from tmk import uilayer as U
from tmk import userfs as UF

H = bytes(range(32))


def skill_root(tmp_path, version, text):
    d = tmp_path / version / "gui"
    d.mkdir(parents=True)
    (d / "skill.md").write_text(f"---\nname: gui\nwhen: a thing\n---\n{text}\n")
    return str(tmp_path / version)


def element_root(tmp_path, version, css):
    d = tmp_path / version / "card"
    d.mkdir(parents=True)
    (d / "element.md").write_text("---\nname: card\nuse: a card\n---\n<b>x</b>\n")
    (d / "element.css").write_text(css)
    return str(tmp_path / version)


@pytest.fixture
def state(tmp_path):
    return UF.StateDir(str(tmp_path / "s"))


def seen(state):
    with open(os.path.join(state.path, "shipped-seen"), encoding="utf-8") as f:
        return json.load(f)


# ---- skills ------------------------------------------------------------------------------------------------------------------------
def skill_copy(text, by="user"):
    return {"when": "a thing", "text": text, "ref": {}, "by": by}


def start_skills(state, root):
    layer = S.SkillLayer(state, H, root)
    return layer, layer.follow_shipped()


def test_a_copy_of_a_shipped_skill_follows_its_upgrade(tmp_path, state):
    v1, v2 = skill_root(tmp_path, "v1", "old text"), skill_root(tmp_path, "v2", "new text")
    layer, notes = start_skills(state, v1)
    assert notes == [] and layer.skills()["gui"].text == "old text"
    layer.change(lambda d: d["skills"].__setitem__("gui", skill_copy("old text")), "brain:x", "installed gui")      # a brain installs the shipped skill, as the person's own
    assert layer.skills()["gui"].own
    layer, notes = start_skills(state, v2)      # tmk is upgraded
    assert layer.skills()["gui"].text == "new text" and not layer.skills()["gui"].own
    assert layer.doc["skills"] == {} and "gui" in notes[0] and "follows" in notes[0]
    assert start_skills(state, v2)[1] == []      # said once


def test_a_copy_of_the_shipped_skill_of_now_is_dropped_with_no_record_yet(tmp_path, state):
    v1 = skill_root(tmp_path, "v1", "old text")
    S.SkillLayer(state, H, v1).change(lambda d: d["skills"].__setitem__("gui", skill_copy("old text")), "user", "copy")      # a world from before the record
    layer, notes = start_skills(state, v1)
    assert not layer.skills()["gui"].own and layer.doc["skills"] == {} and notes


def test_a_skill_the_person_changed_stays_and_one_line_says_the_shipped_one_differs(tmp_path, state):
    v1, v2, v3 = (skill_root(tmp_path, v, t) for v, t in (("v1", "old text"), ("v2", "new text"), ("v3", "newer text")))
    layer, _ = start_skills(state, v1)
    layer.change(lambda d: d["skills"].__setitem__("gui", skill_copy("my own text")), "user", "mine")
    layer, notes = start_skills(state, v2)
    assert layer.skills()["gui"].text == "my own text" and layer.skills()["gui"].own      # the person's work is never overwritten
    assert len(notes) == 1 and "gui" in notes[0] and "differs from the shipped" in notes[0] and "rm -r /skills/NAME" in notes[0]
    assert start_skills(state, v2)[1] == []      # this shipped version was told
    assert len(start_skills(state, v3)[1]) == 1      # a newer one is told again


def test_a_skill_of_a_name_that_does_not_ship_is_left_alone(tmp_path, state):
    layer, _ = start_skills(state, skill_root(tmp_path, "v1", "old text"))
    layer.change(lambda d: d["skills"].__setitem__("mine", skill_copy("old text")), "user", "mine")
    layer, notes = start_skills(state, skill_root(tmp_path, "v2", "new text"))
    assert "mine" in layer.doc["skills"] and notes == []


def test_undo_still_works_beside_a_follow(tmp_path, state):
    v1, v2 = skill_root(tmp_path, "v1", "old text"), skill_root(tmp_path, "v2", "new text")
    layer, _ = start_skills(state, v1)
    layer.change(lambda d: d["skills"].__setitem__("gui", skill_copy("old text")), "user", "copy")
    layer.change(lambda d: d["skills"].__setitem__("other", skill_copy("mine")), "user", "other")
    layer, _ = start_skills(state, v2)
    assert set(layer.doc["skills"]) == {"other"}
    assert "other" in layer.undo("user")      # the person's own change is what goes back: the host's follow is not in the list
    assert "other" not in layer.doc["skills"]
    layer.change(lambda d: d["skills"].__setitem__("other", skill_copy("again")), "user", "again")
    assert layer.undo("user") and "other" not in layer.doc["skills"]
    assert S.SkillLayer(state, H, v2).skills()["gui"].text == "new text"      # and the layer is whole


def test_the_record_keeps_the_shipped_versions_and_a_damaged_one_is_set_aside(tmp_path, state):
    start_skills(state, skill_root(tmp_path, "v1", "old text"))
    assert len(seen(state)["skills"]["gui"]) == 1
    with open(os.path.join(state.path, "shipped-seen"), "w", encoding="utf-8") as f:
        f.write("{not json")
    layer, _ = start_skills(state, skill_root(tmp_path, "v2", "new text"))
    assert len(seen(state)["skills"]["gui"]) == 1 and layer.skills()["gui"].text == "new text"


# ---- elements -----------------------------------------------------------------------------------------------------------------------
def element_copy(css, by="user"):
    return {"use": "a card", "css": css, "example": "<b>x</b>", "by": by}


def start_elements(state, root):
    layer = C.ComponentLayer(state, H, root)
    return layer, layer.follow_shipped()


def test_a_copy_of_a_shipped_element_follows_its_upgrade(tmp_path, state):
    v1, v2 = element_root(tmp_path, "v1", "b{c:d}"), element_root(tmp_path, "v2", "b{c:e}")
    layer, _ = start_elements(state, v1)
    layer.change(lambda d: d["elements"].__setitem__("card", element_copy("b{c:d}")), "user", "copy")
    layer, notes = start_elements(state, v2)
    assert layer.elements()["card"].css == "b{c:e}" and not layer.elements()["card"].own and notes


def test_an_element_changed_away_from_every_shipped_version_stays(tmp_path, state):
    v1, v2 = element_root(tmp_path, "v1", "b{c:d}"), element_root(tmp_path, "v2", "b{c:e}")
    layer, _ = start_elements(state, v1)
    layer.change(lambda d: d["elements"].__setitem__("card", element_copy("b{c:red}")), "user", "mine")
    layer, notes = start_elements(state, v2)
    assert layer.elements()["card"].css == "b{c:red}" and "card" in notes[0] and "differs" in notes[0]


# ---- apps ---------------------------------------------------------------------------------------------------------------------------
def app(title, panel=None):
    return {"title": title, "view": [{"type": "display", "text": title}], **({"panel": panel} if panel else {})}


def start_apps(state, shipped):
    layer = U.UILayer(state, H, validate=lambda d: d, trial=lambda d: [], shipped=lambda: shipped)
    return layer, layer.follow_shipped()


def test_an_installed_app_that_is_a_copy_takes_the_shipped_upgrade_and_keeps_its_place(tmp_path, state):
    layer, _ = start_apps(state, {"calc": app("one")})
    layer.put_app("calc", app("one"), "host", key="f7")      # installed on open
    layer, notes = start_apps(state, {"calc": app("two")})
    assert layer.apps()["calc"].definition == app("two") and layer.config["keys"]["f7"] == "app:calc" and notes


def test_a_panel_app_that_is_a_copy_runs_from_the_shipped_one_again(tmp_path, state):
    layer, _ = start_apps(state, {"dock": app("one", "dock")})
    layer.put_app("dock", app("one", "dock"), "user")      # exported from inside, as the person's own
    layer, notes = start_apps(state, {"dock": app("two", "dock")})
    assert "dock" not in layer.apps() and layer.doc["apps"] == {} and notes


def test_an_app_the_person_changed_stays_and_one_line_says_the_shipped_one_differs(tmp_path, state):
    layer, _ = start_apps(state, {"dock": app("one", "dock"), "calc": app("one")})
    layer.put_app("dock", app("mine", "dock"), "user")
    layer.put_app("calc", app("mine"), "brain:x")
    layer, notes = start_apps(state, {"dock": app("two", "dock"), "calc": app("two")})
    assert layer.apps()["dock"].definition == app("mine", "dock") and layer.apps()["calc"].definition == app("mine")
    assert len(notes) == 1 and "calc" in notes[0] and "dock" in notes[0] and "differs" in notes[0]


def test_an_app_that_web_text_shaped_is_never_a_copy(tmp_path, state):
    layer, _ = start_apps(state, {"calc": app("one")})
    layer.put_app("calc", app("one"), "brain:x", web=True)
    layer, notes = start_apps(state, {"calc": app("one")})
    assert layer.apps()["calc"].web and notes == []


def test_undo_still_works_beside_an_app_follow(tmp_path, state):
    layer, _ = start_apps(state, {"dock": app("one", "dock")})
    layer.put_app("dock", app("one", "dock"), "user")
    layer.put_app("calc", app("mine"), "user")
    layer, _ = start_apps(state, {"dock": app("two", "dock")})
    assert "dock" not in layer.apps() and "calc" in layer.apps()
    assert "calc" in layer.undo("user") and "calc" not in layer.apps()


# ---- the cockpit -------------------------------------------------------------------------------------------------------------------
def test_a_start_follows_the_shipped_skills_and_elements_and_says_so(tmp_path):
    w = World(tmp_path, [FakeBrain("b", [])])
    try:
        w.ck.skills = S.SkillLayer(w.state, H)
        g, t = S.shipped()["gui-app"], C.shipped()["tokens"]
        w.ck.skills.change(lambda d: d["skills"].__setitem__("gui-app", {"when": g.when, "text": g.text, "ref": g.ref, "by": "user"}), "user", "copy")
        w.ck.desktop.components.change(lambda d: d["elements"].__setitem__("tokens", {"use": t.use, "css": t.css, "by": "brain:x", **({"js": t.js} if t.js else {}), **({"example": t.example} if t.example else {})}), "user", "copy")
        w.ck.follow_shipped()
        assert w.ck.skills.doc["skills"] == {} and w.ck.desktop.components.doc["elements"] == {}
        said = [e["text"] for e in w.ck.events() if e["type"] == "output"]
        assert any("gui-app" in x and "follows" in x for x in said) and any("tokens" in x and "follows" in x for x in said)
    finally:
        w.ck.close()
