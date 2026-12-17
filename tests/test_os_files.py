"""The look and the keys are files of the OS (step 4a of the host-to-OS plan): `echo dark > /etc/style/theme`, `echo app:sysmon > /etc/keys/f7`, `rm` for the default, `cat` and `ls`.
A line, a click's `run` and a brain's `run` all go through ONE seam (`Cockpit._apply_files`, after the line): the layer changes with an undo row, or the write is wrong and the line fails.
A real cockpit on a real engine with a scratch state and no brain; a fake brain where one is needed."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakePool, reply, run
from test_desktop_cockpit import texts, wait_for

from tmk import cockpit as C
from tmk import layers as L
from tmk import manifest as M
from tmk.security import Trust

PIN = "<style>:root{--hue:258}</style><button>Add</button>"


def line(ck, text):
    """Type a line; (what it printed last, the `done` event of the turn)."""
    ck.submit(text)
    return texts(ck)[-1] if texts(ck) else "", next(e for e in reversed(ck.events()) if e["type"] == "done")


def say(ck, text):
    line(ck, text)
    return texts(ck)[-1].strip()


def looks(ck):
    return sum(m["type"] == "look" for m in ck.got)


def snapshot(ck):
    """The bytes of the three layers that the files change: an invalid write leaves each byte for byte."""
    return {n: open(p, "rb").read() if os.path.exists(p := os.path.join(ck.desktop.ui._file.state.path, n)) else None for n in ("ui.tmk", "style.tmk", "components.tmk")}


def settings_app(**kw):
    """What a brain builds for "make a Settings app whose buttons change the look": every handler is one `run` step of the OS, none asks a brain."""
    lines = {"Dark": "echo dark > /etc/style/theme", "Light": "echo light > /etc/style/theme", "Green": "echo 150 > /etc/style/accent", "Default": "echo default > /etc/style/accent",
             "Wrong": "echo nosuchtheme > /etc/style/theme", "F7": "echo app:settings > /etc/keys/f7"}
    return {"title": "Settings", "state": {"note": ""},
            "on": {**{n.lower(): {"do": [{"run": cmd, "failed": {"on": "bad"}}, {"set": {"note": "ok"}}]} for n, cmd in lines.items()}, "bad": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}},
            "view": [{"type": "text", "text": "=note"}, *({"type": "button", "label": n, "on_click": {"on": n.lower()}} for n in lines)], **kw}


def press(ck, wid, label):
    desk = ck.desktop
    assert desk.flush(), "the window's saved state did not load"      # (a window that opens loads its state on the writer's thread: a press before that is refused, "loading its saved state")
    snap = next(w for w in desk.snapshot()["windows"] if w["win"] == wid)
    block, item = next((b["id"], None) for b in snap["frame"]["blocks"] if b.get("label") == label)
    desk.event(wid, snap["frame"]["rev"], block=block, item=item)


def changelog(ck, name):
    """The manifest changelog of a layer file, newest first: who changed it and why."""
    return M.Manifest.decode(L.read_layer(os.path.join(ck.runtime.state.path, name)).manifest).changelog


def press_until(ck, wid, label, done):
    """Press until `done()`: a press with the revision of a frame that the page's own tick has just replaced is dropped (the desktop of a real cockpit ticks by itself)."""
    for _ in range(20):
        press(ck, wid, label)
        if wait_for(done, 1):
            return True
    return False


def window(ck, wid):
    return next(w for w in ck.desktop.snapshot()["windows"] if w["win"] == wid)


# ---- 1. one write restyles, from a typed line, a click and a brain; 2. :undo goes back ----------------------------------------------------------
def test_a_typed_line_restyles_and_undo_puts_the_old_theme_back_and_the_file_says_so(ck):
    style = ck.desktop.style
    assert say(ck, "cat /etc/style/theme") == "auto" and looks(ck) == 0
    assert say(ck, "echo dark > /etc/style/theme") == "" and style.doc["theme"] == "dark" and style.doc["themes"]["dark"]["dark"] is True
    assert looks(ck) == 1      # the page is told once (`Desktop.sync`)
    assert say(ck, "cat /etc/style/theme") == "dark"
    assert say(ck, ":undo").startswith("took back change") and "theme" not in style.doc
    assert say(ck, "cat /etc/style/theme") == "auto" and looks(ck) == 2


