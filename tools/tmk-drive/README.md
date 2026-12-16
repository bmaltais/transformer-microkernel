# tmk-drive

Drive a running tmk through its own desk page, the way a person does: type into its Terminal, wait for tmk's own end-of-turn signal, look at the result. It is how an agent or a contributor develops tmk from inside tmk ([docs/DEVELOPING-INSIDE.md](../../docs/DEVELOPING-INSIDE.md)).

Needs node 22 or newer (global `fetch` and `WebSocket`). No npm dependency. Every action is a DevTools-protocol event inside the page: it never moves the real pointer, presses a real key or opens a native dialog.

## Set up
1. A scratch tmk on its own state dir, with the web desk: `restart.sh` does this in a private tmux (see below), or by hand `uv run python run.py --tui --ui --ui-port 8765 --state-dir DIR` in tmux.
2. A browser with remote debugging on the desk's URL (the one tmk prints, with `#token=...`):
   - headless: `env -u DISPLAY -u WAYLAND_DISPLAY -u XAUTHORITY chromium --headless=new --remote-debugging-port=9333 --user-data-dir=/tmp/tmk-dev-browser --window-size=1280,800 about:blank`, then `node drive.mjs nav`;
   - visible, to watch: the same without `--headless=new`, in an app window (`--app=URL`). It is the only way for a person to see the page being driven.
3. After a restart the token changes: `node drive.mjs nav` sends the one tab to the new URL (do not open a second window).

## Settings
Flags (anywhere on the command line) or env. Nothing is fixed to one trial.

| flag | env | default | meaning |
|---|---|---|---|
| `--cdp` | `TMK_CDP` | 9333 | the browser's remote-debugging port |
| `--ui-port` | `TMK_UI_PORT` | 8765 | the port `--ui` serves on (tmk's own default) |
| `--state-dir` | `TMK_STATE_DIR` | `~/.cache/tmk-dev/s1` | the scratch state dir |
| `--log` | `TMK_LOG` | `<state-dir>.log` | where tmk's output is teed (the token URL is read from it) |
| `--csv` | `TMK_DRIVE_CSV` | `<state-dir>.drive.csv` | one row per `ask` |

`restart.sh` also takes `--repo` (`TMK_REPO`, default the repo it is in), `--socket` (`TMK_TMUX_SOCKET`, default `tmkdev`) and `--session` (`TMK_TMUX_SESSION`, default `tmk`).

## Commands
- `node ask.mjs [--timeout S] [--raw] [--face SELECTOR] "prompt"`: types the prompt into the Terminal window's line with key events, then waits for tmk's `done` event on the page's `/api/events` stream. No sleeps, no polling. It prints one JSON line:
  - `text`: the turn's output and status lines;
  - `calls`: the brain's steps; `brain`: `{calls, input, output, cost}` from `done`;
  - `held`: an `:approve` hold the turn ended on (a person decides, see the security section of the guide);
  - `timedOut` (exit code 2) and `ms`: `total`, `turn` (typed to done), `driver` (before typing), `brain`;
  - with `--face SELECTOR`: `drawn` (typed to the redraw of the face whose document has SELECTOR) and `tail` (that redraw to done).
- `node drive.mjs CMD ...`, the header of the file lists them: `look [FILE]` (screenshot), `key NAME [ctrl|shift|alt|meta]`, `click X Y [right|dbl]`, `move`, `drag`, `text`, `face 'JS' SELECTOR` (run JS in an app's face), `eval 'JS'` (in the desk page), `wins`, `menu ITEM`, `by TEXT`, `reload`, `nav [URL]`.
- `restart.sh`: quit the scratch tmk in the tmux session (F10), start it again on the same state, wait for the server and the panel apps, and send the tab to the new token. Use it after an outside fix, since tmk's code is read at start. With no session yet, it makes one.
- `examples/dockperf.mjs`: a measurement built on `lib.mjs` (frame times of the Dock app under a pointer sweep). Shows how to write another.

## Use from your own script
`lib.mjs` exports `cfg`, `connect()` (`ev`, `face`, `key`, `click`, `drag`, `look`, `mouse`, `send`) and `events()`. Read `examples/dockperf.mjs` and `ask.mjs`.

## After the session
`tools/tmk-export/export.py` copies what the session built (apps, skills, components, themes, grown tools) out of the scratch state dir into a worktree of the repo: see "Keep what you build: export" in [docs/DEVELOPING-INSIDE.md](../../docs/DEVELOPING-INSIDE.md).

## Notes
- `ask` finds the Terminal's line by the class `.tmk-line`. If the page's markup changes, fix it in `ask.mjs`.
- tmk's TUI is needed only to start and stop it (F10 quits) and for the token URL printed at start; do not read idle or busy off the TUI's status line, wait for `done`.
- Brain calls cost money. `ask` records each turn's tokens and cost in the csv: count them and report them.
