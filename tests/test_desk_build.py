"""The new desktop's build (desktop/build.sh) is made again whenever its overlay or its pin changes: the note it leaves (desktop/BUILT) holds the hash of what it was built from."""
import hashlib
from pathlib import Path

DESKTOP = Path(__file__).parent.parent / "desktop"


def source_hash():
    """The same as build.sh: sha256 of the `sha256sum` lines of the overlay, PIN and build.sh, in byte order of their paths."""
    paths = sorted(str(p.relative_to(DESKTOP)) for p in [DESKTOP / "PIN", DESKTOP / "build.sh", *(DESKTOP / "overlay").rglob("*")] if p.is_file())
    lines = "".join(f"{hashlib.sha256((DESKTOP / p).read_bytes()).hexdigest()}  {p}\n" for p in paths)
    return hashlib.sha256(lines.encode()).hexdigest()


def test_the_build_is_of_the_overlay_and_the_pin_there_are():
    assert (DESKTOP / "BUILT").read_text().strip() == source_hash(), "the overlay, PIN or build.sh changed: run desktop/build.sh and commit tmk/web/desk with it"


def test_the_pin_names_a_commit_and_its_tree():
    pin = dict(ln.split("=", 1) for ln in (DESKTOP / "PIN").read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert len(pin["commit"]) == 40 and len(pin["tree"]) == 40 and pin["url"].startswith("https://")
