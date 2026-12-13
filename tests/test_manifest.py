"""Layer manifests (Issue #15): tmk/manifest.py on its own (every refusal of check(), hostile bytes to decode, commit()), and the two
layers of a state dir that carry one (user-fs.tmk, user-code.tmk) without an engine. The tests that need an engine are in
test_runtime.py and test_tc_tools.py."""
import json
import os
import random
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import layers as L
from tmk import manifest as M
from tmk import userfs as U

ABI = b"\x07" * 32
OTHER_ABI = b"\x08" * 32


def cap(name="x", kind="command", example="x FILE", about="does x"):
    return M.Capability(kind, name, example, about)


def entry(gen=1, by="user", reason="made it", at="2026-12-13T00:00:00Z"):
    return M.Entry(gen, at, by, reason)


def man(gen=1, caps=(), log=None, body="b" * 32, summary="a layer"):
    return M.Manifest(summary, tuple(caps), gen, tuple(log or [entry(gen)]), body)


def change(by="user", reason="changed it", summary="a layer", caps=()):
    return M.Change(by, reason, summary, tuple(caps))


# ------------------------------------------------------------------ the pieces refuse what they must
@pytest.mark.parametrize("bad", [
    {"kind": "verb"}, {"kind": ""}, {"name": ""}, {"name": " "}, {"name": "a\nb"}, {"name": "a" * 65}, {"name": "a\x1bb"},
    {"example": ""}, {"example": "x\ny"}, {"example": "x" * 201}, {"example": "x\x00"}, {"example": "a\u202eb"},
    {"about": "x" * 201}, {"about": "a\tb"}, {"about": "a\ud800"},
])
def test_a_capability_refuses_a_bad_field(bad):
    with pytest.raises(M.ManifestError):
        cap(**bad)


@pytest.mark.parametrize("bad", [
    {"gen": 0}, {"gen": -1}, {"gen": True}, {"gen": 1.0}, {"gen": 2 ** 53}, {"gen": "1"},
    {"at": ""}, {"at": "x" * 65}, {"at": "a\nb"}, {"by": ""}, {"by": "b" * 65}, {"reason": ""}, {"reason": "r" * 201},
    {"reason": "two\nlines"},
])
def test_an_entry_refuses_a_bad_field(bad):
    with pytest.raises(M.ManifestError):
        entry(**bad)


def test_a_manifest_refuses_a_bad_shape():
    for kw in ({"summary": ""}, {"summary": " "}, {"summary": "x" * 241}, {"summary": "a\nb"}, {"body": ""}, {"body": "x" * 33},
               {"gen": 0}, {"gen": True}):
        with pytest.raises(M.ManifestError):
            man(**kw)
    with pytest.raises(M.ManifestError):
        man(caps=[cap("a"), cap("a")])                                   # one capability, one name
    man(caps=[cap("a", "command"), cap("a", "rule")])                    # the same name of another kind is another capability
    with pytest.raises(M.ManifestError):
        man(caps=[cap(f"c{i}") for i in range(M.CAPABILITIES_MAX + 1)])
    for log in ([], [entry(1), entry(2)], [entry(2), entry(2)], [entry(2), entry(1), entry(1)],
                [entry(i) for i in range(14, 0, -1)]):
        with pytest.raises(M.ManifestError):
            M.Manifest("s", (), log[0].generation if log else 1, tuple(log), "b")
    man(gen=14, log=[entry(i) for i in range(14, 2, -1)])                # the last twelve are enough


def test_a_manifest_that_is_too_big_is_refused_when_it_is_encoded():
    caps = [cap(f"tool{i}", example="tool" + str(i) + " " + "x" * 190, about="y" * 200) for i in range(200)]
    with pytest.raises(M.ManifestError, match="bytes"):
        man(caps=caps).encode()


def test_a_manifest_round_trips_with_unicode():
    m = man(3, [cap("q", example="q Ünïcode ✓", about="日本語")], [entry(3), entry(2), entry(1, reason="café")], summary="é ✓")
    assert M.Manifest.decode(m.encode()) == m
    assert m.encode() == M.Manifest.decode(m.encode()).encode()          # canonical: the same bytes again


# ------------------------------------------------------------------ hostile bytes to decode: only ManifestError, never another exception
GOOD = man(2, [cap("a"), cap("b", "rule")], [entry(2), entry(1)])


