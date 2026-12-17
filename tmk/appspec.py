"""A spec folder: one app of the desktop written as a few commented TOML files, compiled into the definition of tmk/apps.py. No second app system: each
file holds keys of that definition under their own names, and `apps.validate_app` and `apps.trial` judge the result. The guide is examples/apps/README.md.

  app.toml       [app] name, version, summary (`about`), title, key?; [permissions] host?, ask?, read?, write?, tools?, hosts?
  view.toml      [[view]], one per block        state.toml?  [state]       data.toml?  tick, [data]
  handlers.toml? [on.NAME], [keys], [[triggers]]   style.toml?  icon, [window], panel?, face?
  tests.spec     `input | expected` lines, each on a fresh app               CHANGELOG.md  "## VERSION", the newest first

load() reads a folder, compiles it and checks all of it: what the app does against what it says it needs, that against the policy, and its tests. It
writes nothing and runs nothing outside (the effects of a test are compared, never carried out). `[permissions] hosts` goes into the definition as `hosts`
only when the app asks (`ask = true`): one that does not has no use for it. A test opens the app with its `at: open` triggers; its input words are [Button], (field=value),
<answer> (to the last quiet read or request), {click ID} {open ID} {toggle ID} (a table row or a tree item, by its hidden id), {size 60x20} (the body of the window is that many columns and rows: in an open window a temporary size, `resized` runs),
`fail` (the last request fails), `every` (the timers are due), `tick`, `wait SECONDS` (the clock ticks that long) and a key. A test sends no size unless it says so. A brain's `use` fires the same words at an open window (`play_lines`), and has `fits` too, and `{shot}`, `{shot [Label]}` and `{shot desk}` (a picture of the window, of a control of its face and of the desktop: a brain that can look at images gets it, `_Using.shot`); on the window of a face [Button] and (field=value) press the controls of its page (`_Using.press`), found by their label as `layout` shows it. The typed line `:app DIR` installs the result;
`python -m tmk.appspec DIR` only checks. The permissions are a reader's summary and an early answer: what a running app does is still judged line
by line, with the real values, by `Gate.judge`."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from . import apps as A
from . import policy as P
from . import uifiles
from .netaccess import MAX_APP_HOSTS, clean_host
from .ui_schema import slots

PARTS = {"state.toml": ("state",), "data.toml": ("data", "tick"), "handlers.toml": ("on", "keys", "triggers"), "view.toml": ("view",), "style.toml": ("icon", "window", "panel", "face")}
HOME = {key: file for file, keys in PARTS.items() for key in keys} | dict.fromkeys(("title", "about", "key", "hosts"), "app.toml")      # where a key is written
NEEDED = ("app.toml", "view.toml", "tests.spec", "CHANGELOG.md")
FILE_MAX, TESTS_MAX, TESTS_SECONDS, WAIT_MAX = 2 * A.DEF_MAX, 200, 5.0, 10     # WAIT_MAX: seconds of `wait` in one word of a test, and in one `use`
TESTS_TOKENS = 1_000_000_000      # tokens of the app engine that the tests of one app may spend in all (about 20 s of the lane, which has no thread of ours to time: a click that draws a frame costs 1 to 6 million)
SHOTS = 4      # pictures of the desktop that `{shot}` makes for one turn (every one is image tokens)
VERSION = re.compile(r"\d{1,6}(\.\d{1,6}){0,2}")
FILLS = ("", "../" * 8, "a /")      # what a {slot} may turn into: nothing, a way up to the root, one word more
MARKED = re.compile(r"(.*?)\|\s*([!~] .*)")      # `input | ! run a | b`: what is expected may hold a bar when it starts with ! or ~
BRACKETED = re.compile(r"\[[^\]]*\]|\([^()]*\)|\{[^{}]*\}|<[^<>]*>")
WORD = re.compile(r"\[([^\]\s][^\]]*)\]|\(([^()\s][^()]*)\)|<(|[^<>\s][^<>]*)>|\{([^{}\s][^{}]*)\}|(\S+)")      # [Button] (field=value; ...) <answer> {click ID} key
ROW_ACTS = {"click": ("table", "tree"), "open": ("table",), "toggle": ("tree",)}      # {act ID}: what can be done, and to which blocks


class SpecError(ValueError):
    """What is wrong with a folder: one plain sentence a line, each saying where."""


@dataclass(frozen=True)
class Spec:
    name: str
    version: str
    definition: dict      # what tmk/apps.py runs
    tests: int            # how many passed
    hosts: tuple = ()     # the hosts it says it needs ([permissions] hosts): `:app` asks the user about the ones not allowed yet


def load(folder, policy, writers=(), host_problem=None) -> Spec:
    """The compiled app of a folder that passes every check, or SpecError. `policy`: the effective one the app will run under. `writers`: the
    grown tools that may change files (`Runtime.writers()`); a check without a session knows none, and `:app` checks again with them.
    `host_problem`: `Gate.host_problem` (why a host may not be fetched under the policy and the flags of this session), for the same reason."""
    try:
        folder = Path(folder).expanduser().resolve()
        if not folder.is_dir():
            raise SpecError(f"{folder} is not a folder")
        there = {f.name for f in folder.iterdir()}      # a link that points nowhere is there too
    except SpecError:
        raise
    except (OSError, RuntimeError, ValueError) as e:      # ~somebody who is not a user here is a RuntimeError, a NUL in the path a ValueError
        raise SpecError(f"the folder cannot be read ({getattr(e, 'strerror', None) or e})") from None
    if extra := sorted(f for f in there if f.endswith(".toml") and f != "app.toml" and f not in PARTS):
        raise SpecError(f"{extra[0]}: not a file of an app; the files are app.toml, {', '.join(PARTS)}")
    app, permissions = _manifest(folder)
    definition = {"title": app["title"], **({"about": app["summary"]} if app["summary"] else {}), **({"key": app["key"]} if "key" in app else {}),
                  **({"hosts": list(permissions["hosts"])} if permissions["ask"] else {})}      # an app that does not ask has no use for hosts
    for file, keys in PARTS.items():
        if file in NEEDED or file in there:
            part = _table(file, _toml(folder, file), keys)
            if bad := [k for k in ("state", "data") if not isinstance(part.get(k, {}), dict)]:      # validate_app says one sentence for both
                raise SpecError(f"{file}: {bad[0]} must be a table, [{bad[0]}]")
            definition |= part
    try:
        A.validate_app(definition)
    except A.AppError as e:
        key = re.split(r"[.:[]", str(e))[0]
        raise SpecError(f"{HOME.get(key, folder.name)}: {'summary' + str(e)[5:] if key == 'about' else e}") from None
    _changelog(_text(folder, "CHANGELOG.md"), app["version"])
    problems = _permitted(definition, permissions, policy, writers, host_problem) or [f"view.toml or handlers.toml: opened, the app failed {p}" for p in A.trial(definition)[:1]]
    if not problems:
        count, problems = run_tests(definition, _text(folder, "tests.spec"))
    if problems:
        raise SpecError("\n".join(problems))
    return Spec(app["name"], app["version"], definition, count, tuple(definition.get("hosts", ())))


# ---- the files -------------------------------------------------------------------------------------------------------------------------

def _text(folder, file):
    path = folder / file
    try:
        if path.is_symlink() or not path.is_file():      # a link could bring any file of this computer into a message
            raise SpecError(f"{file}: " + ("must be a plain file" if path.exists() or path.is_symlink() else "is missing"))
        with path.open("rb") as f:
            data = f.read(FILE_MAX + 1)
        if len(data) > FILE_MAX:
            raise SpecError(f"{file}: is over {FILE_MAX // 1024} KB")
        return data.decode("utf-8").replace("\r\n", "\n")
    except OSError as e:
        raise SpecError(f"{file}: cannot be read ({e.strerror})") from None
    except UnicodeDecodeError:
        raise SpecError(f"{file}: is not UTF-8 text") from None


def _toml(folder, file):
    text = _text(folder, file)
    try:
        doc = tomllib.loads(text)
        json.dumps(doc, allow_nan=False)
    except tomllib.TOMLDecodeError as e:
        raise SpecError(f"{file}: is not valid TOML: {e}") from None
    except TypeError:
        raise SpecError(f"{file}: holds a date or a time; write it as text, in quotes") from None
    except (ValueError, RecursionError):
        raise SpecError(f"{file}: holds a number that is not finite, or is nested too deeply") from None
    return doc


def _table(where, table, optional, required=()):
    if not isinstance(table, dict):
        raise SpecError(f"{where}: must be a table")
    if extra := sorted(set(table) - {*optional, *required}):
        raise SpecError(f"{where}: unknown key {extra[0]!r}; it may hold {', '.join((*required, *optional))}")
    if missing := [k for k in required if k not in table]:
        raise SpecError(f"{where}: needs {missing[0]!r}")
    return table


def _manifest(folder):
    doc = _table("app.toml", _toml(folder, "app.toml"), ("permissions",), ("app",))
    app = _table("app.toml: [app]", doc["app"], ("key",), ("name", "version", "summary", "title"))
    if not isinstance(app["name"], str) or not A.NAME.fullmatch(app["name"]):
        raise SpecError("app.toml: name is a lowercase letter and up to 15 letters, digits or _")
    if app["name"] != folder.name:      # a copied folder whose name was not changed would replace the app it was copied from
        raise SpecError(f"app.toml: name is {app['name']!r} but the folder is {folder.name!r}; give both the same name")
    if not isinstance(app["version"], str) or not VERSION.fullmatch(app["version"]):
        raise SpecError('app.toml: version is text such as "1.2.0"')
    asked = _table("app.toml: [permissions]", doc.get("permissions", {}), ("host", "ask", "read", "write", "tools", "hosts"))
    for k in ("host", "ask"):
        if type(asked.get(k, False)) is not bool:
            raise SpecError(f"app.toml: [permissions] {k} is true or false")
    for k in ("read", "write", "tools", "hosts"):
        if not isinstance(asked.get(k, []), list) or not all(isinstance(x, str) for x in asked.get(k, [])):
            raise SpecError(f"app.toml: [permissions] {k} is a list of texts")
    if len(asked.get("hosts", [])) > MAX_APP_HOSTS:
        raise SpecError(f"app.toml: [permissions] hosts: at most {MAX_APP_HOSTS} hosts")
    hosts = []
    for h in asked.get("hosts", []):      # plain host names only: an app never names a wildcard (the user may type one)
        host, why = clean_host(h)
        if why:
            raise SpecError(f"app.toml: [permissions] hosts: {h[:60]!r}: {why}")
        hosts.append(host)
    return app, {"host": False, "ask": False, "read": [], "write": [], "tools": [], **asked, "hosts": list(dict.fromkeys(hosts))}


def _changelog(text, version):
    newest = re.search(r"^##[ \t]+(\S+)", text, re.MULTILINE)
    if not newest or newest[1] != version:
        raise SpecError(f'CHANGELOG.md: the first "## " heading must be this version, "## {version}", with a line that says what changed')


# ---- what the app may do ------------------------------------------------------------------------------------------------------------------

def _steps(steps, where):
    """(where, step) of every step, the nested ones too."""
    for n, s in enumerate(steps):
        yield f"{where}[{n}]", s
        for part in ("then", "else"):
            yield from _steps(s.get(part, ()), f"{where}[{n}].{part}")


def _permitted(defn, asked, policy, writers=(), host_problem=None) -> list:
    """Problems: what the app does that [permissions] does not say, and what it says that the policy does not allow."""
    try:      # the kernel's own reading of a line (policy.check_line), with the declared folders as the scope
        wants = replace(P.CEILING, name="[permissions]", summary="what the app says it needs", read=tuple(asked["read"]), write=tuple(asked["write"]), build=False)
    except P.PolicyError as e:
        return [f"app.toml: [permissions] {e}"]
    problems = []
    if not asked["host"] and (host := sorted(s for s in A.bindings(defn).values() if s.startswith("host."))):
        problems.append(f"data.toml: it reads {host[0]}; say host = true under [permissions] in app.toml")
    for name, handler in defn.get("on", {}).items():
        for where, step in _steps(handler["do"], f"handlers.toml: on.{name}.do"):
            if "ask" in step and not asked["ask"]:
                problems.append(f"{where}: it asks a brain; say ask = true under [permissions] in app.toml")
            elif "run" in step and (why := _line_problem(wants, step, tuple(asked["tools"]), tuple(writers))):
                problems.append(f"{where}: {step['run']!r}: {why}")
            for n, path in enumerate(step.get("attach", ())):      # a file a brain reads is a file `cat` reads; a computed path is any a {slot} could be, after the /
                computed = A.is_expr(path)
                if why := _line_problem(wants, {"run": "cat /{path}" if computed else "cat {path}"}, (), (), FILLS if computed else (path,)):
                    problems.append(f"{where}.attach[{n}]: {path!r}: {why}")
    both = policy.narrow(wants)
    for k in ("read", "write"):
        if getattr(both, k) != getattr(wants, k):
            problems.append(f"app.toml: it wants to {k} {' '.join(getattr(wants, k))}, and the policy {policy.name} allows only {' '.join(getattr(policy, k)) or 'nothing'}")
    for h in asked["hosts"] if host_problem else ():      # what the session's policy and flags would refuse to fetch: the app could never work, so it is not installed
        if why := host_problem(h):
            problems.append(f"app.toml: [permissions] hosts: it wants to fetch {h}, and {why}")
    if asked["ask"] and policy.brain_calls == 0:
        problems.append(f"app.toml: it wants to ask a brain, and the policy {policy.name} allows no brain call")
    return problems


def _filled(step, fills=FILLS) -> list:
    """The lines a `run` step may become, each {slot} replaced by each of `fills`."""
    lines = []
    for fill in fills:
        line = step["run"]
        for slot in slots(line):
            line = line.replace(f"{{{slot}}}", fill)
        lines.append(line)
    return lines


def _cwd(wants, step) -> tuple:
    """Where the shell may stand: nobody knows where it stands when an app runs a line, so a path must be a full one; unless the line is a quiet read of an app that may read the whole disk, or the app may write the whole disk too (a file manager): a path that does not start with / is some place inside it."""
    return ("/",) if "/" in wants.read and ("/" in wants.write or "into" in step) else ()


def _line_problem(wants, step, tools, writers=(), fills=FILLS) -> str:
    lines = _filled(step, fills)
    refused = [P.refusal(line) for line in lines]
    if all(refused):      # whatever the app puts in it; `> {path}` is refused for an empty path only, and the shell says so then
        return f"the shell refuses it: sh: {refused[0]}"
    cwd = _cwd(wants, step)
    for line in lines:
        try:
            fx = P.check_line(wants, line, cwd, tools, writers=writers)
        except P.Denied as e:
            fx = P.line_effects(line, cwd, tools, writers=writers)
            return f"{e}" + ("; write full paths, such as /tmp/notes" if "relative path" in fx.opaque else "" if fx.opaque or fx.splice
                             else "; a command you grew goes in tools under [permissions]" if fx.code else "; say so under [permissions] in app.toml")
        if "into" in step and (why := "it would write files" if fx.writes or fx.writer else P.quiet_problem(line)):
            return f"a line with into only reads: {why}"
    return ""


def folder_of(path, looked=False) -> str:
    """The folder that [permissions] says for a path a line names. A path a line reads or writes is a file as far as anyone can tell, so its folder is the one it lies in (/tmp/boff: /tmp), which is how scopes are judged (a folder covers all beneath it) and how apps declare; a path a line only lists (`looked`: ls, stat, cd) is a folder already. A file at the top of the disk keeps its own path: its folder would be the whole disk."""
    path = P.norm(path)
    parent = path.rsplit("/", 1)[0] or "/"
    return path if looked or parent == "/" else parent


def needed(defn, asked=None, writers=()) -> dict:
    """The [permissions] an app needs: `asked` (as `_manifest` reads them, or none) with what its steps do added, by the same reading of a line that `_permitted` judges them with: `host` and `ask` when it uses them, the folders (`folder_of`) its lines read and write,
    the commands they run that no builtin answers to (grown tools: `tools`), and the folder of each static path a brain reads (`attach`). It never adds the whole disk, a path a {slot} may be anything of, or a host: those are for a person to say, and `_permitted` still refuses the app until they do."""
    got = {"host": False, "ask": False, "read": [], "write": [], "tools": [], "hosts": [], **(asked or {})}
    try:
        wants = replace(P.CEILING, name="[permissions]", summary="what the app says it needs", read=tuple(got["read"]), write=tuple(got["write"]), build=False)
    except P.PolicyError:
        return got      # `_permitted` says what is wrong with them
    out = {k: list(v) if isinstance(v, list) else v for k, v in got.items()}
    out["host"] = got["host"] or any(s.startswith("host.") for s in A.bindings(defn).values())

    def add(key, path, looked=False):
        folder = folder_of(path, looked)
        if P.in_scope(P.norm(path), out[key]):
            return      # a file that is declared is covered: its folder is not wanted too
        if folder != "/" and not P.in_scope(folder, out[key]):
            out[key].append(folder)
    for handler in defn.get("on", {}).values():
        for _, step in _steps(handler["do"], ""):
            out["ask"] = out["ask"] or "ask" in step
            for path in step.get("attach", ()):
                if not A.is_expr(path):
                    add("read", path)
            for line in _filled(step) if "run" in step else ():
                cwd, tools = _cwd(wants, step), tuple(out["tools"])
                fx = P.line_effects(line, cwd, tools, writers=writers)
                if new := [w for w in fx.unknown if w not in out["tools"]]:
                    out["tools"] += sorted(new)
                    fx = P.line_effects(line, cwd, tuple(out["tools"]), writers=writers)
                for path in fx.reads:
                    add("read", path)
                for path in fx.listed:
                    add("read", path, looked=True)
                for path in fx.writes:
                    add("write", path)
    return {k: v[:len(got[k])] + sorted(v[len(got[k]):]) if isinstance(v, list) else v for k, v in out.items()}      # what was asked keeps its place; what was added follows, sorted


# ---- tests.spec ---------------------------------------------------------------------------------------------------------------------------

def run_tests(defn, text) -> tuple:
    """(how many tests, problems) of the `input | expected` lines, each on an app just opened with the sample data of apps.sample (SOURCES, and FACT_SAMPLES for the panel apps)."""
    lines = [(n, s) for n, s in enumerate(map(str.strip, text.split("\n")), 1) if s and not s.startswith("#")]
    if not 0 < len(lines) <= TESTS_MAX:
        return 0, [f"tests.spec: needs 1 to {TESTS_MAX} lines of the form `input | expected`"]
    problems, end, tokens = [], time.thread_time() + TESTS_SECONDS, [0]

    def over():      # this thread's own work, and the app engine's (its tokens: about 20 s of the lane in all), which no clock of this thread sees
        return time.thread_time() > end or tokens[0] > TESTS_TOKENS
    for n, line in lines:
        given, expected = _split(line)
        why = _test(defn, given, expected, tokens, over) if expected else "is not `input | expected`"
        if over():
            what = f"more than {TESTS_SECONDS:g} seconds of this host's time" if time.thread_time() > end else "more than the app engine's budget for tests"      # (what stopped them)
            problems.append(f"tests.spec line {n}: the tests take {what}; use fewer or smaller ones")
            break
        if why:
            problems.append(f"tests.spec line {n}: {why}")
    return len(lines), problems[:20]


def _test(defn, given, expected, tokens, over) -> str:
    data = {name: A.sample(source) for name, source in A.bindings(defn).items()}
    now = [A._SAMPLE_NOW]
    app = A.Instance("test", defn, clock=lambda: now[0], checked=True)
    app._tokens = tokens
    effects, why = _play(app, given, app.start(data) + app.opened(), lambda seconds: _later(app, data, now, seconds), data, over)
    return why or _expect(app, effects, expected)


def _later(app, data, now, seconds):
    """`wait SECONDS` in a test: the sample clock moves and the tick runs as often as it falls in it (a timer is 5 minutes at least: none is due)."""
    now[0] += seconds
    tick = app.defn.get("tick")
    return [e for _ in range(int(seconds * 1000 // tick) if tick else 0) for e in app.tick(data)]


def _play(app, given, effects, wait, data=None, over=lambda: False):
    """The words of `given` fired at `app` in order: (the effects of the last, why one failed). `data`: the sample readings of a test; None is an open window
    (`play_lines`), which has no sample words (`<answer>`, `fail`, `tick`, `every` invent what the app got)."""
    words, raw = WORD.finditer(given), False      # `raw`: `effects` are as the last word made them, the steps behind their visible lines not yet taken
    for m in words:
        button, form, answer, row, key = m.groups()
        if key == "|" and "|" not in app.defn.get("keys", {}):      # (a bar between two words, as a brain writes `(name=milk) | [Save] | ~ milk`: the words are in order anyway; an app may still map the key `|`)
            continue
        if raw and not (key == "fail" and _failing_line(effects)):      # a test runs no line: the steps behind one go on as if it ran, unless the next word is that line failing
            effects, raw = ran(app, effects), False
        frame, why = app.frame(), ""
        if frame["error"] or over():
            break
        if data is None and (answer is not None or key in ("tick", "every", "fail")):
            why = "is for tests.spec only: it invents what the app got (an open window has a clock of its own: wait)"
        elif button:
            effects, why = _click(app, frame, button)
        elif form:
            effects, why = _submit(app, frame, form)
        elif row and row.startswith("size "):
            effects, why = _size(app, row[5:])
        elif row and (row == "shot" or row.startswith("shot ")):
            effects, why = app.shot(row[4:]) if hasattr(app, "shot") else ([], "is for a brain's use only (a test cannot take a picture)")
        elif row:
            effects, why = _row(app, frame, row)
        elif answer is not None:
            read = next((e for e in reversed(effects) if e.kind in ("read", "request", "fetch")), None)      # a quiet read, or a request
            effects, why = ((app.reply(read, answer, None) if read.kind != "read" else app.result(read.into, answer)), "") if read else ([], "no quiet read or request waits for an answer")
        elif key in app.defn.get("keys", {}):      # (a key of the app comes first: the words below are longer than any key name, so none is ever one)
            effects = app.event(frame["rev"], key=key)
        elif key == "wait":
            word = next(words, None)
            seconds = float(word[0]) if word and re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,3})?", word[0]) else 0.0
            effects, why = (wait(seconds), "") if 0 < seconds <= WAIT_MAX else ([], f"is wait SECONDS, from more than 0 to {WAIT_MAX} (wait 1)")
        elif key == "tick":
            effects = app.tick(data)
        elif key == "every":
            effects = [e for n, _ in app.timers() for e in app.timer(n)]
        elif key == "fail":
            failed = _failing_line(effects) or next((e for e in reversed(effects) if e.kind in ("request", "fetch")), None)
            effects, why = (app.refused(failed, "sample problem", None), "") if failed else ([], "no request waits to fail")
        else:
            why = "is not a key of this app, [Button], (field=value), <answer>, {click ID}, {open ID}, {toggle ID}, {size 60x20}, {shot}, wait SECONDS, tick, every or fail"
        if why:
            return effects, f"{m[0]}: {why}"
        raw = True
    return (ran(app, effects) if raw else effects), ""


def _failing_line(effects):
    """The last visible `run` of `effects` that has a `failed` handler, or None."""
    return next((e for e in reversed(effects) if e.kind == "run" and e.failed), None)


def ran(app, effects) -> list:
    """`effects` with the steps behind each visible `run` after it, as if the line ran (a test runs no line), and those steps' own lines the same way. The steps are taken once
    (`Instance.resume`): those that an open window took already (`Desktop._apply` names the line and takes what is behind it) come back as they were made, and nothing runs twice."""
    out, queue = [], list(effects)
    while queue:
        fx = queue.pop(0)
        out.append(fx)
        if fx.then is not None:
            queue[:0] = app.resume(fx.then)
    return out


def did(effects) -> list:
    """What the effects of an app ask for, in words: `run CMD`, `ask TEXT` (a request to a brain is an ask), `open APP`, `close`, `read CMD`."""
    return [f"{'ask' if e.kind == 'request' else e.kind} {e.text}".strip() for e in effects]


def _broken(frame) -> str:
    return f"the window shows the error: {frame['error']}" if frame["error"] else ""


def _expect(app, effects, expected) -> str:
    """"" when the window now, and the effects of the last word, are what the expected side says: `! run CMD`, `~ part of what a person reads in the window` (a text, a label, a field, a meter, a row), `fits` (in a `use`), or the main text."""
    frame = app.frame()
    if frame["error"]:
        return _broken(frame)
    if expected == "fits" and hasattr(app, "fits"):      # (only the open window of a `use` knows: `_Using.fits`)
        return app.fits()
    if expected.startswith("! "):
        done = did(effects)
        return "" if expected[2:].strip() in done else f"expected the app to {expected[2:].strip()!r}, it did {', '.join(map(repr, done)) or 'nothing'}"
    texts = [b for b in frame["blocks"] if b["type"] in ("display", "text")]
    if expected.startswith("~ "):
        shown = [frame["title"], *(str(x) for b in frame["blocks"] if b["type"] != "pane" for x in uifiles.rows(b)),      # (what a person reads: texts, labels of buttons, fields, meters, rows of a table or tree)
                 *(app.face_shown() if frame.get("face") and hasattr(app, "face_shown") else [])]      # (and in a face, the text of its page and the label of each control)
        return "" if any(expected[2:].strip() in s for s in shown) else f"expected a text with {expected[2:].strip()!r}, the window shows {str(shown)[:300]}"
    main = next((b["text"] for b in sorted(texts, key=lambda b: b["type"] != "display")), None)
    return "" if main == expected else f"expected {expected!r}, got {main!r}"


def _split(line) -> tuple:
    """(input, expected) of `input | expected`; expected is "" for an input with no bar."""
    flat = BRACKETED.sub(lambda m: "_" * len(m[0]), line)      # a bar inside a word, as in [A|B], is no bar
    i = m.end(1) if (m := MARKED.fullmatch(flat)) else flat.rfind("|")
    return (line[:i], line[i + 1:].strip()) if i >= 0 else (line, "")


def play_lines(app, lines, wait) -> tuple:
    """`lines` (`input | expected`, or `input` alone: setup, or a look at what changed when no line has an expected side) worked on an open window: (lines right, lines with an
    expected side, a sentence for each wrong one)."""
    right, of, wrong = 0, 0, []
    for n, line in enumerate(lines, 1):
        given, expected = ("", "fits") if line.strip() == "fits" else _split(line)      # (a brain writes it alone)
        effects, why = _play(app, given, [], wait)
        why = why or (_expect(app, effects, expected) if expected else _broken(app.frame()))
        right, of = right + bool(expected and not why), of + bool(expected)
        wrong += [f"line {n}: {why}"] * bool(why)
    return right, of, wrong


def _click(app, frame, label):
    """`[Label]`; two buttons with one label are told apart by their order in the window: `[Label #2]` is the second (a button that is itself called that wins). In the open
    window of a face (`_Using.press`) it is a control of the page, found in the last look at it (`layout`), pressed as a person does."""
    if frame.get("face") and hasattr(app, "press"):
        return app.press("button", label)
    def named(text):
        return [(b, n) for b in frame["blocks"] for n, item in (enumerate(b["items"]) if b["type"] == "buttons" else [(None, b)] if b["type"] == "button" else []) if item["label"] == text]
    found, at = named(label), None
    if not found and (m := re.fullmatch(r"(.+) #([0-9]{1,3})", label)):
        label, at, found = m[1], int(m[2]), named(m[1])
    if at is not None and found:
        found = found[at - 1:at] if 1 <= at <= len(found) else []
        if not found:
            return [], f"there are only {len(named(label))} buttons named {label!r}: [{label} #1] to [{label} #{len(named(label))}]"
    if len(found) != 1:
        return [], "there is no such button in the window" if not found else f"there are {len(found)} buttons with that name: write [{label} #1] to [{label} #{len(found)}] for the one you mean, in the order of the window"
    return app.event(frame["rev"], block=found[0][0]["id"], item=found[0][1]), ""


class Cant(ValueError):
    """The open window cannot have the room a `{size}` asked for: the word fails, the lines after it go on."""


def _size(app, text):
    """`{size 60x20}`: the window's body is that many columns and rows, as the frontend would say (the instance runs `resized`, unless it ran with this size already); an open window is really given that room (`_Using.resized`), or the line says why not."""
    m = re.fullmatch(r"([0-9]{1,4})x([0-9]{1,4})", text.strip())
    if not m or not all(1 <= int(n) <= A.SIZE_MAX for n in m.groups()):
        return [], f"is {{size COLSxROWS}} with each from 1 to {A.SIZE_MAX}, such as {{size 60x20}}"
    try:
        return app.resized(int(m[1]), int(m[2])), ""
    except Cant as e:
        return [], str(e)


