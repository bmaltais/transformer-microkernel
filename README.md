# transformer-microkernel (`tmk-os`)

A freestanding C Unix microkernel compiled directly into the analytical weights of a transformer — **zero training, 100% bit-exact** against both the WASM reference interpreter and `wasmtime`. It ships with a sparse multi-core C++ inference engine, a live persistent interactive shell, a verified self-evolving kernel loop, cross-session disk persistence, and an SSH console bridge.

```
$ uv run python run.py "uname; mkdir /tmp/lab; echo hello from weights > /tmp/lab/hi; cat /tmp/lab/hi | wc"
$ uname
tmk-os 0.1 wasm32-transformer
$ mkdir /tmp/lab
$ echo hello from weights > /tmp/lab/hi
$ cat /tmp/lab/hi | wc
1 3 19
```

<picture>
  <source srcset="docs/screenshots/tmk-ssh-demo.avif" type="image/avif">
  <img src="docs/screenshots/tmk-ssh-demo.png" alt="tmk-os live SSH session">
</picture>
*Live `tmk-os` session over SSH: every output byte is argmax over analytical transformer logits, with ramfs state persisting directly inside the KV/hull cache.*

---

## How it works: an operating system made of weights

A normal operating system is machine code that a CPU runs. `tmk-os` is a **transformer whose weights are the operating system**. Nothing was trained: the
kernel is written in C, compiled, and the compiled program is written into the weights by calculation. Running the system means generating tokens, and
about every token is one step of the machine. The shell, the pipes, the file commands and a C compiler are all in there.

That changes what an operating system can be:

| | A usual OS | `tmk-os` |
|---|---|---|
| The program is | machine code in files | numbers in the weights of a transformer |
| Running it is | a CPU executing instructions | the model generating tokens, with the same result as the original program, bit for bit |
| A new command is | a package you install | neurons added to the running model, without a restart |
| A missing command is | an error | a request: a brain (an LLM) writes it, the system compiles, tests and keeps it |
| What it learns about you is | spread over settings files | layers you can list, read, change and forget |
| Away from the keyboard it | waits | can go over the day and learn from it (`:sleep`) |

Two words that are easy to mix up: the **weights** here are an exact, calculated program, not a language model. A **brain** is a language model outside
of them (Claude, a local server, Gemini) that is asked only when the weights cannot do something.

### From C to weights

```mermaid
flowchart LR
    C["Kernel in C<br/>shell, files, pipes,<br/>a C compiler"] --> W["WebAssembly<br/>reduced to 37 operations"]
    W --> B["Bake<br/>each instruction<br/>becomes neurons"]
    B --> M["Transformer weights<br/>8 layers, width 44"]
    M --> F["Circuit<br/>the same weights proven<br/>and turned into integer code"]
    F --> E["Engine<br/>about 50 million<br/>tokens a second on one core"]
```