def test_a_line_that_writes_and_reads_in_the_same_line_agrees_with_itself_and_one_line_may_write_several(ck):
    assert say(ck, "echo roomy > /etc/style/density; cat /etc/style/density") == "roomy" and ck.desktop.style.doc["density"] == "roomy"
    n = looks(ck)
    ck.submit("echo compact > /etc/style/density; echo 8 > /etc/style/radius; echo 400 > /etc/style/accent")      # the accent is wrong: nothing of the folder was changed either
    assert ck.desktop.style.doc["density"] == "roomy" and "radius" not in ck.desktop.style.doc.get("window", {}), "a wrong write of the line changed the others of its folder"
    assert ck.desktop.components.doc.get("accent") is None and looks(ck) == n
    ck.submit("echo compact > /etc/style/density; echo 8 > /etc/style/radius")
    assert ck.desktop.style.doc["density"] == "compact" and ck.desktop.style.doc["window"]["radius"] == 8 and looks(ck) == n + 1      # one change, one sync


def test_the_files_list_the_settings_and_rm_puts_the_default_back(ck):
    assert say(ck, "ls /etc/style").split() == ["accent", "buttons", "density", "font-mono", "font-sans", "opacity", "radius", "shadow", "theme", "title", "wallpaper"]
    assert say(ck, "cat /etc/style/radius /etc/style/opacity /etc/style/buttons /etc/style/font-mono /etc/style/accent").split() == ["18", "1", "right", "default", "default"]
    ck.submit("echo 150 > /etc/style/accent; echo nord > /etc/style/theme; echo 3 > /etc/style/radius")
    assert ck.desktop.components.doc.get("accent") == 150 and ck.desktop.style.doc["theme"] == "nord" and say(ck, "cat /etc/style/accent") == "150"
    ck.submit("rm /etc/style/theme; rm /etc/style/radius; rm /etc/style/accent")
    assert ck.desktop.components.doc.get("accent") is None and "theme" not in ck.desktop.style.doc and "radius" not in ck.desktop.style.doc.get("window", {})
    assert say(ck, "cat /etc/style/theme") == "auto" and say(ck, "echo 0 > /etc/style/accent; cat /etc/style/accent") == "0" and ck.desktop.components.doc.get("accent") == 0


def test_a_click_of_an_app_whose_handler_runs_the_write_restyles_with_no_brain_and_loads_every_face_again(ck):
    desk = ck.desktop
    desk.ui.put_app("settings", settings_app(), "brain:claude")
    desk.ui.put_app("todo", {"title": "Todo", "face": PIN}, "brain:claude")
    wid, todo = desk.open("settings"), desk.open("todo")
    stamp = window(ck, todo)["frame"]["face"]["stamp"]
    assert press_until(ck, wid, "Dark", lambda: desk.style.doc.get("theme") == "dark"), texts(ck, "error")
    assert press_until(ck, wid, "Light", lambda: desk.style.doc.get("theme") == "light")
    assert press_until(ck, wid, "Green", lambda: desk.components.doc.get("accent") == 150), texts(ck, "error")
    assert wait_for(lambda: window(ck, todo)["frame"]["face"]["stamp"] != stamp)      # the face is loaded again with the accent
    assert press_until(ck, wid, "Default", lambda: desk.components.doc.get("accent") is None) and wait_for(lambda: window(ck, todo)["frame"]["face"]["stamp"] == stamp)
    assert wait_for(lambda: not ck.telemetry()["busy"]) and texts(ck, "error") == []      # (nobody told to type)


def test_a_brain_that_runs_the_write_in_a_turn_the_user_typed_restyles_and_the_change_is_the_brains(ck):
    brain = FakeBrain("b", [reply(run("echo light > /etc/style/theme"), say="made it light")])
    ck.pool = FakePool([brain])
    assert ck.submit("make the look light")["ok"] and ck.desktop.style.doc["theme"] == "light" and ck._held == []
    assert changelog(ck, "style.tmk")[0].proposed_by == "brain:b" and changelog(ck, "style.tmk")[0].reason == "style: theme"
    assert line(ck, "echo dark > /etc/style/theme") and changelog(ck, "style.tmk")[0].proposed_by == "user"


# ---- 3. a web-shaped write is held, and :approve writes it -------------------------------------------------------------------------------------


def test_a_line_the_gate_could_not_read_ahead_writes_nothing_when_it_is_not_the_users_act(ck):
    """A grown command may write anywhere: `_perform` cannot hold what it cannot see, so the seam refuses the write afterwards."""
    ck._write_gate = (False, "user", False, False, False)      # (what `_perform` leaves for a line that is not the user's own act and was not approved)
    with pytest.raises(C._Fail, match="only your own"):
        ck._apply_files({"/etc/style/theme": b"dark"})
    assert ck.desktop.style.doc.get("theme") is None and ck._exit == 1


# ---- 4. a wrong write fails the line and changes nothing ------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", ["echo nosuchtheme > /etc/style/theme", "echo 400 > /etc/style/radius", "echo red > /etc/style/accent", "echo nonsense > /etc/keys/f7",
                                 "echo app:calc > /etc/keys/f1", "echo app:calc > /etc/keys/Bad.Key", "echo x > /etc/style/nosuchsetting"])
