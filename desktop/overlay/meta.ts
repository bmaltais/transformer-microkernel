// The Windows (Meta) key pressed and let go with nothing between: no other key, no pointer press or wheel turn, no loss of the page's focus, and no Shift, Ctrl or Alt already down.
// It is tracked on the window in the capture phase and loaded before unkernel's key table, which consumes a key there with stopImmediatePropagation (Cmd-K on a Mac, the prefix and a key):
// a key they take must still end a lone press. Meta with another key is that key's chord and stays as it is.
// And it is a quick tap: a window manager that takes a Super chord (SUPER + a drag, SUPER + a bind that leaves the focus where it is) gives the page the Meta press and release with nothing
// between, only later than a tap, so a press held longer than LONE_MS is no lone press. (`:key meta none` or another key frees the key for the window manager.)
export const LONE_MS = 400;
let alone = false, downAt = 0;
let act: () => void = () => {};
/** What a lone press of Meta does (bridge.ts: what `keys.meta` says). */
export const onLoneMeta = (f: () => void) => { act = f; };
const not = () => { alone = false; };
window.addEventListener("keydown", (e) => { if (e.key !== "Meta") not(); else if (!e.repeat) { alone = !(e.ctrlKey || e.altKey || e.shiftKey); downAt = performance.now(); } }, true);
for (const type of ["pointerdown", "wheel"]) window.addEventListener(type, not, true);
window.addEventListener("blur", not);
window.addEventListener("keyup", (e) => {
	if (e.key !== "Meta") return;
	const was = alone;
	not();
	if (was && !e.isComposing && performance.now() - downAt <= LONE_MS) act();
}, true);
