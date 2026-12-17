"""tmk/vfs.py: the host side of the host-backed file system, through the same calls the kernel makes (no engine)."""

import os
import random
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tmk import userfs as U
from tmk import vfs as V
from tmk.blobs import CHUNK, BlobStore

PATH_A, PATH_B, BUF = 0x100, 0x1100, 0x10000


class Mem:
    """The kernel's memory as the host sees it: bytes at addresses, and a request for one that does not exist raises."""

    def __init__(self, size=1 << 20):
        self.b = bytearray(size)

    def read(self, addr, n):
        if addr < 0 or n < 0 or addr + n > len(self.b):
            raise IndexError(addr)
        return bytes(self.b[addr:addr + n])

    def cstr(self, addr, limit):
        if addr < 0 or addr >= len(self.b):
            raise IndexError(addr)
        end = self.b.find(0, addr, addr + limit)
        return None if end < 0 else bytes(self.b[addr:end])

    def write(self, addr, data):
        if addr < 0 or addr + len(data) > len(self.b):
            raise IndexError(addr)
        self.b[addr:addr + len(data)] = data


class K:
    """What the kernel does, one method per op."""

    def __init__(self, vfs, mem=None):
        self.v, self.m = vfs, mem or Mem()

    def call(self, op, a=0, b=0, c=0, d=0):
        return self.v.call(op, a, b, c, d, self.m)

    def at(self, text, addr):
        raw = text if isinstance(text, bytes) else text.encode()
        self.m.b[addr:addr + len(raw) + 1] = raw + b"\0"
        return addr

    def open(self, path, mode=0, cwd=0):
        return self.call(V.OPEN, self.at(path, PATH_A), mode, 0, cwd)

    def put(self, node, off, data):
        self.m.b[BUF:BUF + len(data)] = data
        return self.call(V.WRITE, node, off, len(data), BUF)[0]

    def get(self, node, off, n):
        r = self.call(V.READ, node, off, n, BUF)[0]
        return bytes(self.m.b[BUF:BUF + r]) if r > 0 else r

    def mkdir(self, path, cwd=0):
        return self.call(V.MKDIR, self.at(path, PATH_A), 0, 0, cwd)[0]

    def unlink(self, path, cwd=0, rec=0):
        return self.call(V.UNLINK, self.at(path, PATH_A), rec, 0, cwd)[0]

    def stat(self, path, cwd=0):
        return self.call(V.STAT, self.at(path, PATH_A), 0, 0, cwd)

    def rename(self, old, new, cwd=0):
        return self.call(V.RENAME, self.at(old, PATH_A), self.at(new, PATH_B), 0, cwd)[0]

    def path(self, node, cap=4096):
        r = self.call(V.PATH, node, 0, cap, BUF)[0]
        return self.m.b[BUF:BUF + r].decode() if r >= 0 else r

    def page(self, node, cookie=0, until=1 << 30):
        r, nxt = self.call(V.READDIR, node, cookie, until, BUF)
        if r <= 0:
            return r, nxt, []
        recs = bytes(self.m.b[BUF:BUF + r]).split(b"\0")[:-1]
        return r, nxt, [(rec[0], rec[1:].decode()) for rec in recs]

    def names(self, node, until=1 << 30):
        out, cookie = [], 0
        while True:
            r, cookie2, recs = self.page(node, cookie, until)
            if r <= 0:
                return out
            out += recs
            cookie = cookie2

    def make(self, path, data=b"", cwd=0):
        node = self.open(path, 1, cwd)[0]
        assert node > 0 and self.put(node, 0, data) == len(data)
        return node


@pytest.fixture
def store(tmp_path):
    return BlobStore(str(tmp_path / "blobs"))


@pytest.fixture
def k(store):
    return K(V.VFS(None, store))


