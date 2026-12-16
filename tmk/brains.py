"""The multi-brain router: who answers a prompt the local weights cannot, and which brain has earned the next one.

A Brain turns (system, prompt, attachments) into text. It has no tools and no shell: the claude brain runs `claude -p` with
every tool off, no settings, no project context, no session saved by the CLI and an empty working directory, so what a brain can do is exactly what
tmk/actions.py lets its answer ask for. `ask` is one call that remembers nothing. `chat` is a question in a Conversation (tmk/conversation.py),
which the cockpit keeps for each brain until `:clear`: the claude brain keeps one such process open for it (stream-json in and out; any failure, cancel
or timeout kills it, and the next question starts a new one from tmk's own record), the others are sent the record every time. Kinds: claude (the Claude CLI), openai (any /v1/chat/completions server: llama-server,
ollama, vLLM, Gemini's OpenAI-compatible endpoint), command (any CLI that reads the prompt on stdin).

API keys are never in the config: `api_key_env` names an environment variable, or `api_key_file` a file that holds the key, read at call time. The key is never
stored on a Brain and never put in an error, a log, a repr or the scorecard.

Registry (TOML, one [[brain]] table per brain; unknown keys are an error). cost is relative, 0 = local and free, a number or a table of models (`cost = {opus = 5.0, sonnet = 1.0}`:
a call is charged at its model's figure, the dearest when the table lacks it). The person adds brains while tmk runs as files `/etc/brains/NAME` (the lines of one such table, tmk/brainlayer.py:
brains.tmk): the brains in use are these tables, each replaced by the entry of the same name there, plus the new ones, minus the names in /etc/brains/off. A new brain or an endpoint key
(`brainlayer.ENDPOINT`) is written only by a line the person typed, at every security level (`Cockpit._brains_may`). Tables, as brains.toml holds them:

    [[brain]]                                  # Claude Max plan through the CLI
    name = "claude"
    kind = "claude"
    model = "sonnet"                           # optional (without it: the line in /etc/model, sonnet when there is none); vision = true by default
    effort = "high"                            # optional: none, minimal, low, medium, high, xhigh or max
    cost = 1.0
    [[brain]]                                  # llama-server on the 3090 or the GX10
    name = "local"
    kind = "openai"
    url = "http://127.0.0.1:8080"              # /v1/chat/completions is added
    model = "qwen3"
    effort = "low"
    [[brain]]                                  # ollama
    name = "ollama"
    kind = "openai"
    url = "http://127.0.0.1:11434/v1"
    model = "llama3.2"
    [[brain]]                                  # Gemini for images; the key stays in the environment
    name = "gemini"
    kind = "openai"
    url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    model = "gemini-2.5-flash"
    api_key_env = "GEMINI_API_KEY"
    vision = true
    cost = 0.3

The Router keeps a scorecard per (task type, brain) and ranks by Thompson sampling, so a cheap brain that is as good as an
expensive one wins, a clearly better brain wins nearly always, and one with few tries still gets probed now and then.
A brain is remote (the prompt leaves this machine) unless its url is loopback or its entry says `local = true`; a policy may allow
only local brains (tmk/policy.py remote_brains).
Every brain also takes `context` (tokens, at least 8000): how big a conversation with it may grow, by tmk's estimate, before the cockpit
starts it again from a summary. The default is 32000 for the others; for claude it is half the model's window as the CLI reports it (at most 300000, the cost of every step; 100000 until the first answer).
Every brain also takes `timeout` (seconds, default 120): how long it may stay silent, with no output, stream event or streamed HTTP data, before the call
is cut. Each sign of life starts it again, so a long answer that keeps coming is not cut. One answer may take MAX_ANSWER (20 minutes) in all, or its
`timeout` when that is more. The error says which limit ran out.
A claude brain with no `model` or no `effort` (and the one made when there is no file) takes them from the OS file `/etc/model`: one line, the model
(`sonnet`, `opus`, `haiku` or a full model id) and, after a space, an optional effort: `echo opus high > /etc/model` (the person, or a brain on the person's own act; never after web text: `Cockpit._perform`). A missing
or empty file means sonnet and the CLI's own effort; a line that does not start with a model name, or an effort that is not on the scale, is ignored with one note
(never a flag of the CLI). The cockpit reads it at the start of each question to a brain, so a change takes effect at the next one, also in a conversation whose
process was started with the old model or effort (it is ended and the record is sent again). A `model` or `effort` in the entry wins.
The effort scale is one: none, minimal, low, medium, high, xhigh, max. Claude and OpenAI brains may set `effort` in the entry. Claude passes it as `--effort`
(low .. max; none and minimal become low) and reports a clear error if the CLI does not support that flag. OpenAI sends `reasoning_effort`; if a server rejects
that parameter, it retries without it, prints one note, and omits it for later requests. A call may also choose its own model and effort (the `model` and `effort`
arguments of `Gate.ask`), which win over the entry: claude gets `--model` and `--effort`, openai the `model` and `reasoning_effort` of the body, and a `command`
brain fills the words `{model}` and `{effort}` of its `command` (each one argv word; a call that chose none for a hole is an error). The host maps the words and does not read them.
"""

from __future__ import annotations

import base64
import codecs
import contextlib
import json
import math
import mimetypes
import os
import queue
import random
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from .evolve import (
    MAX_RESPONSE_BYTES,
    ProposerError,
    _kill_group,
    chat_completions_url,
    check_http_url,
)
from .gate import Gate, local_brain
from .hostos import group_kwargs
from .shell import DEFAULT_MODEL, MODEL_FILE

MAX_TEXT = 20_000                   # chars of one inlined text attachment
MAX_IMAGE = 10 * 1024 * 1024
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
TRANSPORT = "transport:"            # BrainError text that starts like this means "could not reach it", not "answered badly"
SCORECARD = "/sys/scorecard.json"
KEEP_CALLS = 200
CONNECT_TIMEOUT = 10.0              # a brain that is switched off should not hold up the prompt
SIT_OUT = 60.0                      # seconds a brain that failed on transport is left out of rankings
COST_PENALTY = 0.1                  # per unit of cost, against a Beta sample in 0..1
LATENCY_PENALTY, LATENCY_CAP = 0.05, 30.0   # at most this much, reached at LATENCY_CAP average seconds
_POLL = 0.05                        # how often a running call looks at `cancel`
MAX_ANSWER = 20 * 60.0              # seconds: the most one answer may take however much it keeps sending (a brain's `timeout` above it wins)
WINDOW_SHARE, WINDOW_CAP = 0.5, 300_000      # a claude brain with no `context` keeps a conversation to this part of its model's window, at most this many tokens (ClaudeBrain._learn)
MIN_CONTEXT = 8000                  # tokens: the least a `context` key may say (the system text alone is about 3700, a recap up to 2000)
_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")      # the one scale; each kind maps a word to what its transport takes
_CLAUDE_EFFORTS = _EFFORTS[2:]      # the words `claude --effort` takes (CLI 2.1.345: low, medium, high, xhigh, max)
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,63}")      # starts with a letter or digit, so a line can never pass as a flag of the CLI


