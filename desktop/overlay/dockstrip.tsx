// Replaces src/components/Dock.tsx. The Dock is the face of the shipped dock app (packs/apps/src/dock: its CSS and script draw the shelf, the tiles, the magnification, the bounce and the menus),
// so this is only the strip that holds it: a frame over the whole page that takes the pointer where the face says (`hit`, a clip-path), the room the workspace leaves for it (`room`, margins of #desktop),
// the blur under its shelf (`bar`: a backdrop filter cannot see through a frame, so the page draws it), what the face cannot read itself (the windows and the apps' pictures: `desk`),
// and the few things a click asks of the windows (`act`: open, show, hide, close, quit, undo, remove, the launcher). The face's messages are checked here: numbers are clamped and ids must be a window's or an app's of the page.
import { useEffect, useRef } from "react";
import { toggleLauncher } from "@unk/launcher.ts";
import { desktop, dockHides, wm, wm$ } from "@unk/wm.ts";
import { setTileRect } from "@unk/wmfx.ts";
import { faceSay, setHost } from "@tmk/blocks";
import { APPS } from "@own/apps.ts";
import { dockEl, dockRemove, dockUndo, dockView, follow, glyph, touched } from "@own/bridge.ts";
import { setLabels } from "@own/dock.ts";
import { TERMINAL } from "@own/settings.ts";

const num = (v: unknown, hi = 1e5): number => (typeof v === "number" && Number.isFinite(v) ? Math.min(hi, Math.max(0, v)) : 0);
const nums = (v: unknown, n: number): number[] | null => (Array.isArray(v) && v.length === n ? v.map((x) => num(x)) : null);
let glass: HTMLElement | null = null;
let rects = new Map<string, DOMRect>();      // where each tile rests, by app id (the face says them), and where the one just clicked is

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
 * page's user activation (blocks.js `spend`), so a face written by a brain could close, undo or remove many things after one click. A press or a key that the page sees itself starts the count anew. */
const KILL_GAP = 1500;
let killed = -KILL_GAP;
for (const type of ["pointerdown", "keydown"]) document.addEventListener(type, (e) => { if (e.isTrusted) killed = -KILL_GAP; }, true);      // (a face can dispatch events: blocks.js `fromFace` makes a `keydown` of `{tmk:"up", key:"Meta"}`)
const kill = () => { const now = performance.now(); if (now - killed < KILL_GAP) return false; killed = now; return true; };
let said = "";
function tell() {
	const d = desk(), key = JSON.stringify(d);
	if (key === said) return;
	said = key; dockView.page = { desk: d }; faceSay(dockView as never);
}
wm$.subscribe(tell);
desktop.apps.state$.subscribe(tell);

const app = () => document.getElementById("app");
/** A person used the window by its tile: the brain's "app" is this one, and the keys go to the window that has the focus now (the frame of the Dock holds them after the click). */
const used = (id: string) => { touched(id.replace(/^tmk-/, "")); setTimeout(() => follow(), 0); };
setHost({
	dock(w: unknown, d: any) {
		if (w !== dockView) return;
		if (d.tmk === "bar") {
			const r = nums(d.r, 5);
			if (!r || !glass) return;
			const [x, y, wd, h, rad] = r;
			Object.assign(glass.style, { display: wd && h ? "" : "none", transform: `translate(${x}px,${y}px)`, width: `${wd}px`, height: `${h}px`, borderRadius: `${rad}px` });
			return;
		}
		const room = d.room && typeof d.room === "object" ? d.room : {}, hit = nums(d.hit, 4), el = app();
		for (const [k, v] of [["l", room.l], ["r", room.r], ["b", room.b]] as const) el?.style.setProperty(`--dock-${k}`, `${Math.min(num(v), 400)}px`);
		const f = dockEl.querySelector<HTMLElement>("iframe.face");
		if (f && hit) { const [x, y, wd, h] = hit; f.style.clipPath = `inset(${y}px ${Math.max(0, innerWidth - x - wd)}px ${Math.max(0, innerHeight - y - h)}px ${x}px)`; }
		if (Array.isArray(d.tiles)) {
			const next = new Map<string, DOMRect>(), labels: string[] = [];
			for (const t of d.tiles.slice(0, 60)) {
				if (!Array.isArray(t) || typeof t[0] !== "string" || typeof t[1] !== "string") continue;
				const b = nums(t.slice(2), 4);
				if (b) next.set(t[0], new DOMRect(b[0], b[1], b[2], b[3]));
				labels.push(t[1].slice(0, 80));
			}
			rects = next; setLabels(labels);
		}
	},
	act(w: unknown, d: any) {
		if (w !== dockView || typeof d.op !== "string") return;
		const id = typeof d.id === "string" && d.id.length < 100 ? d.id : "", box = nums(d.rect, 4);
		if (typeof d.app === "string" && box) rects.set(d.app, new DOMRect(box[0], box[1], box[2], box[3]));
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
	},
});

// A minimized window flies into its tile (wmfx.ts), a restored one out of it: the tile's place as the face last said it, else the middle of the shelf.
setTileRect((id) => {
	const a = wm.get(id)?.appId ?? id, r = rects.get(a) ?? rects.get(TERMINAL.id);
	return r ?? null;
});

export function Dock() {
	const ref = useRef<HTMLElement>(null);
	useEffect(() => {
		ref.current?.append(dockEl);
		glass = ref.current?.querySelector("#dock-glass") ?? null;
		tell();
		return () => { glass = null; };
	}, []);
	return <footer id="dock" ref={ref} aria-label="Dock"><div id="dock-glass" style={{ display: "none" }} /></footer>;
}
