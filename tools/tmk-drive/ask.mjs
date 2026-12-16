// node ask.mjs [--timeout S] [--raw] [--face SELECTOR] "prompt"   (plus the settings of lib.mjs: --cdp, --ui-port, --state-dir, --csv)
// Types the prompt into the Terminal window of the page (CDP key events: the person watching sees it), waits for tmk's own end-of-turn event (`done` on the page's
// /api/events stream) and prints one JSON line: {text, calls, brain, held, timedOut, ms}. Exit 2 on timeout. One foreground call per prompt.
//   brain: what the brains used on the turn ({calls,input,output,cost}, from the `done` event; absent on a tmk whose `done` event carries no figures, or when no brain was asked)
//   ms: total, turn (typed to done), driver (before typing), brain (sum of seconds), and, only with --face SELECTOR (or env FACE):
//     drawn (typed to the birth of the face frame whose document has SELECTOR; null when it was not redrawn), tail (that birth to done)
import fs from "node:fs";
import { dirname } from "node:path";
import { cfg, connect, events } from "./lib.mjs";
const args = process.argv.slice(2); const opt = (k, d) => { const i = args.indexOf(k); if (i < 0) return d; return args.splice(i, 2)[1] };
const faceSel = opt("--face", process.env.FACE || "");
const limit = +opt("--timeout", "600") * 1000, raw = args.includes("--raw") && args.splice(args.indexOf("--raw"), 1);
const prompt = args.join(" ");
const t0 = Date.now();
const c = await connect();
const { res, ctl } = await events(c); const evs = []; let ready = false, sentAt = 0, doneAt = 0;
const timer = setTimeout(() => ctl.abort(), limit);
const rd = res.body.getReader(), dec = new TextDecoder(); let buf = "";
async function type() {      // into the Terminal's line, as a person does: focus, text, Enter
  await c.ev(`const l=document.querySelector('.tmk-line'); l.focus(); l.select?.(); return !!l`);
  await c.send("Input.insertText", { text: prompt });
  await c.key("Enter"); sentAt = Date.now();
}
try {
  for (;;) {
    const { value, done } = await rd.read(); if (done) break; buf += dec.decode(value, { stream: true });
    let i; while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      if (block.startsWith("event: ready")) { ready = true; await type(); continue }
      const data = block.split("\n").filter(l => l.startsWith("data: ")).map(l => l.slice(6)).join("\n");
      if (!ready || !data || !block.startsWith("id:")) continue;
      const e = JSON.parse(data); e._t = Date.now(); evs.push(e);
      if (e.type == "done") { doneAt = e._t; throw "end" }
    }
  }
} catch (e) { if (e !== "end" && e.name != "AbortError") throw e }
clearTimeout(timer); ctl.abort();
const born = faceSel ? await c.face(`return performance.timeOrigin`, faceSel) : null;      // a reloaded face is a new document: its clock starts when it was made
const total = Date.now() - t0, timedOut = !doneAt, wall = (doneAt || Date.now()) - sentAt, driver = sentAt - t0;
const text = evs.filter(e => e.text && !["input", "line"].includes(e.type)).map(e => e.text).join("\n");
const calls = new Set(evs.filter(e => e.type == "status" && /step \d+/.test(e.text || "")).map(e => /step (\d+)/.exec(e.text)[1])).size;
const held = evs.filter(e => /approv|held|hold/.test(e.type) || /:approve/.test(e.text || "")).map(e => (e.text || e.type)).slice(0, 3);
const done = evs.find(e => e.type == "done") || {};
const drawn = typeof born == "number" && born >= sentAt ? Math.round(born - sentAt) : null;      // the face was redrawn this long after the line was sent (null: not redrawn)
const tail = drawn == null ? null : doneAt - Math.round(born);      // and the turn went on this long after the face was drawn (tmk's check of the draw, the brain's last words)
const brainS = evs.filter(e => e.seconds).reduce((a, e) => a + e.seconds * 1000, 0) | 0;
const rec = { text: raw ? undefined : text.slice(0, +(process.env.MAX || 1000000)), calls, brain: done.brain, held, timedOut, ms: { total, turn: wall, driver, brain: brainS, drawn, tail } };
if (raw) rec.events = evs;
console.log(JSON.stringify(rec));
const b = done.brain || {};
fs.mkdirSync(dirname(cfg.csv), { recursive: true });
if (!fs.existsSync(cfg.csv)) fs.writeFileSync(cfg.csv, "time,prompt,total_ms,turn_ms,driver_ms,brain_ms,calls,timed_out,tok_in,tok_out,cost,drawn_ms,tail_ms\n");
fs.appendFileSync(cfg.csv, `${new Date().toISOString()},${JSON.stringify(prompt.slice(0, 60))},${total},${wall},${driver},${brainS},${calls},${timedOut},${b.input ?? ""},${b.output ?? ""},${b.cost ?? ""},${drawn ?? ""},${tail ?? ""}\n`);
c.close(); process.exit(timedOut ? 2 : 0);
