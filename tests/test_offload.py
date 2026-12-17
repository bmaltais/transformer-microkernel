"""Issue #17, goal 3: offload of batch sessions to a tailnet peer (tmk/offload.py). No network: a fake `ssh` first on PATH runs the
remote command locally with sh, with its cache in a temp dir, so the real remote script and the real engine run. The engine is
"compiled" by a stub that copies build-out/tmk_engine, except in the one slow test that runs the real build.sh.
$TMK_TEST_PEER=host also runs one live test against a real peer."""
import json
import os
import shutil
import stat
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tmk import offload
from tmk.kernel import KERNEL_BIN
from tmk.offload import OffloadError, check_host, connect
from tmk.runner import ENGINE, run_engine

pytestmark = pytest.mark.skipif(not (os.path.exists(KERNEL_BIN) and os.path.exists(ENGINE) and os.path.exists(offload.CIRCUIT)),
                                reason="run ./build.sh first")
SCRIPTS = ["uname\n", "echo a b c > /f\ncat /f /f | wc\nls /\n", "nosuchcmd\n"]

# The fake ssh. Host names pick what it does: dead* = ssh exit 255, hang* = never answers, garbage* = no marker, x-<mutation> = the
# genuine reply recorded by the last normal call, damaged as the name says; any other host runs the command here (gpu* sees a GPU).
FAKE_SSH = '''#!{python}
import io, json, os, re, subprocess, sys, tarfile, time, zlib
a = sys.argv[1:]
i = a.index("--")
host, cmd = a[i + 1], a[i + 2]
d = os.environ["FAKE_DIR"]
data = sys.stdin.buffer.read()
with open(d + "/calls", "a") as f:
    f.write(json.dumps({{"host": host, "stdin": len(data), "cmd": cmd}}) + "\\n")
if host.startswith("dead"):
    sys.stderr.write("ssh: Could not resolve hostname " + host + "\\x1b[31m\\n")
    sys.exit(255)
if host.startswith("hang"):
    time.sleep(60)
if host.startswith("leaky"):   # like a ProxyCommand or ControlPersist child: it outlives ssh and keeps its pipes
    subprocess.Popen(["sleep", "20"])
if host.startswith("garbage"):
    print("hello")
    sys.exit(0)
if host.startswith("x-"):
    reply = open(d + "/reply.bin", "rb").read()
    mark = b"\\nTMK-OFFLOAD-1 OK\\n"
    k = reply.index(mark) + len(mark)
    head, raw = reply[:k], zlib.decompress(reply[k:], 31)
    old = tarfile.open(fileobj=io.BytesIO(raw))
    members = {{m.name: old.extractfile(m).read() for m in old}}
    how = host[2:]
    if how == "extra": members["evil"] = b"x"
    elif how == "traversal": members["../000000.trace"] = members.pop("000000.trace")
    elif how == "circuit": members["engine.out"] = re.sub(rb'"circuit": "[0-9a-f]+"', b'"circuit": "0000"', members["engine.out"])
    elif how == "job":
        bump = lambda m: b'"prompt_tokens": %d' % (int(m[1]) + 1)
        members["engine.out"] = re.sub(rb'"prompt_tokens": (\\d+)', bump, members["engine.out"])
    elif how == "device": members["engine.out"] = re.sub(rb'"device": "[a-z]+"', b'"device": "tpu"', members["engine.out"])
    elif how == "nodevice": members["engine.out"] = members["engine.out"].replace(b'"device"', b'"devise"')
    elif how == "wall": members["engine.out"] = re.sub(rb'"wall_seconds": [0-9.]+', b'"wall_seconds": "1"', members["engine.out"])
    elif how == "badhex": members["000000.trace"] = b"out(zz)"
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tf:
        for n, b in members.items():
            ti = tarfile.TarInfo(n); ti.size = len(b); tf.addfile(ti, io.BytesIO(b))
    body = out.getvalue()
    if how == "truncated": body = body[: len(body) // 2]
    sys.stdout.buffer.write((b"Last login: today\\n*** motd ***" if how == "noise" else b"") + head + body)
    sys.exit(0)
env = dict(os.environ)
env["PATH"] = d + ("/gpubin" if host.startswith("gpu") else "/nogpubin") + os.pathsep + env["PATH"]
p = subprocess.run(["sh", "-c", cmd], input=data, stdout=subprocess.PIPE, env=env)
if os.path.exists(d + "/record") and b"TMK-OFFLOAD-1 OK" in p.stdout:
    open(d + "/reply.bin", "wb").write(p.stdout)
sys.stdout.buffer.write(p.stdout)
sys.exit(p.returncode)
'''
FAKE_CXX = '#!/bin/sh\nprev=; for a in "$@"; do [ "$prev" = -o ] && out=$a; prev=$a; done; cp {engine} "$out"\n'