def _row(app, frame, word):
    """`{click ID}`, `{open ID}` or `{toggle ID}`: the act on the row of a table or the item of a tree whose hidden id is ID (a number or text, as it is written), among the
    ones in sight. Whatever the front ends would ignore is a sentence here, so a test never passes by doing nothing; the app is given the index of the item in the frame, as a front end does."""
    act, _, ident = word.partition(" ")
    ident = ident.strip()
    if act not in ROW_ACTS or not ident:
        return [], "is {click ID}, {open ID} or {toggle ID}, with the hidden id of a table row or a tree item"
    found = []
    for b in frame["blocks"]:
        ids = b.get("ids") if b["type"] == "table" else [it["id"] for it in b["items"]] if b["type"] == "tree" else []
        if b["type"] in ROW_ACTS[act] and (n := next((n for n, i in enumerate(ids or []) if (i if isinstance(i, str) else json.dumps(i)) == ident), None)) is not None:
            found.append((b, n))
    what = " or ".join(f"{t} {'row' if t == 'table' else 'item'}" for t in ROW_ACTS[act])
    if not found:
        return [], f"no {what} with the id {ident!r} is in sight" + (" (the items under a closed parent are not)" if "tree" in ROW_ACTS[act] else "")
    if len(found) > 1:
        return [], f"{len(found)} blocks of the window ({', '.join(str(b['id']) for b, _ in found)}) have a {what} with the id {ident!r}: give them ids that differ"
    b, n = found[0]
    if b["type"] == "tree":
        missing = "on_click" if act == "click" else "on_toggle"
        if missing not in b:
            return [], f"the tree has no {missing}"
        if act == "toggle" and "expanded" not in b["items"][n]:
            return [], f"the item {ident!r} is a leaf: it has nothing to open or shut (no expanded)"
    elif act == "open" and not (b.get("on_open") or b.get("on_row")):
        return [], "the table has neither on_open nor on_row"
    elif act == "click" and not (b.get("on_select") or b.get("on_row") and b.get("activate") == "click"):
        return [], "a click on a row of this table does nothing (on_row runs on a double-click: write {open ID})" if b.get("on_row") else "the table has no on_select"
    return app.event(frame["rev"], block=b["id"], item=n, act=act), ""


