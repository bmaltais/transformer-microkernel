"""Pictures in the terminal: `image` blocks and attached images drawn with the kitty graphics protocol or sixel, the notice of tui_blocks otherwise.

`detect()` asks the terminal once, before the screen takes the tty, and keeps the answer in `CAPS` (mode "off" until then, so tests and Windows
get the notice). Text from outside is never trusted here: a picture is decoded in a daemon thread (`decode`) with a size cap, as PNG, JPEG, GIF
or WEBP only, and any failure leaves the notice.

kitty: the picture is uploaded once as a virtual placement, and the cells carry U+10EEEE with a row and a column diacritic, the image id as their
foreground colour. So scrolling, clipping and a window over the picture are the terminal's work, not ours.
sixel: each terminal row of the picture is its own band, a zero-width control part of that row after its blanks (so it is drawn over them), which
Textual keeps only when the whole row is drawn in one piece: a row that is clipped or partly covered shows no picture, never a wrong one."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import os
import re
import secrets
import sys
import threading
import time
import warnings
from dataclasses import dataclass

import numpy as np
from PIL import Image
from rich.segment import ControlType, Segment
from rich.style import Style
from textual.containers import Vertical
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Static

from .panels import clean
from .tui_blocks import Notice

MODES = ("off", "kitty", "sixel")
MAX_COLS, MAX_ROWS = 80, 20            # the largest picture, in cells
MAX_PIXELS, MAX_BYTES = 40_000_000, 10 * 1024 * 1024
SIXEL_COLORS = 255
SAVE = "\x1b7"                        # a band starts with it (a line filter of Textual drops the control flag of a segment, so the text tells)
CHUNK = 4096                           # base64 characters per kitty upload chunk
FORMATS = ("PNG", "JPEG", "GIF", "WEBP")
_DATA_URL = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,", re.IGNORECASE)
_SLOTS = threading.BoundedSemaphore(2)    # decodes running at once


@dataclass(frozen=True)
class Caps:
    mode: str = "off"                  # how pictures are drawn: off, kitty or sixel
    cell: tuple[int, int] = (10, 20)   # a terminal cell in pixels (width, height)


CAPS = Caps()


# ---- asking the terminal ------------------------------------------------------------------------------------------------------------
QUERY = (b"\x1b[>0q"                                                       # XTVERSION: who are you
         b"\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"                      # a kitty graphics query: does it answer OK
         b"\x1b[16t"                                                       # the size of a cell in pixels
         b"\x1b[c")                                                        # DA1 last: a terminal that answers it has answered the rest
_XTVERSION = re.compile(rb"\x1bP>\|([^\x1b]*)\x1b\\")
_KITTY_OK = re.compile(rb"\x1b_Gi=31;OK\x1b\\")
_CELL = re.compile(rb"\x1b\[6;(\d+);(\d+)t")
_DA1 = re.compile(rb"\x1b\[\?([\d;]*)c")
_PLACEHOLDER_TERMS = ("ghostty", "kitty")      # the terminals known to draw Unicode placeholders (WezTerm answers the query but has none)


def _env_says_placeholders(env) -> bool:
    return env.get("TERM_PROGRAM") == "ghostty" or env.get("TERM") in ("xterm-kitty", "xterm-ghostty") or bool(env.get("KITTY_WINDOW_ID"))


def _sane_cell(w: int, h: int) -> tuple[int, int] | None:
    return (w, h) if 3 <= w <= 64 and 6 <= h <= 128 else None


def classify(reply: bytes, env, winsize_cell: tuple[int, int] | None = None) -> Caps:
    """What the terminal can do, from what it answered to `QUERY`. `TMK_IMAGES=kitty|sixel|off` overrides the mode."""
    cell = None
    if m := _CELL.search(reply):
        cell = _sane_cell(int(m[2]), int(m[1]))
    cell = cell or winsize_cell or Caps.cell
    want = (env.get("TMK_IMAGES") or "").strip().lower()
    if want in MODES:
        return Caps(want, cell)
    if env.get("TMUX") or env.get("STY") or (env.get("TERM") or "").startswith(("screen", "tmux")):
        return Caps("off", cell)
    if m := _XTVERSION.search(reply):
        placeholders = m[1].decode("latin-1").lower().startswith(_PLACEHOLDER_TERMS)
    else:
        placeholders = _env_says_placeholders(env)
    color = (env.get("COLORTERM") or "").lower() in ("truecolor", "24bit") and not env.get("NO_COLOR")     # the image id travels in the colour
    if _KITTY_OK.search(reply) and placeholders and color:
        return Caps("kitty", cell)
    if (m := _DA1.search(reply)) and "4" in m[1].decode().split(";"):
        return Caps("sixel", cell)
    return Caps("off", cell)


def exchange(read, write, timeout: float) -> bytes:
    """Sends the query and collects the answer up to the DA1 reply or the deadline. `read(seconds)` returns what came (b"" on none)."""
    write(QUERY)
    end, buf = time.monotonic() + timeout, b""
    while not _DA1.search(buf) and (left := end - time.monotonic()) > 0:
        buf += read(left)
    return buf


def _winsize_cell(fd: int) -> tuple[int, int] | None:
    import fcntl
    import struct
    import termios
    rows, cols, xpix, ypix = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    return _sane_cell(xpix // cols, ypix // rows) if cols and rows and xpix and ypix else None


def detect(timeout: float = 0.5, env=None) -> Caps:
    """Asks the terminal on the real tty and sets `CAPS`. Call it once, before the screen starts; any failure means off."""
    global CAPS
    env = os.environ if env is None else env
    try:
        CAPS = _detect(timeout, env)
    except Exception:   # noqa: BLE001 - whatever the tty does, the screen must still start, with the notice
        CAPS = Caps()
    return CAPS


def _detect(timeout: float, env) -> Caps:
    import select
    import termios
    import tty
    fd, out = sys.__stdin__.fileno(), sys.__stdout__.fileno()
    if not (os.isatty(fd) and os.isatty(out)) or (env.get("TMK_IMAGES") or "").strip().lower() == "off":
        return Caps()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)

        def read(left):
            return os.read(fd, 4096) if select.select([fd], [], [], left)[0] else b""
        reply = exchange(read, lambda data: os.write(out, data), timeout)
        termios.tcflush(fd, termios.TCIFLUSH)            # an answer that came late must not reach the keys
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return classify(reply, env, _winsize_cell(out))


# ---- decoding -----------------------------------------------------------------------------------------------------------------------
@dataclass
class Prepared:
    cols: int
    rows: int
    png: bytes = b""             # kitty: the picture, padded to whole cells
    bands: tuple = ()            # sixel: one string per terminal row


_ORIENT = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
           6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE, 8: Image.Transpose.ROTATE_90}


def source_bytes(src: str) -> bytes:
    """The bytes of a `data:image/...;base64,` URL; anything else, or over the size cap, raises."""
    m = _DATA_URL.match(src)
    if not m or len(src) - m.end() > MAX_BYTES * 4 // 3 + 16:
        raise ValueError("not a picture url")
    return base64.b64decode(src[m.end():])


def decode(data: bytes, max_cols: int, max_rows: int, cell: tuple[int, int], mode: str) -> Prepared:
    """The first frame of a PNG, JPEG, GIF or WEBP, rotated as its EXIF says, shrunk to fit max_cols x max_rows cells (never enlarged) and
    padded to whole cells; for kitty as PNG bytes, for sixel as bands. Raises on anything wrong; the caller shows the notice."""
    if len(data) > MAX_BYTES:
        raise ValueError("picture over the size cap")
    cw, ch = cell
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=FORMATS) as img:
            if img.width * img.height > MAX_PIXELS:
                raise ValueError("picture too large")
            turn = img.getexif().get(0x0112, 1)
            w, h = (img.height, img.width) if turn in (5, 6, 7, 8) else img.size
            scale = min(max_cols * cw / w, max_rows * ch / h, 1.0)
            size = (max(1, round(w * scale)), max(1, round(h * scale)))
            if turn in (5, 6, 7, 8):
                size = size[::-1]
            if img.format == "JPEG":
                img.draft("RGB", size)                           # the decoder may shrink while it reads: cheap for a big photograph
            img.load()
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA")
            small = img.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0) if size != img.size else img.copy()
    if turn in _ORIENT:
        small = small.transpose(_ORIENT[turn])
    cols, rows = -(-small.width // cw), -(-small.height // ch)
    canvas = Image.new("RGBA", (cols * cw, rows * ch), (0, 0, 0, 0))
    canvas.paste(small.convert("RGBA"), (0, 0))
    if mode == "kitty":
        buf = io.BytesIO()
        canvas.save(buf, "PNG", compress_level=1)
        return Prepared(cols, rows, png=buf.getvalue())
    return Prepared(cols, rows, bands=sixel_bands(canvas, cw, ch))


# ---- sixel --------------------------------------------------------------------------------------------------------------------------
def quantize(canvas: Image.Image):
    """(index array, set mask, palette) of an RGBA picture: at most SIXEL_COLORS colours; a mostly transparent pixel stays unset."""
    mask = np.asarray(canvas.getchannel("A")) >= 128
    pal = canvas.convert("RGB").quantize(colors=SIXEL_COLORS, dither=Image.Dither.NONE)
    return np.asarray(pal), mask, np.asarray(pal.getpalette() or [], dtype=np.uint8).reshape(-1, 3)


def _runs(vals: np.ndarray) -> str:
    """The sixel characters of one colour's bit columns, run-length coded, without the zero columns at the end."""
    nz = np.flatnonzero(vals)
    if not len(nz):
        return ""
    vals = vals[:nz[-1] + 1]
    cuts = np.flatnonzero(np.diff(vals)) + 1
    out = []
    for v, n in zip(vals[np.concatenate(([0], cuts))], np.diff(np.concatenate(([0], cuts, [len(vals)]))), strict=True):
        c = chr(63 + int(v))
        out.append(f"!{n}{c}" if n > 3 else c * int(n))
    return "".join(out)


