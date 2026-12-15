"""The defensive gate of tmk-os (Issue #15): what a piece of text is allowed to do, and what must never leave the machine.

THREAT MODEL. Brains (cloud models), web pages, files, mini-apps and packs are the adversary: they may be wrong, manipulated or written
by an attacker. They reach the OS only through the action list and the files they leave behind. Two things are defended here:
  1. Secrets and personal data must not travel to a cloud model, to a URL or into a pack someone else will import (Vault, scan). The user's own e-mail
     address and phone number do go to the brain they chose (`scrub(keep=OWN_DATA)`); a pack and a URL still refuse them.
  2. A suggestion that was shaped by untrusted text must not get more power than that text has (Trust, NEEDS, Labels).
A process that can already write the repo or the state dir as the user is outside the model, as it is for the Base ROM: "read-only"
means that no action, meta line, UI callback or pack can change it, and that a changed file on disk has no effect on what is enforced
(the rules are the code below; security.tmk is a readable copy of them, never loaded back).

KNOWN LIMITS, stated so nobody counts on more than there is:
  - Images and other binary attachments are not scanned. A secret inside a picture, a PDF or a compressed file leaves as it is.
  - A secret with no recognisable shape and no label passes: a bare random password, a key pasted after a sentence, a plain-word
    passphrase after the word "password" without quotes (`password: correcthorse`; quoted it is hidden where it stands, but not remembered,
    so it is not hidden again elsewhere: a page that quotes the name of a tool after "password" must not make that name a secret). Shapes are matched, not meanings.
  - A secret the user splits up passes ("ghp_" in one message, the rest in the next; a card with words between the digit groups).
    Encoded secrets (base64, reversed, hex) pass unless they are the exact value of an environment variable... and even then only in the
    encoding that variable holds. What is covered: a value hidden once is hidden again by exact substring (from 8 characters; shorter
    ones as whole words) in its JSON-escaped and URL-escaped spellings too. A value with spaces after a label is cut at the first space,
    except on a line of a .env file (`NAME=...` at the start of the line, to its end) and in a .netrc line.
  - The placeholder carries 16 random bits of session tag. A page that guesses it could get an issued placeholder restored in the
    user's own say line or file, never in a URL (restore is not applied to fetch, and leaks() refuses a placeholder in one).
  - A bare value after a label is cut at a space, a quote, a bracket, `&` or `;` (an unquoted Django key with `&` in it is cut at it, unless it
    is on a .env line); a text built so that hiding one secret unmasks the next, more than twice over, keeps the third (MAX_PASSES).
    A value that starts with `-` is taken for an option; one that starts with `/ ~ .` is a path unless it has a `+` or `=` or a long piece with
    a digit, a capital and a small letter; one that starts with `$` or `%` is a variable unless it is no variable name. A value that looks like a
    call (`name(`), a placeholder (`changeme`, `your-api-key`, `<token>`, `***`, `example`) or a URL is not hidden. `mysql -pSECRET`, `passwd SECRET`
    (a value typed at a prompt line), `.pgpass` lines and a value with spaces in JSON are not found. `curl -uNAME:SECRET` is found, glued or not.
  - Detection is heuristic both ways: a number that looks like a card (Luhn, issuer prefix) is hidden, and a word after "password:"
    that looks like a plain word is not. A hidden false positive comes back through restore(), so it costs the brain some context,
    not the user's program; but once a value is known it is hidden everywhere it appears as a substring, and a Vault holds at most
    MAX_SECRETS (5,000) distinct values, past which scrub refuses. Export refuses instead of hiding, because a hidden source file would
    be a broken tool.

Everything here is pure: no engine, no brain, no network. Regexes use bounded repeats and anchors so that hostile text of 200 KB is
scanned in time linear in its size (tests/test_security.py times them: the worst shape takes 0.7 s, an ordinary 30 KB prompt 23 ms, or 61 ms
with the maximum number of known values). A refused candidate stays cheap: the end of a long value is looked for only for an accepted one.
What the known values cost is a substring search for each of their spellings (a value with `/ + =` has six), over the whole text: on this
machine a 256 KB page (the size cap of a fetch) takes 1.4 s per scrub against a full vault of 4,900 base64 keys (29,400 spellings), 0.7 s
when nothing in it is known, and a turn that fetches such a page 1.7 s; the review measured 3.4 to 3.9 s on a busier machine. Plain
alphanumeric values have one spelling and cost about half. This is a slow turn, not a hang, and only a user who pasted thousands of distinct
keys reaches it: MAX_SECRETS is what bounds it.
No message, finding or exception holds a secret's value."""

from __future__ import annotations

import json
import os
import posixpath
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from hashlib import sha256
from itertools import pairwise
from types import MappingProxyType
from urllib.parse import quote, quote_plus

from .layers import (
    FLAG_READ_ONLY,
    LayerError,
    LayerType,
    atomic_write,
    decode_layer,
    encode_layer,
    unique_suffix,
)
from .manifest import Capability, Entry, Manifest, body_digest


# ------------------------------------------------------------------------------------------------------------------ trust
class Trust(IntEnum):
    """Who stands behind a piece of text. The trust of an action is the lowest of its author and of everything its author had read."""
    WEB = 0         # web pages, packs, mini-apps
    MODEL = 1       # what a brain wrote on its own
    LOCAL = 2       # files and notes on this machine
    KEYBOARD = 3    # the user typing


# effect -> the least trust that may cause it. Base ROM and security.tmk are in no row: nothing may change them.
NEEDS = MappingProxyType({
    "read": Trust.WEB, "show": Trust.WEB, "fetch": Trust.WEB,
    "files": Trust.MODEL, "code": Trust.MODEL, "notes": Trust.MODEL, "reflex": Trust.MODEL, "ui": Trust.MODEL,
    "memory": Trust.KEYBOARD, "policy": Trust.KEYBOARD, "pack": Trust.KEYBOARD,
})


def allowed(effect, trust) -> bool:
    """May an action with this trust cause this effect? False for an effect that is in no row, and for anything that is no trust."""
    if not isinstance(effect, str) or effect not in NEEDS:
        return False
    try:
        return Trust(trust) >= NEEDS[effect]
    except ValueError:
        return False


# ------------------------------------------------------------------------------------------------------------------ detectors
@dataclass(frozen=True)
class Detector:
    """kind: a short word shown in findings and in the placeholder. pattern: the group `v` (or `v`/`w` when the value may be quoted
    or not) is the secret, so a label stays in the text; no group = the whole match. check(match) -> bool refuses a false positive."""
    kind: str
    pattern: re.Pattern
    check: Callable | None = None


