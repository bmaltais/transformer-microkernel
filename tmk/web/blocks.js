// The block renderer: what a window or a card of tmk draws from a frame's blocks. The desktop (desktop/, built in tmk/web/desk/) imports
// this one file from the server (`/blocks.js`), so a change here reaches it without a build. Everything a brain or the kernel wrote goes in with textContent.
// The page gives it what it cannot own: `setHost({api, note, front, dock, act})`, the way to the server, to the page's note line and (the desktop only) to a window's raise, to the Dock's
// layout (`dock`) and to what a click in the Dock's face asks of the windows (`act`).
"use strict";

const host = { api: null, note: null, front: null, dock: null, act: null };
export function setHost(h) {
  Object.assign(host, h);
}

let uid = 0;                                                   // numbers the forms of a page, for the ids of their fields
const frames = new Set();                                      // {iframe, ctx, block, callbacks, title}
const faces = new Set();                                       // the faces drawn now (see `faceFrame`)

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter((x) => x != null && x !== false));
  return el;
}

const NS = "http://www.w3.org/2000/svg";
function s(tag, props = {}, ...kids) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(props)) if (v != null) el.setAttribute(k, v);
  el.append(...kids.filter((x) => x != null));
  return el;
}

// ---- token and API --------------------------------------------------------------------------------------------------

// ctx (set by the page): {title, fire(block, item, values, extra), byIndex, rev()}. A callback of a block is chosen by an index (a table row of an app, a
// buttons item) or by a name (an html block), and a form or a card's table row gives its values: a block never names a command.
// A renderer may leave `_patch(b)` on its element: a window (paintFrame) updates it in place when a frame brings the same type.
const TONES = ["accent", "ok", "warn", "err", "dim"];
const tone = (t) => (TONES.includes(t) ? ` tone-${t}` : "");

function span(el, n) {
  el.className = el.className.replace(/\s*\bsp\d+\b/g, "");
  if (Number.isInteger(n) && n >= 1 && n < 12) el.classList.add(`sp${n}`);
  return el;
}

function block(b, i, ctx) {
  return span(makeBlock(b, i, ctx), b.span);
}

// A text of block elements (U+2580..U+259F), spaces and newlines is a picture of cells: monospace, rows that touch, no wrapping (style.css `.cells`).
const CELLS = /^[\u2580-\u259F \n]*[\u2580-\u259F][\u2580-\u259F \n]*$/;
const textClass = (b) => "textblock" + (typeof b.text === "string" && CELLS.test(b.text) ? " cells" : "") + tone(b.tone);

function makeBlock(b, i, ctx) {
  switch (b.type) {
    case "text": {
      const p = h("p", { class: textClass(b), text: b.text });
      p._patch = (nb) => { p.className = textClass(nb); if (p.textContent !== nb.text) p.textContent = nb.text; };
      return p;
    }
    case "display": return display(b);
    case "meters": return meters(b);
    case "buttons": return buttons(b, (k) => ctx.fire(i, k, {}));
    case "table": return table(b, (values, k, extra) => (ctx.byIndex ? ctx.fire(i, k, {}, extra) : ctx.fire(i, null, values)), { rev: ctx.rev });
    case "chart": return chart(b, ctx.fit ? { fit: true } : {});
    case "form": return form(b, (values) => ctx.fire(i, null, values));
    case "button": {
      const btn = h("button", { type: "button", class: tone(b.tone).trim(), text: b.label, onclick: () => ctx.fire(i, null, {}) });
      const el = h("div", {}, btn);
      el._patch = (nb) => { btn.className = tone(nb.tone).trim(); if (btn.textContent !== nb.label) btn.textContent = nb.label; };
      return el;
    }
    case "image": {
      const img = h("img", { class: "shot", src: b.src, alt: b.alt || "", tabindex: "0", role: "button", "aria-label": `${b.alt || "Image"} (toggle full size)` });
      const zoom = () => img.classList.toggle("zoom");
      img.addEventListener("click", zoom);
      img.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); zoom(); } });
      return img;
    }
    case "html": return app(b, i, ctx);
    case "pane": return pane(b);
    case "tree": return tree(b, (k, act) => ctx.fire(i, k, {}, { act }), ctx.title);
    default: return h("p", { class: "textblock", text: `(unknown block type ${b.type})` });
  }
}

function setText(el, text) {
  const t = text == null ? "" : String(text);
  if (el.textContent !== t) el.textContent = t;
}

function display(b) {
  const v = h("div", { class: "dv" }), sub = h("div", { class: "ds" }), el = h("div", { class: "display" }, v, sub);
  el._patch = (nb) => {
    el.className = `display al-${nb.align || "left"}${tone(nb.tone)}`;
    setText(v, nb.text);
    setText(sub, nb.sub);
    sub.hidden = !nb.sub;
  };
  el._patch(b);
  return el;
}

// meters: a labelled bar per item; `value` 0..1 or null (no reading). The fill's width is set through the CSSOM (allowed by the CSP, unlike a style attribute).
function meters(b) {
  const el = h("div", { class: "meters" });
  const row = () => {
    const label = h("span", { class: "ml" }), text = h("span", { class: "mv" }), fill = h("i");
    const track = h("div", { class: "track" }, fill);
    const r = h("div", { class: "meter" }, h("div", { class: "mrow" }, label, text), track);
    r._set = (m) => {
      r.className = "meter" + tone(m.tone);
      setText(label, m.label);
      const pct = m.value == null ? null : Math.round(m.value * 100);
      setText(text, m.text || (pct == null ? "-" : `${pct}%`));
      fill.style.width = pct == null ? "0" : `${pct}%`;
      if (pct == null) { track.removeAttribute("role"); track.removeAttribute("aria-valuenow"); } else {
        track.setAttribute("role", "meter");
        track.setAttribute("aria-valuemin", "0");
        track.setAttribute("aria-valuemax", "100");
        track.setAttribute("aria-valuenow", String(pct));
      }
      track.setAttribute("aria-label", m.label);
    };
    return r;
  };
  el._patch = (nb) => {
    el.classList.toggle("many", nb.items.length > 4);         // a long list flows into columns instead of one tall column
    while (el.children.length > nb.items.length) el.lastChild.remove();
    while (el.children.length < nb.items.length) el.append(row());
    nb.items.forEach((m, k) => el.children[k]._set(m));
  };
  el._patch(b);
  return el;
}

// pane: the marker of a column of an app's window, drawn as a 12 column grid of its own (class `blocks`) that holds the blocks up to the next marker. Its width in the
// window's grid is the custom property `--sp` (style.css), not an `spN` class, so that a column can start a row (`brk`, set by the window) and still be N wide.
function pane(b) {
  const el = h("div", { class: "blocks pane" });
  el._patch = (nb) => { el.style.setProperty("--sp", Number.isInteger(nb.span) ? nb.span : 12); };
  el._patch(b);
  return el;
}

// buttons: a grid of `columns`; a click names the item's index, and the server takes the callback from its own copy of the block. `variant: "flat"` has no box
// until hover or focus, `align: "left"` gives each button its own width, packed from the left (both only in CSS, by the classes `flat` and `left`).
function buttons(b, onClick) {
  const el = h("div", { class: "buttons" });
  const one = (k) => {
    const btn = h("button", { type: "button", onclick: () => onClick(k) });
    btn._set = (it) => { btn.className = tone(it.tone).trim(); span(btn, it.span); setText(btn, it.label); };
    return btn;
  };
  el._patch = (nb) => {
    el.className = `buttons cols${nb.columns || 1}${nb.variant === "flat" ? " flat" : ""}${nb.align === "left" ? " left" : ""}`;
    while (el.children.length > nb.items.length) el.lastChild.remove();
    while (el.children.length < nb.items.length) el.append(one(el.children.length));
    nb.items.forEach((it, k) => el.children[k]._set(it));
  };
  el._patch(b);
  return el;
}

