// Replaces src/apps/index.ts (the 100+ Linux apps): the launcher's apps are the Terminal and tmk's own, and the list follows tmk's.
import { defineGroup, type App, type Group, type PageApp } from "@unk/apps/types.ts";
import { isPinned, pin, unpin } from "@unk/pins.ts";
import { desktop } from "@unk/wm.ts";
import { CONSOLE, glyph, openApp, openConsole, tmk, type TmkApp } from "@own/bridge.ts";

const PALETTE: [string, string][] = [["#2563eb", "#1e1b4b"], ["#16a34a", "#052e16"], ["#d97706", "#451a03"], ["#db2777", "#500724"], ["#0891b2", "#083344"]];

const terminal: PageApp = { kind: "page", id: "tmk-terminal", title: "Terminal", desc: "tmk's prompt and transcript", icon: glyph("console"), glyph: glyph("console"),
	colors: ["#3f3f46", "#000000"], win: CONSOLE, open: openConsole };

// What the launcher and the dock read: filled in place, so the importers keep the same arrays.
export const GROUPS: Group[] = [];
export const APPS: App[] = [];
let unregister = () => {};

function register(list: TmkApp[]) {
	const apps: PageApp[] = list.map((a, i) => ({ kind: "page", id: `tmk-${a.name}`, title: a.title, desc: a.about, icon: glyph(a.icon), glyph: glyph(a.icon),
		colors: PALETTE[i % PALETTE.length], win: undefined, open: () => void openApp(a.name) }));
	unregister();
	GROUPS.splice(0, GROUPS.length, defineGroup({ id: "system", title: "System", desc: "tmk-os", inline: true }, [terminal]),
		defineGroup({ id: "tmk", title: "tmk apps", desc: "The apps of this tmk-os", inline: true }, apps));
	APPS.splice(0, APPS.length, ...GROUPS.flatMap((g) => g.apps));
	unregister = desktop.apps.add(GROUPS as never);
	// The Dock shows the Terminal and the installed apps: a new one comes in, a removed one goes.
	for (const a of APPS) {
		const want = a.id === "tmk-terminal" || list.find((x) => `tmk-${x.name}` === a.id)?.installed;
		if (want && !isPinned({ app: a } as never)) pin({ app: a } as never);
		if (!want && isPinned({ app: a } as never)) unpin({ app: a } as never);
	}
}

register([]);
tmk.onApps = register;