def sixel_bands(canvas: Image.Image, cw: int, ch: int) -> tuple[str, ...]:
    """One complete sixel image per terminal row of the picture (cell height pixels tall, unset pixels transparent), each with the colours it uses."""
    idx, mask, pal = quantize(canvas)
    weights = (1 << np.arange(6, dtype=np.uint8))[:, None]
    bands = []
    for top in range(0, idx.shape[0], ch):
        band, m = idx[top:top + ch], mask[top:top + ch]
        pad = (-band.shape[0]) % 6
        band, m = np.pad(band, ((0, pad), (0, 0))), np.pad(m, ((0, pad), (0, 0)))
        used = np.unique(band[m])
        out = [f'\x1bP0;1;0q"1;1;{band.shape[1]};{ch}']
        out += [f"#{c};2;" + ";".join(str(round(int(v) * 100 / 255)) for v in pal[c]) for c in used]
        rows = []
        for s in range(0, band.shape[0], 6):
            strip, sm = band[s:s + 6], m[s:s + 6]
            rows.append("$".join(f"#{c}" + _runs((((strip == c) & sm) * weights).sum(axis=0, dtype=np.uint8)) for c in np.unique(strip[sm])))
        out.append("-".join(rows) + "\x1b\\")
        bands.append("".join(out))
    return tuple(bands)