def pattern(n, seed=1):
    """n bytes of file text, a different one for each seed, whose chunks all differ."""
    rnd = random.Random(seed)
    block = bytes(rnd.choice(range(32, 127)) for _ in range(997))
    return (block * (n // 997 + 1))[:n]


# ------------------------------------------------------------------ the basics
def test_the_ops_on_one_file(k):
    assert k.mkdir("/home/u") == 0 and k.mkdir("/home/u") == -1       # exists
    node, size = k.open("/home/u/a.txt", 1)
    assert node > 2 and size == 0
    assert k.put(node, 0, b"hello\n") == 6 and k.put(node, 6, b"world\n") == 6
    assert k.get(node, 0, 100) == b"hello\nworld\n" and k.get(node, 6, 3) == b"wor" and k.get(node, 12, 5) == 0 == k.call(V.READ, node, 12, 5, BUF)[0]
    assert k.stat("/home/u/a.txt") == (node, 12) and k.stat("/home/u") == (k.stat("/home/u")[0], -1)
    assert k.path(node) == "/home/u/a.txt" and k.path(0) == "/"
    assert k.open("/home/u/a.txt", 0) == (node, 12) and k.open("/home/u/a.txt", 2) == (node, 12)
    assert k.open("/home/u/a.txt", 1) == (node, 0) and k.get(node, 0, 10) == 0
    assert k.open("/nope", 0)[0] == -1 and k.open("/home/u/a.txt/x", 1)[0] == -1 and k.open("/home/u", 1)[0] == -1
    assert k.open("/home/u", 0)[1] < 0                                        # a folder: no size, but where its listing ends
    assert k.unlink("/home/u/a.txt") == 0 and k.unlink("/home/u/a.txt") == -1 and k.unlink("/") == -1


def test_paths_are_read_as_the_kernel_reads_them(k):
    k.mkdir("/home/u")
    k.make("/home/u/f", b"x")
    home = k.stat("/home/u")[0]
    assert k.open("f", 0, home)[1] == 1 and k.open("./f", 0, home)[1] == 1 and k.open("../u//f", 0, home)[1] == 1
    assert k.open("../../../../home/u/f", 0, home)[1] == 1 and k.open("..", 0, 0)[0] == 0           # '..' of the root is the root
    assert k.open("/home//u/./f/", 0)[1] == 1 and k.open("", 0, home)[0] == home
    assert k.open("/home/u/f/..", 0)[0] == home                    # '..' after a file leads out of it, as namei does
    assert k.open("/home/missing/..", 0)[0] == -1                  # a missing part fails before '..' is read
    assert k.mkdir("/home/u/new/") == 0 and k.stat("/home/u/new")[1] == -1
    assert k.mkdir("/home/nodir/x") == -1 and k.mkdir("/home/u/f/x") == -1 and k.mkdir("/home/u/.") == -1 and k.mkdir("/home/u/..") == -1
    assert k.open("/home/u/f/..", 1)[0] == -1 and k.open("x", 0, 9999)[0] == -1       # a folder, then an unknown cwd


def test_names(k):
    for n in (1, 100, 255):
        assert k.open("/tmp/" + "a" * n, 1)[0] > 0
    assert k.open("/tmp/" + "a" * 256, 1)[0] == -1 and k.mkdir("/tmp/" + "b" * 256) == -1
    two = "é" * 127 + "x"                                                   # 255 bytes of UTF-8
    assert len(two.encode()) == 255 and k.open("/tmp/" + two, 1)[0] > 0 and k.open("/tmp/" + two + "y", 1)[0] == -1
    assert k.open("/tmp/" + "é" * 128, 1)[0] == -1                           # 256 bytes
    for bad in (b"/tmp/a\x01b", b"/tmp/a\x7fb", b"/tmp/a\tb", b"/tmp/\xff\xfe", b"/tmp/a\xc0\xaf"):
        assert k.call(V.OPEN, k.at(bad, PATH_A), 1, 0, 0)[0] == -1 and k.call(V.MKDIR, PATH_A, 0, 0, 0)[0] == -1
    assert k.open("/tmp/ünï/ç".replace("/ç", ""), 1)[0] > 0
    assert sorted(n for _, n in k.names(k.stat("/tmp")[0]))[:3] == ["a", "a" * 100, "a" * 255]
    assert k.call(V.OPEN, k.at(b"x" * 5000, PATH_A), 0, 0, 0)[0] == -1       # a path of more than PATH_MAX bytes


def test_more_than_256_files_in_a_folder_and_readdir_paging(k, monkeypatch):
    k.mkdir("/home/many")
    d = k.stat("/home/many")[0]
    ids = [k.open(f"/home/many/f{i:04d}", 1)[0] for i in range(600)]
    assert ids == sorted(ids) and len(set(ids)) == 600
    monkeypatch.setattr(V, "PAGE", 200)                                      # many small pages
    listed = k.names(d)
    assert [n for _, n in listed] == [f"f{i:04d}" for i in range(600)] and all(t == 1 for t, _ in listed)
    monkeypatch.setattr(V, "PAGE", 30)
    r, nxt, recs = k.page(d)
    assert nxt == ids[len(recs) - 1] and r == sum(len(n) + 2 for _, n in recs)
    assert k.page(d, ids[-1])[0] == 0 and k.page(d, 10**9)[0] == 0
    assert k.call(V.READDIR, ids[0], 0, 1 << 30, BUF)[0] == -1               # not a folder
    assert k.names(d, ids[3]) == listed[:3]                                  # up to what open said


def test_readdir_with_deletes_between_pages(k, monkeypatch):
    monkeypatch.setattr(V, "PAGE", 60)
    k.mkdir("/home/d")
    d = k.stat("/home/d")[0]
    for i in range(20):
        k.open(f"/home/d/n{i:02d}", 1)
    r, cookie, first = k.page(d)
    got = [n for _, n in first]
    assert got and len(got) < 20
    for n in got[1:] + ["n19", "n18"]:                                      # the entries behind the cookie, and two ahead of it, are gone
        assert k.unlink("/home/d/" + n) == 0
    k.open("/home/d/late", 1)                                               # a new one has a higher id: it is listed last
    rest = []
    while True:
        r, cookie, recs = k.page(d, cookie)
        if r <= 0:
            break
        rest += [n for _, n in recs]
    assert rest == [f"n{i:02d}" for i in range(len(got), 18)] + ["late"]


def test_file_and_folder_types_in_readdir_and_mount_order(store):
    fs = U.UserFS(cwd="/home/u")
    for d in ("/home/u", "/z", "/a/b", "/a", "/home"):
        fs.set_dir(d)
    for f in ("/z/2", "/a/b/1", "/z/1", "/home/u/x", "/a/0"):
        fs.set_file(f, b"x")
    v = V.VFS(fs, store)
    k = K(v)
    assert k.names(0) == [(2, "home"), (2, "z"), (2, "a"), (2, "tmp")]                      # the order of the entries, then the base folder it lacks
    assert [n for _, n in k.names(k.stat("/a")[0])] == ["b", "0"] and v.folders() == ["/a", "/home", "/tmp", "/z", "/a/b", "/home/u"]
    ids = [k.stat(p)[0] for p in ("/home", "/home/u", "/z", "/a", "/a/b", "/z/2", "/a/b/1", "/z/1", "/home/u/x", "/a/0", "/tmp")]
    assert ids == sorted(ids) and v.cwd == k.stat("/home/u")[0] and v.rejected == []
    assert not v.changed and v.snapshot(v.cwd).cwd == "/home/u"


def test_a_mount_skips_what_it_cannot_hold(store):
    fs = U.UserFS()
    fs.set_file("/ok", b"fine")
    fs.set_file("/bad", b"\x01protocol")
    fs.set_file("relative", b"x")
    fs.set_file("/a//b", b"x")
    fs.set_file("/" + "n" * 300, b"x")
    fs.set_file("/missing/parent", b"x")                                   # its folder is made
    v = V.VFS(fs, store)
    assert sorted(v.rejected) == sorted(["/bad", "relative", "/a//b", "/" + "n" * 300]) and v.read_file("/ok") == b"fine"
    assert v.read_file("/missing/parent") == b"x"


def test_a_mount_rejects_an_entry_under_a_file_and_never_raises(store):
    fs = U.UserFS()
    fs.set_file("/d", b"mine\n")
    fs.set_file("/d/f", b"x")
    fs.set_file("/d/e/f", b"x")
    v = V.VFS(fs, store)
    assert sorted(v.rejected) == ["/d/e/f", "/d/f"] and v.read_file("/d") == b"mine\n"


def test_a_listing_leaves_out_what_was_made_after_the_folder_was_opened_and_cookies_survive_deletes(k, monkeypatch):
    for n in "abc":
        k.make(f"/home/{n}")
    home, size = k.open("/home")                                                # the open says where its listing ends
    until = -1 - size
    k.make("/home/d")
    later = -1 - k.open("/home")[1]                                             # another open moves nothing for the first
    assert [n for _, n in k.names(home, until)] == ["a", "b", "c"] and [n for _, n in k.names(home, later)] == ["a", "b", "c", "d"]
    monkeypatch.setattr(V, "PAGE", 6)                                           # a page of two entries ("type name NUL")
    _, cookie, recs = k.page(home, 0, until)
    assert [n for _, n in recs] == ["a", "b"] and k.unlink("/home/a") == 0 and k.unlink("/home/c") == 0
    assert [n for _, n in k.page(home, cookie, until)[2]] == []                       # c is gone, d is newer than the open
    assert [n for _, n in k.names(home, later)] == ["b", "d"]           # the later open sees it


def test_a_working_folder_removed_in_this_turn_gives_no_relative_path_and_every_absolute_one_still_works(k):
    assert k.mkdir("/w") == 0
    w = k.stat("/w")[0]
    assert k.unlink("/w") == 0
    assert k.unlink(".", w) == -1 and k.stat("f", w)[0] == -1 and k.open("f", 1, w)[0] == -1 and k.mkdir("m", w) == -1
    assert k.stat("/home", w)[0] > 0 and k.mkdir("/w2", w) == 0 and k.v.fault is None


def test_dot_dot_out_of_a_folder_that_may_not_be_read_answers_the_same_whether_or_not_it_exists(store):
    v = V.VFS(None, store, read=("/notes", "/home"), write=("/",))
    k = K(v)
    with v.unscoped():
        v.write_file("/notes/a", b"mine")
        v.write_file("/notes/x/y", b"y")
        v.write_file("/secret/plan-b/x", b"hidden")
    for gone in ("plan-b", "plan-z", "nothing/deeper"):
        assert k.open(f"/secret/{gone}/../../notes/a")[0] == -3 and k.stat(f"/secret/{gone}/../../notes/a")[0] == -3        # one answer, a name that is there or not
        assert k.mkdir(f"/secret/{gone}/../../notes/d") == -3
    assert k.open("/secret/plan-b/..")[0] == -3
    assert k.open("/notes/../notes/a")[0] > 0 and k.open("/notes/x/../a")[0] > 0 and k.open("/home/../notes/a")[0] > 0     # leaving a readable folder is as it was
    assert k.open("/notes/..")[0] == -3 and k.open("/../notes/a")[0] > 0                                                      # the root is the root


def _chain(k, levels, fill):
    """Folders of 255-byte names one inside the other, made by relative paths (a path argument is 4 KiB at most, a chain is not): the id of the deepest."""
    here = 0
    for _ in range(levels):
        assert k.mkdir(chr(fill) * 255, here) == 0
        here = k.stat(chr(fill) * 255, here)[0]
    return here


def test_a_path_the_index_cannot_hold_is_refused_and_the_state_still_saves(store):
    v = V.VFS(None, store)
    k = K(v)
    deep = _chain(k, 255, 97)                                                       # 255 x 256 = 65280 bytes of path
    assert k.mkdir("b" * 255, deep) == -1 and k.open("f" * 255, 1, deep)[0] == -1   # 65280 + 256 is over 65535
    assert k.mkdir("d" * 200, deep) == 0                                            # 65481 fits
    assert v.snapshot(deep).encode()                                                # and the whole state still encodes (a 16-bit length)
    # a folder with deep children is not moved to where the children's paths would be too long
    h = V.VFS(None, store)
    j = K(h)
    assert _chain(j, 100, 97) > 0                                                   # /a.../a.../... 100 deep: 25600 bytes
    other = _chain(j, 160, 98)                                                      # 160 deep: 40960 bytes
    assert j.rename("/" + "a" * 255, "a" * 255, other) == -1                        # 40960 + 256 + 25344 under it
    assert j.mkdir("small", other) == 0 and j.mkdir("small/inner", other) == 0 and j.rename("small", "moved", other) == 0     # a small one goes
    assert h.snapshot(other).encode()


# ------------------------------------------------------------------ content
def test_a_file_over_128_kib_and_one_of_tens_of_mb_streamed_by_128_kib_writes(k, store):
    data = pattern(300_000)
    node = k.open("/home/big", 1)[0]
    for off in range(0, len(data), 131072):
        assert k.put(node, off, data[off:off + 131072]) == len(data[off:off + 131072])
    assert k.stat("/home/big") == (node, 300_000)
    for off, n in ((0, 10), (CHUNK - 3, 9), (131072 - 1, 2), (2 * CHUNK + 5, CHUNK), (299_990, 1000), (0, 300_000)):
        assert k.get(node, off, n) == data[off:off + n]
    assert k.put(node, 1000, b"MID") == 3 and k.get(node, 998, 7) == data[998:1000] + b"MID" + data[1003:1005]
    assert k.put(node, CHUNK - 1, b"XY") == 2 and k.get(node, CHUNK - 2, 4) == data[CHUNK - 2:CHUNK - 1] + b"XY" + data[CHUNK + 1:CHUNK + 2]
    v = k.v
    big = pattern(32 << 20, 2)
    node = k.open("/home/huge", 1)[0]
    peak = 0
    for off in range(0, len(big), 131072):
        assert k.put(node, off, big[off:off + 131072]) == 131072
        peak = max(peak, v.hot)
    assert v.hot <= V.SPILL_AT and peak <= V.SPILL_AT + 131072 and len(list(store.hashes())) > 300      # most of it went to the store
    assert v.total == 300_000 + len(big)
    for off in (0, CHUNK - 1, 16 << 20, len(big) - 5):
        assert k.get(node, off, 131072) == big[off:off + 131072]
    out, off = [], 0
    while off < len(big):
        piece = k.get(node, off, 1 << 18)
        assert len(piece) == min(1 << 18, len(big) - off)
        out.append(piece == big[off:off + len(piece)])
        off += len(piece)
    assert all(out)


def test_writes_are_checked(k):
    node = k.make("/home/f", b"abc")
    assert k.put(node, 4, b"x") == -1 and k.put(node, -1, b"x") == -1 and k.put(node, 3, b"d") == 1 and k.get(node, 0, 9) == b"abcd"
    assert k.call(V.WRITE, node, 0, -1, BUF)[0] == -1 and k.call(V.WRITE, node, 0, 1 << 40, BUF)[0] == -1
    assert k.call(V.WRITE, node, 0, 1, 1 << 40)[0] == -1 and k.call(V.WRITE, node, 0, 1, -5)[0] == -1 and k.call(V.WRITE, node, 0, 5, len(k.m.b) - 2)[0] == -1
    assert k.call(V.READ, node, -1, 1, BUF)[0] == -1 and k.call(V.READ, node, 0, -1, BUF)[0] == -1 and k.call(V.READ, node, 0, 2, 1 << 40)[0] == -1
    assert k.call(V.READ, node, 0, 2, len(k.m.b) - 1)[0] == -1
    assert k.put(node, 5, b"") == -1 and k.put(node, 0, b"") == 0 and k.put(node, 4, b"") == 0
    assert k.put(node, 0, b"a\x01b") == -1 and k.put(node, 0, b"\x00") == -1 and k.put(node, 0, b"\x1b[0m") == -1
    text = b"tab\there\nnl \xc3\xa9\xff\x7f"                                  # tab, newline, the bytes of UTF-8 and DEL (a typed line holds it) are file bytes
    assert k.put(node, 0, text) == len(text) and k.get(node, 0, 100) == text
    assert k.put(k.stat("/home")[0], 0, b"x") == -1 and k.get(k.stat("/home")[0], 0, 1) == -1 and k.put(99999, 0, b"x") == -1
    assert k.put(node, 2**31 - 2, b"x") == -1                                # a file has no holes
    assert V.MAX_FILE == 2**31 - 1


def test_a_pipe_is_a_nameless_stream_that_may_hold_any_byte(k):
    p = k.call(V.PIPE)[0]
    assert p > 0 and k.path(p) == -1
    data = pattern(400_000)
    for off in range(0, len(data), 131072):
        assert k.put(p, off, data[off:off + 131072]) > 0
    assert k.put(p, 400_000, b"\x01\x02") == 2 and k.get(p, 399_999, 9) == data[-1:] + b"\x01\x02"
    q = k.call(V.PIPE)[0]
    assert q > p and not k.v.changed and k.v.total == 400_002
    k.v.begin()
    assert k.get(p, 0, 1) == -1 and k.v.total == 0                           # a pipe lives for the turn


def test_node_ids_grow_and_are_reused_only_by_a_rollback(k):
    a = k.open("/tmp/a", 1)[0]
    k.unlink("/tmp/a")
    b = k.open("/tmp/a", 1)[0]
    assert b > a
    k.v.rollback()                                                           # the turn is undone, with the ids it gave
    c = k.open("/tmp/a", 1)[0]
    assert c == a


def test_a_removed_node_stays_readable_until_the_next_begin(k):
    k.v.begin()
    node = k.make("/tmp/f", b"data")
    k.v.begin()
    assert k.unlink("/tmp/f") == 0
    assert k.get(node, 0, 10) == b"data" and k.path(node) == -1 and k.open("/tmp/f", 0)[0] == -1
    assert k.put(node, 0, b"x") == -1
    k.v.begin()
    assert k.get(node, 0, 10) == -1 and k.v.total == 0


# ------------------------------------------------------------------ rename and unlink
def test_rename(k):
    k.mkdir("/home/a")
    k.mkdir("/home/b")
    f1 = k.make("/home/a/f", b"one")
    f2 = k.make("/home/b/f", b"two")
    assert k.rename("/home/a/f", "/home/a/g") == 0 and k.open("/home/a/f", 0)[0] == -1 and k.open("/home/a/g", 0)[0] == f1   # same node
    assert k.rename("/home/a/g", "/home/b/f") == 0                                # over a file
    assert k.open("/home/b/f", 0) == (f1, 3) and k.open("/home/a/g", 0)[0] == -1 and k.get(f2, 0, 9) == b"two" and k.path(f2) == -1
    assert k.rename("/home/b/f", "/home/b/f") == 0 and k.rename("/home/b/f", "/home/b/../b/f") == 0
    assert k.rename("/nope", "/home/x") == -1 and k.rename("/home/b/f", "/home/nodir/x") == -1 and k.rename("/home/b/f", "/home/b/f/x") == -1
    assert k.rename("/", "/home/x") == -1 and k.rename("/home/b/f", "/") == -1
    assert k.rename("/home/b/f", "/home/" + "n" * 256) == -1 and k.rename("/home/b/f", "/home/a\x01") == -1
    assert k.rename("/home/b/f", "/home/b") == -1                                  # a file over a folder
    k.mkdir("/home/c")
    assert k.rename("/home/c", "/home/b/f") == -1 and k.open("/home/c", 0)[1] < 0  # a folder over a file
    k.make("/home/a/deep", b"d")
    k.make("/home/c/inside", b"i")
    assert k.rename("/home/a", "/home/c") == -2                                    # over a folder that is not empty
    k.mkdir("/home/e")
    a = k.stat("/home/a")[0]
    assert k.rename("/home/e", "/home/a") == -2 and k.rename("/home/a", "/home/e") == 0           # over an empty folder
    assert k.stat("/home/e")[0] == a and k.open("/home/e/deep", 0)[1] == 1 and k.path(k.stat("/home/e/deep")[0]) == "/home/e/deep"
    assert k.open("/home/a", 0)[0] == -1


def test_a_folder_does_not_go_into_itself(k):
    k.mkdir("/home/a")
    k.mkdir("/home/a/b")
    k.mkdir("/home/a/b/c")
    assert k.rename("/home/a", "/home/a/x") == -1 and k.rename("/home/a", "/home/a/b/c/x") == -1 and k.rename("/home/a", "/home/a/b/c") == -1
    assert k.rename("/home/a/b", "/home/a/b/c/..") == 0
    assert k.rename("/home/a", "/home/a") == 0 and k.rename("/home/a/b/c", "/home/a/c") == 0 and k.rename("/home/a/b", "/home/a/b2") == 0
    assert k.path(k.stat("/home/a/b2")[0]) == "/home/a/b2" and k.open("/home/a/b", 0)[0] == -1


def test_unlink(k):
    k.mkdir("/home/a")
    k.make("/home/a/f", b"x")
    assert k.unlink("/home/a") == -2 and k.unlink("/home/a/f") == 0 and k.unlink("/home/a") == 0 and k.unlink("/home/a") == -1
    assert k.unlink("/home/nodir/x") == -1 and k.unlink("/home/..") == -1 and k.unlink("/.") == -1 and k.unlink("") == -1


# ------------------------------------------------------------------ rm -r: UNLINK with b = 1
def tree(k):
    for d in ("/home/d", "/home/d/a", "/home/d/a/b", "/home/d/empty"):
        assert k.mkdir(d) == 0
    k.make("/home/d/f", b"f")
    k.make("/home/d/a/g", b"gg")
    k.make("/home/d/a/b/h", b"hhh")
    k.make("/home/keep", b"k")


def test_unlink_with_b_1_removes_a_folder_and_all_it_holds_and_without_it_refuses_a_full_one(k):
    tree(k)
    assert k.unlink("/home/d") == -2 and k.unlink("/home/d/a") == -2 and k.stat("/home/d/a/b/h")[1] == 3      # the plain call is as it was
    assert k.unlink("/home/d/empty") == 0 and k.unlink("/home/d/f", rec=1) == 0                              # a file or an empty folder: either way
    assert k.unlink("/home/d", rec=1) == 0 and k.stat("/home/d") == (-1, 0) and k.stat("/home/d/a/b/h")[0] == -1
    assert k.stat("/home/keep")[1] == 1 and k.v.folders() == ["/home", "/tmp"] and k.v.count == 3 and k.v.total == 1
    assert k.unlink("/home/d", rec=1) == -1 and k.unlink("/", rec=1) == -1 and k.stat("/home/keep")[1] == 1


def test_rm_r_asks_the_scope_and_the_hook_for_every_path_and_one_no_removes_nothing(k):
    tree(k)
    seen, v = [], k.v
    v.begin()

    def refuse_one(path):
        seen.append(path)
        if path == "/home/d/a/b/h":
            raise RuntimeError("no")
    state0 = state(v)
    v.on_remove = refuse_one
    assert k.unlink("/home/d", rec=1) == V.E_POLICY and state(v) == state0              # the last path of the tree said no: nothing is gone
    seen.clear()
    v.on_remove = seen.append
    assert k.unlink("/home/d", rec=1) == 0 and set(seen) == {"/home/d", "/home/d/a", "/home/d/a/b", "/home/d/a/b/h", "/home/d/a/g", "/home/d/empty", "/home/d/f"}
    assert seen.index("/home/d/a/b/h") < seen.index("/home/d/a/b") < seen.index("/home/d/a") < seen.index("/home/d")      # what a folder holds is asked first
    v.on_remove = None
    v.rollback()                                                                       # an undo puts a folder back before what is in it
    assert state(v) == state0 and k.stat("/home/d/a/b/h")[1] == 3


def test_rm_r_outside_the_write_scope_removes_nothing(k):
    tree(k)
    before = state(k.v)
    for scope in (("/home/d/a",), ("/home/keep",), ("/tmp",), ()):
        with k.v.scoped(("/",), scope):
            assert k.unlink("/home/d", rec=1) == V.E_POLICY and k.unlink("/home", rec=1) == V.E_POLICY and k.unlink("/", rec=1) == V.E_POLICY, scope
        assert state(k.v) == before
    with k.v.scoped(("/",), ("/home/d",)):                                           # a scope that holds the folder holds all under it
        assert k.unlink("/home/d", rec=1) == 0 and k.stat("/home/keep")[1] == 1


# ------------------------------------------------------------------ rollback
def state(v):
    fs = v.snapshot()
    return ({p: (kd, bytes(d.bytes()) if isinstance(d, U.BigFile) else d) for p, (kd, d) in fs.entries.items()}, v.total, v.count)


def test_rollback_puts_back_every_kind_of_change(k):
    v = k.v
    k.mkdir("/home/keep")
    k.mkdir("/home/keep/sub")
    big = pattern(200_000)
    k.make("/home/keep/a", b"alpha")
    k.make("/home/keep/big", big)
    k.make("/home/other", b"o")
    v.begin()
    before, ids = state(v), set(v.nodes)
    assert not v.changed
    a = k.stat("/home/keep/a")[0]
    n = k.open("/home/new", 1)[0]
    k.put(n, 0, b"new")                                                     # a file made and written
    k.mkdir("/home/newdir")                                                 # a folder made
    k.put(a, 5, b" more")                                                   # an append
    k.put(k.stat("/home/keep/big")[0], 70000, b"PATCH")                     # a middle write of a big file
    k.open("/home/other", 1)                                                # a truncate
    k.unlink("/home/keep/a")                                                # a file removed
    assert k.rename("/home/keep/sub", "/home/moved") == 0                   # a folder moved
    k.rename("/home/other", "/home/keep/big")                               # a file over a file
    k.call(V.PIPE)
    assert v.changed and state(v) != before
    v.rollback()
    assert state(v) == before and not v.changed and k.get(a, 0, 20) == b"alpha"
    assert k.path(k.stat("/home/keep/sub")[0]) == "/home/keep/sub" and k.stat("/home/keep/big")[1] == 200_000 and v.total == before[1]
    assert set(v.nodes) == ids and v.folders() == ["/home", "/tmp", "/home/keep", "/home/keep/sub"]
    assert k.open("/home/new", 1)[0] == n                                   # the ids the turn gave are given again: the kernel went back too
    v.rollback()
    v.rollback()
    assert state(v) == before


def test_rollback_of_a_gigabyte_turn_keeps_chunk_lists_not_content(k, store):
    v = k.v
    node = k.make("/home/big", pattern(3 * CHUNK))
    v.begin()
    snap_before = [c.hash for c in v.nodes[node].chunks]
    one_mib = pattern(1 << 20, 5)
    for off in range(0, 64 << 20, 1 << 20):                                  # 64 MiB overwrite, 16 MiB past the end
        r = k.put(node, off, one_mib) if off <= v.nodes[node].size else -9
        assert r == len(one_mib)
    assert v.nodes[node].size == 64 << 20 and v.hot <= V.SPILL_AT
    held = sum(len(c) for c in v._held)
    assert held <= 3                                                          # the undo log holds the 3 old chunks, nothing more
    v.rollback()
    assert v.nodes[node].size == 3 * CHUNK and k.get(node, 0, 3 * CHUNK) == pattern(3 * CHUNK) and v.total == 3 * CHUNK and snap_before


def test_changed_is_false_until_a_file_changes(k):
    v = k.v
    v.begin()
    k.open("/tmp/x", 1)
    assert v.changed
    v.begin()
    assert not v.changed
    k.stat("/tmp/x")
    k.get(k.stat("/tmp/x")[0], 0, 5)
    k.names(0)
    k.open("/tmp/x", 0)
    k.open("/tmp/x", 1)                                                       # opens an empty file for writing: nothing changes
    k.call(V.PIPE)
    assert not v.changed
    k.put(k.open("/tmp/x", 2)[0], 0, b"x")
    assert v.changed
    v.rollback()
    assert not v.changed


# ------------------------------------------------------------------ scopes, hooks, limits
def test_scopes_bind_every_op(store):
    v = V.VFS(None, store)
    k = K(v)
    with v.unscoped():
        for d in ("/pub", "/work", "/secret", "/work/sub"):
            k.mkdir(d)
        pub, work, secret = k.make("/pub/p", b"public"), k.make("/work/w", b"work"), k.make("/secret/s", b"secret")
        k.make("/work/sub/x", b"x")
        pipe = k.call(V.PIPE)[0]
        ids = {p: k.stat(p)[0] for p in ("/pub", "/work")}
    ro_pub = {"read": ("/pub",), "write": ("/work",)}
    with v.scoped(**ro_pub):
        assert k.open("/pub/p", 0)[0] == pub and k.open("/secret/s", 0)[0] == -3 and k.open("/work/w", 0)[0] == -3
        assert k.open("/work/w", 2)[0] == work and k.open("/work/w", 1)[0] == work and k.open("/pub/p", 2)[0] == -3 and k.open("/secret/n", 1)[0] == -3
        assert k.open("/secret/missing", 0)[0] == -3 and k.open("/pub/missing", 0)[0] == -1                  # the scope speaks first
        assert k.open("../secret/s", 0, ids["/pub"])[0] == -3
        assert k.get(pub, 0, 9) == b"public" and k.get(secret, 0, 9) == -3 and k.get(work, 0, 9) == -3
        assert k.put(work, 0, b"W") == 1 and k.put(pub, 0, b"P") == -3 and k.put(secret, 0, b"S") == -3
        assert k.put(pipe, 0, b"free") == 4 and k.get(pipe, 0, 9) == b"free"                                  # a pipe has no path
        assert k.mkdir("/work/d") == 0 and k.mkdir("/pub/d") == -3 and k.mkdir("/secret/d") == -3
        assert k.unlink("/work/d") == 0 and k.unlink("/pub/p") == -3 and k.unlink("/secret/s") == -3 and k.unlink("/secret/nope") == -3
        assert k.stat("/pub/p")[0] == pub and k.stat("/secret/s")[0] == -3 and k.stat("/secret/nope")[0] == -3 and k.stat("/")[0] == -3
        assert k.path(pub) == "/pub/p" and k.path(secret) == -3 and k.path(0) == -3
        assert k.page(ids["/pub"])[0] > 0 and k.page(ids["/work"])[0] == -3 and k.page(0)[0] == -3
        assert k.rename("/work/w", "/work/w2") == -3                                                          # it may not be read, so it may not be moved
    # rename needs both ends in the write scope and the old one in the read scope, and what lies under a moved folder goes with it
    with v.scoped(("/pub", "/work"), ("/work",)):
        assert k.rename("/work/w", "/work/w2") == 0 and k.rename("/work/w2", "/pub/w") == -3 and k.rename("/work/w2", "/secret/w") == -3
        assert k.rename("/pub/p", "/work/p") == -3 and k.rename("/secret/s", "/work/s") == -3 and k.rename("/work/sub", "/work/sub2") == 0
        assert k.rename("/work/sub2", "/pub/sub2") == -3 and k.rename("/work/sub2", "/work/sub") == 0
        assert k.rename("/work", "/work2") == -3 and k.rename("/work/sub", "/work/../work/sub3") == 0
    with v.scoped(("/",), ("/work", "/pub")):
        assert k.rename("/secret", "/work/secret") == -3 and k.open("/work/w2", 0)[0] == work
    with v.scoped(("/work",), ("/",)):
        assert k.rename("/work/sub3", "/pub/moved") == 0 and k.get(secret, 0, 9) == -3
    with v.scoped(("/",), ("/",)):
        assert k.get(secret, 0, 9) == b"secret"
    with v.scoped((), ()):                                                    # an empty scope forbids everything
        assert k.open("/pub/p", 0)[0] == -3 and k.stat("/")[0] == -3
        with v.unscoped():
            assert k.open("/pub/p", 0)[0] == pub
    assert k.open("/secret/s", 0)[0] == secret                                 # the default scope is the whole tree


def test_host_helpers_bind_to_the_scopes_too(store):
    v = V.VFS(None, store)
    v.write_file("/pub/a", b"a")
    v.write_file("/secret/s", b"s")
    with v.scoped(("/pub",), ("/pub/new",)):
        assert v.read_file("/pub/a") == b"a" and v.listing("/pub") == [("a", 1, 1)]
        for call in (lambda: v.read_file("/secret/s"), lambda: v.write_file("/pub/a", b"x"), lambda: v.write_file("/pub/new/../a", b"x"),
                     lambda: v.write_file("/secret/new", b"x"), lambda: v.remove("/pub/a"),
                     lambda: v.listing("/secret")):
            with pytest.raises(V.VFSError) as e:
                call()
            assert e.value.code == -3
        v.write_file("/pub/new/x/y", b"deep")
        v.remove("/pub/new")
    assert v.read_file("/secret/s") == b"s" and not v.exists("/pub/new")


def test_on_write_is_called_once_per_path_before_the_change(store):
    seen = []
    v = V.VFS(None, store, on_write=lambda p: seen.append((p, v.exists(p))))
    k = K(v)
    n = k.open("/tmp/f", 1)[0]
    assert seen == [("/tmp/f", False)]                                         # asked before the file existed
    k.put(n, 0, b"a")
    k.put(n, 1, b"b")
    k.mkdir("/tmp/d")
    assert [p for p, _ in seen] == ["/tmp/f", "/tmp/d"]                        # the second write is not asked again
    k.open("/tmp/f", 1)                                                        # a truncate of a path already noted
    k.unlink("/tmp/d")
    k.rename("/tmp/f", "/tmp/g")
    assert [p for p, _ in seen] == ["/tmp/f", "/tmp/d", "/tmp/g"]
    v.begin()
    seen.clear()
    k.open("/tmp/g", 1)
    k.put(n, 0, b"z")
    assert [p for p, _ in seen] == ["/tmp/g"]
    k.rename("/tmp/g", "/tmp/h")
    assert [p for p, _ in seen] == ["/tmp/g", "/tmp/h"]                        # the new name of a rename is a write (g was written above); the old one is a removal (on_remove)
    v.begin()
    seen.clear()
    p = k.call(V.PIPE)[0]
    k.put(p, 0, b"pipe")
    k.open("/tmp/h", 0)
    k.get(n, 0, 1)
    assert seen == []                                                           # pipes and reads are not writes


def test_a_removal_goes_to_on_remove_every_time_and_never_to_on_write(store):
    seen, wrote = [], []
    v = V.VFS(None, store, on_write=wrote.append, on_remove=seen.append)
    k = K(v)
    k.make("/tmp/a", b"x")
    k.make("/tmp/d", b"")
    v.begin()
    wrote.clear()
    assert k.unlink("/tmp/a") == 0 and k.make("/tmp/a", b"y") is not None and k.unlink("/tmp/a") == 0
    assert seen == ["/tmp/a", "/tmp/a"] and wrote == ["/tmp/a"]                  # the second removal is told too; the new file is the one write
    v.remove("/tmp/d")
    assert seen[-1] == "/tmp/d" and wrote == ["/tmp/a"]                          # the host's remove is a removal as well


def test_an_exception_in_on_write_denies_the_op(store):
    deny = set()

    def hook(path):
        if path in deny:
            raise RuntimeError("no")
    v = V.VFS(None, store, on_write=hook, on_remove=hook)
    k = K(v)
    n = k.make("/tmp/ok", b"data")
    k.make("/tmp/old", b"o")
    v.begin()
    deny.update({"/tmp/no", "/tmp/old", "/tmp/dst"})
    before = state(v)
    assert k.open("/tmp/no", 1)[0] == -3 and k.mkdir("/tmp/no") == -3 and k.unlink("/tmp/old") == -3
    assert k.rename("/tmp/ok", "/tmp/dst") == -3 and k.rename("/tmp/old", "/tmp/fine") == -3
    assert state(v) == before and not v.changed
    v.begin()
    deny.add("/tmp/ok")
    assert k.put(n, 0, b"X") == -3 and k.open("/tmp/ok", 1)[0] == -3 and k.get(n, 0, 9) == b"data"
    deny.clear()
    assert k.put(n, 0, b"X") == 1                                               # a denied path is asked again, not remembered as allowed
    with pytest.raises(V.VFSError):
        deny.add("/tmp/x")
        v.write_file("/tmp/x", b"1")
    assert not v.exists("/tmp/x")


def test_limits(store):
    v = V.VFS(None, store, max_bytes=1000, max_files=5)
    k = K(v)
    a = k.make("/tmp/a", b"x" * 600)
    assert k.open("/tmp/b", 1)[0] > 0 and k.put(k.stat("/tmp/b")[0], 0, b"y" * 400) == 400
    assert k.put(a, 600, b"z") == -4 and k.put(a, 0, b"z" * 600) == 600                        # an overwrite needs no room
    assert k.open("/tmp/c", 1)[0] > 0 and k.mkdir("/tmp/d") == -4 and k.open("/tmp/e", 1)[0] == -4          # /tmp /home a b c = 5
    assert k.unlink("/tmp/c") == 0 and k.mkdir("/tmp/d") == 0
    assert k.open("/tmp/a", 1)[0] == a and k.put(a, 0, b"q" * 600) == 600 and k.put(a, 600, b"q") == -4         # a truncate gives its room back
    p = k.call(V.PIPE)[0]
    assert k.put(p, 0, b"p" * 100) == -4 and v.total == 1000                                    # a pipe counts for the turn
    v.begin()
    assert k.get(a, 0, 5) != -1
    with pytest.raises(V.VFSError) as e:
        v.write_file("/tmp/huge", b"h" * 5000)
    assert e.value.code == -4 and not v.exists("/tmp/huge")
    k2 = K(V.VFS(None, store, max_bytes=0, max_files=None))
    assert k2.open("/tmp/z", 1)[0] > 0 and k2.put(k2.stat("/tmp/z")[0], 0, b"x") == -4 and k2.put(k2.stat("/tmp/z")[0], 0, b"") == 0


def test_on_move_is_told_a_rename_before_anything_changes_and_an_exception_in_it_denies_it(store):
    seen, deny = [], set()

    def move(old, new):
        seen.append(("move", old, new, v.exists(old), v.exists(new)))
        if new in deny:
            raise RuntimeError("a label that cannot be stored")
    v = V.VFS(None, store, on_write=lambda p: seen.append(("write", p)), on_move=move, on_remove=lambda p: seen.append(("remove", p)))
    k = K(v)
    n = k.make("/tmp/a", b"data")
    v.begin()
    seen.clear()
    assert k.rename("/tmp/a", "/tmp/b") == 0
    assert seen == [("move", "/tmp/a", "/tmp/b", True, False), ("remove", "/tmp/a"), ("write", "/tmp/b")]       # told first, then the paths (the old name is a removal), then it happens
    seen.clear()
    assert k.rename("/tmp/nope", "/tmp/c") == -1 and k.rename("/tmp/b", "/tmp/b") == 0 and seen == []             # nothing renamed, nothing to tell
    deny.add("/tmp/d")
    v.begin()
    assert k.rename("/tmp/b", "/tmp/d") == -3 and k.get(n, 0, 9) == b"data" and v.exists("/tmp/b") and not v.exists("/tmp/d")
    v.write_file("/tmp/x", b"x")                                                                                 # the host's own work is no rename


def test_a_quota_refuses_growth_only_never_what_is_loaded_the_hosts_own_work_or_a_removal(store):
    fs = U.UserFS()
    fs.set_dir("/home")
    for i in range(6):
        fs.set_file(f"/home/f{i}", b"x" * 300)
    v = V.VFS(fs, store, max_bytes=1000, max_files=4)                                  # 1800 bytes and 8 names are in, past both limits
    k = K(v)
    assert len(v.snapshot().files()) == 6 and v.total == 1800 and v.count > 4        # it all loaded
    f0 = k.open("/home/f0", 0)[0]
    assert k.open("/home/new", 1)[0] == -4 and k.mkdir("/home/d") == -4               # no new name
    assert k.put(f0, 300, b"y") == -4 and k.put(f0, 0, b"z" * 300) == 300             # no growth, but an overwrite in place
    assert k.open("/home/f0", 1)[0] == f0 and k.put(f0, 0, b"w") == -4                # a truncate is allowed, and the file is empty then: the old content is
                                                                                       # gone and what it grows to is refused while the session is over its quota
    assert k.rename("/home/f1", "/home/g") == 0 and k.unlink("/home/f2") == 0
    with v.unscoped():
        v.write_file("/home/scratch", b"s" * 5000)                                     # a build's scratch is not refused
        v.write_file("/home/scratch2/deep/x", b"s")
    assert v.total > 1000 and v.exists("/home/scratch2/deep/x")
    with v.scoped(("/",), ("/",)):
        assert k.open("/home/another", 1)[0] == -4                                     # scoped(): the turn's rules, quota included
    v.begin()
    for name in ("/home/scratch", "/home/scratch2", "/home/f3", "/home/f4", "/home/f5", "/home/g"):
        v.remove(name)
    assert v.count <= 4 and k.open("/home/ok", 1)[0] > 0                               # under the limits again: growth works


def test_limits_hold_after_rollback_and_removal(store):
    v = V.VFS(None, store, max_bytes=100, max_files=4)
    k = K(v)
    v.begin()
    a = k.make("/tmp/a", b"a" * 100)
    assert k.put(a, 100, b"x") == -4 and k.open("/tmp/b", 1)[0] > 0 and k.open("/tmp/c", 1)[0] == -4
    k.unlink("/tmp/a")
    assert v.total == 0 and v.count == 3 and k.make("/tmp/b", b"b" * 100)
    v.rollback()
    assert v.total == 0 and v.count == 2
    assert k.get(a, 0, 1) == -1


# ------------------------------------------------------------------ spill, damaged and missing chunks
def test_spill_goes_to_the_store_and_snapshot_names_the_chunks(k, store):
    v = k.v
    data = pattern(10 * CHUNK + 123)
    n = k.make("/home/f", data)
    small = k.make("/home/small", b"tiny")
    assert v.hot == len(data) and len(list(store.hashes())) == 0
    fs = v.snapshot()
    assert v.hot == 0 and len(list(store.hashes())) == 11
    big = fs.files()["/home/f"]
    assert isinstance(big, U.BigFile) and big.size == len(data) and len(big.chunks) == 11 and big.bytes() == data
    assert fs.files()["/home/small"] == b"tiny" and all(store.get(h) for h in big.chunks)
    assert v.chunk_hashes() == set(big.chunks)
    assert k.get(n, CHUNK - 1, 2) == data[CHUNK - 1:CHUNK + 1] and k.put(n, 5, b"ZZ") == 2 and v.hot == CHUNK     # a write loads one chunk back as dirty
    assert v.snapshot().files()["/home/f"].bytes() == data[:5] + b"ZZ" + data[7:] and small


def test_a_file_that_shrinks_below_a_chunk_and_grows_again(k):
    n = k.make("/home/f", pattern(3 * CHUNK + 7))
    k.v.snapshot()
    k.open("/home/f", 1)
    assert k.stat("/home/f")[1] == 0 and k.v.hot == 0
    assert k.put(n, 0, b"again") == 5 and k.get(n, 0, 99) == b"again"
    n = k.make("/home/g", pattern(2 * CHUNK + 9))
    k.v.snapshot()
    k.v.nodes[n].truncate(CHUNK + 4)
    assert k.get(n, CHUNK - 2, 99) == pattern(2 * CHUNK + 9)[CHUNK - 2:CHUNK + 4]
    k.v.nodes[n].truncate(CHUNK)
    k.v.nodes[n].truncate(10)
    assert k.get(n, 0, 99) == pattern(2 * CHUNK + 9)[:10]


def test_a_damaged_or_missing_chunk_fails_its_reads_with_5_and_nothing_else(store):
    fs = U.UserFS()
    fs.set_file("/good", b"fine")
    other = pattern(2 * CHUNK + 5, 3)
    for h in (pattern(CHUNK, 1), pattern(CHUNK, 2), pattern(5, 9)):
        store.put(h)
    v0 = V.VFS(None, store)
    v0.write_file("/a", pattern(2 * CHUNK + 5, 1))
    v0.write_file("/b", other)
    fs = v0.snapshot()
    v = V.VFS(fs, store)
    k = K(v)
    a, b = k.stat("/a")[0], k.stat("/b")[0]
    hashes = fs.files()["/a"].chunks
    path = store.file(hashes[1])
    with open(path, "r+b") as f:                                              # damage the middle chunk of /a
        f.write(b"\x00")
    os.unlink(store.file(fs.files()["/b"].chunks[2]))                         # and lose the last chunk of /b
    with pytest.raises(V.VFSError) as e:
        v.read_file("/a")                                                      # the host's read says so too
    assert e.value.code == -5
    assert k.get(a, 0, 10) == pattern(2 * CHUNK + 5, 1)[:10] and k.get(a, CHUNK, 10) == -5 and k.get(a, CHUNK - 5, 10) == -5
    assert k.get(b, 0, CHUNK) == other[:CHUNK] and k.get(b, 2 * CHUNK, 5) == -5 and k.stat("/b")[1] == 2 * CHUNK + 5
    before = state_chunks(v)
    assert k.put(a, CHUNK + 3, b"patch") == -5 and k.put(b, 2 * CHUNK + 5, b"more") == -5 and k.put(b, 2 * CHUNK + 1, b"x") == -5
    assert state_chunks(v) == before and not v.changed                        # a refused write changes nothing
    assert k.put(a, 0, b"head") == 4 and k.get(a, 0, 8) == b"head" + pattern(2 * CHUNK + 5, 1)[4:8]       # an intact chunk takes writes
    assert k.put(a, CHUNK, pattern(CHUNK, 4)) == CHUNK and k.get(a, CHUNK, 5) == pattern(CHUNK, 4)[:5]     # a whole chunk replaces a bad one
    assert k.open("/b", 1)[0] == b and k.put(b, 0, b"new") == 3 and k.get(b, 0, 9) == b"new"             # truncating drops the bad chunk
    assert k.get(k.make("/good", b"fine"), 0, 9) == b"fine"


def state_chunks(v):
    return {i: ([(c.data, c.hash) for c in n.chunks], n.size) for i, n in v.nodes.items() if isinstance(n, V.MemFile)}


def test_a_chunk_of_another_length_than_the_index_says_is_damaged(store):
    h = store.put(b"x" * 10)
    fs = U.UserFS()
    fs.entries["/f"] = (U.K_FILE, U.BigFile(CHUNK + 5000, [h, store.put(b"y" * 5000)], store))
    k = K(V.VFS(fs, store))
    n = k.stat("/f")[0]
    assert k.get(n, 0, 5) == -5 and k.get(n, CHUNK, 5) == b"yyyyy"


# ------------------------------------------------------------------ the host's own view
def test_host_helpers(store):
    v = V.VFS(None, store)
    v.write_file("/home/u/a/b.txt", b"hello")
    assert v.read_file("/home/u/a/b.txt") == b"hello" and v.exists("/home/u/a") and not v.exists("/nope")
    assert v.listing("/home/u/a") == [("b.txt", 1, 5)] and v.listing("/home/u") == [("a", 2, -1)] and v.listing("/home/u/a/b.txt") is None
    assert v.listing("/nope") is None and v.folders() == ["/home", "/tmp", "/home/u", "/home/u/a"]
    assert not v.exists("/x") and not v.exists("/home/u/a/c") and v.exists("/")
    v.write_file("/home/u/a/b.txt", b"x" * 300_000)
    assert v.read_file("/home/u/a/b.txt") == b"x" * 300_000
    v.write_file("/home/u/a/b.txt", b"")
    assert v.read_file("/home/u/a/b.txt") == b""
    k = K(v)
    n = k.stat("/home/u/a/b.txt")[0]
    assert v.path_of(n) == "/home/u/a/b.txt" and v.path_of(0) == "/" and v.path_of(10**6) is None
    for bad in (lambda: v.write_file("/home/u/a", b"x"), lambda: v.write_file("/", b"x"), lambda: v.write_file("/home/u/a/b.txt/c", b"x"),
                lambda: v.write_file("/x/\x01", b"x"), lambda: v.write_file("/x", b"\x01"), lambda: v.read_file("/home/u/a"), lambda: v.read_file("/nope"),
                lambda: v.remove("/"), lambda: v.remove("/nope")):
        with pytest.raises(V.VFSError) as e:
            bad()
        assert e.value.code == -1
    for i in range(50):
        v.write_file(f"/home/u/many/d{i % 5}/f{i}", b"%d" % i)
    v.remove("/home/u/many")
    assert not v.exists("/home/u/many") and v.listing("/home/u") == [("a", 2, -1)]
    v.begin()
    assert v.total == 0 and v.count == 5
    v.remove("/home")
    assert v.folders() == ["/tmp"] and v.changed
    v.rollback()
    assert v.folders() == ["/home", "/tmp", "/home/u", "/home/u/a"]


def test_a_mounted_node_is_reached_through_the_same_calls(store):
    listed = []        # every time a mount is asked for its children

    class Fixed(V.Node):
        """A read-only file system of one folder with two files."""
        kind = V.DIR
        size = -1

        def __init__(self, vfs):
            super().__init__(vfs)
            self.files = {}
            for name, text in (("one", b"1"), ("two", b"22")):
                f = Leaf(vfs, text)
                f.parent, f.name = self, name
                self.files[name] = f

        def lookup(self, name):
            return self.files.get(name)

        def names(self, after=0):
            listed.append(after)
            return [(n, f) for n, f in self.files.items() if f.id > after]

        def remove(self, name):
            return self.files.pop(name)

    class Leaf(V.Node):
        def __init__(self, vfs, data):
            super().__init__(vfs)
            self.data = data
            self.size = len(data)

        def read(self, off, n):
            return self.data[off:off + n]

    v = V.VFS(None, store)
    v.mount("/mnt/ro", Fixed(v))
    k = K(v)
    node, size = k.open("/mnt/ro/two", 0)
    assert size == 2 and k.get(node, 0, 9) == b"22" and k.path(node) == "/mnt/ro/two"
    assert k.names(k.stat("/mnt/ro")[0]) == [(1, "one"), (1, "two")] and k.stat("/mnt/ro")[1] == -1
    assert k.unlink("/mnt/ro") == -1 and k.rename("/mnt/ro", "/mnt/rw") == -1 and k.mkdir("/mnt/ro") == -1
    assert k.open("/mnt/ro/three", 1)[0] == -1                                # a node that cannot create says no
    listed.clear()
    assert k.unlink("/mnt", rec=1) == -1 and k.unlink("/mnt/ro", rec=1) == -1 and k.stat("/mnt/ro/two")[1] == 2      # rm -r never takes a mount, or the folder above it
    assert not listed                                                         # and never walks into one to see what it holds (a mount's children may be made on the way)
    assert k.unlink("/mnt/ro/one") == 0 and k.names(k.stat("/mnt/ro")[0]) == [(1, "two")]
    assert v.folders() == ["/home", "/mnt", "/tmp"] and "/mnt/ro" not in v.snapshot().entries
    with pytest.raises(ValueError):
        v.mount("/", Fixed(v))
    with pytest.raises(ValueError):
        v.mount("/home", Fixed(v)) if k.make("/home/x", b"1") else None


# ------------------------------------------------------------------ hostile requests
def test_hostile_requests_never_raise(store):
    v = V.VFS(None, store, max_bytes=1 << 20, max_files=50)
    k = K(v, Mem(1 << 16))
    k.make("/home/seed", b"seed")
    rnd = random.Random(7)
    weird = [0, 1, -1, 2, 3, 4, 7, 255, 256, 4095, 4096, 65535, 65536, 2**31 - 1, 2**31, -2**31, 2**32 - 1, 2**32, 2**63, -2**63, 10**30, 0x100, 0x1100,
             BUF, len(k.m.b), len(k.m.b) - 1, None, "x", 1.5, b"b", (1,), True]
    junk = [b"", b"/", b".", b"..", b"/..", b"a/./b", b"//", b"\xff", b"a\x01", b"x" * 300, b"/home/seed", b"/home/seed/..", b"/tmp/" + b"y" * 255, b"a" * 5000,
            "é".encode() * 200, b"/home/seed/x", b"/home", b"/tmp/f"]
    for _ in range(4000):
        if rnd.random() < 0.3:
            k.at(rnd.choice(junk), rnd.choice((PATH_A, PATH_B, rnd.randrange(len(k.m.b) - 8000))))
        args = [rnd.choice(weird) if rnd.random() < 0.6 else rnd.randrange(0, 40) for _ in range(4)]
        if rnd.random() < 0.5:
            args[0] = rnd.choice((PATH_A, PATH_B, args[0]))
        op = rnd.choice(list(range(-2, 13)) + [None, "1", 2**40])
        r = v.call(op, *args, k.m)
        assert isinstance(r, tuple) and len(r) == 2 and all(isinstance(x, int) for x in r)
        assert -5 <= r[0] < 2**31
        if rnd.random() < 0.01:
            v.begin()
        if rnd.random() < 0.01:
            v.rollback()
        assert v.fault is None, repr(v.fault)
    assert 0 <= v.total <= 1 << 20 and 0 <= v.count
    assert v.call(V.READ, 1, 0, 1, 0, None)[0] in (-1, -5) and v.call(V.OPEN, PATH_A, 0, 0, 0, object())[0] == -1 and v.fault is None
    assert v.call(V.OPEN, 0, 0, 0, 0, Mem())[0] in (0, -1) and v.fault is None


def test_a_memory_that_misbehaves_fails_the_request(store):
    class Bad(Mem):
        def cstr(self, addr, limit):
            return "text" if addr == 1 else 5 if addr == 2 else object()

        def read(self, addr, n):
            return b"short"

        def write(self, addr, data):
            raise MemoryError

    v = V.VFS(None, store)
    k = K(v, Bad())
    n = K(v).make("/tmp/f", b"abcdef")
    for addr in (1, 2, 3):
        assert v.call(V.OPEN, addr, 0, 0, 0, k.m) == (-1, 0)
    assert v.call(V.WRITE, n, 0, 6, 0, k.m) == (-1, 0) and v.call(V.READ, n, 0, 3, 0, k.m) == (-1, 0) and v.call(V.PATH, n, 0, 64, 0, k.m) == (-1, 0)
    assert v.call(V.READDIR, 0, 0, 64, 0, k.m) == (-1, 0)
    assert v.fault is None


# ------------------------------------------------------------------ save, restart, gc
H = bytes(range(32))


def _order(v):
    """Every folder's listing, in the order `ls` shows it: {path: [names]}."""
    return {p: [n for n, _, _ in v.listing(p)] for p in ["/", *v.folders()]}


def _build_in_creation_order(v):
    """Names that are not in name order, files and folders mixed, a folder made before and after its files, a file moved to another
    folder, one removed and made again (it goes last), and nested folders."""
    for p in ("/home/zz", "/home/aa", "/home/mm"):
        v.write_file(p, b"x")
    v.write_file("/home/yy/inner/zz", b"1")
    v.write_file("/home/yy/inner/bb", b"2")
    v.write_file("/home/yy/aa", b"3")
    v.write_file("/home/ab", b"4")
    v.write_file("/home/yy/inner/cc", b"5")
    v.write_file("/home/aa", b"changed")                                        # an overwrite keeps the place
    v.remove("/home/mm")
    v.write_file("/home/mm", b"again")                                          # a new file: last


def test_a_mount_lists_in_creation_order_whatever_the_names(store):
    v = V.VFS(None, store)
    _build_in_creation_order(v)
    order = _order(v)
    assert order["/home"] == ["zz", "aa", "yy", "ab", "mm"] and order["/home/yy"] == ["inner", "aa"]
    assert order["/home/yy/inner"] == ["zz", "bb", "cc"]
    again = V.VFS(v.snapshot(), store)                                          # what a refresh and a restart do
    assert _order(again) == order
    assert _order(V.VFS(again.snapshot(), store)) == order and again.snapshot().encode() == v.snapshot().encode()


def test_a_moved_file_keeps_its_place_through_a_mount(store):
    k = K(V.VFS(None, store))
    k.make("/home/x")
    k.mkdir("/home/b")
    k.mkdir("/home/a")
    k.make("/home/a/w")
    assert k.rename("/home/x", "/home/a/x") == 0                                # x is older than a, so it lists before w
    order = _order(k.v)
    assert order["/home"] == ["b", "a"] and order["/home/a"] == ["x", "w"]
    assert _order(V.VFS(k.v.snapshot(), store)) == order


def test_the_order_survives_a_save_and_a_reopen_of_the_state_dir(tmp_path):
    state = U.StateDir(str(tmp_path / "s"))
    v = V.VFS(None, state.blobs)
    _build_in_creation_order(v)
    order = _order(v)
    fs = v.snapshot()
    assert U.save_userfs(state, fs, H) and not U.save_userfs(state, v.snapshot(), H)    # the same state twice: the same bytes
    loaded, warn = U.load_userfs(U.StateDir(state.path))
    assert warn is None and list(loaded.entries) == list(fs.entries)
    assert _order(V.VFS(loaded, state.blobs)) == order


def test_a_tag_does_not_depend_on_the_order_of_the_entries():
    one, two = U.UserFS(), U.UserFS()
    for p in ("/home/b", "/home/a"):
        one.set_file(p, b"x")
    for p in ("/home/a", "/home/b"):
        two.set_file(p, b"x")
    assert one == two and one.tag() == two.tag() and one.legacy_tag() == two.legacy_tag() and one.encode() != two.encode()
    assert one.encode(sort=True) == two.encode(sort=True) == two.encode()
    assert U.UserFS.decode(one.encode()).encode() == one.encode() and list(U.UserFS.decode(one.encode()).entries) == list(one.entries)


def test_a_file_an_earlier_build_saved_in_name_order_still_loads(store):
    """user-fs.tmk has no order field: an earlier build wrote every item sorted by path (documents among them). Such a file mounts as
    it reads, and its tag is the one that build gave it."""
    fs = U.UserFS(cwd="/home")
    for p in ("/home/b", "/home/a", "/home/c"):
        fs.set_file(p, b"x")
    fs.set_dir("/home")
    fs.docs = {"/ui": b"d"}
    old = fs.encode(sort=True)
    loaded = U.UserFS.decode(old)
    assert loaded == fs and loaded.tag() == fs.tag()
    assert _order(V.VFS(loaded, store))["/home"] == ["a", "b", "c"]


def test_save_and_restart_through_the_state_dir(tmp_path):
    state = U.StateDir(str(tmp_path / "s"))
    v = V.VFS(None, state.blobs)
    k = K(v)
    for i in range(300):
        k.make(f"/home/f{i:03d}", b"%d\n" % i)
    big, mid = pattern(5 * CHUNK + 9, 3), pattern(9000, 4)
    k.make("/home/big", big)
    k.make("/tmp/mid", mid)
    k.mkdir("/home/empty")
    cwd = k.stat("/home/empty")[0]
    fs = v.snapshot(cwd)
    assert fs.cwd == "/home/empty" and U.save_userfs(state, fs, H)
    assert U.save_userfs(state, v.snapshot(cwd), H) is False                  # the same state: nothing written
    again = U.StateDir(state.path)
    loaded, warn = U.load_userfs(again)
    assert warn is None and loaded == fs
    real_get = again.blobs.get
    again.blobs.get = lambda h: (_ for _ in ()).throw(AssertionError("a mount reads no chunk"))
    v2 = V.VFS(loaded, again.blobs)
    again.blobs.get = real_get
    k2 = K(v2)
    assert v2.cwd == k2.stat("/home/empty")[0] and v2.rejected == [] and not v2.changed
    names = k2.names(k2.stat("/home")[0])
    assert names == k.names(k.stat("/home")[0]) and names[:2] == [(1, "f000"), (1, "f001")] and names[-2:] == [(1, "big"), (2, "empty")] and len(names) == 302
    assert k2.get(k2.stat("/home/big")[0], CHUNK - 1, 3 * CHUNK) == big[CHUNK - 1:4 * CHUNK - 1]
    assert k2.get(k2.stat("/tmp/mid")[0], 0, 9000) == mid and v2.read_file("/home/f123") == b"123\n"
    assert v2.snapshot(v2.cwd) == fs and v2.snapshot().cwd == "/" and v2.snapshot(10**9).cwd == "/"
    k2.put(k2.stat("/home/big")[0], 100, b"EDIT")
    assert U.save_userfs(again, v2.snapshot(v2.cwd), H) and U.read_saved(again).files()["/home/big"].bytes() == big[:100] + b"EDIT" + big[104:]
    assert v2.hot == 0 and U.missing_files(again) == []


def test_gc_keeps_the_chunks_a_running_session_holds(tmp_path):
    state = U.StateDir(str(tmp_path / "s"))
    v = V.VFS(None, state.blobs)
    k = K(v)
    big = pattern(40 << 20, 6)
    n = k.open("/home/b", 1)[0]
    for off in range(0, len(big), 131072):                                     # a big write that spilled before any save
        assert k.put(n, off, big[off:off + 131072]) == 131072
    assert len(v.chunk_hashes()) > 100 and v.hot <= V.SPILL_AT
    v.begin()
    k.put(n, 0, b"edited")                                                     # the old first chunk is held by the undo log only
    held = v.chunk_hashes()
    orphan = state.blobs.put(b"nothing names this")
    assert U.gc_blobs(state, keep=held) == 1 and not state.blobs.has(orphan) and all(state.blobs.has(h) for h in held)
    assert k.get(n, 100, 10) == big[100:110]
    v.rollback()
    assert k.get(n, 0, 10) == big[:10]
    assert U.gc_blobs(state, keep=v.chunk_hashes()) == 0


def test_a_snapshot_after_a_turn_that_was_rolled_back_matches_the_one_before(tmp_path):
    state = U.StateDir(str(tmp_path / "s"))
    v = V.VFS(None, state.blobs)
    k = K(v)
    k.make("/home/a", pattern(3 * CHUNK))
    v.begin()
    before = v.snapshot()
    k.put(k.stat("/home/a")[0], 10, b"changed")
    k.open("/home/a", 1)
    k.put(k.stat("/home/a")[0], 0, pattern(CHUNK + 5, 9))
    v.rollback()
    assert v.snapshot() == before and v.snapshot().tag() == before.tag()


# ------------------------------------------------------------------ against a model
def test_random_valid_ops_agree_with_a_dict_of_bytes_through_turns_and_rollbacks(store):
    rnd = random.Random(11)
    v = V.VFS(None, store)
    k = K(v)
    files, dirs = {}, {"/home", "/tmp"}
    saved = (dict(files), set(dirs))
    names = ["/home", "/tmp", "/home/a", "/home/a/b", "/tmp/c"]

    def parent(p):
        return p.rsplit("/", 1)[0] or "/"

    def check():
        assert v.folders() == sorted(dirs, key=lambda p: (p.count("/"), p))
        for p, data in files.items():
            assert v.read_file(p) == data, p
        assert v.total == sum(map(len, files.values())) and v.count == len(files) + len(dirs)
        assert all(v.exists(p) for p in [*files, *dirs]) and not v.exists("/nope")

    for step in range(500):
        op = rnd.choice(["write"] * 6 + ["trunc", "unlink", "mkdir", "rename", "frename", "begin", "rollback"])
        d = rnd.choice(sorted(dirs))
        p = f"{d}/f{rnd.randrange(4)}"
        if op == "write":
            cur = files.get(p, b"")
            off = rnd.choice([0, len(cur), rnd.randint(0, len(cur)), max(0, len(cur) - 5), (len(cur) // CHUNK) * CHUNK])
            data = pattern(rnd.choice([1, 7, 100, CHUNK - 1, CHUNK, CHUNK + 3, 100_000]), rnd.randrange(50))
            if p in dirs:
                continue
            node = k.open(p, 2)[0]
            assert node > 0 and k.put(node, off, data) == len(data)
            files[p] = cur[:off] + data + cur[off + len(data):]
        elif op == "trunc":
            if p in files or p in dirs:
                assert (k.open(p, 1)[0] > 0) == (p not in dirs)
                if p in files:
                    files[p] = b""
        elif op == "unlink":
            if rnd.random() < 0.3 and len(dirs) > 2:
                q = rnd.choice(sorted(dirs - {"/home", "/tmp"}))
                empty = not any(parent(x) == q for x in [*files, *dirs])
                assert k.unlink(q) == (0 if empty else -2)
                if empty:
                    dirs.discard(q)
            else:
                assert k.unlink(p) == (0 if p in files else -1)
                files.pop(p, None)
        elif op == "mkdir":
            q = rnd.choice(names) + f"/m{rnd.randrange(3)}"
            ok = parent(q) in dirs and q not in dirs and q not in files
            assert k.mkdir(q) == (0 if ok else -1)
            if ok:
                dirs.add(q)
        elif op == "frename":
            q = f"{rnd.choice(sorted(dirs))}/f{rnd.randrange(4)}"
            ok = p in files and q not in dirs
            assert k.rename(p, q) == (0 if ok else -1)
            if ok and p != q:
                files[q] = files.pop(p)
        elif op == "rename":
            src = rnd.choice(sorted(dirs - {"/home", "/tmp"}) or ["/none"])
            dst = f"{rnd.choice(sorted(dirs))}/m{rnd.randrange(3)}"
            inside = dst.startswith(src + "/")
            full = any(parent(x) == dst for x in [*files, *dirs])
            ok = src in dirs and not inside and dst not in files and (src == dst or not (dst in dirs and full))
            r = k.rename(src, dst)
            assert r == (0 if ok else r) and (r == 0) == ok, (src, dst, r)
            if ok and src != dst:
                dirs.discard(dst)
                for table in (files, dirs):
                    for x in [x for x in table if x == src or x.startswith(src + "/")]:
                        y = dst + x[len(src):]
                        if table is files:
                            files[y] = files.pop(x)
                        else:
                            dirs.discard(x)
                            dirs.add(y)
        elif op == "begin":
            v.begin()
            saved = (dict(files), set(dirs))
        else:
            v.rollback()
            files, dirs = dict(saved[0]), set(saved[1])
        if step % 25 == 0:
            check()
    check()
    assert v.fault is None


def test_hostile_requests_that_reach_real_nodes_keep_the_counts_true(store):
    rnd = random.Random(5)
    v = V.VFS(None, store, max_bytes=3 << 20, max_files=60, on_write=lambda p: (_ for _ in ()).throw(ValueError) if p.endswith("x9") else None)
    k = K(v, Mem(1 << 18))
    weird = [0, 1, -1, 2**31 - 1, 2**31, 2**32, -2**31, 10**20, 65535, 65536, 65537, None, 1.5, "7"]
    pool = ["/home", "/tmp", "/home/a", "/home/a/b", "/home/f", "/tmp/g", "/home/a/f", "/home/a/b/f", "/a", "a", "../a", ".", "..", "/home/a/..", "",
            "/home/a/b/c/d/e", "/home//a/./b/", "/tmp/x9", "/home/" + "n" * 255, "/home/" + "n" * 256]

    def node(files=False):
        pick = [i for i, n in v.nodes.items() if isinstance(n, V.MemFile)] if files else list(v.nodes)
        return rnd.choice(pick + [10**6, -1]) if rnd.random() < 0.9 else rnd.choice(weird)

    def num(*good):
        return rnd.choice(good) if rnd.random() < 0.8 else rnd.choice(weird)

    def path(addr):
        p = rnd.choice(pool)
        if rnd.random() < 0.3:
            p += rnd.choice(["/x", "/x9", "x", "/..", "/.", "\x01", "é"])
        return k.at(p, addr)
    for step in range(20000):
        op = rnd.randrange(1, 11)
        if op in (V.OPEN, V.MKDIR, V.UNLINK, V.STAT):
            a, b, c, d = path(PATH_A), num(0, 1, 2), 0, num(0, 0, 0, *list(v.nodes)[:6])
        elif op == V.RENAME:
            a, b, c, d = path(PATH_A), path(PATH_B), 0, num(0, 0, 1, 2)
        elif op in (V.READ, V.WRITE):
            n = node(files=True)
            size = getattr(v.nodes.get(n), "size", 0) if isinstance(n, int) else 0
            a, b, c, d = n, num(0, size, size - 1, size + 1, rnd.randrange(0, CHUNK * 2)), num(0, 1, 100, CHUNK, CHUNK + 1, 70000), num(BUF, BUF + 1)
            if op == V.WRITE:
                k.m.b[BUF:BUF + 70001] = bytes(rnd.choice((65, 66, 10)) for _ in range(5)) * 14000 + (b"A" if rnd.random() < 0.9 else b"\x01")
        elif op == V.READDIR:
            a, b, c, d = node(), num(0, 0, *list(v.nodes)[:5]), num(8, 50, 4096), num(BUF)
        elif op == V.PATH:
            a, b, c, d = node(), 0, num(4, 30, 4096), num(BUF)
        else:
            a = b = c = d = 0
        r = v.call(op, a, b, c, d, k.m)
        assert isinstance(r[0], int) and -5 <= r[0] < 2**31 and v.fault is None, (op, a, b, c, d, r, v.fault)
        if rnd.random() < 0.05:
            v.begin() if rnd.random() < 0.6 else v.rollback()
    live = [n for n in v.nodes.values() if isinstance(n, V.MemFile) and not n.gone]
    assert v.total == sum(n.size for n in live) <= 3 << 20
    named = [n for n in v.nodes.values() if n.counted and not n.gone and n is not v.root and not n.nameless]
    assert v.count == len(named) <= 60
    assert v.hot == sum(n.res for n in live if n.size > U.INLINE_MAX) and all(n.res == sum(c.n for c in n.chunks if c.data is not None) for n in live)
    assert all(sum(c.n for c in n.chunks) == n.size for n in live)
    v.rollback()
    v.begin()
    assert v.total == sum(n.size for n in v.nodes.values() if isinstance(n, V.MemFile))


def test_a_rename_does_not_carry_a_file_out_of_a_folder_that_may_not_be_read(store):
    v = V.VFS(None, store)
    v.write_file("/vault/key", b"hidden\n")
    v.write_file("/home/x", b"x\n")
    k = K(v)
    with v.scoped(("/home",), ("/home", "/vault")):
        assert k.call(V.RENAME, k.at("/vault/key", PATH_A), k.at("/home/key", PATH_B))[0] == -3
    assert v.read_file("/vault/key") == b"hidden\n" and not v.exists("/home/key")


def test_a_base_folder_made_again_lists_where_it_was_made(store):
    v = V.VFS(None, store)
    v.write_file("/a1", b"x")
    v.remove("/tmp")
    v.write_file("/tmp/f", b"x")                                                # `rm -r /tmp; mkdir /tmp`: it lists after /home now
    assert _order(v)["/"] == ["home", "a1", "tmp"]
    again = V.VFS(v.snapshot(), store)
    assert _order(again) == _order(v)
    cwd = V.VFS(U.UserFS(cwd="/tmp"), store)                                    # a state with no entry for the folder it stands in
    assert cwd.cwd == cwd._find("/tmp").node.id


def test_a_boot_file_the_user_removed_comes_back_last_in_its_folder(store):
    from tmk.shell import merge_boot

    boot = U.UserFS()
    for d in ("/tmp", "/home", "/src", "/etc", "/bin"):
        boot.set_dir(d)
    for f in ("/src/a.c", "/etc/motd", "/etc/zz", "/bin/ls"):
        boot.set_file(f, b"b")
    v = V.VFS(merge_boot(boot, U.UserFS()), store)
    v.write_file("/a1", b"x")
    v.remove("/etc/motd")                                                       # rm /etc/motd: the saved state lacks it
    saved = v.snapshot()
    assert "/etc/motd" not in saved.entries
    order = _order(v)
    again = V.VFS(merge_boot(boot, saved), store)                               # a restart: the boot brings it back
    after = _order(again)
    assert after["/"] == order["/"] == ["tmp", "home", "src", "etc", "bin", "a1"]
    assert after["/etc"] == ["zz", "motd"] and after["/src"] == order["/src"] and after["/bin"] == order["/bin"]


def test_a_displacing_mount_moves_what_was_there_aside_and_loses_nothing(store):
    fs = U.UserFS()
    fs.set_file("/var/brains/notes", b"mine\n")
    fs.set_file("/var/brains.old/x", b"older\n")
    fs.set_file("/var/plain", b"a file\n")
    v = V.VFS(fs, store)

    class Empty(V.MemDir):
        pass

    with pytest.raises(ValueError, match="not an empty folder"):
        v.mount("/var/brains", Empty(v))
    assert v.mount("/var/brains", Empty(v), displace=True) == "/var/brains.old2"
    assert v.read_file("/var/brains.old2/notes") == b"mine\n" and v.read_file("/var/brains.old/x") == b"older\n"
    assert K(v).names(K(v).stat("/var/brains")[0]) == [] and K(v).unlink("/var/brains", rec=1) == -1      # a mount now
    assert v.mount("/var/plain", Empty(v), displace=True) == "/var/plain.old" and v.read_file("/var/plain.old") == b"a file\n"
    assert v.mount("/var/fresh", Empty(v), displace=True) is None
