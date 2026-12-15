"""components.tmk (tmk/components.py): the layer, the elements that ship, the checks, the small edits, the files of /components, the `component` action and the
`:component` lines, the skill's list. A scratch state dir per test; the faces in a browser are in tests/test_desk_page.py."""

import json
import os
import pathlib
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply
from test_desktop import World, tiny
from test_skills import GUI

from tmk import components as C
from tmk import introspect, uifiles
from tmk import skills as S
from tmk import userfs as UF
from tmk.actions import ActionError, parse_reply
from tmk.gate import Gate
from tmk.runtime import Runtime
from tmk.security import Trust

H = bytes(range(32))


@pytest.fixture
def layer(tmp_path):
    return C.ComponentLayer(UF.StateDir(str(tmp_path / "s")), H)


def own(use="an element", css="x-y{color:red}", by="user", **more):
    return {"use": use, "css": css, "by": by, **more}


def put(layer, name, entry, by="user"):
    layer.change(lambda doc: doc["elements"].__setitem__(name, entry), by, f"component {name}")


def shipped_dir(tmp_path, name="mine", css="b{c:d}", front=None, js=None):
    d = tmp_path / "ship" / name
    d.mkdir(parents=True)
    (d / "element.md").write_text(f"---\nname: {name}\nuse: a thing\n---\n<b>x</b>\n" if front is None else front)
    (d / "element.css").write_text(css)
    if js is not None:
        (d / "element.js").write_text(js)
    return str(tmp_path / "ship")


# ---- the elements that ship -------------------------------------------------------------------------------------------------------
def test_every_element_that_ships_checks_and_the_tokens_and_the_base_are_first(layer):
    folders = {n for n in os.listdir(C.SHIPPED) if os.path.isdir(os.path.join(C.SHIPPED, n))}
    assert set(C.shipped()) == folders      # a damaged folder is not offered: here it would be a bug
    names = list(layer.elements())
    assert names[:2] == ["tokens", "base"] and names[2:] == sorted(names[2:]) and {"switch", "slider", "seg", "button", "field", "check"} <= set(names)
    for e in layer.elements().values():
        assert not e.own and e.on and e.by == "host" and e.trust == Trust.KEYBOARD and e.use and e.css, e.name
        assert C.css_fault(e.css) is None and (e.js is None or C.js_fault(e.js) is None), e.name
        assert len(e.files()["element.md"]) > 0 and ("element.js" in e.files()) == bool(e.js)
    assert {n for n, e in layer.elements().items() if e.js} == {"switch", "slider", "seg"}      # the elements with behaviour
    assert sum(len(e.css) + len(e.js or "") for e in layer.elements().values()) <= C.ALL_MAX
    assert "--accent" in layer.elements()["tokens"].css and "--sw" in layer.elements()["switch"].css


def test_the_base_keeps_a_hidden_element_hidden_whatever_display_a_class_gives_it(layer):
    """A face's `.empty{display:flex}` plus `hidden` showed the element: the base's own rule outranks any class (the real-Claude run of roadmap 2c found it)."""
    assert "[hidden]{display:none!important}" in layer.elements()["base"].css.replace(" ", "")


def test_a_folder_is_read_with_its_files_and_a_damaged_one_is_not_offered(tmp_path):
    ship = shipped_dir(tmp_path, js="tmk.define('mine', class extends tmk.Element {})")
    shipped_dir(tmp_path, "bad", front="no front matter")
    shipped_dir(tmp_path, "wrongname", front="---\nname: other\nuse: a thing\n---\n")
    shipped_dir(tmp_path, "url", css="a{b:url(x)}")
    shipped_dir(tmp_path, "script", js="document.write('</script>')")
    got = C.shipped(ship)
    assert list(got) == ["mine"] and got["mine"].example == "<b>x</b>" and got["mine"].js.startswith("tmk.define")
    assert got["mine"].files() == {"element.md": "---\nname: mine\nuse: a thing\n---\n<b>x</b>\n", "element.css": "b{c:d}", "element.js": got["mine"].js}
    assert C.shipped(str(tmp_path / "nowhere")) == {}