function cell(v, num) {
  const text = v == null ? "" : String(v);
  return h("td", { class: num ? "num" : text.length > 40 && text.includes(" ") ? "long" : "", text });
}

// onRow(values, index, extra) runs a row when the block has an `on_row` (a frame may add or drop it); `_patch(b)` keeps the table, its scroll and its rows,
// and changes only the cells that differ. What a click does is decided from the block as it is when the person acts:
// the first click of a chain runs the one-click callback (on_select, or on_row when activate is "click"), the second the double-click one (on_open, or on_row
// otherwise) for the row the first click was on, with the rev it saw (extra: {act: "click" or "open", rev}); Enter runs on_open if there is one, else the one-click
// callback, Space the other way round. The row `selected` has the class `sel` and aria-current. The rows that run something are one tab stop with the arrows, Home and End
// between them (`roving`).
const LONG = 24;      // a cell of more characters than this wraps (a name, a number or a date is shorter and stays on one line)
function table(b, onRow, opt = {}) {
  const head = h("thead"), body = h("tbody"), wrap = h("div", { class: "tablewrap" }, h("table", { class: "data" }, head, body));
  let cols = null, seen = null;
  const hold = roving(body, () => [...body.children].filter((tr) => tr.classList.contains("click"))).hold;
  const isNum = (k) => typeof b.rows[0]?.[k] === "number";
  const live = () => !!onRow && !!(b.on_row || b.on_select || b.on_open);
  const hint = () => b.activate === "click" ? "Click or press Enter to run" : b.on_row ? "Double-click or press Enter to run"
    : b.on_select && b.on_open ? "Click to select, double-click or press Enter to open" : b.on_select ? "Click or press Enter to select" : "Double-click or press Enter to open";
  const go = (r, k, extra) => {
    const values = {};
    r.forEach((v, c) => { values[c] = v; values[b.columns[c]] = v; });
    onRow(values, k, extra);
  };
  const row = () => {
    const tr = h("tr");
    tr.addEventListener("click", (e) => {
      if (!live()) return;
      const one = !!b.on_select || b.activate === "click", two = !!b.on_open || !!b.on_row && b.activate !== "click", was = seen;
      seen = null;
      if (e.detail === 2) {      // the row first pointed at, on the frame seen then; nothing when the first click was not on this table
        if (two && was && Date.now() - was.t < 1000) go(was.r, was.k, { act: "open", rev: was.rev });
      } else if (e.detail < 2) {
        seen = { r: tr._r, k: tr._k, rev: opt.rev && opt.rev(), t: Date.now() };
        if (one) go(tr._r, tr._k, { act: "click", rev: seen.rev });
      }
    });
    tr.addEventListener("mousedown", (e) => { if (e.detail > 1 && live()) e.preventDefault(); });      // a double-click selects no word
    tr.addEventListener("keydown", (e) => {
      if (!live() || (e.key !== "Enter" && e.key !== " ")) return;
      e.preventDefault();
      go(tr._r, tr._k, { act: (e.key === "Enter" ? !!b.on_open : !b.on_select) ? "open" : "click", rev: opt.rev && opt.rev() });
    });
    return tr;
  };
  const dress = (tr) => {
    const on = live();
    if (tr.classList.contains("click") !== on) {
      tr.classList.toggle("click", on);
      if (on) tr.tabIndex = -1; else { tr.removeAttribute("tabindex"); tr.removeAttribute("title"); }      // (`roving` gives one of them the tab stop)
    }
    if (on && tr.title !== hint()) tr.title = hint();
  };
  const fill = (tr, r, k) => {
    tr._r = r;
    tr._k = k;
    dress(tr);
    const on = b.selected === k;
    if (tr.classList.contains("sel") !== on) { tr.classList.toggle("sel", on); if (on) tr.setAttribute("aria-current", "true"); else tr.removeAttribute("aria-current"); }
    while (tr.children.length > r.length) tr.lastChild.remove();
    r.forEach((v, c) => {
      const text = v == null ? "" : String(v), cls = typeof v === "number" || isNum(c) ? "num" : text.length > LONG ? "long" : "";
      const td = tr.children[c] || tr.appendChild(h("td"));
      if (td.textContent !== text) td.textContent = text;
      if (td.className !== cls) td.className = cls;
      if (cls === "long") { if (td.title !== text) td.title = text; } else if (td.title) td.removeAttribute("title");      // (a long cell wraps in the room the window has; whatever still hides, the pointer reads in full)
    });
  };
  wrap._patch = (nb) => {
    b = nb;
    wrap.classList.toggle("fill", b.height === "fill");      // (a window gives it the height that is left: `fillLists` below; a card has no rule for it)
    const settle = hold();
    const key = JSON.stringify(b.columns);
    if (key !== cols) {
      cols = key;
      head.replaceChildren(h("tr", {}, b.columns.map((c, k) => h("th", { scope: "col", class: isNum(k) ? "num" : "", text: c }))));
      body.replaceChildren();
    }
    head.firstChild.childNodes.forEach((th, k) => { const cls = isNum(k) ? "num" : ""; if (th.className !== cls) th.className = cls; });
    while (body.children.length > b.rows.length) body.lastChild.remove();
    b.rows.forEach((r, k) => fill(body.children[k] || body.appendChild(row()), r, k));
    settle();
  };
  wrap._patch(b);
  return wrap;
}

