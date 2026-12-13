# Working on tmk-os

`tmk-os` is a C microkernel compiled into transformer weights, with a C++ engine that runs it and a Python host around
it. Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before changing the host side, [ROADMAP.md](ROADMAP.md) for where
it is going, and [docs/RESEARCH.md](docs/RESEARCH.md) for the papers behind it.

## Build and test
```bash
uv sync && ./build.sh                       # kernel -> wasm32 -> weights + engine, into build-out/ (12 to 60 s)
uv run pytest -m "not slow" -n auto         # the fast loop, before every commit
uv run pytest tests/test_brains.py          # one module
uv run pytest -m slow                       # minutes: grows, long gates, cold boots. Before a merge that touches them
```
- After an edit to `engine/` or `kernel/`, run `./build.sh` again: tests use `build-out/`.
- Each engine process takes about 2 GB. `tests/conftest.py` sizes `-n auto` by free memory.
- `bench/phase_bench.py` is a long benchmark that appends to a tracked record. Run it only when asked.
- A new test should need no engine when a fake will do. Mark a test `slow` when it takes over 10 s.

## Layout
| Path | What |
|---|---|
| `kernel/microkernel.c`, `kernel/builtins/*.c` | the kernel and one file per command (`builtins.txt` is the dispatch order) |
| `engine/` | `tmk_engine.cpp` (sparse engine, wait_input, live splice, watchdog, `--boot-checkpoint`, `peek`/`poke`), `fused.h` (runtime of the circuit that `tmk/fuse.py` compiles from the weights), `tmk_cuda.cu` + `cuda_host.h` (the same circuit on the GPU for batch sessions, `--device cpu\|cuda\|auto`), `fast_head.h` (exact vector CHT attention) |
| `tmk/kernel.py`, `bake.py`, `fuse.py`, `splice.py`, `tas.py` | compile, bake, compile the weights into a circuit, splice, verify |
| `tmk/layers.py`, `userfs.py`, `dma.py` | the `TMK2` container and the state directory (`user-fs.tmk`, `user-code.tmk`, `slots/`), and direct access to the ramfs tables |
| `tmk/shell.py`, `session.py`, `console.py`, `ssh_server.py` | one live engine and its consoles |
| `tmk/evolve.py`, `selfcheck.py` | growing code, its gates, and POST |
| `tmk/cockpit.py` and its neighbours | the cockpit: see the diagram in ARCHITECTURE.md |

## Rules that must hold
1. **Bit-exact.** The engine's token trace equals the reference interpreter's, with and without `--no-fused` (the generic sparse path)
   and `--no-fastpath` (the dense oracle). An engine change runs
   `tests/test_bit_exact.py`, `tests/test_fast_engine.py` and `tests/test_fused.py`.
2. **Base ROM is immutable.** `build-out/` (`base.tmk`) changes only through `git pull` + `./build.sh`. A user session never writes it; user tools go to the state dir (`code/`, `user-code.tmk`).
3. **New code passes every gate**: `tc`, the `tas` verifier, the dry run, POST (`post <nonce>`), and it can be rolled back.
   `post` is a reserved name and `post.c` is pinned by hash.
4. **A brain has no reach outside the action list** in `tmk/actions.py`. Do not give one a host tool, a file path or a raw splice.
5. **Control bytes are protocol.** `0x01 0x04 0x05 0x15 0x1e` carry meaning between engine and host; text from outside goes
   through `sanitize()`.
6. **Secrets stay in the environment.** Config names the variable; errors, logs and stored documents never hold the value.
7. **TMK2 header contract** (`tmk/layers.py`): 64-byte header (magic, format/ABI version, `layer_type` BASE=0 USER_FS=1 USER_CODE=2 REFLEX=3 MEMORY=4 EVO=5 PACK=6, `base_abi_hash`, payload size, checksum). New layers add a type; they do not change the header. Loads are bounds-checked; writes are atomic.
8. **State-dir isolation.** User state (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`) lives outside the repo. Never overwrite `user-fs.tmk` with a partial state: a failed mount disables write-back, and a bad layer is quarantined under a unique name.

## Known limits
- ramfs: 32 inodes x 128 KiB per file (FCAP), pipes 128 KiB, command line 511 bytes. The buffers sit at fixed addresses from 0x20000
  (`kernel/microkernel.c`, "memory map": tool RAM, iobuf, pbuf, tc output, tas tables, fdata last; ends below 8 MiB) so every
  load/store immediate stays below 2^16. A byte through `cat` costs about 160 tokens and through `wc` about 240, so a full file is one
  `cat` turn (21M tokens) and a session (50M) holds about two of them. `tas`: up to 16384 instructions and 4096 labels, but about 21k
  tokens per instruction, so one session assembles about 2000. A splice may not take the program past 2^17 instructions.
- A session ends at 50M generated tokens (the engine's `--max-gen`), about 25 KB of typed commands. `user-fs.tmk` is mounted and read back by writing the ramfs tables in RAM (`tmk/dma.py`, no tokens, anything the ramfs holds). Only a state it cannot represent (name over 15 bytes, control bytes in a file, ...) is typed, capped at `MOUNT_BYTE_BUDGET` (`tmk/userfs.py`).
- Context costs about 6 MB per million tokens on the compiled circuit, 550 MB with `--no-fused`. The cockpit reopens its session
  from the state directory before it nears the 50M cap.

## How to
- **Add a builtin to the base kernel:** write `kernel/builtins/<name>.c` with `static int cmd_<name>(void)`, add the name to
  `builtins.txt`, run `./build.sh`, add a case to the tests. Every string byte costs about 3 instructions; avoid
  `a < 0 ? -a : a` and other sign tricks that lower wrongly (ROADMAP, Phase 3.6).
- **Grow a tool at run time:** Tiny C through `Runtime.build()`. The subset is in the comment at the top of `kernel/builtins/tc.c`.
- **Add a kind of brain:** one class with `ask()` in `tmk/brains.py`, and its keys in the registry.
- **Add an action or a UI block:** `tmk/actions.py` or `tmk/ui_schema.py` first (validation and a test), then `cockpit.py`,
  then both frontends.
- **Keep something across restarts:** a document in `DocStore` (`tmk/store.py`), never a new file format.

## Git
Branch off `main` and open a PR. Do not commit build output. Say in the PR what you ran and what you did not.
