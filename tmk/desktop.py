"""The desktop: the live windows of the cockpit, one object shared by both frontends (tmk/webui.py, tmk/tui.py), which only draw what it says and
send what the user did. The host knows how to run and draw *an* app, never *which*: an app is data (tmk/apps.py), its place is ui.tmk
(tmk/uilayer.py), its look is style.tmk (tmk/style.py), its data is tmk/sources.py.

A window is an app (an `apps.Instance`) or a card (a drawn UI1 payload or a pin, whose callbacks go through `Cockpit.ui_event`). At most
MAX_WINDOWS are open and an app opens once (asking again raises it). Messages go to the subscribers, from whatever thread caused them, and a
subscriber must not block: open (a window dict, also when an open window is asked for again), frame, close, config, look, note. A frame is sent
only when its `rev` changed; a client ignores a frame older than the one it holds.

Threads. One daemon thread ticks every app that has a clock (a late tick is skipped, never queued; an app whose ticks, with the quiet reads they ask
for, take over SLOW seconds is slowed to ten times its cost) and, every POLL seconds, reads ui.tmk and style.tmk again. It does nothing while no frontend is subscribed. A
visible effect of an app (`run`, `ask`) starts a turn on a thread of its own: a cockpit that is busy refuses it and the window gets a note,
nothing is queued. A quiet read (`run ... into`) is `Cockpit.peek`: judged by the gate, it writes nothing, takes the turn lock without waiting
(busy = skipped, the old value stays) and leaves no event, history, trace, reflex or idle-timer trace.

Lock order, outermost first. The cockpit's turn lock is only ever TRY-taken by this module (peek), so a tick can wait for nobody who waits for it.
  1. the cockpit's turn lock    held by a turn; the actions `app`, `style` ... reach the layers and the desktop under it
  2. Desktop._sync_lock    (re-entrant) one `sync` at a time, and the messages that carry a `gen` (config, look, open) are made and sent under it, so their
     order is the order of what they say; `fault` decides under it too. It is the outermost lock of the desktop's own: it calls the layers (3), the cockpit's
     data lock and the subscribers, never the turn lock (peek is only ever called with it let go: the reads a reload asks for run after it)
  3. a layer's lock (UILayer, StyleLayer)    held for one change or one poll: a stat, a trial and a write
  4. Desktop._lock    a leaf: guards the window table, the subscribers, the pop-out slots, a window's `low` and the `gen` counter; nothing is called while it
     is held (no layer, no instance, no subscriber, no cockpit), so it can be taken under 1, 2 and 3 and never waits for another lock
  5. Desktop._mlock    guards the metrics of `tmk.stats`; it calls the cockpit's data lock (the replay of its events) and nothing of this module
  6. an Instance's lock    a leaf of its own: taken with no other lock of this module held
Subscribers are called after every lock of the desktop's is let go, except the sync lock. Evaluation of an app (up to SLOW seconds) never holds the cockpit's locks.

What a window's trust is made of: `entry_trust` (what ui.tmk says of the app: WEB when the entry is tagged `web`) and `low` (what the window's state has been
touched by: a quiet read of a web file lowers it, and so does the entry's trust before a reload changes it). The window's trust is the lower of the two. What the
state has touched stays with the window: `low` goes up again only when the state is fresh (the window reset by `:forget`, a hot reload that started the state
anew, or a window opened again). Host data (`host.*`) never goes into a prompt because an app that binds it cannot ask or run a visible line; a reload that drops
such a binding starts the state anew, so the data cannot move into an app that can.

Who changes the layers: the user (a typed `:line`, and the chrome of the frontend: launcher, dock, settings) and a brain on a turn of a typed line
(tmk/cockpit.py checks that). A click in an app, a callback or a mini-app never installs, changes or removes an app, a key or the look: an app's
`open` only opens an app that is installed (`install=False`).

What reaches a frame: every string of every frame and message is cleaned by `safe()` (tmk/gate.defang): an escape sequence, a CR, a C1 or a direction
override in a title, a state value or a source value shows as a visible \\x1b and never acts on a terminal or hides what is read."""

