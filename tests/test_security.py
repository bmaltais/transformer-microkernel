"""tmk/security.py: trust, the secret detectors and the Vault, file provenance, security.tmk. Pure: no engine, no network.

Every secret below is fake and put together at run time, so that no secret scanner sees one in this file."""
import collections
import glob
import json
import os
import pathlib
import random
import re
import stat
import string
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import security as S
from tmk.layers import FLAG_MANIFEST, FLAG_READ_ONLY, LayerType, decode_layer
from tmk.manifest import describe
from tmk.security import Labels, Trust, Vault, allowed
from tmk.store import DirStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ABI = bytes(range(32))
# fake secrets, assembled here (never a literal that looks like one)
GHP = "ghp_" + "A1b2" * 9
PAT = "github_pat_" + "A1b2C3" * 5
AWS = "AKIA" + "ABCD2345" * 2
SLACK = "xoxb-" + "1234567890-" * 2 + "abcdefghij"
GOOG = "AIza" + "Sy" + "A1b2" * 8 + "x"
STRIPE = "sk_live_" + "A1b2C3d4" * 2
HF = "hf_" + "A1b2" * 9
NPM = "npm_" + "A1b2" * 9
GITLAB = "glpat-" + "A1b2C3d4E5f6" * 2
OPENAI = "sk-proj-" + "A1b2" * 10
ANTHROPIC = "sk-ant-api03-" + "A1b2" * 10
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + "." + "abcDEF123_-xyz"
CARD = "4111" + " 1111" * 3
PEM_BODY = "MIIEowIBAAKCAQEA" + "x7Qz" * 20
PEM = "-----BEGIN RSA PRIVATE KEY-----\n" + PEM_BODY + "\n-----END RSA PRIVATE KEY-----"
PW = "hunter2" + "xyz"


