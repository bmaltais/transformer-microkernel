// The only glue between unkernel's desktop and a running tmk: the token, /api/*, the event stream, the windows.
// tmk's server decides what a window shows (frames); unkernel's window manager draws the window; tmk's own block renderer (tmk/web/blocks.js,
// the one the page of today uses) draws the blocks. Nothing here builds a command: a click is {win, rev, block, item, values}.
import { wm, wm$ } from "@unk/wm.ts";
import { block, h, setHost } from "@tmk/blocks";
import icons from "virtual:tmk-icons";

export interface TmkApp { name: string; title: string; about: string; icon: string; installed: boolean; open: boolean }
interface Frame { rev: number; title?: string; blocks: any[]; error?: string | null; keys?: string[] }
interface Rec { win: string; name: string; title: string; icon: string; w: number; h: number; trust?: string; frame: Frame }

export const tmk = { apps: [] as TmkApp[], onApps: (_: TmkApp[]) => {} };
export const CONSOLE = "tmk-console";

// ---- token and api (as tmk/web/app.js: the fragment is taken once, kept per tab, stripped from the address bar) ----
let token = sessionStorage.getItem("tmk-token") || "";
const m = /[#&]token=([^&]+)/.exec(location.hash);
if (m) { token = decodeURIComponent(m[1]); sessionStorage.setItem("tmk-token", token); history.replaceState(null, "", location.pathname + location.search); }
export async function api(path: string, body?: unknown): Promise<any> {
	const r = await fetch(path, { headers: { "X-TMK-Token": token, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) }, ...(body !== undefined ? { method: "POST", body: JSON.stringify(body) } : {}) });
	const d = await r.json().catch(() => ({}));
	if (!r.ok) throw new Error(d.error || `The request failed (${r.status}).`);
	return d;
}
const warn = (e: Error) => say("err", e.message);
setHost({ api, note: (t: string) => say("note", t) });

export const glyph = (name: string, label = "") => {
	const d = (icons as Record<string, string>)[name];
	return { svg: d ? `<path d="${d}" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>` : "", viewBox: "0 0 16 16" };
};

// ---- the windows of the apps ----
const views = new Map<string, { el: HTMLElement; rev: number; title: string; web: boolean; frame?: Frame }>();
const shownTitle = (v: { title: string; web: boolean }) => (v.web ? `${v.title} (web)` : v.title);   // the label of web text is words, not a colour

function paint(win: string, frame: Frame) {
	const v = views.get(win);
	if (!v || frame.rev < v.rev) return;
	v.rev = frame.rev; v.frame = frame;
	const ctx = { title: v.title, byIndex: true, fit: true, rev: () => v.rev,
		fire: (b: number, item: unknown, values: unknown, extra: object) => api("/api/desk_event", { win, rev: v.rev, block: b, item: item ?? null, values: values || {}, ...extra }).catch(warn) };
	const kids: HTMLElement[] = [];
	if (frame.error) kids.push(h("p", { class: "werr", text: frame.error }));
	frame.blocks.forEach((b, k) => kids.push(block(b, Number.isInteger(b.id) ? b.id : k, ctx)));
	v.el.replaceChildren(h("div", { class: "blocks" }, ...kids));
	if (frame.title && frame.title !== v.title) { v.title = frame.title; wm.update(`tmk-${win}`, { title: shownTitle(v) }); }
}

/** Where a new window goes: the first corner of a grid of places that no open window covers much, else a cascade. */
function place(w: number, hgt: number) {
	const { area } = wm$.get(), open = wm.list().filter((o) => !o.minimized);
	const covered = (x: number, y: number) => open.reduce((n, o) => n + Math.max(0, Math.min(x + w, o.x + o.w) - Math.max(x, o.x)) * Math.max(0, Math.min(y + hgt, o.y + o.h) - Math.max(y, o.y)), 0);
	let best = { x: 24 + 28 * open.length, y: 24 + 28 * open.length, c: Infinity };
	for (let y = 16; y + hgt <= area.h; y += 40) for (let x = 16; x + w <= area.w; x += 40) {
		const c = covered(x, y);
		if (c < best.c) best = { x, y, c };
	}
	return { x: best.x, y: best.y };
}

