#!/usr/bin/env python3
"""Run shell commands inside the baked transformer weights.

  uv run python run.py "uname; mkdir /tmp/x; echo hi > /tmp/x/a; cat /tmp/x/a | wc"
  uv run python run.py --file examples/parallel.sh --parallel --jobs 8 --verify
  uv run python run.py --demo --threads 4
  uv run python run.py --interactive                       # live persistent shell
  uv run python run.py --interactive --evolve              # + self-growing/optimizing (mock proposer)
  uv run python run.py --interactive --evolve --proposer cmd --proposer-cmd "claude -p" --evolve-workers 2
  uv run python run.py --interactive --evolve --proposer openai --proposer-url http://127.0.0.1:8080 --proposer-model qwen
  uv run python run.py --ssh                               # SSH console on 127.0.0.1:2222 (ssh -p 2222 127.0.0.1)
  uv run python run.py --tui                               # the cockpit in the terminal; --ui serves it in a browser (both: together)
  uv run python run.py --tui --sleep 10                    # + learn from what you did when you have been away 10 minutes (a local brain; a remote one only within :budget)
  uv run python run.py --hardware                          # what this machine has and what will run where
  uv run python run.py --cpu --interactive                 # never touch the GPU (--cuda: batches on the GPU; --no-fastpath: dense oracle)
"""
import argparse
import json
import os
import sys

from tmk.evolve import PROPOSERS
from tmk.runner import run_script, verify
from tmk.scripts import DEMO


def _sigterm(handler):
    """Set what SIGTERM does, on the main thread only (the signal module refuses elsewhere) and where there is a SIGTERM."""
    import signal
    import threading
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handler)


def sigterm_as_ctrl_c():
    """SIGTERM (a service stop, a plain `kill`) ends the session as Ctrl+C does: the frontends' `finally` closes the cockpit, so the journal is folded and nothing is
    replayed at the next start. Once only: `closing` ignores a second one."""
    def stop(signum, frame):
        closing()
        raise KeyboardInterrupt
    _sigterm(stop)


def closing():
    """The session is closing, whatever ended it (Ctrl+C too): a SIGTERM now is ignored, so it cannot interrupt the fold of the journal."""
    import signal
    _sigterm(signal.SIG_IGN)


def interactive(a):
    """Live persistent shell. Reads lines from a TTY or a pipe; meta commands:
    :stats  :ledger  :optimize NAME  :wait (block until background workers are idle)  :sync (write user-fs.tmk)  :quit"""
    from tmk.console import Console
    from tmk.policy import Denied
    from tmk.userfs import PendingLines, StateLocked

    tty = sys.stdin.isatty()
    sigterm_as_ctrl_c()
    try:
        con = Console(a)
    except (StateLocked, PendingLines, Denied) as e:
        sys.exit(f"tmk-os: {e}")
    except KeyboardInterrupt:
        sys.exit("tmk-os: interrupted")
    try:
        repl(a, con, tty)
    except KeyboardInterrupt:   # at the prompt the engine is idle and is saved; in a line it is only killed
        print("[interrupted]", file=sys.stderr)
    except BaseException:
        closing()
        con.kill()
        raise
    closing()
    fin = con.close()
    print(f"[session closed: {fin['generated']} tokens generated in total]" if "generated" in fin else
          "[session closed: the interrupted line was dropped]", file=sys.stderr)


