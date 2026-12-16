# Architecture: the layered TMK2 OS

## Execution
`kernel/microkernel.c` + builtins -> wasm32 -> lowered program -> FFN weights (template-MILP Futamura bake) ->
`engine/tmk_engine` runs it one token per instruction step, using hard attention (convex-hull / exact vector heads)
over the KV history as memory. At build time `tmk/fuse.py` compiles those weights, all but the program ROM, to integer code
with the same tokens (`engine/fused.h`); the engine uses it when the weights' hash matches. The live shell keeps one engine process. Host lines are injected at wait_input
points; there is no replay. Tools are added by **zero-replay live splices**: new knot neurons plus a branch in the
ext chain. Each splice is checked by the `post` self-test under the per-turn watchdog and rolled back on failure.

The machine has 37 operations besides the two globals the lowering removes (`vendor/transformer-vm/transformer_vm/wasm/interpreter.py`; width 44, 8
layers). Three are ours: `local.addi` (`local[a] += signed 24-bit constant`; the constant in bytes 0 to 2 of the immediate and the local in byte 3),
which `tmk/link.py` puts in place of every `local.get a; i32.const k; i32.add; local.set a` of the kernel (never across a jump target or an entry point),
and `tool.store8` / `tool.store`, which write each byte only when its address is in `0x20000` to `0x3ffff`. The range check compares the very key that is
written, so the address, its sign and the immediate cannot get around it; it only ever turns a write off. A block that never runs, in front of
`ext_dispatch`, holds the operations the kernel does not use, so that the base ROM has each opcode once.

## Layers
Every persistent artifact is a `TMK2` file (`tmk/layers.py`). The 64-byte header holds: magic, format/ABI version,
`layer_type`, `base_abi_hash` (hash of the ROM the layer was built against), payload size and checksum. Loads are
bounds-checked. Writes go through temp file + fsync + rename, and the previous generation is kept in `slots/`.

**Manifest.** A layer says what it is. With `FLAG_MANIFEST` the payload starts with a JSON block (`tmk/manifest.py`): a one or two sentence
`summary`, `capabilities` (kind, name, a one-line usage example), `generation`, and a `changelog` (who, when, why). `manifest.commit()` is the
only writer of a layer in the state dir. It refuses a write whose body changed and whose manifest did not, or whose capabilities are not
exactly what the body holds, so the description cannot drift from the content. `explain NAME`, `run.py --layers`, the fact /sys/layers.json (the app `layers`) and
`--explain NAME` read these blocks (`tmk/introspect.py`) with no engine and no brain, and a brain gets one line per layer in its prompt.
A layer written before this format is still read, and gets its manifest at its next save. A build older than this format cannot read a layer
that has one: it sets the file aside (nothing is lost).

Two more header flags: `FLAG_PRIVATE` (forced on `user-fs`, `reflex`, `memory`, `evo`, `history`, `context`, `trace`: never exported) and
`FLAG_READ_ONLY` (`security.tmk`, packs).

| Layer | Type | Status | Content |
|---|---|---|---|
| `base.tmk` (Base ROM) | BASE=0 | M2 | Immutable kernel + core builtins (`sh ls cat write rm post tc tas persist` ...), built from the repo (`build-out/`). Updated only by `git pull` + `./build.sh`. |
| `security.tmk` | SECURITY=7 | #15 | The security rules of this build, to read: trust levels, what each effect needs, what counts as a secret. Mode 0444. The rules in force are the code's: a changed file changes nothing and is set aside. |
| `policy.tmk` | POLICY=8 | #15 | The profile that limits brains: `dev` (the default when there is no file), `strict`, `offline` or your own. Damaged = `strict`. |
| `user-fs.tmk` | USER_FS=1 | M2 | Sparse, address-keyed ramfs table (one entry per live path, plus cwd), and the cockpit's documents (pins, notes), which are never mounted. Rewritten atomically from the live table on `:sync` and on clean exit. Read at open into the host VFS (`tmk/vfs.py`), which the engine reaches through its host-call stop; big files stay chunks in `blobs/` until read. An entry that did not load completely disables write-back. |
| `user-code.tmk` | USER_CODE=2 | M2 | Metadata for user tools compiled in-weights from `/src/*.c` and `/src/builtins/*.c` (`tc` -> `tas` -> splice), stamped with `base_abi_hash`. On a mismatch the working kernel and `<state>/kernel` are reset to the new ROM (user builtins kept) and the sources are rebuilt. |
| `reflex.tmk` | REFLEX=3 | M4 | Lines a brain answered with the same run commands three times: the next time the cockpit runs those commands itself, with no brain call. 256 slots. |
| `memory.tmk` | MEMORY=4 | M4 | Short facts the user asked to be remembered ("my editor is vim"), overwritten in place, forgettable on request. 2048 slots, 2000 characters each. Sleep adds facts from `trace.tmk` (M5). |
| `net.tmk` | PACK=6, subtype `net` | #47 | The hosts the user kept for a brain's fetches (`:net-allow HOST --save`, or the answer `always`; 64 at most, each with whether it may reach this machine's own network) and the log of those changes (50). Canonical JSON, mode 0600, no rollback slot (an allowlist that came back from one could bring back a host the user denied: `:net-deny` is the undo), a damaged file is deleted and nothing is allowed. The manifest is constant text, never a host. Offers `:net-allow`, `:net-deny`, `:net`. |
| `trace.tmk` | TRACE=10 | M5 | One record per typed line that ran or was answered: line, folder, commands, brain (the last one asked), `tried` (the brains asked, in order, only when more than one), ok, corrected (set by "no, wrong" or a retry only when the last brain turn was recorded), trust, slept, and `tokens` (the kernel tokens each command cost, one number per command, only for lines that ran after the key existed: `trace.spent` adds up uses and tokens per grown tool from the records that count as evidence, trust MODEL or more). No outputs. At most 500. No rollback slot (a forget has one file to clean). Mode 0600. Offers `:sleep`. |
| `evo.tmk` | EVO=5 | M5 | The lineage of evolution rounds: per candidate brain, digest, tokens and verdict. No task, example, source or change number: `:devolve` finds the change in `history.tmk`. Offers `cat /sys/evolution.json` and `:devolve NAME`. |
| `history.tmk` | HISTORY=11 | #85 | Every self-change (200 at most): of the grown tools, and of the live layers `ui.tmk`, `style.tmk`, `components.tmk` and `skills.tmk` (`layer`: "" for the tools, else the file). For a tool change: number, time, who (`user`, `brain:NAME`, `host`), why, which tools, renames, whether web text shaped what came in, whether it was taken back, and the digests of the journal before it. Also `head` (the journal as the history knows it), the journal lines an undo puts back (as text, so the file comes back with the same bytes; 3 MB at most, the oldest change goes first) and the change in flight. For a layer change: the digest of the layer's payload before it, and `layers`, the digest of each layer now; the payloads a change needs to go back and each layer as it is now (a damaged layer file comes back from it) are kept as text too. A tool's source may hold a value typed into a request, so the file is private and never exported. Rollback slot once per session. Offers `:undo` and `cat /sys/changes.json`. |
| `ui.tmk` | PACK=6, subtype `ui` | #27 (M6) | What the cockpit shows: the apps (each a definition, with who made it and whether web text shaped it), the function keys, the layout of the page and what opens at start. Canonical JSON, mode 0600, every change recorded in `history.tmk` (#85; a rollback slot once per session, for damage only), offers `:app NAME` per app and `echo TARGET > /etc/keys/KEY` per mapped key. |
| `style.tmk` | PACK=6, subtype `style` | #27 (M6) | How the cockpit looks: the theme (a name, or `auto` for the Omarchy one), the font, the density, the window tokens. Canonical JSON, mode 0600, every change recorded in `history.tmk` (#85; a rollback slot once per session, for damage only), offers `echo VALUE > /etc/style/KEY` per thing that is set. |
| `skills.tmk` | PACK=6, subtype `skills` | skills layer | Know-how a brain gets only when a request needs it: the user's own skills (name, `when`, `text`, reference files, who wrote it) and the names of skills turned off. The skills that ship are folders of `packs/skills/` read from there, never copied in. Canonical JSON, mode 0600, every change recorded in `history.tmk` (#85; a rollback slot once per session, for damage only), offers `cat /skills/NAME/skill.md` per own skill and `rm /skills/NAME/off` per skill turned off. The cockpit adds one line per skill that is on to every request, the whole text of one whose `when` shares words with the request, and shows them as files under `/skills` that a line may write (`osfiles.py`). |
| `components.tmk` | PACK=6, subtype `components` | roadmap 2a | The named elements of the look that every app face uses: the user's own elements (name, `use`, CSS, optional JS and example, who wrote it) and the names turned off. The elements that ship are folders of `packs/components/` read from there, never copied in; `tokens` and `base` first. Canonical JSON, mode 0600, every change recorded in `history.tmk` (#85; a rollback slot once per session, for damage only), offers `cat /components/NAME/element.css` per own element and `rm /components/NAME/off` per element turned off. Shown as files under `/components` that a line may write (`osfiles.py`). |
| `packs/*.tmk` | PACK=6 | container: #15; use: M5 | Shareable tool packs: source and texts, read-only. Their tools are built only by a typed `:pack add NAME`, after the sources were shown. Not signed. |

