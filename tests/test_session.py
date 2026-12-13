"""Cross-session persistence: restart + weight upgrade."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.evolve import EvolvingShell, make_proposer  # noqa: E402
from tmk.kernel import KERNEL_BIN  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.session import READ_ONLY, SessionStore, changes_state, sha256  # noqa: E402
from tmk.shell import strip_echo  # noqa: E402

from test_evolve import live_copy  # noqa: E402
from tmk.shell import missing_commands  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")


def test_only_the_kernels_own_read_only_commands_are_read_only():
    """`rev` and `uniq` are not kernel commands: a grown tool of that name may write files, so a line that runs one is a change (and is not
    taken for a harmless line by the evolver's live check)."""
    from tmk.kernel import BASE_HELP, builtin_names
    assert set(READ_ONLY) - {""} <= set(BASE_HELP) | set(builtin_names())
    assert changes_state("rev f") and changes_state("cat f | uniq") and not changes_state("rev f", missing=("rev",))


def test_changes_state():
    assert changes_state("mkdir /a") and changes_state("cd /a") and changes_state("echo x > f")
    assert changes_state("cat f | wc > g") and changes_state("nosuch")
    assert not changes_state("cat f | wc") and not changes_state("ls; pwd") and not changes_state("echo hi")


def test_replay_fidelity_and_not_found_detection(tmp_path):
    # compound line with an unknown command keeps its state-changing segment
    assert changes_state("mkdir /a; foo", missing=("foo",))
    assert not changes_state("foo", missing=("foo",)) and changes_state("foo > x", missing=("foo",))
    # structured detection: file contents that say "command not found" are not a missing command
    out = "$ grep 'command not found' x\nfoo: command not found\n\x1e$ bar\n\x15bar: command not found\n\x1e"
    assert missing_commands(out) == ["bar"]
    # corrupt session.json -> warning + fresh session, not a crash
    d = tmp_path / "s"
    d.mkdir()
    (d / "session.json").write_text("{ truncated")
    st = SessionStore(str(d))
    assert st.warning and st.replay == [] and list(d.glob("session.json.corrupt-*"))
    st.record("mkdir /z")
    st.save()
    assert json.load(open(d / "session.json"))["replay"] == ["mkdir /z"]


@pytest.mark.slow
def test_persist_across_restart_and_weight_upgrade(tmp_path, monkeypatch):
    live = live_copy(tmp_path, monkeypatch)
    sdir = str(tmp_path / "sess")
    log = str(tmp_path / "evo.jsonl")
    sh = EvolvingShell(live, make_proposer("mock"), log, session=SessionStore(sdir), cooldown=0)
    for ln in ["mkdir /home/s", "cd /home/s", "echo kept across sessions > notes", "ls", "echo b >> notes"]:
        sh.run(ln)
    sh.close()
    data = json.load(open(os.path.join(sdir, "session.json")))
    assert data["history"] == ["mkdir /home/s", "cd /home/s", "echo kept across sessions > notes", "ls", "echo b >> notes"]
    assert data["replay"] == ["mkdir /home/s", "cd /home/s", "echo kept across sessions > notes", "echo b >> notes"]
    assert data["ramfs"]["cwd"] == "/home/s" and "s/" in data["ramfs"]["/home"]
    w0 = data["weights_sha256"]

    # 1) fresh shell restart: same weights, state rehydrated
    sh = EvolvingShell(live, make_proposer("mock"), log, session=SessionStore(sdir), cooldown=0)
    assert sh.restored["lines"] == 4
    assert strip_echo(sh.run("pwd")["stdout"]) == "/home/s\n"
    assert strip_echo(sh.run("cat notes")["stdout"]) == "kept across sessions\nb\n"
    # 2) weight upgrade inside the session (grow rev -> new weights -> hot-swap)
    st = sh.run("rev notes")
    assert st.get("rerun") and strip_echo(st["stdout"]) == "snoisses ssorca tpek\nb\n"
    assert live.generation == 1
    assert strip_echo(sh.run("pwd")["stdout"]) == "/home/s\n"
    sh.run("touch after_upgrade")
    sh.close()
    data = json.load(open(os.path.join(sdir, "session.json")))
    assert data["weights_sha256"] != w0 and data["weights_sha256"] == sha256(live.path("bin"))
    assert data["generation"] == 1 and "rev" in data["ledger"]

    # 3) restart on the upgraded weights: portable snapshot rehydrates cleanly
    sh = EvolvingShell(live, make_proposer("mock"), log, session=SessionStore(sdir), cooldown=0)
    assert strip_echo(sh.run("pwd")["stdout"]) == "/home/s\n"
    assert strip_echo(sh.run("ls")["stdout"]) == "notes\nafter_upgrade\n"
    assert strip_echo(sh.run("rev notes")["stdout"]) == "snoisses ssorca tpek\nb\n"
    assert sh.ledger.snapshot()["rev"]["times_used"] >= 2  # ledger persisted too
    hist = json.load(open(os.path.join(sdir, "session.json")))["history"]
    assert hist[:5] == ["mkdir /home/s", "cd /home/s", "echo kept across sessions > notes", "ls", "echo b >> notes"]
    sh.close()
