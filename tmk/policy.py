"""The profile that limits a brain (Issue #15): which ramfs files its shell lines may read and write, which hosts it may fetch, whether it
may grow tools, and what a turn and a day may cost. policy.tmk (layer POLICY, written by manifest.commit) holds the profile of a state dir.

  Policy           frozen; `narrow(other)` is never wider than either side, `effective(p)` = CEILING.narrow(p)
  PROFILES         dev (what tmk-os does today), strict, offline
  mount / load     write policy.tmk with one `limit` capability per field / read it back: missing = dev, damaged = strict and a note
  line_effects     what a typed line reads and writes, found WITHOUT running it, by parsing it as kernel/microkernel.c does
  check_line       Denied when the effects are not inside the policy
  Spend            brain calls and cost of the UTC day, counted before the call, in the document store; a second one counts what the OS calls by itself

The check is static and runs before the kernel sees the line, so the parser below is a port of the kernel's, not of bash: run_script
splits at ';' and newline and run_chain at `&&` and `||` (the host cannot know a status: every part is judged as if it ran, and the one after an operator
may not, so the shell may still be where the part before it left it), run_line makes words (a `"` or `'` opens a quote anywhere in a word and the word goes on after its closing quote, as in sh: `'my file'.txt` is one word; '#' starts a comment
only at a word start and hides an operator after it, a single '&' is a blank), '>' '>>' '<' take the next word, every word reaches its command (a line is at most LINE_MAX bytes, and that is the only bound on its stages: the kernel has room for as many as a line holds),
stages run one after another so a `cd` in stage 1 moves stage 2. A part of a segment (between `&&` and `||`) that the kernel cannot hold (more than
LINE_MAX bytes) or cannot carry out as written (an empty stage, a redirect with no file name, or a second `>` or `<`) it refuses when its turn comes,
before any of that part's stages runs or opens (the parts before it have run): `_parse` says so (`refused`, the kernel's message) and the part has no effects. A typed line over LINE_MAX bytes is refused whole;
`line_effects` still calls it opaque, since only the host's count of its bytes says it is too long.
Paths are resolved as namei() does: '.' and '..' and '//' are lexical, '..' stops at the root. A path that
walks through something missing makes the operation fail, so the lexical result is always a superset of what can really change.
`ls`, `stat` and `cd` only look: their paths are `Effects.listed`, not `reads` (a scope binds both, a label taints only what is read).
What cannot be known is said, never guessed: `opaque` (a line the model does not cover) is refused under a narrow scope, a grown tool
`opens` any path (a scope treats that as a read of "/", a label hears of each file it really opens: `gate.Watch.read`) (and, when its frame opens a file for writing, removes or moves one, writes "anywhere": `Effects.writer`), a command the kernel does not have may be grown by the evolver and counts as code.

Not covered here (the wiring in tmk/gate.py decides): the host-side `curl`, which the cockpit answers before the kernel sees it."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, fields, replace

from .kernel import (
    BASE_HELP,
    builtin_names,
    kernel_defines,
    segment_spans,
    shell_segments,
    unclosed_quote,
)
from .layers import MAGIC, LayerError, LayerType, read_layer, unique_suffix
from .manifest import (
    NAME_MAX,
    SUMMARY_MAX,
    TEXT_MAX,
    Capability,
    Change,
    body_digest,
    commit,
    describe,
)

POLICY_FILE = "policy.tmk"
VERSION = 1
MAX_BODY = 64 * 1024
NETS = ("off", "allowlist", "public")     # narrowest first
SELF_CALLS_MAX = 1000         # calls a UTC day that `self_calls` may be (and the ceiling of this build): more is a typing mistake

_K = kernel_defines()
ARGCAP = _K["ARGCAP"]
NO_FILE, EMPTY_STAGE = "redirect with no file name", "empty pipe stage"      # the kernel's words (run_line)
LINE_MAX = ARGCAP - 1                     # bytes of a line the kernel reads whole (lbuf, run_line); a longer one it refuses
UNCLOSED = "unclosed quote"      # the kernel's word (run_script)
TOO_LONG = f"line too long ({LINE_MAX} bytes at most)"
MAXPLACES = 16                            # places the shell may stand after a chain of cds that may fail


class PolicyError(ValueError):
    """A profile that is malformed or unknown."""


class Denied(Exception):
    """The policy does not allow it; the message says what and why, in plain words."""


# ---------------------------------------------------------------- the profile

def _line(what, value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise PolicyError(f"{what} must be one printable line of 1 to {limit} characters")
    return value


def norm(path, cwd="/"):
    """The absolute path namei() reaches: '.', '' and '//' vanish, '..' pops one folder and stops at the root."""
    parts = [] if path.startswith("/") else [p for p in cwd.split("/") if p]
    for p in path.split("/"):
        if p == "..":
            if parts:
                parts.pop()
        elif p not in ("", "."):
            parts.append(p)
    return "/" + "/".join(parts)


def inside(path, root):
    """`path` is `root` or lies under it (both normalised)."""
    return root == "/" or path == root or path.startswith(root + "/")


def in_scope(path, scope):
    return any(inside(path, root) for root in scope)


def _scope(what, value):
    """A sorted tuple of normalised absolute folders, none inside another. '.' and '..' are refused, not resolved: a scope that
    says '..' is a mistake the owner should see."""
    if isinstance(value, str) or not isinstance(value, (list, tuple)) or len(value) > 64:
        raise PolicyError(f"{what} must be a list of at most 64 folders")
    roots = set()
    for p in value:
        if not isinstance(p, str) or not p.startswith("/") or not p.isprintable() or len(p) > TEXT_MAX \
                or any(c in (".", "..") for c in p.split("/")):
            raise PolicyError(f"{what}: {p!r} is not an absolute folder (no '.' or '..', at most {TEXT_MAX} characters)")
        roots.add(norm(p))
    return tuple(sorted(r for r in roots if not any(o != r and inside(r, o) for o in roots)))


def _host(value):
    h = value.lower().rstrip(".") if isinstance(value, str) else ""
    return h if re.fullmatch(r"[a-z0-9][a-z0-9.:-]{0,252}", h) else None


def _flag(what, value):
    if type(value) is not bool:
        raise PolicyError(f"{what} must be true or false")
    return value


def _limit(what, value, floor, whole):
    """None (no limit) or a number of at least `floor`."""
    if value is None:
        return None
    ok = type(value) is int if whole else type(value) in (int, float) and math.isfinite(value)
    if not ok or value < floor:
        raise PolicyError(f"{what} must be empty or {'a whole number' if whole else 'a number'} of at least {floor}")
    return value if whole else float(value)


QUOTAS = ("fs_bytes", "fs_files")      # the optional fields: a policy with no limit on them is written as it always was
OPTIONAL = (*QUOTAS, "self_calls")    # a policy.tmk of before has no `self_calls`: it reads as 0, nothing called by itself


@dataclass(frozen=True)
class Policy:
    name: str
    summary: str
    read: tuple[str, ...]       # ramfs folders a brain's shell lines may read ("/" = all)
    write: tuple[str, ...]      # ... may create, change or remove
    net: str                    # "public" (any host), "allowlist" (only `hosts`), "off"
    hosts: tuple[str, ...] | None   # the allowlist; None unless net is "allowlist" (None there = the hosts given with --net-allow)
    remote_brains: bool         # brains that send the prompt off this machine
    offload: bool               # batches on another machine
    build: bool                 # growing tools: tas, persist, tc-built tools, the evolver
    turn_tokens: int | None     # kernel tokens one turn may use
    brain_calls: int | None     # brain calls per UTC day
    brain_cost: float | None    # per UTC day, in the `cost` unit of the brain registry
    fs_bytes: int | None = None     # bytes the session's files may hold (None = no limit; absent from policy.tmk then, so older files stay as they are)
    fs_files: int | None = None     # files and folders the session may hold (the same)
    self_calls: int = 0         # calls per UTC day to a remote brain that nobody typed (the idle pass of sleep); 0 = none; absent from policy.tmk then

    def __post_init__(self):
        def put(k, v):
            object.__setattr__(self, k, v)
        put("name", _line("name", self.name, NAME_MAX))
        put("summary", _line("summary", self.summary, SUMMARY_MAX))
        put("read", _scope("read", self.read))
        put("write", _scope("write", self.write))
        if self.net not in NETS:
            raise PolicyError(f"net must be one of {', '.join(NETS)}")
        if self.net == "allowlist" and self.hosts is not None:
            if isinstance(self.hosts, str) or not isinstance(self.hosts, (list, tuple)) or len(self.hosts) > 256:
                raise PolicyError("hosts must be a list of at most 256 host names")
            hosts = [_host(h) for h in self.hosts]
            if None in hosts:
                raise PolicyError("hosts: each one must be a plain host name (no scheme, port, path or wildcard)")
            put("hosts", tuple(sorted(set(hosts))))
        elif self.net != "allowlist" and self.hosts is not None:
            raise PolicyError('hosts is only for net "allowlist"')
        for k in ("remote_brains", "offload", "build"):
            put(k, _flag(k, getattr(self, k)))
        put("turn_tokens", _limit("turn_tokens", self.turn_tokens, 1, True))
        put("brain_calls", _limit("brain_calls", self.brain_calls, 0, True))
        put("brain_cost", _limit("brain_cost", self.brain_cost, 0, False))
        put("fs_bytes", _limit("fs_bytes", self.fs_bytes, 0, True))
        put("fs_files", _limit("fs_files", self.fs_files, 0, True))
        put("self_calls", _limit("self_calls", 0 if self.self_calls is None else self.self_calls, 0, True))
        if self.self_calls > SELF_CALLS_MAX:
            raise PolicyError(f"self_calls must be at most {SELF_CALLS_MAX} a day")

    def narrow(self, other: Policy) -> Policy:
        """Never wider than either side, whichever order: scopes intersect, hosts intersect, switches are and-ed, limits take the
        smaller (None = no limit). Idempotent. The result is named after both."""
        net = min(self.net, other.net, key=NETS.index)
        hosts = None
        if net == "allowlist":
            hosts = [set(p.hosts) for p in (self, other) if p.net == "allowlist" and p.hosts is not None]
            hosts = tuple(set.intersection(*hosts)) if hosts else None
        return Policy(
            name=self.name if self.name == other.name else f"{self.name}+{other.name}"[:NAME_MAX],
            summary=f"the narrower of {self.name} and {other.name}"[:SUMMARY_MAX],
            read=_both(self.read, other.read), write=_both(self.write, other.write), net=net, hosts=hosts,
            remote_brains=self.remote_brains and other.remote_brains, offload=self.offload and other.offload,
            build=self.build and other.build, turn_tokens=_low(self.turn_tokens, other.turn_tokens),
            brain_calls=_low(self.brain_calls, other.brain_calls), brain_cost=_low(self.brain_cost, other.brain_cost),
            fs_bytes=_low(self.fs_bytes, other.fs_bytes), fs_files=_low(self.fs_files, other.fs_files),
            self_calls=min(self.self_calls, other.self_calls))

    def to_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self)
             if (f.name not in QUOTAS or getattr(self, f.name) is not None) and (f.name != "self_calls" or self.self_calls)}
        d.update(read=list(self.read), write=list(self.write), hosts=None if self.hosts is None else list(self.hosts), version=VERSION)
        return d

    @classmethod
    def from_dict(cls, d) -> Policy:
        """Strict: exactly the known keys, of the right types. A key this build does not know is a policy from a newer one."""
        want = {f.name for f in fields(cls) if f.name not in OPTIONAL} | {"version"}
        if not isinstance(d, dict):
            raise PolicyError("not a policy")
        d = {k: v for k, v in d.items() if k != "popouts"}      # a policy.tmk of an older build says how many pop-out windows (the desktop has none now): it still loads
        if set(d) - set(OPTIONAL) != want:      # the quotas and the self budget may be there or not
            extra, miss = sorted(set(d) - want - set(OPTIONAL)), sorted(want - set(d))
            raise PolicyError("; ".join(([f"unknown: {', '.join(extra)}"] if extra else [])
                                        + ([f"missing: {', '.join(miss)}"] if miss else [])))
        if d["version"] != VERSION or type(d["version"]) is not int:
            raise PolicyError(f"version {d['version']!r} (this build reads {VERSION})")
        return cls(**{k: v for k, v in d.items() if k != "version"})

    def body(self) -> bytes:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def from_body(cls, data: bytes) -> Policy:
        def pairs(items):
            if len({k for k, _ in items}) != len(items):
                raise PolicyError("a key appears twice")
            return dict(items)

        def bad(c):
            raise PolicyError(f"{c} is not a JSON value")
        try:
            if len(data) > MAX_BODY:
                raise PolicyError(f"more than {MAX_BODY} bytes")
            d = json.loads(bytes(data).decode(), object_pairs_hook=pairs, parse_constant=bad)
        except PolicyError:
            raise
        except (ValueError, RecursionError) as e:
            raise PolicyError(f"not JSON ({e})") from None
        return cls.from_dict(d)


def _both(a, b):
    """The folders both scopes allow: of two folders where one lies in the other, the inner one."""
    return tuple(sorted({x if inside(x, y) else y for x in a for y in b if inside(x, y) or inside(y, x)}))


def _low(a, b):
    return b if a is None else a if b is None else min(a, b)


_ALL = ("/",)
CEILING = Policy("ceiling", "the most this build allows: no limits", _ALL, _ALL, "public", None, True, True, True, None, None, None, self_calls=SELF_CALLS_MAX)
DEV = replace(CEILING, name="dev", summary="what tmk-os does today: everything on, nothing counted", self_calls=0)
STRICT = replace(
    CEILING, name="strict", summary="writes only /tmp /home /notes /memory, fetches only from the hosts of --net-allow, no building or offload",
    write=("/tmp", "/home", "/notes", "/memory"), net="allowlist", hosts=None, offload=False, build=False,
    turn_tokens=10_000_000, brain_calls=200, self_calls=0)
OFFLINE = replace(CEILING, name="offline", summary="nothing leaves this machine: no fetches, no remote brain, no offload",
                  net="off", remote_brains=False, offload=False, self_calls=0)
PROFILES = {p.name: p for p in (DEV, STRICT, OFFLINE)}


def effective(policy: Policy) -> Policy:
    """What is enforced for a profile: the ceiling of this build, narrowed by it."""
    return replace(CEILING.narrow(policy), name=policy.name, summary=policy.summary)


# ---------------------------------------------------------------- policy.tmk

_ABOUT = {
    "read": "ramfs folders a brain's shell lines may read", "write": "ramfs folders they may create, change or remove",
    "net": "which hosts a brain may fetch: public, allowlist or off", "hosts": "the hosts of an allowlist",
    "remote_brains": "brains that send the prompt off this machine", "offload": "batches on another machine",
    "build": "growing tools: tas, persist and the evolver", "turn_tokens": "kernel tokens one turn may use",
    "brain_calls": "brain calls a UTC day", "brain_cost": "brain cost a UTC day, in the registry's unit"}
_ABOUT_QUOTA = {"fs_bytes": "bytes the session's files may hold", "fs_files": "files and folders the session may hold",
                "self_calls": "calls a UTC day to a remote brain that the OS starts by itself (:budget)"}


def _text(value):
    if isinstance(value, (list, tuple)):
        value = " ".join(value) or "none"
    value = "no limit" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
    return value if len(value) <= 160 else value[:157] + "..."


def capabilities(policy: Policy) -> tuple[Capability, ...]:
    """One `limit` per field, the example is the value: `explain policy` shows the profile with no engine and no brain."""
    about = {**_ABOUT, **{k: a for k, a in _ABOUT_QUOTA.items() if getattr(policy, k) is not None and (k != "self_calls" or policy.self_calls)}}   # a limit that is not set (no self calls: 0) adds no row
    shown = {k: "the hosts of --net-allow" if k == "hosts" and policy.net == "allowlist" and policy.hosts is None else _text(getattr(policy, k))
             for k in about}
    return tuple(Capability("limit", k, f"{k}: {shown[k]}", a) for k, a in about.items())


def _path(state):
    return os.path.join(getattr(state, "path", state), POLICY_FILE)


def _spec(spec) -> Policy:
    """A Policy, a profile name, or a file: a TMK2 POLICY layer (another state dir's policy.tmk) or the JSON body itself."""
    if isinstance(spec, Policy):
        return spec
    if isinstance(spec, str) and spec in PROFILES:
        return PROFILES[spec]
    if not isinstance(spec, (str, os.PathLike)) or not os.path.isfile(spec):
        raise PolicyError(f"{spec!r} is not a profile ({', '.join(PROFILES)}) or a policy file")
    try:
        with open(spec, "rb") as f:
            data = f.read(MAX_BODY + 1)
    except OSError as e:
        raise PolicyError(f"cannot read {spec}: {e}") from None
    if data.startswith(MAGIC):
        try:
            return _read(spec)
        except LayerError as e:
            raise PolicyError(f"{spec}: {e}") from None
    return Policy.from_body(data)


def mount(state, spec, base_abi, said=None) -> Policy:
    """Make `spec` the policy of the state dir: policy.tmk with its manifest, by the user. PolicyError for an unknown or malformed
    spec, LayerError when the file cannot be written; the file is as it was then. A damaged policy.tmk (which load() reads as strict at
    every start) is COPIED aside, under another name, just before the atomic replace: it stays where it is until the new one is there, so
    a failure or a kill in between never leaves no file (which would read as dev). This mount is what ends the strict. `said`: the changelog line,
    when it is not "mounted NAME" (`:budget` rewrites the one profile)."""
    policy = _spec(spec)
    caps = capabilities(policy)
    path = _path(state)
    aside = []

    def keep_damaged():
        if os.path.lexists(path):
            try:
                _read(path)
            except (LayerError, PolicyError, OSError):
                aside.append(f"{path}.damaged-{unique_suffix()}")
                shutil.copy2(path, aside[0])
    try:
        commit(path, LayerType.POLICY, policy.body(), base_abi, Change("user", said or f"mounted {policy.name}", policy.summary, caps),
               names=[c.name for c in caps], before_write=keep_damaged)
    except OSError as e:
        for copy in aside:      # the replace failed: the damaged file is still there and the copy would be litter
            with contextlib.suppress(OSError):
                os.unlink(copy)
        raise LayerError(f"{POLICY_FILE} cannot be written ({e.strerror or e}); it is as it was") from None
    return policy


def _read(path) -> Policy:
    layer = read_layer(path, LayerType.POLICY)
    man = describe(layer)
    if man is None or man.body != body_digest(layer.payload):
        raise PolicyError("not written by a mount: no manifest, or one that does not describe the policy")
    return Policy.from_body(layer.payload)


def load(state) -> tuple[Policy, str | None]:
    """(policy, note). No policy.tmk = dev. A damaged one, an unknown key, a wrong type, a field of a newer build or a file that cannot
    be read = strict and a note, at every start: the file stays where it is until the owner mounts a policy (mount() sets it aside).
    Moving it away here made the second start dev: a policy nobody can read must not mean no policy."""
    path = _path(state)
    if not os.path.lexists(path):
        return DEV, None
    try:
        return _read(path), None
    except (LayerError, PolicyError, OSError) as e:
        why = e.strerror or e if isinstance(e, OSError) else e
        return STRICT, f"{POLICY_FILE} is damaged ({why}); using strict until you mount a policy"


# ---------------------------------------------------------------- reading a line as the kernel does

def _typed(text: str):
    """What the live shell reads of one typed line: control bytes except tab are dropped, and a line of more than LINE_MAX bytes is
    refused whole (here: cut at LINE_MAX, and the flag says so). Text of one char per byte (latin-1), and whether it was too long."""
    raw = bytes(b for b in text.encode("utf-8", "replace") if b >= 32 or b == 9)
    return raw[:LINE_MAX].decode("latin-1"), len(raw) > LINE_MAX


def _parse(seg):
    """kernel run_line on one segment: (stages, redir_in, redir_out, refused). stages = the argv of each stage (every word). refused: the
    message after "sh: " when the kernel refuses the segment before anything runs ("" when it does not); whatever else is returned is then
    not what happens. The kernel's checks, in its order: a quote that never closes (`run_script`); more than LINE_MAX bytes; at each `|` and each redirect, from the left, a redirect
    still waiting for its file name, a second `>` or `<`, an empty stage."""
    words, first = [], [0]       # first: where each stage starts in words
    pending, redir_in, redir_out = 0, None, None
    s, e = 0, len(seg)
    nothing = [], None, None
    if unclosed_quote(seg):       # run_script reads the quotes first: a segment with one that never closes is refused whole, a comment after a '#' included
        return *nothing, UNCLOSED
    if len(seg.lstrip(" ")) > LINE_MAX:       # run_script starts the line after its leading spaces
        return *nothing, TOO_LONG
    while s < e:
        ch = seg[s]
        if ch in " \t&":
            s += 1
        elif ch == "#":
            break
        elif ch == "|":
            if pending:
                return *nothing, NO_FILE
            if len(words) == first[-1]:
                return *nothing, EMPTY_STAGE
            first.append(len(words))
            s += 1
        elif ch in "<>":
            if pending:
                return *nothing, NO_FILE
            if (redir_out if ch == ">" else redir_in) is not None:
                return *nothing, f"more than one {ch} in a line"
            s += 1
            pending = 3 if ch == "<" else 1
            if ch == ">" and s < e and seg[s] == ">":
                s, pending = s + 1, 2
        else:
            w, quoted = [], ""      # the quote that is open: '"' has \" and \\ escapes, "'" has none; a quote opens anywhere in a word and the word goes on after its closing quote
            while s < e:
                d = seg[s]
                if quoted:
                    if d == quoted:
                        quoted = ""
                        s += 1
                        continue
                    if d == "\\" and quoted == '"' and s + 1 < e and seg[s + 1] in '"\\':
                        s += 1
                        d = seg[s]
                elif d in "\"'":
                    quoted = d
                    s += 1
                    continue
                elif d in " |><&\t":
                    break
                w.append(d)
                s += 1
            w = "".join(w)
            if pending == 3:
                redir_in = w
            elif pending:
                redir_out = w
            else:
                words.append(w)
            pending = 0
    if pending:
        return *nothing, NO_FILE
    if len(words) == first[-1]:       # the last stage has no word: nothing to run for a lone "> f" (it opens nothing), a refusal after a `|`
        return *nothing, EMPTY_STAGE if len(first) > 1 else ""
    return [words[a:b] for a, b in zip(first, [*first[1:], len(words)], strict=True)], redir_in, redir_out, ""


def refusal(line: str) -> str:
    """Why the kernel refuses a line before anything of it runs, as its message after "sh: " ("" when it does not): a line over LINE_MAX bytes,
    or a ';' part it cannot carry out as written (see `_parse`). The other parts of the line would still run."""
    for text in line.split("\n"):
        typed, cut = _typed(text)
        if why := TOO_LONG if cut else next((r for seg in shell_segments(typed) if (r := _parse(seg)[3])), ""):
            return why
    return ""


def _tc(a):
    """tc in.c [-n name] -o out: the last word that is not an option's value is the output; the source is argv[1]."""
    out, i = None, 1
    while i < len(a):
        if i + 1 < len(a) and a[i] in ("-o", "-n"):
            out = a[i + 1] if a[i] == "-o" else out
            i += 1
        else:
            out = a[i]
        i += 1
    return (a[:1], [out]) if out is not None else ((), ())


def _write(a):
    """write [-a] file hex: it writes only with exactly a file and the hex."""
    first = 1 if a[:1] == ["-a"] else 0
    return ((), [a[first]]) if len(a) == first + 2 else ((), ())


def _rm(a):
    """rm [-r] path...: with a first word `-r` the folders go with all they hold, so each operand is written as a whole subtree (a scope that holds the folder holds everything under it)."""
    return ((), a[1:] if a[:1] == ["-r"] else a)


def grep_flags(a):
    """How many leading words of grep's operands are flags: a dash and then only v, i and c (kernel/builtins/grep.c); the pattern follows them."""
    n = 0
    while n < len(a) and len(a[n]) > 1 and a[n][0] == "-" and set(a[n][1:]) <= set("vic"):
        n += 1
    return n


_DASH_NUM = re.compile(r"-[0-9]+")      # head and tail: the obsolete `-3` for `-n 3` (kernel `dash_num`)
_NONE = ((), ())
_LISTS = {"ls": lambda a: a or ["."], "stat": lambda a: a}    # builtin -> operands -> the paths it only looks at: names, kinds and sizes, no content
_OPS = {   # builtin -> operands (argv[1:]) -> (files read, files written): what the C of each builtin opens
    **{c: lambda a: _NONE for c in ("echo", "pwd", "uname", "help", "wait", "ps", "post", "cd", *_LISTS)},
    "cat": lambda a: (a, ()), "persist": lambda a: (a, ()),
    "wc": lambda a: (a[1:2] if a[:1] in (["-l"], ["-w"], ["-c"]) else a[:1], ()), "grep": lambda a: (a[grep_flags(a) + 1:grep_flags(a) + 2], ()),
    "tr": lambda a: (a[2:3], ()), "tas": lambda a: (a[:1], ()),
    "head": lambda a: (a[2:3] if len(a) > 1 and a[0] in ("-n", "-c") else a[1:2] if a[:1] and _DASH_NUM.fullmatch(a[0]) else a[:1], ()),      # `-n N f`, `-c N f`, `-N f`
    "tail": lambda a: _OPS["head"](a),
    "json": lambda a: ([p for p in a[:1] if p != "-"], ()),      # (`-` is its standard input)
    "mkdir": lambda a: ((), a), "rm": _rm, "touch": lambda a: ((), a), "tc": _tc, "write": _write,
}
BUILTINS = frozenset(BASE_HELP) | frozenset(builtin_names())
CODE = ("tas", "persist")   # the words after which EvolvingShell._handle_frames splices what the line printed


def _host_sees_code(text):
    """EvolvingShell._segment_cmds: the first word of each segment's last stage, when the segment has no '>'. Its reading differs from
    the kernel's ("| tas" inside quotes), and a fake frame in the output of a `cat` is spliced by whichever it believes."""
    return any(w and ">" not in seg and w[0] in CODE for seg in shell_segments(text) for w in [seg.split("|")[-1].split()])


@dataclass(frozen=True)
class Effects:
    reads: tuple[str, ...]      # absolute paths the line names to read: what a builtin opens (a grown tool is `opens`)
    writes: tuple[str, ...]     # absolute paths it may create, change or remove (a superset of what really changes)
    code: bool                  # the line may splice or grow code: tas, persist, a command the kernel does not have (a superset of splice)
    opaque: str                 # why the effects are NOT fully known ("" = known)
    cwd: tuple[str, ...]        # where the shell may stand after the line; () = not known (a line removed the folder it was in)
    splice: bool = False        # a frame in the output may be spliced: the kernel runs tas or persist, or the host's reading says so
    listed: tuple[str, ...] = ()    # paths it only looks at (ls, stat, cd): names, kinds and sizes, never content. Scopes bind them, labels do not
    used: tuple[str, ...] = ()      # the grown tools it runs: what one prints is as trusted as what it was built from
    writer: bool = False        # it runs a grown tool that may change files (tas.writes_files): where is not known, the VFS holds it to the scopes
    names: tuple[str, ...] = ()     # folders and paths whose names it may print (ls, stat, and pwd: where the shell stands): web text can have chosen them
    unknown: tuple[str, ...] = ()   # the words it runs as a command that no builtin and no grown tool answers to (each is also why `code` is set)
    removes: tuple[str, ...] = ()   # the paths of `writes` that only an `rm` names: no content is written there, so a web line labels nothing for them (the VFS tells the watch of a removal)
    opens: bool = False         # it runs a grown tool, which opens any path it likes: the scopes treat that as a read of "/", the labels hear of each file it really opens (`gate.Watch.read`)


class _Eval:
    def __init__(self, cwd, tools, dirs, writers=()):
        cwd = [cwd] if isinstance(cwd, str) else list(cwd)
        if not all(isinstance(c, str) and c.startswith("/") for c in cwd):
            raise ValueError("cwd must be absolute paths")
        self.cwd = frozenset(norm(c) for c in cwd)    # the places the shell may stand; empty = not known
        self.tools, self.dirs = frozenset(tools), None if dirs is None else frozenset(norm(d) for d in dirs)
        self.writers, self.writer = frozenset(writers), False
        self.reads, self.listed, self.writes, self.added, self.removed, self.used, self.names, self.unknown = set(), set(), set(), set(), set(), set(), set(), set()
        self.stored = set()      # what a line writes in any way but `rm`
        self.code, self.splice, self.opaque, self.opens = False, False, "", False

    def stop(self, why):
        self.opaque = self.opaque or why

    def at(self, word):
        """Where a path word leads, from every place the shell may stand."""
        p = word.encode("latin-1").decode("utf-8", "surrogateescape")      # the kernel's bytes, as the text a scope is written in
        if not p.startswith("/") and not self.cwd:
            self.stop("a relative path while the current folder is not known")
        return {norm(p)} if p.startswith("/") else {norm(p, c) for c in self.cwd}

    def exists(self, p):
        """Is `p` a folder now: yes, no or maybe (a mkdir or rm earlier in this line may have changed it)."""
        if p == "/":
            return "yes"
        if self.dirs is None:
            return "maybe"
        known = p in self.dirs
        return "yes" if known and not any(inside(p, r) for r in self.removed) else "no" if not known and p not in self.added else "maybe"

    def cd(self, a):
        """cd: the shell moves when the folder is there and stays when it is not, and nothing static says which."""
        word = a[0] if a else "/"
        self.listed |= self.at(word)
        path, here = word.encode("latin-1").decode("utf-8", "surrogateescape"), set()
        for c in self.cwd:
            target = norm(path, c)
            state = "yes" if target == c else self.exists(target)
            if state != "no":
                here.add(target)
            if state != "yes":
                here.add(c)
        # a chain of cds that may each fail doubles the places: past MAXPLACES it is as good as not known
        self.cwd = frozenset(here) if self.cwd and len(here) <= MAXPLACES else frozenset()

    def stage(self, argv):
        cmd, a = argv[0], argv[1:]
        if cmd in BUILTINS:
            self.splice |= cmd in CODE
            if cmd == "cd":
                self.cd(a)
                return
            if cmd not in _OPS:
                self.stop(f"the builtin {cmd} is not modelled")
                return
            reads, writes = _OPS[cmd](a)
            for w in reads:
                self.reads |= self.at(w)
            for w in _LISTS[cmd](a) if cmd in _LISTS else ():
                self.listed |= self.at(w)
                self.names |= self.at(w)
            if cmd == "pwd":
                if self.cwd:
                    self.names |= self.cwd
                else:
                    self.stop("pwd while the current folder is not known")
            made = {p for w in writes for p in self.at(w)}
            self.writes |= made
            if cmd != "rm":
                self.stored |= made
            if cmd == "mkdir":
                self.added |= made
            elif cmd == "rm":
                self.removed |= made
                if any(inside(c, m) for m in made - {"/"} for c in self.cwd):   # its inode is free (rm -r: or one above it): the next mkdir may reuse it, so "here" means something else
                    self.cwd = frozenset()
        elif cmd in self.tools:
            self.opens = True                        # a grown tool opens any path it likes
            self.used.add(cmd)
            self.writer |= cmd in self.writers       # and one that opens for writing, removes or moves is a `>` to anywhere
        else:
            self.code = True                         # not found: the evolver may grow it
            self.unknown.add(cmd)

    def keep(self, places):
        """The shell may also still be in `places` (a step that may not have run); an unknown place stays unknown."""
        self.cwd = self.cwd | places if self.cwd and places and len(self.cwd | places) <= MAXPLACES else frozenset()

    def segment(self, seg):
        """Every stage runs, in order. Two things stop the line before a stage's command: a '<' file that does not open ends the
        whole line, and a '>' file that does not open ends the last stage, so the shell may be where it was before them."""
        stages, redir_in, redir_out, refused = _parse(seg)
        if refused:
            return      # the kernel says so and goes on with the next segment: nothing ran, nothing was opened
        start = self.cwd
        for i, argv in enumerate(stages):
            before = self.cwd
            if i == 0 and redir_in is not None:
                self.reads |= self.at(redir_in)
            if i == len(stages) - 1 and redir_out is not None:
                self.writes |= self.at(redir_out)
                self.stored |= self.at(redir_out)
            self.stage(argv)
            if i == len(stages) - 1 and redir_out is not None:
                self.keep(before)
        if redir_in is not None:
            self.keep(start)


def line_effects(line: str, cwd="/", tools=(), dirs=None, writers=()) -> Effects:
    """What running `line` may read and write, without running it. cwd: where the shell stands (a path, or the several places
    `Effects.cwd` of an earlier line gave; () = not known). tools: the names of the grown tools. dirs: the folders that exist now, as
    absolute paths: with it a `cd` is known to move or not to move; without it the answer holds for both. writers: the grown tools that may
    change files (`Runtime.writers()`); a line that runs one is `Effects.writer`. Lines are cut and cleaned
    as the live shell does, and a line it refuses (over LINE_MAX bytes) counts as opaque. Pure."""
    ev = _Eval(cwd, tools, dirs, writers)
    ev.splice = _host_sees_code(line)
    for text in line.split("\n"):
        typed, cut = _typed(text)
        if cut:
            ev.stop(f"a line longer than the {LINE_MAX} bytes the kernel reads (it refuses the whole line)")
        ev.splice |= _host_sees_code(typed)
        spans = segment_spans(typed)
        for k, (a, b) in enumerate(spans):
            then = k > 0 and typed[spans[k - 1][1]:a] in ("&&", "||")      # `a && b`, `a || b`: b may not run, so the shell may still be where a left it
            before = ev.cwd
            ev.segment(typed[a:b])
            if then:
                ev.keep(before)
    return Effects(tuple(sorted(ev.reads)), tuple(sorted(ev.writes)), ev.code or ev.splice, ev.opaque, tuple(sorted(ev.cwd)), ev.splice,
                   tuple(sorted(ev.listed)), tuple(sorted(ev.used)), ev.writer, tuple(sorted(ev.names)), tuple(sorted(ev.unknown)), tuple(sorted(ev.removed - ev.stored)), ev.opens)


BUILDS = ("tc", "tas", "persist", "post")      # commands that compile, splice or test code: never beside a turn that waits for a brain
QUIET_REFUSED = (*BUILDS, "write")      # commands that build, write or splice: not a read


def refused_word(line: str, words=QUIET_REFUSED) -> str:
    """The first of `words` that a stage of the line runs, read as the kernel reads the line (`_parse`), or "". A line the kernel refuses whole runs none."""
    for seg in shell_segments(_typed(line)[0]):
        stages, _, _, refused = _parse(seg)
        if not refused and (bad := next((st[0] for st in stages if st and st[0] in words), None)):
            return bad
    return ""


def quiet_problem(line: str) -> str:
    """Why a line may not run quietly (an app's read, tmk/cockpit.py peek) beyond what its effects say, or "": it redirects, or one of its stages runs
    a command of QUIET_REFUSED. Read as the kernel reads the line (`_parse`)."""
    for seg in shell_segments(_typed(line)[0]):
        _, redir_in, redir_out, refused = _parse(seg)
        if refused:
            return "the kernel refuses the line"
        if redir_in is not None or redir_out is not None:
            return "it redirects input or output"
    return f"{bad} is not a read" if (bad := refused_word(line)) else ""


def check_line(policy: Policy, line: str, cwd="/", tools=(), dirs=None, writers=()) -> Effects:
    """line_effects, or Denied when the policy does not allow them. Pass `effective(profile)`. A line that runs a writer is judged as a
    `>` to anywhere: a narrowed write scope denies it. The VFS holds a tool to the scopes exactly, so this is the cautious side, kept
    for a session that has none."""
    fx = line_effects(line, cwd, tools, dirs, writers)
    why = [f"it may {verb} {p!r}, outside {' '.join(scope) or 'every folder'}"
           for verb, scope, paths in (("read", policy.read, (*fx.reads, *fx.listed, *(("/",) if fx.opens else ()))), ("write", policy.write, fx.writes))
           for p in paths if not in_scope(p, scope)]
    if fx.writer and not in_scope("/", policy.write):
        why.append(f"it runs a tool that may write anywhere, outside {' '.join(policy.write) or 'every folder'}")
    if fx.code and not policy.build:
        why.append("it may build code (tas, persist, or a command the kernel does not have) and this profile may not build")
    if fx.opaque and not (policy.read == _ALL and policy.write == _ALL):
        why.append(f"it cannot be checked: {fx.opaque}")
    if why:
        raise Denied(f"{policy.name}: " + "; ".join(why[:3]) + (f" (and {len(why) - 3} more)" if len(why) > 3 else ""))
    return fx


# ---------------------------------------------------------------- what a day may cost

SELF_SPEND = "/sys/self-spend.json"      # the Spend of calls that nobody typed (`Spend(store, path=SELF_SPEND)`)


class SelfLimit(Denied):
    """A call that nobody typed is refused: `kind` is "off" (`Policy.self_calls` is 0), "over" (today's calls are used), "record" (the count cannot be kept) or "failed" (that brain failed
    in this idle period)."""

    def __init__(self, kind, text):
        super().__init__(text)
        self.kind = kind


class Spend:
    """Brain calls and cost of the UTC day: /sys/spend.json in a DocStore (tmk/store.py). charge() counts BEFORE the call, so a
    call that fails still counts. A record that cannot be read counts as spent while a cap is set (and is not overwritten: the owner
    looks at it), and the day rolls over only forwards. One lock per object; two processes on one state dir can both pass the
    last call of a day."""
    PATH = "/sys/spend.json"

    def __init__(self, store, clock=time.time, path=PATH):
        self.store, self.clock, self.PATH, self._lock = store, clock, path, threading.Lock()

    def _day(self):
        return time.strftime("%Y-%m-%d", time.gmtime(self.clock()))

    def _doc(self):
        """(day, calls, cost) of the record; None when there is none; ValueError when it is damaged."""
        raw = self.store.get(self.PATH)
        if raw is None:
            return None
        try:
            d = json.loads(bytes(raw).decode())
            day, calls, cost = d["day"], d["calls"], d["cost"]
            ok = (set(d) == {"day", "calls", "cost"} and isinstance(day, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", day)
                  and type(calls) is int and type(cost) in (int, float) and calls >= 0 and math.isfinite(cost) and cost >= 0)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            ok = False
        if not ok:
            raise ValueError("damaged")
        return day, calls, float(cost)

    def used(self):
        """(calls, cost) of today, or None when the record is damaged."""
        with self._lock:
            try:
                doc = self._doc()
            except (ValueError, OSError):
                return None
            return (doc[1], doc[2]) if doc and doc[0] >= self._day() else (0, 0.0)

    def charge(self, policy: Policy, cost=0.0):
        """Count one brain call of `cost`; Denied when that passes a cap of the policy. Nothing is counted then."""
        if not (isinstance(cost, (int, float)) and math.isfinite(cost) and cost >= 0):
            raise ValueError("cost must be a number of at least 0")
        capped = policy.brain_calls is not None or policy.brain_cost is not None
        with self._lock:
            today = self._day()
            try:
                doc = self._doc()
            except (ValueError, OSError):
                if capped:
                    raise Denied(f"{policy.name}: {self.PATH} is damaged, so today counts as spent; remove it to start again") from None
                doc = None
            day, calls, spent = doc if doc and doc[0] >= today else (today, 0, 0.0)
            if policy.brain_calls is not None and calls + 1 > policy.brain_calls:
                raise Denied(f"{policy.name}: {calls} of {policy.brain_calls} brain calls used today (UTC)")
            if policy.brain_cost is not None and spent + cost > policy.brain_cost + 1e-9:
                raise Denied(f"{policy.name}: brain cost {spent:g} of {policy.brain_cost:g} used today (UTC), this call costs {cost:g}")
            try:
                self.store.put(self.PATH, json.dumps({"day": day, "calls": calls + 1, "cost": spent + cost}, sort_keys=True).encode())
            except OSError as e:
                if capped:
                    raise Denied(f"{policy.name}: cannot record the spend ({e})") from None
