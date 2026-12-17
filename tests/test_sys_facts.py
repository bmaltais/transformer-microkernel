"""OS facts are read-only files /sys/NAME.json (step 9b of the host-to-OS plan): a line reads them (`cat /sys/telemetry.json | json - tok_s`) and an app binds them as `tmk.NAME`, or
binds the text of any file as "/PATH". A real cockpit on a real engine with a scratch state and no brain."""
import json
import os
import re
import shutil
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_desktop_cockpit import texts, wait_for

from tmk import apps as A
from tmk import uifiles
from tmk.apps import FACT_SOURCES
from tmk.gate import Gate
from tmk.runtime import Held
from tmk.security import Trust

REAL = Path.home() / ".local" / "share" / "tmk-os" / "default" / "ui.tmk"


def say(ck, text):
    ck.submit(text)
    return (texts(ck) or [""])[-1].strip()


def window_text(ck, wid):
    w = next(w for w in ck.desktop.snapshot()["windows"] if w["win"] == wid)
    return [b.get("text") for b in w["frame"]["blocks"]]


def shown(ck, name, expr, data, tick=250):
    """Open an app that shows `expr` of the bound `data` and tick it once; (the window id, its trust mark)."""
    ck.desktop.ui.put_app(name, {"title": name, "data": data, "tick": tick, "view": [{"type": "text", "text": expr}]}, "user")
    return ck.desktop.open(name)


def test_the_facts_are_the_ones_apps_can_bind(ck):
    assert [f"tmk.{n}" for n in ck.facts.names] == sorted(FACT_SOURCES)


def test_a_line_reads_a_fact_as_json_and_json_picks_a_field(ck):
    assert re.fullmatch(r"[0-9.e+-]+", say(ck, "cat /sys/telemetry.json | json - tok_s")), texts(ck, "error")
    assert float(say(ck, "cat /sys/telemetry.json | json - idle")) >= 0
    for name in ck.facts.names:
        text = say(ck, f"cat /sys/{name}.json")
        assert text.startswith(("{", "[")) and (json.loads(text) == ck.facts.read(name, False)[0] or name in ("telemetry", "stats", "layers", "apps", "engines")), (name, text[:80])
    assert "telemetry.json" in say(ck, "ls /sys").split()


def test_a_fact_is_read_only_and_writing_it_changes_nothing(ck):
    ck.submit("echo 1 > /sys/telemetry.json")
    assert json.loads(say(ck, "cat /sys/telemetry.json"))["tools"] is not None


def test_idle_counts_from_the_last_line_or_click(ck):
    ck.submit("echo hi")
    ck._last_act -= 100
    assert 99 < ck.facts.read("telemetry", False)[0]["idle"] < 110
    ck.facts.forget()
    assert float(say(ck, "cat /sys/telemetry.json | json - idle")) < 5      # (the line that reads it is a typed line too)


def test_an_app_binds_tmk_names_and_the_owners_apps_draw(ck, tmp_path):
    from test_desktop import H

    from tmk import userfs as U
    from tmk.uilayer import UILayer
    wid = shown(ck, "tele", "=str(t.tools) + ' ' + str(len(b.brains)) + ' ' + str(s.turns.local)", {"t": "tmk.telemetry", "b": "tmk.brains", "s": "tmk.stats"})
    assert wait_for(lambda: window_text(ck, wid)[0] not in (None, ""), 3), window_text(ck, wid)
    if not REAL.exists():
        pytest.skip("no state dir of the owner here")
    (tmp_path / "owner").mkdir()
    shutil.copy(REAL, tmp_path / "owner" / "ui.tmk")
    apps = {n: e.definition for n, e in UILayer(U.StateDir(str(tmp_path / "owner")), H).apps().items()}
    bound = {n: d for n, d in apps.items() if any(s.startswith("tmk.") for s in A.bindings(d).values())}
    assert {"aitop", "glassterm", "settings", "telemetry", "tokens"} <= set(bound), "the owner has apps on tmk.*"
    ck.outcomes.record("slow", "chat", "command", "fail", 0.1)      # (the owner's apps draw the outcome tallies: names and numbers, no label)
    for n, d in bound.items():
        ck.desktop.ui.put_app("own_" + n[:20], d, "user")
        win = ck.desktop.open("own_" + n[:20])
        assert wait_for(lambda win=win: not next(w for w in ck.desktop.snapshot()["windows"] if w["win"] == win)["frame"].get("error"), 5), n
        assert wait_for(lambda win=win, d=d: all(v is not None for s, v in ck.desktop._wins[win].inst.data.items() if A.bindings(d)[s].startswith("tmk.")), 5), (n, ck.desktop._wins[win].inst.data)
        assert ck.desktop._wins[win].inst.trust >= Trust.MODEL, n      # (the tokens app binds tmk.brains: the owner's meaning, no label)


