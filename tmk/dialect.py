"""What did they type? Turn one prompt line into an Intent, pure and instant (no kernel, no brain).

Local weights get the first try, so the order is: forced prefix, `curl`, a line the kernel can run as typed, an exact bash /
PowerShell translation, an English reflex, and only then "ask" (a brain). A translation is made only when the result is
certainly what the user meant; anything we do not fully understand (variables, script blocks, wildcards, an unknown parameter,
a flag the kernel lacks) is "ask", never a guess. Nothing here can destroy data by guessing: there is no cp/mv emulation and
`rm` only ever gets the paths that were named."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .kernel import segment_spans, shell_segments
from .policy import TOO_LONG, grep_flags, refusal


@dataclass(frozen=True)
class Intent:
    """kind: "run" (text = kernel line) | "details" (text = path) | "fetch" (text = curl arguments) | "ask" (text = prompt) |
    "remember" / "recall" / "forget" (text = the fact, the words, or what to forget; only the cockpit with a memory layer acts on them).
    source: "native" | "bash" | "powershell" | "english" | "forced" (where the words came from, for the frontend)."""

    kind: str
    text: str = ""
    source: str = "native"


# What the kernel's builtins really accept (kernel/builtins/*.c, run_cmd in microkernel.c): at most this many arguments, and no
# flags at all (a leading dash is read as a file name) except `head`/`tail` `-n N`, `-c N` and `-N`, `wc -l|-w|-c`, `grep -v -i -c` and `rm -r`. A line that gives a builtin more than that, or names
# a file "the" or "me", is a sentence that happens to start with a command name ("head over to the tmp folder", "rm the old
# files"). None = any number. grep, tr and echo take free text, so only their count (and echo never) is checked.
_MAXARGS = {"ls": None, "cd": 1, "pwd": 0, "wc": 1, "grep": 2, "tr": 3, "ps": 0, "uname": 0, "help": 0, "wait": 0,
            "post": 1, "persist": None, "cat": None, "rm": None, "touch": None, "mkdir": None, "stat": None, "head": 1, "tail": 1}
_FREE_TEXT = {"grep", "tr"}
_HEX = re.compile(r"(?:[0-9A-Fa-f]{2})+")
_STOP = {"the", "to", "of", "me", "my", "please", "and", "for", "is", "are", "what", "there", "tell", "about", "with", "from", "this", "that",
         "over", "into", "then"}


def _fits(cmd, args):
    """True when a known command with these arguments can be what the user meant; grown tools and echo are never doubted."""
    if cmd == "write":   # write [-a] file hex: anything else is a wish ("write a haiku into poem.txt")
        args = args[1:] if args[:1] == ["-a"] else args
        return len(args) == 2 and _HEX.fullmatch(args[1]) is not None
    if cmd not in _MAXARGS:
        return True
    limit = _MAXARGS[cmd]
    if cmd in ("head", "tail") and args[:1] in (["-n"], ["-c"]):
        args, limit = args[1:], 2
    elif cmd in ("head", "tail") and args[:1] and re.fullmatch(r"-[0-9]+", args[0]):      # `head -3 f`: the obsolete `-n 3`
        args = args[1:]
    if cmd == "wc" and args[:1] in (["-l"], ["-w"], ["-c"]):
        args = args[1:]
    if cmd == "grep":
        args = args[grep_flags(args):]
    if cmd == "rm" and args[:1] == ["-r"]:
        args = args[1:]
    if limit is not None and len(args) > limit:
        return False
    if any(len(a) > 1 and a[0] == "-" for a in args):
        return False
    return cmd in _FREE_TEXT or not any(a.lower() in _STOP for a in args)


def _native(line, known):
    """True when every command of the line is known and the line reads as a command, not a sentence."""
    for seg in shell_segments(line):
        parsed = _kernel_stages(seg)
        if parsed is None:
            return False
        for words in parsed[0]:
            if words[0] not in known or not _fits(words[0], words[1:]):
                return False
    return True


def _kernel_stages(seg):
    """Words of one ';' segment per pipe stage, parsed like the kernel's run_line. Returns (stages, redirected) or None for a
    line the kernel would reject or read differently from bash (an empty pipe stage; a `&&` or `||` inside the text, which `shell_segments` has split already)."""
    parsed = kernel_parse(seg)
    return None if parsed is None else (parsed[0], bool(parsed[1]))


def kernel_parse(seg):
    """Like _kernel_stages, but returns (stages, targets, writes): the word after each '<', '>' or '>>' ("" for a quoted empty one), in
    order, so a caller can see what a redirect names, and whether one of them writes ('>' or '>>', not '<')."""
    parsed = _parse(seg)
    return None if parsed is None else parsed[:3]


def _parse(seg):
    """(stages, targets, writes, spans) of one ';' segment, or None as kernel_parse says. spans: (start, end, word) of the first word of each
    pipe stage in seg, the command the kernel runs (a quoted word spans its quotes; a redirect and its target never are one). A segment the
    kernel refuses (policy.refusal: too many stages, an empty one, a redirect it cannot carry out) is None, and so is a `&&` that `shell_segments` did not split (no caller gives one). One that is only
    too long is read all the same (a command then gets the cockpit's plain error, `Runtime.limit`), so an empty stage is looked for here too:
    no caller ever gets one."""
    if (why := refusal(seg)) and why != TOO_LONG:
        return None
    stages, cur, targets, writes, spans, i, n = [], [], [], False, [], 0, len(seg)
    while i < n:
        c = seg[i]
        if c in " \t":
            i += 1
        elif c == "#":
            break
        elif c == "|":
            if not cur:
                return None
            stages.append(cur); cur = []; i += 1
        elif c == "&":
            if seg[i + 1:i + 2] == "&":
                return None
            i += 1
        elif c in "<>":
            writes = writes or c == ">"
            i += 2 if seg[i:i + 2] == ">>" else 1
            while i < n and seg[i] in " \t&":      # '&' is a blank to the kernel here too: the file name is the word after it
                if seg[i:i + 2] == "&&":
                    return None
                i += 1
            w, i = _word(seg, i)
            targets.append(w)
        else:
            w, j = _word(seg, i)
            if not cur:
                spans.append((i, j, w))
            cur.append(w)
            i = j
    if cur:
        stages.append(cur)
    elif stages:
        return None  # "ls |"
    return stages, targets, writes, spans


def command_spans(line):
    """(start, end, word) of every command word of a kernel line, where the kernel parses it (segments, stages, redirects, quotes and
    comments as kernel_parse does): a segment the kernel refuses has none. A caller can rewrite a command by position."""
    out = []
    for a, b in segment_spans(line):
        parsed = _parse(line[a:b])
        out += [(a + s, a + e, w) for s, e, w in parsed[3]] if parsed else []
    return out


def calls(cmds, tool):
    """True when one of the command lines runs `tool` as a command (a stage of a pipeline, any ';' segment), as the kernel parses it."""
    for c in cmds:
        for seg in shell_segments(c):
            parsed = kernel_parse(seg)
            if parsed and any(st and st[0] == tool for st in parsed[0]):
                return True
    return False


def _word(seg, i):
    """(word, end) of the kernel word starting at i: a quote opens anywhere in it and it goes on after the closing quote (`'my file'.txt`), a quoted part may hold
    spaces; in double quotes backslash escapes only '"' and '\\', in single quotes nothing. An unclosed quote holds the rest of the segment (end is then past it)."""
    n, out, q = len(seg), [], ""
    while i < n:
        c = seg[i]
        if q:
            if c == q:
                q = ""; i += 1
                continue
            if c == "\\" and q == '"' and seg[i + 1:i + 2] in ('"', "\\"):
                i += 1; c = seg[i]
        elif c in "\"'":
            q = c; i += 1
            continue
        elif c in " \t|<>&":
            break
        out.append(c); i += 1
    return "".join(out), i + 1 if q else i


# ---- translation: words and the operators '|' ';' of a bash or PowerShell line ---------------------------------------------

_PLAIN = re.compile(r"[A-Za-z0-9_./:@%+=,~-]+")


def _tokens(line):
    """[(kind, text, quoted)] with kind "w" (word), "|" or ";". None for syntax we never translate: variables, backticks, script
    blocks, sub-expressions, redirects, '&', array commas and doubled quotes."""
    out, i, n = [], 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t":
            i += 1
        elif c in "|;":
            out.append((c, c, False)); i += 1
        else:
            cur, quoted = [], False
            while i < n and line[i] not in " \t|;":
                c = line[i]
                if c in "$`{}()<>&,@":
                    return None
                if c in "'\"":
                    j = line.find(c, i + 1)
                    if j < 0 or line[j + 1:j + 2] == c or "$" in line[i:j] or "`" in line[i:j]:
                        return None
                    cur.append(line[i + 1:j]); quoted = True; i = j + 1
                else:
                    cur.append(c); i += 1
            out.append(("w", "".join(cur), quoted))
    return out


def _q(v):
    """A value as one kernel word, or None when the kernel could not carry it as typed (quote or backslash, control or
    non-ASCII bytes: the kernel's quoting only escapes '"' and '\\')."""
    if not v or any(not 32 <= ord(c) < 127 for c in v) or '"' in v or "\\" in v:
        return None
    return v if _PLAIN.fullmatch(v) and v[0] not in "-#" else f'"{v}"'


def _path(w, win=False):
    """A path word as the kernel spells it, or None (wildcard, home, drive letter, flag). PowerShell paths may use backslashes
    (`.\\a\\b` becomes `./a/b`); a drive or UNC path means nothing here. For bash a backslash is an escape we do not process."""
    if not w or w[0] in "-~" or any(c in w for c in "*?[]~"):
        return None
    if "\\" in w:
        if not win or re.match(r"[A-Za-z]:|\\\\", w):
            return None
        w = w.replace("\\", "/")
    return w if _q(w) else None


def _params(args, valued, switches=()):
    """Split PowerShell arguments into (positional, {key: value}). `valued` maps a lower-case -Name to its key and takes the next
    word; `switches` are bare flags. Any other -Name is unknown: None."""
    pos, named, i = [], {}, 0
    while i < len(args):
        t, quoted = args[i]
        if not quoted and len(t) > 1 and t[0] == "-" and not t[1].isdigit():
            k = t[1:].lower()
            if k in valued and i + 1 < len(args) and valued[k] not in named:
                named[valued[k]] = args[i + 1][0]; i += 2
            elif k in switches and k not in named:
                named[k] = True; i += 1
            else:
                return None
        else:
            pos.append(t); i += 1
    return pos, named


def _paths(args, extra=None):
    """Every path of a cmdlet call (-Path/-LiteralPath and positional) as kernel paths, or None."""
    p = _params(args, {"path": "path", "literalpath": "path", **(extra or {})})
    if p is None or ("path" in p[1] and p[0]):
        return None
    ws = [p[1]["path"]] if "path" in p[1] else p[0]
    out = [_path(w, win=True) for w in ws]
    return (out, p[1]) if out and None not in out else None


def _ls(name, args, first):
    """ls / ll / dir / Get-ChildItem. The kernel's ls takes no flags: a long listing is the "details" intent for everyone."""
    src = "bash" if name in ("ls", "ll") else "powershell"
    detailed, names, path, i = name != "ls", False, None, 0
    while i < len(args):
        t, quoted = args[i]
        k, i = t[1:].lower(), i + 1
        if quoted or len(t) < 2 or t[0] != "-":
            if path is not None:
                return None
            path = t
        elif all(c in "alAh1" for c in t[1:]):
            detailed = detailed or "l" in t
        elif k in ("path", "literalpath") and i < len(args) and path is None:
            path, i = args[i][0], i + 1
        elif k == "name":
            names = True
        elif k != "force":
            return None
    p = "." if path is None else _path(path, win=src == "powershell")
    if p is None:
        return None
    if detailed and not names:
        return Intent("details", p, src)
    return Intent("run", "ls" + ("" if path is None else f" {_q(p)}"), src)


def _get_content(name, args, first):
    got = _paths(args, {"totalcount": "n", "head": "n", "first": "n"})
    if got is None:
        return None
    paths, named = got
    if "n" in named:
        if len(paths) != 1 or not named["n"].isdigit():
            return None
        return f"head -n {named['n']} {_q(paths[0])}"
    return "cat " + " ".join(_q(p) for p in paths)


def _set_location(name, args, first):
    got = _paths(args)
    return f"cd {_q(got[0][0])}" if got and len(got[0]) == 1 else None


def _no_args(kernel):
    return lambda name, args, first: kernel if not args else None


def _new_item(name, args, first):
    p = _params(args, {"path": "path", "name": "name", "itemtype": "type", "type": "type"})
    if p is None:
        return None
    given = ([p[1]["path"]] if "path" in p[1] else []) + p[0]
    kind, leaf = p[1].get("type", "").lower(), p[1].get("name")
    base = _path(given[0], win=True) if given else None
    if kind not in ("directory", "file") or len(given) > 1 or (given and base is None) or not (given or leaf):
        return None
    if leaf is not None and (_path(leaf) is None or "/" in leaf):
        return None
    target = f"{base.rstrip('/')}/{leaf}" if base and leaf else base or leaf
    return ("mkdir " if kind == "directory" else "touch ") + _q(target)


def _remove_item(name, args, first):
    got = _paths(args)
    return "rm " + " ".join(_q(p) for p in got[0]) if got else None


def _write_host(name, args, first):
    p = _params(args, {})
    if p is None or not p[0] or (name == "write-output" and len(p[0]) != 1):
        return None  # Write-Output prints each argument on its own line; echo joins them
    words = [_q(w) for w in p[0]]
    return "echo " + " ".join(words) if None not in words else None


_REGEX = set("\\.^$*+?()[]{}|")


def _select_string(name, args, first):
    """Exact only for a case-sensitive literal match on piped lines: the default is case-insensitive and a file match prints
    `file:line:text`, neither of which the kernel's grep does."""
    p = _params(args, {"pattern": "pat"}, ("casesensitive", "simplematch"))
    if first or p is None or not p[1].get("casesensitive") or len(p[0]) + ("pat" in p[1]) != 1:
        return None
    pat = p[1].get("pat") or p[0][0]
    if not p[1].get("simplematch") and _REGEX & set(pat):
        return None
    return f"grep {_q(pat)}" if _q(pat) else None


def _select_object(name, args, first):
    p = _params(args, {"first": "n"})
    if first or p is None or p[0] or not p[1].get("n", "").isdigit():
        return None
    return f"head -n {p[1]['n']}"


def _fetch(name, args, first):
    p = _params(args, {"uri": "url", "outfile": "out", "method": "method"}, ("usebasicparsing",))
    if p is None or len(p[0]) + ("url" in p[1]) != 1 or p[1].get("method", "get").lower() != "get":
        return None
    url, out = _q(p[1].get("url") or p[0][0]), p[1].get("out")
    out = _path(out, win=True) if out is not None else None
    if url is None or (p[1].get("out") is not None and out is None):
        return None
    return Intent("fetch", url + (f" -o {_q(out)}" if out else ""), "powershell")


# name -> (translator, is_filter). Filters read the previous stage's output; everything else must start a statement.
_CMDLETS = {
    "get-childitem": (_ls, False), "get-content": (_get_content, False), "set-location": (_set_location, False),
    "get-location": (_no_args("pwd"), False), "get-process": (_no_args("ps"), False), "new-item": (_new_item, False),
    "remove-item": (_remove_item, False), "write-output": (_write_host, False), "write-host": (_write_host, False),
    "select-string": (_select_string, True), "select-object": (_select_object, True),
    "invoke-webrequest": (_fetch, False), "invoke-restmethod": (_fetch, False), "ls": (_ls, False), "ll": (_ls, False),
}
_ALIAS = {
    "gci": "get-childitem", "dir": "get-childitem", "gc": "get-content", "type": "get-content", "sl": "set-location",
    "chdir": "set-location", "gl": "get-location", "gps": "get-process", "ni": "new-item", "ri": "remove-item",
    "del": "remove-item", "erase": "remove-item", "rd": "remove-item", "rmdir": "remove-item", "sls": "select-string",
    "select": "select-object", "iwr": "invoke-webrequest", "irm": "invoke-restmethod",
}


# first words of a line that the cockpit or this module acts on when no command has the name: a tool from a pack may not take them
HOST_WORDS = frozenset(_ALIAS) | {"ll", "curl", "wget", "remember", "forget", "explain", "please", "can", "could", "where", "print", "what", "who", "show", "list", "display"}


def _stage(words, first, known):
    """One pipe stage as a kernel line (str), an Intent (only valid alone), or None."""
    (_, head, quoted), args = words[0], [(w[1], w[2]) for w in words[1:]]
    if quoted:
        return None
    name = _ALIAS.get(head.lower(), head.lower())
    if name in _CMDLETS and not (head in known and head != "ls"):  # a grown tool wins over a translation
        fn, is_filter = _CMDLETS[name]
        return None if is_filter == first else fn(name, args, first)
    kernel = [w[1] if not w[2] and _PLAIN.fullmatch(w[1]) else _q(w[1]) for w in words]  # flags stay bare
    return " ".join(kernel) if head in known and None not in kernel else None


def _translate(line, known):
    """bash flags and PowerShell cmdlets, statement by statement ';' and stage by stage '|', as one kernel line."""
    toks = _tokens(line)
    if not toks:
        return None
    stmts, stages, words = [], [], []
    for tok in toks + [(";", ";", False)]:
        if tok[0] == "w":
            words.append(tok)
            continue
        if not words:
            return None
        stages.append(words); words = []
        if tok[0] == ";":
            stmts.append(stages); stages = []
    got = [[_stage(w, k == 0, known) for k, w in enumerate(st)] for st in stmts]
    flat = [r for st in got for r in st]
    if None in flat:
        return None
    if any(isinstance(r, Intent) for r in flat):
        return flat[0] if len(flat) == 1 else None
    kernel = "; ".join(" | ".join(st) for st in got)
    heads = [w[0][1].lower() for st in stmts for w in st]
    src = "powershell" if any("-" in h or h in _ALIAS for h in heads) else "bash"
    return Intent("run", kernel, src) if _native(kernel, known) else None


def _curl(line):
    """`curl ...` as the only command of the line is a fetch, whatever the kernel has grown."""
    segs = [s for s in shell_segments(line) if s.strip()]
    parsed = _kernel_stages(segs[0]) if len(segs) == 1 else None
    if parsed is None or len(parsed[0]) != 1 or parsed[1] or parsed[0][0][0] != "curl":
        return None
    return Intent("fetch", line.split(None, 1)[1].strip() if " " in line else "", "bash")


# ---- English -------------------------------------------------------------------------------------------------------------

_DIR = r"(?:folder|directory|dir)"
_HERE = rf"(?:(?:this|the current) {_DIR})"
_LIST = (r"(?:please |can you |could you )*(?:list|show|display)(?: me)?(?: all)?(?: the)?"
         r"(?: (?:files|directories|folders|contents|everything))?(?: and (?:folders|directories))?")
_DETAILS = r" (?:with (?:the |file )?(?:details|sizes)|in (?:long format|details?)|detailed|long format)"
_WHERE = rf"(?: (?:in|of|under|inside|from|at) (?:the )?(?:(?:current|this) {_DIR}|here|(?:{_DIR} )?(?P<path>[\w./@+-]+)))?"
_REFLEX = [
    ((r"where am i|what(?:'s| is) (?:the |my )?(?:current|working) (?:directory|folder)|what (?:directory|folder) am i in|"
     "print working directory"), "pwd"),
    (rf"what files are (?:here|in {_HERE})|what(?:'s| is) (?:here|in {_HERE})", "ls"),
]


_PRONOUN = frozenset(["it", "this", "that", "them", "these", "those"])
_REMEMBER = re.compile(r"(?:please\s+)?remember(?:\s+that\b|\s*:)\s*(.+)", re.IGNORECASE)
_NOT_PLAIN = re.compile(r"[?,;]|[.!]\s+\S|\b(?:and|then|also|but)\b", re.IGNORECASE)   # more than one statement, or a question: a brain's job
_RECALL = re.compile(r"(?:please\s+)?what\s+do\s+you\s+remember(?:\s+about\s+(.+?))?\s*\??", re.IGNORECASE)
_FORGET = re.compile(r"(?:please\s+)?forget(?:\s+(?:that|about))?\s+(.+)", re.IGNORECASE)
_MEMORY_Q = re.compile(r"(?:what(?:'s|\s+is|\s+are)|who(?:'s|\s+is))\s+((?:my|our)\s+.+?)\s*\??", re.IGNORECASE)


def memory_subject(line):
    """"my editor" for "what is my editor?" (what is/are, what's, who is/'s, my or our; not "where"): the subject of a question that
    memory may answer from an exact address, else None."""
    m = _MEMORY_Q.fullmatch(re.sub(r"\s+", " ", line.strip()))
    return m and m.group(1)


def _memory_intent(line):
    t = re.sub(r"\s+", " ", line.strip())
    if m := _RECALL.fullmatch(t):
        return Intent("recall", m.group(1) or "", "english")
    for pat, kind in ((_REMEMBER, "remember"), (_FORGET, "forget")):
        m = pat.fullmatch(t)
        what = m and m.group(1).strip()
        if what and not t.endswith("?") and what.lower().rstrip(".!") not in _PRONOUN:   # "remember this", "forget it": a brain's job
            if kind == "remember" and _NOT_PLAIN.search(what):
                return None   # only "remember that X" or "remember: X" with one plain statement is local; a brain has the remember action
            return Intent(kind, what, "english")
    return None


def _english(line):
    if (got := _memory_intent(line)) is not None:
        return got
    t = re.sub(r"\s+", " ", line.strip()).rstrip(".?! ")   # case is kept: a path may need it
    for pat, cmd in _REFLEX:
        if re.fullmatch(pat, t, re.IGNORECASE):
            return Intent("run", cmd, "english")
    m = re.fullmatch(_LIST + r"(.*)", t, re.IGNORECASE)
    if not m:
        return None
    rest = m.group(1)
    d = re.search(_DETAILS, rest, re.IGNORECASE)
    if d:
        rest = rest[:d.start()] + rest[d.end():]
    w = re.fullmatch(_WHERE, rest, re.IGNORECASE)
    path = w and w.group("path")
    if not w or (path is not None and (path.lower() in ("folder", "directory", "dir", "the", "here") or _path(path) is None)):
        return None
    if path and path[-1] != "/" and re.search(rf"\bcontents of (?:the )?{re.escape(path)}(?: |$)", t, re.IGNORECASE):
        return None   # "the contents of X": X may be a file (cat) or a folder (ls), and only a brain, who sees the files, can tell
    if d:
        return Intent("details", path or ".", "english")
    return Intent("run", "ls" + (f" {_q(path)}" if path else ""), "english")


def interpret(line, known):
    """The Intent for one prompt line; `known` is every command the kernel can dispatch now (Runtime.commands())."""
    s = line.strip()
    if s.startswith("!"):
        return Intent("run", s[1:].strip(), "forced")
    if s.startswith("?"):
        return Intent("ask", s[1:].strip(), "forced")
    if not s:
        return Intent("run", "")
    if (got := _curl(s)) is not None:
        return got
    if _native(s, known):
        return Intent("run", s)
    return _translate(s, known) or _english(s) or Intent("ask", s)
