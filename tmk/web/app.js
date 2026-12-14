"use strict";
// tmk-os cockpit page: renders Cockpit events (docs/ARCHITECTURE.md) and sends back what the user does.
// Everything the kernel or a brain wrote goes in with textContent; nothing here builds markup from a string.

const $ = (id) => document.getElementById(id);

// ---- token and API --------------------------------------------------------------------------------------------------
// The token arrives in the URL fragment (never sent to a server or a log), is kept per tab and leaves the address bar.
// takeToken() runs at load and on every hashchange: pasting a new URL into the same tab only changes the fragment.
let token = sessionStorage.getItem("tmk-token") || "";
const popoutWin = (/[#&]popout=(w\d{1,9})/.exec(location.hash) || [])[1] || "";   // a pop-out page (desktop.js) shows this one window

async function api(path, body, ms) {                          // ms: give up on an answer that does not come in that time
  const opt = { headers: { "X-TMK-Token": token } };
  if (ms) opt.signal = AbortSignal.timeout(ms);
  if (body !== undefined) {
    opt.method = "POST";
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch(path, opt);
  } catch {
    throw new Error("The server is not reachable.");
  }
  let d = {};
  try {
    d = await r.json();
  } catch { /* an empty body is fine */ }
  if (!r.ok) throw Object.assign(new Error(d.error || `The request failed (${r.status}).`), { status: r.status });
  return d;
}

// ---- state ----------------------------------------------------------------------------------------------------------
let busy = false, last = 0, ready = false;
let hist = [], hi = -1, draft = "";
let pending = [];
let state = { telemetry: {}, pins: [], scores: [] };
const uis = new Map();                                       // ui id -> {id, payload, pinned, card, setPinned}
const closed = new Set(JSON.parse(sessionStorage.getItem("tmk-closed") || "[]"));
let liveEl = null, noteTimer = null;

const transcript = $("transcript"), line = $("line"), canvas = $("canvas");

function add(cls, ...kids) {
  const stick = transcript.scrollTop + transcript.clientHeight >= transcript.scrollHeight - 40;
  const el = h("div", { class: "item " + cls }, ...kids);
  transcript.append(el);
  if (stick && ready) transcript.scrollTop = transcript.scrollHeight;
  return el;
}

function note(text, isErr = false) {
  add(isErr ? "err" : "note", text);
  $("st-note").textContent = text;
  clearTimeout(noteTimer);
  noteTimer = setTimeout(() => ($("st-note").textContent = busy ? "working" : ""), 6000);
}

let busySince = 0, workTimer = null, workText = "working…";

function paintWorking() {
  const secs = Math.max(0, Math.floor((Date.now() - busySince) / 1000));
  $("working-text").textContent = workText;
  $("working-time").textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
}

function setBusy(b) {
  if (b && !busy) { busySince = Date.now(); workText = "working…"; }
  busy = b;
  $("stop").disabled = !b;
  $("st-note").textContent = b ? "working" : "";
  // The unmistakable part: while a turn runs (a brain's several rounds, a fetch, a build) a spinner, what it is doing now and a
  // clock stay above the prompt, in the title and in the placeholder; they go only with the `done` event.
  $("working").hidden = !b;
  line.placeholder = b ? "working… (Stop or Ctrl+C cancels)" : "";
  document.title = (b ? "⏳ " : "") + "tmk-os";
  clearInterval(workTimer);
  workTimer = b ? setInterval(paintWorking, 1000) : null;
  if (b) paintWorking();
  if (!b && liveEl) { liveEl.remove(); liveEl = null; }
}

// A new token means a new server: its event ids and ui ids start again, so what this page remembers about the old one goes.
function takeToken() {
  const m = /[#&]token=([^&]+)/.exec(location.hash);
  if (!m) return;
  const next = decodeURIComponent(m[1]);
  history.replaceState(null, "", location.pathname + location.search);
  if (next === token) return;
  token = next;
  sessionStorage.setItem("tmk-token", token);
  sessionStorage.removeItem("tmk-closed");
  closed.clear();
  last = 0;
  ready = false;
  for (const r of uis.values()) r.card.remove();
  uis.clear();
  transcript.replaceChildren();
  liveEl = null;
  setBusy(false);
  panelKey = "";
  stats = null;
  desk.reset();                                              // its windows, their ids and revs and the desktop's own counter are the old server's too
  paintEmpty();
  stream();                                                  // a no-op while the loop runs: it picks the new token up itself
}
window.addEventListener("hashchange", takeToken);

// ---- events ---------------------------------------------------------------------------------------------------------
function onEvent(ev) {
  last = Math.max(last, ev.id || 0);
  switch (ev.type) {
    case "input":
      add("in", ...folded(ev.text), ev.attachments && ev.attachments.length ? h("span", { class: "att", text: `  [${ev.attachments.join(", ")}]` }) : null);
      if (!ev.beside) setBusy(true);                   // a line beside a turn that waits for a brain (the server decides which may) is no turn of the bar
      break;
    case "ask":
      ask(ev);
      break;
    case "output": {
      if (ev.q) break;                                 // the question window has it; the transcript keeps one line (`ask`)
      const bits = [ev.cmd, ev.tokens != null ? `${ev.tokens} tokens` : null, typeof ev.seconds === "number" ? `${ev.seconds.toFixed(2)} s` : null];
      const meta = h("div", { class: "meta", text: bits.filter(Boolean).join(" · ") });
      const lines = String(ev.text).split("\n").length;
      // A page a brain fetched is its raw material, not the answer: a closed one-line summary, the text one click away.
      if (ev.fold || (/^curl /.test(ev.cmd || "") && String(ev.text).length > 1500)) {
        add("out", h("details", { class: "fold" }, h("summary", { text: `${ev.cmd} · ${lines} lines · ${ev.chars || String(ev.text).length} characters (click to show)` }),
          h("pre", { text: ev.text })), meta);
      } else {
        add("out", h("pre", { text: ev.text }), meta);
      }
      break;
    }
    case "say":
      add("say", h("span", { class: "who", text: ev.brain || "brain" }), ev.text);
      break;
    case "ui":
      showUI(ev.ui, ev.payload, ev.pinned, ev.view);
      add("ui", `Canvas: ${ev.payload && ev.payload.title}`);
      break;
    case "status":
      if (!busy || ev.beside) { add("note", ev.text); break; }      // outside a turn (a sleep pass says what it learned), or of a line beside the turn that waits: a line of its own, the bar goes on
      if (!liveEl) liveEl = add("live", "");
      liveEl.textContent = ev.text;
      if (busy) { workText = ev.text; paintWorking(); }
      break;
    case "error":
      add("err", ev.text);
      break;
    case "done":
      if (!ev.beside) setBusy(false);
      if (ev.cancelled) add("note", "Cancelled.");
      else if (ev.ok === false) add("note", "The turn did not finish cleanly.");
      refreshState();
      break;
  }
}

// ---- the security window: a dialog of this page for an `ask` event; no app or brain can draw or press it. Its answer is the user's typed line with the question's number.
const askBox = $("ask");
let asking = null, armed = false, armTimer = null;
function ask(ev) {
  const was = asking;
  asking = ev.q ? ev : null;
  if (!asking) { if (was) askBox.close(); return; }
  armed = false;
  clearTimeout(armTimer);      // a question that replaces another waits its own half second
  armTimer = setTimeout(() => { armed = true; }, 500);
  add("note", `waiting for your answer: ${ev.brief[0] || ev.why}${ev.brief.length > 1 ? ` (and ${ev.brief.length - 1} more)` : ""}`);
  $("ask-why").textContent = ev.why;
  $("ask-brief").replaceChildren(...ev.brief.map((b) => h("li", { text: b })));
  $("ask-details").textContent = ev.details;
  $("ask-answers").replaceChildren(...ev.answers.map(([label, text]) => h("button", { type: "button", text: label, onclick: () => answer(text) })));
  if (!askBox.open) askBox.showModal();
  $("ask-answers").lastChild.focus();                 // the one that refuses
}
async function answer(text) {
  if (!armed || !asking) return;
  const was = asking;
  asking = null;
  askBox.close();
  try { await api("/api/submit", { line: text, q: was.q }); } catch (e) {
    note(e.message, true);
    if (e.status === 409 && !asking) ask(was);      // busy: the line was not taken and the question still waits
  }
}
askBox.addEventListener("keydown", (e) => { if (!armed) { e.preventDefault(); e.stopPropagation(); } });
askBox.addEventListener("cancel", (e) => { e.preventDefault(); if (asking) answer(asking.answers[asking.answers.length - 1][1]); });      // Esc refuses

function parseSSE(chunk) {
  let type = "message", data = [];
  for (const ln of chunk.split("\n")) {
    if (ln.startsWith("event:")) type = ln.slice(6).trim();
    else if (ln.startsWith("data:")) data.push(ln.slice(5).replace(/^ /, ""));
  }
  if (type === "ready") {
    ready = true;
    transcript.setAttribute("aria-busy", "false");
    transcript.scrollTop = transcript.scrollHeight;
    refreshState();
    desk.sync().then(() => { for (const r of uis.values()) r.repaint(); });   // the desktop's messages are not replayed: a snapshot after every (re)connect; a card gets its Window button once it is known
  } else if (type === "desk") {
    try { desk.message(JSON.parse(data.join("\n"))); } catch (e) { console.error("bad desk message", e); }
  } else if (data.length) {
    try { onEvent(JSON.parse(data.join("\n"))); } catch (e) { console.error("bad event", e); }
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// fetch + a stream reader instead of EventSource: EventSource cannot send the token header, and the token never goes in a URL.
let streaming = false;
async function stream() {
  if (streaming) return;
  streaming = true;
  try { await streamLoop(); } finally { streaming = false; }
}

async function streamLoop() {
  let wait = 500;
  for (;;) {
    try {
      const r = await fetch(`/api/events?since=${last}${popoutWin ? "&popout=" + popoutWin : ""}`, { headers: { "X-TMK-Token": token, "Last-Event-ID": String(last) } });
      if (r.status === 401 || r.status === 403) return setConn("bad", "no access: open the URL printed at start");
      if (r.status === 409) return setConn("bad", "this window cannot be popped out");
      if (!r.ok || !r.body) throw new Error(String(r.status));
      setConn("ok", "live");
      wait = 500;
      const rd = r.body.getReader(), dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { done, value } = await rd.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        for (let i; (i = buf.indexOf("\n\n")) >= 0;) {
          parseSSE(buf.slice(0, i));
          buf = buf.slice(i + 2);
        }
      }
    } catch { /* fall through to the reconnect */ }
    setConn("warn", "reconnecting");
    await sleep(wait);
    wait = Math.min(wait * 2, 5000);
  }
}

function setConn(cls, text) {
  const el = $("st-conn");
  el.className = cls;
  el.textContent = text;
}

// ---- status line ----------------------------------------------------------------------------------------------------
const show = (v) => (v == null ? "–" : typeof v === "boolean" ? (v ? "ok" : "fail") : typeof v === "number" ? fmtN(v) :
  typeof v === "object" ? ("ok" in v ? (v.ok ? `ok (${fmtSec(v.seconds)})` : `failed: ${v.why || "?"}`) : JSON.stringify(v)) : String(v));

function paintStatus() {
  const t = state.telemetry || {};
  $("st-tok").textContent = `${fmtN(t.tok_s)} tok/s`;
  $("st-ctx").textContent = `ctx ${show(t.context_tokens)}`;
  $("st-tools").textContent = `tools ${show(t.tools)}`;
  $("st-brain").textContent = `brain ${show(t.brain)}`;
  $("st-post").textContent = `POST ${show(t.post)}`;
  $("st-net").textContent = `net ${t.net ? "on" : "off"}`;
  $("st-rx").textContent = `reflexes ${show(t.reflexes)} (${show(t.reflex_hits)} hits, ${show(t.brain_calls)} brain calls)`;
  $("st-mem").textContent = `memories ${show(t.memories)}`;
}

let stateSeq = 0, stateShown = 0;
async function refreshState() {
  const mine = ++stateSeq;
  let got;
  try {
    got = await api("/api/state");
  } catch { return; }
  if (mine < stateShown) return;                               // a newer answer is in already
  stateShown = mine;
  state = got;
  hist = state.history || hist;
  for (const t of hist) if (t.includes("[Pasted text #")) for (const m of t.matchAll(TOKEN)) if (+m[1] < LAST_SEEN) pasteN = Math.max(pasteN, +m[1]);   // a token of an older session names nothing of this one
  paintStatus();
  paintTheme(state.theme);
  desk.look(state.look);
  if (panelKind === "stats") refreshStats();
  else if (!$("panel").hidden) paintPanel();
}

// The server's stamp of the desktop theme changes when /theme.css does: load the new sheet beside the old one and drop the old one when it
// is in, so the page never shows unstyled. The first stamp is only remembered (the sheet in the page is at least as new).
let themeStamp = null;
function paintTheme(stamp) {
  if (typeof stamp !== "string" || stamp === themeStamp) return;
  const prev = themeStamp;
  themeStamp = stamp;
  if (prev === null) return;
  const old = $("theme-link"), next = h("link", { rel: "stylesheet", href: `/theme.css?v=${encodeURIComponent(stamp)}` });
  next.addEventListener("load", () => { old.remove(); next.id = "theme-link"; }, { once: true });
  next.addEventListener("error", () => { next.remove(); themeStamp = prev; }, { once: true });
  old.after(next);
}
setInterval(() => document.visibilityState === "visible" && refreshState(), 3000);

// ---- canvas ---------------------------------------------------------------------------------------------------------
// Requests that are one person's actions in a row (keys, clicks) go one after the other: each is sent when the one before has been answered.
const lanes = new Map();
function inOrder(lane, fn) {
  const next = (lanes.get(lane) || Promise.resolve()).then(fn);
  lanes.set(lane, next.catch(() => {}));
  return next;
}

async function fire(ui, block, event, values) {
  try {
    await inOrder(`ui:${ui}`, () => api("/api/ui_event", { ui, block, event: event ?? null, values: values || {} }));
  } catch (e) {
    note(e.message, true);
  }
}

function showUI(id, payload, pinned, view) {
  if (!payload || !Array.isArray(payload.blocks) || closed.has(String(id))) return;
  const old = uis.get(id);
  for (const r of [...uis.values()]) if (view && r.view === view && r.id !== id && !r.pinned) { r.card.remove(); uis.delete(r.id); }
  const rec = { id, payload, pinned: pinned || null, view };
  const ctl = h("span", { class: "ctl" });
  const badge = h("span", { class: "badge", text: "pinned" });
  const paint = () => {
    badge.hidden = !rec.pinned;
    badge.title = rec.pinned ? `Saved as ${rec.pinned}` : "";
    ctl.replaceChildren(...[
      rec.pinned ? h("button", { type: "button", text: "Unpin", onclick: unpin }) : h("button", { type: "button", text: "Pin", onclick: askName }),
      " ",
      desk.on ? h("button", { type: "button", text: "Window", title: "Open this as a window", "aria-label": `Open ${payload.title} as a window`, onclick: toWindow }) : null,
      desk.on ? " " : null,
      h("button", { type: "button", text: "Close", "aria-label": `Close ${payload.title}`, onclick: close }),
    ].filter((x) => x != null));                                // replaceChildren prints a null as the word "null"
  };
  rec.repaint = () => { if (!ctl.querySelector(".pinform")) paint(); };
  const unpin = async () => {
    try { await api("/api/unpin", { name: rec.pinned }); rec.pinned = null; paint(); refreshState(); } catch (e) { note(e.message, true); }
  };
  const close = () => {
    card.remove();
    uis.delete(id);
    closed.add(String(id));
    sessionStorage.setItem("tmk-closed", JSON.stringify([...closed].slice(-200)));
    paintEmpty();
  };
  const toWindow = async () => {
    if (await desk.open(rec.pinned ? `pin:${rec.pinned}` : String(id).startsWith("pin:") ? String(id) : `ui:${id}`)) close();
  };
  const askName = () => {
    const input = h("input", { type: "text", "aria-label": "Name for this app", placeholder: "name", maxlength: "40" });
    const err = h("span", { class: "fielderr", role: "alert" });
    const save = async () => {
      const name = input.value.trim();
      if (!name) { err.textContent = "Give it a name."; return; }
      try { await api("/api/pin", { ui: id, name }); rec.pinned = name; paint(); refreshState(); } catch (e) { err.textContent = e.message; }
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); save(); }
      if (e.key === "Escape") { paint(); ctl.querySelector("button").focus(); }
    });
    ctl.replaceChildren(h("span", { class: "pinform" }, input, h("button", { type: "button", class: "primary", text: "Save", onclick: save }),
      h("button", { type: "button", text: "Cancel", onclick: paint }), err));
    input.focus();
  };
  const ctx = { title: payload.title, fire: (i, item, values) => fire(id, i, item, values) };
  const body = h("div", { class: "body blocks" }, payload.blocks.map((b, i) => block(b, i, ctx)));
  const card = h("article", { class: "card", "aria-label": payload.title }, h("header", {}, h("h3", { text: payload.title }), badge, h("span", { class: "spacer" }), ctl), body);
  paint();
  rec.card = card;
  if (old) { old.card.replaceWith(card); } else $("panes").after(card);                // the windows docked by ui.tmk stay above the cards
  uis.set(id, rec);
  paintEmpty();
}

function paintEmpty() {
  const any = uis.size > 0 || $("panes").childElementCount > 0;   // a window docked over the cards counts as something drawn
  $("empty").hidden = any;
  $("app").classList.toggle("has-ui", any);
}


// ---- panel: pins, brain scores and live stats ----------------------------------------------------------------------
let panelKind = null, panelKey = "", panelShown = null, stats = null;
const PANELS = { pins: "Pinned apps", brains: "Brain scores", stats: "Live stats" };

function togglePanel(kind) {
  panelKind = panelKind === kind ? null : kind;
  const p = $("panel");
  p.hidden = !panelKind;
  p.className = panelKind === "stats" ? "stats" : "";
  p.setAttribute("aria-label", PANELS[panelKind] || "");
  for (const k of Object.keys(PANELS)) $(k + "-btn").setAttribute("aria-expanded", String(panelKind === k));
  panelKey = "";
  if (panelKind) { paintPanel(); refreshState(); }
}

// Repainted only when what it shows changed, so a scroll position, an open "Data table" or a tooltip survives the 3 s poll.
function paintPanel() {
  const p = $("panel"), data = panelKind === "pins" ? state.pins : panelKind === "brains" ? state.scores : stats;
  const key = panelKind + JSON.stringify(data ?? null);
  if (key === panelKey) return;
  panelKey = key;
  const same = panelShown === panelKind, top = p.scrollTop, open = same ? [...p.querySelectorAll("details")].map((d) => d.open) : [];
  const FOCUSABLE = "button, summary, input, select, [tabindex='0']", held = same && p.contains(document.activeElement) ? [...p.querySelectorAll(FOCUSABLE)].indexOf(document.activeElement) : -1;
  panelShown = panelKind;
  if (panelKind === "pins") {
    const pins = state.pins || [];
    p.replaceChildren(pins.length ? h("ul", {}, pins.map((name) => h("li", {}, h("button", { type: "button", text: name, title: "Open", onclick: () => openPin(name) }),
      h("span", { class: "spacer" }), h("button", { type: "button", text: "Unpin", "aria-label": `Unpin ${name}`, onclick: () => unpinName(name) })))) :
      h("span", { text: "No pinned apps. Pin a UI on the canvas to keep it." }));
  } else if (panelKind === "brains") {
    const rows = state.scores || [], cols = [...new Set(rows.flatMap((r) => Object.keys(r)))];
    p.replaceChildren(rows.length ? table({ columns: cols, rows: rows.map((r) => cols.map((c) => (r[c] != null && typeof r[c] === "object" ? JSON.stringify(r[c]) : r[c]))) }, null) :
      h("span", { text: "No scores yet. They build up as brains answer." }));
  } else if (panelKind === "stats") {
    p.replaceChildren(...statsView(stats));
  }
  p.querySelectorAll("details").forEach((d, i) => { d.open = !!open[i]; });
  p.scrollTop = top;
  if (held >= 0) ([...p.querySelectorAll(FOCUSABLE)][held] || p).focus({ preventScroll: true });          // what had the focus is rebuilt: its twin has it now
}

let statsSeq = 0, statsShown = 0;
async function refreshStats() {
  const mine = ++statsSeq;
  let d;
  try { d = await api("/api/stats"); } catch { return; }
  if (panelKind !== "stats" || mine < statsShown) return;
  statsShown = mine;
  stats = d;
  paintPanel();
}

// ---- stats view: figures from /api/stats (docs/ARCHITECTURE.md), shown with the same chart() and table() as a brain's canvas ----------
const MISSING = "–";
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
const fmtN = (v) => (isNum(v) ? (Math.abs(v) >= 10000 ? compactFmt : fullFmt).format(v) : MISSING);
const fmtMB = (v) => (isNum(v) ? `${numFmt.format(v)} MB` : MISSING);
const fmtSec = (v) => (!isNum(v) ? MISSING : v < 1 ? `${Math.round(v * 1000)} ms` : v < 100 ? `${v.toFixed(2)} s` : `${Math.round(v)} s`);

function fmtBytes(v) {
  if (!isNum(v)) return MISSING;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${i ? numFmt.format(v) : v} ${units[i]}`;
}

const statNote = (text) => h("p", { class: "statnote", text });
const section = (title, ...kids) => h("section", {}, h("h3", { text: title }), ...kids);
const countBytes = (n, bytes) => (n == null && bytes == null ? MISSING : `${fmtN(n)} · ${fmtBytes(bytes)}`);

function tile(name, value, sub, extra) {
  return h("div", { class: "tile" }, h("dt", { text: name }), h("dd", { class: "big", text: value }), h("dd", { class: "sub", text: sub || "" }), extra);
}

function shareBar(pct) {
  return h("dd", { class: "bar" }, s("svg", { class: "share", viewBox: "0 0 100 6", preserveAspectRatio: "none", "aria-hidden": "true" },
    s("rect", { class: "track", x: 0, y: 0, width: 100, height: 6 }), s("rect", { class: "fill", x: 0, y: 0, width: pct, height: 6 })));
}

function statsView(d) {
  if (!d) return [statNote("Loading…")];
  const st = d.stats || {}, tel = d.telemetry || {}, ly = d.layers || {}, tn = st.turns || {}, series = st.series || [], latency = st.latency || [];
  const local = tn.local || 0, brain = tn.brain || 0, total = local + brain + (tn.other || 0), pct = tn.local_pct;
  const tiles = h("dl", { class: "tiles" },
    tile("Tokens this session", fmtN(st.tokens), `${total} turn${total === 1 ? "" : "s"}`),
    tile("tok/s now", isNum(tel.tok_s) ? compactFmt.format(tel.tok_s) : MISSING, ""),
    tile("Local share", isNum(pct) ? `${pct}% local` : MISSING, local + brain ? `${local} of ${local + brain} turns` : "no turns yet", isNum(pct) ? shareBar(pct) : null),
    tile("Brain turn, mean", fmtSec(st.brain_seconds), `${brain} brain turn${brain === 1 ? "" : "s"}`),
    tile("Engine memory", fmtMB(tel.engine_mb), ""));
  const out = [section("Session", tiles)];
  if (!series.length && !latency.length) out.push(statNote("No turn has finished yet. Figures and charts appear after the first command."));
  if (series.length) {
    const recent = series.slice(-40), name = (t) => (t.turn ? `#${t.turn}` : "");
    const tips = recent.map((t) => [name(t), t.label].filter(Boolean).join(" · ") || "turn");
    out.push(section("Tokens per turn", chart({ kind: "bar", labels: recent.map((t) => name(t) || "·"),
      series: [{ name: "local", values: recent.map((t) => (t.kind === "brain" ? 0 : t.tokens)) }, { name: "brain", values: recent.map((t) => (t.kind === "brain" ? t.tokens : 0)) }] },
    { stacked: true, tips, h: 210, name: "Tokens per turn" })));
    const byT = new Map(series.map((t) => [t.t, t])), sp = (st.speed || []).slice(-40);
    if (sp.length) {
      const hits = sp.map((x) => byT.get(x.t));
      out.push(section("Speed per turn", chart({ kind: "line", labels: sp.map((x, k) => (hits[k] && name(hits[k])) || "·"), series: [{ name: "tok/s", values: sp.map((x) => x.tok_s) }] },
        { tips: sp.map((x, k) => (hits[k] ? tips[recent.indexOf(hits[k])] : null) || new Date(x.t * 1000).toLocaleTimeString()), h: 210, name: "Speed per turn" })));
    }
  }
  if (latency.length) {
    out.push(section("Latency per command", table({ columns: ["Command", "Runs", "Last", "p50", "Max", "Tokens"],
      rows: latency.map((r) => [r.cmd, fmtN(r.runs), fmtSec(r.last), fmtSec(r.p50), fmtSec(r.max), fmtN(r.tokens)]) }, null, { num: [1, 2, 3, 4, 5] })));
  }
  const facts = [["Context", isNum(tel.context_tokens) ? `${fmtN(tel.context_tokens)} tokens` : MISSING], ["Engine memory", fmtMB(tel.engine_mb)],
    ["Weights", fmtMB(tel.weights_mb)], ["Context refreshes", fmtN(tel.refreshes)], ["DMA reads", countBytes(tel.dma_reads, tel.dma_read_bytes)],
    ["DMA writes", countBytes(tel.dma_writes, tel.dma_write_bytes)]];
  const layers = Array.isArray(ly.layers) ? ly.layers : [], tools = Array.isArray(ly.tools) ? ly.tools : [];
  out.push(section("Memory and DMA", h("dl", { class: "facts" }, facts.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })])),
    layers.length ? table({ columns: ["Layer", "Type", "Size", "What it is"], rows: layers.map((l) => [l.name, l.type, fmtBytes(l.bytes), l.summary || ""]) }, null, { num: [2] }) : statNote("No layers listed."),
    statNote(tools.length ? `Grown tools: ${tools.join(", ")}` : "No tools grown yet.")));
  return out;
}

