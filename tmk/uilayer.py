"""ui.tmk: what the cockpit shows. The apps (windows that are data: state, a view, handlers; tmk/apps.py), the function keys, the layout of
the page and what opens at start. A TMK2 PACK layer in the root of the state dir, mode 0600, one canonical JSON document (tmk/livelayer.py
holds what it shares with style.tmk: the change, the rollback slot per change, undo, the quarantine of a damaged file, poll).

  {"subtype": "ui", "version": 1,
   "apps": {NAME: {"def": {the app definition}, "by": "user"|"host"|"brain:X", "web": false}},
   "config": {"keys": {"f7": "app:sysmon"}, "layout": {"web": "split"|"desktop", "side": 20..60, "panes": [NAME ...]}, "autostart": [NAME|"pin:NAME" ...]}}

`config` is strict for a change (a new key or value that is not right is refused) and every key is optional; what a file already holds that this build cannot
use (a key or a value of a newer build) stays in it, is not used, and is said in `note`, as an app that does not validate is; config / keys() / layout fill in the defaults. A key is a name of letters, digits, + and - (f7, ctrl+k, or `meta`: the Windows key let go alone, in the browser page; it opens `apps` unless the file says otherwise; F1 always helps, F10 always
quits) and goes to help canvas apps quit, `app:NAME`, `pin:NAME` or `none`. An app is checked by tmk.apps.validate_app,
and a new or changed one by its trial (tmk.apps.trial: the app opened and its first frame drawn) before anything is written; both are imported when first needed and can be handed in
(`validate=`, `trial=`). An entry that fails validation in a document that is otherwise good (an older or newer build wrote it) stays in the
file and is not offered, with a note: a bad app can never take the others, or the cockpit's UI, with it. `web` says that text from the web
shaped the app; put_app() without it clears the tag. The manifest offers one panel per app, one hotkey per mapped key and one rule per
layout / autostart setting that is present, with who changed what and why."""

from __future__ import annotations

import copy
import functools
import json
import re
from dataclasses import dataclass

from .jsonlayer import same_json
from .livelayer import (
    BY,
    LiveError,
    LiveLayer,
    digest,
    keys_in,
    merge,
    one_line,
    whole,
    word,
)
from .manifest import Capability
from .security import Trust
from .uifiles import DESKTOP

NAME = "ui.tmk"
APP_NAME = re.compile(r"[a-z][a-z0-9_]{0,15}")
PIN_NAME = re.compile(r"[a-z0-9_-]{1,40}")      # what `Cockpit.pin` makes; the cockpit and the web server use this one (fullmatch)
BUILTINS = ("help", "canvas", "apps", "quit")
KEY_NAME = re.compile(r"[a-z0-9+-]{1,24}")      # a file /etc/keys/NAME: f7, meta (the Windows key, let go alone), ctrl+k
RESERVED_KEYS = ("f1", "f10", "ctrl+c")      # help, quit, and the browser's copy
DEFAULT_KEYS = {"f1": "help", "f2": "app:telemetry", "f3": "canvas", "f4": "app:brains", "f5": "app:layers", "f6": "apps", "f7": "none", "f8": "none",
                "f9": "none", "f10": "quit", "meta": "apps"}
DEFAULT_LAYOUT = {"web": "split", "side": None, "panes": []}      # side None: each frontend keeps its own width
MAX_APPS, MAX_LISTED = 32, 8
SUMMARY = ("What the cockpit shows: the apps (windows with their own state and view), the function keys, the layout of the page and what "
           "opens at start. :undo-ui goes back one change.")


class UILayerError(LiveError):
    """A refused change, or a file that could not be written: one plain sentence."""


@dataclass(frozen=True)
class Entry:
    definition: dict
    by: str         # user, host or brain:NAME
    web: bool       # text from the web shaped it


def _target(v):
    if isinstance(v, str) and (v in BUILTINS or v == "none" or (v.startswith("app:") and APP_NAME.fullmatch(v[4:]))
                               or (v.startswith("pin:") and PIN_NAME.fullmatch(v[4:]))):
        return v
    raise ValueError("a key goes to " + ", ".join(BUILTINS) + ", app:NAME, pin:NAME or none")


def _names(what, v, one):
    if not isinstance(v, list) or len(v) > MAX_LISTED or len(set(map(str, v))) != len(v) or not all(one(x) for x in v):
        raise ValueError(f"{what} must be a list of at most {MAX_LISTED} different names")
    return v