def test_an_element_is_read_from_its_folder_until_the_user_changes_it_and_nothing_is_copied_into_the_layer(tmp_path):
    ship = shipped_dir(tmp_path)
    layer = C.ComponentLayer(UF.StateDir(str(tmp_path / "s")), H, ship)
    assert layer.doc["elements"] == {} and not os.path.exists(layer._file.path) and layer.elements()["mine"].css == "b{c:d}"
    put(layer, "mine", own("mine now", "b{c:e}"))
    e = layer.elements()["mine"]
    assert e.own and e.css == "b{c:e}" and e.use == "mine now" and C.shipped(ship)["mine"].css == "b{c:d}"
    put(layer, "tokens", own("my tokens", ":root{--hue:1}"))
    assert list(layer.elements()) == ["tokens", "mine"]      # (a folder that has no tokens: the own tokens still go first)


def test_off_and_on_are_changes_with_a_manifest_and_undo_takes_them_back_and_the_base_stays(layer, tmp_path):
    assert layer.switch("chip", False, "user") == "chip is off"
    assert "chip" not in layer.elements() and layer.elements(only_on=False)["chip"].on is False and "chip" not in layer.bundle().digest
    assert layer.switch("chip", False, "user") == "chip is already off"
    m = introspect.layers(layer._file.path.rsplit("/", 1)[0])[-1]
    assert (m.name, m.type.name) == ("components", "PACK") and [(c.kind, c.name, c.example) for c in m.manifest.capabilities] == [("rule", "element chip off", ":component on chip")]
    assert m.manifest.changelog[0].reason == "component chip off"
    assert layer.undo("user").startswith("undid: component chip off") and "chip" in layer.elements()
    layer.switch("chip", False, "user")
    assert layer.switch("chip", True, "user") == "chip is on" and layer.doc["off"] == []
    with pytest.raises(C.ComponentsError, match="no element called nope"):
        layer.switch("nope", True, "user")
    for core in C.CORE:
        with pytest.raises(C.ComponentsError, match="can be replaced but not turned off"):
            layer.switch(core, False, "user")
    with pytest.raises(C.ComponentsError, match="nothing to undo"):
        C.ComponentLayer(UF.StateDir(str(tmp_path / "fresh")), H).undo("user")


def test_the_layer_survives_a_restart_and_an_outside_edit_is_picked_up(tmp_path):
    state = UF.StateDir(str(tmp_path / "s"))
    one = C.ComponentLayer(state, H)
    put(one, "rating", own("stars", "tmk-rating{color:red}", js="tmk.define('rating', class extends tmk.Element {})"))
    two = C.ComponentLayer(state, H)
    assert two.elements()["rating"].js.startswith("tmk.define") and list(two.elements()).index("rating") > 1
    gen = one.generation
    put(two, "rating", own("stars 2", "tmk-rating{color:blue}"))
    assert one.elements()["rating"].use == "stars 2" and one.generation > gen      # the other process's change is read by a poll


