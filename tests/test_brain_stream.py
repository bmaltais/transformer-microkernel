"""The brains tell a sink what they do as they go (#33): the fake `claude`, a command that prints in pieces and a fake SSE server. What a call returns, when it
is cancelled and how it times out are the same with and without a sink."""
import json
import os
import sys
import threading
import time

import pytest
from fake_claude import alive
from fake_http import BREAK, CUT, PING, sse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import brains
from tmk.brains import BrainError, Cancelled, ClaudeBrain, CommandBrain, OpenAIBrain
from tmk.conversation import Conversation

SYSTEM = "You are a brain."


class Sink:
    """Collects (kind, text) as a transport tells them, from whatever thread."""

    def __init__(self):
        self.got, self.lock = [], threading.Lock()

    def __call__(self, kind, text):
        with self.lock:
            self.got.append((kind, text))

    def of(self, kind):
        return "".join(t for k, t in self.got if k == kind)


def delayed_cancel(delay):
    ev = threading.Event()
    threading.Timer(delay, ev.set).start()
    return ev


def until(cond, what, limit=5.0):
    end = time.monotonic() + limit
    while not cond():
        assert time.monotonic() < end, what
        time.sleep(0.02)


# ---- claude, one question per process --------------------------------------------------------------------------------------------------
def test_claude_asks_for_partial_messages_and_streams_thinking_and_text_once(fake):
    fake.script("the whole answer")
    sink, b = Sink(), fake.brain()
    assert b.ask(SYSTEM, "q", on_event=sink) == "the whole answer"
    assert "--include-partial-messages" in fake.starts()[0]["argv"]
    assert sink.of("thinking") == "thinking it over"
    assert sink.of("text") == "the whole answer"            # from the deltas; the `assistant` message that follows them is not told again
    assert sink.of("usage") == "12 in, 34 out, $0.012"
    assert [k for k, _ in sink.got][:2] == ["thinking", "text"]


def test_an_older_cli_that_sends_no_deltas_shows_its_assistant_message_once(fake, monkeypatch):
    monkeypatch.setenv("FAKE_NO_STREAM", "1")
    fake.script("one piece")
    sink = Sink()
    assert fake.brain().ask(SYSTEM, "q", on_event=sink) == "one piece"
    assert sink.of("text") == "one piece" and sink.of("thinking") == ""


def test_the_answer_is_the_same_with_and_without_a_sink_and_a_sink_that_raises_breaks_nothing(fake):
    fake.script("same answer", "same answer", "same answer")
    plain = fake.brain().ask(SYSTEM, "q")
    seen = []

    def angry(kind, text):
        seen.append(kind)
        raise RuntimeError("a broken sink")
    assert fake.brain().ask(SYSTEM, "q", on_event=Sink()) == plain == fake.brain().ask(SYSTEM, "q", on_event=angry) == "same answer"
    assert seen, "the sink was never called"


def test_a_failure_of_the_cli_is_the_same_error_with_a_sink(fake):
    sink = Sink()
    with pytest.raises(BrainError, match="exited 3: boom"):
        fake.brain().ask(SYSTEM, "CRASH", on_event=sink)
    with pytest.raises(BrainError, match="went wrong"):
        fake.brain().ask(SYSTEM, "BAD", on_event=sink)


def test_cancel_in_the_middle_of_an_answer_kills_the_group_and_what_came_is_kept(fake):
    sink, started = Sink(), time.monotonic()
    cancel = delayed_cancel(0.8)
    with pytest.raises(Cancelled):
        fake.brain().ask(SYSTEM, "MIDSTREAM SLEEP", on_event=sink, cancel=cancel)
    assert time.monotonic() - started < 3 and sink.of("text") == "half an ans"     # the CLI sent two lines, and was then cut
    pid = fake.child()
    until(lambda: not alive(pid), "the child of the CLI is still there")


