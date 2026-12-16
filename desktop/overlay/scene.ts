// How the desktop looks as a whole, said to tmk (`desk_scene`): which windows there are, where each is, which one is on top of which, which has the focus, the page's size, the Dock's tiles and the
// last errors of the page. `uifiles.desktop` reads it as `/sys/ui/desktop`, for a brain that must find a covered window without the user describing the screen. Only the manager's own state and
// the Dock's labels are read (no pixels); a window's title is said for the windows that tmk does not know (the Terminal, the page's own), tmk's windows have theirs from the server. How a window and the
// desktop look is measured here with getComputedStyle, as drawn (never copied from /etc/style: a setting that draws nothing must show as no change).
import { drawnGeom, isVisible, wm, wm$ } from "@unk/wm.ts";
import { PAGE } from "@tmk/blocks";
import { SCENE_MAX, SCENE_MS, SHADOW_BLUR } from "@own/settings.ts";

type Post = (path: string, body: unknown) => Promise<unknown>;
const cut = (t: unknown, n: number) => String(t ?? "").slice(0, n);
const whole = (n: number) => Math.round(Number.isFinite(n) ? n : 0);

const px = (v: string) => Math.max(0, Math.round(parseFloat(v) || 0));
/** A colour of the page as [r, g, b, a] (0 to 255): the canvas resolves whatever CSS the computed value is (oklch, color-mix, light-dark). */
const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
function rgba(color: string): number[] {
	if (!ctx) return [0, 0, 0, 0];
	ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = "#000"; ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
	return [...ctx.getImageData(0, 0, 1, 1).data];
}
/** A colour as the server takes it: sRGB hex ("#rrggbb", with an alpha "#rrggbbaa"), "transparent" with none. */
const hex = (color: string) => { const [r, g, b, a] = rgba(color); return a === 0 ? "transparent" : "#" + [r, g, b, ...(a < 255 ? [a] : [])].map((n) => n.toString(16).padStart(2, "0")).join(""); };
/** The first family of a font-family list, without its quotes. */
const family = (v: string) => cut(v.split(",")[0].trim().replace(/^["']|["']$/g, ""), SCENE_MAX.font);

/** How the frame of the window `id` is drawn now (null when it is not: minimized, or not in the page): the corners, the height of the title bar, the drop shadow, the glass, the title's font and
 * the side of the buttons. The shadow is said as the level of /etc/style when its blur is that of one (`SHADOW_BLUR`), else as its blur. */
function frameLook(id: string) {
	const el = document.getElementById(`win-${id}`), bar = el?.querySelector<HTMLElement>(".wm-title, .wm-strip"), name = el?.querySelector<HTMLElement>(".wm-name") ?? bar;
	if (!el || !bar || !name || !el.getClientRects().length) return null;
	const cs = getComputedStyle(el), drop = cs.boxShadow.split(/,(?![^(]*\))/).map((x) => x.trim()).filter((x) => x && !x.startsWith("inset") && !x.endsWith("inset")).pop() ?? "";
	const blur = px(drop.replace(/rgba?\([^)]*\)|color\([^)]*\)/g, "").trim().split(/\s+/)[2] ?? "0"), unit = el.hasAttribute("data-focused") ? SHADOW_BLUR.focus : SHADOW_BLUR.rest, level = blur / unit;
	const buttons = bar.lastElementChild?.getBoundingClientRect(), b = bar.getBoundingClientRect();
	return { r: px(cs.borderTopLeftRadius), tb: Math.round(b.height), sh: !blur ? "none" : Number.isInteger(level) && level >= 1 && level <= 3 ? (["small", "medium", "large"] as const)[level - 1] : `${blur}px`,
		glass: Math.round(rgba(cs.backgroundColor)[3] / 2.55), ff: family(getComputedStyle(name).fontFamily), fs: px(getComputedStyle(name).fontSize),
		btn: buttons && buttons.left + buttons.width / 2 < b.left + b.width / 2 ? "left" : "right" };
}

/** How the desktop looks: the wallpaper (the picture, a plain colour over it or dots: the words of /etc/style), the accent colour and the scheme. */
function deskLook() {
	const wall = document.querySelector(".wallpaper"), after = wall && getComputedStyle(wall, "::after"), dots = /rgba?\([^)]*\)/.exec(after?.backgroundImage ?? "")?.[0].match(/[0-9.]+/g) ?? [];
	const probe = document.createElement("i");
	probe.style.cssText = "position:absolute;visibility:hidden;color:var(--color-accent)";
	document.body.append(probe);
	const accent = hex(getComputedStyle(probe).color);
	probe.remove();
	const root = document.documentElement;
	return { wall: !after || Number(after.opacity) === 0 ? "gradient" : dots.length > 3 && Number(dots[3]) > 0 ? "dots" : "plain", accent, scheme: root.dataset.theme === "light" || (root.dataset.theme !== "dark" && getComputedStyle(root).colorScheme.startsWith("light")) ? "light" : "dark" };
}

/** The scene as it is now: the windows from the bottom up (the manager's order), each at the place it is drawn (a maximized or snapped one at its tile), and what is not a window. */
export function scene() {
	const s = wm$.get(), byId = new Map(s.windows.map((w) => [w.id, w])), listed = new Set(s.order);
	const ids = [...s.order.filter((id) => byId.has(id)), ...s.windows.map((w) => w.id).filter((id) => !listed.has(id))].slice(-SCENE_MAX.windows);
	const wins = ids.map((id) => {
		const w = byId.get(id)!, g = drawnGeom(w, s);
		return { id, t: cut(w.title, SCENE_MAX.title), x: whole(g.x), y: whole(g.y), w: whole(g.w), h: whole(g.h), min: !!w.minimized, max: !!w.maximized, shown: isVisible(w, s), look: w.minimized ? null : frameLook(id) };
	});
	const tiles = [...document.querySelectorAll<HTMLElement>("#dock .dock-tile")].map((e) => cut(e.dataset.label || e.getAttribute("aria-label"), SCENE_MAX.tile));
	const errors = (((window as any).KW?.errors ?? []) as { message?: unknown }[]).slice(-SCENE_MAX.errors).map((e) => cut(e.message, SCENE_MAX.text));
	return { page: PAGE, area: { w: whole(s.area.w), h: whole(s.area.h) }, compact: !!s.compact, focused: wm.focused() ?? "", wins, dock: tiles.slice(0, SCENE_MAX.dock), errors, look: deskLook() };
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
