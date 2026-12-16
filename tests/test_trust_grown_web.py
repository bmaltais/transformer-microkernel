"""Web tags of grown commands and the Dock: `:trust /sys/cmd/NAME` builds a web-tagged command again with no tag (typed, one undoable change), a brain's edit of
a shipped panel app (the Dock) needs no entry of it in ui.tmk, and a pack of tmk's own repo is not web text while a pack from a file is."""
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_app_line import more
from test_cockpit import FakeBrain, FakeRouter, reply
from test_pack_use import pack as pack_file

from tmk import apps as A
from tmk import cockpit as CK
from tmk import packs as PK
from tmk import policy as P
from tmk import security
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.security import Trust, Vault

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PEEK = ('char buf[4096];\nint peek(int argc, char **argv) { int fd, n; if (argc < 2) { puts("usage: peek FILE [TEXT]"); return 2; } '
        'fd = open(argv[1]); if (fd < 0) { puts("peek: no such file"); return 1; } '
        'while ((n = read(fd, buf, 4095)) > 0) { buf[n] = 0; print(buf); } close(fd); return 0; }')
FACE = A.bundled()["dock"]["face"][:40]
EDIT = {"kind": "app", "name": "dock", "set": {"face": [[FACE, FACE.replace("margin:0", "margin:0 ")]]}}


def tagged(ck, name="peek"):
    return next(e for e in ck.runtime.tool_entries() if e["name"] == name)


def web_peek(ck):
    ck.gate.lv = security.LEVELS[security.DEFAULT]
    assert ck.runtime.build("peek", PEEK, "peek FILE TEXT", by="user", tag={"web": True})["ok"]


def runs_peek(ck):
    return P.line_effects("peek /x", "/", ck.runtime.tools())


def ask(ck):
    ck.router = FakeRouter([FakeBrain("b", [more({"kind": "run", "cmd": "peek /sys/ui/dock/definition x"}), reply(EDIT)])])
    return ck.submit("Edit the Dock face in /sys/ui/dock/definition: make the shelf lighter, change nothing else.")


def test_what_a_tool_web_text_shaped_prints_is_web_text(ck):
    web_peek(ck)
    ask(ck)
    assert ck.desktop.ui.apps()["dock"].web
    assert ck.gate.read_trust(runs_peek(ck)) == Trust.WEB and ":trust /sys/cmd/peek" in ck.gate.read_cause(runs_peek(ck))


def test_the_persons_trust_of_a_grown_command_drops_its_web_tag(ck):
    web_peek(ck)
    assert ck.submit(":trust /sys/cmd/peek")["ok"]
    assert not tagged(ck).get("web") and tagged(ck)["source"] == PEEK and tagged(ck)["usage"] == "peek FILE TEXT"
    ask(ck)
    dock = ck.desktop.ui.apps()["dock"]
    assert not dock.web and ck._causes == [] and ck.desktop.is_panel("dock")
    assert FACE.replace("margin:0", "margin:0 ") in dock.definition["face"]


def test_trust_of_the_commands_folder_and_of_root_and_the_undo_of_it(ck):
    web_peek(ck)
    assert ck.runtime.build("other", 'int other() { puts("x"); return 0; }', "other", by="user", tag={"web": True, "extra": 1})["ok"]
    assert ck.submit(":trust /sys/cmd")["ok"]
    assert not any(e.get("web") for e in ck.runtime.tool_entries()) and tagged(ck, "other")["extra"] == 1
    assert ck.submit(":undo")["ok"]       # one change: both are web again
    assert tagged(ck).get("web") and tagged(ck, "other").get("web")
    assert ck.submit(":trust /")["ok"] and not any(e.get("web") for e in ck.runtime.tool_entries())


def test_trust_says_so_when_a_command_has_nothing_to_drop(ck):
    assert ck.runtime.build("clean", 'int clean() { return 0; }', "clean", by="user")["ok"]
    ck.submit(":trust /sys/cmd/clean")
    assert "no label" in [e["text"] for e in ck.events() if e["type"] == "output"][-1]


def test_a_brain_cannot_trust_a_command(ck):
    web_peek(ck)
    ck.router = FakeRouter([FakeBrain("b", [reply({"kind": "run", "cmd": ":trust /sys/cmd/peek"}, say="x")])])
    ck.submit("trust it")
    assert tagged(ck).get("web")


def test_a_clean_world_edits_the_shipped_dock_with_no_entry_of_it(ck):
    assert "dock" not in ck.desktop.ui.apps()
    ck.router = FakeRouter([FakeBrain("b", [reply(EDIT)])])
    assert ck.submit("Edit the Dock face: make the shelf lighter, change nothing else.")["ok"]
    dock = ck.desktop.ui.apps()["dock"]
    assert not dock.web and ck._causes == [] and ck.desktop.is_panel("dock")