def _mutate(rng, doc):
    """A copy of the valid manifest document with one thing wrong."""
    doc = json.loads(json.dumps(doc))
    pick = rng.choice(["drop", "type", "extra", "caps", "log"])
    keys = list(doc)
    if pick == "drop":
        del doc[rng.choice(keys)]
    elif pick == "type":
        doc[rng.choice(keys)] = rng.choice([None, 1, 1.5, -1, "x", [], {}, True, [1], {"a": 1}, "x" * 300, 2 ** 70, "\x00"])
    elif pick == "extra":
        doc[rng.choice(["x", "kind", "__class__", ""])] = rng.choice([1, "a", None])
    elif pick == "caps":
        doc["capabilities"] = rng.choice([None, {}, "x", [1], [None], [[]], [{}], [{"kind": "command"}], [{"kind": 1, "name": 2, "example": 3}],
                                          [{"kind": "command", "name": "a", "example": "a", "about": "", "x": 1}], 5])
    else:
        doc["changelog"] = rng.choice([None, {}, "x", [1], [None], [{}], [{"generation": "1"}], [], 5,
                                       [{"generation": 2, "updated_at": 1, "proposed_by": 2, "reason": 3}]])
    return doc


@pytest.mark.parametrize("raw", [
    b"", b"\x00", b"\xff\xfe\xfd", b"{", b"[]", b"null", b"true", b"1", b'"x"', b"{}", b'{"a":', b"\xef\xbb\xbf{}",
    b'{"summary":"s","capabilities":[],"generation":1,"changelog":[],"body":"b"}',
    b'{"summary":"s","capabilities":[],"generation":NaN,"changelog":[],"body":"b"}',
    b'{"summary":"s","capabilities":[],"generation":1e999,"changelog":[],"body":"b"}',
    b'{"summary":"s\\ud800","capabilities":[],"generation":1,"changelog":[{"generation":1,"updated_at":"t","proposed_by":"u","reason":"r"}],"body":"b"}',
    b'{"summary":"s","capabilities":"abc","generation":1,"changelog":[],"body":"b"}',
    b"[" * 100000, b'{"a":' * 100000, b"9" * 5000, b'{"generation":' + b"9" * 5000 + b"}", b"\x00" * 70000,
    b'{"summary":"\xc3\x28","capabilities":[],"generation":1,"changelog":[],"body":"b"}',
])
def test_decode_refuses_hostile_bytes(raw):
    with pytest.raises(M.ManifestError):
        M.Manifest.decode(raw)


def test_decode_refuses_every_mutation_and_random_bytes():
    rng = random.Random(15)
    doc = json.loads(GOOD.encode())
    for _ in range(600):
        raw = json.dumps(_mutate(rng, doc)).encode()
        try:
            M.Manifest.decode(raw)
        except M.ManifestError:
            pass                                                         # any other exception would fail the test
    blob = GOOD.encode()
    for _ in range(400):                                                 # flipped, cut and inserted bytes of a valid document
        b = bytearray(blob)
        for _ in range(rng.randint(1, 4)):
            b[rng.randrange(len(b))] = rng.randrange(256)
        cut = rng.choice([len(b), rng.randrange(len(b))])
        try:
            M.Manifest.decode(bytes(b[:cut]))
        except M.ManifestError:
            pass
    for _ in range(200):
        try:
            M.Manifest.decode(rng.randbytes(rng.randint(0, 300)))
        except M.ManifestError:
            pass
    assert M.Manifest.decode(blob) == GOOD                               # and the real one still reads


def test_decode_accepts_bytes_like_input_and_describe_never_raises(tmp_path):
    assert M.Manifest.decode(bytearray(GOOD.encode())) == GOOD
    assert M.Manifest.decode(memoryview(GOOD.encode())) == GOOD
    lay = L.Layer(L.LayerType.USER_FS, ABI, b"", manifest=b"junk")
    assert M.describe(lay) is None and M.describe(L.Layer(L.LayerType.USER_FS, ABI, b"")) is None
    assert M.describe(L.Layer(L.LayerType.USER_FS, ABI, b"", manifest=GOOD.encode())) == GOOD


# ------------------------------------------------------------------ advance(): the next manifest
def test_advance_starts_at_generation_one_and_counts_up():
    first = M.advance(None, b"body", change(summary="s", caps=[cap("a")]))
    assert first.generation == 1 and first.body == M.body_digest(b"body") and [c.name for c in first.capabilities] == ["a"]
    assert [(e.generation, e.proposed_by, e.reason) for e in first.changelog] == [(1, "user", "changed it")]
    second = M.advance(first, b"body2", M.Change("brain:x", "other"))
    assert second.generation == 2 and second.summary == "s" and second.capabilities == first.capabilities    # None keeps what it said
    assert [e.generation for e in second.changelog] == [2, 1]


def test_advance_with_nothing_to_say_about_a_new_layer_is_refused():
    with pytest.raises(M.ManifestError):
        M.advance(None, b"x", M.Change("user", "why"))                   # no summary: a layer must describe itself


def test_the_same_author_and_reason_in_a_row_take_one_changelog_entry():
    m = M.advance(None, b"0", change(by="host", reason="saved the files", summary="s"))
    for i in range(1, 40):
        m = M.advance(m, b"%d" % i, change(by="host", reason="saved the files"))
    assert m.generation == 40 and [(e.generation, e.reason) for e in m.changelog] == [(40, "saved the files")]
    m = M.advance(m, b"x", change(by="user", reason="built it"))
    assert [e.generation for e in m.changelog] == [41, 40]


