// The only glue between unkernel's desktop and a running tmk: the token, /api/*, the event stream, the windows.
// tmk's server decides what a window shows (frames); unkernel's window manager draws the window; tmk's own block renderer (tmk/web/blocks.js,
// which the server gives this page as /blocks.js) draws the blocks. Nothing here builds a command: a click is {win, rev, block, item, values}.
import { toggleLauncher } from "@unk/launcher.ts";
import { onLoneMeta } from "@own/meta.ts";
import { wm, wm$ } from "@unk/wm.ts";
import type { MenuEntry } from "@unk/components/Menu.tsx";
import { facePress, fillLast, h, keyName, paintFrame, sendEvent, setHost, typing } from "@tmk/blocks";
import icons from "@own/icons.ts";
import { atRest, reportSize, room, type Drawn } from "@own/reports.ts";
import { watchScene } from "@own/scene.ts";
import { makePrompt, folded } from "@own/prompt.ts";
import { feed as feedDock, revert as revertDock, unfeed as unfeedDock } from "@own/dock.ts";
import { ASK_ARM_MS, DEFAULT_LEVEL, LOG_MAX, SYNC_MS, TERMINAL, TEST_TITLE, WEB_LABEL, WORDS, appId } from "@own/settings.ts";

export interface TmkApp { name: string; title: string; about: string; icon: string; installed: boolean; open: boolean; web?: boolean }
interface Frame { rev: number; title?: string; blocks: any[]; error?: string | null; keys?: string[]; line?: { hint: string }; face?: { stamp: string; view: boolean; state: object; data: object; epoch: number } }
interface Rec { win: string; name: string; title: string; icon: string; w: number; h: number; trust?: string; frame: Frame; panel?: string }

export const tmk = { apps: [] as TmkApp[], onApps: (_: TmkApp[]) => {} };
export const CONSOLE = TERMINAL.window;

// ---- token and api (the fragment is taken at load and at every change of it, kept per tab, stripped from the address bar) ----
let token = sessionStorage.getItem("tmk-token") || "";
export async function api(path: string, body?: unknown, until?: number | AbortSignal): Promise<any> {      // until: a time limit (ms) or a signal that cancels it
	let r: Response;
	try {
		r = await fetch(path, { headers: { "X-TMK-Token": token, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) }, ...(until ? { signal: typeof until === "number" ? AbortSignal.timeout(until) : until } : {}), ...(body !== undefined ? { method: "POST", body: JSON.stringify(body) } : {}) });
	} catch { throw new Error(WORDS.unreachable); }
	const d = await r.json().catch(() => ({}));
	if (!r.ok) throw Object.assign(new Error(d.error || `The request failed (${r.status}).`), { status: r.status });
	return d;
}
const warn = (e: Error) => say("err", e.message);
setHost({ api, note: (t: string, bad?: boolean) => say(bad ? "err" : "note", t), front: (win: string) => wm.focus(wid(win)) });      // (front: a press in a face's frame raises its window, blocks.js `raise`)

// ---- what an app may look like ----
// The Terminal is tmk's own, so its icon and its name are not for an app, in any spelling that looks the same: an app that asks for the Terminal's icon gets the apps one,
// and a title or a field label that reads as the Terminal's is shown as something else. "Reads as" is a skeleton (accents, case, spaces and signs are dropped, a few letters
// of other scripts that look like ours are folded, i, l and 1 are one, r and n side by side are an m): a rule of looks, not a proof.
const LOOKS: Record<string, string> = { "а": "a", "е": "e", "і": "i", "ӏ": "l", "г": "r", "м": "m", "п": "n", "т": "t", "α": "a", "ε": "e", "ι": "i", "τ": "t", "ı": "i" };
const skeleton = (s: string) => s.normalize("NFKD").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "").replace(/[ıͰ-ӿ]/g, (c) => LOOKS[c] ?? c).replace(/[il1]/g, "l").replace(/rn/g, "m");
const TERMINAL_LOOK = skeleton(TERMINAL.title), PROMPT_LOOK = skeleton(TERMINAL.prompt);
/** What an app's window, tile or menu says: the web label first (the title bar cuts a long title at its end, never at its start), and never the Terminal's name. */
export const titleOf = (title: string, name: string, web?: boolean) => {
	const test = title.endsWith(TEST_TITLE), base = test ? title.slice(0, -TEST_TITLE.length) : title;      // (a test window's mark is not part of the look: "Terminal (test)" is the Terminal's name too)
	const t = (skeleton(base) === TERMINAL_LOOK ? `${name} (app)` : base) + (test ? TEST_TITLE : "");
	return web ? `${WEB_LABEL} ${t}` : t;
};

/** The initials of a title (two words at most, letters and digits only), so apps with no picture of their own are told apart on the Dock: "Yatzy" Y, "tmk <-> brain" TB. */
export const initials = (title: string) => {
	const words = title.replace(WEB_LABEL, "").match(/[\p{L}\p{N}]+/gu) ?? [];
	return words.slice(0, 2).map((w) => w[0]).join("").toLocaleUpperCase().slice(0, words.length > 1 ? 2 : 1);
};
const esc = (t: string) => t.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
/** An app's picture: its icon from the table, else its title's initials (a title given), else the apps picture. Not the Terminal's for an app. */
export const glyph = (name: string, own = false, title = "") => {
	const table = icons as Record<string, string>, d = name === TERMINAL.icon && !own ? undefined : table[name];
	const mono = d ? "" : initials(title);
	if (mono) return { svg: `<text x="8" y="8" dy=".36em" text-anchor="middle" font-size="${mono.length > 1 ? 8 : 10.5}" font-weight="650" font-family="system-ui, sans-serif" fill="currentColor" stroke="none">${esc(mono)}</text>`, viewBox: "0 0 16 16" };
	const p = d ?? table.apps;
	return { svg: p ? `<path d="${p}" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>` : "", viewBox: "0 0 16 16" };
};

// ---- the windows of the apps ----
// A window is what blocks.js `paintFrame` needs ({id, el, body, err, grid, views, sent, faulted, sees}), so a frame is drawn there in place; a frame with
// a `face` is a page in an iframe of the body (blocks.js `faceFrame`), which the same function draws.
interface View extends Drawn { el: HTMLElement; err: HTMLElement; sent: unknown; faulted: number; sees: ResizeObserver;
	title: string; name: string; web: boolean; frame?: Frame; epoch?: number; bar?: { el: HTMLElement; input: HTMLTextAreaElement; dispose(): void } }
