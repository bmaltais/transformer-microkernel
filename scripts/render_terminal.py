#!/usr/bin/env python3
"""Render a captured SSH transcript (scripts/ssh_demo_capture.py) into terminal frames.

Output text and its order come verbatim from the capture; the command latency (Enter ->
next prompt) is the real measured one; only the typing cadence is re-timed for readability.
  uv run --no-project --with pillow python scripts/render_terminal.py demo.json OUTDIR [--scale 2] [--final-only]
"""
import argparse
import json
import os
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

COLS, ROWS = 86, 16
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
BG, FG, BAR = (13, 17, 23), (201, 209, 217), (22, 27, 34)
COL = {"banner": (121, 192, 255), "prompt": (63, 185, 80), "input": (240, 246, 252), "out": (201, 209, 217), "meta": (139, 148, 158)}
TYPE_S, FPS = 0.055, 20


class Term:
    def __init__(self):
        self.cells = [[(" ", "out")] * COLS for _ in range(ROWS)]
        self.r = self.c = 0

    def _nl(self):
        self.r += 1
        if self.r >= ROWS:
            self.cells.pop(0)
            self.cells.append([(" ", "out")] * COLS)
            self.r = ROWS - 1

    def put(self, text, attr):
        for ch in text:
            if ch == "\r":
                self.c = 0
            elif ch == "\n":
                self._nl()
            elif ch == "\b":
                self.c = max(0, self.c - 1)
            else:
                if self.c >= COLS:
                    self.c = 0
                    self._nl()
                self.cells[self.r][self.c] = (ch, attr)
                self.c += 1

    def snapshot(self):
        return (tuple(tuple(r) for r in self.cells), self.r, self.c)


def timeline(ev):
    """[(t, kind, data)] re-timed: typing at TYPE_S/char, real latency for command output."""
    out, t, prompts, last_in, t_enter_real = [], 0.6, 0, None, None
    for e in ev:
        if e["dir"] == "in":
            if e["data"] == "\r":
                t_enter_real, t = e["t"], t + 0.25
            else:
                t += TYPE_S
            last_in = e["data"]
            continue
        d = e["data"]
        if prompts == 0 and "tmk$ " not in d:
            out.append((t, "banner", d))
            continue
        if last_in is not None and d == last_in:
            out.append((t, "input", d))
            last_in = None
            continue
        if t_enter_real is not None:  # real wait between Enter and this output
            t += max(0.0, e["t"] - t_enter_real)
            t_enter_real = None
        out.append((t, "mixed", d))
        prompts += d.count("tmk$ ")
        if prompts and "tmk$ " in d:
            t += 0.35  # brief pause after the prompt appears, before typing
    return out


def apply(term, kind, d):
    if kind == "banner":
        if "tmk$ " in d:
            pre, post = d.split("tmk$ ", 1)
            term.put(pre, "banner")
            term.put("tmk$ ", "prompt")
            term.put(post, "out")
        else:
            term.put(d, "banner")
    elif kind == "input":
        term.put(d, "input")
    else:
        parts = d.split("tmk$ ")
        for i, p in enumerate(parts):
            term.put(p, "meta" if p.strip() == "logout" else "out")
            if i < len(parts) - 1:
                term.put("tmk$ ", "prompt")


def render(snap, scale, cursor=True):
    cells, cr, cc = snap
    fs = 15 * scale
    font, bold = ImageFont.truetype(FONT, fs), ImageFont.truetype(BOLD, fs)
    cw = font.getlength("M")
    lh = round(fs * 1.42)
    pad, bar = 18 * scale, 34 * scale
    W, H = int(pad * 2 + cw * COLS), bar + pad * 2 + lh * ROWS
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, bar], fill=BAR)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        x, y, rr = pad + i * 22 * scale, bar // 2, 6 * scale
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=c)
    title = "ssh 127.0.0.1  -  tmk-os live session"
    tf = ImageFont.truetype(FONT, 13 * scale)
    d.text(((W - tf.getlength(title)) / 2, bar / 2), title, font=tf, fill=(139, 148, 158), anchor="lm")
    for r, row in enumerate(cells):
        y = bar + pad + r * lh
        for c, (ch, attr) in enumerate(row):
            if ch != " ":
                d.text((pad + c * cw, y), ch, font=bold if attr in ("prompt", "input") else font, fill=COL[attr])
    if cursor:
        x, y = pad + cc * cw, bar + pad + cr * lh
        d.rectangle([x, y + 2 * scale, x + cw - 1, y + lh - 3 * scale], fill=(201, 209, 217))
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("transcript")
    ap.add_argument("outdir")
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--final", default=None, help="also write the completed session as this PNG")
    ap.add_argument("--hold", type=float, default=3.5)
    a = ap.parse_args()
    ev = json.loads(Path(a.transcript).read_text())
    tl = timeline(ev)
    os.makedirs(a.outdir, exist_ok=True)
    term = Term()
    end = tl[-1][0] + a.hold
    n = int(end * FPS) + 1
    k, prev, prev_path = 0, None, None
    for f in range(n):
        t = f / FPS
        while k < len(tl) and tl[k][0] <= t:
            apply(term, tl[k][1], tl[k][2])
            k += 1
        blink = (f // (FPS // 2)) % 2 == 0
        key = (term.snapshot(), blink)
        path = os.path.join(a.outdir, f"f{f:05d}.png")
        if key == prev:
            shutil.copy(prev_path, path)
        else:
            render(key[0], a.scale, cursor=blink).save(path)
        prev, prev_path = key, path
    if a.final:
        # completed session (after logout), no cursor, at the requested scale
        render(term.snapshot(), a.scale, cursor=False).save(a.final, optimize=True)
    print(n, "frames,", round(end, 2), "s")


if __name__ == "__main__":
    main()
