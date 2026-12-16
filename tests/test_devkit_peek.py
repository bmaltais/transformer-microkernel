"""packs/devkit/peek.c, the tool that tmk's brain grew to read the one-line definition of an app, compiles with `tc` in the real kernel (its behaviour was proved in the running desktop: see the workbench's improvements.md)."""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_tc import strip_echo

from tmk.shell import LiveShell

ROOT = Path(__file__).resolve().parents[1]


def test_peek_compiles_and_the_pack_names_it(tmp_path):
    with LiveShell(state_dir=str(tmp_path / "s")) as sh:
        with sh.vfs.unscoped():
            sh.vfs.write_file("/tmp/peek.c", (ROOT / "packs/devkit/peek.c").read_bytes())
        assert strip_echo(sh.run("tc /tmp/peek.c -n peek -o /tmp/peek.tas")["stdout"]) == ""
    assert 'name = "peek"' in (ROOT / "packs/devkit/pack.toml").read_text()
