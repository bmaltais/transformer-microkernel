"""#42, the trust findings of the review, on the real engine: names a tool chose from a page, the scopes of `ll` and of a brain's listing, the
scopes and quotas of a trial copy, and the typed console's labels. The rules themselves are tests/test_gate.py (fakes); here the VFS hooks,
the policy and the files are the real ones."""
import dataclasses
import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_cockpit import FakeBrain, FakeRouter, reply, run  # noqa: E402

from tmk import cockpit as C  # noqa: E402
from tmk import layers as L  # noqa: E402
from tmk import policy as P  # noqa: E402
from tmk import userfs as U  # noqa: E402
from tmk.console import Console  # noqa: E402
from tmk.gate import Gate  # noqa: E402
from tmk.kernel import KERNEL_BIN, KERNEL_TXT  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.runtime import Runtime  # noqa: E402
from tmk.security import Labels, Trust  # noqa: E402
from tmk.shadow import Shadow  # noqa: E402
from tmk.store import DirStore, open_store  # noqa: E402

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first")

ABI = L.compute_base_abi_hash(KERNEL_TXT)
TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tc_tools")
# cuts a file into two-letter names in the folder it stands in: names the page chose
SHATTER = ("char buf[64];\nchar nm[4];\nint shatter(int argc, char **argv) {\n  int in, n, i, o;\n  if (argc < 2) return 2;\n  in = open(argv[1]);\n"
           "  if (in < 0) return 1;\n  n = read(in, buf, 60);\n  close(in);\n  for (i = 0; i + 1 < n; i += 2) {\n    nm[0] = buf[i]; nm[1] = buf[i + 1]; nm[2] = 0;\n"
           "    o = fopen(nm, 1);\n    if (o >= 0) close(o);\n  }\n  return 0;\n}")


def tool(name):
    with open(os.path.join(TOOLS, name + ".c")) as f:
        return f.read()


def seed(path, files=(), folders=("/home",)):
    st = U.StateDir(str(path))
    fs = U.UserFS()
    for d in folders:
        fs.set_dir(d)
    for p, data in dict(files).items():
        fs.set_file(p, data)
    U.save_userfs(st, fs, ABI)
    return st


def narrow(st, **kw):
    P.mount(st, dataclasses.replace(P.DEV, name="mine", **kw), bytes(32))


def cockpit(tmp_path, *replies, state=None):
    store = DirStore(tmp_path / "docs")
    brain = FakeBrain("b", list(replies))
    return C.Cockpit(Runtime(str(state or tmp_path / "state")), FakeRouter([brain]), store, None, None, None, gate=Gate.for_store(store, env={})), brain


def trusts(ck):
    return [t for role, _, t in ck._recent if role == "kernel"]


def test_names_a_grown_tool_cuts_out_of_a_page_are_web_to_ls_and_the_prompt_and_a_copy_of_the_page_is_not(tmp_path):
    ck, brain = cockpit(tmp_path, reply(run("rm victim")))
    try:
        assert ck.runtime.build("shatter", SHATTER)["ok"] and ck.runtime.build("cp", tool("cp"))["ok"]
        for line in ("echo qxrzwk > page.txt", "mkdir d", "mkdir copies"):
            assert ck.submit(line)["ok"]
        ck.gate.labels.mark("/page.txt", Trust.WEB)
        assert ck.submit("cd d")["ok"] and ck.submit("shatter /page.txt")["ok"]                   # three names that the line did not spell
        names = ck.gate.names
        assert {p: names.of(p) for p in ("/d/qx", "/d/rz", "/d/wk")} == {p: Trust.WEB for p in ("/d/qx", "/d/rz", "/d/wk")} and names.of("/d") == Trust.LOCAL
        assert ck.runtime.paths("") == ["qx", "rz", "wk"]                                          # the files are there
        ck._recent.clear()
        assert ck.submit("ls")["ok"] and ck.submit("pwd")["ok"] and trusts(ck) == [Trust.WEB, Trust.WEB]
        assert ck.submit("ls /")["ok"] and trusts(ck)[-1] >= Trust.LOCAL                          # d is a name the user typed
        ck._recent.clear()                                                                        # what `ls` printed is web, and a prompt that quotes it is: look at the listing alone
        assert ck.submit("what now")["ok"] and not [e for e in ck.events() if e.get("cmd") == "held"]      # the prompt carried no web name: the brain's `rm` was not held
        prompt = brain.calls[0][1]
        assert "(3 names from the web not shown)" in prompt and "qx" not in prompt and "[data:current directory]" in prompt
        assert ck.submit("cd /")["ok"] and ck.submit("cp /page.txt /copies/")["ok"] and ck.runtime.paths("copies/") == ["copies/page.txt"]
        assert names.of("/copies/page.txt") == Trust.LOCAL and not ck.gate.web_names("/copies")        # the name was in the line: nothing is marked
        assert ck.gate.labels.of("/copies/page.txt") == Trust.WEB                                  # its text is the page's, as ever
    finally:
        ck.close()