def test_the_changelog_keeps_the_last_twelve_changes():
    m = None
    for i in range(30):
        m = M.advance(m, b"%d" % i, change(reason=f"change {i}", summary="s"))
    assert m.generation == 30 and len(m.changelog) == M.CHANGELOG_MAX
    assert [e.generation for e in m.changelog] == list(range(30, 18, -1))


# ------------------------------------------------------------------ check(): every refusal, and what it lets through
def history(n, reason="r{}"):
    m = None
    for i in range(n):
        m = M.advance(m, b"b%d" % i, change(reason=reason.format(i), summary="s"))
    return m


def swapped(m, **kw):
    d = {"summary": m.summary, "capabilities": m.capabilities, "generation": m.generation, "changelog": m.changelog, "body": m.body}
    d.update(kw)
    return M.Manifest(**d)


def test_check_accepts_the_honest_successor():
    old = history(3)
    new = M.advance(old, b"next", change(reason="next"))
    M.check(old, new, b"next")
    M.check(None, M.advance(None, b"x", change(summary="s")), b"x")
    twelve = history(12)
    M.check(twelve, M.advance(twelve, b"y", change(reason="y")), b"y")   # the oldest entry leaves: that is not rewriting
    merged = M.advance(old, b"m", change(reason=old.changelog[0].reason, by=old.changelog[0].proposed_by))
    assert len(merged.changelog) == len(old.changelog)
    M.check(old, merged, b"m")                                           # the same author and reason again: one entry


def test_check_refuses_a_manifest_that_does_not_describe_the_body():
    old = history(2)
    new = M.advance(old, b"body", change(reason="x"))
    with pytest.raises(M.ManifestError, match="does not describe this layer's content"):
        M.check(old, new, b"another body")


def test_check_refuses_a_skipped_or_repeated_generation():
    old = history(2)
    for gen in (2, 4, 9):
        log = (entry(gen, reason="x"), *old.changelog)
        with pytest.raises(M.ManifestError, match="generation"):
            M.check(old, M.Manifest("s", (), gen, log, M.body_digest(b"b")), b"b")
    with pytest.raises(M.ManifestError, match="generation is 5; the next one is 1"):
        M.check(None, M.Manifest("s", (), 5, (entry(5),), M.body_digest(b"b")), b"b")


def test_check_refuses_to_rewrite_the_history():
    old = history(5)
    new = M.advance(old, b"n", change(reason="n"))
    body = b"n"
    drop_all = swapped(new, changelog=new.changelog[:1])
    drop_tail = swapped(new, changelog=new.changelog[:3])
    forged = swapped(new, changelog=(new.changelog[0], entry(5, by="someone", reason="forged"), *new.changelog[2:]))
    dropped_head = swapped(new, changelog=(new.changelog[0], *old.changelog[1:]))          # takes the last change out, not the same author
    for bad in (drop_all, drop_tail, forged, dropped_head):
        with pytest.raises(M.ManifestError, match="rewrites the layer's change history"):
            M.check(old, bad, body)
    # the same cheat dressed as a merge: the head has the author and reason of the last entry, but older entries are gone
    same = M.advance(old, body, change(by=old.changelog[0].proposed_by, reason=old.changelog[0].reason))
    with pytest.raises(M.ManifestError, match="history"):
        M.check(old, swapped(same, changelog=same.changelog[:1]), body)
    with pytest.raises(M.ManifestError):                                                     # reordering is not even a manifest
        swapped(new, changelog=(new.changelog[0], new.changelog[2], new.changelog[1], *new.changelog[3:]))


def test_check_refuses_capabilities_that_are_not_the_names_of_the_layer():
    m = M.advance(None, b"x", change(summary="s", caps=[cap("a"), cap("b")]))
    M.check(None, m, b"x", names=["a", "b"])
    M.check(None, m, b"x", names=["b", "a", "a"])                        # order and repeats do not matter
    M.check(None, m, b"x", names=None)                                   # the layer has no list to compare with
    with pytest.raises(M.ManifestError, match="it does not describe c"):
        M.check(None, m, b"x", names=["a", "b", "c"])
    with pytest.raises(M.ManifestError, match="it describes the missing b"):
        M.check(None, m, b"x", names=["a"])
    with pytest.raises(M.ManifestError, match="it does not describe z; it describes the missing a, b"):
        M.check(None, m, b"x", names=["z"])
    empty = M.advance(None, b"x", change(summary="s"))
    with pytest.raises(M.ManifestError):
        M.check(None, empty, b"x", names=["tool"])
    M.check(None, empty, b"x", names=[])


