"""Opt-in HTTP GET for the `curl` builtin and for brains (`--net`). Plain sockets on purpose: no proxy variables, no automatic
redirects, no hidden retries, so every rule below is enforced on the address we really connect to.

Rules: http and https only, no credentials in URLs, 256 KB of body, 15 s of wall time for the whole fetch (a slow drip is cut),
3 redirects. An address that is not globally routable (loopback, private, link-local, CGNAT, multicast, IPv4-mapped, NAT64 ...)
is refused unless the host name is on the `lan` list (which is the allowlist unless given apart: a host the user allows from inside
tmk-os reaches public addresses only, unless they said `--lan`), or the caller names it for this call (`lan_extra`: the hosts of the user's own turn,
`NetAccess.once_lan`) or says the URL is one the user typed (`private`, the first hop only). The name is resolved once, the answer is checked, and the connection goes
to that very address with the original Host header and TLS name, so a DNS rebind cannot swap in a private address between the
check and the connect. Every redirect hop is checked again."""

from __future__ import annotations

import ipaddress
import re
import shlex
import socket
import ssl
import time
from dataclasses import dataclass, replace
from urllib.parse import quote, urljoin, urlsplit

MAX_BYTES = 256 * 1024
TIMEOUT = 15.0
MAX_REDIRECTS = 3
USER_AGENT = "tmk-os"
_HEADER_CAP = 64 * 1024
_LINE_CAP = 1024      # a chunk-size line (hex digits and extensions) never needs more
# ipaddress.is_global says yes to these (or differs between Python versions); they only ever reach private hosts
_LOCAL = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10", "0.0.0.0/32",
                                           "::1/128", "::/128", "fc00::/7", "fe80::/10")]
_REFUSED = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")]


class NetError(Exception):
    """A fetch that was refused or failed; the message is plain text for the user."""


@dataclass(frozen=True)
class Response:
    status: int
    type: str  # media type without parameters, lower case ("" when the server sent none)
    body: bytes
    truncated: bool  # the body was cut at the size cap
    local: bool = False  # every hop connected to a local address (`local_addr`: this machine or its network), none to the public web


def _resolve(host):
    """Every address `host` resolves to (what getaddrinfo answers)."""
    return list(dict.fromkeys(i[4][0] for i in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))


def _connect(ip, port, timeout):
    s = socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect((ip, port))
    except BaseException:
        s.close()
        raise
    return s


def public(ip):
    """True when `ip` (a string) is a globally routable unicast address."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_global and not a.is_multicast and not any(a in n for n in _REFUSED if n.version == a.version)


def local_addr(ip):
    """True when `ip` (a string) is this machine or its own network: loopback, RFC 1918, ULA, link-local, CGNAT. An IPv4-mapped (`::ffff:a.b.c.d`) or NAT64
    address is no such address, whatever it maps to: a dual-stack host sends it to a public machine."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in _LOCAL if n.version == a.version)


def unmovable(host):
    """True when no outside DNS answer can move `host` to a private address: an address itself, `localhost` and a `.local` name (mDNS). Any other name is
    answered by a resolver that whoever owns its domain controls."""
    host = host.lower().rstrip(".").strip("[]")
    return not public(host) if _is_ip(host) else host == "localhost" or host.endswith(".local")


def on_allowlist(host, allow):
    """`example.com` matches exactly; `.example.com` matches example.com and every subdomain."""
    host = host.lower().rstrip(".")
    for e in allow:
        e = e.strip().lower().strip("[]").rstrip(".")
        if host == e.lstrip(".") or (e.startswith(".") and host.endswith(e)):
            return True
    return False


