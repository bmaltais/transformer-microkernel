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
        assert text.startswith(("{", "[")) and json.loads(text) == ck.facts.read(name, False)[0] or name in ("telemetry", "stats", "layers", "apps"), (name, text[:80])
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
    assert wait_for(lambda: window_text(ck, wid) == ["2 0 0"] or window_text(ck, wid)[0] not in (None, ""), 3), window_text(ck, wid)
    if not REAL.exists():
        pytest.skip("no state dir of the owner here")
    (tmp_path / "owner").mkdir()
    shutil.copy(REAL, tmp_path / "owner" / "ui.tmk")
    apps = {n: e.definition for n, e in UILayer(U.StateDir(str(tmp_path / "owner")), H).apps().items()}
    bound = {n: d for n, d in apps.items() if any(s.startswith("tmk.") for s in A.bindings(d).values()) and not any(s.startswith("host.") for s in A.bindings(d).values())}
    assert bound, "the owner has apps on tmk.*"
    for n, d in bound.items():
        ck.desktop.ui.put_app("own_" + n[:20], d, "user")
        win = ck.desktop.open("own_" + n[:20])
        assert wait_for(lambda win=win: not next(w for w in ck.desktop.snapshot()["windows"] if w["win"] == win)["frame"].get("error"), 5), n
        assert all(v is not None for v in ck.desktop._wins[win].inst.data.values()), (n, ck.desktop._wins[win].inst.data)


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


def test_a_fact_that_quotes_outside_text_is_scrubbed_and_labelled(ck):
    ck.router.record("slow", "command", False, 0.1, why="the page said <b>hello</b>")
    obj, low = ck.facts.read("brains")
    assert low == Trust.WEB and obj["scores"][0]["why"] == "the page said <b>hello</b>"
    assert ck.facts.read("tokens")[1] is None and ck.facts.read("telemetry")[1] is None
    call = ck.gate.brainlog.open("claude", "turn", 1, "list files")
    assert ck.facts.read("calls")[1] == Trust.MODEL
    ck.facts.forget()
    ck.gate.brainlog.finish(call, "failed", error="Content-Type: text/html")
    assert ck.facts.read("calls")[1] == Trust.WEB


def test_an_app_that_binds_a_labelled_fact_is_lowered_to_its_trust(ck):
    ck.router.record("slow", "command", False, 0.1, why="a page's words")
    wid = shown(ck, "brainsapp", "=str(len(b.scores))", {"b": "tmk.brains"})
    assert wait_for(lambda: window_text(ck, wid) == ["1"], 3), window_text(ck, wid)
    assert ck.desktop._wins[wid].inst.trust == Trust.WEB
    wid2 = shown(ck, "plain", "=str(t.tools)", {"t": "tmk.telemetry"})
    assert wait_for(lambda: window_text(ck, wid2)[0] not in (None, ""), 3) and ck.desktop._wins[wid2].inst.trust >= Trust.MODEL


def test_a_line_that_reads_a_labelled_fact_is_lowered(ck):
    ck.router.record("slow", "command", False, 0.1, why="a page's words")
    ck.submit("cat /sys/brains.json | json - scores 0 why")
    assert ck._res <= Trust.WEB or any(e.get("low", 3) == 0 for e in ck.events() if e["type"] == "output")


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