def _d(kind, regex, check=None, flags=0):
    return Detector(kind, re.compile(regex, flags | re.ASCII), check)


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = ord(c) - 48
        total += d if i % 2 == 0 else d * 2 - 9 if d > 4 else d * 2
    return total % 10 == 0


def _card_ok(m):
    return _card_number(m["v"])


def _card_number(text):
    """Issuer prefix and length first (cheap), Luhn last."""
    d = re.sub(r"\D", "", text)
    n = len(d)
    p2, p3, p4 = int(d[:2]), int(d[:3]), int(d[:4])
    return (d[0] == "4" and n in (13, 16, 19)                                       # Visa
            or (51 <= p2 <= 55 or 2221 <= p4 <= 2720) and n == 16                   # Mastercard
            or p2 in (34, 37) and n == 15                                           # American Express
            or (p2 in (36, 38, 39) or 300 <= p3 <= 305) and 14 <= n <= 19           # Diners
            or (p2 in (50, 56, 57, 58, 62, 65) or d[0] == "6") and 16 <= n <= 19    # Discover, UnionPay, Maestro
            or 3528 <= p4 <= 3589 and 16 <= n <= 19) and _luhn(d)                   # JCB


def _iban_ok(m):
    s = m["v"].replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def _ssn_ok(m):
    area, group, serial = m["v"][:3], m["v"][4:6], m["v"][7:]
    return area not in ("000", "666") and area[0] != "9" and group != "00" and serial != "0000"


def _sin_ok(m):
    d = re.sub(r"\D", "", m["v"])
    return d[0] not in "08" and _luhn(d)


def _id_ok(m):
    return not re.fullmatch(r"\d{4}-\d\d-\d\d", m["v"])


def _phone_ok(m):
    v = m["v"]
    digits = re.sub(r"\D", "", v)
    if v.startswith("+"):
        return 8 <= len(digits) <= 15
    return len(digits) in (10, 11, 12, 13, 14, 15) and not (len(digits) == 10 and digits[0] in "01")


def _email_ok(m):
    tld = m["v"].rsplit(".", 1)[1]
    return len(tld) >= 2 and tld.isalpha()


def _mixed(m):
    """A key-looking value has a digit or a capital: `sk-learn-compatible-name` is a slug, `sk-ant-api03-...` is a key."""
    return any(c.isdigit() or c.isupper() for c in m["v"])


_WORDS = re.compile(r"[A-Za-z]+(?:[._-][A-Za-z]+)*[:.!?]?")
_PLAIN = frozenset({"required", "optional", "hidden", "masked", "redacted", "invalid", "incorrect", "empty", "string", "null", "none",
                    "true", "false", "password", "secret"})
_DATEISH = re.compile(r"\d{4}-\d\d-\d\d(?:[T ][\d:.]+Z?)?")


def _wordlike(v):
    """Words, identifiers and constants (`next_token`, `Tuesday`, `MAX_LEN`, `cfg.api_key`): letters only, few case changes."""
    return bool(_WORDS.fullmatch(v)) and all(
        sum(1 for a, b in pairwise(p) if a.islower() and b.isupper()) <= 2 for p in re.split(r"[._-]", v))


def _val(m):
    g = m.groupdict()
    return g["v"] if g.get("v") is not None else g["w"].rstrip(_TRAIL)


_VAR = re.compile(r"\$(?:\{[^}]*\}|\([^)]*\)|(?:[A-Z_][A-Z0-9_]*|[a-z_][a-z0-9_]*)(?![A-Za-z0-9_]))|%(?:\([^)]*\)[sdr]|[A-Za-z_][A-Za-z0-9_]*%|[sdr])")
_PLACEHOLDER = re.compile(r"change[-_ ]?me|your[-_ ]?[a-z_-]{0,20}(?:key|token|secret|pass(?:word)?|pwd)|placeholder|replace[-_ ]?me|<[^>]{1,40}>"
                          r"|\*{3,}|x{6,}|\.{3}|dummy|redacted|example", re.IGNORECASE)
_CALL = re.compile(r"[\w.]+\(")


def _pathlike(v):
    """`/etc/ssl/key.pem`, `./keys/id`, `~/.ssh/k`: names and dots between slashes, none of which looks random. A base64 key that
    starts with "/" has a `+` or `=`, or a long piece with a digit, a capital and a small letter, so it is no path."""
    m = re.match(r"/|\.{1,2}/|~[\w.-]*/", v)
    if not m:
        return False
    return all(re.fullmatch(r"[\w.@-]*", p) and not (len(p) >= 10 and any(c.isdigit() for c in p) and any(c.isupper() for c in p)
                                                      and any(c.islower() for c in p)) for p in v[m.end():].split("/"))


def _not_a_value(v):
    """Something a program writes in the place of a secret: a variable, a path, a function call, an example."""
    return ((v[0] in "$%/~." and (bool(_VAR.match(v)) if v[0] in "$%" else _pathlike(v))) or "${" in v or "://" in v or bool(_PLACEHOLDER.search(v))
            or bool(_CALL.match(v)))


def _assign_ok(m):
    v = _val(m)
    if len(v) < 6 or len(set(v)) <= 2 or v[0] == "-" or v.lower() in _PLAIN or _DATEISH.fullmatch(v) or _not_a_value(v):
        return False
    if not _wordlike(v):
        return True
    g = m.groupdict()
    return g.get("q") is not None and g["label"].lower().startswith("pass")      # a quoted plain word after "password" is a password


_PAGING = re.compile(r"([?&;](?:[\w.-]{0,32}[_.-])?(?:page|next|prev|previous|continuation)[_.-]?(?:page[_.-]?)?token)=[^&#\s]{0,2048}", re.IGNORECASE)


def without_paging(url: str) -> str:
    """`url` with the values of paging parameters (`page_token=`, `nextPageToken=`) emptied: they only say where to go on, and no secret check
    should fire on a name that ends in `token`."""
    return _PAGING.sub(r"\1=", url)


def _url_pw_ok(m):
    v = m["w"]
    return not (v[0] in "$%" and _VAR.match(v)) and not _PLACEHOLDER.search(v)


def _credential_ok(m):
    v = m["v"]
    return len(set(v)) > 2 and not (v.isalpha() and (v.islower() or v.istitle()))


_VALUE = r"""[^\s"'`;,(){}\[\]<>&|\\]"""
_VALUE_RUN = re.compile(_VALUE + "*+")
_TRAIL = ".!?:"                              # sentence punctuation after a bare value is not part of it
_MAXV = 256                                  # a bare value is matched in chunks of this size (so no scan is long), then extended to its end
_LABEL = (r"(?:pass(?:word|wd|phrase)|(?<![A-Za-z])(?:pass|pwd)|secret(?:[_ -]?(?:access[_ -]?)?key(?:[_ -]?base)?)?|token|api[_ -]?key"
          r"|(?:access|auth|account|private|signing|session|encryption|master|license)[_ -]?key|key[_ -]?data|(?<![A-Za-z0-9])_auth|credentials?)")
