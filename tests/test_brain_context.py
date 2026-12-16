"""A claude brain with no `context` in its entry keeps its conversation to half the model's window, as the CLI reports it (at most WINDOW_CAP: every step pays for the whole conversation); an entry's own `context` wins."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import brains as B


def result(window):
    return {"modelUsage": {"claude-x": {"contextWindow": window}}}


def test_a_window_of_a_million_gives_the_cap_and_a_small_one_half():
    b = B.ClaudeBrain("c")
    assert b.context == 100_000      # until the first answer
    b._learn(result(1_000_000))
    assert b.context == B.WINDOW_CAP
    b._learn(result(200_000))
    assert b.context == 100_000
    b._learn(result(10_000))
    assert b.context == B.MIN_CONTEXT


def test_an_entry_with_a_context_keeps_it_and_a_result_without_a_window_changes_nothing():
    b = B.ClaudeBrain("c", context=50_000)
    b._learn(result(1_000_000))
    assert b.context == 50_000
    a = B.ClaudeBrain("a")
    for junk in ({}, {"modelUsage": None}, {"modelUsage": {"m": {"contextWindow": "big"}}}, {"modelUsage": {"m": {"contextWindow": True}}}):
        a._learn(junk)
    assert a.context == 100_000
