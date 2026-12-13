# Architecture: the layered TMK2 OS

## Execution
`kernel/microkernel.c` + builtins -> wasm32 -> lowered program -> FFN weights (template-MILP Futamura bake) ->
`engine/tmk_engine` runs it one token per instruction step, using hard attention (convex-hull / exact vector heads)
over the KV history as memory. At build time `tmk/fuse.py` compiles those weights, all but the program ROM, to integer code
with the same tokens (`engine/fused.h`); the engine uses it when the weights' hash matches. The live shell keeps one engine process. Host lines are injected at wait_input
points; there is no replay. Tools are added by **zero-replay live splices**: new knot neurons plus a branch in the
ext chain. Each splice is checked by the `post` self-test under the per-turn watchdog and rolled back on failure.

## Layers
Every persistent artifact is a `TMK2` file (`tmk/layers.py`). The 64-byte header holds: magic, format/ABI version,
`layer_type`, `base_abi_hash` (hash of the ROM the layer was built against), payload size and checksum. Loads are
bounds-checked. Writes go through temp file + fsync + rename, and the previous generation is kept in `slots/`.

| Layer | Type | Status | Content |
|---|---|---|---|
| `base.tmk` (Base ROM) | BASE=0 | M2 | Immutable kernel + core builtins (`sh ls cat write rm post tc tas persist` ...), built from the repo (`build-out/`). Updated only by `git pull` + `./build.sh`. |
| `user-fs.tmk` | USER_FS=1 | M2 | Sparse, address-keyed ramfs table (one entry per live path, plus cwd). Rewritten atomically from the live table on `:sync` and on clean exit. Written straight into the ramfs tables after the base boot checkpoint (`tmk/dma.py`; typed into the shell only if the ramfs cannot hold it as is). A failed mount disables write-back. A layer that crashes the engine is quarantined, and the newest rollback slot is mounted. |
| `user-code.tmk` | USER_CODE=2 | M2 | Metadata for user tools compiled in-weights from `/src/*.c` and `/src/builtins/*.c` (`tc` -> `tas` -> splice), stamped with `base_abi_hash`. On a mismatch the working kernel and `<state>/kernel` are reset to the new ROM (user builtins kept) and the sources are rebuilt. |
| `reflex.tmk` | REFLEX=3 | planned (M4) | Fast learned intent -> action reflexes in disjoint residual slots. |
| `memory.tmk` | MEMORY=4 | planned (M4) | Continual side memory (episodic facts, `/etc/memory` consolidation). |
| `evo.tmk` | EVO=5 | planned (M5) | Self-evolution lineage: candidates, fitness, promotions. |
| `packs/*.tmk` | PACK=6 | planned (M5) | Shareable skill / tool packs, routed on demand. |

