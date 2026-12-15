"""What the user lets a brain fetch, and how they change it while they work (#47): `:net`, `:net-allow`, `:net-deny`, the hosts of one own request and an
app's one-word question.

Pure: no cockpit, no engine, no network. The cockpit wires it (tmk/cockpit.py) and tests it with fakes (tests/test_netaccess.py).

The state, `NetAccess`: whether the network is on, the hosts a brain may fetch with where each came from (`--net-allow` at the start, net.tmk,
this session, or one turn's hosts, for that turn), which of them may reach a private address (`lan`: the hosts of the flag and those the user typed `--lan`
for), and a log of the changes. It pushes `allow` and `lan` into the one `Net` object at every change, which checks them again at every redirect hop. The hosts a brain fetches on the user's own turn that no web text shaped may
reach a private address too, for that turn (localhost and the LAN are as open to tmk as they are to a Claude Code that is asked to curl them), but not through `lan`:
that is shared with the apps' requests. The cockpit's own fetch asks `once_lan` and passes it to `Net.fetch(lan_extra=)`. It lasts until web text shapes the turn (`narrow_lan_once` takes all of it back: no LAN after a public page or hop without `--lan`); a name has it on the first hop only, an address, `localhost` and a `.local` name on the next hops too while every hop was local (`net.unmovable`). A host a question allowed, or the user
approved when it was held, reaches public addresses only. `closed` = the user typed `:net off`: nothing is allowed for a brain on its own. The lists change under a lock, because a request of the brain service reads them from a thread of its own
(`standing_listed`: what the user allowed for good or for the session, never a turn's `once` host, which belongs to the turn running beside it).

net.tmk (`PACK`, subtype `net`, `slots=False`, 0600, written by manifest.commit() through JsonLayer only: rule 13) holds the saved hosts and
the log of their changes. Its manifest says what it is in constant texts: no host is in a manifest or a changelog. It has no rollback slot
(an allowlist that came back from a slot could bring back a host the user denied: `:net-deny` is the undo of `:net-allow`) and a damaged file
is deleted, so it fails closed: nothing is allowed. An allow that is saved is written first and applied after: a failed write changes nothing. A deny
whose write fails takes the host out of this session all the same (access is never left open); net.tmk still holds it until a write works.

Who may widen: a typed line (`:net-allow`, `:net on`, a saved host), the answer to an app's question (a typed line too; the question of `:app DIR`, and the one put for a request of an app that waits for a host, `Wants`, for a host the user refused and asked again by their own click), an app of the user's own that lists a host (no question, for that app alone, nothing added here, and only while the network is on: `Cockpit._own_host`, `BrainService._unreachable`), a typed `curl` (it turns the
network on for itself, never after an explicit `:net off`; its first hop may be a private address) and, for one turn only, a brain's fetch of any host on a turn
the user began themselves (typed, or a click in a window web text did not make) that no web text shaped (`begin_once`: the host goes with the turn's end,
`Cockpit._free_hosts`). A new host on any other turn is not refused: the answer is held for the user's `:approve`, which allows its hosts for that run
(`begin_once` again, public addresses only), so the web trust of the answer is kept.
No action, UI callback, app or page widens it for good. The policy wins over all of it: a host that `Gate.host_problem` refuses is never added, and a
saved host the policy now refuses is not used."""

from __future__ import annotations

import functools
import ipaddress
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .gate import _show
from .jsonlayer import JsonLayer
from .layers import LayerError, LayerType
from .manifest import Capability
from .net import Net, NetError, on_allowlist, public, unmovable

NAME = "net.tmk"
MAX_SAVED = 64          # saved hosts, and the hosts of this session
MAX_LOG = 50            # changes the log keeps
MAX_FREE = 4            # hosts one answer of a brain may reach without being on the list (own turn, no web text)
MAX_APP_HOSTS = 8       # hosts an app may declare in [permissions]
MAX_TYPED = 8           # hosts on one :net-allow or :net-deny line
SHOWN_LOG = 8           # changes `:net` shows
SUMMARY = ("The hosts you allowed a brain to fetch from and kept (:net-allow HOST --save, or the answer always), and a log of those changes. "
           "A host here is a setting you can remove with :net-deny.")
