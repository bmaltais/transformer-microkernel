"""Pictures in the terminal cockpit (tmk/tui_images.py): detection from recorded replies, the kitty upload and its placeholder cells, the sixel
encoder against a small decoder, the decode limits, and the real Tui drawing a card with an image. No tty, no engine."""
import base64
import io
import os
import re
import struct
import sys
import threading
import time
import zlib

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from PIL import Image
from rich.console import Console
from rich.segment import Segment
from rich.style import Style
from test_tui import FakeCockpit, home, run, session, until  # noqa: F401
from textual.strip import Strip
from textual.widget import Widget

from tmk import panels, tui, tui_blocks, tui_prompt, tui_windows
from tmk import tui_images as T
from tmk.tui import Incoming

CELL = (10, 20)


@pytest.fixture(autouse=True)
def reset_caps(monkeypatch):
    monkeypatch.setattr(T, "CAPS", T.Caps())
    monkeypatch.setattr(T, "_LIVE", set())


def use(monkeypatch, mode):
    monkeypatch.setattr(T, "CAPS", T.Caps(mode, CELL))


def picture(w=64, h=48, fmt="PNG", **kw):
    """A gradient with a hard edge, as bytes."""
    a = np.zeros((h, w, 4), dtype=np.uint8)
    a[..., 0] = np.arange(w)[None, :] * 255 // max(w - 1, 1)
    a[..., 1] = np.arange(h)[:, None] * 255 // max(h - 1, 1)
    a[..., 2] = 90
    a[..., 3] = 255
    a[:, w // 2:, 2] = 200
    im = Image.fromarray(a, "RGBA")
    if fmt == "JPEG":
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def noisy(w=120, h=90):
    out = io.BytesIO()
    Image.fromarray(np.random.default_rng(2).integers(0, 256, (h, w, 3), dtype=np.uint8)).save(out, "PNG")
    return out.getvalue()


def url(data, kind="png"):
    return f"data:image/{kind};base64," + base64.b64encode(data).decode()


# ---- detection -----------------------------------------------------------------------------------------------------------------------
def xtver(name):
    return b"\x1bP>|" + name.encode() + b"\x1b\\"


OK = b"\x1b_Gi=31;OK\x1b\\"
TRUE = {"COLORTERM": "truecolor"}
GHOSTTY = xtver("ghostty 1.1.3") + OK + b"\x1b[6;38;19t" + b"\x1b[?62;22c"
KITTY = xtver("kitty(0.36.0)") + OK + b"\x1b[6;36;18t" + b"\x1b[?62;c"
WEZTERM = xtver("WezTerm 20240203-110809-5046fc22") + OK + b"\x1b[6;34;17t" + b"\x1b[?65;4;6;18;22c"
XTERM = xtver("XTerm(388)") + b"\x1b[6;16;8t" + b"\x1b[?64;1;2;4;6;9;15;22c"


@pytest.mark.parametrize("reply,env,mode,cell", [
    (GHOSTTY, TRUE, "kitty", (19, 38)),
    (KITTY, TRUE, "kitty", (18, 36)),
    (WEZTERM, TRUE, "sixel", (17, 34)),               # answers the kitty query, has no placeholders
    (XTERM, TRUE, "sixel", (8, 16)),
    (XTERM, {}, "sixel", (8, 16)),
    (GHOSTTY, {}, "off", (19, 38)),                  # no truecolor: the id could not travel in the colour
    (GHOSTTY, {**TRUE, "NO_COLOR": "1"}, "off", (19, 38)),
    (GHOSTTY, {**TRUE, "TMUX": "/tmp/tmux-1000/default,1,0"}, "off", (19, 38)),
    (GHOSTTY, {**TRUE, "TERM": "screen-256color"}, "off", (19, 38)),
    (b"", TRUE, "off", CELL),                          # silence
    (b"\x00\xffgarbage\x1b[?9999", TRUE, "off", CELL),
    (xtver("ghostty 1") + OK, TRUE, "kitty", CELL),      # a partial reply: the DA1 never came, what is known is used
    (xtver("ghostty 1") + OK + b"\x1b[?65;4", TRUE, "kitty", CELL),
    (b"\x1b[?65;4", TRUE, "off", CELL),                 # a cut DA1 says nothing
    (OK + b"\x1b[?62;c", {**TRUE, "TERM_PROGRAM": "ghostty"}, "kitty", CELL),    # XTVERSION silent: the environment names it
    (OK + b"\x1b[?62;c", {**TRUE, "TERM": "xterm-kitty"}, "kitty", CELL),
    (OK + b"\x1b[?62;c", {**TRUE, "KITTY_WINDOW_ID": "3"}, "kitty", CELL),
    (OK + b"\x1b[?62;4c", TRUE, "sixel", CELL),         # kitty's answer without a known terminal: not placeholders, but it lists sixel
    (OK + b"\x1b[?62;c", TRUE, "off", CELL),
    (GHOSTTY, {**TRUE, "TMK_IMAGES": "sixel"}, "sixel", (19, 38)),
    (b"", {"TMK_IMAGES": "kitty"}, "kitty", CELL),
    (GHOSTTY, {**TRUE, "TMK_IMAGES": "off"}, "off", (19, 38)),
    (b"\x1b[6;3000;9t\x1b[?62;4c", {}, "sixel", CELL),   # an absurd cell size is not believed
])
def test_classify_from_recorded_replies(reply, env, mode, cell):
    caps = T.classify(reply, env)
    assert (caps.mode, caps.cell) == (mode, cell)


def test_cell_size_falls_back_to_the_window_size_then_to_10_by_20():
    assert T.classify(b"", {}, (9, 18)).cell == (9, 18)
    assert T.classify(b"\x1b[6;30;15t", {}, (9, 18)).cell == (15, 30)
    assert T.classify(b"", {}).cell == (10, 20)


def test_exchange_sends_one_query_reads_up_to_the_da1_answer_and_keeps_to_its_deadline():
    sent, chunks = [], [xtver("ghostty 1")[:7], xtver("ghostty 1")[7:] + OK, b"\x1b[?62;22c", b"never read"]
    got = T.exchange(lambda left: chunks.pop(0), sent.append, 1.0)
    assert sent == [T.QUERY] and got.endswith(b"\x1b[?62;22c") and chunks == [b"never read"]
    assert T.QUERY.count(b"\x1b[>0q") == 1 and T.QUERY.endswith(b"\x1b[c") and b"a=q" in T.QUERY and b"\x1b[16t" in T.QUERY
    start = time.monotonic()
    assert T.exchange(lambda left: (time.sleep(min(left, 0.01)), b"")[1], lambda data: None, 0.1) == b""
    assert 0.09 < time.monotonic() - start < 1.0


def test_detect_never_raises_and_a_failure_means_off(monkeypatch):
    def boom(*a):
        raise OSError("no tty")
    monkeypatch.setattr(T, "_detect", boom)
    monkeypatch.setattr(T, "CAPS", T.Caps("kitty", CELL))
    assert T.detect(0.01, {}).mode == "off" and T.CAPS.mode == "off"


def test_the_default_is_off_so_a_test_or_windows_gets_the_notice():
    assert T.CAPS.mode == "off"
    assert isinstance(tui_blocks.BUILDERS["image"]({"type": "image", "src": "x", "alt": "a"}, None), tui_blocks.Notice)
    w = T.attachment_widget(b"x", "pic.png")
    assert w.display is False


# ---- the kitty upload and its cells ----------------------------------------------------------------------------------------------------
def sequences(text):
    return re.findall(r"\x1b_G([^;\x1b]*);([^\x1b]*)\x1b\\", text)


def test_upload_chunks_decode_back_to_the_same_png():
    noise = np.random.default_rng(1).integers(0, 256, (60, 80, 3), dtype=np.uint8)
    out = io.BytesIO()
    Image.fromarray(noise).save(out, "PNG")
    png = out.getvalue()
    seq = sequences(T.upload(png, 0x123456, 7, 3))
    assert len(seq) > 1 and all(len(p) <= 4096 for _, p in seq)
    first, *rest = seq
    assert dict(kv.split("=") for kv in first[0].split(",")) == {"a": "T", "U": "1", "f": "100", "i": str(0x123456), "c": "7", "r": "3", "q": "2", "m": "1"}
    assert [k for k, _ in rest] == ["m=1"] * (len(rest) - 1) + ["m=0"]
    assert base64.b64decode("".join(p for _, p in seq)) == png
    assert sequences(T.upload(b"x", 5, 1, 1))[0][0].endswith("m=0")
    assert T.delete(77) == "\x1b_Ga=d,d=I,i=77,q=2\x1b\\"


def cells(text):
    """(row, column) of every placeholder cell of a text, read from its diacritics."""
    assert re.fullmatch(f"(?:{T.PLACEHOLDER}[{T._DIACRITICS}]{{2}})*", text)
    return [(T._DIACRITICS.index(text[i + 1]), T._DIACRITICS.index(text[i + 2])) for i in range(0, len(text), 3)]


def test_placeholder_cells_keep_their_width_color_and_diacritics_through_crop_divide_and_render():
    color = Style(color="#12ab9f")
    strip = Strip([Segment(T.placeholder_row(2, 12), color)], 12)
    assert strip.cell_length == 12
    for start in range(12):
        for end in range(start + 1, 13):
            part = strip.crop(start, end)
            assert part.cell_length == end - start
            assert cells("".join(s.text for s in part)) == [(2, c) for c in range(start, end)]
            assert all(s.style.color.triplet == (0x12, 0xab, 0x9f) for s in part)
    pieces = strip.divide([3, 5, 12])
    assert [cells("".join(s.text for s in p)) for p in pieces] == [[(2, c) for c in range(a, b)] for a, b in ((0, 3), (3, 5), (5, 12))]
    out = Strip.render(pieces[1], Console(color_system="truecolor", force_terminal=True))
    assert "38;2;18;171;159" in out and out.count(T.PLACEHOLDER) == 2 and "".join(out.split("m")[1:]).count(T._DIACRITICS[2]) == 2


def test_rows_and_columns_fit_the_diacritic_table():
    assert len(T._DIACRITICS) > max(T.MAX_COLS, T.MAX_ROWS) and len(set(T._DIACRITICS)) == len(T._DIACRITICS)
    assert T._DIACRITICS[:3] == "̅̍̎"


# ---- sixel against a small decoder -----------------------------------------------------------------------------------------------------
def decode_sixel(s):
    """(rgb pixels, set mask) of one sixel image: the colours, the repeat, `$` and `-`, the raster attributes; a pixel nothing set stays unset."""
    assert s.startswith("\x1bP0;1;0q") and s.endswith("\x1b\\")
    body = s[8:-2]
    width, height = map(int, re.match(r'"1;1;(\d+);(\d+)', body).groups())
    rows = -(-height // 6) * 6
    rgb, mask = np.zeros((rows, width, 3), np.uint8), np.zeros((rows, width), bool)
    pal, color, x, y = {}, 0, 0, 0
    for tok in re.finditer(r'"[\d;]+|#\d+(?:;2;\d+;\d+;\d+)?|!\d+[?-~]|[$-]|[?-~]', body):
        t = tok[0]
        if t[0] == '"':
            continue
        if t[0] == "#":
            parts = t[1:].split(";")
            color = int(parts[0])
            if len(parts) > 1:
                pal[color] = tuple(round(int(v) * 255 / 100) for v in parts[2:])
        elif t == "$":
            x = 0
        elif t == "-":
            x, y = 0, y + 6
        else:
            n, ch = (int(t[1:-1]), t[-1]) if t[0] == "!" else (1, t)
            bits = ord(ch) - 63
            for b in range(6):
                if bits >> b & 1:
                    rgb[y + b, x:x + n] = pal[color]
                    mask[y + b, x:x + n] = True
            x += n
    return rgb[:height], mask[:height]


def test_sixel_bands_decode_to_the_quantized_picture():
    data = picture(95, 61)
    canvas = Image.new("RGBA", (100, 60), (0, 0, 0, 0))
    canvas.paste(Image.open(io.BytesIO(data)).crop((0, 0, 95, 60)), (0, 0))      # transparent pixels on the right and at the bottom stay unset
    canvas.putpixel((3, 3), (255, 0, 0, 10))
    bands = T.sixel_bands(canvas, 10, 20)
    assert len(bands) == 3
    idx, mask, pal = T.quantize(canvas)
    assert not mask[3, 3] and mask[0, 0] and not mask[:, 95:].any()
    expected = np.array([[tuple(round(round(int(v) * 100 / 255) * 255 / 100) for v in pal[i]) for i in row] for row in idx], np.uint8)
    assert len(np.unique(idx)) <= 255
    for r, band in enumerate(bands):
        rgb, got = decode_sixel(band)
        assert rgb.shape == (20, 100, 3)
        assert (got == mask[r * 20:(r + 1) * 20]).all()
        assert (rgb[got] == expected[r * 20:(r + 1) * 20][got]).all()


def test_a_band_stays_whole_for_any_cell_height_and_a_blank_picture_has_no_colors():
    for ch in (16, 18, 20, 23):
        canvas = Image.new("RGBA", (30, ch * 2), (200, 30, 30, 255))
        for band in T.sixel_bands(canvas, 10, ch):
            rgb, mask = decode_sixel(band)
            assert rgb.shape == (ch, 30, 3) and mask.all()
    empty = T.sixel_bands(Image.new("RGBA", (20, 20), (0, 0, 0, 0)), 10, 20)
    assert decode_sixel(empty[0])[1].sum() == 0


# ---- decoding limits -------------------------------------------------------------------------------------------------------------------
def test_decode_scales_down_never_up_keeps_the_aspect_and_pads_to_cells():
    p = T.decode(picture(64, 48), 80, 20, CELL, "kitty")
    assert (p.cols, p.rows) == (7, 3)                                  # 64x48 stays 64x48: 7 x 3 cells of 10 x 20
    out = Image.open(io.BytesIO(p.png))
    assert out.size == (70, 60) and out.getpixel((0, 0))[3] == 255 and out.getpixel((69, 59))[3] == 0
    big = T.decode(picture(1600, 800), 80, 20, CELL, "kitty")
    assert (big.cols, big.rows) == (80, 20)                           # 1600x800 -> 800x400 exactly
    narrow = T.decode(picture(1600, 800), 30, 20, CELL, "kitty")
    assert (narrow.cols, narrow.rows) == (30, 8) and Image.open(io.BytesIO(narrow.png)).size == (300, 160)
    tall = T.decode(picture(100, 1000), 80, 5, CELL, "sixel")
    assert tall.rows == 5 and len(tall.bands) == 5 and tall.cols == 1


def test_decode_takes_four_formats_the_first_frame_and_the_exif_turn():
    for fmt in ("PNG", "JPEG", "GIF", "WEBP"):
        assert T.decode(picture(40, 40, fmt), 80, 20, CELL, "kitty").cols == 4
    frames = [Image.new("RGB", (40, 20), c) for c in ("red", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:])
    p = T.decode(buf.getvalue(), 80, 20, CELL, "kitty")
    assert Image.open(io.BytesIO(p.png)).convert("RGB").getpixel((5, 5)) == (255, 0, 0)
    turned = Image.new("RGB", (100, 40), "green")
    exif = Image.Exif()
    exif[0x0112] = 6                                                  # rotate: a 100x40 picture is shown 40x100
    buf = io.BytesIO()
    turned.save(buf, "JPEG", exif=exif)
    p = T.decode(buf.getvalue(), 80, 20, CELL, "kitty")
    assert (p.cols, p.rows) == (4, 5)
    bmp = io.BytesIO()
    Image.new("RGB", (8, 8)).save(bmp, "BMP")
    with pytest.raises(OSError):
        T.decode(bmp.getvalue(), 80, 20, CELL, "kitty")                  # a BMP is not one of the four


def png_header(w, h):
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")


def test_decode_refuses_a_bomb_header_a_big_file_corrupt_data_and_a_bad_url(monkeypatch):
    assert Image.open(io.BytesIO(png_header(8000, 8000))).size == (8000, 8000)           # a header Pillow accepts (its own limit is twice 89 million)
    with pytest.raises(ValueError, match="too large"):
        T.decode(png_header(8000, 8000), 80, 20, CELL, "kitty")
    with pytest.raises(Image.DecompressionBombError):
        T.decode(png_header(20000, 20000), 80, 20, CELL, "kitty")
    loaded = []
    monkeypatch.setattr(Image.Image, "load", lambda self: loaded.append(1))
    with pytest.raises(ValueError):
        T.decode(png_header(7000, 7000), 80, 20, CELL, "kitty")                         # 49 million pixels: refused before any pixel is read
    assert not loaded
    monkeypatch.undo()
    with pytest.raises(ValueError, match="size cap"):
        T.decode(b"\x89PNG" + bytes(T.MAX_BYTES), 80, 20, CELL, "kitty")
    with pytest.raises(OSError):
        T.decode(noisy()[:3000], 80, 20, CELL, "kitty")                                   # truncated
    for bad in ("data:image/svg+xml;base64,AAAA", "http://x/y.png", "data:image/png;base64," + "A" * (T.MAX_BYTES * 2)):
        with pytest.raises(ValueError):
            T.source_bytes(bad)
    assert T.source_bytes(url(b"abc")) == b"abc"


# ---- the real Tui ---------------------------------------------------------------------------------------------------------------------
def card(blocks, uid="u1"):
    return {"ui": uid, "pinned": None, "payload": {"title": "Pic", "blocks": blocks}}


def image_block(data=None, alt="a cat", **kw):
    return {"type": "image", "src": url(data or picture()), "alt": alt, **kw}


def canvases(app):
    return list(app.query(T.PictureCells))


async def ready(pilot, app, n=1):
    await until(pilot, lambda: len([c for c in canvases(app) if c.prep]) >= n, "the picture")


def test_a_card_with_an_image_uploads_draws_scrolls_and_is_deleted_on_removal(monkeypatch):
    use(monkeypatch, "kitty")

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(120, 30)) as (app, pilot):
            log = []
            app._driver.write = log.append
            fc.emit("ui", **card([image_block(), {"type": "text", "text": "after"}]))
            await ready(pilot, app)
            canvas, = canvases(app)
            await until(pilot, lambda: canvas.size == (7, 3), "the layout")
            assert (canvas.prep.cols, canvas.prep.rows) == (7, 3)
            up = "".join(log)
            seq = sequences(up)
            assert base64.b64decode("".join(p for _, p in seq)) == T.decode(picture(), 80, 20, CELL, "kitty").png
            assert f"i={canvas.image_id}," in seq[0][0] and "a=T,U=1" in seq[0][0]
            rows = app.screen._compositor.render_strips()
            drawn = ["".join(s.text for s in strip) for strip in rows]
            mine = ["".join(re.findall(f"{T.PLACEHOLDER}[{T._DIACRITICS}]{{2}}", t)) for t in drawn if T.PLACEHOLDER in t]
            assert len(mine) == 3 and all(cells(t) == [(r, c) for c in range(7)] for r, t in enumerate(mine))
            color = next(s.style.color.triplet for s in next(r for r, d in zip(rows, drawn, strict=True) if T.PLACEHOLDER in d) if T.PLACEHOLDER in s.text)
            assert color == (canvas.image_id >> 16, canvas.image_id >> 8 & 255, canvas.image_id & 255)
            assert "a cat" in "\n".join(str(w.content) for w in app.query(T.Caption)) and "--ui" not in "\n".join(str(w.content) for w in app.query(T.Caption))
            assert str(app.query_one(T.Caption).content) == "a cat"
            def visible():
                return sum(T.PLACEHOLDER in "".join(s.text for s in strip) for strip in app.screen._compositor.render_strips())
            for i in range(60):                                       # the picture scrolls away with the transcript, and back
                fc.emit("output", text=f"line {i}\n", cmd="x")
            await until(pilot, lambda: "line 59" in "\n".join(str(w.content) for w in app.query("#transcript Static")), "the lines")
            await until(pilot, lambda: visible() == 0, "the scroll to the end")
            app.query_one("#transcript").scroll_home(animate=False)
            await until(pilot, lambda: visible() == 3, "the scroll back")
            assert canvases(app)[0] is canvas and len(sequences("".join(log))) == len(seq)       # the new width did not make a second upload: it still fits
            ident = canvas.image_id
            log.clear()
            app.query_one(T.Picture).parent.remove()
            await until(pilot, lambda: not canvases(app), "the removal")
            assert T.delete(ident) in "".join(log) and not T._LIVE
    run(go())


@pytest.mark.parametrize("key", ["f3", "f1", None])
def test_a_picture_on_the_screen_is_not_taken_for_the_canvas_panel(monkeypatch, key):
    """Textual finds widgets by the name of their class: the picture's once was the panel's (Canvas), and any message after a picture crashed the screen."""
    use(monkeypatch, "kitty")

    async def go():
        fc = FakeCockpit()
        fc.pins = lambda: ["clock"]                                # what the poller reads while the canvas is open
        async with session(fc, size=(120, 40)) as (app, pilot):
            app._driver.write = lambda text: None
            fc.emit("ui", **card([image_block()]))
            await ready(pilot, app)
            if key:
                await pilot.press(key)
                await until(pilot, lambda: app.panel, "the panel")
            if key == "f3":                                        # the canvas draws the card too: a picture inside the panel
                await ready(pilot, app, 2)
            app.post_message(Incoming("data", ("pins", ("ok", ["clock"]))))                 # what it sends
            fc.emit("ui", **card([{"type": "text", "text": "second"}], uid="u2"))            # and a new drawing, which the panel shows at once
            fc.submit("ls")
            app.post_message(Incoming("ended"))
            await until(pilot, lambda: "u2" in app.canvas and app.data.get("pins") == ("ok", ["clock"]), "the messages")
            await pilot.pause()
            panel = list(app.query("#panel > Canvas"))
            assert [type(w) for w in panel] == ([panels.Canvas] if key == "f3" else [])
            if panel:
                await until(pilot, lambda: len(panel[0].query(".ui")) == 2, "the second card in the panel")
    run(go())


def test_no_two_widgets_of_the_terminal_share_a_class_name():
    """`query(SomeWidget)` goes by the class name alone."""
    seen = {}
    for mod in (panels, tui, tui_blocks, tui_prompt, tui_windows, T):
        for cls in vars(mod).values():
            if isinstance(cls, type) and issubclass(cls, Widget) and cls.__module__.startswith("tmk."):
                seen.setdefault(cls.__name__, set()).add(cls)
    assert seen and [n for n, c in seen.items() if len(c) > 1] == []


def test_leaving_the_app_deletes_the_images_it_uploaded(monkeypatch):
    use(monkeypatch, "kitty")
    log = []

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(120, 30)) as (app, pilot):
            app._driver.write = log.append
            fc.emit("ui", **card([image_block()]))
            await ready(pilot, app)
            ident = canvases(app)[0].image_id
        return ident
    ident = __import__("asyncio").run(__import__("asyncio").wait_for(go(), 20))
    assert T.delete(ident) in "".join(log) and not T._LIVE


