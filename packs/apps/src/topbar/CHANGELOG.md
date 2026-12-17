# Changelog of topbar

## 1.1.0

- Grown inside tmk by the copilot brain (2026-12-16): macOS-style left side (tmk glyph, focused app name, File/Edit/View/Window menus on the new `menu` and `menubaritem` components), calendar on the clock, Omarchy-style status icons (network, CPU, memory, brain, cost, quick settings) that open reading panels, a `tooltip` component, narrow-strip collapse. Settings `right` and `menus` (comma lists). Quick settings live in the second app `quickset` (a host.* app cannot run `echo > /etc/style`). Owner check: the open menu's shadow was cut off (the hit now covers it) and the quick settings icon opened nothing (an `open` act names `tmk-quickset`).

## 1.0.0

- The top bar as a panel app (`panel = "top"`): a 28 px glass strip across the top that shows the day, the date and the time in the middle, from the OS's clock. State files: `height`, `clockfmt`, `autohide`. The menus, the indicators and the quick settings are for tmk's brain to build inside.
