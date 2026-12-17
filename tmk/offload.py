"""Run batch sessions on a peer of the user's tailnet (issue #17, goal 3): optional, opt-in, nothing here contacts a machine
until `connect()` is called.

Transport is the OpenSSH client as a subprocess (Linux, macOS and Windows 10+ have it): Tailscale gives the network and the names,
ssh gives the authentication, and there is no daemon, no listening port and no new dependency. ssh runs with BatchMode, so a host
key it does not know or a key it needs a passphrase for is an error here: run `ssh host` once by hand first.

The peer needs sh, tar, gzip and a C++ compiler (nvcc and a GPU are optional): no repo, no Python. The client ships the engine
sources, the circuit header and the weights; the peer builds them with the same `engine/build.sh` into a content-addressed cache,
`${XDG_CACHE_HOME:-~/.cache}/tmk-os/engine-<hash>` and `model-<hash>.bin`, so the client's own files are always what runs (every
bake gives another circuit hash). One batch is one ssh call: the .tok files go in on stdin as a tar.gz, the outputs come back on
stdout as a tar.gz after a marker line. A warm call just runs; only when the peer answers NEED does a second call carry the
sources and weights too (gzip makes the 180 MB of weights about 1 MB).

The peer's reply is not trusted: sizes are bounded, only the expected tar members are read (in memory, never extracted by name),
the job lines must match what was sent, and the engine must report the circuit this checkout compiled."""

from __future__ import annotations

import concurrent.futures
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import zlib
from dataclasses import dataclass

from .kernel import BUILD, KERNEL_BIN, ROOT, input_tokens

MAX_SESSIONS = 20000            # the engine takes its files as arguments: 20000 pairs stay far below ARG_MAX
MAX_REPLY = 512 << 20           # compressed bytes read from a peer
MAX_UNPACKED = 1 << 30          # the same, decompressed (a full trace is about 6 bytes per token)
DEFAULT_CAP = 6 * 3600          # seconds for a batch without a timeout; a client that dies is noticed by the script's heartbeat
SLACK = 120                     # seconds for transfers on top of the engine's own limit
BUILD_ALLOWANCE = 900           # and for compiling the engine on the peer
CONNECT_TIMEOUT = 10
MARK = b"\nTMK-OFFLOAD-1 "
PROBE_MARK = b"\nTMK-PROBE-1 "
DEVICES = ("auto", "cpu", "cuda")
SSH_OPTS = ["-T", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
HULL = os.path.join(ROOT, "vendor", "transformer-vm", "transformer_vm", "attention", "hull2d_cht.h")   # where engine/build.sh looks
CIRCUIT = os.path.join(BUILD, "tmk_circuit.h")
_HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:@%-]{0,254}")


class OffloadError(RuntimeError):
    """Offload failed in one line a user can act on; the caller runs the batch locally instead."""