def test_a_wrong_write_fails_the_line_with_the_layers_sentence_and_leaves_every_layer_byte_for_byte(ck, cmd):
    ck.submit("echo dark > /etc/style/theme; echo app:calc > /etc/keys/f6")      # (something is in the files)
    before = snapshot(ck)
    _, done = line(ck, cmd)
    assert not done["ok"] and done["exit"] != 0 and texts(ck, "error"), done
    assert snapshot(ck) == before and ck.desktop.style.doc["theme"] == "dark" and say(ck, "cat /etc/style/theme") == "dark"


def test_a_press_that_writes_a_wrong_value_runs_the_failed_handler_and_skips_the_steps_behind_it(ck):
    ck.desktop.ui.put_app("settings", settings_app(), "brain:claude")
    wid, before = ck.desktop.open("settings"), snapshot(ck)
    said = lambda: "".join(b.get("text", "") for b in window(ck, wid)["frame"]["blocks"])
    assert press_until(ck, wid, "Wrong", lambda: "no theme called nosuchtheme" in said()) and snapshot(ck) == before
    assert press_until(ck, wid, "Dark", lambda: ck.desktop.style.doc.get("theme") == "dark") and wait_for(lambda: said() == "ok")


def test_what_follows_a_wrong_write_with_and_still_runs_but_the_line_fails(ck):
    """The kernel's `$?` was 0 when the write closed, so `&&` goes on: the limit is stated in the design; the line fails after it."""
    _, done = line(ck, "echo nosuchtheme > /etc/style/theme && echo after")
    assert not done["ok"] and done["exit"] == 1 and ck.desktop.style.doc.get("theme") is None


# ---- 5. the keys --------------------------------------------------------------------------------------------------------------------------
def test_a_file_maps_a_key_rm_restores_the_default_and_ls_lists_them_all(ck):
    keys = ck.desktop.ui
    assert say(ck, "ls /etc/keys").split() == ["f1", "f10", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "meta"]
    assert say(ck, "cat /etc/keys/f7 /etc/keys/f6 /etc/keys/meta").split() == ["none", "apps", "apps"]
    assert say(ck, "echo app:sysmon > /etc/keys/f7") == "" and keys.keys()["f7"] == "app:sysmon" and say(ck, "cat /etc/keys/f7") == "app:sysmon"
    ck.submit("rm /etc/keys/f7")
    assert keys.keys()["f7"] == "none" and say(ck, "cat /etc/keys/f7") == "none"
    ck.submit("echo app:sysmon > /etc/keys/f6")      # (a default key is replaced and goes back to its default)
    assert keys.keys()["f6"] == "app:sysmon"
    ck.submit("rm /etc/keys/f6")
    assert keys.keys()["f6"] == "apps"
    ck.submit("echo app:calls > /etc/keys/f6; echo pin:notes > /etc/keys/ctrl+k")      # a key is any name of letters, digits, + and -: the page honours what the config names
    assert keys.keys()["f6"] == "app:calls" and keys.keys()["ctrl+k"] == "pin:notes" and "ctrl+k" in say(ck, "ls /etc/keys").split()
    ck.submit("rm /etc/keys/ctrl+k")
    now = keys.keys()
    assert "ctrl+k" not in now and now["f6"] == "app:calls"
    assert say(ck, ":undo").startswith("took back")      # a change of the keys is an undo row like any other
    now = keys.keys()
    assert "ctrl+k" in now


# ---- the desktop: /etc/desk/layout and /etc/desk/autostart ------------------------------------------------------------------------------------
def test_the_desktop_is_two_files_typed_or_run_by_a_brain_rm_is_the_default_a_wrong_write_fails_and_undo_takes_it_back(ck):
    ui = ck.desktop.ui
    assert say(ck, "ls /etc/desk").split() == ["autostart", "layout"] and say(ck, "cat /etc/desk/layout") == "split" and say(ck, "cat /etc/desk/autostart") == ""
    assert say(ck, "echo desktop > /etc/desk/layout") == "" and ui.config["layout"]["web"] == "desktop" and say(ck, "cat /etc/desk/layout") == "desktop"
    ck.submit("echo calc pin:notes > /etc/desk/autostart")
    assert ui.config["autostart"] == ["calc", "pin:notes"] and say(ck, "cat /etc/desk/autostart").split() == ["calc", "pin:notes"]
    ck.pool = FakePool([FakeBrain("b", [reply(run("echo split > /etc/desk/layout"), say="back")])])      # (a brain's run, in a turn the user typed)
    assert ck.submit("lay the page out as a split")["ok"] and ui.config["layout"]["web"] == "split" and changelog(ck, "ui.tmk")[0].proposed_by == "brain:b"
    before = snapshot(ck)
    for bad in ("echo sideways > /etc/desk/layout", "echo 'Bad Name' > /etc/desk/autostart", "echo x > /etc/desk/other"):
        _, done = line(ck, bad)
        assert not done["ok"] and done["exit"] == 1 and snapshot(ck) == before and ui.config["autostart"] == ["calc", "pin:notes"], bad
    ck.submit("rm /etc/desk/autostart; echo > /etc/desk/layout")      # (rm and an empty file are the default)
    assert ui.config["autostart"] == [] and ui.config["layout"]["web"] == "split"
    ck.submit("echo desktop > /etc/desk/layout")
    assert say(ck, ":undo").startswith("took back") and ui.config["layout"]["web"] == "split"




