# devkit

Made from inside tmk by its own brain (the macOS Dock work, 2026-12-16), kept here as it was grown. `peek` was rebuilt inside by its brain and reviewed inside by a second brain on another model.

- `peek FILE TEXT` prints about 300 bytes before and 500 after the first match of TEXT in FILE, with the JSON escapes that read as text undone (`\n` a real newline, `\"` a quote, `\u0041` an A: every `\u0020`-`\u007e`), so the face of an app (one 30 KB line in `/sys/ui/NAME/definition`) reads as code. A control character is never printed raw: `\r`, `\b`, `\f`, `\u0000`-`\u001F`, `\u007F` and the non-ASCII `\u` escapes stay as written, and a raw DEL byte in the file shows as `\u007f`. `peek: no match` when TEXT is not there; files up to 100000 bytes.
- The skill `edit-app` (packs/skills/edit-app) tells a brain to use it before it changes an app.
- It is in every world: a line that names `peek` builds this pack first (`:pack add devkit` does it by hand, `:pack remove devkit` takes it away).