The circuit is only a faster way to run the same weights: it gives the same tokens, and the engine uses it only when the weights match the ones it was made
from. See [Compilation & Inference Pipeline](#compilation--inference-pipeline).

### The big picture: host, weights, layers, brains

```mermaid
flowchart TB
    You(["You<br/>terminal, browser or SSH"])

    subgraph Host["Host: the glue"]
        Cockpit["Cockpit<br/>takes your line, draws the answer"]
        Gate["Gate<br/>secrets, trust, limits, :approve"]
        Engine["Engine<br/>runs the weights"]
        Disk["Files and layers on disk,<br/>with the version before"]
    end

    subgraph Weights["Weights: the operating system"]
        Kernel["Kernel<br/>shell, files, pipes, built-in commands"]
        Compiler["tc, tas, post<br/>C compiler, assembler, self-test"]
        Grown["Grown commands<br/>neurons added while it runs"]
    end

    subgraph Layers["Layers: what makes it yours"]
        Learned["reflex, memory, trace, evo"]
        Look["ui, style: apps and look"]
        Own["user-code, user-fs:<br/>your commands and files"]
        Rules["policy, net: what is allowed"]
    end

    Brains(["Brains<br/>Claude, a local model, Gemini"])

    You <--> Cockpit
    Cockpit <--> Engine
    Engine <--> Weights
    Cockpit <--> Gate
    Gate <--> Brains
    Cockpit <--> Layers
    Own -. "kept across restarts" .-> Grown
    Layers <--> Disk
```

- **Host** (Python and C++): the part that has to touch the real machine. It runs the weights, keeps the files, draws the screen, reaches brains and the
  network, and holds the limits.
- **Weights**: the operating system itself. The base is the same for everyone and is built from this repository. Commands you grow are spliced in next to it.
- **Layers**: one file for each thing the system learned or was told. Each says what it holds, what it offers and what changed last.
- **Brains**: outside help. A brain has no shell and no tools here: it answers with a short list of actions, and the host checks each one.

### What happens when you type a line

The weights get the first try, then what the system has learned. A brain comes last, and each time one answers, there is something to learn from it.

```mermaid
flowchart TD
    L(["You type a line"]) --> D{"A command, in any dialect?<br/>ls -al, Get-ChildItem,<br/>list the files"}
    D -- yes --> K["The weights run it<br/>milliseconds, no LLM"]
    D -- no --> R{"A reflex or a<br/>remembered fact?"}
    R -- yes --> K2["Answered here<br/>no LLM"]
    R -- no --> B["`pick` picks a brain"]
    B --> A["The brain answers<br/>with a list of actions"]
    A --> G{"The gate:<br/>is this allowed?"}
    G -- yes --> X["Run commands, grow a command,<br/>draw an app, keep a note"]
    G -- "shaped by web text" --> H["Shown and held<br/>until :approve"]
    H --> X
    X --> T["trace: what was asked<br/>and what worked"]
    K --> T
    K2 --> T
    A -. "the same answer three times" .-> R
```

### How it grows a command

This is the part a usual system has no equal for. The compiler runs **inside the weights**, and what it makes becomes **more weights**, in the live session.

```mermaid
sequenceDiagram
    actor You
    participant Host as Cockpit (host)
    participant Brain
    participant OS as The weights

    You->>Host: make a command called dice
    Host->>Brain: the task
    Brain-->>Host: a small C program
    Host->>OS: tc: compile this C
    OS-->>Host: assembly
    Host->>OS: tas: assemble it
    OS-->>Host: a frame of instructions
    Host->>Host: verify the frame, then try it in a copy
    Host->>OS: add the frame as new neurons
    Host->>OS: post: the self-test
    alt it passes
        OS-->>You: dice works, now and after a restart
    else it fails
        Host->>OS: take the neurons out again
        Host->>Brain: here is what went wrong
    end
```

A command made this way can write only in its own 128 KiB of memory, so a bug in it cannot damage the kernel. `:compile NAME FILE` does the same from
pseudocode, with no brain at all.

### The layers

The base is at the bottom. Everything above it is yours, lives in the state directory, and can be shown with `cat /sys/layers.json` (the `layers` app, F5) and `explain NAME`.

```mermaid
flowchart BT
    base["<b>base</b><br/>the kernel and its commands, as weights"]
    rules["<b>security, policy, net</b><br/>what is allowed"]
    code["<b>user-code</b><br/>the commands you grew, as weights"]
    learn["<b>reflex, memory, trace, evo</b><br/>what it learned"]
    look["<b>ui, style</b><br/>apps, keys, layout, look"]
    packs["<b>packs</b><br/>tools to share"]
    base --> rules --> code --> learn --> look
    packs -. ":pack add" .-> code
```

| Layer | What it holds | Commands |
|---|---|---|
| `base` | The kernel and built-in commands. Changes only with an update of this repository | |
| `security`, `policy`, `net` | The trust rules, the profile in use, the hosts you allowed | `:policy` `:net` `:budget` |
| `user-fs` | Your files | `ls` `cat` `rm` ... |
| `user-code` | The commands you grew | `:rm-cmd` `:mv-cmd` `:compile` |
| `reflex` | Lines it answers by itself since a brain gave the same answer three times | `:reflexes` |
| `memory` | Facts you told it | `:remember` `:recall` `:memory` `:forget` |
| `trace` | The lines you typed lately and what they ran: what `:sleep` learns from | `:sleep` |
| `evo` | Which better versions of a command were tried, and which won | `:evolve` `cat /sys/evolution.json` `:devolve` |
| `history` | Every change made to a command you grew, an app, a key, the layout, the look, an element or a skill: who made it, what and why | `:undo` `cat /sys/changes.json` |
| `ui`, `style` | Apps, function keys, layout, theme | `:app` `:undo-ui`; the files `/etc/keys/KEY`, `/etc/style/KEY` and `/etc/desk/{layout,autostart}` |
| `packs` | Tools from others, as source you can read | `:pack` |

### Apps

An app is a description, not a program: a view, a bit of state, and what each click does. So a brain can write one in a single answer, and the same app works
in the terminal and in the browser.

```mermaid
flowchart LR
    Spec["App description<br/>view, state, actions"] --> UI["ui layer"]
    UI --> Desk["Desktop<br/>windows, clock, clicks"]
    Desk --> Term["Terminal window"]
    Desk --> Web["Browser window"]
    Term -- click or key --> Act{"The action"}
    Web -- click or key --> Act
    Act -- calculate --> State["Its own state"]
    Act -- run --> Cmd["A command in the weights"]
    Act -- ask --> Br["A brain"]
    State --> Desk
    Cmd --> Desk
    Br --> Desk
```

A command you grew can be the engine of an app: the weights do the work, the app shows it. See [App windows](#app-windows---tui---ui).

### It improves while you are away: `:sleep` and `:evolve`

```mermaid
flowchart LR
    Day["Your day<br/>trace"] --> S[":sleep"]
    S --> F["Facts you mentioned<br/>memory"]
    S --> Rx["Answers that repeat<br/>reflex"]
    Day --> V[":evolve NAME"]
    V --> Race["Every brain writes<br/>a cheaper version"]
    Race --> Judge{"Same output on<br/>your own commands,<br/>5 % fewer tokens?"}
    Judge -- yes --> Swap["Swapped in, live<br/>user-code, evo"]
    Judge -- no --> Keep["The old one stays"]
    F --> Next["Tomorrow: less waiting,<br/>fewer brain calls"]
    Rx --> Next
    Swap --> Next
```

- **`:sleep`** goes over what you typed lately. It keeps a fact only when it can quote your own words, and turns an answer that keeps coming back into a reflex.
  `--sleep 10` does it by itself after 10 minutes away.
- **`:evolve NAME`** lets brains compete to make a command cheaper. No brain is the judge: each version has to print exactly what the old one prints.
  `:devolve` puts the old one back, as a change of its own that `:undo` takes back. It only touches what `:evolve` installed, never another change by a brain.
- **`:undo`** takes back the last change, whoever made it and whatever it changed: a command (a brain's edit, `:evolve`, `:compile`, a typed `tas`, `:rm-cmd`, `:mv-cmd`
  or a new command), an app, a key, the layout, the look, an element or a skill. `:undo 4` takes back change 4 and every change after it, in one command. `cat /sys/changes.json` lists the changes with who made them and why. A file you saved with `persist` stays.
- **`:budget N`** is how many calls a day the system may make by itself to a brain outside this machine. It is 0 until you set it.

### What holds it together

The system can rewrite parts of itself, so a few rules stay in the host, out of its reach:

1. Text from the web gives no orders: what it leads to waits for your answer in a security window (or `:approve`).
2. A brain sees your text as it is, like Claude Code's model; what looks like a secret is kept out of the traces, logs, pack exports and what apps read.
3. Calls it makes by itself to a remote brain have a daily budget, and that is 0 until you set it. What an app asks has an hourly limit of its own.
4. Nothing outside its own folder changes without you.
5. The original system always starts: when the newest state does not, tmk starts the last good one, then the original system. Most changes keep the version before, so they can be put back.

### Where this is going

The goal is a host that is only glue, with everything else in layers that the system can change itself. It is not there yet. Today the kernel, the compiler and the
grown commands run in the weights. Most other layers hold **data** that the host's Python acts on, so the *rules* of `:sleep`, say, are still host code.

```mermaid
flowchart LR
    subgraph Now["Today"]
        direction TB
        N1["Host: glue, and most of<br/>the decisions"]
        N2["Layers: mostly data"]
        N3["Weights: kernel, compiler,<br/>grown commands"]
        N1 ~~~ N2 ~~~ N3
    end
    subgraph Next["Next"]
        direction TB
        P1["Host: glue and the five rules"]
        P2["Layers: data and behaviour"]
        P3["Weights: kernel, compiler, grown commands,<br/>and the code of the layers"]
        P1 ~~~ P2 ~~~ P3
    end
    Now --> Next
```

The first step is `:sleep` as a layer whose decisions run in the weights ([#86](https://github.com/bmaltais/transformer-microkernel/issues/86)), with one history
and one undo for every change ([#85](https://github.com/bmaltais/transformer-microkernel/issues/85)). The whole plan is in
[#82](https://github.com/bmaltais/transformer-microkernel/issues/82).

---

## Feature Highlights

- **Zero-training analytical weights** — The kernel binary is baked straight into Layer 2 FFN weights via the First Futamura Projection (99.1% sparse, 100% bit-exact against the reference WASM interpreter and `wasmtime`). Prompts hold only your shell commands.
- **Weights compiled to a circuit** — the build proves the structure of the baked weights and compiles them to integer code: about **53M tok/s** on one CPU core, token for token what the dense weights produce. Typical shell commands take 0.5–2 ms. Weights that do not compile run on the sparse multi-core engine.
- **True `wait_input` persistent shell** — `--interactive` keeps one live kernel session running across commands, injecting each keystroke directly into the transformer's live KV/hull state with zero history replay.
- **Verified self-growing & self-optimizing kernel** — `--evolve` automatically synthesizes missing shell commands and optimizes hot builtins via background worker pools (`--evolve-workers`), gated by a bounded bit-exact verification suite and atomic hot-swap.
- **Multi-protocol proposers** — Plug in a CLI agent (`claude -p`), any OpenAI-compatible HTTP endpoint (local `llama-server`, vLLM, Ollama, or cloud APIs), or an async file-queue/webhook protocol for external coding agents.
- **Cross-session disk persistence** — `--session` snapshots your replay log, cwd, history, and usage ledger atomically so state survives restarts and kernel weight upgrades.
- **Live SSH console bridge** — `--ssh` exposes `tmk-os` over SSH with a full PTY line editor, non-PTY `exec` support, Ed25519 host keys, and required public-key auth off loopback.

---

## Prerequisites & Install

Requires Linux, `clang`, `lld`, `g++`, and [uv](https://docs.astral.sh/uv/) (CPU PyTorch and Python dependencies are installed automatically by `uv`).

```bash
sudo apt-get install -y clang lld g++
git clone https://github.com/bmaltais/transformer-microkernel.git
cd transformer-microkernel
uv sync
```

## Updating

```bash
git pull && uv sync && ./build.sh
```

## Compile & Bake

Run `./build.sh` to compile the C microkernel to `wasm32`, lower it into a program of 37 operations, bake the analytical weights, and build the native sparse C++ engine:

```bash
./build.sh
```

The first build takes about 50 s with the CUDA backend. After that only what changed is built again: about 9 s for an edit of the kernel, 2 s when nothing changed (`rm -rf build-out` starts over). It produces:

- `build-out/microkernel.bin` — baked sparse transformer weights (~220 MB, gitignored)
- `build-out/tmk_engine` — native `-O3 -march=native` multi-core C++ inference engine
- `build-out/bake_stats.json` — instruction count, sparsity, and weight footprint

Verify bit-exactness across the full test suite (reference interpreter, `wasmtime`, live shell, evolution, persistence, proposers, and SSH):

```bash
uv run pytest
```

---

## Running `tmk-os`

### Batch & Parallel Jobs (`&` + `wait`)

Run inline commands, the built-in demo, or a script file with bit-exact verification:

```bash
# Built-in 7-command demo with full token-trace + wasmtime verification
uv run python run.py --demo --verify

# Parallel job dispatch: each `cmd &` runs on its own worker thread sharing read-only weights
uv run python run.py --file examples/parallel.sh --parallel --jobs 8 --verify

# Multi-thread a single session across wide FFN layers, or stream output live
uv run python run.py --demo --threads 4 --stream
```

With `--parallel`, each `cmd &` line forks its own session on a worker thread (replaying parent foreground setup so it gets an isolated ramfs snapshot, like `fork()`), while foreground lines and commands after `wait` run in the parent session. Add `--json` to print structured run stats.

### Hardware & Offload

```bash
uv run python run.py --hardware                                     # what this machine has, and what will run where
uv run python run.py --file jobs.sh --parallel --offload my-gpu-box  # run the batch on another machine, over ssh
```

No flag is needed: large batches go to an NVIDIA GPU when there is one, everything else (and every live shell) runs on the CPU. `--cpu` never touches the GPU, `--cuda` puts every batch on it, `--no-fastpath` is the dense oracle. `--offload HOST` (or `auto`: your first Tailscale machine with a GPU) needs `ssh HOST` to work without a password and a C++ compiler there; if it fails, the batch runs here. The engine also builds on Windows (MSYS2 g++) and macOS, from a `build-out/` made on Linux: see [Where it runs](docs/ARCHITECTURE.md).

### Live Persistent Shell (`--interactive` / `-i`)

```bash
uv run python run.py --interactive
```

Boots one kernel session and keeps ramfs, `cwd`, processes, and KV/hull state alive across every command you enter — nothing is replayed, so each command pays only its own tokens. Works identically over a TTY or piped stdin, and exposes a Python API (`tmk.shell.LiveShell().run("ls")`).

Interactive meta commands: `:stats`, `:ledger`, `:optimize NAME`, `:wait` (block until background workers finish), and `:quit` (or `exit` / `logout`). Pass `--verbose` for per-command token and latency stats on stderr.

### The Cockpit (`--tui`, `--ui`)

```bash
uv run python run.py --tui          # in the terminal
uv run python run.py --ui           # in a browser on this machine: open the URL it prints
uv run python run.py --ui --window  # Chromium app window; falls back to a browser tab
uv run python run.py --tui --ui     # both, on one session
uv run python run.py --tui --sleep 10   # also learn from what you did after 10 minutes away (local brains; `:budget 10` lets it call remote ones too)
```

The URL that `--ui` prints (`http://127.0.0.1:PORT/desk/#token=...`; the old address `/` goes to it) is **the desktop**: unkernel's browser desktop (MIT) with tmk behind it, with a Terminal window and a window and an icon for each app. `--ui --window` opens Chromium, Chrome, Edge or Brave in app mode with a dedicated profile under the state directory; if none is available it opens the default browser tab instead. Closing the window or tab leaves tmk-os running; Ctrl+C in the terminal stops it. The desktop can be installed from the browser as a standalone app. A security question or a held list is written out in the Terminal and answered by typing, as in `run.py --tui`; a card a brain draws opens as a window; the look follows `/etc/style` and the Omarchy theme. It is built from a pinned commit of unkernel by `desktop/build.sh` (Node needed to build, not to run), with no Linux in it. Ctrl+A arms its shortcut help when no text field has the focus; in a field it selects all.

Type what you like: `ls -al`, `Get-ChildItem` and `list the files with details` give the same listing without any LLM. What
the kernel cannot do goes to a **brain**, which can run commands, grow a new command (Tiny C -> `tc` -> `tas` -> self-test ->
live splice), draw a table, chart, form or small app, or keep a note:

```
> please make a command called dice that prints the squares of 1 to 6, then run it
claude: Building dice, which prints the squares of 1 to 6, then running it.
built dice (dice)
1 4 9 16 25 36
> show me a bar chart of the sizes of the files here
```

- **Brains:** with no setup it uses the `claude` CLI if you have it. To add a local server (llama-server, ollama, vLLM) or Gemini,
  write `brains.toml` in the state directory; the top of [`tmk/brains.py`](tmk/brains.py) has an example. With several, the
  tool `pick` (grown inside tmk; without one, the first brain) chooses which one to ask, from the outcome log (`/var/brains/log`, the `brains` app, F4, or `cat /sys/scores.json`): what each brain did for each kind of task, checked by what the turn made.
  A `claude` brain with no `model` in its entry (and the one you get with no file at all) runs **sonnet**. To change that, write the model in the OS file `/etc/model`
  (one line: `sonnet`, `opus`, `haiku` or a full model id, and after a space an optional effort: `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`), for example
  `echo opus high > /etc/model`, or ask a brain to; a missing or empty file is sonnet with the CLI's own effort, and a line that is not a model name, or an effort that is not on
  that scale, is ignored with a note. It takes effect at your next question, also in a conversation that is open (the old `claude` process ends and the record is sent again).
  A `model = "..."` or `effort = "..."` in `brains.toml` wins over the file for that brain. The `brains` app shows the model and effort each brain uses.
  Claude and OpenAI entries can set `effort` to a word of that scale (Claude takes `low` to `max`, and `none` and `minimal` become `low`). Claude needs a CLI that supports
  `--effort`, while OpenAI-compatible servers that reject `reasoning_effort` are retried without it and noted once; `command` brains put flags in `command`.
  Each brain keeps one conversation until you type `:clear` (in memory only; the `brains` app shows its size; `--one-shot` asks a fresh brain per question instead).
  Web text read in an earlier turn does not stop a request you type: when the answer would wait only because of it and nothing but reads was done so far, that text and those conversations are dropped and the same line is asked again.
- **Writing more than one line** (both frontends): Enter sends, Shift+Enter, Alt+Enter or Ctrl+J starts a new line, and the prompt grows with the
  text, then scrolls. (A terminal without the kitty keyboard protocol cannot tell Shift+Enter or Alt+Enter from Enter: use Ctrl+J there.) A paste keeps every line and never sends by
  itself; one of more than 8 lines or 2000 characters shows as `[Pasted text #1 +40 lines]` and is sent in full (Backspace removes it whole). A text can be 200,000 characters long.
  Several lines go to the brain as one question, unless each of them is a whole command the kernel knows: then they run one by one and stop at the first that fails
  or is held, saying how many were not run. Start the text with `?` to send commands to the brain instead. A text of several lines teaches no reflex and leaves no trace record.
- **Files and images:** `@path` in the terminal; drop, paste or pick in the browser. In the terminal Ctrl+V attaches a picture from the clipboard, shown
  as `[Image #1]` (Wayland needs `wl-clipboard`, X11 `xclip`; macOS uses `pngpaste` or its own tools; not on Windows, and over SSH the clipboard of your machine is out of
  reach: copy the file and use `@path`). Pasted pictures are kept in `attachments/` of the state directory, the newest 50. An `@path` inside a paste or a recalled entry of several lines attaches nothing; in a one-line paste it attaches.
  Attachments are sent to the brain you configured, and a picture needs a brain with `vision = true`.
- **Pictures in the terminal:** image blocks and attached pictures are drawn in place in Ghostty and kitty (kitty graphics protocol) and in terminals with
  sixel (foot, WezTerm, xterm with sixel on). Elsewhere, and inside tmux, you see `[image: ...]` as before. `TMK_IMAGES=off`, `kitty` or `sixel` overrides what was detected.
- **Interactive UIs** work both ways: a click or a form runs a kernel command (no LLM) or asks a brain. `:pin NAME` keeps one,
  `:open NAME` brings it back.
- **Reflexes:** a line you type that a brain answers with the same commands three times becomes a reflex: from then on the cockpit
  runs those commands itself, with no brain call (`reflex: ...` shows it; `?line` asks a brain again; `no, ...` drops it).
  `:reflexes` lists them. Only your typed lines teach, never an attachment or a mini-app's button, and never a destructive command
  (`rm`, `>`, `>>`) or an answer to a brain's question ("yes", "the second one"). Changing a fact puts every reflex back on probation:
  one agreeing brain answer makes each live again.
- **Memory:** `remember that my editor is vim` (or `:remember ...`, which takes any text) keeps a fact across restarts; `what is my
  editor` answers it with no brain call, and the facts go to the brain in its prompt. `:memory` and `:recall WORDS` list them;
  `forget my editor` or `:forget ID` erases a fact (by its id, its subject or its whole text; words only list candidates) from its
  files, the rollback copies and the history, and the learned lines that share a word with it. What looks like a secret (a password,
  a key, a token) is kept too, as plain text in the private file, and you are told once; a brain sees it as it is, like anything you type. What looks like a secret is a filter, not a guarantee. A forget cannot reach text a brain already received, a pinned UI, a
  kernel file or note that holds the fact, or SSD blocks. The files (`reflex.tmk`, `memory.tmk`, mode 0600) are not encrypted.
- **Sleep:** `:sleep` (or `--sleep MINUTES`, once you have been away that long) looks at what you typed lately: a reflex one agreeing answer
  short gets its third answer asked for, and a fact you stated in passing ("my editor is vim") is kept, only when a brain quotes it word for word
  from one of your lines. Each line goes back to the brain that answered it (one brain per pass for facts), at most 7 calls a pass, and it stops the
  moment you type. `--sleep` asks only local brains until you allow remote ones: `:budget 10` lets the OS make 10 calls a day to remote brains by itself (`:budget off` ends it, `:budget` shows used and allowed;
  the unit is calls, not money; kept in `policy.tmk`, and `--policy NAME` puts it back to 0). A typed `:sleep` is yours and not counted. After a pass that called a brain, `--sleep` waits until you did something before it asks again; `:sleep` can always retry. It
  never replaces a fact, and on two facts about the same thing the newer line wins. `:forget TEXT` also removes every line of the record of
  your lines (`trace.tmk`) that mentions the text, fact or not, and says how many. Without `--sleep` nothing runs on its own.
- **Evolution:** `:evolve NAME` asks every brain for a cheaper version of a tool you grew; `:evolve NAME TASK -- COMMAND => OUTPUT -- COMMAND => OUTPUT` asks for a
  new one (two examples with different outputs at least: a brain sees the first, never the others). A tool is made cheaper only when what
  it prints on your commands and files has at least two different texts, so a program that prints one constant cannot win. Each answer is built and run in a throwaway copy of your state on your own commands (or your examples), and only a proven,
  cheaper winner is installed. `cat /sys/evolution.json` lists the rounds and `:devolve [NAME]` puts the old tool back, and leaves the changes made since; repeat it to go back one more version. No brain judges anything.
- **Pseudocode:** `:compile NAME FILE` turns indentation-based pseudocode in a kernel file into a tool, with no brain: the compiler is itself a
  tool built from `packs/pseudo/pseudo.c` the first time.
- **Packs:** share tools as one file. `python -m tmk.packs export packs/textkit textkit.tmk` makes one (it refuses to pack a secret);
  `:pack add textkit.tmk` installs it and shows every source, `:pack add textkit` then builds its tools (`nl`, `rev`), `:pack list` and `:pack remove textkit`
  do what they say. Packs are not signed: read the sources. What a pack's tool prints counts as text from the web.
- **Delete, rename and overwrite grown commands:** `:rm-cmd NAME` deletes one and frees its name at once, `:mv-cmd OLD NEW` renames one (into a name
  that `:rm-cmd` just freed too), and a brain does the same when you type it ("delete htop and rename htop2 to htop" is one answer: both happen, or neither).
  Asking a brain to change a command rebuilds it under the same name; on a line you typed a brain may change any grown command ("clean up the tools I don't need"), never from a button, and the answer says that `:undo` takes it back. The kernel's own commands can never be touched. Reflexes that ran a changed
  command are forgotten, and pinned UIs follow a rename. `:undo` takes any of these back.
- **Keys:** Up/Down history (from the first and last line of a longer text), Ctrl+R search, Tab completion. Ctrl+C cancels the running turn and rolls the kernel back.
- **Input bar** (`--tui`): while you type one line, a small Tiny C tool in the weights (`layers/input_bar/`) offers grey text after the cursor from your own earlier lines
  (Right or End takes it, Ctrl+Right one word; Enter never sends it), a one-line hint in the status row, and the order of Tab's options. It only chooses, and the host checks every
  offer: it offers a line you typed before (a plain English one after one send, from 4 characters), or a name of a command or file that tmk knows (a plain one) when the line it makes only reads. A line you typed comes back unless it deletes or overwrites (`rm`, `>`), changes the OS (`tas`, `persist`), decides something (`remember`, `forget`, a `:` command that changes something) or holds a secret. While a question waits for your word it offers nothing. With the bar off, late or broken the prompt is as it was.
  `:bar off` and `:bar on` keep your choice. What you type stays in the bar's own engine's memory; no file of it is written.
- **Function keys** (`--tui`, listed in the bottom bar, also clickable): F1 help, F2 the telemetry app, F3 canvas (the UIs drawn so far and your pins),
  F4 the brains app, F5 the layers app, F10 quit (F2, F4 and F5 are keys of `/etc/keys`, like any other, and open a window). The same key or Esc closes a panel. From 100 columns a panel opens beside the transcript,
  below that it takes its place. The browser desktop has no panels (a window of an app does the job).
- **HTML mini-apps** (`--tui`): press **Open** on a mini-app block to show it in a sandboxed browser frame; its callbacks return to the same cockpit.
  The temporary mini-app server stops when the TUI exits, and a headless terminal explains when no window can be opened.
- **Brain trace** (the `calls` app, `:app calls`): watch a brain work, also while it is working: the request it got (secrets behind placeholders), its thinking, the answer as it streams, then its
  say and actions, and the builds and checks of the turn. It shows the last 20 brain calls (a turn, a mini-app's question, `:sleep`, `:evolve`), read-only, in memory only
  (`:forget` and `:clear` empty it). It has no key until you give it one: `echo app:calls > /etc/keys/f7`.
- **Stats** are live (the `telemetry` app, F2): tokens per turn, tok/s, the share of turns the local weights did without a brain, latency per command, memory and
  direct memory access, active layers and tools.
- **Omarchy:** on an [Omarchy](https://omarchy.org) desktop both frontends take the colours of the active theme and follow `omarchy theme set`
  while they run. `--ui` also takes the monospace font and the size from your terminal's config. Elsewhere they keep their own look.
- `!text` forces the kernel, `?text` forces a brain, `:help` lists the rest.
- **State** (files, folder, grown commands, pins, notes, history) lives in `~/.local/share/tmk-os/default`, the same `--state-dir` as
  `--interactive`. One cockpit at a time.
- **What is in here?** The `layers` app (F5) lists the layers of your state with one line each, and a click shows what one is; `explain memory` (or any layer) says what it offers, how to
  use it and what changed last. No brain is asked. From the command line: `run.py --layers`, `run.py --explain memory`.
- **Secrets stay out of files.** A brain you configured sees what you type or attach as it is, as Claude Code does. Keys, passwords, card numbers, e-mail addresses and the like are
  replaced by a placeholder in the brain trace and in what an app reads (`tmk.stats`), and a line that holds one is not recorded in the trace and reflex files; a pack export refuses it. It is a filter, not a guarantee.
- **What runs without a question, and what asks.** A line you type runs: a command, an app opened by its name (`aitop`, `open life`, `the calc app`),
  or a request to a brain. Web text from an earlier turn is dropped and the request asked again, when only reads were done so far (else it asks). What asks is what web text read *in the same request*
  (or a tool, app or note that web text made) wants to change, build, save or fetch from a host you have not allowed. It opens
  a security window (orange title bar "Security: tmk-os asks", in the terminal and in the browser, drawn by the screen itself, never by an app or a
  brain) with one line of what it would do, one line of why, a Details part with the whole text, and two buttons, "Run it" and "Don't".
  The focus starts on the refusal, nothing answers in the first half second, Esc refuses. Without a window (a plain terminal, ssh) type `:approve`
  to run exactly what is shown, or the word of the question; any other line drops it, and `:no` drops it without asking a brain. Only what is *in* a file counts: its name, and `ls` or `ll`, do not. `:trust PATH` clears the label of a file
  you saved from the web (`rm` ends it too). A brain's `remember` of such an answer is refused: type `:remember TEXT` yourself.
- **Profiles:** `run.py --policy strict` limits where brains write, what they fetch and how often they are called; `offline` keeps everything on
  this machine; `dev` is the default. `:policy` shows the one in use. It applies from the next start.
- **Network.** Off until you turn it on: `--net`, `:net on`, `:net-allow HOST` or a typed `curl URL` (any host, `localhost` and your network too, 256 KB, 15 s; a `curl` that the policy refuses changes nothing). A brain fetches from the hosts you allow (`--net-allow HOST` at the start, or `:net-allow HOST [--save] [--lan]` while you work, `:net-deny HOST` takes one out, `--save` keeps
  it in `net.tmk`), and from any host on a request you made yourself (a line you typed, a click in one of your own windows) when no web text shaped it, `localhost` and your network included: nobody asks, and the host goes with the turn.
  After web text, or in a paste (several lines) or with an attachment that does not name the host, a new host is not refused: the whole answer waits in the orange window and `:approve` runs it, for that run only (your network after web text still needs `:net-allow HOST --lan`). `:net off` closes it for the session, even to a typed `curl`. The policy limits all of it. An app that asks a brain can fetch only from the hosts it names itself *and* you have allowed
  (`:app DIR` asks you about the ones it names). An app of your own, which no web text shaped, fetches the hosts it names with no question, for itself alone (your list and the network switch are not changed, and a host you refused stays refused); one that web text shaped never does.
  **Request lines.** What the OS cannot do itself it asks the host for by writing a line to the file `/sys/req`: `echo "@fetch https://api.example.org/a.json /home/a.json" > /sys/req` saves a page (web-labelled; `json` reads it),
  `echo "@open calc" > /sys/req` opens an app, `@run CMD` runs a line; at most 8 lines, `@fetch URL [FILE]`. Each is judged like a brain's action with the trust of the line that wrote it: a line that read a web file makes
  web requests, which are held for your `:approve` (a request is held alone: approving never runs the line again). The file reads as empty; the grammar is in `tmk/requests.py`.

Limits today: with a state dir your files live on the host, with no limit on their number, size (2 GiB) or the length of a name (255 bytes); the policy may
set `fs_bytes` and `fs_files`. Without a state dir (the batch runner) the ramfs holds 32 entries of 128 KiB with names of 15 bytes. A line you type is at most 511 bytes (a typed byte costs about 1000 tokens); a file the host writes (`put_files`, a brain's `persist`) goes straight into the files, up to 128 KiB. A grown command is a
**Tiny C** program of up to about 24 to 34 KB of code (128 KiB with its comments): any number of functions, `int` `char` `char *` `int *` `char **`, arrays, strings, `if` `while`
`for`, `argc`/`argv`, files (`open`, `read`, `getc`, and to change them `fopen`, `write`, `unlink`, `mkdir`, `rename`, `opendir`, `readdir`: `cp` and `mv` are grown with them) and standard input (`getchar`), and no bit operators, `struct`, `switch`, `printf` or
`malloc`. The kernel it grows into is protected: a compiled tool can only store into its own 128 KiB of RAM, so a wild pointer changes
nothing else. The subset is in the comment at the top of `kernel/builtins/tc.c`. What
you type or attach goes to the brain you configured as it is, like Claude Code does; pictures too.

### App windows (`--tui`, `--ui`)

The cockpit can show small **apps** as windows next to the prompt, in the terminal and in the browser alike. An app is data, never code: a
view, a little state and what each click or key does. Four ship with tmk-os and are installed the first time you open them: a calculator
(`calc`), a system monitor (`sysmon`: CPU, memory, disk, network, GPU and processes), `telemetry` (tokens, speed, brain calls) and `security` (the security level, and a button for each). With no
`ui.tmk` yet, the cockpit looks as it always did, plus one way in: F6 in the terminal, the launcher in the browser.

- **Open and close:** F6 (or the launcher) lists them, `:app calc` opens one, `:close calc` (or `:close all`) closes. F6 opens the Apps list in the terminal
  (Enter opens). In the browser the launcher tile of the dock opens the launcher: type to search, Enter opens,
  Esc closes. An app is removed from its window's menu (its Undo takes the last change back); the look is the files of `/etc/style`.
- **Function keys:** a file for each key, in `/etc/keys` (`ls /etc/keys` lists them, `cat /etc/keys/f7` says what F7 does, `rm /etc/keys/f7` puts the default back). `echo app:sysmon > /etc/keys/f7` makes F7 open that app, focus it when it is open and close it when it has the focus. F2 to F9 can be
  set, and so can `META`, the Windows key pressed and let go alone (in the browser page, where it opens the Apps view unless `echo none > /etc/keys/meta`; a press held longer than 0.4 s is not a tap and does nothing; some window managers grab it before the browser sees it, Hyprland with a lone-Super bind among them, and one that takes a Super chord (SUPER + a drag, a SUPER + key bind that leaves the focus where it is) can give the page a Meta press and release with nothing between: free the key with `echo none > /etc/keys/meta`, or open the Apps view with another key, `echo apps > /etc/keys/f7`) (`pin:NAME`, a panel such as `stats` or `trace`, `none` or `default` too). F1 (help) and F10 (quit) stay. The terminal bar shows them. In the browser only
  F2, F4, F7, F8 and F9 are taken (and not from the browser: F7 does not start caret browsing); F1, F3, F5, F6 and F10 to F12 stay the browser's, and a key that maps to a panel does nothing there. F7 pressed in
  the prompt opens the app or moves the focus into it, and closes it only when pressed inside it.
- **Tables:** a row of an app's table can be a list of cells or `{"id": ..., "cells": [...]}`: the id is never drawn, and a callback gets it as `id` (so it never parses text). `selected` (an
  id, or an index when the rows are plain lists) highlights a row in both frontends. `on_select` runs on one click (and Space), `on_open` on a double-click (and Enter); `on_row` runs on a
  double-click, or on one click with `"activate": "click"`. See [`examples/apps/books`](examples/apps/books).
- **Trees:** a `{"type": "tree", "items": [...]}` block shows nested items, each `{"id", "label", "icon"?, "depth"?, "expanded"?}`: `expanded` true or false makes an item a parent (null or absent: a leaf), and the app keeps what is open (the window leaves out
  what lies under a shut parent): a list of open ids, changed by `"=toggle(open, id)"` in the `on_toggle` handler and read by `"=contains(open, it.id)"` (`find(rows, "id", sel)` takes a row out of a list by its id). A toggle sent from an older frame, where the item was in another state, is ignored; a tree's `each` gives up to 1,000 items (other lists 200) and a number id stays within 2^53. `selected` is an id; `on_click` runs on a click or Enter and `on_toggle` on a click on the arrow, Right or Left; both get `id`, never a place in the list. The keys are those of the WAI-ARIA tree pattern (Up, Down, Home, End
  move (Home and End go to the first and last row of a table too); Right opens or goes in, Left shuts or goes out), with one tab stop. In a wide window a table or a tree in side-by-side columns scrolls by itself in the browser, as tall as the window's body, with a sticky header for a table; stacked columns (a narrow window)
  and a window without columns scroll as one, trees included: the table or tree is as tall as its rows and the window scrolls. In the terminal a table or a tree shows 16 rows and scrolls itself. See [`examples/apps/shelves`](examples/apps/shelves), which has a tree, a table, a preview column and a toolbar.
- **Columns and flat buttons:** a `{"type": "pane", "span": 3}` block in the `view` opens a column: the blocks after it, up to the next `pane`, stack in it, and columns stand side by side while their spans fit in 12
  (the next one starts a new row past that; blocks before the first `pane` are one full-width area; every column stacks in a narrow window). `"show": "=expr"` on a `pane` hides it and its blocks,
  which are not evaluated; a `span` (of a block or a pane) may be an expression that gives a whole number from 1 to 12 (`//`, not `/`, which gives a fraction). A `buttons` block takes `"variant": "flat"` (no box until hover or focus: a toolbar) and
  `"align": "left"` (each button as wide as its label, packed from the left, wrapping). What stays on screen when a span changes or a column opens or closes keeps its focus, caret, typed text and scroll.
- **Keys in the terminal:** click or Ctrl+N to focus a window, drag its title to move it, its bottom-right corner to resize it. While a window has
  the focus: Ctrl+Left and Ctrl+Right snap it to a half, Ctrl+Up maximizes, Ctrl+Down restores and then minimizes, Ctrl+T tiles every window,
  Ctrl+W closes it, Esc goes back to the prompt. The keys an app declares (the calculator takes digits, Enter and Backspace) go to it.
- **Keys in the browser:** drag the title bar, resize from any edge, drag to an edge or a corner to snap, double-click to maximize.
  Ctrl+Alt with Left, Right (halves), Up (maximize), Down (restore, then minimize), 1 to 4 (quarters), T (tile), N (next), W (close), Space (launcher).
  Esc goes from a window back to the prompt (on a narrow page, where a window fills the page, it steps aside). A button you click does not keep the focus,
  the window does, so the keys an app declares (the calculator's Enter) still reach it. New windows open over the canvas half, in free room beside the open ones.
  A window keeps the size you gave it when the page goes narrow and wide again.
- **Ask a brain:** `make me an app called disk that shows how full / is, with a refresh button` is a typed request like any other. A brain may
  make, replace or remove an app, open one, change the keys, the layout and the look, and click, type and test in an open window of an app (`use`; it opens a closed one), only on a line you typed (never from a button or an app),
  and what it wants to change shows first when web text shaped it (`:approve`). `rm -r /sys/ui/NAME` removes one with its keys (its saved state stays: `:undo` brings the app back whole, and a new app of that name starts empty).
- **Write one yourself:** an app can be a folder of small commented files that stays its source: `:app examples/apps/counter` checks it, runs its tests and
  installs it, and after an edit the same line updates the open window. Its `tests.spec` clicks buttons, sends forms and clicks, opens and toggles table rows and tree items by their hidden ids. The guide is [examples/apps](examples/apps/README.md).
- **Apps and the brain:** the brain is a service apps are clients of. An app may ask it from any handler, when it opens and on a timer, and many requests run at once beside what you
  type (`examples/apps/weather` updates itself every 15 minutes). A window with requests out is marked in its title bar. `cat /sys/requests.json` lists them (the last 50, with the app, who asked, the
  brain, the hosts fetched and how it ended) and `:requests stop [APP]` takes them back; the app is told. An app that asks by itself has an hour's budget of 30 requests (120 for all apps).
- **Restyle:** the look is a file for each setting in `/etc/style` (`ls /etc/style` lists them, `cat /etc/style/theme` shows one). `echo nord > /etc/style/theme`, `echo roomy > /etc/style/density`, `echo 4 > /etc/style/radius`,
  `echo 0.9 > /etc/style/opacity` and so on; `rm` of a file, or `default` in it, takes the setting out again, and `/etc/style/accent` is the hue (0 to 360) of every app face. A wrong value fails the line and changes nothing. `:undo` takes the change back. A few themes ship (mocha, latte, nord, gruvbox-dark, solarized-light, paper). `auto` follows the Omarchy theme
  when there is one. In the browser, `echo desktop > /etc/desk/layout` turns the page into a desktop (the console and the canvas become windows over a wallpaper,
  with a dock); `echo split > /etc/desk/layout` (or `rm` of it) goes back to the prompt on the left and the canvas on the right. In the split page of the browser `layout.side` (20 to 60, in
  `ui.tmk`; not set, the page is half and half) is the share of the canvas column, and the apps listed in `layout.panes` sit in that column above
  the cards instead of floating over the page. In the desktop layout neither applies: every window floats. `/etc/desk/autostart` names the apps that open at start (`echo "clock pin:notes" > /etc/desk/autostart`; `rm` for none).
- **Undo:** `:undo` takes back the last change, of these or of a command; `:undo-ui` takes back the last change of the apps, the keys, the layout or the look,
  as far back as `/sys/changes.json` goes (200 changes).
- **Kept in** `ui.tmk` (apps, keys, layout, apps that open at start) and `style.tmk` (the look) in the state directory, mode 0600, each change recorded in `history.tmk`,
  so a file that breaks is put aside and the last good one comes back. Edit one by hand and the open windows follow within a second.
  The `layers` app lists both; `explain ui` and `explain style` say what each offers and what changed last. Window positions are not kept in them: the browser
  keeps them for the tab, the terminal until it ends.
- **Data:** an app may show what this machine reads (`host.*`: CPU, memory, disk, network, processes, GPU) and tmk's own figures. Those readings are in no
  prompt of their own accord, so an app that shows them cannot ask a brain or run a command you can see. A brain sees them only when it reads that window (process names
  and the like included) on a line you typed. An app a brain made from web text runs as web text: what it asks to do waits for `:approve`.

### Self-Growing & Self-Optimizing Kernel (`--evolve`)

```bash
# Live shell with background evolution workers (mock proposer by default, offline/deterministic)
uv run python run.py -i --evolve --evolve-workers 2
```

- **Grow:** Running an unknown command triggers the kernel's `NAK` (`0x15`) missing-command marker. A proposer writes `kernel/builtins/<name>.c`, which is compiled and re-baked in an isolated staging directory (reusing the cached template MILP schedule in ~2.4 s).
- **Optimize:** Hot builtins (tracked in the usage ledger; default `--hot-threshold 3`) are rewritten to reduce generated tokens by at least `--min-gain` (default `0.05`, i.e., 5%).
- **Bit-exact gate & hot-swap:** Every candidate must pass a bounded verification gate (`--max-gen` 3M tokens, wall timeout, full regression corpus including live `wait_input`, reference + `wasmtime` parity, ramfs probes, and boundary pipe/empty inputs) before atomic promotion (`os.replace`) and live hot-swap.
- **Background workers:** `--evolve-workers N` prioritizes missing commands first, then highest `times_used * avg_tokens`, with per-command `--cooldown` (default `60s`). Stale candidates built on an older generation are discarded and retried. All attempts are recorded to `--evolve-log` (default `build-out/evolution.jsonl`).

### Cross-Session Persistence (`--session`)

```bash
# Persist ramfs, cwd, history, and usage ledger (default directory: .tmk_session)
uv run python run.py -i --session
uv run python run.py -i --session /path/to/session_dir --evolve --evolve-workers 2
```

`session.json` is written atomically after every state-changing command and on exit. Because it stores the portable replay log and ledger rather than weight-specific KV/hull memory, your session survives both process restarts and kernel weight upgrades.

### Multi-Protocol Proposers (`--proposer`)

Built-in proposers include `mock` (offline deterministic), `broken` (demonstrates gate rejection), `loop` (demonstrates timeout bounds), plus three live protocols:

```bash
# 1. CLI proposer (pipes prompt to --proposer-cmd, $TMK_PROPOSER_CMD, or `claude -p`)
uv run python run.py -i --evolve --proposer cmd --proposer-cmd "claude -p" --evolve-workers 2

# 2. OpenAI-compatible HTTP (local llama-server / vLLM / Ollama — no API key needed)
uv run python run.py -i --evolve --proposer openai \
  --proposer-url http://127.0.0.1:8080 --proposer-model qwen2.5-coder

#    Ollama (/v1 endpoint)
uv run python run.py -i --evolve --proposer openai \
  --proposer-url http://127.0.0.1:11434/v1 --proposer-model qwen2.5-coder

#    Cloud OpenAI-compatible API (pass the env var NAME; key is never logged)
export XAI_API_KEY=...
uv run python run.py -i --evolve --proposer openai \
  --proposer-url https://api.x.ai/v1 --proposer-model grok-code-fast-1 \
  --proposer-api-key-env XAI_API_KEY --proposer-timeout 180

# 3. Async file-queue + optional webhook (for coding agents or human-in-the-loop)
uv run python run.py -i --evolve --evolve-workers 1 --proposer queue \
  --proposer-dir .tmk_proposer --proposer-timeout 900 \
  --proposer-webhook https://example.com/hook
```

Env vars `$TMK_PROPOSER_URL`, `$TMK_PROPOSER_MODEL`, and `$TMK_PROPOSER_DIR` can stand in for their CLI flags. For `queue` mode, requests are written atomically to `<dir>/inbox/<id>.request.json`; agents reply via `<dir>/outbox/<id>.response.json` (with `source`/`content`, optional extra `cases`, or `error`) or a plain `<dir>/outbox/<id>.c`.

---

## Connecting over SSH

Expose `tmk-os` as an SSH server backed by the live persistent engine:

```bash
# Local loopback (127.0.0.1:2222; dev mode without auth prints a startup warning)
uv run python run.py --ssh
ssh -p 2222 127.0.0.1

# Tailscale / LAN with persistent session & background evolution (public-key auth required off loopback)
uv run python run.py --ssh \
  --ssh-host "$(tailscale ip -4)" \
  --ssh-authorized-keys ~/.ssh/authorized_keys \
  --session --evolve --evolve-workers 2
ssh -p 2222 <your-host>.ts.net

# Non-PTY exec mode (returns exit code 127 if a command is not found)
ssh -p 2222 127.0.0.1 'mkdir /tmp/x; echo hi > /tmp/x/f; cat /tmp/x/f'
```

- **Auth & keys:** Password authentication is disabled. Binding off loopback (`0.0.0.0`, Tailscale `100.x`, LAN) requires `--ssh-authorized-keys FILE` (unless overridden with `--ssh-allow-no-auth`, unsafe). An Ed25519 host key is generated automatically at `.tmk_ssh/host_key` (`0600`, configurable via `--ssh-host-key`). Use `--ssh-port 0` to pick an ephemeral port. `--ssh-max-sessions N` (default 16) caps concurrent sessions; extra ones are refused cleanly.
- **PTY controls:** Backspace/DEL erases, `Ctrl-C` drops the line, `Ctrl-U` clears it, `Ctrl-L` redraws, and `Ctrl-D` (on an empty line), `exit`, or `logout` disconnects. Output uses CRLF and all input passes through `sanitize()`.
- **Session model:** In plain `--ssh` mode, each connection gets its own isolated live engine. With `--session` or `--evolve`, connections attach to one shared persistent console with serialized command execution, atomic session saves, and graceful `SIGINT`/`SIGTERM` shutdown.

---

## Architecture in Detail

The idea is in [How it works](#how-it-works-an-operating-system-made-of-weights) above; the full reference is [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### The Kernel (`kernel/microkernel.c`)

Freestanding C (no libc), compiling to about 26k lowered WASM instructions:

- **ramfs:** (the batch engine and a session without a state dir; with one the files are on the host, see docs/ARCHITECTURE.md, Files) inode table (32 inodes, up to 128 KiB/file) with directories, files, and `/`, `.`, `..`, and cwd-relative path resolution
- **syscalls:** `read`, `write`, `open`, `close`, `mkdir`, `unlink`, `stat`, `readdir`, `pipe`, `chdir`, `getpid`, `uname`
- **processes & pipes:** process table, per-process fd tables, pipeline stages spawned as separate PIDs (`ps`), 128 KiB buffered pipes (as many stages as a 511-byte line holds, none empty)
- **shell builtins:** `help`, `uname`, `ls`, `mkdir`, `cd`, `pwd`, `echo`, `cat`, `wc`, `rm` (`rm -r` removes a folder and all it holds), `grep` (`-i`, `-v`, `-c`), `head` (`-n N`, `-c N`), `tail` (`-n N`, `-c N`; the last 64 to 128 KiB of its input), `wc` (`-l`, `-w`, `-c` for one count), `json` (`json FILE PATH...` prints the values of a JSON file or of its input: `json /home/wx.json current.temperature_2m daily.temperature_2m_max.6`), `tr`, `touch`, `stat`, `ps`, `wait`, plus `;`/newline separators, `&&`/`||` on the exit status of the command before, `|` pipelines, `>`/`>>`/`<` redirection, `"quoted args"`, `#` comments, and `cmd &` jobs. Builtins live in `kernel/builtins/<name>.c` (registered via `builtins.txt`).

### Compilation & Inference Pipeline

1. **C → Lowered WASM (`tmk/kernel.py`):** `clang --target=wasm32 -nostdlib -Oz -fno-jump-tables` compiles the kernel; `transformer-vm` lowers complex operations into a 37-opcode instruction stream (`local.addi` and `tool.store8`/`tool.store` are the machine's own: the kernel build fuses `local += constant` into the first, and `tc` uses all three).
2. **Template-MILP Futamura Bake (`tmk/bake.py`):** Upstream solves a MILP over every graph node, which doesn't scale to thousands of instructions. `tmk` solves the MILP once on an 8-instruction template (cached by content hash in `build-out/milp_template-<hash>.pkl`) and expands the schedule in $O(N)$, placing all $2(N-1)$ per-instruction step neurons into the Layer 2 FFN "ROM" (~8.8 s clean, ~2.4 s cached).
3. **Circuit Compiler & Inference (`tmk/fuse.py`, `engine/fused.h`, `engine/tmk_engine.cpp`):** Everything in the weights except the program ROM is executed symbolically at build time; exact-key attention becomes direct table lookups and FFN knots become integer steps, specialised per opcode. The engine runs that code only when the loaded weights match its hash. Otherwise (and with `--no-fused`) it runs $O(\log n)$ convex-hull hard attention over sparse matrices; `--no-fastpath` is the dense oracle.
4. **Live `wait_input` Protocol (`tmk/shell.py`, `engine/tmk_engine.cpp`):** When waiting for input, `getc_in()` emits `0x05` at a known PC and executes `*INBOX = *INPORT` (`i32.store8`). The engine intercepts only that PC-scoped wait signal and replaces the store's value token with the next host byte — writing input straight into kernel memory inside the live KV/hull state. Control bytes are filtered on both host and kernel sides.
5. **Upstream float64 precision fix:** In the specialized model, large branch offsets (e.g. `0xFFFFFFA6`) caused $\sim 10^{13}$ terms in `diff * ReLU(cursor - i)` immediate lookups, corrupting local indices in float64 (first diverging at token 10,887). Because only `local`/`load`/`store`/`input_base` read immediates, `tmk` repeats the previous immediate for other opcodes, restoring 100% bit-exactness (see `NOTICE`).

### Repository Layout

```text
kernel/microkernel.c     Freestanding C microkernel (ramfs, syscalls, procs, pipes, shell)
kernel/builtins/         Modular shell builtins (*.c + builtins.txt manifest)
tmk/kernel.py            Kernel compiler, reference trace, wasmtime runner, prompt encoder
tmk/bake.py              O(N) template-MILP Futamura weight baker
tmk/fuse.py              Circuit compiler: baked weights -> build-out/tmk_circuit.h
tmk/dma.py               Direct ramfs dump (the boot files) through engine peek
tmk/runner.py            Engine driver, '&' parallel job planner, bit-exact verification
tmk/hardware.py          Hardware probe and the --cpu / --cuda / --no-fastpath choice
tmk/scheduler.py         Batch lanes: CPU, GPU and remote at the same time
tmk/offload.py           Batches on a Tailscale machine over ssh (opt-in)
tmk/shell.py             LiveShell wait_input protocol and input sanitization
tmk/console.py           Unified Console wrapper (LiveShell / EvolvingShell / --session)
tmk/evolve.py            Evolution loop, bit-exact gate, ledger, workers, proposers
tmk/ssh_server.py        SSH console bridge (asyncssh)
tmk/cockpit.py           The cockpit core behind --tui (tmk/tui.py) and --ui (tmk/webui.py, tmk/web/); see docs/ARCHITECTURE.md
tmk/metrics.py, theme.py Figures of the terminal's stats panel; colours and font of an Omarchy desktop
tmk/security.py, policy.py, gate.py   Secrets, trust and the profiles that limit a brain
tmk/manifest.py, introspect.py       What each layer says about itself; /sys/layers.json and explain
tmk/packs.py             Export, import, list and remove packs (python -m tmk.packs)
apps.py, applane.py     The app definitions and their state; the engine that runs them is the kernel's `app` builtin in the lane (apps are data, never code, M6)
tmk/appspec.py           An app written as a folder of commented spec files, compiled into that definition (python -m tmk.appspec)
tmk/uilayer.py, style.py ui.tmk and style.tmk: the apps, keys and layout; the look (M6)
tmk/uifiles.py           /sys/ui/NAME/layout, screen and definition: how an app's window was drawn and the app as stored, /sys/ui/desktop: which window covers which, what is minimized, focused, in the Dock or wrong in the page, and /sys/cmd/NAME: the source of a grown command, as read-only files a brain reads (#80)
tmk/sources.py, desktop.py   What an app may read (host.*, tmk.*); the windows shared by both frontends (M6)
tmk/tui_windows.py, tui_blocks.py   Terminal windows and the blocks as widgets (M6)
tmk/assoc.py, reflex.py, memory.py   reflex.tmk and memory.tmk: the associative layer and the two layers on it (M4)
tmk/trace.py, sleep.py, evo.py, shadow.py   trace.tmk, the idle passes, the arena and evo.tmk, copies of the state to try things in (M5)
engine/tmk_engine.cpp    C++ inference engine (--threads / --jobs)
engine/fused.h           Runtime of the compiled circuit
engine/platform.h        Every OS call of the engine (Linux, macOS, Windows)
engine/tmk_cuda.cu       The same circuit on the GPU, one thread per batch session (optional)
run.py                   CLI entry point
bench/phase_bench.py     Longitudinal phase benchmark -> bench/results.jsonl
bench/engine_bench.py    Engine benchmark (boot, mounts, tok/s, watchdog) -> bench/results.jsonl
scripts/bench.py         Batch & scaling benchmarks -> bench_results.json
tests/                   pytest suite (bit-exact, interactive, evolve, session, ssh, proposers)
vendor/transformer-vm/   Percepta transformer-vm (Apache-2.0) + documented float64 fix
```

---

## Measured Benchmarks

Measured on an 8-vCPU Linux box (no GPU). Run `uv run python bench/phase_bench.py --phase <tag>` to append a longitudinal record to [`bench/results.jsonl`](bench/results.jsonl), or `uv run python scripts/bench.py` for batch/scaling sweeps.

### Circuit engine (Issue #8, `bench/engine_bench.py`)

Ryzen 5 5600X (one core unless noted) and an RTX 3090. "Before" is `main` at `3daf0a6`; every run is token-exact against `--no-fastpath`.

| | Before | Now |
|---|---:|---:|
| Live session, engine only | 0.14M tok/s | 48–53M tok/s |
| One batch session, wall time with its trace file | 0.14M tok/s | 24M tok/s |
| 512 batch sessions, 12 CPU workers | – | 148M tok/s |
| 512 batch sessions, GPU (`--device cuda`) | – | 231M tok/s |
| 4,096 batch sessions, GPU, traces discarded | – | 910M tok/s |
| Cold boot without a checkpoint | 0.27 s | 0.04 s |
| Mount 1 KB / 16 KB of files | 15 s / refused (360 s uncapped) | 1 ms / 1 ms |
| Start with 16 KB of files, Python included | – | 0.09 s |
| Watchdog armed, 280k tokens | 2.06 s (no overhead) | 6.9 ms (+1 ms) |

The GPU runs batches only: one session there does 0.8M tok/s, so a live shell always uses the CPU. `--device auto` (the default)
picks the GPU from `40 + 20 × jobs` sessions.

### Phase 2 Live & Evolution Baseline, before the circuit engine (`bench/results.jsonl`)

| Metric | Measured Value |
|---|---|
| Baked instructions / Layer 2 `d_ffn` | 5,756 / 11,516 |
| Nonzero weights / sparsity | 100,260 / **99.103%** |
| Weights file size | 89.4 MB (`89,424,307` bytes) |
| Clean bake (incl. 7.99 s template MILP) | 8.79 s (re-bake with cache: ~2.36 s) |
| Live shell boot | 2.04 s (30,187 tokens) |
| Interactive commands (1 core) | `uname`: 1.11 s (**17,267 tok/s**) · `ls`: 0.97 s (**17,151 tok/s**) · `cat f \| wc`: 3.20 s (**17,043 tok/s**) · `mkdir /tmp/b`: 2.07 s (**15,141 tok/s**) |
| Grow `rev` / `uniq` (compile + bake + full gate + hot-swap) | 142.1 s / 118.9 s end-to-end |
| Optimize `rev` (token reduction) | **42,697 → 28,774** command tokens (**−32.6%**); benchmark 2,850,450 → 2,318,422 (**−18.7%**) |
| Session save / restore (5 state-changing lines) | 0.48 s save / 9.59 s engine (11.89 s wall) restore |

### Multi-Core Scaling (Phase 1 Baseline, 8 vCPU, No GPU)

Single-core sparse inference runs the 7-command demo (`run.py --demo --verify`, 143 prompt tokens, 296,716 generated tokens, 62,197 WASM instructions) at **16,009 tok/s** vs. ~226 tok/s on upstream's dense engine (**~70× faster**).

| Mode | Workers / Threads | Wall Time | Throughput | Speedup | Bit-Exact |
|---|---:|---:|---:|---:|:---:|
| Single session (`--threads`, demo, 296,716 tok) | 1 | 17.97 s | 16,507 tok/s | 1.00× | ✅ |
| Single session (`--threads`) | 2 | 11.93 s | 24,863 tok/s | 1.51× | ✅ |
| Single session (`--threads`) | 4 | 9.29 s | 31,946 tok/s | 1.94× | ✅ |
| Single session (`--threads`) | 8 | 8.90 s | 33,354 tok/s | 2.02× | ✅ |
| Multi-session (`--jobs`, `examples/parallel.sh`, 9 sessions) | 1 | 155.59 s | 17,359 tok/s | 1.00× | ✅ |
| Multi-session (`--jobs`) | 2 | 80.94 s | 33,368 tok/s | 1.92× | ✅ |
| Multi-session (`--jobs`) | 4 | 50.15 s | 53,849 tok/s | 3.10× | ✅ |
| Multi-session (`--jobs`) | 8 | 34.12 s | **79,158 tok/s** | 4.56× | ✅ |

*Running `examples/parallel.sh` as one sequential session takes 52.24 s (886,894 tokens); 8-worker `--parallel` finishes in 34.12 s (**1.53× faster wall-clock**).*

---

## Roadmap

See [ROADMAP.md](ROADMAP.md) and the Phase 3 design spec in [docs/phase3-spec.md](docs/phase3-spec.md) for details:

| Step | Issue | Status |
|---|---|---|
| Batch kernel baked into weights | Initial commit `a1c88b8` | Done |
| Live persistent shell, self-evolving loop, persistence | [#1](https://github.com/bmaltais/transformer-microkernel/issues/1) | Done |
| SSH console bridge | [#4](https://github.com/bmaltais/transformer-microkernel/issues/4) | Done |
| Splicing neurons, the `tas` assembler and the filesystem in the weights | [#2](https://github.com/bmaltais/transformer-microkernel/issues/2) · [spec](docs/phase3-spec.md) | Done |
| Self-validating autonomy and proposers | [#5](https://github.com/bmaltais/transformer-microkernel/issues/5) | Done |
| Tiny C compiler in the weights (`tc`) | [#6](https://github.com/bmaltais/transformer-microkernel/issues/6) | Done |
| Layers on disk, cockpit and brains, reflexes and memory, sleep and evolution | [#7](https://github.com/bmaltais/transformer-microkernel/issues/7) [#10](https://github.com/bmaltais/transformer-microkernel/issues/10) [#11](https://github.com/bmaltais/transformer-microkernel/issues/11) [#12](https://github.com/bmaltais/transformer-microkernel/issues/12) | Done |
| The OS may change itself: layers whose behaviour runs in the weights | [#82](https://github.com/bmaltais/transformer-microkernel/issues/82) | In progress |

All steps in order: [#13](https://github.com/bmaltais/transformer-microkernel/issues/13).

---

## Credits & License

- Built on Percepta's [transformer-vm](https://github.com/Percepta-Core/transformer-vm) (Apache-2.0, vendored in `vendor/transformer-vm`).
- Inspired by Rick Blalock's [weightbox](https://www.rickblalock.dev/scratch-notes/a-computer-inside-transformer-weights/).
- Licensed under the **Apache-2.0 License** — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
