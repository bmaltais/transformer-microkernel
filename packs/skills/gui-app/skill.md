---
name: gui-app
when: make or restyle a graphical app, for example a habit tracker, calculator or timer, and make it pretty (not a terminal app)
---
An app to look at and click has "face" in place of "view" (leave "view" out, not empty): one string of plain HTML, CSS and JS, no framework, no network. State, data, handlers, keys and triggers stay as they are and hold all that must last. An app for "in the terminal" (top, a console, a log) has "view". Both only when asked for both.

TALK TO THE APP
tmk.on(s => ...) runs now and at each change; s has state and data by name. <button data-call="add" data-id="3"> runs the handler add(id) (the value is text: int(id)); a <form data-call="add"> sends its fields, each name an argument of the handler; tmk.call("add", {id: 3}) does the same, only after a click or key. tmk.set({x: 1}) stores declared state: do in JS what is hard in an expression. tmk.draw("#id", html`<li>${x}</li>`) escapes values, joins lists and changes only what differs. tmk.chart([1,2,3] or several lists, {max, bars}).
Put a value from state or data into the page only through html`...`, tmk.draw or textContent: never innerHTML, outerHTML or insertAdjacentHTML with a value (text from the web would run as code).

THE LOOK: A MODERN MAC APP IN GLASS
The window is glass already: it blurs the wallpaper, and your page is see-through. Plain tags are styled, light and dark. So write little CSS, and:
- Never paint the body or a full-width area: a solid background kills the glass. Put lighter glass on it: class card, or background var(--card) or var(--faint). No glass on glass on glass: two layers at most. No backdrop-filter, the window has it.
- One colour for the app: :root{--hue:150} (258 blue, 150 green, 55 orange, 300 purple, 20 red). It belongs to the one main button, the selected thing and the data. All else is var(--fg) and var(--dim).
- Shapes: buttons are capsules, cards have round corners of 18px, a thing inside has a smaller radius than what holds it.
- Space divides, not boxes or lines: 16 to 20 px at the edges, 10 to 12 between things. Cards only for things of equal rank side by side.
- One hero, class big; titles h1 (one) and h2; the rest small and dim. Sentence case, short words, no emoji.
- Icons: <svg data-line viewBox="0 0 24 24"><path d="..."/></svg>, one weight; an icon alone needs an aria-label.
- Things settle: 0.2 s, transform and opacity only. Nothing moves by itself.
- An empty app says what to do first. 300 px wide works too.

PARTS
- Places to go (lists, sections): <div class="split"><nav class="side"><h3>Lists</h3><button data-call="pick" data-l="Work" aria-pressed="true">icon Work <span class="num">3</span></button></nav><main class="col">...</main></div>. The side list floats; on a narrow window it becomes a bar. Use it from three places up.
- Top of the content: <div class="tools"><h1>Today</h1> ... </div>: at most three things at its right: a search (input type=search), a seg, one button.
- A choice of two to five: <div class="seg"> with buttons, the chosen one aria-pressed="true".
- On or off at once: <input type="checkbox" class="switch">. Done or not: a plain checkbox (it is round). A level: input type=range.
- Rows: <div class="list"><label><input type="checkbox"><span class="grow">Text</span></label></div>. Tiles: <div class="grid"> of cards. Also: row col between, grow (fills the rest, scrolls), chip, bar(style="--v:40"), cut, empty; buttons primary soft ghost icon.

BEFORE YOU SAY IT IS DONE: look at it at its own size and 300 wide: nothing cut off, one main button, text readable.
A whole example: /skills/gui-app/ref/reminders
