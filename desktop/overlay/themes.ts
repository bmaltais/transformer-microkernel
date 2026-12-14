// Replaces src/themes/index.ts: the desktop has its own look only (the others imitate other systems). The same names, one theme.
import { useSyncExternalStore } from "react";
import type { ThemeInfo, ThemeParts } from "../src/themes/types.ts";

export type { ThemeInfo, ThemeModule, ThemeParts, WindowTitleProps } from "../src/themes/types.ts";

export const OWN_THEME = "tmk";
export const DEFAULT_THEME = OWN_THEME;
export const THEMES: ThemeInfo[] = [{ id: OWN_THEME, name: "tmk", load: async () => ({ theme: {} }) }];

interface Shown { id: string; parts: Partial<ThemeParts>; scheme?: "light" | "dark" }
const shown: Shown = { id: OWN_THEME, parts: {} };
export const shownTheme = (): Shown => shown;
export const useTheme = (): Shown => useSyncExternalStore(() => () => {}, shownTheme);
export const initTheme = async (): Promise<boolean> => { document.documentElement.dataset.desktop = OWN_THEME; return true; };
export const setTheme = async (): Promise<boolean> => true;
