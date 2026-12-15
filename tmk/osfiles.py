"""The look and the keys as files of the OS: /etc/style/KEY (one for each setting of style.py, and `accent`) and /etc/keys/KEY (one for each key).

`echo dark > /etc/style/theme` restyles, `echo app:sysmon > /etc/keys/f7` maps a key, `rm` of either puts the default back, `cat` and `ls` read what is set. The layers
(style.tmk, components.tmk, ui.tmk) stay the only copy, so `:undo` needs nothing here. A line writes into a box (`uifiles.Settings`); after the line the cockpit hands the box
to `Folder.apply`, which makes one change of the layer for each root (an undo row, validation) or raises ValueError with the layer's one sentence, and the line fails.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from . import style
from .components import check_hue


class Folder(NamedTuple):
    names: Callable[[], list]      # the files that are always there
    text: Callable[[str], str]     # what a file holds now
    apply: Callable[[dict, str], None]      # {name: text, or None for a removed file}, who wrote it: change the layer, or ValueError


def _hue(text):
    """The hue a file says: a whole number, or None (the faces' own) for `default` and a removed file; ComponentsError for anything else."""
    word = (text or "default").strip().lower()
    hue = None if word == "default" else int(word) if word.isascii() and word.isdigit() else word
    check_hue(hue)
    return hue


def _style(desk) -> Folder:
    def apply(writes, by):
        patch = style.patch_of({k: t for k, t in writes.items() if k != "accent"})      # (all of it is read before anything changes)
        if "accent" in writes:
            hue = _hue(writes["accent"])
        if patch:
            desk.style.configure(patch, by)
        if "accent" in writes:
            desk.components.set_accent(hue, by)

    def text(name):
        hue = desk.components.accent()
        return style.value(desk.style.doc, name) if name != "accent" else "default" if hue is None else str(hue)
    return Folder(lambda: [*style.SETTINGS, "accent"], text, apply)


def _keys(desk) -> Folder:
    def apply(writes, by):
        desk.ui.configure({"keys": {k: None if t is None or t.strip() == "default" else t.strip() for k, t in writes.items()}}, by)
    return Folder(lambda: sorted(desk.ui.keys()), lambda name: desk.ui.keys().get(name, "none"), apply)


def folders(desk) -> dict[str, Folder]:
    """{root: its Folder} for the Desktop `desk`."""
    return {"/etc/style": _style(desk), "/etc/keys": _keys(desk)}
