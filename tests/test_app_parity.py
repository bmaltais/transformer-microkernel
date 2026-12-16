"""The apps that ship and the owner's own run on the app engine (the lane, the `app` builtin): each is opened (start, the open triggers, a tick, two sizes), then every button, row, form and
key its frames offer is pressed, with every quiet read and request answered and every visible line run, two rounds in a row so that a state one round made is the next round's. After every
step no error shows and the frame draws. (Two engines were compared here until the kernel's became the only one: this keeps the part that still says something.)
The apps: the examples of examples/apps, the bundled apps of packs/apps (calc, security, sysmon, telemetry and the panels brains, layers and calls), and a copy of the owner's own apps made from the real
state dir into a scratch one (never written; none is skipped when there is no such dir)."""
import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from frames_of_apps import _actions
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
ROUNDS = 2


def fact_text(line) -> str:
    """What a quiet read answers: the sample of an OS fact (`A.sample`) when the line cats /sys/NAME.json and one is held (a file of the OS is JSON, as the producer writes it), else a sample text."""
    m = re.fullmatch(r"cat /sys/(\w+)\.json", line.strip())
    sample = A.sample(f"tmk.{m.group(1)}") if m else None
    return json.dumps(sample) if sample is not None else "sample 12"


def walk(name, defn, data=None) -> list:
    """Opens the app and presses everything it offers: the sentences of the errors that showed (none is the pass) and how many presses gave a frame."""
    data = data if data is not None else {n: "low\n" if A.PATH_SOURCE.fullmatch(s) else A.sample(s) for n, s in A.bindings(defn).items()}      # (a file bound by its path reads as text)
    inst = A.Instance(name, defn, clock=lambda: NOW)
    found, presses = [], [0]

    def step(what, effects, left=12):
        if inst.frame()["error"]:
            found.append(f"{name} {what}: {inst.frame()['error']}")
        queue = list(effects)
        while queue and left:      # what the events asked, answered the same way every time: a read or request with a sample text, a visible line run
            fx, left = queue.pop(0), left - 1
            if fx.kind == "read":
                queue += inst.result(fx.into, fact_text(fx.text))
            elif fx.kind in ("request", "fetch"):
                queue += inst.reply(fx, "sample 12", None)
            elif fx.kind == "run":
                queue += inst.resume(fx.then, None)
            if inst.frame()["error"]:
                found.append(f"{name} {what} {fx.kind} {fx.text[:30]!r}: {inst.frame()['error']}")
    step("start", inst.start(data))
    step("opened", inst.opened())
    step("tick", inst.tick(data))
    step("sized", inst.resized(120, 40))
    step("sized small", inst.resized(14, 3))
    for r in range(ROUNDS):
        for act in _actions(inst.frame(), defn):
            presses[0] += 1
            step(f"round {r} act {act}", inst.event(inst.frame()["rev"], **act))
        for index, _ in inst.timers():
            step(f"round {r} timer {index}", inst.timer(index))
        step(f"round {r} tick", inst.tick(data))
    walk.presses = presses[0]
    return found


def test_the_example_apps_open_click_through_and_draw_with_no_error():
    seen = []
    for folder in sorted(EXAMPLES.iterdir()):
        if folder.is_dir():
            assert walk(folder.name, load(folder, P.DEV).definition) == []
            seen.append(folder.name)
    assert {"books", "calc", "conway", "counter", "shelves"} <= set(seen)


def test_the_bundled_apps_open_click_through_and_draw_with_no_error():
    seen = []
    for name, defn in A.bundled().items():
        assert walk(name, defn) == []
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
def test_the_owners_apps_open_click_through_and_draw_with_no_error(tmp_path):
    before = REAL.read_bytes()
    apps = owners(tmp_path)
    assert apps, "the copy of ui.tmk holds no app"
    presses = 0
    for name, defn in apps.items():
        assert walk(name, defn) == []
        presses += walk.presses
    print(f"the owner's {len(apps)} apps: {presses} presses in a round, no error")
    assert REAL.read_bytes() == before