def repl(a, con, tty):
    import time

    from tmk.shell import clean, sanitize, strip_echo

    boot = con.boot
    print(f"[tmk live shell: booted in {boot['wall_seconds']:.2f}s, {boot['segment_generated']} tokens; state persists across commands]", file=sys.stderr)
    while True:
        if tty:
            sys.stderr.write("tmk$ ")
            sys.stderr.flush()
        line = sys.stdin.readline()
        if not line:
            break
        line = sanitize(line.rstrip("\n"))  # no NUL / 0x04 / 0x05 / CR reaches the kernel
        if line.strip() in (":quit", ":q", "exit", "logout"):
            break
        if line.startswith(":"):
            cmd = line[1:].split()
            if a.evolve and cmd[:1] == ["optimize"] and len(cmd) > 1:
                print(json.dumps(con.sh.optimize(cmd[1])), file=sys.stderr)
            elif a.evolve and cmd[:1] == ["ledger"]:
                print(json.dumps(con.sh.ledger.snapshot(), indent=1), file=sys.stderr)
            elif cmd[:1] == ["sync"]:
                print(json.dumps(con.sync()), file=sys.stderr)
            elif a.evolve and cmd[:1] == ["wait"] and con.sh.pool:
                con.sh.pool.wait_idle()
                for n in con.sh.poll():
                    print(json.dumps({k: (v if k != "rerun" else v["stdout"]) for k, v in n.items()}), file=sys.stderr)
            else:
                st = con.live_shell.steps[-1] if con.live_shell.steps else {}
                print(json.dumps({k: v for k, v in st.items() if k != "stdout"}), file=sys.stderr)
            continue
        t0 = time.time()
        st = con.run(line)
        if st.get("aborted"):
            print(f"[watchdog: command aborted ({st['aborted']}); state rolled back]", file=sys.stderr)
            continue
        for n in st.get("notes", []):
            if "evolve" in n:
                e = n["evolve"]
                print(f"[evolve {e['action']} {e['tool_name']}: {'PROMOTED' if e['pass'] else 'rejected: ' + e.get('reason', '')}]", file=sys.stderr)
            if "hot_swap" in n:
                print(f"[hot-swap -> generation {n['hot_swap']['generation']}, replayed {n['hot_swap']['replayed_lines']} lines in {n['hot_swap']['seconds']}s]", file=sys.stderr)
            if "rerun" in n:
                sys.stdout.write(clean(n["rerun"]["stdout"]) if not tty else strip_echo(n["rerun"]["stdout"]).replace("\x7f", ""))
        sys.stdout.write(strip_echo(st["stdout"]).replace("\x7f", "") if tty else clean(st["stdout"]))    # DEL: a file byte, not for a terminal
        sys.stdout.flush()
        if a.verbose or tty:
            print(f"[{st['generated_tokens']} tokens, {st['engine_seconds']:.2f}s engine, {time.time() - t0:.2f}s wall{', re-run on grown weights' if st.get('rerun') else ''}]", file=sys.stderr)


def cockpit_args(ap):
    """The cockpit options (Milestone 3). Its state is the --state-dir of --interactive, which it always uses."""
    ap.add_argument("--tui", action="store_true", help="the cockpit in the terminal (Textual)")
    ap.add_argument("--ui", action="store_true", help="the cockpit as a local web app (loopback only; its URL carries a token)")
    ap.add_argument("--window", action="store_true", help="open --ui in a Chromium app window, falling back to a browser tab")
    ap.add_argument("--ui-port", type=int, default=8765, help="--ui port (0 = pick a free one)")
    ap.add_argument("--brains", default=None, help="brain registry (TOML; default <state-dir>/brains.toml, else the claude CLI if installed)")
    ap.add_argument("--net", action="store_true", help="start with the network on: the cockpit's curl, and a brain's fetch of the hosts you allow (off by default; :net, :net-allow and :net-deny change it while you work)")
    ap.add_argument("--net-allow", action="append", default=[], metavar="HOST", help="host a brain may fetch, even if it resolves to this machine's own network (repeatable; needs --net; :net-allow HOST --save keeps one without a flag)")
    ap.add_argument("--sleep", type=int, default=None, metavar="MINUTES",
                    help="when you have been away this long, learn from what you did (reflexes and facts); a pass asks a local brain, and a remote one only within :budget, so it is off without this")
    ap.add_argument("--one-shot", action="store_true", help="a fresh brain call per question, no conversation (default: one conversation per brain until :clear)")