def test_ll_and_a_brains_listing_keep_to_the_read_scope_and_a_denied_folder_is_denied_in_the_kernels_words(tmp_path):
    st = seed(tmp_path / "s", {"/notes/n.txt": b"n\n", "/secret/key": b"k\n", "/notes/sub/x": b"x\n"}, ("/notes", "/notes/sub", "/secret"))
    narrow(st, read=("/notes",))
    ck, brain = cockpit(tmp_path, reply(say="ok"), state=st.path)
    try:
        rt = ck.runtime
        assert sorted(rt.names("/notes")) == ["n.txt", "sub/"] and rt.names("/secret") == [] and rt.names("/") == [] and rt.names("/nowhere") is None
        assert "secret/" in rt.paths("")                                                          # the user's own completion stays whole: it never reaches a brain
        with pytest.raises(PermissionError, match="denied by policy"):
            rt.details("/secret")
        assert sorted(r["name"] for r in rt.details("/notes")) == ["n.txt", "sub"]
        ck.submit("ll /secret")
        errors = [e["text"] for e in ck.events() if e["type"] == "error"]
        assert errors and "ls: /secret: denied by policy" in errors[-1] and "key" not in " ".join(errors)
        assert ck._listing() == [] and ck._folder("/") == [] and sorted(ck._folder("/notes")) == ["n.txt", "sub/"]       # the prompt: the names of what a line may read
        assert ck.submit("what is in there")["ok"] and "secret/" not in brain.calls[0][1] and "[data:current directory]" not in brain.calls[0][1]
    finally:
        ck.close()


def test_a_trial_copy_is_held_to_the_scopes_and_quotas_of_the_session_it_copies_also_after_it_reopens(tmp_path):
    st = seed(tmp_path / "s", {"/etc/x": b"secret\n", "/tmp/f": b"ok\n"}, ("/etc", "/tmp"))
    narrow(st, read=("/tmp",), write=("/tmp",), fs_bytes=100_000, fs_files=50)
    with Runtime(st.path) as rt, Shadow(rt) as sh:
        copy = sh.open()
        vfs = copy.shell.sh.vfs
        assert (vfs.read, vfs.write, vfs.max_bytes, vfs.max_files) == (("/tmp",), ("/tmp",), 100_000, 50)
        assert "denied by policy" in copy.run("cat /etc/x")["text"] and copy.run("cat /tmp/f")["text"] == "ok\n"
        assert "denied by policy" in copy.run("echo hi > /etc/y")["text"]
        assert copy.swap_tools(copy.tool_entries())["ok"]                                          # a new engine on the copy: the same limits, from its own policy.tmk
        vfs = copy.shell.sh.vfs
        assert (vfs.read, vfs.write, vfs.max_bytes, vfs.max_files) == (("/tmp",), ("/tmp",), 100_000, 50) and "denied by policy" in copy.run("cat /etc/x")["text"]
        assert P.load(st)[0].fs_bytes == 100_000 and not os.path.exists(os.path.join(copy.state.path, "security.tmk"))     # the live policy was not copied or touched


