"""The F-key panels of the terminal cockpit as plain functions: data + width + ink -> Text. No app, no engine."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from rich.cells import cell_len

from tmk import panels

BLOCKS = panels.BLOCKS
THEMED = {"bg": "#101820", "surface": "#18222c", "raised": "#222e3a", "line": "#44505c", "fg": "#e0e0e0", "dim": "#98a4b0",
          "accent": "#ff8800", "on_accent": "#000000", "err": "#ff6666", "ok": "#66cc88", "warn": "#e0b04a",
          "series": ("#ff8800", "#4fd1c5", "#a99bff", "#e58cc0", "#e0b04a", "#7cc7ee", "#6fcf8c", "#a3acb6")}
SERIES = [{"t": 1_700_000_000 + 60 * i, "turn": i, "label": "x", "tokens": t, "seconds": 0.1, "kind": k, "ok": True, "cancelled": False}
          for i, (t, k) in enumerate([(1000, "local"), (0, "local"), (48_000_000, "brain"), (5, "local"), (1_000_000, "other")])]
SNAP = {"turns": {"local": 3, "brain": 1, "other": 1, "local_pct": 75}, "series": SERIES, "tokens": 49_001_005,
        "speed": [{"t": 1, "tok_s": 48_200_000}, {"t": 2, "tok_s": 40_000_000}, {"t": 3, "tok_s": 50_000_000}],
        "latency": [{"cmd": f"cmd{i}", "runs": 3 + i, "last": 0.004, "p50": 0.012, "max": 1.5, "tokens": 9} for i in range(14)],
        "brain_seconds": 5.2}
TELE = {"context_tokens": 918_000, "engine_mb": 212.4, "weights_mb": 179.9, "refreshes": 0, "dma_reads": 41, "dma_read_bytes": 180_234,
        "dma_writes": 9, "dma_write_bytes": 40_211, "tools": ["dice", "roll"]}
LAYERS = ("ok", {"layers": [{"name": "base", "type": "BASE", "bytes": 179_863_987},
                            {"name": "user-fs.tmk", "type": "USER_FS", "bytes": 2310}], "tools": ["dice", "lines", "roll"]})


def lines(t):
    return t.plain.split("\n")


@pytest.mark.parametrize("ink", [None, THEMED])
@pytest.mark.parametrize("width", [1, 20, 33, 48, 60, 90, 140])
def test_no_panel_line_is_wider_than_the_panel_and_none_raises(width, ink):
    scores = ("ok", [{"task": "command", "brain": "claude", "tries": 12, "passes": 11, "avg_seconds": 5.0, "why": "a long reason " * 8}])
    for text in (panels.stats_text(SNAP, TELE, LAYERS, width, ink), panels.stats_text({}, {}, None, width, ink),
                 panels.stats_text(None, None, ("err", "x"), width, ink),
                 panels.help_text(width, ink, ":pins   list\nCtrl+C   cancel\nprose " * 3),
                 panels.brains_text(scores, "claude", width, ink), panels.brains_text(None, None, width, ink),
                 panels.brains_text(("ok", []), None, width, ink), panels.layers_text(LAYERS, width, ink),
                 panels.layers_text(("ok", {}), width, ink), panels.layers_text(("err", "boom"), width, ink)):
        assert all(cell_len(ln) <= max(width, 1) for ln in lines(text)), (width, [ln for ln in lines(text) if cell_len(ln) > width])


def test_numbers_are_human_readable_and_odd_values_are_a_dash():
    assert [panels.short(v) for v in (0, 7, 12.5, 999, 1234, 48_200_000, 1_000_000, 999_999, 2.5e12, -1500)] == \
        ["0", "7", "12.5", "999", "1.2k", "48.2M", "1M", "1M", "2.5T", "-1.5k"]
    assert [panels.short(v) for v in (None, "x", True, float("nan"), float("inf"))] == ["-"] * 5
    sizes = (0, 912, 2310, 180_234, 179_863_987, 5e12, None)
    assert [panels.size(v) for v in sizes] == ["0 B", "912 B", "2.3 KB", "180 KB", "180 MB", "5.0 TB", "-"]
    assert [panels.dur(v) for v in (0, 0.0004, 0.0125, 0.412, 0.9999, 1.2, 48, 250, None)] == \
        ["0.0 ms", "0.4 ms", "12 ms", "412 ms", "1.00 s", "1.20 s", "48.0 s", "250 s", "-"]


def test_spark_has_a_baseline_for_zero_and_never_divides_by_nothing():
    assert panels.spark([]) == "" and panels.spark([0]) == BLOCKS[0] and panels.spark([0, 0, 0]) == BLOCKS[0] * 3
    assert panels.spark([5]) == BLOCKS[-1] and panels.spark([3, 3, 3]) == BLOCKS[-1] * 3
    s = panels.spark([0, 1, 1_000_000_000])
    assert s[0] == BLOCKS[0] and s[1] not in (BLOCKS[0], "") and s[1] != s[0] and s[2] == BLOCKS[-1]    # tiny is not zero
    assert panels.spark([None, "x", float("nan"), 4]) == BLOCKS[0] * 3 + BLOCKS[-1]
    assert panels.spark([1, 5, 2], lo=1) == BLOCKS[0] + BLOCKS[-1] + BLOCKS[2]     # `lo` moves the floor (the ui chart block)


def test_the_token_chart_has_its_rows_the_newest_turns_and_two_colours():
    p = panels.Paint(THEMED)
    rows = panels.chart(SERIES, 40, p)
    assert len(rows) == panels.CHART_ROWS and all(cell_len(r.plain) <= 40 for r in rows)
    assert rows[-1].plain[:2] == BLOCKS[1] * 2 and "█" in rows[0].plain      # the 48M bar fills the top, 1000 is tiny but visible
    colors = {s.style.color.name for r in rows for s in r.spans if s.style.color is not None and s.style.color.name != "default"}
    assert {"#ff8800", "#4fd1c5"} <= colors
    assert rows[-1].plain[3] == BLOCKS[0]                                     # zero: the dim baseline glyph, not nothing
    many = [{"tokens": 10 + i, "kind": "local"} for i in range(500)]
    wide = panels.chart(many, 30, p)
    assert all(cell_len(r.plain) <= 30 for r in wide) and len(wide[-1].plain) == 30      # the newest 30 turns, one cell each
    assert panels.chart([], 20, p)[0].plain.strip() == "" and panels.chart([{"tokens": None, "kind": "x"}], 20, p)


def test_stats_say_what_every_number_is_and_start_with_an_empty_state():
    empty = panels.stats_text({}, {}, None, 60, None).plain
    assert empty.count("no turns yet") == 2 and "no readings yet" in empty and "no commands yet" in empty and "Memory and DMA" in empty
    text = panels.stats_text(SNAP, TELE, LAYERS, 70, THEMED).plain
    for part in ("Tokens per turn", "max 48M tokens", "local 3", "brain 1", "other 1", "session total 49M tokens in 5 turns",
                 "last 50M  median 48.2M  max 50M tok/s", "local 75%  (3)", "brain 25%  (1)", "5.20 s on average",
                 "other: 1 (meta lines, curl, refused)",
                 "cmd0", "+4 more commands", "918,000", "212 MB", "41 (180 KB)", "9 (40.2 KB)", "refreshes       0",
                 "base, user-fs.tmk", "dice, lines, roll"):
        assert part in text, part
    assert panels.hm(SERIES[0]["t"]) + " .. " + panels.hm(SERIES[-1]["t"]) in text
    odd = panels.stats_text(SNAP, {"context_tokens": None, "engine_mb": "x", "dma_reads": None}, None, 40, None).plain
    assert "context tokens  -" in odd and "engine RSS      -" in odd and "DMA reads       -" in odd


def test_a_single_or_an_all_zero_turn_still_draws():
    one = {"turns": {"local": 1, "brain": 0, "other": 0}, "series": [{"t": 5, "tokens": 0, "kind": "local"}], "tokens": 0, "speed": [],
           "latency": []}
    text = panels.stats_text(one, {}, None, 40, None).plain
    assert BLOCKS[0] in text and "local 100%  (1)" in text and "brain 0%  (0)" in text


def test_text_from_outside_is_cleaned_in_every_panel():
    bad = "x\x1b[31mred\x1b[0m\x00y"
    scores = ("ok", [{"task": bad, "brain": bad, "tries": 1, "passes": 1, "why": bad}])
    snap = {**SNAP, "latency": [{"cmd": bad, "runs": 1, "last": 0.1, "p50": 0.1, "max": 0.1}]}
    layers = ("ok", {"layers": [{"name": bad, "type": bad, "bytes": 1, "summary": bad, "generation": 1}], "tools": [bad]})
    out = [panels.brains_text(scores, bad, 80, None), panels.stats_text(snap, TELE, layers, 80, None), panels.layers_text(layers, 80, None),
           panels.brains_text(("err", bad), bad, 80, None)]
    for t in out:
        assert "\x1b" not in t.plain and "\x00" not in t.plain and "xredy" in t.plain


def test_brains_show_a_pass_rate_the_active_brain_and_the_empty_and_loading_states():
    scores = ("ok", [{"task": "command", "brain": "claude", "tries": 12, "passes": 11, "avg_seconds": 5.017, "why": ""},
                     {"task": "build", "brain": "gemma", "tries": 0, "passes": 0, "avg_seconds": None, "why": "tc: bad type"}])
    text = panels.brains_text(scores, "claude", 60, None).plain
    assert "active brain  claude" in text and "command / claude" in text and "92%" in text and "5.02 s" in text
    assert "last failure: tc: bad type" in text and "build / gemma" in text and "-" in text
    assert "no scores yet" in panels.brains_text(("ok", []), None, 60, None).plain
    assert "reading scorecard" in panels.brains_text(None, None, 60, None).plain


def test_layers_show_type_and_human_size_and_the_empty_states():
    text = panels.layers_text(LAYERS, 60, None).plain
    assert "BASE" in text and "180 MB" in text and "USER_FS" in text and "2.3 KB" in text and "dice, lines, roll" in text and "3" in text
    empty = panels.layers_text(("ok", {"layers": [], "tools": []}), 60, None).plain
    assert "no layers found" in empty and "none yet" in empty


def test_a_layer_with_a_manifest_shows_its_summary_under_its_row_wrapped_to_the_width():
    summary = "Short facts you told the assistant, kept on this machine for later turns. Private: never exported."
    res = ("ok", {"layers": [{"name": "base", "type": "BASE", "bytes": 5}, {"name": "memory", "type": "MEMORY", "bytes": 2310, "summary": summary,
                                                                         "generation": 3}], "tools": []})
    rows = lines(panels.layers_text(res, 40, None))
    at = next(i for i, ln in enumerate(rows) if ln.startswith("memory"))
    shown = rows[at + 1:at + 4]
    assert all(ln.startswith("  ") and len(ln) <= 40 for ln in shown) and " ".join(ln.strip() for ln in shown).startswith("Short facts you told")
    assert "kept on this machine" in " ".join(shown) and not rows[at - 1].startswith("  ")      # base has no manifest: no line under it


def test_help_lists_function_keys_and_re_columns_the_cockpits_own_text():
    typed = "Type a command (ls), or ! to force.\n:pins          list pinned UIs        :open NAME   open a pinned UI\nCtrl+C   cancel"
    text = panels.help_text(70, None, typed).plain
    for part in ("F1", "F10", "PgUp PgDn", "Ctrl+R", "@path", "Typed commands", "Type a command (ls), or ! to force.", ":open NAME",
                 "open a pinned UI", "Ctrl+C"):
        assert part in text, part


def test_fmt_and_clean():
    assert panels.fmt({"ok": True, "why": "", "seed": "a", "seconds": 0.44}) == "ok (0.4 s)"
    assert panels.fmt({"ok": True, "seconds": None}) == "ok"
    assert panels.fmt({"ok": False, "why": "tc: x\x1b[31m"}) == "FAILED: tc: x" and panels.fmt({"ok": 0}) == "FAILED"
    assert panels.fmt(["a", "b"]) == "a, b" and panels.fmt([]) == "none" and panels.fmt(1234) == "1,234" and panels.fmt(1.25) == "1.2"
    assert panels.clean("a\x1b]0;t\x07b\rc\t") == "ab\nc    "


def test_the_palette_has_the_same_names_themed_and_plain():
    assert panels.palette(None).keys() == panels.palette(THEMED).keys()
    assert panels.palette(THEMED)["tmk-bar-style"] == "none" and panels.palette(None)["tmk-bar-style"] == "reverse"


def test_dim_text_off_omarchy_is_the_dim_attribute_not_bright_black():
    """Bright black is the background's neighbour in some terminal palettes (Solarized)."""
    style = panels.Paint(None)("x", "dim").style
    assert style.dim and style.color is None
    assert panels.palette(None)["tmk-dim"] == "ansi_default" and panels.palette(None)["tmk-dim-style"] == "dim"