def test_an_app_bound_to_a_file_shows_it_within_one_tick(ck):
    wid = shown(ck, "settings", "=theme", {"theme": "/etc/style/theme"})
    assert wait_for(lambda: window_text(ck, wid) == ["auto"], 3), window_text(ck, wid)
    ck.submit("echo dark > /etc/style/theme")
    assert wait_for(lambda: window_text(ck, wid) == ["dark"], 3), window_text(ck, wid)


def test_a_file_that_is_not_an_os_folder_is_read_through_the_policy_and_a_hidden_one_is_not(ck):
    ck.submit("echo hello > /home/note.txt")
    assert ck.read_text("/home/note.txt") == ("hello\n", None)
    assert ck.read_text("/home/nothing") == (None, None) and ck.read_text("/sys/ui") == (None, None) and ck.read_text("/apps/x/state/y") == (None, None)
    assert ck.read_text("/sys/telemetry.json")[0].startswith("{")


def test_a_fact_is_read_while_the_runtime_is_held(ck):
    got = {}

    def read():
        got["facts"] = {n: ck.facts.read(n, False)[0] is not None or n for n in ck.facts.names}
        got["sources"] = ck.desktop.sources.read([f"tmk.{n}" for n in ck.facts.names] + ["/etc/style/theme"])
    with ck.runtime._lock:      # a run or a build has the runtime
        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive(), "a producer waited for the runtime"
    assert got["sources"]["/etc/style/theme"] == "auto" and got["sources"]["tmk.telemetry"]["tools"] is not None


def test_a_file_the_runtime_holds_keeps_its_last_text(ck):
    ck.submit("echo one > /home/n.txt")
    ck.desktop.sources._clock = lambda: 0.0
    assert ck.desktop.sources.read(["/home/n.txt"])["/home/n.txt"] == "one"
    ck.desktop.sources._clock = lambda: 5.0
    with ck.runtime._lock:
        assert ck.desktop.sources.read(["/home/n.txt"])["/home/n.txt"] == "one"


def test_a_producer_runs_once_for_readers_that_ask_together():
    n, now = [0], [0.0]
    facts = uifiles.Facts({"x": lambda: (n.__setitem__(0, n[0] + 1) or {"n": n[0]}, None)}, clock=lambda: now[0])
    assert facts.text("x") == ('{"n": 1}\n', None) == facts.text("x") and n == [1]
    now[0] = 0.3
    assert facts.text("x")[0] == '{"n": 2}\n' and facts.read("x", False)[0] == {"n": 3}


def test_the_scores_fact_shows_the_model_of_etc_model_as_soon_as_it_is_written_not_at_the_next_brain_call(ck):
    from test_cockpit import FakePool

    from tmk.brains import ClaudeBrain
    ck.pool = FakePool([ClaudeBrain("claude")])
    shown = lambda: next(r for r in ck.facts.read("scores", False)[0]["settings"] if r["brain"] == "claude")
    assert ck.submit("echo opus high > /etc/model")["ok"]
    assert (shown()["model"], shown()["effort"]) == ("opus (/etc/model)", "high (/etc/model)")
    assert ck.submit("echo sonnet > /etc/model")["ok"]
    assert (shown()["model"], shown()["effort"]) == ("sonnet (/etc/model)", "default")
    assert ck.submit("cat /etc/model > /home/m; echo haiku low > /etc/model")["ok"]      # (base commands only: `cp` is a pack tool, not built here, so the line went to a brain: the real claude)
    assert shown()["model"] == "haiku (/etc/model)"


def test_a_fact_that_quotes_outside_text_is_scrubbed_and_labelled(ck):
    ck.outcomes.record("slow", "chat", "command", "fail", 0.1)
    obj, low = ck.facts.read("scores")
    assert low is None and obj["scores"] == [{"task": "command", "brain": "slow", "tries": 1, "passes": 0, "corrected": 0, "down": 0, "avg_seconds": 0.1}] and {"settings", "talks"} <= set(obj)      # no text: the log holds names and numbers
    assert ck.facts.read("brains") == (ck.gate.tokens.snapshot(), None) and ck.facts.read("telemetry")[1] is None and "tokens" not in ck.facts.names
    assert ck.facts.read("calls") == ([], None)
    ck.gate.brainlog.open("claude", "turn", 1, "list files")
    assert ck.facts.read("calls", False)[1] == Trust.WEB      # (an answer quotes a page, a step label a fetch's output: no call is labelled by what it holds)