def test_the_model_file_is_a_plain_file_still(ck):
    assert say(ck, "cat /etc/model") == "sonnet" and say(ck, "echo opus > /etc/model; cat /etc/model") == "opus"


def test_a_write_that_a_restart_runs_again_writes_nothing(ck):
    """The unsaved lines of an earlier session run again on a new engine: the layers already hold what they did, and a stale value must not be applied by the next line."""
    ck.runtime.replaying = True
    ck.submit("echo dark > /etc/style/theme")
    assert ck.desktop.style.doc.get("theme") is None and say(ck, "cat /etc/style/theme") == "auto"
    ck.runtime.replaying = False
    ck.submit("echo light > /etc/style/theme")
    assert ck.desktop.style.doc["theme"] == "light"


# ---- 4b: elements, skills and app definitions are files too ----------------------------------------------------------------------------------
ELEMENT = ["---", "name: rating", "use: stars", "---", "<tmk-rating>x</tmk-rating>"]


def write_element(ck, name="rating", css="tmk-rating{color:red}"):
    """What a brain's `persist` or a user's `cat > f` leaves: the three files of an element."""
    ck.runtime.put_files({f"/notes/{name}.md": "\n".join(ELEMENT).replace("rating", name).encode(), f"/notes/{name}.css": css.encode()}, parents=True)
    return f"cat /notes/{name}.md > /components/{name}/element.md; cat /notes/{name}.css > /components/{name}/element.css"


def test_a_line_makes_an_element_of_your_own_and_rm_r_deletes_it_and_undo_brings_it_back(ck):
    comp = ck.desktop.components
    assert "tokens/" in say(ck, "ls /components").split() and "off" not in say(ck, "ls /components/tokens").split()
    ck.submit(f"mkdir /components/rating; {write_element(ck)}")
    assert comp.elements()["rating"].own and comp.elements()["rating"].css == "tmk-rating{color:red}" and say(ck, "cat /components/rating/element.css") == "tmk-rating{color:red}"
    assert changelog(ck, "components.tmk")[0].proposed_by == "user" and say(ck, ":undo").startswith("took back") and "rating" not in comp.elements()
    ck.submit(f"mkdir /components/rating; {write_element(ck)}")
    ck.submit("rm -r /components/rating")
    assert "rating" not in comp.elements() and "rating" not in comp.doc["elements"]


def test_a_shipped_element_is_replaced_by_a_write_off_by_touch_and_on_by_rm_and_rm_r_turns_it_off(ck):
    comp, before = ck.desktop.components, ck.desktop.components.elements()["switch"].css
    ck.runtime.put_files({"/notes/s.css": b"switch{x:y}"}, parents=True)
    ck.submit("cat /notes/s.css > /components/switch/element.css")
    assert comp.elements()["switch"].own and comp.elements()["switch"].css == "switch{x:y}" and comp.elements()["switch"].use
    ck.submit("rm -r /components/switch")      # (your own version goes: the shipped one is back)
    assert not comp.elements()["switch"].own and comp.elements()["switch"].css == before
    ck.submit("touch /components/switch/off")
    assert "switch" not in comp.elements() and "off" in say(ck, "ls /components/switch").split() and "switch" in comp.doc["off"] and "switch" not in comp.doc["elements"]
    ck.submit("rm /components/switch/off")
    assert "switch" in comp.elements() and comp.doc["off"] == []
    ck.submit("rm -r /components/switch")
    assert "switch" not in comp.elements() and "switch" in comp.elements(only_on=False)
    ck.submit("touch /components/tokens/off")      # the base cannot be turned off, and the line fails with the layer's sentence
    assert "tokens" in comp.elements() and "base of the other elements" in texts(ck, "error")[-1]


