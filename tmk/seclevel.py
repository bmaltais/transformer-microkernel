"""level.tmk: the security level of this state dir (tmk/security.py: open, low, moderate, tight), one word in a PACK layer of subtype `level`.

No file means moderate, which is what tmk did before levels. A damaged file means tight, written at once so the next start reads it too: a rollback slot or the history never brings an older,
looser level back. It is a LiveLayer, so a change has its history row and `:undo`. Who may lower it is the cockpit's rule (`Cockpit._lower_verdict`); this layer only keeps the word."""

from __future__ import annotations

from .livelayer import LiveError, LiveLayer, keys_in
from .manifest import Capability
from .security import DEFAULT, LEVELS, ORDER

NAME = "level.tmk"
SUMMARY = "How far tmk trusts the author of an act: open, low, moderate or tight. `:security LEVEL` or `echo LEVEL > /etc/security/level` changes it, :undo goes back."


def _check(doc):
    keys_in("the document", doc, ("subtype", "version", "level"))
    if "level" in doc and doc["level"] not in LEVELS:
        raise ValueError(f"the level is one of {', '.join(ORDER)}")


def _capabilities(doc):
    word = doc.get("level", DEFAULT)
    return (Capability("rule", "security", f"echo {word} > /etc/security/level", f"the security level: {word}"),)


class LevelLayer(LiveLayer):
    Error = LiveError

    def __init__(self, state, base_abi):
        super().__init__(state, base_abi, NAME, "level", {}, _check, SUMMARY, _capabilities)

    @property
    def level(self) -> str:
        return self.doc.get("level", DEFAULT)

    def set(self, word, by, dry=False):
        """Change the level (True when it changed). Error for a word that is no level."""
        if word not in LEVELS:
            raise self.Error(f"the level is one of {', '.join(ORDER)}")
        return self.change(lambda doc: doc.__setitem__("level", word), by, f"security: {self.level} -> {word}", dry=dry)

    def _last_good(self):
        """A damaged file does not bring the last good one back: the level that was there may have been looser than tight."""

    def _reindex(self):
        if self._load_note:      # a file that was damaged was set aside: tight, written now
            self._doc["level"] = "tight"
            self._file.save(self._doc, "host", "level.tmk was damaged: tight until you say otherwise")
            self._load_note += "; security is tight until you say otherwise (:security LEVEL)"