def test_an_app_that_binds_a_labelled_fact_is_lowered_to_its_trust(ck):
    ck.gate.brainlog.open("claude", "turn", 1, "list files")
    wid = shown(ck, "brainsapp", "=str(len(b))", {"b": "tmk.calls"})
    assert wait_for(lambda: window_text(ck, wid) == ["1"], 3), window_text(ck, wid)
    assert ck.desktop._wins[wid].inst.trust == Trust.WEB
    wid2 = shown(ck, "plain", "=str(t.tools)", {"t": "tmk.telemetry"})
    assert wait_for(lambda: window_text(ck, wid2)[0] not in (None, ""), 3) and ck.desktop._wins[wid2].inst.trust >= Trust.MODEL


def test_a_line_that_reads_a_labelled_fact_is_lowered_and_says_which_file(ck):
    ck.gate.brainlog.open("claude", "turn", 1, "list files")
    ck.submit("cat /sys/calls.json")
    assert ck._recent[-1][0] == "kernel" and ck._recent[-1][2] == Trust.WEB      # (what the prompts that quote the output count it as)
    ck.submit("cat /sys/telemetry.json")
    assert ck._recent[-1][2] == Trust.LOCAL
    assert "/sys/scores.json holds text from the web" in Gate.window_cause("/sys/scores.json") and "window" not in Gate.window_cause("/sys/scores.json")
    assert "the window of the app brains shows" in Gate.window_cause("brains")


def test_the_source_must_name_a_fact_or_a_path():
    bad = {"title": "x", "data": {"a": "tmk.nothing"}, "view": [{"type": "text", "text": "x"}]}
    with pytest.raises(A.AppError):
        A.validate_app(bad)
    with pytest.raises(A.AppError):
        A.validate_app({**bad, "data": {"a": "etc/style"}})
    A.validate_app({**bad, "data": {"a": "/etc/style/theme", "b": "tmk.calls"}, "view": [{"type": "text", "text": "x"}]})


def test_the_bundled_telemetry_app_draws_from_the_facts(ck):
    wid = ck.desktop.open("telemetry")
    assert wait_for(lambda: not next(w for w in ck.desktop.snapshot()["windows"] if w["win"] == wid)["frame"].get("error"), 5)
    inst = ck.desktop._wins[wid].inst
    assert wait_for(lambda: inst.data.get("tele") is not None and inst.data.get("snap") is not None, 5), inst.data


def test_the_calls_are_labelled_web_whatever_a_call_holds(ck):
    ck.gate.brainlog.open("claude", "turn", 1, "list files")
    assert ck.facts.read("calls", False)[1] == Trust.WEB


def test_a_request_is_labelled_by_the_trust_the_client_had_when_it_asked(ck):
    from tmk.brainservice import Entry
    assert ck.facts.read("requests", False) == ([], None)
    ck.brain_service._log.append(Entry(0.0, "clean", False, "hi", trust=Trust.LOCAL))
    assert ck.facts.read("requests", False)[1] == Trust.MODEL
    ck.brain_service._log.append(Entry(0.0, "lowered", False, "a page said", trust=Trust.WEB))      # (a clean definition whose window a web read lowered)
    assert ck.facts.read("requests", False)[1] == Trust.WEB
    from tmk.brainservice import Request
    ck.brain_service.submit(Request("asker", "hello", trust=Trust.WEB), lambda reply: None)
    assert [e.trust for e in ck.brain_service.log() if e.client == "asker"] == [Trust.WEB]


@pytest.mark.parametrize("path", ["/etc/../apps/other/state/v", "//apps/other/state/v", "/apps/other/state/v", "/sys/../apps/other/state/v", "/etc/../sys/ui", "/sys/./cmd"])
def test_a_path_binding_cannot_reach_the_hidden_folders_by_a_detour(ck, path):
    ck.desktop.ui.put_app("other", {"title": "o", "state": {"v": "secret"}, "view": [{"type": "text", "text": "=v"}]}, "user")
    ck.desktop.open("other")
    assert wait_for(lambda: ck.runtime.run("cat /apps/other/state/v")["text"] == "secret\n", 5)      # (it is there, for a line)
    assert ck.read_text(path) == (None, None)


def test_a_path_binding_and_a_file_read_for_a_request_judge_alike(ck):
    ck.submit("echo hello > /home/note.txt")
    assert ck.read_text("/home/note.txt") == ("hello\n", None)
    assert ck._read_one("/home/note.txt", Trust.MODEL).data == b"hello\n"
    with ck.runtime._lock, pytest.raises(Held):
        ck.read_text("/home/note.txt")