async function openPin(name) {
  try {
    const d = await api("/api/open", { name });
    if (d && d.payload) { closed.delete(String(d.ui ?? "pin:" + name)); showUI(d.ui ?? "pin:" + name, d.payload, name); }
  } catch (e) { note(e.message, true); }
}

async function unpinName(name) {
  try {
    await api("/api/unpin", { name });
    for (const r of uis.values()) if (r.pinned === name) r.pinned = null;
    refreshState();
  } catch (e) { note(e.message, true); }
}

$("pins-btn").addEventListener("click", () => togglePanel("pins"));
$("brains-btn").addEventListener("click", () => togglePanel("brains"));
$("stats-btn").addEventListener("click", () => togglePanel("stats"));
// F2 anywhere (F1, F3 and F5 belong to the browser; desktop.js sees the keys first and takes only those ui.tmk maps); Escape inside the panel closes it, unless a chart used it to hide its tooltip.
document.addEventListener("keydown", (e) => {
  if (desk.key(e)) { e.preventDefault(); return; }             // a function key that ui.tmk maps (the browser's own use of it, F7's caret browsing, is not wanted then)
  if (!desk.on && e.key === "F2" && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey) { e.preventDefault(); togglePanel("stats"); }   // with a desktop, ui.tmk says what F2 does
});
$("panel").addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || !panelKind) return;
  e.preventDefault();
  const btn = $(panelKind + "-btn");
  togglePanel(panelKind);
  btn.focus();
});