# The remote scripts run as `sh -c '<script>' tmk-offload ARGS` so that any login shell (bash, zsh, fish, csh) hands them over
# unchanged: one line, and no ' or \ in it. Arguments are hex, digits or a device name, checked by the client.
# While the engine runs, an empty line goes out every 5 s: when the client is gone that write fails, and the engine is ended. The heartbeat ends by SIGKILL: a shell started with SIGTERM ignored keeps it so (POSIX), and a plain kill left it, and the reply, running for ever.
_RUN = """
C=${XDG_CACHE_HOME:-$HOME/.cache}/tmk-os; EH=$1; MH=$2; DEV=$3; GEN=$4; LIM=$5; OUTS=$6; FAST=$7;
E=$C/engine-$EH; M=$C/model-$MH.bin; W=; fresh=; need=;
cleanup() { [ -z "$W" ] || rm -rf "$W"; };
fail() { echo "tmk-offload: $*" >&2; exit 1; };
prune() { ls -1dt "$C"/$1 2>/dev/null | tail -n +4 |
  while read -r d; do [ -n "$(find "$d" -maxdepth 0 -mmin -60)" ] || rm -rf "$d"; done; };
trap cleanup EXIT; trap "exit 1" HUP INT TERM PIPE;
mkdir -p "$C" || fail "cannot create $C";
W=$(mktemp -d "$C/run.XXXXXX") || fail "cannot make a work folder in $C";
tar xzf - -C "$W" || fail "cannot read the batch";
if [ -x "$E/tmk_engine" ]; then touch -c "$E";
elif [ -d "$W/engine" ]; then
  sh "$W/engine/build.sh" "$W/out" "$W/hull" >"$W/build.log" 2>&1 ||
    fail "the engine build failed: $(grep -i -m 1 error "$W/build.log" || tail -n 1 "$W/build.log")";
  mkdir -p "$E"; [ -f "$W/out/libtmk_cuda.so" ] && mv "$W/out/libtmk_cuda.so" "$E/";
  mv "$W/out/tmk_engine" "$E/tmk_engine" || fail "cannot install the engine"; fresh=1;
else need="$need engine"; fi;
if [ -f "$M" ]; then touch -c "$M";
elif [ -f "$W/model.bin" ]; then mv "$W/model.bin" "$M" || fail "cannot install the model"; fresh=1;
else need="$need model"; fi;
if [ -n "$need" ]; then echo; echo "TMK-OFFLOAD-1 NEED$need"; exit 0; fi;
if [ -n "$fresh" ]; then prune "engine-*"; prune "model-*.bin"; fi;
find "$C" -maxdepth 1 -name "run.*" -mmin +1440 -exec rm -rf {} + 2>/dev/null;
cd "$W/io" || fail "the batch has no sessions";
n=$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 1);
opt=; [ "$OUTS" = 1 ] && opt=--outputs-only; [ "$GEN" = - ] || opt="$opt --max-gen $GEN"; [ "$FAST" = 1 ] || opt="$opt --no-fastpath";
lim=; command -v timeout >/dev/null && lim="timeout $LIM";
nice -n 10 $lim "$E/tmk_engine" "$M" --jobs "$n" --device "$DEV" $opt $(cat args) >engine.out 2>engine.err </dev/null & p=$!;
(trap "" PIPE; while sleep 5 </dev/null >/dev/null 2>&1; do echo 2>/dev/null || { kill $p; break; }; done) & h=$!;
trap "kill $p $h 2>/dev/null; exit 1" HUP INT TERM PIPE;
wait $p; rc=$?; kill -9 $h 2>/dev/null; wait $h 2>/dev/null;
case $rc in 0|2) ;; 124) fail "the engine passed its time limit of $LIM s";; *)
  fail "the engine failed ($rc): $(tail -n 1 engine.err | cut -c1-200)";; esac;
echo; echo "TMK-OFFLOAD-1 OK"; tar cf - engine.out *.trace | gzip -1;
"""
_PROBE = """
t=0; c=0; g=0; command -v tar >/dev/null && command -v gzip >/dev/null && t=1; command -v g++ >/dev/null && c=1;
nvidia-smi -L 2>/dev/null | grep -q "^GPU " && g=1; echo; echo "TMK-PROBE-1 $t $c $g";
"""


def _oneline(script: str) -> str:
    return " ".join(ln.strip() for ln in script.strip().splitlines())


def _command(script: str, *args: str) -> str:
    return " ".join([f"sh -c '{_oneline(script)}' tmk-offload", *args])


def _clean(text: str, n: int = 200) -> str:
    """One printable line: what a peer says goes into an error message, never a terminal."""
    return re.sub(r"[^\x20-\x7e]", "?", text.strip())[:n]


def check_host(host) -> str:
    """A host name, a 100.x address, user@host or an ssh alias. Nothing that ssh could read as an option or a shell as syntax."""
    if not isinstance(host, str) or not _HOST.fullmatch(host):
        raise OffloadError(f"{_clean(repr(host), 60)} is not a usable host (letters, digits and . : @ % _ - only, no leading -)")
    return host


# ---------------------------------------------------------------------------------------------------------------- ssh
def _ssh(host: str, command: str, stdin, limit: float, max_out: int | None = None, connect: int = CONNECT_TIMEOUT):
    """One ssh call: returns (exit code, stdout bytes, last stderr line). The reply is capped at max_out bytes and the call at
    `limit` seconds."""
    max_out = max_out or MAX_REPLY
    argv = ["ssh", *SSH_OPTS, "-o", f"ConnectTimeout={connect}", "--", host, command]
    chunks, why = [], []
    with tempfile.TemporaryFile() as errf:   # a file, not a pipe: a helper ssh leaves behind (ProxyCommand, ControlPersist) may keep it open
        try:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL if stdin is None else stdin, stdout=subprocess.PIPE, stderr=errf)
        except OSError as e:
            raise OffloadError(f"the OpenSSH client (ssh) cannot run: {_clean(str(e))}") from e

        def read():
            size = 0
            for chunk in iter(lambda: p.stdout.read1(1 << 20), b""):
                size += len(chunk)
                if size > max_out:
                    why.append(f"reply over {max_out} bytes")
                    p.kill()
                    break
                chunks.append(chunk)

        t = threading.Thread(target=read, daemon=True)
        t.start()
        try:
            rc = p.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            why.append(f"no answer within {limit:.0f} s")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        t.join(5)                # ssh has ended, so all it wrote is in the pipe; only a helper that holds it keeps the reader waiting
        if not t.is_alive():     # closing the pipe under a blocked reader would wait for that helper too
            p.stdout.close()
        errf.seek(max(0, errf.seek(0, os.SEEK_END) - 4096))
        tail = errf.read().decode("utf-8", "replace")
    err = _clean(next((ln for ln in reversed(tail.splitlines()) if ln.strip()), ""))
    if why:
        raise OffloadError(f"{host}: {why[0]}")
    if rc == 255:
        raise OffloadError(f"cannot reach {host} over ssh: {err or 'connection failed'}")
    return rc, b"".join(chunks), err


