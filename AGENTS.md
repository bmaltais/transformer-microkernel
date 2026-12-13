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
| `engine/` | the C++ inference engine |
| `tmk/kernel.py`, `bake.py`, `splice.py`, `tas.py` | compile, bake, splice, verify |
| `tmk/shell.py`, `session.py`, `console.py`, `ssh_server.py` | one live engine and its consoles |
| `tmk/evolve.py`, `selfcheck.py` | growing code, its gates, and POST |
| `tmk/cockpit.py` and its neighbours | the cockpit: see the diagram in ARCHITECTURE.md |

## Rules that must hold
1. **Bit-exact.** The engine's token trace equals the reference interpreter's. An engine change runs
   `tests/test_bit_exact.py` and `tests/test_fast_engine.py`.
2. **The base kernel is read-only at run time.** Nothing writes to `build-out/` or `kernel/` while serving; grown code
   goes to the state directory.
3. **New code passes every gate**: `tc`, the `tas` verifier, the dry run, POST (`post <nonce>`), and it can be rolled back.
   `post` is a reserved name and `post.c` is pinned by hash.
4. **A brain has no reach outside the action list** in `tmk/actions.py`. Do not give one a host tool, a file path or a raw splice.
5. **Control bytes are protocol.** `0x01 0x04 0x05 0x15 0x1e` carry meaning between engine and host; text from outside goes
   through `sanitize()`.
6. **Secrets stay in the environment.** Config names the variable; errors, logs and stored documents never hold the value.
7. **The state format is versioned by its layer.** The `TMK2` container and its layer types belong to Milestone 2 (#7).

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
