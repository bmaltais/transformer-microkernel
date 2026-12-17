"""Brains PR 6 (tmk/omarchy.py): the read-only folder /host/omarchy, the brains the host finds in it, and the refresh hook /etc/brains/refresh whose output is /var/brains/found.
Every Omarchy path here is a scratch home: no test reads or writes the real files of Omarchy, and the one key a test plants must never come out of the folder."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_brain_roles import Brain
from test_cockpit import FakePool, reply, run
from test_desktop_cockpit import texts
from test_os_files import say, web_page

from tmk import brainlayer as BL
from tmk import omarchy as OM
from tmk import outcomes as OC
from tmk.brains import AgentBrain, OpenAIBrain, read_tables
from tmk.security import Trust
from tmk.userfs import StateDir

KEY = "KEYMARKER-0123456789abcdef"


@pytest.fixture(autouse=True)
def no_probe(monkeypatch):
    """A found agent CLI is checked when its brain is made (`AgentBrain.prewarm`: it asks the real program): a test never starts one."""
    monkeypatch.setattr(AgentBrain, "prewarm", lambda self: None)
RECIPES = {"qwen-a": 'name = "A"\ninput = ["text", "image"]\n', "qwen-b": 'name = "B"\n', "flux": 'kind = "image"\n', "remote-big": 'name = "Big"\n', "remote-vision": 'input = ["text", "image"]\n',
           "remote-img": 'kind = "image"\n'}
ACCOUNTS = [
    {"provider": "grok", "name": "Grok", "active": "main", "threshold": 95, "accounts": [{"id": "1", "label": "mine", "email": "me@example.com", "org": "Acme", "plan": "SuperGrok", "home": "/home/me/.grok", "signedIn": True,
                                                                                         "limits": [{"label": "Weekly", "percent": 0.01, "resetsAt": "2026-12-18T17:08:22+00:00", "title": "t"}]}]},
    {"provider": "claude", "name": "Claude", "active": "main", "threshold": 95, "accounts": [{"id": "2", "email": "me@example.com", "plan": "", "signedIn": False, "limits": []}]},
]


def model(rid, kind="text", unit="active", endpoint=None, port=11440):
    return {"recipe": rid, "kind": kind, "unit": unit, "endpoint": endpoint or f"http://127.0.0.1:{port}/v1", "ctx": 65536, "error": "/home/me/secret/path", "observed": {"gpu_used_gib": 3.5}}


def plant(tmp_path, running=None, remotes=True):
    """A scratch home with Omarchy's files (and a key planted in each place a key lives), and a scratch catalog; returns (home, catalog)."""
    home, catalog = tmp_path / "home", tmp_path / "catalog"
    state, conf = home / ".local/state/omarchy/agent-local", home / ".config/omarchy/agent-local"
    for d in (state, conf / "remotes", catalog):
        d.mkdir(parents=True)
    (conf / "key").write_text(KEY)
    for rid, text in RECIPES.items():
        (catalog / f"{rid}.toml").write_text(text)
    (catalog / "weights.lock.json").write_text("{}")
    models = running if running is not None else {r: model(r, unit="active" if r == "qwen-a" else "inactive") for r in ("qwen-a", "qwen-b")} | {
        "flux": model("flux", "image"), "outside": model("outside", endpoint="https://example.com/v1"), "../evil": model("../evil")}
    (state / "status.json").write_text(json.dumps({"models": models, "last": None, "share_error": "tailnet-name", "link": {"state": "none"}, "vram_device": "GPU-d601dad8"}))
    if remotes:
        r = conf / "remotes"
        pair = {"host": "gx10", "dns": "gx10.tail.ts.net", "models": ["remote-big", "remote-img", "remote-vision", "absent-recipe", "../x"], "ssh": "gx10", "paired_ms": 1, "gateway": False, "email": "me@example.com"}
        for name, doc, key in (("gx10", pair, True), ("nokey", {**pair, "host": "nokey"}, False), ("Bad_Name", {**pair, "host": "Bad_Name"}, True), ("other", {**pair, "host": "gx10"}, True),
                               ("nodns", {**pair, "host": "nodns", "dns": "nodns"}, True), ("whole", {"host": "whole", "dns": "whole.tail.ts.net"}, True)):
            (r / f"{name}.json").write_text(json.dumps(doc))
            if key:
                (r / f"{name}.key").write_text(KEY)
    return home, catalog