def _after(out: bytes, mark: bytes):
    """What follows the marker line: login scripts may print anything before it. Returns (status text, rest) or None."""
    i = out.find(mark)
    j = out.find(b"\n", i + len(mark)) if i >= 0 else -1
    return None if j < 0 else (out[i + len(mark):j].decode("ascii", "replace")[:100], out[j + 1:])


def _probe(host: str, connect: int = CONNECT_TIMEOUT) -> dict:
    rc, out, err = _ssh(host, _command(_PROBE), None, connect + 20, max_out=1 << 20, connect=connect)
    r = _after(out, PROBE_MARK)
    flags = r[0].split() if r else []
    if rc != 0 or len(flags) != 3 or any(f not in ("0", "1") for f in flags):
        raise OffloadError(f"{host} did not answer a probe: {err or 'no reply from its shell'}")
    return {"tools": flags[0] == "1", "compiler": flags[1] == "1", "gpu": flags[2] == "1"}


# -------------------------------------------------------------------------------------------------------------- auto
def _tailnet_peers() -> list[str]:
    """Online machines of the same user, Linux or macOS, as short names in a stable order."""
    exe = shutil.which("tailscale") or (TAILSCALE_APP if os.path.exists(TAILSCALE_APP) else None)
    if not exe:
        raise OffloadError("auto: the tailscale command is not installed")
    try:
        p = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OffloadError(f"auto: tailscale did not answer: {_clean(str(e))}") from e
    try:
        st = json.loads(p.stdout)
        state, me = st.get("BackendState"), st["Self"]["UserID"]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise OffloadError("auto: tailscale is not running or not logged in") from e
    if p.returncode != 0 or state != "Running":
        raise OffloadError(f"auto: tailscale is not logged in and running (state {_clean(str(state), 30)})")
    names = set()
    for peer in (st.get("Peer") or {}).values():
        if not (peer.get("Online") and not peer.get("ShareeNode") and peer.get("UserID") == me):
            continue
        if str(peer.get("OS", "")).lower() not in ("linux", "macos"):
            continue
        name = str(peer.get("DNSName", "")).split(".")[0] or next((a for a in peer.get("TailscaleIPs") or [] if "." in a), "")
        if _HOST.fullmatch(name):
            names.add(name)
    if not names:
        raise OffloadError("auto: no other online Linux or macOS machine of yours on the tailnet")
    return sorted(names)


def _pick_gpu_peer() -> tuple[str, dict]:
    names = _tailnet_peers()

    def ask(name):
        try:
            return _probe(name, connect=5)
        except OffloadError:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(names))) as ex:
        found = list(ex.map(ask, names))
    for name, info in zip(names, found, strict=True):
        if info and info["tools"] and info["compiler"] and info["gpu"]:
            return name, info
    raise OffloadError(f"auto: none of {len(names)} tailnet machines ({', '.join(names)[:100]}) has a GPU and a C++ compiler")


def connect(spec: str) -> Peer:
    """spec is a host (name, 100.x address, user@host, ssh alias) or "auto". One ssh call checks that the peer answers."""
    if spec == "auto":
        name, info = _pick_gpu_peer()
    else:
        name = check_host(spec)
        info = _probe(name)
        if not info["tools"]:
            raise OffloadError(f"{name} has no tar or gzip")
    return Peer(name, info["gpu"])


