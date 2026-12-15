"""The host may not grow silently (host-budget.toml, docs/HOST-BOUNDARY.md).

One pure function, `problems(budget, counts)`, holds every rule. No engine, no I/O in it.
"""
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MIN_WHY = 30
RAISE_KEYS = ("date", "pr", "by", "service", "why")


def count_lines(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def host_files() -> dict[str, int]:
    return {p.relative_to(ROOT).as_posix(): count_lines(p) for p in sorted((ROOT / "tmk").rglob("*.py"))}


def _moving(target: str) -> bool:
    head, _, step = target.partition(":")
    return head == "moving" and step.isdigit()


def problems(budget: dict, counts: dict[str, int]) -> list[str]:
    """What is wrong with `budget` (parsed host-budget.toml) given the line count of each tmk/**/*.py."""
    out: list[str] = []
    total, slack = budget["lines"], budget["slack"]
    services = set(budget["services"])
    files = budget["files"]
    now = sum(counts.values())
    if now > total:
        out.append(
            f"host is {now - total} lines over budget ({now} > {total}). Do the work in the OS (kernel code, a layer, "
            "a file) instead; if no OS route exists, add a [[raise]] to host-budget.toml and raise `lines`, "
            "and update docs/HOST-BOUNDARY.md, in this PR."
        )
    if now < total - slack:
        out.append(
            f"host is {total - now} lines under budget ({now} < {total}, slack {slack}). "
            f"Lower `lines` to {now} in host-budget.toml in this PR, so the room is not spent quietly."
        )
    for path in sorted(set(counts) - set(files)):
        out.append(f"{path} is not in [files] of host-budget.toml. Map it to a service, or to moving:N (the plan step that moves it).")
    for path in sorted(set(files) - set(counts)):
        out.append(f"{path} is in [files] of host-budget.toml but does not exist. Remove its line.")
    for path, target in sorted(files.items()):
        if target not in services and not _moving(target):
            out.append(f"{path} maps to {target!r}: use one of {sorted(services)} or moving:<step number>.")
    for i, r in enumerate(budget.get("raise", [])):
        missing = [k for k in RAISE_KEYS if k not in r]
        if missing:
            out.append(f"[[raise]] #{i + 1} lacks {missing}: each raise has {list(RAISE_KEYS)}.")
            continue
        if r["service"] not in services:
            out.append(f"[[raise]] #{i + 1} names service {r['service']!r}, not one of {sorted(services)}. A new service is a change to docs/HOST-BOUNDARY.md too.")
        if len(r["why"]) < MIN_WHY:
            out.append(f"[[raise]] #{i + 1} has a why of {len(r['why'])} characters; say in at least {MIN_WHY} why the OS cannot hold it.")
    return out


def test_host_fits_its_budget():
    budget = tomllib.loads((ROOT / "host-budget.toml").read_text(encoding="utf-8"))
    found = problems(budget, host_files())
    assert not found, "\n" + "\n".join(found)


GOOD = {"lines": 30, "slack": 10, "services": ["draw", "files"], "files": {"tmk/a.py": "draw", "tmk/b.py": "moving:7"}}
COUNTS = {"tmk/a.py": 20, "tmk/b.py": 10}
RAISE = {"date": "2026-12-20", "pr": 1, "by": 5, "service": "draw", "why": "x" * MIN_WHY}


def _with(**kw):
    return {**GOOD, **kw}


BAD = [
    ("over", GOOD, {**COUNTS, "tmk/a.py": 25}, "over budget"),
    ("too far under", GOOD, {**COUNTS, "tmk/a.py": 5}, "under budget"),
    ("file missing from [files]", GOOD, {**COUNTS, "tmk/c.py": 0}, "tmk/c.py is not in [files]"),
    ("listed file gone", _with(files={**GOOD["files"], "tmk/z.py": "draw"}), COUNTS, "tmk/z.py is in [files]"),
    ("unknown service", _with(files={**GOOD["files"], "tmk/a.py": "ui"}), COUNTS, "maps to 'ui'"),
    ("moving without a step", _with(files={**GOOD["files"], "tmk/b.py": "moving:soon"}), COUNTS, "moving:soon"),
    ("raise names no service", _with(**{"raise": [{**RAISE, "service": "ui"}]}), COUNTS, "names service 'ui'"),
    ("raise why too short", _with(**{"raise": [{**RAISE, "why": "short"}]}), COUNTS, "why of 5 characters"),
    ("raise lacks a key", _with(**{"raise": [{"date": "2026-12-20"}]}), COUNTS, "lacks"),
]


def test_good_budget_has_no_problems():
    assert problems(GOOD, COUNTS) == []
    assert problems(_with(**{"raise": [RAISE]}), COUNTS) == []


@pytest.mark.parametrize("name,budget,counts,message", BAD, ids=[b[0] for b in BAD])
def test_each_rule_fails_with_a_message(name, budget, counts, message):
    found = problems(budget, counts)
    assert any(message in p for p in found), found
