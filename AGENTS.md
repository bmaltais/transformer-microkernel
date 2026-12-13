# AGENTS.md: guide for coding agents

A freestanding C microkernel (ramfs, syscalls, processes, pipes, shell) compiled to wasm32, lowered and baked into
transformer FFN weights, then run token by token on a sparse C++ engine. User state lives in layered `TMK2` files
outside the repo.

- Umbrella epic: [#13](https://github.com/bmaltais/transformer-microkernel/issues/13). Next up: Milestone 3, [#10](https://github.com/bmaltais/transformer-microkernel/issues/10) (AI cockpit / multi-brain router).
- Specs: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/RESEARCH.md](docs/RESEARCH.md), [docs/phase3-spec.md](docs/phase3-spec.md), [ROADMAP.md](ROADMAP.md).

## Layout
| Path | What |
|---|---|
| `kernel/` | `microkernel.c` + `builtins/*.c` (one builtin per file, listed in `builtins/builtins.txt`); `tc.c` / `tas.c` are the in-weights compiler and assembler |
| `engine/` | `tmk_engine.cpp` (sparse engine, wait_input, live splice, watchdog, `--boot-checkpoint`, `peek`/`poke`), `fused.h` (runtime of the circuit that `tmk/fuse.py` compiles from the weights), `tmk_cuda.cu` + `cuda_host.h` (the same circuit on the GPU for batch sessions, `--device cpu\|cuda\|auto`), `fast_head.h` (exact vector CHT attention) |
| `tmk/` | Python host: `shell.py` (LiveShell), `evolve.py` (self-evolving shell, hot swap), `layers.py` (TMK2), `userfs.py` (state dir, user-fs.tmk), `splice.py`, `console.py`, ... |
| `tests/` | pytest suite (`conftest.py`, `@pytest.mark.slow` marks the multi-minute end-to-end tests) |
| `docs/` | specs and research notes |
| `bench/` | `phase_bench.py` + `results.jsonl` (only for measured perf changes) |
| `build-out/` | build artifacts: `microkernel.{txt,bin,ksyms.json}` (the Base ROM), `tmk_engine` |

## Commands
```bash
./build.sh                                   # kernel -> wasm -> lowered program -> baked weights, plus the engine
uv run pytest -m "not slow" -n auto          # fast loop (default; about 20 s)
uv run pytest tests/test_<area>.py -n auto   # targeted tests for what you changed
uv run pytest tests/test_bit_exact.py -n auto  # required after any engine or kernel change
```
Run the full suite (`uv run pytest -n auto`) only when asked. Do not run `bench/phase_bench.py` unless you are measuring a perf change.

## Hard invariants
1. **Base ROM is immutable.** `build-out/` (`base.tmk`) changes only through `git pull` + `./build.sh`. A user session never writes it; user tools go to the state dir (`code/`, `user-code.tmk`).
2. **Bit-exact engine parity.** The engine must match the reference interpreter and wasmtime token for token (`tests/test_bit_exact.py`, `tests/test_fast_engine.py`, `tests/test_fused.py`). `--no-fastpath` is the dense oracle, `--no-fused` the generic sparse path. Optimizations may not change one token.
3. **TMK2 header contract** (`tmk/layers.py`): 64-byte header (magic, format/ABI version, `layer_type` BASE=0 USER_FS=1 USER_CODE=2 REFLEX=3 MEMORY=4 EVO=5 PACK=6, `base_abi_hash`, payload size, checksum). New layers add a type; they do not change the header. Loads are bounds-checked; writes are atomic.
4. **Self-validation gate.** Every splice / promotion passes the `post` self-check under the engine watchdog and rolls back on failure. `post` is a reserved tool name.
5. **State-dir isolation.** User state (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`) lives outside the repo. Never overwrite `user-fs.tmk` with a partial state: a failed mount disables write-back, and a bad layer is quarantined under a unique name.
6. **Protocol bytes.** Files and tool output never carry control bytes other than `\n`/`\t` (`tmk_putc`, `write` and the line reader filter them).

## Known limits
- ramfs: 32 inodes x 1 KiB per file; command line 511 bytes.
- A session ends at 50M generated tokens (the engine's `--max-gen`), about 25 KB of typed commands. `user-fs.tmk` is mounted and read back by writing the ramfs tables in RAM (`tmk/dma.py`, no tokens, anything the ramfs holds). Only a state it cannot represent (name over 15 bytes, control bytes in a file, ...) is typed, capped at `MOUNT_BYTE_BUDGET` (`tmk/userfs.py`).

## Workflow
Work on a feature branch, commit locally, and keep fast tests green. Push or merge only after review.