# ----------------------------------------------------------------------------------------------------------- the batch
def _plain(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    ti.mode = 0o644
    return ti


def _circuit_hash() -> str:
    try:
        with open(CIRCUIT) as f:
            m = re.search(r'#define TMK_CIRCUIT_HASH "([0-9a-f]+)"', f.read())
    except OSError:
        m = None
    if not m:
        raise OffloadError("this build has no compiled circuit (build-out/tmk_circuit.h): run ./build.sh")
    return m.group(1)


def _engine_files() -> list[tuple[str, str]]:
    """(name in the tar, path) of everything the peer compiles the engine from."""
    eng = os.path.join(ROOT, "engine")
    files = [(f"engine/{n}", os.path.join(eng, n)) for n in sorted(os.listdir(eng)) if n.endswith((".cpp", ".h", ".cu", ".sh"))]
    return files + [("hull/hull2d_cht.h", HULL), ("out/tmk_circuit.h", CIRCUIT)]


def _digest(paths) -> str:
    h = hashlib.sha256()
    for name, path in paths:
        with open(path, "rb") as f:
            data = f.read()
        h.update(f"{name} {len(data)}\n".encode() + data)
    return h.hexdigest()[:16]


_model_hashes: dict = {}   # (path, size, mtime) -> sha256: 180 MB is hashed once per process, not once per batch


def _model_hash(path: str) -> str:
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns)
    if key not in _model_hashes:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 22), b""):
                h.update(chunk)
        _model_hashes[key] = h.hexdigest()[:16]
    return _model_hashes[key]


def _batch_tar(jobs: list[str], extra=()):
    """The call's stdin as a file (no pipe to feed from a thread): io/NNNNNN.tok, io/args, and for an upload
    the sources and model."""
    f = tempfile.TemporaryFile()  # noqa: SIM115  (returned open: the caller sends it, then closes it)
    with tarfile.open(fileobj=f, mode="w:gz", compresslevel=1) as tf:
        def put(name, data):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(_plain(ti), io.BytesIO(data))
        for i, tok in enumerate(jobs):
            put(f"io/{i:06d}.tok", tok.encode("ascii"))
        put("io/args", "\n".join(f"{i:06d}.tok {i:06d}.trace" for i in range(len(jobs))).encode())
        for name, path in extra:
            tf.add(path, arcname=name, filter=_plain)
    f.seek(0)
    return f


def _unpack(payload: bytes, n: int) -> dict:
    """The reply's members by name: exactly engine.out and one trace per session, read in memory with a bounded size."""
    d = zlib.decompressobj(31)
    raw = d.decompress(payload, MAX_UNPACKED + 1)
    if len(raw) > MAX_UNPACKED or not d.eof:
        raise ValueError("the archive is too big or cut short")
    want = {"engine.out"} | {f"{i:06d}.trace" for i in range(n)}
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
        for m in tf:
            if not m.isreg() or m.name not in want or m.name in files:
                raise ValueError("the archive holds a member that was not asked for")
            files[m.name] = tf.extractfile(m).read()
    if set(files) != want:
        raise ValueError("the archive lacks a member")
    return files


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0


def _parse_engine_out(text: str, prompts: list[int], circuit: str):
    """(job lines by index, the model line, the wall line); anything else than this batch's output is an error."""
    keys = ("job", "prompt_tokens", "generated_tokens", "seconds", "tok_per_s", "halted", "aborted")
    jobs, model, wall = {}, None, None
    for line in text.splitlines():
        d = json.loads(line)
        if not isinstance(d, dict):
            raise ValueError("a line is not an object")  # noqa: TRY004  (the caller turns a ValueError into OffloadError)
        if "job" in d:
            ok = (isinstance(d["job"], int) and 0 <= d["job"] < len(prompts) and d["job"] not in jobs
                  and d.get("prompt_tokens") == prompts[d["job"]]
                  and isinstance(d.get("generated_tokens"), int) and d["generated_tokens"] >= 0
                  and _num(d.get("seconds")) and _num(d.get("tok_per_s"))
                  and isinstance(d.get("halted"), bool) and (d.get("aborted") is None or isinstance(d["aborted"], str)))
            if not ok:
                raise ValueError("a job line does not match the batch")
            jobs[d["job"]] = {k: d[k] for k in keys}
        elif "model" in d and model is None and isinstance(d["model"], dict) and d["model"].get("device") in ("cpu", "cuda"):
            model = {k: v for k, v in d["model"].items() if k in ("device", "circuit") or isinstance(v, (bool, int, float))}
        elif "wall_seconds" in d and wall is None and d.get("jobs") == len(prompts) and all(_num(d.get(k)) for k in ("wall_seconds", "workers")):
            wall = {k: d[k] for k in ("wall_seconds", "jobs", "workers", "threads_per_job", "cpu_reruns") if _num(d.get(k))}
        else:
            raise ValueError("an unexpected line")
    if model is None or wall is None or len(jobs) != len(prompts):
        raise ValueError("the engine's output is incomplete")
    if model.get("circuit") != circuit:
        raise OffloadError(f"the peer's engine runs circuit {_clean(str(model.get('circuit')), 30)}, not {circuit}")
    return jobs, model, wall


