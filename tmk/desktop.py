"""The desktop: the live windows of the cockpit, one object shared by both frontends (tmk/webui.py, tmk/tui.py), which only draw what it says and
send what the user did. The host knows how to run and draw *an* app, never *which*: an app is data (tmk/apps.py), its place is ui.tmk
(tmk/uilayer.py), its look is style.tmk (tmk/style.py), its data is tmk/sources.py.

A window is an app (an `apps.Instance`) or a card (a drawn UI1 payload or a pin, whose callbacks go through `Cockpit.ui_event`). At most
MAX_WINDOWS are open (at the cap the oldest card closes for a new window, never an app) and an app opens once (asking again raises it). Messages go to the subscribers, from whatever thread caused them, and a
subscriber must not block: open (a window dict, also when an open window is asked for again), frame, close, config, look, note, busy. A frame is sent
only when its `rev` changed; a client ignores a frame older than the one it holds. `open`, `config` and `look` carry a `gen`, and so does `snapshot()`: a client
ignores one of these messages whose gen is not above the snapshot's, nor above the newest it has seen.

Threads. One daemon thread ticks every app that has a clock (a late tick is skipped, never queued; an app whose ticks, with the quiet reads they ask
for, take over SLOW seconds is slowed to ten times its cost), fires the `every` triggers whose time has come (the first one an interval after the window
opened or its definition changed; a late one fires once and the ones it missed are skipped; an app whose only clock is a timer is not ticked by it) and, every POLL seconds, reads ui.tmk and style.tmk again. It does nothing while
no frontend is subscribed. A visible effect of an app (`run`, a plain `ask`) starts a turn on a thread of its own: a cockpit that is busy refuses it (a `run` that needs no brain goes beside a turn that waits for one, #34) and the window gets a note,
nothing is queued. A request (an `ask` with `into` or `reply`, from any handler) is no turn: it goes to the brain service (`Cockpit.brain_service`,
tmk/brainservice.py), at once and whatever the visible turns of the same click do, and runs beside the user's turns; its reply or its failure comes back on a worker
thread of the service, to the instance (`reply`, `refused`) and then through the effects it returns, only while the epoch of the effect is still the instance's.
Each window keeps the requests it has out (`_Win.out`): a newer request of the same `into` replaces the one still out, an unattended one equal to one out is not made again,
and a reply or failure is claimed once, under the request lock, so that a request that was replaced, stopped or closed with its window delivers nothing. Closing the window cancels its
requests. A frontend tells a window's body size (columns and text rows) to `resize`, the one place for both: the handler `resized` of the app runs once for each different size, and only the newest of the sizes that come while one is applied counts. The open triggers (`Instance.opened`) run after `start` when a window opens and when its state starts anew (a reload that cannot keep it, `:forget`), and again after the user
allowed the hosts an app asked for (`reopen`, which ends the requests the window had out first); never on a retry of `start`. A quiet read (`run ... into`) is `Cockpit.peek`: judged by the gate, it writes nothing, takes the turn lock without waiting
(busy = skipped, the old value stays) and leaves no event, history, trace, reflex or idle-timer trace. The frontends mark a window that has requests out: `busy` messages (and `snapshot()['busy']`) say how many each app has out, in order of their `seq`.

Lock order, outermost first. The cockpit's turn lock is TRY-taken by this module (peek, app_event) but for `line`, so a tick can wait for nobody who waits for it (`app_event` waits
at most `COMMIT_WAIT` for a holder of a few milliseconds, as every line does). No request holds the turn lock or the sync lock while it is served, and no callback of the service waits for either:
a request that waits for the user's word about a host TRY-takes the turn lock every `ASK_EVERY` seconds (`Cockpit._need_host`) to put the question, and lets it go at once; the tick thread and a turn never wait for a request.
  0. `Desktop.line` (a line typed in an app's bar) runs on a webui thread as a frontend's typed line does: it waits for the turn lock in `Cockpit.submit` with no lock of this module held
  1. the cockpit's turn lock    held by a turn; the actions `app`, `style` ... reach the layers and the desktop under it, and so does `:forget` (`scrub`)
  2. Desktop._sync_lock    (re-entrant) one `sync` at a time. It is the outermost lock of the desktop's own: the table of windows changes under it only (a window
     is made, put in the table, announced and closed under it), and the messages that carry a `gen` (config, look, open) and `close` are made and sent under it, so
     their order is the order of what they say; `snapshot` is built, `fault` decided and `scrub` (`:forget`) done under it too: a window that is being made is in the table
     before a forget looks, so what it was made of is forgotten with the rest. It calls the layers (3), the sources (4), the request lock (6), the cockpit's data
     lock and the subscribers, never the turn lock (the reads a reload or an open asks for run after it is let go)
  2b. a window's `order` lock    held by one `_draw` of that window from the read to the send, so that its frames go out in the order they were read (a read made
     before a change, a tick's, is never sent after the frame that carried the change). Taken under 1 and 2 only (never under 3 to 9); it takes the leaves 7 and 8 and calls
     the subscribers, which only queue; no other window's order lock is wanted while it is held
  2c. the state writer    (`_Writer`: one thread, one FIFO of jobs) the only thread that waits for the runtime's own lock (outside this list: held for one kernel operation) for the files of an app's state, so no click, tick or open ever waits for
     a run or a build. Everyone else only queues a job (`Save`, `Load`, `Forget`, `Erase`: a queue's own lock, a leaf, taken under any lock above) or, on `open`, tries one read without waiting. Its jobs take the sync lock to hand what they read to a window (`Load`),
     and nothing under the sync lock waits for the writer; `shutdown` is the one that does, with no lock held
  3. a layer's lock (UILayer, StyleLayer)    held for one change or one poll: a stat, a trial and a write
  4. Sources._lock    held while a source is read (one reader at a time); a reader of `tmk.*` is a fact (`uifiles.Facts`): its producer calls the cockpit's data lock, `_mlock` (stats) and the UILayer's lock (3: `apps`,
     `changes` and `layers` take it under this lock, so a holder of a layer's lock never waits for the sources); a reader of "/PATH" only TRIES the Runtime's lock (`Held`: the last text stays)
  5. Desktop._mlock    guards the metrics of `tmk.stats`; it calls the cockpit's data lock (the replay of its events) and nothing of this module
  6. Desktop._rlock    guards the requests every window has out and is held for one claim: a request is put in, replaced, delivered or stopped, and the instance is told (`reply`,
     `refused`) in the same step, so that what was replaced never lands after what replaced it. It calls an Instance's lock (8) and the leaf (7). Never held while a ticket is cancelled, a
     request is submitted or an effect is applied: the service calls the frontends' mark, and an effect may take any lock above
  7. Desktop._lock    a leaf: guards the window table, the subscribers and the `gen` counter; nothing is called while it is held (no layer, no
     instance, no subscriber, no cockpit), so it can be taken under any of the above and never waits for another lock
  8. an Instance's lock    a leaf of its own: taken with no other lock of this module held except 1, 2, 2b and 6 (the turn lock asks `live` of it before a turn starts)
  8b. a `_Using`'s press lock    a leaf (`_Using._plock`): the one press that is open and its answer, taken by the webui threads that carry a face's tagged calls, by the `use` and (from `drew`, under 3) by the report of a page; nothing is called while it is held
  9. Desktop._blk    orders the `busy` messages: it holds the sequence number and asks the service who has requests out (the service's own lock is a leaf), and nothing else; the message is sent after it is let go
Subscribers are called after every lock of the desktop's is let go, except the sync lock and a window's order lock. A clock-less app whose first quiet reads were dropped (a turn was on, a reload
or a forget came) is started again from the tick thread, at most RETRIES times, each later than the one before, and quietly. Evaluation of an app (up to SLOW seconds) never holds the cockpit's locks.

What a window's trust is made of: the `Instance` owns it (tmk/apps.py), together with its `epoch`, because the host may never read a trust in one step and use
it in another. Its trust is the lower of `entry` (what ui.tmk says of the app: WEB when the entry is tagged `web`) and `low` (what its state has been touched
by: a quiet read of a web file lowers it, and so does the entry's trust before a reload changes it). What the state has touched stays with the window: `low`
goes up again only when the state is fresh (the window reset by `:forget`, a hot reload that started the state anew, or a window opened again). An effect an
app makes carries the epoch and the trust of that moment and is judged by them; what the desktop asks of the world for an app (readings, a quiet line) is
handed back with the epoch it was asked for. The epoch grows at every replace, reset, `:forget` and close, and anything of an older one is dropped: nothing an
app made or was told before is applied to what it is now. Host data (`host.*`) is in no prompt of its own accord: an app that binds it, or has a `line`, cannot ask or run a
visible line (a brain sees it only by reading that window on the user's own act); a reload that drops such a binding starts the state anew, so the data cannot move into an app that can.

Who changes the layers: the user (a typed `:line`, and the chrome of the frontend: launcher, dock, settings) and a brain on a turn of the user's own act (a typed line, or a click, key or form
of a window of tmk that web text did not shape; tmk/cockpit.py checks that). A mini-app, a page's button, an app's clock or an app that web text shaped never installs, changes or removes an app, a key or the look: an app's
`open` only opens an app that is installed (`install=False`).

What reaches a frame: every string of every frame and message is cleaned by `safe()` (tmk/gate.defang): an escape sequence, a CR, a C1 or a direction
override in a title, a state value or a source value shows as a visible \\x1b and never acts on a terminal or hides what is read."""

from __future__ import annotations

import collections
import contextlib
import copy
import functools
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import replace
from typing import NamedTuple

from . import applane, face, uifiles
from . import apps as A
from . import style as styles
from .appspec import SHOTS, WAIT_MAX, Cant
from .brainservice import Request
from .cockpit import DRAW_WAIT, Busy
from .gate import defang
from .jsonlayer import same_json
from .policy import Denied
from .runtime import Held, Rate
from .security import Trust
from .sources import Sources
from .ui_schema import UIError
from .uilayer import Entry
from .userfs import quote

MAX_WINDOWS = 16
SCENE_PAGES = 8             # the pages whose account of their desktop (`scene`) is kept: the one that said it last is the one a brain reads
LOADING = "Loading its saved state: clicks and keys wait until it is in."      # the one line of a window that opened while the files could not be read (its `Load` is not done)
POLL = 1.0                  # seconds between two looks at the files of ui.tmk and style.tmk
SLOW = 0.2                  # seconds a tick may take before the app is slowed down
NOTES_KEPT = 20
RETRIES, RETRY = 5, 0.5     # an app with no clock whose first reads were dropped is started again at most RETRIES times, the first after RETRY seconds, then twice as late
FAILS_MAX = 5               # failures whose `failed` handler asked again (by itself): the next one only shows the error, so that no retry loop spins; only a reply or the user's own event starts the count again
FETCHES_MAX = 4             # fetches of one window that are out at once
READS_MAX = 32              # quiet reads that one event, tick or answer may lead to, with those their answers ask for
STOPPED = "stopped by the user"
PRESS_WAIT = 2.0            # seconds the page has to carry out one press of a brain's `use` (the face's calls and sets with it must be there by then)
PRESS_CALLS = 8             # calls and sets one press lets through
TEST_TITLE = " (test)"      # what a test window's title says after the app's own, so the person can tell it from their window
FLUSH_WAIT = 30             # seconds `shutdown` gives the state writer to write what is queued (a run or a build can hold the runtime for minutes)


def safe(v):
    """The value with every string made harmless to draw (gate.defang); the shape and the numbers stay."""
    if isinstance(v, str):
        return defang(v)
    if isinstance(v, list):
        return [safe(x) for x in v]
    if isinstance(v, dict):
        return {k: safe(x) for k, x in v.items()}
    return v


def restored(new, old):
    """What a face sent back (`new`), with every string that is only the defanged text of the one it was given put back as it was: a value comes back as it
    went out, though the face saw `safe(old)`. A string, list or dict that the face changed stays as the face made it."""
    if isinstance(new, str):
        return old if isinstance(old, str) and new == defang(old) else new
    if isinstance(new, list):
        return [restored(n, old[i] if isinstance(old, list) and i < len(old) else None) for i, n in enumerate(new)]
    if isinstance(new, dict):
        return {k: restored(v, old.get(k) if isinstance(old, dict) else None) for k, v in new.items()}
    return new


def _mark(trust) -> str:
    """What the clients show of a window's trust: "web" when web content has shaped it, else nothing."""
    return "web" if trust < Trust.MODEL else ""


class _Win:
    def __init__(self, kind, name, inst=None, uid="", payload=None, trust=Trust.LOCAL):
        self.id, self.kind, self.name, self.inst, self.uid, self.payload, self._trust = "", kind, name, inst, uid, payload, trust
        self.due, self.sent, self.rev = 0.0, (0, ""), 1      # next tick (or retry); last frame sent (its rev, and the stamp of its face); a card's frame
        self.mark = ""                                 # the mark of trust that went out with it: a change of the mark alone is a message too (`_draw`)
        self.order = threading.Lock()                  # one `_draw` of this window at a time, from the read to the send: frames go out in the order they were read
        self.tries, self.redo = RETRIES, None          # retries left; the first read to make up for (an Effect), or None
        self.timers = []                               # [index of the `every` trigger, seconds, next time] of each, on the desktop's monotonic clock
        self.gone = []                                 # effects of requests that ended in a reload that is being taken back: the app is told after it
        self.want, self.sizing = None, False           # the newest body size not applied yet, and whether a call of `resize` is applying one (under Desktop._lock)
        self.touched = 0                               # when the user last used it: opened, raised or focused (`Desktop.touch`, from a frontend), or clicked
        self.report = None                             # how the terminal says it drew the window (`Desktop.drew`), in memory only
        self.using = None                              # while a brain's `use` works the window: its `_Using` (`named` is the list of what the app asks, `_apply`), else None
        self.test = False                              # a brain's `use` works this window (`Desktop.using`): a copy of an app's state beside the person's own window of it, never saved, closed when the use ends
        self.lines, self.held = [], []                 # visible lines whose steps wait for them (`Effect.then`), from the click to the end of their turn; the one that the cockpit holds for :approve (both under Desktop._rlock)
        self.kept, self.failed = {}, None              # the text of each state file as last read or written (the state writer's); the state a refused save could not write (told once, not tried again until it changes)
        self.given = None                              # (what an opener gave while it loaded: `Desktop._give` takes it when the load is done)
        self.loading = False                           # opened while the state writer or a run had the files: its `Load` has not taken them yet; it saves nothing, takes no input and runs no clock before
        self.out, self.fails = [], 0                   # the requests this window has out (`_Out`, oldest first, under Desktop._rlock); failures in a row that were answered by asking again

    @property
    def defn(self):
        return self.inst.defn if self.inst else None

    @property
    def tick(self):
        return self.inst.defn.get("tick") if self.inst else None

    @property
    def panel(self) -> str:
        """The `panel` kind of an app's definition (tmk/apps.py `PANELS`: "dock" or "top"): part of the desktop, in no window of any frontend. Web text never makes one (a web-shaped app is a window), and an app has only the kind that is its own.
        A test window (a brain's `use`) is never a panel: it is drawn as a window, so the page's one strip of that kind stays the real one's, and its end takes nothing from the strip."""
        return kind if (kind := self.inst.defn.get("panel", "") if self.inst and not self.inst.shaped and not self.test else "") == A.PANELS.get(self.name) else ""

    @property
    def trust(self):
        """An app's is its instance's (it changes as the state touches things); a card's is its UI's."""
        return self.inst.trust if self.inst else self._trust