def model_from(raw) -> tuple[str, str, str]:
    """(the model, the effort or "", a note) of the bytes (or text) of /etc/model: its first line, `MODEL` or `MODEL EFFORT` (`opus high`); DEFAULT_MODEL
    and no effort, with no note, when it is empty or missing (None). A line that is not a model name gives DEFAULT_MODEL and a note; an effort that is
    not on the scale (or a third word) gives the model and a note, and no effort. A note never quotes the line."""
    line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw or "").strip().partition("\n")[0].strip()
    words = line.split()
    if not words:
        return DEFAULT_MODEL, "", ""
    if not _MODEL_NAME.fullmatch(words[0]):
        return DEFAULT_MODEL, "", f"{MODEL_FILE}: the first line does not start with a model name (letters, digits, . _ - [ ], up to 64); using {DEFAULT_MODEL}"
    if len(words) == 1:
        return words[0], "", ""
    if len(words) == 2 and words[1] in _EFFORTS:
        return words[0], words[1], ""
    return words[0], "", f"{MODEL_FILE}: after the model comes one effort word ({', '.join(_EFFORTS)}); using the default effort"


def use_model_file(brains, raw) -> str:
    """Every claude brain takes the model and the effort of `raw`, the bytes of /etc/model (None: no such file), where its entry has no `model` or `effort`
    of its own. The note of `model_from`."""
    model, effort, note = model_from(raw)
    for b in brains:
        if isinstance(b, ClaudeBrain):
            b.default, b.default_effort = model, effort or None
    return note


def _over(model=None, effort=None) -> dict:
    """The model and the effort one call asks for, as the keywords of `_call` and `chat`: only what was given, and checked (BrainError): the host maps
    the word into the call and does not read it, so a model must be a name that cannot pass as a flag, and an effort a word of the scale."""
    over = {k: v for k, v in (("model", model), ("effort", effort)) if v}
    if "model" in over and not (isinstance(model, str) and _MODEL_NAME.fullmatch(model)):
        raise BrainError("model is not a model name (letters, digits, . _ - [ ], up to 64)")
    if "effort" in over and effort not in _EFFORTS:
        raise BrainError(f"effort must be one of {', '.join(_EFFORTS)}")
    return over


class BrainError(RuntimeError):
    """A brain call or its config failed. The message is safe to show and log: it never holds a key. A message that starts
    with TRANSPORT ("transport: ...") means the brain could not be reached or ran out of time; Router.record() reads that
    from `why`, so the cockpit just passes str(error)."""

    cancelled = False


class Cancelled(BrainError):
    """The caller's cancel event ended the call: nothing the brain did counts for or against it."""

    cancelled = True


@dataclass(frozen=True)
class Attachment:
    name: str
    mime: str
    data: bytes = field(repr=False)


def attachment(name, data):
    """The file `name` holding `data` as an Attachment: a picture when the name says so, else text/* when it is text (UTF-8) and the name's type is
    none of the text types, text/plain. ValueError ("neither an image nor text") for anything else."""
    mime = mimetypes.guess_type(name)[0] or ""
    if not mime.startswith("image/"):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("neither an image nor text") from None
        mime = mime if mime.startswith("text/") else "text/plain"
    return Attachment(name, mime, data)


def _prepare(brain, prompt, attachments):
    """(images, prompt with the text files appended). A brain that cannot see gets an error, never a silently dropped image."""
    images, parts = [], [prompt]
    for a in attachments:
        if a.mime.startswith("image/"):
            if not brain.vision:
                raise BrainError(f"{brain.name} cannot look at images ({a.name}); use a vision brain")
            if a.mime not in IMAGE_TYPES:
                raise BrainError(f"{a.name}: {a.mime} is not supported (png, jpeg, gif or webp)")
            if len(a.data) > MAX_IMAGE:
                raise BrainError(f"{a.name}: image is over {MAX_IMAGE >> 20} MB")
            images.append(a)
            continue
        try:
            text = a.data.decode()
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text:
            raise BrainError(f"{a.name}: only text files and images can be attached")
        note = f"\n[cut: first {MAX_TEXT} of {len(text)} characters]" if len(text) > MAX_TEXT else ""
        parts.append(f"[attached file {a.name}]\n{text[:MAX_TEXT]}{note}\n[end of {a.name}]")
    return images, "\n\n".join(parts)


def _b64(a):
    return base64.b64encode(a.data).decode()