def test_a_skill_is_written_as_a_file_and_the_filled_elements_block_gets_its_marker_back(ck):
    skills = ck.skills
    filled = say(ck, "cat /skills/gui-app/skill.md")
    assert "{{components}}" not in filled and "- tokens:" in filled
    ck.runtime.put_files({"/notes/s.md": (filled + "\nmore.\n").encode()}, parents=True)
    ck.submit("cat /notes/s.md > /skills/gui-app/skill.md")
    got = skills.skills()["gui-app"]
    assert got.own and "{{components}}" in got.text and "- tokens:" not in got.text and got.text.endswith("more.")
    ck.submit("touch /skills/gui-app/off")
    assert "gui-app" not in skills.skills() and say(ck, ":undo").startswith("took back") and "gui-app" in skills.skills()
    ck.submit("rm -r /skills/gui-app")
    assert "gui-app" not in skills.skills() and "gui-app" not in skills.doc["skills"] or not skills.skills(only_on=False)["gui-app"].own


@pytest.mark.parametrize("cmd", ["echo nonsense > /components/switch/element.md", "echo x > /components/switch/other.txt",
                                 "echo x > /skills/gui-app/skill.md", "echo x > /skills/gui-app/notes.txt"])
def test_a_wrong_element_or_skill_write_fails_the_line_and_every_layer_is_as_it_was(ck, cmd):
    before = snapshot(ck) | {"skills.tmk": None}
    _, done = line(ck, cmd)
    assert not done["ok"] and done["exit"] == 1 and texts(ck, "error") and (snapshot(ck) | {"skills.tmk": None}) == before
    assert not os.path.exists(os.path.join(ck.runtime.state.path, "skills.tmk"))


def test_a_line_that_writes_two_roots_changes_both_or_neither(ck):
    ck.submit("echo dark > /etc/style/theme; echo x > /components/switch/element.md")      # the second is wrong
    assert ck.desktop.style.doc.get("theme") is None and say(ck, "cat /etc/style/theme") == "auto"
    ck.submit("echo nosuchkey > /etc/keys/f7; echo 150 > /etc/style/accent; echo dark > /etc/style/theme")
    assert ck.desktop.components.doc.get("accent") is None and ck.desktop.style.doc.get("theme") is None
    ck.submit("echo app:sysmon > /etc/keys/f7; echo 150 > /etc/style/accent; touch /components/switch/off")
    assert ck.desktop.ui.keys()["f7"] == "app:sysmon" and ck.desktop.components.doc.get("accent") == 150 and "switch" not in ck.desktop.components.elements()




def test_a_brain_persists_a_whole_file_of_the_os_through_the_same_seam_and_curl_o_is_refused_before_the_fetch(ck):
    css = "tmk-rating{color:red}"
    ck.pool = FakePool([FakeBrain("b", [reply({"kind": "persist", "path": "/components/rating/element.md", "text": "\n".join(ELEMENT)},
                                                  {"kind": "persist", "path": "/components/rating/element.css", "text": css})])])
    assert ck.submit("make a chip")["ok"] and ck.desktop.components.elements()["rating"].css == css
    assert changelog(ck, "components.tmk")[0].proposed_by == "brain:b" and ck.desktop.components.elements()["rating"].trust == Trust.MODEL
    ck.pool = FakePool([FakeBrain("b", [reply({"kind": "persist", "path": "/components/rating/element.css", "text": "x{url(y)}"})])])
    before = snapshot(ck)
    ck.submit("break it")
    assert snapshot(ck) == before
    _, done = line(ck, "curl -o /components/rating/element.css http://127.0.0.1:9/x")
    assert not done["ok"] and "write it with a line" in "\n".join(texts(ck, "error"))


def test_an_app_definition_is_written_to_its_file_and_a_new_name_makes_the_app_and_opens_no_window(ck):
    import json
    defn = {"title": "Tally", "state": {"n": 0}, "view": [{"type": "text", "text": "=n"}]}
    ck.desktop.ui.put_app("counter", defn, "user")
    assert json.loads(say(ck, "cat /sys/ui/counter/definition")) == defn
    ck.runtime.put_files({"/notes/t.json": json.dumps(defn).encode()}, parents=True)
    ck.pool = FakePool([FakeBrain("b", [reply({"kind": "persist", "path": "/sys/ui/tally/definition", "text": json.dumps(defn)})])])
    assert ck.submit("make tally")["ok"] and ck.desktop.ui.apps()["tally"].definition == defn and not ck.desktop.names()
    ck.submit("cat /notes/t.json > /sys/ui/tally/definition")      # the same text: no change
    ck.submit("echo '{\"title\": 3}' > /sys/ui/tally/definition")
    assert ck.desktop.ui.apps()["tally"].definition == defn and texts(ck, "error")


