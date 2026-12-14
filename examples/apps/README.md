# Build an app by writing its spec

An app of the tmk-os cockpit is data: what it remembers, what it shows, and what a click or a key does. Here each app is one folder of small
commented files, and **the folder is the source of the app**: you edit a file, type `:app DIR` again, and the open window follows.

| Example | Read it for |
|---|---|
| [`counter/`](counter) | start here: every file, with a comment on each thing you can write. A number, a step, buttons, keys, a form, a saved file |
| [`calc/`](calc) | a real one: the calculator that ships with tmk-os, as a folder. It compiles to exactly the app in `packs/apps/calc.json` |
| [`books/`](books) | a table you click: rows with hidden ids, one click selects (and the row is highlighted), a double-click marks it read |

## The files

| File | Holds |
|---|---|
| `app.toml` | the manifest: name, version, summary, title, a suggested function key, and the permissions the app needs |
| `view.toml` | what the window shows, one `[[view]]` per block |
| `tests.spec` | `input \| expected` lines |
| `CHANGELOG.md` | a `## VERSION` heading per version, the newest first |
| `state.toml` | optional: what the app remembers, with its start values |
| `handlers.toml` | optional: what each click, key or tick does, and the keys |
| `data.toml` | optional: live values from tmk-os or this computer, and how often to read them |
| `style.toml` | optional: the icon and the size of the window |

Other files (notes, a licence) may sit beside them; an unknown `.toml` is refused, since it is most often a misspelt name.

## 1. Create

Copy the counter, from the folder of this repository, and give the copy a name of its own (a-z, 0-9, `_`, at most 16 characters):

```bash
mkdir -p ~/tmk-apps && cp -r examples/apps/counter ~/tmk-apps/laps
```

In `~/tmk-apps/laps/app.toml` set `name = "laps"` (the folder and the name must agree) and `title = "Laps"`, and take `key` out or pick another.
Give it a file of its own too, or both apps would save to the same one:

```bash
sed -i 's|/tmp/counter|/tmp/laps|' ~/tmk-apps/laps/*.*
```

Then check it. This installs nothing:

```console
$ uv run python -m tmk.appspec ~/tmk-apps/laps
laps 1.0.0: ok, 17 tests pass (policy dev)
```

Start the cockpit (`uv run python run.py --tui`, or `--ui` for the browser) and type:

```
:app ~/tmk-apps/laps
```

The app is checked once more, installed and opened. From then on `:app laps` opens it, with or without the folder. A path needs a `/` in it, so a
folder right here is `:app ./laps`.

## 2. Edit

Let us add a button that counts ten. Write the test first, in `tests.spec`:

```
[+10] [+] | 11
```

`python -m tmk.appspec` now says what is missing:

```
tests.spec line 33: [+10]: there is no such button in the window
```

Add the button to the first `buttons` block of `view.toml`, and make room for it with `columns = 4`:

```toml
  { label = "+10", on_click = { on = "add", with = [10] } },
```

Raise `version` in `app.toml` to `"1.1.0"` and say what changed at the top of `CHANGELOG.md`:

```markdown
## 1.1.0

- A button that counts ten.
```

Type `:app ~/tmk-apps/laps` again (the up arrow brings it back). The open window changes in place and **keeps its state**: the number you had
counted is still there. A state variable starts anew only when it is new or its kind of value changed (and all of them do when the app stops
reading a `host.*` source).

Nothing is installed when anything is wrong: the cockpit keeps the version it has and says which file, and where in it. `view[0]` is the first
block and `do[0]` the first step.

## 3. Test

Each line of `tests.spec` opens a fresh window, does the input from left to right and compares the end with the expected side.

| Input | Does |
|---|---|
| `+`, `s`, `enter` | presses a key of the app (those in `[keys]`) |
| `[Reset]` | clicks the button with that label |
| `(value=5)` | sends the first form of the window; several fields: `(a=1; b=two)` |
| `<7>` | answers the last quiet read (`run` with `into`) or the last `ask` with `into` with this text |
| `tick` | lets the clock tick |