const views = new Map<string, View>();
const shownTitle = (v: View) => titleOf(v.title, v.name, v.web);
const wid = (win: string) => `tmk-${win}`;
const fail = (e: Error) => say("err", e.message);      // (say is below: it is called later)
const tell = (v: View) => reportSize(v, api, fail);
const rest = (v: View) => atRest(v, api, fail);
const tellScene = watchScene(api, fail);      // (the windows, the dock and the errors of the page, said to tmk: scene.ts)

function paint(v: View, frame: Frame) {
	if (v.frame && (frame.rev < v.rev || frame.rev === v.rev && frame.face?.stamp === v.frame.face?.stamp)) return;      // an older frame than the one held (a face's new stamp, a change of the components CSS, is news at the same rev)
	v.rev = frame.rev; v.frame = frame;
	const ctx = { title: v.title, byIndex: true, fit: true, rev: () => v.rev,
		fire: (block: number, item: unknown, values: unknown, extra: object) => sendEvent(v, { block, item: item ?? null, values: values || {}, ...extra }) };
	if (!paintFrame(v, frame, ctx)) return;
	paintLine(v, frame);
	fillLast(v);
	rest(v);
	for (const l of v.grid.querySelectorAll("label")) if (skeleton(l.textContent || "") === PROMPT_LOOK) l.textContent = v.name;      // a field that calls itself the prompt
	if (frame.title && frame.title !== v.title) { v.title = frame.title; wm.update(wid(v.id), { title: shownTitle(v) }); }
}

/** The input bar of a window whose app has a `line`: the page's own, below the frame and outside it, the same prompt as the Terminal's (prompt.ts). A line typed in it goes to
 * /api/desk_line with the window and the epoch of the frame this page drew. Nothing a face sends reaches it (a face's messages never make a line), and the bar sends only what a person typed. */
function paintLine(v: View, frame: Frame) {
	v.epoch = frame.face?.epoch;
	if (!frame.line || v.epoch === undefined) { if (v.bar) { v.bar.dispose(); v.bar.el.remove(); v.bar = undefined; } return; }
	if (!v.bar) {
		const bar = makePrompt({ api, say: (_cls, text) => { bar.hints.textContent = text; }, busy: () => busy, stop: () => { api("/api/cancel", {}).catch(warn); }, refuse: () => null,
			submit: (line) => api("/api/desk_line", { win: v.id, epoch: v.epoch, line }) }, { files: false, label: WORDS.lineLabel(v.title) });
		v.bar = { el: h("div", { class: "tmk-bar" }, bar.hints, bar.build(h("label", { class: "tmk-ps", text: WORDS.lineMark }))), input: bar.input, dispose: bar.dispose };
		v.el.append(v.bar.el);
	}
	v.bar.input.placeholder = frame.line.hint;
}

// The Terminal keeps the place and size the person gave it across a reload of the page (the page's own memory: nothing of tmk's).
const BOX_KEY = "tmk-terminal-box";
function terminalBox(): Geom {
	try {
		const b = JSON.parse(localStorage.getItem(BOX_KEY) || "null"), { area } = wm$.get();
		if (b && ["x", "y", "w", "h"].every((k) => Number.isFinite(b[k]) && b[k] >= 0)) { const w = Math.min(Math.max(b.w, 320), area.w), h = Math.min(Math.max(b.h, 200), area.h); return { w, h, x: clamp(b.x, 0, area.w - w), y: clamp(b.y, 0, area.h - h) }; }
	} catch { /* not there, or not ours: the default */ }
	return TERMINAL.box;
}
let boxSaved = "";

/** Where a new window goes: the first corner of a grid of places that no open window covers much, else a cascade. */
function place(w: number, hgt: number) {
	const { area } = wm$.get(), open: { x: number; y: number; w: number; h: number }[] = wm.list().filter((o) => !o.minimized);
	if (!wm.get(CONSOLE)) open.push(terminalBox());      // the Terminal opens after the first snapshot, where it will be
	const covered = (x: number, y: number) => open.reduce((n, o) => n + Math.max(0, Math.min(x + w, o.x + o.w) - Math.max(x, o.x)) * Math.max(0, Math.min(y + hgt, o.y + o.h) - Math.max(y, o.y)), 0);
	let best = { x: 24 + 28 * open.length, y: 24 + 28 * open.length, c: Infinity };
	for (let y = 16; y + hgt <= area.h; y += 40) for (let x = 16; x + w <= area.w; x += 40) {
		const c = covered(x, y);
		if (c < best.c) best = { x, y, c };
	}
	return { x: best.x, y: best.y };
}

// ---- the focus: the window that the manager calls focused gets the keys, always ----
// A click on a title bar or a dock tile gives the manager's focus and leaves the browser's in the window before (the Terminal's prompt), so both are made one: when the
// manager's focus changes, and after every click, when the browser's is on nothing or on the chrome or another window. A field of the launcher or a menu keeps its own.
let keep: Element | null = null;      // the keys stay where they are (a question that comes while a person types in another window raises the Terminal and does not take them): the element that has them, until the focus is elsewhere or the person presses or types in the page
export function follow(force = false) {
	if (keep) { if (document.activeElement === keep) return; keep = null; }      // (not a flag that a call clears: the manager's own focus change may come after it, and takes nothing meanwhile)
	const id = wm.focused(), root = id === CONSOLE ? consoleEl : id ? views.get(id.slice(4))?.el : undefined, at = document.activeElement;
	if (!root || root.contains(at)) return;
	if (!force && ((at && at !== document.body && !at.closest(".tmk-host, #dock, #topstrip, .wm-win")) || getSelection()?.toString())) return;
	following = true;
	(id === CONSOLE ? input : (views.get(id!.slice(4))?.bar?.input ?? root)).focus({ preventScroll: true });
	following = false;      // (a face's window, not its frame: a person's click in the frame gives that, and the page takes a face's act only from there; the keys of the app reach it by the handler below)
}
document.addEventListener("pointerup", () => setTimeout(() => follow(), 0), true);
for (const type of ["pointerdown", "keydown"]) document.addEventListener(type, () => { keep = null; }, true);      // (a press or a key that the page sees is the person's own choice of where the keys go: a title bar or a Dock tile, a key of the desktop)
document.addEventListener("visibilitychange", () => { if (!document.hidden) { views.forEach(rest); tellScene(true); } });      // a page seen again says how its windows are drawn (it said nothing in the background)