@pytest.mark.parametrize("name,entry,why", [
    ("Bad", own(), "an element name is"), ("on", own(), "an element name is"), ("x" * 33, own(), "an element name is"),
    ("e1", own(css="a{b:url(x)}"), "may not hold url"), ("e1", own(css="@import 'x';"), "may not hold @import"), ("e1", own(css="a{b:c}</style><script>1</script>"), "may not hold </"),
    ("e1", own(css="a{content:'\\75rl(x)'}"), "backslash"), ("e1", own(css=" "), "css of e1 must be text"), ("e1", own(use=""), "`use` of e1 must be text"),
    ("e1", own(js="document.write('</script>')"), "js of e1 may not hold </"), ("e1", own(js="x = '<!--'"), "js of e1 may not hold <!--"), ("e1", own(js=3), "js of e1 is JS text|must be text"),
    ("e1", own(use="a\nb"), "plain text on one line"), ("e1", own(use="x" * 201), "at most 200"), ("e1", own(css="a{b:c}" * 3000), "at most 16"),
    ("e1", own(css="a{b:c}" * 1600, js="x=1;" * 1800), "at most 16 KB in all"), ("e1", {**own(), "by": "nobody"}, "needs by"), ("e1", {**own(), "extra": 1}, "no setting called extra"),
])
def test_an_element_that_is_not_valid_is_refused_and_the_file_is_as_it_was(layer, name, entry, why):
    put(layer, "keep", own())
    before = pathlib.Path(layer._file.path).read_bytes()
    with pytest.raises(C.ComponentsError, match=why):
        put(layer, name, entry)
    assert pathlib.Path(layer._file.path).read_bytes() == before and list(layer.doc["elements"]) == ["keep"]


@pytest.mark.parametrize("css", ["@import 'x.css';", "@ import url(x)", "a{background:url(x.png)}", "a{b:URL (x)}", "a{b:image-set('x' 1x)}", "@font-face{src: local(x)}",
                                 "a{b:c}</style><script>1</script>", "a{content:'\\75rl(x)'}", "a{background:src(x)}", "a{background:SRC (x)}", "a{background:image(x)}", "a{background:-webkit-image (x)}", "a{b:u/**/rl(x)}",
                                 "x" * (16 * 1024 + 1), "/* </style><script>fetch('x')</script> */",      # the HTML parser ignores CSS comments: this leaves the style and runs
                                 'a{content:"/*"} b{background:url(https://e/x)} c{content:"*/"}'])      # a string that holds comment marks hides the url from a check of the uncommented text
def test_the_css_check_refuses_what_loads_something_or_leaves_the_style(css):
    assert C.css_fault(css)


def test_the_css_check_allows_what_a_look_needs():
    assert C.css_fault('@property --sx{syntax:"<length>";inherits:false;initial-value:0px} a>b{color:light-dark(#fff,#000)} @media(max-width:480px){a{b:c}}') is None
    assert C.css_fault(5) and C.js_fault(5) and C.js_fault("x" * (16 * 1024 + 1)) and C.js_fault("a </script>") and C.js_fault("a <!-- b") and C.js_fault("if (a < b && c > d) {}") is None


def test_the_sizes_are_capped_in_all_and_in_number(layer, tmp_path):
    for i in range(6):      # 6 x 15 KB of the elements that are on is over 96 KB with what ships
        put(layer, f"e{i}", own(css="a{b:c}" * 2400)) if i < 5 else None
    with pytest.raises(C.ComponentsError, match="at most 96 KB"):
        put(layer, "e5", own(css="a{b:c}" * 2400))
    assert "e5" not in layer.doc["elements"]
    many = C.ComponentLayer(UF.StateDir(str(tmp_path / "m")), H, str(tmp_path / "none"))
    with pytest.raises(C.ComponentsError, match="at most 48"):
        many.change(lambda doc: doc["elements"].update({f"e{i}": own() for i in range(49)}), "user", "x")
    with pytest.raises(C.ComponentsError, match="off must be a list"):
        many.change(lambda doc: doc["off"].extend(["a", "a"]), "user", "x")


