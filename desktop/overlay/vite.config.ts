// The build of tmk's desktop: unkernel's page (root = its web/), with tmk behind it. None of their files is edited: a few modules are swapped
// here, in the bundler, and each says why. desktop/build.sh runs it from their tree, with this folder copied to web/tmk/.
import { readFileSync } from "node:fs";
import path from "node:path";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, type Plugin } from "vite";

const here = import.meta.dirname;                    // web/tmk
const web = path.resolve(here, "..");
const src = path.join(web, "src");
const own = (f: string) => path.join(here, f);
const tmkWeb = process.env.TMK_WEB!;                 // the repo's tmk/web: the block renderer and the styles, shared with the page of today

// What is swapped: their module -> ours.
const SWAP: Record<string, string> = {
	"src/main.tsx": "entry.tsx",                     // boots a kernel; ours starts the same page with tmk behind it
	"src/apps/index.ts": "apps.ts",                  // 100+ Linux apps; ours are tmk's
	"src/themes/index.ts": "themes.ts",              // five themes that imitate other systems; ours is the page's own
};
const swapped = new Map(Object.entries(SWAP).map(([k, v]) => [path.join(web, k), own(v)]));

// A text of theirs that we change must be there, or the build stops: an update of the pin that moved it is seen at once.
function change(code: string, from: string, to: string, why: string): string {
	if (!code.includes(from)) throw new Error(`tmk build: ${from} is not in their file any more (${why})`);
	return code.replace(from, to);
}

// tmk's style.css (the page of today's) drawn under .tmk-host only, so it styles tmk's blocks and nothing of theirs; its colours are theirs.
function hostCss(css: string): string {
	if (!css.includes(":root {")) throw new Error("tmk build: style.css has no :root any more");
	const keyframes: string[] = [];
	for (let a = css.indexOf("@keyframes"); a >= 0; a = css.indexOf("@keyframes")) {      // @keyframes cannot nest: it goes out
		let depth = 0, i = css.indexOf("{", a);
		do { depth += css[i] === "{" ? 1 : css[i] === "}" ? -1 : 0; i++; } while (depth > 0);
		keyframes.push(css.slice(a, i));
		css = css.slice(0, a) + css.slice(i);
	}
	return `${keyframes.join("\n")}\n.tmk-host {\n${css.replaceAll(":root", "&")}\n}\n`;
}

const seams = (): Plugin => ({
	name: "tmk:seams",
	enforce: "pre",
	async resolveId(id, importer, opts) {
		if (id === "virtual:unkernel-kernel") return "\0kernel-stub";
		if (id === "virtual:tmk-icons") return "\0tmk-icons";
		if (id === "/src/main.tsx") return own("entry.tsx");
		if (id === "@tmk/blocks") return path.join(tmkWeb, "blocks.js");
		if (id === "@tmk/style.css") return "\0tmk-style.css";
		if (!importer || id.startsWith("\0")) return null;
		const r = await this.resolve(id, importer, { ...opts, skipSelf: true });
		return (r && swapped.get(r.id)) || null;
	},
	load(id) {
		if (id === "\0kernel-stub") return "export const kernelUrl = new URL(\"about:blank\"), kernelSmpUrl = null, glUrl = null, vkShaderUrl = null, distros = [];";
		if (id === "\0tmk-style.css") return hostCss(readFileSync(path.join(tmkWeb, "style.css"), "utf8"));
		if (id === "\0tmk-icons") {      // the pictures of the page of today: one list, read from its source
			const m = /const PATHS = \{([\s\S]*?)\n  \};/.exec(readFileSync(path.join(tmkWeb, "desktop.js"), "utf8"));
			if (!m) throw new Error("tmk build: desktop.js has no PATHS any more");
			return `export default ${JSON.stringify(Object.fromEntries([...m[1].matchAll(/(\w+): "([^"]+)"/g)].map((x) => [x[1], x[2]])))};`;
		}
		if (id === path.join(web, "index.html")) return readFileSync(own("index.html"), "utf8");   // ours, with no inline script or style
		return null;
	},
	transform(code, id) {
		// Their table of apps by id is made once; tmk's list changes while the page runs, so it is looked up each time.
		if (id === path.join(src, "appwindows.ts")) return change(code, "const BY_ID = new Map(APPS.map((a) => [a.id, a]));", "const BY_ID = { get: (id: string) => APPS.find((a) => a.id === id) };", "the app table");
		// The wallpaper photos come from another host: the page never asks it (the content policy would not let it either).
		if (id === path.join(src, "desktop.ts")) {
			// ... and the wallpaper of a first visit is a built-in one, not a random photo.
			const midnight = 'wallpaper: { kind: "preset", id: "midnight" }';
			code = change(code, 'wallpaper: { kind: "random" }, dim', `${midnight}, dim`, "the default wallpaper");
			code = change(code, 'let wallpaper: Wallpaper = { kind: "random" };', `let wallpaper: Wallpaper = { kind: "preset", id: "midnight" };`, "the wallpaper of a profile without one");
			return change(code, '"https://picsum.photos"', '"/desk/no-photos"', "the photo wallpaper");
		}
		return null;
	},
});

// A list of what went into each file, for a person: TMK_REPORT=1.
const report = (): Plugin => ({
	name: "tmk:report",
	generateBundle(_o, bundle) {
		if (!process.env.TMK_REPORT) return;
		for (const [name, c] of Object.entries(bundle)) {
			if (c.type !== "chunk") continue;
			const mods = Object.entries(c.modules).map(([m, i]) => [i.renderedLength, m.replace(web, "")] as const).sort((a, b) => b[0] - a[0]).slice(0, 6);
			console.log(`${String(c.code.length).padStart(8)} ${name}\n${mods.map(([n, m]) => `           ${n} ${m}`).join("\n")}`);
		}
	},
});

export default defineConfig({
	root: web,
	base: "/desk/",
	publicDir: false,
	server: { host: "127.0.0.1", fs: { allow: [path.resolve(web, ".."), tmkWeb] } },
	build: { target: "esnext", outDir: process.env.TMK_OUT ?? path.join(web, "dist"), emptyOutDir: true, sourcemap: false, reportCompressedSize: false },
	define: { __KW_BUILD__: JSON.stringify({ linux: "", kernel: "none", commit: "", date: "" }), __KW_WISP__: JSON.stringify([]) },
	resolve: { alias: { "@unk": src, "@own": here } },
	plugins: [seams(), react(), tailwindcss(), report()],
});