def script(path, text):
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


@pytest.fixture(scope="module")
def fake(tmp_path_factory):
    """The fake ssh and a clean 'remote' cache for this module; yields the folder with the call log."""
    d = tmp_path_factory.mktemp("offload")
    for sub in ("bin", "gpubin", "nogpubin", "cache"):
        os.makedirs(d / sub)
    script(d / "bin" / "ssh", FAKE_SSH.format(python=sys.executable))
    script(d / "gpubin" / "nvidia-smi", "#!/bin/sh\necho 'GPU 0: Fake (UUID: x)'\n")
    script(d / "nogpubin" / "nvidia-smi", "#!/bin/sh\nexit 9\n")
    script(d / "gpubin" / "g++", "#!/bin/sh\nexit 0\n")
    script(d / "cxx", FAKE_CXX.format(engine=ENGINE))
    mp = pytest.MonkeyPatch()
    mp.setenv("PATH", f"{d / 'bin'}{os.pathsep}{os.environ['PATH']}")
    mp.setenv("FAKE_DIR", str(d))
    mp.setenv("XDG_CACHE_HOME", str(d / "cache"))
    mp.setenv("CXX", str(d / "cxx"))
    mp.setenv("NVCC", "false")
    yield d
    mp.undo()


def calls(d):
    p = d / "calls"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def cache_entries(d):
    return sorted(os.listdir(d / "cache" / "tmk-os"))


@pytest.fixture(scope="module")
def genuine(fake):
    """A first batch through the fake peer (builds in the stub way) and the same one run locally."""
    peer = connect("somehost")
    (fake / "record").touch()   # the fake peer keeps this reply for the damaged-reply tests
    results, info = peer.run_engine(SCRIPTS, tokens=True)
    os.remove(fake / "record")
    return peer, results, info, run_engine(SCRIPTS)


def test_token_exact_and_cold_then_warm(fake, genuine):
    peer, results, info, (local, _) = genuine
    assert peer.name == "somehost" and info["host"] == "somehost" and info["model"]["circuit"] == offload._circuit_hash()
    assert [r["tokens"] for r in results] == [r["tokens"] for r in local]
    for r, ref in zip(results, local, strict=True):
        assert r["stdout"] == ref["stdout"]
        assert all(r[k] == ref[k] for k in ("job", "prompt_tokens", "generated_tokens", "halted", "aborted"))
    assert info["jobs_meta"].keys() == {0, 1, 2} and info["jobs"] == 3
    runs = [c for c in calls(fake) if c["host"] == "somehost" and "TMK-PROBE" not in c["cmd"]]
    assert len(runs) == 2 and runs[0]["stdin"] < 20_000 < runs[1]["stdin"], "a warm try, NEED, then one upload"
    assert len([e for e in cache_entries(fake) if e.startswith(("engine-", "model-"))]) == 2


def test_run_script_sends_a_batch_through_the_scheduler(fake, genuine):
    """The real scheduler with the real peer: what `run.py --parallel --offload HOST` does."""
    from tmk.runner import run_script

    text = "echo a > /f\ncat /f &\nwc /f &\n"
    out, res, info, _ = run_script(text, parallel=True, jobs=2, remote=genuine[0], send=True)
    assert info["lane"] == "remote" and info["host"] == "somehost" and "fallback" not in info
    here, lres, linfo, _ = run_script(text, parallel=True, jobs=2)
    assert out == here and [r["tokens"] for r in res] == [r["tokens"] for r in lres] and linfo["lane"] == "cpu"