# ---- kitty --------------------------------------------------------------------------------------------------------------------------
_DIACRITICS = "".join(map(chr, (
    0x0305, 0x030D, 0x030E, 0x0310, 0x0312, 0x033D, 0x033E, 0x033F, 0x0346, 0x034A, 0x034B, 0x034C, 0x0350, 0x0351, 0x0352, 0x0357, 0x035B,
    *range(0x0363, 0x0370), 0x0483, 0x0484, 0x0485, 0x0486, 0x0487, 0x0592, 0x0593, 0x0594, 0x0595, 0x0597, 0x0598, 0x0599, 0x059C, 0x059D,
    0x059E, 0x059F, 0x05A0, 0x05A1, 0x05A8, 0x05A9, 0x05AB, 0x05AC, 0x05AF, 0x05C4, *range(0x0610, 0x0618), 0x0657, 0x0658, 0x0659, 0x065A,
    0x065B, 0x065D, 0x065E, 0x06D6, 0x06D7, 0x06D8, 0x06D9, 0x06DA, 0x06DB, 0x06DC, 0x06DF, 0x06E0, 0x06E1, 0x06E2, 0x06E4, 0x06E7, 0x06E8,
    0x06EB, 0x06EC, 0x0730, 0x0732, 0x0733, 0x0735, 0x0736, 0x073A, 0x073D, 0x073F, 0x0740, 0x0741, 0x0743, 0x0745, 0x0747, 0x0749, 0x074A,
    0x07EB, 0x07EC, 0x07ED, 0x07EE, 0x07EF, 0x07F0, 0x07F1, 0x07F3)))      # the first of kitty's rowcolumn-diacritics.txt: enough for MAX_COLS
