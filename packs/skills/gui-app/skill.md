---
name: gui-app
when: make or restyle a graphical app, for example a habit tracker, calculator or timer, and make it pretty (not a terminal app); change the look shared by all apps: switches, buttons, sliders
---
An app to look at and click has "face" in place of "view" (leave "view" out): one string of plain HTML, CSS and JS, no framework, no network. State, data, handlers, keys and triggers stay as they are and hold all that must last. An app "in the terminal" (top, a console, a log) has "view". Both only when asked.

TALK TO THE APP
tmk.on(s => ...) runs now and at each change; s has state and data. <button data-call="add" data-id="3"> runs the handler add(id) (the value is text: int(id)); a <form data-call="add"> sends its fields, each name an argument of the handler; tmk.call("add", {id: 3}) does the same, only after a click or key. tmk.set({x: 1}) stores declared state: do in JS what is hard in an expression. tmk.draw("#id", html`<li>${x}</li>`) escapes values, joins lists and changes only what differs. tmk.chart([1,2,3] or several lists, {max, bars}).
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

SETTINGS APP: a button that changes the look asks no brain, its handler is one step {"run": "echo dark > /etc/style/theme"} (auto, light, dark, or a theme name; ls /etc/style lists the settings) or {"run": "echo 150 > /etc/style/accent"} (hue 0-360, or default). The person's click runs it at once; a wrong value fails the step, so give it a "failed" handler.

TERMINAL-LIKE OR CHAT APP (what is typed runs as in the Terminal, at the person's own authority: commands, questions, building and changing apps): either "line": {"into": "out"}, a bar the window draws below the page (its output goes to out), or an input of your own in the page, styled as you like, sent with {"ask": "{text}"}. Send the whole text, never a list of allowed commands, never tell the person to use the terminal. Read /skills/gui-app/ref/talk.md first. Example: /skills/gui-app/ref/terminal

PARTS: the elements (components.tmk), one place that every app uses by name
{{components}}
Read one: cat /components/NAME/element.md (css and js beside it). Use them as their example shows and write no CSS for what an element does: when it changes, every app follows. Ones with behaviour are tags that bind to declared state: <tmk-switch bind="on">, <tmk-slider bind="volume" min="0" max="100">, <tmk-seg bind="view"> of buttons with value; call="handler" calls a handler with {value}. To change an element for every app, or to make a new one (a rating of stars), not just this app: /skills/gui-app/ref/components.md.

BEFORE YOU SAY IT IS DONE: look at it at its size and 300 wide: nothing cut off, one main button, text readable. cat /sys/ui/NAME/layout names each control and what is cut, clipped or covered, and a use of {"kind":"use","name":"NAME","do":["{size 40x20} | fits", "{size 30x14} | fits"]} judges it at those sizes (8x17 px a character) and puts the window back. It presses too: [Add], (Item=milk), see /skills/gui-app/ref/testing.md.
Example: /skills/gui-app/ref/reminders
