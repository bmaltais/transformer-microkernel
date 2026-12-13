"""A tiny host for the kernel's host-backed files (kernel/microkernel.c "host-backed files"), for the tests of the kernel and the engine.

`TinyHost.call(op, a, b, c, d, mem)` serves one vcall like tmk/vfs.py's VFS.call does (the op table of workbench/transformer-microkernel/
42-design.md) over plain dicts, and returns (r, r2). `mem` is the kernel's memory as a slice interface: `mem[a:b]` reads bytes, `mem[a:b] = data`
writes them. A bytearray is one (the reference interpreter), so is a memoryview of wasmtime's memory, `EngineMem` makes one of the engine's
peek and poke commands.

`read_until_wait` / `HostShell` give a LiveShell the answer to the engine's 0x06 stop: the driver byte by byte
  1. read stdout; byte 0x06 (not followed by anything) = a host call is waiting, the engine is stopped before the store8 that takes the answer;
  2. `\\x01peek <vfs_at> 32` -> the 8 words op a b c d r r2 (a=vfs[2] ... r=vfs[6], r2=vfs[7]); more peeks for the path or the data;
  3. one `\\x01poke <file>` with the answer (data, then r and r2 at vfs[6..7]); file = records (addr u32, len u32, bytes);
  4. one empty line `\\n` = go (EOF instead = the call fails with -1). Nothing else is served meanwhile: only peek and poke.
"""
import json
import os
import struct

from tmk.kernel import ksyms_path
from tmk.shell import LiveShell

T_FILE, T_DIR = 1, 2


