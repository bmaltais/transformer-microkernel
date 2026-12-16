"""The two engines of an app (tmk/apps.py): the Python `Instance` is the reference, `KernelInstance` runs the same events in the lane (the `app` builtin). Each app is driven
through the same events on both, in lock step: opened, ticked, sized, every button, row, form and key its frames offer, every handler with a few sample values, every
timer, every quiet read and request answered (or failed), every visible line run (or failed), two rounds in a row so a state that one round made is the next round's. After each
event the state, the effects, the frame (blocks and title) and whether an error shows are equal; numbers are equal after `round(x, 9)` (the kernel holds decimal text where Python holds floats: 0.1 + 0.2 is 0.3).
The apps: the examples of examples/apps, the bundled apps of packs/apps (calc, security, sysmon, telemetry and the panels brains, layers and calls), and a copy of the owner's own apps made from the real state dir into a scratch one (never written; none
is skipped when there is no such dir). A definition that fetches or uses json() is for the kernel alone: the Python engine says so."""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_appspec import EXAMPLES

from tmk import apps as A
from tmk import policy as P
from tmk import userfs as U
from tmk.appspec import load
from tmk.kernel import KERNEL_BIN

LANE = Path(KERNEL_BIN).parent / "lane"
pytestmark = pytest.mark.skipif(not (LANE / "microkernel.bin").exists(), reason="run ./build.sh first")

NOW = 1_700_000_000.0
REAL = Path.home() / ".local" / "share" / "tmk-os" / "default" / "ui.tmk"
SAMPLES = (None, "abc", -7.5)      # what a handler's values are, one run each (all alike)
ROUNDS = 2


def norm(v, places=9):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return round(float(v), places)
    if isinstance(v, (list, tuple)):
        return [norm(x, places) for x in v]
    return {k: norm(x, places) for k, x in v.items()}


def shown(frame):
    """A frame as the engines must agree on it (not its rev, nor the words of an error: the engines word some of them alike but not all; a quotient is cut at the ninth digit in the kernel and rounded in python: 7 places)."""
    return norm({"title": frame["title"], "blocks": [{**b, "text": "cannot draw this app"} if str(b.get("text", "")).startswith("cannot draw this app") else b for b in frame["blocks"]]}, 7)


def key(fx):
    return (fx.kind, fx.text, fx.into, fx.attach, norm(fx.reply), norm(fx.failed), fx.attended, fx.then is not None)


class Pair:
    """The same app on both engines, and what each did, compared after every event."""

    def __init__(self, name, defn, data):
        self.py, self.kn, self.data, self.n = A.Instance(name, defn, clock=lambda: NOW), A.KernelInstance(name, defn, clock=lambda: NOW), data, 0
        self.name, self.defn = name, defn

    def both(self, what, fn):
        """`fn(instance)` on each: the effects of both, which must agree (the state and whether an error shows too)."""
        self.n += 1
        a, b = fn(self.py), fn(self.kn)
        where = f"{self.name} #{self.n} {what}"
        assert norm(self.py.state) == norm(self.kn.state), f"{where}: the state differs\npython {self.py.state}\nkernel {self.kn.state}\nerror {self.py.error!r} / {self.kn.error!r}"
        assert [key(x) for x in a] == [key(x) for x in b], f"{where}: the effects differ\npython {a}\nkernel {b}"
        assert bool(self.py.error) == bool(self.kn.error), f"{where}: an error shows on one engine only: {self.py.error!r} / {self.kn.error!r}"
        fa, fb = (shown(i.frame()) for i in (self.py, self.kn))
        assert fa == fb, f"{where}: the frames differ at {next((p for p in zip(fa['blocks'], fb['blocks']) if p[0] != p[1]), (fa, fb))}"
        return a, b

    def answer(self, a, b, left=12):
        """Answers what the events asked, the same on both: a read or request with a sample text and then with a failure, a visible line run and then failed. At most `left`."""
        queue = list(zip(a, b, strict=True))
        while queue and left:
            x, y = queue.pop(0)
            hows = []
            if x.kind == "read":
                hows = [("answered", lambda i, fx: i.result(fx.into, "sample 12", None))]
            elif x.kind == "request":
                hows = [("answered", lambda i, fx: i.reply(fx, "sample 12", None))]
            elif x.kind == "run":
                hows = [("ran", lambda i, fx: i.resume(fx.then, None))]
            if x.failed and x.kind in ("request", "run"):
                hows.append(("failed", lambda i, fx: i.refused(fx, "sample problem", None)))
            for what, how in hows:
                left -= 1
                mine = {id(self.py): x, id(self.kn): y}
                queue += list(zip(*self.both(f"{x.kind} {x.text[:30]!r} {what}", lambda i, how=how, mine=mine: how(i, mine[id(i)])), strict=True))

    def drive(self, what, fn):
        a, b = self.both(what, fn)
        self.answer(a, b)


