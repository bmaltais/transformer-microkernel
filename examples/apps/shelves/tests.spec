# {click ID} {open ID} {toggle ID} act on the table row or the tree item with that id, as a click, a double-click and the arrow do; it has to be in sight, and the block
# has to have the callback. With the preview shut, the text in the window is the status line, so `Novels: 3 books` has to be all of it: no book is selected.

# at first: Fiction is open and Novels is selected, with no book
 | Novels: 3 books
 | ~ Poetry
 | ~ Dune

# a click on a shelf shows its books and clears the book
{click poetry} | Poetry: 2 books
{click poetry} | ~ Leaves of Grass
{click fiction} | ~ Ficciones
{click kindred} {click poetry} | Poetry: 2 books

# opening shelves, down to a shelf inside a shelf inside a shelf
{toggle science} | ~ Physics
{toggle science} | Novels: 3 books
{toggle science} {toggle physics} | ~ Quantum
{toggle science} {toggle physics} {click quantum} | Quantum: 2 books
{toggle science} {click biology} | Biology: 2 books

# a shelf that shuts takes the selection when it was inside it, and only then
{toggle science} {toggle physics} {click quantum} {toggle physics} | Physics: 2 books
{toggle science} {toggle physics} {click quantum} {toggle science} | Science: 2 books
{toggle science} {toggle physics} {click quantum} {toggle fiction} | Quantum: 2 books
{toggle fiction} | Fiction: 2 books
{click poetry} {toggle fiction} | Fiction: 2 books
{click poetry} {toggle science} {toggle science} | Poetry: 2 books
{toggle fiction} {toggle fiction} | Fiction: 2 books
{toggle fiction} {toggle fiction} | ~ Novels

# the books: one click selects, the status line says which
{click kindred} | Novels: 3 books, Kindred selected
{click kindred} [Deselect] | Novels: 3 books
{click solaris} {click dune} | Novels: 3 books, Dune selected

# the preview column: it opens and closes, shows the book, and shows a hint when none is selected
[Preview] | ~ Select a book to preview it.
[Preview] {click kindred} | Kindred
[Preview] {click kindred} | ~ Octavia Butler, 1979
[Preview] {click kindred} | ~ pulled back to a plantation
[Preview] {click kindred} {click solaris} {click dune} | Dune
[Preview] [Hide preview] | Novels: 3 books
[Preview] {click kindred} [Hide preview] | Novels: 3 books, Kindred selected
[Preview] {click kindred} [Deselect] | ~ Select a book to preview it.
[Preview] {click kindred} {click poetry} | ~ Select a book to preview it.

# a double-click on a book (or Enter) opens the preview
{open kindred} | Kindred
{open solaris} | ~ A living ocean that answers back.