PLACEHOLDER = "\U0010EEEE"
_LIVE: set[int] = set()        # the images we uploaded and have not deleted


def placeholder_row(row: int, cols: int) -> str:
    """The cells of one row of a picture: the placeholder, the row's diacritic and the column's."""
    return "".join(PLACEHOLDER + _DIACRITICS[row] + _DIACRITICS[c] for c in range(cols))


def upload(png: bytes, image_id: int, cols: int, rows: int) -> str:
    """The escape sequences that transmit a PNG as a virtual placement of cols x rows cells, in chunks of CHUNK base64 characters."""
    b64 = base64.b64encode(png).decode()
    parts = [b64[i:i + CHUNK] for i in range(0, len(b64), CHUNK)] or [""]
    out = []
    for n, part in enumerate(parts):
        more = int(n < len(parts) - 1)
        keys = f"a=T,U=1,f=100,i={image_id},c={cols},r={rows},q=2,m={more}" if n == 0 else f"m={more}"
        out.append(f"\x1b_G{keys};{part}\x1b\\")
    return "".join(out)


def delete(image_id: int) -> str:
    return f"\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\"


def new_id() -> int:
    while (n := secrets.randbelow(0xFFFFFF - 0x100) + 0x100) in _LIVE:
        pass
    _LIVE.add(n)
    return n


def write(app, text: str) -> None:
    """Straight to the terminal through the app's driver (in order with Textual's own frames)."""
    with contextlib.suppress(Exception):
        app._driver.write(text)


# ---- widgets ------------------------------------------------------------------------------------------------------------------------
class PictureCells(Widget):
    """The picture itself: `cols` x `rows` cells, one line of text per row. (Textual's `query` goes by the class name: no other widget may share it.)"""

    def __init__(self):
        super().__init__()
        self.prep, self.image_id, self.edge = None, 0, False
        self.display = False

    def show(self, prep: Prepared):
        self.clear()
        self.prep = prep
        if CAPS.mode == "kitty":
            self.image_id = new_id()
            write(self.app, upload(prep.png, self.image_id, prep.cols, prep.rows))
            prep.png = b""
        self.styles.width, self.styles.height, self.display = prep.cols, prep.rows, True
        self.refresh(layout=True)

    def clear(self):
        if self.image_id:
            write(self.app, delete(self.image_id))
            _LIVE.discard(self.image_id)
            self.image_id = 0
        self.prep = None

    def on_unmount(self):
        self.clear()

    def get_content_width(self, container, viewport):
        return self.prep.cols if self.prep else 0

    def get_content_height(self, container, viewport, width):
        return self.prep.rows if self.prep else 0

    def render_lines(self, crop: Region):
        self.edge = self.region.right >= self.app.size.width      # a row that ends at the last column leaves the cursor before the wrap
        strips = super().render_lines(crop)
        if CAPS.mode == "sixel" and crop.column_span != (0, self.size.width):         # only a whole row may carry its band
            strips = [Strip([s for s in strip if not s.text.startswith(SAVE)], strip.cell_length) for strip in strips]
        return strips

    def render_line(self, y: int) -> Strip:
        p = self.prep
        if p is None or not 0 <= y < p.rows:
            return Strip.blank(self.size.width)
        if CAPS.mode == "kitty":
            r, g, b = self.image_id >> 16, self.image_id >> 8 & 255, self.image_id & 255
            return Strip([Segment(placeholder_row(y, p.cols), Style(color=f"#{r:02x}{g:02x}{b:02x}"))], p.cols)
        # the cursor is after the blanks (before the wrap when they reach the last column): save it, go back to the row's start, draw, return
        back = p.cols - 1 if self.edge else p.cols
        band = f"{SAVE}\x1b[{back}D{p.bands[y]}\x1b8" if back else f"{SAVE}{p.bands[y]}\x1b8"
        return Strip([Segment(" " * p.cols), Segment(band, None, ((ControlType.CURSOR_MOVE_TO, 0, 0),))], p.cols)


