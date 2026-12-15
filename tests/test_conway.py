"""The conway example (examples/apps/conway): its tool against a plain Python Life, its pack, the app's frame queue, and the real Textual window with
the real tool. One kernel is booted for the module and the tool built once."""
import os
import sys
from pathlib import Path

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
from tmk import apps as A
from tmk import appspec, packs
from tmk import policy as P
from tmk.runtime import Runtime

APP = os.path.join(ROOT, "examples", "apps", "conway")
SOURCE = Path(APP, "conway.c").read_text()
FRAME = "abcdefghijklmnop"      # a letter of a frame: a block of 2 x 2 cells, bit 0 top left, 1 top right, 2 bottom left, 3 bottom right
STATE = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"      # a letter of the state: 3 x 2 cells, bit 0 to 2 the top row


# ---- plain Life, and the tool's text ------------------------------------------------------------------------------------------------
def step(cells, w, h):
    seen = {}
    for x, y in cells:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx or dy:
                    p = ((x + dx) % w, (y + dy) % h)
                    seen[p] = seen.get(p, 0) + 1
    return {p for p, n in seen.items() if n == 3 or (n == 2 and p in cells)}


def centred(cells, ow, oh, w, h):
    """What the tool does with a state of ow x oh in a board of w x h: the old board in the middle, cropped or with dead cells around it."""
    dx, dy = int((w - ow) / 2), int((h - oh) / 2)
    return {(x + dx, y + dy) for x, y in cells if 0 <= x + dx < w and 0 <= y + dy < h}


