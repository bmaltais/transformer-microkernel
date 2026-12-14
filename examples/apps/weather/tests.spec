# One test a line: input | expected (see counter/tests.spec). Each opens the window afresh, and opening it runs the `at = "open"` trigger.
# Words: <text> answers the last request, `fail` makes it fail, `every` makes the timers due, r is the key, [Update] the button, (place=Rome) the form.
# Nothing is asked or fetched here: what the app would ask is compared. The time stands still, and `updated` shows the machine's own clock, so only its label is tested.

# opening asks, and what comes back is shown
 | ! ask Fetch https://wttr.in/Paris?format=%t|%C|%w|%h&m and answer with one line, four fields separated by ; : the temperature in degrees Celsius as a number, the conditions in a few words, the wind in km/h as a number, the humidity in percent as a number. Example: 21;Partly cloudy;15;60
 <21;Partly cloudy;15;60> | 21 °C
 <21;Partly cloudy;15;60> | ~ Partly cloudy
 <21;Partly cloudy;15;60> | ~ Wind 15 km/h, humidity 60%
 <21;Partly cloudy;15;60> | ~ updated 
 | ~ waiting for the first answer

# the timer, the key and the button ask too
every <18;Rain;22;90> | 18 °C
r <19;Fog;3;95> | 19 °C
[Update] <20;Sunny;5;40> | 20 °C
every | ! ask Fetch https://wttr.in/Paris?format=%t|%C|%w|%h&m and answer with one line, four fields separated by ; : the temperature in degrees Celsius as a number, the conditions in a few words, the wind in km/h as a number, the humidity in percent as a number. Example: 21;Partly cloudy;15;60
r | ! ask Fetch https://wttr.in/Paris?format=%t|%C|%w|%h&m and answer with one line, four fields separated by ; : the temperature in degrees Celsius as a number, the conditions in a few words, the wind in km/h as a number, the humidity in percent as a number. Example: 21;Partly cloudy;15;60

# an answer in the wrong form changes nothing and says so
<21;Partly cloudy;15;60> r <it is sunny> | 21 °C
<21;Partly cloudy;15;60> r <it is sunny> | ~ not in the form
<21;Partly cloudy;15;60> r <1;2;3> | ~ not in the form
<21;Partly cloudy;15;60> r <hot;Sunny;5;40> | 21 °C
<21;Partly cloudy;15;60> r <18;Rain;22;90> | ~ Wind 22 km/h
<21;Partly cloudy;15;60> r <18;Rain;22;90> | ~ updated 

# a request that fails keeps the values and says why
<21;Partly cloudy;15;60> r fail | 21 °C
<21;Partly cloudy;15;60> r fail | ~ Could not update: sample problem
fail | ~ Could not update: sample problem
<21;Partly cloudy;15;60> r fail r <19;Fog;3;95> | 19 °C
<21;Partly cloudy;15;60> r fail r <19;Fog;3;95> | ~ updated 

# another city
(place=Rome) | ! ask Fetch https://wttr.in/Rome?format=%t|%C|%w|%h&m and answer with one line, four fields separated by ; : the temperature in degrees Celsius as a number, the conditions in a few words, the wind in km/h as a number, the humidity in percent as a number. Example: 21;Partly cloudy;15;60
(place=Rome) <25;Sunny;8;40> | 25 °C
(place=Rome) | ~ Weather: Rome
<21;Partly cloudy;15;60> (place=Rome) fail | -
<21;Partly cloudy;15;60> (place=Rome) fail | ~ Wind -, humidity -
<21;Partly cloudy;15;60> (place=Paris) fail | 21 °C
(place=) | ~ Weather: Paris
