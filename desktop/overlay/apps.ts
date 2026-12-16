// Replaces src/apps/index.ts (the 100+ Linux apps): the launcher's apps are the Terminal and tmk's own, and the list follows tmk's.
import { defineGroup, type App, type Group, type PageApp } from "@unk/apps/types.ts";
import { desktop } from "@unk/wm.ts";
import { CONSOLE, glyph, openApp, openConsole, say, titleOf, tmk, type TmkApp } from "@own/bridge.ts";
import { APP_NAME, PALETTE, TERMINAL, WORDS, appId } from "@own/settings.ts";

const terminal: PageApp = { kind: "page", id: TERMINAL.id, title: TERMINAL.title, desc: "tmk's prompt and transcript", icon: glyph(TERMINAL.icon, true), glyph: glyph(TERMINAL.icon, true),
	colors: ["#4a4d58", "#15161b"], win: CONSOLE, open: openConsole };

// What the launcher and the dock read: filled in place, so the importers keep the same arrays.
export const GROUPS: Group[] = [];
export const APPS: App[] = [];
let unregister = () => {};

/** One app of tmk's list as the launcher knows it; one that tmk would not make (a bad name) is left out, so it cannot break the list. */
function make(a: TmkApp): PageApp | null {
	if (typeof a?.name !== "string" || !APP_NAME.test(a.name)) return null;
	const title = titleOf(String(a.title ?? a.name), a.name, a.web);
	// (the tile's colours follow the name, so a new app does not recolour the others)
	return { kind: "page", id: appId(a.name), title, desc: String(a.about ?? ""), icon: glyph(String(a.icon ?? ""), false, title), glyph: glyph(String(a.icon ?? ""), false, title), colors: PALETTE[[...a.name].reduce((n, c) => (n * 31 + c.charCodeAt(0)) >>> 0, 7) % PALETTE.length], win: undefined, open: () => void openApp(a.name) };
}

// (which of them the Dock keeps is the OS's: the dock app, dock.ts)
function register(list: TmkApp[]) {
	const apps: PageApp[] = [], seen = new Set<string>();
	for (const a of Array.isArray(list) ? list : []) {
		const app = make(a);
		if (!app) { say("err", WORDS.badApp); continue; }
		if (seen.has(app.id)) continue;      // the same name twice: the first stays
		apps.push(app);
		seen.add(app.id);
	}
	try {
		unregister();
		GROUPS.splice(0, GROUPS.length, defineGroup({ id: "system", title: "System", desc: "tmk-os", inline: true }, [terminal]),
			defineGroup({ id: "tmk", title: "tmk apps", desc: "The apps of this tmk-os", inline: true }, apps));
		APPS.splice(0, APPS.length, ...GROUPS.flatMap((g) => g.apps));
		unregister = desktop.apps.add(GROUPS as never);
	} catch (e) { say("err", (e as Error).message); return; }
}

register([]);
tmk.onApps = register;
