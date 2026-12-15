// What a window of an app tells tmk about how it is drawn (the same words as the terminal's, tmk/desktop.py): its room in characters (`desk_size`, for the app's `resized`)
// and how its blocks were laid out (`desk_drew`, which `uifiles` reads into "it fits" or what is out of sight). Pixels decide; a window that is hidden says nothing.
import { h } from "@tmk/blocks";

export interface Drawn { id: string; body: HTMLElement; grid: HTMLElement; views: Map<number, any>; rev: number; frame?: { blocks: any[]; face?: unknown };
	told?: number[]; own?: number[] | null; temp?: boolean; posts?: Record<string, { next: unknown; busy: boolean }>; rest?: number; sizeFrame?: number; gone?: boolean; shown: () => boolean }
type Post = (path: string, body: unknown) => Promise<unknown>;

/** What the window is drawn at: the manager opens and closes a window by a scale, and a rectangle read then is not in layout pixels (the body's own size is). */
const scale = (b: HTMLElement) => { const r = b.getBoundingClientRect(); return { x: b.offsetWidth ? r.width / b.offsetWidth : 1, y: b.offsetHeight ? r.height / b.offsetHeight : 1 }; };

/** The room of an app window's body in characters, for the app's `resized`: columns of a monospace character (at the size of a text block), rows of the line of a text block, of the body
 * less its padding and with its scroll bar's room kept (the app is to fit without one). `ch`, `line`, `width` and `height` are in pixels. The window of a face has its blocks' grid
 * hidden (nothing is laid out in a hidden element), so the probes go in the body then. */
export function room(w: Drawn) {
	const b = w.body, cs = getComputedStyle(b), k = scale(b), px = (side: "paddingLeft" | "paddingRight" | "paddingTop" | "paddingBottom") => parseFloat(cs[side]) || 0;
	const probe = (cls: string, text: string) => {
		const p = h("p", { class: cls, text });
		Object.assign(p.style, { position: "absolute", visibility: "hidden", width: "max-content", margin: "0" });
		(w.grid.hidden ? w.body : w.grid).append(p);
		const r = p.getBoundingClientRect();
		p.remove();
		return { width: r.width / k.x, height: r.height / k.y };
	};
	const ch = probe("textblock cells", "0".repeat(100)).width / 100, line = probe("textblock", "0").height;
	const width = b.offsetWidth - px("paddingLeft") - px("paddingRight"), height = b.offsetHeight - px("paddingTop") - px("paddingBottom");
	return { ch, line, width, height, cols: ch > 0 ? Math.floor(width / ch + 1e-6) : 0, rows: line > 0 ? Math.floor(height / line + 1e-6) : 0 };
}

/** One request of a kind for a window in flight at a time, the newest waiting: what is said meanwhile replaces what waits. */
function postNewest(w: Drawn, post: Post, path: string, body: unknown, fail: (e: Error) => void) {
	const q = ((w.posts ||= {})[path] ||= { next: null, busy: false });
	q.next = body;
	if (q.busy) return;
	q.busy = true;
	void (async () => {
		for (let b; (b = q.next); ) { q.next = null; try { await post(path, b); } catch (e) { fail(e as Error); } }
		q.busy = false;
	})();
}

/** Said when the window opens and when its size changes: at most once per animation frame, and only when it differs from the last one said. */
export function reportSize(w: Drawn, post: Post, fail: (e: Error) => void) {
	if (w.sizeFrame) return;
	w.sizeFrame = requestAnimationFrame(() => {
		w.sizeFrame = 0;
		if (w.gone || !w.shown()) return;
		const { cols, rows } = room(w);
		if (cols < 1 || rows < 1 || (w.told && w.told[0] === cols && w.told[1] === rows)) return;
		w.told = [cols, rows];
		postNewest(w, post, "/api/desk_size", { win: w.id, cols, rows, temp: !!w.temp }, fail);
	});
}

/** How the window was drawn (`Pane.facts`): each block's place and size in characters of `room` (nearest), the rows of it below the room (none for a table or tree with its header and a row in sight: it
 * scrolls by itself) and the columns past the room's edge or cut by an ellipsis. Pixels decide: a block that ends within half a pixel of the body's end fits, one past it is at least one row out, so
 * rounding never turns a fit into a fault or back. Null while a block is not laid out: no report is no "it fits". */
function drawn(w: Drawn) {
	const m = room(w), k = scale(w.body), g = w.grid.getBoundingClientRect(), blocks: object[] = [], rows = (px: number) => Math.round(px / k.y / m.line);
	if (m.cols < 1 || m.rows < 1 || !w.frame) return null;
	for (const b of w.frame.blocks) {
		if (b.type === "pane") continue;      // (a marker is not drawn)
		const el = (w.views.get(b.id) || {}).el as HTMLElement | undefined, r = el && el.getBoundingClientRect();
		if (!el || !r || r.width <= 0) return null;
		const cs = getComputedStyle(el), flat = cs.overflowX === "visible", y = rows(r.top - g.top), hh = Math.max(rows(r.height), 1);
		const own = b.type === "table" || b.type === "tree";      // (it scrolls by itself, as in the terminal: it is out of sight only with less than its header and a row in sight)
		const bad = own ? Math.min(hh, m.rows - y) < Math.min(hh, 2) : (r.bottom - g.top) / k.y > m.height + 0.5;
		const end = bad ? Math.max(y + hh, m.rows + 1) : Math.min(y + hh, m.rows), x = Math.floor((r.left - g.left) / k.x / m.ch + 1e-6);
		const right = (r.left - g.left) / k.x + (flat ? Math.max(el.scrollWidth, el.offsetWidth) : el.offsetWidth);      // (a table scrolls sideways by itself, a picture row runs out)
		const clipped = Math.max(0, ...[...el.querySelectorAll<HTMLElement>(".ml, .tl")].map((n) => n.scrollWidth - n.clientWidth));      // (the labels of a meter and a tree end in an ellipsis)
		blocks.push({ id: b.id, x, y, w: Math.floor(r.width / k.x / m.ch + 1e-6), h: Math.max(end - y, 0), out: Math.max(Math.min(end - y, end - m.rows), 0),
			cut: Math.max(Math.ceil((right - m.width - 0.5) / m.ch - 1e-6), Math.ceil((clipped - 0.5) / m.ch - 1e-6), 0) });
	}
	return { cols: m.cols, rows: m.rows, need: Math.max(0, ...blocks.map((b: any) => b.y + b.h)), blocks };
}

/** Said 0.1 s after the last frame or size (as the terminal does, `Pane.at_rest`), so an app that ticks fast is not measured; not while the page is in the background, nor of a window that is hidden.
 * A face (a page in a frame of its own) reports no drawing here: the bridge in the frame measures it and blocks.js `faceTell` says `desk_seen`. */
export function atRest(w: Drawn, post: Post, fail: (e: Error) => void) {
	clearTimeout(w.rest);
	w.rest = window.setTimeout(() => {
		if (w.gone || !w.shown() || document.hidden || !w.frame || w.frame.face) return;
		const d = drawn(w);
		if (d) postNewest(w, post, "/api/desk_drew", { win: w.id, rev: w.rev, ...d }, fail);
	}, 100);
}
