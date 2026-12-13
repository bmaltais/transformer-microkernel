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
| `user-fs.tmk` | USER_FS=1 | M2 | Sparse, address-keyed ramfs table (one entry per live path, plus cwd), and the cockpit's documents (pins, notes), which are never mounted. Rewritten atomically from the live table on `:sync` and on clean exit. Written straight into the ramfs tables after the base boot checkpoint (`tmk/dma.py`; typed into the shell only if the ramfs cannot hold it as is). A failed mount disables write-back. A layer that crashes the engine is quarantined, and the newest rollback slot is mounted. |
| `user-code.tmk` | USER_CODE=2 | M2 | Metadata for user tools compiled in-weights from `/src/*.c` and `/src/builtins/*.c` (`tc` -> `tas` -> splice), stamped with `base_abi_hash`. On a mismatch the working kernel and `<state>/kernel` are reset to the new ROM (user builtins kept) and the sources are rebuilt. |
| `reflex.tmk` | REFLEX=3 | planned (M4) | Fast learned intent -> action reflexes in disjoint residual slots. |
| `memory.tmk` | MEMORY=4 | planned (M4) | Continual side memory (episodic facts, `/etc/memory` consolidation). |
| `evo.tmk` | EVO=5 | planned (M5) | Self-evolution lineage: candidates, fitness, promotions. |
| `packs/*.tmk` | PACK=6 | planned (M5) | Shareable skill / tool packs, routed on demand. |

