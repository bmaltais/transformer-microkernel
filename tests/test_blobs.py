"""tmk/blobs.py and the UFS2 payload of tmk/userfs.py: the chunk store, big files in user-fs.tmk, the order of a save, and the gc (no engine)."""

import hashlib
import json
import os
import random
import struct
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import blobs as B  # noqa: E402
from tmk import layers as L  # noqa: E402
from tmk import userfs as U  # noqa: E402

H = bytes(range(32))


def text(n, seed=1):
    rnd = random.Random(seed)
    block = bytes(rnd.choice(range(32, 127)) for _ in range(997))
    return (block * (n // 997 + 1))[:n]


@pytest.fixture
def state(tmp_path):
    return U.StateDir(str(tmp_path / "s"))


# ------------------------------------------------------------------ the store
def test_put_get_has_and_the_layout(tmp_path):
    s = B.BlobStore(str(tmp_path / "b"))
    h = s.put(b"hello")
    assert h == hashlib.sha256(b"hello").digest() and s.get(h) == b"hello" and s.has(h) and s.has(h, 5) and not s.has(h, 6)
    assert s.file(h) == str(tmp_path / "b" / h.hex()[:2] / h.hex()) and oct(os.stat(s.file(h)).st_mode & 0o777) == "0o600"
    assert s.put(b"") == hashlib.sha256(b"").digest() and s.get(s.put(b"")) == b""
    assert sorted(s.hashes()) == sorted([h, hashlib.sha256(b"").digest()])
    assert not s.has(b"\0" * 32) and not s.has(b"short") and not s.has(None)
    assert not [f for _, _, fs in os.walk(tmp_path / "b") for f in fs if ".tmp." in f]


def test_a_chunk_that_is_there_is_not_rewritten(tmp_path):
    s = B.BlobStore(str(tmp_path / "b"))
    h = s.put(b"once")
    st = os.stat(s.file(h))
    os.utime(s.file(h), (1, 1))
    assert s.put(b"once") == h and s.put(b"once", sync=False) == h
    assert os.stat(s.file(h)).st_ino == st.st_ino and os.stat(s.file(h)).st_mtime == 1
    with open(s.file(h), "wb") as f:                                        # one of another size is a damaged one: put repairs it
        f.write(b"on")
    assert not s.has(h, 4) and s.put(b"once") == h and s.get(h) == b"once"


def test_get_checks_the_hash_and_says_what_is_wrong(tmp_path):
    s = B.BlobStore(str(tmp_path / "b"))
    h = s.put(b"payload")
    with open(s.file(h), "r+b") as f:
        f.write(b"X")
    with pytest.raises(B.BlobDamaged):
        s.get(h)
    os.unlink(s.file(h))
    with pytest.raises(B.BlobMissing):
        s.get(h)
    for bad in (b"short", None, "text", 5):
        with pytest.raises(B.BlobError):
            s.get(bad)
    os.makedirs(os.path.dirname(s.file(h)), exist_ok=True)
    os.mkdir(s.file(h))                                                    # unreadable: a folder where the chunk should be
    with pytest.raises(B.BlobDamaged):
        s.get(h)


def test_a_put_that_fails_leaves_no_temp_file_and_no_chunk(tmp_path, monkeypatch):
    s = B.BlobStore(str(tmp_path / "b"))

    def boom(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        s.put(b"data")
    monkeypatch.undo()
    assert list(s.hashes()) == [] and not [f for _, _, fs in os.walk(tmp_path / "b") for f in fs]


def test_a_spill_is_flushed_by_sync(tmp_path, monkeypatch):
    s = B.BlobStore(str(tmp_path / "b"))
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    h = s.put(b"spilled", sync=False)
    assert synced == [] and s.get(h) == b"spilled" and h in s._unsynced
    s.sync()
    assert synced and not s._unsynced
    n = len(synced)
    s.sync()
    assert len(synced) == n
    d = s.put(b"durable")
    assert len(synced) > n and d not in s._unsynced
    k = len(synced)
    s.put(b"durable")                                                      # there already, and flushed again: an earlier process may not have
    assert len(synced) > k


def test_a_chunk_an_earlier_process_spilled_and_never_flushed_is_flushed_by_this_ones_sync(tmp_path, monkeypatch):
    path = str(tmp_path / "b")
    B.BlobStore(path).put(b"spilled then killed", sync=False)             # the first process dies before its sync()
    s = B.BlobStore(path)
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    h = s.put(b"spilled then killed", sync=False)                         # the same chunk, there already and whole
    assert synced == [] and h in s._unsynced
    s.sync()
    assert synced and not s._unsynced


def test_gc_keeps_what_is_live_and_removes_the_rest(tmp_path):
    s = B.BlobStore(str(tmp_path / "b"))
    hs = [s.put(bytes([i]) * 10) for i in range(20)]
    old_tmp = os.path.join(os.path.dirname(s.file(hs[0])), "x" * 64 + ".tmp.1.2.3")
    new_tmp = os.path.join(os.path.dirname(s.file(hs[0])), "y" * 64 + ".tmp.1.2.4")
    for p in (old_tmp, new_tmp):
        open(p, "wb").write(b"half")
    os.utime(old_tmp, (time.time() - 7200, time.time() - 7200))
    junk = os.path.join(str(tmp_path / "b"), "readme")
    open(junk, "w").write("keep")
    assert s.gc(set(hs[:5])) == 15
    assert sorted(s.hashes()) == sorted(hs[:5]) and not os.path.exists(old_tmp) and os.path.exists(new_tmp) and os.path.exists(junk)
    assert all(s.get(h) for h in hs[:5]) and s.gc(set(hs[:5])) == 0
    assert B.BlobStore(str(tmp_path / "none")).gc(set()) == 0
    h = s.put(b"unsynced", sync=False)
    s.gc(set())
    assert not s.has(h) and not s._unsynced


# ------------------------------------------------------------------ UFS2
def test_a_state_of_small_files_is_the_same_bytes_as_before(state):
    fs = U.UserFS(cwd="/home")
    fs.set_dir("/home")
    fs.set_file("/home/a", b"x" * U.INLINE_MAX)
    assert fs.encode()[:4] == b"UFS1" and U.UserFS.decode(fs.encode()) == fs and fs.tag().older == () and fs.legacy_tag() == fs.tag()
    fs.set_file("/home/b", b"y" * (U.INLINE_MAX + 1))
    raw = fs.encode()
    assert raw[:4] == b"UFS2" and len(raw) < U.INLINE_MAX + 300 and fs.tag() != fs.legacy_tag() and fs.tag().older == (fs.legacy_tag(),)


def test_big_files_are_chunk_hashes_in_the_index(state):
    data = text(3 * B.CHUNK + 17)
    fs = U.UserFS(cwd="/")
    fs.set_file("/big", data)
    fs.set_file("/small", b"s")
    fs.set_file("/mid", text(100_000, 5))
    fs.docs = {"/ui/x": b"{}"}
    raw = fs.encode()
    assert len(raw) < 1500
    store = state.blobs
    fs.put_chunks(store)
    store.sync()
    back = U.UserFS.decode(raw, store, lazy_min=0)
    assert isinstance(back.files()["/big"], U.BigFile) and back.files()["/small"] == b"s" and back.docs == {"/ui/x": b"{}"}
    big = back.files()["/big"]
    assert isinstance(back.files()["/mid"], U.BigFile) and len(big) == big.size == len(data) and len(big.chunks) == 4
    assert big.bytes() == data and big == data and big != data[:-1] and big != b"x"
    assert big.read(B.CHUNK - 2, 5) == data[B.CHUNK - 2:B.CHUNK + 3] and big.read(len(data) - 3, 99) == data[-3:]
    assert big.read(len(data), 5) == b"" and big.read(-4, 2) == data[:0]
    assert big == U.BigFile(len(data), big.chunks) and back == fs and back.tag() == fs.tag() and back.encode() == raw
    eager = U.UserFS.decode(raw, store)                                    # at most LAZY_MIN: read in
    assert eager.files()["/mid"] == text(100_000, 5) and isinstance(eager.files()["/mid"], bytes) and isinstance(eager.files()["/big"], U.BigFile) and eager == back
    huge = U.UserFS()
    huge.entries["/h"] = (U.K_FILE, U.BigFile(U.LAZY_MIN + 1, [b"\1" * 32] * 3, store))
    assert isinstance(U.UserFS.decode(huge.encode(), store).files()["/h"], U.BigFile)
    nostore = U.UserFS.decode(raw)                                         # no store: nothing is read
    assert isinstance(nostore.files()["/big"], U.BigFile) and nostore.tag() == fs.tag()
    with pytest.raises(B.BlobError):
        nostore.files()["/big"].bytes()


def test_a_missing_chunk_is_told_when_the_file_is_read_not_at_decode(state):
    fs = U.UserFS()
    fs.set_file("/a", text(U.INLINE_MAX + 1))
    fs.set_file("/b", b"b")
    raw = fs.encode()
    back = U.UserFS.decode(raw, state.blobs)
    assert isinstance(back.files()["/a"], U.BigFile) and back.files()["/b"] == b"b"
    with pytest.raises(B.BlobMissing):
        back.files()["/a"].bytes()
    assert back.files()["/a"] != text(U.INLINE_MAX + 1) and back.tag() == fs.tag()


def test_decode_refuses_anything_odd(state):
    good = U.UserFS()
    good.set_file("/a", text(U.INLINE_MAX + 5))
    raw = good.encode()
    n = len(raw)
    pl = len("/a")
    head = 10 + 1 + 7 + pl                                                 # magic, count, cwd "/", record header, path
    assert raw[head:head + 8] == struct.pack("<Q", U.INLINE_MAX + 5)

    def rec(kind, path, body, magic=b"UFS2", cwd=b"/"):
        return magic + struct.pack("<IH", 1, len(cwd)) + cwd + struct.pack("<BHI", kind, len(path), len(body)) + path + body
    ok = rec(U.K_BLOB, b"/a", struct.pack("<Q", U.INLINE_MAX + 1) + b"\2" * 32)
    assert U.UserFS.decode(ok).files()["/a"].size == U.INLINE_MAX + 1
    for body in (struct.pack("<Q", U.INLINE_MAX) + b"\2" * 32,           # not big enough to be a blob
                 struct.pack("<Q", U.MAX_FILE + 1) + b"\2" * 32,
                 struct.pack("<Q", 2**64 - 1) + b"\2" * 32,
                 struct.pack("<Q", U.INLINE_MAX + 1) + b"\2" * 31,        # a hash short
                 struct.pack("<Q", U.INLINE_MAX + 1) + b"\2" * 64,        # one too many
                 struct.pack("<Q", 2 * B.CHUNK + 1) + b"\2" * 64,         # one too few
                 b"", b"\1" * 7, struct.pack("<Q", 0)):
        with pytest.raises(L.LayerError):
            U.UserFS.decode(rec(U.K_BLOB, b"/a", body))
    with pytest.raises(L.LayerError):                                       # K_BLOB is a UFS2 kind
        U.UserFS.decode(rec(U.K_BLOB, b"/a", struct.pack("<Q", U.INLINE_MAX + 1) + b"\2" * 32, magic=b"UFS1"))
    for bad in (raw[:-1], raw + b"x", raw[:11], b"UFS3" + raw[4:], b"", b"UFS2", raw[:head - 1], raw[:head + 4]):
        with pytest.raises(L.LayerError):
            U.UserFS.decode(bad)
    with pytest.raises(L.LayerError):
        U.UserFS.decode(rec(7, b"/a", b""))
    with pytest.raises(L.LayerError):
        U.UserFS.decode(rec(U.K_FILE, b"\xff\xfe", b""))
    rnd = random.Random(3)
    for _ in range(300):                                                    # flipped bytes either decode or raise LayerError
        b = bytearray(raw)
        for _ in range(rnd.randrange(1, 4)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        try:
            U.UserFS.decode(bytes(b))
        except L.LayerError:
            pass
    assert n == len(raw)


def test_the_tag_needs_no_store_and_is_the_same_for_bytes_and_a_big_file(state):
    fs = U.UserFS(cwd="/x")
    fs.set_file("/f", text(200_000))
    tag = fs.tag()
    fs.put_chunks(state.blobs)
    big = U.UserFS.decode(fs.encode(), None)
    assert isinstance(big.files()["/f"], U.BigFile) and big.tag() == tag
    fs.set_file("/f", text(200_000, 2))
    assert fs.tag() != tag
    fs.docs = {"/ui/a": b"1"}
    assert fs.tag() == U.UserFS(fs.entries, fs.cwd).tag()                    # documents are not in it


# ------------------------------------------------------------------ saving and loading
def test_save_load_restart_round_trip(state, tmp_path):
    fs = U.UserFS(cwd="/home/u")
    fs.set_dir("/home")
    fs.set_dir("/home/u")
    fs.set_file("/home/u/small", b"hello\n")
    fs.set_file("/home/u/mid", text(100_000))
    fs.set_file("/home/u/big", text(U.LAZY_MIN + 3 * B.CHUNK + 5, 2))
    assert U.save_userfs(state, fs, H) is True
    assert U.save_userfs(state, fs, H) is False                              # nothing changed: nothing written
    mtime = os.stat(state.fs_path).st_mtime_ns
    chunks = sorted(state.blobs.hashes())
    assert len(chunks) == 2 + 5 + 1       # mid: 2 chunks, big: 3 + LAZY_MIN/CHUNK + 1 = 6 chunks, none for the small one
    assert U.save_userfs(state, fs, H, rotate=False) is False and os.stat(state.fs_path).st_mtime_ns == mtime
    again = U.StateDir(state.path)                                           # a restart
    back, warn = U.load_userfs(again)
    assert warn is None and back == fs and back.tag() == fs.tag() and back.cwd == "/home/u"
    assert isinstance(back.files()["/home/u/big"], U.BigFile) and isinstance(back.files()["/home/u/mid"], bytes)
    assert back.files()["/home/u/big"].bytes() == text(U.LAZY_MIN + 3 * B.CHUNK + 5, 2) and U.read_saved(again) == fs
    back.set_file("/home/u/small", b"changed")                               # a save of the loaded state keeps the big file as it is
    n = len(list(again.blobs.hashes()))
    assert U.save_userfs(again, back, H) and len(list(again.blobs.hashes())) == n
    assert U.read_saved(again).files()["/home/u/big"] == text(U.LAZY_MIN + 3 * B.CHUNK + 5, 2)
    docs = U.UserFS(back.entries, back.cwd, {"/ui/a": b"{}"})
    U.save_userfs(again, docs, H)
    assert not U.save_userfs(again, U.UserFS(back.entries, back.cwd), H) and U.read_saved(again).docs == {"/ui/a": b"{}"}        # documents kept
    assert U.missing_files(again) == []


def test_the_chunks_are_written_and_flushed_before_the_index(state, monkeypatch):
    order = []
    real_put, real_sync, real_commit = B.BlobStore.put, B.BlobStore.sync, U.commit
    monkeypatch.setattr(B.BlobStore, "put", lambda self, data, sync=True: (order.append("put"), real_put(self, data, sync))[1])
    monkeypatch.setattr(B.BlobStore, "sync", lambda self: (order.append("sync"), real_sync(self))[1])
    monkeypatch.setattr(U, "commit", lambda *a, **k: (order.append("index"), real_commit(*a, **k))[1])
    fs = U.UserFS()
    fs.set_file("/a", text(2 * B.CHUNK + 1))
    U.save_userfs(state, fs, H)
    assert order == ["put", "put", "put", "sync", "index"]


def test_a_crash_between_the_chunks_and_the_index_leaves_the_old_index_whole(state, monkeypatch):
    old = U.UserFS()
    old.set_file("/a", text(2 * B.CHUNK + 1))
    U.save_userfs(state, old, H)
    before = open(state.fs_path, "rb").read()
    new = U.UserFS()
    new.set_file("/a", text(3 * B.CHUNK, 9))
    new.set_file("/b", text(B.CHUNK + 5, 8))

    def crash(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(U, "commit", crash)
    with pytest.raises(KeyboardInterrupt):
        U.save_userfs(state, new, H)
    monkeypatch.undo()
    assert open(state.fs_path, "rb").read() == before and len(list(state.blobs.hashes())) == 3 + 3 + 2
    back, warn = U.load_userfs(U.StateDir(state.path))
    assert warn is None and back == old
    removed = U.gc_blobs(state)                                              # the chunks nothing names are garbage
    assert removed == 5 and U.UserFS.decode(L.read_layer(state.fs_path).payload, state.blobs) == old
    assert U.save_userfs(state, new, H) and U.read_saved(state) == new


def test_missing_files_lists_what_cannot_be_read_back(state):
    fs = U.UserFS()
    fs.set_file("/ok", text(U.INLINE_MAX * 3, 1))
    fs.set_file("/gone", text(3 * B.CHUNK, 2))
    fs.set_file("/short", text(2 * B.CHUNK, 3))
    fs.set_file("/rotten", text(2 * B.CHUNK, 4))
    fs.set_file("/tiny", b"x")
    U.save_userfs(state, fs, H)
    assert U.missing_files(state) == []
    gone = U.UserFS.decode(L.read_layer(state.fs_path).payload, state.blobs, 0).files()
    os.unlink(state.blobs.file(gone["/gone"].chunks[1]))
    with open(state.blobs.file(gone["/short"].chunks[0]), "wb") as f:
        f.write(b"cut")
    with open(state.blobs.file(gone["/rotten"].chunks[0]), "r+b") as f:        # damaged but the right size: only a read finds it
        f.write(b"\0")
    assert U.missing_files(state) == ["/gone", "/short"]
    os.unlink(state.fs_path)
    assert U.missing_files(state) == []


# ------------------------------------------------------------------ gc
def saved(state, **files):
    fs = U.UserFS()
    for name, data in files.items():
        fs.set_file("/" + name, data)
    U.save_userfs(state, fs, H)
    return fs


def test_gc_keeps_what_the_index_the_slots_and_the_quarantined_copies_name(state):
    saved(state, a=text(2 * B.CHUNK, 1))
    saved(state, b=text(2 * B.CHUNK, 2))                                     # the first becomes slot 1
    saved(state, c=text(2 * B.CHUNK, 3))
    live = {name: [h for _, d in U.UserFS.decode(L.read_layer(p).payload, None, 0).files().items() for h in d.chunks]
            for name, p in (("c", state.fs_path), ("b", state.slot_files(U.FS_NAME)[0]), ("a", state.slot_files(U.FS_NAME)[1]))}
    kept = U.quarantine_file(state.fs_path)                                  # a copy set aside names its chunks as well
    saved(state, d=text(2 * B.CHUNK, 4))
    extra = [state.blobs.put(b"orphan one"), state.blobs.put(b"orphan two")]
    live_all = {h for hs in live.values() for h in hs}
    assert len(live_all) == 6 and os.path.exists(kept)
    assert len(list(state.blobs.hashes())) == 6 + 2 + 2
    assert U.gc_blobs(state, keep=extra[:1]) == 1 and extra[0] in set(state.blobs.hashes()) and extra[1] not in set(state.blobs.hashes())
    assert all(state.blobs.has(h) for h in live_all)
    assert U.gc_blobs(state) == 1 and extra[0] not in set(state.blobs.hashes())
    for i in range(5):                                                       # slots turn over: what falls off is garbage once the copy goes
        saved(state, **{f"n{i}": text(B.CHUNK + 1, 10 + i)})
    os.unlink(kept)
    n = U.gc_blobs(state)
    assert n > 0 and U.read_saved(state).files()["/n4"] == text(B.CHUNK + 1, 14)
    assert U.missing_files(state) == []
    for s in state.slot_files(U.FS_NAME):
        assert U.UserFS.decode(L.read_layer(s).payload, state.blobs).files()


def test_gc_deletes_nothing_when_a_layer_it_must_read_is_not_understood(state):
    saved(state, a=text(2 * B.CHUNK, 1))
    saved(state, b=text(2 * B.CHUNK, 2))
    orphan = state.blobs.put(b"orphan")
    total = len(list(state.blobs.hashes()))
    slot = state.slot_files(U.FS_NAME)[0]
    good_slot = open(slot, "rb").read()
    open(slot, "wb").write(good_slot[:-3])                                   # a slot that does not decode
    assert U.gc_blobs(state) is None and len(list(state.blobs.hashes())) == total
    open(slot, "wb").write(good_slot)
    good = open(state.fs_path, "rb").read()
    open(state.fs_path, "wb").write(b"junk" + good[4:])                      # the index itself is damaged
    assert U.gc_blobs(state) is None and len(list(state.blobs.hashes())) == total
    open(state.fs_path, "wb").write(good[:80])
    assert U.gc_blobs(state) is None
    open(state.fs_path, "wb").write(good)
    os.unlink(slot)
    os.mkdir(slot)                                                           # a slot that cannot be read (OSError)
    assert U.gc_blobs(state) is None and len(list(state.blobs.hashes())) == total
    os.rmdir(slot)
    open(slot, "wb").write(good_slot)
    assert U.gc_blobs(state) == 1 and orphan not in set(state.blobs.hashes())


def test_gc_ignores_a_quarantined_copy_that_does_not_decode_and_stops_for_one_it_cannot_read(state):
    saved(state, a=text(2 * B.CHUNK, 1))
    orphan = state.blobs.put(b"orphan")
    bad = state.fs_path + ".corrupt-1.2.3"
    open(bad, "wb").write(b"not a layer at all")
    broken = state.fs_path + ".corrupt-4.5.6"
    open(broken, "wb").write(L.encode_layer(L.LayerType.USER_FS, b"UFS2 but not really", H))
    other = state.fs_path + ".corrupt-7.8.9"
    open(other, "wb").write(L.encode_layer(L.LayerType.USER_CODE, b"{}", H))
    temp = state.fs_path + ".tmp.1.2.3"
    open(temp, "wb").write(b"half")
    assert U.gc_blobs(state) == 1 and orphan not in set(state.blobs.hashes())
    orphan = state.blobs.put(b"orphan")
    unreadable = state.fs_path + ".corrupt-0.0.0"
    os.mkdir(unreadable)
    assert U.gc_blobs(state) is None and orphan in set(state.blobs.hashes())
    os.rmdir(unreadable)


def test_gc_with_no_saved_state_keeps_only_what_a_session_names(state):
    keep = state.blobs.put(b"held by the session")
    state.blobs.put(b"nothing names this")
    assert U.gc_blobs(state, keep=[keep]) == 1 and list(state.blobs.hashes()) == [keep]


# ------------------------------------------------------------------ an older file
def test_a_ufs1_file_still_loads_and_its_pending_lines_still_match(state):
    fs = U.UserFS(cwd="/home")
    fs.set_dir("/home")
    fs.set_file("/home/a", b"small\n")
    fs.set_file("/home/big", b"B" * 50_000)                                  # inline in UFS1: the old tag hashed all of it
    old_payload = fs.encode(legacy=True)
    assert old_payload[:4] == b"UFS1" and len(old_payload) > 50_000
    old_tag = hashlib.sha256(old_payload).hexdigest()
    assert fs.legacy_tag() == old_tag and fs.tag() != old_tag and fs.tag().older == (old_tag,)
    L.write_layer(state.fs_path, L.LayerType.USER_FS, old_payload, H)        # what an older build wrote
    U.Pending(state.pending_path).add(old_tag, "echo x > /home/a")
    loaded, warn = U.load_userfs(state)
    assert warn is None and loaded == fs and loaded.files()["/home/big"] == b"B" * 50_000
    assert U.Pending(state.pending_path).lines(loaded.tag()) == (["echo x > /home/a"], 0)          # the tag carries the old one
    assert U.Pending(state.pending_path).lines(str(loaded.tag())) == ([], 1)                       # a plain string is the new tag alone
    assert U.Pending(state.pending_path).lines(old_tag) == (["echo x > /home/a"], 0) and U.Pending(state.pending_path).lines("other") == ([], 1)
    assert U.save_userfs(state, loaded, H) and L.read_layer(state.fs_path).payload[:4] == b"UFS2"       # upgraded by the next save
    assert U.read_saved(state) == fs and U.read_saved(state).tag().older == (old_tag,)
    U.Pending(state.pending_path).add(fs.tag(), "echo y")
    assert os.path.exists(state.pending_path)
    plain = U.UserFS(cwd="/")
    plain.set_file("/s", b"s")                                               # a state with no file over INLINE_MAX keeps its tag
    assert plain.tag().older == () and plain.tag() == hashlib.sha256(plain.encode(legacy=True)).hexdigest()
    json.dumps(plain.tag())


def test_saving_the_same_bytes_again_mends_a_damaged_chunk(tmp_path):
    s = B.BlobStore(tmp_path / "b")
    h = s.put(b"x" * 100)
    with open(s.file(h), "wb") as f:
        f.write(b"y" * 100)          # same size, other bytes
    with pytest.raises(B.BlobDamaged):
        s.get(h)
    assert s.put(b"x" * 100) == h and s.get(h) == b"x" * 100


def test_a_flush_the_disk_refuses_is_an_error(tmp_path, monkeypatch):
    s = B.BlobStore(tmp_path / "b")
    s.put(b"z" * 100, sync=False)

    def refuse(fd):
        raise OSError(5, "I/O error")
    monkeypatch.setattr(B.os, "fsync", refuse)
    with pytest.raises(OSError):
        s.sync()