def omarchy(tmp_path, accounts=ACCOUNTS, **kw):
    home, catalog = plant(tmp_path, **kw)
    return OM.Omarchy(str(home), str(catalog), accounts=lambda: json.dumps(accounts), which=lambda exe: f"/bin/{exe}" if exe in ("grok", "claude", "omarchy") else None)


def every(om):
    return {p: om.read(p) for p in om.paths()}


# ---- /host/omarchy ----------------------------------------------------------------------------------------------------------------
def test_the_folder_holds_the_allowlist_and_nothing_else(tmp_path):
    files = every(omarchy(tmp_path))
    assert sorted(files) == ["accounts.json", "recipes/flux.toml", "recipes/qwen-a.toml", "recipes/qwen-b.toml", "recipes/remote-big.toml", "recipes/remote-img.toml", "recipes/remote-vision.toml",
                             "remotes/gx10.json", "remotes/whole.json", "status.json"]
    assert json.loads(files["status.json"])["models"]["qwen-a"]["endpoint"] == "http://127.0.0.1:11440/v1" and files["recipes/qwen-a.toml"].startswith('name = "A"')


def test_status_json_is_cut_to_the_fields_a_brain_needs(tmp_path):
    text = every(omarchy(tmp_path))["status.json"]
    assert json.loads(text)["models"]["qwen-a"] == {"recipe": "qwen-a", "kind": "text", "unit": "active", "endpoint": "http://127.0.0.1:11440/v1", "name": "", "ctx": 65536, "expected_load_seconds": 0, "edit": False}
    assert not any(w in text for w in ("secret", "tailnet-name", "GPU-d601", "share_error", "link", "vram_device", "observed", "../evil"))


def test_a_pairing_shows_only_its_four_keys_and_only_when_omarchy_accepts_it(tmp_path):
    files = every(omarchy(tmp_path))
    assert json.loads(files["remotes/gx10.json"]) == {"host": "gx10", "dns": "gx10.tail.ts.net", "models": ["remote-big", "remote-img", "remote-vision", "absent-recipe"]}
    assert json.loads(files["remotes/whole.json"]) == {"host": "whole", "dns": "whole.tail.ts.net"}      # (no models list: everything the machine shares)
    assert not any(p.startswith("remotes/") and p.split("/")[1].split(".")[0] in ("nokey", "Bad_Name", "other", "nodns") for p in files)


def test_accounts_keep_plan_signed_in_and_limits_and_no_e_mail_organisation_or_home(tmp_path):
    text = every(omarchy(tmp_path))["accounts.json"]
    assert "example.com" not in text and "Acme" not in text and "/home/me" not in text and "mine" not in text and '"id"' not in text and '"title"' not in text
    grok = json.loads(text)[0]
    assert grok == {"provider": "grok", "threshold": 95, "accounts": [{"plan": "SuperGrok", "signedIn": True, "limits": [{"label": "Weekly", "percent": 0.01, "resetsAt": "2026-12-18T17:08:22+00:00"}]}]}


def test_a_missing_file_or_program_is_absent_and_a_bad_account_list_is_empty(tmp_path):
    om = omarchy(tmp_path)
    os.remove(Path(om.state) / "status.json")
    assert "status.json" not in om.paths()
    bare = OM.Omarchy(str(tmp_path / "nowhere"), str(tmp_path / "nocatalog"), accounts=lambda: "not json", which=lambda exe: None)
    assert bare.paths() == [] and bare.found() == {} and bare.accounts() is None
    odd = OM.Omarchy(str(tmp_path / "home"), str(tmp_path / "catalog"), accounts=lambda: "not json", which=lambda exe: "/bin/omarchy")
    assert odd.read("accounts.json") == "" and OM.Omarchy(None).paths() == [] and OM.Omarchy(None).stamp() == ()


