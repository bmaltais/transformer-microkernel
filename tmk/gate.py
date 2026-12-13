"""What the cockpit asks before anything crosses a border (Issue #15, part D). Pure decisions: no engine, no brain, no network, no
cockpit, so each rule is tested on its own (tests/test_gate.py). The cockpit only calls.

Three crossings, one place each:
  to a brain    brain_problem / scrub / charge:  the policy first (remote brain allowed? spend), then every text is scrubbed (before it is
                clipped: a clip can cut a secret so that no pattern sees it). What feeds a later prompt is stored scrubbed.
  from a brain  restore_reply:  parse, restore the placeholders in `say` and in every action except `fetch` (and a build's `usage`:
                manifests are public), validate again. judge() then sees the RESTORED text: a secret's value may hold `; rm x`.
  to the web    url_problem / net_hosts:  no secret or placeholder in a URL, the policy's hosts (Net checks them on every hop).

Provenance: an action has the trust min(MODEL, the trust of its prompt); judge() says ok, hold (it needs more trust than it has: shown,
not run, until the user types :approve) or deny (the policy forbids it, however sure the user is). Typed lines are KEYBOARD: the file
scopes do not bind them, the build switch does. A file written by a line is labelled WEB when its author or anything the line read was
WEB; only WEB is stored (no rule tells MODEL from LOCAL), so the labels stay few. Documents (notes, pins) have a label store of their own,
so a ramfs line cannot launder them.

No message here holds a secret's value: they name kinds and effects only."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from . import policy as P
from .actions import Reply, validate
from .security import Labels, Trust, Vault, VaultFull, allowed

DOC_LABELS = "/sys/doc-provenance.json"
WITHHELD = "[withheld: too many distinct secrets in this session]"
_ALL = ("/",)
_SPLICE = re.compile(r"(?:^|[\s;|&])(?:tas|persist)(?:\s|$)")     # a line that splices code: a brain must use the build action instead
_WHAT = {"read": "read files", "files": "write or remove files", "code": "build or splice code", "notes": "save a note",
         "fetch": "fetch a page", "show": "draw a UI", "memory": "remember a fact", "policy": "change the policy", "pack": "change a pack"}


@dataclass(frozen=True)
class Verdict:
    kind: str                       # "ok" | "hold" | "deny"
    why: str = ""
    fx: P.Effects | None = None     # what a run line reads and writes (for the labels)


class Gate:
    def __init__(self, policy=P.DEV, vault=None, labels=None, doc_labels=None, spend=None, net_allow=()):
        self.policy = P.effective(policy)
        self.vault, self.labels, self.doc_labels, self.spend = vault or Vault(), labels, doc_labels, spend
        self.net_allow = tuple(net_allow)

    @classmethod
    def for_store(cls, store, policy=P.DEV, net_allow=(), env=None):
        """The gate of a cockpit on `store`: a vault of its own, the two label documents and the spend count in /sys."""
        return cls(policy, Vault(env), Labels(store), Labels(store, DOC_LABELS), P.Spend(store), net_allow)

    def notes(self):
        return [n for n in (self.labels and self.labels.note, self.doc_labels and self.doc_labels.note) if n]

    # ---- to a brain ---------------------------------------------------------------------------------------------------
    def scrub(self, text) -> str:
        """The text with every secret behind a placeholder. Fails closed: past the vault's size the text is withheld."""
        try:
            return self.vault.scrub(str(text))
        except VaultFull:
            return WITHHELD

    def brain_problem(self, brain) -> str:
        """Why this brain may not be asked under the policy, or ''. A brain is remote unless its URL is loopback or its entry says local."""
        if getattr(brain, "remote", True) and not self.policy.remote_brains:
            return f"{self.policy.name}: {brain.name} sends the prompt off this machine and this profile allows only local brains"
        return ""

    def charge(self, brain):
        """Count one brain call before it is made (a call that fails still counts); P.Denied past a cap."""
        if self.spend is not None:
            self.spend.charge(self.policy, getattr(brain, "cost", 0.0))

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

    def url_problem(self, url) -> str:
        """Why a URL may not be fetched (a secret or a placeholder in it, a host or the network the policy forbids), or ''."""
        kinds = self.vault.leaks(url)
        if kinds:
            return f"the URL holds a secret ({', '.join(kinds)}): it stays on this machine"
        if self.policy.net == "off":
            return f"{self.policy.name}: the network is off"
        hosts = self.net_hosts()
        host = (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower().rstrip(".")
        if hosts is not None and not any(host == h.lstrip(".") or (h.startswith(".") and host.endswith(h)) for h in map(str.lower, hosts)):
            return f"{self.policy.name}: {host or 'that host'} is not on the allowlist (--net-allow HOST)"
        return ""

    # ---- trust --------------------------------------------------------------------------------------------------------
    def judge(self, action, trust, cwd="/", tools=(), typed=False) -> Verdict:
        """May `action`, authored with `trust`, run? Policy first (deny beats hold: nothing to approve), then the trust."""
        k, a = action.kind, action.args
        pol = replace(self.policy, read=_ALL, write=_ALL) if typed else self.policy      # a typed line is not bound by the file scopes
        fx, need = None, []
        try:
            if k == "run":
                fx = P.check_line(pol, a["cmd"], cwd, tuple(tools))
                if fx.code and not typed and _SPLICE.search(a["cmd"]):
                    raise P.Denied("a line that splices code (tas, persist) is not for a brain: use the build action, which checks the "
                                   "source and needs a usage")
                need = [e for e, on in (("read", fx.reads), ("files", fx.writes or fx.opaque), ("code", fx.code)) if on]
            elif k == "build":
                if not pol.build:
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
        except P.Denied as e:
            return Verdict("deny", str(e), fx)
        short = [e for e in need if not allowed(e, trust)]
        if short:
            return Verdict("hold", f"it would {' and '.join(_WHAT[e] for e in short)}, and its author has only {_name(trust)} trust", fx)
        return Verdict("ok", "", fx)

    def read_trust(self, fx) -> Trust:
        """The lowest label of the files a line read (a grown tool reads "/": the lowest label there is)."""
        return min((self.labels.lowest(p) for p in fx.reads), default=Trust.KEYBOARD) if self.labels and fx else Trust.KEYBOARD

    def wrote(self, fx, trust, line="") -> str | None:
        """Label what a line wrote: WEB when its author or anything it read is WEB, else no label. An append keeps the old label. A note
        (never a secret) when a label could not be stored."""
        if not (self.labels and fx and fx.writes):
            return None
        low, keep = min(trust, self.read_trust(fx)), ">>" in line
        try:
            for p in fx.writes:
                web = low < Trust.MODEL or (keep and self.labels.of(p) < Trust.MODEL)
                self.labels.mark(p, Trust.WEB) if web else self.labels.forget(p)
        except ValueError as e:
            return f"provenance: {e}"
        return None

    def mark_file(self, path, trust) -> str | None:
        """A file the cockpit wrote itself (curl -o, a note): `wrote` for one path."""
        return self.wrote(P.Effects((), (P.norm(path),), False, "", ()), trust)

    def doc_trust(self, path) -> Trust:
        return self.doc_labels.of(path) if self.doc_labels else Trust.LOCAL

    def mark_doc(self, path, trust):
        """Label a note or a pin: WEB is stored, anything else clears the label."""
        if self.doc_labels:
            self.doc_labels.mark(path, Trust.WEB) if trust < Trust.MODEL else self.doc_labels.forget(path)

    # ---- what the user is shown ---------------------------------------------------------------------------------------
    @staticmethod
    def describe(action) -> str:
        """An action in full, for the user to read before :approve (a build shows its source)."""
        a = action.args
        if action.kind == "run":
            return f"run: {a['cmd']}"
        if action.kind == "build":
            return f"build {a['name']} ({a.get('usage') or 'no usage'}):\n{a['source']}"
        if action.kind == "persist":
            return f"persist {a['path']}:\n{a['text']}"
        if action.kind == "fetch":
            return f"fetch: {a['url']}"
        return f"{action.kind}: {a.get('payload', {}).get('title', '') if action.kind == 'ui' else a.get('text', '')}"


def _name(trust) -> str:
    return "web" if trust == Trust.WEB else Trust(trust).name.lower()


def local_brain(url) -> bool:
    """A brain at this address stays on this machine."""
    return (urlsplit(url).hostname or "") in ("localhost", "127.0.0.1", "::1") or (urlsplit(url).hostname or "").startswith("127.")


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