def test_rm_r_of_an_app_removes_it_with_its_keys_and_state_and_undo_brings_it_back(ck):
    """9c: `rm -r /sys/ui/NAME` removes an app with its keys, through the same seam as every other write of the OS; its state stays, so `:undo` brings it back whole."""
    defn = {"title": "Tally", "state": {"n": 0}, "view": [{"type": "text", "text": "=n"}]}
    ck.desktop.ui.put_app("tally", defn, "user")
    ck.desktop.ui.configure({"keys": {"f7": "app:tally"}, "autostart": ["tally"]}, "user")
    ck.desktop.sync()
    ck.runtime.put_files({"/apps/tally/state/n": b"7"}, parents=True)
    assert say(ck, "rm -r /sys/ui/tally") == ""
    assert "tally" not in ck.desktop.ui.apps() and ck.desktop.ui.keys()["f7"] == "none" and ck.desktop.ui.config.get("autostart", []) == []
    ck.submit(":undo")
    assert ck.desktop.ui.apps()["tally"].definition == defn and ck.desktop.ui.keys()["f7"] == "app:tally"
    assert ck.desktop.flush() and ck.runtime.run("cat /apps/tally/state/n")["text"].strip() == "7"      # the state is not erased by the removal: an undo brings it back whole
    line(ck, "rm -r /sys/ui/nosuch")
    assert "no such file" in texts(ck)[-1]
    ck.submit("rm /sys/ui/tally/definition")      # the file is the app
    assert "tally" not in ck.desktop.ui.apps()


def test_an_app_that_takes_the_name_of_a_removed_one_starts_with_empty_state(ck):
    ck.desktop.ui.put_app("tally", {"title": "Tally", "state": {"n": 0}, "view": [{"type": "text", "text": "=n"}]}, "user")
    ck.desktop.sync()
    ck.runtime.put_files({"/apps/tally/state/n": b"7"}, parents=True)
    say(ck, "rm -r /sys/ui/tally")
    assert ck.desktop.flush() and ck.runtime.run("cat /apps/tally/state/n")["text"] == "7"      # (kept while the name is free)
    ck.desktop.ui.put_app("tally", {"title": "Other", "state": {"n": 0}, "view": [{"type": "text", "text": "=n"}]}, "user")
    ck.desktop.sync()
    assert ck.desktop.flush() and "no such file" in ck.runtime.run("cat /apps/tally/state/n")["text"]
    assert not ck.desktop.names() and ck.desktop.open("tally") and ck.desktop.flush()      # a window of it starts from nothing too
    assert ck.runtime.run("cat /apps/tally/state/n")["text"].strip() == "0"


def test_a_web_shaped_copy_of_a_removed_app_does_not_inherit_its_state(ck):
    defn = {"title": "Tally", "state": {"n": 0}, "view": [{"type": "text", "text": "=n"}]}
    ck.desktop.ui.put_app("tally", defn, "user")
    ck.desktop.sync()
    ck.runtime.put_files({"/apps/tally/state/n": b"7"}, parents=True)
    say(ck, "rm -r /sys/ui/tally")
    assert ck.desktop.flush() and ck.runtime.run("cat /apps/tally/state/n")["text"] == "7"
    ck.desktop.ui.put_app("tally", defn, "brain:x", web=True)      # the same definition, written by a line that web text shaped
    ck.desktop.sync()
    assert ck.desktop.flush() and "no such file" in ck.runtime.run("cat /apps/tally/state/n")["text"]


def test_a_rm_that_a_restart_replays_writes_nothing(ck):
    ck.submit("echo app:sysmon > /etc/keys/f7")
    ck.runtime.replaying = True
    ck.submit("rm /etc/keys/f7")
    ck.runtime.replaying = False
    ck.submit("echo light > /etc/style/theme")
    assert ck.desktop.ui.keys()["f7"] == "app:sysmon" and ck.desktop.style.doc["theme"] == "light"


def test_an_empty_file_is_the_default_like_rm_and_a_folder_of_the_users_hides_a_root_which_then_writes_a_plain_file(ck):
    ck.submit("echo dark > /etc/style/theme; echo 150 > /etc/style/accent")
    ck.submit("echo > /etc/style/theme; echo > /etc/style/accent")
    assert "theme" not in ck.desktop.style.doc and ck.desktop.components.doc.get("accent") is None
    ck.runtime.unmounted.add("/etc/style")      # (a folder of the user's was there: the mount was not made)
    assert not ck._root_of("/etc/style/theme") and not ck._touches("/etc/style/theme") and ck._root_of("/etc/keys/f7")


# ---- review fixes: what web text shaped keeps its tag, in a definition and in every seam ------------------------------------------------------------------------
WEBDEF = {"title": "Web", "state": {"n": 0}, "view": [{"type": "text", "text": "=n"}]}




def test_a_brain_has_no_remove_app_action(ck):
    ck.pool = FakePool([FakeBrain("b", [reply({"kind": "remove_app", "name": "calc"}), reply(say="sorry")])])
    ck.desktop.ui.put_app("calc", WEBDEF, "user")
    ck.submit("remove calc")
    assert "calc" in ck.desktop.ui.apps() and "kind must be one of" in ck.pool.brains[0].calls[1][1]      # the action is gone: the reply is refused and the brain is told why






