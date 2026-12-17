"""history.tmk (HISTORY=11): every change the OS made to itself (its grown tools and its live layers), and what `:undo` needs to take it back (#85).

A change has a `layer`: "" for the grown tools, else the file name of a live layer (ui.tmk, style.tmk, components.tmk, skills.tmk: every LiveLayer).

Tools (#93): a change holds the digests, in order, of the journal of grown tools (code/ext_tools.json) before it; what came after it is the `before` of the
next tool change not taken back, or `head`. Whatever changes the journal is recorded (a swap, a build, a typed `tas` or `persist`, tools moved at a start),
so the chain has no hole. An undo puts back the whole list of change N in one swap and marks N and the newer tool changes.

Layers: a change holds the digest of the layer's payload before it (`[]`: there was no file); `layers` has the digest of each layer now ("": no file),
and its text is kept: a layer file that is damaged comes back as it was after its newest change (`last_good`). Taking a change back writes the payload of
before it again (as a change of the layer's own manifest) and marks the changes of that layer from N on.

`entries` keeps the text (a tool's journal line, a layer's canonical JSON payload) that a change not taken back needs and that is not there now, so what comes
back has the same bytes. Every change is written ahead (`pending`) before its target changes, and settled when the file is next loaded (a layer) or at the
next start (the tools): the target is the state it leads to (done) or it is not (it never happened). One change is pending at a time.
A source may hold a value the user typed: the file is private.

One History per state dir in a process: `of(state)` gives it (loaded again when another writer changed the file), a Runtime `register`s the one it opens,
and a live layer `attach`es itself so that `:undo` can reach it."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
import weakref
from collections import Counter

from .jsonlayer import JsonLayer
from .layers import LayerError, LayerType, atomic_write, read_layer
from .manifest import Capability

NAME = "history.tmk"
MAX_CHANGES, MAX_ENTRY_BYTES = 200, 3 << 20    # changes kept; bytes of kept text for undo (the oldest change goes first)
SUMMARY = ("The changes made to your grown tools and to your apps, looks, elements and skills, with who made each one and why, and what puts each back. "
           "A tool's source may hold a value you typed. Private: never exported.")
CAPABILITIES = (Capability("command", "undo", ":undo", "takes back the last change, to a tool or a layer"),
                Capability("store", "changes", "cat /sys/changes.json", "lists the changes made to the tools and the layers"))
_TYPES = {"n": int, "time": int, "who": str, "why": str, "undone": bool, "tools": list, "renamed": list, "before": list, "layer": str}
BUSY = "another change is under way"


def bare(e):
    """A journal entry without its generation, which is only its position."""
    return {k: v for k, v in e.items() if k != "generation"}


def digest(e):
    """Of the text of the line, key order included: the same tool with its keys in another order is another line, and comes back as it was."""
    return hashlib.sha256(json.dumps(bare(e)).encode()).hexdigest()[:16]


def layer_digest(payload):
    """Of a layer's payload (bytes; its canonical encoding, so the same document is the same digest); "" for no file."""
    return "" if payload is None else hashlib.sha256(payload).hexdigest()[:16]


def _as_list(d):
    return [d] if d else []


