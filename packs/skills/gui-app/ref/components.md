CHANGE OR MAKE AN ELEMENT FOR EVERY APP (files of the OS; not from a mini-app or a web page's button)

An element is the files /components/NAME/element.md (front matter `name`, `use` of at most 1000 characters, then an example), element.css and, for behaviour, element.js. Read them first: cat /components/NAME/element.css.

- Change or make one: write the whole file with the persist action, {"kind":"persist","path":"/components/switch/element.css","text":"..."} (a line holds only 511 bytes). A new element: write element.md first, then element.css (and element.js). The first write of a shipped element makes it the user's own version; every face is drawn again with it. Prefer the one number that carries the size.
- Turn one off: {"kind":"run","cmd":"touch /components/NAME/off"}, on again: rm /components/NAME/off. rm -r /components/NAME deletes your own element (a shipped one goes off).
- The accent colour of every app is not an element edit: it is one hue, {"run": "echo 150 > /etc/style/accent"} in a button's handler or the person's line (default gives it back). It wins over an app that pins its own --hue; an edit of --hue in tokens does not.
- Size: 64 KB an element, 512 KB all together. To undo: the user types :undo.
- Then use it by name in the app that asked (an app action with small face edits) and do not copy its CSS into the app.

THE RULES OF THE CODE (it runs in every app, so it is checked)
- css: no url(, src:, image(, image-set, @import, no < and no backslash. Draw with borders, gradients, shadows and clip-path. Read only the tokens (var(--accent), var(--fg), var(--dim), var(--faint), var(--line), var(--raise), var(--r), var(--dur)...), never a fixed colour, so a theme change reaches it. Selectors: the tag (tmk-NAME) and its parts, or a class; put :focus-visible and hover and pressed states in.
- js: no </ and no <!--. It runs once in a script of its own in every face; if it throws only that element is lost.
- Never Apple names or SF fonts. Respect reduced motion by using var(--dur) for every transition.

AN ELEMENT WITH BEHAVIOUR is a custom tag in the light DOM, made with tmk.define(NAME, class extends tmk.Element {...}); its tag is tmk-NAME.
- this.bound is the bind="x" attribute; this.value is the declared state x (or what put() stored when there is no bind); this.put(v) stores v in x (and calls the handler of call="h" with {value:v}).
- init() runs once when the tag is first in the page: add listeners there. sync() runs at every change of state and after the app draws: only set what differs (this.attr("aria-checked", "true") does). Never rebuild children in sync. If init makes children, set this.keepKids = true there: when the app draws, they stay.
- Give it role and tabindex and keys (arrows, Space, Enter) so it works without a mouse.
Example, a rating of stars (css and js to write as files; the app uses <tmk-rating bind="stars"></tmk-rating> and declares state stars: 0):
  css: tmk-rating{display:inline-flex;gap:2px;font-size:22px;line-height:1}tmk-rating>span{cursor:pointer;color:var(--faint);transition:color var(--dur)}tmk-rating>span.on{color:var(--accent)}
  js:  tmk.define("rating", class extends tmk.Element { init() { this.keepKids = true; for (let i = 1; i <= 5; i++) { const s = document.createElement("span"); s.textContent = "★"; s.dataset.n = i; this.append(s); } this.addEventListener("click", e => { const n = +e.target.dataset.n; if (n) this.put(n === this.value ? 0 : n); }); } sync() { this.attr("role", "img"); this.attr("aria-label", (+this.value || 0) + " of 5"); [...this.children].forEach((s, i) => s.classList.toggle("on", i < (+this.value || 0))); } });

THE LOOK: one file per setting, /etc/style/KEY. echo VALUE > /etc/style/KEY sets it, echo default (or rm) puts it back, ls lists them, :undo goes back. The page redraws at once; a face is an app's own page.
Setting (values, default)       desktop page                              faces                                      terminal
theme (auto, light, dark, a name)   colours, light or dark                    light or dark                              colours
accent (hue 0-360)              accent colour                             accent colour (wins over a face's --hue)   -
font-mono, font-sans (a family) fonts (a mono alone sets the sans too)    fonts                                      -
radius (0-24, 18)               corners of windows and of what is in them corners of cards and fields (a face that sets its own :root{--r:..} keeps it)   -
title (24-48, 34)               height of the title bar                   -                                          -
shadow (0-3, 2)                 shadow of windows                         -                                          -
opacity (0.6-1, 1)              glass of windows: lower shows more wallpaper   -                                     -
buttons (right, left)           side of the title bar buttons             -                                          the same
wallpaper (gradient, plain, dots)   the desktop background                -                                          -
density (compact, normal, roomy)    spacing and line height of blocks     the gap between things                     the padding
A value out of range or unknown is refused with the range, so a saved value always shows. A "-" is a setting with nothing to change there.
To see that a change took: the page applies it within a second; then `cat /sys/ui/desktop` (the `look:` under each window and the desk's) or `cat /sys/ui/NAME/layout` (a face's `look:`) says what is drawn now.