def _config(cfg):
    keys_in("config", cfg, ("keys", "layout", "autostart"))
    keys = cfg.get("keys", {})
    if not isinstance(keys, dict):
        raise ValueError("keys must be an object")  # noqa: TRY004 - a ValueError is the sentence for the user
    if reserved := sorted(set(keys) & set(RESERVED_KEYS)):
        raise ValueError(f"{reserved[0]} is not for an app: F1 always opens help, F10 quits, Ctrl+C is the browser's")
    for k, t in keys.items():
        if not (isinstance(k, str) and KEY_NAME.fullmatch(k)):
            raise ValueError(f"a key is a name of letters, digits, + and - (f7, meta, ctrl+k), not {one_line(str(k), 30)!r}")
        _target(t)
    layout = keys_in("layout", cfg.get("layout", {}), DEFAULT_LAYOUT)
    if "web" in layout:
        word("layout web", layout["web"], ("split", "desktop"))
    if "side" in layout:
        whole("layout side", layout["side"], 20, 60)
    if "panes" in layout:
        _names("layout panes", layout["panes"], lambda x: isinstance(x, str) and APP_NAME.fullmatch(x))
    if "autostart" in cfg:
        _names("autostart", cfg["autostart"], lambda x: isinstance(x, str) and (APP_NAME.fullmatch(x) or (x.startswith("pin:") and PIN_NAME.fullmatch(x[4:]))))


def _usable(cfg):
    """(the part of a config this build can use, [(path, value, sentence)] for each part it cannot). A key or a value of a newer build is kept in
    the file and not used, with a note, as an app that does not validate is: it must not take every app with it into quarantine."""
    used, bad = {}, []
    if not isinstance(cfg, dict):
        return used, [("config", cfg, "config must be an object")]
    for k, v in cfg.items():
        parts = [(f"{k}.{x}", {x: y}) for x, y in v.items()] if k in ("keys", "layout") and isinstance(v, dict) else [(k, v)]
        for path, part in parts:
            try:
                _config({k: part})
            except ValueError as e:
                bad.append((path, part, str(e)))
                continue
            if k in ("keys", "layout") and isinstance(v, dict):
                used.setdefault(k, {}).update(part)
            else:
                used[k] = part
    return used, bad


def _check(doc):
    keys_in("the document", doc, ("subtype", "version", "apps", "config"))
    apps = doc.get("apps")
    if not isinstance(apps, dict) or len(apps) > MAX_APPS or "config" not in doc:
        raise ValueError(f"the document needs apps (at most {MAX_APPS}) and config")
    for n, e in apps.items():
        if not APP_NAME.fullmatch(str(n)):
            raise ValueError("an app name is a lowercase letter and up to 15 letters, digits or _")
        keys_in(f"app {n}", e, ("def", "by", "web"))
        if not (isinstance(e.get("def"), dict) and isinstance(e.get("by"), str) and BY.fullmatch(e["by"])
                and type(e.get("web")) is bool):
            raise ValueError(f"app {n} needs a def (an object), by (user, host or brain:NAME) and web (true or false)")
    if not isinstance(doc["config"], dict):
        raise ValueError("config must be an object")  # noqa: TRY004 - a ValueError is the sentence for the user; what a build cannot use of it is `_usable`'s business


def _web_face(e):
    """True for an entry that web text shaped and that holds a face: a page of HTML and JS is code, and an app made by web text gets none (no face at first)."""
    return e["web"] and "face" in e["def"]


def _about(e):
    return one_line(e["def"].get("about", "")) if isinstance(e["def"].get("about"), str) else ""


def _capabilities(doc):
    caps = [Capability("panel", n, f":app {n}", _about(e)) for n, e in sorted(doc["apps"].items())]
    cfg = _usable(doc["config"])[0]
    caps += [Capability("hotkey", k.upper(), f"echo {t} > /etc/keys/{k}", "does nothing" if t == "none" else f"opens {t}")
             for k, t in sorted(cfg.get("keys", {}).items())]
    if layout := cfg.get("layout"):
        caps.append(Capability("rule", "desk layout", f"echo {layout.get('web', DEFAULT_LAYOUT['web'])} > /etc/desk/layout",
                               one_line(", ".join(f"{k} {v if not isinstance(v, list) else ' '.join(v)}" for k, v in layout.items()))))
    if cfg.get("autostart"):
        caps.append(Capability("rule", "desk autostart", "cat /etc/desk/autostart", one_line("opens at start: " + ", ".join(cfg["autostart"]))))
    return tuple(caps)


def _refuse(what, call, *args):
    """call(*args) with every failure as a ValueError that names `what`: another module's bug must not take the layer down."""
    try:
        return call(*args)
    except ValueError as e:
        raise ValueError(f"{what}: {e}") from None
    except Exception as e:   # noqa: BLE001 - a validator or a trial that crashes refuses the app, nothing else
        raise ValueError(f"{what}: could not be checked ({type(e).__name__})") from None


