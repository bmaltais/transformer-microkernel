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
ACTIONS_MAX = 64      # distinct things that are fired at most


def _actions(frame, defn):
    """Every way a user can act on this frame, one per distinct (handler, arguments): each button, the first row of a table (with each callback it has:
    on_row, on_select, on_open, told apart by the call as the definition wrote it, `with` included), the first parent of a tree (toggle, click) and its first leaf (click),
    each form, each key; then the last row of each table, which has values of its own (a handler that fails on another row than the first is not one the first shows).
    256 buttons that call the same thing prove no more than one, and at most ACTIONS_MAX are tried."""
    acts, seen = [], set()

    def add(act, call, tag=""):      # `tag`: what else tells two acts with the same call apart (the call reads the item or the row)
        key = json.dumps([call, tag], sort_keys=True, default=str)
        if key not in seen and len(acts) < ACTIONS_MAX:
            seen.add(key)
            acts.append(act)

    def rows(b, n, tag=""):
        for k in ("on_row", "on_select", "on_open"):
            if b.get(k):
                add({"block": b["id"], "item": n, **({"act": "open"} if k == "on_open" else {})}, defn["view"][b["id"]][k], tag)
    for b in frame["blocks"]:
        if b["type"] == "buttons":
            for n, item in enumerate(b["items"]):
                add({"block": b["id"], "item": n}, item.get("on_click"))
        elif b["type"] == "table" and b["rows"]:
            rows(b, 0)
        elif b["type"] == "tree":
            for end, act in (("parent", "toggle"), ("parent", "click"), ("leaf", "click")):
                n = next((n for n, it in enumerate(b["items"]) if ("expanded" in it) == (end == "parent")), None)
                if n is not None and b.get("on_" + act):
                    add({"block": b["id"], "item": n, "act": act}, defn["view"][b["id"]]["on_" + act], f"{end} {act}")
        elif b["type"] in ("form", "button"):
            add({"block": b["id"]}, b.get("submit") or b.get("on_click"))
    for k, call in defn.get("keys", {}).items():
        add({"key": k}, ["key", *call])
    for b in frame["blocks"]:
        if b["type"] == "table" and len(b["rows"]) > 1:
            rows(b, len(b["rows"]) - 1, "last")
    return acts


def fingerprints(defn) -> dict:
    """{"sample": [...], "none": [...]}: the sha256 of the frame (its rev left out) when the app opens, then after each thing a user can click or press, with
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
        for act in _actions(first.frame(), defn):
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
