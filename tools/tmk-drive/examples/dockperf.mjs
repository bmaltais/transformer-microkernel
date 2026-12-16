// An example of a measurement built on lib.mjs, for the macOS-style Dock app. Not part of the general tools.
// node examples/dockperf.mjs [TILES=20] [SECONDS=3]: rAF frame times in the Dock's face while real mouse events sweep across a Dock of TILES tiles (the page posts the face a state with that many fake apps).
// Prints {tiles, frames, mean, p50, p95, max, over16, over33} in ms. The headed desk is what it measures: the desktop's own compositor, GPU and CSS blur.
import { connect } from "../lib.mjs";
const DOCK = "#lay";      // a selector only the Dock face has
const n = +(process.argv[2] || 20), secs = +(process.argv[3] || 3);
const c = await connect();
const geo = await c.face(`const r=document.querySelector(".tile").getBoundingClientRect();return [r.x,r.y,r.width]`, DOCK);
await c.ev(`const f=document.querySelector("iframe");const g={};const ids=[];const cols=[["#e24","#a02"],["#2a6","#174"],["#36e","#127"],["#e90","#a50"]];
 for(let i=0;i<${n};i++){const id="x"+i;ids.push(id);g[id]={t:"App "+i,s:"<path d='M3 3h10v10H3z' fill='none' stroke='currentColor' stroke-width='1.5'/>",v:"0 0 16 16",c:cols[i%4]}}
 window.__fake=()=>f.contentWindow.postMessage({tmk:"state",state:{tiles:ids,size:56,magnify:96,position:"bottom",bounce:true,recents:true,indicators:true,recent:[],desk:{apps:g,wins:[]}},keys:[],ack:1e9,look:"dark",rev:99999},"*");window.__fake();return 1`);
await c.sleep(600);
await c.face(`window.__stop=0;window.__ft=[];let last=performance.now();const f=t=>{window.__ft.push(t-last);last=t;if(!window.__stop)requestAnimationFrame(f)};requestAnimationFrame(f);return 1`, DOCK);
const r = await c.face(`const rs=[...document.querySelectorAll(".tile")].map(e=>e.getBoundingClientRect());return [Math.min(...rs.map(r=>r.x)),Math.max(...rs.map(r=>r.right)),Math.min(...rs.map(r=>r.y))]`, DOCK);
const y = r[2] + 28, x0 = r[0], x1 = r[1], t0 = Date.now(); let k = 0;
let tiles = 0;
while (Date.now() - t0 < secs * 1000) { if (k % 10 == 0) await c.ev(`window.__fake();return 1`); const p = (k++ % 100) / 100, x = x0 + (x1 - x0) * (p < .5 ? p * 2 : 2 - p * 2); await c.mouse("mouseMoved", x, y); await c.sleep(8) }
tiles = await c.face(`return document.querySelectorAll(".tile").length`, DOCK);
const ft = await c.face(`window.__stop=1;return window.__ft`, DOCK);
ft.shift(); ft.sort((a, b) => a - b); const q = p => ft[Math.min(ft.length - 1, Math.floor(ft.length * p))];
const f1 = v => +v.toFixed(1);
console.log(JSON.stringify({ tiles, asked: n, frames: ft.length, mean: f1(ft.reduce((a, b) => a + b, 0) / ft.length), p50: f1(q(.5)), p95: f1(q(.95)), max: f1(ft[ft.length - 1]), over16: ft.filter(v => v > 17.5).length, over33: ft.filter(v => v > 34).length }));
await c.mouse("mouseMoved", 900, 300); c.close(); process.exit(0);