| Expected | Passes when |
|---|---|
| `12` | the big text (the first `display` block, else the first `text`) is exactly this (it cannot hold a `\|`) |
| `~ saved: 3` | the title or a `display` or `text` block holds this |
| `! run echo 3 > /tmp/counter` | the last input made the app do this: `run`, `read`, `ask`, `open` or `close` (`! ask what is the weather in Paris` also matches an ask with `into`) |

No command runs and no brain is asked: they are compared, not carried out. Data sources hold sample values (`SOURCES` in
[`tmk/apps.py`](../../tmk/apps.py)), and the time stands still. An error in the window fails the test, also when a later
key would clear it. When an app has the keys `|` and `!` (or `~`), do not
press them in that order: ` | ! ` starts the expected side. Clicks on table rows cannot be written yet (give the app a button that does what the click does, as `books` does), nor can what a table, chart or label shows be expected. Your tests come on top of a trial
that clicks every button and presses every key, also with all data missing.

## Steps in a handler

A handler (`[on.NAME]`, `do = [ ... ]`) is a list of steps, run in order:

| Step | Does |
|---|---|
| `{ set = { var = value } }` | changes the state (`"=..."` is an expression) |
| `{ if = "=...", then = [ ... ], else = [ ... ] }` | chooses |
| `{ run = "cmd {var}" }` | a visible line: the transcript shows it, and it waits for `:approve` when it needs more trust than the window has (a window marked `web`) |
| `{ run = "cmd {var}", into = "var" }` | a quiet read of the kernel: its text goes to `var`, then `[on.ready]` runs |
| `{ ask = "text {var}" }` | a visible question for a brain: the answer is drawn in the transcript |
| `{ ask = "text {var}", into = "var" }` | a question of its own: the brain's last `say` goes to `var`, then `[on.ready]` runs. The brain gets only this text, not your conversation, and may `fetch` a page to answer: the way an app shows something from the web in its own window. A window that got such an answer is marked `web` |
| `{ open = "calc" }`, `{ close = true }` | opens another installed app, closes this window |

`tick` and `start` only read: `set`, `if` and `run` with `into`. `ready` only does `set` and `if`. An app that asks needs `ask = true` under `[permissions]`.
Say in the text what form the answer must have (`"... answer with the number only"`): `ready` then reads `var` like any text.
What looks like a secret or is personal (a key, an e-mail address, a phone or card number) comes back as a placeholder such as `[secret-1a2b:1:email]`: an app is never given the text itself.

A whole app that shows the temperature of a city. The `[app]` and `[state]` lines are the ones a first try most often leaves out: without them the folder is refused.

```toml
# app.toml
[app]
name = "weather"
version = "1.0.0"
summary = "The temperature of a city, from the web."
title = "Weather"

[permissions]
ask = true
hosts = ["wttr.in"]      # the page its brain will fetch: :app asks you to allow it (session, always or no)

# state.toml
[state]
city = "Paris"
answer = ""        # what the brain said, "" until it came
temp = "-"

# handlers.toml
[on.look]
do = [ { ask = "what is the temperature in {city} now? answer with the number only", into = "answer" } ]

[on.ready]
do = [ { set = { temp = '=str(if_none(num(strip(answer)), "?")) + " C"' } } ]

[keys]
l = ["look"]

# view.toml
[[view]]
type = "display"
text = "=temp"

[[view]]
type = "buttons"
items = [ { label = "Look", on_click = { on = "look" } } ]

# tests.spec
l | ! ask what is the temperature in Paris now? answer with the number only
l <21> | 21 C
[Look] <abc> | ? C
```

## 4. Roll back

- **At once:** `:undo-ui` right after the install puts the previous version back in the open window. It undoes the last change of any app, key or
  the look, up to three in a row, and says which. It leaves the folder alone, so the next `:app DIR` brings the newer version again.
- **For good:** put the folder back and install it. With the folder in git:

  ```bash
  git -C ~/tmk-apps log --oneline -- laps          # find the version you want
  git -C ~/tmk-apps checkout COMMIT -- laps
  ```

  then `:app ~/tmk-apps/laps`. Any earlier version installs again this way, however long ago it was.
- **Remove it:** `:rm-app laps` (and `:undo-ui` if you did not mean it). The folder stays.

## Tables