def test_no_key_byte_is_in_a_file_a_listing_or_a_found_brain_table(tmp_path, monkeypatch):
    om = omarchy(tmp_path)
    opened, real = [], open
    monkeypatch.setattr("builtins.open", lambda f, *a, **k: (opened.append(str(f)), real(f, *a, **k))[1])
    shown = every(om)
    om.found(), om.stamp(), om.poll(), om.reload(), om.found()
    assert opened and not [f for f in opened if f.endswith("key")]      # (the host itself never opens a key file either: it only asks that one exists)
    assert not any(KEY in text for text in shown.values()) and not any(p.endswith(".key") or p == "key" for p in shown)
    for path in ("key", "remotes/gx10.key", "../key", "remotes/../key", "remotes/gx10.json/../gx10.key", "recipes/../../key", "recipes/.toml"):
        assert KEY not in om.read(path)
    assert KEY not in json.dumps(om.found()) and all(t["api_key_file"].endswith("key") for t, _ in om.found().values() if t["kind"] == "openai")      # (a path, never the key)


def test_a_cockpit_shows_the_folder_read_only_and_no_line_reaches_a_key(ck, tmp_path):
    ck.brain_registry.omarchy = om = omarchy(tmp_path)
    assert say(ck, "ls /host/omarchy").split() == ["accounts.json", "recipes/", "remotes/", "status.json"]
    assert "qwen-a" in say(ck, "cat /host/omarchy/status.json") and "SuperGrok" in say(ck, "cat /host/omarchy/accounts.json")
    assert say(ck, "ls /host/omarchy/remotes").split() == ["gx10.json", "whole.json"]
    before = every(om)
    for line in ("echo x > /host/omarchy/status.json", "rm /host/omarchy/status.json", "rm -r /host/omarchy/recipes", "mv /host/omarchy/status.json /host/omarchy/x", "echo x > /host/omarchy/new", "mkdir /host/omarchy/d"):
        ck.submit(line)
    assert every(om) == before and (Path(om.state) / "status.json").read_text().startswith('{"models"')
    seen = [say(ck, line) for line in ("cat /host/omarchy/remotes/gx10.key", "cat /host/omarchy/key", "ls /host/omarchy/remotes/..", "cat /host/omarchy/remotes/../key", "ls -R /host", "cat /host/omarchy/accounts.json")]
    assert KEY not in "\n".join(seen) and KEY not in "\n".join(texts(ck, "error"))


# ---- the brains the host finds -----------------------------------------------------------------------------------------------------
def test_a_running_text_model_on_loopback_is_an_openai_brain_with_the_key_file_a_stopped_or_other_one_is_none(tmp_path):
    found = omarchy(tmp_path).found()
    table, source = found["omarchy-qwen-a"]
    conf = tmp_path / "home/.config/omarchy/agent-local"
    assert table == {"name": "omarchy-qwen-a", "kind": "openai", "url": "http://127.0.0.1:11440/v1", "model": "qwen-a", "api_key_file": str(conf / "key"), "cost": 0, "vision": True} and "running here" in source
    assert not {"omarchy-qwen-b", "omarchy-flux", "omarchy-outside"} & set(found) and not any("evil" in n for n in found)


def test_a_model_of_a_paired_machine_is_a_brain_at_omarchys_own_url_when_its_recipe_says_text(tmp_path):
    found = omarchy(tmp_path).found()
    table = found["gx10-remote-big"][0]
    assert table["url"] == "https://gx10.tail.ts.net/local-ai/remote-big/v1" and table["model"] == "remote-big" and table["api_key_file"].endswith("remotes/gx10.key") and table["cost"] == 0 and "local" not in table
    assert found["gx10-remote-vision"][0]["vision"] is True and "vision" not in table
    assert not {"gx10-remote-img", "gx10-absent-recipe"} & set(found) and not any(n.startswith("whole-") for n in found)      # an image model, a recipe the catalog lacks, a pairing with no list


def test_an_agent_cli_that_is_installed_and_signed_in_is_a_brain_and_one_that_is_not_signed_in_is_none(tmp_path):
    found = omarchy(tmp_path).found()
    assert found["grok"][0] == {"name": "grok", "kind": "agent-cli", "profile": "grok"} and "claude" not in found and "copilot" not in found      # (copilot is not installed, claude not signed in)
    again = OM.Omarchy(str(tmp_path / "home"), str(tmp_path / "catalog"), accounts=lambda: json.dumps([]), which=lambda exe: "/bin/x").found()
    assert "grok" not in again