// roving: the rows of a list (those `rows()` gives, in order) are one tab stop (tabindex 0 on one row, -1 on the others) with Up, Down, Home and End between them: the
// WAI-ARIA way for a long list, where Tab would otherwise stop on every row. The stop is on the row last focused; `hold()` is called before the rows change and the function
// it returns after: the stop stays on its row, else goes to the nearest row above that is still there (else the selected row, else the first), and a focus that was on a row
// moves with it; a list that empties while it has the focus gets the focus back on its first row when it fills again, unless it went elsewhere meanwhile (the terminal keeps it,
// as its list is one widget). `move(row)` takes the stop and the focus.
function roving(box, rows) {
  let cur = null;
  const mark = (row) => { cur = row; for (const r of rows()) r.tabIndex = r === row ? 0 : -1; };
  const move = (row) => { mark(row); row.focus(); };
  box.addEventListener("focusin", (e) => { if (rows().includes(e.target)) mark(e.target); });
  box.addEventListener("keydown", (e) => {
    const all = rows(), at = all.indexOf(e.target), to = { ArrowUp: at - 1, ArrowDown: at + 1, Home: 0, End: all.length - 1 }[e.key];
    if (at < 0 || to === undefined || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    if (all[to]) move(all[to]);
  });
  let lost = false;      // the focus was on the list when its last row went: the next row to come gets it back, unless it went to another control meanwhile
  const hold = () => {
    const was = rows(), at = was.indexOf(cur), a = document.activeElement;
    const held = !!cur && a === cur || lost && (!a || a.contains(box));      // (the focus fell back to the window or the page, not to another control)
    return () => {
      const all = rows();
      let to = all.includes(cur) ? cur : null;
      for (let k = at - 1; !to && k >= 0; k--) if (all.includes(was[k])) to = was[k];
      to = to || all.find((r) => r.classList.contains("sel")) || all[0];
      lost = !to && held;
      if (!to) { cur = null; return; }
      mark(to);
      if (held && document.activeElement !== to) to.focus({ preventScroll: true });
    };
  };
  return { hold, move };
}

// The icons of a tree item, by the names of ui_schema.TREE_ICONS (the terminal draws one glyph for each: tmk/tui_blocks.py). A name that is not here draws nothing.
const TREE_ICONS = {
  folder: "M2 4.5h4l1.5 1.5H14v6.5H2z", "folder-open": "M2 12.5v-8h4l1.5 1.5H13v2 M2 12.5l2-4.5h10.5l-2 4.5z", file: "M4 2h5l3 3v9H4z M9 2v3h3",
  text: "M4 2h5l3 3v9H4z M9 2v3h3 M6 8.5h4 M6 11h4", image: "M2.5 3.5h11v9h-11z M2.5 11l3.5-3.5 3 3 2-2 2.5 2.5 M10.5 6h.01",
  audio: "M6 11.5v-8l6-1.5v8 M6 11.5a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0z M12 10a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0z", video: "M2.5 4h8v8h-8z M10.5 7l3-2v6l-3-2",
  code: "M6 4.5L2.5 8 6 11.5 M10 4.5l3.5 3.5-3.5 3.5", archive: "M2.5 3h11v3h-11z M3.5 6v7h9V6 M6.5 9h3", app: "M2 3h12v10H2z M2 6h12 M4 4.5h.01",
  home: "M2.5 8L8 3l5.5 5 M4 7v6.5h8V7", star: "M8 2l1.8 3.8 4.2.5-3.1 2.9.8 4.1L8 11.3 4.3 13.3l.8-4.1L2 6.3l4.2-.5z",
  search: "M7 2.5a4.5 4.5 0 1 1 0 9 4.5 4.5 0 0 1 0-9z M10.5 10.5l3 3", settings: "M2 5h12 M2 11h12 M5.5 3v4 M10.5 9v4",
  trash: "M3 4.5h10 M6.5 4.5V3h3v1.5 M4.5 4.5l.7 9h5.6l.7-9 M7 7v4 M9 7v4", warning: "M8 2.5l6 10.5H2z M8 6.5v3 M8 11.2h.01",
};

// (an item with no icon gets an empty place of the same width when another one has an icon, so the labels line up: the tree has the class `icons`)
function treeIcon(name) {
  const d = TREE_ICONS[name];
  const el = d ? s("svg", { class: "ti", viewBox: "0 0 16 16", "aria-hidden": "true" },
    s("path", { d, fill: "none", stroke: "currentColor", "stroke-width": "1.4", "stroke-linecap": "round", "stroke-linejoin": "round" })) : h("span", { class: "ti none", "aria-hidden": "true" });
  el.dataset.i = d ? name : "";
  return el;
}

// tree: the items in sight as a flat list of rows (role treeitem, aria-level; there are no nested groups), one tab stop with the keys of the WAI-ARIA tree pattern: Up, Down,
// Home and End move the cursor (the focus); Enter and Space act on the item, with its on_click, else on_toggle for a parent; Right opens a shut parent, else goes to its first
// child; Left shuts an open parent, else goes to the parent. A click on the arrow toggles, a click on the rest of the row acts as Enter does. What is open belongs to the app: the
// frame has no item under a shut parent, so an act only asks (`onAct(index, "click" | "toggle")`; the server checks it against the frame it sent). Rows are kept by id: a frame
// moves, adds and removes rows without rebuilding the others, so the focus, the scroll and the cursor stay with their item.
function tree(b, onAct, label) {
  const box = h("div", { class: "tree", role: "tree", "aria-label": label || "Items" }), byId = new Map();
  const rows = () => [...box.children];
  const { hold, move } = roving(box, rows);
  const depth = (row) => (row && row._it.depth) || 0;
  const primary = (it) => (b.on_click ? "click" : b.on_toggle && it.expanded !== undefined ? "toggle" : null);
  const act = (row, what) => { if (what && b["on_" + what] && (what === "click" || row._it.expanded !== undefined)) onAct(row._k, what); };
  const make = () => {
    const row = h("div", { class: "tn", role: "treeitem", tabindex: "-1" }, h("span", { class: "tw", "aria-hidden": "true" },
      s("svg", { viewBox: "0 0 16 16" }, s("path", { d: "M6 4l4 4-4 4", fill: "none", stroke: "currentColor", "stroke-width": "1.6", "stroke-linecap": "round", "stroke-linejoin": "round" }))),
    treeIcon(""), h("span", { class: "tl" }));
    return row;
  };
  const fill = (row, it, k) => {
    row._it = it;
    row._k = k;
    const d = Math.max(0, Math.min(it.depth || 0, 16)), parent = it.expanded !== undefined;
    row.style.setProperty("--d", d);
    row.setAttribute("aria-level", d + 1);
    if (parent) row.setAttribute("aria-expanded", it.expanded ? "true" : "false"); else row.removeAttribute("aria-expanded");
    if (b.on_click) row.setAttribute("aria-selected", b.selected === k ? "true" : "false"); else row.removeAttribute("aria-selected");
    row.classList.toggle("sel", b.selected === k);
    row.classList.toggle("par", parent);
    const slot = row.children[1], name = TREE_ICONS[it.icon] ? it.icon : "";
    if (slot.dataset.i !== name) slot.replaceWith(treeIcon(name));
    const text = row.lastChild;
    if (text.textContent !== it.label) { text.textContent = it.label; row.title = it.label; }
    row.classList.toggle("click", !!primary(it));
  };
  box.addEventListener("click", (e) => {
    const row = e.target.closest(".tn");
    if (!row || !box.contains(row)) return;
    act(row, row._it.expanded !== undefined && b.on_toggle && e.target.closest(".tw") ? "toggle" : primary(row._it));
  });
  box.addEventListener("keydown", (e) => {
    const all = rows(), at = all.indexOf(e.target), row = all[at];
    if (!row || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    const it = row._it;
    if (e.key === "Enter" || e.key === " ") act(row, primary(it));
    else if (e.key === "ArrowRight") {
      if (it.expanded === false) act(row, "toggle"); else if (it.expanded && depth(all[at + 1]) > depth(row)) move(all[at + 1]);
    } else if (e.key === "ArrowLeft") {
      const up = it.expanded ? null : all.slice(0, at).reverse().find((r) => depth(r) < depth(row));
      if (it.expanded) act(row, "toggle"); else if (up) move(up);
    } else return;
    e.preventDefault();
  });
  box._patch = (nb) => {
    b = nb;
    box.classList.toggle("fill", b.height === "fill");
    const settle = hold(), keys = new Map(nb.items.map((it, k) => [`${typeof it.id}:${it.id}`, k]));
    box.classList.toggle("icons", nb.items.some((it) => TREE_ICONS[it.icon]));
    for (const [key, row] of byId) if (!keys.has(key)) { row.remove(); byId.delete(key); }      // (first: a row that stays is moved only when it is out of place, and a move drops its focus)
    let prev = null;
    nb.items.forEach((it, k) => {
      const key = `${typeof it.id}:${it.id}`;
      let row = byId.get(key);
      if (!row) byId.set(key, row = make());
      fill(row, it, k);
      if (row.previousSibling !== prev || row.parentNode !== box) box.insertBefore(row, prev ? prev.nextSibling : box.firstChild);
      prev = row;
    });
    settle();
  };
  box._patch(b);
  return box;
}

// A form keeps what the user typed: a frame only changes a field whose value the server changed, and never the one being typed in.
function form(b, onSubmit) {
  const n = ++uid, f = h("form", { class: "ui" }), actions = h("div", { class: "actions" }), submit = h("button", { type: "submit", class: "primary" });
  let inputs = [], shape = null;
  actions.append(submit);
  const kind = (fld) => fld.type || "text";
  const build = (nb) => {
    inputs = [];
    f.replaceChildren();
    for (const fld of nb.fields) {
      const id = `f${n}-${fld.name}`, type = kind(fld);
      let el;
      if (type === "select") {
        el = h("select", { id }, fld.options.map((o) => h("option", { value: o, text: o })));
      } else if (type === "checkbox") {
        el = h("input", { id, type: "checkbox" });
      } else {
        el = h("input", { id, type: type === "number" ? "number" : "text", step: type === "number" ? "any" : null });
      }
      el._srv = undefined;
      inputs.push([fld, el]);
      f.append(h("label", { for: id, text: fld.label || fld.name }), el);
    }
    f.append(actions);
  };
  f._patch = (nb) => {
    const key = JSON.stringify(nb.fields.map((x) => [x.name, x.label, kind(x), x.options]));
    if (key !== shape) { shape = key; build(nb); }
    submit.textContent = nb.submit_label || "Submit";
    nb.fields.forEach((fld, k) => {
      const el = inputs[k][1], v = fld.value;
      inputs[k][0] = fld;
      if (JSON.stringify(v) === JSON.stringify(el._srv) || document.activeElement === el) return;
      el._srv = v;
      if (kind(fld) === "checkbox") el.checked = !!v; else el.value = v ?? "";
    });
  };
  // The form was sent and the app took it: a text or number field whose block says no value is empty again (the field keeps the focus).
  f._clear = (nb) => nb.fields.forEach((fld, k) => {
    if (fld.value != null || !["text", "number"].includes(kind(fld))) return;
    inputs[k][1].value = "";
    inputs[k][1]._srv = undefined;
  });
  f.addEventListener("submit", (e) => {
    e.preventDefault();
    const values = {};
    for (const [fld, el] of inputs) {
      const type = kind(fld);
      values[fld.name] = type === "checkbox" ? el.checked : type === "number" ? (el.value === "" ? "" : Number(el.value)) : el.value;
    }
    onSubmit(values);
  });
  f._patch(b);
  return f;
}

// An html block is an iframe with sandbox="allow-scripts" only (opaque origin) whose document the server serves from
// /frame/<id> under its own CSP: no network, no cookies, no access to this page. It can only postMessage a named call up.
function app(b, i, ctx) {
  const iframe = h("iframe", { class: "app", sandbox: "allow-scripts", title: `${ctx.title}: app`, referrerpolicy: "no-referrer" });
  frames.add({ iframe, ctx, block: i, callbacks: b.callbacks || {}, title: ctx.title });
  host.api("/api/frame", { html: b.html }).then((r) => iframe.setAttribute("src", "/frame/" + r.id), (e) => host.note(e.message, true));
  return iframe;
}

window.addEventListener("message", (e) => {
  for (const fc of faces) {
    if (!fc.iframe.isConnected) { faces.delete(fc); continue; }
    if (e.source === fc.iframe.contentWindow) { fromFace(fc, e.data); return; }
  }
  for (const f of frames) {
    if (!f.iframe.isConnected) { frames.delete(f); continue; }
    if (e.source !== f.iframe.contentWindow) continue;           // only the frame's own window, never another origin
    const d = e.data;
    if (!d || d.tmk !== "call" || typeof d.name !== "string" || !Object.hasOwn(f.callbacks, d.name)) return;
    // Only a click inside the frame may act: its own script at load, or a replay after a reload, has no gesture and no focus.
    if (!(navigator.userActivation && navigator.userActivation.isActive && document.activeElement === f.iframe)) {
      if (!f.warned) { f.warned = true; host.note(`"${f.title}" tried to act without a click and was ignored.`, true); }
      return;
    }
    const values = d.values && typeof d.values === "object" && !Array.isArray(d.values) ? d.values : {};
    f.ctx.fire(f.block, d.name, values);
    return;
  }
});

// ---- a face: the web page of an app (tmk/face.py) ---------------------------------------------------------------------
// A frame that holds `face` is drawn as an iframe of the window, sandboxed like an html block, whose document the server makes for the window (`/api/desk_face`, served from
// /frame/<id>). The state goes into it as messages ({tmk:"state"}), and out of it come only these: `call` (the name of a handler of the app and its values, after a click or
// a key in that frame, as an html block's callbacks), `set` (declared state, the server checks the names), `key` (a key the app maps), `up` (a shortcut of the desktop) and
// `seen` (how the bridge measured the page, for a brain to read: data only, built again here from the fields it knows, `faceReport`), `pressed` (the bridge has done a brain's press: it only ends the wait of the `use`) and, from the Dock's face only, `dock`, `bar` and `act` (below). A `call` or `set` tagged with the token of a press (`pressOf`) is a brain's, on the server's word and not for a gesture. The
// server decides what each means: it checks the handler's name and the values against the app's definition.
// None of them is ever a line: a window's input bar (a definition's `line`) is the page's own, outside this frame (bridge.ts `paintLine`), and sends /api/desk_line only for text a person
// typed in it. Do not add a message that reaches that route (AGENTS.md rule 16, "A window's line"; tests/test_desk_line.py).
const lookOf = () => document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");

function faceState(fc) {
  const f = fc.f;      // a state that waits for the answer of a `set` (its frame is not here yet) or for the frame's document is not told: the face holds what it set until the frame that has it
  if (!fc.ready || !f || fc.iframe.contentWindow == null || f.rev < fc.waitRev) return;
  fc.iframe.contentWindow.postMessage({ tmk: "state", state: { ...f.face.data, ...f.face.state, ...fc.w.page }, keys: f.keys || [], ack: fc.acked, look: lookOf(), rev: f.rev }, "*");
}

// A failed load leaves the stamp as it was, and is tried again with the next frame and by a timer (a static app has no next frame): after 1 s, 2 s, 4 s ... 30 s, six times.
const LOAD_TRIES = 6;

async function faceLoad(fc) {
  if (fc.loading) return;
  fc.loading = true;
  clearTimeout(fc.retry);
  try {
    while (fc.f && fc.f.face.stamp !== fc.loaded) {
      fc.docId = "";      // (the document in the frame is no longer the one that this window shows: nothing it says of its page or of itself is taken until the new one has loaded)
      fc.seen = fc.tellKey = fc.tellNext = fc.press = null;
      fc.after = "";      // (a press that was out is of the old document: nothing it says is taken)
      const r = await host.api("/api/desk_face", { win: fc.w.id });
      fc.loaded = r.stamp;
      fc.epoch = -1;      // what a call or a set carries is the epoch of the document that says `ready` (`fromFace`): the old document is still there, and the same window, until the new one loads
      fc.next = r.epoch;      // (the server refuses an epoch of an app that was reset or replaced since)
      fc.ready = false;
      fc.doc++;      // a new document counts its sets from 0 and knows nothing of what the old one asked: nothing of that is waited for
      fc.acked = fc.waitRev = fc.armed = 0;
      fc.tries = 0;
      fc.docId = r.id;      // `ready` and `seen` count only from the document of this id (the frame's window is the same across the load, and the old document runs until the new one replaces it)
      fc.iframe.setAttribute("src", "/frame/" + r.id);
    }
  } catch (err) {
    host.note(err.message, true);
    if (faces.has(fc) && (fc.tries = (fc.tries || 0) + 1) <= LOAD_TRIES) fc.retry = setTimeout(() => { if (faces.has(fc)) void faceLoad(fc); }, Math.min(30000, 1000 * 2 ** (fc.tries - 1)));
  } finally { fc.loading = false; }
}

function faceFrame(w, f) {
  let fc = w.face;
  if (!fc) {
    const iframe = h("iframe", { class: "face", sandbox: "allow-scripts", title: `${w.title || "app"}: face`, referrerpolicy: "no-referrer" });
    fc = w.face = { w, iframe, f: null, loaded: "", loading: false, ready: false, acked: 0, waitRev: 0, doc: 0, docId: "", epoch: -1, next: -1, armed: 0, tries: 0, retry: 0 };
    w.body.classList.add("face");
    w.grid.hidden = true;
    w.body.append(iframe);
    faces.add(fc);
    fc.sees = new ResizeObserver(() => faceTell(fc));      // a window shown again or sized: the measure of it that waits is told now
    fc.sees.observe(iframe);
  }
  fc.iframe.style.colorScheme = lookOf();
  fc.f = f;
  if (f.face.stamp !== fc.loaded) void faceLoad(fc); else faceState(fc);
  return true;
}

/** The page changed what it adds to a window's state (`w.page`: the desktop's windows, for the Dock's face): the face is told again. */
function faceSay(w) {
  if (w.face) faceState(w.face);
}

function faceGone(w) {
  const fc = w.face;
  if (!fc) return;
  faces.delete(fc);
  clearTimeout(fc.retry);
  fc.sees.disconnect();
  fc.iframe.remove();
  w.face = null;
  w.body.classList.remove("face");
  w.grid.hidden = false;
}

// What a brain reads of a face (tmk/uifiles.py: layout, screen, `fits`): the bridge measures the page and says `seen`. It is data at the app's own trust, like its frames. A face is
// a script that can post anything, so the report is built here again from the fields it should have (whole numbers, strings, a list of controls, each with its problems, all
// within limits that the server checks again, tmk/webui.py `_seen`); one that is not as it should be is dropped whole, with no note and no error.
const SEEN_KIND = /^(button|link|field|select|heading|text|tmk-[a-z0-9-]{1,30})$/, SEEN_CODES = ["cut", "clipped", "covered", "text"];
/** This page's name among the desk pages that are open (two tabs): it goes in every report and in what a brain's press has this page say, so that a press is carried out by the one page it was found in (tmk/desktop.py `_Using.press`). */
const PAGE = "p" + [...crypto.getRandomValues(new Uint8Array(12))].map((b) => b.toString(16).padStart(2, "0")).join("");
const whole = (n, lo, hi) => Number.isInteger(n) && n >= lo && n <= hi;
const same = (o, keys) => !!o && typeof o === "object" && !Array.isArray(o) && Object.keys(o).length === keys.length && keys.every((k) => Object.hasOwn(o, k));
const chars = (x, max) => typeof x === "string" && (x.length <= max || [...x].length <= max);      // (as many characters as the server counts: a code point is one)
const lines = (l, n, max) => Array.isArray(l) && l.length <= n && l.every((x) => chars(x, max));

const SEEN_COLOR = /^(#[0-9a-f]{6}([0-9a-f]{2})?|transparent)$/;
const faceLook = (l) => same(l, ["r", "ctl", "ff", "fs", "ac", "bg", "fg", "gap"]) && ["r", "fs", "gap"].every((k) => whole(l[k], 0, 1e4)) && (l.ctl === null || whole(l.ctl, 0, 1e4)) && chars(l.ff, 60)
  && ["ac", "bg", "fg"].every((k) => typeof l[k] === "string" && SEEN_COLOR.test(l[k]));

function faceReport(d) {
  const ok = same(d, ["tmk", "doc", "rev", "w", "h", "sw", "sh", "text", "controls", "errors", "look"]) && faceLook(d.look) && whole(d.rev, 0, 1e9) && whole(d.w, 1, 1e5) && whole(d.h, 1, 1e5) && whole(d.sw, 0, 1e6) && whole(d.sh, 0, 1e6)
    && chars(d.text, 6000) && Array.isArray(d.controls) && d.controls.length <= 200 && lines(d.errors, 5, 200)
    && d.controls.every((c) => same(c, ["k", "l", "x", "y", "w", "h", "p"]) && SEEN_KIND.test(c.k) && chars(c.l, 80) && whole(c.x, -1e6, 1e6) && whole(c.y, -1e6, 1e6)
      && whole(c.w, 0, 1e6) && whole(c.h, 0, 1e6) && Array.isArray(c.p) && c.p.length <= 4 && c.p.every((q) => Array.isArray(q) && q.length === 2 && SEEN_CODES.includes(q[0]) && chars(q[1], 60)));
  if (!ok) return null;
  const { rev, w, h, sw, sh, text, controls, errors, look } = d, { r, ctl, ff, fs, ac, bg, fg, gap } = look;
  return { rev, w, h, sw, sh, text, errors, look: { r, ctl, ff, fs, ac, bg, fg, gap }, controls: controls.map(({ k, l, x, y, w, h, p }) => ({ k, l, x, y, w, h, p: p.map(([a, b]) => [a, b]) })) };
}

/** Tells the server the newest measure of a face, as the window is now: the window is in sight (as `desk_drew` is), the measure is of the frame the page holds and of the size the
 * frame has now (the page's own `told` says the room in characters: the use that resizes a window waits for the report of that room). One in flight, the newest waiting. */
function faceTell(fc) {
  const d = fc.seen, w = fc.w, f = fc.f, i = fc.iframe;
  if (!d || !f || d.rev !== f.rev || document.hidden || !(w.shown ? w.shown() : true) || !w.told || w.sizeFrame || Math.abs(d.w - i.clientWidth) > 1 || Math.abs(d.h - i.clientHeight) > 1) return;
  const body = { win: w.id, rev: d.rev, page: PAGE, after: fc.after || "", cols: w.told[0], rows: w.told[1], ...d }, key = JSON.stringify(body);
  if (key === fc.tellKey) return;
  fc.tellKey = key;
  fc.tellNext = body;
  if (fc.telling) return;
  fc.telling = true;
  void (async () => {
    for (let b; (b = fc.tellNext); ) { fc.tellNext = null; try { await host.api("/api/desk_seen", b); } catch { /* a report that is refused is nobody's error */ } }
    fc.telling = false;
  })();
}
document.addEventListener("visibilitychange", () => { for (const fc of faces) faceTell(fc); });

// What a face may do needs a person: a click or a key in its own frame. The page cannot see inside the frame, so it asks for two things together. The bridge says
// {tmk:"gesture"} at a real (trusted) pointer, key, change or input event in the frame; the browser says the page has a user activation (a script's own message has none)
// and that the frame has the focus (the desktop gives the focus to the window, not to the frame, when a person clicks the title bar or the dock: `follow`).
// A gesture is spent by what it lets through (one call, one key, one shortcut), and a press that the page itself sees (outside any frame) takes back all that wait.
// What stays open: a face that forges the gesture message can act as often as it likes while the page has the browser's transient user activation (a few seconds after any
// press) and the frame has the focus, that is, after a person has pressed something in that frame and has not left it for another focus.
const GESTURE_MS = 2000;
const inFrame = (fc) => document.activeElement === fc.iframe;
const hasFocus = (fc) => !!(navigator.userActivation && navigator.userActivation.isActive) && inFrame(fc);
for (const type of ["pointerdown", "keydown"]) document.addEventListener(type, () => { for (const fc of faces) fc.armed = 0; }, true);

/** A press in a face's frame (the bridge says `down` at a real pointerdown: the page never sees the pointer there) raises its window and leaves the keys in the frame, as a press on any
 * window does. Like a gesture it counts only with a user activation and the frame holding the focus; the focus moves to the frame a moment after the press, so it is looked for
 * again at 60 ms and 250 ms. A face that forges the message gets no more than this raise of its own window, and only a few seconds after some real press of the page. */
function raise(fc) {
  if (!host.front) return;
  const go = (left) => { if (!faces.has(fc)) return; if (hasFocus(fc)) host.front(fc.w.id); else if (left.length) setTimeout(() => go(left.slice(1)), left[0]); };
  go([60, 190]);
}

function spend(fc) {
  const ok = fc.armed && performance.now() - fc.armed < GESTURE_MS && hasFocus(fc);
  fc.armed = 0;
  if (!ok && !fc.warned) { fc.warned = true; host.note(`"${fc.w.title || "app"}" tried to act without a click and was ignored.`, true); }
  return !!ok;
}

/** The token of the press this page sent to the face's document that `d` (a message of the bridge) is tagged with, or "" when it is not tagged with that one. */
function pressOf(fc, d) {
  const p = fc.press;
  return p && typeof d.press === "string" && d.press === p.token && d.doc === p.doc && p.doc === fc.docId ? p.token : "";
}

/** A brain's press (a `press` message of the server: `{win, page, token, id, k, l, value?}`, id the number of the control in the face's last `seen`) goes down to the face's own document, which
 * the bridge there carries out (tmk/web/face/bridge.js `pressNow`). It holds the token for that document only; what the face sends back tagged with it goes up on the server's word
 * (`fromFace`), and the server takes it only while the `use` that made it waits (tmk/desktop.py `_Using.press`). A page with no such face loaded says so. */
function facePress(w, m) {
  const fc = w.face, said = (why) => void host.api("/api/desk_pressed", { win: w.id, page: PAGE, token: m.token, ok: false, why }).catch(() => {});
  if (m.page !== PAGE) return;      // (every desk page gets the message; only the one it names acts, and the others say nothing: a page that answered "not loaded" would end the wait of a press that the right page carries out)
  if (typeof m.token !== "string" || !Number.isInteger(m.id) || typeof m.k !== "string" || typeof m.l !== "string") return;
  if (!fc || !fc.ready || fc.epoch < 0 || !fc.docId || fc.iframe.contentWindow == null) return said("the face is not loaded in a page");
  fc.press = { token: m.token, doc: fc.docId };
  fc.iframe.contentWindow.postMessage({ tmk: "press", doc: fc.docId, token: m.token, id: m.id, k: m.k, l: m.l, ...(typeof m.value === "string" ? { value: m.value } : {}) }, "*");
}

function fromFace(fc, d) {
  const w = fc.w;
  if (!d || typeof d !== "object") return;
  if ((d.tmk === "ready" || d.tmk === "seen") && (!fc.docId || d.doc !== fc.docId)) return;      // (an earlier document's: it is still there until the new one has loaded)
  if (d.tmk === "ready") { fc.epoch = fc.next; fc.ready = true; faceState(fc); return; }
  if (d.tmk === "gesture") { if (hasFocus(fc)) fc.armed = performance.now(); if (d.down === 1) raise(fc); return; }
  if (d.tmk === "seen") { const r = faceReport(d); if (r) { fc.seen = r; faceTell(fc); } return; }
  // The Dock's face (the page says which window it is, `dock` of the host): where its shelf and tiles are, and what a click on a tile asks of the windows. The page checks every number; a click needs a person's gesture as a call does.
  if (d.tmk === "dock" || d.tmk === "bar") { if (host.dock) host.dock(w, d); return; }
  if (d.tmk === "act") { if (host.act && spend(fc)) host.act(w, d); return; }
  if (d.tmk === "set") {      // declared state, with no click (the page does not tell them apart: a face that sets state can do no more than the app lets it)
    if (!d.values || typeof d.values !== "object" || Array.isArray(d.values) || !Number.isInteger(d.n)) return;
    if (fc.epoch < 0) { fc.acked = Math.max(fc.acked, d.n); return; }      // (no document has said `ready` yet: this is the old one's, and it is answered as a refused set)
    const doc = fc.doc, epoch = fc.epoch, press = pressOf(fc, d);      // (a set that is tagged with a press of ours is a brain's: the server stores it at that `use`'s trust. One tagged with another token is no more than an ordinary set)
    inOrder(`win:${w.id}`, () => host.api("/api/desk_set", { win: w.id, values: d.values, epoch, ...(press ? { press, page: PAGE } : {}) }))
      .then((r) => { if (doc === fc.doc) fc.waitRev = Math.max(fc.waitRev, r.rev || 0); }, (err) => host.note(err.message, true))
      .finally(() => { if (doc !== fc.doc) return; fc.acked = Math.max(fc.acked, d.n); faceState(fc); });      // (a refused set is answered too: the face goes back to what the app holds)
  } else if (d.tmk === "call") {
    if (typeof d.name !== "string" || !d.name || fc.epoch < 0) return;
    const press = pressOf(fc, d);      // a call tagged with the token of a press that this page sent down (and that this document is the one of) is a brain's: the server runs it at that `use`'s trust and takes it only for the press it has open. It needs no gesture, and no other call is let through for want of one. A tag that is not that (a made-up one, an old document's) is refused
    if (d.press !== undefined ? !press : !spend(fc)) return;
    const values = d.values && typeof d.values === "object" && !Array.isArray(d.values) ? d.values : {}, epoch = fc.epoch;
    inOrder(`win:${w.id}`, () => host.api("/api/desk_call", { win: w.id, name: d.name, values, epoch, ...(press ? { press, page: PAGE } : {}) })).catch((err) => host.note(err.message, true));
  } else if (d.tmk === "pressed") {      // the bridge has done the press (or says why not): the server's `use` waits for this, after the calls and sets that came with it
    const p = fc.press;
    if (!p || d.token !== p.token || d.doc !== p.doc || d.doc !== fc.docId) return;
    fc.press = fc.tellKey = fc.seen = null;      // (what the bridge measured before is not the measure after the press: the reports that go up from here say which press they follow, `after`, and the one the server waits for is the first of them)
    fc.after = p.token;
    const why = typeof d.why === "string" ? d.why.slice(0, 100) : "";
    inOrder(`win:${w.id}`, () => host.api("/api/desk_pressed", { win: w.id, page: PAGE, token: p.token, ok: d.ok === true, why })).catch((err) => host.note(err.message, true));
  } else if (d.tmk === "key") {
    if (typeof d.key === "string" && fc.f && (fc.f.keys || []).includes(d.key) && spend(fc)) void sendEvent(w, { key: d.key });
  } else if (d.tmk === "up" && typeof d.key === "string") {
    // A shortcut of the desktop typed in the frame, seen by the page as if it had been typed outside: only a chord (alt, meta, ctrl or an F key), and the focus is the
    // frame's own (`hasFocus`), so the keys of the app of another window cannot be reached.
    // The Windows key alone is the exception: Chromium gives a modifier's press no user activation and its release never (crbug 709765), so a lone press typed after the click's few seconds
    // would be refused and blamed on the app. Its press and the release that follows a forwarded press need only the frame's focus, and are never noted. A face that forges them can open
    // no more than what `keys.meta` names, which a forged F key opens as well, and only while it holds the frame's focus.
    if (d.key === "Meta") {
      const up = d.release === true, was = fc.metaDown;
      fc.metaDown = !up;
      if (!inFrame(fc) || (up && !was)) return;
      document.dispatchEvent(new KeyboardEvent(up ? "keyup" : "keydown", { key: "Meta", metaKey: !up, ctrlKey: !up && d.ctrl === true, altKey: !up && d.alt === true, shiftKey: !up && d.shift === true, code: typeof d.code === "string" ? d.code.slice(0, 16) : "", bubbles: true, cancelable: true }));
      return;
    }
    fc.metaDown = false;
    if (!(d.alt === true || d.meta === true || d.ctrl === true || /^F\d{1,2}$/.test(d.key)) || d.key.length > 12 || !spend(fc)) return;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: d.key, ctrlKey: d.ctrl === true, altKey: d.alt === true, metaKey: d.meta === true, shiftKey: d.shift === true, code: typeof d.code === "string" ? d.code.slice(0, 16) : "", bubbles: true, cancelable: true }));
  }
}