class UILayer(LiveLayer):
    """The ui.tmk of one state dir. `validate(defn)` raises ValueError for a definition that is not an app, `trial(defn)` lists what goes
    wrong when it runs; both default to tmk.apps."""
    Error = UILayerError
    _home = "/sys/ui"

    def __init__(self, state, base_abi, validate=None, trial=None, shipped=None):
        self._validate, self._trial, self._offered, self._verdicts, self._shipped = validate, trial, {}, {}, shipped
        self.web_faces = False      # may an app that web text shaped have a face? Not in a bare layer; the cockpit sets it from the security level (`set_web_faces`)
        super().__init__(state, base_abi, NAME, "ui", {"apps": {}, "config": {}}, _check, SUMMARY, _capabilities)

    def _checkers(self):
        if self._validate is None or self._trial is None:
            from . import apps
            self._validate, self._trial = self._validate or apps.validate_app, self._trial or apps.trial
        return self._validate, self._trial

    def _reread(self):
        """What `_reindex` checks each app with: the default validator without the expressions (they were checked at install; the app engine may not be up when the document is read, and a verdict
        that said so would be kept), a validator that was handed in as it is."""
        from . import apps
        validate = self._checkers()[0]
        return functools.partial(apps.validate_app, expressions=False) if validate is apps.validate_app else validate

    def _reindex(self):
        """What is offered, from the document. A definition is checked once: the verdict on one that is the same as at the last reindex is kept (a
        change of one app, or of a key, does not check the other 31 again). The document is never changed in place, so it can be kept as the key."""
        validate = self._reread()
        offered, bad, verdicts = {}, [], {}
        for n, e in self._doc["apps"].items():
            seen = self._verdicts.get(n)
            if seen is None or not same_json(seen[0], e["def"]):
                try:
                    if _web_face(e) and not self.web_faces:
                        raise ValueError("an app that web text shaped cannot have a face")
                    _refuse(f"app {n}", validate, e["def"])
                    seen = (e["def"], "", Entry(copy.deepcopy(e["def"]), e["by"], e["web"]))
                except ValueError as err:
                    seen = (e["def"], str(err), None)
            elif seen[2] is not None and (seen[2].by, seen[2].web) != (e["by"], e["web"]):
                seen = (e["def"], "", Entry(seen[2].definition, e["by"], e["web"]))
            verdicts[n] = seen
            if seen[2] is not None:
                offered[n] = seen[2]
            else:
                bad.append(seen[1])
        self._verdicts, self._offered = verdicts, offered
        unused = [f"{path}: {why}" for path, _, why in _usable(self._doc["config"])[1]]
        self._problems = "; ".join(filter(None, ["not offered: " + "; ".join(bad) if bad else "", "not used from config: " + "; ".join(unused) if unused else ""]))

    def _bundled(self):
        """{name: definition} of the apps that ship (`shipped` when it was handed in, else packs/apps)."""
        from . import apps
        return (self._shipped or apps.bundled)()

    def _forms(self):
        with self._lock:
            mine = {n: e["def"] for n, e in self._doc["apps"].items() if not e["web"]}      # (an app web text shaped is no one's copy)
        return {n: digest(d) for n, d in self._bundled().items()}, {n: digest(d) for n, d in mine.items()}

    def _follow(self, doc, names):
        """A panel app (the Dock, the top bar) runs from its shipped definition with no entry, so a copy is dropped; any other installed app keeps its entry (its place, its key, its state) and takes the shipped definition."""
        from . import apps
        shipped, done = self._bundled(), []
        for n in names:
            if n in apps.PANELS and shipped[n].get("panel"):
                done += [n] * (doc["apps"].pop(n, None) is not None)
            elif not same_json(doc["apps"][n]["def"], shipped[n]):
                doc["apps"][n]["def"] = copy.deepcopy(shipped[n])
                done.append(n)
        return done

    def set_web_faces(self, on):
        """Let an app that web text shaped have a face (`on`), or not (the security level says: tight refuses). An entry already in the document is offered or not as the new rule says."""
        with self._lock:
            if bool(on) != self.web_faces:
                self.web_faces, self._verdicts = bool(on), {}
                self.generation += 1
                self._reindex()

    def _check_change(self, old, new, proven=False):
        kept = {(p, json.dumps(v, sort_keys=True, default=str)) for p, v, _ in _usable(old["config"])[1]}
        for path, value, why in _usable(new["config"])[1]:
            if (path, json.dumps(value, sort_keys=True, default=str)) not in kept:      # what is new must be right; what was kept from a newer build may stay
                raise ValueError(why)
        validate, trial = self._checkers()
        for n, e in new["apps"].items():
            if n in old["apps"] and same_json(old["apps"][n]["def"], e["def"]) and not (_web_face(e) and not _web_face(old["apps"][n])):
                continue
            if _web_face(e) and not self.web_faces:
                raise UILayerError(f"app {n} is refused: an app that web text shaped cannot have a face (it is code; make it with blocks)")
            _refuse(f"app {n} is refused", validate, e["def"])
            if not proven and (problems := _refuse(f"app {n} is refused", trial, e["def"])):
                raise UILayerError(f"app {n} is refused: its trial failed ({one_line(problems[0], 300)})")

    # ---- reading ---------------------------------------------------------------------------------------------------------------
    def apps(self):
        """name -> Entry of the apps that can be offered (a fresh copy)."""
        with self._lock:
            return copy.deepcopy(self._offered)

    @property
    def config(self):
        """The config as it is used: the document's, with the defaults filled in."""
        with self._lock:
            cfg = _usable(self._doc["config"])[0]
        return {"keys": {**DEFAULT_KEYS, **copy.deepcopy(cfg.get("keys", {}))}, "layout": {**copy.deepcopy(DEFAULT_LAYOUT), **copy.deepcopy(cfg.get("layout", {}))},
                "autostart": list(cfg.get("autostart", []))}

    def text_trust(self):
        """What the text this layer puts in a manifest or a note is worth (an app's `about`, the sentence about an entry that is not offered, who changed
        what), read from the raw document, so an entry that is not offered counts: WEB when any app is tagged web, MODEL when a brain wrote one, else
        None (the user's and the host's own words)."""
        with self._lock:
            self.poll()
            apps = list(self._doc["apps"].values())
        return Trust.WEB if any(e["web"] for e in apps) else Trust.MODEL if any(e["by"].startswith("brain:") for e in apps) else None

    def keys(self):
        """f1..f10 -> what the key does (a built-in name, app:NAME, pin:NAME or none)."""
        return self.config["keys"]

    # ---- changing --------------------------------------------------------------------------------------------------------------
    def put_app(self, name, defn, by, web=False, key=None, dry=False):
        """Add or replace an app. It must validate and its trial must pass. `key` (one of /etc/keys that has no default) is mapped to the app in the same change, when nobody has said
        anything of it: it has no default and the config does not name it (one step, so the key is free when it is taken, and one undo gives both back)."""
        if not isinstance(name, str) or not APP_NAME.fullmatch(name):
            raise UILayerError("an app name is a lowercase letter and up to 15 letters, digits or _")
        if name == DESKTOP:
            raise UILayerError(f"{DESKTOP} is the name of the file /sys/ui/{DESKTOP}, not of an app")
        if isinstance(defn, dict) and "panel" in defn:
            from . import apps
            if apps.PANELS.get(name) != defn["panel"]:
                raise UILayerError(f"only the apps that ship with a part of the desktop to draw ({', '.join(f'{n}: {k}' for n, k in apps.PANELS.items())}) can have a panel, and only its own kind, not {name}: {defn['panel']}")

        def edit(d):
            d["apps"][name] = {"def": copy.deepcopy(defn), "by": by, "web": bool(web)}
            keys = d["config"].get("keys", {})
            if DEFAULT_KEYS.get(key) == "none" and isinstance(keys, dict) and key not in keys:
                d["config"]["keys"] = {**keys, key: f"app:{name}"}
        with self._lock:
            verb = "changed" if name in self._doc["apps"] else "added"
            return self.change(edit, by, f"{verb} {name}", dry=dry)

    def remove_app(self, name, by):
        with self._lock:
            if name not in self._doc["apps"]:
                raise UILayerError(f"there is no app called {name}")
            return self.change(lambda d: d["apps"].pop(name), by, f"removed {name}")

    def configure(self, patch, by, dry=False):
        """Lay a patch over the config: sections merge key by key, null removes a key (a key goes back to its default)."""
        names = ", ".join(sorted(map(str, patch))) if isinstance(patch, dict) else ""
        return self.change(lambda d: d.__setitem__("config", merge(d["config"], patch)), by, f"config: {names}" if names else "config", dry=dry)

    def revert(self, name):
        """The app goes back to the definition it had before its newest change (taken from history.tmk: validated, not tried again). False when no
        earlier definition is kept."""
        with self._lock:
            self.poll()
            now = self._doc["apps"].get(name)
            for text in self.journal().layer_texts(self.name):
                try:
                    doc = json.loads(text)
                    self._valid(doc)
                except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                    continue
                old = doc["apps"].get(name)
                if old and now and not same_json(old["def"], now["def"]):
                    return self.change(lambda d, old=old: d["apps"].__setitem__(name, copy.deepcopy(old)), "host", f"reverted {name}", proven=True)
        return False
