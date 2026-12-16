"""What the host shows of Omarchy to the OS (brains PR 6, docs/ARCHITECTURE.md "Found brains"): the read-only folder /host/omarchy (`uifiles.tree`) and the brains the host finds from it.

The folder is a fixed allowlist, read when a file is opened: `status.json`, `recipes/NAME.toml`, `remotes/HOST.json` (a pairing that Omarchy itself accepts, only the keys host, dns, models and disconnected) and
`accounts.json` (`omarchy agent account list --json` cut to plan, signed in and limits: no e-mail, organisation or home). No key file is in it, nor the folder of the keys: a key is a path in a found brain's table,
read at the call (`brains.py`), never here and never by the OS. `found()` makes brains from those files and the shipped profiles alone, never from anything the OS wrote. A pairing with no `models` list connects
everything its machine shares, which needs that machine's own listing (network.json): not found yet."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import time
import tomllib

from .brains import PROFILE_DIR, load_profile
from .gate import local_brain
from .requests import BRAIN

CATALOG = "/usr/share/omarchy-local-ai/recipes"
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")      # Omarchy's own (agent_local.py)
DNS_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
RECIPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
FILE_MAX, ACCOUNTS_TTL, MAX_FOUND = 256 * 1024, 30.0, 16      # bytes of a file shown; seconds an accounts.json stays as read; the most brains found


def _word(v, n=80):
    return "".join(c for c in v if c.isprintable())[:n] if isinstance(v, str) else ""


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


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
    """The Omarchy of `home` (None: none, nothing is shown or found). `catalog`: the folder of its recipes; `accounts()`: the text of its account list; `which`: where a program is."""

    def __init__(self, home, catalog=CATALOG, accounts=_accounts_cli, which=shutil.which, clock=time.monotonic):
        self.home, self.catalog, self._cli, self.which, self.clock = home, catalog, accounts, which, clock
        self.state = os.path.join(home, ".local", "state", "omarchy", "agent-local") if home else ""
        self.config = os.path.join(home, ".config", "omarchy", "agent-local") if home else ""
        self.gen, self._stamp, self._found, self._accounts = 0, None, None, None

    # ---- the folder /host/omarchy
    def _file(self, path):
        with contextlib.suppress(OSError), open(path, "rb") as f:
            return f.read(FILE_MAX).decode("utf-8", "replace")
        return None

    def recipes(self) -> list[str]:
        return sorted(n[:-5] for n in os.listdir(self.catalog) if n.endswith(".toml") and RECIPE.fullmatch(n[:-5])) if os.path.isdir(self.catalog) else []

    def remotes(self) -> dict[str, dict]:
        """{host: its file as the folder shows it} for each pairing that Omarchy accepts: the host name is the file's, `dns` is a name, and the key file exists (stat only). Only host, dns, models and disconnected are kept."""
        out, folder = {}, os.path.join(self.config, "remotes")
        for name in sorted(n for n in os.listdir(folder) if n.endswith(".json")) if self.home and os.path.isdir(folder) else ():      # (a key file is never opened: only its existence is asked)
            host = name[:-5]
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    got = json.load(f)
            except (OSError, ValueError):
                continue
            if (HOST_RE.fullmatch(host) and isinstance(got, dict) and got.get("host") == host and DNS_RE.fullmatch(str(got.get("dns", "")))
                    and os.path.isfile(os.path.join(folder, f"{host}.key"))):
                out[host] = {"host": host, "dns": got["dns"], **{k: [m for m in got[k] if isinstance(m, str) and RECIPE.fullmatch(m)] for k in ("models", "disconnected") if isinstance(got.get(k), list)}}
        return out

    def accounts(self) -> list | None:
        """The cleaned account list, asked again when it is older than ACCOUNTS_TTL or after `reload`."""
        if self._accounts is None or self.clock() - self._accounts[0] > ACCOUNTS_TTL:
            raw = self._cli() if self.home else None
            self._accounts = (self.clock(), clean_accounts(raw) if raw else None)
        return self._accounts[1]

    def paths(self) -> list[str]:
        """The files of the folder (a listing asks nothing of `omarchy`)."""
        if not self.home:
            return []
        return [*(["status.json"] if os.path.isfile(os.path.join(self.state, "status.json")) else []), *(f"recipes/{r}.toml" for r in self.recipes()),
                *(f"remotes/{h}.json" for h in self.remotes()), *(["accounts.json"] if self.which("omarchy") else [])]

    def read(self, path) -> str:
        kind, _, name = path.partition("/")
        if path == "status.json":
            text = self._file(os.path.join(self.state, path))
        elif kind == "recipes" and name.endswith(".toml") and RECIPE.fullmatch(name[:-5]):
            text = self._file(os.path.join(self.catalog, name))
        elif kind == "remotes" and name.endswith(".json"):
            text = json.dumps(self.remotes().get(name[:-5]))
        else:
            text = json.dumps(self.accounts()) if path == "accounts.json" and self.accounts() is not None else ""
        return text or ""

    # ---- what changed, and what is found
    def stamp(self) -> tuple:
        """The modification times of status.json, of the remotes folder and of each pairing file: what the refresh hook (P7) and the found brains follow (a stat each; recipes and accounts are read again at `reload`)."""
        folder = os.path.join(self.config, "remotes")
        names = [os.path.join(self.state, "status.json"), folder, *(os.path.join(folder, n) for n in (sorted(os.listdir(folder)) if os.path.isdir(folder) else ()) if n.endswith(".json"))]
        return tuple(os.stat(n).st_mtime_ns if os.path.exists(n) else None for n in names) if self.home else ()

    def poll(self) -> int:
        """A number that changes when a source file did (the found brains are made again then)."""
        if (now := self.stamp()) != self._stamp:
            self._stamp, self._found = now, None
            self.gen += 1
        return self.gen

    def reload(self):
        """The refresh hook ran: ask for the accounts again, and make the found brains again."""
        self._accounts, self._found = None, None
        self.gen += 1

    def found(self) -> dict[str, tuple[dict, str]]:
        """{name: ([[brain]] table, where it comes from)}, at most MAX_FOUND."""
        if self._found is None:
            self._found = dict(list(self._make())[:MAX_FOUND]) if self.home else {}
        return self._found

    def _recipe(self, rid) -> dict | None:
        with contextlib.suppress(OSError, tomllib.TOMLDecodeError), open(os.path.join(self.catalog, f"{rid}.toml"), "rb") as f:
            return tomllib.load(f)
        return None

    def _make(self):
        key = os.path.join(self.config, "key")
        try:
            with open(os.path.join(self.state, "status.json"), encoding="utf-8") as f:
                models = json.load(f)["models"].items()
        except (OSError, ValueError, KeyError, AttributeError):
            models = ()
        for rid, m in sorted(models):      # a model that runs here, over loopback, and speaks text (a stopped one is no brain until it runs)
            if isinstance(m, dict) and m.get("kind") == "text" and m.get("unit") == "active" and RECIPE.fullmatch(rid) and isinstance(m.get("endpoint"), str) and local_brain(m["endpoint"]):
                yield from self._brain(f"omarchy-{rid}", m["endpoint"], rid, key, self._recipe(rid), "Omarchy: a model running here (status.json)")
        for host, r in self.remotes().items():      # a model of a paired machine, the url as Omarchy makes it (`remote_record`)
            for rid in r.get("models", ()):
                if (recipe := self._recipe(rid)) is not None and recipe.get("kind", "text") == "text":
                    yield from self._brain(f"{host}-{rid}", f"https://{r['dns']}/local-ai/{rid}/v1", rid, os.path.join(self.config, "remotes", f"{host}.key"), recipe, f"Omarchy: a model of the paired machine {host}")
        signed = {p["provider"] for p in self.accounts() or () if any(a["signedIn"] for a in p["accounts"])}
        for name in sorted(n[:-5] for n in os.listdir(PROFILE_DIR) if n.endswith(".toml")):      # an agent CLI that is installed and signed in (its tool check runs before it is used)
            if name in signed and self.which(load_profile(name)["exe"]):
                yield name, ({"name": name, "kind": "agent-cli", "profile": name}, f"Omarchy: {name} is installed and signed in (accounts.json)")

    @staticmethod
    def _brain(name, url, rid, key, recipe, source):
        if BRAIN.fullmatch(name):
            yield name, ({"name": name, "kind": "openai", "url": url, "model": rid, "api_key_file": key, "cost": 0, **({"vision": True} if "image" in (recipe or {}).get("input", ()) else {})}, source)