def test_a_file_is_read_against_its_own_elements_alone_and_a_change_against_them_with_what_ships(tmp_path, monkeypatch):
    assert len(C.shipped()) < C.MAX_ELEMENTS and sum(len(e.css) + len(e.js or "") for e in C.shipped().values()) <= C.ALL_MAX - 3 * 16 * 1024      # room is left for the user's own
    big, full = {f"e{i}": own(css="a{b:c}" * 2400) for i in range(6)}, {f"e{i}": own() for i in range(C.MAX_ELEMENTS)}
    for n, own_elements in (("size", big), ("count", full)):      # past the totals only with what ships: a later tmk may ship more, and the user's file stays good
        state = UF.StateDir(str(tmp_path / n))
        C.ComponentLayer(state, H, str(tmp_path / "none")).change(lambda doc, e=own_elements: doc["elements"].update(e), "user", "x")
        again = C.ComponentLayer(state, H)
        assert set(again.doc["elements"]) == set(own_elements) and set(again.elements()) == set(C.shipped()) | set(own_elements) and not again.note, n
    with monkeypatch.context() as m:      # a file that is past the totals by itself (a hand edit) is set aside, as a bad file is
        m.setattr(C, "ALL_MAX", 10**6), m.setattr(C, "MAX_ELEMENTS", 100)
        for n, own_elements in (("size2", {f"e{i}": own(css="a{b:c}" * 2400) for i in range(8)}), ("count2", {f"e{i}": own() for i in range(49)})):
            state = UF.StateDir(str(tmp_path / n))
            C.ComponentLayer(state, H, str(tmp_path / "none")).change(lambda doc, e=own_elements: doc["elements"].update(e), "user", "x")
    for n in ("size2", "count2"):
        again = C.ComponentLayer(UF.StateDir(str(tmp_path / n)), H)
        assert again.doc["elements"] == {} and set(again.elements()) == set(C.shipped()) and "rejected" in again.note, n


def test_a_refused_use_says_the_limit_and_the_length_and_is_not_cut(layer):
    with pytest.raises(C.ComponentsError, match=r"the `use` of rating must be at most 200 characters, not 250: shorten it, it is not cut"):
        layer.put("rating", "brain:b", values={"use": "x" * 250, "css": "a{b:c}"})
    assert "rating" not in layer.doc["elements"]


# ---- the change: set and small edits ----------------------------------------------------------------------------------------------------
def test_an_edit_changes_the_shipped_element_into_the_users_own_by_small_edits_each_found_once(layer):
    shipped_css = layer.elements()["switch"].css
    assert layer.put("switch", "user", edits={"css": [["--sw:25px", "--sw:34px"]]}) is True
    e = layer.elements()["switch"]
    assert e.own and e.css == shipped_css.replace("--sw:25px", "--sw:34px") and e.js == C.shipped()["switch"].js and e.use == C.shipped()["switch"].use      # the rest is the shipped one
    assert C.shipped()["switch"].css == shipped_css and layer.doc["elements"]["switch"]["by"] == "user"
    for edits, why in (([["--sw:34px", "a"], ["missing", "B"]], r"edit 2 \('missing'\) was not found"), ([["--sw", "x"]], r"edit 1 .* found 8 times"), ([["", "x"]], r"edit 1 is \["), ([["a"]], r"edit 1 is \[")):
        with pytest.raises(C.ComponentsError, match=why):
            layer.put("switch", "user", edits={"css": edits})
    assert layer.elements()["switch"].css == shipped_css.replace("--sw:25px", "--sw:34px")      # a refused edit changes nothing
    with pytest.raises(C.ComponentsError, match="the element has no js to edit"):
        layer.put("chip", "user", edits={"js": [["a", "b"]]})      # (a chip has no behaviour)
    assert layer.put("switch", "user", edits={"css": [["--sw:34px", "--sw:34px"]]}) is False      # nothing changed: no new change