class _Out:
    """A request of a window that is out. `state` moves once, under Desktop._rlock, from "out" to what became of it: "done" (its reply or failure was delivered), "stopped",
    or "gone" (replaced, dropped with its epoch or its window): only the first claims the delivery."""

    def __init__(self, fx):
        self.fx, self.ticket, self.state = fx, None, "out"


class _Using:
    """The open window of an app as a brain's `use` works it (`appspec.play_lines` fires words at it): what the app asks for goes through `Desktop._after`, which makes
    the quiet reads and puts every other effect in `named`. `wait` pauses for the `left` seconds of the action. It is the instance it began with (a window that closed or was
    made anew meanwhile ends the action): the turn's trust lowers it before each event, and `trust` is the lowest it had."""

    def __init__(self, desk, w, trust, pause):
        self._desk, self._w, self._inst, self._turn, self._pause = desk, w, w.inst, trust, pause
        self.named, self.left, self.cut, self.sized = [], WAIT_MAX, False, None      # the effects named; seconds of waiting left; whether a wait was cut; the size it set
        self._old, self._low = w.inst.size, Trust.KEYBOARD
        self.asked, self.hit, self.got, self.heard = None, None, None, False      # the room asked of the frontends (`_room`), the newest report of a window of that size, the newest report of any size since, whether the app was told the size `asked`
        self.blind = False      # a size was told to the app as data only: no frontend drew the window at it, so how it looks is not known
        self.cant = None      # the most a refused size could be (None: no report came, so no limit is known)
        self.eyes, self.room, self.pictures = False, SHOTS, []      # whether the brain of this use can look at images and how many more pictures this turn may have (the cockpit says: `Cockpit._do_use`); the pictures its `{shot}` words made: (PNG, the trust of what is in it, what it shows)
        self._plock, self._press = threading.Lock(), None      # the press that is open (`press`), under its lock: the page's calls come on threads of the web server

    def __getattr__(self, name):      # `defn` and `size` are the app's
        return getattr(self._inst, name)

    def frame(self):
        """The frame shown now. What is read of the window counts at the trust it had then, also when its state starts anew later."""
        frame, trust, _ = self._inst.shown()
        self._low = min(self._low, trust)
        return frame

    @property
    def trust(self):
        return min(self._low, self._inst.trust)

    def alive(self):
        return self._desk._open(self._w) and self._w.inst is self._inst

    def step(self):
        """Before each event and after a wait: a cancel ends it, the window must be the one it began with, and the turn's trust lowers it."""
        self._pause(0)
        if not self.alive():
            raise ValueError("the window closed")
        self._inst.lower(self._turn)
        self._low = min(self._low, self._inst.trust)

    def event(self, *a, **k):
        self.step()
        return self._made(self._inst.event(*a, **k))

    def resized(self, cols, rows):
        self.step()
        if not self.blind and self._inst.size is None:
            self._until(lambda: self._inst.size, self._pause)      # (the test window opened a moment ago: its frontend tells its size as it draws it)
        if self.blind or not self._desk._draws or self._inst.size is None:      # no frontend draws, or none has told a size: the app is told it as data (and from then on, as its size is no frontend's)
            self.blind = True
            return self._made(self._inst.resized(cols, rows))
        if self.cant and (cols > self.cant[0] or rows > self.cant[1]):      # (a size that is not smaller than the one refused costs no wait)
            raise Cant(self._why(cols, rows, self.cant))
        n = len(self.named)
        self._room([cols, rows], (cols, rows))      # the frontends make it; the app hears it from their own report of it (`Desktop.resize`)
        if not self._until(self._reported, self._pause, 2):      # (a resize is a round trip through the page, and a busy page is slow)
            at = (self.got["cols"], self.got["rows"]) if self.got else (0, 0)
            with self._desk._drawn:
                self.asked = None      # the page is as it reports itself now, whatever its size: what the next press or `fits` reads (`Desktop.seen`)
            self.cant = at if at[0] and at[0] <= cols and at[1] <= rows else None      # (no report at all, (0, 0), says nothing of what the window can be)
            raise Cant(self._why(cols, rows, at))
        return self.named[n:]

    @staticmethod
    def _why(cols, rows, at):
        most = " and ".join(f"{n} {w}" for n, want, w in ((at[0], cols, "columns"), (at[1], rows, "rows")) if n < want)      # (a side that fell short is the most there is: the brain need not guess again)
        return f"cannot be {cols}x{rows} here: the window gets {at[0]}x{at[1]}" + f", at most {most}" * bool(most) if at[0] else "cannot be known here: no terminal or page reports how the window is drawn"

    def _room(self, temp, asked):
        """Tell the frontends to give the window `temp` (columns, rows) as a room beside the user's own, or to take it back (None). Each reports it as it draws, and the newest
        report of the size `asked` counts (`hit`; one of that size that is there already counts at once, but not for the user's own size back). What the app asks meanwhile is named (`Desktop.resize`)."""
        with self._desk._drawn:
            r = self._w.report
            self.heard = self._inst.size == asked
            self.asked, self.got, self.hit = asked, None, r if temp and r and (r["cols"], r["rows"]) == asked else None
        self._desk._send({"type": "room", "win": self._w.id, "size": temp})

    def _reported(self):
        return self.hit is not None and not self._w.sizing and self.heard      # (the drawing may be told before the size)

    def _until(self, get, pause, waits=1):
        """`get()` once it is true: waits up to `waits` times DRAW_WAIT seconds while a frontend that draws is open, `pause` by 0.05 (a cancel ends it)."""
        end = time.monotonic() + DRAW_WAIT * waits * bool(self._desk._draws)
        while not (got := get()) and time.monotonic() < end:
            pause(0.05)
        return got

    def _made(self, effects):
        self._desk._after(self._w, effects)
        return effects

    def wait(self, seconds):
        self.cut |= seconds > self.left
        self.left -= (seconds := min(seconds, self.left))
        self._pause(seconds)
        self.step()
        return []

    # ---- a face pressed: `[Label]` and `(field=value)` on the page of a face (tmk/web/face/bridge.js `pressNow`) ---------------------------------------------------------
    def screen(self):
        """What the window shows now as a brain reads it (`uifiles.screen`): a face is the text its page reports, as it was measured at the frame that is shown."""
        frame = self.frame()
        return uifiles.screen(frame, report=self._desk.seen(self._w, 0, frame["rev"])[0] if frame.get("face") else None)

    def face_shown(self):
        """The texts a person reads in the face now (what `~ text` looks for): its page's text and the label of each control. Waits for the measure of the frame shown."""
        report = self._until(lambda: self._desk.seen(self._w, 0, self.frame()["rev"])[0], self._pause)
        face = (report or {}).get("face") or {}
        return [face["text"], *(c["l"] for c in face["controls"] if c["l"])] if face else []

    def press(self, what, label, value=None):
        """`[Label]` (`what` "button") or one `name=value` of `(name=value; ...)` (`what` "field") on the face of this window, as a person does it: ([the effects the app
        asked for], why not). The control is found in the newest measure of the page (`uifiles.face_control`, so a label that is not in it, or a control that is cut, clipped or covered, fails
        with the reason), the page that made that measure is told to press it (a `press` message that names the page, blocks.js `facePress`, then the bridge: every other page open ignores
        it), and the page's calls and sets made during that press come back with a token that only this press has, from that page only (`hold`): they run here, at the trust of this turn
        (`lower`), and what the app asks for is named, not made. Waits for the page to answer, and then for the measure that the same page makes after it (the report carries the token of the
        press it follows: one that was in flight before the press is not it, and a press that changes nothing the app holds is measured too), so that what comes next is read as it is after."""
        self.step()
        frame = self.frame()
        report = self._until(lambda: self._desk.seen(self._w, 0, frame["rev"])[0], self._pause)
        face, page = (report or {}).get("face"), (report or {}).get("page")
        if not face or not isinstance(page, str):
            return [], "cannot be known here: no page reports how the face is drawn"
        found, why = uifiles.face_control(face, what, label)
        if found is None:
            return [], why
        n, c = found
        token = secrets.token_urlsafe(16)
        with self._plock:
            self._press = p = {"token": token, "page": page, "epoch": frame["face"]["epoch"], "left": PRESS_CALLS, "answer": None, "effects": [], "named": self.named,
                               "until": time.monotonic() + PRESS_WAIT, "seen": None}
        try:
            self._desk._send({"type": "press", "win": self._w.id, "page": p["page"], "wait": PRESS_WAIT, "token": token, "id": n, "k": c["k"], "l": c["l"], **({"value": value} if what == "field" else {})})
            while p["answer"] is None and time.monotonic() < p["until"]:
                self._pause(0.05)
            if p["answer"] is None or not p["answer"][0]:
                return [], f"{what} {c['l']!r} (face.{n + 1}) was not pressed: " + (p["answer"][1] if p["answer"] else "no page answered")
            self._until(lambda: p["seen"] is not None, self._pause)
        finally:
            with self._plock:      # the press is over: a call that comes now is late
                self._press = None
        return p["effects"], ""

    def shot(self, what):
        """`{shot}` (this window), `{shot [Label]}` (a control of its face) or `{shot desk}` (the whole desktop): a picture of tmk's own copy of the desk (`Desktop.shoot`), kept in `pictures` for the brain
        with the lowest trust of what is in it. ([], why not): the brain cannot see images, no chromium, or the control is not in the last look at the face. Waits as a press does (the page of
        a copy asks the desktop for its state, so the turn lets go of its lock meanwhile, and a cancel ends the wait)."""
        what = what.strip()
        label = m[1] if (m := re.fullmatch(r"\[(.+)\]", what)) else None
        if not self.eyes:
            return [], "cannot be made: this brain cannot look at images"
        if what not in ("", "desk") and label is None:
            return [], "is {shot} (this window), {shot [Label]} (a control of its page) or {shot desk} (the whole desktop)"
        if len(self.pictures) >= self.room:
            return [], f"cannot be made: at most {SHOTS} pictures go with a turn (image tokens)"
        self.step()
        frame, stop, got = self.frame(), threading.Event(), [(None, 0, "the picture job ended with no answer")]
        report = self._until(lambda: self._desk.seen(self._w, 0, frame["rev"])[0], self._pause) if label else None

        def make():
            try:
                got[0] = self._desk.shoot(self._w, what == "desk", label, report, self.trust, stop)
            except Exception as e:      # noqa: BLE001 - the brain is told in one sentence; the job never ends a turn
                got[0] = None, 0, f"{type(e).__name__}: {str(e).splitlines()[0][:120] if str(e) else 'no reason given'}"
        job = threading.Thread(target=make, name="tmk-shot", daemon=True)
        job.start()
        try:
            while job.is_alive():
                self._pause(0.05)      # (a cancel raises here)
        finally:
            stop.set()      # the job gives up at its next step when the turn does not wait for it any more
        png, trust, why = got[0]
        if png is None:
            return [], f"cannot be made: {why}"
        self.pictures.append((png, trust, f"{self._w.name}" + (f" {label}" if label else " desk" if what == "desk" else "")))
        self._low = min(self._low, trust)
        return [], ""

    def hold(self, token, page, epoch):
        """The press that `token` is the token of, for one call or set of the page made during it (`Desktop.call`, `Desktop.store`), and the instance lowered to this turn's trust
        first, as for a click by a brain: ValueError when no press is open for it (none, another's, over, answered, from an older face, from a page that was not told to press, or more calls
        than a press lets through). The press says where what it names goes (`p["named"]`): the use may be over by the time the call has run, and then it is still only named. Never a user's gesture."""
        with self._plock:
            p = self._press
            if (p is None or p["answer"] is not None or not self._same(token, p["token"]) or not self._same(page, p["page"]) or epoch != p["epoch"] or p["left"] <= 0
                    or time.monotonic() > p["until"]):
                raise ValueError("no press of a brain's use is open for that")
            p["left"] -= 1
        self._inst.lower(self._turn)
        self._low = min(self._low, self._inst.trust)
        return p

    def answered(self, token, page, ok, why):
        """The page says how the press went (`Desktop.pressed`): only for the one that is open, once, and only from the page it was sent to (another page open says nothing that counts)."""
        with self._plock:
            p = self._press
            if p is not None and p["answer"] is None and self._same(token, p["token"]) and self._same(page, p["page"]):
                p["answer"] = ok, why

    def measured(self, report):
        """A page's report of how it drew the face (`Desktop.drew`): the press waits for the one that is of the same page and says it follows that press. It may come before the page's answer
        (`desk_seen` goes on its own, `desk_pressed` waits its turn behind a tagged call): `after` is the token only once the page has seen the `press` message, so an early one is the right one."""
        with self._plock:
            p = self._press
            if p is not None and p["seen"] is None and self._same(report.get("page"), p["page"]) and self._same(report.get("after"), p["token"]):
                p["seen"] = report

    @staticmethod
    def _same(a, b):
        return isinstance(a, str) and isinstance(b, str) and hmac.compare_digest(a.encode(), b.encode())

    def fits(self):
        """"" when the window as the terminal drew it now needs no more room than it has, else what is wrong, in the words of the app action (`Cockpit._drawing`)."""
        if self.blind:
            return "cannot be known here: {size} told the app a size, and no terminal or page drew the window at it"
        rev = self.frame()["rev"]      # (not how it was before the click)
        report = self._until(lambda: self._desk.seen(self._w, 0, rev)[0], self._pause)
        return "; ".join(uifiles.problems(report)) if report else "cannot be known here: no terminal or page reports how the window is drawn"


class _Job(NamedTuple):
    """A job of the state writer. `save`: the state of `win`, `arg` its last one when the window is gone, else its newest when the job runs (a click that came meanwhile is never lost,
    nor written before an older one). `load`: the state of a window that opened while its files could not be read. `forget`: `arg` says which files hold a forgotten text. `erase`: `arg` is the name of an app that a new entry took: the state left by an app of that name goes."""
    kind: str
    win: object = None
    arg: object = None


