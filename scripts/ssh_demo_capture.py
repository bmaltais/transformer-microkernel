#!/usr/bin/env python3
"""Capture a REAL live loopback SSH session against run.py --ssh (for docs/screenshots).

Writes a JSON transcript: [{"t": seconds_since_connect, "dir": "in"|"out", "data": str}, ...]
  uv run python scripts/ssh_demo_capture.py /tmp/tmk-ssh-demo.json
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import asyncssh

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CMDS = ["uname", "mkdir /demo", 'echo "baked into transformer weights" > /demo/hi.txt', "cat /demo/hi.txt | wc", "ls /demo", "exit"]


async def capture(port, out):
    ev = []
    t0 = time.time()

    async def until(proc, end, timeout=120):
        buf = ""
        while not buf.endswith(end):
            chunk = await asyncio.wait_for(proc.stdout.read(4096), timeout)
            if not chunk:
                break
            buf += chunk
            ev.append({"t": round(time.time() - t0, 3), "dir": "out", "data": chunk})
        return buf

    async with asyncssh.connect("127.0.0.1", port, known_hosts=None, username="astro") as conn:
        proc = await conn.create_process(term_type="xterm-256color", term_size=(86, 24), encoding="utf-8")
        await until(proc, "tmk$ ")
        for c in CMDS:
            for ch in c:
                proc.stdin.write(ch)
                ev.append({"t": round(time.time() - t0, 3), "dir": "in", "data": ch})
                await until(proc, ch)
            proc.stdin.write("\r")
            ev.append({"t": round(time.time() - t0, 3), "dir": "in", "data": "\r"})
            if c == "exit":
                rest = await asyncio.wait_for(proc.stdout.read(), 30)
                ev.append({"t": round(time.time() - t0, 3), "dir": "out", "data": rest})
                break
            await until(proc, "tmk$ ")
    await asyncio.to_thread(Path(out).write_text, json.dumps(ev, indent=0))


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/tmk-ssh-demo.json"
    tmp = tempfile.mkdtemp(prefix="tmk_demo_")
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "run.py"), "--ssh", "--ssh-port", "0",
                          "--ssh-host-key", os.path.join(tmp, "host_key")], cwd=ROOT, stderr=subprocess.PIPE, text=True)
    port = None
    for ln in p.stderr:
        sys.stderr.write(ln)
        m = re.search(r"listening on 127\.0\.0\.1:(\d+)", ln)
        if m:
            port = int(m.group(1))
            break
    try:
        asyncio.run(capture(port, out))
    finally:
        p.terminate()
        p.wait(60)
        shutil.rmtree(tmp, ignore_errors=True)
    print(out)


if __name__ == "__main__":
    main()