CAPABILITIES = (Capability("command", "net-allow", ":net-allow wttr.in --save", "lets a brain fetch from a host; --save keeps it after a restart"),
                Capability("command", "net-deny", ":net-deny wttr.in", "takes a host out again"),
                Capability("command", "net", ":net", "shows the network, the hosts and the last changes"))
ALWAYS, NO, SESSION = "always", "no", "session"
ANSWERS = (SESSION, ALWAYS, NO)      # the exact words an app's question reads
_LABEL = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?")
_REASON = {"allow": "allowed a host", "deny": "denied a host"}


# ---- host names ------------------------------------------------------------------------------------------------------------------
def clean_host(text, wildcard=False):
    """(host, problem): the name as the fetch will compare it (as `Net._parse` does: IDNA as ASCII, lower case, no trailing dot) and "" as the
    problem, or ("", why not). A host name only: no scheme, port, path, user or space. An IP address is one too (a v6 one in brackets or not). A
    leading-dot wildcard (`.example.com`, which holds the name and every name under it) only when `wildcard` (the user typed it: nothing offers
    one) and with a dot inside (`.com` is refused)."""
    t = text.strip().lower() if isinstance(text, str) else ""
    if not t:
        return "", "give a host name"
    if len(t) > 253 or any(ord(c) <= 32 or ord(c) == 127 for c in t):
        return "", "a host name has no spaces or control characters and is at most 253 characters"
    if "://" in t or any(c in t for c in "/?#@\\"):
        return "", "give the host name only: no scheme, path or user, such as wttr.in"
    wild = t.startswith(".")
    if wild and not wildcard:
        return "", "a name that starts with a dot (every host under it) can only be typed by you"
    body = t[1:] if wild else t
    if body.startswith("[") and body.endswith("]"):
        body = body[1:-1]
    elif ":" in body and body.count(":") == 1:
        return "", "give the host name without a port"
    try:
        ip = ipaddress.ip_address(body)
    except ValueError:
        ip = None
    if ip is not None:
        return ("", "a wildcard cannot be an address") if wild else (str(ip), "")
    body = body.rstrip(".")
    if wild and "." not in body:
        return "", "a wildcard needs a dot inside, such as .example.com"
    try:
        ascii_ = body.encode("idna").decode("ascii")
    except UnicodeError:
        return "", "that is not a valid host name"
    if not ascii_ or not all(_LABEL.fullmatch(label) for label in ascii_.split(".")):
        return "", "that is not a valid host name"
    return ("." if wild else "") + ascii_, ""


def url_host(url):
    """The host a fetch of `url` goes to, as `Net` reads it (ASCII, lower case), or "" when it is no URL a fetch accepts."""
    try:
        return Net._parse(url)[0]
    except NetError:
        return ""


_TOKEN = re.compile(r"[^\s/@?#<>()\[\]\"'`,;:|\\]+")


def named_hosts(text):
    """The host names `text` names literally, as the fetch compares them (a bare name or the host of a URL; a name with a dot only)."""
    return frozenset(h for t in _TOKEN.findall(str(text)) if "." in (h := clean_host(t.rstrip(".?!"))[0]))


def shown_url(url):
    """`url` for the user to read before they allow it: whole, the host in its ASCII form (a look-alike letter shows as xn--), nothing unprintable."""
    try:
        u = urlsplit(url)
        if (host := url_host(url)) and u.hostname and not u.hostname.isascii():
            url = u._replace(netloc=host + (f":{u.port}" if u.port else "")).geturl()
    except ValueError:
        pass
    return _show(url)


def parse_allow(args):
    """`:net-allow HOST... [--save] [--lan]` -> (hosts, save, lan). ValueError says what to type."""
    hosts, save, lan = [], False, False
    for a in args:
        if a == "--save":
            save = True
        elif a == "--lan":
            lan = True
        elif a.startswith("--"):
            raise ValueError(f"unknown option {_show(a)[:20]}; usage: :net-allow HOST... [--save] [--lan]")
        else:
            hosts.append(a)
    return _hosts(hosts, "usage: :net-allow HOST... [--save] [--lan]", MAX_TYPED), save, lan