def test_sixel_rows_carry_their_band_after_the_blanks_and_a_clipped_row_none(monkeypatch):
    use(monkeypatch, "sixel")

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(120, 30)) as (app, pilot):
            fc.emit("ui", **card([image_block()]))
            await ready(pilot, app)
            canvas, = canvases(app)
            await until(pilot, lambda: canvas.size == (7, 3), "the layout")
            strips = [s for s in app.screen._compositor.render_strips() if any(g.text.startswith(T.SAVE) for g in s)]
            assert len(strips) == 3
            for r, strip in enumerate(strips):
                texts = [g.text for g in strip]
                i = next(k for k, t in enumerate(texts) if t.startswith(T.SAVE))
                assert texts[i - 1].strip() == "" and len(texts[i - 1]) >= 7 and texts[i] == f"{T.SAVE}\x1b[{canvas.prep.cols}D{canvas.prep.bands[r]}\x1b8"
                assert strip.cell_length == 120
            assert decode_sixel(canvas.prep.bands[0])[1].any()
            # a window over a part of the picture, or a crop: no band, never a wrong one
            whole = canvas.render_lines(canvas.size.region)
            assert all(any(g.text.startswith(T.SAVE) for g in s) for s in whole)
            partial = canvas.render_lines(canvas.size.region.shrink((0, 0, 0, 2)))
            assert not any(g.text.startswith(T.SAVE) for s in partial for g in s)
            divided = whole[0].divide([3, 7])
            assert not any(g.text.startswith(T.SAVE) for p in divided for g in p)
    run(go())