def test_a_timeout_in_the_middle_of_an_answer_is_a_transport_error_as_ever(fake):
    sink = Sink()
    with pytest.raises(BrainError) as e:
        fake.brain(timeout=1).ask(SYSTEM, "MIDSTREAM", on_event=sink)
    assert str(e.value).startswith(brains.TRANSPORT) and "timed out" in str(e.value) and sink.of("text") == "half an ans"


def test_a_stream_that_ends_without_a_result_is_no_answer(tmp_path):
    exe = tmp_path / "claude"
    exe.write_text("#!/bin/sh\nread x\nprintf '%s\\n' '{\"type\":\"stream_event\",\"event\":{\"type\":\"content_block_delta\",\"delta\":{\"type\":\"text_delta\",\"text\":\"half\"}}}'\n")
    exe.chmod(0o755)
    sink = Sink()
    with pytest.raises(BrainError, match="sent no result"):
        ClaudeBrain("c", exe=str(exe), timeout=10).ask(SYSTEM, "q", on_event=sink)
    assert sink.of("text") == "half"


# ---- claude, a conversation: the process stays open between questions ------------------------------------------------------------------------
def test_a_conversation_streams_each_question_and_keeps_its_process(fake):
    fake.script("first answer", "second answer")
    brain, sink = fake.brain(), Sink()
    talk = Conversation(brain, lambda t: t, SYSTEM)
    assert talk.streams and brain.streams
    assert talk.ask(SYSTEM, "one", on_event=sink) == "first answer" and sink.of("text") == "first answer"
    sink.got.clear()
    assert talk.ask(SYSTEM, "two", on_event=sink) == "second answer" and sink.of("text") == "second answer"
    assert len(fake.starts()) == 1 and sink.of("thinking") == "thinking it over"
    talk.close()


def test_in_step_still_tells_a_stray_result_from_stream_lines_that_wait(fake):
    fake.script("answer")
    brain = fake.brain()
    talk = Conversation(brain, lambda t: t, SYSTEM)
    talk.ask(SYSTEM, "one", on_event=Sink())
    live = talk.process
    stream_line = json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "x"}}}).encode()
    live.lines.put(stream_line)
    live.lines.put(json.dumps({"type": "rate_limit_event"}).encode())
    assert live.in_step() and live.lines.empty()                  # lines that are not a result are dropped, the process is in step
    live.lines.put(stream_line)
    live.lines.put(json.dumps({"type": "result", "result": "stray"}).encode())
    assert not live.in_step()                                     # a result nobody asked for: the process is replaced
    talk.close()


def test_a_cancel_in_a_conversation_drops_the_process_and_the_next_question_starts_afresh(fake):
    fake.script("first", "second")
    brain, sink = fake.brain(), Sink()
    talk = Conversation(brain, lambda t: t, SYSTEM)
    cancel = delayed_cancel(0.8)
    with pytest.raises(Cancelled):
        talk.ask(SYSTEM, "MIDSTREAM", on_event=sink, cancel=cancel)
    assert sink.of("text") == "half an ans" and talk.process is None and talk.exchanges == []
    sink.got.clear()
    assert talk.ask(SYSTEM, "again", on_event=sink) == "second" and len(fake.starts()) == 2    # the cancelled line used up the first answer
    talk.close()


def test_a_timeout_in_a_conversation_is_a_transport_error_and_drops_the_process(fake):
    talk = Conversation(fake.brain(timeout=1), lambda t: t, SYSTEM)
    with pytest.raises(BrainError) as e:
        talk.ask(SYSTEM, "MIDSTREAM", on_event=Sink())
    assert str(e.value).startswith(brains.TRANSPORT) and talk.process is None
    talk.close()


# ---- a command brain -------------------------------------------------------------------------------------------------------------------------
PRINTER = r'''#!{python}
import sys, time
sys.stdin.read()
for piece in {pieces!r}:
    sys.stdout.buffer.write(piece)
    sys.stdout.buffer.flush()
    time.sleep(0.05)
{tail}
'''


def printer(tmp_path, pieces, tail=""):
    script = tmp_path / "printer.py"
    script.write_text(PRINTER.format(python=sys.executable, pieces=pieces, tail=tail))
    script.chmod(0o755)
    return CommandBrain("printer", str(script), timeout=10)