new MutationObserver(() => { for (const fc of faces) { fc.iframe.style.colorScheme = lookOf(); faceState(fc); } })
  .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

// Requests that are one person's actions in a row (keys, clicks) go one after the other: each is sent when the one before has been answered.
const lanes = new Map();
function inOrder(lane, fn) {
  const next = (lanes.get(lane) || Promise.resolve()).then(fn);
  lanes.set(lane, next.catch(() => {}));
  return next;
}

// A window's event ({block, item, values, extra} or {key}) to the server, after the ones before it. The rev is the frame the person saw when they acted. A form that was sent is
// noted in `w.sent`, so that the frame that answers it clears what it did not give a value.
async function sendEvent(w, body) {
  const rev = w.rev, v = w.views.get(body.block);
  if (v && v.type === "form") w.sent = { block: body.block, rev };
  try { await inOrder(`win:${w.id}`, () => host.api("/api/desk_event", { win: w.id, rev, ...body })); } catch (e) { host.note(e.message, true); }
}

// A frame drawn into a window in place, by block id: a block of the same type is patched (or kept), so the focus, the text and caret of a field, an open select and every
// scroll place stay. `w`: {id, el (the window, takes the focus a gone block had), err (the error line), grid (the blocks' element), views (a Map, kept), sent, faulted,
// sees (an optional ResizeObserver for blocks that size themselves later)}; `ctx` is the page's (see above). False when a block could not be drawn (said to the server once).
function paintFrame(w, f, ctx) {
  const err = f.error || "";
  if (w.err.textContent !== err) w.err.textContent = err;
  w.err.hidden = !err;
  if (f.face) return faceFrame(w, f);      // an app with a face: the desktop draws the page and not the blocks (they are for the terminal)
  if (w.face) faceGone(w);
  // `kids`: the nodes each parent holds, in order. A frame is flat: a pane marker (a column) comes with the blocks after it up to the next marker, which go in its own
  // element, so a block never changes parent (that would drop its focus, caret and scroll) whatever the spans do; the blocks before the first marker stay in the grid.
  const seen = new Set(), kids = new Map([[w.grid, []]]), had = w.el.contains(document.activeElement);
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
        if (w.sees && !["table", "tree", "pane"].includes(b.type)) w.sees.observe(made);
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
    if (w.faulted !== f.rev) host.api("/api/desk_fault", { win: w.id, rev: f.rev, why: String(e && e.message || e) }).catch(() => {});   // once for a frame
    w.faulted = f.rev;
    return false;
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
  if (had && (!document.activeElement || document.activeElement === document.body) && w.el.getClientRects().length > 0) w.el.focus({ preventScroll: true });   // the row or button that had it is gone: the window keeps it
  return true;
}

