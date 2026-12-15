# Data from the net with no brain

A brain's answer costs seconds and tokens. JSON from an API needs none: a handler of a button or key writes a request line, and the step behind it reads the file.

    "on": {"get": {"do": [
      {"run": "echo \"@fetch https://api.open-meteo.com/v1/forecast?latitude=48.85&longitude=2.35&current=temperature_2m /home/wx.json\" > /sys/req", "failed": {"on": "bad"}},
      {"run": "json /home/wx.json current.temperature_2m", "into": "temp"}]},
           "bad": {"args": ["why"], "do": [{"set": {"note": "=why"}}]}}

- The steps behind a line wait for it. If the fetch fails they are skipped and `bad` gets the reason (declare `temp` and `note` as text in state).
- `json FILE a.b.0` prints the value at that path (a part of digits indexes a list, 0 first; `.` is the whole file): one `run` with `into` for each value you show.
- The network is off unless the person turned it on (`:net on`): the fetch then fails and `bad` hears why. Name the hosts the app fetches in its definition (`"hosts": ["api.open-meteo.com"]`, 8 at most): the first fetch to a host it does not list is held for the person's :approve, and `bad` hears "held" until they approve.
- The file is web text, so the window gets the web label: from then on a press of it that runs a line that writes waits for the person's :approve. For data that must refresh on its own, `ask` a brain.
- A trigger's handler (`at open`, `every`) may not run a line: it can only `ask`.