# ---- the brain trace (:trace) ---------------------------------------------------------------------------------------------------------------
def trace_calls():
    """A ring with every kind of call: running with a long stream, done and parsed with steps, failed, cancelled, refused, an odd one."""
    from tmk.brainlog import BrainLog
    log = BrainLog(clock=lambda: 1_700_000_000.0)
    done = log.open("claude", "turn", 1, "Layers: x\n\nRequest: make me a tool that reverses a line, a very long request " * 3)
    log.event(done, "thinking", "The user wants a small C program. " * 80)
    log.event(done, "text", '{"say":"Here it is","actions":[{"kind":"build","name":"rev"}]}')
    log.event(done, "usage", "3,912 in, 812 out, $0.012")
    for n in range(20):
        log.step(1, "ok", f"build rev{n}", "0.4 s")
    log.step(1, "err", "rev: error: expected ; before }")
    log.step(1, "note", "compiling rev")
    log.finish(done, "ok", say="Here it is", actions=[("build", "rev"), ("run", "rev abc")])
    bad = log.open("local", "sleep", 0, "Request: x")
    log.finish(bad, "failed", error="local: HTTP 500 from http://127.0.0.1:8080: boom " * 5)
    gone = log.open("pi", "app", 2, "Request: y")
    log.finish(gone, "cancelled", error="pi: cancelled")
    log.refused("claude", "turn", 3, "dev: claude sends the prompt off this machine and this profile allows only local brains " * 2)
    live = log.open("claude", "turn", 4, "Request: still working")
    log.event(live, "text", "a" * 20_000 + "\x1b[31mred\x1b[0m\x07 and \x1b]0;title\x07\u0085 more\nsecond line\n" + "b" * 500)
    log.event(live, "thinking", "pondering\x1b[3")
    log.event(live, "thinking", "1m deeply, still musing")      # a running call holds back its last unfinished word: a key may still be arriving
    return log.snapshot()


