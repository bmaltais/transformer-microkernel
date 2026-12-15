CHANGE OR MAKE AN ELEMENT FOR EVERY APP (the component action; not from a mini-app or a web page's button)

Read the element first: cat /components/NAME/element.css (element.js and element.md beside it). Then:

- Change a little: {"kind":"component","name":"switch","edit":{"css":[["--sw:25px","--sw:34px"]]}}
  edit has css, js, use or example; each is a list of ["old text","new text"], and each old text must be in that field exactly once (copy it from what you read). It changes the shipped element into the user's own version; every face is drawn again with it. Prefer the one number that carries the size (a --variable) to many.
- Make or replace whole: {"kind":"component","name":"rating","set":{"use":"one line of at most 200 characters: what it is and how to write it","css":"...","js":"...","example":"<tmk-rating bind=\"stars\"></tmk-rating>"}}
  A new element needs use and css. js is for behaviour and is optional. It starts at the shipped one of that name when there is one, so set only what changes.
- The accent colour of every app is not an element edit: it is one hue, {"run": "echo 150 > /etc/style/accent"} in a button's handler or the person's line (default gives it back). It wins over an app that pins its own --hue; an edit of --hue in tokens does not.
- Size: 16 KB an element, 96 KB all together. To undo: the user types :component undo (or :undo-ui).
- Then use it by name in the app that asked (an app action with small face edits) and do not copy its CSS into the app.

THE RULES OF THE CODE (it runs in every app, so it is checked)
- css: no url(, src:, image(, image-set, @import, no < and no backslash. Draw with borders, gradients, shadows and clip-path. Read only the tokens (var(--accent), var(--fg), var(--dim), var(--faint), var(--line), var(--raise), var(--r), var(--dur)...), never a fixed colour, so a theme change reaches it. Selectors: the tag (tmk-NAME) and its parts, or a class; put :focus-visible and hover and pressed states in.
- js: no </ and no <!--. It runs once in a script of its own in every face; if it throws only that element is lost.
- Never Apple names or SF fonts. Respect reduced motion by using var(--dur) for every transition.

AN ELEMENT WITH BEHAVIOUR is a custom tag in the light DOM, made with tmk.define(NAME, class extends tmk.Element {...}); its tag is tmk-NAME.
- this.bound is the bind="x" attribute; this.value is the declared state x (or what put() stored when there is no bind); this.put(v) stores v in x (and calls the handler of call="h" with {value:v}).
- init() runs once when the tag is first in the page: add listeners there. sync() runs at every change of state and after the app draws: only set what differs (this.attr("aria-checked", "true") does). Never rebuild children in sync. If init makes children, set this.keepKids = true there: when the app draws, they stay.
- Give it role and tabindex and keys (arrows, Space, Enter) so it works without a mouse.
Example, a rating of stars (css and js to give as set; the app uses <tmk-rating bind="stars"></tmk-rating> and declares state stars: 0):
  css: tmk-rating{display:inline-flex;gap:2px;font-size:22px;line-height:1}tmk-rating>span{cursor:pointer;color:var(--faint);transition:color var(--dur)}tmk-rating>span.on{color:var(--accent)}
  js:  tmk.define("rating", class extends tmk.Element { init() { this.keepKids = true; for (let i = 1; i <= 5; i++) { const s = document.createElement("span"); s.textContent = "★"; s.dataset.n = i; this.append(s); } this.addEventListener("click", e => { const n = +e.target.dataset.n; if (n) this.put(n === this.value ? 0 : n); }); } sync() { this.attr("role", "img"); this.attr("aria-label", (+this.value || 0) + " of 5"); [...this.children].forEach((s, i) => s.classList.toggle("on", i < (+this.value || 0))); } });