def cockpit_main(a):
    """--tui and/or --ui on one cockpit. Always closes it, so the session is saved."""
    from tmk.brains import BrainError
    from tmk.cockpit import open_cockpit
    from tmk.userfs import StateLocked

    sigterm_as_ctrl_c()
    try:
        cockpit = open_cockpit(a)
    except (BrainError, StateLocked) as e:
        sys.exit(f"tmk-os: {e}")
    except KeyboardInterrupt:   # the runtime ends its engine when its open is interrupted
        sys.exit("tmk-os: interrupted")
    web = None
    try:
        if a.tui and a.ui:
            from tmk.webui import WebUI

            web = WebUI(cockpit, a.ui_port).start()
        if a.tui:
            from tmk.tui import run_tui

            notice = f"web UI: {web.url}" if web else ""
            if web and a.window:
                from tmk.window import open_window

                mode, reason = open_window(web.url, cockpit.runtime.state.path)
                notice = {
                    "app": "web UI opened in a Chromium app window",
                    "tab": f"web UI opened in a browser tab ({reason})",
                    "none": f"could not open web UI: {reason}",
                }[mode]
            def close():
                if web:
                    web.stop()
                cockpit.close()

            # the URL holds the token: it goes on the TUI's own screen (the terminal is taken over), not into a cockpit event
            run_tui(cockpit, notice=notice, close=close, web=web)
        else:
            from tmk.webui import serve

            serve(cockpit, port=a.ui_port, window=a.window)
    finally:
        closing()
        if not a.tui:
            print("saving...", file=sys.stderr, flush=True)     # closing writes the files and can take seconds
        if web:
            web.stop()
        cockpit.close()


def layer_args(ap):
    """What the layers are and the profile that limits a brain (tmk/introspect.py, tmk/policy.py); both work on --state-dir."""
    ap.add_argument("--layers", action="store_true", help="list the layers of the state dir (what each one is and offers), then exit")
    ap.add_argument("--explain", default=None, metavar="NAME", help="what one layer offers (user-fs, policy, packs/x ...), then exit")
    ap.add_argument("--policy", default=None, metavar="NAME|FILE",
                    help="mount a profile (dev, strict, offline) or a policy file into the state dir; it limits what a brain may do from the next start")


def layers_and_policy(a):
    """--policy, --layers and --explain on the state dir, no engine. Returns the mounted policy (None without --policy)."""
    from tmk import introspect
    from tmk import policy as P
    from tmk.kernel import KERNEL_TXT
    from tmk.layers import LayerError, compute_base_abi_hash
    from tmk.userfs import StateDir, default_state_dir

    state, pol = StateDir(a.state_dir or default_state_dir()), None
    if a.policy:
        try:
            pol = P.mount(state, a.policy, compute_base_abi_hash(KERNEL_TXT))
        except (P.PolicyError, LayerError) as e:
            sys.exit(f"tmk-os: --policy: {e}")
        print(f"policy {pol.name}: {pol.summary}")
    infos = introspect.layers(state)
    if a.layers:
        print(introspect.table(infos))
    if a.explain:
        text = introspect.explain(infos, a.explain)
        if text is None:
            sys.exit(f"tmk-os: no layer called {a.explain!r}: --layers lists them")
        print(text)
    return pol


def backend_args(ap):
    """Where the engines run (tmk/hardware.py reads them for every engine start: batch, live shell, evolution gates). Valid in every mode."""
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--cpu", action="store_true", help="run on the CPU only: CUDA is never opened, so no VRAM is reserved")
    g.add_argument("--cuda", action="store_true", help="batches on the GPU whatever their size (the CPU if it fails; a live shell is always on the CPU)")
    ap.add_argument("--no-fastpath", action="store_true", help="the dense attention oracle instead of the exact fast path (benchmarks)")
    ap.add_argument("--hardware", action="store_true", help="print this machine and what will run where, then exit")
    ap.add_argument("--offload", default=None, metavar="HOST|auto",
                    help="batch runs only (--parallel): send this batch to another machine over SSH (auto: your first tailnet machine with a GPU); "
                         "it runs here if that fails. With $TMK_OFFLOAD instead, only batches big enough for a GPU go there, and only when "
                         "this machine has none to use")


