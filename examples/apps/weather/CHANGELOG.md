# Changelog of weather

## 2.0.0

- It fetches open-meteo.com itself, with no brain: the place of the city, then the current weather and the next 7 days. Opens in a second or two, and updates every 15 minutes, with the key r and with the Update button.
- Needs the kernel app engine (a `fetch` step and `json()`).

## 1.0.0

- The temperature, conditions, wind and humidity of a city, from wttr.in, by a brain.
- A new city replaces the request still out, so the numbers of the old city never land under the new name.
