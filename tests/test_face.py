"""Faces (tmk/face.py): an app whose window is a web page. The definition, what a frame holds, the document the server makes, the two calls of a face (a handler by name,
declared state), the elements of components.tmk in the document and the stamp, the small edits of a face, and what the terminal and a brain read of one. The page in a browser is in tests/test_desk_page.py."""
# ruff: noqa: F811 - a fixture imported from another test file is named again as the argument that asks for it
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_cockpit import FakeBrain, reply
from test_desktop import World, tiny, world  # noqa: F401 - the fixture
from test_webui import home, post, req  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from test_webui_desktop import site  # noqa: F401 - the fixture

from tmk import apps as A
from tmk import components as complib
from tmk import face, uifiles, webui
from tmk import userfs as U
from tmk.components import ComponentLayer, ComponentsError
from tmk.uilayer import UILayerError

FACE = {"title": "Habits", "state": {"n": 0, "items": []}, "on": {"add": {"args": ["text"], "do": [{"set": {"n": "=n + 1", "items": "=push(items, text, 50)"}}]},
                                                                   "reset": {"do": [{"set": {"n": 0}}]}},
        "face": "<style>:root{--hue:150}</style><h1 id=t>Habits</h1><button data-call=add data-text=run>Add</button><script>tmk.on(s=>{t.textContent='n='+s.n})</script>"}


def epoch(w, win):
    """The epoch that the face of window `win` was made in (the frame says it)."""
    return w.win(win)["frame"]["face"]["epoch"]


# ---- the definition ---------------------------------------------------------------------------------------------------------------------
def test_a_face_app_validates_and_view_stays_required_without_one():
    assert A.validate_app(FACE) and A.trial(FACE) == []
    assert A.validate_app({"title": "Both", "view": [{"type": "text", "text": "x"}], "face": "<p>x"})
    with pytest.raises(A.AppError, match="needs 'view'"):
        A.validate_app({"title": "None"})
    with pytest.raises(A.AppError, match="face: must be text"):
        A.validate_app({"title": "Empty", "face": "  "})
    with pytest.raises(A.AppError, match="face: must be text"):
        A.validate_app({"title": "Number", "face": 3})
    with pytest.raises(A.AppError, match="64 KB|bytes"):
        A.validate_app({"title": "Big", "face": "x" * 70_000})


