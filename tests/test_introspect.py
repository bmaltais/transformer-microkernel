"""tmk/introspect.py: what the layers of a state dir are and offer, with no engine and no brain."""
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import introspect as I
from tmk import layers as L
from tmk import manifest as M
from tmk import userfs as U
from tmk.kernel import BASE_HELP, builtin_names

ABI = b"\x07" * 32


def saved_fs(tmp_path, **files):
    st = U.StateDir(tmp_path / "state")
    fs = U.UserFS()
    for k, v in files.items():
        fs.set_file("/home/" + k, v)
    U.save_userfs(st, fs, ABI)
    return st


def names(infos):
    return [i.name for i in infos]


def test_every_kernel_command_has_a_usage_example():
    cmds = I.kernel_commands()
    assert set(cmds) >= set(BASE_HELP) | set(builtin_names())
    missing = [c for c in cmds if c not in I.BUILTIN_USAGE]
    assert not missing, f"add a usage example to BUILTIN_USAGE in tmk/introspect.py for: {missing}"
    for c in cmds:
        example, about = I.BUILTIN_USAGE[c]
        assert example.split()[0] == c and example.isprintable() and about.strip(), c
    assert set(I.BUILTIN_USAGE) <= set(cmds)                             # and nothing in the table that the kernel does not have


def test_the_base_kernel_is_always_there_with_its_commands(tmp_path):
    infos = I.layers(tmp_path / "nothing-here")
    assert names(infos) == ["base"] and infos[0].type == L.LayerType.BASE and infos[0].note == "" and not infos[0].private
    m = infos[0].manifest
    assert [c.name for c in m.capabilities] == I.kernel_commands() and all(c.kind == "command" for c in m.capabilities)
    assert {c.name: c.example for c in m.capabilities}["echo"] == "echo hello > /home/note.txt"


def test_layers_come_bottom_to_top_and_missing_ones_are_left_out(tmp_path):
    st = saved_fs(tmp_path, a=b"x")
    U.commit_usercode(st, os.path.join(st.code_dir, "ext_tools.json"), "host", "x", ABI, {})
    for name, t in (("security", L.LayerType.SECURITY), ("policy", L.LayerType.POLICY), ("evo", L.LayerType.EVO)):
        M.commit(os.path.join(st.path, name + ".tmk"), t, b"x", ABI, M.Change("host", "made", f"the {name} layer"))
    os.makedirs(os.path.join(st.path, "packs"))
    for p in ("zeta", "alpha"):
        M.commit(os.path.join(st.path, "packs", p + ".tmk"), L.LayerType.PACK, b"x", ABI, M.Change("host", "imported", "a pack"))
    Path(os.path.join(st.path, "packs", "notes.txt")).write_text("not a layer")
    assert names(I.layers(st)) == ["base", "security", "policy", "user-code", "user-fs", "evo", "packs/alpha", "packs/zeta"]
    assert names(I.layers(st.path)) == names(I.layers(st))               # a path does as well as a StateDir
    fs = next(i for i in I.layers(st) if i.name == "user-fs")
    assert fs.private and fs.manifest.summary == U.FS_SUMMARY and fs.type == L.LayerType.USER_FS and fs.file == st.fs_path


def test_a_layer_without_a_manifest_or_a_damaged_one_has_a_note_and_never_an_exception(tmp_path):
    st = U.StateDir(tmp_path / "s")
    L.write_layer(st.fs_path, L.LayerType.USER_FS, U.UserFS().encode(), ABI)                      # an older build
    L.write_layer(os.path.join(st.path, "policy.tmk"), L.LayerType.POLICY, b"{}", ABI, manifest=b"{not json")   # a damaged manifest
    Path(os.path.join(st.path, "security.tmk")).write_bytes(b"junk" * 40)                         # not a layer at all
    L.write_layer(os.path.join(st.path, "memory.tmk"), L.LayerType.USER_CODE, b"{}", ABI)         # the wrong type for its name
    Path(os.path.join(st.path, "trace.tmk")).write_bytes(b"")
    os.mkdir(os.path.join(st.path, "evo.tmk"))                                                    # a folder
    if hasattr(os, "mkfifo"):
        os.mkfifo(os.path.join(st.path, "reflex.tmk"))                                            # reading it would block for ever
    got = {i.name: i for i in I.layers(st)}
    assert got["user-fs"].manifest is None and "no manifest" in got["user-fs"].note
    assert "manifest is damaged" in got["policy"].note
    assert "damaged or unreadable" in got["security"].note and "damaged or unreadable" in got["trace"].note
    assert "USER_CODE layer, not MEMORY" in got["memory"].note and got["memory"].type == L.LayerType.USER_CODE
    assert "not a regular file" in got["evo"].note
    if hasattr(os, "mkfifo"):
        assert "not a regular file" in got["reflex"].note
    text = I.table(list(got.values()))
    assert "no manifest" in text and "damaged" in text
    for n in got:
        assert I.explain(list(got.values()), n)                                                    # every one answers


