"""The packs of tmk's own repo are in every world: built at a start by the host, built again when the repo changed a shipped tool (once, and not listed by `:undo`), never over a tool or
pack the person made, and the person's own build of a shipped tool replaces it with `:undo` bringing the shipped one back."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakePool, reply
from test_pack_use import pack as pack_file

from tmk import cockpit as CK
from tmk import packs as PK
from tmk.kernel import KERNEL_BIN
from tmk.runner import ENGINE
from tmk.security import Vault

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHIPPED = set(PK.shipped(ROOT).values())      # the packs of the repo: a new one is no reason to edit the tests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PEEK = ('char buf[4096];\nint peek(int argc, char **argv) { int fd, n; if (argc < 2) { puts("usage: peek FILE [TEXT]"); return 2; } '
        'fd = open(argv[1]); if (fd < 0) { puts("peek: no such file"); return 1; } '
        'while ((n = read(fd, buf, 4095)) > 0) { buf[n] = 0; print(buf); } close(fd); return 0; }')


def tagged(ck, name="peek"):
    return next(e for e in ck.runtime.tool_entries() if e["name"] == name)


def said(ck):
    return [e["text"] for e in ck.events() if e["type"] == "output"]


def ship(ck, monkeypatch):
    """What open_cockpit does at a start, for a cockpit that was opened with TMK_SHIP_PACKS=0 (the other tests: that start costs 2 s)."""
    monkeypatch.delenv("TMK_SHIP_PACKS", raising=False)
    ck.ship_packs()


def test_a_command_of_the_persons_own_keeps_its_name_and_so_does_their_pack_file(ck, tmp_path, monkeypatch):
    assert ck.runtime.build("peek", PEEK, "peek FILE TEXT", by="user")["ok"]
    ship(ck, monkeypatch)
    assert tagged(ck)["source"] == PEEK and not tagged(ck).get("pack") and "nl" in ck.runtime.tools()
    assert PK.offered(ck.runtime.state.path) == SHIPPED - {"devkit"}          # (devkit is offered again at the next start, when the name is free)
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


def test_a_failure_is_one_line_and_the_next_start_tries_again(ck, monkeypatch):
    monkeypatch.setattr(ck.runtime, "edit_tools", lambda *a, **k: {"ok": False, "stage": "tc", "error": "it did not compile", "post": None, "aborted": None})
    ship(ck, monkeypatch)
    assert said(ck)[-1] == f"{', '.join(sorted(SHIPPED))} ships with tmk but could not be built: it did not compile" and PK.offered(ck.runtime.state.path) == set()


def test_an_installed_tmk_with_no_packs_folder_ships_none(ck, tmp_path, monkeypatch):
    monkeypatch.setattr(CK, "REPO", str(tmp_path))
    ship(ck, monkeypatch)
    assert ck.runtime.tool_entries() == [] and said(ck) == []


# ---- the person's own build of a shipped tool replaces it ----------------------------------------------------------------------------
PEEK2 = PEEK.replace("no such file", "no such file here")


def rebuild(ck, source=PEEK2, usage="peek FILE [TEXT]"):
    ck.pool = FakePool([FakeBrain("b", [reply({"kind": "build", "name": "peek", "source": source, "usage": usage})])])
    return ck.submit("Rebuild the tool peek so that it prints the file when there is no text.")


def test_a_build_of_the_persons_replaces_the_shipped_tool_and_undo_brings_it_back(ck, monkeypatch):
    ship(ck, monkeypatch)
    shipped = tagged(ck)
    assert shipped["source"] != PEEK2 and rebuild(ck)["ok"]
    mine = tagged(ck)
    assert mine["source"] == PEEK2 and not {"pack", "shipped"} & set(mine) and mine["usage"] == "peek FILE [TEXT]"
    assert ck.submit(":pack list")["ok"] and "devkit: peek is your own version" in said(ck)[-1]
    assert ck.submit(":undo")["ok"]
    back = tagged(ck)
    assert back["pack"] == "devkit" and back["shipped"] and back["source"] == shipped["source"] and back["usage"] == "peek FILE TEXT"