class TinyHost:
    """Nodes by id (root 0, ids grow and are never reused; an unlinked node stays readable by id). `quota` bytes of data at most (None = no limit),
    `deny` path prefixes the policy forbids (-3), `fail_reads` node ids whose data is damaged (-5)."""

    def __init__(self, quota=None, deny=(), fail_reads=()):
        self.nodes = {0: {"kind": T_DIR, "name": b"", "parent": 0, "kids": {}}}
        self.next = 1
        self.quota, self.deny, self.fail_reads = quota, tuple(x.encode() if isinstance(x, str) else x for x in deny), set(fail_reads)
        self.calls = []
        self.seen = {}   # folder id -> the first node id made after its last open: a listing leaves those out

    # ---- nodes
    def new(self, kind, parent, name):
        n = self.next
        self.next += 1
        self.nodes[n] = {"kind": kind, "name": name, "parent": parent, "kids": {}, "data": bytearray()}
        if parent is not None and name:
            self.nodes[parent]["kids"][name] = n
        return n

    def size(self, n):
        return -1 if self.nodes[n]["kind"] == T_DIR else len(self.nodes[n]["data"])

    def total(self):
        return sum(len(x["data"]) for x in self.nodes.values() if x["kind"] == T_FILE)

    def put(self, path, data=b""):
        """A file made by the host itself, parents included (a test's setup)."""
        parts = [p for p in path.strip("/").split("/") if p]
        node = 0
        for p in parts[:-1]:
            kid = self.nodes[node]["kids"].get(p.encode())
            node = kid if kid is not None else self.new(T_DIR, node, p.encode())
        n = self.new(T_FILE, node, parts[-1].encode())
        self.nodes[n]["data"] = bytearray(data)
        return n

    def path_of(self, n):
        out = []
        while n != 0:
            node = self.nodes.get(n)
            par = self.nodes[node["parent"]] if node and node["parent"] is not None else None
            if not node or par is None or par["kids"].get(node["name"]) != n:
                return None   # removed, or nameless
            out.append(node["name"])
            n = node["parent"]
        return b"/" + b"/".join(reversed(out))

    def walk(self, path, cwd, parent=False):
        """Node of `path` (or, with parent=True, (folder, leaf) of its last part); None when a part is missing or not a folder."""
        node = 0 if path.startswith(b"/") else cwd
        if node not in self.nodes or self.nodes[node]["kind"] != T_DIR or self.path_of(node) is None:
            return None
        parts = [p for p in path.split(b"/") if p and p != b"."]
        leaf = b""
        if parent:
            if not parts or parts[-1] == b"..":
                return None
            leaf = parts.pop()
        for p in parts:
            if self.nodes[node]["kind"] != T_DIR:
                return None
            if p == b"..":
                node = self.nodes[node]["parent"]
                continue
            node = self.nodes[node]["kids"].get(p)
            if node is None:
                return None
        if self.nodes[node]["kind"] != T_DIR and parent:
            return None
        return (node, leaf) if parent else node

    @staticmethod
    def cstr(mem, a, cap=4096):
        raw = bytes(mem[a:a + cap])
        return raw.split(b"\0")[0]

    # ---- the ops
    def call(self, op, a, b, c, d, mem):
        self.calls.append(op)
        return getattr(self, f"op{op}")(a, b, c, d, mem)

    def denied(self, path):
        return any(path.startswith(x) for x in self.deny)

    def op1(self, a, b, c, d, mem):   # OPEN path mode - cwd
        path = self.cstr(mem, a)
        if self.denied(path):
            return -3, 0
        n = self.walk(path, d)
        if n is None:
            if b == 0:
                return -1, 0
            got = self.walk(path, d, parent=True)
            if got is None or len(got[1]) > 255 or got[1] in (b"..",):
                return -1, 0
            n = self.new(T_FILE, got[0], got[1])
        elif self.nodes[n]["kind"] == T_DIR and b != 0:
            return -1, 0
        if self.nodes[n]["kind"] == T_DIR:
            self.seen[n] = self.next
        if b == 1 and self.nodes[n]["kind"] == T_FILE:
            self.nodes[n]["data"] = bytearray()
        return n, self.size(n)

    def op2(self, a, b, c, d, mem):   # READ node offset n buf
        if a in self.fail_reads:
            return -5, 0
        node = self.nodes.get(a)
        if node is None or node["kind"] != T_FILE:
            return -1, 0
        chunk = bytes(node["data"][b:b + c])
        mem[d:d + len(chunk)] = chunk
        return len(chunk), 0

    def op3(self, a, b, c, d, mem):   # WRITE node offset n buf
        node = self.nodes.get(a)
        if node is None or node["kind"] != T_FILE:
            return -1, 0
        if self.quota is not None and self.total() + max(0, b + c - len(node["data"])) > self.quota:
            return -4, 0
        data = node["data"]
        if b > len(data):
            data.extend(bytes(b - len(data)))
        data[b:b + c] = bytes(mem[d:d + c])
        return c, 0

    def op4(self, a, b, c, d, mem):   # MKDIR path - - cwd
        path = self.cstr(mem, a)
        if self.denied(path):
            return -3, 0
        if self.walk(path, d) is not None:
            return -1, 0
        got = self.walk(path, d, parent=True)
        if got is None or len(got[1]) > 255:
            return -1, 0
        self.new(T_DIR, got[0], got[1])
        return 0, 0

    def op5(self, a, b, c, d, mem):   # UNLINK path - - cwd
        path = self.cstr(mem, a)
        if self.denied(path):
            return -3, 0
        n = self.walk(path, d)
        if n is None or n == 0:
            return -1, 0
        node = self.nodes[n]
        if node["kids"]:
            return -2, 0
        del self.nodes[node["parent"]]["kids"][node["name"]]
        return 0, 0

    def op6(self, a, b, c, d, mem):   # STAT path - - cwd
        path = self.cstr(mem, a)
        if self.denied(path):
            return -3, 0
        n = self.walk(path, d)
        return (-1, 0) if n is None else (n, self.size(n))

    def op7(self, a, b, c, d, mem):   # READDIR node cookie cap buf
        node = self.nodes.get(a)
        if node is None or node["kind"] != T_DIR:
            return -1, 0
        out, last = bytearray(), b
        for n in sorted(node["kids"].values()):
            if n <= b:
                continue
            if n >= self.seen.get(a, n + 1):
                break
            ent = bytes([self.nodes[n]["kind"]]) + self.nodes[n]["name"] + b"\0"
            if len(out) + len(ent) > c:
                break
            out += ent
            last = n
        mem[d:d + len(out)] = bytes(out)
        return len(out), last

    def op8(self, a, b, c, d, mem):   # PATH node - cap buf
        p = self.path_of(a)
        if p is None:
            return -1, 0
        mem[d:d + min(len(p), c)] = p[:c]
        return len(p), 0

    def op9(self, a, b, c, d, mem):   # RENAME old new - cwd
        old, new = self.cstr(mem, a), self.cstr(mem, b)
        if self.denied(old) or self.denied(new):
            return -3, 0
        n = self.walk(old, d)
        got = self.walk(new, d, parent=True)
        was = self.walk(new, d)
        if n is None or n == 0 or got is None:
            return -1, 0
        if was == n:
            return 0, 0
        if was is not None and (self.nodes[was]["kind"] != T_FILE or self.nodes[n]["kind"] != T_FILE):
            return -1, 0   # a file replaces a file, nothing else
        node = self.nodes[n]
        del self.nodes[node["parent"]]["kids"][node["name"]]
        node["parent"], node["name"] = got
        self.nodes[got[0]]["kids"][got[1]] = n
        return 0, 0

    def op10(self, a, b, c, d, mem):   # PIPE: a nameless node
        return self.new(T_FILE, None, b""), 0


