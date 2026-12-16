# filekit

`cp` and `mv`, grown inside tmk by its own brain for the Files app (2026-12), kept here exactly as they were grown. The kernel has neither.

- `cp SRC DST` copies a file byte by byte; it refuses to overwrite an existing target.
- `mv OLD NEW` renames or moves a file or folder, also across folders; it refuses to overwrite an existing target.
- Known gaps, as xfail tests in `tests/test_filekit.py` for tmk's brain to fix inside: `cp` of a file over about 50 KB stops on the turn's token budget, says nothing and leaves no copy; a copy cut short by a full disk stays behind as a half file; a few messages name the wrong cause.
- Both are in every world that has no `cp` or `mv` of its own: `Cockpit.ship_packs` builds this pack at a start (`:pack remove filekit` takes it away). The app Files runs them.
