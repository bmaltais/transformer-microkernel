# transformer-microkernel

A tiny Unix-like microkernel (**tmk-os**) compiled straight into the weights of an
analytical transformer. No training: the weights are computed. The kernel binary is
baked into the FFN weights (First Futamura Projection), so the prompt holds only your
shell commands. Every output byte comes from argmax over transformer logits, and the
full token trace matches a reference WASM execution **bit for bit**.

Built on Percepta's [transformer-vm](https://github.com/Percepta-Core/transformer-vm)
(Apache-2.0, vendored in `vendor/transformer-vm`). Inspired by Rick Blalock's
[weightbox](https://www.rickblalock.dev/scratch-notes/a-computer-inside-transformer-weights/).
See [NOTICE](NOTICE).

```
$ uv run python run.py "uname; mkdir /tmp/lab; echo hello from weights > /tmp/lab/hi; cat /tmp/lab/hi | wc"
$ uname
tmk-os 0.1 wasm32-transformer
$ mkdir /tmp/lab
$ echo hello from weights > /tmp/lab/hi
$ cat /tmp/lab/hi | wc
1 3 19
```

## What the kernel has

`kernel/microkernel.c` is freestanding C (no libc), about 5.7k lowered WASM instructions:

- **ramfs**: inode table with directories and files, path resolution (`/`, `.`, `..`, relative to cwd)
- **syscall layer** with switch dispatch: `read write open close mkdir unlink stat readdir pipe chdir getpid uname`
- **processes**: process table, per-process fd tables, each pipeline stage spawned as its own PID (`ps`)
- **shell**: `help uname ls mkdir cd pwd echo cat wc rm grep head tr touch stat ps wait`,
  `;` and newline separators, `|` pipelines (up to 4 stages), `>` `>>` `<` redirection, `"quoted args"`, `#` comments, `cmd &` jobs

The kernel avoids function pointers, jump tables and (mostly) MUL/DIV/bit ops so that
lowering stays cheap and exact. Pipeline stages run one after another; a pipe buffers the
whole stream (1 KiB). Files hold up to 512 bytes, 32 inodes in total.

## How it works

1. `clang --target=wasm32 -nostdlib -Oz -fno-jump-tables` compiles the kernel; transformer-vm
   lowers hard ops and turns it into a 35-opcode program.
2. `tmk/bake.py` bakes the program into the weights. Upstream schedules every graph node
   with a MILP, which can't handle thousands of instructions. We solve the MILP once on an
   8-instruction **template** and expand the schedule by graph creation order, putting all
   2·(N−1) per-instruction step neurons in the same FFN layer. It takes about 9 s.
3. `engine/tmk_engine.cpp` runs inference: O(log n) convex-hull hard attention (upstream
   `hull2d_cht.h`), every matrix stored sparse, dead neurons dropped.
4. `run.py` turns the script into prompt tokens (`start` + bytes + NUL), runs the engine and
   decodes the `out(..)` tokens. `--verify` compares the **whole token trace** with upstream's reference
   interpreter and compares stdout with **wasmtime** running the original `.wasm`.

**Upstream fix (precision bug):** in the specialized model, the "immediate" lookup sums
`diff·ReLU(cursor−i)` terms in float64. With 5.7k instructions, a huge jump such as a
`0xFFFFFFA6` branch offset made those terms about 1e13, and rounding corrupted local indices,
causing stale local reads (the first divergence was at token 10,887). Upstream's own dense
engine reproduced the same failure. Since only local/load/store/input_base read the
immediate, we now repeat the previous value for every other opcode. See NOTICE.

## Quick start

Prerequisites: Linux, `clang`, `lld`, `g++`, and [uv](https://docs.astral.sh/uv/) (CPU PyTorch is pulled automatically).

```bash
sudo apt-get install -y clang lld g++
./build.sh                       # kernel -> wasm -> baked weights (88.6 MB, gitignored) + C++ engine
uv run pytest                    # bit-exact suite (reference interpreter + wasmtime + transformer)
uv run python run.py --demo --verify
uv run python run.py --file examples/parallel.sh --parallel --jobs 8 --verify
uv run python scripts/bench.py   # writes bench_results.json
```

`run.py` options: `--threads N` (threads per session), `--parallel --jobs N` (fork-style job
dispatch), `--stream` (print kernel output live), `--verify`, `--json`.

## Parallel shell scripts (`cmd &` … `wait`)

With `--parallel`, each `cmd &` line runs as its own kernel session on its own worker
thread. All sessions share the same read-only baked weights in memory. A job session replays
the parent's foreground history up to its launch point, which gives the job a snapshot of the
whole machine, ramfs included, like `fork()`. Its changes never reach the parent or its
siblings, so in the test suite a job's `echo job-local > /tmp/p/g` is invisible to the parent's
later `ls`. Foreground lines, including everything after `wait`, run in the parent session.
Output comes back in script order. The kernel prints a 0x1e record separator after each line,
which is how the host splits records exactly. Without `--parallel`, the kernel runs `&` lines in
the foreground, one after another, in a single session. Every session's trace is checked
bit-exact.

## Live persistent shell (`--interactive`)

`uv run python run.py --interactive` boots **one** kernel session and keeps it alive: ramfs, cwd,
processes and the transformer's KV/hull state persist between the lines you type. Nothing is
replayed: each command costs only its own tokens.

**wait_input / yield.** When the prompt is empty the kernel runs a read loop. Each `getc_in()` emits
the marker byte `0x05` and then executes `*INBOX = *INPORT` (an `i32.store8`). The engine
(`--program microkernel.txt`) tracks the WASM cursor from the generated tokens (commit/out/call/return
tokens advance it, branch tokens carry the signed offset). When the first `i32.store8` after an
`out(05)` is about to emit its value byte, the engine replaces that token with the next host input
byte. A memory write in transformer-vm is attention over the store's value token, keyed by the
store address, so the injected byte becomes kernel memory directly inside the live KV/hull state.
With no byte pending, the engine writes `0x05` + a JSON stats line and blocks on stdin. EOF injects
`0` and the kernel halts. The reference interpreter applies the same rule (`input_stream=`), and in
wasmtime the `output_byte(5)` callback writes the byte to `INPORT`. All three stay bit-exact for
whole live sessions.

Meta commands: `:stats`, `:ledger`, `:optimize NAME`, `:wait`, `:quit`. Use `--verbose` for
per-command stats. Pipes work the same way as a TTY. Python API: `tmk.shell.LiveShell().run("ls")`.

## Self-growing and self-optimizing kernel (`--evolve`)

Builtins live in `kernel/builtins/<name>.c`, dispatched in the order of `builtins.txt`. The build
generates `tmk_builtins.inc` and `tmk_dispatch.inc`, so a new command is a new file plus one
manifest line.

- **grow**: on `X: command not found`, the proposer writes `X.c`. It is compiled and baked in a
  staging dir, reusing the template MILP schedule cached in `build-out/milp_template.pkl` (about
  1 s per bake). Then the gate runs. On the regression corpus (batch sessions plus a live
  wait_input session), the token trace must equal the reference interpreter's, stdout must equal
  wasmtime's, and stdout must equal the live kernel's. The new command's cases must also be
  bit-exact and match the proposer's expected output. Only then is the candidate promoted (atomic
  `os.replace` under a lock) and hot-swapped, and the line is re-run.
- **optimize**: a hot command (the usage ledger tracks times_used and avg_tokens) gets a tighter
  rewrite. It must pass the same gate, give output identical to live, and use at least
  `--min-gain` (5 %) fewer generated tokens on the benchmark.
- **background workers** (`--evolve-workers N`): missing commands come first, then the largest
  `times_used * avg_tokens`. Cooldowns follow each attempt, and a command is given up after repeated
  failures. Each candidate builds and gates in its own temp dir and processes, and promotion is
  serialized. A candidate built on an older generation loses the race (logged `stale`) and is
  retried on the new base. The shell never blocks on workers.
- **hot-swap**: KV/hull state encodes the old program's cursor and memory layout, so it can't move
  to new weights. The swap boots the new weights and injects the portable replay log once.
- **proposers**: `mock` (deterministic, offline, used by the tests), `broken` (sabotaged, shows
  rejection), `loop` (never halts, shows the gate timeout), `cmd` (pipes a prompt into
  `--proposer-cmd`, `$TMK_PROPOSER_CMD` or `claude -p`), `openai` and `queue` (see below).
- **log**: `build-out/evolution.jsonl` gets one line per attempt: timestamp, action, tool_name,
  instruction_count, nonzero_weights, token_delta, pass, reason, timings, worker and generation.

**Hardening (review round 1).**
- **Control bytes:** the kernel drops every input control byte except `\t`, and `LiveShell` /
  `run.py` strip NUL, 0x04, 0x05 and CR.
- **Wait signal:** the engine and the reference interpreter treat `out(05)` as a wait signal only
  at getc_in's `i32.const 5; output` PC, so user output of 0x05 can't inject input.
- **Missing commands:** the kernel prefixes them with NAK (0x15), and the host matches
  `\x15name: command not found\n` rather than doing a substring search.
- **Gate bounds:** each gate session is capped by `--max-gen` (3M tokens by default) and a wall
  timeout, and it must halt. Processes and `tmk_gate_*` directories are always reaped.
- **What the gate checks:** besides the regression corpus, every case gets a ramfs probe (`ls` of
  `/`, `/tmp` and `/home` plus `cat` of the case files, compared with the base kernel). There are
  also two boundary cases: empty input, and exactly 1024 bytes through the pipe with no final
  newline.
- **MILP cache:** keyed by a content hash (`milp_template-<hash>.pkl` in `$TMK_MILP_CACHE` or
  `build-out/`).
- **Evolution log fields:** `compile_s bake_s verify_s hotswap_s total_s instructions l2_neurons
  nonzero_weights sparsity_pct bench_tokens_before/after tok_per_s(_before)`.

See [ROADMAP.md](ROADMAP.md) for the phases. Run `bench/phase_bench.py --phase <tag>` to append a
record to `bench/results.jsonl`.

## Multi-protocol proposers (`--proposer openai | queue`)

**`openai`**: any OpenAI-compatible `/v1/chat/completions` server, over stdlib `urllib` (no extra
dependency). The base URL may end in `/`, `/v1` or the full `/chat/completions` path.
`--proposer-api-key-env` names the env var that holds the key; omit it for local servers. The key
is only sent in the `Authorization` header and never appears in errors or `evolution.jsonl`.
Failures (HTTP errors, timeouts, bad JSON, no C block) are logged as rejected attempts.

```bash
# local llama-server / vLLM on the 3090 or GX10 over Tailscale (no key)
uv run python run.py -i --evolve --proposer openai     --proposer-url http://gx10-f5f4.taild10b64.ts.net:8080 --proposer-model qwen2.5-coder
# Ollama (OpenAI-compatible endpoint under /v1)
uv run python run.py -i --evolve --proposer openai --proposer-url http://127.0.0.1:11434/v1 --proposer-model qwen2.5-coder
# xAI Grok API
export XAI_API_KEY=...   # never logged
uv run python run.py -i --evolve --proposer openai --proposer-url https://api.x.ai/v1     --proposer-model grok-code-fast-1 --proposer-api-key-env XAI_API_KEY --proposer-timeout 180
```

`$TMK_PROPOSER_URL` and `$TMK_PROPOSER_MODEL` stand in for the flags.

**`queue`**: an async file queue, so Grok Bot or any other agent, webhook daemon or human can be
the proposer.

```bash
uv run python run.py -i --evolve --evolve-workers 1 --proposer queue --proposer-dir .tmk_proposer     --proposer-timeout 900 [--proposer-webhook https://example/hook]
```

- Each request is written atomically to `<dir>/inbox/<id>.request.json`. It holds `id`, `action`
  (`grow` or `optimize`), `tool_name`, the full `prompt`, `current_source` (for optimize) and
  `respond_to` paths.
- The agent answers with `<dir>/outbox/<id>.response.json`, containing `{"source"|"content": C or
  a fenced C block, "cases": [{"script", "expected_tail"}], "error": optional refusal}`, or with a
  plain `<dir>/outbox/<id>.c`. Write the answer atomically (temp file + rename).
- Answered responses move to `<dir>/done/`. On timeout the request is removed and the attempt is
  logged as rejected.
- `--proposer-webhook` gets a best-effort POST `{"event": "tmk.proposal_request", "id", "action",
  "tool_name", "request_path", "response_paths"}`. A failed webhook is non-fatal.
- Supplied `cases` are added to the default gate cases; they never replace them.

## SSH console (`--ssh`, Issue #4)

```bash
# local: 127.0.0.1:2222, dev login without auth (a warning is printed at startup)
uv run python run.py --ssh
ssh -p 2222 127.0.0.1          # any user name; host key is .tmk_ssh/host_key (Ed25519, 0600, generated once)

# persistent + evolving console reachable over Tailscale (public-key auth required off loopback)
uv run python run.py --ssh --ssh-host "$(tailscale ip -4)" --ssh-authorized-keys ~/.ssh/authorized_keys     --session --evolve --evolve-workers 2
ssh -p 2222 <this-host>.ts.net

ssh -p 2222 127.0.0.1 'mkdir /tmp/x; echo hi > /tmp/x/f; cat /tmp/x/f'   # exec, no PTY (exit 127 if a command is missing)
```

- **Auth:** a non-loopback `--ssh-host` (`0.0.0.0`, a `100.x` Tailscale IP, ...) refuses to start
  without `--ssh-authorized-keys FILE`, unless you pass `--ssh-allow-no-auth` explicitly (unsafe).
  Password auth is off.
- **Other flags:** `--ssh-port 0` picks a free port. `--ssh-host-key PATH` moves the host key.
- **PTY line editor:** Backspace/DEL erases, Ctrl-C drops the line, Ctrl-U clears it, Ctrl-L
  redraws, and Ctrl-D on an empty line, `exit` or `logout` disconnects. Arrow-key escape sequences
  are ignored. Output uses CRLF, and every line goes through `sanitize()`.
- **Welcome banner:** version, generation, baked instruction count, evolve/session status and a
  help hint.
- **Plain mode:** every connection gets its own live engine, closed on disconnect.
- **`--session` / `--evolve`:** one shared persistent console. All connections attach to it, and
  commands are serialized. State survives disconnects, `session.json` is saved after
  state-changing commands, and a restarted server rehydrates from it. Separate consoles would race
  on the same session file and on kernel/builtins promotion.
- **SIGINT / SIGTERM:** stops accepting, closes clients, lets running commands finish, saves the
  session and closes every `tmk_engine`.

## Cross-session persistence (`--session [DIR]`, default `.tmk_session`)

`session.json` is written atomically after each state-changing command and on exit. It holds the
history, the **replay log** (the state-changing lines only), the usage ledger, the weights' sha256
and generation, and a diagnostic ramfs view. Commands are the kernel's stable ABI, so the snapshot
survives restarts **and** weight upgrades. Raw KV/hull caching is not done: the hull state is
convex-hull structures over every session token, held in upstream `hull2d_cht.h` objects that have
no serialization, and it is valid only for identical weights.

## Measured numbers (baseline batch kernel, before this branch) (this box: 8 vCPU, no GPU)

Baked model (`build-out/bake_stats.json`):

| | |
|---|---|
| lowered WASM instructions baked | 5,701 |
| layers / d_model / heads | 8 / 40 / 20 |
| d_ffn (widest layer, the "ROM") | 11,406 |
| parameters (dense) / nonzero | 11,071,440 / 99,263 |
| sparsity | 99.103 % |
| weights file | 88,579,499 bytes |
| vocab | 881 tokens |
| bake time (template MILP 8.5 s) | 9.3 s |
| full `./build.sh` from clean | 12.3 s |

Demo session (`run.py --demo --verify`, 7 commands, single core):

| | |
|---|---|
| prompt tokens | 143 (commands only; no kernel code) |
| generated tokens | 296,716 |
| WASM instructions executed | 62,197 |
| wall time | 18.5 s, **16,009 tok/s** |
| bit-exact vs reference trace / stdout vs reference / stdout vs wasmtime | ✅ / ✅ / ✅ |

Upstream's dense C++ engine runs this same model at about 226 tok/s (11.2k tokens in 49.6 s).
The sparse engine is about 70× faster.

### Multi-core: one session, `--threads` (demo, 296,716 tokens)

| threads | seconds | tok/s | speedup | bit-exact |
|---|---|---|---|---|
| 1 | 17.97 | 16,507 | 1.00× | ✅ |
| 2 | 11.93 | 24,863 | 1.51× | ✅ |
| 4 | 9.29 | 31,946 | 1.94× | ✅ |
| 8 | 8.90 | 33,354 | 2.02× | ✅ |

Only the wide FFN layers (≥1024 live neurons) get split. Attention, the hull cache and the small
layers stay serial, and each token needs a spin barrier, so scaling levels off at about 2×.

### Multi-core: many sessions, `--jobs` (`examples/parallel.sh`: setup + 8 background jobs = 9 sessions)

| workers | wall s | aggregate tok/s | speedup | bit-exact |
|---|---|---|---|---|
| 1 | 155.59 | 17,359 | 1.00× | ✅ all 9 |
| 2 | 80.94 | 33,368 | 1.92× | ✅ |
| 4 | 50.15 | 53,849 | 3.10× | ✅ |
| 8 | 34.12 | 79,158 | 4.56× | ✅ |

The same script as **one** sequential session (`&` ignored) generates 886,894 tokens in 52.24 s
on 1 vCPU. Parallel dispatch on 8 vCPUs finishes in 34.12 s, **1.53× faster wall-clock**. It
generates 3× more tokens in total, because every job replays the setup. Scaling stops short of
8× because there are 9 sessions for 8 workers and the threads share memory bandwidth. Wider
scripts and cheaper setup phases benefit more.

## Layout

```
kernel/microkernel.c     the kernel (ramfs, syscalls, procs, pipes, shell)
tmk/kernel.py            compile kernel, reference trace, wasmtime run, prompt tokens
tmk/bake.py              template-MILP Futamura baking (O(N))
tmk/runner.py            engine driver, '&' job planner, bit-exact verification
engine/tmk_engine.cpp    sparse C++ engine with --threads / --jobs
tmk/console.py           Console: LiveShell / EvolvingShell (+ --session) behind one interface
tmk/ssh_server.py        SSH console bridge (asyncssh)
tmk/evolve.py            evolver, gate, ledger, workers, proposers (mock/cmd/openai/queue)
run.py                   CLI
tests/                   pytest suite (bit-exact, interactive, evolve, session, ssh, proposers)
scripts/bench.py         benchmarks -> bench_results.json
bench/phase_bench.py     longitudinal phase benchmark -> bench/results.jsonl
examples/parallel.sh     parallel job demo
vendor/transformer-vm/   Percepta transformer-vm (Apache-2.0) + documented fix
```

## Limits / next steps

- The kernel is small on purpose (512-byte files, 32 inodes, 1 KiB pipes). Each instruction adds
  2 FFN neurons, and every data byte becomes 3 baked instructions.
- Jobs replay their setup. Snapshotting the KV cache or hull state after setup would remove that
  cost.

License: Apache-2.0 (see LICENSE, NOTICE).
