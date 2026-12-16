"""The panels that were verbs and keys are shipped apps (9c): `brains` (F4), `layers` (F5) and `calls` (the brain trace), each a spec folder of packs/apps/src that compiles into
the very same file of packs/apps. They are block apps: no fetch and no json(), so both engines run them (tests/test_app_parity.py walks every bundled app)."""
import json
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import apps as A
from tmk import policy as P
from tmk.appspec import load
from tmk.jsonlayer import same_json

SRC = Path(A.PACK_DIR) / "src"
BINDS = {"brains": {"sc": "tmk.scores", "use": "tmk.brains", "mf": "/etc/model", "off": "/etc/brains/off"}, "layers": {"ls": "tmk.layers"}, "calls": {"calls": "tmk.calls"}, "dock": {"apps": "tmk.apps"}}


@pytest.mark.parametrize("name", sorted(BINDS))
@pytest.mark.parametrize("policy", [P.DEV, P.effective(P.STRICT)], ids=["dev", "strict"])
def test_the_folder_passes_its_tests_and_compiles_into_the_bundled_app(name, policy):
    if name == "brains" and policy.name == "strict":
        pytest.skip("Brains v2 writes /etc/model and /etc/brains/off, and strict allows writes only in /home /memory /notes /tmp: its folder installs under dev; the bundled app (compiled JSON) still opens under strict, and the gate refuses its controls")
    spec = load(SRC / name, policy)
    assert spec.name == name and spec.tests >= 5
    assert same_json(spec.definition, A.bundled()[name])
    assert A.bindings(spec.definition) == BINDS[name]
    assert '"fetch"' not in json.dumps(spec.definition) and "json(" not in json.dumps(spec.definition)      # a block app: the kernel's engine and the Python one both run it


def frame(inst):
    return inst.frame()


def texts(inst):
    return json.dumps(frame(inst)["blocks"], ensure_ascii=False)


@pytest.mark.parametrize("name", sorted(BINDS))
def test_an_app_with_no_reading_draws_without_an_error(name):
    inst = A.Instance(name, A.bundled()[name])
    inst.start({n: None for n in BINDS[name]})
    assert not frame(inst)["error"]
    inst.tick({n: None for n in BINDS[name]})
    assert not frame(inst)["error"]


def test_the_calls_app_keeps_only_a_number_in_its_state():
    """What a brain said is a private fact: the app draws it from the reading and never writes it into /apps/calls/state."""
    data = {"calls": A.sample("tmk.calls")}
    inst = A.Instance("calls", A.bundled()["calls"])
    inst.start(data)
    inst.event(frame(inst)["rev"], block=1, item=0)      # the newest row: call 2, running
    assert inst.state == {"sel": 2} and "Looking at the files." in texts(inst)
    inst.event(frame(inst)["rev"], block=1, item=0)      # the same row again hides it
    assert inst.state == {"sel": 0} and "Looking at the files." not in texts(inst)


def test_the_layers_app_shows_the_text_of_the_chosen_row_only():
    data = {"ls": A.sample("tmk.layers")}
    inst = A.Instance("layers", A.bundled()["layers"])
    inst.start(data)
    assert "user layer" not in texts(inst)
    inst.event(frame(inst)["rev"], block=1, item=0)
    assert inst.state == {"sel": "user-fs"} and "user-fs: user-fs.tmk, user layer" in texts(inst)
    inst.event(frame(inst)["rev"], block=1, item=1)
    assert "packs/notes: notes.tmk, pack layer" in texts(inst) and "user-fs.tmk" not in texts(inst)


def test_the_brains_app_draws_the_scorecard_with_rates():
    inst = A.Instance("brains", A.bundled()["brains"])
    inst.start({"sc": A.sample("tmk.scores")})
    rows = next(b for b in frame(inst)["blocks"] if b["type"] == "table")["rows"]
    assert rows[0][:5] == ["build / sample", 4, 3, "75%", "2s"] and rows[1][3] == "0%" and rows[1][5] == 2
    empty = A.Instance("brains", A.bundled()["brains"])
    empty.start({"sc": {"scores": [], "settings": [], "talks": []}})
    assert "no scores yet: ask a brain something first" in texts(empty)


def test_calls_is_a_private_fact_and_the_other_two_are_not():
    assert "calls" in A.PRIVATE_FACTS and not {"scores", "layers"} & set(A.PRIVATE_FACTS)


GONE = re.compile(r"(?<![\w\"'/.\[\])]):(layers|explain|brains|stats|trace|notes|history|evolution|apps|rm-app)\b|(?<!\[):requests\b(?! stop|\")")


def test_no_typed_verb_that_a_panel_app_or_a_file_replaced_is_left_in_the_code_the_skills_or_the_docs():
    """9c done-when 4: `:layers :explain :brains :stats :trace :notes :history :evolution :apps :rm-app` and the list form of `:requests` are gone (a fact is read with `cat /sys/NAME.json`,
    an app is `:app NAME`). The words of run.py's own REPL (`:stats` of README's meta commands, run.py) are another thing."""
    root = Path(__file__).resolve().parent.parent
    files = [*(root / "tmk").glob("*.py"), *(root / "packs" / "skills").rglob("*.md"), *(root / "docs").rglob("*.md"), *(root / "examples").rglob("*.md"), root / "README.md", root / "AGENTS.md"]
    found = [f"{f.relative_to(root)}:{n}: {line.strip()[:100]}" for f in files
             for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1) if GONE.search(line) and not line.startswith("Interactive meta commands:")]
    assert not found, "\n".join(found)