function openRec(rec: Rec) {
	const id = `tmk-${rec.win}`;
	const web = rec.trust === "web";
	let v = views.get(rec.win);
	if (v) { v.web = web; wm.update(id, { title: shownTitle(v) }); wm.focus(id); paint(rec.win, rec.frame); return; }
	const el = h("div", { class: "tmk-host tmk-app" });
	v = { el, rev: -1, title: rec.title, web };
	views.set(rec.win, v);
	const app = tmk.apps.find((a) => a.name === rec.name);
	const { area } = wm$.get(), w = Math.min(rec.w + 24, area.w - 32), hgt = Math.min(rec.h + 56, area.h - 32);
	wm.open({ id, appId: `tmk-${rec.name}`, title: shownTitle(v), meta: { id: `tmk-${rec.name}`, title: app?.title ?? rec.title, icon: glyph(rec.icon), glyph: glyph(rec.icon) } as never,
		content: el, w, h: hgt, ...place(w, hgt), minW: 220, minH: 160,
		onClose: () => { api("/api/desk_close", { win: rec.win }).catch(() => {}); return false; } });
	paint(rec.win, rec.frame);
}

function closeRec(win: string) { views.delete(win); wm.remove(`tmk-${win}`); }

/** The same keys as the page of today (tmk/web/desktop.js appKey): one the focused app's frame declares goes to the app. */
const NAMED: Record<string, string> = { Enter: "enter", Backspace: "backspace", Delete: "delete", Tab: "tab", " ": "space", ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown" };
function keyName(e: KeyboardEvent): string {
	if (e.ctrlKey && !e.altKey && !e.metaKey) return e.key.length === 1 && /[a-z]/i.test(e.key) ? `ctrl+${e.key.toLowerCase()}` : "";
	if (e.ctrlKey || e.altKey || e.metaKey) return "";
	return NAMED[e.key] || (e.key.length === 1 && e.key > " " && e.key <= "~" ? e.key : "");
}
document.addEventListener("keydown", (e) => {
	if (e.defaultPrevented || e.isComposing) return;
	const focus = document.activeElement as HTMLElement | null;
	const win = [...views].find(([, v]) => v.el.contains(focus));
	const name = keyName(e);
	if (!win || !name || /^(INPUT|TEXTAREA|SELECT)$/.test(focus!.tagName) || !(win[1].frame?.keys || []).includes(name)) return;
	e.preventDefault();
	api("/api/desk_event", { win: win[0], rev: win[1].rev, key: name }).catch(warn);
});

/** What the server has now, as a snapshot: the apps, and the windows (the ones it lost are closed, the new ones opened). */
export async function sync(): Promise<void> {
	const d = await api("/api/desk");
	tmk.apps = d.apps ?? [];
	tmk.onApps(tmk.apps);
	const live = new Set<string>();
	for (const rec of d.windows ?? []) { live.add(rec.win); openRec(rec); }
	for (const win of [...views.keys()]) if (!live.has(win)) closeRec(win);
}

export const openApp = (name: string) => api("/api/desk_open", { name }).catch(warn);

// ---- the console: tmk's prompt and transcript as one window ----
const log = h("div", { class: "tmk-log", role: "log" });
const input = h("input", { class: "tmk-line", type: "text", spellcheck: "false", autocomplete: "off", "aria-label": "Prompt" }) as HTMLInputElement;
const stopBtn = h("button", { type: "button", class: "tmk-stop", text: "Stop", hidden: true, onclick: () => api("/api/cancel", {}).catch(warn) }) as HTMLButtonElement;
const working = h("div", { class: "tmk-working", hidden: true });
const say = (cls: string, text: string, ...more: Node[]) => {
	const row = h("div", { class: `tmk-l ${cls}` }, text, ...more);
	log.append(row);
	log.scrollTop = log.scrollHeight;
	return row;
};
let hist: string[] = [], hi = -1, draft = "", busy = false;
function setBusy(on: boolean) {
	busy = on;
	stopBtn.hidden = working.hidden = !on;
	if (!on) working.textContent = "";
	wm.update(CONSOLE, { status: on ? "busy" : undefined });
}
async function send() {
	const line = input.value.trim();
	if (!line) return;
	try {
		await api("/api/submit", { line });
		if (hist[hist.length - 1] !== line) hist.push(line);
		input.value = ""; hi = -1;
	} catch (e) { say("err", (e as Error).message); }
}
input.addEventListener("keydown", (e) => {
	if (e.key === "Enter") { e.preventDefault(); void send(); }
	else if ((e.key === "ArrowUp" || e.key === "ArrowDown") && !e.shiftKey && !e.ctrlKey && !e.altKey && hist.length) {
		e.preventDefault();
		if (hi < 0) { draft = input.value; hi = hist.length; }
		hi = Math.max(0, Math.min(hist.length, hi + (e.key === "ArrowUp" ? -1 : 1)));
		input.value = hi >= hist.length ? draft : hist[hi];
		if (hi >= hist.length) hi = -1;
	}
});
say("note", "tmk's desktop. ", h("a", { href: "/desk/licenses.md", target: "_blank", rel: "noopener" }, "Licences"), " of this page: MIT, and its packages.");
const consoleEl = h("div", { class: "tmk-host tmk-console" }, log, working,
	h("div", { class: "tmk-prompt" }, h("label", { class: "tmk-ps", text: "tmk>" }), input, stopBtn));
consoleEl.addEventListener("click", (e) => { if (!getSelection()?.toString() && e.target === log) input.focus(); });

export function openConsole() {
	if (wm.get(CONSOLE)) { wm.focus(CONSOLE); setTimeout(() => input.focus(), 0); return; }
	wm.open({ id: CONSOLE, appId: "tmk-terminal", title: "Terminal", meta: { id: "tmk-terminal", title: "Terminal", icon: glyph("console"), glyph: glyph("console") } as never, content: consoleEl, w: 600, h: 400, x: 16, y: 16, minW: 320, minH: 200 });
	setTimeout(() => input.focus(), 50);
}

const ASK = "tmk is asking a security question. Answer it in the terminal (tmk --tui) or on the old page (open / instead of /desk/): this page does not draw it yet.";
function onEvent(ev: any) {
	switch (ev.type) {
		case "input": say("in", `tmk> ${ev.text}`); if (!ev.beside) setBusy(true); break;
		case "output": if (!ev.q) say("out", String(ev.text)); break;
		case "say": say("say", `${ev.brain || "brain"}: ${ev.text}`); break;
		case "status": working.textContent = ev.text; if (!busy || ev.beside) say("note", ev.text); break;
		case "error": say("err", ev.text); break;
		case "ask": if (ev.q) say("note", ASK); break;
		case "done": if (!ev.beside) setBusy(false); if (ev.cancelled) say("note", "Cancelled."); else if (ev.ok === false) say("note", "The turn did not finish cleanly."); break;
	}
}

function onDesk(msg: any) {
	switch (msg.type) {
		case "open": openRec(msg.win); break;
		case "frame": { const v = views.get(msg.win); if (v) { v.web = msg.trust === "web"; wm.update(`tmk-${msg.win}`, { title: shownTitle(v) }); } paint(msg.win, msg.frame); break; }
		case "close": closeRec(msg.win); break;
		case "config": tmk.apps = msg.apps ?? tmk.apps; tmk.onApps(tmk.apps); break;
	}
}

/** The event stream: fetch, not EventSource, because the token is a header (as in app.js). The desktop's messages are not replayed, so a snapshot follows each connect. */
export async function stream(): Promise<void> {
	let last = 0, wait = 500;
	for (;;) {
		try {
			const r = await fetch(`/api/events?since=${last}`, { headers: { "X-TMK-Token": token, "Last-Event-ID": String(last) } });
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
					if (name === "ready") { sync().catch(warn); api("/api/state").then((s) => { hist = s.history || hist; }).catch(() => {}); }
					else if (data) { try { const j = JSON.parse(data); if (name === "desk") onDesk(j); else if (name === "message") onEvent(j); } catch (e) { console.error("tmk message", e); } }
				}
			}
		} catch { /* the loop reconnects */ }
		await new Promise((r) => setTimeout(r, wait));
		wait = Math.min(wait * 2, 5000);
	}
}
