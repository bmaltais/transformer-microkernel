"""Every key of /etc/style shows on the real desk (headless chromium, a scratch state): a write of `echo VALUE > /etc/style/KEY` changes the computed style of the
window frame, the title bar, the blocks and the wallpaper of /desk/ and, where the key has a counterpart there, of an app's face, within a tick; `default` puts it back.
The audit behind it: radius, shadow, opacity, buttons, wallpaper and density were saved and drew nothing (the first desktop's tokens had no CSS in this one), the fonts and the
accent stopped at the page's frame, and `gap` has no counterpart (it is no setting any more). Skipped without chromium or a build."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import test_desk_page as P
import web_fixtures as F
from cdp_page import CHROMIUM
from test_desk_page import in_face, send_line, until
from test_desktop_cockpit import files_world
from test_webui import home  # noqa: F401 - `home` is an autouse fixture: it keeps Omarchy out of the tests
from web_fixtures import counter, desk_page, opened

from tmk import uifiles, webui

world, browser, page, live, face_page = F.world, F.browser, F.page, F.live, P.face_page      # the fixtures: a name bound here is found by pytest

pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("web-page"), pytest.mark.skipif(CHROMIUM is None, reason="chromium is not installed"),
              pytest.mark.skipif(not (webui.DESK / "index.html").is_file(), reason="tmk/web/desk is not built")]

WIN = "document.querySelector('#win-tmk-console')"
CS = f"getComputedStyle({WIN})"
ALPHA = "(c) => Number(/\\/ ([0-9.]+)\\)$/.exec(c)?.[1] ?? /,\\s*([0-9.]+)\\)$/.exec(c)?.[1] ?? 1)"      # (the alpha of rgba() or color(srgb ... / a))
READ = f"""(() => {{
  const win = {WIN}, cs = (e, p, pe) => getComputedStyle(e, pe)[p], name = win.querySelector('.wm-name'), btn = win.querySelector('.wm-btn');
  const blocks = document.querySelector('.tmk-app .wbody'), alpha = {ALPHA};
  return {{radius: cs(win, 'borderRadius'), body: cs(win.querySelector('.wm-body'), 'borderBottomLeftRadius'), field: cs(document.querySelector('.tmk-field'), 'borderRadius'),
          title: cs(win.querySelector('.wm-title'), 'height'), shadow: cs(win, 'boxShadow'), glass: alpha(cs(win, 'backgroundColor')),
          buttonsFirst: btn.getBoundingClientRect().x < name.getBoundingClientRect().x, plain: cs(document.querySelector('.wallpaper'), 'opacity', '::after'),
          dots: !cs(document.querySelector('.wallpaper'), 'backgroundImage', '::after').includes('rgba(128, 128, 128, 0)'), pad: blocks && cs(blocks, 'paddingTop'), row: blocks && cs(blocks, 'lineHeight'),
          mono: cs(document.querySelector('.tmk-console'), 'fontFamily'), sans: cs(document.body, 'fontFamily'), accent: cs(document.querySelector('.tmk-ps'), 'color'),
          bg: getComputedStyle(document.documentElement).getPropertyValue('--color-bg').trim()}};
}})()"""
FACE = """(() => { const r = getComputedStyle(document.documentElement), c = getComputedStyle(document.querySelector('.card'));
  return {r: r.getPropertyValue('--r').trim(), card: c.borderRadius, gap: getComputedStyle(document.body).rowGap, sans: getComputedStyle(document.body).fontFamily, mono: getComputedStyle(document.querySelector('code')).fontFamily,
          hue: r.getPropertyValue('--hue').trim(), accent: getComputedStyle(document.querySelector('.accent')).color}; })()"""
FACE_APP = {"title": "Faced", "state": {"n": 0}, "face": "<i id=who>faced</i><div class=card>c</div><code>c</code><b class=accent>a</b>"}
OWN_RADIUS = {"title": "Own", "state": {"n": 0}, "face": "<style>:root{--r:3px}</style><i id=who>own</i><div class=card>c</div><code>c</code><b class=accent>a</b>"}


def set_key(page, key, value, field, moved, what):
    """Write the setting as a line does and wait until `field` of the page's reading is not `moved`; its new value."""
    send_line(page, f"echo {value} > /etc/style/{key}")
    until(page, what, lambda: page.eval(READ)[field] != moved, 8)
    page.pump(0.3)      # (the glass and the colours take 0.18 s to move)
    return page.eval(READ)