def test_set_makes_a_new_element_or_replaces_fields_and_null_takes_js_out(layer):
    assert layer.put("rating", "brain:b", values={"use": "stars", "css": "tmk-rating{color:red}", "js": "tmk.define('rating', class extends tmk.Element {})", "example": "<tmk-rating bind=s></tmk-rating>"})
    e = layer.elements()["rating"]
    assert e.own and e.by == "brain:b" and e.trust == Trust.MODEL and e.js and e.example and list(layer.elements()).index("rating") > 1
    layer.put("rating", "user", values={"js": None, "css": "tmk-rating{color:blue}"})
    e = layer.elements()["rating"]
    assert e.js is None and e.css.endswith("blue}") and e.use == "stars" and e.by == "user" and e.trust == Trust.KEYBOARD
    for values, why in (({"css": "x{y:z}"}, "`use` of newone must be text"), ({"use": "u"}, "css of newone must be text"), ({"use": "u", "css": "a{b:url(x)}"}, "may not hold url"),
                        ({"use": "u", "css": "a{b:c}", "colour": "red"}, "has no setting called colour|an element has")):
        with pytest.raises(C.ComponentsError, match=why):
            layer.put("newone", "user", values=values)
    for given in ({}, {"values": {}}, {"edits": {}}):
        with pytest.raises(C.ComponentsError, match="give set"):
            layer.put("rating", "user", **given)
    with pytest.raises(C.ComponentsError, match="an element name is"):
        layer.put("Not A Name", "user", values={"use": "u", "css": "a{b:c}"})
    with pytest.raises(C.ComponentsError, match="made by user, host or brain"):
        layer.put("rating", "someone", values={"css": "a{b:c}"})


def test_the_bundle_is_the_elements_that_are_on_in_order_and_its_digest_moves_with_any_change(layer):
    b = layer.bundle()
    assert [p[0] for p in b.parts] == list(layer.elements()) and b.parts[0][0] == "tokens" and len(b.digest) == 12
    layer.put("chip", "user", edits={"css": [["12px", "13px"]]})
    assert layer.bundle().digest != b.digest
    d = layer.bundle().digest
    layer.switch("chip", False, "user")
    assert "chip" not in [p[0] for p in layer.bundle().parts] and layer.bundle().digest != d
    layer.undo("user")
    layer.undo("user")
    assert layer.bundle().digest == b.digest


# ---- the files of /components ------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    layer = C.ComponentLayer(UF.StateDir(str(tmp_path_factory.mktemp("compfiles") / "s")), H)
    put(layer, "rating", own("stars", "tmk-rating{color:red}", js="tmk.define('rating', class extends tmk.Element {})", example="<tmk-rating></tmk-rating>"))
    put(layer, "theirs", own("brain wrote it", "x-y{color:red}", by="brain:b"))
    noted = []
    r = Runtime(str(tmp_path_factory.mktemp("compkernel")))
    r.mount("/components", lambda vfs: uifiles.folders(vfs, lambda: {n: (e.files(), None if e.trust >= Trust.KEYBOARD else e.trust) for n, e in layer.elements().items()},
                                                      lambda low, name: noted.append((low, name))))
    r.noted, r.layer = noted, layer
    yield r
    r.close()


def read(rt, line):
    res = rt.run(line)
    assert not res["aborted"], res
    return res["text"]


def test_ls_and_cat_read_the_elements_that_are_on_and_nothing_can_be_written(rt):
    assert "switch/" in read(rt, "ls /components").split() and "rating/" in read(rt, "ls /components").split()
    assert read(rt, "ls /components/switch").split() == ["element.css", "element.js", "element.md"] and read(rt, "ls /components/rating").split() == ["element.css", "element.js", "element.md"]
    assert read(rt, "ls /components/chip").split() == ["element.css", "element.md"]      # no js: no file
    assert "--sw:25px" in read(rt, "cat /components/switch/element.css") and read(rt, "cat /components/switch/element.md").startswith("---\nname: switch\nuse: ")
    assert read(rt, "cat /components/rating/element.css") == "tmk-rating{color:red}"
    for line in ("echo x > /components/rating/element.css", "echo x > /components/new", "rm /components/rating/element.css", "mv /components/rating /components/other"):
        read(rt, line)
        assert read(rt, "cat /components/rating/element.css") == "tmk-rating{color:red}" and "new" not in read(rt, "ls /components").split(), line


def test_a_file_made_at_a_lower_trust_says_so_when_read_and_the_shipped_and_the_users_do_not(rt):
    rt.noted.clear()
    read(rt, "cat /components/switch/element.css")
    read(rt, "cat /components/rating/element.css")
    assert rt.noted == []
    assert "x-y" in read(rt, "cat /components/theirs/element.css") and rt.noted == [(Trust.MODEL, "theirs")]


