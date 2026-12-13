# Architecture: the layered TMK2 OS

## Execution
`kernel/microkernel.c` + builtins -> wasm32 -> lowered program -> FFN weights (template-MILP Futamura bake) ->
`engine/tmk_engine` runs it one token per instruction step, using hard attention (convex-hull / exact vector heads)
over the KV history as memory. The live shell keeps one engine process. Host lines are injected at wait_input
points; there is no replay. Tools are added by **zero-replay live splices**: new knot neurons plus a branch in the
ext chain. Each splice is checked by the `post` self-test under the per-turn watchdog and rolled back on failure.

## Layers
Every persistent artifact is a `TMK2` file (`tmk/layers.py`). The 64-byte header holds: magic, format/ABI version,
`layer_type`, `base_abi_hash` (hash of the ROM the layer was built against), payload size and checksum. Loads are
bounds-checked. Writes go through temp file + fsync + rename, and the previous generation is kept in `slots/`.

| Layer | Type | Status | Content |
|---|---|---|---|
| `base.tmk` (Base ROM) | BASE=0 | M2 | Immutable kernel + core builtins (`sh ls cat write rm post tc tas persist` ...), built from the repo (`build-out/`). Updated only by `git pull` + `./build.sh`. |
| `user-fs.tmk` | USER_FS=1 | M2 | Sparse, address-keyed ramfs table (one entry per live path, plus cwd). Rewritten atomically from the live table on `:sync` and on clean exit. Mounted after the base boot checkpoint. A failed mount disables write-back. A layer that crashes the engine is quarantined, and the newest rollback slot is mounted. |
| `user-code.tmk` | USER_CODE=2 | M2 | Metadata for user tools compiled in-weights from `/src/*.c` and `/src/builtins/*.c` (`tc` -> `tas` -> splice), stamped with `base_abi_hash`. On a mismatch the working kernel and `<state>/kernel` are reset to the new ROM (user builtins kept) and the sources are rebuilt. |
| `reflex.tmk` | REFLEX=3 | planned (M4) | Fast learned intent -> action reflexes in disjoint residual slots. |
| `memory.tmk` | MEMORY=4 | planned (M4) | Continual side memory (episodic facts, `/etc/memory` consolidation). |
| `evo.tmk` | EVO=5 | planned (M5) | Self-evolution lineage: candidates, fitness, promotions. |
| `packs/*.tmk` | PACK=6 | planned (M5) | Shareable skill / tool packs, routed on demand. |

State dir (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`): `user-fs.tmk`, `user-code.tmk`, `code/` (working
kernel = ROM + spliced user tools), `kernel/` (sources for clang grows), `slots/` (rollback), `cache/` (boot checkpoints).

## Cockpit (M3, [#10](https://github.com/bmaltais/transformer-microkernel/issues/10))
One dialect-agnostic front end (`--tui` terminal, `--ui` local web) over the live shell:
- Deterministic commands go straight to the weight OS, with no LLM in the loop.
- Natural-language intents go to the brain router. Its actions (write source, `tc`/`tas`, splice, sync, rollback) go through the same `post` gate.
- The UI canvas is generated on the fly from live state (files, tools, generations, rollback timeline) rather than hard-coded screens.

## Multi-brain router
A pluggable registry of "brains" behind one action interface: local small model, remote LLM APIs (e.g. Grok,
Claude), and in-weights reflexes. The router picks a brain per intent from cost, latency and confidence, and can
escalate. Every brain proposes; only the gate commits. Brains never write layers directly.
