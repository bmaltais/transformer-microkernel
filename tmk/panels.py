"""What the terminal cockpit's F-key panels show: pure functions (data + width + ink -> rich Text) and the few widgets that hold them.

`ink` is a dict of colour roles (bg surface raised line fg dim accent on_accent err ok warn, and "series": chart colours):
`tmk.theme.Theme.ink` on Omarchy, PLAIN_INK elsewhere, where a role is a terminal ANSI colour name or None (the terminal owns the
palette). Text from outside goes through clean(). A renderer never returns a line wider than `width`, and a missing or odd value shows
as "-", never as an exception."""

from __future__ import annotations

import math
import re
import textwrap
import time
from typing import ClassVar

from rich.cells import cell_len
from rich.style import Style
from rich.text import Text
from textual.binding import Binding
from textual.containers import Vertical
from textual.content import Content
from textual.geometry import Region
from textual.message import Message
from textual.widgets import Button, Static

BLOCKS = "▁▂▃▄▅▆▇█"
CHART_ROWS = 5
LATENCY_ROWS = 10
SPEED_POINTS = 60
CANVAS_MAX = 8      # drawn UIs the canvas keeps
UNITS = ("KB", "MB", "GB", "TB")
SPIN = "|/-\\"          # a spinner that draws in any terminal: the busy bar's and a running call's
PLAIN_INK = {"bg": None, "surface": None, "raised": None, "line": "bright_black", "fg": None, "dim": None, "accent": None,
             "on_accent": None, "err": "red", "ok": "green", "warn": "yellow",
             "series": ("cyan", "magenta", "yellow", "green", "blue", "red", "bright_cyan", "bright_magenta")}
_ESC = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[PX^_][^\x1b]*\x1b\\|\x1b.?")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


# ---- plain values -------------------------------------------------------------------------------------------------------------
def clean(v) -> str:
    """Text from the kernel, a brain or a payload, made safe for a terminal: escape sequences and control characters go,
    and it is only ever shown as a literal (Text/Content), never parsed as markup."""
    return _CTRL.sub("", _ESC.sub("", str(v)).replace("\t", "    ").replace("\r\n", "\n").replace("\r", "\n"))


def fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.1f}"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}"
    if isinstance(v, (list, tuple, set)):
        return clean(", ".join(map(str, v)) or "none")
    if isinstance(v, dict):
        if "ok" in v:   # a POST verdict: "ok (0.4 s)", or why it failed
            s = v.get("seconds")
            took = f" ({s:.1f} s)" if isinstance(s, (int, float)) and not isinstance(s, bool) else ""
            return "ok" + took if v["ok"] else "FAILED" + (f": {clean(v['why'])}" if v.get("why") else "")
        return clean(" ".join(f"{k}={x}" for k, x in v.items()) or "-")
    return clean(v)


