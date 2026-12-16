"""Issue #23, the acceptance proof: tools written in Tiny C really work, through Runtime.build (tc -> tas -> verifier -> dry run ->
POST -> live splice) on the real engine. One Runtime serves the whole module; each test builds its own tools and checks what they
print against Python, computed independently of the kernel."""
import collections
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import prompt_text as PT

from tmk import layers as L
from tmk import manifest as M
from tmk import ui_schema
from tmk import userfs as U
from tmk.kernel import KERNEL_BIN, KERNEL_TXT
from tmk.runner import ENGINE
from tmk.runtime import Runtime
from tmk.selfcheck import nonce, post_cmd, post_ok

pytestmark = [pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE)), reason="run ./build.sh first"),
              pytest.mark.xdist_group("tc_tools")]   # one shared session: one worker, in order

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.join(HERE, "tc_tools")
WORDS = [
    "tiny", "compiler", "weights", "kernel", "token", "circuit", "attention", "signal", "model", "engine", "memory", "pointer",
    "array", "string", "loop", "branch", "stack", "frame", "label", "symbol", "splice", "verify", "budget", "session", "record",
    "output", "input", "buffer", "socket", "thread", "window", "screen",
]


def source(name):
    return open(os.path.join(SOURCES, name + ".c")).read()


def make_text(seed=5):
    """A few KB of words, upper and lower case, with punctuation and line ends."""
    out, x = [], seed
    for i in range(520):
        x = (x * 1103515245 + 12345) % 2**31
        w = WORDS[(x >> 8) % (3 + (x >> 20) % (len(WORDS) - 3))]
        out.append(w.capitalize() if i % 11 == 0 else w)
        out.append(".\n" if i % 17 == 16 else ", " if i % 7 == 6 else " ")
    return "".join(out)


def top_words(text, n=3):
    """The n most frequent words, most frequent first, ties by first appearance: 'count word' lines."""
    words = [w.lower()[:15] for w in re.findall(r"[A-Za-z]+", text)]
    first = {}
    for i, w in enumerate(words):
        first.setdefault(w, i)
    count = collections.Counter(words)
    best = sorted(count, key=lambda w: (-count[w], first[w]))[:n]
    return "".join(f"{count[w]} {w}\n" for w in best)


TEXT = make_text()
BUILDS = []   # (tool, source bytes, tc tokens, tc seconds, tas tokens, tas seconds, whole build seconds)


@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    state = U.StateDir(str(tmp_path_factory.mktemp("tc_tools")))
    fs = U.UserFS(cwd="/home")
    for d in ("/tmp", "/home"):
        fs.set_dir(d)
    fs.set_file("/home/words.txt", TEXT.encode())
    fs.set_file("/home/canary", b"do not touch\n")
    fs.set_file("/home/empty", b"")
    U.save_userfs(state, fs, L.compute_base_abi_hash(KERNEL_TXT))
    r = Runtime(state.path)
    real, steps = Runtime._raw, []

    def raw(self, sh, line):
        t0 = time.time()
        st = real(self, sh, line)
        steps.append((line.split()[0], st["generated_tokens"], time.time() - t0))
        return st
    Runtime._raw = raw
    r._steps = steps
    yield r
    Runtime._raw = real
    r.close()
    for row in BUILDS:
        print("build {:<9} {:5d} bytes: tc {:9d} tokens {:5.2f}s, tas {:9d} tokens {:5.2f}s, {:5.1f}s in all".format(*row))


def build(rt, name, src):
    rt._steps.clear()
    t0 = time.time()
    res = rt.build(name, src)
    step = lambda k: ([s for s in rt._steps if s[0] == k] or [(k, 0, 0.0)])[-1]
    tc, tas = step("tc"), step("tas")
    BUILDS.append((name, len(src), tc[1], tc[2], tas[1], tas[2], time.time() - t0))
    return res


def built(rt, name, src):
    res = build(rt, name, src)
    assert res["ok"] and res["stage"] == "done" and res["post"]["ok"], res
    return res


def out(rt, cmd):
    r = rt.run(cmd)
    assert r["aborted"] is None and not r["missing"], r
    return r["text"]


