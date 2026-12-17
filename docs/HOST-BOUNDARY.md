# The host boundary

tmk-os is the kernel, its layers and its files. The Python host around it is a small, fixed list of
services. Behaviour goes into the OS. The host does not grow to hold it.

`host-budget.toml` records the line count of `tmk/**/*.py`, the service of each file, and every raise.
`tests/test_host_budget.py` runs in the fast suite and fails when the host grows past it.

## Where the host is going

The host outside tmk is kept to an absolute minimum, as light and fast as possible (the owner, 2026-12-16). The aim is that it can later be rewritten in a more fitting language, as a single binary, the way unkernel.dev runs a whole system from one page or one program, but with a transformer-based OS where Linux would be. So each host change also asks:
- **Can it move into the OS instead?** If yes, it moves (see AGENTS.md, "Develop tmk from inside tmk").
- **Is it small, and is its seam language-neutral?** That means files, JSON over HTTP, the event stream and the kernel's own formats, never Python objects or Python-only tricks that a rewrite would have to imitate.
- **Does it add a dependency?** A new library in the host is a cost for the single binary. Say why the OS cannot do without it.
- **Is it fast?** Start time, memory and the felt 100 ms (below) are measured, not assumed.

## The services

Like a syscall table: a short list that changes rarely, each row with a reason to sit outside the OS.

| Service | Covers | Why it is host |
|---|---|---|
| `draw` | Painting frames and pages: the terminal UI, the web page, theme colours | Per-frame work, far under the felt limit |
| `input` | Keys, clicks, the prompt, the clipboard, console and SSH sessions | Per-key work; the OS cannot read a device |
| `gate` | The gate, the vault, policy and origin checks | Must sit outside the code it guards; undo cannot recall data that has left |
| `brain` | Transport to brains: calls, limits, cancel | A deterministic engine cannot block on I/O |
| `net` | Transport to the net: listed hosts, GET, size and time limits, peers | Same; and the gate judges every request |
| `files` | Durable file and blob I/O: the state dir, layers, the file system the kernel mounts, `put_files` (bytes written straight into it, write-ahead: one fsync for a batch), the state of the apps (`/apps/NAME/state/VAR`, one file per variable), the look, the keys, the elements, the skills and the app definitions as files (`osfiles.py`, `uifiles.Tree`) | The disk is outside the engine |
| `clock` | Time and timers | Time is not deterministic |
| `engine` | Run and build the weights, refresh, splice, POST, the undo journal | The floor: the original system must always start |

A file in `[files]` of the toml either names one of these services or `moving:N`. `moving:N` marks code
that is on its way into the OS at planned move N (N orders the moves). It is a debt, not a service.

## Where things live

- **OS data** is files the person and the OS own: `/etc/model`, the state of the apps (`/apps/NAME/state/VAR`), the look (`/etc/style/KEY`), the keys (`/etc/keys/KEY`) and the desktop (`/etc/desk/layout`, `/etc/desk/autostart`). The look and the keys
  are mount nodes over their layers (`uifiles.Tree`, `osfiles.py`): a line writes, and the cockpit applies the write to the layer after the line, in one place (`Cockpit._apply_files`).
  The host reads them through a thin seam and does not interpret more than it must.
- **What the host reads for the OS** is a fixed allowlist of read-only files, shown when opened: the outcome log and the refresh hook's output (`/var/brains/log`, `days/DATE`, `found`) and a few of Omarchy's files (`/host/omarchy/status.json`, `recipes/NAME.toml`, `remotes/HOST.json` and `accounts.json`: `tmk/omarchy.py`). The host drops what is personal (an account's e-mail, organisation and home) and never shows a key file or the folder of the keys. The brains it finds come from those files and the shipped profiles alone, and the refresh hook only makes capability data: where a prompt goes never comes from what the OS wrote.
- **OS behaviour** is kernel code, grown tools and layers. When one needs a service, it asks the host by
  writing a request line to the file `/sys/req` (a write-only mount node, `uifiles.Requests`): `echo "@fetch URL /home/x.json" > /sys/req`.
  After the line the cockpit serves each request as the action it is (`Cockpit._serve_requests`), judged by the gate with the
  trust of the line (what it read), so a web file piped in makes web requests, held alone for `:approve`. The answer comes back as a file
  (`json FILE PATH...` reads it) and an event. Grammar (`tmk/requests.py`, the one parser): `@run CMD`, `@fetch URL [FILE]`, `@open APP`, or the same with one JSON object
  (`@fetch {"url": ..., "out": ...}`); at most 8 lines, 64 KiB each; a batch that does not parse is refused whole; a request's own line may write
  requests, 2 deep at most; a restart that runs lines again serves none. An own app's host is no reason to turn the network on: with the network off the fetch is refused in one sentence, with no question. An app's own verbs and keys (`@ask`, `then`, `reply`) come with step 7. `@open` from web text opens an app that is installed, at web trust, as a brain's `open_app` does; `@fetch URL FILE` is judged as a `>` to FILE is (held after web text). A line that writes `/sys/req` does not run beside a turn that waits for a brain. A held request joins the turn's held list; an app's clock or answer cannot hold, it fails. The request lines are the one way the OS asks.

## Stays host on purpose

- The gate, vault, policy and origin checks: they must be outside what they guard.
- Transport to brains and the net: a deterministic engine cannot wait on a socket.
- Drawing and input: they run per frame and per key.
- Engine run and build, refresh, splice, POST, the undo journal and durability: the original system must
  always start, even if every layer is broken.
- The clock.

## The felt limit

A click or a key answers within about 100 ms. Below that, OS-level slowness is accepted: a kernel
builtin that costs a few milliseconds is better than host code that does the same job. Speed comes from
general engine and kernel mechanisms (zeroing statics at load, a hashed name lookup, faster tools). It
never comes from a feature's own host code.

## Changing the list or the budget

- A new service changes this file and `host-budget.toml` in the same PR. A raise of `lines` adds a
  `[[raise]]` entry to the toml: date, PR, lines added, service, and a why of at least 30 characters.
- A PR that touches the host states its host line delta and the OS route it considered (a grown tool, a
  layer, a file, a kernel builtin) and why that route did not work.
- When a PR shrinks the host by more than the slack, it lowers `lines` too. The test fails otherwise, so
  freed room is not spent quietly.
