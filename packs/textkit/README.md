# textkit

Small text tools, and an example of a pack. Each reads FILE, or standard input without one, and says so with a non-zero exit when the file is missing.

- `nl` prints each non-empty line with its number in front, as GNU nl does.
- `rev` prints each line backwards (a line of up to 131,000 characters; a longer one is an error).
- `sort [-r] [-n] [-u]` sorts lines; `-n` by a leading number (an optional `-`), `-u` keeps the first of equal lines.
- `cut [-d C] -f N|N-|N-M|-M` prints fields (tab by default); a line without the delimiter is printed whole.
- `uniq [-c]` drops repeated adjacent lines; `-c` counts them.
- `printf FORMAT [ARG]...` with `%s`, `%d`, `%%` and `\n`; a bad number is an error.

nl and rev's long-line fixes, and sort, cut, uniq and printf, were written by tmk's own brain inside a running world (2026-12-16) and exported.