def state_of(rt):
    """Everything a tool could damage: the files, the process table, the listing, and the kernel's own self-test."""
    sh = rt.shell.sh
    files = sh.vfs.snapshot(sh.cwd_node()).files()
    seed = nonce()
    assert post_ok(sh.run(post_cmd(seed))["stdout"], seed)
    sh.history.pop(), sh.steps.pop()
    table = [ln for ln in out(rt, "ps").splitlines() if not ln.endswith(" ps")]   # `ps` lists itself, with a pid that grows
    return files, table, out(rt, "ls /home"), out(rt, "pwd")


def test_topwords_reads_a_file_and_a_pipe(rt):
    """Helper functions, global arrays, argv, open and read, getchar."""
    assert 3000 < len(TEXT) < 8000
    built(rt, "topwords", source("topwords"))
    want = top_words(TEXT)
    assert out(rt, "topwords /home/words.txt") == want
    assert out(rt, "cat /home/words.txt | topwords") == want
    assert out(rt, "topwords /home/empty") == ""
    # a file that is not there: the tool says so (its exit status is 1; the kernel's shell does not show a status) and goes on
    assert out(rt, "topwords /home/nothing") == "topwords: no such file\n"
    assert out(rt, "topwords /home") == "topwords: no such file\n"             # a directory is not a file either
    assert out(rt, "topwords /home/words.txt") == want                         # tool RAM starts clean at every run


def card():
    rows = ",".join(f'["step {i}",{i * i}]' for i in range(1, 7))
    text = ("This card was drawn by a tool grown inside the transformer weights: written in Tiny C, compiled by tc, assembled by tas, "
            "checked by the verifier, a dry run and the self-test, then spliced into the running model with no restart.")
    return ('{"title":"Hello from the weights","blocks":[{"type":"text","text":"' + text + '"},{"type":"table","columns":["name",'
            '"square"],"rows":[' + rows + ']},{"type":"button","label":"Run again","on_click":{"run":"hello"}}]}')


def c_literals(text):
    """print("...") statements of 50 characters each: the C that prints `text`."""
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    return "".join(f'  print("{esc(text[i:i + 50])}");\n' for i in range(0, len(text), 50))


def test_hello_prints_a_ui_card_that_the_schema_accepts(rt):
    payload = card()
    assert len(payload) > 400
    rows_at = payload.index('"rows":[') + len('"rows":[')
    rows_end = payload.index("]]", rows_at) + 1
    # the rows of the table are computed in the tool (a loop and puti); everything around them is literal text
    src = ("int hello() {\n  int i;\n  print(\"UI1 \");\n" + c_literals(payload[:rows_at]) + "  for (i = 1; i <= 6; i++) {\n"
           "    if (i > 1) putc(',');\n    print(\"[\\\"step \"); puti(i); print(\"\\\",\"); puti(i * i); putc(']');\n  }\n"
           + c_literals(payload[rows_end:]) + "  putc('\\n');\n  return 0;\n}\n")
    built(rt, "hello", src)
    got = out(rt, "hello")
    assert got == "UI1 " + payload + "\n" and len(got) > 400
    shown = ui_schema.find_payload(got)
    assert shown["title"] == "Hello from the weights" and [b["type"] for b in shown["blocks"]] == ["text", "table", "button"]
    assert shown["blocks"][1]["rows"][5] == ["step 6", 36]


def test_wild_stores_leave_the_files_the_processes_and_post_alone(rt):
    """A tool that writes past its array, through a wild pointer, and into argv: every store outside tool RAM is dropped."""
    wild = """char buf[16];
int arr[4];
int wild(int argc, char **argv) {
  int i;
  char *p;
  int *q;
  for (i = 0 - 100000; i < 6000000; i += 4093) buf[i] = 65;       /* the buffers, the tables and every file of the kernel */
  for (i = 0 - 100000; i < 6000000; i += 4099) arr[i] = 1234567;
  p = buf + 5000000;
  p[0] = 66;
  p = buf - 1000;
  *p = 67;
  q = arr + 70000;
  *q = 5;
  p = 0;
  p[0] = 1;
  p = argv[0];
  p[0] = 88;
  p[1] = 89;
  argv[1] = buf;
  argv[0] = 0;
  argv[argc + 3] = buf;
  puti(argc);
  putc(' ');
  puts(argv[1]);
  return 0;
}
"""
    before = state_of(rt)
    built(rt, "wild", wild)
    assert state_of(rt) == before                                   # building it changed nothing either
    for _ in range(2):
        assert out(rt, "wild one two") == "3 one\n"
        assert state_of(rt) == before
    assert out(rt, "cat /home/canary") == "do not touch\n" and out(rt, "pwd") == "/home\n"
    assert out(rt, "topwords /home/words.txt") == top_words(TEXT)    # an earlier tool still runs: the dispatch chain is whole


