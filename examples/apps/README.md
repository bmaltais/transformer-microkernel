# Build an app by writing its spec

An app of the tmk-os cockpit is data: what it remembers, what it shows, and what a click or a key does. Here each app is one folder of small
commented files, and **the folder is the source of the app**: you edit a file, type `:app DIR` again, and the open window follows.

| Example | Read it for |
|---|---|
| [`counter/`](counter) | start here: every file, with a comment on each thing you can write. A number, a step, buttons, keys, a form, a saved file |
| [`calc/`](calc) | a real one: the calculator that ships with tmk-os, as a folder. It compiles to exactly the app in `packs/apps/calc.json` |
| [`books/`](books) | a table you click: rows with hidden ids, one click selects (and the row is highlighted), a double-click marks it read |
| [`shelves/`](shelves) | the three things of a file manager: a tree of nested shelves, a table of what is on the selected one, a preview column that opens and closes, and a flat toolbar. Written with `pane`, `tree`, a span that is an expression, and tests that click rows and tree items by id |
| [`weather/`](weather) | an app that asks a brain by itself: when it opens and every 15 minutes, with the answer in one exact form that a handler takes apart safely |
| [`conway/`](conway) | a game whose every step is computed by the weights: a grown tool (`conway.c`), a board drawn as one text of half blocks, a queue of frames shown on the clock, and a window that follows `resized` ([how to install it](#the-conway-app-install-it)) |

## The files

| File | Holds |
|---|---|
| `app.toml` | the manifest: name, version, summary, title, a suggested function key, and the permissions the app needs |
| `view.toml` | what the window shows, one `[[view]]` per block |
| `tests.spec` | `input \| expected` lines |
| `CHANGELOG.md` | a `## VERSION` heading per version, the newest first |
| `state.toml` | optional: what the app remembers, with its start values |
| `handlers.toml` | optional: what each click, key, tick, answer or trigger does, the keys, and the `[[triggers]]` |
| `data.toml` | optional: live values from tmk-os or this computer, and how often to read them |
| `style.toml` | optional: the icon and the size of the window; `panel` (`"dock"` or `"top"`: an app of the desktop itself, opened at start, in no window; only the shipped `dock` can have `"dock"` and only the shipped `topbar` `"top"`, and web text never makes one) and `face` (a web page in one string; a spec app is blocks, but a panel app needs the shortest face so the desktop can call its handlers) |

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

### The state is files

What an app remembers survives a restart of tmk-os, because it is stored as files of tmk-os itself: one per variable, `/apps/NAME/state/VAR`
(`/apps/counter/state/n`). The window saves the variables that changed after every click, key, tick or answer, all in one write, and reads the files
back when it opens. A file holds the variable as text, by the kind of value the app starts it with:

| The app starts it as | The file holds | Example |
|---|---|---|
| text | the text, as it is | `hello` |
| a number | its digits | `5` |
| true or false | `true` or `false` | `false` |
| a list or a table | JSON | `[1, 2, 3]` |

So `cat /apps/counter/state/n` shows the number, and `echo 5 > /apps/counter/state/n` sets it the next time the window opens (a window that is open
does not reread its files: close it and open it again). A file that does not read as its kind (`echo five > .../n`), or a variable whose kind changed
when you changed the app, starts that variable from the app's start value and keeps the others. A variable the app no longer has is ignored. To start
the whole app anew, remove its files (`rm /apps/NAME/state/n`, one for each variable; `ls /apps/NAME/state` names them) and open it again. `:forget TEXT`
removes the files that hold the text, in every app. State that web text shaped (a quiet read of a web file, an app made from the web) keeps its web
label on the files, and comes back as a window of the web. An app that binds `host.*` data or has a `line` is not saved: it starts anew every time.
With the `strict` policy, which writes only in a few folders, the state is not saved (the desktop says so once) until `/apps` is among them.

Nothing is installed when anything is wrong: the cockpit keeps the version it has and says which file, and where in it. `view[0]` is the first
block and `do[0]` the first step.

## 3. Test

Each line of `tests.spec` opens a fresh window (which runs its `at = "open"` triggers), does the input from left to right and compares the end with the expected side.

| Input | Does |
|---|---|
| `+`, `s`, `enter` | presses a key of the app (those in `[keys]`) |
| `[Reset]` | clicks the button with that label |
| `{click dune}`, `{open dune}` | a click, a double-click (or Enter), on the row of a table or the item of a tree whose hidden id is `dune` (a number as it is written: `{click 7}`). `open` is for tables |
| `{toggle science}` | the arrow of the tree item with id `science`: opens or shuts it |
| `(value=5)` | sends the first form of the window; several fields: `(a=1; b=two)` |
| `<7>` | answers the last quiet read (`run` with `into`) or the last request with this text (its `into` and `reply` do what they say) |
| `fail` | makes the last request fail (its `failed` handler runs with the sentence `sample problem`) |
| `every` | makes every `every` trigger due |
| `tick` | lets the clock tick |
| `wait 2` | lets two seconds go (10 at most): the clock ticks as often as it would, with the time standing still otherwise. Timers are 5 minutes at least, so none is due |
| `{size 60x20}` | the body of the window is 60 columns and 20 rows: `resized` runs, as when a frontend says it (the same size twice runs it once). A test sends no size unless it has this word. In a brain's `use` the open window really gets that room |

| Expected | Passes when |
|---|---|
| `12` | the big text (the first `display` block, else the first `text`) is exactly this (it cannot hold a `\|`) |
| `~ saved: 3` | what a person reads in the window holds this: the title, a text, the label of a button, a field with its value (`who: Ada`), a meter, a cell of a table or the label of a tree item |
| `fits` | only in a brain's `use` (below): the terminal says the window as drawn now needs no more room than it has |
| `! run echo 3 > /tmp/counter` | the last input made the app do this: `run`, `read`, `ask`, `open` or `close` (`! ask what is the weather in Paris` also matches a request, whatever its `into`, `reply`, `failed` and `attach`; the first line of a test is what opening did) |

No command runs and no brain is asked: they are compared, not carried out. Data sources hold sample values (`SOURCES` in
[`tmk/apps.py`](../../tmk/apps.py)), and the time stands still. An error in the window fails the test, also when a later
key would clear it. When an app has the keys `|` and `!` (or `~`), do not
press them in that order: ` | ! ` starts the expected side. Your tests come on top of a trial
that clicks every button and presses every key, also with all data missing.

`{click ID}`, `{open ID}` and `{toggle ID}` do what a person does with the mouse or the keyboard, and name the row or the item by the id the app gave it, never by its place in the window. They are strict, so a test
cannot pass by doing nothing; each of these is a sentence that names the line:

- **The id is not in sight:** a row or an item that the window does not show (the items under a shut parent are not shown: open it first, `{toggle science} {click physics}`).
- **The block has no callback for the act:** `{open ID}` on a table with neither `on_open` nor `on_row`, `{click ID}` on a table with no `on_select` (or an `on_row` that runs on a double-click: write `{open ID}`), `{toggle ID}` on a
  tree with no `on_toggle` or on an item that is a leaf, `{click ID}` on a tree with no `on_click`.
- **Two blocks have the id:** a table and a tree that both hold an item `dune` leave the word with two ways to read it. Give them ids that differ (`shelves` has shelf ids and book ids that never meet).

What a table or a tree shows can be expected with `~` (a cell, a label), but not that something is absent: have the app say it in a text, as `shelves` does with its status line.

## Steps in a handler

A handler (`[on.NAME]`, `do = [ ... ]`) is a list of steps, run in order:

| Step | Does |
|---|---|
| `{ set = { var = value } }` | changes the state (`"=..."` is an expression) |
| `{ if = "=...", then = [ ... ], else = [ ... ] }` | chooses |
| `{ run = "cmd {var}", failed = { on = "h", with = [ ... ] } }` | a visible line, the way an app **writes** (`rm`, `mkdir`, `cp`, `mv`, `touch`): the user's own click, key or form runs it at once, with no brain; the transcript shows it, and it waits for `:approve` when it needs more trust than the window has (a window marked `web`, or one that read a web file). **The steps after it wait until it has run**, like `&&` in a shell: sets, quiet reads and more lines come after the line, on the state as it is then. A line that did not run (refused, an unknown command, held for `:approve`, a cockpit that was busy) skips them, and `failed` (optional) names the handler that hears the reason (its first value) and then the `with` values; without it the window shows the reason. The line's exit status counts: `rm` of a file that is not there gives 1, so the steps behind it are skipped and `failed` hears what the kernel printed (a read of the folder after it, as in the example below, still shows what is there). |
| `{ run = "cmd {var}", into = "var" }` | a quiet read of the kernel (it can only read: use a visible `run` to write, and put the read after it to see the result: a read behind a visible line waits for it, so `rm`, then `ls` shows the folder as it is now): its text goes to `var`, then `[on.ready]` runs (an answer may lead to more reads: 32 for one event in all, then the window says so) |
| `{ ask = "text {var}" }` | a visible question for a brain: the answer is drawn in the transcript (only in a handler that a click, key or form calls, never in one that a trigger or an answer calls) |
| `{ ask = "text {var}", into = "var" }`, `reply`, `failed`, `attach` | a request to a brain, from any handler: the answer goes to `var` and to the handler `reply` names, a failure to the one `failed` names. See [Asking the brain](#asking-the-brain). A window that got an answer after the brain read a page is marked `web` |
| `{ open = "calc" }`, `{ close = true }` | opens another installed app, closes this window (not in a handler that a trigger or an answer calls) |

`tick`, `start` and `resized` only read: `set`, `if`, `run` with `into` and requests. `ready` does `set`, `if` and requests. A handler that a trigger or an answer calls does what `tick` does. An app that asks needs `ask = true` under `[permissions]`.

### Steps after a visible line: Delete in a file list

A handler is read like a shell script joined by `&&`: what follows a visible `run` happens once that line has run, and not at all when it did not.

```toml
[on.del]
args = ["path", "where"]
do = [
  { run = "rm {path}", failed = { on = "oops", with = [ "=path" ] } },     # the line itself, the user's own act: no brain
  { set = { note = "='Deleted ' + path", cpath = "=where" } },                # only after rm ran, so the note is true
  { run = "ls {where}", into = "clist" },                                      # a quiet read after it: the folder as it is now
]

[on.oops]                                                                      # a handler that `failed` names: only set, if, quiet reads and requests
args = ["why", "path"]
do = [ { set = { note = "='Not deleted: ' + path + ': ' + why" } } ]
```

Delete shows the folder without the file and "Deleted" at once, never "Deleted" beside a list that still has it. If the line was refused, held for `:approve` or unknown, the note and the read do not happen and `oops` gets the reason. A brain's `use` names every visible line and takes the steps between them at once, since none of them runs. A line that is held for `:approve` tells `oops` too (the reason is "held: it needs :approve"), and when the user approves it the steps behind it run then: the note and the listing come right after `:approve`. A handler that is changed while a line waits (the app is edited, or `:forget` finds nothing in it) tells `oops` "ended: ..." if the window keeps its state. The lines behind the first are not marked as the user's own act (a button that writes the look must be the first line of its handler), and one click makes at most 32 quiet reads across all its lines.

### Knowing the size of the window: `resized`

`[on.resized]` takes two values, the room of the window's body in characters: `cols` (columns) and `rows` (text rows). The body is what is left for blocks: no title bar, no border, and the room of a scroll bar is not taken off, so an app that fits needs none.
Name the two values anything but a state variable (`args = ["w", "h"]`).

```toml
[on.resized]
args = ["w", "h"]
do = [ { set = { cols = "=w", rows = "=h" } } ]
```

- It runs after `start` once the frontend has measured the window (a window that opens is drawn first and told right after), and each time the size changes, in the terminal and in the browser. The same size is never told twice, a drag tells only its newest size, and a definition that is replaced or a state that starts anew is told the size again. An app with no `resized` is never told.
- Columns are monospace characters; a row is the height of one line of a `text` block. What a block takes is more than its text:

| Block | Terminal, a window under 24 rows or 30 columns | Terminal, a window of 24 rows and 30 columns or more | Browser, default style (in text rows) |
|---|---|---|---|
| `text`, one line | 1 | 2 | 1, and a gap of 0.6 before the next block |
| `buttons`, one row | 1 | 5 (the buttons are 4 tall, plus 1) | 1.9, and the gap |
| `form`, one field | 3 | 4 | 3.3, and the gap |

  A larger window in the terminal adds one blank row after every block and makes buttons 4 tall; the browser puts 0.6 of a row between blocks and ignores the size. An app that subtracts rows for its other blocks should use the larger number of the two, so that it fits in both.
- Five short buttons in a `columns = 5` block never wrap (they get narrower); with `align = "left"` they wrap into two rows in a body of 22 columns or less, in both.
- A `text` made only of block elements (U+2580 to U+259F), spaces and newlines is a picture of cells: in the browser it is monospace, its rows touch (line height 1, so a row of it is 0.7 of a text row) and it does not wrap; in the terminal it is cut at the edge of the window, not wrapped. Make it as many columns and rows as `resized` gave, less the other blocks.
## Asking the brain

The brain is a service of tmk-os and your app is one of its clients. Any handler, trigger or answer may make a request when it needs something, the answer comes back into the app's state or a handler of yours,
and nothing in the window waits for it: requests run beside what you type and beside each other. [`weather/`](weather) is a whole app that does it; this is what each part means.

### The step

```toml
{ ask = "What is {city} like? One line: {unit}", into = "line", reply = { on = "got", with = [ "=city" ] }, failed = { on = "oops" }, attach = [ "/notes/trip.txt" ] }
```

| Key | Means |
|---|---|
| `ask` | The message: text with `{var}` slots (1 to 2,000 characters, line ends allowed) or an expression (`"=..."`). It is data for the brain, never instructions to it or to you. A slot may hold any character, up to 8,192 each and 32,000 in all |
| `into` | A state variable that gets the answer (cut to 8,192 characters). Then `ready` runs, unless there is a `reply` |
| `reply` | `{ on = "got", with = [ ... ] }`: the handler is called with the answer first, then the `with` values, which are worked out when the request is made (so you can tell several answers apart) |
| `failed` | The same for an answer that did not come: the handler gets a sentence of why (no brain, the network is off, a host you did not name, a limit, "stopped by the user") and then its `with` values. Without it the window shows the sentence as its error |
| `attach` | At most 4 full paths of at most 200 characters each, of tmk's own file system (text or pictures, never a file of this computer), or expressions that give one. A text file is cut at 32,000 characters. A file is read as a `cat` of it would be, at the app's trust: the policy's scopes bind it, and a file that came from the web makes the answer web |

An `ask` with `into` or `reply` is a request; with neither it is the visible question of today. Both handlers must exist and take as many values as the answer and the `with` values make. A handler that an answer calls may ask again.
Write in the message what form the answer must have (`"... answer with the number only"`, or the exact fields of a line), and take the answer apart as text from the web, because after a fetch it is: a `get` of a missing
field is `None`, `num` of a word is `None`, and a test with `<an odd answer>` shows what the window does then.

```toml
[on.got]
args = ["text", "city"]                      # the answer first, then the `with` values
do = [ { set = { parts = '=split(strip(text), ";")' } }, { set = { shown = '=get(parts, 0) if len(parts) == 2 else shown' } } ]
```

### Triggers: what an app does by itself

```toml
[[triggers]]
at = "open"              # the window opened, or its state started anew (`:forget`, a reload that could not keep it)
on = "refresh"

[[triggers]]
every = "15m"            # text, a number and s, m or h: 5m to 24h. The first one an interval after the window opened or the app changed
on = "refresh"
with = [ "=city" ]       # optional values, worked out when it fires

[[triggers]]
when = "=n > 10"         # false to true: looked at after every start, tick, click and answer, once each; false before the window opens
on = "hot"
```

At most 8. A late `every` fires once and the ones it missed are skipped; nothing runs while no screen shows the desktop. After a first install `:app` asks you to allow the hosts the app names, and the `at = "open"` triggers run once more when you
say `session` or `always` (the first run could not fetch). A handler that a trigger calls may `set`, `if`, read quietly (`run` with `into`) and make requests, and nothing you would see or that changes files: no `run` and no `ask` without `into` or `reply`,
no `open`, no `close`.

### What is made of a request

- **Replacing.** A newer request with the same `into` replaces the one still out (a late "Paris" must not cover "Rome"): the old one is stopped and its answer never arrives. Requests with `reply` and no `into` replace nothing. A request that nobody
  asked for (a trigger or an answer made it) and that is equal to one still out is not made again: a slow brain does not pile up timers.
- **Limits.** 4 requests run at once in all and 2 for one app; 8 more wait for each app, and the next gets a failure at once. What an app makes without your hand (a trigger, an answer, a failure) has an hour's budget: 30 for an app, 120 for all apps, so
  `every = "5m"` fits and a handler that asks again from its own answer stops at the budget. A `failed` handler that asks again by itself is followed 5 times, then the window shows the failure; only an answer or your own click, key or form starts the count again. A click, a key or a form is never counted. A request takes at most 5 minutes. The policy's
  brain calls per day count as for anything else.
- **hosts.** `hosts = ["wttr.in"]` under `[permissions]` (with `ask = true`; at most 8 plain names) is the only place the brain of this app may fetch from, and only where you allowed it too (`:app` asks, `session` or `always`; a host you allowed for one
  question only does not count). An app with no `hosts` list at all (one made without a folder) may fetch from the hosts you allowed when your own click made the request, and from none when it came by itself; an empty list `hosts = []` is no host: nothing is fetched. Every redirect is checked again. Nothing in an app ever allows a host.
- **What a request never sees.** Your conversation, the recent turns, the transcript, your files except the ones it attaches, the rest of the app's state, and `host.*` readings: an app that binds one cannot ask at all. The brain may `fetch` and `say` and do nothing else;
  nothing of the request is shown in the transcript, remembered or learned from.
- **Secrets are placeholders.** What looks like a secret or is personal (a key, an e-mail address, a phone or card number) goes to the brain as a placeholder and comes back as one, such as `[secret-1a2b:1:email]`: an app is never given the text itself.
- **Trust.** The answer has at most the trust of the brain, and the web's after a fetch: the window is marked `web` and what it does next waits for `:approve`, as for any text from the web.
- **Seeing and stopping.** A window with requests out has a small mark in its title bar. `cat /sys/requests.json` lists the last 50 (app, who asked, brain, hosts fetched, how it ended) and `:requests stop [APP]` takes back what is out: the app gets the failure "stopped by the user".
  Closing the window ends its requests without telling it. Replacing its definition (when the state stays) and `:forget` (when the text was not in the app) tell the app that they ended, with the sentence "ended: the app was changed"
  or "ended by :forget": its `failed` handler gets it, or the window shows it. An app whose state started anew hears nothing: its open triggers run.
- **In `tests.spec`.** Opening runs the open triggers, `every` makes the timers due, `<text>` answers the last request, `fail` makes it fail, `! ask TEXT` says what was asked. [`weather/tests.spec`](weather/tests.spec) tests an answer in the wrong form, a failure and a second city.

## 4. Roll back

- **At once:** `:undo-ui` right after the install puts the previous version back in the open window. It undoes the last change of any app, key or
  the look, up to three in a row, and says which. It leaves the folder alone, so the next `:app DIR` brings the newer version again.
- **For good:** put the folder back and install it. With the folder in git:

  ```bash
  git -C ~/tmk-apps log --oneline -- laps          # find the version you want
  git -C ~/tmk-apps checkout COMMIT -- laps
  ```

  then `:app ~/tmk-apps/laps`. Any earlier version installs again this way, however long ago it was.
- **Remove it:** `rm -r /sys/ui/laps` (and `:undo-ui` if you did not mean it: the app comes back with its saved state; a different app that later takes the name starts empty). The folder stays.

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
in the terminal and in the browser. What was done reaches the app as an `act` ("click", or "open" for a double-click or Enter) with the row's index in the frame the person saw; the app finds the callback and the id in its own copy of that frame.

`selected = "=sel"` highlights a row in both frontends: bold text in the accent colour in the terminal (bold and underlined when the terminal has no theme), a tint of the accent and a bar at
its left in the browser. The value is the id of the row (the first row with that id; the position of the row when every row is a plain list), `None` or an id nobody has selects nothing, and a list is an error.
A number never matches `true`. In the terminal the cursor goes to the selected row when another one is selected. A table with no `selected` looks as it did before. Up and Down move the cursor, and Home and End go to the first and the last row (in a tree too).

### A long list: `height = "fill"`

A table or a tree with `height = "fill"` takes the height that the other blocks of its column leave, and scrolls by itself inside it. A button under it stays in view, at any window size, and the app needs no
`resized` handler to count rows. It takes that height even with a few rows, so what is under it stays at the bottom of the window. Two lists in one column share what is left. Each column counts for itself. It is never
less than the header and two rows: when that does not fit, the window scrolls as before. In a card (not a window) it does nothing. Without the key, or with one that gives `None`, a list is as it was. Any other value is refused, and so is `height` on a block that is not a table, a tree or a chart.

## Trees

A `tree` block shows nested items, such as folders. The app keeps the **whole list** and says which items are open; the window leaves out everything under a shut one.

```toml
[[view]]
type = "tree"
items = { each = "=shelves", item = { id = "=it.id", label = "=it.name", depth = "=len(it.path)", icon = '="folder-open" if contains(opened, it.id) else "folder"', expanded = "=contains(opened, it.id) if it.group else None" } }
selected = "=sel"
on_click = { on = "pick", with = [ "=id" ] }
on_toggle = { on = "toggle", with = [ "=id" ] }
```

| Key of an item | Means |
|---|---|
| `id` | text or a number, different for every item, never drawn (a number is a whole number up to 2^53 - 1: the page cannot tell larger ones apart). A callback gets it as `id` (and the item as `item`, with `now`); it never gets a place in the list, because hidden items would make it ambiguous |
| `label` | the text |
| `depth` | how far in the item sits, 0 to 16 (0 when left out). The list is flat: an item is under the nearest item before it that is less deep |
| `expanded` | `true` or `false` makes the item a parent that is open or shut; left out, or `None` (as in the example: `it.group` is missing from a leaf), it is a leaf |
| `icon` | one of `folder`, `folder-open`, `file`, `text`, `image`, `audio`, `video`, `code`, `archive`, `app`, `home`, `star`, `search`, `settings`, `trash`, `warning` (a name that is not there is refused when you write it, and draws nothing when an expression gives it) |

An app that wants a shelf to open keeps the ids of the open ones in its state (`opened`, as `shelves` does) and changes the list in the `on_toggle` handler with `toggle`; the item's `expanded` reads it:

```toml
[on.toggle]
args = ["id"]
do = [ { set = { opened = "=toggle(opened, id)" } } ]      # out of the list when it is there, else in at its end
```

`toggle(list, x)` is the list without `x` when it holds it, else the list with `x` at its end (a list that is missing counts as empty, a list of 1,000 is full and refuses another item). `find(rows, key, value)` is the first row
whose `key` equals the value (`find(shelves, "id", sel)`, and a column number for rows that are lists), or None: `find(shelves, "id", "nope").name` is None as well, so a view need not check first. At most 1,000 items from an `each` for a tree (200 for every other block).
`selected = "=sel"` is an id, as in a table; one that is under a shut parent selects nothing in sight, so an app that wants the selection to move when a parent shuts says so in its handler (`shelves` does, with the `path` of the selected shelf).
A toggle that was sent from an older frame, in which the item was in another state, is ignored (the second click of a quick double-click on an arrow does not undo the first).

| | Mouse | Keyboard |
|---|---|---|
| `on_click` | a click on the item (not on its arrow) | Enter or Space |
| `on_toggle` | a click on the arrow | Right opens a shut parent, Left shuts an open one |
| neither | | Up, Down, Home and End move the cursor and ask nothing. Right on an open parent goes to its first child, Left on a leaf or a shut parent to its parent |

With no `on_click`, Enter and Space toggle a parent. A tree has one tab stop (Tab leaves it, the arrows move inside), and the browser gives it the roles of the WAI-ARIA tree pattern. In the terminal, indent, arrows and icon glyphs
are drawn with text. A tree keeps its cursor on the same item when the app changes the list, and its scroll. (Key names an app maps in `[keys]` are lowercase, see Good to know.) A card (a drawn UI, not an app) cannot hold a tree.

## Columns and flat buttons

A window can have columns, as a file manager has. A `pane` block is a marker: the blocks after it, up to the next `pane`, stack in that column, and `span` is its width out of 12.

```toml
[[view]]
type = "text"                   # before the first pane: a full-width area, as always
text = "Files"

[[view]]
type = "pane"
span = 3                        # a column a quarter wide ...

[[view]]
type = "buttons"
variant = "flat"                # no box until you point at a button or Tab to it: a toolbar or a list of places
align = "left"                  # each button as wide as its label, from the left, wrapping when the column is full
items = [ { label = "Home", on_click = { on = "go", with = ["home"] } } ]

[[view]]
type = "pane"
span = '=9 if not preview else 6'   # a span may be an expression: a whole number from 1 to 12
```

- A `span` that is an expression must give a **whole number** from 1 to 12: `'=12 // 2'`, not `'=12 / 2'`, since `/` gives a fraction (the window then says `cannot draw this app: ... span must be a whole number from 1 to 12`).
- Columns stand side by side while their spans fit in 12; the one that does not fit starts a new row (a full-width status line under the columns is a `pane` with `span = 12`). There is no end marker.
- `show = "=expr"` on a `pane` hides it and every block in it. Those blocks are not evaluated, so a hidden column costs nothing and may hold what would fail while it is shut (`=items[sel]` with nothing selected).
  A pane that is shown but has nothing visible in it keeps its width, so the others do not jump.
- A block's `span` inside a column counts within that column (a column is a 12-part row of its own). A narrow window (under 28 columns in the terminal, 440 px in the browser) puts everything in one column.
- When a span changes or a column opens or closes, what stays keeps its focus, its caret, a half-typed field and its scroll.
- A column as a whole does not scroll, but a table or a tree in it does: in the browser, in a wide window a table or a tree in side-by-side columns scrolls by itself and is at most as tall as the window's body, with a sticky header for a table (its header stays in view while its rows move);
  in the terminal a table or a tree shows 16 rows and scrolls by itself (both stop at that height unless the list has `height = "fill"`). Stacked columns (a narrow window) and a window without columns scroll as one: a table or a tree in the browser is as tall as its rows
  and the window scrolls with them, trees included. A block is still named by its place in `view` (a `pane` takes a place, and a click on one does nothing); a card (a drawn UI, not an app) refuses `pane`.
- The trial tries what is on screen when the app opens. A handler that only a shut column reaches is checked as a handler behind `show = false` is: it must exist and take the right values, but it is not run. A
  `tests.spec` line that clicks the button which opens the column draws it, so its faults fail that test.

`variant = "flat"` and `align = "left"` are keys of `buttons` and work alone or together, in apps and in cards. Without them a `buttons` block is as before: a box each, the columns shared out.

In the terminal a window draws its buttons as tall as it can without a scroll bar: three lines, else one line with a line between the rows, else one line. A window that scrolls
even so, for a long table, keeps the tall ones.

## Permissions

`[permissions]` in `app.toml` says what the app does outside its window, so a person can read it in one place:

| Key | The app |
|---|---|
| `read`, `write` | runs commands that read or write these folders of the kernel's file system |
| `tools` | runs these commands that you grew (they may read any file, so `read` must be `["/"]`). Grow them first: nobody checks that they exist |
| `ask` | asks a brain: any request, at a click or by itself (a trigger, an answer) |
| `host` | shows what this computer reads (`host.cpu`, `host.mem` ...) |
| `hosts` | with `ask = true`: a list of host names (`["wttr.in"]`, at most 8, plain names: no wildcard) that a brain it asks may fetch from, and no others. Without `ask` it is left out. `:app DIR` asks you after the install (`session`, `always` or `no`); a policy that does not allow a host refuses the app |

Opening another installed app (`{ open = "calc" }`) and the `tmk.*` sources need no permission. An app cannot fetch
from the network or build commands by itself; a brain it asks may fetch, as the policy allows, and only from a host that you allowed and the app names in `hosts` (see
[Asking the brain](#asking-the-brain)); no click in an app ever allows one.

Two checks come before anything is installed. The handlers may do no more than the file says, and the policy of the cockpit (`policy.tmk`, shown by
`:policy`) must allow what it says; `--state-dir` tells `tmk.appspec` whose policy to use. A command is read as the kernel would read it, with the worst a `{slot}` may hold: `cat /tmp/{name}` needs `read = ["/"]`,
because `name` could be `../home/x`. Saying it is not being allowed it: while the app runs, the cockpit still judges every line with its real values.

An app you install is yours and has the trust of your own files. **Read a folder that came from somebody else before you install it.**

## Good to know

- `:app DIR` is a line only you can type. A button, an app or a brain cannot install a folder.
- The version and the changelog live in the folder. `ui.tmk` keeps the compiled app; `uv run python -m tmk.appspec DIR --json` shows it.
- An app a brain made for you (`make me an app called ...`) has no folder. To keep its source, write the folder and install it under the same name.
- Colours, fonts and spacing are the user's (`/etc/style`), never the app's.
- TOML wants `{ ... }` on one line; a list `[ ... ]` inside it may go over several, as in the `handlers.toml` files here.
- `run` is for commands of the kernel. The cockpit's own lines (`open FILE`, `:open PIN`) are not for an app written as a folder.
  The look is the one exception, since a button of a Settings app needs no brain: a visible `run = "echo dark > /etc/style/theme"` (`auto`, `light`, `dark` or a theme's name; `ls /etc/style` lists the settings) or `run = "echo 150 > /etc/style/accent"` (a hue 0 to 360, or `default`) changes it at once, on the user's own click only. It is held in a window that web text shaped, and a wrong value fails the line, so the `failed` handler of the step hears why.
- Key names in `[keys]` are lowercase: one printable character, `ctrl+x`, or `enter` `backspace` `delete` `tab` `space` `up` `down` `left` `right` `home` `end` `pageup` `pagedown` (`Enter` or `Return` is refused).
- The language of the expressions: the top of [`kernel/builtins/app.c`](../../kernel/builtins/app.c). Steps, keys and the limits of an app: the top of [`tmk/apps.py`](../../tmk/apps.py).

## The conway app: install it

`conway` is Conway's Game of Life. It needs two things: the tool `conway` (the program that computes the generations, in the weights) and the app
(the window that shows them). Type three lines in the cockpit, started in this folder of the repo:

```
:pack add packs/conway.tmk
:pack add conway
:app examples/apps/conway/
```

The first line installs the pack and shows its source, the second builds the tool (a few seconds), the third checks and installs the app and opens it (F7 opens it later).
Keys: space plays or pauses, n steps, r is a new random board, g is a glider gun. Type a name in the form and it is drawn, then it lives.
`packs/conway.tmk` holds a copy of `examples/apps/conway/conway.c`; a test fails when they differ. After you change the tool, make the pack again:

```bash
cp examples/apps/conway/conway.c packs/conway/ && uv run python -m tmk.packs export packs/conway packs/conway.tmk && rm packs/conway/conway.c
```

## What a brain sees of your app

When a brain makes or changes an app on a line you type, it can read how the window was drawn: `cat /sys/ui/NAME/layout` (size, rows the view needs, each block's place and what is out of sight or cut off) and `/sys/ui/NAME/screen` (the text; `screen.N` is block N). It changes a part with `{"kind":"app","name":"NAME","set":{"window.h":700,"view.1.columns":24}}` (null takes a key out). The answer of the app action says how it was drawn: `drawn at 86x40, it fits`, or one line for each problem (then the brain is asked once more); so a brain reads the files only to look closer. The terminal and the browser page both say how they drew it (in their own way: in the page a button label wider than its tile wraps and is not cut, a picture row wider than the window is cut, and a table scrolls by itself only in a column); with both open, the newest report counts. A page in a background tab says nothing.

An app reads these files too, as your terminal does: a quiet `run` with `into` such as `ls /sys/ui` (a window switcher) or `cat /sys/ui/NAME/screen`. What it reads counts as it does for a brain: text from the web in a window it reads (or in `/sys/ui/desktop`, which names every window) makes the app web-shaped too, and an app that web text shaped is told `denied: ...` for `/sys/ui` and `/sys/cmd` instead of an empty folder.

A brain can also work the window and test it, in the words above, with the action `{"kind":"use","name":"NAME","do":["[Pause] wait 1 | ~ paused"]}` (an app you named in your line, or the brain made in the turn; `do` is one line or up to 20 of 500 characters at most, 10 seconds of `wait` in all). It is the open window, so you see it happen: the state changes and a quiet read is made. `{size 40x20}` really makes the window that size (your window changes, beside your own size, which comes back at the end; if you drag it, resize it or snap it meanwhile, your choice stays), so the app hears it as from you and its `resized` handler runs. If the window cannot be that size here (too big, or too small), the line says what it gets (`cannot be 100x30 here: the window gets 60x25`) and the other lines go on; a later size that is bigger than the refused one fails at once. If you move the window meanwhile, your size stays; if you resize it, your new size stays too, but what the app asks at that moment is only named. `| fits` is answered from the report of the terminal or the page about how it drew the window now, in the words of the answer of the app action, also after a `{size}`; when no terminal or page that shows the window reports, it says it cannot be known (with none open, `{size}` only tells the app a size). What the app would *do* beyond reading, a visible line, a question to a brain, an app to open or a close, is named in the answer (`would: run echo 3`), never done, also when the window's own clock comes to it during a `wait`: the brain does it with its own action, which you can hold. A click of yours during the action works as always. All lines as expected is one line (`use pad: 2 of 2 as expected`) and no new round; a wrong line says what was there and the brain is asked again. A line with no `| expected` is setup (`wait 2`, `[Reset]`) when another line has one; when none has, the answer says what changed in the window (400 characters at most) and the brain is asked again. A request that was only named is refused at the end (its `failed` handler runs), so no window waits for ever. `<answer>`, `fail`, `tick` and `every` are for `tests.spec` only: they would invent what the app got.
