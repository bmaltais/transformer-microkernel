"""tmk/packs.py: export and import of packs, both ends hostile. No engine: a pack is source text in a TMK2 file, and nothing here runs it.

Secrets are fake and put together at run time."""
import dataclasses
import hashlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import packs as P
from tmk.layers import (
    FLAG_MANIFEST,
    FLAG_PRIVATE,
    FLAG_READ_ONLY,
    LayerType,
    decode_layer,
    encode_layer,
)
from tmk.manifest import (
    Capability,
    Change,
    ManifestError,
    advance,
    body_digest,
    describe,
)
from tmk.security import Trust, Vault

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GHP = "ghp_" + "A1b2" * 9
PW = "hunter2" + "xyz"
SRC = "int roll(int argc, char **argv) {\n  puts(\"ok\");\n  return 0;\n}\n"
TOML = """[pack]
name = "wordtools"
version = "1.0"
summary = "Two small word tools."

[[tool]]
name = "roll"
source = "roll.c"
usage = "roll [n]"

[[tool]]
name = "lines"
source = "tools/lines.c"

[[file]]
path = "README.md"
"""


def vault():
    return Vault(env={})


@pytest.fixture
def src(tmp_path):
    d = tmp_path / "src"
    (d / "tools").mkdir(parents=True)
    (d / "pack.toml").write_text(TOML)
    (d / "roll.c").write_text(SRC)
    (d / "tools" / "lines.c").write_text(SRC.replace("roll", "lines"))
    (d / "README.md").write_text("# wordtools\nTwo tools.\n")
    return d


@pytest.fixture
def state(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    (d / "user-fs.tmk").write_bytes(b"precious")
    return d


def export(src, tmp_path, name="out.tmk"):
    out = tmp_path / name
    P.export_pack(str(src), str(out), vault())
    return out


def tree(path):
    """Every entry under path with its mode and a hash of its bytes: two equal trees are byte-identical."""
    out = {}
    for d, dirs, files in os.walk(path):
        for n in dirs + files:
            p = os.path.join(d, n)
            out[os.path.relpath(p, path)] = (stat.S_IMODE(os.lstat(p).st_mode), hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() if os.path.isfile(p) else "dir")
    return out


def good():
    return {"format": 1, "name": "wordtools", "version": "1.0", "summary": "Two small word tools.",
            "tools": [{"name": "roll", "usage": "roll [n]", "source": SRC}, {"name": "lines", "usage": "lines", "source": SRC}],
            "files": [{"path": "README.md", "text": "hello\n"}]}


def raw_pack(body=None, *, caps="from-body", summary=None, flags=FLAG_READ_ONLY, layer_type=LayerType.PACK, manifest=True, digest=None):
    """A pack file built by hand, to be as wrong as a test wants: the body, what the manifest says, the layer type and flags."""
    body = json.dumps(good() if body is None else body, sort_keys=True, separators=(",", ":")).encode() if not isinstance(body, bytes) else body
    if not manifest:
        return encode_layer(layer_type, body, bytes(32), flags=flags)
    if caps == "from-body":
        try:
            caps = tuple(Capability("command", t["name"], t["usage"]) for t in json.loads(body)["tools"])
        except (ValueError, KeyError, TypeError, RecursionError):
            caps = ()
    m = advance(None, body, Change("host", "built by a test", summary or "Two small word tools.", tuple(caps)))
    if digest:
        m = dataclasses.replace(m, body=digest)
    return encode_layer(layer_type, body, bytes(32), flags=flags, manifest=m.encode())


def do_import(tmp_path, state, data, name="in.tmk"):
    f = tmp_path / name
    f.write_bytes(data)
    return P.import_pack(str(f), str(state))


def refused(tmp_path, state, data, secrets=()):
    before = tree(state)
    with pytest.raises(P.PackError) as e:
        do_import(tmp_path, state, data)
    assert tree(state) == before                       # nothing written, no folder made
    for s in secrets:
        assert s not in str(e.value)
    return str(e.value)


# ------------------------------------------------------------------------------------------------------------------ export
def test_export_makes_a_read_only_pack_layer_with_a_manifest(src, tmp_path):
    out = export(src, tmp_path)
    layer = decode_layer(out.read_bytes(), LayerType.PACK)
    assert layer.flags == FLAG_MANIFEST | FLAG_READ_ONLY and not layer.private and layer.base_abi_hash == bytes(32)
    m = describe(layer)
    assert m.summary == "Two small word tools." and m.generation == 1
    assert sorted((c.kind, c.name, c.example) for c in m.capabilities) == [("command", "lines", "lines"), ("command", "roll", "roll [n]")]
    body = json.loads(layer.payload)
    assert body["name"] == "wordtools" and [t["name"] for t in body["tools"]] == ["roll", "lines"] and body["files"][0]["path"] == "README.md"
    assert layer.payload == P.Pack.from_dict(body).body()


def test_the_same_directory_exports_the_same_body(src, tmp_path):
    a, b = export(src, tmp_path, "a.tmk"), export(src, tmp_path, "b.tmk")
    assert decode_layer(a.read_bytes()).payload == decode_layer(b.read_bytes()).payload


def test_a_pack_is_frozen_web_data_with_no_grants(src, tmp_path):
    pack = P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    assert pack.trust == Trust.WEB and pack.grants == ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        pack.trust = Trust.KEYBOARD
    with pytest.raises(dataclasses.FrozenInstanceError):
        pack.name = "other"
    with pytest.raises(TypeError):
        P.Pack("a", "1", "s", (), (), Trust.KEYBOARD)       # trust is no argument
    again, _ = P.open_pack((tmp_path / "o.tmk").read_bytes())
    assert again == pack and again.trust == Trust.WEB


def test_a_pack_without_tools_or_files_is_fine(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "pack.toml").write_text('[pack]\nname = "empty"\nversion = "0"\nsummary = "Nothing."\n')
    assert P.export_pack(str(d), str(tmp_path / "e.tmk"), vault()).tools == ()


@pytest.mark.parametrize("secret, where", [(GHP, "roll.c"), (f"password={PW}", "README.md"), ("bob" + "@example.com", "tools/lines.c")])
def test_export_refuses_a_secret_and_names_file_line_and_kind_never_the_value(src, tmp_path, secret, where):
    p = src / where
    p.write_text(p.read_text() + f"\n// {secret}\n")
    out = tmp_path / "out.tmk"
    with pytest.raises(P.PackError) as e:
        P.export_pack(str(src), str(out), vault())
    msg = str(e.value)
    assert where in msg and "line" in msg and secret.split("=")[-1] not in msg and "bob@" not in msg and not out.exists()
    assert any(k in msg for k in ("github", "assignment", "email"))


def test_export_refuses_a_secret_in_pack_toml_and_in_the_environment(src, tmp_path):
    (src / "pack.toml").write_text(TOML.replace("Two small", f"token {GHP} two small"))
    with pytest.raises(P.PackError) as e:
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    assert "pack.toml" in str(e.value) and GHP not in str(e.value)
    (src / "pack.toml").write_text(TOML)
    (src / "README.md").write_text("the value is plainwordsvalue here")
    with pytest.raises(P.PackError, match="env"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), Vault(env={"MY_API_KEY": "plainwordsvalue"}))
    assert not (tmp_path / "o.tmk").exists()