@pytest.mark.parametrize("ink", [None, THEMED])
@pytest.mark.parametrize("width", [1, 20, 40, 80, 160])
def test_the_trace_has_no_line_wider_than_the_panel_and_no_control_character_in_either_theme(width, ink):
    calls = trace_calls()
    for shown in (calls, calls[:1], calls[-1:], []):
        text = panels.trace_text(shown, width, ink, now=1_700_000_007.3)
        assert all(cell_len(ln) <= max(width, 1) for ln in lines(text)), (width, [ln for ln in lines(text) if cell_len(ln) > width])
        assert not any(ord(ch) < 32 and ch != "\n" or 0x7f <= ord(ch) <= 0x9f for ch in text.plain), repr(text.plain)


def test_the_trace_reads_oldest_first_so_the_newest_call_is_at_the_bottom_where_the_panel_follows():
    plain = panels.trace_text(trace_calls(), 100, None, now=1_700_000_007.3).plain
    assert plain.index("local · sleep") < plain.index("pi · app") < plain.rindex("claude · turn")
    assert plain.startswith("Brain trace") and "Esc closes" in plain.split("\n")[0]


def test_a_running_call_shows_its_clock_a_spinner_and_the_tail_of_the_raw_stream_cleaned():
    plain = panels.trace_text(trace_calls(), 100, None, now=1_700_000_007.3).plain
    head = [ln for ln in plain.split("\n") if ln.startswith("claude · turn") and "7.30 s" in ln]
    assert head and head[0].rstrip()[-1] in panels.SPIN
    assert "red and  more" in plain and "pondering" in plain and "deeply" in plain and "\x1b" not in plain and "1m deeply" not in plain
    assert "deeply, still" in plain and "musing" not in plain          # the split escape is whole again, and the unfinished last word is not shown yet
    assert "characters earlier" in plain                                  # a stream that is longer than its tail says so


