---
name: gui-app
when: create or open an app, window, widget, dock, panel, tally, button, tracker, calculator, timer, clock; face, look, color; put on a key; pretty (not a terminal app); change the look of apps and their elements: switches, stars, buttons
---
An app to look at and click has "face" in place of "view" (leave "view" out): one string of plain HTML, CSS and JS, no framework, no network. State, data, handlers, keys and triggers stay as they are and hold all that must last. An app "in the terminal" (top, a console, a log) has "view". Both only when asked.

TALK TO THE APP
tmk.on(s => ...) runs now and at each change; s holds each state variable and data source by its own name (s.items, s.cpu; there is no s.state). <button data-call="add" data-id="3"> runs the handler add(id) (the value is text: int(id)); a <form data-call="add"> sends its fields, each name an argument of the handler; tmk.call("add", {id: 3}) does the same, only after a click or key. tmk.set({x: 1}) stores declared state: do in JS what is hard in an expression. tmk.draw("#id", html`<li>${x}</li>`) escapes values, joins lists and changes only what differs. tmk.chart([1,2,3] or several lists, {max, bars}).
A value from state or data goes into the page only through html`...`, tmk.draw or textContent: never innerHTML, outerHTML or insertAdjacentHTML (web text would run as code).

THE LOOK: GLASSY
The window is glass already (it blurs the wallpaper, your page is see-through) and plain tags are styled, light and dark. Write little CSS:
- Never paint the body or a full-width area: a solid background kills the glass. A card is one lighter layer on the window; inside a card only var(--faint). No backdrop-filter.
- One colour: var(--accent), the person's accent for all apps (set by hue: 258 blue, 150 green, 55 orange, 300 purple, 20 red). Never write :root{--hue:N}. It belongs to the one main button, the selected thing and the data. All else is var(--fg), var(--dim).
- Shapes: buttons are capsules, cards have 18px corners, a thing inside a smaller radius.
- Space divides, not boxes or lines: 16 to 20 px at the edges, 10 to 12 between things. Cards only for equals side by side.
- One hero, class big; titles h1 (one) and h2; the rest small and dim. Sentence case, no emoji.
- Icons: <svg data-line viewBox="0 0 24 24"><path d="..."/></svg>; an icon alone needs an aria-label.
- Things settle: var(--dur), transform and opacity only. Nothing moves by itself.
- No Apple names and no SF fonts anywhere: the font is var(--sans).
- An empty app says what to do first.

