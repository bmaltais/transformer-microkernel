// Replaces src/main.tsx: the same start (config, ui, theme, render) and no browser check, no kernel to boot.
import "@own/meta.ts";      // first: its key handlers come before unkernel's, which stop a key that they take
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { App } from "@unk/components/App.tsx";
import { readConfig } from "@unk/config.ts";
import { KW } from "@unk/kw.ts";
import { initTheme } from "@unk/themes/index.ts";
import { createUi } from "@unk/ui.ts";
import { ui$ } from "@unk/store.ts";
import "@tmk/style.css";
import "@own/tmk.css";
import "@own/glass.css";
import { wm } from "@unk/wm.ts";
import { openConsole, stream, sync } from "@own/bridge.ts";
import "@unk/apps/index.ts";

const cfg = (KW.config = readConfig());
const ui = createUi(cfg);
KW.ui = ui;
await initTheme();
flushSync(() => createRoot(document.getElementById("root")!).render(<App />));
// no machine to boot: the page is "running" at once
ui$().set({ state: "running", label: "Running" });
ui.bootDone();
wm.remove("terminal-1");      // their console window (a terminal with no kernel behind it): ours is the Terminal
await sync();      // the list of apps comes before the Terminal can be used
openConsole();
void stream();