# ------------------------------------------------------------------ commit(): the one writer
def leftovers(d):
    return sorted(n for n in os.listdir(d) if ".tmp." in n)


def test_commit_writes_reads_back_and_says_nothing_when_nothing_changed(tmp_path):
    path = str(tmp_path / "l.tmk")
    m1 = M.commit(path, L.LayerType.MEMORY, b"body", ABI, change(summary="s", caps=[cap("a")]), names=["a"])
    assert m1.generation == 1
    lay = L.read_layer(path, L.LayerType.MEMORY)
    assert lay.payload == b"body" and M.describe(lay) == m1 and lay.flags & L.FLAG_MANIFEST and lay.private
    raw, mtime = Path(path).read_bytes(), os.stat(path).st_mtime_ns
    assert M.commit(path, L.LayerType.MEMORY, b"body", ABI, change(reason="again", summary="s", caps=[cap("a")]), names=["a"]) is None
    assert M.commit(path, L.LayerType.MEMORY, b"body", ABI, M.Change("user", "again")) is None      # None keeps summary and capabilities
    assert Path(path).read_bytes() == raw and os.stat(path).st_mtime_ns == mtime                       # no write at all
    m2 = M.commit(path, L.LayerType.MEMORY, b"body 2", ABI, change(reason="new body", summary="s", caps=[cap("a")]), names=["a"])
    assert m2.generation == 2 and L.read_layer(path).payload == b"body 2"
    two = [cap("a"), cap("b")]
    m3 = M.commit(path, L.LayerType.MEMORY, b"body 2", ABI, change(reason="new capability", summary="s", caps=two), names=["a", "b"])
    assert m3.generation == 3 and [e.generation for e in m3.changelog] == [3, 2, 1]                   # a new capability alone is a change
    m4 = M.commit(path, L.LayerType.MEMORY, b"body 2", OTHER_ABI, change(reason="new rom", summary="s", caps=two), names=["a", "b"])
    assert m4.generation == 4 and L.read_layer(path).base_abi_hash == OTHER_ABI                      # a new ROM stamp alone is a change
    assert leftovers(tmp_path) == []


def test_commit_takes_the_stamp_as_hex_text_too(tmp_path):
    path = str(tmp_path / "l.tmk")
    assert M.commit(path, L.LayerType.USER_CODE, b"{}", ABI.hex(), change(summary="s")) is not None
    assert L.read_layer(path).base_abi_hash == ABI
    assert M.commit(path, L.LayerType.USER_CODE, b"{}", ABI.hex(), change(summary="s")) is None
    assert M.commit(path, L.LayerType.USER_CODE, b"{}", OTHER_ABI.hex(), change(summary="s")) is not None
    with pytest.raises(L.LayerError):
        M.commit(path, L.LayerType.USER_CODE, b"{}", b"short", change(summary="s"))
    assert L.read_layer(path).base_abi_hash == OTHER_ABI


def test_a_refused_commit_changes_nothing_and_never_runs_before_write(tmp_path):
    path = str(tmp_path / "l.tmk")
    M.commit(path, L.LayerType.USER_FS, b"one", ABI, change(summary="s", caps=[cap("a")]), names=["a"])
    raw, seen = Path(path).read_bytes(), []
    for names in (["a", "b"], [], ["z"]):
        with pytest.raises(M.ManifestError):
            M.commit(path, L.LayerType.USER_FS, b"two", ABI, change(reason="no", summary="s", caps=[cap("a")]), names=names,
                     before_write=lambda: seen.append(1))
    with pytest.raises(M.ManifestError):
        M.commit(path, L.LayerType.USER_FS, b"two", ABI, change(reason="no", summary="", caps=[cap("a")]))   # an empty summary
    with pytest.raises(L.LayerError):
        M.commit(path, L.LayerType.USER_FS, b"two", b"x" * 31, change(reason="no", summary="s"))
    assert Path(path).read_bytes() == raw and seen == [] and leftovers(tmp_path) == []
    M.commit(path, L.LayerType.USER_FS, b"two", ABI, change(reason="yes", summary="s", caps=[cap("a")]), names=["a"],
             before_write=lambda: seen.append(Path(path).read_bytes() == raw))
    assert seen == [True]                                                # the old file is still there when before_write runs


def test_a_failing_before_write_leaves_the_old_file(tmp_path):
    path = str(tmp_path / "l.tmk")
    M.commit(path, L.LayerType.USER_FS, b"one", ABI, change(summary="s"))
    raw = Path(path).read_bytes()

    def boom():
        raise OSError("disk full")
    with pytest.raises(OSError):
        M.commit(path, L.LayerType.USER_FS, b"two", ABI, change(reason="x", summary="s"), before_write=boom)
    assert Path(path).read_bytes() == raw and leftovers(tmp_path) == []