const want = new Set<string>();      // the window that a click of this page asked tmk to open: it takes the focus when it opens. One that tmk opens by itself does not (a person may be typing); one that a line the user typed opens says `focus`.
// A panel app (tmk/apps.py `panel`: "dock" or "top") is no window: its face is drawn like any face (blocks.js `paintFrame`), in a window of no window manager, and its frame goes in an element that its strip places
// (dockstrip.tsx, topstrip.tsx). The Dock reads its tiles from the frame of the `dock` one (dock.ts), and calls its handlers through the face channel. A kind that this page does not know is drawn nowhere.
interface Slot { kind: string; title: string; win: string; rev: number; room: string[]; glass: string; view: View & { page: Record<string, unknown> } }
/** `page` is what the strip adds to the face's state. `room`: the sides it may keep (`--dock-l` ...); `glass`: the id of the blur under it. */
const slot = (kind: string, title: string, el: HTMLElement, room: string[], glass: string): Slot => ({ kind, title, win: "", rev: 0, room, glass,
	view: { id: "", el, body: el, err: h("p", { hidden: true }), grid: h("div"), views: new Map(), sent: null, faulted: -1, rev: -1, title, page: {} } as unknown as Slot["view"] });
export const dockEl = h("div", { id: "dock-face" }), topEl = h("div", { id: "top-face" });
const dock = slot("dock", "Dock", dockEl, ["l", "r", "b"], "dock-glass"), top = slot("top", "Top bar", topEl, ["t"], "top-glass");
const slots: Record<string, Slot> = { dock, top };
export const dockView = dock.view, topView = top.view;
const slotOf = (win: string) => Object.values(slots).find((s) => s.win === win);
function takePanel(s: Slot, rec: Rec, frame: Frame) {
	if (rec.win === s.win && frame.rev < s.rev) return;      // (an older frame than the one held)
	s.win = rec.win; s.rev = frame.rev; s.view.id = rec.win;
	Object.assign(s.view, { shown: () => !document.hidden, told: [Math.floor(innerWidth / 8), Math.floor(innerHeight / 16)] });      // (the face's page reports how it is drawn, as any face's does: blocks.js `faceTell` needs the room it was told; a brain that edits the face hears of a script error)
	if (s === dock) feedDock(frame, (name, values) => { api("/api/desk_call", { win: rec.win, name, values, epoch: frame.face?.epoch }).catch((e: Error) => { warn(e); revertDock(); }); });
	paintFrame(s.view, frame, { title: s.title, byIndex: true, fit: true, rev: () => s.view.rev, fire: () => {} });
	s.view.rev = frame.rev;
}
function openRec(rec: Rec, take = false) {
	if (slotOf(rec.win) && slotOf(rec.win)!.kind !== rec.panel) closeRec(rec.win);      // (the window that was a panel is a plain window now: it keeps nothing it drew as one)
	if (rec.panel) { const s = slots[rec.panel]; if (s) { if (views.has(rec.win)) closeRec(rec.win); takePanel(s, rec, rec.frame); } return; }      // (a snapshot says the window that the page holds as a plain view is a panel: the view goes first)
	const id = wid(rec.win), web = rec.trust === "web";
	let v = views.get(rec.win);
	if (v) { v.web = web; wm.update(id, { title: shownTitle(v) }); if (take) { wm.focus(id); tellScene(true); } paint(v, rec.frame); return; }      // (a raise says the desktop again, whether or not it changed: tmk waits for it to tell a brain what came of it)
	const err = h("p", { class: "werr", role: "alert", hidden: true }), grid = h("div", { class: "blocks" }), body = h("div", { class: "wbody" }, err, grid);
	const el = h("div", { class: "tmk-host tmk-app", tabindex: "-1" }, body);
	const view: View = v = { id: rec.win, el, body, err, grid, views: new Map(), sent: null, faulted: -1, rev: -1, title: rec.title, name: rec.name, web,
		shown: () => !!wm.get(id) && !wm.get(id)!.minimized && el.getClientRects().length > 0,
		sees: new ResizeObserver(() => { if (view.frame) fillLast(view); tell(view); rest(view); }) };      // a window sized again: the lists that fill take the room, and the app is told it
	view.sees.observe(body);
	views.set(rec.win, v);
	const app = tmk.apps.find((a) => a.name === rec.name);
	const { area } = wm$.get(), w = Math.min(rec.w + 24, area.w - 32), hgt = Math.min(rec.h + 56, area.h - 32);
	const title = titleOf(app?.title ?? rec.title, rec.name, web);
	const meta = { id: appId(rec.name), title, icon: glyph(rec.icon, false, title), glyph: glyph(rec.icon, false, title) };
	wm.open({ id, appId: meta.id, title: shownTitle(v), meta: meta as never, content: el, w, h: hgt, ...place(w, hgt), minW: 220, minH: 160,
		onFocus: () => follow(true), onClose: () => { api("/api/desk_close", { win: rec.win }).catch(() => {}); return false; } }, { focus: take });
	paint(view, rec.frame);
	paintBusy(view);
	tell(view);
}

// "The app" for a brain is the window a person last used: a click or a focus in it, its title bar and its Dock tile included. The manager's own focus (a window that closes gives it
// to the next, `follow` moves the keys to it) is not a person's act, so it says nothing.
let following = false;
export const touched = (win: string | undefined) => { if (win && views.has(win)) api("/api/desk_focus", { win }).catch(() => {}); };
const inWindow = (t: EventTarget | null) => (t as Element | null)?.closest?.(".wm-win")?.id.replace(/^win-tmk-/, "");
document.addEventListener("pointerdown", (e) => touched(inWindow(e.target)), true);
// A face's frame is not heard: a script in it can take the focus for itself (a browser that fires `focusin` on the iframe for it, or after a press in it), and that is no person's act. Only a press on the window is.
document.addEventListener("focusin", (e) => { if (!following && !(e.target as Element | null)?.closest?.("iframe.face")) touched(inWindow(e.target)); });
// (A Dock tile is in the Dock's frame, which the page does not hear: strip.ts says `touched` and `follow` when the face asks to show or hide a window.)

