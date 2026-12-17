"""`:net off` is the person's switch: a brain's fetch does not run while it is off, the brain is told so, and `:net on` gives it back.
The cockpit with the fakes of tests/test_cockpit.py and a real NetAccess on a state dir; no engine, no real network, no brain."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakePool, FakeRuntime, Resp, reply, texts

from tmk import cockpit as C
from tmk import netaccess as NA
from tmk import policy as P
from tmk import userfs as U
from tmk.gate import Gate
from tmk.net import NetError
from tmk.store import DirStore

H = bytes(range(32))
FETCH = {"kind": "fetch", "url": "https://wttr.in/Paris?format=3"}


class FakeWeb:
    """What the cockpit sees of Net: the lists as NetAccess pushes them, and a record of every fetch."""

    def __init__(self):
        self.allow, self.lan, self.calls = (), (), []

    def fetch(self, url, allowlist_only=False, permit=None, private=False, lan_extra=()):
        self.calls.append(url)
        if permit is not None and (why := permit(NA.url_host(url))):
            raise NetError(why)
        return Resp(body=b"22 degrees")


def world(tmp_path, brain, on=False):
    store = DirStore(tmp_path / "docs")
    rt = FakeRuntime()
    gate = Gate.for_store(store, P.DEV, (), env={})
    net = FakeWeb()
    ck = C.Cockpit(rt, FakePool([brain]), store, net, gate=gate)
    ck.access = access = NA.NetAccess.open(U.StateDir(str(tmp_path / "state")), H, gate, net, on=on)
    return ck, access, net


def test_net_off_stops_a_brains_fetch_and_the_brain_is_told_so(tmp_path):
    brain = FakeBrain("b", [reply(FETCH), reply(say="ok")])
    ck, access, net = world(tmp_path, brain)
    try:
        assert ck.submit(":net off")["ok"] and access.closed
        assert ck.submit("weather in Paris")["ok"]
        assert net.calls == [] and "NOT available now (the network is off)" in brain.calls[0][0]
        assert "only the user can turn it on again, with :net on" in brain.calls[1][1]
    finally:
        ck.close()


def test_net_off_and_on_change_what_a_brain_is_told_and_a_typed_curl_waits_for_on(tmp_path):
    ck, access, net = world(tmp_path, FakeBrain("b", []), on=True)
    try:
        assert "HTTP GET" in ck._system() and ck.telemetry()["net"] is True
        assert ck.submit(":net off")["ok"] and "NOT available now" in ck._system() and ck.telemetry()["net"] is False
        assert not ck.submit("curl http://a.example/x")["ok"] and ":net on" in texts(ck, "error")[-1] and net.calls == []
        assert ck.submit(":net on")["ok"] and access.active and "HTTP GET" in ck._system()
    finally:
        ck.close()
