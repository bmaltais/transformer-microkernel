"""What the cockpit asks before anything crosses a border (Issue #15, part D). Pure decisions: no engine, no brain, no network, no
cockpit, so each rule is tested on its own (tests/test_gate.py). The cockpit only calls.

Three crossings, one place each:
  to a brain    brain_problem / charge:  the policy first (remote brain allowed? spend). The text goes as it is: a brain sees what the user
                typed, as Claude Code's model does, and what it answers is used as written.
  to storage    scrub:  the text of a brain log, of a request log and of what an app reads (tmk.stats) has every secret behind a
                placeholder (before it is clipped: a clip can cut a secret so that no pattern sees it). A trace or reflex line that holds a
                credential is refused (`credential`: those files are not encrypted), and so is a pack export.
  to the web    url_problem / host_problem / net_hosts:  the policy's hosts (Net checks them on every hop).

Trust: an action has the trust min(MODEL, the trust of its prompt); judge() says ok, hold (it needs more trust than it has: shown, not run, until the
user types :approve) or deny (the policy forbids it, however sure the user is). Typed lines are KEYBOARD: the file scopes do not bind them, the
build switch does. No file carries a label: what a file holds is the person's own text, whoever wrote it.

No message here holds a secret's value: they name kinds and effects only."""

from __future__ import annotations

import ipaddress
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import NamedTuple
from urllib.parse import urlsplit

from . import policy as P
from .actions import UI_KINDS, Reply
from .brainlog import CANCELLED, FAILED, OK, BrainLog, action_line
from .net import on_allowlist
from .security import (
    BARE,
    LEVELS,
    PERSONAL,
    Trust,
    Vault,
    VaultFull,
    allowed,
    lift,
)
from .tokenuse import TokenUse

WITHHELD = "[withheld: too many distinct secrets in this session]"      # a stored text when the vault is full (fails closed)
_ALL = ("/",)
HELD_EVENT = 14_000     # characters of one event of a held list: the TUI cuts an event at 20,000 and does not say what it hides
_WHAT = {"read": "read files", "files": "write or remove files", "code": "build, replace, rename or remove code", "notes": "save a note",
         "fetch": "fetch a page", "show": "draw a UI", "memory": "remember a fact", "policy": "change the policy", "pack": "change a pack",
         "ui": "change the apps, the function keys or the look"}


class Answer(NamedTuple):
    raw: str        # what the brain said: what a later prompt quotes
    value: object   # parse(raw) (a Reply is validated); None when parse refused the answer
    problem: str    # why parse refused it, else ""


@dataclass(frozen=True)
class Verdict:
    kind: str                       # "ok" | "hold" | "deny"
    why: str = ""
    fx: P.Effects | None = None     # what a run line reads and writes


class Watch:
    """What the VFS tells the gate during one line, BEFORE each change (tmk/vfs.py `on_write`, `on_move`, `on_remove`): the paths a grown tool
    really writes, which no one can know before the line runs. `deny(path)` (the cockpit's rule of /etc/model, which a grown tool that writes
    cannot be read ahead for) is asked before each write, removal and move, and a True refuses the change. `touched` and `removed` are what
    the line changed, for the cockpit."""

    def __init__(self, deny=None):
        self.deny, self.touched, self.removed = deny, [], []

    @contextmanager
    def hooked(self, vfs):
        """The VFS calls `write`, `move` and `remove` while the block runs."""
        vfs.on_write, vfs.on_move, vfs.on_remove = self.write, self.move, self.remove
        try:
            yield self
        finally:
            vfs.on_write = vfs.on_move = vfs.on_remove = None

    def _check(self, *paths):
        if self.deny and any(self.deny(p) for p in paths):
            raise PermissionError(paths[-1])

    def write(self, path):
        self._check(path)
        self.touched.append(path)

    def remove(self, path):
        self._check(path)
        self.removed.append(path)

    def move(self, old, new):
        self._check(old, new)


class Begun(NamedTuple):
    """A kernel line before it runs: what `Gate.begin` found."""
    fx: P.Effects | None
    read: Trust         # what the line's output is worth: the lowest trust of the windows it reads, LOCAL when it reads files
    why: str            # in words, when `read` is below LOCAL
    web: bool           # its author or what it reads is below MODEL
    watch: Watch