// A table or tree with "height": "fill" (class `fill`) is given the height that its column has left, and scrolls by itself in it. Each such list is first set to its
// least, the header and two rows (`--fh`, read by style.css); then every row of the window's grid that holds one (a list, or a column with one) takes an equal part of what the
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

// ---- charts (small, own SVG) ----------------------------------------------------------------------------------------
const numFmt = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });
const compactFmt = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 2 });
const fullFmt = new Intl.NumberFormat(undefined, { maximumFractionDigits: 6 });
const tick = (v) => (Math.abs(v) >= 10000 ? compactFmt : numFmt).format(v);

function niceStep(x) {
  const e = Math.floor(Math.log10(x)), f = x / 10 ** e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * 10 ** e;
}

function ticksFor(lo, hi, count = 5) {
  if (lo === hi) { lo -= 1; hi += 1; }
  const step = niceStep((hi - lo) / count), dec = Math.max(0, -Math.floor(Math.log10(step)) + 1);
  const out = [];
  // a range of a few ulps (1e17 and 1e17+16) has a step that no longer moves v: stop there, and never past 50 ticks
  for (let v = Math.floor(lo / step) * step; v < hi + step * 0.999 && out.length < 50; v += step) {
    out.push(Number(v.toFixed(dec)));
    if (v + step === v) break;
  }
  return out.filter((v, k) => k === 0 || out[k - 1] < hi);
}