def test_commit_does_not_replace_a_read_only_layer(tmp_path):
    path = str(tmp_path / "security.tmk")
    L.write_layer(path, L.LayerType.SECURITY, b"rules", ABI, flags=L.FLAG_READ_ONLY, manifest=man(1, [cap("r", "rule")]).encode())
    raw = Path(path).read_bytes()
    with pytest.raises(L.LayerError, match="read-only"):
        M.commit(path, L.LayerType.SECURITY, b"other rules", ABI, change(summary="s"))
    assert Path(path).read_bytes() == raw


def test_commit_starts_again_over_a_damaged_layer_or_a_damaged_manifest(tmp_path):
    path = str(tmp_path / "l.tmk")
    for junk in (b"", b"TMK2", b"garbage" * 30):
        Path(path).write_bytes(junk)
        assert M.commit(path, L.LayerType.USER_FS, b"new", ABI, change(summary="s")).generation == 1
        assert L.read_layer(path).payload == b"new"
    L.write_layer(path, L.LayerType.USER_FS, b"old", ABI, manifest=b'{"not": "a manifest"}')
    m = M.commit(path, L.LayerType.USER_FS, b"old", ABI, change(summary="s"))   # same body, but the old manifest says nothing true
    assert m.generation == 1 and M.describe(L.read_layer(path)) == m
    L.write_layer(path, L.LayerType.USER_FS, b"old", ABI)                        # an older build: no manifest at all
    assert M.commit(path, L.LayerType.USER_FS, b"old", ABI, change(summary="s")).generation == 1


def test_commit_makes_a_private_layer_readable_by_the_owner_only(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX permissions")
    path = str(tmp_path / "l.tmk")
    M.commit(path, L.LayerType.USER_FS, b"x", ABI, change(summary="s"), mode=0o600)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# ------------------------------------------------------------------ layers.py: the manifest block
def test_the_manifest_block_is_bounds_checked_when_a_layer_is_read(tmp_path):
    good = L.encode_layer(L.LayerType.USER_CODE, b"body", ABI, manifest=man().encode())
    lay = L.decode_layer(good)
    assert lay.payload == b"body" and lay.manifest == man().encode() and lay.flags & L.FLAG_MANIFEST

    def with_area(area, flags=L.FLAG_MANIFEST):
        h0 = L.HEADER.pack(L.MAGIC, L.FORMAT_VERSION, L.ABI_VERSION, int(L.LayerType.USER_CODE), flags, 0, ABI, len(area), 0)
        return L.HEADER.pack(L.MAGIC, L.FORMAT_VERSION, L.ABI_VERSION, int(L.LayerType.USER_CODE), flags, 0, ABI, len(area),
                             L._checksum(h0, area)) + area
    for area in (b"", b"\x01", b"\x00\x00\x00\x00body", L._LEN.pack(1 << 31) + b"x", L._LEN.pack(10) + b"short",
                 L._LEN.pack(L.MAX_MANIFEST + 1) + b"x" * (L.MAX_MANIFEST + 1)):
        data = with_area(area)
        with pytest.raises(L.LayerError):
            L.decode_layer(data)
        p = tmp_path / "x.tmk"
        p.write_bytes(data)
        with pytest.raises(L.LayerError):
            L.read_head(str(p))
    with pytest.raises(L.LayerError, match="at most"):
        L.encode_layer(L.LayerType.USER_CODE, b"", ABI, manifest=b"m" * (L.MAX_MANIFEST + 1))


def test_read_head_reads_the_manifest_without_the_body_and_refuses_damage(tmp_path):
    p = tmp_path / "l.tmk"
    p.write_bytes(L.encode_layer(L.LayerType.USER_FS, b"B" * 100_000, ABI, manifest=man().encode()))
    head = L.read_head(str(p))
    assert head.payload == b"" and M.describe(head) == man() and head.layer_type == L.LayerType.USER_FS and head.private
    p.write_bytes(L.encode_layer(L.LayerType.USER_FS, b"B", ABI))
    assert L.read_head(str(p)).manifest == b""                          # an older layer: no manifest, no error
    good = p.read_bytes()
    for bad in (b"", good[:10], good[:-1], good + b"x", b"XXXX" + good[4:], good[:4] + b"\x09\x00" + good[6:],
                good[:8] + b"\x63\x00" + good[10:]):                      # short, cut, grown, bad magic, bad version, unknown type
        p.write_bytes(bad)
        with pytest.raises(L.LayerError):
            L.read_head(str(p))
    with pytest.raises(L.LayerError):
        L.read_head(str(tmp_path / "missing.tmk"))
    with pytest.raises(L.LayerError):
        L.read_head(str(tmp_path))                                       # a folder


def test_private_layers_are_flagged_whatever_the_caller_passes():
    for t in L.PRIVATE_TYPES:
        assert L.decode_layer(L.encode_layer(t, b"x", ABI, flags=0)).flags & L.FLAG_PRIVATE
    assert not L.decode_layer(L.encode_layer(L.LayerType.USER_CODE, b"x", ABI)).flags & L.FLAG_PRIVATE


# ------------------------------------------------------------------ user-fs.tmk and user-code.tmk without an engine
def fs_with(**files):
    fs = U.UserFS()
    for k, v in files.items():
        fs.set_file("/home/" + k, v)
    return fs


def test_user_fs_gets_a_manifest_that_never_holds_what_the_user_wrote(tmp_path):
    st = U.StateDir(tmp_path / "s")
    secret = b"hunter2-super-secret-line"
    fs = fs_with(**{"my-diary.txt": secret})
    fs.docs = {"/memory/note.json": b'{"x": "also-private-text"}'}
    assert U.save_userfs(st, fs, ABI, by="host", reason="saved the files")
    lay = L.read_layer(st.fs_path)
    m = M.describe(lay)
    assert m and m.generation == 1 and m.changelog[0].proposed_by == "host" and lay.private and lay.flags & L.FLAG_MANIFEST
    assert U.UserFS.decode(lay.payload) == fs
    assert [c.name for c in m.capabilities] == ["files"] and m.body == M.body_digest(lay.payload)
    assert b"hunter2" not in lay.manifest and b"diary" not in lay.manifest and b"private-text" not in lay.manifest
    assert not U.save_userfs(st, fs, ABI)                                # unchanged: no write, the manifest as it was
    assert M.describe(L.read_layer(st.fs_path)) == m
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(st.fs_path).st_mode) == 0o600