def num(v):
    """v as a finite float, else None (a bool is not a number here)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def short(v) -> str:
    """1234 -> 1.2k, 48_200_000 -> 48.2M; "-" for None and anything that is not a number."""
    n = num(v)
    if n is None:
        return "-"
    x, i = abs(n), 0
    while x >= 999.95 and i < 4:
        x, i = x / 1000, i + 1
    sign = "-" if n < 0 else ""
    if i == 0:
        return f"{sign}{x:.0f}" if x >= 99.95 or x == int(x) else f"{sign}{x:.1f}"
    return f"{sign}{x:.1f}".replace(".0", "") + "kMGT"[i - 1]


def size(v) -> str:
    """Bytes as 180 KB (decimal units, like weights_mb)."""
    n = num(v)
    if n is None:
        return "-"
    x, i = max(n, 0), 0
    while x >= 999.5 and i < 4:
        x, i = x / 1000, i + 1
    if i == 0:
        return f"{x:.0f} B"
    return f"{x:.0f} {UNITS[i - 1]}" if x >= 99.5 else f"{x:.1f} {UNITS[i - 1]}"


def dur(v) -> str:
    """Seconds as ms or s by size: 0.4 ms, 412 ms, 1.20 s, 48 s."""
    n = num(v)
    if n is None:
        return "-"
    n = max(n, 0.0)
    if n < 0.01:
        return f"{n * 1000:.1f} ms"
    if n < 0.9995:
        return f"{n * 1000:.0f} ms"
    return f"{n:.2f} s" if n < 10 else f"{n:.1f} s" if n < 100 else f"{n:.0f} s"


def spark(values, lo: float = 0.0) -> str:
    """One block per value, from `lo` (default zero) up to the largest. Zero is the baseline ▁ and anything above it is at least ▂, so a
    tiny value is never mistaken for none; equal values and a lone value need no division by nothing."""
    vals = [n if (n := num(v)) is not None else lo for v in values]
    top = max(vals, default=lo) - lo
    return "".join(BLOCKS[0] if v - lo <= 0 else BLOCKS[max(1, round((v - lo) / top * 7))] for v in vals)


def median(xs):
    s = sorted(xs)
    n = len(s)
    return 0 if not n else s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def hm(t) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(t))
    except (OverflowError, OSError, ValueError, TypeError):
        return "--:--"


def names(items, width: int) -> str:
    """Names joined by commas that fit `width`, then "+N more"."""
    items, out = [clean(i) for i in items], ""
    for k, name in enumerate(items):
        nxt = out + (", " if out else "") + name
        more = len(items) - k - 1
        if cell_len(nxt) + (len(f", +{more} more") if more else 0) > width and out:
            return out + f", +{len(items) - k} more"
        out = nxt
    return out or "none"


# ---- colour roles -------------------------------------------------------------------------------------------------------------
def palette(ink=None) -> dict[str, str]:
    """The `$tmk-*` CSS variables of the app: the themed ink, or (None) the terminal's own colours with today's reverse bars."""
    if ink is None:
        return {"tmk-bg": "ansi_default", "tmk-fg": "ansi_default", "tmk-dim": "ansi_default", "tmk-dim-style": "dim",
                "tmk-line": "ansi_bright_black",
                "tmk-accent": "ansi_default", "tmk-on-accent": "ansi_default", "tmk-err": "ansi_red", "tmk-ok": "ansi_green",
                "tmk-warn": "ansi_yellow", "tmk-brain": "ansi_default", "tmk-bar-bg": "ansi_default", "tmk-bar-style": "reverse",
                "tmk-chip-bg": "ansi_default", "tmk-chip-fg": "ansi_default", "tmk-chip-style": "bold reverse",
                "tmk-raised": "ansi_default", "tmk-surface": "ansi_default", "tmk-tile-style": "bold", "tmk-tile-focus": "bold reverse"}
    return {"tmk-bg": ink["bg"], "tmk-fg": ink["fg"], "tmk-dim": ink["dim"], "tmk-dim-style": "none",
            "tmk-line": ink["line"], "tmk-accent": ink["accent"],
            "tmk-on-accent": ink["on_accent"], "tmk-err": ink["err"], "tmk-ok": ink["ok"], "tmk-warn": ink["warn"],
            "tmk-brain": ink["series"][1] if len(ink["series"]) > 1 else ink["accent"], "tmk-bar-bg": ink["raised"],
            "tmk-bar-style": "none", "tmk-chip-bg": ink["accent"], "tmk-chip-fg": ink["on_accent"], "tmk-chip-style": "bold",
            "tmk-raised": ink["raised"], "tmk-surface": ink["surface"], "tmk-tile-style": "bold", "tmk-tile-focus": "bold underline"}


class Paint:
    """Text in the colour of a role: paint("label", "dim"). In the terminal's own colours "dim" is the dim attribute: bright black, the
    usual grey, is close to the background in some palettes (Solarized)."""

    def __init__(self, ink):
        self.ink = ink or PLAIN_INK

    def __call__(self, text, role=None, bold=False) -> Text:
        color = self.ink.get(role) if role else None
        return Text(text, style=Style(color=color, bold=bold or None, dim=(role == "dim" and color is None) or None), no_wrap=True)

    def series(self, i):
        s = self.ink.get("series") or PLAIN_INK["series"]
        return s[i % len(s)]


def finish(lines, width) -> Text:
    out = []
    for ln in lines:
        ln.no_wrap = True
        ln.truncate(max(width, 1), overflow="ellipsis")
        out.append(ln)
    return Text("\n").join(out)


def _title(p, title, hint, width) -> list[Text]:
    gap = max(width - cell_len(title) - cell_len(hint), 2)
    return [Text.assemble(p(title, "accent", True), p(" " * gap + hint if hint else "", "dim")), Text("")]


def _heading(p, title, right="", width=0) -> Text:
    gap = max(width - cell_len(title) - cell_len(right), 2)
    return Text.assemble(p(title, "fg", True), p(" " * gap + right if right else "", "dim"))


def _wrap(p, text, width, role="dim", indent="") -> list[Text]:
    return [p(ln, role) for ln in textwrap.wrap(clean(text), max(width, 8), initial_indent=indent, subsequent_indent=indent) or [""]]


def _pairs(p, rows, width, keyw=None, key_role="accent") -> list[Text]:
    """`key  description` rows; a long description wraps under itself."""
    keyw = min(max((cell_len(k) for k, _ in rows), default=0), keyw or 20, max(width // 2 - 1, 4))
    room, out = max(width - keyw - 2, 8), []
    for k, d in rows:
        k = k if cell_len(k) <= keyw else k[:keyw]
        parts = textwrap.wrap(d, room) or [""]
        for n, part in enumerate(parts):
            out.append(Text.assemble(p(f"{k:<{keyw}}" if n == 0 else " " * keyw, key_role, True), "  ", p(part)))
    return out


# ---- F1 help ------------------------------------------------------------------------------------------------------------------
HELP_ROWS = (
    ("Function keys", (("F1", "this help"), ("F2", "live stats: tokens, speed, brains, latency, memory"),
                       ("F3", "canvas: the UIs drawn this session, and the pinned ones"), ("F4", "the scorecard of the brains"),
                       ("F5", "layers and grown tools"), ("F6", "apps: open one (with a desktop); F7-F9 can open an app or a pin"),
                       (":trace", "watch a brain work: prompt, thinking, answer, checks (also while it works); echo trace > /etc/keys/f7 gives it a key"),
                       ("F10", "leave, even with text on the line"),
                       ("Esc", "close the open panel (it ends a history search first)"),
                       ("PgUp PgDn", "scroll the open panel, else the transcript"))),
    ("Windows", (("mouse", "click focuses and raises; drag the title to move, the corner to resize; the marks in the border maximize and close"),
                 ("Ctrl+Left Right", "snap to the left / right half"), ("Ctrl+Up", "maximize, again to restore"),
                 ("Ctrl+Down", "restore, then minimize"), ("Ctrl+T", "tile all windows"), ("Ctrl+N", "next window"),
                 ("Ctrl+W", "close the window"), ("Esc", "back to the prompt"),
                 ("keys of an app", "go to the app while its window has the focus"))),
    ("Editing", (("Enter", "send the text"), ("Shift+Enter  Alt+Enter  Ctrl+J", "add a line; the prompt grows with its text, then scrolls"),
                 ("Left Right Home End", "move on the line"), ("Ctrl+A  Ctrl+E", "start / end of the line"),
                 ("Ctrl+W", "delete the word before the cursor"), ("Ctrl+U  Ctrl+K", "delete to the start / to the end of the line"),
                 ("Tab", "complete a command, a path or a pin name"),
                 ("paste", "keeps every line; a big one shows as [Pasted text #1 +40 lines] and is sent in full; Backspace removes it whole"))),
    ("History", (("Up Down", "move in the text while there is a line above / below, else older / newer entry; the unsent text is kept"),
                 ("Ctrl+P  Ctrl+N", "always older / newer entry"),
                 ("Ctrl+R", "search: type, Ctrl+R again for an older match, Enter takes it, Esc cancels"))),
    ("Attachments", (("@path", "attach an image or a text file (up to 10 MB) to a line for a brain; `@someone` stays plain text"),
                     ("Ctrl+V", "paste the clipboard's picture as [Image #1], attached like @path (wl-paste, xclip, pngpaste or osascript); text is pasted as text"))),
    ("Ctrl+C", (("selection", "copies it (Shift+drag uses the terminal's own selection)"), ("a turn runs", "cancels it"),
                ("otherwise", "clears the line; twice on an empty line leaves, like Ctrl+D"))),
)


def _cockpit_rows(text):
    """The cockpit's own HELP as prose lines and (key, description) pairs: its columns are two or more spaces apart."""
    rows = []
    for ln in str(text).splitlines():
        parts = re.split(r"\s{2,}", ln.strip())
        if ln[:1] in (":", "C") and len(parts) % 2 == 0:
            rows += [("pair", parts[i], parts[i + 1]) for i in range(0, len(parts), 2)]
        elif ln.strip():
            rows.append(("prose", clean(ln.strip()), ""))
    return rows