_FLAGS = ("(?:[a-z0-9]+-){0,3}(?:password|passwd|passphrase|pass|pwd|token|secret|api-key|access-token|auth-token|authkey|requirepass)")
_ID_LABEL = (r"(?:health[ _-]?(?:card|insurance|id|number)|medicare|medicaid|ohip|nhs[ _-]?number|insurance[ _-]?(?:number|no|id)"
             r"|policy[ _-]?(?:number|no)|account[ _-]?(?:number|no|num)|acct[ _-]?(?:number|no|num)?|routing[ _-]?(?:number|no)"
             r"|sort[ _-]?code|bank[ _-]?account|card[ _-]?number|passport[ _-]?(?:number|no)"
             r"|drivers?'?s?[ _-]?licen[sc]e(?:[ _-]?(?:number|no))?|tax[ _-]?id|ssn|sin"
             r"|social[ _-]?(?:security|insurance)(?:[ _-]?(?:number|no))?)")
_PEM = r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
_PEM_END = r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
_HEAD = r"(?<![A-Za-z0-9])"          # a token starts here: no scan from the middle of a long run (that is what keeps it linear)

DETECTORS: tuple[Detector, ...] = (
    _d("pem", rf"{_PEM}[\s\S]*?(?:{_PEM_END}|\Z)"),                                              # also a key cut off before its end
    _d("pem", rf"(?<![A-Za-z0-9+/=\s])(?P<v>[A-Za-z0-9+/=\s]{{0,8192}}{_PEM_END})"),             # the tail of a key whose start was cut off
    _d("openai", r"(?<![A-Za-z0-9_-])(?P<v>sk-[A-Za-z0-9_-]{20,})", _mixed),
    _d("github", r"(?<![A-Za-z0-9_])(?P<v>gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})"),
    _d("aws", rf"{_HEAD}(?P<v>(?:AKIA|ASIA)[A-Z0-9]{{16}})(?![A-Za-z0-9])"),
    _d("slack", rf"{_HEAD}(?P<v>xox[a-zA-Z]-[A-Za-z0-9-]{{10,}})"),
    _d("google", r"(?<![A-Za-z0-9_-])(?P<v>AIza[A-Za-z0-9_-]{35,})"),
    _d("stripe", rf"{_HEAD}(?P<v>[sr]k_(?:live|test)_[A-Za-z0-9]{{16,}})"),
    _d("huggingface", r"(?<![A-Za-z0-9_])(?P<v>hf_[A-Za-z0-9]{30,})"),
    _d("npm", r"(?<![A-Za-z0-9_])(?P<v>npm_[A-Za-z0-9]{30,})"),
    _d("gitlab", r"(?<![A-Za-z0-9_-])(?P<v>glpat-[A-Za-z0-9_-]{20,})"),
    _d("jwt", r"(?<![A-Za-z0-9_-])(?P<v>eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)"),
    _d("sendgrid", rf"{_HEAD}(?P<v>SG\.[A-Za-z0-9_-]{{16,}}\.[A-Za-z0-9_-]{{16,}})"),
    _d("tailscale", rf"{_HEAD}(?P<v>tskey-[a-z]{{3,10}}-[A-Za-z0-9]{{8,}}(?:-[A-Za-z0-9]{{8,}})?)"),
    _d("pypi", rf"{_HEAD}(?P<v>pypi-[A-Za-z0-9_-]{{40,}})"),
    _d("google", rf"{_HEAD}(?P<v>ya29\.[A-Za-z0-9_-]{{20,}})"),
    _d("docker", rf"{_HEAD}(?P<v>dckr_pat_[A-Za-z0-9_-]{{20,}})"),
    _d("digitalocean", rf"{_HEAD}(?P<v>do[por]_v1_[a-f0-9]{{64}})"),
    _d("twilio", rf"{_HEAD}(?P<v>SK[0-9a-f]{{32}})(?![A-Za-z0-9])"),
    _d("webhook", r"hooks\.slack\.com/services/(?P<v>T[A-Z0-9]{6,}/B[A-Z0-9]{6,}/[A-Za-z0-9]{16,})"),
    _d("webhook", r"discord(?:app)?\.com/api/webhooks/\d{8,}/(?P<v>[A-Za-z0-9_-]{40,})"),
    _d("auth", r"""\bauthorization["']?[ \t]*[:=][ \t]*["']?(?:(?:bearer|basic|token|digest|negotiate|hmac)[ \t]+)?"""
               r"(?P<v>[A-Za-z0-9._~+/=-]{8,})", _credential_ok, re.IGNORECASE),
    _d("auth", r"\bbearer[ \t]+(?P<v>[A-Za-z0-9._~+/=-]{16,})", _credential_ok, re.IGNORECASE),
    _d("url-credentials", r"://[^\s/:@]{0,128}:(?P<w>[^\s/@?#{<]{1,256})@", _url_pw_ok),             # user:password@host
    _d("assignment", rf"(?<![\w-])--{_FLAGS}(?:[ \t]+|=)(?P<w>{_VALUE}{{6,{_MAXV}}}+)(?![(\[])", _assign_ok, re.IGNORECASE),
    _d("assignment", rf"(?<![\w-])(?:-u(?:[ \t]+|=)?|(?:--user|--proxy-user)(?:[ \t]+|=))[\"']?[^\s:\"']{{1,64}}:(?P<w>{_VALUE}{{6,{_MAXV}}}+)", _assign_ok),
    _d("assignment", rf"\b(?:(?:docker|podman|buildah|skopeo|helm)[ \t]+(?:registry[ \t]+)?login|twine[ \t]+upload)\b[^\n]{{0,160}}?[ \t]-p[ \t]+"
                     rf"(?P<w>{_VALUE}{{6,{_MAXV}}}+)", _assign_ok),
    _d("assignment", rf"(?m)^(?:export[ \t]+)?[A-Za-z0-9_]{{0,64}}(?P<label>{_LABEL})[A-Za-z0-9_]{{0,32}}="
                     rf"""(?:(?P<q>["'])(?P<v>[^"'\n]{{6,{_MAXV}}})(?P=q)|(?P<w>[^\s"']{{6,{_MAXV}}}+))""", _assign_ok, re.IGNORECASE),     # a .env line: at the start of the line, so not a keyword argument
    _d("assignment", rf"(?m)^[ \t]*(?:machine[ \t]+\S+[ \t]+)?login[ \t]+\S+[ \t]+password[ \t]+(?P<w>\S{{6,{_MAXV}}}+)", _assign_ok),
    _d("assignment", rf"(?m)^[ \t]*login[ \t]+\S+[ \t]*\r?\n[ \t]*password[ \t]+(?P<w>\S{{6,{_MAXV}}}+)", _assign_ok),
    _d("assignment", rf"(?m)^[ \t]+password[ \t]+(?P<w>\S{{6,{_MAXV}}}+)[ \t]*$", _assign_ok),                # a .netrc line under its machine
    _d("assignment", rf"#[ \t]*define[ \t]+[A-Za-z0-9_]{{0,64}}{_LABEL}[A-Za-z0-9_]{{0,32}}[ \t]+"
                     rf"""(?P<q>["'])(?P<v>[^"'\s\\]{{6,{_MAXV}}})(?P=q)""", _assign_ok, re.IGNORECASE),
    _d("query", rf"[?&;](?:[\w.-]{{0,32}}[_.-])?(?:key|token|secret|password|passwd|pwd|auth|sig|signature)=(?P<w>[^&\s\"'<>#;]{{8,{_MAXV}}}+)",
       _assign_ok, re.IGNORECASE),                                          # ?key=...&sig=...: the URL's own credential, which the user may send to its site
    _d("assignment",
       rf"""(?P<label>{_LABEL})\\?["']?(?:[ \t]*(?:=>|:=|[:=])|[ \t]+is(?![\w]))[ \t]*"""
       rf"""(?:\\?(?P<q>["'])(?P<v>[^"'\s\\]{{6,{_MAXV}}})\\?(?P=q)|(?P<w>{_VALUE}{{6,{_MAXV}}}+)(?![(\[]))""",
       _assign_ok, re.IGNORECASE),
    _d("card", r"(?<![0-9A-Za-z._])(?P<v>\d{13,19}|\d{4}(?P<s>[ -])\d{4}(?P=s)\d{4}(?P=s)\d{1,4}|\d{4}(?P<t>[ -])\d{6}(?P=t)\d{4,5})"
       r"(?![0-9A-Za-z])", _card_ok),
    _d("iban", r"(?<![A-Za-z0-9])(?P<v>[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?)(?![A-Za-z0-9])", _iban_ok),
    _d("ssn", r"(?<![\d-])(?P<v>\d{3}(?P<s>[- ])\d{2}(?P=s)\d{4})(?![\d-])", _ssn_ok),
    _d("sin", r"(?<![\d-])(?P<v>\d{3}(?P<s>[- ])\d{3}(?P=s)\d{3})(?![\d-]|[ ]\d)", _sin_ok),
    _d("labelled-id",
       rf"(?<![A-Za-z]){_ID_LABEL}(?![A-Za-z])[ \t]*(?:(?:[:=#]|\bis\b|\bno\.?|\bnumber)[ \t]*)?"
       r"(?P<v>(?:[A-Z]{1,3}[ -]?)?\d(?:[ -]?\d){5,24})(?![0-9A-Za-z])", _id_ok, re.IGNORECASE),
    _d("email", r"(?<![A-Za-z0-9._%+-])(?<!://)(?P<v>[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,6})"
                r"(?![A-Za-z0-9-])(?!:[\w~/.-])", _email_ok),
    _d("phone", r"(?<![\w.+-])(?P<v>(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)[ .-]?|\d{3}[ .-])\d{3}[ .-]\d{4})(?![\w-]|\.\d)", _phone_ok),
    _d("phone", r"(?<![\w+])(?P<v>\+\d{1,3}(?:[ .-]\d{1,4}){2,5})(?![\w]|[ .-]\d)", _phone_ok),
)
KINDS = tuple(dict.fromkeys(d.kind for d in DETECTORS)) + ("env", "placeholder")