def test_each_window_key_changes_the_frame_the_title_the_glass_the_wallpaper_and_the_blocks_and_default_puts_it_back(live, page):
    w, ui = live
    files_world(w)
    w.ui.put_app("counter", counter(), "user")
    opened(page, w, ui, "counter")
    page.pump(0.4)
    start = page.eval(READ)
    got = set_key(page, "radius", 4, "radius", start["radius"], "the corners")
    assert (got["radius"], got["body"], got["field"]) == ("4px", "3px", "4px"), got      # (the frame, its body and what is inside it: never rounder than the window)
    got = set_key(page, "title", 46, "title", start["title"], "the title bar")
    assert got["title"] == "46px"
    got = set_key(page, "shadow", 0, "shadow", start["shadow"], "the shadow")
    assert "0px 0px 0px 0px" in got["shadow"] and start["shadow"] != got["shadow"]
    assert "1px 0px 0px 0px" not in set_key(page, "shadow", 3, "shadow", got["shadow"], "the big shadow")["shadow"].split("inset, ")[1]      # (a third level: a drop shadow again, bigger than the shipped one)
    got = set_key(page, "opacity", 0.6, "glass", start["glass"], "the glass")
    assert abs(got["glass"] - start["glass"] * 0.6) < 0.01
    got = set_key(page, "buttons", "left", "buttonsFirst", start["buttonsFirst"], "the buttons")
    assert start["buttonsFirst"] is False and got["buttonsFirst"] is True
    got = set_key(page, "wallpaper", "dots", "dots", start["dots"], "the dots")
    assert got["plain"] == "1" and start["plain"] == "0"
    got = set_key(page, "wallpaper", "plain", "dots", True, "the plain wallpaper")
    assert got["plain"] == "1" and not got["dots"]
    got = set_key(page, "density", "roomy", "pad", start["pad"], "the padding")
    assert (got["pad"], got["row"]) != (start["pad"], start["row"]) and float(got["pad"][:-2]) > float(start["pad"][:-2])
    got = set_key(page, "font-mono", "Hack", "mono", start["mono"], "the monospace font")
    assert got["mono"].startswith("Hack,")
    got = set_key(page, "font-sans", "Georgia", "sans", got["sans"], "the sans font")
    assert got["sans"].startswith("Georgia,")
    got = set_key(page, "accent", 20, "accent", start["accent"], "the accent")
    assert got["accent"] != start["accent"]
    got = set_key(page, "theme", "paper", "bg", start["bg"], "the colours")
    assert got["bg"] == "#f5f3ee"
    for key, field in (("radius", "radius"), ("title", "title"), ("shadow", "shadow"), ("opacity", "glass"), ("buttons", "buttonsFirst"), ("wallpaper", "plain"), ("density", "pad"),
                       ("font-mono", "mono"), ("font-sans", "sans"), ("accent", "accent"), ("theme", "bg")):
        before = page.eval(READ)[field]
        send_line(page, f"echo default > /etc/style/{key}")
        until(page, f"{key} back", lambda field=field, before=before: page.eval(READ)[field] != before, 8)
    back = page.eval(READ)
    assert {k: back[k] for k in ("radius", "body", "title", "shadow", "buttonsFirst", "plain", "pad", "row", "accent")} == {k: start[k] for k in ("radius", "body", "title", "shadow", "buttonsFirst", "plain", "pad", "row", "accent")}
    assert abs(back["glass"] - start["glass"]) < 0.01


def test_the_radius_the_fonts_the_density_and_the_accent_reach_a_face_and_a_face_that_sets_its_own_radius_keeps_it(live, face_page):
    page = face_page
    w, ui = live
    files_world(w)
    w.ui.put_app("faced", FACE_APP, "user")
    w.ui.put_app("own", OWN_RADIUS, "user")
    desk_page(page, ui)
    w.desk.open("faced")
    until(page, "the face", lambda: in_face(page, "!!document.querySelector('.card')", "faced"))
    start = in_face(page, FACE, "faced")
    assert start["r"] == "18px" and start["card"] == "18px"
    for key, value, field, want in (("radius", 6, "card", "6px"), ("font-mono", "Hack", "mono", None), ("font-sans", "Georgia", "sans", None), ("density", "roomy", "gap", "16px"), ("accent", 20, "hue", "20")):
        send_line(page, f"echo {value} > /etc/style/{key}")
        landed = (lambda v, value=value: v.startswith(value)) if want is None else (lambda v, want=want: v == want)
        until(page, f"{key} in the face", lambda field=field, landed=landed: (now := in_face(page, FACE, "faced")) and landed(now[field]))      # (wait for the value itself: after font-mono the face's sans already differs from the start)
    assert in_face(page, FACE, "faced")["accent"] != start["accent"]
    send_line(page, "echo default > /etc/style/radius")
    until(page, "the shipped corners", lambda: (in_face(page, FACE, "faced") or {}).get("card") == "18px")
    send_line(page, "echo 6 > /etc/style/radius")
    w.desk.open("own")
    own = until(page, "the face that has its own radius", lambda: in_face(page, FACE, "own"))
    assert own["r"] == own["card"] == "3px" and in_face(page, FACE, "faced")["card"] == "6px"      # (the radius reaches the other face, not this one)


