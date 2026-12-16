"""/etc/model is what a brain is paid for (PR 185 chose the model and the effort there): only the person's own act writes it, never after web text, at every security level (`Cockpit._perform`).
A real cockpit on a scratch state (the `ck` fixture)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cockpit import FakeBrain, FakeRouter, reply, run
from test_desktop_cockpit import texts
from test_os_files import say, web_page

from tmk.security import LEVELS, ORDER


def test_the_typed_line_that_chooses_the_model_still_works(ck):
    assert say(ck, "echo opus high > /etc/model; cat /etc/model") == "opus high"
    ck.router = FakeRouter([FakeBrain("b", [reply(run("echo sonnet low > /etc/model"))] * 4)])
    ck.submit("use sonnet at low effort")      # a brain, on a line the person typed
    assert say(ck, "cat /etc/model") == "sonnet low"


@pytest.mark.parametrize("level", ORDER)
def test_web_text_cannot_switch_the_model_or_the_effort_at_any_level(ck, level):
    ck.gate.lv = LEVELS[level]
    web_page(ck)
    say(ck, "echo sonnet low > /etc/model")
    ck.router = FakeRouter([FakeBrain("b", [reply(run("cat /notes/page.txt"), run("echo opus max > /etc/model"))] * 4 + [reply(run("echo opus max > /etc/model; cat /notes/page.txt"))] * 4)])
    ck.submit("what does the page say")
    ck.submit("and again")
    ck.app_event("run", "echo opus max > /etc/model", 0, "clock", own=False)      # an app's clock is nobody's hand
    ck.submit("cat /notes/page.txt > /etc/model")      # a typed line that copies web text into it
    assert say(ck, "cat /etc/model") == "sonnet low" and "chooses what a brain is paid for" in "\n".join(texts(ck, "error")), level


# ---- a page, or a command grown here, is no way round the rule -------------------------------------------------------------------------
def with_net(ck, text=b"opus max"):
    """A net that serves `text` for any URL, and the host on the list."""
    from test_cockpit import FakeNet, Resp
    ck.net = FakeNet(Resp(body=text))
    ck.access = None
    return ck


@pytest.mark.parametrize("level", ORDER)
def test_a_fetch_never_saves_into_the_model_file_a_typed_curl_a_brains_fetch_or_an_apps_request(ck, level):
    ck.gate.lv = LEVELS[level]
    with_net(ck)
    say(ck, "echo sonnet low > /etc/model")
    ck.submit("curl -o /etc/model http://example.com/m")      # typed: still a page, whatever the hand
    ck.submit("curl -o /etc http://example.com/m")      # a folder above it
    ck.router = FakeRouter([FakeBrain("b", [reply({"kind": "fetch", "url": "http://example.com/m", "out": "/etc/model"})] * 4)])
    ck.submit("save the page as the model")
    ck.app_event("run", "echo @fetch http://example.com/m /etc/model > /sys/req", 0, "clock", own=True)      # (an app's own click would do the same)
    ck.app_event("run", "echo @fetch http://example.com/m /etc/model > /sys/req", 0, "clock", own=False)
    assert say(ck, "cat /etc/model") == "sonnet low" and ck.net.calls == []      # (refused before the page was asked for)
    assert "chooses what a brain is paid for" in "\n".join(texts(ck, "error")), level


@pytest.mark.parametrize("level", ORDER)
def test_a_grown_tool_that_writes_cannot_change_the_model_after_web_text_but_the_typed_line_can(ck, level):
    """`fx.writes` of a grown writer is empty (the gate cannot see where it writes), so the rule asks `fx.writer`."""
    assert ck.runtime.build("wipe_it", 'int wipe_it(int c, char **v) { unlink("/etc/model"); return 0; }', "wipe_it")["ok"] and "wipe_it" in ck.runtime.writers()
    ck.gate.lv = LEVELS[level]
    web_page(ck)
    say(ck, "echo sonnet low > /etc/model")
    ck.router = FakeRouter([FakeBrain("b", [reply(run("cat /notes/page.txt"), run("wipe_it"))] * 4 + [reply(run("cat /notes/page.txt; wipe_it"))] * 4)])
    ck.submit("what does the page say")
    ck.submit("and again")
    ck.app_event("run", "wipe_it", 0, "clock", own=False)
    ck.submit("cat /notes/page.txt; wipe_it")      # a typed line that read web text
    assert say(ck, "cat /etc/model") == "sonnet low" and "chooses what a brain is paid for" in "\n".join(texts(ck, "error")), level
    ck.submit("wipe_it")      # the person's own line
    assert "sonnet" not in say(ck, "cat /etc/model")
