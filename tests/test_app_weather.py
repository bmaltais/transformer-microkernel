"""Done-when 2 of 7a: the weather app (examples/apps/weather) fetches open-meteo with no brain, on the kernel engine, through the real brain service. A fetch of a host the app
lists and the user has not allowed (the app is not the user's own) puts the question in the window, and the answer runs that fetch with no reopen (fakes for the net);
the slow test opens it against the real open-meteo and draws the frame in under 2 s."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_app_hosts_question import NoLayer, answer, asks, wait_for
from test_cockpit import Resp
from test_desktop import World
from test_net_question import FakeWeb

from tmk import cockpit as C
from tmk import netaccess as NA
from tmk import policy as P
from tmk.appspec import load
from tmk.kernel import KERNEL_BIN
from tmk.net import Net

pytestmark = pytest.mark.skipif(not (Path(KERNEL_BIN).parent / "lane" / "microkernel.bin").exists(), reason="run ./build.sh first")

WEATHER = Path(__file__).resolve().parent.parent / "examples" / "apps" / "weather"
GEO_HOST, API_HOST = "geocoding-api.open-meteo.com", "api.open-meteo.com"
GEO = '{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}'
FORECAST = ('{"current":{"temperature_2m":14.2,"relative_humidity_2m":71,"weather_code":2,"wind_speed_10m":11.5},"daily":{"time":["2026-12-15","2026-12-16"],'
            '"weather_code":[3,61],"temperature_2m_max":[12.4,11],"temperature_2m_min":[6.1,7]}}')


class TwoSites(FakeWeb):
    def fetch(self, url, **kw):
        self.resp = Resp(body=(GEO if GEO_HOST in url else FORECAST).encode())
        return super().fetch(url, **kw)


def definition():
    return load(WEATHER, P.DEV).definition


def text(w, wid):
    return w.text(wid)


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = []

    def make():
        monkeypatch.setattr(C.Cockpit, "_own_host", lambda self, app, host: False)      # (the app is not the user's own: the one way a listed host is asked)
        w = World(tmp_path, ())
        w.ck.net = w.web = TwoSites()
        w.ck.access = w.access = NA.NetAccess(w.web, w.ck.gate, NoLayer(), on=True)      # nothing is on the list
        w.ui.put_app("weather", definition(), "user", web=False)
        made.append(w)
        return w
    yield make
    for w in made:
        w.ck.close()


def test_a_listed_host_the_user_has_not_allowed_is_asked_in_the_window_and_the_answer_runs_the_fetch_with_no_reopen(world):
    w = world()
    wid = w.desk.open("weather")      # the open trigger fetches the place: unattended, no brain
    assert wait_for(lambda: asks(w))
    q = asks(w)[0]
    assert GEO_HOST in q["brief"] and "weather" in q["why"] and [a[1] for a in q["answers"]] == ["session", "always", "no"]
    assert w.web.calls == [] and not w.access.names()      # nothing went out; the window waits
    assert answer(w, "session")["ok"]      # the place of the city is fetched
    assert wait_for(lambda: len(asks(w)) == 2) and API_HOST in asks(w)[1]["brief"]      # the forecast is on the other host: a second question, in the same window
    assert [c[0].split("?")[0] for c in w.web.calls] == [f"https://{GEO_HOST}/v1/search"]
    assert answer(w, "session")["ok"]
    assert wait_for(lambda: "14.2 °C" in text(w, wid), 10), text(w, wid)      # the forecast: the same window, no reopen
    assert [c[0].split("?")[0] for c in w.web.calls] == [f"https://{GEO_HOST}/v1/search", f"https://{API_HOST}/v1/forecast"]
    assert w.desk._wins[wid] is w.desk._named("weather") and w.access.standing_listed(GEO_HOST) and w.access.standing_listed(API_HOST)
    assert w.ck.brain_service.active() == {} and len(asks(w)) == 2      # no more questions, and no brain was asked


@pytest.mark.slow
def test_the_weather_app_draws_the_real_open_meteo_in_under_two_seconds_with_no_brain(tmp_path, monkeypatch):
    from urllib.request import urlopen
    pages = []
    place = f"https://{GEO_HOST}/v1/search?count=1&format=json&name=Paris"
    forecast = (f"https://{API_HOST}/v1/forecast?latitude=48.85&longitude=2.35&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
                "&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=auto&forecast_days=7")      # (as the app asks for them)
    for url in (place, forecast):
        try:
            with urlopen(url, timeout=5) as r:
                pages.append(r.read().decode())
        except OSError as e:
            pytest.skip(f"no network: {e}")
    assert all(0 < len(p) < 8192 for p in pages), [len(p) for p in pages]      # the app's reply limit (TEXT_MAX): geocoding and the 7-day forecast fit with room to spare
    w = World(tmp_path, ())
    w.ck.net = Net(allow=(GEO_HOST, API_HOST))
    w.ck.access = w.access = NA.NetAccess(w.ck.net, w.ck.gate, NoLayer(), on=True)
    w.access.allow([GEO_HOST, API_HOST])
    w.ui.put_app("weather", definition(), "user")      # the user's own app: its listed hosts are fetched with no question
    try:
        from tmk import applane
        applane.lane().up.wait(applane.START_WAIT)      # (the engine is up: its start is measured by tests/test_app_kernel.py)
        t = time.perf_counter()
        wid = w.desk.open("weather")
        assert wait_for(lambda: " °C" in text(w, wid) and "km/h" in text(w, wid), 10), text(w, wid)
        took = time.perf_counter() - t
        print(f"weather: open to the frame with the forecast drawn: {took:.2f} s; {text(w, wid)[:200]}")
        assert took < 2.0, took
        assert w.ck.brain_service.active() == {} and not asks(w)
        assert "not in the form expected" not in text(w, wid) and "Could not update" not in text(w, wid)
        table = next(b for b in w.win(wid)["frame"]["blocks"] if b["type"] == "table")
        assert len(table["rows"]) == len(json.loads(pages[1])["daily"]["time"]) == 7, table      # the 7 days
    finally:
        w.ck.close()