def test_an_app_that_web_text_shaped_is_refused_a_face_and_the_same_app_from_the_user_is_not(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    with pytest.raises(UILayerError, match="web text shaped cannot have a face"):
        w.ui.put_app("webby", FACE, "brain:x", web=True)
    w.ui.put_app("blocks", tiny("Blocks"), "brain:x", web=True)      # an app of blocks is as before
    with pytest.raises(UILayerError, match="cannot have a face"):
        w.ui.put_app("habits", FACE, "brain:x", web=True)      # the same definition, now tagged web: it is a change of the entry


def test_the_frame_of_a_face_holds_its_state_and_the_terminal_gets_one_line(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    frame = w.win(win)["frame"]
    assert [b["text"] for b in frame["blocks"]] == [A.NEEDS_DESKTOP] and "desktop" in A.NEEDS_DESKTOP      # what a frontend of blocks draws
    assert frame["face"]["state"] == {"n": 0, "items": []} and frame["face"]["view"] is False and len(frame["face"]["stamp"]) == 12
    both = {"title": "Both", "state": {"n": 1}, "view": [{"type": "text", "text": "in blocks"}], "face": "<p>x"}
    w.ui.put_app("both", both, "user")
    other = w.win(w.desk.open("both"))["frame"]
    assert other["blocks"][0]["text"] == "in blocks" and other["face"]["view"] is True and other["face"]["state"] == {"n": 1}


def test_a_face_call_runs_a_handler_of_the_definition_by_its_name_and_nothing_else(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    w.desk.call(win, "add", {"text": "run", "extra": 1}, epoch(w, win))      # a value that is no argument is dropped
    w.desk.call(win, "add", {"text": "read"}, epoch(w, win))
    assert w.win(win)["frame"]["face"]["state"] == {"n": 2, "items": ["run", "read"]}
    for name, values, why in (("nope", {}, "no handler"), ("add", {}, "needs text"), ("add", {"text": [1]}, "needs text"), ("add", {"text": "x" * 9000}, "needs text"),
                              ("__proto__", {}, "no handler"), (3, {}, "no handler")):
        with pytest.raises(ValueError, match=why):
            w.desk.call(win, name, values, epoch(w, win))
    with pytest.raises(ValueError, match="not open"):
        w.desk.call("w99", "add", {"text": "x"}, 1)
    w.ui.put_app("blocks", {**tiny("Blocks"), "on": {"go": {"do": []}}}, "user")      # an app with no face has no handler for a page to call
    with pytest.raises(ValueError, match="not open, or it is not an app with a face"):
        w.desk.call(w.desk.open("blocks"), "go", {}, 1)
    assert w.win(win)["frame"]["face"]["state"]["n"] == 2


def test_tmk_set_stores_declared_state_only(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    before = w.win(win)["frame"]["rev"]
    rev = w.desk.store(win, {"items": [["a", 1], {"b": None}], "n": 5}, epoch(w, win))
    assert rev > before and w.win(win)["frame"]["face"]["state"] == {"n": 5, "items": [["a", 1], {"b": None}]}
    for values, why in (({"nope": 1}, "'nope' is not one"), ({}, "none given"), ({"n": float("nan")}, "not plain JSON"), ({"items": ["x" * 70_000]}, "not plain JSON"),
                        ({"n": {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": {"j": {"k": {"l": {"m": 1}}}}}}}}}}}}}}, "not plain JSON")):
        with pytest.raises(ValueError, match=why):
            w.desk.store(win, values, epoch(w, win))
    assert w.win(win)["frame"]["face"]["state"] == {"n": 5, "items": [["a", 1], {"b": None}]}      # a refused set changes nothing


SYSTEM = {"title": "S", "state": {"n": 0, "msg": ""}, "tick": 1000, "triggers": [{"every": "15m", "on": "fire"}],
          "on": {"tick": {"do": []}, "start": {"do": []}, "ready": {"do": []}, "fire": {"do": []}, "plain": {"do": [{"set": {"n": "=n + 1"}}]},
                 "go": {"do": [{"ask": "hi", "reply": {"on": "got"}, "failed": {"on": "bad"}}]}, "got": {"args": ["text"], "do": [{"set": {"msg": "=text"}}]},
                 "bad": {"args": ["why"], "do": []}, "resized": {"args": ["cols", "rows"], "do": []}},
          "face": "<p>x"}


def test_a_face_cannot_call_the_clock_a_reply_a_failure_or_a_trigger_handler_only_the_others(world):
    w = world()
    w.ui.put_app("sys", SYSTEM, "user")
    win = w.desk.open("sys")
    assert A.system_handlers(SYSTEM) == {"tick", "start", "resized", "ready", "got", "bad", "fire"}
    for name, values in (("tick", {}), ("start", {}), ("ready", {}), ("resized", {"cols": 1, "rows": 1}), ("got", {"text": "forged"}), ("bad", {"why": "x"}), ("fire", {})):
        with pytest.raises(ValueError, match="no handler"):
            w.desk.call(win, name, values, epoch(w, win))
    assert w.win(win)["frame"]["face"]["state"]["msg"] == ""      # nothing forged an answer
    w.desk.call(win, "plain", {}, epoch(w, win))
    assert w.win(win)["frame"]["face"]["state"]["n"] == 1


def test_a_call_and_a_set_carry_the_epoch_and_one_of_an_older_face_is_refused(site):
    w, ui = site
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    old, stamp = epoch(w, win), w.win(win)["frame"]["face"]["stamp"]
    assert post(ui, "desk_call", {"win": win, "name": "add", "values": {"text": "a"}})[0] == 400      # a call with no epoch is refused
    assert post(ui, "desk_set", {"win": win, "epoch": True, "values": {"n": 1}})[0] == 400
    assert post(ui, "desk_call", {"win": win, "epoch": old, "name": "add", "values": {"text": "a"}})[0] == 200
    w.ui.put_app("habits", {**FACE, "on": {**FACE["on"], "add": {"args": ["text"], "do": [{"set": {"n": 100}}]}}}, "user")      # the definition is replaced: the epoch grows
    new = w.win(win)["frame"]["face"]
    assert new["epoch"] > old and new["stamp"] != stamp      # the frame is a new document for the page
    for route, body in (("desk_call", {"name": "add", "values": {"text": "a"}}), ("desk_set", {"values": {"n": 7}})):
        st, _, got = post(ui, route, {"win": win, "epoch": old, **body})
        assert st == 400 and "out of date" in got["error"], route      # a click on the old face does not run the same-named handler of the new one
    assert w.win(win)["frame"]["face"]["state"]["n"] == 1      # the refused call changed nothing
    assert post(ui, "desk_call", {"win": win, "epoch": new["epoch"], "name": "add", "values": {"text": "a"}})[0] == 200
    assert w.win(win)["frame"]["face"]["state"]["n"] == 100
    w.desk.scrub(lambda v: "run" in json.dumps(v))      # `:forget run`: the state holds "a", not "run", so the instance is not reset, but what was asked before is stale
    assert epoch(w, win) > new["epoch"]
    assert post(ui, "desk_call", {"win": win, "epoch": new["epoch"], "name": "add", "values": {"text": "a"}})[0] == 400


def test_a_value_comes_back_from_a_face_as_it_went_out_whatever_defang_did(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    ordinary = ["it's \"quoted\" <b>&amp;</b>", "caf\u00e9 \u00fc \u65e5\u672c", "emoji \U0001f600 \U0001f468\u200d\U0001f469", "tab\there\nnew line", "  spaces  "]
    odd = "esc \x1b[31m red \u202e rtl\r\nend \x85"      # the face is told these as visible escapes; what it sends back unchanged is the original text
    w.desk.store(win, {"items": [*ordinary, odd]}, epoch(w, win))
    held = lambda: w.desk._face_window(win).inst.state["items"]      # (what the app holds, not what a frame shows)
    assert held() == [*ordinary, odd]
    seen = w.desk.face_of(win)["state"]["items"]      # what the face is given
    assert seen[:5] == ordinary and seen[5] != odd and "\x1b" not in seen[5]
    w.desk.store(win, {"items": [*seen, "new \x1b"]}, epoch(w, win))      # the face adds one and sends the list back
    assert held() == [*ordinary, odd, "new \x1b"]      # the ones it did not change are the originals, its own text is its own


# ---- the document -----------------------------------------------------------------------------------------------------------------------
def test_the_document_holds_the_frame_head_the_element_css_the_bridge_the_element_js_and_the_face_in_that_order():
    parts = (("tokens", ":root{--hue:1}", None), ("zed", "p{color:red}", "tmk.define('zed',class extends tmk.Element{})"))
    doc = face.document("<!--head-->", "<p id=face>hi</p>", parts, {"n": 1, "t": "</script><b>"}, ["7"])
    order = [doc.index(x) for x in ("<!--head-->", "--hue:1", "p{color:red}", "window.tmk=", "tmk.define('zed'", "<p id=face>")]
    assert order == sorted(order)
    assert '<style data-element="tokens">' in doc and '<style data-element="zed">' in doc and '<script data-element="zed">' in doc and 'data-element="tokens"></script>' not in doc      # one tag each; no script for an element without js
    assert "</script><b>" not in doc and "\\u003c/script" in doc      # the first state cannot leave its script
    assert 'state:{"n":1,' in doc and 'keys:["7"]' in doc
    assert face.stamp("a", "b") != face.stamp("a", "c") != face.stamp("b", "c") and face.stamp("a") == face.stamp("a", "")
    for word in ("window.tmk={call,set,draw,chart,on(f)", "window.html=", "[data-call]", 'tmk:"set"', 'tmk:"call"', "tmk.Element=", "define:"):      # what the gui-app skill promises is in the bridge
        assert word in face.bridge(), word


def html_of(*templates):
    """What the bridge's own `html` makes of each JS template (run in node on the lines of bridge.js that define it; `h` is `html`)."""
    text = face.bridge()
    code = text[text.index("class Raw"):text.index("// ---- draw(el, html)")]
    script = f"const window = {{}}; {code}; const h = window.html; console.log(JSON.stringify([{', '.join('String(' + t + ')' for t in templates)}]))"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_html_quotes_a_value_in_an_unquoted_attribute_and_leaves_the_rest_as_it_was():
    out = html_of("h`<b class=${''} data-x=${'1'}>`",                        # an empty value no longer eats the next attribute
                  "h`<b class=${'a b'}>`",                                   # a value with a space stays one attribute
                  "h`<b data-a=${'x\"y'} title= ${\"it's <&>\"}>`",           # quotes, markup and & stay escaped; whitespace after = is fine
                  "h`<b title=\"${'a\"b'}\" data-x=${1}>`",                   # a value in quotes already is not quoted again
                  "h`<a href='/x?a=${'1&2'}' data-to=${'/home'}>t = ${5}</a>`",   # an = inside quotes or in text is not an attribute's
                  "h`<b class=${null} data-x=${false}>`",
                  "h`<ul>${[1, 2].map(n => h`<li class=${'a b'}>${n}</li>`)}</ul>`",   # a list is joined and nested markup passes in content
                  "h`<b class=${h`<i>`} data-l=${['x', 'y']}>`")                # in an attribute Raw is text too
    assert out == ['<b class="" data-x="1">', '<b class="a b">', '<b data-a="x&quot;y" title= "it&#39;s &lt;&amp;&gt;">', '<b title="a&quot;b" data-x="1">',
                   "<a href='/x?a=1&amp;2' data-to=\"/home\">t = 5</a>", '<b class="" data-x="">', '<ul><li class="a b">1</li><li class="a b">2</li></ul>',
                   '<b class="&lt;i&gt;" data-l="xy">']


def test_the_elements_have_every_class_the_skill_names(tmp_path):
    skill = (Path(__file__).parent.parent / "packs" / "skills" / "gui-app" / "skill.md").read_text()
    layer = ComponentLayer(U.StateDir(str(tmp_path / "s")), bytes(range(32)))
    css = "".join(e.css for e in layer.elements().values())
    uses = " ".join(e.use for e in layer.elements().values())
    for cls in ("card", "split", "side", "tools", "seg", "switch", "list", "grid", "row", "col", "between", "grow", "chip", "bar", "cut", "empty", "primary", "soft", "ghost", "icon", "big", "num"):
        assert f".{cls}" in css, cls      # the layer styles it, the list of the elements (which the skill carries by its marker) names it, or the skill itself does
        assert cls in skill + complib.fill(skill, layer.elements()) or cls in uses, cls
    assert complib.MARKER in skill and all(f"- {n}: " in complib.fill(skill, layer.elements()) for n in layer.elements())


def test_a_face_is_served_as_a_frame_with_a_fresh_state_and_a_call_runs_through_the_routes(site):
    w, ui = site
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    ep = epoch(w, win)
    st, _, got = post(ui, "desk_face", {"win": win})
    assert st == 200 and got["epoch"] == ep and got["stamp"] == w.win(win)["frame"]["face"]["stamp"]
    st, r, doc = req(ui, "GET", "/frame/" + got["id"], token=False)
    csp = r.getheader("Content-Security-Policy")
    assert st == 200 and "sandbox allow-scripts" in csp and "default-src 'none'" in csp and "connect-src" not in csp
    text = doc.decode()
    assert text.index("<!doctype") < text.index("--hue") < text.index("window.tmk={call,set,draw") < text.index("<h1 id=t>") and "RTCPeerConnection" in text
    assert post(ui, "desk_call", {"epoch": ep, "win": win, "name": "add", "values": {"text": "run"}})[0] == 200
    assert w.win(win)["frame"]["face"]["state"]["items"] == ["run"]
    st, _, got = post(ui, "desk_face", {"win": win})      # a document made now has the state now
    assert '"items":["run"]' in req(ui, "GET", "/frame/" + got["id"], token=False)[2].decode()
    st, _, got = post(ui, "desk_set", {"epoch": ep, "win": win, "values": {"n": 9}})
    assert st == 200 and got["rev"] == w.win(win)["frame"]["rev"] and w.win(win)["frame"]["face"]["state"]["n"] == 9


def test_the_routes_refuse_what_the_definition_does_not_have_big_values_and_a_missing_window(site):
    w, ui = site
    w.ui.put_app("habits", FACE, "user")
    w.ui.put_app("blocks", {**tiny("Blocks"), "on": {"go": {"do": []}}}, "user")
    win, plain = w.desk.open("habits"), w.desk.open("blocks")
    ep = epoch(w, win)
    state = w.win(win)["frame"]["face"]["state"]
    bad = [("desk_call", {"epoch": ep, "win": win, "name": "nope", "values": {}}), ("desk_call", {"epoch": ep, "win": win, "name": "add", "values": {"text": "x" * 9000}}),
           ("desk_call", {"epoch": ep, "win": win, "name": "add", "values": {"text": {"a": 1}}}), ("desk_call", {"epoch": ep, "win": win, "name": "add", "values": [1]}),
           ("desk_call", {"epoch": ep, "win": win, "name": "x" * 30, "values": {}}), ("desk_call", {"epoch": ep, "win": win, "values": {}}), ("desk_call", {"epoch": ep, "win": "w99", "name": "add", "values": {"text": "x"}}),
           ("desk_call", {"epoch": ep, "win": "../x", "name": "add", "values": {"text": "x"}}), ("desk_call", {"epoch": ep, "win": plain, "name": "go", "values": {}}),
           ("desk_call", {"epoch": ep, "win": win, "name": "add", "values": {f"k{i}": 1 for i in range(70)}}),
           ("desk_set", {"epoch": ep, "win": win, "values": {"nope": 1}}), ("desk_set", {"epoch": ep, "win": win, "values": {}}), ("desk_set", {"epoch": ep, "win": win, "values": [1]}), ("desk_set", {"epoch": ep, "win": "w99", "values": {"n": 1}}),
           ("desk_set", {"epoch": ep, "win": plain, "values": {"n": 1}}), ("desk_face", {"win": plain}), ("desk_face", {"win": "w99"})]
    for route, body in bad:
        st, _, got = post(ui, route, body)
        assert st in (400, 404) and "error" in got, (route, body, st)
    assert w.win(win)["frame"]["face"]["state"] == state
    assert post(ui, "desk_call", {"epoch": ep, "win": win, "name": "reset", "values": {}}, token=False)[0] in (401, 403)      # the token, as every call


# ---- the elements of components.tmk in a face ------------------------------------------------------------------------------------------
BIG = "switch"      # an element of the look that the tests change


def test_the_elements_reach_every_face_a_change_reloads_them_and_undo_takes_it_back(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    win = w.desk.open("habits")
    names = [n for n, _, _ in w.desk.face_of(win)["elements"]]
    assert names[:2] == ["tokens", "base"] and "switch" in names and names[2:] == sorted(names[2:])      # the base first, the others by name
    first = w.win(win)["frame"]["face"]["stamp"]
    w.desk.recompose(BIG, "user", edits={"css": [["--sw:25px", "--sw:40px"]]})
    mine = {n: c for n, c, _ in w.desk.face_of(win)["elements"]}[BIG]
    assert "--sw:40px" in mine
    assert w.win(win)["frame"]["face"]["stamp"] != first and [m["frame"]["face"]["stamp"] for m in w.frames(win)][-1] == w.win(win)["frame"]["face"]["stamp"]      # the page is told: it loads again
    with pytest.raises(ComponentsError, match="url"):
        w.desk.recompose(BIG, "user", values={"css": "a{b:url(x)}"})
    assert "--sw:40px" in w.components.elements()[BIG].css      # a refused change changes nothing
    assert w.desk.undo("user").startswith("undid: component switch")
    assert "--sw:25px" in {n: c for n, c, _ in w.desk.face_of(win)["elements"]}[BIG] and w.win(win)["frame"]["face"]["stamp"] == first


def test_style_components_is_gone_its_key_in_an_old_file_is_ignored_and_never_quarantined(world):
    w = world()
    with pytest.raises(ValueError, match="components.tmk"):
        w.desk.restyle({"components": "h1{color:red}"}, "user")
    w.ck.submit(":style components x.css")
    assert any("components.tmk" in e["text"] or ":component" in e["text"] for e in w.ck.events() if e["type"] == "error")
    assert "components" not in w.style.doc
    w.style.change(lambda doc: doc.__setitem__("components", "h1{color:red}"), "user", "an old file")      # what the first form of faces wrote
    assert w.style.doc["components"] == "h1{color:red}" and w.style.note == ""
    w.desk.restyle({"density": "compact"}, "user")
    assert w.style.doc["density"] == "compact" and w.style.note == ""


# ---- small edits of a face ------------------------------------------------------------------------------------------------------------
def test_set_face_edits_each_old_text_found_exactly_once_or_refused_with_which():
    d = {**FACE, "face": "<h1>Habits</h1><p>one</p><p>one</p>"}
    assert uifiles.patched(d, {"face": [["Habits", "Streaks"], ["<h1>", "<h1 class=big>"]]})["face"] == "<h1 class=big>Streaks</h1><p>one</p><p>one</p>"      # found once, in order
    for edits, why in (([["Habits", "A"], ["missing", "B"]], r"edit 2 \('missing'\) was not found"), ([["<p>one</p>", "x"]], r"edit 1 .* found 2 times"),
                       ([["", "x"]], r"edit 1 is \["), ([["a"]], r"edit 1 is \["), ([["A", 3]], r"edit 1 is \[")):
        with pytest.raises(ValueError, match=why):
            uifiles.patched(d, {"face": edits})
    assert uifiles.patched(d, {"face": "<p>whole</p>"})["face"] == "<p>whole</p>"      # a text is the whole face, as any value
    with pytest.raises(ValueError, match="no face to edit"):
        uifiles.patched(tiny("T"), {"face": [["a", "b"]]})
    assert d["face"].startswith("<h1>Habits")      # the original is not touched


def test_a_brain_makes_a_face_app_and_changes_it_by_small_edits(world):
    brain = FakeBrain("b", [reply({"kind": "app", "name": "habits", "def": FACE}), reply({"kind": "app", "name": "habits", "set": {"face": [["n='+s.n", "n='+s.n+'!'"]]}}),
                            reply({"kind": "app", "name": "habits", "set": {"face": [["nothing like this", "x"]]}})])
    w = world(brain)
    assert w.ck.submit("make me an app to track my habits")["ok"]
    assert "habits" in w.ui.apps() and "it has a face" in "\n".join(e.get("text", "") for e in w.ck.events())
    assert w.ck.submit("add an exclamation mark")["ok"]
    assert "n='+s.n+'!'" in w.ui.apps()["habits"].definition["face"]
    w.ck.submit("break it")      # the brain is asked again with the refusal (it has no more answers: the turn ends there)
    assert "was not found" in "\n".join(str(e.get("text", "")) for e in w.ck.events())
    assert "n='+s.n+'!'" in w.ui.apps()["habits"].definition["face"]


def test_a_brain_reads_a_face_app_as_a_face_in_the_desktop_with_its_definition(world):
    w = world()
    w.ui.put_app("habits", FACE, "user")
    frame = w.win(w.desk.open("habits"))["frame"]
    assert uifiles.screen(frame) == uifiles.NOT_DRAWN and uifiles.layout(None, frame).startswith("not drawn") and uifiles.screen(frame, 0) is None      # (what a page says of a face: tests/test_desk_sees_face.py)
    assert "face" in json.dumps(w.ui.apps()["habits"].definition)
    assert uifiles.screen({**frame, "face": {**frame["face"], "view": True}}) != uifiles.NOT_DRAWN      # with a view the view is read
    assert webui.FRAME_HEAD.startswith("<!doctype html>")