def test_export_reports_every_secret_up_to_a_few(src, tmp_path):
    (src / "roll.c").write_text(SRC + "".join(f"// {GHP}\n" for _ in range(30)))
    with pytest.raises(P.PackError) as e:
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    assert "30 secret" in str(e.value) and str(e.value).count("github") <= 11 and len(str(e.value)) < 1000


def test_export_refuses_a_tmk2_file_among_its_files(src, tmp_path):
    layer = encode_layer(LayerType.USER_FS, b"UFS1 private files", bytes(32))
    (src / "README.md").write_bytes(layer)
    with pytest.raises(P.PackError, match="TMK2"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "README.md").write_text("ok")
    (src / "roll.c").write_bytes(layer)
    with pytest.raises(P.PackError, match="TMK2"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_export_refuses_a_link_anywhere_on_the_way(src, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.c").write_text(SRC)
    (outside / "lines.c").write_text(SRC)
    try:
        os.symlink(outside / "secret.c", src / "link.c")
        os.symlink(outside, src / "linkdir")
    except OSError:
        pytest.skip("cannot make symlinks here")
    for rel in ("link.c", "linkdir/lines.c"):
        (src / "pack.toml").write_text(TOML.replace('source = "roll.c"', f'source = "{rel}"'))
        with pytest.raises(P.PackError, match="link"):
            P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").write_text(TOML.replace('path = "README.md"', 'path = "linkdir/x.md"'))
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").unlink()
    os.symlink(outside / "secret.c", src / "pack.toml")
    with pytest.raises(P.PackError, match="link"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.skipif(not hasattr(os, "link"), reason="no hard links")
def test_export_refuses_a_file_with_two_names(src, tmp_path):
    other = tmp_path / "elsewhere.c"
    other.write_text(SRC)
    os.unlink(src / "roll.c")
    try:
        os.link(other, src / "roll.c")
    except OSError:
        pytest.skip("cannot make hard links here")
    with pytest.raises(P.PackError, match="one name"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


def test_export_refuses_what_is_not_a_plain_file(src, tmp_path):
    (src / "roll.c").unlink()
    (src / "roll.c").mkdir()
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "roll.c").rmdir()
    with pytest.raises(P.PackError, match="cannot be read"):      # missing
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.parametrize("path", [
    "../x.c", "../../etc/passwd.c", "/etc/x.c", "a/../../x.c", "./roll.c", "a//b.c", "a\\b.c", "C:/x.c", "C:x.c", "x.c ", "x .c", ".hidden.c", "a/.b.c",
    "x.c.", "con.c", "a/NUL.c", "aux.txt.c", "x.exe", "x", "x.h", "x.C", "tool.c\n", "tool\x00.c", "a/b/c/d/e/f.c", "ünï.c", "a:b.c", "a*b.c", "a" * 70 + ".c", "",
])
def test_export_refuses_paths_that_leave_or_are_odd(src, tmp_path, path):
    (src / "pack.toml").write_text(TOML.replace('source = "roll.c"', f"source = {json.dumps(path)}"))
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    assert not (tmp_path / "o.tmk").exists()


@pytest.mark.parametrize("old, new", [
    ('[pack]', '[pack]\nextra = "x"'), ('[[tool]]\nname = "roll"', '[[tool]]\nname = "roll"\nrun = "yes"'), ('[[file]]', '[[file]]\nmode = "x"'),
    ('name = "wordtools"\n', ''), ('version = "1.0"\n', ''), ('summary = "Two small word tools."\n', ''), ('source = "roll.c"\n', ''),
    ('name = "wordtools"', 'name = 5'), ('version = "1.0"', 'version = 1.0'), ('[[file]]\npath = "README.md"', '[[file]]\npath = ["README.md"]'),
    ('usage = "roll [n]"', 'usage = 5'), ('[pack]', '[grant]\nall = true\n[pack]'), ('[pack]', '[tool]\nname = "x"\n[pack]'),
])
def test_export_is_closed_to_unknown_missing_and_odd_keys(src, tmp_path, old, new):
    (src / "pack.toml").write_text(TOML.replace(old, new, 1))
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.parametrize("field, value", [
    ("name", "Wordtools"), ("name", "word tools"), ("name", "../evil"), ("name", "a/b"), ("name", "con"), ("name", "nul"), ("name", "lpt1"), ("name", ""),
    ("name", "x" * 33), ("name", "1pack"), ("name", "-pack"), ("name", "pack\n"), ("name", "pack.tmk"), ("name", "päck"), ("name", "a\x00b"),
    ("version", ""), ("version", "v 1"), ("version", "x" * 33), ("version", "../1"), ("version", "1\n2"),
    ("summary", ""), ("summary", "two\nlines"), ("summary", "x" * 241), ("summary", "bell\x07"), ("summary", "rtl \u202e text"),
])
def test_export_validates_name_version_and_summary_strictly(src, tmp_path, field, value):
    lines = [f'{k} = "{v}"' for k, v in (("name", "wordtools"), ("version", "1.0"), ("summary", "Two small word tools."))]
    toml = "[pack]\n" + "\n".join(f"{field} = {json.dumps(value)}" if ln.startswith(field) else ln for ln in lines) + "\n"
    (src / "pack.toml").write_text(toml)
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.parametrize("name, usage", [
    ("Roll", None), ("roll\n", None), ("a" * 13, None), ("1roll", None), ("ro-ll", None), ("post", None), ("", None), ("ro ll", None),
    ("roll", "other [n]"), ("roll", "rolling"), ("roll", "roll\nsecond"), ("roll", ""), ("roll", "roll " + "x" * 200), ("roll", "roll \x07"),
])
def test_export_validates_tool_names_and_usage(src, tmp_path, name, usage):
    toml = TOML.replace('name = "roll"', f"name = {json.dumps(name)}")
    if usage is not None:
        toml = toml.replace('usage = "roll [n]"', f"usage = {json.dumps(usage)}")
    (src / "pack.toml").write_text(toml)
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


def test_export_refuses_duplicates_by_name_and_by_case(src, tmp_path):
    (src / "pack.toml").write_text(TOML.replace('name = "lines"', 'name = "roll"'))
    with pytest.raises(P.PackError, match="one name"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").write_text(TOML + '\n[[file]]\npath = "readme.md"\n')
    (src / "readme.md").write_text("x")
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").write_text(TOML + '\n[[file]]\npath = "README.md"\n')
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").write_text(TOML.replace('source = "tools/lines.c"', 'source = "roll.c"'))      # two tools, one file
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.parametrize("data", [
    b"\xff\xfe\x00bad", "int é;\n".encode(), b"int main() {\x00}", b"int main() {\x01}", b"\x1b[31m", b"", b"   \n", b"x" * (P.MAX_SOURCE + 1),
])
def test_export_refuses_bad_source_text(src, tmp_path, data):
    (src / "roll.c").write_bytes(data)
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.parametrize("text", ["a\x00b", "a\x1bb", "a\u202eb", "a\u200bb", "a\ufeffb", "a\x7fb", "a\ue000b", "a\u2028b"])
def test_export_refuses_control_and_invisible_characters_in_text_files(src, tmp_path, text):
    (src / "README.md").write_text(text)
    with pytest.raises(P.PackError, match="control or invisible"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


def test_export_keeps_ordinary_text_with_tabs_unicode_and_crlf(src, tmp_path):
    text = "Tab\there\r\nünïcode ☃ 日本語\n"
    (src / "README.md").write_bytes(text.encode())
    P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    assert P.open_pack((tmp_path / "o.tmk").read_bytes())[0].files[0].text == text


def test_export_limits(src, tmp_path):
    (src / "README.md").write_text("x" * (P.MAX_TEXT + 1))
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "README.md").write_text("ok")
    many = "".join(f'\n[[tool]]\nname = "t{i}"\nsource = "roll.c"\n' for i in range(P.MAX_TOOLS + 1))
    (src / "pack.toml").write_text(TOML.split("[[tool]]")[0] + many)
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").write_text(TOML + "# " + "x" * P.MAX_TOML)
    with pytest.raises(P.PackError, match="over"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    (src / "pack.toml").write_text(TOML)
    big = P.MAX_TOTAL // 3
    for i in range(4):
        (src / f"t{i}.txt").write_text("y" * big)
    (src / "pack.toml").write_text(TOML + "".join(f'\n[[file]]\npath = "t{i}.txt"\n' for i in range(4)))
    with pytest.raises(P.PackError, match="characters"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


@pytest.mark.parametrize("toml", [
    "not toml at all =", "[pack\nname = 1", "[pack]\nname = 'a'\nname = 'b'", "x = " + "[" * 5000 + "]" * 5000, "[pack]\n" + "a = " + "[" * 900 + "]" * 900,
    "\x00", "[[tool]]\n" * 1000,
])
def test_export_survives_hostile_toml(src, tmp_path, toml):
    (src / "pack.toml").write_text(toml)
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


def test_export_without_a_pack_toml_or_directory(src, tmp_path):
    (src / "pack.toml").unlink()
    with pytest.raises(P.PackError):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    with pytest.raises(P.PackError):
        P.export_pack(str(tmp_path / "nowhere"), str(tmp_path / "o.tmk"), vault())


def test_export_reads_only_what_it_names(src, tmp_path):
    (src / "stray.c").write_text(f"// {GHP}\n")                 # a secret in a file pack.toml never names is no business of the export
    (src / ".env").write_text(f"TOKEN={GHP}")
    out = export(src, tmp_path)
    assert GHP.encode() not in out.read_bytes()


# ------------------------------------------------------------------------------------------------------------------ import
def test_import_installs_a_read_only_file_named_after_the_pack(src, tmp_path, state):
    out = export(src, tmp_path)
    pack = P.import_pack(str(out), str(state))
    dest = state / "packs" / "wordtools.tmk"
    assert pack.name == "wordtools" and dest.is_file() and stat.S_IMODE(dest.stat().st_mode) & 0o222 == 0
    assert (state / "user-fs.tmk").read_bytes() == b"precious" and sorted(p.name for p in state.iterdir()) == ["packs", "user-fs.tmk"]
    layer = decode_layer(dest.read_bytes(), LayerType.PACK)
    assert layer.flags == FLAG_MANIFEST | FLAG_READ_ONLY and layer.payload == pack.body()
    m = describe(layer)
    assert m.generation == 2 and m.changelog[0].reason == "imported from out.tmk, unsigned" and m.changelog[0].proposed_by == "host"
    assert m.changelog[1].reason == "exported" and m.summary == pack.summary
    assert pack.trust == Trust.WEB and pack.grants == ()


def test_import_then_remove_leaves_the_state_dir_byte_identical(src, tmp_path, state):
    before = tree(state)
    P.import_pack(str(export(src, tmp_path)), str(state))
    assert tree(state) != before
    P.remove_pack("wordtools", str(state))
    assert tree(state) == before


def test_remove_deletes_the_one_file_only(src, tmp_path, state):
    P.import_pack(str(export(src, tmp_path)), str(state))
    d = tmp_path / "s2"
    d.mkdir()
    (d / "pack.toml").write_text('[pack]\nname = "other"\nversion = "2"\nsummary = "Another."\n')
    P.import_pack(str(export(d, tmp_path, "o2.tmk")), str(state))
    P.remove_pack("wordtools", str(state))
    assert sorted(os.listdir(state / "packs")) == ["other.tmk"] and (state / "user-fs.tmk").read_bytes() == b"precious"
    P.remove_pack("other", str(state))
    assert not (state / "packs").exists()


@pytest.mark.parametrize("name", ["../user-fs", "../../x", "a/b", "", "UPPER", "nope", "user-fs.tmk", "wordtools.tmk", "..", ".", "a\x00", "con"])
def test_remove_validates_the_name_and_never_leaves_packs(src, tmp_path, state, name):
    P.import_pack(str(export(src, tmp_path)), str(state))
    before = tree(state)
    with pytest.raises(P.PackError):
        P.remove_pack(name, str(state))
    assert tree(state) == before


def test_remove_refuses_a_folder_named_like_a_pack(state):
    (state / "packs" / "evil.tmk").mkdir(parents=True)
    (state / "packs" / "evil.tmk" / "keep").write_text("x")
    with pytest.raises(P.PackError):
        P.remove_pack("evil", str(state))
    assert (state / "packs" / "evil.tmk" / "keep").exists()


def test_a_second_import_of_the_same_name_is_refused_and_changes_nothing(src, tmp_path, state):
    out = export(src, tmp_path)
    P.import_pack(str(out), str(state))
    before = tree(state)
    assert "remove it first" in refused(tmp_path, state, out.read_bytes())
    assert tree(state) == before


def test_import_accepts_a_body_that_is_not_canonical_and_stores_the_canonical_one(tmp_path, state):
    spaced = json.dumps(good(), indent=4, sort_keys=False).encode()
    pack = do_import(tmp_path, state, raw_pack(spaced))
    stored = decode_layer((state / "packs" / "wordtools.tmk").read_bytes()).payload
    assert stored == pack.body() != spaced
    m = describe(decode_layer((state / "packs" / "wordtools.tmk").read_bytes()))
    assert m.body == body_digest(stored)


@pytest.mark.parametrize("layer_type", [t for t in LayerType if t != LayerType.PACK])
def test_a_layer_of_another_type_is_not_a_pack(tmp_path, state, layer_type):
    """A private layer renamed to a pack (user-fs.tmk, reflex, memory ...) is refused whatever its content."""
    msg = refused(tmp_path, state, raw_pack(layer_type=layer_type))
    assert "not a pack" in msg
    msg = refused(tmp_path, state, raw_pack(layer_type=layer_type, manifest=False))
    assert "not a pack" in msg


def test_a_real_user_fs_layer_renamed_to_a_pack_is_refused(tmp_path, state):
    from tmk import userfs as U
    fs = U.UserFS(cwd="/home")
    fs.set_dir("/home")
    fs.set_file("/home/diary", b"my private text")
    data = encode_layer(LayerType.USER_FS, fs.encode(), bytes(32))
    assert "not a pack" in refused(tmp_path, state, data, secrets=("diary",))


def test_a_pack_marked_private_is_refused(tmp_path, state):
    assert "private" in refused(tmp_path, state, raw_pack(flags=FLAG_READ_ONLY | FLAG_PRIVATE))


def test_a_pack_without_a_manifest_is_refused(tmp_path, state):
    assert "manifest" in refused(tmp_path, state, raw_pack(manifest=False))


def _lie(mutate_caps=None, summary=None, extra_tool=None, drop_tool=None, digest=None):
    d = good()
    caps = [Capability("command", t["name"], t["usage"]) for t in d["tools"]]
    if extra_tool:
        d["tools"].append({"name": extra_tool, "usage": extra_tool, "source": SRC})
    if drop_tool:
        d["tools"] = [t for t in d["tools"] if t["name"] != drop_tool]
    if mutate_caps:
        caps = mutate_caps(caps)
    return raw_pack(d, caps=tuple(caps), summary=summary, digest=digest)


@pytest.mark.parametrize("data", [
    _lie(extra_tool="sneaky"),                                                                    # the body has a tool the manifest does not list
    _lie(drop_tool="lines"),                                                                      # the manifest lists a tool the body lacks
    _lie(mutate_caps=lambda c: c + [Capability("command", "ghost", "ghost")]),
    _lie(mutate_caps=lambda c: [Capability("command", "roll", "roll --evil"), c[1]]),             # another usage
    _lie(mutate_caps=lambda c: [Capability("rule", "roll", "roll [n]"), c[1]]),                   # another kind
    _lie(mutate_caps=lambda c: c + [Capability("rule", "roll", "roll [n]")]),                     # the same name twice
    _lie(mutate_caps=lambda c: [Capability("hotkey", "roll", "roll [n]"), c[1]]),
    _lie(mutate_caps=lambda c: []),
    _lie(summary="A completely different story."),
    _lie(digest="0" * 32),                                                                        # the manifest describes another body
])
def test_a_manifest_that_lies_about_the_pack_is_refused(tmp_path, state, data):
    msg = refused(tmp_path, state, data)
    assert "manifest" in msg


def test_a_pack_that_is_not_a_file_of_the_format(tmp_path, state):
    good_bytes = raw_pack()
    for data in (b"", b"TMK2", good_bytes[:63], good_bytes[:100], good_bytes[:-1], good_bytes + b"x", b"\x00" * 200, os.urandom(300),
                 b"TMK2" + good_bytes[4:60] + b"\xff" * 4 + good_bytes[64:], good_bytes[:20] + b"\xff" + good_bytes[21:]):
        refused(tmp_path, state, data)
    flipped = bytearray(good_bytes)
    flipped[-3] ^= 1                                                                              # one bit: the checksum
    assert "not a pack" in refused(tmp_path, state, bytes(flipped))


def test_import_reads_at_most_four_megabytes(tmp_path, state):
    f = tmp_path / "big.tmk"
    f.write_bytes(raw_pack()[:64] + b"\x00" * (P.MAX_IMPORT + 10))
    with pytest.raises(P.PackError, match="over"):
        P.import_pack(str(f), str(state))
    assert not (state / "packs").exists()
    big = good()
    big["files"] = [{"path": f"f{i}.md", "text": "y" * 100_000} for i in range(11)]
    refused(tmp_path, state, raw_pack(big))                                                       # under 4 MB but over the pack's own total


@pytest.mark.parametrize("what", ["a directory", "missing", "device"])
def test_import_of_a_path_that_is_not_a_file(tmp_path, state, what):
    target = {"a directory": tmp_path, "missing": tmp_path / "nope.tmk", "device": "/dev/null"}[what]
    with pytest.raises(P.PackError):
        P.import_pack(str(target), str(state))
    assert not (state / "packs").exists()


def _body(**over):
    d = good()
    d.update(over)
    return d


@pytest.mark.parametrize("body", [
    b"not json", b"\xff\xfe", b"[]", b"null", b'"str"', b"5", b"{}", b'{"a":1,"a":2}', b'{"format":1,"format":1}',
    b'{"format":NaN}', b'{"format":Infinity}', b"[" * 100000, b'{"x":' * 5000, b"9" * 10000,
    json.dumps(_body(format=2)).encode(), json.dumps(_body(format=True)).encode(), json.dumps(_body(format="1")).encode(),
    json.dumps(_body(extra=1)).encode(), json.dumps({k: v for k, v in good().items() if k != "tools"}).encode(),
    json.dumps(_body(tools={})).encode(), json.dumps(_body(files="x")).encode(), json.dumps(_body(tools=[1])).encode(),
    json.dumps(_body(tools=[{"name": "roll"}])).encode(), json.dumps(_body(tools=[{"name": "roll", "usage": "roll", "source": SRC, "x": 1}])).encode(),
    json.dumps(_body(files=[{"path": "a.md"}])).encode(), json.dumps(_body(files=[{"path": "a.md", "text": 5}])).encode(),
    json.dumps(_body(name=5)).encode(), json.dumps(_body(name=None)).encode(), json.dumps(_body(summary=["x"])).encode(),
])
def test_a_body_that_is_not_a_pack_is_refused(tmp_path, state, body):
    refused(tmp_path, state, raw_pack(body))


@pytest.mark.parametrize("over", [
    {"name": "../evil"}, {"name": "../../etc/cron.d/x"}, {"name": "a/b"}, {"name": "A"}, {"name": "con"}, {"name": "x" * 33}, {"name": ""}, {"name": "ok\n"},
    {"name": "user-fs.tmk"}, {"name": "nul"}, {"name": "a b"}, {"name": "ünï"}, {"name": "a\x00"}, {"name": "-x"},
    {"version": "../1"}, {"version": ""}, {"version": "x" * 33}, {"summary": ""}, {"summary": "a\nb"}, {"summary": "x" * 241}, {"summary": "\u202e"},
    {"tools": [{"name": "post", "usage": "post", "source": SRC}]}, {"tools": [{"name": "Roll", "usage": "Roll", "source": SRC}]},
    {"tools": [{"name": "roll", "usage": "other", "source": SRC}]}, {"tools": [{"name": "roll", "usage": "roll\nx", "source": SRC}]},
    {"tools": [{"name": "roll", "usage": "roll", "source": "é"}]}, {"tools": [{"name": "roll", "usage": "roll", "source": "a\x00"}]},
    {"tools": [{"name": "roll", "usage": "roll", "source": ""}]}, {"tools": [{"name": "roll", "usage": "roll", "source": "x" * (P.MAX_SOURCE + 1)}]},
    {"tools": [{"name": "roll", "usage": "roll", "source": SRC}] * 2},
    {"tools": [{"name": f"t{i}", "usage": f"t{i}", "source": SRC} for i in range(P.MAX_TOOLS + 1)]},
    {"files": [{"path": "../x.md", "text": "x"}]}, {"files": [{"path": "/etc/x.md", "text": "x"}]}, {"files": [{"path": "a\\b.md", "text": "x"}]},
    {"files": [{"path": "a/../b.md", "text": "x"}]}, {"files": [{"path": "C:/x.md", "text": "x"}]}, {"files": [{"path": "x.exe", "text": "x"}]},
    {"files": [{"path": "con.md", "text": "x"}]}, {"files": [{"path": ".x.md", "text": "x"}]}, {"files": [{"path": "a//b.md", "text": "x"}]},
    {"files": [{"path": "a.md", "text": "x"}, {"path": "A.MD", "text": "y"}]}, {"files": [{"path": "a.md", "text": "x\x00"}]},
    {"files": [{"path": "a.md", "text": "\u200b"}]}, {"files": [{"path": "a.md", "text": "x" * (P.MAX_TEXT + 1)}]},
    {"files": [{"path": f"f{i}.md", "text": "x"} for i in range(P.MAX_FILES + 1)]}, {"files": [{"path": "a/b/c/d/e/f.md", "text": "x"}]},
])
def test_every_field_of_an_imported_pack_is_validated_again(tmp_path, state, over):
    try:
        data = raw_pack(_body(**over))
    except ManifestError:       # the test cannot even build a manifest for it: the manifest then says nothing
        data = raw_pack(_body(**over), caps=())
    refused(tmp_path, state, data)


def test_the_pack_name_decides_the_file_name_and_nothing_else_can(tmp_path, state):
    """Whatever the file is called, wherever it came from, what lands in packs/ is <validated name>.tmk."""
    do_import(tmp_path, state, raw_pack(), name="other-file-name.tmk")
    assert os.listdir(state / "packs") == ["wordtools.tmk"]
    assert sorted(p.name for p in state.iterdir()) == ["packs", "user-fs.tmk"]


def test_a_changelog_is_extended_not_replaced(tmp_path, state, src):
    out = export(src, tmp_path)
    P.import_pack(str(out), str(state))
    _, m = P.open_pack((state / "packs" / "wordtools.tmk").read_bytes())
    assert [e.reason for e in m.changelog] == ["imported from out.tmk, unsigned", "exported"] and [e.generation for e in m.changelog] == [2, 1]
    again = tmp_path / "again.tmk"
    again.write_bytes((state / "packs" / "wordtools.tmk").read_bytes())      # an installed pack handed on to another machine
    state2 = tmp_path / "state2"
    P.import_pack(str(again), str(state2))
    _, m2 = P.open_pack((state2 / "packs" / "wordtools.tmk").read_bytes())
    assert m2.generation == 3 and m2.changelog[0].reason == "imported from again.tmk, unsigned"


def test_the_file_name_in_the_changelog_is_printable_and_short(tmp_path, state):
    f = tmp_path / ("x" * 150 + "\u202e\x07.tmk")
    f.write_bytes(raw_pack())
    P.import_pack(str(f), str(state))
    _, m = P.open_pack((state / "packs" / "wordtools.tmk").read_bytes())
    assert m.changelog[0].reason.isprintable() and len(m.changelog[0].reason) < 120 and "unsigned" in m.changelog[0].reason


def test_error_messages_never_hold_the_text_of_the_pack(tmp_path, state):
    evil = f"password={PW} and {GHP}"
    for over in ({"name": evil}, {"summary": evil + "\n"}, {"version": evil}, {"files": [{"path": evil, "text": "x"}]},
                 {"tools": [{"name": evil, "usage": evil, "source": SRC}]}, {evil: 1}, {"files": [{"path": "a.md", "text": "x", evil: 1}]}):
        refused(tmp_path, state, raw_pack(_body(**over)), secrets=(PW, GHP))
    refused(tmp_path, state, raw_pack(json.dumps({evil: 1}).encode()), secrets=(PW, GHP))


# ------------------------------------------------------------------------------------------------------------------ list and command line
def test_list_shows_packs_and_names_a_problem_file(src, tmp_path, state):
    assert P.installed(str(state)) == ([], [])
    P.import_pack(str(export(src, tmp_path)), str(state))
    (state / "packs" / "junk.tmk").write_bytes(b"junk")
    (state / "packs" / "wrong.tmk").write_bytes((state / "packs" / "wordtools.tmk").read_bytes())
    (state / "packs" / "dir.tmk").mkdir()
    packs, problems = P.installed(str(state))
    assert [p.name for p in packs] == ["wordtools"] and len(problems) == 3
    assert any("junk.tmk" in p for p in problems) and any("wrong.tmk" in p and "named after" in p for p in problems)


def run(args, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = P.main(args, out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue()


def test_command_line_round_trip(src, tmp_path, state):
    out = tmp_path / "c.tmk"
    code, so, se = run(["export", str(src), str(out)], env={})
    assert code == 0 and "exported wordtools 1.0: 2 tools, 1 files" in so and out.exists() and se == ""
    code, so, se = run(["import", str(out), "--state-dir", str(state)])
    assert code == 0 and "imported wordtools" in so and "unsigned" in so
    code, so, _ = run(["list", "--state-dir", str(state)])
    assert code == 0 and so.strip() == "wordtools 1.0  2 tools  Two small word tools."
    code, so, se = run(["import", str(out), "--state-dir", str(state)])
    assert code == 1 and "remove it first" in se and so == ""
    code, so, _ = run(["remove", "wordtools", "--state-dir", str(state)])
    assert code == 0 and "removed" in so and run(["list", "--state-dir", str(state)])[1] == ""
    code, _, se = run(["remove", "wordtools", "--state-dir", str(state)])
    assert code == 1 and "no pack named" in se


def test_command_line_reports_a_refusal_without_the_secret(src, tmp_path):
    (src / "roll.c").write_text(SRC + f"// {GHP}\n")
    code, so, se = run(["export", str(src), str(tmp_path / "o.tmk")], env={})
    assert code == 1 and "roll.c line 5: github" in se and GHP not in se + so


def test_command_line_turns_an_os_error_into_a_message(src, tmp_path):
    (tmp_path / "blocker").write_text("a file where the state dir should be")
    code, _, se = run(["import", str(export(src, tmp_path)), "--state-dir", str(tmp_path / "blocker")])
    assert code == 1 and se.startswith("tmk.packs: ")


def test_the_environment_is_judged_on_export_from_the_command_line(src, tmp_path):
    (src / "README.md").write_text("the key is plainwordsvalue")
    code, _, se = run(["export", str(src), str(tmp_path / "o.tmk")], env={"MY_API_KEY": "plainwordsvalue"})
    assert code == 1 and "env" in se and "plainwordsvalue" not in se


def test_python_dash_m_works_and_nothing_runs_a_pack():
    code = ("import sys, tmk.packs; bad = [m for m in ('tmk.runtime', 'tmk.evolve', 'tmk.splice', 'tmk.session', 'tmk.cockpit') if m in sys.modules];"
            "print(bad)")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stderr
    r = subprocess.run([sys.executable, "-m", "tmk.packs", "--help"], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0 and "export" in r.stdout and "remove" in r.stdout
    assert subprocess.run([sys.executable, "-m", "tmk.packs"], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False).returncode == 2


def test_import_of_a_hostile_big_body_is_fast(tmp_path, state):
    import time
    body = good()
    body["files"] = [{"path": f"f{i}.md", "text": ("password: x1 " * 2000)[:20000]} for i in range(40)]
    data = raw_pack(body)
    t0 = time.perf_counter()
    do_import(tmp_path, state, data)
    assert time.perf_counter() - t0 < 1.0


# ------------------------------------------------------------------------------------------------------------------ review of #15 (F2 16, 25)
def _esc(s):
    """A TOML basic string that spells every character as \\uXXXX: the raw text of pack.toml holds none of the secret."""
    return "".join(f"\\u{ord(c):04x}" for c in s)


@pytest.mark.parametrize("field", ["summary", "usage", "path", "source"])
def test_a_toml_escape_does_not_hide_a_secret_in_the_decoded_strings(src, tmp_path, field):
    if field == "summary":
        toml = TOML.replace("Two small word tools.", _esc(GHP))
    elif field == "usage":
        toml = TOML.replace('usage = "roll [n]"', f'usage = "roll {_esc(GHP)}"')
    elif field == "source":
        (src / f"{GHP}.c").write_text(SRC)
        toml = TOML.replace('source = "roll.c"', f'source = "{_esc(GHP)}.c"')
    else:
        (src / f"{GHP}.md").write_text("hello")
        toml = TOML.replace('path = "README.md"', f'path = "{_esc(GHP)}.md"')
    (src / "pack.toml").write_text(toml)
    assert GHP not in toml
    with pytest.raises(P.PackError) as e:
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())
    assert "pack.toml" in str(e.value) and "github" in str(e.value) and GHP not in str(e.value) and not (tmp_path / "o.tmk").exists()


def test_a_toml_line_continuation_does_not_hide_a_secret(src, tmp_path):
    half = len(GHP) // 2
    (src / "pack.toml").write_text(TOML.replace('summary = "Two small word tools."', f'summary = """x {GHP[:half]}\\\n    {GHP[half:]}"""'))
    with pytest.raises(P.PackError, match="github"):
        P.export_pack(str(src), str(tmp_path / "o.tmk"), vault())


def test_state_dir_with_a_tilde_means_the_home_folder(src, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    pack = export(src, tmp_path)
    P.import_pack(str(pack), "~/st")
    assert (tmp_path / "home" / "st" / "packs" / "wordtools.tmk").is_file() and not (pathlib.Path.cwd() / "~").exists()
    assert [p.name for p in P.installed("~/st")[0]] == ["wordtools"]
    P.remove_pack("wordtools", "~/st")
    assert not (tmp_path / "home" / "st" / "packs").exists()
    code, _, _ = run(["import", str(pack), "--state-dir", "~/st2"])
    assert code == 0 and (tmp_path / "home" / "st2" / "packs" / "wordtools.tmk").is_file()


def test_tilde_in_the_source_and_out_paths(src, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    P.export_pack("~/src", "~/made.tmk", vault())
    assert (tmp_path / "made.tmk").is_file()


def test_export_never_overwrites_a_file_that_is_not_a_pack(src, tmp_path):
    for victim in ("README.md", "notes.txt", "user-fs.tmk"):
        f = tmp_path / victim
        f.write_text("my precious words")
        with pytest.raises(P.PackError, match="not a pack"):
            P.export_pack(str(src), str(f), vault())
        assert f.read_text() == "my precious words"
    with pytest.raises(P.PackError, match="not a pack"):                         # a folder, and the source tree itself
        P.export_pack(str(src), str(tmp_path), vault())
    with pytest.raises(P.PackError, match="not a pack"):
        P.export_pack(str(src), str(src / "roll.c"), vault())
    assert (src / "roll.c").read_text() == SRC
    (tmp_path / "link").symlink_to(tmp_path / "notes.txt")
    with pytest.raises(P.PackError, match="not a pack"):
        P.export_pack(str(src), str(tmp_path / "link"), vault())
    assert (tmp_path / "notes.txt").read_text() == "my precious words"
    other = tmp_path / "other.tmk"                                              # a TMK2 file of another type
    other.write_bytes(encode_layer(LayerType.USER_FS, b"x", bytes(32)))
    with pytest.raises(P.PackError, match="not a pack"):
        P.export_pack(str(src), str(other), vault())


def test_export_replaces_a_pack_it_made_before(src, tmp_path):
    out = export(src, tmp_path)
    (src / "README.md").write_text("# changed\n")
    P.export_pack(str(src), str(out), vault())
    assert "changed" in decode_layer(out.read_bytes()).payload.decode()