// ---- prompt ---------------------------------------------------------------------------------------------------------
// The prompt is a textarea that grows with its text. A big paste stands in it as a token, `[Pasted text #N +M lines]`, and goes out in full;
// composer.py has the same numbers.
const MAX_TEXT = 200_000, FOLD_AT_LINES = 8, FOLD_AT_CHARS = 2000;
const TOKEN = /\[Pasted text #([0-9]{1,9}) (?:\+[0-9]+ lines?|[0-9]+ characters)\]/g;
const LAST_SEEN = 1e8;                                        // a higher number in the history is no token of ours
const holdsToken = (t) => t.search(TOKEN) >= 0, isToken = (t) => t.trim().replace(TOKEN, "") === "" && t.trim() !== "";
const pastes = new Map();                                      // token number -> the text it stands for
let pasteN = 0;                                                // the last token number used
const chars = (t) => [...t].length;
const plain = (t) => t.replace(/\r\n?|[\v\f\x85\u2028\u2029]/g, "\n");
const isBig = (t) => t.split("\n").length > FOLD_AT_LINES || chars(t) > FOLD_AT_CHARS;
const hasSelection = () => (window.getSelection() || "").toString() !== "" || line.selectionStart !== line.selectionEnd;
const toEnd = () => line.setSelectionRange(line.value.length, line.value.length);
const hints = $("hints");

const pasteToken = (text) => {
  const n = ++pasteN, more = text.split("\n").length - 1;
  pastes.set(n, text);
  return `[Pasted text #${n} ${more ? `+${more} line${more === 1 ? "" : "s"}` : `${chars(text)} characters`}]`;
};
const expand = (text) => text.replace(TOKEN, (m, n) => (pastes.has(+n) ? pastes.get(+n) : m));      // one pass: a token inside a pasted text stays as it is

// A one-line prompt is as tall as an input was; more lines make it taller, up to 40% of the window, and then it scrolls.
const probe = h("textarea", { id: "probe", rows: "1", tabindex: "-1", "aria-hidden": "true" });      // takes the rows of a text, with the width and the font of the prompt
document.body.append(probe);
const rowsHeight = (t) => {
  probe.style.width = line.offsetWidth - (line.offsetWidth - line.clientWidth) + 2 * parseFloat(getComputedStyle(line).borderLeftWidth) + "px";
  probe.value = t;
  return probe.scrollHeight;
};

function grow() {
  const keep = line.scrollTop;
  line.style.height = "";
  const one = line.offsetHeight, full = line.scrollHeight + line.offsetHeight - line.clientHeight, cap = Math.max(one, Math.round(window.innerHeight * 0.4));
  if (full > one) line.style.height = Math.min(full, cap) + "px";
  $("row").classList.toggle("grown", full > one);
  line.scrollTop = keep;
}
window.addEventListener("resize", grow);

function setPrompt(text) {                                         // what a recall, a search or Ctrl+C puts in the prompt
  line.value = text;
  grow();
}

// The caret on the first or last row of the prompt (a wrapped line has several): then Up and Down go on in the history, else they move the caret.
const onFirstRow = () => rowsHeight(line.value.slice(0, line.selectionStart)) <= rowsHeight("x");
const onLastRow = () => rowsHeight(line.value.slice(0, line.selectionStart)) >= rowsHeight(line.value);

function firstRowEnd(t) {                                      // the end of the first row of a recalled text: Up from there goes on to the next entry
  const nl = t.indexOf("\n"), one = rowsHeight("x");
  let lo = 0, top = nl < 0 ? t.length : nl;
  if (rowsHeight(t.slice(0, top)) <= one) return top;
  while (top - lo > 1) {
    const mid = (lo + top) >> 1;
    if (rowsHeight(t.slice(0, mid)) <= one) lo = mid; else top = mid;
  }
  return lo;
}

function insert(text) {                                        // at the caret, over the selection; the browser keeps it for Ctrl+Z
  line.focus();
  if (!document.execCommand("insertText", false, text)) {
    line.setRangeText(text, line.selectionStart, line.selectionEnd, "end");
    line.dispatchEvent(new Event("input", { bubbles: true }));
  }
}

async function send() {
  const typed = line.value;
  if (!typed.trim()) return;
  const text = expand(typed), n = chars(text);
  if (n > MAX_TEXT) { note(`A text can be at most ${MAX_TEXT.toLocaleString("en-US")} characters; this one has ${n.toLocaleString("en-US")}. Nothing was sent.`, true); return; }
  const files = [...pending];
  try {
    await api("/api/submit", { line: text, attachments: files.map(({ name, mime, data }) => ({ name, mime, data })) });
    if (hist[hist.length - 1] !== text) hist.push(text);
    if (line.value.startsWith(typed)) setPrompt(line.value.slice(typed.length));      // only what was sent goes: what was typed or attached while the answer was on its way stays
    hi = -1;
    pending = pending.filter((p) => !files.includes(p));
    paintChips();
  } catch (e) {
    note(e.message, true);
  }
}

async function stop() {
  try { await api("/api/cancel", {}); } catch (e) { note(e.message, true); }
}

$("prompt").addEventListener("submit", (e) => { e.preventDefault(); send(); });
$("stop").addEventListener("click", stop);
line.addEventListener("input", () => {
  hints.textContent = "";
  grow();
});

// A big paste stands in the prompt as a token.
line.addEventListener("paste", (e) => {
  const cd = e.clipboardData;
  if (!cd || cd.files.length) return;                          // files are attached (below)
  const text = plain(cd.getData("text/plain"));
  if (!text) return;
  e.preventDefault();
  const back = text === mine && [...text.matchAll(TOKEN)].some((m) => pastes.has(+m[1]));      // cut here and put back: its tokens go on standing for their texts
  if (!back && (isBig(text) || (holdsToken(text) && !isToken(text)))) { insert(pasteToken(text)); return; }      // words that read like a token stay words inside one
  insert(text);
});
let mine = null;                                               // what was last cut or copied from the prompt
for (const kind of ["cut", "copy"]) line.addEventListener(kind, () => { mine = line.value.slice(line.selectionStart, line.selectionEnd); });

const lcp = (a) => a.reduce((p, c) => { let k = 0; while (k < p.length && p[k] === c[k]) k++; return p.slice(0, k); });

// Tab completes the word before the caret, on the caret's line (that is the whole prompt when it is one line).
async function complete() {
  const v = line.value, at = line.selectionStart, from = v.lastIndexOf("\n", at - 1) + 1, cut = v.slice(from, at);
  const text = cut.length > 1000 ? "x " + cut.slice(-1000) : cut;     // a very long line: the last words are what completes, and none of them is the command
  let c = [];
  try { c = (await api("/api/complete?text=" + encodeURIComponent(text))).candidates || []; } catch (e) { note(e.message, true); return; }
  if (line.value !== v || line.selectionStart !== at) return;
  hints.textContent = c.length > 1 ? c.slice(0, 40).join("  ") + (c.length > 40 ? "  …" : "") : "";
  if (!c.length) return;
  const word = /\S*$/.exec(text)[0], pre = lcp(c);
  if (pre.length >= word.length) {
    line.setRangeText(pre + (c.length === 1 && !pre.endsWith("/") ? " " : ""), at - word.length, at, "end");
    grow();
  }
}

// Ctrl+R: reverse incremental search through the history, like a shell. Enter keeps the match on the line (it does not send).
const search = { on: false, q: "", at: 0, saved: "" };

function searchPaint(found) {
  hints.textContent = `(reverse search) '${search.q}'${found ? "" : "  no match"}`;
}

function searchFind(from) {
  for (let k = Math.min(from, hist.length - 1); k >= 0; k--) {
    if (hist[k].includes(search.q)) {
      search.at = k;
      recalled(hist[k]);
      return searchPaint(true);
    }
  }
  searchPaint(false);
}

function searchEnd(restore) {
  search.on = false;
  hints.textContent = "";
  if (restore) setPrompt(search.saved);
  else hi = -1;
  toEnd();
}

function searchKey(e) {
  if (e.isComposing) return;
  if (e.ctrlKey && e.key === "r") { e.preventDefault(); searchFind(search.at - 1); return; }
  if (e.key === "Escape" || (e.ctrlKey && (e.key === "g" || e.key === "c"))) { e.preventDefault(); searchEnd(true); return; }
  if (e.key === "Backspace") { e.preventDefault(); search.q = search.q.slice(0, -1); searchFind(search.at); return; }
  if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); search.q += e.key; searchFind(search.at); return; }
  if (["Shift", "Control", "Alt", "Meta"].includes(e.key)) return;
  if (e.key === "Enter") e.preventDefault();
  searchEnd(false);
}