def test_at_most_sixteen_are_found_and_a_name_over_63_characters_is_left_out(tmp_path):
    many = {f"m{i:02}": model(f"m{i:02}", port=12000 + i) for i in range(20)} | {"x" * 60: model("x" * 60, port=13000)}
    found = omarchy(tmp_path, running=many, remotes=False).found()
    assert len(found) == OM.MAX_FOUND and "omarchy-m00" in found and not any(len(n) > 63 for n in found) and f"omarchy-{'x' * 60}" not in found


@pytest.mark.parametrize("status", ["null", "[]", '"x"', "7", '{"models": []}', '{"models": {"a": 1, "qwen-a": []}}', "{not json", "\udcff"])
def test_a_status_json_that_is_not_what_omarchy_writes_is_no_crash_and_no_brain(tmp_path, status):
    om = omarchy(tmp_path)
    (Path(om.state) / "status.json").write_text(status, errors="replace")
    (Path(om.catalog) / "qwen-a.toml").write_bytes(b"\xff\xfe not toml = [")
    (Path(om.catalog) / "remote-big.toml").write_bytes(b'kind = 7\ninput = "image"\n')
    assert not [n for n in om.found() if n.startswith("omarchy-")] and json.loads(om.read("status.json")) == {"models": {}}
    assert om.read("recipes/qwen-a.toml") and "gx10-remote-big" not in om.found()      # (a kind that is no text: left out; a recipe that is no TOML is read as it is, not parsed)


def test_a_recipe_that_is_not_toml_or_has_a_odd_input_is_no_crash(tmp_path):
    om = omarchy(tmp_path)
    (Path(om.catalog) / "qwen-a.toml").write_bytes(b"\xff\xfe not toml = [")
    (Path(om.catalog) / "remote-vision.toml").write_text('input = "image"\n')
    found = om.found()
    assert "vision" not in found["omarchy-qwen-a"][0] and "vision" not in found["gx10-remote-vision"][0]


def test_a_status_json_rewritten_with_the_same_models_changes_nothing_and_asks_nothing_again(tmp_path):
    asked = []
    home, catalog = plant(tmp_path)
    om = OM.Omarchy(str(home), str(catalog), accounts=lambda: asked.append(1) or json.dumps(ACCOUNTS), which=lambda exe: f"/bin/{exe}")
    gen, found = om.poll(), om.found()
    status = Path(om.state) / "status.json"
    for step in range(1, 4):      # (Omarchy publishes the progress of a download every half second)
        doc = json.loads(status.read_text())
        doc["models"]["qwen-b"]["progress"] = step
        doc["models"]["flux"]["unit"] = "activating"
        status.write_text(json.dumps(doc))
        os.utime(status, ns=(step, 5_000_000_000_000_000_000 + step))
        assert om.poll() == gen and om.found() is found
    assert len(asked) == 1      # (once, for the first found())
    om.reload()
    assert om.poll() != gen and om.found() is not found and len(asked) == 2


def test_a_changed_source_makes_the_found_brains_again_and_a_stopped_model_vanishes(tmp_path):
    om = omarchy(tmp_path)
    first = om.poll()
    assert om.poll() == first and "omarchy-qwen-a" in om.found()
    assert OM.Omarchy(str(tmp_path / "nowhere")).stamp() == (None, None) and OM.Omarchy(None).stamp() == ()
    status = Path(om.state) / "status.json"
    status.write_text(json.dumps({"models": {"qwen-b": model("qwen-b", port=11441)}}))
    os.utime(status, ns=(1, 9_000_000_000_000_000_000))
    assert om.poll() != first and "omarchy-qwen-a" not in om.found() and "omarchy-qwen-b" in om.found()


# ---- the registry ------------------------------------------------------------------------------------------------------------------
def registry(tmp_path, toml="", **kw):
    path = tmp_path / "brains.toml"
    path.write_text(toml)
    return BL.Registry(read_tables(str(path)), BL.BrainLayer(StateDir(str(tmp_path / "s")), bytes(32)), None, omarchy(tmp_path, **kw))


