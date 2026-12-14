"""evo.tmk and the arena (Milestone 5, Issue #12): several brains compete to make a grown tool cheaper, or to write a new one; every candidate
is built and judged in a throwaway copy of the state; only a proven winner reaches the user's weights, and `undo` takes it back.

The judge is never a brain. A case is an outside signal: a command of the trace that ran the tool (optimize: the expected output is what the
CURRENT tool prints), or an example the user typed (new tool). Nothing a brain says is evidence. A brain sees the source of the tool, or the
task and the first example, and no other case.

Cases and tokens (measured 2026-12-13 on the real engine): the same tool line costs the same tokens in two fresh copies and after any other lines
(cwd, files, pids do not change it), so the cost of a tool is the tokens of the lines that run it, summed. Every candidate, and the incumbent,
plays the same cases in the same order from the same snapshot, so a case that changes files changes them identically for each of them and the
next case sees the same state: one copy per candidate is enough, and the first difference ends a candidate. A line that does not run the tool
(setup lines of a trace record) runs but is not judged.

Fitness = the tokens of the judged lines. An optimization must save SAVING of the incumbent's. Verdicts of a candidate: brain (no usable answer),
build (does not compile or does not install), output (a case differs), benchmark (right, but not cheap enough), won, lost.

evo.tmk (EVO=5) is the lineage: per run the tool, per candidate brain, digest, tokens and verdict; the last KEEP_ENTRIES promotions also hold
the journal entry before and after, which is all `undo` needs. It holds no task, example, trace line or output of its own, but the source of a tool
in an entry may hold a value the user typed into a request (a brain copies what it is told).

A promotion is written ahead: the run, with its before and after entries, is in evo.tmk (pending) BEFORE `swap_tools` installs anything, so a
kill at any point leaves a tool that `undo` knows. At the next start a pending run is settled by comparing it with the live journal: the new
version is there (an undoable promotion that was not fully checked: `unchecked`), or it is not (withdrawn)."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import NamedTuple

from . import policy as P
from .actions import ActionError, parse_reply
from .brains import BrainError
from .gate import Gate
from .jsonlayer import JsonLayer
from .layers import LayerType
from .manifest import Capability
from .security import Trust
from .selfcheck import RESERVED
from .session import changes_state
from .shadow import Shadow
from .trace import MODEL, calls
from .userfs import quote, usage_ok

NAME = "evo.tmk"
MISSING = "/tmp/.nofile"       # a file that is not there
TASK = "evolve"               # the scorecard's task type
SAVING = 5                    # percent of the incumbent's tokens an optimization must save
MAX_RUNS, KEEP_ENTRIES, MAX_CANDIDATES = 50, 3, 8
MAX_ENTRY_BYTES = 3 << 20     # the entries kept with the lineage, in all (the file is at most 4 MiB)
MAX_TRACE_CASES, MAX_FILE_CASES, FILE_MAX = 4, 2, 2048
MAX_EXAMPLES, MAX_CMD = 8, 500
GRACE = 5.0                   # seconds a brain that ignores a cancel is waited for
VERDICTS = ("brain", "build", "output", "benchmark", "won", "lost")
SUMMARY = ("Which brains tried to make which grown tool cheaper or to write a new one, with the tokens and the verdict of each, and what is needed "
           "to put an evolved tool back. A tool's source may hold a value you typed. Private: never exported.")
_TOOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,14}")
_FENCE = re.compile(r"```[A-Za-z+]*[ \t]*\n(.*?)```", re.DOTALL)


class Request(NamedTuple):
    name: str
    task: str            # "" when an existing tool is to be made cheaper
    examples: tuple      # of (command line, output) when a new tool is to be written


class Result(NamedTuple):
    promoted: bool
    candidates: list     # one dict per brain: brain, verdict, why, tokens, digest, seconds, detail
    why: str             # one plain sentence: why nothing was promoted, or what was
    text: str            # what to show the user


def parse_request(text) -> Request:
    """`NAME` (make it cheaper) or `NAME TASK -- CMD => OUTPUT -- CMD => OUTPUT [-- ...]` (a new tool: two examples with different outputs at least). In OUTPUT, \\n is a newline; trailing
    newlines of an output do not count when it is compared. Neither the task nor an output may hold " -- ". ValueError, in plain words."""
    head, *rest = re.split(r"\s--\s", (text or "").strip())
    name, _, task = head.strip().partition(" ")
    task = task.strip()
    if not name:
        raise ValueError("say which tool: NAME, or NAME TASK -- COMMAND => OUTPUT for a new one")
    if not _TOOL.fullmatch(name):
        raise ValueError(f"{name!r} is not a tool name: a letter or _ then letters, digits or _, at most 15 characters")
    if not rest:
        if task:
            raise ValueError("a new tool needs at least two examples with different outputs: NAME TASK -- COMMAND => OUTPUT -- COMMAND => OUTPUT")
        return Request(name, "", ())
    if not task:
        raise ValueError("say in words what the tool does, between its name and the first --")
    if len(rest) > MAX_EXAMPLES:
        raise ValueError(f"at most {MAX_EXAMPLES} examples")
    uses = re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])")
    examples = []
    for n, ex in enumerate(rest, 1):
        cmd, arrow, out = ex.partition("=>")
        cmd, out = cmd.strip(), out.strip().replace("\\n", "\n")
        if not arrow or not cmd or not out:
            raise ValueError(f"example {n}: write it as COMMAND => OUTPUT")
        if not uses.search(cmd):
            raise ValueError(f"example {n}: the command must run {name}")
        if len(cmd.encode()) > MAX_CMD:
            raise ValueError(f"example {n}: the command is over {MAX_CMD} bytes")
        examples.append((cmd, out))
    if len({out for _, out in examples}) < 2:
        raise ValueError("a new tool needs at least two examples with different outputs: the brain is shown the first one, and the others "
                         "check that it solved the task and did not copy that one")
    return Request(name, task, tuple(examples))


# ------------------------------------------------------------------ evo.tmk
def _entry_ok(e):
    return e is None or (isinstance(e, dict) and isinstance(e.get("name"), str))


def _run_ok(r):
    return (isinstance(r, dict) and set(r) == {"run", "time", "tool", "new", "promoted", "undone", "pending", "unchecked", "candidates", "before", "after"}
            and type(r["run"]) is int and type(r["time"]) is int and isinstance(r["tool"], str) and len(r["tool"]) <= 15
            and all(type(r[k]) is bool for k in ("new", "promoted", "undone", "pending", "unchecked")) and _entry_ok(r["before"]) and _entry_ok(r["after"])
            and isinstance(r["candidates"], list) and len(r["candidates"]) <= MAX_CANDIDATES
            and all(isinstance(c, dict) and set(c) == {"brain", "digest", "tokens", "verdict"} and isinstance(c["brain"], str)
                    and len(c["brain"]) <= 100 and isinstance(c["digest"], str) and len(c["digest"]) <= 64
                    and (c["tokens"] is None or type(c["tokens"]) is int) and c["verdict"] in VERDICTS for c in r["candidates"]))


def _valid(doc):
    return isinstance(doc, dict) and set(doc) == {"runs"} and isinstance(doc["runs"], list) and len(doc["runs"]) <= MAX_RUNS \
        and all(_run_ok(r) for r in doc["runs"])


def installed(doc):
    """One command per tool that an evolution put in and nobody took out: `:devolve NAME` puts it back as it was."""
    names = dict.fromkeys(r["tool"] for r in doc["runs"] if r["promoted"] and not r["undone"])
    return tuple(Capability("command", n, f":devolve {n}", "puts the tool back as it was before its last evolution") for n in names)


def _empty():
    return {"runs": []}


# ------------------------------------------------------------------ cases
@dataclass
class _Case:
    lines: list                  # kernel lines, run in order
    judged: list                 # indexes of the lines that run the tool: their output and tokens are what counts
    cwd: str | None = None       # the folder to go to first; None: where the session is
    want: list | None = None     # the output of each judged line; None: this case is no evidence (its lines still run, for what they change)
    exact: bool = True           # False: trailing newlines of the output do not count (the user's examples)
    tokens: int = 0              # what the incumbent used on the judged lines (an optimization)
    blank: bool = False          # the tool with nothing to work on: what it prints then (a usage line, "no such file") is no evidence of its work


def _unnamed(line, out, name):
    """The output with the words of the command line (not the tool's name) taken out: "t: a.txt: no such file" is the same complaint whatever the file."""
    for w in {w.strip('"') for w in line.split()} - {"", name}:
        out = re.sub(rf"(?<!\w){re.escape(w)}(?!\w)", "@", out)
    return out.strip()


class _Cancelled(Exception):
    pass


def _same(got, want, exact):
    return got == want if exact else got.rstrip("\n") == want.rstrip("\n")


def _step(rt, line, cancel):
    if cancel.is_set():
        raise _Cancelled
    res = rt.run(line)
    if res.get("aborted") == "cancelled":
        raise _Cancelled
    return res


def _play(rt, cases, cancel):
    """Yield (case, outs) for each case in order: outs is None when the folder is gone or the lines cannot run, else (text, tokens, usable) for
    each judged line; a line that was aborted or names a missing command is not usable."""
    for c in cases:
        try:
            if c.cwd is not None:
                gone = _step(rt, "cd " + quote(c.cwd), cancel)
                if gone["text"].strip() or gone["aborted"] or gone["missing"]:
                    yield c, None
                    continue
            res = [_step(rt, line, cancel) for line in c.lines]
        except ValueError:   # a line the kernel would refuse
            yield c, None
            continue
        yield c, [(res[i]["text"], res[i]["tokens"], not (res[i]["aborted"] or res[i]["missing"])) for i in c.judged]


def _reads_first(cases, quiet):
    """Cases whose lines only read go first, so no case depends on what another one changed and the live check can run them; the order
    is the same for every candidate."""
    cases.sort(key=lambda c: any(changes_state(ln, quiet) for ln in c.lines))


def _mismatch(case, outs):
    """What differs between what a case printed and what it should, or None. May hold the user's text: shown, never stored."""
    if outs is None:
        return "the folder or the line is not there"
    for line, (text, _, usable), want in zip((case.lines[i] for i in case.judged), outs, case.want):
        if not usable:
            return f"{line!r} did not finish or ran a command that is missing"
        if not _same(text, want, case.exact):
            return f"{line!r} printed {text[:80]!r}, wanted {want[:80]!r}"
    return None


@contextmanager
def _watching(rt, cancel):
    """While in the block, a cancel also stops the runtime's own turn: it checks `cancel` only between its steps."""
    done = threading.Event()

    def watch():
        while not done.wait(0.05):
            if cancel.is_set():
                rt.cancel()
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        yield rt
    finally:
        done.set()
        t.join()


@contextmanager
def _trial(shadow, cancel):
    rt = shadow.open()
    try:
        with _watching(rt, cancel):
            yield rt
    finally:
        rt.close()


def _bare(e):
    """A journal entry without its generation, which is only its position."""
    return {k: v for k, v in e.items() if k != "generation"}


def _same_entries(a, b):
    return [_bare(e) for e in a] == [_bare(e) for e in b]


def _put(entries, name, entry):
    """The journal with the live entry of `name` (its first: the kernel runs the first splice of a name) replaced by `entry`, or, when `entry`
    is None, every entry of that name removed."""
    if entry is None:
        return [e for e in entries if e.get("name") != name]
    first = next(i for i, e in enumerate(entries) if e.get("name") == name)
    return [entry if i == first else e for i, e in enumerate(entries)]


def _digest(source):
    return hashlib.sha256(source.encode()).hexdigest()[:12]


def _norm(source):
    return "\n".join(ln.rstrip() for ln in source.strip().splitlines())


def _code(answer):
    """The Tiny C in a brain's answer: the source of a build action (the cockpit's own answer format, which the system prompt teaches), its first
    fenced block, else the whole answer when it looks like code, else None."""
    try:
        built = next((a.args["source"] for a in parse_reply(answer).actions if a.kind == "build"), None)
    except ActionError:
        built = None
    if built:
        return built.strip("\n") + "\n"
    blocks = _FENCE.findall(answer)
    text = (blocks[0] if blocks else answer).strip("\n")
    return text + "\n" if text.strip() and "{" in text and "(" in text else None


@dataclass
class _Cand:
    brain: object
    seconds: float = 0.0
    verdict: str = "brain"
    why: str = ""
    detail: str = ""
    noted: str = ""         # what the scorecard keeps instead of `why` when `why` may hold the user's text (a mismatch of the live check)
    tokens: int | None = None
    source: str = ""
    entry: dict | None = field(default=None, repr=False)

    @property
    def digest(self):
        return _digest(self.source) if self.source else ""

    def row(self):
        return {"brain": self.brain.name, "verdict": self.verdict, "why": self.why, "tokens": self.tokens, "digest": self.digest,
                "seconds": round(self.seconds, 2), "detail": self.detail}


class Evolution:
    """The arena of one state dir. note: what the user should know about evo.tmk after a recovery, else "". `system()` gives the Tiny C
    description a brain is told (tmk.cockpit.SYSTEM filled in); `trace` is a tmk.trace.Trace; `router` a tmk.brains.Router; `gate` the
    tmk.gate.Gate every brain call goes through (the policy, the day's calls, the secret check)."""

    def __init__(self, runtime, brains, router, trace, state, base_abi, system, gate=None):
        self.rt, self.brains, self.router, self.trace, self._system = runtime, list(brains), router, trace, system
        self.gate = gate or Gate()     # the dev profile: there is no ungated way to ask a brain
        self._file = JsonLayer(state, NAME, LayerType.EVO, base_abi, _valid, _empty, SUMMARY, installed)
        self._doc, self.note = self._file.load()
        self._busy = threading.Lock()
        self._settle()

    # -------------------------------------------------------------- run
    def run(self, request, cancel, status=None) -> Result:
        """One round. `cancel` is a threading.Event, `status(text)` is told what is going on. Never raises for a brain, a build or a case."""
        if not self._busy.acquire(blocking=False):
            return self._no("an evolution is running already")
        try:
            return self._run(request, cancel, status or (lambda _: None))
        except _Cancelled:
            return self._no("cancelled", "Evolution cancelled: nothing was changed.")
        finally:
            self._busy.release()

    @staticmethod
    def _no(why, text=None, cands=()):
        return Result(False, [c.row() for c in cands], why, text or why)

    def _refusal(self, request, snap):
        """(None, incumbent entry or None) when the request may run, else (why, None)."""
        name, rt = request.name, self.rt
        if name in RESERVED:
            return f"{name} is reserved and is never changed", None
        if name in rt.writers():
            return (f"{name} can change files, and :evolve compares only what a tool prints and what it costs: a version that no longer wrote "
                    "the file, or wrote or removed another one, would win. Rewrite it yourself with :compile, or ask a brain to rebuild it"), None
        entry = next((e for e in snap if e.get("name") == name and e.get("kind", "text") in ("text", "tas")), None)
        if request.task:
            if name in rt.commands():
                return (f"{name} is already a command; :evolve {name} makes a grown tool cheaper" if entry else f"{name} is a base command and is never "
                        "replaced"), None
            return None, None
        if entry is None:
            return (f"{name} is a base command, not a grown tool" if name in rt.commands() else f"there is no grown tool called {name}"), None
        if "pack" in entry:
            return f"{name} comes from the pack {entry['pack']}: a pack's tools are never evolved", None
        if not entry.get("source"):
            return f"{name} was built without its Tiny C source kept (an older tool, or assembled by hand), so it cannot be evolved", None
        if entry.get("web"):
            return (f"{name} was built from text that came from the web (a page shaped it and you approved it, or you compiled a file from the web): "
                    "its source is never put in front of a brain. Rewrite it yourself, or remove it"), None
        return None, entry

    def _run(self, request, cancel, say):
        name, rt = request.name, self.rt
        snap = rt.tool_entries()
        why, incumbent = self._refusal(request, snap)
        if why:
            return self._no(why)
        if not self.brains:
            return self._no("there is no brain to ask: add one to the brain registry")
        cases = [_Case([cmd], [0], want=[out], exact=False) for cmd, out in request.examples]
        _reads_first(cases, (name,))
        base = 0
        if incumbent:
            cases, web = self._trace_cases(name)
            if not cases:
                return self._no(web or "nothing in the trace shows how this tool is used, so there is nothing to check a change against; use it, then try again")
            base, why = self._measure(name, cases, cancel, say)   # before the brains: what cannot be judged costs no paid call
            if why:
                return self._no(why)
        cands = self._ask(request, incumbent, cancel, say)
        todo = [c for c in cands if c.verdict != "brain"]
        if todo:
            try:
                with Shadow(rt) as sh:
                    self._judge(sh, request, incumbent, todo, cases, base, cancel, say)
            except (RuntimeError, OSError) as e:   # the session cannot be copied, or an engine would not start
                return self._no(f"a trial copy of the session could not be made or run ({e})", cands=cands)
        winner = min((c for c in cands if c.verdict == "won"), key=lambda c: c.tokens, default=None)   # min keeps the first of equal ones
        for c in cands:
            if c.verdict == "won" and c is not winner:
                c.verdict = "lost"
        run = self._new_run(request, incumbent, cands)
        promoted, why = (False, "no candidate was both right and cheaper" if todo else "no brain gave a usable program") if winner is None else self._promote(run, request, incumbent, snap, winner, cases, cancel, say)
        if not promoted and winner is not None:
            winner.why, winner.noted = why, "its version won the trial but was not installed"
        self._record(run, cands)
        return Result(promoted, [c.row() for c in cands], why, self._text(request, incumbent, cands, base, winner if promoted else None, why))

    # -------------------------------------------------------------- asking
    def _prompt(self, request, incumbent):
        n = request.name
        cost = ("What costs tokens: about 5 for every instruction that runs, about 240 for a byte read with getc or getchar, and at every start the "
                "zeroing of all arrays, so a big buffer is dear. ")
        how = (f"It is judged on cases you do not see, by the tokens it uses (fewer is better) and by its output, which must be the same as the "
               f"current one's on every case: a version that differs on one is thrown away. Keep the function name {n}. ")
        if incumbent:
            return (f"Rewrite the Tiny C tool {n} so it prints exactly what it prints now but uses fewer tokens: fewer loop passes, no repeated work, "
                    f"fewer output calls. {cost}{how}Current source:\n```c\n{incumbent['source']}\n```\nAnswer with the complete new source in one ```c block.")
        cmd, out = request.examples[0]    # shows the output format; the other examples stay hidden, so a program that only knows this one loses
        return (f"Write a new Tiny C tool named {n}: {request.task}\nExample: the line `{cmd}` must print exactly:\n{out}\nIt is checked on that and on "
                f"cases you do not see, so solve the task, not the example, and print nothing else. The function is named {n}. "
                "Answer with the complete source in one ```c block.")

    def _ask(self, request, incumbent, cancel, say):
        """Every brain at the same time. A brain that fails, answers nothing, answers without code, or returns the current source is a verdict."""
        prompt, system = self._prompt(request, incumbent), self._system()
        cands = [_Cand(b) for b in self.brains[:MAX_CANDIDATES]]
        say(f"asking {len(cands)} brain(s): " + ", ".join(c.brain.name for c in cands))

        def work(c):
            t0 = time.monotonic()
            try:
                answer = self.gate.ask(c.brain, system, prompt, _code, (), cancel, label="evolve")     # the source comes back with its secrets put in
            except (BrainError, P.Denied) as e:
                c.why = self.gate.scrub(e)       # a CLI may echo what it was sent
            except Exception as e:  # noqa: BLE001  (a defective brain must not stop the others; its message may hold anything)
                c.why = f"{c.brain.name}: failed ({type(e).__name__})"
            else:
                c.source = answer.value or ""
                c.why = "" if c.source else f"{c.brain.name}: " + ("empty answer" if not answer.raw.strip() else "the answer holds no code")
            c.seconds = time.monotonic() - t0
            if c.source and incumbent and _norm(c.source) == _norm(incumbent["source"]):
                c.source, c.why = "", f"{c.brain.name}: returned the current source unchanged"

        threads = [threading.Thread(target=work, args=(c,), daemon=True) for c in cands]
        for t in threads:
            t.start()
        stop = None
        while any(t.is_alive() for t in threads):
            if cancel.is_set():
                stop = stop or time.monotonic() + GRACE
                if time.monotonic() > stop:
                    break
            time.sleep(0.01)
        if cancel.is_set():
            raise _Cancelled
        for c in cands:
            c.verdict = "brain" if not c.source else "lost"   # "lost" until a case says otherwise
        return cands

    # -------------------------------------------------------------- cases
    def _trace_cases(self, name):
        """(the cases, why some were left out): the commands of the trace that ran the tool, each with the lines before the last use (they set the
        files up), most recent last. Left out: a record that web text shaped (its trust is under MODEL) and a case whose lines read a file
        labelled as from the web: what the tool printed on such a file would become what a candidate must print."""
        out, seen, web = [], set(), ""
        for r in self.trace.using(name):
            used = [i for i, ln in enumerate(r["cmds"]) if calls([ln], name)]
            key = (r["cwd"], tuple(r["cmds"][:used[-1] + 1])) if used else None
            if key and key not in seen and r["trust"] >= MODEL:
                seen.add(key)
                if why := self._web_read(key[1], r["cwd"]):
                    web = web or why
                else:
                    out.append(_Case(list(key[1]), used, cwd=r["cwd"]))
        out = out[-MAX_TRACE_CASES:]
        return out, ("" if out else web and f"every use of the tool in the trace reads a file that came from the web, so none can check a change ({web})")

    def _web_read(self, lines, cwd):
        """Why a kernel line of `lines` reads text from the web (the gate's own words, naming the file), or ''."""
        tools = tuple(self.rt.tools())
        for line in lines:
            fx = P.line_effects(line, cwd if cwd.startswith("/") else "/", tools)
            if self.gate.read_trust(fx) < Trust.MODEL:
                return self.gate.read_cause(fx) or "a page was read"
        return ""

    def _own_cases(self, rt, name, cases):
        """The tool on the user's own small files and on standard input, then with no arguments, each from the folder the session is in."""
        home, found = rt.cwd(), []
        for d in dict.fromkeys([home, *(c.cwd for c in cases if c.cwd)]):
            try:
                found += [f"{d.rstrip('/')}/{e['name']}" for e in rt.details(d) if e["type"] == "file" and 0 < e["size"] <= FILE_MAX]
            except (OSError, RuntimeError, ValueError):      # a missing folder, or one the policy does not let a line read
                continue
        found = [f for f in found if not self._web_read([f"cat {quote(f)}"], "/")]     # a file from the web is no evidence either
        files = [quote(f) for f in found[:MAX_FILE_CASES]]
        own = [f"{name} {f}" for f in files] + ([f"cat {files[0]} | {name}"] if files else [])
        return [_Case([ln], [0], cwd=home) for ln in own] + [_Case([ln], [0], cwd=home, blank=True) for ln in (name, f"{name} {MISSING}")]

    def _measure(self, name, cases, cancel, say):
        """(what the current version costs on the cases, "") or (0, why not): a trial copy that cannot be made, no case that is evidence, or
        expected outputs that a program printing one constant text would match (the cases would not reject it)."""
        try:
            with Shadow(self.rt) as sh:
                base = self._baseline(sh, name, cases, cancel, say)
        except (RuntimeError, OSError) as e:
            return 0, f"a trial copy of the session could not be made or run ({e})"
        if base is None:
            return 0, "the current version gave no usable answer on any case, so a new one cannot be judged"
        told = [(_unnamed(c.lines[i], w, name), c.blank) for c in cases if c.want is not None for i, w in zip(c.judged, c.want)]
        idle = {shape for shape, blank in told if blank}
        if len({shape for shape, _ in told} - idle - {""}) < 2:
            return 0, (f"the current {name} prints nothing, the same text, or only what it prints for a missing file, on every case it can be tried on (a use "
                       f"that sends its output into a file prints nothing), so a program that prints that one text would pass: use {name} on files with different content, "
                       "with its output on the screen, then try again")
        return base, ""

    def _baseline(self, sh, name, cases, cancel, say):
        """Run the cases on a copy that has the current tool: their outputs are what is wanted and their tokens what must be beaten (the sum).
        None when no case of the trace is evidence: a case it cannot run, or where the tool was aborted or is missing, is none."""
        say("measuring the current version")
        anchors, total = list(cases), 0
        with _trial(sh, cancel) as rt:
            cases += self._own_cases(rt, name, cases)
            _reads_first(cases, (name,))
            for c, outs in _play(rt, cases, cancel):
                if outs is not None and all(ok for *_, ok in outs):
                    c.want, c.tokens = [t for t, *_ in outs], sum(n for _, n, _ in outs)
                    total += c.tokens
        return total if any(c.want is not None for c in anchors) else None

    # -------------------------------------------------------------- judging
    def _judge(self, sh, request, incumbent, todo, cases, base, cancel, say):
        seen = {}
        for n, c in enumerate(todo, 1):
            if cancel.is_set():
                raise _Cancelled
            if c.digest in seen:   # two brains gave the same program: the first one's result stands
                c.verdict, c.why, c.detail, c.tokens, c.entry = (seen[c.digest].verdict, seen[c.digest].why, seen[c.digest].detail,
                                                                  seen[c.digest].tokens, seen[c.digest].entry)
                continue
            say(f"trying {c.brain.name}'s version ({n} of {len(todo)})")
            self._try(sh, request, incumbent, c, cases, base, cancel)
            seen[c.digest] = c

    def _try(self, sh, request, incumbent, c, cases, base, cancel):
        name, step = request.name, "build"
        try:
            with _trial(sh, cancel) as rt:
                if incumbent:   # build() cannot replace a grown tool: the copy starts without it
                    swap = rt.swap_tools([e for e in rt.tool_entries() if e.get("name") != name])
                    if not swap["ok"]:
                        return self._fail(c, "build", f"the trial copy could not drop the old version: {swap['error']}")
                built = rt.build(name, c.source, self._usage(request, incumbent), by=f"brain:{c.brain.name}")
                if cancel.is_set() or built.get("aborted") == "cancelled":
                    raise _Cancelled
                if not built["ok"]:
                    return self._fail(c, "build", f"{built['stage']}: {built['error']}")
                c.entry = next((e for e in reversed(rt.tool_entries()) if e.get("name") == name), None)
                if c.entry is None:
                    return self._fail(c, "build", "the build left no tool of that name")
                if name in rt.writers():      # the trial copy's reading of the new frame: a tool that cannot change files never becomes one that can (the live one is no writer: refused above)
                    return self._fail(c, "build", "the version can change files, and " + ("the tool it replaces cannot" if incumbent else "a new tool is not built here"))
                step, tokens = "output", 0
                for k, (case, outs) in enumerate(_play(rt, cases, cancel), 1):
                    if case.want is None:
                        continue
                    bad = _mismatch(case, outs)
                    if bad:
                        return self._fail(c, "output", f"output differs on case {k} of {len(cases)}", bad)
                    tokens += sum(n for _, n, _ in outs)
        except (RuntimeError, OSError, EOFError) as e:
            return self._fail(c, step, f"the trial copy failed ({type(e).__name__})")
        c.tokens = tokens
        if incumbent and tokens * 100 > base * (100 - SAVING):
            return self._fail(c, "benchmark", f"{tokens} tokens against {base}: less than {SAVING}% saved")
        c.verdict, c.why = "won", ""

    @staticmethod
    def _usage(request, incumbent):
        """The usage the manifest of user-code.tmk tells for the tool: an evolution keeps the one of the tool it replaces; a new tool has its
        name alone (a line the user typed as an example stays out of evo.tmk and of every manifest)."""
        usage = (incumbent or {}).get("usage")
        return usage if usage_ok(request.name, usage) else request.name

    @staticmethod
    def _fail(c, verdict, why, detail=""):
        c.verdict, c.why, c.detail = verdict, why, detail

    # -------------------------------------------------------------- promoting
    def _promote(self, run, request, incumbent, snap, winner, cases, cancel, say):
        """(True, "") after the winner is installed and the live tools answered the cases the same; else (False, why) with every file as it was.
        The run is in evo.tmk before anything is installed, and stays there when putting the old version back fails, so :devolve has it."""
        rt, name = self.rt, request.name
        if cancel.is_set():
            raise _Cancelled
        live = rt.tool_entries()
        if not _same_entries(live, snap):
            return False, "your tools changed while the brains were working, so nothing was installed"
        new = _put(live, name, winner.entry) if incumbent else [*live, winner.entry]
        run.update(promoted=True, pending=True, after=winner.entry)
        self._doc["runs"].append(run)
        self._trim()
        if err := self._write():
            self._withdraw(run)
            return False, f"the record of this evolution could not be written ({err}), so nothing was installed"
        say(f"installing {winner.brain.name}'s version")
        try:
            res = rt.swap_tools(new, by=f"brain:{winner.brain.name}", reason=f"{'evolved' if incumbent else 'wrote'} the tool {name}")
        except Exception as e:  # noqa: BLE001  (it may have gone in before it failed: the journal says)
            res = {"ok": self._holds(run), "error": f"{type(e).__name__}: {e}"[:200]}
        if not res["ok"]:
            self._withdraw(run)
            return False, f"the new version could not be installed ({res['error']}); the old one is as it was"
        run["after"] = winner.entry = self._live_entry(name) or winner.entry   # as the live journal numbers it: what undo compares with
        try:
            bad = self._live_check(name, cases, cancel)
        except _Cancelled:
            bad = "cancelled"
        except Exception as e:  # noqa: BLE001  (an engine that dies or a runtime that fails in the check is a failed check)
            bad = f"the check itself failed ({type(e).__name__})"
        if bad is None:
            run["pending"] = False
            return True, ""
        try:
            back = rt.swap_tools(live, reason=f"put the tool {name} back after a failed check")
        except Exception as e:  # noqa: BLE001
            back = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
        if back["ok"]:
            self._withdraw(run)
        else:
            run.update(pending=False, unchecked=True)   # the new version stays in: :devolve has it
        gave = "cancelled while checking" if bad == "cancelled" else f"the live tools did not answer like the trial ({bad})"
        return False, f"{gave}; " + ("the old version was put back" if back["ok"] else f"PUTTING THE OLD VERSION BACK FAILED ({back['error']}): run :devolve {name}")

    def _live_entry(self, name):
        """The entry of the tool that is live: the kernel runs the first splice of a name."""
        return next((e for e in self.rt.tool_entries() if e.get("name") == name), None)

    def _holds(self, run):
        """True when the live journal has the version a run installs."""
        entry = self._live_entry(run["tool"])
        return entry is not None and run["after"] is not None and _bare(entry) == _bare(run["after"])

    @staticmethod
    def _withdraw(run):
        run.update(promoted=False, pending=False, unchecked=False, after=None)

    def _settle(self):
        """A run still pending was cut off by a kill: it is an undoable promotion when the live journal holds its version (it was not fully
        checked), else it never happened."""
        runs = [r for r in self._doc["runs"] if r["pending"]]
        if not runs:
            return
        notes = []
        for r in runs:
            try:
                installed = self._holds(r)
            except (OSError, ValueError):   # the journal cannot be read: the next start tries again
                continue
            r["pending"] = False
            if installed:
                r["unchecked"] = True
                notes.append(f"{r['tool']}: an evolution was installed but the program stopped before it was checked; :devolve {r['tool']} puts the old version back")
            else:
                self._withdraw(r)
        self.note = " ".join(filter(None, [self.note, *notes]))
        self._save()

    def _live_check(self, name, cases, cancel):
        """The cases that only read, on the live runtime (none that changes a file, whatever runs it, a set-up line too). The first difference, or None."""
        rt = self.rt
        if name not in rt.tools():
            return f"{name} is not among the tools"
        home, quiet = rt.cwd(), (name,)
        try:
            with _watching(rt, cancel):
                for c in cases:
                    if c.want is None or any(changes_state(ln, quiet) for ln in c.lines):
                        continue
                    for case, outs in _play(rt, [c], cancel):
                        if outs is not None and (bad := _mismatch(case, outs)):
                            return bad
        finally:
            if rt.cwd() != home:
                rt.run("cd " + quote(home))
        return None

    # -------------------------------------------------------------- lineage
    def _new_run(self, request, incumbent, cands):
        number = max((r["run"] for r in self._doc["runs"]), default=0) + 1
        return {"run": number, "time": int(time.time()), "tool": request.name, "new": incumbent is None, "promoted": False, "undone": False,
                "pending": False, "unchecked": False, "before": incumbent, "after": None,
                "candidates": [{k: c.row()[k] for k in ("brain", "digest", "tokens", "verdict")} for c in cands]}

    def _record(self, run, cands):
        for c in cands:   # every candidate is on the scorecard: a pass is a program that gave the right output
            self.router.record(c.brain, TASK, c.verdict in ("won", "lost", "benchmark"), c.seconds, c.noted or c.why or c.verdict)
        if run not in self._doc["runs"]:
            self._doc["runs"].append(run)
        self._trim()
        self._save()

    def _trim(self):
        runs = self._doc["runs"]
        del runs[:-MAX_RUNS]
        kept, size = 0, 0
        for r in reversed(runs):   # the entries stay only on the newest promotions that are still in force, and while they fit
            if r["pending"]:       # being installed: its entries are what the next start needs
                continue
            if r["promoted"] and not r["undone"] and kept < KEEP_ENTRIES:
                size += len(repr((r["before"], r["after"])))
                if size <= MAX_ENTRY_BYTES:
                    kept += 1
                    continue
            r["before"] = r["after"] = None

    def _write(self):
        """None, or what went wrong writing evo.tmk."""
        try:
            self._file.save(self._doc)
        except (OSError, ValueError) as e:
            return type(e).__name__

    def _save(self):
        if err := self._write():
            self.note = f"{NAME} could not be written ({err}): the record of this round is kept until you quit"

    # -------------------------------------------------------------- undo and tables
    def undo(self, name=None) -> str:
        """Put back the tool as it was before its latest promotion (the latest of all, or of `name`). Only that tool changes."""
        if not self._busy.acquire(blocking=False):
            return "an evolution is running: wait for it, or cancel it"
        try:
            run = next((r for r in reversed(self._doc["runs"]) if r["promoted"] and not r["undone"] and (name is None or r["tool"] == name)), None)
            if run is None:
                return f"no evolution of {name} to undo" if name else "no evolution to undo"
            tool = run["tool"]
            if run["after"] is None:
                return f"{tool}: the record of that evolution is too old to put back (only the last {KEEP_ENTRIES} are kept)"
            live = self.rt.tool_entries()
            now = next((e for e in live if e.get("name") == tool), None)   # the first of a name is the one the kernel runs
            if now is None or not _same_entries([now], [run["after"]]):
                return f"{tool} is not the version that evolution installed any more (it was changed since), so it was not touched"
            new = _put(live, tool, run["before"])
            res = self.rt.swap_tools(new, by="user", reason=f"put the tool {tool} back")
            if not res["ok"]:
                return f"{tool} could not be put back ({res['error']}); it is as it was"
            removed = run["before"] is None
            run["undone"] = True
            self._trim()
            self._save()
            return f"{tool} " + ("is removed again" if removed else f"is back as it was before evolution run {run['run']}")
        finally:
            self._busy.release()

    def rows(self):
        """One row per candidate, newest run first: run, time, tool, brain, verdict, tokens, digest, promoted (it won and was installed), undone,
        unchecked (installed, but the program stopped before its check ended, or putting the old one back failed)."""
        return [{"run": r["run"], "time": r["time"], "tool": r["tool"], "brain": c["brain"], "verdict": c["verdict"], "tokens": c["tokens"],
                 "digest": c["digest"], "promoted": r["promoted"] and c["verdict"] == "won", "undone": r["undone"], "unchecked": r["unchecked"]}
                for r in reversed(self._doc["runs"]) for c in r["candidates"]]

    # -------------------------------------------------------------- words
    @staticmethod
    def _text(request, incumbent, cands, base, winner, why):
        lines = [f"Evolution of {request.name} ({'cheaper' if incumbent else 'new tool'}):"]
        for c in cands:
            cost = ""
            if c.tokens is not None:
                cost = f", {c.tokens:,} tokens"
                if base and c.verdict in ("won", "lost"):
                    cost += f" ({100 - c.tokens * 100 // base}% fewer than {base:,})"
            note = f" - {c.why}" if c.why and c.verdict not in ("won", "lost") else ""
            lines.append(f"  {c.brain.name}: {c.verdict}{cost}{note}" + (f" ({c.detail})" if c.detail else ""))
        if winner:
            lines.append(f"{winner.brain.name}'s version of {request.name} is installed. :devolve {request.name} {'puts the old one back' if not request.task else 'removes it'}.")
        else:
            lines.append(f"Nothing was installed: {why}.")
        return "\n".join(lines)