def runs_on_both(defn):
    """False for a definition that only one engine can run: a fetch and json() are the kernel's."""
    s = json.dumps(defn)
    return '"fetch"' not in s and "json(" not in s


def untied(v):
    """A sample figure that is exactly half way (4.5 shown with no decimals) is 4 in python's float formatting and 5 in the kernel's decimals, by design: the samples hold none."""
    if isinstance(v, float):
        return v + 0.01 if v * 10 % 10 == 5 and v % 1 == 0.5 else v
    if isinstance(v, list):
        return [untied(x) for x in v]
    return {k: untied(x) for k, x in v.items()} if isinstance(v, dict) else v


def walk(name, defn, data=None):
    data = data if data is not None else {n: untied("low\n" if A.PATH_SOURCE.fullmatch(s) else A.sample(s)) for n, s in A.bindings(defn).items()}      # (a file bound by its path reads as text)
    p = Pair(name, defn, data)
    p.drive("start", lambda i: i.start(data))
    p.drive("opened", lambda i: i.opened())
    p.drive("tick", lambda i: i.tick(data))
    p.drive("sized", lambda i: i.resized(120, 40))
    p.drive("sized small", lambda i: i.resized(14, 3))
    handlers = {h: len(d.get("args", [])) for h, d in defn.get("on", {}).items()}
    for r in range(ROUNDS):
        for act in A._actions(p.py.frame(), defn):
            p.drive(f"round {r} act {act}", lambda i, act=act: i.event(i.frame()["rev"], **act))
        for h, n in handlers.items():
            if h in ("tick", "start", "resized", "ready"):
                continue
            for s in SAMPLES:
                p.drive(f"round {r} call {h} {s!r}", lambda i, h=h, n=n, s=s: i._call(h, [s] * n, "event"))
        for index, _ in p.py.timers():
            p.drive(f"round {r} timer {index}", lambda i, index=index: i.timer(index))
        for var in sorted(p.py._into())[:6]:
            p.drive(f"round {r} result {var}", lambda i, var=var: i.result(var, "sample 12"))
        p.drive(f"round {r} tick", lambda i: i.tick(data))
    return p


def test_the_example_apps_run_alike_on_both_engines():
    seen = []
    for folder in sorted(EXAMPLES.iterdir()):
        if folder.is_dir():
            defn = load(folder, P.DEV).definition
            if runs_on_both(defn):
                walk(folder.name, defn)
                seen.append(folder.name)
    assert {"books", "calc", "conway", "counter", "shelves"} <= set(seen)


def test_the_bundled_apps_run_alike_on_both_engines():
    seen = []
    for name, defn in A.bundled().items():
        assert runs_on_both(defn), f"{name} uses fetch or json(): a shipped app is a block app"
        walk(name, defn)
        seen.append(name)
    assert {"calc", "sysmon", "telemetry", "brains", "layers", "calls"} <= set(seen)      # the panels are block apps too: the terminal draws them as the page does


def owners(tmp_path):
    """The owner's apps: the real ui.tmk copied into a scratch state dir and read there."""
    from test_desktop import H

    from tmk.uilayer import UILayer
    (tmp_path / "state").mkdir()
    shutil.copy(REAL, tmp_path / "state" / "ui.tmk")
    return {n: e.definition for n, e in UILayer(U.StateDir(str(tmp_path / "state")), H).apps().items()}


@pytest.mark.skipif(not REAL.exists(), reason="no state dir of the owner here")
def test_the_owners_apps_run_alike_on_both_engines(tmp_path):
    before = REAL.read_bytes()
    apps = owners(tmp_path)
    assert apps, "the copy of ui.tmk holds no app"
    ran = [name for name, defn in apps.items() if runs_on_both(defn) and walk(name, defn)]
    assert len(ran) >= len(apps) - 2, f"only {ran} of {sorted(apps)} could be run on both"
    assert REAL.read_bytes() == before
