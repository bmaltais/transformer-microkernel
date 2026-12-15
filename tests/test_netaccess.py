"""tmk/netaccess.py: host names, the state of what a brain may fetch, net.tmk, and the question's words. No cockpit, no engine, no network."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import introspect
from tmk import netaccess as NA
from tmk import policy as P
from tmk import userfs as U
from tmk.gate import Gate
from tmk.layers import LayerError
from tmk.net import Net

H = bytes(range(32))


def test_named_hosts_are_the_names_a_text_holds_literally():
    text = "what does https://Wttr.in/Paris?x=1 say, or nas.home. also 93.184.216.34:80, [::1] and user@e.com; not word or 3.5"
    assert NA.named_hosts(text) >= {"wttr.in", "nas.home", "93.184.216.34", "e.com"}
    assert "word" not in NA.named_hosts(text) and "paris" not in NA.named_hosts(text) and NA.named_hosts("") == frozenset()


@pytest.fixture
def st(tmp_path):
    return U.StateDir(str(tmp_path / "s"))


def access(st, policy=P.DEV, flag=(), on=False, net=True):
    gate = Gate(policy, net_allow=flag)
    return NA.NetAccess.open(st, H, gate, Net(allow=flag, hosts=gate.net_hosts()) if net else None, flag=flag, on=on)


def path(st):
    return os.path.join(st.path, NA.NAME)


# ---- host names -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("typed, host", [
    ("wttr.in", "wttr.in"), ("  WTTR.IN. ", "wttr.in"), ("localhost", "localhost"), ("api_x.example.com", "api_x.example.com"),
    ("bücher.de", "xn--bcher-kva.de"), ("[::1]", "::1"), ("::1", "::1"), ("1.2.3.4", "1.2.3.4"), ("[2001:DB8::1]", "2001:db8::1")])
def test_a_host_is_normalised_as_the_fetch_reads_it(typed, host):
    assert NA.clean_host(typed) == (host, "")


def test_a_look_alike_host_is_its_ascii_form_and_not_the_real_one():
    host, why = NA.clean_host("аpple.com")      # a Cyrillic a
    assert not why and host.startswith("xn--") and host.isascii() and host != "apple.com"
    assert "xn--" in NA.shown_url("https://аpple.com:8443/x?y=1") and "а" not in NA.shown_url("https://аpple.com/x")
    assert NA.shown_url("https://аpple.com:8443/x?y=1").endswith(":8443/x?y=1")


@pytest.mark.parametrize("bad", ["", "   ", "http://wttr.in", "wttr.in/x", "wttr.in?x", "wttr.in:80", "u@wttr.in", "a b", "a\tb", "a\x00b", "-x.com", "a..b",
                                 "*.example.com", "x" * 254, "192.168.1.0/24", ".example.com", ".com"])
def test_what_is_no_host_name_is_refused(bad):
    assert NA.clean_host(bad)[1]


def test_a_wildcard_only_when_typed_and_only_with_a_dot_inside():
    assert NA.clean_host(".example.com", wildcard=True) == (".example.com", "")
    assert NA.clean_host(".Bücher.de.", wildcard=True) == (".xn--bcher-kva.de", "")
    for bad in (".com", ".", "..", ".1.2.3.4", ".[::1]"):
        assert NA.clean_host(bad, wildcard=True)[1]


def test_the_typed_lines_are_parsed():
    assert NA.parse_allow(["a.com", "--save", "B.com", "--lan", "a.com"]) == (["a.com", "b.com"], True, True)
    assert NA.parse_allow(["a.com"]) == (["a.com"], False, False)
    assert NA.parse_deny([".a.com"]) == [".a.com"]
    for bad in ([], ["--save"], ["--wat", "a.com"], ["a.com/x"], [f"h{i}.com" for i in range(NA.MAX_TYPED + 1)]):
        with pytest.raises(ValueError):
            NA.parse_allow(bad)
    with pytest.raises(ValueError):
        NA.parse_deny([])


def test_the_question_reads_only_its_exact_words():
    a = NA.Question(("x.com",), "calc")
    assert [a.answer(w) for w in ("session", " SESSION ", "always", "no", "once")] == ["session", "session", "always", "no", None]
    for text in ("session please", "yes", "o nce", "always.", "", "no\nno"):
        assert a.answer(text) is None


def test_a_question_is_never_asked_about_what_only_the_user_can_open():
    acc = NA.NetAccess(None, Gate(), None)
    assert acc.unaskable("192.168.1.1") and acc.unaskable("127.0.0.1") and acc.unaskable("::1") and acc.unaskable(".example.com")
    assert not acc.unaskable("wttr.in") and not acc.unaskable("8.8.8.8")


# ---- the state --------------------------------------------------------------------------------------------------------------------
def test_a_host_allowed_for_the_session_reaches_the_net_and_only_public_addresses(st):
    acc = access(st)
    assert acc.net.allow == () and not acc.on and not acc.active
    acc.allow(["wttr.in"])
    assert acc.net.allow == ("wttr.in",) and acc.net.lan == () and acc.on and acc.active and acc.listed("wttr.in") and not acc.listed("x.com")
    assert not os.path.exists(path(st))      # nothing is written for a session host
    acc.allow(["router.lan"], lan=True)
    assert acc.net.lan == ("router.lan",) and acc.net.allow == ("router.lan", "wttr.in")


def test_the_flag_hosts_may_reach_the_machines_network_as_they_always_did(st):
    acc = access(st, flag=("home.lan",), on=True)
    assert acc.net.allow == ("home.lan",) and acc.net.lan == ("home.lan",) and acc.active


def test_a_host_kept_survives_a_restart_and_turns_the_network_on(st):
    acc = access(st)
    acc.allow(["wttr.in", ".example.com"], save=True)
    assert os.path.exists(path(st)) and os.stat(path(st)).st_mode & 0o777 == 0o600
    again = access(st)
    assert again.on and again.active and again.net.allow == (".example.com", "wttr.in") and again.net.lan == ()
    assert any("net.tmk holds 2 host(s)" in n for n in again.notes)
    assert access(st, on=True).notes == []      # --net says so itself: no line about it


def test_a_host_kept_with_lan_keeps_it_across_a_restart(st):
    access(st).allow(["nas.lan"], save=True, lan=True)
    assert access(st).net.lan == ("nas.lan",)


def test_deny_removes_it_everywhere_and_the_file_follows(st):
    acc = access(st, flag=("flag.com",), on=True)
    acc.allow(["a.com"], save=True)
    acc.allow(["a.com", "b.com"])
    lines = acc.deny(["a.com", "b.com", "nothing.com"])
    assert lines[0].startswith("a.com: removed (kept in net.tmk, this session)") and lines[1] == "b.com: removed (this session)" and "was not on the list" in lines[2]
    assert acc.net.allow == ("flag.com",)
    assert access(st).net.allow == ()      # the file holds no a.com any more (flag.com is the flag's, not the file's)


def test_a_flag_host_is_removed_for_the_session_and_comes_back_at_the_next_start(st):
    acc = access(st, flag=("flag.com",), on=True)
    [line] = acc.deny(["flag.com"])
    assert "removed (--net-allow)" in line and "next start" in line and acc.net.allow == () and acc.net.lan == ()
    assert access(st, flag=("flag.com",), on=True).net.allow == ("flag.com",)


def test_denying_a_host_a_wildcard_still_covers_says_so(st):
    acc = access(st)
    acc.allow([".example.com", "a.example.com"])
    [line] = acc.deny(["a.example.com"])
    assert "still allowed by .example.com" in line and acc.listed("a.example.com")
    [line] = acc.deny(["b.example.com"])
    assert "was not on the list" in line and "allowed by .example.com" in line
    acc.deny([".example.com"])
    assert not acc.listed("a.example.com")


def test_a_write_that_fails_changes_nothing(st):
    class Broken:
        def save(self, doc, by="host", reason=""):
            raise OSError(28, "No space left on device")

    acc = access(st)
    acc.allow(["kept.com"], save=True)
    before = (acc.net.allow, dict(acc._saved), list(acc._plog))
    acc._layer = Broken()
    with pytest.raises(ValueError, match="nothing was changed"):
        acc.allow(["new.com"], save=True)
    assert (acc.net.allow, acc._saved, acc._plog) == before and not acc.listed("new.com") and acc.listed("kept.com")
    acc._layer = type("L", (), {"save": lambda *a, **k: (_ for _ in ()).throw(LayerError("no"))})()
    with pytest.raises(ValueError, match="nothing was changed"):
        acc.allow(["new.com"], save=True)
    assert not acc.listed("new.com") and not acc._session


def test_a_damaged_file_is_deleted_and_nothing_is_allowed(st):
    access(st).allow(["wttr.in"], save=True)
    with open(path(st), "r+b") as f:
        f.seek(-3, 2)
        f.write(b"\xff\xff\xff")
    acc = access(st)
    assert not os.path.exists(path(st)) and acc.net.allow == () and not acc.on and any("net.tmk rejected" in n for n in acc.notes)
    assert not [f for f in os.listdir(st.path) if f.startswith("net.tmk.corrupt")] and not st.slot_files(NA.NAME)


BAD_DOCS = (
    {"subtype": "net", "version": 1, "hosts": [{"host": "x.com", "lan": "yes", "since": "2026-12-13"}], "log": []},
    {"subtype": "net", "version": 1, "hosts": [{"host": "http://x.com", "lan": False, "since": "d"}], "log": []},
    {"subtype": "net", "version": 1, "hosts": [{"host": "x.com", "lan": False, "since": "d"}] * 2, "log": []},
    {"subtype": "net", "version": 1, "hosts": [], "log": [{"at": "t", "what": "wipe", "host": "x.com", "by": "user"}]},
    {"subtype": "net", "version": 1, "hosts": [{"host": f"h{i}.com", "lan": False, "since": "d"} for i in range(NA.MAX_SAVED + 1)], "log": []},
    {"subtype": "net", "version": 1, "hosts": [], "log": [{"at": "t", "what": "allow", "host": "x.com", "by": "u"}] * (NA.MAX_LOG + 1)},
    {"subtype": "style", "version": 1, "hosts": [], "log": []})


def test_a_file_of_the_wrong_shape_is_deleted_too_and_nothing_is_allowed(st):
    from tmk.jsonlayer import JsonLayer
    permissive = JsonLayer(st, NA.NAME, NA.LayerType.PACK, H, lambda d: True, NA._empty, "s", NA.CAPABILITIES, slots=False)
    for doc in BAD_DOCS:
        assert not NA._valid(doc), doc
        permissive.save(doc)
        assert os.path.exists(path(st))
        acc = access(st)
        assert not os.path.exists(path(st)) and acc.net.allow == () and not acc.on, doc


def test_the_bounds(st):
    acc = access(st)
    for i in range(0, NA.MAX_SAVED, NA.MAX_TYPED):
        acc.allow([f"h{j}.com" for j in range(i, i + NA.MAX_TYPED)], save=True)
    with pytest.raises(ValueError, match=f"at most {NA.MAX_SAVED}"):
        acc.allow(["one-more.com"], save=True)
    acc.allow(["h0.com"], save=True)      # one it holds already is no more
    for _ in range(NA.MAX_LOG + 20):
        acc.deny(["h0.com"])
        acc.allow(["h0.com"], save=True)
    assert len(acc._plog) == NA.MAX_LOG and len(access(st)._plog) == NA.MAX_LOG and len(access(st)._saved) == NA.MAX_SAVED
    s = access(U.StateDir(os.path.join(st.path, "other")))
    for i in range(0, NA.MAX_SAVED, NA.MAX_TYPED):
        s.allow([f"s{j}.com" for j in range(i, i + NA.MAX_TYPED)])
    with pytest.raises(ValueError, match="at most"):
        s.allow(["one-more.com"])
    assert NA.MAX_FREE == 4 and NA.MAX_APP_HOSTS == 8


def test_the_policy_wins_over_a_typed_host(st):
    off = access(st, policy=P.OFFLINE, net=False)
    with pytest.raises(ValueError, match="network is off"):
        off.allow(["wttr.in"])
    with pytest.raises(ValueError, match="network is off"):
        off.set_on(True)
    assert off.active is False and off.status().startswith("the network is off")
    strict = access(st, policy=P.STRICT, flag=("only.com",), on=True)
    with pytest.raises(ValueError, match="not on the allowlist"):
        strict.allow(["other.com"])
    with pytest.raises(ValueError, match="not on the allowlist"):
        strict.allow(["x.only.com"])
    strict.allow(["only.com"])      # what the flag already allows is fine
    listed = access(st, policy=P.effective(P.replace(P.STRICT, name="lists", hosts=("a.com",))), on=True)
    with pytest.raises(ValueError, match="not on the allowlist"):
        listed.allow(["b.com"])
    listed.allow(["a.com"])
    assert listed.net.allow == ("a.com",)


def test_a_wildcard_is_not_a_way_around_the_hosts_of_the_policy(st):
    strict = access(st, policy=P.STRICT, flag=("only.com",), on=True)
    for wild in (".only.com", ".com", ".example.com"):
        with pytest.raises(ValueError):
            strict.allow([wild])
    wide = access(st, policy=P.STRICT, flag=(".only.com",), on=True)
    wide.allow(["a.only.com", ".b.only.com"])
    assert wide.listed("x.b.only.com")


def test_a_kept_host_the_policy_now_refuses_is_not_used_but_stays_in_the_file(st):
    access(st).allow(["old.com", "keep.com"], save=True)
    strict = access(st, policy=P.STRICT, flag=("keep.com",))
    assert strict.net.allow == ("keep.com",) and strict.inert == ["old.com"] and any("not used" in n for n in strict.notes)
    assert "not used" in strict.status()
    strict.allow(["keep.com"], save=True)
    assert sorted(access(st)._saved) == ["keep.com", "old.com"]      # the file still holds old.com
    assert access(st).net.allow == ("keep.com", "old.com")      # and under the old policy it is used again


def test_once_is_for_one_turn_and_reaches_the_machines_network_only_when_told(st):
    acc = access(st)
    assert not acc.active
    acc.begin_once(["wttr.in"], "claude")
    acc.begin_once(["wttr.in", "b.com"], "claude")      # a second answer of the turn adds to the first
    assert acc.active and acc.net.allow == ("b.com", "wttr.in") and acc.net.lan == () and not acc.on
    acc.end_once()
    assert not acc.active and acc.net.allow == () and not os.path.exists(path(st))
    acc.end_once()      # twice is nothing
    acc.allow(["listed.com"])
    acc.begin_once(["lan.local"], "claude", lan=True)      # the user's own turn that no web text shaped
    acc.lan_once(["listed.com"])      # a host they listed reaches it on that turn too
    assert acc.once_lan() == ("lan.local", "listed.com") and acc.net.lan == () and "lan.local  this request only  (may reach this machine's network)" in acc.status()
    acc.deny(["lan.local"])
    assert acc.once_lan() == ("listed.com",)
    acc.end_once()
    assert acc.once_lan() == () and acc.net.allow == ("listed.com",)      # the turn's end takes it all back
    acc.begin_once(["held.com"], by="approved")
    assert acc.once_lan() == () and "approved" in acc.status()      # an approved held answer reaches public addresses only


def test_a_turn_that_web_text_shaped_keeps_no_lan_at_all(st):
    acc = access(st)
    acc.begin_once(["blog.example", "localhost", "192.168.1.1", "nas.local"], "claude", lan=True)
    acc.lan_once(["listed.example"])
    acc.narrow_lan_once()
    assert acc.once_lan() == () and "blog.example" in acc.names() and acc.private_shut("localhost")      # the names stay allowed, for public addresses only
    acc.allow(["nas.local"], lan=True)      # only the user's --lan opens it now
    assert not acc.private_shut("nas.local")
    acc.end_once()
    assert acc.once_lan() == ()


def test_deny_takes_a_host_out_of_the_turn_that_has_it_too(st):
    acc = access(st)
    acc.begin_once(["wttr.in", "b.com"], "claude")
    assert acc.names() == ("b.com", "wttr.in")
    assert acc.deny(["wttr.in"]) == ["wttr.in: removed (this request)"]
    assert acc.names() == ("b.com",) and acc.net.allow == ("b.com",) and not acc.listed("wttr.in")
    assert acc.deny(["wttr.in"]) == ["wttr.in: was not on the list"]


def test_net_off_closes_it_for_the_session_and_a_typed_allow_opens_it_again(st):
    acc = access(st, flag=("a.com",), on=True)
    assert "off for this session" in acc.set_on(False) and acc.closed and not acc.active and not acc.on
    acc.begin_once(["x.com"])
    acc.set_on(False)
    assert not acc.active and "x.com" not in acc.net.allow
    acc.allow(["b.com"])
    assert acc.active and not acc.closed
    acc.set_on(False)
    acc.set_on(True)
    assert acc.active and acc.net.allow == ("a.com", "b.com")


def test_status_says_what_is_on_where_it_came_from_and_what_changed(st):
    acc = access(st, flag=("flag.com",), on=True)
    acc.allow(["kept.com"], save=True, ask_by="claude")
    acc.allow(["sess.com", "lan.com"], lan=True)
    acc.begin_once(["once.com"], "claude")
    text = acc.status()
    for part in ("network: on", "policy: any host may be fetched (dev policy)", "flag.com  --net-allow", "kept.com  kept in net.tmk since", "sess.com  this session",
                 "lan.com  this session  (may reach this machine's network)", "once.com  this request only", "allowed kept.com  by user, asked by claude", "allowed once.com  by own request, asked by claude"):
        assert part in text, part
    fresh = access(U.StateDir(os.path.join(st.path, "other")))
    assert "not on yet" in fresh.status() and "none (a brain may reach any host on a request of yours that no web text shaped, and asks you first on any other)" in fresh.status()
    fresh.set_on(False)
    assert "off for this session" in fresh.status()
    strict = access(U.StateDir(os.path.join(st.path, "s2")), policy=P.STRICT, flag=("only.com",), on=True)
    assert "only only.com may be fetched (strict policy)" in strict.status()


def test_the_manifest_and_the_changelog_never_hold_a_host(st):
    import json
    from dataclasses import asdict
    acc = access(st)
    acc.allow(["secret-host.invalid"], save=True, ask_by="claude")
    acc.deny(["secret-host.invalid"])
    acc.allow(["another-host.invalid"], save=True)
    [info] = [i for i in introspect.layers(st) if i.name == "net"]
    text = introspect.explain([info], "net")
    assert "invalid" not in text and "claude" not in text and "allowed a host" in text and "denied a host" in text
    assert "invalid" not in json.dumps(asdict(info.manifest)) and info.type.name == "PACK" and not info.private and len(info.manifest.capabilities) == 3
    with open(path(st), "rb") as f:
        assert b"another-host.invalid" in f.read()      # the body holds it; only the manifest must not


def test_a_deny_whose_write_fails_still_closes_the_host_and_says_net_tmk_holds_it(st):
    class Broken:
        def save(self, doc, by="host", reason=""):
            raise OSError(28, "No space left on device")

    acc = access(st, flag=("flag.com",), on=True)
    acc.allow(["kept.com", "other.com"], save=True)
    acc.allow(["sess.com"])
    good = acc._layer
    acc._layer = Broken()
    lines = acc.deny(["kept.com", "sess.com", "flag.com"])
    assert "removed for this session" not in lines[1] and "could not be written" in lines[0] and "No space left on device" in lines[0] and "still holds it" in lines[0]
    assert "could not be written" not in lines[1] and "could not be written" not in lines[2]      # only what net.tmk holds
    assert not acc.listed("kept.com") and not acc.listed("sess.com") and not acc.listed("flag.com") and acc.listed("other.com")
    assert acc.net.allow == ("other.com",)      # access was never left open
    acc._layer = good
    acc.deny(["nothing.com", "other.com"])      # the next write that works takes the first out of the file too
    assert access(st).names() == ()


def test_deny_forgets_a_kept_host_the_policy_refused_so_it_is_no_longer_listed_as_not_used(st):
    access(st).allow(["old.com"], save=True)
    acc = access(st, policy=P.effective(P.replace(P.STRICT, name="lists", hosts=("a.com",))))
    assert acc.inert == ["old.com"] and "old.com" in acc.status()
    acc.deny(["old.com"])
    assert acc.inert == [] and "not used" not in acc.status() and "old.com" not in access(st, policy=P.DEV).names()


def test_allow_says_what_is_in_force_not_what_the_line_asked(st):
    acc = access(st, flag=("flag.com",), on=True)
    [line] = acc.allow(["flag.com"])
    assert line == "flag.com: allowed for this session (your own network is open to it, also after web text)"      # the flag gives it that already
    [line] = acc.allow(["plain.com"])
    assert line == "plain.com: allowed for this session (on a request of yours it reaches your own network too; after web text only with --lan)"
    acc.allow([".example.com"], lan=True)
    [line] = acc.allow(["a.example.com"])
    assert "your own network is open to it" in line      # the wildcard that covers it has --lan


@pytest.mark.parametrize("flag, word", [("[::1]", "[::1]"), ("[::1]", "::1"), (".lan", ".lan"), ("host.example.", "host.example"), ("Host.Example", "HOST.example.")])
def test_deny_takes_a_name_exactly_as_net_shows_it_even_when_it_is_not_a_clean_host(st, flag, word):
    acc = access(st, flag=(flag,), on=True)
    hosts = NA.parse_deny([word], acc.names())
    assert len(hosts) == 1 and "removed (--net-allow)" in acc.deny(hosts)[0] and acc.names() == ()


def test_net_allow_stays_as_strict_and_deny_without_an_entry_is_as_strict_too():
    for word in ("[::1]x", ".lan", "a b", "host.example:80"):
        with pytest.raises(ValueError):
            NA.parse_allow([word])
        with pytest.raises(ValueError):
            NA.parse_deny([word])
    assert NA.parse_deny(["[::1]"]) == ["::1"]      # nothing listed under that form: read as a host name, as before


class Flaky:
    """The layer of an access whose writes can be made to fail and work again."""

    def __init__(self, real):
        self.real, self.fail = real, False

    def save(self, doc, by="host", reason=""):
        if self.fail:
            raise OSError(28, "No space left on device")
        return self.real.save(doc, by=by, reason=reason)


def flaky(st, hosts):
    acc = access(st)
    acc.allow(hosts, save=True)
    acc._layer = layer = Flaky(acc._layer)
    return acc, layer


def test_a_deny_whose_write_failed_is_written_by_the_same_line_typed_again(st):
    acc, layer = flaky(st, ["evil.example", "keep.example"])
    layer.fail = True
    [line] = acc.deny(["evil.example"])
    assert "still holds it" in line and not acc.listed("evil.example") and "net.tmk is behind" in acc.status() and "evil.example" in acc.status()
    layer.fail = False
    [line] = acc.deny(["evil.example"])      # the message advised it
    assert line == "evil.example: removed (kept in net.tmk)" and "net.tmk is behind" not in acc.status()
    assert access(st).names() == ("keep.example",)      # a restart: gone for good, the other one kept


def test_a_deny_that_fails_twice_still_says_net_tmk_holds_it_and_never_that_it_was_not_on_the_list(st):
    acc, layer = flaky(st, ["evil.example", "keep.example"])
    layer.fail = True
    acc.deny(["evil.example"])
    [line] = acc.deny(["evil.example"])
    assert "was not on the list" not in line and "could not be written" in line and "still holds it" in line
    assert access(st).names() == ("evil.example", "keep.example")      # the file is as it was: nothing lied about it
    layer.fail = False
    acc.deny(["evil.example"])
    assert access(st).names() == ("keep.example",)


def test_a_failed_deny_of_the_only_saved_host_is_written_later(st):
    acc, layer = flaky(st, ["only.example"])
    layer.fail = True
    assert "still holds it" in acc.deny(["only.example"])[0] and acc.names() == ()
    layer.fail = False
    assert acc.deny(["only.example"]) == ["only.example: removed (kept in net.tmk)"]
    assert access(st).names() == ()


def test_any_deny_or_a_saved_allow_that_works_writes_a_file_that_is_behind(st):
    acc, layer = flaky(st, ["a.example", "b.example", "c.example"])
    layer.fail = True
    acc.deny(["a.example"])
    layer.fail = False
    [line] = acc.deny(["nothing.example"])      # another host: the file is written all the same
    assert "was not on the list" in line and access(st).names() == ("b.example", "c.example")
    layer.fail = True
    acc.deny(["b.example"])
    layer.fail = False
    acc.allow(["d.example"], save=True)
    assert access(st).names() == ("c.example", "d.example") and "behind" not in acc.status()


def test_a_deny_that_fails_names_the_other_hosts_the_file_still_holds(st):
    acc, layer = flaky(st, ["a.example", "b.example"])
    layer.fail = True
    acc.deny(["a.example"])
    lines = acc.deny(["b.example"])
    assert "b.example: removed" in lines[0] and "still holds a.example" in lines[-1]


def test_a_request_beside_a_turn_sees_the_standing_hosts_and_never_the_once_hosts(st):
    a = access(st)
    a.allow(["kept.example", "session.example"], save=False)
    a.begin_once(["once.example"])
    assert a.names() == ("kept.example", "once.example", "session.example") and a.standing_names() == ("kept.example", "session.example")
    assert a.listed("once.example") and not a.standing_listed("once.example") and a.standing_listed("kept.example")
    a.end_once()
    assert a.standing_names() == a.names()
    a.deny(["kept.example"])
    assert not a.standing_listed("kept.example")      # read live: a :net-deny counts for the next ask


def test_the_lists_can_be_read_while_they_change(st):
    import threading
    a = access(st)
    stop, errors = threading.Event(), []

    def reader():
        while not stop.is_set():
            try:
                a.names(), a.standing_names(), a.lan_names()
            except RuntimeError as e:      # "dictionary changed size during iteration"
                errors.append(e)
    t = threading.Thread(target=reader)
    t.start()
    for i in range(300):
        a.allow([f"h{i % 20}.example"])
        a.deny([f"h{(i + 7) % 20}.example"])
    stop.set()
    t.join()
    assert errors == []


# ---- the hosts that requests of apps wait for -----------------------------------------------------------------------------------------------
def test_wants_gives_one_question_for_the_hosts_of_one_app_and_ends_it_with_the_answer():
    now = [0.0]
    wants = NA.Wants(clock=lambda: now[0])
    a, b = wants.want("todo", "a.example", False), wants.want("todo", "b.example", False)
    assert wants.want("todo", "a.example", False) is a and wants.want("other", "c.example", False) is not a      # one Event for one question
    q = wants.pending(lambda h: False)
    assert q == NA.Question(("a.example", "b.example"), app="todo", requested=True) and q.answer("session") == "session"
    wants.settle(q, True)
    assert a.is_set() and b.is_set()
    assert wants.pending(lambda h: False).app == "other"      # the next app's question is the next one


def test_wants_drops_what_is_allowed_by_now_and_what_nobody_asks_for_any_more():
    now = [0.0]
    wants = NA.Wants(clock=lambda: now[0])
    gone, typed = wants.want("todo", "a.example", False), wants.want("todo", "b.example", False)
    assert wants.pending(lambda h: h == "b.example").hosts == ("a.example",) and typed.is_set() and not gone.is_set()      # the user typed `:net-allow b.example`
    now[0] += NA.Wants.STALE + 1      # the request that waited was stopped: it asks no more
    assert wants.pending(lambda h: False) is None and gone.is_set()


def test_wants_does_not_ask_again_for_a_refused_host_unless_the_user_asked_for_the_request_themselves():
    wants = NA.Wants()
    q = NA.Question(("a.example",), app="todo", requested=True)
    wants.want("todo", "a.example", False)
    wants.settle(q, False)      # they said no
    assert wants.want("todo", "a.example", False).is_set() and wants.pending(lambda h: False) is None      # a timer of the app: refused at once, nothing to ask
    again = wants.want("todo", "a.example", True)      # their own click: they are asked again
    assert not again.is_set() and wants.pending(lambda h: False).hosts == ("a.example",)


def test_wants_asks_a_new_host_only_when_the_cockpit_may():
    wants = NA.Wants()
    assert wants.want("todo", "a.example", True, may=lambda: False) is None and wants.pending(lambda h: False) is None
    first = wants.want("todo", "a.example", True)
    assert wants.want("todo", "a.example", True) is first
    assert wants.want("todo", "a.example", True, may=lambda: False) is None and wants.pending(lambda h: False) is None      # the app was redefined by web text meanwhile: the question goes
    second = wants.want("todo", "b.example", True)
    wants.release()
    assert second.is_set()


def test_wants_keeps_an_earlier_no_when_the_request_is_not_one_that_may_be_asked():
    wants = NA.Wants()
    wants.want("todo", "a.example", True)
    wants.settle(NA.Question(("a.example",), app="todo", requested=True), False)      # they said no
    assert wants.want("todo", "a.example", True, may=lambda: False) is None      # a click the cockpit may not ask about: nothing is asked
    assert wants.want("todo", "a.example", False).is_set()      # and the no is still theirs: a request nobody asked for is refused at once
    assert not wants.want("todo", "a.example", True).is_set()      # their own click, where the cockpit may: asked again