class Gate:
    def __init__(self, policy=P.DEV, vault=None, spend=None, net_allow=(), self_spend=None):
        self.policy = P.effective(policy)
        self.vault, self.spend = vault or Vault(), spend
        self.self_spend = self_spend        # tmk.policy.Spend of the calls nobody typed (`ask(own=True)`); None counts nothing, and no remote brain is called by itself
        self.net_allow = tuple(net_allow)
        self.deny = None      # `deny(path)` of the Watch of each line: set by the cockpit
        self.lv = LEVELS[BARE]      # the security level of the line in flight (the cockpit sets it at the start of each line: a lowering takes effect from the next one)
        self.windows = None      # the cockpit's `path -> (lowest trust of the windows a read of it shows, the name of that window)`
        self.brainlog = BrainLog(self.scrub)  # what the last calls were asked and answered, for /sys/calls.json (tmk/brainlog.py): memory only, scrubbed
        self.tokens = TokenUse()    # the figures of the calls (tmk/tokenuse.py): the data of the app source `tmk.brains`

    @classmethod
    def for_store(cls, store, policy=P.DEV, net_allow=(), env=None):
        """The gate of a cockpit on `store`: a vault of its own and the spend counts in /sys."""
        return cls(policy, Vault(env), P.Spend(store), net_allow, self_spend=P.Spend(store, path=P.SELF_SPEND))

    # ---- to storage ---------------------------------------------------------------------------------------------------
    def scrub(self, text) -> str:
        """The text with every secret behind a placeholder, for a copy that is kept or handed on (a log, what an app reads), never for a brain; a trace or reflex line is refused, not scrubbed (`credential`).
        Fails closed: past the vault's size the text is withheld."""
        try:
            return self.vault.scrub(str(text))
        except VaultFull:
            return WITHHELD

    def credential(self, *texts) -> bool:
        """True when the vault finds a credential in a text (a key, a token, a password, a URL's own `?token=`, an environment value, a
        placeholder): every kind but the personal ones (an e-mail address, a phone number, a card number: `security.PERSONAL`). The files that keep
        what the user typed (trace.tmk, reflex.tmk) are not encrypted, so what holds a credential is not kept in them."""
        return any(k not in PERSONAL for text in texts for k in self.vault.leaks(text))

    def brain_problem(self, brain) -> str:
        """Why this brain may not be asked under the policy, or ''. A brain is remote unless its URL is loopback or its entry says local."""
        if getattr(brain, "remote", True) and not self.policy.remote_brains:
            return f"{self.policy.name}: {brain.name} sends the prompt off this machine and this profile allows only local brains"
        return ""

    def build_problem(self, what) -> str:
        """Why `what` (a command that builds code) may not run under the policy, or ''. :devolve, the put-back after a failed live check and the
        settling of a run cut off by a kill are not asked: they only go back to what was installed before."""
        return "" if self.policy.build else f"{self.policy.name}: this profile may not build code, so {what} does nothing"

    def charge_own(self, brain):
        """Count a call that nobody typed against `Policy.self_calls`, before it is made; P.SelfLimit when it may not be made. Only a remote brain
        counts: a local one is free and nothing limits it."""
        if not getattr(brain, "remote", True):
            return
        limit = self.policy.self_calls
        if limit <= 0 or self.self_spend is None:
            raise P.SelfLimit("off", f"the OS may not call {brain.name} by itself, because it sends the prompt off this machine (0 calls a day): `:budget 10` allows 10 a day")
        try:
            self.self_spend.charge(replace(self.policy, brain_calls=limit, brain_cost=None))
        except P.Denied as e:
            used = self.self_spend.used()
            if used is None or used[0] < limit:      # the count cannot be read or written
                raise P.SelfLimit("record", str(e)) from None
            raise P.SelfLimit("over", f"the {limit} calls a day that the OS may make to a remote brain by itself are used up for today (UTC); `:budget N` changes it") from None

    def charge(self, brain, own=False, model=None):
        """Count one brain call before it is made (a call that fails still counts); P.Denied past a cap. `own`: nobody typed it (charge_own first, so a
        refusal there counts nothing here). `model`: the call's own, for a brain whose cost is a table of models."""
        if own:
            self.charge_own(brain)
        if self.spend is not None:
            self.spend.charge(self.policy, brain.cost_of(model) if hasattr(brain, "cost_of") else getattr(brain, "cost", 0.0))

    def ask(self, brain, system, prompt, parse, attachments=(), cancel=None, conversation=None, label="turn", turn=0, own=False, model=None, effort=None) -> Answer:
        """THE call of a brain: every caller (a turn, a sleep pass, an evolution round) comes through here, so none can skip a step. The policy
        first (P.Denied when it allows no remote brain), the day's calls (P.Denied past a cap; a call that fails still counts), then the brain: the
        prompt, the attachments and `system` go as they are, and the answer is used as written. `conversation`: the brain's Conversation
        (tmk/conversation.py), which asks it in its own way; the policy and the count are the same. `own`: nobody typed this call (the idle pass of
        sleep): it is also counted against `Policy.self_calls` (`charge_own`). `label` and `turn` say who asks, for the trace (`brainlog`): the prompt,
        what the brain streams and its answer go there with their secrets behind placeholders. A brain that streams (`streams`) gets a sink; one that
        does not still shows. `model` and `effort`: this call's own (the scale of tmk/brains.py), handed to the brain as given; it checks them."""
        log, who = self.brainlog, getattr(brain, "name", "?")
        try:
            if why := self.brain_problem(brain):
                raise P.Denied(why)
            self.charge(brain, own, model)
        except P.Denied as e:
            log.refused(who, label, turn, str(e))
            raise
        target, call = conversation or brain, log.open(who, label, turn, prompt)
        figures = []        # what the transport reported (the last report counts: a stream may repeat it); counted once, when the call ends

        def watch(kind, piece):
            if kind == "tokens":
                figures[:] = [piece]
            else:
                log.event(call, kind, piece)
        sink = {"on_event": watch} if getattr(target, "streams", False) else {}
        sink |= {k: v for k, v in (("model", model), ("effort", effort)) if v}      # (only what was chosen: a brain written without them keeps its signature)
        try:
            try:
                raw = target.ask(system, str(prompt), attachments, cancel=cancel, **sink)
            finally:
                if figures:
                    self.tokens.add(who, *figures[0], turn=turn)
            try:
                value = parse(raw)
                reply = isinstance(value, Reply)
                log.finish(call, OK, raw, say=value.say if reply else None, actions=[action_line(a) for a in value.actions] if reply else ())
                return Answer(raw, value, "")
            except (ValueError, RecursionError) as e:      # ActionError is one ValueError; JSON nested too deep is no answer either
                log.finish(call, OK, raw)
                return Answer(raw, None, str(e))
        except BaseException as e:      # a call that ends any other way is never left "running" in the trace
            log.finish(call, CANCELLED if getattr(e, "cancelled", False) else FAILED, error=e if isinstance(e, Exception) else type(e).__name__)
            raise

    # ---- to the web ---------------------------------------------------------------------------------------------------
    def net_hosts(self):
        """The hosts every fetch must be on, or None for any: the policy's own list, else the hosts of --net-allow."""
        if self.policy.net != "allowlist":
            return None
        return self.policy.hosts if self.policy.hosts is not None else self.net_allow

    def net_problem(self) -> str:
        """Why no host may be fetched at all (the policy says net = off), or ''."""
        return f"{self.policy.name}: the network is off" if self.policy.net == "off" else ""

    def host_problem(self, host) -> str:
        """Why `host` may not be fetched under the policy (the network is off, or it is not on the hosts the policy allows), or ''. The one
        reading of the policy's hosts: `url_problem` asks it for every fetch and `:net-allow` for every host the user adds. A host that is
        not on `net_hosts()` is refused whoever asks: with `strict` the hosts of --net-allow are the whole list, and neither a saved host
        nor an answer of the user widens it."""
        if why := self.net_problem():
            return why
        hosts = self.net_hosts()
        if hosts is not None and not on_allowlist(host, hosts):
            return f"{self.policy.name}: {host or 'that host'} is not on the allowlist (--net-allow HOST)"
        return ""

    def url_problem(self, url) -> str:
        """Why a URL may not be fetched (a host or the network the policy forbids), or ''. Nothing else in a URL is refused: what it holds is what
        the person or the brain they asked chose to send."""
        return self.host_problem(urlsplit(url if "://" in url else "https://" + url).hostname or "")

    # ---- trust --------------------------------------------------------------------------------------------------------
    def judge(self, action, trust, cwd="/", tools=(), writers=()) -> Verdict:
        """May `action`, authored with `trust`, run? Policy first (deny beats hold: nothing to approve), then the trust. `tools` are the grown
        commands, `writers` those of them that may change files: a line that runs one needs what a `>` needs."""
        web, trust = self.web_limited(trust), self.lift(trust)      # (the security level: what the author is read as, and whether web text still limits what it may put in a URL, a layer or a fact)
        k, a, typed = action.kind, action.args, trust == Trust.KEYBOARD
        pol = replace(self.policy, build=True, **({"read": _ALL, "write": _ALL} if typed else {}))   # a typed line is not bound by the file scopes
        if self.lv.scope and not typed:      # tight: a brain's files stay in these folders, the policy's too
            pol = pol.narrow(replace(pol, write=self.lv.scope))
        fx, need = None, []
        try:
            if k == "run":
                fx = P.check_line(pol, a["cmd"], cwd, tuple(tools), writers=tuple(writers))
                if fx.splice and not self.policy.build:      # tas and persist, as the kernel and the host read them: a typo or a grown tool is none
                    raise P.Denied(f"{self.policy.name}: this profile may not build code (tas, persist)")
                if fx.splice and not typed:
                    raise P.Denied("a line that splices code (tas, persist) is only for a person's typed line: to install any .tas file, from any tool, use "
                                   "the build action {name, from, usage}, which checks it like Tiny C and needs a usage")
                need = [e for e, on in (("read", fx.reads or fx.opens), ("files", fx.writes or fx.opaque or fx.writer), ("code", fx.code)) if on]
            elif k in ("build", "remove_tool", "rename_tool"):    # a brain that removes or renames a command changes the code as well as one that builds
                if not self.policy.build:
                    raise P.Denied(f"{pol.name}: this profile may not build code")
                need = ["code"]
                if "from" in a:      # the .tas file is read for the build: judged as a `cat` of it (the policy's read scope)
                    fx = P.check_line(pol, f"cat {a['from']}", cwd)
            elif k == "persist":
                if not P.in_scope(P.norm(a["path"]), pol.write):
                    raise P.Denied(f"{pol.name}: it may not write {a['path']!r}, outside {' '.join(pol.write) or 'every folder'}")
                need = ["notes"]
            elif k == "fetch":
                if (why := self.url_problem(a["url"])):
                    raise P.Denied(why)
                need = ["fetch"]
                if a.get("out"):      # the page is written to a file: judged as a `>` is
                    if not P.in_scope(P.norm(a["out"], cwd), pol.write):
                        raise P.Denied(f"{pol.name}: it may not write {a['out']!r}, outside {' '.join(pol.write) or 'every folder'}")
                    need.append("files")
            elif k == "ui":
                need = ["show"]
            elif k in UI_KINDS:
                if k == "app" and web and self.vault.hard_leaks(json.dumps(a.get("def", a.get("set")))):     # the user's own turn may keep one (ui.tmk is 0600): a page may not
                    raise P.Denied("web text shaped this turn and it holds a credential (a vendor key, a PEM block, a secret environment value), which it must not copy into a layer; nothing was changed")
                if k == "app" and trust < Trust.MODEL and not self.lv.web_faces and "face" in (a.get("def") or {}):      # (a page of HTML and JS is code: the level that holds web text hardest gives it none)
                    raise P.Denied("an app that web text shaped cannot have a face at this security level (it is code; make it with blocks)")
                need = ["show" if k == "open_app" else "ui"]      # (an installed app that opens changes nothing)
            elif k == "remember" and web:       # it cannot be held: the quote rule needs the line of this turn
                raise P.Denied("a fact cannot be remembered by an answer that text from the web shaped: type :remember TEXT yourself")
        except P.Denied as e:
            return Verdict("deny", str(e), fx)
        short = [e for e in need if not allowed(e, trust, self.lv.needs)]
        if short:
            return Verdict("hold", f"it would {' and '.join(_WHAT[e] for e in short)}, and its author has only {_name(trust)} trust", fx)
        return Verdict("ok", "", fx)

    def lift(self, trust) -> Trust:
        """The trust a gate reads for an author of `trust` at the level of this line (never lower: `security.lift`)."""
        return lift(trust, self.lv)

    def web_limited(self, trust) -> bool:
        """Does web text (an author below MODEL) still limit this turn at this level: no key in a URL or a layer, no fact remembered?"""
        return trust < Trust.MODEL and self.lv.web_limits

    def read_trust(self, fx, deep=False) -> Trust:
        """What the output of a line is worth: LOCAL when it may read a file (what a tool prints is files' text, never the person's own words),
        lowered to the windows it may read. A line whose effects are not known may read anything. `deep` (a read nothing watches) counts a
        grown tool as a read of "/"."""
        if not fx:
            return Trust.KEYBOARD
        return min(Trust.LOCAL if fx.opens or self._reads(fx, deep) else Trust.KEYBOARD, self._window(fx, deep)[0])

    @staticmethod
    def _reads(fx, deep=False):
        """The paths a line may read: everything when its effects are not known, or when `deep` and a grown tool runs."""
        return ("/",) if fx.opaque or (deep and fx.opens) else fx.reads

    def _window(self, fx, deep=False):
        """(the lowest trust of the windows a line may read, the name of that window)."""
        if not (self.windows and fx):
            return Trust.KEYBOARD, ""
        return min((self.windows(p) for p in self._reads(fx, deep)), default=(Trust.KEYBOARD, ""))

    @staticmethod
    def window_cause(app) -> str:
        if app.startswith("/"):      # (a fact: /sys/NAME.json)
            return f"{app} holds text from the web (read another file, or leave it out of the line)"
        if not app:      # (the desktop's file: a window that is gone or a Dock tile has the web label, or a window of a card)
            return "the desktop file names a window or a Dock tile that shows text from the web (close it, or change the app)"
        return f"the window of the app {app} shows text from the web (close it, or change the app)"

    def read_cause(self, fx, deep=False) -> str:
        """Why `read_trust(fx, deep)` is below LOCAL, in words, or ''."""
        low = self._window(fx, deep)
        return self.window_cause(low[1]) if low[0] < Trust.LOCAL else ""

    def begin(self, fx, trust) -> Begun:
        """Before a kernel line runs: how far to trust what it prints, and the hooks for the VFS."""
        read = self.read_trust(fx)
        return Begun(fx, read, self.read_cause(fx), min(trust, read) < Trust.MODEL, Watch(self.deny))

    # ---- what the user is shown ---------------------------------------------------------------------------------------
    @staticmethod
    def describe(action, tools=()) -> str:
        """An action in full, for the user to read before :approve (a build shows its source; a build of a name in `tools`, the grown commands,
        says it replaces one). Every character that is not printable shows as an escape: a terminal would act on it or hide it, and what is
        approved must be what is read."""
        a = action.args
        if action.kind == "run":
            return f"run: {_show(a['cmd'])}"
        if action.kind == "remove_tool":
            return f"remove the command {_show(a['name'])}"
        if action.kind == "rename_tool":
            return f"rename the command {_show(a['name'])} to {_show(a['to'])}"
        if action.kind == "build":
            what = "replace the command" if a["name"] in tools else "build"
            if "from" in a:
                return f"{what} {_show(a['name'])} ({_show(a.get('usage') or 'no usage')}) from the assembly file {_show(a['from'])} (read it first: cat {_show(a['from'])})"
            return f"{what} {_show(a['name'])} ({_show(a.get('usage') or 'no usage')}):\n{_show(a['source'], _TEXT)}"
        if action.kind == "persist":
            return f"persist {_show(a['path'])}:\n{_show(a['text'], _TEXT)}"
        if action.kind == "fetch":
            return f"fetch: {_show(a['url'])}" + (f", saved to {_show(a['out'])}" if a.get("out") else "")
        if action.kind == "app":
            return (f"make or replace the app {_show(a['name'])}, whole definition:\n{_show(json.dumps(a['def'], indent=1, ensure_ascii=False), _TEXT)}" if "def" in a else
                    f"change the app {_show(a['name'])}, paths and their new values:\n{_show(json.dumps(a['set'], indent=1, ensure_ascii=False), _TEXT)}")
        if action.kind == "open_app":
            return f"open the app {_show(a['name'])}"
        if action.kind == "security":
            return f"set the security level to {_show(a['level'])}"
        if action.kind == "use":
            do = a["do"]      # (any JSON value: `Cockpit._do_use` refuses a bad one when it runs)
            return f"click, type and resize in the window of the app {_show(a['name'])}:\n{_show(chr(10).join(do) if isinstance(do, list) and all(isinstance(x, str) for x in do) else json.dumps(do), _TEXT)}"
        return f"{action.kind}: {_show(a.get('payload', {}).get('title', '') if action.kind == 'ui' else a.get('text', ''))}"

    @staticmethod
    def brief(action, tools=()) -> str:
        """One line of an action for the numbered list: its command or address whole, and only the size of a source or a text."""
        a = action.args
        if action.kind == "build":
            of = f"the assembly file {_show(a['from'])}" if "from" in a else f"{len(a['source'])} characters of source"
            return f"{'replace the command' if a['name'] in tools else 'build'} {_show(a['name'])} ({clip(_show(a.get('usage') or 'no usage'), 100)}), {of}"
        if action.kind == "persist":
            return f"persist {clip(_show(a['path']), 100)}, {len(a['text'])} characters"
        if action.kind == "app":
            return (f"make or replace the app {_show(a['name'])}, {len(json.dumps(a['def']))} characters of definition" if "def" in a else
                    clip(f"change the app {_show(a['name'])} with {_show(json.dumps(a['set'], ensure_ascii=False))}", 700))
        return clip(Gate.describe(action, tools).partition("\n")[0], 700)

    @staticmethod
    def held_events(actions, why, tools=(), hint="") -> list[str]:
        """What the user reads before :approve, as the texts of as many output events as it takes, each under HELD_EVENT characters (a
        frontend cuts an event past its own limit and a cut can hide an action): every action in full, then in the last event a numbered
        list of all of them, one line each, the :approve line and `hint` (another way out, read where the user decides)."""
        lines = [f"Held, nothing ran: {why}."]
        for i, action in enumerate(actions, 1):
            lines += f"[{i}/{len(actions)}] {Gate.describe(action, tools)}".split("\n")
        tail = "\n".join(["Held, in order:", *(f"{i}. {Gate.brief(a, tools)}" for i, a in enumerate(actions, 1)),
                          "Type :approve to run exactly this; any other line drops it.", *([hint] if hint else [])])
        return full_events(lines, tail)


