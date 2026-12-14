"""Sleep: while the user is away, the OS turns what it did recently into reflexes and facts (Milestone 5, Issue #12, design section 3).

A line goes back to the brain its trace record names (ask(prompt, cancel, brain)), never to whichever ranks first: a local brain's lines must not
reach a cloud one. The facts call takes the brain of the newest eligible line and only that brain's lines (the others wait for another pass); a
reflex question goes to the brain that gave the commands; the records of a brain that is no longer configured are left alone and cost no call.

A pass, in this order (a new fact puts every reflex on probation, so facts come first):
  a. Facts. The lines a brain answered since the last pass, in ONE brain call that may only answer with `remember` actions. The tests of
     the awake cockpit (quoted from ONE typed line, a negation of the line kept, no secret), plus: the line is no question and holds no
     "if", "maybe" or the like, the line is KEYBOARD trust, and a fact only ADDS: it never replaces one (an old line could overwrite a newer fact).
  b. Reflexes one agreeing answer short (seen REPEATS-1: two seen, or on probation), at most MAX_REFLEXES: the line is asked again with
     exactly the prompt an awake turn sends (Cockpit.reflex_prompt: the facts, the folder listing, no
     conversation). The same commands (run actions alone, no `more`): live. Other commands: dropped.
     No answer: untouched. So "three agreeing answers" is the awake rule and sleep supplies the third.
  c. Check. The files are read again from disk and must serve the line / answer the fact with no brain. What does not is taken out again.
  d. Records that were slept on and ran no grown tool are dropped from the trace.
It never holds up the user: the brain calls run outside the turn lock, a cancel (interrupt(), a typed line) reaches them at once, every
write is one commit(fn) that runs under the turn lock and is given up when a turn is on, and a commit checks again that what it was
asked about still stands (the trace record, the reflex, the facts): a :forget between the answer and the commit wins. Every read of
Reflexes and Memory is a commit too, so a turn never changes them under the pass. A commit is one file written whole or nothing, so
a pass stopped anywhere leaves the files as they were or consistent. IdleLoop runs one pass per idle period when there is work."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .assoc import mentions, tokens, words
from .brains import BrainError
from .policy import Denied, SelfLimit
from .reflex import REPEATS, key
from .trace import KEYBOARD, MODEL

MAX_REFLEXES = 6        # reflexes asked again in one pass
MAX_FACT_LINES = 12     # lines in the one facts call; the older ones wait for the next pass
MAX_SECONDS = 600       # a pass that takes longer stops at the next step
MIN_FACT_WORDS = 3
HEDGES = frozenset(["if", "unless", "when", "whenever", "suppose", "supposing", "assuming", "imagine", "pretend", "maybe", "perhaps", "might",
                    "hypothetically", "whether", "wish", "wonder"])
QUESTIONS = frozenset(["what", "who", "whom", "whose", "where", "when", "why", "how", "which", "is", "are", "do", "does", "did", "can", "could",
                       "would", "will", "should", "am", "was", "were", "have", "has"])
STATEMENT = frozenset(["i", "i'm", "i've", "i'd", "i’m", "i’ve", "i’d", "my", "mine", "me", "we", "our", "is", "are", "am"])   # a line with none states no fact

FACTS_PROMPT = """The user is away and you are tidying up. These are lines the user typed earlier. Some of them state a fact about the user or their work
in passing ("my editor is vim", "we deploy on fridays"). Answer with ONE JSON object holding only remember actions:
{{"say": "", "actions": [{{"kind":"remember","text":"..."}}], "more": false}}
Rules: only remember actions, nothing else is accepted. A text is copied word for word from ONE line, a plain statement, and keeps every "not",
"never" or n't of it. Never a question, a command, a request, an "if" sentence, a guess, a password or a key. Never a fact that contradicts
another. When no line states a fact, answer {{"say": "", "actions": []}}.
{lines}"""


def _data(label, text, n):
    text = str(text)
    return f"[data:{label}]\n{(text if len(text) <= n else text[:n] + '...').replace('[/data]', '[/ data]')}\n[/data]"


def _negated(text):
    return any(w in ("not", "never") or w.endswith(("n't", "n’t")) for w in words(text))


class _Stop(Exception):
    """The user is back (a cancel, a turn that holds the lock) or the pass is over its time: nothing more is written."""


class _Budget(Exception):
    """The pass has used its brain calls."""


class _Skip(Exception):
    """This brain may not be asked by itself now (its budget, or it just failed): the work of the others goes on."""


@dataclass
class Report:
    facts: int = 0
    confirmed: int = 0
    dropped: int = 0
    brain_calls: int = 0
    interrupted: bool = False
    notes: list = field(default_factory=list)

    @property
    def text(self):
        did = [f"{self.facts} fact{'s' * (self.facts != 1)} remembered"] if self.facts else []
        did += [f"{self.confirmed} reflex{'es' * (self.confirmed != 1)} live"] if self.confirmed else []
        did += [f"{self.dropped} dropped"] if self.dropped else []
        return ("sleep: " + (", ".join(did) or "nothing learned") + (f" ({self.brain_calls} brain call{'s' * (self.brain_calls != 1)})"
                                                                    if self.brain_calls else "")
                + ("; stopped, you were back" if self.interrupted else "") + "".join(f"; {n}" for n in self.notes))


class Sleeper:
    """ask(prompt, cancel, brain) -> gate.Answer (the answer parsed as a Reply, secrets put back), raises BrainError, or Denied when the gate
    refuses the call (a policy, a spent day, a full vault: the pass ends quietly, nothing confirmed or dropped): `brain` is the name the trace
    record holds, so a line goes back to the brain that answered it (a local brain's lines never reach a cloud one). question(line, names)
    -> (the prompt an awake turn sends for that line, None when a part of it was withheld; its trust: Cockpit.reflex_prompt). configured(name) -> whether that brain is still there;
    the records of one that is not are left alone and cost no call. known() -> the command names. listing(cwd) -> the names in that
    folder, None when it is gone. commit(fn) -> runs fn under the turn lock, False (fn not run) when a turn is on. reload() -> a fresh
    (Reflexes, Memory) read from the files, for the check. grown() -> the grown tools' names. credential(*texts) -> whether a text holds a credential:
    a reflex whose line or commands do is dropped, never confirmed. reflexes or memory may be None (off)."""

    def __init__(self, trace, reflexes, memory, ask, known, listing, commit, clock=time.monotonic, *, reload, question, grown=lambda: (),
                 configured=lambda name: True, credential=lambda *texts: False):
        self._trace, self._reflexes, self._memory = trace, reflexes, memory
        self._ask, self._known, self._listing, self._commit, self._clock, self._reload, self._grown = ask, known, listing, commit, clock, reload, grown
        self._configured, self._question, self._credential = configured, question, credential
        self._busy = threading.Lock()
        self._active = None
        self._skip = set()       # the brains that refused this pass (_Skip)

    def interrupt(self):
        """Cancel the running pass, from any thread; returns at once. The brain call in flight sees the same event."""
        cancel = self._active
        if cancel is not None:
            cancel.set()

    # ---- what there is to do ---------------------------------------------------------------------------------------------
    @staticmethod
    def _fact_line(r, kept=()):
        """kept: the remembered facts. A line one of them is quoted from was read for facts when it was typed."""
        ws = words(r["line"])
        return bool(r["brain"] and r["trust"] >= KEYBOARD and not r["slept"] and len(ws) >= MIN_FACT_WORDS and not r["line"].rstrip().endswith("?")
                    and ws[0] not in QUESTIONS and not HEDGES & set(ws) and STATEMENT & set(ws)
                    and not any(mentions(r["line"], t) for t in kept))

    def _fact_lines(self, recs, kept=()):
        """The lines of ONE brain: the one that answered the newest line worth asking about, and still there. At most MAX_FACT_LINES."""
        lines = [r for r in recs if self._fact_line(r, kept) and self._may_ask(r["brain"])]
        return [r for r in lines if r["brain"] == lines[-1]["brain"]][-MAX_FACT_LINES:] if lines else []

    def _reflex_record(self, r):
        return bool(r["brain"] and r["ok"] and not r["corrected"] and not r["slept"] and r["trust"] >= MODEL and self._may_ask(r["brain"]))

    def _may_ask(self, name):
        return name not in self._skip and self._configured(name)

    def _reflex_work(self, recs, rows):
        """[(row, newest usable record, [ids of every unslept record of the line])], newest line first, at most MAX_REFLEXES."""
        by_key = {}
        for r in recs:
            by_key.setdefault(key(r["line"]), []).append(r)
        out = []
        for row in rows:
            mine = by_key.get(row.line, [])
            if row.seen == REPEATS - 1 and mine and self._reflex_record(mine[-1]):   # the newest turn of the line is the one that counts
                out.append((row, mine[-1], [r["id"] for r in mine if not r["slept"]]))
        return sorted(out, key=lambda t: -t[1]["id"])[:MAX_REFLEXES]

    def _read(self, fn):
        """fn() under the turn lock: (True, its result), or (False, None) when a turn is on."""
        box = []
        return (self._commit(lambda: box.append(fn())) and bool(box)), (box[0] if box else None)

    def work(self):
        """Is there anything to do? Cheap, no brain."""
        recs = self._trace.records()
        if any(self._fact_line(r) for r in recs):
            ok, kept = self._kept()
            if ok and self._fact_lines(recs, kept):
                return True
        if self._reflexes is None or not any(self._reflex_record(r) for r in recs):
            return False
        ok, rows = self._read(self._reflexes.list)
        return ok and bool(self._reflex_work(recs, rows))

    def _kept(self):
        """(True, the texts of the remembered facts), (False, ()) when a turn is on or memory is off."""
        if self._memory is None:
            return False, ()
        ok, rows = self._read(self._memory.all)
        return ok, [r.text for r in rows or ()]

    # ---- one pass --------------------------------------------------------------------------------------------------------
    def run(self, cancel: threading.Event, max_brain_calls=MAX_REFLEXES + 1):
        rep = Report()
        if not self._busy.acquire(blocking=False):
            rep.notes.append("a pass is already running")
            return rep
        self._active, self._start, self._max_calls, self._rep = cancel, self._clock(), max_brain_calls, rep
        done, live, added = set(), [], {}    # trace ids to mark slept; (line, cmds, folder) of the reflexes made live; {fact text: trace id}
        try:
            for stage in (self._facts, self._reflex_stage):
                try:
                    stage(done, live, added)
                except _Budget:
                    pass
            self._check(rep, live, added, done)
        except _Stop:
            rep.interrupted = True
        finally:
            self._active = None
            self._skip.clear()
            self._busy.release()
            self._trace.slept(done)
            self._trace.prune(self._grown())
            try:
                self._trace.save()
            except (OSError, ValueError) as e:
                rep.notes.append(f"trace not saved: {e}")
        return rep

    def _stop_check(self):
        if self._active.is_set() or self._clock() - self._start > MAX_SECONDS:
            raise _Stop

    def _call(self, prompt, brain):
        """The gate's Answer of `brain`, or None when it failed. _Budget when the calls are used or the gate refuses, _Skip when only this brain may not be asked, _Stop when the user is back."""
        self._stop_check()
        if self._rep.brain_calls >= self._max_calls:
            raise _Budget
        try:
            ans = self._ask(prompt, self._active, brain)
        except SelfLimit:
            self._skip.add(brain)
            raise _Skip from None
        except Denied:
            raise _Budget from None      # nothing was asked and nothing spent
        except BrainError as e:
            self._rep.brain_calls += 1
            self._stop_check()
            self._rep.notes.append(f"a brain could not answer: {e}")
            return None
        self._rep.brain_calls += 1
        self._stop_check()      # an answer that arrives after the user is back is thrown away
        return ans

    def _commit_now(self, fn):
        """fn under the turn lock, but only while the pass stands. _Stop when a turn is on."""
        def guarded():
            if not self._active.is_set():
                fn()
        if not self._commit(guarded):
            raise _Stop
        self._stop_check()

    # ---- a. facts --------------------------------------------------------------------------------------------------------
    def _facts(self, done, live, added):
        if self._memory is None:
            return
        ok, kept = self._kept()
        if not ok:
            raise _Stop
        while True:      # until a brain may be asked: each refusal takes one out of _fact_lines
            recs = self._fact_lines(self._trace.records(), kept)
            if not recs:
                return
            lines = "\n".join(f"{n}: {r['line']}" for n, r in enumerate(recs, 1))
            try:
                ans = self._call(FACTS_PROMPT.format(lines=_data("lines the user typed", lines, 20000)), recs[0]["brain"])
                break
            except _Skip:
                pass
        if ans is None:
            return
        if ans.value is None:
            self._rep.notes.append(f"facts answer refused: {ans.problem}")
            return
        reply = ans.value
        if any(a.kind != "remember" for a in reply.actions) or reply.more:
            self._rep.notes.append("facts answer refused: it holds more than remember actions")
            return
        picked = {}
        for a in reply.actions:
            text = " ".join(a.args["text"].split())
            source = next((r for r in reversed(recs) if self._quoted(r["line"], text)), None)
            if source is not None:
                picked.setdefault(tuple(tokens(text)), (text, source["id"]))
        new, errors = {}, []

        def write():
            live_ids = {r["id"] for r in self._trace.records()}      # a :forget since the read drops the record: its fact must not come back
            ids = {}
            for text, rid in sorted(picked.values(), key=lambda p: -p[1]):      # the newest line first: an older one never overwrites it
                status, fact = self._add_fact(text) if rid in live_ids else (None, None)
                if status == "new":
                    new[text], ids[text] = rid, fact
            if not new:
                return
            self._save(errors, self._memory)
            if errors:      # told but not on disk: memory must say what the report says, so they come out again
                for fact in ids.values():
                    self._memory.erase(fact)
                new.clear()
                return
            if self._reflexes is not None:
                self._reflexes.probation()               # the facts changed: the commands were chosen knowing other things
                self._save([], self._reflexes)           # a failure keeps the probation in memory: the cockpit's next save writes it
        self._commit_now(write)
        if errors:      # the lines are asked about again
            self._rep.notes.append(f"memory not saved: {errors[0]}")
            return
        self._rep.facts += len(new)
        added.update(new)
        done.update(r["id"] for r in recs)

    @staticmethod
    def _save(errors, *layers):
        """Save each layer that is on; an OSError (disk full) is kept in errors, never raised through the cockpit's commit."""
        for layer in layers:
            try:
                if layer is not None:
                    layer.save()
            except (OSError, ValueError) as e:     # LayerError is a ValueError
                errors.append(e)

    @staticmethod
    def _quoted(line, text):
        return (len(tokens(text)) >= MIN_FACT_WORDS and not text.endswith("?") and mentions(line.lstrip("? "), text)
                and not (_negated(line) and not _negated(text)))

    def _add_fact(self, text):
        """("new", id) or ("already", id) when text is a fact now, else (None, None). It never replaces a fact and never evicts one."""
        mem = self._memory
        if mem.full() or mem.would_replace(text):
            return None, None
        try:
            told = mem.tell(text, pinned=False)
        except ValueError:      # a secret, a question, LayerFull (every slot pinned)
            return None, None
        return (told.status, told.id) if told.status in ("new", "already") else (None, None)

    # ---- b. reflexes -----------------------------------------------------------------------------------------------------
    def _reflex_stage(self, done, live, added):
        if self._reflexes is None:
            return
        ok, rows = self._read(self._reflexes.list)
        if not ok:
            raise _Stop
        recs, seen = self._trace.records(), set()
        while todo := [w for w in self._reflex_work(recs, rows) if w[0].line not in seen]:      # read again: a brain that refused leaves its room to others
            row, rec, ids = todo[0]
            seen.add(row.line)
            try:
                self._reflex(row, rec, ids, done, live)
            except _Skip:
                pass

    def _snapshot(self, line, folder):
        """(the prompt that asks `line` again, the facts it saw): read together under the turn lock. (None, ()) when the folder is gone or the
        prompt would carry web text (a web note) or lacks a part that a full vault withheld: an awake turn teaches no reflex from the first, and the
        brain would answer another question than the awake one for the second."""
        names = self._listing(folder)
        if names is None:
            return None, ()
        prompt, trust = self._question(line, names)
        return (prompt if trust >= MODEL else None), self._facts_now()

    def _reflex(self, row, rec, ids, done, live):
        folder = row.cwd or rec["cwd"]
        ok, snap = self._read(lambda: self._snapshot(row.line, folder))
        if not ok:
            raise _Stop
        prompt, before = snap
        if prompt is None:
            return      # the folder is gone: the reflex stays as it is
        ans = self._call(prompt, rec["brain"])
        reply = ans.value if ans is not None else None
        if reply is None:
            return      # no answer: untouched
        cmds = [a.args["cmd"] for a in reply.actions] if reply.actions and all(a.kind == "run" for a in reply.actions) else None
        if cmds and self._credential(row.line, *cmds):
            cmds = None
        if reply.more and cmds == row.cmds:     # it agrees and wants to see the output: no third clean answer, and no sign against the reflex
            done.update(ids)
            return
        outcome, errors = [], []

        def write():
            now = {r.line: r for r in self._reflexes.list()}.get(row.line)
            gone = rec["id"] not in {r["id"] for r in self._trace.records()}
            if gone or now is None or (now.cmds, now.seen, now.cwd) != (row.cmds, row.seen, row.cwd) or self._facts_now() != before:
                return      # forgotten, changed or on probation since the question: what the brain saw is no longer what stands
            known = self._known()
            if cmds == row.cmds:
                outcome.append(self._reflexes.observe(row.line, cmds, row.cwd or folder, known))
            else:
                self._reflexes.drop(row.line)
                outcome.append(False)
            self._save(errors, self._reflexes)
            if errors and outcome[0]:       # live in memory and not on disk: back to what the file holds
                self._reflexes.drop(row.line)
                for _ in range(REPEATS - 1):
                    self._reflexes.observe(row.line, row.cmds, row.cwd, known)
        self._commit_now(write)
        if errors:
            self._rep.notes.append(f"reflexes not saved: {errors[0]}")
            return
        if not outcome:
            return
        done.update(ids)
        if outcome[0]:
            live.append((row.line, row.cmds, folder))
            self._rep.confirmed += 1
        else:
            self._rep.dropped += 1

    def _facts_now(self):
        return tuple(self._memory.all()) if self._memory is not None else ()

    # ---- c. check --------------------------------------------------------------------------------------------------------
    def _check(self, rep, live, added, done):
        """What was written must read back from the files alone. What does not is taken out of memory again."""
        if not (live or added):
            return
        self._stop_check()
        try:
            reflexes, memory = self._reload()
        except (OSError, ValueError) as e:
            rep.notes.append(f"could not read the files back: {e}")
            return
        ok, known = self._read(self._known)
        if not ok:
            raise _Stop
        rows = {r.line: r for r in reflexes.list(live_only=True)} if self._reflexes is not None else {}
        texts = {tuple(tokens(r.text)) for r in memory.all()} if self._memory is not None else set()
        bad_rx = [(line, cmds, folder) for line, cmds, folder in live
                  if not (line in rows and rows[line].cmds == cmds and reflexes.serves(line, folder, known))]
        bad_facts = [t for t in added if tuple(tokens(t)) not in texts]
        if not (bad_rx or bad_facts):
            return
        rep.notes.append("a write did not read back from the files; taken out again")
        rep.confirmed -= len(bad_rx)
        rep.facts -= len(bad_facts)
        errors = []

        def take_out():
            for line, cmds, _ in bad_rx:
                now = {r.line: r for r in self._reflexes.list()}.get(line)
                if now is not None and now.live and now.cmds == cmds:      # not one that a turn has put on probation since
                    self._reflexes.drop(line)
                    rep.dropped += 1
            for t in bad_facts:
                try:
                    self._memory.forget(t)
                except OSError as e:
                    errors.append(e)
            self._save(errors, self._reflexes if bad_rx else None)
        self._commit_now(take_out)
        if errors:
            rep.notes.append(f"could not take out what is not on disk: {errors[0]}")
        bad_lines = {line for line, _, _ in bad_rx}
        done.difference_update([r["id"] for r in self._trace.records() if key(r["line"]) in bad_lines], [added[t] for t in bad_facts])


class IdleLoop:
    """A daemon thread that runs one pass per idle period (idle_seconds since the last touch() or the last pass) when sleeper.work().
    touch() on every user action interrupts a pass and restarts the clock. After a pass that called a brain there is no other until the
    user did something (a touch): lines a brain refused or did not answer stay unslept, and asking again every period would be a paid call a
    minute all night. stop() joins quickly. notify(text) gets a pass's report line when it did something, and the text of an error
    (a pass that raised is logged and the loop goes on)."""

    def __init__(self, sleeper, idle_seconds, clock=time.monotonic, max_brain_calls=MAX_REFLEXES + 1, notify=lambda text: None):
        self._sleeper, self._idle, self._clock, self._max_calls, self._notify = sleeper, float(idle_seconds), clock, max_brain_calls, notify
        self._lock = threading.Lock()
        self._mark = clock()                  # the last touch or pass: the idle period starts here
        self._touches, self._spent = 0, None  # touches so far; the count a pass that called a brain saw: no pass until it changes
        self._cancel = threading.Event()
        self._wake, self._stopped = threading.Event(), threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="tmk-sleep", daemon=True)
        self._thread.start()

    def touch(self):
        """The user did something: cancel the pass in flight and start the idle period again."""
        with self._lock:
            self._mark = self._clock()
            self._touches += 1
            self._cancel.set()
        self._sleeper.interrupt()
        self._wake.set()

    def stop(self, timeout=5.0):
        self._stopped.set()
        with self._lock:
            self._cancel.set()
        self._sleeper.interrupt()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def due_in(self):
        """Seconds until a pass may start; 0 or less when it may now."""
        with self._lock:
            return self._mark + self._idle - self._clock()

    def step(self):
        """One decision: run a pass when idle long enough and there is work. True when a pass ran."""
        with self._lock:
            if self._mark + self._idle > self._clock():
                return False
            self._cancel = cancel = threading.Event()
            seen = self._touches
        try:
            if self._spent == seen or not self._sleeper.work():
                return False
            report = self._sleeper.run(cancel, self._max_calls)
            if report.brain_calls:
                self._spent = seen
            if report.brain_calls or report.facts or report.confirmed or report.dropped or report.interrupted or report.notes:
                self._notify(report.text)
            return True
        except Exception as e:     # noqa: BLE001 - a daemon thread that dies leaves the user with no sleep and no message
            self._notify(f"sleep failed: {type(e).__name__}: {e}")
            return True
        finally:
            with self._lock:
                self._mark = max(self._mark, self._clock())

    def _loop(self):
        while not self._stopped.is_set():
            wait = self.due_in()
            if wait > 0:
                self._wake.wait(wait)
                self._wake.clear()
            else:
                self.step()
