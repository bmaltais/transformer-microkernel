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
