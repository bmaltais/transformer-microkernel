"""What the host shows of Omarchy to the OS (brains PR 6, docs/ARCHITECTURE.md "Found brains"): the read-only folder /host/omarchy (`uifiles.tree`) and the brains the host finds from it.

The folder is a fixed allowlist, read when a file is opened: `status.json`, `recipes/NAME.toml`, `remotes/HOST.json` (a pairing that Omarchy itself accepts, only the keys host, dns and models) and
`accounts.json` (`omarchy agent account list --json` cut to plan, signed in and limits: no e-mail, organisation or home). No key file is in it, nor the folder of the keys: a key is a path in a found brain's table,
read at the call (`brains.py`), never here and never by the OS. `status.json` is cut to the fields a brain needs (no error text, link or device id). `found()` makes brains from those files and the shipped profiles alone, never from anything the OS wrote. A pairing with no `models` list connects
everything its machine shares, which needs that machine's own listing (network.json): not found yet."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tomllib

from .brains import PROFILE_DIR, load_profile
from .gate import local_brain
from .requests import BRAIN

CATALOG = "/usr/share/omarchy-local-ai/recipes"
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")      # Omarchy's own (agent_local.py)
DNS_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
RECIPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
FILE_MAX, MAX_FOUND = 256 * 1024, 16      # bytes of a file read; the most brains found


def _word(v, n=80):
    return "".join(c for c in v if c.isprintable())[:n] if isinstance(v, str) else ""


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def _accounts_cli() -> str | None:
    """The output of `omarchy agent account list --json`, or None (it is not installed, it failed, or it took over 3 s)."""
    if not shutil.which("omarchy"):
        return None
    try:
        got = subprocess.run(["omarchy", "agent", "account", "list", "--json"], capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return got.stdout if got.returncode == 0 else None


def clean_accounts(raw) -> list | None:
    """[{provider, threshold, accounts: [{plan, signedIn, limits: [{label, percent, resetsAt}]}]}] of the CLI's JSON: only these fields are kept, each cut and made printable; None when it is not that list."""
    try:
        return [{"provider": _word(p["provider"], 40), "threshold": _number(p.get("threshold")),
                 "accounts": [{"plan": _word(a.get("plan")), "signedIn": a.get("signedIn") is True,
                               "limits": [{"label": _word(x.get("label")), "percent": _number(x.get("percent")), "resetsAt": _word(x.get("resetsAt"), 40)} for x in a.get("limits", [])[:8]]}
                              for a in p.get("accounts", [])[:8]]} for p in json.loads(raw)[:20]]
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