// A text of the history in the prompt. What reads like a token there is never one of ours (those went out in full): it stands as a token of its own.
const recalled = (text) => (holdsToken(text) ? setPrompt(pasteToken(text)) : setPrompt(text));

// Up and Down walk the history from the first and the last row. A recalled text puts the caret at the end of its first row when Up came (so Up goes on
// to the next older entry) and at the end of the text when Down came.
function recall(older) {
  if (older) {
    if (hi < 0) { draft = line.value; hi = hist.length; }
    hi = Math.max(0, hi - 1);
  } else {
    hi++;
  }
  const back = hi >= hist.length;
  if (back) hi = -1;
  if (back) setPrompt(draft); else recalled(hist[hi]);
  const text = line.value;
  const at = older ? firstRowEnd(text) : text.length;
  line.setSelectionRange(at, at);
}

// A token goes whole: Backspace or Delete beside it or inside it, or a selection that touches it, takes all of it.
function dropToken(back) {
  let a = line.selectionStart, b = line.selectionEnd;
  for (const m of line.value.matchAll(TOKEN)) {
    const s0 = m.index, e0 = s0 + m[0].length;
    if (!pastes.has(+m[1])) continue;
    if (a === b ? (back ? s0 < a && a <= e0 : s0 <= a && a < e0) : s0 < b && a < e0) { a = Math.min(a, s0); b = Math.max(b, e0); }
  }
  if (a === line.selectionStart && b === line.selectionEnd && a === b) return false;
  line.setSelectionRange(a, b);
  document.execCommand("delete");
  return true;
}

