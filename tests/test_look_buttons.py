"""Settings buttons that change the look with no brain (the real-Claude trial of 2026-12-15, item 6): `light`, `dark` and `auto` are names the look layer knows, the person's accent
(`echo HUE > /etc/style/accent`) reaches every face, even one that pins its own `--hue`, a button's `run` step is `echo dark > /etc/style/theme` (the files of tests/test_os_files.py, here
with the fake runtime of tests/test_desktop.py: `files_world`), and a press that cannot run says so in the app's own window. The real layers; no engine."""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain
from test_desktop_cockpit import files_world, texts, wait_for, world  # noqa: F401 - the fixture

from tmk import components as K
from tmk import face
from tmk import style as S
from tmk import userfs as U

H = bytes(range(32))
PIN = "<style>:root{--hue:258}</style><button>Add</button>"      # what a brain wrote by habit
LINE = "list the stuff lying around here"      # no command, no pronoun: only a brain understands it


def settings_app(**kw):
    """What a brain builds for "make a Settings app whose buttons change the look": every button's handler is one `run` step of the OS, none asks a brain."""
    lines = {"Dark": "echo dark > /etc/style/theme", "Light": "echo light > /etc/style/theme", "Auto": "echo auto > /etc/style/theme", "Green": "echo 150 > /etc/style/accent",
             "Default": "echo default > /etc/style/accent", "Off": ":component off base", "Undo": ":component undo"}
    return {"title": "Settings", "state": {"last": ""},
            "on": {n.lower(): {"do": [{"set": {"last": n}}, {"run": line}]} for n, line in lines.items()},
            "view": [{"type": "text", "text": "=last"}, *({"type": "button", "label": n, "on_click": {"on": n.lower()}} for n in lines)], **kw}


# ---- (a) the names ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("typed", "dark"), [("dark", True), ("Dark", True), ("light", False), ("LIGHT", False)])
def test_light_and_dark_are_themes_the_look_knows_and_a_name_is_read_in_lower_case(tmp_path, typed, dark):
    layer = S.StyleLayer(U.StateDir(str(tmp_path)), H)
    layer.configure(S.parse_setting("theme", typed), "user")
    assert layer.doc["theme"] == typed.lower() and layer.doc["themes"][typed.lower()]["dark"] is dark
    look = S.Look(layer)
    assert look.theme.dark is dark and look.theme.name == typed.lower()
    assert f"color-scheme: {'dark' if dark else 'light'};" in look.desk_css()      # what the desk page reads to make the scheme of every face


def test_auto_goes_back_to_the_omarchy_or_system_look_and_an_unknown_name_lists_light_and_dark(tmp_path):
    layer = S.StyleLayer(U.StateDir(str(tmp_path)), H)
    layer.configure(S.parse_setting("theme", "dark"), "user")
    layer.configure(S.parse_setting("theme", "auto"), "user")
    assert layer.doc["theme"] == "auto"
    with pytest.raises(S.StyleError, match=r"auto.*dark.*light"):
        layer.configure(S.parse_setting("theme", "paperish"), "user")


def accent(layer, hue):
    """What the file /etc/style/accent does to the layer (osfiles.py): a hue, or None for the faces' own."""
    return layer.change(lambda doc: doc.pop("accent", None) if hue is None else doc.__setitem__("accent", hue), "user", "style: accent")


# ---- (b) the accent --------------------------------------------------------------------------------------------------------------------
def test_the_accent_is_one_more_style_after_every_element_that_beats_a_face_that_pins_its_own_hue(tmp_path):
    layer = K.ComponentLayer(U.StateDir(str(tmp_path)), H)
    plain = layer.bundle()
    assert not any(n == K.ACCENT_PART for n, _, _ in plain.parts) and layer.doc.get("accent") is None
    assert accent(layer, 150) is True
    bundle = layer.bundle()
    assert bundle.parts[-1] == (K.ACCENT_PART, ":root{--hue:150!important}", None) and bundle.digest != plain.digest      # every face is loaded again with it
    html = face.document("<!doctype html>", PIN, bundle.parts)
    assert html.index('data-element="tokens"') < html.index('data-element="_accent"') < html.index(PIN)      # (the face's own pin comes later, and `!important` wins over it)
    assert accent(layer, 150) is False and layer.bundle().digest == bundle.digest
    assert accent(layer, None) is True and layer.bundle().digest == plain.digest and "accent" not in layer.doc


def test_the_accent_is_kept_in_the_file_and_only_a_hue_goes_in(tmp_path):
    state = U.StateDir(str(tmp_path))
    accent(K.ComponentLayer(state, H), 20)
    assert K.ComponentLayer(state, H).doc.get("accent") == 20      # (a new session reads it back)
    layer = K.ComponentLayer(state, H)
    for bad in (361, -1, "red", 1.5, True, "50;}"):
        with pytest.raises(K.ComponentsError, match="hue"):
            accent(layer, bad)
    assert layer.doc.get("accent") == 20