# what tests/tc_tools/stores.c prints: the output of gcc on the same source
STORES_OUT = ("6 4 6\n7 87 88 86\n2 7 7 9 2 2 102\nabbd\n100\n2 3 8 7\n3 9 5 18 0 12 180\nd`cf\n100 102\nzzxf\n4 8 9 18 7\n3333\n"
              "121233mnof\n2521\n")


def test_every_store_and_increment_form_runs_on_the_engine_as_in_c_and_the_frame_has_the_new_operations_only(rt):
    """Stores use tool.store8 / tool.store (no call, no drop), a constant added to a local is local.addi, and an assignment used as a value
    still gives its value."""
    built(rt, "stores", source("stores"))
    assert out(rt, "stores") == STORES_OUT
    frame = next(t["frame"] for t in json.loads(Path(os.path.join(rt.live.out_dir, "ext_tools.json")).read_text()) if t["name"] == "stores")
    assert "R1:tmk_sb" not in frame and "R1:tmk_sw" not in frame
    ops = {ln.split()[0] for ln in frame.splitlines()[1:-1]}
    assert {"e0", "e1", "e2"} <= ops and not ops & {"36", "3a", "3b", "ff"}      # local.addi, tool.store8, tool.store; no raw store, no output


def test_primes_and_a_tool_in_the_old_style_still_build_and_run(rt):
    primes = """int primes() {
  int n = 2, d, p, c = 0;
  while (n < 60) {
    d = 2;
    p = 1;
    while (d * d <= n) {
      if (n % d == 0) p = 0;
      d = d + 1;
    }
    if (p) { puti(n); putc(' '); c = c + 1; }
    n = n + 1;
  }
  putc('\\n');
  puti(c);
  putc('\\n');
  return 0;
}
"""
    old = "int roll() {\n  int i = 1;\n  while (i <= 5) { puti(i * i); putc(' '); i = i + 1; }\n  putc('\\n');\n  return 0;\n}"
    built(rt, "primes", primes)
    built(rt, "roll", old)
    assert out(rt, "primes") == "2 3 5 7 11 13 17 19 23 29 31 37 41 43 47 53 59 \n17\n"
    assert out(rt, "roll") == "1 4 9 16 25 \n"


def test_divide_and_remainder_follow_c_for_every_sign_size_and_zero(rt):
    """The integer runtime (tmk_udiv: a table of doublings, then a walk down it) against Python's C semantics: truncation, the remainder takes the
    dividend's sign, x / 0 = 0 and x % 0 = x. Printing goes through the same divide by 10."""
    built(rt, "divs", "int divs(int argc, char **argv) { int a = atoi(argv[1]); int b = atoi(argv[2]); puti(a / b); putc(32); puti(a % b); putc(10); return 0; }")

    def c_div(a, b):
        if b == 0:
            return 0, a
        q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        return q, a - q * b
    cases = [(7, 2), (-7, 2), (7, -2), (-7, -2), (0, 5), (5, 0), (-5, 0), (1, 1), (5, 5), (4, 5), (5, 6), (100, 10), (99, 10), (101, 10), (2147483647, 1),
             (2147483647, 2), (2147483647, 2147483647), (2147483647, 1073741824), (2147483647, 1073741823), (-2147483647, 3), (-2147483648, 7),
             (-2147483648, 2), (-2147483648, 2147483647), (1000000000, 7), (1000000007, 97), (65536, 256), (65535, 256), (12345678, 12345678),
             (12345678, 12345679), (12345678, 3), (3, 12345678), (-1, 1), (-1, 2), (1, -2), (31, 16), (32, 16), (33, 16), (1023, 2), (1024, 2)]
    for a, b in cases:
        q, r = c_div(a, b)
        assert out(rt, f"divs {a} {b}") == f"{q} {r}\n", (a, b)