def test_warm_call_is_one_small_call_and_leaves_only_the_cache(fake, genuine):
    n = len(calls(fake))
    results, _ = genuine[0].run_engine(SCRIPTS[:1])   # outputs only
    assert len(calls(fake)) == n + 1 and calls(fake)[-1]["stdin"] < 20_000
    assert "tokens" not in results[0] and results[0]["stdout"] == genuine[3][0][0]["stdout"]
    assert not [e for e in cache_entries(fake) if e.startswith("run.")]
    assert results[0]["generated_tokens"] == genuine[1][0]["generated_tokens"]


def test_cuda_asked_on_a_peer_without_a_gpu_still_gives_the_cpu_result(fake, genuine):
    results, _ = genuine[0].run_engine(SCRIPTS[:2], device="cuda", max_gen=50_000_000)
    assert [r["stdout"] for r in results] == [r["stdout"] for r in genuine[3][0][:2]]


@pytest.mark.parametrize("how", ["extra", "traversal", "truncated", "circuit", "job", "notout", "badhex", "device", "nodevice", "wall"])
def test_a_damaged_or_hostile_reply_is_refused(fake, genuine, how):
    peer = offload.Peer(f"x-{how}")
    with pytest.raises(OffloadError) as e:
        peer.run_engine(SCRIPTS, tokens=how != "notout")   # notout: the recorded full traces, though only outputs were asked for
    assert "\n" not in str(e.value) and str(e.value)


def test_a_helper_that_keeps_the_pipes_does_not_hold_the_call(fake, genuine):
    t = time.time()
    results, _ = offload.Peer("leaky").run_engine(SCRIPTS, tokens=True)
    assert time.time() - t < 15 and [r["stdout"] for r in results] == [r["stdout"] for r in genuine[3][0]]