def test_a_corrupt_image_a_bomb_a_big_picture_and_mode_off_keep_the_notice(monkeypatch):
    use(monkeypatch, "kitty")
    blocks = [{"type": "image", "src": url(b"not a picture at all"), "alt": "corrupt"},
              {"type": "image", "src": url(png_header(20000, 20000)), "alt": "bomb"},
              {"type": "image", "src": "data:image/png;base64," + "A" * (12 * 1024 * 1024 * 4 // 3), "alt": "big"},
              {"type": "image", "src": url(noisy()[:3000]), "alt": "cut"}, image_block(alt="fine")]

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(120, 40)) as (app, pilot):
            fc.emit("ui", **card(blocks))
            await ready(pilot, app)
            await pilot.pause(0.3)
            text = "\n".join(str(w.content) for w in app.query(T.Caption))
            for alt in ("corrupt", "bomb", "big", "cut"):
                assert f"[image: {alt}] open it with --ui" in text
            assert "[image: fine]" not in text and len([c for c in canvases(app) if c.prep]) == 1
    run(go())
    use(monkeypatch, "off")

    async def off():
        fc = FakeCockpit()
        async with session(fc, size=(120, 40)) as (app, pilot):
            fc.emit("ui", **card([image_block(alt="plain")]))
            await until(pilot, lambda: "[image: plain] open it with --ui" in "\n".join(str(w.content) for w in app.query("Static")), "the notice")
            assert not list(app.query(T.Picture)) and not canvases(app)
    run(off())


def test_the_alt_text_is_cleaned_and_one_line(monkeypatch):
    use(monkeypatch, "kitty")

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(120, 30)) as (app, pilot):
            fc.emit("ui", **card([image_block(alt="x\x1b[31m red\x07 [b]tag[/b]")]))
            await ready(pilot, app)
            cap = str(app.query_one(T.Caption).content)
            assert "\x1b" not in cap and "\x07" not in cap and "[b]tag[/b]" in cap and "\n" not in cap
    run(go())