def help_text(width, ink, cockpit_help="") -> Text:
    p = Paint(ink)
    lines = _title(p, "Help", "Esc closes", width)
    for title, rows in HELP_ROWS:
        lines += [_heading(p, title), *_pairs(p, rows, width), Text("")]
    if cockpit_help:
        lines.append(_heading(p, "Typed commands"))
        rows = _cockpit_rows(cockpit_help)
        prose = [r[1] for r in rows if r[0] == "prose"]
        lines += [t for s in prose for t in _wrap(p, s, width, "fg")]
        lines += _pairs(p, [(r[1], r[2]) for r in rows if r[0] == "pair"], width, key_role="accent")
    return finish(lines, width)


# ---- F2 stats -----------------------------------------------------------------------------------------------------------------
def chart(series, width, p, rows=CHART_ROWS) -> list[Text]:
    """Tokens per turn as bars of eighth blocks, oldest left: local and brain turns in two colours, the newest that fit."""
    cols, n = max(width, 1), len(series)
    for bw, gap in ((2, 1), (1, 1), (1, 0)):
        fit = (cols + gap) // (bw + gap)
        if n <= fit or gap == 0:
            break
    shown = series[-fit:] if n > fit else list(series)
    vals = [max(num(s.get("tokens")) or 0.0, 0.0) for s in shown]
    top = max(vals, default=0.0)
    heights = [0 if v <= 0 else max(2, round(v / top * rows * 8)) for v in vals]   # a tiny value is taller than none
    role = {"local": p.series(0), "brain": p.series(1)}
    lines = []
    for r in range(rows - 1, -1, -1):
        ln = Text(no_wrap=True)
        for k, (s, h) in enumerate(zip(shown, heights, strict=True)):
            fill = min(8, max(0, h - r * 8))
            glyph, color = (BLOCKS[fill - 1], role.get(s.get("kind"), p.ink.get("line"))) if fill else (" ", None)
            if r == 0 and h == 0:
                glyph, color = BLOCKS[0], p.ink.get("dim")   # zero stays visible, in the dim baseline colour
            ln.append(glyph * bw, Style(color=color))
            if k < len(shown) - 1:
                ln.append(" " * gap)
        lines.append(ln)
    return lines