def test_hostile_manifest_bytes_in_a_layer_never_raise(tmp_path):
    import random
    rng = random.Random(3)
    st = U.StateDir(tmp_path / "s")
    good = M.advance(None, b"x", M.Change("user", "r", "a summary")).encode()
    for i in range(150):
        b = bytearray(good)
        for _ in range(rng.randint(1, 3)):
            b[rng.randrange(len(b))] = rng.randrange(256)
        L.write_layer(os.path.join(st.path, "policy.tmk"), L.LayerType.POLICY, b"body", ABI, manifest=bytes(b) if i % 5 else rng.randbytes(40))
        infos = I.layers(st)
        assert I.table(infos) and I.explain(infos, "policy")


def test_table_and_explain_say_what_a_layer_offers(tmp_path):
    st = saved_fs(tmp_path)
    j = os.path.join(st.code_dir, "ext_tools.json")
    os.makedirs(st.code_dir)
    Path(j).write_text('[{"kind": "tas", "name": "wc2", "frame": "x", "usage": "wc2 FILE"}]')
    U.commit_usercode(st, j, "user", "added the tool wc2", ABI, {})
    infos = I.layers(st)
    t = I.table(infos)
    assert t.splitlines()[0].split()[:3] == ["layer", "type", "gen"] and len(t.splitlines()) == 4
    assert "user-fs" in t and "private" in t and "base" in t and "wc2" not in t
    for name in ("user-code", "user-code.tmk"):
        text = I.explain(infos, name)
        assert "wc2 FILE" in text and "command" in text and "user: added the tool wc2" in text and "generation 1" in text
    base = I.explain(infos, "base")
    assert "echo hello > /home/note.txt" in base and "never changes" in base
    assert "private" in I.explain(infos, "user-fs") and "never exported" in I.explain(infos, "user-fs.tmk")
    assert I.explain(infos, "nothing") is None and I.explain(infos, "") is None and I.explain(infos, None) is None
    assert I.explain(infos, "packs/x") is None


def test_a_pack_is_found_by_its_short_name(tmp_path):
    st = U.StateDir(tmp_path / "s")
    os.makedirs(os.path.join(st.path, "packs"))
    M.commit(os.path.join(st.path, "packs", "vision.tmk"), L.LayerType.PACK, b"x", ABI,
             M.Change("host", "imported", "a vision pack", (M.Capability("command", "look", "look FILE"),)))
    infos = I.layers(st)
    for n in ("packs/vision", "packs/vision.tmk", "vision", "vision.tmk"):
        assert "look FILE" in I.explain(infos, n)
    assert not any(i.private for i in infos if i.name == "packs/vision")


def test_a_manifest_holds_no_file_contents_or_typed_lines(tmp_path):
    secret = b"sk-test-0123456789abcdef"
    st = saved_fs(tmp_path, diary=secret)
    for i in I.layers(st):
        assert secret.decode() not in I.explain(I.layers(st), i.name) and "diary" not in I.explain(I.layers(st), i.name)


def test_the_answer_follows_a_changed_file_and_a_removed_one(tmp_path):
    st = saved_fs(tmp_path, a=b"1")
    gen = lambda: next(i for i in I.layers(st) if i.name == "user-fs").manifest.generation
    assert gen() == 1
    fs = U.read_saved(st)
    fs.set_file("/home/a", b"2")
    U.save_userfs(st, fs, ABI)
    assert gen() == 2
    os.unlink(st.fs_path)
    assert names(I.layers(st)) == ["base"]