def add_pack(ck, f):
    assert ck.submit(f":pack add {f}")["ok"]       # shown
    return ck.submit(f":pack add {os.path.basename(f)[:-4]}")


def test_a_pack_of_tmks_own_repo_is_not_web_and_one_from_a_file_is(ck, tmp_path):
    ck.gate.lv = security.LEVELS[security.DEFAULT]
    out = tmp_path / "devkit.tmk"
    PK.export_pack(os.path.join(ROOT, "packs", "devkit"), out, Vault(env={}))
    assert add_pack(ck, str(out))["ok"]
    peek = tagged(ck)
    assert peek["pack"] == "devkit" and peek["shipped"] and not peek.get("web")
    assert ck.gate.read_trust(runs_peek(ck)) > Trust.WEB and ck.gate.read_cause(runs_peek(ck)) == ""
    assert ck.submit(":pack list")["ok"] and ck.submit(":pack remove devkit")["ok"] and "peek" not in ck.runtime.tools()
    # a pack of the same name that is not the repo's (its tool differs), and any other pack, stays web
    f = pack_file(tmp_path, name="devkit", tools=(("peek", 'int peek() { puts("mine"); return 0; }'),))
    assert add_pack(ck, f)["ok"]
    assert tagged(ck).get("web") and not tagged(ck).get("shipped") and ck.gate.read_trust(P.line_effects("peek", "/", ck.runtime.tools())) == Trust.WEB


# ---- the packs of tmk's own repo are in every world: built when it starts, by the host --------------------------------------------------
def said(ck):
    return [e["text"] for e in ck.events() if e["type"] == "output"]


def ship(ck, monkeypatch):
    """What open_cockpit does at a start, for a cockpit that was opened with TMK_SHIP_PACKS=0 (the other tests: that start costs 2 s)."""
    monkeypatch.delenv("TMK_SHIP_PACKS", raising=False)
    ck.ship_packs()


def reopen(ck, request):
    """The same state dir, closed and opened again as a restart does it."""
    state = ck.runtime.state.path
    ck.close()
    new = CK.open_cockpit(types.SimpleNamespace(state_dir=state, brains=os.path.join(os.path.dirname(state), "brains.toml"), net=False, net_allow=[]))
    request.addfinalizer(new.close)
    return new


@pytest.mark.ships
def test_a_fresh_world_has_peek_before_any_line_names_it_and_undo_does_not_list_it(ck):
    assert {"peek", "nl", "rev"} <= set(ck.runtime.tools()) and ck.runtime.history.changes() == []
    peek = tagged(ck)
    assert peek["pack"] == "devkit" and peek["shipped"] and not peek.get("web") and peek["usage"] == "peek FILE TEXT"
    assert ask(ck)["ok"] and ck.gate.read_trust(runs_peek(ck)) > Trust.WEB and ck._causes == []        # the turn that uses it stays clean (before any text a pack said)
    dock = ck.desktop.ui.apps()["dock"]
    assert not dock.web and FACE.replace("margin:0", "margin:0 ") in dock.definition["face"]
    assert ck.submit("cat /sys/cmd/peek")["ok"] and "int peek(" in said(ck)[-1]
    assert "peek" in ck._system().partition("Grown here: ")[2].partition(".")[0]          # (the core prompt tells a brain)
    assert ck.submit(":pack list")["ok"] and "devkit: ships with tmk, built here: peek" in said(ck)[-1]
    assert [c for c in ck.runtime.history.changes() if not c["layer"]] == []        # (no change of the tools: `:undo` has nothing of the host's to take back)
    ck.submit(":undo")      # (the Dock edit, the newest change)
    assert {"peek", "nl", "rev"} <= set(ck.runtime.tools())


@pytest.mark.ships
def test_a_pack_the_person_removed_stays_removed_across_restarts(ck, request):
    assert ck.submit(":pack remove devkit")["ok"] and "peek" not in ck.runtime.tools()
    again = reopen(ck, request)
    assert "peek" not in again.runtime.tools() and {"nl", "rev"} <= set(again.runtime.tools())        # (textkit was not removed)
    assert again.submit(":pack add devkit")["ok"] and "peek" in again.runtime.tools() and not tagged(again).get("web")        # no file, no first showing: the repo's own


def test_a_command_of_the_persons_own_keeps_its_name_and_so_does_their_pack_file(ck, tmp_path, monkeypatch):
    assert ck.runtime.build("peek", PEEK, "peek FILE TEXT", by="user")["ok"]
    ship(ck, monkeypatch)
    assert tagged(ck)["source"] == PEEK and not tagged(ck).get("pack") and "nl" in ck.runtime.tools()
    assert PK.offered(ck.runtime.state.path) == {"filekit", "textkit"}          # (devkit is offered again at the next start, when the name is free)
    assert ck.submit(":rm-cmd peek")["ok"]
    PK.import_pack(pack_file(tmp_path, name="devkit", tools=(("peek", 'int peek() { puts("mine"); return 0; }'),)), ck.runtime.state.path)
    ship(ck, monkeypatch)
    assert "peek" not in ck.runtime.tools()          # their pack of that name is theirs to :pack add (shown first, web)


