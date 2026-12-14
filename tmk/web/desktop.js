"use strict";
// The windows of the page: apps and cards of the Desktop (tmk/desktop.py), the dock, the launcher and the settings menu.
// The server decides what a window shows (frames); this file draws it, moves it and sends back what the user did: a window id, the frame's rev,
// a block id, an item index, a key or form values. It never builds a command. Text goes in with textContent; geometry is set through the CSSOM
// (el.style.x = ...), which the CSP allows, never through a style attribute. The pure part (snap zones, tiling, clamping) is geometry.js.
// Everything but `desk` is private to the closure, so nothing here can clash with app.js (they share one global scope); app.js calls
// desk.init(), sync(), message(m), look(m), open(name) and key(e), and reads desk.on.

const desk = (() => {
  const self = { on: false };
  const wins = new Map();                                     // id -> window record, in the order they opened
  const st = { apps: [], pins: [], config: { keys: {}, layout: { web: "split" } }, look: { tokens: {} }, popouts: 0, focus: "", top: 10, layout: "split",
    syncing: false, again: false, queue: [], want: "", handles: new Map(), narrow: false, popped: "", gen: 0, gone: new Set(), busy: { seq: 0, apps: {} } };
  const BUILTIN = { console: { title: "Console", icon: "console" }, canvas: { title: "Canvas", icon: "canvas" } };
  const SYNC_MS = 10000;                                      // the longest a snapshot may take: one that never comes must not keep the next one from being asked for
  const FKEYS = ["F2", "F4", "F7", "F8", "F9"];                // F1, F3, F5, F6 and F10 to F12 belong to the browser
  let geo = {};
  try { geo = JSON.parse(sessionStorage.getItem("tmk-geo") || "{}"); } catch { /* none kept */ }
  const el = (id) => document.getElementById(id);
  const tok = (k, d) => (st.look.tokens && st.look.tokens[k] != null ? st.look.tokens[k] : d);
  const area = () => ({ w: el("desk").clientWidth, h: el("desk").clientHeight });
  const gap = () => tok("gap", 8);
  const list = () => [...wins.values()];
  const shown = (w) => !w.min && !w.popped;
  const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
  // A node moves between two parents without being rebuilt where the browser can (`moveBefore` keeps an iframe's document and a focus); else it is appended.
  // Appending drops a focus inside the node, so that is put back.
  const put = (parent, node) => {
    try { parent.moveBefore(node, null); } catch {
      const act = document.activeElement, held = !!act && node.contains(act);
      parent.append(node);
      if (held) act.focus({ preventScroll: true });
    }
  };

  // ---- icons ------------------------------------------------------------------------------------------------------------------
  const PATHS = {
    console: "M2 3h12v10H2z M4.5 6.5l2 1.5-2 1.5 M8 10.5h3.5", canvas: "M2 3h12v10H2z M5 10.5V8 M8 10.5V5.5 M11 10.5V8.5",
    calc: "M3.5 2h9v12h-9z M5.5 4.5h5v2h-5z M5.5 9.5h.01 M8 9.5h.01 M10.5 9.5h.01 M5.5 12h.01 M8 12h.01 M10.5 12h.01",
    monitor: "M1.5 8.5h3l1.5-5 3 9 1.5-4h4", chart: "M2 13.5h12 M4.5 11V8 M8 11V3.5 M11.5 11V6.5",
    apps: "M2.5 2.5h4.5v4.5H2.5z M9 2.5h4.5v4.5H9z M2.5 9h4.5v4.5H2.5z M9 9h4.5v4.5H9z",
    look: "M2 4.5h7 M12 4.5h2 M2 8h2 M7 8h7 M2 11.5h8 M13 11.5h1 M10.5 3v3 M5.5 6.5v3 M11.5 10v3",
    min: "M3.5 8h9", max: "M3.5 3.5h9v9h-9z", restore: "M5.5 5.5h7v7h-7z M3.5 10.5v-7h7", close: "M4 4l8 8 M12 4l-8 8",
    popout: "M9 3h4v4 M13 3L7.5 8.5 M11 9.5V13H3V5h3.5",
  };

  function icon(name, label) {
    if (PATHS[name]) {
      return s("svg", { class: "ico", viewBox: "0 0 16 16", "aria-hidden": "true" },
        s("path", { d: PATHS[name], fill: "none", stroke: "currentColor", "stroke-width": "1.4", "stroke-linecap": "round", "stroke-linejoin": "round" }));
    }
    return s("svg", { class: "ico", viewBox: "0 0 16 16", "aria-hidden": "true" }, s("rect", { x: 2, y: 2, width: 12, height: 12, rx: 3, fill: "none",
      stroke: "currentColor", "stroke-width": "1.4" }), s("text", { x: 8, y: 11.2, "text-anchor": "middle", fill: "currentColor", "font-size": "8" }, (label || "?").slice(0, 1).toUpperCase()));
  }

  // ---- geometry kept for the tab ------------------------------------------------------------------------------------------------
  let saveTimer = 0;
  const key = (w) => w.name;
  function save() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      for (const w of list()) geo[key(w)] = { rect: w.want || w.rect, state: w.state, zone: w.zone, restore: w.restore, min: w.min };
      try { sessionStorage.setItem("tmk-geo", JSON.stringify(geo)); } catch { /* full or private: the windows just start fresh next time */ }
    }, 300);
  }

  // ---- window chrome --------------------------------------------------------------------------------------------------------------
  function build(w) {
    const btn = (cls, label, ico, fn) => h("button", { type: "button", class: `wb ${cls}`, "aria-label": label, title: label, onclick: fn }, icon(ico));
    w.titleEl = h("h2", { class: "wname", id: `wn-${w.id}` });
    w.trustEl = h("span", { class: "wtrust", text: "web", title: "Shaped by web content: what this window does is held for :approve", hidden: true });
    w.busyEl = h("span", { class: "wbusy", role: "status", hidden: true }, h("i", { class: "wdot", "aria-hidden": "true" }), h("span", { class: "wsr" }));
    w.bPop = btn("pop", "Pop out", "popout", () => popOut(w));
    w.bMin = btn("min", "Minimize", "min", () => minimize(w));
    w.bMax = btn("max", "Maximize", "max", () => toggleMax(w));
    w.bClose = btn("close", "Close", "close", () => closeIt(w));
    w.bPop.hidden = !!w.builtin || !st.popouts || !!st.popped;
    w.bClose.hidden = !!w.builtin;
    if (st.popped) { w.bMin.hidden = true; w.bMax.hidden = true; }
    w.body = h("div", { class: "wbody" });
    w.sees = new ResizeObserver(() => { if (w.grid && w.frame && !w.el.hidden) fillLast(w); reportSize(w); atRest(w); });      // (the body, and the blocks that are drawn later: a chart, a picture)
    if (!w.builtin) w.sees.observe(w.body);
    w.el = h("section", { class: "win", role: "region", "aria-labelledby": `wn-${w.id}`, tabindex: "-1", "data-win": w.id },
      h("header", { class: "wtitle" }, h("span", { class: "wicon" }, icon(w.icon || w.name, w.title)), w.titleEl, w.trustEl, w.busyEl,
        h("span", { class: "wbtns" }, w.bPop, w.bMin, w.bMax, w.bClose)),
      w.body, ["n", "s", "e", "w", "ne", "nw", "se", "sw"].map((d) => h("i", { class: `rz ${d}`, "data-edge": d })));
    if (!w.builtin) {
      w.err = h("p", { class: "werr", role: "alert", hidden: true });
      w.grid = h("div", { class: "blocks" });
      w.body.append(w.err, w.grid);
    }
    w.el.querySelector(".wtitle").addEventListener("pointerdown", (e) => startDrag(w, e));
    w.el.querySelector(".wtitle").addEventListener("dblclick", (e) => { if (!e.target.closest("button")) toggleMax(w); });
    w.el.addEventListener("pointerdown", (e) => { if (e.target.classList.contains("rz")) startResize(w, e.target.dataset.edge, e); });
    el("desk").append(w.el);
  }

  function place(w) {
    const r = w.rect, o = w.el.style;
    w.el.classList.toggle("docked", !!w.docked);
    w.el.classList.toggle("tiled", !w.docked && (w.state === "zone" || !!w.tiled));      // tiled windows touch: they cast a small shadow
    if (w.docked) {                                           // in the canvas column: its own width, the height of its definition
      for (const k of ["left", "top", "width"]) o[k] = "";
      o.height = `${Math.min(w.def.h, 520)}px`;
      return;
    }
    o.left = `${r.x}px`;
    o.top = `${r.y}px`;
    o.width = `${r.w}px`;
    o.height = `${r.h}px`;
    w.el.classList.toggle("max", w.state === "max");
    const label = w.state === "normal" ? "Maximize" : "Restore";
    w.bMax.setAttribute("aria-label", label);
    w.bMax.title = label;
    w.bMax.replaceChildren(icon(w.state === "normal" ? "max" : "restore"));
  }

  function newWin(rec) {
    const w = { id: rec.id, kind: rec.kind, name: rec.name, title: rec.title || rec.name, icon: rec.icon || "", trust: rec.trust || "", builtin: !!rec.builtin,
      rev: 0, sent: null, frame: null, views: new Map(), state: "normal", zone: "", restore: null, min: false, popped: false, dirty: false, z: 0, rect: null,
      def: { w: rec.w || 420, h: rec.h || 480 }, uid: rec.uid || "" };
    build(w);
    wins.set(w.id, w);
    const a = area(), g = geo[key(w)];
    const size = { w: Math.min(w.def.w, a.w - 2 * gap()), h: Math.min(w.def.h, a.h - 2 * gap()) };      // the definition's size, but never bigger than the page
    let r = g && g.rect ? g.rect : (w.builtin ? defaultRect(w, a) : Geo.placeNew(wins.size, size, a, takenBy(w), canvasHalf(a), gap()));
    w.want = r;                                               // where the window should be; `rect` is that, kept inside the page as it is now
    w.rect = Geo.clampRect(r, a);
    if (g && g.state && g.state !== "normal") { w.state = g.state; w.zone = g.zone || ""; w.restore = g.restore || null; }
    w.min = !!(g && g.min && w.builtin);
    home(w);
    fit(w);
    syncTitle(w);
    return w;
  }

  // The apps that ui.tmk lists in `layout.panes` sit in the canvas column above the cards, in the split layout; in the desktop layout they float.
  function home(w) {
    const dock = w.kind === "app" && !st.popped && st.layout === "split" && (st.config.layout.panes || []).includes(w.name);
    if (dock === !!w.docked) return;
    w.docked = dock;
    w.bMax.hidden = dock || !!st.popped;
    put(dock ? el("panes") : el("desk"), w.el);
    paintEmpty();
  }

  // Where a new window may go: over the canvas half, with free room beside the open windows (and, in the split layout, clear of the prompt) before a cascade.
  const canvasHalf = (a) => ({ x: Math.round(a.w / 2), y: 0, w: a.w - Math.round(a.w / 2), h: a.h });

  function takenBy(self) {
    const out = list().filter((o) => o !== self && shown(o) && !o.docked && o.rect).map((o) => o.rect);
    if (st.layout === "split") {
      const d = el("desk").getBoundingClientRect(), p = el("prompt").getBoundingClientRect();
      if (p.width) out.push({ x: p.left - d.left, y: p.top - d.top, w: p.width, h: p.height });
    }
    return out;
  }

  function defaultRect(w, a) {
    const g = gap(), half = Math.round((a.w - 3 * g) / 2);
    return w.id === "console" ? { x: g, y: g, w: half, h: a.h - 2 * g } : { x: 2 * g + half, y: g, w: half, h: a.h - 2 * g };
  }

  // Does the window have the temporary room of `setRoom` now?
  const lent = (w) => !!w.temp && w.temp.base === w.want && w.state !== "max" && w.state !== "zone";

  // The rectangle the window should have now: a maximized or snapped one follows the area, a free one is kept inside it.
  function fit(w) {
    const a = area();
    if (w.state === "max") w.rect = Geo.zoneRect("max", a);
    else if (w.state === "zone") w.rect = Geo.zoneRect(w.zone, a, gap());
    else w.rect = Geo.clampRect(lent(w) ? { ...w.want, w: w.temp.w, h: w.temp.h } : w.want || w.rect, a);
    place(w);
    w.el.hidden = !shown(w);
  }

  // A brain's `use` asks for a room of `size` (columns, rows) in the body of a window, or takes it back (null): a temporary size beside `want`, which stays the user's and is the
  // only one saved. A drag, resize, snap or tile by the user puts a new `want` (or a state) in its place, which ends it; a window that cannot take it (docked, snapped, minimised, popped out) is left as it is.
  // Taken back, the desktop is told a size only when it is not the one from before (the user changed it meanwhile).
  function setRoom(w, size) {
    w.temp = null;
    if (size) w.own = w.own || w.told;
    else if (w.own) [w.told, w.own] = [w.own, null];
    if (size && w.kind === "app" && !w.docked && shown(w) && w.state === "normal") {
      const m = room(w);
      w.temp = { base: w.want, w: Math.ceil(size[0] * m.ch + w.rect.w - m.width) + 1, h: Math.ceil(size[1] * m.line + w.rect.h - m.height) + 1 };
    }
    fit(w);
    reportSize(w);
  }

  // What the desktop says of the window's trust now ("web" or ""): every message about a window that is known has it.
  function setTrust(w, trust) {
    if (w.trust === trust) return;
    w.trust = trust;
    syncTitle(w);
  }

  function syncTitle(w) {
    if (w.titleEl.textContent !== w.title) w.titleEl.textContent = w.title;
    w.trustEl.hidden = w.trust !== "web";
    paintBusy(w);
    for (const [b, what] of [[w.bMin, "Minimize"], [w.bClose, "Close"], [w.bPop, "Pop out"]]) b.setAttribute("aria-label", `${what} ${w.title}`);
  }

  // The requests an app has out to a brain (what it asked by itself, a click or a timer): a small mark in the title bar, and a text for a screen reader.
  function paintBusy(w) {
    const n = w.kind === "app" ? st.busy.apps[w.name] || 0 : 0;
    w.busyEl.hidden = !n;
    w.busyEl.lastChild.textContent = n ? `Waiting for a brain: ${n} request${n === 1 ? "" : "s"} out` : "";
    w.busyEl.title = n ? `${n} request${n === 1 ? "" : "s"} out to a brain; :requests stop ${w.name} takes them back` : "";
  }

  // `busy` messages and the snapshot carry a `seq`: only a newer one counts, so a message that arrives late (or twice) says nothing. A snapshot is as new as its seq.
  function busyIn(b, snapshot) {
    if (!b || !(snapshot ? b.seq >= st.busy.seq : b.seq > st.busy.seq)) return;
    st.busy = { seq: b.seq, apps: b.apps || {} };
    for (const w of list()) paintBusy(w);
  }

  function relayout() {
    const a = area();
    st.narrow = a.w < Geo.NARROW || !!st.popped;
    el("desk").classList.toggle("narrow", st.narrow);
    if (a.w === 0 || a.h === 0) return;
    for (const w of list()) fit(w);
    save();
  }

  // ---- focus and order --------------------------------------------------------------------------------------------------------------
  function focusWin(id, keyboard = false) {
    const w = wins.get(id);
    if (!w) return;
    st.focus = id;
    w.z = ++st.top;
    w.el.style.zIndex = String(w.z);
    for (const o of list()) {
      o.el.classList.toggle("focused", o === w);
      o.el.classList.toggle("cur", o === w);
    }
    if (keyboard && shown(w)) w.el.focus({ preventScroll: true });
    paintDock();
  }

  function topmost() {
    return list().filter(shown).sort((a, b) => b.z - a.z)[0];
  }

  // The focus is in the window or on the dock tile of it (`w`), or was there when it went.
  const holds = (w) => { const a = document.activeElement; return !!a && (w.el.contains(a) || (a.dataset.win === w.id && el("dock-tiles").contains(a))); };

  // The window `gone` (minimized, popped out, closed, or none) had the focus: it goes to the next window, or to the prompt. The Console, which holds the prompt
  // in the desktop layout, that was the last one to go is left in its tile, which brings it back.
  function handOver(had, gone) {
    const t = topmost();
    if (t) { focusWin(t.id, had); return; }
    if (!had) return;
    if (gone && gone.id === "console") { paintDock(); [...el("dock-tiles").children].find((n) => n.dataset.win === "console")?.focus({ preventScroll: true }); } else toPrompt();
  }

  // Where the focus goes back to when the launcher or the menu closes: what had it, or, when that is gone or hidden meanwhile, the next window or the prompt.
  function giveBack(from) {
    if (!from || from === document.body) return;
    if (from.isConnected && from.getClientRects().length) from.focus({ preventScroll: true }); else handOver(true);
  }

  function activate(w) {
    if (w.popped) { const hnd = st.handles.get(w.id); if (hnd && !hnd.closed) hnd.focus(); return; }
    show(w);
    focusWin(w.id, true);
    touch(w.id);
  }

  const touch = (id) => { if (!wins.get(id)?.builtin) api("/api/desk_focus", { win: id }).catch(() => {}); };      // the user raised or focused it: the desktop knows which window "the app" is

  function show(w) {
    if (!w.min) return;
    w.min = false;
    w.el.hidden = false;
    if (w.dirty) paint(w);
    save();
  }

  function minimize(w) {
    const had = holds(w);
    w.min = true;
    w.el.hidden = true;
    w.el.classList.remove("focused", "cur");
    if (st.focus === w.id) { st.focus = ""; handOver(had, w); }
    save();
    paintDock();
  }

  function toggleMax(w) {
    if (st.narrow || w.docked) return;
    setZone(w, w.state === "normal" ? "max" : "");
  }

  function setZone(w, zone) {
    w.tiled = false;
    if (!zone) {
      if (w.restore) w.want = w.restore;
      w.restore = null;
      w.state = "normal";
      w.zone = "";
    } else {
      if (w.state === "normal") w.restore = { ...(w.want || w.rect) };
      w.state = zone === "max" ? "max" : "zone";
      w.zone = zone;
    }
    w.min = false;
    fit(w);
    focusWin(w.id);
    save();
  }

  function tile() {
    const todo = list().filter((w) => shown(w) && !w.docked);
    Geo.tileRects(todo.length, area(), gap()).forEach((r, k) => {
      Object.assign(todo[k], { rect: r, want: r, state: "normal", zone: "", restore: null, tiled: true });
      fit(todo[k]);
    });
    save();
  }

  function next() {
    const all = list().filter((w) => !w.popped);
    if (!all.length) return;
    const at = all.findIndex((w) => w.id === st.focus);
    activate(all[(at + 1) % all.length]);
  }

  // ---- drag, snap and resize --------------------------------------------------------------------------------------------------------
  function snapPreview(zone) {
    const p = el("snap");
    if (!zone) { p.classList.remove("on"); return; }
    const r = Geo.zoneRect(zone, area(), zone === "max" ? 0 : gap()), o = p.style;
    o.left = `${r.x}px`;
    o.top = `${r.y}px`;
    o.width = `${r.w}px`;
    o.height = `${r.h}px`;
    p.classList.add("on");
  }

  // A drag follows the pointer on the window (pointer capture, set by the caller, keeps the events coming outside the page) until it is let go.
  function track(move, end) {
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      end();
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  }

  function startDrag(w, e) {
    if (e.button !== 0 || st.narrow || w.docked || e.target.closest("button")) return;
    const bar = e.currentTarget, a0 = el("desk").getBoundingClientRect();
    const from = { x: e.clientX, y: e.clientY };
    let base = { ...w.rect, ...(w.temp && w.temp.base === w.want && { w: w.want.w, h: w.want.h }) }, moved = false, zone = "";      // (a move takes the place only: the size of a brain's `use` is not the user's)
    bar.setPointerCapture(e.pointerId);
    const at = (ev) => ({ x: ev.clientX - a0.left, y: ev.clientY - a0.top });
    const move = (ev) => {
      if (!moved && Math.hypot(ev.clientX - from.x, ev.clientY - from.y) < 4) return;
      const a = area(), p = at(ev);
      if (!moved) {
        moved = true;
        if (w.state !== "normal") {                           // taken off an edge: back to its own size, under the pointer
          const was = w.rect, r = w.restore || { ...was, w: Math.min(was.w, 640), h: Math.min(was.h, 480) };
          base = Geo.clampRect(Geo.grabbed(r, p, was), a);
          Object.assign(w, { state: "normal", zone: "", restore: null });
          from.x = ev.clientX;
          from.y = ev.clientY;
        }
      }
      w.rect = w.want = Geo.clampRect({ ...base, x: base.x + ev.clientX - from.x, y: base.y + ev.clientY - from.y }, a);
      w.tiled = false;
      place(w);
      zone = Geo.snapZone(p, a);
      snapPreview(zone);
    };
    const end = () => {
      snapPreview("");
      if (moved && zone) setZone(w, zone); else if (moved) { fit(w); save(); }
    };
    track(move, end);
  }

  function startResize(w, edge, e) {
    if (e.button !== 0 || st.narrow || w.docked) return;
    e.preventDefault();
    const bar = e.target, from = { x: e.clientX, y: e.clientY }, base = { ...w.rect };
    bar.setPointerCapture(e.pointerId);
    const move = (ev) => {
      Object.assign(w, { state: "normal", zone: "", restore: null });
      w.rect = w.want = Geo.resizeRect(base, edge, ev.clientX - from.x, ev.clientY - from.y, area());
      w.tiled = false;
      place(w);
    };
    const end = () => save();
    track(move, end);
  }

  // ---- frames: in place, by block id ---------------------------------------------------------------------------------------------------
  function ctxOf(w) {
    return { title: w.title, byIndex: w.kind === "app", fit: true, rev: () => w.rev, fire: (block, item, values, extra) => send(w, { block, item: item ?? null, values: values || {}, ...extra }) };
  }

  // The rev is the frame the person saw when they acted; the requests of one window go one after the other, so keys typed fast arrive in order.
  async function send(w, body) {
    const rev = w.rev, v = w.views.get(body.block);
    if (v && v.type === "form") w.sent = { block: body.block, rev };      // the frame that answers it clears what it did not give a value
    try { await inOrder(`win:${w.id}`, () => api("/api/desk_event", { win: w.id, rev, ...body })); } catch (e) { note(e.message, true); }
  }

  function frameIn(w, frame) {
    if (w.frame && frame.rev <= w.rev) return;                // an older frame than the one held
    w.rev = frame.rev;
    w.frame = frame;
    w.title = frame.title || w.title;
    if (!shown(w) || document.hidden) { w.dirty = true; return; }     // drawn when it is seen again
    paint(w);
  }

  function paint(w) {
    w.dirty = false;
    const f = w.frame;
    if (!f || w.builtin) return;
    syncTitle(w);
    const err = f.error || "";
    if (w.err.textContent !== err) w.err.textContent = err;
    w.err.hidden = !err;
    // `kids`: the nodes each parent holds, in order. A frame is flat: a pane marker (a column) comes with the blocks after it up to the next marker, which go in its own
    // element, so a block never changes parent (that would drop its focus, caret and scroll) whatever the spans do; the blocks before the first marker stay in the grid.
    const ctx = ctxOf(w), seen = new Set(), kids = new Map([[w.grid, []]]), had = w.el.contains(document.activeElement);
    let parent = w.grid, columns = 0;
    try {
      for (const [k, b] of f.blocks.entries()) {
        const id = Number.isInteger(b.id) ? b.id : k, sig = JSON.stringify(b);
        let v = w.views.get(id);
        if (v && v.type === b.type && v.el._patch) {
          if (v.sig !== sig) { v.el._patch(b); span(v.el, b.span); }
        } else if (v && v.type === b.type && v.sig === sig) {
          /* unchanged */
        } else {
          const made = block(b, id, ctx);
          if (v) v.el.replaceWith(made);
          v = { el: made };
          w.views.set(id, v);
          if (!["table", "tree", "pane"].includes(b.type)) w.sees.observe(made);
        }
        Object.assign(v, { type: b.type, sig });
        seen.add(id);
        if (b.type === "pane") {
          v.el.classList.toggle("brk", columns++ === 0 && kids.get(w.grid).length > 0);      // the first column starts below the blocks that come before it
          kids.get(w.grid).push(v.el);
          kids.set(v.el, []);
          parent = v.el;
        } else kids.get(parent).push(v.el);
      }
    } catch (e) {
      if (w.faulted !== f.rev) api("/api/desk_fault", { win: w.id, rev: f.rev, why: String(e && e.message || e) }).catch(() => {});   // once for a frame
      w.faulted = f.rev;
      return;
    }
    for (const [id, v] of w.views) if (!seen.has(id)) { v.el.remove(); w.views.delete(id); }
    if (w.sent && f.rev > w.sent.rev) {      // the answer to a form: the app took it (no error), so its fields with no value are empty again; with an error the text stays to be corrected
      const { block: sent } = w.sent, v = w.views.get(sent), b = f.blocks.find((x) => x.id === sent);
      w.sent = null;
      if (!f.error && v && b && v.el._clear) v.el._clear(b);
    }
    for (const [into, order] of kids) {
      let prev = null;
      for (const node of order) {
        if (node.parentNode !== into || node.previousSibling !== prev) into.insertBefore(node, prev ? prev.nextSibling : into.firstChild);
        prev = node;
      }
    }
    if (had && (!document.activeElement || document.activeElement === document.body) && shown(w)) w.el.focus({ preventScroll: true });   // the row or button that had it is gone: the window keeps it
    fillLast(w);
    atRest(w);
    paintDock();
  }

  // A table or tree with "height": "fill" (class `fill`, from app.js) is given the height that its column has left, and scrolls by itself in it. Each such list is first set to its
  // least, the header and two rows (`--fh`, read by desktop.css); then every row of the window's grid that holds one (a list, or a column with one) takes an equal part of what the
  // body has left, a column shares its part between its rows of lists and may grow into the room a taller column beside it leaves. As the terminal does (`Pane.refit`).
  function fillLists(w) {
    const lists = (el) => [...el.children].filter((k) => k.matches(".tablewrap.fill, .tree.fill")), top = (el) => Math.round(el.getBoundingClientRect().top);
    const items = [...w.grid.children].filter((k) => lists(w.grid).includes(k) || k.classList.contains("pane") && lists(k).length);
    if (!items.length) return;
    const row = (l) => (l.querySelector("tbody tr, .tn") || l).offsetHeight, low = new Map();
    for (const l of w.grid.querySelectorAll(".tablewrap.fill, .tree.fill")) {      // (the header and two rows of a table, three items of a tree, and the scrollbar along the bottom)
      low.set(l, Math.min(l.scrollHeight, (l.querySelector("thead") || { offsetHeight: row(l) }).offsetHeight + 2 * row(l) + l.offsetHeight - l.clientHeight));
      l.style.setProperty("--fh", low.get(l) + "px");
    }
    const cs = getComputedStyle(w.body), ext = (el) => Math.max(0, ...[...el.children].map((k) => k.getBoundingClientRect().bottom)) - el.getBoundingClientRect().top;
    const room = w.body.clientHeight - (parseFloat(cs.paddingTop) || 0) - (parseFloat(cs.paddingBottom) || 0), left = Math.max(room - ext(w.grid), 0);
    const share = left / new Set(items.map(top)).size, give = items.map((k) => (k.classList.contains("pane") ? Math.max(Math.min(k.offsetHeight, room) - ext(k), 0) : 0) + share);      // (a column taller than the window scrolls: a list beside it stays in sight)
    for (const l of low.keys()) low.set(l, Math.min(Math.max(...[...l.parentElement.children].filter((k) => top(k) === top(l)).map((k) => k.offsetHeight)), room));      // (the least, or a taller block beside it)
    items.forEach((k, n) => {
      const mine = k.classList.contains("pane") ? lists(k) : [k], rows = new Set(mine.map(top)).size;
      for (const l of mine) l.style.setProperty("--fh", Math.floor(low.get(l) + give[n] / rows) + "px");
    });
  }

  // A buttons block that ends the window (and takes its whole width) is given the height that is left: the grid's last row is `1fr`. The rows of the grid are
  // counted as the browser lays them out (a narrow window stacks the blocks), so this runs again when the window changes size. Not in a window with columns (the
  // last block is the foot of one of them: a column is as tall as what it holds), not for a toolbar (flat or packed left), which keeps its own height, and not in a window
  // with a list that fills, which takes what is left. This one also sizes the lists that fill.
  function fillLast(w) {
    fillLists(w);
    const bs = (w.frame && w.frame.blocks) || [], last = bs[bs.length - 1];
    const fill = !!last && last.type === "buttons" && (last.span || 12) === 12 && !last.variant && !last.align && !bs.some((b) => b.type === "pane" || b.height === "fill");
    w.body.classList.toggle("fill", fill);
    w.grid.style.gridTemplateRows = "";
    if (!fill) return;
    const rows = getComputedStyle(w.grid).gridTemplateRows.split(" ").length;
    w.grid.style.gridTemplateRows = (rows > 1 ? `repeat(${rows - 1}, auto) ` : "") + "minmax(26px, 1fr)";
  }

  // The room of an app window's body in characters, for the app's `resized`: columns of a monospace character (at the size of a text block), rows of the line of a
  // text block, of the body less its padding and with its scroll bar's room kept (the app is to fit without one). Said when the window opens and when the size
  // changes: at most once per animation frame, only when it differs from the last one said (`postNewest`). `ch`, `line`, `width` and `height` are in pixels.
  function room(w) {
    const b = w.body, cs = getComputedStyle(b), px = (k) => parseFloat(cs[k]) || 0;
    const probe = (cls, text) => {
      const p = h("p", { class: cls, text });
      Object.assign(p.style, { position: "absolute", visibility: "hidden", width: "max-content", margin: "0" });
      w.grid.append(p);
      const r = p.getBoundingClientRect();
      p.remove();
      return r;
    };
    const ch = probe("textblock cells", "0".repeat(100)).width / 100, line = probe("textblock", "0").height;
    const width = b.offsetWidth - px("paddingLeft") - px("paddingRight"), height = b.offsetHeight - px("paddingTop") - px("paddingBottom");
    return { ch, line, width, height, cols: ch > 0 ? Math.floor(width / ch + 1e-6) : 0, rows: line > 0 ? Math.floor(height / line + 1e-6) : 0 };
  }

  // One request of a kind for a window in flight at a time, the newest waiting: what is said meanwhile replaces what waits.
  function postNewest(w, path, body) {
    const q = ((w.posts ||= {})[path] ||= {});
    q.next = body;
    if (q.busy) return;
    q.busy = true;
    (async () => {
      for (let b; (b = q.next); ) { q.next = null; try { await api(path, b); } catch (e) { note(e.message, true); } }
      q.busy = false;
    })();
  }

  function reportSize(w) {
    if (w.kind !== "app" || w.sizeFrame) return;
    w.sizeFrame = requestAnimationFrame(() => {
      w.sizeFrame = 0;
      if (!wins.has(w.id) || !shown(w) || w.el.hidden) return;
      const { cols, rows } = room(w);
      if (cols < 1 || rows < 1 || (w.told && w.told[0] === cols && w.told[1] === rows)) return;
      w.told = [cols, rows];
      postNewest(w, "/api/desk_size", { win: w.id, cols, rows, temp: lent(w) });
    });
  }

  // How the window was drawn (`Pane.facts`): each block's place and size in characters of `room` (nearest), the rows of it below the room (none for a table or tree with its header and a row in sight: it scrolls by itself) and the columns past the room's edge or cut by an ellipsis. Pixels decide: a block that ends within half a pixel of the body's end fits, one past it is at
  // least one row out, so rounding never turns a fit into a fault or back. Null while a block is not laid out: no report is no "it fits".
  function drawn(w) {
    const m = room(w), g = w.grid.getBoundingClientRect(), blocks = [], rows = (px) => Math.round(px / m.line);
    if (m.cols < 1 || m.rows < 1) return null;
    for (const b of w.frame.blocks) {
      if (b.type === "pane") continue;                                            // (a marker is not drawn)
      const el = (w.views.get(b.id) || {}).el, r = el && el.getBoundingClientRect();
      if (!r || r.width <= 0) return null;
      const cs = getComputedStyle(el), flat = cs.overflowX === "visible", y = rows(r.top - g.top), h = Math.max(rows(r.height), 1);
      const own = b.type === "table" || b.type === "tree";                       // (it scrolls by itself, as in the terminal: it is out of sight only with less than its header and a row in sight)
      const bad = own ? Math.min(h, m.rows - y) < Math.min(h, 2) : r.bottom - g.top > m.height + 0.5;
      const end = bad ? Math.max(y + h, m.rows + 1) : Math.min(y + h, m.rows), x = Math.floor((r.left - g.left) / m.ch + 1e-6);
      const right = r.left + (flat ? Math.max(el.scrollWidth, el.offsetWidth) : el.offsetWidth);      // (a table scrolls sideways by itself, a picture row runs out)
      const clipped = Math.max(0, ...[...el.querySelectorAll(".ml, .tl")].map((n) => n.scrollWidth - n.clientWidth));      // (the labels of a meter and a tree end in an ellipsis)
      blocks.push({ id: b.id, x, y, w: Math.floor(r.width / m.ch + 1e-6), h: Math.max(end - y, 0), out: Math.max(Math.min(end - y, end - m.rows), 0),
        cut: Math.max(Math.ceil((right - g.left - m.width - 0.5) / m.ch - 1e-6), Math.ceil((clipped - 0.5) / m.ch - 1e-6), 0) });
    }
    return { cols: m.cols, rows: m.rows, need: Math.max(0, ...blocks.map((b) => b.y + b.h)), blocks };
  }

  // Said 0.1 s after the last frame or size (as the terminal does, `Pane.at_rest`), so an app that ticks fast is not measured; not of a frame that waits to be drawn (the page
  // is in the background), nor of a window that is minimised or popped out (the pop-out page says it of its own).
  function atRest(w) {
    clearTimeout(w.rest);
    if (w.kind !== "app") return;
    w.rest = setTimeout(() => {
      if (!wins.has(w.id) || !shown(w) || w.el.hidden || w.dirty || document.hidden || !w.frame) return;
      const d = drawn(w);
      if (d) postNewest(w, "/api/desk_drew", { win: w.id, rev: w.rev, ...d });
    }, 100);
  }

  // ---- messages --------------------------------------------------------------------------------------------------------------------
  function openWin(rec, fromSnapshot) {
    if (!fromSnapshot && !wins.has(rec.win) && st.gone.has(rec.win)) return null;     // closed here already: a late `open` of it is a ghost
    let w = wins.get(rec.win);
    if (w) {                                                  // asked for again: raise it
      setTrust(w, rec.trust || "");
      if (!fromSnapshot) { show(w); focusWin(w.id, st.want === w.id); }
      if (st.want === w.id) st.want = "";
      if (rec.frame) frameIn(w, rec.frame);
      return w;
    }
    if (st.popped && rec.win !== st.popped) return null;
    w = newWin({ id: rec.win, kind: rec.kind, name: rec.name, title: rec.title, icon: rec.icon, trust: rec.trust, w: rec.w, h: rec.h });
    frameIn(w, rec.frame);
    if (!fromSnapshot || !st.focus) focusWin(w.id, st.want === w.id);
    if (st.want === w.id) st.want = "";
    paintDock();
    return w;
  }

  function closeWin(id) {
    const w = wins.get(id);
    if (!w) return;
    const hnd = st.handles.get(id), had = holds(w);
    if (hnd) { if (!hnd.closed) hnd.close(); st.handles.delete(id); }
    w.el.remove();
    wins.delete(id);
    if (!w.builtin) { st.gone.add(id); if (st.gone.size > 500) st.gone.delete(st.gone.values().next().value); }
    if (st.focus === id) st.focus = "";
    if (!st.focus) handOver(had, w);                           // the focus was in the window that went: it goes to the next window, or to the prompt
    paintDock();
    paintEmpty();
    if (st.popped === id) { goneNote("This window was closed."); setTimeout(() => window.close(), 400); }
  }

  // A pop-out page whose window is not there (any more) says so and keeps its structure, so its observers have a desk to measure.
  function goneNote(text) {
    document.body.classList.add("gone");
    if (!el("gone")) document.body.append(h("p", { id: "gone", role: "status", text }));
    else el("gone").textContent = text;
  }

  // A new server (the page was pointed at another token): what it knows of the old one's windows and counters goes.
  function reset() {
    for (const id of [...wins.keys()]) if (!BUILTIN[id]) closeWin(id);
    Object.assign(st, { gen: 0, queue: [], want: "" });
    st.gone.clear();
    paintDock();
  }

  function configIn(m) {
    if (m.config) st.config = { keys: {}, layout: { web: "split" }, ...m.config };
    if (m.apps) st.apps = m.apps;
    if (m.pins) st.pins = m.pins;
    applyLayout();
    if (st.launcher) paintLauncher();
    paintSettings();
  }

  // A message that carries a `gen` is applied only when it is newer than what the page knows (the snapshot's gen, or the last message applied): the
  // desktop makes and sends them in the order of their gens, but a snapshot or a reconnect can show them to the page late or twice.
  function message(m) {
    if (st.syncing) { if (st.queue.length < 500) st.queue.push(m); return; }      // before the first snapshot has said there is a desktop, too
    if (!self.on) return;
    if (typeof m.gen === "number") {
      if (m.gen <= st.gen) return;
      st.gen = m.gen;
    }
    switch (m.type) {
      case "open": openWin(m.win, false); break;
      case "frame": { const w = wins.get(m.win); if (w) { setTrust(w, m.trust ?? w.trust); frameIn(w, m.frame); } break; }
      case "room": { const w = wins.get(m.win); if (w) setRoom(w, m.size); break; }
      case "close": closeWin(m.win); break;
      case "busy": busyIn(m, false); break;
      case "config": configIn(m); break;
      case "look": look(m); break;
      case "note": note(m.text); break;
    }
  }

  async function sync() {
    if (st.syncing) { st.again = true; return; }                // asked while one is on its way (a reconnect): its answer may be older than the ask, so once more
    st.syncing = true;
    st.queue = [];
    try {
      const d = await api("/api/desk", undefined, SYNC_MS);
      if (!d.desktop) { self.on = false; return; }
      if (!self.on) { self.on = true; el("apps-btn").hidden = false; }
      st.gen = typeof d.gen === "number" ? d.gen : st.gen;
      st.popouts = d.popouts || 0;
      busyIn(d.busy, true);
      if (d.look) look(d.look);
      configIn(d);
      const ids = new Set(d.windows.map((x) => x.win));
      for (const id of [...wins.keys()]) if (!ids.has(id) && !BUILTIN[id]) closeWin(id);
      for (const rec of d.windows) {
        if (st.popped && rec.win !== st.popped) continue;
        const w = wins.get(rec.win);
        if (w) { setTrust(w, rec.trust || ""); frameIn(w, rec.frame); if (w.temp) setRoom(w, null); } else openWin(rec, true);
      }
      if (st.popped && !wins.has(st.popped)) { goneNote("This window is not open any more."); return; }
      applyLayout();
      if (!st.focus && st.layout === "desktop") focusWin("console");
    } catch (e) {
      note(e.message, true);
    } finally {
      st.syncing = false;
      const todo = st.queue;
      st.queue = [];
      todo.forEach(message);
      paintDock();
      if (st.again) { st.again = false; sync(); }
    }
  }

  // ---- layout: split (windows over today's page) or desktop (the console and the canvas are windows too) ---------------------------------
  function applyLayout() {
    if (st.popped) return;
    switchLayout(st.config.layout.web === "desktop" ? "desktop" : "split");
    list().forEach(home);
    paintEmpty();
    // `layout.side`: the canvas's share of the split page in percent (not set: the page as it was, half and half). The columns read two custom
    // properties, which the narrow page's single column ignores.
    const side = st.config.layout.side, share = Number.isFinite(side) ? clamp(side, 20, 60) : 50;
    el("app").style.setProperty("--left", `${100 - share}fr`);
    el("app").style.setProperty("--right", `${share}fr`);
  }

  function switchLayout(want) {
    if (want === st.layout && (want === "split" || wins.has("console"))) return;
    const tr = el("transcript"), cv = el("canvas"), act = document.activeElement, keep = [[tr, tr.scrollTop], [cv, cv.scrollTop]];
    if (want === "desktop") {
      for (const id of Object.keys(BUILTIN)) {
        const w = newWin({ id, kind: "builtin", name: id, title: BUILTIN[id].title, icon: BUILTIN[id].icon, builtin: true });
        put(w.body, el(id === "console" ? "term" : "canvas-wrap"));
        w.z = id === "console" ? 1 : 2;                          // under the windows that are open (theirs start above 10), not over them
        w.el.style.zIndex = String(w.z);
      }
    } else {
      put(el("app"), el("term"));                                // out of the windows first: removing a window removes what is in it
      put(el("app"), el("canvas-wrap"));
      for (const id of Object.keys(BUILTIN)) {
        const w = wins.get(id);
        if (w) { w.el.remove(); wins.delete(id); }
      }
      if (BUILTIN[st.focus]) st.focus = "";
    }
    st.layout = want;
    document.body.classList.toggle("desktop", want === "desktop");
    try { sessionStorage.setItem("tmk-layout", want); } catch { /* the page just draws split first */ }
    for (const [node, top] of keep) node.scrollTop = top;
    if (act && act.isConnected && document.activeElement !== act) act.focus({ preventScroll: true });
    else if (act && !act.isConnected) handOver(true);          // it was in a window that went with the layout
    relayout();
    paintDock();
  }

  // ---- the look ----------------------------------------------------------------------------------------------------------------------
  function look(m) {
    if (!m) return;
    if (typeof m.stamp === "string") paintTheme(m.stamp);
    if (!m.tokens) return;
    const sig = JSON.stringify(m);                            // the poll says the same thing most of the time: nothing to redo then
    if (sig === st.lookSig) return;
    st.lookSig = sig;
    st.look = m;
    const b = document.body.dataset, t = m.tokens;
    Object.assign(b, { buttons: t.buttons, wallpaper: t.wallpaper, shadow: String(t.shadow), density: t.density, glass: t.opacity < 1 ? "1" : "0" });
    relayout();
    paintSettings();
  }

  // ---- the dock --------------------------------------------------------------------------------------------------------------------------
  let dockSig = "";
  function paintDock() {
    const dock = el("dock"), all = list().sort((a, b) => (a.builtin === b.builtin ? 0 : a.builtin ? -1 : 1));
    const visible = !st.popped && self.on && (st.layout === "desktop" || all.length > 0);
    dock.hidden = !visible;
    const sig = JSON.stringify([visible, all.map((w) => [w.id, w.title, w.icon, w.min, w.popped, w.id === st.focus])]);
    if (sig === dockSig) return;
    dockSig = sig;
    const act = document.activeElement, held = el("dock-tiles").contains(act) ? act.dataset.win : null;      // a tile with the focus keeps it over the repaint
    el("dock-tiles").replaceChildren(...all.map((w) => h("button", { type: "button", "data-win": w.id, class: "tile" + (w.id === st.focus && !w.min ? " on" : "") + (w.min ? " min" : "") + (w.popped ? " popped" : ""),
      "aria-pressed": String(w.id === st.focus && !w.min), "aria-label": w.title + (w.min ? " (minimized)" : w.popped ? " (in its own window)" : ""), title: w.title,
      onclick: () => (w.id === st.focus && !w.min && !w.builtin ? minimize(w) : activate(w)) }, icon(w.icon || w.name, w.title), h("span", { class: "tl", text: w.title }))));
    if (held) [...el("dock-tiles").children].find((n) => n.dataset.win === held)?.focus({ preventScroll: true });
  }

  // ---- opening, closing, pop-out ----------------------------------------------------------------------------------------------------
  async function open(name) {
    try {
      const d = await api("/api/desk_open", { name });
      st.want = d.win;
      const w = wins.get(d.win);
      if (w) { st.want = ""; activate(w); }
      return true;
    } catch (e) {
      note(e.message, true);
      return false;
    }
  }

  async function closeIt(w) {
    if (w.builtin) return minimize(w);
    try { await api("/api/desk_close", { win: w.id }); } catch (e) { note(e.message, true); }
  }

  async function popOut(w) {
    let r;
    try { r = await api("/api/desk_popout", { win: w.id }); } catch (e) { note(e.message, true); return; }
    if (!r.ok) { note("This window cannot be popped out: the policy allows no more pop-outs.", true); return; }
    const a = w.rect, hnd = window.open(`/#popout=${w.id}`, `tmk-${w.id}`, `popup,width=${Math.round(a.w)},height=${Math.round(a.h + 40)}`);
    if (!hnd) { note("The browser blocked the pop-out window. Allow pop-ups for this page and try again.", true); return; }
    st.handles.set(w.id, hnd);
    const had = holds(w);
    w.popped = true;
    fit(w);
    if (st.focus === w.id) { st.focus = ""; handOver(had, w); }
    paintDock();
  }

  setInterval(() => {
    for (const [id, hnd] of st.handles) {
      const w = wins.get(id);
      if (!hnd.closed) continue;
      st.handles.delete(id);
      if (w) { w.popped = false; fit(w); if (w.dirty) paint(w); focusWin(id); }
    }
  }, 1000);

  // ---- the launcher ----------------------------------------------------------------------------------------------------------------------
  let launchFrom = null, sel = 0, rows = [];

  const LOOK = "look:";                                       // the launcher's own row for the settings menu: no app can have a name with a colon

  function entries() {
    const q = el("lq").value.trim().toLowerCase();
    const apps = st.apps.map((a) => ({ ref: a.name, title: a.title || a.name, about: a.about || "", icon: a.icon || a.name, app: a }));
    const pins = st.pins.map((p) => ({ ref: `pin:${p}`, title: p, about: "Pinned canvas", icon: "canvas", pin: p }));
    const looks = { ref: LOOK, title: "Look", about: "Theme, density, font, wallpaper and layout", icon: "look" };
    return [...apps, ...pins, looks].filter((e) => !q || `${e.title} ${e.ref} ${e.about}`.toLowerCase().includes(q));
  }

  function keyOf(name) {
    const hit = Object.entries(st.config.keys || {}).find(([, v]) => v === `app:${name}`);
    return hit ? hit[0] : "none";
  }

  function paintLauncher() {
    rows = entries();
    sel = Math.min(sel, Math.max(0, rows.length - 1));
    const q = el("lq"), act = document.activeElement, held = el("llist").contains(act) ? act.getAttribute("aria-label") : null;
    el("llist").replaceChildren(...(rows.length ? rows.map((r, k) => {
      const a = r.app, own = a && a.installed, k0 = own ? keyOf(a.name) : "none";
      const li = h("li", { role: "option", id: `lo-${k}`, "aria-selected": String(k === sel), class: k === sel ? "sel" : "" },
        h("span", { class: "lmain", onclick: () => launch(r.ref) }, icon(r.icon, r.title), h("span", { class: "lt", text: r.title }), h("span", { class: "la", text: r.about }),
          a && a.open ? h("span", { class: "badge", text: "open" }) : null, a && !a.installed ? h("span", { class: "badge", text: "ships with tmk-os" }) : null,
          a && a.web ? h("span", { class: "badge warn", text: "web", title: "Shaped by web content" }) : null),
        own ? h("span", { class: "lact" },
          h("select", { "aria-label": `Function key for ${r.title}`, onchange: (e) => assignKey(a.name, k0, e.target.value) },
            [...new Set(["none", "f7", "f8", "f9", k0])].map((f) => h("option", { value: f, text: f === "none" ? "no key" : f.toUpperCase(), selected: f === k0 }))),
          h("button", { type: "button", text: "Remove", "aria-label": `Remove ${r.title}`, onclick: () => removeApp(a) })) : null);
      return li;
    }) : [h("li", { class: "none", text: "Nothing matches." })]));
    q.setAttribute("aria-activedescendant", rows.length ? `lo-${sel}` : "");
    if (held !== null) ([...el("llist").querySelectorAll("[aria-label]")].find((n) => n.getAttribute("aria-label") === held) || q).focus({ preventScroll: true });   // a repaint keeps the focus
  }

  function launcher(on = el("launcher").hidden) {
    const box = el("launcher");
    if (on === !box.hidden) return;
    box.hidden = !on;
    st.launcher = on;
    if (on) {
      launchFrom = document.activeElement;
      el("lq").value = "";
      el("lmsg").textContent = "";
      sel = 0;
      paintLauncher();
      el("lq").focus();
    } else giveBack(launchFrom);
    el("apps-btn").setAttribute("aria-expanded", String(on));
  }

  async function launch(ref) {
    launcher(false);
    if (ref === LOOK) { settings(true); return; }
    await open(ref);
  }

  const say = (t) => { el("lmsg").textContent = t; };

  async function removeApp(a) {
    try { await api("/api/desk_remove", { name: a.name }); say(`Removed ${a.title}. Undo brings it back.`); } catch (e) { say(e.message); }
  }

  async function assignKey(name, old, now) {
    try {
      if (old !== "none") await api("/api/desk_key", { key: old, target: "default" });
      if (now !== "none") await api("/api/desk_key", { key: now, target: `app:${name}` });
      say(now === "none" ? "Key cleared." : `${now.toUpperCase()} opens it now.`);
    } catch (e) { say(e.message); paintLauncher(); }
  }

  async function undo() {
    try { say((await api("/api/desk_undo", {})).said); } catch (e) { say(e.message); }
  }

  // ---- the settings menu -----------------------------------------------------------------------------------------------------------------
  let settingsFrom = null;
  const styleSet = (key, value) => inOrder("look", () => api("/api/desk_style", { key, value }));
  const CONTROLS = [
    ["Theme", (l) => l.theme || "auto", (l) => l.themes || ["auto"], (v) => styleSet("theme", v)],
    ["Density", (l) => tok("density", "normal"), () => ["compact", "normal", "roomy"], (v) => styleSet("density", v)],
    ["Font size", (l) => (l.size == null ? "default" : String(l.size)), (l) => ["default", "10", "11", "12", "13", "14", "16", "18", "20", ...(l.size == null ? [] : [String(l.size)])], (v) => styleSet("font-size", v)],
    ["Wallpaper", () => tok("wallpaper", "gradient"), () => ["plain", "gradient", "dots"], (v) => styleSet("wallpaper", v)],
    ["Buttons", () => tok("buttons", "right"), () => ["right", "left"], (v) => styleSet("buttons", v)],
    ["Layout", () => st.config.layout.web, () => ["split", "desktop"], (v) => inOrder("look", () => api("/api/desk_layout", { web: v }))],
  ];

  // The menu's selects are made once and updated where they stand: a poll or a choice that the server confirms must not take the focus from the one in use.
  function paintSettings(force = false) {
    const box = el("settings");
    if (box.hidden) return;
    const form = box.querySelector("form"), l = st.look;
    CONTROLS.forEach(([label, get, opts, set], k) => {
      const id = `set-${k}`, cur = get(l), choices = [...new Set(opts(l))];
      let sel = el(id);
      if (!sel) {
        sel = h("select", { id, onchange: async (e) => {
          try { await set(e.target.value); } catch (er) { note(er.message, true); paintSettings(true); }
        } });
        form.append(h("label", { for: id, text: label }), sel);
      }
      if (sel.dataset.options !== choices.join("\n")) {
        sel.dataset.options = choices.join("\n");
        sel.replaceChildren(...choices.map((o) => h("option", { value: o, text: o })));
      }
      if (sel.value !== cur && (force || document.activeElement !== sel)) sel.value = cur;
    });
  }

  function settings(on = el("settings").hidden) {
    const box = el("settings");
    if (on === !box.hidden) return;
    box.hidden = !on;
    el("dock-look").setAttribute("aria-expanded", String(on));
    if (on) { settingsFrom = document.activeElement; paintSettings(); box.querySelector("select").focus(); } else giveBack(settingsFrom);
  }

  // ---- keys -------------------------------------------------------------------------------------------------------------------------------
  const NAMED = { Enter: "enter", Backspace: "backspace", Delete: "delete", Tab: "tab", " ": "space", ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
    Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown" };
  const CHORD = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down", Digit1: "tl", Digit2: "tr", Digit3: "bl", Digit4: "br" };

  function keyName(e) {
    const k = e.key;
    if (e.ctrlKey && !e.altKey && !e.metaKey) return k.length === 1 && /[a-z]/i.test(k) ? `ctrl+${k.toLowerCase()}` : "";
    if (e.ctrlKey || e.altKey || e.metaKey) return "";
    return NAMED[k] || (k.length === 1 && k > " " && k <= "~" ? k : "");
  }

  const typing = (n) => !!n && (/^(INPUT|TEXTAREA|SELECT)$/.test(n.tagName) || n.isContentEditable);

  // Ctrl+Alt+...: the window chords of the design (never with AltGr, which types characters on many keyboards).
  function chord(e) {
    if (!e.ctrlKey || !e.altKey || e.metaKey || e.getModifierState("AltGraph")) return false;
    const code = e.code, w = wins.get(st.focus), free = w && shown(w) && !st.narrow && !w.docked;
    if (code === "Space") { launcher(); return true; }
    if (code === "KeyT") { if (st.narrow) return false; tile(); return true; }
    if (code === "KeyN") { next(); return true; }
    if (code === "KeyW") { if (w) closeIt(w); return true; }
    if (!CHORD[code]) return false;
    if (!free) return false;
    const c = CHORD[code];
    if (c === "left" || c === "right") setZone(w, c);
    else if (c === "up") setZone(w, "max");
    else if (c === "down") { if (w.state !== "normal") setZone(w, ""); else minimize(w); } else setZone(w, c);
    return true;
  }

  // A function key that ui.tmk maps (the default F2 shows the stats, F4 the brains). F1, F3, F5, F6, F10 to F12 are never taken.
  function fkey(e) {
    if (!self.on || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || !FKEYS.includes(e.key)) return false;
    const target = (st.config.keys || {})[e.key.toLowerCase()] || "none";
    if (e.repeat && /^(stats|trace|brains|apps|canvas)$|^(app|pin):/.test(target)) return true;      // a held key acts once: its repeats are swallowed
    if (target === "trace") { note("The brain trace is a panel of the terminal cockpit: start tmk with --tui and type :trace there."); return true; }
    if (target === "stats" || target === "brains") { togglePanel(target); return true; }
    if (target === "apps") { launcher(); return true; }
    if (target === "canvas") { const w = wins.get("canvas"); if (w) activate(w); return !!w; }
    if (!target.startsWith("app:") && !target.startsWith("pin:")) return false;
    const name = target.startsWith("app:") ? target.slice(4) : target, w = list().find((x) => x.name === name);
    if (!w) open(name);
    else if (shown(w) && w.el.contains(document.activeElement)) closeIt(w);      // the key that opened it closes it from inside it only
    else activate(w);
    return true;
  }

  function appKey(e) {
    if (e.defaultPrevented || e.isComposing || st.syncing) return;
    const w = wins.get(st.focus);
    if (!w || w.kind !== "app" || !shown(w) || !w.frame || !w.el.contains(document.activeElement)) return;
    const n = document.activeElement, name = keyName(e);
    if (!name || typing(n) || !(w.frame.keys || []).includes(name)) return;           // a key the app declares beats Enter or Space of a focused button
    e.preventDefault();
    send(w, { key: name });
  }

  function onKey(e) {
    if (e.key === "Escape" && !e.defaultPrevented && !e.isComposing) {      // an Esc that ends an IME composition is not for us
      if (!el("launcher").hidden) { e.preventDefault(); launcher(false); return; }
      if (!el("settings").hidden) { e.preventDefault(); settings(false); return; }
      const w = list().find((x) => x.el.contains(document.activeElement));
      if (w && !el("line").contains(document.activeElement) && !el("term").contains(document.activeElement)) { e.preventDefault(); toPrompt(); }
    }
  }

  function toPrompt() {
    if (st.narrow && st.layout === "split") {                 // a window fills the page there and covers the prompt: it steps aside (the dock brings it back)
      for (const o of list()) o.el.classList.remove("cur", "focused");
      st.focus = "";
      paintDock();
      line.focus({ preventScroll: true });
      return;
    }
    const c = wins.get("console");
    if (c) { show(c); focusWin("console"); }                  // first: on a narrow page only the focused window is on screen, and the prompt is in it
    line.focus({ preventScroll: true });
  }

  // ---- go ---------------------------------------------------------------------------------------------------------------------------------
  function init() {
    st.popped = popoutWin;                                    // (app.js) the window this page is a pop-out of, if any
    if (st.popped) {
      document.body.classList.add("popout");
      el("desk").classList.add("narrow");
      if (!token && window.opener) window.opener.postMessage({ tmk: "token?" }, location.origin);   // a tab opened by script normally keeps the opener's session already
    } else if (sessionStorage.getItem("tmk-layout") === "desktop") {
      document.body.classList.add("desktop");                // before the first snapshot: no flash of the split page
    }
    new ResizeObserver(() => relayout()).observe(el("desk"));
    document.addEventListener("keydown", (e) => { if (self.on && chord(e)) { e.preventDefault(); e.stopPropagation(); } }, true);
    document.addEventListener("keydown", (e) => { appKey(e); onKey(e); });
    document.addEventListener("keydown", (e) => {              // the launcher is modal: Tab goes round inside it
      if (e.key !== "Tab" || el("launcher").hidden) return;
      const all = [...el("launcher").querySelectorAll("input, select, button")].filter((n) => !n.disabled && n.getClientRects().length), act = document.activeElement;
      if (!all.length) return;
      const edge = e.shiftKey ? all[0] : all[all.length - 1];
      if (!all.includes(act) || act === edge) { e.preventDefault(); (e.shiftKey ? all[all.length - 1] : all[0]).focus(); }
    });
    document.addEventListener("focusin", (e) => {              // the keys and chords act on the window that has the focus, however it got it
      const w = e.target.closest && e.target.closest(".win");
      if (w && w.dataset.win !== st.focus) { focusWin(w.dataset.win); touch(w.dataset.win); }
    });
    document.addEventListener("pointerdown", (e) => {
      const w = e.target.closest && e.target.closest(".win");
      if (w) { if (w.dataset.win !== st.focus) focusWin(w.dataset.win); touch(w.dataset.win); }
      const lb = el("launcher");
      if (!lb.hidden && e.target === lb) launcher(false);
      const sb = el("settings");
      if (!sb.hidden && !sb.contains(e.target) && !e.target.closest("#dock-look")) settings(false);
    }, true);
    // A button of an app is clicked without taking the focus (a tile that has it would answer the next Enter or Space too): the window has it.
    document.addEventListener("mousedown", (e) => { if (e.button === 0 && e.target.closest && e.target.closest(".win .blocks button")) e.preventDefault(); });
    document.addEventListener("click", (e) => {
      const w = e.target.closest && e.target.closest(".win");
      if (w && !w.contains(document.activeElement)) w.focus({ preventScroll: true });
    });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) list().forEach((w) => w.dirty && shown(w) && paint(w)); });
    window.addEventListener("message", (e) => {              // a pop-out page asking its opener for the token (same origin only)
      if (e.origin !== location.origin) return;
      if (e.data && e.data.tmk === "token?" && [...st.handles.values()].includes(e.source)) e.source.postMessage({ tmk: "token", token }, location.origin);
      if (e.data && e.data.tmk === "token" && st.popped && !token && typeof e.data.token === "string") {
        token = e.data.token;
        sessionStorage.setItem("tmk-token", token);
        stream();
        sync();
      }
    });
    for (const id of ["apps-btn", "dock-apps"]) el(id).addEventListener("click", () => launcher());
    el("dock-look").addEventListener("click", () => settings());
    el("lq").addEventListener("input", () => { sel = 0; paintLauncher(); });
    el("lq").addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        sel = rows.length ? (sel + (e.key === "ArrowDown" ? 1 : rows.length - 1)) % rows.length : 0;
        paintLauncher();
        el(`lo-${sel}`)?.scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter" && rows[sel]) { e.preventDefault(); launch(rows[sel].ref); }
    });
    el("lundo").addEventListener("click", undo);
  }

  return Object.assign(self, { init, sync, message, look, open, reset, key: fkey });
})();
