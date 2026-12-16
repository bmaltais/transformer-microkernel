// The build of tmk's desktop: unkernel's page (root = its web/), with tmk behind it. None of their files is edited: a few modules are swapped
// here, in the bundler, and each says why. desktop/build.sh runs it from their tree, with this folder copied to web/tmk/.
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, type Plugin } from "vite";
import { LIST, licenses } from "./licenses.ts";

const here = import.meta.dirname;                    // web/tmk
const web = path.resolve(here, "..");
const src = path.join(web, "src");
const own = (f: string) => path.join(here, f);
const tmkWeb = process.env.TMK_WEB!;                 // the repo's tmk/web: the styles, read here (desktop/sources.py hashes them); the block renderer is loaded when the page runs

// What is swapped: their module -> ours.
const SWAP: Record<string, string> = {
	"src/main.tsx": "entry.tsx",                     // boots a kernel; ours starts the same page with tmk behind it
	"src/apps/index.ts": "apps.ts",                  // 100+ Linux apps; ours are tmk's
	"src/components/Apps.tsx": "no-apps.tsx",       // the Settings and System windows of a Linux machine
	"src/themes/index.ts": "themes.ts",              // five themes that imitate other systems; ours is tmk's own
	"src/components/Dock.tsx": "dockstrip.tsx",      // the Dock, drawn by the dock app's face: ours is the strip that holds its frame
	"src/pins.ts": "dock.ts",                        // the Dock's tiles in the page's own storage; ours are the state of the OS's dock app
};
const swapped = new Map(Object.entries(SWAP).map(([k, v]) => [path.join(web, k), own(v)]));

// A text of theirs that we change must be there, or the build stops: an update of the pin that moved it is seen at once.
function change(code: string, from: string | RegExp, to: string, why: string): string {
	if (typeof from === "string" ? !code.includes(from) : !from.test(code)) throw new Error(`tmk build: ${from} is not in their file any more (${why})`);
	return code.replace(from, to);
}

// tmk's style.css drawn under .tmk-host only, so it styles tmk's blocks and nothing of theirs; its colours are theirs.
function hostCss(css: string): string {
	if (!css.includes(":root {")) throw new Error("tmk build: style.css has no :root any more");
	const keyframes: string[] = [];
	for (let a = css.indexOf("@keyframes"); a >= 0; a = css.indexOf("@keyframes")) {      // @keyframes cannot nest: it goes out
		let depth = 0, i = css.indexOf("{", a);
		do { depth += css[i] === "{" ? 1 : css[i] === "}" ? -1 : 0; i++; } while (depth > 0);
		keyframes.push(css.slice(a, i));
		css = css.slice(0, a) + css.slice(i);
	}
	const dark = "@media (prefers-color-scheme: dark)";      // the series colours of the dark scheme: their page's scheme says which, not the system's
	if (!css.includes(dark)) throw new Error("tmk build: style.css has no dark scheme any more");
	return `${keyframes.join("\n")}\n.tmk-host {\n${css.replaceAll(":root", "&").replace(dark, ':root[data-theme="dark"] &')}\n}\n`;
}

