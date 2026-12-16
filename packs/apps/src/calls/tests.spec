# input | expected, each line on a fresh window with the two sample calls of apps.SOURCES (1: done, with an action and a step; 2: running, with thinking and a part of its answer).

 | ~ Click a call for its detail
 | ~ list my files
 | ~ what is new
 | ~ ok | 1s
 | ~ running

# a click shows the detail of that call
{click 1} | ~ > list my files (prompt of 900 characters)
{click 1} | ~ Here they are.
{click 1} | ~ 3 files
{click 2} | ~ thinking: Looking at the files.
{click 2} | ~ {"say": "Wait