class Omarchy:
    """The Omarchy of `home` (None: none, nothing is shown or found). `catalog`: the folder of its recipes; `accounts()`: the text of its account list; `which`: where a program is.
    What changes the found brains is the content of what `_make` uses (the models that run, the pairings), checked after a cheap stat: a file that is rewritten with the same content, as status.json is at every step of a download, changes nothing."""

    def __init__(self, home, catalog=CATALOG, accounts=_accounts_cli, which=shutil.which):
        self.home, self.catalog, self._cli, self.which = home, catalog, accounts, which
        self.state = os.path.join(home, ".local", "state", "omarchy", "agent-local") if home else ""
        self.config = os.path.join(home, ".config", "omarchy", "agent-local") if home else ""
        self.gen, self._stamp, self._sig, self._found, self._accounts = 0, None, None, None, None

    # ---- reading
    def _file(self, path):
        with contextlib.suppress(OSError), open(path, "rb") as f:
            return f.read(FILE_MAX).decode("utf-8", "replace")
        return None

    def _load(self, path, parse):
        """The file at `path` parsed (json.loads or tomllib.loads), or None when it is missing or does not parse."""
        try:
            return None if (text := self._file(path)) is None else parse(text)
        except (ValueError, RecursionError):      # (a JSON or TOML error is a ValueError)
            return None

    def _recipe(self, rid) -> dict | None:
        return self._load(os.path.join(self.catalog, f"{rid}.toml"), tomllib.loads)

    def _models(self) -> dict[str, dict]:
        """{recipe: the fields of its status.json record that a brain needs}: the rest (an error text, the link, a device id) is not shown."""
        doc = self._load(os.path.join(self.state, "status.json"), json.loads) if self.home else None
        models = doc.get("models") if isinstance(doc, dict) else None
        return {rid: {**{k: _word(m.get(k), 200) for k in ("recipe", "kind", "unit", "endpoint", "name")}, "ctx": _number(m.get("ctx")), "expected_load_seconds": _number(m.get("expected_load_seconds")), "edit": m.get("edit") is True}
                for rid, m in sorted(models.items()) if isinstance(m, dict) and RECIPE.fullmatch(rid)} if isinstance(models, dict) else {}

    def remotes(self) -> dict[str, dict]:
        """{host: {host, dns, models}} for each pairing that Omarchy accepts: the host name is the file's, `dns` is a name, and the key file exists (stat only: a key file is never opened). One with no `models` list connects everything the machine shares: shown, not found."""
        out, folder = {}, os.path.join(self.config, "remotes")
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".json")) if self.home else ()
        except OSError:
            names = ()
        for name in names:
            host, got = name[:-5], self._load(os.path.join(folder, name), json.loads)
            if (HOST_RE.fullmatch(host) and isinstance(got, dict) and got.get("host") == host and DNS_RE.fullmatch(str(got.get("dns", "")))
                    and os.path.isfile(os.path.join(folder, f"{host}.key"))):
                out[host] = {"host": host, "dns": got["dns"], **({"models": [m for m in got["models"] if isinstance(m, str) and RECIPE.fullmatch(m)]} if isinstance(got.get("models"), list) else {})}
        return out

    def accounts(self) -> list | None:
        """The cleaned account list, asked once and again after `reload`."""
        if self._accounts is None:
            self._accounts = (clean_accounts(self._cli()) if self.home else None,)
        return self._accounts[0]

    def _files(self) -> dict:
        """{path in /host/omarchy: what reads its text}: the allowlist, written once (a listing asks nothing of `omarchy`)."""
        if not self.home:
            return {}
        try:
            recipes = sorted(n for n in os.listdir(self.catalog) if n.endswith(".toml") and RECIPE.fullmatch(n[:-5]))
        except OSError:
            recipes = []
        return {**({"status.json": lambda: json.dumps({"models": self._models()})} if os.path.isfile(os.path.join(self.state, "status.json")) else {}),
                **{f"recipes/{n}": lambda n=n: self._file(os.path.join(self.catalog, n)) or "" for n in recipes},
                **{f"remotes/{h}.json": lambda r=r: json.dumps(r) for h, r in self.remotes().items()},
                **({"accounts.json": lambda: json.dumps(self.accounts()) if self.accounts() is not None else ""} if self.which("omarchy") else {})}

    def paths(self) -> list[str]:
        return list(self._files())

    def read(self, path) -> str:
        return self._files().get(path, lambda: "")()

    # ---- what changed, and what is found
    def stamp(self) -> tuple:
        """The modification times of status.json, of the remotes folder and of each pairing file: a cheap stat that says when to read them again."""
        if not self.home:
            return ()
        folder = os.path.join(self.config, "remotes")
        try:
            names = [n for n in os.listdir(folder) if n.endswith(".json")]
        except OSError:
            names = []
        return tuple(_mtime(n) for n in (os.path.join(self.state, "status.json"), folder, *(os.path.join(folder, n) for n in sorted(names))))

    def poll(self) -> int:
        """A number that changes when the content that makes the found brains did (or after `reload`)."""
        if self.home and (now := self.stamp()) != self._stamp:
            self._stamp = now
            running = {rid: m["endpoint"] for rid, m in self._models().items() if m["kind"] == "text" and m["unit"] == "active" and local_brain(m["endpoint"])}
            if (sig := (running, {h: (r["dns"], tuple(r.get("models", ()))) for h, r in self.remotes().items()})) != self._sig:
                self._sig, self._found = sig, None
                self.gen += 1
        return self.gen

    def reload(self):
        """The refresh hook runs again: ask for the accounts again, and make the found brains again."""
        self._accounts, self._found = None, None
        self.gen += 1

    def found(self) -> dict[str, tuple[dict, str]]:
        """{name: ([[brain]] table, where it comes from)}, at most MAX_FOUND."""
        self.poll()
        found = self._found
        if found is None:
            found = self._found = dict(list(self._make(*self._sig))[:MAX_FOUND]) if self.home else {}
        return found

    def _make(self, running, pairs):
        """The brains of a model that runs here (`running`: recipe to its loopback endpoint), of the models of paired machines (`pairs`: host to (dns, recipes)) that the catalog says are text, and of the agent CLIs that are installed and signed in."""
        key = os.path.join(self.config, "key")
        specs = [(f"omarchy-{rid}", url, rid, key, "Omarchy: a model running here (status.json)", False) for rid, url in running.items()]      # (the url of a pairing is Omarchy's own: `remote_record`)
        specs += [(f"{h}-{rid}", f"https://{dns}/local-ai/{rid}/v1", rid, os.path.join(self.config, "remotes", f"{h}.key"), f"Omarchy: a model of the paired machine {h}", True) for h, (dns, ms) in pairs.items() for rid in ms]
        for name, url, rid, keyfile, source, remote in specs:
            recipe = self._recipe(rid)
            if BRAIN.fullmatch(name) and (not remote or (recipe is not None and recipe.get("kind", "text") == "text")):
                yield name, ({"name": name, "kind": "openai", "url": url, "model": rid, "api_key_file": keyfile, "cost": 0,
                              **({"vision": True} if isinstance((seen := (recipe or {}).get("input")), list) and "image" in seen else {})}, source)
        signed = {p["provider"] for p in self.accounts() or () if any(a["signedIn"] for a in p["accounts"])}
        for name in sorted(n[:-5] for n in os.listdir(PROFILE_DIR) if n.endswith(".toml")):      # an agent CLI that is installed and signed in (its tool check runs before it is used; Omarchy lists claude, codex and grok, so copilot cannot be found yet)
            if name in signed and self.which(load_profile(name)["exe"]):
                yield name, ({"name": name, "kind": "agent-cli", "profile": name}, f"Omarchy: {name} is installed and signed in (accounts.json)")