class Caption(Notice):
    """The notice until the picture is ready, then one dim line: its description."""

    def __init__(self, b, notice=True):
        super().__init__(b)
        self.ready, self.notice = False, notice
        self.display = notice

    def draw(self, width, p):
        if not self.ready:
            return super().draw(width, p)
        t = p(clean(self.b.get("alt") or ""), "dim")
        t.no_wrap, t.overflow = True, "ellipsis"
        return t


class Picture(Vertical):
    """An image block (or an attached picture) drawn in the terminal: the notice until it is decoded, then the picture with its description
    under it. Keeps the contract of tui_blocks.Drawn (accepts, set_block, set_roomy, redraw, on_resize). `data` is the bytes of an attachment."""
    btype = "image"

    def __init__(self, b, ref=None, data: bytes | None = None):
        canvas, caption = PictureCells(), Caption(b, notice=data is None)
        super().__init__(canvas, caption, classes="blk")
        self.canvas, self.caption = canvas, caption
        self.b, self.ref, self.roomy, self.data = b, ref, False, data
        self.token, self.asked, self.timer = 0, None, None

    def on_mount(self):
        self.call_after_refresh(self.on_resize)      # (on a busy machine the event of the first size may never come)

    def accepts(self, b) -> bool:
        return True

    def set_block(self, b):
        if b == self.b:
            return
        again = self.data is None and b.get("src") != self.b.get("src")
        self.b = self.caption.b = b
        self.caption.redraw()
        if again:
            self.reset()

    def set_roomy(self, roomy: bool):
        self.roomy = roomy

    def redraw(self):
        self.caption.redraw()

    def on_resize(self, event=None):
        self.caption.redraw()
        want = (min(self.content_size.width, MAX_COLS), min(MAX_ROWS, max(1, self.app.size.height // 2)), CAPS)
        if self.content_size.width > 0 and want != self.asked:
            old, self.asked = self.asked, want
            if not self.settled(old, want):
                self.reset()

    def settled(self, old, want) -> bool:
        """True when the picture shown is the right one for the new room too: it fits, and it was not held back by the old room."""
        p = self.canvas.prep
        if p is None or old is None or old[2] != want[2]:
            return False
        return p.cols <= want[0] and p.rows <= want[1] and not (want[0] > old[0] and p.cols >= old[0]) and not (want[1] > old[1] and p.rows >= old[1])

    def reset(self):
        """A new picture or a new size: the old result is dropped, and a decode starts when the layout has settled."""
        self.token += 1
        self.canvas.clear()
        self.canvas.display = False
        self.caption.ready = False
        self.caption.display = self.caption.notice
        self.caption.redraw()
        if self.timer:
            self.timer.stop()
        if self.asked:
            self.timer = self.set_timer(0.1, self.start)

    def start(self):
        cols, rows, caps = self.asked
        token, loop = self.token, asyncio.get_running_loop()
        src = self.data if self.data is not None else self.b.get("src")

        def work():
            with _SLOTS:
                if token != self.token:
                    return
                try:
                    data = src if isinstance(src, bytes) else source_bytes(src)
                    prep = decode(data, cols, rows, caps.cell, caps.mode)
                except Exception:   # noqa: BLE001 - a corrupt file, a bomb (its warning is an error here), no memory: the notice stays
                    prep = None
                with contextlib.suppress(RuntimeError):            # the loop is closed: the screen is gone
                    loop.call_soon_threadsafe(self.finish, token, prep)
        threading.Thread(target=work, daemon=True).start()

    def finish(self, token: int, prep: Prepared | None):
        if token != self.token or prep is None or not self.is_attached:      # a late older decode is dropped
            return
        self.canvas.show(prep)
        self.caption.ready = True
        self.caption.display = bool(clean(self.b.get("alt") or ""))
        self.caption.redraw()


def attachment_widget(data: bytes, name: str) -> Widget:
    """The picture of an attachment for the transcript; nothing extra when the terminal draws no pictures (the line already names it)."""
    if CAPS.mode == "off":
        w = Static("")
        w.display = False
        return w
    return Picture({"type": "image", "alt": name}, data=data)


def image_block(b, ref=None) -> Widget:
    """The builder of an `image` block: a Picture where the terminal can draw one, else the plain notice."""
    return Picture(b, ref) if CAPS.mode != "off" else Notice(b, ref)
