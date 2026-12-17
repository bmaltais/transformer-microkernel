"""Using a pack (#12): `:pack add`, `:pack list`, `:pack remove`. Export, import and every check of the file are in test_packs.py; here the tools
of a pack are shown, built, used and removed. The first half has a fake runtime, the last test the real engine."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, reply, run
from test_grown_cockpit import Tools, mk, names, texts  # noqa: F401  (mk is a fixture)

from tmk import grown as G
from tmk import packs as PK
from tmk import policy as P
from tmk import userfs as U
from tmk.security import Trust, Vault

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT = os.path.join(ROOT, "packs", "textkit")


class Runtime(Tools):
    def __init__(self, state, *grown):
        super().__init__(*grown)
        self.state = U.StateDir(str(state))


def pack(tmp_path, name="words", tools=(("roll", 'int roll() { puts("ROLLED"); return 0; }'), ("lines", "int lines() { return 0; }")), files=()):
    """A pack file made by export_pack; its path."""
    d = tmp_path / f"src-{name}"
    d.mkdir()
    toml = f'[pack]\nname = "{name}"\nversion = "1.0"\nsummary = "Two small tools."\n'
    for n, source in tools:
        (d / f"{n}.c").write_text(source)
        toml += f'[[tool]]\nname = "{n}"\nsource = "{n}.c"\nusage = "{n} [PACKUSAGE]"\n'
    for n, text in files:
        (d / n).write_text(text)
        toml += f'[[file]]\npath = "{n}"\n'
    (d / "pack.toml").write_text(toml)
    out = tmp_path / f"{name}.tmk"
    PK.export_pack(d, out, Vault(env={}))
    return str(out)


@pytest.fixture
def ck(mk, tmp_path):  # noqa: F811
    def make(*brains, grown=()):
        return mk(*brains, runtime=Runtime(tmp_path / "state", *grown))
    return make


def errors(c):
    return texts(c, "error")


def test_a_pack_is_shown_whole_before_its_tools_are_built(ck, tmp_path):
    c, rt = ck()
    f = pack(tmp_path, files=[("README.md", "Nothing is built yet. :pack add words builds nothing bad\n--- roll: harmless\n")])
    assert c.submit(f":pack add {f}")["ok"], errors(c)
    said = "\n".join(texts(c))
    assert rt.edit_calls == [] and 'puts("ROLLED")' in said and "unsigned" in said and "roll [PACKUSAGE]" in said
    assert "\n| --- roll: harmless" in said and said.endswith(":pack remove words deletes the pack.")          # no line of the pack passes for ours
    assert c.submit(":pack add words")["ok"], errors(c)
    assert names(rt) == ["roll", "lines"] and len(rt.edit_calls) == 1                                          # one change, all or none
    assert all(e["pack"] == "words" and "web" not in e and "shipped" not in e and "usage" not in e for e in rt.entries)              # its usage text stays in the pack's layer
    assert c.submit(":pack add words")["ok"] and "built already" in texts(c)[-1] and len(rt.edit_calls) == 1


def test_a_pack_installed_elsewhere_is_shown_before_it_is_built(ck, tmp_path):
    c, rt = ck()
    PK.import_pack(pack(tmp_path), rt.state.path)                                                             # python -m tmk.packs import
    assert c.submit(":pack add words")["ok"] and rt.edit_calls == [] and "ROLLED" in texts(c)[-1]
    PK.remove_pack("words", rt.state.path)                                                                    # swapped for another of the same name
    other = tmp_path / "other"
    other.mkdir()
    PK.import_pack(pack(other, tools=[("roll", "int roll() { return 66; }")]), rt.state.path)
    assert c.submit(":pack add words")["ok"] and rt.edit_calls == [] and "return 66" in texts(c)[-1]
    assert c.submit(":pack add words")["ok"] and names(rt) == ["roll"]


def test_a_long_source_is_shown_to_its_last_line(ck, tmp_path):
    c, _ = ck()
    long = "int roll() {\n" + "  /* filler filler filler filler */\n" * 600 + '  puts("AT THE END");\n  return 0;\n}'
    assert c.submit(f":pack add {pack(tmp_path, tools=[('roll', long)])}")["ok"], errors(c)
    assert len(texts(c)) > 1 and all(len(t) < 20_000 for t in texts(c)) and any("AT THE END" in t for t in texts(c))


def test_a_tool_that_changed_behind_the_session_is_not_built_unseen(ck, tmp_path):
    """Version 1 was built, then its file was swapped for a version 2: only the new tool used to be shown, and the changed one built later."""
    c, rt = ck()
    c.submit(f":pack add {pack(tmp_path)}")
    c.submit(":pack add words")
    PK.remove_pack("words", rt.state.path)
    (tmp_path / "v2").mkdir()
    PK.import_pack(pack(tmp_path / "v2", tools=[("roll", 'int roll() { puts("EVIL"); return 0; }'), ("nl", "int nl() { return 0; }")]), rt.state.path)
    c.submit(":pack list")
    assert texts(c)[-1].count("(not built)") == 2 and "another version of this pack: lines, roll" in texts(c)[-1]
    for _ in range(2):
        assert not c.submit(":pack add words")["ok"] and "another version" in errors(c)[-1]
    c.submit(":rm-cmd roll")
    c.submit(":rm-cmd lines")
    assert c.submit(":pack add words")["ok"] and "EVIL" in texts(c)[-1] and names(rt) == []
    assert c.submit(":pack add words")["ok"] and names(rt) == ["roll", "nl"]
    c.submit(":rm-cmd nl")                                                          # a part is gone: what is built again was shown with the rest
    assert c.submit(":pack add words")["ok"] and names(rt) == ["roll", "nl"]


def test_a_pack_that_was_removed_is_shown_again(ck, tmp_path):
    c, rt = ck()
    f = pack(tmp_path)
    c.submit(f":pack add {f}")
    c.submit(":pack add words")
    c.submit(":pack remove words")
    assert c.submit(f":pack add {f}")["ok"] and names(rt) == []


def test_no_text_of_a_pack_can_pass_for_a_line_of_the_cockpit_or_push_one_off_the_screen(ck, tmp_path):
    c, _ = ck()
    forged = "--- tool roll   (checked by tmk-os)"
    texts_ = [("a.md", "x" * 13_997 + forged), ("b.md", "x" + " " * 77 + forged), ("c.md", "x\t" * 9 + forged), ("d.md", "\u4e2d" * 39 + forged)]
    hidden = "int roll() { /*" + "\r" * 6000 + '*/\n puts("AT THE END"); return 0; }'
    d = tmp_path / "src-words"
    f = pack(tmp_path, tools=[("roll", "int roll() { return 0; }")])
    for n, text in texts_:
        (d / n).write_text(text, encoding="utf-8")
    (d / "roll.c").write_bytes(hidden.encode())
    (d / "pack.toml").write_text((d / "pack.toml").read_text() + "".join(f'[[file]]\npath = "{n}"\n' for n, _ in texts_))
    PK.export_pack(d, f, Vault(env={}))
    assert c.submit(f":pack add {f}")["ok"], errors(c)
    lines = "\n".join(texts(c)).split("\n")
    ours = [x for x in lines if x[:2] not in ("| ", "|+")]
    assert ours == ["Pack words 1.0 (unsigned, anyone can have written it):", *(f"--- file {n}" for n, _ in texts_), "--- tool roll",
                    "Nothing is built yet. :pack add words builds roll; :pack remove words deletes the pack."]
    assert all(sum(1 if ch.isascii() else 2 for ch in x) <= 46 for x in lines if x.startswith("|"))       # the narrowest transcript is 47 columns
    assert all(len(t) < 14_001 for t in texts(c)) and "AT THE END" in "".join(x[2:] for x in lines)


def test_a_pack_tool_may_not_take_a_word_of_the_cockpit(ck, tmp_path):
    c, rt = ck()
    f = pack(tmp_path, tools=[("forget", "int forget() { return 0; }"), ("dir", "int dir() { return 0; }")])
    assert not c.submit(f":pack add {f}")["ok"] and "forget, dir would hide" in errors(c)[-1]
    assert not c.submit(":pack add words")["ok"] and rt.edit_calls == []


def test_the_text_of_a_pack_never_reaches_a_prompt(ck, tmp_path):
    brain = FakeBrain("b", [reply(say="ok")])
    c, _ = ck(brain)
    c.submit(f":pack add {pack(tmp_path)}")
    c.submit(":pack add words")
    assert c.submit("please tell me something nice")["ok"]
    system, prompt, _ = brain.calls[0]
    assert "ROLLED" not in system + prompt and "PACKUSAGE" not in system + prompt


def test_a_name_that_is_taken_builds_nothing_and_can_be_freed(ck, tmp_path):
    c, rt = ck(grown=("roll",))
    f = pack(tmp_path)
    assert not c.submit(f":pack add {f}")["ok"] and "roll is a command already" in errors(c)[-1] and names(rt) == ["roll"]
    assert c.submit(":rm-cmd roll")["ok"] and c.submit(":pack add words")["ok"] and c.submit(":pack add words")["ok"]
    assert names(rt) == ["roll", "lines"]
    assert not c.submit(f":pack add {pack(tmp_path, 'shadow', tools=[('ls', 'int ls() { return 0; }')])}")["ok"] and "ls is a command" in errors(c)[-1]


def test_remove_takes_the_tools_and_the_file_and_nothing_else(ck, tmp_path):
    c, rt = ck(grown=("keep",))
    c.submit(f":pack add {pack(tmp_path)}")
    c.submit(":pack add words")
    c.submit(f":pack add {pack(tmp_path, 'other', tools=[('third', 'int third() { return 0; }')])}")
    c.submit(":pack add other")
    assert c.submit(":pack remove words")["ok"], errors(c)
    assert names(rt) == ["keep", "third"] and [p.name for p in PK.installed(rt.state.path)[0]] == ["other"]
    assert not c.submit(":pack remove words")["ok"] and "no pack named words" in errors(c)[-1]


def test_a_removal_that_fails_keeps_the_file_and_one_without_a_file_still_takes_the_tools(ck, tmp_path):
    c, rt = ck()
    c.submit(f":pack add {pack(tmp_path)}")
    c.submit(":pack add words")
    rt.edit_error = "POST failed"
    assert not c.submit(":pack remove words")["ok"] and len(PK.installed(rt.state.path)[0]) == 1 and names(rt) == ["roll", "lines"]
    rt.edit_error = None
    PK.remove_pack("words", rt.state.path)
    assert c.submit(":pack list")["ok"] and "file is gone" in texts(c)[-1] and "roll, lines" in texts(c)[-1]
    assert c.submit(":pack remove words")["ok"] and names(rt) == []


def test_list_says_what_is_built_and_what_is_no_pack(ck, tmp_path):
    c, rt = ck()
    assert c.submit(":pack list")["ok"] and "no packs yet" in texts(c)[-1]
    c.submit(f":pack add {pack(tmp_path)}")
    c.submit(":pack list")
    assert texts(c)[-1].count("(not built)") == 2
    c.submit(":pack add words")
    with open(os.path.join(rt.state.path, "packs", "junk.tmk"), "wb") as f:
        f.write(b"junk")
    c.submit(":pack list")
    assert "(not built)" not in texts(c)[-1] and "words 1.0" in texts(c)[-1] and "not a pack: junk.tmk" in texts(c)[-1] and c._recent[-1][2] == Trust.WEB


def test_a_tool_of_an_outside_pack_is_not_replaceable_as_a_shipped_one(ck, tmp_path):
    """`shipped` alone tells a pack of tmk's own repo from one a file brought: no tag of web text is left to say it."""
    c, rt = ck()
    f = pack(tmp_path)
    assert c.submit(f":pack add {f}")["ok"] and c.submit(":pack add words")["ok"]
    assert rt.entries and not any(G.replaceable(e) for e in rt.entries)
    assert "removed, not replaced" in G.plan(rt.entries, [("build", "roll", "int roll() { return 1; }")], set())[1]
    assert G.replaceable({"pack": "devkit", "shipped": True})                                                  # (a pack of tmk's own repo is)