def test_a_dead_client_ends_the_engine_and_leaves_no_files(tmp_path, monkeypatch):
    """The remote script alone, its reader gone in the middle of a batch (what sshd does when the client dies)."""
    c = tmp_path / "tmk-os"
    os.makedirs(c / "engine-aa")
    script(c / "engine-aa" / "tmk_engine", f"#!/bin/sh\necho $$ > {tmp_path}/pid\nexec sleep 60\n")
    (c / "model-bb.bin").write_bytes(b"x")
    command = offload._command(offload._RUN.replace("sleep 5", "sleep 0.2"), "aa", "bb", "cpu", "-", "60", "1", "1")
    with offload._batch_tar(["start"]) as stdin:
        p = subprocess.Popen(["sh", "-c", command], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env={**os.environ, "XDG_CACHE_HOME": str(tmp_path)})
    until = time.time() + 10
    while not ((tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip()) and time.time() < until:
        time.sleep(0.02)
    pid = int((tmp_path / "pid").read_text())
    p.stdout.close()
    p.wait(timeout=10)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert sorted(os.listdir(c)) == ["engine-aa", "model-bb.bin"]


def test_the_reply_ends_with_the_engine_when_the_shell_started_with_sigterm_ignored(tmp_path):
    """A shell that starts with SIGTERM ignored cannot catch or reset it (POSIX): the heartbeat lived on after a plain `kill`, and the script
    waited on it for ever (seen in the suite: a test that ran run.py in-process left its worker ignoring SIGTERM)."""
    c = tmp_path / "tmk-os"
    os.makedirs(c / "engine-aa")
    script(c / "engine-aa" / "tmk_engine", "#!/bin/sh\nsleep 0.5\n")
    (c / "model-bb.bin").write_bytes(b"x")
    command = offload._command(offload._RUN.replace("sleep 5", "sleep 0.2"), "aa", "bb", "cpu", "-", "60", "1", "1")
    with offload._batch_tar(["start"]) as stdin:
        p = subprocess.Popen(["sh", "-c", "trap '' TERM; exec sh -c \"$1\"", "sh", command], stdin=stdin, stdout=subprocess.PIPE,      # (an ignore outlives exec)
                             stderr=subprocess.DEVNULL, env={**os.environ, "XDG_CACHE_HOME": str(tmp_path)})
    try:
        out, _ = p.communicate(timeout=20)
    finally:
        p.kill()
    assert b"TMK-OFFLOAD-1 OK" in out


def test_no_fastpath_reaches_the_peer(fake, genuine):
    _, info = genuine[0].run_engine(["uname\n"], fastpath=False)
    assert info["model"]["fastpath"] is False and info["model"]["circuit"] == "none"


def test_a_build_that_changes_while_it_is_sent_is_not_sent(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    hashes = iter(["1" * 16, "2" * 16])
    monkeypatch.setattr(offload, "_model_hash", lambda path: next(hashes))
    with pytest.raises(OffloadError, match="changed while"):
        offload.Peer("somehost").run_engine(["uname\n"])


def test_noise_before_the_marker_is_skipped(fake, genuine):
    results, _ = offload.Peer("x-noise").run_engine(SCRIPTS, tokens=True)
    assert [r["stdout"] for r in results] == [r["stdout"] for r in genuine[3][0]]


def test_ssh_failures_are_one_clean_line(fake, genuine, monkeypatch):
    with pytest.raises(OffloadError, match=r"cannot reach dead1 over ssh: ssh: Could not resolve hostname dead1\?\[31m$"):
        offload.Peer("dead1").run_engine(SCRIPTS)
    with pytest.raises(OffloadError, match="no reply"):
        offload.Peer("garbage").run_engine(SCRIPTS)
    monkeypatch.setattr(offload, "SLACK", 0)
    t = time.time()
    with pytest.raises(OffloadError, match="no answer within 1 s"):
        offload.Peer("hang").run_engine(SCRIPTS, timeout=1)
    assert time.time() - t < 10
    with pytest.raises(OffloadError, match="not found|cannot run"):
        monkeypatch.setenv("PATH", "/nonexistent")
        offload.Peer("somehost").run_engine(SCRIPTS)


def test_reply_size_is_bounded(fake, genuine, monkeypatch):
    peer = genuine[0]
    monkeypatch.setattr(offload, "MAX_REPLY", 50)
    with pytest.raises(OffloadError, match="reply over"):
        peer.run_engine(SCRIPTS)
    monkeypatch.setattr(offload, "MAX_REPLY", 1 << 20)
    monkeypatch.setattr(offload, "MAX_UNPACKED", 1000)
    with pytest.raises(OffloadError, match="damaged"):
        peer.run_engine(SCRIPTS)


def test_a_remote_failure_names_its_cause(fake, genuine, tmp_path):
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"not weights")
    with pytest.raises(OffloadError, match=r"the engine failed \(1\)"):
        offload.Peer("somehost").run_engine(SCRIPTS[:1], model=str(bad))
    assert not [e for e in cache_entries(fake) if e.startswith("run.")]


def test_bad_arguments_and_limits(fake, genuine):
    peer = genuine[0]
    for kw in ({"device": "tpu"}, {"max_gen": -1}, {"timeout": 0}, {"max_gen": "5; rm -rf /"}):
        with pytest.raises(OffloadError):
            peer.run_engine(SCRIPTS[:1], **kw)
    with pytest.raises(OffloadError, match="at most"):
        peer.run_engine(["uname\n"] * (offload.MAX_SESSIONS + 1))
    assert peer.run_engine([]) == ([], {"jobs_meta": {}, "host": "somehost", "host_wall_seconds": 0.0})


@pytest.mark.parametrize("host", ["-oProxyCommand=x", "a b", "a;b", "a$(b)", "a`b`", "a'b", 'a"b', "a\nb", "", " ", "a|b", "a&b",
                                  "../x", "a\\b", None, 5])
def test_hostile_hosts_never_reach_ssh(fake, host):
    n = len(calls(fake))
    with pytest.raises(OffloadError):
        connect(host)
    assert len(calls(fake)) == n


@pytest.mark.parametrize("host", ["gx10-f5f4", "100.64.1.2", "me@box.example.com", "fd7a:115c::1", "_alias", "a%eth0"])
def test_usable_hosts(host):
    assert check_host(host) == host


def test_remote_scripts_survive_any_login_shell():
    """One line, no ' or \\ in it: a login shell hands `sh -c '...'` over unchanged."""
    for s in (offload._RUN, offload._PROBE):
        c = offload._command(s, "a")
        body = c[len("sh -c '"):c.index("' tmk-offload")]
        assert "\n" not in c and not set("'\\") & set(body)


# ------------------------------------------------------------------------------------------------------------------ auto
def tailnet(d, peers, state="Running", me=1):
    """A fake `tailscale` whose status --json lists `peers` (name, user, os, online, extra)."""
    st = {"BackendState": state, "Self": {"UserID": me, "OS": "linux", "DNSName": "me.tail.ts.net."},
          "Peer": {f"k{i}": {"DNSName": f"{n}.tail.ts.net.", "UserID": u, "OS": o, "Online": on,
                                       "TailscaleIPs": [f"100.64.0.{i}"], **x}
                   for i, (n, u, o, on, x) in enumerate(peers)}}
    (d / "ts.json").write_text(json.dumps(st))
    script(d / "bin" / "tailscale", f"#!/bin/sh\ncat {d / 'ts.json'}\n")


@pytest.fixture
def no_tailscale(fake):
    yield
    for n in ("tailscale",):
        if (fake / "bin" / n).exists():
            os.remove(fake / "bin" / n)


def test_auto_takes_the_first_gpu_peer_of_the_same_user(fake, no_tailscale):
    tailnet(fake, [("zeta", 1, "linux", True, {}), ("gpu-b", 1, "linux", True, {}), ("gpu-a", 1, "macOS", True, {}),
                   ("gpu-off", 1, "linux", False, {}), ("gpu-shared", 1, "linux", True, {"ShareeNode": True}),
                   ("gpu-other", 2, "linux", True, {}), ("gpu-win", 1, "windows", True, {}), ("dead-x", 1, "linux", True, {})])
    n = len(calls(fake))
    peer = connect("auto")
    assert (peer.name, peer.gpu) == ("gpu-a", True)
    asked = sorted(c["host"] for c in calls(fake)[n:])
    assert asked == ["dead-x", "gpu-a", "gpu-b", "zeta"]   # the others are never contacted


def test_auto_says_which_thing_is_missing(fake, no_tailscale, monkeypatch):
    tailnet(fake, [("plain", 1, "linux", True, {})])
    with pytest.raises(OffloadError, match="none of 1 tailnet machines .*plain.* GPU"):
        connect("auto")
    tailnet(fake, [("gpu-x", 2, "linux", True, {})])
    with pytest.raises(OffloadError, match="no other online"):
        connect("auto")
    tailnet(fake, [], state="NeedsLogin")
    with pytest.raises(OffloadError, match="not logged in"):
        connect("auto")
    (fake / "bin" / "tailscale").write_text("#!/bin/sh\necho nonsense; exit 1\n")
    with pytest.raises(OffloadError, match="not running or not logged in"):
        connect("auto")
    os.remove(fake / "bin" / "tailscale")
    monkeypatch.setattr(shutil, "which", lambda n: None)
    monkeypatch.setattr(offload, "TAILSCALE_APP", "/nonexistent")
    with pytest.raises(OffloadError, match="tailscale command is not installed"):
        connect("auto")


# ----------------------------------------------------------------------------------------------- real build, and a live peer
@pytest.mark.slow
def test_a_real_build_on_the_peer(fake, monkeypatch):
    """No stub: the peer compiles engine/build.sh's output itself (a new cache, so it is a cold call) and gets the same tokens."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(fake / "cache2"))
    monkeypatch.delenv("CXX")
    monkeypatch.setenv("NVCC", "false")
    t = time.time()
    results, _ = offload.Peer("somehost").run_engine(SCRIPTS, tokens=True)
    local, _ = run_engine(SCRIPTS)
    assert [r["tokens"] for r in results] == [r["tokens"] for r in local]
    assert time.time() - t < 300


@pytest.mark.skipif(not os.environ.get("TMK_TEST_PEER"), reason="set TMK_TEST_PEER=host to run against a real peer")
@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_live_peer_is_token_exact(device):
    from test_cuda import MIXED
    peer = connect(os.environ["TMK_TEST_PEER"])
    local, _ = run_engine(MIXED, jobs=4)
    t = time.time()
    results, info = peer.run_engine(MIXED, tokens=True, device=device)
    print(f"\n{device}: {len(MIXED)} sessions in {time.time() - t:.1f} s on {peer.name}: {info['model']['device']}, "
          f"reruns {info.get('cpu_reruns')}")
    assert info["model"]["device"] == device and info.get("cpu_reruns", 0) == 0, info
    assert [r["tokens"] for r in results] == [r["tokens"] for r in local]
    assert [r["stdout"] for r in results] == [r["stdout"] for r in local]
