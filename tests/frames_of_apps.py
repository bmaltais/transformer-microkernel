"""The frames of every app that ships (examples/apps, packs/apps) as short fingerprints, for the test that holds them to what main drew
(tests/test_appspec.py reads tests/fixtures/app_frames.json). `python tests/frames_of_apps.py > tests/fixtures/app_frames.json` writes the file: run it
only on a tree whose frames are right (main's, before a change to how a view is drawn)."""
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import apps
from tmk import policy as P
from tmk.appspec import load, ran

ROOT = Path(__file__).resolve().parent.parent


def fingerprints(defn) -> dict:
    """{"sample": [...], "none": [...]}: the sha256 of the frame (its rev left out) when the app opens, then after each thing the trial would do, with
    sample data and with every binding None."""
    out = {}
    for label, data in (("sample", {n: apps.SOURCES[s] for n, s in apps.bindings(defn).items()}), ("none", {n: None for n in apps.bindings(defn)})):
        def fresh(data=data):
            inst = apps.Instance("t", defn, clock=lambda: 1_700_000_000.0, checked=True)
            inst.start(data)
            inst.opened()
            return inst

        def print_of(inst):
            frame = inst.frame()
            frame.pop("rev")
            return hashlib.sha256(json.dumps(frame, sort_keys=True).encode()).hexdigest()[:16]
        first = fresh()
        prints = [print_of(first)]
        for act in apps._actions(first.frame(), defn):
            inst = fresh()
            ran(inst, inst.event(inst.frame()["rev"], **act))      # (a visible line is not run here: the steps behind it go on as if it had)
            prints.append(print_of(inst))
        out[label] = prints
    return out


def every_app() -> dict:
    found = {f"examples/{p.name}": load(p, P.DEV).definition for p in sorted((ROOT / "examples" / "apps").iterdir()) if p.is_dir()}
    found.update({f"packs/{n}": d for n, d in apps.bundled().items()})
    return found


if __name__ == "__main__":
    print(json.dumps({name: fingerprints(d) for name, d in every_app().items()}, indent=1, sort_keys=True))
