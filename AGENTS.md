# Working on tmk-os

`tmk-os` is a C microkernel compiled into transformer weights, with a C++ engine that runs it and a Python host around
it. Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) before changing the host side, [ROADMAP.md](ROADMAP.md) for where
it is going, and [docs/RESEARCH.md](docs/RESEARCH.md) for the papers behind it.

## Main principle: the OS changes itself
tmk-os may change anything inside itself to do what it is asked: weights, tools, layers, and new layers. The answer to "it could break itself" is undo, not a
rule that forbids it. Five limits stay fixed in the host, because undo does not help there: web text never gives orders; secrets never leave the machine;
spending has a limit the user sets; nothing outside its own folder changes without the user; every self-change can be undone and the original system always starts.

Do not add a rule that stops the OS from changing itself unless one of the five needs it. The older rules below that go further are being replaced step
by step in #82, undo first: each stands until its step lands, so do not drop one in passing.

## Layers first, minimal host
The host is only the glue that lets the weights and their layers run. Before adding host code, ask in this order:
1. Can a layer (`*.tmk`) or a grown tool do it? Then it goes there, where tmk can read, change, undo and evolve it.
2. If not, what is the smallest general primitive the host must offer, so that a layer can do the rest? Prefer facts as files or data that any tool
   can read over a new action, and leave the judgement (what is wrong, when to act, how often, the wording) to the layer.
3. Only the five limits above stay in the host. A layer must not be able to loosen them.

An issue or PR that adds host code says why a layer could not do it.

## Build and test
```bash
uv sync && ./build.sh                       # kernel -> wasm32 -> weights + engine, into build-out/ (first 50 s, a kernel edit 9 s, unchanged 2 s; in a new worktree, TMK_MILP_CACHE=~/.cache/tmk-milp saves 20 s)
uv run pytest -m "not slow" -n auto         # the fast loop, before every commit
uv run pytest tests/test_brains.py          # one module
uv run pytest -m slow                       # minutes: grows, long gates, cold boots. Before a merge that touches them
```
- After an edit to `engine/` or `kernel/`, run `./build.sh` again: tests use `build-out/`.
- Each engine process takes about 2 GB. `tests/conftest.py` sizes `-n auto` by free memory.
- CI (`.github/workflows/portable.yml`) builds on Linux, Windows and macOS; `scripts/portable_check.py` must give the same hashes on all three.
- `TMK_TEST_PEER=host uv run pytest tests/test_offload.py -k live` checks offload against a real machine.
- `tests/test_token_record.py` (3 s, in the fast loop) is the cost check: see "How to", *Change what the kernel costs*.
- `bench/phase_bench.py` is a long benchmark that appends to a tracked record. Run it only when asked.
- A new test should need no engine when a fake will do. Mark a test `slow` when it takes over 10 s.

