---
name: tooltip
use: Delayed pointer help for labelled controls; list their IDs in for and give each a data-tooltip value. Listen for tooltipchange to adjust a constrained frame, and cancel tooltipbeforeopen when needed.
---
<button id="help" aria-label="Help" data-tooltip="Help">?</button>
<tmk-tooltip for="help" hidden></tmk-tooltip>