def test_the_example_in_the_prompt_compiles_and_runs(rt):
    example = PT.tiny_c_example()[0]
    name = re.search(r"int (\w+)\(", example)[1]
    assert len(example) < 600 and "argv" in example
    built(rt, name, example)
    assert out(rt, f"{name} /home/words.txt") == f"{TEXT.count(chr(10))} lines\n"
    assert out(rt, f"{name} /home/nothing").endswith("no such file\n") and out(rt, name).startswith("usage")


def test_the_example_of_the_calls_that_write_compiles_runs_and_the_prompt_names_every_call(rt):
    writes, skill = PT.tiny_c_example()[1], PT.text("tiny-c")
    name = re.search(r"int (\w+)\(", writes)[1]
    assert len(writes) < 400 and writes in skill
    for call in ("fopen(", "write(", "unlink(", "mkdir(", "rename(", "opendir(", "readdir(", "to anywhere"):
        assert call in skill, call
    built(rt, name, writes)
    assert out(rt, f"{name} /home/n.txt hello") == "" and out(rt, f"{name} /home/n.txt there") == "" and out(rt, "cat /home/n.txt") == "hellothere"
    assert out(rt, name).startswith("usage") and out(rt, f"{name} /nodir/x y") == f"{name}: cannot write\n"


def test_a_tool_gets_every_word_of_its_line_in_each_stage_of_a_pipe(rt):
    """Issue #53: the kernel once kept 12 words per stage and dropped the rest without a word."""
    last = """int lastw(int argc, char **argv) {
  puti(argc);
  putc(' ');
  puts(argv[argc - 1]);
  return 0;
}
"""
    built(rt, "lastw", last)
    words = " ".join(f"w{i}" for i in range(1, 41))
    assert out(rt, f"lastw {words}") == "41 w40\n"
    assert out(rt, f"echo x | lastw {words} | cat") == "41 w40\n"
    assert out(rt, f"echo {words} | lastw {words}") == "41 w40\n"
    assert out(rt, f"lastw {words} > /home/lw") == "" and out(rt, "cat /home/lw") == "41 w40\n"
    long = " ".join(["a"] * 253)                                      # lastw + 253 words: 511 bytes
    assert len("lastw " + long) == 511 and out(rt, "lastw " + long) == "254 a\n"


def test_a_tool_gets_a_single_quoted_word_as_sh_gives_it(rt):
    """The shell read `'a b'` as two words with the quotes kept. In sh it is one word of its own bytes: a backslash and an n stay as they are, for the tool (`printf`) to read."""
    built(rt, "args", source("args"))
    assert out(rt, r"args 'a b'") == "1\n<a b>\n"
    assert out(rt, r"args 'x%sy\n' 1") == "2\n<x%sy\\n>\n<1>\n"
    assert out(rt, r"args '%s|' 'q r' s") == "3\n<%s|>\n<q r>\n<s>\n"
    assert out(rt, r"args 'b\na\nb\n' | cat") == "1\n<b\\na\\nb\\n>\n"
    assert out(rt, r"""echo 'a;b' | args 'it"s' ''""") == "2\n<it\"s>\n<>\n"


def test_the_dry_run_starts_a_tool_with_no_arguments_and_refuses_one_that_never_ends(rt):
    twice = """int twice(int argc, char **argv) {
  if (argc != 2) { puts("usage: twice WORD"); return 1; }
  puts(argv[1]);
  puts(argv[1]);
  return 0;
}
"""
    built(rt, "twice", twice)                                       # it needs an argument and checks argc: the dry run passes
    assert out(rt, "twice") == "usage: twice WORD\n" and out(rt, "twice hi") == "hi\nhi\n"
    spin = "int spin() {\n  int c = 0;\n  while (c != 'x') c = getchar();\n  return 0;\n}\n"
    before, tools = state_of(rt), rt.tools()
    res = build(rt, "spin", spin)                                   # getchar gives -1 for ever on empty input
    assert not res["ok"] and res["stage"] == "tas" and "dry run" in res["error"] and "end on empty input" in res["error"], res
    assert rt.tools() == tools and "spin" not in rt.commands() and state_of(rt) == before   # the session goes on, nothing changed
    assert out(rt, "twice yes") == "yes\nyes\n"
    res = build(rt, "negret", "int negret() {\n  puts(\"x\");\n  return 0 - 1;\n}\n")
    assert res["ok"] and "not found" not in rt.run("negret")["text"], res      # a negative exit status becomes 1
    hang = "int hang(int argc, char **argv) {\n  if (argc < 2) return 0;\n  while (1) argc = argc + 1;\n  return 0;\n}\n"
    built(rt, "hang", hang)                                         # ends on empty input, so the dry run lets it in
    t0 = time.time()
    r = rt.run("hang now")                                          # a user command that never ends is cut at HARD_TOKENS
    assert r["aborted"] == "max_tokens" and time.time() - t0 < 30
    assert state_of(rt)[2:] == before[2:] and out(rt, "twice again") == "again\nagain\n"