@dataclass(frozen=True)
class Peer:
    name: str
    gpu: bool = False   # what the probe at connect() saw; the engine decides itself with --device

    def run_engine(self, scripts, *, model=KERNEL_BIN, tokens=False, max_gen=None, timeout=None, device="auto", fastpath=True):
        """Same shape as tmk.runner.run_engine: (results, info). tokens=False asks the engine for --outputs-only: results then
        have no "tokens" key and little data comes back. Any failure raises OffloadError."""
        # runner may import this module: not at the top
        from .runner import decode_stdout
        t0 = time.time()
        scripts = list(scripts)
        if (device not in DEVICES or not (max_gen is None or (isinstance(max_gen, int) and max_gen >= 0))
                or not (timeout is None or timeout > 0)):
            raise OffloadError("bad arguments (device cpu, cuda or auto; max_gen and timeout positive)")
        if not scripts:
            return [], {"jobs_meta": {}, "host": self.name, "host_wall_seconds": 0.0}
        if len(scripts) > MAX_SESSIONS:
            raise OffloadError(f"{len(scripts)} sessions in one batch: at most {MAX_SESSIONS} go to a peer")
        circuit = _circuit_hash() if fastpath else "none"   # the dense oracle runs without the circuit, here and there
        jobs = [" ".join(input_tokens(s)) for s in scripts]
        prompts = [j.count(" ") + 1 for j in jobs]
        try:
            eh, mh = _digest(_engine_files()), _model_hash(model)
        except OSError as e:
            raise OffloadError(f"cannot read what the peer needs: {_clean(str(e))}") from e
        limit = math.ceil(timeout) if timeout else DEFAULT_CAP
        command = _command(_RUN, eh, mh, device, "-" if max_gen is None else str(max_gen), str(limit),
                           "0" if tokens else "1", "1" if fastpath else "0")
        extra = {"engine": _engine_files(), "model": [("model.bin", model)]}
        wanted: list = []
        for attempt in range(2):
            with _batch_tar(jobs, [f for part in wanted for f in extra[part]]) as stdin:
                if wanted and (_digest(_engine_files()), _model_hash(model)) != (eh, mh):   # the peer would keep it under the wrong name
                    raise OffloadError("the build changed while it was being sent: try again")
                rc, out, err = _ssh(self.name, command, stdin, limit + SLACK + (BUILD_ALLOWANCE if wanted else 0))
            r = _after(out, MARK)
            if rc != 0:
                raise OffloadError(f"{self.name}: {err or f'ssh exited with {rc}'}")
            if r is None:
                raise OffloadError(f"{self.name}: no reply from the remote script ({err or 'a login script may eat it'})")
            status, payload = r
            if status == "OK":
                break
            parts = status.split()[1:] if status.startswith("NEED ") else []
            if attempt or not parts or not set(parts) <= set(extra):
                raise OffloadError(f"{self.name}: unexpected answer {_clean(status, 40)!r}")
            wanted = parts
        try:
            files = _unpack(payload, len(jobs))
            meta, model, wall = _parse_engine_out(files["engine.out"].decode("ascii"), prompts, circuit)
            results = []
            for i in range(len(jobs)):
                toks = files[f"{i:06d}.trace"].decode("ascii").split()
                if not tokens and not all(t.startswith("out(") for t in toks):
                    raise ValueError("a trace holds more than outputs")
                results.append({**({"tokens": toks} if tokens else {}), "stdout": decode_stdout(toks), **meta[i]})
        except OffloadError:
            raise
        except (ValueError, OverflowError, KeyError, EOFError, zlib.error, tarfile.TarError) as e:
            raise OffloadError(f"the reply from {self.name} is damaged: {_clean(str(e), 80)}") from e
        info = {**wall, "model": model, "jobs_meta": meta, "host": self.name, "host_wall_seconds": time.time() - t0}
        return results, info


@dataclass(frozen=True)
class LazyPeer:
    """A peer that is offered but maybe never used ($TMK_OFFLOAD): the first contact is the first batch sent to it."""
    name: str

    def run_engine(self, scripts, **kw):
        return connect(self.name).run_engine(scripts, **kw)