def _strs(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _change(c):
    """A change of this build, or of #93 (no `layer`: a tool change). An older row also says `web`: ignored."""
    if isinstance(c, dict) and "web" in c:
        c = {k: v for k, v in c.items() if k != "web"}
    keys = set(_TYPES) if isinstance(c, dict) and "layer" in c else set(_TYPES) - {"layer"}
    return (isinstance(c, dict) and c.keys() == keys and all(type(c[k]) is _TYPES[k] for k in keys) and _strs(c["tools"] + c["before"])
            and all(_strs(p) and len(p) == 2 for p in c["renamed"]) and (c.get("layer", "") == "" or len(c["before"]) <= 1))


def _pending(p):
    return (p is None or isinstance(p, dict) and _strs(p.get("after")) and (p.keys() == {"after", "change"} and _change(p["change"])
                                                                            or p.keys() in ({"after", "undo"}, {"after", "undo", "layer"}) and type(p["undo"]) is int
                                                                            and isinstance(p.get("layer", ""), str)))


def _valid(doc):
    return (isinstance(doc, dict) and doc.keys() in ({"head", "changes", "entries", "pending"}, {"head", "changes", "entries", "pending", "layers"})
            and (doc["head"] is None or _strs(doc["head"])) and isinstance(doc["changes"], list) and len(doc["changes"]) <= MAX_CHANGES
            and all(_change(c) for c in doc["changes"]) and isinstance(doc["entries"], dict) and all(isinstance(v, str) for v in doc["entries"].values())
            and _pending(doc.get("pending")) and isinstance(doc.get("layers", {}), dict) and all(isinstance(v, str) for v in doc.get("layers", {}).values()))


def _upgrade(doc):
    """A #93 file in the shape of this build: its changes were all tool changes."""
    doc.setdefault("layers", {})
    p = doc["pending"]
    for c in doc["changes"] + ([p["change"]] if p and "change" in p else []):
        c.setdefault("layer", "")
    if p and "undo" in p:
        p.setdefault("layer", "")
    return doc


def _raw(path):
    """The bytes of a file, None when there is none."""
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _empty():
    return {"head": None, "changes": [], "entries": {}, "pending": None, "layers": {}}


def read_payload(state, name):
    """The payload of the layer file `name` in the state dir: None when there is none, False when it cannot be read."""
    path = os.path.join(state.path, name)
    if not os.path.exists(path):
        return None
    try:
        return read_layer(path, LayerType.PACK).payload
    except (LayerError, OSError):
        return False


# ------------------------------------------------------------------ one History per state dir, and the live layers
_lock = threading.Lock()
_open: dict[str, History] = {}
_attached: dict[tuple[str, str], weakref.ref] = {}


def of(state, base_abi):
    """The History of this state dir in this process: the one registered, unless another writer changed the file since; else one loaded now."""
    with _lock:
        h = _open.get(state.path)
        if h is None or h.stale():
            h = _open[state.path] = History(state, base_abi)
        return h


def register(h):
    """`h` is the History of its state dir from now on (a Runtime that opens the dir)."""
    with _lock:
        _open[h.state.path] = h


def attach(state, name, layer):
    """The live layer that writes `name` in this state dir: `:undo` takes a change of that layer back through it (`layer.take_back(change, by)`)."""
    with _lock:
        _attached[(state.path, name)] = weakref.ref(layer)


def attached(state, name):
    with _lock:
        ref = _attached.get((state.path, name))
    return ref() if ref else None


class History:
    """The history of one state dir. `note` says what happened to a damaged file, or to a layer change a kill cut short. Call `start` once, with the
    tool journal, before a tool change."""

    def __init__(self, state, base_abi):
        self.state, self.lock, self._marked = state, threading.RLock(), None
        self._file = JsonLayer(state, NAME, LayerType.HISTORY, base_abi, _valid, _empty, SUMMARY, CAPABILITIES)
        doc, self.note = self._file.load()
        self._doc = _upgrade(doc)
        self._stamp = self._stat()
        if (said := self._settle_layer()):
            self.note = "; ".join(filter(None, [self.note, said]))

    def _stat(self):
        try:
            st = os.stat(self._file.path)
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size, st.st_ino

    def stale(self):
        """True when the file is not the one this object read or wrote last."""
        return self._stat() != self._stamp

    def changes(self):
        return [dict(c) for c in self._doc["changes"]]      # oldest first, read only

    def after(self, c):
        """The digests of the tool journal right after tool change `c`."""
        return next((x["before"] for x in self._doc["changes"] if x["n"] > c["n"] and not x["undone"] and not x["layer"]), self._doc["head"])

    def _pool(self, journal):
        return {**self._doc["entries"], **{digest(e): json.dumps(bare(e)) for e in journal}}

    def entries(self, digests, journal):
        """The journal entries with these digests, from the journal or the kept text; None when one is not there."""
        pool = self._pool(journal)
        return [json.loads(pool[d]) for d in digests] if all(d in pool for d in digests) else None

    def restore(self, journal, n=None):
        """(the tool change to take back: number `n` or the newest tool change not taken back, the journal as it was before it, "") or (None, None, why not)."""
        with self.lock:
            c = next((c for c in reversed(self._doc["changes"]) if not c["undone"] and not c["layer"] and n in (None, c["n"])), None)
            if c is None:
                seen = next((x for x in self._doc["changes"] if x["n"] == n), None)
                return None, None, ("no change to take back" if n is None else f"change {n} was taken back already" if seen and seen["undone"]
                                    else f"change {n} is not a change of the tools" if seen else f"there is no change {n}")
            old = self.entries(c["before"], journal)
            return (c, old, "") if old is not None else (None, None, f"change {c['n']} cannot be taken back: its tools are not kept any more")

    def plan(self, n=None, layers=None):
        """(the steps of an undo, newest first, "") or (None, why not). The undo takes back change `n` and every later change not taken back, or the
        newest one (of the `layers`, when given: a set of names, "" for the tools). A step is a change: a layer change alone, or the oldest of a run
        of tool changes that follow each other (one swap takes the run back)."""
        with self.lock:
            live = [c for c in self._doc["changes"] if not c["undone"] and (layers is None or c["layer"] in layers)]
            if n is None:
                if not live:
                    return None, "no change to take back"
                n = live[-1]["n"]
            elif not any(c["n"] == n for c in live):
                seen = next((c for c in self._doc["changes"] if c["n"] == n), None)
                return None, f"change {n} was taken back already" if seen and seen["undone"] else f"there is no change {n}"
            todo, steps = [dict(c) for c in live if c["n"] >= n], []
            while todo:
                c = todo.pop()
                while not c["layer"] and todo and not todo[-1]["layer"]:
                    c = todo.pop()
                steps.append(c)
            return steps, ""

    def kept(self, c):
        """(True, the payload of layer change `c`'s layer before it: bytes, or None for no file) or (False, None) when that text is not kept."""
        if not c["before"]:
            return True, None
        cur = read_payload(self.state, c["layer"])
        if cur and layer_digest(cur) == c["before"][0]:
            return True, cur
        text = self._doc["entries"].get(c["before"][0])
        return (True, text.encode("utf-8")) if text is not None else (False, None)

    def last_good(self, name):
        """The payload (text) of the layer ~name~ after its newest settled change, as history.tmk keeps it; None when it keeps none."""
        return self._doc["entries"].get(self._doc["layers"].get(name) or "")

    def layer_texts(self, name):
        """The payloads (text) of `name` as it was before each of its changes that are kept, newest first."""
        return [self._doc["entries"][c["before"][0]] for c in reversed(self._doc["changes"])
                if c["layer"] == name and c["before"] and c["before"][0] in self._doc["entries"]]

    # ------------------------------------------------------------ writing
    def start(self, journal, why="the tools changed while the program was not running", left=()):
        """At the start: settle what a kill left, and record tools that changed while the program was off (`why`; `left`: the journal entries the
        start went away from, kept so that :undo brings them back). What to tell the user, or ""."""
        with self.lock:
            d, p, say = self._doc, self._doc["pending"], ""
            d["entries"].update({digest(e): json.dumps(bare(e)) for e in left})
            if p and self._layer_of(p):      # (settled when it was loaded: only a layer that could not be read is still pending)
                p = None
            if p:
                done = p["after"] == [digest(e) for e in journal]
                if done and (c := p.get("change")):
                    say = f"{', '.join(c['tools'])}: change {c['n']} was installed but the program stopped before it was finished; :undo takes it back"
                self.finish(done, save=False)
            if d["head"] is None and left:
                d["head"] = [digest(e) for e in left]      # no history (missing, set aside, #93-era): the fallback is still a change :undo takes back
            if d["head"] is None:
                d["head"] = [digest(e) for e in journal]      # a new history starts from the tools there are
            else:
                self.record(journal, "host", why, save=not p)
                if p:
                    self._save()      # once, after the record: no text is trimmed before the change that needs it is in the list
            return say

    def record(self, journal, who, why, save=True):
        """The journal changed by itself (a build, a typed `tas` or `persist`): add the change from `head` to it. An error text, or None."""
        with self.lock:
            d, now = self._doc, [digest(e) for e in journal]
            if now == d["head"] or d["head"] is None:
                return None
            d["changes"].append(self._change(who, why, d["head"], journal, self._pool(journal)))
            d["head"] = now
            return self._save() if save else None

    def forget(self, n):
        """Drop change `n`, the newest, from the list (the host's own at a start, the shipped packs: not the person's to undo). The journal stays: head is after it."""
        with self.lock:
            d = self._doc
            if not d["pending"] and d["changes"] and d["changes"][-1]["n"] == n:
                d["changes"].pop()
                self._save()

    def begin(self, who, why, current, new, undo=None, renamed=()):
        """Write ahead a swap from journal `current` to journal `new` (an undo of change `undo`: `new` is its list). The number of the change,
        or None when the file cannot be written or another change is pending: nothing is kept then."""
        with self.lock:
            if self._doc["pending"] or self.record(current, "host", "the tools changed outside the history"):
                return None
            self._mark()
            d, after = self._doc, [digest(e) for e in new]
            d["entries"].update({digest(e): json.dumps(bare(e)) for e in current if digest(e) not in after})      # what leaves: an older change may need it
            if undo is None:
                d["pending"] = {"after": after, "change": self._change(who, why, d["head"], new, self._pool(current), renamed)}
            else:
                d["pending"] = {"after": after, "undo": undo, "layer": ""}
            if self._save(keep=True):
                self.finish(False, save=False)
                return None
            return undo or d["pending"]["change"]["n"]

    def begin_layer(self, name, who, why, before, after):
        """Write ahead a change of the layer `name` from the payload `before` (None: no file) to `after` (bytes). (its number, "") or (None, why
        nothing may change: the file cannot be written, or another change is pending)."""
        with self.lock:
            d = self._doc
            if d["pending"]:
                return None, BUSY
            self._mark()
            bd = layer_digest(before)
            known = d["layers"].get(name)
            if known is not None and known != bd:      # written outside the history (an older build, a hand): its own change, so the chain has no hole
                d["changes"].append(self._layer_change("host", "the layer changed outside the history", name, known))
            if before is not None:
                d["entries"][bd] = before.decode("utf-8")
            d["entries"][layer_digest(after)] = after.decode("utf-8")      # the newest state is kept too: a damaged file comes back from it
            d["layers"][name] = bd
            d["pending"] = {"after": _as_list(layer_digest(after)), "change": self._layer_change(who, why, name, bd)}
            if err := self._save(keep=True):
                self.finish(False, save=False)
                return None, err
            return d["pending"]["change"]["n"], ""

    def begin_undo(self, c, written):
        """Write ahead taking back layer change `c`: its layer becomes the payload `written`. None, or why it may not (an error text)."""
        with self.lock:
            d = self._doc
            if d["pending"]:
                return BUSY
            self._mark()
            cur = read_payload(self.state, c["layer"])
            if cur is not False:
                if cur is not None:
                    d["entries"][layer_digest(cur)] = cur.decode("utf-8")      # what leaves: a newer change taken back is only marked
                d["layers"][c["layer"]] = layer_digest(cur)
            if written is not None:
                d["entries"][layer_digest(written)] = written.decode("utf-8")
            d["pending"] = {"after": _as_list(layer_digest(written)), "undo": c["n"], "layer": c["layer"]}
            if err := self._save(keep=True):
                self.finish(False, save=False)
                return err
            return None

    def finish(self, done, save=True):
        """The pending change is in force (`done`) or it never happened. An error text when the file cannot be written (the next load or start settles it)."""
        with self.lock:
            d = self._doc
            p, d["pending"] = d["pending"], None
            marked, self._marked = self._marked, None
            if p and not done and marked:      # what the begin added goes too: the file is byte for byte as it was before it
                d["entries"], d["layers"], d["changes"], raw = marked
                return self._put_back(raw) if save else None
            if p and done:
                layer = self._layer_of(p)
                if layer:
                    d["layers"][layer] = p["after"][0] if p["after"] else ""
                else:
                    d["head"] = p["after"]
                if "undo" in p:
                    for c in d["changes"]:
                        c["undone"] = c["undone"] or (c["n"] >= p["undo"] and c["layer"] == layer)
                else:
                    d["changes"].append(p["change"])
            return self._save() if save else None

    def _mark(self):
        """Before a begin: what puts memory and the file back as they were when the change does not happen."""
        d = self._doc
        raw = _raw(self._file.path)
        self._marked = (dict(d["entries"]), dict(d["layers"]), [dict(c) for c in d["changes"]], raw)

    def _put_back(self, raw):
        try:
            if raw is None:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self._file.path)
            elif _raw(self._file.path) != raw:
                atomic_write(self._file.path, raw, 0o600)
        except OSError as e:
            return type(e).__name__
        finally:
            self._stamp = self._stat()
        return None

    @staticmethod
    def _layer_of(p):
        return p["change"]["layer"] if "change" in p else p.get("layer", "")

    def settle_layer(self):
        """Settle a layer change a kill cut short, now that the layer file may be readable again (a live layer calls it after its load)."""
        with self.lock:
            return self._settle_layer()

    def _settle_layer(self):
        """A layer change a kill cut short: done when the layer file is what it leads to, else it never happened. What to tell the user, or ""."""
        p = self._doc["pending"]
        if not p or not (layer := self._layer_of(p)):
            return ""
        cur = read_payload(self.state, layer)
        if cur is False:
            return ""      # (cannot be read now: it stays pending, and nothing else is changed until it is settled)
        done = _as_list(layer_digest(cur)) == p["after"]
        c = p.get("change")
        self.finish(done)
        return f"{layer}: change {c['n']} was written but the program stopped before it was finished; :undo takes it back" if done and c else ""

    def _change(self, who, why, before, after, pool, renamed=()):
        """The tool change from the digests `before` to the journal `after`; `pool` has the text of the entries that left."""
        ad = [digest(e) for e in after]
        gone, came = Counter(before) - Counter(ad), Counter(ad) - Counter(before)
        new = [e for e, x in zip(after, ad) if came[x]]
        left = [json.loads(pool[x]) for x in dict.fromkeys(before) if gone[x] and x in pool]
        tools = dict.fromkeys(e.get("name") or e.get("path") or "" for e in (*left, *new))
        return {"n": self._next(), "time": int(time.time()), "who": who, "why": why[:200], "tools": [t for t in tools if t],
                "undone": False, "renamed": [list(p) for p in renamed], "before": before, "layer": ""}

    def _layer_change(self, who, why, name, before):
        return {"n": self._next(), "time": int(time.time()), "who": who, "why": why[:200], "tools": [], "undone": False, "renamed": [],
                "before": _as_list(before), "layer": name}

    def _next(self):
        return max((c["n"] for c in self._doc["changes"]), default=0) + 1

    def _save(self, keep=False):
        """None, or what went wrong writing the file. Trims first: the oldest change goes while the kept text, as the file holds it, is too big, and
        the text no change needs goes too. `keep`: a change is under way and may fail, so only the copy that is written is trimmed."""
        d = self._doc
        if keep:
            d = {**d, "changes": list(d["changes"]), "entries": dict(d["entries"])}
        del d["changes"][:-MAX_CHANGES]
        while True:
            p, head = d["pending"], set(d["head"] or ())
            tools_p = p if p and not self._layer_of(p) else None
            need = ({x for c in d["changes"] if not c["undone"] for x in c["before"]} | (head if tools_p else set())      # (a swap that a kill cuts short: what it left)
                    | (set(p["change"]["before"]) if p and "change" in p and p["change"]["layer"] else set())
                    | set(d["layers"].values()) | (set(p["after"]) if p and not tools_p else set()))      # (each layer as it is: what a damaged file comes back to)
            d["entries"] = {k: v for k, v in d["entries"].items() if k in need and k not in head & set(tools_p["after"] if tools_p else head)}
            if sum(len(json.dumps(v, ensure_ascii=False).encode()) for v in d["entries"].values()) <= MAX_ENTRY_BYTES or len(d["changes"]) < 2:
                break
            del d["changes"][0]
        try:
            self._file.save(d)
        except (OSError, ValueError) as e:
            return type(e).__name__
        finally:
            self._stamp = self._stat()
        return None
