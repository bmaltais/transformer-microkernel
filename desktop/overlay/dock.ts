// Replaces src/pins.ts (what is kept in the Dock, in the page's own storage): the list is the OS's. It is the state of the shipped panel app `dock` (packs/apps/dock.json, tmk/apps.py `panel`),
// read here from that app's frame, and pin, unpin and move are its handlers, called through the face channel. The page keeps nothing: a reload, another page and `echo ... > /apps/dock/state/tiles` all show the same Dock.
// The names, and what they mean, are the ones of src/pins.ts.
import { useSyncExternalStore } from "react";
import type { App, Group } from "@unk/apps/types.ts";
import { desktop } from "@unk/wm.ts";
import { APP_NAME, TERMINAL } from "@own/settings.ts";

/** An app may be kept in the Dock: any app the launcher lists (not a hidden one). */
export const canPin = (a: App | undefined): a is App => !!a && !a.hidden;
/** tmk's two launcher groups are inline, and a group is never kept in the Dock here. */
export const canPinGroup = (_g: Group | undefined): _g is Group => false;
/** A group's apps as its folder and its Dock stack list them (not the hidden ones). */
export const groupApps = (g: Group): App[] => g.apps.filter((a) => !a.hidden);

/** What a pin stands for: an app (a group is never pinned here). */
export type PinTarget = { app: App; group?: undefined } | { group: Group; app?: undefined };
/** A shown pin: its target and its stored key (the tile's id). */
export type Pin = PinTarget & { key: string };

type Call = (name: string, values: Record<string, string | number | boolean | null>) => void;
let state: Record<string, unknown> = {};      // the whole state of the dock app, as its frame carries it: the tiles now, more settings of the Dock later
let local: string[] | null = null;      // what a pin, unpin or move just did, until the app's next frame says what it made of it
let call: Call = () => {};
let shown: readonly Pin[] = [];
const subs = new Set<() => void>();

/** An id that is the Terminal's or an app's of tmk's list, as the page names them (settings.ts): nothing else is a tile, whatever the state says. */
const known = (id: unknown): id is string => typeof id === "string" && (id === TERMINAL.id || (id.startsWith("tmk-") && APP_NAME.test(id.slice(4))));
const ids = (): string[] => local ?? (Array.isArray(state.tiles) ? state.tiles.filter((x): x is string => typeof x === "string") : []);

function derive() {
	const seen = new Set<string>();
	shown = ids().flatMap((id) => {
		const app = known(id) && !seen.has(id) ? desktop.apps.get(id) : undefined;      // (an app that tmk's list does not have is not shown: it is in the file, and shows again when it is listed)
		if (app) seen.add(id);
		return app ? [{ app, key: id } as Pin] : [];
	});
	subs.forEach((f) => f());
}
desktop.apps.state$.subscribe(derive);      // (the list of apps changes while the page runs: apps.ts)

/** The dock app's frame came (bridge.ts): its state, and how to call its handlers. */
export function feed(frame: { face?: { state?: unknown } } | undefined, caller: Call) {
	const s = frame?.face?.state;
	state = s && typeof s === "object" && !Array.isArray(s) ? (s as Record<string, unknown>) : {};
	local = null; call = caller;
	derive();
}
/** A call did not go through: what the page showed of it is taken back. */
export const revert = () => { local = null; derive(); };
/** The dock app is gone: no tiles. */
export const unfeed = () => feed(undefined, () => {});
/** The state of the dock app (the tiles and what comes with them). */
export const dockState = (): Readonly<Record<string, unknown>> => state;

/** The shown pins. */
export const pinned = (): readonly Pin[] => shown;
/** The shown pins, in order (the component re-renders when they change). */
export function usePins(): readonly Pin[] {
	return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f); }; }, pinned);
}
const key = (t: PinTarget): string | undefined => (t.app && known(t.app.id) ? t.app.id : undefined);
/** The target's index among the shown pins, or -1. */
export const pinIndex = (t: PinTarget): number => shown.findIndex((p) => p.key === key(t));
export const isPinned = (t: PinTarget): boolean => pinIndex(t) >= 0;

/** The place in the stored list that stands for place `n` among the shown pins of `list` (an id of it shows at that place): -1 for the end, the app's own end of the list. */
const place = (list: readonly string[], keys: readonly string[], n: number | undefined) => (n === undefined || n < 0 || n >= keys.length ? -1 : list.indexOf(keys[n]));

/** Keep the app in the Dock: at the end, or at index `at` among the shown pins. */
export function pin(t: PinTarget, at?: number): void {
	const id = key(t);
	if (!id || isPinned(t) || !desktop.apps.get(id)) return;
	const list = ids(), at_ = place(list, shown.map((p) => p.key), at);
	local = at_ < 0 ? [...list, id] : [...list.slice(0, at_), id, ...list.slice(at_)];
	derive(); call("pin", { id, at: at_ });
}
/** Take the app out of the Dock. */
export function unpin(t: PinTarget): void {
	const id = key(t);
	if (!id || !isPinned(t)) return;
	local = ids().filter((x) => x !== id);
	derive(); call("unpin", { id });
}
/** Move a pin to index `to` among the shown pins (clamped): the final place among them, as the stored list has it. */
export function move(t: PinTarget, to: number): void {
	const id = key(t), from = pinIndex(t);
	if (!id || from < 0) return;
	const keys = shown.map((p) => p.key).filter((k) => k !== id), n = Math.max(0, Math.min(to, keys.length));
	if (n === from) return;
	const rest = ids().filter((x) => x !== id), at = place(rest, keys, n);
	local = at < 0 ? [...rest, id] : [...rest.slice(0, at), id, ...rest.slice(at)];
	derive(); call("move", { id, to: at });
}

/** The labels of the tiles the Dock's face draws, as it last said them (dockstrip.tsx): `desk_scene` reports them (scene.ts). */
export let labels: string[] = [];
export const setLabels = (l: string[]) => { labels = l; };
