"""What the desktop build is made from and what it made, as two hashes: desktop/BUILT holds them (build.sh writes it, tests/test_desk_build.py compares it), so a build that was
forgotten is seen, and so is a built file that was edited by hand.
`source`: this folder's overlay, PIN and build.sh, and what the bundler reads from tmk/web: style.css (blocks.js is loaded by the page when it runs).
`output`: every file of tmk/web/desk, by name and bytes."""
import hashlib
from pathlib import Path

DESKTOP = Path(__file__).parent
WEB = DESKTOP.parent / "tmk" / "web"


def output_hash(folder: Path = WEB / "desk") -> str:
    h = hashlib.sha256()
    for p in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(str(p.relative_to(folder)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def source_hash() -> str:
    paths = sorted(str(p.relative_to(DESKTOP)) for p in [DESKTOP / "PIN", DESKTOP / "build.sh", *(DESKTOP / "overlay").rglob("*")] if p.is_file())
    h = hashlib.sha256()
    for p in paths:
        h.update(p.encode() + b"\0" + (DESKTOP / p).read_bytes())
    h.update(b"style.css\0" + (WEB / "style.css").read_bytes())
    return h.hexdigest()


def note() -> str:
    return f"source {source_hash()}\noutput {output_hash()}\n"


if __name__ == "__main__":
    print(note(), end="")
