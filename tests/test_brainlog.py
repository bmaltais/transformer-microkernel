"""tmk/brainlog.py: the ring of the last brain calls behind the calls app (/sys/calls.json). No cockpit, no brain: bounds, copies, threads."""
import os
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import brainlog as B
from tmk.brainlog import BrainLog


def test_a_call_keeps_what_it_was_asked_and_the_request_line_is_the_users():
    log = BrainLog()
    cid = log.open("claude", "turn", 4, "Layers of this system\nmore\n\nRecent turns:\nuser: hi\n\nRequest: make me\na tool")
    (c,) = log.snapshot()
    assert (c.id, c.turn, c.label, c.brain, c.status) == (cid, 4, "turn", "claude", "running")
    assert c.asked == "make me" and c.sent > 40                      # the first line of what follows the last "Request: "
    assert B.request_line("no marker here\nsecond") == "no marker here" and B.request_line("") == ""


def test_a_parsed_answer_with_more_actions_than_are_kept_says_how_many_more():
    log = BrainLog()
    cid = log.open("b", "turn", 1, "Request: x")
    log.finish(cid, "ok", say="s", actions=[("run", f"cmd{n}") for n in range(B.KEEP_ACTIONS + 5)])
    (c,) = log.snapshot()
    assert len(c.actions) == B.KEEP_ACTIONS and c.actions_more == 5


def test_a_step_is_looked_at_only_for_a_turn_that_has_a_call_and_shows_a_line_scrubbed_before_it_is_cut():
    log = BrainLog()
    assert not log.watches(1) and not log.watches(0)
    log.refused("b", "turn", 1, "no")
    assert not log.watches(1)                                         # a refused call keeps no steps
    log.open("b", "turn", 2, "Request: x")
    assert log.watches(2) and not log.watches(1) and not log.watches(0)
    hide = lambda t: t.replace("SECRET" * 20, "[secret]")
    assert B.shown("\n  " + "x" * 190 + "SECRET" * 20 + "\nmore", hide) == "x" * 190 + "[secret]"          # a cut at 200 would have left part of it
    assert len(B.shown("y" * 5000, hide)) == B.PREVIEW


def test_the_request_of_a_prompt_is_what_follows_its_last_request_block():
    assert B.request_of(f"Recent turns:\nuser: x\n\n{B.REQUEST}one\ntwo") == "one\ntwo"
    assert B.request_of(f"{B.REQUEST}typed {B.REQUEST}inside") == f"typed {B.REQUEST}inside"
    assert B.request_of("a prompt that is not the cockpit's") == "a prompt that is not the cockpit's"


def test_the_ring_keeps_the_last_calls_and_ids_do_not_repeat():
    log = BrainLog(keep=3)
    ids = [log.open("b", "turn", n, f"Request: {n}") for n in range(1, 6)]
    assert [c.turn for c in log.snapshot()] == [3, 4, 5] and ids == [1, 2, 3, 4, 5]
    log.event(ids[0], "text", "late")        # a call that fell off is no error
    log.step(1, "ok", "run x")               # nor a step of its turn


def test_a_tail_is_bounded_and_says_what_fell_off_and_a_stream_of_small_pieces_is_not_quadratic():
    log = BrainLog()
    cid = log.open("b", "turn", 1, "Request: x")
    began = time.monotonic()
    for _ in range(200_000):
        log.event(cid, "text", "012345678 ")      # a space ends each piece: a running snapshot holds back the last unfinished word
        log.event(cid, "thinking", "a ")
    (c,) = log.snapshot()
    assert len(c.text) <= 2 * B.TEXT_CHARS and len(c.thinking) <= 2 * B.THINK_CHARS
    assert c.text_cut + len(c.text) == 2_000_000 and c.thinking_cut + len(c.thinking) == 400_000     # nothing lost but the front
    assert time.monotonic() - began < 6, "appending took time in proportion to the whole stream"


def test_steps_and_actions_are_capped_and_a_line_is_one_line():
    log = BrainLog()
    cid = log.open("b", "turn", 7, "Request: x")
    for n in range(B.KEEP_STEPS + 5):
        log.step(7, "ok", f"run {n}\nsecond line", "0.1 s")
    log.finish(cid, B.OK, "raw", say="hello\nthere", actions=[("run", f"cmd{n}") for n in range(30)])
    (c,) = log.snapshot()
    assert len(c.steps) == B.KEEP_STEPS and c.steps_cut == 5 and c.steps[0][1] == "run 5" and c.steps[-1] == ("ok", f"run {B.KEEP_STEPS + 4}", "0.1 s")
    assert c.say == "hello" and len(c.actions) == B.KEEP_ACTIONS and c.parsed
    log.step(0, "ok", "outside a turn")
    assert len(log.snapshot()[0].steps) == B.KEEP_STEPS


def test_a_step_goes_to_the_newest_call_of_its_turn_and_not_to_a_refused_one():
    log = BrainLog()
    a, b = log.open("x", "turn", 1, "Request: a"), log.open("y", "turn", 1, "Request: b")
    log.refused("z", "turn", 1, "policy says no")
    log.open("w", "turn", 2, "Request: c")
    log.step(1, "err", "boom")
    calls = {c.id: c for c in log.snapshot()}
    assert calls[a].steps == [] and calls[b].steps == [("err", "boom", "")]
    assert [c.steps for c in log.snapshot() if c.status == B.REFUSED] == [[]]


