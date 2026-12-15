"""skills.tmk: know-how a brain gets only when a request needs it. A skill is a name, `when` (one line: what requests need it), `text` (what to do, 4 KB at
most) and reference files (each a bounded text, in at most two folders deep). A TMK2 PACK layer in the root of the state dir, mode 0600, one canonical JSON
document (tmk/livelayer.py holds what it shares with ui.tmk and style.tmk: the change, the rollback slot per change, undo, the quarantine of a damaged
file, poll).

  {"subtype": "skills", "version": 1,
   "skills": {NAME: {"when": LINE, "text": TEXT, "ref": {"dir/file": TEXT, ...}, "by": "user"|"host"|"brain:X"}},
   "off": [NAME ...]}

The skills that ship are folders of the repo, `packs/skills/NAME/skill.md` (front matter `name` and `when`, then the text) and `ref/...`, and are read from
there: nothing is copied into the layer until the user changes something. An entry of `skills` is the user's own version and replaces the shipped one of
that name; `off` lists the names (shipped or own) a brain no longer sees. A skill is an instruction, so its text comes from tmk, the user or a brain on a
line the user typed, never from the web: there is no `web` mark, and no pack can bring one without being shown whole first (later). A skill gives
knowledge and no rights: every action it leads to is judged by the gates as before.

`matching(request, skill)` is the choice made on the machine, with no brain: the request's words against the words of the skill's name and `when` (what is in
brackets is left out, and so are the words that every request has), so a sure match puts the whole text into the request and no extra round is needed. A
wrong choice costs some characters, never a refusal: every skill that is on is listed in every request."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import cache

from .livelayer import BY, LiveError, LiveLayer, keys_in
from .manifest import Capability
from .security import Trust

NAME = "skills.tmk"
SKILL_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
RESERVED = ("on", "off", "undo")       # words of `:skill`: no skill is called one
REF_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,39}){0,2}")
WHEN_MAX, TEXT_MAX, REF_FILE_MAX, REF_FILES_MAX, MAX_SKILLS = 200, 4096, 8192, 8, 32
SHIPPED = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs", "skills")
SUMMARY = ("Know-how that a brain reads only when a request needs it: skills of text and reference files. The ones tmk ships are read from its folder; "
           "yours replace them by name. :skill lists them, :skill off NAME turns one off, :skill undo goes back.")


class SkillsError(LiveError):
    """A refused change, an unknown skill, or a file that could not be written: one plain sentence."""


@dataclass(frozen=True)
class Skill:
    name: str
    when: str
    text: str
    ref: dict           # {"dir/file": text}
    own: bool           # the user's own version (the layer holds it), else the one that ships
    on: bool
    by: str             # who wrote it: host for a shipped one, else user or brain:NAME

    @property
    def trust(self):
        """What its text is worth in a prompt or a read: the user's and tmk's are KEYBOARD, a brain's own words MODEL."""
        return Trust.MODEL if self.by.startswith("brain:") else Trust.KEYBOARD

    def files(self):
        """{path under /skills/NAME: text}: skill.md as it ships (front matter, then the text) and the reference files under ref/."""
        return {"skill.md": f"---\nname: {self.name}\nwhen: {self.when}\n---\n{self.text}\n", **{f"ref/{p}": t for p, t in sorted(self.ref.items())}}


# ---- the checks: each raises ValueError with one sentence ---------------------------------------------------------------------
def _text(what, v, limit, multi=True):
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"{what} must be text")
    if len(v) > limit:
        raise ValueError(f"{what} must be at most {limit} characters")
    if any(c not in ("\n\t" if multi else "") and not c.isprintable() for c in v):
        raise ValueError(f"{what} must be plain text{'' if multi else ' on one line'}")
    return v


def _name(v):
    if not isinstance(v, str) or not SKILL_NAME.fullmatch(v) or v in RESERVED:
        raise ValueError(f"a skill name is a lowercase letter and up to 31 letters, digits or -, and not {', '.join(RESERVED)}")
    return v


def _ref(ref):
    if not isinstance(ref, dict) or len(ref) > REF_FILES_MAX:
        raise ValueError(f"ref must be an object of at most {REF_FILES_MAX} files")
    for path, text in ref.items():
        if not isinstance(path, str) or not REF_PATH.fullmatch(path):
            raise ValueError("a reference file is named like dir/file: letters, digits and . _ -, at most three names deep")
        _text(f"the reference file {path}", text, REF_FILE_MAX)


def _skill(name, e):
    _name(name)
    keys_in(f"skill {name}", e, ("when", "text", "ref", "by"))
    _text(f"the `when` of {name}", e.get("when"), WHEN_MAX, multi=False)
    _text(f"the text of {name}", e.get("text"), TEXT_MAX)
    _ref(e.get("ref", {}))
    if not (isinstance(e.get("by"), str) and BY.fullmatch(e["by"])):
        raise ValueError(f"skill {name} needs by: user, host or brain:NAME")


def _check(doc):
    keys_in("the document", doc, ("subtype", "version", "skills", "off"))
    skills, off = doc.get("skills"), doc.get("off")
    if not isinstance(skills, dict) or len(skills) > MAX_SKILLS or not isinstance(off, list) or len(off) > 2 * MAX_SKILLS:
        raise ValueError(f"the document needs skills (an object of at most {MAX_SKILLS}) and off (a list of names)")
    for n, e in skills.items():
        _skill(n, e)
    if len(set(off)) != len(off) or not all(isinstance(n, str) and SKILL_NAME.fullmatch(n) for n in off):
        raise ValueError("off must be a list of different skill names")


