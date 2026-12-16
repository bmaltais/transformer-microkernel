// node drive.mjs CMD ...     (tmk running with --ui; one browser tab on its desk, remote debugging on --cdp / TMK_CDP, default 9333)
// Settings (flags before or after CMD, or env): --cdp, --ui-port, --state-dir, --log. See lib.mjs.
//   look [FILE]              screenshot of the desk (default tmk-look.png in the current directory); prints the file
//   key NAME [ctrl|shift|alt|meta]...   one key press into the focused element (Enter, Escape, ArrowUp, a, ...)
//   click X Y [right|dbl]    mouse events at page pixels;  move X Y;  drag X1 Y1 X2 Y2
//   text STR                 insert text into the focused element
//   face 'JS' SELECTOR       run JS in the frame whose document has SELECTOR (an app's face); JS may `return`
//   eval 'JS'                run JS in the desk page
//   reload                   reload the page (the token stays in the tab's sessionStorage)
//   wins                     the desk's windows: title, x y w h (page pixels)
//   nav [URL]                navigate the one tab to the desk URL; default: the last token URL for --ui-port in tmk's log (--log)
//   menu ITEM                open the top bar's app menu and click ITEM (Minimize, Maximize, Tile Left, Tile Right, Close Window, ...)
//   by TEXT                  click the first visible element whose own text is TEXT (a menu item, a button)
import { cfg, connect } from "./lib.mjs";
import fs from "node:fs";
const [cmd, ...a] = process.argv.slice(2);
if (cmd == "nav") {
  let url = a[0];
  if (!url) {
    const log = fs.readFileSync(cfg.log, "latin1");
    const m = [...log.matchAll(new RegExp(`http://127\\.0\\.0\\.1:${cfg.uiPort}/desk/#token=[\\w-]+`, "g"))].pop();
    if (!m) throw new Error(`no token URL for port ${cfg.uiPort} in ${cfg.log}`);
    url = m[0];
  }
  const t = (await (await fetch(`http://127.0.0.1:${cfg.cdp}/json`)).json()).find(x => x.type == "page");
  if (!t) throw new Error("no page on CDP " + cfg.cdp);
  const ws = new WebSocket(t.webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
  ws.send(JSON.stringify({ id: 1, method: "Page.navigate", params: { url } })); await new Promise(r => setTimeout(r, 1500)); console.log(url); process.exit(0);
}
const c = await connect();
const out = v => console.log(typeof v == "string" ? v : JSON.stringify(v));
const BY = t => `const t=${JSON.stringify(t)};const e=[...document.querySelectorAll('button,[role=menuitem],li,a,span,div')].filter(e=>e.children.length==0&&e.textContent.trim()==t&&e.getBoundingClientRect().width>0).pop();if(!e)return null;const b=e.getBoundingClientRect();return [b.x+b.width/2,b.y+b.height/2]`;
const WINS = `return [...document.querySelectorAll('section.wm-win')].map(e=>{const b=e.getBoundingClientRect();return {id:e.id,title:(e.querySelector('header,[class*=title]')||e).textContent.trim().slice(0,30),x:Math.round(b.x),y:Math.round(b.y),w:Math.round(b.width),h:Math.round(b.height),frame:e.dataset.frame}})`;
if (cmd == "look") { const f = a[0] || "tmk-look.png"; await c.look(f); console.log(f) }
else if (cmd == "key") { const M = { alt: 1, ctrl: 2, meta: 4, shift: 8 }; await c.key(a[0], a.slice(1).reduce((s, m) => s | (M[m] || 0), 0)); console.log("key", a.join("+")) }
else if (cmd == "click") { await c.click(+a[0], +a[1], { right: a.includes("right"), n: a.includes("dbl") ? 2 : 1 }); console.log("clicked", a.join(" ")) }
else if (cmd == "move") { await c.mouse("mouseMoved", +a[0], +a[1]); console.log("moved") }
else if (cmd == "drag") { await c.drag(...a.map(Number)); console.log("dragged") }
else if (cmd == "text") { await c.send("Input.insertText", { text: a.join(" ") }); console.log("typed") }
else if (cmd == "face") out(await c.face(a[0], a[1]));
else if (cmd == "menu") {   // the top bar's app menu (the focused window's Minimize, Tile Left, Close Window, ...)
  if (!await c.ev(`return document.getElementById("tb-app")?.getAttribute("aria-expanded")=="true"`)) { const r = await c.ev(`const b=document.getElementById("tb-app").getBoundingClientRect();return [b.x+b.width/2,b.y+b.height/2]`); await c.click(r[0], r[1]); await c.sleep(150) }
  const p = await c.ev(BY(a[0])); if (!p) { console.log("no item", a[0]); process.exit(1) } await c.click(p[0], p[1]); console.log("menu", a[0]);
}
else if (cmd == "by") { const p = await c.ev(BY(a[0])); if (!p) { console.log("none", a[0]); process.exit(1) } await c.click(p[0], p[1]); console.log("clicked", p) }
else if (cmd == "eval") out(await c.ev(a[0]));
else if (cmd == "reload") { await c.send("Page.reload"); await c.sleep(1500); console.log("reloaded") }
else if (cmd == "wins") out(await c.ev(WINS));
else { console.error("unknown command; see the header of drive.mjs"); process.exit(1) }
c.close(); process.exit(0);