def connect_offload(flag, allowed=True):
    """The remote of a batch run, or None. --offload asks for it now: a HOST that cannot be reached ends the run in one line, `auto`
    that finds nothing carries on here. $TMK_OFFLOAD only offers one: no machine is contacted before a batch is sent to it."""
    from tmk.offload import LazyPeer, OffloadError, connect

    if not allowed:     # --policy forbids offload: not even $TMK_OFFLOAD is looked at
        return None
    if not flag:
        spec = os.environ.get("TMK_OFFLOAD")
        return LazyPeer(spec) if spec else None
    try:
        return connect(flag)
    except OffloadError as e:
        if flag != "auto":
            sys.exit(f"tmk-os: --offload {flag}: {e}")
        print(f"[offload {e}; running here]", file=sys.stderr)
        return None


def ran_on(info):
    """Where a batch really ran: "cpu", "cuda", "cuda on gx10", or "cpu (offload failed: ...)"."""
    where = info["model"]["device"] + (f" on {info['host']}" if "host" in info else "")
    return where + (f" (offload failed: {info['fallback']})" if "fallback" in info else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script", nargs="?", help="shell commands (';' or newline separated)")
    ap.add_argument("--file", help="read the script from a file")
    ap.add_argument("--demo", action="store_true", help="run the built-in demo session")
    ap.add_argument("--threads", type=int, default=1, help="threads per session (wide-FFN split)")
    ap.add_argument("--parallel", action="store_true", help="dispatch 'cmd &' jobs as parallel sessions")
    ap.add_argument("--jobs", type=int, default=8, help="worker threads for --parallel")
    ap.add_argument("--verify", action="store_true", help="bit-exact check vs reference interpreter + wasmtime")
    ap.add_argument("--stream", action="store_true", help="stream kernel stdout live (single session)")
    ap.add_argument("--json", action="store_true", help="print run stats as JSON")
    ap.add_argument("--interactive", "-i", action="store_true", help="live persistent shell (wait_input, no replay)")
    ap.add_argument("--verbose", action="store_true", help="per-command token/latency stats on stderr")
    ap.add_argument("--evolve", action="store_true", help="with --interactive: grow missing commands, optimize hot ones")
    ap.add_argument("--proposer", default="mock", choices=list(PROPOSERS), help="candidate source")
    ap.add_argument("--proposer-cmd", default=None, help="LLM command for --proposer cmd (default $TMK_PROPOSER_CMD or 'claude -p')")
    ap.add_argument("--proposer-url", default=os.environ.get("TMK_PROPOSER_URL"),
                    help="--proposer openai: base URL of an OpenAI-compatible server ($TMK_PROPOSER_URL)")
    ap.add_argument("--proposer-model", default=os.environ.get("TMK_PROPOSER_MODEL"), help="--proposer openai: model ($TMK_PROPOSER_MODEL)")
    ap.add_argument("--proposer-api-key-env", default=None,
                    help="--proposer openai: NAME of the env var holding the API key (e.g. XAI_API_KEY); omit for local servers")
    ap.add_argument("--proposer-dir", default=os.environ.get("TMK_PROPOSER_DIR"), help="--proposer queue: queue dir ($TMK_PROPOSER_DIR)")
    ap.add_argument("--proposer-webhook", default=None, help="--proposer queue: URL to POST a notification per request")
    ap.add_argument("--proposer-timeout", type=float, default=None,
                    help="seconds to wait for a proposal (default cmd 300, openai 120, queue 600)")
    ap.add_argument("--evolve-workers", type=int, default=0, help="background evolution workers (0 = foreground)")
    ap.add_argument("--evolve-log", default="build-out/evolution.jsonl")
    ap.add_argument("--hot-threshold", type=int, default=3, help="uses before a command counts as hot")
    ap.add_argument("--min-gain", type=float, default=0.05, help="required token reduction for optimize")
    ap.add_argument("--session", nargs="?", const=".tmk_session", default=None,
                    help="persist ramfs/cwd/history/ledger across restarts + weight upgrades (default dir .tmk_session)")
    ap.add_argument("--state-dir", nargs="?", const="", default=os.environ.get("TMK_STATE_DIR"),
                    help="Milestone 2 user state dir (user-fs.tmk overlay + user-code.tmk + rollback slots), outside the repo; "
                         "bare flag = $XDG_DATA_HOME/tmk-os/default (~/.local/share/...); also $TMK_STATE_DIR")
    ap.add_argument("--cooldown", type=float, default=60.0, help="seconds before a command is retried after an attempt")
    ap.add_argument("--oracle", choices=("self", "reference"), default="self",
                    help="evolution/splice gate: self = zero-oracle self-validation in the engine (default); "
                         "reference = bit-exact vs the reference interpreter + wasmtime")
    ap.add_argument("--self-validate", dest="oracle", action="store_const", const="self",
                    help="same as --oracle self (the default)")
    ap.add_argument("--turn-max-tokens", type=int, default=0,
                    help="C++ watchdog: abort a live command after N generated tokens and roll its state back (0 = off)")
    ap.add_argument("--turn-timeout-ms", type=int, default=0,
                    help="C++ watchdog: abort a live command after N ms wall time and roll its state back (0 = off)")
    ap.add_argument("--ssh", action="store_true", help="serve the live shell over SSH (see --ssh-*)")
    ap.add_argument("--ssh-host", default="127.0.0.1", help="bind address (127.0.0.1, a Tailscale 100.x IP, 0.0.0.0, ...)")
    ap.add_argument("--ssh-port", type=int, default=2222, help="port (0 = pick a free one)")
    ap.add_argument("--ssh-authorized-keys", default=None, help="authorized_keys file (required off loopback)")
    ap.add_argument("--ssh-allow-no-auth", action="store_true", help="allow a non-loopback bind without authentication (unsafe)")
    ap.add_argument("--ssh-max-sessions", type=int, default=16, help="max concurrent SSH sessions (excess are refused)")
    ap.add_argument("--ssh-host-key", default=os.path.join(".tmk_ssh", "host_key"), help="Ed25519 host key (generated if missing)")
    cockpit_args(ap)
    layer_args(ap)
    backend_args(ap)
    a = ap.parse_args()
    from tmk.hardware import EngineError, probe, set_backend

    set_backend("cpu" if a.cpu else "cuda" if a.cuda else "auto", fastpath=not a.no_fastpath)
    if a.hardware:
        from tmk.scheduler import Scheduler

        try:
            hw = probe(gpu=not a.cpu)
            print(hw.describe(), Scheduler(hw=hw).explain(), sep="\n\n")
        except EngineError as e:
            sys.exit(f"tmk-os: {e}")
        return
    if a.net_allow and not a.net:
        ap.error("--net-allow needs --net")
    if a.sleep is not None and a.sleep < 1:
        ap.error("--sleep MINUTES must be at least 1")
    if a.sleep and not (a.tui or a.ui):
        ap.error("--sleep belongs to the cockpit: add --tui or --ui")
    if a.one_shot and not (a.tui or a.ui):
        ap.error("--one-shot belongs to the cockpit: add --tui or --ui")
    if a.window and not a.ui:
        ap.error("--window requires --ui")
    if not 0 <= a.ui_port <= 65535:
        ap.error("--ui-port must be between 0 and 65535")
    if not (0.0 < a.min_gain < 1.0):
        ap.error("--min-gain must be strictly between 0 and 1")
    if a.proposer_timeout is not None and a.proposer_timeout <= 0:
        ap.error("--proposer-timeout must be > 0")
    if a.evolve and a.proposer == "openai" and not (a.proposer_url and a.proposer_model):
        ap.error("--proposer openai needs --proposer-url and --proposer-model (or $TMK_PROPOSER_URL / $TMK_PROPOSER_MODEL)")
    if a.turn_max_tokens < 0 or a.turn_timeout_ms < 0:
        ap.error("--turn-max-tokens / --turn-timeout-ms must be >= 0")
    if a.ssh_max_sessions < 1:
        ap.error("--ssh-max-sessions must be >= 1")
    if a.evolve and a.proposer == "openai" and a.proposer_url:
        from tmk.evolve import ProposerError, check_http_url

        try:
            check_http_url(a.proposer_url, "--proposer-url")
        except ProposerError as e:
            ap.error(str(e))
    if a.evolve and a.proposer == "queue" and not a.proposer_dir:
        ap.error("--proposer queue needs --proposer-dir (or $TMK_PROPOSER_DIR)")
    if a.evolve and a.proposer == "queue" and a.proposer_webhook:
        from tmk.evolve import ProposerError, check_http_url

        try:
            check_http_url(a.proposer_webhook, "--proposer-webhook")
        except ProposerError as e:
            ap.error(str(e))
    if a.state_dir == "":
        from tmk.userfs import default_state_dir

        a.state_dir = default_state_dir()
    if a.state_dir and a.session:
        ap.error("--state-dir and --session are mutually exclusive")
    if a.policy and (a.interactive or a.ssh) and not a.state_dir:
        ap.error("--policy limits a console only through its state dir: add --state-dir (bare for the default one), or the policy is mounted and never read")
    if a.offload and (a.tui or a.ui or a.ssh or a.interactive or not a.parallel):
        ap.error("--offload applies to batch runs only (--parallel with a script, --file or --demo)")
    pol = layers_and_policy(a) if a.policy or a.layers or a.explain else None
    if pol is not None and a.offload and not pol.offload:
        ap.error(f"--offload: the policy {pol.name} forbids offload")
    if (a.policy or a.layers or a.explain) and not (a.tui or a.ui or a.ssh or a.interactive or a.script or a.file or a.demo):
        return
    if a.tui or a.ui:
        return cockpit_main(a)
    if a.ssh:
        from tmk.ssh_server import main_ssh

        sys.exit(main_ssh(a))
    if a.interactive:
        return interactive(a)
    if a.file and not a.demo:
        with open(a.file) as f:
            script = f.read()
    else:
        script = DEMO if a.demo else a.script
    if not script:
        ap.error("give a script, --file or --demo")
    remote = connect_offload(a.offload, pol is None or pol.offload) if a.parallel else None
    try:
        out, res, info, plan = run_script(script, threads=a.threads, jobs=a.jobs, parallel=a.parallel, stream=a.stream and not a.parallel,
                                          tokens=a.verify, remote=remote, send=bool(a.offload and remote))
    except EngineError as e:
        sys.exit(f"tmk-os: {e}")
    if not (a.stream and not a.parallel):
        sys.stdout.write(out)
    gen = sum(r["generated_tokens"] for r in res)
    stats = {
        "sessions": len(res), "prompt_tokens": sum(r["prompt_tokens"] for r in res),
        "generated_tokens": gen, "engine_wall_seconds": info["wall_seconds"],
        "aggregate_tok_per_s": round(gen / max(info["wall_seconds"], 1e-4), 1), "threads_per_session": a.threads,
        "workers": info["workers"], "ran_on": ran_on(info),
    }
    if a.verify:
        scripts = plan.sessions if plan else [script]
        rep = verify(scripts, res)
        stats["verify"] = rep
        stats["all_bit_exact"] = all(r["trace_bit_exact"] and r["stdout_matches_reference"] and r["stdout_matches_wasmtime"] for r in rep)
    print(("\n" + json.dumps(stats, indent=2)) if a.json or a.verify else
          f"\n[{stats['sessions']} session(s), {gen} tokens generated in {stats['engine_wall_seconds']:.2f}s, {stats['aggregate_tok_per_s']:.0f} tok/s, {stats['ran_on']}]", file=sys.stderr)
    if a.verify and not stats["all_bit_exact"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