def _capabilities(doc):
    caps = [Capability("rule", f"skill {n}", f":skill {n}", "a skill of your own") for n in sorted(doc["skills"])]
    return (*caps, *(Capability("rule", f"skill {n} off", f":skill on {n}", "turned off") for n in sorted(doc["off"])))


# ---- the skills that ship ----------------------------------------------------------------------------------------------------
def _front(text):
    """(the front matter's keys, the rest) of a skill.md; ValueError when it has no front matter."""
    head, sep, rest = text.partition("\n---\n") if text.startswith("---\n") else ("", "", "")
    if not sep:
        raise ValueError("skill.md must begin with a front matter between --- lines")
    keys = {}
    for line in head[4:].split("\n"):
        k, colon, v = line.partition(":")
        if not colon or k.strip() in keys:
            raise ValueError("the front matter is lines of key: value")
        keys[k.strip()] = v.strip()
    return keys, rest.strip("\n")


def _folder(root, name):
    """The Skill that the folder `root/name` holds (ValueError when it is not one)."""
    with open(os.path.join(root, name, "skill.md"), encoding="utf-8") as f:
        keys, text = _front(f.read(TEXT_MAX + 1024))
    keys_in("the front matter", keys, ("name", "when"))
    if keys.get("name") != name:
        raise ValueError(f"the front matter names {keys.get('name')}, the folder {name}")
    ref, top = {}, os.path.join(root, name, "ref")
    for here, _, files in sorted(os.walk(top)):
        for f in sorted(files):
            path = os.path.relpath(os.path.join(here, f), top).replace(os.sep, "/")
            with open(os.path.join(here, f), encoding="utf-8") as fh:
                ref[path] = fh.read(REF_FILE_MAX + 1)
    entry = {"when": keys.get("when"), "text": text, "ref": ref, "by": "host"}
    _skill(name, entry)
    return Skill(name, entry["when"], text, ref, False, True, "host")


@cache
def shipped(root=SHIPPED):
    """{name: Skill} of the folders under `root`; one that is damaged is not offered (a shipped skill that does not check is a bug a test finds)."""
    out = {}
    try:
        names = sorted(n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n)))
    except OSError:
        return out
    for n in names:
        try:
            out[n] = _folder(root, n)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return out


# ---- the choice ------------------------------------------------------------------------------------------------------------------
# Words that every request has, and the verbs that every `when` line starts with: they say nothing about which skill is needed.
STOP = frozenset({
    "a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "with", "that", "this", "these", "those", "is", "are", "be", "it", "its", "at",
    "as", "by", "from", "not", "no", "my", "me", "i", "you", "your", "we", "can", "could", "would", "will", "should", "do", "does", "did", "have",
    "has", "had", "make", "makes", "build", "create", "want", "need", "show", "give", "get", "new", "use", "used", "please", "some", "any", "one",
    "more", "other", "into", "how", "what", "when", "which", "who", "where", "why", "example", "examples", "like", "just", "also", "about", "then",
    "than", "so", "but", "if", "all", "each",
})
_SUFFIXES = (("ies", "y"), ("ier", "y"), ("ing", ""), ("est", ""), ("ed", ""), ("er", ""), ("s", ""))


def _stem(word):
    for end, new in _SUFFIXES:
        if word.endswith(end) and not word.endswith("ss") and len(word) - len(end) >= 3:
            return word[:-len(end)] + new
    return word


def _words(text):
    return {_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3 and w not in STOP}


def matching(request, skill):
    """The words that a request has in common with a skill's name and `when` (sorted; empty when it does not need the skill). What the `when` says in
    brackets is left out: it says what the skill is not for."""
    outside = re.sub(r"\([^)]*\)", " ", skill.when)
    return sorted(_words(request) & _words(skill.name.replace("-", " ") + " " + outside))


def needed(request, skills, limit=3):
    """The skills (of an iterable of Skill) that the request needs, those with the most words in common first, at most `limit`."""
    scored = sorted(((-len(w), s.name, s) for s in skills if (w := matching(request, s))), key=lambda t: t[:2])
    return [s for _, _, s in scored[:limit]]


class SkillLayer(LiveLayer):
    """The skills.tmk of one state dir. `skills()` is what a brain may be given (the shipped ones under `shipped_root`, the user's own over them);
    `switch` turns one on or off; the rest is in LiveLayer."""
    Error = SkillsError

    def __init__(self, state, base_abi, shipped_root=SHIPPED):
        self._root = shipped_root
        super().__init__(state, base_abi, NAME, "skills", {"skills": {}, "off": []}, _check, SUMMARY, _capabilities)

    def skills(self, only_on=True):
        """{name: Skill}, by name: the shipped ones, each replaced by the user's own of the same name; only those that are on, unless `only_on` is false."""
        self.poll()
        with self._lock:
            doc = self._doc
        out = dict(shipped(self._root))
        for n, e in doc["skills"].items():
            out[n] = Skill(n, e["when"], e["text"], e.get("ref", {}), True, True, e["by"])
        out = {n: Skill(s.name, s.when, s.text, s.ref, s.own, n not in doc["off"], s.by) for n, s in sorted(out.items())}
        return {n: s for n, s in out.items() if s.on or not only_on}

    def switch(self, name, on, by):
        """Turn a skill on or off. The sentence that says what happened; Error for a name that no skill has."""
        if name not in self.skills(only_on=False):
            raise self.Error(f"there is no skill called {name}: :skill lists them")
        def edit(doc):
            names = [n for n in doc["off"] if n != name]
            doc["off"] = names if on else [*names, name]
        verb = "on" if on else "off"
        if not self.change(edit, by, f"skill {name} {verb}"):
            return f"{name} is already {verb}"
        return f"{name} is {verb}"
