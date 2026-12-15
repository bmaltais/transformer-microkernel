---
name: slider
use: a level, <tmk-slider bind="volume" min="0" max="100" step="1" readout></tmk-slider> (bind = a declared state number; readout shows the value) or <input type="range">; the track fills up to the thumb
---
<label class="row">Volume <tmk-slider bind="volume" min="0" max="100" readout></tmk-slider></label>