def _bar(p, parts, width) -> Text:
    """One proportion bar of `width` cells from (count, glyph, colour) parts; each non-zero part keeps at least one cell."""
    total = sum(c for c, _, _ in parts)
    cells = [round(width * c / total) if total else 0 for c, _, _ in parts]
    for i, (c, _, _) in enumerate(parts):
        if c and not cells[i]:
            cells[i] = 1
    while sum(cells) > width and max(cells) > 1:
        cells[cells.index(max(cells))] -= 1
    out = Text(no_wrap=True)
    for n, (_, glyph, color) in zip(cells, parts, strict=True):
        out.append(glyph * n, Style(color=color))
    return out


def _latency(rows, width, p) -> list[Text]:
    cols = [("runs", 5, lambda r: short(r.get("runs"))), ("last", 8, lambda r: dur(r.get("last"))), ("p50", 8, lambda r: dur(r.get("p50"))),
            ("max", 8, lambda r: dur(r.get("max")))]
    while len(cols) > 1 and width - sum(w + 1 for _, w, _ in cols) < 10:
        cols.pop(2 if len(cols) == 4 else -1)   # narrow: p50 goes first, then max
    longest = max((cell_len(clean(r.get("cmd", ""))) for r in rows[:LATENCY_ROWS]), default=0)
    cmdw = max(min(width - sum(w + 1 for _, w, _ in cols), longest, 40), 7)   # the name column hugs its content
    head = Text.assemble(p(f"{'command':<{cmdw}}", "dim"), *[p(f" {n:>{w}}", "dim") for n, w, _ in cols])
    body = []
    for r in rows[:LATENCY_ROWS]:
        cmd = clean(r.get("cmd", ""))
        cmd = cmd if cell_len(cmd) <= cmdw else cmd[:max(cmdw - 1, 1)] + "…"
        body.append(Text.assemble(p(f"{cmd:<{cmdw}}"), *[p(f" {f(r):>{w}}") for _, w, f in cols]))
    if len(rows) > LATENCY_ROWS:
        body.append(p(f"+{len(rows) - LATENCY_ROWS} more commands", "dim"))
    return [head, *body]