## Layout
| Path | What |
|---|---|
| `kernel/microkernel.c`, `kernel/builtins/*.c` | the kernel and one file per command (`builtins.txt` is the dispatch order) |
| `engine/` | `tmk_engine.cpp` (sparse engine, wait_input, live splice, watchdog, `--boot-checkpoint`, `peek`/`poke`), `fused.h` (runtime of the circuit that `tmk/fuse.py` compiles from the weights), `tmk_cuda.cu` + `cuda_host.h` (the same circuit on the GPU for batch sessions, `--device cpu\|cuda\|auto`), `fast_head.h` (exact vector CHT attention), `platform.h` (every OS call), `build.sh` (the engine's one build script: here, in CI and on an offload peer) |
| `tmk/kernel.py`, `link.py`, `bake.py`, `fuse.py`, `splice.py`, `tas.py` | compile, link (the guard, the tail and the `local.addi` peephole), bake, compile the weights into a circuit, splice, verify |
| `tmk/manifest.py`, `introspect.py` | what a layer says about itself (summary, capabilities, changelog), the one writer of a layer, and `:layers` / `explain` |
| `tmk/security.py`, `policy.py`, `gate.py` | the rules (trust, secrets, labels), the profiles, and the one place that applies both to a turn of the cockpit |
| `tmk/packs.py` | export, import, list and remove pack files (hostile input; nothing here runs them: `Cockpit._m_pack` builds their tools) |
| `tmk/layers.py`, `userfs.py`, `dma.py` | the `TMK2` container and the state directory (`user-fs.tmk`, `user-code.tmk`, `slots/`), and direct access to the ramfs tables |
| `tmk/shell.py`, `session.py`, `console.py`, `ssh_server.py` | one live engine and its consoles |
| `tmk/hardware.py`, `scheduler.py`, `offload.py`, `hostos.py` | what the machine has and the `--cpu`/`--cuda`/`--no-fastpath` choice, batch lanes (cpu, cuda, remote), batches on a tailnet peer over ssh, what differs between Linux, macOS and Windows |
| `tmk/evolve.py`, `selfcheck.py` | growing code, its gates, and POST |
| `tmk/grown.py` | removing, renaming and replacing grown commands by name (`plan`, `renamed_source`, `followed_commands`: the command words of a UI callback, by `dialect.command_spans`); pure. `Runtime.edit_tools` compiles and swaps once |
| `tmk/brains.py`, `conversation.py` | the brains (one-shot `ask`, and `chat` in a conversation: a claude process kept open, or the record resent) and the in-memory conversation per brain that `:clear` ends |
| `tmk/cockpit.py` and its neighbours | the cockpit: see the diagram in ARCHITECTURE.md |
| `tmk/assoc.py`, `reflex.py`, `memory.py` | M4: the associative layer (`TMK2` files `reflex.tmk`, `memory.tmk` in the state dir) and the two layers on it. The lookup runs on the host. |
| `tmk/trace.py`, `jsonlayer.py`, `sleep.py`, `evo.py`, `history.py`, `shadow.py` | M5: `trace.tmk` (typed turns, no outputs) and `evo.tmk` (the lineage) as JSON in a `TMK2` file; `history.tmk` (the one list of self-changes, to grown tools and to the live layers, and what `:undo` needs: `Runtime.swap_tools`, `build`, a typed `tas` or `persist`, `LiveLayer.change` and `Runtime.undo` write it; #85); the idle pass that turns the trace into reflexes and facts; the arena where brains compete to improve a tool; a copy of the state to try things in. `packs/pseudo/pseudo.c` is the pseudocode compiler (Tiny C) that `:compile` builds. |
| `tmk/uiexpr.py`, `apps.py`, `ui_schema.py` | M6: the expression language (`ast`, own evaluator, bounded), the app definition (`validate_app`, `trial`, `Instance`, the bundled `packs/apps/*.json`) and the blocks |
| `tmk/brainservice.py`, `prompting.py` | the brain as a service: apps' requests on worker threads (limits, fairness, budget, cancel, log, files, fetches within the user's hosts), knowing no app, window or turn; the prompt helpers the cockpit and the service share |
| `tmk/net.py`, `netaccess.py` | `Net` (HTTP GET: the hosts a brain may fetch, and the ones that may reach a private address) and what the user changes while they work: `:net`, `:net-allow`, `:net-deny`, an app's one-word hosts question, the hosts of an own request, and `net.tmk` (`PACK`, subtype `net`) for the hosts they keep; pure, no cockpit |
| `tmk/appspec.py`, `examples/apps/` | an app as a folder of commented spec files, compiled into the definition of `apps.py` (never a second format: a file holds keys of the definition under their own names); the guide for users |
| `tmk/skills.py`, `packs/skills/` | `skills.tmk` (`PACK`, subtype `skills`): know-how a brain gets only when a request needs it. A skill is a name, `when` (one line), `text` (4 KB) and reference files; the ones that ship are folders `packs/skills/NAME/{skill.md,ref/...}` read from there until the user changes one (their own version replaces it by name; `off` turns one off). `matching()` is the choice on the machine: the request's words against the skill's name and `when`, no brain. The cockpit lists every skill that is on in each request, adds the whole text of a matching one, serves `/skills/NAME/skill.md` and `ref/...` read-only (`uifiles.folders`), and has `:skill [NAME]`, `:skill on\|off NAME`, `:skill undo`. A skill gives knowledge and no rights |
| `tmk/livelayer.py`, `uilayer.py`, `style.py` | M6: `ui.tmk` (apps, keys, layout, autostart) and `style.tmk` (theme, font, density, window tokens; a `components` key of an older file is ignored): `PACK` layers with a subtype, one change at a time, undo, poll |
| `tmk/face.py`, `tmk/web/face/` | faces: an app's `"face"` is a web page (HTML, CSS, JS) that the desktop draws in a sandboxed frame of its window; `bridge.js` (with `tmk.Element`, the base of an element with behaviour; it also measures the page for a brain: `seen`) goes into every one after the CSS of the elements, `document` makes what the frame serves (ARCHITECTURE.md, "A face", "What a brain sees of a face") |
| `tmk/components.py`, `packs/components/` | `components.tmk`: the named elements of the Glassy look (CSS, and a small JS where one needs behaviour) that every face uses, so one change restyles every app. The ones that ship are folders `packs/components/NAME/{element.md,element.css,element.js}` (`tokens` and `base` first, then the others by name; the element list lives there and nowhere else: the gui-app skill gets it by a marker), read from there until the user changes one; the brain's `component` action (typed line only, refused after web text) and `:component` change it, with small edits and undo; `css_fault`, `js_fault` and the sizes check each one; `/components` is `uifiles.folders` |
| `tmk/tokenuse.py` | what the brains used as numbers (input and output tokens, cost, per call, per brain, the last 300), counted once per call in `Gate.ask` from the figures a transport tells (`brains._tell_figures`, never the trace's phrase); the data of the source `tmk.brains`; memory only |
| `tmk/sources.py`, `desktop.py` | M6: the read-only data an app binds (`host.*`, `tmk.*`) and the windows both frontends share (clock, timers, open triggers, an app's requests out and their replies, trust, the mark of a window that has requests out) |
| `tmk/web/blocks.js`, `style.css` | the block renderer and `paintFrame` (a frame drawn into a window in place), `fillLast`, `sendEvent`: one module that the server gives `/desk/` as `/blocks.js`; `style.css` is bundled into the desk at build. `tests/test_desk_page.py` and its neighbours (`test_desk_prompt`, `test_desk_sees`, `test_desk_fill`) drive the real page in headless chromium over the DevTools protocol (`tests/cdp_page.py`, standard library only; skipped without chromium) |
| `desktop/`, `tmk/web/desk/` | the new desktop at `/desk/` (design in the workbench): unkernel's page built from a pin with our overlay (`desktop/build.sh`; its note `BUILT` holds two hashes from `sources.py`, of what it is made from and of the files it made), the build committed, no Linux in it; what a person would change later (words, limits, the Terminal's name and size) is in `desktop/overlay/settings.ts` only; `tests/test_desk_page.py` (headless chromium), `tests/test_desk_build.py` |
| `tmk/composer.py`, `tui_prompt.py`, `clipboard.py` | the prompt of both frontends: limits and the tokens of big pastes and pictures (pure; `desktop/overlay/prompt.ts` has the same numbers), the terminal's `Prompt`, and the system clipboard behind Ctrl+V |
| `tmk/bar.py`, `layers/input_bar/` | the input bar: a Tiny C tool that decides ghost text, a hint and Tab's order for the terminal's prompt, in an engine and thread of its own; `facts`, `kind` and `offer` check every answer with the parsers of Enter (ARCHITECTURE.md). `:bar off` is kept |
| `tmk/tui_images.py` | pictures in the terminal: what it can draw (`detect`, once, before the screen starts), decoding with limits off the UI thread, kitty placeholders and sixel |
| `tmk/tui_windows.py`, `tui_blocks.py` | the terminal's windows (`Desk`, `Pane`) and the blocks as widgets; `tests/test_tui_windows.py` drives them headless |
| `tmk/tui_ask.py` | the terminal's security window for a held answer or a host (`Ask`): fixed orange, drawn by the screen, answered as a typed line with the question's number |

## Rules that must hold
1. **Bit-exact.** The engine's token trace equals the reference interpreter's, with and without `--no-fused` (the generic sparse path)
   and `--no-fastpath` (the dense oracle). An engine change runs
   `tests/test_bit_exact.py`, `tests/test_fast_engine.py` and `tests/test_fused.py`.
2. **Base ROM is immutable.** `build-out/` (`base.tmk`) changes only through `git pull` + `./build.sh`. A user session never writes it; user tools go to the state dir (`code/`, `user-code.tmk`).
3. **New code passes every gate**: `tc`, the `tas` verifier, the dry run, POST (`post <nonce>`), and it can be rolled back.
   `post` is a reserved name and `post.c` is pinned by hash.
4. **A brain has no reach outside the action list** in `tmk/actions.py`. Do not give one a host tool, a file path or a raw splice.
   Removing, renaming or replacing a grown command (`remove_tool`, `rename_tool`, a `build` of a grown name) is an action, but only on a turn of a line the user typed
   (not an attachment alone), never from a UI callback or a mini-app (`Cockpit._check_typed`); the line need not name the command, and `:undo` takes the change back, which the answer says. Web text that is labelled as such
   (a page fetched, a file written from one, a window of an app web text made) cannot cause one: a turn that read it is held. A local file nothing labels is read as the user's own, and a brain may act on it. Base and reserved names are refused in `grown.plan`, whoever asks. The three kinds are `code` for the gate (`Gate.judge`; a policy
   with `build` off denies them, a typed `:rm-cmd` and `:mv-cmd` still work: nothing new is compiled): every action of a group is judged before anything of it runs, a denied one denies
   the group, a held one holds it and what follows, and `:approve` makes the held group one `edit_tools` call again. A brain's build in a group needs a usage too, and a tool that web text shaped keeps the tag `web` through a rename.
5. **Control bytes are protocol.** `0x01 0x04 0x05 0x15 0x1e` carry meaning between engine and host; text from outside goes
   through `sanitize()`.
6. **Secrets stay in the environment.** Config names the variable; errors, logs and stored documents never hold the value.
7. **TMK2 header contract** (`tmk/layers.py`): 64-byte header (magic, format/ABI version, `layer_type` BASE=0 USER_FS=1 USER_CODE=2 REFLEX=3 MEMORY=4 EVO=5 PACK=6 SECURITY=7 POLICY=8 CONTEXT=9 TRACE=10 HISTORY=11, flags, `base_abi_hash`, payload size, checksum). New layers add a type; they do not change the header. Loads are bounds-checked; writes are atomic. `PACK` has subtypes in its body (`ui`, `style`, `skills` and `components` for `ui.tmk`, `style.tmk`, `skills.tmk` and `components.tmk`, `pack` for `packs/*.tmk`); a new kind of pack is a subtype, not a new type.
8. **State-dir isolation.** User state (`--state-dir`, default `$XDG_DATA_HOME/tmk-os/default`) lives outside the repo. Never overwrite `user-fs.tmk` with a partial state: a file that did not load completely disables write-back, and a bad layer is quarantined under a unique name.
9. **One place per machine question.** Every engine start takes its device and fastpath flags from `hardware.engine_args()`: never thread a
   parameter for them. An OS-specific call goes in `engine/platform.h` or `tmk/hostos.py`. The engine reads and writes files as bytes.
10. **Offload is opt-in.** Nothing contacts another machine unless the user gave `--offload` or `$TMK_OFFLOAD`, and a peer's reply is checked
    before it is used.
11. **Who may write `reflex.tmk` and `memory.tmk`.** A reflex is taught only by a typed line (one line, no attachment, UI callback or mini-app) that the first brain
   answered cleanly with run actions, and never a destructive one (`rm`, `>`, `>>`). Memory is written by the user (`:remember`; in English only "remember that X"
   with one plain statement) and by a brain's `remember` action only when its text is quoted from the line the user typed in the same turn
   (`assoc.mentions`; a negation in the line must be in the quote). Text from a file, a page, an attachment or a mini-app never is. A new
   writer needs the same test as `tests/test_reflex_memory.py` (hostile page, mini-app, secret). Forgetting erases only on an exact hit (id, subject
   or whole text), writes the files first and the in-memory layer last, and must reach the layer files, their rollback slots and quarantined copies
   (and delete the undecodable ones), the history and the cockpit's in-memory turns. A change of the facts puts every reflex on probation.
   `:forget TEXT` also removes the trace records that mention the text; English "forget X" acts only on a stored fact or learned line (it may be a
   request for the brain: "forget the last commit"), so a text only the trace holds needs `:forget`.
   **Sleep is a writer too** (`tmk/sleep.py`): it adds a fact only from one KEYBOARD-trust typed line, quoted word for word with its negation, never a
   question or an "if" line, and only ADDS (it never replaces or evicts); it makes a reflex live only when a fresh answer to the line gives the
   same commands, and nothing below MODEL trust. It writes only inside `Cockpit._commit`, which holds the turn lock for milliseconds and gives
   up when a turn is on (one that waits for a brain included), and checks again that the record it worked from still stands. A memory change it could not write is taken out again,
   so memory says what the report says. A pass asks each line of the brain that answered it, never another, and asks it with exactly the prompt an awake
   turn sends for that line (`Cockpit.reflex_prompt`, the same `_compose`), secrets hidden by the same vault: a different wording made a real brain answer
   differently. **The idle pass makes calls nobody typed**, so a remote brain is counted per UTC day against `Policy.self_calls` (`Gate.ask(own=True)`, `/sys/self-spend.json`; default 0, so `--sleep` asks local brains only; `:budget N` writes it to
   `policy.tmk` through `policy.mount`, the one writer, a typed line only; a damaged policy is `strict` = 0; a typed `:sleep` is not counted; a failed own call ends the pass for that brain until the user types). A question whose prompt would carry web text (a web-labelled note), or lacks a part that a full vault withheld, is not asked, and a refusal by the gate (policy, a spent day, a full
   vault) ends the stage quietly: nothing is confirmed or dropped. `:forget` reaches `trace.tmk`
   before it changes memory (the file has no rollback slot and a damaged one is deleted) and removes every record that mentions its text, fact or
   not, so a fact cannot come back from a trace record. Neither `trace.tmk` nor `reflex.tmk` keeps a line or a command in which the vault finds a credential (`Gate.credential`: every kind but the personal ones, so an
   e-mail address or a phone number stays). Limits: a trace record keeps the line and commands the user typed in the clear, the
   file is not encrypted, and the last 3 seconds of turns are lost in a kill (the file is written on a timer, not per turn).
12. **Only proven winners reach the live tools** (`tmk/evo.py`). The judge is never a brain: a case is a command of the trace or an example the user
   typed, and the expected output is what the current tool prints or what the user wrote; nothing a brain says is evidence. A brain sees the
   source of the tool, or the task and the FIRST example, and no other case. A round whose expected outputs could not reject a program that
   prints one constant is refused before a brain is asked: fewer than two different non-empty outputs for an optimization, fewer than two
   examples with different outputs for a new tool. A candidate is built and run in a copy of the state (`tmk/shadow.py`), never in the live one; the winner goes in through
   `Runtime.swap_tools`, which checks it cold and puts the old files back on any failure. Every swap of grown tools, by evo or anyone, is written
   to `history.tmk` before `swap_tools` changes a file (the tool is not installed when that write fails), a `build`, a typed `tas` or `persist` adds its record after the splice, and a change that
   was cut off is settled at the next start against the journal, so an installed tool always has its `:undo`; `evo.tmk` keeps no change number, and `:devolve` finds the change in `history.tmk`. Evo never touches a base command, a reserved name, an
   entry without its source or a tool of a pack, and `:evolve`, `:devolve`, `:undo`, `:sleep` and `:compile` are reached only by a typed meta line: never
   a brain action, a UI callback or a mini-app. A policy without `build` refuses `:evolve` and `:compile` with one line before any brain or compiler
   is asked (`:undo`, `:devolve`, the put-back after a failed check and the settling of a cut-off change stay allowed: they only restore, and an entry put back is the entry as it was, its `web` tag included). Web text never shapes
   an installed tool: a build that web text shaped (or a `:compile` of a web-labelled file) is tagged `web` in the journal (a typed `tas` of a web file too), never evolved, and a line that runs it is web in output, files and UI (`Gate.read_trust`); what a line read is decided before it runs, so a line that also removes the file stays web; the rebuild of `/src` tools after a new Base ROM or a cut-off install keeps the tag (old entry `web`, or a `/src` file labelled in `/sys/provenance.json`; unreadable labels count as web) and builds no labelled file that was never a tool (`evolve.web_files`); a trace record
   of a turn that web text shaped keeps that trust and is no case; a case whose lines read a web-labelled file is left out (a typed example is not, but its report counts as web: it quotes what the tool printed). What a brain reads in an
   evolve prompt is: the system text (command names, UI document), the tool's source or the task and the first typed example. `:compile` builds the compiler `pseudo` only from `packs/pseudo/pseudo.c` and refuses a tool of
   that name that the user built or a pack brought (`pack` together with `web`). A pack's tools are built only by a typed `:pack add NAME` after this session showed their
   sources, with the tags `pack` and `web`; their usage text never goes into `user-code.tmk`, which is read as the user's own words.
13. **One writer per layer.** A layer of the state dir is written by `manifest.commit()` only, with a summary, one capability with a usage line
   per thing it offers, and a changelog line (`trace.tmk`: `:sleep`; `evo.tmk`: `:evolution` and `:devolve NAME`; `history.tmk`: `:undo` and `:history`; `ui.tmk`: `:app NAME` per app and `:key` per mapped key; `style.tmk`: `:style KEY VALUE` per setting; `skills.tmk`: `:skill NAME` per skill of the user's own and `:skill on NAME` per skill turned off; `components.tmk`: `:component NAME` per element of the user's own and `:component on NAME` per element turned off; a user-code swap says who made it:
   `brain:NAME`, `user` or `host`; the body of `user-code.tmk` holds a digest of the tools' frames, so a tool replaced by another with the same usage still leaves one). No manifest or changelog text holds a line, a fact or a path of the user. Never call `write_layer` on the state dir: a layer that does not describe itself fails `commit`.
14. **Everything to and from a brain passes `tmk/gate.py`.** `Gate.ask` is the one place that calls a brain (policy, the day's count, scrub,
   restore); a test counts the `.ask(` calls and names the files that call `gate.ask(` (the cockpit, the evolver and `tmk/brainservice.py`, which asks for the apps' requests; a conversation is asked as a brain is: `.chat(` is called only inside a conversation). `Gate.ask(own=True)` is for a call nobody typed (the idle pass today): it counts against `Policy.self_calls` first. A `Gate` is shared by a turn and the requests beside it: what a call sets for the caller (`withheld`) is per thread. New text in a prompt is scrubbed before it is clipped and brings its trust
   (`Trust.WEB` for anything an outsider wrote). New text shown in the transcript brings its trust too, because the next prompt quotes it. A new
   action or side effect gets a row in `NEEDS`, a rule in `Gate.judge`, and a test that plays the hostile page. When something cannot be
   known (a damaged label file, a line that does not parse), take the lower trust.
   A conversation's web mark is lowered before the question is sent (so a cancel keeps it) and only `:clear` raises it: not `:trust`, `:approve`, `:forget`, compaction
   or a restart of the brain's process. Background work (sleep, `:evolve`, a reflex prompt) never gets a conversation, and `:clear` is a typed line only.
   A held text, and the note of an app or tool made with the web mark, say "type :clear and ask again" only when web text in the conversation or the recent turns is the only reason (`Cockpit._clear_would_help`).
15. **`security.tmk` is a copy to read.** Never load a rule from it. A policy may only narrow (`CEILING.narrow`; `self_calls` takes the smaller value like the others, and a file without it means 0).
16. **Apps, `ui.tmk` and `style.tmk` are data under the user's hand.**
   - *Who changes them.* A typed line (`:app`, `:rm-app`, `:key`, `:layout`, `:style`, `:undo-ui`), the chrome of a frontend, and a brain on a turn of a typed
     line (actions `app remove_app open_app desk style`, held at MODEL trust). Never a click in an app, a callback or a mini-app: an app's `open` opens
     an app that is installed (`install=False`) and nothing else. A definition holding a credential is refused. One writer per layer (rule 13), one change at a time through `UILayer`/`StyleLayer`. Every change of a live layer goes through `history.tmk` (written ahead, settled after: #85), and `:undo`, `:undo-ui`, `:component undo` and `:skill undo` take changes back through it; a layer keeps no undo of its own, and a new `LiveLayer` is in the history without more code.
   - *Quiet lines.* An app reads the kernel only through `Cockpit.peek`: judged by `Gate.judge` at the window's trust, no write, no splice, no unknown effect, no event, history, trace or reflex, the turn
     lock only try-taken (busy = skipped; free while a turn waits for a brain). A visible `run` or `ask` goes through `Cockpit.app_event` and is held like any other line. An `ask` with `into` or `reply`, from any handler or trigger, is a request to the brain service (`tmk/brainservice.py`, ARCHITECTURE.md "The brain service"), not a turn: it runs on a worker thread beside the user's turns and the other requests, the brain gets the app's message as data, no
     recent turns or conversation, may only `fetch` and `say`, and nothing of it enters the transcript, the recent turns, a conversation, the trace, reflexes or memory; its `say` comes back through `Instance.reply` (a failure through `Instance.refused`) at no more than MODEL trust (web after a fetch),
     with every secret still a placeholder (`Gate.ask(restore=False)`: an app could ask for the secrets of other texts by number). It never touches a held list or the question about a host, and shows no text, so no page text can come between a held list and `:approve`.
     A request's fetch needs a host the user allowed for good or for the session (never a turn's own-request host) and one the app names in its `hosts`; `Net.fetch(permit=...)` asks again at every redirect hop. A file it attaches is read through the gate like a `cat` at the request's trust (the policy's scopes bind), and its label lowers the reply's trust. What an app does by itself (a trigger, a reply or failure handler) may only `set`, `if`, make quiet reads and requests, and counts against an hour's budget of requests it made without the user's hand (30 for an app, 120 for all). The user sees and stops requests with `:requests [stop [APP]]`.
   - *A window's line.* A face app may have a `line` (`"line": {"into": VAR, "hint"?}`, tmk/apps.py): the desktop draws an input bar of the page's own at the foot of its window, outside the face's frame, and a line typed there (`POST /api/desk_line`, `Desktop.line`) is a typed line: the same path as the main prompt (KEYBOARD trust, the gate, actions, brain questions, the busy rules, history and trace once), marked `via` the app. Its output is appended to `VAR` at the trust the turn earned (`done.low`, the window's lowered with it, under the epoch check). A face never sends one: the route is the page's, and the page sends only what a person typed in the bar. The route takes no `q` (the line decides no question). Never add a path from a frame message, a handler, a trigger or a callback to `desk_line`.
   - *Host data.* `host.*` readings are in no prompt of their own accord: an app that binds one, or has a `line` (what a typed line read lands in its state), cannot `ask`, request or run a visible line, and a reload that drops the binding or the `line` starts its state anew. A brain sees them only when it reads that window (a `use`, or `cat /sys/ui/NAME/screen`, process names and the like included) on a line the user typed. Text from a source is cut and every string of a frame is defanged (`desktop.safe`).
   - *Trust.* A window's trust is the lower of its entry's (`web` when web text shaped the definition) and what its state has touched; it only goes up when the state is fresh. The `Instance`
     owns both and an `epoch`, in one lock: an effect carries the epoch and trust of the moment it was made and is judged by them, what the host asks of the world for an app (readings, a quiet
     line) is handed back with its epoch, and anything of an older one is dropped (the guard of a turn or a quiet line runs under the turn lock). Never read a trust or a label in one step and
     use it in another: read them together, or carry them with the thing.
   - *Work a definition chooses is bounded where it is done.* One `Fuel` pays for an event or a frame, evaluation, render and the copies of what was drawn alike: units, charged by what a call walks
     (a compare, like every walk over a value, spends fuel; a value an expression makes is capped as a tree), and `CPU_SECONDS` of the thread's own CPU (`thread_time`, never the wall clock) as
     the bound under every charge. The quiet reads of one call and a trial share one budget each. A frame that runs out of time says so in its window and no installed app is sent back for it (a new definition whose trial runs out is refused, as for any other problem).
     A new function or block that walks a value is charged and has a row in `tests/test_apps_bound.py`. The cockpit starts and answers whatever `ui.tmk` holds (`autostart` runs on a thread of its own).
   - *No app name in the host.* `tmk/*.py`, `tmk/web/` and the frontends know how to run and draw *an* app, never which (tests may name the bundled ones). The bundled apps are files of `packs/apps/`; `tests/test_apps.py` checks every one.
   - *Frontends* send a window id, a `rev`, a block id, an item index, a key or values, and for a table row or a tree item one `act` ("click"; "open" for a table row double-clicked or entered; "toggle" for a tree's arrow; absent or one of the three, else 400, and an act the block has no meaning for is ignored by the server): never a command or an expression. The one place a frontend sends a handler's name is a face's page (`desk_call`, tmk/face.py): the name is checked against the definition's `on` (`Instance.call`), the arguments are taken by name from capped plain values, and a window with no face refuses it; the clock's, `ready`, reply, failed and trigger handlers are never called by a face (`apps.system_handlers`). The page also says `desk_scene`, how its desktop looks as a whole (`desktop/overlay/scene.ts`: each window of the manager with its place, minimized and maximized, in z-order, the focus, the page's size, the Dock's tile labels and the last page errors), for a brain to read as `/sys/ui/desktop` (`uifiles.desktop`: a line for each window from the top, `covered by NAME (N %)` computed from places and order, then the page, the Dock and the errors). `webui._scene` takes exactly its keys and limits (400 and nothing changed otherwise; a face has no way to the route: the page's own code sends it), `Desktop.scene` keeps it in memory for the page that said it (the newest page's is read, and the file says which and how long ago), every string defanged; the title of a window of tmk is the server's with `[web]` first when web text shaped it, the file quotes every text it holds (one line a window whatever a title says), and reading it lowers the turn to the lowest trust of the windows it names (WEB for a window the server no longer has and for a Dock tile with the web label: `Cockpit._window_trust`, `_desk_trust`). It is data only: never a line, a call or state, and `desktop` is no app's name (`UILayer.put_app` refuses it). A face also says `seen`, how its bridge measured the page (`desk_seen`, for a brain to read through `uifiles`): data only, built again by the page from the fields it should have and dropped whole when it is not (blocks.js `faceReport`, then `webui._seen`), and taken only from the document the page loaded last (`ready` too: both carry the id of the frame's document, which no earlier document knows, and the old one runs on until the new one has loaded), at the app's own trust like its frames; it is never a line, a call or state, and no path leads from it to `desk_line`. `desk_call`, `desk_set` and a face's `key` and `up` all need a real click or key in that frame (`blocks.js` `spend`: a gesture message of the bridge, the browser's user activation, the frame's focus, one use each), and `desk_call` and `desk_set` carry the epoch of the document (`desk_face` gives it, in the stamp too) and a stale one is refused (rule 16, Trust); `desk_set` stores declared state only and runs nothing, and what a face sends back unchanged is put back as the app held it (`desktop.restored`: the face is told `safe()` text). The desktop focuses a window, not its frame, when a person clicks the title bar or the dock, so the frame has the focus only after a person pressed something in it. A brain's `use` presses a face (`[Label]`, `(field=v)`; roadmap 3b, `_Using.press`, tmk/desktop.py): the one other way a call or set of a face runs with no gesture. The server makes a one-time token for each press and sends it down (`press`) for the one desk page whose report it found the control in (every page names itself in its `seen`, `page`, and says in `after` which press its measure follows; a page that is not named ignores the message, so a press is never carried out twice or answered "not loaded" by a second tab); the page gives it to the document it loaded last only (`blocks.js` `facePress`, `fc.press`), the bridge holds it during one synchronous dispatch of a click or an input and tags the calls and sets made then with it and the document's id (`bridge.js` `tag`), and the page forwards a tagged call, with no gesture, only when token and document are the ones it sent (`pressOf`; any other tag is dropped, never taken for a gesture). The server runs one only through `_Using.hold`: the press is open (not answered, within `PRESS_WAIT`), token, page and the face's epoch are its (the page's name is checked on every call, set and answer, so a second page can neither call with the token nor end the wait), at most `PRESS_CALLS` came; the app is lowered to the turn's trust first and the effects are named in the press's own list (`hold` gives it, `_after(named=...)`), not made, whether or not the `use` is still there when the call has run (a request with a `failed` handler that it names after the use ended is refused at once, `_Using.late`, as the end refused the rest), so a press never runs at the user's trust (a turn at web trust stays at web trust) and a tagged call with no press open is a 400. `desk_pressed` only ends that wait, and its reason is cut and defanged. An untagged call, and a call from a timer or a promise, still needs a real click or key. Never give a tagged call the user's hand (`hand=True`), a path to `desk_line`, or a token that outlives its press. A face that forges the bridge's gesture message can still act as often as it likes while the page has the browser's transient user activation (a few seconds after any press, in this page or in the frame) and the frame has the focus: known, not closed. A frame's network is stopped by its CSP and, for what carries no request (a lookup, a navigation), by `Connection-Allowlist: ()`, which only Chromium knows: another browser leaves that gap, shared with html cards (ARCHITECTURE.md, Security). A definition that web text shaped is refused a face, and the components CSS (`style.tmk`) is checked for anything that loads or leaves its tag.
     The id of a row or tree item, its cells and the callback all come from the server's copy of the frame of that `rev`, so a double-click acts on the row first pointed at even when the first click changed the rows (when it took so many away that the second click lands outside the table, nothing opens). The lock order is in the docstring of `tmk/desktop.py`; keep it true when you add a lock.