def test_user_fs_generation_and_changelog_follow_the_writes(tmp_path):
    st = U.StateDir(tmp_path / "s")
    fs = fs_with(a=b"1")
    U.save_userfs(st, fs, ABI)
    for i in range(5):
        fs.set_file("/home/a", b"v%d" % i)
        U.save_userfs(st, fs, ABI, rotate=False)
    m = M.describe(L.read_layer(st.fs_path))
    assert m.generation == 6 and [(e.generation, e.reason) for e in m.changelog] == [(6, "saved the files")]
    fs.set_file("/home/a", b"other")
    U.save_userfs(st, fs, ABI, by="user", reason="restored a file")
    assert [e.generation for e in M.describe(L.read_layer(st.fs_path)).changelog] == [7, 6]


def test_user_fs_keeps_its_documents_and_stamp_and_reads_an_older_file(tmp_path):
    st = U.StateDir(tmp_path / "s")
    fs = fs_with(a=b"1")
    fs.docs = {"/ui/pin.json": b"{}"}
    U.save_userfs(st, fs, ABI)
    mine = fs_with(a=b"2")                                               # docs None: keep the file's documents and its stamp
    U.save_userfs(st, mine, None)
    back = L.read_layer(st.fs_path)
    assert U.UserFS.decode(back.payload).docs == {"/ui/pin.json": b"{}"} and back.base_abi_hash == ABI
    L.write_layer(st.fs_path, L.LayerType.USER_FS, fs_with(a=b"old").encode(), OTHER_ABI)   # a file of an older build
    before = U.read_saved(st)
    assert U.load_userfs(st)[0].files() == {"/home/a": b"old"}
    assert U.save_userfs(st, fs_with(a=b"old"), OTHER_ABI)               # same files: only the manifest is new
    assert M.describe(L.read_layer(st.fs_path)).generation == 1 and U.read_saved(st) == before


def test_user_fs_rotates_for_a_real_change_only(tmp_path):
    st = U.StateDir(tmp_path / "s")
    fs = fs_with(a=b"1")
    U.save_userfs(st, fs, ABI)
    assert st.slot_files(U.FS_NAME) == []
    fs.set_file("/home/a", b"2")
    U.save_userfs(st, fs, ABI)
    assert len(st.slot_files(U.FS_NAME)) == 1
    fs.set_file("/home/a", b"3")
    U.save_userfs(st, fs, ABI, rotate=False)
    assert len(st.slot_files(U.FS_NAME)) == 1 and L.read_layer(st.slot_files(U.FS_NAME)[0]).payload == fs_with(a=b"1").encode()


def journal_file(st, *entries):
    os.makedirs(st.code_dir, exist_ok=True)
    path = os.path.join(st.code_dir, "ext_tools.json")
    with open(path, "w") as f:
        json.dump(list(entries), f)
    return path


def tool(name, usage=None, kind="tas"):
    return {"kind": kind, "name": name, "frame": "x", **({"usage": usage} if usage else {})}


def caps_of(st):
    return {c.name: (c.example, c.about) for c in M.describe(L.read_layer(st.code_path)).capabilities}


