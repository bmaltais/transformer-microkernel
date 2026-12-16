"""Security levels (open, low, moderate, tight): the table in tmk/security.py, the layer level.tmk, and every route that changes the level.
The cockpit tests use the fakes of tests/test_desktop.py (a World: fake runtime, real gate, labels and layers)."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tmk import seclevel as SL
from tmk import security as S
from tmk import userfs as U
from tmk.security import Trust

H = bytes(range(32))


@pytest.fixture
def layer(tmp_path):
    return SL.LevelLayer(U.StateDir(str(tmp_path / "s")), H)


# ---- the table -----------------------------------------------------------------------------------------------------------------------
def test_the_four_levels_run_from_open_to_tight_and_moderate_is_today():
    assert S.ORDER == ("open", "low", "moderate", "tight") and S.DEFAULT == "low" and S.BARE == "moderate"
    assert [S.LEVELS[n].floor for n in S.ORDER] == [Trust.KEYBOARD, Trust.MODEL, Trust.WEB, Trust.WEB]
    today = S.LEVELS["moderate"]
    assert today.needs == S.NEEDS and today.own_rules and today.web_limits and today.scope is None and not today.ask_hosts


def test_lift_never_lowers_a_trust_and_the_floor_raises_it():
    low, openl = S.LEVELS["low"], S.LEVELS["open"]
    assert S.lift(Trust.WEB, low) == Trust.MODEL and S.lift(Trust.LOCAL, low) == Trust.LOCAL and S.lift(Trust.WEB, openl) == Trust.KEYBOARD
    assert S.lift(Trust.WEB, S.LEVELS["moderate"]) == Trust.WEB


def test_allowed_reads_the_needs_of_a_level_and_tight_asks_more_of_a_brain():
    assert S.allowed("files", Trust.MODEL) and S.allowed("files", Trust.MODEL, S.LEVELS["moderate"].needs)
    assert not S.allowed("files", Trust.MODEL, S.LEVELS["tight"].needs) and S.allowed("files", Trust.LOCAL, S.LEVELS["tight"].needs)
    assert S.allowed("read", Trust.WEB, S.LEVELS["tight"].needs)


def test_security_tmk_tells_the_levels():
    assert json.loads(S.body())["levels"].keys() == set(S.ORDER)


# ---- the layer -----------------------------------------------------------------------------------------------------------------------
def test_no_file_is_the_default_and_a_change_is_kept_with_an_undo(layer, tmp_path):
    assert layer.level == "low" and not layer.note
    layer.set("open", "user")
    assert layer.level == "open" and SL.LevelLayer(U.StateDir(str(tmp_path / "s")), H).level == "open"
    layer.set("tight", "user")
    assert layer.undo("user").startswith("undid") and layer.level == "open"


def test_a_word_that_is_no_level_is_refused_and_the_file_is_as_it_was(layer):
    layer.set("low", "user")
    with pytest.raises(SL.LevelLayer.Error):
        layer.set("loose", "user")
    assert layer.level == "low"


def test_a_damaged_file_is_tight_with_a_note_and_stays_tight(tmp_path):
    state = U.StateDir(str(tmp_path / "s"))
    SL.LevelLayer(state, H).set("open", "user")
    path = os.path.join(state.path, SL.NAME)
    with open(path, "wb") as f:
        f.write(b"not a layer at all")
    got = SL.LevelLayer(state, H)
    assert got.level == "tight" and "tight" in got.note
    assert SL.LevelLayer(state, H).level == "tight"      # (it was written: the next start does not read moderate)


# ---- the gate reads the level ---------------------------------------------------------------------------------------------------------
from tmk import policy as P
from tmk.actions import Action
from tmk.gate import Gate

RM = Action("run", {"cmd": "rm a.txt"})
ECHO = Action("run", {"cmd": "echo x > /etc/foo"})
TAS = Action("run", {"cmd": "tas /x.tas"})
BUILD = Action("build", {"name": "x", "source": "int x() {}"})
KEYURL = Action("fetch", {"url": "https://a.example/?k=" + "gh" + "p_" + ("aZ3" * 12)[:36]})
REMEMBER = Action("remember", {"text": "I like tea"})
APP = Action("app", {"name": "a", "def": {"title": "A", "view": [{"type": "text", "text": "x"}]}})


def gate_at(level, policy=P.DEV):
    g = Gate(policy)
    g.lv = S.LEVELS[level]
    return g


def kinds(g, trust, *actions):
    return [g.judge(a, trust, "/", (), ()).kind for a in actions]


def test_a_bare_gate_is_moderate_the_rules_as_written_and_a_web_author_is_held_there():
    g = Gate()
    assert g.lv is S.LEVELS["moderate"] and kinds(g, Trust.WEB, RM, BUILD, APP) == ["hold"] * 3


def test_at_open_nothing_is_held_for_a_web_author_and_a_brain_may_splice_and_remember_and_put_a_key_in_a_url():
    g = gate_at("open")
    assert kinds(g, Trust.WEB, RM, ECHO, BUILD, APP, TAS, REMEMBER, KEYURL) == ["ok"] * 7


def test_at_low_web_text_may_write_and_build_but_memory_keys_and_the_splice_stay_guarded():
    g = gate_at("low")
    assert kinds(g, Trust.WEB, RM, BUILD, APP) == ["ok"] * 3
    assert kinds(g, Trust.WEB, TAS, REMEMBER, KEYURL) == ["deny"] * 3      # (a brain may not splice; a fact and a key from a web turn are refused)
    assert kinds(g, Trust.MODEL, TAS) == ["deny"]


def test_at_tight_a_brains_writes_builds_and_apps_are_held_and_its_files_stay_in_four_folders():
    g = gate_at("tight")
    rm_tmp = Action("run", {"cmd": "rm /tmp/a.txt"})
    assert kinds(g, Trust.MODEL, rm_tmp, BUILD, APP) == ["hold"] * 3 and kinds(g, Trust.KEYBOARD, rm_tmp, BUILD, APP) == ["ok"] * 3
    assert kinds(g, Trust.MODEL, RM) == ["deny"]      # (outside the four folders)
    assert kinds(g, Trust.LOCAL, Action("run", {"cmd": "echo x > /tmp/a"})) == ["ok"] and kinds(g, Trust.LOCAL, ECHO) == ["deny"]
    assert g.judge(ECHO, Trust.KEYBOARD, "/", (), ()).kind == "ok"      # (a typed line is not bound by scopes)


def test_the_policys_build_switch_and_network_stay_at_every_level_and_only_open_lifts_its_file_scopes():
    for level in S.ORDER:
        g = gate_at(level, P.STRICT)
        assert g.judge(BUILD, Trust.KEYBOARD, "/", (), ()).kind in ("ok", "deny")
        assert g.judge(Action("run", {"cmd": "tas /x.tas"}), Trust.KEYBOARD, "/", (), ()).kind == "deny", level      # (strict: no building at all)
        assert g.judge(Action("fetch", {"url": "https://a.example/"}), Trust.KEYBOARD, "/", (), ()).kind == "deny", level      # (strict: only --net-allow hosts)
    echo = Action("run", {"cmd": "echo x > /etc/foo"})
    assert gate_at("moderate", P.STRICT).judge(echo, Trust.MODEL, "/", (), ()).kind == "deny" and gate_at("open", P.STRICT).judge(echo, Trust.MODEL, "/", (), ()).kind == "ok"


# ---- the cockpit: every route --------------------------------------------------------------------------------------------------------
from test_desktop import World

from tmk import osfiles


@pytest.fixture
def world(tmp_path):
    made = []

    def make(*brains, level=None):
        w = World(tmp_path, brains)
        w.ck.levels = SL.LevelLayer(w.state, H)
        w.ck._os_folders = osfiles.folders(w.desk, None, w.ck.level_files())
        if level:
            w.ck.levels.set(level, "user")
        w.ck._refresh_level()
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def out(ck):
    return [e["text"] for e in ck.events() if e["type"] in ("output", "status", "error")]


def test_a_typed_line_changes_the_level_from_the_next_line_and_undo_puts_it_back(world):
    w = world()
    ck = w.ck
    ck.submit(":security open")
    assert ck.levels.level == "open" and any("low -> open" in t for t in out(ck)) and ck.telemetry()["level"] == "low"      # (a lowering reaches the gate from the next line)
    ck.submit(":security")
    assert ck.telemetry()["level"] == "open" and any(t.startswith("security level: open") for t in out(ck))
    ck.levels.undo("user")      # (`:undo` of a real runtime goes through the same history rows: a LiveLayer)
    ck.submit(":security")
    assert ck.levels.level == "low" and ck.telemetry()["level"] == "low"
    ck.submit(":security off")
    ck.submit(":security tight")
    assert ck.levels.level == "tight" and ck.gate.lv.name == "tight"      # (a raise is at once)
    ck.submit(":security loose")
    assert ck.levels.level == "tight" and any("level is one of" in t for t in out(ck))


def test_the_file_route_reads_writes_and_rm_is_the_default(world):
    w = world(level="low")
    ck = w.ck
    assert ck._level_file({"level": "tight"}, "user", False) is None and ck.levels.level == "tight"
    ck._refresh_level()
    ck._hand, ck._turn_thread = True, __import__("threading").get_ident()
    ck._level_file({"level": None}, "user", False)      # rm: the default (a lowering by a hand on a clean turn)
    assert ck.levels.level == "low"
    with pytest.raises(ValueError, match="has the file level"):
        ck._level_file({"x": "open"}, "user", False)


def test_a_marker_and_the_fact_and_the_prompt_line_tell_the_level(world):
    w = world(level="open")
    ck = w.ck
    assert ck.telemetry()["level"] == "open"
    assert json.loads(ck.facts.text("security")[0])["level"] == "open"
    prompt, _, _ = ck._compose("hi", (), (), "", None, [], [], [], Trust.KEYBOARD, frozenset())
    assert "Security level: open." in prompt
    ck.levels.set("moderate", "user")
    ck._refresh_level()
    assert "Security level: moderate" not in ck._compose("hi", (), (), "", None, [], [], [], Trust.KEYBOARD, frozenset())[0]