def _content(prompt, images):
    """The content of a chat-completions user message: the text, or the text and the pictures."""
    return prompt if not images else [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": f"data:{a.mime};base64,{_b64(a)}"}} for a in images]


def _shown(text, key=None, limit=200):
    """`text` as an error shows it: the key replaced first, then cut, so that a cut can never leave a part of the key."""
    return (text.replace(key, "***") if key else text)[:limit]


def _tell(on_event, kind, text):
    """Tell the sink what a brain is doing. A sink that raises never breaks a call: it only watches."""
    if on_event is not None and isinstance(text, str) and text:
        with contextlib.suppress(Exception):    # the call is not the sink's business
            on_event(kind, text)


def _num(v):
    """A finite number that is not negative (never a bool), else None: the figures a brain reports are data from outside."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 else None


def _usage_text(tokens_in, tokens_out, cost=None) -> str:
    """"3,912 in, 812 out, $0.012" from the figures a brain reported (anything that is not a number is left out), or ''."""
    parts = [f"{int(n):,} {what}" for n, what in ((_num(tokens_in), "in"), (_num(tokens_out), "out")) if n is not None]
    if (c := _num(cost)) is not None:
        parts.append(f"${c:.4f}" if c < 0.01 else f"${c:.3f}")
    return ", ".join(parts)


def _tell_figures(on_event, tokens_in, tokens_out, cost=None):
    """What a call used, told to the sink twice: the phrase for the trace (kind "usage") and the NUMBERS for `Gate.ask` to count
    (kind "tokens", text `(input, output, cost)`, each None when the brain did not say; `tmk/tokenuse.py`). Every figure comes from the transport,
    never from the phrase. Anything that is not a number is left out of both; the brain log ignores the second kind."""
    tokens_in, tokens_out, cost = _num(tokens_in), _num(tokens_out), _num(cost)
    _tell(on_event, "usage", _usage_text(tokens_in, tokens_out, cost))
    if on_event is not None and (tokens_in is not None or tokens_out is not None):
        with contextlib.suppress(Exception):    # the call is not the sink's business
            on_event("tokens", (tokens_in, tokens_out, cost))


def _safely(fn, arg):
    """`fn` itself while it works, None once it has raised: a watcher that breaks stops watching and the call goes on."""
    try:
        fn(arg)
    except Exception:   # noqa: BLE001
        return None
    return fn


def _text_pieces(on_event):
    """A function for the chunks of a CLI's stdout (b"" = the end) that tells the sink the text in them as they come. A character that is split between two
    chunks is held until its rest comes: the decoder is incremental."""
    decode = codecs.getincrementaldecoder("utf-8")(errors="replace").decode

    def feed(chunk):
        _tell(on_event, "text", decode(chunk, final=not chunk))
    return feed


def _line_pieces(handle):
    """A function for the chunks of a CLI's stdout (b"" = the end) that calls `handle(line)` with each complete line (and a last one that has no end)."""
    held = b""

    def feed(chunk):
        nonlocal held
        *lines, held = (held + chunk).split(b"\n")
        if not chunk and held:
            lines, held = [*lines, held], b""
        for line in lines:
            handle(line)
    return feed


class _Patience:
    """When a call must end: `silence` seconds without a sign of life (`sign()`: a chunk of stdout, a stream line, a piece of an HTTP stream), or
    MAX_ANSWER seconds in all, whatever it sends. A brain's `timeout` is the silence: an answer that keeps coming is never cut for being long."""

    def __init__(self, silence):
        self.silence, self.start = silence, time.monotonic()
        self.last = self.start

    def sign(self):
        self.last = time.monotonic()

    def spent(self):
        """The limit that ran out as words for an error ("silent for 120 s"), or None while there is time."""
        now, cap = time.monotonic(), max(MAX_ANSWER, self.silence)
        if now - self.start > cap:
            return f"over the {f'{cap:g} s' if cap < 120 else f'{cap / 60:g} min'} limit for one answer"
        if now - self.last > self.silence:
            return f"silent for {self.silence:g} s"
        return None


def _run(cmd, data, cancel, timeout, who, cwd=None, on_chunk=None):
    """Run a CLI in its own process group, feed it `data`, return stdout. Cancel kills the whole group, and so does `timeout` seconds of silence on stdout
    (or MAX_ANSWER in all: see _Patience). `on_chunk(bytes)` gets stdout as it
    comes (from the reader thread), then b"" at its end: the answer returned is the same with or without it. stderr goes to a file, where it cannot
    fill anything; its first bytes are the text of an error."""
    err = tempfile.TemporaryFile()      # noqa: SIM115 - closed in the finally below
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, cwd=cwd, **group_kwargs())
    except OSError as e:
        err.close()
        raise BrainError(f"{TRANSPORT} {who}: cannot start {cmd[0]!r} ({e.strerror})") from None
    out, read, patience = [], threading.Event(), _Patience(timeout)

    def feed():
        try:
            p.stdin.write(data)
            p.stdin.close()
        except (OSError, ValueError):   # the process ended, or was killed, before it took everything
            pass

    def pump():
        tell = on_chunk
        try:
            while chunk := p.stdout.read1(65536):
                patience.sign()
                out.append(chunk)
                tell = tell and _safely(tell, chunk)
            if tell:
                tell(b"")
        except (OSError, ValueError):   # closed under it
            pass
        finally:
            read.set()

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=pump, daemon=True)]
    try:
        for t in threads:
            t.start()
        while not (read.wait(_POLL) and _ended(p)):
            if cancel.is_set():
                _kill_group(p)
                raise Cancelled(f"{who}: cancelled")
            if why := patience.spent():
                _kill_group(p)
                raise BrainError(f"{TRANSPORT} {who}: timed out, {why}")
        err.seek(0)
        text = err.read(4096)
    finally:
        if p.poll() is None:
            _kill_group(p)
        pipes = [err]
        for t, pipe in zip(threads, (p.stdin, p.stdout), strict=True):
            t.join(0.5)
            if not t.is_alive():        # a child that left the group and holds a pipe keeps its thread: closing under it would block
                pipes.append(pipe)
        for f in pipes:
            try:
                f.close()
            except (OSError, ValueError):
                pass
    if p.returncode != 0:
        raise BrainError(f"{who}: exited {p.returncode}: {text.decode(errors='replace').strip()[:200]}")
    return b"".join(out).decode(errors="replace")


def _ended(p):
    """The process has exited (its stdout is at its end: a moment later it is gone)."""
    try:
        p.wait(timeout=_POLL)
    except subprocess.TimeoutExpired:
        return False
    return True


class Brain:
    streams = False         # True: `ask` and `chat` take `on_event(kind, text)` and tell it what the brain does as it goes (kinds: thinking, text, usage)

    def __init__(self, name, vision=False, cost=0.0, timeout=120.0, local=False, context=32_000):
        self.name, self.vision, self.timeout = name, vision, float(timeout)
        self._cost = {m: float(c) for m, c in cost.items()} if isinstance(cost, dict) else float(cost)      # one number, or a table of the model's cost
        self.remote = not local
        self.context = int(context)     # tokens a conversation with it may reach (tmk's estimate) before it is summarised

    def __repr__(self):
        return f"{type(self).__name__}({self.name!r})"

    def cost_of(self, model=None) -> float:
        """What a call costs (relative, 0 = free): the entry's number, or the table's figure for `model` (the brain's own when none is given; the dearest when the table lacks it)."""
        if not isinstance(self._cost, dict):
            return self._cost
        return self._cost.get(model or getattr(self, "using", None) or getattr(self, "model", None), max(self._cost.values()))

    @property
    def cost(self) -> float:
        return self.cost_of()

    def model_shown(self) -> str:
        """The model this brain uses, for the fact /sys/scores.json; "" when it has none to name."""
        return getattr(self, "model", None) or ""

    def effort_shown(self) -> str:
        return getattr(self, "effort", None) or "default"

    def ask(self, system, prompt, attachments=(), cancel=None, on_event=None, model=None, effort=None) -> str:
        """`model` and `effort` (the scale: `_EFFORTS`) are for this call alone; a brain maps them as its transport takes them."""
        over = _over(model, effort)
        images, prompt = self.prepare(prompt, attachments)
        return self._call(system, prompt, images, cancel or threading.Event(), *sink_args(on_event), **over)

    def prepare(self, prompt, attachments):
        """(images, the prompt with the text files appended); BrainError for what this brain cannot take."""
        return _prepare(self, prompt, attachments)

    def chat(self, conversation, system, prompt, images, cancel, on_event=None, **over) -> str:
        """One question of a conversation (`over`: this call's `model` and `effort`, from `_over`). The default sends the record with the prompt, as one call: a brain that keeps something
        open for the conversation (ClaudeBrain) or has its own message list (OpenAIBrain) overrides it."""
        return self._call(system, conversation.opening(prompt), [*conversation.images(), *images], cancel, *sink_args(on_event), **over)

    def _call(self, system, prompt, images, cancel):
        raise NotImplementedError


def sink_args(on_event):
    """The argument that hands a sink on to `_call` or `chat`: none without one, so a brain written before sinks keeps its signature."""
    return () if on_event is None else (on_event,)


def _line_of(prompt, images):
    """One stream-json user message: the pictures, then the text."""
    content = [{"type": "image", "source": {"type": "base64", "media_type": a.mime, "data": _b64(a)}} for a in images]
    return json.dumps({"type": "user", "message": {"role": "user", "content": content + [{"type": "text", "text": prompt}]}}) + "\n"


def _event(raw):
    """One line of stream-json output as a dict, or None."""
    try:
        ev = json.loads(raw)
    except (ValueError, RecursionError):     # JSON nested too deep is no event
        return None
    return ev if isinstance(ev, dict) else None


def _result(raw):
    """The `result` event of one line of stream-json output, or None."""
    ev = _event(raw)
    return ev if ev is not None and ev.get("type") == "result" else None


