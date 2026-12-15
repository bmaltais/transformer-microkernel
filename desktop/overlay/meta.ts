// The Windows (Meta) key pressed and let go with nothing between: no other key, no pointer press or wheel turn, no loss of the page's focus, and no Shift, Ctrl or Alt already down.
// It is tracked on the window in the capture phase and loaded before unkernel's key table, which consumes a key there with stopImmediatePropagation (Cmd-K on a Mac, the prefix and a key):
// a key they take must still end a lone press. Meta with another key is that key's chord and stays as it is.
let alone = false;
let act: () => void = () => {};
/** What a lone press of Meta does (bridge.ts: what `keys.meta` says). */
export const onLoneMeta = (f: () => void) => { act = f; };
const not = () => { alone = false; };
window.addEventListener("keydown", (e) => { if (e.key !== "Meta") not(); else if (!e.repeat) alone = !(e.ctrlKey || e.altKey || e.shiftKey); }, true);
for (const type of ["pointerdown", "wheel"]) window.addEventListener(type, not, true);
window.addEventListener("blur", not);
window.addEventListener("keyup", (e) => {
	if (e.key !== "Meta") return;
	const was = alone;
	not();
	if (was && !e.isComposing) act();
}, true);