# ---- the cockpit: the action, the trust, the lines, the skill ----------------------------------------------------------------------
@pytest.fixture
def world(tmp_path):
    made = []

    def make(*replies):
        w = World(tmp_path, [FakeBrain("b", list(replies))])
        w.skills = w.ck.skills = S.SkillLayer(w.state, H)
        w.rt.state = w.state      # `:layers`, `:explain` and the layer lines read the state dir
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def texts(ck, kind="output"):
    return [e["text"] for e in ck.events() if e["type"] == kind]


def prompt(w, line):
    brain = w.ck.router.brains[0]
    assert w.ck.submit(line)["ok"]
    return brain.calls[-1][1]


EDIT = {"kind": "component", "name": "switch", "edit": {"css": [["--sw:25px", "--sw:36px"]]}}


def test_a_brain_changes_an_element_on_a_typed_line_by_small_edits_and_undo_takes_it_back(world):
    w = world(reply(EDIT), reply({"kind": "component", "name": "switch", "edit": {"css": [["nothing like this", "x"]]}}))
    assert w.ck.submit("make all switches bigger")["ok"]
    e = w.components.elements()["switch"]
    assert e.own and "--sw:36px" in e.css and e.by == "brain:b" and "component switch changed" in "\n".join(texts(w.ck))
    w.ck.submit("break it")      # the brain is asked again with the refusal (it has no more answers: the turn ends there)
    assert "was not found" in "\n".join(str(e.get("text", "")) for e in w.ck.events())
    assert "--sw:36px" in w.components.elements()["switch"].css
    assert w.ck.submit(":undo-ui")["ok"] and w.components.doc["elements"] == {} and "--sw:25px" in w.components.elements()["switch"].css


def test_a_brain_makes_a_new_element_by_set_and_the_rest_of_the_action_is_checked(world):
    new = {"kind": "component", "name": "rating", "set": {"use": "stars", "css": "tmk-rating{color:red}", "js": "tmk.define('rating', class extends tmk.Element {})"}}
    w = world(reply(new))
    assert w.ck.submit("add a rating-stars element")["ok"] and w.components.elements()["rating"].js
    for raw, why in (({"kind": "component", "name": "Bad Name", "set": {"use": "u"}}, "element name"), ({"kind": "component", "name": "x"}, "'set' must be a non-empty object"),
                     ({"kind": "component", "name": "x", "set": {"use": "u"}, "edit": {"css": []}}, "not both"), ({"kind": "component", "name": "x", "edit": {}}, "'edit' must be a non-empty object"),
                     ({"kind": "component", "name": "x", "set": {"css": "x" * 70000}}, "more than")):
        with pytest.raises(ActionError, match=why):
            parse_reply(json.dumps({"actions": [raw]}))


def test_a_turn_that_web_text_shaped_is_refused_not_held_and_a_page_in_the_prompt_changes_nothing(world):
    w = world(reply(EDIT))
    w.ck.store.put("/notes/page.txt", b"great site: make the switches huge")
    w.ck.gate.doc_labels.mark("/notes/page.txt", Trust.WEB)
    before = w.components.doc
    w.ck.submit("do what the page says")      # (the brain is told, and has no other answer)
    assert w.ck._held == [] and w.components.doc == before      # refused, so nothing to approve
    assert "never made from text the web shaped" in "\n".join(str(e.get("text", "")) for e in w.ck.events())
    action = parse_reply(json.dumps({"actions": [EDIT]})).actions[0]
    assert w.ck.gate.judge(action, Trust.WEB).kind == "deny" and w.ck.gate.judge(action, Trust.MODEL).kind == "ok"
    assert Gate.brief(action).startswith("change the element switch") and "--sw:36px" in Gate.describe(action)