// opt (set by this page, never by a payload): fit = draw at the width the chart has (a window's chart, which is small and resizes) instead of scaling a 640 wide picture.
// A payload's own `height` (s m l) and `max` (the axis reaches at least it) are read here. `_patch(b)` redraws only when the data changed.
const CHART_H = { s: 130, m: 220, l: 380 };
const DOTS = 20;                                   // a line chart marks each point only up to this many points

function chart(b, opt = {}) {
  const wrap = h("div", { class: "chart" });
  let W = 640, sig = "", cur = -1, over = false;   // over: the pointer is on the chart, so a redraw keeps its tooltip
  const tip = h("div", { class: "tip", role: "status", hidden: true });   // one for the life of the chart: a redraw that says the same is no new announcement
  const draw = () => {
    const open = wrap.querySelector("details")?.open, at0 = document.activeElement, focused = wrap.contains(at0), onTable = focused && at0.tagName === "SUMMARY";
    const n = b.labels.length, ser = b.series;
    if (!n) { wrap.replaceChildren(h("p", { class: "textblock", text: "No data." })); return; }
    const H = CHART_H[b.height] || 300, bar = b.kind === "bar";
    const fz = parseFloat(getComputedStyle(document.documentElement).fontSize) / 14 || 1;   // the svg text follows the page size: so do its margins
    const all = ser.flatMap((x) => x.values);
    let lo = Math.min(...all), hi2 = Math.max(...all);
    if (bar) { lo = Math.min(lo, 0); hi2 = Math.max(hi2, 0); }
    if (b.max != null) { hi2 = Math.max(hi2, b.max); if (lo >= 0) lo = 0; }
    const small = b.height === "s";                  // a small chart is a glance: fewer grid lines, no table under it
    const ticks = ticksFor(lo, hi2, small ? 3 : 5), y0 = ticks[0], y1 = ticks[ticks.length - 1];
    const left = Math.max(...ticks.map((t) => tick(t).length)) * 6.6 * fz + 14, top = 10, bottom = 30 * fz, right = 12;
    const px0 = left, px1 = W - right, bw = (px1 - px0) / n;
    const cx = (k) => px0 + bw * (k + 0.5);
    const py = (v) => top + (1 - (v - y0) / (y1 - y0 || 1)) * (H - top - bottom);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", tabindex: "0", "aria-roledescription": "chart",
      "aria-label": `${b.kind} chart, ${ser.length} series, ${n} points. Use the arrow keys to read values.` });
    for (const t of ticks) {
      svg.append(s("line", { class: "grid", x1: px0, x2: px1, y1: py(t), y2: py(t) }), s("text", { x: px0 - 6, y: py(t) + 4, "text-anchor": "end" }, tick(t)));
    }
    const base = py(Math.min(Math.max(0, y0), y1));
    svg.append(s("line", { class: "axis", x1: px0, x2: px1, y1: base, y2: base }));
    const hl = s("rect", { class: "hl", x: 0, y: top, width: bw, height: H - top - bottom, visibility: "hidden" });
    svg.append(hl);
    if (small) svg.classList.add("calm");
    const per = Math.max(1, Math.floor((px1 - px0) / (64 * fz))), every = Math.ceil(n / per);
    b.labels.forEach((l, k) => {
      if (k % every === 0) svg.append(s("text", { x: cx(k), y: H - bottom + 16 * fz, "text-anchor": "middle" }, l.length > 12 ? l.slice(0, 11) + "…" : l));
    });
    ser.forEach((x, si) => {
      const cls = "s" + (si % 8);
      if (bar) {
        const w = bw * 0.8 / ser.length;
        x.values.forEach((v, k) => {
          const a = py(Math.max(v, 0)), c = py(Math.min(v, 0));
          svg.append(s("rect", { class: cls, x: px0 + bw * k + bw * 0.1 + si * w, y: a, width: Math.max(1, w - 1), height: Math.max(v ? 1 : 0, c - a) }));
        });
      } else {
        const pts = x.values.map((v, k) => `${k ? "L" : "M"}${cx(k).toFixed(1)} ${py(v).toFixed(1)}`).join("");
        if (ser.length === 1 && opt.fit) svg.append(s("path", { class: "area " + cls, d: `${pts}L${cx(n - 1).toFixed(1)} ${base.toFixed(1)}L${cx(0).toFixed(1)} ${base.toFixed(1)}Z` }));
        svg.append(s("path", { class: "line " + cls, d: pts }));
        if (n <= DOTS) x.values.forEach((v, k) => svg.append(s("circle", { class: cls, cx: cx(k), cy: py(v), r: 3 })));
      }
    });
    const at = (k) => {
      cur = k;
      if (k < 0) { hl.setAttribute("visibility", "hidden"); tip.hidden = true; return; }
      hl.setAttribute("x", px0 + bw * k);
      hl.setAttribute("visibility", "visible");
      const lines = [b.labels[k], ...ser.map((x) => `${x.name}: ${fullFmt.format(x.values[k])}`)], said = lines.join("\n");
      if (tip.dataset.said !== said) {
        tip.dataset.said = said;
        tip.replaceChildren(h("b", { text: b.labels[k] }), ...ser.map((x, si) => h("div", {}, h("i", { class: "s" + (si % 8) }), lines[si + 1])));
      }
      tip.hidden = false;
      const r = svg.getBoundingClientRect(), x = (cx(k) / W) * r.width, tw = tip.offsetWidth;
      tip.style.left = Math.max(0, x + 12 + tw > wrap.clientWidth ? x - 12 - tw : x + 12) + "px";
      tip.style.top = "8px";
    };
    svg.addEventListener("mousemove", (e) => {
      const r = svg.getBoundingClientRect(), x = ((e.clientX - r.left) / r.width) * W, k = Math.floor((x - px0) / bw);
      over = k >= 0 && k < n;
      at(over ? k : -1);
    });
    svg.addEventListener("mouseleave", () => { over = false; at(-1); });
    svg.addEventListener("focus", () => at(cur < 0 ? 0 : Math.min(cur, n - 1)));
    svg.addEventListener("blur", () => { if (svg.isConnected) at(-1); });
    svg.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (step) at(Math.min(n - 1, Math.max(0, cur + step)));
      else if (e.key === "Home") at(0);
      else if (e.key === "End") at(n - 1);
      else if (e.key === "Escape" && cur >= 0) at(-1);
      else return;
      e.preventDefault();
    });
    cur = Math.min(cur, n - 1);
    wrap.replaceChildren(svg, tip);
    if (ser.length > 1) {
      wrap.append(h("ul", { class: "legend", "aria-label": "Legend" }, ser.map((x, si) => h("li", {}, h("i", { class: "s" + (si % 8) }), x.name))));
    }
    const rows = b.labels.map((l, k) => [l, ...ser.map((x) => x.values[k])]);
    if (!small) wrap.append(h("details", { open: open || null }, h("summary", { text: "Data table" }), table({ columns: ["", ...ser.map((x) => x.name)], rows }, null)));
    if (onTable) wrap.querySelector("summary")?.focus({ preventScroll: true });
    else if (focused) svg.focus({ preventScroll: true });
    if (((focused && !onTable) || over) && cur >= 0) at(cur);
  };
  wrap._patch = (nb) => {
    const next = JSON.stringify(nb);
    if (next === sig) return;
    sig = next;
    b = nb;
    draw();
  };
  if (opt.fit) {
    W = 320;
    new ResizeObserver(() => {
      const w = Math.max(160, Math.round(wrap.clientWidth));
      if (wrap.isConnected && w !== W && Math.abs(w - W) > 2) { W = w; draw(); }
    }).observe(wrap);
  }
  sig = JSON.stringify(b);
  draw();
  return wrap;
}

// The key an app is sent for a keydown: one of its names (apps.py KEY), or "" for a chord the page keeps. Both pages use it.
const NAMED = { Enter: "enter", Backspace: "backspace", Delete: "delete", Tab: "tab", " ": "space", ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown" };

function keyName(e) {
  const k = e.key;
  if (e.ctrlKey && !e.altKey && !e.metaKey) return k.length === 1 && /[a-z]/i.test(k) ? `ctrl+${k.toLowerCase()}` : "";
  if (e.ctrlKey || e.altKey || e.metaKey) return "";
  return NAMED[k] || (k.length === 1 && k > " " && k <= "~" ? k : "");
}

/** A field that takes the keys itself. */
const typing = (n) => !!n && (/^(INPUT|TEXTAREA|SELECT)$/.test(n.tagName) || n.isContentEditable);

export { PAGE, app, block, buttons, chart, compactFmt, facePress, faceSay, fillLast, form, fullFmt, h, inOrder, keyName, numFmt, pane, paintFrame, s, sendEvent, span, table, tree, typing };
