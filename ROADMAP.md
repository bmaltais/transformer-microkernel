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

## Milestones (Umbrella Epic [#13](https://github.com/bmaltais/transformer-microkernel/issues/13))

| Milestone | Issue | Status |
|---|---|---|
| M1: Fast CPU engine | [#8](https://github.com/bmaltais/transformer-microkernel/issues/8) | done (on `main` at `6a85d7b`) |
| M2: Base ROM + `TMK2` layers + `user-fs.tmk` | [#7](https://github.com/bmaltais/transformer-microkernel/issues/7) | done (on `main` at `cdb3422`) |
| M3: AI cockpit (`--tui`/`--ui`) + multi-brain router | [#10](https://github.com/bmaltais/transformer-microkernel/issues/10) | done (PR #19) |
| M4: Continual memory / reflex / consolidation layers | [#11](https://github.com/bmaltais/transformer-microkernel/issues/11) | done: `reflex.tmk` + `memory.tmk` in the cockpit; consolidation and encryption open |
| M5: Autonomous self-evolution / packs | [#12](https://github.com/bmaltais/transformer-microkernel/issues/12) | done: trace, sleep, arena (`:evolve`), pseudocode compiler (`:compile`), packs (`:pack`) |
| M6: UI and style layers, app windows | [#27](https://github.com/bmaltais/transformer-microkernel/issues/27) | built on `feat/27-ui-style-layers`, in review: `ui.tmk`, `style.tmk`, apps as data, windows in both frontends |

Planned layers: [#15 Planned TMK2 Layers: security.tmk, policy.tmk, voice.tmk, vision.tmk, and runtime/modality packs](https://github.com/bmaltais/transformer-microkernel/issues/15) (sub-issue of #13).

Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), research: [docs/RESEARCH.md](docs/RESEARCH.md), agent guide: [AGENTS.md](AGENTS.md).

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
  (`int a, b = e;`, <= 16, zero-initialised) and `=`; `+ - * / %`, `== != < <= > >=`, unary `-` `!`, parentheses; decimal
  and char literals (`'\n' '\t' '\\' '\'' '\0'`); `if`/`else`, `while`, blocks, `return [e];`; `putc(e)`,
  `puti(e)`, `puts("...")` (adds `\n`), `print("...")`; `//` and `/* */` comments. Errors are `tc: line N: <reason>`
  (`syntax`, `expected 'c'`, `undefined variable`, `duplicate variable`, `too many locals`, `overflow`, `bad literal`,
  `bad name`, `unclosed` string/comment, `trailing junk`, `too complex` for labels/nesting/output size, `reserved name 'post'`) with exit 1 and no output file written.
- **Kernel ABI** for compiled tools: exported `tmk_mul`, `tmk_div`, `tmk_mod`, `tmk_puti` (O(32) doubling, C truncating
  semantics, `x/0 = 0`, `x%0 = x`; `putn_fd` now shares the same O(32) `fmt_int`, so every builtin prints numbers in
  O(digits) instead of O(value) subtraction loops); output only through `tmk_putc` and decimal digits, so control-byte filtering is intact
  and the `tas` verifier is unchanged (no raw `output`, bounds/target checks, `post` reserved). `tas` symbol table 32 -> 64.
- **Shell**: `;` inside a double-quoted word no longer splits a line and `\"` / `\\` escape inside quotes (POSIX), so C
  source can be written into ramfs with `echo "..." >> f.c`; the host mirrors this in `tmk.kernel.shell_segments`.
  `FCAP` 512 -> 1024 bytes per file (room for the generated `.tas`).
- **Pipeline** (zero clang, zero wasmtime, zero MILP, zero reference interpreter): `echo` C into ramfs -> `tc` -> `tas` ->
  zero-replay live splice through the Phase 3.5 self-validation gate -> run; journaled in `ext_tools.json`, survives cold
  boot. `tests/test_tc.py`, `bench/phase_bench.py --phase phase3_6`.
- **Helper-call bug found in review and fixed**: spliced tools calling `tmk_div`/`tmk_mod`/`tmk_puti` printed wrong numbers
  (`puti(42)` -> `1`, `7/2` -> `1`, `0-5` -> `-0`; `tmk_mul` was fine). Not the call ABI, the splice or `tas`: clang
  compiled `a < 0 ? -a : a` to the branch-free idiom `(a ^ a>>31) - a>>31`, and the vendor `lower_hard_ops` lowers
  `i32.shr_s 31` (not a multiple of 8) as a logical shift (0/1 instead of 0/-1) and a non-constant `i32.xor` as `i32.ne`
  (exact only for booleans), so `|a|` became `(a != 1) - 1`. Signs now go through a noinline branchy `dm_abs`; a test scans
  the kernel wasm so the Tiny C runtime and `tc` never contain either pattern again (`k_mkdir` still has one `shr_s 31`
  from before Phase 3.6, untouched here).
- **Kernel size**: the first cut grew the kernel 9,421 -> 14,899 instructions. String literals cost ~2.8 baked instructions per
  byte (data-segment init) and clang's bit-test / `(c|32)` tricks lower to long expansions, so `tc` was rewritten: operator
  tokens numbered so a precedence level is one range (one precedence-climbing function), shared mnemonic prefixes, one
  `tc_op` emitter, variables kept as offsets into the source, shorter diagnostics, ordered range checks for identifiers,
  no hex literals. Result: 12,989 instructions (+3,568 vs `main` instead of +5,478).
- **Tests**: `tests/test_tc.py` runs four consecutive sessions on one live kernel (a single session that wrote, compiled,
  assembled and spliced every program grew past ~3.7M context tokens and started misreading input, which is what halted
  the first fixture); it adds the reported helper-call program (`hc`: negative `/` `%`, `INT_MIN` printing, `x/0`, `x%0`)
  and a cross-session check that a tool spliced earlier still runs.

## Real tools in Tiny C ([#23](https://github.com/bmaltais/transformer-microkernel/issues/23)) - done
- A grown tool is a program, not a one-liner: `tc` takes functions in any order, `int` `char` `char *` `int *` `char **`, arrays,
  strings, `for`/`break`/`continue`, `argc`/`argv`, `open`/`read`/`getc`/`getchar`; `tas` takes functions, 16384 instructions and 4096 labels;
  a file or pipe holds 128 KiB (was 1 KiB). The big buffers sit at fixed addresses (memory map in `kernel/microkernel.c`).
- A compiled tool cannot damage the kernel: it stores with `tool.store8` / `tool.store`, which write inside its 128 KiB of tool RAM and
  nowhere else (it was `tmk_sb`/`tmk_sw`, kept for tools saved before).
- The cockpit's engine runs a 200M token session (`--max-gen`; other users keep 50M); a build step has its own budget and a build that
  does not fit in what is left of the session starts in a new one. Typed text stays short (a typed byte costs about 1000 tokens); the host's `put_files` writes up to 128 KiB each straight into the files.
- Proof: `tests/test_tc_tools.py` builds `topwords`, a UI card, a 491 line program and a tool that writes through wild pointers through
  `Runtime.build` on the real engine, and upgrades a state dir made by the old kernel (`tests/fixtures/old_state`).

## Milestone 1: Fast CPU engine ([#8](https://github.com/bmaltais/transformer-microkernel/issues/8)) - done (on `main` at `6a85d7b`)

Bit-exact engine speedups (token traces identical to the previous engine and the reference interpreter):

- [x] Attention: `engine/fast_head.h` replaces upstream's multiset CHT with the same algorithm on sorted contiguous vectors
  (back inserts O(1) amortized for the position/latest heads, galloping breakpoint search); a half that would need a
  large memmove converts once, exactly, to the multiset. Heads with no value rows (123 of 160) are skipped (+0.0 output).
- [x] Copy-on-write turn snapshots: arming the watchdog no longer deep-copies every envelope; an undo log above a
  watermark (large envelopes) or an arm-time copy (tiny envelopes) restores in O(turn).
- [x] LM head argmax via CSC accumulation (same additions in the same order, zero columns skipped).
- [x] `tests/test_fast_engine.py`: fast_head parity vs hull2d_cht (both snapshot modes, forced conversions) + live
  armed/restore/abort trace == reference interpreter.
- [x] Post-boot checkpoint: `tmk_engine --boot-checkpoint PATH` resumes at the first wait point (key: model + program
  size/mtime, program sha256, boot prompt, format; corrupt/stale files are ignored and rewritten); `LiveShell` uses
  `build-out/ckpt/boot-<tag>.ckpt` by default (`TMK_BOOT_CHECKPOINT=0` disables). Cold boot 0.90 s -> 0.06 s.
- [x] **Circuit engine** (`tmk/fuse.py`, `engine/fused.h`): `build.sh` executes the non-ROM weights symbolically, checks the
  structure it relies on, and emits integer code specialised per opcode (about 115 operations and 8 lookup tables). The engine
  uses it only when the hash of the loaded weights matches; otherwise, and with `--no-fused`, the generic sparse path runs.
  One core: 137k -> 53M tokens/s. Same tokens as `--no-fastpath`; far addresses, where the dense engine's float64 runs out, are
  checked against the reference interpreter (`tests/test_fused.py`).
- [x] **Direct mount** (`tmk/dma.py`, engine commands `peek` / `poke` / `save`): `user-fs.tmk` is written into the ramfs tables in
  RAM and read back the same way, with no tokens and no size cap below the ramfs itself. 16 KB: 360 s typed -> 1 ms. A
  post-mount checkpoint (`cache/mount-<tag>.ckpt`, tag = base ABI + mounted state) resumes a warm start.
- [x] **CUDA kernel** (`engine/tmk_cuda.cu`, optional `build-out/libtmk_cuda.so`): the same circuit with one GPU thread per batch
  session and all state in VRAM; launches stay near 15 ms because the desktop shares the GPU. `--device auto` uses it only for
  large batches (from about 230 sessions at 12 jobs), since one GPU thread is about 60 times slower than a CPU core. A session
  that outgrows its VRAM window runs again on the CPU.
- [x] First superinstruction: `local.addi` (`local[a] += signed 24-bit constant`, the constant in bytes 0 to 2 and the local in byte 3) replaces
  `local.get; i32.const; i32.add; local.set` (also const first, and sub); `tmk/link.py` fuses the kernel's groups (515 of them, 27,292 to
  25,761 instructions). With `tool.store8` / `tool.store` (a store that writes only inside tool RAM, 0x20000 to 0x3ffff) the machine is 44 wide,
  still 8 layers. Tokens of the cost workloads: shell -17.1 %, compile -12.8 %, tools -7.0 %. `tc` and `tas` use them: `tc` stores with the tool stores (no call, no drop)
  and writes `i++`, `i--`, `i += K`, `i -= K`, `i = i + K` on a local as one `local.addi`; `tas` takes `local.addi I,K`, `tool.store8 0` and `tool.store 0`. Against the machine alone:
  compile -2.3 %, tools -19.8 % (csieve alone 823,362 -> 481,989 tokens, -41.5 %). The verifier is strict (stack balance, the tool ABI, no raw store in a tool built by `tc`).
- [ ] More superinstructions and additive 32-bit word operations (Workstream 2 of #8): each changes the Base ROM, so on its own.

## Milestone 2: Base ROM + TMK2 layers + user-fs overlay ([#7](https://github.com/bmaltais/transformer-microkernel/issues/7), slim) - done (on `main` at `cdb3422`)

- [x] **TMK2 container** (`tmk/layers.py`): 64-byte header (magic, format/ABI version, `layer_type` BASE..PACK, 32-byte
  `base_abi_hash`, `payload_size`, 64-bit BLAKE2b checksum); size bounds-checked before the payload is read, checksum verified
  before it is trusted; atomic temp+fsync+rename writes. `compute_base_abi_hash` = SHA-256 over the ROM program + ksyms + weights.
- [x] **State dir** (`--state-dir [PATH]` / `$TMK_STATE_DIR`, default `$XDG_DATA_HOME/tmk-os/default`): `user-fs.tmk`,
  `user-code.tmk`, `code/` (ROM + spliced user tools), `slots/` (3 rollback generations), `cache/` (boot checkpoints).
  The Base ROM (`build-out/`) is never written in state-dir mode. Opt-in, so existing runs/tests are unchanged.
- [x] **Sparse `user-fs.tmk`**: one address-keyed entry per live path (+ cwd), rewritten atomically on `:sync` / clean exit
  only when it changed; overwrite/delete never grows it (no log, no tombstones). Dump = read-only `ls/stat/cat` (+ `persist` hex)
  turns restored away by the watchdog (0 net context); mount = `mkdir`/`echo`/new `write [-a] file hex` builtin after boot,
  outside history/replay. Hot-swaps in state-dir mode carry the ramfs by dump+mount. Corrupt layer -> newest valid slot.
- [x] **`--boot-checkpoint`**: the checkpoint holds the pristine base boot; user-fs mounts on top and never invalidates or rewrites it.
- [x] **Review fixes (B1-B3)**: mount errors (any output line or record mismatch) fail hot_swap and disable write-back on close; <state>/kernel is refreshed from the repo ROM on a base-ABI mismatch (user builtins kept); mount is refused above MOUNT_BYTE_BUDGET injected bytes (the cockpit stops with one line, nothing is written back); an engine crash during mount quarantines user-fs.tmk and mounts the newest rollback slot.
- [x] **B3 root cause** ([#14](https://github.com/bmaltais/transformer-microkernel/issues/14)): the `output` token did not pop its operand in the interpreter graph, so
  `stack_depth` rose by one per output byte (three per typed byte). Stack slots are looked up by `-depth^2` plus a recency term; past a depth of a few thousand
  a double can no longer hold that term, and a slot returned its previous value (2 KB typed, or 3.6M tokens). Fixed in the graph; sessions now run correctly
  to the engine's 50M-token cap (56 KB typed), and `MOUNT_BYTE_BUDGET` went from 1,200 to 16,000 bytes. `base_abi_hash` now covers the weights, so existing state dirs pick
  the fix up; their spliced tools are re-spliced onto the new ROM.
- [x] **Base-ABI upgrade**: `user-code.tmk` hash != ROM hash -> working kernel reset to the ROM, data mounted unchanged, every
  `/src/*.c` and `/src/builtins/*.c` rebuilt in-weights (`tc` -> `tas` -> gated live splice); failures are reported and skipped,
  the previous `user-code.tmk` stays in `slots/`.
- Limits: the batch ramfs is 32 inodes x 128 KiB (FCAP; see AGENTS.md; a session with a state dir has host files, #42); `write` refuses control bytes other than `\n`/`\t` (files never carry protocol bytes);
  `/src/builtins/*.c` are tc tools added to the ext chain, not replacements of the clang builtins.

## Milestone 3: cockpit ([#10](https://github.com/bmaltais/transformer-microkernel/issues/10))
Design and contracts: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Works: both frontends on one core, the dialect layer, the brain
router with its scorecard, images and files, growing commands through `tc`, two-way UIs and pins, `--net`, cancel with rollback.

Open:
- [ ] Replace a grown command under its own name. Today the first splice of a name wins, so `build` refuses it.
- [ ] A save now takes 1 ms: save after every line instead of keeping `pending.json`, and read the directory tables instead of
  running `ls` for completion.
- [ ] `ls -l` in the kernel itself. Today the host combines the kernel's `ls` and `stat`.

## Scheduler, hardware detection, offload, Windows and macOS ([#17](https://github.com/bmaltais/transformer-microkernel/issues/17)) - in part
Done: hardware probe and overrides, CPU/GPU/remote batch lanes, opt-in offload to a Tailscale machine, the engine on Windows and macOS with the same
hashes as Linux (CI). See "Where it runs" in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

Open:
- Two-tier storage (large files in host folders): needs `policy.tmk` (#15) and `memory.tmk` (#11).
- Background users of the lanes: M5's arenas, sleep passes, voice and vision. Today only `run.py --parallel` goes through the scheduler.
- A background CPU batch still raises the live shell's p95 from 0.5 to 0.9 ms. Pinning the live engine to a core of its own measured 0.55.
- The CUDA backend on Windows; building weights and growing tools on Windows and macOS.

## Milestones 4-5 ([#11](https://github.com/bmaltais/transformer-microkernel/issues/11), [#12](https://github.com/bmaltais/transformer-microkernel/issues/12))
M4: continual memory, reflex and consolidation layers. M5: autonomous self-evolution and packs. See docs/ARCHITECTURE.md.

### M4 status ([#11](https://github.com/bmaltais/transformer-microkernel/issues/11))
Done: the shared associative layer (`tmk/assoc.py`: hashed features, hard-attention read, delta-rule write with surprise, half-life decay,
eviction, `TMK2` file with quarantine and rollback slots), `reflex.tmk` (a line answered the same way three times is run without a
brain; folder-aware; never a destructive command; probation after a Base ROM change or any change of the facts), `memory.tmk` (facts the
user said, overwrite in place, selective forgetting on an exact hit that erases files first and memory last and also scrubs rollback
copies, damaged copies, the learned lines that share a word and the cockpit's history), cockpit routing dialect -> reflex -> memory ->
brain (a line that answers a brain's question skips the layers), a `remember` action a brain may use only for words the user typed in
that turn, telemetry (`reflexes`, `reflex_hits`, `brain_calls`, `memories`) and the
tests of each acceptance criterion (`tests/test_reflex_memory.py`: a reflex hit equals the brain-routed turn; base files and `post` unchanged).
The lookup runs on the host, not in the engine (reasons in docs/ARCHITECTURE.md, "Reflexes and memory").
Open:
- [x] `trace.tmk` and sleep consolidation into the layers (M5, below); `context.tmk` stays separate.
- [ ] Encryption at rest of `memory.tmk` ([#15](https://github.com/bmaltais/transformer-microkernel/issues/15)). Egress scrubbing of remembered facts is done.
- [ ] Parameterised reflexes ("first N lines of F"); today a reflex replays fixed commands and can be stale when a folder changed.
- [ ] A forget cannot reach text a brain already received, pinned UIs, kernel files and notes that hold the fact, or SSD blocks.
- [ ] Arrow-style routing between several layers by a score, and a LoRA-Flow gate, are not needed with one hard-attention read per layer; revisit with M5 packs.
- [ ] `vision.tmk` into the memory's latent space.

### M5 status ([#12](https://github.com/bmaltais/transformer-microkernel/issues/12))
Done: `trace.tmk` (typed turns, no outputs, forgettable); sleep (`:sleep`, `--sleep MINUTES`: a third answer for reflexes, facts quoted from typed lines,
a check from the files, never blocks a typed line); `Runtime.swap_tools` and copies of the state; the arena (`:evolve NAME`, `:evolve NAME TASK -- CMD => OUTPUT -- CMD => OUTPUT`,
`cat /sys/evolution.json`, `:devolve`) with `evo.tmk`; the pseudocode compiler in Tiny C (`packs/pseudo/pseudo.c`, `:compile NAME FILE`, 0 brain tokens);
using packs (`:pack add|list|remove`, example `packs/textkit`).
Open:
- [ ] Evolution without a typed command, and evolving a tool that has no kept source: refused on purpose.
- [ ] A signature or tripwire for candidates (`security.tmk`, #15); today the gate is `tc`, `tas`, the dry run, POST and the user's own cases.
- [ ] Doc-to-LoRA style weight deltas: not possible here (no gradient path through the associative layers).
- [ ] Encryption of `trace.tmk` and `evo.tmk`; sleep with a local model on the idle 3090.

### M6 status ([#27](https://github.com/bmaltais/transformer-microkernel/issues/27))
Done: `ui.tmk` (the apps, the function keys, the layout, what opens at start) and `style.tmk` (theme, font, density, window tokens), both `PACK` layers with a
rollback copy per change, undo (`:undo-ui`), quarantine of a damaged file and a poll for a file changed by hand; apps as data (`tmk/apps.py`, a bounded total expression language in
the app engine (the `app` builtin, `kernel/builtins/app.c`), `display`, `meters` and `buttons` blocks) with three that ship (`calc`, `sysmon`, `telemetry`); read-only data for them (`tmk/sources.py`: `host.*`, `tmk.*`); the
`Desktop` shared by both frontends (windows, a clock for the apps, quiet reads through `Cockpit.peek`, trust of a window); windows in the
terminal (panes, the Apps panel, the key bar from `ui.tmk`) and in the browser (windows, dock, launcher, settings, a desktop layout); the actions `app open_app`
for a brain, on a typed line only; the typed lines `:app :close :undo-ui` (an app is removed by `rm -r /sys/ui/NAME`), and the files `/etc/keys/KEY`, `/etc/style/KEY` and `/etc/desk/{layout,autostart}` (written by a line, applied after it).
The brain as a service apps are clients of ([#68](https://github.com/bmaltais/transformer-microkernel/issues/68), `tmk/brainservice.py`): requests from any handler that run beside the user's turns, replies and failures as handlers, the `open`, `every` and `when` triggers, `hosts` per app, `:requests stop`, `/sys/requests.json`, a mark on a window that has requests out, and `examples/apps/weather`.
Open:
- [ ] Window positions are not kept across restarts (the browser keeps them for the tab, the terminal in memory).
- [ ] `ui.tmk` and `style.tmk` are not encrypted at rest, and there is no way to share an app as a pack yet.
- [ ] Apps are tried (`trial`) on sample data only; an app that is wrong on real data shows its error in its window and nothing else.
- [ ] The terminal draws no `html` or `image` block.
- [ ] `voice.tmk`, `vision.tmk`, `bridge.tmk` and `forge.tmk` stay planned.

### Planned TMK2 layers & modality packs ([#15](https://github.com/bmaltais/transformer-microkernel/issues/15))
The foundation is done; the rest is planned. Details and security invariants: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#planned-tmk2-layers--modality-packs).

Done:
- [x] Manifest in every layer of the state dir, with one writer that refuses a description that does not match; `explain NAME`, the fact /sys/layers.json and the app `layers` (9c: the panels became apps).
- [x] `security.tmk`: secrets hidden on the way to a brain and put back here, trust levels and web labels, held actions with `:approve`.
- [x] `policy.tmk`: `dev`, `strict`, `offline` and custom profiles for file scopes, hosts, builds, turn tokens and daily brain calls.
- [x] Private layers flagged non-exportable; pack export from declared sources only; import as read-only data with no grants.

Open:
- [ ] Signed packs; running a pack's tools in a sandbox (M5).
- [ ] Encryption at rest of the personal layers, and zeroization.
- [ ] The tripwire that referees `evo.tmk` candidates (M5).
- [ ] `context.tmk` and the modality packs (`trace.tmk` is done: M5).

Plan:

- Core / governance & runtime: `security.tmk` (security & privacy gate right above `base.tmk`), `policy.tmk`
  (`strict` / `dev` / `offline` capability profiles), `context.tmk` (short-TTL world state), `trace.tmk` (episodic log for sleep distillation).
- Typed `PACK` subtypes: `voice.tmk`, `vision.tmk`, `bridge.tmk`, `forge.tmk` (`ui.tmk` and `style.tmk` are done: M6).
- **M3 (#10)**: design the cockpit and multi-brain router behind the `security.tmk` boundary. Remote brains and `--net`
  go through egress scrubbing, and inputs carry provenance/trust tags (done). `policy.tmk` profiles govern filesystem, network and
  spend caps for cockpit actions. `style.tmk` shapes the cockpit/canvas (done: M6), and `bridge.tmk` holds host-tool adapters.
- **M4 (#11)**: `reflex.tmk` / `memory.tmk` consolidation reads `trace.tmk` (open; the layers themselves are done). `context.tmk` stays
  separate from `memory.tmk`. Untrusted inputs are never written into memory or reflexes (done). `memory.tmk` and `trace.tmk` are
  encrypted at rest (open).
  `vision.tmk` maps images into `memory.tmk`'s latent space.
- **M5 (#12)**: the `security.tmk` tripwire referees `evo.tmk` candidates (kills/rolls back exfiltration, permission widening,
  out-of-bounds drift). `packs/*.tmk`, including the modality packs, are signed and capability-scoped. Sleep passes distill
  and then prune `trace.tmk`.

## Phase 4 ([#3](https://github.com/bmaltais/transformer-microkernel/issues/3))
A plain-English TUI and app builder on top of the live shell and the evolution loop.

## Longitudinal benchmark
`bench/phase_bench.py --phase <tag>` runs a fixed scenario in an isolated temp copy: boot, basic
commands, grow `rev` and `uniq`, optimize `rev`, hot-swap replay, then session save and restore.
It appends one dated record (git SHA, phase tag, timings, tokens and weight footprint) to
`bench/results.jsonl`. Run it at the end of every phase to track progress over time.
