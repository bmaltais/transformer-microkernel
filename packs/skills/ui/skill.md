---
name: ui
when: draw a form, table, chart, buttons or other interface in the answer (a ui action, not an app window)
---
A UI payload is what a tool or a brain turn draws on the canvas, with the ui action.

Payload: {"title": str, "blocks": [block, ...]}. Block types:
  text    {"text"}
  table   {"columns": [str], "rows": [[scalar]], "on_row"?: callback, "activate"?: "click"|"double"}
  chart   {"kind": "bar"|"line", "labels": [str], "series": [{"name", "values": [number]}]}
  form    {"fields": [{"name", "label"?, "type": "text"|"number"|"select"|"checkbox", "options"?, "value"?}],
           "submit": callback, "submit_label"?}
  button  {"label", "on_click": callback}
  image   {"src": "data:image/...;base64,...", "alt"?}
  html    {"html": str, "callbacks"?: {name: callback}}     runs in a sandboxed iframe; may only call its named callbacks
  display {"text", "sub"?, "align"?: "left"|"center"|"right"}     one large value
  meters  {"items": [{"label", "value": 0..1 or null, "text"?, "tone"?}]}
  buttons {"columns"?: 1..12, "items": [{"label", "on_click": callback, "tone"?, "span"?}], "variant"?: "flat", "align"?: "left"}     a click runs the callback of that item;
           flat: no box until hover or focus; left: each button as wide as its label, packed from the left, wrapping (default: a box each, the columns shared out)
  pane    {}     an app's only (a card with one is refused): a column. The blocks after it, up to the next pane, stack in it; columns stand side by side while their
           spans fit in 12, else the next one starts a row; blocks before the first pane are one full-width area. "span" is the column's width, "show" hides it and its blocks
  tree    {"items": [{"id", "label", "icon"?, "depth"?, "expanded"?}], "selected"?, "on_click"?, "on_toggle"?}     an app's only (a card with one is refused, as for a pane: the app owns what is open, and a card has no state to keep it in; a
           card's table does call run/ask templates, but a tree's whole use is on_toggle). A frame holds only the items in sight (the host leaves out
           those under an item with "expanded": false); its "selected" is the index of an item
Any block may carry "span": 1..12 (width on a 12-column row); text, display, button, meter and buttons items "tone": accent ok warn err dim;
chart "height": s m l and "max": number.
Callback: {"run": "<command template>"} (local, no brain) or {"ask": "<prompt template>"} (a brain turn). Templates
name values as {field}; a table row gives {0}, {1}, ... and {column}.

A table's "activate" (with on_row) says how many clicks run it, in both frontends: "click" one, "double" (the default) two. An app's table also has on_select (one click) and on_open (double-click or Enter) instead of on_row, rows that are
{"id", "cells"} (the id is never drawn), and "selected" (the id of the row to highlight). Its frame carries "ids" (one per row, None where a row
has none) and "selected" (the row's index), and a payload loses any of the four it has.

A tool prints a payload as one line: "UI1 " + JSON.
A tool may also print one line "UI1 " + JSON payload; the host draws it and hides the line. Prefer a ui action.