line.addEventListener("keydown", (e) => {
  if (search.on) return searchKey(e);
  const plainKey = !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey, ctrl = e.ctrlKey && !e.altKey && !e.metaKey;
  const composing = e.isComposing || e.keyCode === 229;        // an Enter that ends an IME composition is not a send
  if (e.key === "Enter") {
    if (composing) return;
    e.preventDefault();
    if (e.shiftKey || e.altKey) insert("\n"); else send();
  } else if (ctrl && !e.shiftKey && e.key === "j") {
    e.preventDefault();
    insert("\n");
  } else if (ctrl && !e.shiftKey && e.key === "r") {
    e.preventDefault();
    Object.assign(search, { on: true, q: "", at: hist.length, saved: line.value });
    searchPaint(true);
  } else if (ctrl && !e.shiftKey && e.key === "c") {
    if (hasSelection()) return;
    e.preventDefault();
    if (busy) stop(); else { setPrompt(""); hi = -1; }
  } else if ((e.key === "Backspace" || e.key === "Delete") && !e.metaKey && !composing) {
    if (dropToken(e.key === "Backspace")) e.preventDefault();
  } else if (plainKey && e.key === "ArrowUp" && hist.length && line.selectionStart === line.selectionEnd && onFirstRow()) {
    e.preventDefault();
    recall(true);
  } else if (plainKey && e.key === "ArrowDown" && hi >= 0 && line.selectionStart === line.selectionEnd && onLastRow()) {
    e.preventDefault();
    recall(false);
  } else if (plainKey && e.key === "Tab" && line.value.trim()) {
    e.preventDefault();
    complete();
  }
});
line.addEventListener("blur", () => { if (search.on) searchEnd(false); });