17. **A brain reaches what the user's own act reaches, and web text gets one question: the held answer** (`tmk/netaccess.py`; the baseline is a Claude Code that curls what it is asked to, localhost and the LAN included, and
   asks before it acts on what it read). A host is allowed for good or for the session by a typed line (`:net-allow`, `:net on`) or by the answer to an app's `[permissions] hosts` question (`session`, `always`, `no`). Beyond that
   list, a brain's `fetch` of any host (localhost, `.local` and the LAN too: no `--lan`) runs with no question when the turn is the user's own act (a line they typed, or a click in a window web text did not make:
   `Cockpit._click`) and nothing below MODEL trust shaped it (the prompt, a page fetched, a web file read, a web-marked conversation; `Cockpit._free_hosts`); the hosts of one answer are allowed together, before the first
   runs, and only until the turn ends (`NetAccess.begin_once`, `end_once` in `_turn_of`'s `finally`: no host of a request beside it, `standing_listed`), and a host the user listed reaches the LAN on such a turn too
   (`lan_once`). A new host on any other turn (web text shaped it, nobody began it, a paste or an attachment that does not name it, over `MAX_FREE`) is not refused: the whole answer is held in the orange window
   like any action web text shaped (`Cockpit._carry_out`, `_hold`: nothing of it ran), and the user's `:approve` runs exactly it with the trust its author had (so the web label and every later write stay the
   gate's), with its hosts allowed for that run only, public addresses only (`_free_hosts(approved=True)`): no question is asked in the middle of a turn, so none can drop the web text. A paste (a text of several lines)
   or an attachment may hold text the user did not write: only a host that text names literally is allowed (`NA.named_hosts`); a single typed line or a click keeps any host. A private address that web text shaped
   the turn around (or that nothing allowed) is refused, not held: only `:net-allow HOST --lan` opens it for such a turn (SSRF from a page). A typed `curl` that passes the policy check turns the network on (for the
   session, not after `:net off`), may be a private address at its first hop (`Net.fetch(private=True)`; a redirect hop is checked as ever), and is checked for the policy's hosts only (`Gate.url_problem(typed=True)`:
   what is in a URL the user typed is their own send); a brain's URL never carries a secret out (K5). `:net off` is the user's and wins: nothing runs until `:net on`.
   The policy (`Gate.host_problem`) refuses even their own line; `net.tmk` has no rollback slot and a damaged file allows nothing; an allow that is saved is written first and applied after (a failed `:net-deny` write still
   takes the host out of the session); no manifest or prompt holds a host. A request of an app to the brain service, a button and a mini-app never widen the list; a request fetches only from the user's standing list
   (`NetAccess.standing_listed`), and `:approve` widens nothing but the run it approves.

