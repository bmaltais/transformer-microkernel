// What the strips of the panel apps share (dockstrip.tsx: the Dock, topstrip.tsx: the top bar). A panel app's face is a frame over the whole page that takes the pointer where the face says (`hit`, a clip-path)
// and leaves the room the workspace may not use (`room`); the page tells it what only the page knows (`desk`: the windows and the apps' pictures), checks every number it says, and does the few things a click asks
// of the windows (`act`: open, show, hide, close, quit, undo, remove, the launcher). The face's messages come to the one host (`setHost`) and go to the strip whose frame said them.
import { toggleLauncher } from "@unk/launcher.ts";
import { desktop, dockHides, wm, wm$ } from "@unk/wm.ts";
import { faceSay, setHost } from "@tmk/blocks";
import { APPS } from "@own/apps.ts";
import { dockRemove, dockUndo, follow, glyph, touched } from "@own/bridge.ts";

export const num = (v: unknown, hi = 1e5): number => (typeof v === "number" && Number.isFinite(v) ? Math.min(hi, Math.max(0, v)) : 0);
export const nums = (v: unknown, n: number): number[] | null => (Array.isArray(v) && v.length === n ? v.map((x) => num(x)) : null);

/** What the face cannot read itself: the apps' pictures and the windows, as it draws them. */
function desk() {
	const s = wm$.get(), apps: Record<string, unknown> = {};
	for (const a of APPS) apps[a.id] = { t: a.title, s: a.glyph?.svg ?? "", v: a.glyph?.viewBox ?? "0 0 16 16", c: a.colors };
	const wins = s.windows.map((w) => {
		if (!apps[w.appId ?? w.id]) { const g = glyph("", false, w.title); apps[w.appId ?? w.id] = { t: w.title, s: g.svg, v: g.viewBox, c: ["#8d93a6", "#565b6c"] }; }
		return { id: w.id, a: w.appId ?? w.id, t: w.title, m: !!w.minimized, f: s.focused === w.id, s: w.status ?? "" };
	});
	return { apps, wins, max: dockHides(s), compact: !!s.compact, launcher: false };
}

/** At most one destructive act (close, quit, undo, remove) in KILL_GAP ms. The page cannot see a pointer in the face's frame, and a face can say `gesture` as often as it likes while the browser holds the
 * page's user activation (blocks.js `spend`), so a face written by a brain could close, undo or remove many things after one click. A press or a key that the page sees itself starts the count anew. One count for
 * all the strips: a bar and a Dock together may not do more than one. */
const KILL_GAP = 1500;
let killed = -KILL_GAP;
for (const type of ["pointerdown", "keydown"]) document.addEventListener(type, (e) => { if (e.isTrusted) killed = -KILL_GAP; }, true);      // (a face can dispatch events: blocks.js `fromFace` makes a `keydown` of `{tmk:"up", key:"Meta"}`)
const kill = () => { const now = performance.now(); if (now - killed < KILL_GAP) return false; killed = now; return true; };

/** A person used the window by its tile or its menu: the brain's "app" is this one, and the keys go to the window that has the focus now (the frame of the strip holds them after the click). */
const used = (id: string) => { touched(id.replace(/^tmk-/, "")); setTimeout(() => follow(), 0); };

/** The face's `bar` message: the glass that the page draws under its shelf (a backdrop filter cannot see through a frame). */
export function paintGlass(glass: HTMLElement | null, d: any) {
	const r = nums(d.r, 5);
	if (!r || !glass) return;
	const [x, y, wd, h, rad] = r;
	Object.assign(glass.style, { display: wd && h ? "" : "none", transform: `translate(${x}px,${y}px)`, width: `${wd}px`, height: `${h}px`, borderRadius: `${rad}px` });
}
/** The face's `dock` message: the room it keeps (`--dock-l`, `-r`, `-b` or `-t` of #app, as many pixels as it says, at most 400) and the part of the page that takes the pointer (`hit`: x, y, w, h). */
export function placeFace(d: any, face: HTMLElement, sides: readonly string[]) {
	const room = d.room && typeof d.room === "object" ? d.room : {}, hit = nums(d.hit, 4), el = document.getElementById("app"), f = face.querySelector<HTMLElement>("iframe.face");
	for (const k of sides) el?.style.setProperty(`--dock-${k}`, `${Math.min(num(room[k]), 400)}px`);
	if (f && hit) { const [x, y, wd, h] = hit; f.style.clipPath = `inset(${y}px ${Math.max(0, innerWidth - x - wd)}px ${Math.max(0, innerHeight - y - h)}px ${x}px)`; }
}

/** What a click in a face asks of the windows. `d.rect` (where a tile rests) goes to `rest`, for the strip that has tiles. */
function act(d: any, rest?: (app: string, box: number[]) => void) {
	if (typeof d.op !== "string") return;
	const id = typeof d.id === "string" && d.id.length < 100 ? d.id : "", box = nums(d.rect, 4);
	if (typeof d.app === "string" && box) rest?.(d.app, box);
	if (d.op === "launcher") toggleLauncher();
	else if (d.op === "open") desktop.apps.get(id)?.open?.();      // (an app of the page's own list: the Terminal or one of tmk's)
	else if (d.op === "show" && wm.get(id)) { wm.focus(id); used(id); }
	else if (d.op === "min" && wm.get(id)) { wm.minimize(id); used(id); }
	else if (d.op === "close" && wm.get(id)) { if (kill()) wm.close(id); }
	else if (d.op === "quit" && typeof d.app === "string") {      // (every window of the app, as one act)
		const ids = wm$.get().windows.filter((x) => (x.appId ?? x.id) === d.app).map((x) => x.id);
		if (ids.length && kill()) ids.forEach((x) => wm.close(x));
	}
	else if (d.op === "undo") { if (kill()) dockUndo(); }
	else if (d.op === "remove") { if (kill()) dockRemove(id); }      // (an app's tile id: only an installed app goes)
}

/** One strip: the view of its face (bridge.ts), what it does with the face's `dock` and `bar` messages, and with an `act`. */
interface Strip { view: { page: Record<string, unknown> }; dock(d: any): void; act(d: any): void; said: string }
const strips = new Map<unknown, Strip>();

/** The face of the strip is told what the page knows, when that changed. */
function tell(s: Strip) {
	const d = desk(), key = JSON.stringify(d);
	if (key === s.said) return;
	s.said = key; s.view.page = { desk: d }; faceSay(s.view as never);
}

/** A strip that holds the face `view`: its messages come to `dock` (the room, the hit area, the tiles; and `bar`, the glass under it) and `act`. It is told the windows from now on, and by `tellNow`. */
export function addStrip(view: Strip["view"], parts: Pick<Strip, "dock" | "act">) {
	const s: Strip = { view, ...parts, said: "" };
	strips.set(view, s);
	return () => tell(s);
}
wm$.subscribe(() => strips.forEach(tell));
desktop.apps.state$.subscribe(() => strips.forEach(tell));
setHost({
	dock(w: unknown, d: any) { strips.get(w)?.dock(d); },
	act(w: unknown, d: any) { strips.get(w)?.act(d); },
});
export { act };