State dir (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`): `user-fs.tmk`, `user-code.tmk`, `reflex.tmk`, `memory.tmk`, `trace.tmk`, `evo.tmk`, `history.tmk`, `ui.tmk`, `style.tmk`, `skills.tmk`, `components.tmk`, `code/` (working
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

Not done: files in host folders behind virtual mounts (goal 4's second tier) need `policy.tmk` (#15) and `memory.tmk` (#11); the seam for them is `VFS.mount(path, node)` (see Files, below).

## Cockpit (M3, [#10](https://github.com/bmaltais/transformer-microkernel/issues/10))

```
 --tui (tmk/tui.py, tui_windows.py, tui_blocks.py)      --ui (tmk/webui.py + tmk/web/)
            \                                            /
             Desktop (tmk/desktop.py)      one per cockpit: the windows, the clock of the apps, the frames both frontends draw
            /        |         \
   apps.py + applane.py  sources.py        ui.tmk (uilayer.py), style.tmk (style.py)
   (an app: data, a      (host.* and       (what is shown, how it looks; one writer each)
    total language)       tmk.* readings)
             |
             Cockpit (tmk/cockpit.py)         one per process; owns the turn, the events, the history, the pins
            /      |       \        \
   dialect.py  brains.py  runtime.py  net.py  store.py
   (what did   (who       (live weights,(curl, (documents)
    they type)  answers)   tc/tas/POST)  opt-in)
```

The frontends reach the cockpit for turns and events as before, and `cockpit.desktop` for windows. The desktop calls back into the cockpit only for quiet reads
(`peek`), the visible effects of an app (`app_event`) and the cockpit's data (`tmk.*`).

A **turn** is one prompt line. Local weights get the first try, a brain only sees what they cannot do:

1. `dialect.interpret(line, known)` gives an `Intent`. Exact and translated commands go to the runtime.
2. Anything else, when the layers are on, tries `reflex.tmk`, then a memory answer ("what is my X"); see Reflexes and memory below.
3. What is left goes to the `Router`, which picks a brain for the task type. The brain answers with one JSON object
   (`tmk/actions.py`). Nothing else it says is executed. It is asked in its conversation (see Conversations below), not from nothing.
   With `"more": true` it is asked again (at most `ROUNDS` = 20 times: a brain that tests an app presses its buttons at several sizes) once the results of its actions are known. When it still wants more after the last round, it gets one final call whose actions are ignored (`CLOSING`: say what it found and what is left); its `say` is the person's answer, or a host sentence when it says nothing.
4. The cockpit runs the validated actions. A verifier failure (bad JSON, unknown command, `tc` error, failed POST) is sent
   back to the same brain (at most `REPAIRS` = 2 times), then the next brain gets the task.
5. The outcome goes to the scorecard, and a clean typed answer may teach a reflex.

### Lines beside a turn that waits for a brain ([#34](https://github.com/bmaltais/transformer-microkernel/issues/34))
A brain takes seconds to minutes; a line that needs none takes milliseconds. A turn is a process, the turn lock is the CPU and waiting for a brain is I/O: around
`gate.ask` in `Cockpit._attempt`, and nowhere else, the turn is **parked** (`Cockpit._waiting`): it saves its per-turn fields (`_TURN_FIELDS`, the one list), lets the turn
lock go, and takes both back on every way out of the call (an answer, a failure, a cancel), before any field is touched. The actions of an answer run with the lock held, as before: nothing runs beside them.
`_running` stays true while parked and `_parked` (the saved fields) says which state it is; `telemetry()["busy"]` stays true.

A line may run **beside** the waiting turn when the cockpit's one decision says so (`Cockpit._beside_why_typed` / `_beside_why_click` / `_beside_why_run`, asked under the lock by `_turn_of`;
a click that is refused is `Busy` with that text, kept by the frontend (`beside_problem_ui`). **A typed line is never refused for it: it waits** (`Cockpit.submit`: the line joins `_lines` and waits on the thread that brought it, first come first served, until no turn runs or waits for it, then runs as a normal turn; the transcript says "waiting: ...". A line that may run beside the waiting turn does so only when no earlier typed line waits, so no line overtakes another. Stop drops every waiting line and says "dropped N waiting lines", and none runs after it. `:undo`, `:undo-ui`, `:devolve` and `:forget ID` never wait (`_undoes`): while a turn runs or lines wait, `submit` raises a plain Busy and the frontend keeps the line, since they would act on that turn's change, not the one the person saw. `Desktop.line` keeps its subscription while its line waits, because the line runs on the same thread, so the output lands in the app's VAR.) What may run beside the turn: one line, no attachment, no brain and no network
(`?line`, English the dialect does not know, `curl`, a click that `ask`s), and
- a kernel or grown command (typed, a button's, an app's `run`) that `Gate.judge` calls ok at its own trust (a hold would overwrite the list the waiting turn may make), whose effects are known
  (`Effects.opaque` empty), that splices and grows no code (`Effects.splice`/`.code`: `tas`, `persist`, a command the kernel does not have; `tc` and `post` are left out too) and leaves the
  folder as it is (`Effects.cwd` is the one place it stands in: the answer will run there; so no `cd`). A grown command passes like any other unless it writes (`Effects.writer`: a tool that calls `tmk_rename` or `tmk_unlink` may move or remove the folder the answer will run in, or one above it, which `Effects.cwd` cannot say: `tmk/vfs.py` `_rename`, `_unlink_op`); `code` is set only for a command that does not exist;
- a details listing, a reflex hit (each command judged at MODEL trust as `_reflex_turn` does; a failure ends it with an error and drops the reflex, it never asks a brain);
- the looks that change nothing: `:requests stop [APP] :help :memory :reflexes :recall :pins`, and `explain NAME`. What the panels showed is a fact, read by the apps `telemetry`, `brains`, `layers` and `calls` (F2, F4, F5, `:app calls`) or by `cat /sys/NAME.json`.

Everything else (`:clear :forget :approve :net... :remember :open :app...`, English "remember"/"forget", several lines, `cd`, a hold) is `Busy` with the reason. A second line while one runs beside is `Busy` too; a line that finds the lock held for milliseconds (a quiet read, a preview, the file reader) waits for it up to COMMIT_WAIT and is decided then, by the one place that decides after any way to the lock (`_take_the_lock`: a turn waiting for a brain makes it a line beside, whatever it waited for), and its cancel event is made there, so a Stop at any moment reaches it. `cancel()` stops the kernel only when a turn or a line beside runs in it, never for a turn that only waits (an app's quiet read is not its to abort); `_running` and `_turn_over` change together under `_admit`, before the lock goes.
A line beside is a short turn of its own: new `_turn` id (ids are counted by `_turn_n`, the waiting turn gets its own back), its own cancel event, trust, causes and trace record, its events marked
`beside: true`. It drops no held list and no question about a host, makes no correction, teaches no reflex and sets neither `_last_ask` nor `_asked`. What it printed is in the recent turns, so the
NEXT turn's prompt shows it and is lowered by it; the waiting turn's brain was never shown it, so `_attempt` does not mark it as seen (`_unshown`) and its own trust and trace record stay as they would have been.
`cancel()` sets both events; `close()` waits for the turn itself (`_turn_over`), not for the lock; a sleep pass (`_commit`) stays out while a turn waits, a quiet read (`peek`) and the brain service's
reading of attached files go in between (they change nothing the turn keeps). `:sleep` and `:evolve` call brains without `_attempt`: they do not park, and a line during one is `Busy` as before.
A frontend takes the `input`, `done` and `status` of a `beside` event as lines of the transcript, never as the start, the end or the status of its busy bar (`Tui.follow`, `bridge.ts`, `Metrics`). The terminal's `ended` leaves the bar to a turn the events show as open (`Tui.open`), and a line the cockpit refuses with `Busy` after it left the prompt goes back there when it is empty, else into the history through `Cockpit.keep_line`, where Up recalls it.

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

Every event of a line that ran beside a waiting turn (`input`, `output`, `status`, `done`...) also has `beside: true`.

### `Cockpit` (tmk/cockpit.py)
```python
class Busy(RuntimeError)                               # a turn is already running; its text says more when a turn waits for a brain and the line cannot run beside it
Cockpit(runtime, router, store, net=None, reflexes=None, memory=None, trace=None, reload=None, evolution=None)
                                                       # collaborators are passed in; tests pass fakes; None = layer off.
                                                       # `.access` (a NetAccess: :net, :net-allow, an app's hosts question, the hosts of an own request) is set by open_cockpit; None = `net` alone.
                                                       # Sleep needs trace and reload (a fresh (Reflexes, Memory) read from the files)
open_cockpit(opts) -> Cockpit                          # builds the real ones from run.py options
.subscribe(fn) -> unsubscribe                          # fn(event), called from the turn's thread
.events(since=0) -> list[dict]                         # the last 500 events
.submit(line, attachments=()) -> dict                  # blocks; returns the turn's `done` event; raises Busy (not for a line that runs beside a turn that waits for a brain)
.beside_problem(line, atts=()) -> str                  # "" when submit would take the line now, else the text of its Busy: what a frontend shows when it keeps the line
.beside_problem_ui(ui, block, event=None, values=None) # the same for the callback of a drawn UI
.keep_line(line)                                        # a line the cockpit refused (Busy) after the prompt was emptied: into the typed history
.ui_event(ui, block, event=None, values={}) -> dict    # a declared callback fires; same return; UIError if not declared
.cancel() -> bool                                      # any thread; False when idle
.history -> list[str]                                  # persisted in /sys/history.json (last 2000)
.complete(text) -> list[str]                           # candidates for the last word of text
.telemetry() -> dict                                   # Runtime.stats() plus busy, brain, net, reflexes (live), reflex_hits,
                                                       # brain_calls (every brain.ask), memories, sleep ("off", "waiting", "asleep")
.layers() -> dict                                      # {"layers": [{"name", "type", "bytes"}], "tools": [names]}
.pins() -> list[str]; .pin(ui, name); .open_pin(name) -> dict; .unpin(name)   # /ui/<name>.json
.start_sleep(minutes)                                  # an idle pass per idle period, on a thread (run.py --sleep); a status event says what it did
.close()                                               # stops the sleep loop, saves the history and the layers; both frontends show "saving..." meanwhile
```
Meta lines: `:pins :open :pin :unpin :clear :help`, for M4 `:remember TEXT :recall WORDS :forget WHAT :memory :reflexes`, and for M5
`:sleep :budget [N|off] :evolve NAME [TASK -- CMD => OUTPUT -- CMD => OUTPUT ...] :devolve [NAME] :compile NAME FILE`, and for grown commands (#32)
`:rm-cmd NAME :mv-cmd OLD NEW :undo [N]`. The M5 lines are reached only by a typed line: no brain action, UI callback or mini-app can run them, because they
change the tools or call brains. A brain's `remove_tool`, `rename_tool` and `build` of a grown name do the same as `:rm-cmd`, `:mv-cmd` and a rebuild,
but only on a turn that is the user's own act (a typed line, or a click, key or form in a window of tmk that web text did not make: `Cockpit._own`; a mini-app never). `:clear` is typed only too (see Conversations).
Documents go through `open_store(state)` (`tmk/store.py`): `/ui/...` and `/memory/...` live in `user-fs.tmk`, next to the files and
never mounted; `/sys/...` (history, scorecard) is rewritten every turn and stays in `<state>/cockpit`.

### The desktop: app windows (M6, [#27](https://github.com/bmaltais/transformer-microkernel/issues/27))

The host knows how to run and draw *an* app, never *which* one: no app name appears in `tmk/*.py` or `tmk/web/`. An app is JSON data and the same
evaluated frame goes to the terminal and to the browser.

**Columns.** A window's `view` stays a flat list, and a block's id stays its index in it. A `pane` block is a marker: the blocks after it, up to the next marker, belong to its column (the blocks before the
first marker form one full-width area; there is no end marker). `Instance._build` skips a marker whose `show` is false together with its blocks, without evaluating them, so a front end never hears of a shut column
(a handler behind one is checked by the definition, as for a block whose `show` is false, and is not tried by the trial). A `span` is a number or an expression, and the frame carries the number. Columns stand
in rows of at most 12 spans (a column that does not fit starts the next row); under the narrow limits (28 columns in the terminal, a 440 px window in the page) every column and every block stacks. A widget never
changes parent when spans change or a column opens or closes, because a move would drop its focus, caret and scroll: the terminal has one `Column` per marker in a `Flow` (`tmk/tui_windows.py`; `FlowLayout` places
children in rows by `styles.column_span`, which `Pane.lay` sets, so a span only restyles), the page one `div.pane` per marker in the window's grid (a 12 column grid of its own; the first one has the class `brk`
to start below the blocks before it; its width is the custom property `--sp`), and `paint` in `tmk/web/blocks.js` keeps the nodes of each parent in order without moving the ones that are in place.
In a wide window a table or a tree in side-by-side columns scrolls by itself in the page, up to the height of the window's body, with a sticky header for a table; stacked columns (a narrow window) and a window with no columns scroll as one, trees included: the table or tree is as tall as its
rows and the window scrolls. In the terminal a table or a tree shows at most 16 rows (a card's 12) and scrolls by itself.

**A list that fills (#80, slice D).** A table or tree with `"height": "fill"` (null or absent: as before; refused otherwise, and on any other block) takes the height that its column leaves in a window, and scrolls by itself in it, even with few
rows. Each row of columns that holds such lists takes an equal part of what the body has left, a column shares its part between its rows of lists (and may use what a taller column beside it leaves), the least is the header and two rows
(a tree: three items), and when that does not fit the window scrolls. A card keeps its cap. The terminal: `Pane.refit` counts the blocks of each `Column` with the lists at `Listing.floor` and gives each list the rest as its `styles.height`, after
every frame and every size, roomy or not (then it says how it drew: `at_rest`). The page: `fillLists` in `tmk/web/blocks.js` (called by `fillLast`) sets `--fh` on each list (`.tablewrap.fill`, `.tree.fill`, set by `blocks.js`) the same way, and the last-buttons
block that grows to the window's end (`fillLast`) does not grow in a window that has one. `tests/fill_cases.py` is the one set of apps that `tests/test_tui_fill.py` and `tests/test_web_fill.py` draw at three sizes.

**Trees.** A `tree` block is a flat list of items (`id`, `label`, `icon`, `depth`, `expanded`): the app owns what is open and `Instance._tree` leaves out of the frame every item deeper than a shut parent (`expanded` false), up to the next
item that is not, so a front end never hears of a hidden item and an item's place in the frame is not its place in the app's list (`expanded` null or absent makes a leaf; the app keeps a list of open ids, changed by `toggle(open, id)`, which the app engine has for this, and a row is found by its id with `find(rows, "id", x)`: both walk the list, so both are charged and have a row in `tests/test_apps_bound.py`). An event therefore names an item by its index in the frame it saw (and that frame's `rev`) and what was
done (`act`); the server finds the id, the callback and the values of `with` in its own copy of the frame (`Instance._click`): `on_click` for `act` "click", `on_toggle` for "toggle" (a leaf has nothing to toggle, and a toggle sent from an older frame, in which the item was in another state, is ignored), a callback of the
item sees `id`, `item` and `now` and never an index. `selected` is an id, as for a table, and the frame holds its index. A tree's `each` gives up to 1,000 items (every other list of a block 200) and a number id is a whole number within 2^53 (the page cannot tell larger ones apart). Both front ends carry one tree and one set of keys, those of the WAI-ARIA tree pattern: the terminal's `Tree` is a
`DataTable` of one column that draws the indent, the arrow, an icon glyph and the label (`tmk/tui_blocks.py`), the page's a `role=tree` list with `aria-level`, `aria-expanded` and `aria-selected`, one tab stop and arrow keys
(`tmk/web/blocks.js`); Home and End go to the first and the last row, in a table as well (the key names of an app's `keys` are lowercase: enter backspace delete tab space up down left right home end pageup pagedown, ctrl+x); a live update keeps the cursor on the same id, the scroll and the focus. Icons are names of one table (`ui_schema.TREE_ICONS`): an SVG in the page, one glyph in the terminal, never markup or a URL.
**The tests of an app** (`tmk/appspec.py`) reach rows and items the same way: `{click ID}`, `{open ID}` and `{toggle ID}` look for the id among the rows and items in the frame of the moment and give `Instance.event` the index they found
and `act`, so a test never sees an index; an id that is not in sight, an act that the block has no callback for, and an id that two blocks have are sentences that name the line.

| Module | Holds |
|---|---|
| `kernel/builtins/app.c` | the expression language, the handlers and the view of an app: the only app engine, run by `tmk/applane.py` on the lane kernel; its token limit bounds every event and frame |
| `tmk/apps.py` | `validate_app`, `trial` and `Instance` (state, events, frames, the effects it asks the host for: a quiet read, a visible turn, a request, `open`, `close`; the replies and failures of requests; the `at`, `every` and `when` triggers) of an app definition; the bundled apps of `packs/apps/*.json` (`sysmon`, `calc`, `telemetry`) |
| `tmk/appspec.py` | a spec folder (`examples/apps/*`: commented TOML, permissions, `tests.spec`) compiled into that same definition and checked; `:app DIR` installs it, `python -m tmk.appspec DIR` only checks. The permissions are compared with `policy.check_line` and the profile before the install; a running line is judged by the gate as ever |
| `tmk/ui_schema.py` | the blocks (`display`, `meters`, `buttons` and `tree` next to the older ones) and the `on` callbacks that only an app frame may carry; `pane`, an app's marker for a column, and `variant`/`align` of `buttons` |
| `tmk/skills.py` | `skills.tmk`: the skills layer, the folders that ship (`packs/skills/`), and the match of a request on words (`matching`, `needed`); `/skills` is a writable `uifiles.Tree` (`osfiles.py`). The brain's prompt text is shipped skills: `core` is the system prompt (`Cockpit._system()` fills its holes and appends `GATE_RULES`), `tiny-c`, `ui`, `help` and `gui-app` hold the rest |
| `tmk/uilayer.py`, `tmk/style.py`, `tmk/livelayer.py` | `ui.tmk`, `style.tmk`, `skills.tmk` and `components.tmk` and the code they share: one change = copy, edit, validate, trial, commit, read back, compare; undo, quarantine, poll |
| `tmk/face.py`, `tmk/web/face/` | faces: the web page of an app (`"face"` in its definition). `bridge.js` (`tmk.on`, `tmk.call`, `tmk.set`, `tmk.draw`, `html`, `tmk.chart`, `data-call`, `tmk.Element`, `tmk.define`, keys, and what a brain will be told of a face) is served inside every face after the CSS of the elements of `components.tmk`; `document` makes the frame's text |
| `tmk/components.py`, `packs/components/` | `components.tmk`: the elements of the look (see "The components layer") and `/components`, a writable `uifiles.Tree` (`osfiles.py`) |
| `tmk/sources.py` | the read-only data an app may bind: `host.*` through psutil (the GPU on its own thread) and `tmk.*` from the cockpit |
| `tmk/desktop.py` | the windows, the clock, events in and frames out, shared by both frontends; the state of the apps as files (`/apps/NAME/state/VAR`, one per variable): read when a window opens (once, without waiting: a window that finds the runtime busy, or a save or `:forget` of its app queued, opens as the app starts, says "Loading its saved state" in its one line, takes no click, key, form or tick until the writer has read its files, and then shows them; a refresh or reopen of the session that is due counts as busy), the variables that changed saved after every call that changed one (one `put_files` batch, one fsync). All of it is one state-writer thread with a FIFO of save, load, forget and erase jobs, the only one that waits for the runtime, so no click, tick, open or close waits for a run or a build; a close queues the window's last state and `shutdown` waits for the writer (30 s at most), the gate's web label on the files of a web-touched app, `:forget` removing the files that hold the text and `rm -r /sys/ui/NAME` (a typed line or a brain's `run`) removing the app's whole state folder (a variable's text by its declared type is `apps.state_text` / `state_value`; a state read back keeps a variable as `Instance.replace` does, the rest starts from the definition; a window that is open does not reread the files when someone edits one) |
| `tmk/appspec.py` `play_lines`, `Desktop.using` | the `use` action: a brain works a test window of an app (a copy of its state) in the words of `tests.spec`; what the app would do beyond a quiet read is named, not done |
| `tmk/uifiles.py`, `/sys/ui/` | the read-only folder `/sys/ui/NAME/` (`layout`, `screen`, `screen.N`, `definition`) of each window a turn may see: how it was drawn, its text and the app as stored (compact JSON, also for a closed app), made when read, never saved in `user-fs.tmk`; `/sys/ui/desktop` is the desktop as a whole (see "The desktop as a file"); `/sys/cmd/NAME` is the Tiny C of a grown command (not one that web text shaped), for a brain that must change one the request does not name |
| `tmk/webui.py`, `tmk/web/` | the server of the page: `/` goes to `/desk/` (the built desktop, `desktop/`), `/blocks.js`, `/desk/theme.css`; the `desk_*` endpoints and the named SSE event `desk` |
| `tmk/bar.py`, `layers/input_bar/` | the input bar: a Tiny C tool (`layer.toml`, `input_bar.c`, `cases/*.facts` with their `.answer`) that the terminal's prompt asks 20 ms after the last key, in an engine and thread of its own. The engine's folder is a copy of a built one kept in `~/.cache/tmk-os/built-KEY` (KEY: the weights, the engine and the tool's source; the weights a hard link; made by the first start, which has the tool built by a child process at low priority (`python -m tmk.bar`, `make_built`: about 2 s and 900 MB of Python that would stop the screen if it ran in its process; the bar's thread waits for it, at most `OPEN_LIMIT`); the child takes a lock of the OS on `build.lock` in the cache, so tmk started at once build it once and the others wait for that one and copy its result; a stop ends the child and its engine at once; the next start 0.2 s, almost no writes; folders of older keys and of killed processes are swept, a live builder's never), then `run_apart` on facts mounted in memory (nothing typed is written), 2M tokens at most. The facts (`typed`, `prev`, `usage`, `cand`, `past`, at most 6 KB; never a secret, a web-labelled tool, a name with a mark in it, or a line that `clean` refuses: letters and marks of any language, punctuation, digits, currency signs and wide emoji are shown; controls, direction marks, joiners and blanks or their look-alikes, runs of blanks and a blank at an end are not) and every answer (`ghost`, `hint`, `tab`; one unknown word drops it all, and three failures in 20 draws turn the bar off; a setup that fails, or whose build or engine takes over `OPEN_LIMIT` (30 s each: an engine on damaged weights spins), kills the child and the engine, drops the kept folder and turns it off with one line; a tool that does not build says why) pass the pure `facts`, `kind` and `offer`, which use the parsers of Enter: a ghost is a line the user sent, never one with `rm`, `tas`, `persist` or `>` in a command (plain English is only words), `remember`/`forget` or a `:` line outside `cockpit._LOOKS`, or a plain candidate of Tab put in the last word, whose commands are only reads and grown tools that do not write and that does not fetch; it shows only if it fits the row whole; a hint is only the usage that the host sent. The tool's English rule: a line in plain English comes back after one send, from 4 characters; a command from 2. Nothing is offered while `Cockpit.waiting()` (held actions, a question about a host, a window that asks, a brain's question that is not answered yet, an answer being given), and a ghost is taken only when it could be shown at that moment. `Cockpit.bar_view` hands over the data, `:bar on\|off` (kept in `/sys/bar`) is the switch |
| `tmk/tui.py`, `tmk/tui_prompt.py`, `tmk/tui_images.py`, `tmk/tui_windows.py`, `tmk/tui_blocks.py` | the terminal: panes over the main area (`Desk`, `Pane`), the blocks as widgets, the Apps panel and the key bar from `ui.tmk` |

`ui.tmk` and `style.tmk` are `PACK` layers with a subtype in their body (`"ui"`, `"style"`), written through `jsonlayer`/`manifest.commit` like `trace.tmk`. A
definition has at most 64 KB and state at most 64 KB; a tick handler may only `set`, `if` and quietly `run ... into`.

**A face (faces slice 1).** An app has a `view` (blocks), a `face` (a page of HTML, CSS and JS in one string) or both; one of the two is required, and an app that web text shaped (`web` in its entry) is refused a face (`UILayer`, no face at first). `Instance` gives a face app the one line `NEEDS_DESKTOP` as its blocks when it has no view (the terminal's block renderer draws it), and its frame carries `face: {view, state, data, epoch, stamp}` (the stamp, added by `Desktop._view`, is a hash of the face, the elements (`Bundle.digest`) and the instance's epoch, so a change of any is a new frame and a reload of the page's frame). The page (`tmk/web/blocks.js` `paintFrame` -> `faceFrame`, one copy for both pages; `bridge.ts` only follows the focus into the frame) draws the frame as an `iframe` with `sandbox="allow-scripts"` in the window's body: it asks `POST /api/desk_face` for the document (`face.document`: `FRAME_HEAD`, the CSS of each element in a `<style data-element>` of its own, the bridge with the first state in it, the JS of each element in a `<script data-element>` of its own, the face; served by `/frame/<id>` under `FRAME_CSP` like an html card, a new one made each time so that it holds the state of that moment; it is made again when the stamp changes), and posts the state into it as `{tmk:"state"}` messages. Out of a face come only `gesture`, `call`, `set`, `key` and `up`. The bridge says `gesture` at a trusted pointer, key, `change` or `input` event in the frame; `call`, `key` and `up` each spend one (`spend` in blocks.js), and only while the browser's user activation is on, the frame has the focus and within 2 s: a timer, a click on the title bar or the dock (the desktop focuses the window, not the frame: `follow`) and a second call of one click do nothing. A face that forges the message acts as often as it likes while the page has the activation and the frame the focus. `call` carries the epoch the new document announced with its `ready` (the old document of the same window cannot use the new one's), and a failed load of the document is tried again by a timer (six tries, 1 s to 30 s). `up` forwards only a chord (alt, meta, ctrl or an F key) to the desktop's own shortcuts. `call` goes to `POST /api/desk_call {win, name, values, epoch}`: the route caps the values as `desk_event` does and `Instance.call` checks that the epoch is the instance's (the one `desk_face` gave with the document: a reset, `:forget` or replace makes a click on the old face a refusal), that the name is a handler of the definition's `on` and not one of `apps.system_handlers` (the clock's, `ready`, and every reply, failed and trigger handler: a face could forge a reply's text), and takes its arguments by name from the values (a missing or non-plain one is refused); the effects are those of a click, at the window's trust. `set` goes to `POST /api/desk_set {win, values, epoch}` with no click: `Instance.set` stores only declared state variables, any plain JSON, the whole state under 64 KB, and runs nothing; a string that comes back as `safe()` made it (the face is told defanged text) is put back as the app held it (`desktop.restored`); the page keeps the bridge's `ack` and the rev of the set's frame so that a frame older than the set does not undo it, and starts both anew with each document. The look of a face is no part of `style.tmk` nor of the Look (`/desk/theme.css`): it is the elements of `components.tmk` (below). A brain changes a face by `"set": {"face": [["old text", "new text"]]}` in the `app` action (`uifiles.patched`: each old text found exactly once, else refused with which edit), and reads a face through `layout` and `screen` as it reads blocks ("What a brain sees of a face", below; pressing one is the next slice).

**A window's line (roadmap 2c).** A face app may have `"line": {"into": VAR, "hint"?: TEXT}` (`apps._check_line`: a face, and `VAR` a declared state variable that holds text; a web-shaped entry has no face, so no line, and `Instance.line` refuses one again). Its frame carries `line: {hint}` and the page (`bridge.ts` `paintLine`) draws a bar of its own at the foot of the window, outside the face's frame: the Terminal's prompt (`prompt.ts`, without pictures and files) in Glassy. What a person types there goes to `POST /api/desk_line {win, epoch, line}` (the epoch of the frame the page drew, as for `desk_call`; a wrong window, an app with no `line`, a web-shaped entry and a stale epoch are 400s). `Desktop.line` runs it as a typed line of the main prompt: `Cockpit.submit` with `via` the app's name and `ask` 0 (the same gate, KEYBOARD trust, actions, brain questions, busy rules, history and trace, once; every event of the turn says `via`, and a line cannot decide a question that waits, since the bar shows none). The turn belongs to the window (roadmap 3g, part 1): the line, each round's words, each action's result, each error and the status that says why nothing ran are appended as they come, after `$ LINE`, to `VAR`, and the main terminal's frontends print none of them (`Cockpit.in_window`, read by `WebUI._sse` and the TUI's `show`; they still get the turn's `input` and `done` brackets so the bar is busy and Stop works, a "working" note, a question and a held list, which the person answers there; the page prints the `input` line, `bridge.ts` does not yet skip a `via` one). A line typed in the main terminal beside the turn keeps its own output there (events carry the turn's `via`, a beside line's has none). The pieces go in with `Instance.line_out` (control characters out, the oldest characters dropped past `LINE_MAX`, and past 64 KB of state the older half goes), and the window's trust is lowered by `done.low` (the lowest of what the turn ran and was shown, and MODEL when a brain spoke), in one step with the epoch check: an app replaced, reset or forgotten meanwhile gets nothing. Nothing a face sends can make a line: the frame cannot call a route, and `blocks.js` turns none of the five messages it hears into one (tests/test_desk_line.py sends every shape of one). The TUI has no bar: an app with a `line` and no `view` shows the one line "needs the desktop", as any face does. The bar is optional: an app may draw an input of its own in its face and send what is typed with an `ask` step (`{"ask": "{text}"}`), at the window's trust, as a click of the user (`Cockpit._own`: the brain is told "The user pressed a button in the app X; it asks: ..."); it has the same powers, but its answer shows in the Terminal and not in the page. A web-tagged window's face is refused.

**A brain presses a face (roadmap 3b).** `use` words `[Label]` and `(field=v; ...)` on a window with a face press its page's own controls. `_Using.press` (`tmk/desktop.py`) takes the newest report of the frame shown (so `{size WxH}` before it counts: it is the report of that room), finds the control by its label (`uifiles.face_control`: `[Label #2]` the second of a name, a field's label in any case; a control that is cut, clipped, covered or has no size, or a label that is not there, fails the word with the reason and the labels that are), makes a one-time token and sends the pages `{type:"press", win, page, wait, token, id, k, l, value?}` (id: the control's number in the report; `page`: the name that the desk page which made that report gave itself, every report carries it; `wait`: how long the `use` waits, a page drops a press that was queued longer, e.g. behind a snapshot). Only the named page acts (`blocks.js` `facePress`: another tab says nothing, not even "not loaded"), so two open tabs never press twice. That page holds the token for the document it loaded last and posts `{tmk:"press", doc, token, id, k, l, value?}` into the face; the bridge (`bridge.js` `pressNow`) finds that element again among the ones it last measured, checks its kind and label are still what the report said and that nothing cuts or covers it now, then clicks it (`element.click()`) or sets a field's value (a checkbox by a click, a select by value or text) and fires `input` and `change`. During that one dispatch a `tmk.call` or `tmk.set` goes up tagged with the token and the document's id (`tag`): the page forwards a tagged call without asking for a gesture, but only when the token is the one it sent to that document (`pressOf`), and sends `desk_call` or `desk_set` with `press` and its `page`. The server takes it only through `_Using.hold`: the press is open (no answer yet, `PRESS_WAIT` 2 s), the token, the page and the face's epoch are the press's (a token that is not ASCII is a 400), and fewer than `PRESS_CALLS` came; then the app is lowered to the turn's trust (as a click by `use` on blocks is) and the call runs with its effects named, not made, in the list the press holds (`_after(named=)`): a `use` that ended while the call ran does not turn it into a click. A call with no tag still needs a real gesture of a person, as before; one tagged with a token that is not an open press is refused (the page drops it, the server answers 400). The bridge says `pressed` when the dispatch is over and measures again at once; the page sends it through the window's one lane, after the press's calls, as `POST /api/desk_pressed` (token, page, ok, a reason of at most 100 characters), which only ends the wait of the `use` it is the token of, from the page it was sent to. From then on the page's reports say in `after` which press they follow, and the `use` waits for the first of that page that does (`_Using.measured`, from `Desktop.drew`): a report that was in flight before the press, or one of another tab, is not it. So `~ text` reads the page after the handlers ran (`_Using.face_shown`: the page's text and every control's label). A press at the end of a handler's own timer or promise is not tagged: only what is called during the click or the input event is a press's. Known: a face's script sees the token in the `press` message, and can call with it (up to `PRESS_CALLS`, the app's own handlers only, at the turn's trust) until the answer. The newest report of a window still counts whoever made it, so with several tabs open of different widths what the next word reads may be another tab's measure.

**The components layer (roadmap 2a).** `components.tmk` (`tmk/components.py`, a `LiveLayer` like `skills.tmk`; document `{"subtype":"components","version":1,"elements":{NAME:{"use","css","js"?,"example"?,"by"}},"off":[NAME]}`) is the one place where the look of every face lives. An element is a name, one line `use`, CSS and, when it needs behaviour, a JS that makes a custom element `tmk-NAME` on the bridge's `tmk.Element` (light DOM, so the element's own CSS styles it: `bind="x"` is the declared state `x` through `tmk.on`/`tmk.set`, `call="h"` calls a handler with `{value}`, `init()` once, `sync(state)` at every change and after every `tmk.draw`, `keepKids` for an element that makes its own children). The elements that ship are folders of `packs/components/` and are read from there until the user changes one (an own version replaces it by name, `off` leaves it out of every face; `tokens`, the `:root` variables of colour, radius, spacing, type, motion and focus, and `base`, the plain tags and layout helpers, come first, replaced but never turned off; the others follow by name). The selectors are the ones faces already use (`.switch`, `.seg`, `.side`...), so an older app keeps its look and follows a change; `--sw` is the one number that makes a switch bigger. A face gets each element's CSS in a style of its own and each JS in a script of its own, so one that does not parse or throws leaves the others; the stamp of a frame includes the bundle's digest, so a change of any element loads every face again (`Desktop._sync`, on the generation of the layer). Checks: `css_fault` (no `@import`, `url(`, `image-set`, `src:`, `src(`, `image(`, `</` or backslash, tested in the text as it is and with its comments taken out), `js_fault` (no `</` or `<!--`), 64 KB an element, 512 KB and 96 elements in all with what ships on a change (a file is read against its own elements alone, so one that was good stays good when a later tmk ships more; a file past the totals by itself is set aside like a bad file); a shipped element that does not check is a test failure. An element is changed by writing its files, `/components/NAME/element.md|css|js`: a user's line or click, or a brain's `run` or `persist` (`uifiles.Tree`/`Place`: the write goes into a box, and after the line `Cockpit._apply_files` hands it to `osfiles.py`, which makes one `layer.change` for each folder, with an undo row and every check; a wrong write fails the line and changes nothing). The first write of a shipped element starts an own version from it; `touch /components/NAME/off` turns an element off and `rm` of that file on, `rm -r` deletes an own one (a shipped one is turned off). The write is for the user's own act, held for `:approve` otherwise, and refused, not held, in a turn that web text shaped (`Gate.judge` denies below MODEL trust: the code runs in every face); `:undo` takes it back. A brain's own are MODEL trust when read. The `gui-app` skill holds a marker (`components.MARKER`) where the cockpit puts one `NAME: use` line per element that is on, so the list is the layer's alone (`components.fill_skill`: a skill filled with an element a brain wrote is MODEL text, in the prompt, in `cat /skills/gui-app/skill.md` and in `cat /skills/gui-app/skill.md`). **The accent.** `components.tmk` also holds `accent`, a hue 0 to 360 (`echo HUE > /etc/style/accent`, `rm` or `default` gives it back; `ComponentLayer.set_accent`): one more style, named `_accent` (no element can be), after every element, holding `--hue` as `!important`. So it beats a face that pins its own `:root{--hue:258}` (what the `gui-app` skill and its examples taught every brain until 2026-12-15) and every face follows it; the bundle's digest changes with it, so every face is loaded again. Without it the `--hue` of the tokens is the default and a face may set its own; the skill now says never to. An edit of `--hue` in the tokens element does not beat a pin (use the accent). **Light, dark, auto.** `light` and `dark` are themes that ship (`packs/themes/`, the plain palettes of the Glassy look), beside `auto` (the Omarchy theme or the system); `echo NAME > /etc/style/theme` reads a name in lower case. The desk page takes its scheme from the theme (`look.dark`) and every face from the page. **A button changes the look with no brain.** An app's visible `run` step is a line of the OS: `echo dark > /etc/style/theme` or `echo 150 > /etc/style/accent` writes the files of `/etc/style` (`osfiles.py`, mounted as `uifiles.Tree` over a `Place`; the write goes into a box and `Cockpit._apply_files` applies it to the layer after the line, with an undo row and one `Desktop.sync`). It changes the look only when the line is the user's own click, key or form (`_own`) or is approved, and no web text shaped it (else `_perform` holds it, from the line's effects, for `:approve`); a wrong value fails the line (`exit` 1), so the step's `failed` handler hears why. It runs beside a turn that waits for a brain like any line that leaves the folder alone. A press the cockpit refuses as busy is also shown in the app's own window (`Desktop._turns`: `Instance.refuse`), not only in the notes. The skills mirror the elements: `/skills/NAME/{skill.md,ref/...}` and an `off` file. `style.tmk` no longer has `components`: an old file's key is ignored, never quarantined.

**The size of a window.** An app may have a handler `resized(cols, rows)` (it does what `tick` does): the room of its window's body in characters, the width in monospace columns and the height in text rows, without the title bar, the border or a scroll bar's room. Only the frontend that draws the window can measure it, so each reports it to `Desktop.resize(win, cols, rows)` (the terminal's `Pane` when its body changes, through the outbox that keeps only the newest of the sizes waiting; the page by `POST /api/desk_size`, at most once per animation frame and only when the size changed, with one request in flight). `Desktop.resize` keeps only the newest size while one is being applied; `Instance.resized` runs the handler once for each different size and remembers the size, so a state that starts anew or a definition that replaces the old one is told it again (`Instance.sized`, after `start` and before the open triggers).

**What a brain sees of a window (#80).** The terminal tells the desktop how it drew a window, once the window has been still for 0.1 s after a frame or a resize: `Desktop.drew(win, rev, facts)` (`Pane.say_drawn`, through the outbox). The facts are the body's columns and rows, the rows the view needs, and for each block its type, place, size, the rows out of sight (none for a table or tree with its header and a row in sight: it scrolls by itself; one with less is out of sight, in the same words as any block) and the columns cut off (also a label of a meter or a tree that ended in an ellipsis) (`Pane.facts`: a few reads of widgets, under 1 ms a second for a window that ticks four times a second). They are kept in memory, one report for each window, never on disk. `Desktop.seen(name, wait)` gives the report of the open window's current definition, or of frame `rev` or a newer one, waiting up to `wait` seconds only when a frontend that can draw is there: the terminal (`subscribe(draws=True)`) or a page with an open event stream (`Desktop.drawers`, counted by `WebUI._add_client` and `_drop_client`: a page in a background tab costs the whole wait, never a hang). The newest report counts, whoever made it. `tmk/uifiles.py` is a read-only mount at `/sys/ui` (`Runtime.mount`, grafted again in every new engine): `NAME/layout` (the facts, one line a block named by its path in the definition, `view.N`, and the error of an expression), `NAME/screen` and `NAME/screen.N` (the text, made by the host from the newest frame, a run of six or more of one character shortened as `. x40`). A file reads only for the windows that `Cockpit._seeing` allows, on the thread of a turn: every open app window, when the user typed the line. `_see` is false by default and true for a turn that asks a brain or replays a reflex on a typed line (`_see_typed`; an attachment alone is no typed line) and while a kernel line the user typed runs (`_local`); an app the turn opens is open at once, so it is seen at once, also by the next action of the same answer. A `:` line, a callback, sleep and `:evolve` see none. An app's own read (a quiet line through `peek`, a file its brain request attaches) sees them as the terminal does when the app is the user's (trust MODEL or more, `Cockpit._app_read`); one that web text shaped gets a `denied: ...` line when its read reaches `/sys/ui` or `/sys/cmd` (whatever line or grown tool walked there: the mount's callbacks note it), never an empty folder (3e1). An installed app that is not open still has `layout` and `screen`, which say `NAME is not open: open_app it first` (`_known_apps`); an app that is not installed has nothing. The request says which windows are open and which the user used last (`Cockpit._windows_line`, from `Desktop.last_used`: the window opened, raised or clicked last; names only, one that web text made is marked `(web)`; nothing when none is open). A file's text is made once for each open. A line that reads one is as trusted as the window (`Gate.windows`: a window with web text makes the turn web); the trust is recorded at the first read of a file, not by a listing or a stat (`Cockpit._window_note`, `_read_window`), so a window that turned web after the judgement still lowers the result and labels the files the line writes (`Watch.taint`). A folder that holds the mount cannot be renamed (`VFS._rename`). A user file where `/sys/ui` goes is a start note (`Runtime._graft`), the session goes on without the files (an empty folder of theirs there is replaced, and the session starts in `/` if it was in it), the output is clipped like any file's. A window file is treated like any other file: what the kernel prints of it reaches the later prompts of any brain, as every file's text does. The `app` action takes `"set": {"window.h": 700, "view.1.columns": 24}` in place of `"def"` (`uifiles.patched`: the same checks, trial and undo as a whole definition); after an app action the host waits for the drawing (1 s) and, only when it is wrong (rows out of sight, a cut, an expression that failed), puts one line for each in the answer and asks the brain again within the usual rounds (when that call fails, is refused or keeps giving invalid answers, the app stays and the turn ends well; an answer that quotes the error of a window lowers the turn by the window's trust like a read); a good drawing is said in the answer (`app pad made; drawn at 86x40, it fits`) with no new round.

**The page tells it too (#80, C1).** The page says the same facts in the same measure as its `room()` (`drawn` in `desktop/overlay/reports.ts`: the size of one character and of one text line, probed in the window), 0.1 s after the last frame or size of a window that is in sight, so an app that ticks fast is not measured at all: `POST /api/desk_drew` with `win`, `rev`, `cols`, `rows`, `need` and for each block `id x y w h out cut`, one report for a window in flight and only the newest waiting (`postNewest`, as for `desk_size`). The host takes whole numbers within limits and the ids of the frame's blocks, no more and no less, and no other key (`WebUI.api_desk_drew`); a block's type is the frame's own, so no text of the page reaches a brain this way; a report of a frame that is not the newest is ignored. The words for what is wrong stay in `uifiles._said`. Pixels decide, rows are rounded to the nearest: a block that ends within half a pixel of the body's end fits, one past it is at least one row out, so a window that fits never reads as wrong, nor the other way round. What differs from the terminal is what the page really does: a button label wider than its tile wraps (taller, none of it cut), a picture row (text of block elements) wider than the window is cut, a table or tree is never out of sight itself, as in the terminal (it scrolls in a column, and in one column the window does: what comes below it is out of sight, the table is not). A window that is minimised, popped out (the pop-out page reports its own) or waiting to be drawn in a background tab reports nothing. One measure of a window of 32 blocks (the most a view has) took about 0.7 ms.

**What a brain sees of a face (roadmap 3a).** A face is a page in a frame whose origin is opaque, so the page cannot measure it; tmk's own script in it can. The bridge (`tmk/web/face/bridge.js` `measure`) posts one `seen` message 100 ms after the last state, resize or script error, and only when it differs from the last: the viewport and the page's scroll size in pixels, its text (6000 characters at most), up to 200 controls (a button, link, field, select, `tmk-*` element or heading, and a text that is cut) each with its label (80), its place in the page and what is wrong with it, and the last script errors. What is wrong: `cut` (part of it is out of the window where nothing scrolls to it), `clipped` (an ancestor with `overflow: hidden` hides part of it), `covered` (the element at its centre is not it or inside it) and `text` (its text needs more room than it has, with `overflow` hidden or an ellipsis). The page (`blocks.js` `faceReport`) does not forward what the face posted: it builds the report again from the fields it should have and drops a message that is not whole numbers, strings and lists within the limits, with no note; then `faceTell` adds the frame's rev (the bridge echoes the rev of the state it last had, so a report of an older state is not taken for a newer frame's), the window's room in characters (`told`, from `room()`, which probes in the body for a face's window as its blocks' grid is hidden) and says it as `POST /api/desk_seen`, when the window is in sight and the measure is of the size the frame has now. `webui._seen` checks the keys and limits again (400 otherwise; a report of a window with no face or of another frame than the newest is ignored). `Desktop.drew` keeps it as the window's report (`{cols, rows, face, rev}`, strings defanged, in memory), so everything that waits for a report of a size works for a face as for blocks: a `use` with `{size WxH}` asks for the room, the page resizes the window, the app hears it (`resized`), the face measures itself, and `fits` answers in the words of `uifiles.problems` (the head line of the page and of the window, then `face.N: KIND "label" at X,Y WxH: what is wrong (how much)`, at most 12 lines), the user's size coming back at the end. `/sys/ui/NAME/layout` is the head and a line for each control, and `screen` the text; the app action's answer says how a face was drawn (and asks the brain again when it is wrong), and quotes the labels at the window's trust. A page that is wider than its window is wrong (the window scrolls sideways); one that is taller scrolls, which is not. What a face says of itself is data: a face may lie about itself, which harms only a brain's view of that face; it reaches no line, call or state.

**The desktop as a file (roadmap 3c).** Nothing of the desktop as a whole is known to the server: `_wins` holds the app windows and cards, and the order, places, minimized state, focus, page size, Dock and page errors live in the page's window manager. The page says them (`desktop/overlay/scene.ts`, 100 ms after the last change of the manager's state, a scale-free read: `drawnGeom` for the place a window is drawn at, a maximized or snapped one at its tile, `isVisible`, the Dock's `data-label`s, `KW.errors`) as `POST /api/desk_scene` `{page, area, compact, focused, wins (bottom to top: id, t, x, y, w, h, min, max, shown), dock, errors}`, again when the page is seen again or a stream says `ready` (a server that restarted has none of it), and only when it differs from what it said last; a page that is hidden says nothing, forced or not, and says it when it is seen again (the server reads the newest page's account, so a tab in the background must not become the desktop a brain sees). `PAGE` is the id that blocks.js gives a tab. `webui._scene` checks the keys, whole numbers, booleans and string lengths (at most 40 windows, 40 tiles of 80 characters, 5 errors of 200, titles of 120, `uifiles.DESK_*`; `tests/test_desk_scene.py` compares them with `settings.ts`) and a window id once; a bad body is a 400 the page drops, and changes nothing. `Desktop.scene` keeps the account of each of at most 8 pages (the one that spoke longest ago goes first) and `scene_view()` gives the newest page's with its age, how many pages have one, and what the server knows of each window it names (name, title, trust, read together as `Instance.shown` has them). `uifiles.desktop` writes `/sys/ui/desktop`: `windows, top first (the desktop as page P said it N s ago[, the newest of K pages]):`, a line for each window from the top (`NAME "TITLE" at X,Y WxH` then `; minimized`, `; maximized`, `; focused`, `; hidden: the page is narrow ...`, `; covered by NAME (N %), ...; N % hidden in all`, `; N % off the page`), then `focus: no window`, `page WxH px`, `dock: "A", "B"` and `page error: "..."` (or `page errors: none`). A window covers another when it is above it in the order and neither is minimized or hidden; the share is the part of the window's area that the rectangles above it hide (the union is counted once). The Terminal is a window of the manager and is listed (`console "Terminal"`), as are the page's own windows (`settings`, `docs`) with the title the page gave. The titles of tmk's windows are the server's (`[web]` first when web text shaped the window, quoted); all text in the file is quoted, so nothing a title, a Dock label or an error says makes a line. A line that reads it is as trusted as the lowest of the windows it names (`Cockpit._window_trust` before the line runs, `_window_note` at the first read), WEB for a window the server no longer has (its title cannot be known) and for a Dock tile with the web label; the page's errors are data, defanged, capped and quoted, and lower nothing: `KW.errors` holds only the desk page's own errors (the window `error` and `unhandledrejection` of `early.js`; faces and html blocks run sandboxed in frames and cannot add one), and an exception message of the page must never carry frame or state data (a face's text, a window's state), because nothing of it is trusted here. The trust is found by `uifiles.desktop_trust` from the windows and the Dock alone, without making the text (every path of `/`, `/sys` and `/sys/ui` asks for it); a Dock tile is a label, not an app (two apps may share a title, and the page changes a title that reads as the Terminal's), so only the label `[web]` that the page puts on an app that web text shaped lowers it, as the app's `definition` file and its window do (neither lowers for an app a brain wrote). `/sys/ui/desktop` is there only for a line the user typed (`Cockpit._desk_file`), and no app can have that name (`UILayer.put_app`; an installed one of that name is not reachable in `/sys/ui`).

**Which window "the app" is.** `Desktop.last_used()`: the app window opened, raised, focused or clicked last. A frontend says what the user raised or focused (the terminal's `raise_`, the page's `focusWin` through `POST /api/desk_focus`, `Desktop.touch`); a resize and a window tmk or a brain opens by itself stamp nothing new. A request with an open window lists the windows and names that one. It shows the definition of an app only when the line typed now names it (an earlier line counts only when no window is open); for another app a brain reads `/sys/ui/NAME/definition` before it changes it (the instructions say so), so a request costs the same with a window open. A line that reads a `definition` of an app that web text made, open or not, lowers the turn like reading its window (`_window_trust`, `_read_window`); the result of a line that reads `/sys/cmd/` or a `definition` is cut at `APP_CHARS` (70,000), saying how much is cut, not at `RUN_CHARS` (8,000).

**What a brain does in a window (#80, `use`).** `{"kind":"use","name":"life","do":["[Pause] wait 1 | ~ paused"]}` works the open window in the words of `tests.spec`: one grammar in `tmk/appspec.py`, `_play` (fires the words of a line at an app), `_expect` (the expected side) and `play_lines` (a `use`'s lines, 20 at most of 500 characters: `USE_LINES`, `USE_CHARS`, checked by `Cockpit._do_use`, so a badly formed `do` fails that action alone and the app made beside it stays), shared with `run_tests`, which is why `wait SECONDS` (10 at most, in one `use` in all) is a word of both; a bar inside `[A|B]` is no bar (`_split`) and two buttons of one name are told. `fits` is a word of `use` only (`_Using.fits`): the report of the terminal or the page of what is drawn now (`Desktop.seen` with its short wait, `uifiles.problems`, the words of the app action), or "cannot be known here" with no report (no frontend that draws is open, or the page is in the background; after a `{size}` the report of that size counts). An action is of the effect `ui` and runs only on a turn of a line the user typed (`_perform`), on an installed app; `Gate.describe` shows its lines when it is held, and `:approve` gives the held `use` the `_see` of its turn back (`_held_see`). `Desktop.using` never touches the person's window. It opens a **test window**: a second window of the app (`_Win.test`, its own id, the app's name; `_named`, `names`, `last_used`, `close(name)`, the apps list and the terminal's `show` and `toggle` skip it) with an instance that holds a copy of the state of the person's window (`Instance.keep`), or of the saved state files when that is closed or still loading (`_saved`; "cannot be read now" after a moment when a run or a build has them). It is a copy of a state that was started already: no `start`, no open trigger runs over it. The pages and the terminal draw it like any window (so `fits`, sizes and presses read real reports), titled "NAME (test)" (`TEST_TITLE`), and it is never saved (`_save`), takes no input but the brain's presses (`_ready`), and closes in a `finally` when the block ends, on an error, a cancel or a timeout too (a shutdown closes it with the rest). So nothing of the person's is changed, rolled back or refused: their window takes its input, clock, answers, `:requests stop` and approved steps as ever, and an answer that comes during a `use` lands on their window. A hot reload carries the new definition into the test window too (a definition it cannot draw closes it, never reverts the app); a window that closed or was made anew meanwhile fails the action ("the window closed"). `Desktop.using` hands the test window out as `_Using`: before every event the turn's trust lowers its instance (`Instance.lower`) and `_Using.trust` is the lowest it had, even if the state started anew. The copy is worked for real (state, quiet reads through `peek`, and `{size}`: `_Using._room` sends the frontends a `room` message for the test window, and each gives it that room, the terminal's `Desk.temp` and `shown`, the page's `w.temp` and `fit`). The app hears the size from the frontend's own report (`Desktop.resize`), `_Using.resized` waits up to `DRAW_WAIT` for the report of that size (`hit`, the newest one of that size when both frontends are open), and `fits` is judged from it (its wait ends at a cancel too). A window that cannot be that size (docked, snapped, too big, too small) fails the line with the size it gets (`cannot be 100x30 here: the window gets 60x25, at most 60 columns and 25 rows`; `cannot be known here` when no report came), and the other lines go on; after the refusal the page is read as it is drawn (`asked` is cleared) and a later size that is bigger than the one refused fails at once (`cant`). With no frontend that draws, or none that told a size of the test window, `Instance.resized` tells the app a size as data and `fits` says it cannot know (`blind`). Everything the copy asks beyond a quiet read (`run`, `ask`, a request, `open`, `close`) is put in a list by `Desktop._apply(named=...)` and told in the answer (`would: run echo 3`), never made, also what its own clock and the answers of its quiet reads ask (`_Win.using` is the `_Using`; the test window has no `hand`). `wait` is `Cockpit._pause`: the turn lets go of the lock as for a brain (`_waiting`), so the desktop's thread goes on ticking and its quiet reads are not skipped; a cancel ends it, and is looked for between words too. The window's trust lowers the turn when the answer shows its text (`_read_window`). All lines as expected: `use life: 2 of 2 as expected` and no round; a wrong line sets `_again` (the brain needs no `more`); a line with no expected side is setup when another has one, else it shows the texts that changed (400 characters) and sets `_again`.

**Threads and locks.** One daemon thread ticks every app that has a clock (a late tick is skipped, never queued; an app that is slow is slowed to ten times
its cost), fires the `every` triggers that are due (a late one fires once) and, once a second, reads `ui.tmk` and `style.tmk` again. It does nothing while no frontend is subscribed. A visible effect of an app (`run`, a plain `ask`) starts a
turn on a thread of its own, in the order the handler wrote them, and the user's own click, key or form makes each an own turn (`Cockpit._own`): an app's `rm` or `mkdir` runs at once, no brain, held for `:approve` only when the app's trust is below MODEL (it read a web file). A handler runs like a shell's `&&` around a visible `run`: `Instance._exec` stops at it and hands the steps behind it (flattened, with the handler's values) to the effect as `Effect.then` (`Rest`); `Desktop._line` runs the turn, and only when it ran (ok, not held, not cancelled) `Instance.resume` runs those steps on the state as it is then (sets, quiet reads, more lines, each the same way), so `rm`, then a `set` of the note, then `ls` shows the folder as it is and says "Deleted" only when the line ran. A line that failed, was refused (the cockpit was busy included) or was held for `:approve` skips them, and `Instance.refused` calls the `failed` handler the step names (`{"run": "rm {p}", "failed": {"on": "bad", "with": ["=p"]}}`: the same key requests use, the reason first), else the window shows the reason; the reason is what the line's own turn said (its `error` events; "held: it needs :approve" for a hold), so a status from an earlier turn is never the reason. A turn that raised (busy included) ends the click: the line and the lines after it in that click all tell their `failed` handler. A line held for `:approve` is kept for its window (`_Win.held`; `Cockpit._m_approve` tells `Desktop.approved`), and when the user approves it the steps behind it run then, once, as for a line that ran. An app that is changed or `:forget`-ed while a line waits, and keeps its state, tells the `failed` handler `ended: ...` as a request's is (`_Win.lines`, `_drop_lines`, `_ended`); one whose state starts anew hears nothing. The steps behind a line are the click's: the 50 steps and the 32 quiet reads of one event are shared across the lines (`Rest.left`, the `budget` of `_apply`), and a line behind another is no longer the user's own act (a reply, a clock or a quiet read may have put text into it meanwhile). `resume` takes the steps once (`Rest.out`) and takes away no error: one that came while the line ran stays, and a line with nothing behind it resumes nothing. A line runs "like `&&`" in the strict sense: the kernel's shell keeps the exit status of the last command of a line (`exit_status`, `run_chain`: `a && b` runs b on 0, `a || b` on non-0, like a POSIX shell) and the host peeks it when the line is done (`dma.status`, no tokens), so `done` says `exit`; the steps behind a line wait for an exit of 0, and `rm` of a missing file (1) fires `failed` with what the kernel printed (the turn's output, else "the line gave exit status N"). Whatever the resumed steps change is sent as a frame (`_after`). One before the line, and in a brain's `use` (`_apply(named=...)`: every visible line is named, never run, and the steps between them are taken at once, for a line that is not run has nothing to wait for), run at once. The `done` event says `held` and `exit`. A busy cockpit refuses a turn (a `run` that needs no brain goes beside a turn that waits for one) and the window gets a note. Frontends are subscribers: they are called from any thread after the
desktop's locks are let go (except the sync lock) and must not block. Lock order, outermost first: the cockpit's turn lock (the desktop only ever *try*-takes it, for a
quiet read and a turn, so a tick waits for nobody who waits for it); the sync lock (one `sync` at a time; the window table changes under it only, and the messages that carry a `gen`,
`close` and the `snapshot` are made under it); a layer's lock; the sources' lock (held while one source is read); the metrics lock; the requests' lock (one claim: a reply or failure is
delivered to the instance, or a request is replaced or stopped, in one step); the window table's lock, a leaf that calls nothing; an app instance's lock, a leaf; the lock that numbers the `busy` messages. The
callbacks of the brain service come on its worker threads and take none of the turn lock, the sync lock and the tick thread's: no turn and no tick ever waits for a request. Evaluation of an app never holds a cockpit lock. `snapshot()` has a `gen`: a client ignores a `config`, `look` or `open` message whose gen is not above
it, and a `frame` whose `rev` is not above the one it holds. A `frame` is also sent when only its `trust` mark changed (an open app that turned web-shaped and draws the same keeps no old label). An `open` message says `focus: true` only when a line the user typed asked for the window (`:app NAME`, a bare app name, `open NAME`: `Desktop.open(focus=True)`): the page brings it forward and gives it the keys, as a launcher click does; one a brain, a trigger or a callback opens never does.

**Quiet lines.** `Cockpit.peek(cmd, trust)` runs a read for a window: judged by `Gate.judge`, it must write nothing, splice nothing and not be opaque, and is capped at 4M tokens.
It takes the turn lock without waiting (busy = skipped, the old value stays; free while a turn waits for a brain: it changes nothing that turn keeps) and leaves no event, history, trace, reflex or idle-timer mark.
What the window shows when it refuses says what is wrong: `unknown command NAME` for a name nothing answers to (`Effects.unknown`), else `an app's line only reads (it would write files | splice code | redirects ...)`: an app's `run ... into` is the app's, never a typed line.

**Requests and triggers.** An `ask` with `into` or `reply`, from any handler, is a request of the brain service ([The brain service](#the-brain-service-tmkbrainservicepy-68)), not a turn: `Desktop._request`
submits it at once (not after the visible turns of the same click) with the instance's `hosts`, whether a click, row, form or key made it (`attended`) and the epoch of the effect as its `live` test, and returns. Each window
keeps the requests it has out: a newer one with the same `into` replaces the one out (its ticket is cancelled, and its reply is never stored: a reply or a failure is *claimed* once, under one lock, together with the
instance's part of it), an unattended one equal to one out is not made again, and a request with `reply` alone replaces nothing. The reply comes back on a worker thread through `Instance.reply` (the epoch checked, the
lowest of the effect's trust, a brain's own and web after a fetch applied, the text stored, the `reply` handler run) and a failure through `Instance.refused` (its `failed` handler, else the window shows the sentence).
Closing the window, a reload that replaces its definition and `:forget` drop what it has out (an effect of an epoch that is gone makes no request and replaces none). `:requests stop [APP]` tells the app "stopped by the user"
as a failure, and a request or a quiet read that its `failed` handler makes is not made. A window that closed, a state that started anew and a request that was replaced hear nothing; a state that stayed (a `:forget` of other text, a reload that kept it) is
told as it is now, in its new epoch, that what was out "ended by :forget" or "ended: the app was changed" (the old request's `failed` handler when the definition still has it, as a handler of a reply, failure or trigger and with that many arguments, else the sentence in the window; not
with values that hold a forgotten text). A `failed` handler that asks again by itself is followed only `FAILS_MAX` times: only an answer or the user's own event starts the count again, another failure that asks for nothing does not,
so a retry loop cannot turn at once. One event, tick or answer leads to at most `READS_MAX` quiet reads, those that their answers ask for included, then the window says so.
The open triggers (`Instance.opened`) run after `start` when a window opens and when its state starts anew (a reload that cannot keep it, `:forget`), never on a retry of `start` or a reload that keeps it, and once
more when the user answers the question that `:app DIR` puts about the hosts an app asked for (`session` or `always`: the first run could not fetch; what the window had out is ended first, or its twin would be dropped as a duplicate; a request that waits for a host needs none of this, it goes on by itself). `every` timers run on the tick thread, the first one interval after the window opened or
its definition changed. The frontends mark a window that has requests out: `BrainService.on_change` makes the desktop send `busy` messages (app -> number out, numbered by `seq`; a page keeps the newest) and
`snapshot()` carries the same, so a page that connects later is right.

**Trust.** A window starts at LOCAL, or at WEB when its entry in `ui.tmk` is tagged `web` (an app that web text shaped is tagged for good, until a definition that was not
replaces it). A quiet read of a web file lowers the window for good: the trust is the lower of the entry's and of what the state has touched, and it goes up only when the state is
fresh. The instance owns its trust and an `epoch` (it grows at every replace, reset, `:forget` and close); an effect carries both from the moment it was made and is judged by them,
and what the host asks of the world for the app (a reading, a quiet line) comes back with its epoch: anything of an older one is dropped, and a turn asks the cockpit again, under
the turn lock where `:forget` runs, whether its app is still the one that asked. A visible `run` or `ask` goes through `Cockpit.app_event` with the trust it was made with, so it is held for
`:approve` like any other; an `ask` reaches a brain as data of an app, not as the user's words, unless it is the user's own click in a window of MODEL trust or more: then it is "The user pressed a button in the app X; it asks: ...". `host.*` data is in no prompt of its own accord: an app that binds it, or has a `line` (what a typed line read lands in its state), cannot hold an `ask`, a request or a
visible `run`, and a reload that drops the binding or the `line` starts its state anew. A brain sees it only when it reads that window (a `use`, or `cat /sys/ui/NAME/screen`) on a turn of the user's own act.

**What each side may do.** The user changes the layers with a typed line (`:app` with a name or a spec folder, `:undo-ui`, `rm -r /sys/ui/NAME`, and the files `/etc/keys/KEY`, `/etc/style/KEY`, `/etc/desk/layout`, `/etc/desk/autostart`, `/components`, `/skills` and `/sys/ui/NAME/definition`: a line writes them into a box of the mount nodes (`uifiles.Tree` over a `Place`), and `Cockpit._apply_files` makes one change of the layer for each folder after the line, or fails the line: the one seam for a typed line, a click's `run` and a brain's `run`) and with the chrome of a frontend
(launcher, dock, a window's menu). A brain may make or replace an app, open one, through the actions `app open_app use` (and remove one by a `run` of `rm -r /sys/ui/NAME`), and the keys and the look by a `run` that writes the files of `/etc/keys` and `/etc/style`,
only on a turn of the user's own act (`Cockpit._own`: a typed line, or a click, key or form in a window of tmk whose trust is MODEL or more, never a mini-app's html block, a web-tagged window, an app's clock tick, answer or chain, a card that such a turn drew, or a brain's `use` press; the gesture is checked in the page, `tmk/web/blocks.js` `spend`: a gesture message of the face, a user activation of the page, the frame's focus and 2 s; `bridge.js` sends the message only for an event with `isTrusted` but runs in the face's own page, so a face's script can forge it, and a face of trust MODEL or more that a brain wrote may thus start own turns at the window's trust within 2 s of a real gesture, a known limit in AGENTS.md), at MODEL trust or it is held; a definition with a hard credential in it (`Vault.hard_leaks`: a vendor key, a PEM block, an environment value) is refused when web text shaped the turn, and kept on the user's own turn (they asked for it, and `ui.tmk` is private). A typed `:app DIR` is never refused for what looks like a credential. A window, a click or a key
can only open an app that is installed, and so can a brain answer that web text shaped (`_do_open_app`: no install, no key mapped); an open window is raised, un-minimized and given the keys, and so is a new window that the user's own act made a brain open (a web-shaped turn opens it where it is), and the answer says what the page then reported of its desktop (`Desktop.front`: "in front", still covered or minimized, or that no page told), never more; an app that ships is installed only by the user's own line or a clean answer. A frontend sends a window id, the frame's `rev`, a block id, an item index, a key or form values (and, for a table row or a tree item, what was done: `act`, "click", "open" for a table row double-clicked or entered, or "toggle" for the arrow of a tree item; a block that has no meaning for it ignores it), never a command or an
expression; the server takes the callback from its own copy of the frame (the last eight are kept; an older `rev` is ignored). Every string of every frame is defanged before it is drawn. A frontend that
cannot draw a frame calls `Desktop.fault`, which puts the app's previous definition back (`UILayer.revert`, from a rollback slot, so without a new trial) once for each change made in
this session; a revert that cannot be made closes the window.

**What a definition may make the host do is bounded where it is done.** Every event, frame and `check` of an app runs in the kernel's `app` builtin on the lane (`tmk/applane.py`), and the lane stops one that spends more than `LIMIT` kernel tokens (24 million, about 500 ms): it changes nothing and the window says "the app took too long" (a frame that ran out is never a reason to send an installed app back). A value an expression makes holds at most 20,000 values counted as a tree, so sharing parts cannot make a walk that never ends, and the arena of an event is small and fixed. A caller waits at most `WAIT` (2 s) for its event, so a lock held across one (the desktop's sync lock) is held for that long at most; the first event of a process waits up to `START_WAIT` (60 s) while the engine opens. A definition's `check` is split into events of at most 16 KB and about 9 million tokens (`apps.lane_check`), so one of any size up to 64 KB is checked in pieces; the desktop opens an installed app without checking it again. The bounds are tested in `tests/test_app_builtin.py` (the tokens of each kind of event, the sizes of the values) and, at the host, in `tests/test_apps.py` (a runaway handler, a definition near its size limit). The heaviest bundled app is sysmon: its frame takes about 12 million tokens of the 24 million with sample data. What stays outside it: `:forget` and `snapshot` hold the sync lock for as long as the windows they walk take to draw.

### The new desktop (`/desk/`, `desktop/`, `tmk/web/desk/`)

`/desk/` serves static files (`webui._static_desk`, same Host check and a content policy that adds only `font-src 'self'`) of unkernel's browser desktop (MIT), built from a pinned
commit (`desktop/PIN`) with our overlay (`desktop/overlay/`) by `desktop/build.sh`: it fetches their source into a cache, installs from their lock file with scripts off,
and bundles with a config of ours that swaps a few of their modules (`vite.config.ts` lists each with its why, and a text of theirs it changes must be there or the build stops).
There is no Linux in the page: their SDK, Wayland link, data disk and Settings/System windows are swapped for stand-ins with the names the rest of their page imports, and their
shortcuts, the prefix's help and the desktop's menu keep only the Terminal, the launcher and the window snaps. Ctrl+A in a text field selects all (the prefix is armed off a field).
None of their files is edited. The build is committed in `tmk/web/desk/` (under 1 MB), so tmk needs no Node to run; `desktop/BUILT` holds two hashes (`desktop/sources.py`), of what it was built from
and of the files it made, and `tests/test_desk_build.py` fails when the overlay, the pin, `style.css` or the icon table (`desktop/overlay/icons.ts`) changed without a new build, or when a built file was edited by hand.
`bridge.ts` is the only glue: the token, `/api/*`, the event stream, the Terminal window and the windows of the apps; `apps.ts` is the launcher's and the dock's list; `settings.ts` holds what a person
would later change by asking tmk (words, limits, the Terminal's name, id and size), so that it can come from tmk as data. The renderer is `tmk/web/blocks.js`, loaded by the page from tmk's server when it runs
(it is not in the build), it also holds `paintFrame` (a frame drawn into a window in place, so focus, caret, open selects, scroll places and lists that fill stay), `fillLast`,
`sendEvent` and the key names (`keyName`, `typing`), used by `bridge.ts`.

Rules of the glue, each with a test in `tests/test_desk_page.py`:
- *Names.* The Terminal's id (`tmk-os-terminal`) has a hyphen after `tmk-os`, which no app name has (`apps.py` NAME), and an app that gives a name tmk does not make is left out of the list, never breaking it.
  The Terminal's icon and name are not for apps: a title or a field label that reads as "Terminal" or "tmk>" (case, accents, spaces, signs, a few letters of other scripts folded; a rule of looks, not a proof)
  is shown as the app's own name, and its icon is the apps one. A window that web text shaped has `[web]` first in its title, in the launcher and in the dock, so a title bar that cuts a long title keeps it.
- *Focus.* The window that the manager calls focused holds the browser's focus (a click on a title bar or a dock tile moves it), so it gets the keys. A press in an app's face (a sandboxed frame, where the page never sees the pointer)
  raises its window too: the face's bridge says `gesture` with `down` at a real `pointerdown` and `blocks.js` `raise` asks the page to focus that window (only with a user activation and the frame holding the focus, so a face can raise only its own window). A window that tmk opens by itself does not take the focus
  (a person may be typing) and opens under the others, in the place that they cover least; one that the user's own act made come (a click of this page, a typed line, a brain's app or card made in answer to the user's own line: `Cockpit._front`) does. A snapshot changes neither focus nor what is minimized.
- *Keys.* `keys` of the desk file take any name of `[a-z0-9+-]{1,24}` but `f1`, `f10`, `esc` and `ctrl+c` (`uilayer.KEY_NAME`, `RESERVED_KEYS`; `f2` to `f9` and `meta` have defaults); `meta` is the Windows key pressed and let go with no other key, pointer press or loss of the page's focus between (a face's frame sends both up), and by default opens `apps`, the launcher (again closes it). Meta with another key is left alone, and so is a press held longer than `LONE_MS` (400 ms, `desktop/overlay/meta.ts`: a tap). A window manager that grabs Meta before the browser (Hyprland with a lone-Super bind) never lets the page see it, and one that takes a Super chord itself (SUPER + a drag, a SUPER + key bind that leaves the focus where it is) can give the page a press and release with nothing between, which the cap tells from a tap but not always; `echo none > /etc/keys/meta` (or `echo apps > /etc/keys/f7` and the key left to the manager) frees it. In a face's frame the Meta press and release go up on the frame's focus alone (`blocks.js` `fromFace`: Chromium gives a modifier key no user activation, crbug 709765), and never make the "tried to act without a click" note.
- *Snapshot.* A message with a `gen` counts only when newer than the snapshot's or the last applied; while a snapshot is on its way (at most 10 s) the messages wait and are applied after it.
- *Questions.* An `ask` event (a held list, a host) is written out in the Terminal (why, each action, the held text, the words that answer it, typed as in `--tui`, and a button for each that sends the same line with the question's number, once the question has been on the screen half a second), once, and not when it is over by the end of
  the replay of a reload. The Terminal is opened, restored or raised for it, and takes the keys only when no field or window of the person's has them. `:approve` is not sent while the page shows no question. A card (`ui` event) opens as a window (`desk_open ui:ID`), one per view, and takes no focus unless the user's own act drew it (`own` on the event). A 401 ends the stream with a message and
  ends the busy state; a new address pasted in the same tab (`hashchange`) is taken, leaves the address bar and starts the stream again.
- *Log and size.* The Terminal keeps 1000 lines, a reader who scrolled up stays where they are, and the page's own errors (`KW.report`) are said there (the top bar's error button is hidden). A window that the
  manager made smaller for a smaller page goes back to what it was when the page grows. The Dock is the state of the shipped panel app `dock` (`packs/apps/dock.json`, `"panel": "dock"`: `tiles` and `offered` in `/apps/dock/state`, the handlers `pin`, `unpin` and `move`; an installed app is offered a tile once and a tile that the person took off stays off). The Dock is that app's own face (its CSS and script draw the shelf, the squircle tiles, the magnification, the bounce, the labels, the menus, drag to reorder and off, the recents, `left` and `right`, autohide; its settings `size magnify position autohide bounce recents indicators` are state files too), so all of it changes from inside tmk. The page keeps only a strip (`desktop/overlay/dockstrip.tsx`, which replaces unkernel's `Dock.tsx`): it places the face's frame over the desktop with a clip-path to the part that takes the pointer, leaves the room the face says (`--dock-l/r/b` on `#desktop`), draws the blur under the shelf, tells the face what only the page knows (the windows, minimized and focused, and the apps' pictures: `w.page`, merged into the face's state), and does what a click asks of the windows (`act`: open, show, hide, close, undo, remove, the launcher). The messages `dock`, `bar` and `act` count from the dock app's frame only and `act` needs a gesture like a call; a tile's pin, unpin and move are the app's handlers, called through `/api/desk_call`; `desktop/overlay/dock.ts` (which replaces unkernel's `pins.ts`) keeps the list for the launcher's Keep in Dock. A panel app is in no window list, does not count in the cap of windows, cannot be closed and is not in the list of apps (`tmk/apps.py`). It runs from its shipped definition and is never installed (no row in the history, so `:undo` leaves it); only a shipped app can have the key (`PANELS`).

It is the page: `/` answers a 302 to `/desk/` (the `#token=` fragment of a bookmark survives it), and `ui.url` is `/desk/#token=...`. What the old page had and this does not: the settings menu (a write of `/etc/style` does it), pop-out windows, and the stats, brains and pins panels (the terminal has them).

### What the frontends share: `Metrics` (tmk/metrics.py) and `Theme` (tmk/theme.py)
Neither is part of a turn. A frontend that does not use them loses its colours, nothing else (the stats are the app `telemetry`).
- `Metrics(cockpit).snapshot()` counts from the events, one object per frontend: turns by kind, tokens and tok/s per turn, latency per
  command. A turn is `brain` when a brain was asked (a `status` with `working`), `local` when only the kernel printed, `other` for
  `:meta` lines, `curl` and refused lines; the local share leaves `other` out. A turn's tokens are the larger of what its events
  say and what the context grew by, since a build reports none.
- `theme.Watcher().poll()` reads `~/.local/state/omarchy/current/`. The files are the user's, so only `#rrggbb` colours, a plain font name
  and a size of 5 to 40 points get through, and `Theme.ink` corrects a text colour with less than 4.5:1 contrast. The terminal uses
  `ink` (its font is the terminal's own); the desktop loads its mapping onto unkernel's variables as `/desk/theme.css` (`Theme.desk_css`).
- The function keys of `--tui` are `/etc/keys` (`tmk/uilayer.py` `DEFAULT_KEYS`: F2 `app:telemetry`, F4 `app:brains`, F5 `app:layers`); only help, canvas and the apps list are panels (`tmk/panels.py`); the rest are apps in windows.
- The brain trace (#33) is the app `calls` (`:app calls`; no default key, `echo app:calls > /etc/keys/f7` gives it one), drawn from the fact /sys/calls.json (labelled web). `BrainLog` (`tmk/brainlog.py`, `Gate.brainlog`)
  is a ring of the last 20 calls, memory only: `Gate.ask` opens each call (label turn, app, sleep or evolve, and the turn's id; a request of an app belongs to no turn: 0), the transports tell it the thinking and
  text through a sink (the log scrubs each text as it takes it in, a stream's pieces together, so a key split between two of them is found), and `Cockpit._emit` adds the turn's own output, error and status events as steps (only when the turn has a call in the ring; only the line shown, scrubbed whole before it is cut; a fault there never breaks the turn). One lock; `snapshot()` gives copies.

### `Runtime` (tmk/runtime.py)
The live weights, on the state dir of Milestone 2.
```python
Runtime(state_dir, threads=1, turn_max_tokens=35_000_000, turn_timeout_ms=0)
.run(cmd) -> dict                     # {"text", "tokens", "seconds", "missing": [names], "aborted": str | None}
.details(path=".") -> list[dict]      # [{"name", "type": "dir"|"file", "size"}] from the kernel's own ls + stat
.put_files({path: data}, parents=False, watch=None)  # bytes straight into the files (no kernel line, no tokens), all or none, under the session's scopes, write-ahead as `put` rows (one write and one fsync for the batch); ValueError over FILE_MAX (128 KiB), on a control byte, or when the policy refuses
.build(name, source, usage="", by="user", tag=None) -> dict          # tc -> tas -> verifier -> dry run -> POST -> live splice: {"ok", "stage": "name"|"write"|"tc"|"tas"|"post"|"done", "error", "post", "aborted"}
.edit_tools(edits, by="user", reason=None) -> dict   # ("remove", name), ("rename", old, new), ("build", name, source[, usage[, tag]]) in order, one swap_tools: same result shape as build(), stage "plan"|"swap" too
.swap_tools(entries, by="host", reason=None) -> dict          # the whole journal replaced at once, checked cold, rolled back on any failure: {"ok", "error", "post", "seconds"}
.state                                # the userfs.StateDir
.tools() -> set[str]                  # grown tools only
.commands() -> set[str]               # everything the kernel can dispatch now, grown tools included
.paths(prefix) -> list[str]           # for Tab completion, from a cached listing (never runs the kernel mid-keystroke)
.cwd() -> str                         # the kernel's working directory as of the last listing (instant, like paths())
.cancel() -> bool                     # aborts the running kernel turn; its state is rolled back
.notes -> list[str]                   # what the user should know (a damaged or set-aside file, a moved tool, re-run lines)
.stats() -> dict                      # tok_s, context_tokens, instructions, tools, weights_mb, post, refreshes, engine_mb (None off Linux),
                                      # dma_reads, dma_read_bytes, dma_writes, dma_write_bytes (this process, tmk/dma.py)
.layers() -> list[dict]               # the Base ROM and every *.tmk of the state dir; type from the 64-byte header
.engine() -> dict                     # one row of the fact `engines`: role, pid, device, threads, tokens, busy_s, tok_s, busy, window_s, rss_mb
.close()
```
- **Engines and their counters.** Every engine of the process that has a `role` (`Runtime(role=)`: `live` is the cockpit's, `lane` the app lane's, `bar` the input bar's, `shadow` an arena copy) is in `runtime.ENGINES`;
  `runtime.engines()` gives one row each, the live one first, and is the fact `/sys/engines.json` (`tmk.engines`) beside `apps`, `[{name, tokens, tok_s, open}]`: what each app has cost the lane since tmk started
  (`Instance.tokens`, kept by `Desktop` across closed windows; an event the lane gave up on is booked as the whole `applane.LIMIT`, so this is the one charged figure; the engine's own `tokens` are measured). Measured: `tokens` and `busy_s`
  are sums over every line the engine ran (`Runtime._spend`: the session's own `generated_tokens` and `wall_seconds`, so a line taken back counts its time and no tokens; the boot of the engine is no line), `device` is the flag the
  engine was started with (`Session.device`: a live shell is always `cpu`), `pid` and `rss_mb` are the process's. `tok_s` and `busy` (the share of the time inside a line, 0 to 1) are over the last `Rate.WINDOW` (5) seconds
  of readings of those sums: no timer, a reading is the sample, and `window_s` says how long it measured (the first reading after a quiet gap averages the gap; 0 at rest). Cost of a reading: about 50 microseconds, 400 bytes of JSON; an
  app that binds it reads about 280k kernel tokens a tick on top of its own (measured), so bind it in the tab that shows it and not for every frame.
- A cancelled turn reports `aborted: "cancelled"` (`run`, `build`, `edit_tools`) or raises (`details`). `put_files` cannot be cancelled: it is one write that
  is done or refused, never half a file. A missing path raises `FileNotFoundError`; a state dir in use raises
  `StateLocked`; a line over 511 bytes raises `ValueError`.
- **One way in.** Opening, refreshing a long session and replacing a dead engine are the same step: boot, load `user-fs.tmk` into the VFS,
  re-run the pending lines. A refresh syncs first.
- **Nothing is lost between syncs.** Every state-changing line goes to `<state>/pending.json` before its answer is shown. So does every `put_files`, as a `put` row for each file (the path, its bytes in base64 and the scopes, in the order of the lines); the next open writes it again. The file
  carries the tag of the saved files it ran on (`UserFS.tag`), so after a kill in the middle of a sync the lines are dropped
  instead of run twice. Lines that stop the engine are set aside in `pending.json.failed`, and so are lines dropped because a damaged
  `user-fs.tmk` was replaced by an older slot (a second one gets a unique name; nothing is overwritten). The tag is read from the
  saved file at open, never from a dump a hot swap made.
- **A kill or Ctrl+C at any instant loses nothing acknowledged.** A line that was interrupted in the middle leaves the engine out of
  step, so `LiveShell.dead` (process ended or interrupted) is true, it is asked nothing more, and `close()` only kills it. The
  next operation opens a new engine and the pending lines bring the session back. A scan the watchdog aborts after a line that ran
  does not undo that line: the old completion cache stays.
- **No size limit on open.** The files are built into the host VFS, not typed or written into the ramfs; a big file costs no read
  until a command reads it.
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
- `build` refuses a name that is a command already: the first splice of a name wins in the dispatch chain, so a second one would be dead code.
  A grown command is replaced, renamed and removed through `Runtime.edit_tools` (below).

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

**A compiled tool can store only in tool RAM.** `tc` never emits a raw store: every write is `tool.store8 0` or `tool.store 0` (2 and 5 tokens), which write each
byte when its address is inside tool RAM and do nothing otherwise (a word across an end of tool RAM writes the bytes inside; the exported `tmk_sb` and `tmk_sw`,
which old saved tools still call, drop it whole). An assignment used as a value gives its value through local 1; `tc` also writes `local.addi` for `i++`,
`++i`, `i--`, `i += K`, `i -= K`, `i = i + K` on a local. In `tas` source: `local.addi I,K` (one operand, a comma and no space: the local I below 64 and the constant K in 24
signed bits, else "bad arg"), `tool.store8 0`, `tool.store 0`.

**The verifier** (`verify_body` in `tmk/tas.py`, one linear pass over the frame; `verify_append` in `tmk/splice.py` also checks the packed index of every `local.addi`)
refuses: any op outside its table (`output`, `input_base`, `halt`); a raw `i32.store`, `i32.store8` or `i32.store16`, unless the tool was typed in `tas` (its journal
entry has no Tiny C `source`; that rule is as it was); an extern that is not an export of the kernel (the tool ABI, `funcs` of `ksyms.json` with `nparams` and
`nresults` taken from the wasm types; `ext_dispatch` is not in it); a stack that is not the same depth on every path to an instruction, that goes below its function's frame
(a function starts with its parameters: the `local.set`s it opens with, none for the tool's own entry) or is not 1 deep at a `return`; and a local index of 64 or more,
`local.addi`'s included. Code that no path reaches is not counted. A frame saved by the earlier `tc` (calls to `tmk_sb`/`tmk_sw`) passes. A wild pointer, an index past an array, a write into `argv` or
into the kernel's tables therefore changes nothing outside the tool. Loads are not checked (a tool can read kernel memory, and
cannot write it). Tool RAM is zero at each start: `tmk_ram` zeroes it, except for the first tool dispatched in a kernel's memory (a peek takes the flag back), which finds it zero from boot. Limits: a source file of up to 128 KiB, of which 24 KB (dense) to 34 KB (ordinary) of code, since `tc` writes at most 128 KiB of assembly,
1000 functions and globals, 16384 `tas` instructions, 4096 labels, a program under 2^17 instructions in all. Cost of a build:
`tc` and `tas` together 2700 to 4050 tokens per byte of code. An old tool (one function, no arguments) builds as it
did, and a state dir made by the build before #23 keeps its files, built tools and `/src` tools on the new kernel
(`tests/test_tc_tools.py`, `tests/fixtures/old_state`).

### Files: the host-backed VFS and the tools that write ([#42](https://github.com/bmaltais/transformer-microkernel/issues/42))

**The boundary.** With a state dir the files are not in the kernel's ramfs: the kernel keeps an fd table and transfer buffers, and every file call
(`open read write mkdir unlink stat readdir path rename pipe`) stops the engine at one point (`vfs[]`, a store of byte 6), is served by `VFS.call` in
`tmk/vfs.py` and goes on, with no token cost and no turn boundary. So the limits of the ramfs (32 inodes, 15-byte names, 128 KiB files) hold only for the
batch engine and a `LiveShell` without a state dir (`vfs[0] == 0`: the ramfs, unchanged; `persist` files still go there). With a state dir a name has up to 255
bytes, a path 4096, a file up to 2 GiB and the count is not limited, except by the policy's quotas (`fs_bytes`, `fs_files`: `None` is no limit; a
`policy.tmk` without them is valid and has the same bytes and hash; `narrow` takes the smaller; refused growth gives -4). A state dir already over a
quota opens whole: the quota refuses growth (a new name, a longer file), never what is loaded, a removal or the host's own scratch (`VFS.unscoped()`).

**Rules of the calls.** A path that starts with `/` is read from the root whatever the working folder; a relative one needs the folder to be there (a
removed working folder fails relative paths only, and `cd /` leaves it). `..` out of a folder the read scope forbids answers -3 whether or not the name
exists. A path over 65535 bytes (the index holds its length in 16 bits) is refused when it is made or when a folder with deep children is moved there. A read gives
what was asked or what is left of the file (never a short count in the middle), two writers of one file land in the order they wrote, and a truncating
open sends the file's other writers back to offset 0 (no hole; the ramfs does the same). A command that streams its input (`head`, `tr`, `grep`, `cat` with no
argument) reads a file only up to the size it had when the command began, so `head f >> f` ends; a pipe or the console has no bound. A folder listing leaves out
what was made after it was opened (OPEN answers where the new ids start, the kernel hands that back with every READDIR of that descriptor), so a tool that makes files beside what it lists comes to the end. DEL (0x7F) is a file byte, as for a typed line and
`write` (the console is not given it by `tmk_write`). At open a boot (weight-native) file under a path the user's index made a file is skipped, the user's name wins.
A sync also collects the chunks that no index ever named (the spills of an aborted turn, a file made and removed in one turn), never mid-turn and never what the
undo log holds, and writes `user-fs.tmk` again when it went missing.

**What a big file costs.** `cat`, `>`, `>>`, `cp`, `mv` and `head` move whole buffers, so 2 MiB takes milliseconds. A command that looks at every byte pays for
each one (`wc` about 150 tokens, `grep` about 290), and a user command may use `HARD_TOKENS` (35M): `wc` ends at about 230 KiB and `grep` at about 115 KiB
with "aborted: max_tokens", the files as they were. Those two limits are the turn budget's, not the filesystem's.

**The mount seam.** A node is an object with a small interface (kind, size, lookup, names, create, remove, read, write, truncate); `VFS.mount(path, node)`
grafts a node at a path. A host folder behind a virtual mount (M7) is one more node class and a policy scope, with no kernel change.

**On disk.** `user-fs.tmk` stays the one layer (manifest, checksum, slots, atomic replace). Its payload is `UFS2`: the records of `UFS1` plus kind 3
(`K_BLOB`: size and chunk hashes) for a file over 4 KiB. A file is cut in 64 KiB chunks kept as `<state>/blobs/ab/<sha256>` (immutable; written to a temp
file, fsynced, renamed; the hash is checked at every read). A sync writes and fsyncs the new chunks, then the index. `UFS1` is still read. A missing or
damaged chunk fails its reads with -5 and a note at open; the other files stay.

**Scopes and hooks.** `policy.read` and `policy.write` bind every call of every line, typed ones too (a refused call gives -3, `E_POLICY`; the shell
says "denied by policy"). Before a path changes, `VFS` tells `on_write(path)` (once per path per turn: create, mkdir, cut, store, and the new name of a
rename), for a rename `on_move(old, new)`, and `on_remove(path)` for every path taken away (unlink, `rm -r`, the old name of a rename: no content is written, so the watch checks it and labels nothing); an exception in a hook refuses the call. `rm -r PATH` is one UNLINK with `b` = 1: the VFS checks the write scope and calls `on_remove` for every path of the subtree, folders after what they hold, before the first change, so one refusal (or a mount below) removes nothing of that operand, and each web label under it goes with its file. `tmk/policy.py` reads `rm -r X` as a write of `X` (`Effects.removes` says only an `rm` names it, so a web line does not label it ahead), which the scope check holds to the whole subtree (a scope is a list of folders: one that holds `X` holds all under it), so a recursive `rm` outside the write scope is refused before the kernel runs it. The cockpit's labels live in these hooks (`Gate.begin` and
`Gate.end` wrap a line; the typed console calls the same two, so its lines keep labels too). The scopes also bind what the host shows: `ll` (`Runtime.details`)
answers "denied by policy" as `ls` does, and a brain's prompt lists only folders the session may read (`Runtime.names`; `Runtime.paths`, the user's own completion, stays
whole and never reaches a brain). A trial copy of the session (`Runtime.snapshot`, used by every `Shadow`) gets a `policy.tmk` of its own with the live scopes and quotas.

**A tool that writes.** Tiny C has `fopen(path, mode)` (0 read, 1 truncate and create, 2 append and create), `write(fd, buf, n)`, `unlink`, `mkdir`,
`rename`, `opendir` and `readdir` (tools `cp` and `mv` in `tests/tc_tools/` are grown through the normal path). They are the kernel's own tool ABI
(`tmk_fopen` ...), and the same VFS and scopes serve them. A tool's `tmk_write` alone cannot reach a file: fd 0 and the `<` file are read-only, fd 1 is the
console, a pipe or the `>` target the line shows, and a descriptor that a tool opened with `tmk_open` is read-only (`tests/test_vfs_live.py`). So a tool is a
**writer** when its frame calls `tmk_fopen`, `tmk_unlink`, `tmk_mkdir`, `tmk_rename` or `tmk_wfs_open` (`tas.writes_files`, from the frame's externs, in
one function; a frame that cannot be read is a writer; a name or a source text never decides). What a writer changes:

| where | rule |
|---|---|
| `policy.line_effects` | a line that runs a writer writes "anywhere": it needs `/` in the write scope, as a `>` to anywhere does; a typed line is bound at run time by the VFS instead |
| `Gate.judge` | the trust a `>` needs: a brain's line runs, a line the web shaped is held for `:approve`, a typed line runs |
| labels | when the line is web (a web label is read by any grown tool, so it is common), every path the line writes (also by rename, and a folder it makes) is labelled web before the data lands (`Gate.watch`, the VFS hooks); a label that `claim` put on a folder only for the length of the line never covers what a tool writes there (`Watch.temp`); a rename carries the old path's label to the new one, on any line; a path that is gone loses its label (`swept`); a path that cannot be labelled (over 4096 characters) is refused |
| names | on a web line, a path a tool makes whose last part the line does not spell (and that did not exist) is marked in a second document, `/sys/name-provenance.json` (`Gate.names`, a `Labels`): a tool can cut a page into file names. `ls`, `ll` and `pwd` that print such a name have web output trust (`Gate.web_names`, `Effects.names`), and a brain's prompt leaves them out and counts them ("2 names from the web not shown": `Gate.shown`). A rename carries the marks under a folder, the new name is judged by the line; `:trust PATH` clears them |
| reflexes | a line that runs a writer is never made or replayed as a reflex (`Runtime.reflex_commands()`) |
| evolution | `:evolve` refuses a writer before any brain is asked (it compares what a tool prints and costs, not which files it changes: a version that no longer wrote would win); a candidate may not be a writer, and no new tool is built one; trials run on copies held to the live scopes and quotas; the live check skips a case with a writer anywhere in it (`session.READ_ONLY` holds kernel commands only) |
| the splice gate | a writer's dry run and test run on a throwaway VFS in a temporary folder, so no file of the user is touched; the kernel's own probe (`ls`, `cat` of the test files and `post`) then runs on the ramfs, so a tool that corrupts kernel memory is still refused |

**Where a write stops.** A write that does not fit the quota is refused (-4) and the file keeps what was written before: a `fopen` with mode 1 has already
emptied it, so a tool that must not lose the old content writes a new file and renames it over the old one (`cp` in `tests/tc_tools/` does: the copy goes beside
the target, so `cp a ./a` keeps `a` and a failed copy leaves nothing; `cp` and `mv` refuse a path over 4090 bytes, never cut it). A tool that fills the quota with files is stopped at the quota, not at the end of the loop.

### `dialect` (tmk/dialect.py)
```python
@dataclass(frozen=True) class Intent: kind: str; text: str = ""; source: str = "native"
interpret(line, known) -> Intent
# kind: "run" (text = kernel line) | "details" (text = path) | "fetch" (text = curl arguments) | "ask" (text = prompt)
#       | "remember" | "recall" | "forget" (M4; the cockpit acts on them only with a memory layer, else they are plain "ask" lines)
# source: "native" | "bash" | "powershell" | "english" | "forced"
memory_subject(line) -> str | None                     # "my editor" for "what is my editor?" (also what's, who is/'s; my or our; not "where")
```
`!cmd` always goes to the kernel, `?text` always goes to a brain.

### `brains` (tmk/brains.py)
```python
@dataclass(frozen=True) class Attachment: name: str; mime: str; data: bytes
class BrainError(RuntimeError)                         # message never contains a secret
class Brain: name, vision: bool, cost: float, context: int, streams: bool;  ask(system, prompt, attachments=(), cancel=None, on_event=None) -> str   # one call, no memory
                                                       # chat(conversation, system, prompt, images, cancel, on_event=None) -> str: one question of a Conversation
load_brains(path=None) -> list[Brain]                  # TOML registry; without one: claude -p when it is on PATH
model_from(raw) -> (model, effort, note)               # the first line of /etc/model (bytes or text), `MODEL [EFFORT]`: DEFAULT_MODEL "sonnet" and no effort when empty or missing; a first word that is not a model name (it must start with a letter or digit, so it is never a CLI flag) is sonnet with a note; an effort not on the scale (`_EFFORTS`: none minimal low medium high xhigh max) keeps the model, drops the effort and gives a note
use_model_file(brains, raw) -> note                    # sets `ClaudeBrain.default` and `.default_effort` of every claude brain; `.using` is the entry's `model` or that default, and `--model` is always passed; `--effort` comes from the entry, else the file, and is left out when neither says one
Brain.ask(..., model=None, effort=None)                # a call's own choice, checked (`_over`: a model name or a word of the scale), for that call alone; `Gate.ask` and `Conversation.ask` pass it on only when given. claude: `--model`, `--effort` (none and minimal round up to low); openai: `model`, `reasoning_effort`; command: the argv words `{model}` and `{effort}` (a hole nothing chose is a BrainError)
classify_task(text, attachments=()) -> str             # "vision" | "build" | "ui" | "command"
class Router(brains, store, rng=None, clock=time.time, scrub=None)   # scrub: the gate's; `record` stores nothing it did not scrub
.rank(task, vision=False) -> list[Brain]               # best first; [] when none can take it
.record(brain, task, ok, seconds, why="")              # persisted in /sys/scorecard.json; `why` is scrubbed, and an evolution keeps a constant there, never what a tool printed
.correct_last()                                        # the user retried or corrected: the last pass becomes a fail
.scores() -> list[dict]
```

**Streaming** (#33). A brain with `streams = True` takes `on_event(kind, text)` (kinds `thinking`, `text`, `usage`) and tells it what it does as it reads; the gate gives it one only then, so a brain written
without the keyword still works. The sink only watches: what a call returns, cancel, the deadline and the errors are the same, and one that raises is ignored. Claude runs with `--include-partial-messages`
(text and thinking from `content_block_delta` lines, the whole `assistant` message only when no delta came; the `result` stays the only source of the answer); a command brain's stdout is read in chunks
(an incremental UTF-8 decoder); an HTTP brain sends `stream: true` only with a sink and reads `text/event-stream` (`reasoning_content` or `reasoning` deltas are thinking: one of them shows). A plain answer
is read as ever; a 400, 404, 405, 415, 422 or 501 to the stream request is asked again without it, within the first request's limits, and remembered when that retry answered 200. The read stops at `[DONE]`; a stream whose
`finish_reason` came stands as the answer when only the end of the connection is missing (a limit ran out or it broke); one that ends with neither is a transport error, never half an answer. The size limit
(`MAX_RESPONSE_BYTES`) is on the assembled text plus thinking; the raw stream, an unfinished line and one event have bounds of their own (64 times as much for the stream). A brain's `timeout` is how long it may stay silent (no stdout chunk, stream line or HTTP data; each sign of life starts it again, `_Patience` in `tmk/brains.py`), and one answer may take `MAX_ANSWER` (20 minutes) in all; the error says which ran out. Cancel and the limits shut down the socket
`connect()` made (http.client drops `conn.sock` after an HTTP/1.0 or `Connection: close` answer), so a local server stops generating; the response is closed at the end. Odd data from the server is ignored; whatever else
kills the reader thread becomes a `BrainError`.

**Conversations** (`tmk/conversation.py`). The cockpit keeps one `Conversation` per brain, made at that brain's first question and ended only by `:clear`
(or `--one-shot`, which keeps today's fresh call per question). It lives in memory, never on disk. tmk's own list of exchanges is the truth; whatever the brain
keeps open for it is a cache of that list. The claude brain keeps one `claude -p` process (stream-json in and out, the same isolation flags as a one-shot call, an empty folder of its
own as cwd, a process group of its own); any failure, cancel or timeout kills the group, and so does a process found out of step (a `result` or the end of its output waiting unasked), and the next question starts a new process whose first message carries the record. An
HTTP brain is sent the record as messages each time, a command brain as JSON lines (so quoted web text cannot forge a turn). A question that was cancelled, failed or timed out is not in the record.
`Gate.ask` takes the conversation where it takes a brain, so the policy and the count run for every question; what is sent again is the record as it was (a brain sees what the user typed, like Claude Code's model). The system text stays the one the conversation began with; when it changed (a grown command), the next prompt starts with the lines that are new.
The "Recent turns" block shows only what the brain has not seen (the kernel output since its last answer, what another brain said); the trust still counts every turn.
When the actions of a recorded answer did not all run (the user cancelled, a hold was not approved, a failure was not repaired), the next question that is not a follow-up of the same
turn starts with one fixed host sentence that says so (`UNFINISHED`; no outside text in it); `:approve` that runs everything clears it. A brain's error text never goes to the next brain:
it is told only "<name> could not answer" (the text is for the user and the scorecard), in one-shot mode too, added to the failure the brain before it was told (a compile error is not lost to a later brain that merely could not answer); a brain's own failed answer replaces that earlier failure. The turn's one error, "no brain managed it", names every brain asked and why each failed, in order.
Size is estimated the same way for every brain (bytes / 3, 1600 per picture) and compared with its `context` (at least 8000 tokens: the system text alone is about 3700); over it, or after two refusals in a row, the cockpit starts the turn
by compacting: the record becomes a short recap written by the host (no brain is asked; it holds no kernel output, so the recent turns are shown again), with one status line. **The web mark belongs to the conversation**: it is lowered
before the question is sent that carries web text, so a cancel keeps it, and it survives a restart of the process, compaction and `:forget`. `:clear`, or a typed line whose answer would wait only because of it (`_forget_web`), ends it; `:trust`, `:approve` and
`:forget` do not. **The model and effort of a claude brain** are the entry's `model` and `effort`, else the ones in the OS file `/etc/model` (`opus high`; the effort is optional) (a boot file with `sonnet`, so `ls /etc` shows it; the person, a brain or an app changes it like any file). The cockpit reads it
(`Cockpit._read_model`: the host's VFS, no kernel line, no tokens) at the start of each question to a brain, on the turn thread; the brain service's requests use the last value read. `ClaudeBrain.chat` ends a live process that was started with another
model or effort (`_Live.model`, `.effort`; a call's own choice counts as the brain's), and the next one starts from the record as after any other loss of the process. A file that is missing or cannot be read is sonnet; a line that is not a model name is sonnet and one status note, and an effort word that is not on the scale is dropped with one.
`:clear` also empties the recent turns (they would bring the old talk back); the screen, files, facts, reflexes and typed history stay. The fact /sys/scores.json (the app `brains`) shows a row per conversation, and the model and effort each brain uses.
Sleep, `:evolve` and every other background call are one-shot and never use a conversation.

### The brain service (tmk/brainservice.py, [#68](https://github.com/bmaltais/transformer-microkernel/issues/68))

The brain is a service of the system and apps are its clients. A client hands `BrainService.submit` a `Request` (its name, a message, up to 4 files, the hosts it names, its trust, whether the user's hand made it,
and a `live()` test) and a function to call with the `Reply` (text or a problem sentence, and its trust); the request runs on a worker thread of its own, beside the user's turns and the other requests. The module
knows no app, window or cockpit: the cockpit gives it the gate, the ranking of the brains, the system text, the network (a `Net` and a `NetAccess`, read at every use), a file reader and clocks.

A request asks what an `ask` with `into` always asked: the brain gets the message as data, as it is, and the answer comes back as written, the usual system text and the files, and answers with a `say`
or `fetch`es (any other action refuses the whole answer, nothing of it runs); each brain has `REPAIRS` repairs and `REQUEST_ROUNDS` (3) looks at what its fetches returned, then the next brain gets it. Nothing of it enters the
transcript, the recent turns, a conversation, the trace, reflexes, memory or the scorecard, and it neither drops a held list nor the question about a host: it is no turn and shows no text.

*Limits* (constants at the top of the module): 4 requests run at once, 2 for one client (a request that waits for the user's answer about a host holds no slot: it takes one again when it goes on), 8 more wait for each client (the next gets a sentence, no brain), and the clients take turns (an attended request goes before the
ones nobody asked for). What a client makes without the user's hand (`attended` false) has an hour's sliding budget: 30 for a client, 120 for all. A request has 5 minutes from the moment it starts (a brain call in
flight ends at the limit). The policy's brain calls per day count as before. `Ticket.cancel`, `stop(client)` (`:requests stop [APP]`, a closed window), `forget()` (`:forget`) and `close()` (the cockpit's) cancel: a waiting
request is dropped, a running one stops at once (the cancel event of `Brain.ask` kills a claude process) and `done` is not called. `done` is also not called when `live()` says the client has moved on, and the work
stops at its next step. A worker never dies silently: an unexpected failure is a `Reply` with a sentence.

*A fetch* of a request touches no per-turn state of the cockpit. It needs the policy and the URL check of `Gate.judge`, a network that is not closed, a host on what the user allowed for good or for the session
(`NetAccess.standing_listed`: never a host an own request reached `once`, which belongs to the turn running beside this) and the client's own `hosts`; a client that has no `hosts` list (`None`) may fetch from every host the user allowed
when its request is attended, and from none otherwise (and is never asked about one: a host a page made the brain pick is not the app's); an empty list is no host at all. `Net.fetch(permit=...)` asks all of it again at every redirect hop, read live (a `:net-deny` during a request counts). A refusal tells the brain, and the problem
of a request that came to nothing tells the user that the host is not allowed, that they chose not to allow it, or that the app has to name it in its `hosts`: no text of a window, the brain's rules or a problem sends them to type a line.
**A host the app names and the user has not allowed: an app of the user's own (no web text shaped it) fetches it with no question, for itself alone** (owner, 2026-12-15: `BrainService(own_host=)`, `Cockpit._own_host`; the user's list, the network switch and every other client are not touched, a redirect to a host the app does not list is refused, and a host the user refused stays refused; an app that web text shaped, and a host it does not name, are refused as before. A click of the user's own in an app's window to a host the app does not list is refused too: stricter than a typed line's "any host" on purpose (the safe direction: an app says in `hosts` what it fetches, and the user's own click does not widen it)). **Otherwise (a host the user refused, asked about again by their own click) it is asked, and the request waits** (`NetAccess` `Wants` keeps the hosts that requests wait for). The question is the one `:app DIR` puts (`Cockpit._ask_net`: the `ask` event, the words `session`, `always`, `no`), raised under the turn lock when no turn is on and nothing else waits for the user (the request asks again every `ASK_EVERY` seconds, so it comes when a turn is over; a turn that starts closes the window and the question comes back at its end). The answer allows the hosts (`NetAccess.allow`) and ends the wait: the request fetches in the same call, the window is neither closed nor reopened (the question of `:app DIR` still runs the open triggers again). `no` ends the request ("the user chose not to allow it") and is remembered: a request nobody asked for (a timer) gets the refusal at once, a click, key or form of the user asks again. Not asked: an app that web text shaped (`Entry.web`), a private address or a name that is not plain (`NetAccess.unaskable`), a host the app does not name, the network closed (`:net off`), a policy that refuses the host. A request that nobody asks for any more (`:requests stop`, the window closed) takes its question with it (`Wants.STALE`).

*Files.* `attach` holds absolute paths of tmk's own file system, read by `Cockpit._read_attached`: it waits for a running turn to end, not for one that waits for a brain (in slices, so a cancel or a close interrupts it; a request without files waits for
nothing), then, under the turn lock for the reads only, judges each path like a `cat` of it (the policy's scopes bind even a request at the user's own trust; the labels), reads it with `Runtime.read_file` (at most
10 MB) and gives back its bytes and the lowest label it read. The service makes an `Attachment` of it as `@path` of the terminal does (`brains.attachment`), puts a text in the same block as a typed
line's attachments (`prompting.attachment_part`), and sends a picture beside the prompt to a vision brain. A file that is missing, refused, too big or neither text nor picture is a problem sentence and no brain call.
The label lowers the reply's trust before anything is sent.

*Threads.* A request shares with a turn running beside it: `Gate.ask`, the vault, the day's spend count, the
router, the stores and the labels (each under its own lock), the brain objects (a one-shot `ask` keeps nothing), `Cockpit._system()` (reads of locked structures), `NetAccess` (its lists change under a lock
that `standing_listed` takes) and the telemetry's count of brain calls (the service counts its own). The turn lock is taken only to read files.

*The log.* `log()` keeps the last 50 requests: when, which app, attended or not, the start of the scrubbed message (one defanged line of 200 characters), the hosts fetched (a redirect's too), the brain, the seconds and how it ended; refusals of one client for one reason that follow each other are one line with a count.
`cat /sys/requests.json` shows it, `:requests stop [APP]` cancels, `:forget` empties it and stops what is out.

### `net` (tmk/net.py) and `netaccess` (tmk/netaccess.py)
`--net` is off by default. `Net(allow=(), hosts=None, lan=None)`, `.fetch(url) -> Response(status, type, body, truncated)`, `NetError`. Caps: 256 KB,
15 s, 3 redirects, GET only. A brain may only fetch hosts on `allow` (the cockpit adds, for a turn, the hosts of a brain's fetch on the user's own request, or of an answer the user approved; see below); a typed `curl` may fetch any host, the first one (`fetch(private=True)`) a private address too. Addresses that are not public are
refused unless the host is on `lan` (the same list as `allow` unless given apart). Both lists and `hosts` (the policy's) are read at every hop.

`NetAccess` (`Cockpit.access`; None in a bare cockpit = `net` alone) is what the user changes while they work: whether the network is on (`closed` after
`:net off`: nothing is allowed on its own), the hosts a brain may fetch with where each came from (`--net-allow` flag, `net.tmk`, this session, or one
turn's hosts, for that turn), and a log. It pushes `allow` and `lan` into the one `Net` after each change. The flag's hosts may reach this machine's own
network; a host added from inside reaches public addresses only unless the user typed `--lan`, or the turn is their own and no web text shaped it (below). `net.tmk` (`PACK`, subtype `net`, mode 0600, no rollback
slot, a damaged file is deleted: nothing is allowed) holds the saved hosts (64 at most) and the log of their changes (50); its manifest is constant
text, never a host. An allow that is saved is written first and applied after (a failed write changes nothing); a `:net-deny` whose write fails still takes the host out
of the session and says net.tmk holds it until the next write that works. `:net-deny` also takes a name exactly as `:net` shows it (a flag host such as `[::1]`).

Typed lines (turn lock, never recorded for prompts): `:net` (state, policy limit, each host with its source, the last changes), `:net on|off`,
`:net-allow HOST... [--save] [--lan]` (adds, turns the network on; a leading-dot wildcard only when typed), `:net-deny HOST...` (the undo).
`Gate.host_problem(host)` is the one reading of the policy's hosts for every fetch and every host added: `net = off` and a host outside the
policy's list (or, for `strict`, the flag's) refuse even the user's own line, and a saved host the policy now refuses is not used.

**Own requests (the question is gone), and the held answer.** The baseline is a Claude Code asked to curl something: it reaches any host, localhost and the LAN too, and asks before it acts on what it read. A brain's fetch of a host that is not on the list runs with no question when the turn is the user's own act (a line they
typed, or a click in a window web text did not make: trust at least MODEL and no html block) and nothing below MODEL trust shaped it (no page fetched, web file read, web-marked
conversation or app). `Cockpit._free_hosts` allows the hosts of the answer's fetches together (at most 4, a URL the gate refuses is none of them) before the first one runs, until
that turn ends (`NetAccess.begin_once` / `end_once`; a request of an app to the brain service does not see them, `standing_listed`), private addresses too (`lan`: localhost, `10/8`, `192.168/16`, `.local`; no `--lan`), and a host the user listed reaches the LAN on that turn
as well (`lan_once`). The turn's grant to reach the LAN is no `Net.lan` (an app's request would read it): `NetAccess.once_lan` goes to `Net.fetch(lan_extra=)` of the cockpit's own fetch. The grant lasts only while the turn has seen no public content: once web text shapes the turn (`narrow_lan_once`) none of it is left, and a redirect after a public hop gets the plain allowlist and no LAN, so a page can reach localhost or the LAN only with the user's `--lan`. Before that, a name has it on the first hop only; an address, `localhost` and a `.local` name keep it on later hops while every hop so far was local (`net.unmovable`: no outside DNS moves them). A reply that came from a private address on such a turn (a dev server on localhost or a host of the user's network) is no web text (`Response.local`: every hop connected to a loopback, RFC 1918, ULA, link-local or CGNAT address; an IPv4-mapped or NAT64 one is public): it adds no web cause and reads as LOCAL, so the next round may fetch another host of theirs as Claude Code would; a public page still counts. Any other new host is not refused: once a page is read, or when nobody began the turn (an app's ask), or a paste or attachment does not name the host, or the answer reaches more than 4 hosts, the whole answer is held in the orange window like
any action web text shaped (`Cockpit._unfree` says why; `_carry_out` calls `_hold`; nothing of it ran), and `:approve` runs exactly it with the trust its author had, so what it fetches and writes stays web-labelled and every action is still judged by the gate. `_m_approve` calls `_free_hosts(approved=True)`: the hosts of the held answer are allowed for that run only, public addresses
only. No question is asked mid-turn (its answer would start a turn that has forgotten the page), and nothing is widened for good. A private address on a turn that web text shaped is refused, not held (SSRF from a page): only `:net-allow HOST --lan` opens it. A paste (several lines) or an attachment may hold text the user did
not write, so only a host the text names literally is allowed; a single typed line or a click keeps any host. A typed `curl` that passes the policy check turns the network on (for the session) and may be a private address; after `:net off` it is refused until the user types `:net on`. `:app DIR` with `[permissions] hosts` still asks (`session`, `always`, `no`) after the install: that is an app's question, read as the very next line with no attachment.

### Reflexes and memory (M4, [#11](https://github.com/bmaltais/transformer-microkernel/issues/11))
Two optional layers on the host, `tmk/reflex.py` and `tmk/memory.py`, over one associative layer, `tmk/assoc.py`.

**What "weight-native" means here.** Each layer is a sparse key matrix plus a value table, read by hard attention (the base kernel's own
mechanism): a query is a sparse 0/1 vector of hashed features, a slot's score is its dot product with the query, and a slot fires
when the score equals both norms, that is when every position matches. For 0/1 vectors that is set equality, so the read is a dict
lookup with the same result. **The lookup runs on the host (`tmk/assoc.py`), not inside `tmk_engine`.** The commands a reflex fires run
in the weights as always. The layers are not spliced into the engine because: a splice is replaced or removed only by a swap of the
whole tool set (the first splice of a name wins), so there would be no cheap overwrite and no forgetting; the compiled circuit is valid only for the exact hash of the
non-ROM weights, and the program is capped at 2^17 instructions; a fact that passed through the engine stays in its KV history and
checkpoints. A lookup takes about 8 microseconds on 256 reflexes (the brain call it replaces takes seconds).

**Routing** (training-free: the score comes from the layer's own keys): dialect -> `reflex.tmk` -> `memory.tmk` (only "what is my X",
exact address) -> brain. A reflex hit shows a status line (`reflex: ls  (?... asks a brain)`) and runs each command through the same
`_perform` as a brain's action, so the events and kernel calls equal those of the brain-routed turn apart from status, `say` and
`brain`. A command that fails drops the reflex and gives the task to the brain, with what ran and the failure. A line starting with `?`
never hits a reflex or a memory answer, but still teaches, so a different answer overwrites the reflex. Attachments, UI callbacks and
mini-app asks skip both layers and teach nothing. **A line that answers a brain's question** (the previous turn's last `say` of a brain
holds a `?`) is no command: no reflex lookup, no memory answer, no learning, and English "forget X" goes to the brain. A meta line
(`:...`) and "remember that X" are unaffected.

**What may be learned.** Only a typed line (one line) without an attachment, answered by the first brain with its first answer (no repair), in
one round, with run actions only. A reflex is live after `REPEATS` = 3 identical answers, in the folder they came from (anywhere once
the same answer came from a second folder). The key of a line is its words with spacing collapsed, a final `?` or `!` and one final
full stop dropped (not the dots of a path: "files in .", "files in .." and "files in sub/.." keep them) and a leading capital lowered.
Never learned: lines that point at the conversation (it, that, again, undo, "the second one", ...), reply words as a whole line (yes,
ok, go on, continue, ...), corrections, what looks like a secret or holds a credential the vault finds (an e-mail address or a phone number does not count), commands the kernel does not know, `tc tas persist write post`, and
**anything destructive**: no `rm` stage, no output redirect (`>`, `>>`; `<` only reads) and no grown tool that writes files (`Runtime.reflex_commands()`). A brain answer to a typed line that cannot
be learned, or is not a clean first answer, drops the reflex that line had. An explicit correction ("no, ...", "wrong") drops the
reflex the previous turn used or taught. **Probation:** after a Base ROM change, and after any change of the remembered facts (new,
replaced or forgotten, by the user or a brain), every reflex needs one more agreeing brain answer to be live again, because the brain
saw the facts when it chose the commands. `say` is not replayed.

**Who may write memory.** The user (`:remember TEXT` takes any text; in English only "remember that X" or "remember: X", with an
optional "please", where X is one plain statement: no `?`, `,` or `;`, no sentence end in the middle, none of and, then, also, but), and a
brain through the `remember` action only when its text is quoted from the line the user typed in the same turn (`assoc.mentions`,
articles ignored): text from a file, a page, an attachment or a mini-app can never be promoted. Everything else in English ("remember
my cat is grey", "remember to buy milk", a compound statement) goes to a brain, which has the `remember` action. If the typed line holds
not, never or a word ending in n't, the brain's quote must hold it too ("quote the negation as well"). A brain's fact is stored unpinned
and never replaces one the user said; its status line names the text it replaced. A question and a text over 2000 characters are refused; so is a secret
from the sleep pass (a brain's secret-looking fact passes the quote rule, so it is kept only as typed). The user's own `:remember` and "remember that" keep a secret (it is their file: 0600, local): it is said once a session
that it is stored as plain text. A brain sees it as it is, like any text the user types: the facts block holds the fact with its value. What looks like a secret: password, passphrase, passcode, pin, api/secret/private key, secret or token (singular or plural) followed within about
six words by is/are/was/were or `:`/`=`, unless the next word makes it another thing (manager, budget, policy, length, limit, count,
usage, prompt, store), and well-known key prefixes. That is what looks like a secret, not a guarantee: other ways to say it ("my pin: it is 4821" is caught, "I use 4821 to open the bank" is not) pass as ordinary facts. "X is Y" (is, are, or `=` with a
space on both sides) has the address X, so "my editor is emacs" replaces "my editor is vim"; anything else has its whole text as
address. Addresses compare exact tokens (`assoc.tokens`: `c` and `c++`, `5` and `-5` differ). A memory answer is for "what is/are/'s
my X" and "who is/'s my X" only.

**MIRAS, the four choices.** Architecture: a fixed-capacity slot matrix. Attentional bias: hard dot-product attention. Retention:
half-life decay (`HALF_LIFE` = 200 writes) plus eviction of the weakest unpinned slot; the clock counts writes, so a month away forgets
nothing. Learning rule: the delta rule with a one-hot address, surprise-gated (a write of a value the slot already holds only
reinforces it). After every write the layer is encoded and decoded again and the fact must answer its own query from those bytes
(the "Learning by Distilling Context" check). Pinned facts never decay; all pinned and full: `LayerFull`, never silent loss.

**Forgetting.** A fact is erased only on an exact hit: `:forget ID` (an id is for `:forget` only), its subject address ("my editor"), or
its whole text; in English "forget that X" and "forget X" use the subject or the whole text, and with no exact hit the line goes on
as usual (to a brain). Words never erase, not even a single one: `:forget WORDS` lists the candidates (`id  text`) and says to type
`:forget ID`. A learned line is forgotten by its exact key. A forget erases the fact from the layer file, its rollback slots and its
quarantined copies, including older values of the same subject. A value that only a copy still holds (a replaced one) is found there by
its exact address or whole text (its whole text erases only that text, its subject everything of that subject); words that match only a
copy are listed with `-` as the id, and the hint is to type the whole text. The files are written first (the layer file, then the
slots, then the quarantined copies) and the in-memory layer changes last, so an `OSError` ("not forgotten: ... try again") leaves the
fact found and a retry works. A successful forget also deletes every undecodable slot and quarantined copy of that layer (nobody can
prove what is in them; the output line says so) and the layer's leftover `<file>.tmp.*` files, which are removed at load too. Every
reflex whose line or commands share a distinctive word with the forgotten texts (three letters or more, not an article, a copula or a
word of a small stop list) is erased too: over-erasing is harmless. Then the cockpit's own copies: the history file and the in-memory
history lose every entry that mentions a forgotten text (whole tokens, articles ignored, so "the color of the car is X" goes with the
subject "color of car is"), the forget line itself and a learned line it named, never an entry that only shares a word or a command
with them; the recent turns, the prompt context, the events, the drawn UIs and their
events (every string of a payload) lose every entry that shares a distinctive word with them. All reflexes go on probation.
Limits, honestly: history lines that use a word of the fact without stating it, text a brain already received in a prompt, pinned UIs, kernel files and notes that hold the fact (`/memory/`,
`/notes/`, `cat` them), a grown tool's usage line (the journal, the manifest of `user-code.tmk`, the layer list of a prompt) and its source (the journal, its rollback slots, `history.tmk`), and SSD blocks (a forget unlinks and rewrites files; it does not wipe the device) are not touched.

**Isolation from `base.tmk`.** A layer has its own key space (a direct sum with the base's residual space), so a write never reaches a
base slot: the AlphaEdit projection onto the base keys is zero, and Sparse Memory Finetuning's criterion holds at zero usage. It is
tested as bit identity: the sha256 of every file under `build-out/` and `<state>/code` is the same before and after both layers are
written and read, and `post 4242` gives the same text and token count with both layers full (`tests/test_reflex_memory.py`).
Both files are `TMK2` containers (REFLEX=3, MEMORY=4), mode 0600, with the same recovery as `user-fs.tmk` (a damaged file is set aside,
the newest valid rollback slot comes back, the user is told) and `base_abi_hash` stamped.

**Prompt.** `[data:facts the user asked you to remember]`: the facts that match the request first, then the newest, whole facts only, up
to 1500 characters. The saved notes are ordered by the same content scoring, so the clip drops the least relevant.

**Limits.** A reflex can be stale when the folder's content changed (it replays commands, not results): `?line` asks a brain again.
`close()` saves the two layers only when no turn is still running.
The files are not encrypted (planned, #15). Remembered facts go to the brain you configured, in the prompt, with secrets hidden.
Not done: parameterised reflexes ("first N lines of F"), inference inside the engine.

### Sleep, evolution, pseudocode (M5, [#12](https://github.com/bmaltais/transformer-microkernel/issues/12))
**Trace** (`tmk/trace.py`). `Cockpit._line` starts a record for a typed line (one line) without attachments that goes to the kernel, a reflex, a memory
answer or a brain; the folder is the one from before the line ran. Never recorded: meta lines, UI callbacks, mini-apps, cancelled turns,
lines refused as secrets, answers to a brain's question, English remember/recall/forget that the memory handled. A save of a full trace takes about 7 ms and a kernel
line about 1, so the file is written 3 seconds after the first unsaved turn (`TRACE_SAVE_SECONDS`), at `:forget`, before a pass and at close:
a kill loses the turns of the last 3 seconds. A line that does not encode as UTF-8 (a cut emoji: a lone surrogate) is never stored (the cockpit
turns one into U+FFFD before anything sees it). `:forget` drops the records that share a distinctive word with the forgotten fact texts and,
for an explicit `:forget TEXT`, every record that mentions TEXT (`assoc.mentions`), even when no fact matches: a fact only the trace holds
would be stored by the next sleep. It says how many lines it removed, rewrites the file even when memory already dropped the record (a
failed save of a pass), and writes it before memory; a write that fails forgets nothing ("try again").

**Sleep** (`tmk/sleep.py`). `:sleep` is an ordinary turn (Ctrl+C cancels it); `--sleep MINUTES` runs the same pass on a thread when the user has
been away that long and there is work (one pass per idle period). Order: facts (one brain call that may only answer `remember`, quoted from one
KEYBOARD-trust line that is no question, with its negations; it only ADDS, never replaces, never evicts), then reflexes that lack one agreeing
answer (asked again with exactly the prompt an awake turn sends for that line (the facts, the folder listing, the layers a brain may use, no conversation) as it is; same commands make it live, others drop it; a refusal by the gate or an answer the policy forbids ends the stage with nothing confirmed or dropped), then a check that
reads the files back and takes out what they do not hold, then the slept records are dropped unless they ran a grown tool. A line goes back to
the brain its record names, never to whichever ranks first (a local brain's lines do not reach a cloud one): the facts call takes the brain of the
newest eligible line and only that brain's lines, a reflex question the brain that gave its commands, and the records of a brain that is no
longer configured are left alone, with no call. Of two quoted facts about the same thing the newer line wins. A transport failure counts against
the brain on the scorecard, an answer does not (nobody judged it). The idle loop runs no second pass after one that called a brain until the user
did something (`touch`): refused or unanswered lines would otherwise be asked again every period; `:sleep` can retry at any time.
*Calls the OS starts by itself.* An idle pass is a call nobody typed (`Gate.ask(own=True)`), and a typed `:sleep` is not. A second `Spend` (`/sys/self-spend.json`, same record as `/sys/spend.json`) counts the idle
pass's calls to a **remote** brain (`brain.remote`) per UTC day, one before each call, so a kill between the count and the call costs one call and never gives one; two passes at once cannot pass the limit
(one lock). The limit is `Policy.self_calls` in `policy.tmk` (an optional key like the quotas; absent = 0; `narrow` takes the smaller; the build's ceiling is 1000). **Default 0: the idle pass asks local brains only**
(a local brain is free and never limited), and one status line, once a day, says that `:budget 10` allows ten remote calls a day. `:budget N` (also `N calls`) sets it, `:budget off` or `0` ends it, `:budget` shows used and
allowed today. The unit is calls, never money (`brain.cost` is a rank, and a subscription has no price per call):
a `$` or a decimal is refused. It is written to `policy.tmk` by `policy.mount`, the one writer of that layer, and a damaged `policy.tmk` stays `strict`, which means 0; `:budget N` then refuses and tells the user to mount a policy first
(`run.py --policy NAME` also puts the budget back to 0). At the limit a call is refused with `SelfLimit` (a `Denied`): the pass leaves that brain's
lines for later and goes on with the other brains' (`Sleeper._skip`). A lower `:budget` holds in the session at once, also when the file cannot be written. Any failure of such a call (a usage limit of a subscription
looks like any other failure to `brains.py`) means the OS does not ask that brain by itself again until the user types something.
The pass writes only through `Cockpit._commit(fn)`: it takes the turn lock without waiting, runs `fn`, and gives up when a turn is on, one that waits for a brain
included (it has let the lock go but keeps the layers it will write; the turn that IS the pass just runs it). A typed line, a UI event and `cancel()` stop the pass first (`IdleLoop.touch`); a turn that finds the lock taken
waits up to 2 s only when no turn is running (`_running`, set under the same small lock that takes the turn lock), so two real turns are still
`Busy` at once. `close()` cancels a running `:evolve` or `:sleep` and waits for it (`CLOSE_WAIT`) before it closes the engine; after it no turn starts. A commit checks again that its record, reflex and facts still
stand, so a `:forget` between the brain's answer and the write wins. An idle pass that learned nothing says nothing; one that did is a `status`
event outside a turn (the TUI prints it as a line, the web page as a note, `Metrics` ignores it). `telemetry()["sleep"]` is `off`, `waiting`
(the user was here lately) or `asleep` (idle long enough for a pass).

**Evolution** (`tmk/evo.py`, `tmk/shadow.py`, `Runtime.swap_tools`). `:evolve` is an ordinary turn: every brain is asked at once for Tiny C,
each candidate is built in its own copy of the state and plays the same cases (the commands of `trace.tmk` that used the tool, the tool on files
and standard input; or the user's examples). The judge is never a brain: the expected output is what the current tool prints, or the user's
example. Fitness is generated tokens; an optimization must save 5 %. The current tool is measured first and the round is refused, before any
brain is asked, when what it prints on the cases has fewer than two different non-empty texts (a program printing one constant would pass);
a new tool needs two examples with different outputs, and a brain sees the first only. Only the winner reaches the live session, through
`swap_tools`, and only if the tools did not change meanwhile. The swap is a change of `history.tmk` (see below).
An exception in the live check is a failed check and the old version is put back (an undo of that change, by `host`).
A candidate that fails says why (`build`, `output`, `benchmark`, `brain`). `:devolve` finds, in `history.tmk`, the newest change that evo made (`who` is `brain:NAME` and `why` is exactly the text its install writes, "evolved the tool NAME" or "wrote the tool NAME") after which the tool has the entry it has now (the kernel runs
the first splice of a name). Only that tool goes back to the entry that left, in place (or is dropped when the change made it), as a change of its own that `:undo` takes back, and the newest change gets no other way; repeating it goes one version further back. A change by a brain that
built or renamed a tool is not an evolution and `:devolve` leaves it. A file of `evo.tmk` made before `history.tmk` is set aside like any file the program cannot read. Evo never touches
a tool that came from a pack, a base command or an entry without its source, or a tool built from web text (journal tag `web`). A policy without
`build` refuses `:evolve` and `:compile` before any brain is asked. A trace case that read a web-labelled file, or came from a turn that web
text shaped, is left out. The candidates are built as `brain:NAME` with the usage of the tool they replace, and the swap says who made it in the
changelog of `user-code.tmk` (`brain:NAME`, `user` for `:undo` and `:devolve`, `host` for the put-back after a failed check). The body of that file holds a digest of the tools' frames, so an evolved tool that keeps its usage still leaves its line; a file made before the digest loads as before and records it at its next commit. A swap that fails puts the file back as it was.

**History and `:undo`** (`tmk/history.py`, `Runtime.undo`, #85). A change holds the digests, in order, of the journal of grown tools before it. What came after a change is the `before` of the next
change that is not taken back, or `head`. Everything that changes the journal is recorded, so the chain has no hole: `Runtime._swap` (after the new tools passed the cold check and before any file of
`code/` changes; a write that fails refuses the swap), `build` and a typed `tas` or `persist` (after the splice; a kill in between loses only an undo, which `:rm-cmd` gives), and at each start
whatever the journal differs by (a kill after a splice, tools moved onto a new base kernel). At every start a swap in flight is settled against the journal: it is the list the change leads to
(done, and the user is told once), else it never happened; the settling and the record of a difference are written once, so no text is dropped before the change that needs it. `:undo` puts back the whole list before the newest change not taken back, or before change N, in one swap, and marks that change and
every newer one; nothing is searched for or merged, and it refuses, touching nothing, when a line of that list was not kept. The list is checked cold like any swap, but what it holds twice or in
another kind was in force once, so it stays. A line comes back as it was, tag and all: a tool that web text shaped stays `web`. A file saved with `persist` stays in the weights (taking it out
would lose it); of one file saved several times, the copies the restored list holds stay and the newer ones are kept, so the newest content of a path still wins. The kept text is measured as the file holds it, escapes included, and a swap that then fails drops no change. After an undo the cockpit does what it does after an edit: a rename goes back for pins, drawn UIs and apps, reflexes that run a changed tool are dropped, and the pins and apps that run a command that is gone (a tool built and renamed since) are named. The reason it writes is cut to the 200 characters of a changelog line. `cat /sys/changes.json` lists who,
what and why, never a source.

**One history for the layers, and a start that always works** (#85). Every `LiveLayer` (`ui.tmk`, `style.tmk`, `components.tmk`, `skills.tmk`) writes
through `history.tmk`: `LiveLayer.change` records the change ahead (`History.begin_layer`: the payloads before and after kept as text, `pending` written with
temp + fsync + rename), writes the layer (`manifest.commit`, one rename), then settles it (`finish`). A kill leaves one pending record; the next load of the
history (`history.of`: one History per state dir in a process; a Runtime `register`s the one it opens) compares the layer's payload digest with it: the change
happened or it never did, never a mix. One change is pending at a time: another is refused with "another change is under way". `:undo` (`Runtime.undo`) plans
newest first (`History.plan`): a run of tool changes is one swap, a layer change one write through the layer (`LiveLayer.take_back`, found with
`history.attached`); each step is recorded, so a failure between steps leaves a real earlier point. `:undo N` goes back to any point, across tools and layers.
`:undo`, `:undo-ui` and `LiveLayer.undo` take back the newest change of their layers through the same history: no layer keeps an undo
of its own (the slot per change, `JsonLayer.undo` and `Desktop._last` are gone). `UILayer.revert` reads the earlier definitions from the history. A damaged
layer file comes back as the history keeps it after its newest change, else from its rollback slot, else the defaults. At start, when the newest tools do not
open (`Runtime._open_or_fall_back`), the journal goes back to before the newest tool change, then to the Base ROM with only the files saved with `persist`,
and code/ is rebuilt by the recovery of a killed swap (the `splicing` marker); the fallback is a note and a change of the host's that keeps the newest tools,
so `:undo` brings them back. When nothing opens, the newest journal is put back and the error is raised. Outside the history on purpose: `memory.tmk` and
`reflex.tmk` (a `:forget` erases every copy), `trace.tmk` (no copy), `net.tmk` (`:net-deny` is its undo), `policy.tmk` and `security.tmk` (an undo must never
loosen a limit) and `user-fs.tmk` (the user's files).

A history.tmk of before #85 is upgraded in place (`_upgrade`): its tool changes stay, but the per-change undo points ui.tmk and style.tmk kept in their own rollback slots are dropped, so changes made before the upgrade cannot be undone one by one. A second write while a change is still pending is refused ("another change is under way") rather than queued. A start that fails keeps the newest tool journal as `code/ext_tools.json.failed`; a transient OSError or MemoryError is raised as is and nothing is walked back; a damaged `ext_tools.json` is kept as `.corrupt` and rebuilt from the head history.tmk keeps when it has the text, else empty.

`swap_tools` accepts a name or a persisted path that the current journal already holds twice (the first splice of a name and the last persist
of a path win, so the kernel behaves the same) and refuses a new repeat. Its last step, rotating the old journal into `slots/`, is best
effort. A Runtime deletes the `cache/shadow-*` copies a killed process left when it opens its state dir (it holds the lock).

**Managing grown commands** (`tmk/grown.py`, `Runtime.edit_tools`, #32). `:rm-cmd NAME`, `:mv-cmd OLD NEW` and a brain's `remove_tool`,
`rename_tool` and `build` of a grown name are edits of the journal by name: `grown.plan(entries, edits, base)` applies them in order to a copy
(so a delete frees a name for a later rename, and a chain of renames or a swap of two names through a third works) and refuses, before anything is
compiled, a base or reserved name (`Runtime.base_names()`), a name that is not grown, a rename onto a taken name, and a rename or replace of a tool of
a pack. The journal may hold a name twice and the kernel runs the first, so a remove drops every entry of the name, and a rename or a replace puts the
change in the first entry's place and drops the repeats. A rename changes the frame's header (the checksum covers the instructions, not the name) and
the stored source: `tc -n NAME` starts the function called NAME, else `main`, so `grown.renamed_source` turns the function called like the old name
into `main` (a `main` or a function called like the new name gets a fresh name), and a later rebuild starts the same function. `edit_tools` compiles each
planned entry that has no frame yet (under its final name, once; one that a later edit removes is not compiled), looks for a cancel, then makes ONE
`swap_tools`: any failure (compile, gate, POST) changes nothing. In the cockpit a run of consecutive `build`, `remove_tool` and `rename_tool` actions is
one group: builds of new names alone still go through `build()` one by one (each recorded as it finishes), anything else is one `edit_tools` call, and a group that
fails tells the brain that none of it happened. On the user's own act a brain may change any grown command, named or not ("clean up the tools I don't need"): the group must come from
a turn of it (a typed line or a click in a window of tmk; not an attachment alone, never a mini-app or a web-tagged window: `Cockpit._check_typed`, checked for every tool group of the answer), the answer says what was changed and that `:undo` takes it back
(one `:undo` takes a whole group back), and what web text shaped is held as any action is. New names and rename targets are free, and `:rm-cmd` and
`:mv-cmd` are the user's own words. **The gate and the manifest.** The three actions have the effect `code` in `Gate.judge`: a policy with `build` off denies them
(a typed `:rm-cmd` and `:mv-cmd` are allowed, like `:devolve`: nothing new is compiled, and a policy never blocks getting rid of a tool by a typed line), and a group is judged
whole before the first action runs (`Cockpit._judge`): one denied denies it, one held holds it and everything after it. `describe` and `brief` say "remove the command htop",
"rename the command htop2 to htop", "replace the command htop" (a build of a grown name). `:approve` runs a held group as one `edit_tools` call, with the trust and the brain it was
asked with; a tool group that no typed line asked for is refused when the answer comes, also one that comes after an action that is held, so `:approve` never runs half of an answer and then refuses the rest. A brain's build in a group needs a usage, as `build()` does; `usage` and the tag `web` (what web text shaped, from a group of WEB trust) are the build edit's, so a
replacement has none of the old entry's keys, and a rename keeps all of them (the usage with the new name first, or the new name alone when the tool has none, so the manifest does not find the removed tool's usage under the name it takes over; the `web` tag, any key a later feature adds). `edit_tools(edits, by)` makes
`user-code.tmk` right in the same step (`swap_tools` renews it at the open that follows): a removed tool is gone, a renamed one has its usage, and the changelog says `by` and each edit
("removed the tool htop; renamed the tool a to b"), names only. What a group prints has its author's trust, and a pin that a rename rewrites keeps its label (`Gate.write_doc`).
**Sources in a prompt** (`Cockpit._grown_sources`) are shown as they are; a tool tagged `web` makes the prompt WEB, with its cause, so what the brain
answers is held like any answer from a page. Sleep's question
(`Cockpit.reflex_prompt`) and the awake prompt are the same text, also for a line that names a grown command. After a swap, reflexes that run a touched name are dropped (`Reflexes.drop_calls`); drawn and pinned UIs follow a rename in their
`run` callbacks, each command word through the edits once (`grown.followed_commands`, on `dialect.command_spans`, the same scan as `kernel_parse`: a removed name stops
following and its pin is named as still running it; a local verb such as `open` is never rewritten); a pin that cannot be written is named too, and so is a `/src` file
of a command that is gone (see below). The prompt lists the grown commands and carries the stored source of those the request names, as data, up to 32,000
characters; a longer one is not shown, and the brain is told not to replace the command from memory but to ask whether to build a new one under another name.
**A Base ROM change and these edits.** `refresh_code` and `rebuild_user_code` build a `/src/NAME.c` again after a new Base ROM, and drop the journal entry of that
name. An entry with its own `source`, or one that `grown.plan` marked `"renamed"` (a typed `tas` tool has no source), wins instead (`grown.owns_name`, one
predicate for both): it is kept and the `/src` file of that name is not compiled. Web text keeps what it shaped across that rebuild: a tool whose old entry said `web`, or whose `/src` file is labelled in the file labels (`/sys/provenance.json` of the cockpit's document store in the state dir, read by `evolve.web_files`, and counted as all web when it cannot be read), is spliced with the `web` tag; a labelled file that was never a tool is not built and is named in the notes. (A start killed twice between the two steps loses the old entry, so a labelled file is then not built either.)
The user's `/src` files are never touched, so a removed tool that has no entry of
its own is built again from its file at the next update of the base kernel: the answer to the removal says so and that `rm /src/NAME.c` prevents it. Every one of these edits is a change of `history.tmk`, so `:undo` takes it back. Not done: the usage texts inside a renamed tool,
moving evolution history to a new name. `:devolve` of a tool that was removed, renamed or replaced since finds no evolution to put back.

**Pseudocode** (`packs/pseudo/pseudo.c`, `Runtime.run_apart`). `:compile NAME FILE`: the compiler `pseudo` is a Tiny C tool built from the
repo on first use with the tag `{"pack": "pseudo"}` (a tool named `pseudo` without that tag is the user's and is refused). It runs on FILE as a
read-only turn that is undone afterwards (no scratch file, same folder, no pending line), its standard output goes to `Runtime.build(NAME, ...)`
by DMA, so it may be longer than a typed line. A line `pseudo: line N: ...` is the error shown. 0 brain tokens.

**Limits.** The same arena judges only what a command can show: a tool whose result depends on the clock or the network cannot be judged. A
trace record keeps commands, not outputs, so an optimization with no use of the tool in the trace is refused. Sleep's third answer comes from one
brain, like the awake ones, and a reflex can still be stale when a folder changed. `trace.tmk` and `evo.tmk` are not encrypted.

**Using a pack** (`Cockpit._m_pack`, the file itself: "Packs" below). `:pack add FILE` installs the pack file and shows it whole: its texts and every
source, each line behind a bar and short enough not to wrap, so that no part of the pack can pass for the cockpit's words. Nothing is built by that. `:pack add NAME` then builds all its tools in one
`Runtime.edit_tools` (all or none), and only a pack this session has shown: one installed from the command line, or swapped for another of the same
name, is shown first. **The packs of tmk's own repo are in every world** (`packs.shipped`, `Cockpit.ship_packs`): when a world starts (`open_cockpit`), the packs of `packs/NAME/pack.toml` that the world never had are built in one swap, as `:pack add NAME` does with no file and no first showing (tagged `pack` and `shipped`, not web). The host makes that swap, so it is not in the history that `:undo` reads (`History.forget`); it costs about 2 s, once per world (the swap checks the new weights cold). So `cat /sys/cmd/peek`, the commands a brain is told and `:pack list` show the tools before any line names one. `state/shipped-packs` lists the packs a world was given (`packs.offered`): `:pack remove NAME` stays removed across restarts, and only `:pack add NAME` brings it back. A command of the person's keeps its name (the pack is built at a later start, when the name is free); a pack file of theirs with that name is theirs to `:pack add` (shown first, web). A policy that may not build builds nothing, and a pack that cannot be built is one line at the start. A shipped tool that still carries `pack` and `shipped` (not the person's own build, not web) is built again at a start when its source differs from the repo's, in the same swap, with one line ("devkit upgraded: peek"). A word the cockpit itself acts on (`forget`, `dir`: `dialect.HOST_WORDS`) is never a tool name. **The person's own build of a shipped tool's name replaces it** (a typed `:compile`, or a brain's `build` in the person's turn, judged as any build: `grown.replaceable`), as their own skill replaces a shipped one: the new tool has no `pack` tag, keeps the usage line of a typed one, and `:undo` brings the shipped one back; `:pack list` says "devkit: peek is your own version". A tool of an outside pack (a file, web) is still removed, never replaced. The journal entries carry `pack` (its name) and `web`, so what the
tools print is web text, their source reaches a brain as web text, evolution leaves them alone, and `:pack remove NAME` finds them: it deletes
the tools, then the file. The usage lines of a pack stay in the pack's own layer (`explain NAME`). A pack holds source, not weights, so it is compiled for
the Base ROM that is here and a new Base ROM keeps its tools. `packs/textkit` is an example.
Limits: a pack is not signed and its tools are not sandboxed: they can read every file (and a pack tool that calls `fopen`, `unlink`, `mkdir` or `rename` can change files, like any grown tool: see Files). The dry run of a build already runs them once.

### Trust
- A brain has no tools and no shell. Its whole reach is the action list, inside the files of the session and the policy's scopes. Its one write to a layer is
  `remember`, accepted only for words the user typed in that turn.
- New code passes `tc`, the `tas` verifier, the dry-run gate and POST before it stays. `tas` checks structure, not memory
  safety; a tool compiled by `tc` is held in its 128 KiB of tool RAM because `tc` stores only with `tool.store8`/`tool.store` (see Tools grown
  in Tiny C). Hand-written `tas` is trusted code inside the kernel, not a sandbox.
- A UI can only fire callbacks its payload declared. A value that goes into a `run` command with a space or shell characters (`; | < > & " \\ #`) is passed as one quoted word, as the kernel reads one (`resolve_callback`: the slot must be a word of its own or inside quotes, else it is refused; so is an empty value at the start of a word that is followed by more of the template, since the next `"` would open a quote), so it can never be a second command, a redirect or a comment.
- A tool draws a UI by printing a `UI1 {json}` line. It only counts when the last stage of the line is a grown tool; what `cat` or
  `curl` prints is somebody else's text and stays text.
- `html` blocks run in a sandboxed iframe with no network and no access to the page. Two policies hold together: the frame's own CSP
  blocks requests, and the page's `frame-src 'self'` stops the frame from loading another address. CSP does not cover
  WebRTC in Chromium, so `FRAME_HEAD` removes `RTCPeerConnection` before the block's code runs. Nor does it cover what carries no request:
  a preconnect, a name lookup, the start of a navigation (a host's name can hold data). `Connection-Allowlist: ()` stops those in Chromium;
  Firefox and Safari do not know that header, so there a block can still make a name lookup or open a bare connection.
- A call from an `html` block only fires with a recent click or key press inside that frame, never at load or on a replay. Its `ask`
  text reaches a brain as data, not as the user's request.
- The web UI's URL holds the token, so it is never a cockpit event: brains see events.
- `--ui` listens on loopback and needs the token printed at start; it checks `Host` and `Origin`.

### The gate: `security.tmk` and `policy.tmk` ([#15](https://github.com/bmaltais/transformer-microkernel/issues/15))
The adversary is text: a web page, a file, a pack, a mini-app, and a brain that has read one of them. A process that can already write your
state dir or this repo as you is outside this model. Every crossing has one place, and `tmk/gate.py` decides there:

| Crossing | Where | What the gate does |
|---|---|---|
| To a brain | `Cockpit._attempt` | hides secrets, then counts the call against the policy |
| From a brain | `Cockpit._carry_out`, `_perform` | puts the secrets back, validates again, judges each action by trust and by policy |
| To the web | `Cockpit._fetch`, `Net.fetch`, `Gate.host_problem` | no hard credential (vendor key, PEM block, secret environment value) in a URL a brain made from a turn web text shaped; only the hosts the policy allows, checked at every redirect; a host the user has not allowed is put to them (`Cockpit._net_question`), never allowed by a brain, a page or an app |
| Outside text into files | `Gate.mark_file`, `write_doc` | labels what came from the web, across restarts |
| Outside text into commands | `resolve_callback`, `Cockpit._show` | declared callbacks only, with the trust of the UI they belong to |

**Secrets** (`security.Vault`). A brain sees the user's text as it is, like Claude Code's model: nothing is hidden from it and nothing is put back. The vault hides
what is kept or handed on: the brain trace (`BrainLog`) and the cockpit's steps in it, the trace and reflex files (a line or a command with a credential is not recorded), the scorecard,
a pack export (it refuses instead of hiding), and the text an app reads through `tmk.stats`. Keys, tokens, passwords, card and account numbers, e-mail addresses, phone numbers and the values of environment
variables named `*KEY`, `*TOKEN`, `*SECRET`, `*PASSWORD`... become `[secret-<tag>:<n>:<kind>]` there. A URL a brain builds from a turn that web text shaped is refused when it holds a hard credential
(`Vault.hard_leaks`: a PEM block, a vendor's key prefix, an environment value); on the user's own turn nothing in a URL is refused. It is pattern matching, not a guarantee: it does not see a random
password with no label, a secret in a picture, or an encoded one.

**Trust.** Four levels: web 0, model 1, local 2, keyboard 3. An action has the lowest trust of its author and of everything its author had read.
Changing a file, building a tool or saving a note needs *model*, so a brain works as before until web text is in its prompt. From then on such an
action is **held**: nothing runs, the whole action is shown, and only the user's answer runs it. Any other line drops it. A button, a mini-app
or a brain cannot approve. Web text of *earlier* turns does not hold a typed line: `_carry_out` raises `_Stale` when the answer would wait only because of it
(`_stale`: typed, more than two words, causes are only the recent turns or the conversation: "yes" points at what was said before, so it is held), `_forget_web` drops that text, closes the conversations that read it (`_end_old`, which `:clear` also uses) and `_ask` asks the line once more
(only while every action tried in this turn was a pure read by the gate's own judgement, `_acted` is the flag, set before an action runs: else the answer is held, which opens the window; what the dropped answers chose leaves the trace record). A hold that stays is one of web text read in the same turn, or of a tool, app or note web text made.
**The question window.** `_hold` and `_ask_net` call `_ask_user`, which emits an `ask` event (`q` number, `why`, `brief`, `details`, `answers`; its long text events carry the
same `q`); `_end_question` emits `q: 0` at the next turn. The frontends draw a security window (`tmk/tui_ask.py`, the `<dialog id="ask">` of the page: fixed orange bar, dimmed
and inert behind, always on top, what does not fit scrolls and the title bar and buttons stay in sight, focus on the refusal, nothing answers for 0.5 s, Esc refuses) and answer with `submit(line, window=q)`: the line is `:approve`, `:no` or the word
of the question, and it does nothing unless `q` is the question that waits and the line, with no attachment, is one of the answers its event lists (it says so in a status line; a window has no number 0, so a window of none is refused too; `echo other` under the current number is refused, not run): an answer of a window that outlived its question never runs as a typed line. A line the user *typed* carries the number its page shows too, as `ask=q` (0 = none shown; the web API reads a missing `q` as 0, so an old tab that sends none decides nothing asked since): `Cockpit.submit` reads it only when the line decides (`:approve`, `:no`, or the word of a host question, as the server itself parses them, blanks and case included), so a page whose stream dropped cannot approve a list it never showed, and any other line goes whatever `q` says. The terminal sends the number of the window on its screen with a typed line (none can be typed while one is up, so 0), and the desktop's Terminal counts a question as shown only after it has been on screen for 0.5 s (`ASK_ARM_MS`, as the windows' own half second), so a line typed as a question arrives carries the number of the one before. The web API takes the two as `q` (a typed line) and `window` (a window's answer). Only a frontend calls `submit`; a click, an app step or a brain's action is a kernel line or an ask
and ends the question. A session without a window prints the long text and takes the typed `:approve` or word as before; a frontend that opens late replays the events and gets the window of a question that waits. A file saved from the web keeps its label (`/sys/provenance.json`) and passes it on to what is made from it. The
label goes when the file is removed, or when you type `:trust PATH`. A damaged label
document makes every file web until you type `:trust /`, and says so at every start while it is so. Only the *content* of a file taints, and the names a tool chose:
`ls`, `ll`, `stat` and `cd` only look at names, kinds and sizes (`Effects.listed`: the scopes bind them, the file labels do not), because a name
a page chose was shown in a line that was approved. A name a *tool* cut out of a page was not (see "names" in Files): the labels of names are their own document. A hold says why ("/page.txt is from the web", "the note
/notes/x is from the web", "a page was fetched in this turn", "web text is in the recent turns") and how to end it (`:trust PATH`, `rm`). A label is written
before the data (a folder the line names too, since it may remove it and write a file there: the label goes again when it is still a folder after the line)
and dropped only when the ramfs no longer holds the path (after a failed write too); a note's label is dropped after its
new text is stored, never before. An approved build whose author is web records only the tool's name as its usage. A tool whose journal entry says `web` (a build that web text shaped,
a `:compile` or a typed `tas` of a file from the web) makes every line that runs it web, as a web file would: its output, the files it writes, the UI it draws.
What a line read is decided before it runs: `cat /page.txt; rm /page.txt` removes the label with the file, but its output, and the turn, stay web (and so does a grown tool that read the page and
then a `; rm`). `:evolve` counts the requested name as a tool when it judges the typed examples, so `peek /page.txt` reads the page though `peek` is not installed.

**Policy** (`policy.Policy`). `run.py --policy dev|strict|offline|FILE` writes `policy.tmk`; `:policy` shows it. It applies from the next start.

| | `dev` (default) | `strict` | `offline` |
|---|---|---|---|
| a brain writes | anywhere in the ramfs | `/tmp` `/home` `/notes` `/memory` | anywhere in the ramfs |
| fetches | hosts the user allows (`--net-allow`, `:net-allow`, an app's answer) and any host on their own request with no web text in it (the LAN too), and a held answer they approve, for a brain; any host (typed) | hosts of `--net-allow` only | none |
| brains | all | all, 200 calls a day | local ones |
| remote calls the OS starts by itself (`self_calls`) | 0 | 0 | 0 |
| grows tools | yes | no | yes |
| kernel tokens a turn | no limit | 10M | no limit |
| offload | yes | no | no |

`self_calls` (the calls a day the OS may make by itself to a remote brain, see Sleep; 0 in every profile; it is in the file only when it is not 0, and `:budget` is how a user sets it) is narrowed like the other limits. A `policy.tmk` of an older build that still says `popouts` loads: the key is dropped. A damaged `policy.tmk` stays where it is and reads as `strict` at every start; mounting a new one (`run.py --policy`) copies the damaged file aside
just before the atomic replace, so a failure in between never leaves no file (which would read as `dev`). A profile can only narrow what the build allows (`CEILING.narrow`). What a line reads and writes is found before it runs (`policy.line_effects`, a
port of the kernel's own parser); a line it cannot read is refused under a narrow scope. `:approve` never overrides the policy.

**Packs** (`tmk/packs.py`). `python -m tmk.packs export DIR OUT` builds a pack only from declared source files and refuses, with file and line,
when it finds a secret. An import is data: validated, re-encoded, mode 0444, trust *web*, no grants. `remove` leaves the state dir as it was
(the command line deletes the file only; `:pack remove` in the cockpit also deletes the tools built from it).

**Known limits**
- A name that a tool cut out of a page is marked only on a line that web text shaped, and only for a path that is new and not spelled in the line (a page
  that picks which of the existing files a tool opens chooses nothing new). A name under a name of the web is not told apart from it: a folder that web
  text named shows none of its entries to a brain.
- One web file in the ramfs makes the output of every *grown* tool count as web, because such a tool may open any file. A brain's write is then
  held while that output is in the recent turns: `rm` the file or `:trust` it.
- A plain lower-case word in quotes after a label (a tool name after "password") is hidden where it stands but not remembered, so it is not hidden again
  elsewhere; a value of another shape is. `passwd SECRET` typed at a prompt line is not found; `curl -uNAME:SECRET` is.
- A typed `curl` and a brain's fetch on the user's own turn may carry anything in the URL: they chose what to send. After web text, a brain's fetch is refused for a vendor key, a PEM block, an
  environment value or a placeholder in it, and for nothing else.
- With a full vault (5,000 distinct values) a 256 KB page takes about 1.4 s to scrub, a turn that fetches one about 2 s (see `security.py`).
- A tool built from web text stays web until it is replaced by one that was not: `:trust` is for files, notes and pins.
- A web file that was removed loses its label at once, but the removal is in `pending.json` until the next sync. If the session is killed and the replay of that
  `rm` (or rename) is aborted by the turn's token limit, the file is back without its label. Keeping the label until the removal is saved would leave a stale label on
  a path the user may use again, so this is left as it is.
- A rollback slot that brings back a deleted web file brings it back without its label.
- An allowlisted host can receive private text, and a secret on the user's own turn, in a URL a brain makes.
- Notes, pins and files made before this gate count as local.
- Not done: signatures, encryption at rest, the tripwire for `evo.tmk`.

## Planned `TMK2` Layers & Modality Packs
Tracked in [#15](https://github.com/bmaltais/transformer-microkernel/issues/15) (sub-issue of epic [#13](https://github.com/bmaltais/transformer-microkernel/issues/13)).
The core of `security.tmk` and `policy.tmk` is implemented (see "The gate" above, which says what is not done). `trace.tmk` and `evo.tmk` are implemented (M5, see "Sleep, evolution, pseudocode"), and so are `ui.tmk` and `style.tmk` (M6, see "The desktop"). The rest is planned,
recorded so it is designed with its boundaries in mind. `CONTEXT=9` is reserved; packs reuse `PACK=6` with a subtype.

Target stack position (bottom to top): `base.tmk` -> `security.tmk` -> `policy.tmk` -> `user-code.tmk` ->
`reflex.tmk` -> `memory.tmk` / `context.tmk` / `trace.tmk` -> `evo.tmk`, with `user-fs.tmk` as the overlay and
`packs/*.tmk` (including the modality packs) mounted on demand.

**Core / governance & runtime layers**

| Layer | Role | Boundary |
|---|---|---|
| `security.tmk` | Security & privacy: secret scrubbing for traces, logs, exports and what apps read; provenance & prompt-injection firewall (trust tags: keyboard, local file, web, remote model); signed, capability-scoped packs; encryption at rest for `user-fs.tmk`, `memory.tmk`, `trace.tmk` with real zeroization on forgetting; self-evolution tamper tripwire. | Right above `base.tmk`, deterministic and read-only. Nothing above it (`evo.tmk`, `memory.tmk`, imported packs, `--net`) can rewrite or bypass it. |
| `policy.tmk` | Capability profiles (`strict.tmk`, `dev.tmk`, `offline.tmk`): filesystem scopes, network allowlists, compute/spend caps. | Mounted as one layer; the configurable profile that `security.tmk` enforces. A profile can only narrow, never widen, what `security.tmk` allows. |
| `context.tmk` | Short-TTL live environment state: active repo, tailnet machines, running jobs, hardware metrics. | Kept separate from long-term `memory.tmk`; expires rather than consolidates. |
| `trace.tmk` | Implemented (M5), without compression: the log of typed turns (no outputs, 500 at most). Planned: tool outcomes, encryption. | Raw fuel for idle 3090 "sleep" passes that distill into `reflex.tmk`, `memory.tmk`, `evo.tmk`; then pruned/archived. Trace content is data, never commands. |

**Typed modality & extension packs** (`PACK` subtypes)

| Pack | Role |
|---|---|
| `voice.tmk` | Local wake-word, speech-to-intent and TTS voiceprint on the 3090; user vocabulary, accent calibration, command aliases. |
| `vision.tmk` | Lightweight image/screen encoder + projector into the same latent space as `memory.tmk`; searchable visual memory and visual reflexes. |
| `bridge.tmk` | Typed, verified adapters for host Linux tools and remote services; learned parameter defaults and error-recovery recipes. |
| `forge.tmk` | Compiler / Pack Forge | Converts scripts, compact C tools, or plain-English specs into signed `packs/<tool>.tmk` cartridges (deterministic `tc`/`tas` + `post` verification, splitting external I/O to `bridge.tmk` stubs, or distilling `trace.tmk` runs into `reflex.tmk` weights on the 3090). |

**Security invariants**
- `security.tmk` is immutable to every layer and brain above it; only an explicit user-approved update (like the Base ROM) may change it.
- Untrusted input may be read and summarized but is never promoted into commands, `user-code.tmk`, or writes to `memory.tmk` / `reflex.tmk`.
- A brain sees the user's text as it is, like Claude Code; secrets are kept out of traces, logs, pack exports and what apps read.
- Imported packs load only with a verified signature and a capability manifest; packs cannot backdoor reflexes or widen permissions.
- `evo.tmk` candidates: today they are written by a brain that passed the gate, built and judged in a copy of the state, and installed only through
  the gates every new code passes (`tc`, `tas`, the dry run, POST) with their source refused when web text shaped it. NOT enforced yet: the tripwire that
  kills a candidate for exfiltration, permission widening or out-of-bounds drift (planned).
- Personal layers are encrypted at rest, and selective forgetting zeroizes the data rather than hiding it.