from __future__ import annotations

import contextlib
import copy
import threading
import time

from . import apps as A
from .cockpit import Busy
from .gate import defang
from .security import Trust
from .sources import Sources
from .style import Look
from .ui_schema import UIError

MAX_WINDOWS = 16
POLL = 1.0                  # seconds between two looks at the files of ui.tmk and style.tmk
SLOW = 0.2                  # seconds a tick may take before the app is slowed down
NOTES_KEPT = 20
_FOCUS = ("open",)


def safe(v):
    """The value with every string made harmless to draw (gate.defang); the shape and the numbers stay."""
    if isinstance(v, str):
        return defang(v)
    if isinstance(v, list):
        return [safe(x) for x in v]
    if isinstance(v, dict):
        return {k: safe(x) for k, x in v.items()}
    return v


class _Win:
    def __init__(self, wid, kind, name, inst=None, uid="", payload=None, entry_trust=Trust.LOCAL):
        self.id, self.kind, self.name, self.inst, self.uid, self.payload = wid, kind, name, inst, uid, payload
        self.entry_trust, self.low = entry_trust, Trust.KEYBOARD      # what ui.tmk says of the app, and what a quiet read lowered it to for good
        self.tick = inst.defn.get("tick") if inst else None
        self.due, self.sent, self.rev, self.pending, self.rev0 = 0.0, 0, 1, (), 0      # next tick; last frame sent; a card's frame; start's effects; first frame of this definition

    @property
    def defn(self):
        return self.inst.defn if self.inst else None

    @property
    def trust(self):
        return min(self.entry_trust, self.low)