18. **The brain trace is memory only** (`tmk/brainlog.py`, `:trace`). Its text (prompt as `Gate.ask` scrubbed it, answer with placeholders, errors after `gate.scrub`) reaches no prompt, event, history, layer file or app
   source, and `:forget` and `:clear` empty it. The numbers of a call (tokens, cost: `tmk/tokenuse.py`, the app source `tmk.brains`) come from what the transport tells (kind `tokens`), never from the trace's phrase, and hold no text. A sink (`on_event`) only watches: a brain call with one is the same call without it (the same answer, the same errors, the same cancel and deadline), because the gate always passes one: a fault in a streaming path breaks calls that work without it. The cockpit's trace steps never break a turn or set `gate.withheld`. A new transport sets `streams = True`; the TUI draws on its tick through `panels.clean()`.

19. **The turn lock is given up only while a brain is asked** (`Cockpit._waiting`, #34). The turn parks around `gate.ask` in `_attempt` and nowhere else: it saves `_TURN_FIELDS`, lets the lock go and takes both back on every
   way out before it touches a field; the actions of an answer always run with the lock. While it waits, a line may run beside it only when `Cockpit._beside_why_*` says so (no brain, no network, no code, the folder as it is,
   judged ok at its own trust, or a look that changes nothing), and the frontends ask the same function (`beside_problem`), never a copy of its rules. A line beside drops no held list or question about a host, corrects and
   teaches nothing, and what it printed never counts in the waiting turn's trust or prompts (`_unshown`) but does in the next turn's. A new field a turn assigns goes in `_TURN_FIELDS` (or `SHARED` in
   `tests/test_cockpit_beside.py`, which fails until it is classified); a new user of the turn lock says what it does while a turn waits (`Cockpit._parked`): `_commit` (sleep) stays out, `peek` and `_read_attached` go in, `close()` waits for the turn itself.

## Known limits
- ramfs (the batch engine and a `LiveShell` without a state dir; with one see the next bullet): 32 inodes x 128 KiB per file (FCAP), 15-byte names, pipes 128 KiB, command line 511 bytes. What does not fit, or cannot be carried out as written, is refused whole with one `sh:` error and no effect (nothing runs, no `>` target is made or emptied): a longer typed line, and a `;` part with more than 4 stages, an empty pipe stage (`a | | b`, `a |`, `| a`), a redirect with no file name (`echo a >`) or a second `>` (`>>` too) or `<` (the other `;` parts run). A line has one `<` (the first stage's stdin) and one `>` (the last stage's stdout), wherever it writes them. A command gets every word of a line (up to 256); `tmk/policy.py` `_parse` is the host's copy of this reading (`refusal(line)` says why a line is refused: `tmk/dialect.py` keeps no such line as a reflex, `tmk/appspec.py` refuses an app's `run` that is one) and `tests/test_shell_words.py` compares them. The buffers sit at fixed addresses from 0x20000
  (`kernel/microkernel.c`, "memory map": tool RAM, iobuf, pbuf, tc output, tas tables, fdata last; ends below 8 MiB) so every
  load/store immediate stays below 2^16. A byte through `cat` costs about 160 tokens and through `wc` about 240, so a full file is one
  `cat` turn (21M tokens) and a session (50M) holds about two of them. `tas`: up to 16384 instructions and 4096 labels, about 4700
  tokens per instruction. A splice may not take the program past 2^17 instructions.
