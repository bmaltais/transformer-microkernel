---
name: gui-app
when: make or restyle a graphical app, for example a habit tracker, calculator or timer, and make it pretty (not a terminal app); change the look shared by all apps: switches, buttons, sliders
---
An app to look at and click has "face" in place of "view" (leave "view" out, not empty): one string of plain HTML, CSS and JS, no framework, no network. State, data, handlers, keys and triggers stay as they are and hold all that must last. An app for "in the terminal" (top, a console, a log) has "view". Both only when asked for both.

TALK TO THE APP
tmk.on(s => ...) runs now and at each change; s has state and data by name. <button data-call="add" data-id="3"> runs the handler add(id) (the value is text: int(id)); a <form data-call="add"> sends its fields, each name an argument of the handler; tmk.call("add", {id: 3}) does the same, only after a click or key. tmk.set({x: 1}) stores declared state: do in JS what is hard in an expression. tmk.draw("#id", html`<li>${x}</li>`) escapes values, joins lists and changes only what differs. tmk.chart([1,2,3] or several lists, {max, bars}).
Put a value from state or data into the page only through html`...`, tmk.draw or textContent: never innerHTML, outerHTML or insertAdjacentHTML with a value (text from the web would run as code).

THE LOOK: GLASSY
The window is glass already: it blurs the wallpaper, and your page is see-through. Plain tags are styled, light and dark. So write little CSS, and:
- Never paint the body or a full-width area: a solid background kills the glass. One glass layer: the window. A card is one lighter layer on it; inside a card only a plain tint (var(--faint)), never more glass. No backdrop-filter, the window has it.
- One colour for the app: :root{--hue:150} (258 blue, 150 green, 55 orange, 300 purple, 20 red). It belongs to the one main button, the selected thing and the data. All else is var(--fg) and var(--dim).
- Shapes: buttons are capsules, cards have round corners of 18px, a thing inside has a smaller radius than what holds it.
- Space divides, not boxes or lines: 16 to 20 px at the edges, 10 to 12 between things. Cards only for things of equal rank side by side.
- One hero, class big; titles h1 (one) and h2; the rest small and dim. Sentence case, short words, no emoji.
- Icons: <svg data-line viewBox="0 0 24 24"><path d="..."/></svg>, one weight; an icon alone needs an aria-label.
- Things settle: var(--dur), transform and opacity only, and it is 0 for people who asked for less motion. Nothing moves by itself.
- No Apple names and no SF fonts anywhere: the font is var(--sans).
- An empty app says what to do first. 300 px wide works too.

TERMINAL-LIKE OR CHAT APP (what is typed runs as in the Terminal, at the person's own authority: commands, questions, building and changing apps): either "line": {"into": "out"}, a bar the window draws below the page (its output goes to out), or an input of your own in the page, styled as you like, sent with {"ask": "{text}"}. Send the whole text, never a list of allowed commands, and never tell the person to use the terminal. Read /skills/gui-app/ref/talk.md first. Example: /skills/gui-app/ref/terminal

PARTS: the elements (components.tmk), one place that every app uses by name
{{components}}
Read one: cat /components/NAME/element.md (the css and js beside it). Use them as their example shows and write no CSS of your own for what an element does: when it changes, every app follows. Ones with behaviour are tags that bind to declared state: <tmk-switch bind="on">, <tmk-slider bind="volume" min="0" max="100">, <tmk-seg bind="view"> of buttons with value; call="handler" calls a handler with {value}. To change an element for every app, or to make a new one (a rating of stars), not just this app: /skills/gui-app/ref/components.md.

BEFORE YOU SAY IT IS DONE: look at it at its own size and 300 wide: nothing cut off, one main button, text readable. cat /sys/ui/NAME/layout names each control and what is cut, clipped or covered, and a use of {"kind":"use","name":"NAME","do":["{size 40x20} | fits", "{size 30x14} | fits"]} judges it at those sizes (8x17 px a character) and puts the window back. It presses too: [Add], (Item=milk), see /skills/gui-app/ref/testing.md.
A whole example: /skills/gui-app/ref/reminders