def test_user_code_lists_the_journal_with_usage_and_follows_it(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("wc2", "wc2 FILE"), tool("plain"), {"kind": "wfs", "path": "/home/f", "data": ""}, tool("old", kind="text"))
    assert U.commit_usercode(st, j, "host", "created the layer", ABI, {"tools": []}).generation == 1
    got = caps_of(st)
    assert list(got) == ["wc2", "plain", "old"] and got["wc2"][0] == "wc2 FILE" and got["plain"][0] == "plain" and "weights" in got["plain"][1]
    assert U.commit_usercode(st, j, "host", "again") is None             # the journal as it was: no write
    journal_file(st, tool("wc2", "wc2 FILE"), tool("plain"), tool("new", "new A B"))
    m = U.commit_usercode(st, j, "user", "added the tool new")
    assert m.generation == 2 and list(caps_of(st)) == ["wc2", "plain", "new"]      # `old` left the journal: it leaves the manifest
    assert caps_of(st)["new"][0] == "new A B"
    assert json.loads(L.read_layer(st.code_path).payload)["tools"] == [] and L.read_layer(st.code_path).base_abi_hash == ABI


def test_user_code_usage_carries_over_when_the_journal_has_none(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("keep", "keep THIS"))
    U.commit_usercode(st, j, "host", "x", ABI, {})
    journal_file(st, tool("keep"))                                       # rebuilt from its source after a new base kernel: no usage in the entry
    U.commit_usercode(st, j, "host", "rebuilt")
    assert caps_of(st)["keep"][0] == "keep THIS"
    journal_file(st, tool("keep", "somebody else's line"))               # a usage that does not start with the name is not trusted
    U.commit_usercode(st, j, "host", "again")
    assert caps_of(st)["keep"][0] == "keep THIS"
    journal_file(st, tool("keep", "keep " + "x" * 300))
    U.commit_usercode(st, j, "host", "again 2")
    assert caps_of(st)["keep"][0] == "keep THIS"


def test_user_code_gives_an_older_layer_its_manifest_and_repairs_a_missing_tool(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("a"))
    L.write_layer(st.code_path, L.LayerType.USER_CODE, b'{"tools": []}', ABI)          # made by an older build
    assert U.commit_usercode(st, j, "host").generation == 1 and list(caps_of(st)) == ["a"]
    assert M.describe(L.read_layer(st.code_path)).changelog[0].reason.startswith("described")
    journal_file(st, tool("a"), tool("b", "b X"))                                       # a kill after the splice and before the commit
    m = U.commit_usercode(st, j, "host")
    assert m.generation == 2 and caps_of(st)["b"][0] == "b X" and m.changelog[0].reason == "repaired the list of tools"
    assert len(st.slot_files(U.CODE_NAME)) == 1                                         # only the first manifest rotated: it was a new format


def test_f4_9_a_tool_with_another_frame_and_the_same_usage_leaves_a_changelog_line_and_a_layer_without_the_digest_loads_as_before(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("a", "a FILE"))
    L.write_layer(st.code_path, L.LayerType.USER_CODE, b'{"tools": []}', ABI)            # made before the digest existed
    assert U.load_usercode(st) == (ABI, {"tools": []})                                   # it loads as before
    U.commit_usercode(st, j, "host")
    assert U.commit_usercode(st, j, "host", "x") is None                                 # the same journal again: nothing to say
    man = M.describe(L.read_layer(st.code_path))
    assert man.changelog[0].reason == "described the layer, made by an older build" and "frames" in json.loads(L.read_layer(st.code_path).payload)
    L.write_layer(st.code_path, L.LayerType.USER_CODE, b'{"tools": []}', ABI, manifest=L.read_layer(st.code_path).manifest)     # a manifest, no digest
    assert U.commit_usercode(st, j, "host").changelog[0].reason == "recorded the digest of the tools"
    slots = len(st.slot_files(U.CODE_NAME))
    journal_file(st, {**tool("a", "a FILE"), "frame": "y"})                              # replaced by another frame, the usage is the same
    m = U.commit_usercode(st, j, "brain:claude", "replaced the tool a")
    assert (m.changelog[0].proposed_by, m.changelog[0].reason) == ("brain:claude", "replaced the tool a") and caps_of(st)["a"][0] == "a FILE"
    assert len(st.slot_files(U.CODE_NAME)) == slots                                      # a tool's change is not a change of the layer's stamp
    assert U.commit_usercode(st, j, "host", "again") is None


def test_user_code_manifest_refresh_does_not_push_out_the_previous_rom_slot(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st)
    L.write_layer(st.code_path, L.LayerType.USER_CODE, b'{"tools": ["old rom"]}', OTHER_ABI)
    U.commit_usercode(st, j, "host", "moved the tools onto the new base kernel", ABI, {"tools": []})   # the real change: the old file is slot 1
    slot = st.slot_files(U.CODE_NAME)
    assert len(slot) == 1 and L.read_layer(slot[0]).base_abi_hash == OTHER_ABI
    for i in range(6):                                                   # six tools, one refresh each
        journal_file(st, *[tool(f"t{k}") for k in range(i + 1)])
        assert U.commit_usercode(st, j, "user", f"added the tool t{i}")
    slot = st.slot_files(U.CODE_NAME)
    assert len(slot) == 1 and L.read_layer(slot[0]).base_abi_hash == OTHER_ABI and len(caps_of(st)) == 6
    U.commit_usercode(st, j, "host", "rebuilt", ABI, {"tools": [1]})   # a new body is a real change: the slots shift
    assert len(st.slot_files(U.CODE_NAME)) == 2