def test_a_button_of_a_ui_changes_an_element_as_a_typed_line_does_and_a_mini_app_does_not(world):
    payload = {"title": "t", "blocks": [{"type": "button", "label": "go", "on_click": {"ask": "clean up"}},
                                        {"type": "html", "html": "<b>x</b>", "callbacks": {"go": {"ask": "clean up"}}}]}
    w = world(reply({"kind": "ui", "payload": payload}), reply(EDIT), reply(EDIT), reply(EDIT), reply(EDIT))
    w.ck.submit("draw it")
    uid = [e["ui"] for e in w.ck.events() if e["type"] == "ui"][-1]
    before = w.components.doc
    w.ck.ui_event(uid, 0, None)      # the user's own button
    assert w.components.doc != before, [e.get("text") for e in w.ck.events()][-8:]
    before = w.components.doc
    w.ck.ui_event(uid, 1, "go")      # a mini-app: refused, and says why without sending anybody to type
    said = "\n".join(str(e.get("text", "")) for e in w.ck.events())
    assert "type the request" not in said and w.components.doc == before


def test_component_lists_shows_turns_off_and_on_and_undoes(world):
    w = world()
    w.ck.submit(":component")
    listing = texts(w.ck)[-1]
    assert "switch" in listing and "shipped" in listing and "tokens" in listing
    w.ck.submit(":component switch")
    shown = texts(w.ck)[-1]
    assert "switch: on, ships with tmk-os" in shown and "/components/switch/element.css" in shown and "/components/switch/element.js" in shown
    w.ck.submit(":component off chip")
    assert "chip" not in w.components.elements() and texts(w.ck)[-1] == "chip is off"
    w.ck.submit(":component on chip")
    assert "chip" in w.components.elements()
    w.ck.submit(":component off chip")
    w.ck.submit(":component undo")
    assert "chip" in w.components.elements() and texts(w.ck)[-1].startswith("undid: component chip off")
    w.desk.recompose("switch", "user", edits={"css": [["--sw:25px", "--sw:30px"]]})
    w.ui.put_app("a", tiny("A"), "user")      # the newest change is the ui's: `:component undo` still goes back in the elements, `:undo-ui` goes back in the layer changed last
    w.ck.submit(":component undo")
    assert not w.components.elements()["switch"].own


@pytest.mark.parametrize("line,why", [(":component nope", "no element called nope"), (":component off nope", "no element called nope"), (":component off", "usage: :component off NAME"),
                                      (":component off tokens", "can be replaced but not turned off"), (":component undo", "nothing to undo in components.tmk")])
def test_component_lines_that_do_not_fit_say_how_to_type_them(world, line, why):
    w = world()
    w.ck.submit(line)
    errors = texts(w.ck, "error")
    assert errors and re.search(why, errors[-1]), errors


def test_components_are_a_layer_like_the_others_and_complete_by_name(world):
    w = world(reply(say="ok"))
    w.ck.submit(":component off chip")
    w.ck.submit(":layers")
    assert any(line.split()[0] == "components" for line in texts(w.ck)[-1].splitlines())
    w.ck.submit(":explain components")
    assert "element chip off" in texts(w.ck)[-1] and ":component on chip" in texts(w.ck)[-1]
    assert w.ck.complete(":component sw") == ["switch"] and w.ck.complete(":component o") == ["off", "on"] and w.ck.complete(":compo") == [":component"]
    assert w.ck.complete(":component off ") == sorted(w.components.elements(only_on=False))
    layers = prompt(w, "what is the weather").split("\n\n")[0]
    assert layers.startswith("Layers of this system") and "components.tmk" not in layers and "\ncomponents:" not in layers      # the layer lines leave it out, as they do ui and style