function closeRec(win: string) {
	const panel = slotOf(win);
	if (panel) {      // the panel is gone (or the window is none): its face is taken out of the page, so what it drew keeps no powers (a hit area, a shelf, the room, an act)
		panel.win = ""; panel.rev = 0; panel.view.rev = -1; panel.view.id = "";
		if (panel === dock) unfeedDock();
		paintFrame(panel.view, { rev: 0, title: panel.title, blocks: [], error: "" } as unknown as Frame, { title: panel.title, byIndex: true, fit: true, rev: () => panel.view.rev, fire: () => {} });
		const app = document.getElementById("app");
		for (const k of panel.room) app?.style.removeProperty(`--dock-${k}`);
		document.getElementById(panel.glass)?.style.setProperty("display", "none");
		return;
	}
	const v = views.get(win);
	if (v) { v.sees.disconnect(); v.gone = true; clearTimeout(v.rest); v.bar?.dispose(); }
	views.delete(win); wm.remove(wid(win));
}

// A page that shrinks takes its windows' size and place with it (the manager fits them); when it grows again they go back to what they were: `given` is what the person (or
// this page) last gave a window, `shrunk` the windows that the manager fitted to a smaller page and that wait for room. In compact mode (a narrow page) nothing is drawn, so nothing is done.
type Geom = { x: number; y: number; w: number; h: number };
const geom = (o: Geom): Geom => ({ x: o.x, y: o.y, w: o.w, h: o.h });
const same = (a: Geom, b: Geom) => a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;
const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));
const given = new Map<string, Geom>(), prev = new Map<string, Geom>(), asked = new Map<string, Geom>(), shrunk = new Set<string>();
let seenArea = wm$.get().area, wasCompact = false;
wm$.subscribe(() => {
	const s = wm$.get(), fitted = s.area.w !== seenArea.w || s.area.h !== seenArea.h || s.compact !== wasCompact;      // the manager fits windows to the page when its size or its mode changes
	seenArea = s.area; wasCompact = s.compact;
	if (s.compact) return;
	const back: [string, Geom][] = [];      // (a resize notifies this function again, so they are made after the loop, which reads one state)
	for (const o of s.windows.filter((x) => x.placed && !x.maximized && !x.snap)) {
		const now = geom(o), before = prev.get(o.id), mine = asked.get(o.id);
		prev.set(o.id, now);
		if (!before) given.set(o.id, now);
		else if (!same(now, before)) {
			if (fitted) { shrunk.add(o.id); asked.delete(o.id); }
			else if (!(mine && same(now, mine))) {      // the person's own move or resize
				const v = views.get(o.id.slice(4)), kept = given.get(o.id);
				if (v?.temp && kept && now.w === before.w && now.h === before.h) given.set(o.id, { ...now, w: kept.w, h: kept.h });      // a move in a room that a brain asked for: the place is theirs, the size is what it was
				else { given.set(o.id, now); if (v?.temp) v.temp = false; }      // their own resize ends the room (`own` stays: the size the app had before it, which a take-back is told again if it is not the window's now)
				shrunk.delete(o.id);
			}
		}
		const g = given.get(o.id);
		if (!g || !shrunk.has(o.id)) continue;
		const w = Math.min(g.w, s.area.w), h = Math.min(g.h, s.area.h), to = { w, h, x: clamp(g.x, 0, s.area.w - w), y: clamp(g.y, 0, s.area.h - h) };
		if (same(now, g)) { shrunk.delete(o.id); asked.delete(o.id); }
		else if (!same(now, to) && !(mine && same(mine, to))) { asked.set(o.id, to); back.push([o.id, to]); }
	}
	for (const [id, to] of back) wm.resize(id, to);
	const g = given.get(CONSOLE), saved = g && JSON.stringify(g);
	if (saved && saved !== boxSaved) { boxSaved = saved; try { localStorage.setItem(BOX_KEY, saved); } catch { /* a page that may not keep anything */ } }
	for (const id of [...given.keys()]) if (!s.windows.some((o) => o.id === id)) for (const m of [given, prev, asked]) m.delete(id), shrunk.delete(id);
});

/** The keys of the focused app's frame go to the app. */
document.addEventListener("keydown", (e) => {
	if (e.defaultPrevented || e.isComposing) return;
	const focus = document.activeElement as HTMLElement | null;
	const win = [...views].find(([, v]) => v.el.contains(focus));
	const name = keyName(e);
	if (!win || !name || typing(focus) || !(win[1].frame?.keys || []).includes(name)) return;
	e.preventDefault();
	void sendEvent(win[1], { key: name });
});

/** Esc in an app's window hands the keys back to the prompt: the Terminal comes to the front if it was behind or minimized. */
document.addEventListener("keydown", (e) => {
	if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || ![...views.values()].some((v) => v.el.contains(document.activeElement))) return;
	e.preventDefault();
	openConsole();
});

/** What a key of ui.tmk's `keys` (the files of /etc/keys) does here: an app or a pin opens or is raised, `apps` opens the Apps view (the launcher; again closes it). The Terminal's panels (stats, brains, trace, canvas) are not here. */
let fkeys: Record<string, string> = {};
function runKey(target: string) {
	if (target === "apps") toggleLauncher();
	else if (/^(app|pin):/.test(target)) void openApp(target.startsWith("app:") ? target.slice(4) : target);
}
document.addEventListener("keydown", (e) => {
	if (e.defaultPrevented || e.isComposing || e.altKey || e.metaKey || e.shiftKey) return;
	const fn = /^F\d+$/.test(e.key) && !e.ctrlKey, name = fn ? e.key.toLowerCase() : keyName(e);      // any key a file of /etc/keys names: f7, ctrl+k, a letter (typed in a field or a face it is text, and so is a Ctrl chord; a function key is not)
	const t = (name && fkeys[name]) || "";
	const at = document.activeElement as HTMLElement | null;
	if (!/^(apps$|app:|pin:)/.test(t) || (!fn && (typing(at) || at?.tagName === "IFRAME"))) return;      // (only a function key acts while a field or a face has the focus: a Ctrl chord or a letter there is editing)
	e.preventDefault();
	if (!e.repeat) runKey(t);      // (a held key acts once)
});