def stats_text(snap, tele, layers, width, ink) -> Text:
    """The whole F2 panel: `snap` is Metrics.snapshot(), `tele` a telemetry dict, `layers` the F5 reading (None, ok or err)."""
    p, snap, tele = Paint(ink), snap or {}, tele or {}
    turns, series = snap.get("turns") or {}, [s for s in snap.get("series") or [] if isinstance(s, dict)]
    local, brain, other = (int(num(turns.get(k)) or 0) for k in ("local", "brain", "other"))
    lines = _title(p, "Stats", "Esc closes", width)

    # 1. tokens per turn
    top = max((num(s.get("tokens")) or 0 for s in series), default=0)
    lines.append(_heading(p, "Tokens per turn", f"max {short(top)} tokens" if series else "", width))
    if series:
        lines += chart(series, width, p)
        kinds = ((p.series(0), "local", local), (p.series(1), "brain", brain), (p.ink.get("line"), "other", other))
        legend = Text.assemble(*[Text.assemble(Text("█", Style(color=c)), p(f" {name} {k}   ")) for c, name, k in kinds
                                 if k or name != "other"])
        lines += [p(f"{hm(series[0].get('t'))} .. {hm(series[-1].get('t'))}", "dim"), legend,
                  p(f"session total {short(snap.get('tokens'))} tokens in {local + brain + other} turns", "dim")]
    else:
        lines.append(p("no turns yet", "dim"))

    # 2. speed
    lines += [Text(""), _heading(p, "Speed", "tok/s per turn, newest right")]
    speed = [num(s.get("tok_s")) for s in snap.get("speed") or [] if isinstance(s, dict)]
    speed = [v for v in speed if v is not None][-min(SPEED_POINTS, max(width, 1)):]
    if speed:
        lines += [p(spark(speed), "accent"), p(f"last {short(speed[-1])}  median {short(median(speed))}  max {short(max(speed))} tok/s")]
    else:
        lines.append(p("no readings yet", "dim"))

    # 3. local vs brain
    lines += [Text(""), _heading(p, "Local vs brain")]
    if local + brain:
        pct = snap.get("turns", {}).get("local_pct")
        pct = pct if isinstance(pct, int) else round(100 * local / (local + brain))
        lines += [_bar(p, [(local, "█", p.series(0)), (brain, "▒", p.series(1))], width),
                  Text.assemble(Text("█ ", Style(color=p.series(0))), p(f"local {pct}%  ({local})     "),
                                Text("▒ ", Style(color=p.series(1))), p(f"brain {100 - pct}%  ({brain})"))]
        if snap.get("brain_seconds") is not None:
            lines.append(p(f"a brain turn takes {dur(snap['brain_seconds'])} on average", "dim"))
    else:
        lines.append(p("no turns yet", "dim"))
    if other:
        lines.append(p(f"other: {other} (meta lines, curl, refused)", "dim"))

    # 4. latency
    lines += [Text(""), _heading(p, "Latency per command")]
    lat = [r for r in snap.get("latency") or [] if isinstance(r, dict)]
    lines += _latency(lat, width, p) if lat else [p("no commands yet", "dim")]

    # 5. memory and DMA
    reads, writes = tele.get("dma_reads"), tele.get("dma_writes")
    mem = [("context tokens", fmt(tele.get("context_tokens"))),
           ("engine RSS", f"{short(tele.get('engine_mb'))} MB" if num(tele.get("engine_mb")) is not None else "-"),
           ("weights", f"{short(tele.get('weights_mb'))} MB" if num(tele.get("weights_mb")) is not None else "-"),
           ("refreshes", fmt(tele.get("refreshes"))),
           ("DMA reads", f"{fmt(reads)} ({size(tele.get('dma_read_bytes'))})" if reads is not None else "-"),
           ("DMA writes", f"{fmt(writes)} ({size(tele.get('dma_write_bytes'))})" if writes is not None else "-")]
    lines += [Text(""), _heading(p, "Memory and DMA")]
    two = width >= 64   # two columns of label and value when the panel is wide enough
    half = (width - 2) // 2
    for i in range(0, len(mem), 2 if two else 1):
        cells = [Text.assemble(p(f"{k:<16}", "dim"), p(v)) for k, v in mem[i:i + (2 if two else 1)]]
        if len(cells) == 2:
            cells[0].truncate(half, overflow="ellipsis", pad=True)
            cells[0].append("  ")
        lines.append(Text.assemble(*cells))

    # 6. layers and tools
    lines += [Text(""), _heading(p, "Layers and tools", "details on F5")]
    data = layers[1] if isinstance(layers, tuple) and layers[0] == "ok" and isinstance(layers[1], dict) else {}
    lyr = [clean(x.get("name", "?")) for x in data.get("layers") or [] if isinstance(x, dict)]
    tools = data.get("tools") if "tools" in data else tele.get("tools")
    tools = (names(tools, max(width - 8, 8)) if tools else "none") if isinstance(tools, (list, tuple, set)) else fmt(tools)   # a count too
    lines.append(Text.assemble(p(f"{'layers':<8}", "dim"), p(names(lyr, max(width - 8, 8)) if lyr else "-")))
    lines.append(Text.assemble(p(f"{'tools':<8}", "dim"), p(tools)))
    return finish(lines, width)


# ---- F4 brains, F5 layers -----------------------------------------------------------------------------------------------------
def _state(p, res, what):
    """The one dim line of a panel whose data is still loading or could not be read, else None."""
    if res is None:
        return p(f"reading {what}...", "dim")
    if res[0] != "ok":
        return p(f"{what}: {clean(res[1])}", "dim")
    return None


def brains_text(res, active, width, ink) -> Text:
    p = Paint(ink)
    lines = _title(p, "Brains", "Esc closes", width)
    lines.append(Text.assemble(p("active brain  ", "dim"), p(clean(active) if active else "-", "accent", True)))
    lines.append(Text(""))
    if (bad := _state(p, res, "scorecard")) is not None:
        return finish(lines + [bad], width)
    rows = [r for r in res[1] if isinstance(r, dict)]
    if not rows:
        return finish(lines + [p("no scores yet: ask a brain something first", "dim")], width)
    cols = [("tries", 6, lambda r: short(r.get("tries"))), ("pass", 6, lambda r: short(r.get("passes"))), ("rate", 5, _rate),
            ("avg", 8, lambda r: dur(r.get("avg_seconds")))]
    while len(cols) > 2 and width - sum(w + 1 for _, w, _ in cols) < 16:
        cols.pop(-1 if len(cols) == 4 else 0)
    names_ = [clean(f"{r.get('task', '?')} / {r.get('brain', '?')}") for r in rows]
    namew = max(min(width - sum(w + 1 for _, w, _ in cols), max(map(cell_len, names_)), 40), 12)
    lines.append(Text.assemble(p(f"{'task / brain':<{namew}}", "dim"), *[p(f" {n:>{w}}", "dim") for n, w, _ in cols]))
    for r in rows:
        name = clean(f"{r.get('task', '?')} / {r.get('brain', '?')}")
        name = name if cell_len(name) <= namew else name[:max(namew - 1, 1)] + "…"
        here = active is not None and r.get("brain") == active
        lines.append(Text.assemble(p(f"{name:<{namew}}", "accent" if here else None, here),
                                   *[p(f" {f(r):>{w}}", _rate_role(r) if n == "rate" else None) for n, w, f in cols]))
        if r.get("why"):
            lines += [p("  " + ln, "dim") for ln in textwrap.wrap("last failure: " + clean(r["why"]), max(width - 2, 8))[:2]]
    return finish(lines, width)


