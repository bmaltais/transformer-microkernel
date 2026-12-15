// How the desktop looks as a whole, said to tmk (`desk_scene`): which windows there are, where each is, which one is on top of which, which has the focus, the page's size, the Dock's tiles and the
// last errors of the page. `uifiles.desktop` reads it as `/sys/ui/desktop`, for a brain that must find a covered window without the user describing the screen. Only the manager's own state and
// the Dock's labels are read (no pixels); a window's title is said for the windows that tmk does not know (the Terminal, the page's own), tmk's windows have theirs from the server.
import { drawnGeom, isVisible, wm, wm$ } from "@unk/wm.ts";
import { PAGE } from "@tmk/blocks";
import { SCENE_MAX, SCENE_MS } from "@own/settings.ts";

type Post = (path: string, body: unknown) => Promise<unknown>;
const cut = (t: unknown, n: number) => String(t ?? "").slice(0, n);
const whole = (n: number) => Math.round(Number.isFinite(n) ? n : 0);

/** The scene as it is now: the windows from the bottom up (the manager's order), each at the place it is drawn (a maximized or snapped one at its tile), and what is not a window. */
export function scene() {
	const s = wm$.get(), byId = new Map(s.windows.map((w) => [w.id, w])), listed = new Set(s.order);
	const ids = [...s.order.filter((id) => byId.has(id)), ...s.windows.map((w) => w.id).filter((id) => !listed.has(id))].slice(-SCENE_MAX.windows);
	const wins = ids.map((id) => {
		const w = byId.get(id)!, g = drawnGeom(w, s);
		return { id, t: cut(w.title, SCENE_MAX.title), x: whole(g.x), y: whole(g.y), w: whole(g.w), h: whole(g.h), min: !!w.minimized, max: !!w.maximized, shown: isVisible(w, s) };
	});
	const tiles = [...document.querySelectorAll<HTMLElement>("#dock .dock-tile")].map((e) => cut(e.dataset.label || e.getAttribute("aria-label"), SCENE_MAX.tile));
	const errors = (((window as any).KW?.errors ?? []) as { message?: unknown }[]).slice(-SCENE_MAX.errors).map((e) => cut(e.message, SCENE_MAX.text));
	return { page: PAGE, area: { w: whole(s.area.w), h: whole(s.area.h) }, compact: !!s.compact, focused: wm.focused() ?? "", wins, dock: tiles.slice(0, SCENE_MAX.dock), errors };
}

/** Said SCENE_MS after the last change of the windows (or of what asks for it: `tell`), and only when it differs from what was said last. `tell(true)` says it again whatever it was (a page
 * that comes back, or meets a server again: the server keeps only what it was told, the newest page's). A page that is hidden never says it, forced or not (the server reads the newest page's:
 * a tab in the background must not become the desktop that a brain sees); the force waits, and the page's return says it (`visibilitychange`, bridge.ts). */
export function watchScene(post: Post, fail: (e: Error) => void) {
	let timer: number | undefined, said = "", force = false, busy = false, next = "";
	const send = async () => {
		if (busy) return;
		busy = true;
		try { while (next) { const body = next; next = ""; try { await post("/api/desk_scene", JSON.parse(body)); } catch (e) { fail(e as Error); } } } finally { busy = false; }
	};
	const tell = (again = false) => {
		force ||= again;
		clearTimeout(timer);
		timer = window.setTimeout(() => {
			if (document.hidden) return;      // (`force` stays: the page says it when it is seen again)
			const body = JSON.stringify(scene());
			if (body === said && !force) return;
			said = body; force = false; next = body;
			void send();
		}, SCENE_MS);
	};
	wm$.subscribe(() => tell());
	return tell;
}