// A long input shows its first lines in the transcript and the rest one click away.
function folded(text) {
  const lines = text.split("\n");
  if (lines.length <= FOLD_AT_LINES && text.length <= FOLD_AT_CHARS) return [text];
  let cut = -1;
  for (let k = 0; k < 3; k++) {
    const i = text.indexOf("\n", cut + 1);
    if (i < 0) { cut = text.length; break; }
    cut = i;
  }
  cut = Math.min(cut, 300);
  const hidden = lines.length - text.slice(0, cut).split("\n").length;
  return [text.slice(0, cut), h("details", { class: "fold" }, h("summary", { text: hidden > 0 ? `+${hidden} line${hidden === 1 ? "" : "s"}` : `+${text.length - cut} characters` }),
    h("pre", { text: text.slice(cut).replace(/^\n/, "") }))];
}

// ---- attachments ----------------------------------------------------------------------------------------------------
const MAX_ATTACH = 8, MAX_BYTES = 15 * 1024 * 1024;

const toBase64 = (f) => new Promise((ok, no) => {
  const r = new FileReader();
  r.onload = () => ok(String(r.result).split(",")[1] || "");
  r.onerror = () => no(new Error(`Could not read ${f.name}.`));
  r.readAsDataURL(f);
});

async function addFiles(files) {
  for (const f of files) {
    if (pending.length >= MAX_ATTACH) { note(`At most ${MAX_ATTACH} attachments.`, true); break; }
    if (pending.reduce((a, p) => a + p.size, f.size) > MAX_BYTES) { note(`${f.name} would take the attachments over 15 MB.`, true); continue; }
    try {
      const ext = (f.type.split("/")[1] || "bin").split(";")[0];
      pending.push({ name: f.name || `pasted-${Date.now()}.${ext}`, mime: f.type.split(";")[0] || "application/octet-stream", data: await toBase64(f), size: f.size });
    } catch (e) { note(e.message, true); }
  }
  paintChips();
}

function paintChips() {
  $("chips").replaceChildren(...pending.map((p, k) => h("span", { class: "chip" }, `${p.name} (${Math.max(1, Math.round(p.size / 1024))} KB)`,
    h("button", { type: "button", text: "×", "aria-label": `Remove ${p.name}`, onclick: () => { pending.splice(k, 1); paintChips(); line.focus(); } }))));
}

$("attach").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", (e) => { addFiles([...e.target.files]); e.target.value = ""; });
const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
document.addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); $("prompt").classList.add("drop"); } });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) $("prompt").classList.remove("drop"); });
document.addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  $("prompt").classList.remove("drop");
  addFiles([...e.dataTransfer.files]);
});
document.addEventListener("paste", (e) => {
  const files = e.clipboardData ? [...e.clipboardData.files] : [];
  if (files.length) { e.preventDefault(); addFiles(files); }
});

// ---- go -------------------------------------------------------------------------------------------------------------
takeToken();
paintEmpty();
desk.init();
refreshState();
stream();