def _ratio(r):
    tries, passes = num(r.get("tries")), num(r.get("passes"))
    return None if not tries or passes is None else passes / tries


def _rate(r) -> str:
    v = _ratio(r)
    return "-" if v is None else f"{round(100 * v)}%"


def _rate_role(r):
    v = _ratio(r)
    return None if v is None else "ok" if v >= 0.8 else "warn" if v >= 0.5 else "err"


def layers_text(res, width, ink) -> Text:
    p = Paint(ink)
    lines = _title(p, "Layers and tools", "Esc closes", width)
    if (bad := _state(p, res, "layers")) is not None:
        return finish(lines + [bad], width)
    data = res[1] if isinstance(res[1], dict) else {}
    layers = [x for x in data.get("layers") or [] if isinstance(x, dict)]
    tools = [clean(t) for t in data.get("tools") or []]
    lines.append(_heading(p, "Layers", f"{len(layers)} files, {size(sum(num(x.get('bytes')) or 0 for x in layers))}", width))
    if layers:
        sizew = 9
        typew = max(max(cell_len(clean(x.get("type", "?"))) for x in layers), 4)
        namew = max(min(width - typew - sizew - 2, max(cell_len(clean(x.get("name", "?"))) for x in layers)), 6)
        lines.append(Text.assemble(p(f"{'name':<{namew}} {'type':<{typew}} {'size':>{sizew}}", "dim")))
        for x in layers:
            nm = clean(x.get("name", "?"))
            nm = nm if cell_len(nm) <= namew else nm[:max(namew - 1, 1)] + "…"
            kind, nbytes = clean(x.get("type", "?")), size(x.get("bytes"))
            lines.append(Text.assemble(p(f"{nm:<{namew}}"), p(f" {kind:<{typew}} ", "dim"), p(f"{nbytes:>{sizew}}")))
            if x.get("summary"):   # what the layer is, from its manifest, wrapped under its row
                lines += _wrap(p, x["summary"], width, indent="  ")
    else:
        lines.append(p("no layers found", "dim"))
    lines += [Text(""), _heading(p, "Grown tools", str(len(tools)) if tools else "", width)]
    lines += [p(ln) for ln in textwrap.wrap(", ".join(tools), max(width, 8))] if tools else [p("none yet: ask a brain to build one", "dim")]
    return finish(lines, width)


# ---- the brain trace (:trace) -------------------------------------------------------------------------------------------------
TRACE_LINES = {"thinking": 3, "text": 8, "steps": 12}     # the most lines of each part a running call shows; a call that is done shows less


def _tail_lines(text, width, indent, limit) -> tuple[list[str], int]:
    """(the last `limit` wrapped lines of `text`, the characters before them). The text is the tail of a stream: an escape sequence that two chunks
    split is whole again here, and `clean` takes it out."""
    room, rows = max(width - len(indent), 8), []
    for para in clean(text).splitlines() or [""]:
        rows += textwrap.wrap(para, room) or [""]
    while rows and not rows[-1]:
        rows.pop()
    kept = rows[-limit:]
    return [indent + ln for ln in kept], sum(len(ln) + 1 for ln in rows[:len(rows) - len(kept)])


def _trace_head(p, c, now) -> Text:
    took = now - c.started if c.status == "running" else c.seconds
    head = Text.assemble(p(clean(c.brain), "accent", True), p(f" · {clean(c.label)} · {time.strftime('%H:%M:%S', time.localtime(c.started))}", "dim"))
    if c.status == "refused":
        return Text.assemble(head, p(" · refused", "warn"))
    head.append_text(p(f" · {dur(max(took, 0.0))}", "dim"))
    if c.status == "running":
        return Text.assemble(head, p(f" {SPIN[int(now * 4) % len(SPIN)]}", "accent"))
    if c.usage:
        head.append_text(p(f" · {clean(c.usage)}", "dim"))
    return head if c.status == "ok" else Text.assemble(head, p(" · " + c.status, "warn" if c.status == "cancelled" else "err"))


