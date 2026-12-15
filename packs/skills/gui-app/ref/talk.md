AN APP THAT TALKS TO tmk: two ways, the same powers

What a person types in such an app runs as a line typed in the Terminal does: a brain answers it, may run commands, build tools, and change the apps, the keys and the look, and sees the windows. Nothing is held back because it came from a window of tmk (a window web text shaped is the one exception: it is refused).

1) The bar. "line": {"into": "out", "hint": "a command"} and "out": "" in state. The window draws an input bar of its own below the page (no style of the page reaches it), runs what is typed, and adds the output to out after "$ line"; the page only shows out, in a <pre>. An app with a line cannot "ask" a brain or make a request of its own (what the line read is in its state). Example: /skills/gui-app/ref/terminal (title it Shell: the name and icon Terminal are tmk's own, and the desk shows an app with them as "NAME (app)")

2) An input in the page, no "line". A field in the face and a handler that sends the whole text (an ask with no into and no reply; with either it is a quiet request that may only fetch, and commands and changes are refused):
  <form data-call="send"><input name="text" autocomplete="off"></form>
  "on": {"send": {"args": ["text"], "do": [{"ask": "{text}"}, {"set": {"last": "=text"}}]}}
(declare "last": "" in state). Style the prompt as the app wants, so it blends in. The answer of the brain shows in the Terminal, not in the page: use the bar when the page must show the output.

Do not make a list of the commands the app allows, do not write "other commands go in the main terminal", and do not make a console from {"run": "...", "into": ...}: that is a quiet read, for showing data.