class _Writer:
    """The state writer: one thread, one FIFO of jobs, for everything done to the files of an app's state. It is the only thread that waits for the runtime (a run or a build
    can have it for minutes), so a click, a tick or an open only queues a job. A job that fails is told, never the end of the thread."""

    def __init__(self, runs, note):
        self._runs, self._note, self._cv = runs, note, threading.Condition()
        self._q, self._now, self._ended = collections.deque(), None, False
        threading.Thread(target=self._loop, name="tmk-state", daemon=True).start()

    def put(self, job):
        """Queue `job`, unless the writer has ended or the same one is queued already (a queued save reads the newest state when it runs)."""
        with self._cv:
            if not self._ended and job not in self._q:
                self._q.append(job)
                self._cv.notify_all()

    def holds(self, name):
        """A job that touches the files of the app `name` is queued or running (a forget touches all)."""
        with self._cv:
            return any(j is not None and (j.win is None or j.win.name == name) for j in (*self._q, self._now))

    def waiting(self, kind):
        """A job of this kind is queued."""
        with self._cv:
            return any(j.kind == kind for j in self._q)

    def flush(self, timeout):
        """Wait for what is queued to be done: False when `timeout` seconds were not enough."""
        with self._cv:
            return self._cv.wait_for(lambda: not self._q and self._now is None, timeout)

    def stop(self):
        """No more jobs; the thread ends after the ones it has."""
        with self._cv:
            self._ended = True
            self._cv.notify_all()

    def _loop(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._q or self._ended)
                if not self._q:
                    return
                job = self._now = self._q.popleft()
            try:
                self._runs[job.kind](job)
            except Exception as e:   # noqa: BLE001 - one bad window or file must not end the writer
                self._note(f"state: {type(e).__name__}: {e}")
            with self._cv:
                self._now = None
                self._cv.notify_all()