def test_decoding_runs_off_the_ui_thread_at_most_two_at_a_time_and_a_late_older_one_is_dropped(monkeypatch):
    use(monkeypatch, "kitty")
    real, state = T.decode, {"now": 0, "most": 0, "threads": set(), "gates": {}}
    lock = threading.Lock()

    def slow(data, *a):
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
            state["threads"].add(threading.current_thread())
            gate = state["gates"].setdefault(data, threading.Event())
        gate.wait(5)
        with lock:
            state["now"] -= 1
        return real(data, *a)
    monkeypatch.setattr(T, "decode", slow)
    pics = [picture(20 + i, 20) for i in range(4)]

    async def go():
        import asyncio
        fc = FakeCockpit()
        async with session(fc, size=(120, 40)) as (app, pilot):
            fc.emit("ui", **card([image_block(d, alt=f"p{i}") for i, d in enumerate(pics)]))
            await until(pilot, lambda: state["now"] == 2, "two decodes")
            ticks = 0
            end = time.monotonic() + 0.4
            while time.monotonic() < end:                     # the loop is free while the decodes wait (held up by one, it would tick once)
                await asyncio.sleep(0.01)
                ticks += 1
            assert ticks > 3 and state["now"] == 2 and state["most"] == 2
            assert threading.main_thread() not in state["threads"] and not canvases(app)[0].prep
            for g in list(state["gates"].values()):
                g.set()
            for _ in range(10):
                for g in list(state["gates"].values()):
                    g.set()
                await pilot.pause(0.05)
            await ready(pilot, app, 4)
            assert state["most"] == 2
            # a new src while the first decode of the widget is out: the older answer is dropped
            state["gates"].clear()
            pic = app.query(T.Picture).first()
            pic.set_block({**pic.b, "src": url(picture(30, 30))})
            await until(pilot, lambda: state["now"] >= 1, "the second decode")
            old = pic.token
            pic.set_block({**pic.b, "src": url(picture(50, 30))})
            assert pic.token == old + 1
            await until(pilot, lambda: state["now"] >= 1, "the third decode")
            for _ in range(10):
                for g in list(state["gates"].values()):
                    g.set()
                await pilot.pause(0.05)
            await until(pilot, lambda: pic.canvas.prep and pic.canvas.prep.cols == 5, "the newest picture")
    run(go())


def test_an_attachment_picture_draws_and_a_file_that_is_no_picture_shows_nothing(monkeypatch):
    use(monkeypatch, "sixel")

    async def go():
        fc = FakeCockpit()
        async with session(fc, size=(120, 30)) as (app, pilot):
            good, text = T.attachment_widget(picture(), "pic.png"), T.attachment_widget(b"just words", "notes.txt")
            app.query_one("#transcript").mount(good, text)
            await until(pilot, lambda: good.canvas.prep, "the attachment")
            await pilot.pause(0.3)
            assert str(good.caption.content) == "pic.png" and not text.canvas.prep and text.caption.display is False
    run(go())