class _Stream:
    """What the stream-json lines of one claude question say, told to a sink as they come: the thinking and the text from `content_block_delta`
    lines (`--include-partial-messages`); the whole `assistant` message only when no delta came (an older CLI), so nothing shows twice. The `result`
    event stays the one source of the answer; this only watches."""

    def __init__(self, on_event):
        self.on_event, self.deltas = on_event, False

    def line(self, raw):
        self.event(_event(raw))

    def event(self, ev):
        if ev is None:
            return
        kind = ev.get("type")
        if kind == "stream_event":
            inner = ev.get("event")
            delta = inner.get("delta") if isinstance(inner, dict) and inner.get("type") == "content_block_delta" else None
            if isinstance(delta, dict):
                self.deltas = True
                what = {"text_delta": "text", "thinking_delta": "thinking"}.get(delta.get("type"))
                if what:
                    _tell(self.on_event, what, delta.get(what))
        elif kind == "assistant" and not self.deltas:
            message = ev.get("message")
            for block in (message.get("content") if isinstance(message, dict) else None) or ():
                if isinstance(block, dict) and block.get("type") in ("text", "thinking"):
                    _tell(self.on_event, block["type"], block.get("text") or block.get("thinking"))


def _tell_usage(on_event, result, spent=0.0):
    """What the `result` event of a claude call says was used (input counts what was read from the cache too), told to the sink; returns the call's
    `total_cost_usd` (None when it gives none). That total is the sum since the process started: `spent` is what it was after the call before, and
    the cost told is the difference."""
    usage = result.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    read = [_num(usage.get(k)) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
    tokens_in = sum(n for n in read if n is not None) if any(n is not None for n in read) else None
    total = _num(result.get("total_cost_usd"))
    _tell_figures(on_event, tokens_in, usage.get("output_tokens"), None if total is None else max(total - spent, 0.0))
    return total


class _Live:
    """One open `claude -p` that takes several user lines and answers each with a `result` event, in a temporary folder of its own (its
    cwd) that lives as long as it does. stdout is read and stdin written by threads, so a cancel or a timeout is seen whatever the pipes are
    doing (a big picture does not fit a pipe); stderr goes to a file, where it cannot fill anything. The process group is killed on close()."""

    def __init__(self, cmd, who, model="", effort=""):
        self.who, self.model, self.effort, self.closed, self._lock = who, model, effort, False, threading.Lock()      # `model`, `effort`: the ones `cmd` asked for
        self.spent = 0.0        # `total_cost_usd` after the last call: the sum since the process started
        self.dir, self.err = tempfile.mkdtemp(prefix="tmk-brain-"), tempfile.TemporaryFile()   # noqa: SIM115 - closed by close()
        try:
            self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, cwd=self.dir, **group_kwargs())
        except OSError as e:
            self.err.close()
            shutil.rmtree(self.dir, ignore_errors=True)
            raise BrainError(f"{TRANSPORT} {who}: cannot start {cmd[0]!r} ({e.strerror})") from None
        self.lines, self.outgoing = queue.Queue(), queue.Queue()
        self._threads = [threading.Thread(target=self._read, daemon=True), threading.Thread(target=self._write, daemon=True)]
        for t in self._threads:
            t.start()

    def _read(self):
        try:
            for raw in self.p.stdout:
                self.lines.put(raw)
        except (OSError, ValueError):       # closed under it
            pass
        self.lines.put(None)                # the process is gone

    def _write(self):
        while (data := self.outgoing.get()) is not None:
            try:
                self.p.stdin.write(data)
                self.p.stdin.flush()
            except (OSError, ValueError):   # the process died or was killed: turn() sees it
                return

    def alive(self):
        return not self.closed and self.p.poll() is None

    def in_step(self):
        """False when a `result` or the end of stdout already waits in the queue: nothing was asked, so the process is out of step (a stray
        result would answer the next question with the last one's) and must be replaced. Any other line waiting is dropped."""
        in_step = True
        while True:
            try:
                raw = self.lines.get_nowait()
            except queue.Empty:
                return in_step
            if raw is None or _result(raw) is not None:
                in_step = False

    def turn(self, line, cancel, timeout, on_event=None):
        """Send one user line; the `result` event it earns. Cancelled, BrainError (TRANSPORT after `timeout` seconds without a line, or MAX_ANSWER in all)
        or the process's end. The lines between are told to `on_event` from here, the caller's thread: the sink never runs on the reader thread, and never after the turn."""
        self.outgoing.put(line.encode())
        patience, stream = _Patience(timeout), _Stream(on_event) if on_event is not None else None
        while True:
            if cancel.is_set():
                raise Cancelled(f"{self.who}: cancelled")
            if why := patience.spent():
                raise BrainError(f"{TRANSPORT} {self.who}: timed out, {why}")
            try:
                raw = self.lines.get(timeout=_POLL)
            except queue.Empty:
                continue
            patience.sign()
            if raw is None:
                raise self._ended()
            ev = _event(raw)
            if stream is not None:
                stream.event(ev)
            if ev is not None and ev.get("type") == "result":
                total = _tell_usage(on_event, ev, self.spent)
                self.spent = self.spent if total is None else total
                return ev

    def _ended(self):
        """The error for a process that ended under a question (a close() racing it is a cancel, never a ValueError of a closed file)."""
        try:
            code = self.p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = None
        cancelled = Cancelled(f"{self.who}: cancelled")
        if self.closed:
            return cancelled
        if not code:
            return BrainError(f"{self.who}: claude sent no result")
        try:
            self.err.seek(0)
            return BrainError(f"{self.who}: exited {code}: {self.err.read().decode(errors='replace').strip()[:200]}")
        except ValueError:      # close() ran meanwhile
            return cancelled

    def close(self):
        """Kill the group (a child of the CLI too), stop the threads, remove the folder. Safe twice and from another thread."""
        with self._lock:
            if self.closed:
                return
            self.closed = True
        _kill_group(self.p)
        self.outgoing.put(None)
        pipes = [self.err]
        for t, pipe in zip(self._threads, (self.p.stdout, self.p.stdin), strict=True):
            t.join(0.5)
            if not t.is_alive():        # a child that left the group and holds a pipe keeps its thread (both end with it): closing under it would block
                pipes.append(pipe)
        for f in pipes:
            try:
                f.close()
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.dir, ignore_errors=True)