def test_what_exposes_the_brains_and_the_users_hosts_is_not_given_to_an_app_that_web_text_shaped(ck):
    ck.gate.brainlog.open("claude", "turn", 1, "list files")
    data = {"c": "tmk.calls", "r": "tmk.requests", "n": "tmk.net", "t": "tmk.telemetry"}
    view = [{"type": "text", "text": "=str(t.tools)"}]
    ck.desktop.ui.put_app("clean", {"title": "c", "data": data, "tick": 250, "view": view}, "user")
    ck.desktop.ui.put_app("webby", {"title": "w", "data": data, "tick": 250, "view": view}, "brain:claude", web=True)
    clean, webby = ck.desktop.open("clean"), ck.desktop.open("webby")
    assert wait_for(lambda: ck.desktop._wins[clean].inst.data.get("c") and ck.desktop._wins[clean].inst.data.get("n"), 3), ck.desktop._wins[clean].inst.data
    assert wait_for(lambda: ck.desktop._wins[webby].inst.data.get("t") is not None, 3)
    assert [ck.desktop._wins[webby].inst.data.get(k) for k in "crn"] == [None, None, None]
    assert ck.desktop._wins[clean].inst.data["r"] is not None
    assert ck.desktop.sources.read(["tmk.telemetry"])["tmk.telemetry"] is not None


def test_a_line_reads_the_private_facts_only_on_the_users_own_act(ck):
    ck.gate.brainlog.open("claude", "turn", 1, "list files")
    assert say(ck, "cat /sys/net.json").startswith("{") and "claude" in say(ck, "cat /sys/calls.json") and say(ck, "cat /sys/requests.json") == "[]"
    outside = {n: ck.runtime.run(f"cat /sys/{n}.json")["text"] for n in ("calls", "net", "requests", "telemetry")}      # (no turn of the user's: a callback, a clock)
    assert [outside[n] for n in ("calls", "net", "requests")] == ["", "", ""] and outside["telemetry"].startswith("{")
    assert ck.read_text("/sys/calls.json") == (None, None) and ck.read_text("/sys/net.json") == (None, None)      # (a binding of the path is no way round the rule)


def test_a_reading_gives_the_trust_it_was_made_with_and_the_app_takes_that_one():
    from tmk import sources as S
    now, labels = [0.0], [Trust.WEB]
    facts = uifiles.Facts({"x": lambda: ({"v": labels[0]}, labels[0]), "y": lambda: ({}, None)})
    s = S.Sources(clock=lambda: now[0], gpu=lambda: None, facts=facts)
    lows = {}
    assert s.read(["tmk.x", "tmk.y"], lows) == {"tmk.x": {"v": Trust.WEB}, "tmk.y": {}} and lows == {"tmk.x": Trust.WEB, "tmk.y": None}
    labels[0], now[0] = None, 1.0
    lows = {}
    s.read(["tmk.x"], lows)
    assert lows == {"tmk.x": None}      # (what was read this time, not what an earlier read said)


def test_a_state_changing_line_runs_no_producer(ck):
    ck.facts.forget()
    ran = []
    for name, fn in list(ck.facts.producers.items()):
        ck.facts.producers[name] = lambda fn=fn, name=name: (ran.append(name), fn())[1]
    ck.submit("echo x > /home/n.txt")
    ck.submit("mkdir /home/d")
    assert ran == [], ran
    assert say(ck, "cat /sys/telemetry.json").startswith("{") and ran == ["telemetry"]
    assert "net.json" in say(ck, "ls /sys").split()


def test_changes_by_a_web_shaped_layer_change_are_labelled_web(ck):
    ck.desktop.ui.put_app("plain", {"title": "p", "view": [{"type": "text", "text": "x"}]}, "user")
    assert ck.facts.read("changes", False)[1] is None
    ck.desktop.ui.put_app("webby", {"title": "w", "view": [{"type": "text", "text": "x"}]}, "brain:claude", web=True)
    obj, low = ck.facts.read("changes", False)
    assert low == Trust.WEB and obj, obj


def test_the_shipped_brains_app_draws_the_scores_fact_and_keeps_the_trust_of_the_owner(ck):
    ck.outcomes.record("slow", "chat", "command", "fail", 0.1)
    ck.desktop.open("brains")

    def drawn():
        win = next((w for w in ck.desktop.snapshot()["windows"] if w["name"] == "brains"), None)
        return json.dumps(win["frame"]["blocks"]) if win else ""
    assert wait_for(lambda: "command / slow" in drawn(), 5), drawn()
    assert ck.desktop._wins[next(w for w in ck.desktop.snapshot()["windows"] if w["name"] == "brains")["win"]].inst.trust >= Trust.MODEL      # (a row is a name and numbers: no outsider's text)
    assert ck.facts.read("scores", False)[0]["scores"][0]["brain"] == "slow"


