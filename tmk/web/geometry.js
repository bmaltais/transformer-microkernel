"use strict";
// Window geometry, pure: no DOM, no state. Rectangles are {x, y, w, h} in pixels and `area` is {w, h} of the desktop, whose corner is (0, 0).
// desktop.js uses it in the page; tests/test_webui_desktop.py runs it in node.

const Geo = (() => {
  const MIN = { w: 240, h: 150 };
  const NARROW = 700;                                          // under this width of the page a window fills it
  const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));
  const round = (r) => ({ x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.w), h: Math.round(r.h) });

  // The rectangle moved and, if need be, shrunk so that it lies inside the area and is at least `min` big.
  function clampRect(r, area, min = MIN) {
    const w = clamp(r.w, Math.min(min.w, area.w), area.w), h = clamp(r.h, Math.min(min.h, area.h), area.h);
    return round({ x: clamp(r.x, 0, area.w - w), y: clamp(r.y, 0, area.h - h), w, h });
  }

  // The snap zone for a pointer at p while a window is dragged: an edge gives a half (the top edge maximizes), a corner a quarter.
  function snapZone(p, area, edge = 10, corner = 64) {
    const left = p.x <= edge, right = p.x >= area.w - edge, top = p.y <= edge, bottom = p.y >= area.h - edge;
    const nearTop = p.y <= corner, nearBottom = p.y >= area.h - corner, nearLeft = p.x <= corner, nearRight = p.x >= area.w - corner;
    if ((left && nearTop) || (top && nearLeft)) return "tl";
    if ((right && nearTop) || (top && nearRight)) return "tr";
    if ((left && nearBottom) || (bottom && nearLeft)) return "bl";
    if ((right && nearBottom) || (bottom && nearRight)) return "br";
    if (top) return "max";
    if (left) return "left";
    if (right) return "right";
    return "";
  }

  // The rectangle of a zone ("left" "right" "tl" "tr" "bl" "br" "max"), with `gap` between windows and to the edge (a maximized window has none).
  function zoneRect(zone, area, gap = 0) {
    const W = area.w, H = area.h, halfW = (W - 3 * gap) / 2, halfH = (H - 3 * gap) / 2;
    const left = gap, right = gap * 2 + halfW, top = gap, bottom = gap * 2 + halfH;
    const zones = {
      max: { x: 0, y: 0, w: W, h: H },
      left: { x: left, y: gap, w: halfW, h: H - 2 * gap }, right: { x: right, y: gap, w: halfW, h: H - 2 * gap },
      tl: { x: left, y: top, w: halfW, h: halfH }, tr: { x: right, y: top, w: halfW, h: halfH },
      bl: { x: left, y: bottom, w: halfW, h: halfH }, br: { x: right, y: bottom, w: halfW, h: halfH },
    };
    return zones[zone] ? round(zones[zone]) : null;
  }

  // The rectangle after dragging `edge` ("n" "s" "e" "w" or two of them) by (dx, dy): the opposite side stays where it is.
  function resizeRect(r, edge, dx, dy, area, min = MIN) {
    let x0 = r.x, y0 = r.y, x1 = r.x + r.w, y1 = r.y + r.h;
    const mw = Math.min(min.w, area.w), mh = Math.min(min.h, area.h);
    if (edge.includes("w")) x0 = clamp(x0 + dx, 0, x1 - mw);
    if (edge.includes("e")) x1 = clamp(x1 + dx, x0 + mw, area.w);
    if (edge.includes("n")) y0 = clamp(y0 + dy, 0, y1 - mh);
    if (edge.includes("s")) y1 = clamp(y1 + dy, y0 + mh, area.h);
    return round({ x: x0, y: y0, w: x1 - x0, h: y1 - y0 });
  }

  // n rectangles that tile the area in a grid, the last row stretched to fill it.
  function tileRects(n, area, gap = 0) {
    if (n < 1) return [];
    const c = Math.ceil(Math.sqrt(n)), rows = Math.ceil(n / c);
    const out = [];
    for (let k = 0; k < n; k++) {
      const row = Math.floor(k / c), inRow = row === rows - 1 ? n - row * c : c, col = k - row * c;
      const w = (area.w - (inRow + 1) * gap) / inRow, h = (area.h - (rows + 1) * gap) / rows;
      out.push(round({ x: gap + col * (w + gap), y: gap + row * (h + gap), w, h }));
    }
    return out;
  }

  // Where the n-th new window goes when nothing is free: stepped down and right so that titles stay visible, wrapped when it would leave the region
  // (the whole area when none is given).
  function cascade(n, size, area, gap = 8, step = 30, region = null) {
    const r = region || { x: 0, y: 0, w: area.w, h: area.h };
    const room = Math.max(1, Math.floor(Math.min(r.w - size.w, r.h - size.h) / step));
    const k = n % (room + 1);
    return clampRect({ x: r.x + gap + 40 + k * step, y: r.y + gap + k * step, w: size.w, h: size.h }, area);
  }

  const apart = (a, b, gap) => a.x + a.w + gap <= b.x || b.x + b.w + gap <= a.x || a.y + a.h + gap <= b.y || b.y + b.h + gap <= a.y;

  // The first place for a window of `size` inside `region` that touches none of the `taken` rectangles (a `gap` apart from each and from the
  // region's edge): top to bottom, left to right, at the region's corner and beside the edges of the others. null when there is none.
  function freeSpot(size, region, taken, gap = 8) {
    const xs = [region.x + gap], ys = [region.y + gap];
    for (const t of taken) { xs.push(t.x + t.w + gap); ys.push(t.y + t.h + gap); }
    const fits = (x, y) => x + size.w + gap <= region.x + region.w && y + size.h + gap <= region.y + region.h
      && taken.every((t) => apart({ x, y, w: size.w, h: size.h }, t, gap));
    for (const y of [...new Set(ys)].sort((a, b) => a - b)) {
      for (const x of [...new Set(xs)].sort((a, b) => a - b)) if (fits(x, y)) return { x, y, w: size.w, h: size.h };
    }
    return null;
  }

  // Where a new window goes: a free spot in the preferred region (the canvas half), else a free spot anywhere in the area, each first at its own size
  // and then a little smaller (never under the minimum), else a cascade in the region.
  function placeNew(n, size, area, taken, region = null, gap = 8) {
    const pref = region || { x: 0, y: 0, w: area.w, h: area.h }, all = { x: 0, y: 0, w: area.w, h: area.h };
    for (const k of [1, 0.85, 0.7]) {
      const s = { w: Math.max(Math.min(MIN.w, size.w), Math.round(size.w * k)), h: Math.max(Math.min(MIN.h, size.h), Math.round(size.h * k)) };
      const spot = freeSpot(s, pref, taken, gap) || freeSpot(s, all, taken, gap);
      if (spot) return spot;
    }
    return cascade(n, size, area, gap, 30, pref);
  }

  // A rectangle the same size as `r` that sits under the pointer p at the same relative place (a maximized window taken off the edge).
  function grabbed(r, p, from) {
    const rx = from.w ? (p.x - from.x) / from.w : 0.5;
    return { x: p.x - r.w * rx, y: p.y - 14, w: r.w, h: r.h };
  }

  return { MIN, NARROW, clampRect, snapZone, zoneRect, resizeRect, tileRects, cascade, freeSpot, placeNew, grabbed };
})();

if (typeof module !== "undefined" && module.exports) module.exports = Geo;