class Net:
    """`allow`: the host names a brain may fetch. `lan`: those of them that may resolve to a non-public address (default: all of `allow`).
    `hosts`: the policy's allowlist, None = any host; when it is a tuple, no fetch of anybody (a typed curl too) goes to a host outside it,
    on any redirect hop. `allow` and `lan` are read at every hop: tmk/netaccess.py changes them while the user works.
    The remaining keywords are the caps, and the resolver and connector (tests inject their own; there is no other use for them)."""

    def __init__(self, allow=(), hosts=None, lan=None, *, max_bytes=MAX_BYTES, timeout=TIMEOUT, max_redirects=MAX_REDIRECTS, resolve=_resolve,
                 connect=_connect, clock=time.monotonic):
        self.allow, self.hosts = tuple(allow), None if hosts is None else tuple(hosts)
        self.lan = self.allow if lan is None else tuple(lan)
        self.max_bytes, self.timeout, self.max_redirects = max_bytes, timeout, max_redirects
        self._resolve, self._connect, self._clock = resolve, connect, clock

    def fetch(self, url, allowlist_only=False, permit=None, private=False, lan_extra=()):
        """GET `url`, following redirects. A non-2xx answer is returned, not raised; refusals and failures raise NetError. `permit(host)`: a test
        of the caller's own for this one call, asked at every hop on top of the rules above (and read live, so a change made while the fetch runs
        counts): the reason when the host may not be fetched, else "". The brain service uses it for what its client may reach. `private`: the host
        of `url` itself may be a private address (the user typed the URL: `curl http://localhost:8080`); a redirect hop is checked as ever. `lan_extra`:
        host names that may reach a private address in this call only, on top of `lan` (the hosts of the user's own turn: `NetAccess.once_lan`; the
        shared `lan` is the user's standing choice and is read by every other caller too). A name gets that on the first hop only, like `private`: a
        redirect, or a page, may name a host whose DNS an outsider answers. An address, `localhost` and a `.local` name (`unmovable`) keep it on the later hops
        only while every hop so far connected to a local address (`local_addr`): after a public hop the page chose the target, so it gets the plain allowlist and no
        LAN of the turn (the user's own `lan` list still holds)."""
        deadline = self._clock() + self.timeout

        def left():
            t = deadline - self._clock()
            if t <= 0:
                raise NetError(f"timed out after {self.timeout:g} s")
            return t

        local = True
        for hop in range(self.max_redirects + 1):
            resp, nxt, private_hop = self._get(url, allowlist_only, left, permit, private and hop == 0,
                                               lan_extra if hop == 0 else tuple(h for h in lan_extra if local and unmovable(h)))
            local = local and private_hop
            if nxt is None:
                return replace(resp, local=local)
            url = nxt
        raise NetError(f"more than {self.max_redirects} redirects")

    def _get(self, url, allowlist_only, left, permit=None, private=False, lan_extra=()):
        """One hop: (Response, None, private), or (None, next url, private) on a redirect. `private`: the address it connected to is not a public one."""
        host, port, tls, target = self._parse(url)
        if self.hosts is not None and not on_allowlist(host, self.hosts):
            raise NetError(f"{host} is not a host the policy allows")
        if allowlist_only and not on_allowlist(host, self.allow):
            raise NetError(f"{host} is not on the allowlist of this request")
        if permit is not None and (why := permit(host)):
            raise NetError(why)
        sock, ip = self._open(host, port, private or on_allowlist(host, self.lan) or on_allowlist(host, lan_extra), left)
        try:
            if tls:
                sock.settimeout(left())
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            sock.settimeout(left())
            sock.sendall(self._request(host, port, tls, target))
            return (*self._read(sock, url, left), local_addr(ip))
        except NetError:
            raise
        except TimeoutError:
            raise NetError(f"timed out after {self.timeout:g} s") from None
        except (OSError, ssl.SSLError) as e:
            raise NetError(f"cannot fetch from {host}: {e}") from None
        finally:
            sock.close()

    @staticmethod
    def _parse(url):
        if not url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
            raise NetError("the URL has spaces or control characters")
        try:
            u = urlsplit(url)
            port = u.port  # raises on a bad port
        except ValueError:
            raise NetError("the URL is malformed") from None
        if u.scheme not in ("http", "https"):
            raise NetError(f"only http and https URLs are allowed, not {u.scheme or 'a bare name'}:")
        if "@" in u.netloc:
            raise NetError("credentials in a URL are not allowed")
        host = (u.hostname or "").rstrip(".")
        if not host:
            raise NetError("the URL has no host")
        try:
            host = host.encode("idna").decode()
        except UnicodeError:
            raise NetError("the URL has a bad host name") from None
        tls = u.scheme == "https"
        path = quote(u.path or "/", safe="/%:@!$&'()*+,;=~-._[]")
        return host, port or (443 if tls else 80), tls, path + ("?" + quote(u.query, safe="=&%+:/?@!$'()*,;~-._[]") if u.query else "")

    def _open(self, host, port, lan, left):
        """Resolve once, check, and connect to one of the checked addresses: (the socket, the address)."""
        try:
            addrs = [host] if _is_ip(host) else self._resolve(host)
        except OSError as e:
            raise NetError(f"cannot resolve {host}: {e.strerror or e}") from None
        if not addrs:
            raise NetError(f"cannot resolve {host}")
        if not lan:
            bad = [a for a in addrs if not public(a)]
            if bad:
                raise NetError(f"{host} is not a public address ({bad[0]}); only the user can allow that, with :net-allow {host} --lan")
        err = None
        for ip in addrs:
            try:
                return self._connect(ip, port, left()), ip
            except TimeoutError:
                raise NetError(f"timed out after {self.timeout:g} s") from None
            except OSError as e:
                err = e
        raise NetError(f"cannot connect to {host}: {err.strerror or err}")

    @staticmethod
    def _request(host, port, tls, target):
        name = f"[{host}]" if ":" in host else host
        if port != (443 if tls else 80):
            name += f":{port}"
        return (f"GET {target} HTTP/1.1\r\nHost: {name}\r\nUser-Agent: {USER_AGENT}\r\nAccept: */*\r\n"
                f"Accept-Encoding: identity\r\nConnection: close\r\n\r\n").encode()

    def _read(self, sock, url, left):
        buf = b""
        while b"\r\n\r\n" not in buf:
            if len(buf) > _HEADER_CAP:
                raise NetError("the response headers are too long")
            sock.settimeout(left())
            chunk = sock.recv(8192)
            if not chunk:
                raise NetError("the server closed the connection without an answer")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        m = re.match(r"HTTP/1\.[01] (\d{3})", lines[0])
        if not m:
            raise NetError("the server did not answer with HTTP")
        status = int(m.group(1))
        hdr = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        if status in (301, 302, 303, 307, 308):
            if not hdr.get("location"):
                raise NetError("a redirect without a location")
            return None, urljoin(url, hdr["location"])
        body, cut = self._body(sock, rest, hdr, left)
        return Response(status, hdr.get("content-type", "").split(";")[0].strip().lower(), body, cut), None

    def _body(self, sock, buf, hdr, left):
        """(body, truncated). Reads at most max_bytes + 1 so a body of exactly the cap is not reported as cut."""
        want, state = self.max_bytes + 1, {"buf": buf, "eof": False}

        def more():
            sock.settimeout(left())
            c = sock.recv(65536)
            state["eof"] = not c
            state["buf"] += c

        def take(n):
            while len(state["buf"]) < n and not state["eof"]:
                more()
            out, state["buf"] = state["buf"][:n], state["buf"][n:]
            return out

        def line():
            while b"\r\n" not in state["buf"] and not state["eof"]:
                if len(state["buf"]) > _LINE_CAP:
                    raise NetError("the server sent a broken chunked body")
                more()
            ln, _, state["buf"] = state["buf"].partition(b"\r\n")
            if len(ln) > _LINE_CAP:
                raise NetError("the server sent a broken chunked body")
            return ln

        if "chunked" in hdr.get("transfer-encoding", "").lower():
            body = b""
            while len(body) < want:
                try:
                    size = int(line().split(b";")[0].strip() or b"x", 16)
                except ValueError:
                    raise NetError("the server sent a broken chunked body") from None
                if size == 0:
                    break
                body += take(min(size, want - len(body)))
                if len(body) < want:
                    take(2)
        else:
            n = int(hdr["content-length"]) if hdr.get("content-length", "").isdigit() else None
            body = take(want if n is None else min(n, want))
            if n is not None and len(body) < min(n, want):
                raise NetError("the server closed the connection early")
        return body[:self.max_bytes], len(body) > self.max_bytes


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def parse_curl(args):
    """`curl` arguments -> (url, output path or None). Supports -s, -L, -o FILE (also combined, e.g. -sLo FILE) and quotes; they
    change nothing here (we always follow redirects up to the cap and print no progress). Any other flag is an error naming it.
    A URL without a scheme gets https://."""
    try:
        words = shlex.split(args) if isinstance(args, str) else list(args)
    except ValueError as e:
        raise NetError(f"curl: {e}") from None
    url = out = None
    i = 0
    while i < len(words):
        w, i = words[i], i + 1
        if len(w) > 1 and w[0] == "-":
            for j, c in enumerate(w[1:], 1):
                if c == "o":
                    out = w[j + 1:] or (words[i] if i < len(words) else None)
                    i += 0 if w[j + 1:] else 1
                    if not out:
                        raise NetError("curl: -o needs a file name")
                    break
                if c not in "sL":
                    raise NetError(f"curl: the option {w if w.startswith('--') else '-' + c} is not supported (only -s, -L, -o FILE)")
        elif url is None:
            url = w
        else:
            raise NetError("curl: only one URL is supported")
    if not url:
        raise NetError("curl: no URL given")
    return (url if re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", url) else "https://" + url), out
