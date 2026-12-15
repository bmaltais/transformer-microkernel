"""tmk/net.py: caps, address rules, redirects and rebinding, against a local server and a patched resolver (no real network)."""
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk.net import (
    Net,
    NetError,
    local_addr,
    on_allowlist,
    parse_curl,
    public,
    unmovable,
)

SEEN = []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, status, body=b"", ctype="text/plain; charset=utf-8", extra=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        SEEN.append((self.path, dict(self.headers)))
        p = self.path
        if p == "/hello":
            self.reply(200, b"hello", "text/html; charset=utf-8")
        elif p == "/big":
            self.reply(200, b"x" * 300_000)
        elif p == "/exact":
            self.reply(200, b"y" * 1000)
        elif p == "/missing":
            self.reply(404, b"nope")
        elif p == "/loop":
            self.reply(302, extra=[("Location", "/loop")])
        elif p == "/a":
            self.reply(301, extra=[("Location", "/b")])
        elif p == "/b":
            self.reply(302, extra=[("Location", "/hello")])
        elif p == "/private":
            self.reply(302, extra=[("Location", "http://10.0.0.5/secret")])
        elif p == "/same":
            self.reply(302, extra=[("Location", f"http://nas.example:{self.server.server_port}/hello")])
        elif p == "/other":
            self.reply(302, extra=[("Location", f"http://localhost:{self.server.server_port}/hello")])
        elif p == "/chunked":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for part in (b"abc", b"defgh"):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
            self.wfile.write(b"0\r\n\r\n")
        elif p == "/endless-chunk-line":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for _ in range(100_000):     # a chunk-size line that never ends
                    self.wfile.write(b";" * 8192)
                    self.wfile.flush()
            except OSError:
                pass
        elif p == "/drip":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b".")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def url(server):
    SEEN.clear()
    return f"http://127.0.0.1:{server.server_port}"


def local(**kw):
    return Net(allow=("127.0.0.1",), **kw)


def test_fetch_returns_status_type_body_and_sends_ua_and_host(url):
    r = local().fetch(url + "/hello")
    assert (r.status, r.type, r.body, r.truncated) == (200, "text/html", b"hello", False)
    assert SEEN[0][1]["User-Agent"] == "tmk-os" and SEEN[0][1]["Host"] == url.split("//")[1]
    assert local().fetch(url + "/missing").status == 404


def test_loopback_is_refused_unless_allowlisted(url):
    with pytest.raises(NetError, match="not a public address"):
        Net().fetch(url + "/hello")
    assert SEEN == []


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "224.0.0.1",
                                "0.0.0.0", "::1", "::", "fe80::1", "fd00::1", "ff02::1", "::ffff:8.8.8.8", "64:ff9b::808:808",
                                "2002:7f00:1::1", "not-an-ip"])
def test_non_public_addresses(ip):
    assert not public(ip)