def test_a_shipped_tool_the_repo_has_changed_is_built_again_at_a_start_and_only_once(ck, monkeypatch):
    old = PEEK.replace("peek: no such file", "peek: gone")
    assert ck.runtime.build("peek", old, "peek FILE", by="host", tag={"pack": "devkit", "shipped": True})["ok"]
    PK.offer(ck.runtime.state.path, ["devkit", "textkit"])
    before = len(ck.runtime.history.changes())
    ship(ck, monkeypatch)
    repo = PK.pack_from_dir(os.path.join(ROOT, "packs", "devkit"), Vault(env={})).tools[0]
    assert tagged(ck)["source"] == repo.source and tagged(ck)["usage"] == repo.usage and tagged(ck)["shipped"] and said(ck) == ["devkit upgraded: peek"]
    assert len(ck.runtime.history.changes()) == before        # (`:undo` does not list it)
    ship(ck, monkeypatch)
    assert said(ck) == ["devkit upgraded: peek"]        # (the same source: nothing to do)


def test_an_upgrade_leaves_the_persons_own_tool_and_a_pack_they_removed(ck, monkeypatch):
    assert ck.runtime.build("peek", PEEK, "peek FILE TEXT", by="user")["ok"]
    PK.offer(ck.runtime.state.path, ["devkit", "textkit"])
    ship(ck, monkeypatch)
    assert tagged(ck)["source"] == PEEK and not tagged(ck).get("pack") and "nl" not in ck.runtime.tools() and said(ck) == []        # (their own peek; textkit was removed)


def test_no_build_is_made_where_the_policy_forbids_building(ck, monkeypatch):
    ck.gate.policy = P.STRICT
    assert not ck.gate.policy.build
    ship(ck, monkeypatch)
    assert ck.runtime.tool_entries() == [] and PK.offered(ck.runtime.state.path) == set()


def test_a_failure_is_one_line_and_the_next_start_tries_again(ck, monkeypatch):
    monkeypatch.setattr(ck.runtime, "edit_tools", lambda *a, **k: {"ok": False, "stage": "tc", "error": "it did not compile", "post": None, "aborted": None})
    ship(ck, monkeypatch)
    assert said(ck)[-1] == "devkit, filekit, textkit ships with tmk but could not be built: it did not compile" and PK.offered(ck.runtime.state.path) == set()


def test_an_installed_tmk_with_no_packs_folder_ships_none(ck, tmp_path, monkeypatch):
    monkeypatch.setattr(CK, "REPO", str(tmp_path))
    ship(ck, monkeypatch)
    assert ck.runtime.tool_entries() == [] and said(ck) == []


# ---- the person's own build of a shipped tool replaces it ----------------------------------------------------------------------------
PEEK2 = PEEK.replace("no such file", "no such file here")


def rebuild(ck, source=PEEK2, usage="peek FILE [TEXT]"):
    ck.router = FakeRouter([FakeBrain("b", [reply({"kind": "build", "name": "peek", "source": source, "usage": usage})])])
    return ck.submit("Rebuild the tool peek so that it prints the file when there is no text.")


def test_a_build_of_the_persons_replaces_the_shipped_tool_and_undo_brings_it_back(ck, monkeypatch):
    ship(ck, monkeypatch)
    shipped = tagged(ck)
    assert shipped["source"] != PEEK2 and rebuild(ck)["ok"]
    mine = tagged(ck)
    assert mine["source"] == PEEK2 and not {"pack", "shipped", "web"} & set(mine) and mine["usage"] == "peek FILE [TEXT]"
    assert ck.submit(":pack list")["ok"] and "devkit: peek is your own version" in said(ck)[-1]
    assert ck.submit(":undo")["ok"]
    back = tagged(ck)
    assert back["pack"] == "devkit" and back["shipped"] and back["source"] == shipped["source"] and back["usage"] == "peek FILE TEXT"


def test_an_outside_packs_tool_still_cannot_be_replaced(ck, tmp_path, monkeypatch):
    ck.gate.lv = security.LEVELS[security.DEFAULT]
    assert add_pack(ck, pack_file(tmp_path, name="words", tools=(("roll", 'int roll() { puts("ROLLED"); return 0; }'),)))["ok"]
    brain = FakeBrain("b", [reply({"kind": "build", "name": "roll", "source": 'int roll() { puts("MINE"); return 0; }', "usage": "roll"}), reply(say="no")])
    ck.router = FakeRouter([brain])
    ck.submit("Rebuild the tool roll to print MINE.")
    assert tagged(ck, "roll")["pack"] == "words" and tagged(ck, "roll").get("web") and "MINE" not in tagged(ck, "roll")["source"]
    assert "can be removed, not replaced" in str(brain.calls[-1])
