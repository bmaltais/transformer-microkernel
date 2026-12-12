# Roadmap

Each phase has a tracking issue on GitHub (titles as they appear on the tracker).

| Phase | Issue | Status |
|---|---|---|
| Phase 1: batch kernel baked into weights | (none, initial commit `a1c88b8`) | done |
| Phase 2 | [#1 Phase 2: Live persistent shell, self-evolving loop & cross-session persistence](https://github.com/bmaltais/transformer-microkernel/issues/1) | done |
| Console bridge | [#4 Telnet / SSH console bridge for live persistent shell](https://github.com/bmaltais/transformer-microkernel/issues/4) | done |
| Phase 3 | [#2 Phase 3: Direct FFN neuron splicing, in-weights mini-compiler & weight-native filesystem](https://github.com/bmaltais/transformer-microkernel/issues/2) | in progress ([docs/phase3-spec.md](docs/phase3-spec.md)) |
| Phase 3.5 | [#5 Phase 3.5: Self-validating autonomy & multi-protocol proposer (CLI, HTTP API, Grok Bot)](https://github.com/bmaltais/transformer-microkernel/issues/5) | open |
| Phase 3.6 | [#6 Phase 3.6: Self-hosting in-weights Tiny C compiler (C4-style) for native weight executables](https://github.com/bmaltais/transformer-microkernel/issues/6) | open |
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

## Phase 3 ([#2](https://github.com/bmaltais/transformer-microkernel/issues/2), spec: [docs/phase3-spec.md](docs/phase3-spec.md))
- **Zero-MILP FFN splicing**: patch the step-neuron "ROM" directly instead of re-baking, so growing
  a command becomes a weight diff.
- **`tas` in-weights assembler**: a mini-compiler running inside the transformer.
- **Weight-native filesystem**: files stored as baked data instead of being replayed.

## Phase 3.5 ([#5](https://github.com/bmaltais/transformer-microkernel/issues/5))
- **Self-validating autonomy**: the system writes its own test cases and expected outputs and
  cross-checks them.
- **Multi-protocol proposers**: the CLI proposer (exists), an OpenAI-compatible HTTP endpoint, and
  an async Grok Bot webhook/file-queue protocol.

## Phase 3.6 ([#6](https://github.com/bmaltais/transformer-microkernel/issues/6))
- **Self-hosting in-weights Tiny C compiler (`tc`, C4-style)**: single-pass Tiny C compiler running
  inside `tmk-os` on top of Phase 3's `tas` assembler and direct Layer 2 FFN neuron splicer,
  compiling readable `.c` source directly into native weight-executable commands with zero
  external `clang` or MILP.

## Phase 4 ([#3](https://github.com/bmaltais/transformer-microkernel/issues/3))
A plain-English TUI and app builder on top of the live shell and the evolution loop.

## Longitudinal benchmark
`bench/phase_bench.py --phase <tag>` runs a fixed scenario in an isolated temp copy: boot, basic
commands, grow `rev` and `uniq`, optimize `rev`, hot-swap replay, then session save and restore.
It appends one dated record (git SHA, phase tag, timings, tokens and weight footprint) to
`bench/results.jsonl`. Run it at the end of every phase to track progress over time.