# ---- (d) a button is a line of the OS ---------------------------------------------------------------------------------------------------
def test_a_settings_press_changes_the_look_with_no_brain_and_the_accent_loads_every_face_again(world):  # noqa: F811
    w = files_world(world(FakeBrain("b", [])))
    w.ui.put_app("settings", settings_app(), "brain:claude")
    w.ui.put_app("todo", {"title": "Todo", "face": PIN}, "brain:claude")
    wid, todo = w.desk.open("settings"), w.desk.open("todo")
    stamp = w.win(todo)["frame"]["face"]["stamp"]
    w.press(wid, "Dark")
    assert wait_for(lambda: w.style.doc.get("theme") == "dark"), texts(w.ck, "error")
    w.press(wid, "Light")
    assert wait_for(lambda: w.style.doc.get("theme") == "light")
    w.press(wid, "Green")
    assert wait_for(lambda: w.components.doc.get("accent") == 150), texts(w.ck, "error")
    assert wait_for(lambda: w.win(todo)["frame"]["face"]["stamp"] != stamp)      # the face is loaded again with the accent
    w.press(wid, "Default")
    assert wait_for(lambda: w.components.doc.get("accent") is None) and wait_for(lambda: w.win(todo)["frame"]["face"]["stamp"] == stamp)
    assert wait_for(lambda: not w.ck.telemetry()["busy"]) and w.ck.router.brains[0].calls == [] and texts(w.ck, "error") == []      # (no brain asked, nobody told to type)


@pytest.mark.parametrize("button", ["Off", "Undo"])
def test_a_button_runs_the_look_and_the_accent_only_and_says_what_it_refused(world, button):  # noqa: F811
    """The verbs of the elements are no click's: `:component` is no line of the kernel (its own step is 4b of the host-to-OS plan)."""
    w = files_world(world(FakeBrain("b", [])))
    w.ui.put_app("settings", settings_app(), "brain:claude")
    wid = w.desk.open("settings")
    w.press(wid, "Green")      # (something to undo)
    assert wait_for(lambda: w.components.doc.get("accent") == 150)
    before = (w.style.doc, w.components.doc)
    w.press(wid, button)
    assert wait_for(lambda: texts(w.ck, "error")), "nothing was said"
    assert wait_for(lambda: not w.ck.telemetry()["busy"]) and (w.style.doc, w.components.doc) == before and w.ck.router.brains[0].calls == []


def test_a_window_that_web_text_shaped_cannot_change_the_look_by_a_press_and_the_press_is_held(world):  # noqa: F811
    w = files_world(world(FakeBrain("b", [])))
    w.ui.put_app("settings", settings_app(), "brain:claude", web=True)
    wid = w.desk.open("settings")
    before = (w.style.doc, w.components.doc)
    w.press(wid, "Dark")
    assert wait_for(lambda: w.ck._held)
    w.press(wid, "Green")
    assert wait_for(lambda: not w.ck.telemetry()["busy"])
    assert (w.style.doc, w.components.doc) == before


# ---- (c) a press that cannot run says so in its own window --------------------------------------------------------------------------------
def test_a_press_while_a_turn_waits_for_a_brain_writes_the_look_beside_it(world):  # noqa: F811
    """The look was a verb that a turn waiting for a brain did not allow beside it; a file is a line like any other: the user's own press runs at once."""
    brain = FakeBrain("b", ["BLOCK"])
    w = files_world(world(brain))
    w.ui.put_app("settings", settings_app(), "brain:claude")
    wid = w.desk.open("settings")
    typed = threading.Thread(target=w.ck.submit, args=(LINE,), daemon=True)
    typed.start()
    assert brain.asked.wait(5)
    assert wait_for(lambda: w.ck.telemetry()["busy"])
    w.press(wid, "Dark")
    assert wait_for(lambda: w.style.doc.get("theme") == "dark"), (w.win(wid)["frame"]["error"], texts(w.ck, "error"))
    assert not w.win(wid)["frame"]["error"] and not w.ck._held
    w.ck.cancel()
    typed.join(5)


def test_a_step_that_is_not_the_users_click_leaves_no_busy_error_in_the_window(world):  # noqa: F811
    from tmk.cockpit import Busy
    w = world(FakeBrain("b", []))
    w.ui.put_app("settings", settings_app(), "brain:claude")
    wid = w.desk.open("settings")

    def busy():
        raise Busy("a turn is waiting for a brain")
    w.desk._turns(w.desk._wins[wid], [busy])      # a clock's or an answer's step (not `own`)
    assert wait_for(lambda: any("busy" in n for n in w.desk.notes))      # said in the notes only
    assert not w.win(wid)["frame"]["error"]
