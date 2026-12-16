# input | expected, each line on a fresh window with the sample layers of apps.SOURCES (user-fs and packs/notes).

 | ~ Click a layer for what it offers
 | ~ user-fs
 | ~ A pack of notes.

# a click shows the long text of the row, a second click on it hides it again, and another row takes its place
{click user-fs} | ~ user-fs: user-fs.tmk, user layer
{click packs/notes} | ~ packs/notes: notes.tmk, pack layer
{click user-fs} {click user-fs} | ~ Click a layer
