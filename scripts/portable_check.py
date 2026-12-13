#!/usr/bin/env python3
"""Portability proof (issue #17): the same engine source, weights and state files give the same bytes on every OS.

    portable_check.py record RESULTS.json STATE_OUT   on Linux, after ./build.sh: run every check, write the SHA-256 of each result
                                                      to RESULTS.json and the Linux-made state dir (user-fs.tmk) to STATE_OUT
    portable_check.py verify RESULTS.json STATE_IN    on Windows / macOS, after engine/build.sh on the same build-out: run the same
                                                      checks, fail on any hash that differs, and mount STATE_IN (made on Linux)

Checks: (a) batch sessions on the compiled circuit, one with --no-fused, one fed from an --input file with bytes a text-mode
stream would change (0x1a, CR); full traces are hashed, and the scheduler (tmk/scheduler.py) must give the same ones. (b) a live session through LiveShell with files written, a per-turn token
limit, a cancel of a long turn, then user-fs.tmk saved. (c) the state dir saved on Linux is mounted and saved again: the bytes
must not change. A layer's manifest holds the time of its write, so what is compared across machines is the hash of its body.
Standard library only (no torch, no numpy), so a CI runner needs just Python and a compiler."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tmk.hardware import probe  # noqa: E402
from tmk.kernel import KERNEL_BIN, KERNEL_TXT, input_tokens, session_input  # noqa: E402
from tmk.layers import compute_base_abi_hash, read_layer  # noqa: E402
from tmk.runner import ENGINE  # noqa: E402
from tmk.scheduler import Scheduler  # noqa: E402
from tmk.shell import LiveShell, strip_echo  # noqa: E402
from tmk.userfs import FS_NAME, StateDir, UserFS, save_userfs  # noqa: E402

BATCH = [
    "mkdir /home\ncd /home\necho portable > f\ncat f\nls\npwd\nuname",
    "echo a b c | wc\nnosuchcommand\nmkdir /d\necho x > /d/y\ncat /d/y\nls /d",
    "echo tabs\tand  spaces\npwd\ncd /nowhere\npwd",
]
INPUT_LINES = ["echo a\x1ab\r", "pwd", "echo second > /x", "cat /x"]   # 0x1a ends a text-mode stream on Windows; the kernel drops it
BIG = b"".join(b"line %06d of the big file\n" % i for i in range(4000))   # a `cat` of it is 25M tokens: long enough to cancel
BIN = "caf\u00e9\ttab \u2713 \u00fcber\n".encode() * 40        # UTF-8 and tabs (the ramfs mount cannot hold control bytes; the --input check has them)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def engine(*args) -> list[dict]:
    p = subprocess.run([ENGINE, KERNEL_BIN, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if p.returncode != 0:
        sys.exit(f"engine exit {p.returncode}: {p.stderr.decode(errors='replace')[-500:]}")
    return [json.loads(ln) for ln in p.stdout.decode().splitlines()]


def read(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def body_sha(path) -> str:
    """The hash of a layer's body, to compare across machines: its manifest holds the time of the write, so the file as a whole
    differs between two machines that saved the same files at different moments."""
    return sha(read_layer(path).payload)


def batch(work, res):
    toks = []
    for i, script in enumerate(BATCH):
        t = os.path.join(work, f"b{i}.tok")
        with open(t, "w") as f:
            f.write(" ".join(input_tokens(script)))
        toks += [t, os.path.join(work, f"b{i}.trace")]
    info = engine("--jobs", str(len(BATCH)), "--device", "cpu", *toks)
    assert any(d.get("model", {}).get("circuit", "none") != "none" for d in info), "the engine did not load the compiled circuit"
    for i in range(len(BATCH)):
        res[f"batch.fused.{i}"] = sha(read(toks[2 * i + 1]))
    with Scheduler() as sched:   # hardware detection, a background lane and the foreground path give the same sessions
        for results, where in (sched.submit(BATCH, tokens=True).result(120), sched.run(BATCH, tokens=True)):
            assert where["lane"] == "cpu" and [sha((" ".join(r["tokens"]) + "\n").encode()) for r in results] == \
                [res[f"batch.fused.{i}"] for i in range(len(BATCH))], where
    engine("--no-fused", toks[0], os.path.join(work, "nf.trace"))   # the generic sparse path: the same trace, bit for bit
    assert read(os.path.join(work, "nf.trace")) == read(toks[1]), "--no-fused trace differs from the circuit's"
    tok, inp, out = (os.path.join(work, n) for n in ("in.tok", "in.bin", "in.trace"))
    with open(tok, "w") as f:
        f.write(" ".join(input_tokens("")))
    with open(inp, "wb") as f:
        f.write(session_input(INPUT_LINES))
    engine("--program", KERNEL_TXT, "--input", inp, "--max-tokens", "5000000", tok, out)
    res["batch.input"] = sha(read(out))


def userfs_in(state):
    fs = UserFS()
    fs.set_dir("/data")
    fs.set_file("/data/big", BIG)
    fs.set_file("/data/bin", BIN)
    fs.set_file("/data/readme", b"portable files\n")
    save_userfs(state, fs, compute_base_abi_hash(KERNEL_TXT))


def live(work, res):
    state = StateDir(os.path.join(work, "state"))
    userfs_in(state)
    outs = []
    sh = LiveShell(state_dir=state)
    for ln in ["mkdir /w", "cd /w", "echo portable > f", "echo more >> f", "cat f", "cat /data/readme", "cat /data/bin | wc", "ls /data",
               "pwd", "nosuchcommand"]:
        outs.append(sh.run(ln))
    r = sh.run("cat /data/big | wc", max_tokens=3_000_000)   # a per-turn limit: the turn is undone
    assert r.get("aborted") == "max_tokens", r
    outs.append(r)

    def canceller():
        while not sh.cancel():   # False until the turn is armed; once sent it is re-sent until the turn ends
            threading.Event().wait(0.01)

    th = threading.Thread(target=canceller, daemon=True)
    th.start()
    r = sh.run("cat /data/big | wc", timeout_ms=600_000)   # a limit arms the turn; 0.5 s on a fast CPU, so the cancel lands first
    th.join(30)
    assert r.get("aborted") == "cancelled", r
    outs += [r, sh.run("cat f"), sh.run("pwd")]
    fin = sh.close()
    assert fin["halted"] is not None
    res["live.tokens"] = sha(" ".join(fin["tokens"]).encode())
    res["live.steps"] = sha(json.dumps([[o["line"], o["stdout"], o["generated_tokens"], o["context_tokens"], o.get("aborted")]
                                         for o in outs]).encode())
    assert strip_echo(outs[4]["stdout"]) == "portable\nmore\n", outs[4]
    saved = read(state.fs_path)
    res["live.userfs"] = body_sha(state.fs_path)
    sh = LiveShell(state_dir=state)   # the same state dir again: the boot and mount checkpoints written above are read back
    res["live.reboot"] = sha(sh.run("cat /w/f")["stdout"].encode())
    assert sh.boot.get("checkpoint") in ("loaded", "mounted"), sh.boot   # not "miss": the checkpoint file reads back
    sh.close()
    assert read(state.fs_path) == saved, "mounting and closing changed user-fs.tmk"
    return state


def mount(state_dir, res):
    """(c) a state dir made elsewhere: mounted, read, and saved again with the same bytes."""
    work = tempfile.mkdtemp(prefix="tmk_mount_")
    try:
        os.makedirs(os.path.join(work, "state"))
        shutil.copyfile(os.path.join(state_dir, FS_NAME), os.path.join(work, "state", FS_NAME))
        before = read(os.path.join(work, "state", FS_NAME))
        sh = LiveShell(state_dir=os.path.join(work, "state"))
        out = [sh.run(ln)["stdout"] for ln in ["cat /w/f", "cat /data/readme", "cat /data/bin | wc", "ls /data", "pwd"]]
        assert "portable\nmore\n" in out[0], out
        assert sh.sync()["changed"] is False, "user-fs.tmk saved again from the same state is not the same bytes"
        sh.close()
        assert read(os.path.join(work, "state", FS_NAME)) == before
        res["mount.stdout"] = sha("".join(out).encode())
        res["mount.userfs"] = body_sha(os.path.join(work, "state", FS_NAME))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv):
    if len(argv) != 4 or argv[1] not in ("record", "verify"):
        sys.exit(__doc__)
    mode, results, state_dir = argv[1:]
    res: dict[str, str] = {}
    print(probe(gpu=False).describe())
    work = tempfile.mkdtemp(prefix="tmk_portable_")
    try:
        batch(work, res)
        state = live(work, res)
        if mode == "record":
            os.makedirs(state_dir, exist_ok=True)
            shutil.copyfile(state.fs_path, os.path.join(state_dir, FS_NAME))
        mount(state_dir, res)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if mode == "record":
        with open(results, "w") as f:
            json.dump(res, f, indent=1, sort_keys=True)
        print(f"recorded {len(res)} results in {results}")
        return 0
    with open(results) as f:
        ref = json.load(f)
    bad = [k for k in sorted(set(ref) | set(res)) if ref.get(k) != res.get(k)]
    for k in sorted(res):
        print(f"{'DIFF' if k in bad else 'ok  '} {k} {res[k][:16]}" + (f" (reference {str(ref.get(k))[:16]})" if k in bad else ""))
    print(f"{len(res) - len(bad)} of {len(ref)} results equal the Linux reference" if bad else f"all {len(ref)} results equal the Linux reference")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