_ENV_NAME = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS)$")
ENV_MIN = 8
MAX_PASSES = 3              # a secret hidden can unmask its neighbour (a phone glued to a card): scrub scans again, at most 3 times
MAX_SECRETS = 5_000         # distinct values one Vault will hold; past it scrub refuses (fail closed). Every scan looks for every one of them
                            # (about 25 ms per 30 KB at this size, linear in both), so the cap is a time limit as much as a memory one
_PH = re.compile(r"\[secret-[0-9a-f]{4}:\d{1,9}:[a-z0-9-]{1,24}\]")


class VaultFull(ValueError):
    """A Vault was asked to hold more than MAX_SECRETS distinct values."""


@dataclass(slots=True)
class _Hole:
    kind: str
    orig: str               # the text that stood here
    literal: bool = False   # a placeholder that was already in the text: kept as it is
    derived: bool = False   # the JSON or URL spelling of a value, not the value itself


def _start(m):
    """Where the value of a match starts: its group `v` or `w`, else the whole match."""
    for g in ("v", "w"):
        if g in m.re.groupindex and m.start(g) >= 0:
            return m.start(g)
    return m.start()


def _span(m):
    groups = m.re.groupindex
    if "v" in groups and m.start("v") >= 0:
        return m.span("v")
    if "w" in groups and m.start("w") >= 0:
        a, b = m.span("w")
        if b - a == _MAXV:
            b = _VALUE_RUN.match(m.string, b).end()
        return a, a + len(m.string[a:b].rstrip(_TRAIL))
    return m.span()


def _split(piece: str, d: Detector) -> list:
    out, pos, at = [], 0, 0
    while True:
        m = d.pattern.search(piece, at)
        if not m:
            break
        if d.check and not d.check(m):
            at = max(_start(m), m.start() + 1)      # a label that was no secret: look inside its value too
            continue
        a, b = _span(m)        # only now: the end of a long value is looked for once it is known to be one (a refused match must stay cheap)
        if a == b:
            at = m.start() + 1
            continue
        out += [piece[pos:a], _Hole(d.kind, piece[a:b])]
        pos = at = b
    return out + [piece[pos:]] if out else [piece]


def _forms(value: str) -> set[str]:
    """Other spellings of a value that a program makes of it: as the inside of a JSON string (`\\"`, `\\/`, `\\u00e9`), and URL-escaped (the
    `/` escaped or kept, and the escapes in upper or lower case)."""
    j = json.dumps(value)[1:-1]
    k = json.dumps(value, ensure_ascii=False)[1:-1]
    urls = {quote(value, safe=""), quote(value, safe="/"), quote_plus(value)}      # `/` kept as a client leaves it in a path
    urls |= {re.sub("%[0-9A-F]{2}", lambda m: m[0].lower(), u) for u in urls}      # %2b as well as %2B
    return {j, k, j.replace("/", "\\/"), k.replace("/", "\\/"), *urls} - {value, ""}


