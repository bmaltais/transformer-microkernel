// Shared plumbing for tmk-drive: the settings, and one CDP connection to the desk tab of a running tmk.
// Settings come from flags (taken out of the command line here, so a tool sees only its own words) or from the environment:
//   --cdp PORT        TMK_CDP        the browser's remote-debugging port             (9333)
//   --ui-port PORT    TMK_UI_PORT    the port tmk's `--ui` serves on                  (8765, tmk's own default)
//   --state-dir DIR   TMK_STATE_DIR  the scratch state dir of the tmk being driven    (~/.cache/tmk-dev/s1)
//   --log FILE        TMK_LOG        the file tmk's output is teed to (it holds the token URL)   (<state-dir>.log)
//   --csv FILE        TMK_DRIVE_CSV  where `ask` appends one row per call             (<state-dir>.drive.csv)
import { homedir } from "node:os";
import { join } from "node:path";

const argv = process.argv;
function flag(name, env, dflt) {
  const i = argv.indexOf("--" + name);
  if (i > 0 && i + 1 < argv.length) return argv.splice(i, 2)[1];
  return process.env[env] ?? dflt;
}
const stateDir = flag("state-dir", "TMK_STATE_DIR", join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), "tmk-dev", "s1"));
export const cfg = {
  cdp: flag("cdp", "TMK_CDP", "9333"),
  uiPort: flag("ui-port", "TMK_UI_PORT", "8765"),
  stateDir,
  log: flag("log", "TMK_LOG", stateDir + ".log"),
  csv: flag("csv", "TMK_DRIVE_CSV", stateDir + ".drive.csv"),
};

// Everything below talks to the page through the browser's DevTools protocol: key, mouse and screenshot events inside the page.
// It never touches the real pointer or keyboard, and opens no native dialog.
export async function connect() {
  const t = (await (await fetch(`http://127.0.0.1:${cfg.cdp}/json`)).json()).find(x => x.type == "page" && x.url.includes("/desk/"));
  if (!t) throw new Error("no /desk/ tab on CDP " + cfg.cdp + " (start the browser with --remote-debugging-port=" + cfg.cdp + " and run `node drive.mjs nav`)");
  const ws = new WebSocket(t.webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
  let id = 0; const p = new Map(), ctxs = new Map(), subs = [];
  ws.onmessage = m => {
    const d = JSON.parse(m.data);
    if (d.id) { p.get(d.id)(d); p.delete(d.id) }
    else if (d.method == "Runtime.executionContextCreated") ctxs.set(d.params.context.id, d.params.context);
    else if (d.method == "Runtime.executionContextDestroyed") ctxs.delete(d.params.executionContextId);
    else if (d.method == "Runtime.executionContextsCleared") ctxs.clear();
    for (const s of subs) s(d);
  };
  const send = (method, params = {}) => new Promise(r => { p.set(++id, r); ws.send(JSON.stringify({ id, method, params })) });
  const ev = async (js, contextId) => { const r = await send("Runtime.evaluate", { expression: `(async()=>{${js}})()`, awaitPromise: true, returnByValue: true, contextId }); return r.result.result?.value ?? r.result.exceptionDetails?.exception?.description ?? null };
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  // An app's face is an iframe: its own execution context. `face` runs JS in the frame whose document matches the selector `sel`.
  const face = async (js, sel) => {
    if (!sel) throw new Error("face needs a CSS selector that only that app's face document has");
    await send("Runtime.enable"); await sleep(150);
    for (const c of ctxs.values()) {
      const r = await send("Runtime.evaluate", { expression: `!!document.querySelector(${JSON.stringify(sel)})`, contextId: c.id, returnByValue: true });
      if (r.result.result?.value) return ev(js, c.id);
    }
    return "no frame has " + sel;
  };
  const mouse = (type, x, y, o = {}) => send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type == "mousePressed" ? 1 : 0, clickCount: 1, ...o });
  const KEYS = { Enter: 13, Escape: 27, Tab: 9, Backspace: 8, Delete: 46, ArrowUp: 38, ArrowDown: 40, ArrowLeft: 37, ArrowRight: 39 };
  const key = async (k, mods = 0) => { for (const type of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type, key: k, code: k.length == 1 ? "Key" + k.toUpperCase() : k, modifiers: mods, windowsVirtualKeyCode: KEYS[k] || k.toUpperCase().charCodeAt(0), text: type == "keyDown" && k == "Enter" ? "\r" : undefined }) };
  const click = async (x, y, { right = false, n = 1 } = {}) => {
    const button = right ? "right" : "left"; await mouse("mouseMoved", x, y);
    for (let c = 1; c <= n; c++) for (const type of ["mousePressed", "mouseReleased"]) await mouse(type, x, y, { button, clickCount: c });
  };
  const drag = async (x1, y1, x2, y2, steps = 20) => {
    await mouse("mouseMoved", x1, y1); await mouse("mousePressed", x1, y1);
    for (let i = 1; i <= steps; i++) { await mouse("mouseMoved", x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, { buttons: 1 }); await sleep(16) }
    await mouse("mouseReleased", x2, y2);
  };
  const look = async file => { const r = await send("Page.captureScreenshot", { format: "png" }); const b = Buffer.from(r.result.data, "base64"); if (file) (await import("node:fs")).writeFileSync(file, b); return b.length };
  return { t, ws, send, ev, face, mouse, key, click, drag, look, sleep, close: () => ws.close(), sub: f => subs.push(f) };
}

// The page token and the SSE stream of tmk's own events (`done` ends a turn).
export async function events(c, since = 0) {
  const token = await c.ev(`return sessionStorage.getItem("tmk-token")`), origin = new URL(c.t.url).origin;
  const ctl = new AbortController();
  const res = await fetch(`${origin}/api/events?since=${since}`, { headers: { "X-TMK-Token": token }, signal: ctl.signal });
  return { res, ctl, origin, token };
}
