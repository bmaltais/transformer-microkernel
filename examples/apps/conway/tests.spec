# One test a line: input | expected (see counter/tests.spec). Nothing really runs: what the app would ask the tool is compared, and the clock stands still.
# {size 60x30} is the room of the window's body. A read is `read conway TAG W H N ...`: the tag grows with every read that is made or given up.
# The tool's answer has several lines and a test cannot type one, so what the tool prints is checked in tests/test_conway.py.

# a new window is told its size, and asks at once for a soup of the size of the room (30 rows: 10 for the other blocks, 20 for the board of 40 rows of cells)
{size 60x30} | ! read conway 2 60 40 3 soup 7
{size 100x40} | ! read conway 2 100 60 3 soup 7
# a smaller board reads more generations at a time
{size 40x14} | ! read conway 2 40 18 6 soup 7
# under 20 rows nothing is blank between the blocks: 5 rows for the other blocks, then the form goes (2), then the status line (1)
{size 32x18} | ! read conway 2 32 26 6 soup 7
{size 20x11} | ! read conway 2 20 18 6 soup 7
{size 20x9} | ! read conway 2 20 16 6 soup 7
# no answer: a read that is still out after 2 ticks is asked again, with a new tag
{size 60x30} tick tick | ! read conway 3 60 40 3 soup 7

# an answer with another tag, or with no frames, is dropped: nothing is shown, the read stays out and is asked again after 2 ticks
{size 60x30} <9> | ~ gen 0
{size 60x30} <2> tick tick | ! read conway 3 60 40 3 soup 7

# the buttons and the keys start something new (the tag moves on, so a late answer of the old one is dropped); the next tick reads it
[Soup] tick | ! read conway 3 60 40 3 soup 8001
r tick | ! read conway 3 60 40 3 soup 8001
[Glider gun] tick | ! read conway 3 60 40 3 gun
g tick | ! read conway 3 60 40 3 gun
(words=hello world) tick | ! read conway 3 60 40 3 say "hello world"
(words=) tick | ! read conway 2 60 40 3 soup 7
(words=a|b) tick | ! read conway 3 60 40 3 say ab

# what the window says before there is a frame
 | ~ computed by the weights
{size 40x30} | ~ gen 0  live 0
{size 40x30} | ~ gen 0