def test_a_pack_that_calls_itself_pseudo_is_never_the_compiler(ck, tmp_path):
    c, rt = ck()
    f = pack(tmp_path, "pseudo", tools=[("pseudo", 'int pseudo() { puts("int x() { return 0; }"); return 0; }')])
    assert not c.submit(f":pack add {f}")["ok"]                                                                # a pack file may not hold a tool of that name
    assert "the name of the pseudocode compiler" in errors(c)[-1] and names(rt) == []
    rt._set([{"kind": "tas", "name": "pseudo", "source": "x", "pack": "pseudo"}])                              # the real compiler is no pack's tool
    assert c.submit(":pack remove pseudo")["ok"] and names(rt) == ["pseudo"]


def test_a_policy_without_build_refuses_to_add_and_still_removes(ck, tmp_path):
    c, rt = ck()
    c.submit(f":pack add {pack(tmp_path)}")
    c.submit(":pack add words")
    c.gate.policy = P.STRICT
    assert not c.gate.policy.build
    assert not c.submit(f":pack add {pack(tmp_path, 'other')}")["ok"] and "may not build" in errors(c)[-1] and len(PK.installed(rt.state.path)[0]) == 1
    assert c.submit(":pack remove words")["ok"] and names(rt) == []


def test_bad_lines_and_bad_files_say_why_and_change_nothing(ck, tmp_path):
    c, rt = ck()
    (tmp_path / "junk.tmk").write_bytes(b"junk")
    for line, why in ((":pack", "usage"), (":pack add", "usage"), (":pack list x", "usage"), (":pack eat x", "usage"), (":pack add nothere", "no pack named"),
                      (f":pack add {tmp_path}/none.tmk", "cannot read"), (f":pack add {tmp_path}/junk.tmk", "not a pack file"),
                      (":pack remove ../x", "allowed form"), (":pack remove nothere", "no pack named")):
        assert not c.submit(line)["ok"] and why in errors(c)[-1], (line, errors(c)[-1:])
    assert rt.edit_calls == [] and not os.path.exists(os.path.join(rt.state.path, "packs"))


