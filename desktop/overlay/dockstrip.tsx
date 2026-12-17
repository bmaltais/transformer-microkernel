// Replaces src/components/Dock.tsx. The Dock is the face of the shipped dock app (packs/apps/src/dock: its CSS and script draw the shelf, the tiles, the magnification, the bounce and the menus),
// so this is only the strip that holds it: a frame over the whole page that takes the pointer where the face says (`hit`, a clip-path), the room the workspace leaves for it (`room`, margins of #desktop),
// the blur under its shelf (`bar`: a backdrop filter cannot see through a frame, so the page draws it), what the face cannot read itself (the windows and the apps' pictures: strip.ts `desk`),
// and the few things a click asks of the windows (strip.ts `act`). The face's messages are checked here: numbers are clamped and ids must be a window's or an app's of the page.
import { useEffect, useRef } from "react";
import { setTileRect } from "@unk/wmfx.ts";
import { wm } from "@unk/wm.ts";
import { dockEl, dockView } from "@own/bridge.ts";
import { setLabels } from "@own/dock.ts";
import { TERMINAL } from "@own/settings.ts";
import { act, addStrip, nums, paintGlass, placeFace } from "@own/strip.ts";

let glass: HTMLElement | null = null;
let rects = new Map<string, DOMRect>();      // where each tile rests, by app id (the face says them), and where the one just clicked is

const tell = addStrip(dockView, {
	dock(d: any) {
		if (d.tmk === "bar") return paintGlass(glass, d);
		placeFace(d, dockEl, ["l", "r", "b"]);
		if (Array.isArray(d.tiles)) {
			const next = new Map<string, DOMRect>(), labels: string[] = [];
			for (const t of d.tiles.slice(0, 60)) {
				if (!Array.isArray(t) || typeof t[0] !== "string" || typeof t[1] !== "string") continue;
				const b = nums(t.slice(2), 4);
				if (b) next.set(t[0], new DOMRect(b[0], b[1], b[2], b[3]));
				labels.push(t[1].slice(0, 80));
			}
			rects = next; setLabels(labels);
		}
	},
	act: (d: any) => act(d, (app, b) => rects.set(app, new DOMRect(b[0], b[1], b[2], b[3]))),
});

// A minimized window flies into its tile (wmfx.ts), a restored one out of it: the tile's place as the face last said it, else the middle of the shelf.
setTileRect((id) => {
	const a = wm.get(id)?.appId ?? id, r = rects.get(a) ?? rects.get(TERMINAL.id);
	return r ?? null;
});

export function Dock() {
	const ref = useRef<HTMLElement>(null);
	useEffect(() => {
		ref.current?.append(dockEl);
		glass = ref.current?.querySelector("#dock-glass") ?? null;
		tell();
		return () => { glass = null; };
	}, []);
	return <footer id="dock" ref={ref} aria-label="Dock"><div id="dock-glass" style={{ display: "none" }} /></footer>;
}
