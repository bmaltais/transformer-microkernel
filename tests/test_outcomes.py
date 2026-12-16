"""The outcome log's own rules (tmk/outcomes.py): the caps, the day files, the restart, the tallies, concurrent writers, and no rewrite of the files at each call."""
import os
import re
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tmk import outcomes as O

DAY = 86400
T0 = 1_800_000_000 - 1_800_000_000 % DAY      # a UTC midnight


class Clock:
    def __init__(self, t=T0 + 100):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def log(tmp_path):
    clock = Clock()
    told = []
    return O.Outcomes(str(tmp_path / "brains"), told.append, clock), clock, told


def lines(o):
    return o.files()["log"].splitlines()


def test_the_default_caps_are_300_calls_and_a_thousand_a_day_for_two_weeks():
    assert (O.KEEP, O.DAY_KEEP, O.DAYS) == (300, 1000, 14)


def test_the_log_keeps_its_last_calls_and_a_day_its_last_calls(log, monkeypatch):
    o, _, _ = log
    monkeypatch.setattr(O, "KEEP", 4)
    monkeypatch.setattr(O, "DAY_KEEP", 6)
    o = O.Outcomes(o.folder, lambda t: None, o.clock)
    for i in range(30):
        o.record("a", "chat", "command", "ok", i)
    assert [ln.split()[7] for ln in lines(o)] == ["26.0", "27.0", "28.0", "29.0"]
    [day] = [t for k, t in o.files().items() if k.startswith("days/")]
    assert [ln.split()[7] for ln in day.splitlines()] == [f"{i}.0" for i in range(24, 30)]
    assert len(Path(o.folder, "log").read_text().splitlines()) <= 2 * 4      # the file is cut too, not only the memory


def test_a_new_day_is_a_new_file_and_only_the_last_days_are_kept(log, monkeypatch):
    o, clock, _ = log
    monkeypatch.setattr(O, "DAYS", 3)
    for d in range(5):
        clock.t = T0 + d * DAY + 5
        o.record("a", "chat", "command", "ok")
    days = sorted(os.listdir(os.path.join(o.folder, "days")))
    assert len(days) == 3 and [k for k in o.files() if k.startswith("days/")] == [f"days/{d}" for d in days] and days == sorted(days)
    assert len(lines(o)) == 5      # (the log itself is not cut by days)


def test_a_restart_goes_on_from_the_files(log):
    o, clock, _ = log
    o.record("a", "chat", "build", "ok", 2.0)
    o.record("a", "chat", "build", "down")
    again = O.Outcomes(o.folder, lambda t: None, clock)
    assert again.files() == o.files() and again.tallies() == o.tallies() and again.recently_down("a")
    clock.t += O.DOWN_FOR + 1
    assert not again.recently_down("a")


def test_tallies_count_tries_passes_corrections_and_downs(log):
    o, _, _ = log
    first = o.record("a", "chat", "build", "ok", 1.0)
    o.record("a", "chat", "build", "ok", 3.0)
    o.record("a", "chat", "build", "fail", 2.0)
    o.record("a", "chat", "build", "down", 9.0)
    assert o.correct(first)
    o.record("b", "chat", "ui", "fail", 0.5)
    assert o.tallies() == [
        {"task": "build", "brain": "a", "tries": 3, "passes": 1, "corrected": 1, "down": 1, "avg_seconds": 2.0},
        {"task": "ui", "brain": "b", "tries": 1, "passes": 0, "corrected": 0, "down": 0, "avg_seconds": 0.5},
    ]


def test_a_correction_marks_the_call_it_was_given_once_and_never_a_failure(log):
    o, _, _ = log
    mine = o.record("a", "chat", "command", "ok")
    o.record("a", "sleep", "command", "down")      # in between
    bad = o.record("a", "chat", "command", "fail")
    assert not o.correct(bad) and not o.correct(None) and o.correct(mine) and not o.correct(mine)
    assert [ln.split()[6] for ln in lines(o)] == ["ok", "down", "fail", "corrected"]


def test_writers_in_many_threads_leave_whole_lines(log, monkeypatch):
    o, _, _ = log
    monkeypatch.setattr(O, "KEEP", 1000)
    o = O.Outcomes(o.folder, lambda t: None, o.clock)
    threads = [threading.Thread(target=lambda n=n: [o.record(f"b{n}", "chat", "command", "ok", i) for i in range(50)]) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    rows = Path(o.folder, "log").read_text().splitlines()
    assert len(rows) == 400 == len(lines(o)) and all(re.fullmatch(r"\d+ chat command b\d - - ok \d+\.\d 0 0 0", r) for r in rows)
    assert sum(r["tries"] for r in o.tallies()) == 400


def test_a_call_appends_a_line_and_the_files_are_rewritten_only_when_they_hold_twice_the_cap(log, monkeypatch):
    o, _, _ = log
    moves = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (moves.append(b), real(a, b))[1])
    for _ in range(2 * O.KEEP):
        o.record("a", "chat", "command", "ok")
    assert not moves
    o.record("a", "chat", "command", "ok")
    assert len(moves) == 1 and len(Path(o.folder, "log").read_text().splitlines()) == O.KEEP


def test_an_unwritable_folder_is_said_once_and_the_log_goes_on_in_memory(tmp_path):
    (tmp_path / "f").write_text("a file")
    told = []
    o = O.Outcomes(str(tmp_path / "f"), told.append)
    o.record("a", "chat", "command", "ok")
    o.record("a", "chat", "command", "fail")
    assert len(told) == 1 and "cannot be kept" in told[0] and len(o.tallies()) == 1 and o.tallies()[0]["tries"] >= 1


def test_a_clock_that_went_back_over_the_kept_days_does_not_lose_the_call(log, monkeypatch):
    o, clock, told = log
    monkeypatch.setattr(O, "DAYS", 3)
    for d in range(5, 9):
        clock.t = T0 + d * DAY + 5
        o.record("a", "chat", "command", "ok")
    clock.t = T0 + 5      # more than DAYS days back
    o.record("a", "chat", "command", "fail")      # (the day just made is the oldest, and pruned: the call is still in the log)
    assert not told and len(lines(o)) == 5 and lines(o)[-1].split()[6] == "fail" and len([k for k in o.files() if k.startswith("days/")]) == 3


def test_a_log_that_cannot_be_written_does_not_grow_in_memory(tmp_path, monkeypatch):
    (tmp_path / "f").write_text("a file")
    monkeypatch.setattr(O, "KEEP", 5)
    o = O.Outcomes(str(tmp_path / "f"), lambda t: None)
    for i in range(40):
        o.record("a", "chat", "command", "ok", i)
    assert len(lines(o)) == 5 and len(o._log.lines) == 5
