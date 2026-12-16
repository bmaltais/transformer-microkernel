---
name: edit-app
when: change, fix or restyle an existing app, dock, panel, tally, widget, window: face, look, color, size, bigger, smaller, button, icon, setting; fade, hide, animate or move when idle or clicked
---
1. An app is a file: /sys/ui/NAME/definition, one JSON line (a face can be 30 KB). Never cat it into the turn: `peek /sys/ui/NAME/definition TEXT` prints the code around the first match of TEXT, readable (the `devkit` pack's tool).
2. Change a face with {"kind":"app","name":"NAME","set":{"face":[["old text","new text"]]}} (each old text appears once in the face; take it from peek, a few words that are unique) and another part of the app with a path in "set". Nothing else is needed: no build, no grown command, no copy.
3. The answer says "app NAME changed": that is the whole check for a small edit; look with {shot desk} only when the change is visible and the person asked.
4. A change that is wrong comes back with `:undo`.
5. State of an app is /apps/NAME/state/KEY (echo VALUE > it); a setting of the Dock is such a file.
Then reply with one short sentence.
