"""tmk/clipboard.py: what Ctrl+V reads. The tools of the platform are faked (or small scripts of ours): the real clipboard is never read or written."""
import os
import pathlib
import stat
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import clipboard

PNG = b"\x89PNG\r\n\x1a\n" + b"0123456789" * 4
JPEG = b"\xff\xd8\xff\xe0" + b"jfif" * 4
GIF = b"GIF89a" + b"x" * 20
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"x" * 8


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A machine with no display and no tool; a test adds what it needs. `calls` lists every command the module ran."""
    for name in ("WAYLAND_DISPLAY", "DISPLAY", "SSH_CONNECTION", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    b = type("Box", (), {})()
    b.answers, b.calls, b.tools, b.folder = {}, [], {}, str(tmp_path / "state")
    b.env = monkeypatch.setenv

    def run(cmd, limit=clipboard.MAX_IMAGE + 1):
        b.calls.append(list(cmd))
        code, data = b.answers.get(tuple(cmd), (1, b""))
        return code, data[:limit]
    monkeypatch.setattr(clipboard, "run", run)
    monkeypatch.setattr(clipboard, "which", lambda name: b.tools.get(name))
    monkeypatch.setattr(clipboard, "platform", lambda: b.__dict__.get("os", "linux"))
    b.platform = lambda name: b.__dict__.__setitem__("os", name)
    b.read = lambda used=lambda: (): clipboard.read(b.folder, used)
    return b


def wayland(b, types, content=None):
    b.env("WAYLAND_DISPLAY", "wayland-1")
    b.tools["wl-paste"] = "/bin/wl-paste"
    b.answers[("/bin/wl-paste", "--list-types")] = (0, "\n".join(types).encode())
    for mime, data in (content or {}).items():
        b.answers[("/bin/wl-paste", "--no-newline", "--type", mime)] = (0, data)


def test_wayland_reads_the_png_by_its_type_and_saves_it_private(box):
    wayland(box, ["text/plain", "image/png"], {"image/png": PNG})
    clip = box.read()
    assert clip.kind == "image" and os.path.dirname(clip.value) == os.path.join(box.folder, "attachments")
    assert os.path.basename(clip.value).startswith("paste-") and clip.value.endswith(".png") and pathlib.Path(clip.value).read_bytes() == PNG
    assert stat.S_IMODE(os.stat(clip.value).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.dirname(clip.value)).st_mode) == 0o700
    assert box.calls == [["/bin/wl-paste", "--list-types"], ["/bin/wl-paste", "--no-newline", "--type", "image/png"]]


@pytest.mark.parametrize(("mime", "data", "ext"), [("image/jpeg", JPEG, "jpg"), ("image/webp", WEBP, "webp"), ("image/gif", GIF, "gif")])
def test_the_other_picture_types_are_read_and_named_by_their_kind(box, mime, data, ext):
    wayland(box, [mime], {mime: data})
    assert box.read().value.endswith("." + ext)


def test_png_is_preferred_to_the_other_types(box):
    wayland(box, ["image/jpeg", "image/png"], {"image/png": PNG, "image/jpeg": JPEG})
    assert box.read().value.endswith(".png")


def test_x11_asks_xclip_for_its_targets_then_the_type(box):
    box.env("DISPLAY", ":0")
    box.tools["xclip"] = "/bin/xclip"
    base = ("/bin/xclip", "-selection", "clipboard")
    box.answers[(*base, "-t", "TARGETS", "-o")] = (0, b"TARGETS\nimage/png\n")
    box.answers[(*base, "-t", "image/png", "-o")] = (0, PNG)
    assert box.read().kind == "image" and box.calls[0] == [*base, "-t", "TARGETS", "-o"]


def test_a_picture_whose_bytes_are_not_what_its_type_says_is_refused_and_not_saved(box):
    wayland(box, ["image/png"], {"image/png": b"<html>not a picture</html>"})
    clip = box.read()
    assert clip.kind == "note" and "not a valid PNG" in clip.value and not os.path.exists(box.folder)


def test_a_picture_over_ten_megabytes_is_refused(box):
    wayland(box, ["image/png"], {"image/png": PNG + b"0" * clipboard.MAX_IMAGE})
    clip = box.read()
    assert clip.kind == "note" and "over 10 MB" in clip.value and "@path" in clip.value and not os.path.exists(box.folder)


def test_text_without_a_picture_comes_back_as_text(box):
    wayland(box, ["text/plain;charset=utf-8", "text/plain"], {"text/plain;charset=utf-8": "héllo\nworld".encode()})
    assert box.read() == clipboard.Clip("text", "héllo\nworld")


def test_an_empty_clipboard_is_a_short_note(box):
    wayland(box, [])
    clip = box.read()
    assert clip.kind == "note" and "nothing to paste" in clip.value


def test_a_missing_tool_names_the_package_and_the_way_around(box):
    box.env("WAYLAND_DISPLAY", "wayland-1")
    clip = box.read()
    assert clip.kind == "note" and "wl-paste" in clip.value and "wl-clipboard" in clip.value and "@path" in clip.value
    box.env("DISPLAY", ":0")
    box.env("WAYLAND_DISPLAY", "")
    assert "xclip" in box.read().value


def test_over_ssh_without_a_display_the_other_machines_clipboard_cannot_be_read(box):
    box.env("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22")
    box.env("WAYLAND_DISPLAY", "wayland-1")      # the desktop of the far machine, in an inherited environment: not the user's
    box.env("DISPLAY", ":0")
    clip = box.read()
    assert clip.kind == "note" and "SSH" in clip.value and "@path" in clip.value and not box.calls
    box.env("DISPLAY", "localhost:10.0")                 # X forwarding: the clipboard is the user's own
    box.tools["xclip"] = "/bin/xclip"
    assert "SSH" not in box.read().value


def test_no_display_and_no_ssh_says_so(box):
    assert "no display" in box.read().value


def test_windows_is_not_supported_and_points_at_at_path(box):
    box.platform("win32")
    box.env("DISPLAY", ":0")
    clip = box.read()
    assert clip.kind == "note" and "Windows" in clip.value and "@path" in clip.value and not box.calls


def test_macos_uses_pngpaste_then_osascript_then_pbpaste(box):
    box.platform("darwin")
    box.tools.update(pngpaste="/bin/pngpaste", pbpaste="/bin/pbpaste")
    box.answers[("/bin/pngpaste", "-")] = (0, PNG)
    assert box.read().kind == "image"
    box.answers[("/bin/pngpaste", "-")] = (1, b"")           # no picture: the text
    box.answers[("/bin/pbpaste",)] = (0, b"just text")
    assert box.read() == clipboard.Clip("text", "just text")
    del box.tools["pngpaste"]
    box.tools["osascript"] = "/bin/osascript"
    reply = "«data PNGf" + PNG.hex().upper() + "»\n"
    box.answers[("/bin/osascript", "-e", "the clipboard as «class PNGf»")] = (0, reply.encode())
    clip = box.read()
    assert clip.kind == "image" and pathlib.Path(clip.value).read_bytes() == PNG


def test_the_pictures_of_the_folder_are_kept_to_the_newest_fifty_and_those_in_use(tmp_path):
    folder = tmp_path / "attachments"
    folder.mkdir()
    for i in range(60):
        f = folder / f"paste-20260101-000000-{i}.png"
        f.write_bytes(PNG)
        os.utime(f, (1000 + i, 1000 + i))
    other = folder / "notes.txt"
    other.write_text("not ours")
    oldest = str(folder / "paste-20260101-000000-0.png")
    clipboard.prune(str(tmp_path), used=[oldest])
    left = sorted(os.listdir(folder))
    assert len(left) == 52 and "notes.txt" in left and os.path.basename(oldest) in left
    assert "paste-20260101-000000-59.png" in left and "paste-20260101-000000-10.png" in left and "paste-20260101-000000-9.png" not in left


def test_two_pictures_in_one_second_get_two_names(tmp_path):
    a, b = clipboard.save(str(tmp_path), PNG, "png"), clipboard.save(str(tmp_path), PNG, "png")
    assert a != b and os.path.exists(a) and os.path.exists(b)


# ---- the real tool calls ---------------------------------------------------------------------------------------------------------------------

def test_run_cuts_the_output_at_the_limit_and_never_reads_the_rest():
    _, out = clipboard.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 5_000_000)"], 1000)
    assert len(out) == 1000


def test_a_tool_that_does_not_answer_is_killed_after_the_timeout(monkeypatch):
    monkeypatch.setattr(clipboard, "TIMEOUT", 0.3)
    with pytest.raises(clipboard.ClipError, match="did not answer"):
        clipboard.run([sys.executable, "-c", "import time; time.sleep(30)"])


def test_a_tool_that_cannot_start_is_an_error_with_its_name():
    with pytest.raises(clipboard.ClipError, match="no-such-tool"):
        clipboard.run(["/nonexistent/no-such-tool"])


@pytest.mark.skipif(sys.platform == "win32", reason="a script with a shebang")
def test_read_with_a_real_process_standing_in_for_wl_paste(monkeypatch, tmp_path):
    """The whole path with no fake of ours but the tool: the real run(), the real files."""
    script = tmp_path / "wl-paste"
    script.write_text(f"#!{sys.executable}\nimport sys\na = sys.argv[1:]\n"
                      f"sys.stdout.buffer.write(b'image/png\\n' if a == ['--list-types'] else {PNG!r})\n")
    script.chmod(0o700)
    for name in ("DISPLAY", "SSH_CONNECTION", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setattr(clipboard, "which", lambda name: str(script))
    monkeypatch.setattr(clipboard, "platform", lambda: "linux")
    clip = clipboard.read(str(tmp_path / "state"))
    assert clip.kind == "image" and pathlib.Path(clip.value).read_bytes() == PNG


@pytest.mark.skipif(clipboard.os.name != "posix", reason="process groups")
def test_the_time_limit_also_ends_a_helper_that_holds_the_pipe(monkeypatch):
    monkeypatch.setattr(clipboard, "TIMEOUT", 0.3)
    t0 = clipboard.time.monotonic()
    with pytest.raises(clipboard.ClipError, match="did not answer"):
        clipboard.run(["sh", "-c", "sleep 20; true"])
    assert clipboard.time.monotonic() - t0 < 5