def _trace_call(p, c, width, now) -> list[Text]:
    """One call: its header, what it was asked, the thinking, the answer as it comes (once parsed: its say and one line per action) and the steps."""
    live = c.status == "running"
    lines = [_trace_head(p, c, now)]
    if c.status == "refused":
        return lines + _wrap(p, c.error, width, "warn", "  ")
    lines.append(p(f"  > {clean(c.asked)} (prompt of {c.sent:,} chars)", "dim"))
    if c.thinking:
        rows, gone = _tail_lines(c.thinking, width, " " * 12, TRACE_LINES["thinking"] - (not live))
        lines += [p(f"  ... {c.thinking_cut + gone:,} characters earlier", "dim")] if c.thinking_cut + gone else []
        lines += [Text.assemble(p("  thinking  ", "dim"), p(rows[0][12:], "dim")), *(p(ln, "dim") for ln in rows[1:])] if rows else []
    if c.parsed and not live:
        lines.append(p("  " + (clean(c.say) or "(no say)"), "fg"))
        lines += [Text.assemble(p("  → ", "dim"), p(clean(kind), "accent"), p(f" {clean(what)}".rstrip())) for kind, what in c.actions]
        lines += [p(f"  ... and {c.actions_more} more action{'s' * (c.actions_more != 1)}", "dim")] if c.actions_more else []
    elif c.text:
        rows, gone = _tail_lines(c.text, width, "  ", TRACE_LINES["text"] if live else 3)
        lines += ([p(f"  ... {c.text_cut + gone:,} characters earlier", "dim")] if c.text_cut + gone else []) + [p(ln) for ln in rows]
    if c.error:
        lines += _wrap(p, c.error, width, "err" if c.status == "failed" else "warn", "  ")
    shown = c.steps[-TRACE_LINES["steps"]:]
    if (more := len(c.steps) - len(shown) + c.steps_cut):
        lines.append(p(f"  ... {more} earlier steps", "dim"))
    for kind, label, detail in shown:
        mark = {"ok": "✓", "err": "✗"}.get(kind)
        tail = f"  {mark} {clean(detail)}".rstrip() if mark and (detail or kind == "ok") else ""
        lines.append(Text.assemble(p(f"  {'·' if kind == 'note' else '●'} ", "dim"), p(clean(label), "err" if kind == "err" else None),
                                   p(tail, "err" if kind == "err" else "ok")))
    return lines


def trace_text(calls, width, ink, now) -> Text:
    """The `:trace` panel: the calls `BrainLog.snapshot()` gives, oldest first, so the newest is at the bottom where the panel follows. `now`: the clock."""
    p = Paint(ink)
    lines = _title(p, "Brain trace", "Esc closes", width)
    if not calls:
        lines += _wrap(p, "no brain call yet: each one shows here as it happens (the last 20, in memory only)", width)
    for n, c in enumerate(calls):
        lines += ([Text("")] if n else []) + _trace_call(p, c, width, now)
    return finish(lines, width)


# ---- widgets ------------------------------------------------------------------------------------------------------------------
class TextPanel(Static):
    """A panel that is one rich Text drawn for its own width: `draw(width)` is called again on every resize and refresh_text()."""

    def __init__(self, draw):
        super().__init__(markup=False, classes="body")
        self.draw = draw

    def refresh_text(self):
        if self.content_size.width > 0:
            self.update(self.draw(self.content_size.width))

    def on_resize(self, event=None):
        self.refresh_text()


def caption(label) -> Content:
    return Content(f"< {clean(label)} >")   # plain text, so a button is a button without borders or colour


class Canvas(Vertical):
    """The drawn UIs of this session as live cards (newest first, the last CANVAS_MAX), and the pinned ones as buttons that open them.
    `build(ev)` makes a card with the builders of the transcript; one card per `view`, else per ui."""

    def __init__(self, build, events, pins, ink):
        super().__init__(classes="canvas")
        self.build, self.events, self.pins, self.ink, self.cards, self.ready = build, list(events), pins, ink, {}, False

    def compose(self):
        yield Static(id="ctitle", markup=False)
        yield Static(id="cempty", markup=False)
        yield Static(id="cpins", markup=False)
        yield Vertical(id="pinbtns")
        yield Vertical(id="cards")

    def on_mount(self):
        p = Paint(self.ink)
        self.query_one("#ctitle", Static).update(p("Canvas", "accent", True))
        self.query_one("#cempty", Static).update(p("Nothing drawn yet. Ask a brain for a chart, a table or a form: it shows here.", "dim"))
        self.ready = True
        for ev in self.events:
            self.add(ev)
        self.set_pins(self.pins)

    def add(self, ev):
        """A ui event: its card goes on top, replacing an older one of the same view; only the newest CANVAS_MAX stay."""
        if not self.ready:   # an event between creating the panel and mounting it
            return self.events.append(ev)
        key = ev.get("view") or ev.get("ui")
        if (old := self.cards.pop(key, None)) is not None:
            old.remove()
        try:
            card = self.build(ev)
        except Exception:   # noqa: BLE001 - one odd payload must not empty the canvas
            return
        cards = self.query_one("#cards", Vertical)
        cards.mount(card, before=0 if cards.children else None)
        self.cards[key] = card
        for k in list(self.cards)[:-CANVAS_MAX]:
            self.cards.pop(k).remove()
        self.query_one("#cempty", Static).display = False

    def set_pins(self, res):
        """res: None (reading), ("ok", names) or ("err", why): a button per pinned name."""
        self.pins = res
        p, box = Paint(self.ink), self.query_one("#pinbtns", Vertical)
        wanted = [clean(n) for n in res[1]] if res is not None and res[0] == "ok" else []
        label = self.query_one("#cpins", Static)
        label.display = res is None or res[0] != "ok" or bool(wanted)
        label.update(_state(p, res, "pinned UIs") or p("Pinned UIs, press one to open it", "dim"))
        if [getattr(b, "pin", None) for b in box.children] != wanted:
            box.remove_children()
            for name in wanted:
                b = Button(caption(name), compact=True, classes="pinbtn")
                b.pin = name
                box.mount(b)