def window_look(w, name="counter"):
    """The look line that /sys/ui/desktop has under the window of the app `name` (as the page last said it), or ''."""
    text = uifiles.desktop(w.desk.scene_view())[0].splitlines()
    i = next((i for i, x in enumerate(text) if x.startswith(name + " ")), None)
    return text[i + 1].strip() if i is not None and text[i + 1].startswith("  look: ") else ""


def desk_look(w):
    return next((x for x in uifiles.desktop(w.desk.scene_view())[0].splitlines() if x.startswith("look: ")), "")


def style_shows(page, w, key, value, what, read):
    """Write the setting as a line does and wait until `read()` says it is in the file; its text."""
    send_line(page, f"echo {value} > /etc/style/{key}")
    return until(page, what, lambda: (now := read()) and what in now, 8) and read()


def test_a_brain_reads_each_style_key_in_the_desktop_file_as_the_page_drew_it(live, page):
    w, ui = live
    files_world(w)
    w.ui.put_app("counter", counter(), "user")
    opened(page, w, ui, "counter")
    until(page, "the first look", lambda: window_look(w) and desk_look(w))
    start, desk = window_look(w), desk_look(w)
    assert re.fullmatch(r'look: corners 18px, title bar 34px, shadow medium, glass \d+ %, font "[^"]+" \d+px, buttons right', start), start
    assert re.fullmatch(r"look: wallpaper gradient, accent #[0-9a-f]{6}, theme (dark|light)", desk), desk
    glass = round(int(re.search(r"glass (\d+)", start)[1]) * 0.6)      # (the opacity setting is a share of the theme's own glass)
    for key, value, what in (("radius", 6, "corners 6px"), ("title", 46, "title bar 46px"), ("shadow", 0, "shadow none"), ("shadow", 3, "shadow large"), ("shadow", 1, "shadow small"), ("opacity", 0.6, f"glass {glass} %"),
                             ("buttons", "left", "buttons left"), ("font-sans", "Georgia", 'font "Georgia"')):
        style_shows(page, w, key, value, what, lambda: window_look(w))
    assert desk == desk_look(w)      # (a window's key moved nothing of the desk's)
    for key, value, what in (("wallpaper", "dots", "wallpaper dots"), ("wallpaper", "plain", "wallpaper plain"), ("theme", "dark" if desk.endswith("light") else "paper", "theme light" if desk.endswith("dark") else "theme dark")):
        style_shows(page, w, key, value, what, lambda: desk_look(w))
    accent = desk_look(w)
    style_shows(page, w, "accent", 20, "accent #", lambda: desk_look(w) if desk_look(w) != accent else "")      # (a hue of 20 is another colour than the shipped one)
    for key in ("radius", "title", "shadow", "opacity", "buttons", "font-sans", "wallpaper", "theme", "accent"):
        send_line(page, f"echo default > /etc/style/{key}")
    until(page, "the shipped look again", lambda: window_look(w) == start and desk_look(w) == desk, 8)


def test_a_brain_reads_a_faces_own_look_in_its_layout_and_the_style_keys_follow(live, face_page):
    page = face_page
    w, ui = live
    files_world(w)
    w.ui.put_app("faced", FACE_APP, "user")
    desk_page(page, ui)
    w.desk.open("faced")

    def look():
        got = w.desk.seen("faced")
        return next((x for x in uifiles.layout(got[0], got[1]).splitlines() if x.startswith("look: ")), "") if got[0] and got[0].get("face") else ""
    until(page, "the face's look", look)
    start = look()
    assert start.startswith("look: corners 18px") and "gap 12px" in start and " on transparent, accent #" in start and start.count("(") <= 1
    for key, value, what in (("radius", 6, "corners 6px"), ("font-sans", "Georgia", 'font "Georgia"'), ("density", "roomy", "gap 16px")):
        style_shows(page, w, key, value, what, look)
    assert look().split("accent ")[1] == start.split("accent ")[1].replace("gap 12px", "gap 16px")      # (the accent did not move)
    before = look()
    send_line(page, "echo 20 > /etc/style/accent")
    until(page, "the accent", lambda: look().split("accent ")[1] != before.split("accent ")[1])
