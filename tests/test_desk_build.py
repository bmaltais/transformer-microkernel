"""The new desktop's build (desktop/build.sh) is made again whenever what it is made from changes: the note it leaves (desktop/BUILT) holds the hash of desktop/sources.py."""
import sys
from pathlib import Path

DESKTOP = Path(__file__).parent.parent / "desktop"
sys.path.insert(0, str(DESKTOP))
from sources import source_hash


def test_the_build_is_of_what_there_is():
    assert (DESKTOP / "BUILT").read_text().strip() == source_hash(), "the overlay, PIN, build.sh, style.css or the icons of desktop.js changed: run desktop/build.sh and commit tmk/web/desk with it"


def test_the_pin_names_a_commit_and_its_tree():
    pin = dict(ln.split("=", 1) for ln in (DESKTOP / "PIN").read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert len(pin["commit"]) == 40 and len(pin["tree"]) == 40 and pin["url"].startswith("https://")