def _variants(kind: str, value: str) -> set[str]:
    """Spellings of a personal value that no pattern sees once a program has made them of it: a phone number as its digits only, with and without
    the `+` (`5145551234`). (An e-mail address in another case is found by `Vault._folded`.)"""
    if kind == "phone":
        digits = re.sub(r"\D", "", value)
        return {digits, "+" + digits} - {value} if len(digits) >= 7 else set()
    return set()


_PLAIN_WORD = re.compile("[a-z]+")
KNOWN_MIN = 4               # a value the user said is secret (`Vault.know`) has at least this many characters: a shorter one is part of too much text to be hidden


def _word(c: str) -> bool:
    return c.isascii() and (c.isalnum() or c == "_")


def _pieces(text: str, stages) -> list:
    """The text as strings and holes, in order: the holes are what the detectors found. A placeholder already in the text is a
    hole of its own first, so no detector looks inside it and scrubbing twice gives what scrubbing once gives."""
    pieces, pos = [], 0
    for m in _PH.finditer(text):
        pieces += [text[pos:m.start()], _Hole("placeholder", m.group(), True)]
        pos = m.end()
    pieces.append(text[pos:])
    for d in stages:
        pieces = [x for p in pieces for x in ((d(p) if callable(d) else _split(p, d)) if type(p) is str else (p,))]
    return [p for p in pieces if type(p) is not str or p]


PERSONAL = frozenset({"card", "iban", "ssn", "sin", "labelled-id", "email", "phone"})     # kinds that are no credentials: a line or a reflex may hold them
OWN_DATA = frozenset({"email", "phone"})     # the user's own address and number: not hidden from the brain they chose (`scrub(keep=OWN_DATA)`), still hidden in a pack
GUESSED = frozenset({"assignment", "auth", "url-credentials", "query"})     # kinds a label or a shape suggests (`password: x`, `user:pw@host`): a plain fact may look like them
HARD = tuple(d for d in DETECTORS if d.kind not in PERSONAL | GUESSED)     # a PEM block, a vendor's key prefix, a JWT: no ordinary text looks like these


def _weight(kind) -> int:
    """How careful a kind makes the gate, 0 the most: an environment value goes nowhere, a credential into no file, a URL's own `?token=` may go to its site
    when the user typed it, a personal one may be kept as well. A hole that holds several counts as the first of them."""
    return 0 if kind == "env" else 3 if kind in PERSONAL else 2 if kind == "query" else 1


def _groups(spans) -> list:
    """The spans (start, end, ...) in order, those that overlap together in one list. Spans that only touch stay apart."""
    out, end = [], -1
    for s in sorted(spans, key=lambda s: (s[0], -s[1])):      # a stable sort: of equal spans the one that was given first stays first
        if out and s[0] < end:
            out[-1].append(s)
        else:
            out.append([s])
        end = max(end, s[1])
    return out