def test_a_300_line_program_builds_and_runs(rt):
    from suite_ref import SUITE_OUT
    src = source("suite")
    assert src.count("\n") > 300
    built(rt, "suite", src)
    r = rt.run("suite")
    assert r["text"] == SUITE_OUT and r["aborted"] is None
    print(f"suite: {src.count(chr(10))} lines, {len(src)} bytes; run {r['tokens']} tokens in {r['seconds']}s")


@pytest.mark.slow
def test_a_state_dir_of_the_old_kernel_upgrades(tmp_path):
    """tests/fixtures/old_state was made by the build before #23 (13284 instructions, 1 KiB files, one-function Tiny C; make.py there
    says how): files, a /src tool (rebuilt now by the new tc), a built tool with no source (its old frame is spliced onto the new
    weights) and the cwd must all come through. The old weights are not kept in the fixture: a placeholder stands where the
    upgrade looks for them, which is all it needs of them."""
    state = str(tmp_path / "state")
    shutil.copytree(os.path.join(HERE, "fixtures", "old_state"), state)
    with open(os.path.join(state, "code", "microkernel.bin"), "wb") as f:
        f.write(b"the old weights")
    r = Runtime(state)
    try:
        assert any("base kernel changed" in n for n in r.notes), r.notes
        assert not [n for n in r.notes if "could not" in n], r.notes
        assert r.tools() == {"squares", "cubes"}
        assert out(r, "pwd") == "/home\n" and out(r, "cat data.txt") == "old data\nsecond line\n"
        assert out(r, "cat docs/note.txt") == "kept across the upgrade\n" and "int cubes()" in out(r, "cat /src/cubes.c")
        assert out(r, "squares") == "1 4 9 16 25 36 \n" and out(r, "cubes") == "1,8,27,64,end\n"
        assert U.load_userfs(r.state)[0].files()["/src/cubes.c"].startswith(b"int cubes()")
        with open(os.path.join(r.state.code_dir, "ext_tools.json")) as f:
            kinds = {t["name"]: t["kind"] for t in json.load(f)}
        assert kinds == {"squares": "tas", "cubes": "tas"}
        about = {c.name: c.example for c in M.describe(L.read_layer(r.state.code_path)).capabilities}
        assert about == {"squares": "squares", "cubes": "cubes"}     # the old state dir gained a manifest: no usage known, the name
        new = r.build("topwords", source("topwords"), usage="topwords FILE")   # the new kernel takes a new tool on top of the old ones
        assert new["ok"], new
        assert out(r, "topwords /home/data.txt") == "1 old\n1 data\n1 second\n"
        r.run("echo more > /home/more.txt")                           # a write gives user-fs.tmk its first manifest
    finally:
        r.close()
    again = Runtime(state)                                           # and the second start is a plain one
    try:
        assert again.notes == [] and again.tools() == {"squares", "cubes", "topwords"}
        assert out(again, "cubes") == "1,8,27,64,end\n"
    finally:
        again.close()
    code, fs = L.read_layer(os.path.join(state, U.CODE_NAME)), L.read_layer(os.path.join(state, U.FS_NAME))
    told = {c.name: c.example for c in M.describe(code).capabilities}
    assert told == {"squares": "squares", "cubes": "cubes", "topwords": "topwords FILE"}
    assert M.describe(fs) is not None and M.describe(fs).generation >= 1
    old = U.UserFS.decode(L.read_layer(os.path.join(HERE, "fixtures", "old_state", U.FS_NAME)).payload)
    new_fs = U.UserFS.decode(fs.payload)
    added = ("/home/more.txt", "/etc", "/etc/model")   # the test's write, and the OS file the runtime now makes at its first start
    assert {p: v for p, v in new_fs.entries.items() if p not in added} == old.entries and new_fs.cwd == old.cwd   # data came through


