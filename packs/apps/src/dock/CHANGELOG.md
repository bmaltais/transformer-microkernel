# Changelog of dock

## 1.2.1

- Quit closes all of an app's windows as one act (one `quit` act of the strip, not a close for each window, which the strip's one-destructive-act gap refused for the second). Made inside by tmk's brain.

## 1.2.0

- Magnification and the row's shift exist only while the pointer is over the shelf: past either end the tiles relax at once and nothing follows the pointer; the hit area is the shelf plus the spread, not 146 px beyond it, so a click beside the Dock reaches the window.
- The tile menu has Quit (closes that app's windows), Remove NAME and Undo last change again; a tile whose window waits for a brain shows a pulsing dot.
- The launch bounce makes at least two full jumps and is drawn above the shelf (the hit area has room while it runs); it does not restart after Quit or a window's close.
- The light look is a frosted white shelf (tint .74, bright rim, hairline outline). Made from inside tmk by its brain.

## 1.1.0

- A click on the front app's tile shows its windows and never hides them (macOS; the menu's Hide does). Made from inside tmk by its brain, with the settings (`size`, `magnify`, `position`, `autohide`, `bounce`, `recents`, `indicators`) as state files.

## 1.0.0

- The Dock's list as an app: `tiles` and `offered` as state files, `pin`, `unpin` and `move`, an app gets a tile once when it is installed and loses it when it is gone.