/** A lone press of the Windows (Meta) key (meta.ts) does what `keys.meta` says: by default, the Apps view. A face's frame sends the Meta press and release up as a shortcut of the desktop (blocks.js `fromFace`), which come here
 * as keys. Some window managers grab Meta before the browser sees it (such a key never gets here: bind the manager's own key to this page instead). */
onLoneMeta(() => runKey(fkeys.meta ?? "apps"));

// ---- the desktop's messages and its snapshot ----
// A message that carries a `gen` counts only when it is newer than what this page knows (the snapshot's gen, or the last message applied); while a snapshot is on its way
// the messages wait and are applied after it, so a window that opened or closed meanwhile is neither lost nor left behind.
let gen = 0, syncing = false, again = false, queue: any[] = [];

function onDesk(msg: any) {
	if (msg.type === "press") msg.at ??= performance.now();      // (when it came: one that waited for a snapshot and is older than its wait is not carried out, the `use` has given up on it)
	if (syncing) { if (queue.length < 500) queue.push(msg); return; }
	if (typeof msg.gen === "number") {
		if (msg.gen <= gen) return;
		gen = msg.gen;
	}
	switch (msg.type) {
		case "open": { const take = want.delete(msg.win.win) || msg.focus === true; openRec(msg.win, take); break; }
		case "frame": {
			const panel = slotOf(msg.win);
			if (panel) { if (msg.panel === panel.kind) takePanel(panel, { win: panel.win } as Rec, msg.frame); else closeRec(msg.win); break; }      // (a panel only while the server says the window is that panel: else its face and its powers go, and the server's `open` follows)
			const v = views.get(msg.win);
			if (v) { v.web = msg.trust === "web"; wm.update(wid(msg.win), { title: shownTitle(v) }); paint(v, msg.frame); }
			break;
		}
		case "room": { const v = views.get(msg.win); if (v) setRoom(v, msg.size); break; }
		case "press": { const v = views.get(msg.win); if (v && performance.now() - msg.at < (Number(msg.wait) || 2) * 1000) facePress(v, msg); break; }      // a brain's `use` presses a control of a face (blocks.js `facePress`)
		case "close": closeRec(msg.win); break;
		case "busy": busyIn(msg, false); break;
		case "level": markLevel(msg.level); break;
		case "note": say("note", String(msg.text)); break;
		case "look": look(msg); break;
		case "config": fkeys = msg.config?.keys ?? fkeys; tmk.apps = msg.apps ?? tmk.apps; tmk.onApps(tmk.apps); break;
	}
}

// A brain's `use` asks for a room of `size` (columns, rows) in the body of a window, or takes it back (null): a temporary size beside `given`, which stays the person's. A drag or resize by the
// person ends it (see the subscription above); a window that cannot take it (maximized, snapped, minimized) is left as it is. Taken back, the desktop is told a size only when it is not the one
// from before (the person changed it meanwhile): `own` is what the app was told before the room.
function setRoom(v: View, size: number[] | null) {
	const id = wid(v.id), o = wm.get(id);
	v.temp = false;
	if (size) v.own = v.own || v.told;
	else if (v.own) [v.told, v.own] = [v.own, null];
	// The window's frame is what is drawn of it less the room: both from the page as it is drawn now. The manager's `o.w`/`o.h` are what was last set, which the page has not drawn yet when two
	// rooms come in a row (the first of the window's own size): the frame was then worked out from two moments, and the second room came out a part of a row short.
	const to: Geom | undefined = size ? (() => { const m = room(v), el = document.getElementById(`win-${id}`); return o && { x: o.x, y: o.y, w: Math.ceil(size[0] * m.ch + (el?.offsetWidth ?? o.w) - m.width) + 1, h: Math.ceil(size[1] * m.line + (el?.offsetHeight ?? o.h) - m.height) + 1 }; })() : given.get(id);
	if (o && to && !o.minimized && !o.maximized && !o.snap && !wm$.get().compact) {
		v.temp = !!size;
		const area = wm$.get().area, w = Math.min(to.w, area.w), h = Math.min(to.h, area.h);
		const g = { x: clamp(to.x, 0, area.w - w), y: clamp(to.y, 0, area.h - h), w, h };      // (a window that grows is moved back into the page, so its corner can be taken; the user's own place comes back with their size)
		asked.set(id, g);
		wm.resize(id, g);
	}
	tell(v);
}

// The requests an app has out to a brain (what it asked by itself, a click or a timer): a mark on the window, and a text for a screen reader. A message carries a `seq`: only a newer one counts.
let busySeq = 0, busyApps: Record<string, number> = {};
function paintBusy(v: View) {
	const n = busyApps[v.name] || 0;
	wm.update(wid(v.id), { status: n ? "busy" : undefined });
	v.body.setAttribute("aria-description", n ? `Waiting for a brain: ${n} request${n === 1 ? "" : "s"} out` : "");
}
function busyIn(b: any, snapshot: boolean) {
	if (!b || !(snapshot ? b.seq >= busySeq : b.seq > busySeq)) return;
	busySeq = b.seq; busyApps = b.apps || {};
	views.forEach(paintBusy);
}

// ---- what a window's menu (its Dock tile's, the top bar's) adds: undo of the last change, and remove an app (both undone by the first) ----
async function undoLast() {
	try { say("note", (await api("/api/desk_undo", {})).said); } catch (e) { warn(e as Error); }
}
async function removeApp(name: string, title: string) {
	try { await api("/api/desk_remove", { name }); say("note", WORDS.removed(title)); } catch (e) { warn(e as Error); }
}
/** What the Dock's tile menu asks (dockstrip.tsx `act`): the same two actions as a window's menu. The app is named by its tile's id, and only an installed one can be removed. */
export const dockUndo = () => void undoLast();
export function dockRemove(tile: string) {
	const app = tmk.apps.find((a) => `tmk-${a.name}` === tile && a.installed);
	if (app) void removeApp(app.name, app.title);
}
/** Added by build (vite.config.ts) to unkernel's window items, before Close Window: for every window, Undo; for an app's, Remove. */
export function windowActions(id: string): MenuEntry[] {
	const v = views.get(id.replace(/^tmk-/, "")), app = v && tmk.apps.find((a) => a.name === v.name && a.installed);
	return [{ label: WORDS.undo, run: () => void undoLast() }, ...(app ? [{ label: WORDS.removeApp(app.title), run: () => void removeApp(app.name, app.title) }] : [])];
}

