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
- CI (`.github/workflows/portable.yml`) builds on Linux, Windows and macOS; `scripts/portable_check.py` must give the same hashes on all three.
- `TMK_TEST_PEER=host uv run pytest tests/test_offload.py -k live` checks offload against a real machine.
- `bench/phase_bench.py` is a long benchmark that appends to a tracked record. Run it only when asked.
- A new test should need no engine when a fake will do. Mark a test `slow` when it takes over 10 s.

## Layout
| Path | What |
|---|---|
| `kernel/microkernel.c`, `kernel/builtins/*.c` | the kernel and one file per command (`builtins.txt` is the dispatch order) |
| `engine/` | `tmk_engine.cpp` (sparse engine, wait_input, live splice, watchdog, `--boot-checkpoint`, `peek`/`poke`), `fused.h` (runtime of the circuit that `tmk/fuse.py` compiles from the weights), `tmk_cuda.cu` + `cuda_host.h` (the same circuit on the GPU for batch sessions, `--device cpu\|cuda\|auto`), `fast_head.h` (exact vector CHT attention), `platform.h` (every OS call), `build.sh` (the engine's one build script: here, in CI and on an offload peer) |
| `tmk/kernel.py`, `bake.py`, `fuse.py`, `splice.py`, `tas.py` | compile, bake, compile the weights into a circuit, splice, verify |
| `tmk/manifest.py`, `introspect.py` | what a layer says about itself (summary, capabilities, changelog), the one writer of a layer, and `:layers` / `explain` |
| `tmk/security.py`, `policy.py`, `gate.py` | the rules (trust, secrets, labels), the profiles, and the one place that applies both to a turn of the cockpit |
| `tmk/packs.py` | export, import, list and remove packs (hostile input; nothing runs them) |
| `tmk/layers.py`, `userfs.py`, `dma.py` | the `TMK2` container and the state directory (`user-fs.tmk`, `user-code.tmk`, `slots/`), and direct access to the ramfs tables |
| `tmk/shell.py`, `session.py`, `console.py`, `ssh_server.py` | one live engine and its consoles |
| `tmk/hardware.py`, `scheduler.py`, `offload.py`, `hostos.py` | what the machine has and the `--cpu`/`--cuda`/`--no-fastpath` choice, batch lanes (cpu, cuda, remote), batches on a tailnet peer over ssh, what differs between Linux, macOS and Windows |
| `tmk/evolve.py`, `selfcheck.py` | growing code, its gates, and POST |
| `tmk/cockpit.py` and its neighbours | the cockpit: see the diagram in ARCHITECTURE.md |
| `tmk/assoc.py`, `reflex.py`, `memory.py` | M4: the associative layer (`TMK2` files `reflex.tmk`, `memory.tmk` in the state dir) and the two layers on it. The lookup runs on the host. |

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
7. **TMK2 header contract** (`tmk/layers.py`): 64-byte header (magic, format/ABI version, `layer_type` BASE=0 USER_FS=1 USER_CODE=2 REFLEX=3 MEMORY=4 EVO=5 PACK=6 SECURITY=7 POLICY=8 CONTEXT=9 TRACE=10, flags, `base_abi_hash`, payload size, checksum). New layers add a type; they do not change the header. Loads are bounds-checked; writes are atomic.
8. **State-dir isolation.** User state (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`) lives outside the repo. Never overwrite `user-fs.tmk` with a partial state: a failed mount disables write-back, and a bad layer is quarantined under a unique name.
9. **One place per machine question.** Every engine start takes its device and fastpath flags from `hardware.engine_args()`: never thread a
   parameter for them. An OS-specific call goes in `engine/platform.h` or `tmk/hostos.py`. The engine reads and writes files as bytes.
10. **Offload is opt-in.** Nothing contacts another machine unless the user gave `--offload` or `$TMK_OFFLOAD`, and a peer's reply is checked
    before it is used.
11. **Who may write `reflex.tmk` and `memory.tmk`.** A reflex is taught only by a typed line (no attachment, UI callback or mini-app) that the first brain
   answered cleanly with run actions, and never a destructive one (`rm`, `>`, `>>`). Memory is written by the user (`:remember`; in English only "remember that X"
   with one plain statement) and by a brain's `remember` action only when its text is quoted from the line the user typed in the same turn
   (`assoc.mentions`; a negation in the line must be in the quote). Text from a file, a page, an attachment or a mini-app never is. A new
   writer needs the same test as `tests/test_reflex_memory.py` (hostile page, mini-app, secret). Forgetting erases only on an exact hit (id, subject
   or whole text), writes the files first and the in-memory layer last, and must reach the layer files, their rollback slots and quarantined copies
   (and delete the undecodable ones), the history and the cockpit's in-memory turns. A change of the facts puts every reflex on probation.

12. **One writer per layer.** A layer of the state dir is written by `manifest.commit()` only, with a summary, one capability with a usage line
   per thing it offers, and a changelog line. Never call `write_layer` on the state dir: a layer that does not describe itself fails `commit`.
13. **Everything to and from a brain passes `tmk/gate.py`.** New text in a prompt is scrubbed before it is clipped and brings its trust
   (`Trust.WEB` for anything an outsider wrote). New text shown in the transcript brings its trust too, because the next prompt quotes it. A new
   action or side effect gets a row in `NEEDS`, a rule in `Gate.judge`, and a test that plays the hostile page. When something cannot be
   known (a damaged label file, a line that does not parse), take the lower trust.
14. **`security.tmk` is a copy to read.** Never load a rule from it. A policy may only narrow (`CEILING.narrow`).

## Known limits
- ramfs: 32 inodes x 128 KiB per file (FCAP), pipes 128 KiB, command line 511 bytes. The buffers sit at fixed addresses from 0x20000
  (`kernel/microkernel.c`, "memory map": tool RAM, iobuf, pbuf, tc output, tas tables, fdata last; ends below 8 MiB) so every
  load/store immediate stays below 2^16. A byte through `cat` costs about 160 tokens and through `wc` about 240, so a full file is one
  `cat` turn (21M tokens) and a session (50M) holds about two of them. `tas`: up to 16384 instructions and 4096 labels, about 4700
  tokens per instruction. A splice may not take the program past 2^17 instructions.
- A session ends at the engine's `--max-gen`: 50M generated tokens by default (about 25 KB of typed commands), 200M for the engine of
  `Runtime` (the cockpit), which passes `max_gen` through `LiveShell`/`EvolvingShell`. `user-fs.tmk` is mounted and read back by writing
  the ramfs tables in RAM (`tmk/dma.py`, no tokens, anything the ramfs holds). Only a state it cannot represent (name over 15 bytes,
  control bytes in a file, ...) is typed, capped at `MOUNT_BYTE_BUDGET` (`tmk/userfs.py`).
- **Typed text is at most 1 KiB** (`Runtime.write_file`, the `persist` action): a typed byte costs about 1000 tokens. Anything larger
  goes through `dma` (`Runtime.build` writes its source that way, up to 128 KiB).
- Context costs about 6 MB per million tokens on the compiled circuit, 550 MB with `--no-fused` (memory follows the tokens used, never
  `--max-gen`). The cockpit reopens its session from the state directory after 15M tokens (`REFRESH_TOKENS`), and before a build that
  would not fit in what is left. Budgets are in `tmk/runtime.py`: a user command may use 35M (`HARD_TOKENS`), the `tc` turn and the `tas`
  turn of a build 150M each (`BUILD_TURN_TOKENS`), a whole session 199M. A build step that passes its budget is rolled back and says so.
- **Tiny C tools** (`Runtime.build`): a source file of up to 128 KiB, but `tc` writes at most 128 KiB of assembly ("program too big"): that is 24 KB of
  dense code, about 34 KB of ordinary code, and comments are nearly free. The largest programs take about 100M tokens (2 s) in `tc` and `tas`.
  A tool is run once in the dry run with no arguments and no input and must end within 30M tokens (a `getchar` loop that waits for
  `x` never does: refused); the same tool on a user line is cut at 35M tokens and rolled back. Tool RAM (arrays, strings, globals) is
  128 KiB at `0x20000`, zeroed at every start. A compiled tool stores only through `tmk_sb`/`tmk_sw`, which drop a store outside tool
  RAM (a wild pointer, an index past an array, a write into `argv` change nothing); loads are not checked. The exit status
  (`return n`) is not shown by the kernel's shell.

- **M4 layers:** a reflex replays fixed commands, so it can be stale when a folder's content changed (`?line` asks a brain again). `reflex.tmk` and
  `memory.tmk` are not encrypted. Remembered facts go to the brain you configured, in the prompt. A forget cannot reach text a brain already
  received, pinned UIs, kernel files and notes that hold the fact, or SSD blocks. The secret check catches what looks like a secret; it is not a guarantee.

## How to
- **Add a builtin to the base kernel:** write `kernel/builtins/<name>.c` with `static int cmd_<name>(void)`, add the name to
  `builtins.txt`, run `./build.sh`, add a case to the tests. Every string byte costs about 3 instructions; avoid
  `a < 0 ? -a : a` and other sign tricks that lower wrongly (ROADMAP, Phase 3.6).
- **Grow a tool at run time:** write Tiny C and call `Runtime.build(name, source)` (tc -> tas -> verifier -> dry run -> POST -> live
  splice). The tool is the function named like it (else `main`); it may take `(int argc, char **argv)`; `return n` is its exit status.
  Output goes through `putc puti puts print` (`puts` adds a newline); `getchar()` and `getc(fd)` give -1 at the end, `open(path)` -1 for a
  missing file, `read(fd, buf, n)` needs a tool array. No bit operators, `struct`, `switch`, `do`, `sizeof`, casts, `printf`, `malloc`,
  `#include`. The whole subset is in the comment at the top of `kernel/builtins/tc.c`; the prompt for a model that writes tools is
  `SYSTEM` in `tmk/cockpit.py` (keep both true together: `tests/test_tc_tools.py` builds the prompt's example). Check a tool as
  `tests/test_tc_tools.py` does: compute the expected output in Python, run it through the real engine.
- **Add a kind of brain:** one class with `ask()` in `tmk/brains.py`, and its keys in the registry.
- **Add an action or a UI block:** `tmk/actions.py` or `tmk/ui_schema.py` first (validation and a test), then `cockpit.py`,
  then both frontends. An action also needs its rule in `Gate.judge` (rule 13).
- **Add a kind of secret:** a row in `DETECTORS` (`tmk/security.py`), with a line it must hide and an ordinary line it must leave alone in
  `tests/test_security.py`. Build the fake secret at run time: the repo holds nothing that looks like a key.
- **Keep something across restarts:** a document in `DocStore` (`tmk/store.py`), never a new file format.

## Git
Branch off `main` and open a PR. Do not commit build output. Say in the PR what you ran and what you did not.