class Desktop:
    """`cockpit`: peek, app_event, brain_service, ui_event, ui_card, ui_payload, pins, telemetry, subscribe and gate.policy; `ui`: a UILayer; `style`: a StyleLayer; `components`: a ComponentLayer.
    `runtime`: the kernel's files (details, read_file, put_files, run, absent), or None for a desktop that keeps no state: an app's state is read from /apps/NAME/state when its window opens and written
    there, the variables that changed, after every call that changed one, one file per variable (`A.VAR`) of an app (`A.NAME`). All of it is the state writer's (`_Writer`): a click, a tick, an open or a
    close only queues a job, so none waits for a run or a build that has the runtime; a window that opens while it is busy shows the app as it starts and takes its state when the writer has read it (until then it says so in its one line, refuses input and runs no clock: `loading`).
    `clock` is epoch seconds (what an app's `now` is), `monotonic` drives the ticks; `thread=False` leaves the ticking to `tick_once()`."""

    def __init__(self, cockpit, ui, style, components, sources=None, clock=time.time, monotonic=time.monotonic, thread=True, runtime=None):
        self.cockpit, self.ui, self.style, self.components, self.runtime = cockpit, ui, style, components, runtime
        self._clock, self._mono = clock, monotonic
        self._lock, self._sync_lock, self._mlock = threading.Lock(), threading.RLock(), threading.Lock()
        self._rlock, self._blk, self._bseq = threading.Lock(), threading.Lock(), 0      # the requests of the windows; the busy messages and their number
        self._wins, self._n, self._subs, self._closed, self._gen = {}, 0, [], False, 0
        self.shooter = None                                # makes a picture of this desktop, `(want, scene, stop) -> (PNG, why)` (`WebUI.start` sets it: tmk/shot.py)
        self._pics = {}                                    # window name ('' the desktop) -> (PNG, trust) of the newest picture of it (`shoot`)
        self._scenes = {}                                  # page -> the account that page gave of its desktop (`scene`), the newest last, in memory only
        self._metrics = None
        self._lane, self._lane_rates = {}, {}              # app name -> kernel tokens of the windows it had that are closed; app name -> its `runtime.Rate` (`lane_tokens`)
        self.sources = sources or Sources(clock=monotonic, facts=cockpit.facts, file=cockpit.read_text)
        self.notes = []
        self._seen = (ui.generation, style.generation, components.generation)
        self._known = {n: e.definition for n, e in ui.apps().items()}      # app -> its definition at the last sync
        self._changed = set()                                             # the apps whose definition this session changed (a fault may send them back)
        self._reopen = False                                              # a sync found a panel app with no window: `_finish` opens it
        self._panelled = False                                            # `panels` has run: a panel app that has no window then is one a bad edit closed (before it, one that was never opened: a desktop that does not open them is left so)
        self._removed = {}                                                # app -> (definition, web) it had when `remove_app` took it out (an entry that comes back as it was, web tag included, keeps its state)
        self._synced = 0.0
        self._wake, self._thread = threading.Event(), None
        self._drawn, self._draws = threading.Condition(self._lock), 0      # told when a drawing comes; how many frontends report them
        self._writer = _Writer({"save": lambda j: self._write(j.win, j.arg or j.win.inst.keep()), "load": lambda j: self._load(j.win), "reread": lambda j: self._reread(j.win), "forget": lambda j: self._remove(j.arg), "erase": lambda j: self._erase(j.arg)},
                               self._note) if runtime is not None else None      # (what each kind of job does, on the writer's thread)
        cockpit.brain_service.on_change = self._busy_changed
        if ui.apps():      # the lane opens now, not at the first click (making it starts its engine)
            applane.lane()
        if thread:
            self._thread = threading.Thread(target=self._loop, name="tmk-desktop", daemon=True)
            self._thread.start()
        for note in (ui.note, style.note, components.note):
            if note:
                self._note(note)

    # ---- messages ------------------------------------------------------------------------------------------------------------
    def subscribe(self, fn, draws=False):
        """`fn` gets every message. `draws`: this frontend reports its drawings (`drew`), so a brain's change of an app waits for them."""
        with self._lock:
            self._subs.append(fn)
            self._draws += draws
        self._wake.set()

        def unsubscribe():
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)
                    self._draws -= draws
        return unsubscribe

    def drawers(self, n):
        """`n` more (or fewer) pages that report their drawings: one while its event stream is open (the terminal says it in `subscribe`)."""
        with self._lock:
            self._draws += n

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

    def _next_gen(self):
        with self._lock:
            self._gen += 1
            return self._gen

    # ---- what a frontend asks ---------------------------------------------------------------------------------------------------
    def snapshot(self):
        """Everything a frontend draws from, as of one moment: it is built under the sync lock, where every message that carries a `gen` is made, so `gen` is
        the newest of them it says. A client ignores a `config`, `look` or `open` message whose gen is not above it (a `frame` has its `rev`)."""
        with self._sync_lock:
            todo = self._sync()
            with self._lock:
                wins, gen = list(self._wins.values()), self._gen
            out = {"gen": gen, "windows": [self._public(w) for w in wins], "config": self.ui.config, "apps": self._apps(wins), "busy": self._busy(), "level": self.cockpit.gate.lv.name}
        self._finish(todo)
        return safe(out)

    def apps(self):
        """The apps there are: installed ones and the ones that ship, with whether each is open (a list of dicts, as in `snapshot`)."""
        self.sync()
        return self.listing()

    def listing(self):
        """`apps()` as the windows and layers are now: no sync, so a fact (`/sys/apps.json`) read by a line changes nothing."""
        return safe(self._apps(self._windows()))

    def _apps(self, wins):
        entries, shipped, open_ = self.ui.apps(), A.bundled(), {w.name for w in wins if w.kind == "app" and not w.test}
        mapped = {t: k for k, t in sorted(self.ui.keys().items(), reverse=True)}      # app:NAME -> the key that opens it (the lowest when two do)
        out = []
        for n in sorted({*entries, *shipped}):
            d = entries[n].definition if n in entries else shipped[n]
            if n in A.PANELS and d.get("panel") and not (n in entries and entries[n].web):      # not an app of the launcher or the lists (web text never makes one: it stays in them)
                continue
            title = d["title"]
            out.append({"name": n, "title": n if A.is_expr(title) else title, "about": d.get("about", ""), "icon": d.get("icon", ""),
                        "key": mapped.get(f"app:{n}") if n in entries else d.get("key"),      # an installed app: the key that really opens it, else the one it suggests
                        "installed": n in entries, "open": n in open_, "by": entries[n].by if n in entries else "host", "web": n in entries and entries[n].web and not self._quiet()})
        return out

    def lane_tokens(self):
        """What each app has cost the app lane since tmk started, for the fact `engines`: its name, kernel tokens (those of its closed windows too), tokens a second over the last seconds and whether it is open. Only apps that cost something."""
        live = {}
        with self._lock:
            shut, wins = dict(self._lane), list(self._wins.values())
        for w in wins:
            if w.kind == "app" and not w.test:
                live[w.name] = live.get(w.name, 0) + w.inst.tokens
        total = {n: shut.get(n, 0) + live.get(n, 0) for n in {*shut, *live}}
        return [{"name": n, "tokens": k, "tok_s": self._lane_rates.setdefault(n, Rate()).add(k, 0)[0], "open": n in live} for n, k in sorted(total.items()) if k]

    def _quiet(self) -> bool:
        """The security level shows no trust text (`Level.quiet`, open): no `[web]` on a title, the Dock or a listing. The labels themselves are still made and kept."""
        return self.cockpit.gate.lv.quiet

    def _marked(self, trust) -> str:
        """`_mark` as the level lets it be shown."""
        return "" if self._quiet() else _mark(trust)

    def level_changed(self):
        """The security level changed: the page marks its status with it, and where quiet came or went every window says its mark again (a change of the mark alone is a message, `_draw`),
        a card too, and the apps list is sent anew."""
        self._send({"type": "level", "level": self.cockpit.gate.lv.name})
        for w in self._windows():
            if w.kind == "app":
                self._draw(w)
            elif (mark := self._marked(w.trust)) != w.mark:
                w.mark = mark
                self._send({"type": "frame", "win": w.id, "frame": self._card_frame(w), "title": w.payload["title"], "trust": mark})
        self._send({"type": "config", "gen": self._next_gen(), "config": self.ui.config, "apps": self._apps(self._windows())})

    def _public(self, w):
        frame, trust, d = self._view(w) if w.kind == "app" else (self._card_frame(w), w.trust, {})
        size = d.get("window") or {"w": 420, "h": 480}
        return {"win": w.id, "kind": w.kind, "name": w.name, "title": frame["title"], "icon": d.get("icon", ""), "w": size["w"], "h": size["h"],
                "trust": self._marked(trust), "frame": frame, **({"test": True} if w.test else {}), **({"panel": w.panel} if w.panel else {})}

    # ---- windows ----------------------------------------------------------------------------------------------------------------
    def open(self, name, install=True, focus=False, own=False):
        """The id of the window of `name` (an app; `pin:NAME`; `ui:u12` for a drawn UI), opened now or already open. An app that ships with
        tmk-os and is not installed is installed first, by "host", with its suggested key when that key is free and the user has not mapped
        it; only the user's own lines and the chrome do that (`install=False` for an app, a brain on a line the user did not type, a callback).
        The entry is read, the window made and put in the table in one step under the sync lock: a change of ui.tmk that syncs meanwhile comes
        before it (the window is made from it) or after (it is carried into the window), and two opens of one app make one window. `focus`: the user's own
        act (a typed line, or a click in a window) asks for it, so the `open` message says the window comes to the front and takes the keys (as one opened from the launcher does); a brain, a
        trigger or a callback never says it; `Cockpit._open_app` says it for a window that is open already, and the page says its desktop again after it raised one (`Desktop.front`).
        `own`: the user's own act opened it (a typed line, a click of the launcher, a key or a click in a window), so a click in a pinned UI that it opens is the user's own act too (`Cockpit.ui_card`);
        a pin that a brain, a trigger, the start or a callback opened is not."""
        if not isinstance(name, str):
            raise ValueError("open needs the name of an app")  # noqa: TRY004 - a ValueError is the sentence for the user
        effects = ()
        if not name.startswith(("pin:", "ui:")):      # the first event waits for the engine to open: not under the sync lock
            applane.lane().up.wait(applane.START_WAIT)
        with self._sync_lock:
            win = self._named(name)
            if win is not None and win.panel:      # one only, always open: nothing to raise
                return win.id
            new = win is None
            if new:
                self._room(name)
                win, effects = self._card(name, own) if name.startswith(("pin:", "ui:")) else self._app(name, install)
                with self._lock:
                    if self._closed:
                        raise ValueError("the desktop is closed")
                    self._n += 1
                    win.id = f"w{self._n}"
                    self._wins[win.id] = win
            win.touched = time.monotonic_ns()
        try:
            if new and win.kind == "app":
                self._apply(win, effects, True)      # the app's first reads, with the sync lock let go
        finally:      # the window is in the table: its `open` goes out whatever its first reads did
            if new:
                if win.kind == "app":
                    frame, trust, _ = self._view(win)
                    win.sent, win.mark = (frame["rev"], frame.get("face", {}).get("stamp", "")), self._marked(trust)       # the `open` message carries this frame
                self._wake.set()
            self._announce(win, focus)
            if new and win.kind == "app":      # (after the window is out: every variable has its file from the first moment, `cat` shows it)
                if win.loading:
                    self._writer.put(_Job("load", win))
                else:
                    self._save(win)
        return win.id

    def _give(self, w, given, trust):
        """An app's `{"open": NAME, "with": {...}}` after the open: the text goes to the variables of the opened app's state that hold text, at the trust of the app that gave it (`Instance.given`),
        and its `when` triggers look. A window that is still loading its saved state takes it after the load (the load would overwrite it). A pin is no app and takes nothing."""
        if w is None or w.kind != "app":
            return
        if w.loading:      # (a second one that comes before the load keeps the first's other variables: the newest text of each, at the lowest trust of them)
            w.given = ({**dict(w.given[0]), **dict(given)}, min(w.given[1], trust)) if w.given else (dict(given), trust)
            return
        effects, skipped = w.inst.given(dict(given), trust)
        if skipped:
            self._note(f"{w.name} has no text variable {', '.join(skipped)}: not set")
        self._after(w, effects)

    def _room(self, name, evict=True):
        """Room for a window of `name`, which is there already or is made now. At the cap the oldest card (a drawn UI or a pin: it opens again from its UI or its pin) closes
        for it, so cards can never fill the cap and keep an app, a launcher or a key from opening; an app is never closed for room. `evict=False` only asks."""
        if self._named(name) is not None:
            return
        wins = [w for w in self._windows() if not w.panel]      # (a panel app is not a window of the person's)
        if len(wins) < MAX_WINDOWS:
            return
        cards = [w for w in wins if w.kind == "card"]
        if not cards:
            raise ValueError(f"{MAX_WINDOWS} windows are open: close one first")
        if evict:
            self._close(min(cards, key=lambda w: int(w.id[1:])))

    def _named(self, name):
        """The person's window of `name`: a test window (`using`) is never it."""
        with self._lock:
            return next((w for w in self._wins.values() if w.name == name and not w.test), None)

    def _open(self, w):
        with self._lock:
            return self._wins.get(w.id) is w

    def _announce(self, w, focus=False):
        """The `open` message of a window (a new one, or an open one asked for again: the frontend raises it). Made and sent under the sync lock, with the
        next `gen`, and only while the window is in the table (a close goes out under that lock too, so an `open` never follows its own `close`)."""
        with self._sync_lock:
            if w.id in self._wins:
                self._send({"type": "open", "gen": self._next_gen(), "win": self._public(w), **({"focus": True} if focus else {})})

    def _saved(self, name):
        """{variable: (text, label)} of the app's state files, tried once and without waiting; None when the runtime is busy or the state writer has a job that touches them (a save
        not written yet, a `:forget`): the window then opens as the app starts and a `Load` takes the files after those jobs."""
        if self.runtime is None:
            return {}
        try:
            return None if self._writer.holds(name) else self._read_state(name, wait=False)
        except Held:
            return None

    def _app(self, name, install):
        entries = self.ui.apps()
        if self.entry(name, entries) is None:
            if install and name in A.bundled():
                self._install(name)
                entries = self.ui.apps()
            if name not in entries:
                raise ValueError(f"there is no app called {name} (cat /sys/apps.json lists them)" + (f"; {self.ui.note}" if self.ui.note else ""))
        self._track(entries)      # a new entry has no state: what a removed app of its name left is erased, queued before the window reads its files
        entry = self.entry(name, entries)
        inst = A.Instance(name, entry.definition, self._clock, checked=True, trust=Trust.WEB if entry.web else Trust.LOCAL)
        win = _Win("app", name, inst)
        saved = self._saved(name)
        win.loading = saved is None
        if win.loading:
            self._note(f"{name}: its saved state is read when the run or build that has the files is done")
            inst.waiting(LOADING)
        win.kept = {k: t for k, (t, _) in (saved or {}).items()}
        effects = self._resumed(inst, saved or {})
        win.due = self._mono() + (win.tick or 0) / 1000
        self._arm(win)
        return win, effects

    def _resumed(self, inst, saved, late=False, test=False):
        """What the app asks when it starts from `saved` ({variable: (text, label)}: the files of its state): the variables it declares that read as their type are
        taken (`Instance.restore`), under the lowest label of those files. `late`: a window that opened before its files could be read; it starts again only if
        there was state to take. `test`: a test window (`using`) copies a state that was started already."""
        back = self._take(inst, saved)
        if late and not back:
            return []
        epoch, data = self._readings(inst)
        if test and back:      # a copy of a state that was started already: the app is given what it binds and its size, and runs no `start` or open trigger over it
            inst.feed(data, epoch)
            effects = inst.sized(epoch)
        else:
            effects = self._started(inst, data, epoch)
        if back and inst.undrawable():      # the state the files gave cannot be drawn: the app starts anew
            inst.reset()
            epoch, data = self._readings(inst)
            effects = self._started(inst, data, epoch)
        return effects

    @staticmethod
    def _take(inst, saved, names=None):
        """`Instance.restore` of the files in `saved` (all the variables, or only `names`), under the lowest label of the files it takes."""
        files = {k: t for k, (t, _) in saved.items() if k in inst.defn.get("state", {})}
        low = min((saved[k][1] for k in (files if names is None else names) if k in saved), default=Trust.KEYBOARD)
        return inst.restore(files, low if low < Trust.LOCAL else None, names)

    @staticmethod
    def _started(inst, data, epoch):
        """What an instance asks for when it starts and its open triggers have run: a window that opens, a state that starts anew. A retry of `start` is not this."""
        return inst.start(data, epoch) + inst.sized(epoch) + inst.opened(epoch)

    def _arm(self, w):
        """The `every` triggers of the window's definition, the first of each one interval from now."""
        now = self._mono()
        w.timers = [[n, seconds, now + seconds] for n, seconds in w.inst.timers()]

    def entries(self, held=None):
        """name -> Entry of every app the desktop runs: ui.tmk's (`held`: the list a caller read already) and, for a panel app with no entry of its own, the one as it ships."""
        return {**self._shipped_panels(), **(self.ui.apps() if held is None else held)}

    def entry(self, name, held=None):
        """The Entry of the app `name` (an own entry first, else a panel app as it ships), or None."""
        return self.entries(held).get(name)

    @staticmethod
    def _shipped_panels():
        """name -> Entry of the panel apps as they ship (tmk/apps.py `PANELS`): part of the desktop, run from the shipped definition with no entry in ui.tmk (so no history row, and `:undo` never takes
        them away). An entry the person made of the same name (edited or web-shaped) is used instead."""
        return {n: Entry(d, "host", False) for n, d in A.bundled().items() if n in A.PANELS and d.get("panel")}

    def _install(self, name):
        """An app that ships, installed by "host" with its suggested key in one change (the layer maps the key only when nobody has said anything of it)."""
        defn = A.bundled()[name]
        self.ui.put_app(name, defn, "host", key=defn.get("key"))

    def _card(self, ref, own=False):
        uid, payload, trust = self.cockpit.ui_card(ref, own)
        return _Win("card", ref, uid=uid, payload=payload, trust=trust), ()

    def _card_frame(self, w):
        p = w.payload
        return {"title": p["title"], "blocks": [{**b, "id": n} for n, b in enumerate(p["blocks"])], "keys": [], "error": None, "rev": w.rev, "ui": w.uid}

    def close(self, which="all"):
        """Close a window by its id or by the name of its app; `all` closes every one. True when something closed."""
        if which == "all":
            closed = [self._close(w) for w in self._windows() if not w.panel]      # (a panel app is not closed)
            return any(closed)
        with self._lock:
            hit = self._wins.get(which) or next((w for w in self._wins.values() if w.name == which and not w.test), None)
        return hit is not None and not hit.panel and self._close(hit)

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
        for w in self._windows():      # each window queues its last state
            self._close(w)
        if self.runtime is not None:
            if not self.flush(FLUSH_WAIT):      # a run or a build still has the runtime: what is not written is told, and lost with the session
                self._note(f"the state of the apps was not all written in {FLUSH_WAIT} s: a run or a build has the files")
            self._writer.stop()
        applane.stop()
        with self._lock:
            self._subs.clear()
        self.sources.close()
        with self._mlock:
            metrics, self._metrics = self._metrics, None
        if metrics is not None:
            metrics.close()

    def flush(self, timeout=FLUSH_WAIT):
        """Wait for the state writer to do all that is queued: False when `timeout` seconds were not enough (a run or a build has the runtime)."""
        return self._writer is None or self._writer.flush(timeout)

    def _windows(self):
        with self._lock:
            return list(self._wins.values())

    def _close(self, win):
        with self._sync_lock:      # a close is one step with an `open` and a sync: the window is out of the table, its instance dead and its message sent
            with self._lock:
                gone = self._wins.pop(win.id, None)
                if gone is not None and gone.inst is not None and not gone.test:
                    self._lane[gone.name] = self._lane.get(gone.name, 0) + gone.inst.tokens      # (in the same step as the pop: the app's total never dips)
            if gone is not None:
                if gone.inst is not None:
                    self._save(gone, True)
                    gone.inst.close()
                    self._drop_requests(gone)      # what it asked a brain is not wanted any more: a brain that is running is stopped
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
            if w is None or (w.kind == "app" and isinstance(rev, int) and not isinstance(rev, bool) and rev < w.inst.since):
                return
            self._note(f"{w.name}{TEST_TITLE * w.test}: this window could not be drawn ({why})")
            todo = []
            if w.kind == "app" and not w.test and self._send_back(w.name):
                self._note(f"{w.name} went back to its previous definition")
                todo = self._sync()
            else:
                self._close(w)
        self._finish(todo)

    def drew(self, win, rev, report):
        """A frontend (the terminal, or a page through `WebUI.api_desk_drew`; for a face, `api_desk_seen`: `{cols, rows, face}`) says what it drew of frame `rev` once the window is at rest (`uifiles.layout` reads it): the newest report of each window, in memory only.
        One about a frame older than the definition shown now is ignored, as a fault is."""
        with self._drawn:
            w = self._wins.get(win)
            if w is None or w.kind != "app" or not isinstance(rev, int) or isinstance(rev, bool) or rev < w.inst.since or not isinstance(report, dict):
                return
            w.report = {**safe(report), "rev": rev}
            if (use := w.using) is not None:
                use.measured(w.report)
            if (use := w.using) is not None and use.asked is not None:
                use.got = w.report
                use.hit = w.report if (w.report.get("cols"), w.report.get("rows")) == use.asked else use.hit
            self._drawn.notify_all()

    def _bundle(self):
        """The elements of components.tmk and the settings of style.tmk that every face gets (a change of either is a new stamp)."""
        return self.components.bundle(styles.face_css(self.style.doc))

    def _view(self, w, bundle=None):
        """(frame, trust, definition) of an app window, as `Instance.shown` has them; the frame of a face carries the stamp of what the page loads (the face and the
        elements of components.tmk, the `bundle` given or the one now), so that a change of either is a new frame."""
        frame, trust, d = w.inst.shown()
        frame["title"] += TEST_TITLE * w.test
        if "face" in frame:
            frame["face"]["stamp"] = face.stamp(d["face"], (bundle or self._bundle()).digest, frame["face"]["epoch"])
        return frame, trust, d

    def face_of(self, win):
        """What a page needs to load the face of window `win`: {stamp, epoch, face, elements, state, keys} (state: the state and the data by name, as the face sees them),
        or None for a window that is gone or has none."""
        with self._lock:
            w = self._wins.get(win)
        if w is None or w.kind != "app":
            return None
        bundle = self._bundle()      # once: the stamp and the parts come from the same elements
        frame, _, d = self._view(w, bundle)
        if "face" not in frame:
            return None
        return {"stamp": frame["face"]["stamp"], "epoch": frame["face"]["epoch"], "face": d["face"], "elements": bundle.parts,
                "state": safe({**frame["face"]["data"], **frame["face"]["state"]}), "keys": frame["keys"]}

    def _face_window(self, win, press=None):
        with self._lock:
            w = self._wins.get(win)
        if w is None or w.kind != "app" or "face" not in w.defn:
            raise ValueError("that window is not open, or it is not an app with a face")
        self._ready(w, press)
        return w

    @staticmethod
    def _ready(w, press=None):
        """ValueError for a window that is still loading its saved state (a click, key, form or call now would be overwritten by the load, so none is taken: the window says so) and for a test window
        (`using`), which takes no input but a press of the brain's `use` (`press`)."""
        if w.loading:
            raise ValueError(f"{w.name} is loading its saved state: try again in a moment")
        if w.test and press is None:
            raise ValueError(f"{w.name} (test) is a brain's: it takes no input but its own")

    def _pressing(self, w, press, page, epoch):
        """The press of a brain's `use` that a call or set of the page `page` tagged with `press` belongs to (`_Using.hold`: it lowers the app to the turn's trust), None for an ordinary one
        (`press` None, a real gesture of the person: the page checked it). A tag that is not of the press open now, in this window, for this face and this page, is a ValueError, and never an
        ordinary call."""
        if press is None:
            return None
        if (use := w.using) is None:
            raise ValueError("no press of a brain's use is open for that")
        return use.hold(press, page, epoch)

    def call(self, win, name, values, epoch, press=None, page=None):
        """A face's call of one handler of its app by name (`Instance.call` checks the name against the definition, the values and the epoch the face was made
        in): as a click, the user's own hand; with a `press` token, a call made while a brain's `use` presses the face (`_Using.press`): at that turn's trust, and what it asks for is named,
        not made, as for a click by a brain, whenever it lands: the press names where, so a `use` that ended meanwhile does not turn it into a click. ValueError says why not."""
        w = self._face_window(win, press)
        held = self._pressing(w, press, page, epoch)
        effects = w.inst.call(name, values, epoch)
        if held is None:
            w.fails, w.touched = 0, time.monotonic_ns()
        else:
            held["effects"] += effects
        self._after(w, effects, hand=held is None, named=None if held is None else held["named"], own=held is None)

    def store(self, win, values, epoch, press=None, page=None):
        """A face's store of declared state (`Instance.set`): no handler runs. The rev of the frame that has it (the page waits for that frame before it tells the
        face its state again). The face saw the state through `safe`: what it sends back unchanged is put back as it was (`restored`). With a `press` token, made while a brain's `use`
        presses the face: the state is lowered to that turn's trust first (a field a brain typed into). ValueError says why not."""
        w = self._face_window(win, press)
        held = self._pressing(w, press, page, epoch)
        shown = w.inst.shown()[0]["face"]["state"]
        w.inst.set({k: restored(v, shown.get(k)) for k, v in values.items()} if isinstance(values, dict) else values, epoch)
        self._after(w, [], hand=held is None, named=None if held is None else held["named"])
        return w.inst.shown()[0]["rev"]

    def pressed(self, win, token, page, ok, why):
        """The page `page` says how the press of window `win` went (`api_desk_pressed`): the `use` that waits for it goes on. One that is not of the press open, or of another page, is ignored."""
        with self._lock:
            w = self._wins.get(win)
        if w is not None and (use := w.using) is not None:
            use.answered(token, page, ok, safe(why))

    def line_window(self, win, epoch):
        """The window `win` when a line typed in its bar may run now (`Instance.line`: the app has a `line`, a face, an entry web text did not shape, and `epoch` is the
        page's): else ValueError says why not."""
        w = self._face_window(win)
        w.inst.line(epoch, lifted=not self.cockpit.gate.lv.holds_web)
        return w

    def line(self, w, epoch, text):
        """Runs `text`, which the person typed in the bar of window `w` (`line_window` has said it may), exactly as a typed line of the main prompt: `Cockpit.submit`, the same
        gate, KEYBOARD trust, actions and brain questions, the busy rules (`Busy` says so), recorded once; every event of the turn says `via` the app, and the turn belongs to the window:
        the line, each round's words, each action's result, each error and a status that says why nothing ran are appended, as they come, to the app's `into` variable
        (`Instance.line_out`), and the main terminal's frontends print none of them (`Cockpit.in_window`; a question and a held list stay there, the bar shows none). The page asks nothing
        but this: a face never causes one (it cannot call a route), and `ask` is 0, so the line decides no question. Each piece lowers the window's trust by what the turn had run and been shown when it was said, and by its own (a brain's words are no
        more than MODEL: the event's `turn_low`), and the turn's (`done["low"]`) is added at its end, each in one step with the epoch check: an app replaced or reset meanwhile gets nothing (the cockpit's event
        log still has it). This thread takes the turn lock as a frontend's does, waiting for it (no lock of this module is held)."""
        me, mine, early, lows, cause = threading.get_ident(), [], [], [], []

        def put(text, low):      # a piece of the turn, in the window as it comes (the Terminal does not print it)
            lows.append(low)
            if w.inst.line_out(text + "\n", epoch, low):
                w.touched = time.monotonic_ns()
                self._after(w, [], hand=True)

        def begin(text):      # the line first, then what was said before it began
            for piece in [(f"$ {text}", Trust.KEYBOARD), *early]:
                put(*piece)
            early.clear()

        def hear(ev):
            if threading.get_ident() != me:      # a thread of another source speaks for the parked turn's number while it waits for a brain: its events are not this line's
                return
            if ev["type"] == "input" and ev.get("via") == w.name and not mine:
                mine.append(ev["turn"])
                begin(ev["text"])
            elif ev["type"] == "status" and not mine:      # said before the line began (it decided a question that is not shown here)
                early.append((str(ev["text"]), Trust.KEYBOARD))
            elif mine and ev["turn"] == mine[0] and ev.get("via") == w.name:      # (a note that says no `via` is the Terminal's: the list that was held there)
                low = Trust(ev.get("turn_low", Trust.KEYBOARD))      # what the turn has run and been shown so far, and this piece: the window is lowered in the step that brings the text
                if ev["type"] in ("output", "error", "status") and not ev.get("q") and not ev.get("working"):      # a refusal or a cancel is a status: the person asked, so they are told
                    put(str(ev["text"]), min(low, ev.get("low", Trust.KEYBOARD)))      # an output says whose choice it shows
                    if ev["type"] != "output":
                        cause[:] = [str(ev["text"])]
                elif ev["type"] == "say":
                    put(f"{ev.get('brain') or 'brain'}: {ev['text']}", min(low, Trust.MODEL))
                elif ev["type"] == "ask" and ev.get("q"):      # `ask q=0` closes a question: nothing to tell
                    put("(a question waits in the Terminal)", Trust.KEYBOARD)
        unsubscribe = self.cockpit.subscribe(hear)
        try:
            done = self.cockpit.submit(text, (), 0, via=w.name)
        finally:
            unsubscribe()
        if not mine:
            begin(text)
        if done is not None and done.get("ok") is False and not done.get("cancelled"):      # the Terminal does not tell it (`Cockpit.for_terminal`): the turn is the window's
            put("the turn did not finish cleanly" + (f": {cause[0][:200].rstrip('. ')}" if cause else "") + ".", Trust.KEYBOARD)
        w.inst.line_out("", epoch, min([Trust.KEYBOARD if done is None else Trust(done["low"]), *map(Trust, lows)]))      # no text: the trust the whole turn earned
        w.touched = time.monotonic_ns()
        self._after(w, [], hand=True)

    def frame_of(self, win):
        """The frame the open app window `win` shows now, or None."""
        with self._lock:
            w = self._wins.get(win)
        return w.inst.shown()[0] if w and w.kind == "app" else None

    def touch(self, win):
        """A frontend says the user raised or focused window `win` (not a resize, and not a window that tmk opened or raised by itself): it is the one used last."""
        with self._lock:
            if w := self._wins.get(win):
                w.touched = time.monotonic_ns()

    def scene(self, body):
        """A page says how its desktop looks (`WebUI.api_desk_scene`, checked there): windows from the bottom up, the focus, the page's size, the Dock and its errors. It is kept for that
        page (at most SCENE_PAGES, the one that spoke longest ago goes first) and every string of it is defanged: it is data for `uifiles.desktop`, never a line, a call or state."""
        page = body["page"]
        with self._lock:
            self._scenes.pop(page, None)
            self._scenes[page] = {**safe({k: v for k, v in body.items() if k != "page"}), "page": page, "at": time.monotonic()}
            while len(self._scenes) > SCENE_PAGES:
                del self._scenes[next(iter(self._scenes))]
            self._drawn.notify_all()

    def front(self, name, since, wait=2.0):
        """What came of raising the open window of `name` (an `open` with `focus`, made at `since`, a `time.monotonic()`), as a sentence that goes after "app NAME opened": the page says
        its desktop again when it raised one (the bridge forces it), and this waits up to `wait` seconds (real time) for that account, then reads where the window stands in it. Said
        as it is: in front, or still covered or minimized, or that no page told (none is open, or it did not answer), so a brain never claims what the page did not do."""
        def newest():
            return next(reversed(self._scenes.values()), None)
        with self._drawn:
            if newest() is None:
                return "; no page of the desktop has reported, so it is not known whether the window came to the front"
            self._drawn.wait_for(lambda: newest()["at"] > since, wait)
        view = self.scene_view(titles=False)
        win = self._named(name)
        if view is None or win is None or win.panel:
            return ""
        if view["at"] <= since:
            return f"; the page was asked to raise {name} but has not said how its desktop looks since: cat /sys/ui/desktop shows the last it said"
        where = uifiles.standing(view, win.id)
        if where is None:
            return f"; the page was asked to raise {name} but its desktop does not list the window"
        return f"; {name} is in front" if where == "in front" else f"; the page was asked to raise {name} but it is {where}"

    def shoot(self, w, whole, label, report, trust, stop=None):
        """(PNG, trust, why) of the window `w` (a control of its face when `label` is a word of it, in the face's last measure `report`), or of the whole desktop (`whole`), made by `self.shooter`
        (`WebUI`: a copy of the page that only reads, tmk/shot.py) at the size and with the windows of the page that spoke last; it ends when `stop` (an Event) is set. The trust is the lowest of
        what is in the picture: the window's (`trust`), or of every window and what the page said of its desktop. None for the PNG and why when there is nothing to shoot with or the control is not
        there. The newest picture of a window, and of the desktop, is kept for `picture` (the file shot.png): a control's is only part of a window."""
        if self.shooter is None:
            return None, 0, "no page serves this desktop, and the picture is made in a copy of the page"
        scene = self.scene_view(titles=False)
        with self._lock:
            wins = list(self._wins.values())
        gone = {x["id"] for x in (scene or {"wins": []})["wins"] if x["min"]}
        want = {"wins": [f"tmk-{x.id}" for x in wins if f"tmk-{x.id}" not in gone and not x.panel], "of": None if whole else f"tmk-{w.id}"}
        if label is not None:
            face_report = (report or {}).get("face") or {"controls": []}
            found, why = uifiles.face_control(face_report, "button", label, False)
            if found is None and "has no button" in why:      # (a field has its label too; when it is neither, the sentence is about the button)
                found = uifiles.face_control(face_report, "field", label, False)[0] or found
            if found is None:
                return None, 0, why
            want["at"] = [found[1][k] for k in ("x", "y", "w", "h")]
        if whole:
            trust = min([trust, uifiles.desktop_trust(scene)[0], *(x.inst.trust if x.kind == "app" else x.trust for x in wins)])
        png, why = self.shooter(want, scene, stop)
        if png is not None and label is None:
            self._pics["" if whole else w.name] = png, trust
        return png, trust, why

    def picture(self, name):
        """(PNG, trust) of the newest picture of the window `name` (the desktop's for ''), or None."""
        return self._pics.get(name)

    def pictures(self):
        """The names of the windows that have a picture ('' the desktop's), closed ones included."""
        return list(self._pics)

    def scene_view(self, titles=True):
        """What a brain reads of the desktop as a whole (`uifiles.desktop`): the account of the page that spoke last, how many pages have one, seconds since it was given, and what
        the server knows of each of its windows (`known`: window id -> name, kind, title and trust, as `Instance.shown` has them, the trust with the title). None when no page said.
        With `titles` off the titles are '' and no frame is drawn: all that `uifiles.desktop_trust` needs."""
        with self._lock:
            if not self._scenes:
                return None
            got = next(reversed(self._scenes.values()))
            wins, pages = list(self._wins.values()), len(self._scenes)
        known = {}
        for w in wins:
            if titles:
                frame, trust, _ = w.inst.shown() if w.kind == "app" else (self._card_frame(w), w.trust, None)
                title = defang(str(frame["title"]) + TEST_TITLE * w.test)
            else:
                trust, title = w.inst.trust if w.kind == "app" else w.trust, ""
            known[w.id] = {"name": w.name, "kind": w.kind, "title": title, "trust": trust}
        return {**got, "pages": pages, "age": time.monotonic() - got["at"], "known": known, "quiet": self._quiet()}

    def last_used(self):
        """The name of the open app window that was opened, raised or clicked last, or ''."""
        with self._lock:
            return max((w for w in self._wins.values() if w.kind == "app" and not w.test and not w.panel), key=lambda w: w.touched, default=_Win("app", "")).name

    def names(self):
        """The names of the apps that have a window open."""
        with self._lock:
            return frozenset(w.name for w in self._wins.values() if w.kind == "app" and not w.test and not w.panel)

    def is_panel(self, name) -> bool:
        """The open window of the app `name` is a panel (the Dock, the top bar): drawn at the desktop's edge by the page, in no window of its own."""
        return any(x.kind == "app" and x.name == name and x.panel for x in self._wins.values())

    def seen(self, which, wait=0.0, rev=0):
        """(how the open window `which` was drawn, its frame, its trust), each None when there is none. `which` is the name of an app (the person's window) or a window (`_Win`: a test one too). Waits up to
        `wait` seconds for the drawing of its current definition, or of frame `rev` or newer, when a frontend reports them (real time: the desktop's own clock may be a fake one)."""
        def win():
            if isinstance(which, _Win):
                return which if self._wins.get(which.id) is which else None
            return next((x for x in self._wins.values() if x.kind == "app" and x.name == which and not x.test), None)

        def drawn(w):
            r = w.using.hit if w.using is not None and w.using.asked else w.report
            return r if r and r["rev"] >= max(w.inst.since, rev) else None
        with self._drawn:
            self._drawn.wait_for(lambda: (w := win()) is None or drawn(w), wait * bool(self._draws))
            w = win()
            report = w and drawn(w)
            shown = w and w.inst.shown()      # (with the report, at once: a trust lowered since cannot go with a report that was made before it)
        if w is None:
            return None, None, None
        frame, trust, _ = shown
        return report, frame, trust

    @contextlib.contextmanager
    def using(self, name, trust, pause):
        """A test window of the app `name` for a brain's `use` (`_Using`): a second instance of it, with a copy of the state of the person's window (of its saved files when that is closed or still loading),
        drawn by the pages like any window and titled "NAME (test)". Until the block ends all it asks beyond a quiet read is named, not made; nothing of it is saved, the person's window is not touched and takes
        its input as ever, and the window closes at the end whatever came of the use. ValueError says why there is none (no such app, one made already, no room, files that cannot be read now)."""
        end = time.monotonic() + DRAW_WAIT
        while ((x := self._named(name)) is None or x.loading) and self._saved(name) is None and time.monotonic() < end:      # (the files are held by the state writer, a run or a build: a moment outside the sync lock, which a load of the person's window needs to finish)
            pause(0.05)
        with self._sync_lock:
            if (entry := self.ui.apps().get(name)) is None:
                raise ValueError(f"there is no installed app called {name}")
            with self._lock:
                if any(x.test and x.name == name for x in self._wins.values()):
                    raise ValueError(f"{name} is being tested already")
                if sum(1 for x in self._wins.values() if not x.panel) >= MAX_WINDOWS:
                    raise ValueError(f"{MAX_WINDOWS} windows are open: close one first")
                live = next((x for x in self._wins.values() if x.name == name and not x.test and not x.loading), None)
            if live is not None:
                files, low = live.inst.keep()
                saved = {k: (t, low) for k, t in files.items()}
            elif (saved := self._saved(name)) is None:
                raise ValueError(f"the saved state of {name} cannot be read now (a run or a build has the files): try again in a moment")
            w = _Win("app", name, A.Instance(name, entry.definition, self._clock, checked=True, trust=Trust.WEB if entry.web else Trust.LOCAL))
            w.test = True
            w.using = use = _Using(self, w, trust, pause)
            effects = self._resumed(w.inst, saved, test=True)
            w.due = self._mono() + (w.tick or 0) / 1000
            self._arm(w)
            with self._lock:
                if self._closed:
                    raise ValueError("the desktop is closed")
                self._n += 1
                w.id = f"w{self._n}"
                self._wins[w.id] = w
        try:
            self._apply(w, effects, True, named=use.named)      # the app's first reads, with the sync lock let go
            frame, low, _ = self._view(w)
            w.sent, w.mark = (frame["rev"], frame.get("face", {}).get("stamp", "")), self._marked(low)
            self._wake.set()
            self._announce(w)
            frame.get("face") and use._until(lambda: self.seen(w)[0], pause)      # (its page measures a face a moment after it opens: the brain's first read is that, not an empty face)
            yield use
        finally:
            self._close(w)

    def _send_back(self, name):
        """The layer takes an app back to its previous definition, once for each change of it made in this session (the definition it goes back to is
        not a change). False when it did not: there is none, it was sent back already, or the layer could not be written; the caller closes the window.
        Runs under the sync lock."""
        if name not in self._changed:
            return False
        try:
            went = self.ui.revert(name)
        except Exception:   # noqa: BLE001 - a revert that cannot be done (a full disk, a definition this build refuses) closes the window, never fails a sync
            went = False
        if went:
            self._changed.discard(name)
            if back := self.ui.apps().get(name):
                self._known[name] = back.definition
        return went

    # ---- events ------------------------------------------------------------------------------------------------------------------
    def event(self, win, rev, block=None, item=None, key=None, values=None, act="click"):
        """A click, a row, a form or a key in a window. A client names a block and an item or row index, or a key: the callback comes from the
        frame it saw (`rev`) and the values from our own copy of it. `act`: what was done (apps.py `Instance.event`: "click", "open" for a table row, "toggle" for a tree item). Ignored when the window is gone."""
        with self._lock:
            w = self._wins.get(win)
        if w is None:
            return
        if w.kind == "card":
            return self._turns(w, [functools.partial(self.cockpit.ui_event, w.uid, block, item, values)])
        self._ready(w)
        w.fails = 0      # the user's own hand: a retry loop that was stopped may ask again
        w.touched = time.monotonic_ns()
        self.cockpit._last_act = time.monotonic()      # (the fact `telemetry`: `idle`)
        self._after(w, w.inst.event(rev, block=block, item=item, key=key, values=values, act=act), hand=True, own=True)

    def resize(self, win, cols, rows, temp=False):
        """The room of a window's body in characters (columns, text rows), from the frontend that draws it: the one place both frontends report to. Only the newest
        size counts: while a call applies one (the handler `resized` runs, and what it asks for), a size that comes is kept in place of the one waiting, and the
        call that applies takes it when it is done. `temp`: the room is one that a brain's `use` asked for, so it counts only while that works (a late one is nobody's size). An app with no `resized`, a card, a window that is gone and a size that is not a size are ignored."""
        with self._lock:
            w = self._wins.get(win)
            if w is None or w.kind != "app" or temp and w.using is None:
                return
            w.want = (cols, rows)
            if w.sizing:
                return
            w.sizing = True
        try:
            while True:
                with self._lock:
                    size, w.want = w.want, None
                    if size is None:
                        w.sizing = False
                        return
                use = w.using
                self._after(w, w.inst.resized(*size), hand=use is None)      # (a test window's own: what the handler asks is named)
                if use and use.asked == size:
                    use.heard = True
        except BaseException:
            with self._lock:
                w.sizing, w.want = False, None
            raise

    def _apply(self, w, effects, first=False, budget=None, named=None, own=False):
        """What an app asked for, in order. Reads run at once and their text goes back to the app; `run` and `ask` are visible turns. An effect made
        before the app was replaced, forgotten or closed is dropped: it asked of a state that is gone. `first`: these are the reads of a `start`, which
        an app with no clock has no other chance to make: one that was dropped is made up for (`_later`). `budget`: what is left for the quiet reads
        of this call, shared with the calls their answers lead to: [reads (READS_MAX)]. `named` (a list: a brain's `use`, `_Using`): what is not a
        quiet read is put in it and not made; the steps behind a visible line (`Effect.then`) are then taken at once, for a line that is not run has nothing to wait for. `own`: the effects are the user's own click, key or
        form in this window (`event`, `call`), not a clock's or an answer's: their turns are the user's own act (`Cockpit.app_event`). The steps behind a visible `run` wait for it (`_line`)."""
        visible, budget, queue = [], budget or [READS_MAX], list(effects)      # eight reads are not eight events
        while queue:
            fx = queue.pop(0)
            if not w.inst.live(fx.epoch):
                if first and fx.kind == "read":
                    self._later(w, fx)
                break
            if fx.kind == "read":
                self._read(w, fx, first, budget, named)
            elif named is not None:
                named.append(fx if fx.then is None else replace(fx, then=None))      # (a line's steps are taken here, once: whoever reads `named` does not take them again)
                if fx.then is not None:
                    queue[:0] = w.inst.resume(fx.then, fx.epoch)
            elif fx.kind in ("request", "fetch"):      # at once: it waits for no turn of the same click, and a close after it ends it with the window
                self._request(w, fx)
            elif fx.kind == "open":
                try:
                    self.open(fx.text, install=False, own=own)      # (an app's own click opens a pin that is the user's too)
                    if fx.given:
                        self._give(self._named(fx.text), fx.given, fx.trust)
                except ValueError as e:
                    self._note(f"{w.name}: {e}")
            elif fx.kind == "close":      # what the app asked before is still its own: the last turn's guard closes the window once it passes
                return self._visible(w, visible, close=True, own=own, budget=budget) if visible else self._close(w)
            else:
                visible.append(fx)
        if visible:
            self._visible(w, visible, own=own, budget=budget)

    def _read(self, w, fx, first, budget, named=None):
        """A quiet line at the trust of the effect. The answer goes back with the epoch it was asked for, and with its trust, in one step: what the
        line read lowers the app and puts its text in the state, or neither happens (the app was replaced or forgotten while the kernel read)."""
        inst = w.inst
        if budget[0] <= 0:      # an answer may ask for reads whose answers ask for more: the number is bounded, so neither a chain nor a tree goes on
            return inst.refuse(f"one event made {READS_MAX} quiet reads, each answer asking for more: the rest were not made", fx.epoch)
        budget[0] -= 1
        try:
            q = self.cockpit.peek(fx.text, fx.trust, functools.partial(inst.live, fx.epoch))
        except Exception as e:   # noqa: BLE001 - peek has its own answers; whatever else it raises must not end the window's first call, nor the tick
            return inst.refuse(f"the quiet read failed ({type(e).__name__})", fx.epoch)
        if q.problem:
            inst.refuse(q.problem, fx.epoch, q.trust)
        elif q.text is not None:
            w.tries = RETRIES
            self._apply(w, inst.result(fx.into, q.text, fx.epoch, q.trust), budget=budget, named=named)
        elif first:
            self._later(w, fx, q.busy)       # skipped: a turn is on, or the app was replaced or forgotten while it waited

    def _later(self, w, fx, busy=False):
        """The first read of an app with no clock was dropped (a turn was on, a reload or `:forget` came): the tick thread makes up for it, quietly, a few
        times each later than the last, once nothing has started the app since: the read itself while its epoch is live, else `start` again. A turn that is
        on spends no try (it ends by itself). An app with a clock reads again at its next tick."""
        with self._lock:
            if w.tick or w.redo is not None or w.tries <= 0 or w.inst.started > fx.epoch or w.id not in self._wins:
                return
            if not busy:
                w.tries -= 1
            w.redo, w.due = fx, self._mono() + RETRY * 2 ** max(0, RETRIES - 1 - w.tries)
        self._wake.set()

    def _visible(self, w, effects, close=False, own=False, budget=None):
        """The turns of an app's effects, in order, at the trust each had when it was made. Each starts only while its app is as it was: a turn that
        replaced the app (a brain's answer) ends the ones after it. With `close`, the window closes where the last turn's guard passes (under the
        turn lock), not before: a close grows the epoch, which is what the guards ask. `budget`: what the click has left for quiet reads (`_apply`)."""
        guards = [functools.partial(w.inst.live, fx.epoch) for fx in effects]
        if close:
            last = guards[-1]
            guards[-1] = lambda: last() and (self._close(w) or True)
        lines = [fx for fx in effects if fx.then is not None]
        with self._rlock:
            w.lines += lines
        self._turns(w, [functools.partial(self._line, w, fx, g, own, effects[i + 1:], budget) for i, (fx, g) in enumerate(zip(effects, guards, strict=True))], own=own, lines=lines)

    def _line(self, w, fx, guard, own, later=(), budget=None):
        """One visible turn of an app, then what its handler wrote behind a `run` (`Effect.then`), like a shell's `&&`: those steps (sets, quiet reads, more lines) run once the
        line has run, on the state as it is then, with the click's budget of reads. A line that failed, was refused or found the cockpit busy gives the rest up, and its `failed` handler hears why
        (else the window shows it); a line that was held for `:approve` does too, and its steps run once it is approved (`approved`). Its own reason: the errors its turn said, not what
        the turn said before it. A change of the app that keeps its state meanwhile ends the line (`_ended`). The turn is the cockpit's own (`app_event`); this runs on the thread of `_turns`,
        after the cockpit has let go of its turn lock. `later`: the effects of the same click after this one."""
        me, said, shown = threading.get_ident(), [], []

        def hear(ev):
            if threading.get_ident() == me and ev["type"] in ("error", "output") and ev.get("text"):
                (said if ev["type"] == "error" else shown).append(str(ev["text"]))
        unsubscribe = self.cockpit.subscribe(hear) if fx.kind == "run" else (lambda: None)
        try:
            done = self.cockpit.app_event(fx.kind, fx.text, fx.trust, w.name, guard, own)
        except Exception as e:      # busy, or anything else: this line and the ones after it in the click never ran (`_turns` says so in the window)
            for lost in (fx, *later):
                if lost.then is not None and lost.failed and self._claim(w, lost):
                    self._after(w, w.inst.refused(lost, f"busy: {e}" if isinstance(e, Busy) else f"{type(e).__name__}: {e}", lost.trust), hand=True, budget=budget)
            raise
        finally:
            unsubscribe()
        if fx.then is None or not self._claim(w, fx) or done is None:      # no steps behind it; or an app change told it already; replaced or closed meanwhile
            return done
        if done["cancelled"]:      # the user cancelled: the rest is one click with it and does not run; a `failed` handler hears it (an app that said "deleting…" says so no more), else nothing is shown
            if fx.failed:
                self._after(w, w.inst.refused(fx, "cancelled", fx.trust), hand=True, budget=budget)
            return done
        if done["ok"] and not done["held"] and not done["exit"]:      # only a line that gave 0 lets the steps behind it run (the kernel's `&&`)
            effects = w.inst.resume(fx.then, fx.epoch)
        else:
            mine = not (self.cockpit._held and not any(a.kind == "run" and a.args["cmd"].strip() == fx.text.strip() for a, *_ in self.cockpit._held))      # (else the line ran and only its request lines wait: nothing ties an approval to its steps)
            if done["held"] and mine:
                with self._rlock:
                    w.held = [(fx, self.cockpit._held)]      # the cockpit holds one list: the newest held line is the one `:approve` can run, and only an approval of that very list
            last = next((ln.strip()[:200] for ln in reversed("\n".join(shown).splitlines()) if ln.strip()), "")   # the kernel prints its error last
            effects = w.inst.refused(fx, ("held: it needs :approve" if mine else "its requests wait for :approve, and the steps behind the line do not run after it") if done["held"] else " ".join(said) or (last or f"the line gave exit status {done['exit']}" if done["exit"] else "the line did not run"), Trust(done["low"]))
        self._after(w, effects, hand=True, budget=budget)
        return done

    def _claim(self, w, fx):
        """True once for a line that `_visible` made: it was not told yet that its app changed (`_drop_lines`)."""
        with self._rlock:
            n = next((i for i, x in enumerate(w.lines) if x is fx), None)
            if n is not None:
                del w.lines[n]
            return n is not None

    def _drop_lines(self, w):
        """The lines of the window that wait for their steps, the app is changed: those with a `failed` handler, for `_ended` (the others hear nothing, as before)."""
        with self._rlock:
            gone, w.lines = w.lines, []
        return [fx for fx in gone if fx.failed]

    def approved(self, held, cmds):
        """`:approve` ran the lines `cmds` (cockpit `_m_approve`): the steps behind a visible line of an app that the cockpit held for it run now, once, on a thread of their own (the turn that
        approved holds the lock a quiet read would try). `held`: the list the cockpit held and approved; a line held in an older list (dropped since) is not run by it."""
        threading.Thread(target=self._approved, args=(held, list(cmds)), name="tmk-desktop-approved", daemon=True).start()

    def _approved(self, held, cmds):
        todo = []
        for w in self._windows():
            if w.kind == "app":
                with self._rlock:
                    mine = [fx for fx, of in w.held if of is held and fx.text.strip() in cmds]
                    w.held = [(fx, of) for fx, of in w.held if of is not held and of is self.cockpit._held]      # what this approval ran goes, so does a line of a list the cockpit dropped
                todo += [(w, fx) for fx in mine]
        if todo and self.cockpit.idle():
            for w, fx in todo:
                self._after(w, w.inst.resume(fx.then, fx.epoch), hand=True)

    # ---- requests: the brain as a service (tmk/brainservice.py) ------------------------------------------------------------------------
    def _request(self, w, fx):
        """A request of the window to the brain service. A newer one with the same `into` replaces the one still out (a late "Paris" must not cover "Rome"; a
        request with `reply` alone replaces nothing) and an unattended one equal to one still out is not made again. What is out for an epoch that is gone
        is dropped here too. The answer comes back to `_delivered` on a worker thread."""
        inst, rec = w.inst, _Out(fx)
        with self._rlock:
            if self._named(w.name) is not w or not inst.live(fx.epoch):      # closed, replaced or forgotten since the effect was made: it must not replace a newer request
                return
            live = [o for o in w.out if inst.live(o.fx.epoch)]
            if not fx.attended and any(o.fx == fx for o in live):
                return
            dropped = [o for o in w.out if o not in live or (fx.into and o.fx.into == fx.into)]
            full = fx.kind == "fetch" and sum(o.fx.kind == "fetch" and o not in dropped for o in w.out) >= FETCHES_MAX      # (one that replaces another is not one more)
            if not full:
                for o in dropped:
                    o.state = "gone"
                w.out = [o for o in w.out if o not in dropped] + [rec]
                tickets = [o.ticket for o in dropped if o.ticket is not None]
        if full:      # (no `failed`: its handler could fetch again, and be refused again, in this stack)
            return self._after(w, inst.refused(replace(fx, failed=None), f"at most {FETCHES_MAX} fetches of a window are out at once", fx.trust), hand=True)
        for t in tickets:
            t.cancel()
        ticket = self.cockpit.brain_service.submit(Request(w.name, fx.text, fx.attach, inst.hosts(), fx.trust, fx.attended, functools.partial(inst.live, fx.epoch), fx.kind == "fetch", fx.role),
                                                   functools.partial(self._delivered, w, rec))
        with self._rlock:      # replaced, stopped or closed while it was being submitted: its ticket was not there to cancel
            rec.ticket, gone = ticket, rec.state != "out"
        if gone:
            ticket.cancel()

    def _delivered(self, w, rec, reply):
        """`done` of a request: a worker thread of the service. The claim and the instance's part of it are one step, so a reply that was replaced, stopped or
        dropped with its window is never stored. What a failure's handler asks for again is counted (FAILS_MAX) and not forgiven by another failure that asks for nothing: a retry loop
        shows the error instead."""
        inst, fx = w.inst, rec.fx
        with self._rlock:
            if rec.state != "out":
                return
            rec.state = "done"
            w.out.remove(rec)
            if reply.text is not None:
                w.fails, effects = 0, inst.reply(fx, reply.text, reply.trust)      # an answer (or the user's hand, `event`) is the only thing that starts the count again
            elif w.fails >= FAILS_MAX:
                effects = inst.refused(replace(fx, failed=None), reply.problem, reply.trust)
            else:
                effects = inst.refused(fx, reply.problem, reply.trust)
                w.fails += any(e.kind in ("request", "read", "fetch") for e in effects)      # a read's `ready` may ask again
        self._after(w, effects, hand=True)      # (the user's own chain, whatever a brain is testing)

    def _drop_requests(self, w):
        """The window's requests are not wanted any more (it closed, its definition was replaced, `:forget`): nothing is delivered. Their effects, for
        `_ended`."""
        with self._rlock:
            gone, w.out = w.out, []
            for o in gone:
                o.state = "gone"
            tickets = [o.ticket for o in gone if o.ticket is not None]
        for t in tickets:
            t.cancel()
        return [o.fx for o in gone]

    def _ended(self, w, fxs, why, drawn=None):
        """The effects of telling the app, as it is now, that requests it had out were ended while its state stayed (`:forget` of other text, a reload that kept
        it): else a window that shows "loading" would show it for ever. The `failed` handler of each runs when the definition still has it (else the window
        shows `why`); not when a value it was made with holds a forgotten text (`drawn`), which must not come back into the state."""
        inst, effects = w.inst, []
        for fx in fxs:
            held = drawn is not None and fx.failed is not None and drawn(list(fx.failed[1]))
            effects += inst.refused(replace(fx, epoch=inst.epoch, failed=None if held else fx.failed), why, fx.trust)
        return effects

    def stopped(self, app=None):
        """`:requests stop [APP]` (the service has cancelled them): every request the user stopped gets the failure "stopped by the user", on a thread of its own
        (the turn that typed the line holds the lock a handler's quiet read would try). A window that closed, a state that was forgotten and a request that was replaced
        have nothing of it left here and hear nothing."""
        threading.Thread(target=self._stopped, args=(app,), name="tmk-desktop-stop", daemon=True).start()

    def _stopped(self, app):
        for w in self._windows():
            if w.kind != "app" or app not in (None, w.name):
                continue
            with self._rlock:
                recs, w.out = w.out, []
                for o in recs:
                    o.state = "stopped"
                effects = [e for o in recs for e in w.inst.refused(o.fx, STOPPED, o.fx.trust) if e.kind not in ("request", "read", "fetch")]      # what the user stopped is not asked again, nor by way of a read's `ready`
            for o in recs:
                if o.ticket is not None:
                    o.ticket.cancel()
            self._after(w, effects, hand=True)

    def reopen(self, name):
        """The open triggers of an app's window once more, on a thread of their own: the user has just answered the question about the hosts the app asked for,
        and the first run could not fetch from them."""
        w = self._named(name)
        if w is not None and w.kind == "app":
            threading.Thread(target=self._reopened, args=(w,), name=f"tmk-desktop-open-{w.id}", daemon=True).start()

    def _reopened(self, w):
        gone = self._drop_requests(w)      # the first one is out still, and without the host: its twin would be dropped as a duplicate
        told = self._ended(w, [fx for fx in gone if fx.attended], "ended: the hosts of the app were allowed, so ask again")
        self._after(w, told + w.inst.opened())

    def _busy(self):
        """{"seq", "apps": app -> requests out} now, for a snapshot: the one a `busy` message of a later `seq` replaces."""
        with self._blk:
            return {"seq": self._bseq, "apps": dict(self.cockpit.brain_service.active())}

    def _busy_changed(self):
        """The service's `on_change`: who has requests out. Numbered under the lock and sent after it: a page keeps the newest `seq`, so a message that arrives late says nothing."""
        with self._blk:
            self._bseq += 1
            msg = {"type": "busy", "seq": self._bseq, "apps": dict(self.cockpit.brain_service.active())}
        self._send(msg)

    def _turns(self, w, steps, own=False, lines=()):
        """`steps` in order on a thread of their own: a cockpit that is busy says so (in the window too for the user's `own` click: its face may already
        show the new choice; a clock's step leaves no error there) and nothing is queued. A cancel stops the steps after it too: they are one click. `lines`: the visible lines among
        them that `_visible` registered (`_line` claims each): what no step claimed (the click ended before it) is let go."""
        def go():
            try:
                self._go(w, steps, own)
            finally:
                with self._rlock:
                    w.lines = [x for x in w.lines if not any(x is mine for mine in lines)]
        threading.Thread(target=go, name=f"tmk-desktop-{w.id}", daemon=True).start()

    def _go(self, w, steps, own):
        for step in steps:
            try:
                done = step()
                if done and done["cancelled"]:
                    return None
            except Busy as e:
                if own and w.inst is not None:      # the window the click was made in says so too (a card has no instance)
                    w.inst.refuse(f"busy: {e}")
                    self._draw(w)
                return self._note(f"busy: {e}")
            except (UIError, ValueError) as e:
                return self._note(f"{w.name}: {e}")
            except Exception as e:   # noqa: BLE001 - a thread must say what failed, not die silently
                return self._note(f"{w.name}: {type(e).__name__}: {e}")

    def _after(self, w, effects, first=False, hand=False, named=None, own=False, budget=None):
        """What an app asked for after a call of its own (an event, a tick, a reload that started it anew, a reset), then its new frame. One window's
        failure is a note, never the end of the others' ticks. While a brain's `use` works the window, what comes of its clock and its answers is named (`using`);
        the user's own `hand` is made. `named`: the list a brain's press named for these effects (`_Using.hold`), which holds whether or not the `use` is still there.
        `own`: these effects are the user's own click, key or form (never a chain, a clock or an answer): what they ask of a brain is the user's own act (`Cockpit.app_event`).
        `hand` and `own` differ on purpose: `hand` says the effects are made whatever a brain's `use` is testing (the user's own chain too: a reply, a stop, a `line`), and decides nothing about
        authority; `own` is authority, given only to the click, key or form itself, so a reply, a clock tick or a chain that follows one can never arm an own turn."""
        try:
            self._apply(w, effects, first, budget=budget, named=named if named is not None else None if hand or w.using is None else w.using.named, own=own)
        except Exception as e:   # noqa: BLE001 - one window must not stop the clock of the others
            self._note(f"{w.name}: {type(e).__name__}: {e}")
        self._draw(w)
        self._save(w)

    def _finish(self, todo):
        """The reads a sync asked for, with the sync lock let go."""
        for w, effects in todo:
            self._after(w, effects, True)
        if self._reopen:
            self._reopen = False
            self.panels()

    def _read_state(self, name, wait=True):
        """{variable: (text, label)} of the files of /apps/NAME/state: only a variable's name (`A.VAR`) of an app's (`A.NAME`) counts, and a file that is not text of at most
        STATE_MAX bytes, a folder the policy hides or one that is not there is no state. `Held` (with `wait` False) when a run or a build has the runtime."""
        where, labels, got = f"/apps/{name}/state", self.cockpit.gate.labels, {}
        if not A.NAME.fullmatch(name):
            return got
        try:
            for var in [e["name"] for e in self.runtime.details(where, wait=wait) if e["type"] == "file" and A.VAR.fullmatch(e["name"])]:
                with contextlib.suppress(OSError, ValueError):      # (a file over the limit, or text that is not UTF-8)
                    got[var] = self.runtime.read_file(f"{where}/{var}", A.STATE_MAX, wait).decode(), Trust.KEYBOARD if labels is None else labels.of(f"{where}/{var}")
        except (OSError, ValueError, RuntimeError):      # no such folder, the policy does not let the session see it, or the runtime is closed
            return {}
        return got

    def _save(self, w, final=False):
        """Queue the state of a window for the state writer, which writes what changed: nothing here waits. `final`: the window is closing, so its last state goes with the job
        (a window that is loading has none of its own yet, and writes nothing)."""
        if self.runtime is not None and w.kind == "app" and not w.loading and not w.test:      # (a test window's state is a copy: it is never saved)
            try:
                keep = w.inst.keep() if final else None
            except Exception as e:   # noqa: BLE001 - a state that cannot be read must not keep its window open
                return self._note(f"{w.name}: its last state is not saved ({type(e).__name__}: {e})")
            self._writer.put(_Job("save", w, keep))

    def _write(self, w, keep):
        """The state variables of `w` that differ from what was last written for it, as one `put_files` call (one batch, one fsync). A refused save is told once and is not tried again
        until the state is another one (a policy that keeps /apps out of the write scope would make every frame try it)."""
        now, trust = keep
        changed = {k: t for k, t in now.items() if w.kept.get(k) != t}
        if not changed or now == w.failed:
            return
        gate, labels, where = self.cockpit.gate, self.cockpit.gate.labels, f"/apps/{w.name}/state"
        try:
            paths = {f"{where}/{var}": text.encode() for var, text in changed.items()}
            for var in dict.fromkeys([*changed, *now]) if trust < Trust.MODEL and labels is not None else ():      # web-shaped text: the state is one thing, every file carries the web's label
                if labels.of(f"{where}/{var}") >= Trust.MODEL:
                    gate.mark_file(f"{where}/{var}", trust)
            self.runtime.put_files(paths, parents=True)
        except (Denied, ValueError, OSError, RuntimeError) as e:
            for var in changed:      # (a label on a file that was not written goes)
                gate.unwritten(f"{where}/{var}", self.runtime.absent)
            if w.failed is None:
                self._note(f"{w.name}: its state is not saved ({e})")
            w.failed = now
            return
        w.kept.update(changed)
        w.failed = None

    def _load(self, w):
        """A window that opened while the files could not be read takes its state now (the writer waits for the runtime, the window did not). A `:forget` queued behind this goes first: the
        load goes to the back of the line, so what was forgotten is never read back."""
        saved = self._read_state(w.name)
        with self._sync_lock:
            if self._named(w.name) is not w:
                return      # closed meanwhile
            if self._writer.waiting("forget"):
                self._writer.put(_Job("load", w))
                return
            w.inst.waiting(None)
            effects = self._resumed(w.inst, saved, True)
            w.kept, w.loading = {k: t for k, (t, _) in saved.items()}, False
        self._wake.set()      # (its clock and timers were left out while it loaded)
        self._after(w, effects, True)
        if w.given:
            given, w.given = w.given, None
            self._give(w, *given)

    def reread(self, names):
        """A line typed in the cockpit wrote, removed or moved state files of these apps: their open windows take them (no handler runs), and the writer's record of the files is theirs."""
        for w in self._windows():
            if w.kind == "app" and w.name in names and not w.test and self._writer is not None:
                self._writer.put(_Job("reread", w))

    def _reread(self, w):
        """The variables whose files differ from the writer's record of them (what the line changed) are taken, the rest of the state stays: a click or an app's own `run` that came between the line
        and this job keeps its work. A file the line removed starts its variable anew."""
        saved = self._read_state(w.name)
        with self._sync_lock:
            if self._named(w.name) is not w or w.loading:
                return
            now = {k: t for k, (t, _) in saved.items()}
            changed = [k for k in w.inst.defn.get("state", {}) if now.get(k) != w.kept.get(k)]
            if changed:
                self._take(w.inst, saved, changed)
            w.kept = now
        self._wake.set()

    def _remove(self, drawn):
        """`:forget`: every state file whose text holds a forgotten word (`drawn`, the cockpit's own test of a value: the text and, for JSON, what it holds) is removed (the variable starts anew), whichever
        app it belongs to and whether or not its window is open. Only the real names of apps and variables are looked at, and each path is quoted, so no name a person or a web page made can be a line."""
        try:
            apps = [e["name"] for e in self.runtime.details("/apps") if e["type"] == "dir"]
        except OSError:      # no /apps, or the policy does not let the session see it
            return
        except (RuntimeError, Held) as e:      # the runtime is closed or went to a run
            return self._note(f"forget: the state files were not looked at ({e})")
        gone = []
        for name in apps:
            for var, (text, _) in self._read_state(name).items():
                with contextlib.suppress(ValueError, RecursionError):
                    if drawn(text) or drawn(json.loads(text)):
                        gone.append((name, var))
        failed = 0
        for i in range(0, len(gone), 8):      # (a line is at most 511 bytes)
            res = self.runtime.run("rm " + " ".join(quote(f"/apps/{n}/state/{v}") for n, v in gone[i:i + 8]))
            failed += bool(res["aborted"] or res["exit"])
        if failed:
            self._note("forget: some state files were not removed (the kernel refused or stopped the removal)")
        for name, var in gone:
            self.cockpit.gate.unwritten(f"/apps/{name}/state/{var}", self.runtime.absent)
            if (w := self._named(name)) is not None:      # an open window's file is gone: its variable is written again
                w.kept.pop(var, None)
                self._save(w)

    def _left_state(self, name):
        """/apps/NAME/state holds files, or cannot be told now (a run or a build has the runtime): an erase job holds every window's files, so it is queued only then."""
        try:
            return bool(self.runtime.details(f"/apps/{name}/state", wait=False))
        except Held:
            return True
        except (OSError, ValueError, RuntimeError):      # no such folder, hidden by the policy, or the runtime is closed
            return False

    def _erase(self, name):
        """A new entry took the name of an app that was removed (`_track`): the state it left in /apps/NAME/state goes, so the new app does not inherit it. Removing an app keeps its state, so `:undo` brings it back whole."""
        where = f"/apps/{name}/state"
        try:
            gone = [e["name"] for e in self.runtime.details(where)]
        except OSError:      # no state, or the policy does not let the session see it
            return
        if (res := self.runtime.run(f"rm -r {quote(where)}"))["aborted"] or res["exit"]:
            self._note(f"{name}: its state files were not removed (the kernel refused or stopped the removal)")
        for var in gone:
            self.cockpit.gate.unwritten(f"{where}/{var}", self.runtime.absent)

    def _draw(self, w):
        """Send the window's frame when it, or the mark of its trust, changed since the last one sent: an app that turned web-shaped and draws the same
        must still get its `[web]` (a label that tells the user what to trust)."""
        with w.order:      # read and send in one step: a read made before a change (a tick's) can never be sent after the frame that carried the change
            frame, trust, _ = self._view(w)
            mark, sent = self._marked(trust), (frame["rev"], frame.get("face", {}).get("stamp", ""))
            with self._lock:
                if (sent, mark) == (w.sent, w.mark) or w.id not in self._wins:
                    return
                w.sent, w.mark = sent, mark
            self._send({"type": "frame", "win": w.id, "frame": frame, "title": frame["title"], "trust": mark, **({"panel": w.panel} if w.panel else {})})      # (the page takes a frame as the Dock's only while the server says the window is the panel)

    # ---- the clock ---------------------------------------------------------------------------------------------------------------
    def _readings(self, inst):
        """(epoch, data): the latest reading of each source an app binds (None for what cannot be read), by the app's own names for them, asked for
        the app as it is now. They go back to it with the epoch: an app replaced, forgotten or closed meanwhile takes none of them."""
        epoch, bound = self._asked(inst)
        lows = {}
        got = self.sources.read(bound.values(), lows) if bound else {}
        inst.lower(min((t for t in lows.values() if t is not None), default=None))      # (what a reading quotes of outside text is no more trusted than that text)
        return epoch, {n: got.get(s) for n, s in bound.items()}

    def _asked(self, inst):
        """(epoch, the sources the app is given): an app that web text shaped is given no private fact (`apps.PRIVATE_FACTS`: the brain trace, the requests, the user's hosts) and no path of one,
        where the security level holds web text at all (not at open or low)."""
        epoch, bound = inst.ticket()
        hidden = inst.shaped and self.cockpit.gate.lv.holds_web
        return epoch, {n: s for n, s in bound.items() if not (hidden and s.removeprefix("tmk.") in A.PRIVATE_FACTS)}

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
            wins = [w for w in self._wins.values() if not w.loading]      # (a window that waits for its state runs no handler: what it did would be overwritten by the load, which wakes the clock)
            due = [w for w in wins if w.tick and w.due <= now]
            again = [w for w in wins if w.redo is not None and w.due <= now]
            timed = [(w, t) for w in wins for t in w.timers if t[2] <= now]
        for w in again:
            self._restart(w)
        for w, t in timed:
            if w.id in self._wins:
                self._after(w, w.inst.timer(t[0], w.inst.ticket()[0]))
                after = self._mono()
                t[2] = t[2] + t[1] if t[2] + t[1] > after else after + t[1]       # a late one fires once; the ones it missed are skipped, never queued
        if due:
            asked = [(w, *self._asked(w.inst)) for w in due]
            names, lows = {s for _, _, bound in asked for s in bound.values()}, {}
            readings = self.sources.read(names, lows) if names else {}
            for w, epoch, bound in asked:
                if w.id not in self._wins:      # closed since the list was made: nothing to tick
                    continue
                w.inst.lower(min((t for s in bound.values() if (t := lows.get(s)) is not None), default=None))
                t0 = time.perf_counter()
                effects = w.inst.tick({n: readings.get(s) for n, s in bound.items()}, epoch)
                self._after(w, effects)
                cost = time.perf_counter() - t0       # the quiet reads the tick asked for are part of what it costs
                gap, after = max(w.tick / 1000, 10 * cost) if cost > SLOW else w.tick / 1000, self._mono()
                w.due = w.due + gap if w.due + gap > after else after + gap       # a late tick is skipped, never queued
        with self._lock:
            wins = [w for w in self._wins.values() if not w.loading]
            nxt = min([w.due for w in wins if w.tick or w.redo is not None] + [t[2] for w in wins for t in w.timers] + [self._synced + POLL])
        return max(0.0, nxt - self._mono())

    def _restart(self, w):
        """The retry `_later` asked for, unless something has started the app since the read that was dropped: that read again while its epoch is live
        (what the user did meanwhile stays), else `start` again (a reload or `:forget` has made the read stale)."""
        with self._lock:
            fx, w.redo = w.redo, None
        if w.id in self._wins and w.inst.live() and w.inst.started <= fx.epoch:
            if w.inst.live(fx.epoch):
                return self._after(w, [fx], True)
            now, data = self._readings(w.inst)
            self._after(w, w.inst.start(data, now), True)

    # ---- the files ---------------------------------------------------------------------------------------------------------------
    def sync(self):
        """Pick up a change of ui.tmk or style.tmk (made by anyone) and carry it into the open windows: an app whose definition changed is
        replaced in its window with its state kept; one that was removed closes; one that cannot be replaced or drawn goes back to its previous
        definition, with a note (a second failure closes the window). The layers' own checks mean that is rare. One at a time (the sync lock): two
        threads that each carried a different version into a window could leave the older one there, with no change left to notice."""
        with self._sync_lock:
            todo = self._sync()
        self._finish(todo)

    def _sync(self):
        self.ui.poll()
        self.style.poll()
        self.components.poll()
        todo = []
        for _ in range(3):         # a revert is a change too: look again, at most twice more
            gen = (self.ui.generation, self.style.generation, self.components.generation)
            before, self._seen = self._seen, gen
            if gen[1:] != before[1:]:      # (components.tmk holds the accent of the desk too)
                self._send({"type": "look", "gen": self._next_gen()})
                for w in self._windows():      # the elements and the settings are in every face: a face is loaded again when they changed (its stamp)
                    if w.kind == "app" and "face" in w.defn:
                        self._draw(w)
            if gen[0] != before[0]:
                entries, was, closed = self.ui.apps(), self._known, set(self._unopened_panels())      # (`closed`: the panel apps with no window before this sync: one that this sync closes is not opened again by it)
                self._track(entries)
                for w in self._windows():
                    if w.kind == "app":
                        self._reload(w, self.entry(w.name, entries), todo)
                self._cards()
                self._send({"type": "config", "gen": self._next_gen(), "config": self.ui.config, "apps": self._apps(self._windows())})
                self._reopen = self._reopen or (self._panelled and not self._closed and any(n not in entries or n in closed and not same_json(was.get(n), entries[n].definition) for n in self._unopened_panels()))      # (a panel app that a bad edit closed comes back when the edit is gone, `:undo`, or another is written: `_finish`; while the person's own entry stands unchanged it stays closed)
            if gen == (self.ui.generation, self.style.generation, self.components.generation):
                break
        return todo

    def _track(self, entries, undone=False):
        """Which apps this session changed: those whose definition is not the one the last sync saw (a new one too; one that is gone is forgotten). An
        undo is no change: it puts back a definition that was there before, which a fault must not take back again. A new entry starts with no state
        (`_erase`), unless an undo brought it back: `undone`, or its definition and web tag are the ones `remove_app` took out (a sync between the undo's write and its note)."""
        now = {n: e.definition for n, e in entries.items()}
        for n in now.keys() - self._known.keys():
            back = self._removed.pop(n, None)
            if not undone and n not in A.PANELS and self.runtime is not None and (back is None or not same_json(back[0], now[n]) or back[1] != entries[n].web) and self._left_state(n):      # (a web-shaped copy of the same definition does not inherit the state)
                self._writer.put(_Job("erase", arg=n))
        moved = {n for n, d in now.items() if n not in self._known or not same_json(self._known[n], d)}
        self._changed = ({*self._changed} - moved if undone else {*self._changed} | moved) & now.keys()
        self._known = now

    def _reload(self, w, entry, todo):
        """Carry the layer's definition of an app into its window, with the entry's trust. What the window must do afterwards (the reads of a state that
        started anew) is added to `todo`. A definition that cannot be drawn goes back, or closes the window."""
        if entry is None:
            self._close(w)
            self._note(f"{w.name} was removed, so its window closed")
            return
        inst, trust, panel = w.inst, Trust.WEB if entry.web else Trust.LOCAL, w.panel
        if same_json(entry.definition, w.defn):
            inst.retrust(trust)
            return self._draw(w) if w.panel == panel else self._resort(w)      # the trust alone may have changed: the window's mark with it (and a web-shaped Dock is no panel)
        gone, w.gone = w.gone + self._drop_requests(w) + self._drop_lines(w), []      # the replace below grows the epoch: nothing asked of the old definition is wanted
        files = inst.keep()[0]      # (what the window holds, as its files: a definition that cannot be drawn must not take it)
        try:
            fresh, epoch, data = self._fit(w, entry.definition, trust, True)
            if inst.undrawable():      # the state this window holds does not fit the new definition: a good change is not refused for that
                fresh, epoch, data = self._fit(w, entry.definition, trust, False)
            bad = inst.undrawable()
        except (ValueError, TypeError, KeyError) as e:      # AppError is one
            bad = str(e)
        if bad:
            back = not w.test and self._send_back(w.name)      # (the person's window takes it back: a test window only closes)
            self._note(f"{w.name}: its new definition could not be drawn ({bad}); " + ("it went back to the previous one" if back else "its window closed"))
            w.gone = gone      # the definition it goes back to is told (the next `_reload`)
            if not back:
                inst.restore(files)      # (the close saves the state: the one the person had, not the one a start anew made of it)
                self._close(w)
        else:
            w.due = self._mono()
            self._arm(w)
            if fresh:
                todo.append((w, self._started(inst, data, epoch)))
                if w.panel != panel:      # (a restart draws the window anew, but the page must still be told it is no panel, or the reverse)
                    self._resort(w)
            else:
                told = inst.sized()      # (a definition with a `resized` that the old one lacked, or a new one: it is told the size)
                if gone:      # the state stayed: the app hears that what it had out ended
                    todo.append((w, self._ended(w, gone, "ended: the app was changed")))
                else:
                    todo.append((w, []))      # (the variables the new definition started anew are saved when the sync lock is let go: `_finish`)
                self._draw(w) if w.panel == panel else self._resort(w)
                if told:
                    todo.append((w, told))

    def _resort(self, w):
        """A window that was a panel and is a plain window now (a web-shaped edit of the Dock), or the reverse (its `:undo`): closed and opened again by name, so the page sorts it
        anew and a window never keeps what it drew as the other (the Dock's powers, or a window's)."""
        with self._sync_lock:
            frame, trust, _ = self._view(w)
            w.sent, w.mark = (frame["rev"], frame.get("face", {}).get("stamp", "")), self._marked(trust)
            self._send({"type": "close", "win": w.id})
            self._announce(w)

    def _fit(self, w, defn, trust, keep):
        """The window's instance takes `defn` (True when its state started anew) and the latest readings of what it binds, which are handed back too:
        a window with no clock would show no data until it was opened again."""
        fresh = w.inst.replace(defn, trust, keep)
        epoch, data = self._readings(w.inst)
        w.inst.feed(data, epoch)
        return fresh, epoch, data

    # ---- changing the layers (the user's lines and the brain's actions: tmk/cockpit.py decides who may) -------------------------------
    def put_app(self, name, defn, by, web=False, key=None, focus=False):
        """Make or replace an app (the layer checks it and runs its trial) and open it. Returns True when the definition changed. `focus`: the user's own act asked for it
        (`Cockpit._front`), so a window that is new comes to the front and takes the keys (see `open`); one that is open already stays where it is."""
        self._room(name, evict=False)      # before the change: an app that cannot open is not installed (`open` below makes the room)
        changed = self.ui.put_app(name, defn, by, web, key)
        self.sync()
        self.open(name, install=False, focus=focus and self._named(name) is None)
        return changed

    def remove_app(self, name, by):
        """Remove an app and every key, pane and autostart entry that pointed at it: one change, so :undo (or :undo-ui) brings it all back."""
        if name in (entries := self.ui.apps()):      # (before the change: a sync that sees the app gone finds what it was)
            self._removed[name] = (entries[name].definition, entries[name].web)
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
        self.sync()      # (the state stays: `:undo` brings the app back with it; an app that takes the name later starts from nothing, `_track`)

    def undo(self, by):
        """Take back the newest change of ui.tmk, style.tmk or components.tmk not taken back (history.tmk knows which: #85). What it puts back is no change of this session's."""
        layers = {l.name: l for l in (self.ui, self.style, self.components)}
        with self._sync_lock:      # the undo and the note of what it undid are one step: a sync between them would call it a change
            steps, _ = self.ui.journal().plan(layers=set(layers))
            if not steps:
                raise self.ui.Error("there is nothing to undo in ui.tmk, style.tmk or components.tmk")
            said = layers[steps[0]["layer"]].take_back(steps[0], by)
            self._track(self.ui.apps(), undone=True)
            todo = self._sync()
        self._finish(todo)
        return said

    def undone(self):
        """A layer of the desktop was taken back by `:undo` (Runtime.undo): follow it like an undo of its own."""
        with self._sync_lock:
            self._track(self.ui.apps(), undone=True)
            todo = self._sync()
        self._finish(todo)

    def autostart(self):
        """Open what the config says opens at start (after the cockpit is ready); what cannot be opened is a note, not an error."""
        for ref in self.ui.config["autostart"]:
            try:
                self.open(ref)
            except ValueError as e:
                self._note(f"autostart {ref}: {e}")
            except Exception as e:   # noqa: BLE001 - an app that cannot start must not stop the cockpit from starting
                self._note(f"autostart {ref}: {type(e).__name__}: {e}")

    def _unopened_panels(self):
        """The shipped panel apps that have no window and should have one: not one that web text shaped, and not a person's own edit that is a plain app now."""
        entries = self.ui.apps()
        return [n for n in sorted(self._shipped_panels()) if self._named(n) is None
                and not ((entry := entries.get(n)) is not None and (entry.web or not entry.definition.get("panel")))]

    def panels(self):
        """Open the panel apps (tmk/apps.py `PANELS`) from their shipped definition, or the person's own edit of one, first of all at start."""
        self._panelled = True
        for name in self._unopened_panels():
            try:
                self.open(name, install=False)
                if (w := self._named(name)) is not None and (bad := w.inst.undrawable()):      # (an edit of it that cannot be drawn: closed again, as `_reload` does)
                    self._close(w)
                    self._note(f"{name}: its definition could not be drawn ({bad}), so its window closed")
            except Exception as e:   # noqa: BLE001 - an app that cannot start must not stop the cockpit from starting
                self._note(f"panel {name}: {type(e).__name__}: {e}")

    def autostart_soon(self):
        """The panel apps and `autostart`, on a thread of their own: the cockpit answers whatever ui.tmk holds, and an app's first quiet reads can take a while."""
        threading.Thread(target=lambda: (self.panels(), self.autostart()), name="tmk-autostart", daemon=True).start()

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
                self._send({"type": "frame", "win": w.id, "frame": self._card_frame(w), "title": payload["title"], "trust": self._marked(w.trust)})

    def follow(self, follow):
        """The `run` templates of the steps of every installed app follow a renamed or removed command (`follow(template)` gives the new template
        and the command words that were removed). One change, by host, made of the definitions the document holds at the moment of the change (an app
        the user changed a moment ago is not put back by a rewrite of the one before). Returns ({a removed command: the apps that still run it}, the
        apps that could not be written)."""
        gone, moved, offered = {}, set(), set(self.ui.apps())

        def go(steps, name):
            out = []
            for s in steps:
                s = dict(s)
                if isinstance(s.get("run"), str):
                    s["run"], dead = follow(s["run"])
                    for n in dead:
                        gone.setdefault(n, set()).add(name)
                for part in ("then", "else"):
                    if part in s:
                        s[part] = go(s[part], name)
                out.append(s)
            return out

        def edit(doc):
            gone.clear()
            moved.clear()
            for name in offered & doc["apps"].keys():
                d = copy.deepcopy(doc["apps"][name]["def"])
                for h in d.get("on", {}).values():
                    h["do"] = go(h["do"], name)
                if d != doc["apps"][name]["def"]:
                    doc["apps"][name]["def"] = d
                    moved.add(name)
        try:
            changed = self.ui.change(edit, "host", "followed a renamed command", proven=True)      # only a command's name changed in definitions that were tried: validated, not tried again
        except ValueError:
            return {n: sorted(a) for n, a in gone.items()}, sorted(moved)
        if changed:
            self.sync()
        return {n: sorted(a) for n, a in gone.items()}, []

    def scrub(self, drawn):
        """`:forget`: a card whose UI was dropped closes, and an app that holds a forgotten text anywhere (its state, its data, its error, a frame it
        keeps) starts again from its definition and shows it (`drawn(value)` is the cockpit's own test, the one it applies to a drawn UI). Every app
        takes nothing that was asked of the world before this (its epoch grows): a reading or a quiet answer on its way may hold the text. The numbers
        of tmk.stats are rebuilt from the scrubbed events: the old figures go first, with what the sources cached of them, so an app that starts again
        cannot read the text back. A note that quotes it goes too."""
        with self._sync_lock:      # a window that is being made (its readings, its card) is in the table before this looks: it is scrubbed too
            with self._mlock:
                old, self._metrics = self._metrics, None
            if old is not None:
                old.close()
            self.sources.drop()      # (the figures, and a reading of calls, requests or a file may quote it too)
            self.cockpit.facts.forget()
            self._cards()
            if self.runtime is not None:      # the files of every app, open or not: a variable that holds the text starts anew (an open window's own state is below). The writer removes them,
                self._writer.put(_Job("forget", arg=drawn))      # after every job queued before, and no open takes the files before it is done (`_saved`)
            todo = []
            for w in self._windows():
                if w.kind == "app":
                    again = w.inst.scrub(drawn)
                    gone = self._drop_requests(w) + self._drop_lines(w)      # the epoch grew and the service forgot what was out; a line that was running too
                    if again:      # the state started anew: what was out is no concern of it
                        epoch, data = self._readings(w.inst)
                        todo.append((w, self._started(w.inst, data, epoch)))
                    elif gone:
                        todo.append((w, self._ended(w, gone, "ended by :forget", drawn)))
            with self._lock:
                self.notes = [n for n in self.notes if not drawn(n)]
        self._finish(todo)

    def _stats(self):
        with self._mlock:
            if self._metrics is None:
                from .metrics import Metrics
                self._metrics = Metrics(self.cockpit, neutral=True)
            metrics = self._metrics
        return metrics.snapshot()