// ---- the look: tmk's theme and fonts on unkernel's variables ----
// The server makes the sheet (tmk/theme.py `desk_css`) from the Omarchy theme and /etc/style. It is a <link> at the end of the head (the content policy allows no inline style, and a rule of the
// same weight as theirs wins by coming after it), asked for again with the server's stamp when the look changes. The page's scheme follows the theme's (light or dark), else the system's.
const sheet = document.createElement("link");
sheet.addEventListener("load", () => { tellScene(); setTimeout(() => tellScene(), 400); });      // (a new look is news for tmk's scene: how the windows are drawn; again when the glass and the colours have moved, 0.18 s)
let seenStamp: string | null = null;
function look(l: { stamp?: unknown; dark?: unknown } | undefined) {
	if (!l || typeof l.stamp !== "string" || l.stamp === seenStamp) return;
	seenStamp = l.stamp;
	sheet.rel = "stylesheet"; sheet.href = `/desk/theme.css?v=${encodeURIComponent(l.stamp)}`;
	if (!sheet.isConnected) document.head.append(sheet);
	(window as any).KW?.ui?.setTheme(typeof l.dark === "boolean" ? (l.dark ? "dark" : "light") : "auto");
}

/** What the server has now, as a snapshot: the apps, and the windows (the ones it lost are closed, the new ones opened). It changes neither the focus nor what is minimized. */
export async function sync(): Promise<void> {
	if (syncing) { again = true; return; }      // asked while one is on its way (a reconnect): its answer may be older than the ask, so once more
	syncing = true; queue = [];
	try {
		const d = await api("/api/desk", undefined, SYNC_MS);
		gen = typeof d.gen === "number" ? d.gen : gen;
		tmk.apps = d.apps ?? [];
		fkeys = d.config?.keys ?? {};
		busyIn(d.busy, true);
		markLevel(d.level);
		look(d.look);
		try { tmk.onApps(tmk.apps); } catch (e) { warn(e as Error); }      // the windows below do not wait for a list that went wrong
		tellScene();      // (the Dock's tiles follow the list, and the titles of the windows are the server's)
		const live = new Set<string>();
		for (const rec of d.windows ?? []) { live.add(rec.win); openRec(rec); const v = views.get(rec.win); if (v?.temp) setRoom(v, null); }      // (a snapshot says nothing of a room: the person's size shows)
		for (const win of [...views.keys()]) if (!live.has(win)) closeRec(win);
		for (const p of Object.values(slots)) if (p.win && !live.has(p.win)) closeRec(p.win);
	} catch (e) {
		if (![401, 403].includes((e as any).status)) warn(e as Error);      // a wrong token is said once, by the stream
	} finally {
		syncing = false;
		const todo = queue; queue = [];
		todo.forEach(onDesk);
		if (again) { again = false; void sync(); }
	}
}

/** The window `win` comes to the front and takes the keys: now when it is there, else when it opens (the stream's `open` may come before or after the answer that names it). */
const bring = (win: string) => { if (views.has(win)) wm.focus(wid(win)); else want.add(win); };

export async function openApp(name: string) {
	try { bring((await api("/api/desk_open", { name })).win); } catch (e) { warn(e as Error); }      // a click raises the window and gives it the keys
}

// A drawn UI (a card) is an ordinary window of the desktop (`ui:ID`, or `pin:NAME`), which follows its UI; its blocks fire through desk_event as an app's do. It does not take the focus (a person may be
// typing) unless the user's own act drew it (`own` on the event: a typed line's answer). A drawing that repeats what was printed (`view`) keeps one window per view: the one before it is closed.
const cardOf = new Map<string, string>();
async function card(ev: { ui: unknown; view?: unknown; own?: unknown }) {
	const id = String(ev.ui), view = typeof ev.view === "string" ? ev.view : "";
	try {
		const { win } = await api("/api/desk_open", { name: id.startsWith("pin:") ? id : `ui:${id}` });
		if (ev.own === true) bring(win);
		const old = view ? cardOf.get(view) : undefined;
		if (view) cardOf.set(view, win);
		if (old && old !== win) await api("/api/desk_close", { win: old });
	} catch (e) { warn(e as Error); }
}

// ---- the console: tmk's prompt and transcript as one window ----
const TITLE = document.title;
const log = h("div", { class: "tmk-log", role: "log" });
const prompt = makePrompt({ api, say: (cls, text) => say(cls, text), busy: () => busy, stop: () => { api("/api/cancel", {}).catch(warn); },
	submit: (line, files) => { if (asking) answered = asking.q; return api("/api/submit", { line, q: shownQ, ...(files.length ? { attachments: files } : {}) }); },
	refuse: (line) => (line === ":approve" && !asking ? WORDS.nothingAsked : null) });      // (what it would run must be on the page first)