def test_the_seam_judges_what_the_line_read_while_it_ran_not_only_what_the_gate_saw_ahead(ck):
    """The gate cannot see what a grown command reads: the web text that lowered the result of the line (`_res`) is judged after it."""
    ck._write_gate, ck._typed, ck._res = (True, "user", False, False, False), "a line", Trust.WEB
    with pytest.raises(C._Fail, match="read web text"):      # the look and the keys: the person can type the line themselves
        ck._apply_files({"/etc/style/theme": b"dark"})
    with pytest.raises(C._Fail, match="never made from text the web shaped"):
        ck._apply_files({"/components/switch/off": b""})
    assert ck.desktop.style.doc.get("theme") is None and "switch" in ck.desktop.components.elements()
    ck._apply_files({"/sys/ui/calc/definition": json.dumps(WEBDEF).encode()})      # a definition is kept, with its tag
    assert ck.desktop.ui.apps()["calc"].web
    ck._write_gate = (True, "user", False, True, False)
    ck._apply_files({"/etc/style/theme": b"dark"})      # what the user approved is theirs
    assert ck.desktop.style.doc["theme"] == "dark"


def test_a_folder_a_line_makes_is_no_file(ck):
    _, done = line(ck, "mkdir /skills/new; mkdir /skills/new/ref")
    assert done["ok"] and texts(ck, "error") == [] and "new" not in ck.skills.skills(only_on=False)
    assert line(ck, "mkdir /components/mine")[1]["ok"] and "mine" not in ck.desktop.components.elements(only_on=False)


def test_what_a_brain_wrote_into_a_skill_or_an_element_lowers_the_turn_that_reads_it_to_model_through_the_file_itself(ck):
    """No rule of the gate looks ahead at /skills and /components: the file says who made it when a line reads it (`_Leaf.read`)."""
    ck.pool = FakePool([FakeBrain("b", [reply({"kind": "persist", "path": "/skills/tip/skill.md", "text": "---\nname: tip\nwhen: always\n---\nbe brief"},
                                                  {"kind": "persist", "path": "/components/rating/element.md", "text": "\n".join(ELEMENT)},
                                                  {"kind": "persist", "path": "/components/rating/element.css", "text": "tmk-rating{color:red}"})])])
    assert ck.submit("make a skill and an element")["ok"] and ck.skills.skills()["tip"].trust == Trust.MODEL
    assert line(ck, "cat /components/tokens/element.css")[1]["low"] == Trust.LOCAL      # (what tmk ships is a plain file)
    for path in ("/skills/tip/skill.md", "/components/rating/element.css", "/skills/gui-app/skill.md"):      # (the last: filled with the element a brain made)
        assert line(ck, f"cat {path}")[1]["low"] == Trust.MODEL, path


# ---- 5. request lines: /sys/req is a file the OS asks the host with (tmk/requests.py, `Cockpit._serve_requests`) ------------------------------------
WX = b'{"current": {"temperature_2m": 7.4}, "daily": {"temperature_2m_max": [8.1, 9, 9.5, 7, 6.2, 5.9, 10.3]}}'


class Page(BaseHTTPRequestHandler):
    hits: ClassVar[list] = []

    def do_GET(self):
        Page.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(WX)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(WX)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    Page.hits = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()




def test_a_typed_fetch_request_saves_the_page_and_json_reads_it(ck, server):
    url = f"http://127.0.0.1:{server.server_port}/v1/forecast?current=temperature_2m&forecast_days=7"
    began = time.monotonic()
    _, done = line(ck, f'echo "@fetch {url} /home/wx.json" > /sys/req')
    assert time.monotonic() - began < 2 and done["ok"] and done["exit"] == 0, texts(ck, "error")
    assert Page.hits == ["/v1/forecast?current=temperature_2m&forecast_days=7"]
    assert say(ck, "json /home/wx.json current.temperature_2m daily.temperature_2m_max.6").split("\n") == ["7.4", "10.3"]
    assert say(ck, "cat /sys/req") == ""      # write-only: it reads as an empty file


def fetching_app(url, out="/home/wx.json"):
    """What the gui-app skill teaches (ref/talk.md): JSON with no brain, a `run` step that writes a request line, and the step behind it (it waits for the line) that reads the file."""
    return {"title": "Weather", "state": {"temp": "", "hi": "", "note": ""},
            "on": {"get": {"do": [{"run": f'echo "@fetch {url} {out}" > /sys/req', "failed": {"on": "bad"}},
                                  {"run": f"json {out} current.temperature_2m", "into": "temp"}, {"run": f"json {out} daily.temperature_2m_max.6", "into": "hi"}]},
                   "bad": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}},
            "view": [{"type": "text", "text": "='now ' + strip(temp) + ' max ' + strip(hi) + ' ' + note"}, {"type": "button", "label": "Refresh", "on_click": {"on": "get"}}]}


