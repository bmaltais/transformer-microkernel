"""What the cockpit asks before anything crosses a border (Issue #15, part D). Pure decisions: no engine, no brain, no network, no
cockpit, so each rule is tested on its own (tests/test_gate.py). The cockpit only calls.

Three crossings, one place each:
  to a brain    brain_problem / scrub / charge:  the policy first (remote brain allowed? spend), then every text is scrubbed (before it is
                clipped: a clip can cut a secret so that no pattern sees it). What feeds a later prompt is stored scrubbed.
  from a brain  restore_reply:  parse, restore the placeholders in `say` and in every action except `fetch` (and a build's `usage`:
                manifests are public), validate again. judge() then sees the RESTORED text: a secret's value may hold `; rm x`.
  to the web    url_problem / host_problem / net_hosts:  no secret or placeholder in a URL, the policy's hosts (Net checks them on every hop).

Provenance: an action has the trust min(MODEL, the trust of its prompt); judge() says ok, hold (it needs more trust than it has: shown,
not run, until the user types :approve) or deny (the policy forbids it, however sure the user is). Typed lines are KEYBOARD: the file
scopes do not bind them, the build switch does. A file a line will write is labelled WEB BEFORE the line runs when its author or anything
the line reads was WEB (so a kill or a full disk cannot leave web text unlabelled); only WEB is stored (no rule tells MODEL from LOCAL),
so the labels stay few. A kernel line never clears a label: it goes with its path when the files no longer hold it, or when the user types
:trust PATH. Documents (notes, pins) have a label store of their own, so a ramfs line cannot launder them. So does the NAME of a file: a tool on
a line that web text shaped can cut a page into file names, which `ls`, `pwd` and a prompt's listing would then show as trusted text. A
path such a tool makes with a last part that no one wrote in the line is marked in a document of its own (`Gate.names`); a command that prints
names there is as web as a page, and a prompt leaves them out and says how many.

No message here holds a secret's value: they name kinds and effects only."""

from __future__ import annotations

import ipaddress
import json
import posixpath
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import NamedTuple
from urllib.parse import urlsplit

from . import policy as P
from .actions import UI_KINDS, Reply, validate
from .brainlog import CANCELLED, FAILED, OK, BrainLog, action_line
from .net import on_allowlist
from .security import (
    NAME_PROVENANCE,
    OWN_DATA,
    PERSONAL,
    Labels,
    Trust,
    Vault,
    VaultFull,
    allowed,
    without_paging,
)
from .tokenuse import TokenUse

DOC_LABELS = "/sys/doc-provenance.json"
WITHHELD = "[withheld: too many distinct secrets in this session]"
_ALL = ("/",)
HELD_EVENT = 14_000     # characters of one event of a held list: the TUI cuts an event at 20,000 and does not say what it hides
_URL_OWN = PERSONAL | {"query"}      # in the URL the user typed, these are theirs to send: the URL's own `?token=` goes to the site it belongs to
_WHAT = {"read": "read files", "files": "write or remove files", "code": "build, replace, rename or remove code", "notes": "save a note",
         "fetch": "fetch a page", "show": "draw a UI", "memory": "remember a fact", "policy": "change the policy", "pack": "change a pack",
         "ui": "change the apps, the function keys or the look"}


class Answer(NamedTuple):
    raw: str        # what the brain said, with its placeholders: what a later prompt quotes
    value: object   # parse(raw) with every secret put back (a Reply is validated again); None when parse refused the answer
    problem: str    # why parse refused it, else ""


@dataclass(frozen=True)
class Verdict:
    kind: str                       # "ok" | "hold" | "deny"
    why: str = ""
    fx: P.Effects | None = None     # what a run line reads and writes (for the labels)


def _literal(line) -> frozenset:
    """The names a line spells out: each part of each word of it (cut at blanks, ; | < > & and quotes), and of each quoted word whole. A path
    whose last part is one of them was chosen by whoever wrote the line."""
    words = re.split(r"[\s;|<>&\"']+", line) + re.findall(r'(?:^|[\s;|<>&])"([^"]*)"', line)
    return frozenset(p for w in words for p in w.split("/") if p not in ("", ".", ".."))