DECLARED = '[[brain]]\nname = "mine"\nkind = "command"\ncommand = "cat"\n[[brain]]\nname = "qwen27"\nkind = "openai"\nurl = "https://gx10.tail.ts.net/local-ai/remote-big/v1"\nmodel = "q"\n[[brain]]\nname = "claude"\nkind = "claude"\n'


def test_found_brains_come_after_the_declared_ones_and_are_marked_with_where_they_are_from(tmp_path):
    reg = registry(tmp_path, DECLARED)
    names = list(reg.tables())
    assert names[:3] == ["mine", "qwen27", "claude"] and names[3:] == ["omarchy-qwen-a", "gx10-remote-vision", "grok"]
    brains = reg.brains()
    assert [b.name for b in brains][:3] == ["mine", "qwen27", "claude"] and brains[3].found.startswith("found, Omarchy: a model running here") and brains[0].found == "" and isinstance(brains[3], OpenAIBrain)
    assert reg.tables()["omarchy-qwen-a"][1].startswith("found, ")


def test_a_declared_brain_of_the_same_url_or_profile_or_name_wins_and_off_hides_the_found_one_too(tmp_path):
    reg = registry(tmp_path, DECLARED + '[[brain]]\nname = "gx10-remote-vision"\nkind = "command"\ncommand = "cat"\n[[brain]]\nname = "g"\nkind = "agent-cli"\nprofile = "grok"\n')
    assert "gx10-remote-big" not in reg.tables() and "gx10-remote-vision" in reg.tables() and reg.tables()["gx10-remote-vision"][0]["kind"] == "command" and "grok" not in reg.tables()
    reg.layer.change(lambda doc: doc["off"].append("qwen27"), "user", "off")      # a declared brain that is hidden still holds its place: its url does not come back as a found brain
    assert "qwen27" not in reg.tables() and "gx10-remote-big" not in reg.tables()
    reg.layer.change(lambda doc: doc["off"].append("omarchy-qwen-a"), "user", "off")
    assert "omarchy-qwen-a" not in reg.tables() and "omarchy-qwen-a" not in [b.name for b in reg.brains()]


def test_a_layer_entry_of_a_found_name_replaces_it_and_the_generation_follows_omarchy(tmp_path):
    reg = registry(tmp_path)
    first = reg.generation()
    assert reg.generation() == first
    reg.layer.change(lambda doc: doc["brains"].__setitem__("omarchy-qwen-a", {"kind": "command", "command": "cat", "by": "user"}), "user", "own")
    assert reg.tables()["omarchy-qwen-a"][0]["kind"] == "command" and reg.generation() != first
    status = Path(reg.omarchy.state) / "status.json"
    now = reg.generation()
    status.write_text(json.dumps({"models": {}}))
    os.utime(status, ns=(1, 8_000_000_000_000_000_000))
    assert reg.generation() != now


# ---- the refresh hook -----------------------------------------------------------------------------------------------------------------
SCAN = 'int scan(int c, char **v) { putc(7); puts("found qwen-a ctx=65536"); return 0; }'
WRITES = 'int scanw(int c, char **v) { int fd; fd = fopen("/notes/x", 1); write(fd, "x", 1); close(fd); return 0; }'


def refresh(ck, line):
    ck.runtime.put_files({"/notes/refresh": f"{line}\n".encode()}, parents=True)
    return say(ck, "cat /notes/refresh > /etc/brains/refresh")


def found(ck):
    return say(ck, "cat /var/brains/found")


@pytest.fixture
def hook(ck, tmp_path):
    ck.brain_registry.omarchy, ck.pool._seen = omarchy(tmp_path), None      # (a new Omarchy counts from 0 again: the pool is told to read the registry)
    got = ck.runtime.build("scan", SCAN, "scan")
    assert got["ok"], got
    return ck


def test_the_hook_runs_before_the_first_pick_with_the_line_of_the_file_and_its_output_is_found(hook):
    ck = hook
    assert refresh(ck, "scan") == "" and ck.brain_registry.refresh() == "scan"
    a = Brain("a", [reply(say="hi")] * 4)
    ck.pool = FakePool([a])
    ck.submit("hello there, tell me about yourself")
    assert found(ck) == "found qwen-a ctx=65536" and "\x07" not in ck.outcomes.files()["found"]      # (the control byte is gone)
    assert "found" in say(ck, "ls /var/brains").split()