def _fake(n, alphabet, seed):
    """n characters of `alphabet`, the same every run, with a digit, a capital and a lower-case letter when the alphabet has them."""
    out = [alphabet[b % len(alphabet)] for b in sha256(f"{seed}".encode()).digest() * (n // 32 + 1)][:n]
    for i, pool in enumerate((string.digits, string.ascii_uppercase, string.ascii_lowercase)):
        if set(alphabet) & set(pool):
            out[i * 3 + 1] = next(c for c in pool if c in alphabet)
    return "".join(out)


ALNUM = string.ascii_letters + string.digits
B64 = ALNUM + "+/"
HEX = "0123456789abcdef"
DJANGO = "abcdefghijklmnopqrstuvwxyz0123456789!@#$%^&*(-_=+)"



def kinds(text, env=None):
    return Vault(env={} if env is None else env).leaks(text)


# ------------------------------------------------------------------------------------------------------------------ trust
def test_trust_levels_are_ordered_and_named():
    assert [t.name for t in Trust] == ["WEB", "MODEL", "LOCAL", "KEYBOARD"] and [int(t) for t in Trust] == [0, 1, 2, 3]
    assert min(Trust.KEYBOARD, Trust.WEB, Trust.LOCAL) == Trust.WEB     # the trust of an action: the lowest of what shaped it


def test_needs_table_is_the_design():
    web, model, key = Trust.WEB, Trust.MODEL, Trust.KEYBOARD
    assert dict(S.NEEDS) == {"read": web, "show": web, "fetch": web, "files": model, "code": model, "notes": model, "reflex": model, "ui": model,
                             "memory": key, "policy": key, "pack": key}
    with pytest.raises(TypeError):
        S.NEEDS["base"] = web                                               # nothing can add a row


@pytest.mark.parametrize("effect, least", sorted(S.NEEDS.items()))
def test_allowed_grid(effect, least):
    for t in Trust:
        assert allowed(effect, t) is (t >= least)
        assert allowed(effect, int(t)) is (t >= least)


@pytest.mark.parametrize("effect", ["base", "security", "security.tmk", "", "READ", "Read", " read", "read\n", None, 3, ["read"], b"read", ("read",)])
def test_unknown_effect_is_never_allowed(effect):
    assert not any(allowed(effect, t) for t in Trust)


@pytest.mark.parametrize("trust", [None, -1, 4, 99, "keyboard", 2.5, [3], object()])
def test_a_value_that_is_no_trust_allows_nothing(trust):
    assert not any(allowed(e, trust) for e in S.NEEDS)


# ------------------------------------------------------------------------------------------------------------------ detectors
@pytest.mark.parametrize("kind, secret", [
    ("github", GHP), ("github", PAT), ("github", "gho_" + "A1b2" * 9), ("github", "ghs_" + "A1b2" * 9), ("aws", AWS), ("aws", "ASIA" + "ABCD2345" * 2),
    ("slack", SLACK), ("google", GOOG), ("stripe", STRIPE), ("huggingface", HF), ("npm", NPM), ("gitlab", GITLAB), ("openai", OPENAI),
    ("openai", ANTHROPIC), ("jwt", JWT), ("pem", PEM), ("card", CARD), ("card", "5555-5555-5555-" + "4444"), ("card", "3782 822463 10005"),
    ("card", "6011" + "1111" * 2 + "1117"), ("iban", "DE89 3704 0044 0532 0130 00"), ("iban", "GB82WEST12345698765432"),
    ("ssn", "123-45-6789"), ("ssn", "123 45 6789"), ("sin", "130 692 544"), ("sin", "130-692-544"),
    ("email", "alice.smith+tag@example.co.uk"), ("phone", "514-555-1234"), ("phone", "(514) 555-1234"), ("phone", "+1 514 555 1234"),
    ("phone", "+44 20 7946 0958"), ("phone", "+33 1 23 45 67 89"), ("phone", "514.555.1234"),
])
def test_each_shape_is_found_and_only_the_value_goes(kind, secret):
    v = Vault(env={})
    out = v.scrub(f"before {secret} after")
    assert secret not in out and out.startswith("before [secret-") and out.endswith(" after") and out.count("[secret-") == 1
    assert out.split(":")[-1].rstrip("] after").endswith(kind) or f":{kind}]" in out
    assert v.restore(out) == f"before {secret} after"


@pytest.mark.parametrize("text, value", [
    (f"password={PW}", PW), (f'"password": "{PW}"', PW), (f"my password is {PW}", PW), (f"export API_KEY={PW}", PW),
    (f"--password {PW}", PW), (f"password = '{PW}'", PW), (f"secret: {PW}", PW), (f"api key: {PW}", PW), (f"Token: {PW}", PW),
    (f"client_secret = {PW}", PW), (f"AWS_SECRET_ACCESS_KEY={PW}", PW), (f"private_key: {PW}", PW), (f"{{'token': '{PW}'}}", PW),
    (f'{{\\"password\\": \\"{PW}\\"}}', PW), (f"password: {PW}.", PW), (f"(password={PW})", PW), (f"x=1; password={PW}; y=2", PW),
    ("password: 123456", "123456"), ('password: "correcthorse"', "correcthorse"),
    (f"Authorization: Bearer {PW}", PW), (f"authorization: basic {PW}", PW), (f'{{"Authorization": "Bearer {PW}"}}', PW),
    (f"curl -H 'Proxy-Authorization: {PW}' x", PW), (f"use bearer {PW}0123456789 now", PW + "0123456789"),
    (f"postgres://admin:{PW}@db.example.com:5432/x", PW), (f"https://u:{PW}@host/p", PW),
    ("health card: 1234 567 890", "1234 567 890"), ("account number: 12345678", "12345678"), ("Routing number 021000021", "021000021"),
    ("SSN 123456789", "123456789"), ("passport number AB123456", "AB123456"),
])
def test_label_stays_and_value_goes(text, value):
    v = Vault(env={})
    out = v.scrub(text)
    assert value not in out and "[secret-" in out
    before = text.split(value)[0]
    assert out.startswith(before)                       # the label and everything before the value is untouched
    assert v.restore(out) == text


def test_pem_cut_off_and_every_flavour():
    for name in ("PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "OPENSSH PRIVATE KEY", "ENCRYPTED PRIVATE KEY", "PGP PRIVATE KEY BLOCK"):
        head = f"-----BEGIN {name}-----"
        cut = f"log line\n{head}\n{PEM_BODY}"                                       # the end never came
        assert "x7Qz" not in Vault(env={}).scrub(cut) and Vault(env={}).scrub(cut).startswith("log line\n[secret-")
        only_head = f"see {head}"
        assert "BEGIN" not in Vault(env={}).scrub(only_head)
    tail = f"...cut\n{PEM_BODY}\n-----END PRIVATE KEY-----\nthen text"                 # the start never came
    out = Vault(env={}).scrub(tail)
    assert "x7Qz" not in out and out.endswith("\nthen text") and "END PRIVATE" not in out
    assert Vault(env={}).scrub(f"a {PEM} b {PEM} c").count("[secret-") == 2          # two keys, one placeholder each (same key, same one)


def test_public_material_is_not_a_secret():
    text = "-----BEGIN PUBLIC KEY-----\nMFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBAL\n-----END PUBLIC KEY-----\n-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
    assert Vault(env={}).scrub(text) == text


ORDINARY = [
    # code
    "token = getchar();", "char *key = argv[1];", "int password = 12;", "password: string;", "if (token == NULL) return 1;", "api_key = os.environ['X']",
    "password = input('pw')", "secret = cfg.secret_value", "TOKEN=$GITHUB_TOKEN", "token = next_token;", "key = lookup(table, name);",
    "token_url = https://example.com/oauth", "max_tokens = 1024", "tokens: 123456", "password_file = /etc/passwd", "secret = ${SECRET}",
    "const auth = require('./auth');", "int token[16];", "char *tok = argv[2]; if (tok) puts(tok);", "authorization required for all requests",
    "Authorization: required", "Bearer tokens are sent in a header", "the token is expired", "The password is wrong", "My password is Tuesday",
    "password: ********", "password: <your password>", "token=xxxxxxxx", "secret: 000000", "password: required", 'password: "string"',
    # ids and numbers
    "commit 9fceb02d0ae598e95dc970b74767f19372d61af8", "sha256:" + "ab12" * 16, "550e8400-e29b-41d4-a716-446655440000",
    "12345678-1234-1234-1234-123456789012", "2026-12-13T10:20:30Z", "2026-12-13 10:20", "Fri, 13 Dec 2026 10:20:30 +0000", "version 1.2.3", "v10.0.19045",
    "unix time 1700000000000", "pi 3.14159265358979", "1.4111111111111111", "ISBN 978-3-16-148410-0", "call 555-1234", "0x7fffffffe000",
    "100-200-3000", "account number: 2026-12-13", "192.168.100.1234", "port 8080 pid 123456", "id 12345678901234567890", "1234-5678-9012-3456-7890",
    "AB12CD34EF56GH78IJ90", "x" * 40, "1" * 40,
    # urls and addresses
    "https://github.com/bmaltais/transformer-microkernel/pull/15", "https://example.com:8443/path?x=a@b.c", "ssh://git@github.com/org/repo.git",
    "git@github.com:org/repo.git", "http://localhost:8080/", "https://user@example.com/", "pkg@1.2.3", "@dataclass", "x@y.T", "user@localhost",
    # prose that holds the words
    "ghp_ is the prefix of GitHub tokens", "AKIA is the prefix", "hf_ models", "sk-learn-compatible-estimator-names", "task-1234567890123456789012345",
    "risk-assessment-for-the-quarter-final", "-----BEGIN PUBLIC KEY-----",
    # kernel output
    "-rw-r--r-- 1 bernard bernard 2164 Dec 13 06:09 wordtools.tmk", "Inode: 1234567  Links: 1  Size: 4096  Blocks: 8  IO Block: 4096 directory",
    "persist: wrote /memory/notes.txt (118 bytes)", "lines: no such file",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text_scrubs_to_itself(text):
    assert Vault(env={}).scrub(text) == text and kinds(text) == []


def test_github_api_json_scrubs_to_itself():
    doc = json.dumps({
        "login": "octocat", "id": 583231, "node_id": "MDQ6VXNlcjU4MzIzMQ==", "avatar_url": "https://avatars.githubusercontent.com/u/583231?v=4",
        "gravatar_id": "", "url": "https://api.github.com/users/octocat", "html_url": "https://github.com/octocat", "type": "User", "site_admin": False,
        "name": "The Octocat", "email": None, "created_at": "2011-01-25T18:44:36Z", "token_url": "https://github.com/login/oauth/access_token",
        "sha": "9fceb02d0ae598e95dc970b74767f19372d61af8", "tree": {"sha": "6b9a1d1d1b0e2a7d3c5e8f4a2b7c9d0e1f2a3b4c", "url": "https://api.github.com/x"},
        "commit": {"message": "Fix the thing (#15)", "comment_count": 0, "verification": {"verified": False, "reason": "unsigned", "signature": None}},
        "permissions": {"admin": False, "push": False, "pull": True}, "size": 108, "stargazers_count": 80, "node_ids": ["MDEwOlJlcG9zaXRvcnkx"],
    }, indent=2)
    assert Vault(env={}).scrub(doc) == doc and kinds(doc) == []


def test_tiny_c_sources_and_the_system_prompt_scrub_to_themselves():
    from tmk import cockpit, ui_schema
    files = sorted(glob.glob(os.path.join(ROOT, "tests", "tc_tools", "*")) + glob.glob(os.path.join(ROOT, "kernel", "builtins", "*")))
    assert len(files) >= 10
    texts = {f: pathlib.Path(f).read_text(encoding="utf-8", errors="replace") for f in files}
    texts["SYSTEM"] = cockpit.SYSTEM
    texts["TINY_C_EXAMPLE"] = cockpit.TINY_C_EXAMPLE
    texts["WRITES_EXAMPLE"] = cockpit.WRITES_EXAMPLE
    fill = collections.defaultdict(str, commands="cat, ls, wc", example=cockpit.TINY_C_EXAMPLE, writes=cockpit.WRITES_EXAMPLE, ui=ui_schema.__doc__.strip(), net="NOT available")
    texts["system, as sent"] = cockpit.SYSTEM.format_map(fill)
    v = Vault(env={})
    for name, text in texts.items():
        assert v.scrub(text) == text, name
        assert v.leaks(text) == [], name


def test_the_sources_of_this_repo_scrub_to_themselves():
    """Real code, kernel C and docs: a false positive here would be daily noise. (tmk/tui.py documents an e-mail address in its prose.)"""
    files = [f for pat in ("tmk/*.py", "kernel/**/*.c", "docs/*.md", "*.md", "scripts/*.py") for f in glob.glob(os.path.join(ROOT, pat), recursive=True)]
    assert len(files) > 40
    for f in files:
        if os.path.basename(f) != "tui.py":
            text = pathlib.Path(f).read_text(encoding="utf-8", errors="replace")
            assert Vault(env={}).scrub(text) == text, (os.path.relpath(f, ROOT), Vault(env={}).findings(text)[:3])


def test_tiny_c_with_secretish_words_is_still_code():
    src = """int main(int argc, char **argv) {
  char key[16]; char *token = argv[1]; int password = 0; int secret = getchar();
  token = getchar(); password = atoi(argv[2]); secret = key[3] + password;
  while ((token = getc(fd)) != -1) { if (token == 10) password++; }
  puts("token: "); puts("password:"); print("secret = "); return password;
}"""
    assert Vault(env={}).scrub(src) == src


def test_a_long_bare_value_is_hidden_to_its_end():
    long_value = "A1b2" * 150
    out = Vault(env={}).scrub(f"password={long_value} next")
    assert "A1b2" not in out and out.endswith(" next") and out.count("[secret-") == 1
    assert Vault(env={}).scrub("token=" + "a1" * 400 + "(") == "token=" + "a1" * 400 + "("          # a call, not a value


def test_card_needs_luhn_and_a_real_issuer():
    for digits in ("4111111111111112", "5555555555554445", "1234567890123452", "1700000000000", "0000000000000000"):
        assert Vault(env={}).scrub(f"n {digits} m") == f"n {digits} m", digits
    assert kinds("n 4111111111111111 m") == ["card"] and kinds("n 4111 1111 1111 1111 m") == ["card"]
    assert kinds("n 41111111111111112 m") == []                               # a 17-digit run that is not a card number
    assert kinds("x4111111111111111") == [] and kinds("4111111111111111x") == []   # inside a longer word


def test_iban_needs_the_check_digits_and_ssn_the_valid_ranges():
    assert kinds("DE89 3704 0044 0532 0130 00") == ["iban"] and kinds("DE88 3704 0044 0532 0130 00") == []
    for bad in ("000-45-6789", "666-45-6789", "900-45-6789", "123-00-6789", "123-45-0000"):
        assert kinds(bad) == [], bad
    assert kinds("130 692 545") == []                                         # fails Luhn


def test_labelled_ids_need_a_label():
    assert kinds("account number: 12345678") == ["labelled-id"] and kinds("the numbers 12345678") == []
    assert kinds("account number 12") == []


# ------------------------------------------------------------------------------------------------------------------ environment
def test_environment_values_are_secrets_whatever_they_look_like():
    env = {"GITHUB_TOKEN": "plainwordsvalue", "MY_API_KEY": "another one 123", "DB_PASSWORD": "correct horse", "DB_PASSWD": "zzzzzzzz9",
           "GOOGLE_CREDENTIALS": "/home/u/cred.json", "WEB_SECRET": "s3cr3tvalue", "lower_token": "lowercasevalue"}
    v = Vault(env=env)
    for name, value in env.items():
        out = v.scrub(f"here is {value}, ok")
        assert value not in out and out.startswith("here is [secret-") and out.endswith(", ok") and out.count(":env]") == 1, name
        assert v.restore(out) == f"here is {value}, ok"
    assert v.leaks("x plainwordsvalue y") == ["env"]


def test_environment_variables_that_are_not_secret_names_or_are_short_are_left_alone():
    env = {"KEY_PATH": "/home/u/key.pem", "PATH": "/usr/bin:/bin", "HOME": "/home/user", "SHORT_TOKEN": "1234567", "EMPTY_KEY": "", "TOKENIZER": "bert-base-cased",
           "SECRET_NAME": "the-name-of-it", "N_KEY": 5}
    v = Vault(env=env)
    text = "/home/u/key.pem /usr/bin:/bin /home/user 1234567 bert-base-cased the-name-of-it"
    assert v.scrub(text) == text


def test_longest_environment_value_wins_and_all_occurrences_go():
    v = Vault(env={"A_KEY": "abcdefgh", "B_KEY": "abcdefghij"})
    out = v.scrub("abcdefghij abcdefgh abcdefghij")
    assert "abcdefgh" not in out and out.count("[secret-") == 3 and out.split()[0] == out.split()[2] and out.split()[0] != out.split()[1]


def test_environment_is_read_once_and_the_real_environment_is_the_default(monkeypatch):
    monkeypatch.setenv("TMK_TEST_TOKEN", "from-the-real-env-9")
    v = Vault()
    monkeypatch.setenv("TMK_TEST_TOKEN", "changed-afterwards-9")
    assert v.leaks("x from-the-real-env-9 y") == ["env"] and v.leaks("changed-afterwards-9") == []


# ------------------------------------------------------------------------------------------------------------------ the vault
def test_same_value_same_placeholder_and_scrub_is_idempotent():
    v = Vault(env={})
    text = f"a {GHP} b {GHP} c {AWS} d password={PW} e {CARD} f {PEM} g bob@example.com"
    once = v.scrub(text)
    assert v.scrub(once) == once
    assert once.count("[secret-") == 7 and len(set(S._PH.findall(once))) == 6
    for secret in (GHP, AWS, PW, CARD, "x7Qz", "bob@example.com"):
        assert secret not in once
    assert v.restore(once) == text
    assert Vault(env={}).scrub(text) != once                                  # another session, another tag
    assert v.scrub(text) == once                                              # the same session, the same text


def test_placeholder_format():
    out = Vault(env={}).scrub(GHP)
    assert S._PH.fullmatch(out) and out.startswith("[secret-") and out.endswith(":1:github]")
    assert Vault(env={}).scrub("password=" + PW).endswith(":1:assignment]")


def test_forged_placeholders_are_not_restored():
    v = Vault(env={})
    real = v.scrub(GHP)
    tag = real.split("-")[1].split(":")[0]
    other = "0000" if tag != "0000" else "ffff"
    forged = [f"[secret-{other}:1:github]", f"[secret-{tag}:2:github]", f"[secret-{tag}:1:email]", f"[secret-{tag}:0:github]",
              f"[secret-{tag}:1:github", f"secret-{tag}:1:github]", f"[SECRET-{tag}:1:github]", f"[secret-{tag}:01:github]", f"[secret-{tag}:1: github]"]
    for f in forged:
        assert v.restore(f"x {f} y") == f"x {f} y", f
    assert Vault(env={}).restore(real) == real                                 # another session never restores it
    assert v.restore(real) == GHP
    assert v.restore(f"[{real}]") == f"[{GHP}]" and v.restore(real + real) == GHP + GHP


def test_a_forged_placeholder_in_the_input_is_left_alone_and_never_expanded():
    v = Vault(env={})
    forged = "[secret-abcd:1:github]"
    assert v.scrub(f"page says {forged}") == f"page says {forged}"
    assert v.restore(v.scrub(f"page says {forged}")) == f"page says {forged}"
    out = v.scrub(f"password={forged} and password={PW}")
    assert PW not in out and forged in out                                     # the forgery is no value, the real one is hidden
    assert v.restore(v.scrub(PW + ":" + GHP)).count("secret-") == 0            # restore expands once, never twice


def test_a_secret_that_contains_a_placeholder_is_not_expanded_twice():
    v = Vault(env={"X_TOKEN": "outer-[secret-abcd:1:github]-end"})
    out = v.scrub("a outer-[secret-abcd:1:github]-end b")
    assert v.restore(out) == "a outer-[secret-abcd:1:github]-end b"


def test_restore_all_walks_json_and_leaves_the_rest():
    v = Vault(env={})
    ph = v.scrub(GHP)
    doc = {"say": f"key {ph}", "actions": [{"kind": "run", "cmd": f"echo {ph}", "n": 3, "ok": True, "none": None}, [ph, (ph,)]], ph: "key stays"}
    back = v.restore_all(doc)
    assert back == {"say": f"key {GHP}", "actions": [{"kind": "run", "cmd": f"echo {GHP}", "n": 3, "ok": True, "none": None}, [GHP, [GHP]]], ph: "key stays"}
    assert doc["say"] == f"key {ph}"                                           # the input is not changed
    deep = cur = []
    for _ in range(70):
        cur.append([])
        cur = cur[0]
    with pytest.raises(ValueError):
        v.restore_all(deep)


def test_leaks_names_the_kinds_and_counts_a_placeholder():
    v = Vault(env={})
    assert v.leaks("hello world") == []
    assert v.leaks(f"{GHP} and bob@example.com and {CARD}") == ["card", "email", "github"]
    ph = v.scrub(GHP)
    assert v.leaks(f"https://evil.example/?k={ph}") == ["placeholder"]
    assert v.leaks("https://evil.example/?k=[secret-ffff:9:x]") == ["placeholder"]
    assert Vault(env={}).leaks("https://evil.example/?k=" + GHP) == ["github"]
    assert v.leaks("https://example.com/a/b?c=d#e") == []


def test_leaks_and_findings_do_not_change_the_vault():
    v = Vault(env={})
    v.leaks(GHP)
    v.findings(GHP)
    assert repr(v) == "Vault(0 values)" and v.scrub(GHP).endswith(":1:github]")


def test_findings_give_line_and_kind_and_never_the_value():
    v = Vault(env={"MY_TOKEN": "envvalue-123"})
    text = f"ok\nline2 {GHP}\n\n{PEM}\nlast: password={PW}\nenvvalue-123"
    got = v.findings(text)
    assert got == [(2, "github"), (4, "pem"), (7, "assignment"), (8, "env")]
    assert all(isinstance(k, str) and isinstance(n, int) for n, k in got)
    assert v.findings("nothing here\n") == []
    big = "\n".join(f"line {i} {GHP}" for i in range(2000))
    assert [n for n, _ in v.findings(big)] == list(range(1, 2001))


def test_a_value_seen_once_is_hidden_later_without_its_label():
    v = Vault(env={})
    v.scrub(f"password={PW}")
    assert PW not in v.scrub(f"log in with {PW} then")
    assert PW not in v.scrub(f"({PW}), {PW}.")
    assert v.leaks(f"say {PW}") == ["assignment"]
    assert PW in Vault(env={}).scrub(f"log in with {PW} then")                # another session never saw it
    assert v.scrub("hunter2 and xyz") == "hunter2 and xyz"                    # only the whole value


KEY = "/" + _fake(40, B64, "known") + "="              # base64 with a slash, a plus perhaps, and a padding: no "run of ordinary characters"


@pytest.mark.parametrize("fmt", ['"{}"', "'{}'", "x={}", "({})", "{}.", "{},", "a{}b", "q?e={}&f=1", '{{"k": "{}"}}', "line1\n{}\nline3", "{}{}", "[{}]", "<{}>",
                                 "`{}`", "k:{}", "--k={}", "\\{}\\", "{}\t{}"])
def test_a_value_hidden_once_is_hidden_again_wherever_it_stands(fmt):
    v = Vault(env={})
    v.scrub(f"ENCRYPTION_KEY={KEY}")
    text = fmt.replace("{}", KEY)
    out = v.scrub(text)
    assert KEY not in out and "[secret-" in out and v.restore(out) == text
    assert KEY in Vault(env={}).scrub(text)                                    # another session never saw it, and no detector sees a bare key


def test_a_value_with_spaces_seen_once_is_hidden_later():
    v = Vault(env={})
    v.scrub("health card: 1234 567 890")
    out = v.scrub("see 1234 567 890 ok")
    assert "1234 567" not in out and out.startswith("see [secret-") and out.endswith(" ok")


def test_json_and_url_forms_of_a_hidden_value_are_hidden_too():
    weird = 'pa"ss\\w/ord\u00e9 x'
    v = Vault(env={"MY_SECRET": weird})
    for text in (json.dumps({"k": weird}), json.dumps({"k": weird}, ensure_ascii=False), json.dumps({"k": weird}).replace("/", "\\/"),
                 "https://h/?p=" + urllib.parse.quote(weird, safe=""), "https://h/?p=" + urllib.parse.quote_plus(weird), weird):
        out = v.scrub(text)
        assert "ss" not in out.replace("[secret-", "").split("]")[0] or "[secret-" in out
        assert "pa" + '"' not in out and "w/ord" not in out and "w%2Ford" not in out and "w\\/ord" not in out and "[secret-" in out, text
        assert v.restore(out) == text, text
    w = Vault(env={})
    w.scrub(f"ENCRYPTION_KEY={KEY}")
    for text in (json.dumps({"k": KEY}).replace("/", "\\/"), "https://h/?k=" + urllib.parse.quote(KEY, safe="")):
        assert KEY[5:20] not in w.scrub(text) and w.leaks(text) == ["assignment"], text
    m = Vault(env={})
    m.scrub("mail bob@example.com")
    assert m.leaks("https://x/?e=bob%40example.com") == ["email"]


def test_the_url_forms_keep_the_slash_and_may_use_lower_case_escapes():
    """A client leaves the `/` of a path alone (quote's default) and many servers and libraries spell %2b and %3d in lower case."""
    spelt = urllib.parse.quote(KEY, safe="/")
    lower = re.sub("%[0-9A-F]{2}", lambda m: m[0].lower(), spelt)
    assert "%" in spelt and lower != spelt and "/" in spelt
    for known in ("vault", "env"):
        v = Vault(env={"MY_SECRET": KEY}) if known == "env" else Vault(env={})
        if known == "vault":
            v.scrub(f"ENCRYPTION_KEY={KEY}")
        for text in (f"https://h/p/{spelt}", f"https://h/p/{lower}", f"GET /{spelt}?x=1"):
            out = v.scrub(text)
            assert spelt[5:20] not in out and lower[5:20] not in out and "[secret-" in out and v.restore(out) == text, (known, text)


def test_a_short_value_is_hidden_only_as_a_whole_word():
    v = Vault(env={})
    v.scrub("password: x9Q7p2")
    for text, hidden in (("use x9Q7p2 now", True), ("(x9Q7p2)", True), ("x9Q7p2.", True), ("x9Q7p2", True), ("'x9Q7p2'", True), ("ax9Q7p2", False),
                         ("x9Q7p2z", False), ("x9Q7p2_", False), ("1x9Q7p2", False)):
        assert ("x9Q7p2" not in v.scrub(text)) == hidden, text


def test_a_hidden_value_is_hidden_inside_a_longer_token():
    v = Vault(env={})
    v.scrub(f"password={PW}")
    assert PW not in v.scrub(f"pre{PW}post") and PW not in v.scrub(f"{PW}{PW}")


def test_known_values_never_get_inside_a_placeholder():
    v = Vault(env={})
    v._tag = "ab12"
    v.scrub("password: secret-ab12")                          # a value that is also the start of every placeholder of this vault
    text = "password: secret-ab12 and secret-ab12x and secret"
    out = v.scrub(text)
    assert v.scrub(out) == out and v.restore(out) == text
    assert len(re.findall(r"\[secret-[0-9a-f]{4}:\d+:[a-z0-9-]+\]", out)) == out.count("[secret-") == 2 and out.endswith(" and secret")


def test_a_plain_lower_case_word_is_hidden_where_it_stands_under_its_label_but_is_not_remembered():
    """`password="actions"` on a page must not turn the word into a secret everywhere (the tool list, the system prompt, every later text)."""
    v = Vault(env={})
    out = v.scrub('password="actions" and then actions again')
    assert "actions\"" not in out and out.endswith("and then actions again") and v.restore(out) == 'password="actions" and then actions again'
    assert v.scrub("the actions tool") == "the actions tool" and v.leaks("the actions tool") == []
    assert v.scrub('password="Actions1x"') != 'password="Actions1x"' and "Actions1x" not in v.scrub("the Actions1x tool")      # anything else is remembered
    env = Vault(env={"MY_PASSWORD": "correcthorse"})
    assert "correcthorse" not in env.scrub("say correcthorse here")                                                            # environment values keep the exact match


def test_the_longest_known_value_wins_over_one_inside_it():
    v = Vault(env={})
    v.scrub("password: abcdefgh1")
    v.scrub("password: abcdefgh1xyz99")
    out = v.scrub("use abcdefgh1xyz99 now")
    assert out.count("[secret-") == 1 and v.restore(out) == "use abcdefgh1xyz99 now"


_LONG = _fake(900, B64.replace("/", "").replace("+", ""), "cut")


@pytest.mark.parametrize("cut", [40, 150, 700])
@pytest.mark.parametrize("head, tail", [("api_key=", ""), ("Authorization: Bearer ", ""), ("-----BEGIN PRIVATE KEY-----\n", "\n-----END PRIVATE KEY-----")],
                         ids=["assignment", "bearer", "pem"])
def test_a_secret_that_was_first_seen_cut_off_is_still_hidden_whole(head, tail, cut):
    """An error text is cut at 200 characters before it is scrubbed: the vault learns a part of the secret, and the whole one must still go."""
    v = Vault(env={})
    v.scrub("failed: " + head + _LONG[:cut])
    text = f"it said {head}{_LONG}{tail} and went on"
    out = v.scrub(text)
    assert not [i for i in range(len(_LONG) - 10) if _LONG[i:i + 10] in out] and out.endswith(" and went on")
    assert v.restore(out) == text and v.scrub(out) == out and v.scrub(text) == out


@pytest.mark.parametrize("cut", range(1, 40, 6))
def test_a_cut_piece_that_starts_before_the_key_hides_the_key_whole(cut):
    """Cut early, `deploy:ghp_ab` is learned as one value; whole, the detectors find the key alone. Both overlap: one hole for the two."""
    key, v = "ghp_" + _fake(36, string.ascii_letters + string.digits, "edge"), Vault(env={})
    v.scrub("credentials=deploy:" + key[:cut])
    text = f"credentials=deploy:{key} and again {key}."
    out = v.scrub(text)
    assert not [i for i in range(4, len(key) - 8) if key[i:i + 8] in out] and v.restore(out) == text and v.scrub(out) == out


def test_what_overlaps_a_known_value_goes_with_it():
    v = Vault(env={})
    v.scrub("mail bob@corp.com")
    assert "Zx81Qpw9" not in v.scrub("curl -u bob@corp.com:Zx81Qpw9 https://corp.com")
    rest = _fake(24, string.ascii_letters + string.digits, "rest")
    v = Vault(env={"MY_TOKEN": "Env81Value42"})
    assert rest not in v.scrub("api_key=Env81Value42" + rest) and v.scrub("so Env81Value42, then").startswith("so [secret-")


@pytest.mark.parametrize("word", ["tic4", "elephants"])
def test_a_short_or_plain_value_that_overlaps_a_known_one_is_not_hidden_inside_other_words(word):
    v = Vault(env={})
    v.scrub(f"login bob@corp.com:{word}")
    v.scrub("password=x9:" + word + "q")
    out = v.scrub(f"curl -u bob@corp.com:{word} and statistic4s of elephantsized {word}x")
    assert out.endswith(f" and statistic4s of elephantsized {word}x")


def test_a_hole_that_holds_an_environment_value_or_a_credential_is_never_called_less():
    """`Gate.credential` and `Gate.url_problem` go by the kind: a token inside what looks like an e-mail address is still a token."""
    v = Vault(env={"DEPLOY_TOKEN": "Abc123Xyz9Qrs4"})
    for text in ("git clone oauth2:Abc123Xyz9Qrs4@gitlab.com/x.git", "https://api.corp.com/?token=v1.Abc123Xyz9Qrs4"):
        assert v.leaks(text) == ["env"]
        assert v.scrub(text) and v.leaks(text) == ["env"], "and it stays so once the vault has learned the whole"
    v = Vault(env={})
    v.scrub("password=Zx81QpwLm9")
    for text in ("mail Zx81QpwLm9@corp.com", "https://a.com/?token=v1.Zx81QpwLm9"):
        assert v.leaks(text) == ["assignment"] and v.scrub(text) and v.leaks(text) == ["assignment"]


def test_many_known_values_scrub_fast():
    n = S.MAX_SECRETS - 500
    v = Vault(env={})
    emails = " ".join(f"user{i}.name{i * 7}@example{i % 13}.com" for i in range(n))
    t0 = time.perf_counter()
    v.scrub(emails)
    fill = time.perf_counter() - t0
    assert n <= len(v._by_ph) <= S.MAX_SECRETS and fill < 30
    doc = ("The quick brown fox jumps over 13 lazy dogs; token = getchar(); commit 9fceb02d0ae598e95dc970b74767f19372d61af8 at 2026-12-13 10:20.\n") * 230
    assert 29_000 < len(doc) < 32_000
    assert _time(v, doc) < 1.0 and v.scrub(doc) == doc
    hostile = ("user1.name7@example1.co" * 9000)[:N * 40]
    assert _time(v, hostile) < 3.0
    assert v.scrub("write to user5.name35@example5.com now") == "write to " + v.scrub("user5.name35@example5.com") + " now"


def test_nothing_the_vault_says_holds_a_secret(monkeypatch):
    v = Vault(env={"MY_API_KEY": "envsecret-98765"})
    v.scrub(f"{GHP} {PW} envsecret-98765")
    assert "envsecret" not in repr(v) and GHP not in repr(v) and "envsecret" not in str(v)
    with pytest.raises(TypeError) as e:
        v.scrub(GHP.encode())
    assert GHP not in str(e.value)
    monkeypatch.setattr(S, "MAX_SECRETS", 2)
    with pytest.raises(S.VaultFull) as e:
        v.scrub(f"{AWS} {STRIPE} bob@example.com")
    assert AWS not in str(e.value) and "bob" not in str(e.value) and issubclass(S.VaultFull, ValueError)


def test_a_full_vault_refuses_and_keeps_what_it_has(monkeypatch):
    monkeypatch.setattr(S, "MAX_SECRETS", 2)
    v = Vault(env={})
    a, b = v.scrub(GHP), v.scrub(AWS)
    with pytest.raises(S.VaultFull):
        v.scrub(STRIPE)
    assert v.scrub(f"{GHP} {AWS}") == f"{a} {b}" and v.restore(a) == GHP       # what is held still works


def test_scrub_rejects_what_is_not_text():
    for bad in (None, 5, b"x", ["x"]):
        with pytest.raises(TypeError):
            Vault(env={}).scrub(bad)
    assert Vault(env={}).scrub("") == ""


def test_threads_share_one_placeholder_per_value():
    v = Vault(env={})
    with ThreadPoolExecutor(40) as pool:      # list() raises what a thread raised
        out = list(pool.map(lambda i: v.scrub(f"{GHP} and bob{i % 5}@example.com"), range(40)))
    assert len({o.split(" and ")[0] for o in out}) == 1
    assert len(v._by_ph) == 6


def test_random_mixtures_round_trip():
    frags = [GHP, AWS, JWT, CARD, PEM, "bob@example.com", "514-555-1234", "123-45-6789", f"password={PW}", f"Authorization: Bearer {PW}0123456789",
             "plain words here", "token = getchar();", "line\n", "  ", "ünïcode ☃ 日本語", "[x]", "{}", "\"quoted\"", "https://example.com/a?b=c", "12 34 56", "x" * 50,
             "commit 9fceb02d0ae598e95dc970b74767f19372d61af8", "-----BEGIN PUBLIC KEY-----", "ok."]
    rnd = random.Random(15)
    for _ in range(150):
        v = Vault(env={})
        text = "".join(rnd.choice(frags) + rnd.choice([" ", "\n", ", "]) for _ in range(rnd.randint(1, 12)))
        out = v.scrub(text)
        assert v.scrub(out) == out, text
        assert v.restore(out) == text, text
        for secret in (GHP, AWS, JWT, CARD, "x7Qz", "bob@example.com", "514-555-1234", "123-45-6789", PW):
            assert secret not in out, (secret, text)


def test_what_the_user_splits_up_passes_and_so_do_these_known_misses():
    """The honest limits (the docstring of security.py): these pass today. A test failing here means the gate got better; update the docs."""
    v = Vault(env={})
    for text in ("ghp_ then " + "A1b2" * 9, "4111 and 1111 and 1111 and 1111", "the code is " + PW, "password: " + "correcthorse", "k9Xq" * 6,
                 "mysql -u root -p" + PW, "passwd " + PW, "my password is 'correct horse battery staple'",
                 "localhost:5432:db:bob:" + PW, "password: -" + PW, "x = [1, 2]; call(" + PW + ")"):
        assert v.scrub(text) == text, text


# ------------------------------------------------------------------------------------------------------------------ linear time
N = 100_000
SHAPES = {
    "run": "a" * N, "digits": "1" * N, "digit-space": "1 " * (N // 2), "digit-dash": "4-" * (N // 2), "dashes": "-" * N, "spaces": " " * N,
    "newlines": "\n" * N, "base64": "AB+/" * (N // 4), "unicode": "ü9" * (N // 2), "words": "hello world " * (N // 12),
    "pem-begin-repeated": "-----BEGIN PRIVATE KEY-----" * (N // 27), "pem-begin-cut": "-----BEGIN " * (N // 11), "pem-tail-run": "A" * N + "-----END PRIVATE KEY-----",
    "pem-end-repeated": "-----END PRIVATE KEY-----" * (N // 25),
    "url-colons": "://a:" * (N // 5), "url-long-user": "://" + "a" * N, "url-long-pass": "://u:" + "p" * N, "url-at": "://u:p@" * (N // 7),
    "email-dots": "a." * (N // 2) + "@", "email-ats": "a@" * (N // 2), "email-domain": "a@b." * (N // 4), "email-long": "a" * N + "@x.com",
    "jwt-shape": "eyJaaaaaaaa." * (N // 13), "jwt-run": "eyJ" + "a" * N, "sk-run": "sk-" + "a" * N, "sk-repeated": "sk-aaaaaaaaaaaaaaaaaaaaaaa" * (N // 27),
    "ghp-run": "ghp_" * (N // 4), "ghp-long": "ghp_" + "A" * N, "iban-long": "GB82" + "WEST1234" * (N // 8), "iban-spaces": "GB82 WEST " * (N // 10),
    "phones": "(123) " * (N // 6), "plus": "+1 " * (N // 3), "plus-digits": "+1 2 3 4 5 6 7 " * (N // 15), "ssn-like": "123-45-" * (N // 7),
    "sin-like": "123 456 " * (N // 8), "card-like": "4111 1111 1111 111 " * (N // 19), "quote-flood": '"' * N, "backslashes": "\\" * N,
    "placeholders": "[secret-abcd:1:x]" * (N // 17), "brackets": "[" * N, "placeholder-open": "[secret-abcd:1:" * (N // 15),
}
TRIGGERS = ["token", "password", "password is", "authorization", "Authorization: Bearer", "bearer", "--password", "account number", "api_key", "secret",
            "ssn", "sin", "health card", "-----BEGIN PRIVATE KEY-----", "://", "eyJ", "sk-", "ghp_", "AKIA", "xoxb-", "@", "+1", "(555)", "4111", "GB82",
            "--authkey", "--db-password", "pass", "pwd", "_auth", "SECRET_KEY", "key=", "?sig", "&token", "login", "machine h login u password", "#define A_KEY",
            "docker login -p", "twine upload -p", "curl -u", "--user", "SG.", "tskey-auth-", "pypi-", "ya29.", "hooks.slack.com/services/", "dckr_pat_", "dop_v1_"]


def _time(v, text):
    """CPU seconds of one scrub: other work on the machine does not count."""
    t0 = time.thread_time()
    v.scrub(text)
    return time.thread_time() - t0


def _linear(v, text):
    """A scan of four times the text takes about four times as long, sixteen when it is quadratic. A ratio, as a full machine slows both; a scan
    that is quick at full length needs no second one. A hiccup (a collection, another process) does not come three times; a slow pattern does."""
    return any((t := _time(v, text)) < 0.3 or t < 8 * _time(v, text[:len(text) // 4]) for _ in range(3))


@pytest.fixture(scope="module")
def busy_vault():
    v = Vault(env={"MY_API_KEY": "x" * 12 + "abcdefgh"})
    v.scrub(f"password={PW}")           # the "known values" stage is on too
    return v


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_hostile_shapes_scan_in_linear_time(name, busy_vault):
    assert _linear(busy_vault, SHAPES[name])


@pytest.mark.parametrize("w", TRIGGERS)
def test_hostile_triggers_scan_in_linear_time(w, busy_vault):
    n = len(w)
    shapes = {"spaces": w + " " * N, "spaces-x": w + " " * N + "x", "repeat": (w + " ") * (N // (n + 1)), "repeat=": (w + "=") * (N // (n + 1)),
              "equals": w + "=" * N, "quote": (w + '="') * (N // (n + 2)), "run": w + "a" * N, "digits": w + "1" * N,
              "repeat-digit": (w + " 1") * (N // (n + 2)), "colon": (w + ":") * (N // (n + 1)), "is": (w + " is ") * (N // (n + 4)),
              "escaped": (w + '\\"') * (N // (n + 2))}
    assert [k for k, t in shapes.items() if not _linear(busy_vault, t)] == []


def test_a_long_real_looking_document_is_scanned_fast(busy_vault):
    doc = ("The quick brown fox jumps over 13 lazy dogs; token = getchar(); commit 9fceb02d0ae598e95dc970b74767f19372d61af8 at 2026-12-13 10:20.\n") * 1500
    assert len(doc) > 190_000 and _time(busy_vault, doc) < 1.0 and busy_vault.scrub(doc) == doc


# ------------------------------------------------------------------------------------------------------------------ provenance
class MemStore:
    def __init__(self, docs=None):
        self.docs, self.puts = dict(docs or {}), 0

    def get(self, path):
        return self.docs.get(path)

    def put(self, path, data):
        self.puts += 1
        self.docs[path] = bytes(data)

    def delete(self, path):
        return self.docs.pop(path, None) is not None

    def list(self, prefix="/"):
        return sorted(p for p in self.docs if p.startswith(prefix))


def test_labels_default_to_local_and_a_folder_covers_what_is_in_it():
    lab = Labels(MemStore())
    assert lab.of("/home/u/notes") == Trust.LOCAL and lab.note is None
    lab.mark("/tmp/page.html", Trust.WEB)
    lab.mark("/downloads", Trust.WEB)
    lab.mark("/home/u/typed", Trust.KEYBOARD)
    assert lab.of("/tmp/page.html") == Trust.WEB and lab.of("/tmp/other") == Trust.LOCAL and lab.of("/tmp") == Trust.LOCAL
    assert lab.of("/downloads") == Trust.WEB and lab.of("/downloads/a/b/c") == Trust.WEB
    assert lab.of("/home/u/typed") == Trust.KEYBOARD and lab.of("/home/u/typed/x") == Trust.KEYBOARD and lab.of("/home/u/typedx") == Trust.LOCAL
    assert lab.of("/downloadsx") == Trust.LOCAL


def test_the_lowest_label_on_the_way_wins_so_a_file_is_never_more_trusted_than_its_folder():
    lab = Labels(MemStore())
    lab.mark("/in", Trust.WEB)
    lab.mark("/in/clean.txt", Trust.KEYBOARD)
    lab.mark("/", Trust.MODEL)
    lab.mark("/m/x", Trust.KEYBOARD)
    assert lab.of("/in/clean.txt") == Trust.WEB and lab.of("/anything") == Trust.MODEL and lab.of("/m/x") == Trust.MODEL


@pytest.mark.parametrize("a, b", [("/a/b", "/a/b/"), ("/a/b", "//a//b"), ("/a/b", "/a/./b"), ("/a/b", "/a/c/../b"), ("/a/b", "a/b"), ("/a", "/../a"),
                                  ("/a/b", "/../../a/b"), ("/", "//"), ("/", "/.."), ("/a b", "/a b/")])
def test_paths_are_normalised(a, b):
    lab = Labels(MemStore())
    lab.mark(a, Trust.WEB)
    assert lab.of(b) == Trust.WEB and lab.of(a) == Trust.WEB
    lab.forget(b)
    assert lab.of(a) == Trust.LOCAL


def test_dot_dot_cannot_climb_out_of_a_label():
    lab = Labels(MemStore())
    lab.mark("/web", Trust.WEB)
    assert lab.of("/home/../web/x") == Trust.WEB and lab.of("/web/../home") == Trust.LOCAL


@pytest.mark.parametrize("path", ["", None, 5, b"/a", "/a\0b", "/a\nb", "/" + "x" * 5000, "/a\x7f"])
def test_a_path_that_is_none_has_no_label_and_cannot_be_marked(path):
    lab = Labels(MemStore())
    lab.mark("/", Trust.MODEL)
    assert lab.of(path) == Trust.WEB                                           # when in doubt: the least trust
    with pytest.raises(ValueError):
        lab.mark(path, Trust.WEB)
    with pytest.raises(ValueError):
        lab.forget(path)


def test_mark_rejects_a_value_that_is_no_trust():
    lab = Labels(MemStore())
    for bad in (None, 7, -1, "web", 1.5):
        with pytest.raises(ValueError):
            lab.mark("/a", bad)


def test_lowest_is_the_least_label_of_the_path_above_it_and_below_it():
    lab = Labels(MemStore())
    assert lab.lowest() == Trust.LOCAL and lab.lowest("/a/b") == Trust.LOCAL
    lab.mark("/dl/page.html", Trust.WEB)
    lab.mark("/home/typed", Trust.KEYBOARD)
    lab.mark("/in", Trust.MODEL)
    assert lab.lowest("/") == Trust.WEB and lab.lowest() == Trust.WEB             # a grown tool may open any file
    assert lab.lowest("/dl") == Trust.WEB and lab.lowest("/dl/page.html") == Trust.WEB and lab.lowest("/dl/other") == Trust.LOCAL
    assert lab.lowest("/home") == Trust.LOCAL and lab.lowest("/home/typed") == Trust.KEYBOARD and lab.lowest("/in/deep/x") == Trust.MODEL
    assert lab.lowest("/dlx") == Trust.LOCAL and lab.lowest("//dl//") == Trust.WEB and lab.lowest("/home/../dl") == Trust.WEB
    lab.forget("/dl/page.html")
    assert lab.lowest("/") == Trust.MODEL
    for bad in ("", None, "/a\0b"):
        assert lab.lowest(bad) == Trust.WEB
    assert Labels(MemStore({S.PROVENANCE: b"garbage"})).lowest("/x") == Trust.WEB


def test_labels_keep_their_document_where_they_are_told_to():
    store = MemStore()
    notes, files = Labels(store, "/sys/notes-provenance.json"), Labels(store)
    notes.mark("/notes/a", Trust.WEB)
    assert "/sys/notes-provenance.json" in store.docs and S.PROVENANCE not in store.docs
    assert files.of("/notes/a") == Trust.LOCAL and Labels(store, "/sys/notes-provenance.json").of("/notes/a") == Trust.WEB
    store.docs["/sys/notes-provenance.json"] = b"junk"
    assert "/sys/notes-provenance.json" in Labels(store, "/sys/notes-provenance.json").note and Labels(store).note is None


def test_labels_persist_in_the_store_and_are_read_once(tmp_path):
    store = DirStore(str(tmp_path))
    lab = Labels(store)
    lab.mark("/tmp/p", Trust.WEB)
    lab.mark("/home/typed", Trust.KEYBOARD)
    raw = json.loads(store.get(S.PROVENANCE))
    assert raw == {"v": 1, "labels": {"/home/typed": "keyboard", "/tmp/p": "web"}}
    again = Labels(store)
    assert again.of("/tmp/p") == Trust.WEB and again.of("/home/typed") == Trust.KEYBOARD and again.note is None
    store.put(S.PROVENANCE, json.dumps({"v": 1, "labels": {}}).encode())     # a changed file has no effect on what a running Labels enforces
    assert again.of("/tmp/p") == Trust.WEB and lab.of("/tmp/p") == Trust.WEB


def test_forget_drops_a_label_and_does_not_write_when_there_is_none():
    store = MemStore()
    lab = Labels(store)
    lab.forget("/never/marked")
    assert store.puts == 0
    lab.mark("/a", Trust.WEB)
    lab.forget("/a")
    assert lab.of("/a") == Trust.LOCAL and json.loads(store.docs[S.PROVENANCE])["labels"] == {}


@pytest.mark.parametrize("doc", [
    b"", b"not json", b"\xff\xfe", b"[]", b"null", b"{}", b'{"v":1}', b'{"v":1,"labels":[]}', b'{"v":2,"labels":{}}', b'{"v":1,"labels":{},"extra":1}',
    b'{"v":1,"labels":{"/a":"root"}}', b'{"v":1,"labels":{"/a":3}}', b'{"v":1,"labels":{"a":"web"}}', b'{"v":1,"labels":{"/a/../b":"web"}}',
    b'{"v":1,"labels":{"//a":"web"}}', b'{"v":1,"labels":{"/a/":"web"}}', b'{"v":1,"labels":{"/a":null}}', b"[" * 5000, b'{"v":1,"labels":' + b"{" * 3000,
])
def test_a_damaged_document_becomes_the_one_label_slash_web_and_is_stored(doc):
    store = MemStore({S.PROVENANCE: doc})
    lab = Labels(store)
    assert lab.note and "damaged" in lab.note and S.PROVENANCE in lab.note
    for p in ("/", "/a", "/home/u/typed", "/a/b/c"):
        assert lab.of(p) == Trust.WEB
    assert json.loads(store.docs[S.PROVENANCE]) == {"v": 1, "labels": {"/": "web"}}      # stored: the next start reads a valid, closed document
    assert Labels(store).of("/x") == Trust.WEB
    for _ in range(2):                                    # and says so at every start, not only the first: the user must know why
        again = Labels(store)
        assert again.note and ":trust /" in again.note and S.PROVENANCE in again.note


def test_a_damaged_document_does_not_become_clean_at_the_next_write():
    store = MemStore({S.PROVENANCE: b"garbage"})
    lab = Labels(store)
    lab.mark("/home/typed", Trust.KEYBOARD)
    assert lab.of("/home/typed") == Trust.WEB and lab.of("/elsewhere") == Trust.WEB and lab.note        # "/" stays web
    assert Labels(store).of("/elsewhere") == Trust.WEB
    lab.forget("/x")
    lab.forget("/home/typed")
    assert lab.of("/elsewhere") == Trust.WEB and Labels(store).of("/elsewhere") == Trust.WEB
    lab.mark("/tmp/p", Trust.WEB)
    lab.clear("/tmp")
    assert lab.of("/elsewhere") == Trust.WEB                                                           # only clear("/") ends it


def test_clear_slash_ends_a_damaged_document():
    store = MemStore({S.PROVENANCE: b"garbage"})
    lab = Labels(store)
    assert lab.clear("/") >= 1
    assert lab.note is None and lab.of("/anything") == Trust.LOCAL and Labels(store).of("/anything") == Trust.LOCAL and Labels(store).note is None


def test_a_damaged_document_that_cannot_be_stored_still_counts_as_web():
    class Broken(MemStore):
        def put(self, path, data):
            raise OSError("read-only")
    lab = Labels(Broken({S.PROVENANCE: b"garbage"}))
    assert lab.of("/a") == Trust.WEB and lab.note


def test_too_many_labels_become_slash_web_and_are_stored(monkeypatch):
    monkeypatch.setattr(S, "MAX_LABELS", 3)
    store = MemStore()
    lab = Labels(store)
    for i in range(3):
        lab.mark(f"/f{i}", Trust.WEB)
    assert lab.of("/f9") == Trust.LOCAL and not lab.note
    lab.mark("/f9", Trust.WEB)                                                  # one too many: no error, no escape, every file is web
    assert lab.note and "labels" in lab.note and lab.of("/f9") == Trust.WEB and lab.of("/elsewhere") == Trust.WEB
    assert json.loads(store.docs[S.PROVENANCE]) == {"v": 1, "labels": {"/": "web"}} and Labels(store).of("/elsewhere") == Trust.WEB
    lab.mark("/h", Trust.KEYBOARD)
    assert lab.of("/h") == Trust.WEB
    big = {"v": 1, "labels": {f"/f{i}": "web" for i in range(4)}}
    again = Labels(MemStore({S.PROVENANCE: json.dumps(big).encode()}))
    assert again.note and again.of("/elsewhere") == Trust.WEB
    lab.clear("/")
    assert lab.of("/elsewhere") == Trust.LOCAL and lab.note is None


def test_clear_drops_a_path_and_everything_under_it():
    store = MemStore()
    lab = Labels(store)
    for p in ("/dl", "/dl/a", "/dl/a/b", "/dlx", "/other"):
        lab.mark(p, Trust.WEB)
    assert lab.clear("//dl/") == 3
    assert [lab.of(p) for p in ("/dl", "/dl/a/b", "/dlx", "/other")] == [Trust.LOCAL, Trust.LOCAL, Trust.WEB, Trust.WEB]
    assert json.loads(store.docs[S.PROVENANCE])["labels"] == {"/dlx": "web", "/other": "web"}
    puts = store.puts
    assert lab.clear("/nothing/here") == 0 and store.puts == puts                  # nothing there: no write
    assert lab.clear("/") == 2 and lab.of("/dlx") == Trust.LOCAL
    for bad in ("", None, "/a\0b"):
        with pytest.raises(ValueError):
            lab.clear(bad)


def test_clear_does_not_lift_a_label_above_it():
    lab = Labels(MemStore())
    lab.mark("/dl", Trust.WEB)
    lab.mark("/dl/a", Trust.WEB)
    lab.clear("/dl/a")
    assert lab.of("/dl/a") == Trust.WEB                                          # the folder still covers it


def test_a_failed_write_changes_nothing():
    class Broken(MemStore):
        def put(self, path, data):
            raise OSError("disk full")
    lab = Labels(Broken())
    with pytest.raises(OSError):
        lab.mark("/a", Trust.WEB)
    assert lab.of("/a") == Trust.LOCAL


# ------------------------------------------------------------------------------------------------------------------ security.tmk
def test_body_is_canonical_and_holds_the_rules():
    b = S.body()
    rules = json.loads(b)
    assert b == S.body() and b == json.dumps(rules, separators=(",", ":"), sort_keys=True).encode()
    assert rules["trust"] == {"web": 0, "model": 1, "local": 2, "keyboard": 3} and rules["needs"]["memory"] == 3 and rules["needs"]["read"] == 0
    assert "base" not in rules["needs"] and "security" not in rules["needs"]
    assert rules["kinds"][0] == "pem" and "email" in rules["kinds"] and rules["provenance"] == S.PROVENANCE


def test_a_change_to_a_detector_changes_the_body(monkeypatch):
    before = S.body()
    extra = S._d("extra", r"zzz")
    monkeypatch.setattr(S, "DETECTORS", S.DETECTORS + (extra,))
    assert S.body() != before


def test_layer_bytes_are_a_read_only_security_layer_with_one_rule_per_group():
    data = S.layer_bytes(ABI)
    assert data == S.layer_bytes(ABI)                                          # fixed: no time in it
    layer = decode_layer(data, LayerType.SECURITY)
    assert layer.flags == FLAG_MANIFEST | FLAG_READ_ONLY and layer.base_abi_hash == ABI and layer.payload == S.body()
    m = describe(layer)
    assert m is not None and m.generation == len(S.HISTORY) == len(m.changelog)
    assert [(c.kind, c.name) for c in m.capabilities] == [("rule", g) for g, _ in S.GROUPS]
    assert m.changelog[0].reason == S.HISTORY[0][1] and m.changelog[0].proposed_by == "host"
    assert S.layer_bytes(bytes(32)) != data


def test_install_writes_a_read_only_file_once(tmp_path):
    state = SimpleNamespace(path=str(tmp_path))
    assert S.install(state, ABI) is None
    path = tmp_path / "security.tmk"
    assert path.read_bytes() == S.layer_bytes(ABI) and stat.S_IMODE(path.stat().st_mode) & 0o222 == 0
    ino, mtime = path.stat().st_ino, path.stat().st_mtime_ns
    assert S.install(state, ABI) is None
    assert path.stat().st_ino == ino and path.stat().st_mtime_ns == mtime       # nothing rewritten
    assert [p.name for p in tmp_path.iterdir()] == ["security.tmk"]


def test_install_sets_a_different_file_aside_and_says_so(tmp_path):
    state = SimpleNamespace(path=str(tmp_path))
    S.install(state, ABI)
    path = tmp_path / "security.tmk"
    path.chmod(0o644)
    path.write_bytes(S.layer_bytes(ABI) + b"tampered")
    note = S.install(state, ABI)
    asides = [p for p in tmp_path.iterdir() if p.name.startswith("security.tmk.replaced-")]
    assert len(asides) == 1 and asides[0].read_bytes().endswith(b"tampered") and asides[0].name in note
    assert path.read_bytes() == S.layer_bytes(ABI) and stat.S_IMODE(path.stat().st_mode) & 0o222 == 0
    path.chmod(0o644)
    path.write_bytes(b"")
    assert S.install(state, ABI) and len([p for p in tmp_path.iterdir() if "replaced" in p.name]) == 2      # an empty file is set aside too


def test_a_new_base_restamps_the_file_silently_and_leaves_no_litter(tmp_path):
    state = SimpleNamespace(path=str(tmp_path))
    S.install(state, ABI)
    path = tmp_path / "security.tmk"
    for abi in (bytes(32), bytes(range(1, 33)), ABI):
        assert S.install(state, abi) is None and path.read_bytes() == S.layer_bytes(abi) and stat.S_IMODE(path.stat().st_mode) & 0o222 == 0
        assert [p.name for p in tmp_path.iterdir()] == ["security.tmk"]
    path.chmod(0o644)
    path.write_bytes(S.layer_bytes(bytes(32))[:-1] + b"x")                  # the same layer with a changed byte is not "only the base"
    assert S.install(state, ABI) and len(list(tmp_path.iterdir())) == 2


def test_install_never_stops_the_cockpit(tmp_path, monkeypatch):
    """A full disk, a read-only folder or a file nobody can read: one note, the rules in force are the code's."""
    state = SimpleNamespace(path=str(tmp_path))

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(S, "atomic_write", full)
    note = S.install(state, ABI)
    assert note and "security.tmk" in note and "No space left" in note and not list(tmp_path.iterdir())
    monkeypatch.undo()
    S.install(state, ABI)
    (tmp_path / "security.tmk").chmod(0o644)
    (tmp_path / "security.tmk").write_bytes(b"junk")
    monkeypatch.setattr(S, "atomic_write", full)
    note = S.install(state, ABI)
    assert note and "No space left" in note and (tmp_path / "security.tmk").read_bytes() == b"junk"       # nothing lost, no stray copy
    assert [p.name for p in tmp_path.iterdir()] == ["security.tmk"]
    monkeypatch.undo()
    monkeypatch.setattr(S.os, "replace", lambda *a: full())
    (tmp_path / "security.tmk").chmod(0o644)
    assert S.install(state, ABI)                                              # the set-aside itself fails
    monkeypatch.undo()
    (tmp_path / "plain").write_text("x")
    assert S.install(SimpleNamespace(path=str(tmp_path / "plain")), ABI)       # a state dir that is a file


def test_install_sets_aside_what_is_not_even_a_file(tmp_path):
    (tmp_path / "security.tmk").mkdir()
    note = S.install(SimpleNamespace(path=str(tmp_path)), ABI)
    assert note and (tmp_path / "security.tmk").is_file()


def test_what_is_enforced_is_the_code_not_the_file(tmp_path):
    state = SimpleNamespace(path=str(tmp_path))
    S.install(state, ABI)
    path = tmp_path / "security.tmk"
    path.chmod(0o644)
    rules = json.loads(S.body())
    rules["needs"]["memory"] = 0
    path.write_bytes(json.dumps(rules).encode())
    assert not allowed("memory", Trust.WEB) and not allowed("policy", Trust.LOCAL) and Vault(env={}).scrub(GHP) != GHP


# ------------------------------------------------------------------------------------------------------------------ everyday files (F2 10)
FAKE = {
    "alnum": _fake(32, ALNUM, "a"), "hex": _fake(32, HEX, "h"), "hex64": _fake(64, HEX, "h64"), "pw": "Tr0ub4" + "dor&3x", "b64": _fake(43, B64, "b") + "=",
    "b64slash": "/" + _fake(40, B64, "bs") + "=", "django": "django-insecure-" + _fake(50, DJANGO, "dj"), "rails": _fake(128, HEX, "r"),
    "uuid": "6f1c3b2a-9d4e-4f70-8a15-" + _fake(12, HEX, "u"), "aws": _fake(40, B64, "aws"), "cs": _fake(88, B64, "cs") + "==",
    "tskey": "tskey-auth-k" + _fake(12, ALNUM, "t1") + "CNTRL-" + _fake(32, ALNUM, "t2"), "pypi": "pypi-AgEIcHlwaS5vcmc" + _fake(60, ALNUM + "_-", "p"),
    "sg": "SG." + _fake(22, ALNUM + "_-", "sg1") + "." + _fake(43, ALNUM + "_-", "sg2"), "ya29": "ya29." + _fake(60, ALNUM + "_-", "y"),
    "dckr": "dckr_pat_" + _fake(27, ALNUM + "_-", "d"), "dop": "dop_v1_" + _fake(64, HEX, "do"), "twsk": "SK" + _fake(32, HEX, "tw"),
    "slackhook": "T" + _fake(10, string.ascii_uppercase + string.digits, "s1") + "/B" + _fake(10, string.ascii_uppercase + string.digits, "s2") + "/" + _fake(24, ALNUM, "s3"),
    "ghp": GHP, "aws_id": AWS, "jwt": JWT,
}
# (where it is, the line with {S} where the secret stands or None, which fake). A line with a secret must come back with only that value gone.
ROWS = [
    # .env, docker-compose, shell
    (".env django", "SECRET_KEY='{S}'", "django"), (".env django bare", "SECRET_KEY={S}", "django"), (".env rails", "SECRET_KEY_BASE={S}", "rails"),
    (".env db", "DB_PASS={S}", "alnum"), (".env db word", "DB_PASSWORD={S}", "pw"), (".env pg", "POSTGRES_PASSWORD={S}", "alnum"),
    (".env slash key", "ENCRYPTION_KEY={S}", "b64slash"), (".env jwt", "JWT_SECRET={S}", "hex64"), (".env aws", "AWS_SECRET_ACCESS_KEY={S}", "aws"),
    (".env export", "export STRIPE_API_KEY={S}", "alnum"), (".env quoted slash", 'API_KEY="{S}"', "b64slash"), (".env pgpassword", "PGPASSWORD={S}", "pw"),
    ("compose env", "      - MYSQL_ROOT_PASSWORD={S}", "alnum"), ("compose yaml", "      POSTGRES_PASSWORD: {S}", "alnum"),
    ("compose quoted", '      REDIS_PASS: "{S}"', "alnum"), ("compose command", "    command: redis-server --requirepass {S}", "alnum"),
    ("dockerfile", "ENV API_TOKEN={S}", "hex"), ("shell export", 'export NPM_TOKEN="{S}"', "hex"),
    # credential files
    (".netrc one line", "machine api.example.com login bob password {S}", "pw"), (".netrc password line", "  password {S}", "pw"),
    (".npmrc", "//registry.npmjs.org/:_authToken={S}", "uuid"), (".npmrc auth", "//registry.example.com/:_auth={S}", "b64"),
    (".pypirc", "password = {S}", "pypi"), ("git remote", "origin\thttps://bob:{S}@github.com/bob/repo.git (fetch)", "ghp"),
    ("git remote pct", "url = https://bob:{S}@git.example.com/r.git", "pw"), ("redis url", "REDIS_URL=redis://:{S}@cache:6379/0", "alnum"),
    ("kubeconfig token", "    token: {S}", "jwt"), ("kubeconfig key", "    client-key-data: {S}", "b64"), ("kubeconfig password", "    password: {S}", "alnum"),
    ("terraform", '  secret_key = "{S}"', "aws"), ("terraform access", '  access_key = "{S}"', "aws_id"), ("aws ini", "aws_secret_access_key = {S}", "aws"),
    ("azure conn", "DefaultEndpointsProtocol=https;AccountName=store;AccountKey={S};EndpointSuffix=core.windows.net", "cs"),
    ("azure bus", "Endpoint=sb://x.servicebus.windows.net/;SharedAccessKeyName=Root;SharedAccessKey={S}", "b64"),
    ("tailscale", "tailscale up --authkey={S}", "tskey"), ("slack webhook", "curl -X POST https://hooks.slack.com/services/{S} -d @msg.json", "slackhook"),
    ("sendgrid", "SENDGRID_KEY={S}", "sg"), ("google oauth", "access_token: {S}", "ya29"), ("docker pat", "docker login -u bob -p {S}", "dckr"),
    ("digitalocean", "DIGITALOCEAN_TOKEN={S}", "dop"), ("twilio key", "api_key_sid = {S}", "twsk"), ("twilio token", "TWILIO_AUTH_TOKEN={S}", "hex"),
    ("pypi bare", "twine upload -p {S} dist/*", "pypi"),
    # curl and URLs
    ("curl -u", "curl -u admin:{S} https://api.example.com/v1/items", "pw"), ("curl -u glued", "curl -uadmin:{S} https://api.example.com/v1/items", "pw"),
    ("curl -u glued quoted", "curl -s -u'admin:{S}' https://x.example.com", "pw"), ("curl --user", "curl --user bob:{S} https://x.example.com", "alnum"),
    ("curl header key", 'curl -H "X-API-Key: {S}" https://api.example.com', "alnum"), ("curl bearer", "curl -H 'Authorization: Bearer {S}' https://x", "alnum"),
    ("query token", "GET /v1/items?limit=10&token={S}&page=2 HTTP/1.1", "alnum"), ("query key", 'curl "https://maps.example.com/api?key={S}&q=pizza"', "alnum"),
    ("query sig", "https://store.blob.core.windows.net/c/f?sv=2022-11-02&sig={S}", "b64"), ("wget", "wget --user=bob --password={S} https://x/f", "pw"),
    ("proxy", "export https_proxy=http://bob:{S}@proxy.example.com:3128", "pw"),
    # python, javascript, C, json, ini
    ("python", 'DB_PASSWORD = "{S}"', "alnum"), ("python single", "password = '{S}'", "pw"), ("python kwarg", 'connect(host="db", pwd="{S}")', "alnum"),
    ("python dict", "{'secret': '{S}', 'user': 'bob'}", "alnum"), ("javascript", 'const apiKey = "{S}";', "alnum"),
    ("javascript obj", "  password: '{S}',", "pw"), ("json", '  "client_secret": "{S}",', "alnum"), ("json password", '{"user": "bob", "password": "{S}"}', "pw"),
    ("C define", '#define API_KEY "{S}"', "alnum"), ("C string", 'const char *password = "{S}";', "pw"),
    ("ini", "pass = {S}", "pw"), ("ini pwd", "Server=db;User Id=sa;Pwd={S};", "pw"), ("ci log", "##[debug]token: {S}", "hex"),
    ("ci url", "Cloning into 'x'... https://x-access-token:{S}@github.com/o/r", "ghp"),
    # not secrets
    ("example", "SECRET_KEY=changeme", None), ("example 2", "SECRET_KEY=your-secret-key-here", None), ("example 3", "DB_PASS=<password>", None),
    ("example 4", "API_KEY=xxxxxxxxxxxxxxxx", None), ("example 5", "API_KEY=your_api_key_here", None), ("example 6", "TOKEN=", None),
    ("example 7", "DB_PASS=${DB_PASS}", None), ("example 8", "DB_PASS=${DB_PASS:-secret}", None), ("example 9", "PASSWORD=$DB_PASSWORD", None),
    ("example 10", "SECRET_KEY=replace-me-with-a-long-random-string", None), ("example 11", "SECRET_KEY=django-insecure-change-this", None),
    ("example 12", "API_KEY=YOUR_API_KEY", None), ("example 13", 'password: "<your password>"', None), ("example 14", "password = %(db_pass)s", None),
    ("example 15", "set PASSWORD=%DB_PASS%", None), ("example 16", "SECRET_KEY=********", None), ("example 17", "Authorization: Bearer <token>", None),
    ("path", "SSL_KEY=/etc/ssl/private/server.key", None), ("path 2", "password_file: /run/secrets/db_password", None), ("path 3", "TOKEN_FILE=~/.config/gh/token", None),
    ("path 4", "PRIVATE_KEY=./keys/id_rsa", None), ("path 5", "token=../secrets/token.txt", None), ("path 6", "SECRET_KEY=/run/secrets/django_key", None),
    ("python read", "SECRET_KEY = os.environ.get('SECRET_KEY')", None), ("python read 2", 'password = getpass.getpass("Password: ")', None),
    ("python read 3", "token = response.json()['access_token']", None), ("python attr", "self.password = password", None),
    ("python kwarg", "login(user, password=password)", None), ("python typed", 'password: str = ""', None), ("python none", "api_key = None", None),
    ("python header", 'headers = {"Authorization": f"Bearer {token}"}', None), ("python call", "token = get_token(user)", None),
    ("js env", "const apiKey = process.env.API_KEY;", None), ("js header", "headers: { Authorization: `Bearer ${token}` },", None),
    ("js storage", "const token = localStorage.getItem('token');", None), ("js compare", "if (password === confirmPassword) {", None),
    ("c arg", "char *password = argv[1];", None), ("c getpass", "char *pw = getpass(\"Password: \");", None), ("c define", "#define MAX_TOKEN 4096", None),
    ("c ident", "int token = next_token(&p);", None), ("c tiny", "int secret = 1234;", None),
    ("markdown", "Reset your password: click the link we sent you.", None), ("markdown 2", "The token is valid for 24 hours.", None),
    ("markdown 3", "Never commit your API key; use the vault instead.", None), ("markdown 4", "password: must contain at least 8 characters", None),
    ("markdown 5", "Set `secret: true` in the manifest to hide the field.", None), ("markdown 6", "See the [token docs](https://example.com/docs/tokens).", None),
    ("ssh config", "  IdentityFile ~/.ssh/id_ed25519", None), ("ssh config 2", "  ProxyCommand ssh -W %h:%p bastion", None), ("ssh", "ssh -i ~/.ssh/key -p 2222 bob@host", None),
    ("git", "git push -u origin main", None), ("git remote clean", "origin\thttps://github.com/bob/repo.git (fetch)", None), ("git ssh", "git@github.com:bob/repo.git", None),
    ("docker uid", "docker run -u 1000:1000 -v /data:/data img", None), ("docker user", "docker run -u www-data:www-data img", None),
    ("curl clean", "curl -sS -H 'Accept: application/json' https://api.example.com/v1/items?limit=10&page=2", None),
    ("query clean", "GET /search?q=tokens&sort=created_at&key=title HTTP/1.1", None), ("url", "https://example.com/a/b/c.html#section", None),
    ("hash", "commit 9fceb02d0ae598e95dc970b74767f19372d61af8", None), ("sha256", "sha256:" + _fake(64, HEX, "sha"), None),
    ("uuid", "id = 6f1c3b2a-9d4e-4f70-8a15-0242ac130003", None), ("date", "2026-12-13T10:20:30Z build 1700000000", None),
    ("ci log", "Run actions/checkout@v4 with: token: ***", None), ("ci log 2", "env:\n  NODE_AUTH_TOKEN: ***", None),
    ("ci log 3", '##[group]Run echo "${{ secrets.NPM_TOKEN }}"', None), ("ci log 4", "Successfully installed pip-23.1.2 setuptools-68.0.0", None),
    ("tf ref", "  password = random_password.db.result", None), ("tf var", "  secret = var.db_secret", None), ("yaml ref", "  password: !Ref DbPassword", None),
    ("json api", '{"id": 1234567, "node_id": "MDQ6VXNlcjE=", "login": "octocat", "sha": "9fceb02d0ae598e95dc970b74767f19372d61af8"}', None),
    ("json token name", '{"token_type": "bearer", "expires_in": 3600}', None), ("html", '<input type="password" name="password" placeholder="Password">', None),
    ("pass word", "bypass: enabled for admins", None), ("compass", "compass: northwest", None), ("pass ok", "pass: 12 tests, 0 failed", None),
    ("kwargs", "    turn_tokens=10_000_000, brain_calls=200)", None), ("kwargs 2", "                     api_key_env=api_key_env, timeout=timeout or 120)", None),
    ("kwargs 3", "    api_key=api_key,", None), ("kwargs 4", "    secret=load_secret(path),", None),
    ("pwd cmd", "cd $(pwd)/build && PWD=$(pwd)", None), ("pwd env", "PWD=/home/bernard/project", None),
]


def _row(w, line, which):
    return pytest.param(line, which, id=f"{w}")


@pytest.mark.parametrize("line, which", [_row(*r) for r in ROWS])
def test_everyday_lines(line, which):
    v = Vault(env={})
    if which is None:
        assert v.scrub(line) == line
        return
    secret = FAKE[which]
    text = line.replace("{S}", secret)
    out = v.scrub(text)
    pre, post = line.split("{S}")
    assert secret not in out and out.count("[secret-") == 1, out
    assert out.startswith(pre) and out.endswith(post), out                  # only the value went: the label and the rest of the line stay
    assert v.restore(out) == text


def test_the_table_is_big_and_has_both_sides():
    assert len(ROWS) >= 60 and sum(1 for r in ROWS if r[2] is None) >= 25 and sum(1 for r in ROWS if r[2] is not None) >= 50


def test_a_query_credential_is_its_own_kind_and_a_paging_parameter_is_no_secret():
    sig = "a1B2c3D4" + "e5F6g7H8" + "i9J0k1L2"
    v = Vault(env={})
    for url in (f"https://h/f?token={sig}", f"https://h/f?a=1&X-Amz-Signature={sig}", f"https://h/f?api_key={sig}"):
        assert v.leaks(url) == ["query"], url
    for name in ("page_token", "next_token", "nextPageToken", "pageToken", "continuation-token", "prev_page_token"):
        url = f"https://h/f?{name}={sig}&q=1"
        assert S.without_paging(url) == f"https://h/f?{name}=&q=1" and v.leaks(S.without_paging(url)) == [], name
    assert S.without_paging(f"https://h/f?token={sig}") == f"https://h/f?token={sig}"                        # a credential is not paging
    assert S.without_paging(f"https://h/f?a=1;x_page_token={sig}#frag") == "https://h/f?a=1;x_page_token=#frag"


def test_scrub_can_keep_kinds_in_the_text_and_every_other_kind_is_still_hidden():
    """L11: the gate keeps the user's own e-mail address and phone number in what a brain gets; the default hides every kind (a pack export)."""
    v = Vault(env={})
    text = f"mail bob@example.com call 514-555-1234 card {CARD} key {GHP} password={PW}"
    kept = v.scrub(text, keep=S.OWN_DATA)
    assert "bob@example.com" in kept and "514-555-1234" in kept and not any(x in kept for x in (CARD, GHP, PW))
    assert v.scrub(kept, keep=S.OWN_DATA) == kept                                       # idempotent
    assert "bob@example.com" not in Vault(env={}).scrub(text) and "514-555-1234" not in Vault(env={}).scrub(text)
    again = v.scrub(f"{GHP} then bob@example.com", keep=S.OWN_DATA)                      # a known value in the same text: its neighbours are as before
    assert "bob@example.com" in again and GHP not in again
    assert S.OWN_DATA <= S.PERSONAL


def test_a_kept_value_is_still_learned_so_every_form_of_it_is_found_where_it_must_not_go():
    """L11: scrub(keep=OWN_DATA) leaves the e-mail and the phone in the text, but the vault learns them, so a URL that carries one URL-escaped is found."""
    v = Vault(env={})
    assert v.leaks("https://h/?u=bob%40example.com") == []      # nothing known yet
    text = "mail bob@example.com call 514-555-1234"
    assert v.scrub(text, keep=S.OWN_DATA) == text                                    # no placeholder: the brain gets them as they are
    assert v.leaks("https://h/?u=bob%40example.com") == ["email"] and v.leaks("https://h/?u=bob%40example.com".lower()) == ["email"]
    assert v.leaks("https://h/?u=bob@example.com") == ["email"] and v.leaks("https://h/?p=514-555-1234") == ["phone"]
    assert v.leaks('{"a": "bob@example.com"}') == ["email"] and v.restore(text) == text
    assert v.scrub("write to bob@example.com now", keep=S.OWN_DATA) == "write to bob@example.com now"      # still kept in the next text


def test_hard_leaks_find_only_what_no_plain_text_looks_like():
    """L12: vendor prefixes, a PEM block, an environment value, a value this vault hid before, a placeholder; not a label, a URL password, an email or a card."""
    env = {"MY_TOKEN": "Zq7Rk2" + "Lm9Xv4Tb8Wc3"}
    v = Vault(env=env)
    assert v.hard_leaks(f"a {GHP} b") == ["github"] and v.hard_leaks(f"a {AWS}") == ["aws"] and v.hard_leaks(PEM) == ["pem"]
    assert v.hard_leaks(env["MY_TOKEN"]) == ["env"]
    for plain in (f"password={PW}", f"my password is {PW}", f"user:{PW}@host", "bob@example.com 514-555-1234", CARD, "123-45-6789", "https://h/f?token=a1B2c3D4e5F6"):
        assert v.hard_leaks(plain) == [], plain
    assert v.leaks(f"password={PW}") == ["assignment"]                      # (the full check still finds the label)
    ph = v.scrub(f"password: {PW}")
    assert v.hard_leaks(ph) == ["placeholder"] and v.hard_leaks(f"it is {PW}") == ["assignment"]      # a value the vault hid once is known wherever it stands
    v.scrub("write to bob@example.com")
    assert v.hard_leaks("bob@example.com") == []                                  # a personal value it hid is no credential
    assert {d.kind for d in S.HARD} == {"pem", "openai", "github", "aws", "slack", "google", "stripe", "huggingface", "npm", "gitlab", "jwt", "sendgrid",
                                        "tailscale", "pypi", "docker", "digitalocean", "twilio", "webhook"}


# ---- L11 and R1: one cap, case, digits, and a value the user said is secret --------------------------------------------------------------------------
def test_kept_values_and_placeholders_share_one_cap_and_a_new_kept_value_past_it_is_refused(monkeypatch):
    """L11: a page with thousands of e-mail addresses used to fill the cap without a word, and the user's own address that came after was kept but not learned."""
    monkeypatch.setattr(S, "MAX_SECRETS", 3)
    v = Vault(env={})
    assert v.scrub("a@x.example b@x.example", keep=S.OWN_DATA) == "a@x.example b@x.example"
    v.scrub(GHP)      # a placeholder takes the third place
    with pytest.raises(S.VaultFull) as e:
        v.scrub("my mail is bob@example.com", keep=S.OWN_DATA)
    assert "bob" not in str(e.value)
    with pytest.raises(S.VaultFull):
        v.scrub(AWS)
    assert v.scrub("a@x.example again", keep=S.OWN_DATA) == "a@x.example again" and v.leaks("https://h.example/?m=a%40x.example") == ["email"]      # what it holds still works


def test_a_flood_of_addresses_withholds_the_users_own_one_instead_of_letting_it_go_in_a_spelling_nothing_knows(monkeypatch, tmp_path):
    from tmk.gate import WITHHELD, Gate
    from tmk.store import DirStore
    monkeypatch.setattr(S, "MAX_SECRETS", 5)
    g = Gate.for_store(DirStore(tmp_path), env={})
    g.scrub(" ".join(f"user{i}@page.example" for i in range(5)))      # the page that filled the vault
    assert g.scrub("write to bob@example.com") == WITHHELD and g.withheld


def test_an_email_is_found_in_any_case_and_in_any_url_spelling():
    v = Vault(env={})
    v.scrub("write to Bob.Smith@Example.com", keep=S.OWN_DATA)
    for url in ("bob.smith%40example.com", "BOB.SMITH%40EXAMPLE.COM", "bob.SMITH%40example.com", "bob.smith%40Example.com", "Bob.Smith%40Example.com", "bob%2esmith@example.com"):
        assert v.leaks(f"https://h.example/?m={url}") == ["email"], url
    assert v.leaks("https://h.example/?m=carol") == []


def test_a_phone_number_is_found_as_digits_only():
    v = Vault(env={})
    v.scrub("call (514) 555-1234 or +1 (438) 555 9876", keep=S.OWN_DATA)
    for url in ("5145551234", "%2B14385559876", "14385559876", "+14385559876"):
        assert v.leaks(f"https://h.example/?p={url}") == ["phone"], url
    assert v.leaks("https://h.example/?p=123") == []


def test_a_known_value_is_hidden_with_its_spellings_a_short_one_is_not_learned_and_the_cap_holds(monkeypatch):
    v = Vault(env={})
    assert v.know("4821") and v.know("correct horse") and not v.know("123")
    out = v.scrub("pin 4821, pin4821, 48210 and correct horse; 4821 %20 correct%20horse and correct+horse")
    assert out.count("[secret-") == 5 and out.startswith("pin [secret-") and "pin4821" in out and "48210" in out and v.restore(out).startswith("pin 4821, pin4821")
    assert v.know("hunter") and "hunter" not in v.scrub("my password is hunter")      # a plain word too: the user said it is secret
    assert v.leaks("https://h.example/?p=correct%20horse") == ["secret"]
    monkeypatch.setattr(S, "MAX_SECRETS", 5)
    with pytest.raises(S.VaultFull):
        v.know("another one")
    assert v.know("4821")      # known already: no new place
