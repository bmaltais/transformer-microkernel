# Architecture

`tmk-os` is a small Unix-like kernel compiled into transformer weights, plus a host runtime that talks to it. This
page covers the parts and the contracts between them. Kernel, bake, splice and engine details are in
[README.md](../README.md), [phase3-spec.md](phase3-spec.md) and [ROADMAP.md](../ROADMAP.md).

## Layers

| Layer | Holds | State |
|---|---|---|
| `base.tmk` | the kernel ROM, never changed at run time | today: `build-out/microkernel.bin`; as a layer: Milestone 2 (#7) |
| `user-code.tmk` | tools grown with `tc` -> `tas` -> POST -> splice | today: a private copy of the kernel in `<state-dir>/kernel` with its `ext_tools.json` journal |
| `user-fs.tmk` | files, pinned UIs, cockpit documents | today: `<state-dir>/docs` behind `DocStore` |
| `reflex.tmk`, `memory.tmk` | learned commands, associative memory | Milestone 4 (#11) |
| `evo.tmk`, `packs/*.tmk` | self-evolution, shareable packs | Milestone 5 (#12) |

## Cockpit (Milestone 3)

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
| `input` | `text`, `attachments` (names) |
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
.telemetry() -> dict                                   # busy, tok_s, context_tokens, instructions, tools, weights_mb, brain, post, net
.pins() -> list[str]; .pin(ui, name); .open_pin(name) -> dict; .unpin(name)   # /ui/<name>.json
.close()
```

### `Runtime` (tmk/runtime.py)
The live weights. The only module Milestone 2 has to change.
```python
Runtime(state_dir, threads=1, turn_max_tokens=30_000_000, turn_timeout_ms=0)
.run(cmd) -> dict                     # {"text", "tokens", "seconds", "missing": [names], "aborted": str | None}
.details(path=".") -> list[dict]      # [{"name", "type": "dir"|"file", "size"}] from the kernel's own ls + stat
.write_file(path, text)               # ramfs, through echo lines; ValueError over 1023 bytes or not printable ASCII
.build(name, source) -> dict          # tc -> tas -> POST -> live splice: {"ok", "stage": "name"|"write"|"tc"|"tas"|"post"|"done", "error", "post", "aborted"}
.commands() -> set[str]               # everything the kernel can dispatch now, grown tools included
.paths(prefix) -> list[str]           # for Tab completion, from a cached listing (never runs the kernel mid-keystroke)
.cancel() -> bool                     # aborts the running kernel turn; its state is rolled back
.notes -> list[str]                   # what the user should know (a reseeded kernel, a damaged session file)
.stats() -> dict                      # tok_s, context_tokens, instructions, tools, weights_mb, post
.close()
```
- A cancelled turn reports `aborted: "cancelled"` (`run`, `build`) or raises (`details`, `write_file`). A missing path raises
  `FileNotFoundError`; a state dir in use raises `StateLocked`.
- One turn never runs the context past 3.4M tokens, because the kernel misreads past about 3.7M. Between turns the session is
  rebooted and replayed when it gets close, or when the engine has died.
- A grown name cannot be replaced yet: the first splice of a name wins in the dispatch chain, so `build` refuses it.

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
  safety: a grown tool is trusted code inside the kernel, not a sandbox.
- A UI can only fire callbacks its payload declared. Values that go into a command may not hold shell metacharacters.
- `html` blocks run in a sandboxed iframe with no network and no access to the page.
- `--ui` listens on loopback and needs the token printed at start; it checks `Host` and `Origin`.