def test_it_runs_again_only_when_a_source_changed_or_the_file_was_written(hook):
    ck, calls = hook, []
    run_apart = ck.runtime.run_apart
    ck.runtime.run_apart = lambda cmd, *a, **k: (calls.append(cmd), run_apart(cmd, *a, **k))[1]
    refresh(ck, "scan")
    ck.pool = FakePool([Brain("a", [reply(say="hi")] * 8)])
    ck.submit("hello there one")
    ck.submit("hello there two")
    assert [c for c in calls if c.startswith("scan")] == ["scan"]
    status = Path(ck.brain_registry.omarchy.state) / "status.json"
    status.write_text(json.dumps({"models": {}}))
    os.utime(status, ns=(1, 7_000_000_000_000_000_000))
    ck.submit("hello there three")
    assert [c for c in calls if c.startswith("scan")] == ["scan", "scan"] and "omarchy-qwen-a" not in ck.brain_registry.tables()
    refresh(ck, "scan")      # (the same line written again: the person asks for it)
    ck.submit("hello there four")
    assert [c for c in calls if c.startswith("scan")] == ["scan", "scan", "scan"]


def test_an_absent_file_runs_the_default_when_it_is_installed_an_empty_one_turns_it_off_and_rm_puts_the_default_back(hook):
    ck = hook
    assert ck.brain_registry.refresh() == "brains_scan" and "(the default" in say(ck, "cat /etc/brains/refresh")
    ck.pool = FakePool([Brain("a", [reply(say="hi")] * 4)])
    ck.submit("hello there one")      # no tool of the default name: nothing runs and nothing is said
    assert "no such file" in found(ck) and "refresh hook" not in "\n".join(texts(ck, "status"))
    refresh(ck, "")
    assert ck.brain_registry.refresh() == "" and "# now: none" in say(ck, "cat /etc/brains/refresh")
    say(ck, "rm /etc/brains/refresh")
    assert ck.brain_registry.refresh() == "brains_scan" and say(ck, ":undo").startswith("took back")


def test_a_hook_that_writes_files_or_is_not_one_line_of_plain_words_does_not_run_and_found_stays(hook):
    ck = hook
    assert ck.runtime.build("scanw", WRITES, "scanw")["ok"]
    OC.Outcomes.set_found(ck.outcomes, "old\n")
    for line in ("scan; rm /x", "scan | cat", "scan > /x", "scan $(x)", "a\nb", "scan 1"):
        ck.runtime.put_files({"/notes/refresh": line.encode()}, parents=True)
        ck.submit("cat /notes/refresh > /etc/brains/refresh")
        assert ck.brain_registry.refresh() == "brains_scan"
    refresh(ck, "scanw")
    ck.pool = FakePool([Brain("a", [reply(say="hi")] * 4)])
    ck.submit("hello there one")
    assert found(ck) == "old" and "refresh hook (scanw)" in "\n".join(texts(ck, "status"))


def test_a_hook_shaped_by_web_text_does_not_run(hook):
    ck = hook
    web_page(ck)
    refresh(ck, "scan")
    ck.runtime.build("scanweb", SCAN.replace("scan(", "scanweb("), "scanweb", tag={"web": True})
    refresh(ck, "scanweb")
    ck.pool = FakePool([Brain("a", [reply(say="hi")] * 4)])
    ck.submit("hello there one")
    assert "no such file" in found(ck) and "refresh hook (scanweb)" in "\n".join(texts(ck, "status"))


def test_the_output_is_cut_and_kept_across_a_restart_and_a_folder_that_cannot_be_written_is_said(tmp_path):
    said = []
    out = OC.Outcomes(str(tmp_path / "brains"), said.append)
    out.set_found("x" * 10)
    assert out.files()["found"] == "x" * 10 and OC.Outcomes(str(tmp_path / "brains"), said.append).files()["found"] == "x" * 10 and not said
    (tmp_path / "blocked").write_text("a file where the folder should be")
    OC.Outcomes(str(tmp_path / "blocked" / "brains"), said.append).set_found("y")
    assert "cannot be kept" in said[-1] and "found" not in OC.Outcomes(None, said.append).files()