def engines(ck):
    return {r["role"]: r for r in ck.facts.read("engines", False)[0]["engines"]}


def test_the_engines_fact_lists_every_running_engine_with_its_role_and_device(ck):
    rows = engines(ck)
    assert {"live", "lane"} <= set(rows), rows      # (the panel apps run in the app lane from the start)
    for role, r in rows.items():
        assert r["device"] == "cpu" and isinstance(r["pid"], int) and r["threads"] >= 1 and r["tokens"] >= 0, (role, r)
    assert rows["live"]["pid"] != rows["lane"]["pid"] and rows["lane"]["tokens"] > 0      # (the panel apps ran in the lane before this test; the live engine's boot is not a line, so it is not counted)
    assert next(iter(engines(ck))) == "live"


def test_the_tokens_of_an_engine_grow_after_work_and_the_rate_is_zero_at_rest(ck):
    before = engines(ck)["live"]
    assert engines(ck)["live"]["tok_s"] == 0 and engines(ck)["live"]["busy"] == 0.0      # (nothing ran between the readings)
    ck.submit("ls /")
    after = engines(ck)["live"]
    assert after["tokens"] > before["tokens"] and after["busy_s"] > before["busy_s"]
    assert after["tok_s"] > 0 and 0 < after["busy"] <= 1 and after["window_s"] > 0


def test_an_apps_lane_tokens_appear_and_stay_after_it_closes(ck):
    wid = shown(ck, "tele", "=str(t.tools)", {"t": "tmk.telemetry"})
    assert wait_for(lambda: window_text(ck, wid)[0] not in (None, ""), 3)
    row = next(a for a in ck.facts.read("engines", False)[0]["apps"] if a["name"] == "tele")
    assert row["tokens"] > 0 and row["open"] is True
    ck.desktop.close("tele")
    again = next(a for a in ck.facts.read("engines", False)[0]["apps"] if a["name"] == "tele")
    assert again["tokens"] >= row["tokens"] and again["open"] is False


def test_the_rate_is_over_the_last_seconds_and_zero_at_rest():
    from tmk.runtime import Rate
    r = Rate()
    assert r.add(0, 0.0, now=100.0) == (0, 0.0, 0.0)
    assert r.add(1000, 1.0, now=102.0) == (500, 0.5, 2.0)
    assert r.add(1000, 1.0, now=110.0)[:2] == (0, 0.0)      # (the work is past the window)
    assert r.add(1000, 1.0, now=111.0)[:2] == (0, 0.0)


# ---- the outcome log is a folder of the OS that only the host writes (brains layer PR 3) -------------------------------------------------------


def test_the_outcome_log_is_read_by_a_line_and_no_line_can_write_remove_or_clear_it(ck):
    ck.outcomes.record("slow", "chat", "command", "fail", 0.1)
    assert say(ck, "cat /var/brains/log").split()[1:7] == ["chat", "command", "slow", "-", "-", "fail"]
    assert say(ck, "ls /var/brains")
    for line in ("rm /var/brains/log", "echo x > /var/brains/log", "echo x > /var/brains/days/other", "mkdir /var/brains/more", "rm -r /var/brains"):
        ck.submit(line)
    assert say(ck, "cat /var/brains/log").split()[3:7] == ["slow", "-", "-", "fail"] and len(ck.outcomes.files()["log"].splitlines()) == 1
    assert os.path.isfile(os.path.join(ck.runtime.state.path, "brains", "log"))      # the host's file is where it was


def test_a_call_recorded_while_a_line_reads_the_scores_blocks_neither(ck):
    """The deadlock of the first design: the log took a lock of the runtime that the reading line already held."""
    stop, errors = threading.Event(), []

    def writer():
        try:
            while not stop.is_set():
                ck.outcomes.record("slow", "sleep", "command", "down", 0.1)
        except Exception as e:  # noqa: BLE001 - reported to the test below
            errors.append(e)
    t = threading.Thread(target=writer, daemon=True)
    t.start()
    done = threading.Thread(target=lambda: [ck.submit("cat /sys/scores.json") for _ in range(15)], daemon=True)
    done.start()
    done.join(60)
    stop.set()
    t.join(5)
    assert not done.is_alive() and not t.is_alive() and not errors