class Watch:
    """What the VFS tells the gate during one line, BEFORE each change (tmk/vfs.py `on_write`, `on_move`): the paths a grown tool really
    writes, which no one can know before the line runs. On a line that web text shaped every one of them is labelled web first, so a kill or
    a full disk cannot leave web text unlabelled; a rename carries the label of the old path to the new one on every line. An exception here
    (a label that cannot be stored, a path that cannot be labelled) makes the VFS refuse the change. `touched` is what `Gate.swept` looks at
    afterwards.

    `temp` are the folders `Gate.claim` labelled only for the length of the line (`settle` takes the label off): such a label is never the
    cover of a path the line changes, which is marked itself, or `settle` would leave it with none. On a web line, a path that is new and
    whose last part is not spelled out in `line` is marked in `names` too: a tool chose that name, from what it read. `exists` (the VFS's)
    tells new from old; without it every path counts as new."""

    def __init__(self, labels, tainted, line="", temp=(), names=None):
        self.labels, self.tainted, self.touched = labels, tainted, []
        self.temp, self.names, self.literal, self.exists = set(temp), names, _literal(line), None

    @contextmanager
    def hooked(self, vfs):
        """The VFS calls `write` and `move` while the block runs."""
        vfs.on_write, vfs.on_move, self.exists = self.write, self.move, vfs.exists
        try:
            yield self
        finally:
            vfs.on_write = vfs.on_move = None

    def write(self, path):
        self.labels.check(path)      # a path that cannot be labelled is not changed: nothing would say where its text came from
        self.touched.append(path)
        if self.tainted:
            if self.labels.of(path, self.temp) >= Trust.LOCAL:
                self.labels.mark(path, Trust.WEB)
            self.temp.discard(path)
            if self.names is not None and path != "/" and posixpath.basename(path) not in self.literal and not (self.exists and self.exists(path)):
                self.names.mark(path, Trust.WEB)

    def taint(self):
        """The line read web text after it began (a window turned web): what it wrote already, and will write, is web."""
        self.tainted = True
        for path in self.touched:
            if self.labels.of(path, self.temp) >= Trust.LOCAL:
                self.labels.mark(path, Trust.WEB)

    def move(self, old, new):
        self.labels.carry(old, new)
        if self.names is not None:
            self.names.carry(old, new, own=False)      # what is under it keeps its marks; the new name is judged by `write`


class Begun(NamedTuple):
    """A kernel line before it runs: what `Gate.begin` found."""
    fx: P.Effects | None
    read: Trust         # the lowest trust of what the line reads, and of the names it prints
    why: str            # in words, when `read` is below LOCAL
    web: bool           # its author or what it reads is below MODEL: what it writes is labelled web
    watch: Watch | None