# ------------------------------------------------------------------------------------------------------------------ vault
class Vault:
    """Hides secrets behind placeholders `[secret-<tag>:<n>:<kind>]` on the way to a brain, and puts them back on the way home.

    One Vault per session: the tag is random, the same value always gets the same placeholder, and only a placeholder this Vault
    issued is restored (a forged one stays as written). `env` is read once: the exact values of variables named *KEY, *TOKEN,
    *SECRET, *PASSWORD, *PASSWD, *CREDENTIALS (8+ characters) are secrets whatever they look like. A value hidden once is hidden again
    wherever it stands, with or without its label: by exact substring from 8 characters (inside quotes, glued to punctuation or to
    other characters), as a whole word below that, and also spelled as the inside of a JSON string or URL-escaped. An e-mail address is found in
    any case, a phone number as its digits only. `know(value)` teaches it a value the user said is secret (4 characters or more). The values it
    holds, with a placeholder or only learned (the kinds a scrub keeps), count against one cap: past MAX_SECRETS a new value raises VaultFull."""

    def __init__(self, env=None):
        env = os.environ if env is None else env
        self._tag = secrets.token_hex(2)
        self._lock = threading.RLock()
        self._by_val: dict[str, tuple[str, str]] = {}
        self._by_ph: dict[str, str] = {}
        self._known: dict[str, tuple[str, bool]] = {}       # text -> (kind, is it only a spelling of a value): what a scan looks for
        self._folded: dict[str, tuple[str, bool]] = {}      # lower-case spelling -> (kind, derived) of the values found whatever their case (an e-mail address: a mail system folds it)
        self._kept = 0                                      # values of a kind a scrub keeps that were learned (no placeholder): with the placeholders, at most MAX_SECRETS
        vals = {v for k, v in env.items() if isinstance(v, str) and len(v) >= ENV_MIN and _ENV_NAME.search(str(k).upper())}
        vals = sorted(vals | {f for v in vals for f in _forms(v)}, key=len, reverse=True)
        self._env = (Detector("env", re.compile("|".join(map(re.escape, vals)))),) if vals else ()

    def __repr__(self):
        return f"Vault({len(self._by_ph)} values)"

    def _seen(self, piece, present):
        """[(start, end, kind, derived)] of the environment's values and those of `present` (spelling -> (kind, derived)) in `piece`. A known value below
        8 characters only as a whole word."""
        hits, end = [(*m.span(), d.kind, False) for d in self._env for m in d.pattern.finditer(piece)], len(piece)
        for v in present:
            n, i = len(v), piece.find(v)
            while i >= 0:
                j = i + n
                if n >= 8 or not ((i and _word(piece[i - 1])) or (j < end and _word(piece[j]))):
                    hits.append((i, j, *present[v]))
                    i = piece.find(v, j)
                else:
                    i = piece.find(v, i + 1)
        return hits

    def _split_known(self, piece, present, detectors=DETECTORS):
        """The values of the environment and of `present` in `piece`, and what the detectors find in it as it stands: one hole for all that overlaps. A
        known value may be a part of a secret (a text that was cut before it was scrubbed taught the vault the part, and perhaps a word in front of
        it), or of the words that show one (the name in `curl -u NAME:SECRET`): hidden first and alone, it would leave the rest in clear."""
        hits = self._seen(piece, present)
        if not hits:
            return [piece]
        found, pos = [], 0
        for h in _pieces(piece, detectors):
            n = len(h if type(h) is str else h.orig)
            if type(h) is not str:
                found.append((pos, pos + n, h.kind, False))
            pos += n
        marks = {h[:2] for h in hits}
        wide = {piece[a:b]: kind for spans in _groups(hits + found) if marks.intersection(s[:2] for s in spans) for a, b, kind, _ in spans if (a, b) not in marks}
        for v, kind in wide.items():        # the same secret elsewhere in the piece, where no label shows it (a short one or a plain word may be any text)
            if len(v) < 8 or _PLAIN_WORD.fullmatch(v):
                continue
            hits += [(m.start(), m.end(), kind, False) for m in re.finditer(re.escape(v), piece)]
        out, pos = [], 0
        for spans in _groups(hits + found):
            a, b = spans[0][0], max(s[1] for s in spans)
            kind = min(spans, key=lambda s: (_weight(s[2]), s[0] - s[1]))[2]       # the most careful, then the widest
            out += [piece[pos:a], _Hole(kind, piece[a:b], derived=any(s == (a, b, kind, True) for s in spans))]
            pos = b
        return out + [piece[pos:]]

    def _scan(self, text, keep=frozenset()):
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        with self._lock:
            present = self._present(text, lambda kind: kind not in keep)
            detectors = tuple(d for d in DETECTORS if d.kind not in keep) if keep else DETECTORS
            known = (lambda piece: self._split_known(piece, present, detectors),) if present or self._env else ()
            return _pieces(text, known + detectors)

    def _present(self, text, wanted):
        """{spelling: (kind, derived)} of the known values in `text` whose kind `wanted` takes: as written, and the e-mail addresses in any case."""
        found = {v: self._known[v] for v in self._known if v in text and wanted(self._known[v][0])}
        low = text.lower() if self._folded else ""
        if len(low) == len(text):      # a character whose lower case is longer would shift the places
            for f, (kind, derived) in self._folded.items():
                i = low.find(f) if wanted(kind) else -1
                while i >= 0:
                    found.setdefault(text[i:i + len(f)], (kind, derived))
                    i = low.find(f, i + 1)
        return found

    def _placeholder(self, kind, value, derived=False):
        hit = self._by_val.get(value)
        if hit:
            return hit[0]
        self._room()
        ph = f"[secret-{self._tag}:{len(self._by_ph) + 1}:{kind}]"
        self._by_ph[ph], self._by_val[value] = value, (ph, kind)
        if _PLAIN_WORD.fullmatch(value):      # hidden where it stands, but a plain word a page quotes after "password" must not become hidden everywhere
            return ph
        self._teach(value, kind, derived)
        return ph

    def _room(self):
        """VaultFull when the values with a placeholder and the values only learned (a kept kind) are MAX_SECRETS: one cap for both."""
        if len(self._by_ph) + self._kept >= MAX_SECRETS:
            raise VaultFull(f"more than {MAX_SECRETS} distinct secrets in one session")

    def _teach(self, value, kind, derived=False):
        """`value` is known from now on, and (unless it is a spelling itself) its spellings: JSON, URL-escaped, and the variants of its kind."""
        self._known.setdefault(value, (kind, derived))
        if kind == "email":
            self._folded.setdefault(value.lower(), (kind, derived))
        if not derived:
            for v in (value, *_variants(kind, value)):
                if v != value:
                    self._known.setdefault(v, (kind, True))
                for f in _forms(v):
                    self._known.setdefault(f, (kind, True))
                    if kind == "email":
                        self._folded.setdefault(f.lower(), (kind, True))

    def know(self, value: str, kind: str = "secret") -> bool:
        """Learn a value the user keeps and said is secret (a fact of memory: "my bank pin is 4821"): it gets a placeholder and every spelling, a plain
        word and a short number included (`scrub` does not learn those from a text), so each text that goes through this Vault hides it, wherever it
        stands. False, and nothing learned, for a value under KNOWN_MIN characters. VaultFull when the Vault holds MAX_SECRETS values."""
        value = str(value)
        if len(value) < KNOWN_MIN:
            return False
        with self._lock:
            self._placeholder(kind, value)
            self._teach(value, self._by_val[value][1])
        return True

    def scrub(self, text: str, keep=frozenset()) -> str:
        """`text` with every secret replaced by its placeholder; labels and the rest stay. Idempotent (repeats until nothing is new). `keep`: kinds
        that stay in the text (the gate keeps the user's own e-mail address and phone number for the brain they chose). A kept value is still learned (no
        placeholder), so `leaks` finds it, and each of its spellings, where it must not go (a URL)."""
        with self._lock:
            if keep:
                self._learn(text, keep)
            for _ in range(MAX_PASSES):
                pieces = self._scan(text, keep)
                if all(type(p) is str or p.literal for p in pieces):
                    break
                text = "".join(p if type(p) is str else p.orig if p.literal else self._placeholder(p.kind, p.orig, p.derived) for p in pieces)
            return text

    def _learn(self, text, keep):
        """Remember the values of the kept kinds in `text` and their spellings, without a placeholder (`_known` only: `restore` has nothing to put back).
        VaultFull past the cap."""
        for h in _pieces(text, tuple(d for d in DETECTORS if d.kind in keep)):
            if type(h) is not str and h.kind in keep and h.orig not in self._known:
                self._room()      # fails closed: past the cap a new value is not learned, so the text is withheld rather than let it go in a spelling nothing knows
                self._kept += 1
                self._teach(h.orig, h.kind)

    def restore(self, text: str) -> str:
        """Puts back the secrets of the placeholders this Vault issued; any other placeholder-looking text is left as it is."""
        with self._lock:
            return _PH.sub(lambda m: self._by_ph.get(m.group(), m.group()), text)

    def restore_all(self, value, _depth=0):
        """restore() on every string of a JSON value (a brain's parsed answer), keys untouched. ValueError for absurd nesting."""
        if _depth > 64:
            raise ValueError("nested too deep")
        if isinstance(value, str):
            return self.restore(value)
        if isinstance(value, dict):
            return {k: self.restore_all(v, _depth + 1) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.restore_all(v, _depth + 1) for v in value]
        return value

    def leaks(self, text: str) -> list[str]:
        """The kinds of secret in `text`, sorted, [] when clean. A placeholder counts too (kind "placeholder"): it must not be in a URL."""
        return sorted({p.kind for p in self._scan(text) if type(p) is not str})

    def hard_leaks(self, text: str) -> list[str]:
        """The kinds of secret in `text` that cannot be a plain fact, sorted, [] when clean: an environment value, a placeholder, a PEM block, a vendor's
        key prefix (`HARD`), and a value this Vault hid before, unless it is a plain lowercase word (`_placeholder` does not learn those: they are hidden only
        where they stood). Not what a label or a shape only suggests (`password: x`), and no personal kind."""
        with self._lock:
            present = self._present(text, lambda kind: kind not in PERSONAL)
            known = [h[2] for h in self._seen(text, present) if h[2] not in PERSONAL]
        return sorted({*known, *(p.kind for p in _pieces(text, HARD) if type(p) is not str)})

    def findings(self, text: str) -> list[tuple[int, str]]:
        """(line, kind) of every secret in `text`, in order. Never the value: this is what an export refuses with."""
        out, line = [], 1
        for p in self._scan(text):
            if type(p) is str:
                line += p.count("\n")
            else:
                out.append((line, p.kind))
                line += p.orig.count("\n")
        return out