const input = prompt.input;
const stopBtn = h("button", { type: "button", class: "tmk-stop", text: "Stop", hidden: true, onclick: () => api("/api/cancel", {}).catch(warn) }) as HTMLButtonElement;
/** The security level, as the status of the desk says it: `[open]` and the like, nothing at the default (as the terminal's status bar does). */
const levelMark = h("div", { class: "tmk-level", role: "status", hidden: true });
function markLevel(level: unknown) {
	const word = typeof level === "string" && level !== DEFAULT_LEVEL ? level.replace(/[^a-z]/g, "").slice(0, 12) : "";
	levelMark.textContent = word ? `[${word}]` : "";
	levelMark.hidden = !word;
}
const working = h("div", { class: "tmk-working", role: "status", hidden: true }, h("span", { class: "tmk-working-text" }), h("span", { class: "tmk-working-time" }));
let ready = false;      // the replay of what was said is over: before it a line does not scroll the log (nor lay it out), after it the log follows while the reader is at the end
// Following the end is the reader's choice, not a measurement at the time of a line: `pinned` is true until they scroll up, and true again when they come back to the end. A row that grows after it was appended (a status
// row changed in place, long output wrapping, a row laid out later) moves the end away with no scroll, so while pinned the log is put back at the end whenever a row, or the log, changes size.
let pinned = true, lastTop = 0;
const toEnd = () => { if (ready && pinned) log.scrollTop = log.scrollHeight; };
const grown = new ResizeObserver(toEnd);
grown.observe(log);
new MutationObserver((ms) => ms.forEach((m) => { m.addedNodes.forEach((n) => grown.observe(n as Element)); m.removedNodes.forEach((n) => grown.unobserve(n as Element)); })).observe(log, { childList: true });
log.addEventListener("scroll", () => {      // (the page's own move to the end lands within 40 px of it, and a hidden log has no scroll to say anything of)
	if (!log.clientHeight) return;
	if (log.scrollTop + log.clientHeight >= log.scrollHeight - 40) pinned = true; else if (log.scrollTop < lastTop) pinned = false;
	lastTop = log.scrollTop;
});
export const say = (cls: string, text: string, ...more: (string | Node)[]) => {
	const row = h("div", { class: `tmk-l ${cls}` }, text, ...more);
	log.append(row);
	while (log.childElementCount > LOG_MAX) log.firstElementChild!.remove();
	return row;
};
let busy = false, asking: any = null, held: any = null;
let answered = 0;      // the question that this page answered (a button, or a line typed while it was open): its end says nothing, the note is for a question that ended with no answer from here
let shownQ = 0, armTimer: ReturnType<typeof setTimeout> | undefined;      // the number of the question that counts as shown: the one before it, until the new one has been on screen ASK_ARM_MS (a person typing `:approve` when it comes is not answering it)
// While a turn runs (a brain's several rounds, a fetch, a build) what it is doing now and a clock stay above the prompt, in the placeholder and in the title; they go with the `done` event.
let busySince = 0, workText: string = WORDS.working, workTimer: ReturnType<typeof setInterval> | undefined;
function paintWorking() {
	const secs = Math.max(0, Math.floor((Date.now() - busySince) / 1000));
	working.firstElementChild!.textContent = workText;
	working.lastElementChild!.textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
}
function setBusy(on: boolean) {
	if (on && !busy) { busySince = Date.now(); workText = WORDS.working; }
	busy = on;
	stopBtn.hidden = working.hidden = !on;
	input.placeholder = on ? WORDS.workingPlaceholder : "";
	document.title = (on ? "⏳ " : "") + TITLE;
	clearInterval(workTimer);
	workTimer = on ? setInterval(paintWorking, 1000) : undefined;
	if (on) paintWorking();
	wm.update(CONSOLE, { status: on ? "busy" : undefined });
}
say("note", WORDS.greeting, h("a", { href: "/desk/licenses.md", target: "_blank", rel: "noopener" }, WORDS.licences), WORDS.licencesAfter);
const consoleEl = h("div", { class: "tmk-host tmk-console" }, log, levelMark, working, prompt.hints, prompt.chips, prompt.build(h("label", { class: "tmk-ps", text: TERMINAL.prompt }), stopBtn));
consoleEl.addEventListener("click", (e) => { if (!getSelection()?.toString() && e.target === log) input.focus(); });

export function openConsole(keys = true) {
	if (wm.get(CONSOLE)) { wm.focus(CONSOLE); if (keys) setTimeout(() => input.focus(), 0); return; }
	const meta = { id: TERMINAL.id, title: TERMINAL.title, icon: glyph(TERMINAL.icon, true), glyph: glyph(TERMINAL.icon, true) };
	wm.open({ id: CONSOLE, appId: TERMINAL.id, title: TERMINAL.title, meta: meta as never, content: consoleEl, ...terminalBox(), minW: 320, minH: 200, onFocus: () => follow(true) });
	if (keys) setTimeout(() => input.focus(), 50);
}

// A page's own errors are seen nowhere else (the top bar's error button is hidden): they are said here.
const KW = (window as any).KW;
const problem = (e: { message: string }) => { try { say("err", WORDS.pageError + e.message); } catch { /* the log itself is the problem */ } tellScene(); };
if (KW) { KW.errors.forEach(problem); KW.onError = problem; }

/** The Terminal in sight for a question (opened, restored, raised). It takes the keys unless a person has them somewhere else: in a field or a window of their own. */
function showConsole() {
	const at = document.activeElement;
	keep = at && !consoleEl.contains(at) && at.matches("input, textarea, select, [contenteditable], iframe") ? at : null;      // (a person typing: a field or a face; the focus on a window's frame or a Dock button is no typing)
	openConsole(!keep);
}

/** The buttons of the question that is open: they send its answer lines, as typing them does, once the question has been on the screen long enough to count as shown (`shownQ`). */
let answerButtons: HTMLButtonElement[] = [];
function endAnswers() { for (const b of answerButtons) b.disabled = true; answerButtons = []; }
async function answer(q: number, text: string) {
	if (shownQ !== q) return;
	answered = q;
	const mine = answerButtons;
	endAnswers();      // (one answer to a question)
	try { await api("/api/submit", { line: text, q }); } catch (e) { if (asking?.q === q) { answerButtons = mine; for (const b of mine) b.disabled = false; } warn(e as Error); }      // (not sent: the question is still open, and they work again)
}

/** A question of tmk's (a held list, a host): all that a question's window shows, in the Terminal, with the words that answer it and a button for each. */
let raisedQ = 0;      // the question whose window was brought to the front: the same one said again (the server restates what is open) does not bring it back over what a person put in front
function ask(ev: any) {
	endAnswers();
	if (!ev.q) { if (asking && answered !== asking.q) say("note", WORDS.askOver); asking = null; shownQ = 0; raisedQ = 0; clearTimeout(armTimer); return; }
	asking = ev;
	clearTimeout(armTimer);      // a question that replaces another waits its own half second, and the old one's number stays meanwhile (the server refuses it)
	const buttons = (ev.answers || []).map(([label, text]: string[]) => h("button", { type: "button", class: "tmk-answer", text: label, disabled: true, onclick: () => void answer(ev.q, text) })) as HTMLButtonElement[];
	armTimer = setTimeout(() => { shownQ = ev.q; if (asking === ev && !answerButtons.length) { answerButtons = buttons; for (const b of buttons) b.disabled = false; } }, ASK_ARM_MS);
	say("ask", `${WORDS.asked} ${ev.why}`, h("ul", {}, ...(ev.brief || []).map((b: string) => h("li", { text: b }))), h("pre", { text: ev.details }),
		h("div", {}, (ev.answers || []).map(([label, text]: string[]) => WORDS.answer(label, text)).join("    ")), h("div", { class: "tmk-answers" }, buttons));
	if (ev.q !== raisedQ) { raisedQ = ev.q; showConsole(); }
}