def frame_cells(rows):
    return {(2 * i + b % 2, 2 * j + b // 2) for j, row in enumerate(rows.split("/")) for i, ch in enumerate(row) for b in range(4) if FRAME.index(ch) >> b & 1}


def state_cells(letters, w, h):
    return {(3 * (k % (w // 3)) + b % 3, 2 * (k // (w // 3)) + b // 3) for k, ch in enumerate(letters) for b in range(6) if STATE.index(ch) >> b & 1}


def parse(text):
    """(tag, [(live, cells)], (w, h, state text, cells)) of an answer of the tool."""
    lines = text.strip().split("\n")
    frames = [(int(line[:4]), frame_cells(line[5:])) for line in lines[1:-1]]
    dims, letters = lines[-1].split(":")
    w, h = map(int, dims.split("x"))
    return lines[0], frames, (w, h, lines[-1], state_cells(letters, w, h))


@pytest.fixture(scope="module")
def rt(tmp_path_factory):
    r = Runtime(str(tmp_path_factory.mktemp("conway")))
    built = r.build("conway", SOURCE, "conway TAG W H N STATE")
    assert built["ok"], built
    yield r
    r.close()


def tool(rt, line):
    res = rt.run_apart(line, 100_000_000, "read")
    assert res["ok"], res
    return parse(res["text"])


def follows(frames, start, w, h):
    """Every frame is the generation after the one before it, and its live count is right; `start` is the cells before the first frame."""
    cells = start
    for live, got in frames:
        cells = step(cells, w, h)
        assert got == cells and live == len(cells)
    return cells


def go_on(rt, state, w, h, n, tag="9"):
    """A read that goes on from `state` in a board of w x h: (frames, size, the new state)."""
    got, frames, new = tool(rt, f"conway {tag} {w} {h} {n} {state}")
    assert got == tag
    return frames, new


def test_a_soup_follows_life_and_the_state_it_gives_back_goes_on(rt):
    tag, frames, (w, h, state, cells) = tool(rt, "conway 7 30 16 12 soup 5")
    assert tag == "7" and (w, h) == (30, 16) and len(frames) == 13 and 0 < len(frames[0][1])      # the start is generation 0
    assert follows(frames[1:], frames[0][1], w, h) == cells
    frames2, (_, _, _, cells2) = go_on(rt, state, 30, 16, 12)
    assert len(frames2) == 12 and follows(frames2, cells, w, h) == cells2


def test_a_resize_keeps_the_pattern_in_the_middle_and_the_tool_cuts_the_size_it_cannot_make(rt):
    _, _frames, (w, h, state, cells) = tool(rt, "conway 1 30 16 4 soup 11")
    for nw, nh in ((42, 24), (24, 16)):      # larger, then smaller: cropped
        frames2, (w2, h2, _, cells2) = go_on(rt, state, nw, nh, 5)
        assert (w2, h2) == (nw, nh)
        assert follows(frames2, centred(cells, w, h, nw, nh), nw, nh) == cells2
    _, _, (w3, h3, _, _) = tool(rt, "conway 1 61 41 0 soup 2")      # a multiple of 6 and 4
    assert (w3, h3) == (60, 40)
    _, _, (w4, h4, _, _) = tool(rt, "conway 1 120 60 0 soup 2")      # more than 2,400 cells: the larger side gives way
    assert w4 * h4 <= 2400 and w4 % 6 == 0 and h4 % 4 == 0
    assert rt.run_apart("conway 5 60 40 0 gun", 100_000_000, "read")["text"].strip().split("\n")[0] == "5"
    assert tool(rt, "conway 5 30 16 0 acorn")[1][0][0] == 7
    assert rt.run_apart("conway 5 30 16 0 gun", 100_000_000, "read")["text"].split("\n")[1] == "ERR small"


def test_the_glider_gun_and_a_name_follow_life(rt):
    _, frames, (w, h, _, cells) = tool(rt, "conway 3 48 28 40 gun")
    assert frames[0][0] == 43 and follows(frames[1:], frames[0][1], w, h) == cells      # the gun (36 cells) and its eater (7)
    _, frames, (w, h, _, cells) = tool(rt, "conway 4 60 40 6 say Hi 2")
    xs, ys = [x for x, _ in frames[0][1]], [y for _, y in frames[0][1]]
    assert abs((min(xs) + max(xs)) / 2 - w / 2) <= 2 and abs((min(ys) + max(ys)) / 2 - h / 2) <= 2      # the text stands in the middle
    assert follows(frames[1:], frames[0][1], w, h) == cells


@pytest.mark.slow
def test_a_name_with_accents_is_drawn_without_them_and_one_with_no_letter_is_refused(rt):
    def said_back(text):
        return rt.run_apart(f"conway 5 60 40 1 say {text}", 4_000_000, "read")["text"].split("\n")
    for said, same in (("José Zoë", "JOSE ZOE"), ("Çağ", "CA"), ("cœur", "COEUR"), ("d\u2019Or", "D\u2019or"), ("Andre\u0301", "ANDRE"), ("ÿ 🙂", "Y")):
        assert said_back(said) == said_back(same) and said_back(said)[1][:4] > "0000", said
    assert said_back("🙂 日本")[:2] == ["5", "ERR letters"]
    assert said_back("a " * 200)[1][:4] > "0000"      # longer than there is room for: cut, never an error


def test_two_hundred_generations_of_the_gun_and_a_soup_follow_life(rt):
    for line in ("conway 3 60 40 200 gun", "conway 3 60 40 200 soup 42"):
        _, frames, (w, h, _, cells) = tool(rt, line)
        assert len(frames) == 201 and follows(frames[1:], frames[0][1], w, h) == cells


def test_the_pack_carries_the_tool_of_the_example(tmp_path):
    folder = tmp_path / "unpacked"
    folder.mkdir()
    (tmp_path / "state").mkdir()
    pack = packs.import_pack(os.path.join(ROOT, "packs", "conway.tmk"), str(tmp_path / "state"))
    assert pack.name == "conway" and [t.name for t in pack.tools] == ["conway"]
    assert pack.tools[0].source == SOURCE, "packs/conway.tmk is old: see the end of examples/apps/README.md"


# ---- the app, on a stand-in for the tool ---------------------------------------------------------------------------------------------
def answer(tag, gens=3, w=60, h=40):
    frame = "/".join("a" * (w // 2) for _ in range(h // 2))
    return "\n".join([str(tag), *(f"{7 + g:04d} {frame}" for g in range(gens)), f"{w}x{h}:" + "a" * (w // 3 * (h // 2))])


def started(**size):
    spec = appspec.load(APP, P.effective(P.DEV))
    app = A.Instance("t", spec.definition, clock=lambda: A._SAMPLE_NOW, checked=True)
    app.start({})
    return app, app.resized(*size.get("size", (60, 30)))


def asked(effects):
    reads = [e.text for e in effects if e.kind == "read"]
    return reads[0] if reads else None


def tick(app):
    return asked(app.tick({}))


def test_the_app_shows_a_frame_a_tick_and_asks_for_more_when_two_are_left_and_drops_an_answer_with_another_tag():
    app, fx = started()
    assert asked(fx) == "conway 2 60 40 3 soup 7"
    app.result("raw", answer(1))      # not the tag of the read that is out: dropped
    assert app.state["q"] == [] and app.state["cur"] == ""
    app.result("raw", answer(2))
    S = app.state
    assert S["gen"] == 0 and len(S["q"]) == 2 and S["cur"].startswith("0007 ") and S["indent"] == ""      # the first frame at once; 3 frames came
    assert tick(app) == f"conway 3 60 40 3 {S['st1']} {S['st2']}"      # 1 shown, 1 left: asks for the next generations with the state it was given
    assert app.state["gen"] == 1 and S["st1"].startswith("60x40:a")
    app.result("raw", answer(3))
    assert len(app.state["q"]) == 4 and tick(app) is None and app.state["gen"] == 2      # 3 left: enough
    assert tick(app).startswith("conway 4 60 40 3 60x40:") and app.state["gen"] == 3 and app.frame()["error"] is None      # 2 left: it asks


def test_a_read_that_never_answers_is_asked_again_with_a_new_tag_after_two_ticks():
    app, fx = started()
    assert asked(fx) == "conway 2 60 40 3 soup 7"
    assert tick(app) is None
    assert tick(app) == "conway 3 60 40 3 soup 7" and app.state["tag"] == 3


def test_a_name_stands_for_two_seconds_a_gun_too_small_says_so_and_a_resize_goes_on_from_the_state():
    app, _ = started()
    app.result("raw", answer(2))
    frame = app.frame()
    form = next(b for b in frame["blocks"] if b["type"] == "form")
    app.event(frame["rev"], block=form["id"], values={"words": "Ann  b"})
    assert app.state["q"] == [] and app.state["mode"] == "say"
    assert tick(app) == 'conway 4 60 40 3 say "Ann  b"'      # (a value with a space is one quoted word: 64daaad)
    app.result("raw", answer(4))
    shown = app.state["cur"]
    for _ in range(8):      # the text stands still
        tick(app)
        assert app.state["cur"] == shown
    tick(app)
    assert app.state["gen"] == 1      # (the frames of the stand-in are alike: the generation says it)
    app.event(app.frame()["rev"], key="g")
    tag = app.state["tag"] + 1      # the button moved it on, the tick that reads moves it again
    assert tick(app) == f"conway {tag} 60 40 3 gun"
    app.result("raw", f"{tag}\nERR small")
    assert "too small" in app.frame()["blocks"][0]["text"] and app.state["mode"] == ""
    st = app.state["st1"] + app.state["st2"]
    assert asked(app.resized(40, 14)) == f"conway {app.state['tag']} 40 18 6 {st[:200]} {st[200:]}" and app.state["q"] == []


def test_the_window_is_told_what_is_left_of_the_room_and_drops_the_form_then_the_status_line():
    sizes = {(60, 30): "60 40", (100, 40): "100 60", (32, 18): "32 26", (20, 11): "20 18", (20, 9): "20 16"}
    for size, board in sizes.items():
        assert asked(started(size=size)[1]) == f"conway 2 {board} {3 if int(board.split()[0]) * int(board.split()[1]) > 1200 else 6} soup 7"
    def shown(size):
        return [b["type"] for b in started(size=size)[0].frame()["blocks"]]
    assert shown((60, 30)) == ["text", "text", "buttons", "form"] and shown((20, 11)) == ["text", "text", "buttons"] and shown((20, 9)) == ["text", "buttons"]


# ---- the real window, with the real tool -----------------------------------------------------------------------------------------------
def test_nothing_scrolls_in_the_default_window_nor_in_a_small_one(rt, tmp_path):
    pytest.importorskip("textual")
    import test_tui_windows as W
    from test_desktop import World
    from test_tui import home, run  # noqa: F401
    w = World(tmp_path, runtime=rt)
    spec = appspec.load(APP, w.ck.gate.policy, w.rt.writers(), w.ck.gate.host_problem)
    w.desk.put_app("conway", spec.definition, "user")
    w.desk.open("conway")

    async def go():
        async with W.desktop(w, size=(150, 50)) as (tui, pilot):
            pane = W.pane(tui, "conway")
            for cols, rows in ((60, 30), (32, 18), (146, 44), (26, 40)):
                tui.desk.place(pane, (2, 1, cols + 4, rows + 2))
                body = pane.body

                def board():
                    return next(b for b in w.win(next(iter(w.desk._wins)))["frame"]["blocks"] if b.get("tone") == "accent")["text"].split("\n")

                def there(cols=cols, rows=rows, body=body):      # the board of this size is on screen (the clock moves on while we wait)
                    w.tick(0.25)
                    st = w.desk._wins[next(iter(w.desk._wins))].inst.state
                    return (body.size.width, body.size.height) == (cols, rows) and (st["cols"], st["rows"]) == (cols, rows) and not st["stale"] and len(board()) >= 8
                await W.until(pilot, there, f"the board at {cols} x {rows}")
                await W.settle(pilot, 0.1)
                assert (body.size.width, body.size.height) == (cols, rows)
                assert not (body.show_vertical_scrollbar or body.show_horizontal_scrollbar or body.max_scroll_y or body.max_scroll_x), (cols, rows)
                assert len(board()) <= rows - 1 and max(map(len, board())) <= cols and not pane.err.display
    run(go())
