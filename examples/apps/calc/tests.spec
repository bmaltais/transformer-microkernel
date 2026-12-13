# input | expected, each line on a fresh calculator. The format is explained in ../counter/tests.spec.

# chained from left to right, not by precedence
1 2 + 3 enter | 15
2 + 3 * 4 = | 20
8 / 4 = | 2
. 1 + . 2 = | 0.3

# a second = repeats the last operation; an operation after an operation replaces it
5 + 2 = = = | 11
7 + - 2 = | 5

# clicks do what keys do (the labels are the signs of the view, not the characters of the keyboard)
[7] [×] [6] [=] | 42
[9] [−] [1] [0] [=] | -1

# percent, sign, backspace, clear
2 0 0 + 1 0 % = | 220
5 n | -5
1 2 3 backspace | 12
5 + 2 c | 0

# dividing by zero says so, and the next digit starts over
1 / 0 = | Error
1 / 0 = 4 | 4

# the small line and the history
1 2 + | ~ 12 +
1 + 1 = | ~ 1 + 1 = 2
1 + 1 = [Clear history] | 2