State dir (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`): `user-fs.tmk`, `user-code.tmk`, `code/` (working
kernel = ROM + spliced user tools), `kernel/` (sources for clang grows), `slots/` (rollback), `cache/` (boot checkpoints).

## Planned `TMK2` Layers & Modality Packs
Tracked in [#15](https://github.com/bmaltais/transformer-microkernel/issues/15) (sub-issue of epic [#13](https://github.com/bmaltais/transformer-microkernel/issues/13)).
These are planned, not implemented. They are recorded now so M3-M5 are designed with their boundaries in mind.
New core layers need new `layer_type` values; packs reuse `PACK=6` with a subtype in the payload or header flags.

Target stack position (bottom to top): `base.tmk` -> `security.tmk` -> `policy.tmk` -> `user-code.tmk` ->
`reflex.tmk` -> `memory.tmk` / `context.tmk` / `trace.tmk` -> `evo.tmk`, with `user-fs.tmk` as the overlay and
`packs/*.tmk` (including the modality packs) mounted on demand.

**Core / governance & runtime layers**

| Layer | Role | Boundary |
|---|---|---|
| `security.tmk` | Security & privacy: egress DLP / secret scrubbing with local re-hydration; provenance & prompt-injection firewall (trust tags: keyboard, local file, web, remote model); signed, capability-scoped packs; encryption at rest for `user-fs.tmk`, `memory.tmk`, `trace.tmk` with real zeroization on forgetting; self-evolution tamper tripwire. | Right above `base.tmk`, deterministic and read-only. Nothing above it (`evo.tmk`, `memory.tmk`, imported packs, `--net`) can rewrite or bypass it. |
| `policy.tmk` | Capability profiles (`strict.tmk`, `dev.tmk`, `offline.tmk`): filesystem scopes, network allowlists, compute/spend caps. | Mounted as one layer; the configurable profile that `security.tmk` enforces. A profile can only narrow, never widen, what `security.tmk` allows. |
| `context.tmk` | Short-TTL live environment state: active repo, tailnet machines, running jobs, hardware metrics. | Kept separate from long-term `memory.tmk`; expires rather than consolidates. |
| `trace.tmk` | Append-only, compressed episodic log of turns, tool outcomes and user corrections. | Raw fuel for idle 3090 "sleep" passes that distill into `reflex.tmk`, `memory.tmk`, `evo.tmk`; then pruned/archived. Trace content is data, never commands. |

**Typed modality & extension packs** (`PACK` subtypes)

| Pack | Role |
|---|---|
| `voice.tmk` | Local wake-word, speech-to-intent and TTS voiceprint on the 3090; user vocabulary, accent calibration, command aliases. |
| `vision.tmk` | Lightweight image/screen encoder + projector into the same latent space as `memory.tmk`; searchable visual memory and visual reflexes. |
| `style.tmk` | *How* the OS interacts: UI layouts, widget density, palette, dialect habits, tone for the cockpit/canvas. Separate from *what* `memory.tmk` stores. |
| `bridge.tmk` | Typed, verified adapters for host Linux tools and remote services; learned parameter defaults and error-recovery recipes. |
| `forge.tmk` | Compiler / Pack Forge | Converts scripts, compact C tools, or plain-English specs into signed `packs/<tool>.tmk` cartridges (deterministic `tc`/`tas` + `post` verification, splitting external I/O to `bridge.tmk` stubs, or distilling `trace.tmk` runs into `reflex.tmk` weights on the 3090). |

**Security invariants**
- `security.tmk` is immutable to every layer and brain above it; only an explicit user-approved update (like the Base ROM) may change it.
- Untrusted input may be read and summarized but is never promoted into commands, `user-code.tmk`, or writes to `memory.tmk` / `reflex.tmk`.
- Anything leaving the machine (cloud brains, `--net`) passes egress scrubbing first; secrets are re-hydrated locally.
- Imported packs load only with a verified signature and a capability manifest; packs cannot backdoor reflexes or widen permissions.
- `evo.tmk` candidates that attempt exfiltration, permission widening or out-of-bounds drift are killed and rolled back by the tripwire.
- Personal layers are encrypted at rest, and selective forgetting zeroizes the data rather than hiding it.

## Cockpit (M3, [#10](https://github.com/bmaltais/transformer-microkernel/issues/10))
One dialect-agnostic front end (`--tui` terminal, `--ui` local web) over the live shell:
- Deterministic commands go straight to the weight OS, with no LLM in the loop.
- Natural-language intents go to the brain router. Its actions (write source, `tc`/`tas`, splice, sync, rollback) go through the same `post` gate.
- The UI canvas is generated on the fly from live state (files, tools, generations, rollback timeline) rather than hard-coded screens.

## Multi-brain router
A pluggable registry of "brains" behind one action interface: local small model, remote LLM APIs (e.g. Grok,
Claude), and in-weights reflexes. The router picks a brain per intent from cost, latency and confidence, and can
escalate. Every brain proposes; only the gate commits. Brains never write layers directly.
