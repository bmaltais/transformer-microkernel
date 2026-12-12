# Roadmap

Each phase has a tracking issue on GitHub (titles as they appear on the tracker).

| Phase | Issue | Status |
|---|---|---|
| Phase 1: batch kernel baked into weights | (none, initial commit `a1c88b8`) | done |
| Phase 2 | [#1 Phase 2: Live persistent shell, self-evolving loop & cross-session persistence](https://github.com/bmaltais/transformer-microkernel/issues/1) | done |
| Console bridge | [#4 Telnet / SSH console bridge for live persistent shell](https://github.com/bmaltais/transformer-microkernel/issues/4) | done |
| Phase 3 | [#2 Phase 3: Direct FFN neuron splicing, in-weights mini-compiler & weight-native filesystem](https://github.com/bmaltais/transformer-microkernel/issues/2) | done (3A splice/fast path, 3B `tas` + weight-native FS; [docs/phase3-spec.md](docs/phase3-spec.md)) |
| Phase 3.5 | [#5 Phase 3.5: Self-validating autonomy & multi-protocol proposer (CLI, HTTP API, Grok Bot)](https://github.com/bmaltais/transformer-microkernel/issues/5) | done (on `main` at `1a1663c`) |
| Phase 3.6 | [#6 Phase 3.6: Self-hosting in-weights Tiny C compiler (C4-style) for native weight executables](https://github.com/bmaltais/transformer-microkernel/issues/6) | done on `feat/phase3_6-tinyc` (pending review) |
| Phase 4 | [#3 Phase 4: Natural-language TUI & app builder](https://github.com/bmaltais/transformer-microkernel/issues/3) | open |

## Phase 1 (done)
The freestanding C microkernel (ramfs, syscalls, processes, pipes, shell) is compiled to wasm32,
lowered, and baked into the FFN weights with the template-MILP Futamura bake. It runs on the
sparse multi-core C++ engine. Every run is bit-exact against the reference interpreter and
wasmtime, and `cmd &` jobs run as parallel sessions.

## Phase 2: live shell, verified evolution, persistence ([#1](https://github.com/bmaltais/transformer-microkernel/issues/1))
- **Live persistent shell** (`run.py --interactive`): true `wait_input`. The engine injects each
  input byte into the live KV/hull state at the kernel's `getc_in` store, so nothing is replayed.
  Only getc_in's own `out(05)` counts as a wait signal. Control bytes are filtered on both the host
  side and the kernel side.
- **Verified evolution** (`--evolve`, `tmk/evolve.py`):
  - Grow missing commands and optimize hot ones as `kernel/builtins/*.c`.
  - The bounded bit-exact gate covers the regression corpus, reference and wasmtime, ramfs
    probes, boundary inputs, and a token-reduction check for optimizations.
  - Promotion is atomic and hot-swaps the live shell.
  - Background workers (`--evolve-workers`) pull from the usage ledger, with priority and
    cooldowns.
  - Proposers: mock (deterministic), broken, loop, and a CLI command.
- **Persistence** (`--session`): a portable replay log plus ledger. It survives restarts and
  weight upgrades.

## Console bridge ([#4](https://github.com/bmaltais/transformer-microkernel/issues/4))
Expose `LiveShell` over Telnet/SSH, one live engine session per connection. It reuses the
wait_input protocol and the `sanitize()` control-byte filter.

## Phase 3 (done) ([#2](https://github.com/bmaltais/transformer-microkernel/issues/2), spec: [docs/phase3-spec.md](docs/phase3-spec.md))
- **Zero-MILP FFN splicing**: patch the step-neuron "ROM" directly instead of re-baking, so growing
  a command becomes a weight diff.
- **`tas` in-weights assembler**: a mini-compiler running inside the transformer.
- **Weight-native filesystem**: files stored as baked data instead of being replayed.

## Phase 3.5 ([#5](https://github.com/bmaltais/transformer-microkernel/issues/5)) - done (on `main` at `1a1663c`)
- **Multi-protocol proposers** (on `main`): CLI command, OpenAI-compatible HTTP endpoint, async
  file-queue/webhook protocol.
- **In-weights POST**: `kernel/builtins/post.c` exercises branches and loops, add/sub/mul/div/rem/shift/and,
  global-array store/load and recursion and prints `POST <checksum>` for `post <nonce>` (~64k tokens). The host passes a fresh random nonce and checks
  `tmk/selfcheck.py` `post_expected(nonce)`; `post` is a reserved name (no grow/optimize/splice/`tas`, no auto-optimize)
  and `post.c` is pinned by SHA-256. A passing live POST turn is restored out of the KV context. It runs automatically on the live engine under the watchdog:
  - after every live splice (`splice_tool`, `tas`, `persist`): a failure restores the POST turn's KV state, rolls
    the splice back and leaves the artifacts and generation untouched;
  - after every clang grow/optimize promotion (on the new engine, before the old one is retired): a failure restores
    the previous artifacts + builtin sources from a generation-keyed rollback slot (`<out>/.rollback/<gen>`, guarded:
    only if the live generation is still that promotion) and keeps the old engine live; background reverts are logged
    and recorded in the ledger; slots are dropped after a successful swap.
  Clang candidates must also pass POST inside the gate.
- **C++ watchdog**: `tmk_engine` `--max-tokens` / `--timeout-ms` (batch, `"aborted"` in the job JSON, exit 2) and
  per-turn `--turn-max-tokens` / `--turn-timeout-ms` or `\x01limit T MS` (interactive). An armed turn snapshots the
  KV/hull state; an over-budget turn is aborted by restoring it (the token trace is identical to a session where the
  line never ran). `\x01restore` undoes the last armed turn. `run.py --turn-max-tokens / --turn-timeout-ms`.
- **Zero-oracle self-validation (default, `run.py --oracle self` / `--self-validate`)**: no reference interpreter
  and no wasmtime anywhere in the default path.
  - grow / optimize: candidate vs current weights on the same inputs (regression corpus, cases, ramfs probe; exact
    output + fewer tokens for optimize), POST and a control-byte check, all in the engine under the watchdog;
  - `splice_tool` / `persist` / `tas`: the staged spliced weights are dry-run in the engine under the watchdog
    (tool output, control bytes, termination, ramfs probe vs the live weights, POST), then the live splice + POST;
    a refused live splice falls back to a hot-swap that must pass POST too (else the on-disk splice is undone).
  `--oracle reference` keeps the bit-exact reference interpreter + wasmtime gate.

## Phase 3.6 ([#6](https://github.com/bmaltais/transformer-microkernel/issues/6)) - done on `feat/phase3_6-tinyc` (pending review)
- **In-weights Tiny C compiler `tc`** (`kernel/builtins/tc.c`): `tc in.c [-n name] -o out.tas` (or `tc in.c out.tas`) runs
  inside the weights, reads C from ramfs and writes `tas` assembly to ramfs (single pass, recursive descent straight to
  stack code). Subset: one tool `int <name>() { ... }` (`.tool <name>`, `-n` overrides, `post` reserved); `int` locals
  (`int a, b = e;`, <= 16, zero-initialised) and `=`; `+ - * / %`, `== != < <= > >=`, unary `-` `!`, parentheses; decimal,
  `0x` hex and char literals (`'\n' '\t' '\\' '\'' '\0'`); `if`/`else`, `while`, blocks, `return [e];`; `putc(e)`,
  `puti(e)`, `puts("...")` (adds `\n`), `print("...")`; `//` and `/* */` comments. Errors are `tc: line N: <reason>`
  (syntax, undefined/duplicate variable, too many locals/labels, overflow, unclosed string/comment, trailing junk,
  output too large, reserved name) with exit 1 and no output file written.
- **Kernel ABI** for compiled tools: exported `tmk_mul`, `tmk_div`, `tmk_mod`, `tmk_puti` (O(32) doubling, C truncating
  semantics, `x/0 = 0`, `x%0 = x`); output only through `tmk_putc` and decimal digits, so control-byte filtering is intact
  and the `tas` verifier is unchanged (no raw `output`, bounds/target checks, `post` reserved). `tas` symbol table 32 -> 64.
- **Shell**: `;` inside a double-quoted word no longer splits a line and `\"` / `\\` escape inside quotes (POSIX), so C
  source can be written into ramfs with `echo "..." >> f.c`; the host mirrors this in `tmk.kernel.shell_segments`.
  `FCAP` 512 -> 1024 bytes per file (room for the generated `.tas`).
- **Pipeline** (zero clang, zero wasmtime, zero MILP, zero reference interpreter): `echo` C into ramfs -> `tc` -> `tas` ->
  zero-replay live splice through the Phase 3.5 self-validation gate -> run; journaled in `ext_tools.json`, survives cold
  boot. `tests/test_tc.py`, `bench/phase_bench.py --phase phase3_6`.

## Phase 4 ([#3](https://github.com/bmaltais/transformer-microkernel/issues/3))
A plain-English TUI and app builder on top of the live shell and the evolution loop.

## Longitudinal benchmark
`bench/phase_bench.py --phase <tag>` runs a fixed scenario in an isolated temp copy: boot, basic
commands, grow `rev` and `uniq`, optimize `rev`, hot-swap replay, then session save and restore.
It appends one dated record (git SHA, phase tag, timings, tokens and weight footprint) to
`bench/results.jsonl`. Run it at the end of every phase to track progress over time.