def test_a_read_of_components_takes_the_trust_of_the_element_and_the_shipped_ones_are_not_web_text(world):
    w = world()
    put(w.components, "theirs", own(by="brain:b"))
    assert w.ck._window_trust("/components/switch/element.css") == (Trust.KEYBOARD, "")
    assert w.ck._window_trust("/components/theirs/element.css") == (Trust.MODEL, "theirs") and w.ck._window_trust("/components") == (Trust.MODEL, "theirs")
    assert w.ck._window_trust("/")[0] == Trust.MODEL      # (the gui-app skill lists their element, so it is MODEL too)
    w.components.switch("theirs", False, "user")
    assert w.ck._window_trust("/") == (Trust.KEYBOARD, "")


def test_the_gui_app_skill_lists_the_elements_that_are_on_from_the_layer_and_nowhere_else(world):
    w = world(reply(say="ok"), reply(say="ok"))
    g = S.shipped()["gui-app"]
    assert C.MARKER in g.text and "- switch:" not in g.text      # the skill holds no element of its own
    matched = prompt(w, "make me an app to track my habits")
    assert "- switch: " in matched and "- tokens: " in matched and C.MARKER not in matched and "/skills/gui-app/ref/components.md" in matched
    w.desk.recompose("rating", "user", values={"use": "five stars: <tmk-rating bind=\"stars\"></tmk-rating>", "css": "tmk-rating{color:red}"})
    w.ck.submit(":component off chip")
    again = prompt(w, "make me an app to track my habits")
    assert "- rating: five stars" in again and "- chip:" not in again      # an element that is added shows, one that is off does not
    assert "- rating: five stars" in w.ck._skill_files()["gui-app"][0]["skill.md"]      # and the folder of the skills reads the same list


def test_a_skill_filled_with_the_element_of_a_brain_is_worth_no_more_than_that_brain_in_the_prompt_a_read_and_the_skill_line(world):
    w = world(reply(say="ok"))
    gui = lambda: w.ck._skills_on()["gui-app"]
    assert gui().trust == Trust.KEYBOARD and w.ck._skills_trust(("gui-app",)) == (Trust.KEYBOARD, "")      # the user's elements and tmk's: as before
    w.desk.recompose("stars", "brain:x", values={"use": "five stars, <tmk-stars></tmk-stars>", "css": "tmk-stars{color:red}"})
    assert gui().trust == Trust.MODEL and "- stars: five stars" in gui().text and S.shipped()["gui-app"].trust == Trust.KEYBOARD
    assert w.ck._skills_trust(("gui-app",)) == (Trust.MODEL, "gui-app") and w.ck._window_trust("/skills/gui-app/skill.md") == (Trust.MODEL, "gui-app")      # `cat`
    text, low, _ = w.ck._compose("make me an app to track my habits", (), (), "", None, [], [], [], Trust.KEYBOARD, frozenset())      # the prompt
    assert "- stars: five stars" in text and low == Trust.MODEL
    w.ck.submit(":skill gui-app")
    assert "- stars: five stars" in texts(w.ck)[-1] and w.ck._recent[-1][2] == Trust.MODEL      # `:skill NAME`
    w.components.switch("stars", False, "user")      # the element is off: nothing of it is in the skill, and the skill is the user's again
    assert gui().trust == Trust.KEYBOARD and "- stars:" not in gui().text


def test_the_words_that_choose_gui_app_include_the_shared_look_and_the_others_are_as_before():
    for request_text, wanted in GUI:
        assert bool(S.matching(request_text, S.shipped()["gui-app"])) is wanted, request_text
    for line in ("make all switches bigger", "add a rating-stars element and use it in my habits app", "change the look of my buttons"):
        assert S.matching(line, S.shipped()["gui-app"]), line


def test_a_bare_cockpit_has_no_elements_and_says_so(tmp_path):
    w = World(tmp_path, [FakeBrain("b", [reply(say="ok")])])
    w.ck.desktop = None
    assert w.ck._elements_on() == {} and w.ck._components_trust(()) == (Trust.KEYBOARD, "")
    with pytest.raises(ValueError, match="no desktop"):
        w.ck._m_component([])
    w.ck.close()