def _same(name):
    """A name as `on_allowlist` reads it, so a word the user types finds the entry `:net` shows (`[::1]`, `.lan`, a trailing dot)."""
    return name.strip().lower().strip("[]").rstrip(".")


def parse_deny(args, listed=()):
    """`:net-deny HOST...` -> hosts. A word that is exactly an entry of `listed` (as `:net` shows it) is taken as that entry, whatever its form: a
    flag host that `clean_host` would refuse or rewrite can still be taken out. Any other word must be a host name, as for `:net-allow`."""
    own = {_same(n): n for n in listed}
    if args and len(args) <= MAX_TYPED:
        found = [own.get(_same(w)) for w in args]
        return list(dict.fromkeys(f if f is not None else _hosts([w], "", 1)[0] for f, w in zip(found, args, strict=True)))
    return _hosts(args, "usage: :net-deny HOST...", MAX_TYPED)


def _hosts(words, usage, most):
    if not words:
        raise ValueError(usage)
    if len(words) > most:
        raise ValueError(f"at most {most} hosts on one line")
    out = []
    for w in words:
        host, why = clean_host(w, wildcard=True)
        if why:
            raise ValueError(f"{_show(w)[:60]}: {why}")
        out.append(host)
    return list(dict.fromkeys(out))


# ---- net.tmk ---------------------------------------------------------------------------------------------------------------------
def _empty():
    return {"subtype": "net", "version": 1, "hosts": [], "log": []}


def _text(v, n):
    return isinstance(v, str) and len(v) <= n and v.isprintable()


def _entry_ok(e, keys, ok):
    return isinstance(e, dict) and set(e) == keys and ok(e) and clean_host(e["host"], wildcard=True) == (e["host"], "")


def _valid(doc):
    if not (isinstance(doc, dict) and set(doc) == {"subtype", "version", "hosts", "log"} and doc["subtype"] == "net" and doc["version"] == 1
            and isinstance(doc["hosts"], list) and isinstance(doc["log"], list) and len(doc["hosts"]) <= MAX_SAVED and len(doc["log"]) <= MAX_LOG):
        return False
    hosts = [e.get("host") if isinstance(e, dict) else None for e in doc["hosts"]]
    return (len(set(hosts)) == len(hosts)
            and all(_entry_ok(e, {"host", "lan", "since"}, lambda e: type(e["lan"]) is bool and _text(e["since"], 10)) for e in doc["hosts"])
            and all(_entry_ok(e, {"at", "what", "host", "by"}, lambda e: e["what"] in _REASON and _text(e["at"], 16) and _text(e["by"], 80))
                    for e in doc["log"]))


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