# ---- F6 apps ------------------------------------------------------------------------------------------------------------------
def app_rows(apps, pins, opened=(), minimized=()) -> list[dict]:
    """The rows of the Apps panel from `Desktop.apps()` and the pinned names: {"name" (what `Desktop.open` takes), "title", "key", "about", "state"}."""
    rows = []
    for a in apps or []:
        if isinstance(a, dict) and a.get("name"):
            state = "minimized" if a["name"] in minimized else "open" if a.get("open") else "installed" if a.get("installed") else "not installed"
            rows.append({"name": a["name"], "title": a.get("title") or a["name"], "key": (a.get("key") or "").upper(), "about": a.get("about") or "",
                         "state": state})
    for n in pins or []:
        ref = f"pin:{n}"
        rows.append({"name": ref, "title": str(n), "key": "", "about": "a pinned UI", "state": "minimized" if ref in minimized else "open" if ref in opened else ""})
    return rows


def apps_text(rows, cursor, width, ink) -> tuple[Text, list[int]]:
    """The Apps panel: a title and two lines an app (its name, key and state, then what it is for); the cursor row is a chip. Also the
    line each row starts at, for clicks and scrolling."""
    p, starts = Paint(ink), []
    lines = _title(p, "Apps", "Enter opens, Esc closes", width)
    if not rows:
        return finish(lines + [p("no apps yet", "dim")], width), starts
    for n, r in enumerate(rows):
        starts.append(len(lines))
        on = n == cursor
        head = f"{'>' if on else ' '} {clean(r['title'])}"
        tail = "  ".join(x for x in (clean(r["key"]), clean(r["state"])) if x)
        gap = max(width - cell_len(head) - cell_len(tail), 2)
        lines.append(Text.assemble(p(head, "accent" if on else None, True), p(" " * gap), p(tail, "ok" if r["state"] in ("open", "minimized") else "dim")))
        lines += _wrap(p, r["about"], width - 4, indent="    ")[:2] if r["about"] else []
        lines.append(Text(""))
    return finish(lines, width), starts


class AppsPanel(TextPanel):
    """The F6 panel: apps and pins as a list that takes the arrows, Enter and a click (it asks to open one with `Open`)."""
    can_focus = True
    BINDINGS: ClassVar[list] = [Binding("up", "move(-1)", show=False), Binding("down", "move(1)", show=False), Binding("enter", "open", show=False),
                Binding("home", "move(-999)", show=False), Binding("end", "move(999)", show=False)]

    class Open(Message):
        def __init__(self, name):
            super().__init__()
            self.name = name

    def __init__(self, source, ink):
        super().__init__(self.paint)
        self.source, self.ink, self.cursor, self.rows, self.starts = source, ink, 0, [], []

    def paint(self, width):
        self.rows = self.source()
        self.cursor = max(0, min(self.cursor, len(self.rows) - 1))
        text, self.starts = apps_text(self.rows, self.cursor, width, self.ink)
        return text

    def action_move(self, step: int):
        self.cursor = max(0, min(self.cursor + step, len(self.rows) - 1))
        self.refresh_text()
        if self.starts and self.parent is not None:
            top = self.starts[self.cursor]
            self.parent.scroll_to_region(Region(0, max(top - 1, 0), 1, 4), animate=False)

    def action_open(self):
        if self.rows:
            self.post_message(self.Open(self.rows[self.cursor]["name"]))

    def on_click(self, event):
        below = [n for n, s in enumerate(self.starts) if s <= event.y]
        if below:
            self.cursor = below[-1]
            self.refresh_text()
            self.action_open()