def test_a_command_brain_streams_what_it_prints_and_a_character_split_in_two_comes_whole(tmp_path):
    eacute = "é".encode()
    smile = "😀".encode()
    b = printer(tmp_path, [b"caf", eacute[:1], eacute[1:] + b" and ", smile[:2], smile[2:], b" done\n"])
    sink = Sink()
    assert b.ask(SYSTEM, "q", on_event=sink) == "café and 😀 done" == b.ask(SYSTEM, "q")
    assert sink.of("text") == "café and 😀 done\n" and "�" not in sink.of("text") and len(sink.got) >= 4


def test_a_split_escape_sequence_is_passed_on_as_it_came_and_cleaned_where_it_is_drawn(tmp_path):
    b = printer(tmp_path, [b"red \x1b[3", b"1mtext\x1b", b"[0m end"])
    sink = Sink()
    b.ask(SYSTEM, "q", on_event=sink)
    assert sink.of("text") == "red \x1b[31mtext\x1b[0m end"      # the transport tells what came; panels.clean() takes it out (tests/test_brain_trace.py)


def test_an_invalid_byte_is_a_replacement_character_in_the_sink_and_in_the_answer(tmp_path):
    b = printer(tmp_path, [b"a\xffb\n"])
    sink = Sink()
    assert b.ask(SYSTEM, "q", on_event=sink) == "a�b" and sink.of("text") == "a�b\n"


def test_a_command_that_fails_keeps_its_error_and_what_it_printed_shows(tmp_path):
    b = printer(tmp_path, [b"partial"], "sys.stderr.write('it broke'); sys.exit(4)")
    sink = Sink()
    with pytest.raises(BrainError, match="exited 4: it broke"):
        b.ask(SYSTEM, "q", on_event=sink)
    assert sink.of("text") == "partial"


def test_a_command_brain_cancelled_or_timed_out_in_the_middle_of_its_output():
    slow = CommandBrain("slow", "sh -c 'printf start; sleep 30 & wait'", timeout=10)
    sink, started = Sink(), time.monotonic()
    with pytest.raises(Cancelled):
        slow.ask(SYSTEM, "q", on_event=sink, cancel=delayed_cancel(0.6))
    assert time.monotonic() - started < 3 and sink.of("text") == "start"
    with pytest.raises(BrainError) as e:
        CommandBrain("slow", "sh -c 'printf start; sleep 30 & wait'", timeout=0.8).ask(SYSTEM, "q", on_event=sink)
    assert str(e.value).startswith(brains.TRANSPORT) and "timed out" in str(e.value)


