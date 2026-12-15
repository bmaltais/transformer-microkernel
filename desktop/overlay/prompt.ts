// The Terminal's prompt (as the terminal's tmk/tui_prompt.py): a textarea that grows with its text, history by rows, Ctrl+R, a big paste as a token,
// pictures and files as chips, and the ghost text and hint of the input bar. The limits and the token are those of tmk/composer.py (tests/test_composer.py reads them from here).
import { h } from "@tmk/blocks";
import { ATTACH_BYTES, ATTACH_MAX, BAR_MS, WORDS } from "@own/settings.ts";

const MAX_TEXT = 200_000, FOLD_AT_LINES = 8, FOLD_AT_CHARS = 2000;
const TOKEN = /\[Pasted text #([0-9]{1,9}) (?:\+[0-9]+ lines?|[0-9]+ characters)\]/g;
const chars = (t: string) => [...t].length;
const plain = (t: string) => t.replace(/\r\n?|[\v\f\x85\u2028\u2029]/g, "\n");
const isBig = (t: string) => t.split("\n").length > FOLD_AT_LINES || chars(t) > FOLD_AT_CHARS;
const holdsToken = (t: string) => t.search(TOKEN) >= 0, isToken = (t: string) => t.trim().replace(TOKEN, "") === "" && t.trim() !== "";
const lcp = (a: string[]) => a.reduce((p, c) => { let k = 0; while (k < p.length && p[k] === c[k]) k++; return p.slice(0, k); });

export interface PromptHost {
	api(path: string, body?: unknown, until?: AbortSignal): Promise<any>;
	say(cls: string, text: string): void;
	busy(): boolean;
	stop(): void;
	/** Sends one line (and its files) to the server: the Terminal's own, or the bar of an app's window (its `line`). Rejects with the server's sentence. */
	submit(line: string, files: { name: string; mime: string; data: string }[]): Promise<void>;
	/** A reason why a line may not go now (it would answer nothing), else null. */
	refuse(line: string): string | null;
}
interface Pending { name: string; mime: string; data: string; size: number }

/** A long input shows its first lines in the transcript and the rest one click away. */
export function folded(text: string): (string | Node)[] {
	const lines = text.split("\n");
	if (lines.length <= FOLD_AT_LINES && text.length <= FOLD_AT_CHARS) return [text];
	let cut = -1;
	for (let k = 0; k < 3; k++) { const i = text.indexOf("\n", cut + 1); if (i < 0) { cut = text.length; break; } cut = i; }
	cut = Math.min(cut, 300);
	const hidden = lines.length - text.slice(0, cut).split("\n").length;
	return [text.slice(0, cut), h("details", { class: "fold" }, h("summary", { text: hidden > 0 ? `+${hidden} line${hidden === 1 ? "" : "s"}` : `+${text.length - cut} characters` }),
		h("pre", { text: text.slice(cut).replace(/^\n/, "") }))];
}

/** The lines typed on this page, oldest first: ONE list for the Terminal's prompt and the bar of every app window, so a line typed in either is in the other's Up-arrow (the server's `history` fills it). */
const hist: string[] = [];

/** `files: false` is the bar of an app's window: no pictures or files, and none of the page's drops and pastes (the Terminal's prompt takes those). */
export function makePrompt(host: PromptHost, { files: withFiles = true, label = "Prompt" } = {}) {
	const input = h("textarea", { class: "tmk-line", rows: "1", spellcheck: "false", autocomplete: "off", "aria-label": label }) as HTMLTextAreaElement;
	const ghostEl = h("div", { class: "tmk-ghost", "aria-hidden": "true" }), probe = h("textarea", { class: "tmk-line tmk-probe", rows: "1", tabindex: "-1", "aria-hidden": "true" }) as HTMLTextAreaElement;
	const field = h("div", { class: "tmk-field" }, ghostEl, input, probe), chips = h("div", { class: "tmk-chips" }), hints = h("div", { class: "tmk-hints", "aria-live": "polite" });
	const file = h("input", { type: "file", multiple: "", hidden: true }) as HTMLInputElement;
	const attach = h("button", { type: "button", class: "tmk-attach", title: WORDS.attach, "aria-label": WORDS.attach, text: "+", onclick: () => file.click() });
	let hi = -1, draft = "", pending: Pending[] = [], ghost = "", barTimer: ReturnType<typeof setTimeout> | undefined, barSeq = 0, barFetch: AbortController | undefined, pasteN = 0;
	const pastes = new Map<number, string>();      // token number -> the text it stands for
	const search = { on: false, q: "", at: 0, saved: "" };
	const note = (t: string) => host.say("err", t);

	const pasteToken = (text: string) => {
		const n = ++pasteN, more = text.split("\n").length - 1;
		pastes.set(n, text);
		return `[Pasted text #${n} ${more ? `+${more} line${more === 1 ? "" : "s"}` : `${chars(text)} characters`}]`;
	};
	const expand = (text: string) => text.replace(TOKEN, (m, n) => (pastes.has(+n) ? pastes.get(+n)! : m));      // one pass: a token inside a pasted text stays as it is
	const hasSelection = () => (getSelection() || "").toString() !== "" || input.selectionStart !== input.selectionEnd;

	// ---- the height: one row is as tall as an input was; more rows make it taller, up to 40% of the window, and then it scrolls ----
	const rowsHeight = (t: string) => { probe.style.width = input.clientWidth + "px"; probe.value = t; return probe.scrollHeight; };
	function grow() {
		const keep = input.scrollTop, win = (input.closest(".tmk-console, .tmk-app") as HTMLElement | null)?.clientHeight || window.innerHeight;
		input.style.height = "";
		const one = input.offsetHeight, full = input.scrollHeight + input.offsetHeight - input.clientHeight, cap = Math.max(one, Math.round(win * 0.4));
		if (full > one) input.style.height = Math.min(full, cap) + "px";
		input.scrollTop = keep;
	}
	function setPrompt(text: string) { input.value = text; grow(); paintGhost(); }
	const toEnd = () => input.setSelectionRange(input.value.length, input.value.length);
	const onFirstRow = () => rowsHeight(input.value.slice(0, input.selectionStart)) <= rowsHeight("x");
	const onLastRow = () => rowsHeight(input.value.slice(0, input.selectionStart)) >= rowsHeight(input.value);
	function firstRowEnd(t: string) {      // the end of the first row of a recalled text: Up from there goes on to the next entry
		const nl = t.indexOf("\n"), one = rowsHeight("x");
		let lo = 0, top = nl < 0 ? t.length : nl;
		if (rowsHeight(t.slice(0, top)) <= one) return top;
		while (top - lo > 1) { const mid = (lo + top) >> 1; if (rowsHeight(t.slice(0, mid)) <= one) lo = mid; else top = mid; }
		return lo;
	}
	function insert(text: string) {      // at the caret, over the selection; the browser keeps it for Ctrl+Z
		input.focus();
		if (!document.execCommand("insertText", false, text)) { input.setRangeText(text, input.selectionStart, input.selectionEnd, "end"); input.dispatchEvent(new Event("input", { bubbles: true })); }
	}

	// ---- the input bar: grey text after the cursor and a hint, only for one typed line with the caret at its end (as the terminal's) ----
	const ready = () => !!input.value && !input.value.includes("\n") && input.selectionStart === input.value.length && input.selectionEnd === input.value.length && !search.on;
	function paintGhost() {
		const text = input.value;
		ghostEl.replaceChildren();
		if (!ghost || !ready() || !ghost.startsWith(text) || ghost.length === text.length) return;      // typing along the ghost keeps it
		ghostEl.append(h("span", { class: "typed", text }), ghost.slice(text.length));
	}
	function askBar() {
		clearTimeout(barTimer);
		barFetch?.abort();      // a text that is no longer the newest must not hold one of the browser's few connections to this host
		const text = input.value, seq = ++barSeq;
		if (!ready() || host.busy()) { ghost = ""; hints.textContent = search.on ? hints.textContent : ""; return; }
		barTimer = setTimeout(async () => {
			let a: { ghost?: string; hint?: string } = {};
			const mine = barFetch = new AbortController();
			try { a = await host.api("/api/bar?text=" + encodeURIComponent(text), undefined, mine.signal); } catch { return; }      // (the bar is a help: nothing is said of a failure)
			if (seq !== barSeq || input.value !== text || !ready()) return;
			ghost = a.ghost || ""; hints.textContent = a.hint || "";
			paintGhost();
		}, BAR_MS);
	}
	function take(word = false) {      // the ghost (or its first word) goes into the text; false when there is none to take now
		if (!ready() || !ghost.startsWith(input.value) || ghost.length === input.value.length) return false;
		const rest = ghost.slice(input.value.length), text = word ? (/^\s*\S+/.exec(rest) || [rest])[0] : rest;
		insert(text);
		return true;
	}
	input.addEventListener("input", () => { hints.textContent = ""; grow(); paintGhost(); askBar(); });
	input.addEventListener("click", () => paintGhost());
	input.addEventListener("keyup", (e) => { if (e.key.startsWith("Arrow") || e.key === "Home" || e.key === "End") paintGhost(); });

	// ---- send ----
	async function send() {
		const typed = input.value;
		if (!typed.trim()) return;
		const text = expand(typed), n = chars(text), why = host.refuse(text.trim());
		if (why) { note(why); return; }
		if (n > MAX_TEXT) { note(WORDS.tooLong(MAX_TEXT, n)); return; }
		const files = [...pending];
		try {
			await host.submit(text, files.map(({ name, mime, data }) => ({ name, mime, data })));
			if (hist[hist.length - 1] !== text) hist.push(text);
			if (input.value.startsWith(typed)) setPrompt(input.value.slice(typed.length));      // only what was sent goes: what was typed or attached while the answer was on its way stays
			hi = -1;
			pending = pending.filter((p) => !files.includes(p));
			paintChips();
		} catch (e) { note((e as Error).message); }
	}

	// ---- paste: a big one is a token ----
	let cutText: string | null = null;      // what was last cut or copied from the prompt (put back here, its tokens go on standing for their texts)
	input.addEventListener("paste", (e) => {
		const cd = e.clipboardData;
		if (!cd || cd.files.length) return;      // files are attached (below)
		const text = plain(cd.getData("text/plain"));
		if (!text) return;
		e.preventDefault();
		const back = text === cutText && [...text.matchAll(TOKEN)].some((m) => pastes.has(+m[1]));
		if (!back && (isBig(text) || (holdsToken(text) && !isToken(text)))) { insert(pasteToken(text)); return; }      // words that read like a token stay words inside one
		insert(text);
	});
	for (const kind of ["cut", "copy"]) input.addEventListener(kind, () => { cutText = input.value.slice(input.selectionStart, input.selectionEnd); });

	// A token goes whole: Backspace or Delete beside it or inside it, or a selection that touches it, takes all of it.
	function dropToken(back: boolean) {
		let a = input.selectionStart, b = input.selectionEnd;
		for (const m of input.value.matchAll(TOKEN)) {
			const s0 = m.index!, e0 = s0 + m[0].length;
			if (!pastes.has(+m[1])) continue;
			if (a === b ? (back ? s0 < a && a <= e0 : s0 <= a && a < e0) : s0 < b && a < e0) { a = Math.min(a, s0); b = Math.max(b, e0); }
		}
		if (a === input.selectionStart && b === input.selectionEnd && a === b) return false;
		input.setSelectionRange(a, b);
		document.execCommand("delete");
		return true;
	}

	// ---- Tab ----
	async function complete() {
		const v = input.value, at = input.selectionStart, from = v.lastIndexOf("\n", at - 1) + 1, cut = v.slice(from, at), text = cut.length > 1000 ? "x " + cut.slice(-1000) : cut;
		let c: string[] = [];
		try { c = (await host.api("/api/complete?text=" + encodeURIComponent(text))).candidates || []; } catch (e) { note((e as Error).message); return; }
		if (input.value !== v || input.selectionStart !== at) return;
		hints.textContent = c.length > 1 ? c.slice(0, 40).join("  ") + (c.length > 40 ? "  …" : "") : "";
		if (!c.length) return;
		const word = /\S*$/.exec(text)![0], pre = lcp(c);
		if (pre.length >= word.length) { input.setRangeText(pre + (c.length === 1 && !pre.endsWith("/") ? " " : ""), at - word.length, at, "end"); grow(); }
	}

	// ---- history: Up and Down by rows, Ctrl+R ----
	const recalled = (text: string) => setPrompt(holdsToken(text) ? pasteToken(text) : text);      // what reads like a token there is never one of ours (those went out in full)
	function recall(older: boolean) {
		if (older) { if (hi < 0) { draft = input.value; hi = hist.length; } hi = Math.max(0, hi - 1); } else hi++;
		const back = hi >= hist.length;
		if (back) hi = -1;
		if (back) setPrompt(draft); else recalled(hist[hi]);
		const at = older ? firstRowEnd(input.value) : input.value.length;
		input.setSelectionRange(at, at);
	}
	const searchPaint = (found: boolean) => { hints.textContent = `(reverse search) '${search.q}'${found ? "" : "  no match"}`; };
	function searchFind(from: number) {
		for (let k = Math.min(from, hist.length - 1); k >= 0; k--) if (hist[k].includes(search.q)) { search.at = k; recalled(hist[k]); return searchPaint(true); }
		searchPaint(false);
	}
	function searchEnd(restore: boolean) {
		search.on = false;
		hints.textContent = "";
		if (restore) setPrompt(search.saved); else hi = -1;
		toEnd();
	}
	function searchKey(e: KeyboardEvent) {
		if (e.isComposing) return;
		if (e.ctrlKey && e.key === "r") { e.preventDefault(); searchFind(search.at - 1); return; }
		if (e.key === "Escape" || (e.ctrlKey && (e.key === "g" || e.key === "c"))) { e.preventDefault(); searchEnd(true); return; }
		if (e.key === "Backspace") { e.preventDefault(); search.q = search.q.slice(0, -1); searchFind(search.at); return; }
		if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); search.q += e.key; searchFind(search.at); return; }
		if (["Shift", "Control", "Alt", "Meta"].includes(e.key)) return;
		if (e.key === "Enter") e.preventDefault();
		searchEnd(false);
	}

	input.addEventListener("keydown", (e) => {
		if (search.on) return searchKey(e);
		const plainKey = !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey, ctrl = e.ctrlKey && !e.altKey && !e.metaKey, composing = e.isComposing || e.keyCode === 229;      // (an Enter that ends an IME composition is not a send)
		const caret = input.selectionStart === input.selectionEnd;
		if (e.key === "Enter") {
			if (composing) return;
			e.preventDefault();
			if (e.shiftKey || e.altKey) insert("\n"); else void send();
		} else if (ctrl && !e.shiftKey && e.key === "j") { e.preventDefault(); insert("\n"); }
		else if (ctrl && !e.shiftKey && e.key === "r") { e.preventDefault(); Object.assign(search, { on: true, q: "", at: hist.length, saved: input.value }); ghost = ""; paintGhost(); searchPaint(true); }
		else if (ctrl && !e.shiftKey && e.key === "c") {
			if (hasSelection()) return;
			e.preventDefault();
			if (host.busy()) host.stop(); else { setPrompt(""); hi = -1; }
		} else if ((e.key === "Backspace" || e.key === "Delete") && !e.metaKey && !composing) { if (dropToken(e.key === "Backspace")) e.preventDefault(); }
		else if (plainKey && e.key === "ArrowUp" && hist.length && caret && onFirstRow()) { e.preventDefault(); recall(true); }
		else if (plainKey && e.key === "ArrowDown" && hi >= 0 && caret && onLastRow()) { e.preventDefault(); recall(false); }
		else if (plainKey && (e.key === "ArrowRight" || e.key === "End") && caret && take()) e.preventDefault();      // the terminal's keys for the ghost
		else if (ctrl && e.key === "ArrowRight" && caret && take(true)) e.preventDefault();
		else if (plainKey && e.key === "Tab" && input.value.trim()) { e.preventDefault(); void complete(); }
	});
	input.addEventListener("blur", () => { if (search.on) searchEnd(false); });
	window.addEventListener("resize", grow);

	// ---- pictures and files: chips; sent with the line ----
	const toBase64 = (f: File) => new Promise<string>((ok, no) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1] || ""); r.onerror = () => no(new Error(WORDS.unreadable(f.name))); r.readAsDataURL(f); });
	async function addFiles(files: File[]) {
		for (const f of files) {
			if (pending.length >= ATTACH_MAX) { note(WORDS.tooMany(ATTACH_MAX)); break; }
			if (pending.reduce((a, p) => a + p.size, f.size) > ATTACH_BYTES) { note(WORDS.tooBig(f.name, ATTACH_BYTES)); continue; }
			try {
				const ext = (f.type.split("/")[1] || "bin").split(";")[0];
				pending.push({ name: f.name || `pasted-${Date.now()}.${ext}`, mime: f.type.split(";")[0] || "application/octet-stream", data: await toBase64(f), size: f.size });
			} catch (e) { note((e as Error).message); }
		}
		paintChips();
	}
	function paintChips() {
		chips.replaceChildren(...pending.map((p, k) => h("span", { class: "chip" }, `${p.name} (${Math.max(1, Math.round(p.size / 1024))} KB)`,
			h("button", { type: "button", text: "×", "aria-label": WORDS.removeFile(p.name), onclick: () => { pending.splice(k, 1); paintChips(); input.focus(); } }))));
	}
	file.addEventListener("change", () => { void addFiles([...(file.files ?? [])]); file.value = ""; });
	const hasFiles = (e: DragEvent) => !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
	const row = h("div", { class: "tmk-prompt" });
	// Pictures and files go to the prompt from anywhere on the page but an app: not into a window of an app, and not into another field (a form's input is the app's, not ours).
	const mine = (t: EventTarget | null) => { const el = t instanceof Element ? t : null; return !el || (!el.closest(".tmk-app") && (el === input || !el.closest("input, textarea, select, [contenteditable]"))); };
	const own = (t: EventTarget | null) => !(t instanceof Element) || !t.closest("input[type=file]");      // (a file input takes what is dropped on it itself; anywhere else a drop that nobody takes would open the file in the page)
	if (withFiles) {
		document.addEventListener("dragover", (e) => { if (!hasFiles(e)) return; if (mine(e.target)) { e.preventDefault(); row.classList.add("drop"); } else if (own(e.target)) { e.preventDefault(); row.classList.remove("drop"); } });
		document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) row.classList.remove("drop"); });
		document.addEventListener("drop", (e) => { if (!hasFiles(e)) return; row.classList.remove("drop"); if (mine(e.target)) { e.preventDefault(); void addFiles([...e.dataTransfer!.files]); } else if (own(e.target)) e.preventDefault(); });
		document.addEventListener("paste", (e) => { const files = e.clipboardData && mine(e.target) ? [...e.clipboardData.files] : []; if (files.length) { e.preventDefault(); void addFiles(files); } });
	}

	return { chips, hints, row, field, file, attach, input, send, grow, dispose: () => window.removeEventListener("resize", grow), setHistory: (l: string[]) => { hist.splice(0, hist.length, ...l); }, setPrompt,
		/** The row of the prompt: the label, the field, the buttons (`...more`). */
		build(label: HTMLElement, ...more: HTMLElement[]) { row.append(label, field, ...(withFiles ? [attach, file] : []), ...more); return row; } };
}