A `table` block has `columns` and `rows`. A row is a list of cells, or `{ id = ..., cells = [ ... ] }`: the **id** (a number or text) is never drawn, and the handler a row calls gets it as `id`
(`with = [ "=id" ]`), so an app never has to parse what it showed. A callback of a row also sees `row` (its cells), `i` (its place in the list) and `now`; `id` is None for a row with no id.
Rows made from a list with `each` write the object as the `item`:

```toml
rows = { each = '=sort(books, "title")', item = { id = "=it.id", cells = [ "=it.title", "=it.author" ] } }
```

What a click does is told by one of two ways, never both (the app is refused with one sentence if you mix them):

| Write | One click | Double-click | Enter | Space |
|---|---|---|---|---|
| `on_select` and/or `on_open` | `on_select` | `on_open` | `on_open`, else `on_select` | `on_select`, else `on_open` |
| `on_row`, `activate = "click"` | `on_row` | nothing more | `on_row` | `on_row` |
| `on_row` (or with `activate = "double"`, the default) | nothing | `on_row` | `on_row` | `on_row` |

A double-click is two clicks in a row on the same table. With `on_select` and `on_open` the first click runs `on_select` at once and the second `on_open`, **for the row that was first
pointed at**, even when `on_select` has already changed the rows (if it took so many away that the second click lands outside the table, nothing opens). A second click that has no `on_open` (or `activate = "click"`) does nothing, and so does a third. All of it is the same
in the terminal and in the browser.

`selected = "=sel"` highlights a row in both frontends: bold text in the accent colour in the terminal (bold and underlined when the terminal has no theme), a tint of the accent and a bar at
its left in the browser. The value is the id of the row (the first row with that id; the position of the row when every row is a plain list), `None` or an id nobody has selects nothing, and a list is an error.
A number never matches `true`. In the terminal the cursor goes to the selected row when another one is selected. A table with no `selected` looks as it did before.

## Permissions

`[permissions]` in `app.toml` says what the app does outside its window, so a person can read it in one place:

| Key | The app |
|---|---|
| `read`, `write` | runs commands that read or write these folders of the kernel's file system |
| `tools` | runs these commands that you grew (they may read any file, so `read` must be `["/"]`). Grow them first: nobody checks that they exist |
| `ask` | asks a brain |
| `host` | shows what this computer reads (`host.cpu`, `host.mem` ...) |
| `hosts` | a list of host names (`["wttr.in"]`, at most 8, plain names: no wildcard) that a brain it asks may need to fetch. `:app DIR` asks you after the install (`session`, `always` or `no`); a policy that does not allow a host refuses the app |

Opening another installed app (`{ open = "calc" }`) and the `tmk.*` sources need no permission. An app cannot fetch
from the network or build commands by itself; a brain it asks may, as the policy allows (with `into` it may only fetch, and only from a host you allowed:
`hosts` says which, and no click in an app ever allows one).

Two checks come before anything is installed. The handlers may do no more than the file says, and the policy of the cockpit (`policy.tmk`, shown by
`:policy`) must allow what it says; `--state-dir` tells `tmk.appspec` whose policy to use. A command is read as the kernel would read it, with the worst a `{slot}` may hold: `cat /tmp/{name}` needs `read = ["/"]`,
because `name` could be `../home/x`. Saying it is not being allowed it: while the app runs, the cockpit still judges every line with its real values.

An app you install is yours and has the trust of your own files. **Read a folder that came from somebody else before you install it.**

## Good to know

- `:app DIR` is a line only you can type. A button, an app or a brain cannot install a folder.
- The version and the changelog live in the folder. `ui.tmk` keeps the compiled app; `uv run python -m tmk.appspec DIR --json` shows it.
- An app a brain made for you (`make me an app called ...`) has no folder. To keep its source, write the folder and install it under the same name.
- Colours, fonts and spacing are the user's (`:style`), never the app's.
- TOML wants `{ ... }` on one line; a list `[ ... ]` inside it may go over several, as in the `handlers.toml` files here.
- `run` is for commands of the kernel. The cockpit's own lines (`open FILE`, `:open PIN`) are not for an app written as a folder.
- The language of the expressions: the top of [`tmk/uiexpr.py`](../../tmk/uiexpr.py). Steps, keys and the limits of an app: the top of [`tmk/apps.py`](../../tmk/apps.py).
