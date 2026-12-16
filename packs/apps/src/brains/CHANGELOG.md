# Changelog of brains

## 2.0.0

- Built inside by tmk's brain on the owner's ask ("can tmk build the brain UI so this could be tweaked in tmkos?"): a card per brain with its kind, model, effort, on/off and what it spent; a click changes model and effort (only the values that brain takes), switches it off, or makes it the default (/etc/model); turning a brain back on is a typed line, shown with a copy button. What only a typed line may change (adding a brain, kind, url, key file, cost) is shown as the exact line to type, with a copy button; a refused change says why and shows its line.
- Reviewed inside (Opus): a name that matched another (`grep -v qwen` also dropped qwen27) and a shared /tmp file between two clicks fixed. Each brain's settings come from the grown tool `brainset` (devkit), not a path built from a slot.

## 1.1.0

- The table draws the outcome log (/var/brains/log): `wrong` counts the calls you undid or called wrong, in place of the last failure (the log holds no text). It no longer shows the Router's scorecard, which is left in the DocStore unread.

## 1.0.0

- The F4 panel and `:brains` as an app that draws the fact /sys/scores.json.