class Desktop:
    """`cockpit`: peek, app_event, ui_event, ui_card, ui_payload, pins, telemetry, subscribe and gate.policy; `ui`: a UILayer; `style`: a StyleLayer.
    `clock` is epoch seconds (what an app's `now` is), `monotonic` drives the ticks; `thread=False` leaves the ticking to `tick_once()`."""

    def __init__(self, cockpit, ui, style, sources=None, clock=time.time, monotonic=time.monotonic, thread=True):
        self.cockpit, self.ui, self.style = cockpit, ui, style
        self._clock, self._mono = clock, monotonic
        self.look = Look(style)
        self._lock, self._sync_lock, self._mlock = threading.Lock(), threading.RLock(), threading.Lock()
        self._wins, self._n, self._subs, self._pop, self._closed, self._gen = {}, 0, [], set(), False, 0
        self._metrics = None
        self._reverted = {}        # app -> the definition the layer took it back to, while that is the one shown (a second failure of it closes the window)
        self.sources = sources or Sources({"tmk.telemetry": cockpit.telemetry, "tmk.stats": lambda: self._stats()}, monotonic)
        self.notes = []
        self._seen = (ui.generation, style.generation)
        self._changed, self._last, self._synced = set(), "ui", 0.0
        self._wake, self._thread = threading.Event(), None
        if thread:
            self._thread = threading.Thread(target=self._loop, name="tmk-desktop", daemon=True)
            self._thread.start()
        for note in (ui.note, style.note):
            if note:
                self._note(note)

    # ---- messages ------------------------------------------------------------------------------------------------------------
    def subscribe(self, fn):
        with self._lock:
            self._subs.append(fn)
        self._wake.set()

        def unsubscribe():
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)
        return unsubscribe

    def _send(self, msg):
        with self._lock:
            subs = list(self._subs)
        msg = safe(msg)
        for fn in subs:
            with contextlib.suppress(Exception):      # a broken frontend must not break the others, nor the tick
                fn(msg)

    def _note(self, text):
        text = defang(str(text))[:400]
        with self._lock:
            self.notes = [*self.notes, text][-NOTES_KEPT:]
        self._send({"type": "note", "text": text})

    # ---- what a frontend asks ---------------------------------------------------------------------------------------------------
    def snapshot(self):
        self.sync()
        with self._lock:
            wins = list(self._wins.values())
        self.look.poll()
        return safe({"windows": [self._public(w) for w in wins], "config": self.ui.config, "apps": self._apps(wins), "pins": self.cockpit.pins(),
                     "look": dict(self.look.tokens), "popouts": self.cockpit.gate.policy.popouts})

    def apps(self):
        """The apps there are: installed ones and the ones that ship, with whether each is open (a list of dicts, as in `snapshot`)."""
        self.sync()
        return safe(self._apps(self._windows()))

    def _apps(self, wins):
        entries, shipped, open_ = self.ui.apps(), A.bundled(), {w.name for w in wins if w.kind == "app"}
        out = []
        for n in sorted({*entries, *shipped}):
            d = entries[n].definition if n in entries else shipped[n]
            title = d["title"]
            out.append({"name": n, "title": n if A.is_expr(title) else title, "about": d.get("about", ""), "icon": d.get("icon", ""), "key": d.get("key"),
                        "installed": n in entries, "open": n in open_, "by": entries[n].by if n in entries else "host", "web": n in entries and entries[n].web})
        return out

    def _public(self, w):
        frame = w.inst.frame() if w.kind == "app" else self._card_frame(w)
        d = w.defn or {}
        size = d.get("window") or {"w": 420, "h": 480}
        return {"win": w.id, "kind": w.kind, "name": w.name, "title": frame["title"], "icon": d.get("icon", ""), "w": size["w"], "h": size["h"],
                "trust": "web" if w.trust < Trust.MODEL else "", "frame": frame}

    def popout(self, win):
        """True when this window may open in a browser window of its own: the policy's `popouts` slots are not all taken. Only the window's own
        title-bar button asks; an app or a brain cannot."""
        cap = self.cockpit.gate.policy.popouts
        with self._lock:
            if win not in self._wins:
                return False
            if win in self._pop:
                return True
            if len(self._pop) >= cap:
                return False
            self._pop.add(win)
            return True

    def popin(self, win):
        with self._lock:
            self._pop.discard(win)

    # ---- windows ----------------------------------------------------------------------------------------------------------------
    def open(self, name, install=True):
        """The id of the window of `name` (an app; `pin:NAME`; `ui:u12` for a drawn UI), opened now or already open. An app that ships with
        tmk-os and is not installed is installed first, by "host", with its suggested key when that key is free and the user has not mapped
        it; only the user's own lines and the chrome do that (`install=False` for an app, a brain on a line the user did not type, a callback)."""
        if not isinstance(name, str):
            raise ValueError("open needs the name of an app")  # noqa: TRY004 - a ValueError is the sentence for the user
        have = self._named(name)
        if have is None:
            if len(self._windows()) >= MAX_WINDOWS:      # before anything is installed or drawn; the check that counts is the one under the lock below
                raise ValueError(f"{MAX_WINDOWS} windows are open: close one first")
            win = self._card(name) if name.startswith(("pin:", "ui:")) else self._app(name, install)
            with self._lock:      # looked at again: a double click made the same window in the meantime, and that one stays
                if self._closed:
                    raise ValueError("the desktop is closed")
                have = next((w for w in self._wins.values() if w.name == name), None)
                if have is None and len(self._wins) >= MAX_WINDOWS:
                    raise ValueError(f"{MAX_WINDOWS} windows are open: close one first")
                if have is None:
                    self._n += 1
                    win.id = f"w{self._n}"
                    self._wins[win.id] = win
        if have is not None:
            self._announce(have)
            return have.id
        try:
            if win.kind == "app":
                self._apply(win, win.pending)
        finally:      # the window is in the table: its `open` goes out whatever its first reads did
            if win.kind == "app":
                win.sent = win.inst.frame()["rev"]       # the `open` message carries this frame
            self._wake.set()
            self._announce(win)
        return win.id

    def _named(self, name):
        with self._lock:
            return next((w for w in self._wins.values() if w.name == name), None)

    def _announce(self, w):
        """The `open` message of a window (a new one, or an open one asked for again: the frontend raises it). Made and sent under the sync lock, with the
        next `gen`, so a frontend that sees two of them, or one and a `config`, knows which is newer."""
        with self._sync_lock:
            self._send({"type": "open", "gen": self._next_gen(), "win": self._public(w)})

    def _next_gen(self):
        with self._lock:
            self._gen += 1
            return self._gen

    def _lower(self, w, trust):
        """What a window's state has touched stays with it: `low` only goes down here."""
        with self._lock:
            w.low = min(w.low, trust)

    def _app(self, name, install):
        entries = self.ui.apps()
        if name not in entries:
            if install and name in A.bundled():
                self._install(name)
                entries = self.ui.apps()
            if name not in entries:
                raise ValueError(f"there is no app called {name} (:apps lists them)" + (f"; {self.ui.note}" if self.ui.note else ""))
        entry = entries[name]
        inst = A.Instance(name, entry.definition, self._clock)
        win = _Win("", "app", name, inst, entry_trust=Trust.WEB if entry.web else Trust.LOCAL)
        win.pending = inst.start(self._data(inst.defn))
        win.due = self._mono() + (win.tick or 0) / 1000
        return win

    def _install(self, name):
        defn = A.bundled()[name]
        self.ui.put_app(name, defn, "host")
        key = defn.get("key")
        if key and self.ui.keys().get(key) == "none" and key not in self.ui.doc["config"].get("keys", {}):      # free, and the user never said anything of it
            with contextlib.suppress(ValueError):
                self.ui.configure({"keys": {key: f"app:{name}"}}, "host")
        self._last = "ui"

    def _card(self, ref):
        uid, payload, trust = self.cockpit.ui_card(ref)
        win = _Win("", "card", ref, uid=uid, payload=payload, entry_trust=trust)
        return win

    def _card_frame(self, w):
        p = w.payload
        return {"title": p["title"], "blocks": [{**b, "id": n} for n, b in enumerate(p["blocks"])], "keys": [], "error": None, "rev": w.rev, "ui": w.uid}

    def close(self, which="all"):
        """Close a window by its id or by the name of its app; `all` closes every one. True when something closed."""
        if which == "all":
            closed = [self._close(w) for w in self._windows()]
            return any(closed)
        with self._lock:
            hit = self._wins.get(which) or next((w for w in self._wins.values() if w.name == which), None)
        return hit is not None and self._close(hit)

    def shutdown(self):
        """The end of the desktop: no more ticks, no window, no subscriber, no reading."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(2)
        self.close("all")
        with self._lock:
            self._subs.clear()
        self.sources.close()
        with self._mlock:
            metrics, self._metrics = self._metrics, None
        if metrics is not None:
            metrics.close()

    def _windows(self):
        with self._lock:
            return list(self._wins.values())

    def _close(self, win):
        with self._lock:
            gone = self._wins.pop(win.id, None)
            self._pop.discard(win.id)
        if gone is not None:
            self._send({"type": "close", "win": win.id})
        return gone is not None

    def fault(self, win, why, rev=None):
        """A frontend could not draw this window. An app that was changed in this session goes back to its previous definition, once for each change
        (the same definition failing again closes the window: two frontends that both fail on one definition can no more swing it between two for
        ever); any other window is closed (it would stay blank). Either way the user is told. `rev` is the frame the frontend failed on: a fault about
        a frame of an older definition than the one shown now is ignored (it has been dealt with)."""
        with self._sync_lock:      # the look at the window and the change of the layer are one step
            with self._lock:
                w = self._wins.get(win)
            if w is None or (isinstance(rev, int) and not isinstance(rev, bool) and w.kind == "app" and rev < w.rev0):
                return
            self._note(f"{w.name}: this window could not be drawn ({why})")
            todo = []
            if w.kind == "app" and w.name in self._changed:
                if self._send_back(w):
                    self._note(f"{w.name} went back to its previous definition")
                    todo = self._sync()
            else:
                self._close(w)
        for w, effects in todo:
            self._after(w, effects)

    def _send_back(self, w):
        """The layer takes an app back to its previous definition. False when it did not (the window is closed then): there is none, or the window
        shows the one it was sent back to already. Runs under the sync lock."""
        if self._reverted.get(w.name) == w.defn or not self.ui.revert(w.name):
            self._close(w)
            return False
        back = self.ui.apps().get(w.name)
        self._reverted[w.name] = back.definition if back else None
        return True

    # ---- events ------------------------------------------------------------------------------------------------------------------
    def event(self, win, rev, block=None, item=None, key=None, values=None):
        """A click, a row, a form or a key in a window. A client names a block and an item or row index, or a key: the callback comes from the
        frame it saw (`rev`) and the values from our own copy of it. Ignored when the window is gone."""
        with self._lock:
            w = self._wins.get(win)
        if w is None:
            return
        if w.kind == "card":
            return self._visible(w, [("card", block, item, values)])
        self._apply(w, w.inst.event(rev, block=block, item=item, key=key, values=values))
        self._frame(w)

    def _apply(self, w, effects):
        """What an app asked for, in order. Reads run at once and their text goes back to the app; `run` and `ask` are visible turns."""
        visible = []
        for fx in effects:
            if fx.kind == "read":
                self._read(w, fx)
            elif fx.kind == "open":
                try:
                    self.open(fx.text, install=False)
                except ValueError as e:
                    self._note(f"{w.name}: {e}")
            elif fx.kind == "close":
                self._close(w)
            else:
                visible.append((fx.kind, fx.text))
        if visible:
            self._visible(w, visible)

    def _read(self, w, fx):
        try:
            q = self.cockpit.peek(fx.text, w.trust)
        except Exception as e:   # noqa: BLE001 - peek has its own answers; whatever else it raises must not end the window's first call, nor the tick
            return w.inst.refuse(f"the quiet read failed ({type(e).__name__})")
        self._lower(w, q.trust)        # a quiet read of a web file lowers the app for good
        if q.problem:
            w.inst.refuse(q.problem)
        elif q.text is not None:
            self._apply(w, w.inst.result(fx.into, q.text))

    def _visible(self, w, todo):
        """The turns of `todo`, in order, on a thread of their own: a cockpit that is busy says so in the window and nothing is queued."""
        trust = w.trust

        def go():
            for step in todo:
                try:
                    if step[0] == "card":
                        self.cockpit.ui_event(w.uid, step[1], step[2], step[3])
                    else:
                        self.cockpit.app_event(step[0], step[1], trust, w.name)
                except Busy as e:
                    return self._note(f"busy: {e}")
                except (UIError, ValueError) as e:
                    return self._note(f"{w.name}: {e}")
                except Exception as e:   # noqa: BLE001 - a thread must say what failed, not die silently
                    return self._note(f"{w.name}: {type(e).__name__}: {e}")
        threading.Thread(target=go, name=f"tmk-desktop-{w.id}", daemon=True).start()

    def _after(self, w, effects):
        """What an app asked for after a call of its own (a tick, a reload that started it anew, a reset), then its new frame. One window's failure is a
        note, never the end of the others' ticks."""
        try:
            self._apply(w, effects)
        except Exception as e:   # noqa: BLE001 - one window must not stop the clock of the others
            self._note(f"{w.name}: {type(e).__name__}: {e}")
        self._frame(w)

    def _frame(self, w):
        """Send the window's frame when it changed since the last one sent."""
        frame = w.inst.frame()
        with self._lock:
            if frame["rev"] == w.sent or w.id not in self._wins:
                return
            w.sent = frame["rev"]
        self._send({"type": "frame", "win": w.id, "frame": frame, "title": frame["title"]})

    # ---- the clock ---------------------------------------------------------------------------------------------------------------
    def _data(self, defn):
        """The latest reading of each source an app binds (None for what cannot be read), by the app's own names for them."""
        bound = A.bindings(defn)
        got = self.sources.read(bound.values()) if bound else {}
        return {n: got.get(s) for n, s in bound.items()}

    def _loop(self):
        while not self._closed:
            try:
                wait = self.tick_once()
            except Exception as e:   # noqa: BLE001 - the clock of every window must outlive one odd failure
                self._note(f"desktop: {type(e).__name__}: {e}")
                wait = POLL
            self._wake.wait(wait)
            self._wake.clear()

    def tick_once(self):
        """Tick every app whose time has come, and look at the files if it is time. Seconds until the next thing to do, or None when nobody is
        subscribed (nothing is read then)."""
        with self._lock:
            idle = not self._subs or self._closed
        if idle:
            return None
        now = self._mono()
        if now - self._synced >= POLL:
            self._synced = now
            self.sync()
        with self._lock:
            due = [w for w in self._wins.values() if w.tick and w.due <= now]
        if due:
            names = {s for w in due for s in A.bindings(w.defn).values()}
            readings = self.sources.read(names) if names else {}
            for w in due:
                if w.id not in self._wins:      # closed since the list was made: nothing to tick, and no read for a window nobody sees
                    continue
                t0 = time.perf_counter()
                effects = w.inst.tick({n: readings.get(s) for n, s in A.bindings(w.defn).items()})
                self._after(w, effects)
                cost = time.perf_counter() - t0       # the quiet reads the tick asked for are part of what it costs
                gap, after = max(w.tick / 1000, 10 * cost) if cost > SLOW else w.tick / 1000, self._mono()
                w.due = w.due + gap if w.due + gap > after else after + gap       # a late tick is skipped, never queued
        with self._lock:
            nxt = min([w.due for w in self._wins.values() if w.tick] + [self._synced + POLL])
        return max(0.0, nxt - self._mono())

    # ---- the files ---------------------------------------------------------------------------------------------------------------
    def sync(self):
        """Pick up a change of ui.tmk or style.tmk (made by anyone) and carry it into the open windows: an app whose definition changed is
        replaced in its window with its state kept; one that was removed closes; one that cannot be replaced or drawn goes back to its previous
        definition, with a note (a second failure closes the window). The layers' own checks mean that is rare. One at a time (the sync lock): two
        threads that each carried a different version into a window could leave the older one there, with no change left to notice."""
        with self._sync_lock:
            todo = self._sync()
        for w, effects in todo:      # the reads a reload asks for, with the sync lock let go
            self._after(w, effects)

    def _sync(self):
        self.ui.poll()
        self.style.poll()
        todo = []
        for _ in range(3):         # a revert is a change too: look again, at most twice more
            gen = (self.ui.generation, self.style.generation)
            before, self._seen = self._seen, gen
            if gen[1] != before[1]:
                self._send({"type": "look", "gen": self._next_gen()})
            if gen[0] == before[0]:
                return todo
            entries, again = self.ui.apps(), False
            for w in self._windows():
                if w.kind == "app":
                    again |= self._reload(w, entries.get(w.name), todo)
            self._cards()
            self._send({"type": "config", "gen": self._next_gen(), "config": self.ui.config, "apps": self._apps(self._windows()), "pins": self.cockpit.pins()})
            if not again:
                break
        return todo

    def _reload(self, w, entry, todo):
        """Carry the layer's definition of an app into its window. True when the app was sent back and the layer must be read again. What the window
        must do afterwards (the reads of a state that started anew) is added to `todo`."""
        if entry is None:
            self._close(w)
            self._note(f"{w.name} was removed, so its window closed")
            return False
        if self._reverted.get(w.name) not in (None, entry.definition):
            del self._reverted[w.name]      # someone changed it since it was sent back: a fault may send it back again
        self._lower(w, w.entry_trust)       # what the state touched while the old entry stood stays, whatever the new entry says
        w.entry_trust = Trust.WEB if entry.web else Trust.LOCAL
        if entry.definition == w.defn:
            return False
        try:
            fresh = self._fit(w, entry.definition, True)
            if self._undrawable(w):      # the state this window holds does not fit the new definition: a good change must not be refused for that
                fresh = self._fit(w, entry.definition, False)
            bad = self._undrawable(w)
        except (ValueError, TypeError, KeyError) as e:      # AppError is one
            bad = str(e)
        if bad:
            self._note(f"{w.name}: its new definition could not be drawn ({bad}); " + ("it went back to the previous one" if self._send_back(w) else "its window closed"))
            return w.name in self._wins
        w.tick, w.due = entry.definition.get("tick"), self._mono()
        w.rev0 = w.inst.frame()["rev"]
        self._changed.add(w.name)
        if fresh:
            with self._lock:
                w.low = Trust.KEYBOARD      # a state that started anew has touched nothing
            todo.append((w, w.inst.start(self._data(w.defn))))
        else:
            self._frame(w)
        return False

    def _fit(self, w, defn, keep):
        """The window's instance takes `defn` (True when its state started anew) and the latest readings of what it binds: a window with no clock would
        show no data until it was opened again."""
        fresh = w.inst.replace(defn, keep)
        w.inst.feed(self._data(defn))
        return fresh

    @staticmethod
    def _undrawable(w):
        """The sentence of why the window's definition cannot draw its state, else ''."""
        error = w.inst.frame()["error"] or ""
        return error if error.startswith("cannot draw") else ""

    # ---- changing the layers (the user's lines and the brain's actions: tmk/cockpit.py decides who may) -------------------------------
    def put_app(self, name, defn, by, web=False):
        """Make or replace an app (the layer checks it and runs its trial) and open it. Returns True when the definition changed."""
        changed = self.ui.put_app(name, defn, by, web)
        self._last = "ui"
        self.sync()
        self.open(name, install=False)
        return changed

    def remove_app(self, name, by):
        """Remove an app and every key, pane and autostart entry that pointed at it: one change, so :undo-ui brings it all back."""
        def edit(doc):
            if name not in doc["apps"]:
                raise self.ui.Error(f"there is no app called {name}")
            del doc["apps"][name]
            cfg = doc["config"]
            if isinstance(cfg.get("keys"), dict):      # a value of a newer build that this one cannot use stays as it is
                cfg["keys"] = {k: t for k, t in cfg["keys"].items() if t != f"app:{name}"}
            if isinstance(cfg.get("layout"), dict) and isinstance(cfg["layout"].get("panes"), list):
                cfg["layout"]["panes"] = [p for p in cfg["layout"]["panes"] if p != name]
            if isinstance(cfg.get("autostart"), list):
                cfg["autostart"] = [a for a in cfg["autostart"] if a != name]
            for k in [k for k in ("keys", "autostart") if k in cfg and not cfg[k]]:
                del cfg[k]
            layout = cfg.get("layout")
            if isinstance(layout, dict):
                if not layout.get("panes"):
                    layout.pop("panes", None)
                if not layout:
                    del cfg["layout"]
        self.ui.change(edit, by, f"removed {name}")
        self._last = "ui"
        self.sync()

    def configure(self, patch, by):
        changed = self.ui.configure(patch, by)
        self._last = "ui"
        self.sync()
        return changed

    def restyle(self, patch, by):
        changed = self.style.configure(patch, by)
        self._last = "style"
        self.sync()
        return changed

    def undo(self, by):
        """Go back one change of the layer that was changed last in this session (else ui.tmk, then style.tmk). The sentence that says what."""
        for layer in ((self.ui, self.style) if self._last == "ui" else (self.style, self.ui)):
            try:
                said = layer.undo(by)
            except layer.Error:
                continue
            self.sync()
            return said
        raise self.ui.Error("there is nothing to undo in ui.tmk or style.tmk")

    def autostart(self):
        """Open what the config says opens at start (after the cockpit is ready); what cannot be opened is a note, not an error."""
        for ref in self.ui.config["autostart"]:
            try:
                self.open(ref)
            except ValueError as e:
                self._note(f"autostart {ref}: {e}")
            except Exception as e:   # noqa: BLE001 - an app that cannot start must not stop the cockpit from starting
                self._note(f"autostart {ref}: {type(e).__name__}: {e}")

    # ---- what the cockpit tells us -----------------------------------------------------------------------------------------------
    def _cards(self):
        """A card follows its UI: gone from the cockpit = closed, rewritten (a renamed command) = a new frame."""
        for w in self._windows():
            if w.kind != "card":
                continue
            payload = self.cockpit.ui_payload(w.uid)
            if payload is None:
                self._close(w)
            elif payload != w.payload:
                w.payload, w.rev = payload, w.rev + 1
                self._send({"type": "frame", "win": w.id, "frame": self._card_frame(w), "title": payload["title"]})

    def follow(self, follow):
        """The `run` templates of the steps of every installed app follow a renamed or removed command (`follow(template)` gives the new template
        and the command words that were removed). One change, by host. Returns ({a removed command: the apps that still run it}, the apps that
        could not be written)."""
        gone, moved = {}, {}
        for name, entry in self.ui.apps().items():
            def go(steps, name=name):
                out = []
                for s in steps:
                    s = dict(s)
                    if isinstance(s.get("run"), str):
                        s["run"], dead = follow(s["run"])
                        for n in dead:
                            gone.setdefault(n, set()).add(name)
                    for part in ("then", "else"):
                        if part in s:
                            s[part] = go(s[part])
                    out.append(s)
                return out
            d = copy.deepcopy(entry.definition)
            for h in d.get("on", {}).values():
                h["do"] = go(h["do"])
            if d != entry.definition:
                moved[name] = d
        still = {n: sorted(a) for n, a in gone.items()}
        if not moved:
            return still, []

        def edit(doc):
            for n, d in moved.items():
                doc["apps"][n]["def"] = d
        try:
            self.ui.change(edit, "host", "followed a renamed command")
        except ValueError:
            return still, sorted(moved)
        self.sync()
        return still, []

    def scrub(self, drawn):
        """`:forget`: a card whose UI was dropped closes, and an app that holds a forgotten text anywhere (its state, its data, its error, a frame it
        keeps) starts again from its definition and shows it (`drawn(value)` is the cockpit's own test, the one it applies to a drawn UI). The numbers
        of tmk.stats are rebuilt from the scrubbed events: the old figures go first, with what the sources cached of them, so an app that starts again
        cannot read the text back. A note that quotes it goes too."""
        with self._mlock:
            old, self._metrics = self._metrics, None
        if old is not None:
            old.close()
        self.sources.drop("tmk.stats")
        self._cards()
        for w in self._windows():
            if w.kind == "app" and w.inst.holds(drawn):
                w.inst.reset()
                with self._lock:
                    w.low = Trust.KEYBOARD
                self._after(w, w.inst.start(self._data(w.inst.defn)))
        with self._lock:
            self.notes = [n for n in self.notes if not drawn(n)]

    def _stats(self):
        with self._mlock:
            if self._metrics is None:
                from .metrics import Metrics
                self._metrics = Metrics(self.cockpit, neutral=True)
            metrics = self._metrics
        return metrics.snapshot()
