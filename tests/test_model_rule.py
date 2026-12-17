"""/etc/model is what a brain is paid for (PR 185 chose the model and the effort there): only the person's own act writes it, at every security level (`Cockpit._perform`).
A real cockpit on a scratch state (the `ck` fixture)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cockpit import FakeBrain, FakePool, reply, run
from test_os_files import say


def test_the_typed_line_that_chooses_the_model_still_works(ck):
    assert say(ck, "echo opus high > /etc/model; cat /etc/model") == "opus high"
    ck.pool = FakePool([FakeBrain("b", [reply(run("echo sonnet low > /etc/model"))] * 4)])
    ck.submit("use sonnet at low effort")      # a brain, on a line the person typed
    assert say(ck, "cat /etc/model") == "sonnet low"




# ---- a page, or a command grown here, is no way round the rule -------------------------------------------------------------------------
def with_net(ck, text=b"opus max"):
    """A net that serves `text` for any URL, and the host on the list."""
    from test_cockpit import FakeNet, Resp
    ck.net = FakeNet(Resp(body=text))
    ck.access = None
    return ck

