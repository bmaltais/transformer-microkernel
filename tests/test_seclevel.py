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
    assert S.ORDER == ("open", "low", "moderate", "tight") and S.DEFAULT == "moderate"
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
def test_no_file_is_moderate_and_a_change_is_kept_with_an_undo(layer, tmp_path):
    assert layer.level == "moderate" and not layer.note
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
