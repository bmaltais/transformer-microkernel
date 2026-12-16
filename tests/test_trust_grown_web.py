"""Web tags of grown commands and the Dock: `:trust /sys/cmd/NAME` builds a web-tagged command again with no tag (typed, one undoable change), a brain's edit of
a shipped panel app (the Dock) needs no entry of it in ui.tmk, and a pack of tmk's own repo is not web text while a pack from a file is."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_app_line import more
from test_cockpit import FakeBrain, FakeRouter, reply
from test_pack_use import pack as pack_file

from tmk import apps as A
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


# ---- the packs of tmk's own repo are in every world: built when a line first names a tool -----------------------------------------------
def test_a_fresh_world_has_peek_with_no_pack_add_and_the_turn_stays_clean(ck):
    assert "peek" not in ck.runtime.tools() and ck.runtime.tool_entries() == []
    assert ask(ck)["ok"]
    peek = tagged(ck)
    assert peek["pack"] == "devkit" and peek["shipped"] and not peek.get("web") and peek["usage"] == "peek FILE TEXT"
    assert ck.gate.read_trust(runs_peek(ck)) > Trust.WEB and ck._causes == []
    dock = ck.desktop.ui.apps()["dock"]
    assert not dock.web and FACE.replace("margin:0", "margin:0 ") in dock.definition["face"]
    assert [e["name"] for e in ck.runtime.tool_entries()] == ["peek"]       # only the pack that a line named
    assert ck.submit(":pack list")["ok"] and "devkit: ships with tmk, built here: peek" in [e["text"] for e in ck.events() if e["type"] == "output"][-1]


def test_a_line_the_person_types_builds_the_shipped_tool_too_and_pack_remove_takes_it_away(ck):
    assert ck.submit("peek /sys/ui/dock/definition shelf")["ok"]
    assert "peek" in ck.runtime.tools() and tagged(ck)["shipped"] and "shelf" in [e["text"] for e in ck.events() if e["type"] == "output"][-1]
    assert ck.submit(":pack remove devkit")["ok"] and "peek" not in ck.runtime.tools()
    assert ck.submit(":pack add devkit")["ok"] and "peek" in ck.runtime.tools() and not tagged(ck).get("web")        # no file, no first showing: the repo's own


def test_a_command_of_the_persons_own_keeps_its_name_and_so_does_their_pack_file(ck, tmp_path):
    assert ck.runtime.build("peek", PEEK, "peek FILE TEXT", by="user")["ok"]
    ask(ck)
    assert tagged(ck)["source"] == PEEK and not tagged(ck).get("pack")
    assert ck.submit(":rm-cmd peek")["ok"]
    PK.import_pack(pack_file(tmp_path, name="devkit", tools=(("peek", 'int peek() { puts("mine"); return 0; }'),)), ck.runtime.state.path)
    ask(ck)
    assert "peek" not in ck.runtime.tools()          # their pack of that name is theirs to :pack add (shown first, web)


def test_no_build_is_made_where_the_policy_forbids_building(ck):
    ck.gate.policy = P.STRICT
    assert not ck.gate.policy.build
    ask(ck)
    assert "peek" not in ck.runtime.tools()