def full_events(lines, tail) -> list[str]:
    """`lines` as the texts of as many output events as it takes, each under HELD_EVENT characters, with `tail` whole at the end of the last."""
    events, cur = [], ""
    for line in lines:
        for piece in (line[i:i + HELD_EVENT - 1] for i in range(0, max(len(line), 1), HELD_EVENT - 1)):
            if cur and len(cur) + len(piece) + 1 > HELD_EVENT:
                events.append(cur)
                cur = piece
            else:
                cur = f"{cur}\n{piece}" if cur else piece
    if len(cur) + len(tail) + 1 > HELD_EVENT:
        events.append(cur)
        cur = ""
    return [*events, f"{cur}\n{tail}" if cur else tail]


_TEXT = "\n\t"      # what a source or a note may hold besides printable characters


def _escape(c) -> str:
    n = ord(c)
    return f"\\x{n:02x}" if n < 0x100 else f"\\u{n:04x}" if n < 0x10000 else f"\\U{n:08x}"


def _show(text, keep="") -> str:
    """The text with every character that is not printable (control, C1, direction, zero width ...) as a visible escape; `keep` stays."""
    return "".join(c if c.isprintable() or c in keep else _escape(c) for c in str(text))


_RISKY = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")    # all but \t and \n: terminal codes, C1, direction overrides