class EngineMem:
    """The engine's memory through peek and poke: reads are peeks, writes wait for `flush` (one poke file)."""

    def __init__(self, sh):
        self.sh, self.writes = sh, []

    def __getitem__(self, s):
        n = s.stop - s.start
        if n <= 0:
            return b""
        r = self.sh._meta(f"peek {s.start} {n}")
        assert r["ok"], r
        return bytes.fromhex(r["hex"])

    def __setitem__(self, s, data):
        if len(data):
            self.writes.append((s.start, bytes(data)))

    def flush(self, tmp):
        body = b"".join(struct.pack("<II", a, len(x)) + x for a, x in self.writes)
        self.writes = []
        if not body:
            return
        path = os.path.join(tmp, "host.poke")
        with open(path, "wb") as f:
            f.write(body)
        r = self.sh._meta(f"poke {path}")
        assert r["ok"], r


def vfs_addresses(program):
    with open(ksyms_path(program)) as f:
        d = json.load(f)["data"]
    return d["vfs"][0], d["cwd"][0]


def serve_call(host, mem, vfs):
    """One call, the way the driver and the reference hook do it: read the request, run it, write r and r2."""
    op, a, b, c, d, _, _ = struct.unpack("<7i", bytes(mem[vfs + 4:vfs + 32]))
    r, r2 = host.call(op, a, b, c, d, mem)
    mem[vfs + 24:vfs + 32] = struct.pack("<ii", r, r2)


def read_until_wait(self):
    """LiveShell._read_until_wait that answers the engine's 0x06 stop with self.host (see the module docstring)."""
    buf = bytearray()
    while True:
        b = self.p.stdout.read(1)
        if not b:
            raise RuntimeError(f"engine exited: {self.p.stderr.read().decode(errors='replace')}")
        if b == b"\x06":
            serve_stop(self)
            continue
        if b in (b"\x05", b"\x04"):
            st = json.loads(self.p.stdout.readline())
            if b == b"\x04":
                self.halted = st
            return bytes(buf).decode("utf-8", errors="replace"), st
        buf += b


def serve_stop(sh):
    if not hasattr(sh, "host"):      # a shell the code under test started itself (the splice gate): its own VFS answers
        return sh._serve_host()
    mem = EngineMem(sh)
    serve_call(sh.host, mem, sh.vfs_at)
    mem.flush(sh.tmp)
    sh.p.stdin.write(b"\n")
    sh.p.stdin.flush()
    sh.served += 1


def attach(sh, host):
    """Give a LiveShell a host: the files move to it with one poke after boot (vfs[0] = 1, cwd = the root)."""
    sh.host, sh.served = host, 0
    sh.vfs_at, sh.cwd_at = vfs_addresses(sh.program)
    mem = EngineMem(sh)
    mem[sh.vfs_at:sh.vfs_at + 4] = struct.pack("<i", 1)
    mem[sh.cwd_at:sh.cwd_at + 4] = struct.pack("<i", 0)
    mem.flush(sh.tmp)
    return sh


class HostShell(LiveShell):
    """A LiveShell that is served by `host` once turn_on() has been called."""

    def __init__(self, host, *args, **kw):
        super().__init__(*args, **kw)
        self.host, self.served = host, 0

    _read_until_wait = read_until_wait

    def turn_on(self):
        return attach(self, self.host)