def test_user_code_does_nothing_without_a_stamp_or_a_readable_journal(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("a"))
    assert U.commit_usercode(st, j, "host") is None and not os.path.exists(st.code_path)    # no layer and no stamp to give it
    U.commit_usercode(st, j, "host", "x", ABI, {})
    raw = Path(st.code_path).read_bytes()
    Path(j).write_text("{broken")
    assert U.commit_usercode(st, j, "host") is None and Path(st.code_path).read_bytes() == raw
    os.unlink(j)
    assert U.commit_usercode(st, j, "host").generation == 2 and caps_of(st) == {}           # no journal: no tools


def test_user_code_refuses_a_list_too_big_to_describe(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("a"))
    U.commit_usercode(st, j, "host", "x", ABI, {})
    journal_file(st, *[tool(f"t{i}", f"t{i} " + "x" * 150) for i in range(400)])    # 400 tools: more than 64 KiB of manifest
    raw = Path(st.code_path).read_bytes()
    with pytest.raises(L.LayerError):
        U.commit_usercode(st, j, "host")
    assert Path(st.code_path).read_bytes() == raw                        # refused: the layer as it was


def test_check_tool_runs_before_anything_is_built(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("have"))
    assert U.check_tool(j, "wc2", "wc2 FILE", "user") == "wc2 FILE"
    assert U.check_tool(j, "wc2", "", "user") == "wc2" and U.check_tool(j, "wc2", "  ", "host") == "wc2"
    assert U.check_tool(j, "wc2", "wc2", "brain:openai") == "wc2"
    for by in ("brain:x", "brain"):
        for usage in ("", "   ", None):
            with pytest.raises(ValueError, match="brain needs a usage"):
                U.check_tool(j, "wc2", usage, by)
    for usage in ("other FILE", "wc2x FILE", " wc2 FILE", "wc2 FILE ", "wc2\nFILE", "wc2 \x1b[31m", "wc2 " + "x" * 200, "wc2 \u202e", 5):
        with pytest.raises(ValueError, match="usage"):
            U.check_tool(j, "wc2", usage, "user")
    for by in ("", "b" * 65, "a\nb", None, 7):
        with pytest.raises(ValueError, match="author"):
            U.check_tool(j, "wc2", "wc2", by)
    journal_file(st, *[tool(f"t{i}", f"t{i} " + "x" * 150) for i in range(400)])
    with pytest.raises(ValueError, match="too big"):
        U.check_tool(j, "wc2", "wc2 FILE", "user")
    os.unlink(j)
    assert U.check_tool(j, "wc2", "wc2 FILE", "user") == "wc2 FILE"
    assert not os.path.exists(st.code_path)                              # a check writes nothing


def test_the_journal_is_only_read_and_its_unknown_keys_are_ignored(tmp_path):
    """A journal entry may carry keys this build does not know (a source, a pack): they are neither needed nor changed."""
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, {**tool("a", "a X"), "source": "/src/a.c", "pack": "p1", "nested": {"k": [1, 2]}}, {**tool("b"), "pack": "p1"})
    raw = Path(j).read_bytes()
    U.commit_usercode(st, j, "host", "x", ABI, {})
    assert list(caps_of(st)) == ["a", "b"] and caps_of(st)["a"][0] == "a X" and Path(j).read_bytes() == raw
    assert [t["name"] for t in U.journal_tools(j)] == ["a", "b"] and U.journal_tools(j)[0]["pack"] == "p1"


def test_the_manifest_can_be_rebuilt_from_a_journal_that_was_replaced_as_a_whole(tmp_path):
    st = U.StateDir(tmp_path / "s")
    j = journal_file(st, tool("a", "a X"), tool("b", "b Y"), tool("c"))
    U.commit_usercode(st, j, "host", "x", ABI, {})
    journal_file(st, tool("c"), tool("d", "d Z"), tool("e"), tool("a"))   # two gone, two new, one kept (no usage in the entry), one back
    m = U.commit_usercode(st, j, "host", "replaced the tools")
    assert list(caps_of(st)) == ["c", "d", "e", "a"] and caps_of(st)["a"][0] == "a X" and caps_of(st)["d"][0] == "d Z" and m.generation == 2
    journal_file(st)
    U.commit_usercode(st, j, "host", "emptied")
    assert caps_of(st) == {}