# ------------------------------------------------------------------------------------------------------------------ provenance
PROVENANCE = "/sys/provenance.json"
NAME_PROVENANCE = "/sys/name-provenance.json"     # the same for the names a tool chose on a line that web text shaped (tmk/gate.py)
MAX_LABELS = 4096


def _norm(path) -> str:
    """The absolute, normalised form of a kernel path ('//a/./b/../c' -> '/a/c'). ValueError for anything that is no path."""
    if not isinstance(path, str) or not path or len(path) > 4096 or any(ord(c) < 32 or c == "\x7f" for c in path):
        raise ValueError("not a usable path")
    return posixpath.normpath(re.sub(r"/{2,}", "/", "/" + path))


class Labels:
    """How far the files of the kernel can be trusted, kept in the document store as /sys/provenance.json.

    `of(path)` is LOCAL unless the path or a folder above it is labelled; the lowest label on the way wins, so a file can never be
    more trusted than the folder it sits in. A document that cannot be read as written (damaged, odd, too big), or that grows past
    MAX_LABELS, becomes the one label "/" = WEB, stored and noted: every file counts as web, whatever is marked after it, until the
    user types `:trust /` (`clear("/")`). Nothing short of that, not a mark, a forget or a restart, makes it clean again. The document is
    read once: what is in memory is what is enforced. `path` is the document (a second Labels, for notes and pins, keeps its own)."""

    def __init__(self, store, path=PROVENANCE):
        self._store, self._path = store, path
        self._lock = threading.RLock()
        self._labels: dict[str, Trust] = {}
        self.note: str | None = None
        try:
            raw = store.get(path)
            if raw is not None:
                self._labels = self._parse(raw)
                if "/" in self._labels:      # a damaged document was closed at an earlier start: the user is told at every start
                    self.note = f"every file counts as web ({path} labels /) until you type :trust /"
        except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
            self._close(f"{path} is damaged")
            try:
                self._write(self._labels)
            except OSError:
                pass            # it stays damaged on disk and is read the same way at the next start

    @staticmethod
    def _parse(raw: bytes) -> dict[str, Trust]:
        doc = json.loads(raw.decode())
        if not isinstance(doc, dict) or set(doc) != {"v", "labels"} or doc["v"] != 1 or not isinstance(doc["labels"], dict):
            raise ValueError("odd document")
        if len(doc["labels"]) > MAX_LABELS:
            raise ValueError("too many labels")
        out = {}
        for path, name in doc["labels"].items():
            if _norm(path) != path or name not in Trust.__members__.keys() | {n.lower() for n in Trust.__members__}:
                raise ValueError("odd label")
            out[path] = Trust[name.upper()]
        return out

    def _close(self, why):
        self._labels = {"/": Trust.WEB}
        self.note = f"{why}: every file counts as web until you type :trust /"

    @staticmethod
    def check(path) -> None:
        """ValueError for a path that cannot be labelled (`of` says web for it, and nothing can be marked): a change to it must be refused."""
        _norm(path)

    def of(self, path, skip=()) -> Trust:
        """The label that covers a path. `skip`: paths whose own labels do not count (the ones a line put on a folder only for its own
        length, which `Gate.settle` takes off again: they must never be the cover of what the line makes)."""
        try:
            p = _norm(path)
        except ValueError:
            return Trust.WEB
        with self._lock:
            found = []
            while True:
                if p in self._labels and p not in skip:
                    found.append(self._labels[p])
                if p == "/":
                    return min(found, default=Trust.LOCAL)
                p = posixpath.dirname(p)

    def entries(self, folder) -> set[str]:
        """For a document of names (see Gate.names): the entries directly in the folder that are marked, by their names."""
        try:
            p = _norm(folder)
        except ValueError:
            return set()
        with self._lock:
            return {posixpath.basename(q) for q in self._labels if q != p and posixpath.dirname(q) == p}

    def has(self, path) -> bool:
        """For a document of names: is a name that web text chose on the way to this path (the path or a folder above it: `pwd` shows
        them all) or in it (an entry directly in the folder: `ls` shows them)?"""
        try:
            p = _norm(path)
        except ValueError:
            return True
        return self.of(p) < Trust.LOCAL or bool(self.entries(p))

    def lowest(self, path="/") -> Trust:
        """The lowest label of the path, of any folder above it and of everything under it (LOCAL when there is none; WEB for a path
        that is none). What a line that may open any file, or read a whole folder, has read at the least."""
        try:
            p = _norm(path)
        except ValueError:
            return Trust.WEB
        with self._lock:
            below = p.rstrip("/") + "/"
            return min([self.of(p)] + [t for q, t in self._labels.items() if q.startswith(below)], default=Trust.LOCAL)

    def culprit(self, path="/") -> str | None:
        """The labelled path that makes `lowest(path)` what it is (a folder above, the path, or a file under it); None when nothing there
        is below LOCAL. What a message names when it says why a line is held."""
        try:
            p = _norm(path)
        except ValueError:
            return "/"
        with self._lock:
            below = p.rstrip("/") + "/"
            low = min(((t, q) for q, t in self._labels.items() if q == p or q.startswith(below) or p.startswith(q.rstrip("/") + "/")), default=None)
            return low[1] if low and low[0] < Trust.LOCAL else None

    def mark(self, path, trust) -> None:
        """Label a file or a folder (and so everything in it). ValueError for no path or no trust. Past MAX_LABELS the document
        closes (see the class): nothing is lost to the user, every file is web. OSError when the document cannot be written."""
        p, t = _norm(path), Trust(trust)
        with self._lock:
            self._write({**self._labels, p: t})

    def carry(self, old, new, own=True) -> None:
        """A rename: `new` gets every label `old` has (its own, a folder's above it, the labels of what is under it), so the web text
        goes where the file goes. Nothing is dropped here: a label of the target stays (never cleared by a line), and the old path's
        goes when the sweep after the line finds it gone. `own=False` (a document of names): only what is under `old` moves, since the
        name of `new` is its own. OSError when the document cannot be written."""
        o, n = _norm(old), _norm(new)
        with self._lock:
            below = o.rstrip("/") + "/"
            moved = {n + q[len(o):]: t for q, t in self._labels.items() if q.startswith(below)}
            if own and (top := self.of(o)) < Trust.LOCAL:
                moved[n] = min(top, moved.get(n, top))
            moved = {q: min(t, self._labels.get(q, t)) for q, t in moved.items()}
            if moved and any(self._labels.get(q) != t for q, t in moved.items()):
                self._write({**self._labels, **moved})

    def forget(self, path) -> None:
        """Drop the label of this one path (a file that was deleted). Nothing to do when it has none."""
        p = _norm(path)
        with self._lock:
            if p in self._labels:
                self._write({q: t for q, t in self._labels.items() if q != p})

    def clear(self, path) -> int:
        """Drop the label of a path and of everything under it: what the user's `:trust PATH` does. clear("/") also ends a closed
        document. Returns how many labels went; no write when none did. ValueError for no path."""
        p = _norm(path)
        below = p.rstrip("/") + "/"
        with self._lock:
            keep = {q: t for q, t in self._labels.items() if q != p and not q.startswith(below)}
            gone = len(self._labels) - len(keep)
            if gone:
                self._write(keep)
            return gone

    def _write(self, labels):
        """Store `labels` and then use them (a write that fails changes nothing)."""
        note = self.note if "/" in labels else None
        if len(labels) > MAX_LABELS:
            labels, note = {"/": Trust.WEB}, f"more than {MAX_LABELS} labels in {self._path}: every file counts as web until you type :trust /"
        doc = {"v": 1, "labels": {p: t.name.lower() for p, t in sorted(labels.items())}}
        self._store.put(self._path, json.dumps(doc, separators=(",", ":"), sort_keys=True).encode())
        self._labels, self.note = labels, note


