# One test a line: input | expected (see counter/tests.spec). Each opens the window afresh, and opening it runs the `at = "open"` trigger.
# Words: <text> answers the last request or fetch, `fail` makes it fail, `every` makes the timers due, r is the key, [Update] the button, (place=Rome) the form.
# Nothing is fetched here: what the app would fetch is compared. The time stands still, and `updated` shows the machine's own clock, so only its label is tested.

# opening fetches the place of the city
 | ! fetch https://geocoding-api.open-meteo.com/v1/search?count=1&format=json&name=Paris
# the place comes: the forecast of it is fetched
 <{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}> | ! fetch https://api.open-meteo.com/v1/forecast?latitude=48.85&longitude=2.35&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=auto&forecast_days=7
# a city that is not there says so
 <{"generationtime_ms":0.5}> | ~ No city called Paris was found
# the forecast is shown
 <{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}> <{"current":{"temperature_2m":14.2,"relative_humidity_2m":71,"weather_code":2,"wind_speed_10m":11.5},"daily":{"time":["2026-12-15","2026-12-16","2026-12-17","2026-12-18","2026-12-19","2026-12-20","2026-12-21"],"weather_code":[3,61,2,0,1,45,95],"temperature_2m_max":[12.4,11,9.5,8,10,13,14],"temperature_2m_min":[6.1,7,3,1.5,2,5,8]}}> | 14.2 °C
 <{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}> <{"current":{"temperature_2m":14.2,"relative_humidity_2m":71,"weather_code":2,"wind_speed_10m":11.5},"daily":{"time":["2026-12-15","2026-12-16","2026-12-17","2026-12-18","2026-12-19","2026-12-20","2026-12-21"],"weather_code":[3,61,2,0,1,45,95],"temperature_2m_max":[12.4,11,9.5,8,10,13,14],"temperature_2m_min":[6.1,7,3,1.5,2,5,8]}}> | ~ Partly cloudy
 <{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}> <{"current":{"temperature_2m":14.2,"relative_humidity_2m":71,"weather_code":2,"wind_speed_10m":11.5},"daily":{"time":["2026-12-15","2026-12-16","2026-12-17","2026-12-18","2026-12-19","2026-12-20","2026-12-21"],"weather_code":[3,61,2,0,1,45,95],"temperature_2m_max":[12.4,11,9.5,8,10,13,14],"temperature_2m_min":[6.1,7,3,1.5,2,5,8]}}> | ~ Wind 11.5 km/h, humidity 71%
# a page that is not a forecast keeps the old values and says so
 <{"results":[{"name":"Paris","latitude":48.85,"longitude":2.35}]}> <{"a":1}> | ~ The forecast was not in the form expected
# a failure says why
 fail | ~ Could not update
