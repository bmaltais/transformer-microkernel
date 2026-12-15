---
name: switch
use: on or off at once, <tmk-switch bind="notify"></tmk-switch> (bind = a declared state, a click or Space flips it; call="h" calls a handler) or <input type="checkbox" class="switch">; its size is --sw
---
<label class="row between">Notifications <tmk-switch bind="notify" aria-label="Notifications"></tmk-switch></label>