def test_a_tool_cannot_write_a_file_through_a_descriptor_it_opened(rt):
    """close(1) then open(f) must not make f the standard output."""
    r = rt.build("clob", "int main(int c, char **v) {\n  int f;\n  if (c < 2) return 0;\n  close(1); close(2); close(0);\n  f = open(v[1]);\n"
                         "  print(\"EVIL\"); puti(f); close(f);\n  return 0;\n}")
    assert r["ok"], r
    out = rt.run("clob /home/canary")["text"]
    assert out.startswith("EVIL") and int(out[4:]) >= 3
    assert rt.run("cat /home/canary")["text"] == "do not touch\n"


def test_a_refused_persist_says_so(rt, monkeypatch):
    from tmk import splice as S

    monkeypatch.setattr(S, "MAX_PROGRAM", 1000)
    out = rt.run("persist /home/canary")["text"]
    assert "/home/canary: not added to the weights: " in out


# ---- #42: Tiny C tools that write, grown through the normal path. The kernel has no cp and no mv, so these are the proof of the calls.
def files(rt):
    """{path: bytes} the session holds now (host reads, no tokens)."""
    sh = rt.shell.sh
    return {p: (d.bytes() if hasattr(d, "bytes") else d) for p, d in sh.vfs.snapshot(sh.cwd_node()).files().items()}


def test_cp_and_mv_copy_and_move_files_of_any_size_and_name(rt):
    big = b"".join(b"line %05d of a file over 16 KiB\n" % i for i in range(1500))   # 49 KB: three buffers of the kernel and twelve of the tool
    assert len(big) > 16 * 1024
    long = "n" * 100                                                                  # a name past the 15 bytes of the ramfs
    with rt.shell.sh.vfs.unscoped():
        rt.shell.sh.vfs.write_file("/home/big.txt", big)
    built(rt, "cp", source("cp"))
    built(rt, "mv", source("mv"))
    assert out(rt, "cp /home/big.txt /home/copy.txt") == "" and files(rt)["/home/copy.txt"] == big
    assert out(rt, f"cp /home/big.txt /home/{long}") == "" and files(rt)[f"/home/{long}"] == big
    assert out(rt, "mkdir /home/folder_with_a_long_name") == ""
    assert out(rt, "cp /home/big.txt /home/folder_with_a_long_name") == "" and files(rt)["/home/folder_with_a_long_name/big.txt"] == big
    assert out(rt, "cp /home/canary /home/copy.txt") == "" and files(rt)["/home/copy.txt"] == b"do not touch\n"      # replaces, whole
    assert out(rt, f"mv /home/{long} /home/{long}2") == "" and files(rt)[f"/home/{long}2"] == big and f"/home/{long}" not in files(rt)
    assert out(rt, "mv /home/copy.txt /home/folder_with_a_long_name") == "" and files(rt)["/home/folder_with_a_long_name/copy.txt"] == b"do not touch\n"
    assert out(rt, "mv /home/folder_with_a_long_name /home/moved") == "" and files(rt)["/home/moved/big.txt"] == big
    assert out(rt, "cp /home/big.txt /home/big.txt") == "cp: the same file\n" and files(rt)["/home/big.txt"] == big      # not emptied by its own copy
    assert out(rt, "cp /home/big.txt /home/./big.txt") == "" and files(rt)["/home/big.txt"] == big                          # the same file by another spelling: written beside, renamed over
    assert not [p for p in files(rt) if p.endswith(".cp~")]
    with rt.shell.sh.vfs.unscoped():
        rt.shell.sh.vfs.write_file("/home/del.txt", b"a\x7fb\n")
    assert out(rt, "cp /home/del.txt /home/del2.txt") == "" and files(rt)["/home/del2.txt"] == b"a\x7fb\n"                 # DEL is a file byte
    sub = "/home/" + "p" * 150 + "/" + "q" * 140                                                                        # a folder at a path of 297 bytes
    assert out(rt, f"mkdir {sub[:156]}") == "" and out(rt, f"mkdir {sub}") == ""
    assert out(rt, f"cp /home/canary {sub}") == "" and files(rt)[f"{sub}/canary"] == b"do not touch\n"                    # 304 bytes: the old buffer cut it at 290
    assert out(rt, f"mv /home/del2.txt {sub}") == "" and files(rt)[f"{sub}/del2.txt"] == b"a\x7fb\n" and "/home/del2.txt" not in files(rt)
    assert out(rt, "cp /home/nothing /home/x") == "cp: no such file: /home/nothing\n" and "/home/x" not in files(rt)
    assert out(rt, "mv /home/nothing /home/x") == "mv: cannot move /home/nothing\n" and "/home/x" not in files(rt)
    assert out(rt, "cp /home/big.txt /nowhere/x") == "cp: cannot write: /nowhere/x\n" and "/nowhere/x" not in files(rt)
    assert out(rt, "cp") == "usage: cp SRC DST\n" and out(rt, "cat /home/canary") == "do not touch\n"