class ClaudeBrain(Brain):
    """`claude -p` with nothing to act with: no tools, no skills, no MCP, no settings files, no CLAUDE.md, no memory, no saved
    session, and an empty temporary directory as cwd. It always talks stream-json, because that is the only way in for images.
    `--include-partial-messages` makes the CLI send the thinking and the text as they come, for the trace (#33); the answer is still the `result`."""

    streams = True

    def __init__(self, name, model=None, exe="claude", vision=True, cost=1.0, timeout=120.0, local=False, context=None, effort=None):
        if effort is not None and effort not in _EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(_EFFORTS)}")
        super().__init__(name, vision, cost, timeout, local, context or 100_000)
        self.auto_context = context is None      # no `context` in the entry: the CLI says how big the model's window is, and `_learn` sizes the conversation to it
        self.model, self.exe, self.effort = model, exe, effort
        self.default, self.default_effort = DEFAULT_MODEL, None    # what /etc/model says (`use_model_file`); the entry's own `model` and `effort` win

    @property
    def using(self) -> str:
        return self.model or self.default

    def model_shown(self) -> str:
        return self.model or f"{self.default} ({MODEL_FILE})"

    def effort_shown(self) -> str:
        return self.effort or (f"{self.default_effort} ({MODEL_FILE})" if self.default_effort else "default")

    def _effort(self, effort=None) -> str:
        """The `--effort` word of a call: its own, else the entry's, else /etc/model's, rounded up to a word the CLI takes (none and minimal are low; above
        the highest is the highest); "" when nothing chose one."""
        word = effort or self.effort or self.default_effort
        if not word:
            return ""
        return next((w for w in _CLAUDE_EFFORTS if _EFFORTS.index(w) >= _EFFORTS.index(word)), _CLAUDE_EFFORTS[-1])

    def _argv(self, system, model=None, effort=None):
        """The command of every call, one-shot or conversation: the isolation is here once."""
        cmd = [self.exe, "-p", "--tools", "", "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config",
               "--setting-sources", "", "--system-prompt", system,
               "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        cmd += ["--model", model or self.using]
        if word := self._effort(effort):
            cmd += ["--effort", word]
        return cmd

    def _cli_error(self, error):
        text = str(error)
        if "--effort" in text and re.search(r"\b(unknown|unrecognized|unsupported|unexpected|invalid)\b", text, re.IGNORECASE):
            return BrainError(f"{self.name}: this Claude CLI does not support --effort; update the CLI or remove effort from this brain's configuration")
        return error

    def _call(self, system, prompt, images, cancel, on_event=None, model=None, effort=None):
        line = _line_of(prompt, images)
        watch = _line_pieces(_Stream(on_event).line) if on_event is not None else None
        with tempfile.TemporaryDirectory(prefix="tmk-brain-") as empty:
            try:
                out = _run(self._argv(system, model, effort), line.encode(), cancel, self.timeout, self.name, cwd=empty, on_chunk=watch)
            except BrainError as e:
                raise self._cli_error(e) from None
        result = None
        for raw in out.splitlines():
            if (ev := _result(raw)) is not None:
                result = ev
        if result is None:
            raise BrainError(f"{self.name}: claude sent no result")
        _tell_usage(on_event, result)
        self._learn(result)
        return self._text(result)

    def _learn(self, result):
        """The claude CLI's `result` names the window of the model it ran (`modelUsage.<model>.contextWindow`). A brain whose entry has no `context` keeps
        its conversation to WINDOW_SHARE of it, at most WINDOW_CAP: every step of a turn pays for the whole conversation again (at the cache's price), so the cap is
        the owner's money, not the window. A conversation that fits is not summarised, so what the brain did a few turns ago stays in front of it."""
        if not self.auto_context:
            return
        used = result.get("modelUsage")
        windows = [m.get("contextWindow") for m in used.values() if isinstance(m, dict)] if isinstance(used, dict) else []
        windows = [w for w in windows if isinstance(w, int) and not isinstance(w, bool) and w > 0]
        if windows:
            self.context = max(MIN_CONTEXT, min(int(max(windows) * WINDOW_SHARE), WINDOW_CAP))

    def _text(self, result):
        if result.get("is_error") or not isinstance(result.get("result"), str):
            raise BrainError(f"{self.name}: claude failed: {str(result.get('result') or result.get('subtype'))[:200]}")
        return result["result"]

    def chat(self, conversation, system, prompt, images, cancel, on_event=None, model=None, effort=None):
        """The conversation's own process takes the prompt. A process that is gone, or out of step (a result or the end of its output waits unasked), is replaced; one that fails, is cancelled or runs out of
        time is killed: tmk's record is the truth, and a new process starts from it (conversation.opening) with the pictures of the record."""
        live, model, word = conversation.process, model or self.using, self._effort(effort)
        if live is not None and not (live.alive() and live.in_step() and (live.model, live.effort) == (model, word)):      # a changed model or effort ends the process: it was started with the old ones
            conversation.drop()
            live = None
        if live is None:
            live = conversation.keep(_Live(self._argv(system, model, effort), self.name, model, word))
            prompt, images = conversation.opening(prompt), [*conversation.images(), *images]
        try:
            result = live.turn(_line_of(prompt, images), cancel, self.timeout, on_event)
            self._learn(result)
            return self._text(result)
        except BrainError as e:
            conversation.drop()
            raise self._cli_error(e) from None


class CommandBrain(Brain):
    """Any CLI that reads the prompt on stdin and prints the answer. Text only. What it prints is told to the trace as it comes."""

    streams = True

    def __init__(self, name, command, cost=0.0, timeout=120.0, local=False, context=32_000):
        super().__init__(name, False, cost, timeout, local, context)
        self.argv = shlex.split(command)

    def _call(self, system, prompt, images, cancel, on_event=None, model=None, effort=None):
        """A word of the command that is `{model}` or `{effort}` is the call's choice, as one argv word (never a shell); with none given, that is a BrainError."""
        holes = {"{model}": model, "{effort}": effort}
        if unset := [w for w in self.argv if holes.get(w, "") is None]:
            raise BrainError(f"{self.name}: its command has {unset[0]} and this call chose none")
        argv = [holes.get(w, w) for w in self.argv]
        watch = _text_pieces(on_event) if on_event is not None else None
        return _run(argv, f"{system}\n\n{prompt}".encode(), cancel, self.timeout, self.name, on_chunk=watch).strip()


STREAM_FACTOR = 64      # the raw bytes of a stream may be this many times MAX_RESPONSE_BYTES (about 280 bytes of events carry a token)
NO_STREAM = (400, 404, 405, 415, 422, 501)     # what a server that does not know `stream: true` may answer: the question is asked once more without it


class _SSE:
    """The server-sent events of one streamed chat completion, fed as the bytes come. It tells the sink the text and the thinking (`reasoning_content`
    or `reasoning` deltas: one of them), keeps the assembled text, and notes whether the answer was finished (`finished`: a `finish_reason` or `[DONE]`;
    `done`: `[DONE]`, after which nothing is read; `loose`: text came after a `finish_reason`, so this server's `finish_reason` proves nothing). `over`: the answer (text and thinking) passed `MAX_RESPONSE_BYTES`, or the raw stream, an unfinished
    line or one event passed its own, higher bound (STREAM_FACTOR times for the stream: events carry more than their text). `live` is set once the
    response is known to be a stream. Any odd data (`choices` that is no list, a usage that is no number) is ignored."""

    def __init__(self, on_event):
        self.on_event, self.live, self.over, self.done, self.loose = on_event, False, False, False, False
        self.parts, self.size, self.raw, self.error, self.finished = [], 0, 0, "", False
        self._held, self._data, self._data_size = bytearray(), [], 0

    def feed(self, chunk):
        self.raw += len(chunk)
        self._held += chunk         # in place: a line that comes in many small pieces is not copied for each
        if b"\n" in chunk:
            *lines, self._held = self._held.split(b"\n")
            for line in lines:
                self._line(line.rstrip(b"\r"))
        if self.raw > STREAM_FACTOR * MAX_RESPONSE_BYTES or len(self._held) > MAX_RESPONSE_BYTES:
            self.over = True

    def end(self):
        """The connection ended: what is held is the last line, and an event that no blank line closed."""
        if self._held:
            self._line(self._held.rstrip(b"\r"))
            self._held = bytearray()
        self._dispatch()

    def _line(self, line):
        if not line:
            self._dispatch()
        elif line.startswith(b"data:"):
            self._data.append(line[5:].removeprefix(b" "))
            self._data_size += len(line)
            self.over = self.over or self._data_size > MAX_RESPONSE_BYTES

    def _dispatch(self):
        data, self._data, self._data_size = b"\n".join(self._data).strip(), [], 0
        if data == b"[DONE]":
            self.finished = self.done = True
            return
        ev = _event(data) if data else None
        if ev is None:
            return
        if isinstance(ev.get("error"), (dict, str)):
            err = ev["error"]
            self.error = str(err.get("message") if isinstance(err, dict) else err)
        usage = ev.get("usage")
        if isinstance(usage, dict):
            _tell_figures(self.on_event, usage.get("prompt_tokens"), usage.get("completion_tokens"))
        choices = ev.get("choices")
        for choice in choices if isinstance(choices, list) else ():
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            delta = delta if isinstance(delta, dict) else {}
            think = next((delta[k] for k in ("reasoning_content", "reasoning") if isinstance(delta.get(k), str) and delta[k]), "")
            text = delta["content"] if isinstance(delta.get("content"), str) else ""
            self.loose = self.loose or bool(text and self.finished)
            for kind, piece in (("thinking", think), ("text", text)):
                if piece:
                    _tell(self.on_event, kind, piece)
                    self.size += len(piece)
                    if kind == "text":
                        self.parts.append(piece)
            self.over = self.over or self.size > MAX_RESPONSE_BYTES
            if choice.get("finish_reason"):
                self.finished = True

    @property
    def text(self):
        return "".join(self.parts)


class OpenAIBrain(Brain):
    """OpenAI-compatible /v1/chat/completions over http.client, so that a cancel can cut the connection and a local server stops
    generating. Redirects are refused: one could forward the key to another host. With a sink the request says `stream: true` and the answer is read as
    server-sent events as it comes; a server that answers with a plain completion is read as ever, and one that refuses `stream` (NO_STREAM) is
    asked again without it, and not asked to stream again in this session."""

    streams = True

    def __init__(self, name, url, model, api_key_env=None, vision=False, cost=0.0, timeout=120.0, local=False, context=32_000, effort=None, api_key_file=None):
        if effort is not None and effort not in _EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(_EFFORTS)}")
        url = chat_completions_url(check_http_url(url, "url"))
        u = urlsplit(url)
        super().__init__(name, vision, cost, timeout, local or local_brain(url), context)
        self.url, self.model, self.api_key_env, self.api_key_file, self.effort = url, model, api_key_env, api_key_file, effort
        self.where = f"{u.scheme}://{u.hostname}{f':{u.port}' if u.port else ''}"   # no userinfo, no query: safe to print
        self.sse = True     # False once the server has refused `stream: true`
        self._effort_lock, self._effort_rejected = threading.Lock(), False

    def _call(self, system, prompt, images, cancel, on_event=None, model=None, effort=None):
        return self._complete([{"role": "system", "content": system}, {"role": "user", "content": _content(prompt, images)}], cancel, on_event, model, effort)

    def chat(self, conversation, system, prompt, images, cancel, on_event=None, model=None, effort=None):
        """The whole record goes with every question: the recap in front of the first message, then each exchange, then the prompt."""
        lead, messages = conversation.lead(), [{"role": "system", "content": system}]
        for text, pictures, answer in conversation.history():
            messages += [{"role": "user", "content": _content(lead + text, pictures)}, {"role": "assistant", "content": answer}]
            lead = ""
        messages.append({"role": "user", "content": _content(lead + prompt, images)})
        return self._complete(messages, cancel, on_event, model, effort)

    def _complete(self, messages, cancel, on_event=None, model=None, effort=None):
        effort, key = effort or self.effort, self._key()

        patience = _Patience(self.timeout)      # one for the request and its retry without `stream`

        def post(sse):
            payload = {"model": model or self.model, "stream": sse is not None, "messages": messages}
            with self._effort_lock:
                if effort is not None and not self._effort_rejected:
                    payload["reasoning_effort"] = effort
            body = json.dumps(payload).encode()
            headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if sse is not None else "application/json",
                       "User-Agent": "tmk-brain/0.1"}
            if key:
                headers["Authorization"] = "Bearer " + key
            return self._post(body, headers, cancel, patience, sse)
        sse = _SSE(on_event) if on_event is not None and self.sse else None
        status, raw = post(sse)
        if effort is not None and status in (400, 422) and b"reasoning_effort" in raw.lower():
            self._disable_effort()
            status, raw = post(sse)
        if sse is not None and status in NO_STREAM:
            sse = None
            status, raw = post(None)
            if status == 200:
                self.sse = False        # remembered only when the plain request worked: a server that is down says nothing of `stream`
        if 300 <= status < 400:
            raise BrainError(f"{self.name}: refusing to follow the HTTP {status} redirect from {self.where}")
        if status != 200:
            raise BrainError(f"{self.name}: HTTP {status} from {self.where}: {_shown(raw.decode(errors='replace').strip(), key)}")
        if sse is not None and sse.live:
            text = self._streamed(sse, key)
        else:
            if len(raw) > MAX_RESPONSE_BYTES:
                raise BrainError(f"{self.name}: answer is over {MAX_RESPONSE_BYTES} bytes")
            try:
                text = json.loads(raw)["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError):
                raise BrainError(f"{self.name}: answer is not a chat completion") from None
        if not isinstance(text, str) or not text.strip():
            raise BrainError(f"{self.name}: empty answer")
        return text

    def _key(self):
        """The key, read now (the environment variable, or the key file) and never kept: None when the entry names none. The error names the variable or the file, never a key."""
        if self.api_key_env:
            if not (key := os.environ.get(self.api_key_env)):
                raise BrainError(f"{self.name}: environment variable {self.api_key_env} is not set")
        elif self.api_key_file:
            try:
                with open(os.path.expanduser(self.api_key_file), encoding="utf-8") as f:
                    key = f.read(4097).strip()
            except (OSError, UnicodeDecodeError):
                raise BrainError(f"{self.name}: the key file {self.api_key_file} cannot be read") from None
            if not key or len(key) > 4096 or not key.isprintable():
                raise BrainError(f"{self.name}: the key file {self.api_key_file} does not hold one key on one line")
        else:
            return None
        return key

    def _disable_effort(self):
        with self._effort_lock:
            if self._effort_rejected:
                return
            self._effort_rejected = True
        print(f"{self.name}: server rejected reasoning_effort; retrying without it and omitting it from future requests", file=sys.stderr, flush=True)

    def _streamed(self, sse, key):
        """The text of a stream that was read to its end: an error the server sent, too much, or an end before the answer was whole is a BrainError."""
        if sse.error:
            raise BrainError(f"{self.name}: {_shown(sse.error, key)}")
        if sse.over:
            raise BrainError(f"{self.name}: answer is over {MAX_RESPONSE_BYTES} bytes")
        if not sse.finished:
            raise BrainError(f"{TRANSPORT} {self.name}: the stream ended before the answer was complete ({self.where})")
        return sse.text

    def _post(self, body, headers, cancel, patience, sse=None):
        """(status, body). The request runs in a thread; cancel or `patience` running out (`self.timeout` seconds without a byte, or MAX_ANSWER in all)
        shuts its socket down, which ends the call at
        once and tells the server to stop. A connect that hangs (host switched off) has no socket to shut: the thread is left to its
        own short timeout, and never sends. Error text names the exception class only, never its message. A 200 that is `text/event-stream`, asked
        for with `sse`, is read in pieces into it (and its body is b"") up to its `[DONE]`; when the answer was finished (`finish_reason`) and only the
        end of the connection is missing (patience ran out, or a connection that broke), that answer stands."""
        u = urlsplit(self.url)
        conn = (HTTPSConnection if u.scheme == "https" else HTTPConnection)(u.hostname, u.port, timeout=min(CONNECT_TIMEOUT, self.timeout))
        out, dropped, held, why = {}, threading.Event(), [], None
        patience.sign()

        def streamed():
            return sse is not None and sse.live and (sse.done or (sse.finished and not sse.loose))

        def work():
            r = None
            try:
                conn.connect()
                held.append(conn.sock)      # http.client forgets it after the headers of an HTTP/1.0 or `Connection: close` answer: this one is ours to cut
                if dropped.is_set():
                    return conn.close()
                conn.sock.settimeout(self.timeout)
                conn.request("POST", u.path + (f"?{u.query}" if u.query else ""), body, headers)
                r = conn.getresponse()
                patience.sign()
                if sse is not None and r.status == 200 and (r.getheader("Content-Type") or "").lower().startswith("text/event-stream"):
                    sse.live = True
                    while not (sse.done or sse.over or sse.error or dropped.is_set()) and (chunk := r.read1(65536)):
                        if not streamed():      # after the finished answer a keep-alive is no sign of an answer coming
                            patience.sign()
                        sse.feed(chunk)
                    sse.end()
                    out["res"] = (200, b"")
                else:
                    out["res"] = (r.status, r.read(MAX_RESPONSE_BYTES + 1))
            except Exception as e:      # noqa: BLE001  (whatever the server sent, this thread ends in a BrainError and not a KeyError of the caller)
                if streamed():
                    sse.end()
                    out["res"] = (200, b"")
                else:
                    out["err"] = e
            finally:
                if r is not None:
                    r.close()

        t = threading.Thread(target=work, daemon=True)
        t.start()
        while t.is_alive():
            t.join(_POLL)
            if t.is_alive() and (cancel.is_set() or (why := patience.spent())):
                dropped.set()
                for sock in held:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                if cancel.is_set():
                    raise Cancelled(f"{self.name}: cancelled")
                if not streamed():
                    raise BrainError(f"{TRANSPORT} {self.name}: timed out, {why} ({self.where})")
                t.join(1)       # the answer was finished: only the end of the connection did not come
                break
        conn.close()
        if "res" in out:
            return out["res"]
        e = out.get("err")
        if e is None:       # the thread did not end after the cut
            raise BrainError(f"{TRANSPORT} {self.name}: timed out, {why} ({self.where})")
        if not isinstance(e, (OSError, HTTPException)):     # it answered, and not with anything this can read
            raise BrainError(f"{self.name}: cannot read its answer ({self.where}): {e.__class__.__name__}")
        raise BrainError(f"{TRANSPORT} {self.name}: {'timed out' if isinstance(e, TimeoutError) else 'cannot reach it'} ({self.where}): {e.__class__.__name__}")


_COMMON = {"name", "kind", "cost", "timeout", "local", "context"}
_KEYS = {"claude": _COMMON | {"model", "exe", "vision", "effort"}, "openai": _COMMON | {"url", "model", "api_key_env", "api_key_file", "vision", "effort"},
         "command": _COMMON | {"command"}}
_REQUIRED = {"claude": (), "openai": ("url", "model"), "command": ("command",)}
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def _brain_from(table, number, seen):
    name = table.get("name")
    if not isinstance(name, str) or not re.match(r"^[A-Za-z0-9_.-]{1,40}$", name):
        raise BrainError(f"brain #{number}: 'name' must be a short word (letters, digits, _ . -)")
    if name in seen:
        raise BrainError(f"brain {name!r}: name is used twice")

    def bad(key, why):
        return BrainError(f"brain {name!r}: {key} {why}")

    kind = table.get("kind")
    if kind not in _KEYS:
        raise bad("kind", f"must be one of {', '.join(_KEYS)}")
    for key in table:
        if key not in _KEYS[kind]:      # (echoed only when it is shaped like a setting: a line pasted with a secret as its name must not come back in an error)
            raise bad(key if isinstance(key, str) and re.fullmatch(r"[a-z][a-z_]{0,23}", key) else "a key", f"is not a key of a {kind} brain (allowed: {', '.join(sorted(_KEYS[kind]))})")
    for key in _REQUIRED[kind]:
        if key not in table:
            raise bad(key, "is required")
    for key in ("model", "exe", "url", "command", "api_key_env", "api_key_file"):
        if key in table and (not isinstance(table[key], str) or not table[key].strip()):
            raise bad(key, "must be a non-empty string")
    for key in ("cost", "timeout"):
        v = table.get(key, 1)
        for m, n in (v.items() if key == "cost" and isinstance(v, dict) and 0 < len(v) <= 16 else (("", v),)):      # a cost is a number, or {model = number}
            if (m and not _MODEL_NAME.fullmatch(m)) or isinstance(n, bool) or not isinstance(n, (int, float)) or n < (key == "timeout"):
                raise bad(key, "must be a number" + (" of at least 0, or a table of model = number" if key == "cost" else " of at least 1 second"))
    if "context" in table and (isinstance(table["context"], bool) or not isinstance(table["context"], (int, float)) or table["context"] < MIN_CONTEXT):
        raise bad("context", f"must be a number of tokens, at least {MIN_CONTEXT}")
    for key in ("vision", "local"):
        if key in table and not isinstance(table[key], bool):
            raise bad(key, "must be true or false")
    if "effort" in table and table["effort"] not in _EFFORTS:
        raise bad("effort", f"must be one of {', '.join(_EFFORTS)}")
    if "api_key_env" in table and "api_key_file" in table:
        raise bad("api_key_file", "cannot go with api_key_env: name one place for the key")
    if "api_key_env" in table and not _ENV_NAME.match(table["api_key_env"]):   # never echo it: it may be the key itself
        raise bad("api_key_env", "must be the NAME of an environment variable such as GEMINI_API_KEY, not the key itself")
    opts = {k: v for k, v in table.items() if k not in ("name", "kind")}
    try:
        if kind == "openai":
            return OpenAIBrain(name, **opts)
        return CommandBrain(name, **opts) if kind == "command" else ClaudeBrain(name, **opts)
    except (ProposerError, ValueError) as e:
        raise bad("url" if kind == "openai" else "command", f"is not usable: {e}") from None


def load_brains(path=None) -> list[Brain]:
    """The brains of brains.toml (`read_tables`)."""
    brains = []
    for n, t in enumerate(read_tables(path), 1):
        brains.append(_brain_from(t, n, {b.name for b in brains}))
    return brains


def read_tables(path=None) -> list[dict]:
    """The `[[brain]]` tables of brains.toml. Without a path: the claude CLI when it is on PATH, else none."""
    if path is None:
        return [{"name": "claude", "kind": "claude"}] if shutil.which("claude") else []
    try:
        with open(path, "rb") as f:
            doc = tomllib.load(f)
    except OSError as e:
        raise BrainError(f"cannot read brain config {path}: {e.strerror}") from None
    except tomllib.TOMLDecodeError as e:
        raise BrainError(f"brain config {path} is not valid TOML: {e}") from None
    tables = doc.get("brain", [])
    stray = [k for k in doc if k != "brain"]
    if stray or not isinstance(tables, list) or not all(isinstance(t, dict) for t in tables):
        raise BrainError(f"brain config {path}: only [[brain]] tables are allowed" + (f" (found {stray[0]!r})" if stray else ""))
    return tables


_UI = re.compile(r"\b(table|chart|graph|plot|form|dashboard|button|buttons|ui|page|gauge|widget|visuali[sz]e)\b", re.IGNORECASE)
_BUILD = re.compile(r"\b(write|create|add|make|build|implement|code|compile|grow|extend)\b.*\b(command|tool|verb|builtin|function|script|program)\b"
                    r"|\b(new|custom) (command|tool|verb|builtin)\b", re.IGNORECASE)


def classify_task(text, attachments=()) -> str:
    """"vision" | "build" | "ui" | "command": a keyword guess, good enough to keep unlike tasks apart on the scorecard."""
    if any(a.mime.startswith("image/") for a in attachments):
        return "vision"
    return "ui" if _UI.search(text) else "build" if _BUILD.search(text) else "command"


def _clean(doc):
    """Check a stored scorecard; raises ValueError, TypeError, KeyError or AttributeError for anything that is not one."""
    tally = {}
    for task, per in doc["tally"].items():
        for name, v in per.items():
            tries, passes, secs = int(v["tries"]), int(v["passes"]), float(v["seconds"])
            if not 0 <= passes <= tries or secs < 0:
                raise ValueError("bad tally")
            tally.setdefault(str(task), {})[str(name)] = {"tries": tries, "passes": passes, "seconds": secs, "why": str(v["why"])}
    calls = []
    for c in doc["calls"][-KEEP_CALLS:]:
        call = {"time": float(c["time"]), "task": str(c["task"]), "brain": str(c["brain"]), "ok": bool(c["ok"]),
                "seconds": float(c["seconds"]), "why": str(c["why"])}
        calls.append(dict(call, corrected=True) if c.get("corrected") else call)
    return {"tally": tally, "calls": calls}


class Router:
    """Per (task, brain) tallies plus the last KEEP_CALLS calls, saved to the DocStore after every record.

    rank() draws one Beta(passes + 1, fails + 1) sample per brain (Thompson sampling) and subtracts a small cost and latency
    penalty. A brain whose last call failed on transport (see BrainError) sits out SIT_OUT seconds unless nothing else is left."""

    def __init__(self, brains, store, rng=None, clock=time.time, scrub=None, registry=None):
        """`scrub(text)`: what hides a secret in a text (the gate's); `record` stores nothing else. Without one a gate of the dev profile is used. `registry`
        (tmk/brainlayer.py): where `brains` come from when the person changes them while it runs (`sync`)."""
        self._brains, self.store, self.rng, self.clock = list(brains), store, rng or random.Random(), clock
        self.registry, self._seen = registry, None
        self.scrub = scrub or Gate().scrub
        self._lock, self._sync = threading.Lock(), threading.Lock()
        self._down = {}     # brain name -> time of its last transport failure; not saved, a restart gives every brain a chance
        try:
            self._doc = _clean(json.loads(store.get(SCORECARD) or b""))
        except (ValueError, TypeError, KeyError, AttributeError):
            self._doc = {"tally": {}, "calls": []}

    def _score(self, task, b):
        t = self._doc["tally"].get(task, {}).get(b.name)
        passes, tries, secs = (t["passes"], t["tries"], t["seconds"]) if t else (0, 0, 0.0)
        avg = secs / tries if tries else 0.0
        return (self.rng.betavariate(passes + 1, tries - passes + 1) - COST_PENALTY * b.cost
                - LATENCY_PENALTY * min(avg, LATENCY_CAP) / LATENCY_CAP)

    @property
    def brains(self) -> list[Brain]:
        """The brains in use. With a registry (brains.toml and brains.tmk) they are read again when its layer changed: a new list, so a thread that reads the old one keeps a whole list
        (a holder asks again each time: `Evolution` takes this function)."""
        if self.registry is not None:
            with self._sync:      # (the registry keeps what it built: two threads must not read it at once)
                if (now := self.registry.generation()) != self._seen:
                    self._seen = now
                    self._brains = self.registry.brains()
        return self._brains

    def rank(self, task, vision=False) -> list[Brain]:
        """Best first; [] when no brain can take it."""
        pool = [b for b in self.brains if b.vision or not vision]
        now = self.clock()
        pool = [b for b in pool if now - self._down.get(b.name, -SIT_OUT) >= SIT_OUT] or pool
        with self._lock:
            scored = [(-self._score(task, b), i, b) for i, b in enumerate(pool)]
        return [b for _, _, b in sorted(scored, key=lambda s: s[:2])]

    def record(self, brain, task, ok, seconds, why=""):
        """`brain` is a Brain or its name. `why` is str(BrainError) for a failure, so a transport failure is spotted by its prefix."""
        name, why, now = getattr(brain, "name", brain), self.scrub(why or "")[:200], self.clock()      # scrubbed whole, then clipped
        with self._lock:
            t = self._doc["tally"].setdefault(task, {}).setdefault(name, {"tries": 0, "passes": 0, "seconds": 0.0, "why": ""})
            t["tries"] += 1
            t["passes"] += bool(ok)
            t["seconds"] += float(seconds)
            t["why"] = why
            self._doc["calls"].append({"time": now, "task": task, "brain": name, "ok": bool(ok), "seconds": float(seconds), "why": why})
            del self._doc["calls"][:-KEEP_CALLS]
            if not ok and why.startswith(TRANSPORT):
                self._down[name] = now
            else:
                self._down.pop(name, None)
            self._save()

    def correct_last(self) -> bool:
        """The user retried or corrected: if the last call passed, it becomes a fail. Once; False when there is nothing to turn."""
        with self._lock:
            c = self._doc["calls"][-1] if self._doc["calls"] else None
            if not c or not c["ok"]:
                return False
            c.update(ok=False, why="corrected by the user", corrected=True)
            t = self._doc["tally"].get(c["task"], {}).get(c["brain"])
            if t and t["passes"] > 0:
                t["passes"] -= 1
                t["why"] = c["why"]
            self._save()
            return True

    def scores(self) -> list[dict]:
        with self._lock:
            return [{"task": task, "brain": name, "tries": t["tries"], "passes": t["passes"], "seconds": round(t["seconds"], 3),
                     "avg_seconds": round(t["seconds"] / t["tries"], 3), "why": t["why"]}
                    for task, per in sorted(self._doc["tally"].items()) for name, t in sorted(per.items())]

    def _save(self):
        self.store.put(SCORECARD, json.dumps(self._doc).encode())