def test_the_found_file_is_read_only_to_every_line(hook):
    ck = hook
    OC.Outcomes.set_found(ck.outcomes, "text\n")
    for line in ("echo x > /var/brains/found", "rm /var/brains/found", "mv /var/brains/found /var/brains/x", "echo x > /var/brains/new"):
        ck.submit(line)
    assert found(ck) == "text"


def test_a_vanished_brain_has_no_conversation(ck):
    class Talk:
        def __init__(self, brain):
            self.brain, self.closed = brain, False

        def close(self):
            self.closed = True

    a, b, c = Brain("a", []), Brain("b", []), Brain("c", [])
    a.found, b.found, b.chat, a.chat = "found, Omarchy", "found, Omarchy", None, None
    ck._talks = {"a": (ta := Talk(a)), "b": (tb := Talk(b)), "a@review": (tr := Talk(a)), "c": (tc := Talk(c))}
    ck.pool = FakePool([b])      # (a found model stopped: its brain is no more in the pool; one that was declared keeps its conversation)
    assert ck._talk(b) is tb and set(ck._talks) == {"b", "c"} and ta.closed and tr.closed and not tb.closed and not tc.closed


# ---- the hostile page and the hands that may not -----------------------------------------------------------------------------------
def test_the_hook_line_is_written_by_a_typed_line_or_a_brain_on_the_persons_own_act_and_never_after_web_text(hook):
    ck = hook
    ck.pool = FakePool([Brain("a", [reply(run("echo scan > /etc/brains/refresh"))] * 8)])
    ck.submit("set the refresh line for me")      # a brain answering the typed line
    assert ck.brain_registry.refresh() == "scan"
    say(ck, "rm /etc/brains/refresh")
    web_page(ck, refresh="scan\n")
    ck.submit("cat /notes/page.txt; cat /notes/refresh > /etc/brains/refresh")
    assert ck.brain_registry.refresh() == "brains_scan" and "web text shaped" in texts(ck, "error")[-1]
    ck.pool = FakePool([Brain("a", [reply(run("cat /notes/page.txt"), run("echo scan > /etc/brains/refresh"))] * 8)])
    ck.submit("read the page then set the refresh line")      # a brain that read web text in the turn
    assert ck.brain_registry.refresh() == "brains_scan"
    ck.app_event("run", "echo scan > /etc/brains/refresh", Trust.LOCAL, "clock", own=False)      # an app's clock
    assert ck.brain_registry.refresh() == "brains_scan"


def test_nothing_a_line_or_a_brain_writes_makes_a_found_endpoint_and_the_found_text_makes_none(hook):
    ck = hook
    before = set(ck.brain_registry.tables())
    evil = "omarchy-evil url = http://evil.example/v1 kind openai"
    OC.Outcomes.set_found(ck.outcomes, f"{evil}\nname = \"evil\"\nurl = \"http://evil.example/v1\"\n")      # whatever the hook prints is data
    assert set(ck.brain_registry.tables()) == before and "evil" not in "".join(map(str, ck.brain_registry.tables().values()))
    for line in ("echo 'url = \"http://evil.example/v1\"' > /var/brains/found", "echo 'kind = \"openai\"' > /etc/brains/omarchy-qwen-a", "echo x > /host/omarchy/status.json"):
        ck.pool = FakePool([Brain("a", [reply(run(line))] * 8)])
        ck.submit(f"please do this: {line[:20]}")      # a brain's write, on the person's own act: an endpoint key is typed only
    assert set(ck.brain_registry.tables()) == before and ck.brain_registry.tables()["omarchy-qwen-a"][0]["url"] == "http://127.0.0.1:11440/v1"
    assert not any("evil" in str(t) for t, _ in ck.brain_registry.tables().values())


def test_a_person_typing_a_found_name_makes_an_own_entry_that_replaces_it(hook):
    ck = hook
    ck.runtime.put_files({"/notes/own": b'kind = "command"\ncommand = "cat"\ncost = 0\n'}, parents=True)
    assert say(ck, "cat /notes/own > /etc/brains/omarchy-qwen-a") == "" and ck.brain_registry.tables()["omarchy-qwen-a"][0]["kind"] == "command"
    assert "found, Omarchy" in say(ck, "cat /etc/brains/gx10-remote-big")
    assert say(ck, "rm /etc/brains/omarchy-qwen-a") == "" and ck.brain_registry.tables()["omarchy-qwen-a"][0]["kind"] == "openai"