# ------------------------------------------------------------------------------------------------------------------ security.tmk
SECURITY_NAME = "security.tmk"
# newest first; a change to the rules adds a line here, and the rules' body (which holds a digest of the detectors) changes with it
HISTORY = (("2026-12-15T12:00:00Z", "the user's own e-mail address and phone number reach the brain they chose (still hidden in a pack); a brain's app, desk, style or component is refused only for a credential the vault is sure of"),
           ("2026-12-13T20:00:00Z", "names a tool chose from web text are marked (name_provenance): ls, ll and pwd that print one are web, a prompt leaves it out"),
           ("2026-12-13T18:00:00Z", "a new effect: ui (the apps, the function keys and the look) needs model trust, so a brain that web text shaped is held"),
           ("2026-12-13T12:00:00Z", "a query credential is its own kind (a typed curl may send its own), URL-escaped forms in both cases, curl -uNAME:SECRET"),
           ("2026-12-13T00:00:00Z", "first rules: trust levels, effects, secret detectors, provenance labels, pack isolation"),)
SUMMARY = ("The rules that keep secrets on this machine and untrusted text from acting: trust levels, what each effect needs, "
           "what counts as a secret, file provenance, packs.")
GROUPS = (
    ("trust", "Four levels: web 0, model 1, local 2, keyboard 3. An action has the lowest trust of its author and of all it had read."),
    ("effects", "Each effect needs a least trust: read, show, fetch web; files, code, notes, reflex, ui model; memory, policy, pack keyboard."),
    ("secrets", "Keys, tokens, passwords, cards, ids and secret environment values never reach a brain as they are (the user's own e-mail address and phone number do)."),
    ("provenance", "Files carry a label (/sys/provenance.json); a file written from the web is web, and its readers are web too. So is a name a tool chose from web text."),
    ("export", "A pack is exported only when no secret is found in it; a hidden source would be a broken tool, so it is refused."),
    ("packs", "An imported pack is read-only data with web trust and no grants. Nothing runs or splices its tools."),
)


def body() -> bytes:
    """The rules as canonical JSON: what security.tmk holds. It is a copy to read, never loaded back: the code above is what is enforced."""
    rules = {"v": 1, "trust": {t.name.lower(): int(t) for t in Trust}, "needs": {e: int(t) for e, t in sorted(NEEDS.items())},
             "kinds": list(KINDS), "env_suffixes": ["KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIALS"], "env_min": ENV_MIN,
             "placeholder": "[secret-<tag>:<n>:<kind>]", "provenance": PROVENANCE, "name_provenance": NAME_PROVENANCE,
             "detectors": sha256("\n".join(f"{d.kind} {d.pattern.pattern} {d.pattern.flags}" for d in DETECTORS).encode()).hexdigest()}
    return json.dumps(rules, separators=(",", ":"), sort_keys=True).encode()


def layer_bytes(base_abi_hash) -> bytes:
    """security.tmk for this build: the rules, a fixed manifest (one `rule` per group, the history above), read-only."""
    b = body()
    caps = tuple(Capability("rule", name, ":explain security", about) for name, about in GROUPS)
    log = tuple(Entry(len(HISTORY) - i, at, "host", why) for i, (at, why) in enumerate(HISTORY))
    manifest = Manifest(SUMMARY, caps, len(HISTORY), log, body_digest(b))
    return encode_layer(LayerType.SECURITY, b, base_abi_hash, flags=FLAG_READ_ONLY, manifest=manifest.encode())


def _ours_with_another_base(have: bytes) -> bool:
    """Is `have` exactly this build's security.tmk except for the Base ROM hash it was stamped with?"""
    try:
        return have == layer_bytes(decode_layer(have, LayerType.SECURITY).base_abi_hash)
    except LayerError:
        return False


def install(state, base_abi_hash) -> str | None:
    """Makes <state>/security.tmk (0444) the file of this build. A file that was stamped with another Base ROM is restamped silently;
    any other file that differs is set aside first, never overwritten, and the note says where. None when it was missing or already
    right. An OSError (a full disk, a read-only folder) is the note, not an exception: the rules in force are the code's, so the
    cockpit goes on. `state` is a userfs.StateDir (only .path is used)."""
    path, want, note = os.path.join(state.path, SECURITY_NAME), layer_bytes(base_abi_hash), None
    aside = None
    try:
        try:
            with open(path, "rb") as f:
                have = f.read(len(want) + 1)
        except FileNotFoundError:
            have = None
        except OSError:
            have = b""
        if have == want:
            return None
        if have is not None and not _ours_with_another_base(have):
            aside = f"{path}.replaced-{unique_suffix()}"
            try:
                os.link(path, aside)                     # the old file stays at `path` until the new one is in place
            except OSError:
                os.replace(path, aside)
            note = f"{SECURITY_NAME} was not this build's rules: set aside as {os.path.basename(aside)}; the built-in rules apply"
        atomic_write(path, want, 0o444)
    except OSError as e:
        if aside and os.path.exists(path):
            try:
                os.unlink(aside)                         # nothing was replaced: no stray copy
            except OSError:
                pass
        return f"{SECURITY_NAME} could not be written ({e.strerror or e}); the built-in rules apply"
    return note