def test_whatever_ends_a_command_early_the_whole_group_is_killed(tmp_path):
    """Not a cancel and not the deadline, which kill by themselves: something else raises in the wait loop, and the `finally` of `_run` still kills the group."""
    class Broken:
        def is_set(self):
            raise RuntimeError("the caller's event broke")
    pids = tmp_path / "pids"
    slow = CommandBrain("slow", f"sh -c 'echo $$ > {pids}; sleep 30 & echo $! >> {pids}; printf start; wait'", timeout=30)
    with pytest.raises(RuntimeError, match="event broke"):
        slow.ask(SYSTEM, "q", on_event=Sink(), cancel=Broken())
    shell, child = map(int, pids.read_text().split())

    def gone(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False
    until(lambda: gone(shell) and gone(child), "the shell and the sleep it started are still running")


def test_a_big_fast_output_is_returned_whole_and_told_in_bounded_pieces(tmp_path):
    big = "x" * 3_000_000
    script = tmp_path / "big.py"
    script.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.stdout.write({big!r})\n")
    script.chmod(0o755)
    sink = Sink()
    assert CommandBrain("big", str(script), timeout=20).ask(SYSTEM, "q", on_event=sink) == big
    assert sink.of("text") == big and max(len(t) for _, t in sink.got) <= 65536


# ---- an OpenAI-compatible server -------------------------------------------------------------------------------------------------------------
def brain(server, **kw):
    return OpenAIBrain("local", server.url, "m", **{"timeout": 5, **kw})


def test_a_sink_makes_the_request_a_stream_and_the_text_comes_as_it_is_sent(server):
    server.reply = lambda body: (200, sse("Hel", 0.05, "lo ", "wor", "ld"))
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "Hello world"
    assert server.seen[0]["body"]["stream"] is True and sink.of("text") == "Hello world" and len(sink.got) == 4


def test_without_a_sink_the_request_is_not_a_stream(server):
    assert brain(server).ask(SYSTEM, "q") == "pong" and server.seen[0]["body"]["stream"] is False


def test_reasoning_deltas_are_thinking_and_a_usage_chunk_is_told(server):
    server.reply = lambda body: (200, sse({"choices": [{"delta": {"reasoning_content": "hmm "}}]}, {"choices": [{"delta": {"reasoning": "ok"}}]}, "answer",
                                          {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                                          {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}}, done=False))
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "answer"
    assert sink.of("thinking") == "hmm ok" and sink.of("usage") == "9 in, 3 out"        # a finish_reason ends the answer as [DONE] does


def test_a_server_that_answers_a_stream_request_with_a_plain_completion_is_read_as_ever(server):
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "pong" and sink.got == []        # one piece, told by nobody: the gate shows the whole answer


@pytest.mark.parametrize("status", [400, 404, 405, 415, 422, 501])
def test_a_server_that_refuses_stream_is_asked_once_more_without_it_and_remembered(server, status):
    server.reply = lambda body: (status, {"error": "stream is not supported"}) if body["stream"] else (200, {"choices": [{"message": {"content": "plain"}}]})
    b, sink = brain(server), Sink()
    assert b.ask(SYSTEM, "q", on_event=sink) == "plain"
    assert [r["body"]["stream"] for r in server.seen] == [True, False]
    assert b.ask(SYSTEM, "q", on_event=sink) == "plain" and [r["body"]["stream"] for r in server.seen][2:] == [False]      # not asked to stream again


def test_another_error_status_is_not_retried(server):
    server.reply = (500, {"error": "down"})
    with pytest.raises(BrainError, match="HTTP 500"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())
    assert len(server.seen) == 1


def test_a_stream_that_ends_without_done_or_a_finish_reason_is_an_error_never_half_an_answer(server):
    server.reply = lambda body: (200, sse("half an ans", done=False))
    sink = Sink()
    with pytest.raises(BrainError, match="ended before the answer was complete") as e:
        brain(server).ask(SYSTEM, "q", on_event=sink)
    assert str(e.value).startswith(brains.TRANSPORT) and sink.of("text") == "half an ans"


def test_an_error_the_server_sends_inside_the_stream_is_an_error_without_the_key(server, monkeypatch):
    monkeypatch.setenv("LOCAL_KEY", "sk-secret-123")
    server.reply = lambda body: (200, sse("a", {"error": {"message": "bad key sk-secret-123"}}, done=False))
    with pytest.raises(BrainError) as e:
        brain(server, api_key_env="LOCAL_KEY").ask(SYSTEM, "q", on_event=Sink())
    assert "bad key ***" in str(e.value) and "sk-secret-123" not in str(e.value)


def test_events_split_over_reads_and_lines_that_are_not_data_are_handled(server):
    event = b'data: {"choices": [{"delta": {"content": "caf\xc3\xa9"}}]}\r\n\r\n'
    server.reply = lambda body: (200, [b": a comment\n", b"event: message\n", event[:30], 0.05, event[30:], b"data: [DONE]"])    # [DONE] with no blank line after it
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "café" and sink.of("text") == "café"


def test_an_empty_stream_is_an_empty_answer(server):
    server.reply = lambda body: (200, sse())
    with pytest.raises(BrainError, match="empty answer"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())


def test_the_size_limit_holds_for_a_stream_on_the_raw_bytes_and_on_the_text(server, monkeypatch):
    monkeypatch.setattr(brains, "MAX_RESPONSE_BYTES", 2000)
    server.reply = lambda body: (200, sse("x" * 3000))
    with pytest.raises(BrainError, match="over 2000 bytes"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())
    server.reply = lambda body: (200, sse(*(["y" * 100] * 30)))          # every event is small; only the assembled text is too long
    with pytest.raises(BrainError, match="over 2000 bytes"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())


def test_cancel_in_the_middle_of_a_stream_cuts_the_socket_at_once(server):
    server.reply = lambda body: (200, [*sse("half", done=False), 10.0])
    sink, started = Sink(), time.monotonic()
    with pytest.raises(Cancelled):
        brain(server, timeout=20).ask(SYSTEM, "q", on_event=sink, cancel=delayed_cancel(0.6))
    assert time.monotonic() - started < 3 and sink.of("text") == "half"


def test_the_deadline_in_the_middle_of_a_stream_is_a_transport_timeout(server):
    server.reply = lambda body: (200, [*sse("half", done=False), 10.0])
    started = time.monotonic()
    with pytest.raises(BrainError) as e:
        brain(server, timeout=1).ask(SYSTEM, "q", on_event=Sink())
    assert time.monotonic() - started < 4 and str(e.value).startswith(brains.TRANSPORT) and "timed out" in str(e.value)


@pytest.mark.parametrize("chunked", [False, True], ids=["http10", "http11-chunked"])
@pytest.mark.parametrize("how", ["cancel", "timeout", "timeout-while-it-talks"])
def test_cancel_and_the_deadline_cut_the_connection_and_the_server_sees_it(server, chunked, how, monkeypatch):
    """HTTP/1.0 and `Connection: close` answers make http.client forget `conn.sock` after the headers: the brain shuts down the socket it connected.
    The last case never goes quiet, so the socket's own timeout never fires and the silence limit never runs out: only the cap on one answer ends it."""
    monkeypatch.setattr(brains, "MAX_ANSWER", 1.0)
    server.chunked, server.reply = chunked, lambda body: (200, [*sse("half", done=False), *(PING if how.endswith("talks") else [CUT])])
    sink, started = Sink(), time.monotonic()
    with pytest.raises(Cancelled if how == "cancel" else BrainError) as e:
        brain(server, timeout=20 if how == "cancel" else 1).ask(SYSTEM, "q", on_event=sink, cancel=delayed_cancel(0.6) if how == "cancel" else None)
    assert server.cut.wait(3), "the server never saw the connection cut: it would go on generating"
    assert time.monotonic() - started < 4 and sink.of("text") == "half"
    assert how == "cancel" or (str(e.value).startswith(brains.TRANSPORT) and "timed out" in str(e.value))


def test_a_server_that_holds_the_connection_open_after_done_does_not_hold_the_answer(server):
    server.reply = lambda body: (200, [*sse("whole"), CUT])
    started = time.monotonic()
    assert brain(server, timeout=20).ask(SYSTEM, "q", on_event=Sink()) == "whole" and time.monotonic() - started < 3
    assert server.cut.wait(3), "the connection (and its fd) was left open after the answer"


@pytest.mark.parametrize("chunked", [False, True], ids=["http10", "http11-chunked"])
def test_a_finished_answer_stands_when_only_the_end_of_the_connection_is_missing(server, chunked):
    done = [{"choices": [{"delta": {"content": "whole"}, "finish_reason": "stop"}]}]
    server.chunked, server.reply = chunked, lambda body: (200, [*sse(*done, done=False), *PING])
    started = time.monotonic()
    assert brain(server, timeout=1).ask(SYSTEM, "q", on_event=Sink()) == "whole"          # the deadline passes: usage may follow a finish_reason, nothing did
    assert 0.8 < time.monotonic() - started < 4 and server.cut.wait(3)


def test_a_finished_answer_stands_when_the_connection_breaks_before_done(server):
    server.chunked = True
    server.reply = lambda body: (200, [*sse({"choices": [{"delta": {"content": "whole"}, "finish_reason": "stop"}]}, done=False), BREAK])
    assert brain(server).ask(SYSTEM, "q", on_event=Sink()) == "whole"
    server.reply = lambda body: (200, [*sse("half", done=False), BREAK])                  # no finish_reason: that is still an error
    with pytest.raises(BrainError, match="cannot reach it"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())


@pytest.mark.parametrize("chunked", [False, True], ids=["http10", "http11-chunked"])
def test_a_finish_reason_on_every_chunk_is_no_proof_of_a_whole_answer(server, chunked, monkeypatch):
    monkeypatch.setattr(brains, "MAX_ANSWER", 0.6)    # the pings after it are signs of life: the cap on one answer ends it
    part = lambda text: {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
    server.chunked, server.reply = chunked, lambda body: (200, [*sse(part("half "), part("an "), done=False), *PING])
    with pytest.raises(BrainError, match="timed out"):
        brain(server, timeout=0.6).ask(SYSTEM, "q", on_event=Sink())
    server.reply = lambda body: (200, sse(part("a whole "), part("answer")))
    assert brain(server).ask(SYSTEM, "q", on_event=Sink()) == "a whole answer"


def test_an_error_in_a_stream_is_told_at_once_though_the_connection_stays_open(server):
    server.reply = lambda body: (200, [*sse("a", {"error": {"message": "out of memory"}}, done=False), *PING])
    started = time.monotonic()
    with pytest.raises(BrainError, match="out of memory"):
        brain(server, timeout=5).ask(SYSTEM, "q", on_event=Sink())
    assert time.monotonic() - started < 2


def test_a_line_that_comes_in_many_small_pieces_is_not_copied_for_each():
    sse_, started = brains._SSE(None), time.process_time()
    for _ in range(150_000):
        sse_.feed(b"0123456789")
    assert time.process_time() - started < 2 and len(sse_._held) == 1_500_000


def test_a_stream_of_many_small_events_is_no_oversized_answer(server):
    """About 280 bytes of events per token: 10,000 of them are 2.8 MB on the wire and 10,000 characters of answer."""
    pad = "p" * 190
    one = b"data: " + json.dumps({"id": "x", "model": "m", "choices": [{"index": 0, "delta": {"content": "t"}, "pad": pad}]}).encode() + b"\n\n"
    assert 270 < len(one) < 290
    server.reply = lambda body: (200, [one * 10_000, b"data: [DONE]\n\n"])
    assert brain(server).ask(SYSTEM, "q", on_event=Sink()) == "t" * 10_000


def test_the_limits_hold_for_thinking_a_long_line_and_a_long_event(server, monkeypatch):
    monkeypatch.setattr(brains, "MAX_RESPONSE_BYTES", 2000)
    server.reply = lambda body: (200, sse(*([{"choices": [{"delta": {"reasoning_content": "z" * 100}}]}] * 30), "ok"))
    with pytest.raises(BrainError, match="over 2000 bytes"):          # thinking counts with the text
        brain(server).ask(SYSTEM, "q", on_event=Sink())
    server.reply = lambda body: (200, [b": " + b"c" * 3000, 0.01, b"\n"])        # a line with no end
    with pytest.raises(BrainError, match="over 2000 bytes"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())
    server.reply = lambda body: (200, [b"data: x\n" * 400, b"\n"])               # an event that never closes
    with pytest.raises(BrainError, match="over 2000 bytes"):
        brain(server).ask(SYSTEM, "q", on_event=Sink())


def test_the_key_is_replaced_before_an_error_text_is_cut(server, monkeypatch):
    key = "sk-" + "k" * 40
    monkeypatch.setenv("LOCAL_KEY", key)
    server.reply = lambda body: (200, sse({"error": {"message": "x" * 180 + key}}, done=False))
    with pytest.raises(BrainError) as e:
        brain(server, api_key_env="LOCAL_KEY").ask(SYSTEM, "q", on_event=Sink())
    assert "kkkk" not in str(e.value) and "x" * 180 + "***" in str(e.value)
    server.reply = (500, {"error": "y" * 180 + key})
    with pytest.raises(BrainError, match="HTTP 500") as e:
        brain(server, api_key_env="LOCAL_KEY").ask(SYSTEM, "q")
    assert "kkkk" not in str(e.value) and "y" * 180 + "***" in str(e.value)


def test_a_refusal_of_stream_is_remembered_only_when_the_plain_request_worked_and_shares_the_cap(server, monkeypatch):
    server.reply = lambda body: (400, {"error": "no"}) if body["stream"] else (500, {"error": "down"})
    b = brain(server)
    with pytest.raises(BrainError, match="HTTP 500"):
        b.ask(SYSTEM, "q", on_event=Sink())
    assert b.sse                                                    # the server was down, not unable to stream
    server.hold = 0.8
    monkeypatch.setattr(brains, "MAX_ANSWER", 1.0)
    b = brain(server, timeout=1)
    server.reply = lambda body: (400, {"error": "no"}) if body["stream"] else (200, {"choices": [{"message": {"content": "late"}}]})
    started = time.monotonic()
    with pytest.raises(BrainError, match="over the 1 s limit"):    # 0.8 s for the first request leaves 0.2 s of the one second for the retry (each is silent for less than the timeout)
        b.ask(SYSTEM, "q", on_event=Sink())
    assert time.monotonic() - started < 1.6 and b.sse


@pytest.mark.parametrize("odd", [{"choices": 5}, {"choices": "x"}, {"choices": [5, None, {"delta": 3}]}, {"usage": {"prompt_tokens": float("inf"), "completion_tokens": float("nan")}},
                                 {"usage": 7}, {"error": 5}])
def test_odd_server_data_is_ignored_and_the_answer_stands(server, odd):
    server.reply = lambda body: (200, sse("fine", odd))
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "fine" and sink.of("text") == "fine" and sink.of("usage") == ""


def test_a_deeply_nested_event_is_ignored(server):
    server.reply = lambda body: (200, [b"data: " + b"[" * 100_000 + b"\n\n", *sse("fine")])
    assert brain(server).ask(SYSTEM, "q", on_event=Sink()) == "fine"


def test_a_plain_answer_of_the_wrong_shape_and_a_crash_in_the_reader_are_brain_errors(server, monkeypatch):
    server.reply = (200, {"choices": 5})
    with pytest.raises(BrainError, match="not a chat completion"):
        brain(server).ask(SYSTEM, "q")
    monkeypatch.setattr(brains._SSE, "feed", lambda self, chunk: 1 / 0)
    server.reply = lambda body: (200, sse("a"))
    with pytest.raises(BrainError, match="cannot read its answer .*ZeroDivisionError") as e:
        brain(server).ask(SYSTEM, "q", on_event=Sink())
    assert not str(e.value).startswith(brains.TRANSPORT)


def test_one_of_reasoning_and_reasoning_content_is_shown(server):
    server.reply = lambda body: (200, sse({"choices": [{"delta": {"reasoning_content": "same", "reasoning": "same"}}]}, "a"))
    sink = Sink()
    assert brain(server).ask(SYSTEM, "q", on_event=sink) == "a" and sink.of("thinking") == "same"


def test_a_conversation_with_an_http_brain_streams_and_records_the_answer(server):
    server.reply = lambda body: (200, sse("one"))
    talk, sink = Conversation(brain(server), lambda t: t, SYSTEM), Sink()
    assert talk.ask(SYSTEM, "q1", on_event=sink) == "one" and sink.of("text") == "one" and len(talk.exchanges) == 1


def test_a_brain_written_before_sinks_keeps_its_signature(fake):
    class Old(brains.Brain):
        def _call(self, system, prompt, images, cancel):
            return "old " + prompt
    old = Old("old")
    assert not old.streams and old.ask(SYSTEM, "q") == "old q"
    talk = Conversation(old, lambda t: t, SYSTEM)
    assert not talk.streams and talk.ask(SYSTEM, "q") == "old q"