State dir (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`): `user-fs.tmk`, `user-code.tmk`, `code/` (working
kernel = ROM + spliced user tools), `kernel/` (sources for clang grows), `slots/` (rollback), `cache/` (boot checkpoints).

## Where it runs ([#17](https://github.com/bmaltais/transformer-microkernel/issues/17))
**Hardware.** `tmk/hardware.py` asks the engine (`tmk_engine --probe`: 3 ms, 0.4 s with the GPU) and the standard library what the machine has:
the SIMD the engine was built for and the CPU has, usable and physical cores, RAM, a usable CUDA device. It also holds the process-wide choice
that every engine start reads through `engine_args()`. `run.py --hardware` prints it and what will run where.

| Work | Where, with no flags |
|---|---|
| live shell, cockpit, gates | CPU, always: one GPU thread is about 60 times slower than a core |
| batch sessions | GPU from 40 + 20 x jobs sessions when it is usable, else CPU; a GPU that fails hands its sessions to the CPU |
| background evolution (`--evolve-workers`) | CPU, at a lowered priority, off one physical core (Linux) |

`--cpu` never opens CUDA (no VRAM is taken), `--cuda` sends every batch to the GPU, `--no-fastpath` is the dense oracle. They hold in every mode.

**Scheduler.** `tmk/scheduler.py` has one lane per resource (cpu, cuda, remote), each a thread with a priority queue, so a CPU, a GPU and a remote
batch run at once and none blocks a live shell. `submit()` queues a background batch and returns a Future of `(results, info)`; `run()` is the
foreground path (caller's thread, normal priority, every core). `place()` is the whole placement rule and a pure function. `info["lane"]`,
`info["model"]["device"]` and `info["fallback"]` say what happened. Only `run.py --parallel` uses it today; M5's arenas and "sleep" passes are meant to.
Live-shell round trip on a Ryzen 5600X and RTX 3090 (`bench/latency_bench.py`): idle 0.47 ms median and 0.50 ms p95; during a GPU batch 0.48 and
0.56; during a background CPU batch 0.54 and 0.89.

**Offload** (`tmk/offload.py`, opt-in). `run.py --parallel --offload HOST|auto` sends the batch to another machine; `$TMK_OFFLOAD` only offers one,
for batches big enough for a GPU when none is free here, and contacts nobody before that. The transport is the OpenSSH client in batch mode:
Tailscale gives the network and names, ssh the authentication; there is no daemon, port or new dependency (run `ssh HOST` once by hand so the
host key is known). The peer needs `sh`, `tar`, `gzip` and a C++ compiler, and `nvcc` for its GPU. One batch is one ssh call. The client ships engine
sources, circuit and weights (about 1 MB) and the peer builds them into `~/.cache/tmk-os`, so the first call takes about 7 s and later ones add 0.1
to 0.2 s. The reply is not trusted: bounded sizes, expected archive members only, job lines that match the batch, the local circuit hash. Any failure
runs the batch here. `auto` asks `tailscale status` for your own online Linux and macOS machines and takes the first with a GPU and a compiler.
A peer that gets `nvcc` later keeps its CPU-only engine until `~/.cache/tmk-os/engine-*` is removed.

**Platforms.** The same source builds on Linux (g++), macOS arm64 (clang++) and Windows x86_64 (MinGW-w64 g++ under MSYS2, one self-contained exe) with
`sh engine/build.sh build-out`. Every OS call is in `engine/platform.h`, the host's in `tmk/hostos.py`. Windows does not overcommit memory, so ranges
are reserved and committed on first touch; cancel is CTRL_BREAK there and SIGUSR1 elsewhere. CUDA is not built on Windows. Weights and circuit are made
on Linux: Windows and macOS are tested with a Linux-built `build-out/`, and need only Python for the batch runner and the live shell on a state dir.

Not done: files in host folders behind virtual mounts (goal 4's second tier) need `policy.tmk` (#15) and `memory.tmk` (#11).

## Cockpit (M3, [#10](https://github.com/bmaltais/transformer-microkernel/issues/10))

```
 --tui (tmk/tui.py)      --ui (tmk/webui.py + tmk/web/)
            \              /
             Cockpit (tmk/cockpit.py)         one per process; owns the turn, the events, the history, the pins
            /      |       \        \
   dialect.py  brains.py  runtime.py  net.py  store.py
   (what did   (who       (live weights,(curl, (documents)
    they type)  answers)   tc/tas/POST)  opt-in)
```

A **turn** is one prompt line. Local weights get the first try, a brain only sees what they cannot do:

1. `dialect.interpret(line, known)` gives an `Intent`. Exact and translated commands go to the runtime.
2. Anything else goes to the `Router`, which picks a brain for the task type. The brain answers with one JSON object
   (`tmk/actions.py`). Nothing else it says is executed.
   With `"more": true` it is asked again (at most `ROUNDS` = 3 times) once the results of its actions are known.
3. The cockpit runs the validated actions. A verifier failure (bad JSON, unknown command, `tc` error, failed POST) is sent
   back to the same brain (at most `REPAIRS` = 2 times), then the next brain gets the task.
4. The outcome goes to the scorecard.

### Events
Both frontends only render events. An event is a JSON-able dict with `id` (increasing), `turn` and `type`:

| type | fields |
|---|---|
| `input` | `text`, `attachments` (names), `app` (true when a mini-app sent it) |
| `output` | `text`, `cmd`, `tokens`, `seconds` |
| `say` | `text`, `brain` |
| `ui` | `ui` (id), `payload`, `pinned` (name or null), `view` (set when it repeats text just printed: the canvas keeps one per view, the terminal skips it) |
| `status` | `text` (progress: "asking claude", "compiling roll") |
| `error` | `text` |
| `done` | `ok`, `cancelled`, `seconds` |

### `Cockpit` (tmk/cockpit.py)
```python
class Busy(RuntimeError)                               # a turn is already running
Cockpit(runtime, router, store, net=None)              # collaborators are passed in; tests pass fakes
open_cockpit(opts) -> Cockpit                          # builds the real ones from run.py options
.subscribe(fn) -> unsubscribe                          # fn(event), called from the turn's thread
.events(since=0) -> list[dict]                         # the last 500 events
.submit(line, attachments=()) -> dict                  # blocks; returns the turn's `done` event; raises Busy
.ui_event(ui, block, event=None, values={}) -> dict    # a declared callback fires; same return; UIError if not declared
.cancel() -> bool                                      # any thread; False when idle
.history -> list[str]                                  # persisted in /sys/history.json (last 2000)
.complete(text) -> list[str]                           # candidates for the last word of text
.telemetry() -> dict                                   # Runtime.stats() plus busy, brain, net
.layers() -> dict                                      # {"layers": [{"name", "type", "bytes"}], "tools": [names]}
.pins() -> list[str]; .pin(ui, name); .open_pin(name) -> dict; .unpin(name)   # /ui/<name>.json
.close()                                               # saves; both frontends show "saving..." meanwhile
```
Documents go through `open_store(state)` (`tmk/store.py`): `/ui/...` and `/memory/...` live in `user-fs.tmk`, next to the files and
never mounted; `/sys/...` (history, scorecard) is rewritten every turn and stays in `<state>/cockpit`.

### What the frontends share: `Metrics` (tmk/metrics.py) and `Theme` (tmk/theme.py)
Neither is part of a turn. A frontend that does not use them loses its stats panel or its colours, nothing else.
- `Metrics(cockpit).snapshot()` counts from the events, one object per frontend: turns by kind, tokens and tok/s per turn, latency per
  command. A turn is `brain` when a brain was asked (a `status` with `working`), `local` when only the kernel printed, `other` for
  `:meta` lines, `curl` and refused lines; the local share leaves `other` out. A turn's tokens are the larger of what its events
  say and what the context grew by, since a build reports none.
- `theme.Watcher().poll()` reads `~/.local/state/omarchy/current/`. The files are the user's, so only `#rrggbb` colours, a plain font name
  and a size of 5 to 40 points get through, and `Theme.ink` corrects a text colour with less than 4.5:1 contrast. The terminal uses
  `ink` (its font is the terminal's own); the web page loads it as `/theme.css`, after `style.css`.
- The function keys of `--tui` are one table in `tmk/tui.py`; the panels are drawn by `tmk/panels.py`.

### `Runtime` (tmk/runtime.py)
The live weights, on the state dir of Milestone 2.
```python
Runtime(state_dir, threads=1, turn_max_tokens=35_000_000, turn_timeout_ms=0)
.run(cmd) -> dict                     # {"text", "tokens", "seconds", "missing": [names], "aborted": str | None}
.details(path=".") -> list[dict]      # [{"name", "type": "dir"|"file", "size"}] from the kernel's own ls + stat
.write_file(path, text)               # ramfs, through echo lines (about 1000 tokens a byte); ValueError over 1023 bytes or not printable ASCII
.build(name, source) -> dict          # tc -> tas -> verifier -> dry run -> POST -> live splice: {"ok", "stage": "name"|"write"|"tc"|"tas"|"post"|"done", "error", "post", "aborted"}
.state                                # the userfs.StateDir
.tools() -> set[str]                  # grown tools only
.commands() -> set[str]               # everything the kernel can dispatch now, grown tools included
.paths(prefix) -> list[str]           # for Tab completion, from a cached listing (never runs the kernel mid-keystroke)
.cancel() -> bool                     # aborts the running kernel turn; its state is rolled back
.notes -> list[str]                   # what the user should know (a damaged or set-aside file, a moved tool, re-run lines)
.stats() -> dict                      # tok_s, context_tokens, instructions, tools, weights_mb, post, refreshes, engine_mb (None off Linux),
                                      # dma_reads, dma_read_bytes, dma_writes, dma_write_bytes (this process, tmk/dma.py)
.layers() -> list[dict]               # the Base ROM and every *.tmk of the state dir; type from the 64-byte header
.close()
```
- A cancelled turn reports `aborted: "cancelled"` (`run`, `build`) or raises (`details`). `write_file` cannot be cancelled: its lines
  run to the end, so a cancel never leaves half a file. A missing path raises `FileNotFoundError`; a state dir in use raises
  `StateLocked`; a saved `user-fs.tmk` too big to mount raises `MountTooBig`; a line over 511 bytes raises `ValueError`.
- **One way in.** Opening, refreshing a long session and replacing a dead engine are the same step: boot, mount `user-fs.tmk`,
  re-run the pending lines. A refresh syncs first.
- **Nothing is lost between syncs.** Every state-changing line goes to `<state>/pending.json` before its answer is shown. The file
  carries the tag of the saved files it ran on (`UserFS.tag`), so after a kill in the middle of a sync the lines are dropped
  instead of run twice. Lines that stop the engine are set aside in `pending.json.failed`, and so are lines dropped because a damaged
  `user-fs.tmk` was replaced by an older slot (a second one gets a unique name; nothing is overwritten). The tag is read from the
  saved file at open, never from a dump a hot swap made.
- **A kill or Ctrl+C at any instant loses nothing acknowledged.** A line that was interrupted in the middle leaves the engine out of
  step, so `LiveShell.dead` (process ended or interrupted) is true, it is asked nothing more, and `close()` only kills it. The
  next operation opens a new engine and the pending lines bring the session back. A scan the watchdog aborts after a line that ran
  does not undo that line: the old completion cache stays.
- **Too big to load.** Files are written straight into the ramfs tables, with no size limit. Only a layer that route cannot
  represent is typed in, and that is capped by `MOUNT_BYTE_BUDGET`: over it the open raises `MountTooBig` and the file is left as
  it is.
- **The console saves after every line** that changes files, and reopens from them when the engine reaches its token limit. A layer that
  did not load completely is never written back, by anyone.
- **The console shares the lock.** `--interactive` with a state dir takes the same `runtime.lock`, and stops with one line when
  `pending.json` holds lines of the cockpit that still match the saved files: open the cockpit once to recover them.
- **An interrupted splice is undone.** `<state>/splicing` exists while the files of `code/` are replaced. When it is found at
  open, `code/` is rebuilt from the Base ROM and the journal, and the marker is removed only when the tools are rebuilt.
- **Limits keep a session under the engine's token limit.** The Runtime's engine runs with `--max-gen` 200M (`ENGINE_MAX_GEN`; a
  `LiveShell` that is not given one keeps the engine's 50M), and no count goes past `SESSION_TOKENS` (199M). The session refreshes
  after 15M tokens of growth (0.1 s). A user command may add 35M (`HARD_TOKENS`, half a second): a loop that never ends is cut there
  and rolled back. The `tc` turn and the `tas` turn of a build get 150M each (`BUILD_TURN_TOKENS`); before a build starts, `_refresh`
  asks whether its estimate (`BUILD_FIXED_TOKENS` + `BUILD_BYTE_TOKENS` per source byte) fits in what is left, and opens a new session
  if not (the estimate stops at `BUILD_MAX_TOKENS`, 150M, because `tc`'s output limit ends a larger program first). A step that goes over its budget is
  rolled back, and the result says which step, how many tokens, and that nothing was changed. Memory follows the tokens used, about
  6 MB per million on the compiled circuit (a 111M token session measured 744 MB, peak 988 MB).
- A grown name cannot be replaced yet: the first splice of a name wins in the dispatch chain, so `build` refuses it.

### Tools grown in Tiny C
`Runtime.build` writes the source into the ramfs tables (`dma`, no tokens, no line limit), then runs three kernel turns that are not
part of the session's replay log: `tc` (C to `tas` text, `kernel/builtins/tc.c`), `tas` (text to a frame, `kernel/builtins/tas.c`), and
`EvolvingShell.splice_frame`: the verifier (`tmk/tas.py`, `tmk/splice.py`), the dry run, POST on the live engine and the splice into the
running weights. The dry run starts the new tool once, with no arguments and no input, in a batch engine that boots the spliced weights,
then compares the ramfs with the live one and runs `post <nonce>`: a tool that does not end, prints control bytes or changes the ramfs
is refused with a reason. A scratch file is always removed.

Memory map of the kernel (`kernel/microkernel.c`, all fixed addresses, the whole map ends below 8 MiB so every load and store immediate
stays under 2^16 for the compiled circuit): tool RAM at `0x20000` (128 KiB, a frozen ABI address), `iobuf`, two `pbuf` pipe buffers, the
`tc` output buffer and tables, the `tas` tables, and `fdata[32][FCAP]` last, low inodes first. FCAP and PIPECAP are 128 KiB.

**A compiled tool can store only in tool RAM.** `tc` never emits a raw store: every write goes through the exported `tmk_sb` or `tmk_sw`,
which write when the address is inside tool RAM and do nothing otherwise. A wild pointer, an index past an array, a write into `argv` or
into the kernel's tables therefore changes nothing outside the tool. Loads are not checked (a tool can read kernel memory, and
cannot write it). Tool RAM is zeroed at each start. Limits: a source file of up to 128 KiB, of which 24 KB (dense) to 34 KB (ordinary) of code, since `tc` writes at most 128 KiB of assembly,
1000 functions and globals, 16384 `tas` instructions, 4096 labels, a program under 2^17 instructions in all. Cost of a build:
`tc` and `tas` together 2700 to 4050 tokens per byte of code. An old tool (one function, no arguments) builds as it
did, and a state dir made by the build before #23 keeps its files, built tools and `/src` tools on the new kernel
(`tests/test_tc_tools.py`, `tests/fixtures/old_state`).

### `dialect` (tmk/dialect.py)
```python
@dataclass(frozen=True) class Intent: kind: str; text: str = ""; source: str = "native"
interpret(line, known) -> Intent
# kind: "run" (text = kernel line) | "details" (text = path) | "fetch" (text = curl arguments) | "ask" (text = prompt)
# source: "native" | "bash" | "powershell" | "english" | "forced"
```
`!cmd` always goes to the kernel, `?text` always goes to a brain.

### `brains` (tmk/brains.py)
```python
@dataclass(frozen=True) class Attachment: name: str; mime: str; data: bytes
class BrainError(RuntimeError)                         # message never contains a secret
class Brain: name, vision: bool, cost: float;  ask(system, prompt, attachments=(), cancel=None) -> str
load_brains(path=None) -> list[Brain]                  # TOML registry; without one: claude -p when it is on PATH
classify_task(text, attachments=()) -> str             # "vision" | "build" | "ui" | "command"
class Router(brains, store, rng=None)
.rank(task, vision=False) -> list[Brain]               # best first; [] when none can take it
.record(brain, task, ok, seconds, why="")              # persisted in /sys/scorecard.json
.correct_last()                                        # the user retried or corrected: the last pass becomes a fail
.scores() -> list[dict]
```

### `net` (tmk/net.py)
`--net` is off by default. `Net(allow=())`, `.fetch(url) -> Response(status, type, body, truncated)`, `NetError`. Caps: 256 KB,
15 s, 3 redirects, GET only. Addresses that are not public are refused unless the host is on the allowlist. A brain may
only fetch hosts on the allowlist; a typed `curl` may fetch any public host.

### Trust
- A brain has no tools and no shell. Its whole reach is the action list, inside the kernel's ramfs.
- New code passes `tc`, the `tas` verifier, the dry-run gate and POST before it stays. `tas` checks structure, not memory
  safety; a tool compiled by `tc` is held in its 128 KiB of tool RAM because `tc` stores only through `tmk_sb`/`tmk_sw` (see Tools grown
  in Tiny C). Hand-written `tas` is trusted code inside the kernel, not a sandbox.
- A UI can only fire callbacks its payload declared. Values that go into a command may not hold shell metacharacters.
- A tool draws a UI by printing a `UI1 {json}` line. It only counts when the last stage of the line is a grown tool; what `cat` or
  `curl` prints is somebody else's text and stays text.
- `html` blocks run in a sandboxed iframe with no network and no access to the page. Two policies hold together: the frame's own CSP
  blocks requests, and the page's `frame-src 'self'` stops the frame from carrying data out by navigating. CSP does not cover
  WebRTC in Chromium, so `FRAME_HEAD` removes `RTCPeerConnection` before the block's code runs.
- A call from an `html` block only fires with a recent click or key press inside that frame, never at load or on a replay. Its `ask`
  text reaches a brain as data, not as the user's request.
- The web UI's URL holds the token, so it is never a cockpit event: brains see events.
- `--ui` listens on loopback and needs the token printed at start; it checks `Host` and `Origin`.

### Where `security.tmk` and `policy.tmk` will sit
They are planned ([#15](https://github.com/bmaltais/transformer-microkernel/issues/15)); nothing scrubs secrets from a prompt today. Each crossing already has
one place to put the gate:

| Crossing | The one place | Today |
|---|---|---|
| To a brain | `Cockpit._attempt` -> `brain.ask` | sends what the prompt builder collected; attachments go to the brain you configured |
| From a brain | `actions.parse_reply` | fixed action list, strict validation |
| To and from the web | `Net.fetch` | off by default; public addresses only; allowlist for brains |
| Outside text into a prompt | `[data:...]` blocks in `Cockpit._prompt` | marked as data; no trust tags yet |
| Outside text into commands | `resolve_callback`, `Cockpit._show` | declared callbacks only |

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