- A session ends at the engine's `--max-gen`: 50M generated tokens by default (about 25 KB of typed commands), 200M for the engine of
  `Runtime` (the cockpit), which passes `max_gen` through `LiveShell`/`EvolvingShell`. With a state dir the files live in the host
  VFS (`tmk/vfs.py`, served to the engine through its host-call stop, no mount and no size limit); `user-fs.tmk` is read at open and
  written back by `LiveShell.sync`. Without one the ramfs is as before (`tmk/dma.py`).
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
  128 KiB at `0x20000`, zeroed at every start. A compiled tool stores only with `tool.store8` / `tool.store` (the machine's own operations), which write each byte only inside tool
  RAM (a wild pointer, an index past an array, a write into `argv` change nothing; a word across an end of tool RAM writes its inside
  bytes, where `tmk_sw` drops it whole); loads are not checked. `tmk_sb`/`tmk_sw` stay in the kernel's ABI for tools saved before. The exit status
  (`return n`) is not shown by the kernel's shell.

- **Evolution and `:forget`:** `:forget` does not reach a tool's usage line (the journal entry, the manifest of `user-code.tmk`, the layer list of a prompt) nor what the brains wrote as tools: the Tiny C source in a journal entry (`"source"`), its rollback
  slots (`slots/ext_tools.json.N`) and `history.tmk` (which holds the journal lines that an undo puts back: no request or example the user typed, but a source may hold a value typed into a request). A fact that a source
  holds stays until that tool is removed.

- **M4 layers:** a reflex replays fixed commands, so it can be stale when a folder's content changed (`?line` asks a brain again). `reflex.tmk` and
  `memory.tmk` are not encrypted. Remembered facts go to the brain you configured, in the prompt. A forget cannot reach text a brain already
  received, pinned UIs, kernel files and notes that hold the fact, or SSD blocks. The secret check catches what looks like a secret; it is not a guarantee.

## How to
- **Add a builtin to the base kernel:** write `kernel/builtins/<name>.c` with `static int cmd_<name>(void)`, add the name to
  `builtins.txt`, run `./build.sh`, add a case to the tests. Every string byte costs about 3 instructions; avoid
  `a < 0 ? -a : a` and other sign tricks that lower wrongly (ROADMAP, Phase 3.6).
- **Change what the kernel costs:** a change to `kernel/`, `tc`, `tas` or the lowering must keep four fixed workloads (`bench/workloads.py`) within 1 % of the tokens in
  `bench/token_record.json`, up or down (a saving fails too, so the record stays tight); the test says which one. If the change was meant, `uv run python bench/workloads.py --update`
  and commit the record. The record names its clang: under another version the test skips, so after a clang update run `--update` on an unchanged kernel. `uv run python scripts/hotspots.py [workload]` shows the busiest loops, the expanded operations (a divide or mask by a constant can be a loop) and fusable groups.
  clang folds source into forms the lowering pays dearly for: a shift by a variable (a loop), `q + q + 1` as an `or` (250 tokens), a branch as a `select` (both sides always run; `tmk_udiv` needs a `volatile` barrier to keep a real branch), a run of stores as a base and offsets (each offset an add). An empty `__asm__("" : "+r"(x))` between the two statements keeps them apart (`tmk_udiv`, `tmk_ram`; `tests/test_limits.py` holds their cost).
  More of the same, found in `tas` (a third of the compile workload; `tests/test_limits.py` holds its cost): an `if (h == A) ... if (h == B)` chain becomes a switch sorted by value, so its hot cases are no longer first (a barrier after each test keeps the order); `p[k]` and `s[i + 1]` are a constant and an add each, where `p++` is one instruction (step the pointer behind a barrier); a mask of 13 bits (`& 8191`) is 268 tokens, one of 16 about 60; a divide by ten for each digit is 2,000 a digit (`fmt_int` compares with 8, 4, 2 and 1 times a power of ten); and output of the console goes byte by byte as an output op, so building a frame in a buffer and copying it out costs more than the output itself.
- **Add an operation to the machine** (`local.addi`, `tool.store8`, `tool.store` are the examples): the interpreter graph and the reference interpreter in
  `vendor/transformer-vm/transformer_vm/wasm/` (record it in NOTICE), the lookup tables of `tmk/splice.py` (`WRITE_OPS`, `IMM_OPS`, `col_values`), the
  cost model of `scripts/hotspots.py`, and `DEAD_OPS` in `tmk/link.py`: the base ROM must hold every opcode once or `tmk/fuse.py` makes no fast case for it.
  `tests/test_link.py` fails when one is missing. An opcode in `WRITE_OPS` skips the range check of the tool stores: never add them there (`tests/test_tool_store.py`).
  The template MILP is solved again (20 s) and a clean `./build.sh` takes about 50 s. Then `bench/workloads.py --update`.
- **The verifier** (`tmk/tas.py` `verify_body`, one linear pass) holds every frame: only the ops of its table (no `output`, `input_base`, `halt`), no raw
  `i32.store*` (a tool typed in `tas`, whose journal entry has no `source`, may still use them, as before: `tas.typed`), externs only from the kernel's exported ABI
  (`ksyms` `funcs`: parameters and results, `ext_dispatch` out), the stack the same depth on every path to an instruction, never under its function's frame, 1 at a
  `return`, an internal call taking the `local.set`s its callee opens with and giving 1, locals and `local.addi`'s packed index under 64.
  A new ABI function is a kernel export; its counts come from the wasm type.
- **Grow a tool at run time:** write Tiny C and call `Runtime.build(name, source)` (tc -> tas -> verifier -> dry run -> POST -> live
  splice). `build` refuses a name that is a command already; to replace, rename or remove a grown tool call `Runtime.edit_tools([("build", name, source, usage, tag),
  ("rename", old, new), ("remove", name)], by)`: the edits run in order, what has no frame is compiled once, and ONE `swap_tools` makes it all or nothing and leaves `user-code.tmk`
  described in the same step (its changelog says `by` and each edit). A rename keeps every key of the entry, with the usage under the new name; a replacement keeps none.
  A rename also renames the function in the stored source (`tc -n` starts the function called like the tool, else `main`). The tool is the function named like it (else `main`); it may take `(int argc, char **argv)`; `return n` is its exit status.
  Output goes through `putc puti puts print` (`puts` adds a newline); `getchar()` and `getc(fd)` give -1 at the end, `open(path)` -1 for a
  missing file, `read(fd, buf, n)` needs a tool array. A tool changes files with `fopen(path, mode)` (1 truncate, 2 append; -1 refused), `write(fd, buf, n)` (a tool
  array, not an argument or a literal), `unlink`, `mkdir`, `rename`, `opendir` and `readdir(h, buf, n)` (0 end, 1 file, 2 folder); a tool whose frame calls `tmk_fopen`,
  `tmk_unlink`, `tmk_mkdir`, `tmk_rename` or `tmk_wfs_open` is a **writer** (`tas.writes_files`, the one place that says so): its line is judged as a `>` to anywhere, never a
  reflex, and `:evolve` never changes a writer nor makes one (docs/ARCHITECTURE.md, Files). A new file call in the kernel's tool ABI is a new row of `FILE_WRITERS` or a test that it cannot write. No bit operators, `struct`, `switch`, `do`, `sizeof`, casts, `printf`, `malloc`,
  `#include`. The whole subset is in the comment at the top of `kernel/builtins/tc.c`; the prompt for a model that writes tools is
  `SYSTEM` in `tmk/cockpit.py` (keep both true together: `tests/test_tc_tools.py` builds the prompt's example). Check a tool as
  `tests/test_tc_tools.py` does: compute the expected output in Python, run it through the real engine.
- **Add a kind of evolution case:** a `_Case` in `tmk/evo.py` has the kernel lines to run, which of them run the tool, the folder, and the expected
  output of each judged line. Its expectation must come from outside the brains (what the current tool prints, or what the user typed): add it
  in `_trace_cases` or `_own_cases`, never from a brain's text, then a test in `tests/test_evo.py` with a candidate that is wrong only on that case.
- **Evolution on a journal with repeats:** a name or a persisted path may be in `ext_tools.json` twice (first splice of a name wins, last persist of
  a path wins). `swap_tools` keeps such repeats as they are and refuses new ones; evo acts on the first entry of a name (`evo._put`).
- **Add a kind of brain:** one class with `ask()` in `tmk/brains.py`, and its keys in the registry.
- **Add an action or a UI block:** `tmk/actions.py` or `tmk/ui_schema.py` first (validation and a test), then `cockpit.py`,
  then both frontends. An action also needs its rule in `Gate.judge` (rule 14).
- **Add a block:** the shape and its checks in `tmk/ui_schema.py` (with a test that a malformed one is refused), a builder in `tmk/tui_blocks.py` (`BUILDERS`)
  and a renderer in `tmk/web/blocks.js`, both drawing from the same block. A block that draws itself in the terminal returns one `rich` Text for its width. Check it
  in both frontends, with the no-Omarchy look (`PLAIN_INK`) too, and add the block to a bundled app or a test app so a test draws it.
- **Add a data source:** a name and a sample value in `apps.SOURCES` (the sample is what `trial` runs on), a reader in `tmk/sources.py` that returns None when it cannot read (never raises, never blocks a tick),
  and a test in `tests/test_sources.py`. A source is read only while an open app binds it. Text from it goes through `sources.text`. Never put a source's value in a prompt.
- **Change or add an example app:** a folder in `examples/apps/`; `tests/test_appspec.py` runs them all. `examples/apps/calc` must compile to exactly `packs/apps/calc.json`: change both.
- **Change or add a bundled app:** a JSON file in `packs/apps/`, no code. It must pass `validate_app` and `trial` (`tests/test_apps.py` runs every bundled file), fit the TUI at 80x24 and
  the web window at its suggested `window` size, and stay under the limits of the definition. Check it in both frontends and in a dark and a light look; a change to a shipped app is a new
  definition in `ui.tmk` only when the user asks (an installed copy is the user's).
- **Change what a brain may fetch from inside:** only in `tmk/netaccess.py` (state, host names, the layer) and the cockpit's typed lines (`_m_net*`, `_answer_net`: an app's hosts) and `Cockpit._free_hosts`; a host is normalised by `clean_host`, the policy by `Gate.host_problem`.
  A test per way in: a hostile page, an app, a button, `:approve`, the policy.
- **Add a kind of secret:** a row in `DETECTORS` (`tmk/security.py`), with a line it must hide and an ordinary line it must leave alone in
  `tests/test_security.py`. Build the fake secret at run time: the repo holds nothing that looks like a key.
- **Keep something across restarts:** a document in `DocStore` (`tmk/store.py`), never a new file format.

## Git
Branch off `main` and open a PR. Do not commit build output. Say in the PR what you ran and what you did not.
