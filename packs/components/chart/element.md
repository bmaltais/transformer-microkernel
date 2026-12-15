---
name: chart
use: tmk.chart([1,2,3] or several lists, {max, bars}) draws a line or bar chart in the chart colours; put it in a div with style="--h:90px" to set its height
---
<div id="c" style="--h:90px"></div><script>tmk.draw("#c", tmk.chart([3,5,2,6]))</script>