@pytest.mark.parametrize("ip", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_public_addresses(ip):
    assert public(ip)


def test_allowlist_matching():
    assert on_allowlist("example.com", ["example.com"]) and on_allowlist("EXAMPLE.com.", ["example.com"])
    assert not on_allowlist("sub.example.com", ["example.com"])
    assert on_allowlist("sub.example.com", [".example.com"]) and on_allowlist("example.com", [".example.com"])
    assert not on_allowlist("badexample.com", [".example.com"]) and not on_allowlist("example.com.evil.org", [".example.com"])
    assert on_allowlist("::1", ["[::1]"])


def test_size_cut_and_exact_size(url):
    r = local().fetch(url + "/big")
    assert len(r.body) == 256 * 1024 and r.truncated
    assert not local(max_bytes=1000).fetch(url + "/exact").truncated
    assert local(max_bytes=999).fetch(url + "/exact").truncated


def test_a_chunk_size_line_has_a_length_cap(url):
    with pytest.raises(NetError, match="broken chunked body"):
        local(timeout=3).fetch(url + "/endless-chunk-line")


def test_chunked_body_and_cut(url):
    assert local().fetch(url + "/chunked").body == b"abcdefgh"
    r = local(max_bytes=4).fetch(url + "/chunked")
    assert r.body == b"abcd" and r.truncated


def test_drip_feed_is_cut_by_the_total_time(url):
    t = time.monotonic()
    with pytest.raises(NetError, match="timed out"):
        local(timeout=0.4).fetch(url + "/drip")
    assert time.monotonic() - t < 1.5


def test_redirects_are_followed_and_capped(url):
    assert local().fetch(url + "/a").body == b"hello"
    with pytest.raises(NetError, match="more than 3 redirects"):
        local().fetch(url + "/loop")
    assert len(SEEN) == 4 + 3  # the /loop hits (1 + 3 redirects) after the three hops of /a
    with pytest.raises(NetError, match="more than 1 redirects"):
        local(max_redirects=1).fetch(url + "/a")


def test_redirect_to_a_private_address_is_refused(url):
    with pytest.raises(NetError, match=r"10\.0\.0\.5 is not a public address"):
        local().fetch(url + "/private")


def test_allowlist_only_checks_every_hop(url):
    assert local().fetch(url + "/hello", allowlist_only=True).status == 200
    with pytest.raises(NetError, match="not on the allowlist"):
        Net().fetch(url + "/hello", allowlist_only=True)
    with pytest.raises(NetError, match="localhost is not on the allowlist"):
        local(resolve=lambda h: ["127.0.0.1"]).fetch(url + "/other", allowlist_only=True)


def test_dns_rebind_cannot_slip_through(server):
    """The name resolves to a public address for the check and to loopback afterwards: we must connect to what we checked."""
    answers, dialled = iter([["93.184.216.34"], ["127.0.0.1"], ["127.0.0.1"]]), []

    def connect(ip, port, timeout):
        dialled.append(ip)
        raise ConnectionRefusedError(111, "refused")

    net = Net(resolve=lambda h: next(answers), connect=connect)
    with pytest.raises(NetError, match="cannot connect"):
        net.fetch("http://rebind.test/x")
    assert dialled == ["93.184.216.34"]


def test_host_header_and_tls_name_follow_the_url_not_the_address(server):
    SEEN.clear()
    import socket

    def connect(ip, port, timeout):
        assert ip == "93.184.216.34"
        return socket.create_connection(("127.0.0.1", server.server_port), timeout)

    net = Net(resolve=lambda h: ["93.184.216.34"], connect=connect)
    assert net.fetch("http://rebind.test:8080/hello").body == b"hello"
    assert SEEN[0][1]["Host"] == "rebind.test:8080"


def test_one_bad_answer_refuses_the_host():
    net = Net(resolve=lambda h: ["93.184.216.34", "10.0.0.1"], connect=lambda *a: pytest.fail("connected"))
    with pytest.raises(NetError, match="not a public address"):
        net.fetch("http://mixed.test/")


@pytest.mark.parametrize("bad", ["ftp://example.com/x", "file:///etc/passwd", "http://user:pw@example.com/", "http://example.com:99999/",
                                 "http:///x", "http://exa mple.com/", "http://example.com/\r\nX: y", "http://[::1/"])
def test_bad_urls(bad):
    with pytest.raises(NetError):
        Net(resolve=lambda h: ["93.184.216.34"], connect=lambda *a: pytest.fail("connected")).fetch(bad)


def test_proxy_variables_are_ignored(url, monkeypatch):
    for v in ("http_proxy", "HTTP_PROXY", "https_proxy", "all_proxy"):
        monkeypatch.setenv(v, "http://127.0.0.1:9")
    assert local().fetch(url + "/hello").body == b"hello"


def test_parse_curl():
    assert parse_curl("-s -L https://a.b/x") == ("https://a.b/x", None)
    assert parse_curl('-sL -o "my file.txt" example.com/a') == ("https://example.com/a", "my file.txt")
    assert parse_curl("-so out.bin http://a.b") == ("http://a.b", "out.bin")
    assert parse_curl("http://a.b -ofile") == ("http://a.b", "file")
    for args, word in [("-X POST http://a", "-X"), ("--silent http://a", "--silent"), ("-sk http://a", "-k")]:
        with pytest.raises(NetError, match=word):
            parse_curl(args)
    for args in ["", "-s", "-o", "a b", '"unclosed']:
        with pytest.raises(NetError):
            parse_curl(args)


# ---- review of #15: one matcher for the allowlist ---------------------------------------------------------------------------------
@pytest.mark.parametrize("url, allow", [
    ("http://a.example/x", ("a.example",)), ("http://A.Example./x", ("a.example",)), ("http://a.example/x", (" A.EXAMPLE. ",)),
    ("http://sub.a.example/", (".a.example",)), ("http://a.example/", (".a.example",)), ("http://xa.example/", (".a.example",)),
    ("http://sub.a.example/", ("a.example",)), ("http://[::1]:80/", ("[::1]",)), ("http://b.example/", ("a.example", "b.example")),
    ("http://a.example/", ()), ("http://evil-a.example/", (".a.example",)), ("http://a.example.evil.com/", ("a.example",))])
def test_the_gate_and_the_net_agree_on_who_is_on_a_list(url, allow):
    from tmk import policy as P
    from tmk.gate import Gate
    host, *_ = Net._parse(url)
    assert (Gate(P.STRICT, net_allow=allow).url_problem(url) == "") is on_allowlist(host, allow)


# ---- #47: the hosts a brain may fetch and the hosts that may reach this machine's network are two lists ---------------------------------------------
def test_lan_defaults_to_the_allowlist_so_existing_callers_keep_what_they_had(url):
    assert Net(allow=("127.0.0.1",)).lan == ("127.0.0.1",)
    assert local().fetch(url + "/hello").body == b"hello"
    assert Net(allow=("127.0.0.1",), lan=()).lan == ()


def test_a_host_on_the_allowlist_but_not_on_lan_reaches_public_addresses_only_and_the_message_says_what_to_type(url):
    net = Net(allow=("127.0.0.1",), lan=())
    with pytest.raises(NetError, match=r":net-allow 127\.0\.0\.1 --lan"):
        net.fetch(url + "/hello", allowlist_only=True)
    assert SEEN == []
    net.lan = ("127.0.0.1",)      # NetAccess changes the lists in the object while the user works: the next fetch reads them
    assert net.fetch(url + "/hello", allowlist_only=True).body == b"hello"


def test_the_message_for_a_host_that_is_not_allowed_names_the_host_and_tells_no_one_to_type_anything():
    with pytest.raises(NetError, match=r"other\.example is not on the allowlist of this request"):
        Net(allow=("a.example",)).fetch("http://other.example/", allowlist_only=True)


def test_a_redirect_hop_is_checked_against_both_lists_again(url):
    allowed = Net(allow=("127.0.0.1",), lan=("127.0.0.1",))
    with pytest.raises(NetError, match=r"10\.0\.0\.5 is not a public address"):      # the hop goes to a private address that is not on lan
        allowed.fetch(url + "/private")
    other = Net(allow=("127.0.0.1",), lan=("127.0.0.1",), resolve=lambda h: ["127.0.0.1"])
    with pytest.raises(NetError, match="localhost is not on the allowlist"):
        other.fetch(url + "/other", allowlist_only=True)
    other.allow, other.lan = ("127.0.0.1", "localhost"), ("127.0.0.1",)      # now the hop is allowed, but does not reach the machine's network
    with pytest.raises(NetError, match=r"localhost is not a public address"):
        other.fetch(url + "/other", allowlist_only=True)
    other.lan = ("127.0.0.1", "localhost")
    assert other.fetch(url + "/other", allowlist_only=True).body == b"hello"


def test_a_permit_of_the_caller_is_asked_at_every_hop_and_read_live(url):
    asked, refused = [], set()

    def permit(host):
        asked.append(host)
        return f"{host} is not for this caller" if host in refused else ""
    other = Net(allow=("127.0.0.1", "localhost"), lan=("127.0.0.1", "localhost"), resolve=lambda h: ["127.0.0.1"])
    assert other.fetch(url + "/other", allowlist_only=True, permit=permit).body == b"hello" and asked == ["127.0.0.1", "localhost"]      # the redirect is a second hop
    refused.add("localhost")      # changed between two hops of the next fetch: the first is let through, the second is not
    asked.clear()
    SEEN.clear()
    with pytest.raises(NetError, match="localhost is not for this caller"):
        other.fetch(url + "/other", allowlist_only=True, permit=permit)
    assert asked == ["127.0.0.1", "localhost"] and [p for p, _ in SEEN] == ["/other"]      # only the first hop was ever connected to


@pytest.mark.parametrize("host, fixed", [("10.0.0.5", True), ("127.0.0.1", True), ("[::1]", True), ("192.168.1.1", True), ("localhost", True), ("nas.local", True), ("NAS.local.", True),
                                         ("93.184.216.34", False), ("nas.example", False), ("localhost.example.com", False), ("local", False), ("nas.lan", False)])
def test_only_an_address_localhost_or_a_dot_local_name_cannot_be_moved_by_an_outside_dns(host, fixed):
    assert unmovable(host) is fixed


def test_lan_extra_gives_a_name_its_first_hop_and_a_fixed_host_every_hop(url, server):
    net = Net(allow=("nas.example", "localhost", "127.0.0.1"), lan=(), resolve=lambda h: ["127.0.0.1"])
    named = f"http://nas.example:{server.server_port}"
    assert net.fetch(named + "/hello", allowlist_only=True, lan_extra=("nas.example",)).body == b"hello"      # the first hop of a fetch the user's turn makes
    with pytest.raises(NetError, match="nas.example is not a public address"):      # a redirect to the same name: the DNS is not the user's
        net.fetch(url + "/same", allowlist_only=True, lan_extra=("127.0.0.1", "nas.example"))
    with pytest.raises(NetError, match="nas.example is not a public address"):
        net.fetch(named + "/same", allowlist_only=True, lan_extra=("nas.example",))
    assert net.fetch(url + "/other", allowlist_only=True, lan_extra=("127.0.0.1", "localhost")).body == b"hello"      # an address and localhost need no DNS
    with pytest.raises(NetError, match="localhost is not a public address"):
        net.fetch(url + "/other", allowlist_only=True, lan_extra=("127.0.0.1",))


def test_a_response_says_whether_every_hop_of_it_came_from_a_private_address(url, server):
    private = Net(allow=("127.0.0.1", "localhost"), resolve=lambda h: ["127.0.0.1"])
    assert private.fetch(url + "/hello", private=True).local is True      # an address of this machine
    assert private.fetch(url + "/other", allowlist_only=True, lan_extra=("127.0.0.1", "localhost")).local is True      # and a redirect to another such host
    public = Net(allow=("blog.example",), resolve=lambda h: ["93.184.216.34"], connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", server.server_port), t))
    assert public.fetch(f"http://blog.example:{server.server_port}/hello", allowlist_only=True).local is False      # a page of the web
    mixed = Net(allow=("blog.example", "localhost"), lan=(), resolve=lambda h: ["93.184.216.34" if h == "blog.example" else "127.0.0.1"],
                connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", server.server_port), t))
    with pytest.raises(NetError, match="localhost is not a public address"):      # a public page that sends the fetch to localhost: the page chose it
        mixed.fetch(f"http://blog.example:{server.server_port}/other", allowlist_only=True, lan_extra=("localhost",))


@pytest.mark.parametrize("ip, local", [("127.0.0.1", True), ("10.1.2.3", True), ("172.16.0.1", True), ("192.168.1.5", True), ("169.254.1.1", True), ("100.64.0.1", True),
                                       ("::1", True), ("fd12::1", True), ("fe80::1", True), ("93.184.216.34", False), ("::ffff:93.184.216.34", False),
                                       ("::ffff:127.0.0.1", False), ("64:ff9b::5db8:d822", False), ("2606:2800:220:1::1", False), ("nonsense", False)])
def test_only_this_machine_and_its_own_network_are_local_addresses(ip, local):
    assert local_addr(ip) is local


def test_a_name_that_resolves_to_an_ipv4_mapped_public_address_is_no_local_reply(server):
    mapped = Net(allow=("blog.example",), lan=("blog.example",), resolve=lambda h: ["::ffff:93.184.216.34"],
                 connect=lambda ip, port, t: socket.create_connection(("127.0.0.1", server.server_port), t))
    assert mapped.fetch(f"http://blog.example:{server.server_port}/hello", allowlist_only=True).local is False      # it reaches a public host on a dual-stack machine
    assert mapped.fetch(f"http://[::ffff:93.184.216.34]:{server.server_port}/hello", private=True).local is False      # and so does a typed one


def test_a_redirect_after_a_public_hop_gets_no_lan_but_the_users_own_lan_list_holds(url, server):
    resolve = lambda h: ["93.184.216.34" if h == "blog.example" else "127.0.0.1"]
    connect = lambda ip, port, t: socket.create_connection(("127.0.0.1", server.server_port), t)
    page = f"http://blog.example:{server.server_port}/other"
    net = Net(allow=("blog.example", "localhost"), lan=(), resolve=resolve, connect=connect)
    with pytest.raises(NetError, match="localhost is not a public address"):
        net.fetch(page, allowlist_only=True, lan_extra=("localhost", "127.0.0.1"))
    own = Net(allow=("blog.example", "localhost"), lan=("localhost",), resolve=resolve, connect=connect)      # the user typed :net-allow localhost --lan
    assert own.fetch(page, allowlist_only=True).local is False
