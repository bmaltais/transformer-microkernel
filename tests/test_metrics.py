"""tmk.metrics.Metrics: what a stats panel shows, from the cockpit's events. A fake cockpit; no engine."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tmk.metrics import Metrics, command_names  # noqa: E402


class Fake:
    """events(), subscribe() and telemetry() of a Cockpit; emit() is what its _emit does."""

    def __init__(self):
        self.log, self.subs, self.tel, self.n, self.turn = [], [], {"context_tokens": 0, "tok_s": 0}, 0, 0
        self.on_events = None   # called inside events(): an event that lands between the replay and the subscription

    def events(self):
        snap = list(self.log)
        if self.on_events:
            self.on_events()
        return snap

    def subscribe(self, fn):
        self.subs.append(fn)
        return lambda: self.subs.remove(fn) if fn in self.subs else None

    def telemetry(self):
        if isinstance(self.tel, Exception):
            raise self.tel
        return dict(self.tel)

    def emit(self, type_, **f):
        self.n += 1
        if type_ == "input":
            self.turn += 1
        ev = {"id": self.n, "turn": self.turn, "type": type_, **f}
        self.log.append(ev)
        for fn in list(self.subs):
            fn(ev)

    def turn_of(self, text, *events, seconds=0.5, ok=True, ctx=None, tok_s=0):
        """input, the events as (type, fields), done; telemetry shows ctx at the end of the turn."""
        self.emit("input", text=text)
        for t, f in events:
            self.emit(t, **f)
        if ctx is not None:
            self.tel = {"context_tokens": ctx, "tok_s": tok_s}
        self.emit("done", ok=ok, cancelled=False, seconds=seconds)


def out(cmd, tokens=0, seconds=0, text="x"):
    return ("output", {"text": text, "cmd": cmd, "tokens": tokens, "seconds": seconds})


def test_turn_kinds_counts_and_the_share_of_local_turns():
    ck = Fake()
    m = Metrics(ck, clock=lambda: 100.0)
    ck.turn_of("ls", out("ls", 10, 0.2), ctx=10, tok_s=50)
    ck.turn_of(":stats", out(":stats"))                                    # meta line
    ck.turn_of("curl x", out("curl https://x"))
    ck.turn_of("boot", out("startup"))
    ck.turn_of("bad line")                                                 # refused before any output
    ck.turn_of("what is up", ("status", {"text": "claude is working", "working": True, "brain": "claude", "step": 1}),
               ("say", {"text": "hi", "brain": "claude"}), out("echo hi", 4, 0.1), seconds=3.0)
    ck.turn_of("reflex", ("status", {"text": "r", "working": True, "brain": "reflex", "reflex": True}),
               ("say", {"text": "hi", "brain": "memory"}), out("cat f", 4, 0.1))
    s = m.snapshot()
    assert s["turns"] == {"local": 2, "brain": 1, "other": 4, "local_pct": 67}
    assert [x["kind"] for x in s["series"]] == ["local", "other", "other", "other", "other", "brain", "local"]
    assert s["series"][0] == {"t": 100.0, "turn": 1, "label": "ls", "tokens": 10, "seconds": 0.5, "kind": "local",
                              "ok": True, "cancelled": False}
    assert s["brain_seconds"] == 3.0
    json.dumps(s)


def test_tokens_take_the_larger_of_the_events_and_the_context_growth():
    ck = Fake()
    m = Metrics(ck)
    ck.turn_of("a", out("build roll", 0, 0), ctx=500, tok_s=70)            # a build reports 0 but grows the context
    ck.turn_of("b", out("ls", 40, 1), ctx=520, tok_s=30)                   # the event says more than the growth
    ck.turn_of("c", out("ls", 5, 1), ctx=100, tok_s=99)                    # a session refresh: no growth, not negative
    s = m.snapshot()
    assert [x["tokens"] for x in s["series"]] == [500, 40, 5] and s["tokens"] == 545
    assert [x["tok_s"] for x in s["speed"]] == [30, 99]                    # the build had no tokens in its events: no speed
    ck.tel = RuntimeError("engine is being replaced")
    ck.turn_of("d", out("ls", 7, 1))
    ck.tel = {}                                                            # lacks every key
    ck.turn_of("e", out("ls", 8, 1))
    assert [x["tokens"] for x in m.snapshot()["series"]][-2:] == [7, 8]


def test_latency_names_the_stages_and_times_host_composed_lines_by_the_turn():
    # a naive split: quotes are not read
    assert command_names("cat f | wc ;ls -l") == "cat|wc;ls" and command_names("echo 'a;b'") == "echo;b'"
    assert len(command_names("x;" * 50)) == 40
    ck = Fake()
    m = Metrics(ck)
    ck.turn_of("1", out("cat f|wc", 100, 2.0))
    ck.turn_of("2", out("cat f | wc", 100, 4.0))
    ck.turn_of("3", out("cat f | wc", 100, 6.0))
    ck.turn_of("4", out("ls -al", 0, 0), seconds=0.25)                     # the host composes it: the turn's own time
    ck.turn_of("5", out("a", 0, 0), out("b", 0, 0), seconds=0.9)           # two outputs: no guess
    ck.turn_of("6", out("curl x", 0, 0), seconds=0.9)
    lat = m.snapshot()["latency"]
    assert lat[0] == {"cmd": "cat|wc", "runs": 3, "last": 6.0, "p50": 4.0, "max": 6.0, "tokens": 300}
    assert lat[1]["cmd"] == "ls" and lat[1]["last"] == 0.25 and len(lat) == 2


def test_memory_is_bounded():
    ck = Fake()
    m = Metrics(ck)
    for i in range(130):
        ck.turn_of(f"t{i}", out(f"c{i} x", 1, 0.1), ctx=i * 10, tok_s=1)
    for _ in range(60):
        ck.turn_of("same", out("same", 1, 0.1))
    s = m.snapshot()
    assert len(s["series"]) == 120 and len(s["speed"]) == 120 and len(s["latency"]) == 20 and len(m._cmds) == 131 <= 200
    assert s["latency"][0]["cmd"] == "same" and s["latency"][0]["runs"] == 60 and len(m._cmds["same"]["times"]) == 50
    for i in range(300):
        ck.turn_of("n", out(f"n{i}", 1, 0.1))
    assert len(m._cmds) == 200 and "n299" in m._cmds and "same" not in m._cmds   # the least recently run goes first


def test_replay_then_live_loses_and_doubles_nothing():
    ck = Fake()
    ck.turn_of("old", out("ls", 3, 0.1), ctx=3)
    ck.emit("input", text="open")                                          # a turn still running when the frontend opens
    ck.emit("output", text="x", cmd="cat f", tokens=2, seconds=0.2)

    def race():                      # lands after the snapshot was taken, before the replay is over: seen live and replayed once
        ck.on_events = None
        ck.emit("output", text="y", cmd="ls", tokens=1, seconds=0.1)
        ck.emit("done", ok=True, cancelled=False, seconds=1.0)
    ck.on_events = race
    m = Metrics(ck)
    ck.turn_of("new", out("pwd", 1, 0.1))
    s = m.snapshot()
    assert [x["label"] for x in s["series"]] == ["old", "open", "new"] and s["turns"]["local"] == 3
    assert s["series"][1]["tokens"] == 3 and {r["cmd"]: r["runs"] for r in s["latency"]} == {"ls": 2, "cat": 1, "pwd": 1}
    for ev in ck.log:
        m._process(ev, live=True)                                          # the same events again: nothing changes
    assert m.snapshot() == s
    m.close()
    ck.turn_of("after close", out("ls", 1, 1))
    assert len(m.snapshot()["series"]) == 3 and ck.subs == []


def test_odd_events_never_raise_and_replayed_turns_use_events_only():
    ck = Fake()
    ck.log += [{"id": 1, "type": "input"}, {"id": 2, "type": "output", "cmd": None, "tokens": "x", "seconds": None},
               {"id": 3, "type": "output", "cmd": ["ls"], "seconds": 2}, {"id": 4, "type": "status", "working": True},
               {"id": 5, "type": ["done"]}, {"id": 6, "type": "done"}, {"type": "done"}, "junk", {"id": 7, "type": "output", "cmd": "ls"}]
    ck.n = 9
    ck.tel = RuntimeError("never read for a replayed turn")
    m = Metrics(ck)
    ck.subs[0]({"id": 99})
    ck.subs[0](None)
    s = m.snapshot()
    assert [x["kind"] for x in s["series"]] == ["other"] and s["series"][0]["label"] == "" and s["speed"] == []


def test_a_line_beside_a_waiting_turn_is_a_short_turn_of_its_own_and_its_done_does_not_end_the_waiting_one():
    ck = Fake()
    m = Metrics(ck, clock=lambda: 100.0)
    ck.emit("input", text="ask something")
    ck.emit("status", text="b is working", working=True, brain="b", step=1)
    ck.emit("input", text="ls", beside=True)                                 # the user's line, while the brain is asked
    ck.emit("output", text="a", cmd="ls", tokens=10, seconds=0.2, beside=True)
    ck.emit("done", ok=True, cancelled=False, seconds=0.2, beside=True)
    assert m.snapshot()["turns"]["local"] == 1 and m.snapshot()["turns"]["brain"] == 0      # the line beside counted, the waiting turn is still open
    ck.emit("output", text="b", cmd="echo hi", tokens=4, seconds=0.1)
    ck.emit("done", ok=True, cancelled=False, seconds=3.0)
    s = m.snapshot()
    assert s["turns"] == {"local": 1, "brain": 1, "other": 0, "local_pct": 50} and [x["label"] for x in s["series"]] == ["ls", "ask something"]
    assert {r["cmd"] for r in s["latency"]} == {"ls", "echo"}