def test_a_done_call_shows_its_say_one_line_per_action_the_usage_and_the_last_steps():
    plain = panels.trace_text(trace_calls(), 100, None, now=1_700_000_007.3).plain.split("\n")
    first = plain.index(next(ln for ln in plain if ln.startswith("claude · turn") and "3,912 in, 812 out, $0.012" in ln))
    body = plain[first:first + 24]
    assert any(ln.startswith("  > make me a tool") and "chars)" in ln and "prompt of" in ln for ln in body)
    assert "  Here it is" in body and "  → build rev" in body and "  → run rev abc" in body
    assert any("● build rev19" in ln and "✓ 0.4 s" in ln for ln in body) and any("✗" not in ln and "rev: error: expected" in ln for ln in plain)
    assert any("earlier steps" in ln for ln in body) and any(ln.startswith("  · compiling rev") for ln in plain)
    assert "{\"say\"" not in "\n".join(body)                              # parsed: the raw JSON gives way to the say and the actions


def test_actions_beyond_the_kept_ones_are_counted_in_the_panel():
    from tmk.brainlog import KEEP_ACTIONS, BrainLog
    log = BrainLog()
    cid = log.open("claude", "turn", 1, "Request: many")
    log.finish(cid, "ok", say="done", actions=[("run", f"c{n}") for n in range(KEEP_ACTIONS + 1)])
    assert "  ... and 1 more action" in panels.trace_text(log.snapshot(), 80, None, now=1.0).plain.split("\n")
    log = BrainLog()
    cid = log.open("claude", "turn", 1, "Request: many")
    log.finish(cid, "ok", say="done", actions=[("run", f"c{n}") for n in range(KEEP_ACTIONS + 7)])
    assert "  ... and 7 more actions" in panels.trace_text(log.snapshot(), 80, None, now=1.0).plain.split("\n")


def test_a_failed_a_cancelled_and_a_refused_call_say_so_and_a_refused_one_has_no_prompt():
    plain = panels.trace_text(trace_calls(), 100, None, now=1_700_000_007.3).plain
    assert "local · sleep" in plain and " · failed" in plain and "HTTP 500" in plain
    assert " · cancelled" in plain and " · refused" in plain
    refused = plain[plain.index(" · refused"):].split("\n\n")[0]
    assert "> " not in refused and "local brains" in refused


def test_the_trace_with_no_call_says_what_it_is_for():
    assert "no brain call yet" in panels.trace_text([], 60, None, now=0).plain


def test_the_f1_help_names_the_trace_and_how_to_give_it_a_key():
    plain = panels.help_text(100, None, "").plain
    assert ":trace" in plain and ":key F7 trace" in plain
