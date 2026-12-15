# Testing a face as a person does: `use`

One `use` tests a face's buttons and fields at different sizes, and puts the window back as the user had it, its state too (the presses work a scratch copy: a test of [Remove] removes nothing of theirs):

    {"kind":"use","name":"shop","do":["{size 70x25} | fits", "[Add] | ~ 1 item", "(Item=milk) | [Save] | ~ milk", "{size 30x12} | fits"]}

- `[Label]` clicks the button, link or element that `cat /sys/ui/shop/layout` shows with that label (`[Save #2]` is the second of that name).
- `(Item=milk; Color=red)` types into the field, or picks the option (by its value or its text) of the select, with that label (any case).
- `~ text` looks for text in the page and in the labels of its controls, as it is after the handlers ran. `fits` judges the page at the size the window has now.
- A press fails with its reason: the label is not in the last look, or the control is cut, clipped, covered, disabled or has no size (at 30x12 a covered button says so; fix the page, not the test).
- The face's own handlers run: write them to act at the click or the input event (`data-call`, `tmk.set` and `tmk.call` in the listener). What a timer or a promise calls later than the click is not part of the press and needs a real click.
- To find a window the user cannot see: `cat /sys/ui/desktop` (every window from the top, `covered by NAME (N %)`, minimized, focused, the page size, the Dock).
- What the app asks for (a run, a question) is named in the answer ("would: run ..."), never made.
