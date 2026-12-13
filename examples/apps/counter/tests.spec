# One test a line: input | expected. Each starts with a fresh window, and nothing really runs: commands are compared, not carried out.
#
# Input, from left to right:      + s enter       keys of the app             [Reset]        a click on a button
#                                 (value=5)       the form, sent              <3>            what a quiet read answered
#                                 tick            the clock
# Expected, after the last one:   12              the big text is this        ~ saved: 3     some text of the window holds this
#                                 ! run echo 3 > /tmp/counter                 the app did this (run, read, ask, open or close)

# counting
 | 0
+ + - | 1
[+] [+] [+] | 3
+ + [Reset] | 0
- | -1

# steps
(value=5) + + | 10
(value=0) + | 1
(value=) + | 1
(value=5) | ~ step 5

# the saved number
 | ! read cat /tmp/counter
<7> | ~ saved: 7
<7> [Load] + | 8
<cat: /tmp/counter: no such file> [Load] | 0
<cat: /tmp/counter: no such file> | ~ not saved yet
+ + s | ! run echo 2 > /tmp/counter
+ + s | ~ saved: 2

# data.toml is filled with sample values here
tick | ~ 12 grown commands