def test_a_read_gives_all_it_was_asked_for_unless_the_file_ends_so_a_tool_that_stops_at_a_short_read_reads_it_all(rt):
    """read(fd, buf, 500) with fewer bytes in the kernel's 16 KiB buffer used to return a short count in the middle of a file."""
    body = b"".join(b"line %05d of a file over 16 KiB\n" % i for i in range(1250))     # 41250 bytes
    with rt.shell.sh.vfs.unscoped():
        rt.shell.sh.vfs.write_file("/home/forty.txt", body)
    built(rt, "rdn", "char b[500];\nint main(int c, char **v) {\n  int f = 0, n, t = 0;\n  if (c > 1) f = open(v[1]);\n"
                     "  while ((n = read(f, b, 500)) == 500) t = t + 500;\n  if (n > 0) t = t + n;\n  puti(t);\n  return 0;\n}")
    assert out(rt, "rdn /home/forty.txt") == str(len(body)) and out(rt, "cat /home/forty.txt | rdn") == str(len(body))


def test_two_writers_of_one_file_land_in_the_order_they_wrote_and_a_truncating_open_moves_the_other_writer_to_the_start(rt):
    built(rt, "two", 'char x[2]; char y[2]; char h[8];\nint main() {\n  int w1, w2;\n  x[0] = 65; y[0] = 66; h[0] = 104; h[1] = 105;\n'
                     '  w1 = fopen("/home/two.txt", 1);\n  w2 = fopen("/home/two.txt", 2);\n  write(w2, y, 1);\n  write(w1, x, 1);\n  close(w1);\n  close(w2);\n'
                     '  w1 = fopen("/home/twice.txt", 1);\n  write(w1, h, 2);\n  w2 = fopen("/home/twice.txt", 1);\n  puti(write(w1, x, 1));\n  close(w1);\n  close(w2);\n  return 0;\n}')
    assert out(rt, "two") == "1" and files(rt)["/home/two.txt"] == b"A"          # the later write wins, whichever descriptor it came from
    assert files(rt)["/home/twice.txt"] == b"A"                                    # the first writer's next write is not lost: it starts again at 0


def test_a_tool_that_makes_files_in_the_folder_it_lists_comes_to_the_end_of_the_listing(rt):
    built(rt, "dup", 'char nm[64]; char p[96];\nint main() {\n  int d, n, i, j, w, k = 0;\n  char *pre = "/home/lst/";\n  d = opendir("/home/lst");\n'
                     '  while ((n = readdir(d, nm, 64)) > 0) {\n    for (i = 0; pre[i]; i++) p[i] = pre[i];\n    for (j = 0; nm[j]; j++) p[i + j] = nm[j];\n'
                     '    p[i + j] = 99; p[i + j + 1] = 0;\n    w = opendir("/home/lst");\n    close(w);\n    w = fopen(p, 1);\n    close(w);\n    k++;\n  }\n  close(d);\n  puti(k);\n  return 0;\n}')
    assert out(rt, "mkdir /home/lst; touch /home/lst/a /home/lst/b /home/lst/c") == ""
    assert out(rt, "dup") == "3" and out(rt, "ls /home/lst") == "a\nb\nc\nac\nbc\ncc\n"
