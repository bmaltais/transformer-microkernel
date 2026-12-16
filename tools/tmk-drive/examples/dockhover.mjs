// A behavioural measurement of the Dock's magnification, built on lib.mjs: real mouse events sweep along the shelf and past its ends, and every animation frame the face's
// tile rects, its pointer position and the iframe's clip-path (what takes the pointer) are logged. Prints one summary line per sweep:
//   node examples/dockhover.mjs   -> {sweep, maxShift, restAfter, ...}; the frame log of the last run is in dockhover.json beside this file's cwd.
// A cadence-only measurement (dockperf.mjs) cannot see sticking, drift or a magnification that is held: this is what does.
import { writeFileSync } from "node:fs";
import { connect } from "../lib.mjs";
const DOCK = "#lay";
const c = await connect();
const g = await c.face(`const rs=[...document.querySelectorAll(".tile")].map(e=>{const r=e.getBoundingClientRect();return [r.x,r.y,r.width,r.height]});return rs`, DOCK);
const x0 = Math.min(...g.map(r => r[0])), x1 = Math.max(...g.map(r => r[0] + r[2])), y0 = Math.min(...g.map(r => r[1])), S = g[0][2];
const y = y0 + S / 2;
console.error("rest tiles", g.length, "x", Math.round(x0), "..", Math.round(x1), "y", Math.round(y0), "S", S);
await c.face(`window.__log=[];window.__stop=0;const f=t=>{const ts=[...document.querySelectorAll(".tile")].map(e=>{const r=e.getBoundingClientRect();return [Math.round(r.x*10)/10,Math.round(r.width*10)/10]});
  window.__log.push({t:Math.round(t),p:typeof p==="undefined"?null:p,hover:typeof hover==="undefined"?null:hover,clip:document.defaultView.frameElement?null:null,ts});if(!window.__stop)requestAnimationFrame(f)};requestAnimationFrame(f);return 1`, DOCK);
const clip = () => c.ev(`return document.querySelector("iframe.face")?.style.clipPath||""`);
const sweeps = {
  slow: { from: x0 - 20, to: x1 + 20, step: 4, wait: 16 },
  fast: { from: x0 - 20, to: x1 + 20, step: 40, wait: 16 },
  pastLeft: { from: x0 + S, to: x0 - 400, step: 6, wait: 16 },
  pastRight: { from: x1 - S, to: x1 + 400, step: 6, wait: 16 },
};
const out = {};
for (const [name, s] of Object.entries(sweeps)) {
  await c.mouse("mouseMoved", s.from, y0 - 200); await c.sleep(500);
  await c.mouse("mouseMoved", s.from, y); await c.sleep(200);
  const n0 = (await c.face(`return window.__log.length`, DOCK));
  const dir = Math.sign(s.to - s.from), samples = [];
  for (let x = s.from; (s.to - x) * dir > 0; x += dir * s.step) { await c.mouse("mouseMoved", x, y); await c.sleep(s.wait); samples.push([x, await clip()]) }
  await c.mouse("mouseMoved", s.to, y); await c.sleep(150);
  const atEnd = await c.face(`const rs=[...document.querySelectorAll(".tile")].map(e=>e.getBoundingClientRect());return {x:rs.map(r=>Math.round(r.x*10)/10),w:rs.map(r=>Math.round(r.width*10)/10)}`, DOCK);
  await c.sleep(800);
  const rest = await c.face(`const rs=[...document.querySelectorAll(".tile")].map(e=>e.getBoundingClientRect());return {x:rs.map(r=>Math.round(r.x*10)/10),w:rs.map(r=>Math.round(r.width*10)/10)}`, DOCK);
  const log = (await c.face(`return window.__log.slice(${n0})`, DOCK));
  const rest0 = g.map(r => r[0]);
  const shiftNow = atEnd.x.map((v, i) => Math.round((v - rest0[i]) * 10) / 10);
  out[name] = { to: s.to, pointerBeyondEnds: Math.round(s.to < x0 ? x0 - s.to : s.to > x1 ? s.to - x1 : 0), frames: log.length,
    maxScale: Math.max(...atEnd.w) / S, shiftAtEnd: shiftNow.slice(0, 3), widthsAtEnd: atEnd.w.slice(0, 3), widthsRest: rest.w.slice(0, 3), shiftRest: rest.x.map((v, i) => Math.round((v - rest0[i]) * 10) / 10).slice(0, 3),
    clipAtEnd: samples[samples.length - 1][1], log };
}
await c.face(`window.__stop=1;return 1`, DOCK);
writeFileSync("dockhover.json", JSON.stringify(out));
for (const [k, v] of Object.entries(out)) { const { log, ...r } = v; console.log(k, JSON.stringify(r)) }
await c.mouse("mouseMoved", 900, 300); c.close(); process.exit(0);