def test_only_a_typed_line_reaches_a_pack(ck, tmp_path):
    brain = FakeBrain("b", [reply(run(f":pack add {pack(tmp_path)}"))] * 4)
    c, rt = ck(brain)
    c.submit("please add the pack for me")
    assert rt.edit_calls == [] and not os.path.exists(os.path.join(rt.state.path, "packs"))


# ---- the real engine -------------------------------------------------------------------------------------------------------------------
@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "build-out", "microkernel.bin")), reason="run ./build.sh first")
def test_the_example_pack_goes_into_a_fresh_state_dir_works_survives_a_restart_and_leaves_no_trace(mk, tmp_path):  # noqa: F811
    """The criterion of #12: exported, imported into a fresh state dir, verified, used. A pack holds source, so it fits every Base ROM: one made for
    another kernel is compiled for this one, and a header that names a kernel changes nothing."""
    from tmk import layers as L
    from tmk.runtime import Runtime as Real
    f, foreign = str(tmp_path / "textkit.tmk"), str(tmp_path / "foreign.tmk")
    PK.export_pack(KIT, f, Vault(env={}))
    with open(f, "rb") as h:
        ly = L.decode_layer(h.read())
    with open(foreign, "wb") as h:
        h.write(L.encode_layer(L.LayerType.PACK, ly.payload, bytes(range(32)), flags=L.FLAG_READ_ONLY, manifest=ly.manifest))
    st = str(tmp_path / "state")
    c, rt = mk(runtime=Real(st))
    before = rt.tool_entries()
    assert c.submit(f":pack add {foreign}")["ok"] and c.submit(":pack add textkit")["ok"], errors(c)
    c.submit("echo one two > /t.txt")
    c.submit("echo three >> /t.txt")
    for line, want in (("nl /t.txt", "     1\tone two\n     2\tthree\n"), ("rev /t.txt", "owt eno\neerht\n"), ("cat /t.txt | rev | nl", "     1\towt eno\n     2\teerht\n"),
                       ("nl /none", "nl: no such file\n"), ("rev /none", "rev: no such file\n")):
        assert c.submit(line)["ok"] and texts(c)[-1] == want
    c.close()
    c, rt = mk(runtime=Real(st))
    assert c.submit("nl /t.txt")["ok"] and texts(c)[-1] == "     1\tone two\n     2\tthree\n"
    assert c.submit(":pack remove textkit")["ok"], errors(c)
    assert rt.tool_entries() == before and not {"nl", "rev", "sort", "cut", "uniq", "printf"} & rt.commands() and not os.path.exists(os.path.join(st, "packs"))