def test_a_warm_read_of_a_state_dir_is_fast(tmp_path):
    st = saved_fs(tmp_path, a=b"x" * 200_000)
    j = os.path.join(st.code_dir, "ext_tools.json")
    os.makedirs(st.code_dir)
    import json
    Path(j).write_text(json.dumps([{"kind": "tas", "name": f"t{i}", "frame": "x", "usage": f"t{i} A B"} for i in range(40)]))
    U.commit_usercode(st, j, "host", "x", ABI, {})
    os.makedirs(os.path.join(st.path, "packs"))
    for p in "abc":
        M.commit(os.path.join(st.path, "packs", p + ".tmk"), L.LayerType.PACK, b"x", ABI, M.Change("host", "i", "a pack"))
    first = I.layers(st)
    assert len(first) == 6
    runs = []
    for _ in range(30):
        t = time.perf_counter()
        infos = I.layers(st)
        I.table(infos)
        runs.append(time.perf_counter() - t)
    best = min(runs)
    assert best < 0.001, f"a warm read took {best * 1000:.2f} ms at best; it must stay under 1 ms"
    assert infos == first
    t = time.perf_counter()
    I.explain(infos, "user-code")
    assert time.perf_counter() - t < 0.005


def test_ui_and_style_are_listed_and_explained_with_no_brain(tmp_path):
    from tmk import style as S
    from tmk import uilayer as UI
    st = U.StateDir(tmp_path / "state")
    assert names(I.layers(st)) == ["base"]                                     # no file, no layer
    ui = UI.UILayer(st, ABI, validate=lambda d: None, trial=lambda d: [])
    ui.put_app("calc", {"title": "Calculator", "about": "adds numbers"}, "brain:claude")
    ui.configure({"keys": {"f7": "app:calc"}, "layout": {"web": "desktop"}}, "user")
    style = S.StyleLayer(st, ABI)
    style.configure(S.parse_setting("theme", "nord"), "user")
    style.configure(S.parse_setting("density", "roomy"), "user")
    infos = I.layers(st)
    assert names(infos)[-2:] == ["ui", "style"] and all(i.type == L.LayerType.PACK and not i.private and i.note == "" for i in infos[-2:])
    assert I.find(infos, "ui.tmk") is infos[-2] and I.find(infos, "style") is infos[-1]
    table = I.table(infos)
    assert re.search(r"\bui +pack", table) and re.search(r"\bstyle +pack", table) and "(private)" not in table.splitlines()[-1]
    text = I.explain(infos, "ui")
    assert "calc" in text and "adds numbers" in text and ":app calc" in text and "F7" in text and "desk layout" in text
    assert "brain:claude: added calc" in text and "user: config: keys, layout" in text and "generation 2" in text
    text = I.explain(infos, "style")
    assert "echo nord > /etc/style/theme" in text and "echo roomy > /etc/style/density" in text and "user: style: density" in text and "never exported" not in text
    ui.undo("user")
    assert "undid: config: keys, layout" in I.explain(I.layers(st), "ui")
    with open(os.path.join(st.path, "ui.tmk"), "r+b") as f:                    # a truncated one is listed with a note, never an exception
        f.truncate(100)
    bad = {i.name: i for i in I.layers(st)}
    assert "damaged or unreadable" in bad["ui"].note and "damaged or unreadable" in I.explain(list(bad.values()), "ui")


def test_a_ui_layer_with_an_older_web_key_in_an_entry_is_no_broken_layer_in_sys_layers(tmp_path):
    """The `web` tag of an app is gone; a ui.tmk written before keeps the key in its entries, and /sys/layers.json (these infos) shows an ordinary layer."""
    from tmk import jsonlayer as J
    from tmk import uilayer as UL
    st = U.StateDir(tmp_path / "state")
    app = {"title": "Hi", "state": {}, "view": [{"type": "text", "text": "hi"}]}
    doc = {"subtype": "ui", "version": 1, "apps": {"old": {"def": app, "by": "brain:claude", "web": True}}, "config": {}}
    Path(st.path, UL.NAME).write_bytes(L.encode_layer(L.LayerType.PACK, J._dump(doc), ABI))
    ui = UL.UILayer(st, ABI, validate=lambda d: None, trial=lambda d: [])      # a start of the layer, then a change: the file is written again with its manifest
    assert ui.note == "" and ui.put_app("new", app, "user")
    row = next(i for i in I.layers(st) if i.name == "ui")
    assert row.note == "" and row.manifest is not None and "rejected" not in row.manifest.summary and {"old", "new"} <= {c.name for c in row.manifest.capabilities}
