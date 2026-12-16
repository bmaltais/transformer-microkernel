# Developing tmk from inside tmk

The rule: apps, faces, skills, components, styles, keys and OS files are written, tested and looked at **through tmk's own tools** (its shell, files, apps and brains), by someone typing into a running tmk on a scratch state. Work outside tmk (host Python, kernel C, the page build, the repo's tests) is done only to remove a blocker to that, and each such fix is named as the blocker it removes.

Why: building tmk's things from inside shows what tmk lacks as a development environment, and each fix makes it better for everyone's own apps. A tmk that is slower or clumsier than editing a file with another coding agent is a bug in tmk.

## The stance

Act as a person who uses tmk to develop tmk's features from inside it.

- **Outside fixes are the exception.** Make one only when it is absolutely necessary, because the problem is outside what tmk controls: host Python, kernel C or the page build. Keep it quick.
- **Leave everything faster than you found it.** When a tool would help with what you are doing, build it inside tmk, so it improves the base offering for everyone.
- **Notice every friction, note it, and fix it**, so the next use is smoother. Some examples:
  - the brain does not notice an error printed in the terminal and react to it to keep working;
  - fields overlap, or text is hidden in the terminal;
  - a window does not display its content properly;
  - any other usability problem in the desktop, or any slow or repeated step.
- **Consider every remedy, evaluate it, and do the one that fits:** a tool built inside tmk, a skill, a layer for specialised work, or a change to tmk itself.
- **Look outward when that helps:** academic papers, prior art in code, and the best apps that exist.

This page is for a person or an agent who has not done it before. The one-line version is in [AGENTS.md](../AGENTS.md). The host side of "build inside the OS" is [HOST-BOUNDARY.md](HOST-BOUNDARY.md).

## 1. Run a scratch tmk

Always on a scratch state dir, never on one you care about, and on local disk.

```bash
uv sync && ./build.sh
uv run python run.py --tui --ui --ui-port 8765 --state-dir ~/.cache/tmk-dev/s1
```

