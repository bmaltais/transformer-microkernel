---
name: menu
use: Glass dropdown with menu__row buttons, optional menu__shortcut hints and menu__separator dividers. Disable unavailable buttons with disabled.
---
<div class="menu" role="menu">
  <button class="menu__row" role="menuitem">Open <span class="menu__shortcut">Ctrl+O</span></button>
  <div class="menu__separator" role="separator"></div>
  <button class="menu__row" role="menuitem" disabled>Unavailable</button>
</div>