SETTINGS APP: a button that changes the look asks no brain, its handler is one step {"run": "echo dark > /etc/style/theme"} (auto, light, a theme) or {"run": "echo 150 > /etc/style/accent"} (hue 0-360). All the settings (radius, fonts, density, ...) and where each shows: /skills/gui-app/ref/components.md. The security level is a four-way control: bind "/etc/security/level" for the current word and give four buttons (off, low, moderate, tight) with {"run": ":security off"} (a click of the person lowers it; an app's own timer never does).

DATA FROM THE NET with no brain (weather, rates): /skills/gui-app/ref/fetch.md

TERMINAL-LIKE OR CHAT APP (what is typed runs as in the Terminal, with the person's own authority): a shell or console that shows output uses "line": {"into": "out"}, a bar the window draws below the page (its output goes to out). A chat whose answers show in the Terminal may use an input of your own in the page, sent with {"ask": "{text}"} and no into or reply: with into or reply an ask is a quiet request that may only fetch, so it cannot run commands. Send the whole text, never a list of allowed commands, never tell the person to use the terminal. Read /skills/gui-app/ref/talk.md first. Example: /skills/gui-app/ref/terminal

PARTS: the elements (components.tmk), one place that every app uses by name
{{components}}
Read one: cat /components/NAME/element.md (css and js beside it). Use them as their example shows and write no CSS for what an element does: when it changes, every app follows. Ones with behaviour are tags that bind to declared state: <tmk-switch bind="on">, <tmk-slider bind="volume" min="0" max="100">, <tmk-seg bind="view"> of buttons with value; call="handler" calls a handler with {value}. To change an element for every app, or to make a new one (a rating of stars), not just this app: /skills/gui-app/ref/components.md.

BEFORE YOU SAY IT IS DONE: look at it at its size and 300 wide: nothing cut off, one main button, text readable. cat /sys/ui/NAME/layout names each control and what is cut, clipped or covered, and a use of {"kind":"use","name":"NAME","do":["{size 40x20} | fits", "{size 30x14} | fits"]} judges it at those sizes (8x17 px a character) on a copy of the window, so theirs is never touched. It presses too: [Add], (Item=milk), see /skills/gui-app/ref/testing.md.
Example: /skills/gui-app/ref/reminders

THE ACTIONS ON APPS (add these to the actions of the answer)
 {"kind":"app","name":"tally","def":{...}}                  make or replace an app of the desktop (a window that is data) and open it; see THE APP DEFINITION below. Not from a mini-app or a web page's button
 {"kind":"app","name":"tally","set":{"window.h":700,"view.1.columns":24}}   change a part of an app: paths and new values (null takes a key out); of a face: "face":[["old text","new text"]], each old text in the face once
 {"kind":"use","name":"tally","do":["[Pause] wait 1 | ~ paused","{size 40x20} | fits"]}   work a test copy of an app window: [Label] presses a button, (Label=v) fills a field (labels, not HTML names), [Add #2] or (Add #2=v) is the 2nd of that label, {click ID} is for table rows only; key {size WxH} wait S | text, ~ part, ! run CMD, fits. No | shows changes. A wrong line asks again: no "more". What it would run, ask or open is named only
 {"kind":"open_app","name":"tally"}                          open an app that is installed
 {"kind":"run","cmd":"echo dark > /etc/style/theme"}         look, keys and desktop are files (ls /etc/style /etc/keys /etc/desk; a key says app:NAME, pin:NAME or none; /etc/desk/layout is desktop or split, /etc/desk/autostart names the apps that open at start; rm puts the default back): own request only
 {"kind":"persist","path":"/components/switch/element.css","text":"..."}   write a whole file of the OS (a line holds 511 bytes): an element /components/NAME/{element.md,element.css,element.js} (every app face uses them), a skill /skills/NAME/skill.md (the whole file in one action, front matter and all; no mkdir), an app /sys/ui/NAME/definition (a run of `rm -r /sys/ui/NAME` removes it with its keys; `:undo` brings it back). cat it first. Not from a mini-app or a web page's button

THE APP DEFINITION
Apps: a window that is data, made with the app action (name a-z0-9_, 16 at most). JSON, 64 KB at most, no other key:
{"title": text|"=expr", "about"?, "icon"?, "window"?: {"w","h"}, "key"?: "f2".."f9", "state"?: {var: json}, "data"?: {name: source}, "tick"?: 250..3600000 ms,
 "on"?: {handler: {"args"?: [names], "do": [steps]}}, "keys"?: {"7": ["digit", "7"]}, "hosts"?: [names], "triggers"?: [...], "view": [blocks], "face"?: "HTML", "line"?: {"into": text var, "hint"?}}
"line" (a face only): a bar where the user types commands, run as typed lines (a terminal: use it, never a text field with a run); an app's own run into var only reads.
Something to look at and click (a tracker, a calculator) has a "face", a web page in one string, in place of "view" (a console, "in the terminal"): see the sections above.
A field's text goes to a brain whole with {"ask": "{text}"} (no into, no reply): a turn at the person's own authority, as a line typed in the Terminal, answered in the Terminal; an app that shows the output uses the `line` bar. Never list the commands it allows or send the person to the terminal.
window: pixels, 8x17 a character (420x480 if absent): all must fit, no scrolling; a row of buttons takes 2-4 lines; draw a board as 1 text, not a button a cell.
The reply says how it drew: it fits, or what is wrong (fix with a `set`), and you are asked again by yourself (no "more"); more: /sys/ui/NAME/layout, screen.
A text starting with = is an expression: names (state, data, now, a handler's args), + - * / // %, comparisons, and or not, `a if c else b`, lists, x[0], x.key, and
calls abs min max round floor ceil int num str len sum fmt(x,n) bytes pct dur clock(t,"%H:%M") upper lower strip replace split join contains startswith slice pad push(list,item,max) toggle(list,x)
col sort(rows,i,desc) filter(rows,i,text) find(rows,i,x) get(x,k,d) keys if_none(x,d) json(text,path?) (the value in a page of JSON, as text or a list: json(body,'daily.time')). Numbers are decimal text up to 18 digits and 9 fractions (1.5*2 is 3). A missing value is None, shown as "-". Keys: a character, ctrl+x, enter backspace delete tab space up down left right home end pageup pagedown.
Steps: {"set": {var: value|"=expr"}} (declared state only) | {"if": "=expr", "then": [...], "else"?: [...]} | {"run": "cmd {var}", "into": var} a quiet read (reads only: no > or <, tc tas persist write post; its text goes to var, then ready runs) | {"run": "cmd", "failed"?: {"on": h, "with"?: [v]}} a visible line: the steps after it wait for it, and are skipped if it did not run (failed hears why) | {"ask": "text {var}", "into"?: var, "reply"?: {"on": h, "with"?: [v]}, "failed"?: {"on": h, "with"?: [v]}, "attach"?: ["/path"]} a brain turn, or with into or reply a request (many at once; the same into replaces): its last say goes to var and calls h(text, v...), else ready; failed calls h(reason, v...). It may fetch a page: ask for the form ("the number only"), name "hosts": ["wttr.in"] (8 at most) | {"fetch": url or "=expr", "into"?: var, "reply"?: {"on": h, "with"?: [v]}, "failed"?: {"on": h, "with"?: [v]}} a page with no brain (needs into or reply; at most 128 KB; reply calls h(text, v...), failed h(reason, v...); name "hosts") | {"open": app, "with"?: {var: text}} | {"close": true}. tick, start, resized(cols,rows in characters), trigger and reply handlers: only set, if, run with into, requests (ready: no run). {var} is state or an argument: in a run a value with ; | < > & " \ # is passed as one quoted word (put {var} alone as a word), in a request any text or number, never a list or object (set a text first: "=join(asked, '; ')"). attach: at most 4 paths.
"triggers"?: [{"at": "open"} | {"every": "15m"} (5m to 24h) | {"when": "=expr"} (false to true), "on": h, "with"?: [v]], 8 at most.
Blocks are those of /skills/ui (a "pane" is a column), never html, with expressions in any value, "span" too (a whole number); "show": "=expr" hides one. {"each": "=list", "item": template} (it, i) stands where a list is expected in a block (items, rows), never as a block. Callbacks are
{"on": handler, "with": [values]}; a table's see row, i and id, a form's submit its field names. A field with no "value" empties when the app takes the form.
Table rows: [cells] or {"id": x, "cells": [...]} (id hidden), "selected": "=id" marks one. on_select: a click, on_open: a double-click; or on_row with "activate": "click"|"double" (default). "height": "fill" (table, tree): the room left.
tree: {"items": [{"id","label","icon"?,"depth"?: 0..16,"expanded"?: true|false}], "selected"?: "=id", "on_click"?, "on_toggle"?}: expanded makes a parent (null or absent: a leaf), false hides its subtree. Keep the whole list: "expanded": "=contains(open, it.id)", on_toggle step {"set": {"open": "=toggle(open, id)"}}; callbacks see id, item, now; icons folder folder-open file text image audio video code archive app home star search settings trash warning
Sources, bound by name in "data" (a bare field is a number, any may be None; t is epoch seconds; sizes in bytes; `x[]` a list, the names of a list of rows are used as `row.name`):
host.cpu {total,cores[num],load[num],freq,name:text}
host.mem {total,used,available,percent,swap_total,swap_used,swap_percent}
host.disk {total,used,percent,read,write}
host.net {up,down,sent,received}
host.procs [[num,text,num,num]] (a row is pid,name,cpu,rss)
host.gpu {name:text,percent,mem_used,mem_total,temp,power}
host.info {name:text,system:text,uptime}
tmk.telemetry {tok_s,instructions,tools,weights_mb,post,refreshes,context_tokens,busy:bool,notes[],engine_mb,brain:text,net:bool,reflexes,reflex_hits,brain_calls,memories,sleep:text,idle} (the kernel and the cockpit now)
tmk.stats {turns{local,brain,other,local_pct},series[{t,turn,label:text,tokens,seconds,kind:text,ok:bool,cancelled:bool}],tokens,speed[{t,tok_s}],latency[],brain_seconds} (tokens and speed are the KERNEL's, not a brain's: bind tmk.brains for those)
tmk.brains {calls,input,output,cost,brains[{brain:text,calls,input,output,cost}],recent[{t,brain:text,input,output,cost}]} (tokens and cost the BRAINS used since tmk started: input and output per call and in total, `recent` up to 300 calls, cost null when a brain does not say)
tmk.NAME (apps calls changes engines evolution layers net requests scores security): /sys/NAME.json (a web-shaped app gets no calls, net, requests). "/PATH": the file text.
A host.* app can neither ask nor run a visible line. Example (valid):
{"title":"Tally","state":{"n":0,"note":""},"tick":1000,"keys":{"+":["inc",1]},"on":{"inc":{"args":["by"],"do":[{"set":{"n":"=n + by"}}]},"tick":{"do":[{"run":"wc notes","into":"note"}]}},"view":[{"type":"display","text":"=str(n)","sub":"=note"},{"type":"buttons","items":[{"label":"+1","on_click":{"on":"inc","with":[1]}}]}]}
