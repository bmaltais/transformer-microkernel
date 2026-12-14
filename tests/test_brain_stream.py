"""The brains tell a sink what they do as they go (#33): the fake `claude`, a command that prints in pieces and a fake SSE server. What a call returns, when it
is cancelled and how it times out are the same with and without a sink."""
import json
import os
import sys
import threading
import time

import pytest
from fake_claude import alive
from fake_http import sse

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