def test_an_app_gets_json_with_no_brain_by_a_run_step_that_writes_a_request_line_and_a_step_that_reads_the_file(ck, server):
    desk, url = ck.desktop, f"http://127.0.0.1:{server.server_port}/v1/forecast"
    desk.ui.put_app("wx", fetching_app(url), "brain:claude")
    wid = desk.open("wx")
    press(ck, wid, "Refresh")
    assert wait_for(lambda: "now 7.4 max 10.3" in str(window(ck, wid)["frame"]["blocks"])), (window(ck, wid)["frame"]["blocks"], texts(ck, "error"))
    assert Page.hits == ["/v1/forecast"] and not ck.brain_service.active()      # no brain asked


def test_an_app_whose_fetch_fails_tells_its_failed_handler_and_the_step_behind_waits_for_nothing(ck):
    desk = ck.desktop
    desk.ui.put_app("wx", fetching_app("http://127.0.0.1:1/none"), "brain:claude")      # nothing listens there
    wid = desk.open("wx")
    press(ck, wid, "Refresh")
    assert wait_for(lambda: "failed: cannot connect" in str(window(ck, wid)["frame"]["blocks"])), window(ck, wid)["frame"]["blocks"]      # `failed` was told why
    assert "now  max  " in str(window(ck, wid)["frame"]["blocks"]) and not ck.brain_service.active()      # the read behind it never ran


def test_a_request_to_open_an_app_opens_it_and_several_lines_and_writes_all_run_in_order(ck):
    assert line(ck, 'echo "@open calc" > /sys/req')[1]["ok"] and "calc" in ck.desktop.names()
    ck.submit(":close calc")
    assert not ck.desktop.names()
    ck.submit('echo "@open calc" >> /sys/req; echo "@run echo hi > /home/a" >> /sys/req; echo "@open sysmon" >> /sys/req')
    assert ck.desktop.names() == {"calc", "sysmon"} and say(ck, "cat /home/a") == "hi"


def test_nine_request_lines_are_refused_whole_and_a_bad_line_runs_nothing_of_its_batch(ck):
    ck.submit("; ".join(['echo "@open calc" >> /sys/req'] * 9))
    done = next(e for e in reversed(ck.events()) if e["type"] == "done")
    assert not ck.desktop.names() and done["exit"] == 1 and "bad request line 9: at most 8" in texts(ck, "error")[-1]
    ck.submit('echo "@open calc" > /sys/req; echo "@boom" >> /sys/req')
    assert not ck.desktop.names() and "bad request line 2" in texts(ck, "error")[-1]


def test_a_failed_request_fails_the_line_after_the_others_ran(ck):
    _, done = line(ck, 'echo "@open nosuchapp" > /sys/req; echo "@open calc" >> /sys/req')
    assert done["exit"] == 1 and "calc" in ck.desktop.names() and "@open: " in texts(ck, "error")[-1]
    ck.submit('echo "@ask {}" > /sys/req')      # an app's verbs come with step 7: a line may not say them
    assert "bad request line 1" in texts(ck, "error")[-1]


def test_a_restart_that_runs_a_line_again_serves_no_request(ck, server):
    ck.runtime.replaying = True
    ck.submit(f'echo "@open calc" > /sys/req; echo "@fetch http://127.0.0.1:{server.server_port}/x /home/x" >> /sys/req')
    ck.runtime.replaying = False
    assert not ck.desktop.names() and Page.hits == []
    ck.submit('echo "@open sysmon" > /sys/req')
    assert ck.desktop.names() == {"sysmon"}      # nothing of the replayed line was left in the box






def test_requests_nest_two_deep_and_no_deeper(ck):
    ck.submit('echo "@run echo \\"@open calc\\" > /sys/req" > /sys/req')      # depth 2: a request's own line writes a request
    assert "calc" in ck.desktop.names()
    ck.submit(":close calc")
    ck.submit('echo "@run echo \\"@run echo \\\\\\"@open calc\\\\\\" > /sys/req\\" > /sys/req" > /sys/req')      # depth 3
    assert "calc" not in ck.desktop.names() and "nest 2 deep" in texts(ck, "error")[-1]


def test_a_brains_request_line_is_judged_as_its_own_run_is(ck):
    brain = FakeBrain("b", [reply(run('echo "@open calc" > /sys/req'), say="opened")])
    ck.pool = FakePool([brain])
    assert ck.submit("open the calculator")["ok"] and "calc" in ck.desktop.names()


# ---- the review of the host half ---------------------------------------------------------------------------------------------------------

