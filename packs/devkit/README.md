# devkit

Made from inside tmk by its own brain (the macOS Dock work, 2026-12-16), kept here as it was grown.

- `peek FILE TEXT` prints about 300 bytes before and 500 after the first match of TEXT in FILE, with the JSON escapes undone (`\n` a real newline, `\"` a quote), so the face of an app (one 30 KB line in `/sys/ui/NAME/definition`) reads as code. `peek: no match` when TEXT is not there; files up to 100000 bytes.
- The skill `edit-app` (packs/skills/edit-app) tells a brain to use it before it changes an app.
- It is in every world: a line that names `peek` builds this pack first (`:pack add devkit` does it by hand, `:pack remove devkit` takes it away).
