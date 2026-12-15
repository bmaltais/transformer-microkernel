// /desk/licenses.md: the MIT notice of the page we build on, and the licence of every package that went into the build (Vite lists them).
import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { Plugin } from "vite";

export const LIST = "licenses.json";
const FENCE = "```";
interface Pkg { name: string; version: string; identifier?: string; text?: string }

export const licenses = (web: string, outDir: string): Plugin => ({
	name: "tmk:licenses",
	closeBundle(failed?: Error) {      // (a build that failed says why itself: this must not hide it)
		if (failed) return;
		const file = path.join(outDir, LIST);
		if (!existsSync(file)) throw new Error("tmk build: Vite wrote no list of packages");
		const pkgs: Pkg[] = JSON.parse(readFileSync(file, "utf8"));
		rmSync(file);
		for (const name of ["@fontsource-variable/geist", "@fontsource-variable/geist-mono"]) {      // the fonts come in by the stylesheet: Vite's list misses them
			const dir = path.join(web, "node_modules", name), text = ["LICENSE", "OFL.txt"].map((f) => path.join(dir, f)).find(existsSync);
			if (text && !pkgs.some((p) => p.name === name)) pkgs.push({ name, version: JSON.parse(readFileSync(path.join(dir, "package.json"), "utf8")).version, identifier: "OFL-1.1", text: readFileSync(text, "utf8") });
		}
		const block = (t: string) => `${FENCE}\n${t.trim().replaceAll(FENCE, "'''")}\n${FENCE}\n`;
		const head = `# Licences of tmk's desktop page\n\nThis page is built from unkernel's browser page (https://github.com/pithings/unkernel), which is MIT licensed:\n\n${block(readFileSync(path.join(web, "../LICENSE-MIT"), "utf8"))}\ntmk-os itself is under the licence in its repository. The packages in this page:\n\n`;
		const body = pkgs.sort((a, b) => a.name.localeCompare(b.name)).map((p) => `### ${p.name} ${p.version}${p.identifier ? ` (${p.identifier})` : ""}\n\n${block(p.text ?? "No licence text in the package.")}`);
		writeFileSync(path.join(outDir, "licenses.md"), head + body.join("\n"));
	},
});