def _locked(fn):
    """A method of NetAccess that changes or reads more than one field: one at a time with the others and with `names`."""
    @functools.wraps(fn)
    def run(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return run


@dataclass(frozen=True)
class Question:
    """What the cockpit asks and waits for: the hosts an app declared (`:app DIR`, [permissions] hosts). Nothing but the cockpit's own state."""
    hosts: tuple
    app: str = ""           # the app whose window runs its open triggers again once the hosts are allowed
    requested: bool = False     # put by requests of the app that wait for the answer (`Wants`): they go on by themselves, so nothing runs again

    def answer(self, text):
        """The word `text` is (exactly: session, always, no), else None: any other line is no answer."""
        word = " ".join(str(text).lower().split())
        return word if word in ANSWERS else None


class Wants:
    """The hosts that requests of apps are waiting for the user to allow (tmk/brainservice.py asks again and again, a quarter second apart, while it waits). `want`
    gives the Event that is set when the question about a host is over; `pending` is the next question to put (all the hosts of one app that waits, none that is
    allowed by now or that nobody has asked about lately: a request that was stopped); `settle` ends a question. A host the user refused is not asked again for a request
    nobody asked for (a timer of the app), only for a click, key or form of theirs (`attended`). Pure: the cockpit puts the question and sends the answer here."""

    STALE = 2.0             # seconds without a request asking again: it is gone, and so is its question

    def __init__(self, clock=time.monotonic):
        self._lock, self._clock = threading.Lock(), clock
        self._wait = {}     # (app, host) -> [Event, when a request last asked]
        self._no = set()    # (app, host) the user refused

    def want(self, app, host, attended, may=lambda: True):
        """The Event of the question about `host` for `app`, and a note that a request waits for it now. Already set for a refused host and a request nobody asked
        for. None when `may()` says no, asked at every look, so an app that was redefined by web text meanwhile loses its question and its no stays as it was."""
        if not may():
            with self._lock:
                self._wait.pop((app, host), None)
            return None
        key = (app, host)
        with self._lock:
            if key in self._no:
                if not attended:
                    done = threading.Event()
                    done.set()
                    return done
                self._no.discard(key)
            held = self._wait.get(key)
            if held is None:
                held = self._wait[key] = [threading.Event(), 0.0]
            held[1] = self._clock()
            return held[0]

    def asked(self, app, host):
        """The user said no to `host` for `app` (no click of theirs asked again since), or a question about it waits for their word: the app's own right to it is not used meanwhile."""
        with self._lock:
            return (app, host) in self._no or (app, host) in self._wait

    def pending(self, listed):
        """The next `Question` to put, or None. `listed(host)`: the user allowed it meanwhile (their own `:net-allow`): that question is over."""
        now, found = self._clock(), []
        with self._lock:
            for key, (done, seen) in list(self._wait.items()):
                if listed(key[1]) or now - seen > self.STALE:
                    del self._wait[key]
                    done.set()
                else:
                    found.append(key)
            if not found:
                return None
            app = found[0][0]
            return Question(tuple(h for a, h in found if a == app), app=app, requested=True)

    def settle(self, question, allowed):
        """The question was answered (`allowed`: the hosts are on the list now) or dropped for good: the requests that wait go on or give up."""
        with self._lock:
            for host in question.hosts:
                held = self._wait.pop((question.app, host), None)
                if not allowed:
                    self._no.add((question.app, host))
                if held is not None:
                    held[0].set()

    def release(self):
        """Nobody waits any more (the cockpit closes)."""
        with self._lock:
            for held in self._wait.values():
                held[0].set()
            self._wait.clear()


class WriteFailed(ValueError):
    """net.tmk could not be written. For an allow nothing was changed; a deny takes the host out of the session all the same."""

    def __init__(self, why):
        super().__init__(f"net.tmk could not be written ({why}): nothing was changed")
        self.why = why


class NetAccess:
    """`net`: the Net object whose `allow` and `lan` this changes (None = the policy forbids the network: every change is refused). `gate`: the
    policy (`net_problem`, `host_problem`, `policy`). `layer`: a JsonLayer or anything with `save(doc, by, reason)`. `flag`: the --net-allow hosts.
    `on`: --net was given. `doc`: what net.tmk held. A change is made under the cockpit's turn lock; a request of the brain service (tmk/brainservice.py)
    runs beside it and only reads (`closed`, `standing_listed`), so the changes and those two readings take `_lock` and a reader never meets a dict in the
    middle of a change."""

    def __init__(self, net, gate, layer, flag=(), on=False, doc=None, note=""):
        self.net, self.gate, self._layer = net, gate, layer
        self._lock = threading.RLock()
        self._flag = tuple(dict.fromkeys(h.strip().lower().rstrip(".") for h in flag))
        self._denied = set()                # flag hosts the user took out for this session
        doc = doc or _empty()
        self._saved = {e["host"]: (e["lan"], e["since"]) for e in doc["hosts"]}
        self._plog = list(doc["log"])       # the changes of saved hosts (kept in net.tmk)
        self._slog = []                     # the changes of this session
        self._session = {}                  # host -> lan, `:net-allow` without --save
        self._once = ()                     # the hosts a brain reached on the user's own turn with no web text (or that the user approved when held), for that turn only
        self._once_lan = set()              # those of them that may reach a private address (an own turn with no web cause only)
        self._behind = set()                # hosts net.tmk still holds because the write of their :net-deny failed (out of memory already)
        self.closed = False
        usable = [h for h in self._saved if not self.gate.host_problem(h)] if net is not None else []
        self.inert = sorted(set(self._saved) - set(usable))      # kept in the file, not used: the policy does not allow them (now)
        self.on = net is not None and (on or bool(usable))
        self.notes = [note] if note else []
        if usable and not on:
            self.notes.append(f"the network is on: net.tmk holds {len(usable)} host(s) you kept (:net shows them, :net-deny removes one)")
        if self.inert:
            self.notes.append(f"net.tmk: {len(self.inert)} kept host(s) not used: the {self.gate.policy.name} policy does not allow them")
        self._push()

    @classmethod
    def open(cls, state, abi, gate, net, flag=(), on=False):
        """The access of a state dir: net.tmk is read here (a damaged one is deleted and nothing is allowed)."""
        layer = JsonLayer(state, NAME, LayerType.PACK, abi, _valid, _empty, SUMMARY, CAPABILITIES, slots=False)
        doc, note = layer.load()
        return cls(net, gate, layer, flag, on, doc, note)

    # ---- what a fetch asks --------------------------------------------------------------------------------------------------------
    @property
    def active(self):
        """A fetch may go out: the network is on (or a host of the turn is allowed) and the user did not close it."""
        return self.net is not None and not self.closed and (self.on or bool(self._once))

    def names(self):
        """The host names a brain may fetch now: the flag's (less those taken out), the saved ones the policy still allows, this session's, once's."""
        with self._lock:
            return tuple(sorted({*self._standing(), *self._once}))

    def standing_names(self):
        """The same without the `once` hosts: what the user allowed for good or for the session. A `once` host is one turn's, and a request of the
        brain service runs beside that turn."""
        with self._lock:
            return tuple(sorted(self._standing()))

    def _standing(self):
        usable = [h for h in self._saved if h not in self.inert]
        return {*(h for h in self._flag if h not in self._denied), *usable, *self._session}

    def lan_names(self):
        """Those of them that may reach a private address for anybody: the flag's and the ones the user typed --lan for. (The hosts of an own turn that
        no web text shaped are `once_lan`: the cockpit's own fetch gets them per call, an app's request never does.)"""
        with self._lock:
            return tuple(sorted({*(h for h in self._flag if h not in self._denied), *(h for h, (lan, _) in self._saved.items() if lan and h not in self.inert),
                                 *(h for h, lan in self._session.items() if lan)}))

    def once_lan(self):
        """The hosts that may reach a private address on the turn running now, for the fetches of that turn only (`Net.fetch(lan_extra=)`)."""
        with self._lock:
            return tuple(sorted(self._once_lan))

    def private_shut(self, host):
        """`host` is a private address (an address, `localhost`, a `.local` name) that no `--lan` of the user's, and no grant of this turn, opens."""
        with self._lock:
            return unmovable(host) and not on_allowlist(host, (*self.lan_names(), *self.once_lan()))

    def listed(self, host):
        return on_allowlist(host, self.names())

    def standing_listed(self, host):
        """`listed` without the `once` hosts."""
        return on_allowlist(host, self.standing_names())

    def unaskable(self, host):
        """Why `host` cannot be allowed by a question or an approval ("" when it can): not a clean host name, or a private address that only --lan opens
        (or, on an own turn that no web text shaped, `begin_once` with `lan`)."""
        if clean_host(host)[0] != host:
            return "that is not a plain host name"
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return ""
        return "" if public(host) else f"{host} is not a public address: only :net-allow {host} --lan opens it"

    def _push(self):
        if self.net is not None:
            self.net.allow, self.net.lan = self.names(), self.lan_names()

    # ---- the typed lines ----------------------------------------------------------------------------------------------------------
    @_locked
    def set_on(self, on):
        """`:net on` / `:net off`. A line to show."""
        if on and (why := self.gate.net_problem()):
            raise ValueError(why)
        if self.net is None:
            raise ValueError(self.gate.net_problem() or "there is no network in this session")
        self.on, self.closed = on, not on
        if not on:
            self._once, self._once_lan = (), set()
        self._push()
        return "the network is on" if on else "the network is off for this session (:net on turns it back; nothing is allowed meanwhile)"

    @_locked
    def allow(self, hosts, save=False, lan=False, by="user", ask_by=""):
        """Add `hosts` for a brain's fetches and turn the network on. `save`: keep them in net.tmk (written first: a write that fails changes nothing).
        `lan`: they may reach a private address. The lines to show. ValueError says what refused it (the policy, a bound, a write)."""
        if self.net is None:
            raise ValueError(self.gate.net_problem() or "there is no network in this session")
        hosts = list(dict.fromkeys(hosts))
        for h in hosts:
            if why := self.gate.host_problem(h):
                raise ValueError(why)
        who = f"{by}, asked by {_show(ask_by)[:40]}" if ask_by else by
        if len({*(self._saved if save else self._session), *hosts}) > MAX_SAVED:
            raise ValueError(f"at most {MAX_SAVED} hosts{' kept' if save else ' in a session'}: :net-deny one first")
        at = _now()
        entries = [{"at": at, "what": "allow", "host": h, "by": who} for h in hosts]
        if save:
            saved = {**self._saved, **{h: (lan, self._saved[h][1] if h in self._saved else at[:10]) for h in hosts}}
            self._write(saved, [*self._plog, *entries][-MAX_LOG:], "allow")
            self._saved, self._plog = saved, [*self._plog, *entries][-MAX_LOG:]
            self.inert = [h for h in self.inert if h not in hosts]
        else:
            self._session.update(dict.fromkeys(hosts, lan))
            self._slog = [*self._slog, *entries][-MAX_LOG:]
        self.on, self.closed = True, False
        self._push()
        where = "kept in net.tmk" if save else "for this session"
        reach = self.lan_names()      # what is in force: the flag, or another entry, may give a host more than this line did
        return [f"{h}: allowed {where}" + (" (your own network is open to it, also after web text)" if on_allowlist(h, reach)
                                                  else " (on a request of yours it reaches your own network too; after web text only with --lan)") for h in hosts]

    @_locked
    def deny(self, hosts, by="user"):
        """Take `hosts` out of the session, net.tmk and the flag's hosts (a flag host is back at the next start). The lines to show. A failed write of
        net.tmk does not leave the host in: it is out for this session and the lines say net.tmk still holds it."""
        hosts = list(dict.fromkeys(hosts))
        found = {h: [s for s, there in (("kept in net.tmk", h in self._saved or h in self._behind), ("this session", h in self._session),
                                        ("--net-allow", h in self._flag and h not in self._denied), ("this request", h in self._once)) if there] for h in hosts}
        gone = [h for h in hosts if found[h]]
        at = _now()
        entries = [{"at": at, "what": "deny", "host": h, "by": by} for h in gone if h in self._saved]
        unwritten = ""      # why net.tmk still holds what was denied: the host goes out of this session all the same, never left open
        if entries or self._behind:      # a file that is behind is written again by any :net-deny, even of a host that is only still in the file
            held = {h for h in hosts if "kept in net.tmk" in found[h]}
            saved = {h: v for h, v in self._saved.items() if h not in hosts}
            log = [*self._plog, *entries][-MAX_LOG:]
            try:
                self._write(saved, log, "deny")
            except WriteFailed as e:
                unwritten = e.why
                self._behind |= held      # the file keeps them: remembered, so the same line typed again writes them out
            self._saved, self._plog = saved, log
            self.inert = [h for h in self.inert if h not in hosts]
        self._slog = [*self._slog, *({"at": at, "what": "deny", "host": h, "by": by} for h in gone if "kept in net.tmk" not in found[h])][-MAX_LOG:]
        for h in hosts:
            self._session.pop(h, None)
            if h in self._flag:
                self._denied.add(h)
        self._once = tuple(h for h in self._once if h not in hosts)      # a host the user takes out is out of the turn that waits too
        self._once_lan -= set(hosts)
        self._push()
        out = []
        for h in hosts:
            cover = next((w for w in self.names() if on_allowlist(h, [w])), "")      # another name that still allows it: say so
            line = f"{h}: removed ({', '.join(found[h])})" if found[h] else f"{h}: was not on the list"
            if found[h] and "--net-allow" in found[h]:
                line += "; the flag brings it back at the next start unless you leave it out"
            if unwritten and "kept in net.tmk" in found[h]:
                line += f"; net.tmk could not be written ({unwritten}) and still holds it: it is back at the next start unless a later :net-deny works"
            out.append(line + (f"; {'still ' if found[h] else ''}allowed by {cover} (:net-deny {cover} takes that out)" if cover else ""))
        if unwritten and (rest := sorted(self._behind - set(hosts))):
            out.append(f"net.tmk could not be written ({unwritten}) and still holds {', '.join(rest)}")
        return out

    @_locked
    def begin_once(self, hosts, ask_by="", lan=False, by="own request"):
        """The hosts of a brain's fetch on the user's own turn are allowed until `end_once` (the turn's end). `lan`: they may reach a private address
        too (an own turn no web text shaped: localhost, a NAS), else public addresses only (a held answer that the user approved). They add to the ones
        already given in that turn. `by` is what the log says gave them."""
        hosts = tuple(h for h in dict.fromkeys(hosts) if h not in self._once)
        self._once = (*self._once, *hosts)
        if lan:
            self._once_lan |= set(hosts)
        self._slog = [*self._slog, *({"at": _now(), "what": "allow", "host": h, "by": f"{by}, asked by {_show(ask_by)[:40]}" if ask_by else by}
                                     for h in hosts)][-MAX_LOG:]
        self._push()

    @_locked
    def lan_once(self, hosts):
        """Hosts that are on the list already may reach a private address until `end_once`: the turn is the user's own and no web text shaped it."""
        self._once_lan |= set(hosts)

    @_locked
    def narrow_lan_once(self):
        """The turn is not clean any more (web text shaped it): nothing of it reaches this machine's network any more, whatever DNS the host has. The names
        stay allowed (public addresses only); only `--lan` of the user's opens a private address now."""
        self._once_lan = set()

    @_locked
    def end_once(self):
        if self._once:
            self._once = ()
            self._push()
        self._once_lan = set()

    def _write(self, saved, log, what):
        doc = {"subtype": "net", "version": 1, "log": log,
               "hosts": [{"host": h, "lan": lan, "since": since} for h, (lan, since) in sorted(saved.items())]}
        try:
            self._layer.save(doc, by="user", reason=_REASON[what])
        except (OSError, LayerError) as e:
            raise WriteFailed(getattr(e, "strerror", None) or type(e).__name__) from None
        self._behind = set()      # the file is what memory says now

    # ---- what the user is shown ---------------------------------------------------------------------------------------------------
    @_locked
    def status(self):
        """The state as text for `:net`: on or off, the policy's limit, each host with where it came from, the last changes."""
        pol = self.gate.policy
        if self.net is None:
            return f"the network is off: {self.gate.net_problem() or 'no network in this session'}"
        state = ("off for this session (:net on)" if self.closed else "on" if self.on
                 else "not on yet (a typed curl turns it on, and so does :net on)")
        hosts = self.gate.net_hosts()
        limit = ("any host may be fetched" if hosts is None
                 else f"only {', '.join(hosts)} may be fetched" if hosts else "no host may be fetched") + f" ({pol.name} policy)"
        flag = [h for h in self._flag if h not in self._denied]
        rows = [(h, "--net-allow", "may reach this machine's network") for h in flag]
        rows += [(h, f"kept in net.tmk since {since}", "may reach this machine's network" if lan else "") for h, (lan, since) in sorted(self._saved.items())
                 if h not in self.inert and h not in flag]
        rows += [(h, "this session", "may reach this machine's network" if lan else "") for h, lan in sorted(self._session.items()) if h not in flag]
        rows += [(h, "this request only", "may reach this machine's network" if h in self._once_lan else "") for h in self._once]
        lines = [f"network: {state}", f"policy: {limit}",
                 *([f"net.tmk is behind: it still holds {', '.join(sorted(self._behind))} (their :net-deny could not be written; :net-deny again writes it)"]
                   if self._behind else []), "hosts a brain may fetch:" if rows else "hosts a brain may fetch: none (a brain may reach any host on a request of yours that no web text shaped, and asks you first on any other)"]
        lines += [f"  {h}  {src}" + (f"  ({extra})" if extra else "") for h, src, extra in rows]
        lines += [f"  {h}  kept in net.tmk, not used: the {pol.name} policy does not allow it" for h in self.inert]
        log = sorted([*self._plog, *self._slog], key=lambda e: e["at"])[-SHOWN_LOG:]
        if log:
            lines += ["changes, oldest first:", *(f"  {e['at']}  {'allowed' if e['what'] == 'allow' else 'denied'} {e['host']}  by {e['by']}" for e in log)]
        return "\n".join(lines)
