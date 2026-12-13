"""tmk.store: the cockpit's documents live in user-fs.tmk (/ui, /memory) and <state>/cockpit (/sys). No engine."""
import os
import struct
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import userfs as U  # noqa: E402
from tmk.store import DirStore, open_store  # noqa: E402

H = bytes(range(32))


def _fs():
    fs = U.UserFS(cwd="/home/u")
    fs.set_dir("/home")
    fs.set_dir("/home/u")
    fs.set_file("/home/u/notes", b"keep me\n")
    return fs


def test_layers_without_documents_encode_exactly_as_before():
    fs = _fs()
    old = b"".join([b"UFS1", struct.pack("<IH", 3, 7), b"/home/u"]
                   + [struct.pack("<BHI", k, len(p), len(d)) + p.encode() + d
                      for p, k, d in (("/home", 0, b""), ("/home/u", 0, b""), ("/home/u/notes", 1, b"keep me\n"))])
    assert fs.encode() == old and U.UserFS(fs.entries, fs.cwd, docs={}).encode() == old
    back = U.UserFS.decode(old)
    assert back == fs and back.docs == {}                     # a file with no documents has known (no) documents
    withdocs = U.UserFS(fs.entries, fs.cwd, {"/ui/a.json": b"{}", "/memory/m": b"x"})
    back = U.UserFS.decode(withdocs.encode())
    assert back.docs == {"/ui/a.json": b"{}", "/memory/m": b"x"} and back.files() == fs.files() and back.tag() == fs.tag()


def test_documents_are_in_user_fs_and_sys_stays_a_directory(tmp_path):
    st = U.StateDir(str(tmp_path / "s"))
    store = open_store(st)
    assert store.get("/ui/a.json") is None and store.list() == [] and store.delete("/ui/a.json") is False
    U.save_userfs(st, _fs(), H)
    size = os.path.getsize(st.fs_path)
    store.put("/ui/a.json", b'{"a": 1}')
    store.put("/memory/notes/x", b"remember")
    store.put("/sys/history.json", b"[]")
    assert store.get("/ui/a.json") == b'{"a": 1}' and store.get("/sys/history.json") == b"[]"
    assert store.list() == ["/memory/notes/x", "/sys/history.json", "/ui/a.json"] and store.list("/ui") == ["/ui/a.json"]
    fs, warn = U.load_userfs(st)
    assert warn is None and fs.files() == _fs().files() and fs.cwd == "/home/u"      # a put never disturbs the file entries
    assert set(fs.docs) == {"/ui/a.json", "/memory/notes/x"} and os.path.getsize(st.fs_path) > size
    assert open(os.path.join(st.path, "cockpit", "sys", "history.json"), "rb").read() == b"[]"
    assert store.delete("/ui/a.json") is True and store.get("/ui/a.json") is None
    for bad in ("ui/a", "/ui/../x", "/.hidden", "/ui/"):
        with pytest.raises(ValueError):
            store.put(bad, b"x")
    assert isinstance(DirStore(str(tmp_path / "d")), DirStore)


def test_a_sync_that_does_not_know_the_documents_keeps_them(tmp_path):
    st = U.StateDir(str(tmp_path / "s"))
    open_store(st).put("/ui/a.json", b"{}")                   # before the first sync: a file with documents and no entries
    fs = _fs()                                                # what dump_live gives: docs None = unknown
    assert fs.docs is None and U.save_userfs(st, fs, H)
    back = U.load_userfs(st)[0]
    assert back.docs == {"/ui/a.json": b"{}"} and back.files() == fs.files()
    assert not U.save_userfs(st, _fs(), H)                    # nothing changed: not rewritten
    fs.docs = {}                                              # known: no documents
    U.save_userfs(st, fs, H)
    assert U.load_userfs(st)[0].docs == {}


def test_puts_and_syncs_from_many_threads_lose_nothing(tmp_path):
    st = U.StateDir(str(tmp_path / "s"))
    store = open_store(st)
    errors = []

    def put(i):
        try:
            for j in range(5):
                store.put(f"/ui/t{i}-{j}.json", b"%d" % j)
                store.put("/sys/scorecard.json", b"%d" % i)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def sync():
        try:
            for _ in range(20):
                U.save_userfs(st, _fs(), H)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=put, args=(i,)) for i in range(4)] + [threading.Thread(target=sync)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    fs = U.load_userfs(st)[0]
    assert len(fs.docs) == 20 and fs.files() == _fs().files()
    assert len([p for p in store.list() if p.startswith("/ui/")]) == 20