/** The output of a command, with its cmd, tokens and seconds under it. A page that a brain fetched is its raw material, not the answer: a closed summary of one line, the text one click away. */
function output(ev: any) {
	const text = String(ev.text);
	const meta = [ev.cmd, ev.tokens != null ? `${ev.tokens} tokens` : null, typeof ev.seconds === "number" ? `${ev.seconds.toFixed(2)} s` : null].filter(Boolean).join(" · ");
	const tail = meta ? h("div", { class: "tmk-meta", text: meta }) : null;
	if (ev.fold || (/^curl /.test(ev.cmd || "") && text.length > 1500))
		say("out", "", h("details", { class: "fold" }, h("summary", { text: WORDS.fetched(ev.cmd, text.split("\n").length, ev.chars || text.length) }), h("pre", { text })), tail);
	else say("out", text, tail);
}

let cause = "";      // the last error or status the turn said: what "did not finish cleanly" can name
function onEvent(ev: any) {
	switch (ev.type) {
		case "input": { if (!ev.via) { const [first, ...rest] = folded(String(ev.text)); say("in", `${TERMINAL.prompt} ${first}`, ...rest, ev.attachments?.length ? h("span", { class: "tmk-att", text: `  [${ev.attachments.join(", ")}]` }) : null); } } if (!ev.beside) { setBusy(true); cause = ""; } break;      // (a line typed in an app's bar belongs to that window: the Terminal does not echo it, as the TUI does not)
		case "output": if (!ev.q) output(ev); break;      // (the question window has the rest of a held answer's text; the log keeps its `ask`)
		case "say": say("say", `${ev.brain || "brain"}: ${ev.text}`); break;
		case "ui": if (ready) void card(ev); break;      // (not the replay of what was drawn before this page came)
		case "status": workText = String(ev.text); if (!ev.beside) cause = workText; paintWorking(); if (!busy || ev.beside) say("note", ev.text); break;
		case "error": say("err", ev.text); if (!ev.beside) cause = String(ev.text); break;
		case "ask": if (ready) ask(ev); else held = ev.q ? ev : null; break;      // a question that is over by the end of the replay is not shown
		case "done": if (!ev.beside) setBusy(false); if (ev.cancelled) say("note", WORDS.cancelled); else if (ev.ok === false) say("note", WORDS.unclean(cause.replace(/\s+/g, " ").slice(0, 200).replace(/[.\s]+$/, ""))); break;
	}
}

// ---- the event stream: fetch, not EventSource, because the token is a header ----
// The desktop's messages are not replayed, so a snapshot follows each connect. A new token means a new server: what this page knows of the old one goes.
let last = 0, streaming = false;
function takeToken(changed: boolean) {
	const m = /[#&]token=([^&]+)/.exec(location.hash);
	if (!m) return;
	const next = decodeURIComponent(m[1]);
	history.replaceState(null, "", location.pathname + location.search);
	if (next === token) return;
	token = next;
	sessionStorage.setItem("tmk-token", token);
	if (!changed) return;      // at load there is nothing of an old server yet
	forgetServer();
	void stream();      // a no-op while the loop runs: it picks the new token up itself
}
/** What this page knows of a server that is gone (a new token is a new server): its windows, its panels (a panel is in no `views`, and a new server counts its frames from 1: the old number would make every new frame of a panel look old), its counters. */
function forgetServer() {
	last = 0; gen = 0; queue = []; ready = false; held = asking = null; shownQ = raisedQ = 0; clearTimeout(armTimer);
	for (const win of [...views.keys()]) closeRec(win);
	for (const p of Object.values(slots)) if (p.win) closeRec(p.win);
	log.replaceChildren();
	setBusy(false);
}
takeToken(false);
window.addEventListener("hashchange", () => takeToken(true));

export async function stream(): Promise<void> {
	if (streaming) return;
	streaming = true;
	try { await streamLoop(); } finally { streaming = false; }
}

async function bootstrapToken() {
	const r = await fetch("/api/bootstrap", { cache: "no-store" });
	if (!r.ok) throw new Error(`Could not connect to tmk-os (${r.status}).`);
	const d = await r.json();
	if (typeof d.token !== "string" || !d.token) throw new Error("tmk-os did not provide an access token.");
	token = d.token;
	sessionStorage.setItem("tmk-token", token);
}

async function streamLoop() {
	let wait = 500;
	let renewed = false;
	for (;;) {
		try {
			if (!token) await bootstrapToken();
			const r = await fetch(`/api/events?since=${last}`, { headers: { "X-TMK-Token": token, "Last-Event-ID": String(last) } });
			if (r.status === 401 || r.status === 403) {
				if (!renewed) {
					token = "";
					sessionStorage.removeItem("tmk-token");
					await bootstrapToken();
					renewed = true;
					forgetServer();      // (a token that is refused is a server that restarted: the page asked it for the new one by itself)
					continue;
				}
				setBusy(false); say("err", WORDS.noAccess); return;
			}
			renewed = false;
			if (!r.ok || !r.body) throw new Error(String(r.status));
			wait = 500;
			const rd = r.body.getReader(), dec = new TextDecoder();
			let buf = "";
			for (;;) {
				const { value, done } = await rd.read();
				if (done) break;
				buf += dec.decode(value, { stream: true });
				for (let i; (i = buf.indexOf("\n\n")) >= 0; ) {
					const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
					const name = /^event: (.+)$/m.exec(chunk)?.[1] ?? "message", data = /^data: (.*)$/m.exec(chunk)?.[1], id = /^id: (\d+)$/m.exec(chunk)?.[1];
					if (id) last = Math.max(last, +id);
					if (name === "ready") {
						if (!ready) {      // the replay of a first connect is over: a question that is still open is shown, and the reader is at the end (a reconnect leaves them where they are)
							ready = true;
							if (held) { ask(held); held = null; }
							pinned = true; toEnd();
						}
						void sync();
						tellScene(true);      // (a server that comes again has none of what this page said)
						api("/api/state").then((s) => { prompt.setHistory(s.history || []); }).catch(() => {});
					} else if (data) { try { const j = JSON.parse(data); if (name === "desk") onDesk(j); else if (name === "message") onEvent(j); } catch (e) { console.error("tmk message", e); } }
				}
			}
		} catch { /* the loop reconnects */ }
		await new Promise((r) => setTimeout(r, wait));
		wait = Math.min(wait * 2, 5000);
	}
}