def _fill(app, text):
    """`(field=value; ...)` on the face of an open window: each field of the page, found by its label (any case), is given its value as a person types it (`_Using.press`)."""
    effects = []
    for part in text.split(";"):
        name, eq, value = (x.strip() for x in part.partition("="))
        if not name or not eq:
            return effects, f"{part.strip()!r} is not field=value"
        if len(value) > A.TEXT_MAX:
            return effects, f"{name!r}: the value is over {A.TEXT_MAX} characters"
        done, why = app.press("field", name, value)
        effects += done
        if why:
            return effects, why
    return effects, ""


def _submit(app, frame, text):
    if frame.get("face") and hasattr(app, "press"):
        return _fill(app, text)
    form = next((b for b in frame["blocks"] if b["type"] == "form"), None)
    if form is None:
        return [], "there is no form in the window"
    kinds, values = {f["name"]: f.get("type", "text") for f in form["fields"]}, {}
    for part in text.split(";"):
        name, _, value = (x.strip() for x in part.partition("="))
        if name not in kinds:
            return [], f"the form has no field {name!r}"
        try:
            values[name] = float(value) if kinds[name] == "number" and value else value == "true" if kinds[name] == "checkbox" else value
        except ValueError:
            return [], f"{value!r} is not a number"
    return app.event(frame["rev"], block=form["id"], values=values), ""


# ---- command line ------------------------------------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    from .userfs import default_state_dir
    ap = argparse.ArgumentParser(prog="python -m tmk.appspec", description="Check an app folder and run its tests. Nothing is installed: `:app DIR` in the cockpit does that.")
    ap.add_argument("folder")
    ap.add_argument("--state-dir", default=None, help="whose policy.tmk to check against (default: the cockpit's own)")
    ap.add_argument("--json", action="store_true", help="print the compiled app definition")
    a = ap.parse_args(argv)
    if a.state_dir and not Path(a.state_dir).is_dir():
        ap.error(f"{a.state_dir} is not a folder")
    policy, note = P.load(a.state_dir or default_state_dir())
    if note:
        print(note, file=sys.stderr)
    try:
        spec = load(a.folder, P.effective(policy))
    except SpecError as e:
        print(e, file=sys.stderr)
        return 1
    print(json.dumps(spec.definition, ensure_ascii=False, indent=1) if a.json else f"{spec.name} {spec.version}: ok, {spec.tests} tests pass (policy {policy.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