def defang(text) -> str:
    """Text of any origin as a screen may show it: the characters a terminal acts on (ESC, CR, C1) or that reorder what is read (direction
    overrides) become visible escapes, so nothing hides inside a sequence the terminal swallows. Zero-width and no-break spaces stay: pages
    are full of them (a held action shows them too: Gate.describe). A CR LF pair is one line end; a lone CR (it overwrites the line) is escaped."""
    return _RISKY.sub(lambda m: _escape(m[0]), text.replace("\r\n", "\n"))      # a Windows line end is a line end: pages are full of them


def clip(s, n) -> str:
    s = str(s)
    return s if len(s) <= n else s[:n] + f"... [{len(s) - n} more characters]"


def _name(trust) -> str:
    return "web" if trust == Trust.WEB else Trust(trust).name.lower()


def local_brain(url) -> bool:
    """A brain at this address stays on this machine: the name localhost, or a loopback address (an IPv4-mapped one too), never a name that
    only starts like one (127.evil.com)."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def evolve_refusal(policy, proposer, url=None) -> str:
    """Why --evolve may not start under this policy ('' when it may): it grows code, and its proposers other than the local ones send
    the source to another machine."""
    pol = P.effective(policy)
    if not pol.build:
        return f"{pol.name}: this profile may not build code, so --evolve cannot start"
    local = proposer in ("mock", "deterministic", "broken", "loop") or (proposer == "openai" and url and local_brain(url))
    if not local and not pol.remote_brains:
        return f"{pol.name}: --proposer {proposer} sends source to another machine and this profile allows only local brains"
    return ""
