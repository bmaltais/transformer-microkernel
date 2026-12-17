// Replaces src/components/TopBar.tsx (unkernel's menu bar). The top bar is the face of the shipped topbar app (packs/apps/src/topbar), so this is only the strip that holds it, as dockstrip.tsx holds the Dock's:
// a frame over the whole page that takes the pointer where the face says (`hit`, a clip-path: the strip, and a menu that drops below it while it is open), the room the workspace leaves for it (`room.t`,
// `--dock-t`: glass.css gives it to the workspace as `--tb-space`, so no window opens, moves or maximizes under it), the blur under it (`bar`) and what the face cannot read itself (strip.ts `desk`).
import { useEffect, useRef } from "react";
import { topEl, topView } from "@own/bridge.ts";
import { act, addStrip, paintGlass, placeFace } from "@own/strip.ts";

let glass: HTMLElement | null = null;

const tell = addStrip(topView, {
	dock(d: any) { if (d.tmk === "bar") paintGlass(glass, d); else placeFace(d, topEl, ["t"]); },
	act: (d: any) => act(d),
});

export function TopBar() {
	const ref = useRef<HTMLElement>(null);
	useEffect(() => {
		ref.current?.append(topEl);
		glass = ref.current?.querySelector("#top-glass") ?? null;
		tell();
		return () => { glass = null; };
	}, []);
	return <header id="topstrip" ref={ref} aria-label="Top bar"><div id="top-glass" style={{ display: "none" }} /></header>;
}