def test_a_refused_call_has_no_prompt_and_a_finished_call_ignores_late_pieces():
    log = BrainLog()
    log.refused("claude", "turn", 3, "dev: remote brains are off")
    cid = log.open("b", "turn", 3, "Request: x")
    log.event(cid, "text", "part")
    log.finish(cid, B.FAILED, "", "claude: exited 3")
    log.event(cid, "text", "after the end")      # a reader thread that drains after a kill
    log.finish(cid, B.OK, "again")
    refused, call = log.snapshot()
    assert (refused.status, refused.asked, refused.sent, refused.error) == (B.REFUSED, "", 0, "dev: remote brains are off")
    assert (call.status, call.text, call.error) == (B.FAILED, "part", "claude: exited 3")


def test_the_answer_fills_the_text_only_when_no_transport_streamed_it():
    log = BrainLog()
    a, b = log.open("x", "turn", 1, "Request: a"), log.open("y", "turn", 1, "Request: b")
    log.event(b, "text", "streamed")
    log.finish(a, B.OK, "whole answer")
    log.finish(b, B.OK, "whole answer")
    first, second = log.snapshot()
    assert (first.text, second.text) == ("whole answer", "streamed") and not first.parsed


def test_usage_is_one_short_line_and_an_unknown_kind_is_ignored():
    log = BrainLog()
    cid = log.open("b", "turn", 1, "Request: a")
    before = log.version
    log.event(cid, "usage", "12 in, 34 out\nsecond")
    log.event(cid, "nonsense", "x")
    log.event(cid, "text", 5)
    assert log.snapshot()[0].usage == "12 in, 34 out" and log.version == before + 1


def test_a_snapshot_is_a_copy_and_clear_empties_the_ring_and_moves_the_version():
    log = BrainLog()
    cid = log.open("b", "turn", 1, "Request: a")
    log.step(1, "ok", "run a")
    snap = log.snapshot()
    snap[0].steps.append(("ok", "added by a reader", ""))
    snap[0].text = "changed"
    assert log.snapshot()[0].steps == [("ok", "run a", "")] and log.snapshot()[0].text == ""
    assert log.live
    log.finish(cid, B.OK, "x")
    assert not log.live
    v = log.version
    log.clear()
    assert log.snapshot() == [] and log.version > v
    log.event(cid, "text", "a call that was cleared away")      # nothing comes back
    assert log.snapshot() == []


def test_threads_write_while_the_reader_takes_snapshots_and_a_snapshot_is_never_torn():
    log, stop, bad = BrainLog(), threading.Event(), []

    def writer(n):
        for i in range(300):
            cid = log.open("b", "turn", n, f"Request: {i}")
            for _ in range(5):
                log.event(cid, "text", "x" * 50)
                log.step(n, "ok", "run", "1 s")
            log.finish(cid, B.OK, "", say="s")

    def reader():
        while not stop.is_set():
            for c in log.snapshot():
                if c.status == B.OK and not (c.parsed and len(c.steps) <= B.KEEP_STEPS and len(c.text) % 50 == 0):
                    bad.append(c)
    r, ws = threading.Thread(target=reader), [threading.Thread(target=writer, args=(n,)) for n in range(1, 5)]
    r.start()
    for w in ws:
        w.start()
    for w in ws:
        w.join(30)
    stop.set()
    r.join(5)
    assert not bad and len(log.snapshot()) == B.KEEP_CALLS


def test_an_action_is_shown_by_what_it_works_on():
    act = lambda kind, **args: B.action_line(SimpleNamespace(kind=kind, args=args))
    assert act("run", cmd="ls -al") == ("run", "ls -al") and act("build", name="rev", source="int rev() {}") == ("build", "rev")
    assert act("fetch", url="http://x/") == ("fetch", "http://x/") and act("odd", other="v") == ("odd", "v") and act("none") == ("none", "")


def _fragments(secret, n=6):
    return [secret[i:i + n] for i in range(len(secret) - n + 1)]


def test_a_vendor_key_streamed_in_small_pieces_never_shows_even_in_part_while_it_arrives_or_after():
    from tmk.security import Vault
    key = "gh" + "p_" + "aZ3bY4cX5dW6" * 3
    log = BrainLog(Vault(env={}).scrub)
    cid = log.open("b", "turn", 1, "Request: a")
    shown = []
    for piece in [f"the key is {key} and then more text"[i:i + 3] for i in range(0, len(key) + 40, 3)]:
        log.event(cid, "text", piece)
        log.event(cid, "thinking", piece)
        shown += [c.text + c.thinking for c in log.snapshot()]
    log.finish(cid, B.OK)
    shown += [c.text + c.thinking for c in log.snapshot()]
    assert not [t for t in shown for f in _fragments(key) if f in t]
    assert "the key is [secret-" in shown[-1] and shown[-1].count("[secret-") == 2


def test_a_key_the_front_cut_goes_through_and_a_private_key_block_still_open_leave_no_part_in_the_tail():
    from tmk.security import Vault
    key = "gh" + "p_" + "aZ3bY4cX5dW6" * 3
    body = "".join(f"MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj{n:04d}AgEAAoIBAQC\n" for n in range(120))
    pem = f"-----BEGIN PRIVATE KEY-----\n{body}-----END PRIVATE KEY-----\n"
    log = BrainLog(Vault(env={}).scrub)
    cid = log.open("b", "turn", 1, "Request: a")
    stream = "x " * (B.TEXT_CHARS - 10) + key + " " + pem + "y " * 10
    seen = []
    for i in range(0, len(stream), 211):
        log.event(cid, "text", stream[i:i + 211])
        seen.append(log.snapshot()[0].text)
    log.finish(cid, B.OK)
    seen.append(log.snapshot()[0].text)
    assert not [t for t in seen if "MIIEvQ" in t or "0099AgEA" in t or any(f in t for f in _fragments(key))]
    assert "[secret-" in seen[-1] and len(seen[-1]) <= 2 * B.TEXT_CHARS + 100