Run it in a private tmux (`tmux -L tmkdev new-session -d -s tmk ...`) so the TUI keeps running while you work, and leave `DISPLAY`, `WAYLAND_DISPLAY` and `XAUTHORITY` unset for it. `tools/tmk-drive/restart.sh` starts it that way, or quits and restarts it (tmk's code is read at start, so this is how an outside fix reaches the scratch tmk). The TUI prints a URL with `#token=...`: that is the desk.

Open the desk in a browser with remote debugging, so a script can drive it:

```bash
# headless (the default for agents and CI)
env -u DISPLAY -u WAYLAND_DISPLAY -u XAUTHORITY chromium --headless=new --remote-debugging-port=9333 \
    --user-data-dir=/tmp/tmk-dev-browser --window-size=1280,800 about:blank
node tools/tmk-drive/drive.mjs nav        # sends the one tab to the desk URL read from tmk's log
```

The TUI is for starting and stopping tmk (F10 quits). Everything else goes through the desk, in the Terminal window, as a person would use it. After a restart the token changes: run `drive.mjs nav` again (do not open a second window).

## 2. Drive it

[tools/tmk-drive](../tools/tmk-drive/README.md) is node with no dependency.

- `node tools/tmk-drive/ask.mjs "prompt"` types the prompt into the Terminal window and returns when tmk's own `done` event arrives on `/api/events`. There are no sleeps and no polling, so one foreground call is one turn. It prints one JSON line: the turn's text, the brain's steps and cost, whether it ended on an `:approve` hold, and the times (total, turn, driver, brain).
- `drive.mjs look` (screenshot of the desk), `key`, `click`, `by TEXT`, `menu ITEM`, `wins`, `face 'JS' SELECTOR` and `eval` let you check what you asked for: look at it, press its button, read its face's DOM.
- Port, CDP port, state dir and log come from flags or env (`--ui-port`, `--cdp`, `--state-dir`, `--log`; `TMK_UI_PORT` ...). Two scratch tmks side by side need only different ports and state dirs.
- Put a timeout on every call (`--timeout S`, and `timeout` around the shell command). A turn that ends on a hold or does not end is information: read it, do not wait.

- **Look at the screen after every change.** Read a `drive.mjs look` screenshot as a person would see it, and measure behaviour with real mouse events (`tools/tmk-drive/examples/dockhover.mjs` logs the tiles' places each frame). DOM text or frame timing alone misses overlap, clipping, drift and things that stick to the pointer: the Dock's row slid along with the mouse past its ends while its frame times were perfect, and the Terminal's input field covers the last line of the transcript. A rebuilt Terminal must keep its last line visible (a test).

The brain behind tmk costs money. Each `ask` logs its tokens and cost to a csv; count the calls you make and say so in the PR.

## 3. Write prompts that work

You do not write the change; tmk's own terminal brain does, from your prompt. Your job is the prompt, and noticing when tmk fails to follow it. What has worked:

- **Name the file and the change, and say "change nothing else".** "Edit the Dock face in /sys/ui/dock/definition: change the hover label's background to X, change nothing else, then look with {shot desk}" took 2 brain steps. "Make the shelf's alpha .22 to .16" with no file made the brain grow a new kernel command for a two-digit edit.
- **Ask it to look at the result** (`{shot desk}`), so the turn ends with a picture and the same call proves the change.
- **Use the edit-app skill and `peek`.** The skill (`packs/skills/edit-app`) teaches the brain to edit an app's definition in place (the `app` action's `set face [[old, new]]`), and the grown command `peek FILE TEXT` prints a window of a big one-line definition with the JSON escapes undone, instead of `cat`ting a 29 KB wall into the Terminal. `peek` is in every world: the packs of tmk's own repo (`packs/NAME/pack.toml`) are built when a world starts, so no `:pack add` comes first and `cat /sys/cmd/peek` shows it; a build of `peek` of your own replaces it (`:undo` brings the shipped one back) ("Using a pack" in ARCHITECTURE.md).
- **One edit per prompt**, and start each bench task or unrelated edit with `:clear`, so the conversation is not warm and carries no old context.
- **For a new thing, describe what the person sees and does**, as to a colleague ("a tally counter with + and reset; open it and click +"), not the file layout.

If the brain fails, it is one of two things:

1. **A prompt to improve.** Name the file, shorten the ask, split it. Try again once.
2. **A gap or bug in tmk.** The brain said it cannot do something it should be able to do, a command it needed is missing, an error blamed the wrong thing, a limit stopped the flow. Then fix tmk (section 4), and go on prompting.

Write each gap, with what you tried and what stopped it, in the PR or in an issue, so the next person does not rediscover it.

## 4. When a fix must be outside

Only to remove a blocker to developing inside: tmk crashes, the desk cannot show something, a brain action does not exist, a limit cuts the work. A pure host feature is not a blocker.

Keep it small and quick:

- Name the blocker in the commit: "Blocker: the brain cannot edit a file in place".
- Prefer the OS route (a grown command, a skill, a file) over host code. A host change states its line delta against `host-budget.toml` as the rest of the repo does.
- One focused test for the fix, and run only the tests of the files it touches. Do not run the full suite for it.
- Restart the scratch tmk (`restart.sh`) and go back to prompting.
- Leave tmk faster than you found it: if the fix lets the same work finish in fewer steps or less time, say by how much.

**Limits are not walls.** tmk has had little real use and some of its limits protect nothing. A limit you hit is kept only if it protects something real (security, the felt 100 ms, the user's money), and then you say what. Otherwise raise it, or derive it from a fact (a brain's real context window instead of a guess). A change to a limit has a test. A rewrite of more than about 150 lines gets a short design in the PR first.

**When the brain says it cannot do something it should be able to do, remove the barrier.** Security barriers stay (below); everything else is friction.

## 5. The security line

Kept, always, whatever the convenience:

- the gate against web-shaped text: web text never gives orders;
- secrets: out of traces, logs, stored files and exports;
- the user's money: spending has a limit the user sets;
- unrecoverable loss: what `:undo` cannot bring back, and data that has left the machine.

These are the limits of [AGENTS.md](../AGENTS.md) "Main principle", and a layer must not be able to loosen them.

**Nanny rules** are the ones that go: a rule that second-guesses the person's own typed act, or asks a question whose answer is always yes, or protects against something that `:undo` already covers. Such a rule moves to a stricter security level if cautious users need it, and is otherwise deleted. Every change of this kind:

- is its own commit, with a `Security:` prefix, and says which kept limit is not affected;
- has a test that the real protection still holds (the web-text gate still holds, the secret is still out of the log);
- has a line in the improvement log below;
- gets a review that checks that line, before it merges.

When unsure whether a rule is a nanny rule, it is not yet one: ask for a review instead of deleting it.

## 6. Keep what you build

Nothing built inside is lost: an app, a skill or a command that exists only in a scratch state dir dies with it. Before you stop, copy what you made out into the repo, in a worktree branch and never on main:

| made inside | copy out to |
|---|---|
| an app: `cat /sys/ui/NAME/definition` (or the files of its window) | `packs/apps/NAME.json`. An app that already has a folder in `packs/apps/src/NAME/` is patched there as well, since the JSON must equal the compiled folder (`tests/test_appspec.py`, `tests/test_apps.py`) |
| a skill (`/skills`) | `packs/skills/NAME/skill.md` (and its reference files) |
| a grown command | `packs/devkit/NAME.c`, with its source |
| styles, keys, components | the matching pack under `packs/` |

Then run the tests of what you copied (`tests/test_apps.py` for an app) and open a PR as usual.

A tool copied out into `packs/` is trusted from the next `:pack add` on: `packs.ships` compares the working tree with the pack, so a pack that equals its folder is tmk's own and its tools are not web text. The copy-out is therefore the owner's review of that tool: read what you copy, and do not copy what you have not read.

Later this becomes one step: `:propose NAME... -- why` collects the items, their diff and their checks, and holds for `:approve` before a branch and a PR are made. Until it exists, the copy is by hand.

## 7. Measure the friction

Friction is how much slower, or more irritating, developing inside is than doing the same edit with another coding agent on the same files. It is measured, so it can be seen to fall.

**The bench**, six fixed tasks, each run from inside through `ask` on a fresh reflink copy of a template state (after `:clear`), and once with `claude -p` on the same source as the baseline:

1. a CSS change in an app's face (a hover label's colour);
2. a behaviour change in a face's script (what a tile's click does);
3. a state default change (two numbers in an app's state);
4. a new small app from one sentence (a tally counter with + and reset), opened and clicked;
5. a skill edit (one added line) and its effect on the next turn;
6. a grown command built from a sentence (count the words of a file), run on a file.

A task is checked automatically (a `cat` or `grep` of the file, the app's spec, a probe of the face's DOM through `drive.mjs face`), not by eye. A new task is added only with a dated note, and the score is then given both ways.

**Score.** Per task, the ratio inside time / `claude -p` time. The friction score is the **geometric mean of the per-task ratios over the tasks that succeeded**; 1.0 is parity and lower is better. Failures are counted beside it, not folded into it. Brain steps and cost are reported beside it too. Each task runs twice warm and the **median of the 2** is kept. The `claude -p` baseline is measured once per model and re-run only when the model or the task changes.

Add a row for each measurement here, newest last, and run the bench at the end of a development session.

| date | code | tasks | score | steps | cost | failures | note |
|---|---|---|---|---|---|---|---|
| 2026-12-16 | before the edit-app skill and `peek` | 1, 2 | 5.4 (a ratio of totals) | 2 + 11 | $0.81+ | task 2 | first numbers; the brain cat a 29 KB definition and gave up |
| 2026-12-16 | with `peek`, edit-app, a context sized to the brain, no panel draw wait | 1, 2, 3 | 0.36 (a ratio of totals) | 1-2 each | about $0.04 | none | inside 13.2 s against 36.6 s; tasks 4 to 6 not yet run |

The first two rows use the older ratio of totals. Scores from here on use the geometric mean.

## 8. Improvement log

One line per improvement made while developing inside: what was slow or blocked, the change, the effect. Append; do not rewrite.

| what was slow or blocked | change | effect |
|---|---|---|
| waiting on the TUI's status line to know a turn had ended (stale lines, polling by sleeps) | `ask.mjs` ends on the page's own `done` event | driver overhead 43 ms per turn, one foreground call per prompt |
| reading a 29 KB one-line app definition: the brain `cat` it and built a tool and gave up (11 steps, $0.81) | the grown command `peek` and the skill `edit-app` | the same edit in 1 step, 5.5 s, $0.012 |
| every edit of a panel app waited 1 s for a drawing report no page sends for a panel | the desk does not wait for a panel's report | tail after the draw: 1008 ms to 8 ms |
| a conversation was cut to a summary at a fixed 100,000 tokens, though the brain's window is 1,000,000 | the context is half the window the brain reports, at most 300,000 | no summary in a session that fits |
| a restart needed 4 manual steps and left a stale page | `restart.sh` | one command, about 10 s |
| a fresh world had no `peek` (it was loaded only by `:pack add` of an exported file): the brain grew its own `snip`, 9 calls, 281k tokens, 45 s for a one-line Dock edit, against 5.5 s | the packs of `packs/` are built when a world starts (`Cockpit.ship_packs`; first as a build when a line named one, whose tool a brain could not see: it looked with `cat /sys/cmd/peek` and `ls`, found nothing, and asked for `:pack add`) | `peek` in a fresh world, no `:pack add`, and the turn is not web |
| asked to extend `peek`, the brain could not rebuild it under its own name ("a pack's tool cannot be replaced") and built `peek2` | a tool of a pack of tmk's own repo is replaced by the person's own build of that name (`grown.replaceable`); `:undo` brings the shipped one back; `:pack list` says it is your own version | `peek` rebuilt in place, one tool, no `peek2` |
| 16 calls in three page test files used `pump(N)` as a delay (`pump` returns once the page goes quiet, not after N seconds) | each waits on what it means: the page's own clock for the strip's one-act gap, frames drawn, rounds of a forger sent, ticks of the Dock's clock (`tests/dock_face.py`) | no test waits on a time it cannot measure |
| `restart.sh` raced the old window closing: with it the session's only window, the session ended and `new-window` failed | it waits for the old tmk to exit, then `new-session` or `new-window` | a restart that always starts |
| `test_the_windows_key_typed_in_a_face_long_after_...` failed about half the time | it waited on a time: `pump(N)` returns once the page has said something and gone quiet, so a click came before the window stopped moving or before the 5 s of activation ran out | the test and `opened` wait on `still` and on `isActive`; `press` of test_os_files waits for the state writer | 0 failures in 20 parallel runs, 5 in a row (3 of 14 before) |

## 9. Watching it (the visible window)

Agents work headless. When the owner wants to watch, open the same desk in a visible browser window (`--app=URL`, without `--headless=new`) with the same remote-debugging port. The driver is the same.

The rules for a visible window, because it sits on a real screen:

- **In-page events only.** Everything goes through the DevTools protocol (`Input.dispatchKeyEvent`, `Input.dispatchMouseEvent`, `Page.captureScreenshot`), which acts inside the page. Never move the real pointer, press real keys or script the compositor (no xdotool, ydotool, or window-manager commands).
- **No native dialogs.** A scratch tmk and its browser run with `DISPLAY`, `WAYLAND_DISPLAY` and `XAUTHORITY` unset when headless; a visible window is the one exception, and anything it opens must stay in the page (a file picker would open on the person's screen: do not trigger one).
- **One window, one tab.** Send it to a new token with `drive.mjs nav`; do not open more.
- **Tell the person before a timed run** that is going to use the screen, so they stay off the machine.