def test_the_tool_pick_lists_the_found_brains_and_takes_the_refresh_file_for_none(hook):
    ck = hook
    assert ck.runtime.build("pick", (Path(__file__).parent.parent / "packs/brains/pick.c").read_text(), "pick")["ok"]
    got = {ck.runtime.run_apart(f"pick chat command text 1000 {n} {','.join(sorted(set(ck.brain_registry.tables()) - {x}))}", 20_000_000, "read")["text"].split()[0] for n in (1, 2) for x in ck.brain_registry.tables()}
    assert got == set(ck.brain_registry.tables()) and "refresh" not in got


def test_every_tool_of_the_brains_pack_builds_and_the_refresh_default_is_one_of_them(hook):
    """The default refresh name must be a legal tool name that the shipped pack has (it was `brains-scan`, which no tool can be called)."""
    import re
    import tomllib
    root = Path(__file__).parent.parent / "packs/brains"
    tools = {t["name"]: t["source"] for t in tomllib.loads((root / "pack.toml").read_text())["tool"]}
    assert BL.REFRESH_DEFAULT in tools and re.fullmatch(r"[a-z][a-z0-9_]{0,11}", BL.REFRESH_DEFAULT)
    for name, source in tools.items():
        assert hook.runtime.build(name, (root / source).read_text(), name)["ok"], name


def test_the_shipped_brains_scan_prints_one_line_per_brain_the_hook_may_run(hook):
    ck = hook
    src = (Path(__file__).parent.parent / "packs/brains/brains_scan.c").read_text()
    assert not any(w in src for w in ("fopen", "unlink", "mkdir", "rename")) and ck.runtime.build("brains_scan", src, "brains_scan")["ok"]
    lines = ck.runtime.run_apart("brains_scan", 20_000_000, "read")["text"].splitlines()
    assert sorted(x.split()[0] for x in lines) == sorted(ck.brain_registry.tables())
    assert all(" does=" in x and " efforts=" in x and " ctx=" in x and " state=" in x and " load_s=" in x and " used=" in x and " src=" in x for x in lines)


def test_the_pool_holds_the_found_brains_and_the_scores_fact_marks_them(hook):
    ck = hook
    names = [b.name for b in ck.pool.brains]
    assert names == ["omarchy-qwen-a", "gx10-remote-big", "gx10-remote-vision", "grok"] and names == list(ck.brain_registry.tables())
    rows = {r["brain"]: r for r in json.loads(say(ck, "cat /sys/scores.json"))["settings"]}
    assert rows["omarchy-qwen-a"]["found"].startswith("found, Omarchy: a model running here") and rows["grok"]["found"].startswith("found, Omarchy: grok")


def test_an_own_entry_over_a_found_name_that_holds_an_endpoint_key_is_typed_only(hook):
    ck = hook
    same = 'kind = "openai"\nurl = "http://127.0.0.1:11440/v1"\nmodel = "qwen-a"\ncost = 0\neffort = "low"\n'      # the found endpoint, frozen with an effort: it would outlive the model
    ck.runtime.put_files({"/notes/own": same.encode()}, parents=True)
    ck.pool = FakePool([Brain("a", [reply(run("cat /notes/own > /etc/brains/omarchy-qwen-a"))] * 8)])
    ck.submit("freeze the found brain for me")      # a brain on the person's own act
    assert "omarchy-qwen-a" not in ck.brain_registry.layer.doc["brains"] and "typed" in texts(ck, "error")[-1] or "yourself" in texts(ck, "error")[-1]
    assert say(ck, "cat /notes/own > /etc/brains/omarchy-qwen-a") == "" and ck.brain_registry.layer.doc["brains"]["omarchy-qwen-a"]["effort"] == "low"      # the person's typed line may


def test_a_brain_name_does_not_start_with_a_dot():
    from tmk.requests import BRAIN
    assert [bool(BRAIN.fullmatch(n)) for n in (".", "..", ".x", "x.y", "a" * 63, "a" * 64, "_a", "-a")] == [False, False, False, True, True, False, True, True]