class Gate:
    def __init__(self, policy=P.DEV, vault=None, labels=None, doc_labels=None, spend=None, net_allow=(), web_tools=frozenset, names=None, self_spend=None):
        """`web_tools()` gives the names of the grown tools that web text shaped (the cockpit reads the journal of the tools); it is asked only
        when a line runs a grown tool. `names`: the document of the file names that web text chose (see the top)."""
        self.policy = P.effective(policy)
        self.web_tools = web_tools
        self.vault, self.labels, self.doc_labels, self.spend, self.names = vault or Vault(), labels, doc_labels, spend, names
        self.self_spend = self_spend        # tmk.policy.Spend of the calls nobody typed (`ask(own=True)`); None counts nothing, and no remote brain is called by itself
        self.net_allow = tuple(net_allow)
        self.windows = None      # the cockpit's `path -> (lowest trust of the windows a read of it shows, the name of that window)`
        self.brainlog = BrainLog()  # what the last calls were asked and answered, for `:trace` (tmk/brainlog.py): memory only, scrubbed
        self.tokens = TokenUse()    # the figures of the calls (tmk/tokenuse.py): the data of the app source `tmk.brains`
        self._seen = threading.local()

    @property
    def withheld(self) -> bool:
        """A text was withheld on this thread since it last said so (the vault is full). One flag for each thread: a turn reports its own, and a
        request of the brain service, or a pass of sleep, running beside it neither sets nor clears it."""
        return getattr(self._seen, "withheld", False)

    @withheld.setter
    def withheld(self, value: bool) -> None:
        self._seen.withheld = value

    @classmethod
    def for_store(cls, store, policy=P.DEV, net_allow=(), env=None):
        """The gate of a cockpit on `store`: a vault of its own, the three label documents and the spend count in /sys."""
        return cls(policy, Vault(env), Labels(store), Labels(store, DOC_LABELS), P.Spend(store), net_allow, names=Labels(store, NAME_PROVENANCE),
                   self_spend=P.Spend(store, path=P.SELF_SPEND))

    def notes(self):
        return [n for d in (self.labels, self.doc_labels, self.names) if d is not None and (n := d.note)]

    # ---- to a brain ---------------------------------------------------------------------------------------------------
    def scrub(self, text, flag=True) -> str:
        """The text with every secret behind a placeholder, except the user's own e-mail address and phone number (`security.OWN_DATA`: the brain
        is the one they chose; a pack export still hides them). Fails closed: past the vault's size the text is withheld (and `withheld` says so, unless `flag`
        is False: the trace's text is not a text a brain gets, so the user is not told about it)."""
        try:
            return self.vault.scrub(str(text), keep=OWN_DATA)
        except VaultFull:
            self.withheld = self.withheld or flag
            return WITHHELD

    def credential(self, *texts) -> bool:
        """True when the vault finds a credential in a text (a key, a token, a password, a URL's own `?token=`, an environment value, a
        placeholder): every kind but the personal ones (an e-mail address, a phone number, a card number: `security.PERSONAL`). The files that keep
        what the user typed (trace.tmk, reflex.tmk) are not encrypted, so what holds a credential is not kept in them."""
        return any(k not in PERSONAL for text in texts for k in self.vault.leaks(text))

    def hard_credential(self, *texts) -> bool:
        """True when a text holds what no ordinary text looks like: a PEM block, a vendor's key prefix, an environment value, a placeholder, or a value the
        vault hid before that is not a plain lowercase word (the vault does not learn those: it hides them only where they stood). Not what a label only
        suggests (`password: x`): a brain's app, desk, style or component is refused for this one, because ui.tmk, style.tmk and components.tmk are not
        private."""
        return any(self.vault.hard_leaks(text) for text in texts)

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

    def charge(self, brain, own=False):
        """Count one brain call before it is made (a call that fails still counts); P.Denied past a cap. `own`: nobody typed it (charge_own first, so a
        refusal there counts nothing here)."""
        if own:
            self.charge_own(brain)
        if self.spend is not None:
            self.spend.charge(self.policy, getattr(brain, "cost", 0.0))

    def ask(self, brain, system, prompt, parse, attachments=(), cancel=None, whole=True, conversation=None, restore=True, label="turn", turn=0, own=False) -> Answer:
        """THE call of a brain: every caller (a turn, a sleep pass, an evolution round) comes through here, so none can skip a step. The policy
        first (P.Denied when it allows no remote brain), the secret check (the text is scrubbed whole, so a secret a clip would have cut is
        found; `whole`: a full vault refuses the call with P.Denied, a turn that tells the user passes False and sends the withheld marker),
        the day's calls (P.Denied past a cap; a call that fails still counts), then the brain: `system` goes as it is (it holds no user text).
        The answer is parsed, and only then are the secrets put back, so a secret with a quote in it cannot break the JSON. `conversation`: the
        brain's Conversation (tmk/conversation.py), which asks it in its own way; the policy, the scrub and the count are the same. `restore=False`: the
        placeholders stay, for an answer that goes to a program and not to the user (an app could ask for the secrets of other texts by number).
        `own`: nobody typed this call (the idle pass of sleep): it is also counted against `Policy.self_calls` (`charge_own`). `label` and `turn` say who asks, for the trace (`brainlog`): the scrubbed prompt, what the brain streams and its answer go there with their
        placeholders, an error after `scrub`, never a secret put back. A brain that streams (`streams`) gets a sink; one that does not still shows."""
        log, who = self.brainlog, getattr(brain, "name", "?")
        try:
            if why := self.brain_problem(brain):
                raise P.Denied(why)
            try:
                text = self.vault.scrub(str(prompt), keep=OWN_DATA)
            except VaultFull:
                if whole:
                    raise P.Denied("the secret vault is full: this text is withheld from brains until a restart") from None
                self.withheld, text = True, WITHHELD
            files = tuple(replace(a, name=self.scrub(a.name)) for a in attachments)
            self.charge(brain, own)
        except P.Denied as e:
            log.refused(who, label, turn, str(e))
            raise
        target, call = conversation or brain, log.open(who, label, turn, text)
        figures = []        # what the transport reported (the last report counts: a stream may repeat it); counted once, when the call ends

        def watch(kind, piece):
            if kind == "tokens":
                figures[:] = [piece]
            else:
                log.event(call, kind, piece)
        sink = {"on_event": watch} if getattr(target, "streams", False) else {}
        try:
            try:
                raw = target.ask(system, text, files, cancel=cancel, **sink)
            finally:
                if figures:
                    self.tokens.add(who, *figures[0])
            try:
                value = parse(raw)
                reply = isinstance(value, Reply)
                log.finish(call, OK, raw, say=value.say if reply else None, actions=[action_line(a) for a in value.actions] if reply else ())
                return Answer(raw, self.restore(value) if restore else value, "")
            except (ValueError, RecursionError) as e:      # ActionError is one ValueError; JSON nested too deep is no answer either
                log.finish(call, OK, raw)
                return Answer(raw, None, str(e))
        except BaseException as e:      # a call that ends any other way is never left "running" in the trace
            log.finish(call, CANCELLED if getattr(e, "cancelled", False) else FAILED, error=self.scrub(e) if isinstance(e, Exception) else type(e).__name__)
            raise

    def restore(self, value):
        """A parsed answer with its placeholders put back: a Reply is checked again (restore_reply), a text or a JSON value is not."""
        return self.restore_reply(value) if isinstance(value, Reply) else self.vault.restore_all(value)

    # ---- from a brain -------------------------------------------------------------------------------------------------
    def restore_reply(self, reply: Reply) -> Reply:
        """The answer with its placeholders put back and every action validated again (ActionError). A placeholder this vault did not
        issue stays as it is; a fetch url and a build's usage are never restored."""
        acts = []
        for a in reply.actions:
            args = {k: v if (a.kind, k) in (("fetch", "url"), ("build", "usage")) else self.vault.restore_all(v) for k, v in a.args.items()}
            acts.append(validate({"kind": a.kind, **args}))
        return Reply(self.vault.restore(reply.say), tuple(acts), reply.more)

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

    def url_problem(self, url, typed=False) -> str:
        """Why a URL may not be fetched (a secret or a placeholder in it, a host or the network the policy forbids), or ''. A URL the user
        typed is refused for credentials only: a phone number, a card number, an e-mail, an id or the URL's own `?token=` in it is what they
        chose to send to that site; a vendor key, an environment value and a placeholder are never sent."""
        kinds = [k for k in self.vault.leaks(without_paging(url)) if not (typed and k in _URL_OWN)]
        if kinds:
            return f"the URL holds a secret ({', '.join(kinds)}): it stays on this machine"
        return self.host_problem(urlsplit(url if "://" in url else "https://" + url).hostname or "")

    # ---- trust --------------------------------------------------------------------------------------------------------
    def judge(self, action, trust, cwd="/", tools=(), writers=()) -> Verdict:
        """May `action`, authored with `trust`, run? Policy first (deny beats hold: nothing to approve), then the trust. `tools` are the grown
        commands, `writers` those of them that may change files: a line that runs one needs what a `>` needs."""
        k, a, typed = action.kind, action.args, trust == Trust.KEYBOARD
        pol = replace(self.policy, build=True, **({"read": _ALL, "write": _ALL} if typed else {}))   # a typed line is not bound by the file scopes
        fx, need = None, []
        try:
            if k == "run":
                fx = P.check_line(pol, a["cmd"], cwd, tuple(tools), writers=tuple(writers))
                if fx.splice and not self.policy.build:      # tas and persist, as the kernel and the host read them: a typo or a grown tool is none
                    raise P.Denied(f"{self.policy.name}: this profile may not build code (tas, persist)")
                if fx.splice and not typed:
                    raise P.Denied("a line that splices code (tas, persist) is not for a brain: use the build action, which checks the "
                                   "source and needs a usage")
                need = [e for e, on in (("read", fx.reads), ("files", fx.writes or fx.opaque or fx.writer), ("code", fx.code)) if on]
            elif k in ("build", "remove_tool", "rename_tool"):    # a brain that removes or renames a command changes the code as well as one that builds
                if not self.policy.build:
                    raise P.Denied(f"{pol.name}: this profile may not build code")
                need = ["code"]
            elif k == "persist":
                if not P.in_scope(P.norm(a["path"]), pol.write):
                    raise P.Denied(f"{pol.name}: it may not write {a['path']!r}, outside {' '.join(pol.write) or 'every folder'}")
                need = ["notes"]
            elif k == "fetch":
                if (why := self.url_problem(a["url"])):
                    raise P.Denied(why)
                need = ["fetch"]
            elif k == "ui":
                need = ["show"]
            elif k == "component" and trust < Trust.MODEL:       # an element is code in every face: refused (not held) when web text shaped the answer
                raise P.Denied("an element of the look runs in every app face, so it is never made from text the web shaped: type the request yourself")
            elif k in UI_KINDS:
                if k in ("app", "desk", "style", "component") and self.hard_credential(json.dumps(a.get("def", a.get("set", a.get("edit"))))):     # ui.tmk, style.tmk and components.tmk are not private
                    raise P.Denied("it holds a credential the vault is sure of (a vendor key, a PEM block, a secret it already knows), and the layer that would keep it is not private; nothing was changed")
                need = ["show" if k == "open_app" else "ui"]      # (an installed app that opens changes nothing)
            elif k == "remember" and trust < Trust.MODEL:       # it cannot be held: the quote rule needs the line of this turn
                raise P.Denied("a fact cannot be remembered by an answer that text from the web shaped: type :remember TEXT yourself")
        except P.Denied as e:
            return Verdict("deny", str(e), fx)
        short = [e for e in need if not allowed(e, trust)]
        if short:
            return Verdict("hold", f"it would {' and '.join(_WHAT[e] for e in short)}, and its author has only {_name(trust)} trust", fx)
        return Verdict("ok", "", fx)

    def _web_tool(self, fx) -> str:
        """The first grown tool of the line that web text shaped, or ''. Its output is the page's whatever file it reads."""
        if not (fx and fx.used):
            return ""
        web = self.web_tools()
        return next((t for t in fx.used if t in web), "")

    def web_names(self, path) -> bool:
        """THE question of names: are there names that web text chose on the way to `path` or in it? It decides what `ls`, `ll` and `pwd` print
        as web (`shown` asks the same of a prompt's listing, entry by entry)."""
        return self.names is not None and self.names.has(path)

    def _named(self, fx) -> str:
        """The first path whose names the line may print and web text chose, or '' (a line whose effects are not known: any path)."""
        if self.names is None or not fx:
            return ""
        if fx.opaque:
            return "/" if self.names.lowest("/") < Trust.LOCAL else ""
        return next((p for p in fx.names if self.web_names(p)), "")

    def shown(self, folder, names, limit=40) -> list[str]:
        """`names` (a folder's entries, a folder with a closing /) as a prompt may show them, at most `limit`: those that web text chose are
        left out and counted at the end, so the prompt is no more web than it was. A name under a name of the web is not told apart from it:
        a folder that web text named shows none."""
        if self.names is None:
            return list(names)[:limit]
        base = folder.rstrip("/") or "/"
        chosen = self.names.entries(base)
        kept = [] if self.names.of(base) < Trust.LOCAL else [n for n in names if n.rstrip("/") not in chosen]
        hidden = len(names) - len(kept)
        return kept[:limit] + ([f"({hidden} name{'s' * (hidden != 1)} from the web not shown)"] if hidden else [])

    def read_trust(self, fx) -> Trust:
        """The lowest label of the files a line read (a grown tool reads "/", and a line whose effects are not known may read anything: the
        lowest label there is), and WEB when it runs a tool that web text shaped or prints names that web text chose."""
        if self._web_tool(fx) or self._named(fx):
            return Trust.WEB
        if not fx:
            return Trust.KEYBOARD
        lows = [self.labels.lowest(p) for p in self._reads(fx)] if self.labels else []
        return min([*lows, self._window(fx)[0]])

    @staticmethod
    def _reads(fx):
        """The paths a line may read: everything when its effects are not known."""
        return ("/",) if fx.opaque else fx.reads

    def _window(self, fx):
        """(the lowest trust of the windows a line may read, the name of that window)."""
        if not (self.windows and fx):
            return Trust.KEYBOARD, ""
        return min((self.windows(p) for p in (("/",) if fx.opaque else fx.reads)), default=(Trust.KEYBOARD, ""))

    @staticmethod
    def window_cause(app) -> str:
        if not app:      # (the desktop's file: a window that is gone or a Dock tile has the web label, or a window of a card)
            return "the desktop file names a window or a Dock tile that shows text from the web (close it, or change the app)"
        return f"the window of the app {app} shows text from the web (close it, or change the app)"

    def read_cause(self, fx) -> str:
        """Why `read_trust(fx)` is below LOCAL, in words ("/page.txt is from the web ..."), or ''. A path is quoted and cut when it is not
        plain: it can be 255 bytes a name, and the user reads this before :approve."""
        if tool := self._web_tool(fx):
            return f"the tool {tool} was built from web text"
        if self.labels and fx:
            for p in self._reads(fx):
                if (bad := self.labels.culprit(p)) is not None:
                    return f"{_path(bad)} is from the web ({_trust_hint(bad)} ends that, or rm it)"
        if (low := self._window(fx))[0] < Trust.LOCAL:
            return self.window_cause(low[1])
        if bad := self._named(fx):
            return f"names in {_path(bad)} were chosen by web text ({_trust_hint(bad)} ends that)"
        return ""

    def claim(self, fx, trust, folders=()) -> tuple:
        """Before a line runs: label every path it will write WEB when its author or anything it reads is WEB. The label is stored first, so a
        kill, a cancel, a failed write or a full disk cannot leave web text unlabelled; P.Denied when it cannot be stored (nothing runs). A line
        never clears a label. A line that may write anywhere (opaque) and comes from the web does not run. A folder (`folders`) with no label of
        its own is labelled too, since the line may remove it and write a file in its place (`rm d; cat page > d`); it comes back as the result
        for `settle`, which takes the label off when the folder is still a folder after the line: the kernel refuses to write to one, and its
        label would make everything in it web."""
        if not (self.labels and fx and (fx.writes or fx.opaque) and min(trust, self.read_trust(fx)) < Trust.MODEL):
            return ()
        if fx.opaque:        # it may write anywhere: nothing can be labelled, so nothing runs
            raise P.Denied(f"provenance: this line comes from the web and what it writes cannot be known ({fx.opaque}), so it cannot be labelled; nothing ran")
        fresh = tuple(p for p in fx.writes if p in folders and self.labels.of(p) >= Trust.LOCAL)
        self._mark(self.labels, fx.writes)
        return fresh

    def settle(self, fresh, folders) -> str | None:
        """After a line: the labels `claim` put on folders go again from those that are still folders (`folders` is the runtime's reading of the
        ramfs now). A note when one could not be dropped (it stays, which is the safe side)."""
        try:
            for p in fresh:
                if p in folders:
                    self.labels.forget(p)
        except (ValueError, OSError) as e:
            return f"provenance: a label could not be dropped ({e}); it stays"
        return None

    @staticmethod
    def _writing(path) -> P.Effects:
        return P.Effects((), (P.norm(path),), False, "", ())

    def mark_file(self, path, trust) -> None:
        """A file the cockpit writes itself (curl -o, a note): `claim` for one path, before the data."""
        self.claim(self._writing(path), trust)

    def unwritten(self, path, absent) -> str | None:
        """After a write of one path failed: its label goes when the ramfs does not hold it (see `swept`)."""
        return self.swept(self._writing(path), absent)

    def begin(self, line, fx, trust, folders) -> Begun:
        """Before a kernel line runs: label what it will write (`claim`: P.Denied when that cannot be done, and then nothing runs) and say
        how far to trust what it prints. The hooks for the VFS come with it."""
        temp = self.claim(fx, trust, folders)
        read = self.read_trust(fx)
        web = min(trust, read) < Trust.MODEL      # a tool it splices (tas) is shaped by what it reads
        return Begun(fx, read, self.read_cause(fx), web, self.watch(web, line, temp))

    def end(self, begun, absent, folders) -> list[str]:
        """After the line, whatever happened: a path the files no longer hold takes its label with it, and the labels that were only for the
        length of the line go. The notes to tell (a label that could not be dropped stays, which is the safe side)."""
        notes = [self.swept(begun.fx, absent, begun.watch), self.settle(begun.watch.temp if begun.watch else (), folders())]
        return [n for n in notes if n]

    def watch(self, tainted, line="", temp=()) -> Watch | None:
        """The hooks for the VFS during one line (None when there are no labels): `tainted` when its author or what it reads is below MODEL."""
        return Watch(self.labels, tainted, line, temp, self.names) if self.labels else None

    def swept(self, fx, absent, watch=None) -> str | None:
        """After a line: a label goes with the path it was on, in the files' labels and in the names'. `absent(paths)` is the runtime's
        reading of the files (the paths that are gone, None when they cannot be read: then every label stays); `watch` adds the paths a grown
        tool really wrote. Nothing is read when none of the written paths is labelled. A note when a label could not be dropped (it stays,
        which is the safe side)."""
        written = [*(fx.writes if fx else ()), *(watch.touched if watch else ())]
        docs = [d for d in (self.labels, self.names) if d is not None]
        if not (self.labels and written):
            return None
        labelled = [p for p in dict.fromkeys(written) if any(d.lowest(p) < Trust.LOCAL for d in docs)]
        try:
            for p in (absent(labelled) or ()) if labelled else ():
                for d in docs:
                    d.clear(p)
        except (ValueError, OSError) as e:
            return f"provenance: a label could not be dropped ({e}); it stays"
        return None

    def trust(self, path, cwd="/") -> str:
        """The user's :trust PATH: the label of the path and of everything under it is dropped, in the files' labels and in the notes'. Says
        what it did, and when a folder above still makes the path web."""
        p, said = P.norm(path, cwd), []
        for what, labels in (("files", self.labels), ("notes and pins", self.doc_labels), ("names", self.names)):
            if labels is None:
                continue
            if n := labels.clear(p):
                said.append(f"dropped {n} web label{'s' * (n != 1)} of the {what}")
            elif labels.of(p) < Trust.LOCAL:
                said.append(f"a folder above it still has a label in the {what}: type :trust on that folder")
        return f"{p}: " + ("; ".join(said) or "it has no label: nothing changed")

    def doc_trust(self, path) -> Trust:
        return self.doc_labels.of(path) if self.doc_labels else Trust.LOCAL

    def doc_cause(self, path) -> str:
        """Why `doc_trust(path)` is below LOCAL, in words, or ''."""
        return f"the note {path} is from the web (:trust {path} ends that)" if self.doc_trust(path) < Trust.LOCAL else ""

    def write_doc(self, path, trust, write) -> None:
        """Label a note or a pin and write it with `write()`. WEB is stored BEFORE the text is; any other trust drops the label only AFTER the
        text was written (it replaces the whole text), so a failed write keeps the old text and its label."""
        if self.doc_labels and trust < Trust.MODEL:
            self._mark(self.doc_labels, (path,))
        write()
        if self.doc_labels and trust >= Trust.MODEL:
            self.doc_labels.forget(path)

    def drop_doc(self, path) -> None:
        """A note or a pin that is gone has no label."""
        if self.doc_labels:
            self.doc_labels.forget(path)

    @staticmethod
    def _mark(labels, paths):
        try:
            for p in paths:
                labels.mark(p, Trust.WEB)
        except (ValueError, OSError) as e:
            raise P.Denied(f"provenance: this cannot be labelled as coming from the web ({e}); nothing ran. :trust PATH drops a label") from None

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
            return f"{what} {_show(a['name'])} ({_show(a.get('usage') or 'no usage')}):\n{_show(a['source'], _TEXT)}"
        if action.kind == "persist":
            return f"persist {_show(a['path'])}:\n{_show(a['text'], _TEXT)}"
        if action.kind == "fetch":
            return f"fetch: {_show(a['url'])}"
        if action.kind == "app":
            return (f"make or replace the app {_show(a['name'])}, whole definition:\n{_show(json.dumps(a['def'], indent=1, ensure_ascii=False), _TEXT)}" if "def" in a else
                    f"change the app {_show(a['name'])}, paths and their new values:\n{_show(json.dumps(a['set'], indent=1, ensure_ascii=False), _TEXT)}")
        if action.kind in ("remove_app", "open_app"):
            return f"{action.kind.replace('_app', '')} the app {_show(a['name'])}"
        if action.kind == "use":
            do = a["do"]      # (any JSON value: `Cockpit._do_use` refuses a bad one when it runs)
            return f"click, type and resize in the window of the app {_show(a['name'])}:\n{_show(chr(10).join(do) if isinstance(do, list) and all(isinstance(x, str) for x in do) else json.dumps(do), _TEXT)}"
        if action.kind in ("desk", "style"):
            return f"change the {'look' if action.kind == 'style' else 'desk (keys, layout, start)'} with:\n{_show(json.dumps(a['set'], indent=1, ensure_ascii=False), _TEXT)}"
        if action.kind == "component":
            return f"{'replace' if 'set' in a else 'change'} the element {_show(a['name'])} of the look that every app face uses, with:\n{_show(json.dumps(a.get('set', a.get('edit')), indent=1, ensure_ascii=False), _TEXT)}"
        return f"{action.kind}: {_show(a.get('payload', {}).get('title', '') if action.kind == 'ui' else a.get('text', ''))}"

    @staticmethod
    def brief(action, tools=()) -> str:
        """One line of an action for the numbered list: its command or address whole, and only the size of a source or a text."""
        a = action.args
        if action.kind == "build":
            return f"{'replace the command' if a['name'] in tools else 'build'} {_show(a['name'])} ({clip(_show(a.get('usage') or 'no usage'), 100)}), {len(a['source'])} characters of source"
        if action.kind == "persist":
            return f"persist {clip(_show(a['path']), 100)}, {len(a['text'])} characters"
        if action.kind == "app":
            return (f"make or replace the app {_show(a['name'])}, {len(json.dumps(a['def']))} characters of definition" if "def" in a else
                    clip(f"change the app {_show(a['name'])} with {_show(json.dumps(a['set'], ensure_ascii=False))}", 700))
        if action.kind in ("desk", "style"):
            return clip(f"change the {'look' if action.kind == 'style' else 'desk'} with {_show(json.dumps(a['set'], ensure_ascii=False))}", 700)
        if action.kind == "component":
            return clip(f"change the element {_show(a['name'])} with {_show(json.dumps(a.get('set', a.get('edit')), ensure_ascii=False))}", 700)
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


def _path(p) -> str:
    """A path for a message: as it is when it is plain, else cut, with what a terminal acts on shown as escapes, and in quotes."""
    return p if re.fullmatch(r"[\w./-]{1,120}", p) else '"' + clip(_show(p).replace('"', '\\"'), 120) + '"'


def _trust_hint(p) -> str:
    return f":trust {p}" if re.fullmatch(r"[\w./-]{1,120}", p) else ":trust (with the whole path)"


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
