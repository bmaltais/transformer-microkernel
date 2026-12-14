# The shelves are numbered in the order of state.toml: 1 Fiction, 2 Novels, 3 Poetry, 4 Science, 5 Physics, 6 Quantum, 7 Biology, 8 Reference; the books of a shelf
# are 101, 102 ... (no id is in the tree and the table both, or a word could not tell which one it means).
# {click ID} {open ID} {toggle ID} act on the table row or the tree item with that id, as a click, a double-click and the arrow do; it has to be in sight, and the block
# has to have the callback. With the preview shut, the text in the window is the status line, so `Novels: 3 books` has to be all of it: no book is selected.

# at first: Fiction is open and Novels is selected, with no book
 | Novels: 3 books
 | ~ Poetry
 | ~ Dune

# a click on a shelf shows its books and clears the book
{click 3} | Poetry: 2 books
{click 3} | ~ Leaves of Grass
{click 1} | ~ Ficciones
{click 102} {click 3} | Poetry: 2 books

# opening shelves, down to a shelf inside a shelf inside a shelf
{toggle 4} | ~ Physics
{toggle 4} | Novels: 3 books
{toggle 4} {toggle 5} | ~ Quantum
{toggle 4} {toggle 5} {click 6} | Quantum: 2 books
{toggle 4} {click 7} | Biology: 2 books

# a shelf that shuts takes the selection when it was inside it, and only then
{toggle 4} {toggle 5} {click 6} {toggle 5} | Physics: 2 books
{toggle 4} {toggle 5} {click 6} {toggle 4} | Science: 2 books
{toggle 4} {toggle 5} {click 6} {toggle 1} | Quantum: 2 books
{toggle 1} | Fiction: 2 books
{click 3} {toggle 1} | Fiction: 2 books
{click 3} {toggle 4} {toggle 4} | Poetry: 2 books
{toggle 1} {toggle 1} | Fiction: 2 books
{toggle 1} {toggle 1} | ~ Novels

# the books: one click selects, the status line says which
{click 102} | Novels: 3 books, Kindred selected
{click 102} [Deselect] | Novels: 3 books
{click 103} {click 101} | Novels: 3 books, Dune selected

# the preview column: it opens and closes, shows the book, and shows a hint when none is selected
[Preview] | ~ Select a book to preview it.
[Preview] {click 102} | Kindred
[Preview] {click 102} | ~ Octavia Butler, 1979
[Preview] {click 102} | ~ pulled back to a plantation
[Preview] {click 102} {click 103} {click 101} | Dune
[Preview] [Hide preview] | Novels: 3 books
[Preview] {click 102} [Hide preview] | Novels: 3 books, Kindred selected
[Preview] {click 102} [Deselect] | ~ Select a book to preview it.
[Preview] {click 102} {click 3} | ~ Select a book to preview it.

# a double-click on a book (or Enter) opens the preview
{open 102} | Kindred
{open 103} | ~ A living ocean that answers back.