def labelled(st):
    return Labels(open_store(st))


def test_the_typed_console_keeps_a_label_across_a_tools_rename_and_a_write_from_a_labelled_file(tmp_path):
    st = seed(tmp_path / "s", {}, ("/home", "/tmp"))
    with Runtime(st.path) as rt:
        assert rt.build("cp", tool("cp"))["ok"] and rt.build("mv", tool("mv"))["ok"] and rt.run("echo page > /home/p.txt")["text"] == ""
    Labels(open_store(st)).mark("/home/p.txt", Trust.WEB)
    con = Console(SimpleNamespace(state_dir=st.path, evolve=False, session=None, threads=1), lambda m: None)
    try:
        con.run("cp /home/p.txt /home/q.txt")
        assert labelled(st).of("/home/q.txt") == Trust.WEB                                         # written from a labelled file
        con.run("mv /home/q.txt /home/r.txt")
        both = labelled(st)
        assert both.of("/home/r.txt") == Trust.WEB and both.of("/home/q.txt") == Trust.LOCAL         # carried, and the old path's label went with it
        con.run("rm /home/r.txt")
        assert "/home/r.txt" not in labelled(st)._labels
        con.run("rm /home/p.txt")
        con.run("echo mine > /home/m.txt")
        con.run("cp /home/m.txt /home/n.txt")
        assert labelled(st).of("/home/n.txt") == Trust.LOCAL                                        # nothing is web any more
        path = os.path.join(st.code_dir, "ext_tools.json")
        with open(path) as f:
            journal = json.load(f)
        with open(path, "w") as f:
            json.dump([{**t, "web": True} if t["name"] == "cp" else t for t in journal], f)
        con.run("cp /home/m.txt /home/o.txt")
        assert labelled(st).of("/home/o.txt") == Trust.WEB                                          # what a tool built from web text writes is web, here too
    finally:
        con.close()


def test_a_tool_the_evolving_console_splices_from_a_web_file_is_journaled_as_web(tmp_path, monkeypatch):
    tags = []
    con = Console.__new__(Console)
    began = SimpleNamespace(web=True, watch=None)
    monkeypatch.setattr(con, "_begin", lambda line: began, raising=False)
    monkeypatch.setattr(con, "_save", lambda line, st: None, raising=False)
    vfs = SimpleNamespace(absent=None, folders=set)
    con.lock, con.evolve, con.store, con.policy = threading.RLock(), True, None, SimpleNamespace(build=True, name="dev")
    con.gate, con.log, con.opts = SimpleNamespace(end=lambda *a: []), None, SimpleNamespace()
    con.sh = SimpleNamespace(run=lambda line, tag=None: tags.append(tag) or {"stdout": ""}, sh=SimpleNamespace(vfs=vfs, halted=None))
    con.closed, con.state = False, None
    con.run("tas /home/foo.tas")
    began.web = False
    con.run("tas /home/foo.tas")
    assert tags == [{"web": True}, None]


def test_a_web_line_that_names_an_existing_folder_and_copies_into_it_leaves_the_copy_labelled(tmp_path):
    """The review's repro: `mkdir /notes/d` on an existing folder is a write target, so it is labelled for the length of the line; the label of
    the file the tool writes there must not be left to that one."""
    st = seed(tmp_path / "s", {"/notes/d/keep": b"k\n"}, ("/notes", "/notes/d"))
    ck, _brain = cockpit(tmp_path, state=st.path)
    try:
        assert ck.runtime.build("cp", tool("cp"))["ok"] and ck.submit("echo page > /page.txt")["ok"]
        ck.gate.labels.mark("/page.txt", Trust.WEB)
        assert ck.submit("mkdir /notes/d; cp /page.txt /notes/d/out")["ok"] and ck.runtime.shell.sh.vfs.exists("/notes/d/out")
        assert ck.gate.labels.of("/notes/d/out") == Trust.WEB and ck.gate.labels.of("/notes/d/keep") == Trust.LOCAL      # the file is labelled, the folder is not
    finally:
        ck.close()