// Small changes to a text of theirs, each said with its why. One that no longer matches stops the build (see change()).
const APPLETS = /const APPLETS: \{[^\n]*\}\[\] = \[\n[\s\S]*?\n\];/;
const EDITS: Record<string, [from: string | RegExp, to: string, why: string][]> = {
	// Their table of apps by id is made once; tmk's list changes while the page runs, so it is looked up each time.
	"appwindows.ts": [["const BY_ID = new Map(APPS.map((a) => [a.id, a]));", "const BY_ID = { get: (id: string) => APPS.find((a) => a.id === id) };", "the app table"]],
	// The wallpaper of a first visit is a built-in one, not a random photo from another host (the content policy would not let it ask).
	"desktop.ts": [
		["radial-gradient(120% 90% at 15% 0%, #1d2c52 0%, #0a1328 45%, #03050b 100%)", "radial-gradient(50% 60% at 78% 18%, #d9714c, transparent), radial-gradient(60% 70% at 15% 12%, #3560e0, transparent), radial-gradient(60% 60% at 25% 95%, #a336d6, transparent), radial-gradient(60% 70% at 90% 90%, #129a8e, transparent), #0b1030", "a wallpaper with colour, for the glass to show"],
		['wallpaper: { kind: "random" }, dim', 'wallpaper: { kind: "preset", id: "midnight" }, dim', "the default wallpaper"],
		['let wallpaper: Wallpaper = { kind: "random" };', 'let wallpaper: Wallpaper = { kind: "preset", id: "midnight" };', "the wallpaper of a profile without one"],
		['"https://picsum.photos"', '"/desk/no-photos"', "the photo wallpaper"]],
	// The top bar's status items are the machine's (cpu, memory, network, usb, sound): tmk has none of them. Its logo is theirs too.
	"components/TopBar.tsx": [[APPLETS, "const APPLETS: { id: string; Item: ComponentType<AppletItemProps>; Panel: ComponentType<PopoverProps> }[] = [];", "the status items"],
		["<Mark size={16} />", "", "their logo"]],
	"ui.ts": [['base || "unkernel"', 'base || "tmk"', "their name"]],
	// Their commands (keys, the HUD that the prefix draws, the menus' hints): of those that work with no Linux, the Terminal (ours) and the launcher stay, and the window snaps (the desktop's own).
	"keys.ts": [
		['import { toggleDisplay } from "./display.ts";', 'import { openConsole } from "@own/bridge.ts";\nimport { TERMINAL } from "@own/settings.ts";', "the Terminal is ours"],
		["const unregister = registry.register([...PAGE, ...TERMINALS]);", `PAGE.splice(0, PAGE.length, ...PAGE.filter((c) => c.id === "console" || c.id === "launcher"));
Object.assign(PAGE[0], { label: TERMINAL.title, run: openConsole });
const unregister = registry.register(PAGE);      // (the digits, TERMINALS, are not bound: prefixBindings() lists a digit only when its terminal is)`, "the commands"]],
	// A prefix is not armed in any field: Ctrl+A there selects all, as in every page, whether or not the field has text.
	"wm.ts": [['import { hasText } from "./focus.ts";', 'import { isField } from "./focus.ts";', "fields"],
		["!hasText(e.target as EventTarget | undefined)", "!isField(e.target as EventTarget | undefined)", "Ctrl+A in a field"],
		// Their toast for a key that is no shortcut names the key of a list that is gone here: it said "undefined".
		[' (${desktop.shortcuts.prefix} ${desktop.commands.keyFor("keys")} lists them)', " (the prefix alone lists them)", "the key of a list that is gone"]],
	// A window's menu (its Dock tile's and the top bar's): tmk adds Undo last change, and Remove for an app's window, before Close Window.
	"winmenu.tsx": [['import { wm, wm$ } from "./wm.ts";', 'import { wm, wm$ } from "./wm.ts";\nimport { windowActions } from "@own/bridge.ts";', "tmk's window actions"],
		["return groups(first, terminal, frame, more, close);", "return groups(first, terminal, frame, [...more, ...windowActions(id)], close);", "tmk's window actions"]],
	// The desktop's menu: the Terminal (ours) and the launcher. Their Settings, System and wallpaper are not here.
	"components/DesktopMenu.tsx": [
		['import { newTerminalWindow } from "../terminals.ts";', 'import { openConsole } from "@own/bridge.ts";\nimport { TERMINAL } from "@own/settings.ts";', "the Terminal is ours"],
		['{ label: "New Terminal", icon: <PromptIcon />, keys: menuKeys("new-window"), run: newTerminalWindow },', '{ label: TERMINAL.title, icon: <PromptIcon />, keys: menuKeys("console"), run: openConsole },', "the Terminal"],
		[/\t\topenItem\(SETTINGS[^\n]*\n\t\topenItem\(SYSTEM[^\n]*\n/, "", "Settings and System"],
		[/,\n\t\tnull,\n\t\t\{ label: "Change Wallpaper[^\n]*\n/, ",\n", "the wallpaper's settings"]],
};

// What boots or serves a Linux kernel (their SDK, the Wayland link, the data disk) has no use here: each is swapped for one stub, which has every name
// the rest of their page imports from it and does nothing when one is used (a call at start-up, as their key table makes, must not fail). Found by reading their files, so a name they add is there.
const NO_LINUX = ["sdk.ts", "wayland.ts", "data.ts"];
const VALUES: Record<string, string> = { autoMemoryMiB: "() => ({ mib: 0, why: '' })", DEFAULT_MEMORY_FALLBACK_MIB: "[]", MAX_CPUS: "1" };      // read at start-up
function stub(file: string): string {
	const names = new Set<string>();
	const from = new RegExp(`import\\s*\\{([^}]*)\\}\\s*from\\s*"[./@a-z]*\\/?${file.replace(".", "\\.")}"`, "g");
	for (const f of readdirSync(src, { recursive: true, encoding: "utf8" }).filter((f) => /\.tsx?$/.test(f) && !f.startsWith("apps"))) {
		for (const m of readFileSync(path.join(src, f), "utf8").matchAll(from)) {
			for (const n of m[1].split(",")) if (n.trim() && !n.trim().startsWith("type ")) names.add(n.trim().split(" as ")[0]);
		}
	}
	return `function NoLinux() {}\nexport const ${[...names].map((n) => `${n} = ${VALUES[n] ?? "NoLinux"}`).join(", ")};`;
}

const seams = (): Plugin => ({
	name: "tmk:seams",
	enforce: "pre",
	async resolveId(id, importer, opts) {
		if (id === "virtual:unkernel-kernel") return "\0kernel-stub";
		if (id.startsWith("\0no-linux:")) return id;
		if (id.startsWith("wland/")) return "\0no-linux:wland";      // the Wayland compositor (a wasm), imported by some applet's click handler
		if (id === "/src/main.tsx") return own("entry.tsx");
		if (id === "@tmk/blocks") return { id: "/blocks.js", external: true };      // tmk's server gives the same file to this page and the old one: a change reaches both
		if (id === "@tmk/style.css") return "\0tmk-style.css";
		if (!importer || id.startsWith("\0")) return null;
		const r = await this.resolve(id, importer, { ...opts, skipSelf: true });
		const no = NO_LINUX.find((f) => r?.id === path.join(src, f));
		if (no) return `\0no-linux:${no}`;
		return (r && swapped.get(r.id)) || null;
	},
	load(id) {
		if (id === "\0no-linux:wland") return 'export default "";';
		if (id.startsWith("\0no-linux:")) return stub(id.slice(10));
		if (id === "\0kernel-stub") return "export const kernelUrl = new URL(\"about:blank\"), kernelSmpUrl = null, glUrl = null, vkShaderUrl = null, distros = [];";
		if (id === "\0tmk-style.css") return hostCss(readFileSync(path.join(tmkWeb, "style.css"), "utf8"));
		if (id === path.join(web, "index.html")) return readFileSync(own("index.html"), "utf8");   // ours, with no inline script or style
		return null;
	},
	transform(code, id) {
		const edits = EDITS[path.relative(src, id)];
		return edits ? edits.reduce((c, [from, to, why]) => change(c, from, to, why), code) : null;
	},
});

const outDir = process.env.TMK_OUT ?? path.join(web, "dist");

export default defineConfig({
	root: web,
	base: "/desk/",
	publicDir: false,
	build: { target: "esnext", outDir, emptyOutDir: true, sourcemap: false, reportCompressedSize: false, license: { fileName: LIST } },
	define: { __KW_BUILD__: JSON.stringify({ linux: "", kernel: "none", commit: "", date: "" }), __KW_WISP__: JSON.stringify([]) },
	resolve: { alias: { "@unk": src, "@own": here } },
	plugins: [seams(), react(), tailwindcss(), licenses(web, outDir)],
});
